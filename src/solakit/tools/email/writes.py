"""SMTP submission and reconciliation for the named email write tools."""

import re
import smtplib
from email.headerregistry import AddressHeader
from email.message import Message
from email.utils import format_datetime
from typing import TYPE_CHECKING, Annotated

from pydantic import Field, JsonValue

from solakit.adapters.email import (
    CONTROL,
    Mailbox,
    MailTransport,
    Submission,
    complete_header,
    mailbox_address,
    make_message,
)
from solakit.records import EmailSend, ErrorCode, new_id
from solakit.sdk import ToolArguments, ToolError, ToolResult
from solakit.storage.evidence import canonical, digest
from solakit.tools.email.reads import EmailReader, ReadEmail, mailbox_scope, message_identity
from solakit.tools.email.settings import EmailSettings

if TYPE_CHECKING:
    from solakit.tools.dispatch import Invocation

ATOM = r"[A-Za-z0-9!#$%&'*+/=?^`{|}~_-]+"
DOT_ATOM = rf"{ATOM}(?:\.{ATOM})*"
MSG_ID = re.compile(rf"<{DOT_ATOM}@(?:{DOT_ATOM}|\[[!-Z^-~]+\])>")
Body = Annotated[str, Field(min_length=1, max_length=32768)]


class ReplyEmail(ReadEmail):
    body: Body


class SendEmail(ToolArguments):
    to: Annotated[str, Field(min_length=1, max_length=254)]
    subject: Annotated[str, Field(max_length=512)]
    body: Body


def single_header(header: Message, name: str) -> str | None:
    values = [value for key, value in header.raw_items() if key.lower() == name.lower()]
    if not values:
        return None
    value = re.sub(r"\r\n[ \t]+", " ", values[0])
    if len(values) != 1 or CONTROL.search(value):
        raise ToolError(f"Email has an ambiguous or unsafe {name} header", ErrorCode.INVALID_INPUT)
    return value.strip()


def thread_ids(raw: str, name: str) -> list[str]:
    ids = raw.split()
    if not ids or any(len(id) > 254 or not MSG_ID.fullmatch(id) for id in ids):
        raise ToolError(f"Email has an invalid {name} header", ErrorCode.INVALID_INPUT)
    return ids


def reply_envelope(header: Message) -> tuple[str, str, str, str]:
    if header.defects:
        raise ToolError("Email has malformed headers", ErrorCode.INVALID_INPUT)
    key = "Reply-To" if single_header(header, "Reply-To") is not None else "From"
    single_header(header, key)
    recipient = header[key]
    if (
        not isinstance(recipient, AddressHeader)
        or getattr(recipient, "defects", False)
        or len(recipient.addresses) != 1
        or any(group.display_name is not None for group in recipient.groups)
    ):
        raise ToolError("Email does not have a single reply recipient", ErrorCode.INVALID_INPUT)
    parent = thread_ids(single_header(header, "Message-ID") or "", "Message-ID")
    if len(parent) != 1:
        raise ToolError("Email has an ambiguous Message-ID", ErrorCode.INVALID_INPUT)
    references = single_header(header, "References")
    previous = single_header(header, "In-Reply-To") if references is None else None
    chain = thread_ids(references, "References") if references is not None else []
    if previous is not None and len(ids := thread_ids(previous, "In-Reply-To")) == 1:
        chain = ids
    single_header(header, "Subject")
    subject = str(header["Subject"] or "")
    if CONTROL.search(subject) or len(subject) > 512:
        raise ToolError("Email has an unsafe reply subject", ErrorCode.INVALID_INPUT)
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}" if subject else "Re:"
    return (
        checked_address(recipient.addresses[0].addr_spec),
        subject,
        parent[0],
        " ".join([id for id in chain if id != parent[0]] + parent),
    )


def checked_address(raw: str) -> str:
    try:
        return mailbox_address(raw)
    except ValueError as error:
        raise ToolError(str(error), ErrorCode.INVALID_INPUT) from None


def accepted_result(record: EmailSend) -> dict[str, JsonValue]:
    if record.outcome == "pending":
        raise ToolError(
            f"An identical send is unresolved. Ask the operator to verify {record.message_id}.",
            ErrorCode.EFFECT_UNCERTAIN,
        )
    return {"smtp_accepted": True, "message_id": record.message_id, "delivery": "unknown"}


