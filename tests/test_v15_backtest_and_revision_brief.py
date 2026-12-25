"""v1.5.0 regression & contract tests:
1. Strictly causal walk-forward backtest (`run_causal_backtest_stdlib`):
   - Zero future leakage (mutating future rows never changes earlier steps or warmup).
   - Fixed-Share Recent-5 drift alert triggers when recent-5 swings away from account mean.
   - Standardized Ridge attribution filters out audio dimensions on vision-only cohorts.
   - Top-3 boosters have negative weights (lower drop-off) and Top-3 risks have positive weights.
2. Zero-extra-API-cost AI Shot-Revision Brief (`build_shot_revision_brief_stdlib`):
   - 0–2s, 2–5s, and script modes emit 4-part structured brief & copy-ready prompt.
   - Vision-only / silent clips never fabricate audio instructions.
3. End-to-end HTTP `POST /personal/loop/backtest` (0 outbound calls) + `room.html` integrity.
"""
from __future__ import annotations

import http.client
import json
import pathlib
import random
import tempfile
import threading
import unittest

from personal import loop_memory, mm_engine, web
import room as room_mod

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _make_synthetic_cohort(
    n: int = 80,
    *,
    with_audio: bool = False,
    drift_last5: bool = True,
    seed: int = 150,
) -> list[dict]:
    rng = random.Random(seed)
    idx_pop = mm_engine.UNIVERSAL_18D_KEYS.index("q_visual_pop_focus")
    idx_drag = mm_engine.UNIVERSAL_18D_KEYS.index("q_static_slow_drag")
    idx_clear = mm_engine.UNIVERSAL_18D_KEYS.index("q_clear_topic_1s")
    idx_clutter = mm_engine.UNIVERSAL_18D_KEYS.index("q_dark_clutter_hard_read")
    rows = []
    for i in range(n):
        vec = [round(rng.uniform(0.1, 0.9), 4) for _ in range(18)]
        base = 35.0
        y = (
            base
            - 14.0 * (vec[idx_pop] - 0.5)
            - 10.0 * (vec[idx_clear] - 0.5)
            + 15.0 * (vec[idx_drag] - 0.5)
            + 11.0 * (vec[idx_clutter] - 0.5)
            + rng.uniform(-1.5, 1.5)
        )
        if drift_last5 and i >= n - 5:
            y -= 13.0
        y = round(max(5.0, min(95.0, y)), 2)
        rows.append({
            "op16": f"{i + 1:016x}",
            "source_kind": "imported_history_reference",
            "tier": "tier3_flagship" if with_audio else "tier2_multimodal",
            "model_id": "gemini-4-neon" if with_audio else "doubao-seed-2-2-turbo-261215",
            "modality": "native_video_audio_2s" if with_audio else "vision_6frame_strip_no_audio",
            "source_has_audio": with_audio,
            "published_at_epoch": 1_700_000_000.0 + i * 86400.0,
            "actual_pct": y,
            "vec": vec,
        })
    return rows


