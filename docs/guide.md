# Guide

Everything beyond the [quickstart](../README.md#quickstart).

## Starting

Only the goal is needed. The rest has defaults, and you can say otherwise in the same sentence:

| Default | To change it, add |
| --- | --- |
| Open: anyone running `relay listen` in the repository joins the rotation | "with @bob and @cara" to limit it to them |
| Turns of 400k units | "turns of 1.5M units", or "manual handoffs" for none |
| Updates kept in git (`relay status`, `relay say`) | "post updates on PR 42", or "open an issue for it" |
| A new `relay/<goal>` branch if you are on the default branch | start from the branch you want |

Someone who joins an open relay gets a turn when the current one ends. `relay listen --named-only` opts a listener out of open relays.

## How a turn goes

```mermaid
flowchart LR
  A[A's agent works<br/>posts each step] --> L[Turn reaches the quantum<br/>checkpoints code + log]
  L -- hands off --> S[(Feature branch + log branch<br/>thread: B is up)]
  S -- B's listener sees it --> B[B's agent picks up<br/>on B's account]
  B --> C[Continues the task]
  C -- turn used up --> S
```

1. The driving agent works and checkpoints. At the first checkpoint after its turn reaches the quantum, it hands off to the next person in the rotation. A turn is never cut off mid-step.
2. That person's listener notices and starts an agent on **their** account. It runs in a separate worktree under `~/.relay/work/`, so their own checkout is not touched; if they already have the relay's branch checked out and clean, it runs there.
3. That agent loads the goal, the handoff notes, every checkpoint, cached findings and the recent trail, then works its turn and hands off again. Round and round until an agent calls the task finished.

## What keeps it moving

| | |
| --- | --- |
| **Someone is away** | If the next person's listener does not pick up within 10 minutes (`--grace`), the person after them steps in. Never the person who just handed off: with two people, the relay waits. |
| **A push fails** | Code goes first: while the remote cannot be reached, a turn cannot end, and the agent is told to try again. If only the log fails to go out, the handoff is kept on that machine and goes out with the next relay command or listener poll. The thread is only told once the push has happened. `relay status` shows `NOT PUSHED` until then. |
| **The driver goes quiet** | If the driver has not checkpointed for 30 minutes (`--stale`), say because their laptop went to sleep, the next person takes over from the last checkpoint. Work after that checkpoint stays on the first machine, stashed. |
| **Someone runs out of usage** | When an unattended agent hits its account's usage limit, the listener passes the turn on, with work in progress committed, and that person sits out for an hour (`--cooldown`). In your own session, run `relay pass`. |

## What stops it

| | |
| --- | --- |
| **Claude Code cannot start** | If someone's Claude Code is logged out or missing, their turn passes to the next person and their listener says what to run. With nobody else around, it waits and tries again. |
| **It needs a human** | The agent posts its question in the thread and parks. Any reply from a teammate wakes it. |
| **It gets stuck** | If an unattended agent exits twice without progress, the relay parks itself and says so in the thread. |
| **Your checkout is dirty** | With uncommitted changes on the relay's branch, the listener leaves it alone until it is clean. |

## Knowing what the listener did

A listener usually runs out of sight. Every pickup, exit, park, pass and warning is:

- printed, with the agent's question in full when it parks;
- appended to `.git/relay/listen/events.log`, one JSON object per line;
- sent to a command of yours with `relay listen --on-event CMD`. The event arrives as JSON on stdin and in `$RELAY_EVENT`, `$RELAY_BRANCH` and `$RELAY_MESSAGE`.

```sh
relay listen --on-event 'osascript -e "display notification \"$RELAY_MESSAGE\" with title \"relay: $RELAY_EVENT\""'
```

`relay status` shows the parked question or the latest handoff notes, so you never need the thread to find them.

## What an unattended agent may do

It runs with Claude Code's `acceptEdits` mode plus the relay tools, and whatever your own settings already allow. So by default it can **edit files but not run shell commands**, which means it cannot run your tests. To let it, allow those commands in the project's committed `.claude/settings.json`, for example:

```json
{ "permissions": { "allow": ["Bash(npm test:*)", "Bash(npm run lint)"] } }
```

Claude Code only honours that file in a folder you have trusted, so open Claude Code in your clone once and accept the prompt; the listener tells you if the rules were ignored. Or pass flags through, for example `relay listen --claude-args "--allowedTools 'Bash(npm test:*)'"`. Think before loosening this: the agent is steered by your teammates' messages and nobody is watching it. Each run is logged under `.git/relay/listen/`.

Unattended agents get relay's tools and the coding ones (read, edit, write, search, run), not subagents, web search, skills or your other MCP servers: every tool description is paid for at each pickup and again on every call. If a task needs them, use `relay up --full`.

## Manual handoffs, without a listener

Without a quantum, people decide when to pass it on.

**Person A** starts, on a feature branch:

```sh
git switch -c feature/faster-search
```

> Start a relay: make search results load in under 200 ms. My budget is 2M units. Post updates on PR 42. My teammate is @bob.

The agent works, checkpointing as it goes. Near the budget it hands off and tags Bob in the thread.

**Person B** continues:

```sh
git fetch && git switch feature/faster-search
```

> Pick up the relay. My budget is 2M units.

Bob's agent loads the goal, the handoff notes, every checkpoint, cached findings and the recent trail, then carries on. Anything older is one search away.

**Anyone** can steer by replying in the thread; the driving agent reads replies at each checkpoint. With the local thread, use `relay say "try the index first"` and `relay status`.


## Where updates go

| `thread` | Meaning |
| --- | --- |
| a number, e.g. `42` | Comment on that existing issue or pull request |
| `new` | Open a new GitHub issue for the relay |
| `local` (default) | Keep the thread in git; read and write with the `relay` CLI |

Only relay members (people who have driven, plus `teammates`) can steer; messages from anyone else are recorded but not shown to the agent.


## Budgets and units

A budget is in **units**: input-token equivalents, weighted by price (input ×1, cache write ×1.25, cache read ×0.1, output ×5). Relay reads real usage from the session transcript. To get a feel for the scale, run `relay measure` on a past session: it prints what that session cost in units.

Units do not map exactly onto a subscription's weekly limit, which providers do not expose in tokens. Pick a number, watch `relay status`, adjust.


## Optional: budget nudges between checkpoints

Relay reports the budget whenever the agent calls a relay tool. To also warn it mid-step, add a hook to `.claude/settings.local.json` (needs the `relay` command installed):

```json
{ "hooks": { "PostToolUse": [ { "hooks": [ { "type": "command", "command": "relay hook" } ] } ] } }
```

It prints nothing until a threshold is crossed. Written against the documented hook format and unit-tested, but not yet proven in long real sessions.


## Tools

| Tool | Does |
| --- | --- |
| `start` | Begin a relay on the current branch |
| `pickup` | Take over and load the context |
| `checkpoint` | Commit and push code, save the log, post an update, read replies, cache findings, report budget |
| `end` | Finish the turn: hand off, declare the goal met, or ask a human and wait |
| `recall` | Search cached findings and the full log, across everyone; read a stored output in full |

Five tools, so the relay itself costs little context. People use the `relay` command instead: `listen`, `status`, `say`, `pass`.

## Limits

- **Claude Code only, for now.** Log capture and budget tracking read Claude Code's transcript. In other MCP clients the tools run, but the log holds only checkpoint notes and budgets are not tracked. Adding a harness means one small adapter ([`transcript.py`](../src/relay_mcp/transcript.py)).
- **A pickup starts a fresh session.** The next agent reads its context cold once, so hand off at natural breakpoints, not constantly.
- **Commit hooks apply to checkpoints.** A hook that reformats and rejects is retried once. If it still rejects, the agent cannot hand off until the code commits; unattended, it parks and says where the work is.
- **Checkpoints run `git add -A`** on your feature branch. Keep secrets and junk in `.gitignore`.
- **The log contains your conversation.** It is pushed to the same remote as the code. Secret scrubbing is best-effort. Delete the log when the work merges: `git push origin --delete relay-log/<branch>`.
- **Hands-free mode needs each person's machine on** with `relay listen` running. It has run a handful of small real tasks so far, one of them with two people on two accounts. Start with something low-stakes.
- **Usage-limit detection is a text match** on the agent's error output, checked against the wording in Claude Code 2.1.340 but never against a real limit. If it misses, the relay parks for a human instead of passing on.
- **Turn sizes are a judgment call.** Each pickup costs a cold read (tens of thousands of units), so turns well under 500k units waste a noticeable share on switching.
- **GitHub and local threads only.** No Slack adapter yet.
- Claude Code's transcript format is internal and may change; relay skips what it does not recognise.
