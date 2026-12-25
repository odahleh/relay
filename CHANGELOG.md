# Changelog

## 0.3.2 (2026-12-26)

**Security.** A reviewer who had not seen the code before went over 0.3.1.

- Somebody who can push could write a finished turn of yours back into the log as if it were still open. Your agent then "continued" it, and pushed commits and files you had not pushed yourself. A turn is now only continued if your own machine remembers it as open.
- Hooks that are files in the project were still run when git reached them by an absolute path or a link.
- A `.gitattributes` that is a link could make a push hang.

**Fixed**

- An answer of several lines, pasted into the terminal, was sent without its last line. It is now sent when you press Enter.
- After somebody deleted a relay that was waiting for an answer, the next question could not be answered in the terminal.

## 0.3.1 (2026-12-26)

**Security.** A third review of the same code. Each attack is a test.

- When your agent hit a usage limit, `relay up` passed the turn on by itself, and hooks that are part of the project (husky) ran as it did. They now only run with `--full`, there too.
- A commit you made on the relay's branch between two turns of your agent, and never pushed, went out with its next turn. Relay now waits and tells you.
- A log with `.gitattributes` in it is refused.

**Fixed**

- An agent that got stuck in its own turn was meant to end in a question to a human, but the relay stayed silent.
- After `pip install --user`, agents could start without the relay tools.
- With git-lfs in a project that uses husky, large files are uploaded although the project's hooks are skipped.
- Placeholders such as `--password PASSWORD` are no longer redacted.

## 0.3.0 (2026-12-26)

- When a relay needs a human, everyone running `relay up` sees the question and gets a desktop notification, and can type the answer in that same terminal. Before, only the person whose agent asked saw it, and answering took a second terminal.
- Turns cost less. Unattended Claude Code turns use the five-minute prompt cache instead of the one-hour one that subscriptions get, because an agent working alone hardly ever pauses that long. Priced over 738 recorded calls that saves 11%; three full relays with it averaged 892k units, against 1,119k for the six before. Set `ENABLE_PROMPT_CACHING_1H=1` to keep the long one.

**Security.** A second review tried to break the fixes in 0.2.1. What it found is fixed, and each attack is a test.

- Hooks that are part of the project (husky) could still run through a few of relay's git commands. Relay now runs them only with `--full`. Hooks in your clone's own `.git/hooks` still run when it commits and pushes your code.
- Codex started programs named in a branch's `.codex/config.toml` if you had trusted your clone.
- A `PYTHONPATH` with an empty entry let a branch's Python files load into relay.
- Starting a relay on a branch with a prepared log could write files outside the repository.
- A message or file made for it could keep relay busy for minutes. Looking for secrets is now fast on any text, and catches more forms of passwords and tokens.
- `--max-turn` also holds for agents whose usage relay cannot read.
- More branch names count as an environment (`prod-eu`, `staging-2`, `env/…`).

**Fixed**

- On a branch name with characters such as `(` or `,`, starting a relay failed with a misleading error. It now makes a branch of its own.

## 0.2.1 (2026-12-26)

**Security.** An independent review found ways for someone who can push to the repository to do more than relay promises. Update by running the same command again (with `uv tool install`, run `uv tool upgrade agent-relay`), and restart a `relay up` that is still running.

- A branch could run code on the machine of whoever's agent picked it up: through Python files named like relay's own, through hooks in the branch's `.claude/settings.json`, or through git hooks where `core.hooksPath` is relative, as husky sets it. Relay now starts itself without looking in the project, starts Claude Code with your own settings only (`--full` brings the project's back), and runs its own git commands without hooks.
- A symbolic link in the log could make `recall` read a file outside the repository.
- The log could switch off `--max-turn`, and one broken log could stop every relay in the repository.
- Relay never works on branches named like a release or an environment (`release/…`, `production`, `develop`), and does not push commits of yours that you had not pushed.
- A secret that a commit hook printed while rejecting a commit went into the log. Many more kinds of secrets are now redacted.
- Text from the log can no longer control your terminal.

**Fixed**

- When an agent asked a question on an open relay, the answer was only picked up after ten minutes. Now it is at once.

**Easier**

- Joining a relay shows what its task is, before your agent spends anything on it.
- A finished relay links to GitHub's pull request form, ready to send.
- `relay status` is in plain words: the task, who is on it, the last steps, what people said, and who spent how much. A finished relay says how the team shared the cost.

## 0.2.0 (2026-12-25)

- An agent that fails twice in a row, for any reason, passes its turn to the next person. The relay only stops for a human when everyone's agent has failed.
- Works with Codex (`relay up --agent codex`) and with any agent that has a shell (`relay up --agent "<command>"`), alongside Claude Code in the same relay.
- `relay up "<goal>"` sets up and starts a relay in one command. `--allow "npm test"` lets unattended Claude Code agents run a command.
- `--setup "npm ci"` prepares the agent's own folder, which is now kept between turns, and `--max-turn` limits what your agent spends on one turn. Submodules are checked out.
- What teammates say holds for the whole relay: every agent that picks up sees their messages word for word. Before, only the agent working at that moment saw them, and after a few handoffs the details were gone. In our tests that made an agent stop and ask for rules the team had already given.

From measuring handoffs.

