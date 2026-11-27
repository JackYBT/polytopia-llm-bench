"""Guarded batched entry point. No key discovery, credentials from env or launch on import."""
import json
from decimal import Decimal
from pathlib import Path
from functools import partial
from .batched import BatchedTurnSession,BatchProfile
from .budget import SharedBudget,BudgetHold
from .cache_policy import CachePolicy
from .openrouter import OpenRouter
from .game_runner import run_game

def model_for_route(model_id,endpoint,shared_budget,*,side_cap,session_id,key=None,paid_enabled=False,model_class=OpenRouter,model_options=None):
    params=endpoint.get('supported_parameters',[])
    if not {'tools','reasoning'}.issubset(params):raise ValueError('route lacks tools/reasoning')
    pricing=dict(endpoint['pricing'])
    if 'input_cache_read'not in pricing:raise ValueError('route has no cache read quote')
    # Gemini4 supports implicit caching only. Explicit-cache storage pricing
    # and breakpoints apply to older Google models, not this model family.
    google_explicit=model_id.startswith('google/') and not model_id.startswith('google/gemini-4-')
    if google_explicit:
        pricing['input_cache_write']=str(Decimal(pricing['prompt'])+Decimal(pricing.get('input_cache_write','0')))
    explicit=google_explicit or model_id.startswith('qwen/') and 'input_cache_write'in pricing
    mode='anthropic_1h' if model_id.startswith('anthropic/') else 'explicit' if explicit else 'automatic'
    policy=CachePolicy(endpoint['tag'],endpoint['provider_name'],mode,model_id=model_id)
    model=model_class(model_id,pricing,Decimal(str(side_cap)),paid_enabled=paid_enabled,key=key,
                      shared_budget=shared_budget,cache_policy=policy,session_id=session_id,**(model_options or {}))
    model.reasoning_budget_supported=endpoint.get('reasoning',{}).get('supports_max_tokens',False)
    model.fallback_providers=endpoint.get('fallback_providers',[])
    policy.allowed_provider_names=tuple(endpoint.get('fallback_provider_names',[]))
    return model

def run_batched_game(output,models,*,shared_budget,profile=BatchProfile(),profiles=None,wall_seconds=1800,referee_allocation_id=None,session_class=BatchedTurnSession,**kwargs):
    shared_budget.assert_recovered()
    if not 0<wall_seconds<=14400:raise ValueError('bounded referee lifetime required')
    if models[0]is not None and models[0]is models[1]:raise ValueError('separate model account per seat')
    # Fake model objects must declare enabled=False and perform no networking.
    for model in models:
        if model is not None and getattr(model,'enabled',False):
            # Claude Code subscription transport (bench.claude_code): no cash per request; the shared wallet still pays Modal compute.
            known=isinstance(model,OpenRouter) or getattr(model,'subscription_transport',False)
            if not known or model.shared_budget is not shared_budget or model.cache_policy is None:
                raise BudgetHold('paid batched play requires shared wallet and cache/route qualification')
            if model.billing_snapshot():raise BudgetHold('fresh model account required per game seat')
    if any(getattr(m,'enabled',False)for m in models if m is not None):
        from .modal_tool import ModalPython
        backend=kwargs.get('python_backend')
        if not isinstance(backend,ModalPython)or not backend.qualified or backend.shared_budget is not shared_budget:
            raise BudgetHold('paid Python needs qualified Modal and the same compute wallet')
        #1physicalcore+2GiB,full watchdog allocation plus30seconds cleanup.
        if referee_allocation_id is None:
            shared_budget.reserve('compute',Decimal(str(wall_seconds+30))*Decimal('.00002'),{'kind':'referee watchdog allocation; Modal invoice pending'})
        else:
            allocation=next((r for r in shared_budget.report()['attempts']if r['id']==referee_allocation_id),None)
            legacy=allocation is not None and allocation['meta'].get('single_referee_max7230s') and wall_seconds<=7200 and Decimal(allocation['reservation_usd'])>=Decimal('.1268142')
            bounded=allocation is not None and allocation['meta'].get('single_referee_max_seconds',0)>=wall_seconds+30 and Decimal(allocation['reservation_usd'])>=Decimal(str(wall_seconds+30))*Decimal('.00002')
            if allocation is None or allocation['category']!='compute' or not (legacy or bounded):
                raise BudgetHold('whole referee allocation must be reserved before dispatch')
    if profiles is not None and len(profiles)!=2:raise ValueError('one frozen profile per seat')
    def factory(game,model,rules,journal,**options):
        selected=profile if profiles is None else profiles[0 if model is models[0]else 1]
        return session_class(game,model,rules,journal,profile=selected,**options)
    try:result=run_game(output,models,session_factory=factory,wall_seconds=wall_seconds,round_cap=profile.round_cap,**kwargs)
    finally:
        for model in models:
            if model is not None and hasattr(model,'close'):model.close()   # Claude Code transport: stop any blocked CLI
    result['protocol']='batched-v4';result['shared_budget']=shared_budget.report()
    result['cache_qualification']=[None if model is None or not hasattr(model,'cache_policy') else
        {'qualified':model.cache_policy.qualified,'samples':model.cache_policy.samples}for model in models]
    (Path(output)/'game.json').write_text(json.dumps(result,indent=2));return result

