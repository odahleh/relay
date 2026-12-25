"""Codex as the agent: its session files, how it is launched, and choosing it in `relay up`."""

from __future__ import annotations

import json
import os

import pytest

from relay_mcp import codex
from relay_mcp.listen import AUTH_RE, LIMIT_RE, Options, launch
from relay_mcp.transcript import find_transcript, normalize, read_new, usage_since
from test_relay import sh, world  # noqa: F401  (world is a fixture)
from test_up import tools  # noqa: F401  (a fixture)


def line(kind, payload, ts="2030-01-01T00:00:01.000Z"):
    return json.dumps({"timestamp": ts, "type": kind, "payload": payload}) + "\n"


def usage(total, cached, out):
    return {"input_tokens": total, "cached_input_tokens": cached, "cache_write_input_tokens": 0, "output_tokens": out, "total_tokens": total + out}


@pytest.fixture
def rollout(world, monkeypatch, tmp_path):
    """A session file in the shape codex-cli 0.180 writes."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    for v in ("RELAY_TRANSCRIPT", "RELAY_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "RELAY_AGENT"):
        monkeypatch.delenv(v, raising=False)
    f = tmp_path / "codex/sessions/2030/01/01/rollout-2030-01-01T00-00-00-abc.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text(
        line("session_meta", {"id": "abc", "cwd": str(world.a)})
        + line("response_item", {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "rules"}]})
        + line("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>x"}]})
        + line("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "fix it"}]})
        + line("response_item", {"type": "reasoning", "summary": [{"type": "summary_text", "text": "hm"}], "encrypted_content": "zz"})
        + line("response_item", {"type": "function_call", "namespace": "mcp__relay", "name": "end", "arguments": '{"notes": "n"}', "call_id": "c1"})
        + line("response_item", {"type": "function_call_output", "call_id": "c1", "output": [{"type": "input_text", "text": "ok"}]})
        + line("token_usage_record", {"response_id": "r1", "usage": usage(12000, 8000, 300)})
        + line("event_msg", {"type": "token_count", "info": {"total_token_usage": usage(12000, 8000, 300), "last_token_usage": usage(12000, 8000, 300)}})
        + line("response_item", {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch", "call_id": "c2"})
    )
    return f


def test_a_codex_session_reads_like_any_other(world, rollout, monkeypatch):
    assert find_transcript(world.a) is None  # nobody said a Codex session is asking
    monkeypatch.setenv("RELAY_AGENT", "codex")
    assert find_transcript(world.a) == rollout and find_transcript(world.b) is None
    events = [e for x in read_new(rollout)[0] for e in normalize(x)]
    assert [(e["kind"], e.get("text") or e.get("tool")) for e in events] == [
        ("user", "fix it"), ("thinking", "hm"), ("tool_use", "mcp__relay__end"), ("tool_result", "ok"), ("tool_use", "apply_patch"),
    ]
    assert events[2]["input"] == {"notes": "n"} and events[4]["input"] == {"input": "*** Begin Patch"}
    u = usage_since([rollout], None)
    assert (u["calls"], u["input"], u["cache_read"], u["output"], u["units"]) == (1, 4000, 8000, 300, 6300)
    assert usage_since([rollout], "2030-01-01T00:00:05Z")["calls"] == 0


def test_older_codex_sessions_count_each_call_once(rollout):
    count = line("event_msg", {"type": "token_count", "info": {"total_token_usage": usage(500, 0, 10), "last_token_usage": usage(500, 0, 10)}})
    rollout.write_text(line("session_meta", {"id": "abc", "cwd": "/x"}) + count + count + line("event_msg", {"type": "token_count", "info": None}))
    assert usage_since([rollout], None)["units"] == 550


def test_codex_is_launched_with_relay_allowed_and_can_resume(world, tools, rollout, monkeypatch, tmp_path):
    monkeypatch.delenv("RELAY_AGENT_CMD", raising=False)
    monkeypatch.setenv("GH_TOKEN", "hunter2")
    monkeypatch.chdir(world.a)
    tools.make("codex", 'case "$*" in "mcp list --json") echo \'[{"name": "docs", "enabled": true}, {"name": "relay", "enabled": true}]\';; esac')
    launch(world.a, "go", "id", False, Options(agent="codex", agent_args=["-m", "x"]), tmp_path / "l", "bob")
    call = tools.calls().splitlines()[-1]
    assert 'approval_policy="never"' in call and '"default_tools_approval_mode"="approve"' in call
    assert '"RELAY_AGENT"="codex"' in call and "mcp_servers.docs.enabled=false" in call and call.endswith("-m x go")
    assert "hunter2" not in call  # other users of the machine can read command lines
    launch(world.a, "go", "id", True, Options(agent="codex", full=True), tmp_path / "l", "bob")
    call = tools.calls().splitlines()[-1]
    assert call.startswith("codex exec resume -c") and call.endswith("abc go") and "docs" not in call
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert launch(world.a, "go", "id", False, Options(agent="codex"), tmp_path / "l", "bob") == 127


def test_codex_failures_are_recognised():
    assert AUTH_RE.search("Error: Not logged in. Run `codex login` or set CODEX_API_KEY.")
    assert LIMIT_RE.search("ERROR: You’ve hit your usage limit. Upgrade to Pro")
    assert LIMIT_RE.search("You're out of credits. Your workspace is out of credits.")


def test_up_picks_the_agent_you_are_signed_in_to(world, tools, monkeypatch):
    from relay_mcp.up import setup

    monkeypatch.delenv("CODEX_API_KEY", raising=False)
    said = []
    tools.make("codex", 'case "$*" in "mcp get relay") exit 1;; esac')
    assert setup(said.append) == "claude"  # both work: Claude Code, unless told otherwise
    assert "codex mcp add relay --env RELAY_AGENT=codex -- uvx" in tools.calls() and "--agent codex" in "\n".join(said)
    assert setup(said.append, agent="codex") == "codex" and "open codex in this project" in said[-2]
    tools.make("claude", 'echo \'{"loggedIn": false}\'; exit 1')
    assert setup(said.append) == "codex"
    assert setup(said.append, agent="claude") == "" and "claude auth login" in said[-1]
