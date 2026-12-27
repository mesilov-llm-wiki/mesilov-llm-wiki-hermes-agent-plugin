"""Changes of a wiki made for one employee: worktree, commit under their name, push, merge request.

The plugin, not the model, decides who the author is and runs git. The main checkout is never touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import config as settings
from . import forge, secrets_scan, trace

try:
    import fcntl
except ImportError:  # Windows: one process is assumed
    fcntl = None

DIR = "mesilov-llm-wiki"
ALLOWED = ("raw/", "knowledge/")
HELD_SECONDS = 3600
MARKER = re.compile(r"^(?:<{7} |>{7} )", re.M)


class Refused(Exception):
    """A reason the model can pass on to the employee."""


class Changes:
    def __init__(self, home, config: dict, now=time.time, run=None):
        self.home, self.config, self.now = Path(home), config, now
        self.dir = self.home / DIR
        self._run = run or self._execute

    # -- processes --

    def _env(self, extra: dict | None = None) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        home = str(self.config.get("git_home") or "").strip()
        base = Path(home).expanduser() if home else self.home / "home"
        if base.is_dir():
            env["HOME"] = str(base)
            env.pop("XDG_CONFIG_HOME", None)
            env["PATH"] = f"{base / '.local' / 'bin'}{os.pathsep}{env.get('PATH', os.defpath)}"
        env.update(GIT_TERMINAL_PROMPT="0", GIT_EDITOR="true", LC_ALL="C.UTF-8", PYTHONDONTWRITEBYTECODE="1")
        return {**env, **(extra or {})}

    def _execute(self, args, extra=None, cwd=None, timeout=120):
        with trace.step(trace.command_name(args)) as step:
            result = self._start(args, extra, cwd, timeout)
            step["failed"] = result[0] != 0
            return result

    def _start(self, args, extra, cwd, timeout):
        env = self._env(extra)
        try:
            done = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, errors="replace", timeout=timeout)
        except FileNotFoundError:
            return 127, "", f"программа не найдена: {args[0]}"
        except subprocess.TimeoutExpired:
            return 124, "", f"{Path(args[0]).name} не ответил за {timeout} с"
        return done.returncode, done.stdout, done.stderr

    def _git(self, cwd, *args, check=True, timeout=120):
        # Hooks of the checkout are not ours to run; an fsmonitor or a pager must not start either.
        code, out, err = self._run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                                    "-c", "core.quotePath=false", *args], None, cwd, timeout)
        if check and code:
            raise Refused(f"git {args[0]}: {_short(err or out)}")
        return out if check else (code, out, err)

    # -- state --

    @contextmanager
    def _state(self):
        """Exclusive access to the list of changes; saved when the block ends, also after a refusal."""
        self.dir.mkdir(parents=True, exist_ok=True)
        lock = os.open(self.dir / "changes.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl:
                with trace.step("wiki.lock"):
                    fcntl.flock(lock, fcntl.LOCK_EX)
            path = self.dir / "changes.json"
            records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            try:
                yield records
            finally:
                temporary = path.with_suffix(".tmp")
                temporary.write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
                temporary.chmod(0o600)
                os.replace(temporary, path)
        finally:
            os.close(lock)

    # -- helpers --

    def _wiki(self, name: str) -> settings.Wiki:
        return next((w for w in settings.usable(self.config) if w.name == name and w.write), None) or _refuse(
            f"вики {name} недоступна для записи")

    def _pick(self, name, chat: str) -> settings.Wiki:
        offered = [w for w in settings.visible(settings.usable(self.config), chat) if w.write]
        if not offered:
            raise Refused("в этом чате нет вики для записи")
        if not name and len(offered) == 1:
            return offered[0]
        wiki = next((w for w in offered if w.name == name), None)
        names = "; ".join(f"{w.name} — {w.about or 'без описания'}" for w in offered)
        return wiki or _refuse(f"укажите wiki: {names}. Если неясно, куда относится факт, спросите сотрудника")

    def _base(self, root) -> tuple[str, bool]:
        """(main branch name, has a remote)."""
        if not self._git(root, "remote", check=False)[1].split():
            return self._git(root, "symbolic-ref", "--short", "HEAD").strip(), False
        code, out, _ = self._git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
        return (out.strip().removeprefix("origin/") if not code else "main"), True

    def _dirty(self, path) -> list[str]:
        out = self._git(path, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames")
        return [entry[3:] for entry in out.split("\0") if entry]

    def _merging(self, path) -> bool:
        return self._git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)[0] == 0

    def _forge(self, root) -> forge.GitLab | None:
        code, out, _ = self._git(root, "remote", "get-url", "origin", check=False)
        found = forge.project(out.strip()) if not code else None
        if not found or found.host == "github.com":
            return None
        return forge.GitLab(found, lambda args, extra: self._run(args, extra, str(root), 60))

    def _own_tip(self, record) -> None:
        head = self._git(record["path"], "rev-parse", "HEAD").strip()
        branch = self._git(record["path"], "rev-parse", "--abbrev-ref", "HEAD").strip()
        if head != record["tip"] or branch != record["branch"]:
            raise Refused(f"в ветке {record['branch']} есть коммит {head[:10]}, сделанный в обход плагина. "
                          "Запись остановлена, нужен администратор")

    def _held(self, record, session: str) -> None:
        if (record["session"] != session and self.now() - record["touched"] < HELD_SECONDS
                and self._dirty(record["path"])):
            raise Refused("у вас есть незаконченная правка в другом чате. Закончите её там")

    def _drop(self, records, record, root) -> None:
        """Removes the worktree and the local branch of a change whose commits are safe or absent."""
        self._git(root, "worktree", "remove", "--force", record["path"], check=False)
        self._git(root, "branch", "-D", record["branch"], check=False)
        records.remove(record)

    # -- operations --

    def begin(self, *, wiki, author: tuple[str, str], session: str, chat: str) -> dict:
        target = self._pick(wiki, chat)
        name, email = author
        with self._state() as records:
            self._refresh(records, email=email)
            mine = [r for r in records if r["wiki"] == target.name and r["email"] == email]
            record = next((r for r in mine if r["state"] == "open"), None)
            note = ""
            if record is None:
                record = next((r for r in mine if r.get("problem")), None)
                if record:
                    record["state"] = "open"
                    note = f"Прежний запрос {record.get('url', '')} не влит: {record['problem']}. Исправьте его здесь."
                    if "конфликт" in record["problem"]:
                        note += " Вызовите wiki_finish_change: он вольёт основную ветку и покажет конфликты."
            if record is None:
                record, note = self._create(target, name, email, mine)
                records.append(record)
            else:
                self._held(record, session)
                self._own_tip(record)
            record.update(session=session, touched=self.now())
            return {"wiki": target.name, "path": record["path"], "branch": record["branch"],
                    "author": f"{name} <{email}>", "uncommitted": self._dirty(record["path"]), "note": note}

    def _create(self, wiki, name, email, mine) -> tuple[dict, str]:
        base, remote = self._base(wiki.root)
        note, start = "", base
        if remote:
            code, _, err = self._git(wiki.root, "fetch", "--quiet", "origin", base, check=False)
            if code:
                note = f"Свежую основную ветку получить не удалось, основа могла устареть: {_short(err)}"
            start = f"origin/{base}"
        waiting = next((r for r in reversed(mine) if r["state"] in ("sent", "ready")), None)
        if waiting:
            start = waiting["branch"]
            note = (note + " Прежние правки ещё ждут слияния, новые идут отдельным запросом после них.").strip()
        local = re.sub(r"[^a-z0-9]+", "-", email.split("@")[0]).strip("-") or "user"
        stem = (f"hermes/{local}-{hashlib.sha256(email.encode()).hexdigest()[:6]}-"
                f"{time.strftime('%Y-%m-%d', time.gmtime(self.now()))}")
        branch, number = stem, 1
        while any(self._git(wiki.root, "show-ref", "--verify", "--quiet", ref, check=False)[0] == 0
                  for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}")):
            number += 1
            branch = f"{stem}-{number}"
        path = self.dir / "worktrees" / wiki.name / branch.removeprefix("hermes/")
        path.parent.mkdir(parents=True, exist_ok=True)
        code, out, err = self._git(wiki.root, "worktree", "add", "--quiet", "--no-track", "-b", branch, str(path),
                                   start, check=False, timeout=300)
        if code:
            self._git(wiki.root, "worktree", "remove", "--force", str(path), check=False)
            self._git(wiki.root, "worktree", "prune", check=False)
            self._git(wiki.root, "branch", "-D", branch, check=False)
            raise Refused(f"рабочее дерево не создано: {_short(err or out)}")
        tip = self._git(path, "rev-parse", "HEAD").strip()
        return {"wiki": wiki.name, "email": email, "name": name, "branch": branch, "path": str(path), "tip": tip,
                "start": tip, "state": "open", "pushed": False, "titles": [],
                "after": waiting["branch"] if waiting else ""}, note

    def _open(self, records, email, wiki) -> list[dict]:
        return [r for r in records if r["email"] == email and r["state"] == "open" and wiki in ("", None, r["wiki"])]

    def commit(self, *, wiki, message: str, author: tuple[str, str], session: str, chat: str, source: str) -> dict:
        message = " ".join(str(message or "").split())
        if not message:
            raise Refused("нужно короткое описание факта в message")
        if secrets_scan.kinds(message):
            raise Refused("в message похоже на секрет, уберите его")
        with self._state() as records:
            found = self._open(records, author[1], wiki)
            if len(found) != 1:
                raise Refused("сначала вызовите wiki_begin_change" if not found
                              else "открыты правки в нескольких вики, укажите wiki")
            record = found[0]
            target = self._pick(record["wiki"], chat)
            path = record["path"]
            self._held(record, session)
            self._own_tip(record)
            merging = self._merging(path)
            dirty = self._dirty(path)
            if not dirty and not merging:
                return {"committed": False, "wiki": record["wiki"], "note": "менять нечего", **self._push(record, target)}
            self._check(record, merging)
            self._git(path, "commit", "--quiet", "--no-verify", "--no-gpg-sign", f"--author={author[0]} <{author[1]}>",
                      "-m", message[:200], "-m", f"Передал: {author[0]} <{author[1]}>\nКанал: Hermes, {source}")
            record.update(tip=self._git(path, "rev-parse", "HEAD").strip(), session=session, touched=self.now(),
                          pushed=False, problem="")
            if not merging:
                record["titles"].append(message[:200])
            return {"committed": True, "wiki": record["wiki"], "commit": record["tip"][:10],
                    "facts": len(record["titles"]), **self._push(record, target)}

    def _check(self, record, merging: bool) -> None:
        path = record["path"]
        # Paths first: the wiki's own scripts run below and must be the reviewed ones.
        if merging:
            unmerged = self._git(path, "diff", "--name-only", "--diff-filter=U", "-z").split("\0")
            marked = [p for p in unmerged if p and (Path(path) / p).is_file()
                      and MARKER.search((Path(path) / p).read_text(encoding="utf-8", errors="replace"))]
            if marked:
                raise Refused("остались метки конфликта: " + ", ".join(marked))
        self._git(path, "add", "--all")
        against = ["HEAD", "MERGE_HEAD"] if merging else ["HEAD"]
        touched = set.intersection(*(set(filter(None, self._git(
            path, "diff", "--cached", "--no-renames", "--name-only", "-z", ref).split("\0"))) for ref in against))
        outside = sorted(p for p in touched if not p.startswith(ALLOWED))
        if outside:
            raise Refused("менять можно только raw/ и knowledge/. Верните файлы: " + ", ".join(outside[:10]))
        raw = self._git(path, "diff", "--cached", "--no-renames", "--raw", "-z", against[-1]).split("\0")
        if any(meta.split()[1] in ("120000", "160000") for meta in raw if meta.startswith(":")):
            raise Refused("ссылки на файлы и вложенные репозитории добавлять нельзя")
        added = self._git(path, "diff", "--cached", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color",
                          "--src-prefix=a/", "--dst-prefix=b/", "--unified=0", against[-1])
        with trace.step("wiki.check.secrets"):
            found = secrets_scan.scan(added)
        if found:
            raise Refused("похоже на секрет, уберите его: " + "; ".join(found[:10]))
        python = str(self.config.get("checks_python") or "").strip() or sys.executable
        tools = Path(path) / "bin" / "wiki"
        for tool, args in (("raw-lint", []), ("okf-lint", []), ("lint", ["--dry-run"])):
            if (tools / tool).is_file():
                code, out, err = self._run([python, str(tools / tool), *args], None, path, 300)
                if code:
                    raise Refused(f"проверка {tool} не прошла:\n{(out + err).strip()[-2500:]}")

    def _push(self, record, wiki) -> dict:
        if record["pushed"] or record["tip"] == record["start"]:
            return {"pushed": record["pushed"]}
        if not self._base(wiki.root)[1]:
            return {"pushed": False, "warning": "у вики нет удалённого репозитория, правка только на сервере"}
        code, out, err = self._git(record["path"], "push", "--quiet", "origin",
                                   f"HEAD:refs/heads/{record['branch']}", check=False)
        record["pushed"] = code == 0
        return {"pushed": True} if not code else {
            "pushed": False, "warning": f"ветка не отправлена, факт пока только на сервере: {_short(err or out)}"}

    def finish(self, *, wiki, author: tuple[str, str], session: str) -> list[dict]:
        with self._state() as records:
            self._refresh(records, email=author[1])
            found = self._open(records, author[1], wiki)
            if not found:
                raise Refused("незаконченных правок нет")
            results = []
            for record in found:
                try:
                    self._held(record, session)
                    results.append({"wiki": record["wiki"], **self._finish(records, record)})
                except Refused as reason:
                    results.append({"wiki": record["wiki"], "error": str(reason)})
            return results

    def _finish(self, records, record) -> dict:
        wiki = self._wiki(record["wiki"])
        path = record["path"]
        self._own_tip(record)
        if self._merging(path):
            raise Refused("слияние с основной веткой не закончено: исправьте конфликты и вызовите wiki_commit_change")
        dirty = self._dirty(path)
        if dirty:
            raise Refused("есть незакоммиченные файлы: " + ", ".join(dirty[:10]))
        if record["tip"] == record["start"]:
            self._drop(records, record, wiki.root)
            return {"done": True, "note": "правок не было"}
        base, remote = self._base(wiki.root)
        if not remote:
            record["state"] = "local"
            return {"done": True, "branch": record["branch"], "note": "удалённого репозитория нет, ветка локальная"}
        if any(r["branch"] == record["after"] and r["wiki"] == record["wiki"] for r in records if record["after"]):
            record["state"] = "ready"
            return {"done": True, "branch": record["branch"],
                    "note": "запрос откроется сам, когда вольются прежние правки"}
        self._merge_base(record, wiki, base)
        sent = self._push(record, wiki)
        if not sent["pushed"]:
            raise Refused(sent["warning"])
        client = self._forge(wiki.root)
        if client is None:
            record["state"] = "local"
            return {"done": True, "branch": record["branch"], "note": "ветка отправлена, запрос откройте вручную"}
        titles = record["titles"]
        title = titles[0] if len(titles) == 1 else f"{titles[0]} и ещё {len(titles) - 1}"
        body = (f"Факты передал: {record['name']}\n\n" + "\n".join(f"- {t}" for t in titles)
                + "\n\nПравки внесены через Hermes. Вливайте без squash: иначе потеряется автор.")
        try:
            request = client.open(record["branch"], base, title[:200], body)
        except forge.ForgeError as error:
            raise Refused(f"ветка {record['branch']} отправлена, но запрос не открыт: {_short(str(error))}") from error
        record.update(state="sent", problem="", **request)
        return {"done": True, "url": request["url"], "facts": len(titles),
                "note": "другие увидят факты после слияния и обновления копии"}

    def _merge_base(self, record, wiki, base) -> None:
        path = record["path"]
        self._git(wiki.root, "fetch", "--quiet", "origin", base)
        attributes = self.dir / "gitattributes"
        attributes.write_text("knowledge/log.md merge=union\n", encoding="utf-8")
        code, out, err = self._git(path, "-c", f"core.attributesFile={attributes}", "merge", "--quiet", "--no-edit",
                                   "--no-verify", "--no-gpg-sign", f"origin/{base}", check=False)
        if code:
            files = self._git(path, "diff", "--name-only", "--diff-filter=U").split()
            if not files:
                self._git(path, "merge", "--abort", check=False)
                raise Refused(f"основная ветка не влита: {_short(err or out)}")
            raise Refused("конфликт с основной веткой в файлах: " + ", ".join(files) + f". Они лежат в {path}. "
                          "Уточните у сотрудника, что верно, уберите метки конфликта и вызовите wiki_commit_change, "
                          "затем wiki_finish_change")
        head = self._git(path, "rev-parse", "HEAD").strip()
        if head != record["tip"]:
            record.update(tip=head, pushed=False)

    # -- background --

    def _refresh(self, records, email: str | None = None) -> None:
        """Learns the fate of sent requests. A failure of the forge changes nothing."""
        for record in [r for r in records if r["state"] == "sent" and email in (None, r["email"])]:
            try:
                wiki = self._wiki(record["wiki"])
                client = self._forge(wiki.root)
                found = client.state(record["number"]) if client else {"state": "open", "problem": ""}
            except (Refused, forge.ForgeError):
                continue
            if found["state"] == "merged":
                self._drop(records, record, wiki.root)
            elif found["state"] == "closed":
                record["problem"] = "запрос закрыт без слияния"
            else:
                record["problem"] = found["problem"]

    def tick(self) -> bool:
        """One background pass: silence timeout, requests waiting for an earlier one, merged requests.

        True when it tried to finish a change."""
        tried = False
        if not (self.dir / "changes.json").exists():
            return tried
        silence = max(1, float(self.config.get("finish_after_minutes") or 30)) * 60
        with self._state() as records:
            self._refresh(records)
            branches = {(r["wiki"], r["branch"]) for r in records}
            for record in list(records):
                idle = record["state"] == "open" and self.now() - record["touched"] >= silence
                freed = record["state"] == "ready" and (record["wiki"], record["after"]) not in branches
                if not idle and not freed or (idle and not record["titles"]):
                    continue
                tried = True
                try:
                    self._finish(records, record)
                except Refused as reason:
                    record.update(state="open", problem=str(reason), touched=self.now())
        return tried


def _short(text: str) -> str:
    """One line for the chat, without credentials an address may carry."""
    return re.sub(r"//[^@/\s]+@", "//", " ".join(text.split()))[:300]


def _refuse(reason: str):
    raise Refused(reason)
