"""The steps behind one answer, in the shape the admin test chat page already shows for its other bots."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

BAHT_PER_USD = 36  # The rate the test chat page uses for its own totals.
_steps: ContextVar[list[dict[str, Any]] | None] = ContextVar("answer_steps", default=None)


@contextmanager
def record_steps() -> Iterator[list[dict[str, Any]]]:
    """Collect the steps of the work done inside this block. Outside one, nothing is recorded."""
    steps: list[dict[str, Any]] = []
    token = _steps.set(steps)
    try:
        yield steps
    finally:
        _steps.reset(token)


def add_step(name: str, started: float, *, input: Any = None, output: Any = None, model: str = "",
             usage: dict[str, Any] | None = None) -> None:
    steps = _steps.get()
    if steps is None:
        return
    usage = usage or {}
    cost = usage.get("cost") or 0
    steps.append({"name": name, "model": model, "time_s": round(time.perf_counter() - started, 2),
                  "tokens_in": usage.get("prompt_tokens") or 0, "tokens_out": usage.get("completion_tokens") or 0,
                  "cost_usd": cost, "cost_thb": round(cost * BAHT_PER_USD, 4),
                  "input": _shorten(input), "output": _shorten(output)})


def add_ai_step(source: str, started: float, content: str | list[dict], reply: str | None, *, model: str,
                usage: dict[str, Any], error: Exception | None = None) -> None:
    if _steps.get() is None:
        return
    if isinstance(content, str):
        # Every prompt gives its data as "LABEL: value" lines, then any shop facts under SOURCE.
        rules_and_data, _, facts = content.partition("\nSOURCE:\n")
        shown = {label: _parsed(value) for label, found, value in
                 (line.partition(": ") for line in rules_and_data.split("\n")) if found and label.isupper()}
        if facts:
            shown["SOURCE"] = facts
    else:
        shown = {"attachments": len(content) - 1}
    parsed = _parsed((reply or "").removeprefix("```json").removesuffix("```"))
    output = {"error": type(error).__name__} if error else parsed if isinstance(parsed, dict) else {"text": parsed}
    add_step(source, started, input=shown, output=output, model=model, usage=usage)


def totals(steps: list[dict[str, Any]], started: float) -> dict[str, Any]:
    tokens_in, tokens_out = (sum(step[key] for step in steps) for key in ("tokens_in", "tokens_out"))
    return {"steps": steps, "elapsed": round(time.perf_counter() - started, 2),
            "usage": {"prompt": tokens_in, "output": tokens_out, "total": tokens_in + tokens_out},
            "cost": sum(step["cost_usd"] for step in steps),
            "model": next((step["model"] for step in reversed(steps) if step["model"]), None)}


def _parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def _shorten(value: Any, text_limit: int = 2000) -> Any:
    """The page saves the log with the chat, so long lists, and the texts in them, are cut."""
    if isinstance(value, str):
        return value if len(value) <= text_limit else value[:text_limit] + "…"
    if isinstance(value, list):
        rest = [f"… +{len(value) - 40}"] if len(value) > 40 else []
        return [_shorten(item, 150) for item in value[:40]] + rest
    if isinstance(value, dict):
        return {key: _shorten(item, text_limit) for key, item in value.items()}
    return value
