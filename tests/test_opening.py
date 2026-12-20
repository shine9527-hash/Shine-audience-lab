import datetime as dt
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

KIT=Path(__file__).resolve().parents[1]
SRC=KIT/"skills/opening-2s/scripts"
sys.path.insert(0,str(SRC))
from media import inspect_opening
import opening as o

class Media(unittest.TestCase):
    def test_delayed_audio(self):
        a,b=[inspect_opening(KIT/f"examples/{k}.mkv") for k in "AB"]
        self.assertNotEqual(a["source"],b["source"])
        self.assertEqual(a["opening"],b["opening"])
        self.assertEqual(a["x"],b["x"])

    def test_cold_cli(self):
        with tempfile.TemporaryDirectory() as d:
            db=Path(d)/"test.sqlite"
            cmd=[sys.executable,"-B","-X","utf8",str(SRC/"opening.py"),"--db",str(db),"predict"]
            def call(name):
                return json.loads(subprocess.check_output(cmd+[str(KIT/"examples"/name),"--preview"]))
            a=call("two.mp4")
            b=call("demo.mp4")
            self.assertNotEqual(a["jump_2s_pct"],b["jump_2s_pct"])
            self.assertEqual(a["prior_n"],0)
            self.assertTrue(db.exists())  # RC3: real cold preview freezes even an empty guess
            self.assertTrue(a['preview_token'])

    def test_short(self):
        with tempfile.TemporaryDirectory() as d:
            file=Path(d)/"short.mkv"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",
                            "color=red:s=96x96:d=1.96:r=25","-c:v","ffv1",str(file)],check=True)
            with self.assertRaises(ValueError):
                inspect_opening(file)

class Ledger(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.file=KIT/"examples/two.mp4"
        cls.evidence=inspect_opening(cls.file)

    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT,payload TEXT)")
        self.pub=o.timestamp("2026-01-01T12:00:00+08:00")
        self.now=self.pub+dt.timedelta(days=2)
        self.first=o.predict(self.db,"one",self.evidence,self.pub-dt.timedelta(minutes=1))
        self.args=SimpleNamespace(series="one",video=self.file,card=self.first["card"],post="123456",
            jump=27,confirm_native_organic=True,published=self.pub.isoformat(),
            captured=(self.pub+dt.timedelta(hours=24)).isoformat())

    def record(self):
        return o.settle(self.db,self.args,self.now)

    def test_day_one(self):
        self.assertFalse(self.record()["formal_benchmark_eligible"])
        with self.assertRaises(ValueError):
            self.record()
        d=o.predict(self.db,"one",dict(self.evidence,opening="next",source="next"),self.now)
        self.assertEqual(d["prior_n"],1)
        self.assertNotEqual(d["candidate_pct"],d["fixed_pct"])
        self.assertEqual(d["source"],"raw")
        self.assertEqual(d["history_median_pct"],27)
        self.assertEqual(o.status(self.db,"two",self.now)["settled_current"],0)
        self.assertEqual(o.history(self.db)[0][self.first["card"]]["primary"],self.first["jump_2s_pct"])
        self.args.card=d["card"]
        with self.assertRaisesRegex(ValueError,"同帖"):
            self.record()

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            o.predict(self.db,"one",dict(self.evidence,source="new"),self.now)

    def test_bound_source(self):
        self.args.video=KIT/"examples/demo.mp4"
        with self.assertRaises(ValueError):
            self.record()

    def test_time_and_values(self):
        for k,v in [("captured",(self.pub+dt.timedelta(hours=25)).isoformat()),
                    ("captured",(self.pub+dt.timedelta(seconds=86399)).isoformat()),
                    ("published","2022-01-01T01:01"),("published","2020-01-01T12:00:00Z"),
                    ("confirm_native_organic",False),("jump",float("nan")),("jump",101),("jump",-1)]:
            with self.subTest(k=k,v=v):
                old=getattr(self.args,k)
                setattr(self.args,k,v)
                with self.assertRaises(ValueError):
                    self.record()
                setattr(self.args,k,old)

    def test_corruption(self):
        self.db.execute("UPDATE log SET payload='{}'")
        with self.assertRaises(ValueError):
            self.record()

    def test_adopt_and_revert(self):
        row=({"raw":40,"candidate":30,"median":36,"primary":40},31)
        self.assertEqual(o.choose([row]*4),"raw")
        self.assertEqual(o.choose([row]*5),"candidate")
        self.assertEqual(o.choose([row]*5+[(row[0],40)]*5),"raw")


