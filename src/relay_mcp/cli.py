"""Command line: `relay` with no arguments runs the MCP server."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__
from .gitutil import RelayError


def _measure(path: str | None) -> str:
    """How much of a transcript is bulky output that relay would store out of line?"""
    from .store import INPUT_STUB_AT, PREVIEW, RESULT_STUB_AT, TEXT_STUB_AT
    from .transcript import config_dir, normalize, read_new, usage_since

    if path:
        target = Path(path)
    else:
        files = sorted((config_dir() / "projects").glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime)
        if not files:
            return "No Claude Code transcripts found."
        target = files[-1]
    lines, _ = read_new(target, 0)
    by_kind: dict[str, int] = {}
    inline = 0
    for line in lines:
        for ev in normalize(line):
            if ev["kind"] == "tool_use":
                strings = _strings(ev.get("input"))
                size = sum(len(s) for s in strings) + 40
                kept = sum(len(s) if len(s) <= INPUT_STUB_AT else 160 for s in strings) + 40
            else:
                size = len(ev.get("text", ""))
                limit = RESULT_STUB_AT if ev["kind"] == "tool_result" else TEXT_STUB_AT
                kept = size if size <= limit else PREVIEW + 60
            by_kind[ev["kind"]] = by_kind.get(ev["kind"], 0) + size
            inline += kept
    total = sum(by_kind.values())
    if not total:
        return f"{target}: no conversation events found."
    usage = usage_since([target], None)
    out = [f"{target}", f"Conversation content: ≈{total // 4:,} tokens"]
    for kind, size in sorted(by_kind.items(), key=lambda kv: -kv[1]):
        out.append(f"  {kind:<12} {size / total:6.1%}  ≈{size // 4:,} tokens")
    out.append(f"Kept inline after stubbing: ≈{inline // 4:,} tokens ({1 - inline / total:.0%} smaller)")
    out.append(
        f"Model usage: {usage['calls']} calls · input {usage['input']:,} · cache write {usage['cache_write']:,} · "
        f"cache read {usage['cache_read']:,} · output {usage['output']:,} = {usage['units']:,} units"
    )
    return "\n".join(out)


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _hook() -> int:
    """Claude Code hook: remember this session's transcript and nudge on budget.

    Reads the hook JSON on stdin. Prints nothing unless the driver has crossed a
    budget threshold since the last nudge. Never fails the tool call.
    """
    try:
        data = json.load(sys.stdin)
        from .core import WARN_AT, Relay

        relay = Relay(data.get("cwd"), resolve=False)
        lb = relay._lb()
        if not lb.get("started_at"):
            return 0
        # Only a hint for a turn that has not found its session yet: another session in this clone must not replace it.
        if data.get("transcript_path") and not lb.get("pinned") and lb.get("transcript") != data["transcript_path"]:
            lb["transcript"] = data["transcript_path"]
            relay._save_local()
        if time.time() - lb.get("hook_checked", 0) < 45:
            return 0
        lb["hook_checked"] = time.time()
        state = relay.store.load()
        if not state or state.get("driver") != relay.me:
            relay._save_local()
            return 0
        line, frac = relay.budget_status(state)
        level = 0 if frac is None else 2 if frac >= 1 else 1 if frac >= WARN_AT else 0
        if level > lb.get("announced", 0):
            lb["announced"] = level
            event = data.get("hook_event_name") or "PostToolUse"
            print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": f"[relay] {line}"}}))
        relay._save_local()
    except Exception:
        pass
    return 0


def _find_relay(relay) -> str:
    """Someone who joined by listener is rarely on the relay's branch: point the command at the relay anyway."""
    from .listen import remote_states
    from .store import Store

    states = remote_states(relay.repo)
    if relay.repo.branch in states:
        return ""
    live = {b: s for b, s in states.items() if s.get("status", "active") != "done"}
    if len(live) == 1:
        relay.repo.branch = next(iter(live))
        relay.store = Store(relay.repo)
        return ""
    if live:
        rows = "\n".join(f"  {b}: {s.get('goal', '')[:80]}" for b, s in sorted(live.items()))
        raise RelayError(f"several relays are running here; switch to the branch of the one you mean:\n{rows}")
    if not (relay.store.wt / ".git").exists():
        raise RelayError('no relay is running here. To start one, open claude in this project and say "Start a relay: <goal>".')
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="relay", description="One agent, many budgets.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("mcp", help="run the MCP server over stdio (default)")
    sub.add_parser("status", help="show the relay on the current branch")
    say = sub.add_parser("say", help="send a message to the agent (local thread)")
    say.add_argument("message")
    measure = sub.add_parser("measure", help="how much of a session transcript is bulky output")
    measure.add_argument("transcript", nargs="?")
    ps = sub.add_parser("pass", help="out of budget? give your turn to the next person")
    ps.add_argument("reason", nargs="?", default="")
    sub.add_parser("hook", help="Claude Code hook handler (reads hook JSON on stdin)")
    up = sub.add_parser("up", help="set this project up and wait for turns: the one command you need")
    listener = sub.add_parser("listen", help="pick up relays automatically when it is your turn (no setup checks)")
    for ls in (up, listener):
        ls.add_argument("--once", action="store_true", help="check once and exit")
        ls.add_argument("--interval", type=int, default=30, help="seconds between checks (default 30)")
        ls.add_argument("--grace", type=int, default=600, help="seconds before stepping in for someone who has not picked up (default 600)")
        ls.add_argument("--stale", type=int, default=1800, help="seconds without a checkpoint before taking over from a driver who went quiet (default 1800)")
        ls.add_argument("--cooldown", type=int, default=3600, help="seconds to sit out after hitting a usage limit (default 3600)")
        ls.add_argument("--on-event", default="", metavar="CMD", help="shell command to run for every event (pickup, exit, park, ...); the event arrives as JSON on stdin and in $RELAY_EVENT, $RELAY_BRANCH, $RELAY_MESSAGE")
        ls.add_argument("--full", action="store_true", help="give unattended agents all your tools, skills and MCP servers, not only the coding ones (costs more tokens)")
        ls.add_argument("--named-only", action="store_true", help="do not join open relays; only take turns in relays that name you")
        ls.add_argument("--timeout", type=int, default=7200, help="longest a single unattended run may last, in seconds")
        ls.add_argument("--permission-mode", default="acceptEdits", help="Claude Code permission mode for unattended runs")
        ls.add_argument("--claude-args", default="", help="extra arguments passed to `claude`, as one quoted string")
    args = parser.parse_args(argv)

    if args.cmd is None and sys.stdin.isatty():  # a person typed `relay`; agents start the server with no terminal
        parser.print_help()
        print("\nNew here? Run `relay up` inside your project.")
        return 0
    if args.cmd in (None, "mcp"):
        from .server import main as serve

        serve()
        return 0
    if args.cmd == "hook":
        return _hook()
    if args.cmd in ("listen", "up"):
        import shlex

        from .listen import Options, listen

        opts = Options(
            args.interval, args.grace, args.timeout, args.permission_mode, shlex.split(args.claude_args),
            stale=args.stale, cooldown=args.cooldown, on_event=args.on_event, named_only=args.named_only, full=args.full,
        )
        try:
            if args.cmd == "up":
                from .up import setup

                if not setup():
                    return 1
            return listen(opts, once=args.once)
        except RelayError as e:
            print(f"relay: {e}", file=sys.stderr)
            return 1
    try:
        if args.cmd == "measure":
            print(_measure(args.transcript))
            return 0
        from .core import Relay

        relay = Relay(resolve=False)  # a person's command is never the driving agent's session
        if args.cmd in ("status", "say"):
            note = _find_relay(relay)
            if note:
                print(note)
        if args.cmd == "pass":
            print(relay.pass_turn(args.reason))
        else:
            print(relay.status() if args.cmd == "status" else relay.say(args.message))
        return 0
    except RelayError as e:
        print(f"relay: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
