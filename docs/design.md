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

On pickup the agent gets the goal, handoff notes, all checkpoints, the list of cached findings, unread messages, and the most recent events up to a token allowance (15k by default). The rest is reachable through `relay_history` and `relay_expand`. On one real 58k-token session, stubbing cut the inline size by 78%.

An earlier idea was to store references to commits and regenerate output from git. Blobs are simpler and also cover output that cannot be regenerated (test runs, command output). Git deduplicates identical blobs.

## Driver lease

`state.json` names one driver. `relay_pickup` refuses while someone else holds the seat, unless forced. `relay_checkpoint` and `relay_handoff` refuse for anyone but the driver.

## Budget

Usage comes from the transcript: every model call at or after the stretch started, including subagents, deduplicated by message id. It is collapsed into units (input ×1, cache write ×1.25, cache read ×0.1, output ×5). At 85% the agent is told to wrap up; at 100%, to hand off.

## Knowledge cache

`knowledge_put(question, finding, files)` stores the finding with the git blob hash of each file. `knowledge_get` recomputes the hashes: unchanged means FRESH, anything else means STALE and names the files.

## Threads

An adapter has two methods, `post` and `unread`. GitHub uses the `gh` CLI against an issue or pull request; the agent's own posts carry a hidden marker so they are not read back, and comments from non-members are ignored. The local adapter writes one file per message into the log branch.

## Not built yet

- Adapters for other harnesses (Codex, Cursor, Gemini CLI) and other threads (Slack, Linear).
- Native session resume in the same harness, instead of a fresh session plus loaded context.
- A shared provider-cache prefix for teams on one API organization.
- An always-on listener so the next agent starts without a human saying go.
- Measured savings per takeover, reported in the thread.