def require_live_pilot(receipt,rules):
    import hashlib
    if receipt.get('fake',True) or receipt.get('source')!='live OpenRouter substantive games':raise BudgetHold('live pilot evidence required; fake usage cannot qualify paid caching')
    if receipt.get('completed_games')!=3 or Decimal(str(receipt.get('pending_api_usd','1')))!=0:raise BudgetHold('pilot incomplete or unreconciled')
    if receipt.get('rules_sha256')!=hashlib.sha256(Path(rules).read_bytes()).hexdigest():raise BudgetHold('pilot rules hash differs')
    rows=receipt.get('cache_samples',[])
    if len(rows)<2 or any(not x.get('qualified') for x in rows):raise BudgetHold('live cache samples not qualified')
    if any(str(x.get('generation_id','')).startswith(('fake','synthetic'))or not x.get('generation_id')for x in rows):raise BudgetHold('live generation receipts required')

def production_model_factory(plan:dict,endpoints:dict,key:str):
    """Trusted referee factory; key is explicit, never read from env/argv here.
    The shared API envelope is the local side ceiling too. Sampling quotes are
    not reservation ceilings: one uncached byte-bound request can exceed them.
    """
    if not key:raise ValueError('referee key required')
    def factory(index,session_id,wallet):
        model=plan['models'][index];endpoint=endpoints[model]
        if endpoint['tag']!=plan['provider_only'][index]:raise BudgetHold('endpoint differs from frozen route')
        return model_for_route(model,endpoint,wallet,side_cap=wallet.report()['categories']['api']['limit_usd'],
            session_id=session_id,key=key,paid_enabled=True)
    return factory

