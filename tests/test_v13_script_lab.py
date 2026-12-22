"""Tests for Shine v1.3.0 Audience-First Script Screening & Swapped Script PK."""
from __future__ import annotations

import http.client
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

import room as room_mod
from personal import loop_memory, script_lab, web

ROOT = pathlib.Path(__file__).resolve().parents[1]


class TestScriptLabUnit(unittest.TestCase):
    def test_first_3s_slice_and_audience_radar(self):
        res = script_lab.analyze_script_local({
            "mode": "solo",
            "category": "apparel",
            "script_a": "闺蜜们快冲！今天给你们分享全网最低的防晒冲锋衣，绝绝子完全不勾丝不掉色，100%有效防水，加薇信领优惠！",
            "visual_a": "棚拍打光举着产品微笑介绍",
            "constraints": {
                "has_test_report": False,
                "product_always_visible": True,
                "show_filing_number": True,
                "qianchuan_strict": True,
                "custom_banned_words": ["闺蜜们", "老婆们"],
            },
        })
        self.assertEqual(res["outbound_calls"], 0)
        self.assertGreater(res["a"]["slice"]["hook_3s_chars"], 0)
        self.assertLessEqual(res["a"]["slice"]["hook_3s_chars"], 24)
        # Audience flags catch callout, hard-sell, and polished studio visual
        kinds = {f["kind"] for f in res["a"]["audience_local"]["flags"]}
        self.assertIn("callout_ad_smell", kinds)
        self.assertIn("ad_smell", kinds)
        self.assertIn("polished_ad_visual", kinds)
        # Red hits catch 100%有效 + 薇信 homophone evasion
        red_rules = {r["rule"] for r in res["a"]["compliance"]["red"]}
        self.assertIn("绝对效果/时效承诺", red_rules)
        self.assertIn("私域导流与谐音规避", red_rules)
        # Yellow hits catch apparel claims (no report) + custom banned word + ad law
        yel_rules = {y["rule"] for y in res["a"]["compliance"]["yellow"]}
        self.assertIn("命中你设定的商家/前 3 秒禁词", yel_rules)
        self.assertIn("服饰功能面料宣称（需 CMA/CNAS 检测报告）", yel_rules)
        self.assertIn("服饰绝对耐用宣称（需国标等级+检测依据）", yel_rules)
        # External prompt preserves Audience-First framing and forbids evasion
        self.assertIn("真实陌生观众", res["external_prompt"])
        self.assertIn("绝不要教我用谐音", res["external_prompt"])
        self.assertIn("产品必须前 3 秒/全程自然出镜", res["external_prompt"])

    def test_evidence_switch_clears_apparel_yellow_to_blue(self):
        base = {
            "mode": "solo",
            "category": "apparel",
            "script_a": "爬山淋雨才发现，这件防晒防水冲锋衣真的不勾丝。",
            "visual_a": "户外拿矿泉水往袖子上泼",
        }
        no_rep = script_lab.analyze_script_local({**base, "constraints": {"has_test_report": False}})
        with_rep = script_lab.analyze_script_local({**base, "constraints": {"has_test_report": True}})
        self.assertGreaterEqual(no_rep["a"]["compliance"]["yellow_count"], 2)
        self.assertEqual(with_rep["a"]["compliance"]["yellow_count"], 0)
        self.assertTrue(any("已勾选有检测报告" in line for line in with_rep["a"]["compliance"]["blue"]))

    def test_swapped_pk_combination_and_abstain_on_conflict(self):
        p_a = {"winner": "1", "margin": "clear", "reason_3s": "A更自然", "draft_1_thought": "A真实", "draft_2_thought": "B像广告", "best_rewrite_hook_3s": "改A", "first_frame_action": "动作A"}
        p_b_agree = {"winner": "2", "margin": "clear", "reason_3s": "还是A更自然", "draft_1_thought": "B像广告", "draft_2_thought": "A真实", "best_rewrite_hook_3s": "改A2", "first_frame_action": "动作A2"}
        agree = script_lab.combine_swapped_script_pk(p_a, p_b_agree)
        self.assertEqual(agree["winner"], "A")
        self.assertTrue(agree["agreed"])

        p_b_conflict = {**p_b_agree, "winner": "1"}  # First pass picked A, reversed pass picked B (position bias!)
        conflict = script_lab.combine_swapped_script_pk(p_a, p_b_conflict)
        self.assertEqual(conflict["winner"], "abstain")
        self.assertFalse(conflict["agreed"])

        p_tie = {**p_b_agree, "winner": "tie"}
        tied = script_lab.combine_swapped_script_pk(p_a, p_tie)
        self.assertEqual(tied["winner"], "abstain")

    def test_room_html_v13_contracts(self):
        html = (ROOT / "room.html").read_text(encoding="utf8")
        self.assertEqual(html.count("<script>"), 1)
        self.assertNotIn("\u5baa\u6cd5", html)
        for phrase in [
            "脚本试映",
            "你的稿子，是自嗨，还是有人真的愿意听下去？",
            "免 Key 复制给豆包办公分析",
            "带货约束与合规护栏",
            "renderScorePanel",
            "scChecks",
        ]:
            self.assertIn(phrase, html)

    def test_v131_local_readiness_and_four_checks(self):
        good = script_lab.analyze_script_local({
            "mode": "solo",
            "category": "general",
            "script_a": "戴手套能拉开吗？我拿最厚那双当场试试看。",
            "visual_a": "户外戴厚手套直接拉拉链特写",
        })
        self.assertEqual(good["a"]["audience_local"]["readiness"]["tier"], "ready")
        self.assertEqual(good["a"]["audience_local"]["readiness"]["pass_count"], 4)
        self.assertEqual(len(good["a"]["audience_local"]["checks"]), 4)

        bad = script_lab.analyze_script_local({
            "mode": "solo",
            "category": "general",
            "script_a": "大家好，今天跟大家聊聊这款产品。",
            "visual_a": "",
        })
        self.assertEqual(bad["a"]["audience_local"]["readiness"]["tier"], "rewrite")
        self.assertEqual(bad["a"]["audience_local"]["readiness"]["tone"], "red")

    def test_v131_llm_reasoning_effort_and_fenced_json(self):
        captured = []

        def fake_post(url, payload, headers, timeout=90.0):
            captured.append((url, payload, timeout))
            if "generativelanguage" in url:
                return {"candidates": [{"content": {"parts": [{"text": '```json\n{"ok": "yes"}\n```'}]}}]}
            return {"choices": [{"message": {"content": '```json\n{"ok": "yes"}\n```'}}]}

        with mock.patch.object(script_lab.mm_engine, "_http_post_json", side_effect=fake_post):
            r_ark = script_lab._call_text_llm_json(
                "k", provider="openai_compat", model="doubao-seed-2-2-turbo-261215",
                base_url="https://ark.cn-beijing.volces.com/api/v3", prompt="hi",
            )
            r_gem = script_lab._call_text_llm_json(
                "k", provider="gemini", model="gemini-4-neon",
                base_url="https://ark.cn-beijing.volces.com/api/v3", prompt="hi",
            )
        self.assertEqual(r_ark, {"ok": "yes"})
        self.assertEqual(r_gem, {"ok": "yes"})
        self.assertEqual(captured[0][1].get("reasoning_effort"), "minimal")
        self.assertEqual(captured[0][2], 90.0)
        self.assertEqual(captured[1][1]["generationConfig"]["thinkingConfig"]["thinkingBudget"], 1024)
        with self.assertRaises(ValueError):
            script_lab._parse_json_strict_unique('{"a": 1, "a": 2}')

    def test_v131_ai_solo_and_pk_audience_scores_and_shortboard_cap(self):
        local = script_lab.analyze_script_local({
            "mode": "solo",
            "category": "general",
            "script_a": "戴手套能拉开吗？我当场试试。",
            "visual_a": "户外手部特写",
        })
        solo_mock = {
            "verdict_headline": "有疑问感，但去广告味偏弱",
            "scores": {"instant_clarity": 9, "relevance": 8, "low_ad_smell": 4, "want_next_sec": 9},
            "first_3s_reaction": "听懂了但像推销",
            "buyer_viewer": "想看拉链结果",
            "casual_viewer": "有点像测评软广",
            "authentic_vs_ad": "动作直白",
            "full_arc_note": "下一镜直接拉",
            "rewrite_hook_3s": "零下十度戴厚手套拉拉链，卡不卡？",
            "first_frame_action": "戴手套直接拉",
        }
        with mock.patch.object(script_lab, "_call_text_llm_json", return_value=solo_mock):
            out = script_lab.call_ai_script_solo("k", local_analysis=local)
        sc = out["audience_score"]
        self.assertEqual(sc["overall_10"], 7.5)
        self.assertEqual(sc["tier"], "rewrite")
        self.assertTrue(sc["capped_by_shortboard"])

        pk_local = script_lab.analyze_script_local({
            "mode": "pk",
            "category": "general",
            "script_a": "戴手套能拉开吗？我试试。",
            "script_b": "今天分享一个好用的拉链。",
        })
        pass1 = {
            "winner": "1", "margin": "clear",
            "draft_1_scores": {"instant_clarity": 8, "relevance": 8, "low_ad_smell": 8, "want_next_sec": 9},
            "draft_2_scores": {"instant_clarity": 6, "relevance": 4, "low_ad_smell": 5, "want_next_sec": 5},
            "reason_3s": "A直接给问题", "draft_1_viewer_thought": "等结果", "draft_2_viewer_thought": "像广告",
            "best_rewrite_hook_3s": "戴厚手套拉拉链会卡吗？", "first_frame_action": "捏拉链直接拉",
        }
        pass2 = {
            "winner": "2", "margin": "clear",
            "draft_1_scores": {"instant_clarity": 6, "relevance": 6, "low_ad_smell": 5, "want_next_sec": 5},
            "draft_2_scores": {"instant_clarity": 9, "relevance": 8, "low_ad_smell": 8, "want_next_sec": 9},
            "reason_3s": "换序后还是A强", "draft_1_viewer_thought": "像广告", "draft_2_viewer_thought": "等结果",
            "best_rewrite_hook_3s": "戴厚手套拉拉链会卡吗？", "first_frame_action": "捏拉链直接拉",
        }
        with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=[pass1, pass2]):
            pk_out = script_lab.call_ai_script_pk("k", local_analysis=pk_local)
        self.assertEqual(pk_out["winner"], "A")
        self.assertEqual(pk_out["score_a"]["overall_10"], 8.4)
        self.assertEqual(pk_out["score_a"]["tier"], "ready")
        self.assertEqual(pk_out["score_b"]["overall_10"], 5.2)

    def test_v131_ux_pk_full_text_relabel_and_clean_general_summary(self):
        loc = script_lab.analyze_script_local({
            "mode": "pk",
            "category": "general",
            "include_body": True,
            "script_a": "发视频能不能火，发之前其实就能算出来，我0粉第一条视频就20多万播。",
            "script_b": "很多人说短视频坚持发就好了，但其实绝大多数人连前2秒都没熬过去。",
        })
        self.assertIn("未设额外商家要求", loc["constraints_summary"])
        self.assertNotIn("未提供证明材料", loc["constraints_summary"])
        self.assertEqual(loc["a"]["audience_local"]["checks"][0]["status"], "pass")
        self.assertEqual(script_lab._relabel_pk_reason("稿一像卖课，稿二更自然", "B 稿", "A 稿"), "B 稿像卖课，A 稿更自然")
        pass1 = {
            "winner": "1", "margin": "slight",
            "draft_1_scores": {"instant_clarity": 8, "relevance": 8, "low_ad_smell": 7, "want_next_sec": 8},
            "draft_2_scores": {"instant_clarity": 7, "relevance": 7, "low_ad_smell": 7, "want_next_sec": 6},
            "reason_3s": "稿一更直接，稿二偏平", "draft_1_viewer_thought": "有意思", "draft_2_viewer_thought": "一般",
            "best_rewrite_hook_3s": "发视频前看这3个信号，心里就有数", "first_frame_action": "点开后台数据页",
        }
        pass2 = {
            "winner": "2", "margin": "slight",
            "draft_1_scores": {"instant_clarity": 7, "relevance": 7, "low_ad_smell": 7, "want_next_sec": 6},
            "draft_2_scores": {"instant_clarity": 8, "relevance": 8, "low_ad_smell": 7, "want_next_sec": 8},
            "reason_3s": "稿一偏平，稿二更直接", "draft_1_viewer_thought": "一般", "draft_2_viewer_thought": "有意思",
            "best_rewrite_hook_3s": "发视频前看这3个信号，心里就有数", "first_frame_action": "点开后台数据页",
        }
        with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=[pass1, pass2]) as m:
            out = script_lab.call_ai_script_pk("k", local_analysis=loc)
        self.assertIn("20多万播", m.call_args_list[0].kwargs["prompt"])
        self.assertIn("前2秒都没熬过去", m.call_args_list[0].kwargs["prompt"])
        self.assertEqual(out["reason_ab"], "A 稿更直接，B 稿偏平")
        self.assertEqual(out["reason_ba"], "B 稿偏平，A 稿更直接")
        self.assertEqual(out["best_rewrite_hook_3s"], "")
        self.assertEqual(out["upgrade_hint"]["based_on"], "A")


