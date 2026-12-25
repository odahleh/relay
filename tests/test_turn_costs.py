"""What a turn costs, and who takes the next one when nobody else can."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from relay_mcp.core import Relay
from relay_mcp.transcript import units, usage_since
from test_listen import listen_as, start_round_robin, state_of
from test_relay import USAGE, Transcript, sh, world  # noqa: F401  (world is a fixture)

HOUR = {"input_tokens": 10, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 100_000, "output_tokens": 100,
        "cache_creation": {"ephemeral_1h_input_tokens": 1000, "ephemeral_5m_input_tokens": 0}}


@pytest.mark.parametrize("model, read", [
    ("claude-sonnet-5-5", 0.05), ("claude-opus-5-6", 0.05), ("us.anthropic.claude-fable-5-1", 0.025),
    ("claude-sonnet-5", 0.1), ("claude-opus-4-6", 0.1), ("claude-haiku-5-5", 0.1), (None, 0.1),
])
def test_units_follow_the_price_list(model, read):
    assert units({**HOUR, "model": model}) == pytest.approx(10 + 2 * 1000 + 100_000 * read + 5 * 100)
    five_minutes = {k: v for k, v in HOUR.items() if k != "cache_creation"}
    assert units({**five_minutes, "model": model}) == pytest.approx(10 + 1.25 * 1000 + 100_000 * read + 5 * 100)


def test_units_match_what_claude_code_reported(tmp_path):
    # Two real sessions on claude-sonnet-5-5 at $2 per million input tokens, and the cost Claude Code gave for each.
    for i, write, read, out, dollars in ((198, 287831, 14067134, 239582, 4.9542534), (186, 332799, 16122955, 273537, 5.6792335)):
        usage = {"input_tokens": i, "cache_creation_input_tokens": write, "cache_read_input_tokens": read, "output_tokens": out,
                 "cache_creation": {"ephemeral_1h_input_tokens": write}}
        f = tmp_path / "s.jsonl"
        f.write_text(json.dumps({"type": "assistant", "message": {"id": "m", "model": "claude-sonnet-5-5", "usage": usage}}) + "\n")
        assert usage_since([f], None)["units"] * 2e-6 == pytest.approx(dollars, abs=2e-6)


def _alone(world, monkeypatch, budget=None):
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    sh(world.a, "git", "switch", "-q", "-c", "feature/rr")
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it", quantum_units=3000, budget_units=budget)
    ta.say("worked", USAGE)
    return ta


def test_alone_the_next_turn_is_a_fresh_session(world, monkeypatch):
    ta = _alone(world, monkeypatch)
    out = world.as_("alice", ta).checkpoint("first step", notes="step one done, step two next")
    assert "Handed off" in out and state_of(world)["next"] is None  # anyone new may take it too
    monkeypatch.delenv("RELAY_UNATTENDED")
    n, said = listen_as(world, monkeypatch, "alice", "finish")
    assert n == 1 and "nobody is driving" in said[0] and state_of(world)["status"] == "done"


def test_alone_and_over_budget_keeps_the_seat(world, monkeypatch):
    ta = _alone(world, monkeypatch, budget=3000)
    assert "nobody else has joined" in world.as_("alice", ta).checkpoint("first step", notes="n")
    assert state_of(world)["driver"] == "alice"


def test_does_not_wait_for_someone_who_ran_out(world, monkeypatch):
    start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "limit")  # bob is out for an hour; alice is not
    n, _ = listen_as(world, monkeypatch, "alice", "finish")
    assert n == 1
    st = state_of(world)
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    relay = Relay(str(world.a))
    monkeypatch.delenv("RELAY_UNATTENDED", raising=False)
    st["out"] = {"bob": later}
    assert relay._next_in_rotation(st) == "bob"  # a person at the keyboard: only bob can be next
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    assert relay._next_in_rotation(st) == "alice"
    st["out"]["alice"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    assert relay._next_in_rotation(st) == "bob"  # both out: whoever is back soonest


@pytest.mark.parametrize("mine, forced", [({}, "1"), ({"ENABLE_PROMPT_CACHING_1H": "1"}, None), ({"CLAUDE_CODE_PROMPT_CACHE_TTL": "1h"}, None)])
def test_unattended_turns_use_the_cheaper_cache(tmp_path, monkeypatch, mine, forced):
    import relay_mcp.listen as listen

    seen = {}
    for k in listen.CACHE_CHOICES:
        monkeypatch.delenv(k, raising=False)
    for k, v in mine.items():
        monkeypatch.setenv(k, v)

    def popen(cmd, env, **k):
        seen.update(env)
        raise FileNotFoundError

    monkeypatch.setattr(listen.subprocess, "Popen", popen)
    listen.launch(tmp_path, "p", "s", False, listen.Options(), tmp_path / "log", "bob")
    assert seen.get("FORCE_PROMPT_CACHING_5M") == forced
