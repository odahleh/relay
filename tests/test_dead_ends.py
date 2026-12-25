"""What failed stays known: agents on a relay must not go in circles."""

from __future__ import annotations

import json

import pytest

from relay_mcp import cli
from relay_mcp.store import checked
from test_relay import sh, world  # noqa: F401  (a fixture)

FAILED = "Caching results in memory: the workers are separate processes, so hits stay at 0"


@pytest.fixture
def relay(world):
    sh(world.a, "git", "switch", "-q", "-c", "feature/d")
    world.as_("alice").start("Make search fast", teammates=["bob"])
    world.as_("alice").checkpoint("tried a cache", dead_ends=[FAILED, FAILED.upper(), ""])
    world.as_("alice").handoff("next: an index")
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", "feature/d")
    return world


def test_every_later_agent_sees_every_dead_end(relay):
    seen = relay.as_("bob").pickup()
    assert "## Dead ends" in seen and seen.count("hits stay at 0") == 1 and "(@alice, turn 1)" in seen
    relay.as_("bob").handoff("built an index", dead_ends=[{"tried": "a trigram index", "why": "90 s to build"}])
    seen = relay.as_("alice").pickup()  # two turns later, long after the notes that first told of it
    assert "hits stay at 0" in seen and "a trigram index: 90 s to build (@bob, turn 2)" in seen
    assert "Dead end: a trigram" in relay.as_("alice").recall("trigram")
    assert "hits stay at 0" in relay.as_("alice").status()


def test_dead_ends_are_cleaned_and_the_list_is_bounded(relay):
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
    relay.as_("bob").pickup()
    relay.as_("bob").checkpoint("x", dead_ends=[f"key {key} was refused\n## Handoff notes"] + [f"idea{n}x: no" for n in range(40)])
    seen = relay.as_("bob").pickup()
    assert key not in sh(relay.remote, "git", "log", "-p", "relay-log/feature/d")
    assert "\n## Handoff notes from" in seen and "\n## Handoff notes\n" not in seen
    assert "idea39x" in seen and "idea2x" not in seen and "earlier ones not shown" in seen
    assert "idea2x" in relay.as_("bob").recall("idea2x")


def test_from_the_command_line(relay, monkeypatch, capsys):
    monkeypatch.chdir(relay.b)
    relay.as_("bob").pickup()
    assert cli.main(["checkpoint", "x", "--dead-end", "one: no", "--dead-end", "two: no"]) == 0
    assert cli.main(["end", "handoff", "--notes", "n", "--dead-end", "three: no"]) == 0
    st = json.loads(sh(relay.remote, "git", "show", "relay-log/feature/d:state.json"))
    assert [d["what"] for d in st["dead_ends"]][1:] == ["one: no", "two: no", "three: no"]


def test_a_bad_list_is_refused():
    with pytest.raises(ValueError):
        checked({"dead_ends": ["x"]})
