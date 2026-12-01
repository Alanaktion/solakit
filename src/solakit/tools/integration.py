"""Internal declarations for built-in integrations. Trusted packs use solakit.sdk."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import JsonValue

from solakit.records import Artifact, Origin, Record, ToolCall
from solakit.sdk import Tool, ToolArguments, ToolResult

if TYPE_CHECKING:
    from solakit.config import EffectiveProfile, OperatorConfig
    from solakit.storage.store import Store
    from solakit.tools.files import GuardedFiles


@dataclass(frozen=True)
class ReadContext:
    """Revalidate the active call and register credentials before use."""

    authority: Callable[[], EffectiveProfile]
    register_secret: Callable[[str], None]
    redact: Callable[[str], str]


@dataclass(frozen=True)
class ReadTool[A: ToolArguments]:
    name: str
    description: str
    arguments: type[A]
    handler: Callable[[ReadContext, A], Awaitable[ToolResult]]
    # Trim the redacted value in place until it fits the serialized receipt. Without it,
    # an oversized result is truncated and retained as an artifact like other tools.
    trim: Callable[[JsonValue, Callable[[], bool]], None] | None = None
    consequential: ClassVar[bool] = False
    origins: frozenset[Origin] = frozenset(Origin)
    describe: Callable[[A], str] | None = None


@dataclass(frozen=True)
class EffectContext(ReadContext):
    call: ToolCall
    check_effect: Callable[[], None]
    begin_effect: Callable[[], None]
    confirm_effect: Callable[[], None]
    clear_effect: Callable[[], None]
    advise_uncertain: Callable[[str], None]
    structured_result: Callable[[dict[str, JsonValue], str], ToolResult]


@dataclass(frozen=True)
class EffectTool[A: ToolArguments, R]:
    name: str
    description: str
    arguments: type[A]
    handler: Callable[[EffectContext, A, R], Awaitable[ToolResult]]
    repository: Callable[[Store], R]
    origins: frozenset[Origin]
    describe: Callable[[A], str] | None = None
    consequential: ClassVar[bool] = True


@dataclass(frozen=True)
class WorkspaceContext(ReadContext):
    """Core workspace services for integrations that edit granted checkouts.

    `files` applies root, protected-path and effect rules; `checkout_lock` serializes work on
    one checkout with core Git tools; `scoped_artifact` finds an artifact recorded in this
    call's session (or run, when ephemeral), and `read_artifact` loads it with integrity checks.
    """

    call: ToolCall
    files: GuardedFiles
    checkout_lock: Callable[[Path], asyncio.Lock]
    scoped_artifact: Callable[[str], Artifact | None]
    read_artifact: Callable[[Artifact], bytes]


@dataclass(frozen=True)
class WorkspaceTool[A: ToolArguments]:
    name: str
    description: str
    arguments: type[A]
    handler: Callable[[WorkspaceContext, A], Awaitable[ToolResult]]
    consequential: bool = False
    origins: frozenset[Origin] = frozenset(Origin)
    describe: Callable[[A], str] | None = None


type RegisteredTool = Tool[Any] | ReadTool[Any] | EffectTool[Any, Any] | WorkspaceTool[Any]


class IntegrationRecord(Record):
    """A durable record owned by a built-in integration."""


@dataclass(frozen=True)
class RecordKind:
    name: str
    model: type[IntegrationRecord]
    session_event: str | None
    searchable: bool


@dataclass(frozen=True)
class IntegrationStorage:
    records: tuple[RecordKind, ...]
    migrations: tuple[tuple[int, str], ...]


def _no_settings(profile: OperatorConfig | EffectiveProfile) -> None:
    return None


def _available(settings: object, origin: Origin) -> frozenset[str]:
    return frozenset()


@dataclass(frozen=True)
class Integration[S]:
    tools: Callable[[], tuple[RegisteredTool, ...]]
    # These tools require an explicit name for the run loop's continuation heuristic.
    explicit_names: frozenset[str] = frozenset()
    request_verbs: frozenset[str] = frozenset()
    # (name prefix, pattern): matching tools are requested only by name or a matching request.
    topics: tuple[tuple[str, str], ...] = ()
    # Nonconsequential tools a delegated worker may use.
    worker_tools: frozenset[str] = frozenset()
    # Tools that write the core blog checkout; withdrawn while letters reserve it.
    content_writes: frozenset[str] = frozenset()
    # Without a settings section, the integration uses core configuration only.
    settings_field: str | None = None
    settings: Callable[[OperatorConfig | EffectiveProfile], S | None] = _no_settings
    unavailable_tools: Callable[[S | None, Origin], frozenset[str]] = _available
    redacted_settings: tuple[str, ...] = ()
    # Clear the admitted settings section when current settings differ from admission.
    withdraws_settings: bool = True
    storage: IntegrationStorage | None = None

    def admitted_settings(self, current: EffectiveProfile, admitted: EffectiveProfile) -> S | None:
        original = self.settings(admitted)
        return original if original == self.settings(current) else None
