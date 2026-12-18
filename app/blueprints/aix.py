from typing import cast

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_required
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.authz import require_office, require_role, require_talent_engagement
from app.extensions import csrf, db
from app.models import (
    Engagement,
    LicenseOffer,
    MemberRole,
    Office,
    OfficeMember,
    Role,
    Trial,
    User,
    today_in_japan,
)
from app.ratelimit import check_login, finish_login, login_buckets
from app.services import partners as links
from app.services import pilot as aix
from app.services.accounts import AccountError
from app.services.collection import CollectionError, parse_month

bp = Blueprint("aix", __name__)


def _member(org: int) -> bool:
    return (
        db.session.scalar(
            select(OfficeMember.member_role).where(
                OfficeMember.user_id == current_user.id, OfficeMember.office_id == org
            )
        )
        == MemberRole.OWNER
    )


def _month() -> str:
    try:
        return parse_month(request.args.get("month"), today_in_japan())
    except CollectionError:
        abort(404)


def _error(exc: Exception) -> str:
    db.session.rollback()
    if isinstance(exc, IntegrityError):
        return "すでに処理済みです。画面を開き直してください。"
    return str(exc)


@bp.route("/start", methods=["GET", "POST"])
def start() -> ResponseReturnValue:
    if not current_app.config["PUBLIC_SIGNUP"]:
        abort(404)
    error = None
    # 受付後の一度だけ案内する。連絡先や登録の有無はセッションに残さない。
    receipt = session.pop("application_submitted", False)
    if request.method == "POST":
        try:
            aix.apply(request.form)
            session["application_submitted"] = True
            return redirect(url_for("aix.start", submitted="1"))
        except (AccountError, aix.Invalid) as exc:
            error = _error(exc)
    return render_template(
        "aix/start.html",
        kinds=aix.KINDS,
        error=error,
        submitted=receipt
        and request.method == "GET"
        and request.args.get("submitted") == "1",
    ), 422 if error else 200


@bp.route("/admin/operations", methods=["GET", "POST"])
@login_required  # type: ignore[untyped-decorator]
def operations() -> ResponseReturnValue:
    admin = require_role(Role.ADMIN)
    month = _month()
    error = None
    processed = session.pop("intake_processed", None)
    if request.method == "POST":
        action = request.form.get("action")
        try:
            if action == "private_request":
                aix.private_request(request.form, admin.id)
                session["intake_processed"] = action
            elif action in ("invite", "dismiss"):
                aix.provision(request.form, admin.id)
                session["intake_processed"] = action
            else:
                aix.finance(
                    request.form, admin.id, month, current_app.config["LICENSE_OFFERS"]
                )
            return redirect(url_for("aix.operations", month=month))
        except (AccountError, aix.Invalid, IntegrityError) as exc:
            error = _error(exc)
    return render_template(
        "aix/operations.html",
        month=month,
        error=error,
        processed=processed,
        **aix.operations(month),
    ), 422 if error else 200


@bp.route("/o/<int:office_id>/partners", methods=["GET", "POST"])
@login_required  # type: ignore[untyped-decorator]
def partners(office_id: int) -> ResponseReturnValue:
    actor = require_role(Role.OFFICE)
    office = require_office(office_id, write=True)
    owner = _member(office_id)
    month = _month()
    error = key = None
    if request.method == "POST":
        action = request.form.get("action")
        if not owner and action != "report":
            abort(403)
        try:
            if action == "request":
                links.request_pair(office, actor.id, request.form)
            elif action == "report":
                links.report(office_id, actor.id, request.form)
            elif action == "accept_fee" and current_app.config["LICENSE_OFFERS"]:
                aix.accept_fee(request.form, office_id, actor.id, month)
            else:
                key = links.partner_action(office_id, actor.id, request.form)
            if not key:
                return redirect(
                    url_for("aix.partners", office_id=office_id, month=month)
                )
        except (aix.Invalid, AccountError, IntegrityError) as exc:
            error = _error(exc)
    fee = (
        db.session.scalar(
            select(LicenseOffer).where(
                LicenseOffer.office_id == office.id, LicenseOffer.month == month
            )
        )
        if owner
        else None
    )
    return render_template(
        "aix/partners.html",
        office=office,
        month=month,
        owner=owner,
        pairs=links.list_pairs(office_id, month, owner),
        key=key,
        fee=fee,
        error=error,
    ), 422 if error else 200


@bp.post("/api/deliveries")
@csrf.exempt  # type: ignore[untyped-decorator]
def deliveries() -> ResponseReturnValue:
    buckets = tuple(
        b for b in login_buckets("-", namespace="send") if b.scope.endswith("_ip")
    )
    check_login(buckets)
    scheme, _, secret = request.headers.get("Authorization", "").partition(" ")
    try:
        return jsonify(
            links.receive_delivery(
                secret if scheme.lower() == "bearer" else "",
                request.get_json(silent=True),
            )
        )
    except links.BadKey:
        finish_login(buckets, successful=False)
        db.session.commit()
        return jsonify(error="unauthorized"), 401, {"WWW-Authenticate": "Bearer"}
    except (aix.Invalid, IntegrityError) as exc:
        return jsonify(error=_error(exc)), 422


@bp.route("/o/<int:office_id>/trials", methods=["GET", "POST"])
@login_required  # type: ignore[untyped-decorator]
def trials(office_id: int) -> ResponseReturnValue:
    require_role(Role.OFFICE)
    office = require_office(office_id, write=True)
    return _trials(office, None, _member(office.id))


@bp.route("/t/engagements/<int:engagement_id>/trials", methods=["GET", "POST"])
@login_required  # type: ignore[untyped-decorator]
def partner_trials(engagement_id: int) -> ResponseReturnValue:
    engagement = require_talent_engagement(engagement_id, write=True)
    office = db.session.get(Office, engagement.office_id)
    if not office or not office.is_active or engagement.status == "ended":
        abort(404)
    return _trials(office, engagement_id, False)


def _trials(
    office: Office, engagement_id: int | None, owner: bool
) -> ResponseReturnValue:
    actor = cast(User, current_user)
    error = None
    if request.method == "POST":
        action = request.form.get("action")
        if (action == "decide" and not owner) or (
            engagement_id and action != "measure"
        ):
            abort(403)
        try:
            aix.record_trial(request.form, actor.id, office.id, engagement_id, owner)
            return redirect(request.path)
        except (aix.Invalid, IntegrityError) as exc:
            error = _error(exc)
    q = select(Trial).where(Trial.office_id == office.id)
    if engagement_id:
        q = q.where(Trial.engagement_id == engagement_id)
    engagements = (
        db.session.scalars(
            select(Engagement).where(
                Engagement.office_id == office.id, Engagement.status != "ended"
            )
        ).all()
        if not engagement_id
        else []
    )
    trials = [aix.overview(t) for t in db.session.scalars(q.order_by(Trial.id.desc()))]
    return render_template(
        "aix/trials.html",
        office=office,
        owner=owner,
        engagement_id=engagement_id,
        engagements=engagements,
        trials=trials,
        error=error,
        methods=aix.METHODS,
        tasks=aix.TASKS,
        metrics=aix.METRICS,
        problems=aix.PROBLEMS,
        decisions=aix.DECISIONS,
    ), 422 if error else 200
