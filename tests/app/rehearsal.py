"""Legacy scenarios are only mounted by the isolated regression suite."""

from pathlib import Path

import click
import pytest
from flask import Blueprint, Flask, render_template, request
from flask.typing import ResponseReturnValue
from flask_wtf import FlaskForm
from jinja2 import ChoiceLoader, FileSystemLoader
from rehearsal_data import ACCOUNTS
from wtforms import PasswordField  # type: ignore[import-untyped]
from wtforms.validators import InputRequired, Length  # type: ignore[import-untyped]

from app import create_app
from app.blueprints.auth import start_session
from app.extensions import db
from app.models import Role
from app.services.auth import authenticate

bp = Blueprint("demo", __name__, url_prefix="/demo")

LABELS = {
    Role.OFFICE: "会計事務所として見る",
    Role.TSUNAGITE: "つなぎ手として見る",
    Role.MUNICIPALITY: "自治体として見る",
}


class DemoEntryForm(FlaskForm):  # type: ignore[misc]
    password = PasswordField(
        "発表用の合言葉", validators=[InputRequired(), Length(max=1024)]
    )


@bp.route("/enter", methods=["GET", "POST"])
def enter() -> ResponseReturnValue:
    form = DemoEntryForm()
    if form.validate_on_submit():
        email = next(
            (
                address
                for role, address in ACCOUNTS.items()
                if role == request.form.get("role")
            ),
            None,
        )
        if email is not None:
            user = authenticate(email, form.password.data)
            if user is not None and user.role.value == request.form.get("role"):
                return start_session(user)
    if form.is_submitted():
        return render_template(
            "auth/demo_enter.html", form=form, labels=LABELS, failed=True
        ), 401
    return render_template("auth/demo_enter.html", form=form, labels=LABELS)


def rehearsal_app(monkeypatch: pytest.MonkeyPatch, config: dict[str, object]) -> Flask:
    assert config["SQLALCHEMY_DATABASE_URI"] == "sqlite://"
    app = create_app(config)
    monkeypatch.setattr("app.services.auth._can_sign_in", lambda user: user.is_active)
    assert app.jinja_loader is not None
    app.jinja_loader = ChoiceLoader(
        [app.jinja_loader, FileSystemLoader(str(Path(__file__).parent / "fixtures"))]
    )
    app.register_blueprint(bp)

    def run_demo(*, reset: bool) -> None:
        from rehearsal_data import (
            DemoError,
            clear_demo,
            demo_allowed,
            demo_password,
            seed_demo,
        )
        from sqlalchemy.exc import SQLAlchemyError

        if not demo_allowed():
            raise click.ClickException(
                "デモ操作は demo・development 環境で実行してください。"
            )
        try:
            password = demo_password()
            if reset:
                clear_demo()
            created = seed_demo(password)
            db.session.commit()
        except DemoError as exc:
            db.session.rollback()
            raise click.ClickException(str(exc)) from None
        except SQLAlchemyError:
            db.session.rollback()
            raise click.ClickException(
                "デモを保存できませんでした。既存のデータとマイグレーションをご確認ください。"
            ) from None
        click.echo(
            "デモを用意しました。" if created else "デモはすでに用意されています。"
        )

    @app.cli.command("seed-demo")
    def seed_demo_command() -> None:
        run_demo(reset=False)

    @app.cli.command("reset-demo")
    @click.option("--yes", is_flag=True, help="既存のデモデータを初期化します。")
    def reset_demo_command(yes: bool) -> None:
        if not yes:
            raise click.ClickException("デモの初期化には --yes を指定してください。")
        run_demo(reset=True)

    return app
