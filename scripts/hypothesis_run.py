#!/usr/bin/env python3
"""Ask Hermes every question of llm-wiki-tests, one new session per question.

For each question: prepare a copy of the wiki with the suite's `prepare`, point the plugin's
`wiki_root` at it, ask Hermes, save the answer, and record which sessions the usage log gained.
The result is `<out>/map.json`; `usage_to_results.py` turns it and the log into suite results.

Needs PyYAML (the suite's own requirement) and a Hermes profile with the plugin enabled.
A run can be interrupted and restarted: questions already in the map are skipped.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SETS = ("negative", "search", "jtbd")
SETTINGS = "mesilov-llm-wiki.json"
LOG = "mesilov-llm-wiki/usage.jsonl"


def questions(suite: Path, wiki_name: str, wanted: list[str]) -> list[dict]:
    import yaml

    rows = []
    for name in wanted:
        if name == "jtbd":
            for file in sorted((suite / "jtbd").glob("J*.yaml")):
                case = yaml.safe_load(file.read_text(encoding="utf-8"))
                rows.append({"id": case["id"], "set": "jtbd", "case": case["id"], "query": case["question"]})
        else:
            data = yaml.safe_load((suite / f"golden/{name}/{wiki_name}.yaml").read_text(encoding="utf-8"))
            rows += [{"id": q["id"], "set": name, "case": "baseline", "query": q["query"]}
                     for q in data["questions"]]
    return rows


def sessions(home: Path) -> list[str]:
    """Session ids of the turn records in the usage log, in order of first appearance."""
    seen: list[str] = []
    for file in (home / (LOG + ".1"), home / LOG):
        if not file.exists():
            continue
        for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("type") == "turn" and record.get("session") not in seen:
                seen.append(record.get("session"))
    return seen


def prepare(args, case: str, out: Path) -> str:
    """Run the suite's `prepare`; returns the kit commit it printed."""
    command = [args.python, str(args.suite / "scripts/suite.py"), "prepare", case, "--wiki", str(args.wiki),
               "--skill", str(args.skill), "--skill-ref", args.skill_ref, "--out", str(out)]
    done = subprocess.run(command, capture_output=True, text=True, check=True)
    return done.stdout.strip().splitlines()[-1]


def point_plugin_at(home: Path, wiki: Path) -> None:
    path = home / SETTINGS
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    config["wiki_root"] = str(wiki)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def ask(args, query: str, cwd: Path) -> subprocess.CompletedProcess:
    command = [*args.hermes, "chat", "--query-file", "-", "-Q", "--source", "tool", *args.hermes_arg]
    return subprocess.run(command, input=query, capture_output=True, text=True, cwd=cwd,
                          env={**os.environ, "HERMES_HOME": str(args.hermes_home)},
                          timeout=args.timeout)


def run(args) -> int:
    out = args.out
    (out / "answers").mkdir(parents=True, exist_ok=True)
    (out / "cwd").mkdir(exist_ok=True)
    map_file = out / "map.json"
    done = json.loads(map_file.read_text(encoding="utf-8")) if map_file.exists() else {}
    baseline = out / "wiki/baseline"
    failed = 0
    for row in questions(args.suite, args.wiki_name, args.sets):
        key = row["id"]
        if key in done or (args.only and key not in args.only):
            continue
        wiki = baseline if row["case"] == "baseline" else out / "wiki" / key
        kit = done.get("_kit", "")
        if not wiki.exists():
            kit = prepare(args, row["case"], wiki)
            done["_kit"] = kit
        point_plugin_at(args.hermes_home, wiki)
        before = sessions(args.hermes_home)
        try:
            result = ask(args, row["query"], out / "cwd")
            code, answer, errors = result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired as error:
            code, answer, errors = -1, error.stdout or "", f"timeout after {args.timeout} s"
            answer = answer.decode("utf-8", "replace") if isinstance(answer, bytes) else answer
        (out / "answers" / f"{key}.md").write_text(answer, encoding="utf-8")
        if errors.strip():
            (out / "answers" / f"{key}.stderr.txt").write_text(errors, encoding="utf-8")
        new = [s for s in sessions(args.hermes_home) if s not in before]
        done[key] = {"set": row["set"], "sessions": new, "wiki_root": str(wiki), "exit": code}
        map_file.write_text(json.dumps(done, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        failed += code != 0 or not new
        print(f"{key}: exit {code}, sessions {len(new)}", flush=True)
    return int(failed > 0)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--suite", type=Path, required=True, help="Клон llm-wiki-tests")
    p.add_argument("--wiki", type=Path, required=True, help="Клон вики-примера на закреплённом коммите")
    p.add_argument("--skill", type=Path, required=True, help="Клон llm-wiki-skill")
    p.add_argument("--skill-ref", default="v0.4.0", help="Версия набора в копии вики")
    p.add_argument("--hermes-home", type=Path, required=True, help="Профиль Hermes с включённым плагином")
    p.add_argument("--out", type=Path, required=True, help="Каталог прогона")
    p.add_argument("--wiki-name", default="hexlet-smm-bible")
    p.add_argument("--sets", type=lambda v: v.split(","), default=list(SETS), help="negative,search,jtbd")
    p.add_argument("--only", type=lambda v: v.split(","), default=[], help="Только эти идентификаторы")
    p.add_argument("--hermes", type=lambda v: v.split(), default=["hermes"], help="Команда запуска Hermes")
    p.add_argument("--hermes-arg", action="append", default=[], help="Доп. аргумент для `hermes chat`")
    p.add_argument("--python", default=sys.executable, help="Python с PyYAML для suite.py")
    p.add_argument("--timeout", type=int, default=900, help="Секунд на один вопрос")
    return p


if __name__ == "__main__":
    sys.exit(run(parser().parse_args()))
