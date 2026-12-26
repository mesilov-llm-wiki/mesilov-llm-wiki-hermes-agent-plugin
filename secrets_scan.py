"""Finds secrets of well-known formats in added lines. Reports where, never what."""

from __future__ import annotations

import re

PATTERNS = {
    "закрытый ключ": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "токен GitHub": r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})",
    "токен GitLab": r"\bgl(?:pat|dt|rt|cbt|ptt|ft|soat)-[A-Za-z0-9_-]{16,}",
    "токен бота Telegram": r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b",
    "ключ API": r"\bsk-(?:[a-z]+-)*[A-Za-z0-9_-]{20,}",
    "ключ AWS": r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "ключ Google": r"\bAIza[A-Za-z0-9_-]{35}",
    "токен Slack": r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}",
    "JWT": r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    "пароль в адресе": r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]{3,}@",
    "пароль": r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|пароль)\b[\"'`]*\s*[:=]\s*[\"'`]*(?=\S*\d)(?=\S*[A-Za-z])[^\s\"'`<>{}$]{8,}",
}
_COMPILED = {kind: re.compile(pattern) for kind, pattern in PATTERNS.items()}


def kinds(text: str) -> list[str]:
    return [kind for kind, pattern in _COMPILED.items() if pattern.search(text)]


def scan(diff: str) -> list[str]:
    """Findings "path:line: kind" in a `git diff --unified=0` text."""
    found, path, line, header = [], "", 0, False
    for text in diff.splitlines():
        if text.startswith("diff --git "):
            header = True
        elif header and text.startswith("+++ "):
            path = text[6:] if text.startswith("+++ b/") else text[4:]
        elif text.startswith("@@"):
            header = False
            line = int(re.search(r"\+(\d+)", text).group(1))
        elif not header and text.startswith("+"):
            found += [f"{path}:{line}: {kind}" for kind in kinds(text[1:])]
            line += 1
    return found
