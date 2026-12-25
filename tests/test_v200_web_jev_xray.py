"""End-to-end regression tests for Shine-audience-lab v2.0.0 Web Jev X-Ray & Dual-Brain UI."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import threading
import unittest
from unittest import mock

import room
from personal import jev_xray

ROOT = Path(__file__).resolve().parent.parent
DEMO_MP4 = ROOT / "examples" / "rain.mp4"


class TestV200WebJevXray(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
        cls.srv.db_path = None
        cls.port = cls.srv.server_address[1]
        cls.srv.host = f"127.0.0.1:{cls.port}"
        cls.th = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.th.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _req(self, method: str, path: str, *, body: bytes = b"", headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": f"http://127.0.0.1:{self.port}",
            "X-Room": room.TOKEN,
        }
        if headers:
            hdrs.update(headers)
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, json.loads(raw.decode("utf-8"))

    def test_01_demo_endpoint_zero_key_returns_drop_valley_and_dual_brain(self):
        code, data = self._req(
            "POST",
            "/personal/mm/jev-xray-demo",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(data["is_demo_sample"])
        self.assertEqual(data["outbound_calls"], 0)
        self.assertGreaterEqual(len(data["curve"]), 5)
        self.assertTrue(any(abs(v["t_sec"] - 8.0) < 0.01 for v in data["drop_valleys"]))
        self.assertIn("dual_brain", data)
        self.assertIn(data["dual_brain"]["overall_tone"], ("green", "yellow", "red"))
        self.assertTrue(data["dual_brain"].get("verdict_headline"))

    def test_02_dry_run_preview_succeeds_even_without_gemini_key_and_rejects_missing_key_confirm(self):
        self.assertTrue(DEMO_MP4.is_file(), f"Missing {DEMO_MP4}")
        mp4_bytes = DEMO_MP4.read_bytes()
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            # Clear any session gemini key
            self._req(
                "POST",
                "/session-key",
                body=json.dumps({"provider": "gemini", "clear": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            code, prev = self._req(
                "POST",
                "/personal/mm/jev-xray",
                body=mp4_bytes,
                headers={
                    "Content-Type": "application/octet-stream",
                    "X-Fields": "ext=mp4&account_scope=v200_test&track=talk&profile=universal_short&scan_scope=5s&label=rain_test",
                },
            )
            self.assertEqual(code, 200, prev)
            self.assertTrue(prev["dry_run"])
            self.assertFalse(prev["gemini_key_loaded"])
            self.assertEqual(prev["outbound_calls"], 0)
            self.assertTrue(prev["preview_token"])
            self.assertGreaterEqual(len(prev["checkpoints_s"]), 1)

            # Confirm without key must return clean 400 with 0 outbound calls
            code2, err2 = self._req(
                "POST",
                "/personal/mm/jev-xray",
                body=json.dumps({
                    "dry_run": False,
                    "preview_token": prev["preview_token"],
                    "consent": "jev-xray-once",
                    "account_scope": "v200_test",
                    "track": "talk",
                    "profile": "universal_short",
                    "scan_scope": "5s",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(code2, 400)
            self.assertEqual(err2.get("attempted_requests"), 0)
            self.assertFalse(err2.get("may_have_billed"))

    def test_03_confirm_e2e_mocked_decision_api_and_dual_brain_and_gate(self):
        mp4_bytes = DEMO_MP4.read_bytes()
        fake_resp = {
            "answers": {
                "p_keep_watching_next_5s": {"yes_probability": 0.34},
                "p_clear_curiosity_pull": {"yes_probability": 0.38},
                "p_pacing_drag_or_stall": {"yes_probability": 0.82},
                "watch_intent_score_0_4": {"expected_value": 1.4},
            },
            "usage": {"total_input_tokens": 2200},
        }
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaFakeTestKeyForUnitTest"}, clear=False):
            code, prev = self._req(
                "POST",
                "/personal/mm/jev-xray",
                body=mp4_bytes,
                headers={
                    "Content-Type": "application/octet-stream",
                    "X-Fields": "ext=mp4&account_scope=v200_e2e&track=talk&profile=universal_short&scan_scope=full&label=rain_full",
                },
            )
            self.assertEqual(code, 200, prev)
            self.assertTrue(prev["gemini_key_loaded"])
            tok = prev["preview_token"]

            # Bad consent must fail with 409 and consume token
            code_bad, _ = self._req(
                "POST",
                "/personal/mm/jev-xray",
                body=json.dumps({
                    "dry_run": False,
                    "preview_token": tok,
                    "consent": "wrong-consent",
                    "account_scope": "v200_e2e",
                    "track": "talk",
                    "profile": "universal_short",
                    "scan_scope": "full",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(code_bad, 409)

            # Re-stage and run real confirm path with mocked Gemini Decisions call + slow brain result
            code_p2, prev2 = self._req(
                "POST",
                "/personal/mm/jev-xray",
                body=mp4_bytes,
                headers={
                    "Content-Type": "application/octet-stream",
                    "X-Fields": "ext=mp4&account_scope=v200_e2e&track=talk&profile=universal_short&scan_scope=5s&label=rain_5s",
                },
            )
            self.assertEqual(code_p2, 200, prev2)

            with mock.patch.object(jev_xray, "call_gemini_decision_stdlib", return_value=fake_resp) as m_api:
                code_ok, res = self._req(
                    "POST",
                    "/personal/mm/jev-xray",
                    body=json.dumps({
                        "dry_run": False,
                        "preview_token": prev2["preview_token"],
                        "consent": "jev-xray-once",
                        "account_scope": "v200_e2e",
                        "track": "talk",
                        "profile": "universal_short",
                        "scan_scope": "5s",
                        "score_2s_result": {
                            "prediction": {
                                "shortboard_alert_2s": {
                                    "tier": "critical",
                                    "summary": "前2秒密字堆砌",
                                }
                            }
                        },
                        "score_5s_result": {
                            "continuity_5s": {
                                "score": {"overall_10": 5.4, "tier": "rewrite", "label": "建议重写"},
                                "one_line_fix_2_5s": "删掉前3秒空洞自夸",
                            }
                        },
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
            self.assertEqual(code_ok, 200, res)
            self.assertFalse(res["dry_run"])
            self.assertEqual(m_api.call_count, len(prev2["checkpoints_s"]))
            self.assertEqual(res["outbound_calls"], len(prev2["checkpoints_s"]))
            self.assertEqual(res["dual_brain"]["overall_tone"], "red")
            self.assertIn("fast_brain_jev_xray", res["dual_brain"]["blocked_by"])
            self.assertIn("slow_brain_audience_diagnosis", res["dual_brain"]["blocked_by"])

    def test_04_resolve_scope_checkpoints_adaptive(self):
        cps_5s = jev_xray.resolve_scope_checkpoints(15.2, profile="universal_short", scan_scope="5s")
        self.assertEqual(cps_5s, [2.0, 3.5, 5.0])
        cps_full = jev_xray.resolve_scope_checkpoints(15.2, profile="universal_short", scan_scope="full")
        self.assertGreaterEqual(len(cps_full), 6)
        self.assertLessEqual(max(cps_full), 15.05)

    def test_05_room_html_contains_xray_ui_hooks(self):
        html = (ROOT / "room.html").read_text(encoding="utf-8")
        for token in ("id=\"xrayEntryBar\"", "id=\"xrayRunBtn\"", "id=\"xrayDemoBtn\"", "renderJevXrayResult", "mm/jev-xray"):
            self.assertIn(token, html)

    def test_06_relative_drop_above_45_does_not_claim_below_45_cliff(self):
        xray = {
            "engine_id": "gemini-decision-1",
            "profile": "universal_short",
            "avg_stay_intent_100": 78.0,
            "weakest_point": {"t_sec": 7.5, "stay_intent_100": 67.0, "p_drag": 0.45},
            "drop_valleys": [{"t_sec": 7.5, "stay_intent_100": 67.0, "delta_stay_100": -12.9, "p_drag": 0.45}],
            "curve": [
                {"t_sec": 2.0, "stay_intent_100": 71.0, "delta_stay_100": 0.0, "p_keep_watching_next_5s": 0.74, "p_pacing_drag_or_stall": 0.42},
                {"t_sec": 5.0, "stay_intent_100": 79.9, "delta_stay_100": 8.9, "p_keep_watching_next_5s": 0.81, "p_pacing_drag_or_stall": 0.41},
                {"t_sec": 7.5, "stay_intent_100": 67.0, "delta_stay_100": -12.9, "p_keep_watching_next_5s": 0.68, "p_pacing_drag_or_stall": 0.45},
            ],
        }
        res = jev_xray.combine_dual_brain_gate(xray_result=xray)
        self.assertEqual(res["overall_tier"], "tweak")
        self.assertNotIn("跌破 45", res["verdict_headline"])
        self.assertIn("明显回落", res["verdict_headline"])
        self.assertTrue(any("明显回落 7.5s" in a for a in res["priority_actions"]))

        # Multi-valley guard: earlier mild dip (67.0) must NEVER mask a later <45 cliff (38.0)
        xray2 = {
            "engine_id": "gemini-decision-1",
            "profile": "universal_short",
            "avg_stay_intent_100": 60.0,
            "weakest_point": {"t_sec": 8.0, "stay_intent_100": 38.0, "p_drag": 0.72},
            "drop_valleys": [
                {"t_sec": 5.0, "stay_intent_100": 67.0, "delta_stay_100": -13.0, "p_drag": 0.45},
                {"t_sec": 8.0, "stay_intent_100": 38.0, "delta_stay_100": -29.0, "p_drag": 0.72},
            ],
            "curve": [
                {"t_sec": 2.0, "stay_intent_100": 80.0, "delta_stay_100": 0.0, "p_keep_watching_next_5s": 0.80, "p_pacing_drag_or_stall": 0.20},
                {"t_sec": 5.0, "stay_intent_100": 67.0, "delta_stay_100": -13.0, "p_keep_watching_next_5s": 0.68, "p_pacing_drag_or_stall": 0.45},
                {"t_sec": 8.0, "stay_intent_100": 38.0, "delta_stay_100": -29.0, "p_keep_watching_next_5s": 0.35, "p_pacing_drag_or_stall": 0.72},
            ],
        }
        res2 = jev_xray.combine_dual_brain_gate(xray_result=xray2)
        self.assertIn("8.0s 跌破 45", res2["verdict_headline"])
        self.assertTrue(any("掉崖秒点 8.0s" in a for a in res2["priority_actions"]))


if __name__ == "__main__":
    unittest.main()
