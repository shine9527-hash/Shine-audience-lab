import unittest
from copy import deepcopy
from unittest.mock import patch

from personal import calibrate as c
from personal import track as t


def bank(n):
    return [dict(op=f"{j:064x}", vis=f"{j:016x}", src=f"{j+500:064x}",
                 a=-25+j%7, x=40+j%3, y=20+j*1.5) for j in range(n)]


class TestReplayAudit(unittest.TestCase):
    def test_history_and_no_mutation(self):
        rows = bank(14)
        original = deepcopy(rows)
        z = t.replay(rows, "M4e", "past")
        old = deepcopy(z)
        a = c.audit(dict(rows=rows, track="talk"), "M4e", z)
        self.assertEqual(a["outside"], 9)
        self.assertEqual(len(a["extremes"]), 9)
        self.assertTrue(all(v["idx"] == v["ref_idx"]+1 and v["change"] == 1.5
                            for v in a["extremes"]))
        self.assertEqual(a["trial"]["n"], 1)
        self.assertEqual(a["worst_error"], max(x["error"] for x in z["rows"]))
        self.assertEqual(original, rows)
        self.assertEqual(old, z)

    def test_never_use_future_results(self):
        rows = bank(17)
        z = t.replay(rows, "M4e", "past")
        meta = dict(track="talk", rows=rows)
        for k in ("loo", "hold"):
            self.assertIsNone(c.audit(meta, "M4e", dict(z, kind=k)))
        self.assertIsNone(c.audit(meta, "M4e", dict(z, rows=z["rows"][::-1])))
        self.assertNotIn("trial", c.audit(dict(meta, track="other"), "M4e", z))
        self.assertNotIn("trial", c.audit(meta, "noQ", z))
        short = bank(13)
        self.assertNotIn("trial", c.audit(dict(meta, rows=short), "M4e", t.replay(short,"M4e","past")))

    def test_each_adjustment_uses_only_prior_data(self):
        rows = bank(14)
        z = t.replay(rows, "M4e", "past")
        with patch.object(c, "_pass", return_value=True), patch.object(
                c, "_offset", wraps=c._offset) as compute:
            a = c._simulate(rows, z["rows"])
            self.assertEqual([len(r.args[0]) for r in compute.call_args_list], list(range(5,14)))
            alt = deepcopy(rows)
            alt[-1]["y"] = 90
            b = c._simulate(alt, t.replay(alt, "M4e", "past")["rows"])
            self.assertEqual(a["adjusted_count"], 1)
            self.assertAlmostEqual(a["raw"]-a["policy"], b["raw"]-b["policy"])

    def test_no_improvement_no_adjustment(self):
        self.assertFalse(c._pass([(2, 2, 4, 4)]))
        self.assertFalse(c._pass([(5, 3, 2, 4)]))
        self.assertFalse(c._pass([(1, 3.5, 7, 7), (10, 4, 7, 7)]))
        self.assertTrue(c._pass([(4, 1, 2, 3)]))
        rows = bank(16)
        with patch.object(c, "_pass", return_value=False):
            a = c._simulate(rows, t.replay(rows, "M4e", "past")["rows"])
        self.assertEqual(a["raw"], a["policy"])
        self.assertEqual(a["adjusted_count"], 0)


    def test_reference_is_historical_only(self):
        rows = bank(18)
        for i, r in enumerate(rows):
            r["y"] = 30 if i % 3 else 60
        original = deepcopy(rows)
        self.assertIsNone(c.reference(rows[:12], "M4e"))
        self.assertIsNone(c.reference(rows, "HX-M5"))
        self.assertIsNone(c.reference(rows, "F1y"))
        def fake(train, sample, mode):
            self.assertNotIn("y", sample)
            self.assertNotIn(sample["src"], {r["src"] for r in train})
            self.assertLess(int(train[-1]["op"], 16), int(sample["op"], 16))
            return dict(pred=80)
        with patch.object(t, "score_detail", side_effect=fake):
            ref = c.reference(rows, "M4e")
            self.assertEqual(ref["value"], 30)
            self.assertEqual((ref["rolling"]["n"], ref["frozen"]["n"]), (13, 8))
        with patch.object(t, "score_detail", return_value=dict(pred=30)):
            self.assertIsNone(c.reference(rows, "M4e"))
        self.assertEqual(rows, original)
