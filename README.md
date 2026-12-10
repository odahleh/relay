<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/odahleh/relay/main/assets/hero-dark.svg">
  <img src="https://raw.githubusercontent.com/odahleh/relay/main/assets/hero-light.svg" width="880" alt="relay: one thread of work, scheduled across three teammates' accounts like a thread across CPU cores, with a context switch at each handoff.">
</picture>

<p>
  <b>A scheduler for one coding-agent task across a team's accounts.</b><br>
  Each account runs the task for a time slice, then it context-switches to the next one, with the full history.
</p>

<p>
  <a href="https://github.com/odahleh/relay/actions/workflows/test.yml"><img src="https://github.com/odahleh/relay/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/release-v0.1_early-d29922?style=flat-square" alt="v0.1, early release">
  <img src="https://img.shields.io/badge/python-3.10+-3fb950?style=flat-square" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/MCP-server-3fb950?style=flat-square" alt="MCP server">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-6e7781?style=flat-square" alt="MIT license"></a>
</p>

<p>
  <a href="#quickstart">Quickstart</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#what-keeps-it-moving">What keeps it moving</a> ·
  <a href="#tools">Tools</a> ·
  <a href="#limits">Limits</a> ·
  <a href="docs/design.md">Design notes</a> ·
  <a href="SECURITY.md">Security</a>
</p>

</div>

<br>

You and a teammate both watch your weekly usage. One agent should do the job, but one account shouldn't pay for all of it. With relay, the task goes round the team by itself: set a turn size, and each machine picks up when its turn comes.

<div align="center">
<br>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/odahleh/relay/main/assets/thread-dark.svg">
  <img src="https://raw.githubusercontent.com/odahleh/relay/main/assets/thread-light.svg" width="880" alt="Trace of one task: start, checkpoints, a teammate's message, yields from alice to bob to cara, and a clean exit.">
</picture>
<br>
<sub>Illustration. Each line is a comment relay posts in the issue or pull request you already use; reply there to steer.</sub>
<br><br>
</div>

## The model

Relay treats a task like a thread and your team's accounts like cores.

| Scheduling | In relay |
| --- | --- |
| **Thread** | One task, worked by one agent at a time |
| **Core** | A teammate's account; each pays for the time it runs |
| **Time slice** | The quantum: how many units a turn gets |
| **Context switch** | A handoff. The next agent loads the goal, every checkpoint and the recent trail |
| **Yield at a safe point** | A turn ends at a checkpoint, never mid-step |
| **Mutex** | One driver at a time; the seat is reserved for whoever is next |
| **Lock timeout** | A driver silent for 30 minutes loses the seat to the next person |
| **Blocked on I/O** | Needs a human: the agent posts its question and parks, and a reply wakes it |
| **Out of CPU time** | An account that hits its usage limit passes the turn on |
| **Watchdog** | Two runs without progress and the relay parks itself |
| **Shared memory** | The full session log on a git branch. Nothing is summarized away |
| **Paging** | Bulky tool output is stored out of line and loaded only when asked for |
| **Cache** | Findings about the code, keyed to the files they came from and flagged stale when those change |

