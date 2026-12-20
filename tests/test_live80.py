"""Synthetic, local-only integration tests for settled personal tickets."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from personal import account, feedback as fb, live80, track as t


HOUR = timedelta(hours=1)
START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def features(i, mode):
    row = dict(src=f"{1000+i:064x}", op=f"{2000+i:064x}", vis=f"{3000+i:016x}",
               x=20., a=-24., mem=[[[32., 64., 128., 2., 4.]] * 8 for _ in range(8)])
    if mode == "noQ":
        row.update(e=[1.] + [0.] * 1023, speech=[0.2, 0.7])
    if mode == "HX-M5":
        row["hx"] = dict.fromkeys(t.HX_KEYS, 1.)
    return row


class LiveHistory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(t, "DATA", Path(temp.name) / "data"))
        self.time = START
        self.enterContext(patch.object(fb, "_now", side_effect=lambda: self.time))
        self.tokens = {}
        self.bank()

    def bank(self, mode="M4e", n=5):
        rows = [dict(features(i, mode), y=30.) for i in range(n)]
        self.meta = dict(rows=rows, track="huaguxi" if mode == "HX-M5" else "talk",
                         mode=mode, created=START.isoformat(), window="24h")
        self.sha = fb._sha(rows)

    def request(self, action, **body):
        return fb.request(self.meta, action, dict(bank_sha=self.sha, **body), self.tokens)["entry"]

    def lock(self, i, mode="M4e", *, legacy=False, **overrides):
        feat = dict(features(i, mode), **overrides)
        suffix = "" if legacy else f"-{self.sha[:12]}"
        name = f"{feat['op']}-{mode}{suffix}.json"
        vote = dict(op=feat["op"], mode=mode, pred=33., ticket=name, bank_sha=self.sha,
                    historical=False, created=fb._stamp(self.time))
        path = t.DATA / "tickets" / name
        t.write_once(path, dict(recipe=t.RECIPE, bank=self.sha, result=vote, f=feat))
        token = fb.preview(self.meta, vote, self.tokens)["lock_token"]
        entry = self.request("lock", lock_token=token)
        return entry["id"], path

    def settle(self, uid, hour=1, actual=21.):
        self.time = START + 30 * HOUR
        self.request("settle", id=uid, published_at=fb._stamp(START + hour * HOUR),
                     observed_at=fb._stamp(START + (hour + 24) * HOUR), actual_pct=actual)
        self.time += HOUR

    def test_no_writes_and_ineligible_banks_or_modes(self):
        self.assertEqual(live80.settled(self.meta, "M4e"), [])
        self.assertFalse(t.DATA.exists())
        with patch.object(fb, "_journal", side_effect=AssertionError):
            for mode in ("F1y", "HX-F1", "HX-M5", "unknown"):
                self.assertEqual(live80.settled(self.meta, mode), [])
            self.meta["rows"][1].pop("mem")
            self.assertEqual(live80.settled(self.meta, "M4e"), [])
            self.bank(n=120)
            self.assertEqual(live80.settled(self.meta, "M4e"), [])

    def test_local_modes_are_distinct_and_bank_scoped(self):
        self.bank("noQ")
        a, _ = self.lock(200)
        b, _ = self.lock(201, "noQ")
        self.lock(202)
        void, _ = self.lock(203)
        self.request("void", id=void)
        self.settle(a)
        self.settle(b, actual=0.)
        self.assertEqual(live80.settled(self.meta, "M4e"), [dict(features(200, "M4e"), y=21.)])
        self.assertEqual(live80.settled(self.meta, "noQ"), [dict(features(201, "noQ"), y=0.)])
        self.assertEqual(live80.settled(dict(self.meta, window="other"), "M4e"), [])
        self.assertEqual(fb._sha(self.meta["rows"]), self.sha)
        self.bank("HX-M5")
        uid, _ = self.lock(204, "HX-M5")
        self.time = START + 60 * HOUR
        self.request("settle", id=uid, actual_pct=50., published_at=fb._stamp(START + 32 * HOUR),
                     observed_at=fb._stamp(START + 56 * HOUR))
        self.time += HOUR
        self.assertEqual(live80.settled(self.meta, "HX-M5"), [dict(features(204, "HX-M5"), y=50.)])

    def test_take_latest_by_publication_not_lock_or_recording(self):
        self.bank(n=118)
        ids = [self.lock(i)[0] for i in (200, 201, 202)]
        for uid, hour in zip(ids, (3, 1, 2)):
            self.settle(uid, hour=hour, actual=hour * 10)
        self.assertEqual([r["y"] for r in live80.settled(self.meta, "M4e")], [20., 30.])

    def test_future_record_and_modified_ticket_fail_closed(self):
        uid, path = self.lock(200)
        self.settle(uid)
        self.time = START + 29 * HOUR
        with self.assertRaises(fb.Conflict):
            live80.settled(self.meta, "M4e")
        self.time += 2 * HOUR
        packet = t.load(path)
        packet["f"]["x"] = 17.
        path.unlink()
        t.write_once(path, packet)
        with self.assertRaises(fb.Conflict):
            live80.settled(self.meta, "M4e")

    def test_legacy_ticket_fallback_is_also_verified(self):
        uid, path = self.lock(200, legacy=True)
        self.settle(uid)
        self.assertEqual(live80.settled(self.meta, "M4e"), [dict(features(200, "M4e"), y=21.)])
        path.unlink()
        with self.assertRaises(fb.Conflict):
            live80.settled(self.meta, "M4e")

    def test_invalid_feature_or_preloaded_outcome_is_rejected_even_with_valid_digest(self):
        for i, change in enumerate((dict(speech=[0.5, 1.1]), dict(mem=[]), dict(y=42.))):
            with self.subTest(change=change):
                self.bank("noQ", n=5 + i)
                self.time = START
                uid, _ = self.lock(200, "noQ", **change)
                self.settle(uid)
                with self.assertRaises(fb.Conflict):
                    live80.settled(self.meta, "noQ")

    def test_settled_vote_enters_next_forecast_without_editing_first_vote(self):
        rows = self.meta["rows"]
        t.write_once(t.DATA / "history.json", dict(self.meta, recipe=t.RECIPE))

        def submit(i, *, vis=None):
            sample = features(i, "M4e")
            loc = dict(audio_status="ok", source_sha256=sample["src"], opening_sha256=sample["op"],
                       video_sha16=vis or sample["vis"], rms_db_s1=sample["a"], x2_contrast=sample["x"],
                       mem=sample["mem"])
            with patch.object(t.m, "extract_local_2s", return_value=loc), patch.object(t, "datetime") as clock:
                clock.datetime.now.return_value = self.time
                return t.submit(Path("synthetic.mp4"), rows, "M4e", meta=self.meta)

        first = submit(200)
        path = t.DATA / "tickets" / first["ticket"]
        original = path.read_bytes()
        self.assertEqual(first["n"], 5)
        token = fb.preview(self.meta, first, self.tokens)["lock_token"]
        uid = self.request("lock", lock_token=token)["id"]
        self.settle(uid, actual=60.)
        second = submit(201)
        train = rows + [dict(features(200, "M4e"), y=60.)]
        query = features(201, "M4e")
        expected = t.receipt(train, query, "M4e")
        account.apply(expected, train, query, self.meta["track"])
        self.assertEqual(second["n"], 6)
        self.assertEqual(second["pred"], expected["pred"])
        self.assertEqual(second["account_loop"], dict(expected["account_loop"], controls=dict(
            added=1, initial=30., recent5=36., mean=35.)))
        self.assertNotEqual(second["pred"], second["account_loop"]["raw"])
        self.assertNotEqual(first["pred"], second["pred"])
        # The corrected main prediction itself can be locked, settled and used on the next ticket.
        token = fb.preview(self.meta, second, self.tokens)["lock_token"]
        lock = self.request("lock", lock_token=token)
        self.assertEqual(lock["pred"], second["pred"])
        self.time = START + 60 * HOUR
        self.request("settle", id=lock["id"], actual_pct=12., published_at=fb._stamp(START + 32 * HOUR),
                     observed_at=fb._stamp(START + 56 * HOUR))
        self.time += HOUR
        third = submit(203)
        self.assertEqual(third["n"], 7)
        self.assertEqual(third["account_loop"]["controls"]["added"],2)
        with fb._journal(False) as db:
            events, _ = fb._history(db,fb._scope(self.meta,self.sha))
        check = fb._results(events,self.sha,"M4e")["account_trials"]
        self.assertEqual(check["all"]["n"],2)
        self.assertEqual(check["after_update"]["n"],1)
        self.assertEqual(check["after_update"]["initial"]["mae"],18.)
        self.assertAlmostEqual(check["after_update"]["mae"],abs(second["pred"]-12.))
        self.assertEqual(live80.settled(self.meta, "M4e")[-1], dict(query, y=12.))
        self.assertEqual(submit(200)["pred"], first["pred"])
        with self.assertRaises(ValueError):
            submit(202, vis=features(200, "M4e")["vis"])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(fb._sha(t.bank()), self.sha)

    def test_reject_duplicate_or_postpublication_record(self):
        uid, _ = self.lock(200)
        self.settle(uid)
        with fb._journal(False) as db:
            records, _ = fb._history(db, fb._scope(self.meta, self.sha))
        row = records[uid]
        for changed in ({**records, "duplicate": dict(row, id="duplicate")},
                        {uid: dict(row, locked_at=fb._stamp(START + 2 * HOUR))},
                        {uid: dict(row, actual_pct=True)}):
            with patch.object(fb, "_history", return_value=(changed, "")), self.assertRaises(fb.Conflict):
                live80.settled(self.meta, "M4e")
