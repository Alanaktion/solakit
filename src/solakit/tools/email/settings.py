"""Email configuration and grant constraints shared by admission and dispatch."""

from typing import Annotated

from pydantic import Field, field_validator

from solakit.records import Origin, Value
from solakit.tools.email.transport import mailbox_address

EMAIL_READ = frozenset({"email.search", "email.read"})
EMAIL_WRITE = frozenset({"email.reply", "email.send"})
EmailHost = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.:-]{0,252}$")]
EmailPort = Annotated[int, Field(ge=1, le=65535)]


class SmtpSettings(Value):
    host: EmailHost
    port: EmailPort = 465
    recipients: Annotated[tuple[str, ...], Field(max_length=128)] = ()

    @field_validator("recipients", mode="before")
    @classmethod
    def recipient_sequence(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value

    @field_validator("recipients")
    @classmethod
    def exact_recipients(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted({mailbox_address(address) for address in value}))


class EmailSettings(Value):
    imap_host: EmailHost
    imap_port: EmailPort = 993
    inbox: Annotated[str, Field(pattern=r"^[ -~]{1,255}$")] = "INBOX"
    username: Annotated[str, Field(pattern=r"^[!-~]{1,254}$")]
    sender: str
    password_env: Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")] = Field(repr=False)
    smtp: SmtpSettings | None = None

    @field_validator("sender")
    @classmethod
    def exact_sender(cls, value: str) -> str:
        return mailbox_address(value)


def available_tools(settings: EmailSettings | None, origin: Origin) -> frozenset[str]:
    if settings is None:
        return frozenset()
    if settings.smtp and settings.smtp.recipients and origin == Origin.INTERACTIVE:
        return EMAIL_READ | EMAIL_WRITE
    return EMAIL_READ


def unavailable_tools(settings: EmailSettings | None, origin: Origin) -> frozenset[str]:
    return (EMAIL_READ | EMAIL_WRITE) - available_tools(settings, origin)
