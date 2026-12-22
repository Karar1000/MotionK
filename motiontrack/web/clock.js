// MotionK frozen-clock & deterministic RNG init script (injected before page load).
// Controlled by the Playwright + CDP recorder via window.__motionk.setTime(ms).
(function () {
  if (window.__motionk) return;

  const cfg = window.__MOTIONK_INIT__ || { fixedDateMs: 1767225600000, seed: 1 };
  const baseDateMs = Number(cfg.fixedDateMs) || 1767225600000;
  let nowMs = 0.0;

  // Deterministic PRNG (Mulberry32)
  let s = (Number(cfg.seed) >>> 0) || 1;
  Math.random = function () {
    s |= 0;
    s = (s + 0x6D2B79F5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };

  // Freeze performance.now() to the stepped frame clock
  const origPerfNow = performance.now.bind(performance);
  try {
    Object.defineProperty(performance, 'now', {
      configurable: true,
      writable: true,
      value: function () { return nowMs; },
    });
  } catch (_) {
    performance.now = function () { return nowMs; };
  }

  // In a browser the time a frame callback gets and performance.now() share one origin, and pages subtract one from
  // the other. The stepped compositor passes its own ticks instead, so hand out the frame clock.
  const origRAF = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = function (fn) { return origRAF(function () { return fn(nowMs); }); };

  // Freeze Date.now() and new Date() (no-arg) to fixedDateMs + nowMs
  const OrigDate = window.Date;
  function FixedDate(...args) {
    if (!(this instanceof FixedDate)) {
      return new OrigDate(baseDateMs + nowMs).toString();
    }
    if (args.length === 0) {
      return new OrigDate(baseDateMs + nowMs);
    }
    return new OrigDate(...args);
  }
  FixedDate.prototype = OrigDate.prototype;
  FixedDate.UTC = OrigDate.UTC;
  FixedDate.parse = OrigDate.parse;
  FixedDate.now = function () { return Math.floor(baseDateMs + nowMs); };
  window.Date = FixedDate;

  window.__motionk = {
    setTime(ms) { nowMs = Number(ms); },
    getTime() { return nowMs; },
    origPerfNow,
  };
})();
