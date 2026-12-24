"""Shared test helpers: the plugin loaded as Hermes loads it, and a throwaway wiki."""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "mesilov_llm_wiki"
POLICY = "# Политика чтения wiki\n\nНачни с индекса. Укажи страницы, на которые опираешься.\n"


def _load_plugin():
    """Hermes imports the plugin directory as a package; do the same under a fixed name."""
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE]


_load_plugin()


def make_wiki(root: Path, *, git=True, knowledge=True, policy=POLICY, index="# Знания\n\n- [Лимиты](api/limits.md)\n"):
    root.mkdir(parents=True, exist_ok=True)
    if git:
        (root / ".git").mkdir()
    if knowledge:
        (root / "knowledge/api").mkdir(parents=True)
        (root / "knowledge/api/limits.md").write_text("# Лимиты\n", encoding="utf-8")
        if index is not None:
            (root / "knowledge/index.md").write_text(index, encoding="utf-8")
    if policy is not None:
        path = root / ".agents/skills/wiki-query/references/reading-policy.md"
        path.parent.mkdir(parents=True)
        path.write_text(policy, encoding="utf-8")
    return root


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None, p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*"))}
