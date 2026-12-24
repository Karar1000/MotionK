// MotionK: follows a canvas that a page hands to a worker (transferControlToOffscreen), so that what is drawn there is
// recorded like any other canvas. The worker's own script starts with AHEAD (below): it does nothing until a canvas arrives,
// then puts that worker on the page's frame clock (clock.js) and writes its drawing commands down (glwatch.js).
// A worker brings its drawing to the screen when it likes, often a frame late. So it gets a canvas that is on no screen; on
// our clock it draws, hands us the picture, and the page shows it on the real canvas within the same frame.
// A worker's script is told apart by MARK in its address; recorder.py puts AHEAD in front of it on its way to the browser.
(function () {
  const C = window.HTMLCanvasElement && HTMLCanvasElement.prototype, own = window.__motionkAhead, Real = window.Worker, hand = C && C.transferControlToOffscreen;
  if (!own || !Real || !hand || window.__motionkWorkers) return;
  delete window.__motionkAhead;
  const MARK = '__motionk_worker', context = C.getContext, from = new WeakMap(), state = new Map(), busy = new Set();      // state: a canvas element -> what we know of it
  const canvases = (v, out = [], deep = 0) => {
    if (v instanceof OffscreenCanvas) out.push(v);
    else if (v && typeof v === 'object' && deep < 5 && (Array.isArray(v) || Object.getPrototypeOf(v) === Object.prototype)) for (const k in v) canvases(v[k], out, deep + 1);
    return out;
  };
  C.transferControlToOffscreen = function transferControlToOffscreen() {
    if (state.has(this)) return hand.call(this);                   // twice: the browser says what is wrong
    const x = context.call(this, '2d'); if (!x) return hand.call(this);
    const o = new OffscreenCanvas(this.width, this.height);
    x.globalCompositeOperation = 'copy'; from.set(o, this); state.set(this, { o, x, known: {}, late: null });
    return o;
  };
  const show = (el, x, pic) => { if (el.width !== pic.width) el.width = pic.width; if (el.height !== pic.height) el.height = pic.height; x.globalCompositeOperation = 'copy'; x.drawImage(pic, 0, 0); };
  // handed on by a way of its own, a canvas is gone from the page and nobody told us where to
  const gone = s => !s.key && !s.o.width && !s.o.height && !(window.__motionkGL && window.__motionkGL.about(s.o)) ? 'drawn by a worker in a way we do not follow' : null;

  function prepare(url) {
    const u = new URL(String(url), document.baseURI);
    if (u.origin === location.origin && /^http/.test(u.protocol)) { u.search += (u.search ? '&' : '?') + MARK; return u.href; }
    if (u.protocol !== 'blob:' && u.protocol !== 'data:') return null;
    const x = new XMLHttpRequest(); x.open('GET', u.href, false); x.send();
    return URL.createObjectURL(new Blob([own, '\n', x.responseText], { type: 'text/javascript' }));
  }
  let keys = 0, now = 0, started = false, frames = 0;
  window.Worker = class Worker extends Real {
    #port = null; #asked = new Map(); #n = 0; #own = []; #over = false;
    constructor(url, o) {
      let ready = null; try { ready = prepare(url); } catch (_) {}
      super(ready || url, o);
      if (!ready) return;
      const line = new MessageChannel(); this.#port = line.port1;
      line.port1.onmessage = e => { const f = this.#asked.get(e.data.id); this.#asked.delete(e.data.id); if (f) f(e.data.back); };
      super.postMessage({ __motionk: 'line' }, [line.port2]);
    }
    postMessage(data, o) {
      const list = Array.isArray(o) ? o : (o && o.transfer) || [];
      if (this.#port && list.some(c => from.has(c))) {
        const got = canvases(data).map(c => { if (!from.has(c)) return 0; const el = from.get(c), s = Object.assign(state.get(el), { el, key: ++keys }); this.#own.push(s); return s.key; });
        if (got.some(Boolean)) { busy.add(this); super.postMessage({ __motionk: 'canvases', keys: got, now, started }); }
      }
      return super.postMessage(data, o);
    }
    // a worker that is stuck or gone must not stop the recording
    ask(what, more, ms = 20000) {
      const id = ++this.#n;
      return Promise.race([new Promise(f => { this.#asked.set(id, f); this.#port.postMessage({ id, what, ...more }); }), window.__motionk.wait(ms).then(() => null)]).then(v => { if (!v) this.lost(); return v; });
    }
    lost() { busy.delete(this); for (const s of this.#own) if (!s.all) s.gave = 'drawn by a worker that stopped answering'; }
    async end() { const all = await this.ask('all'); busy.delete(this); for (const s of this.#own) if (all) s.all = all; }
    get own() { return this.#own; }
    // the page is done with it, but what it drew is still in there
    terminate() { if (this.#over) return; this.#over = true; if (busy.has(this)) this.end().then(() => super.terminate()); else super.terminate(); }
  };

  const each = f => Promise.all([...busy].map(f)), setTime = window.__motionk.setTime;
  window.__motionk.setTime = async ms => {
    await setTime(ms); now = ms; started = true;
    await each(async w => {
      const got = await w.ask('time', { ms }); if (!got) return;
      for (const s of w.own) if (got[s.key]) { const { pic, ...known } = got[s.key]; if (s.late === null) s.late = frames; s.known = known; if (pic) { show(s.el, s.x, pic); pic.close(); } }
    });
    frames++;
  };
  const here = f => { const gl = window.__motionkGL; if (gl) for (const [el, s] of state) if (!s.key && gl.about(s.o)) f(el, s, gl); };      // those the page draws on itself
  window.__motionkWorkers = {
    show() { here((el, s, gl) => { if (gl.fresh(s.o, true)) show(el, s.x, s.o); }); },
    // after the picture: the browser would now empty a canvas that does not keep its drawing
    after() { here((el, s, gl) => { if (gl.fresh(s.o) === 2) s.o.transferToImageBitmap().close(); }); },
    name(ids) { here((el, s) => { if (ids.has(el)) ids.set(s.o, ids.get(el)); }); },
    // a worker's canvas that we can copy, as far as we know now
    can(el) { const s = state.get(el); if (!s) return false; const a = !s.key && window.__motionkGL && window.__motionkGL.about(s.o); return !s.gave && !s.known.gave && !gone(s) && !(a && a.gave); },
    // everything the workers wrote down, put together with what the page itself drew (G)
    async add(G, ids) {
      await each(w => w.end());
      const moved = new Map();                       // one worker's data goes in once, behind what is there
      const shift = (v, at) => Array.isArray(v) ? v.map(x => shift(x, at)) : v && typeof v === 'object' ?
        'b' in v ? { ...v, b: v.b + at.b } : 'u' in v ? { ...v, u: v.u + at.u } : 'bm' in v ? { ...v, bm: v.bm + at.bm } : 'p' in v ? { ...v, p: [v.p[0] + at.b, ...v.p.slice(1)] } : 'd' in v ? { ...v, d: [v.d[0] + at.b, ...v.d.slice(1)] } : v : v;
      for (const [el, s] of state) {
        const id = ids.get(el); if (id === undefined || (!s.key && !gone(s))) continue;
        const c = s.all && s.all.canvases.find(c => c.id === s.key), why = s.gave || gone(s) || (c && c.gave);
        if (why || !c) { if (why || s.known.drew) G.canvases.push({ id, kind: 'worker', attrs: {}, size: [1, 1], gave: why || 'drawn by a worker we could not read', names: {}, rest: [], frames: [] }); continue; }
        if (!moved.has(s.all)) {
          const at = { b: G.blobs.length, u: G.urls.length, bm: G.bitmaps.length }, A = s.all;
          moved.set(A, at); G.blobs.push(...A.blobs); G.urls.push(...A.urls); G.tex.push(...A.tex.map(i => i + at.u)); G.bitmaps.push(...shift(A.bitmaps, at));
        }
        const at = moved.get(s.all), after = Math.max(0, frames - s.late - c.frames.length), empty = n => Array.from({ length: n }, () => []);
        c.frames = [...empty(s.late), ...c.frames.map(ops => ops.map(o => [o[0], o[1], o[2], shift(o[3], at)])), ...empty(after)];
        if (c.rest) c.rest = [...Array(s.late).fill(''), ...c.rest, ...Array(after).fill(c.rest[c.rest.length - 1] || '')];
        G.canvases.push({ ...c, id, late: s.late });
      }
      return G;
    },
  };
})();
/*AHEAD*/
(() => {
  if (typeof WorkerGlobalScope === 'undefined' || self.__motionkAhead) return;
  self.__motionkAhead = 1;
  self.__MOTIONK_INIT__ = /*INIT*/;
  const clock = function (window, document) {
/*CLOCK*/
  };
  const watch = function (window, document, HTMLCanvasElement, HTMLImageElement, HTMLVideoElement) {
/*GLWATCH*/
  };
  const ids = new WeakMap(), all = [], asked = new Map(); let wait = null, on = false, early = 10, last = 0;
  const draw = () => { const go = [...asked.values()]; asked.clear(); for (const f of go) try { f(performance.now()); } catch (e) { reportError(e); } };
  // Frame callbacks are ours to call. Before the recording starts a few go by, as they do on the page.
  function callbacks() {
    const wait = self.__motionk.wait;
    self.requestAnimationFrame = f => { asked.set(++last, f); if (!on && early > 0) wait(16).then(() => { if (!on && early-- > 0) draw(); }); return last; };
    self.cancelAnimationFrame = n => { asked.delete(n); };
  }
  const find = (v, out = [], deep = 0) => {
    if (v instanceof OffscreenCanvas) out.push(v);
    else if (v && typeof v === 'object' && deep < 5 && (Array.isArray(v) || Object.getPrototypeOf(v) === Object.prototype)) for (const k in v) find(v[k], out, deep + 1);
    return out;
  };
  const answer = {
    // one frame: the timers up to now, the frame callbacks, and the picture they leave
    async time({ ms }) {
      const out = {}, gl = self.__motionkGL; if (!gl) return out;
      on = true; await self.__motionk.setTime(ms); draw(); await null;
      for (const c of all) {
        const a = gl.about(c); if (!a) continue;
        const how = gl.fresh(c); out[ids.get(c)] = a;
        if (how) try { a.pic = how === 2 ? c.transferToImageBitmap() : await createImageBitmap(c); } catch (_) {}
      }
      gl.frame();
      return out;
    },
    all() { return self.__motionkGL ? self.__motionkGL.all(ids) : { canvases: [] }; },
  };
  self.addEventListener('message', e => {
    const d = e.data, what = d && typeof d === 'object' && d.__motionk;
    if (what === 'line') { const p = e.ports[0]; p.onmessage = async m => { let back = null; try { back = await answer[m.data.what](m.data); } catch (_) {} p.postMessage({ id: m.data.id, back }, back && m.data.what === 'time' ? Object.values(back).map(a => a.pic).filter(Boolean) : []); }; }
    else if (what === 'canvases') {
      wait = d.keys;
      if (!self.__motionkGL) {
        const none = class {}, C = class {}; C.prototype.getContext = OffscreenCanvas.prototype.getContext;
        const doc = { createElement: () => new OffscreenCanvas(1, 1), getAnimations: () => [] };
        clock(self, doc); self.__motionk.join(d.now, d.started); callbacks();
        watch(self, doc, C, none, none);
      }
    } else { if (wait) { find(d).forEach((c, k) => { if (wait[k]) { ids.set(c, wait[k]); all.push(c); } }); wait = null; } return; }
    e.stopImmediatePropagation();
  });
})();
