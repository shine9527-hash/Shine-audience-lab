"""v0.5 regression tests: Douyin .xlsx/.csv curve locator, two-cut anti-cheat, and AI viewer seats."""
import http.client
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/opening-2s/scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))

import curve  # noqa: E402
import room  # noqa: E402
import semantic as sem  # noqa: E402


def _make_sample_xlsx() -> bytes:
    """Build a minimal valid multi-sheet Douyin-style .xlsx workbook in memory (stdlib only)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets>'
            '<sheet name="指标数据" sheetId="1" r:id="rId1"/>'
            '<sheet name="留存分析" sheetId="2" r:id="rId2"/>'
            '</sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            '</Relationships>',
        )
        strings = [
            "完播率", "2s跳出率", "5s完播率",
            "时间", "留存", "同类作品",
            "00:00", "00:01", "00:02", "00:03", "00:04", "00:05",
        ]
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            + "".join(f"<si><t>{s}</t></si>" for s in strings)
            + "</sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>'
            '<row r="2"><c r="A2"><v>0.3196</v></c><c r="B2"><v>0.274</v></c><c r="C2"><v>0.5654</v></c></row>'
            '</sheetData></worksheet>',
        )
        # Sheet 2: decimal percentages with excess drop at 1-2s (+6.35pp vs peer)
        rows = [
            (6, 1.00, 1.00),
            (7, 0.85, 0.86),
            (8, 0.635, 0.697),
            (9, 0.56, 0.61),
            (10, 0.50, 0.55),
            (11, 0.45, 0.50),
        ]
        s2_rows = ['<row r="1"><c r="A1" t="s"><v>3</v></c><c r="B1" t="s"><v>4</v></c><c r="C1" t="s"><v>5</v></c></row>']
        for i, (si, rv, pv) in enumerate(rows, start=2):
            s2_rows.append(
                f'<row r="{i}"><c r="A{i}" t="s"><v>{si}</v></c><c r="B{i}"><v>{rv}</v></c><c r="C{i}"><v>{pv}</v></c></row>'
            )
        zf.writestr(
            "xl/worksheets/sheet2.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            + "".join(s2_rows)
            + "</sheetData></worksheet>",
        )
    return buf.getvalue()


class V05Features(unittest.TestCase):
    def test_curve_three_states_and_later_watchpoint(self):
        keep = curve.analyze_curve_bytes((ROOT / "examples/curve_keep.csv").read_bytes(), "csv")
        self.assertEqual(keep["verdict"], "keep")
        self.assertIsNotNone(keep["later_watchpoint"])
        self.assertEqual(keep["later_watchpoint"]["start_s"], 7.0)
        self.assertEqual(keep["later_watchpoint"]["end_s"], 8.0)

        insp = curve.analyze_curve_bytes((ROOT / "examples/curve_inspect.csv").read_bytes(), "csv")
        self.assertEqual(insp["verdict"], "inspect")
        self.assertEqual(insp["focus_interval"]["start_s"], 3.0)
        self.assertEqual(insp["focus_interval"]["end_s"], 4.0)
        self.assertIn("保留第 1–2 秒", insp["headline"])

        insuf = curve.analyze_curve_bytes((ROOT / "examples/curve_no_peer.csv").read_bytes(), "csv")
        self.assertEqual(insuf["verdict"], "insufficient")
        self.assertFalse(insuf["has_peer"])

    def test_curve_stdlib_xlsx_multisheet_parsing(self):
        res = curve.analyze_curve_bytes(_make_sample_xlsx(), "xlsx")
        self.assertEqual(res["sheet"], "留存分析")
        self.assertEqual(res["verdict"], "inspect")
        self.assertEqual(res["focus_interval"]["start_s"], 1.0)
        self.assertEqual(res["focus_interval"]["end_s"], 2.0)
        self.assertAlmostEqual(res["summary_metrics"]["jump_2s_pct"], 27.4, places=1)

    def test_compare_cuts_blocks_volume_only_gaming(self):
        # 1) A.mkv vs B.mkv share identical [0, 2.000s) opening
        same = curve.compare_cuts(ROOT / "examples/A.mkv", ROOT / "examples/B.mkv")
        self.assertEqual(same["status"], "identical")
        self.assertTrue(same["opening_identical"])
        self.assertIsNone(same["winner_declared"])

        # 2) Halving audio amplitude (-6 dB) on identical video MUST be blocked from declaring a winner!
        with tempfile.TemporaryDirectory() as td:
            quieter = Path(td) / "quieter.mp4"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(ROOT / "examples/two.mp4"),
                 "-c:v", "copy", "-af", "volume=0.5", "-c:a", "aac", str(quieter)],
                check=True,
                timeout=30,
            )
            vol = curve.compare_cuts(ROOT / "examples/two.mp4", quieter)
            self.assertEqual(vol["status"], "volume_only_blocked")
            self.assertTrue(vol["volume_gaming_blocked"])
            self.assertIsNone(vol["winner_declared"])

        # 3) Distinct openings
        diff = curve.compare_cuts(ROOT / "examples/rain.mp4", ROOT / "examples/two.mp4")
        self.assertEqual(diff["status"], "different")
        self.assertFalse(diff["volume_gaming_blocked"])
        self.assertIsNone(diff["winner_declared"])

    def test_compare_cuts_flat_color_openings_are_visually_different(self):
        """Motion/texture/contrast summaries cannot tell two flat colors apart."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            def _solid(name: str, color: str, freq: int) -> Path:
                dst = root / name
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-v", "error", "-y",
                        "-f", "lavfi", "-i", f"color=c={color}:size=160x284:rate=24:duration=2.50",
                        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration=2.50",
                        "-c:a", "aac", "-b:a", "48k",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "12",
                        str(dst),
                    ],
                    check=True,
                    timeout=30,
                )
                return dst

            dark = _solid("dark.mp4", "#404040", 440)
            light = _solid("light.mp4", "#c0c0c0", 660)
            red = _solid("red.mp4", "#cc3344", 440)
            blue = _solid("blue.mp4", "#2266aa", 660)
            red_alt = _solid("red_alt.mp4", "#cc3344", 660)

            gray_diff = curve.compare_cuts(dark, light)
            self.assertEqual(gray_diff["status"], "different")
            self.assertFalse(gray_diff["opening_identical"])
            self.assertIsNone(gray_diff["winner_declared"])

            hue_diff = curve.compare_cuts(red, blue)
            self.assertEqual(hue_diff["status"], "different")
            self.assertFalse(hue_diff["opening_identical"])

            tone_only = curve.compare_cuts(red, red_alt)
            self.assertEqual(tone_only["status"], "audio_changed")
            self.assertFalse(tone_only["opening_identical"])

    def test_semantic_viewer_seats_presets_and_config_hash(self):
        h1 = sem.compute_semantic_config_hash("deepseek-flash", provider="deepseek", audience_preset="target_pool")
        h2 = sem.compute_semantic_config_hash("deepseek-flash", provider="deepseek", audience_preset="emotion_drama")
        self.assertNotEqual(h1, h2)

        raw = json.dumps({
            "recognized_known_work": False,
            "cohort_swipe_2s_pct": {"core_match": 22, "adjacent_curious": 38, "cold_fatigued": 62},
            "confidence": "medium",
            "viewer_gut": {"impulse": "hesitate", "impulse_moment_s": 0.8},
            "viewer_seats": [
                {"role": "深夜共情观众", "saw_or_heard": "女生拉箱出门", "feeling": "一下代入了", "action": "stay", "moment_s": 0.4},
                {"role": "路过观众", "saw_or_heard": "两人拉扯", "feeling": "先观望一下", "action": "hesitate", "moment_s": 0.8},
                {"role": "挑剔快划人", "saw_or_heard": "同一句字幕停了1秒", "feeling": "有点拖，划走", "action": "swipe", "moment_s": 1.2},
            ],
            "grounded_observation": {"seen_fact": "0.04s 两人拉扯", "heard_fact": "虚假台词"},
            "edit_diagnosis": {
                "decision": "inspect",
                "focus_second_s": 1.2,
                "viewer_evidence": "1.2s 画面停滞",
                "minimum_edit": "缩短拉扯 0.4s",
                "possible_tradeoff": "少了一点僵持感",
            },
        })
        parsed = sem.parse_semantic_response(
            raw, has_audible=True, model_id="doubao-seed-2-2-turbo-261215",
            provider="doubao", can_hear_audio=False, audience_preset="emotion_drama", allow_legacy_fallback=True,
        )
        self.assertEqual(parsed["audience_preset"], "emotion_drama")
        self.assertEqual(parsed["edit_decision"], "inspect")
        self.assertEqual(parsed["focus_second_s"], 1.2)
        self.assertEqual(len(parsed["viewer_seats"]), 3)
        self.assertEqual(parsed["heard_fact"], "")
        # Weighted: 0.45*22 + 0.35*38 + 0.20*62 = 9.9 + 13.3 + 12.4 = 35.6
        self.assertAlmostEqual(parsed["semantic_pct"], 35.6, places=1)

    def test_codex_acceptance_2window_hazard_derivation_and_non_monotonic(self):
        # 1) Teaching math from Codex doc: p1=20%, p2=10% => R0 = 20 + 80*0.10 = 28.0%
        #    And non-monotonic cohort allowed: seat0 (48%) > seat1 (28%) < seat2 (60%)!
        low_react = json.dumps({
            "recognized_known_work": False,
            "cohort_swipe_2s_pct": {"core_match": 80, "adjacent_curious": 80, "cold_fatigued": 80},  # ignored when seats carry hazards!
            "confidence": "medium",
            "viewer_gut": {"impulse": "stay", "impulse_moment_s": None},
            "viewer_seats": [
                {"role": "刚刷腻同类片", "saw_or_heard": "又是拉扯", "feeling": "有点腻", "choice_s1": "stay", "choice_s2": "swipe", "p_leave_s1": 20, "p_leave_s2_given_s1": 35, "action": "swipe", "moment_s": 1.3},
                {"role": "偶然刷到", "saw_or_heard": "看到行李箱", "feeling": "想知道结果", "choice_s1": "stay", "choice_s2": "stay", "p_leave_s1": 20, "p_leave_s2_given_s1": 10, "action": "stay", "moment_s": None},
                {"role": "静音扫屏", "saw_or_heard": "没记住", "feeling": "无", "choice_s1": "swipe", "choice_s2": "stay", "p_leave_s1": 50, "p_leave_s2_given_s1": 20, "action": "swipe", "moment_s": 0.6},
            ],
            "grounded_observation": {"seen_fact": "两人门口拉扯", "heard_fact": ""},
            "edit_diagnosis": {"decision": "inspect", "focus_second_s": 1.0, "viewer_evidence": "1.0s停滞", "minimum_edit": "缩短0.3s", "possible_tradeoff": "少僵持感"},
        })
        # R0 = 20 + 0.8*35 = 48.0; R1 = 20 + 0.8*10 = 28.0; R2 = 50 + 0.5*20 = 60.0
        r_target = sem.parse_semantic_response(low_react, has_audible=False, model_id="doubao-seed-2-2-turbo-261215", provider="doubao", can_hear_audio=False, audience_preset="target_pool", allow_legacy_fallback=True)
        self.assertEqual(r_target["aggregation_source"], "seat_2window_hazards")
        self.assertAlmostEqual(r_target["viewer_seats"][0]["cum_leave_2s_pct"], 48.0, places=2)
        self.assertAlmostEqual(r_target["viewer_seats"][1]["cum_leave_2s_pct"], 28.0, places=2)
        self.assertAlmostEqual(r_target["viewer_seats"][2]["cum_leave_2s_pct"], 60.0, places=2)
        # Seat 2 swiped in s1 => choice_s2 MUST be normalized to already_left
        self.assertEqual(r_target["viewer_seats"][2]["choice_s2"], "already_left")
        # target_pool (80/15/5): 0.8*48 + 0.15*28 + 0.05*60 = 38.4 + 4.2 + 3.0 = 45.6 (NOT 80!)
        self.assertAlmostEqual(r_target["semantic_pct"], 45.6, places=1)

        # 2) Swap traffic mix ONLY (same reactions) => cold_broad (20/35/45): 0.2*48 + 0.35*28 + 0.45*60 = 9.6 + 9.8 + 27.0 = 46.4
        r_cold = sem.parse_semantic_response(low_react, has_audible=False, model_id="doubao-seed-2-2-turbo-261215", provider="doubao", can_hear_audio=False, audience_preset="cold_broad", allow_legacy_fallback=True)
        self.assertAlmostEqual(r_cold["semantic_pct"], 46.4, places=1)
        self.assertNotEqual(r_target["semantic_pct"], r_cold["semantic_pct"])

        # 3) Swap reactions ONLY (same target_pool weights) => all low risk (10%, 10% => 19.0%)
        calm_react = json.loads(low_react)
        for s in calm_react["viewer_seats"]:
            s["p_leave_s1"] = 10
            s["p_leave_s2_given_s1"] = 10
        r_calm = sem.parse_semantic_response(json.dumps(calm_react), has_audible=False, model_id="doubao-seed-2-2-turbo-261215", provider="doubao", can_hear_audio=False, audience_preset="target_pool", allow_legacy_fallback=True)
        self.assertAlmostEqual(r_calm["semantic_pct"], 19.0, places=1)
        self.assertLess(r_calm["semantic_pct"], r_target["semantic_pct"])

    def test_room_http_curve_and_compare_routes(self):
        srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
        srv.host = f"127.0.0.1:{srv.server_port}"
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1) Missing CSRF token MUST 403
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=15)
            c.request("POST", "/curve-analyze", body=b"x", headers={"Host": srv.host, "Origin": f"http://{srv.host}"})
            self.assertEqual(c.getresponse().status, 403)
            c.close()

            # 2) Valid .xlsx curve upload
            xlsx = _make_sample_xlsx()
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=15)
            c.request(
                "POST", "/curve-analyze", body=xlsx,
                headers={"Host": srv.host, "Origin": f"http://{srv.host}", "X-Room": room.TOKEN, "X-Fields": "ext=xlsx"},
            )
            resp = c.getresponse()
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.read().decode("utf8"))
            self.assertEqual(body["verdict"], "inspect")
            c.close()

            # 3) Valid two-cut compare route
            ba = (ROOT / "examples/A.mkv").read_bytes()
            bb = (ROOT / "examples/B.mkv").read_bytes()
            payload = len(ba).to_bytes(4, "big") + ba + bb
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=30)
            c.request(
                "POST", "/compare-cuts", body=payload,
                headers={
                    "Host": srv.host, "Origin": f"http://{srv.host}",
                    "X-Room": room.TOKEN, "X-Fields": "ext_a=mkv&ext_b=mkv",
                },
            )
            resp2 = c.getresponse()
            self.assertEqual(resp2.status, 200)
            body2 = json.loads(resp2.read().decode("utf8"))
            self.assertEqual(body2["status"], "identical")
            c.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
