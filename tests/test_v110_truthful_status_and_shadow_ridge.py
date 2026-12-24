"""v1.1 regression & contract tests (Codex R154 upgrade verification):
1. Truthful single-clip status distinguishing level reference (disabled_no_matured_errors)
   vs active_zero_delta vs active_nonzero_delta, without breaking official formula.
2. R154 dual-motive audience card with strict silent/vision guards & zero numeric coupling.
3. Zero-extra-cost shadow challenger (causal_joint_ridge_stdlib) strict input guards &
   end-to-end HTTP persistence with outbound_calls == 1.
4. Fair same-batch 24h settlement reconciliation & PK non-interference.
5. room.html v1.1 UI contract & single-script integrity.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import pathlib
import random
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from personal import loop_memory, mm_engine, web
import room as room_mod

ROOT = pathlib.Path(__file__).resolve().parents[1]
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _make_clip(path: pathlib.Path, *, freq: int = 440, color: str = "navy", with_audio: bool = True) -> None:
    cmd = ["ffmpeg", "-v", "error", "-y", "-nostdin", "-f", "lavfi", "-i", f"color=c={color}:s=160x284:d=2.2:r=24"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration=2.2", "-c:a", "aac", "-b:a", "64k"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)]
    subprocess.run(cmd, check=True, timeout=30)


def _synth_cold_case(n_imp: int, seed: int = 154) -> tuple[list[dict], list[list[float]]]:
    rng = random.Random(seed + n_imp)
    hist = []
    for i in range(n_imp):
        vec = [round(rng.uniform(0.05, 0.95), 4) for _ in range(18)]
        y = round(max(5.0, min(95.0, 22.0 + 18.0 * vec[0] - 12.0 * vec[3] + 8.0 * vec[7] + rng.uniform(-1.5, 1.5))), 2)
        hist.append({
            "op16": f"{i + 1:016x}",
            "source_kind": "imported_history_reference",
            "tier": "tier3_flagship",
            "model_id": "gemini-4-neon",
            "modality": "native_video_audio_2s",
            "source_has_audio": True,
            "published_at_epoch": None,
            "actual_pct": y,
            "base_pred": None,
            "abs_err_pp": None,
            "expert_abs_errors_18": None,
            "vec": vec,
        })
    queries = [[round(rng.uniform(0.05, 0.95), 4) for _ in range(18)] for _ in range(4)]
    return hist, queries


class TestV110TruthfulStatusAndShadow(unittest.TestCase):
    def test_cold_import_truthful_status_and_distinct_shadow_challenger(self):
        cfg = {
            "tier": "tier3_flagship",
            "model_id": "gemini-4-neon",
            "modality": "native_video_audio_2s",
            "source_has_audio": True,
        }
        for n_imp, expected_kind in [(5, "account_mean"), (12, "dynamic_fixed_share"), (30, "dynamic_fixed_share")]:
            hist, queries = _synth_cold_case(n_imp)
            official_preds = []
            shadow_preds = []
            for idx, qv in enumerate(queries):
                est = mm_engine.predict_complete_stdlib(
                    hist, qv, track="shop", query_op16=f"q{idx:015x}", expected_config=cfg
                )
                self.assertTrue(est["ready"])
                self.assertEqual(est["reference_count"], n_imp)
                self.assertEqual(est["imported_reference_count"], n_imp)
                self.assertEqual(est["official_settled_count"], 0)
                self.assertEqual(est["matured_error_steps_used"], 0)
                self.assertFalse(est["content_adjustment_enabled"])
                self.assertEqual(est["content_adjustment_status"], "disabled_no_matured_errors")
                self.assertEqual(est["level_reference_kind"], expected_kind)
                self.assertEqual(est["content_adjustment_pp"], 0.0)
                self.assertEqual(est["final_predicted_pct"], est["predicted_pct"])
                official_preds.append(est["predicted_pct"])

                sc = est["shadow_challenger"]
                self.assertEqual(sc["visibility"], "research_shadow_only")
                self.assertFalse(sc["replaces_official_prediction"])
                self.assertEqual(sc["status"], "ready")
                self.assertEqual(sc["reference_count"], n_imp)
                self.assertEqual(sc["lam"], 15.0)
                self.assertEqual(sc["max_shift_sd"], 2.0)
                self.assertTrue(math.isfinite(sc["predicted_pct"]))
                self.assertEqual(len(sc["reference_set_sha16"]), 16)
                shadow_preds.append(sc["raw_pred"])

            # Official v1.0.1 formula remains untouched (flat on 0 official error steps)
            self.assertEqual(len(set(official_preds)), 1, f"n={n_imp}: official should stay flat")
            # Shadow challenger genuinely differentiates all 4 distinct queries
            self.assertEqual(len(set(shadow_preds)), 4, f"n={n_imp}: shadow challenger should differentiate")

    def test_distinguish_disabled_vs_active_zero_delta(self):
        # Construct 6 settled rows with non-uniform expert errors (so adaptive95 activates),
        # and choose a query vector equal to the historical mean so delta_pp == 0.0!
        hist = []
        for i in range(6):
            v = [0.2 if (i % 2 == 0) else 0.8 for _ in range(18)]
            y = 25.0 if (i % 2 == 0) else 45.0
            # Give expert 0 low error and others high error -> adaptive95 activates
            errs = [0.5] + [12.0] * 17
            hist.append({
                "op16": f"a{i + 1:015x}",
                "source_kind": "prepublish_settled_24h",
                "tier": "tier3_flagship",
                "model_id": "gemini-4-neon",
                "modality": "native_video_audio_2s",
                "source_has_audio": True,
                "published_at_epoch": 1700000000.0 + i * 90000.0,
                "actual_pct": y,
                "predicted_pct": y + 1.0,
                "abs_err_pp": 1.0,
                "expert_abs_errors_18": errs,
                "vec": v,
            })
        q_mid = [0.5] * 18
        est = mm_engine.predict_complete_stdlib(hist, q_mid, track="talk", query_op16="f" * 16)
        self.assertTrue(est["content_adjustment_enabled"])
        self.assertEqual(est["matured_error_steps_used"], 1)
        self.assertEqual(est["content_adjustment_pp"], 0.0)
        self.assertEqual(est["content_adjustment_status"], "active_zero_delta")

    def test_shadow_challenger_strict_input_rejections(self):
        hist, queries = _synth_cold_case(6, seed=99)
        q = queries[0]
        cfg = {
            "tier": "tier3_flagship",
            "model_id": "gemini-4-neon",
            "modality": "native_video_audio_2s",
            "source_has_audio": True,
        }
        # Valid baseline passes
        ok = mm_engine.compute_shadow_joint_ridge_stdlib(hist, q, 30.0, 30.0, query_op16="9" * 16, expected_config=cfg)
        self.assertEqual(ok["status"], "ready")

        # 1) Query NaN / Inf / bool / wrong dim
        for bad_q in [
            [float("nan")] + q[1:],
            [float("inf")] + q[1:],
            [True] + q[1:],
            q[:17],
            [-0.1] + q[1:],
        ]:
            res = mm_engine.compute_shadow_joint_ridge_stdlib(hist, bad_q, 30.0, 30.0, query_op16="9" * 16, expected_config=cfg)
            self.assertEqual(res["status"], "invalid_input")
            self.assertIsNone(res["predicted_pct"])

        # 2) Self opening_sha16 leaked into history
        res_self = mm_engine.compute_shadow_joint_ridge_stdlib(hist, q, 30.0, 30.0, query_op16=hist[0]["op16"], expected_config=cfg)
        self.assertEqual(res_self["status"], "invalid_input")
        self.assertIn("自身", res_self["reason"])

        # 3) Duplicate op16 in history
        dup_hist = list(hist) + [dict(hist[0])]
        res_dup = mm_engine.compute_shadow_joint_ridge_stdlib(dup_hist, q, 30.0, 30.0, query_op16="9" * 16, expected_config=cfg)
        self.assertEqual(res_dup["status"], "invalid_input")
        self.assertIn("重复", res_dup["reason"])

        # 4) Mismatched audio / model / tier / modality + missing None / string bool (Codex R155 P1)
        for field, bad_val in [
            ("source_has_audio", False),
            ("source_has_audio", "false"),
            ("source_has_audio", None),
            ("model_id", "doubao-seed-2-2-turbo-261215"),
            ("model_id", None),
            ("tier", "tier2_multimodal"),
            ("tier", None),
            ("modality", "vision_6frame_strip_no_audio"),
            ("modality", None),
        ]:
            bad_hist = [dict(r) for r in hist]
            bad_hist[2][field] = bad_val
            res_cfg = mm_engine.compute_shadow_joint_ridge_stdlib(bad_hist, q, 30.0, 30.0, query_op16="9" * 16, expected_config=cfg)
            self.assertEqual(res_cfg["status"], "invalid_input", f"field={field} val={bad_val!r}")

        # 5) Invalid actual_pct / NaN in history row
        bad_hist_y = [dict(r) for r in hist]
        bad_hist_y[1]["actual_pct"] = float("nan")
        res_y = mm_engine.compute_shadow_joint_ridge_stdlib(bad_hist_y, q, 30.0, 30.0, query_op16="9" * 16, expected_config=cfg)
        self.assertEqual(res_y["status"], "invalid_input")

        # 6) Codex R155 P2: Flipping a historical vector changes input_fingerprint_sha16!
        flipped_hist = [dict(r) for r in hist]
        flipped_hist[0]["vec"] = [round(1.0 - v, 4) for v in hist[0]["vec"]]
        res_flip = mm_engine.compute_shadow_joint_ridge_stdlib(flipped_hist, q, 30.0, 30.0, query_op16="9" * 16, expected_config=cfg)
        self.assertEqual(res_flip["status"], "ready")
        self.assertEqual(res_flip["reference_set_sha16"], ok["reference_set_sha16"])
        self.assertNotEqual(res_flip["input_fingerprint_sha16"], ok["input_fingerprint_sha16"])
        self.assertNotEqual(res_flip["raw_pred"], ok["raw_pred"])

    def test_r154_dual_motive_audience_card_and_silent_guards(self):
        raw_dual = {
            "seen_0_1s": "镜头对准一盘刚端上桌的红油抄手",
            "seen_1_2s": "筷子夹起一颗抄手特写，字幕出现店名",
            "heard_0_2s": "女声说这家藏在巷子里的老店开了十年",
            "waiting_for": "想看一口咬开的馅料，以及这份抄手多少钱、值不值得专门去。",
            "motive_dual_present": True,
            "motive_practical_buyer": "想看具体价格、分量、位置和到底值不值。",
            "motive_casual_browser": "想看有没有反转、踩雷或特别诱人的画面刺激。",
            "felt_first_reaction": "画面有食欲，但信息给得略慢。",
            "behavior_who_stays": "爱吃辣或住在附近的探店观众会多看一秒。",
            "leave_trigger": "如果第 2 秒还没给价格或一口实拍，急着刷信息的人就会划走。",
            "one_line_edit_tip": "把价格或最诱人的夹起特写提前到 0.5 秒内出现。",
        }
        c_aud = mm_engine._build_audience_card(raw_dual, audio_observed=True, audio_note="")
        self.assertEqual(c_aud["schema"], "audience-card-4plus1-v1")
        self.assertEqual(c_aud["feedback_upgrade"], "r154-dual-motive-v1")
        self.assertTrue(c_aud["audio_observed"])
        self.assertTrue(c_aud["motive_dual_present"])
        self.assertIn("价格", c_aud["motive_practical_buyer"])
        self.assertIn("反转", c_aud["motive_casual_browser"])
        self.assertIn("划走", c_aud["leave_trigger"])

        # Silent Gemini video MUST strip any fabricated audio text
        c_sil = mm_engine._build_audience_card(raw_dual, audio_observed=False, audio_note="原片无音轨，未听原声。")
        self.assertFalse(c_sil["audio_observed"])
        self.assertIn("无音轨", c_sil["heard_0_2s"])
        self.assertNotIn("女声", c_sil["heard_0_2s"])

        # Tier 2 6-frame vision MUST NOT claim audio was heard
        c_vis = mm_engine._build_audience_card(raw_dual, audio_observed=False, audio_note="豆包仅看 6 帧画面，未听原声。")
        self.assertFalse(c_vis["audio_observed"])
        self.assertIn("未听原声", c_vis["heard_0_2s"])
        self.assertNotIn("女声", c_vis["heard_0_2s"])

        # Codex R155 P1: Silent card strips ungrounded audio claims in ALL fields, preserves caption facts,
        # and sets motive_dual_present=True ONLY when BOTH motives are present!
        c_mix = mm_engine._build_audience_card({
            "heard_0_2s": "听见叫卖",
            "waiting_for": "听到有人喊半价，想知道哪天用",
            "seen_0_2s": "字幕写半价，镜头对准门店招牌",
            "motive_practical_buyer": "想知道字幕里的半价怎么用",
            "motive_casual_browser": "",
        }, audio_observed=False, audio_note="无声")
        self.assertEqual(c_mix["waiting_for"], "")
        self.assertIn("waiting_for", c_mix["audio_guard_stripped_fields"])
        self.assertIn("字幕写半价", c_mix["seen_0_2s"])
        self.assertIn("字幕里的半价", c_mix["motive_practical_buyer"])
        self.assertFalse(c_mix["motive_dual_present"])

        # Codex R155 RC2/RC3 P1: Chinese/English audio hallucinations stripped while explicit quoted captions stay intact!
        for bad_txt in [
            "鼓点一响，我就想等反转",
            "老板扯着嗓子吆喝，太刺耳了",
            "画外音说只要九块九",
            "The narrator sounds annoyed",
            "字幕写着半价，但听到音乐太吵",
            "字幕太密，耳边传来一阵笑声",
            "背景里传来一阵掌声",
            "字幕写着“半价”，男声很急",
            "The caption reads “Live music” but she whispers",
            "字幕太小但配乐很吵",
            "字幕一出就听到老板吆喝",
            "字幕写着半价但背景音乐太吵",
            "字幕写着“半价”但背景音乐太吵",
            "Closed caption reads “Live music” but I hear yelling",
        ]:
            cc = mm_engine._build_audience_card({"felt_first_reaction": bad_txt}, audio_observed=False, audio_note="无声")
            self.assertEqual(cc["felt_first_reaction"], "", f"should strip: {bad_txt}")
        for ok_txt in ["字幕显示：音乐节门票", "字幕写着半价", "字幕写着原声大碟", "字幕写着“原声大碟”", "字幕写着：原声大碟", "The caption reads “Live music”", "画面文字很清楚，前台在收银"]:
            cc = mm_engine._build_audience_card({"felt_first_reaction": ok_txt}, audio_observed=False, audio_note="无声")
            self.assertEqual(cc["felt_first_reaction"], ok_txt, f"should keep: {ok_txt}")

        # Top-level seen_0_1s / seen_1_2s / one_line_edit_tip MUST stay consistent with sanitized card!
        raw_api_payload = {k: 5 for k in mm_engine.UNIVERSAL_18D_KEYS}
        raw_api_payload.update({
            "seen_0_1s": "画外音说全场半价",
            "seen_1_2s": "字幕写着原声大碟",
            "one_line_edit_tip": "把背景音乐音量调大一点",
        })
        with mock.patch.object(mm_engine, "_http_post_json", return_value={
            "candidates": [{"content": {"parts": [{"text": json.dumps(raw_api_payload, ensure_ascii=False)}]}}]
        }):
            out_sil = mm_engine.call_gemini_neon_native_mp4("k", b"mp4", source_has_audio=False)
            self.assertEqual(out_sil["seen_0_1s"], "")
            self.assertEqual(out_sil["seen_1_2s"], "字幕写着原声大碟")
            self.assertEqual(out_sil["one_line_edit_tip"], "")
            self.assertFalse(out_sil["edit_advice_present"])
            self.assertEqual(out_sil["audience_card"]["one_line_edit_tip"], "")

    def test_dual_silent_pk_reason_consistent_with_card(self):
        text = "第一条的配乐太吵，听到旁白就想划走"
        raw = {"p_first_better": 0.6, "diff_reason": text, "first_card": {"seen_0_2s": text}}
        response = {"candidates": [{"content": {"parts": [{"text": json.dumps(raw)}]}}]}
        for audible in (False, True):
            with mock.patch.object(mm_engine, "_http_post_json", return_value=response) as post:
                result = mm_engine.call_gemini_pk_swapped_pair(
                    "test", b"a", b"b", has_audio_a=audible, has_audio_b=audible)
            self.assertEqual(post.call_count, 2)
            for key in ("diff_reason_ab", "diff_reason_ba"):
                self.assertEqual(result[key], text if audible else "")
            self.assertEqual(result["card_a"]["seen_0_2s"], text if audible else "")
            self.assertEqual(result["p_a_when_first"], 0.6)

    def test_r155_rc3_late_backfill_pk_multiconfig_repeat_undated_valid_first_and_concurrent(self):
        import concurrent.futures

        cfg_a = dict(account_scope="bf", track="shop", tier="tier3_flagship", model_id="gemini-4-neon", modality="native_video_audio_2s", source_has_audio=True)
        cfg_b = dict(account_scope="bf", track="shop", tier="tier2_multimodal", model_id="doubao-seed-2-2-turbo-261215", modality="vision_6frame_strip_no_audio", source_has_audio=True)
        op = "ab" * 8
        t0 = 1730000000.0
        pub = t0 + 20.0

        # 1) Legacy settled 60h row + PK 60h late row -> 24.5h backfill succeeds & preserves legacy 45% archive!
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            rec = loop_memory.record_prepublish(d, opening_sha16=op, predicted_pct=30.0, controls={"mean": 30.0}, vec=[0.5] * 18, algorithm_version=mm_engine.VERSION, now_epoch=t0, **cfg_a)["record"]
            led = loop_memory.load_ledger(d)
            led["records"][0].update({
                "status": "settled", "maturity": "settled_24h", "observation_age_bucket": "settled_24h_plus",
                "observation_time_source": "explicit_observation_clock",
                "published_at_epoch": pub, "observed_at_epoch": pub + 216000.0,
                "hours_since_publish": 60.0, "actual_pct": 45.0, "abs_err_pp": 15.0,
            })
            led["pk_evidence"] = [{"provenance": "server_bidirectional_pk", "pk_id": "pk1", "created_at_epoch": t0, "opening_a": op, "opening_b": "cd" * 8, "account_scope": "bf", "track": "shop"}]
            loop_memory.save_ledger(d, led)
            loop_memory.follow_pk(d, {"pk_id": "pk1", "op": op, "account_scope": "bf", "track": "shop", "revision": 0, "action": "choose"})
            pk_late = loop_memory.follow_pk(d, {"pk_id": "pk1", "op": op, "account_scope": "bf", "track": "shop", "revision": 1, "action": "settle", "published_at_epoch": pub, "observed_at_epoch": pub + 216000.0, "actual_pct": 45.0})
            self.assertTrue(pk_late["late"])

            res = loop_memory.settle_actual(d, opening_sha16=op, ticket_id=rec["ticket_id"], account_scope="bf", actual_pct=32.0, published_at_epoch=pub, observed_at_epoch=pub + 88200.0, now_epoch=pub + 220000.0)
            self.assertTrue(res["settled_24h"])
            self.assertEqual(res["dashboard"]["total_settled_24h_official"], 1)
            self.assertEqual(res["record"]["late_archives"][0]["actual_pct"], 45.0)
            self.assertEqual(res["record"]["late_archives"][0]["source"], "legacy_settled_24h_plus")

            # Valid-first-then-late MUST be rejected with already_settled!
            with self.assertRaises(loop_memory.TicketConflict) as cm_done:
                loop_memory.settle_actual(d, opening_sha16=op, ticket_id=rec["ticket_id"], account_scope="bf", actual_pct=41.0, published_at_epoch=pub, observed_at_epoch=pub + 220000.0, now_epoch=pub + 221000.0)
            self.assertEqual(cm_done.exception.code, "already_settled")

            # Same-account second config (cfg_b) on same opening & same publication with matching 32.0% succeeds, mismatching 40.0% rejected!
            rec_b = loop_memory.record_prepublish(d, opening_sha16=op, predicted_pct=31.0, controls={"mean": 31.0}, vec=[0.5] * 18, algorithm_version=mm_engine.VERSION, now_epoch=t0 + 5.0, **cfg_b)["record"]
            with self.assertRaises(ValueError):
                loop_memory.settle_actual(d, opening_sha16=op, ticket_id=rec_b["ticket_id"], account_scope="bf", actual_pct=40.0, published_at_epoch=pub, observed_at_epoch=pub + 88200.0, now_epoch=pub + 220000.0)
            res_b = loop_memory.settle_actual(d, opening_sha16=op, ticket_id=rec_b["ticket_id"], account_scope="bf", actual_pct=32.0, published_at_epoch=pub, observed_at_epoch=pub + 88200.0, now_epoch=pub + 220000.0)
            self.assertTrue(res_b["settled_24h"])
            self.assertEqual(res_b["dashboard"]["total_settled_24h_official"], 2)
            self.assertEqual(res_b["dashboard"]["unique_settled_openings"], 1)

        # 2) Repeat late archives before backfill + undated legacy row + PK valid conflict check
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            rec = loop_memory.record_prepublish(d, opening_sha16=op, predicted_pct=30.0, controls={"mean": 30.0}, vec=[0.5] * 18, algorithm_version=mm_engine.VERSION, now_epoch=t0, **cfg_a)["record"]
            # Insert an undated legacy settled row without observed_at_epoch -> must NOT block or crash
            led = loop_memory.load_ledger(d)
            led["records"].append({
                "ticket_id": "legacy_undated_1", "account_scope": "bf", "track": "shop",
                "opening_sha16": op, "provenance": "server_sealed", "status": "settled",
                "maturity": "settled_24h", "published_at_epoch": None, "observed_at_epoch": None, "actual_pct": 99.0,
            })
            loop_memory.save_ledger(d, led)
            r_l1 = loop_memory.settle_actual(d, opening_sha16=op, ticket_id=rec["ticket_id"], account_scope="bf", actual_pct=44.0, published_at_epoch=pub, observed_at_epoch=pub + 100000.0, now_epoch=pub + 100005.0)
            r_l2 = loop_memory.settle_actual(d, opening_sha16=op, ticket_id=rec["ticket_id"], account_scope="bf", actual_pct=46.0, published_at_epoch=pub, observed_at_epoch=pub + 180000.0, now_epoch=pub + 180005.0)
            self.assertTrue(r_l1["late_archived"] and r_l2["late_archived"])
            self.assertEqual(len(r_l2["record"]["late_archives"]), 2)
            self.assertEqual([x["source"] for x in r_l2["record"]["late_archives"]], ["late_settle_submission", "late_settle_submission"])
            r_ok = loop_memory.settle_actual(d, opening_sha16=op, ticket_id=rec["ticket_id"], account_scope="bf", actual_pct=33.0, published_at_epoch=pub, observed_at_epoch=pub + 88200.0, now_epoch=pub + 180010.0)
            self.assertTrue(r_ok["settled_24h"])
            self.assertEqual(len(r_ok["record"]["late_archives"]), 2)

        # 3) Concurrent HTTP /personal/loop/settle resubmit -> exactly 1 settles (200), 1 rejected (409)!
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            orig_data = web.t.DATA
            web.t.DATA = root / "pdata"
            web.t.DATA.mkdir(parents=True, exist_ok=True)
            srv = room_mod.HTTPServer(("127.0.0.1", 0), room_mod.Room)
            srv.host = f"127.0.0.1:{srv.server_port}"
            srv.db_path = root / "conc.sqlite"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                rec = loop_memory.record_prepublish(web.t.DATA, opening_sha16=op, predicted_pct=30.0, controls={"mean": 30.0}, vec=[0.5] * 18, algorithm_version=mm_engine.VERSION, now_epoch=t0, **cfg_a)["record"]
                body = json.dumps({
                    "ticket_id": rec["ticket_id"], "account_scope": "bf", "opening_sha16": op,
                    "actual_pct": 32.0, "published_at_epoch": pub, "observed_at_epoch": pub + 88200.0,
                }).encode("utf8")
                def _post_once(_):
                    conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=20)
                    conn.request("POST", "/personal/loop/settle", body=body, headers={
                        "Origin": f"http://{srv.host}", "X-Room": room_mod.TOKEN, "Content-Type": "application/json",
                    })
                    rp = conn.getresponse()
                    st = rp.status
                    rp.read()
                    conn.close()
                    return st
                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    statuses = sorted(pool.map(_post_once, [0, 1]))
                self.assertEqual(statuses, [200, 409])
            finally:
                srv.shutdown()
                srv.server_close()
                web.t.DATA = orig_data

    def test_r155_p0a_strict_24_25h_window_ms_bounds_and_legacy_exclusion(self):
        cfg = dict(
            account_scope="win_acc", track="shop", tier="tier3_flagship",
            model_id="gemini-4-neon", modality="native_video_audio_2s", source_has_audio=True,
        )
        hist, queries = _synth_cold_case(5, seed=155)
        sc = mm_engine.predict_complete_stdlib(hist, queries[0], track="shop", query_op16="f" * 16, expected_config=cfg)["shadow_challenger"]
        base_t = 1730000000.0
        cases = [
            (86399.999, False, "lt_24h_early"),
            (86400.000, True, "snapshot_24_25h"),
            (90000.000, True, "snapshot_24_25h"),
            (90000.001, False, "settled_24h_plus"),
            (216000.000, False, "settled_24h_plus"),
        ]
        for delay_s, expect_official, expect_bucket in cases:
            with tempfile.TemporaryDirectory() as td:
                d = pathlib.Path(td)
                rec = loop_memory.record_prepublish(
                    d, opening_sha16="aa" * 8, predicted_pct=30.0, controls={"mean": 30.0},
                    vec=[0.5] * 18, expert_raw_18=[31.0] * 18, algorithm_version=mm_engine.VERSION,
                    shadow_challenger=sc, now_epoch=base_t, **cfg,
                )["record"]
                pub = base_t + 20.0
                obs = pub + delay_s
                res = loop_memory.settle_actual(
                    d, opening_sha16="aa" * 8, ticket_id=rec["ticket_id"], account_scope="win_acc",
                    actual_pct=33.0, published_at_epoch=pub, observed_at_epoch=obs, now_epoch=obs + 1.0,
                )
                self.assertEqual(res["settled_24h"], expect_official, f"delay={delay_s}")
                self.assertEqual(res["record"]["observation_age_bucket"], expect_bucket, f"delay={delay_s}")
                dash = res["dashboard"]
                loaded = loop_memory.load_settled_mm_history(d, **cfg)
                if expect_official:
                    self.assertEqual(dash["total_settled_24h_official"], 1)
                    self.assertEqual(len(loaded), 1)
                    self.assertEqual(dash["same_batch_comparison"]["shadow_challenger"]["n_compared"], 1)
                else:
                    self.assertEqual(dash["total_settled_24h_official"], 0)
                    self.assertEqual(len(loaded), 0)
                    self.assertEqual(dash["same_batch_comparison"]["shadow_challenger"]["n_compared"], 0)
                    if delay_s > 90000.0:
                        self.assertTrue(res["late_archived"])
                        self.assertEqual(dash["total_late_archived"], 1)
                        # Valid in-window backfill STILL allowed without erasing late_archives!
                        res2 = loop_memory.settle_actual(
                            d, opening_sha16="aa" * 8, ticket_id=rec["ticket_id"], account_scope="win_acc",
                            actual_pct=32.5, published_at_epoch=pub, observed_at_epoch=pub + 87000.0, now_epoch=obs + 10.0,
                        )
                        self.assertTrue(res2["settled_24h"])
                        self.assertEqual(len(res2["record"]["late_archives"]), 1)
                        self.assertEqual(res2["dashboard"]["total_settled_24h_official"], 1)

        # Legacy ledger already containing a 60h settled row MUST be excluded on read!
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            rec = loop_memory.record_prepublish(
                d, opening_sha16="cc" * 8, predicted_pct=30.0, controls={"mean": 30.0},
                vec=[0.5] * 18, expert_raw_18=[31.0] * 18, algorithm_version=mm_engine.VERSION,
                shadow_challenger=sc, now_epoch=base_t, **cfg,
            )["record"]
            led = loop_memory.load_ledger(d)
            r0 = led["records"][0]
            r0.update({
                "status": "settled", "maturity": "settled_24h", "observation_age_bucket": "settled_24h_plus",
                "observation_time_source": "explicit_observation_clock",
                "published_at_epoch": base_t + 20.0, "observed_at_epoch": base_t + 20.0 + 216000.0,
                "actual_pct": 35.0, "abs_err_pp": 5.0, "expert_abs_errors_18": [4.0] * 18,
            })
            loop_memory.save_ledger(d, led)
            self.assertEqual(len(loop_memory.load_settled_mm_history(d, **cfg)), 0)
            dash = loop_memory.get_loop_dashboard(d, account_scope="win_acc", track="shop")
            self.assertEqual(dash["total_settled_24h_official"], 0)
            self.assertEqual(dash["total_late_archived"], 1)

    def test_r155_p0c_per_config_frozen_baseline_reverse_order_and_four_way_intersection(self):
        hist, queries = _synth_cold_case(5, seed=156)
        cfg_a = dict(account_scope="mix", track="shop", tier="tier3_flagship", model_id="model_A", modality="native_video_audio_2s", source_has_audio=True)
        cfg_b = dict(account_scope="mix", track="shop", tier="tier3_flagship", model_id="model_B", modality="native_video_audio_2s", source_has_audio=True)
        sc = mm_engine.predict_complete_stdlib(hist, queries[0], track="shop", query_op16="f" * 16, expected_config={k: hist[0][k] for k in ("tier", "model_id", "modality", "source_has_audio")})["shadow_challenger"]
        self.assertEqual(sc["status"], "ready")
        t0 = 1730000000.0

        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            # 1) Model A (mean=10, actual=10) & Model B (mean=70, actual=70) on different openings
            ra1 = loop_memory.record_prepublish(d, opening_sha16="a1" * 8, predicted_pct=10.0, controls={"mean": 10.0}, vec=[0.4] * 18, algorithm_version=mm_engine.VERSION, shadow_challenger=sc, now_epoch=t0, **cfg_a)["record"]
            rb1 = loop_memory.record_prepublish(d, opening_sha16="b1" * 8, predicted_pct=70.0, controls={"mean": 70.0}, vec=[0.6] * 18, algorithm_version=mm_engine.VERSION, shadow_challenger=sc, now_epoch=t0 + 100, **cfg_b)["record"]
            # 2) Add a second Model A ticket created LATER (mean=20) & settle it BEFORE ra1 (reverse settlement order!)
            ra2 = loop_memory.record_prepublish(d, opening_sha16="a2" * 8, predicted_pct=20.0, controls={"mean": 20.0}, vec=[0.5] * 18, algorithm_version=mm_engine.VERSION, shadow_challenger=None, now_epoch=t0 + 200, **cfg_a)["record"]

            # Settle rb1 first, then ra2 (no shadow!), then ra1 (earliest created for Model A!)
            loop_memory.settle_actual(d, opening_sha16="b1" * 8, ticket_id=rb1["ticket_id"], account_scope="mix", actual_pct=70.0, published_at_epoch=t0 + 110, observed_at_epoch=t0 + 110 + 86400, now_epoch=t0 + 110 + 86405)
            loop_memory.settle_actual(d, opening_sha16="a2" * 8, ticket_id=ra2["ticket_id"], account_scope="mix", actual_pct=10.0, published_at_epoch=t0 + 210, observed_at_epoch=t0 + 210 + 86400, now_epoch=t0 + 210 + 86405)
            loop_memory.settle_actual(d, opening_sha16="a1" * 8, ticket_id=ra1["ticket_id"], account_scope="mix", actual_pct=10.0, published_at_epoch=t0 + 10, observed_at_epoch=t0 + 10 + 86400, now_epoch=t0 + 300 + 86405)

            dash = loop_memory.get_loop_dashboard(d, account_scope="mix", track="shop")
            sb = dash["same_batch_comparison"]
            self.assertEqual(sb["config_slices_count"], 2)
            self.assertEqual(sb["total_tickets"], 3)
            self.assertEqual(sb["unique_openings"], 3)
            self.assertEqual(sb["n_compared"], 3)
            # Only ra1 and rb1 have shadow_challenger_eval; ra2 is excluded cleanly!
            self.assertEqual(sb["n_four_way_comparable"], 2)
            self.assertEqual(sb["excluded_reasons"]["missing_shadow_challenger"], 1)
            # Model A frozen_ref_mean MUST be 10.0 (from earliest-created ra1, NOT ra2 settled first!) -> frozen_ref_mae == 0.0 for ALL 3!
            self.assertEqual(sb["frozen_ref_mae"], 0.0)
            by_m = {c["model_id"]: c for c in sb["by_config"]}
            self.assertEqual(by_m["model_A"]["frozen_ref_mean"], 10.0)
            self.assertEqual(by_m["model_A"]["frozen_ref_mae"], 0.0)
            self.assertEqual(by_m["model_B"]["frozen_ref_mean"], 70.0)
            self.assertEqual(by_m["model_B"]["frozen_ref_mae"], 0.0)

    def test_r155_p1_lt5_one_ref_and_flat_zero_strength(self):
        hist, queries = _synth_cold_case(6, seed=157)
        cfg = {k: hist[0][k] for k in ("tier", "model_id", "modality", "source_has_audio")}
        # 1 ref with actual 10 vs 80 -> pred unchanged, content_adjustment_pp stays None!
        r10 = mm_engine.predict_complete_stdlib([dict(hist[0], actual_pct=10.0)], queries[0], track="shop", query_op16="f" * 16, expected_config=cfg)
        r80 = mm_engine.predict_complete_stdlib([dict(hist[0], actual_pct=80.0)], queries[0], track="shop", query_op16="f" * 16, expected_config=cfg)
        self.assertEqual(r10["predicted_pct"], r80["predicted_pct"])
        self.assertFalse(r10["content_adjustment_enabled"])
        self.assertEqual(r10["content_adjustment_status"], "cold_start_content_only_lt5")
        self.assertIsNone(r10["content_adjustment_pp"])
        self.assertIsNone(r80["content_adjustment_pp"])
        self.assertNotEqual(r10["diff_from_level_reference_pp"], r80["diff_from_level_reference_pp"])

        # 6 refs with 1 matured flat-error official row -> matured_error_steps_used==1, disabled_zero_strength
        g = [dict(r) for r in hist]
        g[-1].update(source_kind="prepublish_settled_24h", expert_abs_errors_18=[1.0] * 18)
        est_flat = mm_engine.predict_complete_stdlib(g, queries[0], track="shop", query_op16="f" * 16, expected_config=cfg)
        self.assertEqual(est_flat["matured_error_steps_used"], 1)
        self.assertFalse(est_flat["content_adjustment_enabled"])
        self.assertEqual(est_flat["content_adjustment_status"], "disabled_zero_strength")
        self.assertEqual(est_flat["adaptive_strength"], 0.0)

    def test_settlement_reconciles_shadow_challenger_same_batch_without_altering_official(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = pathlib.Path(td)
            hist, queries = _synth_cold_case(6, seed=77)
            # Import 6 references first
            loop_memory.import_history_references(
                data_dir,
                account_scope="shop_demo",
                track="shop",
                tier="tier3_flagship",
                model_id="gemini-4-neon",
                modality="native_video_audio_2s",
                source_has_audio=True,
                bank_sha=None,
                items=[{"opening_sha16": r["op16"], "actual_pct": r["actual_pct"], "confirmed_24h": True, "vec": r["vec"]} for r in hist],
            )
            cfg = {
                "tier": "tier3_flagship",
                "model_id": "gemini-4-neon",
                "modality": "native_video_audio_2s",
                "source_has_audio": True,
            }
            actuals = [26.0, 39.0]
            t0 = 1730000000.0
            for idx in range(2):
                op = f"bb{idx + 1:014x}"
                loaded_hist = loop_memory.load_settled_mm_history(
                    data_dir, account_scope="shop_demo", track="shop",
                    tier="tier3_flagship", model_id="gemini-4-neon", modality="native_video_audio_2s",
                    bank_sha=None, source_has_audio=True, dim=18, exclude_opening=op, include_imported_refs=True,
                )
                est = mm_engine.predict_complete_stdlib(loaded_hist, queries[idx], track="shop", query_op16=op, expected_config=cfg)
                self.assertEqual(est["shadow_challenger"]["status"], "ready")
                expert_raw = est.pop("expert_raw_18_internal")
                sealed = loop_memory.record_prepublish(
                    data_dir,
                    opening_sha16=op,
                    tier="tier3_flagship",
                    predicted_pct=float(est["predicted_pct"]),
                    account_scope="shop_demo",
                    track="shop",
                    model_id="gemini-4-neon",
                    algorithm_version=mm_engine.VERSION,
                    provenance="server_sealed",
                    base_pred=est["base_pred"],
                    anchor_pct=est["anchor_pct"],
                    controls=est["controls"],
                    prediction_snapshot=est,
                    expert_raw_18=expert_raw,
                    modality="native_video_audio_2s",
                    source_has_audio=True,
                    sent_audio_to_cloud=True,
                    includes_audio=True,
                    vec=queries[idx],
                    bank_sha=None,
                    shadow_challenger=est["shadow_challenger"],
                    now_epoch=t0 + idx * 100000.0,
                )
                rec_before = sealed["record"]
                self.assertFalse(rec_before["is_backfill"])
                self.assertIsNotNone(rec_before["visible_at_epoch"])
                orig_pred = rec_before["predicted_pct"]

                res = loop_memory.settle_actual(
                    data_dir,
                    opening_sha16=op,
                    actual_pct=actuals[idx],
                    ticket_id=rec_before["ticket_id"],
                    account_scope="shop_demo",
                    published_at_epoch=t0 + idx * 100000.0 + 60.0,
                    observed_at_epoch=t0 + idx * 100000.0 + 87000.0,
                    now_epoch=t0 + idx * 100000.0 + 87100.0,
                )
                self.assertTrue(res["settled_24h"])
                # Official predicted_pct & abs_err_pp NEVER mutated by shadow challenger
                self.assertEqual(res["record"]["predicted_pct"], orig_pred)
                self.assertEqual(res["record"]["abs_err_pp"], round(abs(actuals[idx] - orig_pred), 2))
                # Shadow challenger evaluated cleanly on same actual
                sc_eval = res["record"]["shadow_challenger_eval"]
                self.assertIsNotNone(sc_eval)
                self.assertEqual(
                    sc_eval["abs_err_pp"],
                    round(abs(actuals[idx] - est["shadow_challenger"]["predicted_pct"]), 2),
                )

            dash = loop_memory.get_loop_dashboard(data_dir, account_scope="shop_demo", track="shop")
            self.assertEqual(dash["imported_reference_count"], 6)
            self.assertEqual(dash["total_settled_24h_official"], 2)
            sb = dash["same_batch_comparison"]
            self.assertEqual(sb["n_compared"], 2)
            self.assertIsNotNone(sb["official_mae"])
            self.assertIsNotNone(sb["mean_mae"])
            self.assertIsNotNone(sb["frozen_ref_mae"])
            sc_sb = sb["shadow_challenger"]
            self.assertEqual(sc_sb["visibility"], "research_shadow_only")
            self.assertEqual(sc_sb["n_compared"], 2)
            self.assertIsNotNone(sc_sb["challenger_mae"])
            self.assertEqual(sc_sb["official_mae"], sb["official_mae"])
            self.assertEqual(sc_sb["mean_mae"], sb["mean_mae"])

    def test_room_html_v110_contracts_and_no_banned_terms(self):
        html = (ROOT / "room.html").read_text(encoding="utf8")
        self.assertEqual(html.count("<script>"), 1)
        self.assertNotIn("\u5baa\u6cd5", html)
        for phrase in [
            "你这类旧片，前两秒平均有多少人划走",
            "内容修正：尚未启用",
            "按这条新片估算，旧片还没参与校正",
            "存为迟录档案",
            "这条新片的观众反应",
            "研究对照 · 联合回归旁路",
            "同样核对的 ",
        ]:
            self.assertIn(phrase, html)


@unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg and ffprobe")
class TestV110HttpEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.db_path = self.root / "test_v110.sqlite"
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

    def _req(self, method: str, path: str, body: bytes | dict | None = None, *, content_type: str = "application/json", x_fields: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"Origin": f"http://{self.srv.host}", "X-Room": self.token}
        if x_fields:
            headers["X-Fields"] = x_fields
        if isinstance(body, dict):
            raw = json.dumps(body, ensure_ascii=False).encode("utf8")
            headers["Content-Type"] = "application/json"
        elif isinstance(body, (bytes, bytearray)):
            raw = bytes(body)
            headers["Content-Type"] = content_type
        else:
            raw = None
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        txt = resp.read().decode("utf8")
        conn.close()
        return resp.status, json.loads(txt) if txt.startswith("{") else txt

    def test_http_single_clip_zero_extra_calls_and_pk_untouched(self):
        # Create 7 distinct short clips (5 refs + 2 new clips)
        clips = []
        colors = ["navy", "teal", "maroon", "olive", "purple", "darkgreen", "brown"]
        for i, col in enumerate(colors):
            p = self.root / f"clip_{i}.mp4"
            _make_clip(p, freq=300 + i * 70, color=col, with_audio=True)
            clips.append(p)

        call_counter = {"n": 0}

        def fake_gemini(api_key, clip_bytes, *, source_has_audio=True, **kwargs):
            call_counter["n"] += 1
            digest = hashlib.sha256(clip_bytes).hexdigest()
            seed_val = int(digest[:8], 16)
            r = random.Random(seed_val)
            vec = [round(r.uniform(0.1, 0.9), 4) for _ in range(18)]
            card = mm_engine._build_audience_card({
                "seen_0_1s": f"看到第 1 秒画面 {digest[:4]}",
                "seen_1_2s": "第 2 秒主体拉近",
                "heard_0_2s": "听到清晰口播介绍门店特色",
                "waiting_for": "想看具体价格和实物细节",
                "motive_dual_present": True,
                "motive_practical_buyer": "想知道多少钱、在哪儿吃",
                "motive_casual_browser": "想看有没有反差或惊喜画面",
                "behavior_who_stays": "对同类探店感兴趣的观众会停下来",
                "leave_trigger": "前 2 秒没给核心看点就会划走",
                "one_line_edit_tip": "把招牌价格提前到首秒画面。",
            }, audio_observed=bool(source_has_audio), audio_note="原片无音轨，未听原声。")
            return {
                "model": "gemini-4-neon",
                "modality": "native_video_audio_2s",
                "source_has_audio": bool(source_has_audio),
                "sent_audio_to_cloud": bool(source_has_audio),
                "silence_padded": False,
                "includes_audio": bool(source_has_audio),
                "vec": vec,
                "seen_0_1s": card["seen_0_2s"][:70],
                "seen_1_2s": "第 2 秒主体拉近",
                "one_line_edit_tip": card["one_line_edit_tip"],
                "edit_advice_present": True,
                "audience_card": card,
            }

        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test-dummy-key"}), \
             mock.patch.object(mm_engine, "call_gemini_neon_native_mp4", side_effect=fake_gemini):
            # Import 5 historical references via exact HTTP flow
            for i in range(5):
                st, staged = self._req(
                    "POST",
                    "/personal/pk/stage",
                    clips[i].read_bytes(),
                    content_type="application/octet-stream",
                    x_fields="account_scope=demo_acc&track=shop&ext=mp4",
                )
                self.assertEqual(st, 200, staged)
                st, dry = self._req("POST", "/personal/loop/import-reference", {
                    "account_scope": "demo_acc", "track": "shop", "tier": "tier3_flagship",
                    "stage_id": staged["stage_id"], "actual_pct": 25.0 + i * 4.5,
                    "confirmed_24h": True, "dry_run": True,
                })
                self.assertEqual(st, 200, dry)
                self.assertEqual(dry["outbound_calls"], 0)
                st, imp = self._req("POST", "/personal/loop/import-reference", {
                    "account_scope": "demo_acc", "track": "shop", "tier": "tier3_flagship",
                    "stage_id": staged["stage_id"], "actual_pct": 25.0 + i * 4.5,
                    "confirmed_24h": True, "preview_token": dry["preview_token"], "consent": "import-old-opening",
                })
                self.assertEqual(st, 200, imp)
                self.assertEqual(imp["imported_count"], 1)

            self.assertEqual(call_counter["n"], 5)

            # Preview 2 distinct new clips -> each makes EXACTLY 1 outbound call (0 extra for shadow!)
            new_res = []
            for idx in (5, 6):
                raw_b = clips[idx].read_bytes()
                st, dry_p = self._req(
                    "POST",
                    "/personal/flagship/preview",
                    raw_b,
                    content_type="application/octet-stream",
                    x_fields="account_scope=demo_acc&track=shop&tier=tier3_flagship&ext=mp4",
                )
                self.assertEqual(st, 200, dry_p)
                self.assertTrue(dry_p["dry_run"])
                self.assertEqual(dry_p["outbound_calls"], 0)

                calls_before = call_counter["n"]
                st, live_p = self._req(
                    "POST",
                    "/personal/flagship/preview",
                    raw_b,
                    content_type="application/octet-stream",
                    x_fields=f"account_scope=demo_acc&track=shop&tier=tier3_flagship&ext=mp4&consent=flagship-one-clip&preview_token={dry_p['preview_token']}",
                )
                self.assertEqual(st, 200, live_p)
                self.assertEqual(live_p["outbound_calls"], 1)
                self.assertEqual(call_counter["n"] - calls_before, 1)
                pred = live_p["prediction"]
                self.assertFalse(pred["content_adjustment_enabled"])
                self.assertEqual(pred["content_adjustment_status"], "disabled_no_matured_errors")
                self.assertEqual(pred["prediction_mode"], "base_only")
                self.assertIn("base_only", pred["prediction_mode_note"])
                self.assertEqual(pred["imported_reference_count"], 5)
                self.assertEqual(pred["official_settled_count"], 0)
                self.assertEqual(pred["shadow_challenger"]["status"], "ready")
                self.assertFalse(pred["shadow_challenger"]["replaces_official_prediction"])
                self.assertTrue(live_p["audience_card"]["motive_dual_present"])
                new_res.append(live_p)

            # Official predicted_pct stays equal to account mean (34.0%), while shadow_challenger differs!
            self.assertEqual(new_res[0]["prediction"]["predicted_pct"], new_res[1]["prediction"]["predicted_pct"])
            self.assertNotEqual(
                new_res[0]["prediction"]["shadow_challenger"]["raw_pred"],
                new_res[1]["prediction"]["shadow_challenger"]["raw_pred"],
            )

            # Re-previewing clip 5 reuses ticket with 0 outbound calls and preserves shadow_challenger
            st, reused = self._req(
                "POST",
                "/personal/flagship/preview",
                clips[5].read_bytes(),
                content_type="application/octet-stream",
                x_fields="account_scope=demo_acc&track=shop&tier=tier3_flagship&ext=mp4&consent=flagship-one-clip",
            )
            self.assertEqual(st, 200, reused)
            self.assertTrue(reused["reused"])
            self.assertEqual(reused["outbound_calls"], 0)
            self.assertEqual(
                reused["prediction"]["shadow_challenger"]["predicted_pct"],
                new_res[0]["prediction"]["shadow_challenger"]["predicted_pct"],
            )

            # Verify PK dry-run endpoint remains 100% untouched
            st_a, stage_a = self._req(
                "POST", "/personal/pk/stage",
                clips[5].read_bytes(), content_type="application/octet-stream",
                x_fields="account_scope=demo_acc&track=shop&ext=mp4",
            )
            st_b, stage_b = self._req(
                "POST", "/personal/pk/stage",
                clips[6].read_bytes(), content_type="application/octet-stream",
                x_fields="account_scope=demo_acc&track=shop&ext=mp4",
            )
            self.assertEqual((st_a, st_b), (200, 200))
            st_pk, pk_dry = self._req("POST", "/personal/pk/compare", {
                "stage_a": stage_a["stage_id"],
                "stage_b": stage_b["stage_id"],
                "account_scope": "demo_acc",
                "track": "shop",
            })
            self.assertEqual(st_pk, 200, pk_dry)
            self.assertTrue(pk_dry["dry_run"])
            self.assertEqual(pk_dry["protocol_version"], "pk-swapped-v4-decoded-audio")
            self.assertEqual(pk_dry["max_requests"], 2)
            self.assertEqual(pk_dry["outbound_calls"], 0)

    def test_80_imported_refs_explicit_base_only_and_live_shadow_differentiation(self):
        """Reproduces community 80-imported-refs + 0-official-settled report:
        official prediction_mode must be explicitly `base_only` (equal to Fixed-Share base),
        while shadow_challenger produces distinct per-clip content predictions over the 80 refs.
        """
        cfg = {
            "tier": "tier3_flagship",
            "model_id": "gemini-4-neon",
            "modality": "native_mp4_audio",
            "source_has_audio": True,
        }
        hist_80 = []
        for i in range(80):
            # Vary features cleanly across 80 imported talk clips with genuine signal on dim 0
            x0 = (i % 10) / 9.0
            vec = [round(x0 if d == 0 else ((i + d) % 7) / 6.0, 4) for d in range(18)]
            actual = round(20.0 + 35.0 * x0 + (i % 3) * 1.5, 2)
            hist_80.append({
                "op16": f"{i + 1:016x}",
                "vec": vec,
                "actual_pct": actual,
                "source_kind": "imported_history_reference",
                **cfg,
            })
        q_low = [0.05 if d == 0 else 0.5 for d in range(18)]
        q_high = [0.95 if d == 0 else 0.5 for d in range(18)]
        est_low = mm_engine.predict_complete_stdlib(
            hist_80, q_low, track="talk", query_op16="a" * 16, expected_config=cfg
        )
        est_high = mm_engine.predict_complete_stdlib(
            hist_80, q_high, track="talk", query_op16="b" * 16, expected_config=cfg
        )
        for est in (est_low, est_high):
            self.assertEqual(est["prediction_mode"], "base_only")
            self.assertFalse(est["content_adjustment_enabled"])
            self.assertEqual(est["content_adjustment_status"], "disabled_no_matured_errors")
            self.assertEqual(est["imported_reference_count"], 80)
            self.assertEqual(est["official_settled_count"], 0)
            self.assertEqual(est["matured_error_steps_used"], 0)
            self.assertEqual(est["predicted_pct"], round(est["base_pred"], 1))
            self.assertIn("shadow_challenger.predicted_pct", est["prediction_mode_note"])
            self.assertEqual(est["shadow_challenger"]["status"], "ready")
            self.assertEqual(est["shadow_challenger"]["reference_count"], 80)
        # Official baseline stays identical across queries, while shadow challenger separates low vs high!
        self.assertEqual(est_low["predicted_pct"], est_high["predicted_pct"])
        self.assertLess(
            est_low["shadow_challenger"]["predicted_pct"],
            est_high["shadow_challenger"]["predicted_pct"],
        )

        # Also verify cold_start (<5) and content_adjusted (with matured prepublish errors)
        est_cold = mm_engine.predict_complete_stdlib(
            hist_80[:3], q_low, track="talk", query_op16="c" * 16, expected_config=cfg
        )
        self.assertEqual(est_cold["prediction_mode"], "cold_start_content_only")

        hist_matured = []
        for i in range(10):
            x0 = (i % 5) / 4.0
            vec = [round(x0 if d == 0 else 0.4, 4) for d in range(18)]
            hist_matured.append({
                "op16": f"{i + 100:016x}",
                "vec": vec,
                "actual_pct": round(22.0 + 30.0 * x0, 2),
                "source_kind": "prepublish_settled_24h",
                "expert_abs_errors_18": [1.0 if d == 0 else 18.0 for d in range(18)],
                "predicted_pct": round(24.0 + 25.0 * x0, 1),
                "base_pred": 35.0,
                "abs_err_pp": 3.0,
                **cfg,
            })
        est_adj = mm_engine.predict_complete_stdlib(
            hist_matured, q_high, track="talk", query_op16="d" * 16, expected_config=cfg
        )
        self.assertEqual(est_adj["prediction_mode"], "content_adjusted")
        self.assertTrue(est_adj["content_adjustment_enabled"])


if __name__ == "__main__":
    unittest.main()
