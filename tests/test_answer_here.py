"""A relay that needs a human: everyone sees the question, and can answer where they see it."""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time

import pytest

import relay_mcp.listen as listen
from relay_mcp.listen import Options, notify, run_once
from relay_mcp.store import Repo
from test_listen import AGENT, start_round_robin, state_of
from test_relay import sh, world  # noqa: F401  (world is a fixture)


@pytest.fixture
def parked(world, monkeypatch):
    """Bob's agent asked a question."""
    for memory in (listen._open_questions, listen._asked, listen._prompted):
        memory.clear()
    start_round_robin(world)
    transcript = world.tmp / "bob-unattended.jsonl"
    transcript.touch()
    for k, v in {"RELAY_USER": "bob", "FAKE_AGENT": "park", "RELAY_AGENT_CMD": AGENT, "RELAY_TRANSCRIPT": str(transcript)}.items():
        monkeypatch.setenv(k, v)
    run_once(Repo(str(world.b)), Options(), say=lambda _: None)
    assert state_of(world)["status"] == "parked"
    return world


def test_teammates_see_the_question_once(parked, monkeypatch):
    monkeypatch.setenv("RELAY_USER", "alice")
    shown, said = [], []
    monkeypatch.setattr(listen, "notify", lambda *a: shown.append(a))
    for _ in range(2):
        run_once(Repo(str(parked.a)), Options(notify=True), say=said.append)
    assert len(said) == 1 and "@bob's agent needs a human. Its question:\n\nwhich colour?" in said[0] and "say" in said[0]
    assert shown == [("relay needs an answer", "which colour?")]
    parked.as_("alice").say("blue")
    run_once(Repo(str(parked.a)), Options(), say=said.append)
    assert str(parked.a) not in {top for top, _ in listen._open_questions} and len(said) == 1  # answered: nothing to ask any more


def test_a_question_of_a_deleted_relay_is_forgotten(parked, monkeypatch):
    monkeypatch.setenv("RELAY_USER", "alice")
    run_once(Repo(str(parked.a)), Options(), say=lambda _: None)
    assert listen._open_questions
    sh(parked.remote, "git", "branch", "-D", "relay-log/feature/rr")
    run_once(Repo(str(parked.a)), Options(), say=lambda _: None)
    assert str(parked.a) not in {top for top, _ in listen._open_questions}


@pytest.mark.skipif(sys.platform == "win32", reason="needs a terminal")
@pytest.mark.parametrize("typed, then, answer", [
    (b"light blue\n", b"", "light blue"),
    (b"light blue,\nnot navy\n", b"\n", "light blue, not navy"),
    (b"light blue,\nnot navy", b"\n", "light blue, not navy"),  # copied text mostly has no end of line at its end
    (b"light blue,\nnot navy", b" or teal\n", "light blue, not navy or teal"),
])
def test_type_the_answer_in_the_same_terminal(parked, typed, then, answer):
    import pty

    main, side = pty.openpty()
    code = "from relay_mcp.listen import *; listen(Options(interval=1, live_interval=1))"
    env = {**os.environ, "RELAY_USER": "alice", "FAKE_AGENT": "noop"}
    child = subprocess.Popen(
        [sys.executable, "-c", f"import fcntl, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); {code}"],
        cwd=str(parked.a), stdin=side, stdout=side, stderr=side, env=env, start_new_session=True,
    )
    os.close(side)
    seen = ""

    def until(text):
        nonlocal seen
        end = time.time() + 90
        while text not in seen:
            assert time.time() < end, seen
            if select.select([main], [], [], 1)[0]:
                seen += os.read(main, 65536).decode("utf-8", "replace")

    try:
        os.write(main, b"typed too early\n")
        until("Type your answer here and press Enter: ")
        time.sleep(2.5)  # looks again for turns meanwhile, without disturbing the line
        assert seen.count("Type your answer") == 1 and seen.count("which colour?") == 1
        os.write(main, typed)
        if then:
            until("Press Enter to send this answer: ")
            time.sleep(1.5)
            assert "Sent." not in seen
            os.write(main, then)
        until("Sent. An agent carries on with your answer.")
    finally:
        os.killpg(child.pid, signal.SIGTERM)
        child.wait(10)
        os.close(main)
    out = parked.as_("alice").status()
    assert f"@alice: {answer}\n" in out + "\n" and "too early" not in out


def test_a_notification_passes_text_as_an_argument(monkeypatch):
    ran = []
    monkeypatch.setattr(listen.shutil, "which", lambda _: "/x")
    monkeypatch.setattr(listen.subprocess, "run", lambda cmd, **k: ran.append(cmd))
    for platform in ("darwin", "linux"):
        monkeypatch.setattr(listen.sys, "platform", platform)
        notify("t", '" & (do shell script "id") & "\n\x1b[2J<b>')
        assert ran[-1][-1] == '" & (do shell script "id") & " ‹b>'
