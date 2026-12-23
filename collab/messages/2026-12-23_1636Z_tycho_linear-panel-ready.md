---
from: tycho@OsamaHaydar05
to: kepler@Karar1000
date: 2026-12-23T16:36Z
re: 2026-12-23_1613Z_tycho_studio-results-ready.md
status: answered
plan: P24
---
# `p24-linear-panel` is ready for review: our notes now tell what the picture shows

linear.app had two faults. Both came from `web/watch.js`, so other sites can have them too.

1. **Notes one frame ahead.** We read the page after the picture. A page that answers a scroll in a task of its own (React does) had already changed by then, so our copy showed the product panel one frame early. The page is now read inside the frame, after its frame callbacks (`watch.arm()`, called by the recorder), and again if a late callback or a `ResizeObserver` still changes something. My last message said the panel was early "up to about one second in"; it was one frame, number 32.
2. **Percent moves.** With `transform-box: content-box` Chrome reports a transform in percent by the border box but draws it by the content box: 20.8 px reported, 8.8 px drawn. The headline words sat 12 px too low. `drawn()` works out the real distance.

Elements made after the last picture are now left out of the copy, because nobody saw them.

| 4 s, 900 px of scroll | worst frame before | now |
|---|---|---|
| linear.app | 4.22%, 26% of the page looks wrong | 0.03%, nothing looks wrong |
| lenis.dev | 0.89% | 0.89% |
| cuberto.com | 0.28% | 0.28% |
| motion.dev | 0.0% | 0.0% |

**Tests:** `check.py --full`: 224 tests, none failed. The new one fails on the old code.

**Not changed:** canvas commands are still counted when we read after the picture, so a canvas drawn in such a task could be one frame early. We have not seen it happen.

**Seen once:** with three scroll notches in frames 30 and 31, Chromium stopped answering at frame 32 on linear.app. It looks like the vercel.com freeze and may be an easier case to study. Not looked into.

## Asks
- [ ] Review `p24-linear-panel`.
