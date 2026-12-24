"""Spec usage-log."""
import argparse
import io
import json
import os
import threading

from mesilov_llm_wiki import WikiProvider, cli, usage
from mesilov_llm_wiki import config as settings


def records(home):
    return usage.read(home) or []


def call(provider, tool, args, **ids):
    ids = {"session_id": "s1", "turn_id": "t1", "status": "ok", **ids}
    return provider.on_post_tool_call(tool_name=tool, args=args, result="secret result text", **ids)


def run_cli(home, *argv):
    parser = argparse.ArgumentParser()
    cli.register_cli(parser)
    out = io.StringIO()
    code = cli.command(parser.parse_args(argv), home=home, out=out)
    return code, out.getvalue()


# -- which calls count --

def test_reading_a_page_is_logged(provider, configured, wiki):
    # Scenarios: Чтение страницы, Запись о чтении
    call(provider, "read_file", {"path": str(wiki / "knowledge/api/limits.md")})
    (record,) = records(configured)
    assert (record["type"], record["kind"], record["result"]) == ("access", "read", "ok")
    assert record["path"] == "knowledge/api/limits.md" and record["turn"] == "t1"
    assert record["session"] == "s1" and record["tool"] == "read_file" and record["ts"]


def test_search_is_logged(provider, configured, wiki):
    # Scenario: Поиск по вики
    call(provider, "search_files", {"pattern": "тайное слово", "path": str(wiki / "knowledge")})
    (record,) = records(configured)
    assert (record["kind"], record["path"]) == ("search", "knowledge")
    assert "тайное" not in json.dumps(record, ensure_ascii=False)


def test_okf_scan_is_logged(provider, configured, wiki):
    # Scenario: Оценка доверия
    call(provider, "terminal", {"command": f"cd {wiki} && bin/wiki/okf-scan knowledge/api/limits.md"})
    call(provider, "terminal", {"command": "bin/wiki/okf-scan knowledge/api/limits.md", "workdir": str(wiki)})
    assert [r["kind"] for r in records(configured)] == ["okf-scan", "okf-scan"]


def test_file_outside_the_wiki_is_not_logged(provider, configured, wiki, tmp_path):
    # Scenario: Файл вне вики
    call(provider, "read_file", {"path": str(tmp_path / "notes.md")})
    call(provider, "read_file", {"path": str(wiki) + "-other/knowledge/a.md"})
    call(provider, "terminal", {"command": "ls /tmp"})
    call(provider, "web_search", {"query": str(wiki)})
    assert records(configured) == []


def test_patching_a_page_is_logged_as_write(provider, configured, wiki):
    # Scenario: Модель изменила страницу
    call(provider, "patch", {"path": str(wiki / "knowledge/api/limits.md"), "old_string": "a", "new_string": "b"},
         status="error")
    call(provider, "write_file", {"path": str(wiki / "knowledge/new.md"), "content": "текст"})
    first, second = records(configured)
    assert (first["kind"], first["path"], first["result"]) == ("write", "knowledge/api/limits.md", "error")
    assert (second["kind"], second["path"]) == ("write", "knowledge/new.md")


def test_relative_and_symlinked_paths_resolve(provider, configured, wiki, tmp_path, monkeypatch):
    link = tmp_path / "link"
    link.symlink_to(wiki)
    call(provider, "read_file", {"path": str(link / "knowledge/index.md")})
    monkeypatch.chdir(wiki)
    call(provider, "read_file", {"path": "knowledge/api/limits.md"})
    call(provider, "search_files", {"pattern": "x"})
    assert [r["path"] for r in records(configured)] == ["knowledge/index.md", "knowledge/api/limits.md", "."]


# -- turns --

def test_turn_without_wiki(provider, configured):
    # Scenario: Ход без вики
    provider.on_pre_llm_call(session_id="s1", turn_id="t1", platform="telegram", user_message="секретный вопрос")
    (record,) = records(configured)
    assert record == {"ts": record["ts"], "type": "turn", "session": "s1", "conversation": "",
                      "turn": "t1", "platform": "telegram"}


