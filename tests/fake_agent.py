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
wd = Path(os.environ["RELAY_REPO"])
print(Relay(str(wd)).pickup())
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
