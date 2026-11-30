import asyncio
import json
import re
import shutil
import socketserver
import sqlite3
import ssl
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest
from test_tools import Harness, changed, opened

from solakit.config import OperatorConfig, resolve_profile
from solakit.engine.run_loop import render_receipt
from solakit.records import ErrorCode, ModelStep, Origin, RunState, ToolReceipt, new_id
from solakit.storage.backup import backup, restore
from solakit.storage.search import rebuild
from solakit.storage.store import Store
from solakit.tools.dispatch import Dispatcher
from solakit.tools.email.reads import EmailReader
from solakit.tools.email.repository import EmailRepository
from solakit.tools.email.transport import MailTransport

LOGIN = "sola@example.test"
REPLY_TO = "operator@example.test"
PASSWORD = "fixture-mail-secret"
KEY_ENV = "SOLA_TEST_EMAIL_PASSWORD"
HEADER = (
    b"From: Sender <sender@example.test>\r\n"
    b"Reply-To: Operator <operator@example.test>\r\n"
    b"Subject: A test email\r\n"
    b"Date: Mon, 30 Nov 2026 12:00:00 +0000\r\n"
    b"Message-ID: <original@example.test>\r\n"
    b"References: <previous@example.test>\r\n"
    b"Content-Type: multipart/mixed; boundary=fixture\r\n\r\n"
)
PLAIN = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "8BIT" 12 1 NIL NIL NIL NIL)'
ATTACHMENT = (
    b'("TEXT" "PLAIN" ("NAME" "skip.txt") NIL NIL "BASE64" 80 1 '
    b'NIL ("ATTACHMENT" ("FILENAME" "skip.txt")) NIL NIL)'
)


@pytest.fixture(scope="module")
def tls(tmp_path_factory: pytest.TempPathFactory) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("openssl is required for disposable TLS fixture certificates")
    path = tmp_path_factory.mktemp("email-tls")
    key, cert = path / "key.pem", path / "cert.pem"
    config = path / "openssl.cnf"
    config.write_text(
        "[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n"
        "[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost\n"
    )
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-config",
            str(config),
        ],
        capture_output=True,
        check=True,
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    return server, ssl.create_default_context(cafile=str(cert))


