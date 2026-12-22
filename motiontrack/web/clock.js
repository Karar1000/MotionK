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

  // The browser's own animations are held still and moved by the frame clock. What the page itself asked for (play,
  // pause, reverse, another speed) is remembered, so that an animation waiting for its cue keeps waiting.
  const A = window.Animation && Animation.prototype, asked = new WeakMap(), held = new WeakMap(), hold = A && A.pause;
  if (A) for (const [name, on] of [['play', true], ['reverse', true], ['pause', false]]) {
    const orig = A[name];
    A[name] = function () { asked.set(this, on); const h = held.get(this); if (h) h.on = null; return orig.call(this); };
  }
  function step(ms) {
    for (const a of document.getAnimations()) {
      let h = held.get(a);
      const on = asked.has(a) ? asked.get(a) : h ? h.on !== false : a.playState !== 'paused';
      if (!h || h.on === null) {                 // new, or the page just started or stopped it: its time counts from this frame
        h = { on, last: ms, t: h || !on ? Number(a.currentTime) || 0 : 0 };
        held.set(a, h);
      }
      try {
        const end = Number(a.effect && a.effect.getComputedTiming().endTime);
        if (on) h.t = Math.max(0, h.t + (ms - h.last) * a.playbackRate);
        if (a.playbackRate < 0 || isNaN(end)) h.t = Math.min(h.t, isNaN(end) ? h.t : end);
        h.last = ms;
        if (a.playState !== 'paused') hold.call(a);
        a.currentTime = h.t;
      } catch (_) {}
    }
  }

  window.__motionk = {
    setTime(ms) { nowMs = Number(ms); },
    getTime() { return nowMs; },
    step,
    origPerfNow,
  };
})();
