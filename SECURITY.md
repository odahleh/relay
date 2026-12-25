# Security

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private reporting: **Security → Report a vulnerability** on this repository. You should get a reply within a week.

Only the latest release is supported.

## What relay does with your data

Relay has no server. Everything it stores goes into your own git repository and its remote.

- **Your agent's conversation is pushed to the remote**, on the `relay-log/<branch>` branch: messages, tool calls and tool output from the relay's sessions. Anyone who can read the repository can read it.
- **Checkpoints commit the whole working copy** (`git add -A`) to your feature branch and push it. Anything not in `.gitignore` goes along.
- **Secrets are redacted on a best-effort basis** before the log is written (common key formats, bearer tokens, credentials in URLs, `SECRET=`-style assignments). Unusual formats get through: this is a safety net, not a guarantee. Treat the log branch like the code.
- **Progress is posted to the thread you choose**, as you, through the `gh` CLI when that thread is a GitHub issue or pull request.
- Delete the log when the work merges: `git push origin --delete relay-log/<branch>`. That does not recall copies people already fetched, so if a secret got in, rotate it.

## What an unattended agent can do

`relay up` starts a headless agent on your account when it is your turn.

- By default Claude Code may edit files and use the relay tools, plus whatever your own settings already allow. It cannot run commands of its own choosing unless you allow them (`--allow`); Claude Code itself permits basic file commands such as `mkdir` and `mv` inside the project. Codex runs its commands inside its `workspace-write` sandbox, with your Codex settings. For any other agent, its permissions are whatever its command gives it.
- **The hooks in your clone's `.git/hooks` run when relay commits and pushes your code, outside the agent's sandbox.** Hooks that are files in the branch, as husky keeps them, only run with `--full`. Filters and merge drivers that you set up in your git config run as they always do, also when their command is a script in the project. An agent that can edit what a hook or an allowed command runs (`npm test` runs whatever `package.json` says) can, in effect, run anything as you. If that is not acceptable for a repository, run relay in a container or a separate account.
- It is steered by messages from relay members, with nobody watching. On a GitHub thread, only comments from members who can push to the repository are delivered. The agent may still read other text by itself, such as an issue or a dependency's README, and any such text can try to mislead it.
- It starts without the settings in the project's own `.claude/` or `.codex/` folder (hooks, permissions, programs to start), because whoever can push to the branch can write them. `--full` turns them on.
- It only works on the relay's own branch, never on the default branch or one named like a release or an environment (`release/…`, `production`, `develop`; if yours has another name, protect it on GitHub), and not on a branch where you have commits you never pushed.
- It spends at most `--max-turn` units (default 2,000,000) on one turn, whatever turn size the relay was started with.
- It runs with your credentials, in your clone or a worktree under `~/.relay/work/`.
- Loosening its permissions (`--allow`, `--permission-mode`, `--agent-args`) widens what a teammate's message, or text in the repository, could cause it to do. Decide that deliberately.

## Out of scope

Relay does not share logins or pool credentials, and will not add that.