def run_adaptive_campaign(output,plan,model_factory,python_backend,*,live_pilot=None,external_evidence=None,roster_certificate=None,offline=False,resume=False,recovery_reason=None):
    """Sequential paired blocks, one wallet, no dropped financial failures.
    model_factory(index,session_id,wallet)->fresh OpenRouter or explicit fake.
    All key/secret management stays in the trusted caller, never the sandbox.
    """
    import secrets,uuid,hashlib,os
    from .adaptive import AdaptiveSchedule,paired_bootstrap,connected
    output=Path(output)
    if resume:
        if not recovery_reason or not (output/'checkpoint.json').is_file():raise BudgetHold('reviewed recovery reason and existing checkpoint required')
    else:output.mkdir(parents=True,exist_ok=False)
    rules=Path(plan['rules']);names=plan['models'];total=Decimal(str(plan['total_cap_usd']))
    if len(names)!=8 or len(set(names))!=8 or total>300:raise ValueError('exact eight-model roster and <=300 envelope required')
    if not offline:
        if not plan.get('spending_authorized',False):raise BudgetHold('no paid launch authorization')
        if plan.get('rules_sha256')!=hashlib.sha256(rules.read_bytes()).hexdigest():raise BudgetHold('frozen rulebook mismatch')
        require_live_pilot(live_pilot or {},rules)
        from .qualification import external_caps,roster_routes
        external_caps(plan,external_evidence or {})
        if not plan.get('task_profile_approved'):raise BudgetHold('proposed 11x11/low-effort task requires explicit ruling')
        roster_routes(plan,roster_certificate or {})
    wallet_path=output/'budget.sqlite' if offline else Path(plan['wallet_path'])
    if resume and not wallet_path.is_file():raise BudgetHold('resume cannot create a new wallet')
    wallet=SharedBudget(wallet_path,total,{'api':total*Decimal('.85'),'compute':total*Decimal('.10'),'fees':total*Decimal('.05')})
    wallet.assert_recovered()
    if not resume and wallet.report()['attempts']:raise BudgetHold('existing campaign wallet requires explicit recovery; never reset budget')
    plan_hash=hashlib.sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest()
    scheduler=AdaptiveSchedule(plan['side_cost_quotes'],float(total*Decimal('.85')),seed_order=plan['seed_order'])
    deals=[];recoveries=[];inflight=None
    if resume:
        saved=json.loads((output/'checkpoint.json').read_text())
        if saved['plan_hash']!=plan_hash or saved['wallet_id']!=wallet.report()['wallet_id']:raise BudgetHold('resume changed frozen plan or wallet')
        deals=saved['deals'];recoveries=saved.get('recoveries',[])+[recovery_reason]
        for deal in deals:
            if deal['rated']:scheduler.add_deal(deal['a'],deal['b'],deal['scores'],cost=deal['api_cost'])
        scheduler.cost[:]=saved['side_quotes']
        if saved.get('inflight'):
            # Never replay a partially executed deal or drop its financial record.
            # The reviewed restart records it as excluded and retries the same
            # scheduled pair on a new private map; all prior spend stays counted.
            deals.append(dict(saved['inflight'],rated=False,reason='interrupted_pair_recovery'))
    else:wallet.reserve('fees',total*Decimal('.85')*Decimal('.055'),{'kind':'credit-purchase upper envelope; invoice pending'})
    scheduler.spent=float(wallet.report()['categories']['api']['charged_usd'])
    def checkpoint():
        state={'plan_hash':plan_hash,'wallet_id':wallet.report()['wallet_id'],'deals':deals,'recoveries':recoveries,
            'inflight':inflight,'side_quotes':scheduler.cost.tolist(),'wallet':wallet.report()}
        temporary=output/'checkpoint.tmp';temporary.write_text(json.dumps(state,indent=2));os.chmod(temporary,0o600)
        os.replace(temporary,output/'checkpoint.json')
    checkpoint()
    failure=None;profile=BatchProfile(completion_tokens=plan.get('profile',{}).get('completion_including_reasoning',2048),effort='low',history_turns=0,requests_per_game=36)
    for block in range(len(scheduler.deals),plan.get('max_deals',64)):
        pair=scheduler.next_pair()
        if pair is None:break
        a,b=pair;seed=secrets.randbits(64);identifier=uuid.uuid4().hex;games=[]
        inflight={'id':identifier,'a':a,'b':b};checkpoint()
        before=Decimal(wallet.report()['categories']['api']['charged_usd'])
        for reverse in (False,True):
            indices=(b,a)if reverse else(a,b)
            try:
                models=tuple(model_factory(index,identifier+f'-{int(reverse)}-{seat}',wallet)for seat,index in enumerate(indices))
                if not offline and any(m.model!=names[index]or m.cache_policy.provider_slug!=plan['provider_only'][index]for m,index in zip(models,indices)):raise BudgetHold('factory changed frozen model/route roster')
                result=run_batched_game(output/identifier/str(int(reverse)),models,shared_budget=wallet,profile=profile,
                    wall_seconds=7200,seed=seed,size=14,tribes=('Bardur','Imperius'),rules=rules,python_backend=python_backend(wallet))
            except Exception as exc:
                failure={'classification':'infrastructure_abort','deal':identifier,'reason':type(exc).__name__};break
            games.append(result)
            if not result['rated']:
                failure={'classification':'infrastructure_abort','deal':identifier,'reason':result['reason']};break
        spent=Decimal(wallet.report()['categories']['api']['charged_usd'])-before
        if failure:
            # Both mirrored results excluded together; cost stays in wallet.
            deals.append({'id':identifier,'a':a,'b':b,'rated':False,'api_cost':str(spent)})
            inflight=None;checkpoint();break
        scores=[]
        for reverse,result in enumerate(games):
            own_seat=1 if reverse else 0;winner=result['winner_seat'];scores.append(.5 if winner is None else float(winner==own_seat))
        scheduler.add_deal(a,b,scores,cost=spent)
        # Refresh sampling quotes only from completed, reconciled paired games.
        # The wallet's per-request worst-case reservation remains independent.
        observations={a:[],b:[]}
        for reverse,result in enumerate(games):
            indices=(b,a)if reverse else(a,b)
            for seat,entry in enumerate(result.get('seats',[])):
                observations[indices[seat]].append(float(entry['accounting']['cost']))
        for index,values in observations.items():
            if values:scheduler.cost[index]=max(.01,.5*scheduler.cost[index]+.5*sum(values)/len(values))
        deals.append({'id':identifier,'a':a,'b':b,'scores':scores,'rated':True,'api_cost':str(spent)})
        inflight=None;checkpoint()
    report={'roster':names,'scope':'14x14,30rounds,common2048low,36requests/side;exploratory rank with ties',
            'fake':offline,'failure':failure,'deals':deals,'recoveries':recoveries,'estimate':scheduler.estimate(),'wallet':wallet.report(),
            'coverage_complete':len(scheduler.deals)>=8 and connected(8,scheduler.records),'publication_authorized':False,
            'unique_order_claimed':False}
    if scheduler.deals:report['paired_bootstrap']=paired_bootstrap(scheduler)
    if scheduler.records:
        import numpy as np
        from .adaptive import posterior
        mean,cov=posterior(8,scheduler.records,200)
        draws=np.random.default_rng(718).multivariate_normal(mean,cov+np.eye(8)*1e-7,size=2000)
        ranks=np.argsort(np.argsort(-draws,axis=1),axis=1)+1
        report['rank_table']=[{'model':name,'elo':float(mean[i]),'expected_rank':float(np.mean(ranks[:,i])),
            'model_based90_rank_interval':[float(np.quantile(ranks[:,i],.05)),float(np.quantile(ranks[:,i],.95))],
            'games':sum(a==i or b==i for a,b,_ in scheduler.records)}for i,name in enumerate(names)]
        report['rank_table'].sort(key=lambda r:r['expected_rank'])
        report['prior_sensitivity']={str(sd):posterior(8,scheduler.records,sd)[0].tolist()for sd in (100,200,400)}
        report['interval_caution']='Approximate Bayesian intervals; adaptive frequentist coverage is not guaranteed. Paired-bootstrap unidentifiable cases remain unbounded. Publish ties and all sample counts.'
    (output/'campaign.json').write_text(json.dumps(report,indent=2));return report


