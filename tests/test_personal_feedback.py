"""R55. Synthetic fixtures only. The wall clock and model endpoints are never changed."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "skills/opening-2s/scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import room
from personal import track as t
from personal import feedback as f

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
DIFF = timedelta(microseconds=1)
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def demo_rows(n=10):
    return [dict(src=f"{i:064x}", op=f"{i+1000:064x}", vis=f"{i+2000:016x}",
                 y=38.-i*1.2, a=-28+i, x=10+2*i) for i in range(n)]


class PersonalFeedback(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        data = patch.object(t, "DATA", self.dir / "pdata")
        data.start()
        self.addCleanup(data.stop)
        self.rows = demo_rows()
        self.meta = dict(rows=self.rows, track="talk", mode="M4e", window="24h", created=T0.isoformat())
        self.bank = f._sha(self.rows)
        self.tokens = {}
        self.time = T0
        clock = patch.object(f, "_now", side_effect=lambda: self.time)
        clock.start()
        self.addCleanup(clock.stop)

    def _fresh(self, j=0, pred=32., mode="M4e", unstable=False, *, same_vis=None):
        x = dict(op=f"{3000+j:064x}", src=f"{4000+j:064x}", vis=same_vis or f"{5000+j:016x}")
        ticket = f"{x['op']}-{mode}-{self.bank[:12]}.json"
        vote = dict(op=x["op"], pred=pred, mode=mode, bank_sha=self.bank, ticket=ticket,
                    ill_conditioned=unstable, created=f._stamp(self.time), historical=False)
        t.write_once(t.DATA / "tickets" / ticket, dict(recipe=t.RECIPE, result=vote, bank=self.bank, f=x))
        return vote, f.preview(self.meta, vote, self.tokens)

    def _ask(self, action, **kw):
        return f.request(self.meta, action, dict(bank_sha=self.bank, **kw), self.tokens)

    def _lock(self, j=0, **kw):
        vote, info = self._fresh(j, **kw)
        entry = self._ask("lock", lock_token=info["lock_token"])["entry"]
        return vote, entry

    def _fill(self, j=0, actual=36., unstable=False, mode="M4e"):
        vote, entry = self._lock(j, unstable=unstable, mode=mode)
        pub = self.time + HOUR
        self.time += DAY + 2 * HOUR
        result = self._ask("settle", id=entry["id"], published_at=pub.isoformat(),
                           observed_at=(pub+DAY).isoformat(), actual_pct=actual)
        self.time += HOUR
        return result["entry"]

    def test_read_is_noncreating_and_historical_ineligible(self):
        self.assertEqual([], self._ask("results", mode="M4e")["entries"])
        self.assertFalse(t.DATA.exists())
        self.assertEqual({}, f.preview(self.meta, {"historical": True}, self.tokens))
        with self.assertRaises(f.Conflict):
            self._ask("lock", lock_token="unknown")

    def test_capability_expiry_and_tamper(self):
        vote, info = self._fresh()
        tok = info["lock_token"]
        with self.assertRaises(ValueError):
            self._ask("lock", lock_token=tok, pred=99)
        with self.assertRaises(f.Conflict):
            f.preview(self.meta, dict(vote, pred=99), self.tokens)
        with patch.object(f.time, "monotonic", return_value=self.tokens[tok]["expires"]):
            with self.assertRaises(f.Conflict):
                self._ask("lock", lock_token=tok)
        # A recomputed envelope with a changed ticket must not silently replace the preview.
        path = t.DATA/"tickets"/vote["ticket"]
        old = t.load(path)
        path.unlink()
        t.write_once(path, dict(old, result=dict(vote, pred=33.0)))
        with self.assertRaises(f.Conflict):
            self._ask("lock", lock_token=tok)

    def test_lock_one_opening_even_across_modes(self):
        v, info = self._fresh()
        again = f.preview(self.meta, v, self.tokens)
        self._ask("lock", lock_token=info["lock_token"])
        with self.assertRaises(f.Conflict):
            self._ask("lock", lock_token=again["lock_token"])
        self.assertIsNone(f.preview(self.meta, v, self.tokens)["lock_token"])
        alt = self._fresh(mode="noQ")[1]
        self.assertIsNone(alt["lock_token"])
        self.assertEqual(alt["locked"]["mode"], "M4e")
        self.assertIsNone(self._fresh(j=2, same_vis=f"{5000:016x}")[1]["lock_token"])
        self.assertFalse(self._ask("results", mode="noQ")["entries"])
        self.assertEqual(len(self._ask("results", mode="noQ")["all_entries"]),1)

    def test_time_and_number_boundaries(self):
        _, e = self._lock()
        start = self.time + HOUR
        self.time = start + DAY + HOUR
        base = dict(id=e["id"], published_at=start.isoformat(), observed_at=(start+DAY).isoformat(), actual_pct=0)
        for bad in (dict(observed_at=(start+DAY-DIFF).isoformat()), dict(observed_at=self.time.isoformat()),
                    dict(published_at=(T0-DIFF).isoformat()), dict(observed_at=(self.time+DIFF).isoformat()),
                    dict(observed_at="not a time"), dict(observed_at="2026-01-02T01:00"),dict(title="text")):
            with self.assertRaises(ValueError):
                self._ask("settle", **{**base, **bad})
        for x in (-1, 100.1, "30", False, None, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self._ask("settle", **dict(base, actual_pct=x))
        result = self._ask("settle", **base)["entry"]
        self.assertEqual((result["status"],result["actual_pct"],result["error_pp"]), ("settled",0,32))
        with self.assertRaises(f.Conflict):
            self._ask("settle", **dict(base, actual_pct=90))
        with self.assertRaises(f.Conflict):
            self._ask("void", id=e["id"])
        self.assertEqual(self._ask("results", mode="M4e")["entries"], [result])

    def test_utc_offset_and_default_observation(self):
        _, e = self._lock()
        self.time = T0 + DAY + HOUR - DIFF
        z = self._ask("settle", id=e["id"], actual_pct=100, published_at="2026-01-01T08:00:00+08:00")
        self.assertEqual(z["entry"]["published_at"],f._stamp(T0))
        self.assertEqual(z["entry"]["observed_at"],f._stamp(self.time))

    def test_delayed_observation_cannot_backfill_old_forecasts(self):
        for i in range(2):
            self._fill(i)
        _, pending = self._lock(2)
        pub = self.time
        self.time += DAY+HOUR
        early, _ = self._fresh(3)
        self.time += HOUR
        self._ask("settle", id=pending["id"], actual_pct=38, published_at=pub.isoformat(),
                  observed_at=(pub+DAY).isoformat())
        # The new outcome existed on the platform but had not been supplied at prediction time.
        self.time += HOUR
        same = f.preview(self.meta, early, self.tokens)
        self.assertEqual(same["shadow"]["n"],2)
        self.assertEqual(self._fresh(4)[1]["shadow"]["n"],3)

    def test_void_survives_restart_and_is_not_training(self):
        _,e = self._lock()
        z = self._ask("void",id=e["id"])
        self.assertEqual(z["entry"]["status"],"void")
        self.tokens.clear()
        report = self._ask("results",mode="M4e")
        self.assertEqual(report["shadow"]["n"],0)
        self.assertEqual(len(report["entries"]),1)
        with self.assertRaises(f.Conflict):
            self._ask("void",id=e["id"])

    def test_no_answer_leak_or_main_vote_change(self):
        for i in range(6):
            entry = self._fill(i)
            self.assertEqual(entry["pred"],32)
            self.assertIsNone(entry["shadow_pred"])
        vote, z = self._fresh(6)
        source = (t.DATA/"tickets"/vote["ticket"]).read_bytes()
        self.assertTrue(z["shadow"]["ready"])
        self.assertEqual(z["shadow"]["tested"],3)
        self.assertAlmostEqual(z["shadow"]["pred"],34.6667)
        self.assertEqual(vote["pred"],32.)
        e = self._ask("lock",lock_token=z["lock_token"])["entry"]
        self.assertEqual(e["shadow_pred"],34.6667)
        self.assertEqual((t.DATA/"tickets"/vote["ticket"]).read_bytes(),source)
        self.assertEqual(self._ask("results",mode="noQ")["shadow"]["n"],0)
        self.assertIsNone(self._fresh(7,unstable=True)[1]["shadow"]["pred"])

    def test_no_gain_no_hint_and_no_unstable_training(self):
        self._fill(0,unstable=True)
        for i in range(1,7):
            self._fill(i,actual=36. if i<=3 else 28.)
        z = self._fresh(7)[1]["shadow"]
        self.assertEqual(z["n"],6)
        self.assertEqual(z["reason"],"no_gain")
        self.assertIsNone(z["pred"])

    def test_bank_and_clock_isolation(self):
        _,item = self._lock()
        v,z = self._fresh(1)
        for key, value in (("window","changed"),("track","other"),("created","again")):
            other = dict(self.meta,**{key:value})
            self.assertEqual(f.request(other,"results",dict(bank_sha=self.bank,mode="M4e"),self.tokens)["entries"],[])
            with self.assertRaises(f.Conflict):
                f.request(other,"lock",dict(bank_sha=self.bank,lock_token=z["lock_token"]),self.tokens)
        with self.assertRaises(f.Conflict):
            f.request(self.meta,"void",dict(id=item["id"],bank_sha="b"*64),self.tokens)
        self.time -= HOUR
        with self.assertRaises(ValueError):
            self._ask("void",id=item["id"])

    def test_append_only_and_digest_validation(self):
        _,e = self._lock()
        with closing(sqlite3.connect(t.DATA/"feedback.sqlite3")) as db:
            for sql in ("DELETE FROM events", "UPDATE events SET digest='0'"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
            # Simulate a later corrupt append without editing any existing record.
            db.execute("INSERT INTO events(scope,id,phase,event,digest) VALUES(?,?,?,?,?)",
                       (f._scope(self.meta,self.bank),e["id"],1,"{}","bad"))
            db.commit()
        with self.assertRaises(f.Conflict):
            self._ask("results",mode="M4e")

    def test_rolling_rows_and_same_prefix_pairing(self):
        out=f.replay(self.meta,"M4e","past",16,self.bank)
        self.assertEqual(out["bank_sha"],self.bank)
        self.assertEqual(out["n"],5)
        for row in out["rows"]:
            self.assertAlmostEqual(row["recent5_error"],abs(row["y"]-row["recent5_pred"]))
            self.assertAlmostEqual(row["gain_vs_recent5_pp"],row["recent5_error"]-row["error"])
        q=out["selection"]
        self.assertEqual([(r["left"],r["right"],r["ref_n"]) for r in q["rows"]],[(6,7,5),(8,9,7)])
        for r in q["rows"]:
            for where in ("left","right"):
                feature={k:v for k,v in self.rows[r[where]-1].items() if k!="y"}
                self.assertAlmostEqual(r[where+"_pred"],t.score(self.rows[:r["ref_n"]],feature,"M4e"))
        self.assertNotIn("selection",f.replay(self.meta,"M4e","loo",16))
        self.assertNotIn("selection",f.replay(self.meta,"M4e","hold",6))
        with self.assertRaises(f.Conflict):
            f.replay(self.meta,"M4e","past",16,"b"*64)

    def test_pair_never_sees_its_own_or_future_answers(self):
        q=f._pairs(self.rows,"M4e")["rows"][0]
        altered=[dict(r,y=10+i) if i>=5 else r for i,r in enumerate(self.rows)]
        other=f._pairs(altered,"M4e")["rows"][0]
        for key in ("left_pred","right_pred","pick","gap_pp"):
            self.assertEqual(q[key],other[key])
        self.assertNotEqual(q["actual_best"],other["actual_best"])
        self.assertIsNone(f._pairs(self.rows[:6],"M4e")["coverage"])

    def test_selection_ties_abstentions_and_coverage(self):
        data=demo_rows(13)
        data[8]["y"]=data[7]["y"]
        values=[(30,False),(32,False),(30,False),(31.5,False),(30,False),(31.4,False),(42,True),(23,False)]
        votes=[dict(pred=x,ill_conditioned=bad,degenerate_zero_signal=False)for x,bad in values]
        with patch.object(t,"score_detail",side_effect=votes):
            q=f._pairs(data,"M4e")
        self.assertEqual((q["pairs"],q["decided"],q["wins"],q["losses"],q["ties"],q["abstained"]),(4,2,0,1,1,2))
        self.assertEqual(q["coverage"],.5)
        self.assertEqual(q["accuracy"],0.)
        data[5]["y"]=data[6]["y"]
        with patch.object(t,"score_detail",side_effect=votes):
            self.assertIsNone(f._pairs(data,"M4e")["accuracy"])


    def test_only_one_concurrent_submission_is_accepted(self):
        from concurrent.futures import ThreadPoolExecutor

        vote, cap = self._fresh()
        other = f.preview(self.meta, vote, self.tokens)

        def attempt(action, kw):
            try:
                return self._ask(action, **kw)["entry"]
            except f.Conflict as e:
                return e.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            saved = list(pool.map(attempt, ("lock", "lock"),
                                  [dict(lock_token=q["lock_token"]) for q in (cap, other)]))
            self.assertEqual(saved.count("already_locked"), 1)
            entry = next(x for x in saved if isinstance(x, dict))
            self.time = T0+DAY
            published = T0.isoformat()
            filled = list(pool.map(attempt, ("settle","settle"), [
                dict(id=entry["id"], actual_pct=p, published_at=published) for p in (25, 45)]))
            self.assertEqual(filled.count("already_settled"),1)
            actual = next(x for x in filled if isinstance(x, dict))
            self.assertIn(actual["actual_pct"], (25., 45.))
        results = self._ask("results", mode="M4e")
        self.assertEqual(results["entries"], [actual])
        self.assertEqual(results["shadow"]["n"],1)

    def test_zero_signal_is_recorded_but_not_used_for_adjustment(self):
        vote, _ = self._fresh()
        path = t.DATA / "tickets" / vote["ticket"]
        item = t.load(path)
        item["result"]["combined_sd"] = 0.0
        path.unlink()
        t.write_once(path, item)
        info = f.preview(self.meta, item["result"],self.tokens)
        self.assertEqual(info["shadow"]["reason"], "unstable")
        e = self._ask("lock",lock_token=info["lock_token"])["entry"]
        self.assertTrue(e["unstable"])
        self.time += DAY
        actual = self._ask("settle", id=e["id"], actual_pct=24, published_at=T0.isoformat())["entry"]
        self.assertEqual(actual["error_pp"],8)
        self.assertEqual(self._ask("results",mode="M4e")["shadow"]["n"],0)

    def test_same_opening_different_sources_are_not_interchangeable(self):
        _, old = self._lock()
        vote, info = self._fresh(j=1, same_vis=f"{5000:016x}")
        self.assertFalse(info["same_file"])
        self.assertEqual(info["locked"], old)
        self.assertIsNone(info["lock_token"])
        self.assertIsNone(info["shadow"]["pred"])

    def test_minimum_gain_and_strict_majority(self):
        def report(candidates):
            rows={i:dict(mode="M4e",status="settled",recorded_at=f._stamp(T0),unstable=False,
                         actual_pct=30.,pred=32.,candidate=c) for i,c in enumerate(candidates)}
            return f._estimate(rows,"M4e",f._stamp(T0+HOUR))[0]
        self.assertTrue(report([31.75]*3)["ready"])
        self.assertFalse(report([31.76]*3)["ready"])
        self.assertFalse(report([30,30,32,32])["ready"])
        self.assertFalse(report([30,30])["ready"])

    def test_correction_clips_and_closes_after_later_losses(self):
        for i in range(6):
            self._fill(i,actual=52.)
        p=self._fresh(6)[1]
        self.assertTrue(p["shadow"]["ready"])
        self.assertEqual(p["shadow"]["pred"],37.)
        self.assertEqual(self._fresh(7,pred=98.)[1]["shadow"]["pred"],100.)
        for i in range(8,12):
            self._fill(i,actual=26.)
        self.assertFalse(self._fresh(12)[1]["shadow"]["ready"])
        # The gate can close for new predictions without changing the old one.
        self.assertEqual(self._ask("lock",lock_token=p["lock_token"])["entry"]["shadow_pred"],37.)




    def _pk_body(self, left, right, margin=1.5):
        if not hasattr(self, "proofs"):
            self.proofs = {}
        mode = left[0]["mode"]
        scores = [dict(id="private" + str(i), op=r["op"], scores={mode:r["pred"]})
                  for i, (r, _) in enumerate((left, right))]
        opts = dict(bank_sha=self.bank, track="talk", best_margin_pp=margin, risk_margin_pp=margin)
        verdict = t.dual_head_pk(scores, **opts)
        f.issue_pk(self.meta, dict(candidates=scores, **opts), verdict, self.proofs)
        pick = verdict["best_head"]["pick"]
        return dict(bank_sha=self.bank, mode=mode, margin_pp=margin, ops=[c["op"] for c in scores],
                    pick=None if pick is None else scores[int(pick[-1])]["op"],
                    pk_token=verdict.get("pk_token"),
                    tokens=[left[1]["lock_token"], right[1]["lock_token"]])

    def _pk_save(self, body):
        return f.request(self.meta,"save-pick",body,self.tokens,self.proofs)

    def _pk_fill(self, entry, pub, actual):
        self.time = max(self.time, pub+DAY)
        self._ask("settle", id=entry["id"], published_at=f._stamp(pub),
                  observed_at=f._stamp(pub+DAY), actual_pct=actual)

    def test_saved_picks_strict_validation_and_single_use(self):
        body = self._pk_body(self._fresh(0,25),self._fresh(1,29))
        left, right = body["ops"]
        self.assertTrue(body["pk_token"])
        self.assertEqual(body["pick"],left)
        for bad in (True, None, 1.25, "1.5", float("nan"), float("inf"), -1, 50.5):
            with self.assertRaises(ValueError):
                self._pk_save(dict(body, margin_pp=bad))
        for bad in (dict(mode="noQ"), dict(ops=[right,left]), dict(ops=[left,left]),
                    dict(ops=[left]), dict(ops=[left,right[:12]]), dict(tokens=[None]),
                    dict(pick=right), dict(pick=None), dict(pick=42), dict(tokens=[False,False]),
                    dict(tokens=body["tokens"][::-1]), dict(margin_pp=2.0), dict(bank_sha="other"),
                    dict(private_title="forbidden"), dict(pk_token=None), dict(pk_token="")):
            with self.assertRaises(ValueError):
                self._pk_save(dict(body, **bad))
        no_token = {k:v for k,v in body.items() if k!="pk_token"}
        with self.assertRaises(f.Conflict) as exc:
            self._pk_save(no_token)
        self.assertEqual(exc.exception.code, "pk_expired")
        self.assertEqual(self._ask("results",mode="M4e")["entries"],[])
        answer = self._pk_save(body)
        self.assertEqual(answer["pair"]["pick"],answer["entries"][0]["id"])
        self.assertNotIn(body["pk_token"], self.proofs)
        self.assertTrue(all(k not in self.tokens for k in body["tokens"]))
        with self.assertRaises(f.Conflict):
            self._pk_save(body)

    def test_saved_picks_final_time_includes_processing_delay(self):
        a,b = self._fresh(0,25.),self._fresh(1,29.)
        body = self._pk_body(a,b)
        for clip in (a,b):
            self._ask("lock", lock_token=clip[1]["lock_token"])
        original = self.time

        def delayed(*args, **kw):
            self.time += timedelta(seconds=5)
            return dict(status="ok",ill_conditioned=False)

        with patch.object(t,"fit_diagnostic",side_effect=delayed):
            left,right = self._pk_save(dict(body,tokens=[None,None]))["entries"]
        pub = original + timedelta(seconds=2)
        self._pk_fill(left,pub,20.)
        self._pk_fill(right,pub+HOUR,30.)
        out = self._ask("results",mode="M4e")
        self.assertEqual(out["saved_picks"][0]["status"],"late_pair")
        self.assertEqual(out["live_pairs"]["rows"][0]["status"],"win")

    def test_saved_picks_counterfeit_link_fails_even_with_matching_digest(self):
        body = self._pk_body(self._fresh(0,22.),self._fresh(1,32.))
        left,right = self._pk_save(body)["entries"]
        scope = f._scope(self.meta,self.bank)
        with f._journal(True) as db:
            rows,digest = f._history(db,scope)
            # Try to use the same two receipts again in reverse order.
            f._append(db,scope,digest,dict(id=right["id"],right=left["id"],saved_at=f._stamp(self.time),
                                           margin_pp=1.5,pick=left["id"]),2)
        with self.assertRaises(f.Conflict):
            self._ask("results",mode="M4e")

    def test_saved_picks_read_old_journal_without_migration(self):
        _,entry = self._lock()
        path = t.DATA/"feedback.sqlite3"
        old = path.read_bytes()
        self.assertEqual(self._ask("results",mode="M4e")["saved_picks"],[])
        self.assertEqual(path.read_bytes(),old)
        self.assertEqual(self._ask("results",mode="M4e")["entries"],[entry])

    def test_saved_picks_distinct_track_modes_and_mixed_proof_denied(self):
        a,b = self._fresh(0,25.),self._fresh(1,29.)
        wrong = self._fresh(0,25.,mode="noQ")
        body = self._pk_body(a,b)
        with self.assertRaises(f.Conflict):
            self._pk_save(dict(body,tokens=[wrong[1]["lock_token"],body["tokens"][1]]))
        self.assertFalse(self._ask("results",mode="M4e")["entries"])
        opts = dict(bank_sha=self.bank,track="talk",risk_margin_pp=0,best_margin_pp=1.5)
        rows = [dict(id=str(i),op=v["op"],scores={"M4e":v["pred"]}) for i,(v,_) in enumerate((a,b))]
        for mixed in (False,True):
            if mixed:
                for r in rows:
                    r["scores"]["noQ"]=r["scores"]["M4e"]
                opts["risk_margin_pp"]=1.5
            vote = t.dual_head_pk(rows,**opts)
            f.issue_pk(self.meta,dict(opts,candidates=rows),vote,self.proofs)
            self.assertNotIn("pk_token",vote)
        self._ask("lock",lock_token=wrong[1]["lock_token"])
        with self.assertRaises(f.Conflict):
            self._pk_save(dict(body,tokens=[None,body["tokens"][1]]))
        self.assertFalse(self._ask("results",mode="M4e")["entries"])

    def test_saved_picks_expiry_recompare_and_independent_windows(self):
        a,b,c = self._fresh(0,25),self._fresh(1,26),self._fresh(2,28)
        old = self._pk_body(a,b)
        deadline = self.proofs[old["pk_token"]]["expires"]
        with patch.object(f.time,"monotonic",return_value=deadline):
            with self.assertRaises(f.Conflict) as exc:
                self._pk_save(old)
        self.assertEqual(exc.exception.code, "pk_expired")
        first = self._pk_body(a,b)
        cross = self._pk_body(c,b,margin=0)
        self._pk_save(first)
        with self.assertRaises(f.Conflict) as exc:
            self._pk_save(cross)
        self.assertEqual(exc.exception.code,"already_paired")
        self.assertIn(cross["pk_token"],self.proofs)
        self.assertIn(c[1]["lock_token"],self.tokens)
        self.assertEqual(len(self._ask("results",mode="M4e")["entries"]),2)

    def test_saved_picks_disallow_guessing_user_scores_or_reassigned_ticket(self):
        a,b = self._fresh(0,25),self._fresh(1,29)
        bogus = dict(a[0],pred=24.)
        self.assertIsNone(self._pk_body((bogus,a[1]),b)["pk_token"])
        self.assertIsNone(self._pk_body(a,b,margin=1.25)["pk_token"])
        body = self._pk_body(a,b)
        with self.assertRaises(f.Conflict):
            f.request(dict(self.meta,created="another"),"save-pick",body,self.tokens,self.proofs)
        path = t.DATA/"tickets"/a[0]["ticket"]
        original = t.load(path)
        path.unlink()
        t.write_once(path, dict(original, f=dict(original["f"],src="a"*64)))
        with self.assertRaises(f.Conflict):
            self._pk_save(body)
        self.assertEqual(self._ask("results",mode="M4e")["entries"],[])

    def test_saved_picks_atomic_rollback_on_last_write_failure(self):
        body = self._pk_body(self._fresh(0,24.),self._fresh(1,29.))
        real = f._append

        def fail_final(*args):
            if args[-1] == 2:
                raise sqlite3.OperationalError("injected final step failure")
            return real(*args)

        with patch.object(f,"_append",side_effect=fail_final):
            with self.assertRaises(f.Conflict):
                self._pk_save(body)
        self.assertEqual(self._ask("results",mode="M4e")["entries"],[])
        self.assertIn(body["pk_token"],self.proofs)
        self.assertTrue(all(k in self.tokens for k in body["tokens"]))
        self.assertEqual(len(self._pk_save(body)["entries"]),2)

    def test_saved_picks_reuse_pending_or_reject_void_and_settled(self):
        for j, invalid in enumerate(("pending", "void", "settled")):
            a,b = self._fresh(2*j,23.),self._fresh(2*j+1,27.)
            body = self._pk_body(a,b)
            entry = self._ask("lock",lock_token=a[1]["lock_token"])["entry"]
            passed = dict(body,tokens=[None,b[1]["lock_token"]])
            if invalid=="pending":
                result = self._pk_save(passed)
                self.assertEqual(result["entries"][0],entry)
            else:
                if invalid=="void":
                    self._ask("void",id=entry["id"])
                else:
                    self._pk_fill(entry,self.time+HOUR,20.)
                with self.assertRaises(f.Conflict) as exc:
                    self._pk_save(passed)
                self.assertEqual(exc.exception.code,"already_settled")
                self.assertNotIn(b[0]["op"],f.settled_openings(self.meta,self.bank))
        out = self._ask("results",mode="M4e")
        self.assertEqual(len(out["entries"]),4)
        self.assertEqual(len(out["saved_picks"]),1)
        self.assertEqual(self._ask("results",mode="noQ")["saved_picks"],[])

    def test_saved_picks_do_not_change_fixed_live_pairs(self):
        body = self._pk_body(self._fresh(0,25.),self._fresh(1,26.),margin=.5)
        left,right = self._pk_save(body)["entries"]
        pub = self.time + HOUR
        self._pk_fill(left,pub,23.)
        self.assertEqual(self._ask("results",mode="M4e")["saved_picks"][0]["status"],"pending")
        self._pk_fill(right,pub+HOUR,27.)
        out = self._ask("results",mode="M4e")
        self.assertEqual(out["saved_picks"][0]["status"],"win")
        self.assertEqual(out["live_pairs"]["rows"][0]["status"],"unsure")
        self.assertEqual(out["live_pairs"]["margin_pp"],1.5)

    def test_saved_picks_only_if_comparison_preceded_both_publications(self):
        a,b = self._fresh(0,22.),self._fresh(1,28.)
        body = self._pk_body(a,b)
        for clip in (a,b):
            self._ask("lock",lock_token=clip[1]["lock_token"])
        self.time += timedelta(minutes=2)
        left,right = self._pk_save(dict(body,tokens=[None,None]))["entries"]
        pub = self.time
        self._pk_fill(left,pub,28.)
        self._pk_fill(right,pub+HOUR,32.)
        out = self._ask("results",mode="M4e")
        self.assertEqual(out["live_pairs"]["rows"][0]["status"],"win")
        self.assertEqual(out["saved_picks"][0]["status"],"late_pair")

    def test_saved_picks_no_false_wins_for_missing_tied_or_abstained(self):
        for i, (margin, rate, final) in enumerate(((3., 23., "tie"),(3.5, 25., "unsure"),
                                                  (0, None, "unpublished"), (0., 19., "loss"))):
            body = self._pk_body(self._fresh(2*i,25.),self._fresh(2*i+1,28.),margin)
            left,right = self._pk_save(body)["entries"]
            pub = self.time + HOUR
            self._pk_fill(left,pub,23.)
            if rate is None:
                self._ask("void",id=right["id"])
            else:
                self._pk_fill(right,pub+HOUR,rate)
            result = self._ask("results",mode="M4e")["saved_picks"][0]
            self.assertEqual(result["status"],final)
            self.assertEqual(result["margin_pp"],margin)

    def test_saved_picks_no_unstable_direction(self):
        a,b = self._fresh(0,24.),self._fresh(1,37.)
        body = self._pk_body(a,b)
        for status,ill in (("mismatch",False),("unidentifiable",False),("caution",True)):
            with patch.object(t,"fit_diagnostic",return_value=dict(status=status,ill_conditioned=ill)):
                with self.assertRaises(f.Conflict) as exc:
                    self._pk_save(body)
                self.assertEqual(exc.exception.code,"selection_unsafe")
        unsafe = self._pk_body(self._fresh(2,25.,unstable=True),b)
        with self.assertRaises(f.Conflict):
            self._pk_save(unsafe)
        self.assertFalse(self._ask("results",mode="M4e")["entries"])

    def test_saved_picks_concurrent_same_opening_cannot_enter_two_pairs(self):
        from concurrent.futures import ThreadPoolExecutor
        a,b,c = self._fresh(0,25.),self._fresh(1,26.),self._fresh(2,28.)
        one = self._pk_body(a,b)
        two = self._pk_body(c,b)

        def commit(body):
            try:
                return self._pk_save(body)["pair"]
            except f.Conflict as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(commit,(one,two)))
        self.assertEqual(outcomes.count("already_paired"),1)
        res = self._ask("results",mode="M4e")
        self.assertEqual(len(res["entries"]),2)
        self.assertEqual(len(res["saved_picks"]),1)


class MatchedPairs(unittest.TestCase):
    def pair(self, clock=0, pub=1, pred=25, actual=20, idx="A", **rest):
        return dict(dict(id=idx, mode="M4e", locked_at=f._stamp(T0+HOUR*clock),
                         published_at=f._stamp(T0+HOUR*pub), pred=pred,
                         actual_pct=actual, status="settled", unstable=False), **rest)

    def assess(self,*items):
        data=f._live_pairs({x["id"]:x for x in items}, "M4e")
        self.assertEqual(data["total"], data["pending"]+data["skipped"]+data["eligible"])
        self.assertEqual(data["eligible"], data["wins"]+data["losses"]+data["ties"]+data["abstained"])
        self.assertEqual(data["total"],len(data["rows"]))
        return data

    def test_fixed_order_even_after_failures(self):
        self.assertEqual(self.assess()["total"],0)
        p=self.pair
        items=[p(idx="Q",status="void"),p(idx="A"),p(idx="D",mode="noQ"),p(idx="C"),
               p(idx="B",pred=28,actual=10),p(idx="E",status="pending",published_at=None)]
        out=self.assess(*items)
        self.assertEqual([r["status"] for r in out["rows"]],["unpublished","loss"])
        self.assertEqual(out["rows"][1]["pick"],"C")
        self.assertEqual(out["unpaired"],1)
        out2=self.assess(*items,p(idx="F"))
        self.assertEqual(out2["rows"][:2],out["rows"])
        self.assertEqual(out2["pending"],1)

    def test_both_tickets_must_precede_both_posts(self):
        a=self.pair()
        for clock in [1,2]:
            b=self.pair(clock=clock, pub=3, idx="B", pred=28, actual=30)
            self.assertEqual(self.assess(a,b)["rows"][0]["status"],"late_pair")
            self.assertEqual(self.assess(b,a)["skipped"],1)
        del b["published_at"]
        b["status"]="pending"
        self.assertEqual(self.assess(a,b)["skipped"],1)

    def test_abstain_and_ties_are_separate(self):
        a=self.pair(shadow_pred=40)
        for pred,unstable,actual,expect in [(26.49,False,88,"unsure"),(29,True,88,"unsure"),
                                          (26.5,False,20,"tie"),(26.5,False,30,"win")]:
            b=self.pair(idx="B",pred=pred,actual=actual,unstable=unstable,shadow_pred=20)
            r,=self.assess(a,b)["rows"]
            self.assertEqual(r["status"],expect)
            self.assertEqual(r["pick"],None if expect=="unsure" else "A")

    def test_future_answers_cannot_select_the_pick(self):
        a=self.pair(idx="ZZ",status="pending")
        b=self.pair(idx="AA",status="pending",pred=30)
        ticket,=self.assess(a,b)["rows"]
        self.assertEqual(ticket["status"],"pending")
        self.assertEqual(ticket["pick"],"ZZ")
        for actual in [1,20,99]:
            r,=self.assess(dict(a,status="settled",actual_pct=actual),dict(b,status="settled"))["rows"]
            self.assertEqual(r["pick"],ticket["pick"])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe required")
class HttpFeedback(unittest.TestCase):
    """A real loopback server and two generated cuts. Time moves only inside our modules."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        data = patch.object(t, "DATA", self.tmp / "local")
        data.start()
        self.addCleanup(data.stop)
        self.history = t.DATA / "history.json"
        rows = demo_rows(10)
        t.write_once(self.history, dict(recipe=t.RECIPE, rows=rows, track="talk",
                                       mode="M4e", window="24h", created=T0.isoformat()))
        self.bank = f._sha(rows)
        srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
        srv.host = "127.0.0.1:" + str(srv.server_port)
        srv.db_path = self.tmp / "unused.sqlite"
        self.host = srv.host
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(srv.shutdown)

    def _post(self, name, data=None, expect=200, auth=True, **fields):
        raw = isinstance(data, bytes)
        body = data if raw else json.dumps(data or {}, ensure_ascii=False).encode()
        headers = {"X-Room": room.TOKEN if auth else "no-token", "Origin": "http://" + self.host,
                   "X-Fields": urlencode(fields), "Content-Type": "video/octet-stream" if raw else "application/json"}
        with closing(HTTPConnection(self.host, timeout=30)) as client:
            client.request("POST", "/personal/" + name, body=body, headers=headers)
            res = client.getresponse()
            payload = json.loads(res.read())
            self.assertEqual(res.status, expect, (name, res.status, payload.get("error")))
            return payload

    def _movie(self, color, tone):
        temp = self.tmp / (color + "-synthetic-private-film.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin",
                        "-f", "lavfi", "-i", f"color={color}:s=160x90:r=25:d=2.6",
                        "-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000:duration=2.6",
                        "-vf", "drawbox=x=10:y=14:w=32:h=24:color=white:t=fill",
                        "-c:v", "ffv1", "-c:a", "pcm_s16le", str(temp)], check=True, timeout=20)
        return temp.read_bytes()

    def test_history_is_for_replay_not_new_cut_selection(self):
        # Use the real route. A matching clip must not be disguised by an
        # alternate field used by older clients, or by a presentation prefix.
        old = demo_rows()[1]["op"]
        sample = dict(id="A", scores={"M4e": 24.}, bank_sha=self.bank)
        new = dict(id="B", op="b"*64, scores={"M4e": 43.}, bank_sha=self.bank)
        def pick(fields, code):
            return self._post("pk", dict(track="talk", candidates=[dict(sample, **fields), new]), expect=code)
        for case in (dict(op=old), dict(opening=old.upper()), dict(op=old[:12]),
                     dict(op="c"*64, opening=old), dict(op="d"*64, historical=True)):
            self.assertEqual(pick(case, 409)["code"], "historical_candidate")
        self.assertEqual(pick({}, 409)["code"], "opening_required")
        self.assertEqual(pick(dict(op="f"*64, opening="a"*64), 409)["code"], "opening_required")
        self.assertEqual(pick(dict(bank_sha="e"*64, op=old), 409)["code"], "bank_mismatch")
        self.assertEqual(pick(dict(opening="a"*64), 200)["n_candidates"], 2)

    def test_authorized_serve_and_scope(self):
        self._post("results", dict(bank_sha=self.bank, mode="M4e"), expect=403, auth=False)
        info = self._post("info")
        self.assertTrue(info["feedback_enabled"])
        self.assertEqual(info["bank_sha"], self.bank)
        res = self._post("results", dict(bank_sha=self.bank, mode="M4e"))
        self.assertEqual((res["entries"], res["all_entries"]), ([], []))
        for method in ("lock", "settle", "results", "void"):
            r = self._post(method, dict(bank_sha="other"), expect=409)
            self.assertEqual(r["code"], "bank_mismatch")
        self._post("replay", mode="M4e", kind="past", bank_sha="other", expect=409)
        report = self._post("replay", mode="M4e", kind="past", bank_sha=self.bank)
        self.assertEqual((report["bank_sha"], report["selection"]["pairs"]), (self.bank, 2))
        with patch.object(t, "submit") as submit:
            r = self._post("predict", b"wrong", mode="F1y", ext="mkv", bank_sha="other", expect=409)
            self.assertEqual(r["code"], "bank_mismatch")
            self._post("predict", b"wrong", mode="HX-F1", ext="mkv", bank_sha=self.bank, expect=400)
            self._post("replay", mode="HX-M5", kind="past", bank_sha=self.bank, expect=400)
            self._post("results", dict(bank_sha=self.bank, mode="HX-M5"), expect=400)
            submit.assert_not_called()
        self.assertFalse((t.DATA / "feedback.sqlite3").exists())

    def test_media_predict_lock_settle_reload_next_and_void(self):
        from types import SimpleNamespace
        before = self.history.read_bytes()
        timer = [T0+DAY]

        class SimClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return timer[0].astimezone(tz)

        ops = dict(ext="mkv", mode="M4e", bank_sha=self.bank)
        first = self._movie("red", 440)
        second = self._movie("blue", 630)
        with patch.object(f, "_now", side_effect=lambda:timer[0]), \
             patch.object(t, "datetime", SimpleNamespace(datetime=SimClock, timezone=timezone)), \
             patch.object(t, "complete", side_effect=AssertionError("no model allowed")), \
             patch.object(t, "complete_hx", side_effect=AssertionError("no model allowed")):
            vote = self._post("predict", first, **ops)
            self.assertNotIn("feedback_error", vote)
            self.assertTrue(vote["lock_token"])
            self.assertEqual(vote["shadow"]["n"], 0)
            seal_file = t.DATA / "tickets" / vote["ticket"]
            ticket_before = seal_file.read_bytes()
            lock = dict(lock_token=vote["lock_token"], bank_sha=self.bank)
            self._post("lock", dict(lock, pred=77.), expect=400)
            ticket = self._post("lock", lock)["entry"]
            self.assertEqual((ticket["status"], ticket["pred"]), ("pending", vote["pred"]))
            self._post("lock", lock, expect=409)
            second_view = self._post("predict", first, **ops)
            self.assertEqual(second_view["locked"]["id"], ticket["id"])
            self.assertIsNone(second_view["lock_token"])
            published = timer[0]+timedelta(minutes=2)
            observed = published+DAY
            body = dict(id=ticket["id"], bank_sha=self.bank, actual_pct=29.8,
                        published_at=f._stamp(published), observed_at=f._stamp(observed))
            self._post("settle", body, expect=400)
            timer[0] = observed+timedelta(minutes=15)
            self._post("settle", dict(body, observed_at=f._stamp(observed-DIFF)), expect=400)
            basket = dict(bank_sha=self.bank, track="talk", candidates=[
                dict(id="A", op=vote["op"], scores={"M4e":vote["pred"]}),
                dict(id="B", op="c"*64, scores={"M4e":38})])
            self.assertEqual(self._post("pk", basket)["n_candidates"], 2)
            receipt = self._post("settle", body)["entry"]
            self.assertEqual(self._post("pk", basket, expect=409)["code"], "historical_candidate")
            self.assertAlmostEqual(receipt["error_pp"], abs(29.8-vote["pred"]))
            self._post("settle", dict(body, actual_pct=77.), expect=409)
            self._post("void", dict(id=ticket["id"], bank_sha=self.bank), expect=409)
            timer[0] += timedelta(seconds=1)
            results = self._post("results", dict(bank_sha=self.bank, mode="M4e"))
            self.assertEqual(results["all_entries"], [receipt])
            self.assertEqual(results["shadow"]["n"], 1)
            second_vote = self._post("predict", second, **ops)
            self.assertEqual(second_vote["shadow"]["n"], 1)
            self.assertIsNone(second_vote["shadow"]["pred"])
            self.assertTrue(second_vote["lock_token"], second_vote["locked"])
            next_entry = self._post("lock", dict(bank_sha=self.bank, lock_token=second_vote["lock_token"]))["entry"]
            self.assertNotEqual(ticket["op_short"], next_entry["op_short"])
            void = self._post("void", dict(id=next_entry["id"], bank_sha=self.bank))["entry"]
            self.assertEqual(void["status"], "void")
            again = self._post("results", dict(bank_sha=self.bank, mode="M4e"))
            self.assertEqual([x["status"] for x in again["entries"]], ["void", "settled"])
            self.assertEqual(again["shadow"]["n"], 1)
            self.assertEqual(before, self.history.read_bytes())
            self.assertEqual(ticket_before, seal_file.read_bytes())
            log = (t.DATA / "feedback.sqlite3").read_bytes()
            for item in (b"synthetic-private-film", str(self.tmp).encode(), vote["lock_token"].encode(),
                         first[:256], second[:256]):
                self.assertNotIn(item, log)




    def test_save_pick_commits_two_real_openings_as_one_choice(self):
        bank = dict(bank_sha=self.bank)
        opts = dict(ext="mkv", mode="M4e", **bank)
        self.assertTrue(self._post("info")["saved_picks_enabled"])
        v = [self._post("predict", self._movie(color, 420 + 120*i), **opts)
             for i, color in enumerate(("blue", "yellow"))]
        ops = [r["op"] for r in v]
        candidates = [dict(id="private-" + str(i), op=r["op"], scores={"M4e":r["pred"]})
                      for i, r in enumerate(v)]
        query = dict(bank, candidates=candidates, track="talk", best_margin_pp=0, risk_margin_pp=0)
        verdict = self._post("pk", query)
        self.assertTrue(verdict.get("pk_token"))
        best = verdict["best_head"]["pick"]
        pick = None if best is None else ops[int(best[-1])]
        body = dict(bank, mode="M4e", ops=ops, tokens=[r["lock_token"] for r in v],
                    margin_pp=0, pick=pick, pk_token=verdict["pk_token"])
        self.assertEqual(self._post("save-pick", dict(body,pk_token=""), expect=409)["code"], "pk_expired")
        self.assertEqual(self._post("save-pick", dict(body,margin_pp=.5), expect=409)["code"], "pick_mismatch")
        self.assertEqual(self._post("save-pick", dict(body,tokens=[body["tokens"][0],None]), expect=409)["code"],
                         "prediction_expired")
        self.assertEqual(self._post("results",dict(bank,mode="M4e"))["entries"], [])
        outcome = self._post("save-pick",body)
        self.assertEqual(outcome["bank_sha"], self.bank)
        self.assertEqual(outcome["pair"]["status"], "pending")
        left, right = outcome["entries"]
        self.assertEqual((outcome["pair"]["left"],outcome["pair"]["right"]),(left["id"],right["id"]))
        self.assertEqual(outcome["pair"]["pick"], None if pick is None else outcome["entries"][ops.index(pick)]["id"])
        self.assertEqual(self._post("save-pick",body,expect=409)["code"], "pk_expired")
        self.assertEqual(self._post("results",dict(bank,mode="M4e"))["saved_picks"], [outcome["pair"]])
        pub = f._time(left["locked_at"]) + HOUR
        with patch.object(f, "_now", return_value=pub+DAY):
            for i, entry in enumerate(outcome["entries"]):
                self._post("settle", dict(bank, id=entry["id"], actual_pct=24. if ops[i]==pick else 39.,
                                         published_at=f._stamp(pub)))
        results = self._post("results",dict(bank,mode="M4e"))
        self.assertEqual(results["saved_picks"][0]["status"],"win" if pick is not None else "unsure")
        log = (t.DATA / "feedback.sqlite3").read_bytes()
        self.assertNotIn(b"private-", log)
        self.assertNotIn(body["pk_token"].encode(), log)
        self.assertTrue(all(token.encode() not in log for token in body["tokens"]))

    def test_real_seven_cut_gate(self):
        from types import SimpleNamespace
        timer = [T0 + DAY]

        class SimClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return timer[0].astimezone(tz)

        table = self.history.read_bytes()
        with patch.object(f,"_now",side_effect=lambda:timer[0]), \
             patch.object(t,"datetime",SimpleNamespace(datetime=SimClock,timezone=timezone)):
            for i, color in enumerate(("blue", "yellow", "white", "black", "red", "lightblue", "cyan")):
                video = self._movie(color, 420 + 120*i)
                vote = self._post("predict",video,mode="M4e",ext="mkv",bank_sha=self.bank)
                self.assertEqual(vote["shadow"]["n"], i)
                self.assertTrue(vote["lock_token"])
                if i < 6:
                    self.assertIsNone(vote["shadow"]["pred"])
                else:
                    self.assertTrue(vote["shadow"]["ready"])
                    self.assertEqual(vote["shadow"]["tested"], 3)
                    self.assertEqual(vote["shadow"]["wins"], 3)
                    self.assertAlmostEqual(vote["shadow"]["pred"], vote["pred"]+24/9,places=3)
                    self.assertEqual(t.load(t.DATA/"tickets"/vote["ticket"])["result"]["pred"],vote["pred"])
                    break
                e = self._post("lock",dict(bank_sha=self.bank,lock_token=vote["lock_token"]))["entry"]
                self.assertFalse(e["unstable"])
                published = timer[0] + HOUR
                timer[0] = published + DAY
                # Artificial +4 point offset is a branch test only.
                self._post("settle",dict(bank_sha=self.bank,id=e["id"],actual_pct=e["pred"]+4.,
                                           published_at=f._stamp(published)))
                timer[0] += HOUR
        self.assertEqual(self.history.read_bytes(), table)


if __name__ == "__main__":
    unittest.main()
