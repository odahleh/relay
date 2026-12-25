"""Round robin and hands-free pickup, with a stand-in agent."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from relay_mcp.core import Relay
from relay_mcp.gitutil import RelayError, now_iso, parse_ts
from relay_mcp.listen import Options, my_turn, run_once
from relay_mcp.store import Repo
from test_relay import USAGE, Transcript, sh, world  # noqa: F401  (world is a fixture)

AGENT = f"{sys.executable} {Path(__file__).parent / 'fake_agent.py'}"


def state_of(world, branch="feature/rr"):
    return json.loads(sh(world.remote, "git", "show", f"relay-log/{branch}:state.json"))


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
    base = {"status": "active", "driver": None, "next": "bob", "rotation": ["alice", "bob", "cara"], "handoff_at": "2026-01-01T00:00:00+00:00"}
    late = parse_ts(base["handoff_at"]).timestamp() + 5000
    assert "@bob has not picked up" in my_turn(base, "cara", late, 600)
    # ...but never the person who just handed it off: that would give one account back-to-back turns (#10).
    assert my_turn({**base, "handoffs": [{"from": "cara", "to": "bob"}]}, "cara", late, 600) is None
    assert "@bob has not picked up" in my_turn({**base, "handoffs": [{"from": "cara", "to": "bob"}]}, "alice", late, 600)

    start_round_robin(world)  # two people: alice handed to bob, and bob never runs a listener
    n, said = listen_as(world, monkeypatch, "alice", "finish", grace=0)
    assert n == 0 and said == []  # the relay waits for bob
    assert state_of(world)["next"] == "bob"


def test_stale_driver_rules():
    old = "2026-01-01T00:00:00+00:00"
    base = {"status": "active", "mode": "round_robin", "driver": "alice", "driver_since": old, "rotation": ["alice", "bob", "cara"], "checkpoints": []}
    t0 = parse_ts(old).timestamp()
    assert my_turn(base, "bob", t0 + 1700, 600, 1800) is None  # alice may just be on a long step
    assert "gone quiet" in my_turn(base, "bob", t0 + 1900, 600, 1800)
    assert my_turn(base, "cara", t0 + 1900, 600, 1800) is None  # bob gets the first go
    assert "gone quiet" in my_turn(base, "cara", t0 + 2500, 600, 1800)
    assert my_turn(base, "alice", t0 + 9999, 600, 1800) is None
    assert my_turn({**base, "mode": "manual"}, "bob", t0 + 9999, 600, 1800) is None  # people decide in manual mode
    fresh = {**base, "checkpoints": [{"ts": "2026-01-01T00:30:00+00:00"}]}
    assert my_turn(fresh, "bob", t0 + 1900, 600, 1800) is None  # a checkpoint is a heartbeat
    out = {**base, "driver": None, "next": "bob", "out": {"bob": "2026-01-01T02:00:00+00:00"}}
    assert my_turn(out, "bob", t0 + 60, 600, 1800) is None  # sitting out after a usage limit
    assert my_turn(out, "bob", t0 + 7300, 600, 1800) == "it is your turn"


def test_usage_limit_passes_the_turn(world, monkeypatch):
    start_round_robin(world)  # bob is next
    n, said = listen_as(world, monkeypatch, "bob", "limit")
    assert n == 1 and "hit a usage limit" in said[-2] and "Passed to @alice" in said[-2]
    st = state_of(world)
    assert st["driver"] is None and st["next"] == "alice" and st["status"] == "active" and "bob" in st["out"]
    assert listen_as(world, monkeypatch, "bob", "finish", grace=0)[0] == 0  # bob sits out, even when alice is slow

    n, _ = listen_as(world, monkeypatch, "alice", "limit-midturn")  # alice picks up, then runs out mid-turn
    assert n == 1
    st = state_of(world)
    # Everyone is out now, so it goes to whoever is back soonest; nothing was lost on the way.
    assert st["driver"] is None and st["next"] == "bob" and st["handoffs"][-1]["kind"] == "handoff"
    assert "half-done" in sh(world.remote, "git", "show", "feature/rr:app.py")
    assert listen_as(world, monkeypatch, "bob", "finish")[0] == 0  # bob waits out the hour before trying again

    monkeypatch.setenv("RELAY_USER", "alice")
    with pytest.raises(RelayError, match="not your turn"):
        Relay(str(world.a)).pass_turn()


def test_quiet_driver_is_taken_over(world, monkeypatch):
    start_round_robin(world)
    n, _ = listen_as(world, monkeypatch, "bob", "die-midturn")  # bob's agent picks up, then vanishes
    assert n == 1 and state_of(world)["driver"] == "bob"
    assert listen_as(world, monkeypatch, "alice", "finish", stale=1800)[0] == 0  # too soon
    n, said = listen_as(world, monkeypatch, "alice", "work-handoff", stale=0)
    assert n == 1 and "@bob has gone quiet" in said[0]
    st = state_of(world)
    assert st["driver"] is None and st["next"] == "bob" and st["stretch"] == 3
    assert "lost work" not in sh(world.remote, "git", "show", "feature/rr:app.py")
    # Bob's machine comes back. His half-finished edits are set aside, not lost, and he takes his turn.
    n, said = listen_as(world, monkeypatch, "bob", "finish")
    assert n == 1 and "stashed what an interrupted turn" in said[0]
    assert state_of(world)["status"] == "done"


def test_open_relay_needs_only_a_goal(world, monkeypatch):
    import relay_mcp.core as core

    monkeypatch.setattr(core, "DEFAULT_QUANTUM", 3000)
    ta = Transcript(world.tmp / "alice.jsonl")
    out = world.as_("alice", ta).start("Ship it")  # on main, no names, no turn size, no branch
    assert "Open relay" in out and "new branch `relay/ship-it`" in out
    branch = "relay/ship-it"
    state = lambda: json.loads(sh(world.remote, "git", "show", f"relay-log/{branch}:state.json"))
    assert state()["open"] and state()["rotation"] == ["alice"] and state()["quantum"] == 3000

    ta.say("worked", USAGE)  # past the turn size, but alone
    out = world.as_("alice", ta).checkpoint("first step")
    assert "nobody else has joined this relay yet: keep working" in out and "QUANTUM REACHED" not in out

    n, said = listen_as(world, monkeypatch, "bob", "work-handoff")  # bob only runs a listener
    assert n == 0 and "joined this open relay as @bob" in said[0] and "The task: Ship it" in said[0]
    assert listen_as(world, monkeypatch, "bob", "work-handoff") == (0, [])  # asks once
    assert listen_as(world, monkeypatch, "bob", "work-handoff", named_only=True) == (0, [])

    ta.say("worked more", USAGE)
    out = world.as_("alice", ta).checkpoint("second step")
    assert "QUANTUM REACHED" in out and state()["rotation"] == ["alice", "bob"]
    assert "@bob is next" in world.as_("alice", ta).handoff("your turn")

    n, said = listen_as(world, monkeypatch, "bob", "work-handoff")
    assert n == 1 and "it is your turn" in said[0]
    assert state()["next"] == "alice" and "turn by bob" in sh(world.remote, "git", "show", f"{branch}:app.py")


def test_open_relay_with_nobody_driving_goes_to_the_first_listener(world, monkeypatch):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it")
    world.as_("alice", ta).handoff("I have to go; whoever is around, carry on")  # nobody has joined yet
    st = json.loads(sh(world.remote, "git", "show", "relay-log/relay/ship-it:state.json"))
    assert st["driver"] is None and st["next"] is None
    n, said = listen_as(world, monkeypatch, "bob", "finish")
    assert n == 1 and "open and nobody is driving" in said[0]
    assert json.loads(sh(world.remote, "git", "show", "relay-log/relay/ship-it:state.json"))["status"] == "done"
