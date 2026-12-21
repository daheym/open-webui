"""Serving limits shared by the model catalog and automatic context compaction."""

from typing import Any


def token_limit(value: Any) -> int | None:
    if isinstance(value, str):
        value = value.strip()
        if not (value.isascii() and value.isdigit() and len(value) <= 16):
            return None
        value = int(value)
    return value if type(value) is int and 0 < value < 2**53 else None


def percentage(value: Any) -> int | None:
    number = token_limit(value)
    return number if number and number <= 100 else None


def provider_window(model: dict) -> int | None:
    # Keep in sync with providerLimit in contextWindow.ts. Generation limits like
    # max_tokens describe the reply, not the serving window.
    info = model.get('info')
    sources = (model.get('openai'), model, model.get('ollama'), info.get('meta') if isinstance(info, dict) else None)
    sources = [source for source in sources if isinstance(source, dict)]
    for source in sources:
        if served := token_limit(source.get('max_model_len')):
            return served
    for source in sources:
        window = token_limit(source.get('context_length')) or token_limit(source.get('context_window'))
        provider = source.get('top_provider')
        limit = token_limit(provider.get('context_length')) if isinstance(provider, dict) else None
        if window or limit:
            return min(window, limit) if window and limit else window or limit
    return None