def test_access_without_turn_id_goes_to_the_last_turn(provider, configured, wiki):
    # Scenario: Ход не указан
    provider.on_pre_llm_call(session_id="s1", turn_id="t1")
    provider.on_pre_llm_call(session_id="s1", turn_id="t2")
    call(provider, "read_file", {"path": str(wiki / "knowledge/index.md")}, turn_id="")
    assert "turn" in records(configured)[-1] and records(configured)[-1]["turn"] == ""
    (talk,) = usage.summarize(records(configured))
    assert [t["wiki"] for t in talk["turn_list"]] == [False, True]


# -- file --

def test_parallel_writers_keep_whole_lines(configured, wiki):
    # Scenario: Параллельные сессии
    def work(n):
        log = usage.UsageLog(configured)
        for m in range(200):
            log.write({"type": "turn", "session": f"s{n}", "turn": f"t{m}", "pad": "я" * 300})

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    lines = usage.log_path(configured).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1600 and all(json.loads(line)["pad"] == "я" * 300 for line in lines)


def test_log_rotates_by_size(configured):
    # Scenario: Журнал вырос
    log = usage.UsageLog(configured, max_bytes=600)
    for n in range(4):
        log.write({"type": "turn", "session": "old", "turn": str(n), "pad": "x" * 100})
    path = usage.log_path(configured)
    assert path.stat().st_size > 600
    log.write({"type": "turn", "session": "new", "turn": "9"})
    assert [json.loads(line)["session"] for line in path.read_text().splitlines()] == ["new"]
    assert len(path.with_name("usage.jsonl.1").read_text().splitlines()) == 4
    assert len(usage.read(configured)) == 5
    assert usage.MAX_BYTES == 5 * 1024 * 1024


def test_log_lives_in_the_profile_not_in_the_wiki(provider, configured, wiki):
    call(provider, "read_file", {"path": str(wiki / "knowledge/index.md")})
    assert usage.log_path(configured) == configured / "mesilov-llm-wiki/usage.jsonl"
    assert not list(wiki.rglob("usage.jsonl*"))


# -- no text, failures, switch-off --

def test_command_text_is_not_stored(provider, configured, wiki):
    # Scenario: Команда с секретом
    call(provider, "terminal", {"command": f"TOKEN=sk-12345 grep -r лимит {wiki}/knowledge"})
    call(provider, "execute_code", {"code": f"open('{wiki}/knowledge/index.md').read()  # sk-12345"})
    text = usage.log_path(configured).read_text(encoding="utf-8")
    assert [r["kind"] for r in records(configured)] == ["command", "command"]
    assert "sk-12345" not in text and "grep" not in text and "secret result" not in text and "path" not in text


def test_write_failure_does_not_break_the_tool_call(provider, configured, wiki):
    # Scenario: Каталог журнала недоступен для записи
    (configured / "mesilov-llm-wiki").write_text("not a directory")
    assert call(provider, "read_file", {"path": str(wiki / "knowledge/index.md")}) is None
    assert provider.on_pre_llm_call(session_id="s1", turn_id="t1") is None
    assert provider.on_post_tool_call(tool_name="read_file", args=None) is None
    assert provider.on_post_tool_call() is None


def test_log_can_be_switched_off(home, wiki):
    # Scenario: Журнал выключен
    settings.save({"wiki_root": str(wiki), "usage_log": False}, home)
    provider = WikiProvider()
    provider.initialize("s1", hermes_home=str(home))
    provider.on_pre_llm_call(session_id="s1", turn_id="t1")
    call(provider, "read_file", {"path": str(wiki / "knowledge/index.md")})
    assert not (home / "mesilov-llm-wiki").exists()
    code, text = run_cli(home, "usage")
    assert code == 0 and "Журнала обращений нет" in text


def test_hooks_work_on_an_instance_hermes_never_initialized(configured, wiki):
    provider = WikiProvider()
    provider.on_pre_llm_call(session_id="s1", turn_id="t1")
    call(provider, "read_file", {"path": str(wiki / "knowledge/index.md")})
    assert [r["type"] for r in records(configured)] == ["turn", "access"]


# -- report --

