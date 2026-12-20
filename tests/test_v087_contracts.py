"""Unit tests for v0.8.7 contracts (pure stdlib + FFmpeg, zero network/API keys).

Covers:
  - evidence.py: round-40 evidence40.py contract + OVO-Bench/VideoHallucer 4-state
    anti-hallucination + 3-table SQLite persistence + read-only departed records +
    blank values kept as None (never rewritten to '没记住').
  - rank4.py: equal-probability tie splitting, quartet evaluation, LOO range, abstain
    margin, duplicate opening rejection.
  - curve.py: two-column separation (native 2s jump vs curve-estimated 2s jump),
    missing native NEVER overwritten by curve estimate, no sub-second interpolation.
  - calibration.py: River-style delayed-feedback progressive validation (only outcomes
    strictly entered before lock time are visible; late snapshot tagged separately).
  - room.py: /evidence GET/POST/DELETE auth, isolation, zero DB creation on GET.
"""
from __future__ import annotations

from dataclasses import replace
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/opening-2s/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import calibration as cal  # noqa: E402
import curve as curve_mod  # noqa: E402
import evidence as ev_mod  # noqa: E402
import rank4 as rank4_mod  # noqa: E402
import room  # noqa: E402


class EvidenceContracts(unittest.TestCase):
    def setUp(self):
        self.events = {
            "move": ev_mod.Event("rain", 600, 800, "visual", "伞正在右移", source="human_checked"),
            "heart": ev_mod.Event("rain", 1400, 1500, "visual", "猫之间有红心", source="human_checked"),
            "smile": ev_mod.Event("rain", 1600, 1700, "visual", "两只猫闭眼笑", source="human_checked"),
            "tone": ev_mod.Event("rain", 200, 400, "audio", "SYNTH_TONE", source="local_detector"),
            "other": ev_mod.Event("other", 100, 300, "visual", "OTHER_CLIP", source="local_detector"),
        }
        self.ctx = ev_mod.Context("rain", 800, 800, False, "swipe", frozenset(["move", "tone", "other"]))

    def test_supported_fact_and_null_human_reason(self):
        a = ev_mod.build(self.ctx, self.events, ["move"], ["heart", "smile"], reason="predictable")
        self.assertEqual(a["claim_mode"], "blind_prefix")
        self.assertEqual(a["later_evidence"][0][-1], "猫之间有红心")
        self.assertIsNone(a["observed_human_reason"])

    def test_evidence40_rejections(self):
        with self.assertRaises(ValueError):
            ev_mod.build(self.ctx, self.events, ["heart"], [])  # future
        with self.assertRaises(ValueError):
            ev_mod.build(self.ctx, self.events, ["unseen_caption"], [])  # fake caption
        with self.assertRaises(ValueError):
            ev_mod.build(self.ctx, self.events, ["move"], [], reason="刚刷过四条同类")  # fake bio
        with self.assertRaises(ValueError):
            ev_mod.build(self.ctx, self.events, ["move"], ["move"])  # same frame not strictly after
        with self.assertRaises(ValueError):
            ev_mod.build(replace(self.ctx, action="hesitate"), self.events, ["move"], ["heart"])  # hesitate cannot miss
        with self.assertRaises(ValueError):
            ev_mod.build(replace(self.ctx, action="stay"), self.events, ["move"], ["heart"])  # stay cannot miss
        with self.assertRaises(ValueError):
            ev_mod.build(replace(self.ctx, input_end=2000), self.events, ["move"], [])  # late input without retrospective flag
        with self.assertRaises(ValueError):
            ev_mod.build(replace(self.ctx, shown=frozenset()), self.events, ["move"], [])  # not sampled
        with self.assertRaises(ValueError):
            ev_mod.build(self.ctx, self.events, ["tone"], [])  # muted rejects audio
        with self.assertRaises(ValueError):
            ev_mod.build(self.ctx, self.events, ["other"], [])  # other clip

    def test_retrospective_explicitly_tagged(self):
        a = ev_mod.build(replace(self.ctx, input_end=2000), self.events, ["move"], ["heart"], allow_retrospective=True)
        self.assertEqual(a["claim_mode"], "retrospective_inference")
        self.assertFalse(a["physical_truncation"])

    def test_abstain_and_blank_kept_none(self):
        a = ev_mod.build(self.ctx, self.events, [], [], reason="unclear", feeling="   ")
        self.assertIsNone(a["hypothesized_exit_reason"])
        self.assertIsNone(a["hypothesized_affect"])
        self.assertEqual(a["visible_to_simulation"], [])

    def test_four_states_ovo_videohallucer(self):
        self.assertEqual(ev_mod.classify_evidence_state(self.events["heart"], 800, audible=True, clip="rain"), "before_appearance")
        self.assertEqual(ev_mod.classify_evidence_state(self.events["move"], 800, audible=False, clip="rain"), "already_appeared")
        self.assertEqual(ev_mod.classify_evidence_state(None, 800, audible=True, clip="rain"), "absent")
        self.assertEqual(ev_mod.classify_evidence_state(self.events["other"], 800, audible=True, clip="rain"), "absent")
        self.assertEqual(ev_mod.classify_evidence_state(self.events["tone"], 800, audible=False, clip="rain"), "audio_only")
        self.assertEqual(ev_mod.classify_evidence_state(self.events["tone"], 800, audible=True, clip="rain"), "already_appeared")
        # Move heart earlier (before cutoff) -> state flips to already_appeared
        early_heart = replace(self.events["heart"], start=400, end=500)
        self.assertEqual(ev_mod.classify_evidence_state(early_heart, 800, audible=False, clip="rain"), "already_appeared")

    def test_three_table_sqlite_and_readonly_departed(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        # Model cannot self-mark human_checked
        with self.assertRaises(ValueError):
            ev_mod.save_clip_record(con, series="s1", clip_opening="op1", verification_source="human_checked", from_model=True)
        cr = ev_mod.save_clip_record(
            con, series="s1", clip_opening="op1", creator_expectation_ms=1100, creator_expectation_text="看见让伞"
        )
        # Blank answers stay None, NEVER '没记住'
        mj = ev_mod.save_moment_judgment(
            con, clip_record_id=cr["id"], series="s1", viewer_kind="human_friend",
            condition={"silent": True}, cutoff_ms=820, action="swipe",
            recall_text="   ", feeling_text="", why_text=None,
            telemetry={"first_frame_ms": 42, "buffering_ms": 0, "hidden_interrupted": False},
        )
        self.assertIsNone(mj["recall_text"])
        self.assertIsNone(mj["feeling_text"])
        self.assertIsNone(mj["why_text"])
        # Departed record is strictly read-only
        with self.assertRaises(ValueError):
            ev_mod.update_moment_judgment(con, mj["id"], recall_text="tampered")
        # Hesitate cannot carry after_ids
        with self.assertRaises(ValueError):
            ev_mod.save_moment_judgment(
                con, clip_record_id=cr["id"], series="s1", viewer_kind="simulated_seat",
                condition={"silent": False}, cutoff_ms=1000, action="hesitate", after_ids=["heart"],
            )
        pc = ev_mod.save_post_check(
            con, clip_record_id=cr["id"], judgment_id=mj["id"], series="s1",
            check_kind="suggestion_verdict", verdict="retracted",
            claim_text="把动作提前到 0.5s", falsification_text="对方已说出遮雨意图",
            note="两位盲看者都已猜到", actual_2s_pct=None, curve_2s_pct=31.2,
        )
        self.assertIsNone(pc["actual_2s_pct"])
        self.assertEqual(pc["curve_2s_pct"], 31.2)
        self.assertEqual(len(ev_mod.list_experience_library(con, "s1")), 1)
        self.assertEqual(len(ev_mod.list_friend_judgments(con, "s1")), 1)


class Rank4Contracts(unittest.TestCase):
    def test_quartet_perfect_and_tie(self):
        perfect = rank4_mod.evaluate_quartets([(10, 10), (20, 20), (30, 30), (40, 40)])
        self.assertEqual(perfect["high_match"], 1.0)
        self.assertEqual(perfect["low_match"], 1.0)
        self.assertEqual(perfect["high_gap_pp"], 0.0)
        tied = rank4_mod.evaluate_quartets([(35, 10), (35, 20), (35, 30), (35, 40)])
        self.assertEqual(tied["high_match"], 0.25)
        self.assertEqual(tied["low_match"], 0.25)
        self.assertEqual(tied["high_tie"], 1.0)
        loo = rank4_mod.leave_one_out_quartets([(10, 10), (20, 20), (30, 30), (40, 40), (50, 50)])
        self.assertEqual(loo["high_match_range"], [1.0, 1.0])

    def test_rank_candidates_abstain_and_dedup(self):
        res = rank4_mod.rank_candidates([
            {"id": "a", "pred_pct": 38.0, "opening": "o1"},
            {"id": "b", "pred_pct": 37.8, "opening": "o2"},
            {"id": "c", "pred_pct": 33.0, "opening": "o3"},
            {"id": "d", "pred_pct": 31.0, "opening": "o4"},
        ], margin_pp=0.5)
        self.assertTrue(res["abstain_high"])
        self.assertEqual(res["abstain_high_reason"], "below_margin")
        self.assertIsNone(res["inspect_first"])
        self.assertFalse(res["abstain_low"])
        self.assertEqual(res["lowest_risk_pick"], "d")
        with self.assertRaises(ValueError):
            rank4_mod.rank_candidates([
                {"id": "a", "pred_pct": 38.0, "opening": "dup"},
                {"id": "b", "pred_pct": 37.0, "opening": "dup"},
                {"id": "c", "pred_pct": 33.0, "opening": "o3"},
                {"id": "d", "pred_pct": 31.0, "opening": "o4"},
            ])


class CurveTwoColumnContracts(unittest.TestCase):
    def test_curve_only_never_overwrites_native(self):
        csv_data = "时间,留存率,同类作品\n00:00,100%,100%\n00:01,80%,82%\n00:02,68%,71%\n00:03,60%,65%\n".encode("utf8")
        res = curve_mod.analyze_curve_bytes(csv_data, "csv")
        self.assertIsNone(res["native_jump_2s_pct"])
        self.assertIsNone(res["summary_metrics"].get("jump_2s_pct"))
        self.assertEqual(res["curve_estimated_jump_2s_pct"], 32.0)
        self.assertEqual(res["jump_2s_source_status"], "curve_only_no_native")
        self.assertFalse(res["can_settle_native"])

    def test_no_interpolation_when_2s_point_missing(self):
        csv_data = "时间,留存率\n00:00,100%\n00:01,80%\n00:03,60%\n".encode("utf8")
        res = curve_mod.analyze_curve_bytes(csv_data, "csv")
        self.assertIsNone(res["curve_estimated_jump_2s_pct"])
        self.assertEqual(res["jump_2s_source_status"], "neither")


class ProgressiveValidationContracts(unittest.TestCase):
    def test_delayed_feedback_respects_arrival_time(self):
        # Clip 2 is locked BEFORE Clip 1's label arrives -> Clip 2 sees n_available=0!
        recs = [
            {"id": "c1", "locked_at": "2026-01-01T10:00:00+00:00", "entered_at": "2026-01-02T10:05:00+00:00", "raw_pred": 35.0, "actual": 45.0},
            {"id": "c2", "locked_at": "2026-01-01T12:00:00+00:00", "entered_at": "2026-01-02T12:05:00+00:00", "raw_pred": 35.0, "actual": 46.0},
            {"id": "c3", "locked_at": "2026-01-03T10:00:00+00:00", "entered_at": None, "raw_pred": 35.0, "actual": None},
        ]
        rep = cal.progressive_validation_replay(recs, late_snapshot_simulated=False)
        by_id = {r["id"]: r for r in rep["rows"]}
        self.assertEqual(by_id["c1"]["n_available_at_lock"], 0)
        self.assertEqual(by_id["c2"]["n_available_at_lock"], 0)
        self.assertEqual(by_id["c3"]["n_available_at_lock"], 2)
        self.assertIsNone(by_id["c3"]["err_zero_shot_pp"])
        self.assertEqual(rep["evaluation_mode"], "strict_delayed_arrival")
        rep_sim = cal.progressive_validation_replay(recs, late_snapshot_simulated=True)
        self.assertEqual(rep_sim["evaluation_mode"], "late_snapshot_simulated")


class RoomEvidenceEndpointContracts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.server = room.HTTPServer(("127.0.0.1", 0), room.Room)
        self.server.db_path = Path(temp.name) / "ev.sqlite"
        self.server.host = "127.0.0.1:" + str(self.server.server_port)
        self.addCleanup(self.server.server_close)
        th = threading.Thread(target=self.server.serve_forever, daemon=True)
        th.start()
        self.addCleanup(th.join, 5)
        self.addCleanup(self.server.shutdown)

    def _req(self, method, path, body=b"", *, token=None, origin=None, ct=None):
        conn = HTTPConnection(self.server.host, timeout=15)
        try:
            hdrs = {"X-Room": room.TOKEN if token is None else token}
            if method in ("POST", "DELETE"):
                hdrs["Origin"] = origin or ("http://" + self.server.host)
            if ct:
                hdrs["Content-Type"] = ct
            conn.request(method, path, body, hdrs)
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def test_auth_and_roundtrip(self):
        self.assertEqual(self._req("GET", "/evidence?series=s1", token="bad")[0], 403)
        self.assertEqual(self._req("POST", "/evidence", b"{}", origin="https://evil.test", ct="application/json")[0], 403)
        code, raw = self._req("GET", "/evidence?series=s1")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["friends"], [])
        self.assertFalse(self.server.db_path.exists())

        payload = json.dumps({
            "series": "s1", "kind": "friend_session", "clip_opening": "opA",
            "silent": True, "cutoff_ms": 910, "action": "swipe",
            "recall_text": "", "feeling_text": None, "why_text": "有点慢",
            "telemetry": {"first_frame_ms": 30, "buffering_ms": 0},
        }).encode("utf8")
        code, raw = self._req("POST", "/evidence", payload, ct="application/json")
        self.assertEqual(code, 200, raw)
        d = json.loads(raw)
        self.assertIsNone(d["judgment"]["recall_text"])
        self.assertEqual(len(d["friends"]), 1)

        code, raw = self._req("DELETE", "/evidence?series=s1&kind=friends")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["friends"], [])

        cr_code, cr_raw = self._req("POST", "/evidence", json.dumps({
            "series": "s1", "kind": "clip_record", "clip_opening": "opA_full_001",
        }).encode("utf8"), ct="application/json")
        self.assertEqual(cr_code, 200, cr_raw)
        cr_id = json.loads(cr_raw)["record"]["id"]

        pc_payload = json.dumps({
            "series": "s1", "kind": "post_check", "clip_record_id": cr_id,
            "check_kind": "suggestion_verdict", "verdict": "trialed",
            "claim_text": "先保留 0.80s 节奏，不提前合伞",
            "falsification_text": "若 3 位静音盲看均在 0.80s 前称看不懂，则撤回",
            "actual_2s_pct": 29.4, "curve_2s_pct": 27.8,
        }).encode("utf8")
        code, raw = self._req("POST", "/evidence", pc_payload, ct="application/json")
        self.assertEqual(code, 200, raw)
        exp = json.loads(raw)["experience"]
        self.assertEqual(len(exp), 1)
        self.assertEqual(exp[0]["verdict"], "trialed")
        self.assertAlmostEqual(exp[0]["actual_2s_pct"], 29.4)
        self.assertAlmostEqual(exp[0]["curve_2s_pct"], 27.8)

        # v0.8.7.1 P0-1: Reject cross-series, orphan, and placeholder 'local' writes with 400
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "other", "kind": "friend_session", "clip_record_id": cr_id, "action": "swipe", "cutoff_ms": 500,
        }).encode("utf8"), ct="application/json")[0], 400)
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "other", "kind": "post_check", "clip_record_id": cr_id, "verdict": "kept",
        }).encode("utf8"), ct="application/json")[0], 400)
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "s1", "kind": "post_check", "clip_record_id": "not-a-record", "verdict": "kept",
        }).encode("utf8"), ct="application/json")[0], 400)
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "s1", "kind": "post_check", "clip_record_id": "local", "verdict": "kept",
        }).encode("utf8"), ct="application/json")[0], 400)
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "s1", "kind": "friend_session", "clip_record_id": "not-a-record", "action": "swipe", "cutoff_ms": 500,
        }).encode("utf8"), ct="application/json")[0], 400)
        other_ev = json.loads(self._req("GET", "/evidence?series=other")[1])
        self.assertEqual(other_ev["friends"], [])
        self.assertEqual(other_ev["experience"], [])

    def test_v088_r49_same_series_wrong_clip_rejected(self):
        import opening as op_mod

        op_a = "a" * 64
        op_b = "b" * 64
        # Create two distinct clip_records in the SAME series
        c1, r1 = self._req("POST", "/evidence", json.dumps({"series": "same", "kind": "clip_record", "clip_opening": op_a}).encode(), ct="application/json")
        c2, r2 = self._req("POST", "/evidence", json.dumps({"series": "same", "kind": "clip_record", "clip_opening": op_b}).encode(), ct="application/json")
        self.assertEqual((c1, c2), (200, 200))
        cr_a = json.loads(r1)["record"]["id"]
        cr_b = json.loads(r2)["record"]["id"]

        # Seed a prediction ticket for clip A in the SAME series
        con = sqlite3.connect(str(self.server.db_path))
        try:
            con.execute("CREATE TABLE IF NOT EXISTS log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
            card_a = "card_same_a"
            con.execute("INSERT INTO log VALUES (?,?,?)", (
                card_a, "prediction", json.dumps({"kind": "prediction", "series": "same", "opening": op_a, "model": op_mod.MODEL}),
            ))
            con.commit()
        finally:
            con.close()

        # Matching clip A -> 200
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "same", "kind": "post_check", "clip_record_id": cr_a, "clip_opening": op_a, "card": card_a, "verdict": "kept",
        }).encode(), ct="application/json")[0], 200)
        # Same-series wrong-clip: card A attached to clip B -> 400
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "same", "kind": "post_check", "clip_record_id": cr_b, "card": card_a, "verdict": "kept",
        }).encode(), ct="application/json")[0], 400)
        # Same-series mismatched clip_opening on post_check -> 400
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "same", "kind": "post_check", "clip_record_id": cr_b, "clip_opening": op_a, "verdict": "kept",
        }).encode(), ct="application/json")[0], 400)
        # Same-series mismatched clip_opening on friend_session -> 400
        self.assertEqual(self._req("POST", "/evidence", json.dumps({
            "series": "same", "kind": "friend_session", "clip_record_id": cr_b, "clip_opening": op_a, "action": "swipe", "cutoff_ms": 500,
        }).encode(), ct="application/json")[0], 400)
        # Verify no extra row leaked
        ev_same = json.loads(self._req("GET", "/evidence?series=same")[1])
        self.assertEqual(len(ev_same["experience"]), 1)
        self.assertEqual(len(ev_same["friends"]), 0)

    def test_v088_room_html_single_script_tag(self):
        html = (ROOT / "room.html").read_text(encoding="utf8")
        self.assertEqual(html.count("<script>"), 1)
        self.assertIn('id="personalLink"', html)

    def test_get_evidence_readonly_on_existing_legacy_db(self):
        import sqlite3
        con = sqlite3.connect(str(self.server.db_path))
        try:
            con.execute("CREATE TABLE log(id TEXT PRIMARY KEY)")
            con.commit()
        finally:
            con.close()
        code, raw = self._req("GET", "/evidence?series=s1")
        self.assertEqual(code, 200, raw)
        self.assertEqual(json.loads(raw), {"series": "s1", "experience": [], "friends": []})
        con = sqlite3.connect(f"{self.server.db_path.as_uri()}?mode=ro", uri=True)
        try:
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        finally:
            con.close()
        self.assertEqual(tbls, {"log"})

    def test_rank4_http_route_readonly(self):
        self.assertEqual(self._req("POST", "/rank-4", b"[]", token="bad", ct="application/json")[0], 403)
        self.assertEqual(self._req("POST", "/rank-4", b"[]", origin="https://evil.test", ct="application/json")[0], 403)
        body = json.dumps({
            "candidates": [
                {"id": "c1", "pred_pct": 39.2, "opening": "op1"},
                {"id": "c2", "pred_pct": 36.0, "opening": "op2"},
                {"id": "c3", "pred_pct": 33.1, "opening": "op3"},
                {"id": "c4", "pred_pct": 31.4, "opening": "op4"},
            ],
            "margin_pp": 0.5,
        }).encode("utf8")
        code, raw = self._req("POST", "/rank-4", body, ct="application/json")
        self.assertEqual(code, 200, raw)
        d = json.loads(raw)
        self.assertFalse(d["abstain_high"])
        self.assertEqual(d["inspect_first"], "c1")
        self.assertFalse(self.server.db_path.exists())

        dup = json.dumps([
            {"id": "c1", "pred_pct": 39.0, "opening": "same"},
            {"id": "c2", "pred_pct": 36.0, "opening": "same"},
            {"id": "c3", "pred_pct": 33.0, "opening": "op3"},
            {"id": "c4", "pred_pct": 31.0, "opening": "op4"},
        ]).encode("utf8")
        self.assertEqual(self._req("POST", "/rank-4", dup, ct="application/json")[0], 400)
        self.assertEqual(self._req("POST", "/rank-4", b'[{"id":"a","pred_pct":35}]', ct="application/json")[0], 400)


