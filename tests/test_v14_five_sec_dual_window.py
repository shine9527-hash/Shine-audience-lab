"""Shine v1.4.0 Dual-Window (0-2s + 2-5s) & Hook 5-Question Unit + HTTP E2E Tests (Codex Red-Team Hardened)."""
from __future__ import annotations

import http.client
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import room as room_mod
from personal import loop_memory, mm_engine, script_lab, web

ROOT = pathlib.Path(__file__).resolve().parents[1]
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _make_test_mp4(
    dst: pathlib.Path,
    *,
    color: str = "0x1a2233",
    dur: float = 6.0,
    audio_dur: float | None = None,
    freq: int = 440,
    silent: bool = False,
) -> pathlib.Path:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "ffmpeg required"
    adur = dur if audio_dur is None else audio_dur
    cmd = [
        ffmpeg, "-v", "error", "-y", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s=320x420:r=24:d={dur}",
        "-f", "lavfi", "-i", (f"anullsrc=r=48000:cl=mono:d={adur}" if silent else f"sine=frequency={freq}:sample_rate=48000:duration={adur}"),
        "-metadata", "title=SECRET_TITLE",
        "-metadata", "comment=SECRET_COMMENT",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "64k",
        str(dst),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    return dst


def _make_split_color_mp4(dst: pathlib.Path, *, tail_color: str) -> pathlib.Path:
    """Identical 0-2.5s blue opening, diverging tail_color in 2.5-6.0s (Codex P0-1A counterexample)."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "ffmpeg required"
    cmd = [
        ffmpeg, "-v", "error", "-y", "-nostdin",
        "-f", "lavfi", "-i", "color=c=blue:s=320x420:r=24:d=2.5",
        "-f", "lavfi", "-i", f"color=c={tail_color}:s=320x420:r=24:d=3.5",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=6.0",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map", "[v]", "-map", "2:a",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "64k",
        str(dst),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    return dst


class TestV14UnitContracts(unittest.TestCase):
    def test_room_html_v14_contracts_and_no_banned_terms(self):
        html = (ROOT / "room.html").read_text(encoding="utf8")
        self.assertEqual(html.count("<script>"), 1)
        self.assertNotIn("\u5baa\u6cd5", html)
        for token in [
            'id="win2s"',
            'id="win5s"',
            'id="pk5sBtn"',
            "mm/diagnose-5s",
            "pk/compare-5s",
            "actual_5s_pct",
            "Hook 5 秒防自嗨五问诊断",
            "2–5 秒续看诊断",
            "本号 5 秒历史对照",
            "destination_host",
        ]:
            self.assertIn(token, html)

    @unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg/ffprobe")
    def test_slice_strict_5s_mp4_short_clip_and_audio_longer_than_video(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td)
            # Valid 6.0s clip passes
            src_ok = _make_test_mp4(p / "src_ok.mp4", dur=6.0, freq=520, silent=False)
            res = mm_engine.slice_strict_5s_mp4(src_ok, p / "strict5.mp4")
            self.assertGreaterEqual(res["video_duration_s"], 4.85)
            self.assertLessEqual(res["video_duration_s"], 5.25)
            self.assertTrue(res["has_audio"])

            # Valid 4.95s clip passes within explicit 150ms tolerance
            src_495 = _make_test_mp4(p / "src_495.mp4", dur=4.95, silent=True)
            res495 = mm_engine.slice_strict_5s_mp4(src_495, p / "strict495.mp4")
            self.assertGreaterEqual(res495["video_duration_s"], 4.85)

            # P1-1: 2.1s silent clip MUST be rejected (no silent-audio padding disguise)
            src_21 = _make_test_mp4(p / "src_21.mp4", dur=2.1, silent=True)
            with self.assertRaises(ValueError):
                mm_engine.slice_strict_5s_mp4(src_21, p / "out21.mp4")

            # P1-1: 2.1s video + 5.5s audio MUST also be rejected
            src_av = _make_test_mp4(p / "src_av.mp4", dur=2.1, audio_dur=5.5, freq=440)
            with self.assertRaises(ValueError):
                mm_engine.slice_strict_5s_mp4(src_av, p / "outav.mp4")

    def test_call_continuity_2_5s_doubao_shortboard_audio_and_pred_pct_guard(self):
        captured = {}

        def _fake_post(url, payload, headers, timeout=90.0):
            captured["payload"] = payload
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "verdict_headline": "前2秒说数据，第3秒突然推销",
                            "hook_expectation_0_2s": "观众等看数据对比",
                            "what_happens_2_5s": "第3秒背景音乐很燃，并切去卖工具",
                            "drop_risk_moment": "第3秒切白底密字表",
                            "one_line_fix_2_5s": "把同一指标对比提前到第3秒",
                            "scores": {
                                "same_metric_payoff": 3,
                                "wait_vs_doubt": 7,
                                "no_early_pitch": 7,
                                "visual_continuity": 7,
                            },
                        }, ensure_ascii=False)
                    }
                }]
            }

        with mock.patch.object(mm_engine, "_http_post_json", side_effect=_fake_post):
            card = mm_engine.call_continuity_2_5s(
                "fake-ark-key",
                provider="openai_compat",
                model="doubao-seed-2-2-turbo-261215",
                strip_5s_jpg=b"\xff\xd8\xff\xd9",
                source_has_audio=True,
            )
        self.assertEqual(captured["payload"].get("reasoning_effort"), "minimal")
        self.assertFalse(card["audio_observed"])
        self.assertEqual(card["score"]["tone"], "red")
        self.assertTrue(card["score"]["capped_by_shortboard"])
        self.assertEqual(card["what_happens_2_5s"], "")

        # P1-4: Fabricated 5s completion % in video diagnosis MUST be rejected
        def _fake_bad_pct(*args, **kwargs):
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "verdict_headline": "这条预计完播率81%",
                            "hook_expectation_0_2s": "等看结果",
                            "what_happens_2_5s": "直接出结果",
                            "drop_risk_moment": "无",
                            "one_line_fix_2_5s": "保留",
                            "scores": {"same_metric_payoff": 7, "wait_vs_doubt": 7, "no_early_pitch": 7, "visual_continuity": 7},
                        }, ensure_ascii=False)
                    }
                }]
            }

        with mock.patch.object(mm_engine, "_http_post_json", side_effect=_fake_bad_pct):
            with self.assertRaises(ValueError):
                mm_engine.call_continuity_2_5s(
                    "fake-ark-key",
                    provider="openai_compat",
                    model="doubao-seed-2-2-turbo-261215",
                    strip_5s_jpg=b"\xff\xd8\xff\xd9",
                )

    def test_p1_6_relabel_no_time_mangle_missing_scores_and_mixed_audio(self):
        # "第二秒" must NEVER become "B 片秒"!
        self.assertEqual(
            mm_engine._relabel_pk_ab("第一条在第二秒比第二条清楚", "A 片", "B 片"),
            "A 片在第二秒比B 片清楚",
        )

        # Missing sub-scores stay None (NEVER fabricated as 5.0) + mixed audio hides unattributed sound
        replies = [
            {"candidates": [{"content": {"parts": [{"text": json.dumps({
                "p_first_better": 0.72,
                "diff_reason": "第一条配乐鼓点清楚，在第二秒比第二条清楚。",
                "first_summary": "背景音乐很燃",
                "second_summary": "人声自然清楚",
                "first_edit_tip": "保留",
                "second_edit_tip": "保留",
            }, ensure_ascii=False)}]}}]},
            {"candidates": [{"content": {"parts": [{"text": json.dumps({
                "p_first_better": 0.28,
                "diff_reason": "第二条节奏更好",
                "first_summary": "声音清楚",
                "second_summary": "画面利落",
                "first_edit_tip": "保留",
                "second_edit_tip": "保留",
            }, ensure_ascii=False)}]}}]},
        ]
        with mock.patch.object(mm_engine, "_http_post_json", side_effect=replies):
            out = mm_engine.call_pk_5s_swapped_pair(
                "fake-gkey",
                provider="gemini",
                model="gemini-4-neon",
                mp4_a_5s=b"a5",
                mp4_b_5s=b"b5",
                has_audio_a=False,
                has_audio_b=True,
            )
        self.assertTrue(out["scores_incomplete"])
        self.assertIsNone(out["card_a"]["ad_alarm_0_2s"])
        self.assertIsNone(out["card_b"]["payoff_2_5s"])
        # Mixed audio: silent A must have audio claim scrubbed & unattributed mixed diff_reason hidden
        self.assertNotIn("音乐", out["card_a"]["summary"])
        self.assertEqual(out["diff_reason_ab"], "")

    def test_p1_2_p1_3_p1_9_loop_memory_zero_impossible_config_and_late(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = pathlib.Path(td)
            # P1-2: 10/0 and 0/40 (zero values!) must NOT be dropped as falsy
            loop_memory.import_history_references(
                data_dir, account_scope="acct5s", track="talk", tier="tier1_local",
                model_id="local_fixed", modality="local_only", source_has_audio=False, bank_sha=None,
                items=[
                    {"opening_sha16": "0000000000000001", "actual_pct": 10.0, "actual_5s_pct": 0.0, "confirmed_24h": True},
                    {"opening_sha16": "0000000000000002", "actual_pct": 0.0, "actual_5s_pct": 40.0, "confirmed_24h": True},
                    # Impossible pairs: 60/70 (70 > 40) and 100/2 (denom 0)
                    {"opening_sha16": "0000000000000003", "actual_pct": 60.0, "actual_5s_pct": 70.0, "confirmed_24h": True},
                    {"opening_sha16": "0000000000000004", "actual_pct": 100.0, "actual_5s_pct": 2.0, "confirmed_24h": True},
                ],
            )
            dash = loop_memory.get_loop_dashboard(data_dir, account_scope="acct5s", track="talk")
            fs = dash["five_sec_summary"]
            self.assertEqual(fs["n_with_5s"], 4)
            self.assertEqual(fs["n_valid_5s"], 2)
            self.assertEqual(fs["n_incompatible_5s"], 2)
            self.assertAlmostEqual(fs["mean_5s_pct"], 20.0, places=2)
            self.assertAlmostEqual(fs["mean_2s_to_5s_survival_pct"], 20.0, places=1)
            self.assertFalse(fs["ready_for_5s_ref"])

            # P1-3: Mixing 2 more clips in a DIFFERENT config must NOT reach ready_for_5s_ref
            loop_memory.import_history_references(
                data_dir, account_scope="acct5s", track="talk", tier="tier2_multimodal",
                model_id="doubao", modality="vision_6frame", source_has_audio=False, bank_sha=None,
                items=[
                    {"opening_sha16": "0000000000000005", "actual_pct": 30.0, "actual_5s_pct": 50.0, "vec": [0.5] * 18, "confirmed_24h": True},
                    {"opening_sha16": "0000000000000006", "actual_pct": 35.0, "actual_5s_pct": 45.0, "vec": [0.5] * 18, "confirmed_24h": True},
                    {"opening_sha16": "0000000000000007", "actual_pct": 25.0, "actual_5s_pct": 55.0, "vec": [0.5] * 18, "confirmed_24h": True},
                ],
            )
            dash2 = loop_memory.get_loop_dashboard(data_dir, account_scope="acct5s", track="talk")
            fs2 = dash2["five_sec_summary"]
            self.assertEqual(fs2["cohort_count"], 2)
            self.assertFalse(fs2["ready_for_5s_ref"])
            self.assertEqual(fs2["n_valid_5s"], 3)  # Largest single cohort has 3 valid clips

            # Codex R2 P1-4: Tiny denominator anomaly 99.99 / 0.50 MUST be rejected as incompatible (NOT 100% survival!)
            # and 100 / 0 is valid 5s record with survival=None (not fake 100%)
            loop_memory.import_history_references(
                data_dir, account_scope="acctTiny", track="talk", tier="tier1_local",
                model_id="local_fixed", modality="local_only", source_has_audio=False, bank_sha=None,
                items=[
                    {"opening_sha16": f"000000000000010{i}", "actual_pct": 99.99, "actual_5s_pct": 0.50, "confirmed_24h": True}
                    for i in range(5)
                ],
            )
            dash_tiny = loop_memory.get_loop_dashboard(data_dir, account_scope="acctTiny", track="talk")
            fs_t = dash_tiny["five_sec_summary"]
            self.assertEqual(fs_t["n_valid_5s"], 0)
            self.assertEqual(fs_t["n_incompatible_5s"], 5)
            self.assertFalse(fs_t["ready_for_5s_ref"])
            self.assertIsNone(fs_t["mean_2s_to_5s_survival_pct"])

            # Codex R2 P1-3: Same tier/audio but DIFFERENT model_id/bank_sha MUST stay separate cohorts
            loop_memory.import_history_references(
                data_dir, account_scope="acctCfg", track="talk", tier="tier2_multimodal",
                model_id="model_A", modality="vision_6frame", source_has_audio=False, bank_sha="bank1",
                items=[{"opening_sha16": f"000000000000020{i}", "actual_pct": 30.0, "actual_5s_pct": 50.0, "vec": [0.5] * 18, "confirmed_24h": True} for i in range(3)],
            )
            loop_memory.import_history_references(
                data_dir, account_scope="acctCfg", track="talk", tier="tier2_multimodal",
                model_id="model_B", modality="vision_6frame", source_has_audio=False, bank_sha="bank2",
                items=[{"opening_sha16": f"000000000000030{i}", "actual_pct": 30.0, "actual_5s_pct": 50.0, "vec": [0.5] * 18, "confirmed_24h": True} for i in range(2)],
            )
            dash_cfg = loop_memory.get_loop_dashboard(data_dir, account_scope="acctCfg", track="talk")
            self.assertEqual(dash_cfg["five_sec_summary"]["cohort_count"], 2)
            self.assertFalse(dash_cfg["five_sec_summary"]["ready_for_5s_ref"])

            # P1-9: Late settlement (>90000s) preserves actual_5s_pct in late_archive, NOT in official/five_sec_summary
            pub_ts = time.time() - 95000.0
            tix = loop_memory.record_prepublish(
                data_dir, account_scope="acct5s", track="talk", tier="tier1_local",
                model_id="local_fixed", modality="local_only", source_has_audio=False, bank_sha=None,
                opening_sha16="00000000000000aa", predicted_pct=35.0, now_epoch=pub_ts - 60.0,
            )
            tid = tix["record"]["ticket_id"]
            late_res = loop_memory.settle_actual(
                data_dir, ticket_id=tid, account_scope="acct5s", opening_sha16="00000000000000aa",
                actual_pct=40.0, actual_5s_pct=24.0,
                published_at_epoch=pub_ts, observed_at_epoch=pub_ts + 90001.0,
            )
            self.assertTrue(late_res["late_archived"])
            self.assertFalse(late_res["settled_24h"])
            self.assertEqual(late_res["record"]["late_archive"]["actual_5s_pct"], 24.0)
            self.assertIsNone(late_res["record"]["actual_5s_pct"])
            # Backfill within 24-25h window stores official 5s separately
            ok_res = loop_memory.settle_actual(
                data_dir, ticket_id=tid, account_scope="acct5s", opening_sha16="00000000000000aa",
                actual_pct=38.0, actual_5s_pct=41.0,
                published_at_epoch=pub_ts, observed_at_epoch=pub_ts + 86500.0,
            )
            self.assertTrue(ok_res["settled_24h"])
            self.assertEqual(ok_res["record"]["actual_5s_pct"], 41.0)
            self.assertEqual(ok_res["record"]["late_archive"]["actual_5s_pct"], 24.0)

    def test_p1_4_p1_5_script_lab_pct_and_opening_only_guards(self):
        # P1-5: 20-digit number after 16 chars MUST NOT be swallowed into hook_3s_text
        sl = script_lab.slice_first_3s_hook("一二三四五六七八九十一二三四五六12345678901234567890")
        self.assertNotIn("12345678901234567890", sl["hook_3s_text"])

        # P1-4: Source "折扣43%" MUST NOT allow "这条预计完播率43%"; unseen "67%" MUST NOT be whitelisted
        an_short = script_lab.analyze_script_local({
            "mode": "solo", "include_body": False,
            "script_a": "今天给大家看全场折扣43%的实测对比，后面还有隐藏67%数据。",
            "visual_a": "直接拿样品测试",
        })
        base_ai = {
            "verdict_headline": "直奔对比主题，够干脆",
            "first_3s_reaction": "想看实测怎么比",
            "buyer_viewer": "刚需会留",
            "casual_viewer": "不啰嗦",
            "authentic_vs_ad": "有实测动作",
            "full_arc_note": "下一镜给实测对比",
            "rewrite_hook_3s": "全场直降，先测耐不耐用。",
            "first_frame_action": "双手直接拉测试",
            "scores": {"instant_clarity": 8, "relevance": 8, "low_ad_smell": 8, "want_next_sec": 8},
        }
        with mock.patch.object(script_lab, "_call_text_llm_json", return_value=base_ai):
            res_ok = script_lab.call_ai_script_solo("fake-key", local_analysis=an_short)
        self.assertTrue(res_ok["window_2_5s_is_suggestion"])

        for bad_headline in (
            "这条预计完播率43%",
            "跳出67%",
            "预计能看满五秒的有81%",
            "这条的完播率会是43%",
            "完播率将达百分之八十一",
            "这条有八成观众会看完",
        ):
            bad = dict(base_ai, verdict_headline=bad_headline)
            with mock.patch.object(script_lab, "_call_text_llm_json", return_value=bad):
                with self.assertRaises(ValueError, msg=f"Should reject: {bad_headline}"):
                    script_lab.call_ai_script_solo("fake-key", local_analysis=an_short)

        # Codex R2 P1-2: "别划走，这件外套折扣43%" MUST still reject "这条的完播率会是43%"!
        an_disc = script_lab.analyze_script_local({
            "mode": "solo", "include_body": True,
            "script_a": "别划走，这件外套折扣43%，直接看面料细节。",
            "visual_a": "手摸面料",
        })
        for bad_h in (
            "这条的完播率会是43%",
            "完播率将达百分之八十一",
            "这条有八成观众会看完",
            "这条有8成观众会看完",
            "完播率能到八成",
            "看完的占80%",
        ):
            bad = dict(base_ai, verdict_headline=bad_h)
            with mock.patch.object(script_lab, "_call_text_llm_json", return_value=bad):
                with self.assertRaises(ValueError, msg=f"Should reject solo: {bad_h}"):
                    script_lab.call_ai_script_solo("fake-key", local_analysis=an_disc)
            # Same colloquial/Arabic ratio claims MUST also be rejected in 5s video diagnosis
            bad_5s = {"choices": [{"message": {"content": json.dumps({
                "verdict_headline": bad_h, "hook_expectation_0_2s": "等", "what_happens_2_5s": "演",
                "drop_risk_moment": "无", "one_line_fix_2_5s": "留",
                "scores": {k: 7 for k, _ in mm_engine.FIVE_SEC_DIMS},
            }, ensure_ascii=False)}}]}
            with mock.patch.object(mm_engine, "_http_post_json", return_value=bad_5s):
                with self.assertRaises(ValueError, msg=f"Should reject 5s video: {bad_h}"):
                    mm_engine.call_continuity_2_5s("fake-key", provider="openai_compat", model="mock", strip_5s_jpg=b"x")

        # Ordinary product discount "折扣43%" MUST still pass in both solo and 5s video
        with mock.patch.object(script_lab, "_call_text_llm_json", return_value=dict(base_ai, verdict_headline="折扣43%")):
            self.assertEqual(script_lab.call_ai_script_solo("fake-key", local_analysis=an_disc)["verdict_headline"], "折扣43%")

        # Codex R3 P1-A: PK cross-draft & cross-metric isolation (AB & BA)
        an_pk = script_lab.analyze_script_local({
            "mode": "pk", "include_body": False,
            "script_a": "上一条跳出率43%，我是怎么改的呢？",
            "script_b": "第一句话就点题，有人愿意看吗？",
        })
        # Cross-draft + cross-metric ("稿件二的完播率43%") rejected in AB and BA
        bad_ab = {"winner": "2", "margin": "clear", "reason_3s": "稿件二的完播率43%", "draft_1_viewer_thought": "好奇", "draft_2_viewer_thought": "好奇"}
        ok_pass = {"winner": "1", "margin": "clear", "reason_3s": "这句话能听懂", "draft_1_viewer_thought": "好奇", "draft_2_viewer_thought": "好奇"}
        with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=[bad_ab, ok_pass]):
            with self.assertRaises(ValueError):
                script_lab.call_ai_script_pk("fake-key", local_analysis=an_pk)
        # Reversed BA: draft 1 is B, draft 2 is A; attributing A's 43% to draft 1 (B) rejected
        with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=[ok_pass, {"winner": "1", "margin": "clear", "reason_3s": "稿件一跳出率43%", "draft_1_viewer_thought": "好", "draft_2_viewer_thought": "好"}]):
            with self.assertRaises(ValueError):
                script_lab.call_ai_script_pk("fake-key", local_analysis=an_pk)
        # Rewriting history into best_rewrite_hook_3s as a retention ratio rejected
        with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=[dict(ok_pass, best_rewrite_hook_3s="完播率43%怎么做到"), ok_pass]):
            with self.assertRaises(ValueError):
                script_lab.call_ai_script_pk("fake-key", local_analysis=an_pk)
        # Accurate same-draft same-metric historical quote passes cleanly
        ok_quote = {"winner": "2", "margin": "clear", "reason_3s": "稿件一提到上一条跳出率43%", "draft_1_viewer_thought": "好奇", "draft_2_viewer_thought": "好奇"}
        with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=[ok_quote, ok_pass]):
            pk_res = script_lab.call_ai_script_pk("fake-key", local_analysis=an_pk)
        self.assertIn("上一条跳出率43%", pk_res["reason_ab"])


@unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg/ffprobe")
class TestV14HttpEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.db_path = self.root / "test_v14.sqlite"
        self.orig_data = web.t.DATA
        web.t.DATA = self.root / "personal_data"
        web.t.DATA.mkdir(parents=True, exist_ok=True)
        self.srv = room_mod.HTTPServer(("127.0.0.1", 0), room_mod.Room)
        self.port = self.srv.server_port
        self.srv.host = f"127.0.0.1:{self.port}"
        self.srv.db_path = self.db_path
        self.token = room_mod.TOKEN
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.clip_a = _make_test_mp4(self.root / "a.mp4", color="0x112233", dur=6.0, freq=440)
        self.clip_b = _make_test_mp4(self.root / "b.mp4", color="0x442211", dur=6.0, freq=660)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        web.t.DATA = self.orig_data
        self.tmp.cleanup()

    def _req(self, path: str, body: bytes | dict, *, content_type: str = "application/json", x_fields: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"Origin": f"http://{self.srv.host}", "X-Room": self.token, "Content-Type": content_type}
        if x_fields is not None:
            headers["X-Fields"] = x_fields
        raw = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode("utf8")
        conn.request("POST", path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf8"))
        conn.close()
        return resp.status, data

    def test_p0_1_same_2s_diff_3s_succeeds_and_same_visual_diff_audio_blocked_on_vision(self):
        # P0-1A: Same 0-2.5s blue, different 2.5-6s red vs green
        c1 = _make_split_color_mp4(self.root / "split_red.mp4", tail_color="red")
        c2 = _make_split_color_mp4(self.root / "split_green.mp4", tail_color="green")
        _, d1 = self._req("/personal/pk/stage?include_5s=1", c1.read_bytes(), content_type="application/octet-stream", x_fields="account_scope=u14&track=talk&ext=mp4")
        _, d2 = self._req("/personal/pk/stage?include_5s=1", c2.read_bytes(), content_type="application/octet-stream", x_fields="account_scope=u14&track=talk&ext=mp4")
        self.assertEqual(d1["opening_sha16"], d2["opening_sha16"])
        self.assertTrue(d1["has_5s_slice"] and d2["has_5s_slice"])
        self.assertNotEqual(d1["payload_sha_5s"], d2["payload_sha_5s"])

        with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark-v14", "GEMINI_API_KEY": ""}, clear=False):
            sc, pv = self._req("/personal/pk/compare-5s", {
                "stage_a": d1["stage_id"], "stage_b": d2["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True
            })
            self.assertEqual(sc, 200, pv)
            self.assertEqual(pv["destination_host"], "ark.cn-beijing.volces.com")
            fake_pk = {
                "schema": "shine-pk-5s-swapped-v1", "model": "doubao-seed-2-2-turbo-261215", "provider": "openai_compat",
                "modality": "vision_10frame_strip_5s_no_audio", "audio_observed_a": False, "audio_observed_b": False,
                "outbound_calls": 2, "p_a_when_first": 0.80, "p_b_when_first": 0.22,
                "diff_reason_ab": "A 片更稳", "diff_reason_ba": "A 片更稳", "scores_incomplete": False,
                "card_a": {"ad_alarm_0_2s": 2.0, "payoff_2_5s": 8.5, "summary": "自然", "one_line_edit_tip": "保留"},
                "card_b": {"ad_alarm_0_2s": 7.5, "payoff_2_5s": 4.0, "summary": "偏弱", "one_line_edit_tip": "改第3秒"},
                "gepa_criteria_used": [],
            }
            with mock.patch.object(mm_engine, "call_pk_5s_swapped_pair", return_value=fake_pk):
                sc2, r2 = self._req("/personal/pk/compare-5s", {
                    "stage_a": d1["stage_id"], "stage_b": d2["stage_id"], "account_scope": "u14", "track": "talk",
                    "dry_run": False, "preview_token": pv["preview_token"], "consent": "pk-5s-once"
                })
            self.assertEqual(sc2, 200, r2)
            self.assertEqual(r2["winner"], "A")
            self.assertIn("前 5 秒", r2["reason"])
            self.assertNotIn("前 2 秒", r2["reason"])

        # P0-1B: Same visual frames, different audio -> Doubao vision-only blocked at 0 cost; Gemini allowed
        va1 = _make_test_mp4(self.root / "va1.mp4", color="0x223344", dur=6.0, freq=440)
        va2 = _make_test_mp4(self.root / "va2.mp4", color="0x223344", dur=6.0, freq=880)
        _, da1 = self._req("/personal/pk/stage", va1.read_bytes(), content_type="application/octet-stream", x_fields="account_scope=u14&track=talk&ext=mp4&include_5s=1")
        _, da2 = self._req("/personal/pk/stage", va2.read_bytes(), content_type="application/octet-stream", x_fields="account_scope=u14&track=talk&ext=mp4&include_5s=1")
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark-v14", "GEMINI_API_KEY": "fake-gem-v14"}, clear=False):
            sc_v, dv = self._req("/personal/pk/compare-5s", {
                "stage_a": da1["stage_id"], "stage_b": da2["stage_id"], "account_scope": "u14", "track": "talk",
                "provider": "openai_compat", "dry_run": True
            })
            self.assertEqual(sc_v, 400, dv)
            self.assertEqual(dv.get("code"), "equivalent_5s_inputs")
            sc_g, dg = self._req("/personal/pk/compare-5s", {
                "stage_a": da1["stage_id"], "stage_b": da2["stage_id"], "account_scope": "u14", "track": "talk",
                "provider": "gemini", "dry_run": True
            })
            self.assertEqual(sc_g, 200, dg)
            self.assertEqual(dg["destination_host"], "generativelanguage.googleapis.com")

    def test_p0_2_p0_3_p1_1_p1_7_endpoint_errors_short_clip_and_concurrency(self):
        # P1-1: Short 2.1s clip preserves valid 2s stage, disables 5s
        short_clip = _make_test_mp4(self.root / "short21.mp4", color="0x112233", dur=2.1, silent=True)
        sc_s, ds = self._req("/personal/pk/stage", short_clip.read_bytes(), content_type="application/octet-stream", x_fields="account_scope=u14&track=talk&ext=mp4&include_5s=1")
        self.assertEqual(sc_s, 200, ds)
        self.assertFalse(ds["has_5s_slice"])
        self.assertTrue(bool(ds.get("five_sec_unavailable_reason")))

        _, da = self._req("/personal/pk/stage", self.clip_a.read_bytes(), content_type="application/octet-stream", x_fields="account_scope=u14&track=talk&ext=mp4&include_5s=1")

        # P0-2: Plain HTTP ARK_BASE_URL rejected (400, 0 calls); custom HTTPS disclosed
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark", "ARK_BASE_URL": "http://insecure.example/v1"}, clear=False):
            c_http, d_http = self._req("/personal/mm/diagnose-5s", {"stage_id": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            self.assertEqual(c_http, 400, d_http)

        with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark", "ARK_BASE_URL": "https://proxy.example.test/v1"}, clear=False):
            c_cust, d_cust = self._req("/personal/mm/diagnose-5s", {"stage_id": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            self.assertEqual(c_cust, 200, d_cust)
            self.assertEqual(d_cust["destination_host"], "proxy.example.test")
            self.assertTrue(d_cust["is_custom_endpoint"])

        # P1-7: String "false" for dry_run rejected (400)
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark", "ARK_BASE_URL": "https://ark.cn-beijing.volces.com/api/v3"}, clear=False):
            c_str, _ = self._req("/personal/mm/diagnose-5s", {
                "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": "false",
                "preview_token": d_cust["preview_token"], "consent": "diagnose-5s-once"
            })
            self.assertEqual(c_str, 400)

            # P0-3: Timeout 504 at real HTTP exit preserves exact Chinese billing warning & attempted_requests=1
            _, pv = self._req("/personal/mm/diagnose-5s", {"stage_id": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            with mock.patch.object(mm_engine, "_http_post_json", side_effect=TimeoutError("read timed out")):
                c_504, d_504 = self._req("/personal/mm/diagnose-5s", {
                    "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk",
                    "dry_run": False, "preview_token": pv["preview_token"], "consent": "diagnose-5s-once"
                })
            self.assertEqual(c_504, 504, d_504)
            self.assertIn("可能已计费", d_504["error"])
            self.assertTrue(d_504.get("may_have_billed"))
            self.assertEqual(d_504.get("attempted_requests"), 1)

            # P1-7: Concurrent in-flight lock blocks 2nd valid token for identical material (409, only 1 call!)
            _, pv1 = self._req("/personal/mm/diagnose-5s", {"stage_id": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            _, pv2 = self._req("/personal/mm/diagnose-5s", {"stage_id": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            entered = threading.Event()
            release = threading.Event()
            calls = {"n": 0}

            def _slow_diag_http(*args, **kwargs):
                calls["n"] += 1
                entered.set()
                release.wait(timeout=5.0)
                return {
                    "choices": [{
                        "message": {
                            "content": json.dumps({
                                "verdict_headline": "接住", "hook_expectation_0_2s": "等", "what_happens_2_5s": "演",
                                "drop_risk_moment": "无", "one_line_fix_2_5s": "保留",
                                "scores": {"same_metric_payoff": 8, "wait_vs_doubt": 8, "no_early_pitch": 8, "visual_continuity": 8},
                            }, ensure_ascii=False)
                        }
                    }]
                }

            res_box = {}
            def _worker(tag, tok):
                res_box[tag] = self._req("/personal/mm/diagnose-5s", {
                    "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk",
                    "dry_run": False, "preview_token": tok, "consent": "diagnose-5s-once"
                })

            with mock.patch.object(mm_engine, "_http_post_json", side_effect=_slow_diag_http):
                t1 = threading.Thread(target=_worker, args=("r1", pv1["preview_token"]))
                t1.start()
                self.assertTrue(entered.wait(timeout=3.0))
                t2 = threading.Thread(target=_worker, args=("r2", pv2["preview_token"]))
                t2.start()
                t2.join(timeout=5.0)
                release.set()
                t1.join(timeout=5.0)

            self.assertEqual(calls["n"], 1)
            self.assertEqual(res_box["r1"][0], 200)
            self.assertEqual(res_box["r1"][1].get("attempted_requests"), 1)
            self.assertEqual(res_box["r2"][0], 409)
            self.assertEqual(res_box["r2"][1].get("code"), "five_sec_in_flight")
            self.assertEqual(res_box["r2"][1].get("attempted_requests"), 0)
            self.assertFalse(res_box["r2"][1].get("may_have_billed"))

            # Codex R2 P0-1: Expired/invalid preview token returns 409 with attempted_requests=0, may_have_billed=False
            c_exp, d_exp = self._req("/personal/mm/diagnose-5s", {
                "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk",
                "dry_run": False, "preview_token": "expired_or_invalid_tok", "consent": "diagnose-5s-once"
            })
            self.assertEqual(c_exp, 409)
            self.assertEqual(d_exp.get("attempted_requests"), 0)
            self.assertFalse(d_exp.get("may_have_billed"))

            # Codex R2 P0-1: PK Pass-1 timeout reports attempted_requests=1 (NOT 2!); Pass-2 timeout reports 2!
            _, db = self._req("/personal/pk/stage", self.clip_b.read_bytes(), content_type="application/octet-stream", x_fields="account_scope=u14&track=talk&ext=mp4&include_5s=1")
            _, pkp1 = self._req("/personal/pk/compare-5s", {"stage_a": da["stage_id"], "stage_b": db["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            with mock.patch.object(mm_engine, "_http_post_json", side_effect=TimeoutError("pass 1 timeout")):
                c_p1, d_p1 = self._req("/personal/pk/compare-5s", {
                    "stage_a": da["stage_id"], "stage_b": db["stage_id"], "account_scope": "u14", "track": "talk",
                    "dry_run": False, "preview_token": pkp1["preview_token"], "consent": "pk-5s-once"
                })
            self.assertEqual(c_p1, 504, d_p1)
            self.assertEqual(d_p1.get("attempted_requests"), 1)
            self.assertTrue(d_p1.get("may_have_billed"))

            _, pkp2 = self._req("/personal/pk/compare-5s", {"stage_a": da["stage_id"], "stage_b": db["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            ok_pass1 = {"choices": [{"message": {"content": json.dumps({"p_first_better": 0.7, "diff_reason": "A更稳", "first_ad_alarm": 2, "second_ad_alarm": 7, "first_payoff_2_5s": 8, "second_payoff_2_5s": 4, "first_summary": "好", "second_summary": "差", "first_edit_tip": "留", "second_edit_tip": "改"}, ensure_ascii=False)}}]}
            with mock.patch.object(mm_engine, "_http_post_json", side_effect=[ok_pass1, TimeoutError("pass 2 timeout")]):
                c_p2, d_p2 = self._req("/personal/pk/compare-5s", {
                    "stage_a": da["stage_id"], "stage_b": db["stage_id"], "account_scope": "u14", "track": "talk",
                    "dry_run": False, "preview_token": pkp2["preview_token"], "consent": "pk-5s-once"
                })
            self.assertEqual(c_p2, 504, d_p2)
            self.assertEqual(d_p2.get("attempted_requests"), 2)
            self.assertTrue(d_p2.get("may_have_billed"))

            # Codex R2 P1-1: Reverse-order concurrent PK (A,B) vs (B,A) blocks 2nd with 409 (only 2 total calls, NOT 4!)
            _, pk_ab = self._req("/personal/pk/compare-5s", {"stage_a": da["stage_id"], "stage_b": db["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            _, pk_ba = self._req("/personal/pk/compare-5s", {"stage_a": db["stage_id"], "stage_b": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True})
            ent_pk = threading.Event()
            rel_pk = threading.Event()
            pk_http_calls = {"n": 0}

            def _slow_pk_http(*args, **kwargs):
                pk_http_calls["n"] += 1
                ent_pk.set()
                rel_pk.wait(timeout=5.0)
                return ok_pass1

            pk_box = {}
            def _pk_worker(tag, sa, sb, tok):
                pk_box[tag] = self._req("/personal/pk/compare-5s", {
                    "stage_a": sa, "stage_b": sb, "account_scope": "u14", "track": "talk",
                    "dry_run": False, "preview_token": tok, "consent": "pk-5s-once"
                })

            with mock.patch.object(mm_engine, "_http_post_json", side_effect=_slow_pk_http):
                tp1 = threading.Thread(target=_pk_worker, args=("ab", da["stage_id"], db["stage_id"], pk_ab["preview_token"]))
                tp1.start()
                self.assertTrue(ent_pk.wait(timeout=3.0))
                tp2 = threading.Thread(target=_pk_worker, args=("ba", db["stage_id"], da["stage_id"], pk_ba["preview_token"]))
                tp2.start()
                tp2.join(timeout=5.0)
                rel_pk.set()
                tp1.join(timeout=5.0)

            self.assertEqual(pk_http_calls["n"], 2)
            self.assertEqual(pk_box["ab"][0], 200)
            self.assertEqual(pk_box["ba"][0], 409)
            self.assertEqual(pk_box["ba"][1].get("code"), "five_sec_in_flight")
            self.assertEqual(pk_box["ba"][1].get("attempted_requests"), 0)
            self.assertFalse(pk_box["ba"][1].get("may_have_billed"))

    def test_v141_target_audience_and_dual_lens_script_pk(self):
        # 1. Validation & inclusion in review_material / external_prompt
        with self.assertRaises(ValueError):
            script_lab.analyze_script_local({"script_a": "测试开头一句", "target_audience": 123})
        with self.assertRaises(ValueError):
            script_lab.analyze_script_local({"script_a": "测试开头一句", "target_audience": "测" * 201})

        aud = "正在做短视频、苦于发了很多条没流量的创作者"
        loc = script_lab.analyze_script_local({
            "mode": "pk",
            "script_a": "刚刷到大家好今天分享我顺手秒划，滑完愣住竟然是我自己。",
            "script_b": "能做出爆款和死活做不出爆款的人，最大差别是思维方式。",
            "target_audience": aud,
            "include_body": True,
        })
        self.assertEqual(loc["target_audience"], aud)
        self.assertEqual(script_lab.review_material(loc)["target_audience"], aud)
        self.assertIn(aud, loc["external_prompt"])

        # 2. Swapped dual-lens PK: Target audience picks B in both orders; Casual passerby picks A in both orders -> diverged=True
        pass_ab = {
            "winner": "2", "margin": "clear",
            "target_audience_pick": "2",
            "target_lens_note": "稿件二直戳创作者没流量的痛点，比稿件一更抓精准受众。",
            "casual_passerby_pick": "1",
            "casual_lens_note": "稿件一自嘲自然，稿件二对纯路人略像干货教学。",
            "strategy_fit": "筛精准创作者优先试拍稿件二，拉泛公域路人优先试拍稿件一。",
            "draft_1_scores": {"instant_clarity": 8, "relevance": 7, "low_ad_smell": 9, "want_next_sec": 7},
            "draft_2_scores": {"instant_clarity": 8, "relevance": 9, "low_ad_smell": 7, "want_next_sec": 9},
            "reason_3s": "对目标创作者来说稿件二痛点更直接。",
            "draft_1_viewer_thought": "哈哈确实自己也会划走，有点意思。",
            "draft_2_viewer_thought": "我也老做不出爆款，到底差在哪？",
            "best_rewrite_hook_3s": "为什么你发了二十条都没爆？核心差在一个动作。",
            "first_frame_action": "对着手机后台播放量页面直接开口",
        }
        pass_ba = {
            "winner": "1", "margin": "clear",
            "target_audience_pick": "1",
            "target_lens_note": "稿件一更戳创作者痛点，稿件二偏日常吐槽。",
            "casual_passerby_pick": "2",
            "casual_lens_note": "稿件二更有生活反差感，稿件一略偏教学口吻。",
            "strategy_fit": "拉精准粉选稿件一，拉泛流量选稿件二。",
            "draft_1_scores": {"instant_clarity": 8, "relevance": 9, "low_ad_smell": 7, "want_next_sec": 9},
            "draft_2_scores": {"instant_clarity": 8, "relevance": 7, "low_ad_smell": 9, "want_next_sec": 7},
            "reason_3s": "稿件一更贴合目标创作者的焦虑痛点。",
            "draft_1_viewer_thought": "想听听到底是什么思维差别。",
            "draft_2_viewer_thought": "自嘲开头挺自然，但没直接讲爆款解法。",
            "best_rewrite_hook_3s": "为什么你发了二十条都没爆？核心差在一个动作。",
            "first_frame_action": "对着手机后台播放量页面直接开口",
        }
        seen_prompts = []
        def _fake_llm(*args, **kwargs):
            seen_prompts.append(kwargs.get("prompt", ""))
            return pass_ab if len(seen_prompts) == 1 else pass_ba

        with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=_fake_llm):
            pk_res = script_lab.call_ai_script_pk("fake-key", provider="openai_compat", model="doubao-seed-2-2-turbo-261215", local_analysis=loc)
        self.assertEqual(pk_res["winner"], "B")
        self.assertEqual(pk_res["target_audience"], aud)
        dl = pk_res["dual_lens"]
        self.assertIsNotNone(dl)
        self.assertTrue(dl["diverged"])
        self.assertEqual(dl["target"]["winner"], "B")
        self.assertTrue(dl["target"]["agreed"])
        self.assertEqual(dl["casual"]["winner"], "A")
        self.assertTrue(dl["casual"]["agreed"])
        self.assertIn("B 稿", dl["target"]["note"])
        self.assertIn("A 稿", dl["casual"]["note"])
        self.assertNotIn("稿件一", dl["strategy_fit"])
        self.assertNotIn("稿件二", dl["strategy_fit"])
        self.assertIn(aud, seen_prompts[0])

        # 3. Forbidden viewer-ratio claim inside new dual-lens fields is still blocked!
        bad_pass = dict(pass_ab, strategy_fit="这条有8成观众会看完，直接拍稿件二。")
        with mock.patch.object(script_lab, "_call_text_llm_json", return_value=bad_pass):
            with self.assertRaises(ValueError):
                script_lab.call_ai_script_pk("fake-key", provider="openai_compat", model="doubao-seed-2-2-turbo-261215", local_analysis=loc)

        # 4. Changing target_audience after preview invalidates script/review-ai preview_token (409)
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark-key"}):
            base_req = {
                "mode": "pk",
                "account_scope": "u14",
                "track": "talk",
                "script_a": "刚刷到大家好今天分享我顺手秒划，滑完愣住竟然是我自己。",
                "script_b": "能做出爆款和死活做不出爆款的人，最大差别是思维方式。",
                "target_audience": aud,
                "include_body": True,
                "provider": "openai_compat",
            }
            st_pv, pv = self._req("/personal/script/review-ai", {**base_req, "preview": True})
            self.assertEqual(st_pv, 200)
            self.assertEqual(pv["material"]["target_audience"], aud)
            st_stale, stale = self._req("/personal/script/review-ai", {
                **base_req,
                "target_audience": "纯看热闹的泛娱乐路人",
                "preview": False,
                "consent": "script-review-once",
                "preview_token": pv["preview_token"],
            })
            self.assertEqual(st_stale, 409)
            self.assertEqual(stale.get("code"), "script_review_stale")


if __name__ == "__main__":
    unittest.main()
