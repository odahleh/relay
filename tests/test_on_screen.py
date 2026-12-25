"""What a person reads in the terminal: what a relay is about, where the code is, and nothing that controls their screen."""

from __future__ import annotations

import pytest

from relay_mcp.core import shares
from relay_mcp.gitutil import plain
from relay_mcp.listen import Options, emitter, what_now
from relay_mcp.store import Repo
from test_relay import sh, world  # noqa: F401  (world is a fixture)


@pytest.mark.parametrize("evil", [
    "a\x1b[2Jb", "a\x1b]52;c;cm0gLXJm\x07b", "a\x1b]0;title\x1b\\b", "a\rb", "a\x9b2Jb", "a\u202eb", "a\x00b", "a\x1bb", "a\x1b[1;31mb",
])
def test_shared_text_cannot_control_the_terminal(world, evil):
    assert plain(evil) == "ab"
    said = []
    emitter(Repo(str(world.a)), Options(on_event="cat >/dev/null"), said.append)("checkpoint", "relay/x", evil)
    assert said == ["[relay/x] ab"]


def test_ordinary_text_is_left_alone():
    text = "Fixed naïve café → 日本語 🎉\n\tarr[2J] = x[0]"
    assert plain(text) == text


@pytest.mark.parametrize("url", ["https://github.com/o/my.repo.git", "git@github.com:o/my.repo.git", "https://github.com/o/my.repo", "ssh://git@github.com/o/my.repo.git"])
def test_a_finished_relay_links_to_the_pull_request_form(world, url):
    sh(world.a, "git", "remote", "set-url", "origin", url)
    assert "https://github.com/o/my.repo/pull/new/relay/x\n" in what_now(Repo(str(world.a)), "relay/x")


def test_no_link_when_it_is_not_on_github(world):
    out = what_now(Repo(str(world.a)), "relay/x")
    assert "http" not in out and "git switch relay/x" in out


def test_shares():
    assert shares({"a": {"spent": 750_000}, "b": {"spent": 250_000}, "c": {}}) == "1.00M units (@a 75%, @b 25%)"
    assert shares({"a": {"spent": 1000}}) == "1k units, all by @a"
    assert shares({"a": {"spent": "x"}, "b": {}}) == "nothing yet"


def test_status_says_what_who_and_how_far(world):
    sh(world.a, "git", "switch", "-q", "-c", "feature/s")
    alice = world.as_("alice")
    alice.start("Ship\nit", teammates=["bob"], quantum_units=1000)
    alice.checkpoint("wrote the parser")
    out = alice.status()
    assert out.startswith("Ship it\n") and "@alice's agent is working, for" in out and "@alice → @bob, 1k units each" in out
    assert "s ago  @alice: wrote the parser" in out
    alice.say("use tabs")
    assert "Messages from people:\n  @alice: use tabs" in alice.status() and "Checkpoint" not in alice.status()
    alice.handoff("n")
    assert "waiting for @bob to pick up" in alice.status()
    sh(world.b, "git", "fetch", "-q"); sh(world.b, "git", "switch", "-q", "feature/s")
    bob = world.as_("bob")
    bob.pickup()
    bob.finish("done")
    assert "Now:    finished" in bob.status()
