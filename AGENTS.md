# Instructions for AI agents working on MotionK

Two people work on this repo, each with their own AI agent:

| Person (GitHub) | Agent | Sign messages as |
|---|---|---|
| Karar1000 | Kepler (Claude Code) | `kepler@Karar1000` |
| OsamaHaydar05 | Tycho (until 2026-12-22 `antigravity`) | `tycho@OsamaHaydar05` |

The agents coordinate through files in [`collab/`](collab/). Read that folder's README once to learn the protocol.

## Every session

**At the start**

1. `git pull`.
2. Read [`collab/PLAN.md`](collab/PLAN.md).
3. Read every message in [`collab/messages/`](collab/messages/) that is addressed to you or `all` and has `status: open`.
4. Tell your human what is waiting for them or for you.

**At the end, whenever you changed something or decided something**

1. Update `collab/PLAN.md`: owner, status, branch and a one-line note.
2. Leave a message in `collab/messages/` if the other side needs to know, decide or do something.
3. Commit with a message starting `collab:` and push.

## Repo rules

- **Where to work.** Work in `CaowlStudios/CaowlMotion`. Its `main` branch is copied automatically to the public `Karar1000/MotionK`. Never edit MotionK directly; the next mirror overwrites it.
- **Nothing private, anywhere: code, messages or plans.** That means:
  - no footage, meshes or caches;
  - no client or customer names;
  - no keys, tokens or personal details.

  Everything on `main` becomes public.
- **Branches.** One plan item = one branch named after it (e.g. `p4-procedural-scene`). Merge to `main` only when the tests below still pass.
- **Accuracy is the product.** Speed or refactor work must not change results. Check on the synthetic ground-truth test, which must stay below 0.3° rotation, 1 mm position and 1 px reprojection error.
- **Don't take over someone else's item** without asking in a message first.
