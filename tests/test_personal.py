"""Local-only checks for the optional personal/ talking-head track. All fixtures are artificial."""
from __future__ import annotations

import array
import csv
import hashlib
from http.client import HTTPConnection
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "skills/opening-2s/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from personal import batch as b  # noqa: E402
from personal import media49 as m  # noqa: E402
from personal import track as t  # noqa: E402
import room  # noqa: E402
import verify_offline as vo  # noqa: E402

HAS_NUMPY = bool(importlib.util.find_spec("numpy"))
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _pcm_rms(raw: bytes, s0: float, s1: float, sr: int = 16000) -> float:
    arr = array.array("h", raw)
    if sys.byteorder != "little":
        arr.byteswap()
    lo = max(0, int(round(s0 * sr)))
    hi = min(len(arr), int(round(s1 * sr)))
    seg = arr[lo:hi]
    if not seg:
        return 0.0
    return math.sqrt(sum(v * v for v in seg) / len(seg)) / 32768.0


def _unit_vec(seed_idx: int) -> list[float]:
    vals = [math.sin((seed_idx + 1) * (j + 1) * 0.013) + 0.2 * math.cos(j * 0.07 + seed_idx) for j in range(1024)]
    norm = math.sqrt(sum(v * v for v in vals))
    return [v / norm for v in vals]


def _make_tone_mkv(path: Path, freq: int = 440, color: str = "gray", *, amp: float = 0.6, delay_s: float = 0.0, aexpr: str | None = None, vf: str | None = None) -> Path:
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color={color}:size=160x90:rate=25:duration=2.6"]
    if delay_s > 0:
        cmd += ["-itsoffset", f"{delay_s:.3f}"]
    src_a = aexpr if aexpr is not None else f"sine=frequency={freq}:sample_rate=48000:duration=2.6"
    cmd += ["-f", "lavfi", "-i", src_a, "-af", f"volume={amp}"]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c:v", "ffv1", "-c:a", "pcm_s16le", str(path)]
    subprocess.run(cmd, check=True, timeout=45)
    return path


