import pytest

from app import create_app


@pytest.mark.parametrize("mode", ["demo", "production"])
def test_t79_guide_in_preparation_and_invite_only_modes(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    app = create_app()
    app.config.update(APP_ENV=mode, PUBLIC_SIGNUP=False)
    page = app.test_client().get("/")
    assert page.status_code == 200
    assert page.text.count('id="masu-guide-trigger"') == 1
    assert page.text.count('id="masu-guide-panel"') == 1
    guide = page.text.split('<details class="masu-guide">', 1)[1]
    trigger, content = guide.split("</summary>", 1)
    assert 'aria-controls="masu-guide-panel"' in trigger
    assert "マスに聞く" in trigger and "閉じる" in trigger
    assert 'id="masu-guide-panel"' in content
    lines = content.split('class="guide-lines"', 1)[1].split("</div>", 1)[0]
    assert "立場を選ぶ" in lines
    assert "申し込" not in lines
