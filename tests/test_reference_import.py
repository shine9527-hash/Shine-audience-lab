"""Offline HTTP and storage checks for the old-opening bridge."""
from __future__ import annotations
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import room
from personal import track, loop_memory as lm, mm_engine as mm


class ImportChecks(unittest.TestCase):
    def test_staged(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(track, 'DATA', Path(tmp) / 'data'), \
                patch.dict(os.environ, {'GEMINI_API_KEY': 'offline'}), \
                room.HTTPServer(('127.0.0.1', 0), room.Room) as srv:
            track.DATA.mkdir()
            srv.host = '127.0.0.1:' + str(srv.server_port)
            srv.db_path = Path(tmp) / 'test.sqlite'
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                def request(body, stage=False, endpoint="loop/import-reference"):
                    conn = http.client.HTTPConnection('127.0.0.1', srv.server_port, timeout=40)
                    headers = {'Origin': 'http://' + srv.host, 'X-Room': room.TOKEN}
                    if stage:
                        headers.update({'X-Fields': 'account_scope=qa&track=shop&ext=mp4',
                                        'Content-Type': 'application/octet-stream'})
                    else:
                        headers['Content-Type'] = 'application/json'
                    route = 'pk/stage' if stage else endpoint
                    conn.request('POST', '/personal/' + route,
                                 body=body if stage else json.dumps(body).encode(), headers=headers)
                    r = conn.getresponse()
                    result = (r.status, json.loads(r.read()))
                    conn.close()
                    return result

                sample = Path(__file__).resolve().parents[1] / 'examples' / 'rain.mp4'
                stage = request(sample.read_bytes(), True)[1]
                data = dict(account_scope='qa', track='shop', tier='tier3_flagship',
                            actual_pct=27.13, published_at_epoch=time.time() - 120000,
                            stage_id=stage['stage_id'])
                def fake(url, payload, headers, **kw):
                    packed = json.dumps(payload)
                    for k in ['rain.mp4', 'actual_pct', 'published_at_epoch', 'confirmed_24h', 'account_scope']:
                        self.assertNotIn(k, packed)
                    time.sleep(0.1)
                    result = {k: 5 for k in mm.UNIVERSAL_18D_KEYS}
                    return {'candidates': [{'content': {'parts': [{'text': json.dumps(result)}]}}]}
                with patch.object(mm, '_http_post_json', side_effect=fake) as outbound:
                    for change in [dict(actual_pct=True), dict(actual_pct=-0.001), dict(actual_pct=100.001),
                                   dict(published_at_epoch=None), dict(published_at_epoch=time.time()),
                                   dict(bank_sha='x'), dict(vec=[1]*18), dict(source_has_audio='false'),
                                   dict(account_scope='other'), dict(track='shop', stage_id='invalid')]:
                        self.assertGreaterEqual(request({**data, **change, 'dry_run': True})[0], 400)
                    undated = {k: v for k, v in data.items() if k != "published_at_epoch"}
                    for invalid in (False, None, 0, 1, "true", "false"):
                        self.assertEqual(request(dict(undated, confirmed_24h=invalid, dry_run=True))[0], 400)
                    self.assertEqual(request(dict(undated, dry_run=True))[0], 400)
                    self.assertEqual(request(dict(data, confirmed_24h=True, dry_run=True))[0], 400)
                    confirmed = dict(undated, confirmed_24h=True)
                    check = request(dict(confirmed, dry_run=True))[1]
                    self.assertEqual(check['outbound_calls'], 0)
                    self.assertEqual(request(dict(data, consent="import-old-opening",
                                                  preview_token=check["preview_token"]))[0], 409)
                    pre = request(dict(data, dry_run=True))[1]
                    self.assertEqual(pre['max_requests'], 1)
                    self.assertEqual(pre['outbound_calls'], 0)
                    consent = dict(data, consent='import-old-opening', preview_token=pre['preview_token'])
                    for change in [dict(consent=False), dict(preview_token='missing'), dict(track='other'),
                                   dict(tier='tier1_local'), dict(actual_pct=27), dict(published_at_epoch=1)]:
                        self.assertEqual(request({**consent, **change})[0], 409)
                    self.assertEqual(outbound.call_count, 0)
                    pre2 = request(dict(data, dry_run=True))[1]
                    other = dict(consent, preview_token=pre2['preview_token'])
                    with concurrent.futures.ThreadPoolExecutor(2) as pool:
                        pair = list(pool.map(request, [consent, other]))
                    self.assertEqual(sum(x[0] == 200 for x in pair), 1, pair)
                    self.assertEqual(request(consent)[0], 410)
                    self.assertEqual(outbound.call_count, 1)
                    self.assertEqual(len(lm.load_ledger(track.DATA)['imported_references']), 1)
                    self.assertFalse(lm.load_ledger(track.DATA)['records'])
                    new_stage = request((sample.parent / 'ridge.mp4').read_bytes(), True)[1]
                    confirmed["stage_id"] = new_stage["stage_id"]
                    check = request(dict(confirmed, dry_run=True))[1]
                    self.assertEqual(outbound.call_count, 1)
                    ready = dict(confirmed, consent="import-old-opening", preview_token=check["preview_token"])
                    self.assertEqual(request(dict(ready, confirmed_24h=False))[0], 400)
                    self.assertEqual(request(dict(ready, actual_pct=13))[0], 409)
                    self.assertEqual(outbound.call_count, 1)
                    status, saved = request(ready)
                    self.assertEqual(status, 200, saved)
                    self.assertEqual(saved["imported_count"], 1)
                    self.assertEqual(saved["total_settled_24h_official"], 0)
                    self.assertEqual(request(ready)[0], 410)
                    self.assertEqual(outbound.call_count, 2)
                    ledger = lm.load_ledger(track.DATA)
                    self.assertFalse(ledger["records"])
                    self.assertIsNone(ledger["imported_references"][-1]["published_at_epoch"])
                    self.assertTrue(ledger["imported_references"][-1]["confirmed_24h"])
                    cfg = dict(account_scope="qa", track="shop")
                    def archive(**changes):
                        return request({**cfg, "include_references": True, **changes}, endpoint="loop/dashboard")
                    self.assertNotIn("references", request(cfg, endpoint="loop/dashboard")[1])
                    self.assertEqual(archive(track=None)[0], 400)
                    self.assertEqual(archive(account_scope="second")[1]["references"], [])
                    self.assertEqual(archive(track="talk")[1]["references"], [])
                    rows = archive()[1]["references"]
                    self.assertEqual(len(rows), 2)
                    self.assertEqual(set(rows[0]), {"tier","op16","source_has_audio","imported_at",
                                                    "corrected_at","revision","actual_pct"})
                    def change(**fields):
                        return request({**cfg, "consent":"correct-reference", "revision":rows[0]["revision"],
                                        "actual_pct":72, **fields}, endpoint="loop/correct-reference")
                    for field in [dict(actual_pct=True), dict(actual_pct=-1), dict(actual_pct=101),
                                  dict(actual_pct="72"), dict(consent=False), dict(vec=[])]:
                        self.assertEqual(change(**field)[0], 400)
                    self.assertEqual(change(track="talk")[0], 409)
                    self.assertEqual(change(account_scope="wrong")[0], 409)
                    self.assertTrue(change()[1]["updated"])
                    self.assertEqual(change(actual_pct=13)[0], 409)
                    after = archive()[1]["references"]
                    self.assertEqual(after[0]["actual_pct"], 72)
                    def status(**kw):
                        return request({**cfg,"action":"withdraw","revisions":[after[0]["revision"]],**kw},
                                       endpoint="loop/reference-status")
                    self.assertEqual(status(account_scope="another")[0],409)
                    self.assertEqual(status(track="other")[0],409)
                    self.assertEqual(status(revisions=[after[0]["revision"],"stale"])[0],409)
                    self.assertEqual(status(revisions=[after[0]["revision"]]*2)[0],400)
                    self.assertEqual(status()[0],200)
                    self.assertEqual(status()[0],409)
                    result=archive()[1]
                    self.assertEqual(result["imported_unique_openings"],1)
                    self.assertEqual(result["references"],[rows[1]])
                    self.assertEqual(result["withdrawn"][0]["actual_pct"],72)
                    self.assertEqual(len(lm.load_settled_mm_history(track.DATA, **cfg, dim=0)),1)
                    self.assertEqual(status(action="restore",revisions=[result["withdrawn"][0]["revision"]])[0],200)
                    self.assertEqual(archive()[1]["imported_unique_openings"],2)
                    self.assertEqual(status()[0],409)
                    self.assertEqual(after[1], rows[1])
                    self.assertEqual(outbound.call_count, 2)
                    self.assertEqual(lm.load_ledger(track.DATA)["records"], ledger["records"])
            finally:
                srv.shutdown()
                th.join(3)


    def test_confirmed_history_order_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scope = dict(account_scope="demo", track="talk", tier="tier1_local",
                         model_id="local", modality="local_strict_2s_slice",
                         source_has_audio=True, bank_sha=None)
            def load(**kw):
                return lm.load_settled_mm_history(root, **{**scope, **kw}, dim=0)
            def add(*items):
                return lm.import_history_references(root, **scope, items=list(items))
            base = dict(actual_pct=35, opening_sha16="f"*16)
            for invalid in (None, False, 1, "true"):
                with self.assertRaises(ValueError):
                    add(dict(base, confirmed_24h=invalid))
            with self.assertRaises(ValueError):
                add(dict(base, confirmed_24h=True, published_at_epoch=1))
            older = dict(base, opening_sha16="a"*16, published_at_epoch=100)
            newer = dict(base, opening_sha16="b"*16, published_at_epoch=200)
            first = dict(base, confirmed_24h=True)
            second = dict(first, opening_sha16="c"*16)
            add(newer, first, older, second)
            self.assertEqual(add(first)["skipped_duplicate_count"], 1)
            self.assertEqual([x["op16"][0] for x in load()], list("fcab"))
            self.assertEqual([x["published_at_epoch"] for x in load()], [None, None, 100, 200])
            self.assertEqual(len(load(exclude_opening=first["opening_sha16"])), 3)
            self.assertFalse(load(account_scope="other"))
            self.assertFalse(load(include_imported_refs=False))
            self.assertFalse(lm.load_ledger(root)["records"])


class PlanChecks(unittest.TestCase):
    def test_choice_requires_server_pair_and_never_scores_a_win(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            cfg=dict(account_scope='creator', track='shop')
            now=time.time()-96000
            pair=lm.record_pk_evidence(root, **cfg, opening_a='a'*16, opening_b='b'*16,
                model_id='test',bank_sha=None,verdict_payload={},now_epoch=now)['record']
            def send(**fields):
                return lm.follow_pk(root,{**cfg,'action':'choose','pk_id':pair['pk_id'],
                                      'revision':0,'op':'b'*16,**fields})
            for bad in [dict(account_scope='other'),dict(track='talk'),dict(pk_id='x'),dict(op='c'*16)]:
                self.assertIsNone(send(**bad))
            for bad in [dict(revision=True),dict(winner='A'),dict(action='win')]:
                with self.assertRaises(ValueError):
                    send(**bad)
            self.assertEqual(send()['revision'],1)
            self.assertIsNone(send())
            self.assertEqual(send(revision=1,action='cancel')['op'],'')
            self.assertEqual(send(revision=2,op='a'*16)['revision'],3)
            args=dict(action='settle',revision=3,actual_pct=0,published_at_epoch=now+5,
                      observed_at_epoch=now+5+90000)
            self.assertIsNone(send(**args))
            args['op']='a'*16
            for bad in [dict(actual_pct=False),dict(actual_pct=float('nan')),dict(actual_pct=101),
                        dict(published_at_epoch=now-1),dict(observed_at_epoch=time.time()+90000),
                        dict(observed_at_epoch=now+5+86399)]:
                with self.assertRaises(ValueError):
                    send(**{**args,**bad})
            self.assertFalse(send(**args)['late'])
            self.assertIsNone(send(**args))
            self.assertIsNone(send(revision=4,action='cancel',op='a'*16))
            self.assertEqual(lm.pk_plans(root,'creator','shop')[0]['actual_pct'],0)
            self.assertFalse(lm.pk_plans(root,'creator','talk'))
            self.assertFalse(lm.pk_plans(root,'else','shop'))
            self.assertEqual(lm.load_ledger(root)['pk_evidence'],[pair])
            self.assertFalse(lm.load_ledger(root)['records'])
            self.assertEqual(lm.get_loop_dashboard(root,**cfg)['total_settled_24h_official'],0)

    def test_duplicate_publication(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            cfg=dict(account_scope='demo',track='shop')
            now=time.time()-96000
            for i in ('b','c'):
                rec=lm.record_pk_evidence(root,**cfg,opening_a='a'*16,opening_b=i*16,
                    model_id='test',bank_sha=None,verdict_payload={},now_epoch=now)['record']
                plan=dict(**cfg,pk_id=rec['pk_id'],op='a'*16,action='choose',revision=0)
                lm.follow_pk(root,plan)
                settle=dict(plan,action='settle',revision=1,published_at_epoch=now+5,observed_at_epoch=now+87000,actual_pct=22.37)
                if i=='c':
                    with self.assertRaises(ValueError):
                        lm.follow_pk(root,dict(settle,actual_pct=80.21))
                self.assertEqual(lm.follow_pk(root,settle)['actual_pct'],22.37)
            self.assertEqual(len(lm.load_ledger(root)['records']),0)

    @unittest.skipUnless(__import__('shutil').which('ffmpeg') and __import__('shutil').which('ffprobe'), 'requires FFmpeg')
    def test_signal_in_outgoing_audio(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            for expected,delay,sound in [('no_stream',0,None),('silent',0,'anullsrc=r=16000:cl=mono:d=1'),('outside_window',2.25,'sine=d=0.6'),('signal',0,'sine=d=1')]:
                src=Path(td)/(expected+'.mkv')
                stream=['-itsoffset',str(delay),'-f','lavfi','-i',sound] if sound else []
                subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','color=white:s=128x128:r=25:d=3',*stream,'-c:v','libx264','-c:a','pcm_s16le',str(src)],check=True)
                r=mm.slice_strict_2s_mp4(src,src.with_suffix('.mp4'))
                self.assertEqual(r['audio_state'],expected)
                self.assertEqual(r['has_audio'],expected=='signal')
        self.assertNotEqual(mm.PK_PROTOCOL_VERSION,'pk-swapped-v3')
