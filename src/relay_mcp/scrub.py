"""Best-effort secret redaction before anything is written to the shared log.

This is a safety net, not a guarantee: the log branch is pushed to the same
remote as the code, so treat it with the same care as the repository itself.
"""

from __future__ import annotations

import re

_PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?!-----BEGIN).)*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?:\\r|\\n|\s)+(?:\d+[ \t]*[→\t:|\-][ \t]*)?(?:[A-Z][A-Za-z\-]{3,20}: [^\\\n]{1,80}|[A-Za-z0-9+/=]{16,}))+")),  # cut off before its end
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("api-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("stripe-key", re.compile(r"\b(?:[sr]k_(?:live|test)|whsec)_[A-Za-z0-9]{16,}")),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{30,}")),
    ("pypi-token", re.compile(r"\bpypi-[A-Za-z0-9_\-]{40,}")),
    ("gitlab-token", re.compile(r"\bgl[a-z]{2,5}-[A-Za-z0-9_\-]{20,}")),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("sendgrid-key", re.compile(r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}")),
    ("webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}|https://discord(?:app)?\.com/api/webhooks/[0-9]+/[A-Za-z0-9_\-]{20,}")),
    ("oauth", re.compile(r"\b(?:GOCSPX-|ya29\.|1//0)[A-Za-z0-9_\-]{20,}")),
    ("digitalocean-token", re.compile(r"\bdo[opr]_v1_[a-f0-9]{40,}")),
    ("slack-token", re.compile(r"\bxapp-[A-Za-z0-9\-]{16,}")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b")),
    ("google-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("vault-token", re.compile(r"\bhv[sbr]\.[A-Za-z0-9_\-]{20,}")),
    ("age-key", re.compile(r"\bAGE-SECRET-KEY-1[A-Z0-9]{20,}")),
    ("url-token", re.compile(r"(?i)([?&](?:access_token|token|sig|signature|api_?key|client_secret|x-amz-signature)=)(?!\[REDACTED|[${<%])[^\s&\"'\\<>]{12,}")),
    ("url-token", re.compile(r"(?i)(\bhttps?://)[^\s:/@]{8,}(?=:x-oauth-basic@)")),
    ("password", re.compile(r"(?i)(<(?:password|passwd|secret|api_?key|token)>)(?=[^<\s]{0,100}[0-9])[^<\s]{4,}")),
    ("password", re.compile(r"(?i)((?:^|\s)--password(?:=|\s+)\\*[\"']?)(?![$<\-\[{%])(?!(?-i:[A-Z_]+)(?:[\s\"']|$))[^\s\"'\\]{6,}")),
    ("password", re.compile(r"(?i)(\b(?:password|passwd|passphrase)\\*[\"']?\s*[:=]\s*\\*([\"']))(?!\[REDACTED)(?=[^\"'\\\n]{0,100}[0-9])[^\"'\\\n]{8,100}(?=\\*\2)")),
    ("password", re.compile(r"(?i)(\b(?:password|passwd|passphrase):[ \t]+)(?=[^\s\"']{0,60}[0-9])(?![A-Za-z_][A-Za-z_.]{0,80}[(\[])(?![\[\"'$<{])(?!(?:[a-z]+|[0-9]+)(?:-(?:[a-z]+|[0-9]+))+(?:[\s.,;)]|$))[^\s\"',;]{8,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("bearer", re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/\-]{20,}=*")),
    ("header", re.compile(r"(?i)(\bauthorization\\*[\"']?\s*[:=]\s*\\*[\"']?(?:token|apikey|api-key|key|digest)\s+)[A-Za-z0-9._~+/=\-]{12,}")),
    ("header", re.compile(r"(?i)(\bx-(?:[a-z]{1,20}-){0,4}(?:key|token|secret)\\*[\"']?\s*:\s*\\*[\"']?)(?!\$)[A-Za-z0-9._~+/=\-]{12,}")),
    ("cookie", re.compile(r"(?i)(\b(?:set-)?cookie:\s*[^\s=;\"']+=)[^\s;\"'\\]{12,}[^\n\"'\\]*")),
    ("password", re.compile(r"(?i)(\bmachine\s+\S+\s+(?:login\s+\S+\s+)?password\s+)\S+")),
    ("npm-token", re.compile(r"(\b_auth(?:Token)?\s*=\s*)(?!\$)[A-Za-z0-9+/=_\-]{8,}")),
    ("password", re.compile(r"(?i)(\s--?(?:[a-z0-9]{1,30}-){0,4}(?:password|passwd|token|secret|api-?key)(?:=|\s+)\\*[\"']?)(?=[^\s\"']*[0-9])(?![$<\-])[^\s\"'\\]{8,}")),
    ("basic-auth", re.compile(r"(?i)(authorization\\*[\"']?\s*[:=]\s*\\*[\"']?basic\s+)[A-Za-z0-9+/_\-]{6,}=*")),
    ("basic-auth", re.compile(r"(\bcurl\b[^\n|;]{0,300}?\s(?:-u|--user)[ =]?\\*[\"']?[^\s:\"'\\]+:)[^\s\"'\\$]+")),
    ("password", re.compile(r"(\b(?:mysql|mysqldump|mysqladmin|mariadb)\b[^\n|;]{0,300}?\s(?:-p|--password=))(?![\s\"'$])[^\s\"'\\]+")),
    ("account-key", re.compile(r"(?i)(\b(?:AccountKey|SharedAccessKey)=)[A-Za-z0-9+/]{20,}=*")),
    ("url-credentials", re.compile(r"(?i)\b([a-z][a-z0-9+.\-]{0,20}://[^\s:/@]*):[^\s@/]+@")),
    ("url-credentials", re.compile(r"(?i)\b((?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|rediss?|amqps?)(?:\+[a-z0-9]+)?://[^\s:/@]*):[^\s@\"']+@")),
    ("url-token", re.compile(r"(?i)(\bhttps?://)[A-Za-z0-9_\-]{20,}(?=@)")),
    (
        # "token": "…" and the like, when the value looks random rather than like a word
        "quoted",
        re.compile(
            r"""(?i)((?:\b|_)(?:[a-z0-9_\-]{0,60}(?:token|secret_?(?:access_?)?key))\\*["']?\s*(?::|=(?!=))\s*\\*["'])(?=[^\s"'\\]*[0-9])(?=[^\s"'\\]*[a-z])[A-Za-z0-9+/=_.\-]{20,}"""
        ),
    ),
    ("assignment", re.compile(r"(?i)((?<![a-z0-9_])(?:[a-z0-9]{1,30}_){0,6}(?:password|passwd|api_?key|secret)=)(?=[^\s\"']*[0-9])(?!\[REDACTED|\$)[^\s'\"\\(),;&]{12,}")),
    (
        # {"password": "…"}, apiKey = '…', client_secret: "…", also inside JSON that was itself escaped
        "quoted",
        re.compile(
            r"""(?i)((?:\b|_)(?:[a-z0-9_\-]{0,60}(?:secret|passwd|password|api_?key|private_?key|access_?key|auth_?token|access_?token|refresh_?token))\\*["']?\s*(?::|=(?!=))\s*\\*["'])[^\s"'\\]{8,}"""
        ),
    ),
    (
        "assignment",
        re.compile(
            # at the start of a line, also behind a line number or diff mark, as file reads show it
            r"(?im)^([ \t]*(?:\d+[ \t]*[→\t:|\-][ \t]*|[+\-][ \t]*)?(?:export\s+)?[A-Z0-9_]{0,60}(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|ACCESS_KEY)[A-Z0-9_]{0,60}\s*[=:]\s*)(?![A-Za-z_][A-Za-z_.]{0,80}[(\[])(['\"]?)[^\s'\"]{8,}\2"
        ),
    ),
    (
        # and anywhere in a command, when the name looks like an environment variable
        "assignment",
        re.compile(r"((?<![A-Za-z0-9_])[A-Z0-9_]{0,60}(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|ACCESS_KEY)[A-Z0-9_]{0,60}=)(['\"]?)(?!\[REDACTED|\$)[^\s'\"\\]{8,}\2"),
    ),
    (
        # lower-case names too, where a command sets them: docker run -e db_password=…, env api_key=…
        "assignment",
        re.compile(r"((?:\s-e|\s--env|\s--build-arg|\benv)[ =]\\*[\"']?[A-Za-z0-9_]{0,60}(?i:secret|token|password|passwd|api_?key|private_key|access_key)[A-Za-z0-9_]{0,60}=)(['\"]?)(?!\[REDACTED|\$)[^\s'\"\\]{6,}\2"),
    ),
]


def scrub(text: str) -> str:
    if not text:
        return text
    text = text.encode("utf-8", "replace").decode("utf-8")  # half an emoji cannot be written to a file
    for name, pat in _PATTERNS:
        if pat.groups:
            text = pat.sub(lambda m, n=name: f"{m.group(1)}{' ' if n == 'bearer' else ':' if n == 'url-credentials' else ''}[REDACTED:{n}]{'@' if n == 'url-credentials' else ''}", text)
        else:
            text = pat.sub(f"[REDACTED:{name}]", text)
    return text
