"""Agents relay knows nothing about: everything goes through shell commands, and turns are timed."""

from __future__ import annotations

import os
import sys
import time

import pytest

from relay_mcp import cli
from relay_mcp.listen import Options, custom_command, kick_off, run_once
from relay_mcp.store import Repo
from relay_mcp.transcript import find_transcript
from test_listen import state_of
from test_relay import sh, world  # noqa: F401  (world is a fixture)

SCRIPT = """#!/bin/sh
R="%s -m relay_mcp.cli"
$R pickup > "$OUT/pickup-$RELAY_USER" || exit 1
echo "# by $RELAY_USER" >> app.py
if [ "$RELAY_USER" = alice ]; then echo "did A; next B" | $R end handoff --notes -; else $R end finished --notes "all done"; fi
"""


def test_two_unknown_agents_finish_a_relay(world, monkeypatch, tmp_path):
    agent = tmp_path / "anyagent"
    agent.write_text(SCRIPT % sys.executable)
    agent.chmod(0o755)
    for v in ("RELAY_AGENT_CMD", "RELAY_TRANSCRIPT", "RELAY_AGENT", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("OUT", str(tmp_path))
    before = sh(world.a, "git", "branch", "--show-current")

    def poll(who, repo):
        monkeypatch.setenv("RELAY_USER", who)
        monkeypatch.setenv("RELAY_HOME", str(tmp_path / f"home-{who}"))
        said = []
        run_once(Repo(str(repo)), Options(agent=f"{agent} run"), said.append)
        return "\n".join(said)

    monkeypatch.setenv("RELAY_USER", "alice")
    monkeypatch.chdir(world.a)
    if sh(world.a, "git", "status", "--porcelain").strip():
        sh(world.a, "git", "stash", "-u")
    branch = kick_off("Ship it", 1)  # a turn that is used up at once
    assert sh(world.a, "git", "branch", "--show-current") == before or branch == before.strip()
    # nobody has joined, so alice's agent is first; bob joins while it is alice's turn or right after
    assert "it is your turn" in poll("alice", world.a)
    out = poll("bob", world.b)
    assert "finished" in out, out
    assert "did A; next B" in (tmp_path / "pickup-bob").read_text()
    assert state_of(world, branch)["status"] == "done"


def test_the_prompt_goes_where_the_agent_wants_it():
    assert custom_command("x run -p", "go")[:3] == ["x", "run", "-p"] and custom_command("x -p", "go")[-1].startswith("go")
    cmd = custom_command("x --msg={prompt} --yes", "go")
    assert cmd[1].startswith("--msg=go") and "checkpoint" in cmd[1] and cmd[-1] == "--yes"


def test_a_turn_without_usage_data_is_timed(world, monkeypatch):
    r = world.as_("alice")
    r.start("Ship it", teammates=["bob"])
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    monkeypatch.setenv("RELAY_AGENT", "other")
    monkeypatch.delenv("RELAY_TRANSCRIPT", raising=False)
    assert find_transcript(world.a) is None
    r = world.as_("alice")
    r._lb().pop("pinned", None)
    r._lb().update(transcripts=[])
    line, frac = r.budget_status(r._load())
    assert "of 10 minutes" in line and frac < 1
    r._lb()["started_at"] = "2020-01-01T00:00:00+00:00"
    assert "QUANTUM REACHED" in r.budget_status(r._load())[0]


def test_starting_from_the_terminal_leaves_uncommitted_work_alone(world, monkeypatch, capsys):
    monkeypatch.setenv("RELAY_USER", "alice")
    monkeypatch.chdir(world.a)
    (world.a / "app.py").write_text("wip\n")
    with pytest.raises(Exception, match="uncommitted"):
        kick_off("Ship it")
    assert (world.a / "app.py").read_text() == "wip\n"
