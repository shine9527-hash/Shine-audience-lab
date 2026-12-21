"""Regression & contract tests for exp/v1.2-rag-creator (R158 + Codex probe158 fixes).

Verifies:
  1. compute_ood_drift_stdlib detects strong out-of-distribution shifts with neutral wording
     and NEVER mutates predicted_pct.
  2. _build_audience_card parses optional v1.2 diagnostic fields (instant_payoff_hook,
     voice_ad_smell, open_loop_vs_premature_closure, action_plan_3layer), strictly blocks
     ungrounded audio claims (including dialect/volume/rate synonyms) under audio_observed=False,
     while preserving quoted visual captions.
  3. find_top_similar_references_stdlib and predict_complete_stdlib use exact seconds against
     published_at_epoch (never created_ts), handle exact 7d +/- 1s boundary, keep undated clips
     None, and preserve fixed first-ticket replay clocks.
"""
import unittest

from personal import mm_engine


class TestV12RagCreator(unittest.TestCase):
    def test_ood_drift_detects_outlier_with_neutral_wording(self):
        hist = []
        for i in range(10):
            vec = [0.50 + 0.01 * ((i + j) % 3) for j in range(18)]
            hist.append({
                "op16": f"op{i:02d}",
                "vec": vec,
                "actual_pct": 48.0 + (i % 4),
                "source_kind": "prepublish_settled_24h",
            })
        in_dist_q = [0.51] * 18
        ood_q = [0.95 if j % 2 == 0 else 0.05 for j in range(18)]

        w_in = mm_engine.compute_ood_drift_stdlib(hist, in_dist_q)
        w_out = mm_engine.compute_ood_drift_stdlib(hist, ood_q)
        self.assertTrue(w_in["active"])
        self.assertFalse(w_in["is_ood"])
        self.assertEqual(w_in["status"], "in_distribution")
        self.assertTrue(w_out["active"])
        self.assertTrue(w_out["is_ood"])
        self.assertGreaterEqual(w_out["z_ood"], 1.5)
        self.assertIn("差别较大", w_out["message"])
        self.assertNotIn("旧规律参考性下降", w_out["message"])
        self.assertNotIn("新开分组", w_out["message"])

        res = mm_engine.predict_complete_stdlib(hist, ood_q)
        self.assertIn("regime_drift_warning", res)
        self.assertTrue(res["regime_drift_warning"]["is_ood"])

    def test_audience_card_3layer_and_strict_silent_guard(self):
        payload = {
            "seen_0_2s": "红底金店前拿奶茶举起手机",
            "heard_0_2s": "普通话喊6.6元权益包",
            "felt_first_reaction": "个位数价格和金店反差强",
            "instant_payoff_hook": "金店6.6元极低门槛反差",
            "voice_ad_smell": "普通话配音略急，有轻微促销播报腔",
            "open_loop_vs_premature_closure": "动作悬在半空等待揭晓内容",
            "action_plan_3layer": {
                "edit_first": "删掉前0.4秒空停顿，直接亮出6.6元贴片",
                "visual_shot": "无需重拍",
                "audio_pace": "把语速放慢15%，改成聊天口吻",
                "falsifiable_check": "看2秒跳出是否下降且5秒完播不掉",
            },
            "behavior_who_stays": "想薅低价权益的人",
            "behavior_who_leaves": "反感促销播报的人",
            "one_line_edit_tip": "放慢首句语速并直接亮出6.6元",
        }
        card_aud = mm_engine._build_audience_card(payload, audio_observed=True, audio_note="")
        self.assertEqual(card_aud["instant_payoff_hook"], "金店6.6元极低门槛反差")
        self.assertEqual(card_aud["open_loop_vs_premature_closure"], "动作悬在半空等待揭晓内容")
        self.assertIn("促销播报腔", card_aud["voice_ad_smell"])
        self.assertTrue(card_aud["action_plan_3layer"]["present"])
        self.assertIn("语速放慢", card_aud["action_plan_3layer"]["audio_pace"])

        card_sil = mm_engine._build_audience_card(payload, audio_observed=False, audio_note="无声片段")
        self.assertEqual(card_sil["voice_ad_smell"], "")
        self.assertEqual(card_sil["action_plan_3layer"]["audio_pace"], "")
        self.assertIn("voice_ad_smell", card_sil["audio_guard_stripped_fields"])
        self.assertIn("action_plan_3layer.audio_pace", card_sil["audio_guard_stripped_fields"])
        self.assertEqual(card_sil["one_line_edit_tip"], "")

        # Adversarial silent synonym probes from Codex probe158
        for bad in ("这口音很地道", "他嗓门太大", "听得出是当地人", "说得太快了"):
            c = mm_engine._build_audience_card(
                {
                    "instant_payoff_hook": bad,
                    "open_loop_vs_premature_closure": bad,
                    "action_plan_3layer": {"edit_first": bad, "visual_shot": bad},
                },
                audio_observed=False,
                audio_note="",
            )
            self.assertEqual(c["instant_payoff_hook"], "")
            self.assertEqual(c["open_loop_vs_premature_closure"], "")
            self.assertEqual(c["action_plan_3layer"]["edit_first"], "")
            self.assertEqual(c["action_plan_3layer"]["visual_shot"], "")

        # Quoted visual caption MUST be preserved under silent mode
        c_cap = mm_engine._build_audience_card(
            {"instant_payoff_hook": "画面文字写着「这口音很地道」"},
            audio_observed=False,
            audio_note="",
        )
        self.assertEqual(c_cap["instant_payoff_hook"], "画面文字写着「这口音很地道」")

    def test_exact_7d_boundary_undated_and_replay_clock(self):
        t0 = 1_800_000_000.0
        rows = [
            {"op16": "exact_7d", "vec": [0.5] * 18, "actual_pct": 42.0, "published_at_epoch": t0 - 7 * 86400},
            {"op16": "minus_1s", "vec": [0.51] * 18, "actual_pct": 45.0, "published_at_epoch": t0 - (7 * 86400 - 1)},
            {"op16": "days_696", "vec": [0.52] * 18, "actual_pct": 46.0, "published_at_epoch": t0 - 6.96 * 86400},
            {"op16": "undated_c", "vec": [0.53] * 18, "actual_pct": 47.0, "published_at_epoch": None, "created_ts": t0 - 20 * 86400},
        ]
        refs = mm_engine.find_top_similar_references_stdlib(rows, [0.51] * 18, top_k=4, now_ts=t0)
        by_id = {r["op16"]: r for r in refs}
        self.assertIs(by_id["exact_7d"]["is_lagged_7d"], True)
        self.assertIs(by_id["minus_1s"]["is_lagged_7d"], False)
        self.assertIs(by_id["days_696"]["is_lagged_7d"], False)
        self.assertIsNone(by_id["undated_c"]["is_lagged_7d"])
        self.assertIsNone(by_id["undated_c"]["age_days"])

        # Fixed first-ticket clock replay stays stable even if replayed on a later day
        r_day0 = mm_engine.predict_complete_stdlib([rows[1]], [0.51] * 18, now_ts=t0)
        r_day0_replay = mm_engine.predict_complete_stdlib([rows[1]], [0.51] * 18, now_ts=t0)
        r_day1_live = mm_engine.predict_complete_stdlib([rows[1]], [0.51] * 18, now_ts=t0 + 86400)
        self.assertIs(r_day0["top_neighbors"][0]["is_lagged_7d"], False)
        self.assertIs(r_day0_replay["top_neighbors"][0]["is_lagged_7d"], False)
        self.assertIs(r_day1_live["top_neighbors"][0]["is_lagged_7d"], True)


if __name__ == "__main__":
    unittest.main()
