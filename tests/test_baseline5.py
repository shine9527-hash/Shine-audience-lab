import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/opening-2s/scripts'))
import unittest
from baseline5 import freeze,paired
T='2026-12-17T12:00:00+08:00'
def rows():
    return [dict(series='x',post=str(i),opening='h'+str(i),jump=10+i,verified_native_organic_same_cut=True,
                 published=f'2026-12-{i:02d}T12:00+08:00',captured=f'2026-12-{i+1:02d}T12:00+08:00',
                 entered=f'2026-12-{i+1:02d}T14:00+08:00') for i in range(1,7)]
def base(a):return freeze(a,'x',T,complete=True)
class Tests(unittest.TestCase):
    def test_reference(self):
        r=base(rows())
        self.assertEqual(r['mean_pct'],14)
        self.assertEqual(paired(r,19,20),5)
        self.assertEqual(paired(r,19,14),-5)
    def test_order(self):
        self.assertEqual(base(rows()),base(rows()[::-1]))
        a=rows();a[0]['entered']='2026-12-16T14:01+08:00'
        self.assertEqual(base(a),base(rows()))
    def test_incomplete(self):
        self.assertIsNone(freeze(rows(),'x',T)['mean_pct'])
        self.assertIsNone(base(rows()[:4])['mean_pct'])
    def test_do_not_skip_an_ineligible_post(self):
        for patch in [dict(captured='2026-12-07T13:00+08:00'),dict(captured='2026-12-07T11:59+08:00'),
                      dict(entered=T),dict(entered='2026-12-17T12:01+08:00'),dict(jump=True),dict(jump=101),
                      dict(jump=None),dict(opening='h2'),dict(post='3'),dict(verified_native_organic_same_cut=False)]:
            with self.subTest(patch=patch):
                a=rows();a[-1].update(patch)
                self.assertIsNone(base(a)['mean_pct'])
    def test_other_series_and_future(self):
        self.assertEqual(base(rows()+[dict(series='x',published=T),dict(series='y')]),base(rows()))
    def test_ambiguous(self):
        a=rows();a[0]['published']=a[1]['published']
        self.assertEqual(base(a)['reason'],'ordering_ambiguous')
    def test_missing_timezone(self):
        with self.assertRaises(ValueError):freeze(rows(),'x',T[:19],complete=True)
if __name__=='__main__':unittest.main()
