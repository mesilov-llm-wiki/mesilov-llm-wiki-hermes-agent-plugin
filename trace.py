"""Developer profiling: where the time of a turn goes. One OTLP/JSON line per turn, in a local file.

Nothing is sent and nothing readable is kept: names come from closed lists, values are numbers and
flags. Texts, arguments, results, paths, people and chat ids never reach a span.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path

from . import usage

FILE = "trace.jsonl"
SCOPE = "mesilov-llm-wiki"
MAX_TURNS = 200
OWN_TOOLS = {"wiki_begin_change", "wiki_commit_change", "wiki_finish_change"}
TOOLS = OWN_TOOLS | {"read_file", "search_files", "write_file", "patch", "terminal", "execute_code", "skill_view",
                     "skills_list", "tool_describe", "todo", "clarify", "memory", "web_search", "web_extract"}
CHECKS = ("raw-lint", "okf-lint", "lint")
CHECK_CALL = re.compile(r"\bbin/wiki/(?:raw-lint|okf-lint|lint)\b")
GIT = {"add", "branch", "commit", "diff", "fetch", "merge", "push", "remote", "rev-parse", "show-ref", "status",
       "symbolic-ref", "worktree"}
MODEL = re.compile(r"[A-Za-z0-9._:/-]{1,64}")

_lock = threading.Lock()
_turns: OrderedDict[tuple[str, str], dict] = OrderedDict()  # (home, session) -> the turn being collected
_local = threading.local()


def path(home) -> Path:
    return Path(home) / usage.DIR / FILE


def _id(size: int, *parts: object) -> str:
    return hashlib.sha256("\0".join(map(str, parts)).encode()).hexdigest()[:size]


# -- steps inside the plugin --


@contextmanager
def collect():
    """Steps of one tool call or background pass, as a list filled by step()."""
    before, _local.steps = getattr(_local, "steps", None), []
    try:
        yield _local.steps
    finally:
        _local.steps = before


@contextmanager
def step(name: str):
    """Times one step; does nothing outside collect(). The body may set `failed` in the yielded dict."""
    found = {"name": name, "start": time.time_ns(), "failed": False}
    try:
        yield found
    except BaseException:
        found["failed"] = True
        raise
    finally:
        found["end"] = time.time_ns()
        steps = getattr(_local, "steps", None)
        if steps is not None:
            steps.append(found)


def command_name(args: list[str]) -> str:
    """A name from a closed list for a command the plugin runs."""
    program = Path(str(args[0])).name
    if program == "git":
        rest = iter(args[1:])
        for word in rest:
            if word == "-c":
                next(rest, None)
            else:
                return f"git.{word}" if word in GIT else "git.other"
    if program == "glab":
        return "forge.request"
    script = Path(str(args[1])).name if len(args) > 1 else ""
    return f"wiki.check.{script}" if script in CHECKS else "process.other"


# -- one turn --


def _turn(home: str, session: str) -> dict | None:
    return _turns.get((home, session))


def begin_turn(home, session: str, turn: str) -> None:
    with _lock:
        _turns[(str(home), session)] = {"turn": turn, "start": time.time_ns(), "wiki": False, "spans": []}
        _turns.move_to_end((str(home), session))
        while len(_turns) > MAX_TURNS:
            _turns.popitem(last=False)


def switch(home, old: str, new: str) -> None:
    """Compression gives the running turn a new session id."""
    with _lock:
        found = _turns.pop((str(home), old), None)
        if found is not None and new:
            _turns[(str(home), new)] = found


def _add(home, session: str, turn: str, span: dict, wiki: bool = False) -> None:
    with _lock:
        found = _turn(str(home), session)
        if found is not None and (not turn or not found["turn"] or found["turn"] == turn):
            found["spans"].append(span)
            found["wiki"] = found["wiki"] or wiki


def model_call(home, *, session_id="", turn_id="", started_at=None, ended_at=None, first_chunk_at=None,
               model="", usage=None, **_) -> None:
    if not started_at or not ended_at:
        return
    attributes = {}
    if isinstance(model, str) and MODEL.fullmatch(model):
        attributes["gen_ai.request.model"] = model
    for key, name in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                      ("cache_read_tokens", "cache_read.input_tokens"), ("reasoning_tokens", "reasoning.output_tokens")):
        value = (usage or {}).get(key)
        if isinstance(value, int):
            attributes[f"gen_ai.usage.{name}"] = value
    if first_chunk_at:
        attributes["wiki.first_chunk_ms"] = max(0, round((first_chunk_at - started_at) * 1000))
    _add(home, session_id, turn_id, {"name": "gen_ai.chat", "start": int(started_at * 1e9),
                                     "end": int(ended_at * 1e9), "attributes": attributes})


def _area(tool: str, args: object, roots) -> str | None:
    """What part of a wiki the call touches: rules, knowledge, raw, check, other; None when outside."""
    text = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else ""
    if tool in usage.COMMAND_TOOLS and CHECK_CALL.search(text):
        return "check"
    for root in roots:
        found = usage.classify(tool, args, root)
        if found is None:
            continue
        where = found[1]
        if where is None:
            return "rules" if ".agents/" in text else "other"
        # A change is made in a worktree: skip the levels above the checkout itself.
        parts = where.split(os.sep)
        for part in parts:
            if part in ("knowledge", "raw"):
                return part
            if part == ".agents":
                return "rules"
        return "other"
    return None


def tool_call(home, roots, *, tool_name="", args=None, duration_ms=0, status="", session_id="", turn_id="",
              **_) -> None:
    end = time.time_ns()
    area = _area(tool_name, args, roots)
    attributes = {"wiki.tool": tool_name if tool_name in TOOLS else "other"}
    if area:
        attributes["wiki.area"] = area
    _add(home, session_id, turn_id,
         {"name": "wiki.tool", "start": end - int((duration_ms or 0) * 1e6), "end": end, "attributes": attributes,
          "failed": status not in ("ok", "", None)}, wiki=bool(area) or tool_name in OWN_TOOLS)


def plugin_steps(home, session: str, steps: list[dict]) -> None:
    for found in steps:
        _add(home, session, "", {**found, "attributes": {}, "inner": True})


def end_turn(home, session: str, turn: str, max_bytes: int = usage.MAX_BYTES) -> None:
    """Writes the turn when it touched a wiki, forgets it otherwise."""
    with _lock:
        found = _turn(str(home), session)
        if found is None or (turn and found["turn"] and found["turn"] != turn):
            return
        del _turns[(str(home), session)]
    if found["wiki"]:
        _write(home, _id(32, session, found["turn"], found["start"]), "wiki.turn", found["start"], time.time_ns(),
               found["spans"], max_bytes)


def background(home, start: int, steps: list[dict]) -> None:
    _write(home, _id(32, "background", start, os.getpid()), "wiki.background", start, time.time_ns(),
           [{**found, "attributes": {}} for found in steps], usage.MAX_BYTES)


def _write(home, trace_id: str, name: str, start: int, end: int, spans: list[dict], max_bytes: int) -> None:
    root = _id(16, trace_id, "root")
    out = [_span(trace_id, root, "", name, start, end, {}, False)]
    calls = [(s, _id(16, trace_id, n)) for n, s in enumerate(spans) if s["name"] == "wiki.tool"
             and s["attributes"].get("wiki.tool") in OWN_TOOLS]
    for number, span in enumerate(spans):
        parent = root
        if span.get("inner"):  # the clock of duration_ms is coarser than ours: allow 50 ms
            near = [(min(c["end"], span["end"]) - max(c["start"], span["start"]), i) for c, i in calls
                    if c["start"] - 5e7 <= span["start"] and span["end"] <= c["end"] + 5e7]
            parent = max(near)[1] if near else root  # two quick calls may both be near: the larger overlap wins
        out.append(_span(trace_id, _id(16, trace_id, number), parent, span["name"], span["start"], span["end"],
                         span["attributes"], span.get("failed", False)))
    line = {"resourceSpans": [{"resource": {"attributes": _attributes({"service.name": SCOPE})},
                               "scopeSpans": [{"scope": {"name": SCOPE}, "spans": out}]}]}
    usage.append(path(home), line, max_bytes)


def _span(trace_id, span_id, parent, name, start, end, attributes, failed) -> dict:
    span = {"traceId": trace_id, "spanId": span_id, "name": name, "kind": 1, "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(max(start, end)), "attributes": _attributes(attributes)}
    if parent:
        span["parentSpanId"] = parent
    if failed:
        span["status"] = {"code": 2}
    return span


def _attributes(values: dict) -> list[dict]:
    return [{"key": k, "value": {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}}
            for k, v in values.items()]


# -- report --

# A moment covered by several spans belongs to the first matching stage.
STAGES = ("проверки вики в плагине", "сеть в плагине", "прочее в плагине", "проверки вики агентом",
          "чтение правил", "страницы и источники", "прочие инструменты", "модель")
NETWORK = {"git.fetch", "git.push", "forge.request"}


def _stage(name: str, attributes: dict) -> str:
    if name == "gen_ai.chat":
        return "модель"
    if name.startswith("wiki.check."):
        return "проверки вики в плагине"
    if name in NETWORK:
        return "сеть в плагине"
    if name != "wiki.tool" or attributes.get("wiki.tool") in OWN_TOOLS:
        return "прочее в плагине"
    return {"check": "проверки вики агентом", "rules": "чтение правил", "knowledge": "страницы и источники",
            "raw": "страницы и источники"}.get(attributes.get("wiki.area"), "прочие инструменты")


def report(home, last: int = 10) -> list[dict] | None:
    """The latest turns, oldest first; None when there is no trace file. Stages add up to the total."""
    lines = usage.read_lines(path(home))
    if lines is None:
        return None
    result = []
    for line in lines:
        try:
            spans = line["resourceSpans"][0]["scopeSpans"][0]["spans"]
            root, rest = spans[0], spans[1:]
            begin, end = int(root["startTimeUnixNano"]), int(root["endTimeUnixNano"])
            items, tools, tokens = [], [], {"input": 0, "output": 0}
            for span in rest:
                values = {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}
                items.append((max(begin, int(span["startTimeUnixNano"])), min(end, int(span["endTimeUnixNano"])),
                              STAGES.index(_stage(span["name"], values))))
                tools.append(values.get("wiki.tool"))
                for key in tokens:
                    tokens[key] += int(values.get(f"gen_ai.usage.{key}_tokens", 0))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        marks = sorted({begin, end, *(m for item in items for m in item[:2] if begin <= m <= end)})
        stages = dict.fromkeys((*STAGES, "остаток"), 0)
        for left, right in zip(marks, marks[1:]):
            covering = [stage for start, stop, stage in items if start <= left and stop >= right]
            stages[STAGES[min(covering)] if covering else "остаток"] += right - left
        result.append({
            "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(begin / 1e9)), "kind": root["name"],
            "seconds": round((end - begin) / 1e9, 1), "fact": "wiki_commit_change" in tools,
            "model_calls": sum(s["name"] == "gen_ai.chat" for s in rest), "tool_calls": sum(bool(t) for t in tools),
            "tokens": tokens, "stages": {name: round(value / 1e9, 1) for name, value in stages.items() if value}})
    return result[-last:] if last > 0 else result
