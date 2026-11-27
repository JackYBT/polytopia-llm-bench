import tempfile
from pathlib import Path
import unittest

from bench.budget import BudgetHold, SharedBudget
from bench.funding import FundingBudget


class FundingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();root=Path(self.temp.name)
        self.cash=SharedBudget(root/'cash.sqlite',15,{'api':13.5,'compute':.7,'fees':.8},stop_at=12)
        self.credit=SharedBudget(root/'credit.sqlite',75,{'api':75},stop_at=60)
        self.native=FundingBudget(self.cash,self.credit,native_credit=True)
        self.router=FundingBudget(self.cash,self.credit)
    def tearDown(self):self.temp.cleanup()

    def test_native_credit_and_compute_cannot_charge_the_wrong_ledger(self):
        api=self.native.reserve('api',10);self.native.settle(api,4,'offline-credit')
        python=self.native.reserve('compute','.2');self.native.settle(python,'.1')
        self.assertEqual(self.cash.report()['charged_usd'],'0.1')
        self.assertEqual(self.credit.report()['charged_usd'],'4')
        paid=self.router.reserve('api',1);self.router.settle(paid,'.5')
        self.assertEqual(self.cash.report()['charged_usd'],'0.6')
        self.assertEqual(self.credit.report()['charged_usd'],'4')

    def test_shared_cash_stop_and_credit_stop_bind_every_adapter(self):
        self.router.reserve('api',11)
        with self.assertRaises(BudgetHold):self.router.reserve('api',2)
        self.native.reserve('api',59)
        with self.assertRaises(BudgetHold):self.native.reserve('api',2)
        self.assertEqual(self.cash.report()['charged_usd'],'0')
        self.assertEqual(self.credit.report()['charged_usd'],'0')

    def test_uncertain_credit_halts_paid_cash_and_never_releases_it(self):
        identifier=self.native.reserve('api',1)
        self.native.uncertain(identifier,'offline-unknown')
        with self.assertRaises(BudgetHold):self.router.reserve('api',1)
        with self.assertRaises(BudgetHold):self.native.reserve('compute','.01')
        self.assertEqual(self.credit.report()['pending_usd'],'1')
        self.assertIsNotNone(self.cash.report()['hold'])

    def test_namespace_and_ledger_caps_survive_reopening(self):
        identifier=self.native.reserve('api',1)
        with self.assertRaises(ValueError):self.native.settle(identifier.split(':')[1],0)
        recreated=FundingBudget(self.cash,self.credit,native_credit=True)
        recreated.settle(identifier,'.5')
        self.assertEqual(recreated.report()['credit_budget']['charged_usd'],'0.5')
        self.assertEqual(recreated.report()['charged_usd'],'0')