class TestV087VfrAndCliContracts(unittest.TestCase):
    def test_vfr_near_2s_frame_not_rounded_up(self):
        import shutil
        import subprocess
        import semantic as sem_mod

        ff = shutil.which("ffmpeg")
        if not ff:
            self.skipTest("ffmpeg unavailable")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "vfr_1998.mp4"
            # Construct continuous VFR 50fps-like stream (matching real phone HEVC VFR): frame 63 is 1.667ms short,
            # so N=100 lands strictly at PTS=1.998333s (< 2.000s) and N=101 at 2.018333s (must be dropped).
            # Previously libx264 rounded 1.998333s up to 2.000000s under default 1/50 timebase.
            subprocess.run(
                [
                    ff, "-nostdin", "-hide_banner", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=0x336699:s=160x90:r=50:d=2.2",
                    "-vf", "setpts='if(lte(N,63),N*0.020/TB,(N*0.020-0.001667)/TB)'",
                    "-fps_mode", "passthrough", "-enc_time_base", "1/1000000", "-video_track_timescale", "1000000",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    str(p),
                ],
                check=True, timeout=30,
            )
            out_dir = Path(td) / "bundle"
            b = sem_mod.extract_semantic_bundle(
                p, out_dir, provider="gemini", model_id="gemini-decision-1",
                protocol="two_window", seat_scale_mode="natural_freq",
            )
            self.assertEqual(len(b["frames"]), 6)
            self.assertTrue(all(0.0 <= t < 2.0 for t in b["frame_actual_pts_s"]))
            anc = sem_mod.extract_anchor_frames(p)
            self.assertEqual(len(anc["frames_b64"]), 3)
            self.assertTrue(all(0.0 <= t < 2.0 for t in anc["timestamps_s"]))

    def test_semantic_blank_fields_stay_none(self):
        import semantic as sem_mod

        w1_doc = {
            "seats": [
                {"id": sid, "choice_s1": "stay", "moment_s1": None, "n_leave_s1": 20, "saw_s1": "   ", "feeling_s1": ""}
                for sid in sem_mod.SEAT_IDS_5
            ]
        }
        w1 = sem_mod.parse_w1_response(json.dumps(w1_doc), sem_mod.SEAT_IDS_5, can_hear=True)
        self.assertIsNone(w1[sem_mod.SEAT_IDS_5[0]]["saw_s1"])
        self.assertIsNone(w1[sem_mod.SEAT_IDS_5[0]]["feeling_s1"])

        sp_doc = {
            "recognized_known_work": False,
            "confidence": "low",
            "atomic_signals": {k: 1 for k in (*sem_mod.ATOMIC_HOOK_KEYS, *sem_mod.ATOMIC_RISK_KEYS)},
            "viewer_gut": {"impulse": "hesitate"},
            "viewer_seats": [
                {"id": sid, "role": "r", "choice_s1": "stay", "choice_s2": "stay", "action": "stay",
                 "moment_s": None, "saw_or_heard": "", "feeling": "   ", "p_leave_s1": 30, "p_leave_s2_given_s1": 15}
                for sid in sem_mod.SEAT_IDS_5
            ],
            "grounded_observation": {"seen_fact": "x", "heard_fact": ""},
            "edit_diagnosis": {"decision": "keep", "focus_second_s": None, "viewer_evidence": "ok", "minimum_edit": "none"},
        }
        parsed = sem_mod.parse_semantic_response(
            json.dumps(sp_doc), False, "m", "v", provider="doubao", can_hear_audio=False, expected_scale_mode="direct_prob"
        )
        self.assertIsNone(parsed["viewer_seats"][0]["saw_or_heard"])
        self.assertIsNone(parsed["viewer_seats"][0]["feeling"])

        w2_doc = dict(sp_doc)
        w2_doc["seats_s2"] = [
            {"id": sid, "choice_s2": "stay", "moment_s2": None, "n_leave_s2_add": 5, "saw_s2": "", "feeling_s2": ""}
            for sid in sem_mod.SEAT_IDS_5
        ]
        merged = sem_mod.parse_w2_and_merge(
            json.dumps(w2_doc), w1, has_audible=False, can_hear_audio=False,
            model_id="m", model_version="v", provider="doubao", preset="target_pool", perception=None,
        )
        self.assertIsNone(merged["viewer_seats"][0]["saw_or_heard"])
        self.assertIsNone(merged["viewer_seats"][0]["feeling"])

    def test_opening_rank4_cli(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "cands.json"
            inp.write_text(json.dumps([
                {"id": "c1", "pred_pct": 25.0, "actual_pct": 24.0, "opening": "o1"},
                {"id": "c2", "pred_pct": 31.0, "actual_pct": 30.0, "opening": "o2"},
                {"id": "c3", "pred_pct": 36.0, "actual_pct": 35.0, "opening": "o3"},
                {"id": "c4", "pred_pct": 45.0, "actual_pct": 46.0, "opening": "o4"},
            ]), encoding="utf8")
            script = Path(__file__).resolve().parents[1] / "skills" / "opening-2s" / "scripts" / "opening.py"
            db_p = Path(td) / "should_not_exist.sqlite"
            out = subprocess.check_output(
                [sys.executable, "-B", "-X", "utf8", "-S", str(script), "--db", str(db_p), "rank-4", str(inp), "--evaluate"],
                text=True, encoding="utf8",
            )
            res = json.loads(out)
            self.assertEqual(res["inspect_first"], "c4")
            self.assertEqual(res["quartet_eval"]["high_match"], 1.0)
            self.assertFalse(db_p.exists())

    def test_cut_overload_spike_vs_handheld(self):
        import perception as p_mod

        # Steady handheld motion (all deltas ~20-26, median=24): previously flagged as cut_overload=True
        # under fixed threshold 16.0; under v0.8.7 C1 spike rule (max(30, 2.5*med)=60), must be False.
        handheld_frames = []
        base = bytes([100] * p_mod.FRAME_BYTES)
        handheld_frames.append(base)
        val = 100
        for i in range(15):
            val = val + 24 if i % 2 == 0 else val - 24
            handheld_frames.append(bytes([val] * p_mod.FRAME_BYTES))
        vis_h = p_mod._analyze_visual(handheld_frames)
        self.assertFalse(vis_h["cut_overload"], vis_h)

        # True 4 hard cuts on a calm baseline (median ~1, threshold=30, 4 spikes of 80): must be True.
        cut_frames = []
        cur = 40
        for i in range(16):
            if i in (2, 6, 10, 14):
                cur = 200 if cur == 40 else 40
            cut_frames.append(bytes([cur] * p_mod.FRAME_BYTES))
        vis_c = p_mod._analyze_visual(cut_frames)
        self.assertTrue(vis_c["cut_overload"], vis_c)
        self.assertGreaterEqual(vis_c["hard_cut_spikes_2s"], 4)

    def test_room_html_record_verdict_kinds_valid(self):
        import re
        html = (Path(__file__).resolve().parents[1] / "room.html").read_text(encoding="utf8")
        allowed = {"suggestion_verdict", "experience_lesson", "early_clue", "retraction", "curve_note"}
        found = re.findall(r"recordVerdict\([^,]+,\s*'([^']+)'", html)
        self.assertTrue(found, "Expected recordVerdict calls in room.html")
        for kind in found:
            self.assertIn(kind, allowed, f"Invalid check_kind in room.html: {kind!r}")

    def test_compare_tab_present_and_no_forbidden_claims(self):
        import verify_offline as vo
        html = (Path(__file__).resolve().parents[1] / "room.html").read_text(encoding="utf8")
        for marker in ("tabCompare", "compareWorkspace", "cmpRunLocalBtn", "cmpRunAbbaBtn", "cmpRunR4Btn", "cmpSwapBtn"):
            self.assertIn(marker, html)
        cmp_start = html.index('id="compareWorkspace"')
        cmp_end = html.index('id="semDetails"', cmp_start)
        cmp_block = html[cmp_start:cmp_end]
        for bad in vo.FORBIDDEN_CLAIMS:
            self.assertNotIn(bad, cmp_block, f"Forbidden claim {bad!r} leaked into compareWorkspace")

    def test_primary_button_hover_preserves_background(self):
        html = (Path(__file__).resolve().parents[1] / "room.html").read_text(encoding="utf8")
        self.assertIn("button.primary:not(:disabled):hover{background:linear-gradient(", html)
        self.assertIn("const shortId=cid.length>16?('票 '+cid.slice(0,10)):cid;", html)

    def test_v0871_r43_p0_and_p1_regressions(self):
        import shutil
        import subprocess
        from unittest.mock import patch
        import semantic as sem_mod

        # P1: rank4 rejects prefix-vs-full opening fingerprint duplicates
        with self.assertRaises(ValueError):
            rank4_mod.rank_candidates([
                {"id": "a", "pred_pct": 33.0, "opening": "a" * 12},
                {"id": "b", "pred_pct": 36.0, "opening": "b" * 12},
                {"id": "c", "pred_pct": 46.0, "opening": "c" * 12},
                {"id": "d", "pred_pct": 39.0, "opening": "a" * 64},
            ])

        # P1: curve CSV decimal [0,1] auto-scaling & '2秒跳出率' column not mistaken for time
        dec_csv = "时间,留存\n00:00,1.00\n00:01,0.86\n00:02,0.75\n00:03,0.64\n".encode("utf8")
        rd = curve_mod.analyze_curve_bytes(dec_csv, "csv")
        self.assertEqual(rd["curve_estimated_jump_2s_pct"], 25.0)
        col_csv = "2秒跳出率,时间,留存\n25%,00:00,100%\n25%,00:01,86%\n25%,00:02,75%\n".encode("utf8")
        rc = curve_mod.analyze_curve_bytes(col_csv, "csv")
        self.assertEqual(rc["native_jump_2s_pct"], 25.0)
        self.assertEqual(rc["curve_estimated_jump_2s_pct"], 25.0)

        # P1: progressive_validation_replay rejects self-inclusion, inverted timestamps & mixed clocks
        rep_self = cal.progressive_validation_replay([
            {"id": "x", "locked_at": 2, "entered_at": 1, "raw_pred": 35, "actual": 51},
        ])
        self.assertEqual(rep_self["rows"][0]["n_available_at_lock"], 0)
        self.assertEqual(rep_self["evaluation_mode"], "invalid_inverted_timestamps")
        rep_mix = cal.progressive_validation_replay([
            {"id": "x", "locked_at": "2026-12-01T17:00:00+08:00", "entered_at": None, "raw_pred": 35, "actual": None},
            {"id": "f", "locked_at": "2026-12-09T17:00:00+08:00", "entered_at": 1800000000, "raw_pred": 35, "actual": 51},
        ])
        self.assertEqual(rep_mix["rows"][0]["n_available_at_lock"], 0)
        self.assertEqual(rep_mix["evaluation_mode"], "invalid_mixed_clocks")

        # P0-2: compare_openings_ab_ba blocks identical & pure gain with 0 API calls, allows distinct note
        ff = shutil.which("ffmpeg")
        if ff:
            with tempfile.TemporaryDirectory() as td:
                d = Path(td)
                def _mk(name, freq, vol):
                    p = d / name
                    subprocess.run([
                        ff, "-v", "error", "-nostdin",
                        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=2.5",
                        "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=2.5",
                        "-af", f"volume={vol}", "-c:v", "ffv1", "-c:a", "pcm_s16le", str(p),
                    ], check=True, timeout=30)
                    return p
                a = _mk("a.mkv", 440, 1.0)
                b = _mk("b.mkv", 440, 0.25)
                c = _mk("c.mkv", 880, 0.25)
                self.assertEqual(curve_mod.compare_cuts(a, b)["status"], "volume_only_blocked")
                self.assertEqual(curve_mod.compare_cuts(a, c)["status"], "audio_changed")
                calls = []
                def _stub(*args, **kwargs):
                    calls.append(1)
                    return {"ab_safer_opening": 0.3 if len(calls) == 1 else 1.7}
                with patch.object(sem_mod, "_resolve_api_key", return_value="offline"), \
                     patch.object(sem_mod, "_call_gemini_decision_raw", side_effect=_stub):
                    r_same = sem_mod.compare_openings_ab_ba(a, a, allow_external_api=True)
                    r_gain = sem_mod.compare_openings_ab_ba(a, b, allow_external_api=True)
                    r_note = sem_mod.compare_openings_ab_ba(a, c, allow_external_api=True)
                self.assertEqual(r_same["api_calls_count"], 0)
                self.assertEqual(r_same["winner"], "abstain")
                self.assertEqual(r_gain["api_calls_count"], 0)
                self.assertEqual(r_gain["winner"], "abstain")
                self.assertEqual(r_note["api_calls_count"], 2)
                self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
