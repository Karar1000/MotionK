// MotionK film engine: flat layers in real 3D space, drawn from nothing but the time.
//
// A film is a function draw(t, S). It is called many times per frame, each time a little later inside the open shutter, a
// little to the side on the lens and a little inside the pixel; the average is the frame. That one average gives real
// motion blur, real focus blur and smooth edges together, with no separate effects to keep in step.
//
// Units are pixels of a w x h frame at z = 0. x goes right, y goes down, z comes towards the viewer.
'use strict';
(function () {
  const VS = `#version 300 es
  layout(location=0) in vec2 q;
  uniform mat4 M, VP; uniform mat4 C; uniform vec2 size, pad, view, lens, jit; uniform float D, focus, ap, blur;
  out vec2 p, uv, cp; out float coc;
  void main(){
    p = q*(size*.5+pad); uv = p/size+.5;
    vec4 w = M*vec4(p,0.,1.); cp = (C*w).xy;
    vec4 c = VP*w;
    coc = ap*(c.w-focus)/c.w*D/focus; coc += (coc<0.?-1.:1.)*blur;
    c.xy += (lens*coc+jit)*2./view*c.w;
    gl_Position = c; coc = abs(coc);
  }`;
  const FS = `#version 300 es
  precision highp float;
  in vec2 p, uv, cp; in float coc; out vec4 o;
  uniform int kind; uniform vec2 size, tsize, cs; uniform float rad, soft, line, cr, n, op, glow; uniform vec4 c0, c1, lc, wipe; uniform vec2 gdir;
  uniform sampler2D tex, soap; uniform bool grad, clip; uniform vec4 seg; uniform int film; uniform vec4 fp; uniform vec2 fo;
  float box(vec2 a, vec2 h, float r){ vec2 d=abs(a)-h+r; return min(max(d.x,d.y),0.)+length(max(d,0.))-r; }
  // ---- light on a thin film (oil on water, a soap bubble). The colour is looked up by the thickness of the film in nanometres;
  // the thickness drifts like a liquid, and it looks thicker where the surface turns away from the eye.
  float n2(vec2 x){ vec2 i=floor(x), f=fract(x); f=f*f*(3.-2.*f); vec4 h=fract(sin(vec4(dot(i,vec2(127.1,311.7)),dot(i+vec2(1,0),vec2(127.1,311.7)),dot(i+vec2(0,1),vec2(127.1,311.7)),dot(i+vec2(1,1),vec2(127.1,311.7))))*43758.5453); return mix(mix(h.x,h.y,f.x),mix(h.z,h.w,f.x),f.y); }
  float flow(vec2 q, float t){ vec2 a=q+.9*vec2(n2(q*1.1+t*.21),n2(q*1.1+7.3-t*.17)); a+=.7*vec2(n2(a*1.7+3.1-t*.13),n2(a*1.7+9.2+t*.19)); return .62*n2(a*1.3+t*.1)+.38*n2(a*2.6-t*.12); }
  vec3 soapy(float nm){ return texture(soap,vec2(nm/1400.,.5)).rgb; }
  float studio(vec3 r){ float y=-r.y*.92+r.x*.28; return .10+.95*smoothstep(.18,.62,y)*(1.-.55*smoothstep(.70,.98,y))+.55*smoothstep(-.28,-.60,y)*(1.-smoothstep(-.70,-.95,y)); }
  // a rounded surface that shines: N = where it faces, q = place in the film, t = time, look = 0 metal, 1 letters (never too bright on white)
  vec3 oil(vec3 N, vec2 q, float t, float look){
    float c=max(N.z,0.), nm=mix(250.,820.,flow(q,t))*(.72+.28*c)+fp.z; vec3 k=soapy(nm); vec3 r=reflect(vec3(0,0,-1),N); float s=studio(r);
    if(look>.5){ float l=dot(k,vec3(.3,.59,.11)); return k*min(1.,.40/max(l,.001)); }
    vec3 o=k*(.16+.95*s)+pow(s,5.)*.35; float f=pow(1.-c,4.); return mix(o,vec3(.96),f*.35); }
  // the soap colours for type: gold, pink, violet, blue. No green, it looks cheap on letters
  vec3 sheen(vec2 q, float t, float from){ float f=mix(from,3.,clamp((flow(q,t)-.5)*2.3+.5,0.,1.)); vec3 a=vec3(1.,.80,.50), b=vec3(1.,.52,.76), c=vec3(.66,.52,1.), d=vec3(.46,.78,1.); return f<1.?mix(a,b,smoothstep(0.,1.,f)):f<2.?mix(b,c,smoothstep(0.,1.,f-1.)):mix(c,d,smoothstep(0.,1.,f-2.)); }
  vec3 pearl(vec2 q, float t){ return mix(vec3(1.),sheen(q,t,0.),.62); }          // white with soap colours in it, for a black ground
  vec3 slick(vec2 q, float t){ vec3 k=sheen(q,t,.95); k=pow(k,vec3(2.2)); float b=smoothstep(.18,.62,flow(q*.8+4.,t*1.3)); return mix(vec3(.02),k*.62,.30+.70*b); }     // oil on black, for a white ground
  vec3 bulge(vec2 a, vec2 h, float r, float b){ float d=-box(a,h,r); vec2 e=vec2(.75,0.); vec2 g=vec2(box(a+e.xy,h,r)-box(a-e.xy,h,r),box(a+e.yx,h,r)-box(a-e.yx,h,r)); g/=max(length(g),1e-4); float x=clamp(1.-d/b,0.,1.); x=x*x*(1.6-.6*x)*.94; return normalize(vec3(g*x,sqrt(max(1.-x*x,.02)))); }
  void main(){
    float f = 1.+coc*1.6/n;  vec2 fq=(p+fo)*fp.x;                                    // what one sample must cover so that few samples stay smooth
    if(kind==4){                                               // a soap bubble: clear in the middle, colour towards the rim, two windows reflected in it
      vec2 a=p/(size*.5); float r=length(a), w=max(fwidth(r)*.7*f,1e-4); float in_=1.-smoothstep(1.-w*2.,1.,r); if(in_<=0.) discard; float z=sqrt(max(1.-r*r,0.)); vec3 N=vec3(a,z);
      float nm=mix(180.,760.,flow(a*.9+fo,fp.y))*(.8+.5*(1.-z))+260.*a.y; vec3 k=soapy(nm); float F=.05+.95*pow(1.-z,2.2); vec2 u=a-vec2(-.42,-.46); float g1=smoothstep(.20,.06,length(u*mat2(.8,.6,-.6,.8)*vec2(1.,1.9)))*.95, g2=smoothstep(.13,.04,length((a-vec2(.44,.52))*mat2(.8,.6,-.6,.8)*vec2(1.,2.2)))*.5;
      float A=clamp(F*.92,0.,1.)*in_; vec3 c=k*(.55+.6*F); c=mix(c,vec3(.02),smoothstep(.93,1.,r)*fp.w*.5); vec4 o4=vec4(c*A,A*.86); o4=o4*(1.-g1-g2*(1.-g1))+vec4(vec3(1.),1.)*(g1+g2*(1.-g1))*in_; o=o4*op; return; }
    vec4 col = grad ? mix(c0,c1,clamp(dot(uv-.5,gdir)+.5,0.,1.)) : c0;
    if(kind==0){                                               // rounded box, its line and its soft shadow
      float d = box(p,size*.5,min(rad,min(size.x,size.y)*.5)), w = max(fwidth(d)*.6*f,1e-4);
      if(soft>0.){ float s=soft+w; float a=1.-smoothstep(-s,s,d); col *= a*a*(3.-2.*a)*.5+a*.5; }
      else {
        float a = 1.-smoothstep(-w,w,d);
        if(film>0){ float R=min(rad,min(size.x,size.y)*.5); col=vec4(oil(bulge(p,size*.5,R,max(fp.w,1.)),fq,fp.y,film==2?1.:0.),1.); if(film==3) col.rgb=pearl(fq,fp.y); if(film==2) col.rgb=slick(fq,fp.y); }
        if(line>0.){ float k = smoothstep(-w,w,d+line); col = mix(col,lc,k); }
        col *= a;
      }
    } else if(kind==1){                                        // picture
      vec2 g = uv*tsize; vec2 dx=dFdx(g), dy=dFdy(g);
      vec4 s = f<1.25 ? texture(tex,uv) : textureLod(tex,uv,max(0.,.5*log2(max(dot(dx,dx),dot(dy,dy)))+log2(f)));
      if(any(lessThan(uv,vec2(0.)))||any(greaterThan(uv,vec2(1.)))) s=vec4(0.);
      if(rad>0.){ float d=box(p,size*.5,rad), w=max(fwidth(d)*.6*f,1e-4); s*=1.-smoothstep(-w,w,d); }
      col = s;
    } else if(kind==2){                                        // letters: the picture is only a mask
      vec2 g = uv*tsize; vec2 dx=dFdx(g), dy=dFdy(g);
      float s = f<1.25 ? texture(tex,uv).a : textureLod(tex,uv,max(0.,.5*log2(max(dot(dx,dx),dot(dy,dy)))+log2(f))).a;
      if(any(lessThan(uv,vec2(0.)))||any(greaterThan(uv,vec2(1.)))) s=0.;
      if(film>0) col=vec4(film==3?pearl(fq,fp.y):film==2?slick(fq,fp.y):oil(vec3(0,0,1),fq,fp.y,film==1?0.:1.)*(film==1?1.25:1.),1.);
      col *= s;
    } else {                                                   // one piece of a line, round ends
      vec2 a=seg.xy, b=seg.zw-a; float h=clamp(dot(p-a,b)/max(dot(b,b),1e-6),0.,1.); vec2 g=p-a-b*h; float d=length(g)-rad, w=max(fwidth(d)*.6*f,1e-4);
      if(film>0){ float x=min(length(g)/rad,1.); vec2 e=g/max(length(g),1e-4); col=vec4(oil(normalize(vec3(e*x*.985,sqrt(max(1.-x*x*.97,.02)))),(p+fo)*fp.x,fp.y,film==2?1.:0.),1.); }
      col *= 1.-smoothstep(-w,w,d);
    }
    if(wipe.w>0.){ float k=dot(uv-.5,wipe.xy)+.5; col *= 1.-smoothstep(wipe.z-wipe.w,wipe.z,k); }
    if(clip){ float d=box(cp,cs*.5,cr), w=max(fwidth(d)*.6*f,1e-4); col *= 1.-smoothstep(-w,w,d); }
    o = col*op; o.a *= 1.-glow;                                // glow = light that adds
  }`;
  const FVS = `#version 300 es
  layout(location=0) in vec2 q; out vec2 uv; void main(){ uv=q*.5+.5; gl_Position=vec4(q,0.,1.); }`;
  const ADD = `#version 300 es
  precision highp float; in vec2 uv; out vec4 o; uniform sampler2D tex; uniform float k; void main(){ o=texture(tex,uv)*k; }`;
  const OUT = `#version 300 es
  precision highp float; in vec2 uv; out vec4 o; uniform sampler2D tex; uniform float seed, vig, grain, t; uniform vec2 view; uniform bool up;
  vec3 pic(vec2 u){ return texture(tex,vec2(u.x,1.-u.y)).rgb; }
  POST
  float h(vec2 p){ vec3 a=fract(vec3(p.xyx)*.1031+seed); a+=dot(a,a.yzx+33.33); return fract((a.x+a.y)*a.z); }
  void main(){ vec3 c=post(pic(vec2(uv.x,up?1.-uv.y:uv.y)),vec2(uv.x,up?1.-uv.y:uv.y)); vec2 q=uv-.5; c*=1.-vig*dot(q,q);
    float r=h(gl_FragCoord.xy)+h(gl_FragCoord.xy+71.7)-1.; o=vec4(c+r*(1./255.+grain),1.); }`;

  // ---------------------------------------------------------------- thin film
  // Reflected light for every thickness of the film: two reflections meet, one has travelled 2nd further. Summed over the visible
  // light the way the eye sees it (CIE 1931 in Wyman's fit), so the order of colours is the real one: black, white, straw, magenta, blue, green, pink...
  const soap = () => {
    const g = (x, m, a, b) => Math.exp(-.5 * ((x - m) * (x < m ? a : b)) ** 2), n = 1400, o = new Uint8Array(n * 4), W = [];
    for (let l = 390; l <= 730; l += 5) W.push([l, 1.056 * g(l, 599.8, .0264, .0323) + .362 * g(l, 442, .0624, .0374) - .065 * g(l, 501.1, .049, .0382), .821 * g(l, 568.8, .0213, .0247) + .286 * g(l, 530.9, .0613, .0322), 1.217 * g(l, 437, .0845, .0278) + .681 * g(l, 459, .0385, .0725)]);
    const S = W.reduce((a, w) => [a[0] + w[1], a[1] + w[2], a[2] + w[3]], [0, 0, 0]);
    for (let i = 0; i < n; i++) { let X = 0, Y = 0, Z = 0; for (const [l, x, y, z] of W) { const r = Math.sin(2 * Math.PI * 1.33 * i / l) ** 2; X += x * r; Y += y * r; Z += z * r; } X = X / S[0] * .9505; Y /= S[1]; Z = Z / S[2] * 1.089;
      let c = [3.2406 * X - 1.5372 * Y - .4986 * Z, -.9689 * X + 1.8758 * Y + .0415 * Z, .0557 * X - .204 * Y + 1.057 * Z]; const lum = .2126 * c[0] + .7152 * c[1] + .0722 * c[2], low = Math.min(...c); if (low < 0) c = c.map(v => lum + (v - lum) * lum / (lum - low + 1e-9)); c = c.map(v => lum + (v - lum) * 1.25); c.forEach((v, j) => { v = Math.max(0, Math.min(1, v)); o[i * 4 + j] = Math.round(255 * (v <= .0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - .055)); }); o[i * 4 + 3] = 255; }
    return o;
  };
  // ---------------------------------------------------------------- small maths
  const clamp = (v, a = 0, b = 1) => v < a ? a : v > b ? b : v, mix = (a, b, k) => a + (b - a) * k;
  const mul = (a, b) => { const o = new Float32Array(16); for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3]; return o; };
  const ID = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
  const trs = (x, y, z, rx, ry, rz, sx, sy, ox = 0, oy = 0) => {
    const r = Math.PI / 180, a = Math.cos(rx * r), b = Math.sin(rx * r), c = Math.cos(ry * r), d = Math.sin(ry * r), e = Math.cos(rz * r), f = Math.sin(rz * r);
    // R = Rz * Ry * Rx
    const m = new Float32Array([e * c * sx, f * c * sx, -d * sx, 0, (e * d * b - f * a) * sy, (f * d * b + e * a) * sy, c * b * sy, 0, e * d * a + f * b, f * d * a - e * b, c * a, 0, x, y, z, 1]);
    if (ox || oy) { m[12] -= m[0] * ox + m[4] * oy; m[13] -= m[1] * ox + m[5] * oy; m[14] -= m[2] * ox + m[6] * oy; }
    return m;
  };
  const inv = m => { // rigid + scale + shear free enough: general inverse of an affine matrix
    const a = m[0], b = m[4], c = m[8], d = m[1], e = m[5], f = m[9], g = m[2], h = m[6], i = m[10], A = e * i - f * h, B = f * g - d * i, C = d * h - e * g, k = 1 / (a * A + b * B + c * C || 1e-12);
    const o = new Float32Array([A * k, B * k, C * k, 0, (c * h - b * i) * k, (a * i - c * g) * k, (b * g - a * h) * k, 0, (b * f - c * e) * k, (c * d - a * f) * k, (a * e - b * d) * k, 0, 0, 0, 0, 1]);
    for (let r = 0; r < 3; r++) o[12 + r] = -(o[r] * m[12] + o[4 + r] * m[13] + o[8 + r] * m[14]);
    return o;
  };
  const cache = new Map();
  const hex = s => { if (Array.isArray(s)) return s; let c = cache.get(s); if (!c) { const h = s.slice(1), n = h.length < 6 ? [...h].map(q => q + q).join('') : h; const a = n.length > 6 ? parseInt(n.slice(6, 8), 16) / 255 : 1; c = [0, 2, 4].map(i => parseInt(n.slice(i, i + 2), 16) / 255 * a).concat(a); cache.set(s, c); } return c; };
  const bez = (p, x) => { if (x <= 0) return 0; if (x >= 1) return 1; const [a, b, c, d] = p; let lo = 0, hi = 1, u = x; for (let i = 0; i < 22; i++) { const v = 3 * (1 - u) * (1 - u) * u * a + 3 * (1 - u) * u * u * c + u * u * u; if (v < x) lo = u; else hi = u; u = (lo + hi) / 2; } return 3 * (1 - u) * (1 - u) * u * b + 3 * (1 - u) * u * u * d + u * u * u; };
  const E = { out: [.16, 1, .3, 1], in: [.7, 0, .84, 0], io: [.76, 0, .24, 1], soft: [.4, 0, .2, 1], lin: [0, 0, 1, 1], snap: [.2, .9, .1, 1], glide: [.25, .4, .4, 1] };
  // value over time: [[t, v], [t, v, ease], ...]; ease belongs to the way INTO that key; a number = spring damping (0..1)
  const K = (t, k) => {
    if (t <= k[0][0]) return k[0][1];
    for (let i = 1; i < k.length; i++) if (t < k[i][0]) {
      const a = k[i - 1], b = k[i], x = (t - a[0]) / (b[0] - a[0]), e = b[2] || E.soft;
      return a[1] + (b[1] - a[1]) * (typeof e === 'number' ? spring(x * 1.0, e) : bez(typeof e === 'string' ? E[e] : e, x));
    }
    return k[k.length - 1][1];
  };
  const spring = (x, d = .5, w = 11) => x <= 0 ? 0 : 1 - Math.exp(-d * w * x) * (Math.cos(w * Math.sqrt(1 - d * d) * x) + d / Math.sqrt(1 - d * d) * Math.sin(w * Math.sqrt(1 - d * d) * x));
  const on = (t, a, d, e = 'out') => bez(typeof e === 'string' ? E[e] : e, clamp((t - a) / d));

  // ---------------------------------------------------------------- the stage
  class Stage {
    constructor(canvas, film, k = 1) {                  // k: draw at a share of the size (a quick look), everything else stays in the film's own pixels
      this.film = film; this.w = film.w || 1920; this.h = film.h || 1080; this.k = k; canvas.width = this.W = Math.round(this.w * k / 2) * 2; canvas.height = this.H = Math.round(this.h * k / 2) * 2;
      const gl = this.gl = canvas.getContext('webgl2', { antialias: false, alpha: false, preserveDrawingBuffer: true });
      if (!gl || !gl.getExtension('EXT_color_buffer_float') || !gl.getExtension('EXT_float_blend')) throw Error('this browser cannot draw the film: WebGL2 with float buffers is needed');
      this.an = gl.getExtension('EXT_texture_filter_anisotropic');
      this.P = this.prog(VS, FS); this.A = this.prog(FVS, ADD); this.O = this.prog(FVS, OUT.replace('POST', () => film.post || 'vec3 post(vec3 c, vec2 uv){ return c; }')); this.wide = !!gl.getExtension('OES_texture_float_linear');
      const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW); gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      this.one = this.target(gl.RGBA16F, gl.HALF_FLOAT); this.two = this.target(gl.RGBA16F, gl.HALF_FLOAT); this.sum = this.target(gl.RGBA32F, gl.FLOAT); if (film.post && this.wide) for (const k of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) { gl.bindTexture(gl.TEXTURE_2D, this.sum.x); gl.texParameteri(gl.TEXTURE_2D, k, gl.LINEAR); }
      { const c = document.createElement('canvas'); c.width = c.height = 2; this.none = this.upload(c, 2, 2).x; }
      { const x = this.soap = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, x); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1400, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, soap()); for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.MIRRORED_REPEAT], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v); }
      this.tex = new Map(); this.D = film.lens || 1900; this.track = null; gl.disable(gl.DEPTH_TEST);
      this.pen = document.createElement('canvas').getContext('2d');
    }
    prog(v, f) { const gl = this.gl, p = gl.createProgram(); for (const [k, s] of [[gl.VERTEX_SHADER, v], [gl.FRAGMENT_SHADER, f]]) { const o = gl.createShader(k); gl.shaderSource(o, s); gl.compileShader(o); if (!gl.getShaderParameter(o, gl.COMPILE_STATUS)) { const m = gl.getShaderInfoLog(o), n = +(m.match(/ERROR: 0:(\d+)/) || [])[1]; throw Error('shader: ' + m.trim().slice(0, 400) + (n ? `\n  line ${n}: ` + (s.split('\n')[n - 1] || '').trim().slice(0, 200) : '')); } gl.attachShader(p, o); } gl.linkProgram(p); if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(p)); const u = {}; for (let i = 0; i < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i++) { const n = gl.getActiveUniform(p, i).name; u[n] = gl.getUniformLocation(p, n); } return { p, u }; }
    target(f, t) { const gl = this.gl, x = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, x); gl.texImage2D(gl.TEXTURE_2D, 0, f, this.W, this.H, 0, gl.RGBA, t, null); for (const k of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, k, gl.NEAREST); for (const k of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, k, gl.CLAMP_TO_EDGE); const b = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, b); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, x, 0); return { x, b }; }
    upload(src, w, h) { const gl = this.gl, x = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, x); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src); gl.generateMipmap(gl.TEXTURE_2D); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE); if (this.an) gl.texParameterf(gl.TEXTURE_2D, this.an.TEXTURE_MAX_ANISOTROPY_EXT, 16); return { x, w, h, tw: src.width, th: src.height }; }
    // a picture drawn once with canvas commands, w x h pixels, kept at `res` times that size
    canvas(key, w, h, draw, res = 2) { let t = this.tex.get(key); if (!t) { const c = document.createElement('canvas'), k = Math.min(res, 8192 / w, 8192 / h); c.width = Math.ceil(w * k); c.height = Math.ceil(h * k); const g = c.getContext('2d'); g.scale(k, k); draw(g, w, h); t = this.upload(c, w, h); this.tex.set(key, t); } return t; }
    async load(key, url, filter) { const i = new Image(); i.src = url; await i.decode(); let c = i; if (filter) { c = document.createElement('canvas'); c.width = i.width; c.height = i.height; const g = c.getContext('2d'); g.filter = filter; g.drawImage(i, 0, 0); } this.tex.set(key, this.upload(c, i.width, i.height)); }
    font(o) { return `${o.w || 600} ${o.size}px ${o.font || this.film.font || 'Geist'}`; }
    measure(s, o) { const g = this.pen; g.font = this.font(o); g.letterSpacing = `${(o.ls === undefined ? -.035 : o.ls) * o.size}px`; return g.measureText(s).width; }

    // ------------------------------------------------------------ one sample
    begin(t, i, n, amount) {
      const gl = this.gl, u = this.P.u; this.t = t; this.m = ID; this.al = 1; this.bl = 0; this.cl = null; this.stack = [];
      const g = 2.399963229728653, k = (i * 0.6180339887498949) % 1, r = Math.sqrt((k * n + .5) / n), a = i * g;
      this.li = n > 1 ? [r * Math.cos(a), r * Math.sin(a)] : [0, 0]; this.ji = [(((i * .7548776662466927 + .5) % 1) - .5) / this.k, (((i * .5698402909980532 + .5) % 1) - .5) / this.k]; this.n = Math.sqrt(n); this.count = n; this.no = i; this.cur = this.one;
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.one.b); gl.viewport(0, 0, this.W, this.H); gl.useProgram(this.P.p); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      gl.uniform2f(u.view, this.w, this.h); gl.uniform2f(u.lens, ...this.li); gl.uniform2f(u.jit, ...this.ji); gl.uniform1f(u.n, this.n); gl.uniform1i(u.tex, 0); gl.uniform1i(u.soap, 1); gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, this.soap); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, this.none); this.cam({});   // never leave the target bound as a picture: the browser then skips the draw
    }
    bg(c) { const q = hex(c); this.gl.clearColor(q[0], q[1], q[2], 1); this.gl.clear(this.gl.COLOR_BUFFER_BIT); }
    // camera: looks at (x, y, z) from `dist`, turned by rx/ry/rz; `zoom` moves it closer; focus = how far in front of the target it is sharp
    cam(o = {}) {
      const { x = this.w / 2, y = this.h / 2, z = 0, zoom = 1, rx = 0, ry = 0, rz = 0, focus = 0, ap = 0, roll = 0 } = this.view_ = o;
      const gl = this.gl, u = this.P.u, D = this.D, d = D / zoom, r = inv(trs(0, 0, 0, rx, ry, rz + roll, 1, 1)), v = mul(trs(0, 0, -d, 0, 0, 0, 1, 1), mul(r, trs(-x, -y, -z, 0, 0, 0, 1, 1)));
      // y down on screen: the flip is done here once
      const p = new Float32Array([2 * D / this.w, 0, 0, 0, 0, -2 * D / this.h, 0, 0, 0, 0, -.0001, -1, 0, 0, 0, 0]); this.VP = mul(p, v); this.V = v;
      gl.uniformMatrix4fv(u.VP, false, this.VP); gl.uniform1f(u.D, D); gl.uniform1f(u.focus, this.focusAt = Math.max(1, d - focus)); gl.uniform1f(u.ap, this.ap = ap);
    }
    push(o = {}) { this.stack.push([this.m, this.al, this.bl, this.cl]); this.m = mul(this.m, this.mat(o)); if (o.o !== undefined) this.al *= clamp(o.o); if (o.blur) this.bl += o.blur; if (o.clip) this.cl = { c: inv(this.m), w: o.clip[0], h: o.clip[1], r: o.clip[2] || 0 }; return this; }
    pop() { [this.m, this.al, this.bl, this.cl] = this.stack.pop(); return this; }
    // fade many layers as ONE picture: faded one by one, what lies behind a panel would shine through it
    fade(o, f) { o = clamp(o); if (o <= .002) return; if (o >= .998 || this.dry) return f(); const gl = this.gl; gl.bindFramebuffer(gl.FRAMEBUFFER, this.two.b); this.cur = this.two; gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); f();
      this.cur = this.one; gl.bindFramebuffer(gl.FRAMEBUFFER, this.one.b); gl.useProgram(this.A.p); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, this.two.x); gl.uniform1f(this.A.u.k, o); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); gl.useProgram(this.P.p); gl.bindTexture(gl.TEXTURE_2D, this.none); }
    sharp(f) { const gl = this.gl, u = this.P.u, a = this.ap; gl.uniform1f(u.ap, this.ap = 0); f(); gl.uniform1f(u.ap, this.ap = a); }      // outside the focus: always sharp
    group(o, f) { this.push(o); f(); this.pop(); }
    mat(o) { const s = o.s === undefined ? 1 : o.s; return trs(o.x || 0, o.y || 0, o.z || 0, o.rx || 0, o.ry || 0, o.rz || 0, s * (o.sx === undefined ? 1 : o.sx), s * (o.sy === undefined ? 1 : o.sy), o.ox || 0, o.oy || 0); }
    quad(kind, w, h, o, pad = 2) {
      const gl = this.gl, u = this.P.u, al = this.al * (o.o === undefined ? 1 : clamp(o.o)); if (al < .002 || w <= 0 || h <= 0) return;
      const m = mul(this.m, this.mat(o)); if (this.dry) { const a = this.point(m, w / 2, h / 2), b = this.point(m, -w / 2, -h / 2); this.dry.push([a[0], a[1], b[0], b[1], a[2] > 1 && b[2] > 1 && al > .02 && Math.max(a[0], b[0]) > -50 && Math.min(a[0], b[0]) < this.w + 50 && Math.max(a[1], b[1]) > -50 && Math.min(a[1], b[1]) < this.h + 50]); return; }
      if (o.id && this.first && this.track) this.see(o.id, m, w, h, al);
      gl.uniformMatrix4fv(u.M, false, m); gl.uniform1i(u.kind, kind); gl.uniform2f(u.size, w, h); gl.uniform2f(u.pad, pad, pad); gl.uniform1f(u.op, al); gl.uniform1f(u.blur, this.bl + (o.blur || 0)); gl.uniform1f(u.glow, o.glow || 0);
      const c = this.cl; gl.uniform1i(u.clip, c ? 1 : 0); if (c) { gl.uniformMatrix4fv(u.C, false, c.c); gl.uniform2f(u.cs, c.w, c.h); gl.uniform1f(u.cr, c.r); }
      const W = o.wipe; if (W) { const a = (W.a || 0) * Math.PI / 180, s = W.soft === undefined ? .2 : W.soft; gl.uniform4f(u.wipe, Math.cos(a), Math.sin(a), W.at * (1 + s), s); } else gl.uniform4f(u.wipe, 0, 0, 0, 0);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }
    // a colour, two colours with an angle, or a film: { film: 'metal' | 'ink' | 'pearl', size: how large its patterns are, speed, thick: nm added, edge: how far in the surface is rounded, at: [x, y] }
    paint(f, dx = 0, dy = 0) { const gl = this.gl, u = this.P.u; if (f && f.film) { gl.uniform1i(u.film, { metal: 1, ink: 2, pearl: 3 }[f.film]); gl.uniform1i(u.grad, 0); gl.uniform4f(u.c0, 1, 1, 1, 1); gl.uniform4f(u.fp, 1 / (f.size || 300), this.t * (f.speed === undefined ? 1.6 : f.speed), f.thick || 0, f.edge || 40); gl.uniform2f(u.fo, (f.at ? f.at[0] : 0) + dx, (f.at ? f.at[1] : 0) + dy); return; } gl.uniform1i(u.film, 0); if (Array.isArray(f) && typeof f[0] === 'string') { gl.uniform1i(u.grad, 1); gl.uniform4fv(u.c0, hex(f[0])); gl.uniform4fv(u.c1, hex(f[1])); const a = (f[2] === undefined ? 45 : f[2]) * Math.PI / 180, k = 1 / (Math.abs(Math.cos(a)) + Math.abs(Math.sin(a))); gl.uniform2f(u.gdir, Math.cos(a) * k, Math.sin(a) * k); } else { gl.uniform1i(u.grad, 0); gl.uniform4fv(u.c0, hex(f || '#000')); } }
    // rounded box. shadow: [[dy, soft, colour, grow, dz], ...]
    box(o) { const gl = this.gl, u = this.P.u;
      for (const [dy, soft, c, grow = 0, dz = 0] of o.shadow || []) { gl.uniform1f(u.soft, soft); gl.uniform1f(u.line, 0); gl.uniform1f(u.rad, (o.r || 0) + grow + soft * .4); this.paint(c); this.quad(0, o.w + grow * 2, o.h + grow * 2, { ...o, id: 0, wipe: 0, x: (o.x || 0), y: (o.y || 0) + dy, z: (o.z || 0) + dz }, soft + 4); }
      gl.uniform1f(u.soft, o.soft || 0); gl.uniform1f(u.rad, o.r || 0); gl.uniform1f(u.line, o.line || 0); if (o.line) gl.uniform4fv(u.lc, hex(o.lc || '#0001')); this.paint(o.fill); this.quad(0, o.w, o.h, o, (o.soft || 0) + 3); gl.uniform1i(u.film, 0); }
    // a soap bubble of width w; seed = its own pattern; rim = how dark its edge is
    bubble(o) { const gl = this.gl, u = this.P.u; gl.uniform4f(u.fp, 1, this.t * (o.speed || 1.2) + (o.seed || 0) * 3.7, 0, o.rim === undefined ? 1 : o.rim); gl.uniform2f(u.fo, (o.seed || 0) * 5.1, (o.seed || 0) * 2.3); this.quad(4, o.w, o.h || o.w, o, 2); }
    img(t, o = {}) { if (typeof t === 'string') t = this.tex.get(t); const gl = this.gl, u = this.P.u; gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, t.x); gl.uniform2f(u.tsize, t.tw, t.th); gl.uniform1f(u.rad, o.r || 0); this.quad(1, o.w || t.w, o.h || t.h, o, 0); }
    // letters, middle of the capital height on y; align l/c/r on x. Returns the width.
    text(s, o) {
      const size = o.size, key = `T|${s}|${this.font(o)}|${o.ls}|${o.res || 2}`; let t = this.tex.get(key);
      if (!t) { const w = this.measure(s, o), px = size * .3; t = this.canvas(key, w + px * 2, size * 1.6, g => { g.font = this.font(o); g.letterSpacing = this.pen.letterSpacing; g.textRendering = 'geometricPrecision'; g.fillStyle = '#fff'; g.textBaseline = 'alphabetic'; g.fillText(s, px, size * .8 + size * .355); }, o.res || 2); t.inner = w; }
      const gl = this.gl, u = this.P.u, dx = o.align === 'l' ? t.inner / 2 : o.align === 'r' ? -t.inner / 2 : 0; gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, t.x); gl.uniform2f(u.tsize, t.tw, t.th); this.paint(o.fill || '#000', o.fx || 0, o.fy || 0);
      if (dx) { this.push({ x: o.x, y: o.y, z: o.z, rx: o.rx, ry: o.ry, rz: o.rz, s: o.s }); this.quad(2, t.w, t.h, { ...o, x: dx, y: 0, z: 0, rx: 0, ry: 0, rz: 0, s: 1 }, 0); this.pop(); } else this.quad(2, t.w, t.h, o, 0);
      gl.uniform1i(u.film, 0); return t.inner;
    }
    // text in pieces ('word' or 'char'); f(i, n, piece) returns what is different for that piece; fills run over the whole line
    split(s, o, f) {
      const by = o.by || 'word', W = this.measure(s, o), x0 = (o.x || 0) - (o.align === 'l' ? 0 : o.align === 'r' ? W : W / 2), parts = []; let at = 0;
      const key = `S|${s}|${this.font(o)}|${o.ls}|${by}`; let P = this.tex.get(key);
      if (!P) { for (const w of by === 'word' ? s.match(/\S+\s*/g) : [...s]) { const c = w.trim(); if (c) parts.push({ s: c, x: this.measure(s.slice(0, at + 1), o) - this.measure(s[at], o), w: this.measure(c, o) }); at += w.length; } P = parts; this.tex.set(key, P); }
      P.forEach((p, i) => { const q = f(i, P.length, p) || {}; if (q.o !== undefined && q.o <= 0) return; this.text(p.s, { ...o, fx: p.x + p.w / 2, align: 'c', x: x0 + p.x + p.w / 2 + (q.x || 0), y: (o.y || 0) + (q.y || 0), z: (o.z || 0) + (q.z || 0), s: q.s, rx: q.rx, ry: q.ry, rz: q.rz, o: (o.o === undefined ? 1 : o.o) * (q.o === undefined ? 1 : q.o), blur: (o.blur || 0) + (q.blur || 0), fill: q.fill || o.fill }); });
      return W;
    }
    // a line through points, drawn from part `a` to part `b` of its length. Keep it opaque: pieces overlap.
    line(pts, o) {
      const gl = this.gl, u = this.P.u, a = o.a === undefined ? 0 : o.a, b = o.b === undefined ? 1 : o.b; let L = pts.L; if (!L) { L = [0]; for (let i = 1; i < pts.length; i++) L.push(L[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])); pts.L = L; }
      const T = L[L.length - 1], s = a * T, e = b * T; if (e <= s) return; gl.uniform1f(u.rad, o.w / 2);
      const at = d => { let i = 1; while (i < L.length - 1 && L[i] < d) i++; const k = (d - L[i - 1]) / (L[i] - L[i - 1] || 1); return [mix(pts[i - 1][0], pts[i][0], k), mix(pts[i - 1][1], pts[i][1], k)]; };
      const film = o.fill && o.fill.film; gl.uniform1i(u.film, 0); const go = film ? this.t * (o.fill.speed === undefined ? 1.6 : o.fill.speed) * .12 : 0, C = (film ? (film === 'pearl' ? ['#8fd3ff', '#c3a6ff', '#ffb0e4', '#ffd6a0', '#b4ffd8', '#8fd3ff'] : ['#2f6bff', '#8a3dff', '#ff4fa3', '#ffb03a', '#25c9a0', '#2f6bff']) : Array.isArray(o.fill) ? o.fill : [o.fill, o.fill]).map(hex), hue = k => { if (film) { k = k * T / (3 * (o.fill.size || 300)) - go; k -= Math.floor(k); } const q = clamp(k) * (C.length - 1), i = Math.min(C.length - 2, Math.floor(q)); return C[i].map((v, j) => mix(v, C[i + 1][j], q - i)); }; let p = at(s); gl.uniform1i(u.grad, 0);
      for (let i = 1; i < L.length; i++) { if (L[i] <= s) continue; const q = L[i] >= e ? at(e) : pts[i], k = (L[i - 1] + L[i]) / 2 / T, cx = (p[0] + q[0]) / 2, cy = (p[1] + q[1]) / 2; gl.uniform4fv(u.c0, hue(k)); gl.uniform4f(u.seg, p[0] - cx, p[1] - cy, q[0] - cx, q[1] - cy); this.push({ x: cx, y: cy, z: o.z || 0 }); this.quad(3, Math.abs(p[0] - q[0]) + 1, Math.abs(p[1] - q[1]) + 1, { o: o.o, blur: o.blur, glow: o.glow }, o.w / 2 + 3); this.pop(); p = q; if (L[i] >= e) break; }
      gl.uniform1i(u.film, 0);
      return at(e);
    }
    point(m, x = 0, y = 0, z = 0) { const c = mul(this.VP, m), w = c[3] * x + c[7] * y + c[11] * z + c[15]; return [(1 + (c[0] * x + c[4] * y + c[8] * z + c[12]) / w) * this.w / 2, (1 - (c[1] * x + c[5] * y + c[9] * z + c[13]) / w) * this.h / 2, w]; }
    where(x = 0, y = 0, z = 0) { return this.point(this.m, x, y, z); }
    see(id, m, w, h, al) { const p = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([a, b]) => this.point(m, a * w / 2, b * h / 2)); const X = p.map(q => q[0]), Y = p.map(q => q[1]); (this.track[id] = this.track[id] || []).push([this.at, Math.min(...X), Math.min(...Y), Math.max(...X), Math.max(...Y), al].map(v => Math.round(v * 100) / 100)); }

    // how far, in pixels, the fastest thing on screen moves while the shutter is open: that decides how many samples a frame needs
    // the shutter opens on the frame and closes early at a hard cut (FILM.cuts), so two shots never lie on top of each other
    open(t, sh) { for (const c of this.film.cuts || []) if (c > t + 1e-6 && c < t + sh) sh = c - t; return sh; }
    speed(t, shutter) { const run = s => { this.dry = []; this.t = s; this.m = ID; this.al = 1; this.bl = 0; this.cl = null; this.stack = []; this.first = false; this.cam({}); this.film.draw(s, this); const d = this.dry; this.dry = null; return d; }; this.at = t; this.gl.useProgram(this.P.p); const a = run(t), b = run(t + this.open(t, shutter) * .999); if (a.length !== b.length) return 60; let m = 0; for (let i = 0; i < a.length; i++) if (a[i][4] || b[i][4]) m = Math.max(m, Math.hypot(a[i][0] - b[i][0], a[i][1] - b[i][1]), Math.hypot(a[i][2] - b[i][2], a[i][3] - b[i][3])); return m; }

    // ------------------------------------------------------------ one frame
    frame(t, { n = 24, shutter = 1 / 60, seed = 0, up = true } = {}) {     // up: as seen on the canvas; not up: rows from the top, for pixels()
      const gl = this.gl, F = this.film; this.at = t; shutter = this.open(t, shutter);
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.sum.b); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
      for (let i = 0; i < n; i++) { this.first = i === 0;
        this.begin(t + (n > 1 ? (i + .5) / n * shutter : 0), i, n); F.draw(this.t, this);
        gl.bindFramebuffer(gl.FRAMEBUFFER, this.sum.b); gl.useProgram(this.A.p); gl.blendFunc(gl.ONE, gl.ONE); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, this.one.x); gl.uniform1f(this.A.u.k, 1 / n); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      }
      gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.disable(gl.BLEND); gl.useProgram(this.O.p); gl.bindTexture(gl.TEXTURE_2D, this.sum.x); gl.uniform1f(this.O.u.seed, seed % 97 * .013); gl.uniform1i(this.O.u.up, up ? 1 : 0); gl.uniform1f(this.O.u.t, t); gl.uniform2f(this.O.u.view, this.w, this.h); gl.uniform1f(this.O.u.vig, F.vignette || 0); gl.uniform1f(this.O.u.grain, F.grain || 0); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }
    pixels(buf) { const gl = this.gl; gl.readPixels(0, 0, this.W, this.H, gl.RGBA, gl.UNSIGNED_BYTE, buf); return buf; }
  }
  window.MKFilm = { VS, Stage, K, E, bez, spring, on, clamp, mix, hex, mul, inv };
})();
