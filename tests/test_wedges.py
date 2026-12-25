"""Ways a relay got stuck in a simulator that kills processes at bad moments."""

from __future__ import annotations

import json
import subprocess
import sys
import time

import pytest

from relay_mcp.gitutil import RelayError, locked
from relay_mcp.store import Store
from test_listen import listen_as, start_round_robin, state_of
from test_relay import sh, world  # noqa: F401  (a fixture)

RR = "feature/rr"


def on_branch(world, who="b"):
    d = getattr(world, who)
    sh(d, "git", "fetch", "-q")
    sh(d, "git", "switch", "-q", RR)
    return d


def test_a_command_killed_before_its_commit_never_happened(world, monkeypatch):
    start_round_robin(world)
    on_branch(world)

    class Killed(BaseException):
        pass

    def die(*a, **k):
        raise Killed

    with monkeypatch.context() as m:
        m.setattr(Store, "commit", die)
        with pytest.raises(Killed):
            world.as_("bob").pickup()
    assert "driving" in world.as_("bob").pickup()
    assert state_of(world)["driver"] == "bob"


def test_only_one_command_runs_at_a_time(tmp_path):
    path, order = tmp_path / "x.lock", []
    code = "import sys,time;from pathlib import Path;from relay_mcp.gitutil import locked\nwith locked(Path(sys.argv[1])): print('in',flush=True); time.sleep(1)"
    p = subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline() == "in\n"
    with pytest.raises(RelayError, match="still running"):
        with locked(path, wait=0.1):
            order.append("too early")
    with locked(path), locked(path):  # and again within one command
        assert p.poll() is not None or p.wait(1) == 0
    assert order == []


def test_what_my_agent_left_in_my_checkout_does_not_block_me(world, monkeypatch):
    start_round_robin(world)
    d = on_branch(world)
    listen_as(world, monkeypatch, "bob", "die-midturn")
    assert "lost work" in (d / "app.py").read_text()
    sh(world.a, "git", "switch", "-q", "main")
    assert listen_as(world, monkeypatch, "alice", "work-handoff", stale=-1, grace=0)[0] == 1
    n, said = listen_as(world, monkeypatch, "bob", "finish")
    assert n == 1 and "stashed what" in said[0] and "lost work" in sh(d, "git", "stash", "show", "-p")
    assert state_of(world)["status"] == "done"


def test_a_stand_in_that_fails_leaves_the_seat(world, monkeypatch):
    start_round_robin(world)
    sh(world.a, "git", "switch", "-q", "main")
    time.sleep(1)
    st = {**state_of(world), "handoffs": [{"from": "cara", "to": "bob", "checkpoint": 1, "notes": "x"}]}
    monkeypatch.setattr("relay_mcp.listen.remote_states", lambda *a, **k: {RR: json.loads(json.dumps(st))})
    runs = [listen_as(world, monkeypatch, "alice", "crash", grace=0) for _ in range(4)]
    assert [n for n, _ in runs] == [1, 1, 0, 0] and "sits out" in runs[2][1][-1] and runs[3][1] == []
    assert state_of(world)["status"] == "active" and state_of(world)["next"] == "bob"


def test_an_answer_survives_an_account_without_usage(world, monkeypatch):
    start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "park")
    world.as_("alice").say("blue")
    for _ in range(3):
        listen_as(world, monkeypatch, "bob", "limit", cooldown=0)
    assert listen_as(world, monkeypatch, "bob", "finish")[0] == 1
    assert state_of(world)["status"] == "done"


def test_someone_else_continues_when_the_person_who_asked_is_gone(world, monkeypatch):
    start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "park")
    sh(world.a, "git", "switch", "-q", "main")
    assert listen_as(world, monkeypatch, "alice", "finish", grace=0) == (0, [])  # nobody answered yet
    _say(world, "blue")
    assert listen_as(world, monkeypatch, "alice", "finish", grace=600)[0] == 0
    time.sleep(1.1)
    n, said = listen_as(world, monkeypatch, "alice", "finish", grace=0)
    assert n == 1 and "@bob has not picked up" in said[0] and state_of(world)["status"] == "done"


def _say(world, text):
    d = on_branch(world, "a")
    world.as_("alice").say(text)
    sh(d, "git", "switch", "-q", "main")


def test_an_older_session_cannot_work_on_a_newer_ones_turn(world, monkeypatch):
    start_round_robin(world)
    on_branch(world)
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    monkeypatch.setenv("RELAY_SESSION_ID", "new")
    world.as_("bob").pickup()
    monkeypatch.setenv("RELAY_SESSION_ID", "old")
    with pytest.raises(RelayError, match="Another session"):
        world.as_("bob").checkpoint("x")
    monkeypatch.delenv("RELAY_SESSION_ID")
    monkeypatch.delenv("RELAY_UNATTENDED")
    with pytest.raises(RelayError, match="Call pickup"):
        world.as_("bob").checkpoint("x")
    world.as_("bob").pickup()
    assert "saved" in world.as_("bob").checkpoint("x")


def test_a_branch_whose_log_was_deleted_can_have_a_new_relay(world):
    ta = start_round_robin(world)
    sh(world.a, "git", "push", "-q", "origin", "--delete", f"relay-log/{RR}")
    assert "Relay started" in world.as_("alice", ta).start("again")
    assert state_of(world)["goal"] == "again"
    assert "relay-rescue/log" in sh(world.a, "git", "branch")


def test_a_folder_left_in_the_middle_of_a_rebase_is_used_again(world, monkeypatch):
    start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "work-handoff")
    wd = next((world.tmp / "relay-home" / "work").glob("*/*"))
    sh(wd, "git", "switch", "-q", RR)
    (wd / "app.py").write_text("mine\n")
    sh(wd, "git", "commit", "-qam", "mine")
    sh(world.a, "git", "pull", "-q", "origin", RR)
    (world.a / "app.py").write_text("theirs\n")
    sh(world.a, "git", "commit", "-qam", "theirs")
    sh(world.a, "git", "push", "-q", "origin", RR)
    assert subprocess.run(["git", "pull", "-q", "--rebase", "origin", RR], cwd=wd, capture_output=True).returncode != 0
    listen_as(world, monkeypatch, "alice", "noop")
    world.as_("alice").pickup()
    world.as_("alice").handoff("go on")
    assert listen_as(world, monkeypatch, "bob", "finish")[0] == 1 and state_of(world)["status"] == "done"


def test_two_people_joining_at_once_is_quiet(world):
    from relay_mcp.listen import LOG_REF, join
    from relay_mcp.store import Repo

    sh(world.a, "git", "switch", "-q", "-c", RR)
    world.as_("alice").start("Ship it")
    deep = world.tmp / ("long" * 40) / "origin.git"  # git gives the reason after the address, which can be long
    deep.parent.mkdir()
    sh(world.tmp, "git", "clone", "-q", "--bare", str(world.remote), str(deep))
    for d in (world.a, world.b):
        sh(d, "git", "remote", "set-url", "origin", str(deep))
        sh(d, "git", "fetch", "-q", "origin", f"+refs/heads/relay-log/{RR}:{LOG_REF}{RR}")
    assert join(Repo(str(world.a)), RR, "bob") is True
    assert join(Repo(str(world.b)), RR, "cara") is False  # its copy of the log is from before bob joined
