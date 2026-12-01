"""Web search and page fetch integrations."""

from solakit.tools.integration import Integration, RegisteredTool
from solakit.tools.web.settings import (
    WebFetchSettings,
    WebSearchSettings,
    search_settings,
    unavailable_fetch,
    unavailable_search,
)


def search_tools() -> tuple[RegisteredTool, ...]:
    from solakit.tools.web.handlers import search_tools

    return search_tools()


def fetch_tools() -> tuple[RegisteredTool, ...]:
    from solakit.tools.web.handlers import fetch_tools

    return fetch_tools()


WEB_SEARCH = Integration[WebSearchSettings](
    tools=search_tools,
    explicit_names=frozenset(),
    request_verbs=frozenset(),
    worker_tools=frozenset({"web.search"}),
    settings_field="web_search",
    settings=lambda profile: search_settings(profile.web_search),
    unavailable_tools=unavailable_search,
    redacted_settings=("api_key_env",),
    # The section always exists; a changed credential only withdraws the tool.
    withdraws_settings=False,
)

WEB_FETCH = Integration[WebFetchSettings](
    tools=fetch_tools,
    explicit_names=frozenset(),
    request_verbs=frozenset(),
    worker_tools=frozenset({"web.fetch"}),
    settings_field="web_fetch",
    settings=lambda profile: profile.web_fetch,
    unavailable_tools=unavailable_fetch,
    redacted_settings=("api_token_env",),
)