class MailFixture:
    def __init__(self) -> None:
        self.validity = 42
        self.seen = {2}
        self.uids = list(range(1, 13))
        self.header = HEADER
        self.body = "Hello café\r\n".encode()
        self.structure = b"(" + ATTACHMENT + PLAIN + b' "MIXED" NIL NIL NIL NIL)'
        self.imap_commands: list[bytes] = []
        self.smtp_commands: list[bytes] = []
        self.search_literals: list[bytes] = []
        self.messages: list[bytes] = []
        self.smtp_result = "accepted"
        self.ready = Event()
        self.disconnected = Event()

    def imap(self, stream: ssl.SSLSocket) -> None:
        stream.sendall(b"* OK disposable IMAP fixture\r\n")
        with stream.makefile("rb") as reader:
            while line := reader.readline():
                self.imap_commands.append(line)
                tag, _, command = line.rstrip(b"\r\n").partition(b" ")
                if command == b"CAPABILITY":
                    stream.sendall(b"* CAPABILITY IMAP4rev1\r\n")
                elif command.startswith(b"LOGIN "):
                    assert command == f'LOGIN "{LOGIN}" "{PASSWORD}"'.encode()
                elif command == b'EXAMINE "INBOX"':
                    stream.sendall(f"* {len(self.uids)} EXISTS\r\n".encode())
                    stream.sendall(f"* OK [UIDVALIDITY {self.validity}] valid\r\n".encode())
                elif command.startswith(b"UID SEARCH "):
                    if literal := re.search(rb"\{(\d+)\}$", command):
                        stream.sendall(b"+ enter literal\r\n")
                        self.search_literals.append(reader.read(int(literal[1])))
                        assert reader.read(2) == b"\r\n"
                    found = [
                        uid for uid in self.uids if b"UNSEEN" not in command or uid not in self.seen
                    ]
                    stream.sendall(
                        b"* SEARCH " + b" ".join(str(i).encode() for i in found) + b"\r\n"
                    )
                elif match := re.fullmatch(rb"UID FETCH (\d+) \(UID (.*)\)", command):
                    uid = int(match[1])
                    fields = match[2]
                    if uid in self.uids:
                        prefix = f"* {uid} FETCH (".encode()
                        suffix = f" UID {uid})\r\n".encode()
                        if fields == b"BODYSTRUCTURE":
                            stream.sendall(prefix + b"BODYSTRUCTURE " + self.structure + suffix)
                        else:
                            part = re.search(rb"BODY\.PEEK\[(.*)\]<0\.(\d+)>", fields)
                            assert part is not None
                            payloads = {
                                b"HEADER": self.header,
                                b"2.MIME": b"Content-Type: text/plain; charset=UTF-8\r\n"
                                b"Content-Transfer-Encoding: 8bit\r\n\r\n",
                                b"2": self.body,
                                b"TEXT": self.body,
                            }
                            raw = payloads[part[1]][: int(part[2])]
                            flags = b"FLAGS (\\Seen) " if uid in self.seen else b"FLAGS () "
                            flags = flags if fields.startswith(b"FLAGS") else b""
                            stream.sendall(
                                prefix
                                + flags
                                + b"BODY["
                                + part[1]
                                + b"]<0> {"
                                + str(len(raw)).encode()
                                + b"}\r\n"
                                + raw
                                + suffix
                            )
                else:
                    raise AssertionError(command)
                stream.sendall(tag + b" OK completed\r\n")

    def smtp(self, stream: ssl.SSLSocket) -> None:
        stream.sendall(b"220 disposable SMTP fixture\r\n")
        with stream.makefile("rb") as reader:
            while command := reader.readline():
                verb = command.split()[0].upper()
                self.smtp_commands.append(verb)
                if verb == b"EHLO":
                    response = b"250-disposable\r\n250 AUTH PLAIN\r\n"
                elif verb == b"AUTH":
                    response = (
                        b"535 invalid credential\r\n"
                        if self.smtp_result == "auth"
                        else b"235 ok\r\n"
                    )
                elif verb == b"RCPT" and self.smtp_result == "recipient":
                    response = b"550 mailbox unavailable\r\n"
                elif verb == b"DATA":
                    stream.sendall(b"354 go ahead\r\n")
                    data: list[bytes] = []
                    while chunk := reader.readline():
                        if chunk == b".\r\n":
                            self.messages.append(b"".join(data))
                            self.ready.set()
                            break
                        data.append(chunk[1:] if chunk.startswith(b"..") else chunk)
                    if not chunk or self.smtp_result == "lost":
                        return
                    if self.smtp_result == "stall":
                        assert not reader.readline()
                        self.disconnected.set()
                        return
                    response = (
                        b"554 rejected\r\n" if self.smtp_result == "data" else b"250 queued\r\n"
                    )
                else:
                    response = b"250 ok\r\n"
                stream.sendall(response)


