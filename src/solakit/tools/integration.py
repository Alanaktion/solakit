"""Internal declarations for built-in integrations. Trusted packs use solakit.sdk."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import JsonValue

from solakit.records import Origin
from solakit.sdk import Tool, ToolArguments, ToolResult

if TYPE_CHECKING:
    from solakit.config import EffectiveProfile, OperatorConfig


@dataclass(frozen=True)
class ReadContext:
    """Revalidate the active call and register credentials before use."""

    authority: Callable[[], EffectiveProfile]
    register_secret: Callable[[str], None]


@dataclass(frozen=True)
class ReadTool[A: ToolArguments]:
    name: str
    description: str
    arguments: type[A]
    handler: Callable[[ReadContext, A], Awaitable[ToolResult]]
    # Trim the redacted value in place until it fits the serialized receipt.
    trim: Callable[[JsonValue, Callable[[], bool]], None] | None = None
    consequential: ClassVar[bool] = False
    origins: frozenset[Origin] = frozenset(Origin)


type RegisteredTool = Tool[Any] | ReadTool[Any]


@dataclass(frozen=True)
class Integration[S]:
    tools: Callable[[], tuple[RegisteredTool, ...]]
    # These tools require an explicit name for the run loop's continuation heuristic.
    explicit_names: frozenset[str]
    request_verbs: frozenset[str]
    settings_field: str
    settings: Callable[[OperatorConfig | EffectiveProfile], S | None]
    unavailable_tools: Callable[[S | None, Origin], frozenset[str]]

    def admitted_settings(self, current: EffectiveProfile, admitted: EffectiveProfile) -> S | None:
        original = self.settings(admitted)
        return original if original == self.settings(current) else None
