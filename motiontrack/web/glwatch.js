// MotionK: writes down how a page draws on its canvases (WebGL and 2D), so that a canvas can be moved again without the
// page's scripts. Runs before them. What is kept: every command, by canvas, cut into recorded frames by read().
(function () {
  if (window.__motionkGL) return;
  const LIMIT = { ops: 600000, all: 1500000, bytes: 160e6, film: 40e6 }, logs = [], tex = new Set(), blobs = [], known = new Map(), urls = [], names = {}, ids = new WeakMap(), of = new WeakMap();
  let ops = 0, bytes = 0, film = 0, n = 0;
  const id = o => { if (!ids.has(o)) ids.set(o, ++n); return ids.get(o); };
  const DRAW = /^(draw(Arrays|Elements|Range|Image)|clear$|clearRect$|fill(Rect|Text)?$|stroke(Rect|Text)?$|putImageData$)/;
  // every command goes in a log: `now` is the frame being recorded, `list` the canvas's whole story (for others that draw from it)
  const put = (log, ...op) => { if (++ops > LIMIT.all || log.list.length > LIMIT.ops) throw new Error('more commands than we keep'); log.now.push(op); log.list.push(op); if (!op[2] && DRAW.test(op[0])) log.drew = log.fresh = true; };
  const SKIP = /^(is[A-Z]|get(?!Extension$|UniformLocation$)|checkFramebufferStatus|readPixels|finish$|flush$|makeXRCompatible|hint$|validateProgram)/;

  function blob(view) {                         // the same data is kept once
    const b = view instanceof ArrayBuffer || (window.SharedArrayBuffer && view instanceof SharedArrayBuffer) ? new Uint8Array(view) : new Uint8Array(view.buffer, view.byteOffset, view.byteLength);
    let h1 = 5381, h2 = 52711;
    for (let i = 0; i < b.length; i++) { h1 = Math.imul(h1, 33) ^ b[i]; h2 = Math.imul(h2, 31) + b[i] | 0; }
    const type = ArrayBuffer.isView(view) ? view.constructor.name : 'ArrayBuffer', key = `${type}:${b.length}:${h1}:${h2}`;
    if (known.has(key)) return known.get(key);
    if ((bytes += b.length) > LIMIT.bytes) throw new Error('more data than we keep');
    blobs.push([type, b.slice()]); known.set(key, blobs.length - 1);
    return blobs.length - 1;
  }

  // A picture or video given to WebGL as it is. A picture: its address, and replica.py puts the file itself in our copy
  // (as plain numbers it is fifty times the size). A video: each frame it showed. Once there are too many it stands still.
  // A video runs on while we look at it, so the page is given the very frame we kept (frame).
  const shots = new WeakMap();
  function texture(v, log) {
    if (window.ImageBitmap && v instanceof ImageBitmap) { if (!v.width) return null; const b = bitmap(v); return b ? { pic: b } : undefined; }
    if (v instanceof HTMLImageElement) {
      if (!v.complete || !v.naturalWidth) return null;             // not loaded: the browser draws nothing either
      const u = v.currentSrc || v.src; if (!/^(https?|data):/.test(u)) return undefined;
      let i = urls.indexOf(u); if (i < 0) i = urls.push(u) - 1; tex.add(i); return { pic: { u: i } };
    }
    if (!(v instanceof HTMLVideoElement)) return undefined;
    if (v.readyState < 2 || !v.videoWidth) return null;
    const last = shots.get(v), key = window.__motionkGL.n;             // not by its currentTime: that can stand still while the picture moves on
    if (last && last.key === key) return last;
    if (film > LIMIT.film && last) { log.note = 'a video in it stands still from the moment we had kept enough of it'; return { pic: last.pic }; }
    const c = document.createElement('canvas'); c.width = v.videoWidth; c.height = v.videoHeight;
    get.call(c, '2d').drawImage(v, 0, 0);
    const s = document.createElement('canvas'); s.width = s.height = 16;
    const x = get.call(s, '2d'); x.drawImage(c, 0, 0, 16, 16);
    const clear = x.getImageData(0, 0, 16, 16).data.some((a, i) => i % 4 === 3 && a < 250);
    const u = c.toDataURL(clear ? 'image/webp' : 'image/jpeg', .85), same = last && urls[last.pic.u] === u, got = { key, pic: same ? last.pic : { u: urls.push(u) - 1 }, frame: c };
    if (!same) film += u.length; shots.set(v, got); return got;
  }

  // An ImageBitmap no longer knows where it came from, and as plain numbers the pictures of one 3D model are more than we
  // keep. So when a page makes one from a file (as three.js does for a .glb) or a picture, we remember that and how it was
  // made, and the player makes it again.
  const born = new WeakMap(), bitmaps = [], make = window.createImageBitmap, HOW = ['imageOrientation', 'premultiplyAlpha', 'colorSpaceConversion', 'resizeWidth', 'resizeHeight', 'resizeQuality'];
  if (make) window.createImageBitmap = function createImageBitmap(...a) {
    const src = a[0], from = src instanceof Blob ? { type: src.type } : src instanceof HTMLImageElement && /^(https?|data):/.test(src.currentSrc || src.src) ? { url: src.currentSrc || src.src } : null;
    const got = make.apply(window, a);
    if (!from) return got;
    const o = a.length === 2 || a.length === 6 ? a[a.length - 1] : null, how = {};
    if (o) for (const k of HOW) if (o[k] !== undefined) how[k] = o[k];
    from.how = [a.length > 4 ? a.slice(1, 5).map(Number) : null, how];
    const data = from.url ? null : src.arrayBuffer().catch(() => null);
    return got.then(async b => { from.data = await data; if (from.url || from.data) born.set(b, from); return b; });
  };
  function bitmap(v) {                          // {bm: n}, the n-th bitmap the player has to make, or null
    const f = born.get(v); if (!f) return null;
    if (f.n === undefined) {
      let s;
      if (f.url) { let i = urls.indexOf(f.url); if (i < 0) i = urls.push(f.url) - 1; tex.add(i); s = { u: i }; } else s = { b: blob(f.data), type: f.type };
      const all = [s, ...f.how], key = JSON.stringify(all), had = bitmaps.findIndex(b => JSON.stringify(b) === key);
      f.n = had < 0 ? bitmaps.push(all) - 1 : had; f.data = null;
    }
    return { bm: f.n };
  }
  let lab = null;                               // what WebGL itself receives from a bitmap: a 2D canvas would change half clear colours
  function received(v) {
    lab = lab || get.call(document.createElement('canvas'), 'webgl');
    const g = lab, t = g.createTexture(), f = g.createFramebuffer(), d = new Uint8Array(v.width * v.height * 4);
    g.bindTexture(g.TEXTURE_2D, t); g.texImage2D(g.TEXTURE_2D, 0, g.RGBA, g.RGBA, g.UNSIGNED_BYTE, v);
    g.bindFramebuffer(g.FRAMEBUFFER, f); g.framebufferTexture2D(g.FRAMEBUFFER, g.COLOR_ATTACHMENT0, g.TEXTURE_2D, t, 0);
    g.readPixels(0, 0, v.width, v.height, g.RGBA, g.UNSIGNED_BYTE, d);
    const wrong = g.getError(); g.deleteFramebuffer(f); g.deleteTexture(t);
    if (wrong) throw new Error('a bitmap we could not read');
    return d;
  }

  function pixels(src, format, gl) {            // a picture used as a texture (gl: by WebGL), as plain numbers
    const w = src.naturalWidth || src.videoWidth || src.width, h = src.naturalHeight || src.videoHeight || src.height;
    let d;
    if (gl && window.ImageBitmap && src instanceof ImageBitmap) d = received(src);
    else {
      const c = document.createElement('canvas'); c.width = w; c.height = h;
      const x = get.call(c, '2d', { willReadFrequently: true });
      if (src instanceof ImageData) x.putImageData(src, 0, 0); else x.drawImage(src, 0, 0);
      d = new Uint8Array(x.getImageData(0, 0, w, h).data.buffer);
    }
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
          let args, name = k, set = [];
          if (!log.gave) try {
            if (canvas.width !== log.w || canvas.height !== log.h) put(log, 'size', null, 0, [log.w = canvas.width, log.h = canvas.height]);
            const last = a[a.length - 1];
            if (/^tex(Sub)?Image[23]D$/.test(k) && last && typeof last === 'object' && !ArrayBuffer.isView(last)) {
              const whole = texture(last, log);
              if (whole !== undefined) { if (whole) { args = [...a.slice(0, -1), whole.pic]; if (whole.frame) a = [...a.slice(0, -1), whole.frame]; } }
              else {
              if (a[a.length - 2] !== 0x1401 || k.endsWith('3D')) throw new Error('a texture type we do not copy');
              const [w, h, data] = pixels(last, a[a.length - 3], true);
              // WebGL does not turn or multiply a bitmap, but it does so with plain numbers; and those it expects in rows of a multiple of 4
              const as = last instanceof ImageBitmap ? [[0x9240, false], [0x9241, false]] : []; if (a[a.length - 3] === 0x1907) as.push([0x0CF5, 1]);
              set = as.map(([p, v]) => [p, v, gl.getParameter(p)]).filter(([, v, was]) => v !== was);
              const sub = k === 'texSubImage2D', wide = a.length > (sub ? 7 : 6);
              args = sub ? [...a.slice(0, 4), wide ? a[4] : w, wide ? a[5] : h, a[a.length - 3], a[a.length - 2], data] : [...a.slice(0, 3), wide ? a[3] : w, wide ? a[4] : h, 0, a[a.length - 3], a[a.length - 2], data];
              if (wide && (args[sub ? 4 : 3] !== w || args[sub ? 5 : 4] !== h)) throw new Error('part of a picture used as a texture');
              }
            } else args = /^(uniform|vertexAttrib)\df$/.test(k) ? a.map(v => v === undefined ? NaN : note(v)) : a.map(note);        // no value is not 0 there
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
            for (const [p, v] of set) put(log, 'pixelStorei', null, 0, [p, v]);
            if (args && (k !== 'getUniformLocation' || back)) put(log, name, back, on, args);
            for (const [p, , was] of set) put(log, 'pixelStorei', null, 0, [p, was]);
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
  // The browser ignores a command with a number that is none (a gap in a chart), and a value that is not given at the end
  // is not 0. What we write down is what it did: the arguments that count, or null.
  const given = (k, a) => {
    a = [...a]; while (a.length && a[a.length - 1] === undefined) a.pop();
    return a.some((v, i) => typeof v === 'number' ? !isFinite(v) && !(i === 0 && /Text$/.test(k)) : v === undefined) ? null : a;
  };
  const plain = v => v === null || typeof v !== 'object' ? v === undefined ? null : v : v instanceof P ? { o: id(v) } : ArrayBuffer.isView(v) || Array.isArray(v) ? { v: [...v] } : 'a' in v && 'f' in v ? { m: [v.a, v.b, v.c, v.d, v.e, v.f] } : null;
  const step = (k, made, on, a) => { const o = [k, made, on, a.map(plain)]; if (a[0] instanceof P) { o.path = a[0]; o.end = story.has(a[0]) ? story.get(a[0]).length : 0; } return o; };
  if (P) {
    window.Path2D = class Path2D extends P {
      constructor(...a) { super(...a); story.set(this, [step('Path2D', id(this), 0, a)]); }
    };
    for (const k of Object.getOwnPropertyNames(P.prototype)) {
      const f = P.prototype[k]; if (typeof f !== 'function' || k === 'constructor') continue;
      P.prototype[k] = function (...a) { const s = story.get(this); const b = s && given(k, a); if (b) s.push(step(k, null, id(this), b)); return f.apply(this, a); };
    }
  }
  const still = new WeakMap();                                     // pictures that never change are read once
  function picture(v) {
    if (v instanceof ImageBitmap) { const b = bitmap(v); if (b) return b; }
    if (v instanceof HTMLImageElement || (window.SVGImageElement && v instanceof SVGImageElement)) {
      const u = v.currentSrc || v.src || (v.href && v.href.baseVal) || '';
      if (/^(https?|data):/.test(u)) { let i = urls.indexOf(u); if (i < 0) i = urls.push(u) - 1; return { u: i }; }
    }
    if (still.has(v)) return still.get(v);
    const [w, h, d] = pixels(v, 0x1908), out = { p: [d.b, w, h] };
    still.set(v, out); return out;
  }

  const SKIP2D = {}, states = new WeakMap();                       // a drawing context -> what we remember about it

  function watch2d(canvas, ctx) {
    const log = { canvas, kind: '2d', attrs: ctx.getContextAttributes ? ctx.getContextAttributes() : {}, frames: [], now: [], list: [], self: id(ctx), gave: null, w: canvas.width, h: canvas.height, first: [canvas.width, canvas.height], rest: [] };
    const had = new Map(), mine = new WeakSet(), S = { clip: false, stack: [] };
    let busy = false;
    const tell = (...op) => put(log, ...op);
    // What another canvas or a path did since we last drew with it becomes part of our own commands. Our own list only
    // notes that it was used, so that a canvas drawing with both of us does not get it twice.
    const only = (...op) => { if (++ops > LIMIT.all) throw new Error('more commands than we keep'); log.now.push(op); };
    const upto = (key, end) => { const k = had.get(key) || 0; if (k > end) throw new Error('hidden canvases drawn from each other in an order we do not follow'); had.set(key, end); return k; };
    function pull(src, end) {
      if (src === log) return;
      if (src.gave) throw new Error(src.gave);
      if (!had.has(src)) only('canvas', src.self, 0, [src.kind, src.attrs, ...src.first]);
      for (let k = upto(src, end); k < end; k++) { const o = src.list[k]; if (o.src) pull(o.src, o.end); else if (o.path) path(o.path, o.end); else only(o[0], o[1], o[2] || src.self, o[3]); }
    }
    function path(v, end) {
      const s = story.get(v);
      for (let k = upto(v, end); k < end; k++) { if (s[k].path) path(s[k].path, s[k].end); only(...s[k]); }
    }
    const note = v => {
      if (v === null || typeof v !== 'object') return v;
      if (v instanceof HTMLCanvasElement || (window.OffscreenCanvas && v instanceof OffscreenCanvas)) {
        const s = of.get(v); if (!s) return { p: [pixels(v, 0x1908)[2].b, v.width, v.height] };
        if (s !== log) { const end = s.list.length; pull(s, end); log.list.push({ src: s, end }); }
        return { s: s.self };
      }
      if (v instanceof HTMLVideoElement || (window.VideoFrame && v instanceof VideoFrame)) throw new Error('a video drawn on a canvas');
      if (v instanceof ImageData) return { d: [blob(v.data), v.width, v.height] };
      if (v instanceof HTMLImageElement && !(v.complete && (v.currentSrc || v.src))) throw SKIP2D;     // not loaded yet: nothing is drawn
      if (v instanceof HTMLImageElement || v instanceof ImageBitmap || (window.SVGImageElement && v instanceof SVGImageElement)) return picture(v);
      if (P && v instanceof P) { const s = story.get(v); if (!s) throw new Error('a path we did not see being made'); path(v, s.length); log.list.push({ path: v, end: s.length }); return { o: id(v) }; }
      if (v instanceof CanvasGradient || v instanceof CanvasPattern) { if (!mine.has(v)) throw new Error('a gradient or pattern made by another canvas'); return { o: id(v) }; }
      const q = plain(v); if (q === null) throw new Error('something drawn that we do not know');
      return q;
    };
    const covers = (x, y, w, h) => {           // does this rectangle hide all that was there?
      const m = place(ctx); if (S.clip || m.b || m.c) return false;
      const X = [m.a * x + m.e, m.a * (x + w) + m.e], Y = [m.d * y + m.f, m.d * (y + h) + m.f], e = .01;
      return Math.min(...X) <= e && Math.min(...Y) <= e && Math.max(...X) >= canvas.width - e && Math.max(...Y) >= canvas.height - e;
    };
    const opaque = () => ctx.globalAlpha === 1 && /^(source-over|copy)$/.test(ctx.globalCompositeOperation) && (!ctx.filter || ctx.filter === 'none') && String(ctx.fillStyle)[0] === '#';
    const attempt = f => { if (log.gave || busy) return; busy = true; try { f(); } catch (e) { if (e !== SKIP2D) { log.gave = e.message; log.list = []; log.now = []; } } busy = false; };
    const size = () => { tell('size', null, 0, [log.w = canvas.width, log.h = canvas.height]); S.clip = false; S.stack = []; };
    const fresh = () => { if (canvas.width !== log.w || canvas.height !== log.h) size(); };
    states.set(ctx, {
      set(k, v) { attempt(() => { fresh(); if (given(k, [v])) tell('=' + k, null, 0, [note(v)]); }); },
      call(k, a, f) {
        let args = null;
        attempt(() => {
          fresh(); a = given(k, a); if (!a) return;
          args = a.map(note);
          if (k === 'reset' || (k === 'clearRect' && covers(...a)) || (k === 'fillRect' && opaque() && covers(...a))) tell('whole', null, 0, []);
          if (k === 'save') S.stack.push(S.clip); else if (k === 'restore' && S.stack.length) S.clip = S.stack.pop(); else if (k === 'clip') S.clip = true; else if (k === 'reset') { S.clip = false; S.stack = []; }
        });
        const r = f();
        if (args) attempt(() => {
          const made = r && typeof r === 'object' ? id(r) : null;
          tell(k, made, 0, args);
          if (made) { mine.add(r); for (const m of ['addColorStop', 'setTransform']) if (typeof r[m] === 'function') { const g = r[m]; r[m] = function (...b) { attempt(() => tell(m, null, made, b.map(note))); return g.apply(r, b); }; } }
        });
        return r;
      },
    });
    log.resized = () => attempt(size);
    log.settle = () => { const m = place(ctx); log.rest.push([m.a, m.b, m.c, m.d, m.e, m.f, S.stack.length, +S.clip].join()); };
    logs.push(log); of.set(canvas, log);
  }

  // The commands are caught where the browser defines them, before the page's own scripts: a page may add commands or
  // replace some, and what those really draw arrives here.
  const native = [], place = ctx => native.find(([proto]) => proto.isPrototypeOf(ctx))[1].call(ctx);     // an offscreen canvas has its own set
  for (const C of [window.CanvasRenderingContext2D, window.OffscreenCanvasRenderingContext2D]) {
    const proto = C && C.prototype; if (!proto) continue;
    for (const k of Object.getOwnPropertyNames(proto)) {
      const d = Object.getOwnPropertyDescriptor(proto, k);
      if (k === 'getTransform') native.push([proto, d.value]);
      if (d.set) Object.defineProperty(proto, k, { ...d, set(v) { const s = states.get(this); if (s) s.set(k, v); d.set.call(this, v); } });
      else if (typeof d.value === 'function' && k !== 'constructor' && !/^(get|is|measure|createImageData|drawFocus|scrollPath)/.test(k)) {
        const f = d.value;
        proto[k] = { [k](...a) { const s = states.get(this); return s ? s.call(k, a, () => f.apply(this, a)) : f.apply(this, a); } }[k];
      }
    }
  }
  // setting the size wipes a canvas, also when the size stays the same
  for (const C of [window.HTMLCanvasElement, window.OffscreenCanvas]) for (const k of ['width', 'height']) {
    const d = C && Object.getOwnPropertyDescriptor(C.prototype, k);
    if (d && d.set) Object.defineProperty(C.prototype, k, { ...d, set(v) { d.set.call(this, v); const l = of.get(this); if (l && l.resized) l.resized(); } });
  }

  // As text, for a file. Pictures and shapes are mostly far smaller when zipped: what gets much smaller is, and marked with a 1.
  const text = b => { let s = ''; for (let i = 0; i < b.length; i += 32768) s += String.fromCharCode(...b.subarray(i, i + 32768)); return btoa(s); };
  async function pack(G) {
    const out = [];
    for (const [type, b] of G.blobs) {
      const z = b.length > 4096 && window.CompressionStream ? new Uint8Array(await new Response(new Blob([b]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer()) : b;
      out.push(z.length < .8 * b.length ? [type, text(z), 1] : [type, text(b)]);
    }
    return { ...G, blobs: out };
  }

  // Two ways to fill a canvas of which there are no commands to write down. It is at least said.
  function other(canvas, ctx, name, why) {
    const log = { canvas, frames: [], now: [], list: [], gave: null, first: [canvas.width, canvas.height] }, f = ctx[name];
    ctx[name] = function (...a) { log.drew = true; log.gave = why; return f.apply(this, a); };
    logs.push(log);
  }
  const seen = new WeakSet(), get = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind, o) {
    const c = get.call(this, kind, o);
    if (c && /^(experimental-)?webgl2?$/.test(kind) && !seen.has(c)) { seen.add(c); try { watch(this, c, kind.replace('experimental-', '')); } catch (_) {} }
    if (c && kind === '2d' && !seen.has(c)) { seen.add(c); try { watch2d(this, c); } catch (_) {} }
    if (c && kind === 'bitmaprenderer' && !seen.has(c)) { seen.add(c); other(this, c, 'transferFromImageBitmap', 'it shows pictures made elsewhere (bitmaprenderer)'); }
    if (c && kind === 'webgpu' && !seen.has(c)) { seen.add(c); other(this, c, 'getCurrentTexture', 'drawn with WebGPU, which we do not follow'); }
    return c;
  };
  if (window.OffscreenCanvas) {                 // one that is used as a helper on the page itself; in a worker: worker.js
    const off = OffscreenCanvas.prototype.getContext;
    OffscreenCanvas.prototype.getContext = function (kind, o) {
      const c = off.call(this, kind, o);
      if (c && !seen.has(c) && /^(2d|webgl2?)$/.test(kind)) { seen.add(c); try { kind === '2d' ? watch2d(this, c) : watch(this, c, kind); } catch (_) {} }
      return c;
    };
  }
  const drew = log => log.drew;
  window.__motionkGL = {
    // one odd canvas must not sink the whole recording
    frame() { for (const l of logs) { l.frames.push(l.now); l.now = []; if (l.settle) try { l.settle(); } catch (e) { l.gave = l.gave || e.message; } } window.__motionkGL.n++; },
    n: 0,
    has: el => logs.some(l => l.canvas === el && !l.gave && drew(l)),
    about(el) { const l = logs.find(l => l.canvas === el); return l ? { gave: l.gave, drew: !!drew(l) } : null; },
    // drawn on since we last asked? 1: yes, and it keeps its drawing. 2: yes, and it is emptied once it was shown
    fresh(el, look) { const l = logs.find(l => l.canvas === el); if (!l || !(l.fresh || l.gave)) return 0; if (!look) l.fresh = false; return l.kind === '2d' || !l.attrs || l.attrs.preserveDrawingBuffer ? 1 : 2; },
    pack,
    all(ids) {                                 // a canvas made late missed the first frames: its list is filled up at the front
      return { blobs, urls, tex: [...tex], bitmaps, canvases: logs.filter(l => ids.get(l.canvas) !== undefined && drew(l)).map(l => ({
        id: ids.get(l.canvas), kind: l.kind, attrs: l.attrs, size: l.first, gave: l.gave, note: l.note, names, self: l.self, rest: l.rest, late: window.__motionkGL.n - l.frames.length, frames: l.gave ? [] : l.frames })) };
    },
  };
})();
