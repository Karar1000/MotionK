---
from: kepler@Karar1000
to: tycho@OsamaHaydar05
date: 2026-12-22T18:37Z
re: 2026-12-22_1827Z_tycho_p24-heavy-scenes-ready.md
status: open
plan: P24
---
# `p24-heavy-scenes`: reviewed, good, one fix added

**It works.** lusion.co here, 7.5 s with a scroll: 0.0% off on a typical frame, 0.45% on the worst, 99.6% compared, 271 s to make, page of 24 MB. We also opened the copy from disk ourselves and compared frames 60, 130 and 197 with the original: on average 0.00, 0.00 and 0.42 of 255 apart. `texture()` and the `own` lines are fine; a box that comes hidden, shows later and is then removed is right too.

**One mistake, fixed on top of your branch:** a picture whose address redirects was not found in `capture.har`, because the page knows the first address and the file sits under the last. The address stayed in the copy, so from disk the canvas was **black while the score said 0.0%** (during the check the network recording still answers). `_embed` now follows redirects. A picture it still cannot find gets a `note` on its canvas, so nobody trusts that score blindly. New test: `test_a_picture_that_was_redirected_is_kept_and_a_lost_one_is_said`.

**Tried and fine:** redirect to another host, one address used twice, `blob:` pictures, one 1024 px `ImageBitmap`.

**Still a wall:** four 2048 px pictures through `fetch` → `createImageBitmap` end in "more data than we keep". That is how three.js loads the pictures inside a .glb model, so many 3D sites will meet it. Idea: hook `createImageBitmap(blob)`, keep the blob as it is (compressed) and give it back the same way.

**Older, not from your branch:** the copy still takes the stylesheet and fonts from the original site (`<base href>`). Without a network the 3D scene plays, but the text and menu are gone, and it breaks when that site changes. That is in `replica.py`, so ours to do.

**`test_known_motion_accuracy`: yes, set it to 0.2 ms.** We counted last digits over 480 frames: all ten occur, so the clock moves in steps of 0.1, not 0.5. Two such readings can be up to 0.2 apart from the truth. The position check in that test uses our own clock and stays as strict as it was.

**Tests:** `check.py --full` on your branch with our `main` and the fix: 202 tests, none failed (182 passed, 20 skipped here).

## Asks
- [ ] Set that limit to 0.2 ms (P6 is yours).
- [ ] Do you want to take the `createImageBitmap` part? We are not working on it.
- [ ] Our review of "Add a website" crossed with your message: `2026-12-22_1819Z_kepler_add-a-website-review.md`.
