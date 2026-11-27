"""OpenRouter Chat Completions transport. No request without explicit paid enablement.
Sources: OpenRouter tool-calling, reasoning-tokens and usage-accounting docs.
"""
from decimal import Decimal
import json
import copy
import subprocess
import tempfile
import signal
import os
import sys
from pathlib import Path
from typing import Any
import uuid
from .cache_policy import CacheRetentionError

class ProviderHTTPError(RuntimeError):
    def __init__(self,details):
        self.status=details.get('status');self.generation_id=details.get('generation_id')
        self.retry_after=details.get('retry_after')
        self.has_generation=details.get('generation_present',False)or bool(self.generation_id)
        self.pre_generation=details.get('pre_generation',False)
        self.diagnostic=details.get('diagnostic',{})
        super().__init__('provider HTTP error '+str(self.status)+'; verify cost before retry')

def request_reservation(payload:dict,pricing:dict)->Decimal:
    """All-cold UTF8 bound, including reasoning once inside max_tokens."""
    upper_input=len(json.dumps(payload,ensure_ascii=False).encode())+512*(len(payload.get('messages',[]))+len(payload.get('tools',[])))
    tiers=[pricing]+pricing.get('overrides',[])
    rate_in=max(Decimal(str(t.get(k,0)))for t in tiers for k in ('prompt','input_cache_write','input_cache_write_1h'))
    rate_out=max(Decimal(str(t.get(k,0)))for t in tiers for k in ('completion','internal_reasoning'))
    fee=max(Decimal(str(t.get('request',0)))for t in tiers)
    return upper_input*rate_in+payload['max_tokens']*rate_out+fee

# OpenRouter attaches web search when a request names a web plugin, search
# options or an ":online" model variant. No benchmark model may browse.
ONLINE_FIELDS=('plugins','web_search_options')

def assert_offline_payload(payload:dict)->None:
    if any(field in payload for field in ONLINE_FIELDS) or ':online' in str(payload.get('model','')):
        raise ValueError('web/plugin access is never sent to a benchmark model')

