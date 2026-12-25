"""What happens when things go wrong: races, killed listeners, deleted logs, people coming back."""

from __future__ import annotations

import json
import subprocess
import time

import pytest

from relay_mcp.core import Relay
from relay_mcp.gitutil import RelayError, note_process, noted_process
from relay_mcp.store import Repo, safe_name
from test_listen import listen_as, start_round_robin, state_of
from test_relay import USAGE, Transcript, sh, world  # noqa: F401  (world is a fixture)

RR = "feature/rr"


def test_only_the_first_to_arrive_gets_an_open_seat(world, monkeypatch):
    world.as_("alice").start("Ship it")
    world.as_("alice").handoff("whoever is around")
    monkeypatch.setenv("RELAY_EXPECT", ":1")  # what both listeners saw
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", "relay/ship-it")
    world.as_("bob").pickup()
    for force in (False, True):
        monkeypatch.setenv("RELAY_USER", "cara")
        with pytest.raises(RelayError, match="[Ss]top now"):
            Relay(str(world.a)).pickup(force=force)


def test_an_orphaned_agent_is_waited_for(world, monkeypatch):
    start_round_robin(world)
    child = subprocess.Popen(["sleep", "30"])
    try:
        pid = Repo(str(world.b)).relay_dir / "listen" / f"{safe_name(RR)}.pid"
        pid.parent.mkdir(parents=True)
        note_process(pid, child.pid)
        n, said = listen_as(world, monkeypatch, "bob", "work-handoff")
        assert n == 0 and "still working" in said[0]
        assert listen_as(world, monkeypatch, "bob", "work-handoff") == (0, [])  # says so once
    finally:
        child.kill()
        child.wait()
    assert listen_as(world, monkeypatch, "bob", "work-handoff")[0] == 1


def test_a_recycled_process_id_is_not_ours(tmp_path):
    f = tmp_path / "x.pid"
    child = subprocess.Popen(["sleep", "30"])
    try:
        note_process(f, child.pid)
        assert noted_process(f) == child.pid
        f.write_text(f"{child.pid}\nThu Jan  1 00:00:00 1970")
        assert noted_process(f) == 0
    finally:
        child.kill()
        child.wait()
    assert noted_process(tmp_path / "missing") == 0


def test_a_deleted_log_stays_deleted(world, monkeypatch):
    ta = start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "finish")
    sh(world.a, "git", "push", "-q", "origin", "--delete", f"relay-log/{RR}")
    listen_as(world, monkeypatch, "bob", "noop")
    listen_as(world, monkeypatch, "alice", "noop")
    for command in ("status", "pickup"):
        with pytest.raises(RelayError, match="deleted"):
            getattr(world.as_("alice", ta), command)()
    assert "relay-log" not in sh(world.remote, "git", "branch")


def test_the_listener_leaves_a_persons_own_session_alone(world, monkeypatch):
    start_round_robin(world)
    assert listen_as(world, monkeypatch, "bob", "noop")[0] == 1  # started an agent that never picked up
    sh(world.b, "git", "fetch", "-q")
    wd = next((world.tmp / "relay-home" / "work").glob("*/*"), world.b)
    monkeypatch.setenv("RELAY_USER", "bob")
    monkeypatch.delenv("RELAY_SESSION_ID", raising=False)
    sh(wd, "git", "switch", "-q", RR)
    Relay(str(wd)).pickup()
    assert listen_as(world, monkeypatch, "bob", "noop") == (0, [])


def test_a_new_reply_wakes_a_relay_that_had_given_up(world, monkeypatch):
    start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "park")
    for reply, runs in (("try blue", (1, 1, 0)), ("sorry, green", (1,))):
        world.as_("alice").say(reply)
        assert tuple(listen_as(world, monkeypatch, "bob", "noop")[0] for _ in runs) == runs


def test_everyone_out_of_usage_does_not_park_the_relay(world, monkeypatch):
    start_round_robin(world)
    for _ in range(4):
        listen_as(world, monkeypatch, "bob", "limit", cooldown=0)
        listen_as(world, monkeypatch, "alice", "limit", cooldown=0)
    assert state_of(world)["status"] == "active"


