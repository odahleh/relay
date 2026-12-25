"""Stands in for a headless agent in listener tests. Behaviour comes from FAKE_AGENT."""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from relay_mcp.core import Relay

plan = os.environ.get("FAKE_AGENT", "noop")
if plan == "noop":
    sys.exit(0)
if plan == "limit":  # the account has nothing left: the agent cannot even start
    print("Claude usage limit reached. Your limit will reset at 3pm.")
    sys.exit(1)
if plan == "crash":  # fails for a reason relay does not know
    print("Something new went wrong")
    sys.exit(1)
if plan == "logged-out":
    print("Failed to authenticate: OAuth session expired and could not be refreshed")
    sys.exit(1)
wd = Path(os.environ["RELAY_REPO"])
print(Relay(str(wd)).pickup(force="force=true" in os.environ.get("RELAY_PROMPT", "")))
if plan == "limit-midturn":
    (wd / "app.py").open("a").write("# half-done\n")
    print("API Error: 429 rate_limit_error")
    sys.exit(1)
if plan == "crash-midturn":
    (wd / "app.py").open("a").write("# half-done\n")
    print("Something new went wrong")
    sys.exit(1)
if plan == "die-midturn":  # the machine goes away without a word
    (wd / "app.py").open("a").write("# lost work\n")
    sys.exit(0)
if plan == "blocked-commit":
    (wd / "app.py").open("a").write("# too long\n")
    print(Relay(str(wd)).checkpoint("tried"))
    sys.exit(0)
if plan == "work-handoff":
    with (wd / "app.py").open("a") as f:
        f.write(f"# turn by {os.environ['RELAY_USER']}\n")
    ts = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    usage = {"input_tokens": 100, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 10000, "output_tokens": 200}
    line = {"type": "assistant", "timestamp": ts, "message": {"id": "msg_" + ts, "content": [{"type": "text", "text": "did a turn"}], "usage": usage}}
    with open(os.environ["RELAY_TRANSCRIPT"], "a") as f:
        f.write(json.dumps(line) + "\n")
    out = Relay(str(wd)).checkpoint("a turn of work")
    assert "QUANTUM REACHED" in out, out
    print(Relay(str(wd)).handoff("did my turn; continue"))
elif plan == "finish":
    print(Relay(str(wd)).finish("all done"))
elif plan == "park":
    print(Relay(str(wd)).park("which colour?"))
