#!/usr/bin/env python3
"""Turn the usage log and the run map into result files for llm-wiki-tests.

  hermes mesilov-llm-wiki usage --json > usage.json
  usage_to_results.py --map runs/x/map.json --usage usage.json --out runs/x

Writes `search.json` for `suite.py score`, `negative.json` for `suite.py score --negative`
and `jtbd.json` with what the agent did on each JTBD scenario.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def convert(mapping: dict, usage: dict) -> dict[str, dict]:
    talks = usage.get("conversations", [])
    results: dict[str, dict] = {"search": {}, "negative": {}, "jtbd": {}}
    for key, entry in mapping.items():
        if key.startswith("_"):
            continue
        mine = [t for t in talks if set(t["sessions"]) & set(entry["sessions"])]
        turns = [turn for talk in mine for turn in talk["turn_list"]]
        accessed = list(dict.fromkeys(a for turn in turns for a in turn["accessed"]))
        pages = list(dict.fromkeys(p for turn in turns for p in turn["pages"]))
        counts: dict[str, int] = {}
        for turn in turns:
            for kind, number in turn["counts"].items():
                counts[kind] = counts.get(kind, 0) + number
        if entry["set"] == "search":
            # The suite scores knowledge pages; the order of reading stands in for the ranking.
            results["search"][key] = [p for p in pages if p.startswith("knowledge/") and p.endswith(".md")]
        elif entry["set"] == "negative":
            results["negative"][key] = accessed
        else:
            results["jtbd"][key] = {"logged": bool(turns), "accessed": bool(accessed), "pages": pages,
                                    "counts": counts, "exit": entry.get("exit")}
    return results


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--map", type=Path, required=True)
    p.add_argument("--usage", type=Path, required=True, help="Вывод `usage --json`")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args(argv)
    mapping = json.loads(args.map.read_text(encoding="utf-8"))
    results = convert(mapping, json.loads(args.usage.read_text(encoding="utf-8")))
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in results.items():
        if data:
            (args.out / f"{name}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lost = sorted(k for k, e in mapping.items() if not k.startswith("_") and not e["sessions"])
    if lost:
        print("В журнале нет хода для вопросов:", ", ".join(lost), file=sys.stderr)
    print({name: len(data) for name, data in results.items()})
    return int(bool(lost))


if __name__ == "__main__":
    sys.exit(main())
