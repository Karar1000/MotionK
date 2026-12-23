// The open side of the film engine: bring your own shader, canvas, 3D scene, glass shape or finishing pass.
'use strict';
(function () {
  const Stage = MKFilm.Stage;
  const VS = MKFilm.VS, FS = `#version 300 es
  precision highp float; precision highp int; in vec2 p, uv, cp; in float coc; out vec4 o_;
  uniform float t, op, glow, cr; uniform vec2 size, cs, view; uniform bool clip;
  DECL
  USER
  void main(){ vec4 c=paint(p,uv); c.rgb*=c.a;
    if(clip){ vec2 d=abs(cp)-cs*.5+cr; float e=min(max(d.x,d.y),0.)+length(max(d,0.))-cr, w=max(fwidth(e)*.6,1e-4); c*=1.-smoothstep(-w,w,e); }
    o_=c*op; o_.a*=1.-glow; }`;
  const type = v => typeof v === 'boolean' ? 'bool' : typeof v === 'number' ? 'float' : v.length === 16 ? 'mat4' : v.length > 4 ? `float[${v.length}]` : 'vec' + v.length;
  // your own fragment code on a flat layer: glsl holds `vec4 paint(vec2 p, vec2 uv)`. p = pixels from the middle, uv = 0..1 (y down),
  // t = time, size = layer size. Anything in o.u becomes a uniform, anything in o.tex a sampler2D (a key from load/canvas/put, or a texture).
  Stage.prototype.shader = function (glsl, o = {}) {
    const gl = this.gl, w = o.w || this.w, h = o.h || this.h, at = { x: this.w / 2, y: this.h / 2, ...o };
    if (this.dry) return this.quad(9, w, h, at, 0);
    const U = o.u || {}, X = o.tex || {}, decl = Object.entries(U).map(([k, v]) => { const y = type(v), m = y.match(/^float(\[.*)$/); return m ? `uniform float ${k}${m[1]};` : `uniform ${y} ${k};`; }).join('') + Object.keys(X).map(k => `uniform sampler2D ${k};`).join('');
    this.own = this.own || new Map(); const id = decl + glsl; let P = this.own.get(id); if (!P) this.own.set(id, P = this.prog(VS, FS.replace('DECL', () => decl).replace('USER', () => glsl)));
    const keep = this.P, cam = this.view_; if (o.screen) this.cam({}); this.P = P; gl.useProgram(P.p); const u = P.u;
    gl.uniform2f(u.view, this.w, this.h); gl.uniform2f(u.lens, ...this.li); gl.uniform2f(u.jit, ...this.ji); gl.uniformMatrix4fv(u.VP, false, this.VP); gl.uniform1f(u.D, this.D); gl.uniform1f(u.focus, this.focusAt); gl.uniform1f(u.ap, this.ap); gl.uniform1f(u.t, this.t);
    for (const [k, v] of Object.entries(U)) { const y = type(v), l = u[k] === undefined ? u[k + '[0]'] : u[k]; if (l === undefined) continue; y === 'bool' ? gl.uniform1i(l, v ? 1 : 0) : y === 'float' ? gl.uniform1f(l, v) : y === 'mat4' ? gl.uniformMatrix4fv(l, false, v) : y[0] === 'f' ? gl.uniform1fv(l, v) : gl['uniform' + v.length + 'fv'](l, v); }
    Object.entries(X).forEach(([k, v], i) => { gl.activeTexture(gl.TEXTURE2 + i); gl.bindTexture(gl.TEXTURE_2D, (typeof v === 'string' ? this.tex.get(v) : v).x); gl.uniform1i(u[k], 2 + i); }); gl.activeTexture(gl.TEXTURE0);
    this.quad(9, w, h, at, 0); this.P = keep; gl.useProgram(keep.p); if (o.screen) this.cam(cam);
  };
  // anything that has pixels as a picture you can place: a canvas (three.js, p5, your own), an ImageBitmap, a video. Uploaded every time it is called.
  Stage.prototype.put = function (key, src, w = src.width || src.videoWidth, h = src.height || src.videoHeight) {
    let t = this.tex.get(key); if (this.dry) return t || { w, h };
    const gl = this.gl; if (t && (t.tw !== src.width || t.th !== src.height)) { gl.deleteTexture(t.x); t = null; }
    if (!t) { t = this.upload(src, w, h); this.tex.set(key, t); } else { gl.bindTexture(gl.TEXTURE_2D, t.x); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src); gl.generateMipmap(gl.TEXTURE_2D); }
    t.w = w; t.h = h; return t;
  };
  // a 2D canvas that is drawn anew for every moment: draw(g, w, h, t). o places it like any layer; o.res = pixels per unit; o.hold = once per frame is enough
  Stage.prototype.live = function (key, w, h, draw, o = {}) {
    const k = 'L|' + key; if (this.dry) return this.quad(1, w, h, { x: this.w / 2, y: this.h / 2, ...o }, 0);
    this.pads = this.pads || new Map(); let c = this.pads.get(k); if (!c) { c = document.createElement('canvas'); c.width = Math.ceil(w * (o.res || 1)); c.height = Math.ceil(h * (o.res || 1)); this.pads.set(k, c); }
    let t = this.tex.get(k); if (!t || !o.hold || this.no === 0) { const g = c.getContext('2d'); g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, c.width, c.height); g.setTransform(c.width / w, 0, 0, c.height / h, 0, 0); g.save(); draw(g, w, h, this.t); g.restore(); t = this.put(k, c, w, h); }
    this.img(t, { x: this.w / 2, y: this.h / 2, ...o, w, h });
  };
  // a script from beside the film or from the web (three.js, GSAP, ...). Use it in FILM.load
  Stage.prototype.script = url => new Promise((ok, no) => { const s = document.createElement('script'); s.src = url; s.onload = ok; s.onerror = () => no(Error('cannot load ' + url)); document.head.append(s); });
})();
