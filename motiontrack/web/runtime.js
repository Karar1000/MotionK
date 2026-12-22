(() => {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  // curves by name; the browser gets them as linear(...) points
  const pow = k => p => 1 - (1 - p) ** (k + 1);
  const curves = { 'power1.out': pow(1), 'power2.out': pow(2), 'power3.out': pow(3), 'power4.out': pow(4), 'sine.out': p => Math.sin(p * Math.PI / 2),
    'circ.out': p => Math.sqrt(1 - (1 - p) ** 2), 'expo.out': p => 1 - (2 ** (-10 * p) * (1 - p) + (1 - p) ** 6 * p), 'back.out': p => 1 - (1 - p) ** 2 * (2.70158 * (1 - p) - 1.70158) };
  const ease = n => curves[n] ? `linear(${Array.from({ length: 61 }, (_, k) => +curves[n](k / 60).toFixed(4)).join(',')})` : n;
  const css = s => ({ ...('opacity' in s && { opacity: s.opacity }), ...('inset' in s && { clipPath: `inset(${s.inset})` }),
    ...('shape' in s && { clipPath: s.shape }), ...(['x', 'y', 'scale', 'scaleY', 'rotate'].some(k => k in s) && { transform: `translate(${s.x ?? 0}, ${s.y ?? 0}) rotate(${s.rotate ?? '0deg'}) scale(${s.scale ?? 1}, ${s.scaleY ?? s.scale ?? 1})` }) });
  const words = e => {                                   // each word gets a mask and a part that slides behind it
    const list = e.textContent.trim().split(/\s+/); e.setAttribute('aria-label', list.join(' ')); e.textContent = '';
    return list.map((w, k) => {
      const m = document.createElement('span'), i = document.createElement('span'); m.ariaHidden = 'true'; i.textContent = w;
      m.style.cssText = 'display:inline-block;overflow:hidden;vertical-align:top;padding:.08em .05em .16em;margin:-.08em -.05em -.16em'; i.style.display = 'inline-block';
      m.append(i); e.append(m, k < list.length - 1 ? ' ' : ''); return i;
    });
  };
  const lines = e => {                                   // the lines as the browser broke them, each behind its own mask
    const list = e.textContent.trim().split(/\s+/), probe = list.map(w => Object.assign(document.createElement('span'), { textContent: w })), rows = [];
    e.setAttribute('aria-label', list.join(' ')); e.textContent = ''; probe.forEach((s, k) => e.append(s, k < list.length - 1 ? ' ' : ''));
    probe.forEach((s, k) => { const y = s.offsetTop, r = rows[rows.length - 1]; if (r && Math.abs(r.y - y) < 4) r.w.push(list[k]); else rows.push({ y, w: [list[k]] }); });
    e.textContent = ''; return rows.map(r => {
      const m = document.createElement('span'), i = document.createElement('span'); m.ariaHidden = 'true'; i.textContent = r.w.join(' ');
      m.style.cssText = 'display:block;overflow:hidden;white-space:nowrap;padding:.08em .05em .16em;margin:-.08em -.05em -.16em'; i.style.cssText = 'display:inline-block;transform-origin:left top'; m.append(i); e.append(m); return i; });
  };
  const stage = {}, make = kind => {                     // a curtain in the page's own two colours, with a bar that fills on it
    if (!stage.curtain) { const c = stage.curtain = document.createElement('div'), b = stage.bar = document.createElement('div'), s = getComputedStyle(document.body); c.ariaHidden = 'true'; c.className = 'curtain'; b.className = 'bar';
      c.style.cssText = `position:fixed;inset:0;z-index:95;display:grid;place-items:center;background:${s.color}`; b.style.cssText = `width:3px;height:110px;background:${/, 0\)$/.test(s.backgroundColor) ? '#fff' : s.backgroundColor};transform-origin:center bottom`;
      const hold = stage['bar leaves'] = document.createElement('div'); hold.className = 'bar-holder'; hold.append(b); c.append(hold); document.body.append(c); }
    return stage[kind]; };
  // a row with `after` waits for another row, not for a clock: with more words, or a slower curve, everything behind it moves along
  const marks = {}, value = n => {                       // a curve as a function of time, also for cubic-bezier(...)
    if (curves[n]) return curves[n]; const c = (/cubic-bezier\((.*)\)/.exec(n) ?? [0, { ease: '.25,.1,.25,1', 'ease-in': '.42,0,1,1', 'ease-out': '0,0,.58,1', 'ease-in-out': '.42,0,.58,1' }[n] ?? '0,0,1,1'])[1].split(',').map(Number);
    const b = (a, d, t) => 3 * a * t * (1 - t) ** 2 + 3 * d * t * t * (1 - t) + t ** 3; return p => { let l = 0, h = 1; for (let k = 0; k < 40; k++) { const t = (l + h) / 2; b(c[0], c[2], t) < p ? l = t : h = t; } return b(c[1], c[3], l); };
  };
  const mark = (r, n) => {                               // when it begins, when its last part begins, looks finished (95 % there) and is finished
    const w = marks[r.after], begins = (w ? r.mark === 'under way' ? w.at(r.done) : w[r.mark ?? 'begins'] : 0) + (r.wait ?? 0) + (r.delay ?? 0), last = begins + (r.total !== undefined ? (n > 1 ? r.total : 0) : (r.step ?? 0) * (n - 1));
    const lead = Object.values(r.parts).reduce((a, b) => b.seconds > a.seconds ? b : a), f = value(lead.ease), at = p => { let k = 0; while (k < 400 && f(k / 400) < p) k++; return last + lead.seconds * k / 400; };
    marks[r.name] = { begins, at, 'last begins': last, next: last + (r.step ?? (n > 1 ? (r.total ?? 0) / (n - 1) : 0)), arrives: at(.95), ends: last + lead.seconds }; return begins;
  };
  const play = (els, r) => els.map((e, k) => {
    const n = els.length - 1, wait = (r.start ?? r.delay ?? 0) + (r.total !== undefined ? (n ? r.total * k / n : 0) : (r.step ?? 0) * k);
    return Object.entries(r.parts).map(([, p]) => { const a = e.animate([css(p.from), css(p.to)], { duration: p.seconds * 1000, delay: wait * 1000, easing: ease(p.ease), fill: 'both' }); a.pause(); return a; });
  }).flat();
  const clamp = v => Math.min(1, Math.max(0, v)), follow = f => { addEventListener('scroll', f, { passive: true }); addEventListener('resize', f); new ResizeObserver(f).observe(document.body); f(); };      // fonts and pictures that arrive late move things too
  // a held section stands in a taller box, sticks to the screen while that box passes, and can grow on the way in and shrink on the way out
  for (const r of MOTION) if (r.on === 'held') for (const box of document.querySelectorAll(r.what)) {
    const room = document.createElement('div'); room.style.height = `${(r.height + r.for) * 100}vh`; room.style.marginTop = getComputedStyle(box).marginTop;
    box.before(room); room.append(box); box.style.cssText += `;position:sticky;top:${r.top * 100}vh;height:${r.height * 100}vh;margin:0`; r.room = room;
    if (r.inset) follow(() => {
      const f = room.getBoundingClientRect(), vh = innerHeight, g = Math.min(r.in ? clamp((r.in[0] - f.top / vh) / (r.in[0] - r.in[1])) : 1, r.out ? clamp((f.bottom / vh - r.out[1]) / (r.out[0] - r.out[1])) : 1);
      const at = ([a, b]) => `${+(a + (b - a) * g).toFixed(2)}px`; box.style.clipPath = `inset(0px ${at(r.inset)} round ${at(r.corner ?? [0, 0])})`;
    });
  }
  // the page takes another colour from one section to the next
  for (const r of MOTION) if (r.on === 'page colour') {
    const from = document.querySelector(r.what), until = document.querySelector(r.until), head = document.querySelector('header'), all = [document.body];
    if (head && getComputedStyle(head).backgroundColor !== 'rgba(0, 0, 0, 0)') all.push(head);
    all.forEach(e => { e.style.transition = `background-color ${r.seconds}s ease, color ${r.seconds}s ease`; });
    follow(() => {
      const vh = innerHeight, room = MOTION.find(m => m.on === 'held' && m.what === r.what)?.room;
      const on = (room && r.held !== undefined ? -room.getBoundingClientRect().top / vh >= r.held : from.getBoundingClientRect().top / vh <= r.at) && until.getBoundingClientRect().top / vh > r.at;
      all.forEach(e => { e.style.backgroundColor = on ? r.paper : ''; e.style.color = on ? r.ink : ''; });
    });
  }
  // from wherever something is right now to where it should go, so that a quick mouse never makes it jump
  const go = (e, to, t) => { const s = getComputedStyle(e), from = {}; for (const k in to) from[k] = s[k]; e.animate([from, to], { duration: t.seconds * 1000, delay: (t.delay ?? 0) * 1000, easing: ease(t.ease), fill: 'forwards' }); };
  const mouse = matchMedia('(hover: hover)').matches;
  for (const r of MOTION) if (r.on === 'hover') for (const e of document.querySelectorAll(r.what)) {
    const s = getComputedStyle(e), text = e.textContent.trim(), steps = [];                 // steps: [element, state over it, state away from it, timing]
    if (r.label && text) {                                                                   // the word rolls away and its copy rolls in
      const mask = document.createElement('span'), a = document.createElement('span'), b = document.createElement('span'), up = r.label.in.shift < 0 ? 1 : -1, d = Math.abs(r.label.in.shift);
      mask.style.cssText = 'position:relative;z-index:1;display:inline-block;overflow:hidden;vertical-align:top'; a.style.cssText = 'display:inline-block;position:relative'; b.style.cssText = `position:absolute;left:0;top:${up * d}%;white-space:nowrap`;
      e.setAttribute('aria-label', text); mask.ariaHidden = 'true'; a.textContent = b.textContent = text; a.append(b); mask.append(a); e.textContent = ''; e.append(mask);
      steps.push([a, { transform: `translateY(${-up * d}%)` }, { transform: 'translateY(0%)' }, r.label]);
      if (r.copy) { b.style.transform = `scale(${r.copy.in.scale})`; steps.push([b, { transform: 'scale(1)' }, { transform: `scale(${r.copy.in.scale})` }, r.copy]); }
      if (r.fill) b.style.color = s.backgroundColor;
    }
    if (r.fill) {                                                                            // the button's text colour floods in and the text takes the button's colour
      const box = document.createElement('span'), f = document.createElement('span'), away = `translate(${r.fill.in.x * 101}%, ${r.fill.in.y * 101}%)`;
      if (s.position === 'static') e.style.position = 'relative'; box.style.cssText = 'position:absolute;inset:0;overflow:hidden;border-radius:inherit'; f.style.cssText = `position:absolute;inset:0;background:${s.color};transform:${away}`;
      f.style.borderRadius = `${r.fill.in.radius} ${r.fill.in.radius} 0 0`; box.append(f); e.prepend(box);
      const edge = { in: r.fill.in.edge ?? r.fill.in, out: r.fill.out?.edge ?? r.fill.out ?? r.fill.in.edge };    // its round edge straightens in its own time
      steps.push([f, { transform: 'translate(0%, 0%)' }, { transform: away }, r.fill], [f, { borderRadius: '0%' }, { borderRadius: f.style.borderRadius }, edge]);
    }
    if (r.self) steps.push([e, { scale: r.self.in.scale.join(' ') }, { scale: '1 1' }, r.self]);
    if (r.picture) steps.push([e, { scale: `${r.picture.in.scale[1]}` }, { scale: `${r.picture.in.scale[0]}` }, r.picture]);
    for (const [k, css] of [['background-color', 'backgroundColor'], ['color', 'color'], ['opacity', 'opacity']]) if (r[k]) { const v = r[k].in.to; steps.push([e, { [css]: v.length > 1 ? `rgba(${v})` : v[0] }, { [css]: s[css] }, r[k]]); }
    const on = () => steps.forEach(([x, a, , t]) => go(x, a, t.in)), off = () => steps.forEach(([x, , b, t]) => go(x, b, t.out ?? t.in));
    if (mouse) { e.addEventListener('mouseenter', on); e.addEventListener('mouseleave', off); }
    e.addEventListener('focus', () => e.matches(':focus-visible') && on()); e.addEventListener('blur', off);
  }
  // a dot that trails the mouse and grows over anything that can be clicked
  for (const r of MOTION) if (r.on === 'pointer' && mouse) {
    const dot = document.createElement('div'), ink = document.createElement('div'), [small, big] = r.size ?? [10, 10]; let shown = false;
    dot.style.cssText = `position:fixed;left:0;top:0;z-index:99;pointer-events:none;opacity:0;${r.invert ? 'mix-blend-mode:difference' : ''}`; dot.ariaHidden = 'true';
    ink.style.cssText = `width:${big}px;height:${big}px;margin:${-big / 2}px;border-radius:50%;background:${r.invert ? '#fff' : 'currentColor'};transform:scale(${small / big})`; document.body.append(dot);
    const skin = document.createElement('div'); skin.append(ink); dot.append(skin); let goal = [0, 0], busy = false;
    const pull = () => {                                                                     // the further it still has to go, the longer it is pulled
      const m = new DOMMatrix(getComputedStyle(dot).transform), x = goal[0] - m.e, y = goal[1] - m.f, far = Math.hypot(x, y), s = Math.min(far * r.stretch.per_px, r.stretch.most);
      skin.style.transform = far > .1 ? `rotate(${Math.atan2(y, x)}rad) scale(${1 + s}, ${1 - s})` : ''; busy = far > .1; if (busy) requestAnimationFrame(pull); };
    addEventListener('mousemove', m => { const to = { transform: `translate(${m.clientX}px, ${m.clientY}px)` }; if (!shown) { shown = true; dot.style.opacity = 1; dot.style.transform = to.transform; } else go(dot, to, r); goal = [m.clientX, m.clientY]; if (r.stretch && !busy) { busy = true; requestAnimationFrame(pull); } }, { passive: true });
    let was = false; addEventListener('mouseover', m => { const is = !!m.target.closest('a[href],button,[role=button]'); if (is !== was) { was = is; go(ink, { transform: `scale(${is ? 1 : small / big})` }, r.over ?? r); } });
    document.documentElement.addEventListener('mouseleave', () => { shown = false; dot.style.opacity = 0; });
  }
  const start = () => { for (const r of MOTION) if (!['held', 'page colour', 'hover', 'pointer'].includes(r.on)) for (const box of r.make ? [make(r.make)] : r.together ? [null] : document.querySelectorAll(r.what)) {
    const els = r.together ? [...document.querySelectorAll(r.what)] : r.split === 'words' ? words(box) : r.split === 'lines' ? lines(box) : [box];
    if (r.on === 'load') { r.start = mark(r, els.length); play(els, r).forEach(a => a.play()); }
    if (r.on === 'view') {
      const run = play(els, r), seen = new IntersectionObserver(([e]) => { if (e.isIntersecting) { run.forEach(a => a.play()); seen.disconnect(); } }, { rootMargin: `0px 0px ${Math.round((r.at - 1) * 100)}% 0px` });
      seen.observe(box);
    }
    if (r.on === 'scroll down') {
      const [a] = play(els, r); let last = scrollY, off = false;
      addEventListener('scroll', () => { const down = scrollY > last && scrollY > r.after; if (down !== off && scrollY !== last) { off = down; a.playbackRate = off ? 1 : -1; a.play(); } last = scrollY; }, { passive: true });
    }
    if (r.on === 'crossing the screen') {
      const move = () => { const f = box.parentElement.getBoundingClientRect(), p = clamp((innerHeight - f.top) / (innerHeight + f.height));
        box.style.transform = `translateY(${r.from + (r.to - r.from) * p}%) scale(${r.scale})`; };
      follow(move);
    }
  } };
  const split = MOTION.filter(r => r.split === 'lines');  // where a line breaks is only known once its font is there
  if (!split.length) return start();
  if (MOTION.some(r => r.make)) make('curtain');
  const wait = split.flatMap(r => [...document.querySelectorAll(r.what)]); wait.forEach(e => { e.style.visibility = 'hidden'; });
  Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 1500))]).then(() => { wait.forEach(e => { e.style.visibility = ''; }); start(); });
})();
