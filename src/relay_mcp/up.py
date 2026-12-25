"""`relay up`: check this machine, connect Claude Code, and say what to do next."""

from __future__ import annotations

import json
import os

from .gitutil import RelayError, git, run
from .listen import remote_states
from .store import Repo, _has

SOURCE = "git+https://github.com/odahleh/relay"


def _login(top) -> bool | None:
    """Is Claude Code signed in? None when it does not say (an older version, or another provider)."""
    p = run(["claude", "auth", "status"], top, check=False)
    try:
        return bool(json.loads(p.stdout)["loggedIn"])
    except (ValueError, KeyError, TypeError):
        return None


def setup(say=print) -> bool:
    """Print one line per check. False when something has to be fixed first."""

    def ok(label: str, text: str) -> None:
        say(f"✓ {label:<8}{text}")

    def stop(label: str, text: str, fix: str) -> bool:
        say(f"✗ {label:<8}{text}\n  Fix: {fix}\n  Then run `relay up` again.")
        return False

    try:
        repo = Repo()
    except RelayError:
        return stop("repo", "this folder is not a git repository", "cd into your project")
    if not repo.head():
        return stop("repo", "no commits yet", 'git add -A && git commit -m "First commit"')
    if not repo.has_remote:
        return stop("repo", "no `origin` remote, and that is how relay reaches your teammates", "git remote add origin <url>")
    p = git(repo.top, "ls-remote", "-q", "--heads", "origin", check=False)
    if p.returncode != 0:
        why = (p.stderr.strip().splitlines() or ["no details"])[0][:200]
        return stop("repo", f"cannot reach `origin`: {why}", "check your connection and your access to the repository")
    ok("repo", repo.top.name)

    gh = run(["gh", "api", "user", "--jq", ".login"], repo.top, check=False) if _has("gh") else None
    login = gh.stdout.strip() if gh is not None and gh.returncode == 0 else ""
    if login and not os.environ.get("RELAY_USER"):
        loc = repo.local()
        if loc.get("me") != login:  # an earlier guess, from before gh was signed in
            loc["me"] = login
            repo.save_local(loc)
    me = repo.me()
    ok("you", f"@{me}" + ("" if login == me or os.environ.get("RELAY_USER") else "  (from git, not GitHub: run `gh auth login` to use your GitHub name)"))

    if not _has("claude"):
        return stop("claude", "Claude Code is not installed", "see https://claude.com/claude-code")
    if _login(repo.top) is False:
        return stop("claude", "Claude Code is not logged in", "claude auth login")
    loc = repo.local()
    for info in loc.get("listen", {}).values():
        info.pop("blocked_until", None)  # it can start again, so do not wait out an earlier failure
    repo.save_local(loc)
    ok("claude", "ready")

    if run(["claude", "mcp", "get", "relay"], repo.top, check=False).returncode != 0:
        p = run(["claude", "mcp", "add", "relay", "--", "uvx", "--from", SOURCE, "relay", "mcp"], repo.top, check=False)
        if p.returncode != 0:
            why = (p.stderr or p.stdout).strip()[:300]
            return stop("tools", f"could not add relay to Claude Code: {why}", f"claude mcp add relay -- uvx --from {SOURCE} relay mcp")
        ok("tools", "added relay to Claude Code, for you, in this project")
    else:
        ok("tools", "relay is already in Claude Code")

    live = {b: s for b, s in remote_states(repo).items() if s.get("status", "active") != "done"}
    say("")
    for branch, state in sorted(live.items()):
        who = f"@{state['driver']} is driving" if state.get("driver") else f"waiting for @{state['next']}" if state.get("next") else "nobody is driving"
        say(f"Running now: {state.get('goal', '')[:80]} ({branch}, {who})")
    if not live:
        say('Ready. To start a relay, open claude in this project and say:\n\n  Start a relay: <what you want done>\n')
    say("Leave this running and turns come to you.")
    return True
