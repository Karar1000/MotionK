// MotionK: writes down how a page draws on its canvases (WebGL and 2D), so that a canvas can be moved again without the
// page's scripts. Runs before them. What is kept: every command, by canvas, cut into recorded frames by read().
(function () {
  if (window.__motionkGL) return;
  const LIMIT = { ops: 600000, all: 1500000, bytes: 48e6 }, logs = [], blobs = [], known = new Map(), urls = [], names = {}, ids = new WeakMap(), of = new WeakMap();
  let ops = 0, bytes = 0, n = 0;
  const id = o => { if (!ids.has(o)) ids.set(o, ++n); return ids.get(o); };
  const DRAW = /^(draw(Arrays|Elements|Range|Image)|clear$|clearRect$|fill(Rect|Text)?$|stroke(Rect|Text)?$|putImageData$)/;
  // every command goes in a log: `now` is the frame being recorded, `list` the canvas's whole story (for others that draw from it)
  const put = (log, ...op) => { if (++ops > LIMIT.all || log.list.length > LIMIT.ops) throw new Error('more commands than we keep'); log.now.push(op); log.list.push(op); if (!op[2] && DRAW.test(op[0])) log.drew = true; };
  const SKIP = /^(is[A-Z]|get(?!Extension$|UniformLocation$)|checkFramebufferStatus|readPixels|finish$|flush$|makeXRCompatible|hint$|validateProgram)/;

  function blob(view) {                         // the same data is kept once
    const b = view instanceof ArrayBuffer || (window.SharedArrayBuffer && view instanceof SharedArrayBuffer) ? new Uint8Array(view) : new Uint8Array(view.buffer, view.byteOffset, view.byteLength);
    let h1 = 5381, h2 = 52711;
    for (let i = 0; i < b.length; i++) { h1 = Math.imul(h1, 33) ^ b[i]; h2 = Math.imul(h2, 31) + b[i] | 0; }
    const type = ArrayBuffer.isView(view) ? view.constructor.name : 'ArrayBuffer', key = `${type}:${b.length}:${h1}:${h2}`;
    if (known.has(key)) return known.get(key);
    if ((bytes += b.length) > LIMIT.bytes) throw new Error('more data than we keep');
    let s = ''; for (let i = 0; i < b.length; i += 32768) s += String.fromCharCode(...b.subarray(i, i + 32768));
    blobs.push([type, btoa(s)]); known.set(key, blobs.length - 1);
    return blobs.length - 1;
  }

  function pixels(src, format) {                // a picture used as a texture, as plain numbers
    const w = src.naturalWidth || src.videoWidth || src.width, h = src.naturalHeight || src.videoHeight || src.height;
    const c = document.createElement('canvas'); c.width = w; c.height = h;
    const x = get.call(c, '2d', { willReadFrequently: true });
    if (src instanceof ImageData) x.putImageData(src, 0, 0); else x.drawImage(src, 0, 0);
    let d = new Uint8Array(x.getImageData(0, 0, w, h).data.buffer);
    if (format === 0x1907) { const o = new Uint8Array(w * h * 3); for (let i = 0, j = 0; i < d.length; i += 4) { o[j++] = d[i]; o[j++] = d[i + 1]; o[j++] = d[i + 2]; } d = o; }
    else if (format !== 0x1908) throw new Error('a texture format we do not copy');
    return [w, h, { b: blob(d) }];
  }

  function watch(canvas, gl, kind) {
    const log = { canvas, kind, attrs: gl.getContextAttributes(), frames: [], now: [], list: [], self: id(gl), gave: null, w: canvas.width, h: canvas.height, first: [canvas.width, canvas.height] };
    const places = new Map();                  // a page may look a value up again every frame and get a new object: it is still the same value
    const note = v => v === undefined ? null : v === null || typeof v !== 'object' ? v : ArrayBuffer.isView(v) || v instanceof ArrayBuffer ? (v.byteLength <= 256 && !(v instanceof DataView) && !(v instanceof ArrayBuffer) ? { t: v.constructor.name, v: [...v] } : { b: blob(v) }) : Array.isArray(v) ? { v: v.slice() } : { o: id(v) };
    const wrap = (host, on) => {
      for (const k in host) {
        let f; try { f = host[k]; } catch (_) { continue; }
        if (typeof f !== 'function' || SKIP.test(k)) continue;
        host[k] = function (...a) {
          let args, name = k;
          if (!log.gave) try {
            if (canvas.width !== log.w || canvas.height !== log.h) put(log, 'size', null, 0, [log.w = canvas.width, log.h = canvas.height]);
            const last = a[a.length - 1];
            if (/^tex(Sub)?Image[23]D$/.test(k) && last && typeof last === 'object' && !ArrayBuffer.isView(last)) {
              if (last instanceof HTMLVideoElement) throw new Error('a video used as a texture');
              if (a[a.length - 2] !== 0x1401 || k.endsWith('3D')) throw new Error('a texture type we do not copy');
              const [w, h, data] = pixels(last, a[a.length - 3]);
              const sub = k === 'texSubImage2D', wide = a.length > (sub ? 7 : 6);
              args = sub ? [...a.slice(0, 4), wide ? a[4] : w, wide ? a[5] : h, a[a.length - 3], a[a.length - 2], data] : [...a.slice(0, 3), wide ? a[3] : w, wide ? a[4] : h, 0, a[a.length - 3], a[a.length - 2], data];
              if (wide && (args[sub ? 4 : 3] !== w || args[sub ? 5 : 4] !== h)) throw new Error('part of a picture used as a texture');
            } else args = a.map(note);
          } catch (e) { log.gave = e.message; }
          const r = f.apply(host, a);
          if (!log.gave) try {
            if (k === 'linkProgram' && gl.getProgramParameter(a[0], gl.LINK_STATUS))      // so that another computer numbers them the same
              for (let i = gl.getProgramParameter(a[0], gl.ACTIVE_ATTRIBUTES) - 1; i >= 0; i--) {
                const at = gl.getActiveAttrib(a[0], i), where = gl.getAttribLocation(a[0], at.name);
                if (where >= 0) put(log, 'bindAttribLocation', null, on, [args[0], where, at.name]);
              }
            if (k === 'getUniformLocation' && r) {
              const key = args[0].o + ' ' + a[1];
              if (places.has(key)) ids.set(r, places.get(key)); else places.set(key, id(r));
            }
            const back = r && typeof r === 'object' ? id(r) : null;
            if (k === 'getUniformLocation' && back) names[back] = a[1];
            if (k !== 'getUniformLocation' || back) put(log, name, back, on, args);
            if (k === 'getExtension' && r && !r.__motionk) { try { Object.defineProperty(r, '__motionk', { value: 1 }); wrap(r, back); } catch (_) {} }
          } catch (e) { log.gave = e.message; }
          return r;
        };
      }
    };
    wrap(gl, 0);
    logs.push(log); of.set(canvas, log);
  }

  // ---- 2D: the same, but a canvas also draws with other things: pictures, paths, and canvases that are never shown
  const story = new WeakMap(), P = window.Path2D;                  // a path's commands, for every canvas that uses it
  const plain = v => v === null || typeof v !== 'object' ? v === undefined ? null : v : v instanceof P ? { o: id(v) } : ArrayBuffer.isView(v) || Array.isArray(v) ? { v: [...v] } : 'a' in v && 'f' in v ? { m: [v.a, v.b, v.c, v.d, v.e, v.f] } : null;
  if (P) {
    window.Path2D = class Path2D extends P {
      constructor(...a) { super(...a); story.set(this, [['Path2D', id(this), 0, a.map(plain), a[0]]]); }
    };
    for (const k of Object.getOwnPropertyNames(P.prototype)) {
      const f = P.prototype[k]; if (typeof f !== 'function' || k === 'constructor') continue;
      P.prototype[k] = function (...a) { const s = story.get(this); if (s) s.push([k, null, id(this), a.map(plain), a[0]]); return f.apply(this, a); };
    }
  }
  const still = new WeakMap();                                     // pictures that never change are read once
  function picture(v) {
    if (v instanceof HTMLImageElement || (window.SVGImageElement && v instanceof SVGImageElement)) {
      const u = v.currentSrc || v.src || (v.href && v.href.baseVal) || '';
      if (/^(https?|data):/.test(u)) { let i = urls.indexOf(u); if (i < 0) i = urls.push(u) - 1; return { u: i }; }
    }
    if (still.has(v)) return still.get(v);
    const [w, h, d] = pixels(v, 0x1908), out = { p: [d.b, w, h] };
    still.set(v, out); return out;
  }

  function watch2d(canvas, ctx) {
    const log = { canvas, kind: '2d', attrs: ctx.getContextAttributes ? ctx.getContextAttributes() : {}, frames: [], now: [], list: [], self: id(ctx), gave: null, w: canvas.width, h: canvas.height, first: [canvas.width, canvas.height], rest: [] };
    const had = new Map(), proto = Object.getPrototypeOf(ctx), mine = new WeakSet();
    let clip = false, stack = [], busy = false;
    const tell = (...op) => put(log, ...op);
    function pull(src) {                       // everything another canvas did since we last drew from it, as our own commands
      if (src === log) return;
      if (src.gave) throw new Error(src.gave);
      let k = had.get(src);
      if (k === undefined) { tell('canvas', src.self, 0, [src.kind, src.attrs, ...src.first]); k = 0; }
      for (; k < src.list.length; k++) { const o = src.list[k]; tell(o[0], o[1], o[2] || (o[0] === 'canvas' || o[0] === 'Path2D' ? 0 : src.self), o[3]); }
      had.set(src, k);
    }
    function path(v) {
      const s = story.get(v); if (!s) throw new Error('a path we did not see being made');
      let k = had.get(v) || 0;
      for (; k < s.length; k++) { if (s[k][4] instanceof P) path(s[k][4]); tell(...s[k].slice(0, 4)); }
      had.set(v, k);
    }
    const note = v => {
      if (v === undefined) return null;
      if (v === null || typeof v !== 'object') return v;
      if (v instanceof HTMLCanvasElement || (window.OffscreenCanvas && v instanceof OffscreenCanvas)) { const s = of.get(v); if (!s) return { p: [pixels(v, 0x1908)[2].b, v.width, v.height] }; pull(s); return { s: s.self }; }
      if (v instanceof HTMLVideoElement || (window.VideoFrame && v instanceof VideoFrame)) throw new Error('a video drawn on a canvas');
      if (v instanceof ImageData) return { d: [blob(v.data), v.width, v.height] };
      if (v instanceof HTMLImageElement || v instanceof ImageBitmap || (window.SVGImageElement && v instanceof SVGImageElement)) return picture(v);
      if (P && v instanceof P) { path(v); return { o: id(v) }; }
      if (v instanceof CanvasGradient || v instanceof CanvasPattern) { if (!mine.has(v)) throw new Error('a gradient or pattern made by another canvas'); return { o: id(v) }; }
      const q = plain(v); if (q === null) throw new Error('something drawn that we do not know');
      return q;
    };
    const covers = (x, y, w, h) => {           // does this rectangle hide all that was there?
      const m = ctx.getTransform(); if (clip || m.b || m.c) return false;
      const X = [m.a * x + m.e, m.a * (x + w) + m.e], Y = [m.d * y + m.f, m.d * (y + h) + m.f], e = .01;
      return Math.min(...X) <= e && Math.min(...Y) <= e && Math.max(...X) >= canvas.width - e && Math.max(...Y) >= canvas.height - e;
    };
    const attempt = f => { if (log.gave || busy) return; busy = true; try { f(); } catch (e) { log.gave = e.message; log.list = []; log.now = []; } busy = false; };
    const resized = () => attempt(() => { tell('size', null, 0, [log.w = canvas.width, log.h = canvas.height]); clip = false; stack = []; });
    const fresh = () => { if (canvas.width !== log.w || canvas.height !== log.h) { busy = false; resized(); busy = true; } };
    for (const k of Object.getOwnPropertyNames(proto)) {
      const d = Object.getOwnPropertyDescriptor(proto, k);
      if (d.set) {
        Object.defineProperty(ctx, k, { configurable: true, enumerable: true, get: () => d.get.call(ctx), set(v) { attempt(() => { fresh(); tell('=' + k, null, 0, [note(v)]); }); d.set.call(ctx, v); } });
      } else if (typeof d.value === 'function' && k !== 'constructor' && !/^(get|is|measure|createImageData|drawFocus|scrollPath)/.test(k)) {
        const f = d.value;
        ctx[k] = function (...a) {
          let args;
          attempt(() => {
            fresh(); args = a.map(note);
            if ((k === 'clearRect' && covers(...a)) || k === 'reset' || (k === 'fillRect' && ctx.globalAlpha === 1 && /^(source-over|copy)$/.test(ctx.globalCompositeOperation) && (!ctx.filter || ctx.filter === 'none') && String(ctx.fillStyle)[0] === '#' && covers(...a))) tell('whole', null, 0, []);
            if (k === 'save') stack.push(clip); else if (k === 'restore' && stack.length) clip = stack.pop(); else if (k === 'clip') clip = true; else if (k === 'reset') { clip = false; stack = []; }
          });
          const r = f.apply(ctx, a);
          attempt(() => {
            const made = r && typeof r === 'object' ? id(r) : null;
            tell(k, made, 0, args);
            if (made) { mine.add(r); for (const m of ['addColorStop', 'setTransform']) if (typeof r[m] === 'function') { const g = r[m]; r[m] = function (...b) { attempt(() => tell(m, null, made, b.map(note))); return g.apply(r, b); }; } }
          });
          return r;
        };
      }
    }
    // setting the size wipes a canvas, also when the size stays the same
    for (const k of ['width', 'height']) {
      const d = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(canvas), k);
      if (d && d.set) Object.defineProperty(canvas, k, { configurable: true, enumerable: true, get: () => d.get.call(canvas), set(v) { d.set.call(canvas, v); resized(); } });
    }
    log.settle = () => { const m = ctx.getTransform(); log.rest.push([m.a, m.b, m.c, m.d, m.e, m.f, stack.length, +clip].join()); };
    logs.push(log); of.set(canvas, log);
  }

  const seen = new WeakSet(), get = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind, o) {
    const c = get.call(this, kind, o);
    if (c && /^(experimental-)?webgl2?$/.test(kind) && !seen.has(c)) { seen.add(c); try { watch(this, c, kind.replace('experimental-', '')); } catch (_) {} }
    if (c && kind === '2d' && !seen.has(c)) { seen.add(c); try { watch2d(this, c); } catch (_) {} }
    return c;
  };
  if (window.OffscreenCanvas) {                 // one that is used as a helper on the page itself; in a worker we do not see it
    const off = OffscreenCanvas.prototype.getContext;
    OffscreenCanvas.prototype.getContext = function (kind, o) {
      const c = off.call(this, kind, o);
      if (c && !seen.has(c) && /^(2d|webgl2?)$/.test(kind)) { seen.add(c); try { kind === '2d' ? watch2d(this, c) : watch(this, c, kind); } catch (_) {} }
      return c;
    };
  }
  const drew = log => log.drew;
  window.__motionkGL = {
    frame() { for (const l of logs) { l.frames.push(l.now); l.now = []; if (l.settle) l.settle(); } window.__motionkGL.n++; },
    n: 0,
    has: el => logs.some(l => l.canvas === el && !l.gave && drew(l)),
    all(ids) {                                 // a canvas made late missed the first frames: its list is filled up at the front
      return { blobs, urls, canvases: logs.filter(l => ids.get(l.canvas) !== undefined && drew(l)).map(l => ({
        id: ids.get(l.canvas), kind: l.kind, attrs: l.attrs, size: l.first, gave: l.gave, names, self: l.self, rest: l.rest, late: window.__motionkGL.n - l.frames.length, frames: l.gave ? [] : l.frames })) };
    },
  };
})();
