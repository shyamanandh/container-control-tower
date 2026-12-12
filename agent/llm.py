"""The LLM wrapper: Gemini through langchain-google-genai, with retry, backoff and throttling.

  * Retries 3 times (so up to 4 attempts) with exponential backoff on HTTP 429 and 5xx.
  * Throttle: at least GEMINI_MIN_SECONDS_BETWEEN_CALLS (default 4) between calls (free tier).
  * Any failure becomes LLMUnavailable (never a crash): the graph then routes to a human with the
    reason llm_unavailable. A missing key or model name is the same thing.
  * No temperature / top_p / top_k are set (newer Gemini models reject them).
  * The API key is read from the environment / .env only and is never printed or logged.
Unit tests use a fake object with the same `complete(system, user) -> str` method.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Protocol

RETRIES = 3
BACKOFF_SECONDS = 2.0  # waits 2, 4, 8 seconds between attempts
PLACEHOLDER_KEYS = {"", "your-key-here"}


class LLMUnavailable(Exception):
    """The model cannot be used right now (no key, rate limit, outage, bad answer)."""


class LLM(Protocol):
    def complete(self, system: str, user: str) -> str: ...


def status_of(exc: BaseException) -> int | None:
    """The HTTP-like status of an exception, if it carries one."""
    for attr in ("status_code", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int):
        return value
    text = str(exc)
    if re.search(r"RESOURCE_EXHAUSTED|rate.?limit|quota", text, re.IGNORECASE):
        return 429
    if re.search(r"\bUNAVAILABLE\b|\bINTERNAL\b|DEADLINE_EXCEEDED", text):
        return 503
    found = re.search(r"\b(429|5\d\d)\b", text)
    return int(found.group(1)) if found else None


def is_retryable(exc: BaseException) -> bool:
    status = status_of(exc)
    return status is not None and (status == 429 or 500 <= status <= 599)


class GeminiLLM:
    def __init__(
        self,
        model: str,
        api_key: str,
        min_gap: float = 4.0,
        call: Callable[[str, str], str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.model, self.min_gap = model, min_gap
        self._sleep, self._clock = sleep, clock
        self._last: float | None = None
        self._lock = threading.Lock()  # the API shares one client between worker threads
        self._call = call or self._gemini_call
        self._api_key = api_key

    def _gemini_call(self, system: str, user: str) -> str:
        from langchain_google_genai import ChatGoogleGenerativeAI  # imported late: heavy

        chat = ChatGoogleGenerativeAI(model=self.model, google_api_key=self._api_key)
        reply = chat.invoke([("system", system), ("human", user)])
        content = reply.content
        if isinstance(content, list):  # some models return a list of parts
            content = "".join(p if isinstance(p, str) else p.get("text", "") for p in content)
        return str(content)

    def _throttle(self) -> None:
        with self._lock:  # one caller at a time reserves the next call slot
            if self._last is not None:
                wait = self.min_gap - (self._clock() - self._last)
                if wait > 0:
                    self._sleep(wait)
            self._last = self._clock()

    def complete(self, system: str, user: str) -> str:
        last: BaseException | None = None
        for attempt in range(RETRIES + 1):
            self._throttle()
            try:
                return self._call(system, user)
            except Exception as exc:  # noqa: BLE001 - every failure must become LLMUnavailable
                last = exc
                if not is_retryable(exc) or attempt == RETRIES:
                    break
                self._sleep(BACKOFF_SECONDS * 2**attempt)
        status = status_of(last) if last else None
        raise LLMUnavailable(f"Gemini failed ({type(last).__name__}, status {status})")


class UnavailableLLM:
    """Stands in when there is no key or no model name: every call raises LLMUnavailable."""

    def __init__(self, reason: str):
        self.reason = reason

    def complete(self, system: str, user: str) -> str:
        raise LLMUnavailable(self.reason)


def get_llm(environ=None) -> LLM:
    """Build the real LLM from the environment (.env is loaded here). Never raises."""
    if environ is None:
        try:
            from dotenv import load_dotenv

            load_dotenv()
        except Exception:  # noqa: BLE001
            pass
        environ = os.environ
    key = (environ.get("GEMINI_API_KEY") or "").strip()
    model = (environ.get("GEMINI_MODEL") or "").strip()
    if key in PLACEHOLDER_KEYS:
        return UnavailableLLM("GEMINI_API_KEY is not set")
    if not model:
        return UnavailableLLM("GEMINI_MODEL is not set")
    try:
        gap = float(environ.get("GEMINI_MIN_SECONDS_BETWEEN_CALLS", "4"))
    except ValueError:
        gap = 4.0
    return GeminiLLM(model, key, min_gap=max(0.0, gap))


def parse_json(text: str) -> dict:
    """The first JSON object in the model's answer (it may be wrapped in a code fence)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise LLMUnavailable("the model did not return JSON")
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise LLMUnavailable("the model returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise LLMUnavailable("the model returned JSON that is not an object")
    return value


def complete_json(llm: LLM, system: str, user: str) -> dict:
    return parse_json(llm.complete(system, user))
