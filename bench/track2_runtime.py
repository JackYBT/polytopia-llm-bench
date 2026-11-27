"""Trusted Modal referee for a Track 2 series. Invoked only by the secret-bound launcher.

The OpenRouter key lives only in this process's memory and the private-stdin
HTTP worker. Model tools run in separate no-network Sandboxes (Track 1's
qualified worker image). The model never receives true state, seeds or Crazy.
"""
from datetime import datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation
import hashlib
import json
from pathlib import Path
import secrets
import time

KEY_FIELDS=('limit','limit_remaining','usage','is_free_tier')
MODAL_POLL_SECONDS=600

def key_precondition(usage:dict,floor:Decimal)->dict:
    """Numeric gate on the shared pilot key: Track 1's envelope plus ours must remain."""
    from .budget import BudgetHold
    values={k:usage.get(k)for k in KEY_FIELDS}
    try:
        limit=Decimal(str(values['limit']));remaining=Decimal(str(values['limit_remaining']));spent=Decimal(str(values['usage']))
        valid=all(x.is_finite()for x in (limit,remaining,spent))and 0<limit<=10 and remaining>=floor and spent>=0
    except (InvalidOperation,ValueError,TypeError):valid=False
    if not valid:raise BudgetHold('track2 key numeric precondition failed')
    return values

def generation_row(model,response:dict)->dict:
    usage=response['usage'];details=usage.get('completion_tokens_details')or{}
    return {'type':'generation_usage','model':model.model,'id':response.get('id'),'provider':response.get('provider'),
            'prompt_tokens':usage.get('prompt_tokens'),'completion_tokens':usage.get('completion_tokens'),
            'cached_tokens':(usage.get('prompt_tokens_details')or{}).get('cached_tokens',0),'reasoning_tokens':details.get('reasoning_tokens'),
            'cost':usage.get('cost'),'finish_reason':response['choices'][0].get('finish_reason'),'utc':time.time()}

