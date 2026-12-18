import json
import re
from xml.etree import ElementTree

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import select
from test_identity import PASSWORD, _agree, sign_in, token
from test_identity import (
    identity_app as identity_app,
)
from test_identity import (
    mysql_identity_app as mysql_identity_app,
)

from app.extensions import db
from app.models import (
    AccessRequest,
    Engagement,
    EngagementStatus,
    Invitation,
    MemberRole,
    Office,
    OfficeMember,
    Partnership,
    Role,
    User,
    today_in_japan,
)
from app.services.pilot import operations

ADMIN = "/admin/operations"
RECEIVER = "/o/1/partners"
SENDER = "/o/2/partners"
BOARD = "/o/1/collection"
TRIALS = "/o/1/trials"
API = "/api/deliveries"


@pytest.fixture(params=["identity_app", "mysql_identity_app"], ids=["sqlite", "mysql"])
def pilot(request: pytest.FixtureRequest) -> Flask:
    app = request.getfixturevalue(request.param)
    assert isinstance(app, Flask)
    app.config.update(
        LICENSE_OFFERS=False, PUBLIC_LOCAL_PROFILE="", BASE_URL="https://portal.invalid"
    )
    with app.app_context():
        company = db.session.get(Office, 2)
        assert company
        company.is_business = True
        owner = User(
            id=5, email="client@example.org", role=Role.OFFICE, display_name="代表"
        )
        owner.set_password(PASSWORD)
        db.session.add(owner)
        db.session.flush()
        db.session.add(
            OfficeMember(office_id=2, user_id=5, member_role=MemberRole.OWNER)
        )
        db.session.commit()
    return app


def login(app: Flask, name: str) -> FlaskClient:
    c = app.test_client()
    assert sign_in(c, name + "@example.org") == 302
    return c


def submit(c: FlaskClient, path: str, action: str, **fields: str) -> int:
    return c.post(
        path, data=dict(csrf_token=token(c, path), action=action, **fields)
    ).status_code


def test_t70_retire_demo_and_index_public_only(pilot: Flask) -> None:
    c = pilot.test_client()
    assert not {"seed-demo", "reset-demo"} & set(pilot.cli.commands)
    assert c.get("/demo").status_code == 404
    assert "デモ" not in c.get("/").text
    assert "LocalBusiness" not in c.get("/").text
    assert c.get("/start").headers["X-Robots-Tag"].startswith("noindex")
    assert "https://portal.invalid/sitemap.xml" in c.get("/robots.txt").text
    entries = ElementTree.fromstring(c.get("/sitemap.xml").data)
    assert len(entries) == 7
    for entry in entries:
        address = str(entry[0].text)
        assert address.startswith("https://portal.invalid/")
        path = address.removeprefix("https://portal.invalid")
        assert path in {"/", "/how", "/privacy", "/terms"} or path.startswith(
            "/services/"
        )
        page = c.get(path)
        assert page.status_code == 200
        assert f'rel="canonical" href="{address}"' in page.text
    for slug, kind in [
        ("accounting", "office"),
        ("business", "business"),
        ("engineers", "engineer"),
    ]:
        assert "/start?kind=" + kind in c.get("/services/" + slug).text
    pilot.config["PUBLIC_LOCAL_PROFILE"] = json.dumps(
        dict(name="拠点", prefecture="県", city="市", street="番地", telephone="000")
    )
    assert "LocalBusiness" in c.get("/").text
    pilot.config["APP_ENV"] = "demo"
    assert 'href="/start' not in c.get("/").text
    for path in ("/login", "/start", "/demo", "/o/1/", "/admin/"):
        assert c.get(path).status_code == 404


@pytest.mark.parametrize("kind", ["office", "business", "engineer"])
def test_t71_request_requires_verified_operator(pilot: Flask, kind: str) -> None:
    c = pilot.test_client()
    assert c.post("/start", data={}).status_code == 400
    for _ in range(2):
        assert (
            submit(c, "/start", "", kind=kind, consent="yes", email="new@example.org")
            == 302
        )
    admin = login(pilot, "admin")
    assert "new@example.org" in admin.get(ADMIN).text
    assert submit(admin, ADMIN, "invite", lead="1") == 422
    assert (
        submit(
            admin,
            ADMIN,
            "invite",
            lead="1",
            verified="yes",
            code="00001",
            name="組織",
            hourly="4000",
        )
        == 302
    )
    with pilot.app_context():
        assert db.session.scalar(select(AccessRequest)) is None
        invitation = db.session.scalars(select(Invitation)).one()
        assert invitation.email == "new@example.org"
        if kind == "engineer":
            assert invitation.role == Role.TSUNAGITE and invitation.office_id is None
        else:
            org = db.session.get(Office, invitation.office_id)
            assert org and org.is_business == (kind == "business") and not org.is_demo
            assert invitation.member_role == MemberRole.OWNER


