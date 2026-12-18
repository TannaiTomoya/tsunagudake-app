"""T80 PC とドロワーで共通の作業メニューを検索する。"""

import pytest
from flask import Flask
from test_identity import identity_app as identity_app
from test_identity import sign_in


@pytest.mark.parametrize(
    ("role", "path", "target", "forbidden"),
    [
        ("office", "/o/1/partners", "/o/1/collection", "/admin/"),
        ("admin", "/admin/operations", "/admin/#offices", "/o/1/partners"),
        ("tsunagite", "/t/profile", "/t/#offers", "/admin/"),
    ],
)
def test_t80_work_menu_never_indexes_another_role(
    identity_app: Flask,
    role: str,
    path: str,
    target: str,
    forbidden: str,
) -> None:
    client = identity_app.test_client()
    assert sign_in(client, f"{role}@example.org") == 302
    page = client.get(path)
    assert page.status_code == 200
    assert page.text.count('id="work-nav"') == 1
    assert "vendor/fuse/fuse.basic.min.js" in page.text
    menu = page.text.split('<details class="menu-source">')[1].split("</details>")[0]
    assert menu.count('id="find-screen"') == 1
    assert f'href="{target}"' in menu and forbidden not in menu
    assert f'href="{path}"' in menu and 'aria-current="page"' in menu
    assert "@example.org" not in menu


def test_t80_guest_only_sees_available_entries(identity_app: Flask) -> None:
    client = identity_app.test_client()
    for enabled in (True, False):
        identity_app.config.update(PUBLIC_SIGNUP=enabled)
        page = client.get("/").text
        header = page.split('aria-label="メインメニュー"')[1].split("</nav>")[0]
        assert ('href="/start"' in header) == enabled
        assert 'href="/login"' in header
        assert 'id="work-nav"' not in page and 'id="find-screen"' not in page
        assert "fuse.basic.min.js" not in page
    identity_app.config.update(APP_ENV="demo", PUBLIC_SIGNUP=True)
    page = client.get("/").text
    assert 'href="/login"' not in page and 'href="/start"' not in page
