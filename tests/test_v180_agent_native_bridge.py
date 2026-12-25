"""End-to-end tests for DF-001 Agent-Native Multimodal Bridge (`agent_bridge.py`)."""
import pathlib
import subprocess
import tempfile
import unittest

import agent_bridge
from personal import loop_memory, mm_engine


def _make_sample_mp4(dst: pathlib.Path, *, freq: int = 440, color: str = "blue", dur: float = 6.0) -> pathlib.Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s=360x640:d={dur}:r=24",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={dur}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "16000", "-ac", "1",
        str(dst),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    return dst


def _eval_2s_payload(overrides: dict | None = None) -> dict:
    d = {k: 5 for k in mm_engine.UNIVERSAL_18D_KEYS}
    d.update({
        "q_clear_topic_1s": 8,
        "q_holistic_stay": 7,
        "q_leave_risk": 4,
        "q_dark_clutter_hard_read": 2,
        "q_static_slow_drag": 4,
        "q_visual_pop_focus": 8,
        "seen_0_1s": "亮底大字展示数据变化",
        "seen_1_2s": "红线划掉旧假设并高亮核心问题",
        "seen_0_2s": "浅色界面主标题清晰，留存曲线动态下跌",
        "heard_0_2s": "人声干脆利落直接抛出反常识疑问，无拖沓铺垫",
        "felt_first_reaction": "一眼看懂主题，节奏紧且像真实复盘",
        "waiting_for": "等它展示到底在第几秒划走",
        "motive_practical_buyer": "想看具体诊断方法",
        "motive_casual_browser": "想看反常识结果",
        "leave_trigger": "如果后面不给具体对比就会划走",
        "behavior_who_stays": "做号创作者会留下",
        "behavior_who_leaves": "纯娱乐观众可能划走",
        "one_line_edit_tip": "第1秒把核心数字再放大一档",
    })
    if overrides:
        d.update(overrides)
    return d


