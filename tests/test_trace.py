"""The profiling journal: OTLP lines, honest totals, nothing readable inside."""
import io
import json
import time
from types import SimpleNamespace

import pytest
from test_write import Stand, git  # noqa: F401  the same stand: real git, fake glab

from mesilov_llm_wiki import WikiProvider, changes, cli, config, trace

MARK = "ПРИМЕТА7731"


@pytest.fixture
def stand(tmp_path, home, monkeypatch):
    monkeypatch.setattr(trace, "_turns", type(trace._turns)())
    result = Stand(tmp_path, home, monkeypatch)
    result.configure(trace_log=True)
    return result


@pytest.fixture
def hooks(stand):
    provider = WikiProvider()
    provider._home = str(stand.home)
    return provider


def spans(home):
    lines = trace.path(home).read_text().splitlines()
    return [json.loads(line)["resourceSpans"][0]["scopeSpans"][0]["spans"] for line in lines]


def fact(stand, hooks, text=f"{MARK}\n"):
    """One turn as Hermes reports it: model, reading, the agent's own check, plugin tools, answer."""
    ids = {"session_id": "s", "turn_id": "t"}
    hooks.on_pre_llm_call(**ids, user_message=MARK, platform="telegram")

    def tool(name, args, run=lambda: None):
        start = time.time()
        result = run()
        hooks.on_post_tool_call(**ids, tool_name=name, args=args, result=MARK, status="ok",
                                duration_ms=(time.time() - start) * 1000)
        return result

    now = time.time()
    hooks.on_post_api_request(**ids, started_at=now - 0.2, first_chunk_at=now - 0.1, ended_at=now, model="m-1",
                              usage={"input_tokens": 100, "output_tokens": 7}, response=MARK, assistant_message=MARK)
    path = tool("wiki_begin_change", {"wiki": "product"}, lambda: stand.begin())["path"]
    tool("read_file", {"path": f"{path}/.agents/skills/wiki-ingest/SKILL.md"})
    tool("read_file", {"path": f"{path}/knowledge/{MARK}.md"})
    tool("terminal", {"command": f"cd {path} && bin/wiki/lint --dry-run # {MARK}"})
    tool(f"mcp_{MARK}", {"q": MARK})
    stand.fact(path, text)
    result = tool("wiki_commit_change", {"message": MARK}, lambda: stand.call("wiki_commit_change", message=MARK))
    hooks.on_turn_end(**ids, completed=True)
    return result


def test_turn_becomes_one_otlp_line(stand, hooks):
    assert fact(stand, hooks)["committed"]
    (found,) = spans(stand.home)
    root, rest = found[0], found[1:]
    assert root["name"] == "wiki.turn" and "parentSpanId" not in root
    assert {s["traceId"] for s in found} == {root["traceId"]} and len(root["traceId"]) == 32
    assert len({s["spanId"] for s in found}) == len(found) and all(len(s["spanId"]) == 16 for s in found)
    names = {s["name"] for s in rest}
    assert {"gen_ai.chat", "wiki.tool", "git.fetch", "git.commit", "git.push", "wiki.check.lint",
            "wiki.check.secrets", "wiki.lock"} <= names
    commit = next(s for s in rest if {"key": "wiki.tool", "value": {"stringValue": "wiki_commit_change"}}
                  in s["attributes"])
    assert next(s for s in rest if s["name"] == "wiki.check.lint")["parentSpanId"] == commit["spanId"]


def test_nothing_readable_gets_in(stand, hooks):
    stand.configure(trace_log=True, senders={"telegram:1": {"name": MARK, "email": f"{MARK}@x.test"}})
    fact(stand, hooks)
    text = trace.path(stand.home).read_text()
    for secret in (MARK, "x.test", "product", "-100", str(stand.tmp), "telegram"):
        assert secret not in text


def test_refusal_is_marked_without_its_text(stand, hooks):
    assert "BROKEN" not in fact(stand, hooks, "BROKEN\n").get("url", "")
    lint = next(s for s in spans(stand.home)[0] if s["name"] == "wiki.check.lint")
    assert lint["status"] == {"code": 2} and lint["attributes"] == []


