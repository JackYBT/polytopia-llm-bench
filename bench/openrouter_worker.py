"""Private-stdin HTTP worker. Its process is killed at the turn deadline."""
import json
import re
import math
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
import sys
import urllib.request
import urllib.error
import http.client

def private_worker_failure(category,exc):
    """Fixed categories only; never exception text, headers, URL or stdin."""
    names={'URLError','TimeoutError','ConnectionError','ConnectionResetError',
           'RemoteDisconnected','IncompleteRead','SSLError','JSONDecodeError',
           'UnicodeDecodeError','ValueError','RuntimeError','OSError','TypeError','KeyError'}
    name=type(exc).__name__
    return {'private_worker_failure':{'version':1,'category':category,
        'exception_type':name if name in names else 'OtherError',
        'generation_cost':'unknown','retry_allowed':False}}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise RuntimeError('API redirect refused')

def retry_after_seconds(value,now=None):
    """Convert a standard numeric or HTTP-date header without returning it raw."""
    if not isinstance(value,str):return None
    try:
        seconds=float(value)
        return max(0,seconds)if math.isfinite(seconds)else None
    except ValueError:pass
    try:
        date=parsedate_to_datetime(value)
        if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
        return max(0,math.ceil((date-(now or datetime.now(timezone.utc))).total_seconds()))
    except (TypeError,ValueError,OverflowError):return None

def safe_error_metadata(data:dict,allowed_provider_names=())->dict:
    """Only documented categorical diagnostics; no raw message/body/headers."""
    error=data.get('error')or{}
    metadata=error.get('metadata')or{} if isinstance(error,dict)else{}
    if not isinstance(metadata,dict):metadata={}
    sources={'openrouter_in_flight_budget','openrouter_key_limit','openrouter_credits','openrouter_guardrail','openrouter_workspace'}
    reasons={'in_flight_budget_exhausted','weight_exceeds_budget'}
    return {'limit_source':metadata.get('limit_source')if isinstance(metadata.get('limit_source'),str)and metadata.get('limit_source')in sources else None,
            'reason':metadata.get('reason')if isinstance(metadata.get('reason'),str)and metadata.get('reason')in reasons else None,
            'provider_name':metadata.get('provider_name')if metadata.get('provider_name')in allowed_provider_names else None,
            'upstream_code_present':metadata.get('provider_code')is not None,
            'gateway_rate_limit_marker':metadata.get('error_type')=='rate_limit_exceeded',
            'routing_category':routing_category(error)}

# Fixed categories for routing refusals (404/400 before generation). Only the
# category name leaves the worker, never the provider's message text.
ROUTING_MARKERS=(('data_policy',('data policy','privacy settings','training')),('parameters',('requested parameters','parameter')),
                 ('provider_filter',('provider','endpoints found')),('model_not_found',('not a valid model','model not found','no such model')))

def routing_category(error)->str|None:
    message=error.get('message')if isinstance(error,dict)else None
    if not isinstance(message,str):return None
    lowered=message.casefold()
    return next((name for name,markers in ROUTING_MARKERS if any(m in lowered for m in markers)),'other')

def documented_pre_generation(status:int,data:dict)->bool:
    # 404 is the smoke's explicit unavailable-route skip, never a retry. Require
    # OpenRouter's structured HTTP error and no generation identifier. Arbitrary
    # upstream HTML, mismatched codes and partial generation remain uncertain.
    structured=not data.get('id') and isinstance(data.get('error'),dict) and data['error'].get('code')==status
    if not structured:return False
    if status in (404,429,503):return True
    metadata=data['error'].get('metadata')
    # Official limits contract: this exact gateway refusal occurs before the
    # provider sees the request. Other 402s are NOT retryable under this rule.
    return (status==402 and isinstance(metadata,dict)
        and metadata.get('limit_source')=='openrouter_in_flight_budget'
        and metadata.get('reason')=='in_flight_budget_exhausted'
        and metadata.get('provider_code')is None
        and metadata.get('provider_name')is None)

