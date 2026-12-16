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

from PIL import Image

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

import main as server_main
from core.character import UserCharacterList
from core.config_manager import Config
from core.constant import Constant
from core.download import DownloadList, UserDownload
from core.fast_json import OrjsonProvider
from core.init import DatabaseInit, FileChecker, MemoryDatabase
from core.purchase import Purchase, PurchaseList
from core.score import UserScore, UserScoreList
from core.sql import Connect
from core.user import UserAuth, UserOnline
from core.world import Map, MapParser
from flask import g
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

    def test_log_database_performance_indexes(self):
        """user_score is the only unbounded table; its two portal hot reads used to
        sort through a TEMP B-TREE on every request."""
        legacy_log = Path(self.temp.name) / "legacy_log.db"
        with closing(sqlite3.connect(legacy_log)) as conn:
            conn.executescript(
                "CREATE TABLE user_score (user_id INTEGER, song_id TEXT, difficulty INTEGER, "
                "time_played INTEGER, score INTEGER, rating REAL);"
            )
            conn.commit()

        FileChecker()._ensure_log_performance_indexes(str(legacy_log))

        with closing(sqlite3.connect(legacy_log)) as conn:
            idx = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            self.assertIn("idx_log_user_score_user_time", idx)
            self.assertIn("idx_log_user_score_song_diff_score", idx)
            for label, sql in (
                ("by user + recent", "SELECT * FROM user_score WHERE user_id=1 ORDER BY time_played DESC LIMIT 50"),
                ("by chart + best", "SELECT * FROM user_score WHERE song_id='a' AND difficulty=3 ORDER BY score DESC LIMIT 50"),
            ):
                plan = " | ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
                self.assertNotIn("TEMP B-TREE", plan, f"{label}: {plan}")

        # idempotent on a re-run (startup path runs it on every boot)
        FileChecker()._ensure_log_performance_indexes(str(legacy_log))

        # ...and the superseded prefix index is gone (write amplification on the
        # hottest insert path), while user_score_2 (time_played) is still needed
        # for the global recent feed.
        with closing(sqlite3.connect(legacy_log)) as conn:
            idx = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            self.assertNotIn("user_score_1", idx)
            fresh = Path(self.temp.name) / "fresh_log.db"
        # a brand-new log database must not re-create it either
        ddl = (SERVER_ROOT / "database" / "init" / "log_tables.sql").read_text(encoding="utf-8")
        self.assertNotIn("user_score_1", ddl)
        self.assertIn("idx_log_user_score_user_time", ddl)
        self.assertIn("idx_log_user_score_song_diff_score", ddl)

    def test_connect_pragma_optimize_builds_stats_and_throttles(self):
        """sqlite_stat1 had never been built on the live databases; the planner was
        choosing between overlapping indexes with no statistics at all."""
        db = Path(self.temp.name) / "optimize_probe.db"
        with Connect(str(db)) as c:
            c.execute("CREATE TABLE t (a INTEGER PRIMARY KEY, b TEXT, cc INTEGER)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_t_b ON t (b)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_t_b_cc ON t (b, cc)")

        Connect.reset_optimize_throttle()
        with patch.object(Config, "SQLITE_OPTIMIZE_INTERVAL", 3600):
            with Connect(str(db)) as c:
                c.executemany("INSERT INTO t (b, cc) VALUES (?, ?)", [(f"v{i}", i) for i in range(300)])

            with closing(sqlite3.connect(db)) as conn:
                self.assertGreater(
                    conn.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0], 0
                )

            stamped = dict(Connect._OPTIMIZE_LAST)
            self.assertTrue(stamped, "the write should have stamped the throttle")
            with Connect(str(db)) as c:
                c.execute("INSERT INTO t (b, cc) VALUES ('again', 1)")
            self.assertEqual(dict(Connect._OPTIMIZE_LAST), stamped, "second write must be throttled")

        Connect.reset_optimize_throttle()
        with patch.object(Config, "SQLITE_OPTIMIZE_INTERVAL", 0):
            with Connect(str(db)) as c:
                c.execute("INSERT INTO t (b, cc) VALUES ('off', 2)")
            self.assertEqual(Connect._OPTIMIZE_LAST, {}, "interval 0 must disable it entirely")

    def test_portal_pwa_icons_are_within_budget(self):
        """These two manifest icons were 617 KB + 105 KB and made up 75% of the whole
        portal build payload; keep them from regressing back to an unoptimized export."""
        assets = SERVER_ROOT.parent / "portal" / "public" / "assets"
        if not assets.is_dir():
            # Production deploys ship the built portal elsewhere (only dist/ lives on the
            # host), so this source-tree guard runs in the repo/CI environment only.
            self.skipTest(f"portal source tree not present: {assets}")
        for name, size, cap in (("app-512-v2.png", 512, 260_000), ("app-192-v2.png", 192, 80_000)):
            path = assets / name
            self.assertTrue(path.exists(), path)
            self.assertLessEqual(path.stat().st_size, cap, f"{name} regressed past budget")
            with closing(Image.open(path)) as im:
                self.assertEqual(im.size, (size, size))
                self.assertIn(im.mode, ("RGBA", "P", "LA", "RGB"), im.mode)

    def test_charts_index_cache_and_public_cache_header(self):
        """The chart index must be built once per data change, not once per request."""
        import portal
        from flask import Flask

        class _Cur:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows

            def fetchone(self):
                return self._rows[0] if self._rows else None

        class _CountingConn:
            def __init__(self):
                self.calls: list[str] = []
                self.gen = 7
                self.charts = [
                    {"song_id": "song_alpha", "name": "Alpha", "rating_pst": 50, "rating_prs": 80,
                     "rating_ftr": 125, "rating_byn": None, "rating_etr": None},
                    {"song_id": "song_beta", "name": "Beta", "rating_pst": None, "rating_prs": 60,
                     "rating_ftr": 100, "rating_byn": None, "rating_etr": None},
                ]
                self.stats = [{"song_id": "song_alpha", "cnt": 4, "pm_cnt": 1}]

            def execute(self, sql, params=()):
                norm = " ".join(sql.split())
                self.calls.append(norm)
                if norm.startswith("SELECT name FROM sqlite_master"):
                    # _existing_tables reads these positionally (r[0])
                    return _Cur([("chart",), ("best_score",), ("user",)])
                if norm.startswith("PRAGMA database_list"):
                    return _Cur([])
                if norm.startswith("PRAGMA data_version"):
                    return _Cur([(self.gen,)])
                if "FROM best_score GROUP BY song_id" in norm:
                    return _Cur(self.stats)
                if "FROM chart ORDER BY song_id ASC" in norm:
                    return _Cur(self.charts)
                return _Cur([])

            def close(self):
                pass

        fake = _CountingConn()
        app = Flask("perf_charts_test")
        app.register_blueprint(portal.create_blueprint(
            game_db_path=self.game_db, log_db_path=Path(self.temp.name) / "log.db",
            asset_root=SERVER_ROOT / "assets", cache_dir=Path(self.temp.name) / "cache"))
        client = app.test_client()

        with patch.object(Config, "ENABLE_PLAYER_PORTAL", True), \
                patch("portal.routes.open_game_ro_pooled", lambda *_a, **_k: (fake, False)):
            first = client.get("/portal/api/charts?page=1&per_page=1")
            second = client.get("/portal/api/charts?page=2&per_page=1")
            searched = client.get("/portal/api/charts?q=alpha")

            self.assertEqual(first.status_code, 200)
            self.assertEqual(second.status_code, 200)
            aggregates = [c for c in fake.calls if "FROM best_score GROUP BY song_id" in c]
            builds = [c for c in fake.calls if "FROM chart ORDER BY song_id ASC" in c]
            self.assertEqual(len(aggregates), 1, aggregates)
            self.assertEqual(len(builds), 1, builds)

            # pagination still correct off the cached index
            self.assertEqual(first.get_json()["total"], 2)
            self.assertEqual(first.get_json()["items"][0]["song_id"], "song_alpha")
            self.assertEqual(second.get_json()["items"][0]["song_id"], "song_beta")
            self.assertEqual(searched.get_json()["total"], 1)
            # play_count still merged
            self.assertEqual(first.get_json()["items"][0]["play_count"], 4)

            # public directory reads may be cached at the edge
            self.assertEqual(first.headers.get("Cache-Control"), "public, max-age=20")

            # a data change bumps data_version -> the next request rebuilds
            fake.gen = 8
            fake.calls.clear()
            client.get("/portal/api/charts")
            self.assertEqual(len([c for c in fake.calls if "FROM chart ORDER BY song_id ASC" in c]), 1)

            # TTL=0 disables the cache entirely
            with patch.object(Config, "PORTAL_CHART_CACHE_TTL", 0):
                fake.calls.clear()
                client.get("/portal/api/charts")
                client.get("/portal/api/charts")
                self.assertEqual(len([c for c in fake.calls if "FROM chart ORDER BY song_id ASC" in c]), 2)

            # max-age=0 keeps the default private, no-store policy
            with patch.object(Config, "PORTAL_PUBLIC_API_CACHE_MAX_AGE", 0):
                off = client.get("/portal/api/charts")
                self.assertEqual(off.headers.get("Cache-Control"), "private, no-store")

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
            # Only user select + user_char select + static catalog (on cold cache) <= 4 non-PRAGMA queries
            data_queries = [q for q in queries if not q.lstrip().upper().startswith("PRAGMA")]
            self.assertLessEqual(len(data_queries), 4)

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

    def test_shared_connection_and_aggregate_auth_dedup(self):
        with Connect.shared_connection(str(self.game_db)) as shared:
            with Connect(str(self.game_db)) as c1:
                self.assertIs(c1.connection, shared)
                with Connect(str(self.game_db)) as c2:
                    self.assertIs(c2.connection, shared)

        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO login (access_token, user_id, login_time, login_ip, login_device) "
                "VALUES ('test-only-agg-tok', ?, 1000, '127.0.0.1', 'dev1')",
                (self.p1["user_id"],),
            )
            conn.commit()

        orig_game = Constant.SQLITE_DATABASE_PATH
        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        self.addCleanup(setattr, Constant, "SQLITE_DATABASE_PATH", orig_game)

        calls = json.dumps([
            {"id": 0, "endpoint": "/user/me"},
            {"id": 1, "endpoint": "/game/info"},
            {"id": 2, "endpoint": "/purchase/bundle/pack"},
        ])

        login_queries = 0
        orig_connect = Connect

        def _counting_connect(*args, **kwargs):
            return orig_connect(str(self.game_db))

        with patch("core.user.UserAuth.token_get_id", wraps=None) as _:
            pass

        with patch("server.auth.Connect", side_effect=_counting_connect), \
             patch("server.user.Connect", side_effect=_counting_connect), \
             patch("server.purchase.Connect", side_effect=_counting_connect):
            from core.user import UserAuth
            orig_token_get_id = UserAuth.token_get_id

            def _tracked_token_get_id(self_auth):
                nonlocal login_queries
                login_queries += 1
                return orig_token_get_id(self_auth)

            with patch.object(UserAuth, "token_get_id", _tracked_token_get_id):
                with server_main.app.test_request_context(
                    f"/compose/aggregate?calls={calls}",
                    headers={
                        "Authorization": "Bearer test-only-agg-tok",
                        "AppVersion": Config.ALLOW_APPVERSION[0] if Config.ALLOW_APPVERSION else "6.0.0",
                        "Platform": "android",
                    },
                ):
                    resp = server_main.app.full_dispatch_request()
                    self.assertEqual(resp.status_code, 200)
                    payload = resp.get_json()
                    self.assertTrue(payload["success"])
                    self.assertEqual(len(payload["value"]), 3)
                    self.assertFalse(getattr(g, "_aggregate_raw", False))
                    self.assertEqual(login_queries, 1)

    def test_download_list_fast_paths_and_score_song_name_batch(self):
        MemoryDatabase()
        DownloadList.clear_all_cache()
        self.addCleanup(DownloadList.clear_all_cache)

        songs_dir = Path(self.temp.name) / "songs"
        song_dir = songs_dir / "perf_song"
        song_dir.mkdir(parents=True, exist_ok=True)
        (song_dir / "base.ogg").write_bytes(b"OGG_DATA")
        (song_dir / "2.aff").write_bytes(b"AFF_DATA")

        orig_songs = Constant.SONG_FILE_FOLDER_PATH
        orig_forbid = Config.DOWNLOAD_FORBID_WHEN_NO_ITEM
        orig_73 = Config.CLIENT_7_3_ENABLED
        Constant.SONG_FILE_FOLDER_PATH = str(songs_dir)
        Config.DOWNLOAD_FORBID_WHEN_NO_ITEM = False
        Config.CLIENT_7_3_ENABLED = False
        self.addCleanup(setattr, Constant, "SONG_FILE_FOLDER_PATH", orig_songs)
        self.addCleanup(setattr, Config, "DOWNLOAD_FORBID_WHEN_NO_ITEM", orig_forbid)
        self.addCleanup(setattr, Config, "CLIENT_7_3_ENABLED", orig_73)

        with Connect(in_memory=True) as c_m:
            with closing(sqlite3.connect(self.game_db)) as conn:
                u = UserOnline(conn.cursor(), self.p1["user_id"])
                dl_no_url = DownloadList(c_m, u)
                dl_no_url.url_flag = False
                dl_no_url.add_songs(["perf_song"])
                self.assertIn("perf_song", dl_no_url.urls)
                self.assertNotIn("url", dl_no_url.urls["perf_song"]["audio"])

                dl_url = DownloadList(c_m, u)
                dl_url.url_flag = True
                dl_url.add_songs(["perf_song"])
                audio_url = dl_url.urls["perf_song"]["audio"]["url"]
                self.assertIn("t=", audio_url)
                token = audio_url.split("t=")[-1].split("&")[0]

                chk = UserDownload(c_m)
                chk.song_id = "perf_song"
                chk.file_name = "base.ogg"
                chk.token = token
                chk.select_for_check()
                self.assertEqual(chk.user.user_id, self.p1["user_id"])

        # UserScoreList.select_song_name batching
        with closing(sqlite3.connect(self.game_db)) as conn:
            for idx in range(15):
                conn.execute(
                    "INSERT OR REPLACE INTO chart (song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr) "
                    "VALUES (?, ?, 10, 40, 70, -1, -1)",
                    (f"batch_song_{idx}", f"Batch Song {idx}"),
                )
            conn.commit()

            queries: list[str] = []
            conn.set_trace_callback(queries.append)
            c = conn.cursor()
            u = UserOnline(c, self.p1["user_id"])
            usl = UserScoreList(c, u)
            usl.scores = []
            for idx in range(15):
                sc = UserScore(c, u)
                sc.song.song_id = f"batch_song_{idx}"
                usl.scores.append(sc)
            queries.clear()
            usl.select_song_name()
            self.assertLessEqual(len(queries), 2)
            self.assertEqual(usl.scores[0].song.song_name, "Batch Song 0")
            self.assertEqual(usl.scores[14].song.song_name, "Batch Song 14")

    def test_orjson_provider(self):
        self.assertIsInstance(server_main.app.json, OrjsonProvider)
        with server_main.app.app_context():
            resp = server_main.app.json.response({"ok": True, 1: "int-key"})
            self.assertEqual(resp.mimetype, "application/json")
            self.assertEqual(json.loads(resp.get_data(as_text=True)), {"ok": True, "1": "int-key"})

    def test_connect_pool_reuse_and_cleanup(self):
        self.addCleanup(Connect.enable_pool, False)
        Connect.enable_pool(True)
        with Connect(str(self.game_db)) as c1:
            conn1 = c1.connection
        with Connect(str(self.game_db)) as c2:
            conn2 = c2.connection
        self.assertIs(conn1, conn2)

        Connect.close_all_pooled()
        with Connect(str(self.game_db)) as c3:
            conn3 = c3.connection
        self.assertIsNot(conn1, conn3)
        Connect.enable_pool(False)

    def test_user_auth_token_cache_and_invalidation(self):
        UserAuth.clear_token_cache()
        self.addCleanup(UserAuth.clear_token_cache)
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO login (access_token, user_id, login_time, login_ip, login_device) "
                "VALUES ('test-only-cache-tok', ?, 1000, '127.0.0.1', 'dev1')",
                (self.p1["user_id"],),
            )
            conn.commit()

        with closing(sqlite3.connect(self.game_db)) as conn:
            queries: list[str] = []
            conn.set_trace_callback(queries.append)
            c = conn.cursor()
            ua = UserAuth(c)
            ua.token = "test-only-cache-tok"
            self.assertEqual(ua.token_get_id(), self.p1["user_id"])
            self.assertEqual(len(queries), 1)

            queries.clear()
            ua2 = UserAuth(c)
            ua2.token = "test-only-cache-tok"
            self.assertEqual(ua2.token_get_id(), self.p1["user_id"])
            self.assertEqual(len(queries), 0)

            UserAuth.invalidate_user_tokens(self.p1["user_id"])
            self.assertEqual(ua2.token_get_id(), self.p1["user_id"])
            self.assertEqual(len(queries), 1)

    def test_purchase_list_catalog_cache_and_invalidation(self):
        PurchaseList.clear_cache()
        self.addCleanup(PurchaseList.clear_cache)
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO purchase (purchase_name, price, orig_price, discount_from, discount_to) "
                "VALUES ('cache_single', 100, 100, -1, -1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO item (item_id, type, is_available) VALUES ('cache_single', 'single', 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO purchase_item (purchase_name, item_id, type, amount) "
                "VALUES ('cache_single', 'cache_single', 'single', 1)"
            )
            conn.commit()

            queries: list[str] = []
            conn.set_trace_callback(queries.append)
            c = conn.cursor()
            u = UserOnline(c, self.p1["user_id"])
            p1 = PurchaseList(c, u).select_from_type("single")
            self.assertGreaterEqual(len(p1.purchases), 1)
            self.assertGreaterEqual(len(queries), 1)

            queries.clear()
            p2 = PurchaseList(c, u).select_from_type("single")
            self.assertEqual(len(p2.purchases), len(p1.purchases))
            data_queries = [q for q in queries if not q.lstrip().upper().startswith("PRAGMA")]
            self.assertEqual(len(data_queries), 0)

            PurchaseList.clear_cache()
            p3 = PurchaseList(c, u).select_from_type("single")
            self.assertEqual(len(p3.purchases), len(p1.purchases))
            self.assertGreaterEqual(len(queries), 1)


if __name__ == "__main__":
    unittest.main()
