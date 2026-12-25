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
import time
from pathlib import Path

from . import codex
from .gitutil import parse_ts

# Relative price of each token class, in input-token equivalents. These ratios
# (cache write 1.25x, cache read 0.1x, output 5x) hold across current Claude models, and are
# used for Codex too, so that a turn means about the same thing whoever drives.
WEIGHTS = {"input": 1.0, "cache_write": 1.25, "cache_read": 0.1, "output": 5.0}


def config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def find_transcript(repo_top: Path, hinted: str | None = None) -> Path | None:
    """Locate the transcript of the session that is calling us."""
    explicit = os.environ.get("RELAY_TRANSCRIPT")
    if explicit:
        return Path(explicit) if os.path.exists(explicit) else None
    if os.environ.get("RELAY_AGENT") == "codex":  # set where relay's tools are registered with Codex
        return codex.find_rollout(repo_top)
    if os.environ.get("RELAY_AGENT") != "claude" and not os.environ.get("CLAUDECODE") and not os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return None  # not an agent whose sessions relay can read; whatever is lying around is someone else's
    projects = config_dir() / "projects"
    sid = os.environ.get("RELAY_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if sid:
        hits = list(projects.glob(f"*/{sid}.jsonl"))
        if hits:
            return max(hits, key=lambda p: p.stat().st_mtime)
    now = time.time()
    if hinted and os.path.exists(hinted) and now - os.path.getmtime(hinted) < 1800:
        return Path(hinted)
    # Fallback: the most recently written transcript that was working in this repo.
    tops = {json.dumps(str(t), ensure_ascii=False)[1:-1] for t in (repo_top, os.path.realpath(repo_top))}
    needles = [f'"cwd":"{t}{end}' for t in tops for end in ('"', "/", "\\\\")]  # not /x/app-two when asked for /x/app
    recent = []
    for p in projects.glob("*/*.jsonl"):
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if now - mtime < 1800:
            recent.append((mtime, p))
    for _, p in sorted(recent, reverse=True):
        try:
            with p.open("rb") as f:
                f.seek(max(0, p.stat().st_size - 200_000))
                tail = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        if any(n in tail for n in needles):
            return p
    return None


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
            calls[msg.get("id") or line.get("uuid") or str(len(calls))] = usage
    total = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "calls": len(calls)}
    for u in calls.values():
        total["input"] += int(u.get("input_tokens") or 0)
        total["cache_write"] += int(u.get("cache_creation_input_tokens") or 0)
        total["cache_read"] += int(u.get("cache_read_input_tokens") or 0)
        total["output"] += int(u.get("output_tokens") or 0)
    total["units"] = units(total)
    return total


def units(usage: dict) -> int:
    """Collapse a usage breakdown into input-token equivalents."""
    return round(sum(usage.get(k, 0) * w for k, w in WEIGHTS.items()))
