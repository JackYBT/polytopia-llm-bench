import tempfile
from pathlib import Path
import unittest

from bench.budget import SharedBudget


class ComputeBoundTests(unittest.TestCase):
    def test_shrink_keeps_expense_pending_and_preserves_prior_bound(self):
        with tempfile.TemporaryDirectory()as d:
            w=SharedBudget(Path(d)/'w',20,{'api':17,'compute':2,'fees':1},stop_at=16)
            i=w.reserve('compute','.13')
            e={'containers_remaining':0,'max_containers':1,'wall_seconds_upper':100,'usd_per_second_upper':'.00002'}
            w.shrink_compute_bound(i,'.002',e)
            r=w.report()['attempts'][0]
            self.assertIsNone(r['charged_usd'])
            self.assertEqual(r['reservation_usd'],'0.002')
            self.assertEqual(r['meta']['prior_bound_usd'],'0.13')
            self.assertEqual(w.report()['pending_usd'],'0.002')

    def test_never_release_unknown_API_or_insufficient_compute_bound(self):
        with tempfile.TemporaryDirectory()as d:
            w=SharedBudget(Path(d)/'w',20,{'api':17,'compute':2,'fees':1},stop_at=16)
            a=w.reserve('api','.5');c=w.reserve('compute','.13')
            e={'containers_remaining':0,'max_containers':1,'wall_seconds_upper':100,'usd_per_second_upper':'.00002'}
            with self.assertRaises(ValueError):w.shrink_compute_bound(a,'.002',e)
            with self.assertRaises(ValueError):w.shrink_compute_bound(c,'.001',e)
            with self.assertRaises(ValueError):w.shrink_compute_bound(c,'.002',{**e,'containers_remaining':1})
            self.assertEqual(w.report()['pending_usd'],'0.63')


if __name__=='__main__':unittest.main()
