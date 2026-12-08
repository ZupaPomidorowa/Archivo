from email import policy
from email.parser import BytesParser
from unittest.mock import MagicMock

from app.services.mail import DevelopmentMailer, SMTPMailer


def test_development_reset_mail_is_private(settings, tmp_path):
    settings.mail_sink_path = tmp_path / "mail"
    DevelopmentMailer(settings).send_reset("student@example.com", "test-reset-token")
    messages = list(settings.mail_sink_path.glob("*.eml"))
    assert len(messages) == 1
    assert messages[0].stat().st_mode & 0o777 == 0o600
    text = BytesParser(policy=policy.default).parsebytes(messages[0].read_bytes()).get_content()
    assert "test-reset-token" in text
    assert "/api/v1/auth/password-reset/confirm" in text
    # The frontend link keeps the token in the fragment, which is never sent to the server.
    assert f"{settings.public_base_url}/#/reset/confirm?token=test-reset-token" in text


def test_smtp_requires_tls_before_sending(settings, monkeypatch):
    smtp_factory = MagicMock()
    smtp = smtp_factory.return_value.__enter__.return_value
    monkeypatch.setattr("app.services.mail.smtplib.SMTP", smtp_factory)
    settings.smtp_host = "smtp.example.com"
    settings.smtp_username = "test-user"
    SMTPMailer(settings).send_reset("student@example.com", "test-reset-token")
    names = [call[0] for call in smtp.mock_calls]
    assert names.index("starttls") < names.index("login") < names.index("send_message")
    message = smtp.send_message.call_args.args[0]
    assert message["To"] == "student@example.com"
    assert "test-reset-token" in message.get_content()
