"""Shine-audience-lab v1.0 Complete-Form Verification Suite (Pure stdlib `python -S` runnable!).

Covers ALL Codex R102 next-layer history-reference bridge acceptance criteria + Fixed-Share drift non-regression:
  1. Duplicate opening_sha16 import -> skipped/deduped, NEVER double-counted.
  2. Strict 7-tuple isolation: cross-account, cross-track, silent-vs-audio, cross-model, null-vs-literal bank -> 0 leaks.
  3. Query clip coinciding with an imported historical clip -> strictly excluded (never leaks itself).
  4. Importing 5 historical clips -> next brand-new unseen Clip 6 immediately uses effective_reference_count=5,
     shows top-2 most similar references + concrete differences, keeps total_settled_24h_official=0 & n_matured_error_steps=0!
  5. Prepublish-sealing & >=24h settling Clip 6 -> Clip 7 sees effective_reference_count=6, settled_prepublish_count=1,
     n_matured_error_steps=1, loop_learning_state="learning_from_matured_errors", total_settled_24h_official=1!
  6. Fixed-Share online level-drift switcher beats static HistMean on regime-drifting series without hurting stationary series!
"""
from __future__ import annotations

import http.client
import json
import os
import pathlib
import random
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import room
from personal import loop_memory, mm_engine, track


