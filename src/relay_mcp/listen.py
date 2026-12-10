"""Hands-free pickup: `relay listen`.

A small loop each person runs on their own machine. It watches the relay logs on
the remote; when a relay is waiting for this person, it starts a headless agent
on this person's own account to pick up and continue. Nobody has to say go.

It never touches a working copy with uncommitted changes, and it runs the agent
with the permissions you give it (by default: edit files and use relay tools,
plus whatever your own Claude Code settings already allow).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .core import Relay
from .gitutil import RelayError, git, now_iso, parse_ts
from .store import Repo, safe_name

PICKUP_PROMPT = (
    "You are picking up a relay task autonomously; no human is watching this session. "
    "Call the relay pickup tool, read what it returns, and continue the task. Checkpoint after each "
    "meaningful step. Always finish by calling the relay end tool exactly once, then stop: "
    "outcome='handoff' with notes for the next agent when a relay tool says QUANTUM REACHED or "
    "OVER BUDGET; outcome='finished' with a summary if the goal is fully met; outcome='needs_human' "
    "with the question if you cannot proceed without a human decision."
)
TAKEOVER_PROMPT = PICKUP_PROMPT.replace(
    "Call the relay pickup tool,",
    "The person whose turn it was is not responding, so call the relay pickup tool with force=true; you "
    "continue from the last checkpoint, and anything done after it is lost. Then",
)
UNTRUSTED = "this workspace has not been trusted"
# What an agent prints when the account has no usage left. Only checked on a failed run.
LIMIT_RE = re.compile(r"usage limit|rate limit|hit your limit|limit reached|rate_limit_error|out of extra usage", re.I)
RESUME_PROMPT = (
    "You stopped before handing off, and you are still driving this relay with no human watching. "
    "Call the relay pickup tool to see where things stand, then continue the task. Finish by calling "
    "the relay end tool exactly once (outcome handoff, finished or needs_human)."
)
LOG_REF = "refs/remotes/origin/relay-log/"
LOCAL_REF = "refs/heads/relay-log/"


@dataclass
class Options:
    interval: int = 30
    grace: int = 600  # seconds to wait for the assigned person before the next in line steps in
    timeout: int = 7200  # longest a single unattended run may last
    permission_mode: str = "acceptEdits"
    claude_args: list[str] = field(default_factory=list)
    max_stalls: int = 2
    stale: int = 1800  # seconds without a checkpoint before a driver counts as gone
    cooldown: int = 3600  # seconds to sit out after hitting a usage limit


def remote_states(repo: Repo) -> dict[str, dict]:
    """state.json of every relay in this repository, by feature branch."""
    prefix = LOCAL_REF
    if repo.has_remote:
        git(repo.top, "fetch", "-q", "--prune", "origin", "+refs/heads/relay-log/*:refs/remotes/origin/relay-log/*", check=False)
        prefix = LOG_REF
    refs = git(repo.top, "for-each-ref", "--format=%(refname)", prefix, check=False).stdout.split()
    states = {}
    for ref in refs:
        p = git(repo.top, "show", f"{ref}:state.json", check=False)
        if p.returncode != 0:
            continue
        try:
            states[ref[len(prefix):]] = json.loads(p.stdout)
        except ValueError:
            continue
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
    if me not in rot:
        return None
    if not nxt or nxt not in rot:
        return "nobody is assigned"
    distance = (rot.index(me) - rot.index(nxt)) % len(rot)
    waited = now - parse_ts(state.get("handoff_at") or "").timestamp()
    if distance and waited > grace * distance:
        return f"@{nxt} has not picked up for {waited / 60:.0f} min"
    return None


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
    # Outside .git: agents (rightly) refuse to edit files that live under it.
    home = Path(os.environ.get("RELAY_HOME") or Path.home() / ".relay")
    tag = hashlib.sha1(str(repo.common).encode()).hexdigest()[:8]
    path = home / "work" / f"{repo.top.name}-{tag}" / safe_name(branch)
    git(repo.top, "worktree", "prune", check=False)
    if repo.has_remote:
        git(repo.top, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", check=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    if git(repo.top, "show-ref", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode == 0:
        git(repo.top, "worktree", "add", "-q", path, branch)
    else:
        git(repo.top, "worktree", "add", "-q", "-b", branch, path, f"origin/{branch}")
    return path


def dedicated(wd: Path) -> bool:
    """True for a worktree the listener made for itself, as opposed to the person's own checkout."""
    home = Path(os.environ.get("RELAY_HOME") or Path.home() / ".relay")
    return (home / "work").resolve() in wd.resolve().parents


