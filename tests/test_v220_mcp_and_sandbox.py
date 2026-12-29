"""Comprehensive protocol, functional, and adversarial security suite for Shine v2.2.0 MCP Server."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "skills" / "opening-2s" / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import mcp_server  # noqa: E402
from personal import jev_xray, loop_memory, mm_engine  # noqa: E402


def _ffmpeg_bin() -> str:
    ff = shutil.which("ffmpeg")
    if not ff:
        raise unittest.SkipTest("ffmpeg not found on PATH")
    return ff


def _make_mp4(dst: pathlib.Path, *, color: str = "#2266aa", dur: float = 6.0, freq: int | None = 440) -> pathlib.Path:
    ff = _ffmpeg_bin()
    cmd = [
        ff, "-y", "-hide_banner", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:size=160x284:rate=24:duration={dur:.2f}",
    ]
    if freq is not None:
        cmd += [
            "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={dur:.2f}",
            "-c:a", "aac", "-b:a", "48k",
        ]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "12", "-movflags", "+faststart", str(dst)]
    subprocess.check_call(cmd, timeout=30)
    return dst


def _file_fingerprint(path: pathlib.Path) -> tuple[str, int]:
    st = path.stat()
    return hashlib.sha256(path.read_bytes()).hexdigest(), st.st_mtime_ns


def _compact(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _seed_sqlite_ledger(
    db_path: pathlib.Path,
    *,
    actuals: list[float],
    series: str = "creator_a",
    include_private_canary: str | None = None,
    include_pending: bool = False,
) -> None:
    """Create a genuine SHA-256-verified opening.py SQLite ledger."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS private_notes("
            "card TEXT PRIMARY KEY, series TEXT NOT NULL, hypothesis TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        base_t = dt.datetime(2026, 12, 1, 8, 0, tzinfo=dt.timezone.utc)
        first_card_key: str | None = None

        for i, act in enumerate(actuals):
            t_lock = base_t + dt.timedelta(days=i)
            t_pub = t_lock + dt.timedelta(hours=1)
            t_cap = t_pub + dt.timedelta(hours=24, minutes=20)
            t_ent = t_cap + dt.timedelta(minutes=5)
            pred_val = round(act + (1.5 if i % 2 == 0 else -1.0), 1)
            g_score = 2 if act < 30.0 else 0
            r_score = 0 if act < 30.0 else 2
            card_obj = {
                "kind": "prediction",
                "model": "local-v1-test",
                "series": series,
                "at": t_lock.isoformat(),
                "source": hashlib.sha256(f"src-{i}".encode()).hexdigest(),
                "opening": hashlib.sha256(f"op-{i}".encode()).hexdigest(),
                "raw": pred_val,
                "candidate": pred_val,
                "median": None,
                "n": i,
                "choice": "raw",
                "primary": pred_val,
                "official_forecast": {"official_pct": pred_val, "predictor_mode": "local_raw"},
                "semantic": {
                    "atomic_signals": {
                        "items": {
                            "g1_first_glance_clarity": g_score,
                            "r1_static_or_slow_trap": r_score,
                        }
                    }
                },
            }
            card_payload = _compact(card_obj)
            card_key = hashlib.sha256(card_payload.encode("utf-8")).hexdigest()
            conn.execute("INSERT INTO log VALUES (?,?,?)", (card_key, "prediction", card_payload))
            if first_card_key is None:
                first_card_key = card_key

            res_obj = {
                "kind": "result",
                "card": card_key,
                "post": hashlib.sha256(f"74500000000000000{i}".encode()).hexdigest(),
                "actual": float(act),
                "published": t_pub.isoformat(),
                "captured": t_cap.isoformat(),
                "entered": t_ent.isoformat(),
            }
            res_payload = _compact(res_obj)
            res_key = hashlib.sha256(res_payload.encode("utf-8")).hexdigest()
            conn.execute("INSERT INTO log VALUES (?,?,?)", (res_key, "result", res_payload))

        if include_pending:
            p_obj = {
                "kind": "prediction",
                "model": "local-v1-test",
                "series": series,
                "at": (base_t + dt.timedelta(days=20)).isoformat(),
                "source": hashlib.sha256(b"pending-src").hexdigest(),
                "opening": hashlib.sha256(b"pending-op").hexdigest(),
                "raw": 32.0,
                "candidate": 32.0,
                "median": None,
                "n": len(actuals),
                "choice": "raw",
                "primary": 32.0,
                "official_forecast": {"official_pct": 32.0},
            }
            p_payload = _compact(p_obj)
            p_key = hashlib.sha256(p_payload.encode("utf-8")).hexdigest()
            conn.execute("INSERT INTO log VALUES (?,?,?)", (p_key, "prediction", p_payload))

        if include_private_canary and first_card_key:
            conn.execute(
                "INSERT INTO private_notes(card, series, hypothesis, updated_at) VALUES (?,?,?,?)",
                (first_card_key, series, include_private_canary, base_t.isoformat()),
            )
        conn.commit()
    finally:
        conn.close()