@contextmanager
def server(tls: ssl.SSLContext, handler: Any) -> Iterator[int]:
    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            with suppress(OSError), tls.wrap_socket(self.request, server_side=True) as stream:
                stream.settimeout(10)
                handler(stream)

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler) as instance:
        thread = Thread(target=instance.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield instance.server_address[1]
        finally:
            instance.shutdown()
            thread.join()


@pytest.fixture
def mail(
    tls: tuple[ssl.SSLContext, ssl.SSLContext], monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[MailFixture, dict[str, Any]]]:
    fixture = MailFixture()
    server_tls, client_tls = tls

    async def trusted_tls(_reader: EmailReader) -> ssl.SSLContext:
        return client_tls

    monkeypatch.setattr(EmailReader, "tls_context", trusted_tls)
    monkeypatch.setenv(KEY_ENV, PASSWORD)
    with server(server_tls, fixture.imap) as imap, server(server_tls, fixture.smtp) as smtp:
        yield (
            fixture,
            {
                "imap_host": "localhost",
                "imap_port": imap,
                "username": LOGIN,
                "sender": LOGIN,
                "password_env": KEY_ENV,
                "smtp": {"host": "localhost", "port": smtp, "recipients": [REPLY_TO]},
            },
        )


def result(receipt: ToolReceipt) -> dict[str, Any]:
    assert receipt.status == "succeeded", receipt.failure
    assert isinstance(receipt.result, str)
    value = json.loads(receipt.result)
    assert isinstance(value, dict)
    return value


def latest(h: Harness) -> str:
    value = result(h.dispatch("email.search"))
    return str(value["messages"][0]["id"])


def new_run(h: Harness) -> None:
    previous = h.store.run(h.step.run_id)
    if previous.state == RunState.RUNNING:
        h.store.transition_run(previous.id, RunState.COMPLETED)
    run = h.store.admit(
        h.step.session_id,
        request_id=new_id(),
        content="next email run",
        profile=h.profile.name,
        admission=h.profile.model_dump(mode="json"),
    )
    h.store.transition_run(run.id, RunState.RUNNING)
    h.step = ModelStep(
        origin=run.origin,
        session_id=run.session_id,
        run_id=run.id,
        index=1,
        model=h.profile.model_pin,
    )
    h.store.append(h.step)
    h.session = h.dispatcher.bind(run.id)


def test_read_only_literal_search_mime_and_stale_ids(
    tmp_path: Path, mail: tuple[MailFixture, dict[str, Any]]
) -> None:
    fixture, settings = mail
    fixture.body = f"Hello café {PASSWORD}\r\n".encode()
    with opened(tmp_path, email=settings) as h:
        query = 'café " OR ALL \\'
        found = result(h.dispatch("email.search", query=query, unread_only=True))
        assert found["has_more"] and len(found["messages"]) == 10
        assert list(map(lambda r: int(r["id"].rsplit(".", 1)[1]), found["messages"])) == [
            12,
            11,
            10,
            9,
            8,
            7,
            6,
            5,
            4,
            3,
        ]
        assert fixture.search_literals == [query.encode()]
        id = found["messages"][0]["id"]
        first = result(h.dispatch("email.read", id=id))
        assert first["body"] == "Hello café <redacted>\r\n"
        assert first["unread"] and not first["truncated"]
        assert fixture.seen == {2}
        assert not any(b"BODY.PEEK[1]" in command for command in fixture.imap_commands)
        assert all(b" SELECT " not in command for command in fixture.imap_commands)
        assert all(PASSWORD.encode() not in path.read_bytes() for path in h.store.log.paths())
        fixture.body = b'"' * 70000
        receipt = h.dispatch("email.read", id=id)
        bounded = result(receipt)
        assert bounded["truncated"] and 0 < len(bounded["body"]) <= 65536
        projected = json.loads(render_receipt(receipt, h.profile.budgets.tool_result_bytes))
        assert json.loads(projected["result"]) == bounded
        fixture.structure = b'("TEXT" "HTML" NIL NIL NIL "7BIT" 30 1 NIL NIL NIL NIL)'
        assert result(h.dispatch("email.read", id=id))["body"] is None
        fixture.header = b"Subject: " + b"x" * 17000 + b"\r\n\r\n"
        assert result(h.dispatch("email.read", id=id))["truncated"]
        assert h.dispatch("email.reply", id=id, body="draft").status == "failed"
        assert not fixture.smtp_commands
        fixture.validity += 1
        before = sum(b"UID FETCH" in cmd for cmd in fixture.imap_commands)
        stale = h.dispatch("email.read", id=id)
        assert stale.failure and stale.failure.code == ErrorCode.INVALID_INPUT
        assert sum(b"UID FETCH" in cmd for cmd in fixture.imap_commands) == before


def test_email_eligibility_and_reply(
    tmp_path: Path, mail: tuple[MailFixture, dict[str, Any]]
) -> None:
    fixture, settings = mail
    defaults = {"tools": ["email.*"], "workspace_roots": [str(tmp_path)]}
    config = {"model": {"pin": "fixture"}, "defaults": defaults}
    readonly = OperatorConfig.model_validate(config | {"email": settings | {"smtp": None}})
    assert resolve_profile(readonly).tools == {"email.search", "email.read"}
    enabled = OperatorConfig.model_validate(config | {"email": settings})
    assert resolve_profile(enabled, origin=Origin.SCHEDULED).tools == {"email.search", "email.read"}
    with opened(tmp_path, email=settings) as h:
        id = latest(h)
        denied = h.dispatch("email.send", to="other@example.test", subject="a", body="b")
        assert denied.status == "denied" and not fixture.smtp_commands
        unsafe = h.dispatch("email.send", to=REPLY_TO, subject="a\r\nBcc: x@a.test", body="b")
        assert unsafe.failure and unsafe.failure.code == ErrorCode.INVALID_INPUT
        assert not fixture.smtp_commands
        fixture.header = HEADER.replace(b"Operator <operator@example.test>", b"other@example.test")
        assert h.dispatch("email.reply", id=id, body="draft").status == "denied"
        assert not fixture.smtp_commands
        fixture.header = HEADER.replace(b"Operator <operator@example.test>", b"x@a.test,y@b.test")
        assert h.dispatch("email.reply", id=id, body="draft").status == "failed"
        fixture.header = HEADER.replace(b"Message-ID: <original@example.test>\r\n", b"")
        assert h.dispatch("email.reply", id=id, body="draft").status == "failed"
        fixture.header = HEADER
        received = result(h.dispatch("email.reply", id=id, body="Thanks\n."))
        assert received["smtp_accepted"] and received["delivery"] == "unknown"
        assert result(h.dispatch("email.reply", id=id, body="Thanks\r\n.\r\n")) == received
        assert len(fixture.messages) == 1
        message = BytesParser(policy=policy.default).parsebytes(fixture.messages[0])
        assert str(message["To"]) == REPLY_TO
        assert str(message["Subject"]) == "Re: A test email"
        assert str(message["Message-ID"]) == received["message_id"]
        assert str(message["In-Reply-To"]) == "<original@example.test>"
        assert str(message["References"]) == "<previous@example.test> <original@example.test>"
        assert message.get_content() == "Thanks\r\n.\r\n"

        h.dispatcher.current = lambda _admitted: changed(h.profile, email=None)
        calls = len(fixture.imap_commands)
        assert not {name for name in h.session.eligible() if name.startswith("email.")}
        assert h.dispatch("email.search").status == "denied"
        assert len(fixture.imap_commands) == calls


@pytest.mark.parametrize("name", ["email.search", "email.read"])
def test_account_change_during_resolution_denies_login(
    tmp_path: Path,
    mail: tuple[MailFixture, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    fixture, settings = mail
    with opened(tmp_path, email=settings) as h:
        args = {"id": latest(h)} if name == "email.read" else {}
        assert h.profile.email is not None
        other = h.profile.email.model_copy(update={"username": "another@example.test"})
        resolve = MailTransport.resolve

        async def switch_account(transport: MailTransport) -> Callable[[], ssl.SSLSocket]:
            connect = await resolve(transport)
            h.dispatcher.current = lambda admitted: changed(admitted, email=other)
            return connect

        monkeypatch.setattr(MailTransport, "resolve", switch_account)
        commands = list(fixture.imap_commands)
        receipt = h.dispatch(name, **args)
        assert receipt.status == "denied"
        assert receipt.failure and receipt.failure.code == ErrorCode.TOOL_DENIED
        assert fixture.imap_commands == commands
        assert name not in h.session.eligible()


SEND = {"to": REPLY_TO, "subject": "submission fixture", "body": "test body"}


@pytest.mark.parametrize(
    ("outcome", "diagnostic", "messages"),
    [("auth", "authentication", 0), ("recipient", "recipient", 0), ("data", "554", 1)],
)
def test_definite_smtp_rejection_can_retry(
    tmp_path: Path,
    mail: tuple[MailFixture, dict[str, Any]],
    outcome: str,
    diagnostic: str,
    messages: int,
) -> None:
    fixture, settings = mail
    fixture.smtp_result = outcome
    with opened(tmp_path, email=settings) as h:
        rejected = h.dispatch("email.send", **SEND)
        assert rejected.status == "failed" and rejected.effect == "none"
        assert rejected.failure and diagnostic in rejected.failure.message
        assert len(fixture.messages) == messages
        assert not EmailRepository(h.store).pending()
        fixture.smtp_result = "accepted"
        assert result(h.dispatch("email.send", **SEND))["smtp_accepted"]
        assert len(fixture.messages) == messages + 1


def test_lost_acknowledgement_blocks_after_restart(
    tmp_path: Path, mail: tuple[MailFixture, dict[str, Any]]
) -> None:
    fixture, settings = mail
    fixture.smtp_result = "lost"
    with opened(tmp_path, email=settings) as h:
        first = h.dispatch("email.send", **SEND)
        assert first.status == first.effect == "uncertain"
        assert first.failure and first.failure.code == ErrorCode.EFFECT_UNCERTAIN
        [pending] = EmailRepository(h.store).pending()
        assert pending.message_id in first.failure.message
        assert len(fixture.messages) == 1
        asyncio.run(h.store.stop())
        asyncio.run(h.store.start())
        new_run(h)
        [same] = EmailRepository(h.store).pending()
        assert same == pending
        before = list(fixture.smtp_commands)
        blocked = h.dispatch("email.send", **SEND)
        assert blocked.failure and pending.message_id in blocked.failure.message
        assert fixture.smtp_commands == before
        assert len(fixture.messages) == 1
        backup(h.store, tmp_path / "checkpoint")
        restore(tmp_path / "checkpoint", tmp_path / "restored")
        recovered = Store(tmp_path / "restored")
        asyncio.run(recovered.start())
        try:
            submissions = EmailRepository(recovered)
            assert submissions.pending() == [pending]
            rebuild(recovered.root)
            with sqlite3.connect(recovered.root / "search.db") as db:
                assert db.execute(
                    "SELECT count(*) FROM documents WHERE kind='email_send'"
                ).fetchone() == (0,)
            disabled = Dispatcher(
                recovered, h.dispatcher.registry, lambda admitted: changed(admitted, email=None)
            )
            restored = replace(h, store=recovered, dispatcher=disabled)
            new_run(restored)
            assert "email.send" not in restored.session.eligible()
            assert restored.dispatch("email.send", **SEND).status == "denied"
            disabled.current = lambda admitted: admitted
            blocked = restored.dispatch("email.send", **SEND)
            assert blocked.failure and pending.message_id in blocked.failure.message
            assert fixture.smtp_commands == before
            submissions.resolve(
                pending.message_id, accepted=True, operator_evidence="fixture queue log"
            )
            fixture.smtp_result = "accepted"
            sent = result(restored.dispatch("email.send", **SEND))
            assert sent["message_id"] != pending.message_id
            assert result(restored.dispatch("email.send", **SEND)) == sent
            assert len(fixture.messages) == 2
        finally:
            asyncio.run(recovered.stop())


def test_email_indexes_upgrade_from_schema_three(tmp_path: Path) -> None:
    store = Store(tmp_path)
    asyncio.run(store.start())
    asyncio.run(store.stop())
    indexes = {"email_pending", "email_message_ids", "email_accepted"}
    with sqlite3.connect(tmp_path / "state.db") as db:
        for name in indexes:
            db.execute(f"DROP INDEX {name}")
        db.execute("PRAGMA user_version=3")

    asyncio.run(store.start())
    try:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == 4
        unique_indexes = {
            row["name"] for row in store.db.execute("PRAGMA index_list(entities)") if row["unique"]
        }
        assert indexes <= unique_indexes
    finally:
        asyncio.run(store.stop())


def test_competing_sends_reserve_once(
    tmp_path: Path,
    mail: tuple[MailFixture, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture, settings = mail
    fixture.smtp_result = "lost"
    with opened(tmp_path, email=settings) as h:

        async def compete() -> tuple[ToolReceipt, ToolReceipt]:
            both_started = asyncio.Barrier(2)
            resolve = MailTransport.resolve

            async def resolve_together(transport: MailTransport) -> Callable[[], ssl.SSLSocket]:
                connect = await resolve(transport)
                await asyncio.wait_for(both_started.wait(), 3)
                return connect

            monkeypatch.setattr(MailTransport, "resolve", resolve_together)
            # Independent bindings pass the initial lookup before either can reserve.
            other = h.dispatcher.bind(h.step.run_id)
            return await asyncio.gather(
                h.session.dispatch(h.call("email.send", **SEND)),
                other.dispatch(h.call("email.send", **SEND)),
            )

        receipts = asyncio.run(compete())
        [pending] = EmailRepository(h.store).pending()
        assert all(r.failure and pending.message_id in r.failure.message for r in receipts)
        assert sorted(r.effect for r in receipts) == ["none", "uncertain"]
        # Both SMTP sessions may prepare DATA. Only the reservation owner submits a body.
        assert fixture.smtp_commands.count(b"DATA") == 2
        assert len(fixture.messages) == 1


def test_cancellation_closes_and_preserves_pending(
    tmp_path: Path, mail: tuple[MailFixture, dict[str, Any]]
) -> None:
    fixture, settings = mail
    fixture.smtp_result = "stall"
    with opened(tmp_path, email=settings) as h:

        async def cancel() -> None:
            task = asyncio.create_task(h.session.dispatch(h.call("email.send", **SEND)))
            assert await asyncio.to_thread(fixture.ready.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
            assert await asyncio.to_thread(fixture.disconnected.wait, 3)

        asyncio.run(cancel())
        assert len(EmailRepository(h.store).pending()) == len(fixture.messages) == 1