def run_track2_remote(payload:dict,*,key:str)->dict:
    import modal
    from .budget import SharedBudget,BudgetHold
    from .campaign import model_for_route
    from .engine import new_crazy_game
    from .modal_tool import ModalPython,qualify
    from .track2 import MemoryStore,TimeLimitReached,Track2Profile,run_track2
    from .batched import BatchProfile
    rules=Path('/reference/RULES.md')
    if hashlib.sha256(rules.read_bytes()).hexdigest()!=payload['rules_sha256']:raise BudgetHold('image rulebook differs from frozen hash')
    volume=modal.Volume.from_name(payload['volume_name'])
    caps=payload['caps']
    wallet=SharedBudget(Path('/private/track2-wallet.sqlite'),caps['total'],caps['categories'],stop_at=caps['stop_at'],after_commit=volume.commit)
    wallet.assert_recovered()
    if payload['referee_allocation_id'] is None:
        wallet.reserve('compute','.02',{'kind':'relaunch referee image layer; invoice pending'})
        payload=dict(payload,referee_allocation_id=wallet.reserve('compute','.1268142',{'single_referee_max7230s':True,'kind':'relaunch referee max 7,200 s + 30 s; invoice pending'}))
    root=Path('/private')/payload['result_dir'];root.mkdir(parents=True,exist_ok=False)
    tools_app=modal.App.lookup(payload['tools_app_name'],create_if_missing=True)
    backend=ModalPython(modal.Sandbox,tools_app,modal.Image.from_id(payload['worker_image_id']),shared_budget=wallet)
    stop_at=Decimal(caps['stop_at']);floor=Decimal(payload['key_floor_usd'])
    monitor={'baseline':None,'modal_last':0.,'last_dispatch':0.};events=[];receipt=None;failure=None
    def journal(value):
        events.append(value)
        with (root/'monitor.jsonl').open('a')as stream:stream.write(json.dumps(value)+'\n')
        if value.get('type')in('track2_game','track2_stop','live_referee_isolation','key_precondition'):print(json.dumps(value),flush=True)
        volume.commit()
    def guard():
        report=wallet.report()
        if report['hold']or Decimal(report['charged_usd'])+Decimal(report['pending_usd'])>=stop_at:raise BudgetHold('track2 stop threshold')
        return report
    def poll_key(model):
        usage=model.read_key_usage();report=guard()
        if monitor['baseline']is None:
            journal({'type':'key_precondition','fields':key_precondition(usage,floor)})
            monitor['baseline']=Decimal(str(usage['usage']))
        elif Decimal(str(usage['limit_remaining']))<floor-Decimal(caps['total']):raise BudgetHold('key remaining below Track 1 envelope')
        charged=Decimal(report['categories']['api']['charged_usd'])
        if Decimal(str(usage['usage']))-monitor['baseline']>charged+Decimal('.01'):raise BudgetHold('unattributed key usage')
        journal({'type':'key_usage','usage':{k:usage.get(k)for k in KEY_FIELDS},'wallet':{k:report[k]for k in('charged_usd','pending_usd','stop_at_usd')},'utc':time.time()})
    def poll_modal(force=False):
        if not force and time.monotonic()-monitor['modal_last']<MODAL_POLL_SECONDS:return
        start=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
        rows=modal.Workspace.from_context().billing.report(start=start-timedelta(hours=1),end=start+timedelta(hours=1),resolution='h')
        own=[{'app_id':r.object_id,'cost':str(r.cost)}for r in rows if r.object_id in(payload['referee_app_id'],tools_app.app_id)]
        journal({'type':'modal_metered_usage','rows':own,'invoice_may_lag':True,'utc':time.time()});monitor['modal_last']=time.monotonic()
    def before(model):
        # Checked before every attempt, including A2 transport retries.
        if time.monotonic()>=deadline:raise TimeLimitReached('no paid request after X')
        guard();poll_modal()
        wait=payload['min_request_spacing_seconds']-(time.monotonic()-monitor['last_dispatch'])
        if wait>0:time.sleep(wait)
        monitor['last_dispatch']=time.monotonic()
    def after(model,response):
        journal(generation_row(model,response))
        # The paid reply is already settled; a failed metadata read is retried
        # on the next call, and only repeated failures stop the series.
        try:poll_key(model);monitor['key_failures']=0
        except BudgetHold:raise
        except Exception as exc:
            monitor['key_failures']=monitor.get('key_failures',0)+1
            journal({'type':'key_usage_read_failed','failure_type':type(exc).__name__,'consecutive':monitor['key_failures']})
            if monitor['key_failures']>=3:raise BudgetHold('key usage unreadable three times')
    deadline=float('inf')
    route=payload['route']
    def factory(index):
        model=model_for_route(route['model_id'],route['endpoint'],wallet,side_cap=caps['categories']['api'],session_id=secrets.token_hex(16),key=key,paid_enabled=True)
        # Cache hits are measured, not certified, exactly as in Track 1's pilot.
        model.cache_policy.enforce_qualification=False
        model.before_request=lambda m=model:before(m)
        model.on_transport_wait=lambda m=model:guard()
        model.after_request=lambda response,m=model:after(m,response)
        return model
    try:
        probe=factory(-1);poll_key(probe);poll_modal(force=True)
        isolation=qualify(backend,json.loads(new_crazy_game(size=14)._game.player_view()))
        journal({'type':'live_referee_isolation','result':isolation,'image_id':payload['worker_image_id']})
        profile=Track2Profile(x_seconds=payload['x_seconds'],game=BatchProfile(**payload['batch_profile']),memory_bytes=payload['memory_bytes'],
                              max_games=payload['max_games'])
        memory=MemoryStore(Path('/private')/payload['memory_dir'],profile.memory_bytes)
        start=time.monotonic();deadline=start+profile.x_seconds
        receipt=run_track2(root/'series',factory,profile=profile,wallet=wallet,memory=memory,master_seed=secrets.randbits(64),rules=rules,start=start,
                           python_backend=backend,referee_allocation_id=payload['referee_allocation_id'],
                           on_game=lambda row:journal({'type':'track2_game',**{k:row[k]for k in('game','model_seat','outcome','final_turn','wall_seconds','model_requests','forfeit_turns','transport_failures','reflection')},
                                                       'cost':row['accounting']['cost'],'cached_tokens':row['accounting']['cached_tokens'],'prompt_tokens':row['accounting']['prompt_tokens']}))
        poll_modal(force=True)
    except Exception as exc:
        failure=type(exc).__name__;wallet.halt('track2 stopped: '+failure)
        journal({'type':'track2_stop','failure_type':failure,'detail':str(exc)[:200]if isinstance(exc,BudgetHold)else None,'qualification_result':getattr(exc,'qualification_result',None)})
    finally:
        terminated=[]
        for sandbox in modal.Sandbox.list(app_id=tools_app.app_id):sandbox.terminate();terminated.append(sandbox.object_id)
        tools_app.stop()
        remaining=len(list(modal.Sandbox.list(app_id=tools_app.app_id)))
        final={'series':receipt,'failure_type':failure,'wallet':wallet.report(),'monitor':events,'tools_app_id':tools_app.app_id,
               'remaining_tool_sandboxes':remaining,'terminated_on_cleanup':terminated,'rules_sha256':payload['rules_sha256'],
               'memory_final':MemoryStore(Path('/private')/payload['memory_dir'],payload['memory_bytes']).read(),'publication_authorized':False}
        (root/'TRACK2-RECEIPT.json').write_text(json.dumps(final,indent=2));volume.commit()
    return final

