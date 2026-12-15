import io
import json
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

import web.index
import web.login
from core.config_manager import Config
from core.constant import Constant
from core.init import DatabaseInit
from core.sql import Connect
from tools.create_user_cli import create_account
from web import admin_ops  # noqa: F401  (ensures import path used by operations)


class PlayerImportTests(unittest.TestCase):
    def setUp(self) -> None:
        web.login.web_login_limiter.storage.reset()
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
                "CREATE TABLE user_rating (user_id INTEGER, time INTEGER, rating_ptt REAL);"
            )
            conn.commit()
        self.pw1 = "test-only-pw-1"
        self.p1 = create_account(self.game_db, "ImportAlpha", self.pw1)
        self.p2 = create_account(self.game_db, "ImportBeta", "test-only-pw-2")
        self.uid = self.p1["user_id"]
        now_ms = int(time.time() * 1000)
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.executescript((SERVER_ROOT / "portal/studio.sql").read_text())
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, shiny_perfect_count, perfect_count,"
                " near_count, miss_count, time_played, best_clear_type, clear_type, rating, score_v2)"
                " VALUES (?, 'fractureray', 2, 9980000, 950, 1200, 2, 0, ?, 2, 2, 12.9, 0)",
                (self.uid, now_ms - 5000),
            )
            conn.execute(
                "INSERT INTO user_save VALUES (?,?,?,?,?,?,?,?,?,?)",
                (self.uid, json.dumps({"": [{"song_id": "fractureray", "difficulty": 2, "score": 9980000}]}),
                 json.dumps({"": [{"song_id": "fractureray", "difficulty": 2, "clear_type": 2}]}),
                 json.dumps({"": [{"song_id": "fractureray", "difficulty": 2, "grade": 6}]}),
                 json.dumps({"": []}), '{"val":"install-keep"}', '{"val":"device-keep"}',
                 json.dumps({"": []}), now_ms - 10000, "final-state"),
            )
            conn.execute("INSERT INTO user_item VALUES (?, 'fragment', 'fragment', 1234)", (self.uid,))
            conn.execute(
                "INSERT INTO login (access_token, user_id, login_time, login_ip, login_device)"
                " VALUES ('test-only-import-token', ?, ?, '10.0.0.9', 'TestPhone')",
                (self.uid, now_ms),
            )
            conn.commit()
        with closing(sqlite3.connect(self.log_db)) as conn:
            conn.execute(
                "INSERT INTO user_score (user_id, song_id, difficulty, time_played, score)"
                " VALUES (?, 'fractureray', 2, ?, 9980000)", (self.uid, int(time.time()) - 60),
            )
            conn.execute("INSERT INTO user_rating VALUES (?, ?, 12.8)", (self.uid, now_ms - 1000))
            conn.commit()

        self.orig_game = Constant.SQLITE_DATABASE_PATH
        self.orig_log = Constant.SQLITE_LOG_DATABASE_PATH
        self.orig_web = Config.ENABLE_WEB_ADMIN
        self.orig_user = Config.USERNAME
        self.orig_pass = Config.PASSWORD
        self.orig_secret = Config.SECRET_KEY
        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        Constant.SQLITE_LOG_DATABASE_PATH = str(self.log_db)
        Config.ENABLE_WEB_ADMIN = True
        Config.ENABLE_LEGACY_WEB_ADMIN = True
        Config.USERNAME = "admin"
        Config.PASSWORD = "test-only-admin-pw"
        Config.SECRET_KEY = "test-only-admin-secret"

        def _restore():
            Constant.SQLITE_DATABASE_PATH = self.orig_game
            Constant.SQLITE_LOG_DATABASE_PATH = self.orig_log
            Config.ENABLE_WEB_ADMIN = self.orig_web
            Config.USERNAME = self.orig_user
            Config.PASSWORD = self.orig_pass
            Config.SECRET_KEY = self.orig_secret
            web.login.web_login_limiter.storage.reset()

        self.addCleanup(_restore)
        p = patch("web.index.Connect", side_effect=lambda: Connect(str(self.game_db)))
        p.start()
        self.addCleanup(p.stop)
        app = Flask("import_test", template_folder=str(SERVER_ROOT / "templates"),
                    static_folder=str(SERVER_ROOT / "static"))
        app.config["SECRET_KEY"] = Config.SECRET_KEY
        app.register_blueprint(web.login.bp)
        app.register_blueprint(web.index.bp)
        self.client = app.test_client()
        resp = self.client.post("/web/login", data={"username": Config.USERNAME, "password": Config.PASSWORD})
        self.assertEqual(resp.status_code, 302)
        html = self.client.get("/web/status").get_data(as_text=True)
        self.token = re.search(r'name="csrf_token"\s+value="([^"]+)"', html).group(1)

    def _export(self):
        resp = self.client.post("/web/operations", data={"csrf_token": self.token, "action": "export", "uid": self.uid})
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()

    def _preview(self, payload, expect=200):
        resp = self.client.post(
            "/web/operations",
            data={"csrf_token": self.token, "action": "import",
                  "file": (io.BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8")), "player.json")},
            content_type="multipart/form-data",
        )
        self.assertEqual(resp.status_code, expect)
        if expect == 200:
            return re.search(r'name="digest" value="([a-f0-9]{64})"', resp.text).group(1)
        return None

    def _apply(self, digest, uid=None, expect=303):
        return self.client.post("/web/operations", data={
            "csrf_token": self.token, "action": "import-apply", "digest": digest,
            "uid": self.uid if uid is None else uid,
        })

    def test_roundtrip_restore(self):
        payload = self._export()
        self.assertNotIn("password", payload["user"])
        payload["best_score"][0]["score"] = 9995000
        payload["best_score"].append({"user_id": self.uid, "song_id": "newsong", "difficulty": 2, "score": 9850000})
        payload["user"]["name"] = "ImportAlphaX"
        payload["user"]["ticket"] = 77
        payload["user_item"] = []
        payload["user_score"].append({"user_id": self.uid, "song_id": "newsong", "difficulty": 2,
                                      "time_played": int(time.time()), "score": 9850000})
        digest = self._preview(payload)
        with closing(sqlite3.connect(self.game_db)) as db:
            before = db.execute("SELECT score FROM best_score WHERE song_id='fractureray'").fetchone()[0]
        self.assertEqual(before, 9980000)  # preview must not write
        self.assertEqual(self._apply(digest).status_code, 303)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertEqual(db.execute("SELECT score FROM best_score WHERE song_id='fractureray'").fetchone()[0], 9995000)
            self.assertEqual(db.execute("SELECT score FROM best_score WHERE song_id='newsong'").fetchone()[0], 9850000)
            self.assertEqual(db.execute("SELECT name, ticket FROM user WHERE user_id=?", (self.uid,)).fetchone(), ("ImportAlphaX", 77))
            self.assertEqual(db.execute("SELECT count(*) FROM user_item WHERE user_id=?", (self.uid,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM login WHERE user_id=?", (self.uid,)).fetchone()[0], 0)
            save = db.execute("SELECT installid_data, devicemodelname_data, scores_data FROM user_save WHERE user_id=?", (self.uid,)).fetchone()
            self.assertEqual(save[0], '{"val":"install-keep"}')
            self.assertEqual(save[1], '{"val":"device-keep"}')
            self.assertEqual(json.loads(save[2])[""][0]["score"], 9980000)  # save untouched unless edited
        with closing(sqlite3.connect(self.log_db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM user_score WHERE user_id=?", (self.uid,)).fetchone()[0], 2)
        # staging file removed after apply; replaying the same digest fails
        self.assertEqual(self._apply(digest).status_code, 303)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertEqual(db.execute("SELECT ticket FROM user WHERE user_id=?", (self.uid,)).fetchone()[0], 77)

    def test_rejects_bad_payloads(self):
        base = self._export()
        bad_versions = []
        p = json.loads(json.dumps(base)); p["version"] = 2; bad_versions.append(p)
        p = json.loads(json.dumps(base)); del p["user"]; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["user"]["user_id"] = 999999; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["evil_table"] = []; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["best_score"][0]["evil_col"] = 1; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["best_score"][0]["user_id"] = self.p2["user_id"]; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["best_score"][0]["score"] = 99999999; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["best_score"][0]["difficulty"] = 9; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["user"]["user_code"] = "12345"; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["user"]["name"] = "ImportBeta"; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["user"]["user_code"] = self.p2["user_code"]; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["user_save"][0]["scores_data"] = "not-json"; bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["user_save"].append(dict(p["user_save"][0])); bad_versions.append(p)
        p = json.loads(json.dumps(base)); p["user_item"][0]["amount"] = {"base64": "!!!"}; bad_versions.append(p)
        for idx, payload in enumerate(bad_versions):
            with self.subTest(case=idx):
                self._preview(payload, expect=303)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertEqual(db.execute("SELECT name FROM user WHERE user_id=?", (self.uid,)).fetchone()[0], "ImportAlpha")

    def test_rejects_unknown_log_column(self):
        # Log tables must be whitelisted against the log DB too; payload keys are
        # interpolated into the INSERT statement as identifiers.
        payload = self._export()
        self.assertTrue(payload["user_score"], "fixture should include log rows")
        payload["user_score"][0]['evil") VALUES(1);--'] = 1
        self._preview(payload, expect=303)
        with closing(sqlite3.connect(self.log_db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM user_score WHERE user_id=?", (self.uid,)).fetchone()[0], 1)

    def test_staging_dir_entry_cap(self):
        from portal import player_import as PI
        staging = PI._staging_dir()
        original = PI.MAX_STAGED_FILES
        self.addCleanup(setattr, PI, "MAX_STAGED_FILES", original)
        PI.MAX_STAGED_FILES = 3
        base = self._export()
        for i in range(5):
            payload = json.loads(json.dumps(base))
            payload["user"]["ticket"] = 100 + i
            self._preview(payload)
        self.assertLessEqual(len(list(staging.glob("*.json"))), 3)

    def test_stale_preview_and_tamper(self):
        payload = self._export()
        payload["user"]["ticket"] = 5
        digest = self._preview(payload)
        with closing(sqlite3.connect(self.game_db)) as db:
            db.execute("UPDATE user SET ticket=9 WHERE user_id=?", (self.uid,))
            db.commit()
        self.assertEqual(self._apply(digest).status_code, 303)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertEqual(db.execute("SELECT ticket FROM user WHERE user_id=?", (self.uid,)).fetchone()[0], 9)
        self.assertEqual(self._apply("0" * 64).status_code, 303)
        self.assertEqual(self._apply(digest, uid=self.p2["user_id"]).status_code, 303)

    def test_requires_csrf_and_login(self):
        payload = self._export()
        resp = self.client.post(
            "/web/operations",
            data={"action": "import", "file": (io.BytesIO(json.dumps(payload).encode()), "p.json")},
            content_type="multipart/form-data",
        )
        self.assertEqual(resp.status_code, 403)
        fresh = Flask("import_anon", template_folder=str(SERVER_ROOT / "templates"), static_folder=str(SERVER_ROOT / "static"))
        fresh.config["SECRET_KEY"] = Config.SECRET_KEY
        fresh.register_blueprint(web.login.bp)
        fresh.register_blueprint(web.index.bp)
        anon = fresh.test_client()
        resp = anon.post(
            "/web/operations",
            data={"action": "import", "file": (io.BytesIO(json.dumps(payload).encode()), "p.json")},
            content_type="multipart/form-data",
        )
        self.assertIn(resp.status_code, (302, 401, 403))

    def test_save_delete_and_recreate(self):
        original = self._export()
        payload = json.loads(json.dumps(original))
        payload["user_save"] = []
        digest = self._preview(payload)
        self.assertEqual(self._apply(digest).status_code, 303)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM user_save WHERE user_id=?", (self.uid,)).fetchone())
        digest = self._preview(original)
        self.assertEqual(self._apply(digest).status_code, 303)
        with closing(sqlite3.connect(self.game_db)) as db:
            row = db.execute("SELECT installid_data, devicemodelname_data, createdAt FROM user_save WHERE user_id=?", (self.uid,)).fetchone()
            self.assertEqual(row[0], '{"val":""}')
            self.assertEqual(row[1], '{"val":""}')
            self.assertIsNotNone(row[2])


if __name__ == "__main__":
    unittest.main()