"""Web read configuration and grant constraints shared by admission and dispatch."""

from typing import Annotated

from pydantic import Field

from solakit.records import Origin, Value

EnvName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]


class WebSearchSettings(Value):
    api_key_env: EnvName | None = Field(default=None, repr=False)


class WebFetchSettings(Value):
    account_id: Annotated[str, Field(pattern=r"^[0-9a-fA-F]{32}$")]
    api_token_env: EnvName = Field(repr=False)


def search_settings(settings: WebSearchSettings) -> WebSearchSettings | None:
    # The table is always present; search is configured only once it names a credential.
    return settings if settings.api_key_env else None


def unavailable_search(settings: WebSearchSettings | None, origin: Origin) -> frozenset[str]:
    return frozenset() if settings else frozenset({"web.search"})


def unavailable_fetch(settings: WebFetchSettings | None, origin: Origin) -> frozenset[str]:
    return frozenset() if settings else frozenset({"web.fetch"})
