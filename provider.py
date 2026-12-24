"""Read-only memory provider: tells the model about the wiki and logs how it is used."""

from __future__ import annotations

from typing import Any

from . import config as settings
from . import prompt
from .usage import UsageLog

try:
    from agent.memory_provider import MemoryProvider
except ImportError:  # outside Hermes (unit tests): the same surface without the base class
    class MemoryProvider:  # type: ignore[no-redef]
        pass

NAME = "mesilov-llm-wiki"
_SETTINGS_CACHE: dict[str, tuple[float, dict]] = {}


def _cached_settings(home: str) -> dict:
    """Settings re-read only when the file changes: the hooks run on every turn and tool call."""
    try:
        stamp = (settings.hermes_home(home) / settings.FILE).stat().st_mtime
    except OSError:
        stamp = -1.0
    cached = _SETTINGS_CACHE.get(home)
    if cached is None or cached[0] != stamp:
        cached = _SETTINGS_CACHE[home] = (stamp, settings.load(home))
    return cached[1]


class WikiProvider(MemoryProvider):
    """Never writes to the wiki, runs git or uses the network. Search and reading are the model's."""

    def __init__(self) -> None:
        self._home: str | None = None
        self._config: dict | None = None
        self._session = ""

    @property
    def name(self) -> str:
        return NAME

    def _settings(self) -> dict:
        return self._config if self._config is not None else settings.load(self._home)

    def is_available(self) -> bool:
        return not settings.problem(self._settings())

    def unavailable_reason(self) -> str:
        return settings.problem(self._settings())

    def initialize(self, session_id: str, **kwargs) -> None:
        self._home = str(kwargs.get("hermes_home") or settings.hermes_home())
        self._config = settings.load(self._home)
        self._session = session_id or ""

    def system_prompt_block(self) -> str:
        config = self._settings()
        if settings.problem(config):
            return ""
        return prompt.build(settings.wiki_root(config), config["index_max_chars"])

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        return ""

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return []

    def on_session_switch(self, new_session_id: str, *, parent_session_id: str = "", reset: bool = False,
                          rewound: bool = False, **kwargs) -> None:
        old, self._session = self._session, new_session_id or ""
        try:
            found = self._log()
            if found and not reset:
                found[0].switch(parent_session_id or old, self._session)
        except Exception:
            pass

    def get_config_schema(self) -> list[dict[str, Any]]:
        return [
            {"key": "wiki_root", "description": "Путь к git-чекауту вики на этой машине", "required": True},
            {"key": "index_max_chars", "description": "Предел оглавления в системном промпте, символов",
             "type": "integer", "default": settings.DEFAULTS["index_max_chars"], "minimum": 0},
            {"key": "usage_log", "description": "Вести журнал обращений к вики",
             "type": "boolean", "default": settings.DEFAULTS["usage_log"]},
        ]

    def save_config(self, values: dict[str, Any], hermes_home: str) -> None:
        settings.save(values, hermes_home)

    def backup_paths(self) -> list[str]:
        root = settings.wiki_root(self._settings())
        return [str(root)] if root else []

    # -- usage log (hooks are registered in register()) --

    def _log(self) -> tuple[UsageLog, Any] | None:
        """(log, wiki root), or None when the log is off or the wiki is not usable.

        Does not rely on initialize(): Hermes keeps the hooks of the most recently loaded
        instance only, and that instance may be one it never initialized.
        """
        home = self._home or str(settings.hermes_home())
        config = _cached_settings(home)
        if not config.get("usage_log") or settings.problem(config):
            return None
        return UsageLog(home), settings.wiki_root(config)

    def on_pre_llm_call(self, **kwargs) -> None:
        try:
            found = self._log()
            if found:
                found[0].turn(**kwargs)
        except Exception:
            pass

    def on_post_tool_call(self, **kwargs) -> None:
        try:
            found = self._log()
            if found:
                found[0].access(found[1], **kwargs)
        except Exception:
            pass
