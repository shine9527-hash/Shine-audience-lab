"""Exercise the loopback service using only generated clips and a temporary database."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import room


class RoomFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.server = room.HTTPServer(("127.0.0.1", 0), room.Room)
        self.server.db_path = Path(temp.name) / "test.sqlite"
        self.server.host = "127.0.0.1:" + str(self.server.server_port)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=b"", *, origin=None, token=None, **fields):
        conn = HTTPConnection(self.server.host, timeout=60)
        try:
            headers = {"X-Room": token or room.TOKEN, "X-Fields": urlencode(fields),
                       "Origin": origin or "http://" + self.server.host}
            conn.request("POST", path, body, headers)
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def test_only_local_page_can_submit(self):
        self.assertEqual(self.request("/demo", origin="https://example.org")[0], 403)
        self.assertEqual(self.request("/demo", token="invalid")[0], 403)
        self.assertFalse(self.server.db_path.exists())

    def test_config_is_only_for_the_current_local_page(self):
        self.assertEqual(self.request("/providers", token="expired")[0], 403)
        self.assertEqual(self.request("/providers", origin="https://example.org")[0], 403)
        code, body = self.request("/providers")
        self.assertEqual(code, 200)
        self.assertEqual(set(json.loads(body)["doubao"]), {"base", "env", "model", "ready"})

    def test_server_checks_consent_and_confirmed_url(self):
        from unittest.mock import patch
        body = (ROOT / "examples/two.mp4").read_bytes()
        args = dict(series="qa", ext="mp4", semantic="yes", semantic_provider="doubao")
        with patch.object(room, "cli") as cli:
            self.assertEqual(self.request("/predict", body, **args)[0], 400)
            args.update(allow_external_api="yes")
            for dest in ("", "https://example.org/v1", "https://ark.cn-beijing.volces.com/api/v4"):
                self.assertEqual(self.request("/predict", body, semantic_base_url=dest, **args)[0], 400)
            cli.assert_not_called()

    def test_preview_and_lock_share_a_number(self):
        body = (ROOT / "examples/two.mp4").read_bytes()
        fields = dict(ext="mp4", series="local")
        code, clip = self.request("/clip", body, **fields)
        self.assertEqual(code, 200)
        self.assertEqual(clip[4:8], b"ftyp")
        self.assertFalse(self.server.db_path.exists())
        code, preview = self.request("/predict", body, **fields)
        self.assertEqual(code, 200)
        preview = json.loads(preview)
        fields["ticket"] = preview["preview_token"]
        code, locked = self.request("/lock", **fields)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(locked)["jump_2s_pct"], preview["jump_2s_pct"])
        self.assertEqual(self.request("/lock", **fields)[0], 400)

    def test_demo_has_no_ledger(self):
        code, data = self.request("/demo")
        self.assertEqual(code, 200)
        self.assertIsNone(json.loads(data)["preview_token"])
        self.assertFalse(self.server.db_path.exists())


if __name__ == "__main__":
    unittest.main()