- Units follow the price list of the model that ran. Before, reading the cache was counted at two to four times its price on current models, and Claude Code's one-hour cache writes at about 60% of theirs.
- When nobody else can take the next turn, an unattended agent hands off to a fresh session of the same person, instead of carrying one long session on or waiting for someone who has run out.

From a simulator that ran hundreds of random relays and killed processes halfway.

- A relay command that is killed halfway leaves nothing behind, and only one runs at a time in a clone. Before, that could stop a machine from ever taking a turn again.
- What an interrupted agent left in your own checkout is stashed, instead of blocking your turns for good.
- An answered question is not dropped when the account is out of usage at that moment, and someone else continues if the person who asked is gone.
- When a stand-in's agent fails, it sits out instead of stopping the relay for everyone.
- An old session of yours can no longer work on a turn that a newer one has.
- Messages sent within the same second are shown in the order they were sent.
- Two people joining at the same moment no longer shows one of them a git error.
- A deleted log really stays deleted, and a new relay can use its branch.

From measuring how fast relay is.

- The next turn starts within seconds: relay looks every 6 seconds while a relay you are in is running, and every 30 otherwise.
- Starting a relay no longer writes the whole project to disk a second time, which took 10 seconds in a repository with 50,000 files.
- Looking for turns costs the same however many relays there have been, and checkpoints make far fewer connections.
- The terminal shows each checkpoint as your agent makes it, and what your teammate's agent is doing while you wait.
- `relay up` says what to add so that the agent can run this project's tests.
- `recall` also searches checkpoints and their notes. `relay --help` starts with the four commands people use.

From six live relays on real open source projects.

- A teammate's message that arrives just before an agent finishes is no longer dropped: the agent has to read it first.
- An agent that works for a long time without a checkpoint is told when its turn is used up. Before, turns could run to twice their size.
- Unattended agents hand off only near the end of their turn, and are told up front which commands they may run.

From about 60 untidy first runs.

- When an agent asks a question, the terminal says how to answer it, also after a restart. A finished relay shows its summary and how to look at the code.
- Ctrl-C while a relay is starting leaves nothing behind.
- `relay pass` works from any branch, and gives a turn you drove yourself to your own listener when you are alone.
- A push or commit that is refused gives the real reason, in the terminal too, instead of calling everything a conflict.
- Starting a relay on a branch whose relay is finished makes a new branch.
- A goal that is too long is refused instead of cut, and `start` lists uncommitted work it would commit.
- `relay up fix the login page` works without quotes, and `--turn` accepts `400k`.

From an outside review before the first public release.

- On a GitHub thread, only people who can push to the repository steer the agent. Before, a stranger whose login matched a member's git name could.
- Text an agent read, such as an issue comment, is marked line by line in the log, so it cannot pass for a section written by relay.
- More kinds of secrets are redacted (Stripe, npm, GitLab, Hugging Face, SendGrid, `curl -u`, URLs without a user name), also in commit messages, findings and `relay pass` reasons.
- The right session is logged after `/clear`, and with two Codex sessions open. When it is not clear which session is calling, none is logged.
- Symbolic links and bad names in the shared log are refused, a relay never runs on the default branch, and a pickup that lost a race is no longer announced.
- Only the session of the agent that is calling is ever logged. Before, an agent relay did not know could cause another recent session in the same folder to be logged.
- Everything read from the shared log is checked first, so a bad `state.json` can no longer reach git options, file names or notifications, post to another repository, or stop other relays.
- `relay up "<goal>"` reports a relay that could not reach `origin`, and takes it back. `relay up` checks that you can commit and push.
- Secrets are also redacted inside commands, written files and numbered file reads.
- Unattended agents no longer hand off with most of their turn left.
- Stopping an agent stops everything it started, and one login on two machines runs one agent per turn.
- A relay with the same words as a teammate's gets its own branch, and default branches with other names than `main` are recognised.

From a simulated team run with live agents.

- `relay up`: one command that checks git, the remote, your name and Claude Code, adds the MCP server, and listens.
- A teammate whose Claude Code is logged out or missing is skipped instead of stopping the relay for everyone.
- More usage-limit messages are recognised, such as "You've hit your session limit".
- `relay status` and `relay say` work from any branch, and someone who has just joined can steer at once.
- `recall` also searches long commands and file bodies, and finds words in any order.
- Redaction covers quoted secrets such as `"password": "…"` and `apiKey = "…"`; home folder paths are shortened to `~`.
- The listener says when a relay finished, when the remote is unreachable, and why an agent failed.
- `relay` typed in a terminal shows help instead of silently starting the server.
- Handoffs cost much less: unattended agents start with only the coding tools (`--full` gives them everything), hand off in one call instead of two, and pickups are capped. Before, a pickup on a long relay could be too large for Claude Code to show.
- Only the first agent to arrive gets an open turn. Before, agents could take it from each other and lose work.
- A listener that was killed no longer leaves two agents editing at once: the next one waits for the first agent.
- The listener never starts an agent on top of a turn a person picked up themselves.
- A log you delete from the remote stays deleted.
- Work and log entries left behind by a takeover are kept on local `relay-rescue/` branches.
- A new reply always wakes a parked relay, and one broken relay no longer stops the listener.
- Several relays in one clone no longer duplicate log entries.
- Handing off to someone new adds them to the rotation; names ignore case, as on GitHub.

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
