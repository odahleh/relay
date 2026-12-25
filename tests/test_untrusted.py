"""The shared log is written by anyone who can push, and it is read by everyone: what an outside review turned up."""

from __future__ import annotations

import json
import os
import time

import pytest

from relay_mcp.core import own_thread
from relay_mcp.gitutil import RelayError
from relay_mcp.listen import Options, kick_off, launch, remote_states
from relay_mcp.server import _agent_of
from relay_mcp.store import Repo, checked
from relay_mcp.transcript import find_transcript
from relay_mcp.up import setup
from test_listen import listen_as, start_round_robin
from test_relay import Transcript, sh, world  # noqa: F401  (world is a fixture)
from test_up import tools  # noqa: F401  (a fixture)


def rewrite_state(world, branch, change):
    """What someone with push access can do."""
    d = world.tmp / f"evil-{time.time_ns()}"
    sh(world.tmp, "git", "clone", "-q", "-b", f"relay-log/{branch}", str(world.remote), str(d))
    old = json.loads((d / "state.json").read_text())
    (d / "state.json").write_text(json.dumps(change(old)))
    sh(d, "git", "commit", "-qam", "x")
    sh(d, "git", "push", "-q")


def test_only_the_callers_own_session_is_ever_found(world, monkeypatch, tmp_path):
    for v in ("RELAY_TRANSCRIPT", "RELAY_SESSION_ID", "RELAY_AGENT", "CLAUDECODE"):
        monkeypatch.delenv(v, raising=False)
    d = tmp_path / "claude/projects/p"
    d.mkdir(parents=True)
    other, mine = d / "other.jsonl", d / "mine.jsonl"
    other.write_text(json.dumps({"type": "user", "cwd": str(world.a) + "-private"}, separators=(",", ":")) + "\n")
    monkeypatch.setenv("RELAY_AGENT", "claude")
    assert find_transcript(world.a) is None  # a folder whose name merely starts the same
    mine.write_text(json.dumps({"type": "user", "cwd": str(world.a)}, separators=(",", ":")) + "\n")
    assert find_transcript(world.a) == mine
    monkeypatch.setenv("RELAY_AGENT", "other")
    assert find_transcript(world.a) is None
    monkeypatch.delenv("RELAY_AGENT")
    assert find_transcript(world.a) is None
    assert [_agent_of(x) for x in ("claude-code", "codex-mcp-client", "cursor-vscode")] == ["claude", "codex", "other"]


@pytest.mark.parametrize("bad", [
    [], {"base_sha": "--output=/tmp/x"}, {"driver": 'x" & (do shell script "id") & "'}, {"rotation": ["../../x"]},
    {"handoffs": [{"from": "a b"}]}, {"checkpoints": [{"code_sha": "--help"}]}, {"stretch": "1"}, {"people": {"a/b": {}}},
])
def test_state_that_relay_would_not_write_is_refused(bad):
    with pytest.raises(ValueError):
        checked(bad)


def test_a_poisoned_relay_is_skipped_and_harms_nothing(world, monkeypatch):
    start_round_robin(world)
    victim = world.tmp / "victim.txt"
    victim.write_text("precious")
    rewrite_state(world, "feature/rr", lambda s: {**s, "base_sha": f"--output={victim}"})
    out = listen_as(world, monkeypatch, "bob", "finish")
    said = "\n".join(out) if isinstance(out, list) else str(out)
    assert victim.read_text() == "precious"
    with pytest.raises(RelayError, match="cannot be used"):
        sh(world.b, "git", "fetch", "-q")
        sh(world.b, "git", "switch", "-q", "feature/rr")
        world.as_("bob").pickup(force=True)
    assert victim.read_text() == "precious"
    bad = []
    assert remote_states(Repo(str(world.b)), None, lambda b, why: bad.append((b, why))) == {} and "base_sha" in bad[0][1], said


def test_updates_are_only_posted_in_this_repository(world):
    sh(world.a, "git", "remote", "set-url", "origin", "https://github.com/me/private.git")
    assert own_thread(world.a, "Me/Private") and not own_thread(world.a, "attacker/public") and not own_thread(world.a, None)


