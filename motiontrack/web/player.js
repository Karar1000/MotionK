// MotionK player: moves a still copy of a page with measured motion, and nothing else.
(function (M) {
  const E = { none: p => p }, css = { ease: [.25, .1, .25, 1], 'ease-in': [.42, 0, 1, 1], 'ease-out': [0, 0, .58, 1], 'ease-in-out': [.42, 0, .58, 1] };
  const family = (n, f) => { E[n + '.in'] = f; E[n + '.out'] = p => 1 - f(1 - p); E[n + '.inOut'] = p => p < .5 ? f(2 * p) / 2 : 1 - f(2 - 2 * p) / 2; };
  [1, 2, 3, 4].forEach(k => family('power' + k, p => p ** (k + 1)));
  family('sine', p => 1 - Math.cos(p * Math.PI / 2)); family('circ', p => 1 - Math.sqrt(Math.max(0, 1 - p * p)));
  family('expo', p => 2 ** (10 * (p - 1)) * p + p ** 6 * (1 - p)); family('back', p => p * p * (2.70158 * p - 1.70158));
  const bez = (e, p) => {
    if (!e) return p; if (p <= 0) return 0; if (p >= 1) return 1; if (E[e]) return E[e](p); if (css[e]) e = css[e];
    const [a, b, c, d] = e, x = u => ((1 - 3 * c + 3 * a) * u + 3 * c - 6 * a) * u * u + 3 * a * u;
    let lo = 0, hi = 1, u = p;
    for (let k = 0; k < 30; k++) { const v = x(u); if (Math.abs(v - p) < 1e-7) break; v < p ? lo = u : hi = u; u = (lo + hi) / 2; }
    return ((1 - 3 * d + 3 * b) * u + 3 * d - 6 * b) * u * u + 3 * b * u;
  };
  const at = (c, t, raw) => {                       // the value of one channel at time t (ms)
    const s = c.s; let k = 0;
    while (k + 1 < s.length && s[k + 1][0] <= t + 1e-6) k++;
    const [t0, t1, a, b, e] = s[k];
    if (c.f === null) return t + 1e-6 < t0 ? c.v0 : a;
    const p = t1 > t0 ? Math.min(1, Math.max(0, (t - t0) / (t1 - t0))) : t + 1e-6 >= t0 ? 1 : 0, q = bez(e, p);
    if (raw) return a.map((v, n) => v + (b[n] - v) * q);
    let n = 0; return c.f.replace(/\0/g, () => { const v = a[n] + (b[n] - a[n]) * q; n++; return +v.toFixed(5); });
  };
  const make = n => {
    if (typeof n === 'string') return document.createTextNode(n);
    const e = Array.isArray(n[0]) ? document.createElementNS(...n[0]) : document.createElement(n[0]);
    n[1].forEach(([k, v]) => { try { e.setAttribute(k, v); } catch (_) {} });
    fill(e, n[2]); return e;
  };
  const fill = (e, kids) => kids.forEach(n => n[0] === '#shadow' && Array.isArray(n) ? e.attachShadow({ mode: 'open' }).append(...n[2].map(make)) : e.append(make(n)));
  // the page and every shadow DOM in it
  const el = {}, parts = [], visit = r => {
    parts.push(r);
    r.querySelectorAll('[data-kids]').forEach(e => { fill(e, JSON.parse(e.dataset.kids)); e.removeAttribute('data-kids'); });
    r.querySelectorAll('*').forEach(e => { if (e.dataset && e.dataset.mk !== undefined) el[e.dataset.mk] = e; if (e.shadowRoot) visit(e.shadowRoot); });
  };
  visit(document);
  // A shape inside an <svg> that was out of sight stays unpainted in Chrome when a script moves it into view (in the page
  // itself a CSS transition moved it, and then it is painted). Asking for another edge quality paints it again; these two look the same.
  const placed = {}, repaint = (e, id, v) => {
    const s = placed[id] || (placed[id] = { ok: !/crisp|speed/i.test(getComputedStyle(e).shapeRendering) });
    if (!s.ok || s.v === v) return;
    s.v = v; s.on = !s.on; e.style.setProperty('shape-rendering', s.on ? 'geometricPrecision' : 'auto');
  };
  const put = (id, p, v) => {
    const e = el[id]; if (!e) return;
    if (p[0] === ':') { e.style.setProperty(name(p), v); return; }
    if (p === '#scroll') {
      const [x, y] = v.split(' ').map(Number); e.style.scrollBehavior = 'auto'; e.style.scrollSnapType = 'none';
      if (e.scrollLeft !== x) e.scrollLeft = x; if (e.scrollTop !== y) e.scrollTop = y; return;
    }
    if (p === '#value') { if (/^(checkbox|radio)$/.test(e.type)) e.checked = v === 'true'; else if (e.value !== v) e.value = v; return; }
    if (p === '#shadow') { const r = e.shadowRoot, t = r && [...r.childNodes].find(n => n.nodeType === 3); if (t) t.data = v; else if (r) r.prepend(v); return; }
    if (p === '#text') { if (e.textContent !== v) e.textContent = v; } else e.style.setProperty(p, v, 'important');
    if (e.ownerSVGElement && /^(transform|translate|rotate|scale)$/.test(p)) repaint(e, id, v);
  };
  // pseudo-elements cannot be styled directly: a rule reads the value from a variable on their element
  const name = p => '--mk' + p.replace(/[:|]+/g, '-'), sheet = document.createElement('style');
  sheet.textContent = M.ch.filter(c => c.p[0] === ':').map(c => `[data-mk="${c.id}"]${c.p.split('|')[0]}{${c.p.split('|')[1]}:var(${name(c.p)})!important}`).join('\n');
  document.head.append(sheet);
  if (sheet.textContent) for (const r of parts) if (r !== document) r.append(sheet.cloneNode(true));
  M.pins.forEach(p => put(...p));
  const own = {};                                    // how an element is laid out when it is there: hiding it must not forget that
  M.ch.forEach(c => { const s = c.p === '#here' && el[c.id] && el[c.id].style; if (s) own[c.id] = [s.getPropertyValue('display'), s.getPropertyPriority('display')]; });
  const here = M.ch.filter(c => c.p === '#here'), rest = M.ch.filter(c => c.p !== '#here');
  // A canvas gets the commands the page gave it, frame by frame, with the numbers that moved read from curves.
  const data = [], bytes = i => data[i] || (data[i] = (([type, s]) => {
    const b = Uint8Array.from(atob(s), c => c.charCodeAt(0)); return type === 'ArrayBuffer' ? b.buffer : new window[type](b.buffer); })(M.gl.blobs[i]));
  // What was zipped to keep this file small is unzipped before anything is drawn.
  const zipped = M.gl ? M.gl.blobs.flatMap((b, i) => b[2] ? [i] : []) : [];
  let packed = zipped.length > 0;
  const unzip = Promise.all(zipped.map(async i => {
    const [type, s] = M.gl.blobs[i], b = await new Response(new Blob([Uint8Array.from(atob(s), c => c.charCodeAt(0))]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer();
    data[i] = type === 'ArrayBuffer' ? b : new window[type](b);
  })).then(() => { packed = false; });
  const pics = M.gl ? (M.gl.urls || []).map((u, i) => Object.assign(new Image(), (M.gl.tex || []).includes(i) && u[0] === 'h' ? { crossOrigin: 'anonymous' } : {}, { src: u })) : [], cut = {};
  // Pictures the page made with createImageBitmap are made again, the same way. Until one is there an empty picture stands in.
  const bms = M.gl ? (M.gl.bitmaps || []).map(() => new Image()) : [], making = bms.map(async (_, i) => {
    const [s, cut, how] = M.gl.bitmaps[i];
    try { if ('u' in s) await pics[s.u].decode(); else await unzip; bms[i] = await createImageBitmap('u' in s ? pics[s.u] : new Blob([bytes(s.b)], { type: s.type }), ...(cut || []), how); } catch (_) {}
  });
  const picture = ([b, w, h]) => {            // pixels that were copied, as something that can be drawn
    if (cut[b]) return cut[b];
    const c = document.createElement('canvas'); c.width = w; c.height = h;
    c.getContext('2d').putImageData(new ImageData(new Uint8ClampedArray(bytes(b).buffer), w, h), 0, 0); return cut[b] = c;
  };
  const read = (c, t, raw) => { if (c.ms) t = Math.floor(t); const m = c.memo; if (m && m[0] === t) return m[1]; const v = at(c, t, raw); c.memo = [t, v]; return v; };
  const stage = g => {
    let gl, objs, fb, now = -1;
    const flat = g.kind === '2d', is2d = o => flat && !(o instanceof WebGLRenderingContext || o instanceof WebGL2RenderingContext || (o && o.__gl));
    // 2D: a drawing command, a setting (=fillStyle), or the making of a helper (another canvas, a path)
    const paint = ([name, back, on, args, cut], t, j, show, part, free) => {
      if (cut && part && cut.includes(j)) { t -= part * M.dt; part = 0; free = t; }     // it jumps to the next frame's place, it does not move there
      if (name === 'size') { const c = on ? objs[on].canvas : el[g.id]; [c.width, c.height] = 'k' in Object(args[0]) || 'k' in Object(args[1]) ? args.map(v => v && v.k ? v.k[j] : v) : args; return; }
      if (name === 'canvas') { const c = document.createElement('canvas'); [c.width, c.height] = args.slice(2); objs[back] = c.getContext(args[0], args[1]); return; }
      if (!on && !show && /^(drawImage|clearRect|fill(Rect|Text)?|stroke(Rect|Text)?|putImageData)$/.test(name)) return;
      const one = v => {
        if (v === null || typeof v !== 'object') return v;
        if ('c' in v) { const c = g.ch[v.c], u = c.kind === 'eased' ? free : t; return 'i' in v ? read(c, u, 1)[v.i] : read(c, u); }
        if ('k' in v) return v.l && part && j + 1 < v.k.length ? v.k[j] + (v.k[j + 1] - v.k[j]) * part : one(v.k[j]);
        if ('o' in v) return objs[v.o]; if ('s' in v) return objs[v.s].canvas; if ('u' in v) return pics[v.u]; if ('bm' in v) return bms[v.bm]; if ('p' in v) return picture(v.p);
        if ('d' in v) return new ImageData(new Uint8ClampedArray(bytes(v.d[0]).buffer), v.d[1], v.d[2]);
        return 'm' in v ? new DOMMatrix(v.m) : v.v;
      };
      const a = args.map(one);
      if (name === 'Path2D') { objs[back] = new Path2D(...a); return; }
      const host = on ? objs[on] : gl; if (!host) return;
      if (name[0] === '=') { host[name.slice(1)] = a[0]; return; }
      if (!host[name]) return;
      try { const r = host[name](...a); if (back) objs[back] = r; } catch (_) {}      // a picture that did not load
    };
    const F = g.drawn.length, seg = k => g.segs.findLast(s => s.at <= k);
    const give = (op, t, j, show, part, free = t) => {
      const [name, back, on, args] = op;
      if (name === 'canvas' || name === 'Path2D' || (on ? is2d(objs[on]) : flat)) return paint(op, t, j, show, part, free);
      if (on && name === 'size') { [objs[on].canvas.width, objs[on].canvas.height] = args; return; }
      if (name === 'size') { [el[g.id].width, el[g.id].height] = args; return; }
      const host = on ? objs[on] : gl; if (!host || !host[name]) return;
      const a = (args || []).flatMap(v => v === null || typeof v !== 'object' ? [v] : 'o' in v ? [objs[v.o] || null] : 'b' in v ? [bytes(v.b)] : 'u' in v ? [pics[v.u]] : 'bm' in v ? [bms[v.bm]] : 'v' in v ? [v.t ? new window[v.t](v.v) : v.v] :
        'k' in v ? (w => [w !== null && typeof w === 'object' ? 'b' in w ? bytes(w.b) : 'u' in w ? pics[w.u] : 'bm' in w ? bms[w.bm] : w.t ? new window[w.t](w.v) : w.v : w])(v.k[j]) : /v$/.test(name) ? [new Float32Array(at(g.ch[v.c], t, 1))] : at(g.ch[v.c], t, 1));
      if (name === 'bindFramebuffer' && (a[0] === 0x8D40 || a[0] === 0x8CA9)) fb = a[1];
      if (!show && !fb && /^(draw(Arrays|Elements|Range)|clear$)/.test(name)) return;
      const r = host[name](...a); if (back) objs[back] = r;
    };
    const start = () => {
      if (gl) { const old = el[g.id], x = gl.getExtension && gl.getExtension('WEBGL_lose_context'); el[g.id] = old.cloneNode(); old.replaceWith(el[g.id]); if (x) x.loseContext(); }
      [el[g.id].width, el[g.id].height] = g.size; objs = {}; fb = null;
      gl = el[g.id].getContext(g.kind, g.attrs); if (flat) objs[g.self] = gl; if (gl) g.setup.forEach(op => give(op, 0, 0, true)); now = 0;
    };
    // in 2D what is drawn first in this frame may be something else in the next: between two unlike frames only what follows a known easing moves on
    const run = (k, t, show) => { const s = seg(k), j = k - s.at, free = t; if (flat) t = Math.min(t, (s.at + s.n - 1) * M.dt); s.ops.forEach(op => give(op, t, j, show, t / M.dt - k, free)); };
    const keeps = s => g.keeps || (s && s.keeps);
    // a WebGL frame that builds on the last one, or that the next one builds on, is given once and at its own time
    const once = k => g.free ? !g.free[k] : keeps(seg(k));
    const go = t => {
      const k = Math.min(F - 1, Math.max(0, Math.floor(t / M.dt + 1e-6)));
      if (now < 0) start();
      if (k < now) { const s = seg(k); if (!keeps(s) && s && s === seg(now) && k > s.at) now = k - 2; else start(); }
      if (!gl) return;
      let last = k; while (last && !g.drawn[last]) last--;
      if (k === now && k && g.drawn[k] && !(flat ? keeps(seg(k)) : once(k))) run(k, t, true);
      while (now < k) { now++; run(now, now < k || (!flat && once(now)) ? now * M.dt : t, g.since ? now >= g.since[last] : now === last || g.attrs.preserveDrawingBuffer); }
    };
    go.again = () => { now = -1; };
    Object.assign(go, { g, start: () => { start(); return gl; }, run: k => run(k, k * M.dt, true) });
    return go;
  };
  const stages = M.gl ? M.gl.canvases.filter(g => el[g.id] && el[g.id].tagName === 'CANVAS').map(stage) : [];
  if ('__motionkStages' in window) window.__motionkStages = stages;       // for steady.js, while the copy is made
  let asked = 0;
  function seek(t) {
    asked = t;
    if (!packed) for (const s of stages) s(t);
    for (const c of rest) put(c.id, c.p, at(c, t));
    for (const c of here) if (at(c, t) === '0') put(c.id, 'display', 'none'); else if (!rest.some(r => r.id === c.id && r.p === 'display')) { const e = el[c.id]; e && e.style.setProperty('display', ...own[c.id]); }
    const k = Math.min(M.scroll.length - 1, Math.max(0, t / M.dt)), i = Math.floor(k), j = Math.min(M.scroll.length - 1, i + 1), f = k - i;
    scrollTo(0, M.scroll[i] + (M.scroll[j] - M.scroll[i]) * f);
  }
  if (stages.length) window.__motionkInfo = { frames: M.gl.canvases[0].drawn.length, dt: M.dt };
  window.__motionkSeek = seek; seek(0);
  const fonts = stages.length ? M.gl.canvases.flatMap(g => g.fonts || []) : [];
  // what comes over the network may never arrive; what is in this file does, however long it takes
  const inside = [unzip, ...making.filter((_, i) => 'b' in M.gl.bitmaps[i][0])];
  if (packed || pics.length || fonts.length || bms.length) window.__motionkReady = Promise.all([...inside, Promise.race([window.__motionk && window.__motionk.wait ? window.__motionk.wait(6000) : new Promise(r => setTimeout(r, 6000)), Promise.all(
    [...making, ...pics.map(p => p.decode().catch(() => {})), ...fonts.map(f => document.fonts.load(f).catch(() => {}))])])]).then(() => { stages.forEach(s => s.again()); seek(asked); });
  if (!window.__motionk && !M.hold) { let t0; const go = t => { t0 ??= t; seek(Math.min(t - t0, M.dt * (M.scroll.length - 1))); if (t - t0 < M.dt * M.scroll.length) requestAnimationFrame(go); }; Promise.resolve(window.__motionkReady).then(() => requestAnimationFrame(go)); }
})(/*MOTION*/);
