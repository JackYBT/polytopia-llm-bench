"""Common proof-carrying subscription pauses; generated replies are never re-asked."""
from __future__ import annotations

import math
import time
from typing import Callable, Any

from .budget import BudgetHold


class SubscriptionPause(BudgetHold):
    pause_series = True

    def __init__(self, message: str, *, pre_generation: bool = False,
                 generated: bool | None = None, reset_at: Any = None):
        super().__init__(message)
        self.generated = generated
        self.pre_generation = pre_generation is True and generated is False
        self.reset_at = reset_at if type(reset_at) in (int, float) and math.isfinite(reset_at) else None


def subscription_call(model: Any, call: Callable[[], dict]) -> dict:
    """Retry one unanswered request only after a qualified bounded reset waiter.

    Production has no default waiter: missing/unknown reset proof pauses the run.
    A supplied waiter must enforce maximum_seconds itself; the real controller
    watchdog remains independent. At most two reset waits per unanswered request.
    """
    for attempt in range(3):
        started = time.monotonic()
        try:
            return call()
        except SubscriptionPause as pause:
            waiter = getattr(model, 'await_subscription_reset', None)
            record = {'pre_generation': pause.pre_generation, 'generated': pause.generated,
                      'reset_at': pause.reset_at, 'attempt': attempt,
                      'disposition': 'abort_unproven_or_unqualified'}
            events = getattr(model, 'subscription_pause_events', None)
            if events is None:
                events = model.subscription_pause_events = []
            events.append(record)
            if not pause.pre_generation or pause.generated is not False or not callable(waiter) or attempt == 2:
                if getattr(model, 'on_subscription_pause', None):model.on_subscription_pause(dict(record))
                raise
            # A failed pre-generation attempt and reset wait consume no play time.
            before_wait = time.monotonic()
            resumed = waiter(pause, maximum_seconds=300)
            waited = time.monotonic() - before_wait
            elapsed = time.monotonic() - started
            model.infrastructure_pause_total = float(getattr(model, 'infrastructure_pause_total', 0)) + elapsed
            record.update(paused_seconds=elapsed, reset_wait_seconds=waited,
                          disposition='resumed_same_unanswered_request' if resumed is True and waited <= 300 else 'abort_reset_not_confirmed')
            if getattr(model, 'on_subscription_pause', None):model.on_subscription_pause(dict(record))
            if resumed is not True or waited > 300:raise
    raise AssertionError('bounded subscription retry exhausted')
