"""Short, human-readable lines describing what a tool call does, derived from its input.

Each tool may declare `describe`, which receives validated arguments and returns one line
such as a path, query or command. Calls without one, or whose arguments no longer validate,
fall back to a compact rendering of their scalar arguments. Output handling is unaffected.
"""

import json
import re
import shlex
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import JsonValue

from solakit.sdk import ToolArguments

DESCRIBE_CHARACTERS = 160
_FALLBACK_FIELDS = 3
_FALLBACK_VALUE = 48
_UNPRINTABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff\s]+")

type Describe[A: ToolArguments] = Callable[[A], str]


def clip(text: str, limit: int = DESCRIBE_CHARACTERS) -> str:
    """Collapse whitespace and control characters onto one line, then bound its length."""
    line = _UNPRINTABLE.sub(" ", text).strip()
    return line if len(line) <= limit else f"{line[: limit - 1].rstrip()}…"


def quoted(text: str, limit: int = 80) -> str:
    return f"“{clip(text, limit)}”"


def first_line(text: str, limit: int = 80) -> str:
    return clip(next((line for line in text.splitlines() if line.strip()), ""), limit)


def directory(path: str) -> str:
    return path if path.endswith("/") else f"{path}/"


def command(argv: list[str], cwd: str | None = None) -> str:
    line = f"$ {shlex.join(argv)}"
    return f"{cwd} {line}" if cwd else line


def fallback(arguments: Mapping[str, JsonValue]) -> str:
    """Render a few scalar arguments as `key=value` for tools without a describer."""
    parts: list[str] = []
    for key, value in arguments.items():
        if len(parts) == _FALLBACK_FIELDS:
            break
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, str):
            if not value.strip():
                continue
            text = clip(value, _FALLBACK_VALUE)
            parts.append(f"{key}={json.dumps(text, ensure_ascii=False) if ' ' in text else text}")
        elif isinstance(value, (int, float)):
            parts.append(f"{key}={value}")
    return " ".join(parts)


def describe_call(
    arguments_type: type[ToolArguments],
    describe: Describe[Any] | None,
    arguments: Mapping[str, JsonValue],
) -> str:
    """Return a bounded description, or an empty string when there is nothing useful.

    A describer may return an empty string to show the tool name alone. Tools without one,
    and describers that fail on recorded arguments, fall back to scalar arguments.
    """
    if describe is not None:
        try:
            # Validate from JSON, as dispatch does, so strict models accept recorded input.
            text = describe(arguments_type.model_validate_json(json.dumps(arguments)))
            if isinstance(text, str):
                return clip(text)
        except Exception:
            # Describing is display-only; a failing describer never affects the call.
            pass
    return clip(fallback(arguments))