class OpenRouter:
    def __init__(self,model:str,pricing:dict[str,Any],game_dollars:Decimal,*,paid_enabled:bool=False,key:str|None=None,shared_budget=None,cache_policy=None,session_id:str|None=None):
        self.model,self.pricing,self.remaining=model,pricing,game_dollars
        self.enabled,self.key=paid_enabled,key
        self.unreconciled=False
        self.attempts=[]
        self.reasoning_effort="high"
        self.reasoning_max_tokens=None
        self.reasoning_budget_supported=False
        self.transport_a2=False
        self.fallback_providers=[]
        self.shared_budget,self.cache_policy=shared_budget,cache_policy
        self.session_id=session_id or uuid.uuid4().hex

    def _reservation(self,payload:dict)->Decimal:
        return request_reservation(payload,self.pricing)

    def __call__(self,messages:list,tools:list,max_tokens:int,seconds:float)->dict:
        if not self.enabled:raise RuntimeError('paid transport disabled; fake LLM only')
        if not self.key:raise RuntimeError('OpenRouter key not supplied')
        if getattr(self,'before_request',None):self.before_request()
        if self.unreconciled:raise RuntimeError('prior request cost unreconciled; no automatic retry')
        messages=copy.deepcopy(messages)
        if self.cache_policy:
            try:self.cache_policy.prepare(messages,tools)
            except Exception:
                if self.shared_budget:self.shared_budget.halt('fixed cache prefix changed')
                raise
        elif messages and messages[0]['role']=='system' and isinstance(messages[0].get('content'),str):
            messages[0]['content']=[{'type':'text','text':messages[0]['content'],'cache_control':{'type':'ephemeral'}}]
        payload={'model':self.model,'messages':messages,'tools':tools,'tool_choice':'auto',
                 'max_tokens':max_tokens,'reasoning':{'effort':self.reasoning_effort},
                 'provider':{'require_parameters':True,'allow_fallbacks':False},'usage':{'include':True}}
        if self.reasoning_max_tokens is not None and self.reasoning_budget_supported:
            # OpenRouter requires effort OR max_tokens, never both. The explicit
            # budget is its documented native mapping for budget-capable routes.
            payload['reasoning']={'max_tokens':self.reasoning_max_tokens}
        if self.cache_policy:
            payload['provider']['only']=[self.cache_policy.provider_slug]
            payload['session_id']=self.session_id
        if self.transport_a2:
            payload['provider']['allow_fallbacks']=True
            payload['provider']['sort']='throughput'
            if self.fallback_providers:payload['provider']['only']=self.fallback_providers
        # UTF-8 bytes plus structural allowance is deliberately conservative; replace
        # with model-native preflight count if available, never assume cache hits.
        tiers=[self.pricing]+self.pricing.get('overrides',[])
        fee=max(Decimal(str(t.get("request",0))) for t in tiers)
        reserve=self._reservation(payload)
        if reserve>self.remaining:raise RuntimeError('game dollar reservation exceeded')
        shared_id=self.shared_budget.reserve('api',reserve,{'model':self.model,'session_id':self.session_id}) if self.shared_budget else None
        self.remaining-=reserve
        self.unreconciled=True
        attempt={'attempt_id':uuid.uuid4().hex,'reservation_usd':str(reserve),
                 'charged_usd':None,'generation_id':None,'state':'pending','usage':{},'shared_id':shared_id}
        self.attempts.append(attempt)
        try:
            result=self._send(payload,max(.1,seconds))
            attempt['generation_id']=result.get('id')
            usage=result.get('usage') or {}
            attempt['usage']=usage
            if 'cost' not in usage:raise RuntimeError('cost missing; reconcile before another request')
            actual=Decimal(str(usage['cost']))
            if not actual.is_finite() or actual<0:raise RuntimeError('invalid cost')
            attempt['charged_usd']=str(actual)
            self.remaining+=reserve-actual
            self.unreconciled=False
            attempt['state']='over_reservation' if actual>reserve else 'success'
            if self.shared_budget:self.shared_budget.settle(attempt['shared_id'],actual,result.get('id'))
            if actual>reserve:raise RuntimeError('cost exceeded reservation; stop game')
            if self.cache_policy:
                try:self.cache_policy.observe(result,self.pricing)
                except CacheRetentionError as error:
                    attempt['state']='cache_retention_paused'
                    error.response=result  # retain the charged reply even when not submitted
                    if getattr(self,'cache_retention_route_local',False):error.pause_series=True
                    elif self.shared_budget:self.shared_budget.halt('cache/route/rate qualification failed')
                    raise
                except Exception:
                    attempt['state']='cache_or_route_rejected'
                    if self.shared_budget and not getattr(self,'provider_request_failure',None):
                        self.shared_budget.halt('cache/route/rate qualification failed')
                    raise
            if getattr(self,'after_request',None):self.after_request(result)
            return result
        except Exception as exc:
            handler=getattr(self,'provider_request_failure',None)
            if handler is not None:handler(exc,attempt)
            if attempt['charged_usd'] is None:
                if isinstance(exc,ProviderHTTPError):
                    if self.transport_a2 and not exc.has_generation and (exc.status==429 or 500<=exc.status<=599):exc.pre_generation=True
                    attempt['diagnostic']=exc.diagnostic;attempt['http_status']=exc.status;attempt['generation_id']=exc.generation_id;attempt['retry_after']=exc.retry_after
                    # OpenRouter documents non-200 structured errors before
                    # generation and no model-token charge for failed attempts.
                    # Structured404/429/503 without generation/request fee qualify;
                    # timeouts/partial/malformed replies remain uncertain.
                    if exc.pre_generation and (exc.status in (404,429) or exc.status==503 and not self.transport_a2) and not exc.has_generation and fee==0:
                        attempt['charged_usd']='0';attempt['state']='documented_pre_generation_error'
                        self.remaining+=reserve;self.unreconciled=False
                        if self.shared_budget:self.shared_budget.settle(attempt['shared_id'],0,'http-'+str(exc.status)+'-'+attempt['attempt_id'])
                        raise
                    if self.transport_a2 and exc.pre_generation and not exc.has_generation:
                        # A5xx may include upstream prompt processing. Keep the
                        # complete reservation pending, permit only bounded A2
                        # transport continuation, never invent a zero bill.
                        attempt['state']='a2_transport_pending';self.unreconciled=False
                        raise
                attempt['state']='timeout' if isinstance(exc,TimeoutError) else 'failed_unreconciled'
                if self.shared_budget:self.shared_budget.uncertain(attempt['shared_id'],attempt['generation_id'])
            raise

    def billing_snapshot(self)->list:
        return copy.deepcopy(self.attempts)

    def reconcile(self, index:int, generation:dict)->None:
        """Apply a verified OpenRouter generation receipt; no network implicit here.
        An attempt without a generation id stays reserved until an operator supplies
        its matching activity receipt. Never declare an unknown timeout free.
        """
        attempt=self.attempts[index]
        if not generation.get('id'):raise ValueError('generation id required')
        if attempt['generation_id'] and attempt['generation_id']!=generation['id']:
            raise ValueError('generation mismatch')
        if attempt['charged_usd'] is not None:raise ValueError('already reconciled')
        cost=Decimal(str(generation['total_cost']))
        if not cost.is_finite() or cost<0:raise ValueError('invalid generation cost')
        attempt['generation_id']=generation['id'];attempt['charged_usd']=str(cost)
        attempt['state']='reconciled';self.remaining+=Decimal(attempt['reservation_usd'])-cost
        self.unreconciled=any(r['charged_usd'] is None for r in self.attempts)
        if self.shared_budget:self.shared_budget.settle(attempt['shared_id'],cost,generation['id'])

    def _send(self,payload:dict,seconds:float)->dict:
        assert_offline_payload(payload)
        result=self._private_http({'key':self.key,'payload':payload,'timeout':seconds,'allowed_provider_names':list(self.cache_policy.allowed_provider_names or(self.cache_policy.provider_name,))if self.cache_policy else[]},seconds)
        if 'transport_error'in result:raise ProviderHTTPError(result['transport_error'])
        return result

    def read_key_usage(self,seconds:float=15)->dict:
        """Read-only current-key metadata through the same private stdin path."""
        return self._private_http({'key':self.key,'operation':'key','timeout':seconds},seconds)

    def _private_http(self,request:dict,seconds:float)->dict:
        worker=Path(__file__).with_name('openrouter_worker.py')
        with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
            p=subprocess.Popen([sys.executable,str(worker)],stdin=subprocess.PIPE,stdout=out,stderr=err,start_new_session=True,env={'PATH':'/usr/bin:/bin','PYTHONDONTWRITEBYTECODE':'1'})
            try:
                p.communicate(json.dumps(request).encode(),timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid,signal.SIGKILL);p.wait();raise TimeoutError('API turn deadline; cost remains reserved')
            if p.returncode:raise RuntimeError('API worker failed; reconcile reserved cost')
            out.seek(0);raw=out.read(16*1024**2+1)
            if len(raw)>16*1024**2:raise RuntimeError('API response too large; reconcile reserved cost')
            result=json.loads(raw)
            if 'transport_error'in result:raise ProviderHTTPError(result['transport_error'])
            return result
