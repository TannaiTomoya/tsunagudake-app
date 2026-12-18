from flask import Blueprint, Response, abort, current_app, render_template, request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db
from tsunagu_rules.ledger import REQUIRED_BOUNDARIES

bp = Blueprint("public", __name__)


@bp.get("/")
def index() -> str:
    return render_template("public/index.html", home_title=HOME_TITLE)


@bp.get("/favicon.ico")
def favicon() -> Response:
    return current_app.send_static_file("icons/masu.ico")


@bp.get("/healthz")
def healthz() -> Response:
    try:
        db.session.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError:
        db.session.rollback()
        return Response("unavailable", status=503, mimetype="text/plain")
    return Response("ok", mimetype="text/plain")


@bp.get("/how")
def how() -> str:
    return render_template("public/how.html", boundaries=REQUIRED_BOUNDARIES)


@bp.get("/privacy")
def privacy() -> str:
    return render_template("public/privacy.html")


@bp.get("/terms")
def terms() -> str:
    return render_template("public/terms.html", boundaries=REQUIRED_BOUNDARIES)


SERVICES = {
    "accounting": (
        "会計事務所の資料回収と月次確認",
        "顧問先からの送付報告と事務所の到着数を照合。Chatwork・Slackへの通知と、会計ソフトを使い続けるための手順を紹介します。",
        (
            (
                "同じ顧問先を番号で結ぶ",
                "顧問先も自社用の組織を作ります。事務所の代表が顧問先番号と先方の代表メールを指定し、先方が事務所名を確かめて承認します。",
            ),
            (
                "送付数と到着数を照合する",
                "送付元は月の総数を報告します。事務所では受け取った資料を確認し、到着数を入力します。数の差が解消し、内容もそろった時点で担当者が完了を記録します。",
            ),
            (
                "今の会計ソフトを使い続ける",
                (
                    "freee会計・マネーフォワード クラウド会計・弥生会計を伝えます。"
                    "資料一覧のCSVは社内で集計します。仕訳の自動登録は行いません。"
                ),
            ),
        ),
    ),
    "business": (
        "企業の経理改善と請求書の二重入力対策",
        "請求書の転記、原本探し、担当者への確認を2週間計測。経理担当者と周囲の合計時間から改善の効果を確かめます。",
        (
            (
                "請求書1件を一緒にたどる",
                "最初に、金額や期限を何度入力しているかを確認します。既存の支払予定で足りる場合は、新たな入力欄を増やしません。",
            ),
            (
                "原本と下書きを分ける",
                (
                    "原本は権限を限定したGoogle Workspaceなどに残します。支払先、"
                    "番号、金額、期限は担当者が原本と比較します。支払済みの判定や振込は行いません。"
                ),
            ),
            (
                "2週間で続けるか決める",
                "同じ書類で手順の順番を交互に替え、時間と打ち直した欄数を比べます。誤確定や重複があれば現行手順に戻します。売上と請求の照合は別の試行に分けます。",
            ),
        ),
    ),
    "engineers": (
        "経理業務を支援するエンジニアの伴走",
        "会計事務所や企業の経理担当者と、資料回収・CSV集計・ChatworkやSlackへの通知を改善する仕事の進め方です。",
        (
            (
                "得意な業務と道具を登録する",
                "対応できる曜日と地域を登録します。守秘の誓約と研修、運営の翻訳課題の合格が必要です。経験は伴走先が確認します。",
            ),
            (
                "安全な範囲を先に合意する",
                "作業範囲、料金の割合と上限を確認してから引き受けます。税務判断、代理申告やお金の移動は対象外です。",
            ),
            (
                "担当者が続けられる状態にする",
                "合意した伴走の試行を開き、実測値を記録します。CSVの対象列や通知先、止め方と元の手順を担当者と一緒に確認し、引き継ぎます。",
            ),
        ),
    ),
}

HOME_TITLE = "会計事務所とエンジニアをつなぐ経理改善・資料回収支援"
HOME_DESCRIPTION = (
    "会計事務所と顧問先企業の資料回収を、地域のエンジニアが伴走支援。既存"
    "の会計ソフトを使いながら、送付件数の照合と2週間の業務改善を進めます。"
)


def _origin() -> str:
    return str(current_app.config["BASE_URL"]).rstrip("/")


def _paths() -> list[str]:
    return [
        "/",
        "/how",
        "/terms",
        "/privacy",
        *["/services/" + slug for slug in SERVICES],
    ]


def _profile() -> dict[str, str] | None:
    import json

    try:
        profile = json.loads(current_app.config["PUBLIC_LOCAL_PROFILE"])
    except ValueError:
        return None
    if (
        not isinstance(profile, dict)
        or set(profile) != {"name", "prefecture", "city", "street", "telephone"}
        or not all(isinstance(v, str) and v.strip() for v in profile.values())
    ):
        return None
    return {k: str(v) for k, v in profile.items()}


@bp.app_context_processor
def metadata() -> dict[str, object]:
    path = request.path
    if path not in _paths():
        return {}
    description = {
        "/": HOME_DESCRIPTION,
        "/how": (
            "エンジニアの選び方と、確認した削減時間に応じた料金の計算方法を解説します。"
        ),
        "/terms": "つなぐだけの利用条件と業務の範囲をご確認いただけます。",
        "/privacy": "各組織の情報、送付件数、試行記録の取り扱いについて説明します。",
    }.get(path)
    if not description:
        description = SERVICES[path.split("/")[-1]][1]
    local = _profile()
    graph: list[dict[str, object]] = [
        {
            "@type": "WebApplication",
            "name": "つなぐだけ",
            "url": _origin() + "/",
            "applicationCategory": "BusinessApplication",
            "operatingSystem": "Web",
            "inLanguage": "ja",
            "description": HOME_DESCRIPTION,
        }
    ]
    if local:
        graph.append(
            {
                "@type": "LocalBusiness",
                "url": _origin() + "/",
                "name": local["name"],
                "telephone": local["telephone"],
                "address": {
                    "@type": "PostalAddress",
                    "addressCountry": "JP",
                    "addressRegion": local["prefecture"],
                    "addressLocality": local["city"],
                    "streetAddress": local["street"],
                },
            }
        )
    return dict(
        description=description,
        canonical=_origin() + path,
        profile=local,
        structured={"@context": "https://schema.org", "@graph": graph}
        if path == "/"
        else None,
        services=SERVICES,
    )


@bp.get("/services/<slug>")
def service(slug: str) -> str:
    if slug not in SERVICES:
        abort(404)
    return render_template("public/service.html", service=SERVICES[slug], slug=slug)


@bp.get("/robots.txt")
def robots() -> Response:
    return Response(
        f"User-agent: *\nAllow: /\nSitemap: {_origin()}/sitemap.xml\n",
        mimetype="text/plain",
    )


@bp.get("/sitemap.xml")
def sitemap() -> Response:
    from xml.sax.saxutils import escape

    entries = "".join(
        f"<url><loc>{escape(_origin() + path)}</loc></url>" for path in _paths()
    )
    return Response(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + entries
        + "</urlset>",
        mimetype="application/xml",
    )
