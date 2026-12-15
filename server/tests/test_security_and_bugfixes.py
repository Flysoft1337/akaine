import hashlib
import json
import os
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
if str(SERVER_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT / "tools"))

import api
import b30n_generator
import portal
import web.index
import web.login
from core.api_user import APIUser
from core.config_manager import Config
from core.constant import Constant
from core.error import ArcError, InputError, NoAccess, UserBan
from core.init import DatabaseInit, DeletedDatabaseInit
from core.purchase import Purchase
from core.score import UserPlay
from core.sql import Connect
from core.user import UserOnline
from core.world import BaseWorldPlay
from linkplay_server.udp_class import Room, bi
from linkplay_server.udp_parser import CommandParser
from portal import auth as portal_auth
from server import others
from tools.create_user_cli import create_account
from web import admin_ops


class SecurityAndBugfixTests(unittest.TestCase):
    def setUp(self) -> None:
        orig_cwd = os.getcwd()
        os.chdir(SERVER_ROOT)
        self.addCleanup(os.chdir, orig_cwd)

        portal_auth.clear_all_sessions()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game_db = root / "arcaea_database.db"
        self.deleted_db = root / "arcaea_database_deleted.db"
        self.log_db = root / "arcaea_log.db"
        self.render_cache = root / "portal_cache"
        self.render_cache.mkdir(parents=True, exist_ok=True)

        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()
        DeletedDatabaseInit(str(self.deleted_db)).init()
        with closing(sqlite3.connect(self.log_db)) as conn:
            conn.executescript(
                "CREATE TABLE user_score (user_id INTEGER, song_id TEXT, difficulty INTEGER, "
                "time_played INTEGER, score INTEGER, shiny_perfect_count INTEGER, perfect_count INTEGER, "
                "near_count INTEGER, miss_count INTEGER, health INTEGER, modifier INTEGER, "
                "clear_type INTEGER, rating REAL);"
            )
            conn.commit()

        self.pw1 = "test-only-pw-1"
        self.pw2 = "test-only-pw-2"
        self.p1 = create_account(self.game_db, "FixUser1", self.pw1)
        self.p2 = create_account(self.game_db, "FixUser2", self.pw2)

        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO character (character_id, name, max_level, is_uncapped, "
                "frag1, prog1, overdrive1, frag20, prog20, overdrive20, frag30, prog30, overdrive30, "
                "skill_id, skill_id_uncap, skill_unlock_level, skill_requires_uncap, char_type) "
                "VALUES (0, 'Hikari', 30, 1, 50, 50, 50, 75, 75, 75, 90, 90, 90, 'No_skill', '', 1, 0, 0)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('sayonarahatsukoi', 'Sayonara Hatsukoi', 10, 40, 70, -1, -1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('fractureray', 'Fracture Ray', 40, 75, 113, -1, -1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO item (item_id, type, is_available) VALUES ('test_pack_item', 'pack', 0)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO purchase (purchase_name, price, orig_price, discount_from, discount_to) "
                "VALUES ('test_pack_purchase', 100, 100, -1, -1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO purchase_item (purchase_name, item_id, type, amount) "
                "VALUES ('test_pack_purchase', 'test_pack_item', 'pack', 1)"
            )
            conn.commit()

        self.orig_game = Constant.SQLITE_DATABASE_PATH
        self.orig_del = Constant.SQLITE_DATABASE_DELETED_PATH
        self.orig_log = Constant.SQLITE_LOG_DATABASE_PATH
        self.orig_enable_web = Config.ENABLE_WEB_ADMIN
        self.orig_enable_portal = Config.ENABLE_PLAYER_PORTAL
        self.orig_cache = Config.PORTAL_RENDER_CACHE_DIR
        self.orig_user = Config.USERNAME
        self.orig_pass = Config.PASSWORD
        self.orig_secret = Config.SECRET_KEY
        self.orig_full_char = Config.CHARACTER_FULL_UNLOCK
        self.orig_73 = Config.CLIENT_7_3_ENABLED
        self.orig_api_token = Config.API_TOKEN

        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        Constant.SQLITE_DATABASE_DELETED_PATH = str(self.deleted_db)
        Constant.SQLITE_LOG_DATABASE_PATH = str(self.log_db)
        Config.ENABLE_WEB_ADMIN = True
        Config.ENABLE_LEGACY_WEB_ADMIN = True
        Config.ENABLE_PLAYER_PORTAL = True
        Config.PORTAL_RENDER_CACHE_DIR = str(self.render_cache)
        Config.USERNAME = "admin"
        Config.PASSWORD = "test-only-admin-pw"
        Config.SECRET_KEY = "test-only-admin-secret"
        Config.CHARACTER_FULL_UNLOCK = False
        Config.API_TOKEN = "test-only-api-token"

        def _restore() -> None:
            Constant.SQLITE_DATABASE_PATH = self.orig_game
            Constant.SQLITE_DATABASE_DELETED_PATH = self.orig_del
            Constant.SQLITE_LOG_DATABASE_PATH = self.orig_log
            Config.ENABLE_WEB_ADMIN = self.orig_enable_web
            Config.ENABLE_PLAYER_PORTAL = self.orig_enable_portal
            Config.PORTAL_RENDER_CACHE_DIR = self.orig_cache
            Config.USERNAME = self.orig_user
            Config.PASSWORD = self.orig_pass
            Config.SECRET_KEY = self.orig_secret
            Config.CHARACTER_FULL_UNLOCK = self.orig_full_char
            Config.CLIENT_7_3_ENABLED = self.orig_73
            Config.API_TOKEN = self.orig_api_token
            portal_auth.clear_all_sessions()

        self.addCleanup(_restore)

    def _make_web_client(self):
        game_db_str = str(self.game_db)
        p = patch("web.index.Connect", side_effect=lambda: Connect(game_db_str))
        p.start()
        self.addCleanup(p.stop)

        app = Flask(
            "web_bugfix_test",
            template_folder=str(SERVER_ROOT / "templates"),
            static_folder=str(SERVER_ROOT / "static"),
        )
        app.config["SECRET_KEY"] = Config.SECRET_KEY
        app.register_blueprint(web.login.bp)
        app.register_blueprint(web.index.bp)
        client = app.test_client()
        resp = client.post(
            "/web/login",
            data={"username": Config.USERNAME, "password": Config.PASSWORD},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        return client

    @staticmethod
    def _get_csrf(client) -> str:
        html = client.get("/web/status").get_data(as_text=True)
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        assert m is not None
        return m.group(1)

    def test_api_user_login_rejects_wrong_password_temp_ban_and_rehashes_legacy(self):
        legacy_pw = "test-only-legacy"
        legacy_hash = hashlib.sha256(legacy_pw.encode()).hexdigest()
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET password = ? WHERE user_id = ?",
                (legacy_hash, self.p1["user_id"]),
            )
            conn.execute(
                "UPDATE user SET ban_flag = ? WHERE user_id = ?",
                (f"1:{int(time.time() * 1000) + 600000}", self.p2["user_id"]),
            )
            conn.commit()

        with closing(sqlite3.connect(self.game_db)) as conn:
            c = conn.cursor()
            with self.assertRaises(NoAccess) as ctx:
                APIUser(c).login(name="FixUser1", password="test-only-wrong-pw", ip="127.0.0.1")
            self.assertEqual(ctx.exception.status, 401)
            self.assertEqual(ctx.exception.api_error_code, -201)

            with self.assertRaises(UserBan):
                APIUser(c).login(name="FixUser2", password=self.pw2, ip="127.0.0.1")

            APIUser(c).login(name="FixUser1", password=legacy_pw, ip="127.0.0.1")
            conn.commit()

        with closing(sqlite3.connect(self.game_db)) as conn:
            stored = conn.execute(
                "SELECT password FROM user WHERE user_id = ?", (self.p1["user_id"],)
            ).fetchone()[0]
        self.assertNotEqual(stored, legacy_hash)
        self.assertIn("$", stored)

    def test_world_play_rejects_invalid_multipliers(self):
        with closing(sqlite3.connect(self.game_db)) as conn:
            c = conn.cursor()
            u = UserOnline(c, self.p1["user_id"])
            play = UserPlay(c, u)
            with self.assertRaises(InputError):
                play.set_play_state_for_world(stamina_multiply=-1, fragment_multiply=100)
            with self.assertRaises(InputError):
                play.set_play_state_for_world(stamina_multiply=1, fragment_multiply=999)

    def test_purchase_buy_rollback_and_select_items_is_available(self):
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute("UPDATE user SET ticket = 500 WHERE user_id = ?", (self.p1["user_id"],))
            conn.commit()

        with closing(sqlite3.connect(self.game_db)) as conn:
            c = conn.cursor()
            u = UserOnline(c, self.p1["user_id"])
            p = Purchase(c, u).select("test_pack_purchase")
            self.assertEqual(len(p.items), 1)
            self.assertFalse(p.items[0].is_available)

            with patch.object(p.items[0], "user_claim_item", side_effect=ArcError("claim fail")):
                with self.assertRaises(ArcError):
                    p.buy()

        with closing(sqlite3.connect(self.game_db)) as conn:
            ticket = conn.execute(
                "SELECT ticket FROM user WHERE user_id = ?", (self.p1["user_id"],)
            ).fetchone()[0]
        self.assertEqual(ticket, 500)

    def test_toggle_invasion_and_health_skills_none_safe(self):
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute("UPDATE user SET insight_state = 0 WHERE user_id = ?", (self.p1["user_id"],))
            conn.commit()

        with closing(sqlite3.connect(self.game_db)) as conn:
            c = conn.cursor()
            u = UserOnline(c, self.p1["user_id"])
            u.toggle_invasion()
            self.assertEqual(u.insight_state, 3)

            play = UserPlay(c, u)
            play.skill_cytusii_flag = "12121"
            play.highest_health = None
            play.lowest_health = None
            wp = BaseWorldPlay(c, u, play)
            wp.prog_skill_increase = 0
            wp.over_skill_increase = 0
            wp._skill_ilith_ivy()
            wp._skill_hikari_vanessa()
            self.assertEqual(wp.prog_skill_increase, 0)
            self.assertEqual(wp.over_skill_increase, 0)

    def test_compose_aggregate_malformed_calls_returns_structured_error(self):
        app = Flask("agg_test")
        app.register_blueprint(others.bp)
        client = app.test_client()

        r1 = client.get("/compose/aggregate")
        self.assertEqual(r1.status_code, 200)
        self.assertFalse(r1.get_json()["success"])

        r2 = client.get("/compose/aggregate?calls=not-json")
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.get_json()["success"])

        r3 = client.get('/compose/aggregate?calls={"bad":1}')
        self.assertEqual(r3.status_code, 200)
        self.assertFalse(r3.get_json()["success"])

    def test_api_users_get_without_app_version_under_7_3(self):
        Config.CLIENT_7_3_ENABLED = True
        game_db_str = str(self.game_db)
        p1 = patch("api.api_auth.Connect", side_effect=lambda: Connect(game_db_str))
        p2 = patch("api.users.Connect", side_effect=lambda: Connect(game_db_str))
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

        app = Flask("api_users_test")
        app.register_blueprint(api.bp, url_prefix="/api/v1")
        client = app.test_client()
        resp = client.get(
            f"/api/v1/users/{self.p1['user_id']}",
            headers={"Token": Config.API_TOKEN},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["code"], 0)
        self.assertEqual(data["data"]["user_id"], self.p1["user_id"])

        # PUT /api/v1/users/<id> with password revokes active portal.auth session
        portal_app = Flask("portal_api_put_test")
        portal_app.register_blueprint(
            portal.create_blueprint(
                game_db_path=self.game_db,
                asset_root=SERVER_ROOT / "assets",
                cache_dir=self.render_cache,
            )
        )
        p_client = portal_app.test_client()
        login_r = p_client.post(
            "/portal/api/auth/login",
            json={"username": "FixUser1", "password": self.pw1},
        )
        self.assertEqual(login_r.status_code, 200)
        self.assertTrue(p_client.get("/portal/api/me").get_json()["authenticated"])

        put_r = client.put(
            f"/api/v1/users/{self.p1['user_id']}",
            headers={"Token": Config.API_TOKEN},
            json={"password": "test-only-new-pw"},
        )
        self.assertEqual(put_r.status_code, 200)
        self.assertFalse(p_client.get("/portal/api/me").get_json()["authenticated"])

    def test_linkplay_command_23_rejects_out_of_bounds_vote(self):
        room = Room()
        room.players[0].player_id = 1001
        room.players[1].player_id = 1002
        room.state = 2
        parser = CommandParser(room, 0)
        # 13108 * 5 = 65540 >= 0x10000
        parser.command = bytes(24) + (13108).to_bytes(2, "little") + bytes(6)
        res = parser.command_23()
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0], parser.s.command_0d(5))

    def test_web_admin_bugfixes_audit_song_profile_character_and_session_revoke(self):
        client = self._make_web_client()
        csrf = self._get_csrf(client)

        # 1. Audit log records 'admin' (not web_sid JSON) and ignores spoofed X-Forwarded-For
        resp = client.post(
            "/web/changesong/editsong",
            data={
                "csrf_token": csrf,
                "sid": "sayonarahatsukoi",
                "name_en": "Sayonara Hatsukoi",
                "rating_pst": "10",
                "rating_prs": "40",
                "rating_ftr": "70",
                "rating_byd": "9.5",
                "rating_etr": "-1",
            },
            headers={"X-Forwarded-For": "1.2.3.4"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)

        with closing(sqlite3.connect(self.game_db)) as conn:
            rating_byn = conn.execute(
                "SELECT rating_byn FROM chart WHERE song_id = 'sayonarahatsukoi'"
            ).fetchone()[0]
        self.assertEqual(rating_byn, 95)

        with closing(sqlite3.connect(self.log_db)) as conn:
            row = conn.execute(
                "SELECT admin_user, ip FROM admin_audit_log ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "admin")
        self.assertNotIn("web_sid", row[0])
        self.assertNotEqual(row[1], "1.2.3.4")

        # 2. Portal session issued, then revoked on password change / kick
        portal_app = Flask("portal_revoke_test")
        portal_app.register_blueprint(
            portal.create_blueprint(
                game_db_path=self.game_db,
                asset_root=SERVER_ROOT / "assets",
                cache_dir=self.render_cache,
            )
        )
        p_client = portal_app.test_client()
        login_r = p_client.post(
            "/portal/api/auth/login",
            json={"username": "FixUser1", "password": self.pw1},
        )
        self.assertEqual(login_r.status_code, 200)
        self.assertTrue(p_client.get("/portal/api/me").get_json()["authenticated"])

        resp_profile = client.post(
            f"/web/player/{self.p1['user_id']}/profile",
            data={
                "csrf_token": csrf,
                "name": "FixUser1",
                "rating_ptt": "12.34",
                "user_code": self.p1["user_code"],
                "ticket": "0",
                "insight_state": "6",
                "hide_global_rank": "1",
            },
            follow_redirects=False,
        )
        self.assertEqual(resp_profile.status_code, 302)

        with closing(sqlite3.connect(self.game_db)) as conn:
            ins = conn.execute(
                "SELECT insight_state FROM user WHERE user_id = ?",
                (self.p1["user_id"],),
            ).fetchone()[0]
            kv = conn.execute(
                "SELECT value FROM user_kvdata WHERE user_id = ? AND class = 'setting' AND key = 'hide_global_rank'",
                (self.p1["user_id"],),
            ).fetchone()
        self.assertEqual(ins, 6)
        self.assertIsNotNone(kv)
        self.assertEqual(kv[0], "1")

        # Kick revokes portal session
        client.post(
            f"/web/player/{self.p1['user_id']}/kick",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        self.assertFalse(p_client.get("/portal/api/me").get_json()["authenticated"])

        # 3. set_single_user_character respects CHARACTER_FULL_UNLOCK = False
        with closing(sqlite3.connect(self.game_db)) as conn:
            c = conn.cursor()
            c.execute(
                "INSERT OR REPLACE INTO user_char (user_id, character_id, level, exp, is_uncapped, is_uncapped_override) "
                "VALUES (?, 0, 20, 0, 0, 0)",
                (self.p1["user_id"],),
            )
            c.execute(
                "INSERT OR REPLACE INTO user_char_full (user_id, character_id, level, exp, is_uncapped, is_uncapped_override) "
                "VALUES (?, 0, 30, 0, 1, 0)",
                (self.p1["user_id"],),
            )
            c.execute(
                "UPDATE user SET character_id = 0, is_char_uncapped = 0, is_char_uncapped_override = 0 WHERE user_id = ?",
                (self.p1["user_id"],),
            )
            admin_ops.set_single_user_character(
                c, self.p1["user_id"], 0, level=25, is_uncapped=1, is_uncapped_override=1
            )
            row_u = c.execute(
                "SELECT is_char_uncapped, is_char_uncapped_override FROM user WHERE user_id = ?",
                (self.p1["user_id"],),
            ).fetchone()
            conn.commit()
        self.assertEqual(tuple(row_u), (1, 1))

    def test_portal_and_b30_edge_cases(self):
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET character_id = 0, is_char_uncapped = 1, is_char_uncapped_override = 1, "
                "is_profile_public = 1, is_hide_rating = 1, rating_ptt = 1250 WHERE user_id = ?",
                (self.p1["user_id"],),
            )
            conn.commit()

        portal_app = Flask("portal_edge_test")
        portal_app.register_blueprint(
            portal.create_blueprint(
                game_db_path=self.game_db,
                asset_root=SERVER_ROOT / "assets",
                cache_dir=self.render_cache,
            )
        )
        p_client = portal_app.test_client()

        prof = p_client.get(f"/portal/api/players/{self.p1['user_code']}/summary").get_json()
        self.assertFalse(prof["player"]["is_char_uncapped"])
        self.assertTrue(prof["player"]["is_hide_rating"])
        self.assertIsNone(prof["player"]["b50_avg"])
        self.assertIsNone(prof["player"]["b10_avg"])

        # Unhide rating and verify recent30 cannot affect B10
        now_ms = int(time.time() * 1000)
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET is_hide_rating = 0 WHERE user_id = ?",
                (self.p1["user_id"],),
            )
            conn.execute(
                "INSERT INTO recent30 (user_id, r_index, time_played, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, health, modifier, clear_type, rating) "
                "VALUES (?, 0, ?, 'fractureray', 2, 9950000, 900, 1200, 5, 2, 100, 0, 2, 12.8)",
                (self.p1["user_id"], now_ms - 1000),
            )
            conn.execute(
                "INSERT INTO recent30 (user_id, r_index, time_played, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, health, modifier, clear_type, rating) "
                "VALUES (?, 1, ?, 'fractureray', 2, 9900000, 800, 1200, 10, 5, 100, 0, 2, 12.0)",
                (self.p1["user_id"], now_ms - 2000),
            )
            conn.execute(
                "INSERT INTO recent30 (user_id, r_index, time_played, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, health, modifier, clear_type, rating) "
                "VALUES (?, 2, ?, 'sayonarahatsukoi', 2, 10000000, 500, 600, 0, 0, 100, 0, 3, 9.0)",
                (self.p1["user_id"], now_ms - 3000),
            )
            conn.commit()

        b30_res = p_client.get(f"/portal/api/players/{self.p1['user_code']}/b30").get_json()
        # Recent scores alone do not populate the best list.
        self.assertIsNone(b30_res["b50_avg"])
        self.assertIsNone(b30_res["b10_avg"])

        # show_hidden_ptt flag in _query_b30n_data when is_hide_rating = 1
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET is_hide_rating = 1 WHERE user_id = ?",
                (self.p1["user_id"],),
            )
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, time_played, best_clear_type, clear_type, rating, score_v2) "
                "VALUES (?, 'fractureray', 2, 9950000, 900, 1200, 5, 2, ?, 2, 2, 12.8, 0)",
                (self.p1["user_id"], now_ms - 1000),
            )
            conn.commit()
        hidden_data = b30n_generator._query_b30n_data(self.game_db, self.p1["user_id"], show_hidden_ptt=False)
        self.assertTrue(hidden_data["hide_ptt"])
        self.assertFalse(hidden_data["is_uncapped"])

        self_data = b30n_generator._query_b30n_data(self.game_db, self.p1["user_id"], show_hidden_ptt=True)
        self.assertFalse(self_data["hide_ptt"])
        self.assertEqual(self_data["raw_ptt"], 1250)
        self.assertAlmostEqual(self_data["b10_avg"], 1.28, places=3)
        self.assertAlmostEqual(self_data["b50_avg"], 12.8 / 50)
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute("UPDATE user SET is_hide_rating=0 WHERE user_id=?", (self.p1["user_id"],))
            conn.executemany(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, time_played, best_clear_type, clear_type, rating, score_v2) "
                "VALUES (?, ?, 2, 9900000, 900, 1200, 5, 2, ?, 2, 2, ?, 0)",
                [(self.p1["user_id"], f"chart{i}", now_ms, 10 - i / 10) for i in range(50)],
            )
            conn.commit()
        result = p_client.get(f"/portal/api/players/{self.p1['user_code']}/b50").get_json()
        self.assertEqual(len(result["items"]), 50)
        ratings = [12.8] + [10 - i / 10 for i in range(49)]
        self.assertAlmostEqual(result["b50_avg"], sum(ratings) / 50)
        self.assertAlmostEqual(result["b10_avg"], sum(ratings[:10]) / 10)
        data = b30n_generator._query_b30n_data(self.game_db, self.p1["user_id"])
        self.assertEqual(len(data["entries"]), 50)
        self.assertAlmostEqual(data["theory_max"], (sum(ratings) + sum(ratings[:10])) / 60)


if __name__ == "__main__":
    unittest.main()
