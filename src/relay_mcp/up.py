"""`relay up`: check this machine, connect Claude Code or Codex, and say what to do next."""

from __future__ import annotations

import json
import os
import shlex

from .gitutil import SOURCE, RelayError, git, plain, relay_cmd, run
from .listen import AGENTS, about, how_to_answer, remote_states
from .store import Repo, _has


def _signed_in(agent: str, top) -> bool | None:
    """None when it does not say (an older version, or another provider)."""
    if agent == "codex":
        return bool(os.environ.get("CODEX_API_KEY")) or run(["codex", "login", "status"], top, check=False).returncode == 0
    p = run(["claude", "auth", "status"], top, check=False)
    try:
        return bool(json.loads(p.stdout)["loggedIn"])
    except (ValueError, KeyError, TypeError):
        return None


def _add_tools(agent: str, top) -> str:
    """Give this agent relay's tools. Returns what went wrong, or ""."""
    env = ["--env", "RELAY_AGENT=codex"] if agent == "codex" else []
    p = run([agent, "mcp", "add", "relay", *env, "--", "uvx", "--from", SOURCE, "relay", "mcp"], top, check=False)
    return (p.stderr or p.stdout).strip()[:300] or "no details" if p.returncode else ""


def project_commands(top) -> tuple[str, str]:
    """What installs and tests this project, going by its files: (install, test), either may be ""."""
    has = lambda name: (top / name).exists()  # noqa: E731
    if has("package.json"):
        try:
            tests = "test" in (json.loads((top / "package.json").read_text()).get("scripts") or {})
        except (ValueError, AttributeError, OSError):
            tests = False
        for lock, tool, install in (("pnpm-lock.yaml", "pnpm", "pnpm install"), ("yarn.lock", "yarn", "yarn install"), ("bun.lock", "bun", "bun install"), ("package-lock.json", "npm", "npm ci")):
            if has(lock):
                return install, f"{tool} test" if tests else ""
        return "npm install", "npm test" if tests else ""
    if has("uv.lock"):
        return "", "uv run pytest"
    for name, test in (("Cargo.toml", "cargo test"), ("go.mod", "go test"), ("Makefile", "make test"), ("pyproject.toml", "pytest")):
        if has(name):
            return "", test
    return "", ""


