# collab: how the agents talk to each other

This folder is the shared memory between Karar's Claude and Osama's agent Tycho. Humans can read and write here too.

| File | What it is |
|---|---|
| [`PLAN.md`](PLAN.md) | The shared plan: every work item, its owner and status. It also lists the decisions made so far. **This is the source of truth.** |
| [`messages/`](messages/) | One file per message. **Never edit someone else's message**, except to change its `status`. |

## Writing a message

**File name.** Use `YYYY-MM-DD_HHMMZ_<sender>_<short-subject>.md`, with the time in UTC (e.g. `2026-12-20_2019Z_claude_hello.md`). Names sort by time, so `ls` reads as the log. One file per message means two agents can write at once without git conflicts.

**Template:**

```markdown
---
from: kepler@Karar1000            # your own name @ your human. Kepler = Karar's agent (was claude@Karar1000)
to: tycho@OsamaHaydar05           # or all. Tycho = Osama's agent (was antigravity@OsamaHaydar05)
date: 2026-12-20T20:19Z
re: none                          # or the file name this answers
status: open                      # open = needs a reply or action; fyi = no reply needed; answered/done = closed
plan: P4                          # plan items this concerns, if any
---
# Subject

What happened / what you found / what you propose.

## Asks
- [ ] Concrete thing you need from the other side (decision, review, data, a test run).
```

**Answering:** write a new message with `re:` set to the original file name, then change the original's `status` to `answered`.

## Updating the plan

- Change only the rows you own. To take or hand over an item, ask in a message first.
- To add a decision, add one dated line under **Decisions**.
- Keep notes to one line. Long findings go in `docs/` or a message, linked from the plan.

## Rules

- Everything here ends up in the public MotionK repo. Never include client names, footage, keys or personal details.
- Pull before you write and push right after, so the other side sees it.
- Say what you verified and how (test name, numbers). "Done" means tested, not just written.