def launch(wd: Path, prompt: str, session_id: str, resume: bool, opts: Options, log_path: Path, me: str) -> int:
    # Do not leak this process's own agent session into the child.
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE") or k == "CLAUDE_CONFIG_DIR"}
    env.update(RELAY_SESSION_ID=session_id, RELAY_REPO=str(wd), RELAY_USER=me, RELAY_UNATTENDED="1")
    custom = os.environ.get("RELAY_AGENT_CMD")
    if custom:
        cmd = shlex.split(custom)
        env["RELAY_PROMPT"] = prompt
    else:
        server = {
            "command": sys.executable, "args": ["-m", "relay_mcp.cli", "mcp"],
            "env": {"RELAY_SESSION_ID": session_id, "RELAY_REPO": str(wd), "RELAY_USER": me, "RELAY_UNATTENDED": "1"},
        }
        cmd = ["claude", "-p", prompt, "--mcp-config", json.dumps({"mcpServers": {"relay": server}})]
        cmd += ["--resume", session_id] if resume else ["--session-id", session_id]
        cmd += ["--permission-mode", opts.permission_mode, "--allowedTools", "mcp__relay"]
        cmd += opts.claude_args
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as log:
        log.write(f"\n=== {now_iso()} {'resume' if resume else 'pickup'} in {wd}\n")
        log.flush()
        try:
            return subprocess.run(cmd, cwd=str(wd), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=opts.timeout).returncode
        except subprocess.TimeoutExpired:
            log.write(f"\n=== stopped after {opts.timeout}s\n")
            return 124
        except FileNotFoundError:
            log.write(f"\n=== `{cmd[0]}` not found\n")
            return 127


