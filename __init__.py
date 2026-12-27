"""mesilov-llm-wiki: a Hermes MemoryProvider for local llm-wiki checkouts."""

# Hermes imports this directory as a package. pytest also collects the repository root as a
# bare module (it has an __init__.py); then there is no package and nothing to import.
if __package__:
    from .provider import NAME, WikiProvider


def register(ctx) -> None:
    provider = WikiProvider()
    ctx.register_memory_provider(provider)
    provider.start_background()
    if hasattr(ctx, "register_hook"):
        ctx.register_hook("pre_llm_call", provider.on_pre_llm_call)
        ctx.register_hook("post_tool_call", provider.on_post_tool_call)
        ctx.register_hook("post_api_request", provider.on_post_api_request)
        ctx.register_hook("on_session_end", provider.on_turn_end)  # fires once per turn
