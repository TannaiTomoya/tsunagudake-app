"""組織をまたぐ共有は双方が承認した番号・対象月の集計だけに限定する。"""

from hashlib import sha256
from secrets import token_urlsafe

from sqlalchemy import or_, select

from app.extensions import db
from app.models import (
    CollectionItem,
    Delivery,
    MemberRole,
    Office,
    OfficeMember,
    Partnership,
    Role,
    User,
    today_in_japan,
)
from app.services.accounts import _email
from app.services.collection import _item
from app.services.pilot import Form, Invalid, month_value, number, save


def _digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _organizations(first: int, second: int) -> dict[int, Office]:
    orgs = {
        o.id: o
        for o in db.session.scalars(
            select(Office)
            .where(
                Office.id.in_([first, second]),
                Office.is_active.is_(True),
                Office.is_demo.is_(False),
            )
            .order_by(Office.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    if len(orgs) != 2:
        raise Invalid("有効な連携先を確認してください。")
    return orgs


def request_pair(office: Office, actor: int, form: Form) -> None:
    address = _email(form.get("recipient", ""))
    client_no = number(form, "client_no", 1, 9999)
    recipient = db.session.scalar(
        select(OfficeMember.office_id)
        .join(User)
        .where(
            User.email == address,
            User.role == Role.OFFICE,
            User.is_active.is_(True),
            User.is_demo.is_(False),
            OfficeMember.member_role == MemberRole.OWNER,
        )
    )
    if not recipient or office.is_business or recipient == office.id:
        raise Invalid("連携先の企業の代表アカウントを確認してください。")
    orgs = _organizations(office.id, recipient)
    if not orgs[recipient].is_business:
        raise Invalid("連携先の企業の代表アカウントを確認してください。")
    pair = db.session.scalar(
        select(Partnership)
        .where(
            Partnership.office_id == office.id,
            or_(
                Partnership.client_no == client_no, Partnership.company_id == recipient
            ),
        )
        .with_for_update()
    )
    if pair and (
        pair.state != "closed"
        or pair.company_id != recipient
        or pair.client_no != client_no
    ):
        raise Invalid("この番号または企業には既に連携履歴があります。")
    if not pair:
        pair = Partnership(
            office_id=office.id, company_id=recipient, client_no=client_no
        )
        db.session.add(pair)
    pair.state = "pending"
    pair.since_month = today_in_japan().strftime("%Y-%m")
    db.session.flush()
    save("partner_requested", actor, office.id, pair.id)


def _link(
    pair_id: int, org_id: int | None = None, secret: str | None = None
) -> Partnership:
    match = select(Partnership).where(Partnership.id == pair_id)
    if secret is not None:
        match = match.where(
            Partnership.secret_hash == _digest(secret), Partnership.state == "active"
        )
    else:
        match = match.where(
            or_(Partnership.office_id == org_id, Partnership.company_id == org_id)
        )
    pair = db.session.scalar(match)
    if pair:
        _organizations(pair.office_id, pair.company_id)
        pair = db.session.scalar(
            match.with_for_update().execution_options(populate_existing=True)
        )
    if not pair or pair.state == "closed":
        raise Invalid("有効な連携を確認してください。")
    return pair


def partner_action(org: int, actor: int, form: Form) -> str | None:
    pair = _link(number(form, "pair"), org)
    action = form.get("action")
    key = None
    if action == "close":
        pair.state = "closed"
        pair.secret_hash = None
    elif (
        action == "approve"
        and org == pair.company_id
        and pair.state == "pending"
        and form.get("consent") == "yes"
    ):
        pair.state = "active"
        pair.since_month = today_in_japan().strftime("%Y-%m")
    elif action == "issue" and org == pair.company_id and pair.state == "active":
        key = "delivery_" + token_urlsafe(32)
        pair.secret_hash = _digest(key)
    elif action == "disable" and org == pair.company_id and pair.state == "active":
        pair.secret_hash = None
    else:
        raise Invalid("連携の状態と同意欄を確認してください。")
    save("partner_" + action, actor, org, pair.id)
    return key


def _deliver(
    pair: Partnership, month: str, sent: int, actor: int | None
) -> dict[str, object]:
    if month < pair.since_month or pair.state != "active":
        raise Invalid("承認月以降を指定してください。")
    delivery = db.session.scalar(
        select(Delivery)
        .where(Delivery.pair_id == pair.id, Delivery.month == month)
        .with_for_update()
    )
    item = _item(pair.office_id, month, pair.client_no)
    changed = not delivery or delivery.sent != sent
    if not delivery:
        db.session.add(Delivery(pair_id=pair.id, month=month, sent=sent))
    else:
        delivery.sent = sent
    if changed:
        item.is_ready = False
        item.updated_by = None
    result = dict(
        month=month,
        sent=sent,
        received=item.received_count,
        confirmed=item.is_ready,
        changed=changed,
    )
    if changed:
        save("delivery_reported", actor, pair.office_id, pair.id)
    else:
        db.session.commit()
    return result


def report(org_id: int, actor: int, form: Form) -> None:
    pair = _link(number(form, "pair"), org_id)
    if pair.company_id != org_id:
        raise Invalid("送付元の組織で報告してください。")
    _deliver(pair, month_value(form), number(form, "sent", 0, 9999), actor)


class BadKey(Exception):
    pass


def receive_delivery(secret: str, payload: object) -> dict[str, object]:
    if not secret.startswith("delivery_") or len(secret) > 90:
        raise BadKey
    pair_id = db.session.scalar(
        select(Partnership.id).where(Partnership.secret_hash == _digest(secret))
    )
    if not pair_id:
        raise BadKey
    try:
        pair = _link(pair_id, secret=secret)
    except Invalid:
        raise BadKey from None
    if (
        not isinstance(payload, dict)
        or set(payload) != {"month", "sent"}
        or not isinstance(payload["month"], str)
        or type(payload["sent"]) is not int
        or not 0 <= payload["sent"] <= 9999
    ):
        raise Invalid("対象月 month と件数 sent（0〜9999）だけを送信してください。")
    return _deliver(pair, month_value(payload), payload["sent"], None)


def list_pairs(org: int, month: str, owner: bool) -> list[dict[str, object]]:
    pairs = db.session.scalars(
        select(Partnership)
        .where(
            or_(Partnership.office_id == org, Partnership.company_id == org),
            Partnership.state != "closed",
        )
        .order_by(Partnership.id)
    ).all()
    result = []
    for pair in pairs:
        if pair.state == "pending" and not owner:
            continue
        sender = pair.company_id == org
        partner = db.session.get(Office, pair.office_id if sender else pair.company_id)
        if not partner or not partner.is_active or partner.is_demo:
            continue
        delivery = None
        receipt = None
        if pair.state == "active" and month >= pair.since_month:
            delivery = db.session.scalar(
                select(Delivery).where(
                    Delivery.pair_id == pair.id, Delivery.month == month
                )
            )
            if delivery:
                receipt = db.session.scalar(
                    select(CollectionItem).where(
                        CollectionItem.office_id == pair.office_id,
                        CollectionItem.month == month,
                        CollectionItem.client_no == pair.client_no,
                    )
                )
        result.append(
            dict(
                pair=pair,
                sender=sender,
                partner=partner.name,
                delivery=delivery,
                receipt=receipt,
            )
        )
    return result
