"""One-command setup, and what the first battle test turned up."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from relay_mcp import cli
from relay_mcp.listen import AUTH_RE, LIMIT_RE, cannot_start
from relay_mcp.scrub import scrub
from relay_mcp.up import setup
from test_listen import listen_as, start_round_robin, state_of
from test_relay import Transcript, sh, world  # noqa: F401  (world is a fixture)


@pytest.fixture
def tools(world, monkeypatch, tmp_path):
    """Stand-ins for `claude` and `gh`; calls are recorded."""
    d = tmp_path / "bin"
    d.mkdir()
    log = tmp_path / "calls.log"

    def make(name, body):
        f = d / name
        f.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{body}\n')
        f.chmod(0o755)

    make("gh", "echo octo")
    make("claude", 'case "$*" in "auth status") echo \'{"loggedIn": true}\';; "mcp get relay") exit 1;; esac')
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("RELAY_USER", raising=False)
    monkeypatch.chdir(world.b)
    return type("T", (), {"make": staticmethod(make), "calls": staticmethod(lambda: log.read_text())})


def run_setup():
    said: list[str] = []
    return setup(said.append), "\n".join(said)


def test_up_registers_the_tools_and_says_what_to_do(world, tools):
    good, out = run_setup()
    assert good and "@octo" in out and "Start a relay: <what you want done>" in out
    assert "claude mcp add relay -- uvx --from" in tools.calls()


def test_up_stops_with_the_fix(world, tools, monkeypatch, tmp_path):
    tools.make("claude", 'echo \'{"loggedIn": false}\'; exit 1')
    good, out = run_setup()
    assert not good and "claude auth login" in out and "mcp add" not in tools.calls()
    sh(world.b, "git", "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    good, out = run_setup()
    assert not good and "cannot reach `origin`" in out
    sh(world.b, "git", "remote", "remove", "origin")
    good, out = run_setup()
    assert not good and "git remote add origin" in out
    monkeypatch.chdir(tmp_path)
    good, out = run_setup()
    assert not good and "not a git repository" in out


def test_up_works_when_claude_does_not_report_its_login(world, tools):
    tools.make("claude", 'case "$*" in "auth status") echo "unknown command"; exit 1;; esac')
    good, out = run_setup()
    assert good and "already in Claude Code" in out


def test_limit_and_login_messages():
    for s in ("You've hit your limit · resets 3pm", "You've hit your session limit · resets 3pm", "You've hit your weekly limit",
              "You've hit your org's monthly spend limit", "5-hour limit reached", "Claude usage limit reached."):
        assert LIMIT_RE.search(s) and not AUTH_RE.search(s), s
    for s in ("Failed to authenticate: OAuth session expired and could not be refreshed", "Not logged in · Please run /login"):
        assert cannot_start(1, s) and not LIMIT_RE.search(s), s
    assert "not installed" in cannot_start(127, "")
    assert not cannot_start(1, "Traceback: something else")


def test_a_logged_out_teammate_is_skipped_not_parked(world, monkeypatch):
    start_round_robin(world)
    n, said = listen_as(world, monkeypatch, "bob", "logged-out")
    st = state_of(world)
    assert n == 1 and st["status"] == "active" and st["next"] == "alice"
    assert any("not logged in" in s and "claude auth login" in s for s in said)
    assert listen_as(world, monkeypatch, "bob", "logged-out")[0] == 0


def test_a_logged_out_person_working_alone_waits(world, monkeypatch):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it")
    world.as_("alice", ta).handoff("whoever is around")
    for expected in (1, 0, 0, 0):
        assert listen_as(world, monkeypatch, "bob", "logged-out")[0] == expected
    st = json.loads(sh(world.remote, "git", "show", "relay-log/relay/ship-it:state.json"))
    assert st["status"] == "active"


def test_someone_who_just_joined_can_steer_from_any_branch(world, monkeypatch, capsys):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it")
    listen_as(world, monkeypatch, "bob", "noop")
    monkeypatch.chdir(world.b)  # still on main
    assert cli.main(["say", "use an index"]) == 0
    assert capsys.readouterr().out.strip() == "Sent."
    assert cli.main(["status"]) == 0
    assert "@alice → @bob" in capsys.readouterr().out
    assert "use an index" in world.as_("alice", ta).checkpoint("a step")


def test_listener_says_when_a_relay_finished_elsewhere(world, monkeypatch):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it")
    listen_as(world, monkeypatch, "bob", "noop")
    world.as_("alice", ta).finish("all done")
    assert "finished by @alice" in listen_as(world, monkeypatch, "bob", "noop")[1][0]
    assert listen_as(world, monkeypatch, "bob", "noop") == (0, [])


def test_losing_a_race_to_join_is_quiet_and_retried(world, monkeypatch):
    world.as_("alice", Transcript(world.tmp / "alice.jsonl")).start("Ship it")
    hook = world.remote / "hooks" / "update"
    hook.write_text("#!/bin/sh\necho 'error: cannot lock ref' >&2\nexit 1\n")
    hook.chmod(0o755)
    assert listen_as(world, monkeypatch, "bob", "noop") == (0, [])
    hook.unlink()
    assert "joined" in listen_as(world, monkeypatch, "bob", "noop")[1][0]


def test_status_without_a_relay_says_how_to_start(world, monkeypatch, capsys):
    world.as_("bob")
    monkeypatch.chdir(world.b)
    assert cli.main(["status"]) == 1
    assert "Start a relay: <goal>" in capsys.readouterr().err


def test_recall_searches_long_commands(world):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it")
    ta.tool("Bash", {"command": "x = 1\n" * 400 + "# unescaping is ambiguous\n"}, "ok")
    r = world.as_("alice", ta)
    r.checkpoint("a step")
    assert "tool_use Bash" in r.recall("unescaping is ambiguous")
    assert "tool_use Bash" in r.recall("ambiguous unescaping")  # word order does not matter
    assert "No matches" in r.recall("ambiguous elephants")


def test_quoted_secrets_and_home_folder_stay_out_of_the_log(world, monkeypatch):
    for s in ('{"password": "hunter2hunter2"}', 'const apiKey = "hunter2hunter2"', r'{\"client_secret\": \"hunter2hunter2\"}', "db_password='hunter2hunter2'"):
        assert "hunter2" not in scrub(s), s
    for s in ('if password == "correcthorse":', 'tokens = "some words here"', '"max_tokens": 4096'):
        assert scrub(s) == s
    monkeypatch.setenv("HOME", "/Users/someone")
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it")
    ta.tool("Read", {"file_path": "/Users/someone/code/app.py"}, "from /Users/someone/code")
    r = world.as_("alice", ta)
    r.checkpoint("a step")
    log = "".join(p.read_text() for p in r.store.segments())
    assert "~/code/app.py" in log and "/Users/someone" not in log


def test_agents_still_get_the_server_from_a_bare_command(world):
    p = subprocess.run([sys.executable, "-m", "relay_mcp.cli"], cwd=world.a, input="", capture_output=True, text=True, timeout=20)
    assert p.returncode == 0 and p.stdout == ""
