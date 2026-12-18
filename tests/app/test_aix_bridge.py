import http.client
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from tools import aix_bridge as bridge


def test_t75_dry_run_without_originals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "local.csv"
    path.write_text(
        "日付,伝票番号,摘要\n2026/2/2,１０１,内部\n2026-01-02,102,外部\n",
        encoding="cp932",
    )
    monkeypatch.setattr(bridge, "post", lambda *a: pytest.fail("unexpected network"))
    monkeypatch.setattr(
        sys, "argv", ["bridge", str(path), "--month", "2026-02", "--encoding", "cp932"]
    )
    assert bridge.main() == 0
    text = capsys.readouterr().out
    assert "1件" in text and "内部" not in text and "１０１" not in text


@pytest.mark.parametrize(
    "rows",
    [
        "",
        "2026/2/3,５\n2026/2/3,5",
        "2026/2/30,1",
        "2026/3/3,4",
        "2026/2/1,",
        "2026/2/1,1,extra",
    ],
)
def test_t75_no_accidental_zero(tmp_path: Path, rows: str) -> None:
    path = tmp_path / "local.csv"
    path.write_text("日,番号\n" + rows, encoding="utf-8-sig")
    with pytest.raises(bridge.Failure):
        bridge.count_documents(path, "2026-02", "日", "番号", "utf-8-sig")


@pytest.mark.parametrize("service", ["slack", "chatwork"])
def test_t75_finite_payload_and_no_repeated_alerts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service: str
) -> None:
    class Stub:
        status = 200

        def __init__(self, host: str, timeout: int) -> None:
            self.host = host

        def request(
            self, method: str, path: str, body: bytes, headers: dict[str, str]
        ) -> None:
            assert method == "POST"
            if self.host == "tsunagudake.jp":
                assert path == "/api/deliveries"
                assert headers["Authorization"] == "Bearer " + delivery
                assert json.loads(body) == {"month": "2026-02", "sent": 4}
                return
            calls.append(path)
            assert delivery not in str(headers)
            if service == "slack":
                assert self.host == "slack.com" and path == "/api/chat.postMessage"
                assert headers["Authorization"] == "Bearer test"
                assert json.loads(body) == dict(channel="C12", text=message)
            else:
                assert (
                    self.host == "api.chatwork.com" and path == "/v2/rooms/12/messages"
                )
                assert headers["X-ChatWorkToken"] == "test"
                assert parse_qs(body.decode()) == dict(
                    body=[message], self_unread=["0"]
                )

        def getresponse(self) -> Stub:
            return self

        def read(self, size: int) -> bytes:
            if self.host == "tsunagudake.jp":
                return json.dumps(
                    dict(month="2026-02", sent=4, received=3, confirmed=False)
                ).encode()
            return b'{"ok":true,"message_id":"1"}' if success else b'{"ok":false}'

        def close(self) -> None:
            pass

    calls: list[str] = []
    delivery = "delivery_" + "X" * 43
    message = "資料回収 2026-02 ｜ 送付 4件 ・ 到着 3件 ・ 事務所確認待ち"
    monkeypatch.setattr(http.client, "HTTPSConnection", Stub)
    for k, v in dict(
        TSUNAGUDAKE_DELIVERY_TOKEN=delivery,
        SLACK_CHANNEL_ID="C12",
        SLACK_BOT_TOKEN="test",
        CHATWORK_ROOM_ID="12",
        CHATWORK_API_TOKEN="test",
    ).items():
        monkeypatch.setenv(k, v)
    success = True
    for _ in range(2):
        bridge.sync("2026-02", 4, service, tmp_path)
    assert len(calls) == 1
    success = False
    for _ in range(2):
        with pytest.raises(bridge.Failure):
            bridge.sync("2026-02", 4, service, tmp_path / "other")
    assert len(calls) == 2
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert delivery not in file.read_text() and message not in file.read_text()
