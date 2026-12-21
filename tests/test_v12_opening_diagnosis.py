"""Tests for automated Account Opening Diagnosis (Good vs Bad Opening Playbook) in v1.2."""
import pathlib
import tempfile
import unittest

from personal import loop_memory, mm_engine


def _make_vec(overrides: dict[str, float]) -> list[float]:
    idx_map = {k: i for i, k in enumerate(mm_engine.UNIVERSAL_18D_KEYS)}
    vec = [0.5] * 18
    for k, v in overrides.items():
        vec[idx_map[k]] = v
    return vec


class TestAccountOpeningDiagnosis(unittest.TestCase):
    def test_need_more_samples_and_low_contrast_guard(self):
        d0 = mm_engine.build_account_opening_diagnosis_stdlib([])
        self.assertEqual(d0["status"], "need_more_samples")
        d_flat = mm_engine.build_account_opening_diagnosis_stdlib([
            {"op16": "a" * 16, "actual_pct": 42.0, "vec": _make_vec({}), "source_has_audio": True},
            {"op16": "b" * 16, "actual_pct": 43.5, "vec": _make_vec({}), "source_has_audio": True},
        ])
        self.assertEqual(d_flat["status"], "low_contrast_need_both")
        self.assertEqual(len(d_flat["good_examples"]), 1)
        self.assertEqual(len(d_flat["bad_examples"]), 1)

    def test_good_vs_bad_patterns_checklist_and_counterexample(self):
        samples = [
            # 3 Good openings (low bounce: 26-31%): clear topic, low ad_preach, lively face
            {"op16": "0000000000000001", "actual_pct": 26.0, "source_has_audio": True, "modality": "native_video_audio_2s",
             "vec": _make_vec({"q_clear_topic_1s": 0.9, "q_ad_preach_tone": 0.1, "q_warm_face_life": 0.9}),
             "card_summary": {"seen_0_2s": "真人近景直接亮痛点", "heard_0_2s": "自然聊天口吻"}},
            {"op16": "0000000000000002", "actual_pct": 29.0, "source_has_audio": True, "modality": "native_video_audio_2s",
             "vec": _make_vec({"q_clear_topic_1s": 0.85, "q_ad_preach_tone": 0.15, "q_warm_face_life": 0.85})},
            # Counterexample: good clip that actually had high ad_preach_tone!
            {"op16": "0000000000000003", "actual_pct": 31.0, "source_has_audio": True, "modality": "native_video_audio_2s",
             "vec": _make_vec({"q_clear_topic_1s": 0.2, "q_ad_preach_tone": 0.85, "q_warm_face_life": 0.8})},
            # 3 Bad openings (high bounce: 58-65%): vague warmup, heavy ad_preach, no face
            {"op16": "0000000000000004", "actual_pct": 58.0, "source_has_audio": True, "modality": "native_video_audio_2s",
             "vec": _make_vec({"q_clear_topic_1s": 0.2, "q_ad_preach_tone": 0.85, "q_warm_face_life": 0.2})},
            {"op16": "0000000000000005", "actual_pct": 62.0, "source_has_audio": True, "modality": "native_video_audio_2s",
             "vec": _make_vec({"q_clear_topic_1s": 0.15, "q_ad_preach_tone": 0.9, "q_warm_face_life": 0.15})},
            {"op16": "0000000000000006", "actual_pct": 65.0, "source_has_audio": True, "modality": "native_video_audio_2s",
             "vec": _make_vec({"q_clear_topic_1s": 0.1, "q_ad_preach_tone": 0.95, "q_warm_face_life": 0.1})},
        ]
        d = mm_engine.build_account_opening_diagnosis_stdlib(samples)
        self.assertEqual(d["status"], "ready")
        self.assertTrue(d["audio_dims_evaluated"])
        self.assertTrue(d["ai_deep_available"])
        self.assertEqual(len(d["good_patterns"]), 3)
        self.assertEqual(len(d["bad_patterns"]), 3)
        self.assertEqual(len(d["next_shoot_checklist"]), 3)
        self.assertGreaterEqual(len(d["counterexamples"]), 1)
        for ce in d["counterexamples"]:
            if "广告说教感" in ce["note"]:
                self.assertIn("反而偏高", ce["note"])
        self.assertIn("好开头共同做对了", d["copy_text"])

    def test_silent_and_6frame_strictly_exclude_audio_dims_and_claims(self):
        samples = [
            {"op16": f"{i:016x}", "actual_pct": 30.0 if i < 2 else 60.0,
             "source_has_audio": False, "modality": "vision_6frame_strip_no_audio",
             "vec": _make_vec({"q_audio_pleasant_sync": 0.95 if i < 2 else 0.05, "q_visual_pop_focus": 0.9 if i < 2 else 0.2}),
             "card_summary": {"seen_0_2s": "大特写主体清晰", "heard_0_2s": "这口音很地道", "felt_first_reaction": "他嗓门太大"}}
            for i in range(4)
        ]
        d = mm_engine.build_account_opening_diagnosis_stdlib(samples)
        self.assertEqual(d["status"], "preliminary")
        self.assertFalse(d["audio_dims_evaluated"])
        pat_keys = {p["key"] for p in d["good_patterns"]}
        self.assertNotIn("q_audio_pleasant_sync", pat_keys)
        self.assertIn("q_visual_pop_focus", pat_keys)
        for ex in d["good_examples"] + d["bad_examples"]:
            self.assertEqual(ex["heard_0_2s"], "")
            self.assertEqual(ex["felt_first_reaction"], "")

    def test_loop_dashboard_exposes_opening_diagnosis_immediately_after_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = pathlib.Path(tmp)
            items = [
                {"opening_sha16": f"{i + 1:016x}", "actual_pct": 28.0 + i * 10.0, "confirmed_24h": True,
                 "vec": _make_vec({"q_clear_topic_1s": 0.9 - i * 0.2, "q_ad_preach_tone": 0.1 + i * 0.2}),
                 "card_summary": {"seen_0_2s": f"样本{i}画面", "heard_0_2s": f"样本{i}原声"}}
                for i in range(4)
            ]
            res = loop_memory.import_history_references(
                data_dir,
                account_scope="meihua",
                track="talk",
                tier="tier3_flagship",
                model_id="gemini-4-neon",
                modality="native_video_audio_2s",
                source_has_audio=True,
                bank_sha=None,
                items=items,
            )
            diag = res["dashboard"]["opening_diagnosis"]
            self.assertEqual(diag["n_total"], 4)
            self.assertEqual(diag["status"], "preliminary")
            self.assertGreaterEqual(len(diag["good_patterns"]), 2)
            self.assertEqual(diag["good_examples"][0]["seen_0_2s"], "样本0画面")
            self.assertEqual(diag["good_examples"][0]["heard_0_2s"], "样本0原声")


if __name__ == "__main__":
    unittest.main()
