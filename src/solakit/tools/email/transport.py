"""Bounded IMAP reads and single-recipient SMTP submission over implicit TLS."""

import asyncio
import imaplib
import re
import smtplib
import socket
import ssl
from collections.abc import Callable, Iterator
from contextlib import suppress
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from threading import Lock

from solakit.records import ErrorCode
from solakit.sdk import ToolError

SOCKET_TIMEOUT = 5
TOTAL_TIMEOUT = 25
HEADER_LIMIT = 16 * 1024
BODY_LIMIT = 64 * 1024
IMAP_LIMIT = 4 * 1024 * 1024
ADDRESS_LOCAL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^`{|}~_-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^`{|}~_-]+)*")
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
TOKEN = re.compile(rb'\s*(\(|\)|"(?:[^"\\]|\\.)*"|\{[0-9]+\}\r\n|[^\s()"{]+)')
type ImapValue = bytes | list[ImapValue] | None


def mailbox_address(value: str) -> str:
    local, separator, domain = value.rpartition("@")
    domain = domain.lower()
    if (
        not separator
        or len(value) > 254
        or len(local) > 64
        or not ADDRESS_LOCAL.fullmatch(local)
        or not all(DOMAIN_LABEL.fullmatch(label) for label in domain.split("."))
        or not value.isascii()
    ):
        raise ValueError("Email address must be a single bare ASCII mailbox address")
    return f"{local}@{domain}"


def quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class MailTransport:
    """Own the socket from TCP connect through TLS and protocol completion."""

    def __init__(self, host: str, port: int, tls: ssl.SSLContext) -> None:
        self.host, self.port, self.tls = host, port, tls
        self.socket: socket.socket | None = None
        self.lock = Lock()
        self.aborted = False

    def __enter__(self) -> MailTransport:
        return self

    def __exit__(self, *_: object) -> None:
        self.abort()

    def abort(self) -> None:
        with self.lock:
            self.aborted = True
            if self.socket is not None:
                with suppress(OSError):
                    self.socket.shutdown(socket.SHUT_RDWR)
                self.socket.close()

    async def resolve(self) -> Callable[[], ssl.SSLSocket]:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            self.host, self.port, type=socket.SOCK_STREAM
        )

        def connect() -> ssl.SSLSocket:
            last_error: OSError | None = None
            for family, kind, proto, _, address in addresses:
                with self.lock:
                    if self.aborted:
                        raise OSError("Email connection cancelled")
                    raw = socket.socket(family, kind, proto)
                    raw.settimeout(SOCKET_TIMEOUT)
                    self.socket = raw
                try:
                    raw.connect(address)
                    with self.lock:
                        if self.aborted:
                            raise OSError("Email connection cancelled")
                        secure = self.tls.wrap_socket(
                            raw, server_hostname=self.host, do_handshake_on_connect=False
                        )
                        self.socket = secure
                    secure.do_handshake()
                    return secure
                except ssl.SSLError:
                    raise
                except OSError as error:
                    with self.lock:
                        if self.socket is not None:
                            self.socket.close()
                    last_error = error
            raise last_error or OSError("No email endpoint addresses")

        return connect

    async def run[T](self, operation: Callable[[], T]) -> T:
        def work() -> T:
            with self.lock:
                if self.aborted:
                    raise OSError("Email operation cancelled")
            return operation()

        job = asyncio.create_task(asyncio.to_thread(work))
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            self.abort()
            while not job.done():
                try:
                    await asyncio.shield(job)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not job.cancelled():
                job.exception()
            raise


