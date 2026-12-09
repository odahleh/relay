# relay

**One agent, many budgets.** Let teammates contribute their own token budgets to a single, continuous coding-agent session — without shared logins, lossy handoffs, or a new UI.

> Status: early design. See [docs/design.md](docs/design.md). Feedback and ideas welcome in Issues.

## Why

Two people want one agent on one task, but each has a capped weekly budget. Today:

- One person pays for everything, or
- summary handoffs lose context (especially failed attempts), or
- each person's agent re-reads the same code, multiplying spend.

## Idea

Share the **session**, not the account.

- **Log in git.** The full session log is committed on the feature branch, next to the code.
- **The agent runs the relay.** It checkpoints, tracks its budget, and hands off on its own.
- **No new UI.** Progress posts to the Slack thread or PR you already use; replies there steer the agent.
- **Any harness.** An MCP server plus an instruction file — works with Claude Code, Codex, Cursor, and others.
- **No shared logins.** Each person's turns run on their own account.

```mermaid
flowchart LR
  A[A's agent works] --> L[Nears A's budget<br/>checkpoints code + log]
  L -- relay_handoff --> S[(Branch + thread<br/>full log, B tagged)]
  S -- B says go --> B[B's agent resumes<br/>B's account]
  B --> C[Continues the task]
```

## Token savings

| Layer | How |
| --- | --- |
| Stubbed log | Bulky, reproducible tool output is stored as references to a commit and expanded on demand |
| Knowledge cache | Findings keyed by a hash of the files read; expire automatically when those files change |
| Provider prompt cache | Optional: stable shared prefix, only within one API org |

Nothing is summarized away: the reasoning trail always loads; raw output is one lookup away.

## License

MIT
