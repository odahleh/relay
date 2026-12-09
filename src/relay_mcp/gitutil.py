"""Thin subprocess helpers."""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone


class RelayError(Exception):
    """An error whose message is safe and useful to show to the agent."""


def run(args, cwd, check=True, input=None):
    try:
        p = subprocess.run(
            [str(a) for a in args], cwd=str(cwd), input=input, capture_output=True, text=True
        )
    except FileNotFoundError:
        raise RelayError(f"`{args[0]}` is not installed or not on PATH.")
    if check and p.returncode != 0:
        shown = " ".join(str(a) for a in args[:5])
        raise RelayError(f"`{shown}` failed: {(p.stderr or p.stdout).strip()[:600]}")
    return p


def git(cwd, *args, check=True, input=None):
    return run(["git", *args], cwd, check=check, input=input)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_ts(ts: str) -> datetime:
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return datetime.fromtimestamp(0, timezone.utc)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
