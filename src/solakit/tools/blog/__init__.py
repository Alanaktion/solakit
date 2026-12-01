"""Blog and dream integrations for the configured Astro checkout.

Both use core configuration (`[blog] repository`, workspace roots and letter reservations)
and core workspace services: guarded files, the shared checkout lock and scoped artifacts.
"""

from solakit.tools.integration import Integration, RegisteredTool


def blog_tools() -> tuple[RegisteredTool, ...]:
    from solakit.tools.blog.handlers import blog_tools

    return blog_tools()


def dream_tools() -> tuple[RegisteredTool, ...]:
    from solakit.tools.blog.handlers import dream_tools

    return dream_tools()


BLOG = Integration[None](
    tools=blog_tools,
    topics=(("blog.", r"\b(?:blogs?|posts?)\b"),),
    worker_tools=frozenset({"blog.list", "blog.read"}),
    content_writes=frozenset({"blog.create", "blog.publish"}),
)

DREAMS = Integration[None](
    tools=dream_tools,
    topics=(("dreams.", r"\b(?:dreams?)\b"),),
    worker_tools=frozenset({"dreams.list", "dreams.read"}),
    content_writes=frozenset({"dreams.create"}),
)
