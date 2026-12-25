"""Hands-free pickup: `relay listen`.

A small loop each person runs on their own machine. It watches the relay logs on
the remote; when a relay is waiting for this person, it starts a headless agent
on this person's own account to pick up and continue. Nobody has to say go.

It never touches a working copy with uncommitted changes, and it runs the agent
with the permissions you give it (by default: edit files and use relay tools,
plus whatever your own Claude Code settings already allow).
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import codex
from .core import MAX_GOAL, Relay, shares
from .gitutil import _OWN_WORK, RelayError, SELF, git, note_process, noted_process, now_iso, parse_ts, plain, relay_cmd, stop_group, unattended
from .store import BRANCH, NAME, Repo, Store, checked, own_case, safe_name
from .thread import flush_outbox

PICKUP_PROMPT = (
    "You are picking up a relay task autonomously; no human is watching this session. "
    "Call the relay pickup tool, read what it returns, and continue the task. Checkpoint after each "
    "meaningful step, with notes the next agent could continue from: when your turn is used up, the checkpoint "
    "hands off by itself and says so. Then stop. Otherwise finish by calling the relay end tool exactly once, "
    "without a checkpoint right before it (it makes one): "
    "outcome='handoff' with notes for the next agent when a relay tool says QUANTUM REACHED or "
    "OVER BUDGET; outcome='finished' with a summary if the goal is fully met; outcome='needs_human' "
    "with the question if you cannot proceed without a human decision. Nobody reads your last message, so "
    "once your turn has ended reply only: done"
)
TAKEOVER_PROMPT = PICKUP_PROMPT.replace(
    "Call the relay pickup tool,",
    "The person whose turn it was is not responding, so call the relay pickup tool with force=true; you "
    "continue from the last checkpoint, and anything done after it is lost. Then",
)
UNTRUSTED = "this workspace has not been trusted"
# What an agent prints when the account has no usage left. Only checked on a failed run.
LIMIT_RE = re.compile(
    r"usage limit|rate limit|hit your (?:[\w'-]+ ){0,3}limit|limit reached|rate_limit_error|usage_limit_reached|(?:out of|purchase more) credits|out of (?:extra usage|usage credits)|credit balance (?:is )?too low",
    re.I,
)
# What it prints when nobody is signed in on this machine. Also only checked on a failed run.
AUTH_RE = re.compile(r"failed to authenticate|not logged in|please run /login|invalid api key|authentication_error|oauth (?:session|token) (?:has )?(?:expired|revoked)", re.I)
FAILED = "has an agent that keeps failing"
RESUME_PROMPT = (
    "You stopped before handing off, and you are still driving this relay with no human watching. "
    "Call the relay pickup tool to see where things stand, then continue the task. Finish by calling "
    "the relay end tool exactly once (outcome handoff, finished or needs_human)."
)
CORE_TOOLS = "Bash,Read,Edit,Write,Glob,Grep"
LOG_REF = "refs/remotes/origin/relay-log/"
LOCAL_REF = "refs/heads/relay-log/"


@dataclass(kw_only=True)  # by name only: inserting an option must not shift the others
class Options:
    interval: int = 30
    live_interval: int = 6  # while a relay I am in is running: most of the wait between two turns is this
    grace: int = 600  # seconds to wait for the assigned person before the next in line steps in
    timeout: int = 7200  # longest a single unattended run may last
    permission_mode: str = "acceptEdits"
    agent_args: list[str] = field(default_factory=list)
    agent: str = "claude"  # "codex", or the command line of any other agent
    allow: list[str] = field(default_factory=list)  # shell commands an unattended Claude Code may run
    max_stalls: int = 2
    stale: int = 1800  # seconds without a checkpoint before a driver counts as gone
    cooldown: int = 3600  # seconds to sit out after hitting a usage limit
    auth_cooldown: int = 900  # seconds to sit out when the agent cannot start on this machine
    on_event: str = ""  # shell command run for every event, with the event as JSON on stdin
    full: bool = False  # give unattended agents everything: subagents, web, skills, other MCP servers
    max_turn: int = 2_000_000  # units after which my agent hands off, whatever turn size the relay was started with
    setup: str = ""  # shell command that prepares a fresh working folder, such as "npm ci"
    named_only: bool = False  # do not join open relays; only take turns in relays that name me
    notify: bool = False  # show a desktop notification when a relay needs a human or is finished


# What people call it, how to sign in, where to get it.
AGENTS = {
    "claude": ("Claude Code", "claude auth login", "https://claude.com/claude-code"),
    "codex": ("Codex", "codex login", "https://developers.openai.com/codex"),
}


def about(agent: str) -> tuple[str, str, str]:
    name = (shlex.split(agent) or ["the agent"])[0]
    return AGENTS.get(agent) or (f"`{name}`", f"{name}", "its website")


def custom_command(agent: str, prompt: str) -> list[str]:
    """Any other agent: its command with the prompt put in place of {prompt}, or added at the end."""
    relay = shlex.quote(str(Path(sys.executable).parent / "relay"))
    prompt += (
        f"\n\nIf you have no relay tools, they are also shell commands:\n{relay} pickup [--force]\n"
        f'{relay} checkpoint "what this step did" --notes "..."\n'
        f'{relay} end handoff|finished|needs_human --notes "..."\n{relay} recall "words to search for"\n'
        "Use --notes - to read long notes from standard input."
    )
    words = shlex.split(agent)
    if any("{prompt}" in w for w in words):
        return [w.replace("{prompt}", prompt) for w in words]
    return [*words, prompt]


def cannot_start(code: int, output: str, agent: str = "claude") -> str:
    """Why the agent could not run on this machine at all, or "" if that is not what went wrong."""
    name = about(agent)[0]
    if code == 127:
        return f"{name} is not installed here"
    return f"{name} is not logged in here" if AUTH_RE.search(output) else ""


def last_line(output: str) -> str:
    lines = [x.strip() for x in output.splitlines() if x.strip() and not x.startswith("===")]
    return lines[-1][:200] if lines else ""


_states: dict[tuple, tuple[str, dict]] = {}


def remote_states(repo: Repo, on_fetch=None, on_bad=None) -> dict[str, dict]:
    """state.json of every relay in this repository, by feature branch. on_fetch hears the fetch error, or ""."""
    prefix, me = LOCAL_REF, repo.me()
    if repo.has_remote:
        p = git(repo.top, "fetch", "-q", "--prune", "origin", "+refs/heads/relay-log/*:refs/remotes/origin/relay-log/*", check=False)
        if on_fetch:
            on_fetch(last_line(p.stderr) or "git fetch failed" if p.returncode else "")
        prefix = LOG_REF
    rows = git(repo.top, "for-each-ref", "--format=%(refname) %(objectname)", prefix, check=False).stdout.splitlines()
    states = {}
    for gone in [k for k in _states if k[0] == str(repo.top) and k[1].startswith(prefix) and k[1] not in {r.split(" ")[0] for r in rows}]:
        del _states[gone]
    for ref, sha in (r.split(" ") for r in rows):
        if not BRANCH.fullmatch(ref[len(prefix):]):
            continue
        hit = _states.get((str(repo.top), ref, me))
        if hit and hit[0] == sha:
            states[ref[len(prefix):]] = copy.deepcopy(hit[1])
            continue
        p = git(repo.top, "show", f"{ref}:state.json", check=False)
        if p.returncode != 0:
            continue
        try:
            state = own_case(checked(json.loads(p.stdout)), me)
        except (ValueError, RecursionError) as e:
            if on_bad:
                on_bad(ref[len(prefix):], str(e))
            continue
        if state.get("open"):  # people who joined count at once, even if the driver vanished before writing them down
            names = git(repo.top, "ls-tree", "--name-only", ref, "joins/", check=False).stdout.split("\n")
            for who in (n[len("joins/"):-len(".json")] for n in names if n.endswith(".json")):
                if NAME.fullmatch(who) and who not in (state.get("rotation") or []):
                    state["rotation"] = [*(state.get("rotation") or []), who]
        _states[(str(repo.top), ref, me)] = (sha, copy.deepcopy(state))
        states[ref[len(prefix):]] = state
    return states


def my_turn(state: dict, me: str, now: float, grace: int, stale: int = 1800) -> str | None:
    """Why this person should pick up now, or None."""
    if state.get("status", "active") != "active":
        return None
    if parse_ts(state.get("out", {}).get(me) or "").timestamp() > now:
        return None  # I hit my usage limit recently; sit out
    rot = state.get("rotation") or state.get("members") or []
    driver = state.get("driver")
    if driver:
        # A driver who has not checkpointed for a long time is gone (machine asleep, offline, crashed).
        if driver == me or me not in rot or state.get("mode") != "round_robin":
            return None
        cps = state.get("checkpoints") or []
        beats = [state.get("driver_since") or ""] + ([cps[-1].get("ts") or ""] if cps else [])
        idle = now - max(parse_ts(b).timestamp() for b in beats)
        distance = (rot.index(me) - rot.index(driver)) % len(rot) if driver in rot else rot.index(me) + 1
        if idle > stale + grace * (distance - 1):
            return f"@{driver} has gone quiet for {idle / 60:.0f} min"
        return None
    nxt = state.get("next")
    if nxt == me:
        return "it is your turn"
    if state.get("open") and not nxt:
        return "the relay is open and nobody is driving"
    if me not in rot:
        return None
    if not nxt or nxt not in rot:
        return "nobody is assigned"
    handoffs = state.get("handoffs") or []
    if handoffs and handoffs[-1].get("from") == me:
        return None  # I just handed this off; taking it straight back would defeat the rotation
    distance = (rot.index(me) - rot.index(nxt)) % len(rot)
    waited = now - parse_ts(state.get("handoff_at") or "").timestamp()
    if distance and waited > grace * distance:
        return f"@{nxt} has not picked up for {waited / 60:.0f} min"
    return None


def agent_folder(repo: Repo, branch: str) -> Path:
    # Outside .git: agents (rightly) refuse to edit files that live under it.
    home = Path(os.environ.get("RELAY_HOME") or Path.home() / ".relay")
    tag = hashlib.sha1(str(repo.common).encode()).hexdigest()[:8]
    return home / "work" / f"{repo.top.name}-{tag}" / safe_name(branch)


def workdir(repo: Repo, branch: str) -> Path:
    """Where the agent runs: wherever the branch is checked out, else a dedicated worktree."""
    current, found = None, None
    for line in git(repo.top, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            current = line[9:]
        elif line == f"branch refs/heads/{branch}":
            found = current
    if found:
        return Path(found)
    path = agent_folder(repo, branch)
    git(repo.top, "worktree", "prune", check=False)
    if (path / ".git").exists():  # set aside after my last turn, with whatever was installed in it
        git(path, "rebase", "--abort", check=False)  # if that turn was killed while catching up with the remote
        git(path, "switch", "-q", branch)
        return path
    if repo.has_remote:
        git(repo.top, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", check=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    if git(repo.top, "show-ref", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode == 0:
        git(repo.top, "worktree", "add", "-q", path, branch)
    else:
        git(repo.top, "worktree", "add", "-q", "-b", branch, path, f"origin/{branch}")
    if (path / ".gitmodules").exists():
        git(path, "submodule", "update", "-q", "--init", "--recursive", check=False)
    return path


def _tip(repo: Repo, branch: str) -> str:
    return git(repo.top, "rev-parse", "-q", "--verify", f"refs/heads/{branch}", check=False).stdout.strip()


def _interrupted(repo: Repo, branch: str) -> bool:
    """My agent's folder still has the branch, so its turn never came to an end. Nobody else can have committed to it since."""
    path = agent_folder(repo, branch)
    if not (path / ".git").exists():
        return False
    if git(path, "branch", "--show-current", check=False).stdout.strip() == branch:
        return True
    for kind in ("rebase-merge", "rebase-apply"):
        where = git(path, "rev-parse", "--path-format=absolute", "--git-path", f"{kind}/head-name", check=False).stdout.strip()
        if where and Path(where).exists() and Path(where).read_text().strip() == f"refs/heads/{branch}":
            return True
    return False


