"""The system prompt block: where the wiki is, how to read it, what is in it."""

from __future__ import annotations

import re
from pathlib import Path

POLICY = ".agents/skills/wiki-query/references/reading-policy.md"
SKILL = ".agents/skills/wiki-query/SKILL.md"
INDEX = "knowledge/index.md"
HEADING = re.compile(r"^#{1,6}\s")


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _index(root: Path, limit: int) -> str:
    text = _read(root / INDEX)
    if text is None:
        return f"Индекса `{INDEX}` в вики нет. Ищи страницы поиском по `knowledge/`."
    text = text.strip()
    if len(text) <= limit:
        return text
    headings = [line.rstrip() for line in text.splitlines() if HEADING.match(line)]
    kept, size = [], 0
    for line in headings:
        if size + len(line) + 1 > limit:
            break
        kept.append(line)
        size += len(line) + 1
    note = (f"Индекс большой, здесь только его заголовки. Полный индекс: `{root / INDEX}`. "
            "Ссылки в заголовках даны относительно каталога `knowledge/`.")
    if len(kept) < len(headings):
        note += f" Оглавление неполное: показано {len(kept)} заголовков из {len(headings)}."
    return "\n".join([note, "", *kept])


def _rules(root: Path) -> tuple[str, str]:
    """(introduction, policy text or "")."""
    policy = _read(root / POLICY)
    if policy is None:
        return (f"Файла `{POLICY}` в вики нет: набор llm-wiki-skill не установлен или устарел. "
                "Правила чтения недоступны; скажи об этом пользователю, когда отвечаешь по вики."), ""
    return (f"Перед ответом по вики выполни её навык `wiki-query`: `{root / SKILL}`. "
            "Ниже — политика чтения вики, дословно."), policy.strip()


def _writing(wikis, writable: bool) -> str:
    where = ", ".join(f"`{w.root}`" for w in wikis)
    fixed = f"Файлы внутри {where} изменять нельзя: не создавай, не правь и не удаляй их. "
    targets = [w for w in wikis if w.write] if writable else []
    if not targets:
        return fixed + ("Сохранение нового знания в вики здесь недоступно: "
                        "если пользователь просит записать что-то в вики, скажи ему об этом.")
    lines = "\n".join(f"- `{w.name}` — {w.about or 'без описания'}" for w in targets)
    return (fixed + "Правки идут только через инструменты плагина, в отдельной папке.\n\n"
            f"Куда записывать:\n\n{lines}\n\n"
            "Когда сотрудник просит записать факт, выбери одну вики по описанию и вызови `wiki_begin_change`: "
            "он вернёт папку и порядок действий. Если неясно, к какой вики относится факт, спроси. "
            "Один факт записывай в одну вики. Без просьбы ничего не записывай: можно предложить. "
            "Имя автора и email не спрашивай, их знает плагин. "
            "Не говори, что факт записан, пока `wiki_commit_change` не подтвердил это. "
            "После записи спроси: «Это всё или будут ещё правки?», после ответа «всё» вызови `wiki_finish_change`.")


def build(wikis, index_max_chars: int = 8000, writable: bool = False) -> str:
    """Depends on the wiki files and settings only, so it is identical from session to session."""
    if not wikis:
        return ""
    several = len(wikis) > 1
    parts = ["# Вики знаний (mesilov-llm-wiki)"]
    where = []
    for wiki in wikis:
        about = f"`{wiki.name}`{' — ' + wiki.about if wiki.about else ''}. " if several else ""
        where.append(f"{about}Локальный чекаут: `{wiki.root}`. Страницы знаний: `{wiki.root / 'knowledge'}`. "
                     "Ищи и читай их своими файловыми инструментами по этим путям.")
    if several:
        where.append("Если вопрос может касаться нескольких вики, проверь их все и назови, из какой взят ответ.")
    parts.append("## Где вики\n\n" + "\n\n".join(where))
    parts.append("## Что где хранится\n\n"
                 "Вики — знания предметной области с источниками и статусом. Сведения о пользователе, "
                 "его привычках и твои заметки — во встроенной памяти Hermes, не в вики.")
    parts.append("## Запись в вики\n\n" + _writing(wikis, writable))
    seen: dict[str, str] = {}
    for wiki in wikis:
        suffix = f": {wiki.name}" if several else ""
        intro, policy = _rules(wiki.root)
        if policy and policy in seen:
            intro, policy = intro.replace("Ниже — политика чтения вики, дословно.",
                                          f"Политика чтения та же, что у `{seen[policy]}`."), ""
        elif policy:
            seen[policy] = wiki.name
        parts.append(f"## Правила чтения{suffix}\n\n" + "\n\n".join(filter(None, [intro, policy])))
        parts.append(f"## Оглавление{suffix}\n\n" + _index(wiki.root, int(index_max_chars)))
    return "\n\n".join(parts) + "\n"
