"""Spec wiki-orientation."""
import re
from pathlib import Path

import pytest
from mesilov_llm_wiki import WikiProvider, prompt
from mesilov_llm_wiki import config as settings
from support import POLICY, make_wiki

HEXLET = Path(__file__).resolve().parents[2] / "hexlet-smm-bible-llm-wiki-example"


def block(home, session="s1"):
    provider = WikiProvider()
    provider.initialize(session, hermes_home=str(home), platform="cli")
    return provider.system_prompt_block()


def big_index(sections=8, pages=400):
    parts = ["# Знания", ""]
    for n in range(sections):
        parts += [f"## [Раздел {n}](section-{n}/index.md)", ""]
        parts += [f"- [Страница {n}-{m}](section-{n}/page-{m}.md) — описание страницы {m}" for m in range(pages // sections)]
        parts.append("")
    return "\n".join(parts)


def test_block_names_paths_and_roles(configured, wiki):
    # Scenario: Старт сессии
    text = block(configured)
    assert str(wiki) in text and str(wiki / "knowledge") in text
    assert Path(str(wiki)).is_absolute()
    assert "встроенной памяти Hermes" in text and "знания предметной области" in text


def test_block_forbids_edits_and_says_saving_is_unavailable(configured, wiki):
    # Scenario: Модель хочет записать знание
    text = block(configured)
    assert f"Файлы внутри `{wiki}` изменять нельзя" in text
    assert "в этой версии недоступно" in text and "скажи ему об этом" in text


def test_policy_is_quoted_verbatim(configured, wiki):
    # Scenario: Набор установлен
    text = block(configured)
    assert POLICY.strip() in text
    assert "навык `wiki-query`" in text and str(wiki / prompt.SKILL) in text


def test_missing_policy_is_reported(home, tmp_path):
    # Scenario: Политики нет
    wiki = make_wiki(tmp_path / "bare", policy=None)
    settings.save({"wiki_root": str(wiki)}, home)
    text = block(home)
    assert "не установлен или устарел" in text
    assert "Политика чтения" not in text and "Оглавление" in text and str(wiki / "knowledge") in text


def test_changed_policy_reaches_the_next_session(configured, wiki):
    # Scenario: Политика изменилась в вики
    assert "Новое правило" not in block(configured)
    (wiki / prompt.POLICY).write_text("# Политика\n\nНовое правило.\n", encoding="utf-8")
    assert "Новое правило." in block(configured, "s2")


def test_small_index_is_included_whole(home, tmp_path):
    # Scenario: Небольшой индекс
    index = big_index(pages=40)
    assert len(index) <= 3000
    settings.save({"wiki_root": str(make_wiki(tmp_path / "small", index=index))}, home)
    assert index.strip() in block(home)


def test_big_index_is_cut_to_headings(home, tmp_path):
    # Scenario: Большой индекс
    index = big_index(pages=800)
    assert len(index) > 41000
    wiki = make_wiki(tmp_path / "big", index=index)
    settings.save({"wiki_root": str(wiki)}, home)
    text = block(home)
    for n in range(8):
        assert f"## [Раздел {n}](section-{n}/index.md)" in text
    assert "Страница 0-0" not in text
    assert str(wiki / "knowledge/index.md") in text and "неполное" not in text


def test_headings_over_the_limit_are_kept_whole(home, tmp_path):
    # Scenario: Заголовки не помещаются
    wiki = make_wiki(tmp_path / "wide", index=big_index(pages=800))
    settings.save({"wiki_root": str(wiki), "index_max_chars": 150}, home)
    text = block(home)
    shown = re.findall(r"^## \[Раздел \d\]\(section-\d/index\.md\)$", text, re.M)
    assert 0 < len(shown) < 8 and sum(len(s) + 1 for s in shown) <= 150 - len("# Знания\n")
    assert f"показано {len(shown) + 1} заголовков из 9" in text


def test_missing_index_is_reported(home, tmp_path):
    # Scenario: Индекса нет
    settings.save({"wiki_root": str(make_wiki(tmp_path / "noindex", index=None))}, home)
    text = block(home)
    assert "Индекса `knowledge/index.md` в вики нет" in text
    assert POLICY.strip() in text and "изменять нельзя" in text


def test_block_is_identical_between_sessions(configured):
    # Scenario: Две сессии подряд
    first, second = block(configured, "session-one"), block(configured, "session-two")
    assert first.encode() == second.encode()
    assert "session-" not in first and not re.search(r"20\d\d-\d\d-\d\d", first)


@pytest.mark.skipif(not (HEXLET / "knowledge/index.md").exists(), reason="вики-примера Hexlet рядом нет")
def test_hexlet_index_is_cut_to_headings():
    text = prompt.build(HEXLET, 8000)
    index = (HEXLET / "knowledge/index.md").read_text(encoding="utf-8")
    headings = [line for line in index.splitlines() if line.startswith("#")]
    assert len(index) > 8000 and headings
    assert all(line in text for line in headings)
    assert len(text) < 16000
