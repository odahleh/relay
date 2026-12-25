"""Where relay state lives.

Everything shared is kept on a dedicated git branch, ``relay-log/<feature-branch>``,
checked out in a hidden worktree under ``.git/relay/``. The feature branch and its
pull request stay free of relay files; git is the only sync layer.

Layout of the log branch::

    state.json                  goal, driver, budgets, checkpoints, handoffs
    segments/0001-alice.jsonl   one file per stretch: the session trail, stubbed
    blobs/ab/abcdef….txt        bulky output, content-addressed, loaded on demand
    knowledge/<id>.json         cached findings, keyed to file hashes
    thread/<time>-<who>.json    messages, when no external thread is used
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
from pathlib import Path

from .gitutil import RelayError, git, git_log, run
from .scrub import scrub

RESULT_STUB_AT = 1500  # tool output longer than this is moved to a blob
TEXT_STUB_AT = 8000  # messages are kept inline much longer: they are the reasoning trail
INPUT_STUB_AT = 800  # long strings inside tool inputs (file bodies, patches)
PREVIEW = 300


class Local(dict):
    """local.json as it was read, so that saving changes only what this process changed."""

    def __init__(self, data: dict):
        super().__init__(data)
        self.base = copy.deepcopy(data)


def _merge(base: dict, mine: dict, theirs: dict) -> dict:
    out = dict(theirs)
    for k in set(base) | set(mine):
        if k not in mine:
            out.pop(k, None)
        elif k not in base or mine[k] != base[k]:
            nested = isinstance(mine[k], dict) and isinstance(theirs.get(k), dict)
            before = base.get(k) if isinstance(base.get(k), dict) else {}
            out[k] = _merge(before, mine[k], theirs[k]) if nested else mine[k]
    return out


NAME = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_.\-]{0,99}")
SHA = re.compile(r"[0-9a-f]{7,64}")
LONG_LIVED = re.compile(r"(?i)main|master|trunk|dev|devel|develop|development|stable|next|canary|gh-pages|qa|live|(?:main|master|trunk)-v?\d.*|support/.*|(?:pre-?prod|prod|production|staging|stage|uat|env|environments?|deploy|deployments?|releases?)(?:[/_-].*)?|v?\d+(?:\.(?:\d+|x))*")
BRANCH = re.compile(r"[\w./@+=#-]+")  # git allows `;` and `$` too, which would run when somebody pastes the command relay shows


def checked(state) -> dict:
    """state.json as written by anyone who can push. ValueError unless it is what relay itself would write,
    because these values end up in git commands, file names and notifications."""

    def need(good: bool, what: str) -> None:
        if not good:
            raise ValueError(f"the relay's state.json has a bad {what}")

    name = lambda x: isinstance(x, str) and bool(NAME.fullmatch(x))  # noqa: E731
    text = lambda x, most=20_000: x is None or (isinstance(x, str) and len(x) <= most)  # noqa: E731
    good_size = lambda x: isinstance(x, (int, float)) and 0 <= x < float("inf")  # noqa: E731
    sha = lambda x: not x or (isinstance(x, str) and bool(SHA.fullmatch(x)))  # noqa: E731
    need(isinstance(state, dict), "format")
    for k, empty in {"members": [], "rotation": [], "checkpoints": [], "handoffs": [], "people": {}, "out": {}, "stats": {}}.items():
        if k in state and state[k] is None:
            state[k] = empty
    for k in ("driver", "next"):
        need(state.get(k) is None or name(state[k]), k)
    for k in ("members", "rotation"):
        need(isinstance(state.get(k) or [], list) and all(name(x) for x in state.get(k) or []), k)
    for k in ("people", "out"):
        need(isinstance(state.get(k) or {}, dict) and all(name(x) for x in state.get(k) or {}), k)
    need(all(isinstance(v, dict) for v in (state.get("people") or {}).values()), "people")
    for k in ("goal", "branch"):
        need(isinstance(state.get(k, ""), str), k)
    need(isinstance(state.get("stretch", 0), int) and (state.get("quantum") is None or good_size(state["quantum"])), "stretch or quantum")
    need(len(state.get("goal") or "") <= 20_000, "goal: it is too long")
    need(sha(state.get("base_sha")), "base_sha")
    for k in ("checkpoints", "handoffs"):
        need(isinstance(state.get(k) or [], list) and all(isinstance(x, dict) for x in state.get(k) or []), k)
    for c in state.get("checkpoints") or []:
        need(sha(c.get("code_sha")) and name(c.get("driver") or "x"), "checkpoint")
        need(isinstance(c.get("summary", ""), str) and all(text(c.get(k)) for k in ("summary", "notes", "ts", "problem")), "checkpoint")
        c.setdefault("summary", "")
    for h in state.get("handoffs") or []:
        need(name(h.get("from") or "x") and name(h.get("to") or "x") and text(h.get("notes")) and text(h.get("ts"), 100), "handoff")
    need(isinstance(state.get("thread") or {}, dict), "thread")
    return state


def own_case(state: dict, me: str) -> dict:
    """GitHub names ignore case: if the relay knows me as @bob and I am @Bob, use my spelling."""
    fix = lambda x: me if isinstance(x, str) and x.lower() == me.lower() else x  # noqa: E731
    for k in ("driver", "next"):
        state[k] = fix(state.get(k))
    for k in ("members", "rotation"):
        if state.get(k):
            state[k] = list(dict.fromkeys(fix(x) for x in state[k]))
    for k in ("people", "out"):
        if state.get(k):
            state[k] = {fix(x): v for x, v in state[k].items()}
    return state


class Repo:
    def __init__(self, cwd: str | os.PathLike | None = None):
        candidates = [cwd] if cwd else [
            os.environ.get("RELAY_REPO"),
            os.getcwd(),
            os.environ.get("CLAUDE_PROJECT_DIR"),
        ]
        top = None
        for c in candidates:
            if not c or not os.path.isdir(c):
                continue
            p = git(c, "rev-parse", "--show-toplevel", check=False)
            if p.returncode == 0:
                top = Path(p.stdout.strip())
                break
        if top is None:
            raise RelayError(
                "Not inside a git repository. Start your agent inside the project, "
                "or pass repo_path to the relay start / pickup tool."
            )
        self.top = top
        common = git(top, "rev-parse", "--git-common-dir").stdout.strip()
        self.common = (top / common).resolve()
        self.branch = git(top, "branch", "--show-current").stdout.strip()
        self.has_remote = git(top, "remote", "get-url", "origin", check=False).returncode == 0
        self.relay_dir = self.common / "relay"
        self.local_path = self.relay_dir / "local.json"

    # -- machine-local state (never shared) ---------------------------------
    def local(self) -> dict:
        try:
            return Local(json.loads(self.local_path.read_text()))
        except (OSError, ValueError):
            return Local({})

    def save_local(self, data: dict) -> None:
        """Save my changes on top of whatever other relay processes in this clone saved meanwhile."""
        self.relay_dir.mkdir(parents=True, exist_ok=True)
        with (self.relay_dir / "local.lock").open("w") as lock:
            try:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX)
            except ImportError:  # Windows
                pass
            merged = _merge(getattr(data, "base", {}), data, dict(self.local()))
            tmp = self.local_path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(merged, indent=2))
            tmp.replace(self.local_path)
        if isinstance(data, Local):
            data.base = copy.deepcopy(dict(data))

    # -- thread posts waiting for the log to be pushed (never shared) --------
    def outbox(self) -> list[dict]:
        try:
            return json.loads((self.relay_dir / "outbox.json").read_text())
        except (OSError, ValueError):
            return []

    def save_outbox(self, rows: list[dict]) -> None:
        self.relay_dir.mkdir(parents=True, exist_ok=True)
        (self.relay_dir / "outbox.json").write_text(json.dumps(rows, indent=2))

    def me(self) -> str:
        if os.environ.get("RELAY_USER"):
            return re.sub(r"[^A-Za-z0-9_.\-]+", "-", os.environ["RELAY_USER"]).strip("-") or "someone"
        loc = self.local()
        if loc.get("me"):
            return loc["me"]
        name = ""
        p = run(["gh", "api", "user", "--jq", ".login"], self.top, check=False) if _has("gh") else None
        if p is not None and p.returncode == 0:
            name = p.stdout.strip()
        if not name:
            name = git(self.top, "config", "user.name", check=False).stdout.strip()
        name = re.sub(r"[^A-Za-z0-9_.\-]+", "-", name).strip("-") or re.sub(r"[^A-Za-z0-9_.\-]+", "-", os.environ.get("USER", "")).strip("-") or "someone"
        loc["me"] = name
        self.save_local(loc)
        return name

    # -- code branch --------------------------------------------------------
    def is_shared_branch(self) -> bool:
        """A branch other work depends on. Relay commits and pushes on its own, so it never does that here."""
        return bool(LONG_LIVED.fullmatch(self.branch)) or self.is_default_branch()

    def is_default_branch(self) -> bool:
        p = git(self.top, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
        if p.returncode == 0:
            return self.branch == p.stdout.strip().split("/", 1)[-1]
        if self.has_remote:  # origin/HEAD is only there after a clone
            p = git(self.top, "ls-remote", "--symref", "origin", "HEAD", check=False)
            m = re.match(r"ref: refs/heads/(\S+)\tHEAD", p.stdout)
            if p.returncode == 0 and m:
                return self.branch == m.group(1)
        return self.branch in ("main", "master")

    def dirty(self) -> bool:
        return bool(git(self.top, "status", "--porcelain").stdout.strip())

    def head(self) -> str:
        p = git(self.top, "rev-parse", "HEAD", check=False)
        return p.stdout.strip() if p.returncode == 0 else ""


def _shared(text: str) -> str:
    """Text on its way into the shared log: no secrets, and no home folder (it names the person's account)."""
    home = str(Path.home())
    return scrub(text).replace(home, "~") if len(home) > 1 else scrub(text)


def _shared_values(value):
    if isinstance(value, str):
        return _shared(value)
    if isinstance(value, dict):
        return {k: _shared_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_shared_values(v) for v in value]
    return value


def _has(tool: str) -> bool:
    from shutil import which

    return which(tool) is not None


def safe_name(branch: str) -> str:
    """A directory name for a branch: readable, and unique even for `a/b` versus `a__b`."""
    import hashlib

    return re.sub(r"[^A-Za-z0-9_.\-]+", "__", branch) + "-" + hashlib.sha1(branch.encode()).hexdigest()[:6]


class Store:
    def __init__(self, repo: Repo):
        self.repo = repo
        self._fetched = None
        self.lb = f"relay-log/{repo.branch}"
        self.wt = repo.relay_dir / "wt" / safe_name(repo.branch)
        self._remote_ref = f"refs/remotes/origin/{self.lb}"
        self._shared_mark = repo.relay_dir / "shared" / safe_name(repo.branch)

    def withdrawn(self) -> bool:
        """This log was on the remote and is not any more: somebody deleted it, so it must not be pushed back."""
        known = git_log(self.repo.top, "show-ref", "--verify", "-q", self._remote_ref, check=False).returncode == 0
        if known:
            self._shared_mark.parent.mkdir(parents=True, exist_ok=True)
            self._shared_mark.touch()
            return False
        return self._shared_mark.exists()

    def discard_leftovers(self) -> None:
        """A relay command that was killed halfway leaves changes nobody committed. They never happened.
        Only call this while holding the clone's lock: then no other command is halfway."""
        stale = Path(git_log(self.wt, "rev-parse", "--path-format=absolute", "--git-path", "index.lock", check=False).stdout.strip() or "/nonexistent")
        if stale.exists():
            stale.unlink(missing_ok=True)
        if not git_log(self.wt, "status", "--porcelain", check=False).stdout.strip() and git_log(self.wt, "branch", "--show-current", check=False).stdout.strip():
            return
        git_log(self.wt, "rebase", "--abort", check=False)
        if git_log(self.wt, "reset", "-q", "--hard", check=False).returncode != 0:  # killed before the very first commit
            git_log(self.wt, "read-tree", "--empty", check=False)
        git_log(self.wt, "clean", "-fdq", check=False)

    def retire(self) -> None:
        """Make room for a new relay on a branch whose log somebody deleted from the remote."""
        git_log(self.repo.top, "worktree", "remove", "--force", self.wt, check=False)
        git_log(self.repo.top, "branch", "-m", self.lb, f"relay-rescue/log-{safe_name(self.repo.branch)}-{int(time.time())}", check=False)
        self._shared_mark.unlink(missing_ok=True)

    # -- worktree -----------------------------------------------------------
    def ensure(self, create: bool = False) -> None:
        r = self.repo
        if not r.branch:
            raise RelayError("You are on a detached HEAD. Check out the relay's branch first.")
        if (self.wt / ".git").exists():
            self._unsparse()
            return
        old = self.wt.parent / re.sub(r"[^A-Za-z0-9_.\-]+", "__", r.branch)  # the name used before 0.2
        if (old / ".git").exists():
            p = git_log(old, "branch", "--show-current", check=False)
            if p.stdout.strip() == self.lb:
                git_log(r.top, "worktree", "move", old, self.wt, check=False)
                if (self.wt / ".git").exists():
                    self._unsparse()
                    return
        git_log(r.top, "worktree", "prune", check=False)
        if r.has_remote:
            self._fetched = git_log(r.top, "fetch", "-q", "origin", f"+refs/heads/{self.lb}:{self._remote_ref}", check=False)
        has_local = git_log(r.top, "show-ref", "--verify", "-q", f"refs/heads/{self.lb}", check=False).returncode == 0
        has_remote = git_log(r.top, "show-ref", "--verify", "-q", self._remote_ref, check=False).returncode == 0
        self.wt.parent.mkdir(parents=True, exist_ok=True)
        if has_local:
            git_log(r.top, "worktree", "add", "-q", self.wt, self.lb)
        elif has_remote:
            self._refuse_attributes()
            git_log(r.top, "worktree", "add", "-q", "-b", self.lb, self.wt, f"origin/{self.lb}")
        elif create:
            git_log(r.top, "worktree", "add", "-q", "--detach", "--no-checkout", self.wt)
            git_log(self.wt, "symbolic-ref", "HEAD", f"refs/heads/{self.lb}")
            git_log(self.wt, "read-tree", "--empty")  # an empty index, even where a sparse checkout hides paths
            git_log(self.wt, "clean", "-fdxq")
        else:
            raise RelayError(
                f"No relay found for branch `{r.branch}`. Check out the branch the relay "
                "was started on (and `git fetch`), or call the relay `start` tool to begin one."
            )
        self._unsparse()

    def _unsparse(self) -> None:
        """The log is not the project: a clone's sparse-checkout rules must not apply to it."""
        if git_log(self.wt, "config", "--get", "core.sparseCheckout", check=False).stdout.strip() == "true":
            git_log(self.wt, "sparse-checkout", "disable", check=False)

    def ahead(self) -> int:
        """How many log commits exist only on this machine."""
        if not self.repo.has_remote or not (self.wt / ".git").exists():
            return 0
        known = git_log(self.repo.top, "show-ref", "--verify", "-q", self._remote_ref, check=False).returncode == 0
        p = git_log(self.wt, "rev-list", "--count", f"{self._remote_ref}..{self.lb}" if known else self.lb, check=False)
        return int(p.stdout.strip() or 0) if p.returncode == 0 else 0

    def sync(self, push: bool = True) -> None:
        """Bring in the other side's log commits, and send any of mine that an earlier push left behind."""
        if not self.repo.has_remote:
            return
        ref = f"{self.lb}:{self.lb}"
        p, self._fetched = self._fetched, None
        p = p or git_log(self.repo.top, "fetch", "-q", "origin", f"+refs/heads/{self.lb}:{self._remote_ref}", check=False)
        if p.returncode != 0:  # not on the remote yet, deleted from it, or offline
            if "couldn't find remote ref" in p.stderr:
                self.withdrawn()  # notes that it had been shared
                git_log(self.repo.top, "update-ref", "-d", self._remote_ref, check=False)
            if push and not self.withdrawn() and self.ahead():
                git_log(self.wt, "push", "-q", "origin", ref, check=False)
                git_log(self.repo.top, "fetch", "-q", "origin", f"+refs/heads/{self.lb}:{self._remote_ref}", check=False)
            return
        self._refuse_attributes()
        p = git_log(self.wt, "rebase", "-q", "--autostash", self._remote_ref, check=False)
        if p.returncode != 0:
            # Someone else changed the relay at the same moment and got there first. Their version
            # stands; drop mine so this clone is not left stuck on a conflict nobody can see.
            git_log(self.wt, "rebase", "--abort", check=False)
            kept = ""
            mine = git_log(self.wt, "diff", "--name-only", f"{self._remote_ref}...{self.lb}", "--", "segments", check=False)
            if mine.stdout.strip():  # part of the conversation is only here
                name = f"relay-rescue/log-{safe_name(self.repo.branch)}-{int(time.time())}"
                if git_log(self.wt, "branch", name, self.lb, check=False).returncode == 0:
                    kept = f" Your part of the log is kept on the local branch `{name}`."
            git_log(self.wt, "reset", "-q", "--hard", self._remote_ref, check=False)
            git_log(self.wt, "clean", "-fdq", check=False)
            raise RelayError(
                "A teammate changed this relay at the same moment and got there first, so your last relay "
                f"action was NOT saved.{kept} Call pickup to see where things stand before doing anything else."
            )
        if push and self.ahead():
            git_log(self.wt, "push", "-q", "origin", ref, check=False)
            git_log(self.repo.top, "fetch", "-q", "origin", f"+refs/heads/{self.lb}:{self._remote_ref}", check=False)

    def commit(self, message: str, push: bool = False) -> str | None:
        """Commit the log. Returns an error string if a requested push failed."""
        p = git_log(self.wt, "add", "--sparse", "-A", check=False)
        if p.returncode != 0:  # git before 2.34 has no --sparse
            p = git_log(self.wt, "add", "-A", check=False)
        if p.returncode != 0:
            return "could not stage the log: " + p.stderr.strip()[:300]
        if git_log(self.wt, "diff", "--cached", "--quiet", check=False).returncode != 0:
            p = git_log(self.wt, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", message, check=False)
            if p.returncode != 0:
                return "could not commit the log: " + (p.stderr or p.stdout).strip()[:300]
        if not push or not self.repo.has_remote:
            return None
        if self.withdrawn():
            return "somebody deleted this relay's log from the remote"
        ref = f"{self.lb}:{self.lb}"
        p = git_log(self.wt, "push", "-q", "origin", ref, check=False)
        if p.returncode != 0:
            self.sync(push=False)
            p = git_log(self.wt, "push", "-q", "origin", ref, check=False)
        if p.returncode != 0:
            return p.stderr.strip()[:300] or "push failed"
        git_log(self.repo.top, "update-ref", self._remote_ref, f"refs/heads/{self.lb}", check=False)
        self.withdrawn()  # notes that it is shared now
        return None

    # -- state --------------------------------------------------------------
    def load(self) -> dict | None:
        try:
            text = (self.wt / "state.json").read_text()
        except OSError:
            return None
        try:
            return checked(json.loads(text))
        except (ValueError, RecursionError) as e:
            raise RelayError(f"This relay's log cannot be used: {str(e)[:200]}.") from e

    def _refuse_attributes(self) -> None:
        """Git before 2.41 cannot be told to leave .gitattributes alone, and they can name a program from git's settings."""
        p = git_log(self.repo.top, "ls-tree", "-r", "--name-only", self._remote_ref, check=False)
        if any(line.rpartition("/")[2].lower() == ".gitattributes" for line in p.stdout.splitlines()):
            raise RelayError("This relay's log cannot be used: it contains .gitattributes, which relay never writes.")

    def refuse_links(self) -> None:
        """Relay never writes a symlink here. One that somebody pushed could point at any file on this machine."""
        p = git_log(self.wt, "ls-files", "-s", check=False)
        if any(line.startswith("120000") for line in p.stdout.splitlines()):
            raise RelayError("This relay's log cannot be used: it contains a symbolic link, which relay never writes.")

    def save(self, state: dict) -> None:
        (self.wt / "state.json").write_text(json.dumps(state, indent=2) + "\n")

    # -- blobs --------------------------------------------------------------
    def blob_put(self, text: str) -> str:
        bid = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
        path = self.wt / "blobs" / bid[:2] / f"{bid}.txt"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return bid

    def blob_get(self, bid: str) -> str:
        bid = re.sub(r"[^0-9a-f]", "", bid.lower())
        if len(bid) < 6:
            raise RelayError("Give the blob id shown in the log, e.g. recall(id='ab12cd34ef567890').")
        home = (self.wt / "blobs").resolve()
        matches = [m for m in (self.wt / "blobs" / bid[:2]).glob(f"{bid}*.txt") if home in m.resolve().parents]
        if len(matches) != 1 or matches[0].is_symlink():
            raise RelayError(f"No stored output with id {bid}.")
        return matches[0].read_text()

    # -- trail --------------------------------------------------------------
    def _stub_value(self, value):
        if isinstance(value, str):
            if len(value) > INPUT_STUB_AT:
                bid = self.blob_put(value)
                return f"[{len(value)} chars stored, recall(id='{bid}')] {value[:120]}…"
            return value
        if isinstance(value, dict):
            return {k: self._stub_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._stub_value(v) for v in value]
        return value

    def append_events(self, stretch: int, login: str, events: list[dict]) -> tuple[int, int, int]:
        """Scrub, stub and append events. Returns (count, raw_chars, stored_chars)."""
        if not events:
            return 0, 0, 0
        seg = self.wt / "segments" / f"{stretch:04d}-{login}.jsonl"
        seg.parent.mkdir(parents=True, exist_ok=True)
        index = sum(1 for _ in seg.open()) if seg.exists() else 0
        raw = stored = 0
        with seg.open("a") as f:
            for ev in events:
                out = {"i": index, "ts": ev.get("ts", ""), "kind": ev["kind"]}
                if ev["kind"] == "tool_use":
                    # Each value by itself first: inside JSON, line breaks are escaped and hide `SECRET=` lines.
                    raw_input = _shared(json.dumps(_shared_values(ev.get("input", {})), ensure_ascii=False))
                    raw += len(raw_input)
                    out["tool"] = ev.get("tool", "")
                    out["id"] = ev.get("id", "")
                    try:
                        out["input"] = self._stub_value(json.loads(raw_input))
                    except ValueError:
                        out["input"] = self._stub_value(raw_input)
                else:
                    text = _shared(ev.get("text", ""))
                    raw += len(text)
                    limit = RESULT_STUB_AT if ev["kind"] == "tool_result" else TEXT_STUB_AT
                    if ev["kind"] == "tool_result":
                        out["id"] = ev.get("id", "")
                    if len(text) > limit:
                        out["text"] = text[:PREVIEW]
                        out["blob"] = self.blob_put(text)
                        out["chars"] = len(text)
                    else:
                        out["text"] = text
                line = json.dumps(out, ensure_ascii=False)
                stored += len(line)
                f.write(line + "\n")
                index += 1
        return len(events), raw, stored

    def segments(self) -> list[Path]:
        return sorted((self.wt / "segments").glob("*.jsonl"))

    def iter_events(self, stretch: int | None = None):
        """Yield (stretch_number, login, event) in order."""
        for seg in self.segments():
            num, _, login = seg.stem.partition("-")
            if stretch is not None and int(num) != stretch:
                continue
            with seg.open() as f:
                for line in f:
                    try:
                        yield int(num), login, json.loads(line)
                    except ValueError:
                        continue


def render(stretch: int, ev: dict, preview: int = PREVIEW) -> str:
    """One event as a compact line an agent can read and refer back to."""
    ref = f"[{stretch}:{ev['i']}]"
    kind = ev["kind"]
    if kind == "tool_use":
        body = json.dumps(ev.get("input", {}), ensure_ascii=False)
        if len(body) > 600:
            body = body[:600] + "…"
        return f"{ref} tool_use {ev.get('tool', '')} {body}"
    text = ev.get("text", "")
    if ev.get("blob"):
        head = text[:preview].replace("\n", " ⏎ ")
        return f"{ref} {kind} ({ev['chars']} chars, recall(id='{ev['blob']}')) {head}…"
    # Continuation lines are marked, so that text an agent merely read cannot pass for a section of relay's own.
    text = text.replace("\n", "\n| ")
    if kind == "tool_result":
        return f"{ref} tool_result {text}"
    return f"{ref} {kind}: {text}"
