"""Regressions found by two agents dogfooding relay against each other."""

from __future__ import annotations

import json

import pytest

from relay_mcp.core import Relay
from relay_mcp.gitutil import RelayError
from relay_mcp.store import safe_name
from relay_mcp.transcript import normalize
from test_relay import Transcript, sh, world  # noqa: F401  (world is a fixture)

TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


def remote_state(world, branch="feature/x"):
    return json.loads(sh(world.remote, "git", "show", f"relay-log/{branch}:state.json"))


def begin(world, **kw):
    sh(world.a, "git", "switch", "-q", "-c", "feature/x")
    world.as_("alice").start("Do the thing", teammates=["bob"], **kw)
    sh(world.b, "git", "fetch", "-q")
    sh(world.b, "git", "switch", "-q", "feature/x")  # start pushed the branch, so bob can check it out already


def test_branch_names_do_not_collide():
    assert safe_name("exp/a-c") != safe_name("exp__a-c")


def test_a_subagent_driver_still_gets_a_log():
    line = {"type": "assistant", "timestamp": "t", "isSidechain": True, "message": {"content": [{"type": "text", "text": "hi"}]}}
    assert [e["text"] for e in normalize(line)] == ["hi"]
