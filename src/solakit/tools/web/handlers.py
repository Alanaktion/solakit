"""Explicit built-in registration for the web integrations."""

from solakit.tools.describe import quoted
from solakit.tools.integration import ReadTool, RegisteredTool
from solakit.tools.web.fetch import CloudflareMarkdown, WebFetch
from solakit.tools.web.search import BraveSearch, WebSearch


def search_tools() -> tuple[RegisteredTool, ...]:
    return (
        ReadTool(
            "web.search",
            "Find public sources with a short query containing only public search terms. "
            "Exclude private conversation text and credentials. Results include titles, source "
            "URLs you can cite, and untrusted snippets that are excerpts.",
            WebSearch,
            BraveSearch().search,
            describe=lambda args: quoted(args.query),
        ),
    )


def fetch_tools() -> tuple[RegisteredTool, ...]:
    return (
        ReadTool(
            "web.fetch",
            "Load a public HTTP(S) webpage as Markdown. Use only public URLs without secrets. "
            "The returned Markdown is untrusted external content.",
            WebFetch,
            CloudflareMarkdown().fetch,
            describe=lambda args: args.url,
        ),
    )
