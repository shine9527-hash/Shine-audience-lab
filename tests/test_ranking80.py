"""R80 selection tests with local synthetic tickets only."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from personal import feedback as fb, track as t, web


class Ranking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rows = [dict(op=f"{i:064x}", src=f"{100+i:064x}", vis=f"{200+i:016x}",
                          y=40-i, a=-30+i, x=4+i, mem=[[[0.]*5]*8]*8) for i in range(7)]
        self.meta = dict(track="talk", mode="M4e", rows=self.rows, window="24h", created="2026-01-01")
        self.bank = fb._sha(self.rows)
        self.server = SimpleNamespace()
        self.tokens = {}
        for mock in (patch.object(t, "DATA", Path(tmp.name)), patch.object(t, "bank_meta", return_value=self.meta)):
            mock.start()
            self.addCleanup(mock.stop)

    def ticket(self, i, pred, raw=None, ref="a", scope=None):
        f = dict(op=f"{1000+i:064x}", src=f"{2000+i:064x}", vis=f"{3000+i:016x}")
        name = f"{f['op']}-M4e-{self.bank[:12]}.json"
        v = dict(mode="M4e", ticket=name, pred=pred, op=f["op"], bank_sha=self.bank, historical=False,
                 created="2026-01-01T00:00:00+00:00")
        if raw is not None:
            v.update(reference_sha=ref*64, account_loop=dict(raw=raw),
                     scope_sha=scope or fb._scope(self.meta, self.bank))
        t.write_once(t.DATA / "tickets" / name, dict(recipe=t.RECIPE, bank=self.bank, result=v, f=f))
        return v

    def pk(self, *votes):
        items = [dict(id=str(i), op=v["op"], scores={"M4e": v["pred"]},
                      reference_sha="f"*64, ranking_score=v["pred"]) for i,v in enumerate(votes)]
        data = json.dumps(dict(bank_sha=self.bank, track="talk", candidates=items)).encode()
        handler = SimpleNamespace(server=self.server, _read_body=lambda n:data,
                                  send=lambda x, code=200:(code,x))
        return web.handle(handler, "/personal/pk", len(data), lambda k:"")

    def test_different_reference_or_legacy_never_compete(self):
        a = self.ticket(0, 10, 35)
        b = self.ticket(1, 20, 30, "b")
        c = self.ticket(2, 30)
        d = self.ticket(3, 40, 45)
        e = self.ticket(4, 50, 60, scope="bad")
        for items in [(a,b), (c,a), (a,d,c,b), (a,e)]:
            code, result = self.pk(*items)
            self.assertEqual((code,result["code"]), (409,"reference_mismatch"))
            self.assertNotIn("pk_token",result)
        self.assertFalse(self.server._personal_state["pk_tokens"])
        records = {}
        for i, v in enumerate((a,b,c,d)):
            row = fb._ticket(self.meta, v)
            records[i] = dict(row, id=i, status="settled", actual_pct=15)
        live = fb._live_pairs(records, "M4e")
        self.assertEqual((live["eligible"],live["skipped"]),(0,2))
        self.assertEqual([r["status"] for r in live["rows"]], ["reference_mismatch"]*2)
        self.assertTrue(all(r["pick"] is None and r["gap_pp"] is None for r in live["rows"]))

    def test_verified_raw_reverses_order_without_changing_rates(self):
        a = self.ticket(0, 10, 42)
        b = self.ticket(1, 20, 36)
        c = self.ticket(2, 30, 24)
        code, multi = self.pk(a,b,c)
        self.assertEqual((code, multi["best_head"]["pick"]), (200,"2"))
        self.assertNotIn("pk_token",multi)
        code, res = self.pk(a,b)
        self.assertEqual((code,res["ranking_basis"],res["best_head"]["pick"]), (200,"raw","1"))
        self.assertEqual(res["best_head"]["gap_pp"],6.)
        self.assertEqual(res["ticket_predictions_pct"],{"0":{"M4e":10},"1":{"M4e":20}})
        caps = [fb.preview(self.meta, v, self.tokens)["lock_token"] for v in (a,b)]
        body = dict(bank_sha=self.bank, mode="M4e", ops=[a["op"],b["op"]], tokens=caps, margin_pp=1.5,
                    pick=b["op"], pk_token=res["pk_token"])
        with patch.object(t, "fit_diagnostic", return_value={}):
            saved = fb.request(self.meta,"save-pick",body,self.tokens,self.server._personal_state["pk_tokens"])
        self.assertEqual([r["pred"] for r in saved["entries"]],[10,20])
        right = saved["entries"][1]["id"]
        self.assertEqual(saved["pair"]["pick"],right)
        report = fb.request(self.meta,"results",dict(bank_sha=self.bank,mode="M4e"),self.tokens)
        self.assertEqual(report["live_pairs"]["rows"][0]["pick"],right)
        self.assertEqual(report["saved_picks"][0]["pick"],right)

    def test_unverified_or_manual_values_have_no_proof(self):
        a = self.ticket(0, 10, 42)
        b = self.ticket(1, 20, 36)
        for wrong in (dict(b,pred=15),dict(b,op="e"*64)):
            code, r = self.pk(a,wrong)
            self.assertEqual((code,r["ranking_basis"]), (200,"manual"))
            self.assertNotIn("pk_token",r)

    def test_replay_uses_shared_raw_scores_without_reforecasting(self):
        votes = [dict(pred=v, ill_conditioned=False, degenerate_zero_signal=False) for v in (42.,36.)]
        with patch.object(t,"score_detail",side_effect=votes), patch.object(t.account.Session,"forecast") as forecast:
            result = fb._pairs(self.rows,"M4e","talk")
        forecast.assert_not_called()
        row, = result["rows"]
        self.assertEqual((row["left_score"],row["right_score"],row["gap_pp"],row["pick"]), (42,36,6,7))
        self.assertEqual(result["ranking_basis"],"raw")


if __name__ == "__main__":
    unittest.main()
