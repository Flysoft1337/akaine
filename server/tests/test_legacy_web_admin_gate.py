import sys
import unittest
from pathlib import Path

from flask import Flask, request

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

import web.login
from core.config_manager import Config


class LegacyWebAdminGateTests(unittest.TestCase):
    """ENABLE_LEGACY_WEB_ADMIN=False 时，直连 /web 入口关闭，仅门户挂载可访问。"""

    def setUp(self):
        self.orig_enable = Config.ENABLE_WEB_ADMIN
        self.orig_legacy = Config.ENABLE_LEGACY_WEB_ADMIN
        self.orig_user = Config.USERNAME
        self.orig_pass = Config.PASSWORD
        self.orig_secret = Config.SECRET_KEY
        Config.ENABLE_WEB_ADMIN = True
        Config.USERNAME = "admin"
        Config.PASSWORD = "test-only-admin-pw"
        Config.SECRET_KEY = "test-only-secret"
        self.addCleanup(setattr, Config, "ENABLE_WEB_ADMIN", self.orig_enable)
        self.addCleanup(setattr, Config, "ENABLE_LEGACY_WEB_ADMIN", self.orig_legacy)
        self.addCleanup(setattr, Config, "USERNAME", self.orig_user)
        self.addCleanup(setattr, Config, "PASSWORD", self.orig_pass)
        self.addCleanup(setattr, Config, "SECRET_KEY", self.orig_secret)

    def _make_app(self, portal_mount=False):
        app = Flask(
            "legacy_gate_test",
            template_folder=str(SERVER_ROOT / "templates"),
            static_folder=str(SERVER_ROOT / "static"),
        )
        app.config["SECRET_KEY"] = "test-secret"
        app.register_blueprint(web.login.bp)
        if portal_mount:
            # 模拟门户 WSGI 挂载：为后台路径打上 portal.admin 标记
            @app.before_request
            def _fake_mount():
                if request.path.startswith("/web"):
                    request.environ["portal.admin"] = True
        return app.test_client()

    def test_legacy_enabled_allows_direct(self):
        Config.ENABLE_LEGACY_WEB_ADMIN = True
        client = self._make_app()
        self.assertEqual(client.get("/web/login").status_code, 200)

    def test_legacy_disabled_blocks_direct(self):
        Config.ENABLE_LEGACY_WEB_ADMIN = False
        client = self._make_app()
        self.assertEqual(client.get("/web/login").status_code, 404)

    def test_legacy_disabled_still_allows_portal_mount(self):
        Config.ENABLE_LEGACY_WEB_ADMIN = False
        client = self._make_app(portal_mount=True)
        self.assertEqual(client.get("/web/login").status_code, 200)


if __name__ == "__main__":
    unittest.main()
