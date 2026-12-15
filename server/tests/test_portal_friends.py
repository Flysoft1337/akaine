import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from flask import Flask

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

import portal
from core.config_manager import Config
from core.constant import Constant
from core.init import DatabaseInit
from core.limiter import ArcLimiter
from portal.auth import PORTAL_CSRF_HEADER, clear_all_sessions
from tools.create_user_cli import create_account


class PortalFriendsTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_all_sessions()
        ArcLimiter.storage.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game_db = root / "arcaea_database.db"
        self.log_db = root / "arcaea_log.db"
        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()
        self.pw1 = "test-only-pw-1"
        self.pw2 = "test-only-pw-2"
        self.p1 = create_account(self.game_db, "FriendAlpha", self.pw1)
        self.p2 = create_account(self.game_db, "FriendBeta", self.pw2)
        self.p3 = create_account(self.game_db, "FriendHidden", "test-only-pw-3")
        self.a = self.p1["user_id"]
        self.b = self.p2["user_id"]
        self.c = self.p3["user_id"]
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute("UPDATE user SET rating_ptt=1280, is_profile_public=1, is_hide_rating=0 WHERE user_id=?", (self.a,))
            conn.execute("UPDATE user SET rating_ptt=1190, is_profile_public=1, is_hide_rating=0 WHERE user_id=?", (self.b,))
            conn.execute("UPDATE user SET rating_ptt=1350, is_profile_public=1, is_hide_rating=1 WHERE user_id=?", (self.c,))
            conn.execute("INSERT INTO friend VALUES (?,?)", (self.a, self.b))
            conn.execute("INSERT INTO friend VALUES (?,?)", (self.b, self.a))
            conn.execute("INSERT INTO friend VALUES (?,?)", (self.a, self.c))
            conn.commit()
        self.orig_portal = Config.ENABLE_PLAYER_PORTAL
        Config.ENABLE_PLAYER_PORTAL = True
        self.addCleanup(setattr, Config, "ENABLE_PLAYER_PORTAL", self.orig_portal)
        self.addCleanup(clear_all_sessions)
        self.addCleanup(ArcLimiter.storage.reset)
        app = Flask("portal_friends_test")
        app.register_blueprint(portal.create_blueprint(game_db_path=self.game_db, log_db_path=self.log_db,
                                                       asset_root=SERVER_ROOT / "assets", cache_dir=root / "cache"))
        self.client = app.test_client()

    def _login(self, name, password):
        resp = self.client.post("/portal/api/auth/login", json={"username": name, "password": password})
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()["csrf"]

    def test_list_friends(self):
        self.assertEqual(self.client.get("/portal/api/account/friends").status_code, 401)
        self._login("FriendAlpha", self.pw1)
        data = self.client.get("/portal/api/account/friends").get_json()
        self.assertEqual(data["max_friend"], Constant.MAX_FRIEND_COUNT)
        items = {i["user_id"]: i for i in data["items"]}
        self.assertEqual(set(items), {self.b, self.c})
        self.assertTrue(items[self.b]["is_mutual"])
        self.assertFalse(items[self.c]["is_mutual"])
        self.assertEqual(items[self.b]["rating_ptt"], 11.9)
        self.assertIsNone(items[self.c]["rating_ptt"])
        self.assertIsNone(items[self.c]["ptt_display"])

    def test_add_friend_flow(self):
        url = "/portal/api/account/friends/add"
        self.assertEqual(self.client.post(url, json={"friend_code": self.p3["user_code"]}).status_code, 401)
        csrf = self._login("FriendBeta", self.pw2)
        self.assertEqual(self.client.post(url, json={"friend_code": self.p3["user_code"]}).status_code, 403)
        hdr = {PORTAL_CSRF_HEADER: csrf}
        for bad in ("", "12345", "12345678a", "1234567890"):
            self.assertEqual(self.client.post(url, json={"friend_code": bad}, headers=hdr).status_code, 400)
        self.assertEqual(self.client.post(url, json={"friend_code": "999999999"}, headers=hdr).status_code, 404)
        self.assertEqual(self.client.post(url, json={"friend_code": self.p2["user_code"]}, headers=hdr).status_code, 400)
        self.assertEqual(self.client.post(url, json={"friend_code": self.p1["user_code"]}, headers=hdr).status_code, 409)
        resp = self.client.post(url, json={"friend_code": self.p3["user_code"]}, headers=hdr)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["friend"]["user_id"], self.c)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertTrue(db.execute("SELECT 1 FROM friend WHERE user_id_me=? AND user_id_other=?", (self.b, self.c)).fetchone())
        self.assertEqual(self.client.post(url, json={"friend_code": self.p3["user_code"]}, headers=hdr).status_code, 409)

    def test_add_friend_list_full(self):
        with closing(sqlite3.connect(self.game_db)) as db:
            db.execute("DELETE FROM friend WHERE user_id_me=? AND user_id_other=?", (self.a, self.c))
            db.executemany("INSERT INTO friend VALUES (?,?)", [(self.a, 900000 + i) for i in range(Constant.MAX_FRIEND_COUNT - 1)])
            db.commit()
        csrf = self._login("FriendAlpha", self.pw1)
        resp = self.client.post("/portal/api/account/friends/add", json={"friend_code": self.p3["user_code"]},
                                headers={PORTAL_CSRF_HEADER: csrf})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.get_json()["error"], "friend_list_full")

    def test_remove_friend(self):
        url = "/portal/api/account/friends/remove"
        self.assertEqual(self.client.post(url, json={"user_id": self.b}).status_code, 401)
        csrf = self._login("FriendAlpha", self.pw1)
        hdr = {PORTAL_CSRF_HEADER: csrf}
        self.assertEqual(self.client.post(url, json={"user_id": self.b}).status_code, 403)
        for bad in (None, "x", 0, -1, self.a):
            self.assertEqual(self.client.post(url, json={"user_id": bad}, headers=hdr).status_code, 400)
        self.assertEqual(self.client.post(url, json={"user_id": self.b}, headers=hdr).status_code, 200)
        self.assertEqual(self.client.post(url, json={"user_id": self.b}, headers=hdr).status_code, 404)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM friend WHERE user_id_me=? AND user_id_other=?", (self.a, self.b)).fetchone())
            # one-way removal keeps the reverse row
            self.assertTrue(db.execute("SELECT 1 FROM friend WHERE user_id_me=? AND user_id_other=?", (self.b, self.a)).fetchone())
        data = self.client.get("/portal/api/account/friends").get_json()
        self.assertEqual([i["user_id"] for i in data["items"]], [self.c])

    def test_add_rate_limited(self):
        csrf = self._login("FriendAlpha", self.pw1)
        hdr = {PORTAL_CSRF_HEADER: csrf}
        codes = [self.client.post("/portal/api/account/friends/add", json={"friend_code": "000000000"}, headers=hdr).status_code
                 for _ in range(25)]
        self.assertIn(429, codes)
        self.assertEqual(codes[-1], 429)


if __name__ == "__main__":
    unittest.main()