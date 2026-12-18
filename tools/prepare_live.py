"""VPS管理者が実行する初回準備。稼働中の設定や旧DBを変更しない。"""

import argparse
import configparser
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import click
from dotenv import dotenv_values
from email_validator import validate_email
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import SQLAlchemyError

from app.config import load_config, validate_config
from tools.backup_target import ROOT, target

LIVE_DB = "tsunagudake_live"
STAGE = Path.home() / ".config" / "tsunagudake-live"
MAIL_KEYS = ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM")


class SetupError(Exception):
    pass


def prompt(title: str, *, secret: bool = False, default: str | None = None) -> str:
    value = str(click.prompt(title, hide_input=secret, default=default))
    if not value.strip() or not value.isprintable() or len(value) > 1024:
        raise SetupError("値が空か、使用できない文字があります。")
    return value


def address(title: str) -> str:
    return validate_email(prompt(title), check_deliverability=False).normalized


def settings(password: str, operator: str, contact: str) -> dict[str, str]:
    return {
        "APP_ENV": "production",
        "SECRET_KEY": secrets.token_hex(32),
        "DATABASE_URL": (
            f"mysql+pymysql://{LIVE_DB}:{quote(password, safe='')}"
            f"@127.0.0.1:3306/{LIVE_DB}?charset=utf8mb4"
        ),
        "BASE_URL": "https://tsunagudake.jp",
        "TRUSTED_HOSTS": "tsunagudake.jp",
        "SESSION_COOKIE_SECURE": "1",
        "PROXY_FIX": "1",
        "OPERATOR_NAME": operator,
        "PUBLIC_CONTACT": contact,
        "PUBLIC_SIGNUP": "0",
        "AI_DRIVER": "off",
        "LICENSE_OFFERS": "0",
        "LEDGER_ANCHOR_DIR": str(Path.home() / ".local/state/tsunagudake/ledger-live"),
    }


def mail_settings() -> dict[str, str]:
    host = prompt("メール送信サーバー名")
    port = prompt("SMTP over TLS のポート", default="465")
    if (
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]+", host)
        or not port.isdecimal()
        or not 1 <= int(port) <= 65535
    ):
        raise SetupError("メール送信サーバーとポートを確認してください。")
    return dict(
        SMTP_HOST=host,
        SMTP_PORT=port,
        SMTP_USERNAME=prompt("SMTP ユーザー名"),
        SMTP_PASSWORD=prompt("SMTP パスワード", secret=True),
        SMTP_FROM=address("送信元メールアドレス"),
    )


def env_text(values: Mapping[str, str]) -> str:
    # systemd と python-dotenv の双方で同じ値になるように記録する。
    lines = []
    for key, value in values.items():
        if (
            not value.isprintable()
            or not value.strip()
            or "\x00" in value
            or "${" in value
        ):
            raise SetupError(f"{key} に展開記法または制御文字は使えません。")
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{key}="{escaped}"\n')
    return "".join(lines)


def write_new(filepath: Path, content: str) -> None:
    fd = os.open(filepath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)


def write_stage(directory: Path, app: dict[str, str], mail: dict[str, str]) -> None:
    uri = make_url(app["DATABASE_URL"])
    if not uri.password or not uri.password.isprintable():
        raise SetupError("DBのパスワードを確認してください。")
    escaped = uri.password.replace("\\", "\\\\").replace('"', '\\"')
    config = (
        f'[client]\nhost=127.0.0.1\nport=3306\nuser={LIVE_DB}\npassword="{escaped}"\n'
    )
    files = {"app.env": env_text(app), "smtp.env": env_text(mail), "my.cnf": config}
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, content in files.items():
        write_new(directory / name, content)


def load_stage(directory: Path) -> dict[str, str]:
    for path in [
        directory,
        directory / "app.env",
        directory / "smtp.env",
        directory / "my.cnf",
    ]:
        mode = 0o700 if path == directory else 0o600
        if (
            path.is_symlink()
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o777 != mode
            or (path != directory and not path.is_file())
        ):
            raise SetupError("準備用ファイルの所有者と権限を確認してください。")
    app = dotenv_values(directory / "app.env", interpolate=False)
    mail = dotenv_values(directory / "smtp.env", interpolate=False)
    if (
        set(app) != set(settings("", "", ""))
        or set(mail) != set(MAIL_KEYS)
        or not all((app | mail).values())
        or app["APP_ENV"] != "production"
        or app["AI_DRIVER"] != "off"
        or app["PUBLIC_SIGNUP"] != "0"
        or app["LICENSE_OFFERS"] != "0"
    ):
        raise SetupError("実務用の初期設定を確認してください。")
    values = {key: str(value) for key, value in (app | mail).items()}
    validate_config(load_config(values))
    uri = values["DATABASE_URL"]
    if (
        target(uri, directory / "my.cnf") != ("127.0.0.1", 3306, LIVE_DB)
        or make_url(uri).username != LIVE_DB
    ):
        raise SetupError("専用の接続先を確認してください。")
    return values


