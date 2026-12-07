"""Supported SDK v1 for trusted, explicitly configured Python tool packs."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from pydantic import JsonValue

from solakit.records import ErrorCode, Origin, SessionMode, Value

__all__ = [
    "SDK_VERSION",
    "ErrorCode",
    "Origin",
    "SessionMode",
    "ToolArguments",
    "ToolResult",
    "ToolError",
    "Files",
    "Services",
    "ToolContext",
    "Tool",
]

SDK_VERSION = 1


class ToolArguments(Value):
    """Strict object arguments: no coercion and no unknown fields."""


class ToolResult(Value):
    data: JsonValue = None


class ToolError(Exception):
    """Recoverable error; message must be safe to show to the model/operator."""

    def __init__(self, message: str, code: ErrorCode = ErrorCode.TOOL_FAILED) -> None:
        super().__init__(message)
        self.code = code


class Files(Protocol):
    def list_directory(self, path: str, *, limit: int = 100) -> JsonValue: ...

    def search_text(self, path: str, query: str, *, limit: int = 20) -> JsonValue: ...

    def glob_files(self, path: str, pattern: str, *, limit: int = 100) -> JsonValue: ...

    def grep_text(
        self,
        path: str,
        pattern: str,
        *,
        glob: str = "**/*",
        context: int = 2,
        limit: int = 20,
    ) -> JsonValue: ...

    def read_text(self, path: str) -> str: ...

    def write_text(
        self, path: str, content: str, *, overwrite: bool = False
    ) -> dict[str, JsonValue]: ...

    def append_text(self, path: str, content: str) -> dict[str, JsonValue]: ...

    def edit_text(self, path: str, old_text: str, new_text: str) -> dict[str, JsonValue]: ...

    def copy_file(self, source: str, destination: str) -> dict[str, JsonValue]: ...

    def rename_file(self, source: str, destination: str) -> dict[str, JsonValue]: ...

    def make_directory(self, path: str) -> dict[str, JsonValue]: ...

    def delete_file(self, path: str) -> dict[str, JsonValue]: ...


class Services(Protocol):
    async def generate_image(
        self,
        prompt: str,
        width: int | None,
        height: int | None,
        seed: int,
        workflow: str | None = None,
    ) -> JsonValue: ...

    def transcript_search(self, query: str, *, limit: int = 20) -> JsonValue: ...

    def status(self) -> JsonValue: ...

    async def recall(self, query: str) -> JsonValue: ...

    def remember(self, content: str) -> JsonValue: ...

    def jobs(self, action: str, arguments: dict[str, JsonValue]) -> JsonValue: ...


@dataclass(frozen=True)
class ToolContext:
    session_id: str
    run_id: str
    origin: Origin
    mode: SessionMode
    files: Files
    services: Services
    begin_effect: Callable[[tuple[str, ...]], None]
    confirm_effect: Callable[[], None]


@dataclass(frozen=True)
class Tool[A: ToolArguments]:
    name: str
    description: str
    arguments: type[A]
    handler: Callable[[ToolContext, A], Awaitable[ToolResult]]
    consequential: bool = False
    origins: frozenset[Origin] = frozenset(Origin)
    # One short line for operator views, such as a path, query or command, built from
    # validated arguments. Without it, views show a compact rendering of scalar arguments.
    describe: Callable[[A], str] | None = None
