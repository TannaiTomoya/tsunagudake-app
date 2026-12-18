"""VPS担当者用。準備済み設定の配置、一般受付の検査・開始・停止。"""

import argparse
import configparser
import fcntl
import io
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path

import click
from dotenv import dotenv_values
from sqlalchemy.exc import SQLAlchemyError

from tools import prepare_live as setup
from tools.backup_target import ROOT, target
from tools.prepare_live import SetupError

CONF = Path.home() / ".config"
ACTIVE = {
    "my.cnf": CONF / "tsunagudake-backup/my.cnf",
    "smtp.env": CONF / "tsunagudake-mail/smtp.env",
    "app.env": ROOT / ".env",
}
APPROVED = 'POLICIES_CONFIRMED="1"\n'
WEB = "tsunagudake.service"
TIMERS = tuple(f"tsunagudake-{task}.timer" for task in ("mail", "daily", "backup"))
LOCK = Path.home() / ".local/state/tsunagudake/backups/.deploy.lock"


def private_file(path: Path) -> str:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
    ):
        raise SetupError("設定ファイルの所有者と権限（600）を確認してください。")
    return path.read_text(encoding="utf-8")


def replace_file(path: Path, content: str) -> None:
    # 一時ファイルも同じディレクトリ、同じ所有者と権限にする。
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def state(unit: str) -> str:
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "--property=ActiveState", "--value", unit],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode or not result.stdout.strip():
        raise SetupError(f"{unit} の状態を確認できません。")
    return result.stdout.strip()


def require_stopped() -> None:
    for unit in (WEB, *TIMERS, *(t.replace(".timer", ".service") for t in TIMERS)):
        if state(unit) != "inactive":
            raise SetupError(f"保守時間中に {unit} の停止を確認してください。")


def confirm(label: str) -> None:
    if not sys.stdin.isatty() or not click.confirm(label, default=False):
        raise SetupError("変更を中止しました。")


def check_stage(*, signup: bool) -> dict[str, str]:
    values = setup.load_stage(setup.STAGE)
    if values["BASE_URL"] != "https://tsunagudake.jp":
        raise SetupError("準備した公開URLを確認してください。")
    setup.check(values, setup.STAGE)
    if signup:
        setup.flask(values, "verify-live", "--signup", mail=True)
    setup.flask(values, "check-smtp", mail=True)
    return values


def install() -> None:
    staged = {name: private_file(setup.STAGE / name) for name in ACTIVE}
    values = check_stage(signup=False)
    before: dict[str, str] = {}
    for name, path in ACTIVE.items():
        parent = path.parent
        if name == "smtp.env" and not parent.exists():
            parent.mkdir(mode=0o700)
        info = parent.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
        ):
            raise SetupError("配置先ディレクトリの権限を確認してください。")
        if name != "smtp.env" or path.is_symlink() or path.exists():
            before[name] = private_file(path)
    old = dotenv_values(stream=io.StringIO(before["app.env"]), interpolate=False)
    if (
        old.get("APP_ENV") != "demo"
        or old.get("SECRET_KEY") == values["SECRET_KEY"]
        or target(old.get("DATABASE_URL") or "", ACTIVE["my.cnf"])[2] != "tsunagudake"
    ):
        raise SetupError("旧環境の初回切替だけに使えます。稼働設定を確認してください。")
    require_stopped()
    confirm(
        "旧DBと実務DBの控え・隔離復元、公開制限、自動反映停止を確認し、招待制に切り替えますか"
    )
    require_stopped()
    for name, path in ACTIVE.items():
        if name not in before:
            changed = path.is_symlink() or path.exists()
        else:
            changed = private_file(path) != before[name]
        if changed or private_file(setup.STAGE / name) != staged[name]:
            raise SetupError("設定が変わりました。再検査してください。")
    archive = Path(tempfile.mkdtemp(dir=CONF, prefix="tsunagudake-before-"))
    for name, content in before.items():
        setup.write_new(archive / name, content)
    click.echo(f"旧設定の保管先は {archive} です。公開・共有しないでください。")
    # Web用を最後に配置する。中断してもサービスを自動で開始しない。
    try:
        for name, path in ACTIVE.items():
            replace_file(path, staged[name])
    except OSError:
        raise SetupError(
            "配置が中断されました。起動せず、保管した旧設定と配置先を照合してください。"
        ) from None
    click.echo(
        "配置しました。管理者がサービスを起動し、運営のログインと二段階認証を確認してください。"
    )


def match_stage() -> str:
    current = {name: private_file(path) for name, path in ACTIVE.items()}
    for name, content in current.items():
        if name == "app.env":
            content = content.removesuffix(APPROVED)
        if content != private_file(setup.STAGE / name):
            raise SetupError("準備済み設定との差分を管理者が確認してください。")
    return current["app.env"]


def web_ready(signup: bool) -> bool:
    for path, expected in (
        ("/healthz", 200),
        ("/login", 200),
        ("/start", 200 if signup else 404),
        ("/demo/enter", 404),
    ):
        http = HTTPConnection("127.0.0.1", 8000, timeout=3)
        try:
            http.request(
                "GET",
                path,
                headers={"Host": "tsunagudake.jp", "X-Forwarded-Proto": "https"},
            )
            response = http.getresponse()
            if response.status != expected or (
                path == "/healthz" and response.read(8) != b"ok"
            ):
                return False
        except OSError, HTTPException:
            return False
        finally:
            http.close()
    return True


