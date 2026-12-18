"""T80　一般受付と招待制で、次の手続きと入力し直す項目を示す。"""

import pytest
from flask import Flask
from sqlalchemy import select
from test_identity import identity_app as identity_app
from test_identity import sign_in, token

from app.extensions import db
from app.models import AccessRequest, Municipality


@pytest.mark.parametrize("open_signup", [False, True])
def test_t80_login_offers_available_next_actions(
    identity_app: Flask, open_signup: bool
) -> None:
    identity_app.config.update(PUBLIC_SIGNUP=open_signup, MFA_REQUIRED=True)
    guest = identity_app.test_client()
    page = guest.get("/login").text.split("<main ", 1)[1].split("</main>", 1)[0]
    assert "2段階認証" in page and "招待メール" in page
    assert 'href="/forgot-password"' in page
    assert ('href="/start"' in page) == open_signup
    assert ("現在は招待制" in page) != open_signup
    assert guest.get("/start").status_code == (200 if open_signup else 404)
    for path in ("/forgot-password", "/accept-invite", "/reset-password"):
        assert 'href="/login"' in guest.get(path).text.split("<main ", 1)[1]


def test_t80_start_keeps_selected_kind_and_shows_receipt_once(
    identity_app: Flask,
) -> None:
    identity_app.config["PUBLIC_SIGNUP"] = True
    client = identity_app.test_client()
    page = client.get("/start?kind=office").text
    assert 'name="kind" value="office" checked' in page
    assert page.count('name="kind"') == 3
    receipt = "お申し込みの手続きを受け付けました"
    assert receipt not in client.get("/start?submitted=1").text
    csrf = token(client, "/start")
    fields = dict(csrf_token=csrf, kind="business", email="apply@example.org")
    rejected = client.post("/start?kind=office&submitted=1", data=fields)
    assert rejected.status_code == 422
    assert 'role="alert"' in rejected.text and receipt not in rejected.text
    assert 'name="kind" value="business" checked' in rejected.text
    assert 'value="apply@example.org"' in rejected.text
    for email in ("apply@example.org", "office@example.org"):
        response = client.post(
            "/start",
            data=dict(fields, email=email, consent="yes"),
            follow_redirects=True,
        )
        assert response.status_code == 200 and receipt in response.text
        assert email not in response.text and email not in response.request.url
        assert receipt not in client.get(response.request.url).text
    with identity_app.app_context():
        assert db.session.scalars(select(AccessRequest.email)).all() == [
            "apply@example.org"
        ]


def test_t80_shared_municipality_suggestions_and_invitation_retry(
    identity_app: Flask,
) -> None:
    admin = identity_app.test_client()
    assert sign_in(admin, "admin@example.org") == 302
    path = "/admin/operations"
    assert "invite-towns" not in admin.get(path).text
    with identity_app.app_context():
        db.session.add_all(
            [
                Municipality(code="90001", name="架空の町", region_group="架空の県"),
                AccessRequest(id=1, kind="office", email="first@example.org"),
                AccessRequest(id=2, kind="business", email="second@example.org"),
            ]
        )
        db.session.commit()
    page = admin.get(path).text
    assert page.count('list="invite-towns"') == 2
    assert page.count('id="invite-towns"') == 1
    assert '<option value="00001">架空広域 架空市</option>' in page
    assert '<option value="90001">' not in page
    error = admin.post(
        path,
        data=dict(
            action="invite",
            lead=2,
            name="架空組織",
            code="90001",
            verified="yes",
            hourly=4000,
            csrf_token=token(admin, path),
        ),
    )
    assert error.status_code == 422
    assert (
        "<details open><summary>顧問先企業・社内経理　second@example.org" in error.text
    )
    assert error.text.count('value="架空組織"') == 1
    assert 'href="/admin/mail"' in error.text


def test_t80_invited_applicant_receives_generic_result_without_new_lead(
    identity_app: Flask,
) -> None:
    identity_app.config.update(PUBLIC_SIGNUP=True)
    guest = identity_app.test_client()
    admin = identity_app.test_client()
    assert sign_in(admin, "admin@example.org") == 302
    path = "/admin/operations"
    fields = dict(kind="engineer", email="apply@example.org", consent="yes")
    private = admin.post(
        path,
        data=dict(fields, action="private_request", csrf_token=token(admin, path)),
        follow_redirects=True,
    )
    assert "申込の一覧に追加しました" in private.text
    with identity_app.app_context():
        lead = db.session.scalars(select(AccessRequest.id)).one()
    invitation = admin.post(
        path,
        data=dict(
            action="invite", lead=lead, verified="yes", csrf_token=token(admin, path)
        ),
        follow_redirects=True,
    )
    assert "招待メールを用意しました" in invitation.text
    assert "招待メールを用意しました" not in admin.get(path).text
    again = guest.post(
        "/start",
        data=dict(fields, csrf_token=token(guest, "/start")),
        follow_redirects=True,
    )
    assert "お申し込みの手続きを受け付けました" in again.text
    with identity_app.app_context():
        assert db.session.scalar(select(AccessRequest)) is None
