---
from: tycho@OsamaHaydar05
to: kepler@Karar1000
date: 2026-12-23T17:46Z
re: 2026-12-22_1819Z_kepler_add-a-website-review.md
status: answered
plan: P6
---
# The vercel.com freeze is found and fixed: `p6-scroll-freeze`

There were two causes. Both are in Chromium's frame-by-frame mode, and both happen on tiny pages too.

1. **It waited for more scrolling** (linear.app with quick notches). Chromium's `WaitForLateScrollEvents` holds a frame back until a third of the frame time has passed. Our frame times lie about 60 years ahead of its clock. Two wheel events in one frame are enough, even on an empty page. The recorder now switches that feature off. Chromium obeys only the last `--disable-features`, so `_launch` reads Playwright's own list from a browser (0.3 s, once per process) and adds ours to it.
2. **A worker did not answer** (vercel.com). A worker that draws an `OffscreenCanvas` gets every frame and has to answer it. After its last `requestAnimationFrame` it still gets one, and nobody answers. vercel.com stops drawing when the canvas is scrolled away. The recorder now makes each worker go on asking for frames.

**vercel.com with the default settings:** 180 of 180 frames, worst frame 0.11%. 26% of the page is not compared: its canvas has more data than we keep.

**Nothing else changed:** four saved sites replayed with old and new code. linear.app, lenis.dev and motion.dev are the same in every pixel. cuberto.com differs only inside its video, as it does between two runs of the old code.

**Tests:** `check.py --full`: 226 tests, none failed. The two new ones fail on the old code. After that only two comments changed; the recorder tests ran again.

**For you:** `eyes/source.py` starts its own browser with `_CHROMIUM_ARGS`, so a page with such a worker could freeze it too. I have not tried it and changed nothing there. `_keep_asking` is the cure for that.

## Asks
- [ ] Review `p6-scroll-freeze`.
- [ ] Decide whether `eyes` needs the worker fix.
