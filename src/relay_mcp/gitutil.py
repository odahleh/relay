"""Thin subprocess helpers."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone


class RelayError(Exception):
    """An error whose message is safe and useful to show to the agent."""


SOURCE = "git+https://github.com/odahleh/relay"


def relay_cmd() -> str:
    """How this person types relay: started with uvx, there is no `relay` command to tell them to run."""
    return f"uvx --from {SOURCE} relay" if re.search(r"[/\\](?:archive|environments|builds)-v\d", sys.prefix) else "relay"


def run(args, cwd, check=True, input=None):
    try:
        p = subprocess.run(
            [str(a) for a in args], cwd=str(cwd), input=input, capture_output=True, text=True, errors="replace"
        )
    except FileNotFoundError:
        raise RelayError(f"`{args[0]}` is not installed or not on PATH.")
    if check and p.returncode != 0:
        shown = " ".join(str(a) for a in args[:5])
        raise RelayError(f"`{shown}` failed: {(p.stderr or p.stdout).strip()[:600]}")
    return p


def git(cwd, *args, check=True, input=None):
    return run(["git", *args], cwd, check=check, input=input)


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
