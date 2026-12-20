"""Synthetic batch checks with actual ticket files and an isolated settlement journal."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from personal import batch as b, feedback as fb, track as t


def feature(i):
    return dict(src=t.m.sha256_bytes(bytes([i])), op=f"{1000+i:064x}", vis=f"{2000+i:016x}",
                x=10+(13*i)%27, a=-30+(3*i)%20, mem=[[[float(i), 50., 75., 15., 60.]]*8 for _ in range(8)])


def sample(path, *args):
    z = feature(int(path.stem))
    return dict(audio_status="ok", source_sha256=z["src"], opening_sha256=z["op"],
                video_sha16=z["vis"], rms_db_s1=z["a"], x2_contrast=z["x"], mem=z["mem"])


class Batch80(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(t, "DATA", self.root / "personal-data"))
        self.enterContext(patch.object(t.m, "extract_local_2s", side_effect=sample))
        self.enterContext(patch.object(t.m, "call_t2_rubric", side_effect=AssertionError))
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.enterContext(patch.object(fb, "_now", side_effect=lambda: self.now))
        clock = self.enterContext(patch.object(t, "datetime"))
        clock.datetime.now.side_effect = lambda *_: self.now

    def bank(self):
        rows = [dict(feature(i), y=20.+(17*i)%31) for i in range(10)]
        t.write_once(t.DATA / "history.json", dict(recipe=t.RECIPE, rows=rows, track="talk", window="24h",
                                                    mode="M4e", created=self.now.isoformat()))
        self.meta = t.bank_meta()

    def folder(self, *indices):
        d = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.root)))
        for i in indices:
            (d / f"{i}.mp4").write_bytes(bytes([i]))
        return d

    def submit(self, i):
        return t.submit(Path(f"{i}.mp4"), self.meta["rows"], "M4e", meta=self.meta)

    def settle(self, i):
        vote = self.submit(i)
        tokens = {}
        token = fb.preview(self.meta, vote, tokens)["lock_token"]
        lock = fb.request(self.meta, "lock", dict(bank_sha=vote["bank_sha"], lock_token=token), tokens)
        pub = self.now + timedelta(hours=1)
        self.now += timedelta(hours=26)
        fb.request(self.meta, "settle", dict(bank_sha=vote["bank_sha"], id=lock["entry"]["id"],
                   actual_pct=85., published_at=fb._stamp(pub), observed_at=fb._stamp(pub + timedelta(days=1))), tokens)
        self.now += timedelta(hours=1)

    def pk(self, a, c):
        with redirect_stdout(StringIO()) as out:
            b.pk(self.folder(a, c), ["M4e"], False, 1.5, 1.5)
        return json.loads(out.getvalue())

    def test_rank_uses_verified_raw_and_preserves_percentage_tickets(self):
        self.bank()
        votes = [self.submit(i) for i in (200, 201)]
        files = [t.DATA / "tickets" / v["ticket"] for v in votes]
        original = [p.read_bytes() for p in files]
        report = self.pk(200, 201)
        self.assertEqual(report["ranking_basis"], "raw")
        ranking = {r["id"]: r["pred_pct"] for r in report["best_head"]["ranking"]}
        for i, vote in enumerate(votes, 200):
            self.assertEqual(report["ticket_predictions_pct"][f"{i}.mp4"]["M4e"], vote["pred"])
            self.assertEqual(ranking[f"{i}.mp4"], round(vote["account_loop"]["raw"], 2))
        self.assertEqual([p.read_bytes() for p in files], original)

    def test_pk_and_freeze_exclude_old_settled_and_stale_references(self):
        self.bank()
        self.submit(201)
        self.settle(200)
        for i in (3, 200, 201):
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.pk(i, 202)
        self.assertEqual(self.pk(202, 203)["n_candidates"], 2)
        with redirect_stdout(StringIO()):
            b.freeze(self.folder(3, 200, 201, 202), "M4e", False)
        frozen = t.load(t.DATA / "freeze-M4e.json")
        self.assertEqual([r["file"] for r in frozen["rows"] if r["status"] == "ok"], ["202.mp4"])
        self.assertEqual(frozen["reference_sha"], self.submit(202)["reference_sha"])
        self.assertNotEqual(frozen["bank_rows_sha"], fb._sha([[r["src"], r["op"], r["y"]] for r in self.meta["rows"]]))

    def test_mid_batch_settlement_prevents_freeze(self):
        self.bank()
        before = b._check_snapshot

        def changed(snapshot, modes):
            self.settle(201)
            before(snapshot, modes)

        with patch.object(b, "_check_snapshot", side_effect=changed), redirect_stdout(StringIO()), self.assertRaises(ValueError):
            b.freeze(self.folder(200), "M4e", False)
        self.assertFalse((t.DATA / "freeze-M4e.json").exists())

    def test_settled_cloud_candidate_rejected_before_submission(self):
        self.bank()
        self.settle(200)
        with patch.object(t, "submit", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                b.pk(self.folder(200, 201), ["F1y"], True, 1.5, 1.5)
            other = sample(Path("201.mp4"))
            other["video_sha16"] = feature(200)["vis"]
            with patch.object(t.m, "extract_local_2s", return_value=other), self.assertRaises(ValueError):
                b.pk(self.folder(201, 202), ["F1y"], True, 1.5, 1.5)

    def test_visual_cache_is_upgraded_without_touching_original(self):
        old = feature(2)
        old.pop("mem")
        cache = b.import_cache_path(old["src"], "M4e")
        t.write_once(cache, dict(recipe=t.RECIPE, f=old))
        original = cache.read_bytes()
        b.cache_one_video(Path("2.mp4"), "M4e")
        self.assertEqual(cache.read_bytes(), original)
        self.assertEqual(b._cached_features(cache), feature(2))
        self.assertEqual(b.cached_import_counts()["M4e"], 1)

    def test_old_cache_supplements_preserve_original_files(self):
        items = []
        vector = [1.] + [0.]*1023
        for i in range(5):
            old = feature(i)
            old.pop("mem")
            old.update(e=vector)
            if i % 2:
                old["q"] = dict.fromkeys(t.RULES["signs_q9"], 0.)
            cache = b.import_cache_path(old["src"], "F1y" if "q" in old else "noQ")
            t.write_once(cache, dict(recipe=t.RECIPE, f=old))
            original = cache.read_bytes()
            local = dict(feature(i), e=vector, speech=[0.3, 0.7])
            with patch.object(t, "ready", return_value=""), patch.object(t, "embed_only", return_value=local) as enc:
                for _ in range(2):
                    b.cache_one_video(Path(f"{i}.mp4"), "noQ", allow_network=False)
                self.assertEqual(enc.call_count, 1)
            self.assertEqual(cache.read_bytes(), original)
            items.append(dict(src=old["src"], actual_pct=30.))
        b.finalize_bank(items, "noQ")
        for i, row in enumerate(t.bank()):
            self.assertEqual(row["mem"], feature(i)["mem"])
            self.assertEqual(row["speech"], [0.3, 0.7])

    def test_embedding_only_cache_keeps_entire_bank_legacy(self):
        items = []
        for i in range(5):
            row = dict(feature(i), e=[1.] + [0.]*1023)
            if i:
                row["speech"] = [0.2, 0.3]
            t.write_once(b.import_cache_path(row["src"], "noQ"), dict(recipe=t.RECIPE, f=row))
            items.append(dict(src=row["src"], actual_pct=30.))
        b.finalize_bank(items, "noQ")
        self.assertTrue(all("mem" not in row and "e" in row for row in t.bank()))
