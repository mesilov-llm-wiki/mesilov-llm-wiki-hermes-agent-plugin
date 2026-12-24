"""mesilov-llm-wiki: a read-only Hermes MemoryProvider for a local llm-wiki checkout."""

# Hermes imports this directory as a package. pytest also collects the repository root as a
# bare module (it has an __init__.py); then there is no package and nothing to import.
if __package__:
    from .provider import NAME, WikiProvider


def register(ctx) -> None:
    provider = WikiProvider()
    ctx.register_memory_provider(provider)
    if hasattr(ctx, "register_hook"):
        ctx.register_hook("pre_llm_call", provider.on_pre_llm_call)
        ctx.register_hook("post_tool_call", provider.on_post_tool_call)
