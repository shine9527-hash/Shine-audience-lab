"""v0.6 4-Layer Virtual Audience Engine offline tests (stdlib + FFmpeg only, zero network)."""
import json
import sqlite3
import sys
import datetime as dt
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/opening-2s/scripts"
sys.path.insert(0, str(SCRIPTS))

import calibration as cal  # noqa: E402
import media  # noqa: E402
import opening as op  # noqa: E402
import perception as perc  # noqa: E402
import semantic as sem  # noqa: E402


class Layer1PerceptionTests(unittest.TestCase):
    def test_extract_opening_perception_contract_and_brief(self):
        p = perc.extract_opening_perception(ROOT / "examples/rain.mp4")
        self.assertEqual(p["schema"], "perception-l1-v2")
        self.assertEqual(p["window_s"], [0.0, 2.0])
        v, a = p["visual"], p["audio"]
        self.assertGreaterEqual(v["frame_count"], 8)
        self.assertLessEqual(v["frame_count"], 16)
        self.assertIn("dark_opening", v)
        self.assertIn("static_trap", v)
        self.assertIn("cut_overload", v)
        self.assertIn("dead_air_opening", a)
        self.assertIn("weak_audio_opening", a)
        brief = perc.format_sensory_brief(p)
        self.assertIn("Layer-1", brief)
        self.assertIn("视觉节奏", brief)
        self.assertIn("音频时序", brief)

    def test_identical_openings_match_perception(self):
        pa = perc.extract_opening_perception(ROOT / "examples/A.mkv")
        pb = perc.extract_opening_perception(ROOT / "examples/B.mkv")
        self.assertEqual(pa["visual"]["first_frame_luma"], pb["visual"]["first_frame_luma"])
        self.assertEqual(pa["visual"]["max_static_run_ms"], pb["visual"]["max_static_run_ms"])


class Layer2VisionRewardAtomicTests(unittest.TestCase):
    def _sample_atomic(self, hook_val: int, risk_val: int) -> dict:
        d = {}
        for k in sem.ATOMIC_HOOK_KEYS:
            d[k] = hook_val
        for k in sem.ATOMIC_RISK_KEYS:
            d[k] = risk_val
        return d

    def test_atomic_scoring_monotonic_and_l1_penalty(self):
        good = sem.score_atomic_signals(self._sample_atomic(2, 0), perception={
            "visual": {"dark_opening": False, "static_trap": False, "cut_overload": False},
            "audio": {"dead_air_opening": False, "weak_audio_opening": False},
        })
        bad = sem.score_atomic_signals(self._sample_atomic(0, 2), perception={
            "visual": {"dark_opening": True, "static_trap": True, "cut_overload": False},
            "audio": {"dead_air_opening": True, "weak_audio_opening": True},
        })
        self.assertIsNotNone(good)
        self.assertIsNotNone(bad)
        self.assertEqual(good["hook_score_10"], 10)
        self.assertEqual(good["friction_score_10"], 0)
        self.assertEqual(good["l1_penalty_pp"], 0.0)
        self.assertEqual(bad["l1_penalty_pp"], 9.5)
        self.assertLess(good["cohort"]["core_match"], bad["cohort"]["core_match"])
        self.assertLess(good["cohort"]["cold_fatigued"], bad["cohort"]["cold_fatigued"])
        self.assertLess(good["cohort"]["core_match"], good["cohort"]["cold_fatigued"])

    def test_parse_hybrid_visionreward_and_traffic_drift(self):
        raw = json.dumps({
            "recognized_known_work": False,
            "confidence": "high",
            "atomic_signals": self._sample_atomic(1, 1),
            "viewer_gut": {"impulse": "hesitate", "impulse_moment_s": 0.9},
            "viewer_seats": [
                {"role": "核心粉", "saw_or_heard": "首屏字幕", "feeling": "有点慢", "choice_s1": "stay", "choice_s2": "stay", "p_leave_s1": 15, "p_leave_s2_given_s1": 15, "action": "stay", "moment_s": None},
                {"role": "路过人", "saw_or_heard": "画面平", "feeling": "一般", "choice_s1": "stay", "choice_s2": "hesitate", "p_leave_s1": 25, "p_leave_s2_given_s1": 20, "action": "hesitate", "moment_s": 1.2},
                {"role": "快划人", "saw_or_heard": "静态停顿", "feeling": "无聊划走", "choice_s1": "swipe", "choice_s2": "already_left", "p_leave_s1": 55, "p_leave_s2_given_s1": 30, "action": "swipe", "moment_s": 0.5},
            ],
            "grounded_observation": {"seen_fact": "0.04s 人物站立", "heard_fact": ""},
            "edit_diagnosis": {"decision": "inspect", "focus_second_s": 0.9, "viewer_evidence": "前1秒偏静", "minimum_edit": "加快0.3s动作", "possible_tradeoff": "铺垫略短"},
            "cohort_swipe_2s_pct": {"core_match": 20, "adjacent_curious": 35, "cold_fatigued": 60},
        })
        fake_perc = {
            "visual": {"dark_opening": False, "static_trap": True, "cut_overload": False},
            "audio": {"dead_air_opening": False, "weak_audio_opening": False},
            "event_flags": ["存在连续静态停滞段"],
        }
        res = sem.parse_semantic_response(
            raw, has_audible=True, model_id="doubao-seed-2-2-turbo-261215",
            provider="doubao", can_hear_audio=False, audience_preset="target_pool",
            perception=fake_perc, allow_legacy_fallback=True,
        )
        self.assertEqual(res["aggregation_source"], "visionreward_atomic_shrunk")
        self.assertEqual(res["scalar_mode"], "atomic_shrunk")
        self.assertEqual(res["seats_scalar_weight"], 0.0)
        res_leg = sem.parse_semantic_response(
            raw, has_audible=True, model_id="doubao-seed-2-2-turbo-261215",
            provider="doubao", can_hear_audio=False, audience_preset="target_pool",
            perception=fake_perc, scalar_mode="legacy_hybrid_70_30", allow_legacy_fallback=True,
        )
        self.assertEqual(res_leg["aggregation_source"], "visionreward_atomic_hybrid")
        self.assertIsNotNone(res["atomic_signals"])
        self.assertEqual(res["perception_flags"], ["存在连续静态停滞段"])
        self.assertIn("traffic_drift", res)
        self.assertEqual(len(res["traffic_drift"]["stages"]), 3)
        self.assertGreater(res["traffic_drift"]["drift_span_pp"], 0.0)


