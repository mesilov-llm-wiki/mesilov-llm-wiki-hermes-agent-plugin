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


def build(root: Path, index_max_chars: int = 8000) -> str:
    """Depends on the wiki files and settings only, so it is identical from session to session."""
    policy = _read(root / POLICY)
    if policy is None:
        rules = (f"Файла `{POLICY}` в вики нет: набор llm-wiki-skill не установлен или устарел. "
                 "Правила чтения недоступны; скажи об этом пользователю, когда отвечаешь по вики.")
    else:
        rules = (f"Перед ответом по вики выполни её навык `wiki-query`: `{root / SKILL}`. "
                 "Ниже — политика чтения вики, дословно.\n\n" + policy.strip())
    return "\n\n".join([
        "# Вики знаний (mesilov-llm-wiki)",
        "## Где вики\n\n"
        f"Локальный чекаут: `{root}`. Страницы знаний: `{root / 'knowledge'}`. "
        "Ищи и читай их своими файловыми инструментами по этим путям.",
        "## Что где хранится\n\n"
        "Вики — знания предметной области с источниками и статусом. Сведения о пользователе, "
        "его привычках и твои заметки — во встроенной памяти Hermes, не в вики.\n\n"
        f"Файлы внутри `{root}` изменять нельзя: не создавай, не правь и не удаляй их. "
        "Сохранение нового знания в вики в этой версии недоступно: "
        "если пользователь просит записать что-то в вики, скажи ему об этом.",
        "## Правила чтения\n\n" + rules,
        "## Оглавление\n\n" + _index(root, int(index_max_chars)),
    ]) + "\n"
