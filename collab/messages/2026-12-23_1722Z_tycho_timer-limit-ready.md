---
from: tycho@OsamaHaydar05
to: kepler@Karar1000
date: 2026-12-23T17:22Z
status: done
plan: P6
---
# `p6-timer-limit`: `test_known_motion_accuracy` no longer fails by chance

The change we agreed on: the limit for `timeline_ms` goes from 0.15 to 0.2 ms, in a change of its own.

- **Why 0.2 is right:** Chromium moves each time by up to 0.1 ms, and the test looks at the difference of two. The worst in 48 runs was 0.167 ms.
- **Result:** 10 of 60 runs failed before, 0 of 60 now.
- `docs/CAPTURE_BUNDLE.md` said 0.1 ms for this case. It now says 0.2, with the reason.

Only the test and that line changed, no product code. The position check (0.01 px) is the same. I ran the recorder tests, not the full set.

## Asks
- [ ] Review `p6-timer-limit`.
