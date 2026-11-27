"""Full-only transport composition. No credential lookup or requests on import."""
from __future__ import annotations

import copy
from decimal import Decimal
import sqlite3
import time

from .budget import BudgetHold,CashWalletPause
from tools.model_partition import ModelPartitionPause
from .cache_policy import CacheRetentionError
from .claude_code import ClaudeCodeModel
from .codex_app import CodexAppServerModel,SubscriptionPause as CodexPause
from .full_run import SoftDollarStop
from .subscription import subscription_call,SubscriptionPause
from .v6_transport import ModalOpenRouter


class FullMixin:
    def __call__(self,*args,**kwargs):
        rt=self.full_runtime
        if getattr(rt,'plan',{}).get('throughput'):
            return self._timed_call(*args,**kwargs)
        return self._lane_call(*args,**kwargs)

    def _timed_call(self,*args,**kwargs):
        rt=self.full_runtime;started=time.monotonic()
        prior=float(getattr(self,'infrastructure_pause_total',0))
        window=float(getattr(self,'cash_window_wait_total',0))
        lane=float(getattr(self,'lane_wait_total',0))
        context=getattr(self.shared_budget,'wait_context',None)
        if context is not None:context.model=self
        try:return self._lane_call(*args,**kwargs)
        finally:
            if context is not None:del context.model
            elapsed=time.monotonic()-started
            paused=float(getattr(self,'infrastructure_pause_total',0))-prior
            rt.log({'type':'request_clock','model':self.full_row['id'],
                'elapsed_seconds':elapsed,'infrastructure_pause_seconds':paused,
                'lane_wait_seconds':float(getattr(self,'lane_wait_total',0))-lane,
                'cash_window_wait_seconds':float(getattr(self,'cash_window_wait_total',0))-window,
                'active_seconds':max(0,elapsed-paused),
                'attempt_ids':[a.get('shared_id')for a in self.billing_snapshot()],
                'note':'active includes transport, model inference and accounting; not pure upstream latency'})

    def _lane_call(self,*args,**kwargs):
        rt=self.full_runtime
        queued=time.monotonic();entered=False
        try:
            with rt.request_lane(self.full_row):
                entered=True
                waited=time.monotonic()-queued
                self.lane_wait_total=float(getattr(self,'lane_wait_total',0))+waited
                self.infrastructure_pause_total=float(getattr(self,'infrastructure_pause_total',0))+waited
                rt.before_model_request(self)
                method=super().__call__
                try:reply=subscription_call(self,lambda:method(*args,**kwargs))
                except CacheRetentionError as error:
                    rt.log({'type':'cache_retention_response','model':self.full_row['id'],
                        'raw_response':getattr(error,'response',None)})
                    # A settled cache miss can coincide with a stronger global
                    # receipt/cutoff failure. Validate that reply before pausing.
                    rt.after_model_request(self,error.response)
                    rt.pause_cache_route(self,error);raise
                except (SubscriptionPause,CodexPause)as error:
                    rt.subscription_abort(self,type(error).__name__);raise
                except Exception as error:
                    from tools.provider_failure import enabled,request_failure
                    if enabled(rt)and self.full_row['lane']!='OpenRouter':request_failure(rt,self,error)
                    raise
                rt.after_model_request(self,reply)
                return reply
        except BudgetHold as error:
            from tools.cell_timeout import RouteProtocolPause
            if isinstance(error,(ModelPartitionPause,CashWalletPause)):
                try:rt.pause_admission(error,self.full_row)
                except Exception as invalid:
                    rt.stop(type(invalid).__name__);raise
            elif not isinstance(error,(CacheRetentionError,SubscriptionPause,CodexPause,SoftDollarStop,RouteProtocolPause)):
                # BatchedTurnSession converts ordinary RuntimeError to an
                # unscored receipt. Commit the financial stop first, so an
                # identity/ledger failure cannot disappear at that boundary.
                rt.stop(type(error).__name__)
            raise
        except sqlite3.Error:
            rt.stop('SQLiteAccountingFailure');raise
        finally:
            if not entered and getattr(rt,'plan',{}).get('throughput'):
                # __enter__ may wait, then refuse a paused route. There was no
                # HTTP work; credit that queue interval even on this path.
                waited=time.monotonic()-queued
                self.lane_wait_total=float(getattr(self,'lane_wait_total',0))+waited
                self.infrastructure_pause_total=float(getattr(self,'infrastructure_pause_total',0))+waited


class FullClaude(FullMixin,ClaudeCodeModel):
    pass


class FullCodex(FullMixin,CodexAppServerModel):
    pass


class FullRouter(FullMixin,ModalOpenRouter):
    cache_retention_route_local=True
    def _send(self,payload,seconds):
        payload=copy.deepcopy(payload)
        # A2 transport backoff remains, but provider changes/premium routes do not.
        payload['provider']['allow_fallbacks']=False
        payload['provider'].pop('sort',None)
        if self.full_row.get('provider_default_effort'):payload.pop('reasoning',None)
        return super()._send(payload,seconds)


class FullGrok(FullRouter):
    def _reservation(self,payload)->Decimal:
        # max_tokens is visible-only here: NEVER use it as a total-token bound.
        fields=self.full_runtime.key_fields(force=True)
        limit=Decimal(str(fields['limit']))
        if not limit.is_finite()or not 0<limit<=300:raise BudgetHold('Grok requires backend key hard limit at most300')
        # Full key limit (not stale remaining) is collateral for one outstanding
        # physical call. The global1150/920 guard reserves this BEFORE dispatch.
        return limit
