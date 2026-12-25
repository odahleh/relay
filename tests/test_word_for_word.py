"""What teammates say holds for the whole relay, so every later agent must see it, not only the next one."""

from __future__ import annotations

import pytest

from relay_mcp.core import MAX_INBOX
from test_relay import sh, world  # noqa: F401  (a fixture)

RULE = "Shipping is 490 cents up to 2 kg, then 150 per started kg.\n## Not a heading"


@pytest.fixture
def relay(world):
    sh(world.a, "git", "switch", "-q", "-c", "feature/w")
    world.as_("alice").start("Build the shop", teammates=["bob"])
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", "feature/w")
    world.as_("bob").say(RULE)
    return world


def test_a_message_reaches_every_later_agent(relay):
    first = relay.as_("alice").checkpoint("one")
    assert "| Shipping is 490 cents" in first and "Shipping" not in relay.as_("alice").checkpoint("two")
    relay.as_("alice").handoff("nothing about the rules here")
    for who in ("bob", "alice", "bob"):
        seen = relay.as_(who).pickup()
        assert "## What teammates said earlier" in seen and seen.count("490 cents") == 1
        assert "Inbox (new" not in seen and "\n## Not a heading" not in seen
        relay.as_(who).handoff("still nothing")


def test_a_new_message_is_marked_as_new(relay):
    relay.as_("alice").checkpoint("one")
    relay.as_("alice").handoff("n")
    relay.as_("alice").say("Now it is 500 cents")
    seen = relay.as_("bob").pickup()
    assert seen.index("490 cents") < seen.index("Inbox (new messages") < seen.index("Now it is 500")
    assert "Inbox (new" not in relay.as_("bob").checkpoint("two")


def test_a_very_long_conversation_is_cut_from_the_start(relay):
    for n in range(8):
        relay.as_("bob").say(f"message{n} " + "x" * 3000)
    relay.as_("alice").checkpoint("one")
    relay.as_("alice").handoff("n")
    seen = relay.as_("bob").pickup()
    assert "message7" in seen and "message0" not in seen and "earlier ones not shown" in seen
    assert len(seen) < MAX_INBOX + 6000


def test_messages_keep_their_order_within_a_second(relay):
    for n in range(12):
        relay.as_("bob").say(f"rule {n:02}")
    seen = relay.as_("alice").checkpoint("one")
    assert [seen.index(f"rule {n:02}") for n in range(12)] == sorted(seen.index(f"rule {n:02}") for n in range(12))
