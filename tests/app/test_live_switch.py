"""T80 設定の切替。作業用ディレクトリと代替のサービスでのみ確認する。"""

import stat
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_live_setup import _stage

from app.config import load_config
from tools import live_switch as switch
from tools import prepare_live as setup


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    staged = tmp_path / "stage"
    current = tmp_path / "active"
    current.mkdir(mode=0o700)
    _stage(staged)
    paths = {name: current / name for name in ("my.cnf", "smtp.env", "app.env")}
    for name, path in paths.items():
        setup.write_new(path, (staged / name).read_text())
    monkeypatch.setattr(switch, "CONF", tmp_path)
    monkeypatch.setattr(setup, "STAGE", staged)
    monkeypatch.setattr(switch, "ACTIVE", paths)
    monkeypatch.setattr(setup, "check", Mock())
    monkeypatch.setattr(setup, "flask", Mock())
    monkeypatch.setattr(switch, "state", lambda unit: "active")
    monkeypatch.setattr(switch, "confirm", Mock())
    monkeypatch.setattr(switch, "web_ready", lambda signup: not signup)
    monkeypatch.setattr(switch, "restart", Mock(return_value=True))
    return paths["app.env"]


def test_t80_signup_switch_only_touches_public_settings(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    initial = isolated.read_text()
    switch.verify()
    assert initial == isolated.read_text()
    assert isinstance(setup.flask, Mock)
    assert [arg.args[1:] for arg in setup.flask.call_args_list] == [
        ("verify-live", "--signup"),
        ("check-smtp",),
    ]
    for _ in range(2):
        switch.open_signup()
        assert (
            isolated.read_text()
            == initial.replace('PUBLIC_SIGNUP="0"', 'PUBLIC_SIGNUP="1"')
            + switch.APPROVED
        )
        assert stat.S_IMODE(isolated.stat().st_mode) == 0o600
        switch.close_signup()
        assert isolated.read_text() == initial + switch.APPROVED
    captured = capsys.readouterr()
    assert "example.org" not in captured.out + captured.err
    assert "SECRET_KEY" not in captured.out + captured.err
    assert not load_config({"APP_ENV": "production"})["POLICIES_CONFIRMED"]


@pytest.mark.parametrize(
    "blocked", ["timer", "smtp", "drift", "confirmation", "permissions", "web"]
)
def test_t80_keep_closed(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    if blocked == "timer":
        monkeypatch.setattr(switch, "state", lambda unit: "inactive")
    elif blocked == "smtp":
        monkeypatch.setattr(setup, "flask", Mock(side_effect=setup.SetupError()))
    elif blocked == "drift":
        isolated.write_text(isolated.read_text().replace("production", "demo"))
    elif blocked == "confirmation":
        monkeypatch.setattr(
            switch, "confirm", Mock(side_effect=[None, setup.SetupError()])
        )
    elif blocked == "permissions":
        isolated.chmod(0o644)
    else:
        monkeypatch.setattr(switch, "web_ready", lambda signup: False)
    before = isolated.read_text()
    with pytest.raises(setup.SetupError):
        switch.open_signup()
    assert isolated.read_text() == before
    assert isinstance(switch.restart, Mock) and not switch.restart.called


def test_t80_start_failure_returns_to_invitation_only(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = isolated.read_text()
    restart = Mock(side_effect=[False, True])
    monkeypatch.setattr(switch, "restart", restart)
    with pytest.raises(setup.SetupError, match="招待制に戻し"):
        switch.open_signup()
    assert [c.args for c in restart.call_args_list] == [(True,), (False,)]
    assert isolated.read_text() == before


def test_t80_install_only_from_stopped_legacy(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    old = setup.env_text(
        {
            "APP_ENV": "demo",
            "DATABASE_URL": "mysql+pymysql://test@127.0.0.1:3306/tsunagudake",
        }
    )
    isolated.write_text(old)
    with pytest.raises(setup.SetupError, match="停止"):
        switch.install()
    assert isolated.read_text() == old
    monkeypatch.setattr(switch, "state", lambda unit: "inactive")
    switch.install()
    (archive,) = tmp_path.glob("tsunagudake-before-*")
    assert switch.private_file(archive / "app.env") == old
    assert switch.match_stage() == isolated.read_text()
    with pytest.raises(setup.SetupError, match="初回切替"):
        switch.install()
    assert isinstance(switch.restart, Mock) and not switch.restart.called


def test_t80_status_without_secrets(
    isolated: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    switch.status()
    text = capsys.readouterr().out
    assert "招待制" in text and "verify" in text
    assert "example.org" not in text and "DATABASE_URL" not in text


def test_t80_no_install_during_config_change(
    isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = setup.env_text(
        {
            "APP_ENV": "demo",
            "DATABASE_URL": "mysql+pymysql://test@127.0.0.1:3306/tsunagudake",
        }
    )
    isolated.write_text(old)
    monkeypatch.setattr(switch, "state", lambda unit: "inactive")
    monkeypatch.setattr(
        switch, "confirm", lambda label: isolated.write_text(old + "\n")
    )
    with pytest.raises(setup.SetupError, match="設定が変わり"):
        switch.install()
    assert isolated.read_text() == old + "\n"


@pytest.mark.parametrize("approved", [True, False])
def test_t80_production_signup_requires_finalized_notices(
    monkeypatch: pytest.MonkeyPatch,
    approved: bool,
) -> None:
    from app import create_app

    for key, value in setup.settings(
        "only-for-test", "運営例", "operator@example.org"
    ).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PUBLIC_SIGNUP", "1")
    monkeypatch.setenv("POLICIES_CONFIRMED", str(int(approved)))
    application = create_app()
    assert application.config["PUBLIC_SIGNUP"] is approved
    client = application.test_client()
    for path in ("/terms", "/privacy"):
        page = client.get(path, base_url="https://tsunagudake.jp")
        assert page.status_code == 200
        assert ("この文面は案です" in page.text) != approved
