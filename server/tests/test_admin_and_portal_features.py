import hashlib
import io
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

import main as server_main
import portal
import web.index
import web.login
from core import maintenance
from core.config_manager import Config
from core.constant import Constant
from core.init import DatabaseInit
from core.sql import Connect
from portal.auth import PORTAL_CSRF_HEADER, clear_all_sessions, create_session
from tools.create_user_cli import create_account
from web import admin_ops


class AdminAndPortalFeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_all_sessions()
        maintenance.reset_cache()
        web.login.web_login_limiter.storage.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game_db = root / "arcaea_database.db"
        self.log_db = root / "arcaea_log.db"
        self.cache_dir = root / "portal_cache"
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
        self.pw2 = "test-only-pw-2"
        self.p1 = create_account(self.game_db, "FeatAlpha", self.pw1)
        self.p2 = create_account(self.game_db, "FeatBeta", self.pw2)
        self.p3 = create_account(self.game_db, "FeatHidden", "test-only-pw-3")

        now_ms = int(time.time() * 1000)
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.execute(
                "UPDATE user SET rating_ptt = 1280, character_id = 0, is_profile_public = 1, is_hide_rating = 0 WHERE user_id = ?",
                (self.p1["user_id"],),
            )
            conn.execute(
                "UPDATE user SET rating_ptt = 1190, character_id = 0, is_profile_public = 1, is_hide_rating = 0 WHERE user_id = ?",
                (self.p2["user_id"],),
            )
            conn.execute(
                "UPDATE user SET rating_ptt = 1350, is_profile_public = 1, is_hide_rating = 1 WHERE user_id = ?",
                (self.p3["user_id"],),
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
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, time_played, best_clear_type, clear_type, rating, score_v2) "
                "VALUES (?, 'fractureray', 2, 9980000, 950, 1200, 2, 0, ?, 2, 2, 12.9, 0)",
                (self.p1["user_id"], now_ms - 5000),
            )
            conn.execute(
                "INSERT INTO best_score (user_id, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, time_played, best_clear_type, clear_type, rating, score_v2) "
                "VALUES (?, 'fractureray', 2, 9910000, 800, 1190, 8, 4, ?, 1, 1, 12.1, 0)",
                (self.p2["user_id"], now_ms - 4000),
            )
            conn.execute(
                "INSERT INTO login (access_token, user_id, login_time, login_ip, login_device) "
                "VALUES ('test-only-raw-game-token', ?, ?, '10.0.0.1', 'iPhone15')",
                (self.p1["user_id"], now_ms - 1000),
            )
            conn.execute(
                "INSERT INTO redeem (code, type) VALUES ('ARCLIGHT500', 1)"
            )
            conn.execute(
                "INSERT INTO redeem_item (code, item_id, type, amount) VALUES ('ARCLIGHT500', 'fragment', 'fragment', 500)"
            )
            conn.commit()

        with closing(sqlite3.connect(self.log_db)) as conn:
            conn.execute(
                "INSERT INTO user_rating (user_id, time, rating_ptt) VALUES (?, ?, 12.50)",
                (self.p1["user_id"], now_ms - 86400000),
            )
            conn.execute(
                "INSERT INTO user_rating (user_id, time, rating_ptt) VALUES (?, ?, 12.80)",
                (self.p1["user_id"], now_ms - 1000),
            )
            conn.execute(
                "INSERT INTO user_score (user_id, song_id, difficulty, time_played, score, shiny_perfect_count, perfect_count, near_count, miss_count, health, modifier, clear_type, rating) "
                "VALUES (?, 'fractureray', 2, ?, 9980000, 950, 1200, 2, 0, 100, 0, 2, 12.9)",
                (self.p1["user_id"], now_ms - 5000),
            )
            conn.commit()

        self.orig_game = Constant.SQLITE_DATABASE_PATH
        self.orig_log = Constant.SQLITE_LOG_DATABASE_PATH
        self.orig_enable_web = Config.ENABLE_WEB_ADMIN
        self.orig_enable_portal = Config.ENABLE_PLAYER_PORTAL
        self.orig_user = Config.USERNAME
        self.orig_pass = Config.PASSWORD
        self.orig_secret = Config.SECRET_KEY

        Constant.SQLITE_DATABASE_PATH = str(self.game_db)
        Constant.SQLITE_LOG_DATABASE_PATH = str(self.log_db)
        Config.ENABLE_WEB_ADMIN = True
        Config.ENABLE_LEGACY_WEB_ADMIN = True
        Config.ENABLE_PLAYER_PORTAL = True
        Config.USERNAME = "admin"
        Config.PASSWORD = "test-only-admin-pw"
        Config.SECRET_KEY = "test-only-admin-secret"

        def _restore() -> None:
            Constant.SQLITE_DATABASE_PATH = self.orig_game
            Constant.SQLITE_LOG_DATABASE_PATH = self.orig_log
            Config.ENABLE_WEB_ADMIN = self.orig_enable_web
            Config.ENABLE_PLAYER_PORTAL = self.orig_enable_portal
            Config.USERNAME = self.orig_user
            Config.PASSWORD = self.orig_pass
            Config.SECRET_KEY = self.orig_secret
            maintenance.reset_cache()
            clear_all_sessions()
            web.login.web_login_limiter.storage.reset()

        self.addCleanup(_restore)

    def _make_web_client(self):
        game_db_str = str(self.game_db)
        p = patch("web.index.Connect", side_effect=lambda: Connect(game_db_str))
        p.start()
        self.addCleanup(p.stop)

        app = Flask(
            "web_feat_test",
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

    def _make_portal_client(self):
        app = Flask("portal_feat_test")
        app.register_blueprint(
            portal.create_blueprint(
                game_db_path=self.game_db,
                log_db_path=self.log_db,
                asset_root=SERVER_ROOT / "assets",
                cache_dir=self.cache_dir,
            )
        )
        return app.test_client()

    @staticmethod
    def _get_csrf(client) -> str:
        html = client.get("/web/status").get_data(as_text=True)
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        assert m is not None
        return m.group(1)

    def test_studio(self):
        with closing(sqlite3.connect(self.game_db)) as db:
            db.executescript((SERVER_ROOT / "portal/studio.sql").read_text())
            db.execute("INSERT INTO friend(user_id_me,user_id_other) VALUES(?,?)", (self.p1["user_id"],self.p3["user_id"]))
            db.commit()
            before = db.execute("SELECT * FROM best_score").fetchall()
        client = self._make_portal_client()
        url = "/portal/api/studio"
        self.assertEqual(client.get(url).status_code,401)
        csrf = client.post("/portal/api/auth/login",json={"username":"FeatAlpha","password":self.pw1}).get_json()["csrf"]
        data = client.get(url).get_json()
        self.assertEqual(len(data["friends"]), 1)
        self.assertIsNone(data["friends"][0]["ptt"])
        with closing(sqlite3.connect(self.log_db)) as logs:
            logs.executemany("INSERT INTO user_score(user_id,song_id,difficulty,time_played,score) VALUES(?,?,?,?,?)",
                             [(self.p3["user_id"],"test",2,t,score) for t,score in enumerate((9000000,9500000,9500000),1)])
            logs.commit()
        feed = client.get(url+"/log?mode=friends").get_json()["feed"]
        self.assertEqual([r["record"] for r in feed],[False, True, False])
        self.assertNotIn("ptt",feed[0])
        with closing(sqlite3.connect(self.game_db)) as db:
            db.execute("UPDATE user SET is_profile_public=0 WHERE user_id=?", (self.p3["user_id"],))
            db.commit()
        self.assertFalse(client.get(url).get_json()["friends"])
        self.assertTrue(data["charts"])
        self.assertNotIn("plays",data)
        self.assertTrue(client.get(url+"/log?mode=export").get_json()["plays"])
        self.assertTrue(client.get(url+"/log?mode=count").get_json()["count"])
        self.assertEqual(client.get(url+"/log?mode=friends").get_json()["feed"],[])
        self.assertEqual(client.get(url+"/log?mode=report&period=2026").status_code,200)
        self.assertTrue(client.get("/portal/api/health").get_json()["database"])
        sim = client.get(url+"?score=10000000&simulate=1").get_json()
        for c in sim["charts"]:
            self.assertAlmostEqual(c["predicted"], c["cc"]+2.2)
            self.assertGreaterEqual(c["after"], sim["current"])
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertEqual(before,db.execute("SELECT * FROM best_score").fetchall())
        form = {"bio":"Test","palette":"sky","badge":"PM"}
        self.assertEqual(client.post(url+"/profile",json=form).status_code,403)
        self.assertEqual(client.post(url+"/profile",json=form,headers={"X-Portal-CSRF":csrf}).status_code,200)
        self.assertEqual(client.get(url).get_json()["profile"],form)

    def test_inbox_export_and_batches(self):
        from core.sql import MemoryDatabase
        MemoryDatabase()
        a, b = self.p1["user_id"], self.p2["user_id"]
        with closing(sqlite3.connect(self.game_db)) as db, db:
            db.executescript((SERVER_ROOT / "portal/studio.sql").read_text())
            db.execute("INSERT OR IGNORE INTO friend VALUES(?,?)",(b,a))
            db.execute("DELETE FROM friend WHERE user_id_me=? AND user_id_other=?",(a,b))
        web = self._make_web_client()
        token = self._get_csrf(web)
        def post(action, **fields):
            return web.post("/web/operations",data=dict(csrf_token=token,action=action,**fields))
        self.assertEqual(post("invite",count=1,invite_nonce="a"*32,hours=721).status_code,400)
        issued = post("invite",count=2,invite_nonce="a"*32,hours=2,label="测试组")
        self.assertIn("测试组",issued.text)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertAlmostEqual(db.execute("SELECT expires FROM portal_invite").fetchone()[0],time.time()+7200,delta=5)
        export = post("export",uid=a).get_json()
        self.assertEqual(export["user"]["user_id"],a)
        self.assertNotIn("password",export["user"])
        self.assertTrue(all(r["user_id"]==a for r in export["user_score"]))
        post("notice",body="测试通知")
        client = self._make_portal_client()
        url = "/portal/api/messages"
        self.assertEqual(client.get(url).status_code,401)
        csrf = client.post("/portal/api/auth/login",json={"username":"FeatAlpha","password":self.pw1}).get_json()["csrf"]
        with Connect(in_memory=True) as c:
            c.execute("INSERT INTO notification VALUES(?,900,'room_inv','secret',?,?,?)",(a,b,"Beta",int(time.time()*1000)))
        for _ in range(2):
            result = client.get(url).get_json()
            self.assertEqual(result["notices"][0][1],"测试通知")
            self.assertEqual(result["invites"][0][0],"Beta")
            self.assertIn(b,[r[0] for r in result["friends"]])
        with Connect(in_memory=True) as c:
            c.execute("DELETE FROM notification WHERE id=900 AND user_id=?",(a,))
        path = url+"/follow/"+str(b)
        self.assertEqual(client.post(path).status_code,403)
        self.assertEqual(client.post(path,headers={PORTAL_CSRF_HEADER:csrf}).status_code,200)
        self.assertNotIn(b,[r[0] for r in client.get(url).get_json()["friends"]])

    def test_performance_page(self):
        from portal.performance import Measurements
        from portal import telemetry
        client = self._make_web_client()
        metrics = Measurements()
        now = int(time.time())
        metrics.rows.extend([(time.monotonic(), "GET /health", i, 500 if i==20 else 200) for i in range(1,21)])
        row = metrics.summary()[0]
        self.assertEqual((row["p50"],row["p95"],row["errors"]),(10,19,1))
        with closing(sqlite3.connect(self.log_db)) as db, db:
            db.execute("CREATE TABLE resources(ts,total,idle,cpu,memory,disk)")
            db.executemany("INSERT INTO resources VALUES(?,1,1,20,50,40)",[(now-360,),(now,)])
        with patch.object(telemetry,"DB",self.log_db),patch("portal.performance.measurements",metrics):
            result = client.get("/web/performance")
            self.assertIn("GET /health", result.text)
            self.assertIn("<polyline", result.text)
            self.assertIn("no-store",result.headers["Cache-Control"])
            self.assertEqual(client.get("/web/performance?hours=2").status_code,400)

    def test_linkplay_join_tokens(self):
        client = self._make_portal_client()
        room = dict(room_code="ABC123",players=[{"name":"Host"}],share_token="AbCdEf1234",state=1,is_public=False)
        variants = [{}, {"state":0}, {"state":2}, {"state":3}, {"is_public":True},
                    {"player_count":4}, {"players":[]}, {"share_token":"bad/token!"}, {"share_token":None}]
        with patch.object(Config,"LINKPLAY_HOST","localhost"), patch.object(Config,"LINKPLAY_TCP_PORT",10901), \
                patch("core.linkplay.RemoteMultiPlayer.get_rooms",return_value={"rooms":[room | v for v in variants]}):
            response = client.get("/portal/api/linkplay/rooms")
        self.assertIn("no-store",response.headers["Cache-Control"])
        rooms = response.get_json()["rooms"]
        self.assertEqual([r["share_token"] for r in rooms],["AbCdEf1234"]*3+[None]*6)
        self.assertTrue(rooms[4]["is_public"])

    def test_reverse_cloud_preview_and_write(self):
        import json
        client = self._make_web_client()
        path = "/web/sync-best-to-cloud"
        uid = self.p1["user_id"]
        token = self._get_csrf(client)
        data = {"name":"FeatAlpha","csrf_token":token}
        self.assertEqual(client.post(path, data={"name":"FeatAlpha"}).status_code,403)
        self.assertEqual(client.post(path, data=data).status_code,303)
        other = dict(song_id="local",difficulty=1,score=42)
        old = dict(song_id="fractureray",difficulty=2,score=9999999,extra=123)
        with closing(sqlite3.connect(self.game_db)) as db:
            db.execute("INSERT INTO user_save VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (uid,json.dumps({"":[other,old]}),json.dumps({"":[]}),json.dumps({"":[]}),"unlock","install","device","story",123,"final"))
            db.execute("INSERT INTO best_score(user_id,song_id,difficulty,score,best_clear_type) VALUES(?,?,?,?,?)",
                       (uid,"extra",1,9000000,4))
            db.commit()
            def snapshot():
                return db.execute("SELECT * FROM user_save WHERE user_id=?",(uid,)).fetchone()
            def preview():
                response = client.post(path,data=data)
                self.assertEqual(response.status_code,200)
                self.assertIn("9999999 → 9980000",response.text)
                return re.search('name="digest" value="([a-f0-9]+)"',response.text)[1]
            before = snapshot()
            digest = preview()
            self.assertEqual(snapshot(),before)
            db.execute("UPDATE best_score SET score=9100000 WHERE song_id='extra'")
            db.commit()
            form = dict(action="apply",csrf_token=token,user_code=db.execute("SELECT user_code FROM user WHERE user_id=?",(uid,)).fetchone()[0])
            client.post(path,data=dict(form,digest=digest))
            self.assertEqual(snapshot(),before)
            self.assertEqual(client.post(path,data=dict(form,digest=preview())).status_code,303)
            after = snapshot()
            self.assertEqual(after[4:8],before[4:8])
            self.assertEqual(after[9],before[9])
            self.assertGreater(after[8],int(time.time()*1000)-60000)
            grades = {r["song_id"]:r["grade"] for r in json.loads(after[3])[""]}
            self.assertEqual(grades,{"fractureray":6,"extra":2})
            self.assertTrue(all(set(r)=={"song_id","difficulty","grade"} for r in json.loads(after[3])[""]))
            scores = json.loads(after[1])[""]
            self.assertEqual(scores[0],other)
            self.assertEqual(scores[1]["score"],9980000)
            self.assertEqual(scores[1]["extra"],123)
            self.assertEqual(scores[2]["score"],9100000)
            self.assertEqual({r["song_id"]:r["clear_type"] for r in json.loads(after[2])[""]}["extra"],4)
            self.assertEqual(client.post(path,data=data).status_code,303)
            self.assertEqual(snapshot(),after)
            db.execute("UPDATE best_score SET score=9990000 WHERE song_id='extra'")
            db.commit()
            resp = client.post(path,data=data)
            self.assertEqual(resp.status_code,200)
            self.assertIn("评级更新 1",resp.text)
            self.assertIn("B → EX+",resp.text)
            digest2 = re.search('name="digest" value="([a-f0-9]+)"',resp.text)[1]
            self.assertEqual(digest2,re.search('name="digest" value="([a-f0-9]+)"',client.post(path,data=data).text)[1])
            db.execute("UPDATE user_save SET scores_data='invalid' WHERE user_id=?",(uid,))
            db.commit()
            self.assertEqual(client.post(path,data=data).status_code,303)
            self.assertEqual(snapshot()[1],"invalid")

    def test_qq_personal_scores(self):
        from portal.qq_membership import identity_for
        from portal.qq_tools import score_reply
        import base64
        key, qq = b"fixture", "123456"
        ident = identity_for(key, qq)
        uid = self.p1["user_id"]
        with closing(sqlite3.connect(self.game_db)) as db:
            db.executescript((SERVER_ROOT / "portal/studio.sql").read_text())
            db.execute("INSERT INTO portal_qq_invite VALUES(?,?,?, ?,1)", (ident,"nonce","digest",uid))
            db.execute("INSERT INTO portal_qq_state(identity) VALUES(?)", (ident,))
            db.execute("UPDATE user SET is_hide_rating=1,is_profile_public=0 WHERE user_id=?", (uid,))
            db.commit()
            def ask(command):
                return score_reply(self.game_db, key, qq, command)
            self.assertIn("未绑定",score_reply(self.game_db,key,"654321","/PTT"))
            self.assertIn("12.80",ask("/PTT"))
            self.assertIn("暂无",ask("/最近"))
            db.execute("UPDATE user SET song_id='fractureray',difficulty=2,score=9980000,time_played=? WHERE user_id=?",
                       (int(time.time()*1000),uid))
            db.commit()
            self.assertIn("9,980,000",ask("/最近"))
            picture = ask("/B50")
            self.assertEqual(picture[0]["type"], "image")
            self.assertTrue(base64.b64decode(picture[0]["data"]["file"][9:]).startswith(bytes([255,216])))
            db.execute("UPDATE portal_qq_state SET paused=1")
            db.commit()
            self.assertIn("暂停",ask("/PTT"))

    def test_qq_grace_and_restore(self):
        from portal.qq_membership import reconcile, identity_for
        from core.user import UserAuth, UserLogin
        from core.error import UserBan, NoAccess
        from core.qq_access import suspended
        key, qq = b"fixture", "123456"
        ident = identity_for(key, qq)
        uid = self.p1["user_id"]
        with closing(sqlite3.connect(self.game_db)) as db:
            db.executescript((SERVER_ROOT / "portal/studio.sql").read_text())
            db.execute("INSERT INTO portal_qq_invite VALUES(?,?,?, ?,1)", (ident,"nonce","digest",uid))
            db.execute("INSERT INTO login VALUES(?,?,1,'ip','dev')", ("test-group-token",uid))
            db.commit()
            game = UserAuth(db.cursor())
            game.token = "test-group-token"
            self.assertEqual(game.token_get_id(), uid)
            scores = db.execute("SELECT * FROM best_score").fetchall()
            portal_client = self._make_portal_client()
            credentials = {"username":"FeatAlpha","password":self.pw1}
            login = "/portal/api/auth/login"
            self.assertEqual(portal_client.post(login,json=credentials).status_code,200)
            def sync(t, roster):
                return reconcile(self.game_db, key, roster, now=t)
            self.assertEqual(reconcile(self.game_db,key,departed=ident,now=100),400)
            self.assertEqual(sync(399,set()),400)
            self.assertFalse(suspended(db,uid))
            self.assertIsNone(sync(399,{qq}))
            self.assertEqual(sync(500,set()),800)
            self.assertEqual(sync(799,set()),800)
            self.assertIsNone(sync(800,set()))
            self.assertTrue(suspended(db,uid))
            with self.assertRaises(NoAccess):
                game.token_get_id()
            with self.assertRaises(UserBan):
                UserLogin(db.cursor()).login("FeatAlpha",self.pw1)
            self.assertFalse(portal_client.get("/portal/api/me").get_json()["authenticated"])
            self.assertEqual(portal_client.post(login,json=credentials).status_code,403)
            client = self._make_web_client()
            path = "/web/qq-members"
            self.assertIn("已暂停",client.get(path).text)
            csrf = self._get_csrf(client)
            def change(action):
                self.assertEqual(client.post(path,data=dict(action=action,identity=ident,csrf_token=csrf)).status_code,303)
            change("release")
            sync(999,set())
            self.assertFalse(suspended(db,uid))
            sync(1000,{qq})
            change("allow")
            self.assertIsNone(sync(1100,set()))
            change("remove")
            self.assertEqual(sync(1101,set()),1401)
            change("disable")
            self.assertIsNone(sync(1500,set()))
            change("enable")
            self.assertEqual(sync(1501,set()),1801)
            sync(1801,set())
            self.assertTrue(suspended(db,uid))
            db.execute("UPDATE user SET ban_flag='1:9999999999999' WHERE user_id=?",(uid,))
            db.commit()
            sync(1802,{qq})
            self.assertFalse(suspended(db,uid))
            self.assertEqual(portal_client.post(login,json=credentials).get_json()["error"],"account_banned")
            self.assertEqual(db.execute("SELECT * FROM best_score").fetchall(),scores)

    def test_qq_invitation(self):
        from portal.qq_invites import handle_command
        with closing(sqlite3.connect(self.game_db)) as db:
            db.executescript((SERVER_ROOT / "portal/studio.sql").read_text())
        def call(cmd, uid="123456"):
            return handle_command(self.game_db, b"local-fixture", uid, cmd, "https://example.org")
        first = call("/申请邀请码")
        self.assertEqual(first, call("/我的邀请码"))
        self.assertNotEqual(first, call("/申请邀请码", "234567"))
        code = first.split("#invite=")[1].splitlines()[0]
        client = self._make_portal_client()
        data = dict(code=code, name="QQPlayer", password="x")
        self.assertEqual(client.post("/portal/api/join", json=data).status_code, 400)
        self.assertEqual(call("/申请邀请码"), first)
        data["password"] = self.pw2
        self.assertEqual(client.post("/portal/api/join", json=data).status_code, 200)
        self.assertIn("QQPlayer", call("/我的绑定"))
        self.assertNotIn("#invite", call("/申请邀请码"))
        self.assertEqual(client.post("/portal/api/join", json=data).status_code, 400)
        with closing(sqlite3.connect(self.game_db)) as db, db:
            db.execute("UPDATE portal_invite SET expires=0")
        self.assertNotIn("#invite", call("/我的邀请码", "234567"))
        self.assertIn("#invite", call("/申请邀请码", "234567"))

    def test_operations_invite(self):
        with closing(sqlite3.connect(self.game_db)) as db:
            db.executescript((SERVER_ROOT / "portal/studio.sql").read_text())
        web_client = self._make_web_client()
        client = self._make_portal_client()
        ops = "/web/operations"
        csrf = self._get_csrf(web_client)
        self.assertEqual(web_client.post(ops,data={"action":"invite"}).status_code,403)
        form = {"action":"invite","csrf_token":csrf,"invite_nonce":"b"*32,"count":3}
        for invalid in (0,101,"1.5","abc"):
            self.assertEqual(web_client.post(ops,data={**form,"count":invalid}).status_code,400)
        response = web_client.post(ops,data=form)
        self.assertEqual(web_client.post(ops,data=form).status_code,303)
        self.assertEqual(response.status_code,200)
        codes = re.search(r'id="invite-codes"[^>]*>([^<]+)</textarea>',response.text).group(1).splitlines()
        self.assertEqual(len(set(codes)),3)
        self.assertIn("no-store",response.headers["Cache-Control"])
        code = codes[0]
        data = {"code":code,"name":"TestJoined","password":"x"}
        self.assertEqual(client.post("/portal/api/join",json=data).status_code,400)
        data["password"] = self.pw2
        self.assertEqual(client.post("/portal/api/join",json=data).status_code,200)
        data["name"] = "Another"
        self.assertEqual(client.post("/portal/api/join",json=data).status_code,400)
        self.assertEqual(web_client.post(ops,data={"action":"news","body":"Hello","csrf_token":csrf}).status_code,303)
        self.assertEqual(client.get("/portal/api/news").get_json()["body"],"Hello")
        self.assertIn("TestJoined", web_client.get(ops).text)
        other = web_client.post(ops,data={**form,"invite_nonce":"c"*32,"count":100})
        self.assertIn("已生成 100 个",other.text)
        self.assertNotIn(code,other.text)
        self.assertEqual(web_client.post(ops,data={"action":"revoke","batch_id":"b"*32,"csrf_token":csrf}).status_code,303)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM portal_invite").fetchone()[0],100)
            self.assertEqual(db.execute("SELECT count(*) FROM portal_invite_history WHERE state='已撤销'").fetchone()[0],2)
        self.assertIn("已使用 1",web_client.get(ops).text)
        digest = re.search(r'name="digest" value="([a-f0-9]{64})"',other.text).group(1)
        self.assertEqual(web_client.post(ops,data={"action":"revoke","digest":digest,"csrf_token":csrf}).status_code,303)
        self.assertIn("已撤销",web_client.get(ops).text)
        form = {"action":"gift","nonce":"a"*32,"csrf_token":csrf,"players":[self.p1["user_id"],self.p2["user_id"]],"amount":3,"confirm":1}
        for _ in range(2):
            self.assertEqual(web_client.post(ops,data=form).status_code,303)
        with closing(sqlite3.connect(self.game_db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM portal_batch").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM user_present WHERE present_id LIKE 'admin_frag_%'").fetchone()[0],2)

    def test_portal_admin_access(self):
        uid = self.p1["user_id"]
        other = self.p2["user_id"]
        with closing(sqlite3.connect(self.game_db)) as conn:
            conn.executescript((SERVER_ROOT / "portal/studio.sql").read_text())
            conn.executescript((SERVER_ROOT / "portal/admin.sql").read_text())
            conn.execute("INSERT INTO portal_admin VALUES (?, 'super')", (uid,))
            conn.commit()
        db_patch = patch("web.index.Connect", side_effect=lambda: Connect(str(self.game_db)))
        db_patch.start()
        self.addCleanup(db_patch.stop)
        app = Flask("combined", template_folder=str(SERVER_ROOT / "templates"),
                    static_folder=str(SERVER_ROOT / "static"))
        app.config.update(TESTING=True, SECRET_KEY=Config.SECRET_KEY)
        app.register_blueprint(web.login.bp)
        app.register_blueprint(web.index.bp)
        app.register_blueprint(portal.create_blueprint(game_db_path=self.game_db))
        path = "/portal/api/admin/web/"
        client = app.test_client()
        self.assertEqual(client.get(path).status_code, 401)
        self.assertEqual(client.get(path+"performance").status_code, 401)
        self.assertEqual(client.get(path+"login").status_code, 404)

        def login(c, name, password):
            return c.post("/portal/api/auth/login", json={"username": name, "password": password}).get_json()

        data = login(client, "FeatAlpha", self.pw1)
        self.assertEqual(data["user"]["portal_role"], "super")
        csrf = data["csrf"]
        home = client.get(path)
        self.assertEqual(home.status_code, 200)
        self.assertIn(path+"permissions", home.text)
        self.assertIn(path+"qq-members", home.text)
        self.assertIn(csrf, client.get(path+"qq-members").text)
        self.assertEqual(client.post(path+"qq-members", data={"action":"disable"}).status_code,403)
        self.assertEqual(client.post(path+"qq-members", data={"action":"disable","csrf_token":csrf}).status_code,303)
        for route in ["permissions", "allplayer", "allsong", "create-player", "allredeem", "status", "performance"]:
            result = client.get(path+route)
            self.assertEqual(result.status_code, 200, route)
            self.assertNotIn('action="/web/', result.text)
        self.assertIn(csrf, client.get(path+"create-player").text)
        self.assertIn(path+"player/", client.get(path+"quick-jump?q=FeatBeta").location)
        self.assertNotIn('href="/web/', home.text)
        detail = client.get(path+f"player/{other}").text
        self.assertIn(csrf, detail)
        self.assertIn('id="collection"', detail)
        self.assertIn('id="find-content"', detail)
        self.assertEqual(client.get("/web/").status_code, 302)
        staff = app.test_client()
        login(staff, "FeatBeta", self.pw2)
        self.assertEqual(staff.get(path).status_code, 403)
        url = path+"permissions"
        self.assertEqual(client.post(url, data={"role":"admin", "user_id":other}).status_code, 403)
        form = {"csrf_token":csrf, "role":"admin", "user_id":other}
        self.assertEqual(client.post(url, data=form).status_code, 303)
        self.assertEqual(staff.get(path).status_code, 401)
        token = login(staff, "FeatBeta", self.pw2)["csrf"]
        self.assertEqual(staff.get(path).status_code, 200)
        for target in ["operations", "qq-members", "permissions", "status", f"player/{uid}"]:
            self.assertEqual(staff.get(path+target).status_code, 403)
        resp = staff.post(path+"operations", data={"action": "import", "csrf_token": token,
                          "file": (io.BytesIO(b"{}"), "p.json")}, content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 403)
        resp = client.post(path+"operations", data={"action": "import", "csrf_token": csrf,
                           "file": (io.BytesIO(b"{}"), "p.json")}, content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(staff.post(path+f"player/{uid}/password", data={"csrf_token":token}).status_code, 403)
        self.assertEqual(staff.post(path+f"player/{self.p3['user_id']}/profile",
                                    data={"csrf_token":token, "role_id":"system"}).status_code, 403)
        self.assertEqual(client.post(url, data={**form, "role":"player"}).status_code, 303)
        self.assertEqual(staff.get(path).status_code, 401)
        self.assertEqual(client.post(url, data={**form, "user_id":uid}).status_code, 400)

    def test_maintenance_mode_blocks_game_and_allows_admin_and_portal(self):
        with closing(sqlite3.connect(self.game_db)) as conn:
            maintenance.set_state(conn.cursor(), True, "Scheduled upgrade")
            conn.commit()

        client = server_main.app.test_client()
        blocked = client.post("/auth/login")
        self.assertEqual(blocked.status_code, 503)
        self.assertEqual(blocked.get_json()["error_code"], 2)

        allowed_info = client.get("/game/info")
        self.assertEqual(allowed_info.status_code, 200)

        allowed_portal = client.get("/portal/api/me")
        self.assertEqual(allowed_portal.status_code, 200)

        # Persistence reload from DB
        maintenance.reset_cache()
        self.assertFalse(maintenance.is_enabled())
        with closing(sqlite3.connect(self.game_db)) as conn:
            st = maintenance.load_from_db(conn.cursor())
        self.assertTrue(st["enabled"])
        self.assertEqual(st["message"], "Scheduled upgrade")

    def test_admin_sessions_page_lists_portal_sessions(self):
        """Guard: the sessions page used to swallow an ImportError for a non-existent
        `list_active_sessions` symbol, so the portal list was silently always empty."""
        clear_all_sessions()
        self.addCleanup(clear_all_sessions)
        create_session(self.p1["user_id"], "203.0.113.9", "PortalTestUA/1.0")

        with closing(sqlite3.connect(self.game_db)) as conn:
            data = admin_ops.list_active_sessions(conn, "")

        portal_list = data["portal_sessions"]
        self.assertEqual(len(portal_list), 1, portal_list)
        entry = portal_list[0]
        self.assertEqual(entry["user_id"], self.p1["user_id"])
        self.assertEqual(entry["name"], "FeatAlpha")
        self.assertEqual(entry["ip"], "203.0.113.9")
        self.assertEqual(entry["user_agent"], "PortalTestUA/1.0")
        self.assertNotEqual(entry["created_at"], "—")
        self.assertNotEqual(entry["expires_at"], "—")

        # search filter must keep working on the portal rows too
        with closing(sqlite3.connect(self.game_db)) as conn:
            hit = admin_ops.list_active_sessions(conn, "203.0.113.9")["portal_sessions"]
            miss = admin_ops.list_active_sessions(conn, "nosuchneedle")["portal_sessions"]
        self.assertEqual(len(hit), 1)
        self.assertEqual(miss, [])

    def test_admin_ban_list_temp_ban_random_pwd_sessions_and_broadcast(self):
        client = self._make_web_client()
        csrf = self._get_csrf(client)

        # Temp ban p2 for 12 hours
        r_tb = client.post(
            "/web/banuser/tempban",
            data={"csrf_token": csrf, "name": "FeatBeta", "user_code": "", "duration_hours": "12"},
            follow_redirects=False,
        )
        self.assertEqual(r_tb.status_code, 302)

        ban_html = client.get("/web/banuser").get_data(as_text=True)
        self.assertIn("FeatBeta", ban_html)
        self.assertIn("临时封禁", ban_html)

        # One-click unban by user_id
        r_ub = client.post(
            "/web/banuser/unban",
            data={"csrf_token": csrf, "user_id": str(self.p2["user_id"])},
            follow_redirects=False,
        )
        self.assertEqual(r_ub.status_code, 302)
        with closing(sqlite3.connect(self.game_db)) as conn:
            bflag = conn.execute("SELECT ban_flag FROM user WHERE user_id = ?", (self.p2["user_id"],)).fetchone()[0]
        self.assertIsNone(bflag)

        # Random password reset on player_detail
        r_pw = client.post(
            f"/web/player/{self.p2['user_id']}/password",
            data={"csrf_token": csrf, "gen_random": "1"},
            follow_redirects=False,
        )
        self.assertEqual(r_pw.status_code, 302)

        # Sessions page never exposes raw token
        sess_html = client.get("/web/sessions").get_data(as_text=True)
        self.assertIn("FeatAlpha", sess_html)
        self.assertIn("iPhone15", sess_html)
        self.assertNotIn("test-only-raw-game-token", sess_html)

        tok_id = hashlib.sha256(b"test-only-raw-game-token").hexdigest()[:16]
        r_kick = client.post(
            "/web/sessions/kick-game",
            data={"csrf_token": csrf, "user_id": str(self.p1["user_id"]), "token_id": tok_id},
            follow_redirects=False,
        )
        self.assertEqual(r_kick.status_code, 302)
        with closing(sqlite3.connect(self.game_db)) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM login WHERE user_id = ?", (self.p1["user_id"],)).fetchone()[0]
        self.assertEqual(cnt, 0)

        # Broadcast present
        r_bc = client.post(
            "/web/broadcast-present",
            data={
                "csrf_token": csrf,
                "description": "Maintenance Gift",
                "item_type": "fragment",
                "item_id": "",
                "amount": "200",
                "expire_days": "14",
            },
            follow_redirects=False,
        )
        self.assertEqual(r_bc.status_code, 302)
        with closing(sqlite3.connect(self.game_db)) as conn:
            up_cnt = conn.execute("SELECT COUNT(*) FROM user_present").fetchone()[0]
        self.assertGreaterEqual(up_cnt, 3)

    def test_portal_public_and_self_service_extensions(self):
        client = self._make_portal_client()

        # Leaderboard excludes hidden rating player
        lb = client.get("/portal/api/leaderboard").get_json()
        names = [x["name"] for x in lb["items"]]
        self.assertEqual(names, ["FeatAlpha", "FeatBeta"])

        # Charts & chart leaderboard
        charts = client.get("/portal/api/charts?q=fracture").get_json()
        self.assertEqual(charts["total"], 1)
        self.assertEqual(charts["items"][0]["ratings"]["ftr"], 11.3)
        clb = client.get("/portal/api/charts/fractureray/2/leaderboard").get_json()
        self.assertEqual(len(clb["items"]), 2)
        self.assertEqual(clb["items"][0]["name"], "FeatAlpha")

        # Stats
        stats = client.get(f"/portal/api/players/{self.p1['user_code']}/stats").get_json()
        self.assertEqual(stats["grade_distribution"]["FR"], 1)
        self.assertEqual(len(stats["ptt_history"]), 2)

        # Compare
        cmp_res = client.get(f"/portal/api/compare?a={self.p1['user_code']}&b={self.p2['user_code']}").get_json()
        self.assertEqual(cmp_res["summary"]["shared_count"], 1)
        self.assertEqual(cmp_res["summary"]["a_wins"], 1)

        # LinkPlay rooms (disabled in test config -> clean response)
        lp = client.get("/portal/api/linkplay/rooms").get_json()
        self.assertIn(lp["status"], ("disabled", "offline", "online"))

        # Login & self-service
        login_r = client.post(
            "/portal/api/auth/login",
            json={"username": "FeatAlpha", "password": self.pw1},
        ).get_json()
        csrf = login_r["csrf"]
        headers = {PORTAL_CSRF_HEADER: csrf}

        # Redeem code -> fragments delivered to mailbox
        red = client.post("/portal/api/account/redeem", json={"code": "ARCLIGHT500"}, headers=headers)
        self.assertEqual(red.status_code, 200)
        self.assertEqual(red.get_json()["mailbox_fragments"], 500)

        # Duplicate redeem -> 409
        red_dup = client.post("/portal/api/account/redeem", json={"code": "ARCLIGHT500"}, headers=headers)
        self.assertEqual(red_dup.status_code, 409)

        # Presents inbox shows the fragment gift
        pres = client.get("/portal/api/account/presents").get_json()
        self.assertGreaterEqual(len(pres["items"]), 1)

        # Sessions list & single revoke
        sess_res = client.get("/portal/api/account/sessions").get_json()
        self.assertEqual(len(sess_res["items"]), 1)
        tok_id = sess_res["items"][0]["token_id"]
        rev_one = client.post("/portal/api/account/sessions/revoke", json={"token_id": tok_id}, headers=headers)
        self.assertEqual(rev_one.status_code, 200)
        self.assertEqual(len(client.get("/portal/api/account/sessions").get_json()["items"]), 0)

        # Characters & profile update
        chars = client.get("/portal/api/account/characters").get_json()
        self.assertGreaterEqual(len(chars["items"]), 1)
        prof = client.post(
            "/portal/api/account/profile",
            json={"is_profile_public": True, "is_hide_rating": True, "favorite_character": 0},
            headers=headers,
        )
        self.assertEqual(prof.status_code, 200)
        self.assertTrue(prof.get_json()["user"]["is_hide_rating"])


if __name__ == "__main__":
    unittest.main()
