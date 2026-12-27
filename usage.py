"""Usage log: which turns touched the wiki and which pages were read. Never stores text."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: appends stay atomic, rotation is not serialized
    fcntl = None

DIR = "mesilov-llm-wiki"
FILE = "usage.jsonl"
MAX_BYTES = 5 * 1024 * 1024
FILE_TOOLS = {"read_file": "read", "search_files": "search", "write_file": "write", "patch": "write"}
COMMAND_TOOLS = {"terminal": ("command", "workdir"), "execute_code": ("code", "workdir")}
KINDS = ("read", "search", "write", "command", "okf-scan")


def log_path(home: str | os.PathLike) -> Path:
    return Path(home) / DIR / FILE


def _real(path: str | os.PathLike) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def _inside(path: str, root: str) -> str | None:
    """Path relative to the wiki root, "." for the root itself, None when outside."""
    if path == root:
        return "."
    return os.path.relpath(path, root) if path.startswith(root + os.sep) else None


def classify(tool: str, args: object, root: str | os.PathLike, cwd: str | os.PathLike | None = None):
    """(kind, relative path or None) when the tool call touches the wiki, else None."""
    if not isinstance(args, dict):
        return None
    real_root = _real(root)
    base = str(cwd) if cwd else os.getcwd()

    def relative(value: object) -> str | None:
        if not isinstance(value, str) or not value.strip():
            return None
        return _inside(_real(os.path.join(base, os.path.expanduser(value.strip()))), real_root)

    if tool in FILE_TOOLS:
        path = relative(args.get("path") or ("." if tool == "search_files" else None))
        return (FILE_TOOLS[tool], path) if path is not None else None
    if tool in COMMAND_TOOLS:
        text_key, dir_key = COMMAND_TOOLS[tool]
        text = args.get(text_key) if isinstance(args.get(text_key), str) else ""
        roots = {real_root, os.path.abspath(os.path.expanduser(str(root)))}
        if relative(args.get(dir_key)) is None and not any(r in text for r in roots):
            return None
        return ("okf-scan" if "okf-scan" in text else "command"), None
    return None


def append(path: Path, record: dict, max_bytes: int = MAX_BYTES) -> None:
    """Adds one JSON line under a lock; the full file is kept once as `.1`. Never raises."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        lock = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            if path.exists() and path.stat().st_size > max_bytes:
                os.replace(path, path.with_name(path.name + ".1"))
            out = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
            try:
                os.write(out, line)
            finally:
                os.close(out)
        finally:
            os.close(lock)
    except Exception:
        pass


class UsageLog:
    """Appends whole lines; a failure to write never reaches the caller."""

    def __init__(self, home: str | os.PathLike, max_bytes: int = MAX_BYTES):
        self.path = log_path(home)
        self.max_bytes = max_bytes

    def write(self, record: dict) -> None:
        append(self.path, {"ts": _now(), **record}, self.max_bytes)

    def turn(self, *, session_id="", turn_id="", platform="", conversation_id="", **_) -> None:
        self.write({"type": "turn", "session": session_id or "", "conversation": conversation_id or "",
                    "turn": turn_id or "", "platform": platform or ""})

    def access(self, root, *, tool_name="", args=None, status="", session_id="", turn_id="",
               conversation_id="", wiki="", **_) -> bool:
        """True when the call touched this wiki."""
        try:
            found = classify(tool_name, args, root)
        except Exception:
            return False
        if found is None:
            return False
        record = {"type": "access", "session": session_id or "", "conversation": conversation_id or "",
                  "turn": turn_id or "", "tool": tool_name, "kind": found[0],
                  "result": "ok" if status in ("ok", "", None) else "error"}
        if found[1] is not None:
            record["path"] = found[1]
        if wiki:
            record["wiki"] = wiki
        self.write(record)
        return True

    def switch(self, old: str, new: str) -> None:
        if old and new and old != new:
            self.write({"type": "switch", "session": new, "from": old})


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z"


def read(home: str | os.PathLike) -> list[dict] | None:
    """Records oldest first, None when there is no log. Broken lines are skipped."""
    return read_lines(log_path(home))


def read_lines(path: Path) -> list[dict] | None:
    files = [p for p in (path.with_name(path.name + ".1"), path) if p.exists()]
    if not files:
        return None
    records = []
    for file in files:
        for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def summarize(records: list[dict]) -> list[dict]:
    """Conversations oldest first. Sessions joined by a conversation id or by a switch are one."""
    parent: dict[str, str] = {}

    def find(key: str) -> str:
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def union(a: str, b: str) -> None:
        a, b = find(a), find(b)
        if a != b:
            parent[b] = a  # the earlier key stays the root

    for record in records:
        session = "s:" + str(record.get("session") or "")
        find(session)
        if record.get("type") == "switch":
            union("s:" + str(record.get("from") or ""), session)
        elif record.get("conversation"):
            union("c:" + str(record["conversation"]), session)

    talks: dict[str, dict] = {}
    for record in records:
        kind = record.get("type")
        if kind not in ("turn", "access"):
            continue
        session = str(record.get("session") or "")
        talk = talks.setdefault(find("s:" + session), {"conversation": "", "sessions": [], "turns": []})
        if session not in talk["sessions"]:
            talk["sessions"].append(session)
        if record.get("conversation") and not talk["conversation"]:
            talk["conversation"] = str(record["conversation"])
        turns = talk["turns"]
        turn_id = str(record.get("turn") or "")
        turn = None
        if kind == "access":
            same = [t for t in turns if t["session"] == session]
            turn = next((t for t in reversed(same) if turn_id and t["turn"] == turn_id), None)
            turn = turn or (same[-1] if same and not turn_id else None)
        if turn is None:
            turn = {"ts": record.get("ts", ""), "session": session, "turn": turn_id, "wiki": False,
                    "counts": {}, "pages": [], "accessed": []}
            turns.append(turn)
        if kind == "access":
            what = str(record.get("kind") or "")
            turn["wiki"] = True
            turn["counts"][what] = turn["counts"].get(what, 0) + 1
            path = record.get("path")
            if what == "read" and path and path not in turn["pages"]:
                turn["pages"].append(path)
            mark = path or what
            if mark not in turn["accessed"]:
                turn["accessed"].append(mark)

    result = []
    for talk in talks.values():
        pages = list(dict.fromkeys(p for t in talk["turns"] for p in t["pages"]))
        accessed = list(dict.fromkeys(a for t in talk["turns"] for a in t["accessed"]))
        result.append({
            "conversation": talk["conversation"] or talk["sessions"][0],
            "sessions": talk["sessions"],
            "started": talk["turns"][0]["ts"],
            "turns": len(talk["turns"]),
            "wiki_turns": sum(t["wiki"] for t in talk["turns"]),
            "pages_read": len(pages),
            "pages": pages,
            "accessed": accessed,
            "turn_list": talk["turns"],
        })
    return result
