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
    async def test_public_tools(self):
        from unittest.mock import AsyncMock, patch
        from portal.qq_tools import public_reply
        base = "https://example.org"
        event = dict(time=int(time.time()),self_id=222222,user_id=333333,group_id=111111,
                     post_type="message",message_type="group",message="/查定数 Fracture Ray")
        self.assertEqual(parse_event(event,"111111","222222")[1],event["message"])
        self.assertIsNone(parse_event(event,"444444","222222"))
        for cmd in ["/我的主页 123", "/PTT 123", "/B50 123", "/最近 123"]:
            self.assertIsNone(parse_event({**event,"message":cmd},"111111","222222"))
        with patch("portal.qq_tools.fetch_portal",new_callable=AsyncMock) as fetch:
            fetch.return_value = {"items":[{"song_id":"fractureray","title":"Fracture Ray","ratings":{"ftr":11.3,"etr":None}}],"total":1}
            self.assertIn("FTR 11.3",await public_reply(event["message"],base))
            fetch.return_value = {"items":[
                {"song_id":"testify","title":"Testify","ratings":{"byn":12}},
                {"song_id":"rivenpilgrim","title":"Riven","ratings":{"byn":11.5}},
            ],"total":2}
            with patch("portal.qq_tools.ins_songs", return_value={"rivenpilgrim"}):
                self.assertEqual(await public_reply("/查定数 test",base), "Testify\nBYD 12.0\nRiven\nINS 11.5")
            fetch.return_value = {"rooms":[{"room_code":"secret"}],"status":"online"}
            answer = await public_reply("/联机",base)
            self.assertNotIn("secret",answer)
            self.assertIn("1 个房间",answer)
            fetch.return_value = {"maintenance":True,"database":True}
            self.assertIn("维护中",await public_reply("/服况",base))
            fetch.side_effect = TimeoutError()
            self.assertIn("稍后重试",await public_reply("/服况",base))
            self.assertIn("/download",await public_reply("/下载",base))
            self.assertIn("/我的主页",await public_reply("/帮助",base))

    def test_roster_integrity(self):
        from portal.qq_membership import verified_roster
        info = dict(group_id=111111, member_count=2)
        bot = dict(group_id=111111,user_id=222222)
        other = dict(group_id=111111,user_id=333333)
        for roster in ([], [bot], [other, other], [other,{**bot,"group_id":0}], [other,{**bot,"user_id":444444}]):
            self.assertIsNone(verified_roster(info,roster,"111111","222222"))
        self.assertEqual(verified_roster(info,[bot,other],"111111","222222"),{"222222","333333"})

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
                from unittest.mock import patch
                for i, cmd in enumerate(("/b50", "/最近", "/ptt")):
                    with patch("portal.qq_bot.score_reply", return_value="private-result") as query:
                        await ws.send_json({**event, "message_id":100+i, "message":cmd})
                        for attempt in range(2):
                            reply = await ws.receive_json(timeout=3)
                            self.assertEqual(reply["action"],"send_private_msg")
                            self.assertEqual(reply["params"]["user_id"],333333)
                            self.assertEqual(reply["params"]["message"],"private-result")
                            await ws.send_json(dict(echo=reply["echo"],status="failed",retcode=1))
                        query.assert_called_once_with(database,b"fixture","333333",cmd.upper())
                await ws.send_json({**event, "message_id":120, "message":"/下载"})
                public = await ws.receive_json(timeout=3)
                self.assertEqual(public["action"],"send_group_msg")
                await ws.send_json(dict(echo=public["echo"], status="ok", retcode=0))
                await ws.send_json({**event, "message_id":121, "message":"/我的主页"})
                private = await ws.receive_json(timeout=3)
                self.assertEqual(private["action"],"send_private_msg")
                self.assertIn("未找到绑定", private["params"]["message"])
                await ws.send_json(dict(echo=private["echo"], status="ok", retcode=0))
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
                await ws.send_json(dict(post_type="notice",notice_type="group_decrease",sub_type="leave",
                                        self_id=222222,group_id=111111,user_id=333333,time=int(time.time())))
                info = await ws.receive_json(timeout=5)
                self.assertEqual(info["action"],"get_group_info")
                await ws.send_json(dict(echo=info["echo"],status="ok",retcode=0,
                                        data=dict(group_id=111111,member_count=1)))
                roster = await ws.receive_json(timeout=3)
                self.assertEqual(roster["action"],"get_group_member_list")
                self.assertTrue(roster["params"]["no_cache"])
                await ws.send_json(dict(echo=roster["echo"],status="ok",retcode=0,
                                        data=[dict(group_id=111111,user_id=222222)]))
                with closing(sqlite3.connect(database)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM portal_invite").fetchone()[0], 0)
                await ws.close()