class V04RC1Features(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.file_a = KIT / "examples/two.mp4"
        cls.file_b = KIT / "examples/demo.mp4"
        cls.ev_a = inspect_opening(cls.file_a)
        cls.ev_b = inspect_opening(cls.file_b)

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
        self.pub = o.timestamp("2026-02-01T12:00:00+08:00")
        self.now = self.pub + dt.timedelta(days=2)

    def test_human_guess_duel_and_share_card_zero_pii(self):
        # Creator guesses 26.0, tool estimates ~33.6, actual is 27.0 -> human wins!
        c1 = o.predict(self.db, "my_secret_account_99", self.ev_a, self.pub - dt.timedelta(minutes=5), human_guess=26.0)
        self.assertEqual(c1["human_guess_pct"], 26.0)
        args = SimpleNamespace(
            series="my_secret_account_99",
            video=self.file_a,
            card=c1["card"],
            post="9876543210",
            jump=27.0,
            confirm_native_organic=True,
            published=self.pub.isoformat(),
            captured=(self.pub + dt.timedelta(hours=24.2)).isoformat(),
        )
        res = o.settle(self.db, args, self.now)
        self.assertEqual(res["duel_winner"], "human")
        self.assertEqual(res["human_error_pp"], 1.0)

        st = o.status(self.db, "my_secret_account_99", self.now)
        self.assertEqual(st["duel_summary"]["duel_n"], 1)
        self.assertEqual(st["duel_summary"]["human_wins"], 1)

        share = o.build_share_card(self.db, "my_secret_account_99", c1["card"])
        share_dump = json.dumps(share, ensure_ascii=False)
        for forbidden in ("my_secret_account_99", "9876543210", "two.mp4", c1["card"], self.ev_a["source"]):
            self.assertNotIn(forbidden, share_dump)
        self.assertEqual(share["duel_winner"], "human")
        self.assertEqual(share["human_guess_pct"], 26.0)
        self.assertEqual(share["actual_2s_pct"], 27.0)

    def test_revoke_and_supersede_workflow(self):
        c1 = o.predict(self.db, "rev", self.ev_a, self.pub - dt.timedelta(minutes=10))
        # Direct duplicate blocked before revoke
        with self.assertRaises(ValueError):
            o.predict(self.db, "rev", self.ev_a, self.pub - dt.timedelta(minutes=9))

        # Revoke c1 -> audit preserved, settle blocked, re-lock unblocked
        rv = o.revoke(self.db, "rev", c1["card"], "unpublished", self.pub - dt.timedelta(minutes=8))
        self.assertEqual(rv["reason"], "unpublished")
        with self.assertRaises(ValueError):
            o.settle(self.db, SimpleNamespace(
                series="rev", video=self.file_a, card=c1["card"], post="1234567",
                jump=30.0, confirm_native_organic=True, published=self.pub.isoformat(),
                captured=(self.pub + dt.timedelta(hours=24.1)).isoformat(),
            ), self.now)
        c2 = o.predict(self.db, "rev", self.ev_a, self.pub - dt.timedelta(minutes=7))
        self.assertNotEqual(c1["card"], c2["card"])

        # Atomic supersede c2 with c3 (same or revised cut)
        c3 = o.predict(self.db, "rev", self.ev_b, self.pub - dt.timedelta(minutes=6), supersede=c2["card"])
        self.assertEqual(c3["supersedes"], c2["card"])
        st = o.status(self.db, "rev", self.now)
        self.assertEqual(len(st["pending_all_versions"]), 1)
        self.assertEqual(st["pending_all_versions"][0]["card"], c3["card"])
        self.assertEqual(len(st["revoked_cards"]), 2)

        # Once settled, card cannot be revoked or superseded
        o.settle(self.db, SimpleNamespace(
            series="rev", video=self.file_b, card=c3["card"], post="2234567",
            jump=31.0, confirm_native_organic=True, published=self.pub.isoformat(),
            captured=(self.pub + dt.timedelta(hours=24.1)).isoformat(),
        ), self.now)
        with self.assertRaises(ValueError):
            o.revoke(self.db, "rev", c3["card"], "discarded", self.now)
        with self.assertRaises(ValueError):
            o.predict(self.db, "rev", dict(self.ev_b, source="s9", opening="o9"), self.now, supersede=c3["card"])

    def test_private_hypothesis_zero_leak_counterexamples(self):
        # Hostile payload with unique marker, quotes, newlines, Excel formula, and HTML/XSS
        marker = "HYP_UNIQUE_SECRET_77419"
        hostile = f"{marker}\n\"double\" 'single'\r\n=CMD|' /C calc'!A0\n<script>alert('xss')</script><img src=x onerror=alert(1)>"

        c1 = o.predict(self.db, "priv", self.ev_a, self.pub - dt.timedelta(minutes=5), human_guess=30.0)
        saved = o.set_private_hypothesis(self.db, "priv", c1["card"], hostile, self.pub - dt.timedelta(minutes=4))
        self.assertTrue(saved["saved"])
        self.assertNotIn(marker, json.dumps(saved, ensure_ascii=False))

        # Round-trip ONLY via explicit local note-get
        got = o.get_private_hypothesis(self.db, "priv", c1["card"])
        self.assertEqual(got["falsification_hypothesis"], hostile)

        # Must NEVER appear in hash-chained `log` table
        all_log_text = "\n".join(r[0] for r in self.db.execute("SELECT payload FROM log"))
        self.assertNotIn(marker, all_log_text)
        self.assertNotIn("<script>", all_log_text)
        self.assertNotIn("=CMD|", all_log_text)

        # Must NEVER appear in preview, settle, status, share-card, or error messages
        prev = o.predict(self.db, "priv", self.ev_b, self.pub - dt.timedelta(minutes=3), preview=True)
        settle_res = o.settle(self.db, SimpleNamespace(
            series="priv", video=self.file_a, card=c1["card"], post="333444555",
            jump=29.5, confirm_native_organic=True, published=self.pub.isoformat(),
            captured=(self.pub + dt.timedelta(hours=24.1)).isoformat(),
        ), self.now)
        st = o.status(self.db, "priv", self.now)
        share = o.build_share_card(self.db, "priv", c1["card"])
        for obj in (prev, settle_res, st, share):
            dumped = json.dumps(obj, ensure_ascii=False)
            for needle in (marker, "<script>", "=CMD|", "onerror="):
                self.assertNotIn(needle, dumped)

        # Verify CLI stderr on failure never leaks note
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "p.sqlite"
            cmd = [sys.executable, "-B", "-X", "utf8", str(SRC / "opening.py"), "--db", str(db_path), "--series", "priv"]
            locked = json.loads(subprocess.check_output(cmd + ["predict", str(self.file_a)], encoding="utf8"))
            subprocess.check_output(cmd + ["note-set", locked["card"], "--text", hostile], encoding="utf8")
            bad = subprocess.run(cmd + ["share-card", locked["card"]], capture_output=True, text=True, encoding="utf8")
            self.assertNotEqual(bad.returncode, 0)
            self.assertNotIn(marker, bad.stderr)
            self.assertNotIn(marker, bad.stdout)

    def test_semantic_challenger_default_off_and_mocked_boundary(self):
        import socket
        from unittest.mock import patch
        import semantic as sem

        # Default OFF refuses with zero network
        with patch.object(socket.socket, "connect", side_effect=AssertionError("no network allowed")):
            with self.assertRaises(ValueError):
                sem.run_semantic_challenger(self.file_a, allow_external_api=False)

        # Delayed audio A.mkv vs B.mkv: identical opening, silent in [0, 2.000s) -> heard_fact forced empty!
        with tempfile.TemporaryDirectory() as td:
            ba = sem.extract_semantic_bundle(KIT / "examples/A.mkv", Path(td) / "a")
            bb = sem.extract_semantic_bundle(KIT / "examples/B.mkv", Path(td) / "b")
            self.assertEqual(ba["opening"], bb["opening"])
            self.assertFalse(ba["has_audible"])
            self.assertFalse(bb["has_audible"])
            self.assertEqual(ba["blind_clip"].read_bytes(), bb["blind_clip"].read_bytes())

        # Mocked end-to-end semantic prediction + head-to-head settle comparison (strict v0.8.4 atomic contract)
        atoms = {k: (2 if k in sem.ATOMIC_HOOK_KEYS else 0) for k in (*sem.ATOMIC_HOOK_KEYS, *sem.ATOMIC_RISK_KEYS)}
        seats = [
            {
                "id": sid, "role": "untrusted", "choice_s1": "stay", "choice_s2": "stay",
                "action": "stay", "moment_s": None, "saw_or_heard": "画面", "feeling": "想看",
                "p_leave_s1": 20, "p_leave_s2_given_s1": 15,
            }
            for sid in sem.SEAT_IDS_5
        ]
        fake_json = json.dumps({
            "recognized_known_work": False,
            "atomic_signals": atoms,
            "viewer_seats": seats,
            "viewer_gut": {"impulse": "hesitate", "impulse_moment_s": 0.9},
            "grounded_observation": {"seen_fact": "0.0-1.2s 纯色倒计时画面", "heard_fact": "should be stripped when silent"},
            "edit_diagnosis": {
                "viewer_evidence": "0.0-1.2s 仅展示静态数字，缺少冲突主体",
                "minimum_edit": "将第 1.5 秒后的主体动作前置到 0.3 秒内",
                "possible_tradeoff": "可能略微削弱铺垫感",
            },
            "confidence": "high",
        }, ensure_ascii=False)
        parsed = sem.parse_semantic_response(fake_json, has_audible=False, model_id="gemini-4-hydrogen", model_version="v-test")
        self.assertEqual(parsed["heard_fact"], "")  # forced blank when silent!
        self.assertEqual(parsed["semantic_pct"], 30.0)
        self.assertNotEqual(parsed["viewer_seats"][0]["role"], "untrusted")
        parsed["source"] = self.ev_a["source"]
        parsed["opening"] = self.ev_a["opening"]
        parsed["request_sha256"] = "abcd1234abcd1234"

        c_sem = o.predict(self.db, "sem_s", self.ev_a, self.pub - dt.timedelta(minutes=5), semantic=parsed)
        self.assertEqual(c_sem["semantic"]["semantic_pct"], 30.0)
        s_res = o.settle(self.db, SimpleNamespace(
            series="sem_s", video=self.file_a, card=c_sem["card"], post="444555666",
            jump=30.2, confirm_native_organic=True, published=self.pub.isoformat(),
            captured=(self.pub + dt.timedelta(hours=24.1)).isoformat(),
        ), self.now)
        self.assertEqual(s_res["semantic_pct"], 30.0)
        self.assertAlmostEqual(s_res["semantic_error_pp"], 0.2, places=3)
        self.assertGreater(s_res["semantic_vs_fixed_gain_pp"], 0.0)
        self.assertGreater(s_res["semantic_vs_primary_gain_pp"], 0.0)
        st = o.status(self.db, "sem_s", self.now)
        self.assertEqual(st["semantic_summary"]["unfamiliar_n"], 1)
        self.assertEqual(st["semantic_summary"]["semantic_mae_pp"], 0.2)

    def test_local_http_server_csrf_and_routes(self):
        import threading
        import urllib.error
        import urllib.request
        sys.path.insert(0, str(KIT))
        import room

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "web.sqlite"
            srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
            srv.host = f"127.0.0.1:{srv.server_port}"
            srv.db_path = db_path
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)

            base = f"http://{srv.host}"
            # Missing X-Room token -> 403
            req_bad = urllib.request.Request(base + "/status", method="POST", headers={"Origin": base, "X-Fields": "series=w1"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_bad)
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()

            def post(path, fields="", body=b"", ctype=None):
                hdr = {"Origin": base, "X-Room": room.TOKEN, "X-Fields": fields}
                if ctype:
                    hdr["Content-Type"] = ctype
                req = urllib.request.Request(base + path, data=body, method="POST", headers=hdr)
                with urllib.request.urlopen(req) as resp:
                    return json.loads(resp.read().decode("utf8"))

            demo = post("/demo", "human_guess=31")
            self.assertEqual(demo["human_guess_pct"], 31.0)
            st0 = post("/status", "series=w1")
            self.assertEqual(st0["settled_current"], 0)

            vid_bytes = self.file_a.read_bytes()
            # P0-A1: Web /predict creates frozen one-time ticket; /lock commits without re-calling model
            prev = post("/predict", "series=w1&ext=mp4&human_guess=32.5", body=vid_bytes)
            self.assertTrue(prev["preview_token"])
            locked = post("/lock", f"series=w1&ticket={prev['preview_token']}")
            card_id = locked["card"]
            self.assertTrue(card_id)
            self.assertEqual(locked["human_guess_pct"], 32.5)
            # Duplicate lock of same ticket rejected
            with self.assertRaises(urllib.error.HTTPError) as dup_ctx:
                post("/lock", f"series=w1&ticket={prev['preview_token']}")
            self.assertEqual(dup_ctx.exception.code, 400)
            dup_ctx.exception.close()

            # Save private note & verify /status never leaks it AND argv never carries plaintext (P1-5)
            marker = "WEB_PRIVATE_NOTE_8812"
            seen_argvs = []
            real_run = room.subprocess.run
            def spy_run(cmd, *a, **kw):
                seen_argvs.append(list(cmd))
                return real_run(cmd, *a, **kw)
            from unittest.mock import patch
            with patch.object(room.subprocess, "run", side_effect=spy_run):
                post("/note-set", "series=w1", body=json.dumps({"card": card_id, "text": marker}).encode("utf8"), ctype="application/json")
            self.assertTrue(seen_argvs)
            self.assertFalse(any(marker in str(arg) for cmd in seen_argvs for arg in cmd))
            st1 = post("/status", "series=w1")
            self.assertNotIn(marker, json.dumps(st1, ensure_ascii=False))
            got_note = post("/note-get", f"series=w1&card={card_id}")
            self.assertEqual(got_note["falsification_hypothesis"], marker)

            # Revoke via HTTP
            rv = post("/revoke", f"series=w1&card={card_id}&reason=unpublished")
            self.assertEqual(rv["revoked_card"], card_id)
            st2 = post("/status", "series=w1")
            self.assertEqual(len(st2["pending_all_versions"]), 0)
            self.assertEqual(len(st2["revoked_cards"]), 1)


class V04RC2Hardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.file_a = KIT / "examples/two.mp4"
        cls.file_b = KIT / "examples/demo.mp4"
        cls.ev_a = inspect_opening(cls.file_a)
        cls.ev_b = inspect_opening(cls.file_b)

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE log(key TEXT PRIMARY KEY, kind TEXT, payload TEXT)")
        self.pub = o.timestamp("2026-03-01T12:00:00+08:00")
        self.now = self.pub + dt.timedelta(days=2)

    def test_P0_A1_preview_ticket_zero_recompute_and_history_guard(self):
        sem = dict(
            source=self.ev_a["source"], opening=self.ev_a["opening"], model="gemini-3.8-flash",
            model_version="v1", semantic_pct=29.0, recognized_known_work=False,
        )
        p1 = o.predict(self.db, "s1", self.ev_a, self.pub - dt.timedelta(minutes=5), preview=True, human_guess=25.0, semantic=sem)
        self.assertTrue(p1["preview_token"])
        # Withdraw semantic consent on lock -> commits physical only
        locked = o.lock_from_preview(self.db, "s1", p1["preview_token"], self.pub - dt.timedelta(minutes=4), include_semantic=False)
        self.assertIsNone(locked["semantic"])
        self.assertEqual(locked["jump_2s_pct"], p1["local_primary_pct"])
        self.assertEqual(locked["official_forecast"]["predictor_mode"], "local_raw")
        self.assertEqual(locked["human_guess_pct"], 25.0)
        # Re-locking same ticket rejected
        with self.assertRaises(ValueError):
            o.lock_from_preview(self.db, "s1", p1["preview_token"], self.pub - dt.timedelta(minutes=3))

        # History changes between preview and lock -> explicitly rejected (no silent recompute)
        p2 = o.predict(self.db, "s1", self.ev_b, self.pub - dt.timedelta(minutes=2), preview=True)
        o.settle(self.db, SimpleNamespace(
            series="s1", video=self.file_a, card=locked["card"], post="555111222",
            jump=30.0, confirm_native_organic=True, published=self.pub.isoformat(),
            captured=(self.pub + dt.timedelta(hours=24.1)).isoformat(),
        ), self.now)
        with self.assertRaisesRegex(ValueError, "新记录"):
            o.lock_from_preview(self.db, "s1", p2["preview_token"], self.now + dt.timedelta(minutes=1))

    def test_P0_A2_first_guess_frozen_on_empty_and_after_revoke(self):
        # 1. Peek with empty guess first -> later guess cannot become official first guess
        p_empty = o.predict(self.db, "s2", self.ev_a, self.pub - dt.timedelta(minutes=10), preview=True, human_guess=None)
        self.assertIsNone(p_empty["human_guess_pct"])
        c_try = o.predict(self.db, "s2", self.ev_a, self.pub - dt.timedelta(minutes=9), preview=False, human_guess=33.0)
        self.assertIsNone(c_try["human_guess_pct"])
        self.assertEqual(c_try["practice_guess_pct"], 33.0)

        # 2. Guess 18 first -> revoke -> re-lock with 55 -> stays 18!
        c1 = o.predict(self.db, "s2", self.ev_b, self.pub - dt.timedelta(minutes=8), preview=False, human_guess=18.0)
        self.assertEqual(c1["human_guess_pct"], 18.0)
        o.revoke(self.db, "s2", c1["card"], "unpublished", self.pub - dt.timedelta(minutes=7))
        c2 = o.predict(self.db, "s2", dict(self.ev_b, source="diff_post2s_same_opening"), self.pub - dt.timedelta(minutes=6), preview=False, human_guess=55.0)
        self.assertEqual(c2["human_guess_pct"], 18.0)
        self.assertEqual(c2["practice_guess_pct"], 55.0)

    def test_P1_1_and_P1_2_known_work_and_raw_vs_primary_separation(self):
        # Construct 6 settled prior records alternating high/low raw with constant -5.5pp shift
        # so personal calibration beats BOTH fixed `raw` AND constant `median` -> primary != raw on #7!
        base_t = o.timestamp("2026-01-01T12:00:00+08:00")
        for i in range(6):
            t_lock = base_t + dt.timedelta(days=i * 3)
            t_pub = t_lock + dt.timedelta(minutes=5)
            t_cap = t_pub + dt.timedelta(hours=24.1)
            t_ent = t_cap + dt.timedelta(minutes=5)
            src_ev = self.ev_a if i % 2 == 0 else self.ev_b
            ev_i = dict(src_ev, source=f"src_{i}", opening=f"op_{i}")
            p_i = o.predict(self.db, "cal_s", ev_i, t_lock, preview=False)
            true_y = round(p_i["fixed_pct"] - 5.5, 2)
            o.archive(self.db, "result", dict(
                kind="result", card=p_i["card"], post=o.digest(f"90000{i}".encode()),
                actual=true_y, published=t_pub.isoformat(), captured=t_cap.isoformat(), entered=t_ent.isoformat(),
            ))
        t7_lock = base_t + dt.timedelta(days=25)
        sem_unfam = dict(
            source=self.ev_a["source"], opening=self.ev_a["opening"], model="gemini-3.8-flash",
            model_version="v-live-1", semantic_pct=27.0, recognized_known_work=False,
        )
        c7 = o.predict(self.db, "cal_s", self.ev_a, t7_lock, preview=False, semantic=sem_unfam)
        # Calibration should now be active, so primary != fixed_pct!
        self.assertEqual(c7["source"], "candidate")
        self.assertNotEqual(c7["jump_2s_pct"], c7["fixed_pct"])
        self.assertIsNotNone(c7["recent5_settled_mean_pct"])

        t7_pub = t7_lock + dt.timedelta(minutes=5)
        s7 = o.settle(self.db, SimpleNamespace(
            series="cal_s", video=self.file_a, card=c7["card"], post="777888999",
            jump=26.0, confirm_native_organic=True, published=t7_pub.isoformat(),
            captured=(t7_pub + dt.timedelta(hours=24.1)).isoformat(),
        ), t7_pub + dt.timedelta(days=2))
        self.assertNotEqual(s7["semantic_vs_fixed_gain_pp"], s7["semantic_vs_primary_gain_pp"])

        # Add a familiar work semantic card -> must NOT enter unfamiliar_n or share card
        sem_fam = dict(
            source=self.ev_b["source"], opening=self.ev_b["opening"], model="gemini-3.8-flash",
            model_version="v-live-1", semantic_pct=26.0, recognized_known_work=True,
        )
        c8 = o.predict(self.db, "cal_s", self.ev_b, t7_pub + dt.timedelta(days=3), preview=False, semantic=sem_fam)
        t8_pub = t7_pub + dt.timedelta(days=3, minutes=5)
        o.settle(self.db, SimpleNamespace(
            series="cal_s", video=self.file_b, card=c8["card"], post="777889000",
            jump=26.0, confirm_native_organic=True, published=t8_pub.isoformat(),
            captured=(t8_pub + dt.timedelta(hours=24.1)).isoformat(),
        ), t8_pub + dt.timedelta(days=2))
        st = o.status(self.db, "cal_s", t8_pub + dt.timedelta(days=3))
        self.assertEqual(st["semantic_summary"]["unfamiliar_n"], 1)
        self.assertEqual(st["semantic_summary"]["familiar_n"], 1)
        self.assertNotEqual(st["semantic_summary"]["fixed_mae_pp"], st["semantic_summary"]["primary_mae_pp"])
        sh8 = o.build_share_card(self.db, "cal_s", c8["card"])
        self.assertIsNone(sh8["semantic_forecast_pct"])
        self.assertEqual(sh8["semantic_excluded_reason"], "recognized_known_work")

    def test_P1_3_semantic_9part_manifest_and_media_separation(self):
        import semantic as sem
        with tempfile.TemporaryDirectory() as td:
            ba = sem.extract_semantic_bundle(KIT / "examples/A.mkv", Path(td) / "a")
            bb = sem.extract_semantic_bundle(KIT / "examples/B.mkv", Path(td) / "b")
            bp = sem.extract_semantic_bundle(KIT / "examples/A.mkv", Path(td) / "p", prompt_text=sem.SEMANTIC_PROMPT + "\n#v2")
            self.assertEqual(len(ba["opening_media_sha256"]), 64)
            self.assertEqual(len(ba["request_manifest_sha256"]), 64)
            self.assertEqual(len(ba["request_manifest"]["parts_in_order"]), 9)
            # Post-2s change only -> both media & request hashes identical
            self.assertEqual(ba["opening_media_sha256"], bb["opening_media_sha256"])
            self.assertEqual(ba["request_manifest_sha256"], bb["request_manifest_sha256"])
            # Prompt change -> media hash identical, request manifest hash changes!
            self.assertEqual(ba["opening_media_sha256"], bp["opening_media_sha256"])
            self.assertNotEqual(ba["request_manifest_sha256"], bp["request_manifest_sha256"])


if __name__=="__main__":
    unittest.main()
