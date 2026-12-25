"""Codex: its session files ("rollouts"), and how to run it unattended."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .gitutil import RelayError, run

# Codex starts tools with a nearly empty environment. These are passed on by name, so no value shows up in `ps`.
PASS_ON = ["RELAY_HOME", "CODEX_HOME", "GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR", "SSH_AUTH_SOCK"]
# Text Codex puts in the user role itself; it is setup, not conversation.
INJECTED = ("<environment_context", "<user_instructions", "<permissions", "<skills_instructions", "# AGENTS.md instructions")


def home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _meta(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            line = json.loads(f.readline())
        return line["payload"] if line.get("type") == "session_meta" else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def rollouts(repo_top: Path, within: int = 1800) -> list[Path]:
    """Recent sessions that work in this repository, latest first. Codex does not tell its tools which one is calling."""
    now, recent = time.time(), []
    for p in (home() / "sessions").glob("*/*/*/rollout-*.jsonl"):
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if now - mtime < within:
            recent.append((mtime, p))
    top = os.path.realpath(repo_top)
    found = []
    for _, p in sorted(recent, reverse=True):
        cwd = _meta(p).get("cwd")
        if isinstance(cwd, str) and cwd:
            real = os.path.realpath(cwd)
            if real == top or real.startswith(top + os.sep):
                found.append(p)
    return found


def thread_id(path: Path) -> str:
    meta = _meta(path)
    return str(meta.get("id") or meta.get("session_id") or "")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, dict):
            parts.append(block["text"] if isinstance(block.get("text"), str) else f"[{block.get('type', 'content')}]")
    return "\n".join(parts)


def normalize(line: dict) -> list[dict]:
    """One `response_item` line -> zero or more neutral events."""
    p, ts = line.get("payload"), line.get("timestamp", "")
    if not isinstance(p, dict):
        return []
    kind = p.get("type")
    if kind == "message" and p.get("role") in ("user", "assistant"):
        text = _text(p.get("content"))
        if not text.strip() or (p["role"] == "user" and text.lstrip().startswith(INJECTED)):
            return []
        return [{"ts": ts, "kind": p["role"], "text": text}]
    if kind == "reasoning":
        text = _text(p.get("summary"))
        return [{"ts": ts, "kind": "thinking", "text": text}] if text.strip() else []
    if kind in ("function_call", "custom_tool_call", "local_shell_call"):
        value = p.get("arguments", p.get("input", p.get("action", {})))
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        name = str(p.get("name") or kind)
        if p.get("namespace"):
            name = f"{p['namespace']}__{name}"
        return [{"ts": ts, "kind": "tool_use", "tool": name, "id": p.get("call_id") or p.get("id") or "", "input": value if isinstance(value, dict) else {"input": value}}]
    if kind in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
        out = p.get("output")
        return [{"ts": ts, "kind": "tool_result", "id": p.get("call_id") or "", "text": _text(out.get("content") if isinstance(out, dict) else out)}]
    return []


def usage(lines: list[dict]):
    """(key, timestamp, usage in Claude's field names) for every model call in a rollout."""
    records, counts = [], {}
    for n, line in enumerate(lines):
        p = line.get("payload")
        if not isinstance(p, dict):
            continue
        ts = line.get("timestamp", "")
        if line.get("type") == "token_usage_record" and isinstance(p.get("usage"), dict):
            records.append((p.get("response_id") or n, ts, _fields(p["usage"])))
        elif line.get("type") == "event_msg" and p.get("type") == "token_count" and isinstance(p.get("info"), dict):
            total = (p["info"].get("total_token_usage") or {}).get("total_tokens")
            last = p["info"].get("last_token_usage")
            if isinstance(last, dict):  # the same count can be written twice; the running total tells
                counts.setdefault(total if total is not None else n, (total if total is not None else n, ts, _fields(last)))
    return records or list(counts.values())


def _fields(u: dict) -> dict:
    """Codex counts cached tokens inside input_tokens; Claude counts them apart."""
    total, read, write = (int(u.get(k) or 0) for k in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens"))
    return {
        "input_tokens": max(0, total - read - write), "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write, "output_tokens": int(u.get("output_tokens") or 0),
    }


def _toml(value) -> str:
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(k)}={_toml(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_toml(v) for v in value) + "]"
    return json.dumps(value)  # strings, numbers and booleans are written the same way in TOML


def command(wd: Path, prompt: str, server: dict, resume: str, full: bool, extra: list[str]) -> list[str]:
    """`codex exec` with relay's tools, allowed to edit this folder and with nobody there to ask."""
    config = {
        "approval_policy": "never",
        "sandbox_mode": "workspace-write",
        "mcp_servers.relay": {
            **server,
            "env_vars": PASS_ON,
            "required": True,
            "tool_timeout_sec": 300,
            "default_tools_approval_mode": "approve",  # otherwise every relay call is cancelled: there is nobody to ask
            "tools": {t: {"output_token_limit": 20000} for t in ("pickup", "recall")},  # by default long results are cut
        },
    }
    if not full:
        config["features.multi_agent"] = False
        alone = []
        if os.path.lexists(wd / ".codex"):
            # The branch brings Codex settings, which can name programs to start. Codex would use them if this person
            # trusted their clone, but whoever can push to the branch can write them.
            config["projects"] = {os.path.realpath(wd): {"trust_level": "untrusted"}}
            alone = ["-c", f"projects={_toml(config['projects'])}"]
            prompt += "\n\nIf this folder has an AGENTS.md, read it first and follow it."  # Codex skips that too now
        for name in _other_servers(wd, alone):
            config[f"mcp_servers.{json.dumps(name) if not name.replace('-', '').replace('_', '').isalnum() else name}.enabled"] = False
    cmd = ["codex", "exec", *(["resume"] if resume else [])]
    for k, v in config.items():
        cmd += ["-c", f"{k}={_toml(v)}"]
    return [*cmd, *extra, *([resume] if resume else []), prompt]


def _other_servers(wd: Path, settings: list[str]) -> list[str]:
    try:
        rows = json.loads(run(["codex", *settings, "mcp", "list", "--json"], wd, check=False).stdout)
        return [r["name"] for r in rows if r.get("enabled") and r["name"] != "relay"]
    except (RelayError, ValueError, KeyError, TypeError, OSError):
        return []
