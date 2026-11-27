"""Secret-bound Modal SMOKE runtime. No launch/import side effect or key lookup."""
from __future__ import annotations

from datetime import datetime,timezone,timedelta
from decimal import Decimal,InvalidOperation
from functools import partial
import hashlib
import json
import math
from pathlib import Path
import secrets
import time

from .budget import BudgetHold,SharedBudget


def smoke_key_gate(value:dict)->dict:
    fields={key:value.get(key)for key in ('limit','limit_remaining','usage','is_free_tier')}
    try:
        limit,remaining,used=(Decimal(str(fields[k]))for k in ('limit','limit_remaining','usage'))
        if not all(v.is_finite()for v in (limit,remaining,used))or not 0<limit<=300 or remaining<12 or used<0:
            raise ValueError('bounded smoke key required')
    except (ValueError,TypeError,InvalidOperation):
        raise BudgetHold('smoke key numeric gate failed')from None
    return fields


def run_smoke_remote(payload:dict,*,key:str)->dict:
    import modal
    from .campaign import model_for_route,run_batched_game
    from .engine import new_crazy_game
    from .modal_tool import ModalPython,qualify
    from .openrouter import OpenRouter,ProviderHTTPError
    from .smoke import run_smoke
    from .track2 import FINAL_PROFILE,GameContext,MemoryStore,Track2TurnSession,game_summary,outcome_for_model,reflect

    volume=modal.Volume.from_name(payload['volume_name'])
    wallet=SharedBudget(Path('/private/smoke.sqlite'),15,{'api':13,'compute':1,'fees':1},stop_at=12,after_commit=volume.commit)
    wallet.assert_recovered()
    root=Path('/private/results');root.mkdir(exist_ok=True)
    plan=payload['plan'];rules=Path('/reference/RULES.md')
    if hashlib.sha256(rules.read_bytes()).hexdigest()!=plan['rules_sha256']:
        raise BudgetHold('immutable referee rulebook differs from preregistration')
    tools_app=modal.App.lookup('polytopia-bench-smoke-tools-20261111',create_if_missing=True)
    backend=ModalPython(modal.Sandbox,tools_app,modal.Image.from_id(plan['worker_image_id']),shared_budget=wallet)
    # Read-only metadata transport cannot dispatch a generation (enabled=False).
    control=OpenRouter('metadata-only',{},Decimal(0),key=key)
    monitor={'baseline':None,'last_key':0.,'last_modal':0.,'modal_usd':'0'}
    deadline=time.monotonic()+7000;events=[];native=[];games_started=0

    def log(event:dict)->None:
        events.append(event)
        with (root/'monitor.jsonl').open('a')as stream:stream.write(json.dumps(event)+'\n')
        volume.commit()
        if event['type']in ('numeric_key_preflight','isolation','smoke_game_end','smoke_stop'):
            print(json.dumps(event),flush=True)

    def poll(force=False):
        now=time.monotonic();report=wallet.report()
        if report['hold']or Decimal(report['charged_usd'])+Decimal(report['pending_usd'])>=12:
            raise BudgetHold('smoke shared guard stop')
        usage=None
        if force or now-monitor['last_key']>=120:
            usage=control.read_key_usage();monitor['last_key']=now
            if monitor['baseline']is None:
                usage=smoke_key_gate(usage);monitor['baseline']=Decimal(str(usage['usage']))
                log({'type':'numeric_key_preflight','fields':usage})
            delta=Decimal(str(usage['usage']))-monitor['baseline']
            envelope=Decimal(report['categories']['api']['charged_usd'])+Decimal(report['categories']['api']['pending_usd'])
            if delta>envelope+Decimal('.000001'):
                wallet.halt('unattributed key usage');raise BudgetHold('key usage exceeds owned receipt envelope')
            log({'type':'numeric_key_poll','fields':usage,'owned_delta_usd':str(delta),
                 'guard_charged_usd':report['charged_usd'],'guard_pending_usd':report['pending_usd']})
        if force or now-monitor['last_modal']>=600:
            start=datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
            rows=modal.Workspace.from_context().billing.report(start=start,end=start+timedelta(days=1),resolution='h')
            cost=sum((Decimal(str(row.cost))for row in rows if row.object_id in (payload['referee_app_id'],tools_app.app_id)),Decimal(0))
            monitor['last_modal']=now;monitor['modal_usd']=str(cost)
            compute=report['categories']['compute']
            if cost>Decimal(compute['charged_usd'])+Decimal(compute['pending_usd'])+Decimal('.001'):
                wallet.halt('Modal bill exceeds compute escrow');raise BudgetHold('compute receipt exceeds reserve')
            log({'type':'modal_billing_poll','owned_cost_usd':str(cost),'invoice_may_lag':True})
        return {'key_usage':[usage or control.read_key_usage()],'modal_cost_usd':monitor['modal_usd'],'invoice_may_lag':True}

    def generation(model,response):
        usage=response['usage'];entry={'model':model.model,'generation_id':response.get('id'),'provider':response.get('provider'),
            'prompt_tokens':usage.get('prompt_tokens'),'completion_tokens':usage.get('completion_tokens'),
            'cached_tokens':(usage.get('prompt_tokens_details')or{}).get('cached_tokens',0),
            'reasoning_tokens':(usage.get('completion_tokens_details')or{}).get('reasoning_tokens'),
            'cost_usd':usage.get('cost'),'finish_reason':response['choices'][0].get('finish_reason'),
            'reasoning_request':1536,'effort':'low','explicit_budget_supported':model.reasoning_budget_supported}
        native.append(entry);log({'type':'generation',**entry})

    def run_one(job,wallet_argument):
        nonlocal games_started
        if wallet_argument is not wallet:raise BudgetHold('smoke wallet substitution')
        if deadline-time.monotonic()<120:raise BudgetHold('referee lifetime nearly exhausted')
        route=payload['routes'][job['model']]
        model=model_for_route(job['model'],route['endpoint'],wallet,side_cap=13,session_id=secrets.token_hex(16),key=key,paid_enabled=True)
        model.cache_policy.enforce_qualification=False  # measure, never certify a miss as a hit
        model.before_request=poll;model.on_transport_wait=poll
        model.after_request=lambda response:generation(model,response)
        index=games_started;games_started+=1
        context=None
        if job['notebook_enabled']:
            context=GameContext(0,MemoryStore(root/'notebook',3072),math.inf,{'wins':0,'losses':0},series_games=1,final=True)
        receipt=run_batched_game(root/f'game{index:02d}',(model,None),shared_budget=wallet,profile=FINAL_PROFILE,
            wall_seconds=min(3600,deadline-time.monotonic()-60),referee_allocation_id=payload['referee_allocation_id'],
            session_class=partial(Track2TurnSession,track2=context),seed=job['seed'],size=14,tribes=('Bardur','Bardur'),
            preset='Dryland',opponent='crazy',win_spec='capital_capture',rules=rules,python_backend=backend)
        receipt['model']=job['model']
        if not receipt['rated']:
            attempts=model.billing_snapshot()
            refusal=next((attempt for attempt in attempts if attempt.get('http_status')==404 and attempt.get('charged_usd')=='0'),None)
            if refusal and all(attempt.get('charged_usd')=='0'for attempt in attempts):
                raise ProviderHTTPError({'status':404,'pre_generation':True,'diagnostic':refusal.get('diagnostic')})
        if context is not None and receipt['rated']:
            summary=game_summary(context.session.turn_log,outcome_for_model(receipt),16384)
            receipt['reflection']=reflect(context.session,summary,600)
            receipt['notebook_bytes']=len(context.memory.read().encode())
            receipt['notebook_sha256']=hashlib.sha256(context.memory.read().encode()).hexdigest()
            receipt['post_reflection_accounting']=context.session.account.report()
        (root/f'game{index:02d}'/'game.json').write_text(json.dumps(receipt,indent=2));volume.commit()
        log({'type':'smoke_game_end','model':job['model'],'track':2 if job['notebook_enabled']else 1,
             'rated':receipt['rated'],'reason':receipt['reason'],'rounds':receipt['result']['turn']+1,
             'api_cost_usd':receipt['confirmed_cost_usd']})
        return receipt

    def cleanup():
        terminated=[]
        for sandbox in modal.Sandbox.list(app_id=tools_app.app_id):sandbox.terminate();terminated.append(sandbox.object_id)
        tools_app.stop()
        remaining=len(list(modal.Sandbox.list(app_id=tools_app.app_id)))
        return {'containers_remaining':remaining,'tools_app_id':tools_app.app_id,'terminated':terminated,
                'referee_stop_and_zero_container_check':'host launcher after return'}

    def save(result):
        result['native_usage']=native
        temporary=root/'SMOKE-RECEIPT.tmp';temporary.write_text(json.dumps(result,indent=2));temporary.replace(root/'SMOKE-RECEIPT.json');volume.commit()

    try:
        poll(True)
        qualification_game=new_crazy_game(size=14)
        if not hasattr(qualification_game._game,'forfeit_turn'):
            raise BudgetHold('trusted engine missing mandatory-turn amendment')
        qualification=qualify(backend,json.loads(qualification_game._game.player_view()))
        log({'type':'isolation','result':qualification,'image_id':plan['worker_image_id']})
        evidence=dict(payload['evidence'],real_image_isolation_passed=True)
        result=run_smoke(plan,evidence,wallet,run_one=run_one,poll_billing=lambda w:poll(True),stop_owned_apps=cleanup,save=save)
    except Exception as exc:
        wallet.halt('smoke precondition stop: '+type(exc).__name__)
        log({'type':'smoke_stop','failure_type':type(exc).__name__,'model_calls':len(native)})
        result={'failure':type(exc).__name__,'games':[],'native_usage':native,'cleanup':cleanup(),'wallet':wallet.report(),'full_run_started':False}
        save(result)
    return {'failure':result['failure'],'games':[{ 'model':r['model'],'track':r['track'],'finished':r['finished'],'skip':r.get('skip')}for r in result['games']],
            'wallet':wallet.report(),'cleanup':result['cleanup'],'results_on_volume':'/results','model_calls':len(native)}
