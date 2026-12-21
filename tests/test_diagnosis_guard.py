import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from personal import loop_memory as lm, mm_engine as mm, web


class TestDiagnosisGuard(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for p in (patch.object(web.t, 'DATA', self.root),
                  patch.dict(os.environ, {'GEMINI_API_KEY': '', 'ARK_API_KEY': '', 'DOUBAO_API_KEY': ''})):
            p.start()
            self.addCleanup(p.stop)
        self.h = SimpleNamespace(server=SimpleNamespace())
        self.scope = dict(account_scope='sample', track='other')
        self.items = [
            dict(opening_sha16=f'{i+1:016x}', confirmed_24h=True, actual_pct=22.37 + 10*i,
                 vec=[0.9 if i < 2 else 0.1]*18,
                 card_summary={'seen_0_2s': '两人举杯', 'heard_0_2s': '杯子碰响'})
            for i in range(4)]
        self.add()

    def add(self, **kwargs):
        options = dict(self.scope, tier='tier3_flagship', model_id='mock',
                       modality='native_video_audio_2s', source_has_audio=True,
                       bank_sha=None, items=self.items)
        return lm.import_history_references(self.root, **dict(options, **kwargs))

    def withdraw(self):
        ref = lm.reference_archive(self.root, 'sample', 'other')[-1]
        self.assertTrue(lm.reference_status(self.root, 'sample', 'other', [ref['revision']], withdraw=True))

    def dashboard(self, **kwargs):
        return lm.get_loop_dashboard(self.root, **dict(self.scope, **kwargs))['opening_diagnosis']

    def request(self, key='dummy', **opts):
        return web._diagnose_ai(self.h, dict(self.scope, **opts), key)

    def permit(self):
        res = self.request(preview=True)
        self.assertEqual(res['outbound_calls'], 0)
        return dict(preview_token=res['preview_token'], consent='diagnose-once')

    def test_scope_dedup_and_withdrawal(self):
        self.add()
        self.add(track='talk')
        self.add(account_scope='other')
        self.add(bank_sha='alternate', items=self.items[:2])
        self.assertEqual(self.dashboard()['n_total'], 4)
        self.assertEqual(self.dashboard()['cohort_count'], 2)
        self.assertEqual(self.dashboard(track=None)['n_total'], 0)
        token = self.permit()
        self.withdraw()
        self.assertEqual(self.dashboard()['n_total'], 3)
        self.assertFalse(self.dashboard()['ai_deep_available'])
        with patch.object(mm, '_http_post_json') as call:
            with self.assertRaises(web._HttpError):
                self.request(**token)
            call.assert_not_called()

    def test_no_key_unconfirmed_expired_wrong_scope(self):
        with patch.object(mm, '_http_post_json') as call:
            with self.assertRaisesRegex(ValueError, '设置'):
                self.request(key=None, preview=True)
            for opts in ({}, dict(preview='true'), dict(consent=True, preview_token='x')):
                with self.assertRaises(ValueError):
                    self.request(**opts)
            for change in (dict(track='talk'), dict(key='changed'), dict(tier='tier3_flagship')):
                with self.assertRaises(web._HttpError):
                    self.request(**self.permit(), **change)
            token = self.permit()
            with patch.object(web.time, 'monotonic', return_value=10**12):
                with self.assertRaises(web._HttpError):
                    self.request(**token)
            call.assert_not_called()

    def test_exact_preview_once_no_rates_or_ids(self):
        with patch.object(mm, '_http_post_json', return_value={
                'candidates': [{'content': {'parts': [{'text': '{"summary":"先给画面"}'}]}}]}) as call:
            res = self.request(preview=True)
            call.assert_not_called()
            approved = dict(consent='diagnose-once', preview_token=res['preview_token'])
            self.assertEqual(self.request(**approved)['outbound_calls'], 1)
            prompt = call.call_args.args[1]['contents'][0]['parts'][0]['text']
            self.assertIn(json.dumps(res['brief'], ensure_ascii=False), prompt)
            for code in ('22.37', '22.4', '000000', 'sample', 'actual_pct', 'bounce_2s_pct'):
                self.assertNotIn(code, prompt)
            with self.assertRaises(web._HttpError):
                self.request(**approved)
            call.assert_called_once()

    def test_competing_previews_and_inflight_withdrawal(self):
        entered, release = Event(), Event()

        def slow(*args, **kwargs):
            entered.set()
            release.wait(5)
            return {'summary': 'old'}

        first, second = self.permit(), self.permit()
        with patch.object(mm, 'call_ai_opening_diagnosis', side_effect=slow) as call, ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.request, **first)
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaises(web._HttpError) as busy:
                    self.request(**second)
                self.assertEqual(busy.exception.err_code, 'diagnosis_busy')
                with web.lock:
                    self.withdraw()
            finally:
                release.set()
            with self.assertRaises(web._HttpError) as stale:
                future.result(3)
            self.assertEqual(stale.exception.err_code, 'diagnosis_stale')
            call.assert_called_once()

    def test_timeout_no_retry(self):
        with patch.object(mm.urllib.request, 'urlopen', side_effect=TimeoutError('hidden')) as call:
            with self.assertRaises(web._HttpError) as e:
                self.request(**self.permit())
            self.assertEqual(e.exception.code, 504)
            self.assertNotIn('hidden', str(e.exception))
            call.assert_called_once()

    def test_small_spread_missing_vectors_and_tied_cut(self):
        for values in ([33], [33,34,35,36.999], [20,40,40,75], [20,21,22,23]):
            rows = [dict(item, actual_pct=v) for item, v in zip(self.items, values)]
            self.assertFalse(mm.build_account_opening_diagnosis_stdlib(rows)['ai_deep_available'])
        self.items[-1]['vec'][0] = float('nan')
        self.assertFalse(mm.build_account_opening_diagnosis_stdlib(self.items)['ai_deep_available'])

    def test_visual_only_and_unknown(self):
        for mod, src in [('vision_6frame_strip_no_audio', True), ('native_video_silent_2s', True),
                         ('native_video_audio_2s', 'false'), ('unknown', True)]:
            rows = [dict(item, modality=mod, source_has_audio=src,
                         card_summary={'heard_0_2s': '男声', 'seen_0_2s': '背景鼓点',
                                       'felt_first_reaction': '说教腔'}) for item in self.items]
            d = mm.build_account_opening_diagnosis_stdlib(rows)
            self.assertFalse(d['audio_dims_evaluated'])
            self.assertFalse(any(x['key'] in mm.AUDIO_ONLY_18D_KEYS | {'q_ad_preach_tone'}
                                 for x in d['good_patterns']))
            self.assertFalse(mm.diagnosis_brief(d)['good_examples'])
            with patch.object(mm, '_http_post_json', return_value={'choices': [
                    {'message': {'content': '{"summary":"响亮的掌声","next_actions":["换个配乐","放大画面"]}'}}]}):
                out = mm.call_ai_opening_diagnosis('dummy', provider='openai_compat', diagnosis=d)
                self.assertEqual(out['summary'], '')
                self.assertEqual(out['next_actions'], ['放大画面'])

    def test_both_counterexample_directions(self):
        for reverse in (True, False):
            rows = []
            for i, v in enumerate([1, 1, .1, 0, 0, .9]):
                vec = [.5]*18
                vec[mm.UNIVERSAL_18D_KEYS.index('q_clear_topic_1s')] = 1-v if reverse else v
                rows.append(dict(op16=f'{i:016x}', vec=vec, actual_pct=20+i*10))
            examples = mm.build_account_opening_diagnosis_stdlib(rows)['counterexamples']
            self.assertEqual(len(examples), 2)
            self.assertIn('反而偏高' if reverse else '反而偏低', examples[0]['note'])
            self.assertIn('其实偏低' if reverse else '其实偏高', examples[1]['note'])
