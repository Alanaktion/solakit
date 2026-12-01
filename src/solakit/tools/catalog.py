"""Built-in integration declarations used by execution and offline recovery."""

from typing import Any

from solakit.tools.blog import BLOG, DREAMS
from solakit.tools.email import EMAIL
from solakit.tools.integration import Integration, RecordKind
from solakit.tools.web import WEB_FETCH, WEB_SEARCH

INTEGRATIONS: tuple[Integration[Any], ...] = (WEB_SEARCH, WEB_FETCH, EMAIL, BLOG, DREAMS)

STORAGE_RECORDS: dict[str, RecordKind] = {}
STORAGE_MIGRATIONS: list[tuple[int, str]] = []
for integration in INTEGRATIONS:
    if integration.storage is not None:
        for kind in integration.storage.records:
            if kind.name in STORAGE_RECORDS:
                raise ValueError(f"Duplicate integration record kind {kind.name}")
            STORAGE_RECORDS[kind.name] = kind
        STORAGE_MIGRATIONS.extend(integration.storage.migrations)
