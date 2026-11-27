"""Native GPT fallback after the Codex plan lane failed prompt qualification.

Sources: developers.openai.com/api/docs/{models,pricing}, Responses create.
No network or credential reads on import. The existing campaign wallet counts
gross list-price consumption conservatively even when free credit pays it.
"""
from __future__ import annotations

import copy
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from .budget import BudgetHold
from .cache_policy import CachePolicy
from .openai_credit import CreditLedger
from .openrouter import OpenRouter,ProviderHTTPError

# Standard short-context rates, USD/token; no premium tier is requested.
PRICES={
    'gpt-6.1-sol':{'prompt':'.000002','input_cache_read':'.0000001','input_cache_write':'.0000025','completion':'.00001'},
    'gpt-6-astra':{'prompt':'.00001','input_cache_read':'.000001','input_cache_write':'.0000125','completion':'.00005'},
    'gpt-6-luna':{'prompt':'.0000001','input_cache_read':'.00000001','input_cache_write':'.000000125','completion':'.0000005'},
}


class CreditExhausted(BudgetHold):
    pause_series=True


def responses_payload(payload:dict)->dict:
    if payload['max_tokens']not in (6144,12288,16384,32768,65536):raise ValueError('unregistered reply ceiling')
    messages=payload['messages']
    if [m['role']for m in messages]!=['system','user']:raise ValueError('native lane requires the common self-contained request')
    items=[]
    for message in messages:
        content=message['content']
        blocks=[{'type':'input_text','text':content}]if isinstance(content,str)else[{'type':'input_text','text':b['text']}for b in content]
        items.append({'role':'developer'if message['role']=='system'else'user','content':blocks})
    tools=[{'type':'function','name':t['function']['name'],'description':t['function'].get('description',''),
            'parameters':copy.deepcopy(t['function']['parameters']),'strict':False}for t in payload['tools']]
    return {'model':payload['model'],'input':items,'tools':tools,'tool_choice':'auto',
        'reasoning':{'effort':payload['reasoning']['effort']},'max_output_tokens':payload['max_tokens'],
        'store':False,'service_tier':'default'}


def normalized(raw:dict,pricing:dict)->dict:
    usage=raw['usage'];prompt=usage['input_tokens'];output=usage['output_tokens']
    cached=(usage.get('input_tokens_details')or{}).get('cached_tokens',0)
    reasoning=(usage.get('output_tokens_details')or{}).get('reasoning_tokens')
    if not all(type(x)is int and x>=0 for x in (prompt,output,cached))or cached>prompt:
        raise ValueError('invalid native token accounting')
    if reasoning is not None and (type(reasoning)is not int or not 0<=reasoning<=output):raise ValueError('reasoning must be included in output')
    # Responses documents cached tokens but no cache-write split. The model
    # pricing page quotes a 1.25x write premium. Charge every uncached token at
    # that upper rate in the guard; do not invent a native write counter.
    cost=((prompt-cached)*Decimal(pricing['input_cache_write'])+cached*Decimal(pricing['input_cache_read'])+
          output*Decimal(pricing['completion']))
    calls=[];text=[];contract=None
    for item in raw.get('output')or[]:
        if item['type']=='function_call':calls.append({'id':item.get('call_id')or item['id'],'type':'function',
            'function':{'name':item['name'],'arguments':item['arguments']}})
        elif item['type']=='message':text.extend(b.get('text','')for b in item.get('content')or[]if b['type']=='output_text')
        elif item['type']!='reasoning':contract='unexpected native output type'
    incomplete=(raw.get('incomplete_details')or{}).get('reason')
    finish='length'if incomplete=='max_output_tokens'else'content_filter'if raw.get('status')=='incomplete'else'tool_calls'if calls else'stop'
    if raw.get('status')=='incomplete'and incomplete!='max_output_tokens':contract='native incomplete response not caused by the token ceiling'
    message={'role':'assistant','content':''.join(text)or None}
    if calls:message['tool_calls']=calls
    if raw.get('status')not in ('completed','incomplete'):contract='native response not completed'
    if raw.get('service_tier')not in (None,'default'):contract='unexpected service tier'
    result={'id':raw['id'],'model':raw['model'],'provider':'OpenAI','choices':[{'message':message,'finish_reason':finish}],
        'usage':{'prompt_tokens':prompt,'completion_tokens':output,'prompt_tokens_details':{'cached_tokens':cached},
                 'completion_tokens_details':{'reasoning_tokens':reasoning},'cost':str(cost),'cost_basis':'native_usage_standard_list_price_upper',
                 'cache_write_split':'not exposed; uncached input uses cache-write upper rate',
                 'free_credit_consumption_usd':str(cost),'net_API_cash_usd':'0'},'native_usage':copy.deepcopy(usage)}
    if contract:result['native_contract_error']=contract
    return result


