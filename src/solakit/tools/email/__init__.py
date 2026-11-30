"""Email integration declaration shared by runtime and offline storage tools."""

from solakit.tools.email.schema import STORAGE
from solakit.tools.email.settings import EMAIL_READ, EMAIL_WRITE, EmailSettings, unavailable_tools
from solakit.tools.integration import Integration, RegisteredTool


def tools() -> tuple[RegisteredTool, ...]:
    # Evidence recovery can load the declaration without constructing tool handlers.
    from solakit.tools.email.handlers import email_tools

    return email_tools()


EMAIL = Integration[EmailSettings](
    tools=tools,
    explicit_names=EMAIL_READ | EMAIL_WRITE,
    request_verbs=frozenset({"find", "send", "reply"}),
    settings_field="email",
    settings=lambda profile: profile.email,
    unavailable_tools=unavailable_tools,
    redacted_settings=("password_env",),
    storage=STORAGE,
)
