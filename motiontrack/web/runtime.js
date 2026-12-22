(() => {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  // curves by name; the browser gets them as linear(...) points
  const pow = k => p => 1 - (1 - p) ** (k + 1);
  const curves = { 'power1.out': pow(1), 'power2.out': pow(2), 'power3.out': pow(3), 'power4.out': pow(4), 'sine.out': p => Math.sin(p * Math.PI / 2),
    'circ.out': p => Math.sqrt(1 - (1 - p) ** 2), 'expo.out': p => 1 - (2 ** (-10 * p) * (1 - p) + (1 - p) ** 6 * p), 'back.out': p => 1 - (1 - p) ** 2 * (2.70158 * (1 - p) - 1.70158) };
  const ease = n => curves[n] ? `linear(${Array.from({ length: 61 }, (_, k) => +curves[n](k / 60).toFixed(4)).join(',')})` : n;
  const css = s => ({ ...('opacity' in s && { opacity: s.opacity }), ...('inset' in s && { clipPath: `inset(${s.inset})` }),
    ...(('x' in s || 'y' in s || 'scale' in s) && { transform: `translate(${s.x ?? 0}, ${s.y ?? 0}) scale(${s.scale ?? 1})` }) });
  const words = e => {                                   // each word gets a mask and a part that slides behind it
    const list = e.textContent.trim().split(/\s+/); e.setAttribute('aria-label', list.join(' ')); e.textContent = '';
    return list.map((w, k) => {
      const m = document.createElement('span'), i = document.createElement('span'); m.ariaHidden = 'true'; i.textContent = w;
      m.style.cssText = 'display:inline-block;overflow:hidden;vertical-align:top;padding:.08em .05em .16em;margin:-.08em -.05em -.16em'; i.style.display = 'inline-block';
      m.append(i); e.append(m, k < list.length - 1 ? ' ' : ''); return i;
    });
  };
  const play = (els, r) => els.map((e, k) => {
    const n = els.length - 1, wait = (r.delay ?? 0) + (r.total !== undefined ? (n ? r.total * k / n : 0) : (r.step ?? 0) * k);
    return Object.entries(r.parts).map(([, p]) => { const a = e.animate([css(p.from), css(p.to)], { duration: p.seconds * 1000, delay: wait * 1000, easing: ease(p.ease), fill: 'both' }); a.pause(); return a; });
  }).flat();
  for (const r of MOTION) for (const box of r.together ? [null] : document.querySelectorAll(r.what)) {
    const els = r.together ? [...document.querySelectorAll(r.what)] : r.split === 'words' ? words(box) : [box];
    if (r.on === 'load') play(els, r).forEach(a => a.play());
    if (r.on === 'view') {
      const run = play(els, r), seen = new IntersectionObserver(([e]) => { if (e.isIntersecting) { run.forEach(a => a.play()); seen.disconnect(); } }, { rootMargin: `0px 0px ${Math.round((r.at - 1) * 100)}% 0px` });
      seen.observe(box);
    }
    if (r.on === 'scroll down') {
      const [a] = play(els, r); let last = scrollY, off = false;
      addEventListener('scroll', () => { const down = scrollY > last && scrollY > r.after; if (down !== off && scrollY !== last) { off = down; a.playbackRate = off ? 1 : -1; a.play(); } last = scrollY; }, { passive: true });
    }
    if (r.on === 'crossing the screen') {
      const move = () => { const f = box.parentElement.getBoundingClientRect(), p = Math.min(1, Math.max(0, (innerHeight - f.top) / (innerHeight + f.height)));
        box.style.transform = `translateY(${r.from + (r.to - r.from) * p}%) scale(${r.scale})`; };
      addEventListener('scroll', move, { passive: true }); addEventListener('resize', move); move();
    }
  }
})();
