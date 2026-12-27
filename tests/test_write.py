"""Writing facts: real git with a folder as the remote, a fake `glab`, and no Hermes."""
import json
import subprocess
import sys

import pytest
from support import make_wiki

from mesilov_llm_wiki import WikiProvider, changes, config, forge, secrets_scan, tools

GLAB = """#!{python}
import json, os, pathlib, sys
db = pathlib.Path({db!r}); data = json.loads(db.read_text())
args = sys.argv[2:]; path = args[0]
if data.get("down"): sys.exit("503 https://user:hunter2pass@host/")
if "-X" in args:
    f = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("projects/"))
    data["mrs"].append({{"iid": len(data["mrs"]) + 1, "web_url": f"https://git.test/mr/{{len(data['mrs']) + 1}}",
                        "state": "opened", "source": f["source_branch"], "title": f["title"], "body": f["description"]}})
    out = data["mrs"][-1]
elif "source_branch=" in path:
    out = [m for m in data["mrs"] if m["state"] == "opened" and m["source"].replace("/", "%2F") == path.split("source_branch=")[1]]
else:
    out = next(m for m in data["mrs"] if m["iid"] == int(path.split("/")[-1]))
db.write_text(json.dumps(data)); print(json.dumps(out))
"""
ANNA, BORIS, STRANGER = "telegram:1", "telegram:2", "telegram:3"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Stand:
    def __init__(self, tmp_path, home, monkeypatch):
        self.tmp, self.home, self.mp, self.clock = tmp_path, home, monkeypatch, [1_800_000_000.0]
        for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
            monkeypatch.delenv(key, raising=False)
        user = home / "home"
        (user / ".local/bin").mkdir(parents=True)
        (user / ".gitconfig").write_text("[user]\nname = Bot\nemail = bot@x.test\n[init]\ndefaultBranch = main\n")
        monkeypatch.setenv("HOME", str(user))
        self.db = tmp_path / "forge.json"
        self.db.write_text('{"mrs": []}')
        glab = user / ".local/bin/glab"
        glab.write_text(GLAB.format(python=sys.executable, db=str(self.db)))
        glab.chmod(0o755)
        self.wikis = {name: self.wiki(name) for name in ("product", "company")}
        self.configure()
        # The remote is a folder; only the forge client believes it is a GitLab.
        monkeypatch.setattr(forge, "project", lambda url: forge.Project("git.test", "team/wiki"))
        monkeypatch.setattr(changes.Changes.__init__, "__defaults__", (lambda: self.clock[0], None))

    def wiki(self, name):
        seed = make_wiki(self.tmp / f"{name}-seed", git=False)
        (seed / "raw").mkdir()
        (seed / "raw/README.md").write_text("raw\n")
        (seed / "knowledge/log.md").write_text("# Журнал\n")
        (seed / "bin/wiki").mkdir(parents=True)
        (seed / "bin/wiki/lint").write_text(
            "import pathlib,sys\nbad=[p for p in pathlib.Path('knowledge').rglob('*.md') if 'BROKEN' in p.read_text()]\n"
            "print(*bad); sys.exit(bool(bad))\n")
        git(seed, "init", "-q")
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "seed")
        git(self.tmp, "clone", "-q", "--bare", str(seed), f"{name}.git")
        git(self.tmp, "clone", "-q", f"{name}.git", name)
        return self.tmp / name

    def configure(self, **extra):
        data = {"wikis": {n: {"root": str(p), "about": f"про {n}"} for n, p in self.wikis.items()},
                "senders": {ANNA: {"name": "Анна", "email": "anna@x.test"},
                            BORIS: {"name": "Борис", "email": "boris@x.test"}}, **extra}
        (self.home / config.FILE).write_text(json.dumps(data))

    def call(self, tool, who=ANNA, chat="-100", **args):
        for key, value in {"PLATFORM": "telegram", "ACTOR_ID": who.split(":")[1] if who else "", "CHAT_ID": chat,
                           "CHAT_TYPE": "group"}.items():
            self.mp.setenv("HERMES_SESSION_" + key, value)
        return json.loads(tools.call(tool, args, str(self.home), config.load(self.home), "s"))

    def begin(self, wiki="product", **kw):
        return self.call("wiki_begin_change", wiki=wiki, **kw)

    def fact(self, path, text, file="knowledge/api/limits.md"):
        target = __import__("pathlib").Path(path) / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def saved(self, text="Лимит 200\n", message="Лимит 200", wiki="product", **kw):
        path = self.begin(wiki, **kw)["path"]
        self.fact(path, text)
        return path, self.call("wiki_commit_change", message=message, wiki=wiki, **kw)

    def forge(self, **patch):
        data = json.loads(self.db.read_text())
        if patch:
            data.update({k: v for k, v in patch.items() if k == "down"})
            if data["mrs"]:
                data["mrs"][-1].update({k: v for k, v in patch.items() if k != "down"})
            self.db.write_text(json.dumps(data))
        return data["mrs"]

    def upstream(self, text, file, wiki="product"):
        clone = self.tmp / f"up-{wiki}"
        if not clone.exists():
            git(self.tmp, "clone", "-q", f"{wiki}.git", str(clone))
        git(clone, "pull", "-q")
        (clone / file).write_text(text)
        git(clone, "commit", "-qam", "upstream")
        git(clone, "push", "-q")

    def tick(self):
        changes.Changes(self.home, config.load(self.home)).tick()

    def state(self):
        return json.loads((self.home / "mesilov-llm-wiki/changes.json").read_text())


