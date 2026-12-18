import os
import re
from urllib.parse import urlsplit

import click
from email_validator import EmailNotValidError, validate_email
from flask import Flask
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    Invitation,
    Municipality,
    Office,
    OutboxMail,
    Role,
    SecondFactor,
    Talent,
    User,
)
from app.services.municipalities import allowed


def _signup_issues(app: Flask) -> list[str]:
    """初回登録後、一般受付を開く前に検査する。設定値は出力しない。"""
    from tools.prepare_live import LIVE_DB

    issues = []
    cfg = app.config
    database = make_url(cfg["SQLALCHEMY_DATABASE_URI"])
    if database.database != LIVE_DB or database.username != LIVE_DB:
        issues.append("実務専用のDBと接続ユーザーを確認してください。")
    if not cfg["RATE_LIMIT_ENABLED"]:
        issues.append("ログインと申込の回数制限を有効にしてください。")
    base = urlsplit(cfg["BASE_URL"])
    if (
        not cfg["PROXY_FIX"]
        or base.scheme != "https"
        or base.hostname not in cfg["TRUSTED_HOSTS"]
    ):
        issues.append("公開URL・許可ホスト・プロキシ設定を確認してください。")
    if not cfg["OPERATOR_NAME"].strip() or not cfg["OPERATOR_NAME"].isprintable():
        issues.append("公開する運営者名を確認してください。")
    try:
        validate_email(cfg["PUBLIC_CONTACT"], check_deliverability=False)
        validate_email(os.environ.get("SMTP_FROM", ""), check_deliverability=False)
    except EmailNotValidError:
        issues.append("公開連絡先と送信元のメールアドレスを確認してください。")
    port = os.environ.get("SMTP_PORT", "465")
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]+", os.environ.get("SMTP_HOST", ""))
        or not re.fullmatch(r"[0-9]{1,5}", port)
        or not 1 <= int(port) <= 65535
    ):
        issues.append("メール送信サーバーとポートを確認してください。")
    return issues