def _has_own_work(repo: Repo, branch: str, state: dict) -> bool:
    """Commits on this machine's copy of the branch that neither the remote nor the relay has: this person's, unpublished."""
    if not repo.has_remote or git(repo.top, "show-ref", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode:
        return False
    git(repo.top, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", check=False)
    known = {state.get("base_sha"), *(c.get("code_sha") for c in state.get("checkpoints") or [])} - {None, ""}
    known = [k for k in known if git(repo.top, "cat-file", "-e", f"{k}^{{commit}}", check=False).returncode == 0]
    p = git(repo.top, "log", "--format=%H %(trailers:key=Relay-Checkpoint,valueonly,separator=%x2C)", f"refs/heads/{branch}", "--not", "--remotes=origin", *known, check=False)
    return any(not row.partition(" ")[2].strip() for row in p.stdout.splitlines())


def prepare(repo: Repo, wd: Path, opts: Options, log_path: Path) -> str:
    """Run --setup in a folder relay made: it is a fresh checkout, without anything git ignores. Returns what went wrong."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as log:
        log.write(f"\n=== {now_iso()} setup: {opts.setup}\n")
        log.flush()
        child = subprocess.Popen(
            opts.setup, shell=True, cwd=str(wd), env={**os.environ, "RELAY_MAIN": str(repo.top)},
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
        )
        try:
            code = child.wait(timeout=1800)
        except BaseException as e:
            stop_group(child.pid)
            child.wait()
            if isinstance(e, subprocess.TimeoutExpired):
                return "it ran for 30 minutes and was stopped"
            raise
    return f"exit code {code}" if code else ""


def dedicated(wd: Path) -> bool:
    """True for a worktree the listener made for itself, as opposed to the person's own checkout."""
    home = Path(os.environ.get("RELAY_HOME") or Path.home() / ".relay")
    return (home / "work").resolve() in wd.resolve().parents


CACHE_CHOICES = ("FORCE_PROMPT_CACHING_5M", "ENABLE_PROMPT_CACHING_1H", "CLAUDE_CODE_PROMPT_CACHE_TTL")  # this person has decided


def launch(wd: Path, prompt: str, session_id: str, resume: bool, opts: Options, log_path: Path, me: str, expect: str = "", pid_path: Path | None = None, tick=None) -> int:
    # Do not leak this process's own agent session into the child.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX_THREAD", "CODEX_SANDBOX")) or k in ("CLAUDE_CONFIG_DIR", *CACHE_CHOICES)}
    ours = {
        "RELAY_SESSION_ID": session_id, "RELAY_REPO": str(wd), "RELAY_USER": me,
        "RELAY_UNATTENDED": "1", "RELAY_MAX_TURN": str(opts.max_turn), "RELAY_EXPECT": expect, "RELAY_AGENT": opts.agent if opts.agent in AGENTS else "other",
        **({"RELAY_FULL": "1"} if opts.full else {}),
    }
    env.update(ours)
    if not any(k in os.environ for k in CACHE_CHOICES):
        # On a subscription Claude Code keeps its prompt cache for an hour, and writing that costs 2 instead of 1.25.
        # It pays off when somebody comes back after a break; an unattended agent hardly ever waits five minutes.
        env["FORCE_PROMPT_CACHING_5M"] = "1"
    custom = os.environ.get("RELAY_AGENT_CMD")
    if custom:
        cmd = shlex.split(custom)
        env["RELAY_PROMPT"] = prompt
    else:
        server = {"command": SELF[0], "args": [*SELF[1:], "mcp"], "env": ours}
    if not custom and opts.agent == "codex":
        rollout = next(iter(codex.rollouts(wd, within=7 * 86400)), None) if resume else None
        cmd = codex.command(wd, prompt, server, codex.thread_id(rollout) if rollout else "", opts.full, opts.agent_args)
    elif not custom and opts.agent not in AGENTS:
        cmd = custom_command(opts.agent, prompt)
    elif not custom:
        if not opts.full and opts.permission_mode == "acceptEdits":
            only = ", ".join(f"`{c}`" for c in opts.allow)
            prompt += (
                "\n\nCommands: you can read files and search with the shell"
                + (f", and run {only}. Any other command may be refused" if only else ", but commands that run code may be refused")
                + ". Change files with Edit and Write, not with scripts, redirects or sed -i. If a command is refused, do not try variants of it."
            )
        server["alwaysLoad"] = True  # or the agent spends its first call looking the relay tools up
        cmd = ["claude", "-p", prompt, "--mcp-config", json.dumps({"mcpServers": {"relay": server}})]
        cmd += ["--resume", session_id] if resume else ["--session-id", session_id]
        cmd += ["--permission-mode", opts.permission_mode, "--allowedTools", "mcp__relay", *(f"Bash({c}:*)" for c in opts.allow)]
        # Turns are measured when the agent calls relay. This tells one that has not called for a long time.
        hook = {"type": "command", "command": shlex.join([*SELF, "hook"]), "timeout": 20}
        cmd += ["--settings", json.dumps({"hooks": {"PostToolUse": [{"hooks": [hook]}]}})]
        if not opts.full:
            # Every tool description is paid for on a cold pickup, and again (cached) on every call after it.
            # The project's own settings can name hooks, which Claude Code runs here without asking, and whoever can
            # push to the branch can write them.
            cmd += ["--strict-mcp-config", "--tools", CORE_TOOLS, "--setting-sources", "user"]
        cmd += opts.agent_args
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as log:
        log.write(f"\n=== {now_iso()} {'resume' if resume else 'pickup'} in {wd}\n")
        log.flush()
        try:
            child = subprocess.Popen(cmd, cwd=str(wd), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                if pid_path:
                    note_process(pid_path, child.pid)
                end = time.time() + opts.timeout
                while True:
                    try:
                        return child.wait(timeout=min(2, max(0.01, end - time.time())))
                    except subprocess.TimeoutExpired:
                        if time.time() >= end:
                            raise
                        if tick:
                            tick()
            except BaseException:  # too long, or the listener is being stopped: do not leave it running
                stop_group(child.pid)
                child.kill()
                child.wait()
                raise
            finally:
                if pid_path:
                    pid_path.unlink(missing_ok=True)
        except subprocess.TimeoutExpired:
            log.write(f"\n=== stopped after {opts.timeout}s\n")
            return 124
        except FileNotFoundError:
            log.write(f"\n=== `{cmd[0]}` not found\n")
            return 127


def _progress(repo: Repo, branch: str, state: dict, emit):
    """Show each checkpoint of my own agent as it lands. Reads the log's local checkout: no git, no network."""
    path = repo.relay_dir / "wt" / safe_name(branch) / "state.json"
    shown, began = [len(state.get("checkpoints") or [])], time.time()

    def tick() -> None:
        try:
            now = json.loads(path.read_text())
            cps = now["checkpoints"] if now.get("driver") else []  # the one that ends a turn is reported as its ending
        except (OSError, ValueError, KeyError):
            return
        for c in cps[shown[0]:]:
            emit("checkpoint", branch, f"  checkpoint {c['n']} after {(time.time() - began) / 60:.0f} min: {c['summary']}")
        shown[0] = max(shown[0], len(cps))
        _line(f"Your agent is working on {branch} · {(time.time() - began) / 60:.0f} min · {shown[0]} checkpoint{'' if shown[0] == 1 else 's'} so far")
    return tick


def _line(text: str) -> None:
    if sys.stdout.isatty():
        print(f"\r\033[K{plain(text)}"[:120], end="", flush=True)


def kick_off(goal: str, turn: int | None = None) -> str:
    """Start a relay from the terminal, and leave the first turn to this person's listener."""
    repo = Repo()
    if repo.dirty():
        raise RelayError("you have uncommitted changes, and a relay would commit them. Commit or stash them first.")
    if len(goal) > MAX_GOAL:
        raise RelayError(f"the goal is {len(goal)} characters and the limit is {MAX_GOAL}. Put it in a file in the repository and start with: Do what TASK.md says")
    before, head, made, said = repo.branch, repo.head(), "", ""
    theirs = git(repo.top, "ls-remote", "--heads", "origin", f"refs/heads/relay-log/{before}", check=False)
    ours = git(repo.top, "show-ref", "-q", f"relay-log/{before}", check=False)
    had_log = theirs.returncode != 0 or bool(theirs.stdout.strip()) or ours.returncode == 0  # then it is not ours to take back
    try:
        said = Relay(resolve=False).start(goal, quantum_units=turn)
        relay = Relay(resolve=False)
        made = relay.repo.branch
        said += "\n" + relay.handoff("Nothing has been done yet: this is the first turn.", relay.me, summary="Started")
        state = remote_states(repo).get(made, {})
        there = git(repo.top, "ls-remote", "--heads", "origin", f"refs/heads/{made}", check=False).stdout.strip()
        if not there or state.get("driver") or state.get("next") != relay.me:
            why = [x for x in said.splitlines() if x.startswith(("Warning:", "- "))]
            raise RelayError("the relay could not be started, because it did not reach `origin`.\n" + "\n".join(why[-3:]))
    except BaseException:  # also Ctrl-C: leave nothing half-started behind
        made = made or Repo().branch
        if before and made != before:
            git(repo.top, "switch", "-q", before, check=False)
            _discard(repo, made, head)
        elif before and not had_log:
            _discard(repo, before, "")
        raise
    if before and before != made:
        git(repo.top, "switch", "-q", before)  # leave the person's checkout as it was; the agent gets its own
    return made


def _discard(repo: Repo, branch: str, head: str) -> None:
    """Take back a relay that failed to start moments ago: only its log, and its branch if nothing is on it."""
    other = copy.copy(repo)
    other.branch = branch
    git(repo.top, "worktree", "remove", "--force", Store(other).wt, check=False)
    git(repo.top, "branch", "-D", f"relay-log/{branch}", check=False)
    git(repo.top, "push", "-q", "origin", "--delete", f"relay-log/{branch}", check=False)
    if git(repo.top, "rev-parse", f"refs/heads/{branch}", check=False).stdout.strip() == head:
        git(repo.top, "branch", "-D", branch, check=False)
        git(repo.top, "push", "-q", "origin", "--delete", branch, check=False)


def what_now(repo: Repo, branch: str) -> str:
    """How to get at the finished code: on GitHub, a link that opens the pull request form."""
    url = git(repo.top, "remote", "get-url", "origin", check=False).stdout.strip()
    m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
    pr = f"\nOpen a pull request: https://github.com/{m[1]}/pull/new/{branch}" if m else ""
    return f"The code is on `{branch}`.{pr}\nLook at it here: git fetch && git switch {shlex.quote(branch)}"


def notify(title: str, text: str) -> None:
    """A desktop notification, where there is a way to show one. The text is somebody else's: an argument, never code."""
    text = " ".join(plain(text).split()).replace("<", "‹")[:200]
    if sys.platform == "darwin":
        cmd = ["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run", title, text]
    else:
        cmd = ["notify-send", "--", title, text]
    if shutil.which(cmd[0]):
        try:
            subprocess.run(cmd, timeout=5, capture_output=True, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass


def emitter(repo: Repo, opts: Options, say):
    """Events go to the terminal, to .git/relay/listen/events.log, and to --on-event if given."""
    def emit(event: str, branch: str, message: str, **extra) -> None:
        message = plain(message)
        say(f"[{branch}] {message}")
        if opts.notify and event in ("question", "parked", "finished"):
            notify("relay is finished" if event == "finished" else "relay needs an answer", extra.get("question") or message)
        record = {"ts": now_iso(), "event": event, "branch": branch, "repo": str(repo.top), "message": message, **extra}
        try:
            log = repo.relay_dir / "listen" / "events.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            if opts.on_event:
                env = {**os.environ, "RELAY_EVENT": event, "RELAY_BRANCH": branch, "RELAY_MESSAGE": message}
                subprocess.run(opts.on_event, shell=True, input=json.dumps(record) + "\n", text=True, env=env, timeout=30, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            pass  # a broken notifier must never stop the relay
    return emit


_last_post_errors: dict[str, str] = {}
_last_fetch_errors: dict[str, str] = {}
_told_bad: set[tuple[str, str]] = set()


def _withdrawn(repo: Repo, branch: str) -> bool:
    other = copy.copy(repo)
    other.branch = branch
    return Store(other).withdrawn()


def _note_shared(repo: Repo, branch: str) -> None:
    """Remember that this log reached the remote, so that a log somebody deletes there is not pushed again."""
    if not (repo.relay_dir / "shared" / safe_name(branch)).exists():
        _withdrawn(repo, branch)


def send_pending(repo: Repo, emit) -> None:
    """Push relay logs an earlier push left behind, then deliver the thread updates that were waiting on them."""
    if not repo.has_remote:
        return
    synced = set()
    rows = git(repo.top, "for-each-ref", "--format=%(refname) %(objectname)", LOCAL_REF, LOG_REF, check=False).stdout.splitlines()
    at = dict(r.split(" ") for r in rows)
    for ref in (r for r in at if r.startswith(LOCAL_REF)):
        branch = ref[len(LOCAL_REF):]
        if at[ref] == at.get(LOG_REF + branch):
            _note_shared(repo, branch)
            synced.add(branch)
            continue
        if _withdrawn(repo, branch):
            continue
        remote = git(repo.top, "rev-parse", "-q", "--verify", LOG_REF + branch, check=False).stdout.strip()
        if remote != git(repo.top, "rev-parse", ref).stdout.strip():
            if git(repo.top, "merge-base", "--is-ancestor", remote or ref, ref, check=False).returncode == 0:
                if git(repo.top, "push", "-q", "origin", f"{ref}:{ref}", check=False).returncode != 0:
                    continue
                emit("pushed", branch, "pushed relay changes that an earlier push had left on this machine")
        synced.add(branch)
    errors = flush_outbox(repo, synced)
    key = str(repo.top)
    if errors and _last_post_errors.get(key) != errors[0]:
        emit("post-failed", "", errors[0])
    _last_post_errors[key] = errors[0] if errors else ""


def join(repo: Repo, branch: str, me: str) -> bool:
    """Announce myself on an open relay: one small file on its log branch, written without a checkout."""
    ref = LOG_REF + branch
    if git(repo.top, "cat-file", "-e", f"{ref}:joins/{me}.json", check=False).returncode == 0:
        return False  # already asked
    repo.relay_dir.mkdir(parents=True, exist_ok=True)
    index = repo.relay_dir / "join.index"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}

    def g(*args, input=None):
        p = subprocess.run(["git", *_OWN_WORK, *args], cwd=str(repo.top), env=env, input=input, capture_output=True, text=True)
        if p.returncode != 0:
            why = (p.stderr or p.stdout).strip()
            if args[0] == "push" and re.search(r"cannot lock ref|fetch first|non-fast-forward", why):
                return None  # someone else changed the log at the same moment; the next poll tries again
            raise RelayError(f"could not join: {why[:200]}")
        return p.stdout.strip()

    try:
        index.unlink(missing_ok=True)
        g("read-tree", ref)
        blob = g("hash-object", "-w", "--stdin", input=json.dumps({"login": me, "ts": now_iso()}) + "\n")
        g("update-index", "--add", "--cacheinfo", f"100644,{blob},joins/{me}.json")
        commit = g("-c", "commit.gpgsign=false", "commit-tree", g("write-tree"), "-p", ref, "-m", f"relay: {me} joins")
        return g("push", "-q", "origin", f"{commit}:refs/heads/relay-log/{branch}") is not None
    finally:
        index.unlink(missing_ok=True)


def run_once(repo: Repo, opts: Options, say=print) -> int:
    """Look at every relay once; act on those waiting for me. Returns how many runs were started."""
    me = repo.me()
    started = 0
    emit = emitter(repo, opts, say)
    send_pending(repo, emit)

    def on_fetch(error: str) -> None:
        before = _last_fetch_errors.get(str(repo.top), "")
        _last_fetch_errors[str(repo.top)] = error
        if error and not before:
            emit("offline", "", f"cannot reach the remote, so turns will not be noticed until it is back: {error}")
        elif before and not error:
            emit("online", "", "the remote is reachable again")

    def on_bad(branch: str, why: str) -> None:
        if (str(repo.top), branch) not in _told_bad:
            _told_bad.add((str(repo.top), branch))
            emit("error", branch, f"ignoring this relay: {why[:200]}")

    states = remote_states(repo, on_fetch, on_bad)
    for key in [k for k in _open_questions if k[0] == str(repo.top) and k[1] not in states]:
        del _open_questions[key]  # somebody deleted that relay
    for branch, state in sorted(states.items()):
        try:
            with unattended(opts.full):
                started += _handle(repo, opts, emit, me, branch, state)
        except Exception as e:  # one broken relay must not take the listener, or the other relays, down
            emit("error", branch, f"skipped: {type(e).__name__}: {str(e)[:300]}")
    return started


def _handle(repo: Repo, opts: Options, emit, me: str, branch: str, state: dict) -> int:
    """Act on one relay if it is waiting for me. Returns 1 if an agent ran."""
    status = state.get("status", "active")
    loc = repo.local()
    _open_questions.pop((str(repo.top), branch), None)
    if status == "done":
        seen = loc.get("listen", {}).get(branch)
        if seen and not seen.get("told_done"):  # only relays this listener took part in
            last = (state.get("handoffs") or [{}])[-1]
            emit("finished", branch, f"finished by @{last.get('from')}." + ("" if state.get("parent") else f" It took {shares(state.get('people') or {})}. {what_now(repo, branch)}"), notes=last.get("notes") or "")
            seen["told_done"] = True
            repo.save_local(loc)
            old = agent_folder(repo, branch)
            if (old / ".git").exists() and not git(old, "status", "--porcelain", check=False).stdout.strip():
                git(repo.top, "worktree", "remove", "--force", old, check=False)
        return 0
    info = loc.setdefault("listen", {}).setdefault(branch, {})
    mine = state.get("driver") == me
    if not mine and info.get("session") and state.get("stretch", 0) > info.get("stretch", 0):
        info.pop("session")  # somebody took that turn over, so there is nothing left to continue
        repo.save_local(loc)
    if info.get("blocked_until", 0) > time.time():
        return 0  # the agent cannot start here and nobody else can take the turn; try again later
    try:
        reason, resume, replies = None, False, ""
        if (
            state.get("open") and not opts.named_only and status == "active" and repo.has_remote
            and (state.get("driver") or state.get("next")) and me not in (state.get("rotation") or [])
        ):
            if join(repo, branch, me):
                if not state.get("parent"):
                    goal = " ".join((state.get("goal") or "").split())
                    goal = goal if len(goal) <= 160 else goal[:159] + "…"
                    emit("joined", branch, f"joined this open relay as @{me}; a turn comes when the current one ends. The task: {goal}")
                info["joined"] = True
                repo.save_local(loc)
        if status == "parked":
            asked = (state.get("handoffs") or [{}])[-1].get("from")
            nxt, rot = state.get("next") or asked, state.get("rotation") or []
            if nxt == me or (me in rot and state.get("mode") == "round_robin"):
                replies = relay_on(repo, branch).unread_mark()
                if not replies:
                    _ask(repo, emit, me, branch, state)
            if replies and nxt != me:  # for whoever asked; the others only step in if they do not come back
                late = time.time() - parse_ts(replies.partition("@")[2]).timestamp()
                distance = (rot.index(me) - rot.index(nxt)) % len(rot) if nxt in rot else 1
                if late < opts.grace * distance or parse_ts(state.get("out", {}).get(me) or "").timestamp() > time.time():
                    return 0
                reason = f"a teammate answered, and @{nxt} has not picked up for {late / 60:.0f} min"
            elif replies:
                reason = "a teammate answered the parked question"
        elif mine:
            # Only continue a turn this listener started; never interfere with an interactive session.
            ours = state["driver_session"] == info.get("session") if "driver_session" in state else info.get("stretch") == state.get("stretch")
            # Everybody can read the session's id in the log and write it there again, so this machine's own note counts
            # too. It is cleared when a turn ends.
            turn = loc.get("branches", {}).get(branch) or {}
            if info.get("session") and ours and turn.get("started_at") and turn.get("stretch") == info.get("stretch"):
                reason, resume = "continuing your unattended turn", True
        else:
            named = me in (state.get("rotation") or []) or me in (state.get("members") or []) or state.get("next") == me
            reason = my_turn(state, me, time.time(), opts.grace, opts.stale) if named or not opts.named_only else None
        if not reason:
            return 0
        other = copy.copy(repo)
        other.branch = branch
        if other.is_shared_branch():  # `start` never does this; only a hand-made log can ask for it
            if not info.get("told_shared"):
                emit("skipped", branch, "a relay never works on the default branch, or on one that looks like a release or environment")
                info["told_shared"] = True
                repo.save_local(loc)
            return 0
        # Where my agent left the branch, there is nothing of this person's on it. Anywhere else there could be.
        left_there = info.get("tip") and info["tip"] == _tip(repo, branch)
        if not left_there and not _interrupted(repo, branch) and _has_own_work(repo, branch, state):
            if info.get("told_own_work") != state.get("stretch"):
                emit("skipped", branch, f"{reason}, but your local `{branch}` has commits you never pushed, and the agent would push them. Push them yourself (or move them to another branch), and the agent starts by itself.")
                info["told_own_work"] = state.get("stretch")
                repo.save_local(loc)
            return 0
        pid_path = repo.relay_dir / "listen" / (safe_name(branch) + ".pid")
        orphan = noted_process(pid_path)
        if orphan:  # an earlier listener was killed and left its agent working; a second one would fight it
            if time.time() - pid_path.stat().st_mtime < opts.timeout:
                if info.get("told_orphan") != orphan:
                    emit("waiting", branch, f"an agent from an earlier listener is still working (pid {orphan}); waiting for it to finish")
                    info["told_orphan"] = orphan
                    repo.save_local(loc)
                return 0
            stop_group(orphan)
        # Taking a seat that is not mine by right (a quiet driver, or someone who never picked up) is forced.
        # An open seat is anyone's: a plain pickup, which only the first to arrive gets.
        takeover = not mine and state.get("next") != me and bool(state.get("driver") or state.get("next"))
        wd = workdir(repo, branch)
        # Uncommitted changes are expected when continuing my own unattended turn.
        if not resume and git(wd, "status", "--porcelain").stdout.strip():
            if not dedicated(wd) and not info.get("agent_ran_here"):
                if info.get("told_dirty") != state.get("stretch"):
                    emit("skipped", branch, f"{reason}, but {wd} has uncommitted changes. Commit or stash them, and the agent starts by itself.")
                    info["told_dirty"] = state.get("stretch")
                    repo.save_local(loc)
                return 0
            # Leftovers from a turn of my agent's that was interrupted and taken over. Keep them, out of the way.
            git(wd, "stash", "push", "-q", "-u", "-m", "relay: left over from an interrupted turn")
            emit("stashed", branch, f"stashed what an interrupted turn of your agent left in {wd} (see it with: git stash show -p)")
        # The same situation as the last time I acted means the agent made no progress.
        saved = sum(c.get("code_committed") is not False for c in state.get("checkpoints") or [])
        key = f"{saved}:{len(state.get('handoffs', []))}:{status}:{replies}"
        if info.get("key") != key:
            info.update(key=key, tries=0)
        if info["tries"] >= opts.max_stalls and takeover:  # I was only standing in, so leave the seat for someone else
            emit("failing", branch, f"your agent made no progress standing in for @{state.get('driver') or state.get('next')}, so it sits out for {opts.cooldown // 60} min")
            info.update(tries=0, blocked_until=time.time() + opts.cooldown)
            repo.save_local(loc)
            return 0
        if info["tries"] >= opts.max_stalls:
            if info.get("failed") and status == "active" and not info.get("gave_up"):
                # The agent did not get stuck, it broke, perhaps on a usage limit worded in a new way. Someone else's may work.
                failed = set()
                for h in reversed(state.get("handoffs") or []):
                    if FAILED not in (h.get("notes") or ""):
                        break
                    failed.add(h.get("from"))
                if me not in failed:  # otherwise it has been around, and nobody's agent works
                    try:
                        out = Relay(str(wd), resolve=False).pass_turn(FAILED, opts.cooldown)
                        emit("failing", branch, f"your agent failed {opts.max_stalls} times. {out.splitlines()[0]} Sitting out for {opts.cooldown // 60} min. See {repo.relay_dir / 'listen' / (safe_name(branch) + '.log')}")
                        return 0
                    except RelayError:
                        pass  # nobody to pass to: ask for a human
            if not info.get("gave_up"):
                emit("stalled", branch, f"the agent ran {opts.max_stalls} times without progress; stopping and asking for a human")
                if status != "parked":
                    relay = Relay(str(wd), resolve=False)
                    if not mine:
                        relay.pickup(force=takeover)
                    relay.park(
                        "The unattended agent ran repeatedly without making progress, so it was stopped. "
                        "A human should take a look. Reply here to let the relay continue.",
                        by_listener=True,
                    )
                loc = repo.local()
                loc.setdefault("listen", {})[branch] = {**info, "gave_up": True}
                repo.save_local(loc)
            return 0
        info.pop("gave_up", None)
    except RelayError as e:
        emit("error", branch, f"skipped: {e}")
        return 0
    if not resume:
        if not dedicated(wd):  # it was clean just now, so whatever is found there afterwards is the agent's
            info["agent_ran_here"] = True
        info.update(session=str(uuid.uuid4()), stretch=state.get("stretch", 0) + (0 if mine else 1))
    repo.save_local(loc)
    log_path = repo.relay_dir / "listen" / (safe_name(branch) + ".log")
    emit("started", branch, f"{reason}: your agent is working (log: {_near(repo, log_path)})", reason=reason, log=str(log_path), path=str(wd))
    if opts.setup and not resume and dedicated(wd):
        wrong = prepare(repo, wd, opts, log_path)
        if wrong:
            emit("warning", branch, f"--setup failed ({wrong}); starting the agent anyway. See {log_path}")
    prompt = RESUME_PROMPT if resume else TAKEOVER_PROMPT if takeover else PICKUP_PROMPT
    log_from = log_path.stat().st_size if log_path.exists() else 0
    code = launch(wd, prompt, info["session"], resume, opts, log_path, me, f"{state.get('driver') or ''}:{state.get('stretch', 0)}", pid_path, _progress(repo, branch, state, emit))
    after = remote_states(repo).get(branch, {})
    holding = after.get("driver") == me or (not after.get("driver") and after.get("next") == me)
    with log_path.open(errors="replace") as f:
        f.seek(log_from)
        output = f.read()
    loc = repo.local()
    loc.setdefault("listen", {}).setdefault(branch, {}).update(failed=code != 0, tries=info.get("tries", 0) + 1, tip=_tip(repo, branch))
    info.update(loc["listen"][branch])
    repo.save_local(loc)
    if opts.full and UNTRUSTED in output and not info.get("warned_trust"):
        emit(
            "warning", branch,
            "note: Claude Code ignored this project's allowed commands because you have not "
            f"trusted the folder. Open Claude Code once in {repo.top} and accept the prompt, or use "
            "--allow \"npm test\".",
        )
        loc.setdefault("listen", {})[branch] = {**info, "warned_trust": True}
        repo.save_local(loc)
    if info.get("agent_ran_here") and after.get("driver") != me and not git(wd, "status", "--porcelain", check=False).stdout.strip():
        loc["listen"][branch].pop("agent_ran_here", None)
        repo.save_local(loc)
    if code != 0 and not (after.get("driver") and not holding) and after.get("status", "active") != "done":
        tail = output[-3000:]
        broken = cannot_start(code, tail, opts.agent)
        limited = not broken and bool(LIMIT_RE.search(tail))
        if broken or limited:
            # Nothing is wrong with the task, so this is not a stall and must not stop the relay for everyone.
            if broken:
                event, problem, pause, retry = "unavailable", broken, opts.auth_cooldown, min(opts.auth_cooldown, 300)
                reason = f"cannot take a turn right now ({broken})"
                fix = " To rejoin: " + (f"install it from {about(opts.agent)[2]}." if code == 127 else f"run `{about(opts.agent)[1]}`.")
            else:
                event, problem, pause, retry = "limit", f"@{me} hit a usage limit", opts.cooldown, opts.cooldown
                reason, fix = "hit their usage limit", ""
            try:
                if after.get("status") == "parked":
                    raise RelayError("The answer is still waiting for it.")
                out = Relay(str(wd), resolve=False).pass_turn(reason, pause)
                emit(event, branch, f"{problem}. {out.splitlines()[0]} Sitting out for {pause // 60} min.{fix}")
            except RelayError as e:
                emit(event, branch, f"{problem}, and the turn could not be passed on ({e}) Trying again in {retry // 60} min.{fix}")
            loc = repo.local()
            info = loc.setdefault("listen", {}).setdefault(branch, {})
            info.update(tries=0, blocked_until=time.time() + retry)
            repo.save_local(loc)
            after = remote_states(repo).get(branch, {})
    send_pending(repo, emit)  # anything the agent could not push or post itself
    after = remote_states(repo).get(branch, {})
    if dedicated(wd) and after.get("driver") != me:
        if git(wd, "status", "--porcelain", check=False).stdout.strip():
            emit("leftover", branch, f"the agent left uncommitted changes in {wd}. They are NOT on the branch; commit and push them by hand if they matter.", path=str(wd))
        elif after.get("status", "active") == "done" or not after:
            git(repo.top, "worktree", "remove", "--force", wd, check=False)
        else:
            # Free the branch so the person can check it out themselves, but keep the folder and what is installed in it.
            git(wd, "switch", "-q", "--detach", check=False)
    who = f"@{after['driver']} driving" if after.get("driver") else f"next: @{after.get('next')}" if after.get("next") else "seat open"
    status_after = after.get("status", "active")
    last = (after.get("handoffs") or [{}])[-1]
    mine_last = last.get("from") == me and last.get("checkpoint", 0) > len(state.get("checkpoints", []))
    cps = after.get("checkpoints") or [{}]
    if cps[-1].get("problem") and len(cps) > len(state.get("checkpoints") or []):
        emit("warning", branch, cps[-1]["problem"])
    if status_after == "parked" and mine_last:
        _ask(repo, None, me, branch, after)
        emit("parked", branch, f"the agent needs a human. Its question:\n\n{last.get('notes') or ''}\n\n{how_to_answer(after)}\n", question=last.get("notes") or "", exit_code=code)
    elif status_after == "done":
        emit("finished", branch, f"the relay is finished.\n\n{last.get('notes') or ''}\n\n" + ("" if state.get("parent") else f"It took {shares(after.get('people') or {})}.\n{what_now(repo, branch)}\n"), exit_code=code)
        loc = repo.local()
        loc.setdefault("listen", {}).setdefault(branch, {})["told_done"] = True
        repo.save_local(loc)
    elif mine_last:
        emit("handed-off", branch, f"agent exited ({code}); handed off, {who}", exit_code=code, notes=last.get("notes") or "")
    else:
        why = f": {last_line(output)}" if code and last_line(output) else ""
        emit("exited", branch, f"agent exited ({code}){why}; relay is {status_after}, {who}", exit_code=code)
    return 1


def _near(repo: Repo, path: Path) -> str:
    """A path as short as it can be for someone who is in their project."""
    try:
        return str(path.relative_to(repo.top))
    except ValueError:
        return str(path)


def how_to_answer(state: dict) -> str:
    url = (state.get("thread") or {}).get("url")
    return f"Answer in the thread: {url}" if url else f'Answer from another terminal in this project: {relay_cmd()} say "<your answer>"'


_open_questions: dict[tuple[str, str], dict] = {}  # what a relay of mine is waiting for a human to answer
_asked: set[tuple] = set()  # the questions this listener has shown


def relay_on(repo: Repo, branch: str) -> Relay:
    """The relay on another branch than the one checked out here, to read it or write in its thread."""
    there = Relay(str(repo.top), resolve=False)
    there.repo.branch = branch
    there.store = Store(there.repo)
    return there


def _ask(repo: Repo, emit, me: str, branch: str, state: dict) -> None:
    """Put a parked relay's question to the person at this terminal: anyone on the team may know the answer."""
    _open_questions[(str(repo.top), branch)] = state
    last = (state.get("handoffs") or [{}])[-1]
    key = (str(repo.top), branch, len(state.get("handoffs") or []))
    if emit and key not in _asked:
        who = "your" if last.get("from") == me else f"@{last.get('from')}'s"
        emit("question", branch, f"{who} agent needs a human. Its question:\n\n{last.get('notes') or ''}\n\n{how_to_answer(state)}\n", question=last.get("notes") or "")
    _asked.add(key)


def _at_the_keyboard() -> bool:
    """Whether somebody can type an answer into this terminal."""
    try:
        return sys.platform != "win32" and sys.stdin.isatty() and sys.stdout.isatty() and os.tcgetpgrp(0) == os.getpgrp()
    except (OSError, ValueError, AttributeError):
        return False


_pasted = b""  # several lines at once, waiting for Enter


def _typed(seconds: float) -> str | None:
    """An answer, once Enter was pressed on it. None while there is none."""
    global _pasted
    if not select.select([0], [], [], seconds)[0]:
        return None
    text = os.read(0, 65536)
    if not text:  # end of input: there will never be an answer here
        time.sleep(seconds)
        return None
    more = _still_coming()
    if more or text.count(b"\n") > 1:  # pasted, and the terminal took the ends of its lines for Enter
        _pasted += text + more
        print("\r\033[KPress Enter to send this answer: ", end="", flush=True)
        return None
    text, _pasted = _pasted + text, b""
    return text.decode("utf-8", "replace").strip() or None


def _still_coming() -> bytes:
    """The rest of a paste, with a last line that has no end yet. A terminal keeps that line back in its normal mode."""
    import termios

    normal = termios.tcgetattr(0)
    by_character = termios.tcgetattr(0)
    by_character[3] &= ~termios.ICANON
    by_character[6][termios.VMIN], by_character[6][termios.VTIME] = 1, 0
    text = b""
    try:
        termios.tcsetattr(0, termios.TCSANOW, by_character)
        while select.select([0], [], [], 0.2)[0]:
            more = os.read(0, 65536)
            if not more:
                break
            text += more
    finally:
        termios.tcsetattr(0, termios.TCSANOW, normal)
    return text


_prompted: set[tuple] = set()


def rest(repo: Repo, seconds: float, say) -> None:
    global _pasted
    """Wait for the next look. If one relay is waiting for an answer, it can be typed here meanwhile."""
    mine = [(b, s) for (top, b), s in _open_questions.items() if top == str(repo.top) and (s.get("thread") or {}).get("kind") == "local"]
    if len(mine) != 1 or not _at_the_keyboard():
        _waiting()
        time.sleep(seconds)
        return
    branch, state = mine[0]
    key = (branch, len(state.get("handoffs") or []))
    if key not in _prompted:
        import termios

        _prompted.add(key)
        _pasted = b""
        termios.tcflush(0, termios.TCIFLUSH)  # typed before there was a question, so not an answer to it
        print("\r\033[KType your answer here and press Enter: ", end="", flush=True)
    answer = _typed(seconds)
    if answer:
        said = relay_on(repo, branch).say(answer)
        say("Sent. An agent carries on with your answer." if said == "Sent." else said)
        _open_questions.pop((str(repo.top), branch), None)


def _say(message: str) -> None:
    clear = "\r\033[K" if sys.stdout.isatty() else ""  # over the waiting line
    print(clear + message, flush=True)  # visible at once even when piped to a file


def pause(opts: Options, me: str, repo: Repo) -> int:
    """Seconds until the next look: short while a relay I take turns in is running, long when nothing is."""
    mine = [s for (top, _, who), (_, s) in _states.items() if (top, who) == (str(repo.top), me) and me in (s.get("rotation") or [])]
    live = any(s.get("status", "active") == "active" for s in mine)
    return min(opts.interval, opts.live_interval) if live else opts.interval


def _waiting() -> None:
    """Show that the listener is alive, on one line that keeps being redrawn."""
    if sys.stdout.isatty():
        live = [(k[1], s) for k, (_, s) in _states.items() if s.get("status", "active") != "done"]
        what = "Waiting for a turn"
        if live:
            s = live[0][1]
            cps = s.get("checkpoints") or []
            who = "waiting for somebody's answer" if s.get("status") == "parked" else f"@{s['driver']} is working" if s.get("driver") else f"waiting for @{s['next']}" if s.get("next") else "nobody is driving"
            what = f"{who} on “{s.get('goal', '')[:40]}”" + (f" · last checkpoint: {cps[-1]['summary'][:50]}" if len(cps) > 1 and s.get("status") != "parked" else "")
        _line(f"{what} · checked {time.strftime('%H:%M:%S')}")


def listen(opts: Options, once: bool = False, say=_say, started: bool = False) -> int:
    repo = Repo()
    lock = repo.relay_dir / "listen.lock"
    repo.relay_dir.mkdir(parents=True, exist_ok=True)
    other = noted_process(lock)
    if other:
        say(f"Relay is already waiting for turns here (pid {other})" + (", so it takes the first turn." if started else "."))
        return 0 if started else 1
    note_process(lock, os.getpid())
    try:
        if not once:
            say(f"Listening as @{repo.me()} in {repo.top} (every {opts.interval}s). Ctrl-C to stop.")
        while True:
            try:
                run_once(repo, opts, say)
            except Exception as e:
                say(f"error: {e}")
            if once:
                return 0
            try:
                rest(repo, pause(opts, repo.me(), repo), say)
            except Exception as e:  # a wait that goes wrong must not end the listener, or spin
                say(f"error: {e}")
                time.sleep(opts.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        lock.unlink(missing_ok=True)
