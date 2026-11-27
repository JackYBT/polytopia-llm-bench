"""Route-local timeouts with explicit conservative charges, never zero bills."""
from decimal import Decimal
import copy
import json,time

from bench.budget import BudgetHold,units
from bench.cache_policy import CacheRetentionError,ProviderContractError
from bench.full_transports import FullRouter,FullGrok


class RouteTimeout(TimeoutError):
    """Unscored infrastructure pause; no generated re-ask or continuation."""


class CustodyPause(RouteTimeout):
    """Local custodian loss or cancellation, never a provider latency claim."""


class NoGenerationProviderPause(RouteTimeout):
    """One fresh-game retry may use the common per-game bank; bill stays booked."""


class ProviderRequestPause(RouteTimeout):
    """Unscored provider pause with no automatic fresh-game retry eligibility."""


class RouteProtocolPause(BudgetHold):
    """Known-bill malformed tool reply; retained unscored without repair."""


def book_reserve(wallet,identifier:str,*,model:str,evidence:str,expected_reserve=None)->dict:
    if not evidence.strip():raise BudgetHold('timeout booking evidence required')
    with wallet.connect()as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT category,reserve,charged,meta,generation FROM attempts WHERE id=?',(identifier,)).fetchone()
        if row is None or row[0]!='api'or row[2]is not None or row[1]<=0:
            raise BudgetHold('unresolved bounded API reservation required')
        meta=json.loads(row[3])
        if meta.get('model')!=model:raise BudgetHold('timeout model binding differs')
        if expected_reserve is not None and units(expected_reserve)!=row[1]:raise BudgetHold('timeout reservation binding differs')
        meta['timeout_booking']={'classification':'unknown, booked at reserve','evidence':evidence,
            'booked_at_epoch':time.time(),'actual_provider_cost_known':False}
        db.execute('UPDATE attempts SET charged=reserve,state=?,meta=? WHERE id=?',
            ('unknown_booked_at_reserve',json.dumps(meta,sort_keys=True),identifier))
        if not db.execute("SELECT 1 FROM attempts WHERE state='uncertain'AND charged IS NULL").fetchone():
            db.execute("UPDATE config SET hold=NULL WHERE hold='uncertain request cost'")
    wallet.flush()
    return {'attempt_id':identifier,'booked_usd':str(Decimal(row[1])/Decimal(10**9)),
            'classification':'unknown, booked at reserve','generation_id':row[4],
            'actual_provider_cost_known':False,'evidence':evidence}


class TimeoutBooking:
    def _private_http(self,request:dict,seconds:float)->dict:
        try:return super()._private_http(request,seconds)
        except TimeoutError as error:
            # Metadata timeouts and missing/mismatched reservations stay global.
            if request.get('operation')is not None or not self.attempts:raise
            attempt=self.attempts[-1]
            if attempt['charged_usd']is not None or not attempt.get('shared_id'):raise
            # Only the reviewed outer managed dispatcher may book and retry a
            # no-generation timeout. Legacy callers keep the old one-shot pause.
            if getattr(self,'_managed_timeout_capture',False):
                from tools.once_router import policy
                if (self.full_runtime.plan.get('upstream_capacity_policy')==policy()
                        and not isinstance(error,RouteTimeout)and not attempt.get('generation_id')
                        and not getattr(error,'generation_id',None)and not getattr(error,'has_generation',False)
                        and not getattr(error,'generation_present',False)):
                    raise
            proof=book_reserve(self.shared_budget,attempt['shared_id'],model=self.model,
                evidence='frozen remote referee/provider TimeoutError; no generation receipt returned',
                expected_reserve=attempt['reservation_usd'])
            attempt.update(charged_usd=proof['booked_usd'],state='unknown_booked_at_reserve',
                actual_provider_cost_known=False)
            self.unreconciled=False
            self.full_runtime.pause_timeout_route(self,proof)
            raise RouteTimeout('route paused after timeout; unknown cost booked at reserve')from None


class IdentityBooking:
    def _send(self,payload:dict,seconds:float)->dict:
        reply=super()._send(payload,seconds)
        allowed=self.cache_policy.allowed_model_ids or(self.model,)
        if reply.get('model')in allowed:return reply
        usage=reply.get('usage')or{};cost=Decimal(str(usage['cost']))
        if not cost.is_finite()or cost<0:raise BudgetHold('identity reply cost invalid')
        attempt=self.attempts[-1]
        attempt.update(generation_id=reply.get('id'),usage=usage,charged_usd=str(cost),state='model_identity_paused')
        self.shared_budget.settle(attempt['shared_id'],cost,reply.get('id'))
        self.remaining+=Decimal(attempt['reservation_usd'])-cost;self.unreconciled=False
        # Validate the actual provider/usage/rate against the pinned bound;
        # only this isolated copy accepts the foreign ID for that check.
        check=copy.deepcopy(self.cache_policy);check.allowed_model_ids=(reply.get('model'),)
        try:check.observe(reply,self.pricing)
        except CacheRetentionError:pass  # known bill; identity already pauses
        except ProviderContractError as error:
            from tools.provider_failure import enabled,request_failure
            if enabled(self.full_runtime):request_failure(self.full_runtime,self,error,attempt)
            self.shared_budget.halt('foreign-model receipt money/provider uncertainty');raise
        except Exception:
            self.shared_budget.halt('foreign-model receipt money/provider uncertainty');raise
        self.full_runtime.after_model_request(self,reply)
        from tools.provider_failure import enabled,request_failure
        if enabled(self.full_runtime):
            request_failure(self.full_runtime,self,ValueError('served model identity differs'),attempt)
        self.shared_budget.halt('served model identity differs from frozen roster')
        raise BudgetHold('served model identity differs; known charge retained, global hold')


from tools.game_local_watchdog import GameRemoteDrain

class CellRouter(IdentityBooking,TimeoutBooking,GameRemoteDrain,FullRouter):pass
class CellGrok(IdentityBooking,TimeoutBooking,GameRemoteDrain,FullGrok):pass
