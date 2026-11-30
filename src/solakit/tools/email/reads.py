"""Read-only IMAP handlers and bounded external-content results."""

import asyncio
import imaplib
import os
import re
import ssl
from collections.abc import Callable
from email import policy
from email.message import Message
from email.parser import BytesHeaderParser
from typing import Annotated

from pydantic import Field, JsonValue

from solakit.records import ErrorCode
from solakit.sdk import ToolArguments, ToolError, ToolResult
from solakit.storage.evidence import canonical, digest
from solakit.tools.email.settings import EmailSettings
from solakit.tools.email.transport import CONTROL, TOTAL_TIMEOUT, Mailbox, MailTransport
from solakit.tools.integration import ReadContext

ID_PATTERN = re.compile(r"([0-9a-f]{64})\.([1-9][0-9]{0,9})\.([1-9][0-9]{0,9})")


class SearchEmail(ToolArguments):
    query: Annotated[str, Field(max_length=512)] = ""
    unread_only: bool = False


class ReadEmail(ToolArguments):
    id: Annotated[str, Field(min_length=1, max_length=96)]


def mailbox_scope(settings: EmailSettings) -> str:
    return digest(
        canonical(
            [settings.imap_host.lower(), settings.imap_port, settings.username, settings.inbox]
        )
    )


def message_identity(id: str, scope: str) -> tuple[int, int]:
    match = ID_PATTERN.fullmatch(id)
    if not match or match[1] != scope or max(int(match[2]), int(match[3])) > 0xFFFFFFFF:
        raise ToolError("Email ID is stale or invalid. Search again.", ErrorCode.INVALID_INPUT)
    return int(match[2]), int(match[3])


def summary(id: str, header: Message, unread: bool) -> dict[str, JsonValue]:
    return {
        "id": id,
        "sender": str(header["From"] or "")[:512],
        "subject": str(header["Subject"] or "")[:512],
        "date": str(header["Date"] or "")[:128],
        "unread": unread,
    }


def email_settings(context: ReadContext) -> EmailSettings:
    settings = context.authority().email
    if settings is None:
        raise ToolError("Email is outside current authority", ErrorCode.TOOL_DENIED)
    return settings


class EmailReader:
    def __init__(self) -> None:
        self.tls: ssl.SSLContext | None = None

    async def tls_context(self) -> ssl.SSLContext:
        if self.tls is None:
            self.tls = await asyncio.to_thread(ssl.create_default_context)
        return self.tls

    @staticmethod
    def password(context: ReadContext, settings: EmailSettings) -> str:
        password = os.environ.get(settings.password_env, "")
        if not password or not password.isascii() or CONTROL.search(password):
            raise ToolError("Email credential is missing or invalid", ErrorCode.CONFIGURATION)
        context.register_secret(password)
        return password

    async def imap[T](
        self,
        context: ReadContext,
        settings: EmailSettings,
        action: Callable[[Mailbox, int], T],
    ) -> T:
        try:
            async with asyncio.timeout(TOTAL_TIMEOUT):
                tls = await self.tls_context()
                with MailTransport(settings.imap_host, settings.imap_port, tls) as transport:
                    connect = await transport.resolve()
                    context.authority()
                    password = self.password(context, settings)

                    def read() -> T:
                        client = Mailbox(transport.host, transport.port, tls, connect)
                        try:
                            validity = client.examine(settings.username, password, settings.inbox)
                            return action(client, validity)
                        finally:
                            client.shutdown()

                    return await transport.run(read)
        except TimeoutError:
            raise
        except OSError, imaplib.IMAP4.error:
            raise ToolError("IMAP connection or protocol failure") from None

    async def search(self, context: ReadContext, args: SearchEmail) -> ToolResult:
        if CONTROL.search(args.query):
            raise ToolError("Email search contains control characters", ErrorCode.INVALID_INPUT)
        settings = email_settings(context)
        scope = mailbox_scope(settings)

        def find(client: Mailbox, validity: int) -> tuple[list[JsonValue], bool]:
            uids = client.search_uids(args.query, args.unread_only)
            messages: list[JsonValue] = []
            for uid in uids[:10]:
                try:
                    raw, unread, _ = client.headers(uid)
                except ToolError as error:
                    if error.code != ErrorCode.INVALID_INPUT:
                        raise
                    continue
                if unread or not args.unread_only:
                    header = BytesHeaderParser(policy=policy.default).parsebytes(raw)
                    messages.append(summary(f"{scope}.{validity}.{uid}", header, unread))
            return messages, len(uids) > 10

        messages, has_more = await self.imap(context, settings, find)
        return ToolResult(data={"messages": messages, "has_more": has_more})

    async def source[T](
        self,
        context: ReadContext,
        settings: EmailSettings,
        id: str,
        action: Callable[[Mailbox, int, bytes, Message, bool, bool], T],
    ) -> T:
        expected, uid = message_identity(id, mailbox_scope(settings))

        def fetch(client: Mailbox, validity: int) -> T:
            if validity != expected:
                raise ToolError("Email ID is stale. Search again.", ErrorCode.INVALID_INPUT)
            raw, unread, truncated = client.headers(uid)
            header = BytesHeaderParser(policy=policy.default).parsebytes(raw)
            return action(client, uid, raw, header, unread, truncated)

        return await self.imap(context, settings, fetch)

    async def read(self, context: ReadContext, args: ReadEmail) -> ToolResult:
        def fetch(
            client: Mailbox, uid: int, raw: bytes, header: Message, unread: bool, cut: bool
        ) -> dict[str, JsonValue]:
            body, truncated = client.body(uid, raw)
            return summary(args.id, header, unread) | {
                "message_id": str(header["Message-ID"])[:254] if header["Message-ID"] else None,
                "body": body,
                "truncated": cut or truncated,
            }

        return ToolResult(data=await self.source(context, email_settings(context), args.id, fetch))


def trim_search(result: JsonValue, fits: Callable[[], bool]) -> None:
    assert isinstance(result, dict)
    messages = result.get("messages")
    while isinstance(messages, list) and messages and not fits():
        messages.pop()
        result["has_more"] = True


def trim_body(result: JsonValue, fits: Callable[[], bool]) -> None:
    assert isinstance(result, dict)
    body = result.get("body")
    if isinstance(body, str) and not fits():
        result["truncated"] = True
        low, high = 0, len(body)
        while low < high:
            middle = (low + high + 1) // 2
            result["body"] = body[:middle]
            if fits():
                low = middle
            else:
                high = middle - 1
        result["body"] = body[:low]
