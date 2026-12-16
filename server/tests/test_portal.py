import hashlib
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from flask import Flask

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

import portal
from core.config_manager import Config
from core.init import DatabaseInit
from portal.auth import PORTAL_COOKIE_NAME, PORTAL_CSRF_HEADER, clear_all_sessions
from tools.create_user_cli import create_account


class PortalTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_all_sessions()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game_db = root / "arcaea_database.db"
        self.cache_dir = root / "portal_cache"
        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()

        self.pw1 = "test-only-pass-1"
        self.pw2 = "test-only-pass-2"
        self.p1 = create_account(self.game_db, "PortalOne", self.pw1)
        self.p2 = create_account(self.game_db, "PortalTwo", self.pw2)
        self.p3 = create_account(self.game_db, "PortalPriv", "test-only-pass-3")
        self.p4 = create_account(self.game_db, "PortalLegacy", "test-only-pass-4")

        legacy_digest = hashlib.sha256(b"test-only-pass-4").hexdigest()
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET rating_ptt = 1234, character_id = 0, is_profile_public = 1, is_hide_rating = 0 WHERE user_id = ?",
                (self.p1["user_id"],),
            )
            conn.execute(
                "UPDATE user SET rating_ptt = 1150, character_id = 1, is_profile_public = 1, is_hide_rating = 1 WHERE user_id = ?",
                (self.p2["user_id"],),
            )
            conn.execute(
                "UPDATE user SET rating_ptt = 1050, is_profile_public = 0 WHERE user_id = ?",
                (self.p3["user_id"],),
            )
            conn.execute(
                "UPDATE user SET password = ?, is_profile_public = 1 WHERE user_id = ?",
                (legacy_digest, self.p4["user_id"]),
            )
            conn.execute(
                "INSERT OR IGNORE INTO character (character_id, name, max_level, is_uncapped) VALUES (0, 'Hikari', 30, 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('sayonarahatsukoi', 'Sayonara Hatsukoi', 10, 40, 70, -1, -1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('fractureray', 'Fracture Ray', 40, 75, 113, -1, -1)"
            )
            now_ms = int(time.time() * 1000)
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, time_played, best_clear_type, clear_type, rating, score_v2) "
                "VALUES (?, 'fractureray', 2, 9920000, 900, 1200, 5, 2, ?, 2, 2, 12.6, 0)",
                (self.p1["user_id"], now_ms - 5000),
            )
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, time_played, best_clear_type, clear_type, rating, score_v2) "
                "VALUES (?, 'sayonarahatsukoi', 2, 10000500, 500, 600, 0, 0, ?, 3, 3, 9.0, 0)",
                (self.p1["user_id"], now_ms - 10000),
            )
            conn.execute(
                "INSERT INTO recent30 (user_id, r_index, time_played, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, health, modifier, clear_type, rating) "
                "VALUES (?, 0, ?, 'fractureray', 2, 9920000, 900, 1200, 5, 2, 100, 0, 2, 12.6)",
                (self.p1["user_id"], now_ms - 5000),
            )
            conn.execute(
                "UPDATE user SET song_id = 'fractureray', difficulty = 2, score = 9920000, time_played = ?, clear_type = 2, rating = 12.6 WHERE user_id = ?",
                (now_ms - 5000, self.p1["user_id"]),
            )
            conn.execute(
                "INSERT INTO login (access_token, user_id, login_time, login_ip, login_device) VALUES ('test-only-tok', ?, 1000, '127.0.0.1', 'dev1')",
                (self.p1["user_id"],),
            )
            conn.commit()

        self.orig_enabled = Config.ENABLE_PLAYER_PORTAL
        self.orig_rate = Config.PORTAL_LOGIN_RATE_LIMIT
        Config.ENABLE_PLAYER_PORTAL = True
        Config.PORTAL_LOGIN_RATE_LIMIT = "50/5 minutes"

        def _restore():
            Config.ENABLE_PLAYER_PORTAL = self.orig_enabled
            Config.PORTAL_LOGIN_RATE_LIMIT = self.orig_rate
            clear_all_sessions()

        self.addCleanup(_restore)

        self.app = Flask("portal_test")
        self.app.config["SECRET_KEY"] = "test-only-portal-secret"
        self.app.register_blueprint(
            portal.create_blueprint(
                game_db_path=self.game_db,
                asset_root=SERVER_ROOT / "assets",
                cache_dir=self.cache_dir,
            )
        )
        self.client = self.app.test_client()

    def _login(self, client, username: str, pw: str):
        return client.post(
            "/portal/api/auth/login",
            json={"username": username, "password": pw},
        )

    def test_disabled_returns_404(self):
        Config.ENABLE_PLAYER_PORTAL = False
        resp = self.client.get("/portal/api/me")
        self.assertEqual(resp.status_code, 404)

    def test_login_case_insensitive_user_code_and_legacy_rehash(self):
        # Case-insensitive login + cookie attributes
        resp = self._login(self.client, "portalone", self.pw1)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["user"]["name"], "PortalOne")
        set_cookie = "\n".join(resp.headers.getlist("Set-Cookie"))
        self.assertIn(f"{PORTAL_COOKIE_NAME}=", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        self.assertIn("Path=/portal/api", set_cookie)

        # User code login + legacy SHA-256 auto-upgrade to scrypt
        c2 = self.app.test_client()
        resp2 = self._login(c2, self.p4["user_code"], "test-only-pass-4")
        self.assertEqual(resp2.status_code, 200)
        with closing(sqlite3.connect(self.game_db)) as conn:
            new_hash = conn.execute(
                "SELECT password FROM user WHERE user_id = ?",
                (self.p4["user_id"],),
            ).fetchone()[0]
        self.assertTrue(str(new_hash).startswith("scrypt$"))

    def test_login_failures_and_ban_rejection(self):
        bad = self._login(self.client, "PortalOne", "wrong-pass")
        self.assertEqual(bad.status_code, 401)

        with closing(sqlite3.connect(self.game_db)) as conn:
            future_ms = int((time.time() + 86400) * 1000)
            conn.execute(
                "UPDATE user SET ban_flag = ? WHERE user_id = ?",
                (f"1:{future_ms}", self.p2["user_id"]),
            )
            conn.commit()
        banned = self._login(self.client, "PortalTwo", self.pw2)
        self.assertEqual(banned.status_code, 403)
        self.assertEqual(banned.get_json()["error"], "account_banned")

    def test_csrf_and_password_change_revokes_sessions(self):
        c_other = self.app.test_client()
        self.assertEqual(self._login(c_other, "PortalOne", self.pw1).status_code, 200)

        res = self._login(self.client, "PortalOne", self.pw1)
        csrf = res.get_json()["csrf"]

        # Missing CSRF -> 403
        no_csrf = self.client.post(
            "/portal/api/account/password",
            json={"current_password": self.pw1, "new_password": "test-only-new-pw1"},
        )
        self.assertEqual(no_csrf.status_code, 403)

        # Too short -> 400
        short_pw = self.client.post(
            "/portal/api/account/password",
            headers={PORTAL_CSRF_HEADER: csrf},
            json={"current_password": self.pw1, "new_password": "123"},
        )
        self.assertEqual(short_pw.status_code, 400)

        # Valid change -> rotates current session, revokes other web session & game login
        ok = self.client.post(
            "/portal/api/account/password",
            headers={PORTAL_CSRF_HEADER: csrf},
            json={"current_password": self.pw1, "new_password": "test-only-new-pw1"},
        )
        self.assertEqual(ok.status_code, 200)
        ok_data = ok.get_json()
        self.assertTrue(ok_data["ok"])
        self.assertEqual(ok_data["kicked_game_sessions"], 1)
        new_csrf = ok_data["csrf"]
        self.assertNotEqual(new_csrf, csrf)

        # Current session stays logged in
        me = self.client.get("/portal/api/me")
        self.assertTrue(me.get_json()["authenticated"])

        # Other web session was revoked
        other_me = c_other.get("/portal/api/me")
        self.assertFalse(other_me.get_json()["authenticated"])

        # Old password fails, new password works
        self.assertEqual(self._login(self.app.test_client(), "PortalOne", self.pw1).status_code, 401)
        self.assertEqual(
            self._login(self.app.test_client(), "PortalOne", "test-only-new-pw1").status_code,
            200,
        )

    def test_profile_partner(self):
        table = "user_char_full" if getattr(Config, "CHARACTER_FULL_UNLOCK", False) else "user_char"
        uid = self.p2["user_id"]
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(f"INSERT OR REPLACE INTO {table} (user_id, character_id, is_uncapped, is_uncapped_override) VALUES (?, 0, 1, 0)", (uid,))
            url = "/portal/api/players/PortalTwo/summary"
            for favorite, expected in [(0, 0), (-1, 1)]:
                conn.execute("UPDATE user SET favorite_character = ? WHERE user_id = ?", (favorite, uid))
                conn.commit()
                player = self.client.get(url).get_json()["player"]
                self.assertEqual(player["character_id"], expected)
                if favorite == 0:
                    self.assertTrue(player["is_char_uncapped"])

    def test_public_lookup_and_privacy_controls(self):
        # Search only returns public accounts
        sr = self.client.get("/portal/api/players/search")
        self.assertEqual(sr.status_code, 200)
        names = {item["name"] for item in sr.get_json()["items"]}
        self.assertIn("PortalOne", names)
        self.assertIn("PortalTwo", names)
        self.assertNotIn("PortalPriv", names)

        # Hide rating masks PTT for guests
        p2_sum = self.client.get("/portal/api/players/PortalTwo/summary")
        self.assertEqual(p2_sum.status_code, 200)
        self.assertEqual(p2_sum.get_json()["player"]["rating_ptt"], -1.0)
        self.assertIsNone(p2_sum.get_json()["player"]["server_rank"])

        # Private profile blocked for guests, accessible to owner
        priv_guest = self.client.get("/portal/api/players/PortalPriv/summary")
        self.assertEqual(priv_guest.status_code, 403)
        self.assertEqual(priv_guest.get_json()["error"], "profile_private")

        self.assertEqual(self._login(self.client, "PortalPriv", "test-only-pass-3").status_code, 200)
        priv_self = self.client.get("/portal/api/players/PortalPriv/summary")
        self.assertEqual(priv_self.status_code, 200)
        self.assertTrue(priv_self.get_json()["player"]["is_self"])

    def test_slow_query_site_and_live_board(self):
        from core import query_metrics
        from unittest.mock import patch
        with patch.object(query_metrics, "SLOW_MS", 0):
            res = self.client.get("/portal/api/leaderboard/live")
        self.assertEqual(res.status_code, 200)
        self.assertIn("no-store", res.headers["Cache-Control"])
        self.assertTrue(any(q["site"].startswith("routes.py:") for q in query_metrics.recent_queries()))

    def test_settings_overview_and_revalidation(self):
        base = "/portal/api/"
        self.assertEqual(self.client.get(base+"account/settings").status_code, 401)
        self.assertEqual(self._login(self.client, "PortalOne", self.pw1).status_code, 200)
        data = self.client.get(base+"account/settings").get_json()
        for key in ("presents", "sessions", "friends", "characters"):
            self.assertEqual(data[key], self.client.get(base+"account/"+key).get_json())
        url = base+"players/me/b50?overview=1"
        first = self.client.get(url)
        self.assertEqual(first.get_json()["player"]["name"], "PortalOne")
        headers = {"If-None-Match": first.headers["ETag"]}
        self.assertEqual(self.client.get(url, headers=headers).status_code, 304)
        self.assertNotEqual(self.app.test_client().get(url, headers=headers).status_code, 304)
        self.assertNotIn("ETag", self.client.get(base+"account/settings").headers)

    def test_persistent_portal_cookie(self):
        import portal.auth as auth
        from contextlib import closing
        path = self.game_db.with_name("sessions.db")
        with closing(auth._open_sessions(path)) as db, patch.object(auth,"_sessions",db):
            data = self._login(self.client,"PortalOne",self.pw1).get_json()
            handle = auth.list_sessions()[0].sid
            self.assertIsNone(auth.get_session(handle))
        with closing(auth._open_sessions(path)) as db, patch.object(auth,"_sessions",db):
            me = self.client.get("/portal/api/me").get_json()
            self.assertTrue(me["authenticated"])
            self.assertEqual(me["csrf"],data["csrf"])
            auth.revoke_listed_session(handle)
            self.assertFalse(self.client.get("/portal/api/me").get_json()["authenticated"])
            expiring = auth.create_session(1,"","")
            with patch("portal.auth.time.time",return_value=expiring.expires_at+1):
                self.assertIsNone(auth.get_session(expiring.sid))

    def test_parallel_render_and_rooms(self):
        import time
        import portal.routes as routes
        from concurrent.futures import ThreadPoolExecutor
        routes._load_renderers(SERVER_ROOT, SERVER_ROOT / "assets")
        def fetch(url):
            return self.app.test_client().get(url).status_code
        def render(*args,**kwargs):
            time.sleep(.12)
            return b"image"
        with ThreadPoolExecutor(6) as pool:
            for target,path in [("b30n_generator.render_b30n2","b50?style=wide"),
                                ("score_card_renderer.render_score_card","score?song_id=fractureray&difficulty=2")]:
                with patch(target,side_effect=render) as fn:
                    url = "/portal/api/players/PortalOne/render/"+path
                    self.assertEqual(list(pool.map(fetch,[url]*6)),[200]*6)
                    self.assertEqual(fn.call_count,1)
            with patch.object(Config,"LINKPLAY_HOST","localhost"),patch.object(Config,"LINKPLAY_TCP_PORT",10901),patch(
                "core.linkplay.RemoteMultiPlayer.get_rooms",return_value={"rooms":[]}) as fn:
                url="/portal/api/linkplay/rooms"
                self.assertEqual(list(pool.map(fetch,[url]*6)),[200]*6)
                self.assertEqual(fn.call_count,1)
                time.sleep(1.05)
                fn.side_effect=TimeoutError
                self.assertEqual(self.client.get(url).get_json()["status"],"offline")
                self.assertEqual(fn.call_count,2)

    def test_scores_recent_and_render_disk_cache(self):
        scores = self.client.get("/portal/api/players/PortalOne/scores?q=fracture&difficulty=2&clear=fr")
        self.assertEqual(scores.status_code, 200)
        sdata = scores.get_json()
        self.assertEqual(sdata["total"], 1)
        self.assertEqual(sdata["items"][0]["song_id"], "fractureray")

        recent = self.client.get("/portal/api/players/PortalOne/recent")
        self.assertEqual(recent.status_code, 200)
        self.assertEqual(len(recent.get_json()["items"]), 1)

        import portal.routes as portal_routes
        portal_routes._load_renderers(SERVER_ROOT, SERVER_ROOT / "assets")

        with patch("b30n_generator.render_b30n2", return_value=b"\xff\xd8\xffFAKEJPG") as mock_b30:
            r1 = self.client.get("/portal/api/players/PortalOne/render/b30?style=wide")
            r2 = self.client.get("/portal/api/players/PortalOne/render/b30?style=wide")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r1.data, b"\xff\xd8\xffFAKEJPG")
            self.assertEqual(mock_b30.call_count, 1)

        import io
        from PIL import Image
        original = io.BytesIO()
        Image.new("RGB", (2000, 1000)).save(original, "JPEG")
        url = "/portal/api/players/PortalOne/render/b50?style=vertical"
        with patch("b30n_generator.render_b30n", return_value=original.getvalue()) as render:
            preview = self.client.get(url + "&preview=1")
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(Image.open(io.BytesIO(preview.data)).width, 1200)
            again = self.client.get(url + "&preview=1", headers={"If-None-Match": preview.headers["ETag"]})
            self.assertEqual(again.status_code, 304)
            self.assertEqual(again.data, b"")
            self.assertEqual(self.client.get(url + "&download=1").data, original.getvalue())
            self.assertEqual(render.call_count, 1)

        with patch("score_card_renderer.render_score_card", return_value=b"\x89PNGFAKE") as mock_card:
            c1 = self.client.get("/portal/api/players/PortalOne/render/score?song_id=fractureray&difficulty=2")
            c2 = self.client.get("/portal/api/players/PortalOne/render/score?song_id=fractureray&difficulty=2")
            self.assertEqual(c1.status_code, 200)
            self.assertEqual(c2.status_code, 200)
            self.assertEqual(c1.data, b"\x89PNGFAKE")
            self.assertEqual(mock_card.call_count, 1)

        # Private player render blocked
        self.assertEqual(
            self.client.get("/portal/api/players/PortalPriv/render/b30").status_code,
            403,
        )

        # Asset path validation
        self.assertEqual(
            self.client.get("/portal/api/assets/jacket/bad.song").status_code,
            400,
        )
