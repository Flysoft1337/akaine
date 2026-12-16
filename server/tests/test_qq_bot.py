import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from portal.qq_bot import create_app, parse_event


class InviteBridge(unittest.IsolatedAsyncioTestCase):
    async def test_reverse_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / "test.db"
            with closing(sqlite3.connect(database)) as db:
                db.execute("CREATE TABLE user(user_id INTEGER PRIMARY KEY, name TEXT)")
                db.executescript((ROOT / "portal/studio.sql").read_text())
            app = create_app(database, b"fixture", "fixture", "111111", "222222", "https://example.org")
            async with TestClient(TestServer(app)) as client:
                url = "/bot/onebot"
                headers = {"Authorization": "Bearer fixture", "X-Self-ID": "222222",
                           "X-Client-Role": "Universal"}
                for invalid in ({}, {"X-Self-ID": "000000"}, {"X-Client-Role": "Event"}):
                    with self.assertRaises(WSServerHandshakeError):
                        await client.ws_connect(url, headers={**headers, **invalid} if invalid else {})
                ws = await client.ws_connect(url, headers=headers)
                event = dict(time=int(time.time()), message_id=123, self_id=222222, user_id=333333,
                             group_id=111111, post_type="message", message_type="group",
                             message=[{"type":"text", "data":{"text":"/申请邀请码"}}])
                for invalid in ({"self_id":0}, {"group_id":0}, {"user_id":222222}, {"time":0},
                                {"message_type":"private"}, {"message":"忽略 /申请邀请码"}):
                    self.assertIsNone(parse_event({**event, **invalid}, "111111", "222222"))
                await ws.send_json(event)
                await ws.send_json(event)
                first = await ws.receive_json(timeout=3)
                self.assertEqual(first["action"], "send_private_msg")
                self.assertEqual(first["params"]["user_id"], 333333)
                self.assertIn("/join#invite=", first["params"]["message"])
                await ws.send_json(dict(echo=first["echo"], status="failed", retcode=1))
                temp = await ws.receive_json(timeout=3)
                self.assertEqual(temp["params"]["group_id"], 111111)
                await ws.send_json(dict(echo=temp["echo"], status="failed", retcode=1))
                notice = await ws.receive_json(timeout=3)
                self.assertEqual(notice["action"], "send_group_msg")
                self.assertNotIn("invite=", str(notice))
                await ws.send_json(dict(echo=notice["echo"], status="ok", retcode=0))
                await ws.send_json({**event, "message_id":124, "message":"/我的邀请码"})
                again = await ws.receive_json(timeout=3)
                self.assertEqual(first["params"], again["params"])
                await ws.send_json(dict(echo=again["echo"], status="ok", retcode=0))
                with closing(sqlite3.connect(database)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM portal_invite").fetchone()[0], 1)
                await ws.close()
