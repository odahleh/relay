"""Thin subprocess helpers."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone


class RelayError(Exception):
    """An error whose message is safe and useful to show to the agent."""


SOURCE = "git+https://github.com/odahleh/relay"


def relay_cmd() -> str:
    """How this person types relay: started with uvx, there is no `relay` command to tell them to run."""
    return f"uvx --from {SOURCE} relay" if re.search(r"[/\\](?:archive|environments|builds)-v\d", sys.prefix) else "relay"


# How relay starts itself in a folder whose files other people wrote. `python -m relay_mcp.cli` would look for
# `relay_mcp` (and `json`, and everything else) in that folder first, and run what it finds.
_ENTRY = (
    "import sys, os; here, own = os.path.realpath('.') + os.sep, os.path.realpath(sys.prefix) + os.sep; "
    "sys.path[:] = [p for p in sys.path if p and not ((os.path.realpath(p) + os.sep).startswith(here) and not (os.path.realpath(p) + os.sep).startswith(own))]; "
    "from relay_mcp.cli import main; sys.exit(main())"
)
SELF = [sys.executable, "-c", _ENTRY]


def plain(text: str) -> str:
    """Text from the shared log, safe to print: without what could move the cursor, set the clipboard or reorder the line."""
    text = re.sub(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b(?:[\]PX^_][^\x07\x1b]*(?:\x07|\x1b\\)?)", "", text)
    return re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", text)


def run(args, cwd, check=True, input=None):
    try:
        p = subprocess.run(
            [str(a) for a in args], cwd=str(cwd), input=input, capture_output=True, text=True, errors="replace",
            env={**os.environ, "LANGUAGE": "en"},  # relay reads what git says, so git must say it in English
        )
    except FileNotFoundError:
        raise RelayError(f"`{args[0]}` is not installed or not on PATH.")
    if check and p.returncode != 0:
        shown = " ".join(str(a) for a in args if not str(a).startswith("core.hooksPath=") and a != "-c")[:80]
        raise RelayError(f"`{shown}` failed: {(p.stderr or p.stdout).strip()[:600]}")
    return p


def git(cwd, *args, check=True, input=None):
    return run(["git", *args], cwd, check=check, input=input)


def git_alone(cwd, *args, check=True, input=None):
    """git without the repository's hooks, for what relay does by itself. With a relative core.hooksPath (husky sets
    one) git takes the hooks from the branch it is checking out, and anyone who can push could have put them there."""
    return run(["git", "-c", f"core.hooksPath={os.devnull}", *args], cwd, check=check, input=input)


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
