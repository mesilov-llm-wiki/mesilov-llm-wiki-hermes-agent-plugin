"""Tasks 4.2 and 4.3: the run script and the log-to-results conversion."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from mesilov_llm_wiki import usage
from support import ROOT


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner, converter = load("hypothesis_run"), load("usage_to_results")

FAKE_SUITE = '''
import sys, pathlib
case, out = sys.argv[2], pathlib.Path(sys.argv[sys.argv.index("--out") + 1])
assert sys.argv[sys.argv.index("--skill-ref") + 1] == "v0.4.0"
out.mkdir(parents=True)
with open(ORDER, "a") as f: f.write(f"prepare {case} {out.name}\\n")
print("2026-12-19T12:00:00Z"); print("question"); print("kitcommit")
'''
FAKE_HERMES = '''
import sys, os, json, pathlib
home = pathlib.Path(os.environ["HERMES_HOME"])
query = sys.stdin.read()
root = json.loads((home / "mesilov-llm-wiki.json").read_text())["wiki_root"]
with open(ORDER, "a") as f: f.write(f"hermes {pathlib.Path(root).name} {' '.join(sys.argv[1:])}\\n")
n = os.getpid()  # unique per call, also when calls run in parallel
log = home / "mesilov-llm-wiki" / "usage.jsonl"
log.parent.mkdir(exist_ok=True)
if "молчи" not in query:
    with open(log, "a") as f: f.write(json.dumps({"type": "turn", "session": f"s{n}", "turn": "t"}) + "\\n")
print("Ответ: " + query)
sys.exit(3 if "упади" in query else 0)
'''


@pytest.fixture
def stage(tmp_path, monkeypatch):
    order = tmp_path / "order.txt"
    suite = tmp_path / "suite"
    (suite / "scripts").mkdir(parents=True)
    (suite / "scripts/suite.py").write_text(f"ORDER = {str(order)!r}\n" + FAKE_SUITE)
    hermes = tmp_path / "hermes.py"
    hermes.write_text(f"ORDER = {str(order)!r}\n" + FAKE_HERMES)
    home = tmp_path / "home"
    home.mkdir()
    (home / "mesilov-llm-wiki.json").write_text(json.dumps({"wiki_root": "/old", "usage_log": True}))
    rows = [{"id": "n01", "set": "negative", "case": "baseline", "query": "Привет"},
            {"id": "q01", "set": "search", "case": "baseline", "query": "Как выбрать площадки?"},
            {"id": "J01-01", "set": "jtbd", "case": "J01-01", "query": "Какой CTR?"}]
    monkeypatch.setattr(runner, "questions", lambda *a: rows)
    argv = ["--suite", str(suite), "--wiki", "w", "--skill", "k", "--hermes-home", str(home),
            "--out", str(tmp_path / "run"), "--hermes", f"{sys.executable} {hermes}"]
    return {"argv": argv, "order": order, "home": home, "out": tmp_path / "run", "rows": rows}


def test_run_prepares_points_asks_and_maps(stage):
    assert runner.run(runner.parser().parse_args(stage["argv"])) == 0
    steps = stage["order"].read_text().splitlines()
    assert [s.split()[:2] for s in steps] == [
        ["prepare", "baseline"], ["hermes", "baseline"], ["hermes", "baseline"],
        ["prepare", "J01-01"], ["hermes", "J01-01"]]
    assert all("chat --query-file - -Q --source tool" in s for s in steps if s.startswith("hermes"))
    mapping = json.loads((stage["out"] / "map.json").read_text())
    assert mapping["_kit"] == "kitcommit"
    assert [mapping[k]["set"] for k in ("n01", "q01", "J01-01")] == ["negative", "search", "jtbd"]
    assert len({mapping[k]["sessions"][0] for k in ("n01", "q01", "J01-01")}) == 3
    assert mapping["J01-01"]["wiki_root"].endswith("wiki/J01-01") and mapping["q01"]["exit"] == 0
    assert (stage["out"] / "answers/q01.md").read_text().strip() == "Ответ: Как выбрать площадки?"
    settings = json.loads((stage["home"] / "mesilov-llm-wiki.json").read_text())
    assert settings["usage_log"] is True and settings["wiki_root"].endswith("wiki/J01-01")


def test_run_resumes_and_reports_failures(stage):
    stage["rows"][1]["query"] = "упади"
    stage["rows"][2]["query"] = "молчи"
    args = runner.parser().parse_args(stage["argv"])
    assert runner.run(args) == 1
    mapping = json.loads((stage["out"] / "map.json").read_text())
    assert mapping["q01"]["exit"] == 3 and mapping["J01-01"]["sessions"] == []
    asked = len(stage["order"].read_text().splitlines())
    assert runner.run(args) == 0  # everything is in the map already: nothing is asked again
    assert len(stage["order"].read_text().splitlines()) == asked


def test_questions_come_from_the_suite_files(tmp_path):
    pytest.importorskip("yaml")
    (tmp_path / "jtbd").mkdir()
    (tmp_path / "jtbd/J01-01.yaml").write_text("id: J01-01\nquestion: Какой CTR?\n", encoding="utf-8")
    (tmp_path / "jtbd/J02-01.yaml").write_text("id: J02-01\nquestion: Что устарело?\npatch: stale\n", encoding="utf-8")
    for name, key in (("negative", "n01"), ("search", "q01")):
        (tmp_path / f"golden/{name}").mkdir(parents=True)
        (tmp_path / f"golden/{name}/w.yaml").write_text(
            f"questions:\n  - id: {key}\n    query: Вопрос {key}\n", encoding="utf-8")
    rows = runner.questions(tmp_path, "w", ["negative", "search", "jtbd"])
    assert [(r["id"], r["set"], r["case"]) for r in rows] == [
        ("n01", "negative", "baseline"), ("q01", "search", "baseline"), ("J01-01", "jtbd", "baseline"),
        ("J02-01", "jtbd", "J02-01")]


def test_parallel_questions_take_the_session_from_the_answer(stage):
    fake = Path(stage["argv"][-1].split()[-1])
    fake.write_text(fake.read_text().replace('print("Ответ: " + query)', 'print("Ответ: " + query); print(f"session_id: live-{n}", file=sys.stderr)'))
    args = runner.parser().parse_args([*stage["argv"], "--jobs", "2"])
    assert runner.run(args) == 0
    mapping = json.loads((stage["out"] / "map.json").read_text())
    assert all(mapping[k]["sessions"][0].startswith("live-") for k in ("n01", "q01", "J01-01"))
    assert len({mapping[k]["sessions"][0] for k in ("n01", "q01", "J01-01")}) == 3


def test_log_becomes_suite_results(provider, configured, wiki, tmp_path, capsys):
    def turn(session, *calls):
        provider.on_pre_llm_call(session_id=session, turn_id="t1")
        for tool, args in calls:
            provider.on_post_tool_call(tool_name=tool, args=args, session_id=session, turn_id="t1", status="ok")

    page = lambda name: {"path": str(wiki / name)}  # noqa: E731
    turn("a", ("search_files", {"pattern": "x", "path": str(wiki / "knowledge")}),
         ("read_file", page("knowledge/index.md")), ("read_file", page("knowledge/api/limits.md")),
         ("read_file", page("knowledge/index.md")), ("read_file", page("raw/source.md")))
    turn("b")
    turn("c", ("terminal", {"command": f"ls {wiki}"}))
    turn("d", ("read_file", page("knowledge/api/limits.md")),
         ("terminal", {"command": "bin/wiki/okf-scan x", "workdir": str(wiki)}))
    mapping = {"_kit": "abc",
               "q01": {"set": "search", "sessions": ["a"]}, "q02": {"set": "search", "sessions": ["b"]},
               "n01": {"set": "negative", "sessions": ["b"]}, "n02": {"set": "negative", "sessions": ["c"]},
               "J01-01": {"set": "jtbd", "sessions": ["d"], "exit": 0},
               "J02-01": {"set": "jtbd", "sessions": [], "exit": 1}}
    (tmp_path / "map.json").write_text(json.dumps(mapping))
    (tmp_path / "usage.json").write_text(json.dumps({"conversations": usage.summarize(usage.read(configured))}))
    out = tmp_path / "out"
    code = converter.main(["--map", str(tmp_path / "map.json"), "--usage", str(tmp_path / "usage.json"),
                           "--out", str(out)])
    assert code == 1 and "J02-01" in capsys.readouterr().err
    assert json.loads((out / "search.json").read_text()) == {
        "q01": ["knowledge/index.md", "knowledge/api/limits.md"], "q02": []}
    assert json.loads((out / "negative.json").read_text()) == {"n01": [], "n02": ["command"]}
    jtbd = json.loads((out / "jtbd.json").read_text())
    assert jtbd["J01-01"] == {"logged": True, "accessed": True, "pages": ["knowledge/api/limits.md"],
                              "counts": {"read": 1, "okf-scan": 1}, "exit": 0}
    assert jtbd["J02-01"]["logged"] is False and jtbd["J02-01"]["accessed"] is False
