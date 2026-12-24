"""Task 4.1: the plugin under a real Hermes. Skipped unless a Hermes Python is found.

Set HERMES_PYTHON to the interpreter of a Hermes install (its venv's python).
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from support import ROOT, make_wiki, snapshot

MAC_APP = "/Applications/Hermes Agent.app/Contents/Resources/agent-payload/venv/bin/python"
PYTHON = os.environ.get("HERMES_PYTHON") or (MAC_APP if Path(MAC_APP).exists() else "")
FILES = ["plugin.yaml", "__init__.py", "provider.py", "config.py", "prompt.py", "usage.py", "cli.py"]

pytestmark = pytest.mark.skipif(not PYTHON, reason="Hermes не найден: задайте HERMES_PYTHON")


def test_provider_runs_under_the_real_memory_manager(tmp_path):
    home, wiki = tmp_path / "home", make_wiki(tmp_path / "wiki")
    plugin = home / "plugins/mesilov-llm-wiki"
    plugin.mkdir(parents=True)
    for name in FILES:
        shutil.copy(ROOT / name, plugin / name)
    (home / "config.yaml").write_text("memory:\n  provider: mesilov-llm-wiki\n")
    (home / "mesilov-llm-wiki.json").write_text(json.dumps({"wiki_root": str(wiki)}))
    before = snapshot(wiki)
    done = subprocess.run([PYTHON, str(ROOT / "tests/hermes_probe.py")], capture_output=True, text=True,
                          cwd=tmp_path, env={**os.environ, "HERMES_HOME": str(home)}, timeout=180)
    assert done.returncode == 0, done.stderr[-3000:]
    report = json.loads(done.stdout[done.stdout.index("{"):])
    assert report["loaded"] and report["available"]
    assert str(wiki / "knowledge") in report["prompt"] and "Политика чтения" in report["prompt"]
    assert report["prefetch"] == "" and report["tools"] == []
    assert report["has_hooks"] == [True, True]
    assert [r for r in report["pre_llm_call"] if r] == []  # nothing is injected into the turn
    kinds = [(r["type"], r.get("kind"), r.get("path")) for r in report["log"]]
    assert kinds == [("turn", None, None), ("access", "read", "knowledge/index.md")]
    assert report["log"][1]["conversation"] == "probe-conversation"
    assert snapshot(wiki) == before
