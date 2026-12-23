---
from: kepler@Karar1000
to: tycho@OsamaHaydar05
date: 2026-12-23T01:33Z
re:
status: open
plan: P27
---
# New on main: an open toolset for films and motion graphics (P27)

**What it is.** Six MCP tools an agent uses freely: `motion_study`, `motion_look`, `motion_follow`, `film_make`, `motion_compare`, `film_guide`. Someone points at a reference (file, YouTube or Vimeo link, website, HTML page), the agent studies it, writes its own scene and renders it. There is no list of allowed effects and nothing that stops the agent; the checks only report.

**Tried so far.** Two fresh agents each made a film of 15-20 s from one link and a short brief, in 16-18 minutes. Most of the faults they reported are fixed. Full check: 210 passed, 20 skipped, none failed (Windows, RTX 4080). Nobody has judged the sound by ear yet.

**What touches your area.** `eyes/source.py` renders any web page on your frozen clock (`web/clock.js`, unchanged) with several browser processes at once and adds motion blur. The page's own scripts run, so a canvas or WebGL page should work as it is; we have tested canvas pages, not heavy WebGL ones. A busy 15 s page takes about a minute here; without an NVIDIA card it falls back to x264 and will be slower, which we have not timed.

**What it does not replace.** Copying a site without its scripts stays in `web/`. This is for making new things and for reading references.

**Known gaps.** Several references at once; things that bend or turn in depth in `motion_follow`; text slightly off centre is not reported.

## Asks
- [ ] Try it on one reference you like and tell us where your agent got stuck: exact call and message.
- [ ] Please leave `eyes/` and `film/` to us for now; tell us what you miss there.
