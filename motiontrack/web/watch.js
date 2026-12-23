// MotionK: reads how every element of a live page changes, frame by frame, and takes a still copy of the page.
(function () {
  if (window.__motionkWatch) return;
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'LINK', 'META', 'HEAD', 'TITLE', 'BASE', 'TEMPLATE']);
  const PROPS = ['transform', 'translate', 'rotate', 'scale', 'opacity', 'filter', 'clip-path', 'background-color', 'color',
    'visibility', 'display', 'border-top-left-radius', 'border-top-right-radius', 'border-bottom-left-radius',
    'border-bottom-right-radius', 'background-position', 'box-shadow', 'pointer-events'];
  const SVG = ['d', 'cx', 'cy', 'r', 'x', 'y', 'rx', 'ry', 'stroke-dashoffset', 'stroke-dasharray', 'fill', 'stroke'];
  const INHERITED = new Set(['color', 'visibility', 'fill', 'stroke', 'pointer-events']);
  const ids = new WeakMap(), els = [], last = [], spot = [], inline = [], pseudo = [];
  let frame = -1, now = null;                       // now: what this frame's picture shows, once it is known

  // In a transform a percentage is a share of the element's transform-box, but Chrome reports it as a share of the border
  // box, also when it draws it by the content box (linear.app: words with 30 px of padding, 20.8 px reported, 8.8 px drawn).
  function drawn(el, st, v) {
    if (v === 'none' || el instanceof SVGElement || !/^(content|fill)-box$/.test(st.transformBox)) return v;
    try {
      const n = p => parseFloat(st.getPropertyValue(p)) || 0, all = st.boxSizing === 'border-box';
      const edge = (a, b) => n('padding-' + a) + n('padding-' + b) + n('border-' + a + '-width') + n('border-' + b + '-width');
      const size = [n('width') - (all ? edge('left', 'right') : 0), n('height') - (all ? edge('top', 'bottom') : 0)];
      const text = el.computedStyleMap().get('transform').toString();
      if (!text.includes('%')) return v;
      const m = new DOMMatrix(text.replace(/translate(X|Y|3d)?\(((?:[^()]|\([^()]*\))*)\)/g, (_, k, args) => `translate${k || ''}(` + args.split(',').map((a, i) =>
        a.replace(/(-?[\d.]+(?:e-?\d+)?)%/g, (_, x) => x * size[k === 'Y' ? 1 : i] / 100 + 'px')).join(',') + ')'));
      return m.toString();
    } catch (_) { return v; }
  }

  function values(el, id) {
    const st = getComputedStyle(el), up = el.parentElement && getComputedStyle(el.parentElement), out = {};
    const more = inline[id] || (inline[id] = new Set());
    if (el.style) for (const p of el.style) if (!p.startsWith('transition') && !p.startsWith('animation') && !/^(background-(image|size|repeat|attachment|origin|clip|position-[xy]))$/.test(p)) more.add(p);
    const read = p => {
      let v = st.getPropertyValue(p);
      // the browser reports grid tracks in used px, which is not what was set when they are sized in fr
      if (p.startsWith('grid-template-') && p !== 'grid-template-areas') try { v = el.computedStyleMap().get(p).toString(); } catch (_) {}
      if (p === 'transform') v = drawn(el, st, v);
      out[p] = up && INHERITED.has(p) && up.getPropertyValue(p) === v ? 'inherit' : v;
    };
    PROPS.forEach(read);
    if (el instanceof SVGElement) SVG.forEach(read);
    more.forEach(p => { if (!(p in out)) read(p); });
    if (pseudo[id]) for (const k of pseudo[id]) { const [w, p] = k.split('|'); out[k] = getComputedStyle(el, w).getPropertyValue(p); }
    if (!el.firstElementChild && el.textContent.length < 200) out['#text'] = el.textContent;
    return out;
  }

  // What a page does right after a picture (React answers a scroll in a task of its own) is only seen in the next one. So
  // the page is read inside the frame, after the page's own frame callbacks, and again if something still changes it before the picture.
  const raf = window.requestAnimationFrame.bind(window);
  const late = () => { if (now) scan(); };
  window.requestAnimationFrame = function requestAnimationFrame(f) { return raf(t => { try { f(t); } finally { late(); } }); };
  if (window.ResizeObserver) window.ResizeObserver = class ResizeObserver extends window.ResizeObserver {
    constructor(f) { super(typeof f === 'function' ? function (...a) { try { f.apply(this, a); } finally { late(); } } : f); }
  };
  function arm() { now = null; raf(() => { now = { ch: new Map() }; frame++; scan(); }); }
  function read() {
    if (!now) { now = { ch: new Map() }; frame++; scan(); }
    const gl = window.__motionkGL; if (gl) gl.frame();
    const { scroll, live, box } = now, ch = [...now.ch.values()];
    now = null;
    return { scroll, ch, live, box };
  }

  function scan() {
    const gl = window.__motionkGL;
    // whatever the browser itself is animating (CSS transitions and animations, Web Animations) is watched too
    for (const a of document.getAnimations()) {
      const e = a.effect, el = e && e.target;
      if (!el) continue;
      const id = ids.get(el); if (id === undefined) continue;
      const which = e.pseudoElement, box = which ? pseudo : inline;
      if (which && which !== '::before' && which !== '::after') continue;
      const more = which ? { add: p => (box[id] || (box[id] = new Set())).add(which + '|' + p) } : box[id] || (box[id] = new Set());
      if (a.transitionProperty) more.add(a.transitionProperty);
      else try { for (const k of e.getKeyframes()) for (const p in k) if (!['offset', 'computedOffset', 'easing', 'composite'].includes(p)) more.add(p.replace(/[A-Z]/g, c => '-' + c.toLowerCase())); } catch (_) {}
    }
    const ch = { push: c => { const k = c[0] + ' ' + c[1], was = now.ch.get(k); if (!was) now.ch.set(k, c); else if (was[3] === c[2]) now.ch.delete(k); else was[2] = c[2]; } };
    const box = {}, seen = new Set(), all = [document.documentElement, ...document.documentElement.querySelectorAll('*')];
    for (const el of all) {
      if (SKIP.has(el.tagName) || el.closest('head')) continue;
      let id = ids.get(el);
      if (id === undefined) {
        id = els.length; ids.set(el, id); els.push(el); last.push(null); spot.push(null);
        if (frame) ch.push([id, '#here', '1', '0']);
      } else if (spot[id] && spot[id].gone) ch.push([id, '#here', '1', '0']);
      seen.add(id);
      spot[id] = { up: el.parentElement, next: el.nextElementSibling, gone: false };
      const v = values(el, id), w = last[id];
      if (w) for (const p in v) if (v[p] !== w[p]) ch.push([id, p, v[p], w[p] === undefined ? v[p] : w[p]]);
      last[id] = v;
      const r = el.getBoundingClientRect();
      if (r.width && r.height && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth) box[id] = [r.left, r.top, r.width, r.height].map(v => Math.round(v * 10) / 10);
    }
    for (let id = 0; id < els.length; id++) if (!seen.has(id) && !spot[id].gone) { spot[id].gone = true; ch.push([id, '#here', '0', '1']); }
    const live = [];
    for (const el of document.querySelectorAll('video,canvas,iframe')) {
      if (gl && el.tagName === 'CANVAS' && gl.has(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width > 1 && r.height > 1 && r.bottom > 0 && r.top < innerHeight) live.push([r.left, r.top, r.right, r.bottom].map(Math.round));
    }
    Object.assign(now, { scroll: [scrollX, scrollY], live, box });
  }

  // HTML that scripts built can be impossible to write down: a <div> inside a <p> splits the <p> when it is read
  // again. Where that happens the children travel as data, and the player builds them.
  function mend(root) {
    const pack = n => n.nodeType === 3 ? n.data : n.nodeType !== 1 ? '' :
      [n.namespaceURI === 'http://www.w3.org/1999/xhtml' ? n.tagName.toLowerCase() : [n.namespaceURI, n.tagName], [...n.attributes].map(a => [a.name, a.value]), [...n.childNodes].map(pack)];
    const ok = n => { const t = document.createElement('template'); t.innerHTML = n.outerHTML; return t.content.childNodes.length === 1 && t.content.firstChild.outerHTML === n.outerHTML; };
    const visit = n => {
      if (ok(n)) return;
      const bad = [...n.children].filter(c => !ok(c));
      if (bad.length) bad.forEach(visit);
      if (!bad.length || !ok(n)) { const kids = JSON.stringify([...n.childNodes].map(pack)); n.textContent = ''; n.setAttribute('data-kids', kids); }
    };
    [...root.children].forEach(visit);
  }

  function names() {
    return els.map(el => {
      const text = (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40), cls = typeof el.className === 'string' ? el.className.trim().split(/\s+/)[0] : '';
      return [el.tagName.toLowerCase(), cls || '', text, spot[ids.get(el)].up ? ids.get(spot[ids.get(el)].up) : -1];
    });
  }

  function still() {
    // put back what the page removed (loaders, splash screens), so the copy has everything that was ever on screen
    els.forEach((el, id) => {
      const s = spot[id];
      if (el.isConnected || !s.up || !s.up.isConnected) return;
      s.up.insertBefore(el, s.next && s.next.parentElement === s.up ? s.next : null);
    });
    const live = [document.documentElement, ...document.documentElement.querySelectorAll('*')];
    const copy = document.documentElement.cloneNode(true), same = [copy, ...copy.querySelectorAll('*')], extra = [];
    live.forEach((el, k) => {
      const c = same[k], id = ids.get(el);
      if (id !== undefined) c.setAttribute('data-mk', id);
      else if (!SKIP.has(el.tagName) && !el.closest('head')) { extra.push(c); return; }               // made after the last picture: nobody saw it
      if (id !== undefined && last[id] && !el.firstElementChild && '#text' in last[id] && el.textContent !== last[id]['#text']) c.textContent = last[id]['#text'];
      for (const a of [...c.attributes]) if (/^on/i.test(a.name)) c.removeAttribute(a.name);
      if (el.tagName === 'IMG') { if (el.currentSrc) c.setAttribute('src', el.currentSrc); ['srcset', 'sizes', 'loading'].forEach(a => c.removeAttribute(a)); }
      if (el.tagName === 'STYLE' && el.sheet) { try { c.textContent = [...el.sheet.cssRules].map(r => r.cssText).join('\n'); } catch (_) {} }
      if (el.tagName === 'VIDEO') { c.removeAttribute('autoplay'); c.setAttribute('preload', 'auto'); }
      if (el.tagName === 'CANVAS' && !(window.__motionkGL && window.__motionkGL.has(el))) try { const i = document.createElement('img'); for (const a of c.attributes) i.setAttribute(a.name, a.value); i.src = el.toDataURL(); c.replaceWith(i); } catch (_) {}
    });
    extra.forEach(c => c.remove());
    copy.querySelectorAll('script,noscript,base,iframe,link[as=script],link[rel=modulepreload],meta[http-equiv]').forEach(e => e.remove());
    copy.querySelectorAll('source').forEach(e => { if (e.parentElement && e.parentElement.tagName === 'PICTURE') e.remove(); });
    const adopted = (document.adoptedStyleSheets || []).map(s => [...s.cssRules].map(r => r.cssText).join('\n')).join('\n');
    const body = copy.querySelector('body'); if (body) mend(body);
    const head = copy.querySelector('head') || copy.insertBefore(document.createElement('head'), copy.firstChild);
    const base = document.createElement('base'); base.href = location.href; head.insertBefore(base, head.firstChild);
    const st = document.createElement('style');
    st.textContent = adopted + '\n*,*::before,*::after{animation:none!important;transition:none!important}html{scroll-behavior:auto!important}';
    head.appendChild(st);
    return { html: copy.outerHTML, gl: window.__motionkGL ? window.__motionkGL.all(ids) : null, last, mk: els.map(e => e.dataset && e.dataset.mk !== undefined ? +e.dataset.mk : null), names: names(), size: [document.documentElement.scrollWidth, document.documentElement.scrollHeight] };
  }
  // where an element is right now, and the nearest spot around it where nothing reacts to the mouse
  function at(id, fx = .5, fy = .5) { const r = els[id].getBoundingClientRect(); return [r.left + r.width * fx, r.top + r.height * fy]; }
  function away(x, y) {
    let best = null;
    for (let i = 1; i < 24; i++) for (let j = 1; j < 16; j++) {
      const px = innerWidth * i / 24, py = innerHeight * j / 16, e = document.elementFromPoint(px, py), d = Math.hypot(px - x, py - y);
      if (e && getComputedStyle(e).cursor !== 'pointer' && !e.closest('a,button,[role=button],input,select,textarea') && d > 60 && (!best || d < best[0])) best = [d, px, py];
    }
    return best ? best.slice(1) : [innerWidth / 2, innerHeight - 2];
  }
  window.__motionkWatch = { arm, read, still, at, away };
})();
