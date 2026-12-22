// MotionK: writes down what a page tells the graphics card (WebGL), so that a canvas can be moved again without the
// page's scripts. Runs before them. What is kept: every command, by canvas, cut into recorded frames by read().
(function () {
  if (window.__motionkGL) return;
  const LIMIT = { ops: 400000, bytes: 48e6 }, logs = [], blobs = [], known = new Map();
  let ops = 0, bytes = 0;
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
    const log = { canvas, kind, attrs: gl.getContextAttributes(), frames: [], now: [], gave: null, names: {}, w: canvas.width, h: canvas.height, first: [canvas.width, canvas.height] }, ids = new WeakMap();
    let n = 0;
    const places = new Map();                  // a page may look a value up again every frame and get a new object: it is still the same value
    const id = o => { if (!ids.has(o)) ids.set(o, ++n); return ids.get(o); };
    const put = (...op) => { if (++ops > LIMIT.ops) throw new Error('more commands than we keep'); log.now.push(op); };
    const note = v => v === undefined ? null : v === null || typeof v !== 'object' ? v : ArrayBuffer.isView(v) || v instanceof ArrayBuffer ? (v.byteLength <= 256 && !(v instanceof DataView) && !(v instanceof ArrayBuffer) ? { t: v.constructor.name, v: [...v] } : { b: blob(v) }) : Array.isArray(v) ? { v: v.slice() } : { o: id(v) };
    const wrap = (host, on) => {
      for (const k in host) {
        let f; try { f = host[k]; } catch (_) { continue; }
        if (typeof f !== 'function' || SKIP.test(k)) continue;
        host[k] = function (...a) {
          let args, name = k;
          if (!log.gave) try {
            if (canvas.width !== log.w || canvas.height !== log.h) put('size', null, 0, [log.w = canvas.width, log.h = canvas.height]);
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
                if (where >= 0) put('bindAttribLocation', null, on, [args[0], where, at.name]);
              }
            if (k === 'getUniformLocation' && r) {
              const key = args[0].o + ' ' + a[1];
              if (places.has(key)) ids.set(r, places.get(key)); else places.set(key, id(r));
            }
            const back = r && typeof r === 'object' ? id(r) : null;
            if (k === 'getUniformLocation' && back) log.names[back] = a[1];
            if (k !== 'getUniformLocation' || back) put(name, back, on, args);
            if (k === 'getExtension' && r && !r.__motionk) { try { Object.defineProperty(r, '__motionk', { value: 1 }); wrap(r, back); } catch (_) {} }
          } catch (e) { log.gave = e.message; }
          return r;
        };
      }
    };
    wrap(gl, 0);
    logs.push(log);
    return log;
  }

  const seen = new WeakSet(), get = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (kind, o) {
    const c = get.call(this, kind, o);
    if (c && /^(experimental-)?webgl2?$/.test(kind) && !seen.has(c)) { seen.add(c); try { watch(this, c, kind.replace('experimental-', '')); } catch (_) {} }
    return c;
  };
  const drew = log => log.frames.concat([log.now]).some(f => f.some(op => /^(draw(Arrays|Elements|Range)|clear$)/.test(op[0])));
  window.__motionkGL = {
    frame() { for (const l of logs) { l.frames.push(l.now); l.now = []; } window.__motionkGL.n++; },
    n: 0,
    has: el => logs.some(l => l.canvas === el && !l.gave && drew(l)),
    all(ids) {                                 // a canvas made late missed the first frames: its list is filled up at the front
      return { blobs, canvases: logs.filter(l => ids.get(l.canvas) !== undefined && drew(l)).map(l => ({
        id: ids.get(l.canvas), kind: l.kind, attrs: l.attrs, size: l.first, gave: l.gave, names: l.names, late: window.__motionkGL.n - l.frames.length, frames: l.gave ? [] : l.frames })) };
    },
  };
})();