class EmailSender:
    def __init__(self, reader: EmailReader) -> None:
        self.reader = reader

    async def send(
        self, invocation: Invocation, settings: EmailSettings, args: SendEmail | ReplyEmail
    ) -> ToolResult:
        smtp = settings.smtp
        if smtp is None or not smtp.recipients:
            raise ToolError("SMTP is outside current authority", ErrorCode.TOOL_DENIED)
        body = args.body.replace("\r\n", "\n").replace("\r", "\n")
        if CONTROL.search(body.replace("\n", "").replace("\t", "")):
            raise ToolError("Email body contains control characters", ErrorCode.INVALID_INPUT)
        if not body.endswith("\n"):
            body += "\n"
        if isinstance(args, SendEmail):
            recipient, subject = checked_address(args.to), args.subject
            if CONTROL.search(subject):
                raise ToolError(
                    "Email subject contains control characters", ErrorCode.INVALID_INPUT
                )
            if recipient not in smtp.recipients:
                raise ToolError("Recipient is outside the email allowlist", ErrorCode.TOOL_DENIED)
            target = [recipient, subject]
        else:
            message_identity(args.id, mailbox_scope(settings))
            target = [args.id]
        request_hash = digest(canonical([settings.sender, invocation.call.name, target, body]))
        store, call = invocation.dispatcher.store, invocation.call
        if previous := store.email_attempt(request_hash, call.run_id):
            return structured(
                invocation,
                accepted_result(previous),
                invocation.authority().budgets.tool_result_bytes,
            )
        parent = references = None
        if isinstance(args, ReplyEmail):

            def envelope(
                _client: Mailbox, _uid: int, raw: bytes, header: Message, _unread: bool, cut: bool
            ) -> tuple[str, str, str, str]:
                if cut or not complete_header(raw):
                    raise ToolError("Source headers are incomplete for a safe reply")
                return reply_envelope(header)

            recipient, subject, parent, references = await self.reader.source(
                invocation.read_context(), settings, args.id, envelope
            )
            if recipient not in smtp.recipients:
                raise ToolError("Recipient is outside the email allowlist", ErrorCode.TOOL_DENIED)
        identity = new_id()
        record = EmailSend(
            id=identity,
            run_id=call.run_id,
            tool_call_id=call.id,
            origin=call.origin,
            message_id=f"<{identity}@{settings.sender.rsplit('@', 1)[1]}>",
            request_hash=request_hash,
        )
        result: dict[str, JsonValue] = {
            "smtp_accepted": True,
            "message_id": record.message_id,
            "delivery": "unknown",
        }
        cap = invocation.authority().budgets.tool_result_bytes
        outcome = structured(invocation, result, cap, effect="confirmed")
        raw = make_message(
            settings.sender,
            recipient,
            subject,
            body,
            record.message_id,
            format_datetime(record.created_at),
            parent,
            references,
        )
        tls = await self.reader.tls_context()
        reserved = False
        client: Submission | None = None
        try:
            with MailTransport(smtp.host, smtp.port, tls) as transport:
                invocation.begin_effect(
                    (password := self.reader.password(invocation.read_context(), settings),)
                )
                connect = await transport.resolve()
                invocation.authority("effect")

                def prepare() -> Submission:
                    smtp_client = Submission(transport.host, transport.port, tls, connect)
                    try:
                        smtp_client.prepare(settings.username, password, settings.sender, recipient)
                    except BaseException:
                        smtp_client.close()
                        raise
                    return smtp_client

                client = await transport.run(prepare)
                invocation.authority("effect")
                if previous := store.reserve_email(record):
                    return structured(invocation, accepted_result(previous), cap)
                reserved = True
                invocation.uncertain_advice = f". Ask the operator to verify {record.message_id}."
                await transport.run(lambda: client.submit(raw))
        except TimeoutError:
            raise
        except OSError, smtplib.SMTPException:
            raise ToolError("SMTP connection or protocol failure") from None
        finally:
            if client is not None:
                client.close()
            if not reserved:
                invocation.effect = "none"
            else:
                assert client is not None
                code = client.final_code
                if code == 250:
                    store.resolve_email(record.message_id, accepted=True, smtp_code=code)
                    invocation.confirm_effect()
                elif not client.submitted or (code is not None and 400 <= code < 600):
                    store.resolve_email(record.message_id, accepted=False, smtp_code=code)
                    invocation.effect = "none"
        assert client is not None
        if client.final_code != 250:
            raise ToolError(f"SMTP did not accept the message ({client.final_code})")
        return outcome


def structured(
    invocation: Invocation, result: dict[str, JsonValue], cap: int, *, effect: str = "none"
) -> ToolResult:
    if invocation.structured_result_size(result, effect) > cap:
        raise ToolError("Email result exceeds the tool budget", ErrorCode.BUDGET_EXCEEDED)
    invocation.redacted_result = True
    return ToolResult(data=result)
