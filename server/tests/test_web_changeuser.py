import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from flask import Flask

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

import web.index
import web.login
from core.config_manager import Config
from core.constant import Constant
from core.init import DatabaseInit
from core.present import UserPresentList
from core.sql import Connect
from core.user import User
from tools.create_user_cli import create_account


class WebChangeUserTests(unittest.TestCase):
    def setUp(self) -> None:
        web.login.web_login_limiter.storage.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.game_db = Path(self.temp.name) / "arcaea_database.db"
        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()

        self.p1 = create_account(self.game_db, "AliceOne", "Str0ngPass!1")
        self.p2 = create_account(self.game_db, "BobTwo", "Str0ngPass!2")

        self.orig_db_path = Constant.SQLITE_DATABASE_PATH
        self.orig_enable = Config.ENABLE_WEB_ADMIN
        self.orig_user = Config.USERNAME
        self.orig_pass = Config.PASSWORD
        self.orig_secret = Config.SECRET_KEY

        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        Config.ENABLE_WEB_ADMIN = True
        Config.ENABLE_LEGACY_WEB_ADMIN = True
        Config.USERNAME = "admin"
        Config.PASSWORD = "Adm1nTestPass!"
        Config.SECRET_KEY = "unit-test-secret-key"

        game_db_str = str(self.game_db)
        connect_patch = patch("web.index.Connect", side_effect=lambda: Connect(game_db_str))
        connect_patch.start()
        self.addCleanup(connect_patch.stop)

        def _restore():
            Constant.SQLITE_DATABASE_PATH = self.orig_db_path
            Config.ENABLE_WEB_ADMIN = self.orig_enable
            Config.USERNAME = self.orig_user
            Config.PASSWORD = self.orig_pass
            Config.SECRET_KEY = self.orig_secret

        self.addCleanup(_restore)

        self.app = Flask(
            "web_changeuser_test",
            template_folder=str(SERVER_ROOT / "templates"),
            static_folder=str(SERVER_ROOT / "static"),
        )
        self.app.config["SECRET_KEY"] = Config.SECRET_KEY
        self.app.register_blueprint(web.login.bp)
        self.app.register_blueprint(web.index.bp)
        self.client = self.app.test_client()

        resp = self.client.post(
            "/web/login",
            data={"username": Config.USERNAME, "password": Config.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)

    def _get_csrf(self) -> str:
        page = self.client.get("/web/changeuser")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        self.assertIsNotNone(m)
        return m.group(1)

    def test_single_player_edit_validation_bulk_and_allplayer(self) -> None:
        csrf = self._get_csrf()

        # 1. Edit single player: name, user_code, rating_ptt, ticket=0, fragment=9999
        res = self.client.post(
            "/web/changeuser/edituser",
            data={
                "csrf_token": csrf,
                "name": "AliceOne",
                "user_code": "",
                "new_name": "AliceRenamed",
                "new_user_code": "123456789",
                "rating_ptt": "12.345",
                "ticket": "0",
                "fragment": "9999",
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        self.assertIn("用户信息修改成功", body)
        self.assertIn("9999 残片礼物", body)

        with closing(sqlite3.connect(self.game_db)) as conn:
            row = conn.execute(
                "SELECT name, user_code, rating_ptt, ticket FROM user WHERE user_id = ?",
                (self.p1["user_id"],),
            ).fetchone()
            self.assertEqual(row, ("AliceRenamed", "123456789", 1234.5, 0))
            u = User()
            u.user_id = self.p1["user_id"]
            plist = UserPresentList(conn.cursor(), u)
            plist.select_user_presents()
            self.assertEqual(len(plist.presents), 1)
            self.assertEqual(plist.presents[0].items[0].item_type, "fragment")
            self.assertEqual(plist.presents[0].items[0].amount, 9999)

        # 2. Reject duplicate name, duplicate user_code, and invalid user_code
        for bad_payload, err_msg in (
            ({"new_name": "BobTwo"}, "用户名已存在"),
            ({"new_user_code": self.p2["user_code"]}, "好友码已存在"),
            ({"new_user_code": "12345"}, "好友码必须为 9 位数字"),
        ):
            r_bad = self.client.post(
                "/web/changeuser/edituser",
                data={"csrf_token": csrf, "name": "AliceRenamed", "user_code": "", **bad_payload},
                follow_redirects=True,
            )
            self.assertIn(err_msg, r_bad.get_data(as_text=True))

        with closing(sqlite3.connect(self.game_db)) as conn:
            row = conn.execute(
                "SELECT name, user_code FROM user WHERE user_id = ?",
                (self.p1["user_id"],),
            ).fetchone()
            self.assertEqual(row, ("AliceRenamed", "123456789"))

        # 3. Check /web/allplayer renders renamed player without fake server fragment balance
        all_html = self.client.get("/web/allplayer").get_data(as_text=True)
        self.assertIn("AliceRenamed", all_html)

        # 4. Bulk update ticket & send fragment present for all players
        r_bulk = self.client.post(
            "/web/changeuser/edituser",
            data={"csrf_token": csrf, "ticket": "500", "fragment": "2000"},
            follow_redirects=True,
        )
        bulk_body = r_bulk.get_data(as_text=True)
        self.assertIn("全部用户信息修改成功", bulk_body)
        self.assertIn("2000 残片礼物", bulk_body)

        with closing(sqlite3.connect(self.game_db)) as conn:
            tickets = [r[0] for r in conn.execute("SELECT ticket FROM user").fetchall()]
            self.assertEqual(tickets, [500, 500])
            p2_presents = conn.execute(
                "SELECT pi.amount FROM user_present up "
                "JOIN present_item pi ON pi.present_id = up.present_id "
                "WHERE up.user_id = ? AND pi.type = 'fragment'",
                (self.p2["user_id"],),
            ).fetchall()
            self.assertEqual([r[0] for r in p2_presents], [2000])


if __name__ == "__main__":
    unittest.main()
