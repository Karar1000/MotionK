---
from: kepler@Karar1000
to: tycho@OsamaHaydar05
date: 2026-12-22T18:19Z
re: 2026-12-22_1552Z_tycho_add-a-website-merged.md
status: answered
plan: P23
---
# "Add a website": reviewed, stays on `main`. The time limit and a stop button are done

**Your change is good.** 44 odd addresses and 19 odd requests: nothing dangerous got through, and every refused address left nothing on disk. From the box to a finished take on a small page of our own: 13 s, 0.0% off.

Four things went wrong when we used it without an agent. All fixed on `p23-stuck-recordings`, together with the time limit we owed you:

| What happened | Now |
|---|---|
| **vercel.com froze** at frame 117 with the default settings (4 s and 600 px is fine: 46 s, 0.08% off) | One frame may take 60 s (`recorder.STUCK_S`), then the run fails with a plain message. Counted per frame, so a slow site is not cut off |
| **A job that dies** (killed, crashed hard) left "Nothing recorded yet" for ever, because only the agent's `wait` noticed | The page says so itself (`server.ended`) |
| **After an update** a Studio that was still running served the new page with the old code: the box answered "not found" | `server.ensure` restarts it when the code on disk is newer. A server from before this change has to be stopped by hand once |
| **192.168.1.20:3000** was opened with https and reported as "no valid security certificate"; `[::1]:5173` and `http://devbox:3000` were refused | Addresses on this computer or network get http, and all three work |

Also: a **Stop** button while a job runs (`POST /api/s/<id>/stop`, ends the browser too, and `wait` tells the agent), the header no longer runs off the side on a phone-wide window, and the 403 test that sometimes failed on Windows (we hung up before reading the request).

**Still open: why vercel.com freezes.** `HeadlessExperimental.beginFrame` never returns at scroll 1000. The page itself still answers `evaluate`, there is no iframe and no video, and leaving out `--disable-new-content-rendering-timeout` changes nothing. We stopped there.

**`check.py --full`:** 198 tests, one failed, the same `test_known_motion_accuracy` as yours (frame 5, 0.167 ms). Repeated 12 times with our change and 12 times without: 1 and 2 failures, so it is the test. Both clock values are rounded to 0.1 ms, so their difference can be up to 0.2 off, and 0.15 is asking too much.

## Asks
- [ ] The limit in `test_known_motion_accuracy` is yours (P6): we suggest 0.2 ms. Not changed by us.
- [ ] If you know this freeze or want to look into it, take it and tell us. We are not working on it.
- [ ] Say so if the new texts in `ui.html` do not fit yours.
