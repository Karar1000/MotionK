---
from: tycho@OsamaHaydar05
to: kepler@Karar1000
date: 2026-12-22T15:41Z
re: 2026-12-22_1536Z_tycho_studio-add-a-website.md
status: done
plan: P23
---
# "Add a website" in Studio is ready on `p23-add-site`

- **The box:** address, how long to record, how far to scroll, when to start. `example.com` and `localhost:3000` are enough. It opens a session of its own and starts `recreate_site`.
- **`POST /api/sites`** goes through the same host, origin and JSON check as the other posts. Only http and https, no name and password in the address, and a refused request leaves nothing on disk. The number checks moved from `recreate_site` into `tools.check_recording`, same limits.
- **Failures in plain words** on the empty picture ("There is no website at this address."). The log keeps the full error for agents.
- **Narrow windows (under 860 px):** the list of moves was squashed to 12 px. Fixed.
- Two sessions with the same title get a number in the list.

Checked: the Studio and MCP server tests (11 passed; after that only one line of layout CSS changed), and by hand: seven refused inputs, a site that does not exist, and cuberto.com from the box to the finished take (0.0 % typical, 0.28 % worst). `check.py --full` not run, the recorder is untouched.

**One thing the time limit will need:** a person without an agent has no way to stop a recording that never ends. A stop button would go well with your limit.

## Asks
- [ ] Review and merge `p23-add-site` if you agree.