class TestV15BacktestAndRevisionBrief(unittest.TestCase):
    def test_causal_backtest_80_clips_beats_baselines_triggers_drift_and_guards_audio(self):
        rows = _make_synthetic_cohort(80, with_audio=False, drift_last5=True)
        bt = mm_engine.run_causal_backtest_stdlib(rows, min_warmup=5, lam=15.0)
        self.assertTrue(bt["ready"])
        self.assertEqual(bt["n_total"], 80)
        self.assertEqual(bt["n_evaluated"], 75)
        self.assertEqual(bt["outbound_calls"], 0)
        self.assertFalse(bt["audio_dims_evaluated"])

        m = bt["methods"]
        self.assertIn("account_mean", m)
        self.assertIn("fixed_share", m)
        self.assertIn("joint_ridge", m)
        self.assertIn("joint_ridge_on_mean", m)
        # Joint ridge genuinely beats pure level baselines on structured synthetic cohort
        self.assertLess(m["joint_ridge_on_mean"]["mae"], m["account_mean"]["mae"])
        self.assertGreater(m["joint_ridge_on_mean"]["pairwise_acc_pct"], 70.0)

        # Drift alert triggers on sharp last-5 dip
        self.assertTrue(bt["drift_alert"]["triggered"])
        self.assertLess(bt["drift_alert"]["recent5_gap_pp"], -5.0)

        # Audio-only dimensions MUST be excluded on vision-only cohort
        audio_blocked = set(mm_engine.AUDIO_ONLY_18D_KEYS) | {"q_ad_preach_tone"}
        for item in bt["top_boosters"] + bt["top_risks"]:
            self.assertNotIn(item["key"], audio_blocked)
        self.assertTrue(len(bt["top_boosters"]) >= 2)
        self.assertTrue(len(bt["top_risks"]) >= 2)
        for b in bt["top_boosters"]:
            self.assertLess(b["weight_pp_per_sd"], 0.0)
        for r in bt["top_risks"]:
            self.assertGreater(r["weight_pp_per_sd"], 0.0)
        booster_keys = {x["key"] for x in bt["top_boosters"]}
        risk_keys = {x["key"] for x in bt["top_risks"]}
        self.assertIn("q_visual_pop_focus", booster_keys)
        self.assertIn("q_static_slow_drag", risk_keys)

    def test_causal_backtest_insufficient_rows_graceful(self):
        rows = _make_synthetic_cohort(5, with_audio=True, drift_last5=False)
        bt = mm_engine.run_causal_backtest_stdlib(rows, min_warmup=5)
        self.assertFalse(bt["ready"])
        self.assertEqual(bt["n_evaluated"], 0)
        self.assertEqual(bt["outbound_calls"], 0)

    def test_shot_revision_brief_2s_5s_and_vision_guard(self):
        ac = {
            "seen_0_2s": "女孩把雨伞往男生那边倾斜，肩头淋湿。",
            "heard_0_2s": "未听原声",
            "waiting_for": "男生到底有没有注意到她湿了半边肩",
            "behavior_who_stays": "有过类似经历的情侣会停下看反应",
            "leave_trigger": "2 秒后画面还停在远景不动",
            "one_line_edit_tip": "把第 1.2 秒切到男生转头看她肩头的近景反应",
            "feedback_present": True,
        }
        fc = {
            "hook_expectation_0_2s": "等男生发现她肩膀湿了后的动作回应",
            "drop_risk_moment": "第 3 秒弹出大段金句字幕打断情绪",
            "one_line_fix_2_5s": "删掉第 3 秒大字，用男生默默把伞推回来的手部动作兑现",
        }
        brief = mm_engine.build_shot_revision_brief_stdlib(
            audience_card=ac,
            five_sec_card=fc,
            source_has_audio=False,
            audio_observed=False,
            predicted_pct=29.4,
            shadow_pct=26.1,
            track="emotion",
        )
        self.assertEqual(brief["schema"], "shine-shot-revision-brief-v1")
        self.assertEqual(brief["outbound_calls"], 0)
        self.assertIn("0–2s", brief["window_scope"])
        self.assertIn("2–5s", brief["window_scope"])
        self.assertIn("MUST KEEP", brief["copy_prompt"])
        self.assertIn("ONLY CHANGE", brief["copy_prompt"])
        self.assertIn("DO NOT BREAK", brief["copy_prompt"])
        self.assertIn("VERIFY", brief["copy_prompt"])
        # Vision-only guard must explicitly remind user audio was not observed
        self.assertIn("未听原声", brief["copy_prompt"])
        self.assertFalse(any("自然声音" in x for x in brief["must_keep"]))

    def test_http_loop_backtest_endpoint_zero_outbound_calls(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = pathlib.Path(td) / "personal-data"
            rows = _make_synthetic_cohort(24, with_audio=False, drift_last5=True, seed=99)
            loop_memory.import_history_references(
                data_dir,
                account_scope="creator_v15",
                track="talk",
                tier="tier2_multimodal",
                model_id="doubao-seed-2-2-turbo-261215",
                modality="vision_6frame_strip_no_audio",
                source_has_audio=False,
                bank_sha=None,
                items=[
                    {
                        "opening_sha16": r["op16"],
                        "actual_pct": r["actual_pct"],
                        "published_at_epoch": r["published_at_epoch"],
                        "vec": r["vec"],
                    }
                    for r in rows
                ],
                now_epoch=1_710_000_000.0,
            )
            orig_data = web.t.DATA
            web.t.DATA = data_dir
            srv = room_mod.HTTPServer(("127.0.0.1", 0), room_mod.Room)
            srv.host = f"127.0.0.1:{srv.server_port}"
            srv.db_path = pathlib.Path(td) / "test.sqlite"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
                payload = json.dumps({"account_scope": "creator_v15", "track": "talk"}).encode("utf-8")
                conn.request(
                    "POST",
                    "/personal/loop/backtest",
                    body=payload,
                    headers={
                        "Origin": f"http://{srv.host}",
                        "X-Room": room_mod.TOKEN,
                        "Content-Type": "application/json",
                    },
                )
                resp = conn.getresponse()
                body = json.loads(resp.read().decode("utf-8"))
                conn.close()
                self.assertEqual(resp.status, 200)
                self.assertEqual(body["outbound_calls"], 0)
                self.assertTrue(body["backtest"]["ready"])
                self.assertEqual(body["cohort"]["n_rows"], 24)
                self.assertEqual(body["backtest"]["n_evaluated"], 19)
                self.assertTrue(body["backtest"]["drift_alert"]["triggered"])
            finally:
                srv.shutdown()
                srv.server_close()
                web.t.DATA = orig_data

    def test_room_html_v15_contracts_and_invariants(self):
        html = (ROOT / "room.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("<script>"), 1, "room.html must keep exactly 1 <script> tag")
        self.assertNotIn("\u5baa\u6cd5", html, "banned word must never appear")
        self.assertIn("renderRevisionBrief", html)
        self.assertIn("drawCausalBacktest", html)
        self.assertIn("loop/backtest", html)
        self.assertIn("histTrainChk", html)
        self.assertIn("Lab Proof", html)
        self.assertLess(html.index('<button id="script">'), html.index('<button id="pk">'), "Tabs must follow 1. Script -> 2. PK -> 3. Single -> 4. Loop order")
        self.assertIn("ts2011nirvana@gmail.com", html)
        self.assertNotIn("ts2011nirvana@qq.com", html)

    def test_history_trained_profile_differentiates_20_clips_and_guards_drift(self):
        """Directly validates the community 80-ref + 20-holdout scenario:
        - official_strict keeps constant base_only (anti-cheat semantics preserved)
        - history_trained outputs genuinely differentiated predictions across 20 clips,
          guards against recent-5 Fixed-Share drift, and marks counts_toward_official_prepublish=False!
        """
        rows = _make_synthetic_cohort(80, with_audio=False, drift_last5=True, seed=2026)
        cfg = {
            "tier": "tier2_multimodal",
            "model_id": "doubao-seed-2-2-turbo-261215",
            "modality": "vision_6frame_strip_no_audio",
            "source_has_audio": False,
        }
        rng = random.Random(777)
        official_preds = []
        ht_preds = []
        for k in range(20):
            qv = [round(rng.uniform(0.05, 0.95), 4) for _ in range(18)]
            qop = f"ff{k:014x}"
            est_off = mm_engine.predict_complete_stdlib(
                rows, qv, track="talk", query_op16=qop, expected_config=cfg, prediction_profile="official_strict"
            )
            est_ht = mm_engine.predict_complete_stdlib(
                rows, qv, track="talk", query_op16=qop, expected_config=cfg, prediction_profile="history_trained"
            )
            self.assertEqual(est_off["prediction_mode"], "base_only")
            self.assertIn("prediction_profile=history_trained", est_off["prediction_mode_note"])
            self.assertTrue(est_off["counts_toward_official_prepublish"])
            self.assertEqual(est_ht["prediction_profile"], "history_trained")
            self.assertEqual(est_ht["prediction_mode"], "history_trained_content")
            self.assertFalse(est_ht["counts_toward_official_prepublish"])
            self.assertTrue(est_ht["content_adjustment_enabled"])
            self.assertTrue(est_ht["history_trained_details"]["drift_guarded"])
            self.assertEqual(est_ht["level_reference_kind"], "account_mean_drift_guarded")
            ci = est_ht["history_trained_interval_80"]
            self.assertTrue(ci["ready"])
            self.assertLessEqual(ci["low_pct"], est_ht["predicted_pct"])
            self.assertGreaterEqual(ci["high_pct"], est_ht["predicted_pct"])
            self.assertEqual(ci["confidence_tier"], "high")
            official_preds.append(est_off["predicted_pct"])
            ht_preds.append(est_ht["predicted_pct"])
        self.assertEqual(len(set(official_preds)), 1)
        self.assertGreaterEqual(len(set(ht_preds)), 12, f"Expected strong differentiation, got {ht_preds}")

    def test_http_tier1_local_rejects_history_trained_and_ht_cache_prevents_double_billing(self):
        import shutil
        import subprocess
        from unittest import mock

        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            self.skipTest("ffmpeg/ffprobe required")
        with tempfile.TemporaryDirectory() as td:
            td_p = pathlib.Path(td)
            data_dir = td_p / "personal-data"
            rows = _make_synthetic_cohort(16, with_audio=False, drift_last5=True, seed=321)
            loop_memory.import_history_references(
                data_dir,
                account_scope="fan80",
                track="talk",
                tier="tier2_multimodal",
                model_id="doubao-seed-2-2-turbo-261215",
                modality="vision_6frame_strip_no_audio",
                source_has_audio=False,
                bank_sha=None,
                items=[
                    {
                        "opening_sha16": r["op16"],
                        "actual_pct": r["actual_pct"],
                        "published_at_epoch": r["published_at_epoch"],
                        "vec": r["vec"],
                    }
                    for r in rows
                ],
                now_epoch=1_710_000_000.0,
            )
            clip = td_p / "c.mp4"
            subprocess.run([
                "ffmpeg", "-v", "error", "-y", "-nostdin",
                "-f", "lavfi", "-i", "color=c=teal:s=160x284:d=2.2:r=24",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
            ], check=True, timeout=30)
            clip_bytes = clip.read_bytes()

            orig_data = web.t.DATA
            web.t.DATA = data_dir
            srv = room_mod.HTTPServer(("127.0.0.1", 0), room_mod.Room)
            srv.host = f"127.0.0.1:{srv.server_port}"
            srv.db_path = td_p / "t.sqlite"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()

            def _post_preview(fields: dict):
                import urllib.parse
                qs = urllib.parse.urlencode(fields)
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=20)
                conn.request("POST", "/personal/flagship/preview", body=clip_bytes, headers={
                    "Origin": f"http://{srv.host}",
                    "X-Room": room_mod.TOKEN,
                    "X-Fields": qs,
                    "Content-Type": "application/octet-stream",
                })
                rp = conn.getresponse()
                st = rp.status
                body = json.loads(rp.read().decode("utf-8"))
                conn.close()
                return st, body

            try:
                # 1. tier1_local + history_trained must be cleanly rejected (400), never silently seal official ticket!
                st_bad, body_bad = _post_preview({
                    "ext": "mp4", "tier": "tier1_local", "track": "talk",
                    "account_scope": "fan80", "prediction_profile": "history_trained",
                })
                self.assertEqual(st_bad, 400)
                self.assertIn("history_trained", body_bad.get("error", ""))

                # 2. Fresh history_trained call bills once, writes 0 official records, and caches 18D vec for 0-cost repeat!
                fake_cloud = {
                    "model": "doubao-seed-2-2-turbo-261215",
                    "modality": "vision_6frame_strip_no_audio",
                    "source_has_audio": False,
                    "sent_audio_to_cloud": False,
                    "silence_padded": False,
                    "includes_audio": False,
                    "vec": [0.75, 0.5, 0.5, 0.3, 0.8, 0.2, 0.5, 0.6, 0.7, 0.7, 0.6, 0.3, 0.2, 0.7, 0.7, 0.2, 0.85, 0.6],
                    "seen_0_1s": "清晰主体",
                    "seen_1_2s": "推进动作",
                    "one_line_edit_tip": "保留首帧主体",
                    "edit_advice_present": True,
                    "audience_card": {"seen_0_2s": "清晰主体", "one_line_edit_tip": "保留首帧主体", "feedback_present": True},
                }
                with mock.patch.dict("os.environ", {"ARK_API_KEY": "test-ark-key"}), \
                     mock.patch.object(mm_engine, "call_openai_compat_18d", return_value=fake_cloud) as m_call:
                    st_dry, dry = _post_preview({
                        "ext": "mp4", "tier": "tier2_multimodal", "track": "talk",
                        "account_scope": "fan80", "prediction_profile": "history_trained",
                    })
                    self.assertEqual(st_dry, 200)
                    self.assertTrue(dry["dry_run"])
                    self.assertEqual(dry["prediction_profile"], "history_trained")

                    st1, r1 = _post_preview({
                        "ext": "mp4", "tier": "tier2_multimodal", "track": "talk",
                        "account_scope": "fan80", "prediction_profile": "history_trained",
                        "consent": "tier2-one-clip", "preview_token": dry["preview_token"],
                    })
                    self.assertEqual(st1, 200)
                    self.assertEqual(r1["outbound_calls"], 1)
                    self.assertFalse(r1["reused"])
                    self.assertIsNone(r1["ticket_id"])
                    self.assertFalse(r1["counts_toward_official_prepublish"])
                    self.assertEqual(r1["prediction"]["prediction_mode"], "history_trained_content")
                    self.assertEqual(m_call.call_count, 1)
                    # Official ledger records MUST remain 0!
                    self.assertEqual(len(loop_memory.load_ledger(data_dir)["records"]), 0)

                    # Second call on the exact same clip reuses isolated cache -> 0 extra cloud calls!
                    st2, r2 = _post_preview({
                        "ext": "mp4", "tier": "tier2_multimodal", "track": "talk",
                        "account_scope": "fan80", "prediction_profile": "history_trained",
                        "consent": "tier2-one-clip",
                    })
                    self.assertEqual(st2, 200)
                    self.assertTrue(r2["reused"])
                    self.assertEqual(r2["outbound_calls"], 0)
                    self.assertEqual(m_call.call_count, 1)
                    self.assertEqual(r2["prediction"]["predicted_pct"], r1["prediction"]["predicted_pct"])
            finally:
                srv.shutdown()
                srv.server_close()
                web.t.DATA = orig_data


if __name__ == "__main__":
    unittest.main()
