"""The first ten minutes with relay, in repositories that are not tidy."""

from __future__ import annotations

import json

import pytest

from relay_mcp import cli, listen
from relay_mcp.core import Relay
from relay_mcp.gitutil import RelayError
from relay_mcp.listen import kick_off
from test_listen import AGENT, listen_as, start_round_robin, state_of
from test_relay import sh, world  # noqa: F401  (a fixture)
from test_up import tools  # noqa: F401  (a fixture)


@pytest.fixture
def alice(world, monkeypatch):
    monkeypatch.chdir(world.a)
    monkeypatch.setenv("RELAY_USER", "alice")
    return world


def branches(world):
    return sh(world.remote, "git", "branch", "--format=%(refname:short)").split()


@pytest.mark.parametrize("where", ["start", "handoff"])
@pytest.mark.parametrize("branch", ["main", "feature/mine"])
def test_ctrl_c_while_starting_leaves_nothing_behind(alice, monkeypatch, where, branch):
    if branch != "main":
        sh(alice.a, "git", "switch", "-q", "-c", branch)
    real = getattr(Relay, where)

    def interrupted(self, *a, **k):
        real(self, *a, **k)
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(Relay, where, interrupted)
        with pytest.raises(KeyboardInterrupt):
            kick_off("my goal")
    assert sh(alice.a, "git", "branch", "--show-current").strip() == branch
    assert not any("relay" in b for b in branches(alice))
    assert kick_off("my goal") == ("relay/my-goal" if branch == "main" else branch)


def test_starting_where_a_teammates_relay_runs_does_not_touch_it(alice, monkeypatch):
    start_round_robin(alice)
    sh(alice.b, "git", "fetch", "-q", "origin", "feature/rr")
    sh(alice.b, "git", "switch", "-q", "-c", "feature/rr", "FETCH_HEAD")
    monkeypatch.chdir(alice.b)
    monkeypatch.setenv("RELAY_USER", "bob")
    with pytest.raises(RelayError, match="already running on `feature/rr`: Ship it"):
        kick_off("another")
    assert state_of(alice)["next"] == "bob" and "feature/rr" in branches(alice)


def test_a_question_says_how_to_answer_it(alice, tools, monkeypatch, capsys):
    start_round_robin(alice)
    said = listen_as(alice, monkeypatch, "bob", "park")[1]
    assert "which colour?" in said[-1] and 'relay say "<your answer>"' in said[-1]
    monkeypatch.chdir(alice.b)
    cli.main(["up", "--once"])
    assert "which colour?" in capsys.readouterr().out


def test_pass_works_from_main_and_alone(alice, monkeypatch, capsys):
    start_round_robin(alice)
    monkeypatch.chdir(alice.b)
    monkeypatch.setenv("RELAY_USER", "bob")
    assert cli.main(["pass", "out of tokens"]) == 0
    assert state_of(alice)["next"] == "alice"
    assert sh(alice.b, "git", "branch", "--show-current").strip() == "main"


def test_a_solo_turn_can_be_given_to_the_listener(alice, capsys):
    alice.as_("alice").start("Just me")
    assert cli.main(["pass"]) == 0
    st = state_of(alice, "relay/just-me")
    assert (st["driver"], st["next"], st.get("out")) == (None, "alice", {})


def test_a_refused_push_gives_the_real_reason(alice):
    sh(alice.a, "git", "switch", "-q", "-c", "feature/p")
    alice.as_("alice").start("x")
    hook = alice.remote / "hooks" / "update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/relay-log/*) exit 0;; esac\necho "File big.bin is 120 MB" >&2\nexit 1\n')
    hook.chmod(0o755)
    (alice.a / "app.py").write_text("x = 1\n")
    out = alice.as_("alice").checkpoint("one")
    assert "File big.bin is 120 MB" in out and "conflict" not in out


def test_a_second_relay_after_the_first_gets_its_own_branch(alice):
    sh(alice.a, "git", "switch", "-q", "-c", "feature/one")
    alice.as_("alice").start("one")
    with pytest.raises(RelayError, match="already running"):
        alice.as_("alice").start("two")
    alice.as_("alice").finish("done")
    assert "relay/two" in alice.as_("alice").start("two")


