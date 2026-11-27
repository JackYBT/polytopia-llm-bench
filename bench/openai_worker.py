"""Trusted one-request native OpenAI worker; fixed HTTPS origin, key read afresh.

Input contains a numeric key slot and request, never a credential. Output has
the model response or fixed error categories, never headers or raw error text.
"""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import stat
import sys
import urllib.error
import urllib.request

KEYS=Path.home()/'.config/openai'
URL='https://api.openai.com/v1/responses'
MAX_BYTES=16*1024**2


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def read_key(slot:int)->str:
    if type(slot)is not int or slot not in (1,2):raise ValueError('key slot1 or2 required')
    file=KEYS/('api_key'if slot==1 else'api_key_2')
    fd=os.open(file,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        meta=os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode)or stat.S_IMODE(meta.st_mode)!=0o600 or meta.st_uid!=os.getuid():
            raise ValueError('key must be an own0600 regular file')
        raw=os.read(fd,16385)
        if not raw or len(raw)>16384:raise ValueError('key file length invalid')
        return raw.decode().strip()
    finally:os.close(fd)


def error_category(data:dict,status:int)->str:
    error=data.get('error')or{}
    labels=(error.get('code'),error.get('type'))
    if 'insufficient_quota'in labels:return'insufficient_quota'
    if status==402 or any(label in ('credit_balance_exhausted','credit_balance_too_low','credits_exhausted','usage_limit_reached') or
                         isinstance(label,str)and label.startswith('billing_')for label in labels):
        return'billing_error'
    return'rate_limit_exceeded'if error.get('code')=='rate_limit_exceeded'else'other'


def perform(request:dict)->dict:
    from bench.openrouter_worker import retry_after_seconds
    key=read_key(request['key_slot'])
    try:
        metadata=request.get('operation')=='models'
        if request.get('operation')not in (None,'models'):raise ValueError('unsupported native operation')
        payload=request.get('payload')
        if not metadata and payload.get('model')not in ('gpt-6.1-sol','gpt-6-astra','gpt-6-luna'):raise ValueError('unregistered native model')
        outgoing=urllib.request.Request('https://api.openai.com/v1/models'if metadata else URL,
            data=None if metadata else json.dumps(payload).encode(),method='GET'if metadata else'POST',headers={
            'Authorization':'Bearer '+key,'Content-Type':'application/json'})
        opener=urllib.request.build_opener(NoRedirect())
        try:
            with opener.open(outgoing,timeout=request['timeout'])as response:
                tls=None
                if metadata:
                    try:
                        sock=response.fp.raw._sock;cert=sock.getpeercert()
                        tls={'issuer':dict(item for group in cert['issuer']for item in group),
                             'subject':dict(item for group in cert['subject']for item in group),
                             'peer_sha256':hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest(),
                             'hostname_checked':sock.context.check_hostname,'verify_mode':int(sock.context.verify_mode)}
                    except (AttributeError,KeyError,TypeError):pass
                raw=response.read(MAX_BYTES+1)
                if len(raw)>MAX_BYTES:raise ValueError('native response over bound')
                data=json.loads(raw)
                if metadata:return {'model_ids':[m['id']for m in data['data']if m['id']in ('gpt-6.1-sol','gpt-6-astra','gpt-6-luna')],
                                    'metadata_only':True,'generation_calls':0,'tls':tls}
                return {'response':data}
        except urllib.error.HTTPError as error:
            try:data=json.loads(error.read(MAX_BYTES))
            except (ValueError,UnicodeError):data={}
            generated=bool(data.get('usage')or data.get('output')or str(data.get('id','')).startswith('resp_'))
            return {'transport_error':{'status':error.code,'code':error_category(data,error.code),
                'pre_generation':error.code<500 and not generated,'generation_present':generated,
                'retry_after':retry_after_seconds(error.headers.get('Retry-After'))}}
    finally:key=None


def main()->None:
    try:
        raw=sys.stdin.buffer.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:raise ValueError('request over bound')
        result=perform(json.loads(raw))
    except Exception as error:
        result={'worker_failure':type(error).__name__}  # exceptions may quote headers/keys: never serialize their text
    sys.stdout.write(json.dumps(result))


if __name__=='__main__':main()
