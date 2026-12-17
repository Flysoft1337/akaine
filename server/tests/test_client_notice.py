"""Game notice feed: /notice/me shape, version bumping and withdrawal."""

import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from flask import Flask  # noqa: E402

from server import notice as notice_mod  # noqa: E402


class ClientNoticeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "game.db"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript(
                "CREATE TABLE client_notice("
                "ver INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,"
                " updated INTEGER NOT NULL);"
            )
            conn.commit()

        app = Flask("notice_test")
        app.register_blueprint(notice_mod.bp)
        self.client = app.test_client()
        self.patch = patch.object(notice_mod.Constant, "SQLITE_DATABASE_PATH", str(self.db))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def _publish(self, ver, title="更新", body="维护通知"):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("INSERT INTO client_notice VALUES(?,?,?,?)", (ver, title, body, ver * 1000))
            conn.commit()

    def _data(self):
        resp = self.client.get("/notice/me")
        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertTrue(payload["success"])
        return payload["data"]

    def test_empty_when_nothing_published(self):
        self.assertEqual(self._data(), {"ver": 0, "title": "", "body": ""})

    def test_withdrawal_keeps_version_across_connections(self):
        from web.routes.operations import save_game_notice
        with closing(sqlite3.connect(self.db)) as conn, conn:
            self.assertEqual(save_game_notice(conn, "A", "one"), 2)
            self.assertEqual(save_game_notice(conn, "B", "two"), 3)
            save_game_notice(conn, "", "")
        self.assertEqual(self._data()["ver"], 0)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            self.assertEqual(save_game_notice(conn, "C", "three"), 4)
        self.assertEqual(self._data()["ver"], 4)

    def test_withdrawal_of_legacy_notice(self):
        from web.routes.operations import save_game_notice
        self._publish(19, "old", "old")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            save_game_notice(conn, "", "")
            save_game_notice(conn, "", "")
            self.assertEqual(save_game_notice(conn, "new", "new"), 20)

    def test_returns_newest_version(self):
        self._publish(1, "第一版", "旧内容")
        self._publish(4, "第四版", "新内容")
        data = self._data()
        self.assertEqual(data["ver"], 4)
        self.assertEqual(data["title"], "第四版")
        self.assertEqual(data["body"], "新内容")
        self.assertEqual(data["updated"], 4000)

    def test_missing_table_degrades_to_no_notice(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("DROP TABLE client_notice")
            conn.commit()
        self.assertEqual(self._data()["ver"], 0)

    def test_route_is_get_only(self):
        self.assertIn(self.client.post("/notice/me").status_code, (404, 405))

    def test_studio_sql_stays_ascii(self):
        """portal/studio.sql is loaded with a bare read_text() in eight test call sites
        (and .sql files are read the same way elsewhere), which falls back to the OS
        locale codec - gbk on Windows - so non-ASCII comments break every suite."""
        raw = (SERVER_ROOT / "portal" / "studio.sql").read_bytes()
        try:
            raw.decode("ascii")
        except UnicodeDecodeError as exc:
            self.fail(f"portal/studio.sql must stay ASCII-only: {exc}")


if __name__ == "__main__":
    unittest.main()
