"""Who is talking: read from the Hermes session of the current turn, never from the model."""

from __future__ import annotations

import os
from dataclasses import dataclass

from . import config as settings


@dataclass(frozen=True)
class Speaker:
    key: str  # "telegram:<user id>", empty when unknown
    chat: str  # "telegram:<chat id>", empty when unknown
    thread: str
    source: str  # for the commit message: platform and kind of chat, no ids


def _env(name: str) -> str:
    try:
        from gateway.session_context import get_session_env

        return str(get_session_env("HERMES_SESSION_" + name) or "")
    except ImportError:
        return os.environ.get("HERMES_SESSION_" + name, "")


def current() -> Speaker:
    platform, actor, chat = _env("PLATFORM").strip().lower(), _env("ACTOR_ID").strip(), _env("CHAT_ID").strip()
    kind = {"dm": "личный чат", "group": "группа", "forum": "группа", "channel": "канал"}.get(_env("CHAT_TYPE"), "")
    return Speaker(f"{platform}:{actor}" if platform and actor else "",
                   f"{platform}:{chat}" if platform and chat else "", _env("THREAD_ID").strip(),
                   ", ".join(filter(None, [platform or "локально", kind])))


def refusal() -> str:
    """Why this turn may not write whoever is speaking, or ""."""
    if _env_flag("HERMES_CRON_SESSION"):
        return "задание по расписанию не может писать в вики: у факта нет автора"
    try:
        from agent.delegation_context import is_delegated_child_context

        if is_delegated_child_context():
            return "субагент не может писать в вики: это делает основной агент беседы"
    except ImportError:
        pass
    return ""


def _env_flag(name: str) -> bool:
    try:
        from gateway.session_context import get_session_env

        return str(get_session_env(name) or "") == "1"
    except ImportError:
        return os.environ.get(name) == "1"


def author(config: dict, speaker: Speaker) -> tuple[tuple[str, str] | None, str]:
    """((name, email), "") or (None, reason)."""
    if not speaker.key:
        return None, ("отправитель не определён: в одном ходе сообщения разных людей или платформа "
                      "не назвала автора. Попросите сотрудника повторить факт отдельным сообщением")
    found = settings.sender(config, speaker.key)
    if not found:
        return None, (f"отправитель {speaker.key} не внесён в таблицу сотрудников плагина. "
                      "Факт не записан, добавить его может администратор")
    return found, ""
