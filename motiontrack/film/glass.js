// See-through things for the film engine: clear glass and soap film, traced for real.
//
// Every sample of a frame carries ONE colour of light (a wavelength). It is bent by its own amount when it goes in and out of the
// glass, and it meets itself in the thin film on the surface. Averaged over the samples of the frame that gives the split colours
// at the edges and the soap colours, with nothing painted. What is behind the glass is what is on the page: words bend in it.
//
// A shape is a distance function in a space where it fits inside a ball of radius 1; `s` is that radius in pixels.
'use strict';
(function () {
  const VS = `#version 300 es
  layout(location=0) in vec2 q; uniform vec4 box; void main(){ gl_Position=vec4(mix(box.xy,box.zw,q*.5+.5),0.,1.); }`;
  const FS = `#version 300 es
  precision highp float; precision highp int; out vec4 o;
  uniform sampler2D behind; uniform vec2 view, off, fine; uniform mat4 M, I, Vi, VP; uniform float D, lam, ior, disp, film, tint, deep, day, gain, op, T, thick, dens; uniform vec3 wgt; uniform float morph; uniform vec4 P, P2, Q, Q2; uniform bool clip, alone; const bool soap=SOAP; uniform mat4 C; uniform vec3 cs;
  const float TAU=6.2831853;
  mat2 rot(float a){ float c=cos(a), s=sin(a); return mat2(c,s,-s,c); }
  float smin(float a, float b, float k){ float h=max(k-abs(a-b),0.)/k; return min(a,b)-h*h*k*.25; }
  // strands wound round a ring: x strands, y turns, z how far the strands are from the ring, w how thick; Q.x flat (0 round .. 1 band), Q.y phase, Q.z ring size, Q.w melt
  float knot(vec3 p, vec4 k, vec4 q){ float a=atan(p.y,p.x); vec2 c=vec2(length(p.xy)-q.z,p.z); float L=1./sqrt(1.+pow(min(length(c),.6)*k.y/k.x/max(length(p.xy),.18),2.)); c*=rot(a*k.y/k.x+q.y); float s=TAU/k.x, th=atan(c.y,c.x), n=round(th/s); c*=rot(n*s); vec2 e=c-vec2(k.z,0.); vec2 h=vec2(k.w*(1.-.72*q.x),k.w*(1.+1.1*q.x)); vec2 g=abs(e)-h+min(h.x,h.y)*.98; float d=length(max(g,0.))+min(max(g.x,g.y),0.)-min(h.x,h.y)*.98;
    if(q.w>0.){ vec2 f=c*rot(s*sign(c.y+1e-5))-vec2(k.z,0.); vec2 g2=abs(f)-h+min(h.x,h.y)*.98; d=smin(d,length(max(g2,0.))+min(max(g2.x,g2.y),0.)-min(h.x,h.y)*.98,q.w); }
    return d*L; }
  // the mark: one band round a diamond, turning as it goes. x half width, y half thickness, z half turns, w phase; Q.z size, Q.x how round the diamond is
  float mark(vec3 p, vec4 k, vec4 q){ vec2 u=p.xy; float e=mix(1.15,2.,q.x); vec2 v=pow(abs(u)+1e-4,vec2(e)); float r=pow(v.x+v.y,1./e), a=atan(u.y,u.x); vec2 g=pow(abs(u)+1e-4,vec2(e-1.))*pow(v.x+v.y,1./e-1.); vec2 c=vec2((r-q.z)/max(length(g),.6),p.z); c*=rot(a*k.z*.5+k.w); vec2 b=abs(c)-k.xy+k.y; return length(max(b,0.))+min(max(b.x,b.y),0.)-k.y; }
  // drops that flow together
  float drops(vec3 p, vec4 k, vec4 q){ float d=1e3; for(int i=0;i<6;i++){ float f=float(i); vec3 c=k.x*vec3(sin(T*(.7+.11*f)+f*2.4+k.w),cos(T*(.6+.13*f)+f*1.7),.7*sin(T*(.5+.09*f)+f*3.1)); d=smin(d,length(p-c)-k.y*(1.-.09*f),k.z); } return d; }
  // a surface that never crosses itself, cut to a ball: x how fine, y thickness, z size, w phase
  float gyro(vec3 p, vec4 k){ vec3 q=p*k.x+vec3(k.w); float g=dot(sin(q),cos(q.zxy))/k.x; float b=length(p)-k.z; float d=abs(g)*.8-k.y; float h=max(.06-abs(d-b),0.)/.06; return max(d,b)+h*h*.06*.25; }
  // a flower of folded petals: x petals, y how deep, z lean, w phase; Q.z size
  float bloom(vec3 p, vec4 k, vec4 q){ float r=length(p), a=atan(p.y,p.x), e=asin(clamp(p.z/max(r,1e-4),-1.,1.)); float w=cos(e); float f=q.z*(1.+k.y*w*w*sin(k.x*(a+k.z*e)+k.w)+.10*sin(3.*e+T)); return (r-f)*.42; }
  float pill(vec3 p, vec4 k, vec4 q){ vec3 h=k.xyz; float r=min(k.w,min(h.x,h.y)); vec2 a=abs(p.xy)-h.xy+r; float d=length(max(a,0.))+min(max(a.x,a.y),0.)-r; float t=min(h.z,r)*.98; vec2 b=vec2(d+t,abs(p.z)-h.z+t); return length(max(b,0.))+min(max(b.x,b.y),0.)-t; }
  // a tube along y = f(x), the spring curve: x thickness, y height, z how far it is drawn (0..1), w damping; Q.x wave speed
  float bend(float x, vec4 k, vec4 q){ float u=clamp((x/q.y+1.)*.5,0.,1.), w=q.x, d=k.w, m=w*sqrt(1.-d*d); return -(1.-exp(-d*w*u)*(cos(m*u)+d/sqrt(1.-d*d)*sin(m*u))-.5)*k.y; }
  float tube(vec3 p, vec4 k, vec4 q){ float a=q.y, e=mix(-a,a,k.z), x=clamp(p.x,-a,e), d2=length(vec2(p.x-x,p.y-bend(x,k,q))); if(k.y>.002) for(int i=0;i<4;i++){ float y=bend(x,k,q), s=(bend(x+.003,k,q)-bend(x-.003,k,q))/.006; x=clamp(x-.8*((x-p.x)+(y-p.y)*s)/(1.+s*s),-a,e); d2=min(d2,length(vec2(p.x-x,p.y-bend(x,k,q)))); } return length(vec2(d2,p.z))-k.x; }
  OWN
  float map(vec3 p){ return MAP; }
  vec3 nor(vec3 p){ const vec2 e=vec2(1.,-1.); const float h=.0012; return normalize(e.xyy*map(p+e.xyy*h)+e.yyx*map(p+e.yyx*h)+e.yxy*map(p+e.yxy*h)+e.xxx*map(p+e.xxx*h)); }
  float win(vec2 a, vec2 c, vec2 h, float s){ vec2 d=abs(a-c)-h; return (1.-smoothstep(-s,s,d.x))*(1.-smoothstep(-s,s,d.y)); }
  // the studio. At night: black with a few white lights. By day: white with a few black cloths, which is what makes clear glass visible on white
  float studio(vec3 d){ float l=0., g=0.; vec3 a=abs(d)+1e-4;          // l: thin tubes of light, g: large soft ones
    if(d.y<0.){ l+=win(d.xz/a.y,vec2(.1,-.42),vec2(1.7,.075),.02)+.8*win(d.xz/a.y,vec2(-.2,.22),vec2(1.2,.03),.012); g+=win(d.xz/a.y,vec2(0.,-.1),vec2(1.2,.55),.55); }
    if(d.x<0.){ l+=win(d.yz/a.x,vec2(-.1,-.55),vec2(1.6,.08),.02)+.55*win(d.yz/a.x,vec2(0.,-.18),vec2(1.3,.022),.01); g+=.6*win(d.yz/a.x,vec2(0.,.6),vec2(1.,.5),.5); }
    if(d.x>0.){ l+=.9*win(d.yz/a.x,vec2(0.,-.35),vec2(1.5,.05),.015)+.7*win(d.yz/a.x,vec2(-.2,-.95),vec2(1.3,.07),.02); g+=.5*win(d.yz/a.x,vec2(-.4,.2),vec2(.8,.6),.6); }
    if(d.z>0.){ l+=win(d.xy/a.z,vec2(-.62,-.72),vec2(.24,.17),.02)+.6*win(d.xy/a.z,vec2(.85,.30),vec2(.05,.55),.015); }
    if(d.y>0.){ l+=.5*win(d.xz/a.y,vec2(-.2,-.5),vec2(1.3,.04),.02); g+=.35*win(d.xz/a.y,vec2(0.,.0),vec2(1.,.8),.7); }
    if(d.z<0.){ l+=.8*win(d.xy/a.z,vec2(-2.5,-.4),vec2(.35,2.6),.25)+.6*win(d.xy/a.z,vec2(2.9,.3),vec2(.25,2.6),.2)+.5*win(d.xy/a.z,vec2(0.,-2.6),vec2(2.4,.2),.2); }
    l=min(l,1.); g=min(g,1.); if(day>.5) return mix(1.03-.20*g,.02,l);
    float n=.015+2.2*l;                                         // at night: broad soft boxes, so that the glass has a body, and thin tubes for the sparkle
    if(d.y<0.) n+=1.05*win(d.xz/a.y,vec2(0.,-.05),vec2(1.15,.42),.26); else n+=.22*win(d.xz/a.y,vec2(.2,.1),vec2(.9,.4),.4);
    if(d.x<0.) n+=1.25*win(d.yz/a.x,vec2(-.05,.12),vec2(1.0,.24),.14); else n+=.85*win(d.yz/a.x,vec2(-.1,-.02),vec2(.9,.17),.12);
    if(d.z>0.) n+=.8*win(d.xy/a.z,vec2(-.62,-.72),vec2(.24,.17),.02);
    return n; }
  vec3 sky(vec3 p, vec3 d){ vec3 w=(M*vec4(p,1.)).xyz, v=normalize(mat3(M)*d); float e=studio(v); vec3 c=vec3(e); if(!alone&&v.z<-.02){ vec3 q=w+v*((M[3].z-deep-w.z)/v.z); vec4 k=VP*vec4(q,1.); vec2 u=k.xy/k.w*.5+.5; vec2 m=smoothstep(vec2(-.02),vec2(.03),u)*smoothstep(vec2(1.02),vec2(.97),u); float f=m.x*m.y*smoothstep(.10,.42,-v.z); if(f>0.) c=mix(c,texture(behind,clamp(u,.001,.999)).rgb,f); } return c; }
  vec3 env(vec3 d){ return vec3(studio(normalize(mat3(M)*d))); }
  float hash(vec3 p){ p=fract(p*.3183099+.1); p*=17.; return fract(p.x*p.y*p.z*(p.x+p.y+p.z)); }
  float ns(vec3 x){ vec3 i=floor(x), f=fract(x); f=f*f*(3.-2.*f); return mix(mix(mix(hash(i),hash(i+vec3(1,0,0)),f.x),mix(hash(i+vec3(0,1,0)),hash(i+vec3(1,1,0)),f.x),f.y),mix(mix(hash(i+vec3(0,0,1)),hash(i+vec3(1,0,1)),f.x),mix(hash(i+vec3(0,1,1)),hash(i+vec3(1,1,1)),f.x),f.y),f.z); }
  float nm(vec3 p){ vec3 q=p*1.5+vec3(0.,-T*.12,T*.09); q+=.8*vec3(ns(q*1.3),ns(q*1.3+5.2),ns(q*1.3+9.1)); return thick*(.55+.9*ns(q))+60.*p.y; }
  float fres(float c, float n){ float g=sqrt(max(n*n-1.+c*c,0.)); float a=(g-c)/(g+c), b=(c*(g+c)-1.)/(c*(g-c)+1.); return min(1.,.5*a*a*(1.+b*b)); }
  float wave(vec3 p, float c){ float ct=sqrt(1.-(1.-c*c)/1.7689); float s=sin(TAU*1.33*nm(p)*ct/lam); return mix(.5,s*s,.86); }
  void main(){
    vec2 px=vec2(gl_FragCoord.x*fine.x-off.x,view.y-gl_FragCoord.y*fine.y-off.y); vec3 dv=vec3(px-view*.5,-D); vec3 ro=(I*vec4(Vi[3].xyz,1.)).xyz, rd=normalize(mat3(I)*(mat3(Vi)*dv));
    if(clip){ vec3 a=(C*vec4(Vi[3].xyz,1.)).xyz, e=mat3(C)*(mat3(Vi)*dv); vec2 q=abs((a-e*(a.z/e.z)).xy)-cs.xy+cs.z; if(length(max(q,0.))+min(max(q.x,q.y),0.)>cs.z) discard; }
    float b=dot(ro,rd), c=dot(ro,ro)-1.12*1.12, h=b*b-c; if(h<0.) discard; h=sqrt(h); float t=max(-b-h,0.), far=-b+h; bool hit=false; vec3 p=ro;
    for(int i=0;i<110;i++){ p=ro+rd*t; float d=map(p); if(d<.0007){ hit=true; break; } t+=d*.82; if(t>far) break; if(i==109&&d<.01) hit=true; }
    if(!hit) discard;
    float n=ior+disp*((550./lam)*(550./lam)-1.); vec3 col=vec3(0.), p0=p, d0=rd; float thr=1.; bool in_=false;
    for(int e=0;e<11;e++){
      vec3 N=nor(p); if(dot(N,rd)>0.) N=-N; float cs=clamp(-dot(N,rd),0.,1.);
      if(soap){ float F=fres(cs,1.33), w=wave(p,cs), R=4.*F*w/((1.-F)*(1.-F)+4.*F*w); R=min(1.,R*film); col+=thr*R*env(reflect(rd,N)); thr*=1.-R; p+=rd*.006; in_=!in_; }
      else if(!in_){ float F=fres(cs,n), w=wave(p,cs); F=min(1.,F+(1.-F)*film*w*(.25+.75*day*0.+.75*(1.-day))); col+=thr*F*env(reflect(rd,N)); if(e==0) col+=(1.-day)*w*pow(1.-cs,3.)*.38; thr*=(1.-F)*(1.-tint*w*(.16+.84*pow(1.-cs,1.4))); rd=refract(rd,N,1./n); p-=N*.004; in_=true; }
      else { vec3 r=refract(rd,N,n); if(dot(r,r)<.01){ rd=reflect(rd,N); p+=N*.004; } else { float w=wave(p,cs); thr*=1.-tint*w*(.16+.7*pow(1.-cs,1.4)); rd=r; p-=N*.004; in_=false; } }
      // on to the next surface
      float sg=in_?-1.:1., s=0.; bool ok=false; vec3 q=p; for(int i=0;i<96;i++){ q=p+rd*s; float d=sg*map(q); if(d<.0006&&i>0){ ok=true; break; } s+=max(d*.85,max(.0010,.02*abs(d)+.0010)); if(dot(q,q)>1.3) break; } if(!ok&&dot(q,q)<1.25) ok=true;
      if(in_) thr*=exp(-dens*s);
      if(!ok){ col+=thr*sky(q,rd); thr=0.; break; }
      p=q; if(thr<.01) break;
    }
    if(thr>0.) col+=thr*sky(p0,d0);                             // light caught inside: let it go straight on
    o=vec4(col*wgt*gain,1.)*op;
  }`;
  // each shape is its own small program: one program with all of them takes the driver half a minute to build
  const SH = { drops: 'drops(p,A,B)', knot: 'knot(p,A,B)', mark: 'mark(p,A,B)', gyro: 'gyro(p,A)', bloom: 'bloom(p,A,B)', pill: 'pill(p,A,B)', tube: 'tube(p,A,B)', ball: '(length(p)-A.x)', own: 'own(p,A,B)' }, NEAR = { Q: [0, 0, .62, 0] };
  const g = (x, m, s) => Math.exp(-.5 * ((x - m) / s) ** 2), rgb = l => [g(l, 612, 42) + .30 * g(l, 425, 22), g(l, 542, 38), g(l, 455, 27)];
  const Stage = MKFilm.Stage;
  Stage.prototype.glass = function (o) {
    const gl = this.gl, al = this.al * (o.o === undefined ? 1 : MKFilm.clamp(o.o)), s = o.s || 300; if (al < .002 || s <= 0) return;
    const R = 1.12, l = this.mat({ ...o, s }), m = (l[8] *= s, l[9] *= s, l[10] *= s, MKFilm.mul(this.m, l)), c = this.point(m); if (c[2] < 10) return; const k = Math.hypot(m[0], m[1], m[2]), r = k * R * this.D / (c[2] - Math.min(k * R, c[2] * .6)) + 4;
    if (this.dry) { this.dry.push([c[0] + r * .7, c[1], c[0] - r * .7, c[1], c[0] > -r && c[0] < this.w + r && c[1] > -r && c[1] < this.h + r]); return; }
    const own = o.sdf ? `${o.glsl || ''}\nfloat own(vec3 p, vec4 A, vec4 B){ ${/\breturn\b/.test(o.sdf) ? o.sdf : `return ${o.sdf};`} }` : ''; if (o.sdf) o = { shape: 'own', p: [0, 0, 0, 0], ...o }; const key = o.shape + '|' + (o.to || '') + '|' + (o.soap ? 1 : 0) + own, sdf = (n, a, b) => SH[n].replace('A', a).replace('B', b); this.Gs = this.Gs || {}; if (!this.Gs[key]) this.Gs[key] = this.prog(VS, FS.replace('MAP', o.to ? `mix(${sdf(o.shape, 'P', 'Q')},${sdf(o.to, 'P2', 'Q2')},morph)` : sdf(o.shape, 'P', 'Q')).replace('SOAP', o.soap ? 'true' : 'false').replace('OWN', () => own)); this.G = this.Gs[key];
    if (!this.bk) { this.bk = this.target(gl.RGBA16F, gl.HALF_FLOAT); gl.bindTexture(gl.TEXTURE_2D, this.bk.x); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR); this.hues = {}; }
    const q = k * .96 * this.D / c[2]; if (o.id && this.first && this.track) (this.track[o.id] = this.track[o.id] || []).push([this.at, c[0] - q, c[1] - q, c[0] + q, c[1] + q, al]);
    // one wavelength per sample, in an order that has nothing to do with time or lens; scaled so that white stays white
    const n = this.count || 1; let H = this.hues[n]; if (!H) { let st = Math.max(1, Math.round(n * .41421));             // not the golden number: the lens uses that one, and then every colour would sit on its own side of the blur
      const gcd = (a, b) => b ? gcd(b, a % b) : a; while (gcd(st, n) > 1) st++; const L = Array.from({ length: n }, (_, i) => 405 + 285 * ((i * st % n) + .5) / n), W = L.map(rgb), S = [0, 1, 2].map(j => W.reduce((a, w) => a + w[j], 0) / n); H = this.hues[n] = L.map((l, i) => [l, W[i].map((v, j) => v / S[j])]); if (n === 1) H[0] = [550, [1, 1, 1]]; }
    const [lam, wgt] = H[this.no || 0], cur = this.cur || this.one, u = this.G.u;
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, cur.b); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.bk.b); gl.blitFramebuffer(0, 0, this.W, this.H, 0, 0, this.W, this.H, gl.COLOR_BUFFER_BIT, gl.NEAREST); gl.bindFramebuffer(gl.FRAMEBUFFER, cur.b);
    gl.useProgram(this.G.p); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, this.bk.x); gl.uniform1i(u.behind, 0);
    const f = Math.max(1, c[2]), fo = this.focusAt || this.D, coc = this.ap * (f - fo) / f * this.D / fo, dx = this.li[0] * (coc + (this.bl + (o.blur || 0)) * (coc < 0 ? -1 : 1)) + this.ji[0], dy = -(this.li[1] * (coc + (this.bl + (o.blur || 0)) * (coc < 0 ? -1 : 1)) + this.ji[1]);
    gl.uniform4f(u.box, (c[0] + dx - r) / this.w * 2 - 1, 1 - (c[1] + dy + r) / this.h * 2, (c[0] + dx + r) / this.w * 2 - 1, 1 - (c[1] + dy - r) / this.h * 2);
    gl.uniform2f(u.view, this.w, this.h); gl.uniform2f(u.fine, this.w / this.W, this.h / this.H); gl.uniform2f(u.off, dx, dy); gl.uniformMatrix4fv(u.M, false, m); gl.uniformMatrix4fv(u.I, false, MKFilm.inv(m)); gl.uniformMatrix4fv(u.Vi, false, MKFilm.inv(this.V)); gl.uniformMatrix4fv(u.VP, false, this.VP);
    const cl = this.cl; gl.uniform1i(u.clip, cl ? 1 : 0); gl.uniform1i(u.alone, o.alone ? 1 : 0); if (cl) { gl.uniformMatrix4fv(u.C, false, cl.c); gl.uniform3f(u.cs, cl.w / 2, cl.h / 2, cl.r); }
    const v = (q, d) => q === undefined ? d : q; gl.uniform1f(u.D, this.D); gl.uniform1f(u.lam, lam); gl.uniform3f(u.wgt, ...wgt); gl.uniform1f(u.ior, v(o.ior, 1.2)); gl.uniform1f(u.disp, v(o.disp, .065)); gl.uniform1f(u.film, v(o.film, o.soap ? 1 : o.day === 0 ? .42 : .30)); gl.uniform1f(u.tint, v(o.tint, .5)); gl.uniform1f(u.thick, v(o.thick, 390)); gl.uniform1f(u.dens, v(o.dens, .05)); gl.uniform1f(u.deep, v(o.deep, 420)); gl.uniform1f(u.day, v(o.day, 1)); gl.uniform1f(u.op, al); gl.uniform1f(u.gain, v(o.gain, 1)); gl.uniform1f(u.T, v(o.t, this.t));
    gl.uniform4f(u.P, ...o.p); gl.uniform4f(u.Q, ...(o.q || NEAR.Q)); gl.uniform1f(u.morph, o.to ? o.k : 0); gl.uniform4f(u.P2, ...(o.p2 || [0, 0, 0, 0])); gl.uniform4f(u.Q2, ...(o.q2 || NEAR.Q));
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); gl.useProgram(this.P.p); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, this.none);
  };
})();
