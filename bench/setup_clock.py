"""Exclude proven pre-request lane setup, never game inference or tool work."""
from contextlib import contextmanager
from functools import wraps
import time

LIMIT = 900.0


def begin_call(model):
    model._setup_wait = None
    model._setup_call_baseline = float(getattr(model, 'lane_setup_seconds', 0))


def record(model, phase, started, elapsed):
    if elapsed < 0 or elapsed > LIMIT + 1:
        raise RuntimeError('Unproven lane bootstrap duration')
    model.lane_setup_seconds = float(getattr(model, 'lane_setup_seconds', 0)) + elapsed
    model.infrastructure_pause_total = float(getattr(model, 'infrastructure_pause_total', 0)) + elapsed
    event = {'phase': phase, 'seconds': elapsed, 'started_epoch': started,
             'ended_epoch': started + elapsed, 'excluded_from_own_turn_wall': True,
             'authority': 'PRIMARY 2026-11-25 06:25', 'model_call_added': False}
    model.lane_setup_events = [*getattr(model, 'lane_setup_events', []), event]
    callback = getattr(model, 'on_lane_setup', None)
    if callback: callback(event)


@contextmanager
def setup_phase(model, phase):
    outer = getattr(model, '_setup_depth', 0) == 0
    model._setup_depth = getattr(model, '_setup_depth', 0) + 1
    if outer:
        model._setup_phase_started = time.monotonic()
        epoch = time.time()
    try:
        yield
    finally:
        model._setup_depth -= 1
        if outer:
            elapsed = time.monotonic() - model._setup_phase_started
            model._setup_phase_started = None
            record(model, phase, epoch, elapsed)


def prepare(phase, *, wait_for_init=False):
    def decorate(method):
        @wraps(method)
        def wrapped(model, *args, **kwargs):
            with setup_phase(model, phase):
                result = method(model, *args, **kwargs)
            if wait_for_init and not getattr(model, '_setup_depth', 0):
                model._setup_wait = (time.monotonic(), time.time())
            return result
        return wrapped
    return decorate


def finish_wait(model, *, ended_epoch=None):
    pending = getattr(model, '_setup_wait', None)
    if pending is None: return
    mono, epoch = pending
    elapsed = time.monotonic() - mono if ended_epoch is None else ended_epoch - epoch
    if elapsed < 0: raise RuntimeError('Native request predates CLI bootstrap')
    model._setup_wait = None
    record(model, 'CLI initialization before model request', epoch, elapsed)


def deadline(model, original):
    pending = getattr(model, '_setup_wait', None)
    phase = getattr(model, '_setup_phase_started', None)
    ongoing = time.monotonic() - pending[0] if pending else time.monotonic() - phase if phase is not None else 0
    if ongoing > LIMIT: raise RuntimeError('Lane bootstrap exceeded infrastructure deadline')
    return original + float(getattr(model, 'lane_setup_seconds', 0)) - float(getattr(model, '_setup_call_baseline', 0)) + ongoing
