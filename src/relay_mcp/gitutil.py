"""Thin subprocess helpers."""

from __future__ import annotations

import os
import re
import signal
import site
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class RelayError(Exception):
    """An error whose message is safe and useful to show to the agent."""


SOURCE = "git+https://github.com/odahleh/relay"


def relay_cmd() -> str:
    """How this person types relay: started with uvx, there is no `relay` command to tell them to run."""
    return f"uvx --from {SOURCE} relay" if re.search(r"[/\\](?:archive|environments|builds)-v\d", sys.prefix) else "relay"


# How relay starts itself in a folder whose files other people wrote. `python -m relay_mcp.cli` would look for
# `relay_mcp` (and `json`, and everything else) in that folder first, and run what it finds. -I makes Python ignore
# the folder and PYTHONPATH, where an empty entry means "this folder". It also makes it ignore what was installed with
# `pip install --user`, so relay names the places it was itself loaded from, right after Python's own library.
_FROM = [str(Path(__file__).resolve().parent.parent), *([site.getusersitepackages()] if site.ENABLE_USER_SITE else [])]
SELF = [sys.executable, "-I", "-c", (
    "import sys; n = next((i for i, p in enumerate(sys.path) if p.endswith(('site-packages', 'dist-packages'))), len(sys.path)); "
    f"sys.path[n:n] = {_FROM!r}; from relay_mcp.cli import main; sys.exit(main())"
)]


def plain(text: str) -> str:
    """Text from the shared log, safe to print: without what could move the cursor, set the clipboard or reorder the line."""
    text = re.sub(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b(?:[\]PX^_][^\x07\x1b]*(?:\x07|\x1b\\)?)", "", text)
    return re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", text)


def run(args, cwd, check=True, input=None, env=None):
    try:
        p = subprocess.run(
            [str(a) for a in args], cwd=str(cwd), input=input, capture_output=True, text=True, errors="replace",
            env={**os.environ, "LANGUAGE": "en", **(env or {})},  # relay reads what git says, so git must say it in English
        )
    except FileNotFoundError:
        raise RelayError(f"`{args[0]}` is not installed or not on PATH.")
    if check and p.returncode != 0:
        shown = " ".join(str(a) for a in args if not str(a).startswith("core.") and a != "-c")[:80]
        raise RelayError(f"`{shown}` failed: {(p.stderr or p.stdout).strip()[:600]}")
    return p


_OWN_WORK = ["-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false"]


def git(cwd, *args, check=True, input=None):
    """git without the repository's hooks, for what relay does by itself. With a relative core.hooksPath (husky sets
    one) git takes the hooks from the branch that is checked out, and anyone who can push could have put them there."""
    return run(["git", *_OWN_WORK, *args], cwd, check=check, input=input)


_no_attributes: dict[str, str] = {}


def git_log(cwd, *args, check=True, input=None):
    """git for the folder that holds the shared log. Everything in there was written by relay, or by somebody who
    pretends to be: no symbolic links, and no .gitattributes that name a filter or a merge driver to run."""
    if "tree" not in _no_attributes:
        _no_attributes["tree"] = run(["git", "hash-object", "-t", "tree", "--stdin"], cwd, check=False, input="").stdout.strip()
    env = {"GIT_ATTR_SOURCE": _no_attributes["tree"]} if _no_attributes["tree"] else None
    return run(["git", *_OWN_WORK, "-c", "core.symlinks=false", "-c", f"core.attributesFile={os.devnull}", *args], cwd, check=check, input=input, env=env)


def git_with_hooks(cwd, *args, check=True):
    """git for committing and pushing the person's code, where their own hooks have a say. In an unattended turn, hooks
    that would come out of the branch itself do not: whoever can push to it could have changed them."""
    if _nobody_there or (os.environ.get("RELAY_UNATTENDED") and not os.environ.get("RELAY_FULL")):
        if _hooks_from_branch(cwd):
            if args[0] == "push" and _uses_lfs(cwd):  # git-lfs uploads the large files from a hook
                git(cwd, "lfs", "push", "origin", "HEAD", check=False)
            return git(cwd, *args, check=check)
    return run(["git", "-c", "core.fsmonitor=false", *args], cwd, check=check)