class Mailbox(imaplib.IMAP4_SSL):
    def __init__(
        self, host: str, port: int, tls: ssl.SSLContext, connect: Callable[[], ssl.SSLSocket]
    ) -> None:
        self.connect_socket = connect
        self.remaining = IMAP_LIMIT
        super().__init__(host, port, ssl_context=tls, timeout=SOCKET_TIMEOUT)

    def _create_socket(self, timeout: float | None) -> ssl.SSLSocket:
        return self.connect_socket()

    def readline(self) -> bytes:
        line = super().readline()
        self.remaining -= len(line)
        if self.remaining < 0:
            raise ToolError("IMAP response exceeds the size limit")
        return line

    def read(self, size: int) -> bytes:
        self.remaining -= size
        if self.remaining < 0 or size > BODY_LIMIT + 1:
            raise ToolError("IMAP literal exceeds the size limit")
        result = super().read(size)
        if len(result) != size:
            raise ToolError("IMAP returned an incomplete response")
        return result

    def examine(self, username: str, password: str, inbox: str) -> int:
        try:
            self.login(quoted(username), password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise ToolError("IMAP authentication failed") from None
        status, _ = self.select(quoted(inbox), readonly=True)
        _, validity = self.response("UIDVALIDITY")
        if status != "OK" or len(validity) != 1 or not (value := uid_number(validity[0])):
            raise ToolError("IMAP could not open the configured inbox read-only")
        return value

    def search_uids(self, query: str, unread: bool) -> list[int]:
        criteria = ["UNSEEN"] if unread else []
        if query:
            self.literal = query.encode("utf-8")  # type: ignore[assignment]
            if not query.isascii():
                criteria[:0] = ["CHARSET", "UTF-8"]
            criteria.append("TEXT")
        status, data = self.uid("SEARCH", *(criteria or ["ALL"]))
        if status != "OK" or len(data) != 1 or not isinstance(data[0], bytes):
            raise ToolError("IMAP search failed")
        uids = set()
        for raw in data[0].split():
            if not (uid := uid_number(raw)):
                raise ToolError("IMAP returned an invalid search result")
            uids.add(uid)
        return sorted(uids, reverse=True)

    def fetch_items(self, uid: int, items: str) -> dict[bytes, ImapValue]:
        status, data = self.uid("FETCH", str(uid), f"(UID {items})")
        if status != "OK":
            raise ToolError("IMAP could not fetch message data")
        wire = bytearray()
        for item in data:
            if isinstance(item, tuple):
                prefix, literal = item
                wire.extend(prefix + b"\r\n" + literal)
                continue
            if item is None:
                continue
            wire.extend(item)
            fields = fetch_fields(bytes(wire))
            wire.clear()
            if uid_number(fields.get(b"UID")) == uid and fields.keys() - {b"UID", b"FLAGS"}:
                return fields
        if wire:
            raise ToolError("IMAP returned an incomplete fetch response")
        raise ToolError("Email ID is stale or missing. Search again.", ErrorCode.INVALID_INPUT)

    def headers(self, uid: int) -> tuple[bytes, bool, bool]:
        items = self.fetch_items(uid, f"FLAGS BODY.PEEK[HEADER]<0.{HEADER_LIMIT + 1}>")
        header, truncated = partial(items, "HEADER", HEADER_LIMIT)
        flags = items.get(b"FLAGS")
        if not isinstance(flags, list):
            raise ToolError("IMAP omitted message flags")
        unread = not any(isinstance(flag, bytes) and flag.upper() == b"\\SEEN" for flag in flags)
        return header, unread, truncated

    def body(self, uid: int, header: bytes) -> tuple[str | None, bool]:
        structure = self.fetch_items(uid, "BODYSTRUCTURE").get(b"BODYSTRUCTURE")
        incomplete = False
        for section in plain_sections(structure):
            body, cut = self.plain_text(uid, header, section)
            if body is not None:
                return body, incomplete or cut
            incomplete |= cut
        return None, incomplete

    def plain_text(self, uid: int, header: bytes, section: str) -> tuple[str | None, bool]:
        if section:
            items = self.fetch_items(uid, f"BODY.PEEK[{section}.MIME]<0.{HEADER_LIMIT + 1}>")
            mime_header, cut = partial(items, f"{section}.MIME", HEADER_LIMIT)
        else:
            mime_header, cut = header, not complete_header(header)
            section = "TEXT"
        if cut or not complete_header(mime_header):
            return None, True
        mime = BytesHeaderParser(policy=policy.default).parsebytes(mime_header)
        if (
            mime.get_content_type() != "text/plain"
            or mime.get_content_disposition() not in (None, "inline")
            or mime.get_filename() is not None
            or str(mime.get("Content-Transfer-Encoding", "7bit")).lower()
            not in {"7bit", "8bit", "binary", "quoted-printable", "base64"}
        ):
            return None, False
        items = self.fetch_items(uid, f"BODY.PEEK[{section}]<0.{BODY_LIMIT + 1}>")
        body, truncated = partial(items, section, BODY_LIMIT)
        mime.set_payload(body)
        decoded = mime.get_payload(decode=True)
        if not isinstance(decoded, bytes):
            return None, truncated
        charset = mime.get_content_charset() or "ascii"
        try:
            return decoded.decode(charset, errors="replace"), truncated
        except LookupError, UnicodeError, ValueError:
            return None, truncated


def uid_number(value: ImapValue) -> int | None:
    if isinstance(value, bytes) and 1 <= len(value) <= 10 and value.isdigit():
        number = int(value)
        if 1 <= number <= 0xFFFFFFFF:
            return number
    return None


def fetch_fields(wire: bytes) -> dict[bytes, ImapValue]:
    def parse(pos: int, depth: int) -> tuple[ImapValue, int]:
        match = TOKEN.match(wire, pos)
        if not match or depth > 32:
            raise ToolError("IMAP returned an invalid fetch response")
        token, pos = match[1], match.end()
        if token == b"(":
            values: list[ImapValue] = []
            while not (end := TOKEN.match(wire, pos)) or end[1] != b")":
                item, pos = parse(pos, depth + 1)
                values.append(item)
            return values, end.end()
        if token.startswith(b"{"):
            size = int(token[1:-3])
            return wire[pos : pos + size], pos + size
        if token.startswith(b'"'):
            return re.sub(rb"\\(.)", rb"\1", token[1:-1]), pos
        if token == b")":
            raise ToolError("IMAP returned an invalid fetch response")
        return None if token.upper() == b"NIL" else token, pos

    start = re.match(rb"[0-9]+ ", wire)
    if start:
        values, pos = parse(start.end(), 0)
        if isinstance(values, list) and not wire[pos:].strip() and len(values) % 2 == 0:
            fields = {}
            for key, value in zip(values[::2], values[1::2], strict=True):
                if not isinstance(key, bytes) or key.upper() in fields:
                    break
                fields[key.upper()] = value
            else:
                return fields
    raise ToolError("IMAP returned an invalid fetch response")


def partial(items: dict[bytes, ImapValue], section: str, limit: int) -> tuple[bytes, bool]:
    raw = items.get(f"BODY[{section}]<0>".encode())
    if not isinstance(raw, bytes) or len(raw) > limit + 1:
        raise ToolError("IMAP returned an invalid partial fetch")
    return raw[:limit], len(raw) > limit


def complete_header(raw: bytes) -> bool:
    return raw.endswith(b"\r\n\r\n") or raw == b"\r\n"


def plain_sections(structure: ImapValue, section: str = "") -> Iterator[str]:
    if not isinstance(structure, list) or not structure:
        return
    if isinstance(structure[0], list):
        parts = []
        for part in structure:
            if not isinstance(part, list):
                break
            parts.append(part)
        params = len(parts) + 1
        if not inline(structure, params + 1) or (
            len(structure) > params and parameter(structure[params], b"NAME")
        ):
            return
        for number, part in enumerate(parts, 1):
            path = f"{section}.{number}" if section else str(number)
            yield from plain_sections(part, path)
    elif (
        len(structure) >= 8
        and [item.upper() for item in structure[:2] if isinstance(item, bytes)]
        == [b"TEXT", b"PLAIN"]
        and inline(structure, 9)
        and not parameter(structure[2], b"NAME")
    ):
        yield section


def inline(structure: list[ImapValue], position: int) -> bool:
    if len(structure) <= position or structure[position] is None:
        return True
    value = structure[position]
    return (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], bytes)
        and value[0].upper() == b"INLINE"
        and not parameter(value[1], b"FILENAME")
    )


