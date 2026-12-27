"""Spec provider-lifecycle."""
import json
import subprocess
import sys

from support import ROOT, make_wiki, snapshot
from mesilov_llm_wiki import WikiProvider, register
from mesilov_llm_wiki import config as settings


class Ctx:
    def __init__(self):
        self.provider, self.hooks = None, {}

    def register_memory_provider(self, provider):
        self.provider = provider

    def register_hook(self, name, callback, **_):
        self.hooks[name] = callback


def _init(home, session="s1"):
    provider = WikiProvider()
    provider.initialize(session, hermes_home=str(home), platform="cli")
    return provider


def test_fixture_wiki_is_usable(wiki):
    assert settings.problem({"wiki_root": str(wiki)}) == ""


def test_register_gives_named_provider_and_hooks():
    ctx = Ctx()
    register(ctx)
    assert ctx.provider.name == "mesilov-llm-wiki"
    assert set(ctx.hooks) == {"pre_llm_call", "post_tool_call", "post_api_request", "on_session_end"}
    assert ctx.provider.get_tool_schemas() == []


def test_manifest_matches_provider_name_and_hooks():
    manifest = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "\nname: mesilov-llm-wiki\n" in "\n" + manifest
    assert "kind: exclusive" in manifest
    assert {"  - pre_llm_call", "  - post_tool_call"} <= set(manifest.splitlines())


def test_setup_wizard_asks_for_path_only(home, wiki):
    # Scenario: Мастер настройки
    provider = WikiProvider()
    schema = provider.get_config_schema()
    assert [f["key"] for f in schema if f.get("required")] == ["wiki_root"]
    assert not any(f.get("secret") or f.get("env_var") for f in schema)
    assert not any(word in f["key"] for f in schema for word in ("url", "token", "key", "repo"))
    provider.save_config({"wiki_root": str(wiki), "index_max_chars": "500", "usage_log": "false"}, str(home))
    stored = json.loads((home / "mesilov-llm-wiki.json").read_text(encoding="utf-8"))
    assert stored == {"wiki_root": str(wiki), "index_max_chars": 500, "usage_log": False}
    assert WikiProvider().is_available()


def test_profiles_use_their_own_checkouts(tmp_path):
    # Scenario: Разные профили
    blocks = []
    for name in ("a", "b"):
        home, wiki = tmp_path / f"home-{name}", make_wiki(tmp_path / f"wiki-{name}")
        home.mkdir()
        settings.save({"wiki_root": str(wiki)}, home)
        blocks.append((wiki, _init(home).system_prompt_block()))
    assert str(blocks[0][0]) in blocks[0][1] and str(blocks[1][0]) not in blocks[0][1]
    assert str(blocks[1][0]) in blocks[1][1]


def test_folder_without_git_is_unavailable(home, tmp_path):
    # Scenario: Папка не под git
    settings.save({"wiki_root": str(make_wiki(tmp_path / "plain", git=False))}, home)
    provider = WikiProvider()
    assert not provider.is_available()
    assert ".git" in provider.unavailable_reason()
    assert provider.system_prompt_block() == ""


def test_repository_without_knowledge_is_unavailable(home, tmp_path):
    # Scenario: Нет каталога знаний
    settings.save({"wiki_root": str(make_wiki(tmp_path / "empty", knowledge=False))}, home)
    provider = WikiProvider()
    assert not provider.is_available()
    assert "knowledge" in provider.unavailable_reason()


def test_unset_path_is_unavailable(home):
    provider = WikiProvider()
    assert not provider.is_available()
    assert "wiki_root" in provider.unavailable_reason()


def test_available_without_network_and_git(configured):
    # Scenarios: Сеть недоступна, Программы git нет. The plugin must not need either:
    # run it with an empty PATH and with sockets and subprocesses turned into errors.
    code = (
        "import socket, subprocess, os, sys\n"
        "def no(*a, **k): raise AssertionError('forbidden')\n"
        "socket.socket = subprocess.Popen = subprocess.run = os.system = no\n"
        f"sys.path.insert(0, {str(ROOT / 'tests')!r})\n"
        "import support\n"
        "from mesilov_llm_wiki import WikiProvider\n"
        "p = WikiProvider(); assert p.is_available()\n"
        f"p.initialize('s', hermes_home={str(configured)!r}); assert p.system_prompt_block()\n"
        "p.on_pre_llm_call(session_id='s', turn_id='t'); p.shutdown() if hasattr(p, 'shutdown') else None\n"
    )
    env = {"PATH": "", "HERMES_HOME": str(configured)}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_session_leaves_the_checkout_untouched(provider, wiki):
    # Scenarios: Сессия с чтением вики, Запись во встроенную память, Конец сессии
    before = snapshot(wiki)
    provider.system_prompt_block()
    provider.on_pre_llm_call(session_id="s1", turn_id="t1", platform="cli")
    provider.on_post_tool_call(tool_name="read_file", args={"path": str(wiki / "knowledge/api/limits.md")},
                               session_id="s1", turn_id="t1", status="ok")
    for hook, args in (("on_memory_write", ("add", "memory", "заметка")),
                       ("sync_turn", ("вопрос", "ответ")),
                       ("on_session_end", ([{"role": "user", "content": "x"}] * 40,)),
                       ("on_pre_compress", ([],)), ("shutdown", ())):
        if hasattr(provider, hook):
            getattr(provider, hook)(*args)
    assert snapshot(wiki) == before


def test_nothing_is_added_to_the_user_message(provider):
    # Scenario: Вопрос по теме вики
    assert provider.prefetch("Какие лимиты у API?", session_id="s1") == ""
    assert provider.on_pre_llm_call(session_id="s1", turn_id="t1", user_message="Какие лимиты?") is None


def test_backup_paths_name_the_wiki(provider, wiki):
    # Scenario: Путь к вики задан
    assert provider.backup_paths() == [str(wiki)]
    assert WikiProvider().backup_paths() == [str(wiki)]  # works without initialize()
