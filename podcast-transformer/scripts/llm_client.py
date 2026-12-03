"""One LLM client for every pipeline step.

Every step sends a system + user prompt and expects a JSON object back. Two
backends, picked per call from the model name:

- **Ollama** (default) — local models and Ollama Cloud (`*-cloud`, `*:cloud`)
  through the daemon at `PODCAST_OLLAMA_URL`. Free.
- **OpenRouter** — a model written as `openrouter:<vendor>/<model>`, for
  example `openrouter:deepseek/deepseek-v4.1-flash-1017`. Needs
  `OPENROUTER_API_KEY` in the environment (`OPENROUTER_BASE_URL` is optional).
  OpenAI-compatible `/chat/completions` with `response_format: json_object`
  and reasoning switched off, because reasoning variants otherwise put their
  answer in a reasoning field and leave `content` empty.

There is deliberately no Anthropic backend. The pipeline is local/free first;
when a local model fails, change the model, not the vendor class.

Failure behaviour: transient errors (timeouts, connection resets, HTTP 429 and
5xx) are retried with backoff. An empty reply or a truncated reply
(`done_reason`/`finish_reason` == "length") raises `LLMError` so a caller
never writes half an answer to disk without knowing.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable, TypeVar

from pipeline_config import LLM_CONCURRENCY, OLLAMA_KEEP_ALIVE, OLLAMA_URL

OPENROUTER_PREFIX = "openrouter:"
OPENROUTER_DEFAULT_BASE = "https://openrouter.ai/api/v1"
# Thinking-capable models need headroom even with reasoning disabled; a
# smaller cap can return empty content.
OPENROUTER_MIN_MAX_TOKENS = 8000
RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}

T = TypeVar("T")
R = TypeVar("R")


class LLMError(RuntimeError):
    """A model call failed in a way the caller should see."""


def backend_for(model: str) -> str:
    return "openrouter" if model.startswith(OPENROUTER_PREFIX) else "ollama"


def is_local(model: str) -> bool:
    """True for a model that runs in the local Ollama daemon (not Ollama
    Cloud, not OpenRouter). Only these have a num_ctx we control."""
    return backend_for(model) == "ollama" and "cloud" not in model.rsplit(":", 1)[-1]


def describe(model: str) -> str:
    """Human label for log lines: which backend, and whether it costs money."""
    if backend_for(model) == "openrouter":
        return f"OpenRouter {model[len(OPENROUTER_PREFIX):]} (paid per token)"
    if is_local(model):
        return f"Ollama {model} (local)"
    return f"Ollama Cloud {model}"


def _post_json(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"content-type": "application/json", **headers},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _ollama(model: str, system: str, user: str, *, num_ctx: int, num_predict: int,
            temperature: float, timeout: float, think: bool | None) -> str:
    body: dict[str, Any] = {
        "model": model,
        "stream": False,
        "format": "json",
        # Keep the model resident between steps. Without this Ollama unloads
        # after its default idle window and the next step pays a cold load.
        "keep_alive": OLLAMA_KEEP_ALIVE,
        "options": {
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
        },
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if think is not None:
        # Reasoning-capable local models fill `thinking` and leave `content`
        # empty under format=json unless thinking is switched off.
        body["think"] = think
    payload = _post_json(OLLAMA_URL, body, {}, timeout)
    if payload.get("done_reason") == "length":
        raise LLMError(
            f"{model}: reply was cut off at num_predict={num_predict} or the prompt "
            f"overflowed num_ctx={num_ctx}. Use a model with a larger context "
            "(for example gemma4:31b-cloud)."
        )
    return (payload.get("message") or {}).get("content") or ""


def _openrouter(model: str, system: str, user: str, *, num_predict: int,
                temperature: float, timeout: float) -> str:
    api_key = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if not api_key:
        raise LLMError(
            f"{model} needs OPENROUTER_API_KEY in the environment. "
            "Export it, or pick an Ollama model."
        )
    base = (os.environ.get("OPENROUTER_BASE_URL") or OPENROUTER_DEFAULT_BASE).rstrip("/")
    body = {
        "model": model[len(OPENROUTER_PREFIX):],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max(num_predict, OPENROUTER_MIN_MAX_TOKENS),
        "response_format": {"type": "json_object"},
        "reasoning": {"enabled": False},
    }
    payload = _post_json(
        f"{base}/chat/completions",
        body,
        {"authorization": f"Bearer {api_key}", "x-title": "podcastify"},
        timeout,
    )
    if payload.get("error"):
        message = payload["error"].get("message") if isinstance(payload["error"], dict) else payload["error"]
        raise LLMError(f"{model}: OpenRouter error: {message}")
    choices = payload.get("choices") or []
    if not choices:
        raise LLMError(f"{model}: OpenRouter returned no choices")
    # Record spend before any failure below: a cut-off reply still costs.
    _record_usage(model, payload.get("usage") or {})
    if choices[0].get("finish_reason") == "length":
        raise LLMError(
            f"{model}: reply was cut off at max_tokens. A model that cannot "
            "switch reasoning off spends the budget thinking; use a "
            "non-reasoning model."
        )
    return (choices[0].get("message") or {}).get("content") or ""


def _record_usage(model: str, usage: dict[str, Any]) -> None:
    """Append token counts (and cost when the API reports it) to the usage
    log named by PODCAST_LLM_USAGE_LOG. extract_one points it at
    working/_llm_usage.jsonl so a run can report what it spent."""
    path = os.environ.get("PODCAST_LLM_USAGE_LOG")
    if not path or not usage:
        return
    row = {
        "model": model,
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "cost": usage.get("cost"),
    }
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
    except OSError:
        pass


_FENCE_RE = re.compile(r"\A```[a-zA-Z0-9_-]*[ \t]*\n(.*?)\n?```\s*\Z", re.DOTALL)


def strip_code_fence(content: str) -> str:
    """Reply text without a wrapping markdown code fence. Some hosted models
    (gemma4 on Ollama Cloud) wrap their JSON in ```json … ``` even under
    format=json, and `json.loads` then rejects an otherwise good reply."""
    content = content.strip()
    match = _FENCE_RE.match(content)
    return match.group(1).strip() if match else content


def chat_json(model: str, system: str, user: str, *, num_ctx: int = 8192,
              num_predict: int = 800, temperature: float = 0.3,
              timeout: float = 240, think: bool | None = False,
              retries: int = 2) -> str:
    """Return the model's reply text, which should be one JSON object.

    `think` defaults to False: every step wants a direct JSON answer.
    Thinking-capable local models (gemma4, qwen3.x) otherwise spend the
    whole output budget in a `thinking` field and return empty content.
    Pass None to leave the model's own default alone.

    Raises LLMError on an empty or truncated reply, or after `retries`
    transient failures.
    """
    last: Exception | None = None
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(min(2 ** attempt, 8))
        try:
            if backend_for(model) == "openrouter":
                content = _openrouter(model, system, user, num_predict=num_predict,
                                      temperature=temperature, timeout=timeout)
            else:
                content = _ollama(model, system, user, num_ctx=num_ctx,
                                  num_predict=num_predict, temperature=temperature,
                                  timeout=timeout, think=think)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            last = LLMError(f"{model}: HTTP {exc.code} {detail}")
            if exc.code not in RETRY_STATUS:
                raise last from exc
            continue
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = LLMError(f"{model}: {exc}")
            continue
        content = strip_code_fence(content)
        if content:
            return content
        last = LLMError(
            f"{model}: empty reply. A reasoning model that ignores the "
            "no-thinking switch does this; use a non-reasoning model."
        )
    assert last is not None
    raise last


def map_concurrent(fn: Callable[[T], R], items: Iterable[T], *,
                   workers: int | None = None) -> list[R | Exception]:
    """Run `fn` over `items` on a small thread pool, keeping input order.

    A failed item comes back as its exception, so one bad call cannot sink
    the whole step. The calls are HTTP-bound, so threads are enough. Local
    Ollama serves as many at once as OLLAMA_NUM_PARALLEL allows and queues
    the rest; cloud backends run them truly in parallel.
    """
    items = list(items)
    if not items:
        return []
    workers = max(1, min(workers or LLM_CONCURRENCY, len(items)))

    def guarded(item: T) -> R | Exception:
        try:
            return fn(item)
        except Exception as exc:  # noqa: BLE001 - returned to the caller by design
            return exc

    if workers == 1:
        return [guarded(item) for item in items]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(guarded, items))


def warm(models: Iterable[str], *, num_ctx_by_model: dict[str, int] | None = None) -> None:
    """Ask Ollama to load local models now, in the background of the cheap
    early steps, so the first real call does not pay the load. Cloud and
    OpenRouter models have nothing to load and are skipped. Never raises."""
    for model in dict.fromkeys(models):
        if not is_local(model):
            continue
        body = {"model": model, "messages": [], "keep_alive": OLLAMA_KEEP_ALIVE}
        num_ctx = (num_ctx_by_model or {}).get(model)
        if num_ctx:
            body["options"] = {"num_ctx": num_ctx}
        try:
            _post_json(OLLAMA_URL, body, {}, 120)
        except Exception as exc:  # noqa: BLE001 - warm-up is best effort
            print(f"  warm-up skipped for {model}: {exc}", file=sys.stderr)