class NativeOpenAI(OpenRouter):
    def __init__(self,model:str,game_dollars:Decimal,*,ledger:CreditLedger,shared_budget,paid_enabled:bool=False,proxy_env:dict|None=None):
        if model not in PRICES:raise ValueError('unregistered native model')
        super().__init__(model,PRICES[model],game_dollars,paid_enabled=paid_enabled,key='key-slot-only',shared_budget=shared_budget,
            cache_policy=CachePolicy('openai','OpenAI',enforce_qualification=False))
        self.credit_ledger=ledger;self.served_model=None
        source=os.environ if proxy_env is None else proxy_env
        self.proxy_env={k:v for k,v in source.items()if k in ('HTTP_PROXY','HTTPS_PROXY','http_proxy','https_proxy')}

    def __call__(self,*args,**kwargs):
        if not self.credit_ledger.available():raise CreditExhausted('both OpenAI keys are exhausted')
        try:result=super().__call__(*args,**kwargs)
        except CreditExhausted:
            # Both HTTP billing errors were known pre-generation. The base
            # transport conservatively reserved them; close that zero-cost
            # envelope before propagating the infrastructure pause.
            attempt=self.attempts[-1]
            if attempt['charged_usd']is None:
                self.shared_budget.settle(attempt['shared_id'],0,'both-keys-exhausted-before-generation')
                self.remaining+=Decimal(attempt['reservation_usd']);self.unreconciled=False
                attempt.update(charged_usd='0',state='credit_exhausted')
            raise
        served=result['model']
        if not re.fullmatch(re.escape(self.model)+r'(?:-\d{4}-\d{2}-\d{2})?',served):result['native_contract_error']='served model differs'
        if self.served_model is not None and served!=self.served_model:result['native_contract_error']='served snapshot drifted'
        if result.get('native_contract_error'):
            self.shared_budget.halt(result['native_contract_error']);raise BudgetHold(result['native_contract_error'])
        self.served_model=served
        return result

    def _send(self,payload:dict,seconds:float)->dict:
        native=responses_payload(payload);deadline=time.monotonic()+seconds
        for slot in self.credit_ledger.available():
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('native request deadline')
            try:
                reply=self._native_http({'key_slot':slot,'payload':native,'timeout':remaining},remaining)
                error=reply.get('transport_error')
                if error:
                    if error['code']in ('insufficient_quota','billing_error') and not error.get('generation_present'):
                        self.credit_ledger.record(slot,self.model,'billing_error',cost='0')
                        self.credit_ledger.exhaust(slot,error['code'])
                        if getattr(self,'on_credit_failover',None):self.on_credit_failover({'key_slot':slot,'reason':error['code']})
                        continue   # same model request, no generated reply/re-ask
                    unknown=error['status']>=500 or error.get('generation_present')
                    self.credit_ledger.record(slot,self.model,'unknown'if unknown else'transport_error',cost=None if unknown else'0')
                    raise ProviderHTTPError(error)
                result=normalized(reply['response'],self.pricing)
                self.credit_ledger.record(slot,self.model,'success',generation=result['id'],usage=result['native_usage'],cost=result['usage']['cost'])
                result['key_slot']=slot
                return result
            except ProviderHTTPError:raise
            except Exception:
                self.credit_ledger.record(slot,self.model,'unknown');raise
        raise CreditExhausted('both OpenAI keys are exhausted')

    def _native_http(self,request:dict,seconds:float)->dict:
        # Only the numeric slot crosses stdin. Keys are never in parent env,
        # arguments, logs, temporary files, sandbox payloads or output.
        env={'PATH':'/usr/bin:/bin','PYTHONDONTWRITEBYTECODE':'1'}
        env.update(getattr(self,'proxy_env',{k:v for k,v in os.environ.items()if k in ('HTTP_PROXY','HTTPS_PROXY','http_proxy','https_proxy')}))
        with tempfile.TemporaryFile()as out,tempfile.TemporaryFile()as err:
            process=subprocess.Popen([sys.executable,'-m','bench.openai_worker'],cwd=Path(__file__).resolve().parents[1],
                stdin=subprocess.PIPE,stdout=out,stderr=err,env=env,start_new_session=True)
            try:process.communicate(json.dumps(request).encode(),timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGKILL);process.wait();raise TimeoutError('native request timeout; cost remains reserved')from None
            out.seek(0);raw=out.read(16*1024**2+1)
            if process.returncode or len(raw)>16*1024**2:raise RuntimeError('native worker failed; cost remains reserved')
            result=json.loads(raw)
            if result.get('worker_failure')=='TimeoutError':raise TimeoutError('native HTTP timeout; cost remains reserved')
            if 'worker_failure'in result:raise RuntimeError('native worker failed; cost remains reserved')
            return result
