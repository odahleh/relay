# Contributing

Thanks for looking. Relay is small and early, so the most useful contributions right now are bug reports from real use and fixes with a test.

## Set up

Needs [uv](https://docs.astral.sh/uv/) and git.

```sh
git clone https://github.com/odahleh/relay && cd relay
uv run pytest
```

The tests build throwaway git repositories and a fake agent; they need no network, no GitHub login and no Claude account.

To try your changes in a real project, point Claude Code at your checkout:

```sh
claude mcp add relay -- uv run --project /path/to/relay relay mcp
```

## Where things are

| File | Does |
| --- | --- |
| `src/relay_mcp/server.py` | The five MCP tools and the instructions the agent reads |
| `src/relay_mcp/core.py` | The relay itself: start, pickup, checkpoint, end, recall |
| `src/relay_mcp/store.py` | The log on its git branch |
| `src/relay_mcp/listen.py` | `relay up` and `relay listen`: hands-free pickup |
| `src/relay_mcp/up.py` | `relay up`: the setup checks |
| `src/relay_mcp/codex.py` | Codex: its session files and how to launch it. Copy this to add another agent |
| `src/relay_mcp/transcript.py` | Reading a harness's session transcript (Claude Code here; Codex through `codex.py`) |
| `src/relay_mcp/thread.py` | Where updates are posted: GitHub or the local thread |

[docs/design.md](docs/design.md) explains why it is built this way.

## Pull requests

- One change per pull request, with a test that fails without it.
- Keep the tool list at five. A new tool costs context in every session; prefer an argument on an existing one.
- Text the agent reads (tool descriptions, tool output, `INSTRUCTIONS`) is part of the interface. Keep it short and say what to do next.
- The server instructions must stay under 4,096 characters; a test checks this.

## Wanted

- Adapters for more agents, so their full sessions are logged and metered: see `codex.py`.
- A Slack thread adapter: see `thread.py`.
- Reports from two real people on two real accounts.

## Reporting bugs

Open an issue with what you ran, what happened and what you expected. `relay status` output and the listener log (`.git/relay/listen/`) help. Check them for anything private first.

Security problems: see [SECURITY.md](SECURITY.md), not a public issue.
