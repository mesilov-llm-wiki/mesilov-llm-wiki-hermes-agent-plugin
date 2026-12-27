"""The tools the model sees. Everything they may refuse comes back as text, never as an exception."""

from __future__ import annotations

import json
import threading
import time

from . import changes, sender, trace

SCHEMAS = [
    {"name": "wiki_begin_change",
     "description": "Начать или продолжить запись в вики от имени сотрудника, который сейчас пишет в чат. "
                    "Возвращает отдельную рабочую папку и порядок действий. Вызывай перед любой правкой вики.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["wiki"], "properties": {
         "wiki": {"type": "string", "description": "Имя вики из раздела «Запись в вики» системного промпта"}}}},
    {"name": "wiki_commit_change",
     "description": "Проверить и сохранить один факт отдельным коммитом. Автора коммита определяет плагин.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["message"], "properties": {
         "message": {"type": "string", "description": "Что стало известно, одной строкой, без секретов"},
         "wiki": {"type": "string", "description": "Имя вики, если открыты правки в нескольких"}}}},
    {"name": "wiki_finish_change",
     "description": "Сотрудник сказал, что правок больше не будет: открыть запрос на слияние. "
                    "Без wiki завершает его правки во всех вики.",
     "parameters": {"type": "object", "additionalProperties": False, "properties": {
         "wiki": {"type": "string", "description": "Имя вики, если завершить нужно только её"}}}},
]
NAMES = {schema["name"] for schema in SCHEMAS}
TICK_SECONDS = 60


def steps(path: str) -> str:
    return (f"1. Работай только в папке {path}. Основной чекаут не меняй.\n"
            f"2. Прочитай {path}/.agents/skills/wiki-ingest/SKILL.md и оформи факт по нему: источник в raw/, "
            "знание в knowledge/. Источник — сообщение сотрудника из чата: приведи его слова, дату и имя. "
            "Правила этой вики о ветках, issue, MR и публикации здесь не применяй: это делает плагин.\n"
            "3. Не записывай токены, пароли, ключи и содержимое .env.\n"
            "4. Не вызывай git add, commit, push и merge, не меняй ничего вне raw/ и knowledge/.\n"
            "5. Проверки из навыка (raw-lint, okf-lint, lint, meta-lint) сам не запускай: "
            "их выполнит wiki_commit_change и вернёт текст ошибок.\n"
            "6. Вызови wiki_commit_change с одной строкой о факте. Один факт — один вызов. "
            "Если проверка не прошла, исправь причину и вызови снова. "
            "Ответ committed: true окончательный, коммит и ветку не перепроверяй.\n"
            "7. Скажи, что и куда записано, и спроси: «Это всё или будут ещё правки?» "
            "Если правок больше нет, вызови wiki_finish_change и дай ссылку на запрос.")


def call(name: str, args: dict, home: str, config: dict, session: str) -> str:
    with trace.collect() as steps:
        result = _answer(name, args, home, config, session)
    if config.get("trace_log"):
        trace.plugin_steps(home, session, steps)
    return result


def _answer(name: str, args: dict, home: str, config: dict, session: str) -> str:
    try:
        return json.dumps(_call(name, args if isinstance(args, dict) else {}, home, config, session),
                          ensure_ascii=False)
    except changes.Refused as reason:
        return json.dumps({"error": str(reason)}, ensure_ascii=False)
    except Exception as error:  # the model must not read a traceback as a saved fact
        return json.dumps({"error": f"внутренняя ошибка плагина, факт мог не сохраниться: {type(error).__name__}"},
                          ensure_ascii=False)


def _call(name: str, args: dict, home: str, config: dict, session: str) -> dict:
    reason = sender.refusal()
    if reason:
        raise changes.Refused(reason)
    speaker = sender.current()
    author, reason = sender.author(config, speaker)
    if author is None:
        raise changes.Refused(reason)
    # A chat outlives sessions: compression starts a new one in the middle of an edit.
    holder = f"{speaker.chat}:{speaker.thread}" if speaker.chat else session
    work = changes.Changes(home, config)
    wiki = str(args.get("wiki") or "").strip()
    if name == "wiki_begin_change":
        result = work.begin(wiki=wiki, author=author, session=holder, chat=speaker.chat)
        return {**result, "steps": steps(result["path"])}
    if name == "wiki_commit_change":
        return work.commit(wiki=wiki, message=args.get("message"), author=author, session=holder,
                           chat=speaker.chat, source=speaker.source)
    if name == "wiki_finish_change":
        return {"results": work.finish(wiki=wiki, author=author, session=holder)}
    raise changes.Refused(f"неизвестный инструмент {name}")


_threads: dict[str, threading.Thread] = {}


def start_background(home: str, load) -> None:
    """One background thread per profile and process. A newer copy of the plugin replaces an older one."""
    if home in _threads:
        return  # also when a newer copy has stopped it: that copy does the work now
    name = f"mesilov-llm-wiki:{home}"
    for other in threading.enumerate():
        if other.name == name and hasattr(other, "stop"):
            other.stop.set()
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(TICK_SECONDS):
            try:
                config, start = load(), time.time_ns()
                with trace.collect() as steps:
                    tried = changes.Changes(home, config).tick()
                if tried and config.get("trace_log"):
                    trace.background(home, start, steps)
            except Exception:
                pass

    thread = threading.Thread(target=loop, name=name, daemon=True)
    thread.stop = stop
    _threads[home] = thread
    thread.start()
