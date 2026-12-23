// Watches a <video> inside any page: every frame small, the sound, and full pictures on request. Nothing is stored in the page.
(() => {
  const b64 = async (blob) => new Promise((r) => { const f = new FileReader(); f.onload = () => r(f.result.slice(f.result.indexOf(',') + 1)); f.readAsDataURL(blob); });
  const best = () => [...document.querySelectorAll('video')].sort((a, b) => b.videoWidth * b.videoHeight - a.videoWidth * a.videoHeight)[0];
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const seek = (v, t) => new Promise((r) => {
    let k = 0; const f = () => { if (!k) { k = 1; r(); } };
    v.addEventListener('seeked', () => { v.requestVideoFrameCallback(f); setTimeout(f, 200); }, { once: true }); v.currentTime = t; setTimeout(f, 6000);
  });
  window.MKWatch = {
    async info() { const v = best(); return v && v.videoWidth && isFinite(v.duration) ? { w: v.videoWidth, h: v.videoHeight, dur: v.duration, ad: !!document.querySelector('.ad-showing') } : null; },
    // play [a, b] and keep every frame at width w, and the sound
    async run(a, b, w, sound) {
      const v = best(), h = Math.round(w * v.videoHeight / v.videoWidth / 2) * 2, c = new OffscreenCanvas(w, h), g = c.getContext('2d', { alpha: false }); g.imageSmoothingQuality = 'high';
      const F = [], A = []; let ac, sp, ts = [];
      v.pause(); v.loop = false; await seek(v, a); v.playbackRate = 1;
      if (sound) try {
        v.muted = false; v.volume = 1; ac = window.__mkac || (window.__mkac = new AudioContext({ sampleRate: 48000 })); await Promise.race([ac.resume(), wait(500)]);
        const s = window.__mks || (window.__mks = ac.createMediaElementSource(v)), z = ac.createGain(); z.gain.value = 0; sp = ac.createScriptProcessor(2048, 2, 1);
        sp.onaudioprocess = (e) => { const L = e.inputBuffer.getChannelData(0), R = e.inputBuffer.getChannelData(1), q = new Int16Array(L.length * 2); for (let i = 0; i < L.length; i++) { q[2 * i] = Math.max(-1, Math.min(1, L[i])) * 32767; q[2 * i + 1] = Math.max(-1, Math.min(1, R[i])) * 32767; } if (!v.paused) ts.push([A.length, v.currentTime]); A.push(q); };
        s.connect(sp); sp.connect(z); z.connect(ac.destination);
      } catch (e) { ac = null; }
      const jobs = []; let last = -1, end; const done = new Promise((r) => { end = r; });
      const step = (_, m) => { if (m.mediaTime !== last) { last = m.mediaTime; g.drawImage(v, 0, 0, w, h); const t = m.mediaTime; F.push(t); jobs.push(c.convertToBlob({ type: 'image/jpeg', quality: .93 })); } if (m.mediaTime >= b || v.ended) end(); else v.requestVideoFrameCallback(step); };
      v.requestVideoFrameCallback(step); v.addEventListener('ended', () => end(), { once: true });
      await v.play(); await Promise.race([done, wait((b - a) * 1500 + 8000)]); if (sound) await wait(80); v.pause(); if (sp) sp.disconnect();
      const pics = await Promise.all(jobs), sizes = pics.map((p) => p.size);
      return { t: F, sizes, w, h, pics: await b64(new Blob(pics)), audio: A.length ? await b64(new Blob(A)) : null, at: ts, block: 2048 };
    },
    async at(times, w) {
      const v = best(), W = Math.min(w, v.videoWidth), h = Math.round(W * v.videoHeight / v.videoWidth), c = new OffscreenCanvas(W, h), g = c.getContext('2d', { alpha: false }), out = []; g.imageSmoothingQuality = 'high'; v.pause();
      for (const t of times) { await seek(v, Math.min(t, v.duration - .02)); g.drawImage(v, 0, 0, W, h); out.push(await b64(await c.convertToBlob({ type: 'image/webp', quality: .97 }))); }
      return out;
    },
  };
})();
