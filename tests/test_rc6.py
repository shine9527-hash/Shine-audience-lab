"""Offline regressions. No owner data, developer credentials or paid calls."""
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import unittest
from unittest.mock import patch
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/opening-2s/scripts"))
import opening as op
import semantic as sem


class ProviderBoundary(unittest.TestCase):
    def test_official_destinations_are_pinned(self):
        for p in ("doubao", "deepseek", "gemini", "openai_compat"):
            for u in ("https://example.test/v2", "http://127.0.0.1:8000"):
                with self.subTest(p=p, u=u), self.assertRaises(ValueError):
                    sem.provider_endpoint(p, u)
        with self.assertRaises(ValueError):
            sem.provider_endpoint("deepseek", "https://api.deepseek.com/v2")

    def test_rejects_ambiguous_destinations(self):
        for u in ("https://x@example.com/v1", "https://example.com/?token=abc",
                  "https://example.com#v1", "http://example.com", "https://example.com/a/../b",
                  "http://localhost:80", "https://192.168.1.1", "https://127.0.0.2", "https://example.local"):
            with self.subTest(u=u), self.assertRaises(ValueError):
                sem.validate_base_url(u)

    @patch.dict(os.environ, {"SCREENING_COMPAT_URL": "http://127.0.0.1:9001/v1",
                             "OPENAI_API_KEY": "unused-test-value"}, clear=True)
    def test_operator_config_does_not_borrow_credentials(self):
        self.assertEqual(sem.provider_endpoint("openai_compat"), os.environ["SCREENING_COMPAT_URL"])
        with self.assertRaises(ValueError):
            sem._resolve_api_key("openai_compat")
        os.environ["SCREENING_COMPAT_KEY"] = "only-for-this-test"
        self.assertEqual(sem._resolve_api_key("openai_compat"), "only-for-this-test")

    @patch.dict(os.environ, {"ARK_API_KEY": "not-a-real-key", "OPENAI_BASE_URL": "https://example.test"}, clear=True)
    def test_ui_gets_presence_only(self):
        info = sem.provider_info()
        self.assertTrue(info["doubao"]["ready"])
        self.assertFalse(info["deepseek"]["ready"])
        self.assertNotIn("not-a-real-key", json.dumps(info))
        self.assertEqual(info["openai_compat"]["base"], "https://api.openai.com/v1")

    def test_no_key_or_media_use_before_consent(self):
        with patch.object(sem, "_resolve_api_key") as key, patch.object(sem, "extract_semantic_bundle") as media:
            with self.assertRaises(ValueError):
                sem.run_semantic_challenger(Path("missing.mp4"), provider="doubao")
            key.assert_not_called()
            media.assert_not_called()

    def test_cli_cannot_assume_destination(self):
        args = ["opening.py", "predict", "demo.mp4", "--semantic", "--allow-external-api"]
        with patch.object(sys, "argv", args), patch.object(op, "inspect_opening") as media:
            with self.assertRaisesRegex(ValueError, "semantic-provider"):
                op.main()
            media.assert_not_called()

    def test_redirect_stops(self):
        with self.assertRaises(ValueError):
            sem._NoRedirect().redirect_request(None, None, 307, "", {}, "https://example.test/")

    @patch.dict(os.environ, {"SCREENING_COMPAT_URL": "https://example.test/v1"}, clear=True)
    def test_private_resolution_fails_before_network(self):
        req = urllib.request.Request("https://example.test/v1/chat/completions")
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("10.0.0.7", 443))]), \
                patch("urllib.request.build_opener") as opener:
            with self.assertRaises(ValueError):
                sem._post(req, timeout=1)
            opener.assert_not_called()

    def test_opaque_endpoints_have_no_guessed_options(self):
        self.assertEqual(sem.request_options("doubao", "ep-100"), {})
        self.assertEqual(sem.request_options("deepseek", "doubao-seed-2-any"), {})
        self.assertEqual(sem.request_options("doubao", "doubao-seed-2-2-turbo-261215"),
                         {"reasoning_effort": "low"})

    def test_config_distinguishes_paths_ports_and_providers(self):
        addresses = ("https://example.test/v1", "https://example.test/v2", "https://example.test:443/v1")
        hashes = {sem.compute_semantic_config_hash("mini", provider=p, base_url=u)
                  for p in ("deepseek", "openai_compat") for u in addresses}
        self.assertEqual(len(hashes), 6)

    def test_preview_requires_existing_config_and_provider(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        op._ensure_aux_tables(db)
        model = "deepseek-flash"
        url = sem.provider_endpoint("deepseek")
        for i, cfg in enumerate(({}, {"provider": "deepseek"},
                                 {"provider": "deepseek", "config_hash": "old"})):
            blob = op.compact(dict(history=[], all_history_sha256="d",
                                   semantic=dict(model=model, **cfg)))
            ticket = str(i) + "." + op.digest((str(i) + blob).encode())
            db.execute("INSERT INTO previews VALUES(?,?,?,?,?,?,?,?,?)",
                       (ticket, "x", "src", "cut", op.MODEL, 1, "", blob, None))
        found = op._find_reusable_preview(db, "x", "src", "cut", [], True, model, "d",
                                          provider="deepseek", base_url=url)
        self.assertEqual(found, (None, None))

    def test_response_without_version_stays_unknown(self):
        response = {"choices": [{"message": {"content": "{}"}}]}
        bundle = dict(frames=[], probe_text="", prompt_text="")
        with patch.object(sem, "_post", return_value=io.BytesIO(json.dumps(response).encode())):
            text, version = sem._call_openai_compat_vision(bundle, provider="deepseek",
                         model_id="deepseek-flash", base_url="", api_key="dummy")
        self.assertEqual(text, "{}")
        self.assertIsNone(version)

    def test_split_is_a_flag_only_and_visual_input_cannot_hear(self):
        raw = json.dumps(dict(cohort_swipe_2s_pct=dict(core_match=50, adjacent_curious=65, cold_fatigued=80),
                              viewer_gut=dict(impulse="stay"), grounded_observation=dict(heard_fact="made up"),
                              confidence="high", recognized_known_work=False))
        out = sem.parse_semantic_response(raw, True, "demo", provider="doubao", can_hear_audio=False, allow_legacy_fallback=True)
        self.assertTrue(out["reading_differs"])
        self.assertEqual(out["viewer_impulse"], "stay")
        self.assertEqual(out["heard_fact"], "")
        self.assertGreaterEqual(out["semantic_pct"], 50)
        self.assertTrue(sem.split_reading("swipe", 25))
        self.assertFalse(sem.split_reading("swipe", 25.1))
        self.assertTrue(sem.split_reading("swipe", 24.9))


class OfflinePractice(unittest.TestCase):
    html = (ROOT / "room.html").read_text(encoding="utf8")

    def test_weights_match_without_claiming_decoder_parity(self):
        self.assertEqual(json.loads(re.search(r"const QUICK_WEIGHTS=(.*?);", self.html)[1]), op.WEIGHTS)

    def test_rehearsal_keeps_missing_values_and_reverses_after_one_out(self):
        rows = json.loads(re.search(r"const rehearsal=(.*?);", self.html)[1])
        errors = []
        for i, (actual, tool, baseline, _) in enumerate(rows):
            if i < 5:
                self.assertIsNone(baseline)
                continue
            self.assertAlmostEqual(baseline, sum(x[0] for x in rows[i-5:i])/5)
            errors.append((abs(tool-actual), abs(baseline-actual)))
        def means(pairs):
            return [round(sum(col)/len(pairs), 2) for col in zip(*pairs)]
        self.assertEqual(means(errors), [2.96, 3.24])
        errors.remove(max(errors, key=lambda pair: pair[1]-pair[0]))
        self.assertEqual(means(errors), [3.45, 2.80])
