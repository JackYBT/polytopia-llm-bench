"""Direct-play game lifecycle and a public-only random calibration anchor."""
import json
from pathlib import Path
import random
import time
import traceback
import re
from typing import Callable
from .direct import TurnSession,Journal,Accounting
from .engine import new_game,new_crazy_game,new_ai_game,resolve_public_action
from .view_tools import ViewTools
from .errors import InfrastructureAbort, ModelForfeit
from .python_tool import run_python


def counted_turn_timeout(report: dict, limit_seconds: float) -> bool:
    reason=report.get('infrastructure_abort')
    return (reason in ('RouteTimeout','provider_or_budget_RouteTimeout')
            or (limit_seconds==900 and reason=='provider_or_budget_TimeoutError'
                and report.get('elapsed_seconds',0)>=900))


class ActiveGameClock:
    """Four hours of game work; only trusted infrastructure pauses are free."""
    def __init__(self, model, seconds):
        self.model,self.seconds,self.started=model,seconds,time.monotonic()
        self.baseline=self._paused()
        self.last_pause=self.baseline

    def _paused(self):
        import math
        value=float(getattr(self.model,'infrastructure_pause_total',0))
        if not math.isfinite(value) or value<0:
            raise InfrastructureAbort('invalid active-game pause clock')
        return value

    def report(self):
        elapsed=time.monotonic()-self.started
        pause=self._paused()
        if pause<self.last_pause or pause-self.baseline>elapsed+.001:
            raise InfrastructureAbort('nonmonotonic or excessive active-game pause clock')
        self.last_pause=pause
        return {'wall_seconds':elapsed,'infrastructure_pause_seconds':pause-self.baseline,
                'active_seconds':max(0,elapsed-(pause-self.baseline)),'active_limit_seconds':self.seconds}

    def remaining(self):
        return self.seconds-self.report()['active_seconds']

class RandomSession:
    def __init__(self,game,rules:Path,journal:Journal,seed:int):
        self.game,self.rules,self.journal=game,rules,journal;self.rng=random.Random(seed)
        self.account=Accounting();self.stats={'turns':0,'actions':0,'rejections':0,'tools':0,'budget_exhaustions':0}
    def play_turn(self):
        player=self.game.result()['current_player'];rejects=0
        for _ in range(64):
            if self.game.result()['over'] or self.game.result()['current_player']!=player:break
            observation=json.loads(self.game._game.player_view());public=ViewTools(observation,self.rules).legal_moves()
            action=self.rng.choice(public)
            authority=self.game.legal_moves()
            index=resolve_public_action(authority,action)
            if index is None:
                rejects+=1;self.stats['rejections']+=1
                self.journal.write({'type':'random_rejection','reason':'move blocked' if 'Move'in action else 'action unavailable'})
                if rejects<3:continue
                action=next((a for a in public if 'EndTurn'in a),None)
                index=resolve_public_action(authority,action)
                if index is None:raise TimeoutError('random anchor unresolved mandatory action')
            self.game.apply(index);self.stats['actions']+=1
            self.journal.write({'type':'random_action','action':action})
        else:
            authority=self.game.legal_moves();end=next((i for i,a in enumerate(authority)if 'EndTurn'in a),None)
            if end is None:raise TimeoutError('random action cap with mandatory choice')
            self.game.apply(end);self.stats['budget_exhaustions']+=1
        self.stats['turns']+=1

class CrazySession(RandomSession):
    """Ported engine AI, trusted referee only; never a contestant import.
    ``on_step`` (V6 history) is called after every AI command; it never receives the command itself."""
    on_step=None
    def play_turn(self):
        player=self.game.result()['current_player']
        for _ in range(4096):
            state=self.game.result()
            if state['over']or state['truncated']or state['current_player']!=player:break
            command=json.loads(self.game._game.step_crazy());self.game.version+=1
            self.stats['actions']+=1;self.journal.write({'type':'crazy_replica_action','action':command})
            if self.on_step is not None:self.on_step()
        else:raise InfrastructureAbort('Crazy replica did not finish its turn')
        self.stats['turns']+=1