def test_t72_pair_count_only_and_revoke(pilot: Flask) -> None:
    month = today_in_japan().strftime("%Y-%m")
    office, company = login(pilot, "office"), login(pilot, "client")
    assert company.get(RECEIVER).status_code == 404
    assert office.get(SENDER).status_code == 404
    assert (
        submit(
            office, RECEIVER, "request", recipient="client@example.org", client_no="8"
        )
        == 302
    )
    assert submit(office, RECEIVER, "approve", pair="1", consent="yes") == 422
    assert submit(company, SENDER, "issue", pair="1") == 422
    assert submit(company, SENDER, "approve", pair="1", consent="yes") == 302
    assert submit(company, SENDER, "report", pair="1", month="2020-01", sent="2") == 422
    assert submit(office, RECEIVER, "report", pair="1", month=month, sent="2") == 422

    assert submit(office, BOARD, "ready", client_no="8", month=month) == 422

    def issue() -> str:
        response = company.post(
            SENDER,
            data=dict(csrf_token=token(company, SENDER), action="issue", pair="1"),
        )
        assert response.headers["Cache-Control"] == "no-store"
        key = re.findall(r"delivery_[\w-]{43}", response.text)[0]
        assert key not in company.get(SENDER).text
        with pilot.app_context():
            pair = db.session.get(Partnership, 1)
            assert pair and key != pair.secret_hash
        return str(key)

    api = pilot.test_client()
    key = issue()
    headers = {"Authorization": "Bearer " + key}
    data = {"month": month, "sent": 4}
    assert api.post(API, json=data).status_code == 401
    for bad in [
        dict(data, client_no=9),
        dict(data, sent=True),
        dict(data, sent=-1),
        dict(data, month=1),
    ]:
        assert api.post(API, json=bad, headers=headers).status_code == 422
    response = api.post(API, json=data, headers=headers)
    assert response.json == dict(data, received=0, changed=True, confirmed=False)
    assert submit(office, BOARD, "ready", client_no="8", month=month) == 422
    assert (
        submit(office, BOARD, "receive", client_no="8", month=month, received="4")
        == 302
    )
    assert submit(office, BOARD, "ready", client_no="8", month=month) == 302
    assert api.post(API, json=data, headers=headers).json == dict(
        data, received=4, changed=False, confirmed=True
    )
    assert api.post(API, json=dict(data, sent=5), headers=headers).json == dict(
        month=month, sent=5, received=4, changed=True, confirmed=False
    )
    replacement = issue()
    assert api.post(API, json=data, headers=headers).status_code == 401
    assert submit(office, RECEIVER, "close", pair="1") == 302
    assert (
        api.post(
            API, json=data, headers={"Authorization": "Bearer " + replacement}
        ).status_code
        == 401
    )


def test_t73_engineer_only_assigned_measures(pilot: Flask) -> None:
    office, engineer, _, path = _agree(pilot)
    shared = path + "/trials"
    eid = path.rsplit("/", 1)[1]
    assert engineer.get(TRIALS).status_code == 403
    assert (
        submit(
            office, TRIALS, "create", task="collection", problem="ask", method="manual"
        )
        == 302
    )
    assert (
        submit(
            office,
            TRIALS,
            "create",
            task="purchase",
            problem="entry",
            method="tool",
            engagement=eid,
        )
        == 302
    )
    assert "月末の資料回収" not in engineer.get(shared).text
    sample = dict(
        sequence="1",
        old_minutes="10",
        new_minutes="5",
        old_other="1",
        new_other="2",
        old_fields="5",
        new_fields="2",
        errors="0",
        duplicates="0",
    )
    assert submit(engineer, shared, "measure", trial="1", **sample) == 422
    assert submit(engineer, shared, "measure", trial="2", **sample) == 302
    assert submit(engineer, shared, "measure", trial="2", **sample) == 422
    assert submit(engineer, shared, "decide", trial="2", decision="continue") == 403
    assert submit(office, TRIALS, "decide", trial="1", decision="continue") == 422
    assert "継続候補" in office.get(TRIALS).text
    assert submit(office, TRIALS, "decide", trial="2", decision="continue") == 302
    with pilot.app_context():
        engagement = db.session.get(Engagement, int(eid))
        assert engagement
        engagement.status = EngagementStatus.ENDED
        db.session.commit()
    assert engineer.get(shared).status_code == 404


