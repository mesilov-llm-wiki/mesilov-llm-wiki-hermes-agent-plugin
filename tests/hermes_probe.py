"""Run by Hermes' own Python: drive the installed plugin through the real MemoryManager and hooks.

Expects HERMES_HOME to be a throwaway profile with the plugin in plugins/mesilov-llm-wiki, the
provider selected and `wiki_root` set. Prints one JSON object.
"""
import json
import os
import sys
from pathlib import Path

home = Path(os.environ["HERMES_HOME"])
wiki = json.loads((home / "mesilov-llm-wiki.json").read_text())["wiki_root"]

import hermes_cli  # noqa: E402
from agent.memory_manager import MemoryManager  # noqa: E402
from hermes_cli.lifecycle import has_hook, invoke_hook  # noqa: E402
from plugins.memory import load_memory_provider  # noqa: E402

report = {"hermes": getattr(hermes_cli, "__version__", "")}
provider = load_memory_provider("mesilov-llm-wiki")
report["loaded"] = provider is not None and provider.name == "mesilov-llm-wiki"
report["available"] = bool(provider.is_available())
manager = MemoryManager()
manager.add_provider(provider)
manager.initialize_all("probe-session", platform="cli")
report["prompt"] = manager.build_system_prompt()
report["prefetch"] = manager.prefetch_all("Какие лимиты?", session_id="probe-session")
report["tools"] = sorted(manager.get_all_tool_names())
report["has_hooks"] = [has_hook("pre_llm_call"), has_hook("post_tool_call")]
report["pre_llm_call"] = invoke_hook("pre_llm_call", session_id="probe-session", turn_id="turn-1",
                                     user_message="вопрос", platform="cli", conversation_history=[],
                                     is_first_turn=True, model="m", task_id="", parent_session_id="", sender_id="")
invoke_hook("post_tool_call", tool_name="read_file", args={"path": wiki + "/knowledge/index.md"}, result="{}",
            task_id="", session_id="probe-session", tool_call_id="c1", turn_id="turn-1", api_request_id="",
            conversation_id="probe-conversation", duration_ms=1, status="ok", error_type=None,
            error_message=None, middleware_trace=[])
manager.on_session_end([])
manager.shutdown_all()
log = home / "mesilov-llm-wiki/usage.jsonl"
report["log"] = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else None
json.dump(report, sys.stdout, ensure_ascii=False)
