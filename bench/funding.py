"""Separate true cash from prepaid OpenAI credit; neither ledger can roll back.

One reservation touches one existing SharedBudget. A common file lock orders
hold checks/reservations across processes; no cross-database split reservation.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl

from .budget import BudgetHold


class FundingBudget:
    def __init__(self, cash, credit, *, native_credit: bool = False):
        self.cash, self.credit, self.native_credit = cash, credit, native_credit
        self.path, self.credit_path = cash.path, credit.path
        self.lock_path = cash.path.with_suffix('.funding.lock')

    @contextmanager
    def lock(self):
        with self.lock_path.open('a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try: yield
            finally: fcntl.flock(handle, fcntl.LOCK_UN)

    def _holds(self):
        for budget in (self.cash, self.credit):
            reason = budget.report()['hold']
            if reason: raise BudgetHold(reason)

    def reserve(self, category, amount, meta=None):
        with self.lock():
            self._holds()
            native = category == 'api' and self.native_credit
            budget = self.credit if native else self.cash
            identifier = budget.reserve(category, amount, meta)
            return ('credit:' if native else 'cash:') + identifier

    def _target(self, identifier):
        prefix, identifier = identifier.split(':', 1)
        if prefix not in ('cash', 'credit'): raise ValueError('funding reservation namespace required')
        return (self.cash if prefix == 'cash' else self.credit), identifier

    def settle(self, identifier, amount, generation=None):
        with self.lock():
            budget, raw = self._target(identifier)
            return budget.settle(raw, amount, generation)

    def uncertain(self, identifier, generation=None):
        with self.lock():
            budget, raw = self._target(identifier); budget.uncertain(raw, generation)
            self.cash.halt('uncertain request cost; funding review required')

    def halt(self, reason):
        with self.lock():
            self.cash.halt(reason); self.credit.halt(reason)

    def assert_recovered(self):
        with self.lock():
            self.cash.assert_recovered(); self.credit.assert_recovered()

    def register_session(self, *args, **kwargs):
        with self.lock():
            self.cash.register_session(*args, **kwargs); self.credit.register_session(*args, **kwargs)

    def shrink_compute_bound(self, identifier, amount, evidence):
        with self.lock():
            budget, raw = self._target(identifier)
            if budget is not self.cash: raise ValueError('compute always uses cash')
            return budget.shrink_compute_bound(raw, amount, evidence)

    def report(self):
        with self.lock():
            cash, credit = self.cash.report(), self.credit.report()
            return {**cash, 'hold': cash['hold'] or credit['hold'], 'credit_budget': credit,
                    'funding_mode': 'native_credit' if self.native_credit else 'cash'}
