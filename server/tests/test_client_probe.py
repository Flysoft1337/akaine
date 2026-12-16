"""The client probe must stay behaviour-neutral: same 404 the server already returns,
plus one log line. If it ever starts answering 200, this test should fail."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from flask import Flask  # noqa: E402

from server import probe  # noqa: E402


class ClientProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        app = Flask("probe_test")
        app.register_blueprint(probe.bp)
        self.client = app.test_client()

    def test_probe_paths_still_answer_404(self):
        for url, method in (("/featurestatus/me/cloud_save", "get"),
                            ("/featurestatus/me/a/b/c", "post"),
                            ("/notification/me", "post"),
                            ("/notification/me/read", "get")):
            resp = getattr(self.client, method)(url)
            self.assertEqual(resp.status_code, 404, f"{method.upper()} {url}")

    def test_probe_logs_method_path_and_headers(self):
        with patch("server.probe.log.warning") as warn:
            self.client.post("/notification/me", query_string={"x": "1"})
        self.assertTrue(warn.called, "probe did not log the hit")
        args = warn.call_args.args
        self.assertEqual(args[0], "CLIENT_PROBE %s %s appversion=%s auth=%s query=%s")
        self.assertIn("POST /notification/me", " ".join(str(a) for a in args))

    def test_unknown_paths_are_not_swallowed_by_the_probe(self):
        # the catch-all must stay narrow: unrelated routes keep their own behaviour
        resp = self.client.get("/notification/meother")
        self.assertEqual(resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
