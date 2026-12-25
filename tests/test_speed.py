"""What makes relay feel quick: few git calls, short waits, and something on the screen."""

from __future__ import annotations

import json

import pytest

from relay_mcp import gitutil, listen, store
from relay_mcp.listen import Options, _progress, pause, remote_states, send_pending
from relay_mcp.store import Repo
from relay_mcp.up import project_commands
from test_listen import listen_as, start_round_robin
from test_relay import sh, world  # noqa: F401  (a fixture)
from test_up import run_setup, tools  # noqa: F401  (a fixture)


@pytest.fixture
def calls(monkeypatch):
    seen: list[str] = []

    def counting(real):
        def counted(cwd, *args, **kw):
            seen.append(" ".join(map(str, args)))
            return real(cwd, *args, **kw)
        return counted

    for module in (listen, store):
        monkeypatch.setattr(module, "git", counting(gitutil.git))
        monkeypatch.setattr(module, "git_alone", counting(gitutil.git_alone))
    return seen


def test_looking_again_costs_the_same_however_many_relays_there_were(world, calls):
    for n in range(3):
        sh(world.a, "git", "switch", "-q", "main")
        world.as_("alice").start(f"task {n}")
        world.as_("alice").finish("done")
    repo = Repo(str(world.a))
    first = remote_states(repo)
    send_pending(repo, print)
    calls.clear()
    assert remote_states(repo) == first and len(first) == 3
    send_pending(repo, print)
    assert len(calls) == 3  # one fetch and two lists of refs


def test_a_deleted_log_is_forgotten(world):
    start_round_robin(world)
    repo = Repo(str(world.b))
    assert "feature/rr" in remote_states(repo)
    sh(world.remote, "git", "branch", "-D", "relay-log/feature/rr")
    assert remote_states(repo) == {}


def test_the_wait_is_short_only_while_a_relay_of_mine_runs(world):
    repo, opts = Repo(str(world.b)), Options()
    remote_states(repo)
    assert pause(opts, repo.me(), repo) == 30
    start_round_robin(world)
    world.as_("bob")
    remote_states(repo)
    assert pause(opts, "bob", repo) == 6 and pause(opts, "stranger", repo) == 30
    assert pause(Options(interval=2), "bob", repo) == 2


def test_starting_never_writes_the_project_out_a_second_time(world, calls):
    world.as_("alice").start("x")
    assert any("--no-checkout" in c for c in calls)
    files = sh(world.remote, "git", "ls-tree", "-r", "--name-only", "relay-log/relay/x")
    assert "state.json" in files and "app.py" not in files


def test_a_checkpoint_with_findings_is_one_push(world, calls):
    r = world.as_("alice")
    r.start("x")
    calls.clear()
    findings = [{"question": f"q{n}", "finding": "f", "files": []} for n in range(3)]
    world.as_("alice").checkpoint("rewrote the tokenizer to stream", findings=findings)
    assert sum(c.startswith("push") for c in calls) == 1
    assert "q2" in sh(world.remote, "git", "log", "-p", "relay-log/relay/x")
    assert "rewrote the tokenizer" in world.as_("alice").recall("tokenizer")


def test_the_agents_checkpoints_are_shown_as_they_land(world):
    r = world.as_("alice")
    r.start("x")
    said = []
    tick = _progress(Repo(str(world.a)), "relay/x", {"checkpoints": []}, lambda event, branch, text: said.append(text))
    tick()
    world.as_("alice").checkpoint("tests pass now")
    tick(), tick()
    assert len(said) == 1 and "tests pass now" in said[0]


def test_someone_who_arrives_between_two_turns_joins_at_once(world, monkeypatch):
    from relay_mcp.listen import kick_off

    monkeypatch.chdir(world.a)
    monkeypatch.setenv("RELAY_USER", "alice")
    kick_off("x")
    assert "joined" in listen_as(world, monkeypatch, "bob", "noop")[1][0]


def test_up_says_how_to_let_the_agent_run_this_projects_tests(world, tools):
    (world.b / "package.json").write_text(json.dumps({"scripts": {"test": "x"}}))
    (world.b / "package-lock.json").write_text("{}")
    assert project_commands(world.b) == ("npm ci", "npm test")
    assert '--setup "npm ci" --allow "npm test"' in run_setup()[1]


def test_every_option_reaches_the_listener_as_given(world, tools, monkeypatch):
    from relay_mcp import cli

    got = []
    monkeypatch.setattr(listen, "listen", lambda opts, **kw: got.append(opts) or 0)
    words = "--interval 1 --grace 2 --stale 3 --cooldown 4 --timeout 5 --max-turn 6 --on-event e --permission-mode p --agent claude --allow a --allow b --setup s --full --named-only --agent-args"
    assert cli.main(["listen", *words.split(), "--model x"]) == 0
    assert got[0] == Options(
        interval=1, grace=2, stale=3, cooldown=4, timeout=5, max_turn=6, on_event="e", permission_mode="p", agent="claude",
        allow=["a", "b"], setup="s", full=True, named_only=True, agent_args=["--model", "x"],
    )
    assert cli.main(["listen"]) == 0 and got[1] == Options()


def test_the_whole_path_from_the_command_line_to_a_finished_relay(world, tools, monkeypatch, capsys):
    """Nothing replaced but the agent itself: `relay up "<goal>"` in a terminal, with a stand-in `claude`."""
    import sys

    from relay_mcp import cli

    tools.make("claude", f'''case "$*" in
"auth status") echo '{{"loggedIn": true}}';;
"mcp get relay") exit 0;;
-p*) {sys.executable} -m relay_mcp.cli pickup && echo "x = 1" > made.py && {sys.executable} -m relay_mcp.cli end finished --notes "made it";;
esac''')
    monkeypatch.chdir(world.a)
    assert cli.main(["up", "make", "it", "--once"]) == 0
    out = capsys.readouterr().out
    assert "the relay is finished" in out and "made it" in out, out
    assert "x = 1" in sh(world.remote, "git", "show", "relay/make-it:made.py")
