"""Shine v1.4.0 Dual-Window (0-2s + 2-5s) & Hook 5-Question Unit + HTTP E2E Tests."""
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


def _make_test_mp4(dst: pathlib.Path, *, color: str = "0x1a2233", dur: float = 6.2, freq: int = 440, silent: bool = False) -> pathlib.Path:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "ffmpeg required"
    cmd = [
        ffmpeg, "-v", "error", "-y", "-nostdin",
        "-f", "lavfi", "-i", f"color=c={color}:s=320x420:r=24:d={dur}",
        "-f", "lavfi", "-i", ("anullsrc=r=48000:cl=mono" if silent else f"sine=frequency={freq}:sample_rate=48000:duration={dur}"),
        "-metadata", "title=SECRET_TITLE",
        "-metadata", "comment=SECRET_COMMENT",
        "-t", str(dur),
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
            "本号 5 秒完播水位",
        ]:
            self.assertIn(token, html)

    @unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg/ffprobe")
    def test_slice_strict_5s_mp4_and_strip(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td)
            src = _make_test_mp4(p / "src.mp4", dur=6.5, freq=520, silent=False)
            out = p / "strict5.mp4"
            res = mm_engine.slice_strict_5s_mp4(src, out)
            self.assertTrue(out.is_file())
            self.assertLessEqual(res["duration_s"], 5.25)
            self.assertGreaterEqual(res["duration_s"], 4.7)
            self.assertTrue(res["has_audio"])
            strip = mm_engine.make_visual_strip_jpg(out, p / "strip.jpg", start_s=0.0, dur_s=5.0, fps=2.0, tile="5x2")
            self.assertGreater(len(strip), 1000)

    def test_call_continuity_2_5s_doubao_shortboard_and_audio_guard(self):
        captured = {}

        def _fake_post(url, payload, headers, timeout=90.0):
            captured["url"] = url
            captured["payload"] = payload
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "verdict_headline": "前2秒说数据，第3秒突然推销",
                            "hook_expectation_0_2s": "观众等看2秒跳出结果",
                            "what_happens_2_5s": "第3秒背景音乐很燃，并切去免费开源卖工具",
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
        self.assertEqual(card["score"]["overall_10"], 6.0)
        # Shortboard rule: same_metric_payoff=3 <= 4 forces red rewrite tier
        self.assertEqual(card["score"]["tone"], "red")
        self.assertTrue(card["score"]["capped_by_shortboard"])
        # Ungrounded audio claim ("背景音乐很燃") must be scrubbed in vision-only mode
        self.assertEqual(card["what_happens_2_5s"], "")

    def test_call_pk_5s_swapped_pair_relabels_and_averages(self):
        replies = [
            {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "p_first_better": 0.78,
                            "diff_reason": "第一条前2秒干净，第3秒直接兑现；第二条像卖课发布会。",
                            "first_ad_alarm": 2,
                            "second_ad_alarm": 8,
                            "first_payoff_2_5s": 8,
                            "second_payoff_2_5s": 4,
                            "first_summary": "真实自然",
                            "second_summary": "防卖课警报高",
                            "first_edit_tip": "保留现节奏",
                            "second_edit_tip": "去掉前2秒卖课腔",
                        }, ensure_ascii=False)
                    }
                }]
            },
            {
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "p_first_better": 0.24,
                            "diff_reason": "第二条第3秒顺着指标演，第一条切了无关数据。",
                            "first_ad_alarm": 7,
                            "second_ad_alarm": 3,
                            "first_payoff_2_5s": 3,
                            "second_payoff_2_5s": 9,
                            "first_summary": "2-5s跨指标跳",
                            "second_summary": "同指标兑现稳",
                            "first_edit_tip": "补齐同一指标验证",
                            "second_edit_tip": "字再大一点",
                        }, ensure_ascii=False)
                    }
                }]
            },
        ]
        with mock.patch.object(mm_engine, "_http_post_json", side_effect=replies) as m_post:
            out = mm_engine.call_pk_5s_swapped_pair(
                "fake-ark-key",
                provider="openai_compat",
                model="doubao-seed-2-2-turbo-261215",
                strip_a_5s=b"\xff\xd8a\xff\xd9",
                strip_b_5s=b"\xff\xd8b\xff\xd9",
            )
        self.assertEqual(m_post.call_count, 2)
        self.assertEqual(out["card_a"]["ad_alarm_0_2s"], 2.5)
        self.assertEqual(out["card_b"]["ad_alarm_0_2s"], 7.5)
        self.assertEqual(out["card_a"]["payoff_2_5s"], 8.5)
        self.assertEqual(out["card_b"]["payoff_2_5s"], 3.5)
        self.assertIn("A 片", out["diff_reason_ab"])
        self.assertIn("B 片", out["diff_reason_ab"])
        self.assertIn("A 片", out["diff_reason_ba"])
        comb = mm_engine.combine_swapped_pk(out["p_a_when_first"], out["p_b_when_first"], id_a="A", id_b="B")
        self.assertEqual(comb["verdict"], "decided")
        self.assertEqual(comb["winner"], "A")

    def test_loop_memory_optional_actual_5s_pct_and_survival_summary(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = pathlib.Path(td)
            # 1) Backward-compatible import without actual_5s_pct
            loop_memory.import_history_references(
                data_dir,
                account_scope="acct5s",
                track="talk",
                tier="tier1_local",
                model_id="local_fixed",
                modality="local_only",
                source_has_audio=False,
                bank_sha=None,
                items=[{"opening_sha16": "0000000000000001", "actual_pct": 35.0, "confirmed_24h": True}],
            )
            dash0 = loop_memory.get_loop_dashboard(data_dir, account_scope="acct5s", track="talk")
            self.assertEqual(dash0["five_sec_summary"]["n_with_5s"], 0)
            self.assertFalse(dash0["five_sec_summary"]["ready_for_5s_ref"])

            # 2) Import 5 clips with actual_5s_pct (including EP01 33.67/46.99 & EP02 41.16/35.07)
            items5 = [
                {"opening_sha16": "0000000000000002", "actual_pct": 33.67, "actual_5s_pct": 46.99, "confirmed_24h": True},
                {"opening_sha16": "0000000000000003", "actual_pct": 41.16, "actual_5s_pct": 35.07, "confirmed_24h": True},
                {"opening_sha16": "0000000000000004", "actual_pct": 30.0, "actual_5s_pct": 52.0, "confirmed_24h": True},
                {"opening_sha16": "0000000000000005", "actual_pct": 38.0, "actual_5s_pct": 42.0, "confirmed_24h": True},
                {"opening_sha16": "0000000000000006", "actual_pct": 36.0, "actual_5s_pct": 44.0, "confirmed_24h": True},
            ]
            loop_memory.import_history_references(
                data_dir, account_scope="acct5s", track="talk", tier="tier1_local",
                model_id="local_fixed", modality="local_only", source_has_audio=False, bank_sha=None,
                items=items5,
            )
            dash = loop_memory.get_loop_dashboard(data_dir, account_scope="acct5s", track="talk")
            fs = dash["five_sec_summary"]
            self.assertEqual(fs["n_with_5s"], 5)
            self.assertTrue(fs["ready_for_5s_ref"])
            self.assertAlmostEqual(fs["mean_5s_pct"], 44.01, places=1)
            self.assertIsNotNone(fs["mean_2s_to_5s_survival_pct"])
            self.assertEqual(fs["best_5s"]["opening_sha16"], "0000000000000004")
            self.assertEqual(fs["worst_5s"]["opening_sha16"], "0000000000000003")

            # 3) Invalid actual_5s_pct rejected
            with self.assertRaises(ValueError):
                loop_memory.import_history_references(
                    data_dir,
                    account_scope="acct5s",
                    track="talk",
                    tier="tier1_local",
                    model_id="local_fixed",
                    modality="local_only",
                    source_has_audio=False,
                    bank_sha=None,
                    items=[{"opening_sha16": "0000000000000099", "actual_pct": 35.0, "actual_5s_pct": 105.0, "confirmed_24h": True}],
                )

    def test_script_lab_five_questions_and_source_pct_allowlist(self):
        analysis = script_lab.analyze_script_local({
            "mode": "solo",
            "include_body": True,
            "script_a": "每条只靠运气？我把43%跳出拆成了1.5%的差距。",
            "visual_a": "直接给前后曲线同框对照",
        })
        fake_ai = {
            "verdict_headline": "把43%和1.5%摆在同一把尺子上，够直白",
            "first_3s_reaction": "想看43%怎么缩成1.5%",
            "buyer_viewer": "做号的人会被真实数字留住",
            "casual_viewer": "节奏够快，不会觉得像卖课",
            "authentic_vs_ad": "拿真实数据说话，去广告味高",
            "full_arc_note": "后半句同指标接住了",
            "rewrite_hook_3s": "发视频靠运气？我把43%跳出拆成1.5%差距。",
            "first_frame_action": "双曲线直接贴屏",
            "scores": {"instant_clarity": 8, "relevance": 8, "low_ad_smell": 8, "want_next_sec": 8},
            "five_questions": {
                "instant_grasp": {"status": "pass", "note": "一听就懂"},
                "self_immersion": {"status": "pass", "note": "发过视频的人立刻代入"},
                "pain_point": {"status": "pass", "note": "直击发视频没播放痛点"},
                "truly_cares": {"status": "pass", "note": "关心如何提高留存"},
                "counter_intuitive": {"status": "warn", "note": "反常识感还可以更尖锐"},
            },
        }
        with mock.patch.object(script_lab, "_call_text_llm_json", return_value=fake_ai):
            res = script_lab.call_ai_script_solo("fake-key", local_analysis=analysis)
        self.assertEqual(res["five_questions"]["total"], 5)
        self.assertEqual(res["five_questions"]["pass_count"], 4)
        self.assertEqual(res["five_questions"]["fail_count"], 0)

        # Fabricated percentage not in source script must still be blocked
        bad_ai = dict(fake_ai, verdict_headline="这条预计有 78.5% 完播率")
        with mock.patch.object(script_lab, "_call_text_llm_json", return_value=bad_ai):
            with self.assertRaises(ValueError):
                script_lab.call_ai_script_solo("fake-key", local_analysis=analysis)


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

    def test_diagnose_5s_and_compare_5s_http_consent_and_replay_guard(self):
        st_a, da = self._req(
            "/personal/pk/stage",
            self.clip_a.read_bytes(),
            content_type="application/octet-stream",
            x_fields="account_scope=u14&track=talk&ext=mp4&include_5s=1",
        )
        self.assertEqual(st_a, 200, da)
        self.assertTrue(da["has_5s_slice"])
        self.assertLessEqual(da["duration_5s"], 5.25)

        st_b, db = self._req(
            "/personal/pk/stage",
            self.clip_b.read_bytes(),
            content_type="application/octet-stream",
            x_fields="account_scope=u14&track=talk&ext=mp4&include_5s=1",
        )
        self.assertEqual(st_b, 200, db)
        self.assertNotEqual(da["payload_sha_5s"], db["payload_sha_5s"])

        with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark-v14", "GEMINI_API_KEY": ""}, clear=False):
            # 1) Single-clip 2-5s diagnosis dry_run -> confirm -> replay blocked
            c1, pv = self._req("/personal/mm/diagnose-5s", {
                "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True
            })
            self.assertEqual(c1, 200, pv)
            self.assertTrue(pv["dry_run"])
            self.assertEqual(pv["outbound_calls"], 0)
            self.assertEqual(pv["provider"], "openai_compat")

            # Bad consent -> 409
            c_bad, _ = self._req("/personal/mm/diagnose-5s", {
                "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk",
                "dry_run": False, "preview_token": pv["preview_token"], "consent": "wrong"
            })
            self.assertEqual(c_bad, 409)

            # Need fresh token after popped mismatch
            _, pv2 = self._req("/personal/mm/diagnose-5s", {
                "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True
            })
            fake_5s_card = {
                "schema": "shine-5s-continuity-v1",
                "model": "doubao-seed-2-2-turbo-261215",
                "provider": "openai_compat",
                "modality": "vision_10frame_strip_5s_no_audio",
                "audio_observed": False,
                "audio_note": "仅看前5秒画面",
                "verdict_headline": "2-5秒同指标接住",
                "hook_expectation_0_2s": "等结果",
                "what_happens_2_5s": "直接出结果",
                "drop_risk_moment": "无明显掉点",
                "one_line_fix_2_5s": "字放大一点",
                "score": {"overall_10": 8.0, "scale": 10, "tier": "ready", "tone": "green", "label": "前 5 秒承接扎实", "capped_by_shortboard": False, "dims": []},
                "outbound_calls": 1,
            }
            with mock.patch.object(mm_engine, "call_continuity_2_5s", return_value=fake_5s_card):
                c2, r2 = self._req("/personal/mm/diagnose-5s", {
                    "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk",
                    "dry_run": False, "preview_token": pv2["preview_token"], "consent": "diagnose-5s-once"
                })
            self.assertEqual(c2, 200, r2)
            self.assertEqual(r2["outbound_calls"], 1)
            self.assertEqual(r2["five_sec_card"]["score"]["overall_10"], 8.0)
            # Replay same preview token must fail with 409
            c_rep, _ = self._req("/personal/mm/diagnose-5s", {
                "stage_id": da["stage_id"], "account_scope": "u14", "track": "talk",
                "dry_run": False, "preview_token": pv2["preview_token"], "consent": "diagnose-5s-once"
            })
            self.assertEqual(c_rep, 409)

            # 2) Swapped 0-5s PK dry_run -> confirm -> replay blocked
            cp1, pkp = self._req("/personal/pk/compare-5s", {
                "stage_a": da["stage_id"], "stage_b": db["stage_id"], "account_scope": "u14", "track": "talk", "dry_run": True
            })
            self.assertEqual(cp1, 200, pkp)
            self.assertEqual(pkp["max_requests"], 2)
            self.assertEqual(pkp["outbound_calls"], 0)
            fake_pk = {
                "schema": "shine-pk-5s-swapped-v1",
                "model": "doubao-seed-2-2-turbo-261215",
                "provider": "openai_compat",
                "modality": "vision_10frame_strip_5s_no_audio",
                "audio_observed_a": False,
                "audio_observed_b": False,
                "outbound_calls": 2,
                "p_a_when_first": 0.80,
                "p_b_when_first": 0.22,
                "diff_reason_ab": "A 片更干净",
                "diff_reason_ba": "A 片兑现更稳",
                "card_a": {"ad_alarm_0_2s": 2.0, "payoff_2_5s": 8.5, "summary": "自然", "one_line_edit_tip": "保留"},
                "card_b": {"ad_alarm_0_2s": 7.5, "payoff_2_5s": 4.0, "summary": "卖课味重", "one_line_edit_tip": "去推销"},
                "gepa_criteria_used": [],
            }
            with mock.patch.object(mm_engine, "call_pk_5s_swapped_pair", return_value=fake_pk):
                cp2, pkr = self._req("/personal/pk/compare-5s", {
                    "stage_a": da["stage_id"], "stage_b": db["stage_id"], "account_scope": "u14", "track": "talk",
                    "dry_run": False, "preview_token": pkp["preview_token"], "consent": "pk-5s-once"
                })
            self.assertEqual(cp2, 200, pkr)
            self.assertEqual(pkr["winner"], "A")
            self.assertEqual(pkr["verdict"], "decided")
            self.assertEqual(pkr["outbound_calls"], 2)
            # Ledger must remain untouched (0 files written by 5s exploratory PK/diagnosis)
            self.assertFalse((web.t.DATA / "loop_experience_ledger.json").exists())


if __name__ == "__main__":
    unittest.main()