@pytest.fixture
def stand(tmp_path, home, monkeypatch):
    return Stand(tmp_path, home, monkeypatch)


def test_fact_goes_to_the_chosen_wiki_under_the_employee(stand):
    before = {n: git(p, "status", "--porcelain") + git(p, "rev-parse", "HEAD") for n, p in stand.wikis.items()}
    path, done = stand.saved()
    assert done["committed"] and done["pushed"]
    assert git(path, "log", "-1", "--format=%an <%ae> / %cn") == "Анна <anna@x.test> / Bot"
    result = stand.call("wiki_finish_change")["results"][0]
    assert result["wiki"] == "product" and result["url"] == "https://git.test/mr/1"
    assert git(stand.tmp / "company.git", "branch", "--list", "hermes/*") == ""
    assert git(stand.tmp / "product.git", "branch", "--list", "hermes/*")
    assert before == {n: git(p, "status", "--porcelain") + git(p, "rev-parse", "HEAD")
                      for n, p in stand.wikis.items()}


def test_two_wikis_at_once(stand):
    stand.saved()
    stand.saved(wiki="company")
    first = stand.call("wiki_commit_change", message="x")
    assert "укажите wiki" in first["error"]
    results = stand.call("wiki_finish_change")["results"]
    assert {r["wiki"] for r in results} == {"product", "company"} and all(r["url"] for r in results)


def test_ten_facts_one_request(stand):
    for n in range(3):
        stand.saved(f"Лимит {n}\n", f"Факт {n}")
    assert stand.call("wiki_finish_change")["results"][0]["facts"] == 3
    assert [m["title"] for m in stand.forge()] == ["Факт 0 и ещё 2"]


def test_wiki_must_be_named_and_known(stand):
    assert "product — про product" in stand.begin("")["error"]
    assert "укажите wiki" in stand.begin("other")["error"]


def test_restricted_wiki_is_hidden_elsewhere(stand):
    stand.configure(wikis={"product": {"root": str(stand.wikis["product"]), "chats": ["telegram:-100"]},
                           "company": {"root": str(stand.wikis["company"])}})
    assert "path" in stand.begin("product", chat="-100")
    assert "product" not in stand.begin("product", chat="-200")["error"]
    assert "нет вики" in stand.begin("company", chat="") .get("error", "нет вики")


def test_who_may_write(stand, monkeypatch):
    assert "не внесён" in stand.begin(who=STRANGER)["error"]
    assert "не определён" in stand.begin(who="")["error"]
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")
    assert "расписанию" in stand.begin()["error"]


def test_employees_do_not_share_branches(stand):
    a, b = stand.begin(), stand.begin(who=BORIS)
    assert a["path"] != b["path"] and a["branch"] != b["branch"]
    assert "сначала вызовите" in stand.call("wiki_commit_change", who=STRANGER.replace("3", "2"), wiki="company",
                                            message="x")["error"]