def batch_request(request:dict):
    """Only fixed-host batch POST/GET; key arrives on private stdin, never argv."""
    operation=request['operation']
    if operation=='batch_submit':
        url='https://openrouter.ai/api/v1/batches'
        raw=json.dumps(request['payload'],ensure_ascii=False).encode();method='POST'
    elif operation=='batch_get':
        identifier=request['batch_id']
        if not isinstance(identifier,str)or not re.fullmatch(r'batch_[a-zA-Z0-9_-]+',identifier):
            raise ValueError('invalid batch identifier')
        url='https://openrouter.ai/api/v1/batches/'+identifier;raw=None;method='GET'
    else:raise ValueError('unknown private batch operation')
    return urllib.request.Request(url,data=raw,headers={'Authorization':'Bearer '+request['key'],'Content-Type':'application/json'},method=method)

def batch_http(request:dict)->dict:
    req=batch_request(request)
    try:
        with urllib.request.build_opener(NoRedirect).open(req,timeout=request['timeout'])as response:
            body=response.read(16*1024**2+1)
        if len(body)>16*1024**2:raise RuntimeError('batch response too large')
        return json.loads(body)
    except urllib.error.HTTPError as exc:
        # Do not echo upstream error text/metadata/headers. An unknown POST
        # remains fully escrowed by BatchWave; no retry is hidden here.
        return {'transport_error':{'status':exc.code,'pre_generation':False,
            'retry_after':retry_after_seconds(exc.headers.get('Retry-After'))}}

def main():
    request=json.load(sys.stdin)
    if request.get('operation')in ('batch_submit','batch_get'):
        print(json.dumps(batch_http(request)));return
    if request.get('operation')=='key':
        req=urllib.request.Request('https://openrouter.ai/api/v1/key',headers={'Authorization':'Bearer '+request['key']},method='GET')
        try:
            with urllib.request.build_opener(NoRedirect).open(req,timeout=request['timeout'])as response:data=json.load(response)['data']
        except urllib.error.HTTPError as error:
            # Metadata only: preserve the numeric refusal without ever reading
            # or returning the upstream body, headers, URL or credential.
            print(json.dumps({'key_metadata_failure':{'status':int(error.code)}}));return
        print(json.dumps({name:data.get(name)for name in ('limit','limit_remaining','usage','is_free_tier')}));return
    print(json.dumps(chat_http(request)))

def chat_http(request):
    raw=json.dumps(request['payload'],ensure_ascii=False).encode()
    req=urllib.request.Request('https://openrouter.ai/api/v1/chat/completions',data=raw,
        headers={'Authorization':'Bearer '+request['key'],'Content-Type':'application/json'},method='POST')
    opener=urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req,timeout=request['timeout']) as response:
            body=response.read(16*1024**2+1)
    except urllib.error.HTTPError as exc:
        # Retain classification/receipt identifiers for reconciliation. Never
        # print the body: providers can echo prompt text or request metadata.
        data={}
        try:data=json.loads(exc.read(65536))
        except (ValueError,UnicodeError):pass
        return {'transport_error':{'status':exc.code,'generation_id':data.get('id')if isinstance(data.get('id'),str)and re.fullmatch(r'gen-[0-9]+-[A-Za-z0-9]+',data['id'])else None,
            'retry_after':retry_after_seconds(exc.headers.get('Retry-After')),
            'generation_present':bool(data.get('id')),
            'diagnostic':safe_error_metadata(data,request.get('allowed_provider_names',[])),
            'pre_generation':documented_pre_generation(exc.code,data)}}
    except (urllib.error.URLError,TimeoutError,ConnectionError,http.client.IncompleteRead)as exc:
        return private_worker_failure('network_io',exc)
    if len(body)>16*1024**2:raise RuntimeError('response too large')
    # Only API JSON crosses stdout. Never emit the private request/headers.
    try:result=json.loads(body)
    except (ValueError,UnicodeError)as exc:return private_worker_failure('invalid_response_json',exc)
    # These names belong to the private worker/referee, never an upstream
    # HTTP-success body. Reject before it can impersonate a free HTTP retry,
    # a local I/O failure or a durable sent-marker refusal on the host.
    if isinstance(result,dict)and {'private_worker_failure','transport_error','dispatch_blocked'}.intersection(result):
        return private_worker_failure('unexpected_worker_failure',ValueError())
    return result

if __name__=='__main__':
    try:main()
    except Exception as exc:
        # Programming/input/metadata errors are visible as a safe category but
        # remain globally held. Only chat_http's narrow I/O/decode categories
        # can enter the bounded route-local policy.
        print(json.dumps(private_worker_failure('unexpected_worker_failure',exc)))
