# Security

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private reporting: **Security → Report a vulnerability** on this repository. You should get a reply within a week.

Only the latest release is supported.

## What relay does with your data

Relay has no server. Everything it stores goes into your own git repository and its remote.

- **Your agent's conversation is pushed to the remote**, on the `relay-log/<branch>` branch: messages, tool calls and tool output from the relay's sessions. Anyone who can read the repository can read it.
- **Checkpoints commit the whole working copy** (`git add -A`) to your feature branch and push it. Anything not in `.gitignore` goes along.
- **Secrets are redacted on a best-effort basis** before the log is written (common key formats, bearer tokens, credentials in URLs, `SECRET=`-style assignments). This is a safety net, not a guarantee. Treat the log branch like the code.
- **Progress is posted to the thread you choose**, as you, through the `gh` CLI when that thread is a GitHub issue or pull request.
- Delete the log when the work merges: `git push origin --delete relay-log/<branch>`.

## What an unattended agent can do

`relay up` starts a headless agent on your account when it is your turn.

- By default Claude Code may edit files and use the relay tools, plus whatever your own settings already allow. It cannot run shell commands unless you allow them (`--allow`). Codex runs commands inside its own sandbox: writes only in the project, no network. For any other agent, its permissions are whatever its command gives it.
- It is steered by messages from relay members in the thread, with nobody watching. Messages from non-members are ignored.
- It runs with your credentials, in your clone or a worktree under `~/.relay/work/`.
- Loosening its permissions (`--allow`, `--permission-mode`, `--agent-args`) widens what a teammate's message, or text in the repository, could cause it to do. Decide that deliberately.

## Out of scope

Relay does not share logins or pool credentials, and will not add that.