def restart(signup: bool) -> bool:
    try:
        result = subprocess.run(
            ["sudo", "-n", "/usr/bin/systemctl", "restart", WEB],
            capture_output=True,
            timeout=60,
        )
    except OSError, subprocess.TimeoutExpired:
        return False
    if not result.returncode:
        for _ in range(15):
            if web_ready(signup):
                return True
            time.sleep(1)
    return False


def verify() -> str:
    before = match_stage()
    if not web_ready(False):
        raise SetupError("ログインが有効で一般受付が停止中の環境で実行してください。")
    for unit in TIMERS:
        if state(unit) != "active":
            raise SetupError(f"{unit} を確認してください。")
    check_stage(signup=True)
    return before


def open_signup() -> None:
    before = verify()
    marker = 'PUBLIC_SIGNUP="0"\n'
    if before.count(marker) != 1:
        raise SetupError("一般受付の初期設定を確認してください。")
    confirm(
        "利用規約とプライバシーポリシーの現行文面を専門家と確認し、運営として確定しましたか"
    )
    confirm(
        "招待メールの受信・登録と日次の控え・復元を確認し、一般の新規申込を受け付けますか"
    )
    if match_stage() != before:
        raise SetupError("設定が変わりました。再検査してください。")
    updated = (
        before.removesuffix(APPROVED).replace(marker, 'PUBLIC_SIGNUP="1"\n') + APPROVED
    )
    path = ACTIVE["app.env"]
    replace_file(path, updated)
    try:
        if restart(True):
            click.echo(
                "ログインと一般受付の起動を確認しました。公開URLでも確認してください。"
            )
            return
    except KeyboardInterrupt:
        pass
    replace_file(path, before)
    if not restart(False):
        raise SetupError(
            "設定を戻しました。公開アクセスを制限し、管理者がサービスの起動を確認してください。"
        )
    raise SetupError(
        "開始確認に失敗したため招待制に戻しました。申込記録は消していません。"
    )


def close_signup() -> None:
    # メールやDBの障害時にも、他の設定を変えずに一般受付だけを停止できる。
    path = ACTIVE["app.env"]
    before = private_file(path)
    env = dotenv_values(stream=io.StringIO(before), interpolate=False)
    if env.get("APP_ENV") != "production" or env.get("PUBLIC_SIGNUP") != "1":
        raise SetupError("一般受付中の実務環境でのみ実行できます。")
    updated, count = re.subn(
        r'(?m)^PUBLIC_SIGNUP=(?:"1"|1)$', 'PUBLIC_SIGNUP="0"', before
    )
    if (
        count != 1
        or dotenv_values(stream=io.StringIO(updated), interpolate=False).get(
            "PUBLIC_SIGNUP"
        )
        != "0"
    ):
        raise SetupError("一般受付の設定行を確認してください。")
    confirm("ログインを残し、新規の一般受付を停止しますか")
    if private_file(path) != before:
        raise SetupError("設定が変わりました。再検査してください。")
    replace_file(path, updated)
    if not restart(False):
        raise SetupError(
            "設定は停止に変更済みです。管理者が再起動と公開状態を確認してください。"
        )
    click.echo("一般受付の停止とログインの継続を確認しました。")


def status() -> None:
    """接続先・連絡先・鍵やDBの中身は表示しない。"""
    stage = setup.STAGE
    env = dotenv_values(
        stream=io.StringIO(private_file(ACTIVE["app.env"])), interpolate=False
    )
    if env.get("APP_ENV") == "demo":
        if not stage.exists():
            click.echo("専用DBの作成後に tools.prepare_live init を実行してください。")
        else:
            click.echo(
                "準備用ファイルあり。tools.prepare_live smtp で確認してください。"
            )
    elif env.get("APP_ENV") == "production":
        public = env.get("PUBLIC_SIGNUP") == "1"
        click.echo("実務設定。一般受付中です。" if public else "実務設定。招待制です。")
        if not web_ready(public):
            click.echo("Web の応答と設定が一致しません。起動状態を確認してください。")
        for timer in TIMERS:
            if state(timer) != "active":
                click.echo(f"{timer} の起動を確認してください。")
        if not public:
            click.echo(
                "運営の二段階認証後に tools.live_switch verify を実行してください。"
            )
    else:
        raise SetupError("実務移行の対象環境か確認してください。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("status", "install", "verify", "open", "close")
    )
    action = parser.parse_args().action
    try:
        if os.getuid() == 0:
            raise SetupError("アプリ実行ユーザーで実行してください。")
        os.umask(0o077)
        if action == "status":
            status()
            return 0
        with LOCK.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if action == "install":
                install()
            elif action == "verify":
                verify()
                click.echo(
                    "受付開始前の検査を通過しました。設定変更やメール送信は行っていません。"
                )
            elif action == "open":
                open_signup()
            else:
                close_signup()
        return 0
    except (SetupError, click.Abort) as exc:
        click.echo(str(exc) or "処理を中止しました。", err=True)
    except BlockingIOError:
        click.echo("別の更新が進んでいます。終了後に実行してください。", err=True)
    except (
        OSError,
        ValueError,
        SQLAlchemyError,
        KeyError,
        configparser.Error,
        subprocess.SubprocessError,
    ):
        click.echo("設定・権限・サービスと実務用DBの状態を確認してください。", err=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