class TestV180AgentNativeBridge(unittest.TestCase):
    def test_slice_score_seal_import_and_provenance_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            data_dir = tdp / "data"
            vid_a = _make_sample_mp4(tdp / "a.mp4", freq=440, color="navy", dur=6.0)
            vid_b = _make_sample_mp4(tdp / "b.mp4", freq=660, color="white", dur=6.0)

            man_a = agent_bridge.slice_video_for_agent(vid_a, tdp / "slice_a")
            man_b = agent_bridge.slice_video_for_agent(vid_b, tdp / "slice_b")
            self.assertEqual(len(man_a["opening_sha16"]), 16)
            self.assertTrue(man_a["source_has_audio"])
            self.assertEqual(man_a["modality_2s"], "native_video_audio_2s")
            self.assertTrue(pathlib.Path(man_a["clip_2s_path"]).is_file())
            self.assertTrue(pathlib.Path(man_a["clip_5s_path"]).is_file())

            # 1. Score & seal video A via agent_native_sealed (0 REST API calls)
            res_a = agent_bridge.evaluate_agent_2s(
                man_a,
                _eval_2s_payload({"q_dark_clutter_hard_read": 8, "q_holistic_stay": 4, "q_leave_risk": 8, "q_static_slow_drag": 8}),
                data_dir=data_dir,
                account_scope="acct1",
                track="talk",
                seal=True,
                now_epoch=1_700_000_000.0,
            )
            self.assertEqual(res_a["provenance"], "agent_native_sealed")
            self.assertEqual(res_a["outbound_rest_api_calls"], 0)
            self.assertTrue(res_a["audio_observed"])
            self.assertEqual(res_a["prediction"]["shortboard_alert_2s"]["tier"], "critical")
            self.assertIsNotNone(res_a["sealed_ticket"])
            tid_a = res_a["sealed_ticket"]["ticket_id"]

            # Verify strict isolation: server_sealed history NEVER sees agent_native_sealed!
            agent_bridge.settle_ticket_by_id(
                data_dir,
                ticket_id=tid_a,
                actual_pct=52.0,
                published_at_epoch=1_700_000_100.0,
                observed_at_epoch=1_700_000_100.0 + 86_800.0,
                now_epoch=1_700_000_100.0 + 86_900.0,
            )
            server_hist = loop_memory.load_settled_mm_history(
                data_dir, account_scope="acct1", track="talk",
                tier="tier3_agent_native", model_id=agent_bridge.DEFAULT_MODEL,
                modality="native_video_audio_2s", source_has_audio=True,
                provenance="server_sealed", include_imported_refs=False,
            )
            agent_hist = loop_memory.load_settled_mm_history(
                data_dir, account_scope="acct1", track="talk",
                tier="tier3_agent_native", model_id=agent_bridge.DEFAULT_MODEL,
                modality="native_video_audio_2s", source_has_audio=True,
                provenance="agent_native_sealed", include_imported_refs=False,
            )
            self.assertEqual(len(server_hist), 0)
            self.assertEqual(len(agent_hist), 1)

            # 2. Import historical clip B with audio_observed preserved
            res_b = agent_bridge.evaluate_agent_2s(
                man_b,
                _eval_2s_payload(),
                data_dir=data_dir,
                account_scope="acct1",
                track="talk",
                import_actual_pct=33.67,
                import_actual_5s_pct=46.99,
            )
            self.assertEqual(res_b["imported_reference"]["imported_count"], 1)
            self.assertEqual(res_b["prediction"]["shortboard_alert_2s"]["tier"], "clear")

            # 3. Score 5s continuity + unified revision brief
            res_5s = agent_bridge.evaluate_agent_5s(
                man_b,
                {
                    "verdict_headline": "2-5秒用曲线实证接住开头",
                    "hook_expectation_0_2s": "等看具体流失秒点",
                    "what_happens_2_5s": "展示动态留存曲线与逐秒流失",
                    "drop_risk_moment": "第2秒小字略密",
                    "one_line_fix_2_5s": "放大曲线关键拐点",
                    "scores": {"same_metric_payoff": 8, "wait_vs_doubt": 7, "no_early_pitch": 9, "visual_continuity": 7},
                },
                score_2s_result=res_b,
            )
            self.assertEqual(res_5s["continuity_5s"]["score"]["tier"], "tweak")
            self.assertEqual(res_5s["track"], "talk")
            self.assertIn("赛道：talk", res_5s["shot_revision_brief"]["copy_prompt"])
            self.assertIn("0–2s + 2–5s", res_5s["shot_revision_brief"]["window_scope"])

            # 3B. Verify pk-5s-prompt emits ready-to-use swapped prompts
            prompts = agent_bridge.build_pk_5s_prompts_for_manifests(man_a, man_b)
            self.assertIn("p_first_better", prompts["prompt_fwd_a_then_b"])
            self.assertIn("p_first_better", prompts["prompt_rev_b_then_a"])
            self.assertTrue(prompts["source_has_audio_a_5s"])

            # 4. Swapped-order 0-5s PK combine
            pk = agent_bridge.combine_agent_pk_5s(
                a_id="EP01",
                b_id="EP04",
                a_manifest=man_a,
                b_manifest=man_b,
                fwd_eval={
                    "first_summary": "A偏暗", "second_summary": "B直观",
                    "first_ad_alarm": 2.0, "second_ad_alarm": 1.0,
                    "first_payoff_2_5s": 6.0, "second_payoff_2_5s": 8.0,
                    "diff_reason": "第二条实证更清楚", "p_first_better": 0.30,
                    "first_edit_tip": "提亮", "second_edit_tip": "保持",
                },
                rev_eval={
                    "first_summary": "B直观", "second_summary": "A偏暗",
                    "first_ad_alarm": 1.0, "second_ad_alarm": 2.0,
                    "first_payoff_2_5s": 8.0, "second_payoff_2_5s": 6.0,
                    "diff_reason": "第一条实证更清楚", "p_first_better": 0.74,
                    "first_edit_tip": "保持", "second_edit_tip": "提亮",
                },
            )
            self.assertEqual(pk["combined"]["verdict"], "decided")
            self.assertEqual(pk["combined"]["winner"], "EP04")
            self.assertTrue(pk["audio_observed_a"])
            self.assertTrue(pk["audio_observed_b"])

    def test_rejects_hallucinated_percentage_in_agent_eval(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            man = {"opening_sha16": "0123456789abcdef", "source_has_audio": True}
            bad = _eval_2s_payload({"felt_first_reaction": "预计2秒跳出率约42%"})
            with self.assertRaises(ValueError):
                agent_bridge.evaluate_agent_2s(man, bad, data_dir=tdp)
            bad_motive = _eval_2s_payload({"motive_practical_buyer": "想把完播率做到65%"})
            with self.assertRaises(ValueError):
                agent_bridge.evaluate_agent_2s(man, bad_motive, data_dir=tdp)
            # Verbatim on-screen analytics numbers in seen_1_2s MUST be allowed
            ok_onscreen = _eval_2s_payload({"seen_1_2s": "画面曲线留存跌到62%，红线划掉被限流"})
            res = agent_bridge.evaluate_agent_2s(man, ok_onscreen, data_dir=tdp)
            self.assertEqual(res["command"], "score-2s")

    def test_p0_p1_security_boundaries_silent_scrub_conflict_window_and_cross_provenance(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            data_dir = tdp / "data"
            # 1. Cross-provenance settlement MUST be rejected!
            srv = loop_memory.record_prepublish(
                data_dir,
                opening_sha16="aaaaaaaaaaaaaaaa",
                tier="tier2_multimodal",
                predicted_pct=40.0,
                account_scope="acct1",
                track="talk",
                model_id="doubao",
                provenance="server_sealed",
                now_epoch=1_700_000_000.0,
            )
            with self.assertRaises(ValueError):
                agent_bridge.settle_ticket_by_id(
                    data_dir,
                    ticket_id=srv["record"]["ticket_id"],
                    actual_pct=35.0,
                    published_at_epoch=1_700_000_100.0,
                    observed_at_epoch=1_700_000_100.0 + 86_800.0,
                    now_epoch=1_700_000_100.0 + 86_900.0,
                )

            # 2. Silent video MUST scrub ungrounded audio claims
            man_silent = {
                "opening_sha16": "bbbbbbbbbbbbbbbb",
                "source_has_audio": False,
                "source_has_audio_5s": False,
            }
            res_s = agent_bridge.evaluate_agent_2s(
                man_silent,
                _eval_2s_payload({"heard_0_2s": "配乐激昂口播节奏很快", "felt_first_reaction": "背景音乐太吵且画面清晰"}),
                data_dir=data_dir,
                account_scope="acct1",
                track="talk",
                seal=True,
                now_epoch=1_700_000_000.0,
            )
            self.assertFalse(res_s["audio_observed"])
            self.assertNotIn("配乐", res_s["audience_card"]["heard_0_2s"])
            self.assertNotIn("音乐", res_s["audience_card"]["felt_first_reaction"])

            # 3. Duplicate seal with conflicting prediction MUST raise TicketConflict
            with self.assertRaises(loop_memory.TicketConflict):
                agent_bridge.evaluate_agent_2s(
                    man_silent,
                    _eval_2s_payload({"q_dark_clutter_hard_read": 9, "q_holistic_stay": 2, "q_leave_risk": 9, "q_static_slow_drag": 9}),
                    data_dir=data_dir,
                    account_scope="acct1",
                    track="talk",
                    seal=True,
                    now_epoch=1_700_000_010.0,
                )

            # 4. Missing observed_at_epoch MUST NOT settle (stays early_preview, never fabricates time.time()!)
            tid = res_s["sealed_ticket"]["ticket_id"]
            r_no_obs = agent_bridge.settle_ticket_by_id(
                data_dir,
                ticket_id=tid,
                actual_pct=38.0,
                published_at_epoch=1_700_000_100.0,
                observed_at_epoch=None,
                now_epoch=1_700_000_100.0 + 86_900.0,
            )
            self.assertFalse(r_no_obs["settled_24h"])

            # 5. Late observation (>25h) MUST NOT settle as official 24h!
            r_late = agent_bridge.settle_ticket_by_id(
                data_dir,
                ticket_id=tid,
                actual_pct=38.0,
                published_at_epoch=1_700_000_100.0,
                observed_at_epoch=1_700_000_100.0 + 95_000.0,
                now_epoch=1_700_000_100.0 + 95_100.0,
            )
            self.assertFalse(r_late["settled_24h"])
            self.assertTrue(r_late.get("late_archived"))


if __name__ == "__main__":
    unittest.main()
