"""Round robin and hands-free pickup, with a stand-in agent."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from relay_mcp.core import Relay
from relay_mcp.gitutil import now_iso
from relay_mcp.listen import Options, my_turn, run_once
from relay_mcp.store import Repo
from test_relay import USAGE, Transcript, sh, world  # noqa: F401  (world is a fixture)

AGENT = f"{sys.executable} {Path(__file__).parent / 'fake_agent.py'}"


def state_of(world):
    return json.loads(sh(world.remote, "git", "show", "relay-log/feature/rr:state.json"))


def listen_as(world, monkeypatch, who, plan, **opts):
    monkeypatch.setenv("RELAY_USER", who)
    monkeypatch.setenv("FAKE_AGENT", plan)
    monkeypatch.setenv("RELAY_AGENT_CMD", AGENT)
    t = world.tmp / f"{who}-unattended.jsonl"
    t.touch()
    monkeypatch.setenv("RELAY_TRANSCRIPT", str(t))
    said: list[str] = []
    n = run_once(Repo(str(world.a if who == "alice" else world.b)), Options(**opts), say=said.append)
    return n, said


def start_round_robin(world):
    sh(world.a, "git", "switch", "-q", "-c", "feature/rr")
    ta = Transcript(world.tmp / "alice.jsonl")
    out = world.as_("alice", ta).start("Ship it", teammates=["bob"], quantum_units=3000)
    assert "Round robin: each turn is 3k units, order @alice → @bob" in out
    ta.say("worked", USAGE)  # 3350 units, over the 3000 quantum
    out = world.as_("alice", ta).checkpoint("alice's first turn")
    assert "QUANTUM REACHED" in out
    out = world.as_("alice", ta).handoff("over to the next person")  # no next_person given
    assert "@bob is next" in out
    return ta


def test_my_turn_rules():
    base = {"status": "active", "driver": None, "next": "bob", "rotation": ["alice", "bob", "cara"], "handoff_at": now_iso()}
    now = time.time()
    assert my_turn(base, "bob", now, 600) == "it is your turn"
    assert my_turn(base, "cara", now, 600) is None  # too early to step in
    assert "has not picked up" in my_turn(base, "cara", now + 700, 600)  # one place after bob
    assert my_turn(base, "alice", now + 700, 600) is None  # two places after bob: waits longer
    assert "has not picked up" in my_turn(base, "alice", now + 1300, 600)
    assert my_turn({**base, "driver": "bob"}, "bob", now, 600) is None
    assert my_turn({**base, "status": "done"}, "bob", now, 600) is None
    assert my_turn(base, "stranger", now + 9999, 600) is None


def test_hands_free_round_robin(world, monkeypatch):
    start_round_robin(world)

    n, _ = listen_as(world, monkeypatch, "alice", "work-handoff")
    assert n == 0  # not her turn, and bob is not late yet

    n, said = listen_as(world, monkeypatch, "bob", "work-handoff")
    assert n == 1 and "it is your turn" in said[0]
    st = state_of(world)
    assert st["driver"] is None and st["next"] == "alice" and st["stretch"] == 2
    assert "turn by bob" in sh(world.remote, "git", "show", "feature/rr:app.py")
    # Bob's own checkout (on main) was left alone: the agent ran in a separate worktree.
    assert sh(world.b, "git", "branch", "--show-current").strip() == "main"
    assert sh(world.b, "git", "status", "--porcelain") == ""

    n, _ = listen_as(world, monkeypatch, "alice", "work-handoff")  # runs in her checkout of the branch
    assert n == 1
    st = state_of(world)
    assert st["next"] == "bob" and st["stretch"] == 3
    assert "turn by alice" in (world.a / "app.py").read_text()

    n, _ = listen_as(world, monkeypatch, "bob", "finish")
    assert n == 1 and state_of(world)["status"] == "done"
    assert listen_as(world, monkeypatch, "alice", "work-handoff")[0] == 0
    assert listen_as(world, monkeypatch, "bob", "work-handoff")[0] == 0
    people = state_of(world)["people"]
    assert people["alice"]["spent"] >= 6700 and people["bob"]["spent"] >= 3350  # each paid for their own turns


def test_listener_leaves_dirty_checkout_alone(world, monkeypatch):
    start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "work-handoff")  # now alice is next
    (world.a / "scratch.txt").write_text("alice is in the middle of something")
    n, said = listen_as(world, monkeypatch, "alice", "work-handoff")
    assert n == 0 and "uncommitted changes" in said[0]
    assert state_of(world)["next"] == "alice"


def test_stuck_agent_is_parked_then_resumes_on_reply(world, monkeypatch):
    start_round_robin(world)
    for _ in range(2):
        n, _ = listen_as(world, monkeypatch, "bob", "noop")  # agent exits without doing anything
        assert n == 1 and state_of(world)["status"] == "active"
    n, said = listen_as(world, monkeypatch, "bob", "noop")
    assert n == 0 and "asking for a human" in said[0]
    st = state_of(world)
    assert st["status"] == "parked" and st["next"] == "bob"
    assert listen_as(world, monkeypatch, "bob", "noop")[0] == 0  # stays parked, no more runs

    monkeypatch.setenv("RELAY_USER", "alice")
    monkeypatch.delenv("RELAY_TRANSCRIPT", raising=False)
    assert Relay(str(world.a)).say("try again, the flaky test is fixed") == "Sent."
    n, said = listen_as(world, monkeypatch, "bob", "finish")
    assert n == 1 and "answered" in said[0]
    assert state_of(world)["status"] == "done"


def test_next_in_line_steps_in_when_someone_is_away(world, monkeypatch):
    start_round_robin(world)  # bob is next, but bob never runs a listener
    assert listen_as(world, monkeypatch, "alice", "finish", grace=600)[0] == 0
    n, said = listen_as(world, monkeypatch, "alice", "finish", grace=0)
    assert n == 1 and "@bob has not picked up" in said[0]
    assert state_of(world)["status"] == "done"