def parameter(value: ImapValue, name: bytes) -> bool:
    return isinstance(value, list) and any(
        isinstance(key, bytes) and key.upper() == name for key in value[::2]
    )


class Submission(smtplib.SMTP_SSL):
    def __init__(
        self, host: str, port: int, tls: ssl.SSLContext, connect: Callable[[], ssl.SSLSocket]
    ) -> None:
        self.connect_socket = connect
        self.submitted = False
        self.final_code: int | None = None
        super().__init__(host, port, context=tls, timeout=SOCKET_TIMEOUT)

    def _get_socket(self, host: str, port: int, timeout: float | None) -> ssl.SSLSocket:
        return self.connect_socket()

    def prepare(self, username: str, password: str, sender: str, recipient: str) -> None:
        try:
            self.login(username, password)
        except smtplib.SMTPAuthenticationError, smtplib.SMTPNotSupportedError:
            raise ToolError("SMTP authentication failed") from None
        code, _ = self.mail(sender)
        if code != 250:
            raise ToolError(f"SMTP rejected the sender ({code})")
        code, _ = self.rcpt(recipient)
        if code not in (250, 251):
            raise ToolError(f"SMTP rejected the recipient ({code})")
        code, _ = self.docmd("DATA")
        if code != 354:
            raise ToolError(f"SMTP rejected the DATA command ({code})")

    def submit(self, raw: bytes) -> None:
        quoted_data = re.sub(rb"(?m)^\.", b"..", raw)
        if not quoted_data.endswith(b"\r\n"):
            quoted_data += b"\r\n"
        self.submitted = True
        self.send(quoted_data + b".\r\n")
        self.final_code, _ = self.getreply()


def make_message(
    sender: str,
    recipient: str,
    subject: str,
    body: str,
    message_id: str,
    date: str,
    parent_id: str | None,
    references: str | None,
) -> bytes:
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = Address(addr_spec=sender)
    message["To"] = Address(addr_spec=recipient)
    message["Subject"] = subject
    message["Date"] = date
    message["Message-ID"] = message_id
    if parent_id is not None:
        message["In-Reply-To"] = parent_id
    if references:
        message["References"] = references
    message.set_content(body, cte="quoted-printable")
    return message.as_bytes()
