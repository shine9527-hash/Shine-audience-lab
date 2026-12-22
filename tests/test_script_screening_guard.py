"""Offline script review contracts. No client material, no external calls."""
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from personal import mm_engine, script_lab as lab, web


def history():
    return mm_engine.build_account_opening_diagnosis_stdlib([
        dict(op16=f"{i:016x}", actual_pct=x, vec=[.9 if i<3 else .1]*18)
        for i,x in enumerate([20,22,24,48,50,52])])


PAIR = dict(mode="pk", category="apparel",
            script_a="手套不摘，能拉开吗？我试试看冬天最厚的那双。尾句甲",
            script_b="每天出门翻包，试试这个开口。接着我再教你。尾句乙")
VOTE = dict(winner="1", margin="clear", reason_3s="有明确问题",
            draft_1_viewer_thought="等答案", draft_2_viewer_thought="还没听懂",
            best_rewrite_hook_3s="手套不摘能打开吗？", first_frame_action="捏住拉链")


class ScriptReviewCases(unittest.TestCase):
    def setUp(self):
        self.h = SimpleNamespace(server=SimpleNamespace())
        self.enterContextCompat(patch.dict(os.environ, {"ARK_API_KEY":"", "DOUBAO_API_KEY":"",
                                "GEMINI_API_KEY":"", "ARK_BASE_URL":""}))
        self.diag = self.enterContextCompat(patch.object(web,"_script_opening_diag",return_value=history()))
        self.ai = self.enterContextCompat(patch.object(lab,"_call_text_llm_json"))

    def enterContextCompat(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def prepare(self, body=PAIR, key="fixture"):
        preview = web._script_review_ai(self.h, dict(body, preview=True),key)
        self.assertEqual(preview["outbound_calls"],0)
        return dict(body, preview=False, consent="script-review-once",preview_token=preview["preview_token"])

    def send(self, body, key="fixture"):
        return web._script_review_ai(self.h,body,key)

    def reject(self,body,status=409,key="fixture"):
        with self.assertRaises(web._HttpError) as ctx:
            self.send(body,key)
        self.assertEqual(ctx.exception.code,status)

    def test_live_memory_schema_and_direction(self):
        d=history()
        a=lab.analyze_script_local(PAIR,opening_diagnosis=d)
        self.assertTrue(a["account_memory_used"])
        lines=a["account_memory_lines"]
        for group in ("good_patterns","bad_patterns"):
            self.assertIn(d[group][0]["headline"],str(lines))
        self.assertIn(d["next_shoot_checklist"][0],str(lines))
        self.assertNotIn("000000000000000",str(lines))
        self.assertEqual(lab._extract_account_memory_lines(dict(d,status="preliminary")),[])

    def test_no_key_and_native_types(self):
        with self.assertRaises(ValueError):
            self.prepare(key=None)
        for v in (dict(script_a=99),dict(constraints=dict(has_test_report="false")),dict(include_body="false"),
                  dict(script_a="……"),dict(category="unknown"),dict(constraints=dict(custom_banned_words=["x"]*21))):
            with self.assertRaises(ValueError):
                lab.analyze_script_local(dict(PAIR,**v))
        self.ai.assert_not_called()

    def test_time_lock_and_no_future_text_even_with_red_alerts(self):
        self.assertLessEqual(lab.slice_first_3s_hook("一"*20+"。")["hook_3s_est_s"],3)
        self.ai.side_effect=[VOTE,dict(VOTE,winner="2")]
        r=self.send(self.prepare(dict(PAIR,script_b=PAIR["script_b"]+"根治")))
        for c in self.ai.call_args_list:
            for w in ("尾句甲","尾句乙","根治","医疗治病"):
                self.assertNotIn(w,c.kwargs["prompt"])
        self.assertNotIn("尾句甲",r["local"]["external_prompt"])
        with self.assertRaises(ValueError):
            lab.analyze_script_local(dict(PAIR,script_b=PAIR["script_a"]+"后文不同"))

    def test_solo_context_is_explicit(self):
        for full in (False,True):
            d=dict(PAIR,mode="solo", include_body=full)
            pv=self.send(dict(d,preview=True))
            self.assertEqual("尾句甲" in str(pv["material"]),full)
            self.assertNotIn("尾句乙",str(pv["material"]))
            self.assertTrue(pv["material"]["account_memory"])
            self.ai.return_value=dict.fromkeys(("verdict_headline","first_3s_reaction","buyer_viewer",
                "casual_viewer","authentic_vs_ad","full_arc_note","rewrite_hook_3s","first_frame_action"),"想看试验")
            self.send(self.prepare(d))
            self.assertEqual("尾句甲" in self.ai.call_args.kwargs["prompt"],full)

    def test_empty_or_incomplete_stops_at_first_call(self):
        for mode in ("solo","pk"):
            for bad in ({},None,[],dict(winner="1"),dict(VOTE,reason_3s="爆款概率99%")):
                self.ai.reset_mock()
                self.ai.return_value=bad
                self.reject(self.prepare(dict(PAIR,mode=mode)),502)
                self.assertEqual(self.ai.call_count,1)

    def test_swap_weak_margin_and_merchant_and_edit(self):
        for margin,banned,winner in (("none","","abstain"),("slight","","abstain"),
                                     ("clear","手套","abstain"),("clear","闺蜜们","A")):
            v=dict(VOTE,margin=margin,best_rewrite_hook_3s="闺蜜们，快看")
            self.ai.side_effect=[v,dict(v,winner="2")]
            r=self.send(self.prepare(dict(PAIR,constraints=dict(custom_banned_words=banned))))["ai_review"]
            self.assertEqual(r["winner"],winner)
            self.assertEqual(r["best_rewrite_hook_3s"],"")

    def test_subject_key_expiry_and_history(self):
        self.reject(self.prepare(),key="different")
        self.reject(dict(self.prepare(),track="talk"))
        self.reject(dict(self.prepare(),account_scope="another"))
        self.reject(dict(self.prepare(dict(PAIR,mode="solo")),include_body=True))
        token=self.prepare()
        with patch.object(web.time,"monotonic",return_value=10**12):
            self.reject(token)
        token=self.prepare()
        self.diag.return_value=None
        self.reject(token)
        self.ai.assert_not_called()

    def test_second_call_stopped_on_withdrawal(self):
        def withdraw(*a,**kw):
            self.diag.return_value=None
            return VOTE
        self.ai.side_effect=withdraw
        self.reject(self.prepare())
        self.assertEqual(self.ai.call_count,1)

    def test_concurrent_confirm_latest_only(self):
        old=self.prepare()
        current=self.prepare()
        self.reject(old)
        arrived=threading.Event()
        release=threading.Event()
        def delayed(*a,**kw):
            arrived.set()
            release.wait(5)
            return dict(VOTE,winner=str(self.ai.call_count))
        self.ai.side_effect=delayed
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(self.send,current)
            try:
                self.assertTrue(arrived.wait(3))
                self.reject(current)
            finally:
                release.set()
            self.assertEqual(future.result()["ai_review"]["winner"],"A")
        self.reject(current)
        self.assertEqual(self.ai.call_count,2)

    def test_cancel_revokes_permit(self):
        body=self.prepare()
        self.assertEqual(self.send(dict(cancel=True,preview_token=body["preview_token"]))["outbound_calls"],0)
        self.reject(body)
        self.ai.assert_not_called()

    def test_second_call_timeout_never_retries(self):
        self.ai.side_effect=[VOTE,TimeoutError()]
        token=self.prepare()
        self.reject(token,504)
        self.reject(token)
        self.assertEqual(self.ai.call_count,2)

    def test_words_and_context(self):
        for phrase in ("晚霞好治愈。","这风景真治愈系","今天煮鹌鹑蛋","不能保证百分百有效","拒绝容貌焦虑","别信三天见效"):
            a=lab.analyze_script_local(dict(script_a=phrase))
            self.assertFalse(a["a"]["compliance"]["red"],phrase)
        for phrase in ("百分之百有效","１００％防水","三天内见效","24小时见效","保证不反弹"):
            self.assertTrue(lab.analyze_script_local(dict(script_a=phrase))["a"]["compliance"]["red"],phrase)
        self.assertTrue(lab.analyze_script_local(dict(script_a="１００％防水"))["a"]["compliance"]["red"][0]["in_first_3s"])
        self.assertEqual(lab.slice_first_3s_hook("Ａ"*16+"尾句")["rest_text"],"尾句")
        for cat,phrase in (("food","吃了能减肥"),("beauty","一刷变白")):
            self.assertTrue(lab.analyze_script_local(dict(category=cat,script_a=phrase,
                constraints=dict(has_test_report=True)))["a"]["compliance"]["yellow"])
        r=lab.analyze_script_local(dict(script_a="闺 蜜们，一起看",visual_a="先拍空山",
                constraints=dict(custom_banned_words="闺蜜们",product_always_visible=True)))
        self.assertEqual(len(r["a"]["compliance"]["conflicts"]),2)
