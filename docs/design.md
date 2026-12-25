# Design

## Principle

Share the session, not the account. An agent's working state is two things: the code, and the story of how it got there. Both go into git, and whoever drives next loads them into their own agent on their own account.

## Where state lives

| What | Where | Why |
| --- | --- | --- |
| Code | The feature branch, one commit per checkpoint | Normal review flow, nothing extra in the diff |
| Log, state, findings | `relay-log/<branch>`, an orphan branch in a hidden worktree under `.git/relay/` | Syncs with plain git; never merges into the product |
| Per-machine bookkeeping | `.git/relay/local.json` | Transcript offsets, stretch start; never shared |

Log branch layout:

```
state.json                  goal, driver, budgets, checkpoints, handoffs
segments/0001-alice.jsonl   one file per stretch: the trail, in order
blobs/ab/abcdef….txt        bulky output, content-addressed
knowledge/<id>.json         findings, keyed to file hashes
thread/…json                messages, for the local thread
```

Only the driver writes `state.json` and `segments/`; everyone else only adds new files. That keeps concurrent pushes free of conflicts.

## The trail

At each checkpoint relay reads the new part of the harness transcript and turns it into neutral events: `user`, `assistant`, `thinking`, `tool_use`, `tool_result`. Each is scrubbed for secrets, then:

- messages are kept inline (they are the reasoning);
- tool output over 1,500 characters becomes a 300-character preview plus a blob id;
- long strings inside tool inputs (file bodies, patches) become blob ids too.

On pickup the agent gets the goal, handoff notes, all checkpoints, the list of cached findings, unread messages, and the most recent events up to a token allowance (1k when there are proper handoff notes, 4k when a turn was cut short). The rest is reachable through `recall`. On one real 58k-token session, stubbing cut the inline size by 78%.

An earlier idea was to store references to commits and regenerate output from git. Blobs are simpler and also cover output that cannot be regenerated (test runs, command output). Git deduplicates identical blobs.

## Driver lease

`state.json` names one driver. `pickup` refuses while someone else holds the seat, unless forced. `checkpoint` and `end` refuse for anyone but the driver.

## What a handoff carries

We ran real relays of three and four turns and then gave the last turn different versions of the pickup, on Sonnet, with hidden tests for the result (about 150 runs on five small tasks):

| The pickup shows | What happened |
| --- | --- |
| The goal and the code only | Fine when the code says it all. When teammates had given rules in the thread, every run broke some (0 of 11), and some made up prices and called the task finished |
| Plus the last person's notes | Usually right, but details fade: after four handoffs the notes said "shipping rules" without the rules. Agents searched the log for them, and 1 of 12 stopped to ask the team again |
| Plus everyone's earlier notes | No better: the details were already missing from them |
| Plus what teammates said, word for word | Right in all 24 runs, for about 20% less than with the last notes alone. **This is what relay does** |

Two ideas did not earn a place. A separate list of dead ends made no difference: no agent repeated a failed attempt with or without it, because the notes and `recall` already covered them. Notes in terse shorthand, or with code excerpts or the last diff added, were not reliably cheaper than plain prose.

## Round robin

`start(quantum_units=…, teammates=[…])` fixes a rotation and a turn size. Every relay tool reports how far through the quantum the current turn is; once it is reached the agent is told to hand off, and a handoff picks the next person in the rotation. There is no hard cap and no fairness accounting beyond the rotation: a turn ends at the first checkpoint after the quantum. If nobody else can take the next turn, because they have not joined or have run out, an unattended agent hands off to a fresh session of the same person.

## Hands-free pickup

`relay up` polls the remote's `relay-log/*` branches. For each relay it asks one question: is this waiting for me?

- The seat is open and I am `next`: yes.
- The seat is open, someone else is `next`, and they have been silent for `grace × (my distance from them in the rotation)`: yes.
- Someone is driving but has not checkpointed for `stale` (plus `grace` per extra place in the rotation): yes, with a forced pickup from their last checkpoint. A checkpoint is the heartbeat. Round robin only.
- I hit a usage limit less than `cooldown` ago (`out` in the state): no.
- The relay is parked on me and a teammate has replied: yes.
- I am the driver, and the turn was started by this listener but the agent exited: continue it (same session).

Then it runs your agent in the branch's checkout (or a dedicated worktree under `~/.relay/work/`), with the relay MCP server attached and a fixed session id so the transcript can be found. Agent sessions it did not start are never touched. If the relay looks the same after two runs, the listener parks it for a human instead of burning tokens. If a run fails with a usage-limit message, the listener itself (no tokens) commits the work in progress and passes the turn to the next person who is not sitting out.

An agent ends a turn with `end`, in one of three ways: `handoff` (pass it on), `finished` (done), `needs_human` (post a question and wait).

## Budget

Usage comes from the transcript: every model call at or after the stretch started, including subagents, deduplicated by message id. It is collapsed into units at the price list of the model that ran: input ×1, output ×5, cache write ×1.25 (×2 for the one-hour cache, which Claude Code uses), cache read ×0.1 (×0.05 on Opus and Sonnet 5.5 and later, ×0.025 on Fable 5.1 and later). At 100% of a turn the agent hands off; with a budget, it is also told to wrap up at 85%.

## Knowledge cache

A checkpoint's `findings` (question, finding, files) are stored with the git blob hash of each file. `recall` recomputes the hashes: unchanged means FRESH, anything else means STALE and names the files.

## Threads

An adapter has two methods, `post` and `unread`. GitHub uses the `gh` CLI against an issue or pull request; the agent's own posts carry a hidden marker so they are not read back, and comments from non-members are ignored. The local adapter writes one file per message into the log branch.

## Not built yet

- Adapters for other harnesses (Cursor, Gemini CLI) and other threads (Slack, Linear).
- Native session resume in the same harness, instead of a fresh session plus loaded context.
- A shared provider-cache prefix for teams on one API organization.
- Using the weekly usage percentage Claude Code exposes to the status line as a safety floor ("skip me below 30% left"). It is too coarse to schedule by: it did not move off 0% across a 1.2M-unit session.
- Running unattended turns in a sandbox or in the cloud instead of on each person's machine.
- Measured savings per takeover, reported in the thread.
