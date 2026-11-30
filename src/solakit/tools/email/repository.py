"""SMTP submission reservations and their verified delivery outcomes."""

from typing import TYPE_CHECKING

from solakit.records import EmailSend, Origin, ToolCall

if TYPE_CHECKING:
    from solakit.storage.store import Store


class EmailRepository:
    def __init__(self, store: Store) -> None:
        self.store = store

    def attempt(self, request_hash: str, run_id: str) -> EmailSend | None:
        row = self.store.db.execute(
            "SELECT * FROM entities WHERE kind='email_send' "
            "AND json_extract(body,'$.request_hash')=? AND run_id=? "
            "AND json_extract(body,'$.outcome')='accepted' "
            "UNION ALL SELECT * FROM entities WHERE kind='email_send' "
            "AND json_extract(body,'$.request_hash')=? "
            "AND json_extract(body,'$.outcome')='pending' LIMIT 1",
            (request_hash, run_id, request_hash),
        ).fetchone()
        return self.store._read_row(row, EmailSend) if row is not None else None

    def reserve(self, record: EmailSend) -> EmailSend | None:
        if previous := self.attempt(record.request_hash, record.run_id):
            return previous
        self.store.require_local_run(record.run_id)
        call = self.store._load("tool", record.tool_call_id, ToolCall)
        if (
            call.name not in {"email.send", "email.reply"}
            or call.run_id != record.run_id
            or call.origin != record.origin
            or record.origin != Origin.INTERACTIVE
            or record.outcome != "pending"
            or record.smtp_code is not None
            or record.operator_evidence is not None
        ):
            raise ValueError("Email reservation differs from its tool intent")
        self.store._commit((record,))
        return None

    def pending(self, message_id: str | None = None) -> list[EmailSend]:
        if message_id is not None:
            rows = self.store.db.execute(
                "SELECT * FROM entities WHERE kind='email_send' "
                "AND json_extract(body,'$.message_id')=? "
                "AND json_extract(body,'$.outcome')='pending'",
                (message_id,),
            )
        else:
            rows = self.store.db.execute(
                "SELECT * FROM entities WHERE kind='email_send' "
                "AND json_extract(body,'$.outcome')='pending' ORDER BY created_at,id"
            )
        return [self.store._read_row(row, EmailSend) for row in rows]

    def resolve(
        self,
        message_id: str,
        *,
        accepted: bool,
        smtp_code: int | None = None,
        operator_evidence: str | None = None,
    ) -> EmailSend:
        pending = self.pending(message_id)
        if not pending:
            raise KeyError("No pending send for this Message-ID")
        if accepted and operator_evidence is None and smtp_code is None:
            raise ValueError("SMTP acceptance requires a server response or operator evidence")
        if operator_evidence is not None and smtp_code is not None:
            raise ValueError("Email resolution requires one evidence source")
        if smtp_code is not None and (smtp_code != 250 if accepted else not 400 <= smtp_code < 600):
            raise ValueError("SMTP status differs from the outcome")
        record = EmailSend.model_validate(
            pending[0].model_dump()
            | {
                "outcome": "accepted" if accepted else "not_accepted",
                "smtp_code": smtp_code,
                "operator_evidence": operator_evidence,
            }
        )
        self.store._commit((record,))
        return record
