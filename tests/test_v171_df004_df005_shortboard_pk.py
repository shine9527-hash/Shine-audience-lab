"""Regression tests for DF-004 (0-2s cold-start shortboard barrel risk) & DF-005 (0-5s PK anti-bias calibration)."""
import json
import unittest
from unittest import mock

from personal import mm_engine


def _vec_from_map(overrides: dict[str, float], default: float = 5.0) -> list[float]:
    d = {k: default for k in mm_engine.UNIVERSAL_18D_KEYS}
    d.update(overrides)
    return mm_engine.vector_from_18d(d, scale="raw_0_10")


class TestV171ShortboardAndPKCalibration(unittest.TestCase):
    def test_df004_unreadable_dark_static_clip_triggers_red_shortboard_and_separates_from_clean_clip(self):
        # Clean faceless graphic/UI hit (e.g., EP01 real 33.67%): no human face, calm, clear topic, readable
        vec_clean = _vec_from_map({
            "q_ad_preach_tone": 6, "q_audio_pleasant_sync": 5, "q_awkward_mismatch": 5,
            "q_cinematic_moody_calm": 7, "q_clear_topic_1s": 8, "q_dark_clutter_hard_read": 4,
            "q_direct_speech_or_sing": 2, "q_familiar_traditional_tpl": 7, "q_high_energy_lively": 2,
            "q_holistic_stay": 5, "q_humor_or_contrast": 1, "q_leave_risk": 7,
            "q_letterbox_or_minimal_dark": 8, "q_momentum_shift": 5, "q_next_sec_pull": 5,
            "q_static_slow_drag": 7, "q_visual_pop_focus": 6, "q_warm_face_life": 2,
        })
        # Dense tiny-text dark flop (e.g., EP03 real 51.97%): 4 lethal shortboards despite high moody/speech scores
        vec_flop = _vec_from_map({
            "q_ad_preach_tone": 7, "q_audio_pleasant_sync": 5, "q_awkward_mismatch": 3,
            "q_cinematic_moody_calm": 8, "q_clear_topic_1s": 7, "q_dark_clutter_hard_read": 8,
            "q_direct_speech_or_sing": 8, "q_familiar_traditional_tpl": 8, "q_high_energy_lively": 2,
            "q_holistic_stay": 4, "q_humor_or_contrast": 3, "q_leave_risk": 8,
            "q_letterbox_or_minimal_dark": 8, "q_momentum_shift": 6, "q_next_sec_pull": 6,
            "q_static_slow_drag": 8, "q_visual_pop_focus": 7, "q_warm_face_life": 2,
        })
        # Bright structured clip with minor visual focus/pace drag (e.g., EP04_V10_B)
        vec_mid = _vec_from_map({
            "q_ad_preach_tone": 6, "q_audio_pleasant_sync": 5, "q_awkward_mismatch": 3,
            "q_cinematic_moody_calm": 1, "q_clear_topic_1s": 8, "q_dark_clutter_hard_read": 6,
            "q_direct_speech_or_sing": 2, "q_familiar_traditional_tpl": 8, "q_high_energy_lively": 1,
            "q_holistic_stay": 5, "q_humor_or_contrast": 3, "q_leave_risk": 7,
            "q_letterbox_or_minimal_dark": 2, "q_momentum_shift": 5, "q_next_sec_pull": 5,
            "q_static_slow_drag": 8, "q_visual_pop_focus": 4, "q_warm_face_life": 0,
        })

        sb_clean = mm_engine.assess_2s_shortboard_risk(vec_clean)
        sb_mid = mm_engine.assess_2s_shortboard_risk(vec_mid)
        sb_flop = mm_engine.assess_2s_shortboard_risk(vec_flop)

        self.assertFalse(sb_clean["active"])
        self.assertEqual(sb_clean["tier"], "clear")

        self.assertTrue(sb_mid["active"])
        self.assertEqual(sb_mid["tier"], "warn")
        self.assertFalse(sb_mid["capped_by_shortboard"])

        self.assertTrue(sb_flop["active"])
        self.assertEqual(sb_flop["tier"], "critical")
        self.assertEqual(sb_flop["tone"], "red")
        self.assertTrue(sb_flop["capped_by_shortboard"])
        self.assertGreaterEqual(sb_flop["flag_count"], 4)

        est_clean = mm_engine.zero_history_multimodal_estimate(vec_clean)
        est_mid = mm_engine.zero_history_multimodal_estimate(vec_mid)
        est_flop = mm_engine.zero_history_multimodal_estimate(vec_flop)

        # Must clearly separate the dark-clutter flop from both clean hit and mid clip!
        self.assertGreaterEqual(est_flop - est_clean, 10.0)
        self.assertGreaterEqual(est_flop - est_mid, 6.0)
        self.assertGreater(est_mid, est_clean)

        # predict_complete_stdlib must expose shortboard_alert_2s on cold start AND pass cleanly to revision brief
        pred = mm_engine.predict_complete_stdlib([], vec_flop, track="talk")
        self.assertIn("shortboard_alert_2s", pred)
        self.assertEqual(pred["shortboard_alert_2s"]["tier"], "critical")
        brief = mm_engine.build_shot_revision_brief_stdlib(
            audience_card={"seen_0_2s": "暗屏长文", "one_line_edit_tip": "放大标题"},
            shortboard_alert=pred["shortboard_alert_2s"],
            predicted_pct=pred["predicted_pct"],
        )
        self.assertTrue(any("高危短板必改" in x for x in brief["only_change"]))

    def test_df004_faceless_clip_not_penalized_for_zero_face_or_low_energy(self):
        # Identical universal scores, differing ONLY on face presence & lively energy
        base_map = {
            "q_clear_topic_1s": 8, "q_holistic_stay": 7, "q_leave_risk": 4,
            "q_dark_clutter_hard_read": 2, "q_static_slow_drag": 4, "q_visual_pop_focus": 8,
            "q_next_sec_pull": 7, "q_ad_preach_tone": 3, "q_awkward_mismatch": 2,
        }
        v_face = _vec_from_map({**base_map, "q_warm_face_life": 9, "q_high_energy_lively": 9})
        v_faceless = _vec_from_map({**base_map, "q_warm_face_life": 0, "q_high_energy_lively": 1})
        self.assertEqual(
            mm_engine.zero_history_multimodal_estimate(v_face),
            mm_engine.zero_history_multimodal_estimate(v_faceless),
        )

    def test_df004_calibrated_mode_shortboard_message_truthful_and_three_minor_flags_stay_warn(self):
        # 3 non-critical flags with 0 critical flags must stay warn (yellow), NOT jump to red
        vec_3_minor = _vec_from_map({
            "q_clear_topic_1s": 7, "q_holistic_stay": 6, "q_leave_risk": 6,
            "q_dark_clutter_hard_read": 4, "q_awkward_mismatch": 3,
            "q_static_slow_drag": 8, "q_visual_pop_focus": 4, "q_ad_preach_tone": 8,
        })
        sb_minor = mm_engine.assess_2s_shortboard_risk(vec_3_minor)
        self.assertEqual(sb_minor["flag_count"], 3)
        self.assertEqual(sb_minor["critical_count"], 0)
        self.assertEqual(sb_minor["tier"], "warn")
        self.assertFalse(sb_minor["capped_by_shortboard"])

        # n >= 5 calibrated mode must NOT claim cold-start uplift was added to main prediction
        vec_flop = _vec_from_map({
            "q_dark_clutter_hard_read": 8, "q_holistic_stay": 4,
            "q_leave_risk": 8, "q_static_slow_drag": 8,
        })
        hist = [
            {
                "op16": f"00000000000000{i:02d}",
                "actual_pct": 30.0 + i * 2.0,
                "vec": _vec_from_map({"q_clear_topic_1s": 5 + (i % 4)}),
                "source_kind": "imported_history_reference",
            }
            for i in range(6)
        ]
        pred_off = mm_engine.predict_complete_stdlib(hist, vec_flop, track="talk", prediction_profile="official_strict")
        sb_off = pred_off["shortboard_alert_2s"]
        self.assertTrue(sb_off["active"])
        self.assertEqual(sb_off["tier"], "critical")
        self.assertFalse(sb_off["cold_start_uplift_applied"])
        self.assertEqual(sb_off["shortboard_uplift_pp"], 0.0)
        self.assertIn("未叠加冷启加点", sb_off["message"])
        self.assertNotIn("冷启估值已按短板规则上调", sb_off["message"])

    def test_df005_pk_5s_prompt_removes_dark_gold_bias_and_penalizes_clutter_and_jargon(self):
        captured_prompts: list[str] = []

        def fake_post(_url, payload, _headers, timeout=90.0):
            msgs = payload.get("messages") or []
            for m in msgs:
                for item in (m.get("content") or []):
                    if isinstance(item, dict) and item.get("type") == "text" and "p_first_better" in str(item.get("text")):
                        captured_prompts.append(str(item["text"]))
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "p_first_better": 0.72 if len(captured_prompts) == 1 else 0.28,
                            "diff_reason": "第一条画面清晰且有实验推进，第二条暗屏密字且只抛空概念",
                            "first_ad_alarm": 2.5 if len(captured_prompts) == 1 else 4.0,
                            "second_ad_alarm": 4.0 if len(captured_prompts) == 1 else 2.5,
                            "first_payoff_2_5s": 8.0 if len(captured_prompts) == 1 else 3.0,
                            "second_payoff_2_5s": 3.0 if len(captured_prompts) == 1 else 8.0,
                            "first_summary": "清晰实证",
                            "second_summary": "暗屏空概念",
                            "first_edit_tip": "保持",
                            "second_edit_tip": "删密字加对比",
                        }, ensure_ascii=False)
                    }
                }]
            }

        with mock.patch.object(mm_engine, "_http_post_json", side_effect=fake_post):
            res = mm_engine.call_pk_5s_swapped_pair(
                "fake-ark-key",
                provider="openai_compat",
                model="doubao-seed-2-2-turbo-261215",
                strip_a_5s=b"jpgA",
                strip_b_5s=b"jpgB",
                has_audio_a=True,
                has_audio_b=True,
            )

        self.assertEqual(len(captured_prompts), 2)
        for p in captured_prompts:
            self.assertNotIn("严防黑金科技模板", p)
            self.assertNotIn("底层逻辑", p)
            self.assertNotIn("系统赋能", p)
            self.assertNotIn("太专业", p)
            self.assertIn("真实实验/界面演示", p)
            self.assertIn("空概念/黑话断崖", p)
            self.assertIn("密密麻麻看不清小字", p)
            self.assertLess(p.index('"first_payoff_2_5s"'), p.index('"p_first_better"'))
        self.assertAlmostEqual(res["p_a_when_first"], 0.72)
        self.assertAlmostEqual(res["p_b_when_first"], 0.28)


if __name__ == "__main__":
    unittest.main()
