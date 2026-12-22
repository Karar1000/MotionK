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
    e.append(...n[2].map(make)); return e;
  };
  document.querySelectorAll('[data-kids]').forEach(e => { e.append(...JSON.parse(e.dataset.kids).map(make)); e.removeAttribute('data-kids'); });
  const el = {}; document.querySelectorAll('[data-mk]').forEach(e => el[e.dataset.mk] = e);
  const put = (id, p, v) => {
    const e = el[id]; if (!e) return;
    if (p[0] === ':') { e.style.setProperty(name(p), v); return; }
    if (p === '#text') { if (e.textContent !== v) e.textContent = v; } else e.style.setProperty(p, v, 'important');
  };
  // pseudo-elements cannot be styled directly: a rule reads the value from a variable on their element
  const name = p => '--mk' + p.replace(/[:|]+/g, '-'), sheet = document.createElement('style');
  sheet.textContent = M.ch.filter(c => c.p[0] === ':').map(c => `[data-mk="${c.id}"]${c.p.split('|')[0]}{${c.p.split('|')[1]}:var(${name(c.p)})!important}`).join('\n');
  document.head.append(sheet);
  M.pins.forEach(p => put(...p));
  const here = M.ch.filter(c => c.p === '#here'), rest = M.ch.filter(c => c.p !== '#here');
  // A WebGL canvas gets the commands the page gave it, frame by frame, with the numbers that moved read from curves.
  const data = [], bytes = i => data[i] || (data[i] = (([type, s]) => {
    const b = Uint8Array.from(atob(s), c => c.charCodeAt(0)); return type === 'ArrayBuffer' ? b.buffer : new window[type](b.buffer); })(M.gl.blobs[i]));
  const stage = g => {
    let gl, objs, fb, now = -1;
    const F = g.drawn.length, seg = k => g.segs.findLast(s => s.at <= k);
    const give = ([name, back, on, args], t, j, show) => {
      if (name === 'size') { [el[g.id].width, el[g.id].height] = args; return; }
      const host = on ? objs[on] : gl; if (!host || !host[name]) return;
      const a = (args || []).flatMap(v => v === null || typeof v !== 'object' ? [v] : 'o' in v ? [objs[v.o] || null] : 'b' in v ? [bytes(v.b)] : 'v' in v ? [v.t ? new window[v.t](v.v) : v.v] :
        'k' in v ? (w => [w !== null && typeof w === 'object' ? 'b' in w ? bytes(w.b) : w.t ? new window[w.t](w.v) : w.v : w])(v.k[j]) : /v$/.test(name) ? [new Float32Array(at(g.ch[v.c], t, 1))] : at(g.ch[v.c], t, 1));
      if (name === 'bindFramebuffer' && (a[0] === 0x8D40 || a[0] === 0x8CA9)) fb = a[1];
      if (!show && !fb && /^(draw(Arrays|Elements|Range)|clear$)/.test(name)) return;
      const r = host[name](...a); if (back) objs[back] = r;
    };
    const start = () => {
      if (gl) { const old = el[g.id], x = gl.getExtension('WEBGL_lose_context'); el[g.id] = old.cloneNode(); old.replaceWith(el[g.id]); if (x) x.loseContext(); }
      [el[g.id].width, el[g.id].height] = g.size; objs = {}; fb = null;
      gl = el[g.id].getContext(g.kind, g.attrs); if (gl) g.setup.forEach(op => give(op, 0, 0, true)); now = 0;
    };
    const run = (k, t, show) => { const s = seg(k); s.ops.forEach(op => give(op, t, k - s.at, show)); };
    return t => {
      const k = Math.min(F - 1, Math.max(0, Math.floor(t / M.dt + 1e-6)));
      if (now < 0) start();
      if (k < now) { const s = seg(k); if (!g.keeps && s && s === seg(now) && k > s.at) now = k - 2; else start(); }
      if (!gl) return;
      let last = k; while (last && !g.drawn[last]) last--;
      if (k === now && k && g.drawn[k] && !g.keeps) run(k, t, true);
      while (now < k) { now++; run(now, now < k ? now * M.dt : t, now === last || g.attrs.preserveDrawingBuffer); }
    };
  };
  const stages = M.gl ? M.gl.canvases.filter(g => el[g.id] && el[g.id].tagName === 'CANVAS').map(stage) : [];
  function seek(t) {
    for (const s of stages) s(t);
    for (const c of rest) put(c.id, c.p, at(c, t));
    for (const c of here) if (at(c, t) === '0') put(c.id, 'display', 'none'); else if (!rest.some(r => r.id === c.id && r.p === 'display')) { const e = el[c.id]; e && e.style.setProperty('display', M.show[c.id] || ''); }
    const k = Math.min(M.scroll.length - 1, Math.max(0, t / M.dt)), i = Math.floor(k), j = Math.min(M.scroll.length - 1, i + 1), f = k - i;
    scrollTo(0, M.scroll[i] + (M.scroll[j] - M.scroll[i]) * f);
  }
  if (stages.length) window.__motionkInfo = { frames: M.gl.canvases[0].drawn.length, dt: M.dt };
  window.__motionkSeek = seek; seek(0);
  if (!window.__motionk && !M.hold) { let t0; const go = t => { t0 ??= t; seek(Math.min(t - t0, M.dt * (M.scroll.length - 1))); if (t - t0 < M.dt * M.scroll.length) requestAnimationFrame(go); }; requestAnimationFrame(go); }
})(/*MOTION*/);