The agent runs all of this itself, through an [MCP](https://modelcontextprotocol.io) server with five tools. No shared logins, no new app to watch.

> [!NOTE]
> Early release (v0.1). It works end to end with Claude Code, and hands-free mode has only run two small real tasks, both on one account. Read [Limits](#limits) before using it on anything important.

## What it writes, and where

Relay has no server; everything goes into your own repository and its remote.

- **Your code:** each checkpoint commits the whole working copy to the feature branch and pushes it. Keep secrets and junk in `.gitignore`.
- **The agent's conversation:** pushed to a separate `relay-log/<branch>` branch. Anyone who can read the repository can read it. Secrets are redacted on a best-effort basis.
- **Progress:** posted as you to the issue or pull request you pick, or kept in git.

More in [SECURITY.md](SECURITY.md).

## Quickstart

Needs [uv](https://docs.astral.sh/uv/), git, and (for GitHub threads) the [`gh`](https://cli.github.com) CLI, logged in.

**1. Everyone installs**, once, inside the project:

```sh
claude mcp add relay -- uvx --from git+https://github.com/odahleh/relay relay mcp
uv tool install git+https://github.com/odahleh/relay
```

The first line registers the server for you in this project only. The second adds the `relay` command.

**2. Everyone leaves a listener running** in their clone:

```sh
relay listen
```

**3. One person starts**, on a feature branch, by telling their agent:

```sh
git switch -c feature/faster-search
```

> Start a relay: make search results load in under 200 ms. Round robin with @bob and @cara. Post updates on PR 42.

The agent picks a turn size that suits the task, or give one: "turns of 1.5M units". Nobody has to say go after that.

## How it works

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

### What keeps it moving

| | |
| --- | --- |
| **Someone is away** | If the next person's listener does not pick up within 10 minutes (`--grace`), the person after them steps in. |
| **The driver goes quiet** | If the driver has not checkpointed for 30 minutes (`--stale`), say because their laptop went to sleep, the next person takes over from the last checkpoint. Work after that checkpoint stays on the first machine, stashed. |
| **Someone runs out of usage** | When an unattended agent hits its account's usage limit, the listener passes the turn on, with work in progress committed, and that person sits out for an hour (`--cooldown`). In your own session, run `relay pass`. |

### What stops it

| | |
| --- | --- |
| **It needs a human** | The agent posts its question in the thread and parks. Any reply from a teammate wakes it. |
| **It gets stuck** | If an unattended agent exits twice without progress, the relay parks itself and says so in the thread. |
| **Your checkout is dirty** | With uncommitted changes on the relay's branch, the listener leaves it alone until it is clean. |

### What an unattended agent may do

It runs with Claude Code's `acceptEdits` mode plus the relay tools, and whatever your own settings already allow. So by default it can **edit files but not run shell commands**, which means it cannot run your tests. To let it, allow those commands in the project's committed `.claude/settings.json`, for example:

```json
{ "permissions": { "allow": ["Bash(npm test:*)", "Bash(npm run lint)"] } }
```

Claude Code only honours that file in a folder you have trusted, so open Claude Code in your clone once and accept the prompt; the listener tells you if the rules were ignored. Or pass flags through, for example `relay listen --claude-args "--allowedTools 'Bash(npm test:*)'"`. Think before loosening this: the agent is steered by your teammates' messages and nobody is watching it. Each run is logged under `.git/relay/listen/`.

## More

<details>
<summary><b>Manual handoffs, without a listener</b></summary>
<br>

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

</details>

<details>
<summary><b>Where updates go</b></summary>
<br>

| `thread` | Meaning |
| --- | --- |
| a number, e.g. `42` | Comment on that existing issue or pull request |
| `new` | Open a new GitHub issue for the relay |
| `local` (default) | Keep the thread in git; read and write with the `relay` CLI |

Only relay members (people who have driven, plus `teammates`) can steer; messages from anyone else are recorded but not shown to the agent.

</details>

<details>
<summary><b>Budgets and units</b></summary>
<br>

A budget is in **units**: input-token equivalents, weighted by price (input ×1, cache write ×1.25, cache read ×0.1, output ×5). Relay reads real usage from the session transcript. To get a feel for the scale, run `relay measure` on a past session: it prints what that session cost in units.

Units do not map exactly onto a subscription's weekly limit, which providers do not expose in tokens. Pick a number, watch `relay status`, adjust.

</details>

<details>
<summary><b>Optional: budget nudges between checkpoints</b></summary>
<br>

Relay reports the budget whenever the agent calls a relay tool. To also warn it mid-step, add a hook to `.claude/settings.local.json` (needs the `relay` command installed):

```json
{ "hooks": { "PostToolUse": [ { "hooks": [ { "type": "command", "command": "relay hook" } ] } ] } }
```

It prints nothing until a threshold is crossed. Written against the documented hook format and unit-tested, but not yet proven in long real sessions.

</details>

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

- **Claude Code only, for now.** Log capture and budget tracking read Claude Code's transcript. In other MCP clients the tools run, but the log holds only checkpoint notes and budgets are not tracked. Adding a harness means one small adapter ([`transcript.py`](src/relay_mcp/transcript.py)).
- **A pickup starts a fresh session.** The next agent reads its context cold once, so hand off at natural breakpoints, not constantly.
- **Checkpoints run `git add -A`** on your feature branch. Keep secrets and junk in `.gitignore`.
- **The log contains your conversation.** It is pushed to the same remote as the code. Secret scrubbing is best-effort. Delete the log when the work merges: `git push origin --delete relay-log/<branch>`.
- **Hands-free mode needs each person's machine on** with `relay listen` running, and has only run two small real tasks so far, both on one account. Start with something low-stakes.
- **Usage-limit detection is a text match** on the agent's error output, tested only with a stand-in agent, never against a real limit. If it misses, the relay parks for a human instead of passing on.
- **Turn sizes are a judgment call.** Each pickup costs a cold read (tens of thousands of units), so turns well under 500k units waste a noticeable share on switching.
- **GitHub and local threads only.** No Slack adapter yet.
- Claude Code's transcript format is internal and may change; relay skips what it does not recognise.

## Develop

```sh
uv run pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and the design notes in [docs/design.md](docs/design.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
