"""Cross-process and accounting checks. Synthetic fixtures, temporary DB, no API."""
import datetime as dt
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if len(sys.argv)>1 and Path(sys.argv[1]).is_dir():
    ROOT = Path(sys.argv.pop(1)).resolve()
S = ROOT / 'skills/opening-2s/scripts'
sys.path.insert(0, str(S))
import opening as o

class Release(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.db=Path(t.name)/"新 用户.sqlite"
        self.movie=ROOT/"examples/two.mp4"
        self.c=sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.execute("CREATE TABLE log(key TEXT PRIMARY KEY,kind TEXT,payload TEXT)")
        self.t=dt.datetime(2026,1,1,tzinfo=dt.timezone.utc)
        self.ev=dict(source="f"*64,opening="e"*64,x=[1,2,3,4])
    def cli(self,*args):
        return subprocess.run([sys.executable,'-B','-X','utf8',str(S/'opening.py'),
             '--series','abc','--db',str(self.db),*args],capture_output=True,encoding='utf8')
    def preview(self):
        return json.loads(self.cli('predict',str(self.movie),'--preview').stdout)
    def test_empty_first_lock_survives_process(self):
        a=self.preview()
        result=self.cli('lock-preview',a['preview_token'])
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIsNone(json.loads(result.stdout)['human_guess_pct'])
        self.assertNotEqual(self.cli('lock-preview',a['preview_token']).returncode,0)
    def test_no_backfill_after_empty_first_reveal(self):
        self.preview()
        r=json.loads(self.cli('predict',str(self.movie),'--human-guess','55').stdout)
        self.assertIsNone(r['human_guess_pct'])
        self.assertEqual(r['practice_guess_pct'],55)
    def test_demo_has_no_personal_db(self):
        r=subprocess.run([sys.executable,'-B','-X','utf8',str(S/'opening.py'),'--db',str(self.db),
          '--series','sample','predict',str(self.movie),'--preview','--human-guess','41'],capture_output=True)
        self.assertEqual(r.returncode,0)
        self.assertFalse(self.db.exists())
    def test_changed_preview_rejected(self):
        r=o.predict(self.c,'abc',self.ev,self.t,True,human_guess=37)
        raw=self.c.execute("select payload from previews").fetchone()[0]
        self.c.execute("update previews set payload=?",(o.compact(dict(json.loads(raw),primary=0)),))
        with self.assertRaises(ValueError):
            o.lock_from_preview(self.c,'abc',r['preview_token'],self.t)
    def test_other_model_settled_after_preview(self):
        for i in range(6):
            past=self.t-dt.timedelta(days=20-i*2)
            k=o.archive(self.c,'prediction',dict(kind='prediction',model='previous',series='abc',source=str(i),opening=str(i),at=past.isoformat(),primary=36))
            if i==5:
                r=o.predict(self.c,'abc',self.ev,self.t,True)
            o.archive(self.c,'result',dict(kind='result',card=k,actual=20+i,post=str(i),published=(past+dt.timedelta(seconds=10)).isoformat(),
                      captured=(past+dt.timedelta(days=1,seconds=10)).isoformat(),entered=(self.t+dt.timedelta(seconds=i-4)).isoformat()))
        self.assertEqual(r['recent5_settled_mean_pct'],22.0)
        with self.assertRaises(ValueError):
            o.lock_from_preview(self.c,'abc',r['preview_token'],self.t+dt.timedelta(seconds=3))
    def test_model_select_should_not_reuse_another_id(self):
        import semantic
        cli=[str(S/'opening.py'),'--series','abc','--db',str(self.db),'predict',str(self.movie),'--semantic','--allow-external-api','--semantic-provider','gemini']
        ev=o.inspect_opening(self.movie)
        calls=[]
        def fake(*a,model_id,**kw):
            calls.append(model_id)
            return dict(ev,semantic_pct=30,model=model_id,model_version="mock",recognized_known_work=False)
        import contextlib,io
        with patch.object(semantic,'run_semantic_challenger',side_effect=fake),contextlib.redirect_stdout(io.StringIO()):
            with patch.object(sys,'argv',cli+['--semantic-model','A','--preview']):o.main()
            with patch.object(sys,'argv',cli+['--semantic-model','B']):o.main()
        self.assertEqual(calls,['A','B'])
    def test_sensitivity_single_best_case(self):
        # One large win reverses the aggregate. Every value is an absolute error.
        r=o.paired_report([(0,10),(4,2),(6,4),(1,1)])
        self.assertEqual((r['n'],r['wins'],r['ties'],r['over_5pp']),(4,1,1,1))
        self.assertEqual((r['gain_pp'],r['gain_without_best_pp']),(1.5,-1.333))
        self.assertEqual(o.paired_report([]),{'n':0})
        self.assertIsNone(o.paired_report([(4,2)])['gain_without_best_pp'])
    def test_strict_history_pending_release(self):
        o.predict(self.c,'abc',dict(self.ev,source='x',opening='y'),self.t)
        r=o.predict(self.c,'abc',self.ev,self.t,True,complete_release_history=True)
        self.assertEqual(r['baseline5_reason'],'release_history_unverified')
    def test_timeline_only_uses_opening(self):
        a,b=[o.inspect_opening(ROOT/'examples'/file) for file in ('A.mkv','B.mkv')]
        self.assertNotEqual(a['source'],b['source'])
        self.assertEqual(a['timeline'],b['timeline'])
        self.assertEqual([row['start_s'] for row in a['timeline']],[0,.5,1,1.5])
        r=o.predict(self.c,'abc',a,self.t,True)
        locked=o.lock_from_preview(self.c,'abc',r['preview_token'],self.t)
        self.assertEqual(locked['timeline'],a['timeline'])
    def test_first_time_help(self):
        self.assertIn("[24h, 25h)", " ".join(self.cli('settle','--help').stdout.split()))
    def test_attached_pic_cover_stream_accepted_and_identical(self):
        # Jianying/mobile exports often embed a cover JPEG as a 2nd video stream (attached_pic).
        src_v = ROOT / 'examples/two.mp4'
        td = self.db.parent
        cover = td / 'cover.jpg'
        with_cover = td / 'with_cover.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=blue:s=64x64:d=0.1',
                        '-frames:v', '1', str(cover)], check=True)
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(src_v), '-i', str(cover),
                        '-map', '0:v:0', '-map', '0:a:0?', '-map', '1:v:0',
                        '-c', 'copy', '-disposition:v:1', 'attached_pic', str(with_cover)], check=True)
        base_ev = o.inspect_opening(src_v)
        cov_ev = o.inspect_opening(with_cover)
        self.assertEqual(base_ev['opening'], cov_ev['opening'])
        self.assertEqual(base_ev['x'], cov_ev['x'])
        sys.path.insert(0, str(ROOT))
        import room
        clip_bytes = room.screening_clip(with_cover)
        self.assertTrue(len(clip_bytes) > 1000)
    def test_semantic_errors_translated_to_readable_chinese_value_error(self):
        import os, semantic as sem
        src_v = ROOT / 'examples/two.mp4'
        with self.assertRaisesRegex(ValueError, '模型名格式无效'):
            sem.run_semantic_challenger(src_v, allow_external_api=True, model_id='bad model/name')
        with patch.dict(os.environ, {'GEMINI_API_KEY': ''}, clear=False):
            with self.assertRaisesRegex(ValueError, 'GEMINI_API_KEY'):
                sem.run_semantic_challenger(src_v, allow_external_api=True, model_id='gemini-4-hydrogen')
        class FakeClient:
            class models:
                @staticmethod
                def generate_content(**kw):
                    raise RuntimeError('404 NOT_FOUND model not found')
        fake_types = type('T', (), {
            'Part': type('P', (), {'from_bytes': staticmethod(lambda **kw: kw)}),
            'GenerateContentConfig': lambda **kw: kw,
        })
        fake_genai = type('G', (), {'Client': lambda api_key, **options: FakeClient(), 'types': fake_types})
        fake_google = type('Google', (), {'genai': fake_genai})
        with patch.dict(os.environ, {'GEMINI_API_KEY': 'dummy-key'}, clear=False), \
             patch.dict(sys.modules, {'google': fake_google, 'google.genai': fake_genai, 'google.genai.types': fake_types}):
            with self.assertRaisesRegex(ValueError, '不可用或账号无权限'):
                sem.run_semantic_challenger(src_v, allow_external_api=True, model_id='gemini-nonexistent')
    def test_edit_tips_differentiated(self):
        tips = {
            o._edit_rule_tip([0.2, 5.0, 35.0, 8.0]),
            o._edit_rule_tip([2.5, 5.0, 35.0, 2.0]),
            o._edit_rule_tip([2.5, 5.0, 15.0, 8.0]),
            o._edit_rule_tip([8.0, 10.0, 35.0, 8.0]),
            o._edit_rule_tip([2.5, 5.0, 35.0, 8.0]),
        }
        self.assertEqual(len(tips), 5)
    def test_doubao_and_deepseek_zero_dep_vision_and_ssrf_guard(self):
        import io, os, urllib.request, semantic as sem
        src_v = ROOT / 'examples/two.mp4'
        # SSRF guard: reject plain http remote, file://, and private metadata IP; allow loopback & https
        for bad_url in ('http://evil.example.com/v1', 'file:///etc/passwd', 'https://169.254.169.254/v1'):
            with self.assertRaises(ValueError):
                sem.validate_base_url(bad_url)
        self.assertEqual(sem.validate_base_url('http://127.0.0.1:11434/v1/'), 'http://127.0.0.1:11434/v1')
        self.assertEqual(sem.validate_base_url('https://ark.cn-beijing.volces.com/api/v3/'), 'https://ark.cn-beijing.volces.com/api/v3')

        captured_reqs = []
        fake_reply = json.dumps({
            'model': 'stub-vision-v1',
            'choices': [{
                'message': {
                    'content': json.dumps({
                        'recognized_known_work': False,
                        'atomic_signals': {k: 1 for k in (*sem.ATOMIC_HOOK_KEYS, *sem.ATOMIC_RISK_KEYS)},
                        'viewer_seats': [
                            {'id': sid, 'role': 'x', 'choice_s1': 'stay', 'choice_s2': 'stay', 'action': 'stay',
                             'moment_s': None, 'saw_or_heard': 's', 'feeling': 'f', 'p_leave_s1': 30, 'p_leave_s2_given_s1': 20}
                            for sid in sem.SEAT_IDS_5
                        ],
                        'viewer_gut': {'impulse': 'hesitate', 'impulse_moment_s': 0.7},
                        'grounded_observation': {'seen_fact': '0.0-1.0s 数字倒计时', 'heard_fact': 'HALLUCINATED_AUDIO'},
                        'edit_diagnosis': {'viewer_evidence': '0.4s 画面静态', 'minimum_edit': '前置动作', 'possible_tradeoff': '节奏更急'},
                        'confidence': 'high',
                    }, ensure_ascii=False)
                }
            }]
        }).encode('utf8')

        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, limit): return fake_reply[:limit]

        def fake_urlopen(req, timeout=90):
            captured_reqs.append((req.full_url, req.get_header('Authorization'), json.loads(req.data.decode('utf8'))))
            return FakeResp()

        with patch.dict(os.environ, {'ARK_API_KEY': 'ark-test-k', 'DEEPSEEK_API_KEY': 'ds-test-k'}, clear=False), \
             patch.object(sem, '_post', side_effect=fake_urlopen):
            r_db = sem.run_semantic_challenger(src_v, allow_external_api=True, provider='doubao', model_id='ep-test-01', protocol='single_pass')
            r_ds = sem.run_semantic_challenger(src_v, allow_external_api=True, provider='deepseek', model_id='deepseek-flash', protocol='single_pass')

        self.assertEqual(r_db['provider'], 'doubao')
        self.assertEqual(r_ds['provider'], 'deepseek')
        self.assertEqual(r_db['input_modality'], 'frames_6_plus_audio_probe')
        self.assertEqual(r_ds['input_modality'], 'frames_6_plus_audio_probe')
        # Vision-only providers MUST force heard_fact == "" even if model hallucinates audio!
        self.assertEqual(r_db['heard_fact'], '')
        self.assertEqual(r_ds['heard_fact'], '')
        # Same media opening hash, different provider request manifests
        self.assertEqual(r_db['opening_media_sha256'], r_ds['opening_media_sha256'])
        self.assertNotEqual(r_db['request_manifest_sha256'], r_ds['request_manifest_sha256'])
        # Verify 6 image_url frames sent to Ark & DeepSeek endpoints
        self.assertTrue(captured_reqs[0][0].startswith('https://ark.cn-beijing.volces.com/api/v3/chat/completions'))
        self.assertTrue(captured_reqs[1][0].startswith('https://api.deepseek.com/v1/chat/completions'))
        img_parts = [p for p in captured_reqs[0][2]['messages'][0]['content'] if p.get('type') == 'image_url']
        self.assertEqual(len(img_parts), 6)
if __name__=='__main__':
    unittest.main()
