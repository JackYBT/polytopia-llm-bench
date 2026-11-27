"""Frozen full-run orchestration. No credentials, SDK calls or dispatch on import."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import threading

from .batched import BatchProfile
from .budget import BudgetHold
from .cache_policy import CacheRetentionError
from .extendable import create_campaign, run_registered_series
from .series_store import atomic, code_pins, digest, encoded, read, transport_pin
from .v6 import V6Profile

HARD = Decimal('1150')
STOP = Decimal('920')
LIMITS = {'api': Decimal('1020'), 'compute': Decimal('50'), 'fees': Decimal('61'), 'qualification': Decimal('19')}
MAP_SHA = 'ac27c6d6638b36ef8fdcecf9fb6946d79c77f5c2ed2d92b8c5b01420bf7427c2'


class GatePending(BudgetHold):
    pass


class SoftDollarStop(BudgetHold):
    pause_series = True


def check_wallet(wallet) -> dict:
    report = wallet.report()
    if Decimal(report['cap_usd']) != HARD or Decimal(report['stop_at_usd']) != STOP:
        raise BudgetHold('full cash hard/stop changed')
    if {k: Decimal(v['limit_usd']) for k, v in report['categories'].items()} != LIMITS:
        raise BudgetHold('full cash categories changed')
    return report


def profile_for(row: dict, condition: str, difficulty: str) -> V6Profile:
    effort = 'high' if row['id'] in ('z-ai/glm-5.3', 'z-ai/glm-5.3-prime') else 'default' if row['id'] == 'mistralai/mistral-large-4-0' else 'medium'
    return V6Profile(condition=condition, difficulty=difficulty.lower(), prompt='consistent',
        cache_shared_rulebook=False, game=BatchProfile(round_cap=100, requests_per_game=300,
            completion_tokens=65536, reasoning_tokens=4096, effort=effort, seconds=900))


def context_fit(row: dict, rules: Path) -> dict:
    # Byte upper bound plus generous structure/CLI overhead; never a fake native count.
    from .v6 import V6TurnSession
    from .direct import TOOLS
    fixed=len(rules.read_bytes());tokenizer='UTF8-byte-upper';version=None
    if row['lane']=='GPT_PLAN':
        native=row.get('qualified_native_prompt_tokens')
        if type(native)is not int or native<=0:raise GatePending('current GPT_PLAN native prompt count needed: '+row['id'])
        fixed=native;tokenizer='current_GPT_PLAN_qualifier_native_usage_includes_prefix_tools_earlybody'
        prompt=fixed+40960+8192
    else:prompt=fixed+40960+len(encoded(TOOLS))+32768
    total = prompt + 65536
    if int(row['context_length']*.95) < total or row['max_completion_tokens'] < 65536:
        raise BudgetHold('full common history/book/output does not fit route '+row['id'])
    return {'model': row['id'], 'prompt_conservative_token_bound': prompt,
            'with_output_bound': total, 'route_context': row['context_length'],
            'output_max': row['max_completion_tokens'], 'native_token_count': False,
            'fixed_book_tokens_or_byte_upper':fixed,'tokenizer':tokenizer,'tokenizer_version':version,
            'qualification':'reference/offline envelope only; actual current lane/context capture gate still required'}


def selected_difficulty(results: dict, selector) -> str:
    rows = results.get('games', [])
    if len(rows) != 24 or {r['job']['id'] for r in rows} != set(range(24)):
        raise GatePending('A13 CURRENT24 terminal results required')
    if any(r.get('result') not in ('win', 'loss') for r in rows):
        raise GatePending('A13 incomplete/infra result cannot choose full difficulty')
    selection = selector(rows)
    if selection.get('status') != 'DIRECTIONAL_TINY_PILOT' or selection.get('recommended') not in ('Easy', 'Normal', 'Crazy'):
        raise GatePending('A13 floor/ceiling/inconclusive: no full spend')
    if results.get('selection', {}).get('recommended') != selection['recommended']:
        raise BudgetHold('A13 recorded selection differs from frozen rule')
    return selection['recommended'].lower()


def validate_plan(plan: dict, rules: Path, maps: Path) -> None:
    if digest(maps.read_bytes()) != MAP_SHA or plan['maps_sha256'] != MAP_SHA:
        raise BudgetHold('fixed24 map commitment changed')
    deals = read(maps)['deals']
    if len(deals) != 24 or any(x['seat'] != 0 for x in deals):
        raise BudgetHold('full fixed seat0 grid required')
    if digest(rules.read_bytes()) != plan['rules_sha256']:
        raise BudgetHold('full book changed')
    rows = plan['models']
    if len(rows) != 17 or len({x['id'] for x in rows}) != 17:
        raise BudgetHold('all17 fixed slots required')
    if [r['cash_order'] for r in rows] != sorted(r['cash_order'] for r in rows):
        raise BudgetHold('cash models must run cheapest first, expensive tail last')
    for row in rows:
        if row['id']not in plan.get('held_models',{}):context_fit(row,rules)


class FullController:
    """One ordered model block; two independently durable A/B trajectories.

    Model blocks are ordered by frozen estimated cash, never observed outcomes.
    CLAUDE_PLAN has at most two whole games: A and B, each serial within its lineage.
    All actual requests are serialized by the runtime's request mutex when Grok
    owns the shared key; ordinary A/B series can overlap safely under the guard.
    """
    def __init__(self, root: Path, plan: dict, wallet, runtime, difficulty: str,
                 rules: Path, maps: Path):
        self.root, self.plan, self.wallet, self.runtime = Path(root), plan, wallet, runtime
        self.difficulty, self.rules, self.maps = difficulty, rules, maps

    def run(self) -> dict:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        validate_plan(self.plan, self.rules, self.maps)
        check_wallet(self.wallet)
        self.root.mkdir(parents=True, exist_ok=True)
        deals = read(self.maps)['deals']
        # Hydrated destinations and actual transports are bound for ALL models
        # before the first full-run result. A restart must match the same pins.
        static_plan={k:v for k,v in self.plan.items()if k!='held_models'}
        static_plan['models']=[{k:v for k,v in r.items()if k!='qualified_native_prompt_tokens'}for r in self.plan['models']]
        binding={'source_sha256':code_pins(),'difficulty':self.difficulty,
                 'plan_sha256':digest(encoded(static_plan)),'maps_sha256':MAP_SHA}
        path=self.root/'runtime-pins.json'
        if path.exists():
            if read(path)!=binding:raise BudgetHold('full source/plan changed; no silent resume')
        else:atomic(path,binding,immutable=True)
        campaigns={};already_finished={}
        def admit(row):
            campaign=self.root/'models'/digest(row['id'].encode())
            if campaign.exists():
                base=campaign/'series'/digest(row['id'].encode())
                paths=[base/c/'series-checkpoint.json'for c in ('A','B')]
                if all(p.exists()and len(read(p).get('completed',[]))==24 for p in paths):
                    def forbid(_):raise BudgetHold('completed lineage unexpectedly requested a model')
                    already_finished[row['id']]=[run_registered_series(campaign,row['id'],c,forbid,profile=profile_for(row,c,self.difficulty),wallet=self.wallet,rules=self.rules,python_backend=self.runtime.python_backend,run_game_fn=self.runtime.run_game)for c in ('A','B')]
                    return True
            if not self.runtime.ready(row):return False
            context_fit(row,self.rules)
            model=self.runtime.model(row,register=True)
            try:
                pin={'runtime_id':model.model,'provider':model.cache_policy.provider_slug}
                if getattr(model,'enabled',False):pin['transport']=transport_pin(model)
                else:pin['offline_rehearsal']=True
            finally:
                if hasattr(model,'close'):model.close()
            target=self.root/'route-pins'/(digest(row['id'].encode())+'.json')
            if target.exists():
                if read(target)!=pin:raise BudgetHold('actual per-model route changed; no silent resume')
            else:atomic(target,pin,immutable=True)
            campaign=self.root/'models'/digest(row['id'].encode());campaigns[row['id']]=campaign
            if not campaign.exists():create_campaign(campaign,deals=deals,profile=profile_for(row,'A',self.difficulty),
                models={row['id']:pin},announced_horizon=24,reason='the operator B1/B3 fixed24 Areset/Bpersist; exact route admitted before its first outcome',rules=self.rules)
            return True
        from .subscription import SubscriptionPause
        from .codex_app import SubscriptionPause as CodexPause
        summaries=[];results_lock=threading.Lock()
        def one_lane(lane_rows):
            pending=list(lane_rows)
            while pending:
                eligible=next((r for r in pending if admit(r)),None)
                if eligible is None:break # bounded ready snapshot: held models remain unscored
                row=eligible;pending.remove(row)
                if row['id']in already_finished:
                    with results_lock:summaries.extend(already_finished[row['id']])
                    continue
                self.runtime.poll(force=True)
                self.runtime.begin_model(row)
                model_results=[]
                def lineage(condition):
                    try:
                        result=run_registered_series(campaigns[row['id']],row['id'],condition,
                            lambda index:self.runtime.model(row,index=index,condition=condition),
                            profile=profile_for(row,condition,self.difficulty),wallet=self.wallet,
                            rules=self.rules,python_backend=self.runtime.python_backend,
                            wall_seconds=14400,on_game=lambda result:self.runtime.game_boundary(row,condition,result),
                            run_game_fn=self.runtime.run_game)
                        if len(result['games'])!=len(deals):
                            if row['id']in getattr(self.runtime,'subscription_paused',set()):
                                self.runtime.cancel_game(row,condition)
                                return {**result,'status':'SUBSCRIPTION_INFRA_PAUSE_UNSCORED'}
                            if row['id']in getattr(self.runtime,'paused',set()):return {**result,'status':'SOFT_DOLLAR_STOP_UNSCORED'}
                            raise BudgetHold('incomplete full lineage; never count as loss')
                        return result
                    except SoftDollarStop:
                        self.runtime.pause_model(row)
                        return {'model_id':row['id'],'condition':condition,'status':'SOFT_DOLLAR_STOP_UNSCORED'}
                    except (SubscriptionPause,CodexPause):
                        self.runtime.cancel_game(row,condition)
                        return {'model_id':row['id'],'condition':condition,'status':'SUBSCRIPTION_INFRA_PAUSE_UNSCORED'}
                    except CacheRetentionError:
                        self.runtime.cancel_game(row,condition)
                        return {'model_id':row['id'],'condition':condition,'status':'CACHE_ROUTE_PAUSE_UNSCORED'}
                    except BaseException as error:
                        self.runtime.stop(type(error).__name__);raise
                with ThreadPoolExecutor(max_workers=2)as pool:
                    for future in as_completed([pool.submit(lineage,c)for c in ('A','B')]):
                        result=future.result();model_results.append(result)
                        with results_lock:
                            summaries.append(result)
                            atomic(self.root/'results.json',{'lineages':summaries,'wallet':self.wallet.report()})
                self.runtime.end_model(row)
                if any(x.get('status')=='SUBSCRIPTION_INFRA_PAUSE_UNSCORED'for x in model_results):break
        def safe_lane(rows):
            try:return one_lane(rows)
            except BaseException as error:
                self.runtime.stop(type(error).__name__);raise
        try:
            # Independent subscription lanes never block the ordered cash lane.
            with ThreadPoolExecutor(max_workers=3)as lanes:
                futures=[lanes.submit(safe_lane,[r for r in self.plan['models']if r['lane']==lane])for lane in ('CLAUDE_PLAN','GPT_PLAN','OpenRouter')]
                for future in as_completed(futures):future.result()
            complete=len(summaries)==34 and all(len(x.get('games',[]))==len(deals)for x in summaries)
            return {'status':'COMPLETE'if complete else'INCOMPLETE_INFRA_UNSCORED','lineages':summaries,'held_models':self.plan.get('held_models',{}),'wallet':self.wallet.report()}
        except BaseException as error:
            self.runtime.stop(type(error).__name__)
            atomic(self.root/'stop.json',{'reason':type(error).__name__,'wallet':self.wallet.report()},immutable=not(self.root/'stop.json').exists())
            raise
        finally:self.runtime.close()
