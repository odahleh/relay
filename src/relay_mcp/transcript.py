"""Session transcripts of the agents relay knows: Claude Code and Codex.

Both write JSONL files locally. This module finds the file of the session that is
calling us and turns it into harness-neutral events plus token usage. The formats
are internal to each agent and can change between versions, so everything here is
defensive: unknown lines are skipped, never fatal.

Claude Code specifics are in this file, Codex specifics in codex.py.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import codex
from .gitutil import parse_ts

# Relative price of each token class, in input-token equivalents, from Anthropic's price list. Used for
# Codex too, so that a turn means about the same thing whoever drives.
WEIGHTS = {"input": 1.0, "cache_write": 1.25, "cache_write_1h": 2.0, "cache_read": 0.1, "output": 5.0}
# Newer models charge less for reading the cache; everything else is the same.
CHEAP_READS = ((re.compile(r"(?:fable|mythos)-5-[1-9]"), 0.025), (re.compile(r"(?:opus|sonnet)-5-[5-9]"), 0.05))


RELAY_COMMAND = re.compile(r"\brelay\S*\s+(?:start|pickup|checkpoint|end|recall)\b")


def config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def find_transcript(repo_top: Path, hinted: str | None = None) -> Path | None:
    """Locate the transcript of the session that is calling us."""
    explicit = os.environ.get("RELAY_TRANSCRIPT")
    if explicit:
        return Path(explicit) if os.path.exists(explicit) else None
    if os.environ.get("RELAY_AGENT") == "codex":  # set where relay's tools are registered with Codex
        return the_caller(codex.rollouts(repo_top))
    if os.environ.get("RELAY_AGENT") != "claude" and not os.environ.get("CLAUDECODE") and not os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return None  # not an agent whose sessions relay can read; whatever is lying around is someone else's
    projects = config_dir() / "projects"
    sid = os.environ.get("RELAY_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID")
    hits = list(projects.glob(f"*/{sid}.jsonl")) if sid else []
    if hits:
        known = max(hits, key=lambda p: p.stat().st_mtime)
        if os.environ.get("RELAY_UNATTENDED"):
            return known
        # /clear starts a new session, but relay's tools keep running with the id of the old one.
        later = [p for p in known.parent.glob("*.jsonl") if p != known and p.stat().st_mtime >= known.stat().st_mtime]
        newest = max(later, key=last_relay_call, default=None)
        return newest if newest and last_relay_call(newest) > last_relay_call(known) else known
    now = time.time()
    if hinted and os.path.exists(hinted) and now - os.path.getmtime(hinted) < 1800:
        return Path(hinted)
    # Fallback: a recent transcript that was working in this repo.
    tops = {json.dumps(str(t), ensure_ascii=False)[1:-1] for t in (repo_top, os.path.realpath(repo_top))}
    needles = [f'"cwd":"{t}{end}' for t in tops for end in ('"', "/", "\\\\")]  # not /x/app-two when asked for /x/app
    recent = []
    for p in projects.glob("*/*.jsonl"):
        try:
            if now - p.stat().st_mtime < 1800 and any(n in _tail(p) for n in needles):
                recent.append(p)
        except OSError:
            continue
    return the_caller(recent)


def _tail(path: Path) -> str:
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - 200_000))
        return f.read().decode("utf-8", "replace")


def last_relay_call(path: Path) -> float:
    """When this session last called relay, 0 if it did not. Agents write a call down before they make it."""
    try:
        lines = _tail(path).splitlines()
    except OSError:
        return 0
    for raw in reversed(lines):
        if "relay" not in raw:
            continue
        try:
            events = normalize(json.loads(raw))
        except (ValueError, AttributeError):
            continue  # the first line of the tail is usually cut
        for ev in events:
            if ev["kind"] == "tool_use" and ("relay" in ev["tool"] or RELAY_COMMAND.search(json.dumps(ev["input"]))):
                return parse_ts(ev["ts"]).timestamp()
    return 0


def the_caller(sessions: list[Path]) -> Path | None:
    """Of several sessions open in this repository, the one calling relay now. None rather than a guess: it gets shared."""
    if len(sessions) < 2:
        return sessions[0] if sessions else None
    latest = max(sessions, key=last_relay_call)
    return latest if last_relay_call(latest) else None


def related_paths(path: Path) -> list[Path]:
    """The transcript plus any subagent transcripts spawned from it."""
    sub = path.with_suffix("") / "subagents"
    return [path, *sorted(sub.rglob("*.jsonl"))] if sub.is_dir() else [path]


def read_new(path: Path, offset: int = 0) -> tuple[list[dict], int]:
    """Parse complete lines after ``offset``; return them and the new offset."""
    try:
        size = path.stat().st_size
        if offset > size:
            offset = 0  # file was rewritten
        with path.open("rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    lines = []
    for raw in data[: end + 1].splitlines():
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict):
            lines.append(obj)
    return lines, offset + end + 1


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            parts.append(block.get("text", ""))
        else:
            parts.append(f"[{block.get('type', 'content')}]")
    return "\n".join(parts)


def normalize(line: dict) -> list[dict]:
    """One transcript line -> zero or more neutral events."""
    kind = line.get("type")
    if kind == "response_item":
        return codex.normalize(line)
    if kind not in ("user", "assistant"):
        return []
    msg = line.get("message")
    if not isinstance(msg, dict):
        return []
    ts = line.get("timestamp", "")
    content = msg.get("content")
    if isinstance(content, str):
        if kind == "user" and line.get("isMeta"):
            return []
        return [{"ts": ts, "kind": kind, "text": content}] if content.strip() else []
    events = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text" and block.get("text", "").strip():
            if kind == "user" and line.get("isMeta"):
                continue
            events.append({"ts": ts, "kind": kind, "text": block["text"]})
        elif btype == "thinking" and block.get("thinking", "").strip():
            events.append({"ts": ts, "kind": "thinking", "text": block["thinking"]})
        elif btype == "tool_use":
            events.append(
                {"ts": ts, "kind": "tool_use", "tool": block.get("name", ""), "id": block.get("id", ""), "input": block.get("input", {})}
            )
        elif btype == "tool_result":
            events.append(
                {"ts": ts, "kind": "tool_result", "id": block.get("tool_use_id", ""), "text": _result_text(block.get("content"))}
            )
    return events


def usage_since(paths: list[Path], since_iso: str | None) -> dict:
    """Token usage of every model call at or after ``since_iso``, deduplicated.

    Claude Code writes one line per content block, each repeating the usage of
    the whole API response, so calls are keyed by message id.
    """
    since = parse_ts(since_iso) if since_iso else None
    calls: dict[str, dict] = {}
    for path in paths:
        lines, _ = read_new(path, 0)
        if lines and lines[0].get("type") == "session_meta":
            for key, ts, usage in codex.usage(lines):
                if not since or parse_ts(ts) >= since:
                    calls[f"{path}:{key}"] = usage
            continue
        for line in lines:
            if line.get("type") != "assistant":
                continue
            msg = line.get("message")
            usage = msg.get("usage") if isinstance(msg, dict) else None
            if not isinstance(usage, dict):
                continue
            if since and parse_ts(line.get("timestamp", "")) < since:
                continue
            calls[msg.get("id") or line.get("uuid") or str(len(calls))] = {**usage, "model": msg.get("model")}
    total = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "calls": len(calls)}
    cost = 0.0
    for u in calls.values():
        total["input"] += int(u.get("input_tokens") or 0)
        total["cache_write"] += int(u.get("cache_creation_input_tokens") or 0)
        total["cache_read"] += int(u.get("cache_read_input_tokens") or 0)
        total["output"] += int(u.get("output_tokens") or 0)
        cost += units(u)
    total["units"] = round(cost)
    return total


def units(u: dict) -> float:
    """One model call as input-token equivalents, at the prices of the model that made it."""
    n = {k: int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")}
    by_ttl = u.get("cache_creation")
    hour = int(by_ttl.get("ephemeral_1h_input_tokens") or 0) if isinstance(by_ttl, dict) else 0
    hour = min(hour, n["cache_creation_input_tokens"])
    read = next((w for pattern, w in CHEAP_READS if pattern.search(str(u.get("model") or ""))), WEIGHTS["cache_read"])
    return (
        n["input_tokens"] * WEIGHTS["input"] + n["output_tokens"] * WEIGHTS["output"] + n["cache_read_input_tokens"] * read
        + hour * WEIGHTS["cache_write_1h"] + (n["cache_creation_input_tokens"] - hour) * WEIGHTS["cache_write"]
    )
