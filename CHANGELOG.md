# Changelog

## 0.1.0 (2026-12-09)

First release.

- An MCP server with five tools: `start`, `pickup`, `checkpoint`, `end`, `recall`.
- The full session log on a `relay-log/<branch>` git branch: nothing summarized, bulky output stored out of line, secrets redacted on a best-effort basis.
- Per-person usage read from the real session, in weighted units.
- Round robin with a turn size, and `relay listen` to pick up hands-free on each person's own account.
- Keeps moving when someone is away, when a driver goes quiet, or when an account hits its usage limit; parks and asks when it needs a human.
- Updates in a GitHub issue or pull request, or a thread kept in git.
- Cached findings about the code, flagged stale when the files change.
- Claude Code only for now.