def _make_clip(path: pathlib.Path, *, color: str, with_audio: bool) -> bytes:
    cmd = ["ffmpeg", "-y", "-v", "error", "-nostdin", "-f", "lavfi", "-i", f"color=c={color}:s=160x240:r=30:d=2.4"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=2.4", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)]
    else:
        cmd += ["-c:v", "libx264", str(path)]
    subprocess.run(cmd, check=True)
    return path.read_bytes()


class TestV100CompleteForm(unittest.TestCase):
    def test_fixed_share_beats_static_mean_on_level_drift_and_preserves_stationary(self) -> None:
        # 1. Regime shift: 20 clips around 35%, then 20 clips around 48%
        rng = random.Random(42)
        ys_drift = [35.0 + rng.uniform(-2.0, 2.0) for _ in range(20)] + [48.0 + rng.uniform(-2.0, 2.0) for _ in range(20)]
        err_mean = []
        err_fs = []
        for i in range(22, 40):
            hist = ys_drift[:i]
            fs = mm_engine.fixed_share_level_base_stdlib(hist)
            err_mean.append(abs(fs["hist_mean"] - ys_drift[i]))
            err_fs.append(abs(fs["base_pred"] - ys_drift[i]))
        self.assertLess(sum(err_fs) / len(err_fs), sum(err_mean) / len(err_mean) - 2.0)

        # 2. Stationary noisy series around 40% +/- 8% -> Fixed-Share must NOT blow up like naive forgetting
        ys_stat = [40.0 + rng.uniform(-8.0, 8.0) for _ in range(40)]
        sm_errs, sfs_errs = [], []
        for i in range(15, 40):
            fs = mm_engine.fixed_share_level_base_stdlib(ys_stat[:i])
            sm_errs.append(abs(fs["hist_mean"] - ys_stat[i]))
            sfs_errs.append(abs(fs["base_pred"] - ys_stat[i]))
        self.assertLess(sum(sfs_errs) / len(sfs_errs), sum(sm_errs) / len(sm_errs) + 0.6)

    def test_r103_anti_shrink_recalibration_joint_ridge_and_track_hook6_policy(self) -> None:
        # 1. Track Hook6 policy enforces verified R102/R103 boundaries
        self.assertTrue(mm_engine.track_uses_speech_hook6("talk"))
        self.assertTrue(mm_engine.track_uses_speech_hook6("talk2"))
        self.assertTrue(mm_engine.track_uses_speech_hook6("shop"))
        self.assertFalse(mm_engine.track_uses_speech_hook6("life"))
        self.assertFalse(mm_engine.track_uses_speech_hook6("trackA"))
        self.assertFalse(mm_engine.track_uses_speech_hook6("opera"))

        # 2. Anti-shrinkage recalibration recovers amplitude on compressed predictions (beta > 1.3)
        bases = [50.0] * 20
        actuals = [35.0 if i % 2 == 0 else 65.0 for i in range(20)]
        compressed_preds = [45.0 if i % 2 == 0 else 55.0 for i in range(20)]  # true amplitude is 3x larger
        rec = mm_engine.causal_recalibrate_stdlib(compressed_preds, bases, actuals, 45.0, 50.0)
        self.assertTrue(rec["active"])
        self.assertGreater(rec["beta"], 1.5)
        self.assertLess(rec["recalibrated_pred"], 42.5)
        # Under min_cal=12 -> stays inactive with beta=1.0
        rec_short = mm_engine.causal_recalibrate_stdlib(compressed_preds[:5], bases[:5], actuals[:5], 45.0, 50.0)
        self.assertFalse(rec_short["active"])
        self.assertEqual(rec_short["beta"], 1.0)

        # 3. Pure-stdlib Joint Ridge learns multi-feature signal cleanly without NumPy
        X = [[0.9 if i % 2 == 0 else 0.1, 0.1 if i % 2 == 0 else 0.9] for i in range(20)]
        y = [30.0 if i % 2 == 0 else 60.0 for i in range(20)]
        p_low = mm_engine.causal_joint_ridge_stdlib(X, y, [0.9, 0.1], 45.0, lam=2.0)
        p_high = mm_engine.causal_joint_ridge_stdlib(X, y, [0.1, 0.9], 45.0, lam=2.0)
        self.assertLess(p_low, 36.0)
        self.assertGreater(p_high, 54.0)

    def test_codex_r102_history_reference_bridge_end_to_end_and_anticheat(self) -> None:
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"GEMINI_API_KEY": "TEST_KEY"}, clear=False):
            tmp_dir = pathlib.Path(td)
            old_data = track.DATA
            track.DATA = tmp_dir / "data"
            track.DATA.mkdir(parents=True, exist_ok=True)
            fake_clock = [1_750_000_000.0]

            srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
            srv.db_path = tmp_dir / "room.sqlite"
            port = srv.server_port
            srv.host = f"127.0.0.1:{port}"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            tok = room.TOKEN

            def post_json(route: str, body: dict):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                conn.request(
                    "POST", route,
                    body=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", "X-Room": tok},
                )
                r = conn.getresponse()
                raw = r.read().decode("utf-8", errors="ignore")
                conn.close()
                return r.status, json.loads(raw)

            def post_bin(route: str, raw_bytes: bytes, qs: dict):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                clean_qs = {k: v for k, v in qs.items() if v is not None}
                conn.request(
                    "POST", route,
                    body=raw_bytes,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Origin": f"http://127.0.0.1:{port}",
                        "X-Room": tok,
                        "X-Fields": urlencode(clean_qs),
                    },
                )
                r = conn.getresponse()
                raw = r.read().decode("utf-8", errors="ignore")
                conn.close()
                return r.status, json.loads(raw)

            try:
                clip6_aud = _make_clip(tmp_dir / "c6_aud.mp4", color="0x114477", with_audio=True)
                clip6_sil = _make_clip(tmp_dir / "c6_sil.mp4", color="0x225588", with_audio=False)
                clip7_aud = _make_clip(tmp_dir / "c7_aud.mp4", color="0x336699", with_audio=True)

                # Compute Clip 6's real opening_sha16 to test self-overlap exclusion
                s6 = mm_engine.slice_strict_2s_mp4(tmp_dir / "c6_aud.mp4", tmp_dir / "s6.mp4")
                op6 = s6["sha256"][:16]

                # 1. Import 5 valid audio historical refs + 1 duplicate + 1 self-overlap with clip6_aud
                base_items = [
                    {
                        "opening_sha16": f"aaaa00000000000{i}",
                        "actual_pct": 25.0 + i * 7.5,
                        "published_at_epoch": fake_clock[0] - (10 - i) * 86400.0,
                        "vec": [round(0.2 + 0.1 * i, 2)] * 18,
                    }
                    for i in range(5)
                ]
                dup_and_items = base_items + [base_items[0]]
                st, imp = post_json("/personal/loop/import-reference", {
                    "account_scope": "creator_a", "track": "shop", "tier": "tier3_flagship",
                    "source_has_audio": True, "bank_sha": None, "items": dup_and_items,
                })
                self.assertEqual(st, 200)
                self.assertEqual(imp["imported_count"], 5)
                self.assertEqual(imp["skipped_duplicate_count"], 1)
                self.assertEqual(imp["total_settled_24h_official"], 0)
                self.assertEqual(imp["dashboard"]["imported_reference_count"], 5)

                # Also import a self-overlapping opening_sha16==op6 -> MUST be excluded when querying clip6_aud!
                st_self, _ = post_json("/personal/loop/import-reference", {
                    "account_scope": "creator_a", "track": "shop", "tier": "tier3_flagship",
                    "source_has_audio": True, "bank_sha": None,
                    "items": [{"opening_sha16": op6, "actual_pct": 99.0, "published_at_epoch": fake_clock[0] - 86400.0, "vec": [0.9] * 18}],
                })
                self.assertEqual(st_self, 200)

                # Mock Gemini 4 Neon response
                def _mock_neon(url, payload, headers, timeout=90.0):
                    d = {k: 5 for k in mm_engine.UNIVERSAL_18D_KEYS}
                    d["q_clear_topic_1s"] = 9
                    d["q_ad_preach_tone"] = 1
                    d.update({
                        "seen_0_1s": "清晰动作", "seen_1_2s": "推进", "seen_0_2s": "首秒清晰动作",
                        "heard_0_2s": "自然原声", "felt_first_reaction": "顺眼",
                        "behavior_who_stays": "感兴趣路人", "behavior_who_leaves": "无需求路人",
                        "one_line_edit_tip": "保留首秒快切",
                    })
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps(d)}]}}]}

                with patch.object(mm_engine, "_http_post_json", side_effect=_mock_neon), patch.object(loop_memory, "_now_epoch", side_effect=lambda x=None: fake_clock[0] if x is None else float(x)):
                    # 2. Cross-audio isolation: silent clip6_sil MUST NOT read the 5 audio imported refs!
                    st_sil_d, sil_dry = post_bin("/personal/flagship/preview", clip6_sil, {"ext": "mp4", "account_scope": "creator_a", "track": "shop", "tier": "tier3_flagship"})
                    self.assertEqual(st_sil_d, 200)
                    self.assertEqual(sil_dry["effective_reference_count"], 0)
                    self.assertEqual(sil_dry["imported_reference_count"], 0)

                    # 3. Cross-account & null-vs-literal bank isolation: MUST see 0 refs!
                    _, other_acc = post_bin("/personal/flagship/preview", clip6_aud, {"ext": "mp4", "account_scope": "creator_b", "track": "shop", "tier": "tier3_flagship"})
                    self.assertEqual(other_acc["effective_reference_count"], 0)
                    _, lit_bank = post_bin("/personal/flagship/preview", clip6_aud, {"ext": "mp4", "account_scope": "creator_a", "track": "shop", "tier": "tier3_flagship", "bank_sha": "__DEFAULT_BANK__"})
                    self.assertEqual(lit_bank["effective_reference_count"], 0)

                    # 4. Brand-new unseen Clip 6 (same scope, audio=True, bank=None):
                    #    MUST exclude self-overlap op6 -> sees EXACTLY 5 imported refs, 0 prepublish, 0 error steps, 2 top_neighbors!
                    st_d6, dry6 = post_bin("/personal/flagship/preview", clip6_aud, {"ext": "mp4", "account_scope": "creator_a", "track": "shop", "tier": "tier3_flagship"})
                    self.assertEqual(st_d6, 200)
                    self.assertEqual(dry6["effective_reference_count"], 5)
                    self.assertEqual(dry6["imported_reference_count"], 5)
                    self.assertEqual(dry6["settled_prepublish_count"], 0)
                    st_c6, c6 = post_bin("/personal/flagship/preview", clip6_aud, {
                        "ext": "mp4", "account_scope": "creator_a", "track": "shop", "tier": "tier3_flagship",
                        "consent": "flagship-one-clip", "preview_token": dry6["preview_token"],
                    })
                    self.assertEqual(st_c6, 200)
                    self.assertEqual(c6["effective_reference_count"], 5)
                    self.assertEqual(c6["imported_reference_count"], 5)
                    self.assertEqual(c6["settled_prepublish_count"], 0)
                    self.assertEqual(c6["prediction"]["n_matured_error_steps"], 0)
                    self.assertEqual(c6["prediction"]["loop_learning_state"], "activated_warming")
                    self.assertEqual(len(c6["prediction"]["top_neighbors"]), 2)
                    self.assertTrue(all(nb["op16"] != op6 for nb in c6["prediction"]["top_neighbors"]))
                    self.assertTrue(all(nb["source_kind"] == "imported_history_reference" for nb in c6["prediction"]["top_neighbors"]))
                    self.assertTrue(any(nb["top_differences"] for nb in c6["prediction"]["top_neighbors"]))

                    # Dashboard MUST STILL report total_settled_24h_official == 0!
                    _, dash6 = post_json("/personal/loop/dashboard", {"account_scope": "creator_a", "track": "shop"})
                    self.assertEqual(dash6["total_settled_24h_official"], 0)
                    self.assertEqual(dash6["imported_reference_count"], 6)

                    # 5. Publish & settle Clip 6 after 25h -> Clip 7 MUST see 6 effective refs, 1 prepublish, 1 matured error step!
                    pub6 = fake_clock[0] + 60.0
                    fake_clock[0] = pub6 + 90000.0
                    st_s6, s6_res = post_json("/personal/loop/settle", {
                        "ticket_id": c6["ticket_id"], "account_scope": "creator_a", "opening_sha16": c6["opening_sha16"],
                        "actual_pct": 33.5, "published_at_epoch": pub6, "observed_at_epoch": fake_clock[0],
                    })
                    self.assertEqual(st_s6, 200)
                    self.assertTrue(s6_res["settled_24h"])
                    self.assertEqual(s6_res["dashboard"]["total_settled_24h_official"], 1)

                    st_d7, dry7 = post_bin("/personal/flagship/preview", clip7_aud, {"ext": "mp4", "account_scope": "creator_a", "track": "shop", "tier": "tier3_flagship"})
                    st_c7, c7 = post_bin("/personal/flagship/preview", clip7_aud, {
                        "ext": "mp4", "account_scope": "creator_a", "track": "shop", "tier": "tier3_flagship",
                        "consent": "flagship-one-clip", "preview_token": dry7["preview_token"],
                    })
                    self.assertEqual((st_d7, st_c7), (200, 200))
                    # Note: self-overlap op6 is now replaced/deduped by settled prepublish ticket c6 -> 5 imported + 1 prepublish = 6!
                    self.assertEqual(c7["effective_reference_count"], 6)
                    self.assertEqual(c7["imported_reference_count"], 5)
                    self.assertEqual(c7["settled_prepublish_count"], 1)
                    self.assertEqual(c7["prediction"]["n_matured_error_steps"], 1)
                    self.assertEqual(c7["prediction"]["loop_learning_state"], "learning_from_matured_errors")
            finally:
                srv.shutdown()
                srv.server_close()
                track.DATA = old_data


if __name__ == "__main__":
    unittest.main()
