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
        ]:
            self.assertIn(phrase, html)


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
