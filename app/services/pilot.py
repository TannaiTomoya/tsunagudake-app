"""組織の参加、AIXの計測、月単位の利用合意。資料の本文や原本は持たない。"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.audit import record_audit
from app.extensions import db
from app.models import (
    AccessRequest,
    Engagement,
    Invitation,
    LicenseOffer,
    MemberRole,
    MonthlyBudget,
    Municipality,
    Observation,
    Office,
    Role,
    Talent,
    Trial,
    User,
    today_in_japan,
    utc_now,
)
from app.ratelimit import check_login, finish_login, login_buckets
from app.services.accounts import Invite, _email, issue_invitation
from app.services.collection import CollectionError, parse_month
from app.services.municipalities import allowed
from tsunagu_rules.operations import Comparison, Measurement, compare, recovery

KINDS = {
    "office": "会計事務所",
    "business": "顧問先企業・社内経理",
    "engineer": "エンジニア",
}
TASKS = {
    "purchase": "請求書の二重入力",
    "collection": "月末の資料回収",
    "sales": "完了案件と請求の照合",
    "other": "その他の定型業務",
}
PROBLEMS = {"search": "探す", "entry": "転記する", "ask": "聞き直す", "other": "その他"}
METHODS = {
    "manual": "人が用意した候補",
    "tool": "既存ソフト・自動化",
    "ai": "AIが作った候補",
}
DECISIONS = {"continue": "続ける", "retry": "修正して再試行", "stop": "見送る"}
METRICS = {
    "old_minutes": "従来の事務（分）",
    "new_minutes": "試行の事務（分）",
    "old_other": "従来の他の人（分）",
    "new_other": "試行の他の人（分）",
    "old_fields": "従来の再入力欄数",
    "new_fields": "試行の再入力欄数",
    "errors": "誤確定・誤処理（件）",
    "duplicates": "重複登録（件）",
}
Form = Mapping[str, str]


class Invalid(ValueError):
    pass


def number(form: Form, key: str, lo: int = 1, hi: int = 2_147_483_647) -> int:
    value = form.get(key, "").strip()
    if (
        not value.isascii()
        or not value.isdigit()
        or len(value) > 10
        or not lo <= int(value) <= hi
    ):
        raise Invalid(f"{lo:,}〜{hi:,} の整数で入力してください。")
    return int(value)


def choice(form: Form, key: str, values: dict[str, str]) -> str:
    value = form.get(key, "")
    if value not in values:
        raise Invalid("項目を選び直してください。")
    return value


def month_value(form: Form) -> str:
    raw = form.get("month", "")
    if not raw or not raw.isascii():
        raise Invalid("対象月を指定してください。")
    try:
        return parse_month(raw, today_in_japan())
    except CollectionError as exc:
        raise Invalid(str(exc)) from None


def save(
    action: str,
    actor: int | None,
    office_id: int | None = None,
    target: int | None = None,
) -> None:
    record_audit(action, actor_id=actor, office_id=office_id, target_id=target)
    db.session.commit()


def apply(form: Form) -> None:
    if form.get("consent") != "yes" or form.get("website"):
        raise Invalid("利用目的に同意してからお申し込みください。")
    email = _email(form.get("email", ""))
    kind = choice(form, "kind", KINDS)
    buckets = login_buckets(email, namespace="apply")
    check_login(buckets)
    finish_login(buckets, successful=False)
    if not _already_requested(email):
        db.session.add(AccessRequest(email=email, kind=kind))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()


def _invited(email: str) -> bool:
    return (
        db.session.scalar(
            select(Invitation.id).where(
                Invitation.email == email,
                Invitation.used_at.is_(None),
                Invitation.expires_at > utc_now(),
                Invitation.is_demo.is_(False),
            )
        )
        is not None
    )


def _already_requested(email: str) -> bool:
    return (
        db.session.scalar(select(AccessRequest.id).where(AccessRequest.email == email))
        is not None
        or db.session.scalar(select(User.id).where(User.email == email)) is not None
        or _invited(email)
    )


def private_request(form: Form, actor: int) -> None:
    """運営が本人の同意を確認済みの申込を受け付ける。招待は別操作。"""
    if form.get("consent") != "yes":
        raise Invalid("申込者の希望と連絡の同意を確認してください。")
    email = _email(form.get("email", ""))
    kind = choice(form, "kind", KINDS)
    if _already_requested(email):
        raise Invalid(
            "受付・招待・登録済みの連絡先です。現在の状態を確認してください。"
        )
    lead = AccessRequest(email=email, kind=kind)
    db.session.add(lead)
    db.session.flush()
    save("private_request_received", actor, target=lead.id)


def provision(form: Form, actor: int) -> None:
    lead = db.session.get(AccessRequest, number(form, "lead"), with_for_update=True)
    if lead is None:
        raise Invalid("処理済みの申込です。")
    if form.get("action") == "dismiss":
        db.session.delete(lead)
        save("application_closed", actor)
        return
    if form.get("verified") != "yes":
        raise Invalid("連絡先と申込者の権限を確認してください。")
    if _invited(lead.email):
        raise Invalid("有効な招待があります。登録または期限を確認してください。")
    office_id = None
    if lead.kind != "engineer":
        name = form.get("name", "").strip()
        town = db.session.scalar(
            select(Municipality).where(
                Municipality.code == form.get("code", "").strip()
            )
        )
        if not name or len(name) > 100 or town is None or not allowed(town, demo=False):
            raise Invalid("組織名と登録済みの市区町村コード（5桁）を確認してください。")
        org = Office(
            name=name,
            municipality_id=town.id,
            is_business=lead.kind == "business",
            hourly_rate_yen=number(form, "hourly", 1000, 20000),
        )
        db.session.add(org)
        db.session.flush()
        office_id = org.id
    invite = Invite(
        lead.email,
        Role.OFFICE if office_id else Role.TSUNAGITE,
        office_id,
        MemberRole.OWNER if office_id else None,
        None,
    )
    db.session.delete(lead)
    # 招待・メール・所属先の作成は同一トランザクション。
    issue_invitation(invite, actor)


def operations(month: str) -> dict[str, object]:
    budget = db.session.get(MonthlyBudget, month)
    orgs = list(
        db.session.scalars(
            select(Office)
            .where(Office.is_demo.is_(False), Office.is_active.is_(True))
            .order_by(Office.name)
        )
    )
    fees = db.session.execute(
        select(LicenseOffer, Office.name)
        .join(Office)
        .where(LicenseOffer.month == month, Office.is_demo.is_(False))
        .order_by(LicenseOffer.id)
    ).all()
    received = sum(f.yen for f, _ in fees if f.paid_at)
    unpaid = sum(f.yen for f, _ in fees if f.accepted_at and not f.paid_at)
    totals = (
        recovery(budget.fixed, budget.per_org, budget.price, len(orgs), received)
        if budget
        else None
    )
    leads = db.session.scalars(select(AccessRequest).order_by(AccessRequest.id)).all()
    # 組織の招待時のみ、入力候補を全ての申込で共有する。
    towns = (
        db.session.execute(
            select(Municipality.code, Municipality.region_group, Municipality.name)
            .where(~Municipality.code.startswith("9"))
            .order_by(Municipality.code)
        ).all()
        if any(lead.kind != "engineer" for lead in leads)
        else []
    )
    return dict(
        orgs=orgs,
        fees=fees,
        received=received,
        unpaid=unpaid,
        totals=totals,
        budget=budget,
        leads=leads,
        towns=towns,
        kinds=KINDS,
    )


def finance(form: Form, actor: int, month: str, offers_enabled: bool) -> None:
    action = form.get("action")
    if action == "budget":
        fixed = number(form, "fixed", 0, 100_000_000)
        per_org = number(form, "per_org", 0, 1_000_000)
        price = number(form, "price", 1, 1_000_000)
        budget = db.session.get(MonthlyBudget, month, with_for_update=True)
        if not budget:
            budget = MonthlyBudget(month=month)
            db.session.add(budget)
        budget.fixed, budget.per_org, budget.price = fixed, per_org, price
        save("operating_budget", actor)
    elif action == "offer" and offers_enabled:
        org = db.session.get(Office, number(form, "organization"), with_for_update=True)
        if not org or not org.is_active or org.is_demo or form.get("terms") != "yes":
            raise Invalid("利用条件と対象組織を確認してください。")
        existing = db.session.scalar(
            select(LicenseOffer.id).where(
                LicenseOffer.office_id == org.id, LicenseOffer.month == month
            )
        )
        if existing:
            raise Invalid("同じ月の利用料は提示済みです。")
        db.session.add(
            LicenseOffer(
                office_id=org.id, month=month, yen=number(form, "yen", 1, 1_000_000)
            )
        )
        save("license_offered", actor, org.id)
    elif action == "paid" and offers_enabled:
        fee = db.session.get(LicenseOffer, number(form, "offer"), with_for_update=True)
        if (
            not fee
            or fee.month != month
            or not fee.accepted_at
            or fee.paid_at
            or form.get("transfer") != "yes"
        ):
            raise Invalid("未入金の合意済み明細と振込記録を照合してください。")
        fee.paid_at, fee.paid_by = utc_now(), actor
        save("license_received", actor, fee.office_id, fee.id)
    else:
        raise Invalid("利用料の提示・入金記録は無効です。")


def accept_fee(form: Form, office_id: int, actor: int, month: str) -> None:
    fee = db.session.scalar(
        select(LicenseOffer)
        .where(
            LicenseOffer.office_id == office_id,
            LicenseOffer.month == month,
            LicenseOffer.id == number(form, "offer"),
        )
        .with_for_update()
    )
    if not fee or fee.accepted_at or form.get("agree") != "yes":
        raise Invalid("未合意の利用条件を確認してください。")
    fee.accepted_at, fee.accepted_by = utc_now(), actor
    save("license_accepted", actor, office_id, fee.id)


@dataclass
class TrialView:
    trial: Trial
    rows: list[Observation]
    stats: Comparison
    until: date


def overview(trial: Trial, *, lock: bool = False) -> TrialView:
    query = (
        select(Observation)
        .where(Observation.trial_id == trial.id)
        .order_by(Observation.sequence)
    )
    if lock:
        query = query.with_for_update()
    rows = list(db.session.scalars(query))
    stats = compare(
        Measurement(
            **{field.name: getattr(r, field.name) for field in fields(Measurement)}
        )
        for r in rows
    )
    return TrialView(
        trial=trial, rows=rows, stats=stats, until=trial.started + timedelta(days=13)
    )


def record_trial(
    form: Form, actor: int, office_id: int, engagement_id: int | None, owner: bool
) -> None:
    action = form.get("action")
    if action == "create" and engagement_id is None:
        linked = None
        if form.get("engagement"):
            engagement = db.session.scalar(
                select(Engagement)
                .where(
                    Engagement.id == number(form, "engagement"),
                    Engagement.office_id == office_id,
                    Engagement.status != "ended",
                )
                .with_for_update()
            )
            if not engagement:
                raise Invalid("有効な伴走を選んでください。")
            linked = engagement.id
        row = Trial(
            office_id=office_id,
            engagement_id=linked,
            task=choice(form, "task", TASKS),
            method=choice(form, "method", METHODS),
            bottleneck=choice(form, "problem", PROBLEMS),
            started=today_in_japan(),
        )
        db.session.add(row)
        db.session.flush()
        save("trial_started", actor, office_id, row.id)
        return
    q = select(Trial).where(
        Trial.id == number(form, "trial"), Trial.office_id == office_id
    )
    if engagement_id is not None:
        if not db.session.scalar(
            select(Engagement.id)
            .join(Talent)
            .where(
                Engagement.id == engagement_id,
                Engagement.office_id == office_id,
                Talent.user_id == actor,
                Engagement.status != "ended",
            )
            .with_for_update()
        ):
            raise Invalid("有効な伴走を確認してください。")
        q = q.where(Trial.engagement_id == engagement_id)
    trial = db.session.scalar(q.with_for_update())
    if not trial or trial.decision:
        raise Invalid("記録できる試行を選んでください。")
    data = overview(trial, lock=True)
    if action == "measure":
        if number(form, "sequence") != len(data.rows) + 1:
            raise Invalid("記録が更新されています。再読み込みしてください。")
        values = {key: number(form, key, 0, 1440) for key in METRICS}
        db.session.add(
            Observation(
                trial_id=trial.id,
                actor_id=actor,
                sequence=number(form, "sequence"),
                **values,
            )
        )
        save("trial_measured", actor, office_id, trial.id)
    elif action == "decide" and owner:
        decision = choice(form, "decision", DECISIONS)
        if decision == "continue" and data.stats.recommendation != "継続候補":
            raise Invalid(
                "事務と全員の時間がともに減り、誤確定と重複がゼロのときだけ継続できます。"
            )
        trial.decision, trial.decided_on, trial.decided_by = (
            decision,
            today_in_japan(),
            actor,
        )
        save("trial_decided", actor, office_id, trial.id)
    else:
        raise Invalid("この操作はできません。")
