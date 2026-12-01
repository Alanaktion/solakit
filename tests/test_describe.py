"""Readable tool call descriptions derived from recorded input."""

from typing import Any

import pytest
from pydantic import JsonValue

from solakit.records import Origin, ToolCall, new_id
from solakit.sdk import Tool, ToolArguments, ToolContext, ToolResult
from solakit.tools.describe import DESCRIBE_CHARACTERS, clip, fallback
from solakit.tools.registry import Registry, RegistryError, load_registry


def call(name: str, arguments: dict[str, JsonValue]) -> ToolCall:
    return ToolCall(
        origin=Origin.INTERACTIVE,
        session_id=new_id(),
        run_id=new_id(),
        model_step_id=new_id(),
        provider_tool_call_id="call_1",
        name=name,
        arguments=arguments,
    )


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("files.list", {"path": "~/workspace/asdf"}, "~/workspace/asdf/"),
        ("files.list", {}, "./"),
        ("files.read", {"path": "notes/todo.md"}, "notes/todo.md"),
        ("files.search", {"path": "src", "query": "TODO"}, "“TODO” in src/"),
        ("files.glob", {"pattern": "**/*.py"}, "**/*.py in ./"),
        ("files.grep", {"path": "src", "pattern": "def \\w+"}, "/def \\w+/ in src/"),
        ("files.grep", {"pattern": "x", "glob": "*.md"}, "/x/ in ./*.md"),
        ("files.rename", {"source": "a.txt", "destination": "b.txt"}, "a.txt → b.txt"),
        (
            "shell.exec",
            {"argv": ["git", "-C", "repo", "status", "--short"]},
            "$ git -C repo status --short",
        ),
        ("shell.exec", {"argv": ["echo", "two words"], "cwd": "repo"}, "repo $ echo 'two words'"),
        ("git.diff", {"repository": "site", "path": "a.md"}, "site -- a.md"),
        (
            "git.publish",
            {"repository": "site", "paths": ["a", "b"], "message": "Fix typo\n\nBody"},
            "site · Fix typo (2 files)",
        ),
        ("letters.read", {"number": 7}, "#7"),
        ("letters.inbox", {}, "latest"),
        ("web.search", {"query": "solar   eclipse"}, "“solar eclipse”"),
        ("web.fetch", {"url": "https://example.com/a"}, "https://example.com/a"),
        ("email.search", {"query": "", "unread_only": True}, "recent mail · unread"),
        ("email.send", {"to": "a@example.com", "subject": "Hi", "body": "x"}, "a@example.com · Hi"),
        ("blog.read", {"slug": "first-post"}, "first-post"),
        ("blog.list", {}, ""),
        ("dreams.create", {"body": "\nmoon over water\nsecond"}, "moon over water"),
        ("jobs.pause_all", {"paused": True}, "pause all"),
        ("feeds.items", {"unread_only": True}, "unread"),
        ("runtime.status", {}, ""),
    ],
)
def test_builtin_tools_describe_their_input(
    name: str, arguments: dict[str, JsonValue], expected: str
) -> None:
    assert load_registry().describe(call(name, arguments)) == expected


def test_every_builtin_describes_or_falls_back() -> None:
    registry = load_registry()
    undescribed = {
        name
        for name, tool in registry.tools.items()
        if tool.describe is None and tool.arguments.model_fields
    }
    # Every built-in with arguments says what it is doing.
    assert undescribed == set()


def test_fallback_for_tools_without_describer_and_invalid_input() -> None:
    class Args(ToolArguments):
        server: str
        count: int = 1
        flag: bool = False

    async def handler(ctx: ToolContext, args: Args) -> ToolResult:
        return ToolResult()

    def broken(args: Args) -> str:
        raise RuntimeError("boom")

    registry = Registry(
        (
            Tool("plain", "Plain", Args, handler),
            Tool("broken", "Broken", Args, handler, describe=broken),
        )
    )
    arguments: dict[str, JsonValue] = {"server": "my server", "count": 3, "flag": True}
    assert registry.describe(call("plain", arguments)) == 'server="my server" count=3'
    assert registry.describe(call("broken", arguments)) == 'server="my server" count=3'
    # Recorded input that no longer validates still renders generically.
    assert load_registry().describe(call("files.list", {"path": 5})) == "path=5"
    assert registry.describe(call("retired.tool", {"q": "x"})) == "q=x"
    with pytest.raises(RegistryError, match="describe"):
        Registry((Tool("odd", "Odd", Args, handler, describe="x"),))  # type: ignore[arg-type]


def test_descriptions_are_single_bounded_lines() -> None:
    long: dict[str, Any] = {"argv": ["echo", "line\nbreak\x1b[31m", "z" * 500]}
    text = load_registry().describe(call("shell.exec", long))
    assert "\n" not in text and "\x1b" not in text
    assert len(text) == DESCRIBE_CHARACTERS and text.endswith("…")
    assert clip("a\u200b\tb") == "a b"
    assert fallback({"a": None, "b": "", "c": [1], "d": {"x": 1}}) == ""


def test_record_view_includes_description_for_tool_calls() -> None:
    from solakit.api.client import record_view

    record = call("files.write", {"path": "docs/big.md", "content": "x" * 70000})
    view = record_view(1, record, load_registry().describe)
    assert view["truncated"]
    assert view["describe"] == "docs/big.md"
    assert "describe" not in record_view(1, record)
