import re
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

import portal.auth as portal_auth
import web.index
import web.login
from core.config_manager import Config
from core.constant import Constant
from core.init import DatabaseInit
from core.sql import Connect
from tools.create_user_cli import create_account


class WebAdminV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        portal_auth.clear_all_sessions()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game_db = root / "arcaea_database.db"
        self.log_db = root / "arcaea_log.db"
        self.render_cache = root / "portal_cache"
        self.render_cache.mkdir(parents=True, exist_ok=True)
        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()
        with closing(sqlite3.connect(self.log_db)) as conn:
            conn.executescript(
                "CREATE TABLE user_score (user_id INTEGER, song_id TEXT, difficulty INTEGER, "
                "time_played INTEGER, score INTEGER, shiny_perfect_count INTEGER, perfect_count INTEGER, "
                "near_count INTEGER, miss_count INTEGER, health INTEGER, modifier INTEGER, "
                "clear_type INTEGER, rating REAL);"
            )
            conn.commit()

        self.p1 = create_account(self.game_db, "DashAlpha", "test-only-pw-1")
        self.p2 = create_account(self.game_db, "DashBeta", "test-only-pw-2")
        self.p3 = create_account(self.game_db, "DashGamma", "test-only-pw-3")

        now_ms = int(time.time() * 1000)
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET rating_ptt = 1265, is_profile_public = 1, is_hide_rating = 0 WHERE user_id = ?",
                (self.p1["user_id"],),
            )
            conn.execute(
                "UPDATE user SET rating_ptt = 1120, is_profile_public = 0, is_hide_rating = 1, ban_flag = ? WHERE user_id = ?",
                (f"1:{now_ms - 10000}", self.p2["user_id"]),
            )
            conn.execute(
                "UPDATE user SET rating_ptt = 1005, ban_flag = ? WHERE user_id = ?",
                (f"1:{now_ms + 86400000}", self.p3["user_id"]),
            )
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('sayonarahatsukoi', 'Sayonara Hatsukoi', 10, 40, 70, -1, -1)"
            )
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, rating, clear_type, best_clear_type) "
                "VALUES (?, 'sayonarahatsukoi', 2, 9950000, 12.0, 3, 3)",
                (self.p1["user_id"],),
            )
            conn.commit()

        self.orig_game = Constant.SQLITE_DATABASE_PATH
        self.orig_log = Constant.SQLITE_LOG_DATABASE_PATH
        self.orig_enable = Config.ENABLE_WEB_ADMIN
        self.orig_portal = Config.ENABLE_PLAYER_PORTAL
        self.orig_cache = Config.PORTAL_RENDER_CACHE_DIR
        self.orig_user = Config.USERNAME
        self.orig_pass = Config.PASSWORD
        self.orig_secret = Config.SECRET_KEY

        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        Constant.SQLITE_LOG_DATABASE_PATH = str(self.log_db)
        Config.ENABLE_WEB_ADMIN = True
        Config.ENABLE_LEGACY_WEB_ADMIN = True
        Config.ENABLE_PLAYER_PORTAL = True
        Config.PORTAL_RENDER_CACHE_DIR = str(self.render_cache)
        Config.USERNAME = "admin"
        Config.PASSWORD = "test-only-admin-pw"
        Config.SECRET_KEY = "test-only-admin-secret"

        def _restore():
            Constant.SQLITE_DATABASE_PATH = self.orig_game
            Constant.SQLITE_LOG_DATABASE_PATH = self.orig_log
            Config.ENABLE_WEB_ADMIN = self.orig_enable
            Config.ENABLE_PLAYER_PORTAL = self.orig_portal
            Config.PORTAL_RENDER_CACHE_DIR = self.orig_cache
            Config.USERNAME = self.orig_user
            Config.PASSWORD = self.orig_pass
            Config.SECRET_KEY = self.orig_secret
            portal_auth.clear_all_sessions()

        self.addCleanup(_restore)

        game_db_str = str(self.game_db)
        connect_patch = patch("web.index.Connect", side_effect=lambda: Connect(game_db_str))
        connect_patch.start()
        self.addCleanup(connect_patch.stop)

        self.app = Flask(
            "web_admin_v2_test",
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
        html = self.client.get("/web/status").get_data(as_text=True)
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        self.assertIsNotNone(m)
        return m.group(1)

    def test_dashboard_quick_jump_and_filters(self):
        dash = self.client.get("/web/")
        self.assertEqual(dash.status_code, 200)
        html = dash.get_data(as_text=True)
        self.assertIn("运营总览", html)
        self.assertIn("DashAlpha", html)

        # Quick-jump exact match -> player detail
        rj = self.client.get(f"/web/quick-jump?q={self.p1['user_code']}", follow_redirects=False)
        self.assertEqual(rj.status_code, 302)
        self.assertIn(f"/web/player/{self.p1['user_id']}", rj.headers["Location"])

        # Quick-jump ambiguous -> allplayer?q=Dash
        ra = self.client.get("/web/quick-jump?q=Dash", follow_redirects=False)
        self.assertEqual(ra.status_code, 302)
        self.assertIn("/web/allplayer?q=Dash", ra.headers["Location"])

        # allplayer filters
        f_priv = self.client.get("/web/allplayer?status=private").get_data(as_text=True)
        self.assertIn("DashBeta", f_priv)
        self.assertNotIn("DashAlpha", f_priv)

        f_ban = self.client.get("/web/allplayer?status=banned").get_data(as_text=True)
        self.assertIn("DashGamma", f_ban)
        self.assertNotIn("DashAlpha", f_ban)

    def test_leaderboard_and_song_edit_prefill(self):
        lb = self.client.get("/web/leaderboard?hidden=0&banned=0").get_data(as_text=True)
        self.assertIn("DashAlpha", lb)
        self.assertNotIn("DashBeta", lb)
        self.assertNotIn("DashGamma", lb)

        songs_html = self.client.get("/web/allsong").get_data(as_text=True)
        self.assertIn("/web/changesong?sid=sayonarahatsukoi", songs_html)

        edit_html = self.client.get("/web/changesong?sid=sayonarahatsukoi").get_data(as_text=True)
        self.assertIn("Sayonara Hatsukoi", edit_html)

    def test_portal_ops_maintenance_and_audit_log(self):
        csrf = self._get_csrf()
        s1 = portal_auth.create_session(self.p1["user_id"], "127.0.0.1", "TestBrowser")
        s2 = portal_auth.create_session(self.p2["user_id"], "127.0.0.2", "TestBrowser2")
        (self.render_cache / "sample1.jpg").write_bytes(b"jpgdata")
        (self.render_cache / "sample2.png").write_bytes(b"pngdata")

        ops = self.client.get("/web/portal-ops").get_data(as_text=True)
        self.assertIn("DashAlpha", ops)
        self.assertIn("DashBeta", ops)

        # Kick single portal session
        r_kick = self.client.post(
            "/web/portal-ops/kick",
            data={"csrf_token": csrf, "sid": s1.sid},
            follow_redirects=True,
        )
        self.assertIn("已踢出该门户网页会话", r_kick.get_data(as_text=True))
        self.assertIsNone(portal_auth.get_session(s1.sid))
        self.assertIsNotNone(portal_auth.get_session(s2.sid))

        # Clear cache
        r_cache = self.client.post(
            "/web/portal-ops/clear-cache",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertIn("已清理 2 张门户渲染缓存图片", r_cache.get_data(as_text=True))
        self.assertEqual(list(self.render_cache.iterdir()), [])

        # Kick all portal sessions
        r_all = self.client.post(
            "/web/portal-ops/kick-all",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertIn("已清空所有玩家门户网页会话", r_all.get_data(as_text=True))
        self.assertEqual(portal_auth.list_sessions(), [])

        # Clean expired bans (clears p2 expired, keeps p3 active)
        r_clean = self.client.post(
            "/web/status/clean-expired-bans",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertIn("已清理 1 个过期临时封禁标记", r_clean.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            b2 = conn.execute("SELECT ban_flag FROM user WHERE user_id = ?", (self.p2["user_id"],)).fetchone()[0]
            b3 = conn.execute("SELECT ban_flag FROM user WHERE user_id = ?", (self.p3["user_id"],)).fetchone()[0]
            self.assertIsNone(b2)
            self.assertIsNotNone(b3)

        # Repair entitlements
        r_rep = self.client.post(
            "/web/status/repair-entitlements",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertIn("已检查 3 名玩家", r_rep.get_data(as_text=True))

        # Password reset should be audited with redacted pwd
        self.client.post(
            f"/web/player/{self.p1['user_id']}/password",
            data={"csrf_token": csrf, "pwd": "test-only-new-pw", "pwd2": "test-only-new-pw"},
            follow_redirects=False,
        )
        audit_html = self.client.get("/web/audit").get_data(as_text=True)
        self.assertIn("/web/portal-ops/clear-cache", audit_html)
        self.assertIn("pwd=***", audit_html)
        self.assertNotIn("test-only-new-pw", audit_html)


if __name__ == "__main__":
    unittest.main()