@contextmanager
def connection(uri: str) -> Iterator[Connection]:
    engine = create_engine(uri, connect_args={"connect_timeout": 8})
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT DATABASE(), CURRENT_USER()")).one()
            if row[0] != LIVE_DB or row[1].split("@")[0] != LIVE_DB:
                raise SetupError("専用DB・専用ユーザーに限ります。")
            yield conn
    finally:
        engine.dispose()


def require_empty(conn: Connection) -> None:
    schema = inspect(conn)
    if schema.get_table_names() or schema.get_view_names():
        raise SetupError("空のDBに限ります。既存のデータは変更しません。")


def flask(values: dict[str, str], *args: str, mail: bool = False) -> None:
    env = {key: value for key, value in values.items() if mail or key not in MAIL_KEYS}
    env.update(
        FLASK_SKIP_DOTENV="1", PATH=os.defpath, HOME=str(Path.home()), LANG="C.UTF-8"
    )
    result = subprocess.run(
        [sys.executable, "-m", "flask", "--app", "app", *args],
        cwd=ROOT,
        env=env,
        stderr=subprocess.DEVNULL if args[0] == "db" else None,
    )
    if result.returncode:
        raise SetupError(f"{args[0]} に失敗しました。先の手順には進みません。")


def initialize(values: dict[str, str]) -> None:
    with connection(values["DATABASE_URL"]) as conn:
        require_empty(conn)
    flask(values, "db", "upgrade")
    flask(values, "sync-municipalities")
    flask(values, "verify-ledger")
    click.echo("初回の運営アカウントを作成します。")
    flask(values, "create-user", "--role", "admin")


def require_current(conn: Connection) -> None:
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    if MigrationContext.configure(conn).get_current_heads() != tuple(
        ScriptDirectory.from_config(cfg).get_heads()
    ):
        raise SetupError("実務用DBの版が一致しません。")


def check(values: dict[str, str], directory: Path) -> None:
    with connection(values["DATABASE_URL"]) as conn:
        require_current(conn)
    flask(values, "verify-live", mail=True)
    flask(values, "verify-ledger")
    # 同じ引数で実際に読めることだけ確認。控えの保管や復元試験は別に行う。
    test = subprocess.run(
        [
            "mysqldump",
            "--defaults-file=" + str(directory / "my.cnf"),
            "--protocol=TCP",
            "--host=127.0.0.1",
            "--port=3306",
            "--single-transaction",
            "--no-tablespaces",
            "--set-gtid-purged=OFF",
            "--default-character-set=utf8mb4",
            LIVE_DB,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if test.returncode:
        raise SetupError("専用DBのバックアップ読出しに失敗しました。")
    click.echo("準備用DBの読出しに成功。稼働中の設定は変更していません。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "check", "admin", "smtp"))
    action = parser.parse_args().action
    try:
        if os.getuid() == 0:
            raise SetupError("専用のアプリ実行ユーザーで起動してください。")
        os.umask(0o077)
        if action in {"init", "admin"} and not sys.stdin.isatty():
            raise SetupError("対話できる端末で起動してください。")
        if action == "init":
            if STAGE.exists() or STAGE.is_symlink():
                raise SetupError(
                    "準備用の設定が既にあります。check で確認してください。"
                )
            click.echo("新しい専用DBだけを初期化します。旧DBのパスワードは使いません。")
            app = settings(
                prompt("新しい専用DBのパスワード", secret=True),
                prompt("公開する運営者名"),
                address("公開する問い合わせ先メール"),
            )
            with connection(app["DATABASE_URL"]) as conn:
                require_empty(conn)
            mail = mail_settings()
            if not click.confirm("空の実務用DBにテーブルを作り、運営を登録しますか"):
                return 1
            write_stage(STAGE, app, mail)
            initialize(load_stage(STAGE))
        values = load_stage(STAGE)
        if action == "admin":
            with connection(values["DATABASE_URL"]) as conn:
                require_current(conn)
                if conn.execute(text("SELECT 1 FROM users LIMIT 1")).first():
                    raise SetupError("既存利用者がいるため、初回登録は行いません。")
            flask(values, "create-user", "--role", "admin")
        check(values, STAGE)
        if action == "smtp":
            flask(values, "check-smtp", mail=True)
        return 0
    except (SetupError, click.Abort) as exc:
        click.echo(str(exc) or "準備を中止しました。", err=True)
    except OSError, ValueError, SQLAlchemyError, KeyError, configparser.Error:
        click.echo("専用DBへの接続・設定・権限を確認してください。", err=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