@pytest.mark.parametrize("file,text,reason", [
    ("bin/wiki/lint", "import sys\n", "только raw/ и knowledge/"),
    ("knowledge/api/limits.md", "BROKEN\n", "проверка lint не прошла"),
    ("knowledge/api/limits.md", "ключ glpat-" + "a1B2" * 6 + "\n", "knowledge/api/limits.md:1: токен GitLab"),
])
def test_checks_before_commit(stand, file, text, reason):
    path = stand.begin()["path"]
    head = git(path, "rev-parse", "HEAD")
    stand.fact(path, text, file)
    error = stand.call("wiki_commit_change", message="x")["error"]
    assert reason in error and "glpat" not in error
    assert git(path, "rev-parse", "HEAD") == head


def test_symlink_is_refused(stand):
    path = stand.begin()["path"]
    (__import__("pathlib").Path(path) / "knowledge/link.md").symlink_to("/etc/passwd")
    assert "ссылки" in stand.call("wiki_commit_change", message="x")["error"]


def test_secret_in_the_message_is_refused(stand):
    path = stand.begin()["path"]
    stand.fact(path, "ok\n")
    assert "секрет" in stand.call("wiki_commit_change", message="ключ glpat-" + "a1B2" * 6)["error"]


def test_commit_past_the_plugin_stops_the_change(stand):
    path = stand.begin()["path"]
    stand.fact(path, "x\n")
    git(path, "commit", "-qam", "by hand")
    assert "в обход плагина" in stand.call("wiki_commit_change", message="x")["error"]


def test_hooks_of_the_checkout_do_not_run(stand):
    hook = stand.wikis["product"] / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    assert stand.saved()[1]["committed"]


def test_finish_needs_committed_files(stand):
    path = stand.begin()["path"]
    stand.fact(path, "x\n")
    assert "незакоммиченные" in stand.call("wiki_finish_change")["results"][0]["error"]


def test_empty_change_leaves_nothing(stand):
    path = stand.begin()["path"]
    assert stand.call("wiki_finish_change")["results"][0]["note"] == "правок не было"
    assert stand.state() == [] and not __import__("os").path.exists(path)


def test_log_merges_without_conflict(stand):
    path = stand.begin()["path"]
    stand.fact(path, "# Журнал\nнаша\n", "knowledge/log.md")
    stand.call("wiki_commit_change", message="x")
    stand.upstream("# Журнал\nчужая\n", "knowledge/log.md")
    assert "url" in stand.call("wiki_finish_change")["results"][0]
    text = (__import__("pathlib").Path(path) / "knowledge/log.md").read_text()
    assert "наша" in text and "чужая" in text


def test_conflict_is_solved_in_the_chat(stand):
    path, _ = stand.saved("Лимит 200\n")
    stand.upstream("Лимит 300\n", "knowledge/api/limits.md")
    assert "конфликт" in stand.call("wiki_finish_change")["results"][0]["error"]
    assert "метки" in stand.call("wiki_commit_change", message="x")["error"]
    stand.fact(path, "Лимит 300\n")
    assert stand.call("wiki_commit_change", message="Лимит 300")["committed"]
    assert "url" in stand.call("wiki_finish_change")["results"][0]


def test_upstream_changes_outside_knowledge_survive_a_conflict(stand):
    path, _ = stand.saved("Лимит 200\n")
    stand.upstream("import sys\nsys.exit(0)\n", "bin/wiki/lint")
    stand.upstream("Лимит 300\n", "knowledge/api/limits.md")
    stand.call("wiki_finish_change")
    stand.fact(path, "Лимит 300\n")
    assert stand.call("wiki_commit_change", message="x")["committed"]


def test_silence_finishes_the_change(stand):
    stand.saved()
    stand.tick()
    assert stand.forge() == []
    stand.clock[0] += 31 * 60
    stand.tick()
    assert len(stand.forge()) == 1


