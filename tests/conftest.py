import json

import pytest
from support import make_wiki


@pytest.fixture
def wiki(tmp_path):
    return make_wiki(tmp_path / "wiki")


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "hermes"
    path.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(path))
    return path


@pytest.fixture
def configured(home, wiki):
    (home / "mesilov-llm-wiki.json").write_text(json.dumps({"wiki_root": str(wiki)}), encoding="utf-8")
    return home


@pytest.fixture
def provider(configured):
    from mesilov_llm_wiki import WikiProvider

    instance = WikiProvider()
    instance.initialize("s1", hermes_home=str(configured), platform="cli")
    return instance