class TestScriptLabHttpE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.db_path = self.root / "test_v13.sqlite"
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

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        web.t.DATA = self.orig_data
        self.tmp.cleanup()

    def _post(self, path: str, body: dict):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        raw = json.dumps(body, ensure_ascii=False).encode("utf8")
        headers = {
            "Origin": f"http://{self.srv.host}",
            "X-Room": self.token,
            "Content-Type": "application/json",
        }
        conn.request("POST", path, body=raw, headers=headers)
        resp = conn.getresponse()
        txt = resp.read().decode("utf8")
        conn.close()
        return resp.status, json.loads(txt)

    def test_analyze_and_consent_guarded_ai_review_and_zero_ledger_mutation(self):
        # 1. Local analyze (solo)
        st, res = self._post("/personal/script/analyze", {
            "mode": "solo",
            "category": "apparel",
            "script_a": "爬山淋雨才发现，原来穿错外套真会冻感冒。你试试这件。",
            "visual_a": "户外实拍淋水",
        })
        self.assertEqual(st, 200)
        self.assertEqual(res["outbound_calls"], 0)
        self.assertIn("external_prompt", res)

        # 2. Identical drafts rejected in PK mode
        st_dup, _ = self._post("/personal/script/analyze", {
            "mode": "pk",
            "script_a": "同一句稿子测试",
            "script_b": "同一句稿子测试",
        })
        self.assertEqual(st_dup, 400)

        # 3. Direct AI without preview/consent rejected
        pk_body = {
            "mode": "pk",
            "category": "apparel",
            "script_a": "闺蜜们冲！这件防晒衣绝了",
            "script_b": "爬山淋雨才发现，几百块外套真扛不住小雨",
            "constraints": {"custom_banned_words": ["闺蜜们"]},
        }
        with mock.patch.dict("os.environ", {"ARK_API_KEY": "test-ark-key"}):
            st_no, _ = self._post("/personal/script/review-ai", {**pk_body, "preview": False})
            self.assertEqual(st_no, 400)

            # Preview succeeds with 0 outbound calls and mints single-use token
            st_pv, pv = self._post("/personal/script/review-ai", {**pk_body, "preview": True})
            self.assertEqual(st_pv, 200)
            self.assertEqual(pv["outbound_calls"], 0)
            self.assertEqual(pv["max_requests"], 2)
            tok = pv["preview_token"]

            # Tampering script after preview fails with 409 stale
            st_tamper, _ = self._post("/personal/script/review-ai", {
                **pk_body, "script_b": "被中途篡改的稿件B",
                "preview": False, "consent": "script-review-once", "preview_token": tok,
            })
            self.assertEqual(st_tamper, 409)

            # Fresh preview + confirmed swapped PK calls LLM exactly twice
            st_pv2, pv2 = self._post("/personal/script/review-ai", {**pk_body, "preview": True})
            self.assertEqual(st_pv2, 200)
            calls = []

            def fake_llm(*args, **kwargs):
                calls.append(kwargs.get("prompt", ""))
                # Pass 1 (A->B): pick 2 (B); Pass 2 (B->A): pick 1 (B)
                return {
                    "winner": "2" if len(calls) == 1 else "1",
                    "margin": "clear",
                    "reason_3s": "B 更像真实体验，A 叫卖感太强",
                    "draft_1_viewer_thought": "想法1",
                    "draft_2_viewer_thought": "想法2",
                    "best_rewrite_hook_3s": "爬山遇小雨，这件冲锋衣一抖水珠全滑走",
                    "first_frame_action": "素颜户外往袖子泼水",
                }

            with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=fake_llm):
                st_ok, ok = self._post("/personal/script/review-ai", {
                    **pk_body, "preview": False, "consent": "script-review-once", "preview_token": pv2["preview_token"],
                })
                self.assertEqual(st_ok, 200)
                self.assertEqual(len(calls), 2)
                self.assertEqual(ok["outbound_calls"], 2)
                self.assertEqual(ok["ai_review"]["winner"], "B")
                self.assertTrue(ok["ai_review"]["agreed"])

                # Reusing the same token must fail closed (409)
                st_reuse, _ = self._post("/personal/script/review-ai", {
                    **pk_body, "preview": False, "consent": "script-review-once", "preview_token": pv2["preview_token"],
                })
                self.assertEqual(st_reuse, 409)

            # Timeout returns 504 with zero auto-retry
            st_pv3, pv3 = self._post("/personal/script/review-ai", {**pk_body, "mode": "solo", "preview": True})
            self.assertEqual(st_pv3, 200)
            with mock.patch.object(script_lab, "_call_text_llm_json", side_effect=TimeoutError("timeout")) as m_to:
                st_to, err_to = self._post("/personal/script/review-ai", {
                    **pk_body, "mode": "solo", "preview": False, "consent": "script-review-once", "preview_token": pv3["preview_token"],
                })
                self.assertEqual(st_to, 504)
                self.assertEqual(m_to.call_count, 1)
                self.assertIn("没有自动重试", err_to["error"])

        # Ledger must remain completely untouched
        led = loop_memory.load_ledger(web.t.DATA)
        self.assertEqual(len(led.get("records") or []), 0)
        self.assertEqual(len(led.get("imported_references") or []), 0)


if __name__ == "__main__":
    unittest.main()
