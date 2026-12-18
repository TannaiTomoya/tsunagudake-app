from pathlib import Path
from struct import unpack
from unittest.mock import patch
from urllib.parse import urljoin

import pytest
from flask.testing import FlaskClient
from sqlalchemy.exc import OperationalError

from app import create_app
from app.extensions import db


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> FlaskClient:
    monkeypatch.setenv("APP_ENV", "test")
    return create_app().test_client()


def test_t32_health_and_headers(client: FlaskClient) -> None:
    response = client.get("/healthz", base_url="https://localhost")
    assert response.status_code == 200
    assert response.data == b"ok"
    assert response.mimetype == "text/plain"
    assert response.headers["Content-Security-Policy"] == (
        "default-src 'self'; frame-ancestors 'none'"
    )
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "same-origin"
    assert "max-age=" in response.headers["Strict-Transport-Security"]


def test_t32_database_failure_is_unavailable(client: FlaskClient) -> None:
    with patch.object(
        db.session, "execute", side_effect=OperationalError(None, None, OSError())
    ):
        response = client.get("/healthz")
    assert response.status_code == 503
    assert response.data == b"unavailable"


def test_t32_bad_host(client: FlaskClient) -> None:
    assert client.get("/healthz", base_url="http://unknown.invalid").status_code == 400


