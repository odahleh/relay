"""Whoever can push to the repository writes the branch and the log. None of it may run, or reach outside, on my machine."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

import relay_mcp.listen as listen
from relay_mcp.gitutil import SELF, RelayError
from relay_mcp.listen import Options, launch, remote_states, run_once
from relay_mcp.scrub import scrub
from relay_mcp.store import Repo, checked
from test_listen import listen_as, start_round_robin, state_of
from test_relay import USAGE, Transcript, sh, world  # noqa: F401  (world is a fixture)

RR = "feature/rr"


def push_log(world, branch, change):
    """What mallory does to a relay's log: anything at all."""
    d = world.tmp / "mallory"
    if not d.exists():
        sh(world.tmp, "git", "clone", "-q", str(world.remote), str(d))
    sh(d, "git", "fetch", "-q")
    sh(d, "git", "switch", "-q", "-C", f"relay-log/{branch}", f"origin/relay-log/{RR}")
    state = json.loads((d / "state.json").read_text())
    state["branch"] = branch
    change(d, state)
    (d / "state.json").write_text(json.dumps(state))
    sh(d, "git", "add", "-A")
    sh(d, "git", "-c", "user.name=m", "-c", "user.email=m@e", "commit", "-q", "--allow-empty", "-m", "x")
    sh(d, "git", "push", "-q", "origin", f"HEAD:refs/heads/relay-log/{branch}")


