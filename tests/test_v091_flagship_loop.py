"""Comprehensive unit, media, security & HTTP negative-reproducer tests for v0.9.3 backend.
Covers EVERY Codex R93 + R94 P0/P1 finding (P0-2 through P0-7, P1-1, P1-2, media93, offset94, http94,
plus pure-stdlib adaptive95 & conformal intervals) under `python -S` (pure stdlib + FFmpeg).
"""
from __future__ import annotations

import http.client
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal import mm_engine, loop_memory, track
import room


def _make_18d_dict(val: float) -> dict:
    return {k: val for k in mm_engine.UNIVERSAL_18D_KEYS}


class TestV093FlagshipHardened(unittest.TestCase):
    def test_p0_3_feature_scale_contract_raw_1_maps_to_0_1(self):
        d_one = _make_18d_dict(1)
        d_two = _make_18d_dict(2)
        v1 = mm_engine.vector_from_18d(d_one, scale="raw_0_10")
        v2 = mm_engine.vector_from_18d(d_two, scale="raw_0_10")
        self.assertAlmostEqual(v1[0], 0.1, places=6)
        self.assertAlmostEqual(v2[0], 0.2, places=6)
        self.assertEqual(mm_engine.vector_from_18d(_make_18d_dict(0.1), scale="norm_0_1"), v1)

        # Reject bools, missing keys, out-of-range, wrong dim, non-finite
        bad_bool = dict(d_one, q_leave_risk=True)
        with self.assertRaises(ValueError):
            mm_engine.vector_from_18d(bad_bool, scale="raw_0_10")
        with self.assertRaises(ValueError):
            mm_engine.vector_from_18d({"q_leave_risk": 5}, scale="raw_0_10")
        with self.assertRaises(ValueError):
            mm_engine.validate_vector([1.1], scale="norm_0_1")
        with self.assertRaises(ValueError):
            mm_engine.validate_vector([0.5] * 17, scale="norm_0_1")
        with self.assertRaises(ValueError):
            mm_engine.validate_vector([float("nan")] * 18, scale="norm_0_1")

    def test_p0_2_track_isolation_and_progressive_stacking(self):
        X = [[0.1 * i] + [0.5] * 17 for i in range(1, 9)]
        y = [20.0 + 4.0 * i for i in range(1, 9)]
        prior = mm_engine.ridge_fit_stdlib(X, y, lam=1.0)
        hist = [{"op16": f"op{i:014d}", "actual_pct": y[i], "base_pred": y[i] - 2.0, "vec": X[i]} for i in range(len(y))]

        res_talk = mm_engine.mm_rap_predict(
            hist, [0.5] * 18, track="talk", base_pred=35.0, prior_model=prior, prior_version="test_prior_v1", query_op16="zz99999999999999"
        )
        self.assertTrue(res_talk["prior_applied"])
        self.assertEqual(res_talk["mode"], "stacked_t1_plus_mm_prior")
        self.assertEqual(res_talk["prior_version"], "test_prior_v1")

        # Animation track MUST reject live-human prior contamination!
        res_anim = mm_engine.mm_rap_predict(
            hist, [0.5] * 18, track="animation", base_pred=35.0, prior_model=prior, prior_version="test_prior_v1", query_op16="zz99999999999999"
        )
        self.assertFalse(res_anim["prior_applied"])
        self.assertIsNone(res_anim["prior_version"])
        self.assertEqual(res_anim["mode"], "stacked_t1_plus_mm_local")

    def test_p0_4_duplicate_and_self_history_rejected(self):
        hist_dup = [{"op16": "sameop1111111111", "actual_pct": 30.0, "vec": [0.5] * 18} for _ in range(5)]
        with self.assertRaises(ValueError):
            mm_engine.mm_rap_predict(hist_dup, [0.5] * 18, query_op16="otherop222222222")

        hist_self = [{"op16": f"op{i:014d}", "actual_pct": 30.0, "vec": [0.5] * 18} for i in range(5)]
        with self.assertRaises(ValueError):
            mm_engine.mm_rap_predict(hist_self, [0.5] * 18, query_op16="op00000000000000")

        with self.assertRaises(ValueError):
            mm_engine.mm_rap_predict(hist_self, [0.5] * 18, temp=-0.1, query_op16="newop99999999999")

    def test_p0_7_strict_2s_boundary_positive_negative_origin_and_delayed_audio(self):
        proof = mm_engine.verify_synthetic_boundary_invariance()
        self.assertTrue(proof["pass"], f"Boundary proof failed: {proof}")
        self.assertTrue(proof["video_rgb_bit_identical"])
        self.assertTrue(proof["audio_full_len_equal"])
        self.assertEqual(proof["audio_max_pcm_diff_full"], 0)
        self.assertTrue(proof["metadata_stripped"])
        self.assertTrue(proof["positive_origin_1s_bit_identical"])
        self.assertLessEqual(proof["delayed_audio_first500ms_peak"], 16)
        self.assertGreater(proof["delayed_audio_after800ms_peak"], 1000)

    def test_p1_2_swapped_pk_abstain_never_emits_forced_pick_and_rejects_dups(self):
        dec = mm_engine.combine_swapped_pk(0.80, 0.25, id_a="cut1", id_b="cut2", opening_a="aaaa1111", opening_b="bbbb2222")
        self.assertEqual(dec["verdict"], "decided")
        self.assertEqual(dec["winner"], "cut1")
        self.assertNotIn("forced_pick", dec)

        conf = mm_engine.combine_swapped_pk(0.70, 0.70, id_a="cut1", id_b="cut2")
        self.assertEqual(conf["verdict"], "conflict_abstain")
        self.assertIsNone(conf["winner"])
        self.assertNotIn("forced_pick", conf)

        with self.assertRaises(ValueError):
            mm_engine.combine_swapped_pk(0.8, 0.2, id_a="same", id_b="same")
        with self.assertRaises(ValueError):
            mm_engine.combine_swapped_pk(0.8, 0.2, id_a="a", id_b="b", opening_a="op111111", opening_b="op111111")
        with self.assertRaises(ValueError):
            mm_engine.combine_swapped_pk(0.8, 0.2, id_a="a", id_b="b", min_margin=0.6)

    def test_adaptive95_stdlib_and_conformal_interval(self):
        # Verify pure-stdlib adaptive95 runs cleanly on both 18d and 36d inputs + conformal intervals
        X18 = [[((i * 7 + j * 3) % 10) / 10.0 for j in range(18)] for i in range(10)]
        y = [22.0 + 3.0 * i for i in range(10)]
        q18 = [0.4] * 18
        errs = [[1.0 if j == 11 else 8.0 for j in range(18)] for _ in range(3)]
        res = mm_engine.adaptive95_next_opening_stdlib(X18, y, q18, errs, local=35.0)
        self.assertTrue(0.0 <= res["pred"] <= 100.0)
        self.assertEqual(len(res["raw"]), 18)
        self.assertEqual(len(res["weights"]), 18)
        self.assertAlmostEqual(sum(res["weights"]), 1.0, places=4)
        # Expert #11 had lowest cumulative error -> highest weight!
        self.assertEqual(res["weights"].index(max(res["weights"])), 11)
        self.assertGreater(res["strength"], 0.1)

        ci = mm_engine.conformal_interval_stdlib([1.2, 2.5, 3.1, 4.0, 5.2, 6.8], 35.0, alpha=0.20)
        self.assertTrue(ci["ready"])
        self.assertEqual(ci["low_pct"], round(35.0 - ci["radius_pp"], 1))
        self.assertEqual(ci["high_pct"], round(35.0 + ci["radius_pp"], 1))

    def test_p0_4_p0_5_publish_time_maturity_scope_crosscheck_and_paired_ab(self):
        with tempfile.TemporaryDirectory() as td:
            ddir = pathlib.Path(td)
            t0 = 1_700_000_000.0
            r1 = loop_memory.record_prepublish(
                ddir, opening_sha16="op00000000000001", tier="tier3_flagship",
                predicted_pct=40.0, account_scope="acc_a", track="talk", model_id="gemini-4-neon",
                provenance="server_sealed", controls={"mean": 45.0}, vec=[0.5] * 18, now_epoch=t0,
            )
            tid1 = r1["record"]["ticket_id"]

            # Negative case (Codex R94 P0-5): Sealed at t0, published 24h later, settled at t0+25h (only 1h since publish!)
            # MUST remain early_preview, NOT settled_24h!
            late_pub = loop_memory.settle_actual(
                ddir, opening_sha16="op00000000000001", actual_pct=48.0,
                ticket_id=tid1, account_scope="acc_a",
                published_at_epoch=t0 + 24 * 3600, now_epoch=t0 + 25 * 3600,
            )
            self.assertFalse(late_pub["settled_24h"])
            self.assertEqual(late_pub["record"]["maturity"], "early_preview")

            # Negative case: Omitting published_at_epoch MUST also stay early_preview!
            no_pub = loop_memory.settle_actual(
                ddir, opening_sha16="op00000000000001", actual_pct=48.0,
                ticket_id=tid1, account_scope="acc_a", now_epoch=t0 + 50 * 3600,
            )
            self.assertFalse(no_pub["settled_24h"])
            self.assertEqual(no_pub["record"]["maturity"], "early_preview")

            # Negative case (Codex R94 P0-4): Wrong account_scope or opening_sha16 with valid ticket_id MUST 409!
            with self.assertRaises(loop_memory.TicketConflict) as cm:
                loop_memory.settle_actual(
                    ddir, opening_sha16="op99999999999999", actual_pct=48.0,
                    ticket_id=tid1, account_scope="acc_b",
                    published_at_epoch=t0 + 60, now_epoch=t0 + 26 * 3600,
                )
            self.assertEqual(cm.exception.code, "scope_mismatch")

            # Codex R96 P0-5: Locking first published_at_epoch & explicit observed_at_epoch!
            # Cannot change published_at_epoch on subsequent settle call!
            with self.assertRaises(loop_memory.TicketConflict) as cm_lock:
                loop_memory.settle_actual(
                    ddir, opening_sha16="op00000000000001", actual_pct=48.0,
                    ticket_id=tid1, account_scope="acc_a",
                    published_at_epoch=t0 + 24 * 3600 + 1800, now_epoch=t0 + 50 * 3600,
                )
            self.assertEqual(cm_lock.exception.code, "publish_time_locked")

            # Missing ticket_id MUST raise ValueError (HTTP 400)!
            with self.assertRaises(ValueError):
                loop_memory.settle_actual(
                    ddir, opening_sha16="op00000000000001", actual_pct=48.0,
                    ticket_id=None, account_scope="acc_a",
                    published_at_epoch=t0 + 24 * 3600, now_epoch=t0 + 50 * 3600,
                )

            # Submitting a 2h-old screenshot 30h later via observed_at_epoch MUST stay early_preview!
            early_shot = loop_memory.settle_actual(
                ddir, opening_sha16="op00000000000001", actual_pct=48.0,
                ticket_id=tid1, account_scope="acc_a",
                published_at_epoch=t0 + 24 * 3600, observed_at_epoch=t0 + 26 * 3600,
                now_epoch=t0 + 60 * 3600,
            )
            self.assertFalse(early_shot["settled_24h"])
            self.assertEqual(early_shot["record"]["observation_age_bucket"], "lt_24h_early")

            # True >=24h after locked published_at_epoch succeeds!
            fin = loop_memory.settle_actual(
                ddir, opening_sha16="op00000000000001", actual_pct=48.0,
                ticket_id=tid1, account_scope="acc_a",
                published_at_epoch=t0 + 24 * 3600, observed_at_epoch=t0 + 48.5 * 3600,
                now_epoch=t0 + 49 * 3600,
            )
            self.assertTrue(fin["settled_24h"])
            self.assertTrue(fin["needs_reflection"])
            self.assertEqual(fin["record"]["observation_age_bucket"], "snapshot_24_25h")

            # Wrong scope on commit_reflection MUST 409; missing ticket_id MUST raise ValueError!
            with self.assertRaises(ValueError):
                loop_memory.commit_reflection(
                    ddir, opening_sha16="op00000000000001", lesson_text="missing ticket",
                    falsifiable_check="check later", ticket_id=None, account_scope="acc_a",
                    now_epoch=t0 + 50 * 3600,
                )
            with self.assertRaises(loop_memory.TicketConflict) as cm2:
                loop_memory.commit_reflection(
                    ddir, opening_sha16="op99999999999999", lesson_text="wrong scope lesson",
                    falsifiable_check="check later pairs", ticket_id=tid1, account_scope="acc_b",
                    now_epoch=t0 + 50 * 3600,
                )
            self.assertEqual(cm2.exception.code, "scope_mismatch")

            # Codex R96 P0-5: Promotion disabled -> hypotheses remain advisory and evaluate raises promotion_disabled!
            t1 = t0 + 50 * 3600
            h_a = loop_memory.commit_reflection(
                ddir, opening_sha16="op00000000000001", lesson_text="always use subtitles",
                falsifiable_check="paired check", ticket_id=tid1, account_scope="acc_a", now_epoch=t1,
            )["card"]
            self.assertEqual(h_a["status"], "hypothesis_advisory")
            with self.assertRaises(loop_memory.TicketConflict) as cm_prom:
                loop_memory.evaluate_hypothesis_server(ddir, hypothesis_id=h_a["id"], account_scope="acc_a")
            self.assertEqual(cm_prom.exception.code, "promotion_disabled")

    def test_http_r94_full_reproducers_real_history_token_idempotency_and_pk(self):
        calls: list[str] = []

        def fake_post(url, payload, headers, **kwargs):
            calls.append(json.dumps(payload, ensure_ascii=False))
            return {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": json.dumps({
                                **dict.fromkeys(mm_engine.UNIVERSAL_18D_KEYS, 4),
                                "seen_0_1s": "首秒看清人物",
                                "seen_1_2s": "第二秒切入主题",
                                "one_line_edit_tip": "第1秒提早亮出核心反差。",
                            })
                        }]
                    }
                }]
            }

        now = [1_800_000_000.0]
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(loop_memory, "_now_epoch", lambda ep=None: float(ep) if ep is not None else now[0]),
            patch.object(mm_engine, "_http_post_json", fake_post),
            patch.dict(os.environ, {"GEMINI_API_KEY": "mock_key"}, clear=False),
        ):
            old_data = track.DATA
            track.DATA = pathlib.Path(td) / "personal-data"
            srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
            srv.db_path = pathlib.Path(td) / "room.sqlite"
            port = srv.server_port
            srv.host = f"127.0.0.1:{port}"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                tok = room.TOKEN

                def post(route: str, data, fields: dict | None = None, *, origin: str | None = None, xtok: str | None = None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                    is_bin = isinstance(data, bytes)
                    conn.request(
                        "POST", route,
                        body=data if is_bin else json.dumps(data).encode("utf-8"),
                        headers={
                            "Content-Type": "application/octet-stream" if is_bin else "application/json",
                            "Origin": origin or f"http://127.0.0.1:{port}",
                            "X-Room": xtok if xtok is not None else tok,
                            "X-Fields": urlencode(fields or {}),
                        },
                    )
                    r = conn.getresponse()
                    raw = r.read().decode("utf-8", errors="ignore")
                    conn.close()
                    return r.status, (json.loads(raw) if raw.strip().startswith("{") else raw)

                # 1. Security 403 checks
                self.assertEqual(post("/personal/tiers", {}, origin="https://evil.example")[0], 403)
                self.assertEqual(post("/personal/tiers", {}, xtok="bad")[0], 403)

                # 2. P0-3: /personal/mm/predict MUST reject omitted scale!
                st_no_scale, _ = post("/personal/mm/predict", {"history_rows": [], "query_vec": [0.5] * 18})
                self.assertEqual(st_no_scale, 400)

                # 3. P0-4: /personal/mm/predict with explicit scale seals ONLY as client_sandbox_unverified -> official count MUST stay 0!
                st_sb, sb = post("/personal/mm/predict", {
                    "scale": "norm_0_1", "track": "talk", "account_scope": "default",
                    "opening_sha16": "aa00000000000001", "query_vec": [0.5] * 18,
                    "history_rows": [], "seal_to_loop": True,
                })
                self.assertEqual(st_sb, 200)
                self.assertEqual(sb["provenance"], "client_sandbox_unverified")
                now[0] += 90000
                post("/personal/loop/settle", {
                    "ticket_id": sb["ticket_id"], "account_scope": "default",
                    "opening_sha16": "aa00000000000001", "actual_pct": 40.0,
                    "published_at_epoch": now[0] - 89000,
                })
                _, dash0 = post("/personal/loop/dashboard", {"account_scope": "default", "track": "talk"})
                self.assertEqual(dash0["total_settled_24h_official"], 0)
                self.assertEqual(dash0["total_sandbox_unverified"], 1)

                # 4. Seed 6 REAL server_sealed settled clips for account_scope="default", track="talk",
                #    matching exact tier3_flagship / gemini-4-neon / native_video_audio_2s config!
                for i in range(1, 7):
                    t_c = now[0] + i * 100
                    rr = loop_memory.record_prepublish(
                        track.DATA, opening_sha16=f"bb0000000000000{i}", tier="tier3_flagship",
                        predicted_pct=30.0 + i, account_scope="default", track="talk",
                        model_id="gemini-4-neon", modality="native_video_audio_2s",
                        provenance="server_sealed", vec=[0.1 * i] + [0.4] * 17, now_epoch=t_c,
                    )
                    loop_memory.settle_actual(
                        track.DATA, opening_sha16=f"bb0000000000000{i}", actual_pct=25.0 + 3.0 * i,
                        ticket_id=rr["record"]["ticket_id"], account_scope="default",
                        published_at_epoch=t_c + 60, observed_at_epoch=t_c + 25 * 3600, now_epoch=t_c + 25 * 3600,
                    )
                now[0] += 30 * 3600

                # 4b. Tier 1 local returns REAL prediction + ticket (0 cloud calls), and Tier 2 sees 0 T3 history!
                clip = (ROOT / "examples" / "demo.mp4").read_bytes()
                st_t1, ans_t1 = post("/personal/flagship/preview", clip, {
                    "ext": "mp4", "tier": "tier1_local", "track": "talk", "account_scope": "default",
                })
                self.assertEqual(st_t1, 200)
                self.assertIn("prediction", ans_t1)
                self.assertIn("ticket_id", ans_t1)
                self.assertEqual(ans_t1["outbound_calls"], 0)

                st_t2_dry, dry_t2 = post("/personal/flagship/preview", clip, {
                    "ext": "mp4", "tier": "tier2_multimodal", "track": "talk", "account_scope": "default",
                })
                self.assertEqual(st_t2_dry, 200)
                self.assertEqual(dry_t2["settled_history_count"], 0)

                # 5. P0-6 + P0-2: Real video upload dry-run -> 0 calls, shows real settled_history_count=6, mints preview_token!
                f_def = {"ext": "mp4", "tier": "tier3_flagship", "track": "talk", "account_scope": "default"}
                st_dry, dry = post("/personal/flagship/preview", clip, f_def)
                self.assertEqual(st_dry, 200)
                self.assertTrue(dry["dry_run"])
                self.assertEqual(dry["outbound_calls"], 0)
                self.assertEqual(dry["settled_history_count"], 6)
                self.assertFalse(dry["history_text_sent"])
                self.assertTrue(dry["preview_token"])
                self.assertEqual(len(calls), 0)

                # Consented upload WITHOUT preview_token -> MUST 409!
                st_notok, err_notok = post("/personal/flagship/preview", clip, {**f_def, "consent": "flagship-one-clip"})
                self.assertEqual(st_notok, 409)
                self.assertEqual(err_notok.get("code"), "preview_token_required")
                self.assertEqual(len(calls), 0)

                # Consented upload WITH valid preview_token -> executes EXACTLY 1 call, uses REAL 6 settled history rows!
                f_go = {**f_def, "consent": "flagship-one-clip", "preview_token": dry["preview_token"]}
                st_go, ans = post("/personal/flagship/preview", clip, f_go)
                self.assertEqual(st_go, 200)
                self.assertFalse(ans["dry_run"])
                self.assertFalse(ans["reused"])
                self.assertEqual(ans["outbound_calls"], 1)
                self.assertEqual(ans["settled_history_count"], 6)
                self.assertEqual(ans["prediction"]["controls"]["n_settled"], 6)
                self.assertEqual(ans["prediction"]["mode"], "adaptive95_single_stream_loop")
                self.assertFalse(ans["prediction"]["is_dual_36d"])
                self.assertIn("audience_card", ans)
                self.assertEqual(ans["audience_card"]["schema"], "audience-card-4plus1-v1")
                self.assertEqual(dry["includes_audio_to_cloud"], ans["includes_audio"])
                self.assertEqual(len(calls), 1)
                self.assertFalse(any("always use subtitles" in c for c in calls))

                # Exact repeat -> idempotent cache hit, 0 extra calls, ZERO missing keys vs first response!
                st_rep, again = post("/personal/flagship/preview", clip, f_go)
                self.assertEqual(st_rep, 200)
                self.assertTrue(again["reused"])
                self.assertEqual(again["outbound_calls"], 0)
                self.assertEqual(again["ticket_id"], ans["ticket_id"])
                self.assertEqual(set(ans.keys()) - set(again.keys()), set())
                self.assertEqual(len(calls), 1)

                # Reusing default's preview_token under scope_other -> MUST 409!
                st_xscope, err_x = post("/personal/flagship/preview", clip, {**f_go, "account_scope": "scope_other"})
                self.assertEqual(st_xscope, 409)
                self.assertEqual(err_x.get("code"), "preview_token_mismatch")
                self.assertEqual(len(calls), 1)

                # Fresh dry-run + consent under scope_other -> distinct ticket, n_settled=0, true scope persisted!
                st_dry2, dry2 = post("/personal/flagship/preview", clip, {**f_def, "account_scope": "scope_other"})
                self.assertEqual(st_dry2, 200)
                self.assertEqual(dry2["settled_history_count"], 0)
                st_go2, ans2 = post("/personal/flagship/preview", clip, {
                    **f_def, "account_scope": "scope_other",
                    "consent": "flagship-one-clip", "preview_token": dry2["preview_token"],
                })
                self.assertEqual(st_go2, 200)
                self.assertNotEqual(ans2["ticket_id"], ans["ticket_id"])
                self.assertEqual(ans2["account_scope"], "scope_other")
                self.assertEqual(ans2["prediction"]["controls"]["n_settled"], 0)
                self.assertEqual(loop_memory.load_ledger(track.DATA)["records"][-1]["account_scope"], "scope_other")

                # 6. P1-2: /personal/pk/swapped MUST reject missing opening fingerprints AND abstain on server tickets without bidirectional evidence!
                st_pk_bad, _ = post("/personal/pk/swapped", {
                    "id_a": "left", "id_b": "right", "p_a_when_first": 0.8, "p_b_when_first": 0.2,
                })
                self.assertEqual(st_pk_bad, 400)

                led_recs = [r for r in loop_memory.load_ledger(track.DATA)["records"] if r["account_scope"] == "default" and r["provenance"] == "server_sealed"]
                st_pk_abst, pk_abst = post("/personal/pk/swapped", {
                    "account_scope": "default",
                    "ticket_a": led_recs[0]["ticket_id"], "ticket_b": led_recs[1]["ticket_id"],
                    "p_a_when_first": 0.9, "p_b_when_first": 0.1,
                })
                self.assertEqual(st_pk_abst, 200)
                self.assertEqual(pk_abst["verdict"], "abstain_no_server_evidence")
                self.assertIsNone(pk_abst["winner"])
                self.assertFalse(pk_abst["official_recommendation"])

                # 7. Codex R98 P1: Silent source video MUST receive dedicated silent prompt (zero audio/music instruction!)
                import subprocess
                sil_p = pathlib.Path(td) / "silent_src.mp4"
                subprocess.run([
                    "ffmpeg", "-y", "-v", "error", "-nostdin",
                    "-f", "lavfi", "-i", "color=c=0x224466:s=160x240:r=30:d=2.4",
                    "-c:v", "libx264", str(sil_p),
                ], check=True)
                sil_bytes = sil_p.read_bytes()
                f_sil = {"ext": "mp4", "tier": "tier3_flagship", "track": "talk", "account_scope": "silent_scope"}
                _, d_sil = post("/personal/flagship/preview", sil_bytes, f_sil)
                self.assertFalse(d_sil["includes_audio_to_cloud"])
                st_sil, ans_sil = post("/personal/flagship/preview", sil_bytes, {
                    **f_sil, "consent": "flagship-one-clip", "preview_token": d_sil["preview_token"],
                })
                self.assertEqual(st_sil, 200)
                self.assertFalse(ans_sil["includes_audio"])
                self.assertIn("不含原声", calls[-1])
                self.assertNotIn("细听这条严格截断的前 2.0 秒原生有声视频", calls[-1])
                self.assertFalse(ans_sil["audience_card"]["audio_observed"])
                self.assertIn("无音轨", ans_sil["audience_card"]["heard_0_2s"])

                # 8. Hero Pillar 1: Real server-side swapped PK (/personal/pk/stage -> /personal/pk/compare) + side-by-side 4+1 cards!
                pk_b_p = pathlib.Path(td) / "cand_b.mp4"
                subprocess.run([
                    "ffmpeg", "-y", "-v", "error", "-nostdin",
                    "-f", "lavfi", "-i", "color=c=0x883322:s=160x240:r=30:d=2.4",
                    "-c:v", "libx264", str(pk_b_p),
                ], check=True)
                st_sa, sa = post("/personal/pk/stage", sil_bytes, {"ext": "mp4", "account_scope": "pk_scope"})
                st_sb, sb = post("/personal/pk/stage", pk_b_p.read_bytes(), {"ext": "mp4", "account_scope": "pk_scope"})
                self.assertEqual(st_sa, 200)
                self.assertEqual(st_sb, 200)
                st_pkd, pk_dry = post("/personal/pk/compare", {
                    "account_scope": "pk_scope", "track": "talk", "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                })
                self.assertEqual(st_pkd, 200)
                self.assertTrue(pk_dry["dry_run"])
                self.assertEqual(pk_dry["outbound_calls"], 0)
                self.assertEqual(pk_dry["max_requests"], 2)

                pk_calls = []
                def fake_pk_post(url, payload, headers, **kwargs):
                    pk_calls.append(json.dumps(payload, ensure_ascii=False))
                    # Forward (call 1): A better (0.82); Reverse (call 2): B worse (0.20) -> swap agree A!
                    p_val = 0.82 if len(pk_calls) == 1 else 0.20
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "p_first_better": p_val,
                        "diff_reason": "A 画面首秒动作更清晰",
                        "first_card": {"seen_0_2s": "A画面", "felt_first_reaction": "清晰", "one_line_edit_tip": "保持"},
                        "second_card": {"seen_0_2s": "B画面", "felt_first_reaction": "平淡", "one_line_edit_tip": "提速"},
                    })}]}}]}

                with patch.object(mm_engine, "_http_post_json", fake_pk_post):
                    st_pkr, pk_res = post("/personal/pk/compare", {
                        "account_scope": "pk_scope", "track": "talk",
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "consent": "pk-two-clips", "preview_token": pk_dry["preview_token"],
                    })
                    self.assertEqual(st_pkr, 200)
                    self.assertEqual(pk_res["verdict"], "decided")
                    self.assertEqual(pk_res["winner"], "A")
                    self.assertTrue(pk_res["official_recommendation"])
                    self.assertEqual(pk_res["provenance"], "server_bidirectional_pk")
                    self.assertEqual(pk_res["outbound_calls"], 2)
                    self.assertIn("side_by_side_cards", pk_res)
                    self.assertEqual(len(pk_calls), 2)
                    # Idempotent replay -> 0 extra cloud calls!
                    st_pk2, pk_res2 = post("/personal/pk/compare", {
                        "account_scope": "pk_scope", "track": "talk",
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "consent": "pk-two-clips", "preview_token": pk_dry["preview_token"],
                    })
                    self.assertEqual(st_pk2, 200)
                    self.assertTrue(pk_res2["reused"])
                    self.assertEqual(pk_res2["outbound_calls"], 0)
                    self.assertEqual(len(pk_calls), 2)

                # 9. Hero Pillar 2 & Codex R100 P0-C: /personal/gepa/validate enforces server-locked >=25h gap,
                #    sign-consistency (opposite signs CANNOT both pass!), and strict sandbox non-promotion!
                base_ts = 1_700_000_000.0
                gepa_rows = [
                    {
                        "ts": base_ts + i * 100000.0,  # ~27.8h spacing (>25h!)
                        "y": 25.0 + (20.0 if i % 2 == 0 else 0.0),
                        "vec18": [0.5] * 18,
                        "extra": {"q_gepa_test": 0.9 if i % 2 == 0 else 0.1},
                    }
                    for i in range(16)
                ]
                # Too-small gap (<25h) MUST 400!
                bad_gap_rows = [dict(r, ts=base_ts + i * 3600.0) for i, r in enumerate(gepa_rows)]
                st_gbad, _ = post("/personal/gepa/validate", {
                    "account_scope": "gepa_scope", "track": "shop",
                    "rows": bad_gap_rows, "dev_end_idx": 10, "val_start_idx": 11,
                    "candidates": [{"key": "q_gepa_test", "instructions": "测试题", "expected_risk_sign": 1}],
                })
                self.assertEqual(st_gbad, 400)
                # Client trying to lower min_gap_hours=0 MUST 400!
                st_glow, _ = post("/personal/gepa/validate", {
                    "account_scope": "gepa_scope", "track": "shop", "min_gap_hours": 0,
                    "rows": bad_gap_rows, "dev_end_idx": 10, "val_start_idx": 11,
                    "candidates": [{"key": "q_gepa_test", "instructions": "测试题", "expected_risk_sign": 1}],
                })
                self.assertEqual(st_glow, 400)
                # Valid >=25h rows: opposite sign (-1) MUST be rejected while matching sign (+1) is sign_consistent,
                # AND client-submitted rows run strictly in sandbox_dry_run (NEVER promoted to formal profile)!
                st_gok, gok = post("/personal/gepa/validate", {
                    "account_scope": "gepa_scope", "track": "shop",
                    "rows": gepa_rows, "dev_end_idx": 10, "val_start_idx": 11,
                    "candidates": [
                        {"key": "q_gepa_test", "instructions": "正向测试题", "expected_risk_sign": 1},
                        {"key": "q_gepa_test", "instructions": "反向测试题", "expected_risk_sign": -1},
                    ],
                })
                self.assertEqual(st_gok, 200)
                self.assertEqual(gok["mode"], "sandbox_dry_run")
                self.assertFalse(gok["saved_to_formal_profile"])
                self.assertGreaterEqual(gok["validation"]["dev_val_gap_hours"], 25.0)
                rej_signs = [r["expected_risk_sign"] for r in gok["validation"]["rejected"]]
                self.assertIn(-1, rej_signs)
                _, prof = post("/personal/gepa/profile", {"account_scope": "gepa_scope", "track": "shop"})
                self.assertIsNone(prof["profile"])

                # 10. Codex R100 P0-B/P0-C/P1: Rules change after PK preview invalidates token (0 outbound!),
                #     reversed-order PK swaps winner & cards cleanly, and probability-only response marks missing_feedback!
                st_sa2, sa2 = post("/personal/pk/stage", sil_bytes, {"ext": "mp4", "account_scope": "r100_scope"})
                st_sb2, sb2 = post("/personal/pk/stage", pk_b_p.read_bytes(), {"ext": "mp4", "account_scope": "r100_scope"})
                self.assertEqual((st_sa2, st_sb2), (200, 200))
                st_p0, p0 = post("/personal/pk/compare", {
                    "account_scope": "r100_scope", "track": "shop", "bank_sha": "b1",
                    "stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"],
                })
                self.assertEqual(st_p0, 200)
                self.assertEqual(p0["gepa_criteria_count"], 0)
                # Server writes verified GEPA rule AFTER preview -> old preview_token MUST 409 with 0 outbound calls!
                loop_memory.save_gepa_profile(
                    track.DATA, account_scope="r100_scope", track="shop", bank_sha="b1",
                    validation_result={
                        "dev_val_gap_hours": 30.0, "val_count": 5, "base_18d_val_mae": 8.0,
                        "accepted": [{"key": "q1", "instructions": "RULE_NEW_VERIFIED", "expected_risk_sign": -1}],
                        "rejected": [],
                    },
                    verified_source="server_ledger_tickets",
                )
                r100_calls = []
                def _mock_prob_only(url, payload, headers, timeout=90.0):
                    r100_calls.append(payload)
                    p = 0.85 if len(r100_calls) % 2 == 1 else 0.15
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps({"p_first_better": p})}]}}]}
                with patch.object(mm_engine, "_http_post_json", side_effect=_mock_prob_only):
                    st_chg, chg = post("/personal/pk/compare", {
                        "account_scope": "r100_scope", "track": "shop", "bank_sha": "b1",
                        "stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"],
                        "consent": "pk-two-clips", "preview_token": p0["preview_token"],
                    })
                    self.assertEqual(st_chg, 409)
                    self.assertEqual(len(r100_calls), 0)
                    # Re-preview discloses new rule & succeeds; probability-only marks missing_feedback!
                    st_p1, p1 = post("/personal/pk/compare", {
                        "account_scope": "r100_scope", "track": "shop", "bank_sha": "b1",
                        "stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"],
                    })
                    self.assertEqual(st_p1, 200)
                    self.assertEqual(p1["gepa_criteria_preview"], ["RULE_NEW_VERIFIED"])
                    st_c1, c1 = post("/personal/pk/compare", {
                        "account_scope": "r100_scope", "track": "shop", "bank_sha": "b1",
                        "stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"],
                        "consent": "pk-two-clips", "preview_token": p1["preview_token"],
                    })
                    self.assertEqual(st_c1, 200)
                    self.assertEqual(c1["winner"], "A")
                    self.assertEqual(c1["side_by_side_cards"]["A"]["feedback_status"], "missing_feedback")
                    self.assertIn("本次没有生成观众反馈", c1["side_by_side_cards"]["A"]["missing_notice"])
                    # Reversed order (B, A) reuses sealed evidence cleanly with swapped winner='B' and 0 new calls!
                    st_pr, pr = post("/personal/pk/compare", {
                        "account_scope": "r100_scope", "track": "shop", "bank_sha": "b1",
                        "stage_a": sb2["stage_id"], "stage_b": sa2["stage_id"],
                    })
                    st_cr, cr = post("/personal/pk/compare", {
                        "account_scope": "r100_scope", "track": "shop", "bank_sha": "b1",
                        "stage_a": sb2["stage_id"], "stage_b": sa2["stage_id"],
                        "consent": "pk-two-clips", "preview_token": pr["preview_token"],
                    })
                    self.assertEqual((st_pr, st_cr), (200, 200))
                    self.assertTrue(cr["reused"])
                    self.assertEqual(cr["outbound_calls"], 0)
                    self.assertEqual(cr["winner"], "B")
                    self.assertEqual(len(r100_calls), 2)

                # 11. Codex R101 P0-1/P0-2/P1-1/P1-2: margin re-eval on replay, null vs '__DEFAULT_BANK__',
                #     135-char full rule sent without 120-char truncation, and pipe-delimiter GEPA scope isolation!
                loop_memory.save_gepa_profile(
                    track.DATA, account_scope="demo", track="shop", bank_sha="talk|scopeA",
                    validation_result={
                        "dev_val_gap_hours": 30.0, "val_count": 5, "base_18d_val_mae": 8.0,
                        "accepted": [{"key": "q_pipe", "instructions": "Z" * 120 + "ONLY_IF_VISIBLE", "expected_risk_sign": -1}],
                        "rejected": [],
                    },
                    verified_source="server_ledger_tickets",
                )
                _, pipe_other = post("/personal/gepa/profile", {"account_scope": "demo|shop", "track": "talk", "bank_sha": "scopeA"})
                self.assertIsNone(pipe_other["profile"])
                r101_prompts = []
                def _mock_r101(url, payload, headers, timeout=90.0):
                    r101_prompts.append(payload["contents"][0]["parts"][-1]["text"])
                    p = 0.56 if len(r101_prompts) % 2 == 1 else 0.44
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps({"p_first_better": p})}]}}]}
                with patch.object(mm_engine, "_http_post_json", side_effect=_mock_r101):
                    # Long cue (135 chars) must appear intact in preview & sent prompts, and replay under stricter margin 0.10 MUST abstain with 0 new calls!
                    st_lp, lp = post("/personal/pk/compare", {
                        "account_scope": "demo", "track": "shop", "bank_sha": "talk|scopeA",
                        "stage_a": sa2["stage_id"] if sa2["account_scope"] == "demo" else post("/personal/pk/stage", sil_bytes, {"ext": "mp4", "account_scope": "demo"})[1]["stage_id"],
                        "stage_b": post("/personal/pk/stage", pk_b_p.read_bytes(), {"ext": "mp4", "account_scope": "demo"})[1]["stage_id"],
                        "min_margin": 0.03,
                    })
                    # Stage clean pair under 'demo' for margin + null/literal bank test
                    _, da = post("/personal/pk/stage", sil_bytes, {"ext": "mp4", "account_scope": "demo"})
                    _, db = post("/personal/pk/stage", pk_b_p.read_bytes(), {"ext": "mp4", "account_scope": "demo"})
                    _, dp1 = post("/personal/pk/compare", {"account_scope": "demo", "track": "shop", "bank_sha": "talk|scopeA", "stage_a": da["stage_id"], "stage_b": db["stage_id"], "min_margin": 0.03})
                    self.assertEqual(dp1["gepa_criteria_preview"], ["Z" * 120 + "ONLY_IF_VISIBLE"])
                    _, dc1 = post("/personal/pk/compare", {"account_scope": "demo", "track": "shop", "bank_sha": "talk|scopeA", "stage_a": da["stage_id"], "stage_b": db["stage_id"], "min_margin": 0.03, "consent": "pk-two-clips", "preview_token": dp1["preview_token"]})
                    self.assertEqual(dc1["verdict"], "decided")
                    self.assertTrue(all(("Z" * 120 + "ONLY_IF_VISIBLE") in txt for txt in r101_prompts[-2:]))
                    calls_before_replay = len(r101_prompts)
                    _, dp2 = post("/personal/pk/compare", {"account_scope": "demo", "track": "shop", "bank_sha": "talk|scopeA", "stage_a": da["stage_id"], "stage_b": db["stage_id"], "min_margin": 0.10})
                    _, dc2 = post("/personal/pk/compare", {"account_scope": "demo", "track": "shop", "bank_sha": "talk|scopeA", "stage_a": da["stage_id"], "stage_b": db["stage_id"], "min_margin": 0.10, "consent": "pk-two-clips", "preview_token": dp2["preview_token"]})
                    self.assertEqual(dc2["verdict"], "too_close")
                    self.assertEqual(dc2["min_margin"], 0.10)
                    self.assertFalse(dc2["official_recommendation"])
                    self.assertEqual(len(r101_prompts), calls_before_replay)
                    # Null bank vs literal '__DEFAULT_BANK__' must NOT collide!
                    _, dn1 = post("/personal/pk/compare", {"account_scope": "demo", "track": "shop", "bank_sha": None, "stage_a": da["stage_id"], "stage_b": db["stage_id"]})
                    _, dc_null = post("/personal/pk/compare", {"account_scope": "demo", "track": "shop", "bank_sha": None, "stage_a": da["stage_id"], "stage_b": db["stage_id"], "consent": "pk-two-clips", "preview_token": dn1["preview_token"]})
                    _, dn2 = post("/personal/pk/compare", {"account_scope": "demo", "track": "shop", "bank_sha": "__DEFAULT_BANK__", "stage_a": da["stage_id"], "stage_b": db["stage_id"]})
                    _, dc_lit = post("/personal/pk/compare", {"account_scope": "demo", "track": "shop", "bank_sha": "__DEFAULT_BANK__", "stage_a": da["stage_id"], "stage_b": db["stage_id"], "consent": "pk-two-clips", "preview_token": dn2["preview_token"]})
                    self.assertNotEqual(dc_null["pk_id"], dc_lit["pk_id"])
                    self.assertEqual(dc_lit["bank_sha"], "__DEFAULT_BANK__")
                    self.assertEqual(dc_lit["outbound_calls"], 2)
                    self.assertFalse(dc_lit["reused"])
            finally:
                srv.shutdown()
                srv.server_close()
                track.DATA = old_data


if __name__ == "__main__":
    unittest.main()
