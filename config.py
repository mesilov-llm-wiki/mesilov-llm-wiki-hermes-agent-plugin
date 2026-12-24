"""Settings of the provider: one JSON file in the Hermes profile."""

from __future__ import annotations

import json
import os
from pathlib import Path

FILE = "mesilov-llm-wiki.json"
DEFAULTS = {"wiki_root": "", "index_max_chars": 8000, "usage_log": True}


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
    path = hermes_home(home) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def wiki_root(config: dict) -> Path | None:
    value = str(config.get("wiki_root") or "").strip()
    return Path(value).expanduser() if value else None


def problem(config: dict) -> str:
    """Why the wiki cannot be used, or "". Looks at local files only: no git, no network."""
    root = wiki_root(config)
    if root is None:
        return "wiki_root не задан: запустите `hermes memory setup mesilov-llm-wiki`"
    if not root.is_dir():
        return f"wiki_root не найден: {root}"
    if not (root / ".git").exists():
        return f"вики должна быть git-репозиторием: в {root} нет .git"
    if not (root / "knowledge").is_dir():
        return f"в {root} нет каталога knowledge/"
    return ""
