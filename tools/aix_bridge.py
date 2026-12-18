"""端末内で伝票一覧を数える。--apply のときだけ件数を連携する。"""

import argparse
import csv
import hashlib
import http.client
import json
import os
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode


class Failure(Exception):
    pass


def count_documents(
    path: Path, month: str, date_col: str, id_col: str, encoding: str
) -> int:
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise Failure("対象月をYYYY-MMで指定してください。")
    ids: set[str] = set()
    with path.open(encoding=encoding, newline="") as source:
        rows = csv.DictReader(source, strict=True)
        columns = rows.fieldnames or []
        if (
            date_col == id_col
            or not {date_col, id_col}.issubset(columns)
            or len(columns) != len(set(columns))
        ):
            raise Failure("列名と文字コードを確認してください。")
        for row in rows:
            if None in row or None in row.values():
                raise Failure("列数が一致しません。")
            raw = unicodedata.normalize("NFKC", row[date_col]).strip().replace("/", "-")
            try:
                day = datetime.strptime(raw, "%Y-%m-%d")
            except ValueError:
                raise Failure("日付を年/月/日で確認してください。") from None
            key = unicodedata.normalize("NFKC", row[id_col]).strip()
            if not key:
                raise Failure("空の伝票番号があります。")
            if day.strftime("%Y-%m") == month:
                if key in ids:
                    raise Failure("伝票番号が重複しています。1伝票1行にしてください。")
                ids.add(key)
    if not 1 <= len(ids) <= 9999:
        raise Failure("対象月の件数が範囲外です。0件は画面から報告してください。")
    return len(ids)


def setting(name: str, pattern: str = r"[!-~]+") -> str:
    value = os.environ.get(name, "")
    if not re.fullmatch(pattern, value):
        raise Failure(name + " の設定を確認してください。")
    return value


def post(
    host: str, path: str, values: dict[str, object], secret: str, *, form: bool = False
) -> dict[str, object]:
    conn = http.client.HTTPSConnection(host, timeout=12)
    try:
        if form:
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "X-ChatWorkToken": secret,
            }
            body = urlencode(values).encode()
        else:
            headers = {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + secret,
            }
            body = json.dumps(values).encode()
        conn.request("POST", path, body, headers)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise Failure(f"{host} が処理を完了できませんでした（{response.status}）。")
        data = json.loads(response.read(262144))
        if not isinstance(data, dict):
            raise Failure("応答の形式を確認してください。")
        return data
    finally:
        conn.close()


def notify(service: str, target: str, message: str, credential: str) -> None:
    if service == "slack":
        data = post(
            "slack.com",
            "/api/chat.postMessage",
            {"channel": target, "text": message},
            credential,
        )
        if data.get("ok") is True:
            return
    elif service == "chatwork":
        data = post(
            "api.chatwork.com",
            f"/v2/rooms/{target}/messages",
            {"body": message, "self_unread": 0},
            credential,
            form=True,
        )
        if data.get("message_id"):
            return
    raise Failure("通知結果を確認できません。送信先を確認してください。")


def sync(month: str, sent: int, service: str, directory: Path) -> None:
    token = setting("TSUNAGUDAKE_DELIVERY_TOKEN", r"delivery_[A-Za-z0-9_-]{43}")
    if service == "slack":
        target = setting("SLACK_CHANNEL_ID", r"[CG][A-Z0-9]+")
        credential = setting("SLACK_BOT_TOKEN")
    elif service == "chatwork":
        target = setting("CHATWORK_ROOM_ID", r"[1-9][0-9]*")
        credential = setting("CHATWORK_API_TOKEN")
    else:
        target = credential = ""
    data = post(
        "tsunagudake.jp", "/api/deliveries", {"month": month, "sent": sent}, token
    )
    received = data.get("received")
    if (
        data.get("month") != month
        or type(data.get("sent")) is not int
        or data["sent"] != sent
        or type(received) is not int
        or not 0 <= received <= 9999
        or type(data.get("confirmed")) is not bool
    ):
        raise Failure("送付報告の応答を確認してください。")
    status = "事務所確認済み" if data["confirmed"] else "事務所確認待ち"
    message = f"資料回収 {month} ｜ 送付 {sent}件 ・ 到着 {received}件 ・ {status}"
    print(message)
    if service == "none":
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # 同じ月の最新の通知だけを覚える。状態が A→B→A と変われば再度知らせる。
    scope = hashlib.sha256(f"{token}:{service}:{target}:{month}".encode()).hexdigest()
    marker = directory / scope
    pending = directory / (scope + ".pending")
    digest = hashlib.sha256(message.encode()).hexdigest()
    try:
        with pending.open("x") as lock:
            lock.write(digest)
    except FileExistsError:
        raise Failure("通知結果を確認してから保留を解除してください。") from None
    if marker.exists() and marker.read_text() == digest:
        pending.unlink()
        print("前回の通知と同じため、再通知しません。")
        return
    notify(service, target, message, credential)
    pending.replace(marker)
    print("通知しました。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--month", required=True)
    parser.add_argument("--date-col", default="日付")
    parser.add_argument("--id-col", default="伝票番号")
    parser.add_argument(
        "--encoding", choices=("utf-8-sig", "cp932"), default="utf-8-sig"
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--notify", choices=("none", "slack", "chatwork"), default="none"
    )
    args = parser.parse_args()
    if not args.apply and args.notify != "none":
        parser.error("通知には --apply が必要です。")
    try:
        count = count_documents(
            args.file, args.month, args.date_col, args.id_col, args.encoding
        )
        if args.apply:
            sync(args.month, count, args.notify, Path.home() / ".tsunagudake-notices")
        else:
            print(f"{args.month} 送付予定 {count}件（端末内の確認のみ）")
        return 0
    except Failure as exc:
        print(exc, file=sys.stderr)
    except OSError, ValueError, csv.Error, http.client.HTTPException:
        print(
            "読込または通信に失敗。再実行前に報告と通知の状態を確認してください。",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
