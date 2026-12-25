"""Best-effort secret redaction before anything is written to the shared log.

This is a safety net, not a guarantee: the log branch is pushed to the same
remote as the code, so treat it with the same care as the repository itself.
"""

from __future__ import annotations

import re

_PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("api-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b")),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("bearer", re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/\-]{20,}=*")),
    ("url-credentials", re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^\s:/@]+):[^\s@/]+@")),
    (
        # {"password": "…"}, apiKey = '…', client_secret: "…", also inside JSON that was itself escaped
        "quoted",
        re.compile(
            r"""(?i)((?:\b|_)(?:[a-z0-9_\-]*(?:secret|passwd|password|api_?key|private_?key|access_?key|auth_?token|access_?token|refresh_?token))\\*["']?\s*(?::|=(?!=))\s*\\*["'])[^\s"'\\]{8,}"""
        ),
    ),
    (
        "assignment",
        re.compile(
            # at the start of a line, also behind a line number or diff mark, as file reads show it
            r"(?im)^([ \t]*(?:\d+[ \t]*[→\t:|\-][ \t]*|[+\-][ \t]*)?(?:export\s+)?[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|ACCESS_KEY)[A-Z0-9_]*\s*[=:]\s*)(['\"]?)[^\s'\"]{8,}\2"
        ),
    ),
    (
        # and anywhere in a command, when the name looks like an environment variable
        "assignment",
        re.compile(r"((?<![A-Za-z0-9_])[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|ACCESS_KEY)[A-Z0-9_]*=)(['\"]?)(?!\[REDACTED|\$)[^\s'\"\\]{8,}\2"),
    ),
]


def scrub(text: str) -> str:
    if not text:
        return text
    text = text.encode("utf-8", "replace").decode("utf-8")  # half an emoji cannot be written to a file
    for name, pat in _PATTERNS:
        if name in ("bearer", "url-credentials", "assignment", "quoted"):
            text = pat.sub(lambda m, n=name: f"{m.group(1)}{' ' if n == 'bearer' else ':' if n == 'url-credentials' else ''}[REDACTED:{n}]{'@' if n == 'url-credentials' else ''}", text)
        else:
            text = pat.sub(f"[REDACTED:{name}]", text)
    return text
