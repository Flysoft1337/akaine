import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_ROOT = Path(__file__).resolve().parents[1]
for p in (REPO_ROOT, SERVER_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from akaine_build.builder73 import STOCK_LINKPLAY_SHARE_URL, _patch_linkplay_share_url
from core.config_manager import Config
from core.error import ArcError
from server.multiplayer import render_room_share_page


class ShareRedirectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = Flask("share_redirect_test")

        @self.app.route("/<string:share_token>", methods=["GET"])
        def _share(share_token: str):
            return render_room_share_page(share_token)

        self.client = self.app.test_client()
        self.orig_lp_host = Config.LINKPLAY_HOST
        Config.LINKPLAY_HOST = "127.0.0.1"
        self.addCleanup(setattr, Config, "LINKPLAY_HOST", self.orig_lp_host)

    def test_valid_share_token_renders_room_code_and_intent(self) -> None:
        with patch("server.multiplayer.RemoteMultiPlayer") as mock_rmp:
            mock_rmp.return_value.select_room.return_value = {"room_code": "ABC123"}
            resp = self.client.get(
                "/AbCdEf1234",
                headers={"Host": "47.100.211.146"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/html", resp.headers.get("Content-Type", ""))
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        html_body = resp.get_data(as_text=True)
        self.assertIn("ABC123", html_body)
        self.assertIn(
            "intent://47.100.211.146/AbCdEf1234#Intent;scheme=https;package=top.flysoft.arclight;end",
            html_body,
        )
        self.assertIn("/app/Arclight-7.3.1.apk", html_body)

    def test_expired_room_renders_expired_notice(self) -> None:
        with patch("server.multiplayer.RemoteMultiPlayer") as mock_rmp:
            mock_rmp.return_value.select_room.side_effect = ArcError("Room not found", 1202)
            resp = self.client.get("/AbCdEf1234", headers={"Host": "47.100.211.146"})
        self.assertEqual(resp.status_code, 200)
        html_body = resp.get_data(as_text=True)
        self.assertIn("房间已关闭或邀请已过期", html_body)

    def test_invalid_token_length_returns_404(self) -> None:
        for path in ("/notatoken", "/abc", "/AbCdEf12345"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 404, path)

    def test_patch_linkplay_share_url_exact_length_and_limit(self) -> None:
        fake_elf = b"\x00\x01" + STOCK_LINKPLAY_SHARE_URL.encode("ascii") + b"\x00TailString"
        patched = _patch_linkplay_share_url(fake_elf, "https://47.100.211.146/")
        self.assertEqual(len(patched), len(fake_elf))
        self.assertIn(b"https://47.100.211.146/\x00", patched)
        self.assertNotIn(b"link.arcaea.app", patched)

        with self.assertRaises(ValueError):
            _patch_linkplay_share_url(fake_elf, "https://too-long-example.com/")


if __name__ == "__main__":
    unittest.main()
