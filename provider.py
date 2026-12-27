"""Memory provider: tells the model about the wikis, writes facts for known employees, logs the use."""

from __future__ import annotations

from typing import Any

from . import config as settings
from . import changes, prompt, sender, tools, trace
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
    """Search and reading are the model's. Writing goes through three tools and only with `senders` set."""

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
        self.start_background()

    def start_background(self) -> None:
        """Also called at load: requests left by an earlier process must not wait for a new session."""
        try:
            home = str(self._home or settings.hermes_home())
            if self._writable():
                tools.start_background(home, lambda: settings.load(home))
        except Exception:
            pass

    def _writable(self) -> bool:
        config = self._settings()
        return bool(config.get("senders")) and any(w.write for w in settings.usable(config))

    def system_prompt_block(self) -> str:
        config = self._settings()
        if settings.problem(config):
            return ""
        shown = settings.visible(settings.usable(config), sender.current().chat)
        return prompt.build(shown, config["index_max_chars"], self._writable())

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        return ""

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return tools.SCHEMAS if self._writable() else []

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs) -> str:
        home = str(self._home or kwargs.get("hermes_home") or settings.hermes_home())
        return tools.call(tool_name, args, home, settings.load(home), self._session)

    def on_session_switch(self, new_session_id: str, *, parent_session_id: str = "", reset: bool = False,
                          rewound: bool = False, **kwargs) -> None:
        old, self._session = self._session, new_session_id or ""
        try:
            found = self._log()
            if found and not reset:
                found[0].switch(parent_session_id or old, self._session)
        except Exception:
            pass
        if not reset:
            self._trace(lambda home, config: trace.switch(home, parent_session_id or old, self._session))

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
        return [str(w.root) for w in settings.wikis(self._settings())]

    # -- usage log (hooks are registered in register()) --

    def _log(self) -> tuple[UsageLog, list[tuple[str, Any]]] | None:
        """(log, [(wiki name, root)]), or None when the log is off or no wiki is usable.

        Does not rely on initialize(): Hermes keeps the hooks of the most recently loaded
        instance only, and that instance may be one it never initialized.
        """
        home = self._home or str(settings.hermes_home())
        config = _cached_settings(home)
        if not config.get("usage_log") or settings.problem(config):
            return None
        named = bool(config.get("wikis"))
        return UsageLog(home), [(w.name if named else "", w.root) for w in settings.usable(config)]

    def on_pre_llm_call(self, **kwargs) -> None:
        try:
            found = self._log()
            if found:
                found[0].turn(**kwargs)
        except Exception:
            pass
        self._trace(lambda home, config: trace.begin_turn(home, kwargs.get("session_id") or "",
                                                          kwargs.get("turn_id") or ""))

    def on_post_tool_call(self, **kwargs) -> None:
        try:
            found = self._log()
            if found:
                for name, root in found[1]:
                    if found[0].access(root, wiki=name, **kwargs):
                        break
        except Exception:
            pass
        self._trace(lambda home, config: trace.tool_call(
            home, [w.root for w in settings.usable(config)] + [settings.hermes_home(home) / changes.DIR / "worktrees"],
            **kwargs))

    # -- profiling, off unless `trace_log` is set --

    def _trace(self, write) -> None:
        try:
            home = self._home or str(settings.hermes_home())
            config = _cached_settings(home)
            if config.get("trace_log"):
                write(home, config)
        except Exception:
            pass

    def on_post_api_request(self, **kwargs) -> None:
        self._trace(lambda home, config: trace.model_call(home, **kwargs))

    def on_turn_end(self, **kwargs) -> None:
        self._trace(lambda home, config: trace.end_turn(home, kwargs.get("session_id") or "",
                                                        kwargs.get("turn_id") or ""))