class Personal(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(src=f"{i:064x}", op=f"{i + 10:064x}", vis=f"{i + 20:016x}", y=12.0 + i * 3.0, a=-20.0 + i, x=2.0 * i + 5.0) for i in range(8)]
        self.q_zero = dict.fromkeys(t.RULES["signs_q9"], 1.0)
        self.rows_full = [dict(r, e=_unit_vec(i), q=dict(self.q_zero, t2_r1_muffled_or_no_speech=float(i % 3))) for i, r in enumerate(self.rows)]

    def test_other_rows_only(self):
        orig = t.replay(self.rows, "M4e", "loo")
        self.rows[3]["y"] = 95
        self.assertEqual(orig["rows"][3]["pred"], t.replay(self.rows, "M4e", "loo")["rows"][3]["pred"])

    def test_replay_defaults_to_past_with_contemporaneous_baselines(self):
        rep = t.replay(self.rows, "M4e", window="24-25h 自然流")
        self.assertEqual(rep["kind"], "past")
        self.assertEqual(rep["n"], 3)  # indices 6, 7, 8
        self.assertEqual(rep["ref_n_range"], [5, 7])
        self.assertEqual(rep["window"], "24-25h 自然流")
        self.assertIn("recent5_mae", rep)
        self.assertIn("m4e_mae", rep)
        self.assertAlmostEqual(rep["mae"], rep["m4e_mae"], places=9)
        self.assertEqual(rep["tie_vs_m4e"], 3)

    def test_future_does_not_move_earlier(self):
        before = t.replay(self.rows, "M4e", "past")
        self.rows[-1]["a"] = -88
        self.rows[-1]["y"] = 97
        self.assertEqual(before["rows"][:-1], t.replay(self.rows, "M4e", "past")["rows"][:-1])

    def test_no_truth_in_query(self):
        with self.assertRaises(ValueError):
            t.score(self.rows[:6], self.rows[6], "M4e")

    def test_duplicate(self):
        self.rows[-1]["vis"] = self.rows[0]["vis"]
        with self.assertRaises(ValueError):
            t.validate(self.rows)

    def test_full_integrity(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "bank.json"
            t.write_once(f, dict(recipe=t.RECIPE, rows=self.rows))
            with self.assertRaises(FileExistsError):
                t.write_once(f, {})
            x = json.loads(f.read_bytes())
            x["payload"]["rows"][0]["x"] = 55
            f.write_text(json.dumps(x), encoding="utf8")
            with self.assertRaises(ValueError):
                t.load(f)

    def test_denied(self):
        with patch.object(t.m, "call_t2_rubric") as call:
            with self.assertRaises(ValueError):
                t.complete(Path("x"), Path("y"), {}, False)
            call.assert_not_called()

    def test_bad_score(self):
        scores = dict.fromkeys(t.RULES["signs_q9"], 0.0)
        for v in (True, "2", -1, 7, float("nan")):
            scores[next(iter(scores))] = v
            with self.assertRaises(ValueError):
                t.summary_q(scores)

    def test_rubric_q10_digest_and_noq_emb_only_validation(self):
        q10 = t.RULES["q10_questions"]
        digest = hashlib.sha256(json.dumps(q10, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:16]
        self.assertEqual(digest, "5e92ce903705da52")
        # Embedding-only rows (noQ build without q) must pass validate & has_embeddings, NOT full()
        emb_rows = [dict(r, e=_unit_vec(i)) for i, r in enumerate(self.rows)]
        t.validate(emb_rows)
        self.assertTrue(t.has_embeddings(emb_rows))
        self.assertFalse(t.full(emb_rows))

    def test_target_rms_defined(self):
        self.assertTrue(hasattr(m, "TARGET_RMS"))
        self.assertAlmostEqual(m.TARGET_RMS, 10.0 ** (-25.2 / 20.0), places=9)

    @unittest.skipUnless(HAS_NUMPY, "numpy unavailable under -S")
    def test_noq_zero_cloud_neighbors_and_rms_norm_no_nameerror(self):
        import numpy as np

        class FakeInput:
            name = "audio"

        class FakeSess:
            def __init__(self, *a, **kw):
                pass

            def get_inputs(self):
                return [FakeInput()]

            def run(self, _, feed):
                w = feed["audio"]
                emb = np.ones((2, 1024), dtype=np.float32)
                emb[:, 0] = float(np.mean(w * w)) + 0.5
                return (None, emb, None)

        fake_ort = type("ORT", (), {
            "disable_telemetry_events": staticmethod(lambda: None),
            "SessionOptions": lambda: type("SO", (), {"intra_op_num_threads": 1})(),
            "InferenceSession": FakeSess,
        })
        w1 = (np.sin(np.linspace(0, 100, 16000)) * 5000).astype("<i2").tobytes()
        with patch.dict(sys.modules, {"onnxruntime": fake_ort}):
            vec = m.yamnet_embed_2w(w1, w1, True, Path("dummy.onnx"))
        self.assertEqual(vec.shape, (1024,))
        self.assertAlmostEqual(float(vec @ vec), 1.0, places=5)

        # noQ replay and query work with 0 cloud calls and preserve original 1-based idx in neighbors
        rep = t.replay(self.rows_full, "noQ", "loo")
        self.assertEqual(rep["n"], 8)
        for row in rep["rows"]:
            self.assertEqual(len(row["neighbors"]), 3)
            self.assertNotIn(row["idx"], [nb["idx"] for nb in row["neighbors"]])
            self.assertEqual(row["hints"], [])

        # noQ submit on a new clip never calls call_t2_rubric and requires no grant or key
        if HAS_FFMPEG:
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                vid = _make_tone_mkv(tdp / "new.mkv", freq=520, color="blue")
                yam = tdp / "yamnet.onnx"
                yam.write_bytes(b"fake")
                safe_env = {k: os.environ[k] for k in ("PATH", "Path", "SYSTEMROOT", "SystemRoot") if k in os.environ}
                with patch.object(t, "DATA", tdp), \
                     patch.object(t.m, "sha256_file", side_effect=lambda p: t.MODEL if p == yam else hashlib.sha256(Path(p).read_bytes()).hexdigest()), \
                     patch.dict(sys.modules, {"onnxruntime": fake_ort}), \
                     patch.dict(os.environ, safe_env, clear=True), \
                     patch.object(t.m, "call_t2_rubric") as cloud_call:
                    res = t.submit(vid, self.rows_full, "noQ", grant=False)
                cloud_call.assert_not_called()
                self.assertEqual(res["mode"], "noQ")
                self.assertFalse(res["historical"])
                self.assertEqual(len(res["neighbors"]), 3)
                self.assertTrue((tdp / "tickets" / res["ticket"]).is_file())

    def test_dual_head_pk_routing_abstain_and_dedup(self):
        # Consistent dual-head picks: clipA highest risk (F1y), clipC lowest jump (noQ)
        cands = [
            {"id": "clipA", "op": "a" * 64, "scores": {"F1y": 40.0, "noQ": 34.0, "M4e": 35.0}},
            {"id": "clipB", "op": "b" * 64, "scores": {"F1y": 32.0, "noQ": 31.0, "M4e": 30.0}},
            {"id": "clipC", "op": "c" * 64, "scores": {"F1y": 25.0, "noQ": 26.0, "M4e": 38.0}},
        ]
        res = t.dual_head_pk(cands, risk_margin_pp=1.5, best_margin_pp=1.5)
        self.assertFalse(res["conflict"])
        self.assertEqual(res["verdict"], "decided")
        self.assertEqual(res["risk_head"]["mode"], "F1y")
        self.assertEqual(res["risk_head"]["pick"], "clipA")
        self.assertEqual(res["best_head"]["mode"], "noQ")
        self.assertEqual(res["best_head"]["pick"], "clipC")
        self.assertFalse(res["same_mode_fallback"])

        # 52-E: Same candidate picked as BOTH best AND highest risk -> explicit conflict abstention with raw scores preserved
        conflict_cands = [
            {"id": "clipA", "op": "a" * 64, "scores": {"F1y": 40.0, "noQ": 26.0, "M4e": 35.0}},
            {"id": "clipB", "op": "b" * 64, "scores": {"F1y": 32.0, "noQ": 34.0, "M4e": 30.0}},
            {"id": "clipC", "op": "c" * 64, "scores": {"F1y": 25.0, "noQ": 31.0, "M4e": 38.0}},
        ]
        rc = t.dual_head_pk(conflict_cands, risk_margin_pp=1.5, best_margin_pp=1.5)
        self.assertTrue(rc["conflict"])
        self.assertEqual(rc["conflict_reason"], "same_candidate_both_heads")
        self.assertEqual(rc["verdict"], "conflict_abstain")
        self.assertIsNone(rc["risk_head"]["pick"])
        self.assertIsNone(rc["best_head"]["pick"])
        self.assertTrue(rc["risk_head"]["abstain"])
        self.assertTrue(rc["best_head"]["abstain"])
        self.assertEqual(rc["raw_risk_head"]["pick"], "clipA")
        self.assertEqual(rc["raw_best_head"]["pick"], "clipA")
        self.assertIn("F1y", rc["raw_by_mode"])
        self.assertIn("noQ", rc["raw_by_mode"])

        # 52-E: Mixed talk + HX modes without explicit track/primary_mode -> conflict abstention, never silent talk win
        mixed_cands = [
            {"id": "A", "scores": {"M4e": 45.0, "HX-M5": 20.0}},
            {"id": "B", "scores": {"M4e": 20.0, "HX-M5": 45.0}},
        ]
        rm = t.dual_head_pk(mixed_cands)
        self.assertTrue(rm["conflict"])
        self.assertEqual(rm["conflict_reason"], "cross_track_mode_conflict")
        self.assertIsNone(rm["risk_head"]["pick"])
        self.assertIsNone(rm["best_head"]["pick"])
        # Explicitly passing track="huaguxi" resolves cleanly to HX-M5
        rm_hx = t.dual_head_pk(mixed_cands, track="huaguxi")
        self.assertFalse(rm_hx["conflict"])
        self.assertEqual(rm_hx["best_head"]["pick"], "A")
        self.assertEqual(rm_hx["risk_head"]["pick"], "B")

        # Tight margin -> abstain on both heads
        tight = [
            {"id": "x1", "op": "1" * 64, "scores": {"M4e": 30.0}},
            {"id": "x2", "op": "2" * 64, "scores": {"M4e": 30.8}},
        ]
        rt = t.dual_head_pk(tight, risk_margin_pp=1.5, best_margin_pp=1.5)
        self.assertTrue(rt["risk_head"]["abstain"])
        self.assertEqual(rt["risk_head"]["abstain_reason"], "below_margin")
        self.assertTrue(rt["best_head"]["abstain"])
        self.assertTrue(rt["same_mode_fallback"])

        # Duplicate / prefix opening rejected
        with self.assertRaises(ValueError):
            t.dual_head_pk([
                {"id": "d1", "op": "a" * 12, "scores": {"M4e": 20.0}},
                {"id": "d2", "op": "a" * 64, "scores": {"M4e": 40.0}},
            ])

        # Bool margin rejected
        with self.assertRaises(ValueError):
            t.dual_head_pk(tight, risk_margin_pp=True)

    def test_batch_score_and_compare_paired_gate(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            data_dir = tdp / "pdata"
            lbl = tdp / "labels.csv"
            with lbl.open("w", encoding="utf8", newline="") as fp:
                w = csv.writer(fp)
                w.writerow(["file", "actual_pct"])
                for i, y in enumerate((20.0, 30.0, 40.0, 50.0, 60.0)):
                    w.writerow([f"c{i}.mp4", y])
            f_a = dict(recipe=t.RECIPE, mode="F1y", bank="0" * 64, created="2026-12-19T00:00:00+00:00", rows=[
                {"file": "c0.mp4", "source": "a0", "status": "ok", "pred": 21.0, "opening": "0" * 64},
                {"file": "c1.mp4", "source": "a1", "status": "ok", "pred": 31.0, "opening": "1" * 64},
                {"file": "c2.mp4", "source": "a2", "status": "ok", "pred": 41.0, "opening": "2" * 64},
                {"file": "c3.mp4", "source": "a3", "status": "ok", "pred": 51.0, "opening": "3" * 64},
                {"file": "c4.mp4", "source": "a4", "status": "excluded_or_failed", "reason": "首秒缺少有效声音"},
            ])
            f_b = dict(recipe=t.RECIPE, mode="M4e", bank="0" * 64, created="2026-12-19T00:00:00+00:00", rows=[
                {"file": "c0.mp4", "source": "a0", "status": "ok", "pred": 24.0, "opening": "0" * 64},
                {"file": "c1.mp4", "source": "a1", "status": "ok", "pred": 30.0, "opening": "1" * 64},
                {"file": "c2.mp4", "source": "a2", "status": "ok", "pred": 41.0, "opening": "2" * 64},
                {"file": "c3.mp4", "source": "a3", "status": "ok", "pred": 55.0, "opening": "3" * 64},
                {"file": "c4.mp4", "source": "a4", "status": "ok", "pred": 62.0, "opening": "4" * 64},
            ])
            with patch.object(t, "DATA", data_dir):
                t.write_once(data_dir / "freeze-F1y.json", f_a)
                t.write_once(data_dir / "freeze-M4e.json", f_b)
                b.score(lbl, "F1y")
                b.compare(lbl, "F1y", "M4e")
                sc = t.load(data_dir / "score-F1y.json")
                cp = t.load(data_dir / "compare-F1y-vs-M4e.json")
            self.assertEqual(sc["n"], 4)
            self.assertEqual(sc["failed"], 1)
            self.assertEqual(sc["total"], 5)
            self.assertAlmostEqual(sc["mae"], 1.0, places=5)
            self.assertEqual(sc["quartet_eval"]["high_match"], 1.0)
            self.assertEqual(cp["shared_n"], 4)
            self.assertEqual(cp["only_a_failed"], 1)
            self.assertEqual(cp["wlt_a_vs_b"], {"win": 2, "loss": 1, "tie": 1})
            # F1y errors [1,1,1,1] vs M4e [4,0,1,5] -> mean diff = (-3 + 1 + 0 - 4)/4 = -1.5
            self.assertAlmostEqual(cp["paired_diff_a_minus_b"], -1.5, places=5)

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg unavailable")
    def test_delayed_audio_preserves_full_window_and_research_inputs_mp4(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            # Audio delayed by +0.6s: display [0, 0.6) silent, [0.6, 2.0) = 1.4s of 440Hz tone.
            a_mkv = _make_tone_mkv(tdp / "del_a.mkv", delay_s=0.6, aexpr="aevalsrc='0.7*sin(2*PI*440*t)':s=48000:d=2.6", amp=1.0)
            # Diverges ONLY at source t=1.50s => display t=2.10s (> 2.00s)
            b_mkv = _make_tone_mkv(tdp / "del_b.mkv", delay_s=0.6, aexpr="aevalsrc='if(lt(t,1.50),0.7*sin(2*PI*440*t),0.9*sin(2*PI*1320*t))':s=48000:d=2.6", amp=1.0)
            la = m.extract_local_2s(a_mkv, tdp / "oa", need_api=True)
            lb = m.extract_local_2s(b_mkv, tdp / "ob", need_api=False)
            pcm_a = la["w1_bytes"] + la["w2_bytes"]
            pcm_b = lb["w1_bytes"] + lb["w2_bytes"]
            self.assertGreater(la["audio_offset_s"], 0.55)
            # [0.0, 0.45) silent; [0.75, 1.25) loud; [1.50, 1.90) MUST stay loud (R49.1 truncated this!)
            self.assertLess(_pcm_rms(pcm_a, 0.0, 0.45), 0.01)
            self.assertGreater(_pcm_rms(pcm_a, 0.75, 1.25), 0.35)
            self.assertGreater(_pcm_rms(pcm_a, 1.50, 1.90), 0.35)
            # Future audio change after display 2.0s must not leak into [0, 2.0) PCM
            self.assertEqual(pcm_a, pcm_b)
            # Encoded research_inputs MP4 must also preserve leading silence and tail tone + PTS < 2.0
            clip_pcm = m.run_bin("ffmpeg", "-nostdin", "-i", str(la["clip_path"]), "-ar", "16000", "-ac", "1", "-f", "s16le", "-")
            self.assertLess(_pcm_rms(clip_pcm, 0.0, 0.40), 0.05)
            self.assertGreater(_pcm_rms(clip_pcm, 1.50, 1.85), 0.25)
            self.assertEqual(len(la["frames"]), 3)

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg unavailable")
    def test_v_start_jitter_and_first_frame_gt_040_guard(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            vid = _make_tone_mkv(tdp / "base.mkv")
            real_run = m.run_bin

            def fake_run(name, *args):
                out = real_run(name, *args)
                if name == "ffprobe" and "format=start_time" in " ".join(args):
                    obj = json.loads(out)
                    for s in obj["streams"]:
                        if s.get("codec_type") == "video":
                            s["start_time"] = self._inj_vstart
                    return json.dumps(obj).encode()
                return out

            with patch.object(m, "run_bin", side_effect=fake_run):
                self._inj_vstart = "0.000500"
                loc = m.extract_local_2s(vid, tdp / "ok")
                self.assertEqual(loc["audio_status"], "ok")
                self._inj_vstart = "0.050000"
                with self.assertRaises(ValueError):
                    m.extract_local_2s(vid, tdp / "bad")

            # Guard max(..., default=times[0]) when first frame PTS > 0.04s
            shifted = False
            def fake_pts_run(name, *args):
                nonlocal shifted
                out = real_run(name, *args)
                if name == "ffprobe" and "frame=best_effort_timestamp_time" in " ".join(args) and "duration_time" not in " ".join(args):
                    obj = json.loads(out)
                    for fr in obj["frames"]:
                        v = float(fr["best_effort_timestamp_time"]) + 0.05
                        fr["best_effort_timestamp_time"] = f"{v:.6f}"
                    obj["frames"] = [fr for fr in obj["frames"] if float(fr["best_effort_timestamp_time"]) < 1.99]
                    shifted = True
                    return json.dumps(obj).encode()
                return out

            ri_dir = tdp / "ri"
            ri_dir.mkdir()
            with patch.object(m, "run_bin", side_effect=fake_pts_run):
                _, frames = m.research_inputs(vid, ri_dir, 0, 1)
                self.assertTrue(shifted)
                self.assertEqual(len(frames), 3)

    def test_personal_web_session_key_handoff_and_pk_route(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
            srv.db_path = tdp / "r.sqlite"
            srv.host = f"127.0.0.1:{srv.server_port}"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                def req(method, path, body=b"", ct=None):
                    c = HTTPConnection(srv.host, timeout=15)
                    try:
                        hdrs = {"X-Room": room.TOKEN, "Origin": f"http://{srv.host}"}
                        if ct:
                            hdrs["Content-Type"] = ct
                        c.request(method, path, body, hdrs)
                        r = c.getresponse()
                        return r.status, r.read()
                    finally:
                        c.close()

                safe_env = {k: os.environ[k] for k in ("PATH", "Path", "SYSTEMROOT", "SystemRoot") if k in os.environ}
                with patch.object(t, "DATA", tdp / "pdata"), patch.dict(os.environ, safe_env, clear=True):
                    code, raw = req("POST", "/personal/info")
                    self.assertEqual(code, 200, raw)
                    self.assertFalse(json.loads(raw)["has_key"])

                    # Store Gemini key in parent RAM-only session store via /session-key
                    code, _ = req("POST", "/session-key", json.dumps({"provider": "gemini", "key": "test-gem-key-1234"}).encode(), "application/json")
                    self.assertEqual(code, 200)
                    self.assertNotIn("GEMINI_API_KEY", os.environ)

                    code, raw = req("POST", "/personal/info")
                    self.assertEqual(code, 200)
                    info = json.loads(raw)
                    self.assertTrue(info["has_key"])
                    self.assertNotIn("test-gem-key-1234", raw.decode("utf8"))

                    # /personal GET serves HTML with token replaced and no external script/style
                    code, page = req("GET", "/personal")
                    self.assertEqual(code, 200)
                    ptxt = page.decode("utf8")
                    self.assertIn(room.TOKEN, ptxt)
                    self.assertNotIn("__TOKEN__", ptxt)

                    # /personal/pk route
                    pk_body = json.dumps({"candidates": [
                        {"id": "A", "op": "a" * 64, "scores": {"M4e": 22.0}},
                        {"id": "B", "op": "b" * 64, "scores": {"M4e": 35.0}},
                    ], "risk_margin_pp": 1.5, "best_margin_pp": 1.5}).encode()
                    code, raw = req("POST", "/personal/pk", pk_body, "application/json")
                    self.assertEqual(code, 200, raw)
                    pk = json.loads(raw)
                    self.assertEqual(pk["best_head"]["pick"], "A")
                    self.assertEqual(pk["risk_head"]["pick"], "B")

                    # /personal/build/step-local rejects invalid scan_token
                    code, _ = req("POST", "/personal/build/step-local", json.dumps({"scan_token": "deadbeef", "rel": "a.mp4", "mode": "M4e"}).encode(), "application/json")
                    self.assertEqual(code, 400)
            finally:
                srv.shutdown()
                th.join(5)
                srv.server_close()

    def test_desk_html_and_readme_no_innerhtml_or_forbidden_claims(self):
        desk = (ROOT / "personal/desk.html").read_text(encoding="utf8")
        self.assertNotIn("innerHTML", desk)
        self.assertEqual(desk.count("<script>"), 1)
        self.assertNotRegex(desk, r"https?://")
        for bad in vo.FORBIDDEN_CLAIMS:
            self.assertNotIn(bad, desk, f"Forbidden claim {bad!r} in desk.html")
        pr = (ROOT / "personal/README.md").read_text(encoding="utf8")
        for bad in vo.FORBIDDEN_CLAIMS:
            self.assertNotIn(bad, pr, f"Forbidden claim {bad!r} in personal/README.md")

    def test_r50_formula_contributions_sum_exact_and_hypotheses_separated(self):
        # M4e additive identity
        train = self.rows[:6]
        q = {k: v for k, v in self.rows[6].items() if k != "y"}
        rc = t.receipt(train, q, "M4e")
        tot = sum(c["delta_pp"] for c in rc["contributions"]) + rc["clamp_delta_pp"]
        self.assertAlmostEqual(tot, rc["pred"] - rc["avg"], places=9)
        self.assertEqual(rc["hypotheses"], [])

        # Clamped extreme still obeys exact additive identity
        dec = m.unit_z_decompose([[1, 2, 3, 4, 5, 6]], [2, 2, 2, 98, 98, 98], [999], [1.0], 5.0)
        self.assertEqual(dec["pred"], 100.0)
        self.assertNotEqual(dec["clamp_delta"], 0.0)
        self.assertAlmostEqual(sum(dec["contribs"]) + dec["clamp_delta"], dec["pred"] - dec["ym"], places=9)

        # Hypotheses use verifiable questions, never hardcoded frame-less "把人物或产品提早放到第一眼"
        if HAS_NUMPY:
            tr_f = [dict(r, y=10.0 + i * 5.0, q=dict(self.q_zero, t2_g1_human_presence_or_focal_pop=2.0 if i < 3 else 0.0)) for i, r in enumerate(self.rows_full[:6])]
            qf = dict({k: v for k, v in self.rows_full[6].items() if k != "y"}, q=dict(self.q_zero, t2_g1_human_presence_or_focal_pop=0.0))
            rf = t.receipt(tr_f, qf, "F1y")
            self.assertEqual(len(rf["contributions"]), 4)
            self.assertAlmostEqual(sum(c["delta_pp"] for c in rf["contributions"]) + rf["clamp_delta_pp"], rf["pred"] - rf["avg"], places=9)
            self.assertTrue(rf["hypotheses"])
            for h in rf["hypotheses"]:
                self.assertIn("无帧级时序定位", h["evidence_window"])
                self.assertIn("？", h["question"])
                self.assertNotIn("把人物或产品提早放到第一眼能看见的位置", h["question"])
            rn = t.receipt(tr_f, {k: v for k, v in qf.items() if k != "q"}, "noQ")
            self.assertEqual(len(rn["contributions"]), 3)
            self.assertAlmostEqual(sum(c["delta_pp"] for c in rn["contributions"]) + rn["clamp_delta_pp"], rn["pred"] - rn["avg"], places=9)

    def test_r50_intake_xlsx_csv_reorder_and_adversarial_blocks(self):
        import io
        import zipfile
        from personal import intake

        def _make_xlsx(sheets: dict[str, list[list[tuple[str, str]]]]) -> bytes:
            # Each cell is (value, type: 'str'|'num'|'pct')
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("xl/styles.xml", '<?xml version="1.0"?><styleSheet><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="10"/></cellXfs></styleSheet>')
                wb_sheets = []
                rels = []
                for idx, (sn, rows) in enumerate(sheets.items(), start=1):
                    wb_sheets.append(f'<sheet name="{sn}" sheetId="{idx}" r:id="rId{idx}"/>')
                    rels.append(f'<Relationship Id="rId{idx}" Target="worksheets/sheet{idx}.xml"/>')
                    r_xml = []
                    for ri, row in enumerate(rows, start=1):
                        c_xml = []
                        for ci, (val, kind) in enumerate(row):
                            col = chr(ord("A") + ci)
                            if kind == "str":
                                c_xml.append(f'<c r="{col}{ri}" t="inlineStr"><is><t>{val}</t></is></c>')
                            elif kind == "pct":
                                c_xml.append(f'<c r="{col}{ri}" s="1"><v>{val}</v></c>')
                            else:
                                c_xml.append(f'<c r="{col}{ri}"><v>{val}</v></c>')
                        r_xml.append(f'<row r="{ri}">' + "".join(c_xml) + "</row>")
                    zf.writestr(f"xl/worksheets/sheet{idx}.xml", '<?xml version="1.0"?><worksheet><sheetData>' + "".join(r_xml) + "</sheetData></worksheet>")
                zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>' + "".join(wb_sheets) + "</sheets></workbook>")
                zf.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships>' + "".join(rels) + "</Relationships>")
            return buf.getvalue()

        # 1. Multi-sheet XLSX with shuffled dates, Excel % format, webkitdirectory prefix, blank row, extra test clip
        xlsx = _make_xlsx({
            "留存曲线": [[("时间", "str"), ("留存", "str")], [("00:00", "str"), ("1", "pct")]],
            "指标总表": [
                [("视频文件相对路径", "str"), ("2s跳出率", "str"), ("发布时间", "str")],
                [("works/03.mp4", "str"), ("0.25", "pct"), ("2026-10-03 12:00:00", "str")],
                [("works/01.mp4", "str"), ("0.30", "pct"), ("2026-10-01 12:00:00", "str")],
                [("works/05.mp4", "str"), ("0.40", "pct"), ("2026-10-05 12:00:00", "str")],
                [("works/02.mp4", "str"), ("0.35", "pct"), ("2026-10-02 12:00:00", "str")],
                [("works/04.mp4", "str"), ("0.28", "pct"), ("2026-10-04 12:00:00", "str")],
                [("", "str"), ("", "str"), ("", "str")],
            ],
        })
        vids = [{"rel": f"my_archive/works/0{i}.mp4", "name": f"0{i}.mp4", "size": 1000} for i in range(1, 6)]
        vids.append({"rel": "my_archive/works/new_test.mp4", "name": "new_test.mp4", "size": 1000})
        with patch.object(m, "call_t2_rubric") as cloud_call:
            p = intake.plan_intake(xlsx, "export.xlsx", vids)
        cloud_call.assert_not_called()
        self.assertEqual(p["selected_sheet"], "指标总表")
        self.assertTrue(p["ok_to_build"], p["blocking_reasons"])
        self.assertTrue(p["reordered_by_time"])
        self.assertEqual([r["video_name"] for r in p["rows"]], [f"0{i}.mp4" for i in range(1, 6)])
        self.assertEqual([r["actual_pct"] for r in p["rows"]], [30.0, 35.0, 25.0, 28.0, 40.0])
        self.assertEqual([v["name"] for v in p["unmatched_videos"]], ["new_test.mp4"])

        # 2. Duplicate video rejected
        dup_csv = "file,actual_pct,发布时间\na.mp4,20,2026-10-01\na.mp4,22,2026-10-02\nb.mp4,25,2026-10-03\nc.mp4,28,2026-10-04\nd.mp4,30,2026-10-05\n".encode("utf8")
        pd = intake.plan_intake(dup_csv, "t.csv", [{"rel": f"{c}.mp4", "name": f"{c}.mp4", "size": 10} for c in "abcd"])
        self.assertFalse(pd["ok_to_build"])
        self.assertTrue(any("duplicate_video" in r["issues"] for r in pd["rows"]))

        # 3. Timestamp conflict rejected unless allow_same_timestamp=True
        ts_csv = "file,actual_pct,发布时间\na.mp4,20,2026-10-01 10:00\nb.mp4,22,2026-10-01 10:00\nc.mp4,25,2026-10-03\nd.mp4,28,2026-10-04\ne.mp4,30,2026-10-05\n".encode("utf8")
        v5 = [{"rel": f"{c}.mp4", "name": f"{c}.mp4", "size": 10} for c in "abcde"]
        pts = intake.plan_intake(ts_csv, "t.csv", v5)
        self.assertFalse(pts["ok_to_build"])
        self.assertTrue(any("timestamp_conflict" in r["issues"] for r in pts["rows"]))
        pts_ok = intake.plan_intake(ts_csv, "t.csv", v5, allow_same_timestamp=True)
        self.assertTrue(pts_ok["ok_to_build"])

        # 4. Same basename in different subdirs (同名不同片) blocked
        amb_csv = "file,actual_pct,发布时间\nclip.mp4,20,2026-10-01\nb.mp4,22,2026-10-02\nc.mp4,25,2026-10-03\nd.mp4,28,2026-10-04\ne.mp4,30,2026-10-05\n".encode("utf8")
        v_amb = [{"rel": "s1/clip.mp4", "name": "clip.mp4"}, {"rel": "s2/clip.mp4", "name": "clip.mp4"}] + [{"rel": f"{c}.mp4", "name": f"{c}.mp4"} for c in "bcde"]
        pa = intake.plan_intake(amb_csv, "t.csv", v_amb)
        self.assertFalse(pa["ok_to_build"])
        self.assertTrue(any("ambiguous_filename" in r["issues"] for r in pa["rows"]))

        # 5. Ambiguous unit (all [0,1] bare numbers & mixed 0.3 / 30.0)
        dec_csv = "file,actual_pct,发布时间\na.mp4,0.20,2026-10-01\nb.mp4,0.25,2026-10-02\nc.mp4,0.30,2026-10-03\nd.mp4,0.35,2026-10-04\ne.mp4,0.40,2026-10-05\n".encode("utf8")
        pu = intake.plan_intake(dec_csv, "t.csv", v5)
        self.assertFalse(pu["ok_to_build"])
        self.assertTrue(pu["unit"]["needs_confirm"])
        pu_ok = intake.plan_intake(dec_csv, "t.csv", v5, unit_mode="decimal")
        self.assertTrue(pu_ok["ok_to_build"])
        self.assertEqual(pu_ok["rows"][0]["actual_pct"], 20.0)

        mix_csv = "file,actual_pct,发布时间\na.mp4,0.20,2026-10-01\nb.mp4,25.0,2026-10-02\nc.mp4,30.0,2026-10-03\nd.mp4,35.0,2026-10-04\ne.mp4,40.0,2026-10-05\n".encode("utf8")
        pm = intake.plan_intake(mix_csv, "t.csv", v5)
        self.assertFalse(pm["ok_to_build"])
        self.assertEqual(pm["unit"]["unit"], "ambiguous_mixed")

    @unittest.skipUnless(HAS_FFMPEG and HAS_NUMPY, "requires ffmpeg and numpy")
    def test_r50_build_resume_max_requests_and_bad_yamnet_hash(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            mat = tdp / "mat"
            mat.mkdir()
            colors = ["red", "green", "blue", "yellow", "cyan", "magenta"]
            csv_p = mat / "history.csv"
            with csv_p.open("w", encoding="utf8", newline="") as fp:
                w = csv.writer(fp)
                w.writerow(["file", "actual_pct"])
                for i, col in enumerate(colors):
                    _make_tone_mkv(
                        mat / f"v{i}.mkv",
                        freq=300 + i * 60,
                        color=col,
                        vf=f"drawbox=x={i * 24 + 4}:y={8 + (i % 3) * 18}:w=24:h=36:color=white:t=fill",
                    )
                    w.writerow([f"v{i}.mkv", 20.0 + i * 4.0])

            pdata = tdp / "pdata"
            pdata.mkdir()
            bad_yam = pdata / "yamnet.onnx"
            bad_yam.write_bytes(b"corrupted")
            fake_ort = type("ORT", (), {})
            fake_genai = type("GENAI", (), {})
            fake_google = type("GOOGLE", (), {"genai": fake_genai})
            safe_env = {k: os.environ[k] for k in ("PATH", "Path", "SYSTEMROOT", "SystemRoot") if k in os.environ}
            safe_env["GEMINI_API_KEY"] = "dummy-key"

            # 1. Bad YAMNet hash -> blocked with 0 API calls
            t._YAMNET_CACHE.clear()
            with patch.object(t, "DATA", pdata), \
                 patch.dict(sys.modules, {"onnxruntime": fake_ort, "google": fake_google, "google.genai": fake_genai}), \
                 patch.dict(os.environ, safe_env, clear=True), \
                 patch.object(m, "call_t2_rubric") as cloud_call:
                with self.assertRaises(ValueError):
                    b.build(csv_p, "F1y", True)
                cloud_call.assert_not_called()

            # 2. Missing consent -> blocked with 0 API calls
            calls = []
            def fake_call(*a, **kw):
                calls.append(1)
                if len(calls) == 3:
                    raise RuntimeError("simulated outage")
                return {**self.q_zero, "t2_jump_2s_bin": 6.0}

            fake_vec = np.array(_unit_vec(1), dtype=np.float64)
            t._YAMNET_CACHE.clear()
            with patch.object(t, "DATA", pdata), \
                 patch.object(m, "sha256_file", side_effect=lambda p: t.MODEL if p == bad_yam else hashlib.sha256(Path(p).read_bytes()).hexdigest()), \
                 patch.object(m, "yamnet_embed_2w", return_value=fake_vec), \
                 patch.object(m, "call_t2_rubric", side_effect=fake_call), \
                 patch.dict(sys.modules, {"onnxruntime": fake_ort, "google": fake_google, "google.genai": fake_genai}), \
                 patch.dict(os.environ, safe_env, clear=True):
                with self.assertRaises(ValueError):
                    b.build(csv_p, "F1y", False)
                self.assertEqual(len(calls), 0)

                # 3. Fail on 3rd item -> state saved (completed=2, failed=1, maybe_billed=1, pending=3), no history.json
                with self.assertRaises(ValueError):
                    b.build(csv_p, "F1y", True)
                self.assertEqual(len(calls), 3)
                self.assertFalse((pdata / "history.json").exists())
                st = json.loads((pdata / "build_state.json").read_text("utf8"))
                self.assertEqual((st["completed"], st["failed"], st["maybe_billed"], st["pending"]), (2, 1, 1, 3))

                # 4. Resume with max_requests=2 -> calls ONLY items 3 & 4 (reuses 1 & 2 from cache!)
                with self.assertRaises(ValueError):
                    b.build(csv_p, "F1y", True, max_requests=2)
                self.assertEqual(len(calls), 5)
                st2 = json.loads((pdata / "build_state.json").read_text("utf8"))
                self.assertEqual((st2["completed"], st2["reused_cache"], st2["failed"], st2["pending"]), (4, 2, 0, 2))

                # 5. Final resume -> calls ONLY items 5 & 6, seals history.json (total 7 calls = 6 ok + 1 fail, 0 duplicates!)
                b.build(csv_p, "F1y", True, window="24-25h 自然流")
                self.assertEqual(len(calls), 7)
                self.assertTrue((pdata / "history.json").is_file())
                self.assertFalse((pdata / "build_state.json").exists())
                meta = t.bank_meta()
                self.assertEqual(len(meta["rows"]), 6)
                self.assertEqual(meta["window"], "24-25h 自然流")

    @unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg")
    def test_v089_hx_visual_numpy_and_stdlib_parity(self):
        for name in ("rain.mp4", "two.mp4"):
            vp = ROOT / "examples" / name
            res_default = m.extract_hx_visual_2s(vp)
            self.assertEqual(set(res_default), set(t.HX_KEYS))
            for v in res_default.values():
                self.assertTrue(math.isfinite(v))
            with patch.dict(sys.modules, {"numpy": None}):
                res_py = m.extract_hx_visual_2s(vp)
            for k in t.HX_KEYS:
                self.assertAlmostEqual(res_default[k], res_py[k], delta=1e-3, msg=f"{name}:{k}")

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            silent = _make_tone_mkv(tdp / "silent.mkv", amp=0.0, color="orange", vf="drawbox=x=20:y=10:w=50:h=40:color=red:t=fill")
            loc = m.extract_local_2s(silent, tdp / "out")
            f_hx = t.describe_hx(silent, loc)
            self.assertEqual(set(f_hx["hx"]), set(t.HX_KEYS))
            self.assertTrue(math.isfinite(f_hx["a"]))

    def test_v089_intake_title_not_link_and_explicit_exclusions(self):
        from personal import intake

        lines = [
            "作品ID,作品名称,2s跳出率（原始比例）,5s完播率（原始比例）,播放量,发布时间",
            "1000000000000000001,戏曲片段一,0.32,0.55,1200,2026-10-01 10:00",
            "1000000000000000002,戏曲片段二,0.35,0.52,1500,2026-10-02 10:00",
            "1000000000000000003,戏曲片段三,0.38,0.48,1800,2026-10-03 10:00",
            "1000000000000000004,戏曲片段四,0.40,0.45,2000,2026-10-04 10:00",
            "1000000000000000005,戏曲片段五,0.42,0.44,2100,2026-10-05 10:00",
            "1000000000000000006,疑似零值占位,0.00,0.00,2500,2026-10-06 10:00",
            "1000000000000000007,自见缺片作品,0.36,0.50,900,2026-10-07 10:00",
        ]
        raw = ("\n".join(lines) + "\n").encode("utf8")
        vids = [{"rel": f"vids/100000000000000000{i}.mp4", "name": f"100000000000000000{i}.mp4", "size": 100} for i in range(1, 7)]

        p_blk = intake.plan_intake(raw, "视频指标汇总.csv", vids, unit_mode="decimal")
        self.assertIsNone(p_blk["detected_columns"].get("link_col"))
        self.assertFalse(p_blk["ok_to_build"])
        self.assertEqual(p_blk["missing_video_count"], 1)
        self.assertEqual(p_blk["zero_placeholder_count"], 1)
        self.assertEqual(p_blk["blocking_count"], 2)
        self.assertTrue(any("suspected_zero_placeholder" in r["issues"] for r in p_blk["rows"]))

        p_ok = intake.plan_intake(raw, "视频指标汇总.csv", vids, unit_mode="decimal", skip_missing_video=True, skip_zero_placeholder=True)
        self.assertTrue(p_ok["ok_to_build"], p_ok["blocking_reasons"])
        self.assertEqual(p_ok["ready_count"], 5)
        self.assertEqual(p_ok["blocking_count"], 0)
        self.assertEqual(p_ok["excluded_missing_count"], 1)
        self.assertEqual(p_ok["excluded_zero_count"], 1)
        excl = [r for r in p_ok["rows"] if r["status"] == "excluded"]
        self.assertEqual(len(excl), 2)
        self.assertTrue(all(not r["include"] for r in excl))

    def test_v089_hx_m5_and_hx_f1_replay_submit_pk_and_hypotheses(self):
        obs_zero = {k: 1.0 for k in t.HX_RULES["observe_keys"]}
        hx_rows = []
        for i in range(10):
            hx = dict(warmth=40.0 - i * 4.0, edge_ctr=20.0 + i * 5.0, motion_mean=10.0 + i * 2.0, edge_top=15.0 + i * 3.0)
            hq = dict(obs_zero, hx_q01_specific_title=2.0 if i < 5 else 0.0, hx_q10_excess_motion=0.0 if i < 5 else 2.0)
            hx_rows.append(dict(src=f"{i + 50:064x}", op=f"{i + 60:064x}", vis=f"{i + 70:016x}", y=25.0 + i * 3.0, a=-20.0, x=20.0, hx=hx, hq=hq, hb=30.0 + i * 2.0))
        t.validate(hx_rows)
        self.assertTrue(t.has_hx(hx_rows))
        self.assertTrue(t.has_hx_full(hx_rows))

        # HX-M5 requires zero deps / zero keys
        safe_env = {k: os.environ[k] for k in ("PATH", "Path", "SYSTEMROOT", "SystemRoot") if k in os.environ}
        with patch.dict(os.environ, safe_env, clear=True):
            self.assertEqual(t.ready(hx_rows, "HX-M5"), "")

        rep_m5 = t.replay(hx_rows, "HX-M5", "past", track="huaguxi")
        self.assertEqual(rep_m5["n"], 5)
        self.assertAlmostEqual(rep_m5["mae"], rep_m5["m4e_mae"], places=9)
        self.assertIn("fit_diagnostic", rep_m5)
        self.assertIn("level_shift", rep_m5)

        tr, q0 = hx_rows[:8], {k: v for k, v in hx_rows[8].items() if k != "y"}
        rc_m5 = t.receipt(tr, q0, "HX-M5")
        self.assertEqual(len(rc_m5["contributions"]), 4)
        self.assertAlmostEqual(sum(c["delta_pp"] for c in rc_m5["contributions"]) + rc_m5["clamp_delta_pp"], rc_m5["pred"] - rc_m5["avg"], places=9)
        self.assertEqual(rc_m5["hypotheses"], [])

        # HX-F1 does NOT require yamnet.onnx, only google-genai + key
        fake_google = type("GOOGLE", (), {"genai": type("GENAI", (), {})})
        with tempfile.TemporaryDirectory() as td:
            pdata = Path(td)
            with patch.object(t, "DATA", pdata), \
                 patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_google.genai, "onnxruntime": None}), \
                 patch.dict(os.environ, {**safe_env, "GEMINI_API_KEY": "dummy-hx-key"}, clear=True):
                self.assertEqual(t.ready(hx_rows, "HX-F1"), "")
            with patch.object(t, "DATA", pdata), patch.object(t.m, "call_t2_rubric") as cloud_call:
                with self.assertRaises(ValueError):
                    t.complete_hx(Path("x.mp4"), pdata, q0, False)
                cloud_call.assert_not_called()

        rc_f1 = t.receipt(tr, q0, "HX-F1")
        self.assertEqual(len(rc_f1["contributions"]), 6)
        self.assertAlmostEqual(sum(c["delta_pp"] for c in rc_f1["contributions"]) + rc_f1["clamp_delta_pp"], rc_f1["pred"] - rc_f1["avg"], places=9)
        self.assertTrue(1 <= len(rc_f1["hypotheses"]) <= 3)
        self.assertTrue(all("？" in h["question"] for h in rc_f1["hypotheses"]))

        # PK accepts HX-F1 and HX-M5
        pk = t.dual_head_pk([
            {"id": "h1", "op": "1" * 64, "scores": {"HX-F1": 45.0, "HX-M5": 44.0}},
            {"id": "h2", "op": "2" * 64, "scores": {"HX-F1": 31.0, "HX-M5": 32.0}},
        ])
        self.assertEqual(pk["risk_head"]["pick"], "h1")
        self.assertEqual(pk["best_head"]["pick"], "h2")

        if HAS_FFMPEG:
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                pdata = tdp / "pdata"
                silent = _make_tone_mkv(tdp / "s_hx.mkv", amp=0.0, color="yellow", vf="drawbox=x=10:y=10:w=60:h=50:color=blue:t=fill")
                with patch.object(t, "DATA", pdata), patch.object(t.m, "call_t2_rubric") as cloud_call:
                    res = t.submit(silent, hx_rows, "HX-M5", grant=False)
                cloud_call.assert_not_called()
                self.assertEqual(res["mode"], "HX-M5")
                self.assertFalse(res["historical"])

                mock_ans = {**obs_zero, "hx_jump_2s_bin": 8.0}
                with patch.object(t, "DATA", pdata), \
                     patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_google.genai}), \
                     patch.dict(os.environ, {**safe_env, "GEMINI_API_KEY": "dummy-hx-key"}, clear=True), \
                     patch.object(t.m, "call_t2_rubric", return_value=mock_ans) as cloud_call:
                    res_f1 = t.submit(silent, hx_rows, "HX-F1", grant=True)
                cloud_call.assert_called_once()
                self.assertEqual(res_f1["mode"], "HX-F1")
                self.assertEqual(len(res_f1["contributions"]), 6)

    def test_v089_fit_diagnostic_and_regime_shift_check(self):
        # Too small
        small = self.rows[:6]
        self.assertEqual(t.fit_diagnostic(small, "M4e")["status"], "too_small")

        # Anti-correlated M4e (signs are -a, -x, so high a & x -> LOW pred; give high y to invert!), while HX-M5 is aligned!
        anti = []
        for i in range(12):
            hx = dict(warmth=50.0 - i * 4.0, edge_ctr=10.0 + i * 5.0, motion_mean=5.0 + i * 2.0, edge_top=10.0 + i * 3.0)
            anti.append(dict(src=f"{i + 1:064x}", op=f"{i + 101:064x}", vis=f"{i + 201:016x}", y=20.0 + i * 3.0, a=-25.0 + i * 1.5, x=10.0 + i * 3.0, hx=hx))
        dm = t.fit_diagnostic(anti, "M4e", track="talk")
        self.assertEqual(dm["status"], "mismatch", dm)
        self.assertLess(dm["rho"], -0.10)
        self.assertEqual(dm["recommended_mode"], "HX-M5")

        # Positively correlated M4e
        good = []
        for i in range(12):
            good.append(dict(src=f"{i + 1:064x}", op=f"{i + 101:064x}", vis=f"{i + 201:016x}", y=20.0 + i * 3.0, a=-10.0 - i * 1.5, x=40.0 - i * 3.0))
        dg = t.fit_diagnostic(good, "M4e", track="talk")
        self.assertEqual(dg["status"], "ok", dg)
        self.assertGreater(dg["rho"], 0.5)

        # Regime shift check
        self.assertFalse(t.regime_shift_check([30.0] * 8)["checked"])
        stat = t.regime_shift_check([30.0 + (i % 3) for i in range(20)])
        self.assertTrue(stat["checked"])
        self.assertFalse(stat["shifted"])
        shifted_ys = [30.0 + (i % 3) - 1.0 for i in range(15)] + [40.0, 41.0, 39.5, 40.5, 41.0]
        sh = t.regime_shift_check(shifted_ys)
        self.assertTrue(sh["shifted"], sh)
        self.assertEqual(sh["direction"], "up")
        self.assertGreaterEqual(abs(sh["t_stat"]), 2.0)

        # receipt() adds recent_anchored_pred without mutating pred
        sh_rows = [dict(src=f"{i:064x}", op=f"{i + 300:064x}", vis=f"{i + 400:016x}", y=shifted_ys[i], a=-20.0 + (i % 4), x=20.0 + (i % 5)) for i in range(20)]
        q = dict(src="f" * 64, op="e" * 64, vis="d" * 16, a=-18.5, x=22.0)
        rc = t.receipt(sh_rows, q, "M4e")
        raw_p = t.score(sh_rows, q, "M4e")
        self.assertEqual(rc["pred"], raw_p)
        self.assertTrue(rc["level_shift"]["shifted"])
        self.assertIsNotNone(rc["recent_anchored_pred"])
        self.assertGreater(rc["recent_anchored_pred"], rc["pred"])

    def test_v089_web_scan_depth2_and_info_tracks_and_html_markers(self):
        from personal import web as pw

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "top.csv").write_text("a,b\n1,2\n", encoding="utf8")
            (root / "~$lock.xlsx").write_bytes(b"x")
            sub = root / "后台真值"
            sub.mkdir()
            (sub / "视频指标汇总.csv").write_text("a,b\n1,2\n", encoding="utf8")
            (sub / "内容吸引力数据.xlsx").write_bytes(b"x")
            deep = sub / "nested"
            deep.mkdir()
            (deep / "too_deep.csv").write_text("a,b\n1,2\n", encoding="utf8")
            found = pw._scan_tables_depth2(root.resolve())
            self.assertEqual(found, ["top.csv", "后台真值/视频指标汇总.csv"])

        room_txt = (ROOT / "room.html").read_text(encoding="utf8")
        self.assertEqual(room_txt.count("<script>"), 1)
        self.assertIn('id="trackGuideBar"', room_txt)
        desk_txt = (ROOT / "personal/desk.html").read_text(encoding="utf8")
        self.assertIn('id="wizTrackGrid"', desk_txt)
        self.assertIn('value="HX-M5"', desk_txt)
        self.assertIn('value="HX-F1"', desk_txt)
        self.assertIn('id="diagBanner"', desk_txt)
        self.assertIn('id="shiftBanner"', desk_txt)
        self.assertEqual(len(t.public_tracks()), 5)
        track_names = [tr["name"] for tr in t.public_tracks()]
        self.assertEqual(track_names, ["真人口播", "代码动画", "戏曲歌唱", "生活", "其他通用"])

    def test_r52_cli_help_and_intake_hardening(self):
        from personal import intake

        # 52-A: CLI --help and import --help must succeed cleanly (Python 3.14 argparse % safety)
        for cmd in (["--help"], ["import", "--help"], ["compare", "--help"]):
            res = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "personal.batch", *cmd],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sub = root / "sub"
            sub.mkdir()
            ids = [str(7000000000000000000 + j) for j in range(6)]
            vpaths = []
            for j, aid in enumerate(ids):
                vp = sub / f"{aid}.mp4"
                vp.write_bytes(f"clip-bytes-{j}".encode("utf8"))
                vpaths.append(vp)

            scanned = intake.scan_video_dir(root)
            # 52-A: single subdirectory prefix preserved on canonical video_rel
            normal_csv = "file,actual_pct,发布时间\n" + "".join(
                f"{vp.name},{25 + j},2026-01-0{j + 1} 10:00:00\n" for j, vp in enumerate(vpaths)
            )
            p_ok = intake.plan_intake(normal_csv.encode("utf8"), "ok.csv", scanned, root_dir=root)
            self.assertTrue(p_ok["ok_to_build"], p_ok["blocking_reasons"])
            self.assertTrue(all((root / r["video_rel"]).is_file() for r in p_ok["rows"]))
            self.assertEqual([r["video_rel"] for r in p_ok["rows"]], [r["client_rel"] for r in p_ok["rows"]])
            self.assertEqual(len(p_ok["rate_samples"]), 2)

            # 52-B: 5-row cyclic ID & SHA mismatch blocks every row with evidence_conflict, never skipped
            cyclic = "file,actual_pct,作品ID,视频SHA256,发布时间\n" + "".join(
                f"{vp.name},{25 + j},{ids[(j + 1) % 6]},{hashlib.sha256(vpaths[(j + 1) % 6].read_bytes()).hexdigest()},2026-01-0{j + 1}\n"
                for j, vp in enumerate(vpaths)
            )
            p_cyc = intake.plan_intake(cyclic.encode("utf8"), "cyc.csv", scanned, root_dir=root, skip_missing_video=True, skip_zero_placeholder=True)
            self.assertFalse(p_cyc["ok_to_build"])
            self.assertEqual(p_cyc["ready_count"], 0)
            self.assertEqual(p_cyc["blocking_count"], 6)
            self.assertTrue(all("evidence_conflict" in r["issues"] for r in p_cyc["rows"]))

            # 52-B: 3s跳出率 never accepted as 2s rate; 2s+3s picks 2s
            only_3s = "file,3s跳出率,发布时间\n" + "".join(f"{vp.name},31%,2026-01-0{j + 1}\n" for j, vp in enumerate(vpaths))
            with self.assertRaises(ValueError):
                intake.plan_intake(only_3s.encode("utf8"), "3s.csv", scanned)
            both_2s_3s = "file,2s跳出率,3s跳出率,发布时间\n" + "".join(f"{vp.name},28%,31%,2026-01-0{j + 1}\n" for j, vp in enumerate(vpaths))
            p_2s = intake.plan_intake(both_2s_3s.encode("utf8"), "both.csv", scanned)
            self.assertEqual(p_2s["detected_columns"]["rate_col"], "2s跳出率")
            self.assertTrue(p_2s["ok_to_build"])

            # 52-F: mixed naive + +08:00 under explicit Beijing header sorts chronologically; bare header blocks
            tz_beijing = "file,actual_pct,发布时间北京时间\n" + "".join(
                f"{vp.name},{25 + j},2026-01-01T{10 + j:02d}:00:00" + ("+08:00" if j == 5 else "") + "\n"
                for j, vp in enumerate(vpaths)
            )
            p_tz = intake.plan_intake(tz_beijing.encode("utf8"), "tz.csv", scanned)
            self.assertTrue(p_tz["ok_to_build"], p_tz["blocking_reasons"])
            self.assertEqual([r["video_name"] for r in p_tz["rows"]], [vp.name for vp in vpaths])

            tz_bare = tz_beijing.replace("发布时间北京时间", "发布时间")
            p_tz_bad = intake.plan_intake(tz_bare.encode("utf8"), "tzb.csv", scanned)
            self.assertFalse(p_tz_bad["ok_to_build"])
            self.assertTrue(any("mixed_timezone_ambiguous" in r["issues"] for r in p_tz_bad["rows"]))

            # 52-F: equivalent instants Z vs +08:00 trigger timestamp_conflict
            tz_eq = (
                "file,actual_pct,发布时间\n"
                f"{vpaths[0].name},25,2026-01-01T10:00:00Z\n"
                f"{vpaths[1].name},26,2026-01-01T18:00:00+08:00\n"
                + "".join(f"{vpaths[j].name},{25 + j},2026-01-0{j + 1}T10:00:00Z\n" for j in range(2, 6))
            )
            p_eq = intake.plan_intake(tz_eq.encode("utf8"), "eq.csv", scanned)
            self.assertFalse(p_eq["ok_to_build"])
            self.assertTrue(any("timestamp_conflict" in r["issues"] for r in p_eq["rows"]))

            # 52-F: bare 2-col CSV requires explicit confirm_order=True
            bare2 = "file,actual_pct\n" + "".join(f"{vp.name},{25 + j}\n" for j, vp in enumerate(vpaths))
            p_b2 = intake.plan_intake(bare2.encode("utf8"), "h.csv", scanned)
            self.assertFalse(p_b2["ok_to_build"])
            self.assertTrue(p_b2["time_needs_confirm"])
            p_b2_ok = intake.plan_intake(bare2.encode("utf8"), "h.csv", scanned, confirm_order=True)
            self.assertTrue(p_b2_ok["ok_to_build"])

            # 52-G: duplicate headers, ambiguous decimal comma "0,3%", extra unquoted CSV column
            dup_rate = "file,actual_pct,actual_pct\n" + "".join(f"{vp.name},{25 + j},{50 + j}\n" for j, vp in enumerate(vpaths))
            with self.assertRaises(ValueError):
                intake.plan_intake(dup_rate.encode("utf8"), "dr.csv", scanned, confirm_order=True)
            dup_other = "file,actual_pct,备注,备注\n" + "".join(f"{vp.name},{25 + j},a,b\n" for j, vp in enumerate(vpaths))
            p_do = intake.plan_intake(dup_other.encode("utf8"), "do.csv", scanned, confirm_order=True)
            self.assertFalse(p_do["ok_to_build"])

            comma_csv = "file,actual_pct\n" + "".join(f'{vp.name},"0,3%"\n' for vp in vpaths)
            p_cm = intake.plan_intake(comma_csv.encode("utf8"), "cm.csv", scanned, confirm_order=True)
            self.assertFalse(p_cm["ok_to_build"])
            self.assertTrue(all(r["actual_pct"] is None and "ambiguous_number_format" in r["issues"] for r in p_cm["rows"]))

            extra_csv = "file,actual_pct\n" + "".join(f"{vp.name},31,5%\n" for vp in vpaths)
            p_ex = intake.plan_intake(extra_csv.encode("utf8"), "ex.csv", scanned, confirm_order=True)
            self.assertFalse(p_ex["ok_to_build"])
            self.assertTrue(all(r["actual_pct"] is None and "malformed_row_columns" in r["issues"] for r in p_ex["rows"]))

            # P1-3: dual-issue row (missing video + 0%) increments BOTH excluded counters and unique excluded_row_count=1
            dual_csv = (
                "file,actual_pct,播放量\n"
                + "".join(f"{vp.name},{25 + j}%,300\n" for j, vp in enumerate(vpaths))
                + "missing_clip.mp4,0%,6\n"
            )
            p_dual = intake.plan_intake(
                dual_csv.encode("utf8"), "dual.csv", scanned,
                confirm_order=True, skip_missing_video=True, skip_zero_placeholder=True,
            )
            self.assertTrue(p_dual["ok_to_build"])
            self.assertEqual(p_dual["excluded_missing_count"], 1)
            self.assertEqual(p_dual["excluded_zero_count"], 1)
            self.assertEqual(p_dual["excluded_row_count"], 1)

    def test_r52_backend_stability_stale_ticket_track_mode_and_compare_guards(self):
        # P1-1: stale ticket after bank swap is ignored cleanly without overwriting old file
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdata = tdp / "pdata"
            rows1 = [dict(src=f"{j:064x}", op=f"{j + 100:064x}", vis=f"{j + 200:016x}", a=-20.0, x=50.0, y=20.0 + j) for j in range(12)]
            rows2 = [dict(r, y=r["y"] + 25.0) for r in rows1]
            target = dict(src="a" * 64, op="b" * 64, vis="c" * 16, a=-20.0, x=50.0)
            with patch.object(t, "DATA", pdata), \
                 patch.object(m, "extract_local_2s", return_value={}), \
                 patch.object(t, "describe", return_value=target):
                r1 = t.submit(tdp / "q.mp4", rows1, "M4e")
                r2 = t.submit(tdp / "q.mp4", rows2, "M4e")
            self.assertAlmostEqual(r1["pred"], 25.5, places=3)
            self.assertAlmostEqual(r2["pred"], 50.5, places=3)
            self.assertNotEqual(r1["ticket"], r2["ticket"])
            self.assertTrue((pdata / "tickets" / r1["ticket"]).is_file())
            self.assertTrue((pdata / "tickets" / r2["ticket"]).is_file())

            # P1-2: invalid track/mode combination rejected at finalize_bank
            items = []
            with patch.object(t, "DATA", pdata):
                for r in rows1:
                    f = {k: v for k, v in r.items() if k != "y"}
                    t.write_once(b.import_cache_path(f["src"], "M4e"), dict(recipe=t.RECIPE, f=f))
                    items.append(dict(src=f["src"], actual_pct=r["y"]))
                with self.assertRaises(ValueError):
                    b.finalize_bank(items, "M4e", track="huaguxi")

            # P1-4: constant features -> unidentifiable, rho=None (never mechanical -1.0 mismatch)
            dg = t.fit_diagnostic(rows1, "M4e")
            self.assertEqual(dg["status"], "unidentifiable")
            self.assertIsNone(dg["rho"])

            # P1-10: near-collinear cancelling features -> ill_conditioned, never green "ok"
            for eps in (0.001, 0.01):
                collinear = [
                    dict(src=f"{i:064x}", op=f"{i + 300:064x}", vis=f"{i + 400:016x}",
                         y=30.0 + 6.0 * (1 - i % 2) + 0.1 * i, a=-25.0 + i, x=40.0 - i + eps * (i % 2))
                    for i in range(12)
                ]
                dc = t.fit_diagnostic(collinear, "M4e")
                self.assertNotEqual(dc["status"], "ok")
                self.assertTrue(dc["ill_conditioned"])

            # P1-5: Welch SE + zero-variance step detection
            sh_step = t.regime_shift_check([30.0] * 7 + [60.0] * 5)
            self.assertTrue(sh_step["shifted"])
            self.assertTrue(sh_step["zero_variance_step"])
            self.assertEqual(sh_step["direction"], "up")
            sh_noisy = t.regime_shift_check([29, 30, 31, 29, 30, 31, 30, 0, 0, 0, 100, 100])
            self.assertFalse(sh_noisy["shifted"])
            self.assertLess(abs(sh_noisy["t_stat"]), 1.0)

            # P1-9: batch.compare rejects mismatched banks unless allow_cross_bank=True
            cmp_dir = tdp / "cmp"
            lbl = cmp_dir / "y.csv"
            cmp_dir.mkdir()
            lbl.write_text("file,actual_pct\ncase.mp4,35\n", encoding="utf8")
            with patch.object(t, "DATA", cmp_dir):
                for md, bk in (("M4e", "1" * 64), ("HX-M5", "2" * 64)):
                    t.write_once(
                        cmp_dir / f"freeze-{md}.json",
                        dict(recipe=t.RECIPE, mode=md, bank=bk, rows=[dict(file="case.mp4", source="3" * 64, status="ok", opening="5" * 64, pred=31.0)]),
                    )
                with self.assertRaises(ValueError):
                    b.compare(lbl, "M4e", "HX-M5")
                b.compare(lbl, "M4e", "HX-M5", allow_cross_bank=True)
                cp = t.load(cmp_dir / "compare-M4e-vs-HX-M5.json")
                self.assertTrue(cp["cross_bank"])
                self.assertFalse(cp["causal_attribution_allowed"])

    def test_r52_hx_rgb24_exact_integer_parity_and_p18_duplicate_preflight_zero_calls(self):
        # P1-7: exact 0.0 difference on boundary luminance 12.0 between NumPy and stdlib
        if HAS_NUMPY:
            alt = bytes([0, 0, 5, 24, 24, 19]) * 90
            raw = (alt * 90 + bytes([222, 96, 1]) * 180 * 140 + alt * 90) * 5
            with patch.object(m, "run_bin", return_value=raw):
                a_np = m.extract_hx_visual_2s(Path("dummy.mp4"))
                with patch.dict(sys.modules, {"numpy": None}):
                    a_py = m.extract_hx_visual_2s(Path("dummy.mp4"))
            self.assertEqual(max(abs(a_np[k] - a_py[k]) for k in a_np), 0.0)

        # P1-8: duplicate-opening batch makes 0 cloud calls
        if HAS_FFMPEG:
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                pairs = []
                for j in range(5):
                    vp = _make_tone_mkv(tdp / f"dup{j}.mkv", freq=300 + j * 80, color="red")
                    pairs.append((vp, 20.0 + j))
                calls = []
                with patch.object(t, "DATA", tdp / "pdata"), \
                     patch.object(t, "ready", return_value=""), \
                     patch.object(t, "complete_hx", side_effect=lambda *a, **kw: calls.append(1)):
                    with self.assertRaises(ValueError):
                        b._run_ordered_build(pairs, "HX-F1", True, track="huaguxi", max_requests=5)
                self.assertEqual(len(calls), 0)
                self.assertFalse((tdp / "pdata" / "history.json").exists())

    @unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg")
    def test_r52_web_plan_invalidation_atomic_budget_strict_bool_and_scan_filter(self):
        import base64
        from personal import web as pw

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            arch = tdp / "arch"
            sub = arch / "sub"
            sub.mkdir(parents=True)
            (sub / "内容吸引力数据 (1).xlsx").write_bytes(b"")
            (sub / "a.csv").write_text("file,actual_pct\n", encoding="utf8")
            self.assertEqual(pw._scan_tables_depth2(arch), ["sub/a.csv"])

            colors = ["red", "green", "blue", "yellow", "cyan"]
            vids = []
            for j, col in enumerate(colors):
                vp = _make_tone_mkv(
                    sub / f"v{j}.mkv",
                    freq=320 + j * 70,
                    color=col,
                    vf=f"drawbox=x={j * 22 + 5}:y={8 + (j % 3) * 14}:w=24:h=34:color=white:t=fill",
                )
                vids.append(vp)

            good_csv = "file,actual_pct,发布时间\n" + "".join(
                f"v{j}.mkv,{22 + j * 3},2026-01-0{j + 1} 10:00:00\n" for j in range(5)
            )
            (arch / "good.csv").write_text(good_csv, encoding="utf8")
            bad_csv = "file,3s跳出率,发布时间\n" + "".join(
                f"v{j}.mkv,{22 + j * 3},2026-01-0{j + 1} 10:00:00\n" for j in range(5)
            )
            (arch / "bad.csv").write_text(bad_csv, encoding="utf8")

            srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
            srv.db_path = tdp / "r.sqlite"
            srv.host = f"127.0.0.1:{srv.server_port}"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                def req(method, path, body=b"", ct=None, fields=None):
                    c = HTTPConnection(srv.host, timeout=30)
                    try:
                        hdrs = {"X-Room": room.TOKEN, "Origin": f"http://{srv.host}"}
                        if ct:
                            hdrs["Content-Type"] = ct
                        if fields:
                            hdrs["X-Fields"] = urlencode(fields)
                        c.request(method, path, body, hdrs)
                        r = c.getresponse()
                        return r.status, r.read()
                    finally:
                        c.close()

                pdata = tdp / "pdata"
                fake_google = type("GOOGLE", (), {"genai": type("GENAI", (), {})})
                safe_env = {k: os.environ[k] for k in ("PATH", "Path", "SYSTEMROOT", "SystemRoot") if k in os.environ}
                safe_env["GEMINI_API_KEY"] = "dummy-key"

                with patch.object(t, "DATA", pdata), \
                     patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_google.genai}), \
                     patch.dict(os.environ, safe_env, clear=True):
                    # P1-3: strict JSON bool rejects string "false"
                    code, _ = req(
                        "POST", "/personal/intake/scan-local",
                        json.dumps({"folder": str(arch), "table_rel": "good.csv", "skip_missing_video": "false"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 400)

                    # P2-1: unknown table_rel rejected with 400 instead of silently using default
                    code, _ = req(
                        "POST", "/personal/intake/scan-local",
                        json.dumps({"folder": str(arch), "table_rel": "nonexistent.csv"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 400)

                    # 52-C: good scan issues plan_id -> switching to bad table immediately invalidates old plan_id!
                    code, raw = req(
                        "POST", "/personal/intake/scan-local",
                        json.dumps({"folder": str(arch), "table_rel": "good.csv"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 200, raw)
                    p1 = json.loads(raw)
                    self.assertTrue(p1["ok_to_build"])
                    old_pid = p1["plan_id"]
                    self.assertTrue(old_pid)

                    code, _ = req(
                        "POST", "/personal/intake/scan-local",
                        json.dumps({"folder": str(arch), "table_rel": "bad.csv"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 400)

                    # Trying to authorize old_pid must return 409 plan_invalidated!
                    code, raw = req(
                        "POST", "/personal/build/authorize",
                        json.dumps({"plan_id": old_pid, "track": "huaguxi", "mode": "HX-M5"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 409, raw)
                    self.assertEqual(json.loads(raw).get("code"), "plan_invalidated")

                    # 52-D: Fresh valid scan -> authorize HX-F1 with max_requests=1 -> 2nd uncached clip returns 409 budget_exhausted!
                    code, raw = req(
                        "POST", "/personal/intake/scan-local",
                        json.dumps({"folder": str(arch), "table_rel": "good.csv"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 200, raw)
                    p2 = json.loads(raw)
                    pid2 = p2["plan_id"]
                    tok2 = p2["scan_token"]
                    code, raw = req(
                        "POST", "/personal/build/authorize",
                        json.dumps({
                            "plan_id": pid2, "track": "huaguxi", "mode": "HX-F1",
                            "consent": "build-google-batch", "max_requests": 1,
                        }).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 200, raw)
                    auth = json.loads(raw)
                    bid = auth["batch_id"]
                    self.assertEqual(auth["budget_remaining"], 1)

                    obs_zero = {k: 1.0 for k in t.HX_RULES["observe_keys"]}
                    calls = []
                    def fake_rubric(*a, **kw):
                        calls.append(1)
                        return {**obs_zero, "hx_jump_2s_bin": 7.0}

                    with patch.object(m, "call_t2_rubric", side_effect=fake_rubric):
                        # Step 1 succeeds and consumes the 1 authorized credit
                        code, raw = req(
                            "POST", "/personal/build/step-local",
                            json.dumps({
                                "plan_id": pid2, "batch_id": bid, "scan_token": tok2,
                                "rel": "sub/v0.mkv", "mode": "HX-F1",
                            }).encode(),
                            "application/json",
                        )
                        self.assertEqual(code, 200, raw)
                        s1 = json.loads(raw)
                        self.assertEqual(s1["budget_used"], 1)
                        self.assertEqual(s1["budget_remaining"], 0)
                        self.assertEqual(len(calls), 1)

                        # Step 2 (uncached) MUST be blocked by server with 409 budget_exhausted and 0 extra cloud calls!
                        code, raw = req(
                            "POST", "/personal/build/step-local",
                            json.dumps({
                                "plan_id": pid2, "batch_id": bid, "scan_token": tok2,
                                "rel": "sub/v1.mkv", "mode": "HX-F1",
                            }).encode(),
                            "application/json",
                        )
                        self.assertEqual(code, 409, raw)
                        self.assertEqual(json.loads(raw).get("code"), "budget_exhausted")
                        self.assertEqual(len(calls), 1)

                        # Step 1 re-requested uses cache (0 extra budget / 0 cloud calls)
                        code, raw = req(
                            "POST", "/personal/build/step-local",
                            json.dumps({
                                "plan_id": pid2, "batch_id": bid, "scan_token": tok2,
                                "rel": "sub/v0.mkv", "mode": "HX-F1",
                            }).encode(),
                            "application/json",
                        )
                        self.assertEqual(code, 200, raw)
                        self.assertTrue(json.loads(raw)["cached"])
                        self.assertEqual(len(calls), 1)

                    # Failed cloud call MUST keep its reserved credit consumed so retry cannot bypass max_requests=1
                    code, raw = req(
                        "POST", "/personal/build/authorize",
                        json.dumps({
                            "plan_id": pid2, "track": "huaguxi", "mode": "HX-F1",
                            "consent": "build-google-batch", "max_requests": 1,
                        }).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 200, raw)
                    bid_fail = json.loads(raw)["batch_id"]
                    fail_calls = []
                    def fake_fail(*a, **kw):
                        fail_calls.append(1)
                        raise RuntimeError("simulated api timeout")
                    with patch.object(m, "call_t2_rubric", side_effect=fake_fail):
                        code, _ = req(
                            "POST", "/personal/build/step-local",
                            json.dumps({
                                "plan_id": pid2, "batch_id": bid_fail, "scan_token": tok2,
                                "rel": "sub/v2.mkv", "mode": "HX-F1",
                            }).encode(),
                            "application/json",
                        )
                        self.assertEqual(code, 400)
                        self.assertEqual(len(fail_calls), 1)
                        # Retrying another uncached clip MUST return 409 budget_exhausted with 0 extra calls!
                        code, raw = req(
                            "POST", "/personal/build/step-local",
                            json.dumps({
                                "plan_id": pid2, "batch_id": bid_fail, "scan_token": tok2,
                                "rel": "sub/v3.mkv", "mode": "HX-F1",
                            }).encode(),
                            "application/json",
                        )
                        self.assertEqual(code, 409, raw)
                        self.assertEqual(json.loads(raw).get("code"), "budget_exhausted")
                        self.assertEqual(len(fail_calls), 1)

                    # Complete offline HX-M5 end-to-end via authorize -> preflight-local -> step-local x5 -> finalize
                    code, raw = req(
                        "POST", "/personal/build/authorize",
                        json.dumps({"plan_id": pid2, "track": "huaguxi", "mode": "HX-M5"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 200, raw)
                    bid_off = json.loads(raw)["batch_id"]
                    code, raw = req(
                        "POST", "/personal/build/preflight-local",
                        json.dumps({"plan_id": pid2, "batch_id": bid_off, "scan_token": tok2}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 200, raw)
                    self.assertEqual(json.loads(raw)["checked"], 5)
                    for j in range(5):
                        code, raw = req(
                            "POST", "/personal/build/step-local",
                            json.dumps({
                                "plan_id": pid2, "batch_id": bid_off, "scan_token": tok2,
                                "rel": f"sub/v{j}.mkv", "mode": "HX-M5",
                            }).encode(),
                            "application/json",
                        )
                        self.assertEqual(code, 200, raw)
                    # Finalize with tampered actual_pct MUST fail 400
                    code, _ = req(
                        "POST", "/personal/build/finalize",
                        json.dumps({
                            "plan_id": pid2, "batch_id": bid_off, "track": "huaguxi", "mode": "HX-M5",
                            "items": [{"src": "0" * 64, "actual_pct": 99.0}] * 5,
                        }).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 400)
                    # Legitimate finalize succeeds cleanly and seals bank
                    code, raw = req(
                        "POST", "/personal/build/finalize",
                        json.dumps({"plan_id": pid2, "batch_id": bid_off, "track": "huaguxi", "mode": "HX-M5"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 200, raw)
                    fin = json.loads(raw)
                    self.assertTrue(fin["ok"])
                    self.assertEqual(fin["n"], 5)
                    self.assertEqual(fin["track"], "huaguxi")
                    # Re-calling finalize on completed batch returns 409
                    code, _ = req(
                        "POST", "/personal/build/finalize",
                        json.dumps({"plan_id": pid2, "batch_id": bid_off, "track": "huaguxi", "mode": "HX-M5"}).encode(),
                        "application/json",
                    )
                    self.assertEqual(code, 409)
            finally:
                srv.shutdown()
                th.join(5)
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
