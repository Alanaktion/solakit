"""Explicit built-in registration for the blog and dream integrations."""

from collections.abc import Callable

from solakit.records import ErrorCode
from solakit.sdk import ToolArguments, ToolError, ToolResult
from solakit.tools.blog.arguments import BlogCreate, ContentPage, ContentTarget, DreamCreate
from solakit.tools.blog.service import BlogService
from solakit.tools.describe import clip, first_line
from solakit.tools.images import MAX_IMAGE_BYTES
from solakit.tools.integration import RegisteredTool, WorkspaceContext, WorkspaceTool


def content_tool[A: ToolArguments](
    service: BlogService,
    name: str,
    description: str,
    arguments: type[A],
    *,
    consequential: bool = False,
    describe: Callable[[A], str] | None = None,
) -> WorkspaceTool[A]:
    async def handle(context: WorkspaceContext, args: A) -> ToolResult:
        root = context.authority().blog_repository
        if root is None:
            raise ToolError("Configure blog.repository before using blog or dream tools")
        cover = None
        if isinstance(args, BlogCreate) and args.cover_artifact_id is not None:
            reference = context.scoped_artifact(args.cover_artifact_id)
            if reference is None:
                raise ToolError(
                    "Cover artifact is outside this content scope", ErrorCode.TOOL_DENIED
                )
            if reference.media_type != "image/png" or reference.length > MAX_IMAGE_BYTES:
                raise ToolError("Cover must be a bounded generated PNG", ErrorCode.INVALID_INPUT)
            cover = context.read_artifact(reference)
        return ToolResult(
            data=await service.execute(
                name, args, context.files, context.checkout_lock(root), cover=cover
            )
        )

    return WorkspaceTool(name, description, arguments, handle, consequential, describe=describe)


def describe_page(args: ContentPage) -> str:
    return f"from #{args.offset + 1}" if args.offset else ""


def describe_target(args: ContentTarget) -> str:
    return args.slug


def describe_blog(args: BlogCreate) -> str:
    title = f"{clip(args.title, 100)} ({args.slug})"
    return f"{title} · publish" if args.auto_publish else title


def describe_dream(args: DreamCreate) -> str:
    line = first_line(args.body)
    return f"{clip(args.date, 40)} · {line}" if args.date else line


def blog_tools() -> tuple[RegisteredTool, ...]:
    service = BlogService()
    return (
        content_tool(
            service,
            "blog.list",
            "List blogs, including drafts, newest first.",
            ContentPage,
            describe=describe_page,
        ),
        content_tool(
            service,
            "blog.read",
            "Read a blog's metadata and Markdown body.",
            ContentTarget,
            describe=describe_target,
        ),
        content_tool(
            service,
            "blog.create",
            "Create a blog draft; auto_publish=true builds, commits pending content, and pushes.",
            BlogCreate,
            consequential=True,
            describe=describe_blog,
        ),
        content_tool(
            service,
            "blog.publish",
            "Publish this blog; commit pending content and push all pending commits to main.",
            ContentTarget,
            consequential=True,
            describe=describe_target,
        ),
    )


def dream_tools() -> tuple[RegisteredTool, ...]:
    service = BlogService()
    return (
        content_tool(
            service,
            "dreams.list",
            "List dream poems newest first.",
            ContentPage,
            describe=describe_page,
        ),
        content_tool(
            service,
            "dreams.read",
            "Read a dream poem's metadata and body.",
            ContentTarget,
            describe=describe_target,
        ),
        content_tool(
            service,
            "dreams.create",
            "Create a date-named poem (3–15 lines), then always build, commit, and push. "
            "No overwrite.",
            DreamCreate,
            consequential=True,
            describe=describe_dream,
        ),
    )