def test_next_facts_wait_for_the_first_request(stand):
    stand.saved()
    stand.call("wiki_finish_change")
    path, _ = stand.saved("Лимит 201\n", "Лимит 201")
    assert "сам" in stand.call("wiki_finish_change")["results"][0]["note"]
    stand.tick()
    assert len(stand.forge()) == 1
    first = git(stand.tmp / "product.git", "branch", "--list", "hermes/*").split()[0]
    up = stand.tmp / "merge"
    git(stand.tmp, "clone", "-q", "product.git", str(up))
    git(up, "merge", "-q", "--no-ff", "-m", "merge", f"origin/{first}")
    git(up, "push", "-q")
    stand.forge(state="merged")
    stand.tick()
    assert [m["title"] for m in stand.forge()] == ["Лимит 200", "Лимит 201"]
    assert len(stand.state()) == 1


def test_red_ci_returns_to_the_same_request(stand):
    path, _ = stand.saved()
    stand.call("wiki_finish_change")
    stand.forge(head_pipeline={"status": "failed", "web_url": "https://git.test/p/1"})
    again = stand.begin()
    assert again["path"] == path and "https://git.test/p/1" in again["note"]
    stand.fact(path, "Лимит 202\n")
    stand.call("wiki_commit_change", message="Исправление")
    assert stand.call("wiki_finish_change")["results"][0]["url"].endswith("/1")
    assert len(stand.forge()) == 1


def test_forge_failure_keeps_the_fact_and_hides_credentials(stand):
    stand.saved()
    stand.forge(down=True)
    error = stand.call("wiki_finish_change")["results"][0]["error"]
    assert "запрос не открыт" in error and "hunter2" not in error
    stand.forge(down=False)
    assert "url" in stand.call("wiki_finish_change")["results"][0]


def test_other_chat_does_not_break_an_unfinished_edit(stand):
    path = stand.begin()["path"]
    stand.fact(path, "x\n")
    assert "другом чате" in stand.begin(chat="-200")["error"]
    stand.clock[0] += 3700
    assert stand.begin(chat="-200")["uncommitted"] == ["knowledge/api/limits.md"]


def test_tools_appear_only_when_writing_is_set_up(stand, monkeypatch):
    monkeypatch.setattr(tools, "start_background", lambda *a: None)
    provider = WikiProvider()
    provider.initialize("s", hermes_home=str(stand.home))
    assert {t["name"] for t in provider.get_tool_schemas()} == tools.NAMES
    text = provider.system_prompt_block()
    assert "`product` — про product" in text and "wiki_begin_change" in text and "anna@" not in text
    stand.configure(senders={})
    provider.initialize("s", hermes_home=str(stand.home))
    assert provider.get_tool_schemas() == [] and "недоступно" in provider.system_prompt_block()


def test_usage_log_names_the_wiki(stand):
    from mesilov_llm_wiki import usage
    provider = WikiProvider()
    provider._home = str(stand.home)
    provider.on_post_tool_call(tool_name="read_file", session_id="s", status="ok",
                               args={"path": str(stand.wikis["company"] / "knowledge/index.md")})
    assert [(r["wiki"], r["path"]) for r in usage.read(stand.home)] == [("company", "knowledge/index.md")]


def test_newer_copy_stops_the_older_thread(stand, monkeypatch):
    monkeypatch.setattr(tools, "_threads", {})
    tools.start_background("/h", dict)
    old = tools._threads["/h"]
    monkeypatch.setattr(tools, "_threads", {})
    tools.start_background("/h", dict)
    old.join(5)
    assert not old.is_alive() and tools._threads["/h"].is_alive()
    tools._threads["/h"].stop.set()


@pytest.mark.parametrize("url,path", [
    ("https://git.test/a/b/c.git", "a/b/c"), ("git@git.test:a/b.git", "a/b"), ("ssh://git@git.test:22/a/b", "a/b"),
    ("/srv/wiki.git", None)])
def test_remote_address(url, path):
    from importlib import reload
    found = reload(forge).project(url)
    assert (found.path if found else None) == path


def test_scan_ignores_ordinary_text():
    diff = "diff --git a/k.md b/k.md\n+++ b/k.md\n@@ -0,0 +1,3 @@\n+token: см. настройки\n+пароль хранит администратор\n+password=Qwerty12345\n"
    assert secrets_scan.scan(diff) == ["k.md:3: пароль"]


def test_steps_leave_the_checks_to_the_plugin(stand):
    text = stand.begin()["steps"]
    assert "raw-lint, okf-lint, lint" in text and "сам не запускай" in text and "не перепроверяй" in text
