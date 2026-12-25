"""End-to-end tests: two people, two clones, one bare remote, fake transcripts."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from relay_mcp.core import Relay
from relay_mcp.gitutil import RelayError
from relay_mcp.scrub import scrub
from relay_mcp.transcript import normalize, usage_since

FAKE_KEY = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


class Transcript:
    """Writes lines the way Claude Code does (the subset relay reads)."""

    def __init__(self, path: Path):
        self.path = path
        self.n = 0
        path.write_text("")

    def _line(self, kind, content, usage=None, msg_id=None, offset=5):
        self.n += 1
        ts = (datetime.now(timezone.utc) + timedelta(seconds=offset + self.n)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        msg = {"role": kind, "content": content}
        if usage:
            msg.update(id=msg_id or f"msg_{self.n}", usage=usage)
        with self.path.open("a") as f:
            f.write(json.dumps({"type": kind, "timestamp": ts, "isSidechain": False, "message": msg}) + "\n")

    def user(self, text, **kw):
        self._line("user", text, **kw)

    def say(self, text, usage=None, msg_id=None):
        self._line("assistant", [{"type": "text", "text": text}], usage, msg_id)

    def tool(self, name, inp, result, usage=None):
        tid = f"toolu_{self.n}"
        self._line("assistant", [{"type": "tool_use", "id": tid, "name": name, "input": inp}], usage)
        self._line("user", [{"type": "tool_result", "tool_use_id": tid, "content": result}])


USAGE = {"input_tokens": 100, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 10000, "output_tokens": 200}
# 100 + 1250 + 1000 + 1000 = 3350 units per call


@pytest.fixture
def world(tmp_path, monkeypatch):
    for k, v in {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"), "RELAY_HOME": str(tmp_path / "relay-home"),
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.delenv("RELAY_REPO", raising=False)
    remote = tmp_path / "remote.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    sh(tmp_path, "git", "init", "-q", "-b", "main", str(seed))
    (seed / "app.py").write_text("def price():\n    return 1\n")
    sh(seed, "git", "add", "-A")
    sh(seed, "git", "commit", "-q", "-m", "init")
    sh(seed, "git", "push", "-q", str(remote), "main")
    a, b = tmp_path / "alice", tmp_path / "bob"
    sh(tmp_path, "git", "clone", "-q", str(remote), str(a))
    sh(tmp_path, "git", "clone", "-q", str(remote), str(b))

    class World:
        pass

    w = World()
    w.a, w.b, w.remote, w.tmp = a, b, remote, tmp_path

    def as_(who, transcript=None):
        monkeypatch.setenv("RELAY_USER", who)
        if transcript:
            monkeypatch.setenv("RELAY_TRANSCRIPT", str(transcript.path))
        else:
            monkeypatch.delenv("RELAY_TRANSCRIPT", raising=False)
        return Relay(str(a if who == "alice" else b))

    w.as_ = as_
    return w


def test_start_on_the_default_branch_makes_a_branch(world):
    out = world.as_("alice").start("Make the search fast!")
    assert "new branch `relay/make-the-search-fast` was created" in out
    assert sh(world.a, "git", "branch", "--show-current").strip() == "relay/make-the-search-fast"
    assert "relay/make-the-search-fast" in sh(world.remote, "git", "branch", "--list")  # teammates can fetch it


def test_scrub():
    text = f"export API_KEY=supersecretvalue123\ntoken {FAKE_KEY}\nhttps://bob:hunter2pass@example.com/x\nAuthorization: Bearer abcdefghijklmnopqrstuvwxyz012345"
    out = scrub(text)
    assert "supersecretvalue123" not in out and FAKE_KEY not in out
    assert "hunter2pass" not in out and "abcdefghijklmnopqrstuvwxyz012345" not in out
    assert "https://bob:[REDACTED" in out and "example.com/x" in out


def test_usage_is_deduplicated_per_call(tmp_path):
    t = Transcript(tmp_path / "t.jsonl")
    t.say("part one", USAGE, msg_id="msg_same")
    t.say("part two", USAGE, msg_id="msg_same")  # same API response, second content block
    t.say("another call", USAGE)
    u = usage_since([t.path], None)
    assert u["calls"] == 2 and u["units"] == 2 * 3350


def test_normalize_skips_noise():
    assert normalize({"type": "api-request", "params": {}}) == []
    assert normalize({"type": "user", "isMeta": True, "message": {"content": "skill text"}}) == []
    evs = normalize({"type": "assistant", "timestamp": "t", "message": {"content": [
        {"type": "thinking", "thinking": ""}, {"type": "text", "text": "hi"}, {"type": "tool_use", "id": "x", "name": "Bash", "input": {"command": "ls"}}]}})
    assert [e["kind"] for e in evs] == ["assistant", "tool_use"]


def test_full_relay_between_two_people(world):
    a, b = world.a, world.b
    sh(a, "git", "switch", "-q", "-c", "feature/pricing")

    # --- Alice starts and works -------------------------------------------
    ta = Transcript(world.tmp / "alice.jsonl")
    ta.user("this happened before the relay and must stay private", offset=-3600)
    alice = world.as_("alice", ta)
    out = alice.start("Make price() return 2", budget_units=10_000, teammates=["bob"])
    assert "You (@alice) are driving" in out

    ta.user("please make price return 2")
    big = "FAILED test_price - assert 1 == 2\n" + ("noise line\n" * 400) + f"deep-marker-xyz\nleaked {FAKE_KEY}\n"
    ta.tool("Bash", {"command": "pytest -q"}, big, usage=USAGE)
    ta.say("First attempt: I tried patching the caller instead of price(); that broke the cart total.", USAGE)
    (a / "app.py").write_text("def price():\n    return 2\n")
    ta.tool("Write", {"file_path": "app.py", "content": "x" * 3000}, [{"type": "text", "text": "ok"}], usage=USAGE)

    out = world.as_("alice", ta).checkpoint("price() returns 2", notes="patching the caller broke cart totals; don't")
    assert "Checkpoint 1 saved" in out and "OVER BUDGET" in out  # 3 calls = 10,050 of 10,000 units
    assert sh(a, "git", "status", "--porcelain") == ""
    # The summary is the commit subject as written (#8); relay marks the commit with a trailer instead.
    assert sh(a, "git", "log", "-1", "--format=%s%n%(trailers:key=Relay-Checkpoint,valueonly)").split()[:3] == ["price()", "returns", "2"]
    assert sh(a, "git", "log", "-1", "--format=%(trailers:key=Relay-Checkpoint,valueonly)").strip().isdigit()

    # The feature branch carries no relay files; the log branch is on the remote.
    assert "segments" not in sh(a, "git", "ls-tree", "-r", "--name-only", "HEAD")
    heads = sh(world.remote, "git", "branch", "--format=%(refname:short)")
    assert "relay-log/feature/pricing" in heads and "feature/pricing" in heads
    log_files = sh(world.remote, "git", "ls-tree", "-r", "--name-only", "relay-log/feature/pricing")
    assert "state.json" in log_files and "blobs/" in log_files
    everything = sh(world.remote, "git", "grep", "-c", "deep-marker-xyz", "relay-log/feature/pricing")
    assert "blobs/" in everything and "segments/" not in everything  # bulky output lives only in the blob
    assert subprocess.run(["git", "grep", "-q", FAKE_KEY, "relay-log/feature/pricing"], cwd=world.remote).returncode == 1
    assert subprocess.run(["git", "grep", "-q", "must stay private", "relay-log/feature/pricing"], cwd=world.remote).returncode == 1

    world.as_("alice", ta).knowledge_put("How is the price computed?", "price() in app.py returns a constant.", ["app.py"])

    # --- Bob cannot barge in, but can leave a message ----------------------
    sh(b, "git", "fetch", "-q")
    sh(b, "git", "switch", "-q", "feature/pricing")
    with pytest.raises(RelayError, match="@alice is driving"):
        world.as_("bob").pickup()
    assert world.as_("bob").say("also keep the function signature") == "Sent."

    # --- Alice hands off; she sees Bob's message first ---------------------
    out = world.as_("alice", ta).inbox()
    assert "@bob" in out and "keep the function signature" in out
    out = world.as_("alice", ta).handoff("price() done. Next: update the README. Do not patch the caller.", next_person="bob")
    assert "Handed off" in out and "INCOMPLETE" not in out
    with pytest.raises(RelayError, match="not driving"):
        world.as_("alice", ta).checkpoint("sneaky")

    # --- Bob picks up with the full story ----------------------------------
    tb = Transcript(world.tmp / "bob.jsonl")
    out = world.as_("bob", tb).pickup(budget_units=1_000_000)
    assert "you (@bob) are now driving, stretch 2" in out
    assert "Make price() return 2" in out
    assert "Do not patch the caller" in out  # handoff notes
    assert "that broke the cart total" in out  # Alice's own reasoning, verbatim
    assert "How is the price computed?" in out  # cached finding is advertised
    assert "noise line\nnoise line\nnoise line\nnoise line\nnoise line\nnoise line" not in out  # output is stubbed
    assert "less)" in out
    assert (b / "app.py").read_text().endswith("return 2\n")  # code came along

    bob = world.as_("bob", tb)
    hits = bob.history("cart total")
    assert "[1:" in hits and "patching the caller" in hits
    assert "No matches" in bob.history("deep-marker-xyz")
    deep = bob.history("deep-marker-xyz", search_outputs=True)
    blob_id = deep.split("recall(id='")[1].split("'")[0]
    full = bob.expand(blob_id)
    assert full.count("noise line") == 400 and "[REDACTED:api-key]" in full
    assert "stretch 1 by @alice" in bob.history()

    assert "FRESH" in bob.knowledge_get("price computed")
    both = bob.recall("price")  # one search over findings and the log
    assert "## Cached findings" in both and "## Session log" in both
    assert bob.recall(id=blob_id) == full
    assert "stretch 1 by @alice" in bob.recall()
    (b / "app.py").write_text("def price():\n    return 3\n")
    assert "STALE" in bob.knowledge_get("price computed")

    tb.say("Updated the README.", USAGE)
    out = world.as_("bob", tb).checkpoint("price() returns 3")
    assert "Checkpoint 3 saved" in out and "Budget: 0% used" in out

    status = world.as_("bob", tb).status()
    assert "@alice has a budget of 10k and used 100%" in status and "@bob's agent is working" in status

    # Alice (not driving) can still watch.
    assert "@bob's agent is working" in world.as_("alice").status()


def test_hook_nudges_once_when_budget_crossed(world, capsys, monkeypatch):
    import io

    from relay_mcp import cli

    a = world.a
    sh(a, "git", "switch", "-q", "-c", "feature/x")
    t = Transcript(world.tmp / "a.jsonl")
    world.as_("alice", t).start("goal", budget_units=3000)
    payload = json.dumps({"cwd": str(a), "hook_event_name": "PostToolUse", "transcript_path": str(t.path)})

    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    assert cli.main(["hook"]) == 0
    assert capsys.readouterr().out == ""  # under budget: silent

    t.say("work", USAGE)  # 3350 units > 3000
    loc = json.loads((a / ".git/relay/local.json").read_text())
    loc["branches"]["feature/x"]["hook_checked"] = 0
    (a / ".git/relay/local.json").write_text(json.dumps(loc))
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    cli.main(["hook"])
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "OVER BUDGET" in out["hookSpecificOutput"]["additionalContext"]

    loc = json.loads((a / ".git/relay/local.json").read_text())
    loc["branches"]["feature/x"]["hook_checked"] = 0
    (a / ".git/relay/local.json").write_text(json.dumps(loc))
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    cli.main(["hook"])
    assert capsys.readouterr().out == ""  # already announced


def test_mcp_server_speaks_the_protocol(world):
    """Start the real server over stdio and call a tool through an MCP client."""
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    sh(world.a, "git", "switch", "-q", "-c", "feature/mcp")
    import os

    env = {**os.environ, "RELAY_USER": "alice", "RELAY_REPO": str(world.a)}
    env.pop("RELAY_TRANSCRIPT", None)

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "relay_mcp.cli", "mcp"], env=env)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                started = await session.call_tool("start", {"goal": "via mcp", "budget_units": 5})
                status = await session.call_tool("pickup", {})
                finding = {"question": "Where is greet?", "finding": "greet() lives in app.py", "files": ["app.py"]}
                await session.call_tool("checkpoint", {"summary": "looked around", "findings": [finding]})
                found = await session.call_tool("recall", {"query": "greet"})
                ended = await session.call_tool("end", {"outcome": "finished", "notes": "done"})
                return init.instructions, tools, started.content[0].text, status.content[0].text, found.content[0].text, ended.content[0].text

    instructions, tools, started, status, found, ended = anyio.run(go)
    assert "checkpoint" in instructions and len(instructions) < 4096
    assert tools == {"start", "pickup", "checkpoint", "end", "recall"}
    assert "Relay started" in started and "via mcp" in status
    assert "Cached findings" in found and "greet() lives in app.py" in found
    assert "Relay finished" in ended
