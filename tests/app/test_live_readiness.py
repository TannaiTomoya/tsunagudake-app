"""T80 実務用設定で一般受付を始める前の検査。接続はテスト内の SQLite に限定。"""

from unittest.mock import patch

import pytest
from flask import Flask
from sqlalchemy import select
from test_identity import identity_app as identity_app

from app.config import load_config
from app.extensions import db
from app.models import Role, SecondFactor, User, utc_now
from tools.prepare_live import settings


@pytest.fixture
def ready(identity_app: Flask, monkeypatch: pytest.MonkeyPatch) -> Flask:
    # テスト用のエンジンを作成した後、検査する設定だけを差し替える。
    identity_app.config.update(
        load_config(settings("test-only", "架空運営", "contact@example.org"))
    )
    for key, value in {
        "SMTP_HOST": "smtp.example.org",
        "SMTP_PORT": "465",
        "SMTP_FROM": "sender@example.org",
        "SMTP_USERNAME": "test-only",
        "SMTP_PASSWORD": "test-only",
    }.items():
        monkeypatch.setenv(key, value)
    with identity_app.app_context():
        admin = db.session.scalar(select(User).where(User.role == Role.ADMIN))
        assert admin
        admin.last_login_at = utc_now()
        db.session.add(
            SecondFactor(user_id=admin.id, secret_cipher="test-only", last_step=1)
        )
        db.session.commit()
    return identity_app


def test_t80_signup_check_does_not_open_or_send(ready: Flask) -> None:
    runner = ready.test_cli_runner()
    with patch("app.services.mail.smtplib.SMTP_SSL") as smtp:
        for enabled in (False, True):
            ready.config["PUBLIC_SIGNUP"] = enabled
            result = runner.invoke(args=["verify-live", "--signup"])
            assert result.exit_code == 0, result.output
            assert "受付状態は変更していません" in result.output
            assert ready.config["PUBLIC_SIGNUP"] is enabled
            assert "test-only" not in result.output and "@" not in result.output
        smtp.assert_not_called()


def test_t80_setup_can_precede_mfa_but_signup_cannot(ready: Flask) -> None:
    runner = ready.test_cli_runner()
    with ready.app_context():
        factor = db.session.scalar(select(SecondFactor))
        assert factor
        factor.last_step = None
        factor.enrollment_ticket = "pending"
        db.session.commit()
    assert runner.invoke(args=["verify-live"]).exit_code == 0
    result = runner.invoke(args=["verify-live", "--signup"])
    assert result.exit_code == 1 and "二段階認証" in result.output
    assert "pending" not in result.output


def test_t80_signup_requires_an_active_enrolled_admin(ready: Flask) -> None:
    with ready.app_context():
        admin = db.session.scalar(select(User).where(User.role == Role.ADMIN))
        second = db.session.scalar(select(User).where(User.role == Role.TSUNAGITE))
        assert admin and second
        admin.is_active = False
        second.role = Role.ADMIN
        db.session.commit()
    result = ready.test_cli_runner().invoke(args=["verify-live", "--signup"])
    assert result.exit_code == 1 and "二段階認証" in result.output


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("RATE_LIMIT_ENABLED", False, "回数制限"),
        ("PROXY_FIX", False, "プロキシ"),
        ("TRUSTED_HOSTS", ["other.invalid"], "許可ホスト"),
        ("OPERATOR_NAME", " ", "運営者名"),
        ("PUBLIC_CONTACT", "invalid-contact", "公開連絡先"),
        ("SMTP_FROM", "invalid-from", "送信元"),
        ("SMTP_PORT", "65536", "ポート"),
        ("SMTP_HOST", "invalid host", "メール送信サーバー"),
        ("SQLALCHEMY_DATABASE_URI", "mysql+pymysql://localhost/tsunagudake", "専用"),
    ],
)
def test_t80_signup_rejects_unsafe_settings(
    ready: Flask,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    value: object,
    expected: str,
) -> None:
    if key.startswith("SMTP_"):
        monkeypatch.setenv(key, str(value))
    else:
        ready.config[key] = value
    result = ready.test_cli_runner().invoke(args=["verify-live", "--signup"])
    assert result.exit_code == 1 and expected in result.output
    assert "test-only" not in result.output and "invalid" not in result.output
