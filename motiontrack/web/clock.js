// MotionK frozen-clock & deterministic RNG init script (injected before page load).
// Controlled by the Playwright + CDP recorder via window.__motionk.setTime(ms).
(function () {
  if (window.__motionk) return;

  const cfg = window.__MOTIONK_INIT__ || { fixedDateMs: 1767225600000, seed: 1 };
  const baseDateMs = Number(cfg.fixedDateMs) || 1767225600000;
  let nowMs = 0.0;

  // Deterministic PRNG (Mulberry32)
  let s = (Number(cfg.seed) >>> 0) || 1;
  Math.random = function () {
    s |= 0;
    s = (s + 0x6D2B79F5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };

  // Freeze performance.now() to the stepped frame clock
  const origPerfNow = performance.now.bind(performance);
  try {
    Object.defineProperty(performance, 'now', {
      configurable: true,
      writable: true,
      value: function () { return nowMs; },
    });
  } catch (_) {
    performance.now = function () { return nowMs; };
  }

  // In a browser the time a frame callback gets and performance.now() share one origin, and pages subtract one from
  // the other. The stepped compositor passes its own ticks instead, so hand out the frame clock.
  const origRAF = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = function (fn) { return origRAF(function () { return fn(nowMs); }); };

  // Freeze Date.now() and new Date() (no-arg) to fixedDateMs + nowMs
  const OrigDate = window.Date;
  function FixedDate(...args) {
    if (!(this instanceof FixedDate)) {
      return new OrigDate(baseDateMs + nowMs).toString();
    }
    if (args.length === 0) {
      return new OrigDate(baseDateMs + nowMs);
    }
    return new OrigDate(...args);
  }
  FixedDate.prototype = OrigDate.prototype;
  FixedDate.UTC = OrigDate.UTC;
  FixedDate.parse = OrigDate.parse;
  FixedDate.now = function () { return Math.floor(baseDateMs + nowMs); };
  window.Date = FixedDate;

  // Parts of a page can be sealed off in a shadow DOM (custom elements, embedded apps). The page does not list what is in
  // them, not even their animations, and a closed one is only handed to whoever makes it. So we remember each one.
  const sealed = new WeakMap(), roots = [], attach = window.Element && Element.prototype.attachShadow;
  const keep = (el, r) => { if (r && !sealed.has(el)) { sealed.set(el, r); roots.push(r); } return r; };
  const shadow = el => sealed.get(el) || (el.shadowRoot && keep(el, el.shadowRoot)) || null;
  if (attach) Element.prototype.attachShadow = function attachShadow(o) { return keep(this, attach.call(this, o)); };
  const animations = () => document.getAnimations().concat(...roots.map(r => r.host.isConnected ? r.getAnimations() : []));

  // The browser's own animations are held still and moved by the frame clock. What the page itself asked for (play,
  // pause, reverse, another speed) is remembered, so that an animation waiting for its cue keeps waiting.
  const A = window.Animation && Animation.prototype, asked = new WeakMap(), held = new WeakMap(), hold = A && A.pause;
  if (A) for (const [name, on] of [['play', true], ['reverse', true], ['pause', false]]) {
    const orig = A[name];
    A[name] = function () { asked.set(this, on); const h = held.get(this); if (h) h.on = null; return orig.call(this); };
  }
  function step(ms) {
    for (const a of animations()) {
      let h = held.get(a);
      const on = asked.has(a) ? asked.get(a) : h ? h.on !== false : a.playState !== 'paused';
      if (!h || h.on === null) {                 // new, or the page just started or stopped it: its time counts from this frame
        h = { on, last: ms, t: h || !on ? Number(a.currentTime) || 0 : 0 };
        held.set(a, h);
      }
      try {
        const end = Number(a.effect && a.effect.getComputedTiming().endTime);
        if (h.done) {                            // over, unless the page set it back
          h.last = ms;
          if (a.playbackRate < 0 ? Number(a.currentTime) <= 0 : Number(a.currentTime) >= end) continue;
          h.done = false; h.t = Number(a.currentTime) || 0;
        }
        if (on) h.t = Math.max(0, h.t + (ms - h.last) * a.playbackRate);
        if (a.playbackRate < 0 || isNaN(end)) h.t = Math.min(h.t, isNaN(end) ? h.t : end);
        h.last = ms;
        if (a.playState !== 'paused') hold.call(a);
        a.currentTime = h.t;
        // an animation that is held still never ends by itself, and a page may wait for that (onfinish, finished)
        if (on && isFinite(end) && (a.playbackRate < 0 ? h.t <= 0 : h.t >= end && a.playbackRate > 0)) { a.finish(); h.done = true; }
      } catch (_) {}
    }
  }

  // The page's timers follow the same clock. In real time a picture takes far longer to make than it lasts, so a timer of
  // 200 ms would go off after a frame or two, or in between a picture and our notes about it. Timers wait until the clock
  // reaches them and then go off in order, each at its own moment. While the page loads, time stands still at 0: what
  // asks for no delay still runs at once, the rest belongs to the recording.
  const real = window.setTimeout.bind(window), unreal = window.clearTimeout.bind(window);
  const turns = [], line = new MessageChannel(), timers = new Map(), MOST = 5000;
  line.port1.onmessage = () => { const f = turns.shift(); if (f) f(); };
  const turn = () => new Promise(f => { turns.push(f); line.port2.postMessage(0); });       // lets everything that waits run first
  let started = false, next = 1e6, depth = 0;
  let mine = true;                                     // a frame from another site is out of our reach: it keeps its own timers
  try { mine = !window.top || window === window.top || !!window.parent.__motionk; } catch (_) { mine = false; }

  function fire(id) {
    const t = timers.get(id); if (!t) return;
    if (t.every === null) timers.delete(id); else { t.depth++; t.at += Math.max(t.every, t.depth > 4 ? 4 : 1); t.order = ++next; }
    const was = depth; depth = t.depth;
    try { typeof t.run === 'function' ? t.run.apply(window, t.args) : (0, eval)(String(t.run)); } catch (e) { window.reportError ? reportError(e) : console.error(e); }
    depth = was;
  }
  function later(run, delay, args, repeat) {
    let ms = Math.max(0, Math.trunc(Number(delay)) | 0);
    const d = depth + 1, id = ++next;
    if (d > 5 && started) ms = Math.max(ms, 4);        // as browsers do: a timer that keeps setting itself waits 4 ms
    timers.set(id, { run, args, at: nowMs + ms, every: repeat ? ms : null, depth: d, order: id });
    if (!started && ms <= 4 && !repeat) real(() => { if (!started) fire(id); }, ms);
    return id;
  }
  const stop = id => { if (!timers.delete(Number(id))) unreal(id); };
  if (mine) {
    window.setTimeout = function setTimeout(f, ms, ...a) { return later(f, ms, a, false); };
    window.setInterval = function setInterval(f, ms, ...a) { return later(f, ms, a, true); };
    window.clearTimeout = function clearTimeout(id) { stop(id); };
    window.clearInterval = function clearInterval(id) { stop(id); };
    if (window.requestIdleCallback) {
      const idle = window.requestIdleCallback.bind(window), un = window.cancelIdleCallback.bind(window);
      window.requestIdleCallback = function requestIdleCallback(f, o) { return started ? later(f, 1, [{ didTimeout: false, timeRemaining: () => 10 }], false) : idle(f, o); };
      window.cancelIdleCallback = function cancelIdleCallback(id) { if (!timers.delete(Number(id))) un(id); };
    }
  }
  // a task that is to wait (scheduler.postTask with a delay) waits on the same clock; one without a delay runs at once, as ever
  if (mine && window.scheduler && scheduler.postTask) {
    const post = scheduler.postTask;
    Object.getPrototypeOf(scheduler).postTask = function postTask(f, o) {
      const ms = Number(o && o.delay), sig = o && o.signal;
      if (!(ms > 0) || typeof f !== 'function' || (sig && sig.aborted)) return post.apply(this, arguments);
      return new Promise((ok, no) => {
        const off = () => { stop(id); no(sig.reason); };
        const id = later(() => { if (sig) sig.removeEventListener('abort', off); try { ok(f()); } catch (e) { no(e); } }, ms, [], false);
        if (sig) sig.addEventListener('abort', off, { once: true });
      });
    };
  }
  async function setTime(ms) {
    ms = Number(ms); started = true;
    const inside = [];
    for (let i = 0; i < window.length; i++) try { const m = window[i].__motionk; if (m && m.setTime) inside.push(m.setTime(ms)); } catch (_) {}
    for (let n = 0; n < MOST; n++) {                     // more than this in one frame: a page that never lets go, the rest waits
      let id = 0, t = null;
      for (const [k, v] of timers) if (v.at <= ms + 1e-6 && (!t || v.at < t.at || (v.at === t.at && v.order < t.order))) { id = k; t = v; }
      if (!t) break;
      nowMs = Math.max(nowMs, t.at);
      fire(id);
      await turn();
    }
    nowMs = ms;
    await Promise.all(inside);
  }

  window.__motionk = {
    setTime,
    wait: ms => new Promise(r => real(r, ms)),           // real time, for our own use
    getTime() { return nowMs; },
    join(ms, on) { nowMs = ms; started = on; },          // a worker that comes in later (worker.js)
    step,
    shadow,
    animations,
    origPerfNow,
  };
})();
