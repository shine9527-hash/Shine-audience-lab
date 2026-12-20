"""Behavioral invariants of forward replay. All fixtures are synthetic."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from personal import account, feedback, track as t

HAS_NUMPY = bool(importlib.util.find_spec("numpy"))


def bank(n=12):
    return [dict(src=f"{i+1:064x}", op=f"{i+101:064x}", vis=f"{i+51:016x}",
                 mem=[[[i,2*i,3*i,4*i,i]]*8 for _ in range(8)],
                 e=[0.]*i+[1.]+[0.]*(1023-i), speech=[i%2,(i+1)%2],
                 a=-30.+i%7, x=17.+(i*3)%8, y=float(15+13*i%35)) for i in range(n)]


@unittest.skipUnless(HAS_NUMPY, "requires optional numpy")
class AccountTest(unittest.TestCase):
    def test_only_the_prefix_matters(self):
        rows=bank()
        a=t.replay(rows,"noQ",track="lifestyle")
        self.assertEqual(a["account_loop"]["n"],7)
        self.assertEqual(a["fit_diagnostic"]["past_mae"],round(a["mae"],3))
        peer=t.replay(rows,"M4e",track="lifestyle")
        self.assertAlmostEqual(a["m4e_mae"],peer["mae"])
        self.assertEqual(feedback._pairs(rows,"noQ","lifestyle")["rows"],
                         feedback._pairs(rows,"M4e","lifestyle")["rows"])
        for r in rows[8:]:
            r["y"]=100-r["y"]
        b=t.replay(rows,"noQ",track="lifestyle")
        self.assertEqual([i["pred"] for i in a["rows"][:4]],[i["pred"] for i in b["rows"][:4]])
        self.assertIsNone(t.replay(rows,"noQ","loo",track="lifestyle")["account_loop"])
        with self.assertRaises(ValueError):
            account.Session().forecast(rows[:5],rows[5],"talk","noQ",25.)

    def test_missing_probes_and_unsupported_track(self):
        rows=bank()
        del rows[9]["speech"]
        self.assertIsNone(t.replay(rows,"noQ")["account_loop"])
        self.assertIsNone(t.replay(rows,"M4e",track="other")["account_loop"])
        self.assertIn("frozen_mae",t.replay(rows,"M4e",track="animation")["account_loop"])

    def test_real_receipt_keeps_a_separate_ordering_score(self):
        rows=bank()
        q=rows.pop()
        q.pop("y")
        meta=dict(track="lifestyle",mode="noQ",rows=rows,created="test",window="test")
        with TemporaryDirectory() as tmp, patch.object(t,"DATA",Path(tmp)), \
             patch.object(t.m,"extract_local_2s",return_value={}), patch.object(t,"describe",return_value=q), \
             patch.object(t,"ready",return_value=""),patch.object(t,"embed_only",return_value=q):
            answer=t.submit(Path("example.mp4"),rows,"noQ",meta=meta)
            self.assertAlmostEqual(feedback.ranking_score(feedback._ticket(meta,answer)), t.score(rows,q,"M4e"))
            self.assertEqual(answer["account_loop"]["controls"]["initial"],answer["pred"])
            self.assertEqual(len(answer["audience_review"]["matched"]),5)
            self.assertAlmostEqual(answer["pred"],answer["avg"]+answer["clamp_delta_pp"]+
                                   sum(c["delta_pp"] for c in answer["contributions"]))
            with self.assertRaises(ValueError):
                t.submit(Path("example.mp4"),rows,"noQ",meta=dict(meta,track="talk"))
            with self.assertRaises(ValueError):
                t.submit(Path("example.mp4"),rows,"noQ",meta=dict(meta,created="another"))
            with self.assertRaises(ValueError):
                t.submit(Path("example.mp4"),rows,"noQ")

