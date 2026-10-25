"""Fireworks chat client built around model uncertainty.

Every call:
  * is schema-constrained (response_format json_schema) and validated with Pydantic;
  * retries transport errors with backoff, retries truncation (finish_reason=length) with a larger
    output budget, and retries schema violations once with the validation error fed back;
  * is cached on disk by a hash of (model, messages, schema) so reruns are deterministic and free;
  * is recorded in a usage ledger for code/evaluation/usage_report.md.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, TypeVar

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from pydantic import BaseModel, ValidationError

from .config import CACHE_DIR, FIREWORKS_BASE_URL, MODEL_PREFIX, fireworks_api_key

T = TypeVar("T", bound=BaseModel)
MAX_ATTEMPTS = 3
RETRYABLE_STATUS = (429, 500, 502, 503, 504)


class LLMError(RuntimeError):
    """Raised when a call still fails after every retry; callers fall back deterministically."""


@dataclass
class UsageRecord:
    purpose: str
    model: str
    input_tokens: int
    output_tokens: int
    seconds: float
    cached: bool
    attempts: int


@dataclass
class UsageLedger:
    records: list[UsageRecord] = field(default_factory=list)

    def add(self, record: UsageRecord) -> None:
        self.records.append(record)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([asdict(r) for r in self.records], indent=1), encoding="utf-8")


LEDGER = UsageLedger()


class FireworksClient:
    def __init__(self, cache_dir: Path = CACHE_DIR / "llm", timeout: float = 180.0) -> None:
        self._client: OpenAI | None = None
        self._timeout = timeout
        self.cache_dir = cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def client(self) -> OpenAI:
        if self._client is None:
            self._client = OpenAI(api_key=fireworks_api_key(), base_url=FIREWORKS_BASE_URL,
                                  timeout=self._timeout, max_retries=0)
        return self._client

    def structured(self, *, model: str, messages: list[dict], schema: type[T], purpose: str,
                   max_tokens: int = 8000) -> T:
        """A JSON answer constrained to `schema`; a schema violation is retried with the error fed back."""
        schema_json = schema.model_json_schema()
        key = _cache_key([model, messages, schema_json])
        cached = self._read_cache(key, purpose, model)
        if cached is not None:
            return schema.model_validate_json(cached["content"])

        def accept(choice) -> _Outcome:
            content = choice.message.content or ""
            try:
                return _Outcome(schema.model_validate_json(content), {"content": content})
            except ValidationError as e:
                error = f"schema: {e.errors()[:3]}"
                return _Outcome(error=error, retry_messages=messages + [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": f"That JSON did not match the schema: {error}. Return corrected JSON only."}])

        response_format = {"type": "json_schema", "json_schema": {"name": schema.__name__, "schema": schema_json}}
        return self._complete(key=key, model=model, purpose=purpose, messages=messages, max_tokens=max_tokens,
                              accept=accept, response_format=response_format)

    def tool_step(self, *, model: str, messages: list[dict], tools: list[dict], purpose: str,
                  max_tokens: int = 4000) -> dict:
        """One turn of a tool-calling conversation. Returns the assistant message as a plain dict
        ({"content": ..., "tool_calls": [...]}) so it can be appended to the transcript and cached."""
        key = _cache_key([model, messages, tools, "tools"])
        cached = self._read_cache(key, purpose, model)
        if cached is not None:
            return cached["message"]

        def accept(choice) -> _Outcome:
            msg = choice.message
            message = {"role": "assistant", "content": msg.content or "",
                       "tool_calls": [{"id": tc.id, "type": "function",
                                       "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                      for tc in (msg.tool_calls or [])]}
            return _Outcome(message, {"message": message})

        return self._complete(key=key, model=model, purpose=purpose, messages=messages, max_tokens=max_tokens,
                              accept=accept, tools=tools, tool_choice="auto")

    # ------------------------------------------------------------------ shared machinery
    def _complete(self, *, key: str, model: str, purpose: str, messages: list[dict], max_tokens: int,
                  accept: Callable[[Any], "_Outcome"], **request: Any) -> Any:
        """The retry loop every call shares: transport errors and 429/5xx back off exponentially; truncation
        (finish_reason=length, failure mode F1) doubles the output budget; `accept` may ask for another try
        with a repaired conversation. Success is cached and recorded; exhaustion raises LLMError."""
        convo, budget, tin, tout, last_error = list(messages), max_tokens, 0, 0, ""
        start = time.monotonic()
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                resp = self.client.chat.completions.create(model=MODEL_PREFIX + model, messages=convo,
                                                           temperature=0, max_tokens=budget, **request)
            except (APIConnectionError, APITimeoutError) as e:
                last_error = f"transport: {e}"
                time.sleep(2 ** attempt)
                continue
            except APIStatusError as e:
                last_error = f"HTTP {e.status_code}: {str(e)[:200]}"
                if e.status_code in RETRYABLE_STATUS:
                    time.sleep(2 ** attempt * 2)
                    continue
                break
            tin += resp.usage.prompt_tokens if resp.usage else 0
            tout += resp.usage.completion_tokens if resp.usage else 0
            choice = resp.choices[0]
            if choice.finish_reason == "length":
                last_error, budget = "truncated", budget * 2
                continue
            outcome = accept(choice)
            if outcome.error is None:
                LEDGER.add(UsageRecord(purpose, model, tin, tout, time.monotonic() - start, False, attempt))
                self._write_cache(key, {**outcome.payload, "input_tokens": tin, "output_tokens": tout})
                return outcome.value
            last_error, convo = outcome.error, outcome.retry_messages or convo
        LEDGER.add(UsageRecord(purpose, model, tin, tout, time.monotonic() - start, False, MAX_ATTEMPTS))
        raise LLMError(f"{purpose} via {model} failed after {MAX_ATTEMPTS} attempts: {last_error}")

    def _read_cache(self, key: str, purpose: str, model: str) -> dict | None:
        cache_file = self.cache_dir / f"{key}.json"
        if not cache_file.exists():
            return None
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        LEDGER.add(UsageRecord(purpose, model, cached["input_tokens"], cached["output_tokens"], 0.0, True, 0))
        return cached

    def _write_cache(self, key: str, payload: dict) -> None:
        (self.cache_dir / f"{key}.json").write_text(json.dumps(payload), encoding="utf-8")


@dataclass
class _Outcome:
    """What `accept` decided about one model response."""
    value: Any = None
    payload: dict = field(default_factory=dict)     # what goes into the cache file
    error: str | None = None
    retry_messages: list[dict] | None = None


def _cache_key(parts: list) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
