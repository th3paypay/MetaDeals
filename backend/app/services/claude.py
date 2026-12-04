"""Shared Anthropic client plumbing."""

import logging

import anthropic

from ..config import get_settings

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_client: anthropic.AsyncAnthropic | None = None
_fallbacks_supported = True


class ClaudeUnavailable(Exception):
    pass


def available() -> bool:
    return bool(get_settings().anthropic_api_key)


def client() -> anthropic.AsyncAnthropic:
    global _client
    if not available():
        raise ClaudeUnavailable("ANTHROPIC_API_KEY is not set")
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=get_settings().anthropic_api_key, max_retries=2, timeout=120)
    return _client


def fallback_kwargs() -> dict:
    """Server-side refusal fallback ("default" routing). Dropped automatically if the API rejects it."""
    if not (get_settings().claude_fallbacks and _fallbacks_supported):
        return {}
    return {"extra_headers": {"anthropic-beta": FALLBACK_BETA}, "extra_body": {"fallbacks": "default"}}


async def call_with_fallback(fn, **kwargs):
    global _fallbacks_supported
    try:
        return await fn(**kwargs, **fallback_kwargs())
    except anthropic.BadRequestError as e:
        if "fallback" in str(e).lower() and _fallbacks_supported:
            log.warning("Refusal fallbacks rejected by API; continuing without them: %s", e)
            _fallbacks_supported = False
            return await fn(**kwargs)
        raise


def check_refusal(response) -> str | None:
    if getattr(response, "stop_reason", None) == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None) if details else None
        return f"Claude declined the request (category: {category})"
    return None
