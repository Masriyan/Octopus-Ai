"""Retry policy for LLM provider calls (shared by the agent and sub-agents).

The OpenAI/Anthropic SDKs are created with ``max_retries=0`` so this is the one
place that retries: configurable (``provider_max_retries``), visible to the UI,
and interruptible by Stop. Only transient failures are retried.
"""
import asyncio
import logging
import random
import re
import time

logger = logging.getLogger("octopus.agent")

# Only transient failures are retried, and only before the provider produced any
# output (a retry after streamed text would show the user a duplicated answer).
RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
_RETRYABLE_NAMES = ("RateLimit", "Timeout", "Connection", "Overloaded",
                    "ServiceUnavailable", "InternalServer", "ServerError", "Transport")
_STATUS_IN_TEXT = re.compile(r"\b(408|409|425|429|500|502|503|504|529)\b")


def is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, asyncio.CancelledError):
        return False
    for attr in ("status_code", "status", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value in RETRYABLE_STATUS
    if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError)):
        return True
    if any(n in cls.__name__ for cls in type(exc).__mro__ for n in _RETRYABLE_NAMES):
        return True
    # Our own provider errors carry the HTTP status in the text (e.g. Ollama).
    return isinstance(exc, RuntimeError) and bool(_STATUS_IN_TEXT.search(str(exc)[:80]))


def retry_delay(exc: BaseException, attempt: int) -> float:
    """Exponential backoff with jitter; honours a short Retry-After."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    try:
        after = float(headers.get("retry-after")) if headers is not None else None
    except (TypeError, ValueError):
        after = None
    if after is not None and 0 <= after <= 30:
        return after
    return min(20.0, 2 ** attempt) + random.uniform(0, 0.5)



async def stream_with_retry(provider, *, retries: int, cancelled, **kwargs):
    """``provider.chat_stream`` with retries on transient errors.

    Yields provider chunks, plus ``{"type": "retry", ...}`` markers the agent
    turns into UI events."""
    attempt = 0
    while True:
        produced = False
        try:
            async for chunk in provider.chat_stream(**kwargs):
                produced = True
                yield chunk
            return
        except Exception as e:
            if produced or attempt >= retries or cancelled() or not is_retryable(e):
                raise
            attempt += 1
            delay = retry_delay(e, attempt)
            logger.warning("Provider error (%s); retry %d/%d in %.1fs",
                           type(e).__name__, attempt, retries, delay)
            yield {"type": "retry", "attempt": attempt, "max": retries,
                   "delay": round(delay, 1), "error": str(e)[:200]}
            deadline = time.monotonic() + delay
            while time.monotonic() < deadline:
                if cancelled():
                    return
                await asyncio.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
