"""Stop7: attribute one failed request before choosing a route-local pause."""
from decimal import Decimal
from pathlib import Path

from bench.budget import BudgetHold,units
from bench.series_store import digest

AUTHORITY=Path('evidence/20261114T074340Z-claude-b273fd.md')
CUTOFF=Path('evidence/20261114T074800Z-claude-7de2cc.md')


def policy()->dict:
    return {'authority':{'path':str(AUTHORITY),'sha256':digest(AUTHORITY.read_bytes())},
            'model_cutoff':{'path':str(CUTOFF),'sha256':digest(CUTOFF.read_bytes())}}


def enabled(runtime)->bool:
    value=getattr(runtime,'plan',{}).get('provider_failure_policy')
    if value is None:return False
    if value!=policy():raise BudgetHold('exact stop7 provider-failure policy required')
    return True


def retained_attempt(runtime,model,attempt:dict)->dict:
    """Never invent a free failure or clear an unrelated financial hold."""
    from tools.cell_timeout import book_reserve
    report=runtime.wallet.report()
    if report['hold']not in(None,'uncertain request cost'):
        raise BudgetHold('stronger financial hold during provider failure')
    matches=[r for r in report['attempts']if r['id']==attempt.get('shared_id')]
    if (len(matches)!=1 or matches[0]['category']!='api'
            or matches[0]['meta'].get('model')!=model.model
            or matches[0]['meta'].get('session_id')!=model.session_id
            or units(matches[0]['reservation_usd'])!=units(attempt['reservation_usd'])):
        raise BudgetHold('provider failure lacks exact request/model/session reservation')
    row=matches[0]
    if row['charged_usd']is None:
        if attempt.get('charged_usd')is not None:
            raise BudgetHold('known response settlement did not commit; global money failure')
        proof=book_reserve(runtime.wallet,row['id'],model=model.model,
            expected_reserve=attempt['reservation_usd'],
            evidence='stop7 attributed provider request failure; unknown charge booked at full reserve')
        attempt.update(charged_usd=proof['booked_usd'],state='unknown_booked_at_reserve',actual_provider_cost_known=False)
    else:
        if attempt.get('charged_usd')is None or units(attempt['charged_usd'])!=units(row['charged_usd']):
            raise BudgetHold('provider failure settled charge binding differs')
        generation=row.get('generation_id')
        if generation and sum(r['category']=='api'and r.get('generation_id')==generation for r in report['attempts'])!=1:
            raise BudgetHold('provider failure generation attributed more than once')
        proof={'attempt_id':row['id'],'booked_usd':row['charged_usd'],
            'classification':'settled attributed provider failure','actual_provider_cost_known':True}
    model.unreconciled=False
    report=runtime.wallet.report()
    if report['hold']is not None:raise BudgetHold('unresolved financial truth after request booking')
    # Known provider failures cannot bypass a real aggregate/category stop.
    from bench.full_run import check_wallet
    check_wallet(runtime.wallet)
    from tools.compute_allowance import category_limit
    if any(units(v['charged_usd'])+units(v['pending_usd'])>category_limit(report,k)
            for k,v in report['categories'].items()):
        runtime.wallet.halt('campaign category cap after provider failure')
        raise BudgetHold('campaign category cap after provider failure')
    if units(report['charged_usd'])+units(report['pending_usd'])>runtime.wallet.reservation_stop():
        runtime.wallet.halt('campaign stop after provider failure')
        raise BudgetHold('campaign stop after provider failure')
    return proof


def request_failure(runtime,model,error,attempt=None)->None:
    """Called before OpenRouter can turn an attributable error into uncertainty."""
    if not enabled(runtime):raise error
    from tools.cell_timeout import RouteTimeout
    from bench.cache_policy import ProviderContractError
    if isinstance(error,RouteTimeout):raise error
    contract=isinstance(error,ProviderContractError)
    if isinstance(error,BudgetHold)and not contract:
        # Guard/cap/ledger exceptions are not evidence of a provider fault.
        raise error
    lane=model.full_row['lane']
    if lane=='OpenRouter':
        if attempt is None:raise BudgetHold('provider error without a reserved request')
        from bench.openrouter import ProviderHTTPError
        tiers=[model.pricing]+model.pricing.get('overrides',[])
        zero=(isinstance(error,ProviderHTTPError)and error.pre_generation and not error.has_generation
            and(error.status in(404,429)or error.status==503 and not model.transport_a2)
            and all(Decimal(str(t.get('request',0)))==0 for t in tiers))
        try:
            if contract:
                # CachePolicy.observe is the sole origin of this typed path.
                # Prefix/admission/ledger BudgetHold remains global. Require
                # an actually settled, unique generation, not a reserved or
                # merely optimistic local charge, before isolating metadata.
                identifier=error.generation_id
                rows=runtime.wallet.report()['attempts']
                matches=[r for r in rows if r['id']==attempt.get('shared_id')]
                if (error.contract not in('provider','cache_usage','rate')
                        or not isinstance(identifier,str)or not identifier.strip()
                        or attempt.get('generation_id')!=identifier
                        or attempt.get('charged_usd')is None
                        or len(matches)!=1 or matches[0]['state']!='settled'
                        or matches[0].get('generation_id')!=identifier
                        or matches[0]['charged_usd']is None
                        or sum(r['category']=='api'and r.get('generation_id')==identifier for r in rows)!=1):
                    raise BudgetHold('provider contract lacks unique committed generation provenance')
            if zero and attempt.get('charged_usd')is None:
                runtime.wallet.settle(attempt['shared_id'],0,'http-'+str(error.status)+'-'+attempt['attempt_id'])
                attempt.update(charged_usd='0',state='documented_pre_generation_error')
                model.remaining+=Decimal(attempt['reservation_usd'])
            proof=retained_attempt(runtime,model,attempt)
        except Exception as failure:
            runtime.halted.set()
            try:runtime.wallet.halt('provider request accounting/integrity failed')
            finally:raise BudgetHold('provider request accounting/integrity failed; global stop')from failure
    else:
        proof={'classification':'subscription provider failure','booked_usd':'0',
               'actual_provider_cost_known':True}
    from bench.openrouter import ProviderHTTPError
    if (isinstance(error,ProviderHTTPError)and error.pre_generation and not error.has_generation
            and(error.status==429 or 500<=error.status<=599)):
        runtime.log({'type':'route_transport_retry_eligible','model':model.full_row['id'],
            'status':error.status,'booking':proof,'retry_bank':'existing bounded A2'})
        return  # The existing common A2 bank decides backoff/exhaustion.
    from tools.cell_timeout import NoGenerationProviderPause,ProviderRequestPause
    no_generation=(not getattr(error,'has_generation',False)and not getattr(error,'generation_id',None)
        and not(attempt or{}).get('generation_id'))
    eligible=no_generation and ((isinstance(error,ProviderHTTPError)and 500<=error.status<=599)
        or isinstance(error,(TimeoutError,ConnectionError)))
    runtime.pause_timeout_route(model,{**proof,'classification':'attributed provider '+type(error).__name__,
        'no_generation':no_generation,'http_status':getattr(error,'status',None),
        'generation_id':getattr(error,'generation_id',None),
        'fresh_game_retry_eligible':eligible,'retry_bank':'one/model/condition/cell;13:34PT',
        'condition':getattr(model,'full_condition',None),'cell':getattr(model,'full_game_index',None)})
    pause=NoGenerationProviderPause if eligible else ProviderRequestPause
    raise pause('attributed provider failure; request retained, logical game unscored')from None
