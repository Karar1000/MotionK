// MotionK: may a scene that is drawn into hidden pictures first be drawn at any moment, or does it build on its last picture?
// A glow or a blur paints its pictures anew in every frame, a trail or a fluid goes on from the last ones. The commands do
// not tell: three.js never clears what it is about to paint over. So we try it: draw a frame, spoil every hidden picture it
// and the frame before used, draw it again. The same on the screen means that nothing was left over. Frames that give the
// same commands after the same commands are one kind, tried in a few places. Runs in our copy of a page (glmotion.py).
window.__motionkSteady = async (id, ms) => {
  const stage = window.__motionkStages.find(s => s.g.id === id), { g, run } = stage, F = g.drawn.length, end = performance.now() + ms;
  const SPOTS = 8, AGAIN = 4;                   // places to try each kind; how often we may start over after a frame that did build on the last
  const seg = [], alike = new Map(), like = [];
  for (const s of g.segs) {
    const key = JSON.stringify(s.ops.map(o => [o[0], o[2], (o[3] || []).map(a => a && a.o !== undefined ? a.o : typeof a === 'string' ? a : 0)]));
    if (!alike.has(key)) alike.set(key, alike.size);
    for (let k = s.at; k < s.at + s.n; k++) { seg[k] = s; like[k] = alike.get(key); }
  }
  const kinds = new Map(), kind = k => kinds.get(like[k - 1] + ' ' + like[k]);
  for (let k = 1; k < F; k++) { const n = like[k - 1] + ' ' + like[k]; if (!kinds.has(n)) kinds.set(n, { all: [], seen: 0, bad: false }); kinds.get(n).all.push(k); }
  for (const v of kinds.values()) v.left = new Set(Array.from({ length: SPOTS }, (_, j) => v.all[Math.round(j * (v.all.length - 1) / (SPOTS - 1))]));

  let gl, two, used, copied;
  const bind = (...a) => Object.getPrototypeOf(gl).bindFramebuffer.apply(gl, a);
  function open() {
    gl = stage.start(); two = !!gl.READ_FRAMEBUFFER; used = new Set(); copied = false;
    gl.bindFramebuffer = (to, f) => { if (f && to !== 0x8CA8) used.add(f); bind(to, f); };
    for (const n of ['copyTexImage2D', 'copyTexSubImage2D', 'copyTexSubImage3D']) if (gl[n]) { const f = gl[n].bind(gl); gl[n] = (...a) => { copied = true; f(...a); }; }
  }
  const errors = () => { let n = 0; while (n < 50 && gl.getError()) n++; return n; };
  function wipe(f, colour) {                    // fill one picture, whatever the page has set, and set that again
    const now = gl.getParameter(gl.FRAMEBUFFER_BINDING), was = [gl.COLOR_CLEAR_VALUE, gl.COLOR_WRITEMASK, gl.DEPTH_CLEAR_VALUE, gl.DEPTH_WRITEMASK, gl.STENCIL_CLEAR_VALUE, gl.STENCIL_WRITEMASK, gl.STENCIL_BACK_WRITEMASK].map(p => gl.getParameter(p)), cut = gl.isEnabled(gl.SCISSOR_TEST);
    bind(two ? gl.DRAW_FRAMEBUFFER : gl.FRAMEBUFFER, f);
    gl.disable(gl.SCISSOR_TEST); gl.clearColor(...colour); gl.colorMask(true, true, true, true); gl.clearDepth(f ? 0 : 1); gl.depthMask(true); gl.clearStencil(0); gl.stencilMask(255);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT | gl.STENCIL_BUFFER_BIT);
    gl.clearColor(...was[0]); gl.colorMask(...was[1]); gl.clearDepth(was[2]); gl.depthMask(was[3]); gl.clearStencil(was[4]); gl.stencilMaskSeparate(gl.FRONT, was[5]); gl.stencilMaskSeparate(gl.BACK, was[6]);
    if (cut) gl.enable(gl.SCISSOR_TEST);
    bind(two ? gl.DRAW_FRAMEBUFFER : gl.FRAMEBUFFER, now);
  }
  function screen() {
    const to = two ? gl.READ_FRAMEBUFFER : gl.FRAMEBUFFER, now = gl.getParameter(two ? gl.READ_FRAMEBUFFER_BINDING : gl.FRAMEBUFFER_BINDING), w = gl.drawingBufferWidth, h = gl.drawingBufferHeight, d = new Uint8Array(w * h * 4);
    bind(to, null); gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, d); bind(to, now);
    return d;
  }
  const draw = k => { wipe(null, [0, 0, 0, 0]); run(k); return screen(); };         // the browser empties a canvas between two frames
  const same = (a, b) => { for (let i = 0; i < a.length; i++) if (Math.abs(a[i] - b[i]) > 2) return false; return true; };
  const flat = a => { for (let i = 4; i < a.length; i++) if (a[i] !== a[i % 4]) return false; return true; };

  function fresh(k, before, v) {                // does frame k owe nothing to what was left in the hidden pictures?
    errors();
    const one = draw(k), all = new Set([...before, ...used]), s = seg[k], far = s.n > 2;
    if (far) run(k - s.at > s.at + s.n - 1 - k ? s.at : s.at + s.n - 1);             // also what a far frame with the same commands leaves behind
    else if (copied) return false;                                                   // a copy of the screen is a hidden picture that we cannot spoil
    if (errors()) return false;
    for (const f of all) wipe(f, [.9, .1, .7, .6]);
    if (errors() || !same(one, draw(k))) return false;                               // one that we cannot spoil proves nothing either
    if (!flat(one)) v.seen++;                                                        // nor does an empty screen
    return true;
  }
  open();
  for (let k = 1, again = 0, late = false; k < F && !late; k++) {
    const before = used, v = kind(k); used = new Set();
    late = performance.now() > end;
    if (late || v.bad || !v.left.has(k)) run(k);
    else if (fresh(k, before, v)) v.left.delete(k);
    else {
      v.bad = true;
      if (++again > AGAIN) break;
      open(); for (let j = 1; j <= k; j++) { used = new Set(); run(j); }             // the pictures are spoiled: play up to here once more
    }
    await 0;
  }
  const good = k => { const v = kind(k); return !v.bad && !v.left.size && v.seen > 0; };
  return Array.from({ length: F }, (_, k) => +(k > 0 && good(k) && (k + 1 === F || good(k + 1))));     // the next frame may not need it either
};
