"""Built-in integration declarations used by execution and offline recovery."""

from solakit.tools.email import EMAIL
from solakit.tools.integration import RecordKind

INTEGRATIONS = (EMAIL,)

STORAGE_RECORDS: dict[str, RecordKind] = {}
STORAGE_MIGRATIONS: list[tuple[int, str]] = []
for integration in INTEGRATIONS:
    if integration.storage is not None:
        for kind in integration.storage.records:
            if kind.name in STORAGE_RECORDS:
                raise ValueError(f"Duplicate integration record kind {kind.name}")
            STORAGE_RECORDS[kind.name] = kind
        STORAGE_MIGRATIONS.extend(integration.storage.migrations)