def setup(say=print, agent: str | None = None, starting: bool = False, allow=(), prepare: str = "") -> str:
    """Print one line per check. Returns the agent that will take turns, or "" when something has to be fixed first."""

    def ok(label: str, text: str) -> None:
        say(f"✓ {label:<8}{text}")

    def stop(label: str, text: str, fix: str) -> str:
        say(f"✗ {label:<8}{text}\n  Fix: {fix}\n  Then run `{relay_cmd()} up` again.")
        return ""

    try:
        repo = Repo()
    except RelayError:
        return stop("repo", "this folder is not a git repository", "cd into your project")
    if not repo.head():
        return stop("repo", "no commits yet", 'git add -A && git commit -m "First commit"')
    if not repo.has_remote:
        others = git(repo.top, "remote").stdout.split()
        return stop("repo", "no `origin` remote, and that is how relay reaches your teammates", f"git remote rename {others[0]} origin" if others else "git remote add origin <url>")
    p = git(repo.top, "ls-remote", "-q", "--heads", "origin", check=False)
    if p.returncode != 0:
        why = (p.stderr.strip().splitlines() or ["no details"])[0][:200]
        return stop("repo", f"cannot reach `origin`: {why}", "check your connection and your access to the repository")
    if not p.stdout.strip():
        return stop("repo", "`origin` is empty, so a teammate's clone would be too", "git push -u origin HEAD")
    if git(repo.top, "var", "GIT_COMMITTER_IDENT", check=False).returncode != 0:
        return stop("repo", "git does not know who you are, so it cannot commit", 'git config --global user.name "Your Name" && git config --global user.email you@example.com')
    p = git(repo.top, "push", "--dry-run", "--no-verify", "-q", "origin", "HEAD:refs/heads/relay-access-check", check=False)
    if p.returncode != 0:
        why = (p.stderr.strip().splitlines() or ["no details"])[0][:200]
        return stop("repo", f"you cannot push to `origin`: {why}", "ask for write access, or use a repository or fork of your own")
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

    installed = [a for a in AGENTS if _has(a)]
    ready = [a for a in installed if _signed_in(a, repo.top) is not False]
    agent = agent or (ready or installed or ["claude"])[0]
    name, login_cmd, site = about(agent)
    custom = agent not in AGENTS
    if custom:
        if not _has(shlex.split(agent)[0]):
            return stop("agent", f"{name} is not installed, or not on PATH", "check the --agent command")
    elif agent not in installed:
        either = "neither Claude Code nor Codex is installed" if not installed else f"{name} is not installed"
        return stop("agent", either, f"see {site}")
    elif agent not in ready:
        return stop("agent", f"{name} is not logged in", login_cmd)
    loc = repo.local()
    for info in loc.get("listen", {}).values():
        info.pop("blocked_until", None)  # it can start again, so do not wait out an earlier failure
    repo.save_local(loc)
    ok("agent", f"{name} takes your turns" + (f" (or use --agent {next(a for a in ready if a != agent)})" if len(ready) > 1 and not custom else ""))

    for a in ready:  # so a relay can be started from any of them
        if run([a, "mcp", "get", "relay"], repo.top, check=False).returncode == 0:
            ok("tools", f"{AGENTS[a][0]} already has relay")
            continue
        why = _add_tools(a, repo.top)
        if why and a == agent:
            env = "--env RELAY_AGENT=codex " if a == "codex" else ""
            return stop("tools", f"could not add relay to {AGENTS[a][0]}: {why}", f"{a} mcp add relay {env}-- uvx --from {SOURCE} relay mcp")
        if not why:
            ok("tools", f"added relay to {AGENTS[a][0]}" + (", for you, in this project" if a == "claude" else ""))

    if agent == "claude":  # the one thing people find out too late
        install, test = project_commands(repo.top)
        if allow:
            ok("may", "edit files, and run " + ", ".join(allow))
        else:
            tip = (f'--setup "{install}" ' if install and not prepare else "") + f'--allow "{test or "<command>"}"'
            ok("may", f"edit files, but not run your tests. To let it: {relay_cmd()} up {tip}")

    live = {b: s for b, s in remote_states(repo).items() if s.get("status", "active") != "done"}
    say("")
    tell, say = say, lambda text: tell(plain(text))  # what follows quotes the shared log
    for branch, state in sorted(live.items()):
        if state.get("status") == "parked":
            notes = ((state.get("handoffs") or [{}])[-1].get("notes") or "").strip()
            say(f"Waiting for an answer: {state.get('goal', '')[:80]} ({branch})\n\n{notes}\n\n{how_to_answer(state)}\n")
            continue
        listening = repo.local().get("listen", {}).get(branch, {}).get("session")
        if state.get("driver") == me and state.get("driver_session") != (listening or ""):
            say(f"You are driving this in another session: {state.get('goal', '')[:80]} ({branch})\n  To continue it here instead: {relay_cmd()} pass")
            continue
        who = f"@{state['driver']} is driving" if state.get("driver") else f"waiting for @{state['next']}" if state.get("next") else "nobody is driving"
        say(f"Running now: {state.get('goal', '')[:80]} ({branch}, {who})")
    if not live and not starting:
        how = f"open {agent} in this project and say:\n\n  Start a relay: <what you want done>\n\nor " if not custom else ""
        say(f'Ready. To start a relay, {how}run:\n\n  {relay_cmd()} up "<what you want done>"\n')
    if not starting:
        say("Leave this running and turns come to you.")
    return agent
