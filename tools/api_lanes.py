"""Bound concurrent API I/O without holding a campaign-wide request lock."""
from contextlib import contextmanager
import threading
from decimal import Decimal

from bench.budget import BudgetHold, units


def receipt_contract(reply, *, grok=False):
    """Common receipt shape; model-written tool argument JSON remains A1 data."""
    if not isinstance(reply,dict):raise ValueError('invalid provider receipt')
    identifier=reply.get('id')
    if not isinstance(identifier,str)or not identifier.strip():raise ValueError('invalid generation identity')
    usage=reply.get('usage')
    if not isinstance(usage,dict):raise ValueError('invalid provider usage')
    try:cost=Decimal(str(usage['cost']))
    except Exception as error:raise ValueError('invalid provider cost')from error
    if not cost.is_finite()or cost<0:raise ValueError('invalid provider cost')
    if type(usage.get('completion_tokens'))is not int or usage['completion_tokens']<0:
        raise ValueError('invalid completion usage')
    choices=reply.get('choices')
    if not isinstance(choices,list)or len(choices)!=1 or not isinstance(choices[0],dict):
        raise ValueError('invalid choice collection')
    choice=choices[0];message=choice.get('message')
    if not isinstance(message,dict):raise ValueError('invalid assistant message')
    calls=message.get('tool_calls')
    if calls is None:calls=[]
    if not isinstance(calls,list):raise ValueError('invalid tool-call collection')
    reasoning=None
    if grok:
        details=usage.get('completion_tokens_details')
        reasoning=details.get('reasoning_tokens')if isinstance(details,dict)else None
        if type(reasoning)is not int or not 0<=reasoning<=usage['completion_tokens']:
            raise ValueError('Grok separate reasoning usage missing/invalid')
        if type(usage.get('prompt_tokens'))is not int or usage['prompt_tokens']<=0:
            raise ValueError('invalid Grok prompt usage')
    return usage,choice,message,calls,reasoning


def pending_generation_attribution(report, model, reply):
    """Pre-settlement counterpart; definitive uniqueness is also checked in SQL."""
    receipt_contract(reply,grok=True)
    attempt=model.billing_snapshot()[-1];identifier=attempt.get('shared_id')
    rows=[r for r in report['attempts']if r['id']==identifier]
    if (len(rows)!=1 or rows[0]['category']!='api'or rows[0]['charged_usd']is not None
            or rows[0]['meta'].get('model')!=model.model):
        raise BudgetHold('receipt has no exact pending API request')
    if any(r['category']=='api'and r.get('generation_id')==reply['id']for r in report['attempts']if r['id']!=identifier):
        raise BudgetHold('generation already attributed to another request')


def generation_attribution(report, model, reply):
    """A receipt binds to exactly its reserved attempt; no key-total deltas."""
    attempt = model.billing_snapshot()[-1]
    matches = [a for a in report['attempts'] if a['id'] == attempt.get('shared_id')]
    identifier = reply.get('id')
    if not isinstance(identifier,str)or not identifier.strip()or len(matches) != 1:
        raise BudgetHold('generation has no unique reserved attempt')
    row = matches[0]
    if (row['category'] != 'api' or row['meta'].get('model') != model.model
            or row['generation_id'] != identifier or row['charged_usd'] is None
            # The durable ledger rounds UP to nanodollars. Compare using that
            # same exact encoding, rather than rejecting sub-nanodollar prices.
            or units(row['charged_usd']) != units(reply['usage']['cost'])):
        raise BudgetHold('generation receipt/attempt/model/cost binding differs')
    if sum(a['category'] == 'api' and a.get('generation_id') == identifier
           for a in report['attempts']) != 1:
        raise BudgetHold('generation attributed more than once')
    return row['id']


class ApiLanes:
    """Bounded generation slots with separately admitted concurrency modes.

    DeepSeek documents 500 Pro / 2500 Flash concurrent connections; allow just
    two shared slots, one for each model. Other pinned providers get one slot
    pending measured limits. These are operational ceilings, not quota claims.
    Metadata polls use neither a model nor a provider generation slot.
    Maximum-parallelism mode instead permits thirteen independent game slots
    per eligible model, with each provider receiving their combined capacity.
    """
    def __init__(self, rows, *, throughput_policy=None, max_parallel_policy=None):
        self.models = {}
        self.providers = {}
        self.provider_for = {}
        self.paused_providers = set()
        self.paused_models = set()
        self.state_lock = threading.Lock()
        maximum_counts = None
        if max_parallel_policy is not None:
            from tools.max_parallel_policy import require
            require(max_parallel_policy, rows)
            maximum_counts = max_parallel_policy['model_slots']
            slots = sum(maximum_counts.values())
        elif throughput_policy is not None:
            from tools.throughput import require
            bounds = require(throughput_policy)
            eligible = [r for r in rows if r['lane']=='OpenRouter' and
                        (r['runtime_id'] in bounds or r.get('visible_only_cap'))]
            slots = len(eligible)
        else:
            slots = 2
        self.cash_calls = threading.BoundedSemaphore(slots)
        for row in rows:
            if row['lane'] != 'OpenRouter':
                continue
            if maximum_counts is not None and row['runtime_id'] not in maximum_counts:
                continue
            name, provider = row['id'], row['endpoint']['tag']
            if name in self.models or not provider:
                raise BudgetHold('unique model and exact provider required')
            self.models[name] = (threading.BoundedSemaphore(maximum_counts[row['runtime_id']])
                if maximum_counts is not None else threading.Lock())
            if maximum_counts is None:
                self.providers.setdefault(provider, threading.BoundedSemaphore(2 if provider=='deepseek'else 1))
            self.provider_for[name] = provider
        if maximum_counts is not None:
            for provider in set(self.provider_for.values()):
                count = sum(maximum_counts[r['runtime_id']] for r in rows
                    if r['id'] in self.provider_for and self.provider_for[r['id']] == provider)
                self.providers[provider] = threading.BoundedSemaphore(count)

    def pause_provider(self, model):
        # A timed-out input may still be winding down remotely. Never overlap
        # a second request to that provider after releasing its local lock.
        with self.state_lock:
            self.paused_providers.add(self.provider_for[model])

    def eligible(self, model):
        with self.state_lock:
            return (model in self.provider_for and model not in self.paused_models
                and self.provider_for[model] not in self.paused_providers)

    def pause_model(self,model):
        with self.state_lock:
            if model not in self.provider_for:raise BudgetHold('unknown route pause identity')
            self.paused_models.add(model)

    @contextmanager
    def request(self, row):
        model = row['id']
        if model not in self.models or row['endpoint']['tag'] != self.provider_for.get(model):
            raise BudgetHold('API lane provider differs from frozen roster')
        with self.models[model], self.providers[self.provider_for[model]], self.cash_calls:
            if not self.eligible(model):
                from tools.cell_timeout import RouteTimeout
                raise RouteTimeout('provider paused after unresolved remote timeout')
            yield


class IsolatedCall:
    """Cancel only the failed input, never the shared referee container."""
    def __init__(self, call):
        self.call = call

    def get(self, **kwargs):
        return self.call.get(**kwargs)

    def cancel(self, **kwargs):
        return self.call.cancel(terminate_containers=False)
