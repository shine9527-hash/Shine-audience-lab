"""Comprehensive 10-group adversarial acceptance suite for Shine-audience-lab v2.1.0-RC1 (Plan A, Codex v3.1)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import room
from personal import loop_memory, mm_engine, pk_prior, track as ptrack, web as pweb


def _ffmpeg_bin() -> str:
    ff = shutil.which("ffmpeg")
    if not ff:
        raise unittest.SkipTest("ffmpeg not found")
    return ff


def _make_mp4(dst: pathlib.Path, *, color: str, dur: float, freq: int | None = 440) -> pathlib.Path:
    ff = _ffmpeg_bin()
    cmd = [ff, "-y", "-hide_banner", "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:size=160x284:rate=24:duration={dur:.2f}"]
    if freq is not None:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={dur:.2f}", "-c:a", "aac", "-b:a", "48k"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "12", "-movflags", "+faststart", str(dst)]
    subprocess.check_call(cmd, timeout=30)
    return dst


def _make_same2s_diff5s(dst: pathlib.Path, *, tail_color: str) -> pathlib.Path:
    ff = _ffmpeg_bin()
    cmd = [
        ff, "-y", "-hide_banner", "-v", "error",
        "-f", "lavfi", "-i", "color=c=#224466:size=160x284:rate=24:duration=2.5",
        "-f", "lavfi", "-i", f"color=c={tail_color}:size=160x284:rate=24:duration=4.0",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "12", "-movflags", "+faststart", str(dst),
    ]
    subprocess.check_call(cmd, timeout=30)
    return dst


class _LocalRoomHarness:
    """Spins up an isolated in-process Room HTTPServer backed by a temp data_dir."""

    def __init__(self, tmp_dir: pathlib.Path):
        self.tmp_dir = tmp_dir
        self.data_dir = tmp_dir / "personal_data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = tmp_dir / "room.sqlite"
        self._old_data = ptrack.DATA
        self._old_db = getattr(room, "DB", None)
        ptrack.DATA = self.data_dir
        room.DB = self.db_path
        self.server = self._bind_room_server()
        self.port = self.server.server_address[1]
        self.server.host = f"127.0.0.1:{self.port}"
        self.server.db_path = self.db_path
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @staticmethod
    def _bind_room_server() -> room.HTTPServer:
        # Use the production loopback server: stdlib HTTPServer.server_bind() calls
        # socket.getfqdn() between bind() and listen(). On macOS 15+ that reverse
        # lookup can stall ~35s, so worker processes never become ready in time.
        import socket
        orig_getfqdn = socket.getfqdn

        def _blocked_getfqdn(name: str = "") -> str:
            raise AssertionError("Room test servers must bind without socket.getfqdn()")

        socket.getfqdn = _blocked_getfqdn
        try:
            srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
            # Join request threads on close so TemporaryDirectory cleanup cannot
            # race a handler that still holds personal_data/.shine_data_write.lock.
            # ThreadingHTTPServer defaults to daemon threads, which server_close()
            # does not wait for.
            srv.daemon_threads = False
            return srv
        finally:
            socket.getfqdn = orig_getfqdn

    def restart(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server = self._bind_room_server()
        self.port = self.server.server_address[1]
        self.server.host = f"127.0.0.1:{self.port}"
        self.server.db_path = self.db_path
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        try:
            self.server.shutdown()
            self.server.server_close()
        finally:
            ptrack.DATA = self._old_data
            if self._old_db is not None:
                room.DB = self._old_db

    def post(self, path: str, body: dict | bytes, fields: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"X-Room": room.TOKEN, "Origin": f"http://127.0.0.1:{self.port}"}
        if isinstance(body, (bytes, bytearray)):
            headers["Content-Type"] = "application/octet-stream"
            if fields:
                from urllib.parse import urlencode
                headers["X-Fields"] = urlencode(fields)
            raw = bytes(body)
        else:
            headers["Content-Type"] = "application/json"
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            try:
                txt = err.read().decode("utf-8", "replace")
            finally:
                err.close()
            try:
                return err.code, json.loads(txt)
            except Exception:
                return err.code, {"error": txt}


def _assert_write_lock_released(data_dir: pathlib.Path) -> None:
    """HTTP completion must release the cross-process lock before temp-dir cleanup.

    Windows refuses to delete a file that is still open (WinError 32). A zero
    timeout fails if the handler still holds `.shine_data_write.lock`.
    """
    with loop_memory.data_write_lock(data_dir, timeout=0.0):
        pass


def _fake_gemini_pk_resp(p_first: float = 0.72, diff_reason: str = "第一条主画面更清晰", audio_hallucination: bool = False) -> dict:
    heard_txt = "BGM节奏很燃、人声语速很快" if audio_hallucination else "画面信息清晰"
    seen_txt = "配乐鼓点一响画面切入特写" if audio_hallucination else "开屏人物居中动作清晰"
    reason_txt = "第二条人声更有情绪配乐更抓耳" if audio_hallucination else diff_reason
    obj = {
        "p_first_better": p_first,
        "diff_reason": reason_txt,
        "first_card": {
            "seen_0_2s": seen_txt,
            "heard_0_2s": heard_txt,
            "felt_first_reaction": "人声太急促" if audio_hallucination else "信息一眼明了",
            "behavior_who_stays": "对画面动作好奇的人",
            "behavior_who_leaves": "没耐心的人",
            "one_line_edit_tip": "把BGM音量调大" if audio_hallucination else "前1秒把主体推近一点",
        },
        "second_card": {
            "seen_0_2s": seen_txt,
            "heard_0_2s": heard_txt,
            "felt_first_reaction": "平铺直叙",
            "behavior_who_stays": "垂类观众",
            "behavior_who_leaves": "冷刷路人",
            "one_line_edit_tip": "配音再加快一点" if audio_hallucination else "缩短开场静态停顿",
        },
    }
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj, ensure_ascii=False)}]}}]}


class TestV210RC1PlanAAdversarial(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._media_tmp = tempfile.TemporaryDirectory()
        md = pathlib.Path(cls._media_tmp.name)
        cls.clip_a = _make_mp4(md / "a.mp4", color="#cc3344", dur=6.0, freq=440).read_bytes()
        cls.clip_b = _make_mp4(md / "b.mp4", color="#2266aa", dur=6.0, freq=660).read_bytes()
        cls.clip_c = _make_mp4(md / "c.mp4", color="#228855", dur=6.0, freq=520).read_bytes()
        cls.clip_silent_a = _make_mp4(md / "sa.mp4", color="#aa4422", dur=6.0, freq=None).read_bytes()
        cls.clip_silent_b = _make_mp4(md / "sb.mp4", color="#4422aa", dur=6.0, freq=None).read_bytes()
        cls.clip_same2_a = _make_same2s_diff5s(md / "s2a.mp4", tail_color="#dd3322").read_bytes()
        cls.clip_same2_b = _make_same2s_diff5s(md / "s2b.mp4", tail_color="#22bb44").read_bytes()
        cls.clip_corrupt = b"\x00\x01\x02not-a-valid-mp4"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._media_tmp.cleanup()

    def _stage_pair(self, h: _LocalRoomHarness, a_bytes: bytes, b_bytes: bytes, *, scope: str = "default", include_5s: bool = False):
        f = {"account_scope": scope, "track": "talk", "ext": "mp4"}
        if include_5s:
            f["include_5s"] = "1"
        st1, r1 = h.post("/personal/pk/stage", a_bytes, f)
        self.assertEqual(st1, 200, r1)
        st2, r2 = h.post("/personal/pk/stage", b_bytes, f)
        self.assertEqual(st2, 200, r2)
        return r1, r2

    # --- Group 1: Preview/cancel 0 writes, byte-identical upstream payload across priors ---
    def test_group01_preview_zero_writes_and_identical_upstream_payload(self) -> None:
        captured: dict[str, list[str]] = {"A": [], "B": []}
        for chosen_prior in ("A", "B"):
            with tempfile.TemporaryDirectory() as td:
                h = _LocalRoomHarness(pathlib.Path(td))
                try:
                    s1, s2 = self._stage_pair(h, self.clip_a, self.clip_b)
                    # Dry-run preview must NOT write pk_prior_store.sqlite or call upstream
                    def _stub(url, payload, headers, timeout=90.0):
                        captured[chosen_prior].append(json.dumps(payload, sort_keys=True, ensure_ascii=False))
                        p_val = 0.78 if len(captured[chosen_prior]) == 1 else 0.22
                        return _fake_gemini_pk_resp(p_first=p_val)

                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key-123"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub):
                        st_p, prev = h.post("/personal/pk/compare", {
                            "stage_a": s1["stage_id"], "stage_b": s2["stage_id"],
                            "account_scope": "default", "track": "talk", "human_prior": chosen_prior,
                        })
                        self.assertEqual(st_p, 200)
                        self.assertTrue(prev["dry_run"])
                        self.assertEqual(prev["outbound_calls"], 0)
                        self.assertEqual(len(captured[chosen_prior]), 0)
                        self.assertFalse(pk_prior.store_path(h.data_dir).exists(), "Preview must write zero prior DB")

                        # Expired token must also write zero prior DB and 0 outbound calls
                        with pweb.lock:
                            for v in (pweb._state_store if hasattr(pweb, "_state_store") else {}):
                                pass
                        st_bad, _ = h.post("/personal/pk/compare", {
                            "stage_a": s1["stage_id"], "stage_b": s2["stage_id"],
                            "account_scope": "default", "track": "talk",
                            "consent": "pk-two-clips", "preview_token": "expired-bogus-tok",
                            "human_prior": chosen_prior,
                        })
                        self.assertEqual(st_bad, 409)
                        self.assertFalse(pk_prior.store_path(h.data_dir).exists())
                        self.assertEqual(len(captured[chosen_prior]), 0)

                        # Confirmed run locks prior & calls upstream twice
                        st_ok, res = h.post("/personal/pk/compare", {
                            "stage_a": s1["stage_id"], "stage_b": s2["stage_id"],
                            "account_scope": "default", "track": "talk",
                            "consent": "pk-two-clips", "preview_token": prev["preview_token"],
                            "human_prior": chosen_prior,
                        })
                        self.assertEqual(st_ok, 200, res)
                        self.assertEqual(res["outbound_calls"], 2)
                        self.assertTrue(res["human_prior_summary"]["blind_qualified"])
                        self.assertEqual(res["human_prior_summary"]["choice_in_current_order"], chosen_prior)
                        _assert_write_lock_released(h.data_dir)
                finally:
                    h.close()

        self.assertEqual(len(captured["A"]), 2)
        self.assertEqual(len(captured["B"]), 2)
        # Byte-for-byte identical upstream payloads regardless of human_prior="A" vs "B"!
        self.assertEqual(captured["A"], captured["B"])
        for raw_payload in captured["A"]:
            self.assertNotIn("human_prior", raw_payload)
            self.assertNotIn("both_weak", raw_payload)

    # --- Group 2: Clip replacement, account isolation, same-2s different-5s valid 5s PK ---
    def test_group02_isolation_replacement_and_same2s_diff5s_valid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    if "chat/completions" in url:
                        obj = {
                            "first_summary": "A画面推进清晰", "second_summary": "B后段节奏偏慢",
                            "first_ad_alarm": 2, "second_ad_alarm": 4,
                            "first_payoff_2_5s": 8, "second_payoff_2_5s": 5,
                            "diff_reason": "第一条3到5秒变化更明显", "p_first_better": 0.75 if calls[0] % 2 == 1 else 0.25,
                            "first_edit_tip": "保持现有推进", "second_edit_tip": "第3秒提前切画面",
                        }
                        return {"choices": [{"message": {"content": json.dumps(obj, ensure_ascii=False)}}]}
                    return _fake_gemini_pk_resp(p_first=0.75 if calls[0] % 2 == 1 else 0.25)

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key", "ARK_API_KEY": "fake-ark"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub):
                    # Account 1 locks (A, B) with A
                    s1a, s1b = self._stage_pair(h, self.clip_a, self.clip_b, scope="acc1")
                    _, p1 = h.post("/personal/pk/compare", {"stage_a": s1a["stage_id"], "stage_b": s1b["stage_id"], "account_scope": "acc1", "track": "talk"})
                    st1, r1 = h.post("/personal/pk/compare", {
                        "stage_a": s1a["stage_id"], "stage_b": s1b["stage_id"],
                        "account_scope": "acc1", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": p1["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st1, 200)
                    # Account 2 on exact same (A, B) is strictly isolated and can independently lock "B"
                    s2a, s2b = self._stage_pair(h, self.clip_a, self.clip_b, scope="acc2")
                    _, p2 = h.post("/personal/pk/compare", {"stage_a": s2a["stage_id"], "stage_b": s2b["stage_id"], "account_scope": "acc2", "track": "talk"})
                    st2, r2 = h.post("/personal/pk/compare", {
                        "stage_a": s2a["stage_id"], "stage_b": s2b["stage_id"],
                        "account_scope": "acc2", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": p2["preview_token"], "human_prior": "B",
                    })
                    self.assertEqual(st2, 200, r2)
                    self.assertEqual(r2["human_prior_summary"]["choice_in_current_order"], "B")
                    self.assertTrue(r2["human_prior_summary"]["blind_qualified"])

                    # Replacing clip B with clip C in acc1 is a distinct pair -> fresh blind prior allowed!
                    s1c_a, s1c_c = self._stage_pair(h, self.clip_a, self.clip_c, scope="acc1")
                    _, p3 = h.post("/personal/pk/compare", {"stage_a": s1c_a["stage_id"], "stage_b": s1c_c["stage_id"], "account_scope": "acc1", "track": "talk"})
                    st3, r3 = h.post("/personal/pk/compare", {
                        "stage_a": s1c_a["stage_id"], "stage_b": s1c_c["stage_id"],
                        "account_scope": "acc1", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": p3["preview_token"], "human_prior": "both_weak",
                    })
                    self.assertEqual(st3, 200, r3)
                    self.assertEqual(r3["human_prior_summary"]["choice_in_current_order"], "both_weak")

                    # Same 0-2s, different 2-5s -> 2s PK rejects (400), 5s PK SUCCEEDS!
                    sm_a, sm_b = self._stage_pair(h, self.clip_same2_a, self.clip_same2_b, scope="acc1", include_5s=True)
                    self.assertEqual(sm_a["payload_sha"], sm_b["payload_sha"])
                    self.assertNotEqual(sm_a["payload_sha_5s"], sm_b["payload_sha_5s"])
                    st_2s_same, _ = h.post("/personal/pk/compare", {
                        "stage_a": sm_a["stage_id"], "stage_b": sm_b["stage_id"], "account_scope": "acc1", "track": "talk",
                    })
                    self.assertEqual(st_2s_same, 400)
                    st_5p, p5 = h.post("/personal/pk/compare-5s", {
                        "dry_run": True, "stage_a": sm_a["stage_id"], "stage_b": sm_b["stage_id"],
                        "account_scope": "acc1", "track": "talk", "provider": "openai_compat",
                    })
                    self.assertEqual(st_5p, 200, p5)
                    st_5ok, r5 = h.post("/personal/pk/compare-5s", {
                        "dry_run": False, "stage_a": sm_a["stage_id"], "stage_b": sm_b["stage_id"],
                        "account_scope": "acc1", "track": "talk", "provider": "openai_compat",
                        "preview_token": p5["preview_token"], "consent": "pk-5s-once",
                    })
                    self.assertEqual(st_5ok, 200, r5)
                    self.assertEqual(r5["call_status"], "ok")
            finally:
                h.close()

    # --- Group 3: Swap order maps to exact clip SHA & invalidates old preview token ---
    def test_group03_swap_order_mapping_and_token_revalidation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    return _fake_gemini_pk_resp(p_first=0.80 if calls[0] == 1 else 0.20)

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, p_ab = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    # Using (A, B) preview_token on swapped (B, A) MUST 409 with 0 calls!
                    st_sw_bad, err_sw = h.post("/personal/pk/compare", {
                        "stage_a": sb["stage_id"], "stage_b": sa["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": p_ab["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st_sw_bad, 409)
                    self.assertEqual(err_sw.get("code"), "preview_token_mismatch")
                    self.assertEqual(calls[0], 0)

                    # Valid confirm (A, B) with human_prior="A" (locks sha of clip_a)
                    st_ok, r_ab = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": p_ab["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st_ok, 200)
                    self.assertEqual(calls[0], 2)
                    self.assertEqual(r_ab["human_prior_summary"]["picked_full_sha"], sa["payload_sha"])

                    # Now preview & view in swapped order (B, A) without prior -> maps locked clip_a to slot "B", 0 new calls!
                    _, p_ba = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk"})
                    self.assertTrue(p_ba["prior_status"]["already_exposed"])
                    self.assertEqual(p_ba["prior_status"]["locked_prior"]["choice_in_current_order"], "B")
                    st_ba, r_ba = h.post("/personal/pk/compare", {
                        "stage_a": sb["stage_id"], "stage_b": sa["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": p_ba["preview_token"],
                    })
                    self.assertEqual(st_ba, 200, r_ba)
                    self.assertTrue(r_ba["reused"])
                    self.assertEqual(r_ba["outbound_calls"], 0)
                    self.assertEqual(calls[0], 2)
                    self.assertEqual(r_ba["human_prior_summary"]["choice_in_current_order"], "B")
                    self.assertEqual(r_ba["human_prior_summary"]["picked_full_sha"], sa["payload_sha"])
            finally:
                h.close()

    # --- Group 4: Anti-backfill matrix (concurrency, restart, 5s-first, settled-first, track/rule change, storage fail) ---
    def test_group04_anti_backfill_concurrency_restart_5s_settled_storage(self) -> None:
        # 4a. Reverse-order concurrent dual-token race + restart + track/rule change + cache reuse
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                gate = threading.Event()
                def _slow_stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    time.sleep(0.12)
                    return _fake_gemini_pk_resp(p_first=0.76 if calls[0] % 2 == 1 else 0.24)

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_slow_stub):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, p_ab = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    _, p_ba = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk"})
                    results: list[tuple[int, dict]] = []
                    def _run(body):
                        gate.wait()
                        results.append(h.post("/personal/pk/compare", body))
                    t1 = threading.Thread(target=_run, args=({"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": p_ab["preview_token"], "human_prior": "A"},))
                    t2 = threading.Thread(target=_run, args=({"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": p_ba["preview_token"], "human_prior": "A"},))
                    t1.start(); t2.start(); gate.set(); t1.join(); t2.join()
                    codes = sorted(st for st, _ in results)
                    self.assertEqual(codes, [200, 409], results)
                    self.assertEqual(calls[0], 2, "Loser of concurrent race must NOT trigger extra outbound calls")

                    # Server restart -> trying to backfill different prior OR re-submit on another track/margin MUST 409 with 0 calls!
                    h.restart()
                    sa2, sb2 = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, p_other_trk = h.post("/personal/pk/compare", {
                        "stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"],
                        "account_scope": "default", "track": "lifestyle", "min_margin": 0.12,
                    })
                    st_conf, err_conf = h.post("/personal/pk/compare", {
                        "stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"],
                        "account_scope": "default", "track": "lifestyle", "min_margin": 0.12,
                        "consent": "pk-two-clips", "preview_token": p_other_trk["preview_token"], "human_prior": "B",
                    })
                    self.assertEqual(st_conf, 409, err_conf)
                    self.assertEqual(err_conf.get("outbound_calls"), 0)
                    self.assertEqual(calls[0], 2)
            finally:
                h.close()

        # 4b. 5s PK first -> blocks 2s blind prior backfill (409, 0 outbound calls) + 5s rejects human_prior (400)
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls5 = [0]
                def _stub5(url, payload, headers, timeout=90.0):
                    calls5[0] += 1
                    obj = {
                        "first_summary": "A稳", "second_summary": "B平",
                        "first_ad_alarm": 2, "second_ad_alarm": 3,
                        "first_payoff_2_5s": 8, "second_payoff_2_5s": 6,
                        "diff_reason": "A更稳", "p_first_better": 0.72 if calls5[0] == 1 else 0.28,
                        "first_edit_tip": "不变", "second_edit_tip": "加快",
                    }
                    return {"choices": [{"message": {"content": json.dumps(obj, ensure_ascii=False)}}]}
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key", "ARK_API_KEY": "fake-ark"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub5):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b, include_5s=True)
                    # 5s must reject human_prior
                    st_bad5, _ = h.post("/personal/pk/compare-5s", {
                        "dry_run": True, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "openai_compat", "human_prior": "A",
                    })
                    self.assertEqual(st_bad5, 400)
                    _, p5 = h.post("/personal/pk/compare-5s", {
                        "dry_run": True, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "openai_compat",
                    })
                    st_5ok, _ = h.post("/personal/pk/compare-5s", {
                        "dry_run": False, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "openai_compat",
                        "preview_token": p5["preview_token"], "consent": "pk-5s-once",
                    })
                    self.assertEqual(st_5ok, 200)
                    self.assertEqual(calls5[0], 2)
                    # Now 2s PK with human_prior="A" MUST return 409 and 0 new outbound calls!
                    _, p2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    self.assertTrue(p2["prior_status"]["already_exposed"])
                    self.assertIn("seen_via_5s_pk", p2["prior_status"]["reasons"])
                    st_2blk, err_2blk = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": p2["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st_2blk, 409, err_2blk)
                    self.assertEqual(err_2blk.get("outbound_calls"), 0)
                    self.assertEqual(calls5[0], 2)
            finally:
                h.close()

        # 4c. Settled clip first -> blocks 2s blind prior (409, 0 outbound calls) + Storage failure fails closed (503, 0 calls)
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls_c = [0]
                def _stub_c(url, payload, headers, timeout=90.0):
                    calls_c[0] += 1
                    return _fake_gemini_pk_resp(p_first=0.75)

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub_c):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    # Settle clip_a in official ledger
                    t0 = time.time() - 30 * 3600
                    rec = loop_memory.record_prepublish(
                        h.data_dir, opening_sha16=sa["opening_sha16"], tier="tier1_local",
                        predicted_pct=35.0, account_scope="default", track="talk",
                        model_id="tier1_local_baseline", provenance="server_sealed", now_epoch=t0,
                    )
                    loop_memory.settle_actual(
                        h.data_dir, opening_sha16=sa["opening_sha16"], actual_pct=24.5,
                        ticket_id=rec["record"]["ticket_id"], account_scope="default",
                        published_at_epoch=t0 + 60, observed_at_epoch=t0 + 24.5 * 3600, now_epoch=t0 + 24.5 * 3600,
                    )
                    _, p2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    self.assertIn("clip_has_known_outcome", p2["prior_status"]["reasons"])
                    st_blk, _ = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": p2["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st_blk, 409)
                    self.assertEqual(calls_c[0], 0)

                    # Storage error fail-closed on a fresh pair (clip_b, clip_c)
                    sb2, sc2 = self._stage_pair(h, self.clip_b, self.clip_c)
                    _, p_bc = h.post("/personal/pk/compare", {"stage_a": sb2["stage_id"], "stage_b": sc2["stage_id"], "account_scope": "default", "track": "talk"})
                    with mock.patch.object(pk_prior, "_connect", side_effect=pk_prior.PriorStorageError("disk full")):
                        st_err, err_s = h.post("/personal/pk/compare", {
                            "stage_a": sb2["stage_id"], "stage_b": sc2["stage_id"],
                            "account_scope": "default", "track": "talk",
                            "consent": "pk-two-clips", "preview_token": p_bc["preview_token"], "human_prior": "A",
                        })
                    self.assertEqual(st_err, 503)
                    self.assertEqual(err_s.get("outbound_calls"), 0)
                    self.assertEqual(calls_c[0], 0)
            finally:
                h.close()

    # --- Group 5: Timeout (1st call), Parse error (2nd call), conflict_abstain, too_close ---
    def test_group05_technical_failures_vs_abstain_enums(self) -> None:
        # 5a. Timeout on 1st request -> 504, attempted_requests=1, auto_retried=False
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _timeout_first(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    raise TimeoutError("upstream timed out")
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_timeout_first):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    st, err = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st, 504, err)
                    self.assertEqual(err.get("attempted_requests"), 1)
                    self.assertEqual(calls[0], 1, "Must NEVER auto-retry")
                    self.assertEqual(err.get("call_status"), "timeout")
                    self.assertEqual(err.get("error_category"), "technical_error")
                    self.assertFalse(err.get("auto_retried"))
            finally:
                h.close()

        # 5b. Parse error on 2nd request -> 502, attempted_requests=2, auto_retried=False
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _parse_second(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    if calls[0] == 1:
                        return _fake_gemini_pk_resp(p_first=0.72)
                    return {"candidates": [{"content": {"parts": [{"text": "NOT VALID JSON {{{{"}]}}]}
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_parse_second):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    st, err = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"], "human_prior": "B",
                    })
                    self.assertEqual(st, 502, err)
                    self.assertEqual(err.get("attempted_requests"), 2)
                    self.assertEqual(calls[0], 2)
                    self.assertEqual(err.get("call_status"), "parse_error")
                    self.assertEqual(err.get("error_category"), "technical_error")
                    self.assertFalse(err.get("auto_retried"))
            finally:
                h.close()

        # 5c. Preserves exact conflict_abstain & too_close enums
        c_ab = mm_engine.combine_swapped_pk(0.70, 0.70, id_a="A", id_b="B", opening_a="1111aaaa1111aaaa", opening_b="2222bbbb2222bbbb")
        self.assertEqual(c_ab["verdict"], "conflict_abstain")
        t_cl = mm_engine.combine_swapped_pk(0.51, 0.49, id_a="A", id_b="B", opening_a="1111aaaa1111aaaa", opening_b="2222bbbb2222bbbb", min_margin=0.03)
        self.assertEqual(t_cl["verdict"], "too_close")

    # --- Group 6: Audio/Visual boundary & zero hallucinated audio claims ---
    def test_group06_silent_and_mixed_clips_strip_audio_hallucinations(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _hallucinating_stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    return _fake_gemini_pk_resp(p_first=0.78 if calls[0] % 2 == 1 else 0.22, audio_hallucination=True)

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_hallucinating_stub):
                    # Both silent
                    sa, sb = self._stage_pair(h, self.clip_silent_a, self.clip_silent_b)
                    self.assertFalse(sa["source_has_audio"])
                    self.assertFalse(sb["source_has_audio"])
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    st, res = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st, 200, res)
                    self.assertEqual(res["diff_reason_ab"], "")
                    self.assertEqual(res["diff_reason_ba"], "")
                    for side in ("A", "B"):
                        card = res["side_by_side_cards"][side]
                        self.assertIn("未听原声", card["heard_0_2s"])
                        for k in ("seen_0_2s", "felt_first_reaction", "one_line_edit_tip"):
                            self.assertFalse(mm_engine._has_ungrounded_audio_claim(card[k]), f"{side}.{k} leaked: {card[k]}")

                    # Mixed (A has audio, B is silent) -> diff_reason & B card must strip audio hallucinations!
                    ma, mb = self._stage_pair(h, self.clip_a, self.clip_silent_b)
                    _, pvm = h.post("/personal/pk/compare", {"stage_a": ma["stage_id"], "stage_b": mb["stage_id"], "account_scope": "default", "track": "talk"})
                    stm, resm = h.post("/personal/pk/compare", {
                        "stage_a": ma["stage_id"], "stage_b": mb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pvm["preview_token"], "human_prior": "skipped",
                    })
                    self.assertEqual(stm, 200, resm)
                    self.assertEqual(resm["diff_reason_ab"], "")
                    self.assertEqual(resm["diff_reason_ba"], "")
                    self.assertIn("未听原声", resm["side_by_side_cards"]["B"]["heard_0_2s"])
            finally:
                h.close()

    # --- Group 7: Single-arm settle (B stays unknown), drop-both creates 0 plans, zero ledger pollution ---
    def test_group07_single_arm_settlement_and_zero_ledger_pollution(self) -> None:
        ledgers: list[dict] = []
        for use_prior in (False, True):
            with tempfile.TemporaryDirectory() as td:
                h = _LocalRoomHarness(pathlib.Path(td))
                try:
                    calls = [0]
                    def _stub(url, payload, headers, timeout=90.0):
                        calls[0] += 1
                        return _fake_gemini_pk_resp(p_first=0.80 if calls[0] == 1 else 0.20)
                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub):
                        sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                        _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                        body = {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": pv["preview_token"]}
                        if use_prior:
                            body["human_prior"] = "B"
                        st, res = h.post("/personal/pk/compare", body)
                        self.assertEqual(st, 200)
                        led = loop_memory.load_ledger(h.data_dir)
                        raw_led = json.dumps(led, ensure_ascii=False)
                        self.assertNotIn("human_prior", raw_led)
                        self.assertNotIn("both_weak", raw_led)
                        # Verify pk_evidence business fields match between legacy vs prior-enabled run
                        ev = dict(led["pk_evidence"][0])
                        ev.pop("created_at", None); ev.pop("created_at_epoch", None)
                        ledgers.append(ev)

                        # Choose A, cancel ("drop both"), verify NO active pending plan
                        st_ch, ch = h.post("/personal/pk/follow", {
                            "action": "choose", "account_scope": "default", "track": "talk",
                            "pk_id": res["pk_id"], "revision": 0, "op": res["opening_a"],
                        })
                        self.assertEqual(st_ch, 200)
                        st_cn, cn = h.post("/personal/pk/follow", {
                            "action": "cancel", "account_scope": "default", "track": "talk",
                            "pk_id": res["pk_id"], "revision": ch["plan"]["revision"], "op": res["opening_a"],
                        })
                        self.assertEqual(st_cn, 200)
                        self.assertEqual(cn["plan"]["op"], "")
                        # Re-choose A and settle only A -> B has NO entry / stays unknown
                        st_ch2, ch2 = h.post("/personal/pk/follow", {
                            "action": "choose", "account_scope": "default", "track": "talk",
                            "pk_id": res["pk_id"], "revision": cn["plan"]["revision"], "op": res["opening_a"],
                        })
                        self.assertEqual(st_ch2, 200)
                        pub = time.time() - 24.5 * 3600
                        # Backdate pk_evidence created_at_epoch slightly so settle timing passes deterministically
                        led_now = loop_memory.load_ledger(h.data_dir)
                        led_now["pk_evidence"][0]["created_at_epoch"] = pub - 120
                        loop_memory.save_ledger(h.data_dir, led_now)
                        st_set, set_res = h.post("/personal/pk/follow", {
                            "action": "settle", "account_scope": "default", "track": "talk",
                            "pk_id": res["pk_id"], "revision": ch2["plan"]["revision"], "op": res["opening_a"],
                            "actual_pct": 26.4, "published_at_epoch": pub, "observed_at_epoch": pub + 24.3 * 3600,
                        })
                        self.assertEqual(st_set, 200, set_res)
                        self.assertEqual(set_res["plan"]["op"], res["opening_a"])
                        self.assertEqual(set_res["plan"]["actual_pct"], 26.4)
                        self.assertNotIn("winner_verified", set_res["plan"])
                finally:
                    h.close()
        self.assertEqual(ledgers[0], ledgers[1], "Official pk_evidence ledger must be 100% identical with or without human_prior")

    # --- Group 8 (Server-side X-Ray demo isolation & zero outbound on demo; full browser seek verified in E2E script) ---
    def test_group08_xray_demo_isolation_and_zero_outbound(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                st, demo = h.post("/personal/mm/jev-xray-demo", {})
                self.assertEqual(st, 200)
                self.assertTrue(demo["is_demo_sample"])
                self.assertEqual(demo["outbound_calls"], 0)
                self.assertGreaterEqual(len(demo["curve"]), 4)
            finally:
                h.close()

    # --- Group 9: Free tier1_local (0, 4, 5 refs, exact 35.0% real mean, legacy ticket, missing FFmpeg/FFprobe, corrupt/silent) ---
    def test_group09_free_tier_cold_start_exact35_mean_missing_ffmpeg_and_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                # 0 refs -> cold start suppress primary 35%
                st0, r0 = h.post("/personal/flagship/preview", self.clip_a, {"ext": "mp4", "tier": "tier1_local", "track": "talk", "account_scope": "default"})
                self.assertEqual(st0, 200, r0)
                self.assertEqual(r0["outbound_calls"], 0)
                self.assertTrue(r0["prediction"]["is_cold_start_fixed_baseline"])
                self.assertTrue(r0["prediction"]["display_suppress_primary_number"])
                self.assertEqual(r0["prediction"]["cold_start_headline"], "同类参考不足，暂不给这条片估数")
                self.assertEqual(r0["prediction"]["predicted_pct"], 35.0)  # compatibility preserved!

                # Seed 4 refs -> STILL cold start (<5)
                t0 = time.time() - 40 * 3600
                for idx, val in enumerate((30.0, 32.0, 35.0, 38.0), start=1):
                    rr = loop_memory.record_prepublish(
                        h.data_dir, opening_sha16=f"aa0000000000000{idx}", tier="tier1_local",
                        predicted_pct=35.0, account_scope="default", track="talk",
                        model_id="tier1_local_baseline", modality="local_strict_2s_slice",
                        source_has_audio=True, provenance="server_sealed", now_epoch=t0 + idx * 10,
                    )
                    loop_memory.settle_actual(
                        h.data_dir, opening_sha16=f"aa0000000000000{idx}", actual_pct=val,
                        ticket_id=rr["record"]["ticket_id"], account_scope="default",
                        published_at_epoch=t0 + idx * 10 + 60, observed_at_epoch=t0 + idx * 10 + 24.5 * 3600,
                        now_epoch=t0 + idx * 10 + 24.5 * 3600,
                    )
                st4, r4 = h.post("/personal/flagship/preview", self.clip_b, {"ext": "mp4", "tier": "tier1_local", "track": "talk", "account_scope": "default"})
                self.assertEqual(st4, 200)
                self.assertEqual(r4["prediction"]["reference_count"], 4)
                self.assertTrue(r4["prediction"]["is_cold_start_fixed_baseline"])
                self.assertTrue(r4["prediction"]["display_suppress_primary_number"])

                # Seed 5th ref = 40.0 -> EXACT real mean = (30+32+35+38+40)/5 = 35.0%!
                # Must NOT be classified as cold start even though predicted_pct == 35.0!
                rr5 = loop_memory.record_prepublish(
                    h.data_dir, opening_sha16="aa00000000000005", tier="tier1_local",
                    predicted_pct=35.0, account_scope="default", track="talk",
                    model_id="tier1_local_baseline", modality="local_strict_2s_slice",
                    source_has_audio=True, provenance="server_sealed", now_epoch=t0 + 50,
                )
                loop_memory.settle_actual(
                    h.data_dir, opening_sha16="aa00000000000005", actual_pct=40.0,
                    ticket_id=rr5["record"]["ticket_id"], account_scope="default",
                    published_at_epoch=t0 + 110, observed_at_epoch=t0 + 50 + 24.5 * 3600,
                    now_epoch=t0 + 50 + 24.5 * 3600,
                )
                st5, r5 = h.post("/personal/flagship/preview", self.clip_c, {"ext": "mp4", "tier": "tier1_local", "track": "talk", "account_scope": "default"})
                self.assertEqual(st5, 200, r5)
                self.assertEqual(r5["prediction"]["reference_count"], 5)
                self.assertEqual(r5["prediction"]["mode"], "tier1_local_history_mean")
                self.assertTrue(r5["prediction"]["ready"])
                self.assertFalse(r5["prediction"]["is_cold_start_fixed_baseline"])
                self.assertEqual(r5["prediction"]["predicted_pct"], 35.0)

                # Verify loop/dashboard trial_list propagates cold_start / pred_mode / pred_ready faithfully
                # (cold-start -> True, real >=5 mean==35 -> False, legacy snapshot without mode/ready -> None)
                st_dash, dash = h.post("/personal/loop/dashboard", {
                    "account_scope": "default", "track": "talk", "include_references": True, "include_trials": True,
                })
                self.assertEqual(st_dash, 200)
                by_id = {t["id"]: t for t in dash.get("trials", [])}
                self.assertTrue(by_id[r0["ticket_id"]]["cold_start"])
                self.assertEqual(by_id[r0["ticket_id"]]["pred_mode"], "tier1_cold_start_constant35")
                self.assertIs(by_id[r0["ticket_id"]]["pred_ready"], False)
                self.assertIs(by_id[r5["ticket_id"]]["cold_start"], False)
                self.assertEqual(by_id[r5["ticket_id"]]["pred_mode"], "tier1_local_history_mean")
                self.assertIs(by_id[r5["ticket_id"]]["pred_ready"], True)
                self.assertIsNone(by_id[rr5["record"]["ticket_id"]]["cold_start"])
                self.assertIsNone(by_id[rr5["record"]["ticket_id"]]["pred_mode"])
                self.assertIsNone(by_id[rr5["record"]["ticket_id"]]["pred_ready"])
                self.assertFalse(r5["prediction"]["display_suppress_primary_number"])
                self.assertEqual(r5["prediction"]["predicted_pct"], 35.0)

                # Silent clip & corrupt clip handling
                sts, rs = h.post("/personal/flagship/preview", self.clip_silent_a, {"ext": "mp4", "tier": "tier1_local", "track": "talk", "account_scope": "default"})
                self.assertEqual(sts, 200)
                self.assertFalse(rs["source_has_audio"])
                st_cor, _ = h.post("/personal/flagship/preview", self.clip_corrupt, {"ext": "mp4", "tier": "tier1_local", "track": "talk", "account_scope": "default"})
                self.assertGreaterEqual(st_cor, 400)
            finally:
                h.close()

        # Missing ffmpeg / missing ffprobe must guide user to standalone room.html
        for missing_bin in ("ffmpeg", "ffprobe"):
            buf = io.StringIO()
            with mock.patch.object(shutil, "which", side_effect=lambda b: None if b == missing_bin else f"/usr/bin/{b}"), \
                 contextlib.redirect_stderr(buf):
                with self.assertRaises(SystemExit) as cm:
                    room.check_runtime_or_guide()
            self.assertEqual(cm.exception.code, 1)
            msg = buf.getvalue()
            self.assertIn(missing_bin, msg)
            self.assertIn("room.html", msg)

    # --- Group 10: Boundary & Privacy Negative Tests (no arbitrary path route, no PII/filename in prior store) ---
    def test_group10_privacy_and_boundary_negatives(self) -> None:
        web_src = (ROOT / "personal" / "web.py").read_text(encoding="utf-8")
        self.assertNotIn("/personal/mm/measure-file", web_src, "Out-of-scope full-clip measure route must NOT exist in RC1")
        self.assertNotIn("export_markers", web_src, "Out-of-scope NLE export route must NOT exist in RC1")

        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    return _fake_gemini_pk_resp(p_first=0.75 if calls[0] == 1 else 0.25)
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "SUPER_SECRET_KEY_XYZ"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    st, _ = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st, 200)
                _assert_write_lock_released(h.data_dir)
                # Inspect raw SQLite bytes for leaked secrets, filenames, or local paths
                raw_db = pk_prior.store_path(h.data_dir).read_bytes()
                for forbidden in (b"SUPER_SECRET_KEY_XYZ", b"a.mp4", b"b.mp4", b"C:\\Users", b"/Users/"):
                    self.assertNotIn(forbidden, raw_db)
            finally:
                h.close()


class TestV210RC2AdversarialRegressions(unittest.TestCase):
    """Permanent RC2 regression tests closing all 6 P0 + 6 P1 Codex RC1 audit findings."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._media_tmp = tempfile.TemporaryDirectory()
        md = pathlib.Path(cls._media_tmp.name)
        cls.clip_a = _make_mp4(md / "rc2_a.mp4", color="#cc3344", dur=6.2, freq=420).read_bytes()
        cls.clip_a_diff_audio = _make_mp4(md / "rc2_a_alt.mp4", color="#cc3344", dur=6.2, freq=890).read_bytes()
        cls.clip_b = _make_mp4(md / "rc2_b.mp4", color="#2266aa", dur=6.2, freq=520).read_bytes()
        cls.clip_s = _make_mp4(md / "rc2_s.mp4", color="#228855", dur=6.2, freq=None).read_bytes()
        cls.clip_s2_a = _make_same2s_diff5s(md / "rc2_s2a.mp4", tail_color="#dd3322").read_bytes()
        cls.clip_s2_b = _make_same2s_diff5s(md / "rc2_s2b.mp4", tail_color="#22bb44").read_bytes()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._media_tmp.cleanup()

    def _stage_pair(self, h: _LocalRoomHarness, a_bytes: bytes, b_bytes: bytes, *, scope: str = "default", include_5s: bool = False):
        f = {"account_scope": scope, "track": "talk", "ext": "mp4"}
        if include_5s:
            f["include_5s"] = "1"
        st1, r1 = h.post("/personal/pk/stage", a_bytes, f)
        self.assertEqual(st1, 200, r1)
        st2, r2 = h.post("/personal/pk/stage", b_bytes, f)
        self.assertEqual(st2, 200, r2)
        return r1, r2

    # --- RC2 P0-1: Waiter token consumption + dual-server + true separate OS subprocess concurrency ---
    def test_rc2_p0_1_waiter_token_and_true_cross_process_concurrency(self) -> None:
        # 1a. Waiter token consumed before waiting; after owner timeout, neither token can resend
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                begin = threading.Event()
                waiter_ready = threading.Event()

                def _timeout_stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    if calls[0] == 1:
                        begin.set()
                        waiter_ready.wait(timeout=5.0)
                        raise TimeoutError("simulated owner timeout")
                    return _fake_gemini_pk_resp(p_first=0.80)

                orig_acq = pk_prior.acquire_or_verify_2s_prior

                def _hook_acq(*args, **kw):
                    res = orig_acq(*args, **kw)
                    if kw.get("preview_token") == p2["preview_token"]:
                        waiter_ready.set()
                    return res

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_timeout_stub):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, p1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    _, p2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    b1 = {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": p1["preview_token"], "human_prior": "skipped"}
                    b2 = {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": p2["preview_token"], "human_prior": "skipped"}
                    out1: list = []
                    out2: list = []
                    with mock.patch.object(pk_prior, "acquire_or_verify_2s_prior", side_effect=_hook_acq):
                        t1 = threading.Thread(target=lambda: out1.append(h.post("/personal/pk/compare", b1)))
                        t1.start()
                        self.assertTrue(begin.wait(timeout=5.0))
                        t2 = threading.Thread(target=lambda: out2.append(h.post("/personal/pk/compare", b2)))
                        t2.start()
                        t1.join(); t2.join()
                    self.assertEqual(out1[0][0], 504)
                    self.assertEqual(out2[0][0], 409)
                    before_replay = calls[0]
                    r1_st, _ = h.post("/personal/pk/compare", b1)
                    r2_st, _ = h.post("/personal/pk/compare", b2)
                    self.assertEqual(r1_st, 409)
                    self.assertEqual(r2_st, 409)
                    self.assertEqual(calls[0], before_replay, "Replaying waiter token must cause 0 extra upstream calls")
            finally:
                h.close()

        # 1b. True 2 independent OS processes sharing DATA: AB (skipped) vs BA (legacy omitted)
        with tempfile.TemporaryDirectory() as td:
            tdp = pathlib.Path(td)
            data_dir = tdp / "shared_data"
            data_dir.mkdir(parents=True, exist_ok=True)
            clip_a_p = tdp / "a.mp4"; clip_a_p.write_bytes(self.clip_a)
            clip_b_p = tdp / "b.mp4"; clip_b_p.write_bytes(self.clip_b)
            ready_dir = tdp / "ready"; ready_dir.mkdir()
            go_file = tdp / "go.flag"
            call_log = tdp / "calls.log"

            worker_code = """
import json, os, pathlib, socket, sys, tempfile, threading, time, urllib.request, urllib.error
from unittest import mock
from urllib.parse import urlencode

repo = pathlib.Path(sys.argv[1])
data_dir = pathlib.Path(sys.argv[2])
clip1_p = pathlib.Path(sys.argv[3])
clip2_p = pathlib.Path(sys.argv[4])
mode = sys.argv[5]
ready_file = pathlib.Path(sys.argv[6])
go_file = pathlib.Path(sys.argv[7])
call_log = pathlib.Path(sys.argv[8])

sys.path.insert(0, str(repo))
import room
from personal import mm_engine, track as ptrack

ptrack.DATA = data_dir
room.DB = data_dir / f"room_{os.getpid()}.sqlite"
# Production HTTPServer skips reverse DNS. Fail immediately if bind still calls getfqdn:
# on macOS 15+ that lookup can stall ~35s and miss the parent ready wait.
_orig_getfqdn = socket.getfqdn
def _blocked_getfqdn(name=""):
    raise RuntimeError("cross-process worker HTTP bind must not call socket.getfqdn()")
socket.getfqdn = _blocked_getfqdn
try:
    srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
finally:
    socket.getfqdn = _orig_getfqdn
port = srv.server_address[1]
srv.host = f"127.0.0.1:{port}"
srv.db_path = room.DB
th = threading.Thread(target=srv.serve_forever, daemon=True)
th.start()

def post(path, body, fields=None):
    headers = {"X-Room": room.TOKEN, "Origin": f"http://127.0.0.1:{port}"}
    if isinstance(body, bytes):
        headers["Content-Type"] = "application/octet-stream"
        headers["X-Fields"] = urlencode(fields or {})
        raw = body
    else:
        headers["Content-Type"] = "application/json"
        raw = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8", "replace"))

calls = [0]
def stub(url, payload, headers, timeout=90.0):
    calls[0] += 1
    with open(call_log, "a", encoding="utf-8") as fp:
        fp.write(f"{os.getpid()}:{calls[0]}\\n")
    time.sleep(0.25)
    p_val = 0.82 if calls[0] % 2 == 1 else 0.18
    obj = {
        "p_first_better": p_val, "diff_reason": "前两秒画面清楚",
        "first_card": {"seen_0_2s": "主体清晰", "heard_0_2s": "起声清晰", "felt_first_reaction": "清晰", "behavior_who_stays": "路人", "behavior_who_leaves": "无", "one_line_edit_tip": "保持"},
        "second_card": {"seen_0_2s": "偏慢", "heard_0_2s": "偏弱", "felt_first_reaction": "平", "behavior_who_stays": "老粉", "behavior_who_leaves": "快划", "one_line_edit_tip": "加快"},
    }
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj, ensure_ascii=False)}]}}]}

try:
    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline-key"}, clear=False), \
         mock.patch.object(mm_engine, "_http_post_json", side_effect=stub):
        _, s1 = post("/personal/pk/stage", clip1_p.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
        _, s2 = post("/personal/pk/stage", clip2_p.read_bytes(), {"account_scope": "default", "track": "talk", "ext": "mp4"})
        _, pv = post("/personal/pk/compare", {"stage_a": s1["stage_id"], "stage_b": s2["stage_id"], "account_scope": "default", "track": "talk"})
        ready_file.write_text("ready", encoding="utf-8")
        deadline = time.time() + 15.0
        while not go_file.exists() and time.time() < deadline:
            time.sleep(0.01)
        body = {"stage_a": s1["stage_id"], "stage_b": s2["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": pv["preview_token"]}
        if mode == "skipped":
            body["human_prior"] = "skipped"
        st, res = post("/personal/pk/compare", body)
        print(json.dumps({"pid": os.getpid(), "status": st, "local_calls": calls[0], "reused": res.get("reused"), "winner": res.get("winner")}), flush=True)
finally:
    srv.shutdown()
    srv.server_close()
"""
            worker_py = tdp / "cross_proc_worker.py"
            worker_py.write_text(worker_code, encoding="utf-8")
            r1_f = ready_dir / "w1.ready"
            r2_f = ready_dir / "w2.ready"
            p1 = subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", str(worker_py), str(ROOT), str(data_dir), str(clip_a_p), str(clip_b_p), "skipped", str(r1_f), str(go_file), str(call_log)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )
            p2 = subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", str(worker_py), str(ROOT), str(data_dir), str(clip_b_p), str(clip_a_p), "legacy", str(r2_f), str(go_file), str(call_log)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )
            try:
                deadline = time.time() + 20.0
                while (not r1_f.exists() or not r2_f.exists()) and time.time() < deadline:
                    if (p1.poll() is not None and not r1_f.exists()) or (p2.poll() is not None and not r2_f.exists()):
                        break
                    time.sleep(0.02)
                if not (r1_f.exists() and r2_f.exists()):
                    details = []
                    for idx, proc, ready in ((1, p1, r1_f), (2, p2, r2_f)):
                        if proc.poll() is None:
                            proc.kill()
                        out, err = proc.communicate(timeout=5)
                        details.append(
                            f"w{idx} ready={ready.exists()} rc={proc.returncode} "
                            f"stderr={err[-2000:]!r} stdout={out[-500:]!r}"
                        )
                    self.fail("Both OS worker processes must become ready: " + " | ".join(details))
                go_file.write_text("go", encoding="utf-8")
                out1, err1 = p1.communicate(timeout=30)
                out2, err2 = p2.communicate(timeout=30)
            finally:
                for proc in (p1, p2):
                    if proc.poll() is None:
                        proc.kill()
            self.assertEqual(p1.returncode, 0, err1)
            self.assertEqual(p2.returncode, 0, err2)
            j1 = json.loads(out1.strip().splitlines()[-1])
            j2 = json.loads(out2.strip().splitlines()[-1])
            self.assertEqual(sorted([j1["status"], j2["status"]]), [200, 200], (j1, j2))
            total_lines = [ln for ln in call_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(total_lines), 2, f"Cross-process concurrency must total <=2 calls, saw {total_lines}")
            led = loop_memory.load_ledger(data_dir)
            self.assertEqual(len(led.get("pk_evidence") or []), 1)
            with contextlib.closing(sqlite3.connect(str(pk_prior.store_path(data_dir)))) as conn:
                n_priors = conn.execute("SELECT COUNT(*) FROM pk_pair_priors").fetchone()[0]
            self.assertEqual(n_priors, 1)

    # --- RC2 P0-2: Irrevocable known outcome across withdraw/restore/early/late/interleave ---
    def test_rc2_p0_2_irrevocable_known_outcome_and_interleave(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    return _fake_gemini_pk_resp(p_first=0.80)

                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    # Import -> withdraw -> restore -> withdraw again: MUST stay non-blind!
                    loop_memory.import_history_references(
                        h.data_dir, account_scope="default", track="talk", tier="tier1_local",
                        model_id="tier1_local_baseline", modality="local_strict_2s_slice",
                        source_has_audio=True, bank_sha=None,
                        items=[{"opening_sha16": sa["opening_sha16"], "actual_pct": 31.2, "confirmed_24h": True}],
                    )
                    rev = loop_memory.reference_archive(h.data_dir, "default", "talk")[0]["revision"]
                    loop_memory.reference_status(h.data_dir, "default", "talk", [rev], withdraw=True)
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk"})
                    self.assertFalse(pv["prior_status"]["eligible_for_blind_prior"])
                    st_w, res_w = h.post("/personal/pk/compare", {
                        "stage_a": sb["stage_id"], "stage_b": sa["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st_w, 409, res_w)
                    self.assertEqual(calls[0], 0)

                    # Early preview (<24h) outcome on clip_s also blocks blind prior!
                    sc_s, sc_b = self._stage_pair(h, self.clip_s, self.clip_b, scope="early_acc")
                    t0 = time.time() - 5 * 3600
                    rec = loop_memory.record_prepublish(
                        h.data_dir, opening_sha16=sc_s["opening_sha16"], tier="tier1_local",
                        predicted_pct=35.0, account_scope="early_acc", track="talk",
                        model_id="tier1_local_baseline", provenance="server_sealed", now_epoch=t0,
                    )
                    loop_memory.settle_actual(
                        h.data_dir, opening_sha16=sc_s["opening_sha16"], actual_pct=28.0,
                        ticket_id=rec["record"]["ticket_id"], account_scope="early_acc",
                        published_at_epoch=t0 + 10, observed_at_epoch=t0 + 2 * 3600, now_epoch=t0 + 2 * 3600,
                    )
                    _, pv_e = h.post("/personal/pk/compare", {"stage_a": sc_s["stage_id"], "stage_b": sc_b["stage_id"], "account_scope": "early_acc", "track": "talk"})
                    self.assertFalse(pv_e["prior_status"]["eligible_for_blind_prior"])
                    st_e, _ = h.post("/personal/pk/compare", {
                        "stage_a": sc_s["stage_id"], "stage_b": sc_b["stage_id"],
                        "account_scope": "early_acc", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv_e["preview_token"], "human_prior": "B",
                    })
                    self.assertEqual(st_e, 409)
                    self.assertEqual(calls[0], 0)

                    # Interleave race right before _connect inside acquire_or_verify_2s_prior -> blocked 409, 0 calls
                    si_a, si_b = self._stage_pair(h, self.clip_a, self.clip_s, scope="race_acc")
                    _, pv_i = h.post("/personal/pk/compare", {"stage_a": si_a["stage_id"], "stage_b": si_b["stage_id"], "account_scope": "race_acc", "track": "talk"})
                    orig_conn = pk_prior._connect
                    triggered = []
                    def _interleave(d):
                        if not triggered:
                            triggered.append(True)
                            t_old = time.time() - 30 * 3600
                            rr = loop_memory.record_prepublish(
                                d, opening_sha16=si_a["opening_sha16"], tier="tier1_local",
                                predicted_pct=35.0, account_scope="race_acc", track="talk",
                                model_id="tier1_local_baseline", provenance="server_sealed", now_epoch=t_old,
                            )
                            loop_memory.settle_actual(
                                d, opening_sha16=si_a["opening_sha16"], actual_pct=21.0,
                                ticket_id=rr["record"]["ticket_id"], account_scope="race_acc",
                                published_at_epoch=t_old + 5, observed_at_epoch=t_old + 24.5 * 3600, now_epoch=t_old + 24.5 * 3600,
                            )
                        return orig_conn(d)
                    with mock.patch.object(pk_prior, "_connect", side_effect=_interleave):
                        st_i, _ = h.post("/personal/pk/compare", {
                            "stage_a": si_a["stage_id"], "stage_b": si_b["stage_id"],
                            "account_scope": "race_acc", "track": "talk",
                            "consent": "pk-two-clips", "preview_token": pv_i["preview_token"], "human_prior": "A",
                        })
                    self.assertEqual(st_i, 409)
                    self.assertEqual(calls[0], 0)
            finally:
                h.close()

    # --- RC2 P0-3: Visual-only 5s stage swap rejected, unwritable same2s fails 503, independent 5s rows ---
    def test_rc2_p0_3_5s_binding_unwritable_and_independent_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _stub5(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    obj = {
                        "first_summary": "A稳", "second_summary": "B平",
                        "first_ad_alarm": 2, "second_ad_alarm": 3,
                        "first_payoff_2_5s": 8, "second_payoff_2_5s": 6,
                        "diff_reason": "A更稳", "p_first_better": 0.8 if calls[0] % 2 == 1 else 0.2,
                        "first_edit_tip": "不变", "second_edit_tip": "加快",
                    }
                    return {"choices": [{"message": {"content": json.dumps(obj, ensure_ascii=False)}}]}

                with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub5):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b, include_5s=True)
                    sx, _ = self._stage_pair(h, self.clip_a_diff_audio, self.clip_b, include_5s=True)
                    self.assertNotEqual(sa["payload_sha"], sx["payload_sha"])
                    _, pv5 = h.post("/personal/pk/compare-5s", {
                        "dry_run": True, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "openai_compat",
                    })
                    st_sw, _ = h.post("/personal/pk/compare-5s", {
                        "dry_run": False, "stage_a": sx["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "openai_compat",
                        "preview_token": pv5["preview_token"], "consent": "pk-5s-once",
                    })
                    self.assertEqual(st_sw, 409)
                    self.assertEqual(calls[0], 0)

                    # Same-2s diff-5s with unwritable DB -> 503 and 0 calls
                    s2a, s2b = self._stage_pair(h, self.clip_s2_a, self.clip_s2_b, include_5s=True)
                    self.assertEqual(s2a["payload_sha"], s2b["payload_sha"])
                    _, pv_s2 = h.post("/personal/pk/compare-5s", {
                        "dry_run": True, "stage_a": s2a["stage_id"], "stage_b": s2b["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "openai_compat",
                    })
                    pk_prior.store_path(h.data_dir).mkdir()
                    st_unw, _ = h.post("/personal/pk/compare-5s", {
                        "dry_run": False, "stage_a": s2a["stage_id"], "stage_b": s2b["stage_id"],
                        "account_scope": "default", "track": "talk", "provider": "openai_compat",
                        "preview_token": pv_s2["preview_token"], "consent": "pk-5s-once",
                    })
                    self.assertEqual(st_unw, 503)
                    self.assertEqual(calls[0], 0)
                    pk_prior.store_path(h.data_dir).rmdir()

                    # Independent 5s version rows sharing the same 2s pair never overwrite each other
                    pk_prior.record_5s_exposure(
                        h.data_dir, account_scope="default",
                        full_sha_2s_a="1" * 64, full_sha_2s_b="2" * 64,
                        full_sha_5s_a="3" * 64, full_sha_5s_b="4" * 64,
                        state="returned", request_token="tok-v1",
                    )
                    pk_prior.record_5s_exposure(
                        h.data_dir, account_scope="default",
                        full_sha_2s_a="1" * 64, full_sha_2s_b="2" * 64,
                        full_sha_5s_a="5" * 64, full_sha_5s_b="6" * 64,
                        state="technical_failed", request_token="tok-v2",
                    )
                    with contextlib.closing(sqlite3.connect(str(pk_prior.store_path(h.data_dir)))) as conn:
                        rows = sorted(conn.execute("SELECT substr(sha_5s_low,1,1), substr(sha_5s_high,1,1), exposure_state FROM pk_5s_exposures").fetchall())
                    self.assertEqual(rows, [("3", "4", "returned"), ("5", "6", "technical_failed")])
            finally:
                h.close()

    # --- RC2 P0-4: Post-send storage faults (2s & 5s, exception & False return) + strict display ack ---
    def test_rc2_p0_4_post_send_faults_and_display_ack(self) -> None:
        # 4a. 2s post-send update returns ok=False -> 503 with exact attempts=2, may_have_billed=True, evidence_preserved=True
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    return _fake_gemini_pk_resp(p_first=0.82 if calls[0] == 1 else 0.18)
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub), \
                     mock.patch.object(pk_prior, "update_2s_exposure_state", return_value={"ok": False, "updated": False, "reason": "simulated_false"}):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    st, res = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st, 503, res)
                    self.assertEqual(res["attempted_requests"], 2)
                    self.assertTrue(res["may_have_billed"])
                    self.assertFalse(res["auto_retried"])
                    self.assertTrue(res["evidence_preserved"])
                    self.assertEqual(len(loop_memory.load_ledger(h.data_dir)["pk_evidence"]), 1)
            finally:
                h.close()

        # 4b. 5s post-send record_5s_exposure returns False after 2 calls -> 503 with attempts=2, may_have_billed=True
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _stub5(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    obj = {"first_summary": "A稳", "second_summary": "B平", "first_ad_alarm": 2, "second_ad_alarm": 3, "first_payoff_2_5s": 8, "second_payoff_2_5s": 6, "diff_reason": "A更稳", "p_first_better": 0.8 if calls[0] == 1 else 0.2, "first_edit_tip": "不变", "second_edit_tip": "加快"}
                    return {"choices": [{"message": {"content": json.dumps(obj, ensure_ascii=False)}}]}
                orig_rec5 = pk_prior.record_5s_exposure
                def _fail_on_return(*args, **kw):
                    if kw.get("state") == "returned":
                        return False
                    return orig_rec5(*args, **kw)
                with mock.patch.dict(os.environ, {"ARK_API_KEY": "fake-ark"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub5), \
                     mock.patch.object(pk_prior, "record_5s_exposure", side_effect=_fail_on_return):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b, include_5s=True)
                    _, pv5 = h.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "provider": "openai_compat"})
                    st5, r5 = h.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "provider": "openai_compat", "preview_token": pv5["preview_token"], "consent": "pk-5s-once"})
                    self.assertEqual(st5, 503, r5)
                    self.assertEqual(r5["attempted_requests"], 2)
                    self.assertTrue(r5["may_have_billed"])
                    self.assertFalse(r5["auto_retried"])
            finally:
                h.close()

        # 4c. Display ack requires valid token, rejects technical_failed, and is idempotent on repeat
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                calls = [0]
                def _stub(url, payload, headers, timeout=90.0):
                    calls[0] += 1
                    return _fake_gemini_pk_resp(p_first=0.82 if calls[0] == 1 else 0.18)
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub):
                    sa, sb = self._stage_pair(h, self.clip_a, self.clip_b)
                    _, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    st, res = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"],
                        "account_scope": "default", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"], "human_prior": "A",
                    })
                    self.assertEqual(st, 200)
                    dtok = res["prior_display_token"]
                    self.assertTrue(dtok)
                    # Missing or wrong token -> 409
                    st_miss, _ = h.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa["payload_sha"], "payload_sha_b": sb["payload_sha"]})
                    self.assertEqual(st_miss, 409)
                    st_wrong, _ = h.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa["payload_sha"], "payload_sha_b": sb["payload_sha"], "display_token": "wrong-token"})
                    self.assertEqual(st_wrong, 409)
                    # Exact token -> 200 updated=True
                    st_ok1, r_ok1 = h.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa["payload_sha"], "payload_sha_b": sb["payload_sha"], "display_token": dtok})
                    self.assertEqual(st_ok1, 200)
                    self.assertTrue(r_ok1["updated"])
                    # Repeat -> 200 idempotent already_displayed=True
                    st_ok2, r_ok2 = h.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa["payload_sha"], "payload_sha_b": sb["payload_sha"], "display_token": dtok})
                    self.assertEqual(st_ok2, 200)
                    self.assertFalse(r_ok2["updated"])
                    self.assertTrue(r_ok2["already_displayed"])
            finally:
                h.close()

    # --- RC2 P0-6: Mixed/pure-visual/beyond-window + read-time legacy sanitization + swapped audio/label flip ---
    def test_rc2_p0_6_grounding_swapped_read_and_legacy_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                sa, sb = self._stage_pair(h, self.clip_a, self.clip_s)
                # Inject a dirty legacy pk_evidence row on disk directly (before RC2 filter)
                dirty_payload = {
                    "opening_a": sa["opening_sha16"],
                    "opening_b": sb["opening_sha16"],
                    "source_has_audio_a": True,
                    "source_has_audio_b": False,
                    "raw_p_a_when_first": 0.84,
                    "raw_p_b_when_first": 0.16,
                    "winner": "A",
                    "verdict": "decided",
                    "p_a_better": 0.84,
                    "p_ab": 0.84,
                    "p_ba_for_a": 0.84,
                    "min_margin": 0.03,
                    "diff_reason_ab": "A 片第 3 秒出现领奖台，B 片钢琴前奏清晰",
                    "diff_reason_ba": "A 片画面干净，B 片偏暗",
                    "side_by_side_cards": {
                        "A": {"seen_0_2s": "第 4 秒很精彩", "heard_0_2s": "人声清亮", "one_line_edit_tip": "保留前 1 秒"},
                        "B": {"seen_0_2s": "画面偏暗", "heard_0_2s": "低频轰鸣震耳欲聋", "one_line_edit_tip": "把配乐调小"},
                    },
                }
                loop_memory.record_pk_evidence(
                    h.data_dir, account_scope="default", track="talk", model_id="gemini-4-neon",
                    protocol_version=mm_engine.PK_PROTOCOL_VERSION, bank_sha=None, rules_digest="none",
                    opening_a=sa["opening_sha16"], opening_b=sb["opening_sha16"], verdict_payload=dirty_payload,
                )
                raw_disk_before = loop_memory.ledger_path(h.data_dir).read_bytes()
                # Read back in SWAPPED order (B=silent, A=audio) -> must sanitize dirty text, flip A/B labels, keep disk & votes intact!
                _, pv = h.post("/personal/pk/compare", {"stage_a": sb["stage_id"], "stage_b": sa["stage_id"], "account_scope": "default", "track": "talk"})
                st, res = h.post("/personal/pk/compare", {
                    "stage_a": sb["stage_id"], "stage_b": sa["stage_id"],
                    "account_scope": "default", "track": "talk",
                    "consent": "pk-two-clips", "preview_token": pv["preview_token"],
                })
                self.assertEqual(st, 200, res)
                self.assertEqual(res["winner"], "B")
                self.assertFalse(res["source_has_audio_a"])
                self.assertTrue(res["source_has_audio_b"])
                self.assertNotIn("领奖台", json.dumps(res, ensure_ascii=False))
                self.assertNotIn("钢琴前奏", json.dumps(res, ensure_ascii=False))
                self.assertNotIn("轰鸣", json.dumps(res, ensure_ascii=False))
                self.assertIn("未听原声", res["side_by_side_cards"]["A"]["heard_0_2s"])
                # Flipped label check: original "A 片画面干净，B 片偏暗" -> swapped "B 片画面干净，A 片偏暗"
                self.assertEqual(res["diff_reason_ab"], "B 片画面干净，A 片偏暗")
                # Disk ledger bytes untouched (read-only sanitization)
                self.assertEqual(loop_memory.ledger_path(h.data_dir).read_bytes(), raw_disk_before)
            finally:
                h.close()

    # --- RC2 P1-1: Legacy null preservation + cold-start denominator separation ---
    def test_rc2_p1_1_legacy_null_and_cold_start_denominator(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            t0 = time.time() - 30 * 3600
            for idx, snap in enumerate(({}, {"ready": None}, {"mode": "unknown_old"})):
                op = f"ee0000000000000{idx}"
                rec = loop_memory.record_prepublish(
                    d, opening_sha16=op, tier="tier1_local", predicted_pct=35.0,
                    account_scope="default", track="talk", model_id="tier1_local_baseline",
                    prediction_snapshot=snap, provenance="server_sealed", now_epoch=t0 + idx,
                )
                loop_memory.settle_actual(
                    d, opening_sha16=op, actual_pct=25.0, ticket_id=rec["record"]["ticket_id"],
                    account_scope="default", published_at_epoch=t0 + idx + 5,
                    observed_at_epoch=t0 + idx + 24.5 * 3600, now_epoch=t0 + idx + 24.5 * 3600,
                )
            trials = loop_memory.trial_list(d, "default", "talk")
            self.assertEqual(len(trials), 3)
            for tr in trials:
                self.assertIsNone(tr["cold_start"], f"Unknown snapshot must keep cold_start=None, got {tr}")

        # Single settled cold-start ticket -> content_comparable_count=0, content_comparable_mae=None
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            t0 = time.time() - 30 * 3600
            rec = loop_memory.record_prepublish(
                d, opening_sha16="ff00000000000001", tier="tier1_local", predicted_pct=35.0,
                account_scope="default", track="talk", model_id="tier1_local_baseline",
                prediction_snapshot={"ready": False, "mode": "tier1_cold_start_constant35", "is_cold_start_fixed_baseline": True},
                provenance="server_sealed", now_epoch=t0,
            )
            loop_memory.settle_actual(
                d, opening_sha16="ff00000000000001", actual_pct=25.0, ticket_id=rec["record"]["ticket_id"],
                account_scope="default", published_at_epoch=t0 + 5,
                observed_at_epoch=t0 + 24.5 * 3600, now_epoch=t0 + 24.5 * 3600,
            )
            dash = loop_memory.get_loop_dashboard(d, account_scope="default", track="talk")
            self.assertEqual(dash["total_settled_24h_official"], 1)
            self.assertEqual(dash["recent_error_change"]["all_mae"], 10.0)
            self.assertTrue(dash["recent_error_change"]["includes_cold_start_fixed_baseline"])
            self.assertEqual(dash["content_prediction_summary"]["content_comparable_count"], 0)
            self.assertIsNone(dash["content_prediction_summary"]["content_comparable_mae"])
            self.assertEqual(dash["content_prediction_summary"]["cold_start_fixed_baseline_count"], 1)

    # --- RC2 P1-5: Distinct provider error classifications (401/403/402/429/timeout/network/parse), 0 retry, no secret ---
    def test_rc2_p1_5_provider_error_taxonomy_and_zero_retry(self) -> None:
        cases = [
            ("401", mm_engine.ProviderCallError("auth fail SECRET_TOK_999", call_status="auth_error", http_status=401), 502, "auth_error"),
            ("403", ValueError("HTTP 403 forbidden SECRET_TOK_999"), 502, "auth_error"),
            ("402", mm_engine.ProviderCallError("quota fail SECRET_TOK_999", call_status="quota_error", http_status=402), 502, "quota_error"),
            ("429", ValueError("云端接口触发限流（HTTP 429），请稍后再试。"), 429, "rate_limited"),
            ("timeout", TimeoutError("timed out SECRET_TOK_999"), 504, "timeout"),
            ("network", OSError("connection refused SECRET_TOK_999"), 502, "network_error"),
            ("parse", ValueError("模型返回不是合法 JSON: SECRET_TOK_999"), 502, "parse_error"),
        ]
        for label, exc, exp_http, exp_status in cases:
            with tempfile.TemporaryDirectory() as td:
                h = _LocalRoomHarness(pathlib.Path(td))
                try:
                    calls = [0]
                    def _err_stub(url, payload, headers, timeout=90.0):
                        calls[0] += 1
                        raise exc
                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "SECRET_TOK_999", "ARK_API_KEY": "SECRET_TOK_999"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_err_stub):
                        sa, sb = self._stage_pair(h, self.clip_a, self.clip_b, include_5s=True)
                        # 2s PK check
                        _, pv2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                        st2, r2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                        self.assertEqual(st2, exp_http, (label, r2))
                        self.assertEqual(r2["call_status"], exp_status, (label, r2))
                        self.assertEqual(r2["attempted_requests"], 1)
                        self.assertFalse(r2["auto_retried"])
                        self.assertEqual(calls[0], 1)
                        self.assertNotIn("SECRET_TOK_999", json.dumps(r2, ensure_ascii=False))

                        # 5s PK check
                        calls[0] = 0
                        _, pv5 = h.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "provider": "openai_compat"})
                        st5, r5 = h.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "provider": "openai_compat", "preview_token": pv5["preview_token"], "consent": "pk-5s-once"})
                        self.assertEqual(st5, exp_http, (label, r5))
                        self.assertEqual(r5["call_status"], exp_status, (label, r5))
                        self.assertEqual(r5["attempted_requests"], 1)
                        self.assertFalse(r5["auto_retried"])
                        self.assertEqual(calls[0], 1)
                        self.assertNotIn("SECRET_TOK_999", json.dumps(r5, ensure_ascii=False))
                finally:
                    h.close()


