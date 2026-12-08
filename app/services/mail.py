import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Protocol
from urllib.parse import quote
from uuid import uuid4

from app.core.config import Settings
from app.services.exceptions import IntegrationUnavailable


class ResetMailer(Protocol):
    available: bool

    def send_reset(self, email: str, token: str) -> None: ...


def reset_message(settings, email, token):
    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = email
    message["Subject"] = "Reset your OCR Archive password"
    # The token travels in the URL fragment, which browsers never send to the server or logs.
    link = f"{settings.public_base_url.rstrip('/')}/#/reset/confirm?token={quote(token, safe='')}"
    message.set_content(
        f"A password reset was requested for your OCR Archive account.\n\n"
        f"Choose a new password here:\n{link}\n\n"
        f"Reset token: {token}\n\n"
        f"API clients can use this token with POST "
        f"{settings.public_base_url}/api/v1/auth/password-reset/confirm.\n"
        f"The link and token expire in {settings.reset_lifetime_seconds // 60} minutes.\n"
        "If you did not request this, ignore this message."
    )
    return message


class DevelopmentMailer:
    """Private .eml files for the development flow, never an HTTP-accessible inbox."""

    available = True

    def __init__(self, settings: Settings):
        self.settings = settings

    def send_reset(self, email, token):
        root = self.settings.mail_sink_path
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(
                f"{uuid4().hex}.eml",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
            with os.fdopen(fd, "wb") as output:
                output.write(reset_message(self.settings, email, token).as_bytes())
        finally:
            os.close(directory)


class SMTPMailer:
    available = True

    def __init__(self, settings: Settings):
        self.settings = settings

    def send_reset(self, email, token):
        with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=10) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if self.settings.smtp_username:
                smtp.login(
                    self.settings.smtp_username, self.settings.smtp_password.get_secret_value()
                )
            smtp.send_message(reset_message(self.settings, email, token))


class UnavailableMailer:
    """Null Object: password reset answers 503 instead of pretending to send mail."""

    available = False

    def send_reset(self, email, token):
        raise IntegrationUnavailable()


def create_mailer(settings):
    if settings.mail_backend == "smtp" and settings.smtp_host:
        return SMTPMailer(settings)
    if settings.environment != "production" and settings.mail_backend == "development":
        return DevelopmentMailer(settings)
    return UnavailableMailer()
