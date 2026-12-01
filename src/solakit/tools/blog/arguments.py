"""Argument models for the blog and dream tools."""

from typing import Annotated

from pydantic import Field

from solakit.records import RecordID
from solakit.sdk import ToolArguments


class ContentPage(ToolArguments):
    limit: Annotated[int, Field(ge=1, le=100)] = 20
    offset: Annotated[int, Field(ge=0, le=2000)] = 0


class ContentTarget(ToolArguments):
    slug: Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=128)]


class DreamCreate(ToolArguments):
    body: Annotated[str, Field(min_length=1, max_length=48000)]
    date: Annotated[str, Field(min_length=1, max_length=64)] | None = None


class BlogCreate(ContentTarget, DreamCreate):
    title: Annotated[str, Field(min_length=1, max_length=256)]
    description: Annotated[str, Field(min_length=1, max_length=2000)]
    tags: Annotated[tuple[str, ...], Field(max_length=32)] = ()
    cover_path: Annotated[str, Field(min_length=1, max_length=4096)] | None = None
    cover_artifact_id: RecordID | None = None
    auto_publish: bool = False
