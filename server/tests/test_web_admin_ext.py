import gzip
import hashlib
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
from core.sql import Connect
from tools.create_user_cli import create_account


class WebAdminExtTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game_db = root / "arcaea_database.db"
        self.log_db = root / "arcaea_log.db"
        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()
        with closing(sqlite3.connect(self.log_db)) as conn:
            conn.executescript(
                "CREATE TABLE user_score (user_id INTEGER, song_id TEXT, difficulty INTEGER, "
                "time_played INTEGER, score INTEGER, shiny_perfect_count INTEGER, perfect_count INTEGER, "
                "near_count INTEGER, miss_count INTEGER, health INTEGER, modifier INTEGER, "
                "clear_type INTEGER, rating REAL);"
            )
            conn.commit()

        self.p1 = create_account(self.game_db, "AdminTestOne", "Str0ngPass!1")
        self.p2 = create_account(self.game_db, "AdminTestTwo", "Str0ngPass!2")

        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, rating, clear_type, best_clear_type) "
                "VALUES (?, 'sayonarahatsukoi', 2, 9950000, 12.0, 2, 2)",
                (self.p1["user_id"],),
            )
            conn.execute(
                "INSERT INTO login (access_token, user_id, login_time, login_ip, login_device) "
                "VALUES ('tok1', ?, 1000, '127.0.0.1', 'dev1')",
                (self.p1["user_id"],),
            )
            conn.execute(
                "INSERT OR IGNORE INTO item (item_id, type, is_available) VALUES ('core_generic', 'core', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO item (item_id, type, is_available) VALUES ('test_pack', 'pack', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO character (character_id, name, max_level, is_uncapped) VALUES (0, 'Hikari', 30, 1)"
            )
            conn.commit()

        self.orig_game = Constant.SQLITE_DATABASE_PATH
        self.orig_log = Constant.SQLITE_LOG_DATABASE_PATH
        self.orig_enable = Config.ENABLE_WEB_ADMIN
        self.orig_user = Config.USERNAME
        self.orig_pass = Config.PASSWORD
        self.orig_secret = Config.SECRET_KEY

        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        Constant.SQLITE_LOG_DATABASE_PATH = str(self.log_db)
        Config.ENABLE_WEB_ADMIN = True
        Config.USERNAME = "admin"
        Config.PASSWORD = "Adm1nTestPass!"
        Config.SECRET_KEY = "unit-test-secret-ext"

        def _restore():
            Constant.SQLITE_DATABASE_PATH = self.orig_game
            Constant.SQLITE_LOG_DATABASE_PATH = self.orig_log
            Config.ENABLE_WEB_ADMIN = self.orig_enable
            Config.USERNAME = self.orig_user
            Config.PASSWORD = self.orig_pass
            Config.SECRET_KEY = self.orig_secret

        self.addCleanup(_restore)

        game_db_str = str(self.game_db)
        connect_patch = patch("web.index.Connect", side_effect=lambda: Connect(game_db_str))
        connect_patch.start()
        self.addCleanup(connect_patch.stop)

        self.app = Flask(
            "web_admin_ext_test",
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
        html = self.client.get("/web/changeuser").get_data(as_text=True)
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        self.assertIsNotNone(m)
        return m.group(1)

    def test_stamina_privacy_recalc_kick_and_delete(self) -> None:
        csrf = self._get_csrf()

        r1 = self.client.post(
            "/web/changeuser/edituser",
            data={
                "csrf_token": csrf,
                "name": "AdminTestOne",
                "user_code": "",
                "stamina": "24",
                "is_hide_rating": "1",
                "is_profile_public": "0",
            },
            follow_redirects=True,
        )
        self.assertIn("用户信息修改成功", r1.get_data(as_text=True))

        with closing(sqlite3.connect(self.game_db)) as conn:
            row = conn.execute(
                "SELECT stamina, is_hide_rating, is_profile_public FROM user WHERE user_id = ?",
                (self.p1["user_id"],),
            ).fetchone()
            self.assertEqual(row, (24, 1, 0))

        # Check allplayer renders tags and quick links
        all_html = self.client.get("/web/allplayer").get_data(as_text=True)
        self.assertIn("隐藏PTT", all_html)
        self.assertIn("私密档案", all_html)
        self.assertIn("/web/useritems?", all_html)

        # Recalc single PTT
        r_ptt = self.client.post(
            "/web/changeuser/recalcptt",
            data={"csrf_token": csrf, "name": "AdminTestOne", "user_code": ""},
            follow_redirects=True,
        )
        self.assertIn("已重算 Potential", r_ptt.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            ptt = conn.execute("SELECT rating_ptt FROM user WHERE user_id = ?", (self.p1["user_id"],)).fetchone()[0]
            self.assertGreater(ptt, 0)

        # Kick sessions
        r_kick = self.client.post(
            "/web/changeuser/kick",
            data={"csrf_token": csrf, "name": "AdminTestOne", "user_code": ""},
            follow_redirects=True,
        )
        self.assertIn("已清除登录状态", r_kick.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM login WHERE user_id = ?", (self.p1["user_id"],)).fetchone()[0]
            self.assertEqual(cnt, 0)

        # Delete second account
        r_del = self.client.post(
            "/web/banuser/deleteuser",
            data={"csrf_token": csrf, "name": "AdminTestTwo", "user_code": ""},
            follow_redirects=True,
        )
        self.assertIn("已永久删除玩家账号", r_del.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            exists = conn.execute("SELECT COUNT(*) FROM user WHERE user_id = ?", (self.p2["user_id"],)).fetchone()[0]
            self.assertEqual(exists, 0)

    def test_user_items_chars_and_unlock_all(self) -> None:
        csrf = self._get_csrf()
        self.assertEqual(self.client.get("/web/useritems").status_code, 200)

        r_grant = self.client.post(
            "/web/useritems/grant",
            data={
                "csrf_token": csrf,
                "name": "AdminTestOne",
                "user_code": "",
                "item_type": "core",
                "item_id": "core_generic",
                "mode": "add",
                "amount": "15",
            },
            follow_redirects=True,
        )
        self.assertIn("当前数量 15", r_grant.get_data(as_text=True))

        r_chars = self.client.post(
            "/web/useritems/chars",
            data={
                "csrf_token": csrf,
                "name": "AdminTestOne",
                "user_code": "",
                "action": "unlock_all_max",
            },
            follow_redirects=True,
        )
        self.assertIn("满级觉醒", r_chars.get_data(as_text=True))

        r_single_char = self.client.post(
            "/web/useritems/chars",
            data={
                "csrf_token": csrf,
                "name": "AdminTestOne",
                "user_code": "",
                "action": "single",
                "character_id": "0",
                "char_level": "25",
                "is_uncapped": "1",
            },
            follow_redirects=True,
        )
        self.assertIn("已更新搭档 #0", r_single_char.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            row = conn.execute(
                "SELECT level, exp, is_uncapped FROM user_char WHERE user_id = ? AND character_id = 0",
                (self.p1["user_id"],),
            ).fetchone()
            self.assertEqual(row, (25, float(Constant.LEVEL_STEPS[25]), 1))

        r_unlock = self.client.post(
            "/web/useritems/unlockall",
            data={"csrf_token": csrf, "name": "AdminTestOne", "user_code": ""},
            follow_redirects=True,
        )
        self.assertIn("已解锁全部曲包", r_unlock.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            has_pack = conn.execute(
                "SELECT amount FROM user_item WHERE user_id = ? AND item_id = 'test_pack' AND type = 'pack'",
                (self.p1["user_id"],),
            ).fetchone()
            self.assertEqual(has_pack[0], 1)

    def test_api_keys_and_system_status_backup(self) -> None:
        csrf = self._get_csrf()

        # API Key create -> view once -> revoke
        r_create = self.client.post(
            "/web/apikeys/create",
            data={"csrf_token": csrf, "scope": "admin", "label": "qq-test"},
            follow_redirects=True,
        )
        html = r_create.get_data(as_text=True)
        m = re.search(r"<code>(ak_[A-Za-z0-9_-]+)</code>", html)
        self.assertIsNotNone(m)
        raw_token = m.group(1)
        expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

        # Refreshing /web/apikeys no longer shows plaintext
        html2 = self.client.get("/web/apikeys").get_data(as_text=True)
        self.assertNotIn(raw_token, html2)
        self.assertIn(expected_hash[:12], html2)

        r_revoke = self.client.post(
            "/web/apikeys/revoke",
            data={"csrf_token": csrf, "key_hash": expected_hash},
            follow_redirects=True,
        )
        self.assertIn("已吊销该 API Key", r_revoke.get_data(as_text=True))

        # Status page, backup, download .db.gz, recalc all
        r_status = self.client.get("/web/status")
        self.assertEqual(r_status.status_code, 200)
        self.assertIn("arcaea_database.db", r_status.get_data(as_text=True))

        r_bak = self.client.post(
            "/web/status/backup",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertIn("热备份完成", r_bak.get_data(as_text=True))

        r_dl = self.client.get("/web/status/download/game")
        self.assertEqual(r_dl.status_code, 200)
        raw_db = gzip.decompress(r_dl.data)
        self.assertTrue(raw_db.startswith(b"SQLite format 3\x00"))

        r_all_ptt = self.client.post(
            "/web/status/recalcptt-all",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertIn("已重算全部", r_all_ptt.get_data(as_text=True))

    def test_player_detail_playlog_linkplay_unban_editsong_and_char_clamp(self) -> None:
        csrf = self._get_csrf()

        # 1. Player detail + friend add/remove + clear world lock
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET ban_flag = '1:9999999999999', world_mode_locked_end_ts = 9999999999999 WHERE user_id = ?",
                (self.p1["user_id"],),
            )
            conn.execute(
                "INSERT OR IGNORE INTO character (character_id, name, max_level, is_uncapped) VALUES (99, 'NoAwaken', 20, 0)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('test_song', 'Old Name', 10, 40, 80, -1, -1)"
            )
            conn.commit()

        r_detail = self.client.get(f"/web/player/{self.p1['user_id']}")
        self.assertEqual(r_detail.status_code, 200)
        self.assertIn("AdminTestOne", r_detail.get_data(as_text=True))

        r_fadd = self.client.post(
            f"/web/player/{self.p1['user_id']}/friend/add",
            data={"csrf_token": csrf, "target": self.p2["user_code"], "mutual": "1"},
            follow_redirects=True,
        )
        self.assertIn("添加好友成功", r_fadd.get_data(as_text=True))

        r_frem = self.client.post(
            f"/web/player/{self.p1['user_id']}/friend/remove",
            data={"csrf_token": csrf, "target_user_id": str(self.p2["user_id"])},
            follow_redirects=True,
        )
        self.assertIn("已移除好友", r_frem.get_data(as_text=True))

        r_wunlock = self.client.post(
            f"/web/player/{self.p1['user_id']}/unlock-world",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertIn("已解除世界模式锁定", r_wunlock.get_data(as_text=True))

        # 2. Unban temp ban_flag
        r_unban = self.client.post(
            "/web/banuser/unban",
            data={"csrf_token": csrf, "name": "AdminTestOne", "user_code": ""},
            follow_redirects=True,
        )
        self.assertIn("已清除临时封禁标记", r_unban.get_data(as_text=True))

        # 3. Play log & Link Play monitor & updateusersave without save (no 500)
        r_log = self.client.get(f"/web/playlog?user_code={self.p1['user_code']}")
        self.assertEqual(r_log.status_code, 200)

        r_lp = self.client.get("/web/linkplay")
        self.assertEqual(r_lp.status_code, 200)

        with patch("core.operation.Connect", side_effect=lambda: Connect(str(self.game_db))):
            r_save = self.client.post(
                "/web/updateusersave",
                data={"csrf_token": csrf, "name": "AdminTestOne", "user_code": ""},
                follow_redirects=True,
            )
        self.assertEqual(r_save.status_code, 200)
        self.assertIn("暂无云存档", r_save.get_data(as_text=True))

        # 4. Edit existing song in place
        r_esong = self.client.post(
            "/web/changesong/editsong",
            data={"csrf_token": csrf, "sid": "test_song", "name_en": "New Name", "rating_ftr": "9.5"},
            follow_redirects=True,
        )
        self.assertIn("歌曲修改成功", r_esong.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            row = conn.execute("SELECT name, rating_ftr FROM chart WHERE song_id = 'test_song'").fetchone()
            self.assertEqual(row, ("New Name", 95))

        # 5. Partner level clamping for non-awakening partner (max_level=20)
        r_char = self.client.post(
            "/web/useritems/chars",
            data={
                "csrf_token": csrf,
                "action": "single",
                "name": "AdminTestOne",
                "user_code": "",
                "character_id": "99",
                "char_level": "30",
                "is_uncapped": "1",
            },
            follow_redirects=True,
        )
        self.assertIn("已更新搭档", r_char.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            row = conn.execute(
                "SELECT level, is_uncapped FROM user_char WHERE user_id = ? AND character_id = 99",
                (self.p1["user_id"],),
            ).fetchone()
            self.assertEqual(row, (20, 0))

    def test_player_detail_inline_editing_all_sections(self) -> None:
        csrf = self._get_csrf()
        uid = self.p1["user_id"]

        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('sayonarahatsukoi', 'Sayonara Hatsukoi', 10, 40, 70, -1, -1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO present (present_id, expire_ts, description) "
                "VALUES ('test_pres_1', 9999999999999, 'Test Present')"
            )
            conn.execute(
                "INSERT OR IGNORE INTO role (role_id, caption) VALUES ('system', 'System')"
            )
            conn.commit()

        # 1. Core profile inline edit
        r_prof = self.client.post(
            f"/web/player/{uid}/profile",
            data={
                "csrf_token": csrf,
                "name": "EditedName1",
                "user_code": "111222333",
                "email": "edited@example.com",
                "rating_ptt": "12.345",
                "ticket": "888",
                "stamina": "18",
                "character_id": "0",
                "favorite_character": "0",
                "is_skill_sealed": "1",
                "is_hide_rating": "1",
                "is_profile_public": "0",
                "hide_global_rank": "1",
                "current_map": "byd_inkarusi",
                "prog_boost": "300",
                "beyond_boost_gauge": "150.5",
                "kanae_stored_prog": "12.5",
                "insight_state": "2",
                "custom_banner": "banner_x",
                "role_id": "system",
            },
            follow_redirects=True,
        )
        self.assertIn("玩家资料已更新", r_prof.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            row = conn.execute(
                "SELECT name, user_code, email, rating_ptt, ticket, stamina, is_skill_sealed, "
                "is_hide_rating, is_profile_public, current_map, prog_boost, beyond_boost_gauge, "
                "kanae_stored_prog, insight_state, custom_banner FROM user WHERE user_id = ?",
                (uid,),
            ).fetchone()
            self.assertEqual(
                row,
                ("EditedName1", "111222333", "edited@example.com", 1234.5, 888, 18, 1, 1, 0,
                 "byd_inkarusi", 300, 150.5, 12.5, 2, "banner_x"),
            )
            kv = conn.execute(
                "SELECT value FROM user_kvdata WHERE user_id = ? AND key = 'hide_global_rank'",
                (uid,),
            ).fetchone()[0]
            self.assertEqual(kv, "1")
            role = conn.execute("SELECT role_id FROM user_role WHERE user_id = ?", (uid,)).fetchone()[0]
            self.assertEqual(role, "system")

        # 2. Inline score add/edit & delete
        r_sc = self.client.post(
            f"/web/player/{uid}/score/save",
            data={
                "csrf_token": csrf,
                "song_id": "sayonarahatsukoi",
                "difficulty": "2",
                "score": "10000500",
                "perfect_count": "500",
                "shiny_perfect_count": "500",
                "near_count": "0",
                "miss_count": "0",
                "clear_type": "3",
                "best_clear_type": "3",
            },
            follow_redirects=True,
        )
        self.assertIn("已保存成绩", r_sc.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            sc_row = conn.execute(
                "SELECT score, rating FROM best_score WHERE user_id = ? AND song_id = 'sayonarahatsukoi' AND difficulty = 2",
                (uid,),
            ).fetchone()
            self.assertEqual(sc_row[0], 10000500)
            self.assertAlmostEqual(sc_row[1], 9.2, places=3)

        r_sc_del = self.client.post(
            f"/web/player/{uid}/score/delete",
            data={"csrf_token": csrf, "song_id": "sayonarahatsukoi", "difficulty": "2"},
            follow_redirects=True,
        )
        self.assertIn("已删除该条成绩", r_sc_del.get_data(as_text=True))

        # 3. World mode, course, mission inline save & delete
        r_w = self.client.post(
            f"/web/player/{uid}/world/save",
            data={"csrf_token": csrf, "map_id": "byd_inkarusi", "curr_position": "10", "curr_capture": "4.5", "is_locked": "0"},
            follow_redirects=True,
        )
        self.assertIn("已保存地图", r_w.get_data(as_text=True))
        r_w_del = self.client.post(
            f"/web/player/{uid}/world/delete",
            data={"csrf_token": csrf, "map_id": "byd_inkarusi"},
            follow_redirects=True,
        )
        self.assertIn("已删除该地图进度", r_w_del.get_data(as_text=True))

        r_co = self.client.post(
            f"/web/player/{uid}/course/save",
            data={"csrf_token": csrf, "course_id": "phase1_1", "high_score": "39500000", "best_clear_type": "2"},
            follow_redirects=True,
        )
        self.assertIn("已保存段位", r_co.get_data(as_text=True))
        r_co_del = self.client.post(
            f"/web/player/{uid}/course/delete",
            data={"csrf_token": csrf, "course_id": "phase1_1"},
            follow_redirects=True,
        )
        self.assertIn("已删除该段位记录", r_co_del.get_data(as_text=True))

        r_m = self.client.post(
            f"/web/player/{uid}/mission/save",
            data={"csrf_token": csrf, "mission_id": "__claim_all__", "status": "4"},
            follow_redirects=True,
        )
        self.assertIn("已更新任务状态", r_m.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            mcnt = conn.execute("SELECT COUNT(*) FROM user_mission WHERE user_id = ? AND status = 4", (uid,)).fetchone()[0]
            self.assertGreater(mcnt, 10)

        # 4. Partner inline edit (with override), item save/delete, present deliver, fragstam reset, ban/unban
        r_ch = self.client.post(
            f"/web/player/{uid}/char/save",
            data={"csrf_token": csrf, "character_id": "0", "level": "25", "is_uncapped": "1", "is_uncapped_override": "1"},
            follow_redirects=True,
        )
        self.assertIn("已更新搭档", r_ch.get_data(as_text=True))
        with closing(sqlite3.connect(self.game_db)) as conn:
            ov = conn.execute("SELECT is_char_uncapped, is_char_uncapped_override FROM user WHERE user_id = ?", (uid,)).fetchone()
            self.assertEqual(ov, (1, 1))

        r_it = self.client.post(
            f"/web/player/{uid}/item/save",
            data={"csrf_token": csrf, "item_type": "core", "item_id": "core_generic", "amount": "42", "mode": "set"},
            follow_redirects=True,
        )
        self.assertIn("数量为 42", r_it.get_data(as_text=True))
        r_it_del = self.client.post(
            f"/web/player/{uid}/item/delete",
            data={"csrf_token": csrf, "item_type": "core", "item_id": "core_generic"},
            follow_redirects=True,
        )
        self.assertIn("已移除该道具", r_it_del.get_data(as_text=True))

        r_pr = self.client.post(
            f"/web/player/{uid}/present/deliver",
            data={"csrf_token": csrf, "present_id": "test_pres_1"},
            follow_redirects=True,
        )
        self.assertIn("已向玩家邮箱发放礼物", r_pr.get_data(as_text=True))

        r_fs = self.client.post(
            f"/web/player/{uid}/reset-fragstam",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertIn("已清除碎片买体力冷却", r_fs.get_data(as_text=True))

        r_ban = self.client.post(f"/web/player/{uid}/ban", data={"csrf_token": csrf}, follow_redirects=True)
        self.assertIn("封禁成功", r_ban.get_data(as_text=True))
        r_unban = self.client.post(
            f"/web/player/{uid}/unban",
            data={"csrf_token": csrf, "pwd": "NewStr0ngPass!9", "pwd2": "NewStr0ngPass!9"},
            follow_redirects=True,
        )
        self.assertIn("已重置密码并解除封禁", r_unban.get_data(as_text=True))

    def test_score_save_syncs_recent30_and_invalidates_b50_cache(self) -> None:
        import io
        from PIL import Image
        import portal
        from web import admin_ops

        def fake_jpeg(color: tuple[int, int, int]) -> bytes:
            buf = io.BytesIO()
            Image.new("RGB", (64, 64), color).save(buf, format="JPEG")
            return buf.getvalue()

        uid = self.p1["user_id"]
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('sayonarahatsukoi', 'Sayonara Hatsukoi', 10, 40, 88, -1, -1)"
            )
            conn.execute(
                "UPDATE best_score SET time_played = 1797266, perfect_count = 800, shiny_perfect_count = 700, near_count = 5, miss_count = 2 "
                "WHERE user_id = ? AND song_id = 'sayonarahatsukoi' AND difficulty = 2",
                (uid,),
            )
            conn.commit()

            cur = conn.cursor()
            admin_ops.upsert_user_score(
                cur,
                user_id=uid,
                song_id="sayonarahatsukoi",
                difficulty=2,
                score=10000799,
                shiny_perfect_count=799,
                perfect_count=877,
                near_count=0,
                miss_count=0,
                clear_type=3,
                best_clear_type=3,
            )
            conn.commit()

            bs = conn.execute(
                "SELECT time_played, score FROM best_score WHERE user_id = ? AND song_id = 'sayonarahatsukoi' AND difficulty = 2",
                (uid,),
            ).fetchone()
            self.assertGreaterEqual(int(bs[0]), 1_000_000_000)
            self.assertEqual(int(bs[1]), 10000799)

            r30 = conn.execute(
                "SELECT r_index, song_id, difficulty, score, shiny_perfect_count, perfect_count, clear_type, time_played "
                "FROM recent30 WHERE user_id = ? AND song_id = 'sayonarahatsukoi' AND difficulty = 2",
                (uid,),
            ).fetchall()
            self.assertEqual(len(r30), 1)
            self.assertEqual(r30[0][3:7], (10000799, 799, 877, 3))

            urow = conn.execute(
                "SELECT song_id, difficulty, score, clear_type, time_played FROM user WHERE user_id = ?",
                (uid,),
            ).fetchone()
            self.assertEqual(urow[:4], ("sayonarahatsukoi", 2, 10000799, 3))
            self.assertGreaterEqual(int(urow[4]), 1_000_000_000_000)

        cache_dir = Path(self.temp.name) / "portal_cache"
        portal_app = Flask(__name__)
        portal_app.secret_key = "test-portal-secret"
        with patch.object(Config, "ENABLE_PLAYER_PORTAL", True), patch.object(
            Config, "PORTAL_RENDER_CACHE_DIR", str(cache_dir)
        ):
            portal_app.register_blueprint(portal.create_blueprint())
            pclient = portal_app.test_client()
            from types import SimpleNamespace
            fake_gen = SimpleNamespace(
                render_b30n2=unittest.mock.MagicMock(side_effect=[fake_jpeg((10, 20, 30)), fake_jpeg((40, 50, 60))]),
                render_b30n=unittest.mock.MagicMock(),
            )
            fake_core = SimpleNamespace(ValidationError=ValueError)
            with patch("portal.routes._load_renderers", return_value=(fake_gen, None, fake_core)):
                r1 = pclient.get("/portal/api/players/AdminTestOne/render/b50?style=wide&preview=1")
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.headers.get("X-Render-Cache"), "MISS")
                etag1 = r1.headers.get("ETag")

                with closing(sqlite3.connect(self.game_db)) as conn:
                    admin_ops.upsert_user_score(
                        conn.cursor(),
                        user_id=uid,
                        song_id="sayonarahatsukoi",
                        difficulty=2,
                        score=10000799,
                        shiny_perfect_count=850,
                        perfect_count=877,
                        near_count=0,
                        miss_count=0,
                        clear_type=3,
                        best_clear_type=3,
                    )
                    conn.commit()

                r2 = pclient.get(
                    "/portal/api/players/AdminTestOne/render/b50?style=wide&preview=1",
                    headers={"If-None-Match": etag1} if etag1 else {},
                )
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.headers.get("X-Render-Cache"), "MISS")


if __name__ == "__main__":
    unittest.main()
