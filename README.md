# relay

**One agent, many budgets.** Pass a single coding-agent task between teammates. Each person's agent drives for a turn on that person's own account, then hands off, and the next agent continues with the full history: every attempt, every dead end, every decision.

It can run hands-free: set a turn size, and the task goes round the team by itself, each machine picking up when its turn comes.

No shared logins, no summary-only handoffs, no new app to watch. State lives in git; progress shows up in the issue or pull request you already use.

> Early release (v0.1). It works end to end with Claude Code. See [Limits](#limits) before using it on anything important.

## How it works

```mermaid
flowchart LR
  A[A's agent works<br/>posts each step] --> L[Nears A's budget<br/>checkpoints code + log]
  L -- relay_handoff --> S[(Feature branch + log branch<br/>thread: B is up)]
  S -- B's listener sees it --> B[B's agent picks up<br/>on B's account]
  B --> C[Continues the task]
  C -- turn used up --> S
```

- **The agent runs the relay.** It is an [MCP](https://modelcontextprotocol.io) server; the agent checkpoints, watches its budget and hands off by itself.
- **The log lives in git**, on a separate `relay-log/<branch>` branch, so your feature branch and pull request stay clean.
- **Nothing is summarized away.** Messages and tool calls are kept as they happened. Bulky tool output is stored out of line and loaded only when asked for, which is where most of the tokens go.
- **Findings are cached.** What one agent works out about the code is saved against the files it read, and flagged stale when they change.
- **Each person pays for their own turn.** Usage is read from the real session, per person.

## Install

Each person, once, inside the project they will work in:

```sh
claude mcp add relay -- uvx --from git+https://github.com/odahleh/relay relay mcp
```

That registers the server for you in this project only. It needs [uv](https://docs.astral.sh/uv/), git, and (for GitHub threads) the [`gh`](https://cli.github.com) CLI, logged in.

For the `relay` command line, which hands-free mode needs:

```sh
uv tool install git+https://github.com/odahleh/relay
```

## Use: hands-free round robin

**Everyone** leaves a listener running in their clone of the project:

```sh
relay listen
```

**One person** starts, on a feature branch:

```sh
git switch -c feature/faster-search
```

> Start a relay: make search results load in under 200 ms. Round robin with @bob and @cara. Post updates on PR 42.

The agent picks a turn size that suits the task (or give one: "turns of 1.5M units"). From there:

1. The driving agent works and checkpoints. When its turn reaches the quantum, it hands off to the next person in the rotation.
2. That person's listener notices, and starts an agent on **their** account, in a separate worktree under `~/.relay/work/`, so their own checkout is not touched.
3. That agent picks up with the full context, works its turn, and hands off again. Round and round until an agent calls the task finished.

Nobody has to say go. Things that stop it:

- **It needs a human.** The agent posts its question in the thread and parks. Any reply from a teammate wakes it.
- **It gets stuck.** If an unattended agent exits twice without progress, the relay parks itself and says so in the thread.
- **Someone is away.** If the next person's listener does not pick up within 10 minutes (`--grace`), the person after them steps in.
- **Your checkout has uncommitted changes** on the relay's branch. The listener leaves it alone until it is clean.

A turn is not cut off mid-step: it ends at the first checkpoint after the quantum is reached.

### What an unattended agent may do

It runs with Claude Code's `acceptEdits` mode plus the relay tools, and whatever your own settings already allow. So by default it can **edit files but not run shell commands**, which means it cannot run your tests. To let it, allow those commands in the project's committed `.claude/settings.json`, for example:

```json
{ "permissions": { "allow": ["Bash(npm test:*)", "Bash(npm run lint)"] } }
```

Or pass flags through: `relay listen --permission-mode … --claude-args "…"`. Think before loosening this: the agent is steered by your teammates' messages and nobody is watching it. Each run is logged under `.git/relay/listen/`.

## Use: manual handoffs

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
| `relay_handoff` | Checkpoint, release the driver seat, pass to the next person |
| `relay_finish` | The goal is met: close the relay |
| `relay_park` | A human decision is needed: post the question and wait |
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
- **Hands-free mode needs each person's machine on** with `relay listen` running, and has run only one small real task so far. Start with something low-stakes.
- **Turn sizes are a judgment call.** Each pickup costs a cold read (tens of thousands of units), so turns well under 500k units waste a noticeable share on switching.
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