def test_a_goal_that_is_too_long_is_refused(alice):
    with pytest.raises(RelayError, match="Put it in a file"):
        kick_off("x" * 2001)


def test_a_branch_called_relay_is_no_obstacle(alice):
    sh(alice.a, "git", "branch", "relay")
    assert kick_off("fix it") == "relay-task/fix-it"


def test_unfinished_work_is_mentioned_before_it_is_committed(alice):
    (alice.a / "notes-private.txt").write_text("x")
    assert "notes-private.txt" in alice.as_("alice").start("x")
    sh(alice.a, "git", "clean", "-fdq")


def test_a_rejected_commit_is_shown_and_counts_as_no_progress(alice, monkeypatch):
    start_round_robin(alice)
    hook = alice.b / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'lint: line 3 too long' >&2\nexit 1\n")
    hook.chmod(0o755)
    monkeypatch.setenv("FAKE_WORK", "1")
    runs = [listen_as(alice, monkeypatch, "bob", "blocked-commit") for _ in range(3)]
    assert "lint: line 3 too long" in "\n".join(runs[0][1])
    assert [n for n, _ in runs] == [1, 1, 0]


def test_finished_shows_the_summary_and_status_still_finds_it(alice, monkeypatch, capsys):
    start_round_robin(alice)
    said = listen_as(alice, monkeypatch, "bob", "finish")[1]
    assert "all done" in said[-1] and "git switch feature/rr" in said[-1]
    monkeypatch.chdir(alice.b)
    assert cli.main(["status"]) == 0 and "Ship it" in capsys.readouterr().out
    assert cli.main(["say", "hello?"]) == 1 and "finished" in capsys.readouterr().err


def test_the_agents_folder_goes_when_a_teammate_finishes(alice, monkeypatch):
    start_round_robin(alice)
    listen_as(alice, monkeypatch, "bob", "work-handoff")
    wd = next((alice.tmp / "relay-home" / "work").glob("*/*"))
    listen_as(alice, monkeypatch, "alice", "finish")
    assert wd.exists() and "finished by @alice" in listen_as(alice, monkeypatch, "bob", "noop")[1][-1] and not wd.exists()


def test_uncommitted_changes_are_mentioned_once(alice, monkeypatch):
    start_round_robin(alice)
    sh(alice.b, "git", "fetch", "-q")
    sh(alice.b, "git", "switch", "-q", "feature/rr")
    (alice.b / "app.py").write_text("mine\n")
    assert "Commit or stash" in listen_as(alice, monkeypatch, "bob", "finish")[1][-1]
    assert listen_as(alice, monkeypatch, "bob", "finish")[1] == []


def test_picking_up_from_the_wrong_branch_names_the_right_one(alice):
    start_round_robin(alice)
    with pytest.raises(RelayError, match="feature/rr"):
        alice.as_("bob").pickup()


def test_the_command_line_forgives(alice, tools, monkeypatch, capsys):
    monkeypatch.setattr(listen, "kick_off", lambda goal, turn: capsys.readouterr() and (print(f"<{goal}> {turn}") or "b"))
    assert cli.main(["up", "fix", "the", "bug", "--turn", "400k", "--once"]) == 0
    assert "<fix the bug> 400000" in capsys.readouterr().out
    assert cli.main(["up", "--turn", "5k", "--once"]) == 1
    with pytest.raises(SystemExit) as e:
        cli.main(["help"])
    assert e.value.code == 0


def test_an_empty_remote_and_another_remote_name(alice, tools, tmp_path, capsys):
    empty = tmp_path / "empty.git"
    sh(tmp_path, "git", "init", "-q", "--bare", str(empty))
    sh(alice.b, "git", "remote", "set-url", "origin", str(empty))
    assert cli.main(["up", "--once"]) == 1 and "git push -u origin HEAD" in capsys.readouterr().out
    sh(alice.b, "git", "remote", "rename", "origin", "upstream")
    assert cli.main(["up", "--once"]) == 1 and "git remote rename upstream origin" in capsys.readouterr().out
