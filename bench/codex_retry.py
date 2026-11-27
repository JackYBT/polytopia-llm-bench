"""Bounded, content-free app-server retry evidence; never retries a model itself."""
from __future__ import annotations

import copy
import hashlib
import math
import time

MAX_RETRIES = 4                       # common A2 bank: one initial send + four retries
MAX_EVENTS = 8
RETRY_STATUSES = {500, 502, 503, 504}
KINDS = {'httpConnectionFailed', 'responseStreamConnectionFailed',
         'responseStreamDisconnected', 'responseTooManyFailedAttempts',
         'usageLimitExceeded', 'rateLimitExceeded', 'unauthorized',
         'contextWindowExceeded', 'sessionBudgetExceeded', 'serverOverloaded',
         'internalServerError', 'badRequest', 'other'}


def error_fields(params: dict) -> tuple[str, int | None, bool]:
    error = params.get('error')
    if not isinstance(error, dict) or not isinstance(error.get('message'), str):
        return 'unknown', None, params.get('willRetry') is True
    info = error.get('codexErrorInfo') if isinstance(error, dict) else None
    kind, status = 'unknown', None
    if isinstance(info, str) and info in KINDS:
        kind = info
    elif isinstance(info, dict) and len(info) == 1:
        name, detail = next(iter(info.items()))
        if name in KINDS and isinstance(detail, dict) and set(detail) <= {'httpStatusCode'}:
            kind = name
            value = detail.get('httpStatusCode')
            if type(value) is int and 100 <= value <= 599:
                status = value
    return kind, status, params.get('willRetry') is True


class RetryAudit:
    def __init__(self, call_index: int):
        self.call_index = call_index
        self.events: list[dict] = []
        self.total_retries = 0
        self.response_completions = 0
        self.output_seen = False
        self.generation_seen = False
        self.response_sha256: str | None = None
        self.overflow = False
        self.thread_sha256=None;self.turn_sha256=None
        self.identity_failure=False;self.foreign_notifications=0
        self.started = time.monotonic()

    def bind(self,thread_id,turn_id):
        if not isinstance(thread_id,str)or not thread_id or not isinstance(turn_id,str)or not turn_id:
            raise ValueError('exact requested thread and turn required')
        self.thread_sha256=hashlib.sha256(thread_id.encode()).hexdigest()
        self.turn_sha256=hashlib.sha256(turn_id.encode()).hexdigest()

    def observe(self, method: str, params: dict) -> None:
        if method == 'rawResponse/completed':
            self.response_completions += 1
            identifier = params.get('responseId')
            if isinstance(identifier, str) and identifier:
                self.generation_seen = True
                self.response_sha256 = hashlib.sha256(identifier.encode()).hexdigest()
        elif method.startswith(('rawResponse/', 'rawResponseItem/', 'item/')):
            self.output_seen = True
        # Presence alone is retained, never an identifier or any event content.
        if any(params.get(name) is not None for name in ('responseId', 'generationId')):
            self.generation_seen = True

    def error(self, params: dict) -> dict:
        kind, status, retry = error_fields(params)
        error = params.get('error')
        explicit_generation = any(params.get(k) is not None for k in ('responseId', 'generationId', 'response_id', 'generation_id'))
        if isinstance(error, dict):
            explicit_generation |= any(error.get(k) is not None for k in ('responseId', 'generationId', 'response_id', 'generation_id'))
        if explicit_generation:
            self.generation_seen = True
        self.total_retries += int(retry)
        phase = ('after_response' if self.response_completions else
                 'partial_output' if self.output_seen or self.generation_seen else 'before_response')
        elapsed = time.monotonic() - self.started
        event = {'call_index': self.call_index, 'retry_index': self.total_retries,
                 'will_retry': retry, 'kind': kind, 'http_status': status,
                 'phase': phase, 'generation_present': self.generation_seen,
                 'response_completions': self.response_completions,
                 'elapsed_seconds': round(min(1e6, max(0, elapsed)), 3) if math.isfinite(elapsed) else 1e6,
                 'eligible': retry and kind == 'httpConnectionFailed'
                     and status in RETRY_STATUSES and phase == 'before_response'
                     and self.total_retries <= MAX_RETRIES}
        if len(self.events) >= MAX_EVENTS:
            self.overflow = True
            event['eligible'] = False
        else:
            self.events.append(event)
        return copy.deepcopy(event)

    def proof(self) -> dict:
        return {'version': 1, 'call_index': self.call_index,
                'events': copy.deepcopy(self.events), 'total_retries': self.total_retries,
                'response_completions': self.response_completions,
                'response_sha256': self.response_sha256, 'overflow': self.overflow,
                'thread_sha256':self.thread_sha256,'turn_sha256':self.turn_sha256,
                'identity_failure':self.identity_failure,'foreign_notifications':self.foreign_notifications,
                'qualified': not self.identity_failure and self.thread_sha256 is not None and self.turn_sha256 is not None
                    and not self.overflow and self.total_retries <= MAX_RETRIES
                    and all(e['eligible'] for e in self.events)
                    and self.response_completions == 1 and self.response_sha256 is not None}


def guard(model, reply: dict) -> dict:
    """Fail closed for old counters, incomplete evidence or unexposed follow-ups."""
    if getattr(model, 'extra_backend_requests', 0):
        return {'qualified': False, 'reason': 'extra_backend_request'}
    attempts = getattr(model, 'attempts', [])
    proof = attempts[-1].get('retry_audit') if attempts else None
    lifetime = getattr(model, 'transport_retries', 0)
    if proof is None:
        return {'qualified': lifetime == 0, 'reason': 'legacy_no_retry' if lifetime == 0 else 'missing_retry_evidence'}
    try:
        count = proof['total_retries']
        events = proof['events']
        before, after = proof['lifetime_before'], proof['lifetime_after']
        identifier = reply['id']
        target=model._retry_target
        valid = (proof['version'] == 1 and proof['qualified'] is True and proof['overflow'] is False
                 and proof['identity_failure']is False and isinstance(target,tuple)and len(target)==2
                 and proof['thread_sha256']==hashlib.sha256(target[0].encode()).hexdigest()
                 and proof['turn_sha256']==hashlib.sha256(target[1].encode()).hexdigest()
                 and type(count) is int and 0 <= count <= MAX_RETRIES
                 and type(before) is int and type(after) is int and 0 <= before <= after
                 and after == lifetime and after - before == count
                 and proof['call_index'] == model.requests and attempts[-1]['generation_id'] == identifier
                 and isinstance(identifier, str) and bool(identifier)
                 and proof['response_sha256'] == hashlib.sha256(identifier.encode()).hexdigest()
                 and proof['response_completions'] == 1 and len(events) == count
                 and all(e['eligible'] is True and e['will_retry'] is True
                         and e['kind'] == 'httpConnectionFailed' and type(e['http_status']) is int
                         and e['http_status'] in RETRY_STATUSES and e['phase'] == 'before_response'
                         and e['generation_present'] is False and e['response_completions'] == 0
                         and e['call_index'] == proof['call_index'] and e['retry_index'] == i + 1
                         for i, e in enumerate(events)))
    except (KeyError, TypeError, IndexError, AttributeError):
        valid = False
    return {'qualified': bool(valid), 'reason': 'qualified_client_pre_response_retries' if valid else 'unqualified_retry_evidence',
            'proof': copy.deepcopy(proof)}
