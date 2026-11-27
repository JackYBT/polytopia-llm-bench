"""Route-local cache admission; no credentials, network or spending."""
from decimal import Decimal
from pathlib import Path

from .budget import BudgetHold
from .series_store import digest,read

KNOWN_FAILED={'moonshotai/kimi-k3.1-pro','meta/muse-spark-1.3','minimax/minimax-m3.1-flash'}

def no_cache_forecast(plan:dict)->dict:
    policy=plan['cache_cost_policy'];source=policy['quote_source'];path=Path(source['path'])
    if digest(path.read_bytes())!=source['sha256']:raise BudgetHold('cache forecast source changed')
    scenarios=read(path)['scenarios']
    scenario=next(s for s in scenarios if s['rounds_assumed']==30 and
        s['GLM_High_average_output_UNMEASURED']==1600 and s['new5_average_combined_output_UNMEASURED']==1600)
    old={r['model']:r for r in scenario['all17_itemized_cash']}
    current={r['id']:r for r in plan['models']}
    if set(old)!=set(current):raise BudgetHold('cache forecast must include all17 roster slots')
    failed=policy['failed_model_ids'];allowed=policy['no_cache_admitted']
    if len(set(failed))!=len(failed)or not set(allowed)<=set(failed):raise BudgetHold('cache forecast route set invalid')
    if not KNOWN_FAILED<=set(failed):raise BudgetHold('cache forecast omitted a known failed route')
    total=sum(Decimal(str(r['marginal_cash_forecast']))for r in old.values());items=[]
    funded=sum(Decimal(str(r['marginal_cash_forecast']))for model,r in old.items()if model not in failed)+Decimal(35)
    for model_id in failed:
        row=current[model_id];prior=old[model_id];pricing=row['endpoint']['pricing']
        if row['lane']!='OpenRouter':raise BudgetHold('cache forecast requires actual cash route')
        calls=Decimal(str(prior['expected_requests']))
        if prior['games']!=48 or calls!=2496:raise BudgetHold('cache forecast changed grid/call assumptions')
        output=Decimal(str(policy['output_tokens_assumed'][model_id]))
        if not output.is_finite()or output<1600:raise BudgetHold('cache forecast output assumption reduced')
        tiers=[pricing]+pricing.get('overrides',[])
        incoming=max(Decimal(str(t.get(k,0)))for t in tiers for k in('prompt','input_cache_write','input_cache_write_1h'))
        outgoing=max(Decimal(str(t.get(k,0)))for t in tiers for k in('completion','internal_reasoning'))
        api=calls*(Decimal(65000)*incoming+output*outgoing)
        compute=Decimal(str(prior['Modal_python_proxy']))+Decimal(str(prior['Modal_broker_proxy']))
        gross=api*Decimal('1.055')+compute
        total+=gross-Decimal(str(prior['marginal_cash_forecast']))
        items.append({'model':model_id,'provider':row['endpoint']['tag'],'api_usd':str(api),'gross_usd':str(gross),
            'increment_vs_old_cached_usd':str(gross-Decimal(str(prior['marginal_cash_forecast'])))})
    total+=Decimal(35)
    ordered=sorted(items,key=lambda row:(Decimal(row['increment_vs_old_cached_usd']),row['model']))
    expected=[]
    for row in ordered:
        candidate=funded+Decimal(row['gross_usd'])
        if candidate<=920:expected.append(row['model']);funded=candidate
    if allowed!=expected:raise BudgetHold('cache admission differs from fixed cheapest-first funding rule')
    return {'all17_cash_with_reserve_usd':str(total),'common_reserve_usd':'35','failed_routes':items,
        'funded_cash_with_reserve_usd':str(funded),'fixed_increment_order':[r['model']for r in ordered],
        'no_cache_admitted':list(allowed),'forecast_not_hard_bound':True}


def cache_held_routes(plan:dict)->dict:
    no_cache_forecast(plan)
    policy=plan['cache_cost_policy']
    return {model:'Cache retention failed; fixed cheapest-first no-cache funding holds this route'
            for model in policy['failed_model_ids']if model not in policy['no_cache_admitted']}