class TestV210RC3CrossFamilyAuditRegressions(unittest.TestCase):
    """Permanent regression lock for every P0/P1/P2 finding from the 5-way cross-family RC2 audit."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="shine_v210_rc3_clips_")
        td = pathlib.Path(cls._tmp.name)
        cls.clip_a = _make_mp4(td / "a.mp4", color="red", dur=6.2, freq=420).read_bytes()
        cls.clip_b = _make_mp4(td / "b.mp4", color="cyan", dur=6.2, freq=520).read_bytes()
        cls.clip_silent = _make_mp4(td / "s.mp4", color="green", dur=6.2, freq=None).read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _stage_pair(self, h: _LocalRoomHarness, raw_a: bytes, raw_b: bytes, *, scope: str = "default", include_5s: bool = True):
        return TestV210RC1PlanAAdversarial()._stage_pair(h, raw_a, raw_b, scope=scope, include_5s=include_5s)

    def test_rc3_p0_move_reference_and_pending_unverified_settle_block_blind_prior(self):
        """P0 #1 & #2: move_reference(acc1->acc2) & settle_actual(obs=None) MUST irrevocably block blind prior."""
        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            data_dir = h.data_dir
            try:
                sa, sb = self._stage_pair(h, self.clip_a, self.clip_b, scope="acc1", include_5s=False)
                # 1. Import ref into acc1, then move to acc2 -> acc1 MUST still remember it!
                imp = loop_memory.import_history_references(
                    data_dir, account_scope="acc1", track="talk", tier="tier1_local",
                    model_id="tier1_local_baseline", modality="local_strict_2s_slice", source_has_audio=True,
                    bank_sha=None, items=[{"opening_sha16": sa["opening_sha16"], "actual_pct": 29.0, "published_at_epoch": time.time() - 48 * 3600}],
                )
                rev_id = loop_memory.reference_archive(data_dir, "acc1", "talk", withdrawn=False)[0]["revision"]
                self.assertTrue(loop_memory.move_reference(data_dir, "acc1", "talk", [rev_id], "acc2", "talk"))
                st_pv, pv = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "acc1", "track": "talk"})
                self.assertEqual(st_pv, 200)
                self.assertFalse(pv["prior_status"]["eligible_for_blind_prior"])
                calls = [0]
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=lambda *a, **kw: (calls.__setitem__(0, calls[0] + 1), _fake_gemini_pk_resp(0.8))[1]):
                    st_c, r_c = h.post("/personal/pk/compare", {
                        "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "acc1", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv["preview_token"], "human_prior": "A",
                    })
                self.assertEqual(st_c, 409, r_c)
                self.assertEqual(calls[0], 0)

                # 2. settle_actual without observed_at_epoch writes pending_unverified_actual_pct -> MUST block blind prior!
                sa2, sb2 = self._stage_pair(h, self.clip_a, self.clip_b, scope="acc_pend", include_5s=False)
                ts_old = time.time() - 30 * 3600
                rec = loop_memory.record_prepublish(
                    data_dir, opening_sha16=sa2["opening_sha16"], tier="tier1_local", predicted_pct=35.0,
                    account_scope="acc_pend", track="talk", model_id="tier1_local_baseline", provenance="server_sealed",
                    now_epoch=ts_old,
                )["record"]
                st_s, r_s = h.post("/personal/loop/settle", {
                    "account_scope": "acc_pend", "opening_sha16": sa2["opening_sha16"],
                    "actual_pct": 21.5, "ticket_id": rec["ticket_id"], "published_at_epoch": ts_old + 10,
                })
                self.assertEqual(st_s, 200, r_s)
                self.assertEqual(r_s["record"].get("pending_unverified_actual_pct"), 21.5)
                st_pv2, pv2 = h.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "acc_pend", "track": "talk"})
                self.assertEqual(st_pv2, 200)
                self.assertFalse(pv2["prior_status"]["eligible_for_blind_prior"])
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=lambda *a, **kw: (calls.__setitem__(0, calls[0] + 1), _fake_gemini_pk_resp(0.8))[1]):
                    st_c2, r_c2 = h.post("/personal/pk/compare", {
                        "stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "acc_pend", "track": "talk",
                        "consent": "pk-two-clips", "preview_token": pv2["preview_token"], "human_prior": "A",
                    })
                self.assertEqual(st_c2, 409, r_c2)
                self.assertEqual(calls[0], 0)
            finally:
                h.close()

    def test_rc3_p1_5s_cross_process_mutex_loser_token_and_post_send_deleted_db(self):
        """P1: 5s PK cross-process mutex (2 OS procs = 2 calls), loser token consumed, pre-send False & post-send deleted DB fail closed."""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            # A. 2 OS subprocesses sharing DATA dir hitting /personal/pk/compare-5s concurrently
            shared = base / "shared_5s"
            shared.mkdir()
            (base / "a.mp4").write_bytes(self.clip_a)
            (base / "b.mp4").write_bytes(self.clip_b)
            repo_root = pathlib.Path(__file__).resolve().parents[1]
            worker_code = """
import json, os, pathlib, sys, time
from unittest import mock
sys.path[:0] = [sys.argv[1], str(pathlib.Path(sys.argv[1]) / 'tests')]
import test_v210_rc1_plan_a as T
from personal import mm_engine as M
d = pathlib.Path(sys.argv[2]); role = sys.argv[3]
a = pathlib.Path(sys.argv[4]).read_bytes(); b = pathlib.Path(sys.argv[5]).read_bytes()
h = T._LocalRoomHarness(d); calls = 0
def fake(*args, **kw):
    global calls; calls += 1
    if calls == 1:
        (d / f'sent_{role}').touch()
        time.sleep(0.6)
    p = 0.8 if calls == 1 else 0.2
    data = dict(first_summary='A稳', second_summary='B平', first_ad_alarm=2, second_ad_alarm=3, first_payoff_2_5s=8, second_payoff_2_5s=6, diff_reason='A更稳', p_first_better=p, first_edit_tip='不变', second_edit_tip='加快')
    return {'choices': [{'message': {'content': json.dumps(data)}}]}
try:
    with mock.patch.dict(os.environ, {'ARK_API_KEY': 'offline', 'NO_PROXY': '*'}), mock.patch.object(M, '_http_post_json', side_effect=fake):
        x, y = T.TestV210RC1PlanAAdversarial()._stage_pair(h, a if role == '0' else b, b if role == '0' else a, include_5s=True)
        pay = dict(stage_a=x['stage_id'], stage_b=y['stage_id'], account_scope='default', track='talk', provider='openai_compat', dry_run=True)
        s0, r0 = h.post('/personal/pk/compare-5s', pay); assert s0 == 200, r0
        pay.update(dry_run=False, preview_token=r0['preview_token'], consent='pk-5s-once')
        (d / f'ready_{role}').touch()
        deadline = time.monotonic() + 15.0
        while not (d / 'go').exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        if role == '1':
            while not (d / 'sent_0').exists() and time.monotonic() < deadline:
                time.sleep(0.01)
        s1, r1 = h.post('/personal/pk/compare-5s', pay)
        print(json.dumps({'role': role, 'status': s1, 'code': r1.get('code'), 'calls': calls}), flush=True)
finally:
    h.close()
"""
            p0 = subprocess.Popen([sys.executable, "-B", "-c", worker_code, str(repo_root), str(shared), "0", str(base / "a.mp4"), str(base / "b.mp4")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
            p1 = subprocess.Popen([sys.executable, "-B", "-c", worker_code, str(repo_root), str(shared), "1", str(base / "a.mp4"), str(base / "b.mp4")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
            t0 = time.monotonic()
            while not ((shared / "ready_0").exists() and (shared / "ready_1").exists()) and time.monotonic() - t0 < 15.0:
                time.sleep(0.02)
            (shared / "go").touch()
            o0, e0 = p0.communicate(timeout=30)
            o1, e1 = p1.communicate(timeout=30)
            self.assertEqual(p0.returncode, 0, e0)
            self.assertEqual(p1.returncode, 0, e1)
            j0, j1 = json.loads(o0.strip().splitlines()[-1]), json.loads(o1.strip().splitlines()[-1])
            self.assertEqual(sorted([j0["status"], j1["status"]]), [200, 409], (j0, j1))
            self.assertEqual(j0["calls"] + j1["calls"], 2, (j0, j1))
            loser = j0 if j0["status"] == 409 else j1
            self.assertEqual(loser["code"], "five_sec_in_flight")

            # B. Same-process loser token consumed + pre-send False blocks + post-send deleted DB raises 503
            import concurrent.futures
            d2 = base / "single_5s"
            d2.mkdir()
            h = _LocalRoomHarness(d2)
            try:
                sa, sb = self._stage_pair(h, self.clip_a, self.clip_b, include_5s=True)
                def _mk5():
                    st, pv = h.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "provider": "openai_compat"})
                    self.assertEqual(st, 200, pv)
                    return {"dry_run": False, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "provider": "openai_compat", "preview_token": pv["preview_token"], "consent": "pk-5s-once"}
                calls = [0]
                entered, release = threading.Event(), threading.Event()
                def _slow5(*a, **kw):
                    calls[0] += 1
                    if calls[0] == 1:
                        entered.set(); release.wait(5.0); raise TimeoutError("t1")
                    return {"choices": [{"message": {"content": json.dumps({"p_first_better": 0.8, "first_summary": "A", "second_summary": "B", "first_ad_alarm": 2, "second_ad_alarm": 3, "first_payoff_2_5s": 8, "second_payoff_2_5s": 6, "diff_reason": "A", "first_edit_tip": "ok", "second_edit_tip": "ok"})}}]}
                with mock.patch.dict(os.environ, {"ARK_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_slow5):
                    p_a, p_b = _mk5(), _mk5()
                    with concurrent.futures.ThreadPoolExecutor(1) as pool:
                        fut = pool.submit(h.post, "/personal/pk/compare-5s", p_a)
                        self.assertTrue(entered.wait(5.0))
                        st_loser, r_loser = h.post("/personal/pk/compare-5s", p_b)
                        release.set()
                        st_owner, _ = fut.result(timeout=10)
                    self.assertEqual(st_owner, 504)
                    self.assertEqual(st_loser, 409)
                    self.assertEqual(r_loser.get("code"), "five_sec_in_flight")
                    n_before = calls[0]
                    # Replaying loser's already-consumed token MUST fail 409 with 0 extra calls!
                    st_rep, r_rep = h.post("/personal/pk/compare-5s", p_b)
                    self.assertEqual(st_rep, 409, r_rep)
                    self.assertEqual(calls[0], n_before)

                # Pre-send record_5s_exposure returning False -> 503 and 0 calls
                calls[0] = 0
                with mock.patch.dict(os.environ, {"ARK_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(pk_prior, "record_5s_exposure", return_value=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_slow5):
                    st_pf, r_pf = h.post("/personal/pk/compare-5s", _mk5())
                self.assertEqual(st_pf, 503, r_pf)
                self.assertEqual(r_pf.get("attempted_requests"), 0)
                self.assertEqual(calls[0], 0)

                # Post-send deleted DB -> 503 (require_existing=True must NOT silently recreate DB)
                calls[0] = 0
                def _del_on_2(*a, **kw):
                    calls[0] += 1
                    if calls[0] == 2:
                        pk_prior.store_path(h.data_dir).unlink(missing_ok=True)
                    p = 0.8 if calls[0] == 1 else 0.2
                    return {"choices": [{"message": {"content": json.dumps({"p_first_better": p, "first_summary": "A", "second_summary": "B", "first_ad_alarm": 2, "second_ad_alarm": 3, "first_payoff_2_5s": 8, "second_payoff_2_5s": 6, "diff_reason": "A", "first_edit_tip": "ok", "second_edit_tip": "ok"})}}]}
                with mock.patch.dict(os.environ, {"ARK_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_del_on_2):
                    st_del, r_del = h.post("/personal/pk/compare-5s", _mk5())
                self.assertEqual(st_del, 503, r_del)
                self.assertEqual(r_del.get("call_status"), "storage_sync_failed_after_send")
                self.assertFalse(pk_prior.store_path(h.data_dir).exists())
            finally:
                h.close()

    def test_rc3_p1_2s_post_send_evidence_fault_no_secret_leak_display_monotonic_and_ro_dryrun(self):
        """P1/P2: ledger write OSError->503, prior_sync_reason zero leak, cache recovery, display monotonic, corrupt DB->503, dry-run zero DDL."""
        with tempfile.TemporaryDirectory() as td:
            root_td = pathlib.Path(td)
            h = _LocalRoomHarness(root_td)
            d = h.data_dir
            try:
                sa, sb = self._stage_pair(h, self.clip_a, self.clip_b, include_5s=False)
                # 1. Corrupt DB on dry_run -> 503 (not 400); corrupt DB on /prior-displayed -> 503 (not 409)
                pk_prior.store_path(d).write_bytes(b"corrupt sqlite bytes" * 50)
                st_dr, r_dr = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                self.assertEqual(st_dr, 503, r_dr)
                st_pd, r_pd = h.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa["payload_sha"], "payload_sha_b": sb["payload_sha"], "display_token": "tok1234567890"})
                self.assertEqual(st_pd, 503, r_pd)
                self.assertEqual(r_pd.get("code"), "prior_display_storage_error")
                pk_prior.store_path(d).unlink()

                # 2. Create legacy RC1-like SQLite (no return_ack_token column) -> dry_run MUST NOT alter file bytes!
                con = sqlite3.connect(str(pk_prior.store_path(d)))
                con.execute("CREATE TABLE pk_5s_exposures (account_scope TEXT, pair_key_2s TEXT, sha_5s_low TEXT, sha_5s_high TEXT, requested_at_epoch REAL, exposure_state TEXT)")
                con.commit(); con.close()
                raw_before = pk_prior.store_path(d).read_bytes()
                st_ro, _ = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                self.assertEqual(st_ro, 200)
                self.assertEqual(pk_prior.store_path(d).read_bytes(), raw_before, "dry_run must NEVER mutate legacy SQLite!")
                pk_prior.store_path(d).unlink()

                # 3. Post-send record_pk_evidence OSError -> 503 pk_evidence_post_write_failed (evidence_preserved=False, NOT 502 network_error)
                _, pv1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                calls = [0]
                def _ok2(*a, **kw):
                    calls[0] += 1
                    return _fake_gemini_pk_resp(0.8 if calls[0] % 2 == 1 else 0.2)
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_ok2), \
                     mock.patch.object(loop_memory, "record_pk_evidence", side_effect=OSError("DISK_FULL_SECRET_XYZ")):
                    st_ev, r_ev = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": pv1["preview_token"]})
                self.assertEqual(st_ev, 503, r_ev)
                self.assertEqual(r_ev.get("code"), "pk_evidence_post_write_failed")
                self.assertFalse(r_ev.get("evidence_preserved"))
                self.assertEqual(r_ev.get("attempted_requests"), 2)
                self.assertTrue(r_ev.get("may_have_billed"))
                self.assertNotIn("DISK_FULL_SECRET_XYZ", json.dumps(r_ev, ensure_ascii=False))

                # 4. Post-send prior update raises OSError('SECRET_LEAK_777') -> 503 zero leak; next cache replay repairs exposure_state -> 'returned' + token!
                d2 = root_td / "sub2"; d2.mkdir()
                h2 = _LocalRoomHarness(d2)
                try:
                    sa2, sb2 = self._stage_pair(h2, self.clip_a, self.clip_b, include_5s=False)
                    _, pv2 = h2.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "default", "track": "talk"})
                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                         mock.patch.object(mm_engine, "_http_post_json", side_effect=_ok2), \
                         mock.patch.object(pk_prior, "update_2s_exposure_state", side_effect=OSError("SECRET_LEAK_777")):
                        st_p2, r_p2 = h2.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": pv2["preview_token"], "human_prior": "A"})
                    self.assertEqual(st_p2, 503, r_p2)
                    self.assertTrue(r_p2.get("evidence_preserved"))
                    self.assertEqual(r_p2.get("prior_sync_reason"), "prior_storage_exception")
                    self.assertNotIn("SECRET_LEAK_777", json.dumps(r_p2, ensure_ascii=False))
                    # Cache replay restores 'returned' + valid token (0 calls), ack transitions to 'displayed', subsequent 'returned' NEVER regresses!
                    _, pv3 = h2.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "default", "track": "talk"})
                    st_rep, r_rep = h2.post("/personal/pk/compare", {"stage_a": sa2["stage_id"], "stage_b": sb2["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": pv3["preview_token"]})
                    self.assertEqual(st_rep, 200, r_rep)
                    self.assertEqual(r_rep["human_prior_summary"]["exposure_state"], "returned")
                    tok = r_rep.get("prior_display_token")
                    self.assertTrue(bool(tok))
                    st_ack, r_ack = h2.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa2["payload_sha"], "payload_sha_b": sb2["payload_sha"], "display_token": tok})
                    self.assertEqual(st_ack, 200, r_ack)
                    pk_prior.update_2s_exposure_state(h2.data_dir, account_scope="default", full_sha_a=sa2["payload_sha"], full_sha_b=sb2["payload_sha"], state="returned", return_ack_token="newtok")
                    st_after = pk_prior.get_2s_prior_state(h2.data_dir, account_scope="default", full_sha_a=sa2["payload_sha"], full_sha_b=sb2["payload_sha"])
                    self.assertEqual(st_after["exposure_state"], "displayed")
                finally:
                    h2.close()
            finally:
                h.close()

    def test_rc3_p1_grounding_swapped_replay_error_taxonomy_and_dashboard_denominator(self):
        """P1: /personal/pk/swapped sanitizes read, A片/B片 & cards flip, structural audio/window grounding, 401/parse401/[]/HTTPError500, tier1 denominator."""
        # 1. Grounding matrix (ZH & EN traps)
        traps_2s = [
            "第3秒换景", "第三秒出现", "三秒钟后换景", "两秒半时切走", "2.04秒转场",
            "at 3 seconds", "at the third second", "at the 3rd second", "after two seconds",
            "at 00:03", "at 3000ms", "at 3s", "2.5s处",
        ]
        for txt in traps_2s:
            ok, reason = mm_engine._verify_pk_free_text(txt, window_sec=2.0, audio_policy="both")
            self.assertFalse(ok, (txt, reason))
        traps_audio = [
            "B 片传来爆炸声", "B 片鼓声震天", "B 片钢琴前奏", "B 片传来犬吠",
            "B 片传来尖锐的汽笛声", "B has a buzzing soundtrack", "a siren blares",
            "字幕写着“半价”但背景音乐太吵", "字幕写着“这里隐藏了超长背景音乐鼓声震天”",
        ]
        for txt in traps_audio:
            ok, reason = mm_engine._verify_pk_free_text(txt, window_sec=5.0, audio_policy="none")
            self.assertFalse(ok, (txt, reason))
        # Short literal quoted caption & valid visual-only text MUST still pass
        for ok_txt in ("字幕写着“原声大碟”", "画面文字写着「这口音很地道」", "前 2 秒主体动作清晰，亮背景突出人物表情。"):
            ok_vis, _ = mm_engine._verify_pk_free_text(ok_txt, window_sec=2.0, audio_policy="none")
            self.assertTrue(ok_vis, ok_txt)

        # 2. _swap_pk_payload flips both 'A片'/'B片' and side_by_side_cards text + /personal/pk/swapped sanitizes stored dirty payload
        with tempfile.TemporaryDirectory() as td:
            root_td = pathlib.Path(td)
            h = _LocalRoomHarness(root_td)
            d = h.data_dir
            try:
                sa, sb = self._stage_pair(h, self.clip_a, self.clip_silent, include_5s=False)
                op_a, op_b = sa["opening_sha16"], sb["opening_sha16"]
                ta = loop_memory.record_prepublish(d, opening_sha16=op_a, tier="tier3_flagship", predicted_pct=25.0, account_scope="default", track="talk", model_id="gemini-4-neon", provenance="server_sealed")["record"]["ticket_id"]
                tb = loop_memory.record_prepublish(d, opening_sha16=op_b, tier="tier3_flagship", predicted_pct=30.0, account_scope="default", track="talk", model_id="gemini-4-neon", provenance="server_sealed")["record"]["ticket_id"]
                dirty_pay = {
                    "opening_a": op_a, "opening_b": op_b,
                    "source_has_audio_a": True, "source_has_audio_b": False,
                    "raw_p_a_when_first": 0.8, "raw_p_b_when_first": 0.17,
                    "winner": "A", "verdict": "decided", "p_a_better": 0.815, "p_ab": 0.8, "p_ba_for_a": 0.83, "min_margin": 0.03,
                    "diff_reason_ab": "第3秒换景",
                    "diff_reason_ba": "A片近景更稳，B片远景模糊。",
                    "side_by_side_cards": {
                        "A": {"seen_0_2s": "A 片特写清晰"},
                        "B": {"seen_0_2s": "B 片传来爆炸声", "heard_0_2s": "轰鸣"},
                    },
                }
                loop_memory.record_pk_evidence(
                    d, account_scope="default", track="talk", model_id="gemini-4-neon",
                    protocol_version=mm_engine.PK_PROTOCOL_VERSION, bank_sha=None, rules_digest="none",
                    opening_a=op_a, opening_b=op_b, verdict_payload=dirty_pay,
                )
                # /personal/pk/swapped in reversed order (tb, ta) MUST flip 'A片'/'A 片特写' -> 'B片'/'B 片特写' AND strip audio/window hallucinations!
                st_sw, r_sw = h.post("/personal/pk/swapped", {"account_scope": "default", "ticket_a": tb, "ticket_b": ta})
                self.assertEqual(st_sw, 200, r_sw)
                self.assertEqual(r_sw.get("diff_reason_ba"), "")
                self.assertIn("B片近景更稳", r_sw.get("diff_reason_ab", ""))
                self.assertEqual(r_sw["side_by_side_cards"]["B"]["seen_0_2s"], "B 片特写清晰")
                self.assertEqual(r_sw["side_by_side_cards"]["A"]["seen_0_2s"], "")
                self.assertEqual(r_sw["side_by_side_cards"]["A"]["feedback_status"], "missing")

                # 3. Error taxonomy: 401 message NOT clobbered by '/' guard; '[]' and ' '*400+'!' -> parse_error; HTTPError(500) -> provider_error
                import io, urllib.error
                for tag, fn, exp_http, exp_st in [
                    ("401", lambda: (_ for _ in ()).throw(urllib.error.HTTPError("http://127.0.0.1/", 401, "S_TOK", {}, io.BytesIO(b"S_TOK"))), 502, "auth_error"),
                    ("500", lambda: (_ for _ in ()).throw(urllib.error.HTTPError("http://127.0.0.1/", 500, "S_TOK", {}, io.BytesIO(b"S_TOK"))), 502, "provider_error"),
                    ("parse401", lambda: io.BytesIO(b" " * 400 + b"!"), 502, "parse_error"),
                    ("array", lambda: io.BytesIO(b"[]"), 502, "parse_error"),
                ]:
                    d_err = root_td / f"err_{tag}"; d_err.mkdir()
                    h_err = _LocalRoomHarness(d_err)
                    try:
                        s_a, s_b = self._stage_pair(h_err, self.clip_a, self.clip_b, include_5s=False)
                        _, pv_e = h_err.post("/personal/pk/compare", {"stage_a": s_a["stage_id"], "stage_b": s_b["stage_id"], "account_scope": "default", "track": "talk"})
                        orig_urlopen = urllib.request.urlopen
                        def _route(req, *a, **kw):
                            if "generativelanguage.googleapis.com" in getattr(req, "full_url", ""):
                                return fn()
                            return orig_urlopen(req, *a, **kw)
                        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "S_TOK"}, clear=False), \
                             mock.patch.object(urllib.request, "urlopen", side_effect=_route):
                            st_e, r_e = h_err.post("/personal/pk/compare", {"stage_a": s_a["stage_id"], "stage_b": s_b["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": pv_e["preview_token"]})
                        self.assertEqual(st_e, exp_http, (tag, r_e))
                        self.assertEqual(r_e.get("call_status"), exp_st, (tag, r_e))
                        self.assertNotIn("S_TOK", json.dumps(r_e, ensure_ascii=False))
                        if tag == "401":
                            self.assertIn("鉴权", r_e.get("error", ""), "401 message must not be clobbered by '/' guard")
                    finally:
                        h_err.close()

                # 4. Dashboard denominator separates tier1_local_history_mean & unknown_legacy_tier1 from content_comparable_count
                d_dash = root_td / "dash"; d_dash.mkdir()
                ts = time.time() - 30 * 3600
                for idx, (tier_k, snap, act) in enumerate([
                    ("tier1_local", {"mode": "tier1_cold_start_constant35", "ready": False}, 25.0),
                    ("tier1_local", {"mode": "tier1_local_history_mean", "ready": True, "content_adjustment_enabled": False}, 32.0),
                    ("tier1_local", {}, 15.0),
                    ("tier2_multimodal", {"mode": "content_adjusted", "ready": True, "content_adjustment_enabled": True}, 30.0),
                ]):
                    rec_d = loop_memory.record_prepublish(
                        d_dash, opening_sha16=f"{idx+1}" * 16, tier=tier_k, predicted_pct=35.0,
                        account_scope="default", track="talk", model_id="m1", prediction_snapshot=snap,
                        provenance="server_sealed", now_epoch=ts,
                    )["record"]
                    loop_memory.settle_actual(
                        d_dash, opening_sha16=f"{idx+1}" * 16, actual_pct=act, ticket_id=rec_d["ticket_id"],
                        account_scope="default", published_at_epoch=ts + 10, observed_at_epoch=ts + 88000, now_epoch=ts + 89000,
                    )
                cps = loop_memory.get_loop_dashboard(d_dash, account_scope="default", track="talk")["content_prediction_summary"]
                self.assertEqual(cps["total_official_settled"], 4)
                self.assertEqual(cps["cold_start_fixed_baseline_count"], 1)
                self.assertEqual(cps["local_history_mean_count"], 1)
                self.assertEqual(cps["unknown_legacy_tier1_count"], 1)
                self.assertEqual(cps["content_comparable_count"], 1)
                self.assertAlmostEqual(cps["content_comparable_mae"], 5.0, places=2)
            finally:
                h.close()

    def test_rc3_p1_room_html_xray_sanitizer_cleans_real_jev_xray_strings(self):
        """P1: room.html cleanXrayText MUST sanitize all real jev_xray demo + red-tier dual_brain strings cleanly."""
        from personal import jev_xray
        html = (pathlib.Path(__file__).resolve().parents[1] / "room.html").read_text(encoding="utf-8")
        m = re.search(r"const cleanXrayText=s=>[\s\S]*?;", html)
        self.assertIsNotNone(m, "cleanXrayText helper missing in room.html")
        demo = jev_xray.build_demo_xray_sample()
        red = jev_xray.combine_dual_brain_gate(
            xray_result={"curve": [{"t_sec": 2.0, "stay_intent_100": 30.0}], "drop_valleys": [{"t_sec": 2.0, "stay_intent_100": 30.0}]},
        )
        samples = [
            demo.get("label", ""),
            demo.get("disclaimer", ""),
            demo.get("dual_brain", {}).get("verdict_headline", ""),
            *demo.get("dual_brain", {}).get("fast_brain", {}).get("reasons", []),
            *demo.get("dual_brain", {}).get("priority_actions", []),
            red.get("verdict_headline", ""),
            *red.get("fast_brain", {}).get("reasons", []),
            *red.get("priority_actions", []),
        ]
        js_code = (
            m.group(0)
            + "\nconst samples = " + json.dumps(samples, ensure_ascii=False) + ";"
            + "\nconst fast = " + json.dumps(demo.get("dual_brain", {}).get("fast_brain", {}).get("reasons", []), ensure_ascii=False) + ";"
            + "\nconst fastLines = fast.map(l => '逐秒节奏：' + cleanXrayText(l).replace(/^逐秒节奏(?:[：:\\s]+)?/, ''));"
            + "\nconsole.log(JSON.stringify(samples.map(s => cleanXrayText(s)).concat(fastLines)));"
        )
        out = subprocess.check_output(["node", "-e", js_code], text=True, encoding="utf-8")
        cleaned = json.loads(out)
        joined = "\n".join(cleaned)
        for banned in ("掉崖", "掉人谷底", "断崖掉人", "精准定位", "停看概率", "快脑", "慢脑", "逐秒节奏：逐秒节奏"):
            self.assertNotIn(banned, joined, f"Banned X-Ray string leaked after cleanXrayText: {banned!r} in {cleaned}")

    def test_rc4_p1_zero_exc_leak_monotonic_cross_track_nested_flip_and_ms_en_window(self):
        """RC4 P1-01..P1-04: pre-send SQLite zero secret leak, displayed monotonicity across tracks/timeouts, single-pass nested A/B flip, 3000ms处/three seconds/six seconds."""
        # P1-04: CJK-attached ms and English cardinal seconds beyond 2s & 5s
        for txt in ("画面在3000ms处出现红车。", "At three seconds a red car appears.", "four seconds later"):
            ok, _ = mm_engine._verify_pk_free_text(txt, window_sec=2.0, audio_policy="both")
            self.assertFalse(ok, txt)
        for txt in ("画面在6000ms处出现红车。", "At six seconds a red car appears.", "seven seconds later"):
            ok, _ = mm_engine._verify_pk_free_text(txt, window_sec=5.0, audio_policy="both")
            self.assertFalse(ok, txt)
        self.assertTrue(mm_engine._verify_pk_free_text("画面在1800ms处出现主体。", window_sec=2.0, audio_policy="both")[0])
        self.assertTrue(mm_engine._verify_pk_free_text("At two seconds the cup lands.", window_sec=2.0, audio_policy="both")[0])

        # P1-03: single-pass flip of '开头A片' + recursive flip of nested action_plan_3layer
        swapped = loop_memory._swap_pk_payload(
            {
                "opening_a": "a" * 16, "opening_b": "b" * 16, "winner": "A", "verdict": "decided",
                "diff_reason_ab": "开头A片主体大，开头B片主体小。",
                "diff_reason_ba": "A片近景，B片远景。",
                "side_by_side_cards": {
                    "A": {"seen_0_2s": "开头A片特写", "action_plan_3layer": {"edit_first": "先剪A片，保留B片", "present": True}},
                    "B": {"seen_0_2s": "开头B片全景"},
                },
            },
            oa="b" * 16, ob="a" * 16,
        )
        self.assertEqual(swapped["diff_reason_ba"], "开头B片主体大，开头A片主体小。")
        self.assertEqual(swapped["diff_reason_ab"], "B片近景，A片远景。")
        self.assertEqual(swapped["side_by_side_cards"]["B"]["seen_0_2s"], "开头B片特写")
        self.assertEqual(swapped["side_by_side_cards"]["B"]["action_plan_3layer"]["edit_first"], "先剪B片，保留A片")

        with tempfile.TemporaryDirectory() as td:
            h = _LocalRoomHarness(pathlib.Path(td))
            try:
                sa, sb = self._stage_pair(h, self.clip_a, self.clip_b, include_5s=True)
                # P1-01: Pre-send sqlite3.OperationalError('AUDIT_FAKE_SECRET') MUST NEVER leak into 503 JSON on 2s OR 5s!
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline", "ARK_API_KEY": "offline"}, clear=False):
                    _, pv2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    _, pv5 = h.post("/personal/pk/compare-5s", {"dry_run": True, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "provider": "openai_compat"})
                    with mock.patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError("AUDIT_FAKE_SECRET")):
                        st2_pre, r2_pre = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": pv2["preview_token"]})
                        st5_pre, r5_pre = h.post("/personal/pk/compare-5s", {"dry_run": False, "stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "provider": "openai_compat", "preview_token": pv5["preview_token"], "consent": "pk-5s-once"})
                self.assertEqual(st2_pre, 503, r2_pre)
                self.assertEqual(st5_pre, 503, r5_pre)
                self.assertNotIn("AUDIT_FAKE_SECRET", json.dumps(r2_pre, ensure_ascii=False))
                self.assertNotIn("AUDIT_FAKE_SECRET", json.dumps(r5_pre, ensure_ascii=False))

                # P1-02: displayed on track='talk' -> switch track='lifestyle' succeeds 200 (NOT 503!) & keeps displayed + token;
                # then track='newtrack' times out -> MUST NOT downgrade displayed to technical_failed -> replaying 'talk' keeps token & ack 200!
                calls = [0]
                fail_mode = [False]
                def _stub(*a, **kw):
                    calls[0] += 1
                    if fail_mode[0]:
                        raise TimeoutError("sim_timeout")
                    return _fake_gemini_pk_resp(0.8 if calls[0] % 2 == 1 else 0.2)
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "offline"}, clear=False), \
                     mock.patch.object(mm_engine, "_http_post_json", side_effect=_stub):
                    # 1) track='talk' -> returned -> ack displayed
                    _, p1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    s1, r1 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": p1["preview_token"], "human_prior": "A"})
                    self.assertEqual(s1, 200, r1)
                    tok1 = r1["prior_display_token"]
                    self.assertEqual(h.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa["payload_sha"], "payload_sha_b": sb["payload_sha"], "display_token": tok1})[0], 200)
                    # 2) track='lifestyle' -> MUST succeed 200 with exposure_state='displayed' & valid token!
                    _, p2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "lifestyle"})
                    s2, r2 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "lifestyle", "consent": "pk-two-clips", "preview_token": p2["preview_token"]})
                    self.assertEqual(s2, 200, r2)
                    self.assertEqual(r2["human_prior_summary"]["exposure_state"], "displayed")
                    self.assertEqual(r2["prior_display_token"], tok1)
                    self.assertEqual(h.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa["payload_sha"], "payload_sha_b": sb["payload_sha"], "display_token": r2["prior_display_token"]})[0], 200)
                    # 3) track='newtrack' timeout -> MUST NOT downgrade 'displayed' to 'technical_failed'!
                    fail_mode[0] = True
                    _, p3 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "newtrack"})
                    s3, r3 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "newtrack", "consent": "pk-two-clips", "preview_token": p3["preview_token"]})
                    self.assertEqual(s3, 504, r3)
                    self.assertEqual(r3["human_prior_summary"]["exposure_state"], "displayed")
                    # 4) Replay 'talk' cache -> 200, displayed, token preserved, ack 200!
                    fail_mode[0] = False
                    _, p4 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk"})
                    s4, r4 = h.post("/personal/pk/compare", {"stage_a": sa["stage_id"], "stage_b": sb["stage_id"], "account_scope": "default", "track": "talk", "consent": "pk-two-clips", "preview_token": p4["preview_token"]})
                    self.assertEqual(s4, 200, r4)
                    self.assertEqual(r4["human_prior_summary"]["exposure_state"], "displayed")
                    self.assertEqual(r4["prior_display_token"], tok1)
                    self.assertEqual(h.post("/personal/pk/prior-displayed", {"account_scope": "default", "payload_sha_a": sa["payload_sha"], "payload_sha_b": sb["payload_sha"], "display_token": r4["prior_display_token"]})[0], 200)
            finally:
                h.close()

    def test_rc5_general_en_cn_window_parser_and_storage_monotonicity(self):
        """RC5: General EN/CN numeral+ms window parser (eleven/five point five/milliseconds/6,000ms处) and direct storage monotonicity against 'requested' downgrade."""
        for txt in (
            "At eleven seconds a red car appears.",
            "At twenty-five seconds it twists.",
            "At 3000 milliseconds a red car appears.",
            "At 3,000ms a red car appears.",
            "At two point five seconds it cuts.",
            "At two and a half seconds the door opens.",
            "三千毫秒处切镜",
            "两千零五十毫秒处出现红车。",
            "五千零五十毫秒处出现红车。",
            "三千零一百毫秒处出现红车。",
            "第六点一秒出现红车。",
            "At 4.9 seconds a red car appears.",
            "At 2 and a half seconds a red car appears.",
            "At 5 and a half seconds a blue car appears.",
            "At 6 thousand milliseconds a car appears.",
            "At five and a half seconds a car appears.",
            "At 2 seconds and a half, a red car appears.",
            "2秒钟后红车出现",
            "两秒钟后红车出现",
            "二点五秒后红车出现",
        ):
            self.assertFalse(mm_engine._verify_pk_free_text(txt, window_sec=2.0, audio_policy="both")[0], txt)
        for txt in (
            "At 6000 milliseconds the reveal hits.",
            "6,000ms处出现反转",
            "At five point five seconds a red car appears.",
            "At eleven seconds the payoff arrives.",
            "At six thousand milliseconds it stops.",
            "六千毫秒后换场景",
            "五千零五十毫秒处出现红车。",
            "六千零一百毫秒处出现红车。",
            "第六点一秒出现红车。",
            "At 5 and a half seconds a blue car appears.",
            "At 6 thousand milliseconds a car appears.",
            "At five and a half seconds a car appears.",
            "At five seconds and a half",
            "At 5 seconds and a half, a blue car appears.",
            "5秒钟后蓝车出现",
            "五秒钟后蓝车出现",
        ):
            self.assertFalse(mm_engine._verify_pk_free_text(txt, window_sec=5.0, audio_policy="both")[0], txt)
        for ok_txt in (
            "At 1,800 milliseconds the hand lifts.",
            "At 1.5 seconds a red car appears.",
            "At 1.80 seconds a red car appears.",
            "At 1-1.5 seconds a car appears.",
            "At 1.5 and 1.8 seconds the light flashes.",
            "At two seconds the cup lands.",
            "At one point five seconds the title pops.",
            "一千五百毫秒处主体清晰",
            "第一点五秒主体清晰",
            "一点二秒后蓝车出现",
            "1.5秒后红车出现",
            "1.2秒后蓝车出现",
        ):
            self.assertTrue(mm_engine._verify_pk_free_text(ok_txt, window_sec=2.0, audio_policy="both")[0], ok_txt)
        for ok_txt5 in (
            "At 4,800 milliseconds the smile lands.",
            "At 1.5 seconds a red car appears.",
            "At 1.80 seconds a red car appears.",
            "At 4.9 seconds a red car appears.",
            "At 3-4 seconds a door opens.",
            "At 3 and 4 seconds the light flashes.",
            "At five seconds the reveal completes.",
            "At four point five seconds the sign shows.",
            "两千零五十毫秒处出现红车。",
            "三千零一百毫秒处出现红车。",
            "At 2 and a half seconds a red car appears.",
            "At 2 seconds and a half, a red car appears.",
            "2秒钟后红车出现",
            "两秒钟后红车出现",
            "二点五秒后红车出现",
            "一点二秒后蓝车出现",
            "1.5秒后红车出现",
            "1.2秒后蓝车出现",
        ):
            self.assertTrue(mm_engine._verify_pk_free_text(ok_txt5, window_sec=5.0, audio_policy="both")[0], ok_txt5)

        # Direct storage call with state='requested' MUST NEVER downgrade 'displayed' or 'returned'!
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            sa, sb = "a" * 64, "b" * 64
            pk_prior.acquire_or_verify_2s_prior(d, account_scope="default", full_sha_a=sa, full_sha_b=sb, op16_a=sa[:16], op16_b=sb[:16], human_prior_raw="A", preview_token="t1")
            pk_prior.update_2s_exposure_state(d, account_scope="default", full_sha_a=sa, full_sha_b=sb, state="returned", return_ack_token="tok_mono")
            ack_ok = pk_prior.update_2s_exposure_state(d, account_scope="default", full_sha_a=sa, full_sha_b=sb, state="displayed", require_ack_token="tok_mono")
            self.assertTrue(ack_ok["ok"])
            res_req = pk_prior.update_2s_exposure_state(d, account_scope="default", full_sha_a=sa, full_sha_b=sb, state="requested")
            self.assertTrue(res_req["ok"])
            self.assertEqual(res_req["exposure_state"], "displayed")
            self.assertEqual(res_req["reason"], "preserved_displayed")
            st = pk_prior.get_2s_prior_state(d, account_scope="default", full_sha_a=sa, full_sha_b=sb)
            self.assertEqual(st["exposure_state"], "displayed")
            self.assertEqual(st["return_ack_token"], "tok_mono")
            ack_again = pk_prior.update_2s_exposure_state(d, account_scope="default", full_sha_a=sa, full_sha_b=sb, state="displayed", require_ack_token="tok_mono")
            self.assertTrue(ack_again["ok"] and ack_again["already_displayed"])

    def test_rc9_boundary_after_and_compound_ms_parser(self):
        """RC9: 4-digit ungrouped ms, mixed scale+digit merge, multi-scale separation, and structural boundary+after equivalence."""
        reject_2s = (
            "At two thousand and 50 milliseconds a red car appears.",
            "At 2 thousand and 50 milliseconds the light flashes.",
            "At 2050 and 1500 milliseconds a red car appears.",
            "At two thousand and 500 milliseconds the door opens.",
            "At 2500 and 1000 milliseconds the door opens.",
            "At 2,500 and 1,000 milliseconds the door opens.",
            "At 1 and 2 seconds and a half the light flashes.",
            "At 2500 to 1000 milliseconds the door opens.",
            "At twenty-five hundred milliseconds the door opens.",
            "At two-and-a-half seconds the door opens.",
            "After 2.0 seconds a red car appears.",
            "After two point zero seconds a red car appears.",
            "After 2000ms a red car appears.",
            "2.0 seconds later a red car appears.",
            "二秒钟后红车出现",
            "2.0秒钟后红车出现",
            "2000ms后红车出现",
            "两千毫秒后红车出现",
            "2.0秒半红车出现",
            "00:02后红车出现",
            "At 2 seconds and 50 milliseconds a red car appears.",
            "At two seconds and fifty milliseconds a red car appears.",
            "2秒500毫秒处红车出现",
            "两秒零五十毫秒处红车出现",
            "At 2001 milliseconds a red car appears.",
            "After one second and one thousand milliseconds the door opens.",
            "After 1 second and 1000 milliseconds a bird appears.",
            "After 1.5 seconds and 500 milliseconds the light changes.",
            "After one and a half seconds and five hundred milliseconds the light changes.",
            "At 2s1ms a cyclist appears.",
            "At 2s+1ms a cyclist appears.",
            "At 2sec1ms a cyclist appears.",
            "At 5s1ms a cyclist appears.",
            "At 5s+1ms a cyclist appears.",
            "After 1.5s+500ms the light changes.",
            "After 00:01 and 1000ms the door opens.",
            "在1秒＋1001毫秒处车轮转动。",
            "在2秒＋1毫秒处车轮转动。",
            "在1秒加1001毫秒处车轮转动。",
            "在2秒加1毫秒处车轮转动。",
            "在2秒加上1毫秒处车轮转动。",
            "在2秒又1毫秒处车轮转动。",
            "At 2s＋1ms a cyclist appears.",
            "在1秒加1000毫秒后车轮转动。",
        )
        for txt in reject_2s:
            self.assertFalse(mm_engine._verify_pk_free_text(txt, window_sec=2.0, audio_policy="both")[0], txt)

        reject_5s = (
            "At five thousand and 50 milliseconds a blue car appears.",
            "At 5 thousand and 50 milliseconds the light flashes.",
            "At 5050 and 4500 milliseconds a blue car appears.",
            "At five thousand and 500 milliseconds the door opens.",
            "At 5500 and 3000 milliseconds the door opens.",
            "At 5,500 and 3,000 milliseconds the door opens.",
            "At 4 and 5 seconds and a half the light flashes.",
            "5.0秒钟后蓝车出现",
            "五点零秒钟后蓝车出现",
            "5000ms后蓝车出现",
            "五千毫秒后蓝车出现",
            "After 5.0 seconds a blue car appears.",
            "5.0 seconds later a blue car appears.",
            "At 5 seconds and 50 milliseconds a blue car appears.",
            "5秒500毫秒处蓝车出现",
            "五秒零五十毫秒处蓝车出现",
            "At 5001 milliseconds a blue car appears.",
            "After four seconds and one thousand milliseconds the door opens.",
            "After 4 seconds and 1000 milliseconds a bird appears.",
            "After 4.5 seconds and 500 milliseconds the light changes.",
            "After four and a half seconds and five hundred milliseconds the light changes.",
            "At 5s1ms a cyclist appears.",
            "At 5s+1ms a cyclist appears.",
            "At 5sec1ms a cyclist appears.",
            "在4秒＋1001毫秒处车轮转动。",
            "在5秒＋1毫秒处车轮转动。",
            "在4秒加1001毫秒处车轮转动。",
            "在5秒加1毫秒处车轮转动。",
            "At 5s＋1ms a cyclist appears.",
        )
        for txt in reject_5s:
            self.assertFalse(mm_engine._verify_pk_free_text(txt, window_sec=5.0, audio_policy="both")[0], txt)

        keep_2s = (
            "1.2秒钟后红车出现",
            "1.5秒钟后蓝车出现",
            "前2秒后景干净",
            "前2秒半屏字幕清晰",
            "1秒半主体出现",
            "At one thousand and 500 milliseconds the door opens.",
            "At one thousand and two thousand milliseconds the light flashes.",
            "At two thousand and 1500 milliseconds the light flashes.",
            "At 1500 and 2000 milliseconds the light flashes.",
            "At fifteen hundred milliseconds the hand lifts.",
            "At 1 to 1.5 seconds the light flashes.",
            "At 2.0 seconds the cup lands.",
            "After 1.5 seconds the cup lands.",
            "1.5 seconds later the cup lands.",
            "At 1 second and 500 milliseconds the cup lands.",
            "1秒500毫秒处主体清晰",
            "A片2秒，B片500毫秒",
            "After 1.5 seconds and 499 milliseconds the light changes.",
            "At 1.5 seconds and 500 milliseconds the light changes.",
            "At 1s500ms the light changes.",
            "At 1s+500ms the light changes.",
            "At 2s0ms the light changes.",
            "在1秒＋999毫秒处车轮转动。",
            "在1秒＋1000毫秒处车轮转动。",
            "在1秒加999毫秒处车轮转动。",
            "在1秒加1000毫秒处车轮转动。",
        )
        for txt in keep_2s:
            self.assertTrue(mm_engine._verify_pk_free_text(txt, window_sec=2.0, audio_policy="both")[0], txt)

        keep_5s = (
            "At two thousand and 50 milliseconds a red car appears.",
            "At 2 thousand and 50 milliseconds the light flashes.",
            "At 2050 and 1500 milliseconds a red car appears.",
            "At two thousand and 500 milliseconds the door opens.",
            "At 2500 and 1000 milliseconds the door opens.",
            "二秒钟后红车出现",
            "2.0秒钟后红车出现",
            "1.2秒钟后红车出现",
            "1.5秒钟后蓝车出现",
            "At 5.0 seconds the smile lands.",
            "在1秒＋1001毫秒处车轮转动。",
            "在2秒＋1毫秒处车轮转动。",
            "在1秒加1001毫秒处车轮转动。",
            "在2秒加1毫秒处车轮转动。",
            "在4秒＋1000毫秒处车轮转动。",
            "在4秒加1000毫秒处车轮转动。",
        )
        for txt in keep_5s:
            self.assertTrue(mm_engine._verify_pk_free_text(txt, window_sec=5.0, audio_policy="both")[0], txt)
        # Verify read-time sanitization strips persisted dirty cache entries for wide-plus / Chinese '加'
        dirty_cache = {
            "opening_a": "a" * 16, "opening_b": "b" * 16,
            "source_has_audio_a": True, "source_has_audio_b": True,
            "diff_reason_ab": "在2秒＋1毫秒处车轮转动。",
            "diff_reason_ba": "在2秒加1毫秒处车轮转动。",
            "side_by_side_cards": {"A": {"seen_0_2s": "在1秒＋1001毫秒处车轮转动。"}, "B": {"seen_0_2s": "在1秒加1000毫秒处车轮转动。"}},
        }
        cleaned = mm_engine.sanitize_pk_payload_read(dirty_cache, window_sec=2.0)
        self.assertEqual(cleaned["diff_reason_ab"], "")
        self.assertEqual(cleaned["diff_reason_ba"], "")
        self.assertEqual(cleaned["side_by_side_cards"]["A"]["seen_0_2s"], "")
        self.assertEqual(cleaned["side_by_side_cards"]["B"]["seen_0_2s"], "在1秒加1000毫秒处车轮转动。")


if __name__ == "__main__":
    unittest.main()