def init_cli(app: Flask) -> None:
    @app.cli.command("check-smtp")
    def check_smtp_connection() -> None:
        """実務用の SMTP に接続し認証する。メールは送信しない。"""
        from app.services.mail import MailError, check_smtp

        if app.config["APP_ENV"] != "production":
            raise click.ClickException("実務環境を指定してください。")
        try:
            check_smtp()
        except MailError as exc:
            raise click.ClickException(str(exc)) from None
        click.echo("SMTP の接続と認証を確認しました。メールは送っていません。")

    @app.cli.command("verify-live")
    @click.option("--signup", is_flag=True, help="一般受付の開始条件も検査します。")
    def verify_live(signup: bool) -> None:
        """切替時の確認だけを行う。DB は更新せず、メールも送らない。"""
        issues = []
        if app.config["APP_ENV"] != "production":
            issues.append("実務環境を指定してください。")
        if any(
            db.session.scalar(select(table.id).where(table.is_demo.is_(True)).limit(1))
            is not None
            for table in (Office, User, Invitation, OutboxMail)
        ):
            issues.append("発表用データがあります。実務用の別DBを確認してください。")
        admins = select(User.id).where(
            User.role == Role.ADMIN,
            User.is_active.is_(True),
            User.is_demo.is_(False),
        )
        if signup:
            issues.extend(_signup_issues(app))
            admins = admins.join(SecondFactor).where(
                SecondFactor.last_step.is_not(None),
                SecondFactor.enrollment_ticket.is_(None),
                User.last_login_at.is_not(None),
            )
        if not db.session.scalar(admins.limit(1)):
            issues.append(
                "運営アカウントで二段階認証を完了してください。"
                if signup
                else "運営アカウントを準備してください。"
            )
        if not db.session.scalar(
            select(Municipality.id).where(~Municipality.code.startswith("9"))
        ):
            issues.append("市区町村一覧を同期してください。")
        if not all(
            os.environ.get(name)
            for name in ("SMTP_HOST", "SMTP_FROM", "SMTP_USERNAME", "SMTP_PASSWORD")
        ):
            issues.append("メール送信設定を確認してください。")
        if not app.config["PUBLIC_CONTACT"]:
            issues.append("運営の公開連絡先を設定してください。")
        if issues:
            raise click.ClickException(" ".join(issues))
        if signup:
            click.echo(
                "一般受付の設定と運営の二段階認証を確認しました。"
                "受付状態は変更していません。招待メールの到着は別途確認してください。"
            )
            return
        click.echo(
            "初期設定を確認しました。招待の実送信・二段階認証は別途確認してください。"
        )

    @app.cli.command("create-user")
    @click.option("--email", prompt="メールアドレス")
    @click.option("--display-name", prompt="表示名")
    @click.option(
        "--role", type=click.Choice([role.value for role in Role]), prompt="ロール"
    )
    @click.option(
        "--municipality-code", help="つなぎ手のプロフィールを作る市町村のコード"
    )
    def create_user(
        email: str, display_name: str, role: str, municipality_code: str | None
    ) -> None:
        municipality = None
        if municipality_code is not None:
            if role != Role.TSUNAGITE:
                raise click.ClickException("市町村コードはつなぎ手に指定してください。")
            municipality = db.session.scalar(
                select(Municipality).where(Municipality.code == municipality_code)
            )
            # このコマンドが作るのは通常のアカウントなので、実在の町だけ。
            if not allowed(municipality, demo=False):
                raise click.ClickException("登録済みの市町村コードを指定してください。")
        try:
            address = validate_email(
                email.strip(), check_deliverability=False
            ).normalized.lower()
        except EmailNotValidError:
            raise click.ClickException("メールアドレスを確認してください。") from None
        if len(address) > 255 or not 1 <= len(display_name.strip()) <= 100:
            raise click.ClickException(
                "メールアドレスと表示名の長さを確認してください。"
            )
        password = click.prompt("パスワード", hide_input=True, confirmation_prompt=True)
        if not 12 <= len(password) <= 1024:
            raise click.ClickException("パスワードは12〜1024文字で入力してください。")
        user = User(email=address, display_name=display_name.strip(), role=Role(role))
        user.set_password(password)
        db.session.add(user)
        try:
            if municipality is not None:
                db.session.flush()
                db.session.add(Talent(user_id=user.id, municipality_id=municipality.id))
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            raise click.ClickException("ユーザーを作成できませんでした。") from None
        click.echo("ユーザーを作成しました。")

    @app.cli.command("verify-ledger")
    def verify_ledger() -> None:
        from app.services.ledger import ledger_failures

        failures = [
            f"困りごと {need_id} / 行 {seq}" for need_id, seq in ledger_failures()
        ]
        if failures:
            raise click.ClickException("台帳の不一致: " + "、".join(failures))
        click.echo("台帳の検証が完了しました。")

    @app.cli.command("anchor-ledger")
    def anchor_ledger_command() -> None:
        """全部の鎖を検証し、鎖の最後のハッシュを DB の外に控える（毎日）。"""
        from pathlib import Path

        from sqlalchemy.exc import SQLAlchemyError

        from app.models import today_in_japan
        from app.services.anchor import anchor_ledger

        directory = Path(
            app.config["LEDGER_ANCHOR_DIR"]
            or Path(app.instance_path) / "ledger-anchors"
        )
        try:
            result = anchor_ledger(directory, today_in_japan())
        except OSError:
            db.session.rollback()
            raise click.ClickException(
                "控えのフォルダに書けませんでした。LEDGER_ANCHOR_DIR をご確認ください。"
            ) from None
        except SQLAlchemyError:
            db.session.rollback()
            raise click.ClickException(
                "控えを保存できませんでした。マイグレーションをご確認ください。"
            ) from None
        click.echo(
            f"鎖{result.chains}本・{result.entries}行を確かめました。"
            + (
                "控えを保存しました。"
                if result.created
                else "今日の控えは保存済みです。"
            )
        )
        click.echo(f"まとめた印: {result.digest}")
        if result.problems:
            raise click.ClickException(
                "台帳の不一致（運営に知らせました）: " + "、".join(result.problems)
            )

    @app.cli.command("sync-municipalities")
    def sync_municipalities() -> None:
        """市町村の一覧（総務省のコード）から、無い行だけを足す。"""
        from sqlalchemy.exc import SQLAlchemyError

        from app.services.municipalities import load_source, sync

        try:
            result = sync(load_source())
        except (OSError, KeyError, ValueError) as exc:
            raise click.ClickException(
                f"市町村の一覧を読めませんでした。{exc}"
            ) from None
        except SQLAlchemyError:
            db.session.rollback()
            raise click.ClickException(
                "市町村を保存できませんでした。マイグレーションをご確認ください。"
            ) from None
        click.echo(
            f"市町村を{result.added}件足しました。"
            f"すでにある{result.kept}件は、そのままです。"
        )
        if result.different:
            click.echo(
                f"名前か都道府県が一覧と違う行が{result.different}件あります。"
                "直していません。"
            )

    @app.cli.command("send-mail")
    def send_mail() -> None:
        from app.services.mail import MailError, send_pending

        try:
            sent = send_pending()
        except MailError as exc:
            raise click.ClickException(str(exc)) from None
        click.echo(f"{sent}件のメールを送信しました。")

    @app.cli.command("prune-audit")
    def prune_audit() -> None:
        """監査記録の IP の印を、180日たったら消す（行は残す）。"""
        from datetime import timedelta

        from app.models import AuditLog, utc_now

        limit = utc_now() - timedelta(days=180)
        rows = db.session.scalars(
            select(AuditLog).where(
                AuditLog.ip_hash.is_not(None), AuditLog.created_at < limit
            )
        ).all()
        for row in rows:
            row.ip_hash = None
        db.session.commit()
        click.echo(f"監査記録{len(rows)}件から、IP の印を消しました。")
