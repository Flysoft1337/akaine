import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))
if str(SERVER_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT / "tools"))

import main as server_main
from core.api_user import APIUser
from core.character import Character
from core.config_manager import Config
from core.constant import Constant
from core.error import ItemUnavailable, NoData, StaminaNotEnough
from core.init import DatabaseInit, DeletedDatabaseInit
from core.item import ItemCore, ItemFactory, ItemStamina
from core.mission import M11, M5E, MISSION_DICT
from core.operation import DeleteUserScore
from core.score import UserPlay, rating_ptt_for_app_version
from core.sql import Connect
from core.user import UserOnline
from core.world import BreachedWorldPlay, MapParser, UserMap
from tools import b30n_generator, discord_bot_core
from tools.create_user_cli import create_account


class ServerBugfixTests(unittest.TestCase):
    def setUp(self) -> None:
        orig_cwd = os.getcwd()
        os.chdir(SERVER_ROOT)
        self.addCleanup(os.chdir, orig_cwd)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game_db = root / "arcaea_database.db"
        self.deleted_db = root / "arcaea_database_deleted.db"
        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()
        DeletedDatabaseInit(str(self.deleted_db)).init()

        self.p1 = create_account(self.game_db, "BugfixUser1", "Str0ngPass!1")
        self.p2 = create_account(self.game_db, "BugfixUser2", "Str0ngPass!2")

        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO character (character_id, name, max_level, is_uncapped, "
                "frag1, prog1, overdrive1, frag20, prog20, overdrive20, frag30, prog30, overdrive30, "
                "skill_id, skill_id_uncap, skill_unlock_level, skill_requires_uncap, char_type) "
                "VALUES (0, 'Hikari', 30, 1, 50, 50, 50, 75, 75, 75, 90, 90, 90, 'No_skill', '', 1, 0, 0)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO character (character_id, name, max_level, is_uncapped, "
                "frag1, prog1, overdrive1, frag20, prog20, overdrive20, frag30, prog30, overdrive30, "
                "skill_id, skill_id_uncap, skill_unlock_level, skill_requires_uncap, char_type) "
                "VALUES (55, 'HikariFatalis', 20, 0, 50, 100, 100, 50, 300, 300, 0, 0, 0, 'skill_fatalis', '', 1, 0, 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO item (item_id, type, is_available) VALUES ('core_generic', 'core', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO item (item_id, type, is_available) VALUES ('pick_ticket', 'pick_ticket', 1)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                "VALUES ('sayonarahatsukoi', 'Sayonara Hatsukoi', 10, 40, 70, -1, -1)"
            )
            conn.commit()

        self.orig_game = Constant.SQLITE_DATABASE_PATH
        self.orig_del = Constant.SQLITE_DATABASE_DELETED_PATH
        self.orig_full_char = Config.CHARACTER_FULL_UNLOCK
        self.orig_api_token = Config.API_TOKEN
        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        Constant.SQLITE_DATABASE_DELETED_PATH = str(self.deleted_db)
        Config.API_TOKEN = "test-master-token"

        def _restore():
            Constant.SQLITE_DATABASE_PATH = self.orig_game
            Constant.SQLITE_DATABASE_DELETED_PATH = self.orig_del
            Config.CHARACTER_FULL_UNLOCK = self.orig_full_char
            Config.API_TOKEN = self.orig_api_token

        self.addCleanup(_restore)
        MapParser().parse()
        self.client = server_main.app.test_client()

    def test_breached_world_play_over100_step50_and_antiheroism(self) -> None:
        reached = False
        with Connect(str(self.game_db)) as c:
            user = UserOnline(c, self.p1["user_id"])
            user.select_user_about_character()
            user.current_map = UserMap(c, "byd_inkarusi", user)
            user.current_map.select_map_info()
            up = UserPlay(c, user)
            up.rating = 10.0
            up.clear_type = 2
            up.stamina_multiply = 1
            up.fragment_multiply = 100
            up.prog_boost_multiply = 0
            up.beyond_boost_gauge_usage = 0
            bwp = BreachedWorldPlay(c, user, up)
            bwp.character_used = user.character
            bwp.character_used.select_character_info(user)
            bwp._over100_step50()
            self.assertIsNotNone(bwp.new_law_prog)
            bwp._antiheroism()
            self.assertIsNotNone(bwp.new_law_prog)
            reached = True
        self.assertTrue(reached)

    def test_mission_per_instance_items_and_idempotent_claim(self) -> None:
        with Connect(str(self.game_db)) as c1, Connect(str(self.game_db)) as c2:
            m1 = M11(c1)
            m2 = M11(c2)
            self.assertIsNot(m1.items[0], m2.items[0])
            self.assertIs(m1.items[0].c, c1)
            self.assertIs(m2.items[0].c, c2)

            u = UserOnline(c1, self.p1["user_id"])
            m5e = M5E(c1)
            m5e.user_claim_mission(u)
            m5e.user_claim_mission(u)
            cnt = c1.execute(
                "SELECT amount FROM user_item WHERE user_id = ? AND item_id = 'pick_ticket'",
                (self.p1["user_id"],),
            ).fetchone()[0]
            self.assertEqual(cnt, 1)

    def test_mission_and_purchase_stamina_raise_arc_errors_not_500(self) -> None:
        with Connect(str(self.game_db)) as c:
            c.execute(
                "INSERT INTO login (access_token, user_id, login_time, login_ip, login_device) VALUES ('tok_m', ?, 1000, '127.0.0.1', 'd')",
                (self.p1["user_id"],),
            )
            c.execute("UPDATE user SET next_fragstam_ts = ? WHERE user_id = ?", (9999999999999, self.p1["user_id"]))

        headers = {"Authorization": "Bearer tok_m", "AppVersion": "7.3.1", "ContentBundle": "999.0.0"}
        orig_allow = Config.ALLOW_APPVERSION
        orig_c73 = Config.CLIENT_7_3_ENABLED
        Config.ALLOW_APPVERSION = ["7.3.1"]
        Config.CLIENT_7_3_ENABLED = True
        try:
            with patch("server.mission.Connect", side_effect=lambda: Connect(str(self.game_db))), \
                 patch("server.auth.Connect", side_effect=lambda: Connect(str(self.game_db))), \
                 patch("server.purchase.Connect", side_effect=lambda: Connect(str(self.game_db))), \
                 patch("server.func.BundleParser.max_bundle_version", {}):
                r1 = self.client.post("/mission/me/clear", data={"mission_1": "no_such_mission"}, headers=headers)
                self.assertEqual(r1.status_code, 200)
                self.assertFalse(r1.get_json()["success"])

                r2 = self.client.post("/purchase/me/stamina/fragment", headers=headers)
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.get_json()["error_code"], 905)

                r3 = self.client.post("/purchase/me/item", data={"item_id": "pick_ticket"}, headers=headers)
                self.assertEqual(r3.status_code, 200)
                self.assertFalse(r3.get_json()["success"])
        finally:
            Config.ALLOW_APPVERSION = orig_allow
            Config.CLIENT_7_3_ENABLED = orig_c73

    def test_fatalis_stamina_check_and_core_upgrade_no_burn(self) -> None:
        Config.CHARACTER_FULL_UNLOCK = True
        reached = False
        with Connect(str(self.game_db)) as c:
            future_ts = int(time.time() * 1000) + 11 * Constant.STAMINA_RECOVER_TICK
            c.execute(
                "UPDATE user SET character_id = 55, is_skill_sealed = 0, stamina = 1, max_stamina_ts = ?, current_map = 'byd_inkarusi' WHERE user_id = ?",
                (future_ts, self.p1["user_id"]),
            )
            c.execute(
                "INSERT INTO user_item (user_id, item_id, type, amount) VALUES (?, 'core_generic', 'core', 5)",
                (self.p1["user_id"],),
            )
            u = UserOnline(c, self.p1["user_id"])
            up = UserPlay(c, u)
            up.song.song_id = "sayonarahatsukoi"
            up.song.difficulty = 2
            up.stamina_multiply = 1
            with self.assertRaises(StaminaNotEnough):
                up.set_play_state_for_world()

            ch = Character(c)
            ch.character_id = 0
            core = ItemCore(c)
            core.item_id = "core_generic"
            core.amount = -2
            with self.assertRaises(Exception):
                ch.upgrade_by_core(u, core)
            amt = c.execute(
                "SELECT amount FROM user_item WHERE user_id = ? AND item_id = 'core_generic'",
                (self.p1["user_id"],),
            ).fetchone()[0]
            self.assertEqual(amt, 5)
            reached = True
        self.assertTrue(reached)

    def test_api_user_login_character_put_and_user_put(self) -> None:
        with Connect(str(self.game_db)) as c:
            au = APIUser(c)
            au.login("BugfixUser1", "Str0ngPass!1", "127.0.0.1")
            self.assertIsNotNone(au.api_token)

        headers = {"Token": "test-master-token"}
        with patch("api.api_auth.Connect", side_effect=lambda: Connect(str(self.game_db))), \
             patch("api.characters.Connect", side_effect=lambda: Connect(str(self.game_db))), \
             patch("api.users.Connect", side_effect=lambda: Connect(str(self.game_db))):
            rc = self.client.put(
                "/api/v1/characters/0",
                json={"max_level": 25, "skill_id": "note_mirror"},
                headers=headers,
            )
            self.assertEqual(rc.status_code, 200)
            with closing(sqlite3.connect(self.game_db)) as conn:
                row = conn.execute("SELECT max_level, skill_id FROM character WHERE character_id = 0").fetchone()
                self.assertEqual(row, (25, "note_mirror"))

            ru = self.client.put(
                f"/api/v1/users/{self.p1['user_id']}",
                json={"password": "NewStr0ngPass!9"},
                headers=headers,
            )
            self.assertEqual(ru.status_code, 200)
            self.assertNotIn("password", ru.get_json()["data"])

    def test_delete_user_score_repeatable_and_resets_user(self) -> None:
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, rating, clear_type, best_clear_type) "
                "VALUES (?, 'sayonarahatsukoi', 2, 9950000, 12.0, 2, 2)",
                (self.p1["user_id"],),
            )
            conn.execute("UPDATE user SET rating_ptt = 1200, clear_type = 2, world_rank_score = 100 WHERE user_id = ?", (self.p1["user_id"],))
            conn.commit()

        op = DeleteUserScore().set_params(user_id=self.p1["user_id"])
        with patch("core.operation.Connect", side_effect=lambda: Connect(str(self.game_db))):
            op.run()

            with closing(sqlite3.connect(self.game_db)) as conn:
                conn.execute(
                    "INSERT INTO best_score (user_id, song_id, difficulty, score, rating, clear_type, best_clear_type) "
                    "VALUES (?, 'sayonarahatsukoi', 2, 9980000, 12.5, 3, 3)",
                    (self.p1["user_id"],),
                )
                conn.commit()

            op.run()
        with closing(sqlite3.connect(self.game_db)) as conn:
            row = conn.execute("SELECT rating_ptt, clear_type, world_rank_score FROM user WHERE user_id = ?", (self.p1["user_id"],)).fetchone()
            self.assertEqual(row, (0, 0, 0))
            cnt = conn.execute("SELECT COUNT(*) FROM best_score WHERE user_id = ?", (self.p1["user_id"],)).fetchone()[0]
            self.assertEqual(cnt, 0)

    def test_float_ptt_format_and_b30_rank_precision(self) -> None:
        self.assertEqual(discord_bot_core.format_ptt(1234), "12.34")
        self.assertEqual(discord_bot_core.format_ptt(1234.5), "12.345")
        self.assertEqual(rating_ptt_for_app_version(None, "7.3.1"), 0)

        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute("UPDATE user SET rating_ptt = 1234.5 WHERE user_id = ?", (self.p1["user_id"],))
            conn.execute("UPDATE user SET rating_ptt = 1000.0 WHERE user_id = ?", (self.p2["user_id"],))
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, rating, clear_type, best_clear_type) "
                "VALUES (?, 'sayonarahatsukoi', 2, 9950000, 12.0, 2, 2)",
                (self.p1["user_id"],),
            )
            conn.commit()

        data = b30n_generator._query_b30n_data(self.game_db, self.p1["user_id"])
        self.assertEqual(data["server_rank"], 1)

    def test_item_factory_supports_stamina(self) -> None:
        self.assertIsInstance(ItemFactory().get_item("stamina"), ItemStamina)


if __name__ == "__main__":
    unittest.main()
