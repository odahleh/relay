"""Regressions from the first real two-person run (GitHub issues #2 to #10)."""

from __future__ import annotations

import json
import os
import stat

import pytest

from relay_mcp import cli
from relay_mcp.core import Relay
from relay_mcp.listen import Options, run_once
from relay_mcp.store import Repo
from relay_mcp.thread import GitHubThread, repo_from_url
from test_listen import AGENT, start_round_robin, state_of
from test_relay import USAGE, Transcript, sh, world  # noqa: F401  (world is a fixture)

FAKE_GH = r'''#!/usr/bin/env python3
"""A stand-in for `gh`: answers the few REST calls relay makes and records what was posted."""
import json, os, sys
a = sys.argv[1:]
box = os.environ["FAKE_GH_DIR"]
if a[:2] == ["api", "user"]:
    print(os.environ.get("RELAY_USER", "someone")); sys.exit(0)
if a[:2] == ["repo", "view"]:
    sys.stderr.write("relay should read the repository name from the git remote\n"); sys.exit(1)
if a[0] != "api":
    sys.stderr.write("HTTP 403: GitHub GraphQL is not available\n"); sys.exit(1)   # issue #5
path = next(x for x in a[1:] if x.startswith("repos/"))
if "-X" in a:  # a post
    if os.path.exists(os.path.join(box, "down")):
        sys.stderr.write("HTTP 502: bad gateway\n"); sys.exit(1)
    body = sys.stdin.read()
    with open(os.path.join(box, "posts.jsonl"), "a") as f:
        f.write(json.dumps({"path": path, "body": body}) + "\n")
    if path.endswith("/issues"):
        print("https://github.com/o/r/issues/7")
elif "/comments" in path:
    pass  # no human replies
else:
    print("https://github.com/o/r/pull/42")
'''


def _name_from(url):
    return repo_from_url(url)


def test_repository_name_comes_from_the_remote_url():  # #5: no `gh repo view`, which needs GraphQL
    for url in ("git@github.com:o/r.git", "https://github.com/o/r", "https://github.com/o/r.git/", "ssh://git@github.com/o/r.git"):
        assert repo_from_url(url) == "o/r"
    assert repo_from_url("/tmp/remote.git") is None


@pytest.fixture
def gh(world, monkeypatch):
    bindir, box = world.tmp / "bin", world.tmp / "gh"
    bindir.mkdir(); box.mkdir()
    exe = bindir / "gh"
    exe.write_text(FAKE_GH)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GH_DIR", str(box))
    # The clone talks to the local bare remote, but `git remote get-url origin` reads like GitHub.
    monkeypatch.setattr(GitHubThread, "repo_name", classmethod(lambda cls, top: _name_from("git@github.com:o/r.git")))

    def posts():
        f = box / "posts.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    world.posts, world.gh_box = posts, box
    return world


def test_sparse_checkout_does_not_break_or_bloat_the_log(world):  # #2
    for d in ("pkg", "other"):
        (world.a / d).mkdir()
        (world.a / d / "f.txt").write_text(d)
    sh(world.a, "git", "add", "-A")
    sh(world.a, "git", "commit", "-q", "-m", "dirs")
    sh(world.a, "git", "push", "-q", "origin", "main")
    sh(world.a, "git", "sparse-checkout", "set", "--cone", "pkg")
    sh(world.a, "git", "switch", "-q", "-c", "feature/sparse")
    t = Transcript(world.tmp / "a.jsonl")
    alice = world.as_("alice", t)
    alice.start("sparse", teammates=["bob"])
    t.say("did something", USAGE)
    out = world.as_("alice", t).handoff("over to bob", "bob")  # writes segments/, outside any cone
    assert "NOT" not in out
    files = sh(world.remote, "git", "ls-tree", "-r", "--name-only", "relay-log/feature/sparse").split()
    assert "state.json" in files and any(f.startswith("segments/") for f in files)
    assert not any(f.startswith(("pkg/", "other/")) or f == "app.py" for f in files)  # the log is not a copy of the repo


def test_a_command_from_another_session_does_not_publish_that_session(world, monkeypatch, capsys):  # #4
    sh(world.a, "git", "switch", "-q", "-c", "feature/x")
    agent = Transcript(world.tmp / "agent.jsonl")
    world.as_("alice", agent).start("Do it", teammates=["bob"])
    agent.say("the relay agent's own work", USAGE)

    other = Transcript(world.tmp / "other.jsonl")  # an unrelated session in the same clone runs `relay pass`
    other.say("private conversation that has nothing to do with the relay", USAGE)
    monkeypatch.setenv("RELAY_TRANSCRIPT", str(other.path))
    monkeypatch.setenv("RELAY_USER", "alice")
    monkeypatch.chdir(world.a)
    assert cli.main(["pass", "stepping away"]) == 0
    log = sh(world.remote, "git", "log", "-p", "relay-log/feature/x")
    assert "the relay agent's own work" in log and "private conversation" not in log
