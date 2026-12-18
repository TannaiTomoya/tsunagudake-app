"""稼働中の接続先と控えの接続先を比べる。秘密情報は出力しない。"""

import configparser
import os
import re
import sys
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

ROOT = Path(__file__).resolve().parents[1]


def target(uri: str, defaults: Path) -> tuple[str, int, str]:
    db = make_url(uri)
    host = (db.host or "").lower()
    port = db.port if db.port is not None else 3306
    name = db.database or ""
    if (
        db.drivername != "mysql+pymysql"
        or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", host)
        or not 1 <= port <= 65535
        or name not in {"tsunagudake", "tsunagudake_live"}
        or set(db.query) - {"charset"}
    ):
        raise ValueError
    if (
        defaults.is_symlink()
        or not defaults.is_file()
        or defaults.stat().st_uid != os.getuid()
        or defaults.stat().st_mode & 0o777 != 0o600
    ):
        raise ValueError
    options = configparser.ConfigParser(interpolation=None)
    with defaults.open(encoding="utf-8") as stream:
        options.read_file(stream)
    client = options["client"]
    if (
        client.get("host", "").strip("'\"").lower() != host
        or int(client.get("port", "3306").strip("'\"")) != port
        or not client.get("user")
        or not client.get("password")
    ):
        raise ValueError
    return host, port, name


def main() -> int:
    try:
        uri = dotenv_values(ROOT / ".env", interpolate=False).get("DATABASE_URL")
        if not uri or os.environ.get("DATABASE_URL", uri) != uri:
            raise ValueError
        print(*target(uri, Path(sys.argv[1])))
    except OSError, KeyError, ValueError, IndexError, ArgumentError, configparser.Error:
        print(
            "アプリと控えのDB設定を確認してください。処理を中止しました。",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