_nobody_there = False


@contextmanager
def unattended(full: bool):
    """What the listener does by itself follows the same rule about hooks as the agent it starts."""
    global _nobody_there
    before, _nobody_there = _nobody_there, not full
    try:
        yield
    finally:
        _nobody_there = before


def _hooks_from_branch(cwd) -> bool:
    """Whether git would run hooks that are files of the checked-out branch, by whatever path or link it gets to them."""
    top = os.path.realpath(run(["git", "rev-parse", "--show-toplevel"], cwd).stdout.strip())
    hooks = os.path.join(str(cwd), run(["git", "rev-parse", "--git-path", "hooks"], cwd).stdout.strip())
    own = os.path.join(top, ".git") + os.sep

    def inside(path: str) -> bool:
        real = os.path.realpath(path) + os.sep
        return real.startswith(top + os.sep) and not real.startswith(own)

    try:
        return inside(hooks) or any(inside(os.path.join(hooks, name)) for name in os.listdir(hooks))
    except OSError:
        return inside(hooks)


def _uses_lfs(cwd) -> bool:
    try:
        path = Path(cwd) / ".gitattributes"
        if path.is_symlink() or not path.is_file():  # a link could lead to something that never ends
            return False
        return "filter=lfs" in path.read_text(errors="replace") and bool(git_config(cwd, "filter.lfs.process"))
    except OSError:
        return False


def git_config(cwd, key: str) -> str:
    return run(["git", "config", "--get", key], cwd, check=False).stdout.strip()


_locks: dict[str, list] = {}  # path -> [open file, how many times this process holds it]


@contextmanager
def locked(path, wait: float = 60):
    """One relay command at a time per clone. Released by the system if the process dies."""
    key = str(path)
    if key in _locks:
        _locks[key][1] += 1
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        f = path.open("w")
        try:
            import fcntl

            end = time.time() + wait
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.time() > end:
                        f.close()
                        raise RelayError("another relay command is still running in this clone. Try again in a moment.") from None
                    time.sleep(0.05)
        except ImportError:  # Windows
            pass
        _locks[key] = [f, 1]
    try:
        yield
    finally:
        _locks[key][1] -= 1
        if not _locks[key][1]:
            _locks.pop(key)[0].close()


def _started(pid: int) -> str:
    """When a process started, so a recycled process id is not mistaken for ours. "" if it is gone."""
    try:
        return run(["ps", "-o", "lstart=", "-p", str(pid)], ".", check=False).stdout.strip()
    except RelayError:
        return ""


def note_process(path, pid: int) -> None:
    path.write_text(f"{pid}\n{_started(pid)}")


def noted_process(path) -> int:
    """The process id noted in this file if that same process is still running, else 0."""
    try:
        pid, _, started = path.read_text().partition("\n")
        pid = int(pid)
        os.kill(pid, 0)
    except (OSError, ValueError):
        return 0
    return pid if not started.strip() or _started(pid) == started.strip() else 0


def stop_group(pid: int) -> None:
    """Stop an agent and everything it started: many are launched through a wrapper that would die alone."""
    try:
        if os.getpgid(pid) != pid:
            os.kill(pid, signal.SIGTERM)
            return
        os.killpg(pid, signal.SIGTERM)
        for _ in range(30):
            time.sleep(0.1)
            os.killpg(pid, 0)
        os.killpg(pid, signal.SIGKILL)
    except (OSError, AttributeError):  # already gone, or Windows, where the caller stops the process itself
        pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_ts(ts: str) -> datetime:
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return datetime.fromtimestamp(0, timezone.utc)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