def capital_outcome(result:dict,model_seat:int)->tuple[bool,str]|None:
    model=result['seats'][model_seat];crazy=result['seats'][1-model_seat]
    owners={r['original_player']:r['owner']for r in result['capital_owners']}
    if owners.get(crazy)==model:return True,'captured_crazy_capital'
    if owners.get(model)!=model:return False,'model_capital_lost'
    if result['over']:return False,'ended_without_crazy_capital_capture'
    if result['truncated']:return False,'round_cap_no_capital_capture'
    return None

def run_game(output:Path,models:tuple[Callable|None,Callable|None],*,seed:int,size:int,tribes:tuple[str,str],rules:Path,python_backend=run_python,session_factory=TurnSession,wall_seconds=None,round_cap=30,opponent='random',preset='Dryland',win_spec='legacy_score',difficulty='crazy',opponent_observer=None,opponent_difficulty=None,active_time_watchdog=False)->dict:
    if not 1<=round_cap<=100:raise ValueError('round cap1..100')
    if opponent not in ('random','crazy'):raise ValueError('opponent type')
    model_seat=next((i for i,m in enumerate(models)if m is not None),0)
    if opponent=='crazy'and sum(m is not None for m in models)!=1:raise ValueError('Crazy-only format bills exactly one model')
    output.mkdir(parents=True,exist_ok=False)
    if opponent_difficulty is not None:difficulty=opponent_difficulty.lower()
    opponent_difficulty=difficulty.capitalize()
    game=new_crazy_game(seed,size,tribes,preset,model_seat,max_turns=round_cap-1,difficulty=difficulty)if opponent=='crazy'else new_game(seed,size,tribes,max_turns=round_cap-1)
    anchor=CrazySession if opponent=='crazy'else RandomSession
    sessions=[anchor(game,rules,Journal(output/f'seat{i}.jsonl'),seed*2+i) if model is None else
              session_factory(game,model,rules,Journal(output/f'seat{i}.jsonl'),python_backend=python_backend) for i,model in enumerate(models)]
    replay=getattr(models[model_seat], 'committed_replay', None)
    if replay is not None:replay.bind(sessions[model_seat])
    if opponent_observer is not None:
        # V6: the model seat's own public view after each opponent command (never the command itself).
        for session in sessions:
            if isinstance(session,CrazySession):session.on_step=lambda game=game:opponent_observer(game)
        opponent_observer(game)   # the model seat's view before the first command of the game
    clock=None
    if active_time_watchdog:
        real_models=[model for model in models if model is not None]
        if len(real_models)!=1 or wall_seconds is None:
            raise ValueError('active watchdog requires one model and a bounded lifetime')
        clock=ActiveGameClock(real_models[0],wall_seconds)
    deadline=None if wall_seconds is None or clock is not None else time.monotonic()+wall_seconds
    for session in sessions:session.game_deadline=deadline;session.active_game_clock=clock
    failure=None
    if any(getattr(model,'enabled',False) for model in models if model is not None):
        try:
            # Paid games are Modal-only. Local same-uid/dedicated-uid options
            # remain offline test tools and cannot pass paid admission.
            from .modal_tool import ModalPython
            from .batched import BatchedTurnSession
            paid_models=[m for m in models if m is not None]
            wallets=[getattr(m,'shared_budget',None)for m in paid_models]
            if not all(isinstance(s,(BatchedTurnSession,RandomSession))for s in sessions) or not wallets or wallets[0]is None or any(w is not wallets[0]for w in wallets) or any(getattr(m,'cache_policy',None)is None for m in paid_models):
                raise InfrastructureAbort('paid benchmark requires batched protocol and one shared qualified wallet')
            if not isinstance(python_backend,ModalPython) or not python_backend.qualified or python_backend.shared_budget is not wallets[0]:
                raise InfrastructureAbort('qualified Modal worker required')
        except Exception:
            failure={'classification':'infrastructure_abort','reason':'qualified_modal_sandbox_unavailable','seat':None}
    while not (game.result()['over'] or game.result()['truncated']):
        if failure:break
        if win_spec=='capital_capture'and capital_outcome(game.result(),model_seat)is not None:break
        if (clock is not None and clock.remaining()<=0) or (deadline is not None and time.monotonic()>=deadline):
            failure={'classification':'infrastructure_abort','reason':'game_watchdog','seat':None};break
        seat=game.result()['seats'].index(game.result()['current_player'])
        try:
            report=sessions[seat].play_turn() or {}
            if report.get('infrastructure_abort'):
                wall = counted_turn_timeout(report,sessions[seat].budget.seconds)
                failure={'classification':'model_turn_timeout' if wall else 'infrastructure_abort',
                         'reason':'turn_wall_900s' if wall else report['infrastructure_abort'],'seat':seat}
                if wall and clock is not None and clock.remaining() <= 0:
                    failure.update(classification='infrastructure_abort',reason='game_watchdog')
                break
        except ModelForfeit as exc:
            failure={'classification':'model_forfeit','reason':str(exc),'seat':seat}
            break
        except Exception as exc:
            if getattr(exc,'pause_series',False):raise
            # Retain a terminal receipt, never silently drop or rate an infra crash.
            failure={'classification':'infrastructure_abort','reason':type(exc).__name__,'seat':seat,
                     'message':str(exc),'traceback':traceback.format_exc(),
                     'modal_object_ids':sorted(set(getattr(exc,'bench_modal_object_ids',[]) +
                         re.findall(r'\b(?:sb|ap|ta|fc)-[A-Za-z0-9]+',str(exc))))}
            if type(exc).__name__ == 'RouteTimeout':
                failure.update(classification='model_turn_timeout',reason='turn_wall_900s')
                if clock is not None and clock.remaining() <= 0:
                    failure.update(classification='infrastructure_abort',reason='game_watchdog')
            break
    result=game.result()
    if failure and failure['classification'] in ('infrastructure_abort','model_turn_timeout'):winner=None;reason='infrastructure_abort'
    elif failure:winner=1-failure['seat'];reason='model_forfeit'
    elif win_spec=='capital_capture':
        outcome=capital_outcome(result,model_seat)
        if outcome is None:raise RuntimeError('capital referee stopped without terminal reason')
        won,reason=outcome;winner=model_seat if won else 1-model_seat
    elif result['winner'] is not None:winner=result['seats'].index(result['winner']);reason='engine'
    elif result['scores'][0]!=result['scores'][1]:winner=int(result['scores'][1]>result['scores'][0]);reason='round_cap_score'
    else:winner=None;reason='round_cap_draw'
    receipt={'seed':seed,'size':size,'tribes':tribes,'initial_config':game.config,'result':result,'winner_seat':winner,'reason':reason,
             'failure':failure,'rated':reason!='infrastructure_abort','seats':[{'accounting':s.account.report(),'stats':s.stats,'transcript_chain':s.journal.chain,'billing_attempts':s.model.billing_snapshot() if hasattr(s,'model') and hasattr(s.model,'billing_snapshot') else []}for s in sessions]}
    if opponent=='crazy':receipt.update(opponent=opponent_difficulty+' (replica)',model_seat=model_seat,model_won=winner==model_seat if receipt['rated']else None,rounds_until_capital_falls=result['turn']+1 if reason in ('captured_crazy_capital','model_capital_lost')else None,preset=preset,diplomacy='on')
    receipt['confirmed_cost_usd']=str(sum(s.account.cost for s in sessions))
    if clock is not None:receipt['game_clock']=clock.report()
    receipt['pending_cost_upper_bound_usd']=str(sum(s.account.pending_cost for s in sessions))
    receipt['cost_usd']=None if any(s.account.unreserved_failed_requests for s in sessions) else str(sum(s.account.cost+s.account.pending_cost for s in sessions))
    receipt['cost_status']='pending_reconciliation' if any(s.account.unknown_cost_requests for s in sessions) else 'exact'
    (output/'game.json').write_text(json.dumps(receipt,indent=2));return receipt