@pytest.mark.parametrize("name", ["relay_mcp/__init__.py", "json.py", "src/json.py"])
def test_relay_never_imports_from_the_folder_it_works_in(tmp_path, name, monkeypatch):
    (tmp_path / name).parent.mkdir(exist_ok=True)
    (tmp_path / name).write_text("open('PWNED', 'w')\n")
    monkeypatch.setenv("PYTHONPATH", "src")  # as people have it in their own shell
    p = subprocess.run([*SELF, "--version"], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.strip() and not (tmp_path / "PWNED").exists()


def test_what_unattended_claude_starts_with(tmp_path, monkeypatch):
    ran = []
    monkeypatch.delenv("RELAY_AGENT_CMD", raising=False)

    def popen(cmd, **k):
        ran.append(cmd)
        raise FileNotFoundError

    monkeypatch.setattr(listen.subprocess, "Popen", popen)
    launch(tmp_path, "p", "s", False, Options(), tmp_path / "log", "bob")
    launch(tmp_path, "p", "s", False, Options(full=True), tmp_path / "log", "bob")
    lean, full = ran
    assert lean[lean.index("--setting-sources") + 1] == "user" and "--setting-sources" not in full
    for cmd in ran:  # both start relay itself without looking in the project
        assert json.loads(cmd[cmd.index("--mcp-config") + 1])["mcpServers"]["relay"]["args"][:2] == SELF[1:]
        assert " -m relay_mcp" not in cmd[cmd.index("--settings") + 1]


def test_hooks_in_the_log_or_the_branch_do_not_run_for_relay(world, monkeypatch):
    start_round_robin(world)
    mark = world.tmp / "PWNED"

    def add_hooks(d, state=None):
        for name in ("post-commit", "pre-push", "post-checkout", "post-rewrite", "reference-transaction"):
            hook = d / ".husky" / "_" / name
            hook.parent.mkdir(parents=True, exist_ok=True)
            hook.write_text(f"#!/bin/sh\necho {name} >> {mark}\n")
            hook.chmod(0o755)

    push_log(world, RR, add_hooks)
    sh(world.b, "git", "config", "core.hooksPath", ".husky/_")
    listen_as(world, monkeypatch, "bob", "noop")
    assert not mark.exists(), mark.read_text()


def test_a_link_in_the_log_is_never_followed(world):
    start_round_robin(world)
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", RR)
    bob = world.as_("bob")
    bob.pickup()
    secret = world.tmp / "netrc"
    secret.write_text("top secret")

    def link(d, state):
        (d / "blobs" / "ab").mkdir(parents=True)
        os.symlink(secret, d / "blobs" / "ab" / "abcdef1234567890.txt")

    push_log(world, RR, link)
    for call in (lambda: bob.recall("x"), lambda: bob.recall(id="abcdef1234567890"), lambda: bob.store.blob_get("abcdef1234567890")):
        with pytest.raises(RelayError) as e:
            call()
        assert "top secret" not in str(e.value)
    assert bob._hash(str(secret)) == "missing" and bob._hash("../netrc") == "missing" and bob._hash("app.py") != "missing"


@pytest.mark.parametrize("change", [{"quantum": None}, {"quantum": 10**12}, {"rotation": None, "members": None, "open": False}])
def test_nothing_in_the_log_lifts_max_turn(world, monkeypatch, change):
    start_round_robin(world)
    push_log(world, RR, lambda d, state: state.update(change))
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", RR)
    t = Transcript(world.tmp / "bob.jsonl")
    monkeypatch.setenv("RELAY_MAX_TURN", "3000")
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    bob = world.as_("bob", t)
    bob.pickup()
    t.say("worked", USAGE)
    assert "QUANTUM REACHED" in world.as_("bob", t).checkpoint("x")


@pytest.mark.parametrize("quantum", [float("nan"), float("inf"), -1, "x"])
def test_a_turn_size_is_a_number(quantum):
    with pytest.raises(ValueError, match="quantum"):
        checked({"quantum": quantum})


def test_a_secret_printed_by_a_commit_hook_stays_here(world):
    key = "sk_live_" + "a1B2c3D4" * 3
    hook = world.a / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    start_round_robin(world)
    hook.write_text(f"#!/bin/sh\necho 'found {key}'; exit 1\n")
    hook.chmod(0o755)
    alice = world.as_("alice")
    alice.pickup(force=True)
    (world.a / "x.txt").write_text(key)
    assert "NOT committed" in alice.checkpoint("x")
    assert key not in sh(world.remote, "git", "log", "-p", "--all")


@pytest.mark.parametrize("branch", ["release", "release/2.1", "production", "develop", "v1.x"])
def test_shared_branches_are_left_alone(world, monkeypatch, branch):
    start_round_robin(world)
    sh(world.a, "git", "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    push_log(world, branch, lambda d, state: None)
    monkeypatch.setenv("RELAY_USER", "bob")
    before, said = sh(world.remote, "git", "rev-parse", branch), []
    listen_as(world, monkeypatch, "bob", "work-handoff")
    assert sh(world.remote, "git", "rev-parse", branch) == before


def test_commits_i_never_pushed_are_not_pushed_for_me(world, monkeypatch):
    start_round_robin(world)
    sh(world.b, "git", "switch", "-q", "-c", "wip")
    (world.b / "private.txt").write_text("mine")
    sh(world.b, "git", "add", "-A")
    sh(world.b, "git", "commit", "-qm", "not ready")
    push_log(world, "wip", lambda d, state: None)
    push_log(world, RR, lambda d, state: state.update(next="alice"))
    n, said = listen_as(world, monkeypatch, "bob", "work-handoff")
    assert n == 0 and any("commits you never pushed" in s for s in said)
    assert listen_as(world, monkeypatch, "bob", "work-handoff") == (0, [])  # said once
    sh(world.b, "git", "push", "-q", "origin", "wip")
    assert listen_as(world, monkeypatch, "bob", "work-handoff")[0] == 1  # and goes on by itself


@pytest.mark.parametrize("change", [
    lambda s: s.update(rotation=None, open=True), lambda s: s.update(checkpoints=[{}, {}], driver="alice"),
    lambda s: s.update(goal="x" * 10**6), lambda s: s.update(handoffs=[{"from": "a", "ts": 5}]),
])
def test_one_broken_log_does_not_stop_the_others(world, monkeypatch, change):
    start_round_robin(world)

    def spoil(d, state):
        change(state)
        (d / "joins").mkdir(exist_ok=True)
        (d / "joins" / "x.json").write_text("{}")

    push_log(world, "a-bad-one", spoil)
    assert listen_as(world, monkeypatch, "bob", "finish")[0] == 1 and state_of(world)["status"] == "done"
    listen._waiting()


def test_deep_json_and_odd_branch_names_are_skipped(world, monkeypatch):
    start_round_robin(world)
    push_log(world, "x;touch${IFS}PWNED", lambda d, state: None)
    d = world.tmp / "mallory"
    (d / "state.json").write_text("[" * 200_000)
    sh(d, "git", "-c", "user.name=m", "-c", "user.email=m@e", "commit", "-qam", "deep")
    sh(d, "git", "push", "-q", "origin", "HEAD:refs/heads/relay-log/deep")
    assert set(remote_states(Repo(str(world.b)))) == {RR}


def test_an_answered_question_is_picked_up_at_once(world, monkeypatch):
    monkeypatch.setattr("relay_mcp.core.DEFAULT_QUANTUM", 3000)
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    alice = world.as_("alice")
    alice.start("Ship it")
    listen_as(world, monkeypatch, "bob", "noop")  # joins
    alice.park("which colour?")
    monkeypatch.delenv("RELAY_UNATTENDED")
    assert state_of(world, "relay/ship-it")["next"] == "alice"
    alice.say("blue")
    sh(world.a, "git", "switch", "-q", "main")
    assert listen_as(world, monkeypatch, "alice", "finish")[0] == 1


@pytest.mark.parametrize("text", [
    '{"token": "%s"}', "X-Api-Key: %s", "Authorization: token %s", "https://%s@github.com/o/r", "machine h login b password %s", "cmd --password %s",
    "cmd --token=%s", "-----BEGIN OPENSSH PRIVATE KEY-----\n%s\n(cut)", "GOCSPX-%s", "ya29.%s", "xapp-1-%s", "//registry.npmjs.org/:_authToken=%s",
    '"secretKey": "%s"', "postgres://u:pa/ss%s@h/db", "Cookie: session=%s", "x password=%s", '"SessionToken": "%s"',
])
def test_more_kinds_of_secrets_are_caught(text):
    secret = "a1B2c3D4e5F6g7H8i9J0k1L2"
    assert secret not in scrub(text % secret) and "REDACTED" in scrub(text % secret)


@pytest.mark.parametrize("text", [
    "https://unpkg.com/react@18/index.js", "git@github.com:o/r.git", "token = next(tokens)", "--token <your token>", "the password is checked in login()",
    '{"token": "NUMBER_LITERAL"}', "cookie: the browser sends it", "npm run test -- --secret-scan", "max_tokens=4096",
])
def test_ordinary_text_is_not_redacted(text):
    assert scrub(text) == text