def run_once(repo: Repo, opts: Options, say=print) -> int:
    """Look at every relay once; act on those waiting for me. Returns how many runs were started."""
    me = repo.me()
    started = 0
    for branch, state in sorted(remote_states(repo).items()):
        status = state.get("status", "active")
        if status == "done":
            continue
        loc = repo.local()
        info = loc.setdefault("listen", {}).setdefault(branch, {})
        mine = state.get("driver") == me
        try:
            reason, resume = None, False
            if status == "parked":
                if state.get("next") == me and Relay(str(workdir(repo, branch)), resolve=False).has_unread():
                    reason = "a teammate answered the parked question"
            elif mine:
                # Only continue a turn this listener started; never interfere with an interactive session.
                if info.get("session") and info.get("stretch") == state.get("stretch"):
                    reason, resume = "continuing your unattended turn", True
            else:
                reason = my_turn(state, me, time.time(), opts.grace, opts.stale)
            if not reason:
                continue
            # Taking a seat that is not mine by right (a quiet driver, or someone who never picked up) is forced.
            takeover = not mine and status != "parked" and state.get("next") != me
            wd = workdir(repo, branch)
            # Uncommitted changes are expected when continuing my own unattended turn.
            if not resume and git(wd, "status", "--porcelain").stdout.strip():
                if not dedicated(wd):
                    say(f"[{branch}] {reason}, but {wd} has uncommitted changes; leaving it alone")
                    continue
                # Leftovers from a turn of mine that was interrupted and taken over. Keep them, out of the way.
                git(wd, "stash", "push", "-q", "-u", "-m", "relay: left over from an interrupted turn")
                say(f"[{branch}] stashed leftovers from an interrupted turn in {wd}")
            # The same situation as the last time I acted means the agent made no progress.
            key = f"{state.get('stretch')}:{len(state.get('checkpoints', []))}:{status}:{state.get('driver')}"
            info["tries"] = info.get("tries", 0) + 1 if info.get("key") == key else 1
            info["key"] = key
            if info["tries"] > opts.max_stalls:
                if not info.get("gave_up"):
                    say(f"[{branch}] the agent ran {opts.max_stalls} times without progress; stopping and asking for a human")
                    if status != "parked":
                        relay = Relay(str(wd), resolve=False)
                        if not mine:
                            relay.pickup(force=takeover)
                        relay.park(
                            "The unattended agent ran repeatedly without making progress, so it was stopped. "
                            "A human should take a look. Reply here to let the relay continue."
                        )
                    loc = repo.local()
                    loc.setdefault("listen", {})[branch] = {**info, "gave_up": True}
                    repo.save_local(loc)
                continue
            info.pop("gave_up", None)
        except RelayError as e:
            say(f"[{branch}] skipped: {e}")
            continue
        if not resume:
            info.update(session=str(uuid.uuid4()), stretch=state.get("stretch", 0) + (0 if mine else 1))
        repo.save_local(loc)
        log_path = repo.relay_dir / "listen" / (safe_name(branch) + ".log")
        say(f"[{branch}] {reason}: starting an agent as @{me} in {wd} (log: {log_path})")
        prompt = RESUME_PROMPT if resume else TAKEOVER_PROMPT if takeover else PICKUP_PROMPT
        log_from = log_path.stat().st_size if log_path.exists() else 0
        code = launch(wd, prompt, info["session"], resume, opts, log_path, me)
        started += 1
        after = remote_states(repo).get(branch, {})
        holding = after.get("driver") == me or (not after.get("driver") and after.get("next") == me)
        with log_path.open(errors="replace") as f:
            f.seek(log_from)
            output = f.read()
        if UNTRUSTED in output and not info.get("warned_trust"):
            say(
                f"[{branch}] note: Claude Code ignored this project's allowed commands because you have not "
                f"trusted the folder. Open Claude Code once in {repo.top} and accept the prompt, or pass "
                "--claude-args \"--allowedTools '…'\"."
            )
            loc.setdefault("listen", {})[branch] = {**info, "warned_trust": True}
            repo.save_local(loc)
        if code != 0 and holding and after.get("status", "active") == "active":
            tail = output[-3000:]
            if LIMIT_RE.search(tail):
                try:
                    out = Relay(str(wd)).pass_turn("hit their usage limit", opts.cooldown)
                    say(f"[{branch}] @{me} hit a usage limit: {out.splitlines()[0]} Sitting out for {opts.cooldown // 60} min.")
                    after = remote_states(repo).get(branch, {})
                except RelayError as e:
                    say(f"[{branch}] @{me} hit a usage limit, but the turn could not be passed: {e}")
        if dedicated(wd) and after.get("driver") != me and not git(wd, "status", "--porcelain", check=False).stdout.strip():
            # Free the branch so the person can check it out themselves; the next run makes a new one.
            git(repo.top, "worktree", "remove", wd, check=False)
        who = f"@{after['driver']} driving" if after.get("driver") else f"next: @{after.get('next')}" if after.get("next") else "seat open"
        say(f"[{branch}] agent exited ({code}); relay is {after.get('status', 'active')}, {who}")
    return started


def _say(message: str) -> None:
    print(message, flush=True)  # visible at once even when piped to a file


def listen(opts: Options, once: bool = False, say=_say) -> int:
    repo = Repo()
    lock = repo.relay_dir / "listen.lock"
    repo.relay_dir.mkdir(parents=True, exist_ok=True)
    if lock.exists():
        try:
            os.kill(int(lock.read_text()), 0)
            say(f"Another `relay listen` is already running here (pid {lock.read_text().strip()}).")
            return 1
        except (OSError, ValueError):
            pass
    lock.write_text(str(os.getpid()))
    try:
        if not once:
            say(f"Listening as @{repo.me()} in {repo.top} (every {opts.interval}s). Ctrl-C to stop.")
        while True:
            try:
                run_once(repo, opts, say)
            except RelayError as e:
                say(f"error: {e}")
            if once:
                return 0
            time.sleep(opts.interval)
    except KeyboardInterrupt:
        return 0
    finally:
        lock.unlink(missing_ok=True)