def test_a_handoff_to_a_named_newcomer_reaches_only_them(world, monkeypatch):
    ta = start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "work-handoff")
    r = world.as_("alice", ta)
    r.pickup()
    r.handoff("cara knows this part", "@Cara")
    st = state_of(world)
    assert st["next"] == "Cara" and "Cara" in st["rotation"]
    assert listen_as(world, monkeypatch, "bob", "work-handoff")[0] == 0
    assert listen_as(world, monkeypatch, "cara", "finish")[0] == 1  # GitHub names ignore case


def test_half_an_emoji_does_not_break_the_log(world):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it")
    ta.say("cut \ud83d off")
    assert "Checkpoint 1 saved" in world.as_("alice", ta).checkpoint("a step \ud83d")


def test_one_broken_relay_does_not_stop_the_listener(world, monkeypatch):
    import relay_mcp.listen as listen

    start_round_robin(world)

    def boom(*a, **k):
        raise UnicodeError("bad data")

    monkeypatch.setattr(listen, "my_turn", boom)
    n, said = listen_as(world, monkeypatch, "bob", "noop")
    assert n == 0 and "bad data" in said[0]


def test_work_a_takeover_left_behind_is_kept(world, monkeypatch):
    """Alice committed offline, Bob took over; her next turn starts from his code and hers is on a branch."""
    ta = start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "work-handoff")
    (world.a / "app.py").write_text("alice, offline\n")
    sh(world.a, "git", "commit", "-qam", "offline work")
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    out = world.as_("alice", ta).pickup()
    assert "kept on the local branch `relay-rescue/" in out
    assert "turn by bob" in (world.a / "app.py").read_text()
    name = out.split("local branch `")[1].split("`")[0]
    assert "alice, offline" in sh(world.a, "git", "show", f"{name}:app.py")


def test_two_processes_do_not_undo_each_others_bookkeeping(world):
    one, two = Repo(str(world.a)), Repo(str(world.a))
    a, b = one.local(), two.local()
    a.setdefault("branches", {})["x"] = {"offset": 1}
    b.setdefault("branches", {})["y"] = {"offset": 2}
    one.save_local(a)
    two.save_local(b)
    a["branches"]["x"]["offset"] = 5
    one.save_local(a)
    assert one.local()["branches"] == {"x": {"offset": 5}, "y": {"offset": 2}}
    a["branches"]["x"].clear()
    one.save_local(a)
    assert one.local()["branches"] == {"x": {}, "y": {"offset": 2}}


def test_an_unattended_checkpoint_hands_off_when_the_turn_is_used_up(world, monkeypatch):
    ta = start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "work-handoff")
    r = world.as_("alice", ta)
    r.pickup()
    ta.say("worked", {"input_tokens": 5000, "output_tokens": 0})  # over the 3000 quantum
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    assert "QUANTUM REACHED" in r.checkpoint("a step")  # without notes the next agent would have nothing to go on
    assert "Handed off" in r.checkpoint("another step", "next: the parser")
    st = state_of(world)
    assert st["next"] == "bob" and st["handoffs"][-1]["notes"] == "next: the parser"
    assert st["checkpoints"][-1]["summary"] == "another step"


def test_unattended_agents_start_lean(world, monkeypatch, tmp_path):
    from relay_mcp.listen import Options, launch

    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\necho "$*"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:/usr/bin:/bin")
    monkeypatch.delenv("RELAY_AGENT_CMD", raising=False)
    for full in (False, True):
        log = tmp_path / f"{full}.log"
        assert launch(world.b, "go", "id", False, Options(full=full), log, "bob") == 0
        assert ("--strict-mcp-config --tools Bash,Read" in log.read_text()) is not full


def test_a_long_relay_still_has_a_small_pickup(world, monkeypatch):
    """Claude Code refuses to show tool results that are too long, and every pickup pays for this text."""
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it " + "x" * 1500, teammates=["bob"])
    r = world.as_("alice", ta)
    for i in range(40):
        (world.a / f"file{i}.py").write_text("a = 1\n" * i)
        ta.tool("Bash", {"command": f"cmd {i} " + "y" * 700}, "out " * 300)
        ta.tool("mcp__relay__checkpoint", {"summary": "own call"}, "saved")
        r.checkpoint(f"step {i} " + "s" * 400, notes="n" * 5000, findings=[{"question": f"q{i}", "finding": "f" * 3000, "files": []}])
    r.handoff("NEXT: the parser. " + "h" * 5000)
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", state_of(world, "relay/ship-it-" + "x" * 32)["branch"])
    out = world.as_("bob").pickup()
    assert len(out) < 26_000 and "NEXT: the parser" in out and "step 39" in out
    assert "file39.py (39)" in out and "own call" not in out