def pilot_evidence(results,rules):
    """Build live qualification only from completed, reconciled native receipts.
    Fake generation/usage packets explicitly cannot produce a live certificate.
    """
    import hashlib
    if len(results)!=3 or any(not r.get('rated')for r in results):raise BudgetHold('three complete pilot games required')
    wallets=[r['shared_budget']for r in results]
    if len({w['wallet_id']for w in wallets})!=1:raise BudgetHold('pilot must share one wallet')
    wallet=wallets[-1]
    if Decimal(wallet['cap_usd'])>Decimal('4.95')or wallet.get('hold'):raise BudgetHold('pilot envelope/hold failed')
    if Decimal(wallet['categories']['api']['pending_usd'])!=0:raise BudgetHold('unreconciled pilot API charge')
    samples=[]
    for r in results:
        for qualification in r['cache_qualification']:
            if qualification is None:continue
            if not qualification['qualified']:raise BudgetHold('pilot cache incomplete')
            for row in qualification['samples'][1:]:
                if row.get('fake')or not str(row.get('generation_id','')).startswith('gen-'):raise BudgetHold('fake receipts cannot qualify real spending')
                samples.append(dict(row,qualified=True))
    result={'source':'live OpenRouter substantive games','fake':False,'completed_games':3,'pending_api_usd':'0',
            'rules_sha256':hashlib.sha256(Path(rules).read_bytes()).hexdigest(),'cache_samples':samples,'wallet':wallet}
    require_live_pilot(result,rules);return result