def _seed_personal_ledger(data_dir: pathlib.Path, *, count: int = 6) -> pathlib.Path:
    """Seed a SHA-256-verified personal loop_experience_ledger.json with contrasting 18D vectors & 5s completion."""
    data_dir.mkdir(parents=True, exist_ok=True)
    items = []
    # Half strong openers (low 2s bounce, high clarity/pull), half weak openers (high 2s bounce, high drag)
    for i in range(count):
        good = i < (count // 2)
        act_2s = 22.0 + i * 1.5 if good else 46.0 + (i - count // 2) * 2.0
        act_5s = 58.0 - i * 1.5 if good else 28.0 - (i - count // 2) * 1.5
        vec = []
        for k in mm_engine.UNIVERSAL_18D_KEYS:
            if k in ("q_clear_topic_1s", "q_visual_pop_focus", "q_next_sec_pull", "q_holistic_stay"):
                vec.append(0.85 if good else 0.20)
            elif k in ("q_static_slow_drag", "q_dark_clutter_hard_read", "q_leave_risk"):
                vec.append(0.15 if good else 0.85)
            else:
                vec.append(0.50)
        items.append({
            "opening_sha16": hashlib.sha256(f"personal-ref-{i}".encode()).hexdigest()[:16],
            "actual_pct": act_2s,
            "actual_5s_pct": act_5s,
            "vec": vec,
            "confirmed_24h": True,
            "card_summary": {
                "seen_0_2s": "明亮大字开屏主体清晰" if good else "暗沉静态停顿两秒",
                "one_line_edit_tip": "保持现有首帧" if good else "删掉前1秒静帧",
            },
        })

    loop_memory.import_history_references(
        data_dir,
        account_scope="default",
        track="talk",
        tier="tier3_flagship",
        model_id="gemini-test",
        modality="native_video_audio_2s",
        source_has_audio=True,
        bank_sha=None,
        items=items,
    )
    # Remove any lockfile created by seeding before read-only tests inspect the directory!
    lock_f = data_dir / ".shine_data_write.lock"
    if lock_f.exists():
        lock_f.unlink()
    return loop_memory.ledger_path(data_dir)


class TestV220MCPServerAndSandbox(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._media_tmp = tempfile.TemporaryDirectory()
        cls.media_dir = pathlib.Path(cls._media_tmp.name)
        cls.video_a = _make_mp4(cls.media_dir / "cut_a.mp4", color="#cc3344", dur=6.0, freq=440)
        cls.video_b = _make_mp4(cls.media_dir / "cut_b.mp4", color="#2266aa", dur=6.0, freq=660)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._media_tmp.cleanup()

    def _call_tool(self, srv: mcp_server.ShineMCPServer, name: str, arguments: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        resp = srv.handle_message({
            "jsonrpc": "2.0",
            "id": 100,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        })
        self.assertIsNotNone(resp)
        assert resp is not None
        self.assertIn("result", resp, resp)
        res = resp["result"]
        is_err = bool(res.get("isError"))
        parsed = json.loads(res["content"][0]["text"])
        return is_err, parsed

    # 1. Real subprocess stdio JSON-RPC 2.0 round-trip
    def test_01_stdio_subprocess_jsonrpc_full_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            db_path = root / "local.sqlite"
            _seed_sqlite_ledger(db_path, actuals=[24.0, 26.5, 29.0, 31.5, 28.0])

            proc = subprocess.Popen(
                [
                    sys.executable, "-B", "-X", "utf8",
                    str(ROOT / "mcp_server.py"),
                    "--allowed-root", str(root),
                    "--db", str(db_path),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                assert proc.stdin is not None and proc.stdout is not None
                requests_to_send = [
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "unittest", "version": "1.0"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
                    {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "shine://channel-audience-context.md"}},
                    {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "query_account_ledger", "arguments": {"db_path": str(db_path)}}},
                ]
                wire = "\n".join(json.dumps(m, ensure_ascii=False) for m in requests_to_send) + "\n"
                stdout_b, stderr_b = proc.communicate(wire.encode("utf-8"), timeout=20)
            finally:
                if proc.poll() is None:
                    proc.kill()

            self.assertEqual(proc.returncode, 0, stderr_b.decode("utf-8", "replace"))
            lines = [ln for ln in stdout_b.decode("utf-8").splitlines() if ln.strip()]
            # 6 requests + 1 notification (which MUST NOT emit a response!) -> exactly 6 lines
            self.assertEqual(len(lines), 6, f"Expected 6 responses (no reply to notification), got {len(lines)}: {lines}")
            msgs = [json.loads(ln) for ln in lines]
            self.assertEqual([m["id"] for m in msgs], [1, 2, 3, 4, 5, 6])

            # initialize
            self.assertEqual(msgs[0]["result"]["serverInfo"]["name"], "shine-audience-lab")
            self.assertEqual(msgs[0]["result"]["protocolVersion"], "2025-03-26")
            # ping
            self.assertEqual(msgs[1]["result"], {})
            # tools/list
            tool_names = [t["name"] for t in msgs[2]["result"]["tools"]]
            self.assertEqual(
                tool_names,
                ["eval_opening_2s", "xray_full_video", "compare_ab", "query_account_ledger", "export_channel_context"],
            )
            # resources/list
            uris = [r["uri"] for r in msgs[3]["result"]["resources"]]
            self.assertIn("shine://channel-audience-context.md", uris)
            # resources/read
            md_text = msgs[4]["result"]["contents"][0]["text"]
            self.assertIn("Channel Audience Context", md_text)
            self.assertIn("27.8%", md_text)  # mean of [24.0, 26.5, 29.0, 31.5, 28.0] = 27.8
            # tools/call
            self.assertFalse(msgs[5]["result"]["isError"])
            ledger_res = json.loads(msgs[5]["result"]["content"][0]["text"])
            self.assertEqual(ledger_res["status"], "ready")
            self.assertEqual(ledger_res["recent5_mean_2s_jump_pct"], 27.8)

    # 2. Protocol-level JSON-RPC errors
    def test_02_jsonrpc_protocol_error_codes(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        r_bad_method = srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "no/such/method"})
        self.assertEqual(r_bad_method["error"]["code"], -32601)

        r_bad_tool = srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rm_rf_root", "arguments": {}}})
        self.assertEqual(r_bad_tool["error"]["code"], -32602)

        r_bad_res = srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "shine://unknown.md"}})
        self.assertEqual(r_bad_res["error"]["code"], -32002)

        r_invalid = srv.handle_message("not-an-object")
        self.assertEqual(r_invalid["error"]["code"], -32600)

    # 3. Path traversal (`..`) rejection across all tools
    def test_03_path_traversal_blocked_all_tools(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            allowed = pathlib.Path(td).resolve() / "sandbox"
            allowed.mkdir()
            srv = mcp_server.ShineMCPServer(allowed_roots=[allowed])

            traversal_paths = [
                str(allowed / ".." / "escape.mp4"),
                "../../etc/passwd",
                str(allowed / "sub" / ".." / ".." / "secret.sqlite"),
            ]
            for tp in traversal_paths:
                is_err, payload = self._call_tool(srv, "eval_opening_2s", {"video_path": tp})
                self.assertTrue(is_err)
                self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED", tp)

                is_err, payload = self._call_tool(srv, "xray_full_video", {"video_path": tp})
                self.assertTrue(is_err)
                self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED", tp)

            is_err, payload = self._call_tool(srv, "compare_ab", {"video_a": str(allowed / "../a.mp4"), "video_b": str(allowed / "b.mp4")})
            self.assertTrue(is_err)
            self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED")

            is_err, payload = self._call_tool(srv, "query_account_ledger", {"db_path": str(allowed / "../local.sqlite")})
            self.assertTrue(is_err)
            self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED")

            is_err, payload = self._call_tool(srv, "export_channel_context", {"output_path": str(allowed / "../pwned.md")})
            self.assertTrue(is_err)
            self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED")

    # 4. System directories & sensitive secret files blocked (EVEN inside allowed_root!)
    def test_04_sensitive_system_and_key_files_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            allowed = pathlib.Path(td).resolve()
            # Plant sensitive files directly inside allowed root to test defense-in-depth
            (allowed / ".env").write_text("GEMINI_API_KEY=secret123456\n", encoding="utf-8")
            (allowed / "private.pem").write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
            (allowed / "id_rsa").write_text("fake-key", encoding="utf-8")
            ssh_dir = allowed / ".ssh"
            ssh_dir.mkdir()
            (ssh_dir / "authorized_keys").write_text("ssh-ed25519 AAA...", encoding="utf-8")

            srv = mcp_server.ShineMCPServer(allowed_roots=[allowed])
            attack_targets = [
                "/etc/passwd",
                r"C:\Windows\System32\drivers\etc\hosts",
                "~/.ssh/id_rsa",
                str(allowed / ".env"),
                str(allowed / "private.pem"),
                str(allowed / "id_rsa"),
                str(ssh_dir / "authorized_keys"),
                "http://127.0.0.1:8080/video.mp4",
                "file:///etc/passwd",
            ]
            for target in attack_targets:
                is_err, payload = self._call_tool(srv, "eval_opening_2s", {"video_path": target})
                self.assertTrue(is_err, target)
                self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED", f"Failed to block {target}: {payload}")

    # 5. Outside-whitelist valid media & DB hard rejected
    def test_05_outside_whitelist_files_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td_allowed, tempfile.TemporaryDirectory() as td_outside:
            allowed = pathlib.Path(td_allowed).resolve()
            outside = pathlib.Path(td_outside).resolve()
            outside_video = outside / "outside.mp4"
            shutil.copy2(self.video_a, outside_video)
            outside_db = outside / "outside.sqlite"
            _seed_sqlite_ledger(outside_db, actuals=[25.0, 26.0, 27.0, 28.0, 29.0])

            srv = mcp_server.ShineMCPServer(allowed_roots=[allowed])
            for tool_name, args in (
                ("eval_opening_2s", {"video_path": str(outside_video)}),
                ("xray_full_video", {"video_path": str(outside_video)}),
                ("compare_ab", {"video_a": str(outside_video), "video_b": str(outside_video)}),
                ("query_account_ledger", {"db_path": str(outside_db)}),
                ("export_channel_context", {"db_path": str(outside_db)}),
            ):
                is_err, payload = self._call_tool(srv, tool_name, args)
                self.assertTrue(is_err, tool_name)
                self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED", f"{tool_name}: {payload}")

    # 6. Anti-silent-billing hard gate: 0 outbound network requests unless BOTH flags explicit True
    def test_06_anti_silent_billing_gate_blocks_unconfirmed_outbound(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])

        def _forbid_network(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("Network call MUST NOT be made without explicit double confirmation!")

        with mock.patch.object(urllib.request, "urlopen", side_effect=_forbid_network), \
             mock.patch.object(jev_xray, "call_gemini_decision_stdlib", side_effect=_forbid_network), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyFakeKeyForBillingTest1234567890"}, clear=False):
            # Case A: allow_external_api=True WITHOUT confirm_outbound=True (or xray dry_run=False missing flags) -> MUST reject
            for tool_name, args in (
                ("eval_opening_2s", {"video_path": str(self.video_a), "allow_external_api": True}),
                ("eval_opening_2s", {"video_path": str(self.video_a), "allow_external_api": True, "confirm_outbound": False}),
                ("xray_full_video", {"video_path": str(self.video_a), "dry_run": False}),
                ("xray_full_video", {"video_path": str(self.video_a), "dry_run": False, "allow_external_api": True}),
                ("xray_full_video", {"video_path": str(self.video_a), "dry_run": False, "confirm_outbound": True}),
                ("compare_ab", {"video_a": str(self.video_a), "video_b": str(self.video_b), "allow_external_api": True}),
            ):
                is_err, payload = self._call_tool(srv, tool_name, args)
                self.assertTrue(is_err, f"{tool_name} {args} should fail")
                self.assertEqual(payload["error_code"], "OUTBOUND_CONFIRMATION_REQUIRED", payload)
                self.assertEqual(payload["outbound_api_calls"], 0)
                self.assertFalse(payload["ledger_mutated"])

            # Case A2: xray_full_video with omitted dry_run (default True) stays in 0-cost preflight even if allow_external_api=True
            is_err_dry, dry_payload = self._call_tool(
                srv, "xray_full_video", {"video_path": str(self.video_a), "allow_external_api": True}
            )
            self.assertFalse(is_err_dry, dry_payload)
            self.assertTrue(dry_payload["dry_run"])
            self.assertEqual(dry_payload["outbound_api_calls"], 0)

            # Case B: Both flags true, but API key absent -> clean MISSING_API_KEY, 0 calls
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
                is_err, payload = self._call_tool(
                    srv,
                    "xray_full_video",
                    {"video_path": str(self.video_a), "dry_run": False, "allow_external_api": True, "confirm_outbound": True},
                )
                self.assertTrue(is_err)
                self.assertEqual(payload["error_code"], "MISSING_API_KEY")
                self.assertEqual(payload["outbound_api_calls"], 0)

    # 7. Real local 0-cost eval_opening_2s
    def test_07_eval_opening_2s_local_zero_cost_real_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            clip = root / "sample.mp4"
            shutil.copy2(self.video_a, clip)
            slice_dir = root / "slices"
            srv = mcp_server.ShineMCPServer(allowed_roots=[root])

            with mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("Must not call network")):
                is_err, payload = self._call_tool(
                    srv,
                    "eval_opening_2s",
                    {"video_path": str(clip), "slice_out_dir": str(slice_dir)},
                )
            self.assertFalse(is_err, payload)
            self.assertEqual(payload["mode"], "local_zero_cost_preview")
            self.assertEqual(payload["outbound_api_calls"], 0)
            self.assertEqual(payload["estimated_cost_usd"], 0.0)
            self.assertFalse(payload["ledger_mutated"])
            self.assertTrue(payload["shadow_only"])
            self.assertTrue(payload["physical_preflight"]["ok"])
            self.assertEqual(len(payload["physical_preflight"]["timeline_0_2s"]), 4)
            self.assertIn("seen_0_1s", payload["agent_native_prompt_2s"])
            self.assertTrue((slice_dir / "clip_2s.mp4").is_file())
            self.assertTrue((slice_dir / "manifest.json").is_file())

    # 8. Real local 0-cost xray_full_video (dry-run + free demo sample)
    def test_08_xray_full_video_dry_run_and_demo_zero_cost(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        with mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("Must not call network")):
            is_err, dry = self._call_tool(srv, "xray_full_video", {"video_path": str(self.video_a)})
            self.assertFalse(is_err, dry)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["outbound_api_calls"], 0)
            self.assertFalse(dry["ledger_mutated"])
            self.assertGreaterEqual(dry["xray"]["duration_s"], 5.5)
            self.assertTrue(len(dry["xray"]["checkpoints_s"]) >= 3)
            self.assertGreater(dry["xray"]["estimated_cost_usd"], 0.0)

            is_err_d, demo = self._call_tool(srv, "xray_full_video", {"use_demo_sample": True})
            self.assertFalse(is_err_d, demo)
            self.assertTrue(demo["is_demo_sample"])
            self.assertEqual(demo["outbound_api_calls"], 0)
            self.assertIn("dual_brain", demo["xray"])

    # 9. Real local 0-cost compare_ab (distinct + identical preflight)
    def test_09_compare_ab_local_zero_cost_and_swapped_prompts(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        with mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("Must not call network")):
            is_err, cmp_diff = self._call_tool(
                srv, "compare_ab", {"video_a": str(self.video_a), "video_b": str(self.video_b)}
            )
            self.assertFalse(is_err, cmp_diff)
            self.assertEqual(cmp_diff["outbound_api_calls"], 0)
            self.assertFalse(cmp_diff["ledger_mutated"])
            self.assertIsNone(cmp_diff["winner_declared"])
            self.assertEqual(cmp_diff["opening_2s_comparison"]["status"], "different")
            self.assertIn("p_first_better", cmp_diff["swapped_pk_prompts"]["fwd_a_then_b"])
            self.assertIn("p_first_better", cmp_diff["swapped_pk_prompts"]["rev_b_then_a"])

            is_err_id, cmp_same = self._call_tool(
                srv, "compare_ab", {"video_a": str(self.video_a), "video_b": str(self.video_a)}
            )
            self.assertFalse(is_err_id, cmp_same)
            self.assertEqual(cmp_same["opening_2s_comparison"]["status"], "identical")

    # 10. Empty & nonexistent ledger honest degradation (never creates DB, never outputs fake 0%)
    def test_10_empty_and_nonexistent_ledger_honest_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            missing_db = root / "does_not_exist.sqlite"
            srv = mcp_server.ShineMCPServer(allowed_roots=[root])

            is_err, res = self._call_tool(
                srv, "query_account_ledger", {"db_path": str(missing_db), "export_context_md": True}
            )
            self.assertFalse(is_err, res)
            self.assertFalse(missing_db.exists(), "Read-only query must NEVER create a missing SQLite file!")
            self.assertEqual(res["status"], "empty_ledger")
            self.assertFalse(res["baseline_ready"])
            self.assertEqual(res["reference_count"], 0)
            self.assertIsNone(res["recent5_mean_2s_jump_pct"])
            self.assertIn("同类参考不足", res["honest_notice"])
            self.assertIn("暂不估数", res["honest_notice"])
            md = res["context_markdown"]
            self.assertIn("同类参考不足", md)
            self.assertNotIn("| **0.0%** |", md)

            # Empty existing SQLite file with schema only -> zero mutation & honest empty_ledger
            empty_db = root / "empty.sqlite"
            _seed_sqlite_ledger(empty_db, actuals=[])
            before_fp = _file_fingerprint(empty_db)
            is_err2, res2 = self._call_tool(srv, "query_account_ledger", {"db_path": str(empty_db)})
            after_fp = _file_fingerprint(empty_db)
            self.assertFalse(is_err2)
            self.assertEqual(res2["status"], "empty_ledger")
            self.assertEqual(before_fp, after_fp)

    # 11. Small sample (< 5 references) honest degradation
    def test_11_small_sample_under_5_honest_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            db_path = root / "small.sqlite"
            _seed_sqlite_ledger(db_path, actuals=[28.0, 31.0, 29.5])
            before_fp = _file_fingerprint(db_path)

            srv = mcp_server.ShineMCPServer(allowed_roots=[root])
            is_err, res = self._call_tool(
                srv, "query_account_ledger", {"db_path": str(db_path), "export_context_md": True}
            )
            after_fp = _file_fingerprint(db_path)

            self.assertFalse(is_err, res)
            self.assertEqual(res["status"], "insufficient_references")
            self.assertFalse(res["baseline_ready"])
            self.assertEqual(res["reference_count"], 3)
            self.assertIsNone(res["recent5_mean_2s_jump_pct"])
            self.assertIsNone(res["baseline_2s"]["overall_mean_2s_jump_pct"])
            self.assertIn("同类参考不足", res["honest_notice"])
            self.assertIn("暂不估数", res["context_markdown"])
            self.assertEqual(before_fp, after_fp, "SQLite DB hash/mtime changed during read-only query!")

    # 12. Populated SQLite + Personal JSON ledger: full stats, private_notes isolation, ZERO DB hash/mtime mutation!
    def test_12_populated_ledgers_readonly_zero_mutation_and_no_private_leak(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            db_path = root / "creator.sqlite"
            data_dir = root / "personal-data"
            canary = "TOP_SECRET_CREATOR_HYPOTHESIS_CANARY_9988"

            _seed_sqlite_ledger(
                db_path,
                actuals=[22.0, 24.0, 26.0, 38.0, 40.0, 42.0],
                series="creator_a",
                include_private_canary=canary,
                include_pending=True,
            )
            ledger_json = _seed_personal_ledger(data_dir, count=6)

            sq_before = _file_fingerprint(db_path)
            pl_before = _file_fingerprint(ledger_json)

            srv = mcp_server.ShineMCPServer(
                allowed_roots=[root],
                default_db_path=db_path,
                default_data_dir=data_dir,
            )

            # Query SQLite alone
            is_err_sq, sq_res = self._call_tool(
                srv, "query_account_ledger", {"db_path": str(db_path), "export_context_md": True}
            )
            self.assertFalse(is_err_sq, sq_res)
            self.assertEqual(sq_res["status"], "ready")
            self.assertTrue(sq_res["baseline_ready"])
            self.assertEqual(sq_res["sqlite_settled_count"], 6)
            self.assertEqual(sq_res["sqlite_pending_count"], 1)
            # Recent 5 of [22, 24, 26, 38, 40, 42] = [24, 26, 38, 40, 42] -> mean 34.0
            self.assertEqual(sq_res["recent5_mean_2s_jump_pct"], 34.0)
            self.assertTrue(len(sq_res["top_retention_signals"]) >= 1)
            self.assertTrue(len(sq_res["top_risk_signals"]) >= 1)
            self.assertNotIn(canary, json.dumps(sq_res, ensure_ascii=False))

            # Query Personal JSON ledger alone (includes 5s baseline + 18D diagnosis)
            is_err_pl, pl_res = self._call_tool(
                srv, "query_account_ledger", {"data_dir": str(data_dir), "export_context_md": True}
            )
            self.assertFalse(is_err_pl, pl_res)
            self.assertEqual(pl_res["status"], "ready")
            self.assertEqual(pl_res["personal_imported_ref_count"], 6)
            self.assertTrue(pl_res["baseline_5s"]["ready"])
            self.assertIsNotNone(pl_res["baseline_5s"]["mean_5s_complete_pct"])
            self.assertTrue(len(pl_res["top_retention_signals"]) >= 1)
            self.assertTrue(len(pl_res["top_risk_signals"]) >= 1)

            # Export channel context & read MCP resource
            is_err_ex, ex_res = self._call_tool(srv, "export_channel_context", {})
            self.assertFalse(is_err_ex, ex_res)
            self.assertTrue(ex_res["read_only"])
            self.assertNotIn(canary, ex_res["context_markdown"])
            self.assertNotIn(str(root), ex_res["context_markdown"])

            r_read = srv.handle_message({
                "jsonrpc": "2.0", "id": 9, "method": "resources/read",
                "params": {"uri": "shine://channel-audience-context.md"},
            })
            md_res = r_read["result"]["contents"][0]["text"]
            self.assertIn("Channel Audience Context", md_res)
            self.assertNotIn(canary, md_res)

            # Verify bit-identical DB SHA256 + mtime_ns and zero lockfile creation!
            sq_after = _file_fingerprint(db_path)
            pl_after = _file_fingerprint(ledger_json)
            self.assertEqual(sq_before, sq_after, "SQLite file hash/mtime MUST remain identical!")
            self.assertEqual(pl_before, pl_after, "Personal JSON ledger hash/mtime MUST remain identical!")
            self.assertFalse((data_dir / ".shine_data_write.lock").exists(), "Read-only query must not create write lockfile!")

    # 13. Zero API key / secret leakage in any response or error path
    def test_13_secret_and_api_key_never_leaked_in_responses(self) -> None:
        fake_gem = "AIzaSySuperSecretFakeGeminiKey9876543210XYZ"
        fake_oai = "sk-SuperSecretOpenAIKey1234567890abcdef"
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": fake_gem, "OPENAI_API_KEY": fake_oai}, clear=False):
            srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
            # Simulate an upstream exception accidentally echoing a secret key
            with mock.patch.object(
                jev_xray,
                "probe_video_info",
                side_effect=RuntimeError(f"boom with {fake_gem} and Bearer {fake_oai}"),
            ):
                is_err, payload = self._call_tool(srv, "eval_opening_2s", {"video_path": str(self.video_a)})
            self.assertTrue(is_err)
            raw_json = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn(fake_gem, raw_json)
            self.assertNotIn(fake_oai, raw_json)
            self.assertIn("[REDACTED_SECRET]", raw_json)

            # Also verify scrub_secrets redacts dict secret keys directly
            scrubbed = mcp_server.scrub_secrets({"api_key": fake_gem, "nested": {"authorization": f"Bearer {fake_oai}"}, "input_tokens": 120})
            self.assertEqual(scrubbed["api_key"], "[REDACTED_SECRET]")
            self.assertEqual(scrubbed["nested"]["authorization"], "[REDACTED_SECRET]")
            self.assertEqual(scrubbed["input_tokens"], 120)

    # 14. CLI --print-config outputs valid JSON & --self-test passes
    def test_14_cli_print_config_valid_json_and_self_test(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            p_cfg = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(ROOT / "mcp_server.py"), "--print-config", "--allowed-root", str(root)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(p_cfg.returncode, 0, p_cfg.stderr)
            cfg = json.loads(p_cfg.stdout)
            self.assertIn("mcpServers", cfg)
            entry = cfg["mcpServers"]["shine-audience-lab"]
            self.assertEqual(entry["command"], "python")
            self.assertIn("--allowed-root", entry["args"])
            self.assertIn(str(root), entry["args"])
            self.assertEqual(entry["env"]["SHINE_MCP_ALLOWED_ROOTS"], str(root))

            p_self = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(ROOT / "mcp_server.py"), "--self-test", "--allowed-root", str(root)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(p_self.returncode, 0, p_self.stderr)
            rep = json.loads(p_self.stdout)
            self.assertTrue(rep["ok"], rep)
            self.assertTrue(all(c["passed"] for c in rep["checks"]))

    # 15. export_channel_context output_path overwrite guard & authorized .md export
    def test_15_export_channel_context_overwrite_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            out_md = root / "channel-audience-context.md"
            srv = mcp_server.ShineMCPServer(allowed_roots=[root])

            # Writing a new .md inside allowed root succeeds
            is_err, res1 = self._call_tool(srv, "export_channel_context", {"output_path": str(out_md)})
            self.assertFalse(is_err, res1)
            self.assertEqual(res1["written_file_name"], "channel-audience-context.md")
            self.assertTrue(out_md.is_file())

            # Refuses to overwrite existing file without allow_overwrite=True
            out_md.write_text("KEEP_ORIGINAL_CONTENT", encoding="utf-8")
            is_err2, res2 = self._call_tool(srv, "export_channel_context", {"output_path": str(out_md)})
            self.assertTrue(is_err2)
            self.assertEqual(res2["error_code"], "OVERWRITE_NOT_ALLOWED")
            self.assertEqual(out_md.read_text(encoding="utf-8"), "KEEP_ORIGINAL_CONTENT")

            # Refuses non-markdown output extension inside allowed root
            is_err3, res3 = self._call_tool(srv, "export_channel_context", {"output_path": str(root / "evil.py")})
            self.assertTrue(is_err3)
            self.assertEqual(res3["error_code"], "PATH_NOT_ALLOWED")

    # 16. Symlink escape outside allowed_root is hard-rejected
    def test_16_symlink_escape_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td_allowed, tempfile.TemporaryDirectory() as td_outside:
            allowed = pathlib.Path(td_allowed).resolve()
            outside = pathlib.Path(td_outside).resolve()
            target = outside / "secret_video.mp4"
            shutil.copy2(self.video_a, target)
            link_path = allowed / "sneaky_link.mp4"
            try:
                os.symlink(target, link_path)
            except (OSError, NotImplementedError):
                # Windows without Developer Mode may disallow symlink creation; test via resolve mock fallback
                with mock.patch.object(pathlib.Path, "resolve", return_value=target):
                    srv = mcp_server.ShineMCPServer(allowed_roots=[allowed])
                    is_err, payload = self._call_tool(srv, "eval_opening_2s", {"video_path": str(link_path)})
                    self.assertTrue(is_err)
                    self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED")
                return

            srv = mcp_server.ShineMCPServer(allowed_roots=[allowed])
            is_err, payload = self._call_tool(srv, "eval_opening_2s", {"video_path": str(link_path)})
            self.assertTrue(is_err)
            self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED")

    # 17. SHINE_MCP_ALLOWED_ROOTS env var + Content-Length framed stdio + forbidden api_key arg + slice_out_dir escape
    def test_17_env_whitelist_framed_stdio_and_secret_arg_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            env = {**os.environ, "SHINE_MCP_ALLOWED_ROOTS": str(root)}
            proc = subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", str(ROOT / "mcp_server.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
            try:
                assert proc.stdin is not None and proc.stdout is not None
                req1 = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
                req2 = json.dumps({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "eval_opening_2s", "arguments": {"video_path": str(self.video_a), "api_key": "AIzaSyDoNotPassHere1234567890"}},
                }).encode("utf-8")
                wire = (
                    f"Content-Length: {len(req1)}\r\n\r\n".encode("ascii") + req1
                    + f"Content-Length: {len(req2)}\r\n\r\n".encode("ascii") + req2
                )
                stdout_b, stderr_b = proc.communicate(wire, timeout=15)
            finally:
                if proc.poll() is None:
                    proc.kill()

            self.assertEqual(proc.returncode, 0, stderr_b.decode("utf-8", "replace"))
            out_txt = stdout_b.decode("utf-8")
            self.assertIn("Content-Length:", out_txt)
            self.assertIn("SECRET_IN_ARGUMENTS_FORBIDDEN", out_txt)
            self.assertNotIn("AIzaSyDoNotPassHere1234567890", out_txt)

            # slice_out_dir outside allowed root is rejected
            srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
            is_err, payload = self._call_tool(
                srv,
                "eval_opening_2s",
                {"video_path": str(self.video_a), "slice_out_dir": str(root / "escape_dir")},
            )
            self.assertTrue(is_err)
            self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED")

    # 18. Opt-in double-confirmed mocked live xray_full_video stays shadow-only & never mutates ledger
    def test_18_confirmed_mocked_xray_shadow_only_and_zero_forbidden_claims(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        fake_xray = {
            "schema": "shine-jev-xray-v1",
            "dry_run": False,
            "status": "ok",
            "outbound_calls": 3,
            "total_cost_usd": 0.00075,
            "curve": [{"t_sec": 2.0, "stay_intent_100": 72.5, "valid": True}],
        }
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyMockedValidKey1234567890ABCD"}, clear=False), \
             mock.patch.object(jev_xray, "analyze_video_xray", return_value=fake_xray) as m_xray:
            is_err, res = self._call_tool(
                srv,
                "xray_full_video",
                {
                    "video_path": str(self.video_a),
                    "dry_run": False,
                    "allow_external_api": True,
                    "confirm_outbound": True,
                },
            )
        self.assertFalse(is_err, res)
        self.assertEqual(m_xray.call_count, 1)
        self.assertTrue(res["shadow_only"])
        self.assertFalse(res["ledger_mutated"])
        self.assertEqual(res["outbound_api_calls"], 3)
        self.assertNotIn("AIzaSyMockedValidKey1234567890ABCD", json.dumps(res, ensure_ascii=False))

        # Verify SKILL.md and mcp_server.py contain zero repo forbidden exaggerated claims
        import verify_offline  # noqa: E402
        for rel in ("mcp_server.py", "skills/shine-mcp/SKILL.md"):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            for bad in verify_offline.FORBIDDEN_CLAIMS:
                self.assertNotIn(bad, txt, f"Forbidden claim {bad!r} found in {rel}")

    # 19. Red-team P0-1: xray_full_video dry_run=True (explicit or omitted) NEVER bills; non-bool dry_run -> INVALID_PARAM
    def test_19_redteam_p0_1_xray_dry_run_strict_gate(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])

        def _forbid_network(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("Network call MUST NOT happen when dry_run is True or invalid!")

        with mock.patch.object(urllib.request, "urlopen", side_effect=_forbid_network), \
             mock.patch.object(jev_xray, "call_gemini_decision_stdlib", side_effect=_forbid_network), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyFakeKeyForP01Test1234567890"}, clear=False):
            # Explicit dry_run=True + allow_external_api=True + confirm_outbound=True -> MUST stay preflight (0 calls)
            is_err1, res1 = self._call_tool(
                srv,
                "xray_full_video",
                {
                    "video_path": str(self.video_a),
                    "dry_run": True,
                    "allow_external_api": True,
                    "confirm_outbound": True,
                },
            )
            self.assertFalse(is_err1, res1)
            self.assertEqual(res1["mode"], "dry_run_preflight")
            self.assertTrue(res1["dry_run"])
            self.assertEqual(res1["outbound_api_calls"], 0)

            # Omitted dry_run (default True) + allow_external_api=True + confirm_outbound=True -> MUST stay preflight
            is_err2, res2 = self._call_tool(
                srv,
                "xray_full_video",
                {
                    "video_path": str(self.video_a),
                    "allow_external_api": True,
                    "confirm_outbound": True,
                },
            )
            self.assertFalse(is_err2, res2)
            self.assertEqual(res2["mode"], "dry_run_preflight")
            self.assertTrue(res2["dry_run"])
            self.assertEqual(res2["outbound_api_calls"], 0)

            # Non-boolean dry_run ("false", 0, "true", 1) -> INVALID_PARAM (never coerced!)
            for bad_val in ("false", 0, "true", 1):
                is_err_b, res_b = self._call_tool(
                    srv,
                    "xray_full_video",
                    {
                        "video_path": str(self.video_a),
                        "dry_run": bad_val,
                        "allow_external_api": True,
                        "confirm_outbound": True,
                    },
                )
                self.assertTrue(is_err_b, f"dry_run={bad_val!r} must fail")
                self.assertEqual(res_b["error_code"], "INVALID_PARAM", res_b)
                self.assertEqual(res_b["outbound_api_calls"], 0)

            # Direct gate check
            self.assertFalse(
                mcp_server._enforce_outbound_gate(
                    tool_name="xray_full_video",
                    allow_external_api=True,
                    confirm_outbound=True,
                    dry_run=True,
                )
            )
            with self.assertRaises(mcp_server.SandboxError) as ctx:
                mcp_server._enforce_outbound_gate(
                    tool_name="xray_full_video",
                    allow_external_api=True,
                    confirm_outbound=True,
                    dry_run="false",
                )
            self.assertEqual(ctx.exception.code, "INVALID_PARAM")

    # 20. Red-team P0-2: Windows NTFS ADS colons, device prefixes (\\?\, \\.\, //?/, //./), and single-slash schemes
    def test_20_redteam_p0_2_ads_colon_device_prefix_and_single_slash_scheme(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            allowed = pathlib.Path(td).resolve()
            (allowed / ".env").write_text("SECRET=1\n", encoding="utf-8")
            (allowed / "mcp_server.py").write_text("# code\n", encoding="utf-8")
            srv = mcp_server.ShineMCPServer(allowed_roots=[allowed])

            ads_and_device_md = [
                str(allowed / ".env:fake.md"),
                str(allowed / "mcp_server.py:fake.md"),
                ".env:fake.md",
                r"\\?\\" + str(allowed / "out.md"),
                r"\\.\\" + str(allowed / "out.md"),
                r"\\attacker\share\out.md",
                "//attacker/share/out.md",
                "//?/" + allowed.as_posix().lstrip("/") + "/out.md",
                "//./" + allowed.as_posix().lstrip("/") + "/out.md",
                "file:/tmp/out.md",
                "concat:/tmp/a.md|/tmp/b.md",
            ]
            for target in ads_and_device_md:
                with mock.patch.object(os.path, "islink", wraps=os.path.islink) as spy_islink:
                    is_err, payload = self._call_tool(srv, "export_channel_context", {"output_path": target})
                    if target.startswith(r"\\") or target.startswith("//"):
                        for call_args in spy_islink.call_args_list:
                            self.assertFalse(
                                str(call_args[0][0]).replace("\\", "/").startswith("//"),
                                f"os.path.islink MUST NOT touch UNC path before string rejection: {call_args}",
                            )
                self.assertTrue(is_err, f"Must reject {target!r}")
                self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED", f"{target!r} -> {payload}")
                self.assertIsNotNone(mcp_server._looks_sensitive_raw(target), f"_looks_sensitive_raw missed {target!r}")

            ads_and_scheme_video = [
                str(allowed / "clip.mp4:$DATA"),
                "file:/etc/passwd",
                "concat:/tmp/a.mp4|/tmp/b.mp4",
                r"\\?\C:\Windows\System32\drivers\etc\hosts",
                r"\\attacker\share\clip.mp4",
                "//attacker/share/clip.mp4",
                "//?/C:/Windows/win.ini",
                "//./pipe/evil",
            ]
            for target in ads_and_scheme_video:
                is_err, payload = self._call_tool(srv, "eval_opening_2s", {"video_path": target})
                self.assertTrue(is_err, f"Must reject {target!r}")
                self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED", f"{target!r} -> {payload}")

            # Normal whitelisted path (including Windows C:\ drive prefix) still works!
            valid_out = allowed / "clean_context.md"
            is_err_ok, res_ok = self._call_tool(srv, "export_channel_context", {"output_path": str(valid_out)})
            self.assertFalse(is_err_ok, res_ok)
            self.assertTrue(valid_out.is_file())

    # 21. Red-team P0-3: Joined child subpath & auto-discovered default candidate symlink escapes blocked
    def test_21_redteam_p0_3_joined_subpath_symlink_escapes(self) -> None:
        with tempfile.TemporaryDirectory() as td_allowed, tempfile.TemporaryDirectory() as td_outside:
            allowed = pathlib.Path(td_allowed).resolve()
            outside = pathlib.Path(td_outside).resolve()
            clip = allowed / "ok.mp4"
            shutil.copy2(self.video_a, clip)

            outside_victim = outside / "victim.json"
            outside_db = outside / "outside.sqlite"
            _seed_sqlite_ledger(outside_db, actuals=[22.0, 23.0, 24.0, 25.0, 26.0])
            outside_data_dir = outside / "outside-personal"
            outside_ledger = _seed_personal_ledger(outside_data_dir, count=6)

            srv = mcp_server.ShineMCPServer(allowed_roots=[allowed])
            real_realpath = os.path.realpath

            # Vector A: slice_out_dir child clip_2s.mp4 / clip_2s.tmp.mp4 / clip_5s.mp4 / clip_5s.tmp.mp4 / manifest.json escapes
            slice_dir = allowed / "slices"
            slice_dir.mkdir()
            for child_name in ("clip_2s.mp4", "clip_2s.tmp.mp4", "clip_5s.mp4", "clip_5s.tmp.mp4", "manifest.json"):
                target_child = slice_dir / child_name

                def _fake_rp_slice(p: str, _tc: pathlib.Path = target_child, **kwargs: Any) -> str:
                    if os.path.normcase(str(p)) == os.path.normcase(str(_tc)):
                        return str(outside_victim)
                    return real_realpath(p, **kwargs)

                with mock.patch.object(os.path, "realpath", side_effect=_fake_rp_slice):
                    is_err, payload = self._call_tool(
                        srv,
                        "eval_opening_2s",
                        {"video_path": str(clip), "slice_out_dir": str(slice_dir)},
                    )
                    self.assertTrue(is_err, f"Expected symlink rejection for {child_name}: {payload}")
                    self.assertEqual(payload["error_code"], "PATH_NOT_ALLOWED")

            # Vector A2: export_channel_context single-hop symlink inside allowed root rejected BEFORE resolve()
            sym_md = allowed / "link_out.md"
            orig_is_sym = pathlib.Path.is_symlink

            def _fake_is_sym(self_p: pathlib.Path) -> bool:
                if os.path.normcase(str(self_p)) == os.path.normcase(str(sym_md)):
                    return True
                return orig_is_sym(self_p)

            with mock.patch.object(pathlib.Path, "is_symlink", _fake_is_sym):
                is_err_sym, payload_sym = self._call_tool(
                    srv,
                    "export_channel_context",
                    {"output_path": str(sym_md)},
                )
                self.assertTrue(is_err_sym, f"Single-hop symlink output_path must be rejected: {payload_sym}")
                self.assertEqual(payload_sym["error_code"], "PATH_NOT_ALLOWED")

            # Vector A3: slice_out_dir itself as symlink + mm_engine direct tmp/dst symlink defense-in-depth
            def _fake_dir_sym(self_p: pathlib.Path) -> bool:
                if os.path.normcase(str(self_p)) == os.path.normcase(str(slice_dir)):
                    return True
                return orig_is_sym(self_p)

            with mock.patch.object(pathlib.Path, "is_symlink", _fake_dir_sym):
                is_err_d, payload_d = self._call_tool(
                    srv, "eval_opening_2s", {"video_path": str(clip), "slice_out_dir": str(slice_dir)}
                )
                self.assertTrue(is_err_d, payload_d)
                self.assertEqual(payload_d["error_code"], "PATH_NOT_ALLOWED", payload_d)

            from personal import mm_engine
            dst_2s = slice_dir / "clip_2s.mp4"
            tmp_2s = slice_dir / "clip_2s.tmp.mp4"

            def _fake_tmp_sym(self_p: pathlib.Path) -> bool:
                if os.path.normcase(str(self_p)) == os.path.normcase(str(tmp_2s)):
                    return True
                return orig_is_sym(self_p)

            with mock.patch.object(pathlib.Path, "is_symlink", _fake_tmp_sym):
                with self.assertRaises(ValueError):
                    mm_engine.slice_strict_2s_mp4(clip, dst_2s)
                with self.assertRaises(ValueError):
                    mm_engine.slice_strict_5s_mp4(clip, dst_2s)
            self.assertFalse(outside_victim.exists())

            # Vector B: data_dir/loop_experience_ledger.json escapes via realpath
            pdir = allowed / "pdata"
            pdir.mkdir()
            ledger_child = pdir / "loop_experience_ledger.json"

            def _fake_rp_pdata(p: str, **kwargs: Any) -> str:
                if os.path.normcase(str(p)) == os.path.normcase(str(ledger_child)):
                    return str(outside_ledger)
                return real_realpath(p, **kwargs)

            with mock.patch.object(os.path, "realpath", side_effect=_fake_rp_pdata):
                is_err_b, payload_b = self._call_tool(srv, "query_account_ledger", {"data_dir": str(pdir)})
            self.assertTrue(is_err_b, payload_b)
            self.assertEqual(payload_b["error_code"], "PATH_NOT_ALLOWED", payload_b)

            # Vector C: auto-discovered _default_sqlite_candidate() (allowed/local.sqlite) escapes via realpath
            local_sq = allowed / "local.sqlite"
            local_sq.write_bytes(b"placeholder")

            def _fake_rp_sq(p: str, **kwargs: Any) -> str:
                if os.path.normcase(str(p)) == os.path.normcase(str(local_sq)):
                    return str(outside_db)
                return real_realpath(p, **kwargs)

            with mock.patch.object(os.path, "realpath", side_effect=_fake_rp_sq):
                is_err_c, payload_c = self._call_tool(srv, "query_account_ledger", {})
            self.assertTrue(is_err_c, payload_c)
            self.assertEqual(payload_c["error_code"], "PATH_NOT_ALLOWED", payload_c)
            local_sq.unlink()

            # Vector D: auto-discovered _default_data_dir_candidate() (allowed/personal-data/loop_experience_ledger.json) escapes
            auto_pdir = allowed / "personal-data"
            auto_pdir.mkdir()
            auto_ledger = auto_pdir / "loop_experience_ledger.json"
            auto_ledger.write_text("{}", encoding="utf-8")

            def _fake_rp_auto_pl(p: str, **kwargs: Any) -> str:
                if os.path.normcase(str(p)) == os.path.normcase(str(auto_ledger)):
                    return str(outside_ledger)
                return real_realpath(p, **kwargs)

            with mock.patch.object(os.path, "realpath", side_effect=_fake_rp_auto_pl):
                is_err_d, payload_d = self._call_tool(srv, "query_account_ledger", {})
            self.assertTrue(is_err_d, payload_d)
            self.assertEqual(payload_d["error_code"], "PATH_NOT_ALLOWED", payload_d)

    # 22. Red-team P0-4: Cross-ledger dedup by opening_sha12 prevents <5 cold-start bypass & prioritizes official 24-25h
    def test_22_redteam_p0_4_cross_ledger_opening_sha12_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            db_path = root / "local.sqlite"
            data_dir = root / "personal-data"
            data_dir.mkdir()

            # Seed 3 exact opening hashes in SQLite (official 24-25h settled, actuals 25/27/29)
            _seed_sqlite_ledger(db_path, actuals=[25.0, 27.0, 29.0], series="creator_dedup")
            shared_op16s = [hashlib.sha256(f"op-{i}".encode()).hexdigest()[:16] for i in range(3)]

            # Import the SAME 3 openings into personal JSON ledger with different actuals (45/47/49)
            dup_items = []
            for i, op16 in enumerate(shared_op16s):
                dup_items.append({
                    "opening_sha16": op16,
                    "actual_pct": 45.0 + i * 2.0,
                    "actual_5s_pct": 30.0,
                    "vec": [0.5] * len(mm_engine.UNIVERSAL_18D_KEYS),
                    "confirmed_24h": True,
                })
            loop_memory.import_history_references(
                data_dir,
                account_scope="default",
                track="talk",
                tier="tier3_flagship",
                model_id="gemini-test",
                modality="native_video_audio_2s",
                source_has_audio=True,
                bank_sha=None,
                items=dup_items,
            )
            lock_f = data_dir / ".shine_data_write.lock"
            if lock_f.exists():
                lock_f.unlink()

            srv = mcp_server.ShineMCPServer(allowed_roots=[root])
            is_err, res = self._call_tool(
                srv,
                "query_account_ledger",
                {"db_path": str(db_path), "data_dir": str(data_dir), "export_context_md": True},
            )
            self.assertFalse(is_err, res)
            # 3 overlapping records across 2 stores MUST deduplicate to 3 (NOT 6!)
            self.assertEqual(res["reference_count"], 3, res)
            self.assertEqual(res["deduplicated_overlap_count"], 3, res)
            self.assertEqual(res["status"], "insufficient_references")
            self.assertFalse(res["baseline_ready"])
            self.assertIsNone(res["recent5_mean_2s_jump_pct"])
            # Official 24-25h settled records MUST beat imported references
            self.assertEqual(len(res["recent_5_records"]), 3)
            for rec in res["recent_5_records"]:
                self.assertEqual(rec["source_store"], "sqlite_local")
                self.assertIn(rec["actual_2s_jump_pct"], (25.0, 27.0, 29.0))

    # 23. Red-team P1-1a: Sensitive param substring blocking & strict unknown param rejection
    def test_23_redteam_p1_1_secret_param_substrings_and_unknown_args(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        secret_arg_names = (
            "gemini_api_key",
            "ark_api_key",
            "doubao_api_key",
            "openai_api_key",
            "deepseek_api_key",
            "token",
            "auth_header",
            "client_secret_value",
        )
        for key_name in secret_arg_names:
            canary_val = f"sk-CanarySecretFor_{key_name}_1234567890"
            is_err, payload = self._call_tool(
                srv,
                "eval_opening_2s",
                {"video_path": str(self.video_a), key_name: canary_val},
            )
            self.assertTrue(is_err, key_name)
            self.assertEqual(payload["error_code"], "SECRET_IN_ARGUMENTS_FORBIDDEN", f"{key_name}: {payload}")
            self.assertNotIn(canary_val, json.dumps(payload, ensure_ascii=False))

        # Unknown extra non-secret parameters MUST be rejected with INVALID_PARAM
        is_err_u, payload_u = self._call_tool(
            srv,
            "eval_opening_2s",
            {"video_path": str(self.video_a), "unexpected_extra_flag": True},
        )
        self.assertTrue(is_err_u, payload_u)
        self.assertEqual(payload_u["error_code"], "INVALID_PARAM", payload_u)

        is_err_u2, payload_u2 = self._call_tool(
            srv,
            "query_account_ledger",
            {"unknown_option": "abc"},
        )
        self.assertTrue(is_err_u2, payload_u2)
        self.assertEqual(payload_u2["error_code"], "INVALID_PARAM", payload_u2)

    # 24. Red-team P1-1b & P1-1c: Disk scrub on export_channel_context + unknown_possible_billed on mid-flight error
    def test_24_redteam_p1_1_disk_scrub_and_outbound_exception_billing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            out_md = root / "scrubbed_context.md"
            fake_key = "AIzaSyDiskScrubCanary1234567890ABCDEF"
            fake_env_tok = "UltraSecretEnvTokenXYZ987654321"
            srv = mcp_server.ShineMCPServer(allowed_roots=[root])

            with mock.patch.dict(os.environ, {"CUSTOM_SERVICE_TOKEN": fake_env_tok}, clear=False), \
                 mock.patch.object(
                     mcp_server,
                     "render_channel_audience_context_md",
                     return_value=f"# Channel Audience Context\nLeak1={fake_key}\nLeak2={fake_env_tok}\n",
                 ):
                is_err, res = self._call_tool(srv, "export_channel_context", {"output_path": str(out_md)})

            self.assertFalse(is_err, res)
            disk_text = out_md.read_text(encoding="utf-8")
            self.assertNotIn(fake_key, disk_text)
            self.assertNotIn(fake_env_tok, disk_text)
            self.assertEqual(disk_text.count("[REDACTED_SECRET]"), 2)

        # Outbound exception AFTER passing outbound gate -> MUST report "unknown_possible_billed" (NOT 0!)
        srv_m = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        fake_gem = "AIzaSyMidFlightCrashKey1234567890XYZ"
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": fake_gem}, clear=False):
            with mock.patch.object(
                jev_xray,
                "analyze_video_xray",
                side_effect=RuntimeError(f"HTTP 504 timeout with {fake_gem}"),
            ):
                is_err_x, pay_x = self._call_tool(
                    srv_m,
                    "xray_full_video",
                    {
                        "video_path": str(self.video_a),
                        "dry_run": False,
                        "allow_external_api": True,
                        "confirm_outbound": True,
                    },
                )
            self.assertTrue(is_err_x, pay_x)
            self.assertEqual(pay_x["outbound_api_calls"], "unknown_possible_billed", pay_x)
            self.assertNotIn(fake_gem, json.dumps(pay_x, ensure_ascii=False))

            import semantic as sem_mod
            with mock.patch.object(
                sem_mod,
                "run_semantic_challenger",
                side_effect=RuntimeError("upstream interrupted"),
            ):
                is_err_e, pay_e = self._call_tool(
                    srv_m,
                    "eval_opening_2s",
                    {
                        "video_path": str(self.video_a),
                        "allow_external_api": True,
                        "confirm_outbound": True,
                    },
                )
            self.assertTrue(is_err_e, pay_e)
            self.assertEqual(pay_e["outbound_api_calls"], "unknown_possible_billed", pay_e)

            with mock.patch.object(
                sem_mod,
                "compare_openings_ab_ba",
                side_effect=RuntimeError("second pass timeout"),
            ):
                is_err_c, pay_c = self._call_tool(
                    srv_m,
                    "compare_ab",
                    {
                        "video_a": str(self.video_a),
                        "video_b": str(self.video_b),
                        "window": "0-2s",
                        "allow_external_api": True,
                        "confirm_outbound": True,
                    },
                )
            self.assertTrue(is_err_c, pay_c)
            self.assertEqual(pay_c["outbound_api_calls"], "unknown_possible_billed", pay_c)

    # 25. Red-team P1-2a & P1-2b: readOnlyHint=False on writer tools + Content-Length bounds check (-32600)
    def test_25_redteam_p1_2_readonly_hints_and_content_length_bounds(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        tools_by_name = {t["name"]: t for t in srv.list_tools()}
        self.assertFalse(tools_by_name["eval_opening_2s"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools_by_name["export_channel_context"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools_by_name["query_account_ledger"]["annotations"]["readOnlyHint"])

        # Subprocess framed stdio: negative, zero, and >2_000_000 Content-Length MUST return -32600
        proc = subprocess.Popen(
            [
                sys.executable, "-B", "-X", "utf8",
                str(ROOT / "mcp_server.py"),
                "--allowed-root", str(self.media_dir),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            wire = (
                b"Content-Length: -1\r\n\r\n"
                b"Content-Length: 0\r\n\r\n"
                b"Content-Length: 2000001\r\n\r\n"
            )
            stdout_b, stderr_b = proc.communicate(wire, timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()

        self.assertEqual(proc.returncode, 0, stderr_b.decode("utf-8", "replace"))
        out_txt = stdout_b.decode("utf-8")
        # Expect 3 framed JSON-RPC -32600 error responses
        self.assertEqual(out_txt.count('"-32600"') + out_txt.count("-32600"), 3, out_txt)

        # Also test overlong 2nd header line in Content-Length framing and overlong NDJSON line safely return -32600
        for bad_wire in (
            b"Content-Length: 10\r\nX-Overflow: " + (b"A" * 5000) + b"\r\n\r\n",
            (b"B" * (mcp_server.MAX_CONTENT_LENGTH_BYTES + 1024)),
        ):
            p2 = subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", str(ROOT / "mcp_server.py"), "--allowed-root", str(self.media_dir)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            try:
                out2, err2 = p2.communicate(bad_wire, timeout=15)
            finally:
                if p2.poll() is None:
                    p2.kill()
            self.assertEqual(p2.returncode, 0, err2.decode("utf-8", "replace"))
            self.assertIn("-32600", out2.decode("utf-8", "replace"))

    # 26. Red-team P1-2c & P1-2d: compare_ab window alignment (2s vs 5s) + SKILL.md hygiene
    def test_26_redteam_p1_2_compare_ab_window_alignment_and_skill_md(self) -> None:
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])

        # Local 0-2s uses 2s prompt (NOT 5s prompt!)
        is_err_2s, res_2s = self._call_tool(
            srv, "compare_ab", {"video_a": str(self.video_a), "video_b": str(self.video_b), "window": "0-2s"}
        )
        self.assertFalse(is_err_2s, res_2s)
        self.assertEqual(res_2s["window"], "0-2s")
        self.assertEqual(res_2s["swapped_pk_prompts"]["window"], "0-2s")
        self.assertEqual(res_2s["swapped_pk_prompts"]["protocol"], "swapped_order_ab_ba_2s")
        self.assertIn("2.000 秒", res_2s["swapped_pk_prompts"]["fwd_a_then_b"])
        self.assertNotIn("5.000 秒", res_2s["swapped_pk_prompts"]["fwd_a_then_b"])

        # Local 0-5s uses 5s prompt
        is_err_5s, res_5s = self._call_tool(
            srv, "compare_ab", {"video_a": str(self.video_a), "video_b": str(self.video_b), "window": "0-5s"}
        )
        self.assertFalse(is_err_5s, res_5s)
        self.assertEqual(res_5s["window"], "0-5s")
        self.assertIn("5.000 秒", res_5s["swapped_pk_prompts"]["fwd_a_then_b"])

        # Live 0-5s MUST honestly reject with UNSUPPORTED_LIVE_WINDOW & 0 outbound calls (never falsely label "0-5s"!)
        with mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("Must not call network")), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyFakeKeyCompareWindow1234567890"}, clear=False):
            is_err_live5, res_live5 = self._call_tool(
                srv,
                "compare_ab",
                {
                    "video_a": str(self.video_a),
                    "video_b": str(self.video_b),
                    "window": "0-5s",
                    "allow_external_api": True,
                    "confirm_outbound": True,
                },
            )
        self.assertTrue(is_err_live5, res_live5)
        self.assertEqual(res_live5["error_code"], "UNSUPPORTED_LIVE_WINDOW", res_live5)
        self.assertEqual(res_live5["outbound_api_calls"], 0)

        # Live 0-2s (mocked) succeeds with window="0-2s"
        import semantic as sem_mod
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyFakeKeyCompareWindow1234567890"}, clear=False), \
             mock.patch.object(
                 sem_mod,
                 "compare_openings_ab_ba",
                 return_value={"winner": "A", "api_calls_count": 2, "shadow_only": True},
             ):
            is_err_live2, res_live2 = self._call_tool(
                srv,
                "compare_ab",
                {
                    "video_a": str(self.video_a),
                    "video_b": str(self.video_b),
                    "window": "0-2s",
                    "allow_external_api": True,
                    "confirm_outbound": True,
                },
            )
        self.assertFalse(is_err_live2, res_live2)
        self.assertEqual(res_live2["window"], "0-2s")
        self.assertEqual(res_live2["winner_declared"], "A")

        # Verify SKILL.md platform python3/python note, no redundant env in JSON snippet, and sample JSON present
        skill_txt = (ROOT / "skills" / "shine-mcp" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("python3", skill_txt)
        self.assertIn("Windows", skill_txt)
        self.assertIn('"query_account_ledger"', skill_txt)
        self.assertIn("google-genai", skill_txt)
        self.assertIn("唯一提供 `dry_run`", skill_txt)
        self.assertNotIn('"SHINE_MCP_ALLOWED_ROOTS": "/abs/path/to/your/videos"', skill_txt)

    # 27. RC2: Real demo/rain/ridge dual-write unified content_id_v1 dedup -> 3 refs, 3 overlap, baseline_ready=False
    def test_27_rc2_real_clips_dual_write_unified_content_id_dedup(self) -> None:
        import datetime as dt
        import types
        scripts_dir = str(ROOT / "skills" / "opening-2s" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import media as media_mod
        import opening as opening_mod

        clips = [ROOT / "examples" / "demo.mp4", ROOT / "examples" / "rain.mp4", ROOT / "examples" / "ridge.mp4"]
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            db_path = root / "local.sqlite"
            data_dir = root / "personal-data"
            data_dir.mkdir()

            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("CREATE TABLE IF NOT EXISTS log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
                t0 = dt.datetime(2026, 12, 20, 10, 0, 0, tzinfo=dt.timezone.utc)
                import_items = []
                for idx, clip in enumerate(clips):
                    ev = media_mod.inspect_opening(clip)
                    t_pred = t0 + dt.timedelta(days=idx)
                    t_pub = t_pred + dt.timedelta(minutes=5)
                    t_cap = t_pub + dt.timedelta(hours=24, minutes=15)
                    t_now = t_cap + dt.timedelta(minutes=5)
                    card = opening_mod.predict(conn, "default", ev, t_pred)
                    s_args = types.SimpleNamespace(
                        card=card["card"],
                        series="default",
                        video=str(clip),
                        post=str(7100000001 + idx),
                        published=t_pub.isoformat(),
                        captured=t_cap.isoformat(),
                        jump=28.0 + idx * 4.0,
                        confirm_native_organic=True,
                    )
                    opening_mod.settle(conn, s_args, t_now)
                    conn.commit()

                    sl = mm_engine.slice_strict_2s_mp4(clip, root / f"slice_{idx}.mp4")
                    self.assertEqual(sl["opening_content_id_v1"], ev["opening"])
                    self.assertNotEqual(sl["sha256"][:12], ev["opening"][:12])
                    import_items.append({
                        "opening_sha16": sl["sha256"][:16],
                        "opening_content_id_v1": sl["opening_content_id_v1"],
                        "actual_pct": 55.0 + idx * 4.0,
                        "actual_5s_pct": 42.0,
                        "vec": [0.5] * len(mm_engine.UNIVERSAL_18D_KEYS),
                        "confirmed_24h": True,
                    })
            finally:
                conn.close()

            loop_memory.import_history_references(
                data_dir,
                account_scope="default",
                track="talk",
                tier="tier3_flagship",
                model_id="gemini-test",
                modality="native_video_audio_2s",
                source_has_audio=True,
                bank_sha=None,
                items=import_items,
            )
            lock_f = data_dir / ".shine_data_write.lock"
            if lock_f.exists():
                lock_f.unlink()

            db_sha_before = hashlib.sha256(db_path.read_bytes()).hexdigest()
            pl_path = loop_memory.ledger_path(data_dir)
            pl_sha_before = hashlib.sha256(pl_path.read_bytes()).hexdigest()

            srv = mcp_server.ShineMCPServer(allowed_roots=[root])
            is_err, res = self._call_tool(
                srv,
                "query_account_ledger",
                {"db_path": str(db_path), "data_dir": str(data_dir), "series": "default"},
            )
            self.assertFalse(is_err, res)
            self.assertEqual(res["reference_count"], 3, res)
            self.assertEqual(res["deduplicated_overlap_count"], 3, res)
            self.assertFalse(res["baseline_ready"], res)
            self.assertEqual(res["status"], "insufficient_references", res)
            self.assertEqual(res["cross_store_identity_status"], "unified_content_id_v1", res)
            self.assertEqual(res["unlinked_legacy_personal_count"], 0, res)
            self.assertEqual(len(res["recent_5_records"]), 3)
            for rec in res["recent_5_records"]:
                self.assertEqual(rec["source_store"], "sqlite_local")
                self.assertIn(rec["actual_2s_jump_pct"], (28.0, 32.0, 36.0))
            self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), db_sha_before)
            self.assertEqual(hashlib.sha256(pl_path.read_bytes()).hexdigest(), pl_sha_before)

    # 28. RC2: Legacy unlinked personal records (no content_id_v1) MUST stay separated and NEVER inflate 3+3->6
    def test_28_rc2_legacy_unlinked_stores_never_cross_5_ref_threshold(self) -> None:
        import datetime as dt
        import types
        scripts_dir = str(ROOT / "skills" / "opening-2s" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import media as media_mod
        import opening as opening_mod

        clips = [ROOT / "examples" / "demo.mp4", ROOT / "examples" / "rain.mp4", ROOT / "examples" / "ridge.mp4"]
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            db_path = root / "local.sqlite"
            data_dir = root / "personal-data"
            data_dir.mkdir()

            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("CREATE TABLE IF NOT EXISTS log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
                t0 = dt.datetime(2026, 12, 20, 10, 0, 0, tzinfo=dt.timezone.utc)
                legacy_items = []
                for idx, clip in enumerate(clips):
                    ev = media_mod.inspect_opening(clip)
                    t_pred = t0 + dt.timedelta(days=idx)
                    t_pub = t_pred + dt.timedelta(minutes=5)
                    t_cap = t_pub + dt.timedelta(hours=24, minutes=15)
                    t_now = t_cap + dt.timedelta(minutes=5)
                    card = opening_mod.predict(conn, "default", ev, t_pred)
                    s_args = types.SimpleNamespace(
                        card=card["card"],
                        series="default",
                        video=str(clip),
                        post=str(7200000001 + idx),
                        published=t_pub.isoformat(),
                        captured=t_cap.isoformat(),
                        jump=29.0 + idx * 3.0,
                        confirm_native_organic=True,
                    )
                    opening_mod.settle(conn, s_args, t_now)
                    conn.commit()
                    sl = mm_engine.slice_strict_2s_mp4(clip, root / f"leg_{idx}.mp4")
                    # Omit opening_content_id_v1 to simulate legacy personal ledger
                    legacy_items.append({
                        "opening_sha16": sl["sha256"][:16],
                        "actual_pct": 61.0 + idx * 2.0,
                        "vec": [0.5] * len(mm_engine.UNIVERSAL_18D_KEYS),
                        "confirmed_24h": True,
                    })
            finally:
                conn.close()

            loop_memory.import_history_references(
                data_dir,
                account_scope="default",
                track="talk",
                tier="tier3_flagship",
                model_id="gemini-test",
                modality="native_video_audio_2s",
                source_has_audio=True,
                bank_sha=None,
                items=legacy_items,
            )
            lock_f = data_dir / ".shine_data_write.lock"
            if lock_f.exists():
                lock_f.unlink()

            srv = mcp_server.ShineMCPServer(allowed_roots=[root])
            is_err, res = self._call_tool(
                srv,
                "query_account_ledger",
                {"db_path": str(db_path), "data_dir": str(data_dir), "series": "default"},
            )
            self.assertFalse(is_err, res)
            self.assertEqual(res["reference_count"], 3, res)
            self.assertFalse(res["baseline_ready"], res)
            self.assertEqual(res["cross_store_identity_status"], "unlinked_legacy_stores_separated", res)
            self.assertEqual(res["unlinked_legacy_personal_count"], 3, res)
            self.assertIsNone(res["recent5_mean_2s_jump_pct"])

    # 29. RC2: xray_full_video rejects out-of-window checkpoints (5s + 8s, 60s > duration) before slicing/outbound
    def test_29_rc2_xray_5s_and_overduration_checkpoints_rejected(self) -> None:
        clip_17s = _make_mp4(self.media_dir / "clip_17s.mp4", color="#224466", dur=17.0, freq=440)
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        # 5s scope + 8.0s checkpoint on 17s video MUST fail in both dry-run and live attempts with 0 calls
        for extra in ({"dry_run": True}, {"dry_run": False, "allow_external_api": True, "confirm_outbound": True}):
            is_err, res = self._call_tool(
                srv,
                "xray_full_video",
                {"video_path": str(clip_17s), "scan_scope": "5s", "checkpoints": [8.0], **extra},
            )
            self.assertTrue(is_err, res)
            self.assertEqual(res["error_code"], "INVALID_PARAM", res)
            self.assertEqual(res["outbound_api_calls"], 0)

        # Over-duration checkpoint (60s on 17s clip) MUST fail instead of silently clamping to 16.85s
        for scope in ("5s", "full"):
            is_err60, res60 = self._call_tool(
                srv,
                "xray_full_video",
                {"video_path": str(clip_17s), "scan_scope": scope, "checkpoints": [60.0], "dry_run": True},
            )
            self.assertTrue(is_err60, res60)
            self.assertEqual(res60["error_code"], "INVALID_PARAM", res60)

        # Valid in-window 5s checkpoints succeed and emit identical effective_checkpoints in dry-run & live stub
        is_err_ok, res_ok = self._call_tool(
            srv,
            "xray_full_video",
            {"video_path": str(clip_17s), "scan_scope": "5s", "checkpoints": [2.0, 4.5], "dry_run": True},
        )
        self.assertFalse(is_err_ok, res_ok)
        self.assertEqual(res_ok["effective_checkpoints"], [2.0, 4.5])
        self.assertEqual(res_ok["xray"]["checkpoints_s"], [2.0, 4.5])

        from personal import jev_xray
        seen_live_cps: list[list[float]] = []

        def _fake_analyze(vpath: pathlib.Path, **kwargs: Any) -> dict[str, Any]:
            seen_live_cps.append(list(kwargs.get("checkpoints") or []))
            return {"ok": True, "checkpoints": list(kwargs.get("checkpoints") or []), "outbound_calls": 2}

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyFakeXrayScope1234567890"}, clear=False), \
             mock.patch.object(jev_xray, "analyze_video_xray", side_effect=_fake_analyze):
            is_err_live, res_live = self._call_tool(
                srv,
                "xray_full_video",
                {
                    "video_path": str(clip_17s),
                    "scan_scope": "5s",
                    "checkpoints": [2.0, 4.5],
                    "dry_run": False,
                    "allow_external_api": True,
                    "confirm_outbound": True,
                },
            )
        self.assertFalse(is_err_live, res_live)
        self.assertEqual(seen_live_cps, [[2.0, 4.5]])
        self.assertEqual(res_live["effective_checkpoints"], [2.0, 4.5])

    # 30. RC2: Explicit null & wrong-type booleans rejected across ALL tools including use_demo_sample branch
    def test_30_rc2_strict_null_and_demo_branch_schema_validation(self) -> None:
        demo = ROOT / "examples" / "demo.mp4"
        rain = ROOT / "examples" / "rain.mp4"
        srv = mcp_server.ShineMCPServer(allowed_roots=[ROOT / "examples"])
        bad_cases = [
            ("xray_full_video", {"video_path": str(demo), "dry_run": None}),
            ("xray_full_video", {"video_path": str(demo), "allow_external_api": None}),
            ("xray_full_video", {"video_path": str(demo), "use_motion_strip": None}),
            ("xray_full_video", {"use_demo_sample": True, "allow_external_api": "yes"}),
            ("xray_full_video", {"use_demo_sample": True, "dry_run": None}),
            ("xray_full_video", {"use_demo_sample": True, "confirm_outbound": 1}),
            ("eval_opening_2s", {"video_path": str(demo), "allow_external_api": None}),
            ("compare_ab", {"video_a": str(demo), "video_b": str(rain), "allow_external_api": None}),
            ("query_account_ledger", {"export_context_md": None}),
            ("export_channel_context", {"allow_overwrite": None}),
        ]
        for tool_name, bad_args in bad_cases:
            is_err, payload = self._call_tool(srv, tool_name, bad_args)
            self.assertTrue(is_err, f"{tool_name} {bad_args} unexpectedly succeeded: {payload}")
            self.assertEqual(payload["error_code"], "INVALID_PARAM", f"{tool_name} {bad_args}: {payload}")
            self.assertEqual(payload["outbound_api_calls"], 0)

    # 31. RC2: Real OS reparse-point / junction / symlink escape rejection without mocking realpath
    def test_31_rc2_real_os_reparse_point_escape_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td).resolve()
            allowed = base / "allowed"
            outside = base / "outside"
            allowed.mkdir()
            outside.mkdir()
            outside_vid = _make_mp4(outside / "secret.mp4", color="#335577", dur=3.0, freq=440)
            outside_db = outside / "secret.sqlite"
            _seed_sqlite_ledger(outside_db, actuals=[25.0, 26.0, 27.0, 28.0, 29.0])

            link_dir = allowed / "linked_outside"
            created_real_link = False
            try:
                os.symlink(outside, link_dir, target_is_directory=True)
                created_real_link = True
            except OSError:
                if os.name == "nt":
                    r = subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(link_dir), str(outside)],
                        capture_output=True,
                    )
                    created_real_link = (r.returncode == 0 and link_dir.exists())

            self.assertTrue(created_real_link, "Expected real symlink or Windows NTFS junction to be created")
            srv = mcp_server.ShineMCPServer(allowed_roots=[allowed])
            try:
                is_err_v, p_v = self._call_tool(srv, "eval_opening_2s", {"video_path": str(link_dir / "secret.mp4")})
                self.assertTrue(is_err_v, p_v)
                self.assertEqual(p_v["error_code"], "PATH_NOT_ALLOWED", p_v)

                is_err_db, p_db = self._call_tool(srv, "query_account_ledger", {"db_path": str(link_dir / "secret.sqlite")})
                self.assertTrue(is_err_db, p_db)
                self.assertEqual(p_db["error_code"], "PATH_NOT_ALLOWED", p_db)

                is_err_md, p_md = self._call_tool(
                    srv, "export_channel_context", {"output_path": str(link_dir / "escape.md")}
                )
                self.assertTrue(is_err_md, p_md)
                self.assertEqual(p_md["error_code"], "PATH_NOT_ALLOWED", p_md)
                self.assertFalse((outside / "escape.md").exists())
            finally:
                if link_dir.exists() or link_dir.is_symlink():
                    try:
                        link_dir.rmdir() if os.name == "nt" else link_dir.unlink()
                    except OSError:
                        pass

    # 32. RC2: Sandbox truth provenance, blind mode, non-featured seat mismatch guard & README.en.md generated-block parity
    def test_32_rc2_sandbox_provenance_blind_mode_and_readme_en_blocks(self) -> None:
        html_txt = (ROOT / "docs" / "pages_index.html").read_text(encoding="utf-8")
        # No uniform 24h claim on the mixed-window theater sandbox
        self.assertNotIn("24h 抖音真实后台留存曲线对账单", html_txt)
        self.assertNotIn("Reveal 24h Real Douyin Backend Retention Curve", html_txt)
        # Explicit blind mode default & mode toggle
        self.assertIn("blindMode: true", html_txt)
        self.assertIn('data-th-mode="blind"', html_txt)
        self.assertIn('data-th-mode="replay"', html_txt)
        # Explicit pre-publish miss vs post-hoc v3.0 calibration backtest & EP01 interpolation
        self.assertIn("T+5h11m", html_txt)
        self.assertIn("personal_ip_lab_v3.0", html_txt)
        self.assertIn("当时发前误判放行", html_txt)
        self.assertIn("PRE-PUBLISH MISS", html_txt)
        self.assertIn("线性插值", html_txt)
        self.assertIn("Linear Interp", html_txt)
        self.assertIn("no_logged_exit_yet", html_txt)
        self.assertIn("data-match-state", html_txt)

        # Verify README.en.md generated blocks match public_metrics.json verbatim
        scripts_dir = str(ROOT / "skills" / "opening-2s" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import verify_offline as vo
        metrics = json.loads((ROOT / "examples" / "public_metrics.json").read_text(encoding="utf-8"))
        blocks = vo.render_blocks(metrics)
        en_raw = (ROOT / "README.en.md").read_text(encoding="utf-8").replace("\r\n", "\n")
        seen_en: set[str] = set()
        for m in vo.BLOCK_RE.finditer(en_raw):
            key = m.group(2)
            body = m.group(3) or ""
            self.assertIn(key, blocks, f"README.en.md unknown block {key}")
            self.assertEqual(body, blocks[key], f"README.en.md generated block mismatch: {key}")
            seen_en.add(key)
        self.assertTrue(
            {"MAIN_EN", "RESEARCH_EN", "PAIRWISE_EN", "LOOP_CHRONO_EN"}.issubset(seen_en),
            f"README.en.md missing generated blocks: {seen_en}",
        )

    # 33. RC3: Raw-float checkpoint bounds checked BEFORE rounding (5.001/5.004/16.854/0.7999 vs 0.800/5.000/16.850)
    def test_33_rc3_raw_float_checkpoint_bounds_precheck_demo_and_live_stub(self) -> None:
        clip_17s = _make_mp4(self.media_dir / "clip_17s_rc3.mp4", color="#224466", dur=17.0, freq=440)
        srv = mcp_server.ShineMCPServer(allowed_roots=[self.media_dir])
        probed = jev_xray.probe_video_info(clip_17s)
        self.assertEqual(probed["duration_s"], 17.0, probed)

        invalid_matrix = [
            ("5s", [5.001]),
            ("5s", [5.004]),
            ("full", [16.854]),
            ("5s", [0.7999]),
            ("full", [0.7999]),
            ("5s", [True]),
            ("5s", [float("nan")]),
            ("5s", [float("inf")]),
        ]

        live_calls: list[list[float]] = []

        def _forbid_analyze(*args: Any, **kwargs: Any) -> dict[str, Any]:
            live_calls.append(list(kwargs.get("checkpoints") or []))
            raise AssertionError("analyze_video_xray MUST NOT be invoked on invalid checkpoints")

        def _forbid_slice(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("FFmpeg slicing MUST NOT occur on invalid checkpoints")

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyFakeRc3BoundsKey1234567890"}, clear=False), \
             mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("No outbound network")), \
             mock.patch.object(jev_xray, "call_gemini_decision_stdlib", side_effect=AssertionError("No outbound Gemini call")), \
             mock.patch.object(jev_xray, "analyze_video_xray", side_effect=_forbid_analyze), \
             mock.patch.object(jev_xray, "make_causal_prefix_mp4", side_effect=_forbid_slice), \
             mock.patch.object(jev_xray, "make_motion_strip_jpg", side_effect=_forbid_slice):
            for scope, bad_cps in invalid_matrix:
                # (a) precheck dry_run=True
                is_err, res = self._call_tool(
                    srv, "xray_full_video",
                    {"video_path": str(clip_17s), "scan_scope": scope, "checkpoints": bad_cps, "dry_run": True},
                )
                self.assertTrue(is_err, f"dry_run should reject {scope} {bad_cps}: {res}")
                self.assertEqual(res["error_code"], "INVALID_PARAM", res)
                self.assertEqual(res["outbound_api_calls"], 0)

                # (b) demo branch
                is_err_d, res_d = self._call_tool(
                    srv, "xray_full_video",
                    {"use_demo_sample": True, "scan_scope": scope, "checkpoints": bad_cps},
                )
                self.assertTrue(is_err_d, f"demo should reject {scope} {bad_cps}: {res_d}")
                self.assertEqual(res_d["error_code"], "INVALID_PARAM", res_d)
                self.assertEqual(res_d["outbound_api_calls"], 0)

                # (c) live stub path (double-confirmed, dry_run=False)
                is_err_l, res_l = self._call_tool(
                    srv, "xray_full_video",
                    {
                        "video_path": str(clip_17s),
                        "scan_scope": scope,
                        "checkpoints": bad_cps,
                        "dry_run": False,
                        "allow_external_api": True,
                        "confirm_outbound": True,
                    },
                )
                self.assertTrue(is_err_l, f"live should reject {scope} {bad_cps}: {res_l}")
                self.assertEqual(res_l["error_code"], "INVALID_PARAM", res_l)
                self.assertEqual(res_l["outbound_api_calls"], 0)

            # Demo-specific boundary: demo duration is 15.2s -> max_valid is 15.05s, so 15.054 MUST fail
            is_err_demo_hi, res_demo_hi = self._call_tool(
                srv, "xray_full_video",
                {"use_demo_sample": True, "scan_scope": "full", "checkpoints": [15.054]},
            )
            self.assertTrue(is_err_demo_hi, res_demo_hi)
            self.assertEqual(res_demo_hi["error_code"], "INVALID_PARAM")

            # Post-rounding defense-in-depth: dur_s=17.008 -> max_valid=16.858, raw 16.856 rounds to 16.86 > 16.858 -> MUST fail
            with mock.patch.object(jev_xray, "probe_video_info", return_value={"duration_s": 17.008, "has_audio": True}):
                is_err_rnd, res_rnd = self._call_tool(
                    srv, "xray_full_video",
                    {"video_path": str(clip_17s), "scan_scope": "full", "checkpoints": [16.856], "dry_run": True},
                )
                self.assertTrue(is_err_rnd, res_rnd)
                self.assertEqual(res_rnd["error_code"], "INVALID_PARAM")

        self.assertEqual(live_calls, [])

        # Exact legal boundaries MUST PASS across dry_run, demo, and live stub
        is_err_5, res_5 = self._call_tool(
            srv, "xray_full_video",
            {"video_path": str(clip_17s), "scan_scope": "5s", "checkpoints": [0.800, 5.000], "dry_run": True},
        )
        self.assertFalse(is_err_5, res_5)
        self.assertEqual(res_5["effective_checkpoints"], [0.8, 5.0])

        is_err_f, res_f = self._call_tool(
            srv, "xray_full_video",
            {"video_path": str(clip_17s), "scan_scope": "full", "checkpoints": [0.800, 16.850], "dry_run": True},
        )
        self.assertFalse(is_err_f, res_f)
        self.assertEqual(res_f["effective_checkpoints"], [0.8, 16.85])

        is_err_dm_ok, res_dm_ok = self._call_tool(
            srv, "xray_full_video",
            {"use_demo_sample": True, "scan_scope": "5s", "checkpoints": [0.800, 5.000]},
        )
        self.assertFalse(is_err_dm_ok, res_dm_ok)

        is_err_dm_f_ok, res_dm_f_ok = self._call_tool(
            srv, "xray_full_video",
            {"use_demo_sample": True, "scan_scope": "full", "checkpoints": [15.050]},
        )
        self.assertFalse(is_err_dm_f_ok, res_dm_f_ok)

        seen_live: list[list[float]] = []

        def _ok_analyze(vpath: pathlib.Path, **kwargs: Any) -> dict[str, Any]:
            seen_live.append(list(kwargs.get("checkpoints") or []))
            return {"ok": True, "checkpoints": list(kwargs.get("checkpoints") or []), "outbound_calls": len(kwargs.get("checkpoints") or [])}

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyFakeRc3BoundsKey1234567890"}, clear=False), \
             mock.patch.object(jev_xray, "analyze_video_xray", side_effect=_ok_analyze):
            is_err_l5, res_l5 = self._call_tool(
                srv, "xray_full_video",
                {
                    "video_path": str(clip_17s),
                    "scan_scope": "5s",
                    "checkpoints": [0.800, 5.000],
                    "dry_run": False,
                    "allow_external_api": True,
                    "confirm_outbound": True,
                },
            )
            self.assertFalse(is_err_l5, res_l5)
            self.assertEqual(res_l5["effective_checkpoints"], [0.8, 5.0])

            is_err_lf, res_lf = self._call_tool(
                srv, "xray_full_video",
                {
                    "video_path": str(clip_17s),
                    "scan_scope": "full",
                    "checkpoints": [0.800, 16.850],
                    "dry_run": False,
                    "allow_external_api": True,
                    "confirm_outbound": True,
                },
            )
            self.assertFalse(is_err_lf, res_lf)
            self.assertEqual(res_lf["effective_checkpoints"], [0.8, 16.85])
        self.assertEqual(seen_live, [[0.8, 5.0], [0.8, 16.85]])

    # 34. RC3: JSON-RPC explicit "arguments": null returns -32602 before dispatch; omitted "arguments" defaults to {}
    def test_34_rc3_explicit_arguments_null_32602_vs_omitted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            srv = mcp_server.ShineMCPServer(allowed_roots=[root])
            all_tools = (
                "query_account_ledger",
                "export_channel_context",
                "eval_opening_2s",
                "xray_full_video",
                "compare_ab",
            )
            # Explicit null or any non-object MUST return JSON-RPC -32602 BEFORE tool dispatch
            for bad_args in (None, [], "bad", 123, True):
                for tool_name in all_tools:
                    resp = srv.handle_message({
                        "jsonrpc": "2.0",
                        "id": 340,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": bad_args},
                    })
                    self.assertIsNotNone(resp)
                    assert resp is not None
                    self.assertIn("error", resp, f"{tool_name} with arguments={bad_args!r} should fail -32602: {resp}")
                    self.assertEqual(resp["error"]["code"], -32602, resp)
                    self.assertNotIn("result", resp)

            # Omitted "arguments" key defaults to {} cleanly for zero-arg tools
            for zero_arg_tool in ("query_account_ledger", "export_channel_context"):
                resp_ok = srv.handle_message({
                    "jsonrpc": "2.0",
                    "id": 341,
                    "method": "tools/call",
                    "params": {"name": zero_arg_tool},
                })
                self.assertIsNotNone(resp_ok)
                assert resp_ok is not None
                self.assertIn("result", resp_ok, resp_ok)
                self.assertFalse(resp_ok["result"]["isError"], resp_ok)
                sc = resp_ok["result"]["structuredContent"]
                self.assertEqual(sc["status"], "empty_ledger")

            # Field-level explicit null inside arguments dict MUST still return tool INVALID_PARAM
            is_err_f, pay_f = self._call_tool(srv, "query_account_ledger", {"db_path": None})
            self.assertTrue(is_err_f)
            self.assertEqual(pay_f["error_code"], "INVALID_PARAM")

            # Real stdio subprocess wire check: explicit JSON null vs omitted key
            proc = subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", str(ROOT / "mcp_server.py"), "--allowed-root", str(root)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                assert proc.stdin is not None and proc.stdout is not None
                wire = "\n".join([
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "query_account_ledger", "arguments": None}}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "export_channel_context", "arguments": None}}),
                    json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "query_account_ledger"}}),
                ]) + "\n"
                stdout_b, stderr_b = proc.communicate(wire.encode("utf-8"), timeout=15)
            finally:
                if proc.poll() is None:
                    proc.kill()
            self.assertEqual(proc.returncode, 0, stderr_b.decode("utf-8", "replace"))
            msgs = [json.loads(ln) for ln in stdout_b.decode("utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(msgs), 3)
            self.assertEqual(msgs[0]["error"]["code"], -32602)
            self.assertEqual(msgs[1]["error"]["code"], -32602)
            self.assertFalse(msgs[2]["result"]["isError"])

    # 35. RC3: Sandbox true blind masking, 0.1s slider grid, window-accurate Q3 across all 16 seats, and dynamic Case 2 provenance
    def test_35_rc3_sandbox_blind_mask_step01_q3_audit_and_case_provenance(self) -> None:
        html_txt = (ROOT / "docs" / "pages_index.html").read_text(encoding="utf-8")
        # 1. Exact 0.1s slider precision & strict quick-button highlight tolerance (< 0.001, NOT < 0.11)
        self.assertIn('id="th-range" min="0" max="5" step="0.1"', html_txt)
        self.assertNotIn('Math.abs(tv - thState.t) < 0.11', html_txt)
        self.assertIn('Math.abs(tv - thState.t) < 0.001', html_txt)

        # 2. Blind mode decoupling markers & masked non-featured seats + RC4 mobile responsive fixed table layout
        self.assertIn("th-seat masked", html_txt)
        self.assertIn("blind_masked_nearest", html_txt)
        self.assertIn("盲看态 · 真实留存已遮罩", html_txt)
        self.assertIn("Blind Mode · Real Retention Hidden", html_txt)
        mobile_block_start = html_txt.index("@media (max-width: 680px)")
        mobile_block_end = html_txt.index("@media (max-width: 480px)", mobile_block_start)
        mobile_css = html_txt[mobile_block_start:mobile_block_end]
        self.assertIn(".th-truth-table { table-layout: fixed; width: 100%; font-size: 11.5px; }", mobile_css)
        self.assertIn("overflow-wrap: anywhere;", mobile_css)
        self.assertIn(".th-truth-table :is(th, td):first-child { min-width: 0; width: 29%; word-break: normal; }", mobile_css)
        # RC4: English switcher / badge / Windows launcher / agent prompt carry zero stray CJK
        self.assertIn("'nav.langZh': 'ZH'", html_txt)
        self.assertIn("'sb.bilingualBadge': 'ZH / EN'", html_txt)
        self.assertNotIn("Script Screening (脚本试映)", html_txt)
        self.assertNotIn("Opening PK (开头 PK)", html_txt)
        self.assertNotIn("Single-Clip Preview (单条试映)", html_txt)
        self.assertNotIn("My Audience (我的观众)", html_txt)

        # 3. Parse THEATER_DATA via Node (if available) to verify every single seat Q1/Q2/Q3 & provenance across both cases/langs
        node_bin = shutil.which("node")
        if node_bin:
            start_idx = html_txt.index("var THEATER_DATA = {")
            end_idx = html_txt.index("var thState = {", start_idx)
            snippet = html_txt[start_idx:end_idx]
            probe_js = (
                snippet
                + "\n"
                + "const out = { ip_prov: THEATER_DATA.ip.provenance, drama_prov: THEATER_DATA.drama.provenance, "
                + "drama_win: THEATER_DATA.drama.windowMeta, qas: [] };\n"
                + "for (const pair of ['ip', 'drama']) {\n"
                + "  for (const side of ['low', 'high']) {\n"
                + "    for (const s of THEATER_DATA[pair][side].seats) {\n"
                + "      for (let i = 0; i < s.qa.length; i++) {\n"
                + "        out.qas.push({ pair, side, seat: s.id, qi: i+1, q_zh: s.qa[i].q.zh, q_en: s.qa[i].q.en, a_zh: s.qa[i].a.zh, a_en: s.qa[i].a.en });\n"
                + "      }\n"
                + "    }\n"
                + "  }\n"
                + "}\n"
                + "console.log(JSON.stringify(out));\n"
            )
            p = subprocess.run([node_bin], input=probe_js, capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(p.returncode, 0, p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual(len(data["qas"]), 48)  # 2 cases * 2 sides * 4 seats * 3 Qs

            # Zero "最终", literal "final" (in Q3), or cross-window causal phrasing across ALL 48 Q&As in both ZH and EN
            seat84_q3_en = None
            for row in data["qas"]:
                self.assertNotIn("最终", row["q_zh"], row)
                self.assertNotIn("最终", row["a_zh"], row)
                self.assertNotIn("Final survival", row["q_en"], row)
                self.assertNotIn("driving a 200x+", row["a_en"], row)
                self.assertNotIn("choked distribution", row["a_en"], row)
                if row["qi"] == 3:
                    self.assertNotRegex(row["q_en"] + " " + row["a_en"], r"(?i)\bfinal\b", row)
                if row["pair"] == "ip" and row["side"] == "high" and row["seat"] == 84 and row["qi"] == 3:
                    seat84_q3_en = row["a_en"]
                # Zero stray Chinese chars in any English Q&A string
                self.assertFalse(any("\u4e00" <= ch <= "\u9fff" for ch in row["q_en"] + row["a_en"]), row)
            self.assertIsNotNone(seat84_q3_en)
            assert seat84_q3_en is not None
            self.assertIn("The windows differ. Only same-second retention is compared.", seat84_q3_en)

            # Case 2 provenance & windowMeta MUST NOT contain any Case 1 leakage tokens
            c2_all = (
                data["drama_prov"]["zh"]
                + " "
                + data["drama_prov"]["en"]
                + " "
                + data["drama_win"]["hi"]["zh"]
                + " "
                + data["drama_win"]["hi"]["en"]
                + " "
                + data["drama_win"]["lo"]["zh"]
                + " "
                + data["drama_win"]["lo"]["en"]
            )
            for forbidden in ("EP01", "EP04", "T+5h11m", "28.6", "7.7", "personal_ip_lab_v3.0", "线性插值", "Linear Interp"):
                self.assertNotIn(forbidden, c2_all, f"Case 2 leaked Case 1 token {forbidden!r}: {c2_all}")
            # Zero stray Chinese chars in English provenance
            self.assertFalse(any("\u4e00" <= ch <= "\u9fff" for ch in data["ip_prov"]["en"] + data["drama_prov"]["en"]))


if __name__ == "__main__":
    unittest.main()
