"""Command line: `relay` with no arguments runs the MCP server."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from . import __version__
from .gitutil import RelayError, git, git_alone, plain, relay_cmd


def _measure(path: str | None) -> str:
    """How much of a transcript is bulky output that relay would store out of line?"""
    from .store import INPUT_STUB_AT, PREVIEW, RESULT_STUB_AT, TEXT_STUB_AT
    from .codex import home as codex_home
    from .transcript import config_dir, normalize, read_new, usage_since

    if path:
        target = Path(path)
    else:
        files = [*(config_dir() / "projects").glob("*/*.jsonl"), *(codex_home() / "sessions").glob("*/*/*/rollout-*.jsonl")]
        files.sort(key=lambda p: p.stat().st_mtime)
        if not files:
            return "No Claude Code or Codex sessions found."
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
        if time.time() - lb.get("hook_checked", 0) < 10:
            return 0
        lb["hook_checked"] = time.time()
        state = relay.store.load()
        if not state or state.get("driver") != relay.me:
            relay._save_local()
            return 0
        line, frac = relay.budget_status(state)
        if frac is not None and frac < 1 and not (state["people"].get(relay.me) or {}).get("budget"):
            frac = 0  # a turn has no early warning: agents take it as a reason to stop
        level = 0 if frac is None else 2 if frac >= 1 else 1 if frac >= WARN_AT else 0
        if level > lb.get("announced", 0):
            lb["announced"] = level
            if "QUANTUM REACHED" in line and os.environ.get("RELAY_UNATTENDED"):
                line = line.split(" QUANTUM REACHED")[0] + " Your turn is used up: finish the edit you are on, then call checkpoint with notes for the next agent. It hands off by itself."
            event = data.get("hook_event_name") or "PostToolUse"
            print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": f"[relay] {line}"}}))
        relay._save_local()
    except Exception:
        pass
    return 0


def _units(text: str) -> int:
    m = re.fullmatch(r"([0-9][0-9_,]*(?:\.[0-9]+)?)([kKmM]?)", text.strip())
    if not m:
        raise argparse.ArgumentTypeError("give a number of units, such as 400000, 400k or 1.5m")
    return int(float(re.sub("[_,]", "", m[1])) * {"": 1, "k": 1_000, "m": 1_000_000}[m[2].lower()])


def _agent_command(args) -> str:
    from .core import Relay

    if not os.environ.get("RELAY_AGENT") and not os.environ.get("CLAUDE_CODE_SESSION_ID") and not os.environ.get("CLAUDECODE"):
        os.environ["RELAY_AGENT"] = "other"  # nothing says whose session this is, so never guess one to log
    relay = Relay()
    notes = getattr(args, "notes", "")
    if notes == "-":
        notes = sys.stdin.read()
    if args.cmd == "start":
        return relay.start(args.goal)
    if args.cmd == "pickup":
        return relay.pickup(force=args.force)
    if args.cmd == "checkpoint":
        return relay.checkpoint(args.summary, notes)
    if args.cmd == "recall":
        return relay.recall(args.query, args.id)
    end = {"handoff": relay.handoff, "finished": relay.finish, "needs_human": relay.park}[args.outcome]
    return end(notes)


def _find_relay(relay) -> None:
    """Someone who joined by listener is rarely on the relay's branch: point the command at the relay anyway."""
    from .listen import remote_states
    from .store import Store

    states = remote_states(relay.repo)
    if relay.repo.branch in states:
        return
    live = {b: s for b, s in states.items() if s.get("status", "active") != "done"}
    if not live and states:  # the one that ended last
        live = dict([max(states.items(), key=lambda x: ((x[1].get("handoffs") or [{}])[-1].get("ts") or ""))])
    if len(live) == 1:
        relay.repo.branch = next(iter(live))
        relay.store = Store(relay.repo)
        return
    if live:
        rows = "\n".join(f"  {b}: {s.get('goal', '')[:80]}" for b, s in sorted(live.items()))
        raise RelayError(f"several relays are running here; switch to the branch of the one you mean:\n{rows}")
    if not (relay.store.wt / ".git").exists():
        raise RelayError('no relay is running here. To start one, run: ' + relay_cmd() + ' up "<goal>"')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="relay", description="One coding task, shared by your whole team's agents.", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=(
        "for agents without MCP:  start, pickup, checkpoint, end, recall\n"
        "less common:             listen (up without the checks), mcp (the tool server), hook, measure\n\n"
        "Every command explains itself: relay up --help"
    ))
    parser.add_argument("-v", "--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND")
    up = sub.add_parser("up", help="set this project up, start a relay if you give a goal, and take turns")
    sub.add_parser("status", help="what is going on: who is driving, what was done, what it cost")
    say = sub.add_parser("say", help="tell the agent something: it reads it at its next checkpoint")
    say.add_argument("message")
    # Commands without a help text are left out of the list above; the epilog names them.
    sub.add_parser("mcp")
    measure = sub.add_parser("measure")
    measure.add_argument("transcript", nargs="?")
    ps = sub.add_parser("pass", help="out of tokens? give your turn to the next person")
    ps.add_argument("reason", nargs="?", default="")
    sub.add_parser("hook")
    up.add_argument("goal", nargs="*", help="start a relay for this right away (leave it out to wait for other people's)")
    up.add_argument("--turn", type=_units, metavar="UNITS", help="with a goal: the turn size, in input-token equivalents such as 400k (the default)")
    listener = sub.add_parser("listen")
    for ls in (up, listener):
        ls.add_argument("--once", action="store_true", help="check once and exit")
        ls.add_argument("--interval", type=int, default=30, help="seconds between checks when no relay is running (default 30; every 6 seconds while one is)")
        ls.add_argument("--grace", type=int, default=600, help="seconds before stepping in for someone who has not picked up (default 600)")
        ls.add_argument("--stale", type=int, default=1800, help="seconds without a checkpoint before taking over from a driver who went quiet (default 1800)")
        ls.add_argument("--cooldown", type=int, default=3600, help="seconds to sit out after hitting a usage limit (default 3600)")
        ls.add_argument("--on-event", default="", metavar="CMD", help="shell command to run for every event (pickup, exit, park, ...); the event arrives as JSON on stdin and in $RELAY_EVENT, $RELAY_BRANCH, $RELAY_MESSAGE")
        ls.add_argument("--no-notify", action="store_true", help="no desktop notification when a relay needs an answer or is finished")
        ls.add_argument("--full", action="store_true", help="give unattended agents all your tools, skills and MCP servers, not only the coding ones (costs more tokens)")
        ls.add_argument("--named-only", action="store_true", help="do not join open relays; only take turns in relays that name you")
        ls.add_argument("--timeout", type=int, default=7200, help="longest a single unattended run may last, in seconds")
        ls.add_argument("--permission-mode", default="acceptEdits", help="Claude Code only: permission mode for unattended runs")
        ls.add_argument("--agent", metavar="AGENT", help="which agent takes your turns: claude, codex, or the command of any other, such as 'my-agent run' (default: Claude Code if you are signed in to it, else Codex)")
        ls.add_argument("--allow", action="append", default=[], metavar="CMD", help="Claude Code only: a shell command unattended agents may run, such as 'npm test' (repeatable)")
        ls.add_argument("--setup", default="", metavar="CMD", help="shell command to run in the agent's own folder before each of your turns, such as 'npm ci'. It is a fresh checkout, without ignored files; yours is in $RELAY_MAIN")
        ls.add_argument("--max-turn", type=_units, default=2_000_000, metavar="UNITS", help="the most your agent spends on one turn, whatever turn size the relay has (default 2000000)")
        ls.add_argument("--agent-args", "--claude-args", default="", help="extra arguments passed to the agent, as one quoted string")
    # For agents without MCP: the same tools as shell commands.
    begin = sub.add_parser("start", description='(for agents) start a relay and drive it. People: use `relay up "<goal>"`')
    begin.add_argument("goal")
    pick = sub.add_parser("pickup", description='(for agents) take the turn and load the context')
    pick.add_argument("--force", action="store_true")
    cp = sub.add_parser("checkpoint", description='(for agents) save progress')
    cp.add_argument("summary")
    cp.add_argument("--notes", default="", help="what the next agent should know; - reads standard input")
    fin = sub.add_parser("end", description='(for agents) end the turn')
    fin.add_argument("outcome", choices=["handoff", "finished", "needs_human"])
    fin.add_argument("--notes", required=True, help="state of the task, summary, or question; - reads standard input")
    rec = sub.add_parser("recall", description='(for agents) search the log and cached findings')
    rec.add_argument("query", nargs="?", default="")
    rec.add_argument("--id", default="", help="read one stored output in full")
    if (sys.argv[1:] if argv is None else argv)[:1] == ["help"]:
        argv = ["--help"]
    args = parser.parse_args(argv)
    if args.cmd not in (None, "mcp"):
        for stream in (sys.stdout, sys.stderr):  # a terminal that cannot show ✓ must not stop relay
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(errors="replace", line_buffering=True)

    if args.cmd is None and sys.stdin.isatty():  # a person typed `relay`; agents start the server with no terminal
        parser.print_help()
        print(f"\nNew here? Run this inside your project: {relay_cmd()} up")
        return 0
    if args.cmd in (None, "mcp"):
        from .server import main as serve

        serve()
        return 0
    if args.cmd == "hook":
        return _hook()
    if args.cmd in ("listen", "up"):
        import shlex

        from .listen import Options, kick_off, listen

        if args.agent and args.agent.startswith(("./", "../")):  # it runs in another folder than this one
            args.agent = os.path.abspath(args.agent.split()[0]) + args.agent[len(args.agent.split()[0]):]
        opts = Options(
            interval=args.interval, grace=args.grace, stale=args.stale, cooldown=args.cooldown, timeout=args.timeout,
            permission_mode=args.permission_mode, agent_args=shlex.split(args.agent_args), agent=args.agent or "claude",
            allow=args.allow, setup=args.setup, max_turn=args.max_turn, on_event=args.on_event, named_only=args.named_only, full=args.full,
            notify=sys.stdout.isatty() and not args.once and not args.no_notify and not args.on_event,
        )
        try:
            if args.cmd == "up":
                from .up import setup

                args.goal = " ".join(args.goal).strip()
                if args.turn is not None and not args.goal:
                    raise RelayError(f'--turn is for starting a relay: {relay_cmd()} up "<goal>" --turn ...')
                opts.agent = setup(agent=args.agent, starting=bool(args.goal), allow=args.allow, prepare=args.setup)
                if not opts.agent:
                    return 1
                if args.goal:
                    print("\nStarting the relay…")
                    print(f"\nStarted a relay on `{kick_off(args.goal, args.turn)}`. Teammates join by running this in their clone:\n\n  {relay_cmd()} up\n\nLeave this running.")
            return listen(opts, once=args.once, started=args.cmd == "up" and bool(args.goal))
        except RelayError as e:
            print(f"relay: {e}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\nStopped.", file=sys.stderr)
            return 130
    try:
        if args.cmd == "measure":
            print(_measure(args.transcript))
            return 0
        from .core import Relay

        if args.cmd in ("start", "pickup", "checkpoint", "end", "recall"):
            said = _agent_command(args)
            print(plain(said))
            return 1 if said.startswith("NOT ENDED") else 0
        relay = Relay(resolve=False)  # a person's command is never the driving agent's session
        _find_relay(relay)
        if args.cmd == "pass":
            from .listen import dedicated, workdir

            # Passing a turn commits what is unfinished, so do it where that branch is checked out.
            wd = workdir(relay.repo, relay.repo.branch)
            print(plain(Relay(str(wd), resolve=False).pass_turn(args.reason, alone=True)))
            if dedicated(wd):  # leave the branch free to be checked out
                git_alone(wd, "switch", "-q", "--detach", check=False)
        else:
            print(plain(relay.status() if args.cmd == "status" else relay.say(args.message)))
        return 0
    except RelayError as e:
        print(plain(f"relay: {e}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
