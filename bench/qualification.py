"""Validate native route/profile and external-cap evidence; never spend on import."""
from decimal import Decimal
from .budget import BudgetHold

def external_caps(plan:dict,evidence:dict)->None:
    expected=plan['caps_usd'] if 'caps_usd'in plan else {'api':3.9,'compute':.25}
    key=evidence.get('key',{});modal=evidence.get('modal',{})
    if not evidence.get('verified')or not evidence.get('evidence_reference'):raise BudgetHold('verified external cap evidence required')
    if key.get('limit_reset')is not None or key.get('limit')is None:raise BudgetHold('non-resetting OpenRouter key credit cap required')
    if Decimal(str(key['limit']))>Decimal(str(plan.get('external_caps',{}).get('openrouter_key_limit_usd',expected['api'])))or key.get('include_byok_in_limit')is not True:raise BudgetHold('OpenRouter key cap exceeds API envelope')
    if not modal.get('dedicated')or not modal.get('no_cycle_reset_during_campaign'):raise BudgetHold('isolated Modal budget and cycle protection required')
    for field in ('usage_limit','net_spend_limit'):
        if modal.get(field)is None or Decimal(str(modal[field]))>Decimal(str(expected['compute'])):raise BudgetHold('Modal outer cap exceeds compute envelope')

def roster_routes(plan:dict,certificate:dict)->None:
    """Three actual substantive cold/warm requests per exact full-run route.
    Certificate builder must retain native receipts/transcripts for audit. No
    apparent capability inference from a cheap model qualifies another route.
    """
    if certificate.get('rules_sha256')!=plan['rules_sha256']or certificate.get('completion_cap')!=16384 or certificate.get('history_turns')!=0:raise BudgetHold('roster qualification profile mismatch')
    rows=certificate.get('routes',[])
    if len(rows)!=8 or {r['model']for r in rows}!=set(plan['models']):raise BudgetHold('all eight roster routes required')
    for row in rows:
        index=plan['models'].index(row['model']);samples=row.get('samples',[])
        if row.get('provider_slug')!=plan['provider_only'][index]or len(samples)<3:raise BudgetHold('three substantive native samples per frozen route required')
        for i,s in enumerate(samples[:3]):
            if s.get('fake',True)or not str(s.get('generation_id','')).startswith('gen-')or not s.get('prefix_hash'):raise BudgetHold('native generation/prefix receipts required')
            if s.get('model')!=row['model']or not s.get('provider')or s.get('finish_reason')=='length':raise BudgetHold('route/model/output qualification failed')
            if type(s.get('completion_tokens'))is not int or type(s.get('reasoning_tokens'))is not int:raise BudgetHold('native completion and reasoning measurements required')
            if i and s.get('read_fraction',0)<.75:raise BudgetHold('two warm cache samples required')
        if len({s['prefix_hash']for s in samples[:3]})!=1:raise BudgetHold('roster prefix changed')
