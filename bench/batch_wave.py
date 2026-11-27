"""Durable single-model OpenRouter batch wave, no key lookup or implicit retry.

Caller supplies private referee HTTP. POST uses the ordinary model slug, pins
the provider at batch TOP LEVEL and escrows the entire uncancellable wave.
One request per active game may enter a wave. Learning lineages stay serial;
this module never invents speculative future observations or notebook updates.
"""
from __future__ import annotations

import copy
import json
import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable

from .budget import BudgetHold, SharedBudget
from .openrouter import request_reservation

FINAL = ('completed', 'failed', 'expired', 'cancelled')


class PrivateBatchHTTP:
    """Bind the existing trusted referee transport, never a contestant worker.

    Construct only after the referee's named-secret/preflight gate. The key is
    sent by that transport over private stdin, as for synchronous requests.
    This object has no key discovery or environment fallback.
    """
    def __init__(self, transport, *, timeout: float = 30) -> None:
        if not transport.enabled or not transport.key or not 0 < timeout <= 60:
            raise BudgetHold('enabled secret-bound referee transport required')
        self.transport,self.timeout=transport,timeout

    def submit(self,payload:dict)->dict:
        return self.transport._private_http({'operation':'batch_submit','key':self.transport.key,
            'payload':payload,'timeout':self.timeout},self.timeout)

    def get(self,identifier:str)->dict:
        return self.transport._private_http({'operation':'batch_get','key':self.transport.key,
            'batch_id':identifier,'timeout':self.timeout},self.timeout)


class BatchWave:
    def __init__(self, root: Path, wallet: SharedBudget) -> None:
        self.root, self.wallet = Path(root), wallet
        self.path = self.root/'wave.json'
        self.state = json.loads(self.path.read_text()) if self.path.exists() else None
        if self.state and self.state['wallet_id'] != wallet.report()['wallet_id']:
            raise BudgetHold('batch wave cannot move to a fresh wallet')

    def save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        with temporary.open('w') as stream:
            json.dump(self.state, stream, ensure_ascii=False, indent=2)
            stream.flush();os.fsync(stream.fileno())
        os.chmod(temporary,0o600);os.replace(temporary,self.path)

    def prepare(self, model: str, provider: str, jobs: list[dict], pricing: dict,
                *, qualified_provider_names: tuple[str,...]) -> dict:
        if self.state is not None:
            raise BudgetHold('existing wave cannot be replaced or resubmitted')
        if model.endswith(':batch') or not jobs or not qualified_provider_names:
            raise ValueError('normal model slug and qualified batch provider required')
        ids, games, requests = set(), set(), []
        for job in jobs:
            identifier, game = job['custom_id'], job['game_id']
            if not isinstance(identifier,str)or identifier in ids or game in games or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',identifier):
                raise ValueError('one unique request per active game in a wave')
            ids.add(identifier);games.add(game)
            body = copy.deepcopy(job['body'])
            if body.get('model',model) != model or body.get('stream',False):
                raise ValueError('same model, nonstreaming batch required')
            if not 0 < body.get('max_tokens',0) <= 3072 or 'reasoning' not in body:
                raise ValueError('common completion/reasoning contract required')
            if body['reasoning'] not in ({'effort':'low'},{'max_tokens':1536}):
                raise ValueError('reasoning budget1536/low cannot be reduced')
            body.pop('provider',None)  # Sync routing here would NOT pin a batch.
            body['model']=model
            requests.append({'custom_id':identifier,'body':body})
        payload = {'endpoint':'/v1/chat/completions','model':model,
                   'provider':{'only':[provider],'allow_fallbacks':False},
                   'completion_window':'24h','requests':requests}
        reservation = sum((request_reservation(r['body'],pricing)for r in requests),Decimal(0))
        self.state={'phase':'prepared','payload':payload,'reservation_usd':str(reservation),
                    'qualified_provider_names':list(qualified_provider_names),'wallet_id':self.wallet.report()['wallet_id']}
        self.save()
        return copy.deepcopy(payload)

    def submit(self, private_post: Callable) -> dict:
        if not self.state or self.state['phase'] != 'prepared':
            raise BudgetHold('a submitted/unknown batch is never posted again')
        self.wallet.assert_recovered()
        reservation=self.wallet.reserve('api',self.state['reservation_usd'],{'kind':'uncancellable batch wave','model':self.state['payload']['model']})
        self.state.update(phase='posting',reservation_id=reservation)
        self.save()  # Persist uncertainty BEFORE sending POST.
        try:
            receipt=private_post(copy.deepcopy(self.state['payload']))
            identifier=receipt.get('id')
            if not isinstance(identifier,str)or not re.fullmatch(r'batch_[a-zA-Z0-9_-]+',identifier):
                raise BudgetHold('batch ID missing; cannot safely resubmit')
            if receipt.get('provider') not in self.state['qualified_provider_names']:
                raise BudgetHold('batch provider differs from qualified route')
            self.state.update(phase='submitted',batch_id=identifier)
            self.save()
            return {'batch_id':identifier,'phase':'submitted'}
        except Exception:
            self.state['phase']='submission_unknown';self.save()
            self.wallet.uncertain(reservation)
            raise

    def poll(self, private_get: Callable) -> dict:
        if not self.state or self.state['phase']!='submitted':
            raise BudgetHold('poll an admitted batch ID only')
        receipt=private_get(self.state['batch_id'])
        if receipt.get('id')!=self.state['batch_id']or receipt.get('provider') not in self.state['qualified_provider_names']:
            raise BudgetHold('batch receipt identity/provider differs')
        status=receipt.get('status')
        if status not in FINAL:
            if status not in ('validating','in_progress','finalizing'):
                raise BudgetHold('unknown batch state')
            return {'phase':status,'batch_id':self.state['batch_id']}
        if status=='completed'and receipt.get('results') is None:
            return {'phase':'results_pending','batch_id':self.state['batch_id']}
        try:
            cost=Decimal(str(receipt['usage']['cost']))
            if not cost.is_finite()or cost<0:
                raise ValueError('finite final aggregate cost required')
        except (KeyError,TypeError,ValueError,InvalidOperation):
            self.wallet.uncertain(self.state['reservation_id'],self.state['batch_id'])
            raise BudgetHold('batch cost unknown; full wave remains escrowed') from None
        expected={r['custom_id']for r in self.state['payload']['requests']}
        responses={}
        for row in receipt.get('results')or[]:
            identifier=row.get('custom_id')
            if identifier not in expected or identifier in responses:
                raise BudgetHold('duplicate or foreign batch result')
            response=row.get('response')
            if response and response.get('status_code')==200:
                body=response['body']
                if body.get('model')!=self.state['payload']['model']:
                    raise BudgetHold('batch serving model differs')
                responses[identifier]={'response':body}
            else:
                # No raw provider error text/metadata/headers in transcripts.
                responses[identifier]={'infrastructure_error':True}
        for identifier in expected-responses.keys():
            responses[identifier]={'infrastructure_error':True,'missing_result':True}
        self.state.update(phase='reconciling',status=status,cost_usd=str(cost),results=responses)
        self.save()
        self.wallet.settle(self.state['reservation_id'],cost,self.state['batch_id'])
        self.state['phase']='finished';self.save()
        return {'phase':'finished','status':status,'cost_usd':str(cost),'results':responses}
