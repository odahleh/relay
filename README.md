<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/odahleh/relay/main/assets/hero-dark.svg">
  <img src="https://raw.githubusercontent.com/odahleh/relay/main/assets/hero-light.svg" width="880" alt="relay: your team is the cpu. One task runs as a single thread across three teammates' accounts, switching at each handoff.">
</picture>

<p>
  <b>One coding task that runs across your whole team's accounts.</b><br>
  Your agent does a turn on your tokens, context switches, and a teammate's picks up where it left off on theirs. Round robin until exit 0.
</p>

<p>
  <a href="https://github.com/odahleh/relay/actions/workflows/test.yml"><img src="https://github.com/odahleh/relay/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/release-v0.3-ffb224?style=flat-square" alt="v0.3">
  <img src="https://img.shields.io/badge/python-3.10+-37d5ff?style=flat-square" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/MCP-server-ff5c9d?style=flat-square" alt="MCP server">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-6e7781?style=flat-square" alt="MIT license"></a>
</p>

</div>

## Quickstart

**1. Everyone runs this** in their clone of the project, and leaves it running:

```sh
uvx --from git+https://github.com/odahleh/relay relay up
```

It checks your setup, adds relay to your agent, and waits for turns. If something is missing, it tells you what to run.

**2. One person says what to do**, by telling their agent:

> Start a relay: make search results load in under 200 ms.

or by putting it straight in the command: `relay up "make search results load in under 200 ms"`.

That is all. Relay makes a branch, everyone running `relay up` joins by themselves, and they take turns. Nobody names teammates, sets a turn size or says go. It stops when the task is finished or it needs a human, and then it asks.

Anyone can steer with `relay say "use the new API"`, look in with `relay status`, and give their turn away with `relay pass`.

You need [uv](https://docs.astral.sh/uv/), git, a git remote you all can push to, and a coding agent. The [`gh`](https://cli.github.com) CLI is optional: it gives you your GitHub name and lets relay post in issues and pull requests. For the short `relay` command, run `uv tool install git+https://github.com/odahleh/relay`.

<div align="center">
<br>
<img src="https://raw.githubusercontent.com/odahleh/relay/main/assets/relay.gif" width="480" alt="Animation: three accounts' tokens are spent turn by turn on one task, which becomes a single thread and exits 0.">
<br>
<sub>Illustration: one task, three accounts, one turn at a time.</sub>
</div>

## Works with

| Agent | | Tested |
| --- | --- | --- |
| **Claude Code** | `relay up` | Real tasks, including two people on two accounts |
| **Codex** | `relay up --agent codex` | New. The real Codex CLI has taken a turn between two Claude Code turns, but with scripted model replies, not yet OpenAI's models |
| **Anything with a shell** | `relay up --agent "my-agent run"` | New. No MCP needed: the agent uses `relay` as shell commands. Tested with an agent given only a shell |

Mix them freely: the log is the same whoever drives. For other agents, turns are timed instead of metered, and the log holds their checkpoints and notes rather than every step ([details](docs/guide.md#other-agents)).

<div align="center">
<br>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/odahleh/relay/main/assets/thread-dark.svg">
  <img src="https://raw.githubusercontent.com/odahleh/relay/main/assets/thread-light.svg" width="880" alt="Trace of one task: start, checkpoints, a teammate's message, yields from you to sam to kai, and a clean exit.">
</picture>
<br>
<sub>Illustration. Each line is a comment relay posts in the issue or pull request you already use; reply there to steer.</sub>
<br><br>
</div>

## How it works

Relay treats the task like a thread and your accounts like cores.

| Scheduling | In relay |
| --- | --- |
| **Thread** | One task, worked by one agent at a time |
| **Core** | A teammate's account; each pays for the time it runs |
| **Time slice** | A turn, sized in units of usage |
| **Context switch** | A handoff. The next agent loads the goal, every checkpoint, what teammates said and the recent work |
| **Shared memory** | The session log on a git branch, not just a summary. Search it, or read any step in full |
| **Blocked** | Needs a human: the agent asks in the thread and waits for a reply |

## Fair questions

**Doesn't handing off burn tokens twice?** Each handoff costs something: the next agent starts fresh and has to read in. So relay keeps it small. A pickup loads a capped brief instead of the whole history, and turns are long by default. In our test the next agent spent about 45k units getting up to speed, roughly a tenth of a default turn.

A long session re-reads its own growing context on every call (28% of the bill for the single agents below), and a handoff resets that. We had agents build the same 16-stage project both ways, twice each, on Sonnet:

| | Units | Handoffs | Code written |
| --- | --- | --- | --- |
| Relay, two seats | 1.4M and 1.2M | 4 and 2 | 2.3k and 2.5k lines, 546 and 328 tests |
| One agent, one session | 2.5M and 2.8M | none | 3.3k and 3.1k lines, 1,095 and 1,124 tests |

The single agent also wrote more, so don't read this as "relay is cheaper". Read it as: handoffs did not double the bill. On short tasks they do show: with turns set very small, a six-step toy task cost about twice as much as one agent alone. (A unit is one input token's worth of price; [details](docs/guide.md#budgets-and-units).)

**Isn't this account sharing?** No. Everyone uses their own login on their own machine, running the official program. Relay never asks for a login and has no server; what is shared is the work, through your git remote. It is still automation on your account, though, so check that your plan's terms fit how you use it. API keys work too.

**Why not one agent and a good handoff note?** For a task that fits in one person's budget, do that. Relay is for the ones that don't. It does the parts people skip: writing the note, pushing the half-done work, noticing whose turn it is, and keeping the full log searchable so the next agent doesn't retry what already failed.

**What if someone's laptop is closed, or they run out?** The next person takes over from the last checkpoint. [What keeps it moving](docs/guide.md#what-keeps-it-moving).

**Can two agents overwrite each other?** Only one drives at a time, and git decides who gets the seat.

**Don't details get lost after a few handoffs?** They did, so we tested what a handoff has to carry, in about 150 agent turns. After four handoffs the notes said "shipping rules" and the rules themselves were gone. Now every agent sees what teammates said word for word, and all 24 test turns got every rule right, for about 20% less usage than with notes alone ([what we measured](docs/design.md#what-a-handoff-carries)).

## Before you use it

- **It pushes to your repository.** Each checkpoint commits the whole working copy to the feature branch, and the agent's conversation goes to a `relay-log/<branch>` branch that anyone who can read the repository can read. On a public repository, that is everyone. Secret redaction is best-effort. See [SECURITY.md](SECURITY.md).
- **Teammates steer your agent.** Relay with people you would give push access to.
- **Let it run your tests.** Unattended Claude Code agents can edit files but not run commands until you say which: `relay up --allow "npm test"`. They work in a fresh checkout of their own, so if your project needs its dependencies installed, add `--setup "npm ci"`.
- **It is new.** Tested with live agents on 16-stage builds and on real open source projects (click, jmespath, node-semver, schedule), and against a long list of failures. Its work arrives on a branch, so review it like any other.

## More

- [Guide](docs/guide.md): other agents, manual handoffs, where updates go, budgets, what keeps a relay moving, the five tools, limits
- [Design notes](docs/design.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)

[MIT](LICENSE)
