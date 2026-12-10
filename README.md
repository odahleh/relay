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
- **Early (v0.1).** Hands-free mode has only run two small real tasks, both on one account. Start with something low-stakes.

## More

- [Guide](docs/guide.md): manual handoffs, where updates go, budgets, what keeps a relay moving, the five tools, limits
- [Design notes](docs/design.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)

[MIT](LICENSE)
