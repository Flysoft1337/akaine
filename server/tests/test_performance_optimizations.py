import json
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

import main as server_main
from core.character import UserCharacterList
from core.config_manager import Config
from core.constant import Constant
from core.download import UserDownload
from core.init import DatabaseInit, FileChecker, MemoryDatabase
from core.purchase import PurchaseList
from core.sql import Connect
from core.user import UserOnline
from core.world import Map, MapParser
from tools.create_user_cli import create_account


EXPECTED_INDEXES = {
    "idx_user_user_code",
    "idx_user_rating_ptt",
    "idx_user_name_nocase",
    "idx_best_score_user_rating",
    "idx_best_score_song_diff_score",
    "idx_login_user_id",
    "idx_friend_other",
    "idx_purchase_item_type",
    "idx_user_item_user_type",
}


class PerformanceOptimizationTests(unittest.TestCase):
    def setUp(self) -> None:
        orig_cwd = os.getcwd()
        os.chdir(SERVER_ROOT)
        self.addCleanup(os.chdir, orig_cwd)

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game_db = root / "arcaea_database.db"
        DatabaseInit(str(self.game_db), str(SERVER_ROOT / "database" / "init")).init()

        self.p1 = create_account(self.game_db, "PerfUser1", "test-only-pw-1")
        self.p2 = create_account(self.game_db, "PerfUser2", "test-only-pw-2")

    def test_connect_pragmas_and_secondary_indexes(self):
        with Connect(str(self.game_db)) as c:
            temp_store = c.execute("PRAGMA temp_store").fetchone()[0]
            synchronous = c.execute("PRAGMA synchronous").fetchone()[0]
            mmap_size = c.execute("PRAGMA mmap_size").fetchone()[0]
            indexes = {
                row[0]
                for row in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }

        self.assertEqual(temp_store, 2)  # MEMORY
        self.assertEqual(synchronous, 1)  # NORMAL
        self.assertGreaterEqual(mmap_size, 67108864)
        self.assertTrue(EXPECTED_INDEXES.issubset(indexes))

        # FileChecker._ensure_performance_indexes adds missing indexes to an older DB
        legacy_db = Path(self.temp.name) / "legacy.db"
        with closing(sqlite3.connect(legacy_db)) as conn:
            conn.executescript(
                "CREATE TABLE user (user_id INTEGER PRIMARY KEY, name TEXT, user_code TEXT, rating_ptt INTEGER);"
                "CREATE TABLE best_score (user_id INTEGER, song_id TEXT, difficulty INTEGER, score INTEGER, rating REAL);"
            )
            conn.commit()
        FileChecker()._ensure_performance_indexes(str(legacy_db))
        with closing(sqlite3.connect(legacy_db)) as conn:
            leg_idx = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
        self.assertIn("idx_user_user_code", leg_idx)
        self.assertIn("idx_best_score_user_rating", leg_idx)

    def test_character_list_and_user_info_query_counts(self):
        with closing(sqlite3.connect(self.game_db)) as conn:
            for cid in range(20):
                conn.execute(
                    "INSERT OR IGNORE INTO character (character_id, name, max_level, is_uncapped, "
                    "frag1, prog1, overdrive1, frag20, prog20, overdrive20, frag30, prog30, overdrive30, "
                    "skill_id, skill_id_uncap, skill_unlock_level, skill_requires_uncap, char_type) "
                    "VALUES (?, ?, 20, 0, 50, 50, 50, 75, 75, 75, 0, 0, 0, '', '', 1, 0, 0)",
                    (cid, f"Char{cid}"),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO user_char (user_id, character_id, level, exp, is_uncapped, is_uncapped_override, skill_flag) "
                    "VALUES (?, ?, 10, 0, 0, 0, 0)",
                    (self.p1["user_id"], cid),
                )
            for idx in range(10):
                conn.execute(
                    "INSERT OR REPLACE INTO user_item (user_id, item_id, type, amount) VALUES (?, ?, 'single', 1)",
                    (self.p1["user_id"], f"song_{idx}"),
                )
            conn.execute(
                "INSERT OR IGNORE INTO friend (user_id_me, user_id_other) VALUES (?, ?)",
                (self.p1["user_id"], self.p2["user_id"]),
            )
            conn.execute(
                "INSERT OR IGNORE INTO friend (user_id_me, user_id_other) VALUES (?, ?)",
                (self.p2["user_id"], self.p1["user_id"]),
            )
            conn.commit()

        with closing(sqlite3.connect(self.game_db)) as conn:
            queries: list[str] = []
            conn.set_trace_callback(queries.append)
            c = conn.cursor()
            u = UserOnline(c, self.p1["user_id"])
            u.select_user()
            ucl = UserCharacterList(c, u)
            ucl.select_user_characters()
            dicts = [ch.to_dict() for ch in ucl.characters]
            self.assertGreaterEqual(len(dicts), 20)
            # Only user select + joined char select + char_item batch (<= 4 queries)
            self.assertLessEqual(len(queries), 4)

            queries.clear()
            _ = u.cores
            _ = u.singles
            _ = u._get_userpack()
            _ = u.pick_ticket
            _ = u.fragment
            _ = u.course_banners
            _ = u.friends
            # 1 preloaded user_item query + 1 friends join query (+ optional fav char)
            self.assertLessEqual(len(queries), 4)
            self.assertEqual(len(u.friends), 1)
            self.assertTrue(u.friends[0]["is_mutual"])

    def test_world_all_and_purchase_list_query_counts_and_parity(self):
        maps_dir = Path(self.temp.name) / "maps"
        maps_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(15):
            (maps_dir / f"map_{idx}.json").write_text(
                json.dumps(
                    {
                        "chapter": 1,
                        "is_repeatable": False,
                        "is_beyond": False,
                        "is_legacy": False,
                        "coordinate": f"{idx},0",
                        "stamina_cost": 1,
                        "steps": [
                            {"position": 0, "capture": 0, "items": [{"id": "fragment", "type": "fragment", "amount": 10}]},
                            {"position": 1, "capture": 5, "items": []},
                        ],
                    }
                ),
                encoding="utf-8",
            )

        orig_world_dir = Constant.WORLD_MAP_FOLDER_PATH
        Constant.WORLD_MAP_FOLDER_PATH = str(maps_dir)
        self.addCleanup(setattr, Constant, "WORLD_MAP_FOLDER_PATH", orig_world_dir)

        parser = MapParser()
        parser.re_init()
        self.addCleanup(parser.re_init)

        with closing(sqlite3.connect(self.game_db)) as conn:
            queries: list[str] = []
            conn.set_trace_callback(queries.append)
            c = conn.cursor()
            u = UserOnline(c, self.p1["user_id"])
            worlds = MapParser.get_world_all(c, u)
            out = [w.to_dict(has_map_info=True, has_rewards=True) for w in worlds]
            conn.commit()
            self.assertEqual(len(out), 15)
            # 1 SELECT user_world + 1 executemany INSERT (executed as N statements in trace or 1 executemany)
            # Check second call with populated user_world takes <= 2 SQL statements
            queries.clear()
            worlds2 = MapParser.get_world_all(c, u)
            out2 = [w.to_dict(has_map_info=True, has_rewards=True) for w in worlds2]
            self.assertLessEqual(len(queries), 2)

            ref_map = Map("map_0")
            ref_map.select_map_info()
            ref_dict = ref_map.to_dict()
            ref_dict.pop("steps", None)
            for k, v in ref_dict.items():
                self.assertEqual(out2[0][k], v)
            self.assertEqual(out2[0]["rewards"], ref_map.rewards)

        # PurchaseList.select_from_type('single') across 20 singles
        with closing(sqlite3.connect(self.game_db)) as conn:
            for idx in range(20):
                pname = f"single_song_{idx}"
                conn.execute(
                    "INSERT OR REPLACE INTO purchase (purchase_name, price, orig_price, discount_from, discount_to) "
                    "VALUES (?, 100, 100, -1, -1)",
                    (pname,),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO item (item_id, type, is_available) VALUES (?, 'single', 1)",
                    (pname,),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO purchase_item (purchase_name, item_id, type, amount) "
                    "VALUES (?, ?, 'single', 1)",
                    (pname, pname),
                )
            conn.commit()

        with closing(sqlite3.connect(self.game_db)) as conn:
            queries = []
            conn.set_trace_callback(queries.append)
            c = conn.cursor()
            u = UserOnline(c, self.p1["user_id"])
            plist = PurchaseList(c, u).select_from_type("single")
            self.assertGreaterEqual(len(plist.purchases), 20)
            self.assertLessEqual(len(queries), 4)

    def test_internal_download_auth_route(self):
        MemoryDatabase()
        with Connect(in_memory=True) as c_m:
            dl = UserDownload(c_m, type("U", (), {"user_id": self.p1["user_id"]})())
            dl.song_id = "sayonarahatsukoi"
            dl.file_name = "base.ogg"
            dl.generate_token()
            dl.insert_download_token()
            token = dl.token

        client = server_main.app.test_client()

        # Valid loopback request -> 204
        ok = client.get(
            "/internal/download_auth",
            headers={"X-Forwarded-Uri": f"/download/sayonarahatsukoi/base.ogg?t={token}"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )
        self.assertEqual(ok.status_code, 204)

        # Missing/bad token -> 403
        bad = client.get(
            "/internal/download_auth",
            headers={"X-Forwarded-Uri": "/download/sayonarahatsukoi/base.ogg?t=invalid"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )
        self.assertEqual(bad.status_code, 403)

        # Non-loopback -> 404
        ext = client.get(
            "/internal/download_auth",
            headers={"X-Forwarded-Uri": f"/download/sayonarahatsukoi/base.ogg?t={token}"},
            environ_base={"REMOTE_ADDR": "8.8.8.8"},
        )
        self.assertEqual(ext.status_code, 404)

        # Path traversal -> 404
        trav = client.get(
            "/internal/download_auth",
            headers={"X-Forwarded-Uri": f"/download/../config.py?t={token}"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )
        self.assertEqual(trav.status_code, 404)


if __name__ == "__main__":
    unittest.main()
