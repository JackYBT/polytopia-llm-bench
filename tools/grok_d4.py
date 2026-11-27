"""D4's explicit accounting assumption, isolated from provider guarantees."""
from decimal import Decimal
from pathlib import Path
import re

from bench.budget import BudgetHold, units
from bench.series_store import digest

MODEL = 'x-ai/grok-4.3-20260430'
RUNTIME = MODEL
REQUEST = Decimal('5')
GAME = Decimal('25')
TOTAL = Decimal('100')
ASSUMPTION = Path('evidence/20261114T034427Z-claude-94d1f2.md')
WINDOW = Path('evidence/20261114T035333Z-claude-247c91.md')


def policy() -> dict:
    return {name: {'path': str(path), 'sha256': digest(path.read_bytes())}
            for name, path in (('assumption', ASSUMPTION), ('window', WINDOW))}


def require(value: dict) -> None:
    if value != policy():
        raise BudgetHold('exact D4 assumption and sub-window authority required')


def enabled(plan: dict) -> bool:
    value=plan.get('grok_d4')
    if value is None:return False
    require(value)
    row=next((r for r in plan['models']if r['id']==MODEL),None)
    if (row is None or row['runtime_id']!=RUNTIME or row['endpoint']['tag']!='xai/zdr'
            or row['context_length']!=1000000 or not row.get('visible_only_cap')):
        raise BudgetHold('D4 Grok endpoint/context pin differs')
    tiers=[row['endpoint']['pricing']]+row['endpoint']['pricing'].get('overrides',[])
    if any(Decimal(str(t.get('request',0)))!=0 or any(
            Decimal(str(t.get(k,0)))>Decimal('.000005')or Decimal(str(t.get(k,0)))<0
            for k in ('prompt','completion','internal_reasoning'))for t in tiers):
        raise BudgetHold('D4 context accounting price exceeds5USD')
    return True


def upper_pricing(pricing: dict) -> dict:
    """Bound billed hidden/visible tokens across every pinned context tier.

    Grok's total-context threshold may include hidden output; a prompt-only
    tier lookup must not call that legitimate higher bill a provider fault.
    This changes the accounting upper bound, never the chosen route or bill.
    """
    tiers=[pricing]+pricing.get('overrides',[])
    return {key:str(max(Decimal(str(t.get(key,0)))for t in tiers))for key in (
        'prompt','completion','internal_reasoning','input_cache_read','input_cache_write',
        'input_cache_write_1h','request')}


def marked(row: dict, admitted: dict) -> bool:
    """Only exact newly scoped D4 rows use the extra $5, never old unknowns."""
    meta = row.get('meta', {})
    if 'grok_d4' not in meta:
        return False
    if (meta['grok_d4'] != admitted or meta.get('model') != RUNTIME
            or row.get('category') != 'api' or units(row['reservation_usd']) != units(REQUEST)
            or not re.fullmatch('[0-9a-f]{64}', str(meta.get('grok_game_id', '')))):
        raise BudgetHold('invalid Grok sub-window attribution')
    return True


def check_stops(report: dict, game_id: str) -> None:
    model = game = 0
    for row in report['attempts']:
        if row['category'] != 'api' or row['meta'].get('model') not in (RUNTIME, 'x-ai/grok-4.3'):
            continue
        value = units(row['charged_usd'] if row['charged_usd'] is not None else row['reservation_usd'])
        model += value
        if row['meta'].get('grok_game_id') == game_id:
            game += value
    if model + units(REQUEST) > units(TOTAL) or game + units(REQUEST) > units(GAME):
        from bench.full_run import SoftDollarStop
        raise SoftDollarStop('Grok booked plus reserved reaches game25/model100; unscored stop')


from tools.cache_key_router import CacheKeyGrok
from tools.once_router import OnceDispatch


