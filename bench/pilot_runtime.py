"""Trusted Modal referee runtime. Invoked only by the secret-bound pilot entry."""
import json,time,secrets
from decimal import Decimal,InvalidOperation
from pathlib import Path
from datetime import datetime,timezone,timedelta

def pilot_key_precondition(usage:dict)->dict:
    from .budget import BudgetHold
    values={k:usage.get(k)for k in ('limit','limit_remaining','usage','is_free_tier')}
    try:
        limit=Decimal(str(values['limit']));remaining=Decimal(str(values['limit_remaining']));spent=Decimal(str(values['usage']))
        valid=all(x.is_finite()for x in (limit,remaining,spent))and 0<limit<=10 and remaining>=Decimal('4.95')and spent>=0
    except (InvalidOperation,ValueError,TypeError):valid=False
    if not valid:raise BudgetHold('pilot key numeric precondition failed')
    return values

def run_pilot(payload:dict,*,key:str)->dict:
    import modal
    from .budget import SharedBudget,BudgetHold
    from .campaign import run_batched_game,model_for_route
    from .batched import BatchProfile
    from .engine import new_crazy_game
    from .modal_tool import ModalPython,qualify
    volume=modal.Volume.from_name(payload['volume_name'])
    wallet=SharedBudget(Path('/private/pilot-v4.sqlite'),'4.95',{'api':'3.90','compute':'.25','fees':'.80'},stop_at='3.96',after_commit=volume.commit)
    if payload.get('amendment')in('A1','A2'):
        wallet.release_reviewed_hold('Infra '+payload['amendment']+' recovery, same original wallet',payload['recovery_evidence'])
    wallet.assert_recovered();root=Path('/private')/payload.get('result_dir','results');root.mkdir(exist_ok=True)
    tools_app=modal.App.lookup('polytopia-bench-pilot-tools',create_if_missing=True)
    image=modal.Image.from_id(payload['worker_image_id'])
    backend=ModalPython(modal.Sandbox,tools_app,image,shared_budget=wallet)
    monitor={'api_last':0.,'modal_last':0.,'api_baseline':None,'last_dispatch':0.};events=[];games=[];failure=None
    def journal(value):
        events.append(value)
        with (root/'monitor.jsonl').open('a')as file:file.write(json.dumps(value)+'\n')
        if value.get('type')in ('generation_usage','pilot_stop','live_referee_isolation','mirror_quote'):print(json.dumps(value),flush=True)
        volume.commit()
    def poll(model,force=False):
        now=time.monotonic();report=wallet.report()
        if report['hold']or Decimal(report['charged_usd'])+Decimal(report['pending_usd'])>=Decimal('3.96'):raise BudgetHold('pilot guard stop')
        if force or now-monitor['api_last']>=120:
            usage=model.read_key_usage();monitor['api_last']=now
            if monitor['api_baseline']is None:
                journal({'type':'pilot_key_numeric_precondition','fields':{k:usage.get(k)for k in ('limit','limit_remaining','usage','is_free_tier')}})
                usage=pilot_key_precondition(usage)
            if monitor['api_baseline']is None:monitor['api_baseline']=Decimal(str(usage['usage']))
            charged=Decimal(report['categories']['api']['charged_usd'])
            if Decimal(str(usage['usage']))-monitor['api_baseline']>charged+Decimal('.01'):raise BudgetHold('unattributed key usage')
            journal({'type':'read_only_key_usage','usage':usage,'guard':{k:report[k]for k in ('charged_usd','pending_usd','stop_at_usd')}})
        if force or now-monitor['modal_last']>=600:
            start=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
            rows=modal.Workspace.from_context().billing.report(start=start,end=start+timedelta(hours=1),resolution='h')
            own=[{'app_id':r.object_id,'cost':str(r.cost)}for r in rows if r.object_id in (payload['referee_app_id'],tools_app.app_id)]
            journal({'type':'read_only_Modal_metered_usage','rows':own,'invoice_may_lag':True});monitor['modal_last']=now
    try:
        # Repeat the real immutable-image probe inside the actual referee PID
        # namespace while its key is held only in trusted memory.
        isolation=qualify(backend,json.loads(new_crazy_game(size=14)._game.player_view()))
        journal({'type':'live_referee_isolation','result':isolation,'image_id':payload['worker_image_id']})
        seed=payload.get('same_pilot_seed',secrets.randbits(64));deadline=time.monotonic()+7000
        schedule=[('qwen',None),(None,'qwen')]
        profile=BatchProfile(round_cap=100,requests_per_game=106,completion_tokens=3072,reasoning_tokens=1536,history_turns=0)
        native=[]
        def generation(model,response):
            u=response['usage'];row={'type':'generation_usage','model':model.model,'id':response.get('id'),'provider':response.get('provider'),
                'prompt_tokens':u.get('prompt_tokens'),'completion_tokens':u.get('completion_tokens'),
                'cached_tokens':(u.get('prompt_tokens_details')or{}).get('cached_tokens',0),
                'reasoning_tokens':(u.get('completion_tokens_details')or{}).get('reasoning_tokens'),
                'cost':u.get('cost'),'requested_reasoning':{'effort':'low','max_tokens':1536},
                'reasoning_budget_exceeded':(u.get('completion_tokens_details')or{}).get('reasoning_tokens',0)>1536,
                'budget_support':'explicit_native_budget'if model.reasoning_budget_supported else'low_only;explicit_budget_unsupported_or_unverified','finish_reason':response['choices'][0].get('finish_reason')}
            native.append(row);journal(row)
            # A1 truncation is a no-retry model forfeit TURN, not an infra abort.
        for index,labels in enumerate(schedule):
            if index:
                if deadline-time.monotonic()<6200:break
                peak=max(r['prompt_tokens']for r in native);route=payload['routes']['qwen']['endpoint']['pricing']
                input_bound=max(payload['preregistered_input_token_bound'],peak+16384)
                quote=106*(Decimal(str(input_bound))*max(Decimal(route.get(k,'0'))for k in ('prompt','input_cache_write'))+3072*Decimal(route['completion']))
                r=wallet.report();remaining=Decimal('3.96')-Decimal(r['charged_usd'])-Decimal(r['pending_usd'])
                journal({'type':'mirror_quote','native_max_prompt':peak,'input_bound':input_bound,'all_cold_max_output_api_quote':str(quote),'remaining_stop_envelope':str(remaining)})
                if quote+Decimal('.02')>remaining:break
            models=[]
            for seat,label in enumerate(labels):
                if label is None:models.append(None);continue
                route=payload['routes'][label]
                model=model_for_route(route['model_id'],route['endpoint'],wallet,side_cap='3.90',session_id=secrets.token_hex(16),key=key,paid_enabled=True)
                # Pilot measures best-effort cache retention; an affordable cold
                # miss is recorded, never certified as a hit. Full admission
                # continues to require qualified native receipts.
                model.cache_policy.enforce_qualification=False
                model.before_request=lambda m=model:poll(m)
                model.on_transport_wait=lambda m=model:poll(m)
                model.after_request=lambda response,m=model:generation(m,response)
                models.append(model)
            poll(next(m for m in models if m is not None),force=index==0)
            result=run_batched_game(root/f'game{index}',tuple(models),shared_budget=wallet,profile=profile,wall_seconds=min(6150,deadline-time.monotonic()-60),referee_allocation_id=payload['referee_allocation_id'],
                seed=seed,size=14,tribes=('Bardur','Bardur'),opponent='crazy',win_spec='capital_capture',rules=Path('/reference/RULES.md'),python_backend=backend)
            games.append(result);volume.commit()
            if not result['rated']:raise BudgetHold('pilot infrastructure abort; retain all receipts')
        poll(next(m for m in models if m is not None),force=True)
    except Exception as exc:
        failure=type(exc).__name__;wallet.halt('pilot stopped: '+failure)
        journal({'type':'pilot_stop','failure_type':failure,'qualification_result':getattr(exc,'qualification_result',None)})
    finally:
        active=[]
        for sandbox in modal.Sandbox.list(app_id=tools_app.app_id):
            sandbox.terminate();active.append(sandbox.object_id)
        tools_app.stop()
        remaining=list(modal.Sandbox.list(app_id=tools_app.app_id))
        receipt={'games':games,'attempted_games':len(games),'completed_games':sum(g['rated']for g in games),'rated_games':sum(g['rated']for g in games),'all_rated':len(games)>=1 and all(g['rated']for g in games),
            'failure_type':failure,'wallet':wallet.report(),'monitor':events,'tools_app_id':tools_app.app_id,
            'remaining_tool_sandboxes':len(remaining),'terminated_on_cleanup':active,'rules_sha256':payload['rules_sha256'],
            'protocol_amendment':payload.get('protocol_amendment','A1'),'profile':'14x14Drylands/BardurBardur/Crazy/diplomacyON/capitalonly100rounds/106requests/common3072low/reason1536/50UTF8byte notes','no_training':True,'publication_authorized':False}
        (root/'PILOT-RECEIPT.json').write_text(json.dumps(receipt,indent=2));volume.commit()
    return receipt
