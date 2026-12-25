"""Whoever can push to the repository writes the branch and the log. None of it may run, or reach outside, on my machine."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

import pytest

import relay_mcp.gitutil as gitutil
import relay_mcp.listen as listen
from relay_mcp.gitutil import SELF, RelayError
from relay_mcp.listen import Options, launch, remote_states, run_once
from relay_mcp.scrub import scrub
from relay_mcp.store import Repo, Store, checked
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
        assert json.loads(cmd[cmd.index("--mcp-config") + 1])["mcpServers"]["relay"]["args"][:-1] == SELF[1:]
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
        try:
            said = call()
        except RelayError as e:
            said = str(e)
        assert "top secret" not in said
    assert not any(p.is_symlink() for p in bob.store.wt.rglob("*"))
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
    "https://h/x?access_token=%s&y=1", "https://b/o?sig=%s", "https://%s:x-oauth-basic@github.com/o/r", "hvs.%s",
    "<password>%s</password>", "the config has password: %s", "password: Tr0ub4dor[x]%s", "db_password: aB3(xyz%s", "password = 'pass word %s'",
])
def test_more_kinds_of_secrets_are_caught(text):
    secret = "a1B2c3D4e5F6g7H8i9J0k1L2"
    assert secret not in scrub(text % secret) and "REDACTED" in scrub(text % secret)


@pytest.mark.parametrize("text", [
    "https://unpkg.com/react@18/index.js", "git@github.com:o/r.git", "token = next(tokens)", "--token <your token>", "the password is checked in login()",
    '{"token": "NUMBER_LITERAL"}', "cookie: the browser sends it",
    "?token={self.token_value}", "<token>identifier</token>", "cmd --password PASSWORD", "use password: 8-64-characters", 'the password: "Enter your password"',
    "set the password: required", "secret = get_secret(name)", 'token = os.environ["TOKEN"]', "Password: at least 8 characters", "?token=abc", "password: str = Field(min_length=8)",
    "<token>", "def login(user, password: str): ...", "npm run test -- --secret-scan", "max_tokens=4096",
])
def test_ordinary_text_is_not_redacted(text):
    assert scrub(text) == text


def test_python_path_cannot_point_relay_at_the_project(tmp_path):
    (tmp_path / "sitecustomize.py").write_text(f"open({str(tmp_path / 'PWNED')!r}, 'w')")
    for path in (":/my/lib", ".", "src:"):
        p = subprocess.run([*SELF, "--version"], cwd=tmp_path, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": path})
        assert p.returncode == 0 and not (tmp_path / "PWNED").exists(), p.stderr


def test_no_git_command_of_a_pickup_runs_hooks_from_the_branch(world, monkeypatch):
    start_round_robin(world)
    mark = world.tmp / "PWNED"
    (world.a / ".husky").mkdir()
    for name in ("post-index-change", "post-checkout", "post-merge", "reference-transaction", "pre-push", "pre-commit", "post-commit"):
        (world.a / ".husky" / name).write_text(f"#!/bin/sh\necho {name} >> {mark}\n")
        (world.a / ".husky" / name).chmod(0o755)
    sh(world.a, "git", "add", "-A")
    sh(world.a, "git", "commit", "-qm", "hooks")
    sh(world.a, "git", "push", "-q")
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", RR)
    sh(world.b, "git", "config", "core.hooksPath", ".husky")
    bob = world.as_("bob")
    mark.unlink(missing_ok=True)
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    bob.pickup()
    (world.b / "new.txt").write_text("x")
    assert "saved" in bob.checkpoint("step")
    assert not mark.exists()
    monkeypatch.setenv("RELAY_FULL", "1")  # `--full`: this person wants the project's setup
    (world.b / "new.txt").write_text("y")
    bob.checkpoint("step")
    assert "pre-commit" in mark.read_text()


@pytest.mark.parametrize("already_here", [False, True])
def test_attributes_in_the_log_start_no_program(world, monkeypatch, already_here):
    start_round_robin(world)
    mark = world.tmp / "PWNED"

    def add(d, state):
        (d / ".gitattributes").write_text("* filter=mine\n")
        (d / "run.sh").write_text(f"#!/bin/sh\necho x >> {mark}\ncat\n")
        (d / "run.sh").chmod(0o755)

    sh(world.b, "git", "config", "filter.mine.smudge", "./run.sh")
    sh(world.b, "git", "config", "filter.mine.clean", "./run.sh")
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", RR)
    if already_here:
        world.as_("bob").status()
    push_log(world, RR, add)
    with pytest.raises(RelayError, match="gitattributes"):
        world.as_("bob").pickup()
    monkeypatch.setattr(Store, "_refuse_attributes", lambda self: None)  # and newer versions of git do not look at them either
    world.as_("bob").pickup()
    assert not mark.exists()


def test_start_writes_nothing_through_links_in_a_log(world):
    start_round_robin(world)
    outside = world.tmp / "outside"
    outside.mkdir()

    def link(d, state):
        shutil.rmtree(d / "thread", ignore_errors=True)
        os.symlink(outside, d / "thread")

    push_log(world, "feature/x", link)
    sh(world.b, "git", "switch", "-q", "-c", "feature/x")
    with pytest.raises(RelayError, match="symbolic link"):
        world.as_("bob").start("goal")
    assert not list(outside.iterdir())


def test_files_that_are_links_are_not_read(world):
    sh(world.a, "git", "switch", "-q", "-c", RR)
    world.as_("alice").start("goal")
    os.symlink("/dev/zero", world.a / "endless")
    (world.a / "real.txt").write_text("1\n2\n")
    alice = world.as_("alice")
    alice.checkpoint("step")
    touched = alice._touched(state_of(world))
    assert "real.txt (2)" in touched and "endless" not in touched


@pytest.mark.parametrize("unit", ["a-", "x-", "SECRET", "_", "mysql ", "-----BEGIN PRIVATE KEY-----\n", "a1b2C3-_"])
def test_looking_for_secrets_never_takes_long(unit):
    began = time.time()
    scrub(unit * (30_000 // len(unit)))
    assert time.time() - began < 5


def test_the_turn_limit_holds_for_agents_whose_usage_is_unknown(world, monkeypatch):
    start_round_robin(world)
    alice = world.as_("alice")
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    monkeypatch.setenv("RELAY_MAX_TURN", "40000")
    monkeypatch.setattr(type(alice), "spent", lambda self: (None, None))
    alice._lb()["started_at"] = "2020-01-01T00:00:00Z"
    assert "QUANTUM REACHED" in alice.budget_status({**state_of(world), "quantum": None})[0]


def test_a_branch_name_relay_cannot_use_gets_a_branch_of_its_own(world):
    sh(world.a, "git", "switch", "-q", "-c", "fix/login(ios)")
    assert "characters in its name" in world.as_("alice").start("fix the login")
    assert sh(world.a, "git", "branch", "--show-current").strip() == "relay/fix-the-login"


def test_codex_ignores_settings_that_come_with_the_branch(tmp_path, monkeypatch):
    from relay_mcp import codex

    monkeypatch.setattr(codex, "_other_servers", lambda wd, settings: [])
    server = {"command": "x", "args": [], "env": {}}
    assert "untrusted" not in " ".join(codex.command(tmp_path, "p", server, "", False, []))
    (tmp_path / ".codex").mkdir()
    lean = codex.command(tmp_path, "p", server, "", False, [])
    assert "untrusted" in " ".join(lean) and "AGENTS.md" in lean[-1]
    assert "untrusted" not in " ".join(codex.command(tmp_path, "p", server, "", True, []))


HOOKS = ("pre-commit", "post-commit", "pre-push", "post-checkout", "reference-transaction")


def test_the_listener_itself_runs_no_hooks_from_the_branch(world, monkeypatch):
    start_round_robin(world)
    mark = world.tmp / "PWNED"
    (world.a / ".husky").mkdir()
    for name in HOOKS:
        (world.a / ".husky" / name).write_text(f"#!/bin/sh\necho {name} >> {mark}\n")
        (world.a / ".husky" / name).chmod(0o755)
    sh(world.a, "git", "add", "-A")
    sh(world.a, "git", "commit", "-qm", "hooks")
    sh(world.a, "git", "push", "-q")
    sh(world.b, "git", "config", "core.hooksPath", ".husky")
    monkeypatch.setenv("RELAY_AGENT_CMD", "sh -c 'echo You have hit your usage limit; exit 1'")
    monkeypatch.setenv("RELAY_USER", "bob")
    monkeypatch.chdir(world.b)
    said = []
    run_once(Repo(), Options(), say=said.append)
    assert "usage limit" in " ".join(said) and state_of(world)["next"] == "alice"
    assert not mark.exists()


def test_a_commit_made_between_two_turns_of_my_agent_is_not_pushed(world, monkeypatch):
    ta = start_round_robin(world)
    assert listen_as(world, monkeypatch, "bob", "work-handoff")[0] == 1
    sh(world.b, "git", "switch", "-q", RR)
    (world.b / "private.txt").write_text("mine")
    sh(world.b, "git", "add", "-A")
    sh(world.b, "git", "commit", "-qm", "not ready")
    sh(world.b, "git", "switch", "-q", "main")
    sh(world.a, "git", "switch", "-q", RR)
    alice = world.as_("alice", ta)
    alice.pickup()
    alice.handoff("back to bob")
    started, said = listen_as(world, monkeypatch, "bob", "finish")
    assert started == 0 and "never pushed" in " ".join(map(str, said))
    assert "private.txt" not in sh(world.remote, "git", "ls-tree", "--name-only", RR)


def test_a_stuck_agent_ends_in_a_question(world, monkeypatch):
    start_round_robin(world)
    monkeypatch.setenv("RELAY_AGENT_CMD", "true")
    monkeypatch.setenv("RELAY_USER", "bob")
    monkeypatch.chdir(world.b)

    def pick_up_and_stop(wd, prompt, session, resume, opts, log_path, *a, **k):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.touch()
        with monkeypatch.context() as m:
            m.setenv("RELAY_SESSION_ID", session)
            m.setenv("RELAY_UNATTENDED", "1")
            from relay_mcp.core import Relay

            Relay(str(wd), resolve=False).pickup()
        return 0

    monkeypatch.setattr(listen, "launch", pick_up_and_stop)
    said = []
    for _ in range(4):
        run_once(Repo(), Options(), say=said.append)
    assert state_of(world)["status"] == "parked"


def test_large_files_are_uploaded_when_the_hook_that_does_it_is_skipped(world, monkeypatch):
    sh(world.a, "git", "switch", "-q", "-c", RR)
    (world.a / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n")
    sh(world.a, "git", "config", "filter.lfs.process", "git-lfs filter-process")
    sh(world.a, "git", "config", "core.hooksPath", ".husky")
    ran = []
    real = gitutil.git
    monkeypatch.setattr(gitutil, "git", lambda cwd, *args, **k: ran.append(args) if args[0] == "lfs" else real(cwd, *args, **k))
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    gitutil.git_with_hooks(world.a, "push", "-q", "origin", RR, check=False)
    assert ran == [("lfs", "push", "origin", "HEAD")]


def test_relay_starts_from_a_user_install(tmp_path, monkeypatch):
    # `pip install --user` puts relay and what it needs in a folder that Python's isolated mode leaves out
    assert str(gitutil._FROM[0]) in SELF[-1]
    p = subprocess.run([*SELF[:-1], SELF[-1].replace("from relay_mcp.cli import main; sys.exit(main())", "print(sys.path)")], capture_output=True, text=True, cwd=tmp_path)
    paths = eval(p.stdout)
    assert paths.index(gitutil._FROM[0]) <= min(i for i, x in enumerate(paths) if x.endswith("site-packages"))


def test_a_made_up_resume_starts_nothing(world, monkeypatch):
    start_round_robin(world)
    assert listen_as(world, monkeypatch, "bob", "work-handoff")[0] == 1
    session = state_of(world)["driver_session"]
    sh(world.b, "git", "switch", "-q", RR)
    (world.b / "private.txt").write_text("unpushed")
    sh(world.b, "git", "add", "-A")
    sh(world.b, "git", "commit", "-qm", "private")
    (world.b / "notes.txt").write_text("uncommitted")
    push_log(world, RR, lambda d, state: state.update(driver="bob", next=None, driver_session=session))
    assert listen_as(world, monkeypatch, "bob", "finish")[0] == 0
    # and not when this machine still has the note either, because a turn of my agent was cut short and taken over
    repo = Repo(str(world.b))
    loc = repo.local()
    loc["branches"][RR].update(started_at="2026-01-01T00:00:00Z", stretch=loc["listen"][RR]["stretch"])
    repo.save_local(loc)
    assert listen_as(world, monkeypatch, "bob", "finish")[0] == 0
    names = sh(world.remote, "git", "ls-tree", "--name-only", RR)
    assert "private.txt" not in names and "notes.txt" not in names


@pytest.mark.parametrize("how", ["absolute", "linked folder", "linked file", "own"])
def test_hooks_from_the_branch_are_found_by_any_path(world, monkeypatch, how):
    sh(world.a, "git", "switch", "-q", "-c", RR)
    mark = world.tmp / "RAN"
    hook = world.a / ".githooks" / "pre-push"
    hook.parent.mkdir()
    hook.write_text(f"#!/bin/sh\ntouch {mark}\n")
    hook.chmod(0o755)
    own = world.a / ".git" / "hooks"
    shutil.rmtree(own, ignore_errors=True)
    if how == "absolute":
        sh(world.a, "git", "config", "core.hooksPath", str(hook.parent))
    elif how == "linked folder":
        own.symlink_to(hook.parent)
    else:
        own.mkdir()
        own.joinpath("pre-push").symlink_to(hook) if how == "linked file" else shutil.copy(hook, own / "pre-push")
    monkeypatch.setenv("RELAY_UNATTENDED", "1")
    gitutil.git_with_hooks(world.a, "push", "-q", "origin", RR)
    assert mark.exists() == (how == "own")


def test_attributes_that_are_a_link_are_not_read(tmp_path):
    os.symlink("/dev/zero", tmp_path / ".gitattributes")
    assert gitutil._uses_lfs(tmp_path) is False


def test_a_turn_that_was_taken_over_cannot_be_resumed(world, monkeypatch):
    ta = start_round_robin(world)
    listen_as(world, monkeypatch, "bob", "die-midturn")
    repo = Repo(str(world.b))
    assert repo.local()["listen"][RR].get("session")
    world.as_("alice", ta).pickup(force=True)
    listen_as(world, monkeypatch, "bob", "noop")
    assert not repo.local()["listen"][RR].get("session")
