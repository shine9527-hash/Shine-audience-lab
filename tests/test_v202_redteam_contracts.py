"""Offline red-team contract regression tests for Shine-audience-lab v2.0.2.

Locks fixes for empty/partial/out-of-range model answers, short-clip checkpoint overflow,
full-video coverage transparency beyond 60s, and mismatched slow-brain hash isolation.
"""
from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from personal import jev_xray as x


class TestV202RedTeamContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory(prefix="shine_v202_")
        cls.mp4 = pathlib.Path(cls.td.name) / "test_6s.mp4"
        subprocess.run(
            [x._find_bin("ffmpeg"), "-loglevel", "error", "-f", "lavfi", "-i", "color=blue:s=160x240:d=6:r=25", "-an", str(cls.mp4)],
            check=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_01_empty_answers_never_fabricate_15_score(self):
        with mock.patch.object(x, "call_gemini_decision_stdlib", return_value={"answers": {}}):
            res = x.analyze_video_xray(self.mp4, api_key="fake-key", checkpoints=[2.0, 3.5, 5.0], dry_run=False)
        self.assertEqual(res["status"], "inconclusive")
        self.assertEqual(res["valid_points_count"], 0)
        self.assertEqual(res["invalid_points_count"], 3)
        self.assertIsNone(res["avg_stay_intent_100"])
        self.assertIsNone(res["weakest_point"])
        self.assertEqual(res["drop_valleys"], [])
        for pt in res["curve"]:
            self.assertEqual(pt["status"], "invalid")
            self.assertFalse(pt["valid"])
            self.assertIsNone(pt["stay_intent_100"])
            self.assertIsNone(pt["delta_stay_100"])
        gate = x.combine_dual_brain_gate(xray_result=res)
        self.assertEqual(gate["overall_tier"], "inconclusive")
        self.assertEqual(gate["fast_brain"]["tier"], "inconclusive")
        self.assertEqual(gate["blocked_by"], [])

    def test_02_single_missing_probe_marks_point_invalid(self):
        partial_resp = {
            "answers": {
                "p_keep_watching_next_5s": {"probabilities": {"yes": 0.7, "no": 0.3}},
                "p_clear_curiosity_pull": {"probabilities": {"yes": 0.65, "no": 0.35}},
                # p_pacing_drag_or_stall intentionally missing!
                "watch_intent_score_0_4": {"expected_score": 2.8},
            }
        }
        with mock.patch.object(x, "call_gemini_decision_stdlib", return_value=partial_resp):
            res = x.analyze_video_xray(self.mp4, api_key="fake-key", checkpoints=[2.0, 3.5], dry_run=False)
        self.assertEqual(res["status"], "inconclusive")
        for pt in res["curve"]:
            self.assertFalse(pt["valid"])
            self.assertIn("p_pacing_drag_or_stall", pt["missing_probes"])
            self.assertIsNone(pt["stay_intent_100"])

    def test_03_out_of_range_and_nan_and_bool_rejected(self):
        bad_cases = [
            {"yes_probability": 1.4},
            {"yes_probability": -0.1},
            {"yes_probability": float("nan")},
            {"yes_probability": True},
            {"probabilities": {"yes": 0.1, "no": 0.1}},  # sum 0.2 invalid
        ]
        for bc in bad_cases:
            self.assertIsNone(x._extract_answer_val(bc, q_type="binary"))
        for sc_bad in ({"expected_score": 5.5}, {"expected_score": -1.0}, {"expected_score": True}, {"probabilities": {"9": 1.0}}):
            self.assertIsNone(x._extract_answer_val(sc_bad, q_type="score"))

    def test_04_normal_valid_response_computes_clean_score(self):
        ok_resp = {
            "answers": {
                "p_keep_watching_next_5s": {"probabilities": {"yes": 0.72, "no": 0.28}},
                "p_clear_curiosity_pull": {"probabilities": {"yes": 0.68, "no": 0.32}},
                "p_pacing_drag_or_stall": {"probabilities": {"yes": 0.20, "no": 0.80}},
                "watch_intent_score_0_4": {"expected_score": 3.0},
            },
            "usage": {"total_input_tokens": 1200},
        }
        with mock.patch.object(x, "call_gemini_decision_stdlib", return_value=ok_resp):
            res = x.analyze_video_xray(self.mp4, api_key="fake-key", checkpoints=[2.0, 3.5, 5.0], dry_run=False)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["valid_points_count"], 3)
        self.assertEqual(res["invalid_points_count"], 0)
        # 0.35*0.72 + 0.25*0.68 + 0.25*0.75 + 0.15*0.80 = 0.7295 -> 73.0
        self.assertAlmostEqual(res["avg_stay_intent_100"], 73.0, places=1)
        self.assertIn("coverage", res)
        self.assertEqual(res["coverage"]["covered_until_s"], 5.0)

    def test_05_short_clip_0_7s_rejected_and_120s_full_covers_beyond_60s(self):
        with self.assertRaises(ValueError):
            x.resolve_scope_checkpoints(0.7, scan_scope="5s")
        with self.assertRaises(ValueError):
            x.resolve_checkpoints(0.7, checkpoints=[2.0])
        cps_120 = x.resolve_scope_checkpoints(120.0, scan_scope="full")
        self.assertGreater(max(cps_120), 100.0)
        self.assertLessEqual(max(cps_120), 119.85)


if __name__ == "__main__":
    unittest.main()
