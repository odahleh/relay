"""Thread adapters: where progress is posted and teammates reply.

An adapter has ``post(body, author)`` and ``unread(cursor, allowed)``. Two ship
today: a GitHub issue or pull request (through the ``gh`` CLI, so there are no
tokens to configure), and a local thread kept in the log branch itself.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from shutil import which

from .gitutil import RelayError, now_iso, relay_cmd, run

_can_push: dict[tuple[str, str], bool] = {}

MARK = "<!-- relay -->"  # hidden marker on the agent's own posts


class LocalThread:
    """Messages kept in the log branch, one small file each so that two people
    writing at the same time never conflict."""

    kind = "local"

    def __init__(self, store):
        self.dir = store.wt / "thread"

    def describe(self) -> str:
        return f"local thread (teammates write with `{relay_cmd()} say \"…\"`, read with `{relay_cmd()} status`)"

    def _rows(self) -> list[dict]:
        rows = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                rows.append({**json.loads(path.read_text()), "id": path.stem})
            except ValueError:
                pass
        return rows

    def _append(self, body: str, author: str, bot: bool) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        ts = now_iso()
        # Names sort in the order things were said, also within one second: a later message may correct an earlier one.
        name = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S-%f}-{author}-{uuid.uuid4().hex[:6]}.json"
        (self.dir / name).write_text(json.dumps({"author": author, "body": body, "ts": ts, "bot": bot}, ensure_ascii=False) + "\n")

    def post(self, body: str, author: str) -> None:
        self._append(body, author, bot=True)

    def say(self, body: str, author: str) -> None:
        self._append(body, author, bot=False)

    def unread(self, cursor, allowed: set[str]) -> tuple[list[dict], list, int]:
        """``cursor`` is the list of message ids already delivered."""
        seen = set(cursor) if isinstance(cursor, list) else set()
        rows = self._rows()
        fresh = [r for r in rows if r["id"] not in seen and not r.get("bot")]
        new = [r for r in fresh if r.get("author") in allowed]
        return new, [r["id"] for r in rows], len(fresh) - len(new)


def repo_from_url(url: str) -> str | None:
    """`owner/name` from a GitHub remote URL, so no API call is needed to learn it."""
    m = re.search(r"github\.com[:/]+([^/\s]+/[^/\s]+?)(?:\.git)?/?$", url or "")
    return m.group(1) if m else None


class GitHubThread:
    kind = "github"

    def __init__(self, top, repo: str, number: int, url: str = ""):
        self.top, self.repo, self.number, self.url = top, repo, int(number), url

    def describe(self) -> str:
        return self.url or f"{self.repo}#{self.number}"

    @staticmethod
    def _check_gh() -> None:
        if which("gh") is None:
            raise RelayError("The GitHub thread needs the `gh` CLI (https://cli.github.com). Or use thread='local'.")

    @classmethod
    def repo_name(cls, top) -> str:
        name = repo_from_url(run(["git", "remote", "get-url", "origin"], top, check=False).stdout.strip())
        if name:
            return name
        cls._check_gh()
        return run(["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], top).stdout.strip()

    @classmethod
    def create(cls, top, title: str, body: str) -> "GitHubThread":
        repo = cls.repo_name(top)
        cls._check_gh()
        # REST, like every other call here: some environments can reach it but not GraphQL.
        p = run(
            ["gh", "api", "-X", "POST", f"repos/{repo}/issues", "-f", f"title={title}", "-F", "body=@-", "--jq", ".html_url"],
            top, input=f"{body}\n\n{MARK}",
        )
        url = (p.stdout.strip().splitlines() or [""])[-1]
        m = re.search(r"/(\d+)$", url)
        if not m:
            raise RelayError(f"Could not read the new issue number from: {url}")
        return cls(top, repo, int(m.group(1)), url)

    @classmethod
    def attach(cls, top, number: int) -> "GitHubThread":
        repo = cls.repo_name(top)
        p = run(["gh", "api", f"repos/{repo}/issues/{number}", "--jq", ".html_url"], top, check=False)
        if p.returncode != 0:
            raise RelayError(f"No issue or pull request #{number} in {repo}.")
        return cls(top, repo, number, p.stdout.strip())

    def post(self, body: str, author: str) -> None:
        self._check_gh()
        run(
            ["gh", "api", "-X", "POST", f"repos/{self.repo}/issues/{self.number}/comments", "-F", "body=@-", "--silent"],
            self.top,
            input=f"{body}\n\n{MARK}",
        )

    def _trusted(self, comment: dict) -> bool:
        """Whether GitHub says this person can push here. A matching name is not enough: a relay name can come from
        `git config`, and then a stranger may own that name on GitHub."""
        key = (self.repo.lower(), comment["author"].lower())
        if key not in _can_push:
            p = run(["gh", "api", f"repos/{self.repo}/collaborators/{comment['author']}/permission", "--jq", ".permission"], self.top, check=False)
            if p.returncode != 0:
                return comment.get("association") in ("OWNER", "MEMBER", "COLLABORATOR")
            _can_push[key] = p.stdout.strip() in ("admin", "maintain", "write")
        return _can_push[key]

    def unread(self, cursor, allowed: set[str]) -> tuple[list[dict], int, int]:
        """New human comments from relay members who can push to the repository. Returns (messages, cursor, ignored)."""
        self._check_gh()
        p = run(
            [
                "gh", "api", f"repos/{self.repo}/issues/{self.number}/comments?per_page=100", "--paginate",
                "--jq", ".[] | {id, author: .user.login, body, ts: .created_at, association: .author_association}",
            ],
            self.top,
        )
        cursor = cursor if isinstance(cursor, int) else 0
        allowed_lower = {a.lower() for a in allowed}
        messages, ignored, top_id = [], 0, cursor
        for line in p.stdout.splitlines():
            try:
                c = json.loads(line)
            except ValueError:
                continue
            if c["id"] <= cursor:
                continue
            top_id = max(top_id, c["id"])
            if MARK in (c.get("body") or ""):
                continue
            if (c.get("author") or "").lower() not in allowed_lower or not self._trusted(c):
                ignored += 1  # on a public repo anyone can comment; only members steer
                continue
            messages.append(c)
        return messages, top_id, ignored


def flush_outbox(repo, branches: set[str] | None = None) -> list[str]:
    """Post queued updates whose relay log has reached the remote. Returns what could not be posted."""
    rows, kept, errors, blocked = repo.outbox(), [], [], set()
    if not rows:
        return []
    for row in rows:
        b = row.get("branch")
        if (branches is not None and b not in branches) or b in blocked:
            kept.append(row)
            continue
        try:
            GitHubThread(repo.top, row["repo"], row["number"]).post(row["body"], row.get("author", ""))
        except RelayError as e:
            kept.append(row)
            blocked.add(b)  # keep this relay's later posts in order behind it
            errors.append(f"An update for {row['repo']}#{row['number']} has not reached the thread and will be retried: {str(e)[:200]}")
    repo.save_outbox(kept)
    return errors


def thread_repo(value: str) -> str:
    """owner/name when the thread was given as a URL, else ""."""
    m = re.search(r"github\.com/([^/\s]+/[^/\s]+)/(?:issues|pull)/\d+", value or "")
    return m.group(1) if m else ""


def parse_thread_arg(value: str) -> tuple[str, int | None]:
    """'local' | 'new' | '12' | '#12' | an issue/PR URL -> (kind, number)."""
    v = (value or "local").strip().lower()
    if v in ("local", "none", ""):
        return "local", None
    if v in ("new", "issue", "github"):
        return "new", None
    m = re.fullmatch(r"#?(\d+)", v) or re.search(r"github\.com/[^/\s]+/[^/\s]+/(?:issues|pull)/(\d+)", v)
    if m:
        return "attach", int(m.group(1))
    raise RelayError("thread must be 'local', 'new', or an existing issue / pull request number.")
