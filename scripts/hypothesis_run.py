#!/usr/bin/env python3
"""Ask Hermes every question of llm-wiki-tests, one new session per question.

For each question: prepare a copy of the wiki with the suite's `prepare`, point the plugin's
`wiki_root` at it, ask Hermes, save the answer, and record which sessions the usage log gained.
The result is `<out>/map.json`; `usage_to_results.py` turns it and the log into suite results.

Needs PyYAML (the suite's own requirement) and a Hermes profile with the plugin enabled.
A run can be interrupted and restarted: questions already in the map are skipped.

Hermes on another machine or in a container: give `--ssh HOST`; then `--hermes-home` and
`--remote-wiki` are paths on that host, wiki copies are sent there with rsync, and
`--wiki-root-as` is the same directory as Hermes sees it. Example:

  --ssh h.example.com --hermes "ssh -o BatchMode=yes h.example.com hermes -p wikitest"
  --hermes-home .hermes/profiles/wikitest --remote-wiki .hermes/run/wiki
  --wiki-root-as /opt/data/run/wiki
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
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
                # A scenario without a patch reads the same wiki as the baseline copy.
                rows.append({"id": case["id"], "set": "jtbd", "query": case["question"],
                             "case": case["id"] if case.get("patch") else "baseline"})
        else:
            data = yaml.safe_load((suite / f"golden/{name}/{wiki_name}.yaml").read_text(encoding="utf-8"))
            rows += [{"id": q["id"], "set": name, "case": "baseline", "query": q["query"]}
                     for q in data["questions"]]
    return rows


SESSION = re.compile(r"^session_id: (\S+)\s*$", re.M)


def read_home(args, name: str) -> str:
    """Text of a file in the Hermes profile, "" when it is not there."""
    if args.ssh:
        done = subprocess.run(["ssh", "-o", "BatchMode=yes", args.ssh, f"cat {shlex.quote(str(args.hermes_home / name))}"],
                              capture_output=True, text=True)
        return done.stdout if done.returncode == 0 else ""
    path = args.hermes_home / name
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def write_home(args, name: str, text: str) -> None:
    if args.ssh:
        subprocess.run(["ssh", "-o", "BatchMode=yes", args.ssh, f"cat > {shlex.quote(str(args.hermes_home / name))}"],
                       input=text, text=True, check=True)
    else:
        (args.hermes_home / name).write_text(text, encoding="utf-8")


def sessions(args) -> list[str]:
    """Session ids of the turn records in the usage log, in order of first appearance."""
    seen: list[str] = []
    for line in (read_home(args, LOG + ".1") + read_home(args, LOG)).splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("type") == "turn" and record.get("session") not in seen:
            seen.append(record.get("session"))
    return seen


def prepare(args, case: str, out: Path) -> str:
    """Run the suite's `prepare`, send the copy to the Hermes host if any; returns the kit commit."""
    command = [args.python, str(args.suite / "scripts/suite.py"), "prepare", case, "--wiki", str(args.wiki),
               "--skill", str(args.skill), "--skill-ref", args.skill_ref, "--out", str(out)]
    done = subprocess.run(command, capture_output=True, text=True, check=True)
    if args.ssh:
        target = f"{args.remote_wiki}/{out.name}"
        subprocess.run(["ssh", "-o", "BatchMode=yes", args.ssh, f"mkdir -p {shlex.quote(target)}"], check=True)
        subprocess.run(["rsync", "-a", "--delete", f"{out}/", f"{args.ssh}:{target}/"], check=True)
    return done.stdout.strip().splitlines()[-1]


def seen_as(args, wiki: Path) -> str:
    """The wiki path as Hermes sees it."""
    return f"{args.wiki_root_as}/{wiki.name}" if args.wiki_root_as else str(wiki)


def point_plugin_at(args, root: str) -> None:
    text = read_home(args, SETTINGS)
    config = json.loads(text) if text.strip() else {}
    config["wiki_root"] = root
    write_home(args, SETTINGS, json.dumps(config, ensure_ascii=False, indent=2) + "\n")


def ask(args, query: str, cwd: Path) -> subprocess.CompletedProcess:
    command = [*args.hermes, "chat", "--query-file", "-", "-Q", "--source", "tool", *args.hermes_arg]
    env = os.environ if args.ssh else {**os.environ, "HERMES_HOME": str(args.hermes_home)}
    return subprocess.run(command, input=query, capture_output=True, text=True, cwd=cwd, env=env,
                          timeout=args.timeout)


def run(args) -> int:
    out = args.out
    (out / "answers").mkdir(parents=True, exist_ok=True)
    (out / "cwd").mkdir(exist_ok=True)
    map_file = out / "map.json"
    done = json.loads(map_file.read_text(encoding="utf-8")) if map_file.exists() else {}
    lock = threading.Lock()
    failed = []

    def one(row: dict, root: str, parallel: bool) -> None:
        key = row["id"]
        before = [] if parallel else sessions(args)
        try:
            result = ask(args, row["query"], out / "cwd")
            code, answer, errors = result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired as error:
            code, answer, errors = -1, error.stdout or "", f"timeout after {args.timeout} s"
            answer = answer.decode("utf-8", "replace") if isinstance(answer, bytes) else answer
        (out / "answers" / f"{key}.md").write_text(answer, encoding="utf-8")
        if errors.strip():
            (out / "answers" / f"{key}.stderr.txt").write_text(errors, encoding="utf-8")
        # Hermes prints the session id; the usage log is the fallback when questions run one at a time.
        new = SESSION.findall(answer + "\n" + errors)[-1:]  # quiet mode prints it to stderr
        if not new and not parallel:
            new = [s for s in sessions(args) if s not in before]
        with lock:
            done[key] = {"set": row["set"], "sessions": new, "wiki_root": root, "exit": code}
            map_file.write_text(json.dumps(done, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if code != 0 or not new:
                failed.append(key)
            print(f"{key}: exit {code}, sessions {len(new)}", flush=True)

    rows = [r for r in questions(args.suite, args.wiki_name, args.sets)
            if r["id"] not in done and (not args.only or r["id"] in args.only)]
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["case"], []).append(row)
    # One wiki at a time: `wiki_root` is a setting of the whole profile.
    for case, group in groups.items():
        wiki = out / "wiki" / case
        if not wiki.exists():
            done["_kit"] = prepare(args, case, wiki)
        root = seen_as(args, wiki)
        point_plugin_at(args, root)
        if args.jobs > 1 and len(group) > 1:
            with ThreadPoolExecutor(args.jobs) as pool:
                list(pool.map(lambda row: one(row, root, True), group))
        else:
            for row in group:
                one(row, root, False)
    return int(bool(failed))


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
    p.add_argument("--jobs", type=int, default=1, help="Сколько вопросов к одной копии вики задавать сразу")
    p.add_argument("--ssh", help="Хост с Hermes; тогда --hermes-home и --remote-wiki — пути на нём")
    p.add_argument("--remote-wiki", help="Каталог копий вики на хосте с Hermes")
    p.add_argument("--wiki-root-as", help="Каталог копий вики, как его видит Hermes")
    return p


if __name__ == "__main__":
    sys.exit(run(parser().parse_args()))
