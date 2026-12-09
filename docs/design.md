# Design

## MCP tools

| Tool | Does |
| --- | --- |
| `relay_checkpoint` | Commits code and session log together |
| `relay_post` | Posts a step update to Slack or the PR |
| `relay_inbox` | Reads teammate replies each turn |
| `relay_handoff` | Checkpoints, posts state, tags the next person |
| `relay_history` | Searches every earlier attempt, whoever ran it |

Each takeover re-reads context cold, so the agent hands off at natural breakpoints, not constantly.

## MVP

Claude Code only, two people, one real task.

- [ ] Measure a real transcript: what share is reproducible tool output?
- [ ] MCP server with the five tools, git-backed log
- [ ] One posting adapter (Slack or GitHub PR)
- [ ] Report tokens saved per takeover

## Open questions

- Slack, GitHub PR, or Linear first?
- Subscriptions or API keys? Decides whether the provider cache applies.
- How do we keep secrets out of committed logs?
- Does the next agent need a human "go", or a small always-on listener?