def test_stages_add_up(stand, hooks):
    fact(stand, hooks)
    (turn,) = trace.report(stand.home)
    assert turn["fact"] and turn["model_calls"] == 1 and turn["tokens"] == {"input": 100, "output": 7}
    assert sum(turn["stages"].values()) == pytest.approx(turn["seconds"], abs=0.5)
    assert "проверки вики в плагине" in turn["stages"] and "сеть в плагине" in turn["stages"]


def test_overlapping_spans_are_counted_once(home):
    second = 10**9
    trace._write(home, "a" * 32, "wiki.turn", 0, 10 * second, [
        {"name": "gen_ai.chat", "start": 0, "end": 4 * second, "attributes": {}},
        {"name": "wiki.tool", "start": 3 * second, "end": 6 * second,
         "attributes": {"wiki.tool": "terminal", "wiki.area": "check"}},
        {"name": "wiki.tool", "start": 5 * second, "end": 7 * second,
         "attributes": {"wiki.tool": "read_file", "wiki.area": "rules"}}], 10**6)
    assert trace.report(home)[0]["stages"] == {"проверки вики агентом": 3.0, "чтение правил": 1.0, "модель": 3.0,
                                                "остаток": 3.0}


def test_step_belongs_to_the_call_it_ran_in(home):
    ms = 1_000_000
    calls = [{"name": "wiki.tool", "start": a * ms, "end": b * ms, "attributes": {"wiki.tool": name}}
             for name, a, b in (("wiki_begin_change", 1000, 1010), ("wiki_commit_change", 1012, 1030))]
    inner = {"name": "wiki.check.lint", "start": 1015 * ms, "end": 1020 * ms, "attributes": {}, "inner": True}
    trace._write(home, "0" * 32, "wiki.turn", 990 * ms, 1040 * ms, [*calls, inner], 10**6)
    (_, _, commit, check), = spans(home)
    assert check["parentSpanId"] == commit["spanId"]


def test_turn_without_wiki_is_not_written(stand, hooks):
    hooks.on_pre_llm_call(session_id="s", turn_id="t")
    hooks.on_post_tool_call(session_id="s", turn_id="t", tool_name="terminal", args={"command": "date"}, status="ok")
    hooks.on_turn_end(session_id="s", turn_id="t")
    assert not trace.path(stand.home).exists() and not trace._turns


def test_off_by_default(stand, hooks):
    stand.configure()
    assert fact(stand, hooks)["committed"]
    assert not trace.path(stand.home).exists() and not trace._turns


def test_compression_keeps_the_turn(stand, hooks):
    hooks._session = "s"
    hooks.on_pre_llm_call(session_id="s", turn_id="t")
    hooks.on_session_switch("s2", parent_session_id="s")
    hooks.on_post_tool_call(session_id="s2", turn_id="t", tool_name="read_file", status="ok",
                            args={"path": str(stand.wikis["product"] / "raw/README.md")})
    hooks.on_turn_end(session_id="s2", turn_id="t")
    assert len(spans(stand.home)) == 1


def test_unwritable_journal_does_not_break_writing(stand, hooks):
    trace.path(stand.home).parent.mkdir(parents=True, exist_ok=True)
    trace.path(stand.home).mkdir()
    assert fact(stand, hooks)["committed"]


def test_background_pass_is_written_only_when_it_finishes_something(stand):
    stand.saved()
    work = changes.Changes(stand.home, config.load(stand.home))
    assert work.tick() is False
    stand.clock[0] += 31 * 60
    with trace.collect() as steps:
        assert work.tick() is True
    trace.background(stand.home, time.time_ns(), steps)
    assert spans(stand.home)[0][0]["name"] == "wiki.background"
    assert "forge.request" in {s["name"] for s in spans(stand.home)[0]}


def test_timing_command(stand, hooks, home):
    out = io.StringIO()
    args = SimpleNamespace(wiki_command="timing", last=10, json=False)
    cli.command(args, home=home, out=out)
    assert "включите trace_log" in out.getvalue()
    fact(stand, hooks)
    cli.command(args, home=home, out=out)
    assert "запись факта" in out.getvalue() and "проверки вики в плагине" in out.getvalue()
