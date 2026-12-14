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

import server.auth
import server.friend
from core.config_manager import Config
from core.constant import Constant
from core.init import DatabaseInit
from core.sql import Connect
from tools.create_user_cli import create_account


class FriendContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.game_db = Path(self.temp.name) / "arcaea_database.db"
        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()

        self.viewer = create_account(self.game_db, "Viewer", "Str0ngPass!1")
        self.friend_decimal = create_account(self.game_db, "McDaliu", "Str0ngPass!2")
        self.friend_hidden = create_account(self.game_db, "HiddenUser", "Str0ngPass!3")
        self.friend_zero = create_account(self.game_db, "ZeroUser", "Str0ngPass!4")

        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET rating_ptt = ? WHERE user_id = ?",
                (91.6, self.friend_decimal["user_id"]),
            )
            conn.execute(
                "UPDATE user SET rating_ptt = ?, is_hide_rating = 1 WHERE user_id = ?",
                (123.4, self.friend_hidden["user_id"]),
            )
            conn.execute(
                "UPDATE user SET rating_ptt = 0 WHERE user_id = ?",
                (self.friend_zero["user_id"],),
            )
            conn.execute(
                "INSERT INTO friend(user_id_me, user_id_other) VALUES (?, ?)",
                (self.viewer["user_id"], self.friend_decimal["user_id"]),
            )
            conn.execute(
                "INSERT INTO friend(user_id_me, user_id_other) VALUES (?, ?)",
                (self.viewer["user_id"], self.friend_hidden["user_id"]),
            )
            conn.execute(
                "INSERT INTO friend(user_id_me, user_id_other) VALUES (?, ?)",
                (self.viewer["user_id"], self.friend_zero["user_id"]),
            )
            conn.commit()

        self.orig_db_path = Constant.SQLITE_DATABASE_PATH
        self.orig_client_7_3 = Config.CLIENT_7_3_ENABLED
        self.orig_allow_versions = list(Config.ALLOW_APPVERSION)

        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        Config.CLIENT_7_3_ENABLED = True
        Config.ALLOW_APPVERSION = ["7.3.1", "6.0.0"]

        def _restore():
            Constant.SQLITE_DATABASE_PATH = self.orig_db_path
            Config.CLIENT_7_3_ENABLED = self.orig_client_7_3
            Config.ALLOW_APPVERSION = self.orig_allow_versions

        self.addCleanup(_restore)

        game_db_str = str(self.game_db)
        for target in ("server.friend.Connect", "server.auth.Connect"):
            p = patch(target, side_effect=lambda *a, **kw: Connect(game_db_str))
            p.start()
            self.addCleanup(p.stop)

        p_auth = patch(
            "core.user.UserAuth.token_get_id",
            lambda self_auth: self.viewer["user_id"],
        )
        p_auth.start()
        self.addCleanup(p_auth.stop)

        self.app = Flask("friend_contract_test")
        self.app.register_blueprint(server.friend.bp)
        self.client = self.app.test_client()
        self.auth_headers_7_3 = {
            "Authorization": "Bearer dummy-token",
            "AppVersion": "7.3.1",
        }

    def test_friend_me_scales_ptt_to_int_for_7_3_1(self) -> None:
        resp = self.client.get("/friend/me", headers=self.auth_headers_7_3)
        self.assertEqual(resp.status_code, 200)
        payload = resp.get_json()
        self.assertTrue(payload["success"])
        val = payload["value"]
        self.assertEqual(val["max_friend"], Constant.MAX_FRIEND_COUNT)

        by_id = {row["user_id"]: row for row in val["friends"]}
        self.assertEqual(by_id[self.friend_decimal["user_id"]]["rating"], 916)
        self.assertIs(type(by_id[self.friend_decimal["user_id"]]["rating"]), int)
        self.assertEqual(by_id[self.friend_hidden["user_id"]]["rating"], -1)
        self.assertIs(type(by_id[self.friend_hidden["user_id"]]["rating"]), int)
        self.assertEqual(by_id[self.friend_zero["user_id"]]["rating"], 0)
        self.assertIs(type(by_id[self.friend_zero["user_id"]]["rating"]), int)

    def test_friend_add_and_delete_scale_ptt_for_7_3_1(self) -> None:
        extra = create_account(self.game_db, "ExtraUser", "Str0ngPass!5")
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET rating_ptt = ? WHERE user_id = ?",
                (243.3, extra["user_id"]),
            )
            conn.commit()

        add_resp = self.client.post(
            "/friend/me/add",
            headers=self.auth_headers_7_3,
            data={"friend_code": extra["user_code"]},
        )
        self.assertEqual(add_resp.status_code, 200)
        add_friends = {row["user_id"]: row for row in add_resp.get_json()["value"]["friends"]}
        self.assertEqual(add_friends[extra["user_id"]]["rating"], 2433)
        self.assertIs(type(add_friends[extra["user_id"]]["rating"]), int)
        self.assertEqual(add_friends[self.friend_decimal["user_id"]]["rating"], 916)
        self.assertIs(type(add_friends[self.friend_decimal["user_id"]]["rating"]), int)

        del_resp = self.client.post(
            "/friend/me/delete",
            headers=self.auth_headers_7_3,
            data={"friend_id": str(extra["user_id"])},
        )
        self.assertEqual(del_resp.status_code, 200)
        del_friends = {row["user_id"]: row for row in del_resp.get_json()["value"]["friends"]}
        self.assertNotIn(extra["user_id"], del_friends)
        self.assertEqual(del_friends[self.friend_decimal["user_id"]]["rating"], 916)
        self.assertIs(type(del_friends[self.friend_decimal["user_id"]]["rating"]), int)

    def test_friend_me_legacy_contract_truncates_float_to_int(self) -> None:
        resp = self.client.get(
            "/friend/me",
            headers={"Authorization": "Bearer dummy-token", "AppVersion": "6.0.0"},
        )
        self.assertEqual(resp.status_code, 200)
        by_id = {row["user_id"]: row for row in resp.get_json()["value"]["friends"]}
        self.assertEqual(by_id[self.friend_decimal["user_id"]]["rating"], 91)
        self.assertIs(type(by_id[self.friend_decimal["user_id"]]["rating"]), int)
        self.assertEqual(by_id[self.friend_hidden["user_id"]]["rating"], -1)


if __name__ == "__main__":
    unittest.main()
