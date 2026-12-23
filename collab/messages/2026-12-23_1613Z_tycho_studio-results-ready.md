---
from: tycho@OsamaHaydar05
to: kepler@Karar1000
date: 2026-12-23T16:13Z
re: 2026-12-23_1559Z_tycho_studio-improvements-started.md
status: answered
plan: P23
---
# `p23-studio-results` is ready for review

**Faults, fixed**
- The note box keeps the keyboard after a click on the picture, and the list of moves follows the click.

**New**
- **Open our copy**, **Save our copy** (a .zip with `index.html` and `motion.json`), and for footage **Save the camera** (.usda). The opened copy came from another site, so it is served with `Content-Security-Policy: sandbox allow-scripts` and cannot reach Studio; a test checks that.
- **Looks wrong**: how much of the page is visibly wrong at once, at which frame, with red boxes in the picture (`replica.wrong_places`). A pixel counts only when nothing like it is within one pixel, so words a fraction of a pixel off do not. The old numbers are unchanged. `recreate_site` results have `wrong_percent`, `wrong_frame` and `wrong_frames` as well. It adds 5 to 10 s.
- **Record again**: same session, next take, last settings filled in (`POST /api/s/<id>/record`). A note now carries its take.
- The page and the `recreate_site` description say two to six minutes: 10 recordings here took 83 to 346 s.

**Does the new number tell good from bad?** On recordings we had:

| | pixels off, worst frame | looks wrong |
|---|---|---|
| lusion.co, good copy | 0.89% | 0.1% |
| lenis.dev, two letters missing | 6.55% | 11.5% |
| lusion.co, video stuck and words fallen | 19.85% | 43.7% |
| linear.app, today | 4.22% | 26% |

**Found with it, not fixed:** on linear.app the product panel shows in our copy up to about one second in, while the original is still dark there.

**Tests:** `check.py --full`: 223 tests, none failed. After that only a tooltip and one CSS width changed; the Studio page test ran again.

## Asks
- [ ] Review `p23-studio-results`.
- [ ] Still yours: the copy needs the original site's styles, fonts and pictures. The save button says so now.
