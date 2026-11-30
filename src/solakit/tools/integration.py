"""Internal declarations for built-in integrations. Trusted packs use solakit.sdk."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import JsonValue

from solakit.records import Origin, Record, ToolCall
from solakit.sdk import Tool, ToolArguments, ToolResult

if TYPE_CHECKING:
    from solakit.config import EffectiveProfile, OperatorConfig
    from solakit.storage.store import Store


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
    consequential: ClassVar[bool] = True


type RegisteredTool = Tool[Any] | ReadTool[Any] | EffectTool[Any, Any]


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


@dataclass(frozen=True)
class Integration[S]:
    tools: Callable[[], tuple[RegisteredTool, ...]]
    # These tools require an explicit name for the run loop's continuation heuristic.
    explicit_names: frozenset[str]
    request_verbs: frozenset[str]
    settings_field: str
    settings: Callable[[OperatorConfig | EffectiveProfile], S | None]
    unavailable_tools: Callable[[S | None, Origin], frozenset[str]]
    redacted_settings: tuple[str, ...] = ()
    # Clear the admitted settings section when current settings differ from admission.
    withdraws_settings: bool = True
    storage: IntegrationStorage | None = None

    def admitted_settings(self, current: EffectiveProfile, admitted: EffectiveProfile) -> S | None:
        original = self.settings(admitted)
        return original if original == self.settings(current) else None
