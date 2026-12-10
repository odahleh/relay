# Changelog

## Unreleased

From the first run with two people on two accounts.

- The log works in a sparse checkout, and no longer carries a copy of the repository (#2).
- The thread is told about a handoff only after the log is pushed; a failed push is retried and `relay status` shows it (#3).
- Only the driving session is ever logged; `relay pass` from another session cannot publish that session (#4).
- GitHub posts use REST only (#5).
- `relay status` and the listener show a parked relay's question (#6).
- A commit hook that rejects the code stops the handoff; formatting hooks are retried (#7).
- Checkpoint commits use the summary as the subject, with a `Relay-Checkpoint` trailer (#8).
- `relay listen --on-event CMD` and `.git/relay/listen/events.log` (#9).
- Nobody steps in for a turn they just handed off (#10).
- Open relays: `start` needs only a goal. Listeners in the repository join by themselves, turns default to 400k units, and a branch is made when you start from the default one.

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
