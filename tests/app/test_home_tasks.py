"""T79 担当のホームで、立場と進み具合に合った作業を選べる。"""

import re

import pytest
from flask import Flask
from flask.testing import FlaskClient
from test_identity import (
    _offer_data,
    _publish_and_generate,
    _ranks,
    _seed_candidates,
    sign_in,
    token,
)
from test_identity import identity_app as identity_app

from app.extensions import db
from app.models import Office


def _home(client: FlaskClient, path: str) -> str:
    page = client.get(path)
    assert page.status_code == 200
    return page.text.split("<main ", 1)[1].split("</main>", 1)[0]


def _primary(page: str) -> str:
    targets: list[str] = re.findall(r'<a class="action" href="([^"]+)"', page)
    assert len(targets) == 1
    return targets[0]


@pytest.mark.parametrize("business", [False, True])
def test_t79_home_prioritizes_the_members_work(
    identity_app: Flask, business: bool
) -> None:
    with identity_app.app_context():
        office = db.session.get(Office, 1)
        assert office
        office.is_business = business
        db.session.commit()
    member = identity_app.test_client()
    assert sign_in(member, "office@example.org") == 302
    page = _home(member, "/o/1/")
    assert _primary(page) == ("/o/1/partners" if business else "/o/1/needs/new")
    if business:
        assert "仕事の進行" not in page
    else:
        assert page.index('id="needs"') < page.index("仕事の進行")
    for target in ("partners", "trials", "collection", "needs/new"):
        href = f'href="/o/1/{target}"'
        assert page.count(href) == 1 and page.index(href) < page.index('id="needs"')

    admin = identity_app.test_client()
    assert sign_in(admin, "admin@example.org") == 302
    readonly = _home(admin, "/o/1/")
    assert "運営による閲覧" in readonly and 'href="/admin/#offices"' in readonly
    for action in ("needs/new", "partners", "trials"):
        assert f"/o/1/{action}" not in readonly


def test_t79_admin_separates_applications_and_existing_organizations(
    identity_app: Flask,
) -> None:
    admin = identity_app.test_client()
    assert sign_in(admin, "admin@example.org") == 302
    page = _home(admin, "/admin/")
    assert _primary(page) == "/admin/operations#requests"
    assert page.index('href="/admin/invitations/new"') < page.index('id="accounts"')
    assert 'href="/admin/operations#cost"' in page


def test_t79_talent_next_action_follows_invitation(identity_app: Flask) -> None:
    talent = identity_app.test_client()
    assert sign_in(talent, "tsunagite@example.org") == 302
    assert _primary(_home(talent, "/t/")) == "/t/profile"
    _seed_candidates(identity_app)
    assert _primary(_home(talent, "/t/")) == "#trust"

    office = identity_app.test_client()
    assert sign_in(office, "office@example.org") == 302
    _, match = _publish_and_generate(office)
    candidate = _ranks(identity_app)[0][0]
    invite = office.post(
        f"{match}/{candidate}/invite", data=_offer_data(token(office, match))
    )
    assert invite.status_code == 302
    pending = _home(talent, "/t/")
    assert _primary(pending) == "#offers"
    assert "機密の本文" not in pending
    agreed = talent.post(
        f"/t/invitations/{candidate}/accept", data={"csrf_token": token(talent, "/t/")}
    )
    assert agreed.status_code == 302
    assert _primary(_home(talent, "/t/")) == agreed.headers["Location"] + "/visits/new"
