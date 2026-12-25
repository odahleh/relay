<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/odahleh/relay/main/assets/hero-dark.svg">
  <img src="https://raw.githubusercontent.com/odahleh/relay/main/assets/hero-light.svg" width="880" alt="relay: one thread of work, scheduled across three teammates' accounts like a thread across CPU cores, with a context switch at each handoff.">
</picture>

<p>
  <b>One coding-agent task, passed around your team's accounts.</b><br>
  Each account runs it for a turn, then the next continues with the full history.
</p>

<p>
  <a href="https://github.com/odahleh/relay/actions/workflows/test.yml"><img src="https://github.com/odahleh/relay/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/release-v0.1_early-d29922?style=flat-square" alt="v0.1, early release">
  <img src="https://img.shields.io/badge/python-3.10+-3fb950?style=flat-square" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/MCP-server-3fb950?style=flat-square" alt="MCP server">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-6e7781?style=flat-square" alt="MIT license"></a>
</p>

</div>

## Quickstart

**1. Everyone runs this** in their clone of the project, and leaves it running:

```sh
uvx --from git+https://github.com/odahleh/relay relay up
```

It checks your setup, adds relay to Claude Code, and waits for turns. If something is missing, it tells you what to run.

**2. One person opens `claude`** in the project and says:

> Start a relay: make search results load in under 200 ms.

That is all. Relay makes a branch, everyone running `relay up` joins by themselves, and they take turns. Nobody names teammates, sets a turn size or says go.

You need [uv](https://docs.astral.sh/uv/), git, Claude Code, and a git remote you all can push to. The [`gh`](https://cli.github.com) CLI is optional: it gives you your GitHub name and lets relay post in issues and pull requests. For the short `relay` command, run `uv tool install git+https://github.com/odahleh/relay`.

When a turn is used up, the agent hands off and the next person's listener picks up on their account. It stops when the task is finished or it needs a human, and asks in the thread.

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

## How it works

Relay treats the task like a thread and your accounts like cores.

| Scheduling | In relay |
| --- | --- |
| **Thread** | One task, worked by one agent at a time |
| **Core** | A teammate's account; each pays for the time it runs |
| **Time slice** | A turn, sized in units of usage |
| **Context switch** | A handoff. The next agent loads the goal, every checkpoint and the recent work |
| **Shared memory** | The full session log on a git branch. Nothing is summarized away |
| **Blocked** | Needs a human: the agent asks in the thread and waits for a reply |

## Before you use it

- **It pushes to your repository.** Each checkpoint commits the whole working copy to the feature branch, and the agent's conversation goes to a `relay-log/<branch>` branch that anyone with repo access can read. Secret redaction is best-effort. See [SECURITY.md](SECURITY.md).
- **Unattended agents can edit files but not run commands**, so they cannot run your tests until you [allow that](docs/guide.md#what-an-unattended-agent-may-do).
- **Claude Code only**, for now.
- **Early (v0.1).** It has run a handful of small real tasks, one of them with two people on two accounts. Start with something low-stakes.

## More

- [Guide](docs/guide.md): manual handoffs, where updates go, budgets, what keeps a relay moving, the five tools, limits
- [Design notes](docs/design.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)

[MIT](LICENSE)