def test_home_uses_local_styles(client: FlaskClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    plain = response.get_data(as_text=True).replace("<wbr>", "")
    assert "経理の手間を、" in plain and "エンジニアと減らす。" in plain
    # 何をするか・事務所がすること・料金と信頼を、トップで読める（#98）。
    for phrase in (
        "今の会計ソフトを使いながら",
        "地域のエンジニアが週に一度",
        "困りごとを書く",
        "エンジニアを選ぶ",
        "効果を確かめる",
        "減らなければ0円。",
        "合意は台帳に残ります。",
    ):
        assert phrase in plain
    for phrase in (
        "二重入力を減らす",
        "顧問先の相談に",
        "減らなければ0円",
    ):
        assert phrase in response.get_data(as_text=True)
    for path in ("/static/vendor/pico.min.css", "/static/css/theme.css"):
        assert path in response.get_data(as_text=True)
        assert client.get(path).status_code == 200


def test_screens_never_say_matching() -> None:
    # 画面の言葉は「候補」。「マッチング」は使わない（#98）。
    for path in Path("app").rglob("*"):
        if path.suffix in {".html", ".js", ".py", ".json", ".svg"}:
            assert "マッチング" not in path.read_text(), str(path)


@pytest.mark.parametrize(
    ("path", "title", "status"),
    [
        ("/", "会計事務所とエンジニアをつなぐ経理改善・資料回収支援｜つなぐだけ", 200),
        ("/how", "しくみ｜つなぐだけ", 200),
        ("/login", "ログイン｜つなぐだけ", 200),
        ("/missing", "確認してください｜つなぐだけ", 404),
    ],
)
def test_branded_pages(client: FlaskClient, path: str, title: str, status: int) -> None:
    response = client.get(path)
    assert response.status_code == status
    html = response.get_data(as_text=True)
    assert f"<title>{title}</title>" in html
    assert 'aria-label="メインメニュー"' in html
    assert "/demo/enter" not in html
    if path == "/how":
        assert "登録ID" not in html
        assert "先に登録された人" in html
    if path == "/missing":
        assert "ホームから開き直してください" in html


def test_masu_app_icons(client: FlaskClient) -> None:
    manifest_path = "/static/manifest.json"
    apple_icon = "/static/icons/masu-180.png"
    for page in ("/", "/login"):
        html = client.get(page).get_data(as_text=True)
        assert f'rel="manifest" href="{manifest_path}"' in html
        assert f'rel="apple-touch-icon" sizes="180x180" href="{apple_icon}"' in html
        assert 'rel="icon" href="/favicon.ico"' in html

    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 200
    assert favicon.data[:4] == b"\x00\x00\x01\x00"
    manifest = client.get(manifest_path).get_json()
    assert manifest["name"] == manifest["short_name"] == "つなぐだけ"
    assert manifest["display"] == "standalone"
    assert urljoin(manifest_path, manifest["start_url"]) == "/"
    assert urljoin(manifest_path, manifest["scope"]) == "/"

    assert {(icon["purpose"], icon["sizes"]) for icon in manifest["icons"]} == {
        ("any", "192x192"),
        ("any", "512x512"),
        ("maskable", "512x512"),
    }
    for icon in [*manifest["icons"], {"src": apple_icon, "sizes": "180x180"}]:
        png = client.get(urljoin(manifest_path, icon["src"]))
        assert png.status_code == 200
        assert png.mimetype == "image/png"
        assert png.data[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = unpack(">II", png.data[16:24])
        assert f"{width}x{height}" == icon["sizes"]


@pytest.mark.parametrize("path", ["/", "/how"])
def test_money_flow_shows_who_pays_whom(client: FlaskClient, path: str) -> None:
    html = client.get(path).get_data(as_text=True)
    figure = html.split('<figure class="money-flow"', 1)[1].split("</figure>", 1)[0]
    for text in (
        "会計事務所",
        "つなぎ手",
        "料金を振込",
        "減った時間 × 時給 × 割合（50%未満）",
        "減らなければ、つなぎ手への料金は0円です。",
        "アプリはお金を預かりません。",
        "紹介料・仲介手数料はともに0円です。",
    ):
        assert text in figure
    assert "32,000円" not in figure
    if path == "/how":
        assert "理由ごとに何点かを表示します" in html


def test_t31_public_menu_works_without_scripts_and_assets_are_local(
    client: FlaskClient,
) -> None:
    html = client.get("/").get_data(as_text=True)
    menu = html.split('<details class="menu-source">')[1].split("</details>")[0]
    assert "<summary" in menu and "メニュー" in menu and 'href="/how#fees"' in menu
    assert "担当の仕事" not in menu and "デモで入る" not in menu
    for path in (
        "vendor/lucide/icons.svg",
        "vendor/fuse/fuse.basic.min.js",
        "office-support.webp",
        "js/workspace.js",
        "css/workspace.css",
    ):
        assert client.get(f"/static/{path}").status_code == 200
    assert "fuse.basic.min.js" not in html


def test_t79_preparation_offers_public_actions_only(client: FlaskClient) -> None:
    client.application.config.update(APP_ENV="demo", PUBLIC_SIGNUP=True)
    home = client.get("/").text
    assert 'href="#roles"' in home and 'id="roles"' in home
    assert 'href="/#availability"' in home and 'id="availability"' in home
    for slug in ("accounting", "business", "engineers"):
        path = f"/services/{slug}"
        assert f'href="{path}"' in home
        page = client.get(path).text
        assert f'href="{path}" aria-current="page"' in page
        anchor = "matching" if slug == "engineers" else "trial"
        assert f'href="/how#{anchor}"' in page
        for body in (home, page):
            assert 'href="/how#fees"' in body
            assert 'href="/login"' not in body and 'href="/start' not in body


@pytest.mark.parametrize("signup", [True, False])
def test_t79_public_next_step(client: FlaskClient, signup: bool) -> None:
    client.application.config.update(PUBLIC_SIGNUP=signup)
    for slug, kind in (
        ("accounting", "office"),
        ("business", "business"),
        ("engineers", "engineer"),
    ):
        page = client.get(f"/services/{slug}").text.split('class="next-step"', 1)[1]
        if signup:
            assert f'href="/start?kind={kind}"' in page
        else:
            assert "招待制" in page and 'href="/login"' in page
            assert "/start" not in page


def test_t79_fee_calculator_has_no_submission(client: FlaskClient) -> None:
    page = client.get("/how").text
    assert "/static/js/documents.js" in page
    for target in ("translation", "matching", "trial", "fees"):
        assert f'id="{target}"' in page
    fees = page.split('id="fees"', 1)[1].split("</section>", 1)[0]
    assert "<form" not in fees and "<fieldset data-estimate-form" in fees
    for field in ("estimate_hours", "hourly", "share_percent", "cap_yen"):
        assert f'name="{field}"' in fees
    assert 'aria-live="polite"' in fees
    assert "<noscript>" in fees and "月16,000円" in fees
