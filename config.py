"""Settings of the provider: one JSON file in the Hermes profile."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

FILE = "mesilov-llm-wiki.json"
DEFAULTS = {"wiki_root": "", "index_max_chars": 8000, "usage_log": True, "trace_log": False,
            "wikis": {}, "senders": {}, "finish_after_minutes": 30, "checks_python": "", "git_home": ""}
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
EMAIL = re.compile(r"[^\s@<>\"]+@[^\s@<>\"]+")


def hermes_home(explicit: str | os.PathLike | None = None) -> Path:
    if explicit:
        return Path(explicit)
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def load(home: str | os.PathLike | None = None) -> dict:
    config = dict(DEFAULTS)
    try:
        stored = json.loads((hermes_home(home) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return config
    if isinstance(stored, dict):
        config.update({key: stored[key] for key in DEFAULTS if key in stored})
    return config


def save(values: dict, home: str | os.PathLike | None = None) -> None:
    config = load(home)
    config.update({key: values[key] for key in DEFAULTS if key in values})
    config["index_max_chars"] = int(config["index_max_chars"])
    if isinstance(config["usage_log"], str):
        config["usage_log"] = config["usage_log"].strip().lower() in {"1", "true", "yes", "y", "да"}
    basic = ("wiki_root", "index_max_chars", "usage_log")
    config = {key: value for key, value in config.items() if key in basic or value != DEFAULTS[key]}
    path = hermes_home(home) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Wiki:
    """One wiki checkout. Empty `chats` means every chat; `write` needs `senders` as well."""

    name: str
    root: Path
    about: str = ""
    chats: tuple[str, ...] = ()
    write: bool = True


def wiki_root(config: dict) -> Path | None:
    """The first wiki: what single-wiki callers need."""
    found = wikis(config)
    return found[0].root if found else None


def wikis(config: dict) -> list[Wiki]:
    """Configured wikis in order. Without `wikis`, the single `wiki_root` is the wiki named "wiki"."""
    found = []
    stored = config.get("wikis")
    if isinstance(stored, dict) and stored:
        for name, item in stored.items():
            root = str(item.get("root") or "").strip() if isinstance(item, dict) else ""
            if not SLUG.fullmatch(str(name)) or not root:
                continue
            chats = item.get("chats") or []
            found.append(Wiki(str(name), Path(root).expanduser(), str(item.get("about") or "").strip(),
                              tuple(str(c) for c in ([chats] if isinstance(chats, str) else chats)),
                              item.get("write", True) is True))
        return found
    value = str(config.get("wiki_root") or "").strip()
    return [Wiki("wiki", Path(value).expanduser())] if value else []


def visible(found: list[Wiki], chat: str) -> list[Wiki]:
    """Wikis of one chat, "platform:chat id". A restricted wiki stays hidden when the chat is unknown."""
    return [w for w in found if not w.chats or chat in w.chats]


def sender(config: dict, key: str) -> tuple[str, str] | None:
    """(name, email) of a known sender, None when unknown or misconfigured."""
    senders = config.get("senders")
    item = senders.get(key) if isinstance(senders, dict) else None
    if not isinstance(item, dict):
        return None
    email = str(item.get("email") or "").strip().lower()
    name = " ".join(re.sub(r"[<>\x00-\x1f]", " ", str(item.get("name") or "")).split())
    return (name or email, email) if EMAIL.fullmatch(email) else None


def root_problem(root: Path) -> str:
    """Why a checkout cannot be used, or "". Looks at local files only: no git, no network."""
    if not root.is_dir():
        return f"wiki_root не найден: {root}"
    if not (root / ".git").exists():
        return f"вики должна быть git-репозиторием: в {root} нет .git"
    if not (root / "knowledge").is_dir():
        return f"в {root} нет каталога knowledge/"
    return ""


def usable(config: dict) -> list[Wiki]:
    return [w for w in wikis(config) if not root_problem(w.root)]


def problem(config: dict) -> str:
    """Why no wiki can be used, or ""."""
    found = wikis(config)
    if not found:
        return "wiki_root не задан: запустите `hermes memory setup mesilov-llm-wiki`"
    return "" if usable(config) else root_problem(found[0].root)
