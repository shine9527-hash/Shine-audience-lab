"""v0.8.0 offline contract tests (stdlib + FFmpeg only, zero paid API calls)."""
from __future__ import annotations

from http.client import HTTPConnection
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/opening-2s/scripts"
for p in (str(SCRIPTS), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import room  # noqa: E402
import semantic as sem  # noqa: E402


def _make_movie(tmp: Path, name: str, *, first: float = 2.0, first_color: str = "gray", tail: str = "blue", size: str = "320x180") -> Path:
    vf = (
        f"color={first_color}:size={size}:rate=25:duration={first}[v0];"
        f"color={tail}:size={size}:rate=25:duration={3.0 - first}[v1];"
        "[v0][v1]concat=n=2:v=1:a=0"
    )
    out = tmp / f"{name}.mkv"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", vf, "-c:v", "ffv1", str(out)],
        check=True, timeout=30,
    )
    return out


def _jpeg_width(path: Path) -> int:
    data = path.read_bytes()
    i = 2
    while i < len(data):
        while data[i] == 0xFF:
            i += 1
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9):
            continue
        length = struct.unpack(">H", data[i : i + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            _h, w = struct.unpack(">HH", data[i + 3 : i + 7])
            return w
        i += length
    raise AssertionError("SOF marker not found in JPEG")


class V08BackendContracts(unittest.TestCase):
    def test_01_prompts_contain_all_10_atomic_keys_and_no_dev_leak(self):
        all_keys = (*sem.ATOMIC_HOOK_KEYS, *sem.ATOMIC_RISK_KEYS)
        rubric = sem._atomic_rubric_text(False)
        for tmpl in (sem.SEMANTIC_PROMPT, sem.VISION_FRAMES_PROMPT, rubric):
            for k in all_keys:
                self.assertIn(k, tmpl, f"missing atomic key {k}")
        self.assertIn("{rubric_block}", sem.ATOMIC_DIRECTOR_PROMPT)
        self.assertIn("{rubric_block}", sem.W2_DIRECTOR_PROMPT)
        for bad in ("24%–48%", "24%-48%", "24%~48%"):
            self.assertNotIn(bad, sem.W2_DIRECTOR_PROMPT)
            self.assertNotIn(bad, sem.ATOMIC_DIRECTOR_PROMPT)

    def test_02_relaxed_json_accepts_think_and_trailing_comma_without_coercion(self):
        raw = '<think>internal note</think>\n```json\n{"a": 1, "b": [2, 3,],}\n```\ntrailing commentary here'
        obj = sem._loads_relaxed_json(raw)
        self.assertEqual(obj, {"a": 1, "b": [2, 3]})
        atoms = {k: 1 for k in sem.ATOMIC_HOOK_KEYS + sem.ATOMIC_RISK_KEYS}
        for bad_val in (99.7, True):
            bad = dict(atoms, r1_static_or_slow_trap=bad_val)
            with self.assertRaises(ValueError):
                sem.score_atomic_signals(bad)

    def test_03_acoustic_claim_negation_allowed_positive_rejected(self):
        self.assertIsNone(sem._ACOUSTIC_CLAIM_RE.search("全程静音，没听到声音也没有旁白"))
        self.assertIsNotNone(sem._ACOUSTIC_CLAIM_RE.search("0.4s 听到一声清脆门铃"))
        self.assertIsNotNone(sem._ACOUSTIC_CLAIM_RE.search("听见一句问好"))

    def test_04_natural_frequency_hazard_conversion_and_bounds(self):
        atoms = {k: 1 for k in sem.ATOMIC_HOOK_KEYS + sem.ATOMIC_RISK_KEYS}
        w1_sound = json.dumps({
            "window": "s1",
            "seats": [
                {"id": "core_sound_on", "choice_s1": "stay", "moment_s1": None, "n_leave_s1": 20, "saw_s1": "画面清晰", "feeling_s1": "可以"},
                {"id": "core_fatigued", "choice_s1": "stay", "moment_s1": None, "n_leave_s1": 25, "saw_s1": "一般", "feeling_s1": "平淡"},
                {"id": "curious_adjacent", "choice_s1": "stay", "moment_s1": None, "n_leave_s1": 30, "saw_s1": "有动作", "feeling_s1": "观望"},
                {"id": "cold_fast_swiper", "choice_s1": "swipe", "moment_s1": 0.7, "n_leave_s1": 50, "saw_s1": "略慢", "feeling_s1": "划走"},
            ],
        }, ensure_ascii=False)
        w1_muted = json.dumps({
            "window": "s1_muted",
            "seats": [
                {"id": "commute_muted", "choice_s1": "stay", "moment_s1": None, "n_leave_s1": 20, "saw_s1": "无字幕", "feeling_s1": "继续看"},
            ],
        }, ensure_ascii=False)
        locked = {
            **sem.parse_w1_response(w1_sound, sem.SOUND_ON_SEAT_IDS, can_hear=False),
            **sem.parse_w1_response(w1_muted, sem.MUTED_SEAT_IDS, can_hear=False),
        }
        # Valid: 20 + 12 = 32 cum; 12 / 80 = 15.0%
        w2_ok = json.dumps({
            "seats_s2": [
                {"id": "core_sound_on", "choice_s2": "stay", "moment_s2": None, "n_leave_s2_add": 12, "saw_s2": "展开", "feeling_s2": "好"},
                {"id": "core_fatigued", "choice_s2": "stay", "moment_s2": None, "n_leave_s2_add": 15, "saw_s2": "推进", "feeling_s2": "行"},
                {"id": "commute_muted", "choice_s2": "stay", "moment_s2": None, "n_leave_s2_add": 12, "saw_s2": "动作清晰", "feeling_s2": "懂了"},
                {"id": "curious_adjacent", "choice_s2": "stay", "moment_s2": None, "n_leave_s2_add": 14, "saw_s2": "反转", "feeling_s2": "留"},
                {"id": "cold_fast_swiper", "choice_s2": "already_left", "moment_s2": None, "n_leave_s2_add": 10, "saw_s2": "", "feeling_s2": ""},
            ],
            "atomic_signals": atoms,
            "viewer_gut": {"impulse": "stay", "impulse_moment_s": None},
            "grounded_observation": {"seen_fact": "动作展开", "heard_fact": ""},
            "recognized_known_work": False,
            "confidence": "medium",
        }, ensure_ascii=False)
        res = sem.parse_w2_and_merge(w2_ok, locked, has_audible=False, model_id="m", model_version="v", provider="doubao", can_hear_audio=False, preset="target_pool", perception=None)
        core = [s for s in res["viewer_seats"] if s["id"] == "core_sound_on"][0]
        self.assertAlmostEqual(core["p_leave_s1"], 20.0, places=2)
        self.assertAlmostEqual(core["p_leave_s2_given_s1"], 15.0, places=2)
        self.assertAlmostEqual(core["cum_leave_2s_pct"], 32.0, places=2)

        # Invalid: n_leave_s2_add=85 > n_rem_s1=80 MUST raise ValueError!
        bad_doc = json.loads(w2_ok)
        bad_doc["seats_s2"][0]["n_leave_s2_add"] = 85
        with self.assertRaises(ValueError):
            sem.parse_w2_and_merge(json.dumps(bad_doc), locked, has_audible=False, model_id="m", model_version="v", provider="doubao", can_hear_audio=False, preset="target_pool", perception=None)

    def test_05_decouple_atomic_false_runs_legacy_3_call_mode(self):
        atoms = {k: 1 for k in sem.ATOMIC_HOOK_KEYS + sem.ATOMIC_RISK_KEYS}
        w1_s = json.dumps({"seats": [
            {"id": sid, "choice_s1": "stay", "moment_s1": None, "n_leave_s1": 20, "saw_s1": "灰屏", "feeling_s1": "一般"}
            for sid in sem.SOUND_ON_SEAT_IDS
        ]}, ensure_ascii=False)
        w1_m = json.dumps({"seats": [
            {"id": "commute_muted", "choice_s1": "stay", "moment_s1": None, "n_leave_s1": 20, "saw_s1": "灰屏", "feeling_s1": "一般"}
        ]}, ensure_ascii=False)
        w2 = json.dumps({
            "seats_s2": [
                {"id": sid, "choice_s2": "stay", "moment_s2": None, "n_leave_s2_add": 10, "saw_s2": "变化", "feeling_s2": "留"}
                for sid in sem.SEAT_IDS_5
            ],
            "atomic_signals": atoms,
            "viewer_gut": {"impulse": "stay", "impulse_moment_s": None},
            "grounded_observation": {"seen_fact": "灰屏", "heard_fact": ""},
            "recognized_known_work": False,
            "confidence": "medium",
        }, ensure_ascii=False)
        calls = []

        class FakeResp:
            def __init__(self, txt):
                self._b = json.dumps({"model": "stub-v3", "choices": [{"message": {"content": txt}}]}).encode("utf8")
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return self._b[:n]

        def fake_post(req, timeout=90):
            body = json.loads(req.data.decode("utf8"))
            txt = " ".join(p.get("text", "") for p in body["messages"][0]["content"] if p.get("type") == "text")
            calls.append(txt)
            if "严格第 1 秒静音盲看" in txt:
                return FakeResp(w1_m)
            if "严格第 1 秒盲看" in txt:
                return FakeResp(w1_s)
            return FakeResp(w2)

        with patch.dict(os.environ, {"ARK_API_KEY": "ark-unit"}, clear=False), \
             patch.object(sem, "_post", side_effect=fake_post):
            res = sem.run_semantic_challenger(
                ROOT / "examples/two.mp4", allow_external_api=True, provider="doubao",
                model_id="ep-01", protocol="two_window", decouple_atomic=False,
            )
        self.assertEqual(len(calls), 3)
        self.assertEqual(res["api_calls_count"], 3)

    def test_06_early_glance_blinding_at_05s_and_180px_thumb(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            a = _make_movie(tmp, "eg_a", first=2.0, first_color="gray", tail="blue", size="320x180")
            b = _make_movie(tmp, "eg_b", first=0.55, first_color="gray", tail="red", size="320x180")
            ba = sem.extract_semantic_bundle(a, tmp / "ba", provider="doubao", model_id="m", protocol="two_window", early_glance_mode=True)
            bb = sem.extract_semantic_bundle(b, tmp / "bb", provider="doubao", model_id="m", protocol="two_window", early_glance_mode=True)
            self.assertEqual(ba["window1_media_sha256"], bb["window1_media_sha256"])
            self.assertEqual(ba["window1_probe_sound"], bb["window1_probe_sound"])
            thumb = ba.get("thumb_180")
            self.assertIsNotNone(thumb)
            self.assertTrue(Path(thumb).is_file())
            self.assertEqual(Path(thumb).name, "f_thumb_00.jpg")
            self.assertEqual(_jpeg_width(Path(thumb)), 180)

    def test_07_behavior_gates_validation_and_cohort_llm_only(self):
        base = {k: 1 for k in sem.ATOMIC_HOOK_KEYS + sem.ATOMIC_RISK_KEYS}
        with self.assertRaises(ValueError):
            sem.score_atomic_signals(base, enable_behavior_gates=True)
        full = dict(base, b1_weak_first_eye_order=2, b2_no_unfinished_stake=1, b3_window_tail_stamp=0)
        perc = {
            "visual": {"dark_opening": True, "static_trap": True, "cut_overload": False},
            "audio": {"dead_air_opening": False, "weak_audio_opening": False},
        }
        out = sem.score_atomic_signals(full, perception=perc, enable_behavior_gates=True)
        self.assertTrue(out["behavior_gates_enabled"])
        self.assertIn("cohort_llm_only", out)
        self.assertGreater(out["l1_penalty_pp"], 0.0)
        self.assertLess(out["cohort_llm_only"]["core_match"], out["cohort"]["core_match"])


class V08RoomAndHtmlContracts(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.server = room.HTTPServer(("127.0.0.1", 0), room.Room)
        self.server.db_path = Path(td.name) / "v08.sqlite"
        self.server.host = "127.0.0.1:" + str(self.server.server_port)
        self.addCleanup(self.server.server_close)
        th = threading.Thread(target=self.server.serve_forever, daemon=True)
        th.start()
        self.addCleanup(th.join, 5)
        self.addCleanup(self.server.shutdown)

    def req(self, method: str, path: str, body=b"", *, token=None, origin=None, content_type=None, fields=None):
        conn = HTTPConnection(self.server.host, timeout=60)
        try:
            headers = {}
            if token is not False:
                headers["X-Room"] = room.TOKEN if token is None else token
            if origin is not False:
                headers["Origin"] = ("http://" + self.server.host) if origin is None else origin
            if fields:
                headers["X-Fields"] = urlencode(fields)
            if content_type:
                headers["Content-Type"] = content_type
            conn.request(method, path, body, headers)
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def test_08_session_key_ram_only_and_health_contract(self):
        payload = json.dumps({"provider": "deepseek", "key": "testval-9988"}).encode("utf8")
        # 403 without token
        self.assertEqual(self.req("POST", "/session-key", payload, token=False, content_type="application/json")[0], 403)
        # 400 on whitespace / newline
        for bad_k in ("abc def", "abc\ndef", ""):
            bp = json.dumps({"provider": "deepseek", "key": bad_k}).encode("utf8")
            self.assertEqual(self.req("POST", "/session-key", bp, content_type="application/json")[0], 400)
        # Set RAM-only key without modifying os.environ
        with patch.dict(os.environ, {}, clear=True):
            code, raw = self.req("POST", "/session-key", payload, content_type="application/json")
            self.assertEqual(code, 200, raw)
            self.assertEqual(json.loads(raw)["session_providers"], ["deepseek"])
            self.assertNotIn("DEEPSEEK_API_KEY", os.environ)
            # /providers keeps EXACT 4 keys
            code, prow = self.req("POST", "/providers")
            self.assertEqual(code, 200)
            pinfo = json.loads(prow)
            self.assertEqual(set(pinfo["deepseek"]), {"base", "env", "model", "ready"})
            self.assertTrue(pinfo["deepseek"]["ready"])
            self.assertNotIn("testval-9988", prow.decode("utf8"))
            # /health lists session_providers
            code, hrow = self.req("POST", "/health")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(hrow)["session_providers"], ["deepseek"])
            # Clear
            cp = json.dumps({"provider": "deepseek", "clear": True}).encode("utf8")
            code, crow = self.req("POST", "/session-key", cp, content_type="application/json")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(crow)["session_providers"], [])
            self.assertFalse(json.loads(crow)["ready"])

    def test_09_anchors_crud_validation_and_raw_video_not_kept(self):
        video = (ROOT / "examples/two.mp4").read_bytes()
        # 403 without X-Room
        self.assertEqual(self.req("GET", "/anchors?series=main", token=False)[0], 403)
        for _ in range(3):
            self.assertEqual(self.req("POST", "/anchors", video, token=False, fields={"series": "main", "slot": "low", "ext": "mp4", "actual_2s_pct": "24.5"})[0], 403)
        # Reject sample & out-of-range pct
        self.assertEqual(self.req("POST", "/anchors", video, fields={"series": "sample", "slot": "low", "ext": "mp4", "actual_2s_pct": "24.5"})[0], 400)
        self.assertEqual(self.req("POST", "/anchors", video, fields={"series": "main", "slot": "low", "ext": "mp4", "actual_2s_pct": "120"})[0], 400)
        # Valid POST
        code, raw = self.req("POST", "/anchors", video, fields={"series": "main", "slot": "low", "ext": "mp4", "actual_2s_pct": "24.5"})
        self.assertEqual(code, 200, raw)
        body = json.loads(raw)
        self.assertEqual(body["low"]["actual_2s_pct"], 24.5)
        self.assertEqual(len(body["low"]["frames"]), 3)
        self.assertTrue(all(f.startswith("data:image/jpeg;base64,") for f in body["low"]["frames"]))
        self.assertIsNone(body["high"])
        # Ensure raw .mp4 was NOT persisted under anchors/
        anc_root = self.server.db_path.parent / "anchors"
        saved_files = [p for p in anc_root.rglob("*") if p.is_file()]
        self.assertEqual(len(saved_files), 1)
        self.assertEqual(saved_files[0].name, "meta.json")
        # GET
        code, graw = self.req("GET", "/anchors?series=main", origin=False)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(graw)["low"]["actual_2s_pct"], 24.5)
        # DELETE
        code, draw = self.req("DELETE", "/anchors?series=main&slot=low")
        self.assertEqual(code, 200)
        self.assertIsNone(json.loads(draw)["low"])

    def test_10_room_html_zero_xss_in_banners_and_https_practice_flag(self):
        html = (ROOT / "room.html").read_text(encoding="utf8")
        self.assertIn("const canLocalPractice=", html)
        self.assertIn("padding:0", html.split("input[type=checkbox]{", 1)[1].split("}", 1)[0])
        self.assertIn("flex:0 0 18px", html.split("input[type=checkbox]{", 1)[1].split("}", 1)[0])
        # v0.8.7 restored the standalone diagnostic Compare tab (选片排雷); verify it is wired and innerHTML-free.
        self.assertIn('id="tabCompare"', html)
        self.assertIn('id="compareWorkspace"', html)
        self.assertNotIn("innerHTML", html.split("View 3 Controller:", 1)[1])
        uob = html.split("function updateOfficialBanner(", 1)[1].split("if($('useAiScore'))", 1)[0]
        rmb = html.split("function renderMathBreakdown(", 1)[1].split("function renderRealSeatsGrid(", 1)[0]
        self.assertNotIn("innerHTML", uob)
        self.assertNotIn("innerHTML", rmb)

    def test_11_dual_anchor_math_grading_and_scope_stability(self):
        atoms = {k: 1 for k in sem.ATOMIC_HOOK_KEYS + sem.ATOMIC_RISK_KEYS}
        seats = [
            {"id": sid, "role": sid, "action": "stay", "choice_s1": "stay", "choice_s2": "stay",
             "moment_s": None, "saw_or_heard": "画面清晰", "feeling": "还行", "n_leave_s1": 15, "n_leave_s2_add": 10}
            for sid in sem.SEAT_IDS_5
        ]
        doc = {
            "atomic_signals": atoms, "viewer_seats": seats, "recognized_known_work": False,
            "viewer_gut": {"impulse": "stay", "impulse_moment_s": None},
            "grounded_observation": {"seen_fact": "画面清晰", "heard_fact": ""},
            "anchor_relative_tier": "between",
            "anchor_reason": "节奏介于两条之间",
        }
        refs = [
            {"role": "low", "actual_2s_pct": 24.0, "frames_b64": ["AA=="], "timestamps_s": [0.04], "digest": "d1"},
            {"role": "high", "actual_2s_pct": 44.0, "frames_b64": ["BB=="], "timestamps_s": [0.04], "digest": "d2"},
        ]
        plain = sem.parse_semantic_response(json.dumps(doc), False, "m", "v1", provider="doubao", can_hear_audio=False)
        anchored = sem.parse_semantic_response(json.dumps(doc), False, "m", "v1", provider="doubao", can_hear_audio=False, anchor_refs=refs)
        ag = anchored["anchor_grading"]
        self.assertTrue(ag["applied"])
        self.assertEqual(ag["tier"], "between")
        self.assertAlmostEqual(ag["anchor_mapped_pct"], 34.0, places=2)
        expected_blend = round(0.5 * ag["unanchored_hybrid_pct"] + 0.5 * 34.0, 1)
        self.assertAlmostEqual(anchored["semantic_pct"], expected_blend, places=1)
        self.assertAlmostEqual(anchored["unanchored_semantic_pct"], plain["semantic_pct"], places=1)
        # P0-1 + Bug B: swapping anchor_digests keeps anchor_mode=True calibration scope identical,
        # while anchor_mode=False (unanchored) stays strictly isolated from anchored!
        h_a = sem.compute_semantic_config_hash("m", provider="doubao", anchor_digests=["a1", "a2"])
        h_b = sem.compute_semantic_config_hash("m", provider="doubao", anchor_digests=["b1", "b2"])
        s_anc_1 = sem.compute_semantic_config_hash("m", provider="doubao", anchor_digests=None, anchor_mode=True)
        s_unanc = sem.compute_semantic_config_hash("m", provider="doubao", anchor_digests=None, anchor_mode=False)
        self.assertNotEqual(h_a, h_b)
        self.assertNotEqual(s_anc_1, s_unanc)
        # P1-2: math_breakdown.hybrid_pct stays unanchored, post_anchor_pct holds blended!
        self.assertAlmostEqual(anchored["math_breakdown"]["hybrid_pct"], ag["unanchored_hybrid_pct"], places=2)
        self.assertAlmostEqual(anchored["math_breakdown"]["post_anchor_pct"], ag["post_anchor_pct"], places=2)
        # P1-3: inverted low >= high anchor is rejected!
        inv_refs = [
            {"role": "low", "actual_2s_pct": 55.0, "frames_b64": ["AA=="], "timestamps_s": [0.04]},
            {"role": "high", "actual_2s_pct": 22.0, "frames_b64": ["BB=="], "timestamps_s": [0.04]},
        ]
        self.assertEqual(sem._normalize_anchor_refs(inv_refs), [])
        # v0.8.5: enable_behavior_gates=True is centered at midpoint b=1 (0.0 pp); b=0 gives -3.0 pp, b=2 gives +3.0 pp.
        off = sem.score_atomic_signals(atoms, enable_behavior_gates=False)
        on_mid = sem.score_atomic_signals(dict(atoms, b1_weak_first_eye_order=1, b2_no_unfinished_stake=1, b3_window_tail_stamp=1), enable_behavior_gates=True)
        on_zero = sem.score_atomic_signals(dict(atoms, b1_weak_first_eye_order=0, b2_no_unfinished_stake=0, b3_window_tail_stamp=0), enable_behavior_gates=True)
        on_two = sem.score_atomic_signals(dict(atoms, b1_weak_first_eye_order=2, b2_no_unfinished_stake=2, b3_window_tail_stamp=2), enable_behavior_gates=True)
        self.assertEqual(off["cohort"], on_mid["cohort"])
        self.assertLess(on_zero["cohort"]["core_match"], off["cohort"]["core_match"])
        self.assertGreater(on_two["cohort"]["core_match"], off["cohort"]["core_match"])

    def test_12_adaptive_component_blend_and_cold_start_isolation(self):
        import calibration as cal
        import sqlite3
        # n < 5 stays at 70/30
        small = cal.adaptive_component_blend(40.0, 20.0, [(40.0, 20.0, 20.0)] * 4)
        self.assertFalse(small["gate_active"])
        self.assertAlmostEqual(small["w_atomic"], 0.70, places=3)
        # n = 8 where seats_only is exact and atomic is +12pp off -> gate activates and shifts weight toward seats
        triples = [(y + 12.0, y, y) for y in (26.0, 30.0, 28.0, 34.0, 31.0, 29.0, 33.0, 27.0)]
        big = cal.adaptive_component_blend(42.0, 30.0, triples)
        self.assertTrue(big["gate_active"], big)
        self.assertLess(big["w_atomic"], 0.60)
        self.assertLess(big["adopted_pct"], big["default_pct"])
        # POST /cold-start must NOT create/write SQLite log
        payload = json.dumps({"series": "cs_test", "rates": [28.0, 31.0, 35.0]}).encode("utf8")
        code, raw = self.req("POST", "/cold-start", payload, content_type="application/json")
        self.assertEqual(code, 200, raw)
        body = json.loads(raw)
        self.assertEqual(body["cold_start_rates"], [28.0, 31.0, 35.0])
        self.assertEqual(body["cold_start_median"], 31.0)
        self.assertFalse(self.server.db_path.exists())

    def test_13_error_memory_note_zero_free_text_leak(self):
        import datetime as dt
        import opening as op
        t0 = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
        now = dt.datetime(2026, 2, 1, tzinfo=dt.timezone.utc)
        secret_marker = "PRIVATE_TITLE_DO_NOT_LEAK_7741"
        cards = {
            "c1": {"series": "s1", "model": op.MODEL, "opening": "op1", "semantic": {
                "provider": "doubao", "audience_preset": "target_pool", "semantic_pct": 20.0,
                "model_version": "v1", "config_hash": "cfg1",
                "recognized_known_work": False, "seen_fact": secret_marker,
                "atomic_signals": {"hook_score_10": 9, "friction_score_10": 1},
            }},
            "c2": {"series": "s1", "model": op.MODEL, "opening": "op2", "semantic": {
                "provider": "doubao", "audience_preset": "target_pool", "semantic_pct": 30.0,
                "model_version": "v1", "config_hash": "cfg1",
                "recognized_known_work": False, "seen_fact": secret_marker,
                "atomic_signals": {"hook_score_10": 7, "friction_score_10": 3},
            }},
        }
        obs = {
            "c1": {"actual": 32.0, "published": t0.isoformat(), "captured": (t0 + dt.timedelta(days=1)).isoformat(), "entered": (t0 + dt.timedelta(days=1)).isoformat()},
            "c2": {"actual": 30.5, "published": (t0 + dt.timedelta(days=2)).isoformat(), "captured": (t0 + dt.timedelta(days=3)).isoformat(), "entered": (t0 + dt.timedelta(days=3)).isoformat()},
        }
        note = op._build_error_memory_note(cards, obs, "s1", now, provider="doubao", preset="target_pool")
        self.assertIn("20.0%", note)
        self.assertIn("32.0%", note)
        self.assertNotIn(secret_marker, note)
        # Mixed model_version or config_hash MUST NOT be combined (P0-2)
        mixed = json.loads(json.dumps(cards))
        mixed["c2"]["semantic"]["model_version"] = "v2"
        self.assertEqual(op._build_error_memory_note(mixed, obs, "s1", now, provider="doubao", preset="target_pool"), "")
        mixed_cfg = json.loads(json.dumps(cards))
        mixed_cfg["c2"]["semantic"]["config_hash"] = "cfg2"
        self.assertEqual(op._build_error_memory_note(mixed_cfg, obs, "s1", now, provider="doubao", preset="target_pool"), "")

    def test_14_v082_rubric_broad_direct_prob_and_anchor_default_off(self):
        rubric = sem._atomic_rubric_text(False)
        self.assertNotIn("小众黑话", rubric)
        self.assertIn("解码失败给 0", rubric)
        for bad in ("24%–48%", "24%-48%", "24%~48%"):
            self.assertNotIn(bad, rubric)
            self.assertNotIn(bad, sem.SEMANTIC_PROMPT)
        self.assertIn("action 必须严格等于 choice_s2", sem.SEMANTIC_PROMPT)
        p_nf = sem.prompt_for_provider("doubao", seat_scale_mode="natural_freq")
        p_dp = sem.prompt_for_provider("doubao", seat_scale_mode="direct_prob")
        self.assertIn("n_leave_s1", p_nf)
        self.assertNotIn("p_leave_s1", p_nf)
        self.assertIn("p_leave_s1", p_dp)
        self.assertIn("p_leave_s2_given_s1", p_dp)
        self.assertNotIn("n_leave_s1", p_dp)
        self.assertNotIn("n_leave_s2_add", p_dp)
        # Config hash must separate natural_freq vs direct_prob; two_window+direct_prob must fail loudly
        h_nf = sem.compute_semantic_config_hash("m", provider="doubao", protocol="single_pass", seat_scale_mode="natural_freq")
        h_dp = sem.compute_semantic_config_hash("m", provider="doubao", protocol="single_pass", seat_scale_mode="direct_prob")
        self.assertNotEqual(h_nf, h_dp)
        with self.assertRaises(ValueError):
            sem.compute_semantic_config_hash("m", provider="doubao", protocol="two_window", seat_scale_mode="direct_prob")
        # Strict expected_scale_mode enforcement (no silent scale swap)
        atoms = {k: 1 for k in sem.ATOMIC_HOOK_KEYS + sem.ATOMIC_RISK_KEYS}
        base_doc = {
            "atomic_signals": atoms, "recognized_known_work": False,
            "viewer_gut": {"impulse": "stay", "impulse_moment_s": None},
            "grounded_observation": {"seen_fact": "画面清晰", "heard_fact": ""},
        }
        seats_dp = [
            {"id": sid, "role": sid, "action": "stay", "choice_s1": "stay", "choice_s2": "stay",
             "moment_s": None, "saw_or_heard": "清晰", "feeling": "还行", "p_leave_s1": 20, "p_leave_s2_given_s1": 15}
            for sid in sem.SEAT_IDS_5
        ]
        seats_nf = [
            {"id": sid, "role": sid, "action": "stay", "choice_s1": "stay", "choice_s2": "stay",
             "moment_s": None, "saw_or_heard": "清晰", "feeling": "还行", "n_leave_s1": 20, "n_leave_s2_add": 12}
            for sid in sem.SEAT_IDS_5
        ]
        ok_dp = sem.parse_semantic_response(json.dumps({**base_doc, "viewer_seats": seats_dp}), False, "m", "v1", provider="doubao", can_hear_audio=False, expected_scale_mode="direct_prob")
        self.assertAlmostEqual(ok_dp["viewer_seats"][0]["cum_leave_2s_pct"], 32.0, places=2)
        with self.assertRaises(ValueError):
            sem.parse_semantic_response(json.dumps({**base_doc, "viewer_seats": seats_nf}), False, "m", "v1", provider="doubao", can_hear_audio=False, expected_scale_mode="direct_prob")
        with self.assertRaises(ValueError):
            sem.parse_semantic_response(json.dumps({**base_doc, "viewer_seats": seats_dp}), False, "m", "v1", provider="doubao", can_hear_audio=False, expected_scale_mode="natural_freq")
        # Dual-anchor checkbox MUST remain opt-in (default OFF)
        html = (ROOT / "room.html").read_text(encoding="utf8")
        fn_body = html.split("function syncAnchorUseRow(){", 1)[1].split("function renderColdStart(){", 1)[0]
        self.assertNotIn("chk.checked=true", fn_body)

    def test_15_gemini_4_hydrogen_default_and_no_temperature(self):
        self.assertEqual(sem.DEFAULT_SEMANTIC_MODEL, "gemini-4-hydrogen")
        self.assertEqual(sem.PROVIDER_DEFAULTS["gemini"]["model"], "gemini-4-hydrogen")
        seen_cfgs: list[dict] = []

        class FakeResp:
            text = "{}"
            model_version = "gemini-4-hydrogen"

        class FakeClient:
            class models:
                @staticmethod
                def generate_content(**kw):
                    seen_cfgs.append(kw["config"])
                    return FakeResp()

        fake_types = type("T", (), {"GenerateContentConfig": staticmethod(lambda **kw: kw)})
        for mid in ("gemini-4-hydrogen", "models/gemini-4-hydrogen", "gemini-3.8-flash"):
            seen_cfgs.clear()
            sem._call_gemini_parts(FakeClient(), fake_types, mid, ["hi"])
            self.assertEqual(seen_cfgs, [{"response_mime_type": "application/json"}])
        seen_cfgs.clear()
        sem._call_gemini_parts(FakeClient(), fake_types, "gemini-legacy-custom", ["hi"])
        self.assertEqual(seen_cfgs, [{"response_mime_type": "application/json", "temperature": 0.1}])

        # Provenance hash normalizes temperature to None on Gemini 4, keeps temperature distinct on Doubao
        self.assertEqual(
            sem.compute_semantic_config_hash("gemini-4-hydrogen", provider="gemini", temperature=0.1),
            sem.compute_semantic_config_hash("gemini-4-hydrogen", provider="gemini", temperature=0.9),
        )
        self.assertNotEqual(
            sem.compute_semantic_config_hash("doubao-seed-2-2-turbo-261215", provider="doubao", temperature=0.1),
            sem.compute_semantic_config_hash("doubao-seed-2-2-turbo-261215", provider="doubao", temperature=0.9),
        )

        # 404 hint must not recommend deprecated gemini-2.5-flash
        class MissingClient:
            class models:
                @staticmethod
                def generate_content(**kw):
                    raise RuntimeError("404 NOT_FOUND")

        with self.assertRaises(ValueError) as ctx:
            sem._call_gemini_parts(MissingClient(), fake_types, "gemini-missing", ["hi"])
        self.assertIn("gemini-4-hydrogen", str(ctx.exception))
        self.assertNotIn("gemini-2.5-flash", str(ctx.exception))

        html = (ROOT / "room.html").read_text(encoding="utf8")
        self.assertIn("gemini:{label:'Google Gemini API',short:'Gemini',model:'gemini-4-hydrogen'", html)

    def test_16_v083_round35_p0_p1_contracts(self):
        import datetime as dt
        import sqlite3
        from types import SimpleNamespace as NS
        import media as media_mod
        import opening as op

        # P0-5: single source of truth defaults & adaptive_blend bypass
        self.assertEqual(sem.PUBLIC_DEFAULT_CONFIG["protocol"], "single_pass")
        self.assertEqual(sem.PUBLIC_DEFAULT_CONFIG["seat_scale_mode"], "direct_prob")
        self.assertEqual(sem.PUBLIC_DEFAULT_CONFIG["scalar_mode"], "atomic_shrunk")
        self.assertEqual(sem.PUBLIC_DEFAULT_CONFIG["seats_scalar_weight"], 0.0)
        self.assertFalse(sem.PUBLIC_DEFAULT_CONFIG["history_in_prompt"])
        self.assertFalse(sem.PUBLIC_DEFAULT_CONFIG["use_dual_anchors"])
        self.assertEqual(sem.DEFAULT_PROTOCOL, "single_pass")
        self.assertEqual(sem.DEFAULT_SEAT_SCALE_MODE, "direct_prob")
        self.assertEqual(sem.DEFAULT_SCALAR_MODE, "atomic_shrunk")
        # Shrinkage helper + clip flag
        s_mid, c_mid = sem.shrink_cold_start_atomic(35.0)
        self.assertEqual((s_mid, c_mid), (35.0, False))
        s_lo, c_lo = sem.shrink_cold_start_atomic(15.0)
        self.assertEqual((s_lo, c_lo), (30.0, True))
        s_hi, c_hi = sem.shrink_cold_start_atomic(55.0)
        self.assertEqual((s_hi, c_hi), (40.0, True))
        # adaptive_component_blend bypassed when allow_adaptive_blend=False
        triples = [(y + 12.0, y, y) for y in (26.0, 30.0, 28.0, 34.0, 31.0, 29.0, 33.0, 27.0)]
        lc = op._compute_semantic_loop_calibration(
            35.0, {"atomic_prior_pct": 42.0, "seats_only_pct": 30.0}, False,
            [(35.0, y) for _, _, y in triples], triples, "sk1", allow_adaptive_blend=False,
        )
        self.assertNotIn("adaptive_blend", lc)

        # P0-1: official_errors=0 => primary_mae.primary=0 & drift=None; revoked uses official
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
        demo = ROOT / "examples/demo.mp4"
        ev = media_mod.inspect_opening(demo)
        now = dt.datetime(2026, 4, 1, 12, 0, tzinfo=dt.timezone.utc)
        rec_base = dict(
            provider="doubao", model="m1", model_version="v1", audience_preset="target_pool",
            audience_label="精准垂类池", protocol="single_pass", preprocessing=sem.SEMANTIC_PREPROCESSING,
            config_hash="cfg1", semantic_pct=36.0, semantic_band=[29.5, 36.0, 42.5],
            recognized_known_work=False, confidence="medium", viewer_impulse="hesitate",
            aggregation_source="visionreward_atomic_shrunk", scalar_mode="atomic_shrunk", seats_scalar_weight=0.0,
        )
        for i in range(6):
            src = op.digest(f"p01s{i}".encode())
            oph = op.digest(f"p01o{i}".encode())
            t = now + dt.timedelta(days=i * 2)
            card = op.predict(conn, "s_p01", dict(ev, source=src, opening=oph), t, semantic=dict(rec_base, source=src, opening=oph))
            pub = t + dt.timedelta(minutes=2)
            cap = pub + dt.timedelta(days=1)
            with patch.object(op, "source_hash", return_value=src):
                op.settle(conn, NS(card=card["card"], series="s_p01", confirm_native_organic=True, jump=36.0,
                                   post=str(50000 + i), video=demo, published=pub.isoformat(), captured=cap.isoformat()),
                          cap + dt.timedelta(minutes=1))
        # Revoked ticket must report official_pct (36.0), not local primary
        rsrc = op.digest(b"p01sr")
        roph = op.digest(b"p01or")
        rt = now + dt.timedelta(days=20)
        rcard = op.predict(conn, "s_p01", dict(ev, source=rsrc, opening=roph), rt, semantic=dict(rec_base, source=rsrc, opening=roph))
        op.revoke(conn, "s_p01", rcard["card"], "unpublished", rt + dt.timedelta(minutes=1))
        st = op.status(conn, "s_p01", rt + dt.timedelta(minutes=2))
        self.assertEqual(st["paired_mae_pp"]["primary"], 0.0)
        self.assertEqual(st["paired_mae_pp"]["official"], 0.0)
        self.assertGreater(st["paired_mae_pp"]["local_primary"], 0.0)
        self.assertIsNone(st["drift_check"])
        self.assertEqual(st["revoked_cards"][0]["tool_forecast_pct"], 36.0)
        self.assertEqual(st["revoked_cards"][0]["official_forecast_pct"], 36.0)

        # P0-3: strict allowlist + reweight ancestor scrub (strip & drop)
        for mode in ("strip", "drop"):
            c2 = sqlite3.connect(":memory:")
            c2.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
            mk = "SECRET_LEAK_XYZ_99"
            sr = dict(rec_base, source=ev["source"], opening=ev["opening"],
                      scenario_points={"target_pool": 36.0, "cold_broad": 39.0},
                      scenarios={"target_pool": [29.5, 36.0, 42.5], "cold_broad": [32.5, 39.0, 45.5]},
                      seen_fact=mk, memory_summary=mk,
                      anchor_grading={"applied": False, "reason": mk},
                      viewer_seats=[{"id": "core_sound_on", "role": "c", "action": "stay", "saw_or_heard": mk}])
            a = op.predict(c2, "s_sc", ev, now, preview=True, semantic=sr)
            b = op.reweight_preview(c2, "s_sc", a["preview_token"], "cold_broad", now)
            op.lock_from_preview(c2, "s_sc", b["preview_token"], now, include_semantic=(mode != "drop"), strip_semantic_text=(mode == "strip"))
            self.assertTrue(all(mk not in r[0] for r in c2.execute("SELECT payload FROM log")))
            self.assertTrue(all(mk not in r[0] for r in c2.execute("SELECT payload FROM previews")))
            c2.close()

        # P0-4: future splice at t=1.0s (video + audio) invariance
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            v0 = tp / "v0.mkv"
            v1 = tp / "v1.mkv"
            for out_p, mod in ((v0, False), (v1, True)):
                vf = "testsrc2=s=160x120:r=25:d=2.2" + (",negate=enable='gte(t,1)'" if mod else "")
                af = "aevalsrc='if(gte(n,48000),0.7*sin(2*PI*960*t+1),0)':s=48000:d=2.2" if mod else "aevalsrc=0:s=48000:d=2.2"
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", vf,
                                "-f", "lavfi", "-i", af, "-c:v", "ffv1", "-c:a", "pcm_s16le", str(out_p)],
                               check=True, timeout=30)
            b0 = sem.extract_semantic_bundle(v0, tp / "o0", provider="doubao", protocol="two_window")
            b1 = sem.extract_semantic_bundle(v1, tp / "o1", provider="doubao", protocol="two_window")
            self.assertEqual(b0["window1_media_sha256"], b1["window1_media_sha256"])
            self.assertEqual(b0["window1_probe_sound"], b1["window1_probe_sound"])
            self.assertEqual(b0["window1_probe_muted"], b1["window1_probe_muted"])

        # P1: strict integer natural_freq, moment_s < 2.0, 1.999 -> 1.99, s2 swipe needs moment, unit formula, key prefix guard
        with self.assertRaises(ValueError):
            sem._validate_seat_item(dict(action="swipe", choice_s1="stay", choice_s2="swipe", moment_s=1.5, n_leave_s1=12.5, n_leave_s2_add=2),
                                    default_role="r", seat_id="core_sound_on", seat_sound="on", seat_can_hear=True, strict=True, expected_scale_mode="natural_freq")
        for bad_t in (None, 2.0):
            with self.assertRaises(ValueError):
                sem._validate_seat_item(dict(action="swipe", choice_s1="stay", choice_s2="swipe", moment_s=bad_t, n_leave_s1=12, n_leave_s2_add=2),
                                        default_role="r", seat_id="core_sound_on", seat_sound="on", seat_can_hear=True, strict=True, expected_scale_mode="natural_freq")
        ok_m = sem._validate_seat_item(dict(action="swipe", choice_s1="stay", choice_s2="swipe", moment_s=1.999, n_leave_s1=12, n_leave_s2_add=2),
                                       default_role="r", seat_id="core_sound_on", seat_sound="on", seat_can_hear=True, strict=True, expected_scale_mode="natural_freq")
        self.assertEqual(ok_m["moment_s"], 1.99)
        self.assertIn("(100 - p1)", sem.prompt_for_provider("doubao", seat_scale_mode="direct_prob"))
        for bad_id in ("AQ.fakekey123", "ark-fakekey123"):
            with self.assertRaises(ValueError):
                sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", model_id=bad_id)
        with self.assertRaises(ValueError):
            sem.resolve_thinking_level("minimal", "gemini-4-hydrogen")
        # Dual-anchor online math grading paused across ALL providers/models on web /predict in v0.8.6 (39-A/B)
        for prov_f in (
            {"semantic_provider": "doubao", "semantic_base_url": "https://ark.cn-beijing.volces.com/api/v3"},
            {"semantic_provider": "gemini", "semantic_model": "gemini-decision-1"},
            {"semantic_provider": "gemini", "semantic_model": "gemini-4-hydrogen", "use_decision_scorer": "yes"},
        ):
            code, raw = self.req("POST", "/predict", (ROOT / "examples/two.mp4").read_bytes(),
                                 fields={"series": "s_blk", "ext": "mp4", "semantic": "yes", "allow_external_api": "yes",
                                         "use_dual_anchors": "yes", **prov_f})
            self.assertEqual(code, 400, prov_f)
            self.assertIn("暂停", raw.decode("utf8"))

    def test_17_gemini_decision_scorer_decoupled(self):
        # Continuous allowed ONLY when allow_continuous=True; generative default still rejects floats
        cont = {k: 1.5 for k in sem.ATOMIC_HOOK_KEYS} | {k: 0.5 for k in sem.ATOMIC_RISK_KEYS} | {k: 1.0 for k in sem.BEHAVIOR_GATE_KEYS}
        with self.assertRaises(ValueError):
            sem.score_atomic_signals(cont)
        ev_c = sem.score_atomic_signals(cont, allow_continuous=True)
        self.assertTrue(ev_c["continuous_calibrated"])
        self.assertAlmostEqual(ev_c["hook_score_10"], 7.5, places=2)
        self.assertAlmostEqual(ev_c["friction_score_10"], 2.5, places=2)
        # Standalone & decoupled config hash stays isolated from default generative Gemini
        h_gen = sem.compute_semantic_config_hash("gemini-4-hydrogen", provider="gemini")
        h_dec = sem.compute_semantic_config_hash("gemini-4-hydrogen", provider="gemini", use_decision_scorer=True)
        self.assertNotEqual(h_gen, h_dec)
        # Reject decision_scorer on non-gemini or two_window
        demo = ROOT / "examples/demo.mp4"
        with self.assertRaises(ValueError):
            sem.run_semantic_challenger(demo, allow_external_api=True, provider="doubao", use_decision_scorer=True)
        with self.assertRaises(ValueError):
            sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", protocol="two_window", use_decision_scorer=True)
        # Mocked end-to-end standalone & decoupled execution
        fake_seats = [
            {"id": sid, "role": sid, "action": "stay", "choice_s1": "stay", "choice_s2": "stay",
             "moment_s": None, "saw_or_heard": "画面清晰", "feeling": "还好", "p_leave_s1": 20, "p_leave_s2_given_s1": 15}
            for sid in sem.SEAT_IDS_5
        ]
        gen_json = json.dumps({
            "recognized_known_work": False, "confidence": "medium",
            "atomic_signals": {k: 0 for k in (*sem.ATOMIC_HOOK_KEYS, *sem.ATOMIC_RISK_KEYS)},
            "viewer_gut": {"impulse": "stay", "impulse_moment_s": None},
            "viewer_seats": fake_seats,
            "grounded_observation": {"seen_fact": "晴天", "heard_fact": ""},
            "edit_diagnosis": {"decision": "keep", "focus_second_s": None, "viewer_evidence": "清晰", "minimum_edit": "", "possible_tradeoff": ""},
        }, ensure_ascii=False)
        # 37-D: Patch at client creation boundary so this test passes in stdlib-only environments (no google-genai).
        fake_types = type("FT", (), {"Part": type("FP", (), {"from_bytes": staticmethod(lambda data, mime_type: (mime_type, len(data)))})})
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-dummy-key"}, clear=False), \
             patch.object(sem, "_create_gemini_client", return_value=(object(), fake_types)), \
             patch.object(sem, "_call_gemini_decision_1", return_value=cont), \
             patch.object(sem, "_call_gemini_parts", return_value=(gen_json, "gemini-4-hydrogen")):
            r_st = sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", model_id="gemini-decision-1", memory_note="SHOULD_NOT_APPLY")
            self.assertEqual(r_st["aggregation_source"], "decision_atomic_shrunk")
            self.assertEqual(r_st["api_calls_count"], 1)
            self.assertEqual(r_st["seat_count"], 0)
            self.assertFalse(r_st["memory_used"])
            self.assertIsNone(r_st["recognized_known_work"])
            self.assertFalse(r_st["recognition_checked"])
            self.assertEqual(r_st["confidence"], "score_only_unrated")
            self.assertIsNotNone(r_st.get("scorer_provenance"))
            self.assertIsNone(r_st.get("generator_provenance"))
            r_dc = sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", model_id="gemini-4-hydrogen", use_decision_scorer=True)
            self.assertEqual(r_dc["aggregation_source"], "decision_atomic_shrunk_with_seats")
            self.assertEqual(r_dc["api_calls_count"], 2)
            self.assertEqual(r_dc["seat_count"], 5)
            self.assertEqual(r_dc["confidence"], "medium")
            self.assertEqual(r_dc["scorer_provenance"]["model"], "gemini-decision-1")
            self.assertEqual(r_dc["generator_provenance"]["model_version"], "gemini-4-hydrogen")
            # Decoupled scalar MUST equal standalone decision-1 scalar (zero contamination from generative 0s!)
            self.assertEqual(r_dc["semantic_pct"], r_st["semantic_pct"])
            self.assertEqual(r_dc["atomic_raw_pct"], r_st["atomic_raw_pct"])
        # Missing google-genai SDK must raise a clear >=3.7.0 install message (37-D)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-dummy-key"}, clear=False), \
             patch.dict(sys.modules, {"google": None, "google.genai": None}):
            with self.assertRaises(ValueError) as ctx_sdk:
                sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", model_id="gemini-4-hydrogen")
            self.assertIn("google-genai>=3.7.0", str(ctx_sdk.exception))
            with self.assertRaises(ValueError) as ctx_sdk2:
                sem._call_gemini_decision_1("test-dummy-key", {"blind_clip": demo, "frames": [], "probe_text": ""}, timeout_s=10)
            self.assertIn("google-genai>=3.7.0", str(ctx_sdk2.exception))
        # Out-of-range continuous score must be rejected, not silently clamped (P1-2)
        bad_ans = {k: type("A", (), {"score": 1.0})() for k in sem.GEMINI_DECISION_QUESTIONS_13}
        bad_ans[next(iter(bad_ans))] = type("A", (), {"score": 2.5})()
        fake_cli = type("C", (), {"decisions": type("D", (), {"create": staticmethod(lambda **kw: type("R", (), {"answers": bad_ans})())})()})()
        with patch.object(sem, "_create_gemini_client", return_value=(fake_cli, None)):
            with self.assertRaises(ValueError):
                sem._call_gemini_decision_1("test-dummy-key", {"blind_clip": demo, "frames": [], "probe_text": ""}, timeout_s=10)
        # Parallel 1-side failure must raise loudly (no silent swap, no auto-retry)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-dummy-key"}, clear=False), \
             patch.object(sem, "_create_gemini_client", return_value=(object(), fake_types)), \
             patch.object(sem, "_call_gemini_decision_1", side_effect=ValueError("boom-dec")), \
             patch.object(sem, "_call_gemini_parts", return_value=(gen_json, "gemini-4-hydrogen")):
            with self.assertRaises(ValueError) as ctx_par:
                sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", model_id="gemini-4-hydrogen", use_decision_scorer=True)
            self.assertIn("静默换票", str(ctx_par.exception))

    def test_18_v084_round37_p0_contracts(self):
        import datetime as dt
        import sqlite3
        import media as media_mod
        import opening as op

        demo = ROOT / "examples/demo.mp4"
        ev = media_mod.inspect_opening(demo)
        now = dt.datetime(2026, 4, 1, 12, 0, tzinfo=dt.timezone.utc)
        seats = [
            {"id": sid, "role": "MODEL_ROLE_SENTINEL_99", "action": "stay", "choice_s1": "stay", "choice_s2": "stay",
             "moment_s": None, "saw_or_heard": "MODEL_SAW_SENTINEL_99", "feeling": "ok", "p_leave_s1": 90, "p_leave_s2_given_s1": 50}
            for sid in sem.SEAT_IDS_5
        ]
        valid_doc = {
            "recognized_known_work": False, "confidence": "medium",
            "atomic_signals": {k: 1 for k in (*sem.ATOMIC_HOOK_KEYS, *sem.ATOMIC_RISK_KEYS)},
            "viewer_gut": {"impulse": "stay"}, "viewer_seats": seats,
            "grounded_observation": {"seen_fact": "ok", "heard_fact": ""},
        }
        # 37-A: missing/null atomic_signals & missing/dup seat id rejected by default (no 95% fallback)
        for mutate in ("del_at", "null_at", "missing_id", "dup_id", "bad_seats_type"):
            d = json.loads(json.dumps(valid_doc))
            if mutate == "del_at":
                d.pop("atomic_signals")
            elif mutate == "null_at":
                d["atomic_signals"] = None
            elif mutate == "missing_id":
                d["viewer_seats"][0].pop("id")
            elif mutate == "dup_id":
                d["viewer_seats"][1]["id"] = d["viewer_seats"][0]["id"]
            elif mutate == "bad_seats_type":
                d["viewer_seats"] = "not-a-list"
            with self.assertRaises(ValueError, msg=mutate):
                sem.parse_semantic_response(json.dumps(d), False, "m", "v1", provider="doubao", can_hear_audio=False, expected_scale_mode="direct_prob")
        # P1-1: raw moment_s checked BEFORE rounding (w2 0.999 rejected, stay 0.42 rejected, w2 1.999 -> 1.99)
        for case, val, should_pass in (("w2_swipe", 0.999, False), ("w2_swipe", 1.0, True), ("w2_swipe", 1.999, True), ("w2_swipe", 2.0, False), ("stay", 0.42, False)):
            d = json.loads(json.dumps(valid_doc))
            if case == "w2_swipe":
                d["viewer_seats"][0].update(choice_s2="swipe", action="swipe", moment_s=val)
            else:
                d["viewer_seats"][0]["moment_s"] = val
            if should_pass:
                parsed = sem.parse_semantic_response(json.dumps(d), False, "m", "v1", provider="doubao", can_hear_audio=False, expected_scale_mode="direct_prob")
                self.assertEqual(parsed["viewer_seats"][0]["moment_s"], 1.99 if val == 1.999 else 1.0)
            else:
                with self.assertRaises(ValueError, msg=f"{case}={val}"):
                    sem.parse_semantic_response(json.dumps(d), False, "m", "v1", provider="doubao", can_hear_audio=False, expected_scale_mode="direct_prob")
        # 37-C: model role text stripped & reconstructed canonically; zero sentinel in log + all 4 preview rows
        parsed_ok = sem.parse_semantic_response(json.dumps(valid_doc), False, "m", "v1", provider="doubao", can_hear_audio=False, expected_scale_mode="direct_prob")
        self.assertNotIn("MODEL_ROLE_SENTINEL_99", parsed_ok["viewer_seats"][0]["role"])
        tampered = dict(parsed_ok, source=ev["source"], opening=ev["opening"], protocol="single_pass", preprocessing=sem.SEMANTIC_PREPROCESSING, config_hash="c")
        tampered["viewer_seats"] = [dict(s, role="INJECTED_ROLE_LEAK") for s in tampered["viewer_seats"]]
        tampered["math_breakdown"]["seat_rows"] = [dict(r, role="INJECTED_ROLE_LEAK") for r in tampered["math_breakdown"]["seat_rows"]]
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
        t = op.predict(conn, "s37", ev, now, preview=True, semantic=tampered)
        for pool in ("cold_broad", "breakout_wide", "target_pool"):
            t = op.reweight_preview(conn, "s37", t["preview_token"], pool, now)
        op.lock_from_preview(conn, "s37", t["preview_token"], now, strip_semantic_text=True)
        for tbl in ("log", "previews"):
            for (pay,) in conn.execute(f"SELECT payload FROM {tbl}"):
                self.assertNotIn("INJECTED_ROLE_LEAK", pay)
                self.assertNotIn("MODEL_SAW_SENTINEL_99", pay)
        # 37-A ledger contract check rejects scalar_mode/aggregation_source mismatch
        bad_sem = dict(parsed_ok, source=ev["source"], opening=ev["opening"], aggregation_source="seat_2window_hazards", scalar_mode="atomic_shrunk", semantic_pct=95.0)
        with self.assertRaises(ValueError):
            op.predict(conn, "s37b", ev, now, preview=True, semantic=bad_sem)
        # 37-B: memory hashes strictly distinct + preview cache refuses cross-memory reuse + official mode != ai_zero_shot
        with patch.object(sem, "_resolve_api_key", return_value="dummy"), \
             patch.object(sem, "_send_openai_compat_payload", return_value=(json.dumps(valid_doc), "v1", "a" * 64)):
            r0 = sem.run_semantic_challenger(demo, allow_external_api=True, provider="doubao")
            r1 = sem.run_semantic_challenger(demo, allow_external_api=True, provider="doubao", memory_note="MEM_A")
            r2 = sem.run_semantic_challenger(demo, allow_external_api=True, provider="doubao", memory_note="MEM_B")
        self.assertNotEqual(r0["config_hash"], r1["config_hash"])
        self.assertNotEqual(r1["config_hash"], r2["config_hash"])
        self.assertNotEqual(r0["calibration_scope_hash"], r1["calibration_scope_hash"])
        self.assertEqual(r1["calibration_scope_hash"], r2["calibration_scope_hash"])  # same policy bucket!
        self.assertNotEqual(r0["request_manifest_sha256"], r1["request_manifest_sha256"])
        p_mem = op.predict(conn, "s37m", ev, now, preview=True, semantic=r1)
        self.assertEqual(p_mem["official_forecast"]["predictor_mode"], "ai_memory_assisted")
        tok, cached = op._find_reusable_preview(conn, "s37m", ev["source"], ev["opening"], [], True, r0["model"], op._history_digest({}, {}, "s37m", now), provider="doubao", seat_scale_mode="direct_prob")
        self.assertIsNone(tok)
        self.assertIsNone(cached)

    def test_19_v085_round38_and_decision13_contracts(self):
        import datetime as dt
        import sqlite3
        import media as media_mod
        import opening as op
        demo = ROOT / "examples/demo.mp4"
        ev = media_mod.inspect_opening(demo)
        now = dt.datetime(2026, 4, 10, tzinfo=dt.timezone.utc)
        # 38-C: legacy_hybrid_70_30 + Decision MUST fail BEFORE creating any client (0 calls)
        called = []
        with patch.object(sem, "_create_gemini_client", side_effect=lambda *a, **k: called.append(1)):
            with self.assertRaises(ValueError):
                sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", model_id="gemini-4-hydrogen", use_decision_scorer=True, scalar_mode="legacy_hybrid_70_30")
            with self.assertRaises(ValueError):
                sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", model_id="gemini-decision-1", scalar_mode="legacy_hybrid_70_30")
        self.assertEqual(called, [])
        # 38-D: two_window rejects stay+moment_s1, p_leave_s1 fallback/mix, and p_leave_s2_given_s1 fallback/mix
        ids = sem.SEAT_IDS_5
        for bad_seat in (
            dict(id=ids[0], choice_s1="stay", moment_s1=0.42, n_leave_s1=20),
            dict(id=ids[0], choice_s1="stay", moment_s1=None, p_leave_s1=20),
            dict(id=ids[0], choice_s1="stay", moment_s1=None, n_leave_s1=20, p_leave_s1=20),
        ):
            payload = {"seats": [bad_seat] + [dict(id=k, choice_s1="stay", moment_s1=None, n_leave_s1=20) for k in ids[1:]]}
            with self.assertRaises(ValueError):
                sem.parse_w1_response(json.dumps(payload), ids, can_hear=False)
        good_w1 = sem.parse_w1_response(json.dumps({"seats": [dict(id=k, choice_s1="stay", moment_s1=None, n_leave_s1=20) for k in ids]}), ids, can_hear=False)
        base_w2 = {
            "recognized_known_work": False, "confidence": "medium",
            "atomic_signals": {k: 1 for k in (*sem.ATOMIC_HOOK_KEYS, *sem.ATOMIC_RISK_KEYS)},
            "viewer_gut": {"impulse": "stay"},
            "grounded_observation": {"seen_fact": "ok", "heard_fact": ""},
            "edit_diagnosis": {"decision": "keep"},
        }
        for bad_s2 in (
            dict(id=ids[0], choice_s2="stay", moment_s2=None, p_leave_s2_given_s1=50),
            dict(id=ids[0], choice_s2="stay", moment_s2=None, n_leave_s2_add=5, p_leave_s2_given_s1=50),
        ):
            d2 = dict(base_w2, seats_s2=[bad_s2] + [dict(id=k, choice_s2="stay", moment_s2=None, n_leave_s2_add=5) for k in ids[1:]])
            with self.assertRaises(ValueError):
                sem.parse_w2_and_merge(json.dumps(d2), good_w1, has_audible=False, can_hear_audio=False, model_id="m", model_version="v", provider="doubao", preset="target_pool", perception=None)
        # 38-A: cross-version / missing-model cards excluded from AI calibration & memory recall
        t0 = now - dt.timedelta(days=5)
        fake_sem = {"provider": "doubao", "audience_preset": "target_pool", "model_version": "v1", "preprocessing": "p", "aggregation_source": "visionreward_atomic_shrunk", "calibration_scope_hash": "h1", "semantic_pct": 30.0, "unanchored_semantic_pct": 30.0, "recognized_known_work": False, "memory_used": False, "memory_policy": ""}
        cards_old = {
            "old1": {"series": "s38", "model": "local-v1-OLD", "opening": "o1", "semantic": fake_sem},
            "old2": {"series": "s38", "opening": "o2", "semantic": fake_sem},
            "old3": {"series": "s38", "model": "local-v1-OLD", "opening": "o3", "semantic": fake_sem},
        }
        obs_old = {k: {"actual": 45.0, "published": t0.isoformat(), "captured": (t0 + dt.timedelta(days=1)).isoformat(), "entered": (t0 + dt.timedelta(days=1)).isoformat()} for k in cards_old}
        _, pairs_old, _ = op._collect_semantic_prior_triples(cards_old, obs_old, "s38", now, fake_sem, "new_op")
        self.assertEqual(pairs_old, [])
        self.assertEqual(op._build_error_memory_note(cards_old, obs_old, "s38", now, provider="doubao", preset="target_pool"), "")
        # 38-F: _strip_semantic_free_text preserves allowlisted atomic_signals.items numeric values while dropping free text
        stripped = op._strip_semantic_free_text({"atomic_signals": {"hook_score_10": 5, "items": {"g1_first_glance_clarity": 2, "evil_str": "LEAK", "r1_static_or_slow_trap": "LEAK_VAL"}}, "seen_fact": "LEAK"})
        self.assertEqual(stripped["atomic_signals"]["items"], {"g1_first_glance_clarity": 2})
        self.assertNotIn("LEAK", json.dumps(stripped))
        # P2-1 & Decision 13q + Dual-anchor 50/50 unlocking [30, 40] + AB/BA agree/disagree/abstain
        self.assertEqual(sem._default_json_sha256(sem.GEMINI_DECISION_QUESTIONS_13)[:16], "52b11f2240a00abc")
        self.assertEqual(sem._canonical_sha256(sem.GEMINI_DECISION_QUESTIONS_13)[:16], "9bb7989571529314")
        cont13 = {k: 1.0 for k in sem.GEMINI_DECISION_QUESTIONS_13}
        # 39-A/B: Online dual-anchor rejected across ALL entry points with 0 API calls (paused in v0.8.6)
        anchors = [
            {"role": "low", "actual_2s_pct": 24.0, "frames_b64": ["AA=="], "timestamps_s": [0.04]},
            {"role": "high", "actual_2s_pct": 40.0, "frames_b64": ["BB=="], "timestamps_s": [0.04]},
        ]
        anc_calls = []
        with patch.object(sem, "_create_gemini_client", side_effect=lambda *a, **k: anc_calls.append(1)), \
             patch.object(sem, "_call_gemini_decision_1", side_effect=lambda *a, **k: anc_calls.append(2)), \
             patch.object(sem, "_call_gemini_decision_anchors", side_effect=lambda *a, **k: anc_calls.append(3)):
            for kw in (
                dict(provider="gemini", model_id="gemini-decision-1", use_dual_anchors=True, anchor_refs=anchors),
                dict(provider="gemini", model_id="gemini-4-hydrogen", use_decision_scorer=True, use_dual_anchors=True, anchor_refs=anchors),
                dict(provider="gemini", model_id="gemini-decision-1", use_dual_anchors=True),
                dict(provider="doubao", use_dual_anchors=True, anchor_refs=anchors),
            ):
                with self.assertRaises(ValueError):
                    sem.run_semantic_challenger(demo, allow_external_api=True, **kw)
        self.assertEqual(anc_calls, [])
        # Direct 13q standalone still returns both P2-1 digests (9bb7989571529314 compact / 52b11f2240a00abc default)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}, clear=False), \
             patch.object(sem, "_call_gemini_decision_1", return_value=cont13):
            ra = sem.run_semantic_challenger(demo, allow_external_api=True, provider="gemini", model_id="gemini-decision-1")
        self.assertEqual(ra["api_calls_count"], 1)
        self.assertFalse(ra["use_dual_anchors"])
        self.assertEqual(ra["scorer_provenance"]["questions_count"], 13)
        self.assertEqual(ra["scorer_provenance"]["questions_sha256"], "9bb7989571529314")
        self.assertEqual(ra["scorer_provenance"]["questions_sha256_default"], "52b11f2240a00abc")
        # 39-E: Direct helper two-step rounding regression (2dp -> 1dp, matches 3.144 replay; 0.5*(33.492+32.0)=32.746 -> 32.75 -> 32.8 vs 1-step 32.7)
        dummy_res = {"semantic_pct": 33.5, "unanchored_semantic_pct": 33.5, "scenarios": {"target_pool": [30.0, 33.492, 37.0]}}
        sem._apply_decision_dual_anchor(dummy_res, {"anchor_tier_5": 2.0, "vs_low_risk": 1.0, "vs_high_risk": 1.0}, anchors, "target_pool")
        self.assertEqual(dummy_res["scenarios"]["target_pool"][1], 32.75)
        self.assertEqual(dummy_res["semantic_pct"], 32.8)
        # AB/BA: agree A, disagree abstain, default OFF (thread-deterministic mock)
        with self.assertRaises(ValueError):
            sem.compare_openings_ab_ba(demo, demo, allow_external_api=False)
        seen_data = []
        def _fake_ab(api_key, inp, q, timeout_s=120.0):
            first_v = inp[1]["data"][:64]
            if not seen_data:
                seen_data.append(first_v)
            return {"ab_safer_opening": 0.70 if first_v == seen_data[0] else 1.30}
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}, clear=False), \
             patch.object(sem, "_call_gemini_decision_raw", side_effect=_fake_ab):
            ab_ok = sem.compare_openings_ab_ba(demo, ROOT / "examples/two.mp4", allow_external_api=True, margin=0.10)
        self.assertIn(ab_ok["winner"], ("A", "B"))
        self.assertEqual(ab_ok["reason"], "agreed")
        self.assertTrue(ab_ok["shadow_only"])
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}, clear=False), \
             patch.object(sem, "_call_gemini_decision_raw", return_value={"ab_safer_opening": 0.80}):
            ab_dis = sem.compare_openings_ab_ba(demo, ROOT / "examples/two.mp4", allow_external_api=True, margin=0.10)
        self.assertEqual(ab_dis["winner"], "abstain")
        self.assertEqual(ab_dis["reason"], "direction_disagree")
        # P2: AB/BA threshold comparison MUST use unrounded delta_raw (0.09996 < 0.10 -> abstain!)
        b_seen = []
        def _fake_ab_edge(api_key, inp, q, timeout_s=120.0):
            first_v = inp[1]["data"][:64]
            if not b_seen:
                b_seen.append(first_v)
            return {"ab_safer_opening": 0.90004 if first_v == b_seen[0] else 1.09996}
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}, clear=False), \
             patch.object(sem, "_call_gemini_decision_raw", side_effect=_fake_ab_edge):
            ab_edge = sem.compare_openings_ab_ba(demo, ROOT / "examples/two.mp4", allow_external_api=True, margin=0.10)
        self.assertEqual(ab_edge["winner"], "abstain")
        self.assertEqual(ab_edge["reason"], "below_margin")
        # 39-C: status() excludes legacy MODEL cards, isolates missing-model cards without KeyError, flags ambiguous scopes
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
        for idx in range(3):
            ck = op.archive(con, "prediction", {
                "kind": "prediction", "series": "s39", "model": "local-v1-OLD", "at": t0.isoformat(), "opening": f"old_op_{idx}",
                "raw": 30.0, "candidate": 30.0, "primary": 30.0, "median": 30.0, "choice": "raw", "n": idx,
                "semantic": fake_sem,
            })
            op.archive(con, "result", {"kind": "result", "card": ck, "actual": 45.0, "published": (t0 + dt.timedelta(hours=idx)).isoformat(), "captured": (t0 + dt.timedelta(days=1, hours=idx)).isoformat(), "entered": (t0 + dt.timedelta(days=1, hours=idx)).isoformat(), "post": str(10000 + idx)})
        st_old = op.status(con, "s39", now)
        self.assertEqual(st_old["settled_current"], 0)
        self.assertEqual(st_old["settled_legacy"], 3)
        self.assertEqual(st_old["semantic_loop_calibration"]["n_prior"], 0)
        self.assertFalse(st_old["semantic_loop_calibration"]["gate_active"])
        # Missing 'model' card must NOT crash status()
        mk = op.archive(con, "prediction", {"kind": "prediction", "series": "s39", "at": t0.isoformat(), "opening": "bad_op", "raw": 30.0, "candidate": 30.0, "primary": 30.0, "median": None, "choice": "raw", "n": 0})
        op.archive(con, "result", {"kind": "result", "card": mk, "actual": 40.0, "published": t0.isoformat(), "captured": (t0 + dt.timedelta(days=1)).isoformat(), "entered": (t0 + dt.timedelta(days=1)).isoformat(), "post": "99999"})
        st_bad = op.status(con, "s39", now)
        self.assertEqual(st_bad["malformed_cards_count"], 1)
        # 39-B read-only legacy dual-anchor share_card & 39-G single current settled card (settled_current=1, paired_n=0)
        leg_sem = dict(fake_sem, anchor_grading={"applied": True}, use_dual_anchors=True)
        lk = op.archive(con, "prediction", {
            "kind": "prediction", "series": "s39", "model": op.MODEL, "at": t0.isoformat(), "opening": "cur_op_1",
            "raw": 30.0, "candidate": 30.0, "primary": 30.0, "median": None, "choice": "raw", "n": 0,
            "semantic": leg_sem,
            "official_forecast": {"official_pct": 42.0, "predictor_mode": "ai_zero_shot"},
        })
        op.archive(con, "result", {"kind": "result", "card": lk, "actual": 29.4, "published": t0.isoformat(), "captured": (t0 + dt.timedelta(days=1)).isoformat(), "entered": (t0 + dt.timedelta(days=1)).isoformat(), "post": "55555"})
        sc = op.build_share_card(con, "s39", lk)
        self.assertEqual(sc["anchor_refs_used"], 2)
        self.assertTrue(sc["uses_history"])
        self.assertEqual(sc["predictor_mode"], "ai_anchor_assisted_legacy")
        self.assertIn("本票另用 2 条旧片标尺", sc["prior_history_label"])
        st_one = op.status(con, "s39", now)
        self.assertEqual(st_one["settled_current"], 1)
        self.assertEqual(st_one["paired_n"], 0)
        self.assertEqual(st_one["semantic_loop_calibration"]["n_prior"], 0)
        # 39-C: multiple calibration scopes flag scope_ambiguous instead of silently returning the last bucket
        for s_idx, sem_cfg in enumerate((fake_sem, dict(fake_sem, model_version="v2", calibration_scope_hash="h2"))):
            sk_card = op.archive(con, "prediction", {
                "kind": "prediction", "series": "s39", "model": op.MODEL, "at": t0.isoformat(), "opening": f"scope_op_{s_idx}",
                "raw": 30.0, "candidate": 30.0, "primary": 30.0, "median": None, "choice": "raw", "n": 1 + s_idx,
                "semantic": sem_cfg,
            })
            op.archive(con, "result", {"kind": "result", "card": sk_card, "actual": 32.0 + s_idx, "published": t0.isoformat(), "captured": (t0 + dt.timedelta(days=1)).isoformat(), "entered": (t0 + dt.timedelta(days=1)).isoformat(), "post": str(77770 + s_idx)})
        st_two = op.status(con, "s39", now)
        self.assertTrue(st_two["semantic_loop_calibration"].get("scope_ambiguous"))
        self.assertEqual(st_two["semantic_loop_calibration"].get("scope_count"), 2)
        self.assertEqual(len(st_two["semantic_loop_by_scope"]), 2)
        con.close()
        # Round 41: mismatched payload kind must be rejected by history_full()
        con_bad = sqlite3.connect(":memory:")
        con_bad.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
        op.archive(con_bad, "prediction", {"kind": "result", "series": "s39", "at": t0.isoformat()})
        with self.assertRaisesRegex(ValueError, "类型不符"):
            op.history_full(con_bad)
        con_bad.close()


if __name__ == "__main__":
    unittest.main()
