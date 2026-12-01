"""Markdown frontmatter and content dates for the blog's fixed collections."""

import json
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from solakit.records import ErrorCode
from solakit.sdk import ToolError


def content_date(value: str | date | None, timezone: str) -> datetime:
    zone = ZoneInfo(timezone)
    try:
        if value is None:
            return datetime.now(zone)
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime):
            value = datetime.combine(value, time())
        return value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)
    except ValueError, TypeError:
        raise ToolError(
            "Content date must be an ISO date or timestamp", ErrorCode.INVALID_INPUT
        ) from None


def frontmatter(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        raise ToolError("Content is missing YAML frontmatter", ErrorCode.INVALID_INPUT)
    for index, line in enumerate(lines[1:], 1):
        if line.rstrip() == "---":
            try:
                metadata = yaml.safe_load("".join(lines[1:index]))
                if not isinstance(metadata, dict) or any(
                    not isinstance(key, str) for key in metadata
                ):
                    raise ValueError
                json.dumps(metadata, default=str, allow_nan=False)
            except yaml.YAMLError, ValueError, TypeError, RecursionError:
                raise ToolError("Invalid YAML frontmatter", ErrorCode.INVALID_INPUT) from None
            return metadata, "".join(lines[index + 1 :])
    raise ToolError("Content is missing its frontmatter delimiter", ErrorCode.INVALID_INPUT)


def markdown(metadata: dict[str, Any], body: str) -> str:
    return "---\n" + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False) + "---\n" + body