def five_turns(provider, wiki):
    for n in range(1, 6):
        provider.on_pre_llm_call(session_id="s1", turn_id=f"t{n}", platform="cli")
        if n in (2, 4):
            call(provider, "search_files", {"pattern": "x", "path": str(wiki / "knowledge")}, turn_id=f"t{n}")
            call(provider, "read_file", {"path": str(wiki / "knowledge/api/limits.md")}, turn_id=f"t{n}")
        if n == 4:
            call(provider, "read_file", {"path": str(wiki / "knowledge/index.md")}, turn_id="t4")
            call(provider, "read_file", {"path": str(wiki / "knowledge/api/limits.md")}, turn_id="t4")


def test_summary_by_conversation(provider, configured, wiki):
    # Scenario: Сводка по беседам
    five_turns(provider, wiki)
    before = usage.log_path(configured).read_bytes()
    code, text = run_cli(configured, "usage")
    row = text.splitlines()[1].split()
    assert code == 0 and row[1:] == ["5", "2", "2", "s1"]
    code, text = run_cli(configured, "usage", "--json")
    (talk,) = json.loads(text)["conversations"]
    assert (talk["turns"], talk["wiki_turns"], talk["pages_read"]) == (5, 2, 2)
    assert talk["pages"] == ["knowledge/api/limits.md", "knowledge/index.md"]
    assert talk["accessed"] == ["knowledge", "knowledge/api/limits.md", "knowledge/index.md"]
    assert talk["started"] == talk["turn_list"][0]["ts"]
    assert usage.log_path(configured).read_bytes() == before


def test_turns_of_one_conversation(provider, configured, wiki):
    # Scenarios: Ходы одной беседы, Страница прочитана дважды
    five_turns(provider, wiki)
    provider.on_pre_llm_call(session_id="other", turn_id="t1")
    code, text = run_cli(configured, "usage", "--session", "s1")
    rows = [line for line in text.splitlines() if line.startswith("  20")]
    assert code == 0 and len(rows) == 5 and sum("вики" in row for row in rows) == 2
    assert "read: 3, search: 1" in rows[3]
    pages = [line.strip() for line in text.splitlines() if line.startswith("      ")]
    assert pages == ["knowledge/api/limits.md", "knowledge/api/limits.md", "knowledge/index.md"]
    code, text = run_cli(configured, "usage", "--session", "s1", "--json")
    turn = json.loads(text)["conversations"][0]["turn_list"][3]
    assert turn["pages"] == ["knowledge/api/limits.md", "knowledge/index.md"]
    assert turn["counts"] == {"search": 1, "read": 3}


def test_compression_keeps_one_conversation(provider, configured, wiki):
    # Scenario: Сессия сменилась после сжатия
    provider.on_pre_llm_call(session_id="s1", turn_id="t1")
    call(provider, "read_file", {"path": str(wiki / "knowledge/index.md")}, conversation_id="root")
    provider.on_session_switch("s2", parent_session_id="s1")
    provider.on_pre_llm_call(session_id="s2", turn_id="t2")
    provider.on_pre_llm_call(session_id="s3", turn_id="t3")
    call(provider, "read_file", {"path": str(wiki / "knowledge/api/limits.md")}, session_id="s3",
         turn_id="t3", conversation_id="root")
    provider.on_session_switch("s9", reset=True)
    provider.on_pre_llm_call(session_id="s9", turn_id="t1")
    first, second = usage.summarize(records(configured))
    assert first["sessions"] == ["s1", "s2", "s3"] and first["turns"] == 3 and first["conversation"] == "root"
    assert second["sessions"] == ["s9"] and second["turns"] == 1
    for wanted in ("root", "s2"):
        code, text = run_cli(configured, "usage", "--session", wanted, "--json")
        assert json.loads(text)["conversations"][0]["turns"] == 3


def test_no_log_is_not_an_error(configured):
    # Scenario: Журнала нет
    code, text = run_cli(configured, "usage")
    assert code == 0 and "Журнала обращений нет" in text
    code, text = run_cli(configured, "usage", "--json")
    assert code == 0 and json.loads(text) == {"log": False, "conversations": []}
    assert not (configured / "mesilov-llm-wiki").exists()


def test_cli_handler_has_the_name_hermes_looks_up():
    assert getattr(cli, "mesilov-llm-wiki_command") is cli.command
    assert os.path.basename(cli.__file__) == "cli.py"