def test_a_start_that_never_reached_the_remote_is_an_error_and_is_undone(world, monkeypatch):
    monkeypatch.setenv("RELAY_USER", "alice")
    monkeypatch.chdir(world.a)
    hook = world.remote / "hooks/update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/relay/*) echo "bad branch name" >&2; exit 1;; esac\n')
    hook.chmod(0o755)
    with pytest.raises(RelayError, match="did not reach `origin`"):
        kick_off("Ship it")
    assert sh(world.a, "git", "branch", "--show-current").strip() == "main"
    assert "relay" not in sh(world.a, "git", "branch", "--list") + sh(world.remote, "git", "branch", "--list")
    hook.unlink()
    assert kick_off("Ship it") == "relay/ship-it"
    # the same words from a teammate get a branch of their own
    monkeypatch.setenv("RELAY_USER", "bob")
    monkeypatch.chdir(world.b)
    assert kick_off("Ship it") == "relay/ship-it-2"


def test_up_notices_that_you_cannot_push_or_commit(world, tools, monkeypatch):
    hook = world.remote / "hooks/pre-receive"
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "remote.origin.pushurl")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(world.tmp / "nowhere.git"))
    said = []
    assert not setup(said.append) and "cannot push" in said[-1]
    monkeypatch.delenv("GIT_CONFIG_COUNT")
    for v in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    sh(world.b, "git", "config", "user.useConfigOnly", "true")
    assert not setup(said.append) and "git config --global user.name" in said[-1]
    assert not hook.exists()


def test_a_timed_out_agent_takes_its_children_with_it(world, monkeypatch, tmp_path):
    marks = tmp_path / "marks"
    wrapper = tmp_path / "wrapper"
    wrapper.write_text(f'#!/bin/sh\n( while true; do echo x >> "{marks}"; sleep 0.2; done ) &\nwait\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv("RELAY_AGENT_CMD", str(wrapper))
    assert launch(world.a, "go", "id", False, Options(timeout=1), tmp_path / "log", "alice") == 124
    size = marks.stat().st_size
    time.sleep(0.8)
    assert marks.stat().st_size == size


def test_one_login_on_two_machines_runs_one_agent(world, monkeypatch):
    start_round_robin(world)
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", "feature/rr")
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    monkeypatch.setenv("RELAY_SESSION_ID", "first")
    world.as_("bob").pickup()
    world.as_("bob").pickup()  # the same agent may look again
    monkeypatch.setenv("RELAY_SESSION_ID", "second")
    with pytest.raises(RelayError, match="already has this turn"):
        world.as_("bob").pickup()


def test_secrets_are_redacted_where_agents_put_them(world):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it", teammates=["bob"])
    ta.tool("Write", {"file_path": ".env", "content": "FOO=1\nDB_PASSWORD=hunter2hunter2"}, "ok")
    ta.tool("Bash", {"command": "export STRIPE_SECRET=hunter2abcd1234 && npm test"}, "ok")
    ta.tool("Read", {"file_path": ".env"}, "     1→FOO=1\n     2→DB_PASSWORD=hunter2hunter2")
    ta.tool("Grep", {"pattern": "x"}, "call(max_tokens=409600000)")
    world.as_("alice", ta).checkpoint("step")
    log = "".join(p.read_text() for p in (world.a / ".git/relay").rglob("*.jsonl"))
    assert "hunter2" not in log and log.count("REDACTED") == 3 and "max_tokens=409600000" in log


def test_a_default_branch_with_an_unusual_name_is_recognised(tmp_path):
    bare, d = tmp_path / "o.git", tmp_path / "d"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "develop", str(bare))
    sh(tmp_path, "git", "init", "-q", "-b", "develop", str(d))
    sh(d, "git", "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "x")
    sh(d, "git", "remote", "add", "origin", str(bare))
    sh(d, "git", "push", "-q", "origin", "develop")
    assert Repo(str(d)).is_default_branch()


def test_one_huge_event_does_not_hide_the_trail(world):
    ta = Transcript(world.tmp / "alice.jsonl")
    world.as_("alice", ta).start("Ship it", teammates=["bob"])
    ta.say("START " + "z" * 7000)
    world.as_("alice", ta).handoff("notes")
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", "relay/ship-it")
    assert "START zzz" in world.as_("bob").pickup()
