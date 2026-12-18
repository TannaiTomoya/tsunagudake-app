"""T77 実務への切替準備。実サービスや実在の設定は使わない。"""

import gzip
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from app.config import load_config
from tools import backup_target, prepare_live

ROOT = Path(__file__).resolve().parents[2]


def _stage(folder: Path) -> dict[str, str]:
    app = prepare_live.settings('a/@#%?:+\\$"', '運営 "例"', "contact@example.org")
    mail = dict(
        SMTP_HOST="smtp.example.org",
        SMTP_PORT="465",
        SMTP_USERNAME="test",
        SMTP_PASSWORD='p#%\\"!$test',
        SMTP_FROM="sender@example.org",
    )
    prepare_live.write_stage(folder, app, mail)
    return app | mail


def test_t77_stage(tmp_path: Path) -> None:
    assert not load_config({"APP_ENV": "production"})["PUBLIC_SIGNUP"]
    assert load_config({"APP_ENV": "production", "PUBLIC_SIGNUP": "1"})["PUBLIC_SIGNUP"]
    folder = tmp_path / "stage"
    expected = _stage(folder)
    assert prepare_live.load_stage(folder) == expected
    cfg = folder / "my.cnf"
    assert make_url(expected["DATABASE_URL"]).password == 'a/@#%?:+\\$"'
    assert backup_target.target(expected["DATABASE_URL"], cfg) == (
        "127.0.0.1",
        3306,
        "tsunagudake_live",
    )
    with pytest.raises(FileExistsError):
        _stage(folder)
    with pytest.raises(prepare_live.SetupError):
        prepare_live.env_text({"NAME": "one\nTWO=3"})
    uri = expected["DATABASE_URL"]
    for invalid in (
        uri.replace("127.0.0.1", "localhost"),
        uri.replace("3306", "3307"),
        uri.replace("tsunagudake_live", "other"),
        uri + "&unix_socket=filename",
    ):
        with pytest.raises(ValueError):
            backup_target.target(invalid, cfg)
    cfg.chmod(0o644)
    with pytest.raises(prepare_live.SetupError):
        prepare_live.load_stage(folder)
    with pytest.raises(ValueError):
        backup_target.target(uri, cfg)


def test_t77_refuse_existing_db() -> None:
    with create_engine("sqlite://").begin() as conn:
        prepare_live.require_empty(conn)
        conn.execute(text("CREATE TABLE existing (id INTEGER)"))
        with pytest.raises(prepare_live.SetupError):
            prepare_live.require_empty(conn)


def test_t77_isolate_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "unused")
    values = _stage(tmp_path / "stage")
    with patch("tools.prepare_live.subprocess.run") as run:
        run.return_value.returncode = 0
        prepare_live.flask(values, "db", "upgrade")
        env = run.call_args.kwargs["env"]
        assert env["DATABASE_URL"] == values["DATABASE_URL"]
        assert env["FLASK_SKIP_DOTENV"] == "1"
        assert not ({"TEST_DATABASE_URL", *prepare_live.MAIL_KEYS} & env.keys())
        prepare_live.flask(values, "check-smtp", mail=True)
        assert run.call_args.kwargs["env"]["SMTP_PASSWORD"] == values["SMTP_PASSWORD"]


@pytest.mark.parametrize("schema", ["tsunagudake", "tsunagudake_live"])
def test_t77_daily_backup(tmp_path: Path, schema: str) -> None:
    folder = tmp_path / "stage"
    _stage(folder)
    (folder / "s3.env").touch(mode=0o600)
    deploy = tmp_path / "deploy"
    scripts = tmp_path / "tools"
    bins = tmp_path / ".venv/bin"
    state = tmp_path / "out"
    for path in (deploy, scripts, bins):
        path.mkdir(parents=True)
    shutil.copyfile(ROOT / "deploy/backup.sh", deploy / "backup.sh")
    shutil.copyfile(ROOT / "tools/backup_target.py", scripts / "backup_target.py")
    for exe, script in {
        "python": f'exec {shlex.quote(sys.executable)} "$@"',
        "mysqldump": 'printf "%s\\n" "$@"',
        "uv": 'printf "%s\\n" "$@" > ../uploaded',
    }.items():
        path = bins / exe
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o700)
    env = dict(
        BACKUP_CONFIG_DIR=str(folder),
        BACKUP_STATE_DIR=str(state),
        PATH=str(bins) + ":" + os.defpath,
        HOME=str(tmp_path),
    )
    conf = tmp_path / ".env"
    uri = f"mysql+pymysql://test:placeholder@127.0.0.1/{schema}"
    conf.write_text("DATABASE_URL=" + uri + "\n")
    result = subprocess.run(
        ["bash", str(deploy / "backup.sh")], env=env, capture_output=True
    )
    assert result.returncode == 0, result.stderr
    base = state if schema == "tsunagudake" else state / schema
    (archive,) = base.glob("*.sql.gz")
    with gzip.open(archive, "rt") as stream:
        args = stream.read().splitlines()
        assert (
            args[-1] == schema and "--host=127.0.0.1" in args and "--port=3306" in args
        )
    assert (tmp_path / "uploaded").read_text().splitlines()[-2:] == [
        "--database",
        schema,
    ]
    conf.write_text("DATABASE_URL=" + uri.replace("127.0.0.1", "localhost") + "\n")
    failed = subprocess.run(
        ["bash", str(deploy / "backup.sh")], env=env, capture_output=True
    )
    assert failed.returncode != 0 and b"placeholder" not in failed.stderr
    assert list(state.rglob("*.sql.gz")) == [archive]


def test_t77_mysql_upgrade_clean_schema(tmp_path: Path) -> None:
    url = make_url(os.environ.get("TEST_DATABASE_URL") or "sqlite://")
    if url.get_backend_name() != "mysql" or url.database != "tsunagudake_test":
        pytest.skip("MySQL のテスト DB が必要です。")
    name = "tsunagudake_test_" + uuid4().hex
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(CreateSchema(name))
    isolated = create_engine(url.set(database=name))
    try:
        values = _stage(tmp_path / "stage")
        values["DATABASE_URL"] = isolated.url.render_as_string(hide_password=False)
        # CI用のDBとアカウントは実務用の照合を通らない。
        with (
            pytest.raises(prepare_live.SetupError),
            prepare_live.connection(values["DATABASE_URL"]),
        ):
            pytest.fail("テストDBの接続を拒否してください")
        with isolated.connect() as conn:
            prepare_live.require_empty(conn)
        for command in (
            ("db", "upgrade"),
            ("sync-municipalities",),
            ("verify-ledger",),
        ):
            prepare_live.flask(values, *command)
        with isolated.connect() as conn:
            with pytest.raises(prepare_live.SetupError):
                prepare_live.require_empty(conn)
            prepare_live.require_current(conn)
            assert conn.scalar(text("SELECT COUNT(*) FROM users")) == 0
    finally:
        isolated.dispose()
        with engine.begin() as conn:
            conn.execute(DropSchema(name))
        engine.dispose()
