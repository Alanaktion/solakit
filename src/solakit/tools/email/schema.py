"""Durable email state, loaded independently of operator grants."""

from typing import Annotated, Literal

from pydantic import Field

from solakit.records import RecordID
from solakit.tools.integration import IntegrationRecord, IntegrationStorage, RecordKind


class EmailSend(IntegrationRecord):
    run_id: RecordID
    tool_call_id: RecordID
    message_id: Annotated[str, Field(pattern=r"^<[0-9a-f]{32}@[a-z0-9.-]+>$")]
    request_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    outcome: Literal["pending", "accepted", "not_accepted"] = "pending"
    smtp_code: Annotated[int, Field(ge=200, le=599)] | None = None
    operator_evidence: Annotated[str, Field(min_length=1, max_length=512, pattern=r"\S")] | None = (
        None
    )


INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS email_message_ids ON entities(json_extract(body,'$.message_id'))
 WHERE kind='email_send';
CREATE UNIQUE INDEX IF NOT EXISTS email_pending ON entities(json_extract(body,'$.request_hash'))
 WHERE kind='email_send' AND json_extract(body,'$.outcome')='pending';
CREATE UNIQUE INDEX IF NOT EXISTS email_accepted
 ON entities(json_extract(body,'$.request_hash'),run_id)
 WHERE kind='email_send' AND json_extract(body,'$.outcome')='accepted';
"""

STORAGE = IntegrationStorage(
    records=(RecordKind("email_send", EmailSend, session_event=None, searchable=False),),
    migrations=((4, INDEXES),),
)
