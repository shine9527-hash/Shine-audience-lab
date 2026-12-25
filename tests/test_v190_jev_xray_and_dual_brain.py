"""Unit & E2E tests for v1.9.0 Pure-Stdlib Jev X-Ray + Fast/Slow Dual-Brain AND Gate."""
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

import agent_bridge
from personal import jev_xray


def _make_vid(dst: pathlib.Path, dur: float = 6.0, with_audio: bool = True) -> pathlib.Path:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", f"color=c=navy:s=360x640:d={dur}:r=24"]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}", "-c:a", "aac", "-ar", "16000", "-ac", "1"])
    cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(dst)])
    subprocess.run(cmd, check=True, timeout=30)
    return dst


class TestV190JevXrayAndDualBrain(unittest.TestCase):
    def test_dry_run_makes_zero_outbound_calls_and_pure_stdlib_live_run_works(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            vid = _make_vid(tdp / "sample.mp4", dur=6.0, with_audio=True)

            # 1. Dry-run MUST make 0 outbound calls and return exact checkpoint plan
            with mock.patch.object(jev_xray, "call_gemini_decision_stdlib", side_effect=AssertionError("should not call API")):
                dry = jev_xray.analyze_video_xray(vid, profile="universal_short", dry_run=True)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["outbound_calls"], 0)
            self.assertEqual(dry["checkpoints_s"], [2.0, 3.5, 5.0])
            self.assertEqual(dry["max_requests"], 3)

            # 2. Live run with mocked stdlib REST verifies pure-FFmpeg 5-frame strip & curve assembly
            captured_calls: list[dict] = []

            def fake_call(api_key, inputs, questions, *, model=jev_xray.DECISION_MODEL_ID, timeout=60.0):
                captured_calls.append({"inputs": inputs, "questions": questions})
                return {
                    "usage": {"total_input_tokens": 2000},
                    "answers": {
                        "p_keep_watching_next_5s": {"probabilities": {"yes": 0.65, "no": 0.35}},
                        "p_clear_curiosity_pull": {"probabilities": {"yes": 0.85, "no": 0.15}},
                        "p_pacing_drag_or_stall": {"probabilities": {"yes": 0.30, "no": 0.70}},
                        "watch_intent_score_0_4": {"expected_score": 2.6},
                    },
                }

            with mock.patch.object(jev_xray, "call_gemini_decision_stdlib", side_effect=fake_call):
                live = jev_xray.analyze_video_xray(vid, api_key="fake-key", profile="universal_short", dry_run=False)
            self.assertFalse(live["dry_run"])
            self.assertEqual(live["outbound_calls"], 3)
            self.assertEqual(len(live["curve"]), 3)
            self.assertEqual(len(captured_calls), 3)
            # Every <=6s checkpoint must attach BOTH video and pure-FFmpeg 5-frame strip image
            for c in captured_calls:
                types = [x["type"] for x in c["inputs"]]
                self.assertEqual(types, ["video", "image"])
            self.assertGreater(live["avg_stay_intent_100"], 65.0)

    def test_dual_brain_and_gate_catches_ep03_via_fast_brain_and_ep02_via_slow_brain_and_passes_ep01(self):
        # Case 1: EP03-like clip (Fast Brain kills 2.0s at 30.6 / drag 0.88 even if Slow Brain 5s is yellow)
        xray_ep03 = {
            "engine_id": "gemini-decision-1", "profile": "universal_short", "avg_stay_intent_100": 47.3,
            "weakest_point": {"t_sec": 2.0, "stay_intent_100": 30.6, "p_drag": 0.88},
            "drop_valleys": [{"t_sec": 2.0, "stay_intent_100": 30.6, "delta_stay_100": 0.0, "p_drag": 0.88}],
            "curve": [
                {"t_sec": 2.0, "stay_intent_100": 30.6, "p_keep_watching_next_5s": 0.43, "p_pacing_drag_or_stall": 0.88},
                {"t_sec": 3.5, "stay_intent_100": 53.0, "p_keep_watching_next_5s": 0.61, "p_pacing_drag_or_stall": 0.31},
                {"t_sec": 5.0, "stay_intent_100": 58.2, "p_keep_watching_next_5s": 0.64, "p_pacing_drag_or_stall": 0.44},
            ],
        }
        slow_yellow = {"continuity_5s": {"verdict_headline": "中段黑屏偏拖", "one_line_fix_2_5s": "删黑屏", "score": {"overall_10": 6.5, "tier": "tweak"}}}
        g_ep03 = jev_xray.combine_dual_brain_gate(xray_result=xray_ep03, score_5s_result=slow_yellow)
        self.assertEqual(g_ep03["overall_tier"], "rewrite")
        self.assertIn("fast_brain_jev_xray", g_ep03["blocked_by"])

        # Case 2: EP02-like clip (Fast Brain passes 2.0s at 64.5, Slow Brain kills 2-5s early pitch at 5.8 rewrite!)
        xray_ep02 = {
            "engine_id": "gemini-decision-1", "profile": "universal_short", "avg_stay_intent_100": 70.0,
            "weakest_point": {"t_sec": 2.0, "stay_intent_100": 64.5, "p_drag": 0.25},
            "drop_valleys": [],
            "curve": [
                {"t_sec": 2.0, "stay_intent_100": 64.5, "p_keep_watching_next_5s": 0.54, "p_pacing_drag_or_stall": 0.25},
                {"t_sec": 5.0, "stay_intent_100": 71.2, "p_keep_watching_next_5s": 0.61, "p_pacing_drag_or_stall": 0.29},
            ],
        }
        slow_red = {"continuity_5s": {"verdict_headline": "2-5s早切推销晒战绩", "one_line_fix_2_5s": "延后推开源", "score": {"overall_10": 5.8, "tier": "rewrite"}}}
        g_ep02 = jev_xray.combine_dual_brain_gate(xray_result=xray_ep02, score_5s_result=slow_red)
        self.assertEqual(g_ep02["overall_tier"], "rewrite")
        self.assertIn("slow_brain_audience_diagnosis", g_ep02["blocked_by"])

        # Case 3: Both solid -> green ready!
        xray_ok = {
            "engine_id": "gemini-decision-1", "profile": "universal_short", "avg_stay_intent_100": 76.0,
            "weakest_point": {"t_sec": 2.0, "stay_intent_100": 68.0, "p_drag": 0.30},
            "drop_valleys": [],
            "curve": [
                {"t_sec": 2.0, "stay_intent_100": 68.0, "p_keep_watching_next_5s": 0.68, "p_pacing_drag_or_stall": 0.30},
                {"t_sec": 5.0, "stay_intent_100": 80.0, "p_keep_watching_next_5s": 0.78, "p_pacing_drag_or_stall": 0.25},
            ],
        }
        slow_ok = {"continuity_5s": {"verdict_headline": "实证连贯", "one_line_fix_2_5s": "保持", "score": {"overall_10": 8.5, "tier": "ready"}}}
        g_ok = jev_xray.combine_dual_brain_gate(xray_result=xray_ok, score_5s_result=slow_ok)
        self.assertEqual(g_ok["overall_tier"], "ready")
        self.assertEqual(g_ok["blocked_by"], [])

    def test_universal_short_rubric_has_zero_video_specific_leakage(self):
        qs = jev_xray.build_prefix_questions(2.0, profile="universal_short", has_strip=True, has_audio=True)
        blob = str(qs)
        for leaked in ("底层逻辑", "系统赋能", "268", "限流", "100席"):
            self.assertNotIn(leaked, blob)
        qs_no_strip = jev_xray.build_prefix_questions(2.0, profile="universal_short", has_strip=False, has_audio=True)
        self.assertNotIn("5-frame motion strip", qs_no_strip["p_pacing_drag_or_stall"]["instructions"])

    def test_p1_fixes_missing_key_early_fail_valley_downgrade_and_cli_consent_guard(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            vid = _make_vid(tdp / "s.mp4", dur=6.0, with_audio=True)
            # Missing API key on live call MUST fail before FFmpeg prefix slicing
            with mock.patch.object(jev_xray, "make_causal_prefix_mp4", side_effect=AssertionError("should fail before slicing")):
                with self.assertRaises(ValueError):
                    jev_xray.analyze_video_xray(vid, api_key="", dry_run=False)
            # CLI without --consent MUST stay dry_run (0 calls)
            out_p = tdp / "dry.json"
            with mock.patch.object(jev_xray, "call_gemini_decision_stdlib", side_effect=AssertionError("must not call")):
                rc = agent_bridge.main(["xray-jev", str(vid), "--out", str(out_p)])
            self.assertEqual(rc, 0)
            self.assertTrue(agent_bridge._read_json_file(str(out_p))["dry_run"])

        # Steep drop valley with stay >= 50 MUST downgrade fast_brain from ready -> tweak
        xray_valley = {
            "engine_id": "gemini-decision-1", "profile": "universal_short", "avg_stay_intent_100": 68.0,
            "weakest_point": {"t_sec": 8.0, "stay_intent_100": 54.0, "p_drag": 0.6},
            "drop_valleys": [{"t_sec": 8.0, "stay_intent_100": 54.0, "delta_stay_100": -18.0, "p_drag": 0.6}],
            "curve": [
                {"t_sec": 2.0, "stay_intent_100": 72.0, "p_keep_watching_next_5s": 0.72, "p_pacing_drag_or_stall": 0.3},
                {"t_sec": 8.0, "stay_intent_100": 54.0, "p_keep_watching_next_5s": 0.50, "p_pacing_drag_or_stall": 0.6},
            ],
        }
        slow_ok = {"continuity_5s": {"verdict_headline": "稳", "one_line_fix_2_5s": "保持", "score": {"overall_10": 8.5, "tier": "ready"}}}
        g = jev_xray.combine_dual_brain_gate(xray_result=xray_valley, score_5s_result=slow_ok)
        self.assertEqual(g["fast_brain"]["tier"], "tweak")
        self.assertEqual(g["overall_tier"], "tweak")


if __name__ == "__main__":
    unittest.main()
