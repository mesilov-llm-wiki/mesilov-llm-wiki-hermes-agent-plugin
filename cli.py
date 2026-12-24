"""`hermes mesilov-llm-wiki usage`: what the usage log says. Reads the log, never changes it."""

from __future__ import annotations

import json
import sys

from . import config as settings
from . import usage


def register_cli(subparser) -> None:
    commands = subparser.add_subparsers(dest="wiki_command")
    report = commands.add_parser("usage", help="Обращения агента к вики по журналу")
    report.add_argument("--session", help="Показать ходы одной беседы: её идентификатор или идентификатор сессии")
    report.add_argument("--json", action="store_true", help="Вывести JSON")
    subparser.set_defaults(func=command)


def command(args, home=None, out=None) -> int:
    out = out or sys.stdout
    if getattr(args, "wiki_command", None) != "usage":
        print("Использование: hermes mesilov-llm-wiki usage [--session ID] [--json]", file=out)
        return 0
    as_json = bool(getattr(args, "json", False))
    wanted = getattr(args, "session", None)
    records = usage.read(settings.hermes_home(home))
    if records is None:
        print(json.dumps({"log": False, "conversations": []}) if as_json
              else "Журнала обращений нет: он выключен или ещё не создан.", file=out)
        return 0
    talks = usage.summarize(records)
    if wanted:
        talks = [t for t in talks if wanted == t["conversation"] or wanted in t["sessions"]]
        if not talks:
            print(json.dumps({"log": True, "conversations": []}) if as_json
                  else f"Беседа {wanted} в журнале не найдена.", file=out)
            return 0
    if as_json:
        print(json.dumps({"log": True, "conversations": talks}, ensure_ascii=False, indent=2), file=out)
    elif wanted:
        for talk in talks:
            print(f"Беседа {talk['conversation']}", file=out)
            for turn in talk["turn_list"]:
                counts = ", ".join(f"{k}: {turn['counts'][k]}" for k in usage.KINDS if k in turn["counts"])
                mark = "вики" if turn["wiki"] else "—"
                print(f"  {turn['ts']}  {mark:4}  {counts}", file=out)
                for page in turn["pages"]:
                    print(f"      {page}", file=out)
    else:
        print(f"{'Начало':24}  {'Ходов':>5}  {'С вики':>6}  {'Страниц':>7}  Беседа", file=out)
        for talk in talks:
            print(f"{talk['started']:24}  {talk['turns']:>5}  {talk['wiki_turns']:>6}  "
                  f"{talk['pages_read']:>7}  {talk['conversation']}", file=out)
    return 0


globals()["mesilov-llm-wiki_command"] = command  # the name Hermes looks up: `<provider>_command`