def test_a_turn_that_was_cut_short_brings_more_of_the_trail(world):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it", teammates=["bob"])
    r = world.as_("alice", ta)
    for i in range(30):
        ta.say(f"thought {i} " + "z" * 300)
    r.checkpoint("a step")
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", "relay/ship-it")
    assert "thought 20" in world.as_("bob").pickup(force=True)


def test_a_handoff_names_its_commit_and_does_not_ask_for_another(world):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it", teammates=["bob"], quantum_units=1)
    (world.a / "app.py").write_text("x = 1\n")
    ta.say("hi", usage={"input_tokens": 100, "output_tokens": 200})
    out = world.as_("alice", ta).handoff("Added x to app.py. Next: y.")
    assert "QUANTUM REACHED" not in out and "no longer driving" in out
    assert sh(world.a, "git", "log", "-1", "--format=%s").strip().endswith("Added x to app.py.")


def test_an_unattended_agent_does_not_waste_a_handoff(world, monkeypatch):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it", teammates=["bob"], quantum_units=10_000)
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    ta.say("hi", usage={"input_tokens": 1000, "output_tokens": 0})
    assert "NOT ENDED: only 10%" in world.as_("alice", ta).handoff("one step done")
    assert "Handed off" in world.as_("alice", ta).handoff("the user asked for it")


def test_an_agent_that_keeps_failing_passes_the_turn(world, monkeypatch):
    start_round_robin(world)
    for _ in range(2):
        assert listen_as(world, monkeypatch, "bob", "crash")[0] == 1
    n, said = listen_as(world, monkeypatch, "bob", "crash")
    assert n == 0 and "failed 2 times" in said[-1] and "Passed to @alice" in said[-1]
    assert state_of(world)["status"] == "active"
    assert listen_as(world, monkeypatch, "alice", "finish")[0] == 1
    assert state_of(world)["status"] == "done"


def test_an_agent_that_keeps_failing_midturn_passes_its_work_on(world, monkeypatch):
    start_round_robin(world)
    for _ in range(3):  # two failed runs, then passes
        listen_as(world, monkeypatch, "bob", "crash-midturn")
    st = state_of(world)
    assert st["status"] == "active" and st["next"] == "alice" and not st["driver"]
    assert "half-done" in sh(world.remote, "git", "show", "feature/rr:app.py")


def test_a_human_is_asked_once_everyones_agent_fails(world, monkeypatch):
    start_round_robin(world)
    for _ in range(3):
        for who in ("bob", "alice"):
            for _ in range(3):
                listen_as(world, monkeypatch, who, "crash", cooldown=0)
    assert state_of(world)["status"] == "parked"


def test_a_message_that_arrives_just_before_the_end_is_read(world):
    start_round_robin(world)
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", RR)
    world.as_("bob").pickup()
    world.as_("alice").say("STOP: do it in a new file instead")
    out = world.as_("bob").finish("done")
    assert out.startswith("NOT ENDED") and "in a new file" in out and state_of(world)["driver"] == "bob"
    assert "Relay finished" in world.as_("bob").finish("done, in a new file")


def test_the_hook_speaks_up_only_when_the_turn_is_used_up(world, monkeypatch, capsys):
    import io

    from relay_mcp import cli

    sh(world.a, "git", "switch", "-q", "-c", "feature/h")
    t = Transcript(world.tmp / "a.jsonl")
    world.as_("alice", t).start("x", teammates=["bob"], quantum_units=3700)
    monkeypatch.setenv("RELAY_UNATTENDED", "1")

    def hook():
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(world.a)})))
        monkeypatch.setattr("time.time", lambda now=time.time() + 60 * next(minutes): now)
        cli.main(["hook"])
        return capsys.readouterr().out

    minutes = iter(range(1, 9))
    t.say("worked", USAGE)  # 91%
    assert hook() == ""
    t.say("worked", USAGE)
    assert "used up" in hook() and hook() == ""
