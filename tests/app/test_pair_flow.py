"""T80 申込から月の資料の照合まで、運営と両代表がそれぞれの画面から進める。"""

import base64
import re

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.twofactor.totp import TOTP
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import select
from test_accounts import NEW_PASSWORD, _mailed_token, _set_password
from test_aix import ADMIN, submit
from test_identity import PASSWORD, sign_in, token
from test_identity import database_app as database_app
from test_identity import identity_app as identity_app
from test_identity import mysql_identity_app as mysql_identity_app

from app.extensions import db
from app.models import (
    AccessRequest,
    MemberRole,
    Office,
    OfficeMember,
    Partnership,
    User,
    today_in_japan,
)


def _first_login(client: FlaskClient, email: str, password: str) -> None:
    assert sign_in(client, email, password) == 302
    assert client.get(ADMIN).status_code == 302
    challenge = "/login/second-factor"
    key = re.search(r'id="setup-key">([A-Z2-7]+)<', client.get(challenge).text)
    assert key
    code = TOTP(base64.b32decode(key[1]), 6, hashes.SHA1(), 30).generate(1830000000)
    assert (
        client.post(
            challenge,
            data=dict(csrf_token=token(client, challenge), code=code.decode()),
        ).status_code
        == 200
    )


def _join(
    app: Flask, admin: FlaskClient, kind: str, email: str, name: str
) -> tuple[FlaskClient, str]:
    visitor = app.test_client()
    assert submit(visitor, "/start", "", kind=kind, consent="yes", email=email) == 302
    with app.app_context():
        assert not db.session.scalar(select(User).where(User.email == email))
        request = db.session.scalars(
            select(AccessRequest).where(AccessRequest.email == email)
        ).one()
        lead = str(request.id)
    assert email in admin.get(ADMIN).text
    assert (
        submit(
            admin,
            ADMIN,
            "invite",
            lead=lead,
            verified="yes",
            code="00001",
            name=name,
            hourly="4000",
        )
        == 302
    )
    assert _set_password(visitor, "/accept-invite", _mailed_token(app, email)) == 302
    _first_login(visitor, email, NEW_PASSWORD)
    assert visitor.get(ADMIN).status_code == 403
    with app.app_context():
        member = db.session.scalars(
            select(OfficeMember).join(User).where(User.email == email)
        ).one()
        assert member.member_role == MemberRole.OWNER
        org = db.session.get(Office, member.office_id)
        assert org and org.is_business == (kind == "business")
        home = f"/o/{org.id}/"
    assert f'href="{home}partners"' in visitor.get(home).text
    return visitor, home


def test_t80_two_organizations_from_public_request_to_confirmation(
    database_app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = database_app
    app.config.update(PUBLIC_SIGNUP=True, MFA_REQUIRED=True)
    monkeypatch.setattr("app.services.second_factor.time", lambda: 1830000000)
    admin = app.test_client()
    _first_login(admin, "admin@example.org", PASSWORD)
    office, office_home = _join(
        app, admin, "office", "receiver@example.org", "受取事務所"
    )
    email = "sender@example.org"
    company, company_home = _join(app, admin, "business", email, "送付企業")
    receive = office_home + "partners"
    send = company_home + "partners"
    board = office_home + "collection"
    assert company.get(receive).status_code == office.get(send).status_code == 404
    assert company.get(board).status_code == 404
    assert "企業代表の登録メールアドレス" in office.get(receive).text
    assert "会計事務所からの申請" in company.get(send).text
    assert submit(office, receive, "request", recipient=email, client_no="8") == 302
    assert "受取事務所" in company.get(send).text
    assert "連携を承認する" in company.get(send).text
    with app.app_context():
        pair = str(db.session.scalars(select(Partnership)).one().id)
    assert submit(company, send, "approve", pair=pair, consent="yes") == 302
    month = today_in_japan().strftime("%Y-%m")
    assert "送付報告待ち" in office.get(board).text
    assert submit(company, send, "report", pair=pair, month=month, sent="12") == 302
    after_report = company.get(send).text
    assert "到着数の確認待ち" in after_report and "差異あり" not in after_report
    assert f"{board}?month={month}#client-8" in office.get(receive).text
    assert 'id="client-8"' in office.get(board).text
    assert (
        submit(office, board, "receive", month=month, client_no="8", received="11")
        == 302
    )
    assert "差異あり" in company.get(send).text
    assert submit(office, board, "ready", month=month, client_no="8") == 422
    assert (
        submit(office, board, "receive", month=month, client_no="8", received="12")
        == 302
    )
    assert "内容の確認待ち" in company.get(send).text
    assert submit(office, board, "ready", month=month, client_no="8") == 302
    assert "そろった 1／1。届いた資料 12件。" in office.get(board).text
    assert "そろった" in company.get(send).text