class Layer3And4CalibrationTests(unittest.TestCase):
    def test_empirical_bayes_shrinkage_and_anti_regression_gate(self):
        # 0 prior => zero shift
        c0 = cal.empirical_bayes_calibrate(30.0, [])
        self.assertEqual(c0["applied_delta_pp"], 0.0)
        self.assertFalse(c0["gate_active"])

        # Systematic -10pp under-prediction across 5 prior videos => shrinkage weight 5/8 = 0.625 => +6.25pp shift & gate active!
        priors = [(25.0, 35.0), (26.0, 36.0), (24.0, 34.0), (27.0, 37.0), (25.0, 35.0)]
        c5 = cal.empirical_bayes_calibrate(26.0, priors, kappa=3.0)
        self.assertTrue(c5["gate_active"])
        self.assertEqual(c5["recommended_mode"], "calibrated")
        self.assertAlmostEqual(c5["shrinkage_weight"], 0.625, places=3)
        self.assertAlmostEqual(c5["candidate_delta_pp"], 6.25, places=2)
        self.assertAlmostEqual(c5["actual_applied_delta_pp"], 6.2, places=2)
        self.assertAlmostEqual(c5["calibrated_pct"], 32.2, places=1)
        self.assertLess(c5["causal_cal_mae_pp"], c5["causal_raw_mae_pp"])

        # Unbiased alternating noise => anti-regression gate MUST stay off
        noisy = [(30.0, 34.0), (30.0, 26.0), (30.0, 34.0), (30.0, 26.0)]
        cn = cal.empirical_bayes_calibrate(30.0, noisy, kappa=3.0)
        self.assertFalse(cn["gate_active"])
        self.assertEqual(cn["recommended_mode"], "zero_shot")

    def test_opening_predict_attaches_semantic_loop_calibration(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
        ev = media.inspect_opening(ROOT / "examples/demo.mp4")
        now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.timezone.utc)
        sem_mock = {
            "source": ev["source"],
            "opening": ev["opening"],
            "provider": "doubao",
            "model": "doubao-seed-2-2-turbo-261215",
            "model_version": "v-test",
            "semantic_pct": 31.5,
            "semantic_band": [25.0, 31.5, 38.0],
            "recognized_known_work": False,
            "confidence": "medium",
            "viewer_impulse": "hesitate",
        }
        res = op.predict(conn, "demo_series", ev, now, preview=True, semantic=sem_mock)
        self.assertIn("loop_calibration", res["semantic"])
        self.assertEqual(res["semantic"]["loop_calibration"]["n_prior"], 0)
        st = op.status(conn, "demo_series", now)
        self.assertIn("semantic_loop_calibration", st)


if __name__ == "__main__":
    unittest.main()