class D4Grok(OnceDispatch, CacheKeyGrok):
    """Same prompt/tools; one durable, $5-accounted request, no cache prerequisite."""
    def __call__(self, *args, **kwargs):
        from bench.full_run import SoftDollarStop
        self._received_reply=None
        try:
            with self.shared_budget.grok_game(self.grok_game_id):
                return super().__call__(*args, **kwargs)
        except SoftDollarStop:
            self.full_runtime.pause_model(self.full_row)
            raise
        except Exception:
            # The generic transport may fail during settlement. Reflect the
            # actual committed ledger, never its optimistic pre-commit fields.
            if self.attempts:
                attempt=self.attempts[-1]
                try:
                    rows=[r for r in self.shared_budget.report()['attempts']if r['id']==attempt.get('shared_id')]
                    if len(rows)!=1:raise BudgetHold('Grok accounting attempt missing')
                    row=rows[0]
                except Exception as error:
                    self.unreconciled=True;self.full_runtime.halted.set()
                    raise BudgetHold('Grok committed accounting unavailable; global stop')from error
                old=Decimal(attempt['charged_usd']if attempt['charged_usd']is not None else attempt['reservation_usd'])
                new=Decimal(row['charged_usd']if row['charged_usd']is not None else row['reservation_usd'])
                self.remaining+=old-new
                attempt.update({k:row[k]for k in('charged_usd','reservation_usd','generation_id','state')})
                self.unreconciled=row['charged_usd']is None
                # Restore the committed row BEFORE the fallible fallback;
                # settlement and escrow can fail from the same persistent fault.
                if (row['charged_usd']is None and self._received_reply is not None
                        and not row['meta'].get('grok_receipt_failure')):
                    self._receipt_failure(self._received_reply)
                if self.unreconciled:self.shared_budget.halt('Grok unresolved receipt or settlement failure')
            raise
        finally:
            self._received_reply=None

    def _reservation(self, payload):
        require(self.full_runtime.plan.get('grok_d4'))
        require(self.shared_budget.grok_policy)
        if self.model != RUNTIME or self.full_row['id'] != MODEL:
            raise BudgetHold('D4 applies only to the pinned Grok checkpoint')
        self.full_runtime.key_fields(force=True, route_model=self)
        self.full_runtime.require_key_credit()
        return REQUEST

    def _send(self, payload, seconds):
        reply = super()._send(payload, seconds)
        actual = Decimal(str(reply['usage']['cost']))
        if actual <= REQUEST:
            return reply
        # IdentityBooking has already refused foreign-model replies. Validate
        # provider/rate/usage before isolating an accounting-assumption failure.
        attempt = self.attempts[-1]
        try:
            self.cache_policy.observe(reply, self.pricing)
            committed=self.shared_budget.settle_grok_overrun(attempt['shared_id'], actual, reply['id'],receipt=reply)
        except Exception:
            self._receipt_failure(reply)
        # Publish local reconciliation only AFTER the durable settlement.
        attempt.update(committed,usage=reply['usage'])
        self.unreconciled = False
        self.remaining += REQUEST - Decimal(committed['charged_usd'])
        runtime = self.full_runtime
        runtime.grok_unresolved = False
        from bench.series_store import atomic
        atomic(runtime.root/'grok-exposure.json', {'unresolved': False,
            'assumption_failed': True, 'actual_cost_usd': str(actual)})
        runtime.log({'type': 'grok_assumption_overrun', 'raw_response': reply,
            'actual_cost_usd': str(actual), 'reserved_usd': str(REQUEST),
            'accounting_assumption_NOT_provider_guarantee': True})
        runtime.pause_timeout_route(self, {'classification': 'Grok $5 accounting assumption overrun',
            'booked_usd': committed['charged_usd'], 'actual_provider_cost_known': True, 'no_reask': True})
        from tools.cell_timeout import RouteTimeout
        raise RouteTimeout('Grok accounting assumption failed; actual bill booked, route paused')

    def _private_http(self,request,seconds):
        reply=super()._private_http(request,seconds)
        if request.get('operation')is not None or isinstance(reply,dict)and 'transport_error'in reply:return reply
        self._received_reply=reply
        # Both under/over5 use the SAME contract before any accounting shortcut.
        # A1 malformed tool argument JSON is deliberately not a receipt fault.
        from tools.api_lanes import receipt_contract,pending_generation_attribution
        import copy
        try:
            receipt_contract(reply,grok=True)
            pending_generation_attribution(self.shared_budget.report(),self,reply)
            copy.deepcopy(self.cache_policy).observe(reply,self.pricing)
        except Exception:
            self._receipt_failure(reply)
        return reply

    def _receipt_failure(self,reply):
        attempt=self.attempts[-1]
        original=Decimal(attempt['charged_usd']if attempt['charged_usd']is not None else attempt['reservation_usd'])
        from tools.provider_failure import enabled
        local=enabled(self.full_runtime)
        try:committed=self.shared_budget.retain_invalid_grok_receipt(attempt['shared_id'],reply,**({'route_local':True}if local else{}))
        except Exception as error:
            self.unreconciled=True
            self.full_runtime.halted.set()
            raise BudgetHold('Grok receipt escrow could not commit; global stop')from error
        attempt.update(committed,usage=reply.get('usage',{})if isinstance(reply,dict)else{})
        self.unreconciled=committed['charged_usd']is None
        effective=Decimal(committed['reservation_usd']if self.unreconciled else committed['charged_usd'])
        self.remaining+=original-effective
        self.full_runtime.log({'type':'provider_contract_violation','model':self.full_row['id'],
            'raw_response':reply,'classification':'global Grok receipt/settlement failure',
            'durable_accounting':committed,'actual_provider_cost_known':not self.unreconciled})
        if local and not self.unreconciled and self.shared_budget.report()['hold']is None:
            self.full_runtime.pause_timeout_route(self,{'classification':'Grok invalid receipt; retained unknown at reserve',
                'booked_usd':committed['charged_usd'],'actual_provider_cost_known':False})
            from tools.cell_timeout import RouteTimeout
            raise RouteTimeout('Grok invalid receipt booked; route paused, no re-ask')
        raise BudgetHold('global Grok receipt or settlement failure')