def test_t74_license_separate_and_opt_in(pilot: Flask) -> None:
    admin, office, company = (
        login(pilot, "admin"),
        login(pilot, "office"),
        login(pilot, "client"),
    )
    assert office.get(ADMIN).status_code == 403
    assert (
        submit(admin, ADMIN, "budget", fixed="4000", per_org="200", price="1200") == 302
    )
    offer = dict(organization="1", terms="yes", yen="1200")
    assert submit(admin, ADMIN, "offer", **offer) == 422
    pilot.config["LICENSE_OFFERS"] = True
    assert submit(admin, ADMIN, "offer", **offer) == 302
    assert submit(admin, ADMIN, "offer", **offer) == 422
    assert submit(admin, ADMIN, "paid", offer="1", transfer="yes") == 422
    assert submit(company, SENDER, "accept_fee", offer="1", agree="yes") == 422
    assert submit(office, RECEIVER, "accept_fee", offer="1", agree="yes") == 302
    month = today_in_japan().strftime("%Y-%m")
    with pilot.app_context():
        assert (
            operations(month)["unpaid"] == 1200 and operations(month)["received"] == 0
        )
    assert submit(admin, ADMIN, "paid", offer="1", transfer="yes") == 302
    assert submit(admin, ADMIN, "paid", offer="1", transfer="yes") == 422
    with pilot.app_context():
        assert (
            operations(month)["unpaid"] == 0 and operations(month)["received"] == 1200
        )


def test_t76_preflight_read_only(pilot: Flask, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = pilot.test_cli_runner()
    for key in ("SMTP_HOST", "SMTP_FROM", "SMTP_USERNAME", "SMTP_PASSWORD"):
        monkeypatch.setenv(key, "private-value")
    assert runner.invoke(args=["verify-live"]).exit_code == 1
    pilot.config["APP_ENV"] = "production"
    pilot.config["PUBLIC_CONTACT"] = "support@example.org"
    assert runner.invoke(args=["verify-live"]).exit_code == 0
    with pilot.app_context():
        office = db.session.get(Office, 1)
        assert office
        office.is_demo = True
        db.session.commit()
    result = runner.invoke(args=["verify-live"])
    assert result.exit_code == 1 and "発表用データ" in result.output
    assert "private-value" not in result.output


def test_t72_staff_and_operator_cannot_grant_consent(pilot: Flask) -> None:
    with pilot.app_context():
        member = User(
            id=6, email="staff@example.org", role=Role.OFFICE, display_name="職員"
        )
        member.set_password(PASSWORD)
        db.session.add(member)
        db.session.flush()
        db.session.add(
            OfficeMember(office_id=2, user_id=6, member_role=MemberRole.STAFF)
        )
        db.session.commit()
    staff = login(pilot, "staff")
    admin = login(pilot, "admin")
    office = login(pilot, "office")
    assert (
        submit(
            office, RECEIVER, "request", recipient="client@example.org", client_no="21"
        )
        == 302
    )
    assert "架空事務所A" not in staff.get(SENDER).text
    assert admin.get(SENDER).status_code == 403
    assert admin.get(TRIALS).status_code == 403
    for action in ["approve", "issue", "disable", "close", "accept_fee", "request"]:
        assert submit(staff, SENDER, action, pair="1", consent="yes") == 403
    assert submit(staff, "/o/2/trials", "decide", trial="1", decision="stop") == 403
    assert (
        submit(
            staff,
            SENDER,
            "report",
            pair="1",
            sent="0",
            month=today_in_japan().strftime("%Y-%m"),
        )
        == 422
    )
    assert (
        submit(login(pilot, "client"), SENDER, "approve", pair="1", consent="yes")
        == 302
    )
    assert (
        submit(
            staff,
            SENDER,
            "report",
            pair="1",
            sent="0",
            month=today_in_japan().strftime("%Y-%m"),
        )
        == 302
    )