PROBE_PROMPT=[{'role':'user','content':'Reply with the single word OK.'}]
PROBE_TOOL=[{'type':'function','function':{'name':'ok','description':'Say OK.','parameters':{'type':'object','properties':{},'additionalProperties':False}}}]

def probe_payload(model:str,*,only:list|None,require:bool,tools:bool)->dict:
    payload={'model':model,'messages':PROBE_PROMPT,'max_tokens':64,'reasoning':{'effort':'low'},'usage':{'include':True},
             'provider':{'require_parameters':require,'allow_fallbacks':only is None}}
    if only:payload['provider']['only']=only
    if tools:payload.update(tools=PROBE_TOOL,tool_choice='auto')
    return payload

def probe_routes(payload:dict,*,key:str)->dict:
    """Read-only key metadata plus tiny routing probes; reconciles a no-generation 404."""
    import modal
    from .budget import SharedBudget
    from .openrouter import OpenRouter,ProviderHTTPError,assert_offline_payload
    volume=modal.Volume.from_name(payload['volume_name']);caps=payload['caps']
    wallet=SharedBudget(Path('/private/track2-wallet.sqlite'),caps['total'],caps['categories'],stop_at=caps['stop_at'],after_commit=volume.commit)
    client=OpenRouter('probe',{},Decimal(0),paid_enabled=True,key=key)
    before=client.read_key_usage();rows=[]
    evidence={'key_usage_at_dryrun_start':payload['known_usage'],'key_usage_now':before.get('usage')}
    # A 404 refusal is pre-generation. Settle it at zero only if the key's own
    # meter shows no charge since the dry run's first read.
    if Decimal(str(before['usage']))==Decimal(payload['known_usage']):
        for attempt in wallet.report()['attempts']:
            if attempt['category']=='api' and attempt['charged_usd'] is None:
                wallet.settle(attempt['id'],0,'http-404-no-generation;key-usage-unchanged-'+payload['known_usage'])
                evidence.setdefault('settled_zero',[]).append(attempt['id'])
    for label,(model,only,require,tools) in payload['probes'].items():
        body=probe_payload(model,only=only,require=require,tools=tools);assert_offline_payload(body)
        reservation=wallet.reserve('api','.002',{'kind':'route probe','label':label})
        try:
            result=client._private_http({'key':key,'payload':body,'timeout':60,'allowed_provider_names':payload['provider_names']},70)
            cost=Decimal(str(result['usage']['cost']));wallet.settle(reservation,cost,result.get('id'))
            rows.append({'label':label,'status':200,'provider':result.get('provider'),'cost':str(cost),'finish':result['choices'][0].get('finish_reason')})
        except ProviderHTTPError as exc:
            rows.append({'label':label,'status':exc.status,'generation_present':exc.has_generation,'diagnostic':exc.diagnostic,'reservation':reservation})
    after=client.read_key_usage()
    delta=Decimal(str(after['usage']))-Decimal(str(before['usage']))
    paid=sum(Decimal(r['cost'])for r in rows if r['status']==200)
    if abs(delta-paid)<=Decimal('.0001'):
        for r in rows:
            if r['status']!=200 and not r['generation_present']:wallet.settle(r.pop('reservation'),0,'probe-http-%s-no-generation;key-delta-matches'%r['status'])
    volume.commit()
    return {'evidence':evidence,'probes':rows,'key_delta':str(delta),'paid_probes':str(paid),'key_after':{k:after.get(k)for k in KEY_FIELDS},'wallet':wallet.report()}
