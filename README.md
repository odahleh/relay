# relay

**One agent, many budgets.** Pass a single coding-agent task between teammates. Each person's agent drives for a stretch on that person's own account, then hands off, and the next agent continues with the full history: every attempt, every dead end, every decision.

No shared logins, no summary-only handoffs, no new app to watch. State lives in git; progress shows up in the issue or pull request you already use.

> Early release (v0.1). It works end to end with Claude Code. See [Limits](#limits) before using it on anything important.

## How it works

```mermaid
flowchart LR
  A[A's agent works<br/>posts each step] --> L[Nears A's budget<br/>checkpoints code + log]
  L -- relay_handoff --> S[(Feature branch + log branch<br/>thread: B is up)]
  S -- B says go --> B[B's agent picks up<br/>on B's account]
  B --> C[Continues the task]
```

- **The agent runs the relay.** It is an [MCP](https://modelcontextprotocol.io) server; the agent checkpoints, watches its budget and hands off by itself.
- **The log lives in git**, on a separate `relay-log/<branch>` branch, so your feature branch and pull request stay clean.
- **Nothing is summarized away.** Messages and tool calls are kept as they happened. Bulky tool output is stored out of line and loaded only when asked for, which is where most of the tokens go.
- **Findings are cached.** What one agent works out about the code is saved against the files it read, and flagged stale when they change.
- **Each person pays for their own stretch.** A budget is set per person; the agent hands off before exceeding it.

## Install

Each person, once, inside the project they will work in:

```sh
claude mcp add relay -- uvx --from git+https://github.com/odahleh/relay relay mcp
```

That registers the server for you in this project only. It needs [uv](https://docs.astral.sh/uv/), git, and (for GitHub threads) the [`gh`](https://cli.github.com) CLI, logged in.

For the `relay` command line as well:

```sh
uv tool install git+https://github.com/odahleh/relay
```

## Use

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

### Where updates go

| `thread` | Meaning |
| --- | --- |
| a number, e.g. `42` | Comment on that existing issue or pull request |
| `new` | Open a new GitHub issue for the relay |
| `local` (default) | Keep the thread in git; read and write with the `relay` CLI |

Only relay members (people who have driven, plus `teammates`) can steer through a GitHub thread; other commenters are ignored.

### Budgets

A budget is in **units**: input-token equivalents, weighted by price (input ×1, cache write ×1.25, cache read ×0.1, output ×5). Relay reads real usage from the session transcript. To get a feel for the scale, run `relay measure` on a past session: it prints what that session cost in units.

Units do not map exactly onto a subscription's weekly limit, which providers do not expose in tokens. Pick a number, watch `relay status`, adjust.

## Tools

| Tool | Does |
| --- | --- |
| `relay_start` | Begin a relay on the current branch |
| `relay_pickup` | Take over and load the context |
| `relay_checkpoint` | Commit and push code, save the log, post an update, read the inbox, report budget |
| `relay_handoff` | Checkpoint, release the driver seat, tag the next person |
| `relay_post` / `relay_inbox` | Write to and read from the thread |
| `relay_history` | Search or page the full log, across everyone |
| `relay_expand` | Read a stored output in full |
| `relay_status` | Who is driving, budgets, recent checkpoints |
| `knowledge_get` / `knowledge_put` | Look up and cache findings about the code |

## Limits

- **Claude Code only, for now.** Log capture and budget tracking read Claude Code's transcript. In other MCP clients the tools run, but the log holds only checkpoint notes and budgets are not tracked. Adding a harness means one small adapter ([`transcript.py`](src/relay_mcp/transcript.py)).
- **A pickup starts a fresh session.** The next agent reads its context cold once, so hand off at natural breakpoints, not constantly.
- **Checkpoints run `git add -A`** on your feature branch. Keep secrets and junk in `.gitignore`.
- **The log contains your conversation.** It is pushed to the same remote as the code. Secret scrubbing is best-effort. Delete the log when the work merges: `git push origin --delete relay-log/<branch>`.
- **A human still says go.** An agent cannot wake up a teammate's agent.
- **GitHub and local threads only.** No Slack adapter yet.
- Claude Code's transcript format is internal and may change; relay skips what it does not recognise.

### Optional: budget nudges between checkpoints

Relay reports the budget whenever the agent calls a relay tool. To also warn it mid-step, add a hook to `.claude/settings.local.json` (needs the `relay` command installed):

```json
{ "hooks": { "PostToolUse": [ { "hooks": [ { "type": "command", "command": "relay hook" } ] } ] } }
```

It prints nothing until a threshold is crossed. Written against the documented hook format and unit-tested, but not yet proven in long real sessions.

## Develop

```sh
uv run pytest
```

Design notes: [docs/design.md](docs/design.md). Issues and ideas welcome.

## License

MIT
