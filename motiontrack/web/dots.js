// MotionK: reads where a canvas's own drawing program puts every point. Runs in our copy of a page, before its player:
// the canvas is opened as WebGL 2, which can hand back what the vertex program worked out (transform feedback).
(function () {
  const get = HTMLCanvasElement.prototype.getContext, out = [], SIZE = { float: 1, vec2: 2, vec3: 3, vec4: 4 };
  window.__motionk = window.__motionk || {};        // the player waits for us instead of playing by itself
  window.__motionkDots = { take() { return out.splice(0); }, on: false, problems: [] };

  function extend(src) {                            // also hand out the program's own 3D position, where it has one
    const attrs = [...src.matchAll(/(?<=^|[;}])\s*(?:layout\s*\([^)]*\)\s*)?(?:attribute|in)\s+(?:(?:high|medium|low)p\s+)?vec[34]\s+(\w+)\s*;/gm)].map(m => m[1]);
    const main = src.search(/void\s+main\s*\(/), body = src.slice(main);
    const own = attrs.length && body.match(new RegExp(`vec3\\s+(\\w+)\\s*=\\s*(?:vec3\\s*\\(\\s*)?(?:${attrs.join('|')})(?:\\.xyz)?\\s*\\)?\\s*;`));
    if (main < 0 || !own) return null;
    return src.slice(0, main) + (/^\s*#version 300/.test(src) ? 'out' : 'varying') + ' vec3 mk_own;\n' + body.replace(/gl_Position\s*=(?!=)/g, m => `mk_own = ${own[1]}; ${m}`);
  }

  HTMLCanvasElement.prototype.getContext = function (kind, o) {
    if (!/^webgl2?$/.test(kind)) return get.call(this, kind, o);
    const canvas = this, g = get.call(this, 'webgl2', o), text = new Map(), parts = new Map(), layout = new Map();
    let now = null, order = 0;
    if (!g) return g;
    const own = k => g[k].bind(g), [source, compile, attach, link, use, arrays, ext] = ['shaderSource', 'compileShader', 'attachShader', 'linkProgram', 'useProgram', 'drawArrays', 'getExtension'].map(own);
    g.shaderSource = (s, t) => { text.set(s, t); source(s, t); };
    g.compileShader = s => {
      compile(s);
      if (g.getShaderParameter(s, g.SHADER_TYPE) !== g.VERTEX_SHADER) return;
      const t = extend(text.get(s) || '');
      if (!t) return;
      source(s, t); compile(s);
      if (g.getShaderParameter(s, g.COMPILE_STATUS)) text.set(s, t); else { source(s, text.get(s)); compile(s); }
    };
    g.attachShader = (p, s) => { if (g.getShaderParameter(s, g.SHADER_TYPE) === g.VERTEX_SHADER) parts.set(p, s); attach(p, s); };
    g.linkProgram = p => {
      const t = (text.get(parts.get(p)) || '').replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, ''), head = t.slice(0, Math.max(0, t.search(/void\s+main\s*\(/)));
      const vars = [...head.matchAll(/(?<=^|[;}])\s*(?:flat\s+|smooth\s+)?(?:varying|out)\s+(?:(?:high|medium|low)p\s+)?(float|vec[234])\s+(\w+)\s*;/gm)].map(m => [m[2], SIZE[m[1]]]);
      const all = [['gl_Position', 4], ...(/gl_PointSize\s*=/.test(t) ? [['gl_PointSize', 1]] : []), ...vars];
      for (const want of [all, all.slice(0, 1)]) {
        g.transformFeedbackVaryings(p, want.map(v => v[0]), g.INTERLEAVED_ATTRIBS); link(p);
        if (g.getProgramParameter(p, g.LINK_STATUS)) { layout.set(p, { id: layout.size, vars: want }); return; }
      }
      window.__motionkDots.problems.push(g.getProgramInfoLog(p) || 'a program did not link');
    };
    g.useProgram = p => { now = p; use(p); };
    // what WebGL 1 pages ask for by an extension is built into WebGL 2
    g.getExtension = n => n === 'OES_vertex_array_object' ? { createVertexArrayOES: () => g.createVertexArray(), bindVertexArrayOES: v => g.bindVertexArray(v), deleteVertexArrayOES: v => g.deleteVertexArray(v) }
      : n === 'ANGLE_instanced_arrays' ? { drawArraysInstancedANGLE: (...a) => g.drawArraysInstanced(...a), drawElementsInstancedANGLE: (...a) => g.drawElementsInstanced(...a), vertexAttribDivisorANGLE: (...a) => g.vertexAttribDivisor(...a) } : ext(n);
    g.drawArrays = (mode, first, n) => {
      const L = layout.get(now);
      if (mode !== g.POINTS || !window.__motionkDots.on || !L || g.getParameter(g.FRAMEBUFFER_BINDING)) return arrays(mode, first, n);
      const wide = L.vars.reduce((s, v) => s + v[1], 0), b = g.createBuffer(), TF = g.TRANSFORM_FEEDBACK_BUFFER;
      g.bindBufferBase(TF, 0, b); g.bufferData(TF, n * wide * 4, g.STREAM_READ);
      g.beginTransformFeedback(mode); arrays(mode, first, n); g.endTransformFeedback();
      const v = new Float32Array(n * wide); g.getBufferSubData(TF, 0, v);
      g.bindBufferBase(TF, 0, null); g.deleteBuffer(b);
      const u = g.getUniformLocation(now, 'projectionMatrix'), P = u && g.getUniform(now, u), bytes = new Uint8Array(v.buffer);
      let s = ''; for (let i = 0; i < bytes.length; i += 32768) s += String.fromCharCode(...bytes.subarray(i, i + 32768));
      out.push({ canvas: +canvas.dataset.mk, program: L.id, first, n, vars: L.vars, size: [canvas.width, canvas.height], P: P && P.length === 16 ? [...P] : null, data: btoa(s) });
    };
    return g;
  };
})();
