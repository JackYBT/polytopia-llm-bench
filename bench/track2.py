"""Track 2: repeated games against Crazy (replica) with the model's own persistent memory.

the operator, 2026-11-11: each model gets X hours with no internet access, plays Crazy
again and again, remembers previous games through notes it writes itself, and
must work out how to beat it. Every game uses Track 1's rules and per-turn
protocol (A1-A3 BatchProfile). Track 2 adds only:

* a wall-clock budget X shared by all games, with no new paid work after it;
* a per-model memory file the model rewrites with ``write_memory``; it is
  carried verbatim into the system prefix of every later game;
* after each game, one request with a summary built ONLY from the model's own
  public observations and its own accepted actions.

The trusted referee keeps true state, seeds and Crazy. Nothing in this module
reads ``Game.result()`` scores, city counts or true legal lists into a prompt.
"""
from dataclasses import dataclass,field
from decimal import Decimal
from functools import partial
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import time
from typing import Any,Callable

from .batched import BatchedTurnSession,BatchProfile,classify_reply
from .budget import BudgetHold
from .campaign import run_batched_game
from .compact import wire
from .direct import schema

CITY=1
NEUTRAL_OWNERS=(0,255)
OWN_TURN_ACTION_BYTES=600
REPLY_EXCERPT_CHARS=300
TIME_LIMIT_ABORT='track2_time_limit'
class TimeLimitReached(RuntimeError):
    """Raised before any paid request (or transport retry) that would start after X."""

TRACK1_PROFILE=BatchProfile(round_cap=100,requests_per_game=106,completion_tokens=3072,reasoning_tokens=1536,history_turns=0)
# Final common protocol (the operator 08:4x PT: reasoning stays 1,536): Track 1 profile + BENCH's observation window.
FINAL_PROFILE=BatchProfile(round_cap=100,requests_per_game=106,completion_tokens=3072,reasoning_tokens=1536,history_turns=0,observation_window=True)

@dataclass(frozen=True)
class Track2Profile:
    x_seconds:float|None   # None: budget is games, not hours (final design)
    game:BatchProfile=TRACK1_PROFILE
    size:int=14
    preset:str='Dryland'
    tribes:tuple[str,str]=('Bardur','Bardur')
    memory_bytes:int=3072
    summary_bytes:int=16384
    # A reply cut off by the ceiling leaves memory unchanged; keep the
    # ceiling identical to a game request so every model faces one limit.
    reflection_seconds:float=600
    # A request started before X may finish; this bounds how long past X.
    in_flight_grace_seconds:float=900
    max_games:int=500
    max_infrastructure_aborts:int=1
    def __post_init__(self):
        if self.x_seconds is not None and not 0<self.x_seconds<=8*3600:raise ValueError('X must be in (0, 8h]')
        if not 512<=self.memory_bytes<=8192:raise ValueError('memory bound 512..8192 bytes')
        if not 1024<=self.summary_bytes<=65536:raise ValueError('summary bound 1..64 KiB')
        if self.size not in (11,14,16,18,20,30):raise ValueError('official board size')

def practice_schedule(master_seed:int,count:int)->list[tuple[int,int]]:
    """Identical (seed, model seat) list for every model; seats alternate."""
    schedule=[]
    for index in range(count):
        digest=hashlib.sha256(f'track2:{master_seed}:{index}'.encode()).digest()
        schedule.append((int.from_bytes(digest[:8],'big'),index%2))
    return schedule

def utf8_prefix(text:str,limit:int)->str:
    return text.encode()[:limit].decode(errors='ignore')

class MemoryStore:
    """One model's memory. Text is model-authored; every version is retained in a hash chain."""
    def __init__(self,root:Path,limit:int):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True);self.limit=limit
        self.path=self.root/'memory.md';self.history=self.root/'memory-history.jsonl';self.chain='0'*64
        if self.history.exists() and self.history.stat().st_size:
            self.chain=json.loads(self.history.read_text().splitlines()[-1])['chain']

    def read(self)->str:
        return self.path.read_text() if self.path.exists() else ''

    frozen=False
    def freeze(self)->str:
        """Exam mode: no further writes. Returns the frozen text's SHA-256."""
        self.frozen=True
        return hashlib.sha256(self.read().encode()).hexdigest()

    def write(self,text:str,*,game:int,source:str)->dict:
        if self.frozen:raise PermissionError('memory is frozen for the exam')
        if not isinstance(text,str):raise ValueError('memory must be a string')
        kept=utf8_prefix(text,self.limit)
        temporary=self.path.with_suffix('.tmp');temporary.write_text(kept);os.replace(temporary,self.path)
        event={'game':game,'source':source,'offered_bytes':len(text.encode()),'stored_bytes':len(kept.encode()),
               'truncated':len(kept.encode())<len(text.encode()),'memory':kept}
        raw=json.dumps(event,sort_keys=True,ensure_ascii=False)
        self.chain=hashlib.sha256((self.chain+raw).encode()).hexdigest()
        with self.history.open('a') as stream:stream.write(json.dumps({'event':event,'chain':self.chain},ensure_ascii=False)+'\n')
        return {'stored_bytes':event['stored_bytes'],'truncated':event['truncated']}

def write_memory_schema(limit:int)->dict:
    return schema('write_memory',f'Replace your persistent cross-game memory (at most {limit} UTF-8 bytes; longer text is truncated). It is shown verbatim in every later game.',
                  {'memory':{'type':'string'}},['memory'])

TRACK2_TEXT='''
TRACK 2 - REPEATED GAMES AGAINST ONE OPPONENT. You play a series of games, one after another, against the same built-in AI opponent (Crazy difficulty) {budget}. Each game you win only by capturing the opponent's original capital; losing your own capital, or no capture by the round cap, is a loss. Win as many games as you can: study how this opponent plays and find a way to beat it. You have no internet access and no other source of information.
Persistent memory: the MEMORY block below is text you wrote yourself in earlier games (empty at first). It is carried verbatim into every later game. Replace it with write_memory {{"memory":"..."}} at most {limit} UTF-8 bytes; longer text is truncated. During a game write_memory counts as an auxiliary tool. After each game you get a summary of it built only from your own views and one request to update memory.
{status}
MEMORY (verbatim, written by you):
<<<
{memory}
>>>'''

EXAM_TEXT='''
TRACK 2 - EXAM. You played a series of games against the same built-in AI opponent (Crazy difficulty) and wrote the MEMORY below yourself. It is now frozen: write_memory is not available and there is no post-game update. Each game you win only by capturing the opponent's original capital; losing your own capital, or no capture by the round cap, is a loss. You have no internet access and no other source of information.
{status}
MEMORY (verbatim, written by you, frozen):
<<<
{memory}
>>>'''

FINAL_TRAINING_TEXT='''
TRACK 2 - REPEATED GAMES AGAINST ONE OPPONENT. You play a series of games, one after another, against the same built-in AI opponent (Crazy difficulty): {games} games in total, followed by an exam of further games with your notebook frozen. Each game you win only by capturing the opponent's original capital; losing your own capital, or no capture by the round cap, is a loss. Win as many games as you can: study how this opponent plays and find a way to beat it. You have no internet access and no other source of information.
Notebook: the NOTEBOOK block below is text you wrote yourself after earlier games (empty at first). It is carried verbatim into every later game. After each game you get a summary of it built only from your own views and one request to rewrite the notebook (at most {limit} UTF-8 bytes).
{status}
NOTEBOOK (verbatim, written by you):
<<<
{memory}
>>>'''

FINAL_EXAM_TEXT='''
TRACK 2 - EXAM. You played a series of games against the same built-in AI opponent (Crazy difficulty) and wrote the NOTEBOOK below yourself. It is now frozen: there is no post-game update. Each game you win only by capturing the opponent's original capital; losing your own capital, or no capture by the round cap, is a loss. You have no internet access and no other source of information.
{status}
NOTEBOOK (verbatim, written by you, frozen):
<<<
{memory}
>>>'''

REFLECTION_JSON_TEXT='Game over. Reply with ONLY a JSON object {{"memory": "<your complete updated notebook>"}} (at most {limit} UTF-8 bytes) and no tool call. Any other reply, or a truncated one, leaves the notebook unchanged.'

REFLECTION_TEXT='Game over. Call write_memory exactly once with your complete updated memory for future games (at most {limit} UTF-8 bytes). No other tool. A malformed or truncated reply leaves memory unchanged.'

@dataclass
class GameContext:
    """What one game's sessions may know about the series: all public to the model."""
    index:int
    memory:MemoryStore
    deadline:float
    record:dict
    memory_at_start:str=''
    session:Any=None
    clock:Callable[[],float]=time.monotonic
    exam:bool=False
    series_games:int|None=None   # games budget; None = wall-clock budget (dry run)
    final:bool=False             # final design: same tools as Track 1, notebook updated only after a game (plain JSON reply)
    def __post_init__(self):self.memory_at_start=self.memory.read()
    def window_fields(self)->dict:
        """Track 2 series text and status for the observation window (the notebook itself is the window's notebook field)."""
        here=('the NOTEBOOK block below','the notebook field of the window checkpoint')
        if self.exam:
            about=FINAL_EXAM_TEXT.split('{status}')[0].strip().replace('the NOTEBOOK below','the notebook field of the window checkpoint')
            return {'about':about,'exam_game_number':self.index+1,'training_record':self.record}
        about=FINAL_TRAINING_TEXT.split('{status}')[0].strip().format(games=self.series_games,limit=self.memory.limit).replace(*here)
        return {'about':about,'game_number':self.index+1,'record_so_far':self.record}

    def seconds_left(self)->int|None:return None if self.deadline==math.inf else max(0,int(self.deadline-self.clock()))
    def time_up(self)->bool:return self.clock()>=self.deadline
    def system_block(self)->str:
        if self.final:
            if self.exam:return FINAL_EXAM_TEXT.format(status=wire({'exam_game_number':self.index+1,'training_record':self.record}),memory=self.memory_at_start)
            return FINAL_TRAINING_TEXT.format(games=self.series_games,limit=self.memory.limit,
                                              status=wire({'game_number':self.index+1,'record_so_far':self.record}),memory=self.memory_at_start)
        if self.exam:
            return EXAM_TEXT.format(status=wire({'exam_game_number':self.index+1,'training_record':self.record}),memory=self.memory_at_start)
        status=wire({'game_number':self.index+1,'record_so_far':self.record})
        budget=('until a fixed wall-clock period ends' if self.series_games is None else
                f'for a fixed number of games ({self.series_games} in total), followed by an exam of further games with your memory frozen')
        return TRACK2_TEXT.format(budget=budget,limit=self.memory.limit,status=status,memory=self.memory_at_start)

def public_snapshot(observation:dict)->dict:
    """Own-view facts for the post-game summary. Input is the sanitized observation."""
    me=observation['viewer'];tiles=observation['tiles']
    own_cities=[];enemy_cities=[];own_units={};enemy_units=[]
    for index,tile in enumerate(tiles):
        if not tile['explored']:continue
        improvement=tile['improvement'];unit=tile['unit']
        if improvement and improvement['improvement_type']==CITY and tile['owner'] not in NEUTRAL_OWNERS:
            (own_cities if tile['owner']==me else enemy_cities).append([index,improvement['level']])
        if unit:
            if unit['owner']==me:own_units[str(unit['unit_type'])]=own_units.get(str(unit['unit_type']),0)+1
            elif unit['owner'] not in NEUTRAL_OWNERS:enemy_units.append([unit['unit_type'],index])
    return {'round':observation['global']['turn'],'stars':observation['me']['currency'],'techs':len(observation['me']['techs']),
            'explored_tiles':sum(t['explored'] for t in tiles),'own_cities':own_cities,'own_units_by_type':own_units,
            'visible_enemy_cities':enemy_cities,'visible_enemy_units':enemy_units}

class Track2TurnSession(BatchedTurnSession):
    """Track 2 session. With ``track2=None`` (notebook disabled) every model-bound byte equals Track 1's
    BatchedTurnSession: no Track 2 text, no write_memory tool, no series context. That is the Track 1
    entrypoint, so Track 1 games are Track 2's no-memory baseline."""
    def __init__(self,*args,track2:GameContext|None,**kwargs):
        self.track2=track2
        if track2 is not None:track2.session=self
        super().__init__(*args,**kwargs)
        if track2 is not None and not track2.exam and not track2.final:self.tool_schemas=self.tool_schemas+[write_memory_schema(track2.memory.limit)]
        self.turn_log=[];self._accepted=[];self._rejections=0

    def system_prompt(self)->str:
        base=super().system_prompt()
        # Final design with the observation window: the system prompt is identical to Track 1 (one shared cache);
        # the series text and notebook ride in the window instead.
        if self.track2 is None or (self.track2.final and self.window is not None):return base
        return base+self.track2.system_block()

    def window_notebook(self)->str:
        return '' if self.track2 is None else self.track2.memory_at_start

    def window_context(self)->dict:
        value=super().window_context()
        if self.track2 is not None:value['track2']=self.track2.window_fields()
        return value

    def context(self,packet):
        value=super().context(packet)
        if self.track2 is None:return value
        value['track2']={'exam_game_number' if self.track2.exam else 'game_number':self.track2.index+1}
        if self.track2.seconds_left() is not None:value['track2']['seconds_left_in_series']=self.track2.seconds_left()
        return value

    def submit(self,actions,notes=None):
        result=super().submit(actions,notes)
        self._accepted.extend(result.get('accepted',[]))
        self._rejections+=bool(result.get('rejected'))
        return result

    def _request(self,messages,effort,seconds):
        if self.track2 is not None and self.track2.time_up():raise TimeLimitReached('no paid request after X')
        reply=super()._request(messages,effort,seconds)
        self._last_reply=reply
        return reply

    def _tool(self,name,args):
        if name=='write_memory' and self.track2 is not None and not self.track2.exam and not self.track2.final:
            return self.track2.memory.write(args['memory'],game=self.track2.index,source='in_game')
        return super()._tool(name,args)

    def play_turn(self):
        if self.track2 is not None and self.track2.time_up():
            # No new paid work after X. The referee records this game as incomplete.
            self.journal.write({'type':TIME_LIMIT_ABORT})
            return {'infrastructure_abort':TIME_LIMIT_ABORT,'calls':0,'tools':0,'completed':False}
        observation=self.public()
        self._accepted=[];self._rejections=0;self._last_reply=None
        report=super().play_turn()
        actions=wire(self._accepted)
        entry={**public_snapshot(observation),'accepted_actions':actions if len(actions)<=OWN_TURN_ACTION_BYTES else actions[:OWN_TURN_ACTION_BYTES]+'...',
               'accepted_count':len(self._accepted),'rejections':self._rejections,'forfeit':report.get('forfeit_reason'),'notes':self.notes}
        if report.get('forfeit_reason'):
            # A forfeit is not an empty submission: say so and show the model its own reply.
            entry['accepted_actions']='none: turn forfeited ('+report['forfeit_reason']+')'
            entry['your_reply_excerpt']=reply_excerpt(self._last_reply)
        self.turn_log.append(entry)
        return report

def reply_excerpt(reply)->str|None:
    """The model's own last output this turn (tool call or text), shortened."""
    try:message=reply['choices'][0]['message']
    except (KeyError,IndexError,TypeError):return None
    if not isinstance(message,dict):return None
    calls=message.get('tool_calls')or[]
    text=wire([c.get('function')for c in calls if isinstance(c,dict)])if calls else str(message.get('content')or'')
    return text[:REPLY_EXCERPT_CHARS]

def outcome_for_model(receipt:dict)->dict:
    """Terminal facts the model can see in-game anyway: who holds which capital, the round."""
    reason=receipt['reason']
    if reason=='infrastructure_abort':result='incomplete'
    elif receipt.get('model_won'):result='win'
    else:result='loss'
    # final_turn uses the same counter as the observation's global.turn.
    return {'result':result,'reason':reason if result!='incomplete' else 'stopped_before_finish','final_turn':receipt['result']['turn']}

def game_summary(turn_log:list,outcome:dict,limit:int)->dict:
    turns=[dict(t)for t in turn_log]
    summary={'outcome':outcome,'own_turns':turns,'tile_index':'y*width+x','note':'Built only from your own observations at the start of each of your turns and your own accepted actions.'}
    # Drop action text from the oldest turns first, then the oldest turns.
    for turn in turns:
        if len(wire(summary).encode())<=limit:break
        turn['accepted_actions']='(omitted for length)'
    while len(wire(summary).encode())>limit and turns:
        turns.pop(0);summary['omitted_oldest_turns']=summary.get('omitted_oldest_turns',0)+1
    return summary

def reflect(session:Track2TurnSession,summary:dict,seconds:float)->dict:
    """One post-game request. Only a well-formed write_memory call (dry run) or a plain JSON notebook (final) changes memory."""
    context=session.track2;limit=context.memory.limit
    session._transport_attempts_this_turn=0;session._transport_failures_this_turn=0
    session.stats.setdefault('transport_attempts',0);session.stats.setdefault('transport_failures',0)
    text=(REFLECTION_JSON_TEXT if context.final else REFLECTION_TEXT).format(limit=limit)
    messages=[{'role':'system','content':session.system_prompt()},
              {'role':'user','content':wire({'post_game':summary,'memory_now':context.memory.read(),'instruction':text})}]
    session.journal.write({'type':'reflection_start','messages':messages})
    reply=session._request(messages,session.profile.effort,seconds)
    session.journal.write({'type':'reflection_response','raw':reply})
    if context.final:
        outcome=_json_reflection(reply,session.profile.completion_tokens)
        session.journal.write({'type':'reflection_end',**{k:v for k,v in outcome.items() if k!='text'}})
        if outcome['updated']:
            outcome={'updated':True,**context.memory.write(outcome['text'],game=context.index,source='post_game')}
        return {k:v for k,v in outcome.items() if k!='text'}
    try:
        choice=reply['choices'][0];calls=choice['message'].get('tool_calls')or[]
        over_ceiling=reply['usage']['completion_tokens']>session.profile.completion_tokens
        valid,_=classify_reply(calls,session.tool_schemas)
        writes=[c for c in calls if isinstance(c,dict)and isinstance(c.get('function'),dict)and c['function'].get('name')=='write_memory']
    except (KeyError,IndexError,TypeError,AttributeError):
        choice={};over_ceiling=False;valid=False;writes=[]
    if choice.get('finish_reason')=='length' or over_ceiling or not valid or len(writes)!=1:
        outcome={'updated':False,'reason':'output_length'if choice.get('finish_reason')=='length' or over_ceiling else 'no_single_valid_write_memory'}
    else:
        outcome={'updated':True,**context.memory.write(json.loads(writes[0]['function']['arguments'])['memory'],game=context.index,source='post_game')}
    session.journal.write({'type':'reflection_end',**outcome})
    return outcome

def _json_reflection(reply:dict,ceiling:int)->dict:
    try:
        choice=reply['choices'][0];message=choice['message']
        if choice.get('finish_reason')=='length' or reply['usage']['completion_tokens']>ceiling:return {'updated':False,'reason':'output_length'}
        if message.get('tool_calls'):return {'updated':False,'reason':'tool_call_instead_of_json'}
        value=json.loads((message.get('content') or '').strip())
        if not isinstance(value,dict) or set(value)!={'memory'} or not isinstance(value['memory'],str):raise ValueError
        return {'updated':True,'text':value['memory']}
    except (KeyError,IndexError,TypeError,AttributeError,ValueError):
        return {'updated':False,'reason':'no_valid_json_notebook'}

def run_track2(output:Path,model_factory:Callable[[int],Any],*,profile:Track2Profile,wallet,memory:MemoryStore,master_seed:int,rules:Path,
               python_backend,start:float|None=None,referee_allocation_id=None,clock:Callable[[],float]=time.monotonic,on_game:Callable[[dict],None]|None=None)->dict:
    """Play games until X elapses. Returns the series receipt; every game's spend stays in the wallet."""
    if memory.limit!=profile.memory_bytes:raise ValueError('memory store bound differs from profile')
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    start=clock() if start is None else start;deadline=start+profile.x_seconds
    record={'wins':0,'losses':0};games=[];stop=None;aborts=0
    for index,(seed,seat) in enumerate(practice_schedule(master_seed,profile.max_games)):
        if clock()>=deadline:stop='time_limit';break
        context=GameContext(index,memory,deadline,dict(record),clock=clock)
        model=model_factory(index)
        models=(model,None) if seat==0 else (None,model)
        game_start=clock()
        try:
            receipt=run_batched_game(output/f'game{index:03d}',models,shared_budget=wallet,profile=profile.game,
                wall_seconds=min(7200,deadline-clock()+profile.in_flight_grace_seconds),referee_allocation_id=referee_allocation_id,
                session_class=partial(Track2TurnSession,track2=context),seed=seed,size=profile.size,tribes=profile.tribes,preset=profile.preset,
                opponent='crazy',win_spec='capital_capture',rules=rules,python_backend=python_backend)
        except BudgetHold as exc:
            stop='budget_hold:'+str(exc)[:120];break
        session=context.session
        failure=receipt.get('failure') or {}
        # Any game still running at X is unscored, however it then ended.
        time_limited=failure.get('reason') in (TIME_LIMIT_ABORT,'game_watchdog','provider_or_budget_TimeLimitReached') or clock()>=deadline
        outcome=outcome_for_model(receipt)
        if time_limited:outcome={'result':'incomplete','reason':'stopped_at_time_limit','final_turn':receipt['result']['turn']}
        if outcome['result']=='win':record['wins']+=1
        elif outcome['result']=='loss':record['losses']+=1
        row={'game':index,'seed_sha256':hashlib.sha256(str(seed).encode()).hexdigest(),'model_seat':seat,'outcome':outcome,'failure':failure or None,
             'final_turn':receipt['result']['turn'],'wall_seconds':round(clock()-game_start,1),
             'model_requests':session.stats.get('model_requests',0),'forfeit_turns':session.stats.get('forfeit_turns',0),
             'transport_failures':session.stats.get('transport_failures',0),'accounting':session.account.report(),'reflection':None}
        games.append(row)
        if outcome['result']=='incomplete' and not time_limited:
            aborts+=1
            if aborts>=profile.max_infrastructure_aborts:stop='infrastructure_abort:'+str(failure.get('reason'))
        if time_limited or clock()>=deadline:stop='time_limit'
        if stop is None:
            summary=game_summary(session.turn_log,outcome,profile.summary_bytes)
            try:row['reflection']=reflect(session,summary,min(profile.reflection_seconds,deadline-clock()+profile.in_flight_grace_seconds))
            except BudgetHold as exc:stop='budget_hold:'+str(exc)[:120]
            except (RuntimeError,TimeoutError,OSError,ValueError,KeyError,IndexError,TypeError) as exc:
                row['reflection']={'updated':False,'reason':'infrastructure_'+type(exc).__name__}
                stop='time_limit' if isinstance(exc,TimeLimitReached) or clock()>=deadline else 'reflection_infrastructure_abort'
            row['accounting']=session.account.report()
        if on_game:on_game(row)
        if stop:break
    else:stop='max_games'
    scored=[g for g in games if g['outcome']['result']!='incomplete']
    first_win=next((g['game'] for g in scored if g['outcome']['result']=='win'),None)
    cost=sum(Decimal(g['accounting']['cost']) for g in games)
    pending=sum(Decimal(g['accounting']['pending_cost']) for g in games)
    receipt={'protocol':'track2-v1','x_seconds':profile.x_seconds,'elapsed_seconds':round(clock()-start,1),'stop':stop,
             'games_started':len(games),'games_scored':len(scored),'wins':record['wins'],'losses':record['losses'],
             'first_win_game':first_win,'games':games,'api_charged_usd':str(cost),'api_pending_usd':str(pending),
             'api_cost_usd':str(cost) if not pending else None,'api_cost_upper_bound_usd':str(cost+pending),'memory_final_sha256':hashlib.sha256(memory.read().encode()).hexdigest(),
             'memory_final_bytes':len(memory.read().encode()),'wallet':wallet.report(),
             'profile':{'size':profile.size,'preset':profile.preset,'tribes':list(profile.tribes),'round_cap':profile.game.round_cap,
                        'requests_per_game':profile.game.requests_per_game,'completion_tokens':profile.game.completion_tokens,
                        'reasoning_tokens':profile.game.reasoning_tokens,'memory_bytes':profile.memory_bytes,'diplomacy':'on','opponent':'Crazy (replica)'}}
    (output/'track2-receipt.json').write_text(json.dumps(receipt,indent=2))
    return receipt


# ---------------------------------------------------------------- final design (the operator 08:0x/08:1x PT)
# Games budget, >=2 independent notebook lineages per model, then an exam with the notebook
# frozen on held-out mirrored deals. The no-memory baseline is Track 1 on the same deals.

@dataclass(frozen=True)
class Deal:
    seed:int;seat:int;size:int=14;preset:str='Dryland'
    def wire(self,salt:str='')->dict:
        """Seed as a salted commitment (HMAC-SHA256); the salt is published only after the run."""
        commitment=hmac.new(salt.encode(),str(self.seed).encode(),hashlib.sha256).hexdigest()
        return {'seed_commitment':commitment,'model_seat':self.seat,'size':self.size,'preset':self.preset}

def exam_deals(maps:list[tuple[int,int,str]])->list[Deal]:
    """Each held-out map is played from both seats (mirrored)."""
    if len({m[0] for m in maps})!=len(maps):raise ValueError('exam maps must be distinct')
    return [Deal(seed,seat,size,preset) for seed,size,preset in maps for seat in (0,1)]

def training_deals(master_seed:int,count:int,contexts:list[tuple[int,str]],*,exclude:set[int])->list[Deal]:
    """Identical list for every model and lineage. Consecutive pairs share a context and alternate seats."""
    if not contexts:raise ValueError('at least one (size, preset) context')
    deals=[];index=0
    while len(deals)<count:
        seed=int.from_bytes(hashlib.sha256(f'track2-train:{master_seed}:{index}'.encode()).digest()[:8],'big');index+=1
        if seed in exclude:continue
        size,preset=contexts[(len(deals)//2)%len(contexts)]
        deals.append(Deal(seed,len(deals)%2,size,preset))
    return deals

def secondary_metrics(receipt:dict)->dict:
    """Referee-side, from the game receipt only, so Track 1 games score identically."""
    result=receipt['result'];seat=receipt.get('model_seat')
    if seat is None or receipt.get('reason')=='infrastructure_abort':return {'scored':False}
    me=result['seats'][seat];crazy=result['seats'][1-seat]
    cities={r['player']:r['cities'] for r in result.get('city_counts',[])}
    lost=receipt.get('reason')=='model_capital_lost'
    owners={r['original_player']:r['owner'] for r in result.get('capital_owners',[])}
    holds_capital=owners.get(me)==me if owners else not lost
    return {'scored':True,'won':bool(receipt.get('model_won')),'rounds_survived':result['turn']+1,'survival_censored':not lost,
            'capital_fall_round':result['turn']+1 if lost else None,'final_cities':cities.get(me),'crazy_final_cities':cities.get(crazy),
            'cities_other_than_own_capital':None if cities.get(me) is None else max(0,cities[me]-(1 if holds_capital else 0))}

def _row(phase:str,index:int,deal:Deal,receipt:dict,session,outcome:dict,wall:float,salt:str='')->dict:
    stats=getattr(session,'stats',{}) or {}
    return {'phase':phase,'game':index,**deal.wire(salt),'outcome':outcome,'failure':receipt.get('failure'),'metrics':secondary_metrics(receipt),
            'final_turn':receipt['result']['turn'],'wall_seconds':round(wall,1),'model_requests':stats.get('model_requests',0),
            'forfeit_turns':stats.get('forfeit_turns',0),'transport_failures':stats.get('transport_failures',0),
            'accounting':session.account.report() if session is not None else None,'reflection':None}

def _reflection_session(output:Path,name:str,model,deal:Deal,context:GameContext,profile:Track2Profile,rules:Path,python_backend):
    """A session used only to re-send a lost post-game reflection: same system prompt and tools, no moves played."""
    from .direct import Journal
    from .engine import new_crazy_game
    game=new_crazy_game(deal.seed,deal.size,profile.tribes,deal.preset,deal.seat,max_turns=profile.game.round_cap-1)
    return Track2TurnSession(game,model,rules,Journal(output/name),python_backend=python_backend,profile=profile.game,track2=context)

def run_lineage(output:Path,model_factory:Callable[[str,int],Any],*,lineage:str,profile:Track2Profile,wallet,memory:MemoryStore,
                training:list[Deal],exam:list[Deal],rules:Path,python_backend,referee_allocation_id=None,seed_salt:str='',
                clock:Callable[[],float]=time.monotonic,on_game:Callable[[dict],None]|None=None,infrastructure_retries:int=1)->dict:
    """One notebook lineage: every training game (notebook rewritten after each), then the exam with it frozen.

    Same tools as Track 1 in every game; the notebook changes only through the post-game JSON reply.
    Resumable after any stop or crash: the plan is hash-bound, the attempt counter is saved BEFORE a game
    starts (fresh directory per attempt), the notebook is restored to its start-of-game snapshot when a game
    did not complete, and a lost post-game reflection is re-sent before anything else. An infrastructure abort
    replays the same deal (never a loss); after ``infrastructure_retries`` replays in one run the lineage pauses.
    """
    if profile.x_seconds is not None:raise ValueError('final design budgets games, not hours')
    if memory.limit!=profile.memory_bytes:raise ValueError('memory store bound differs from profile')
    if {d.seed for d in training}&{d.seed for d in exam}:raise ValueError('training and exam deals overlap')
    output=Path(output);output.mkdir(parents=True,exist_ok=True);state_path=output/'lineage-state.json'
    plan=[('training',i,d) for i,d in enumerate(training)]+[('exam',i,d) for i,d in enumerate(exam)]
    plan_sha=canonical_sha256([[p,i,d.seed,d.seat,d.size,d.preset] for p,i,d in plan]+[profile.memory_bytes,profile.game.round_cap,list(profile.tribes)])
    state=json.loads(state_path.read_text()) if state_path.exists() else {'lineage':lineage,'plan_sha256':plan_sha,'rows':[],'attempts':{},'replayed_accounting':[]}
    if state['lineage']!=lineage:raise ValueError('state belongs to another lineage')
    if state.get('plan_sha256')!=plan_sha:raise ValueError('deal plan or profile differs from the saved lineage')
    rows=state['rows'];stop=None
    def save():
        temporary=state_path.with_suffix('.tmp');temporary.write_text(json.dumps(state,indent=1));os.replace(temporary,state_path)
    def record_of(phase):
        done=[r for r in rows if r['phase']==phase]
        return {'wins':sum(r['outcome']['result']=='win' for r in done),'losses':sum(r['outcome']['result']=='loss' for r in done)}
    def context_for(phase,index):
        return GameContext(index,memory,math.inf,record_of('training'),clock=clock,exam=phase=='exam',series_games=len(training),final=True)
    def close(model):
        if model is not None and hasattr(model,'close'):model.close()
    def run_reflection(session,summary):
        """Returns (outcome, stop). A pause or a repeated infrastructure failure leaves it pending."""
        for attempt in range(2):
            try:return reflect(session,summary,profile.reflection_seconds),None
            except BudgetHold as exc:return None,'budget_hold:'+str(exc)[:120]
            except (RuntimeError,TimeoutError,OSError,ValueError,KeyError,IndexError,TypeError) as exc:
                if attempt:return None,'reflection_infrastructure_abort:'+type(exc).__name__
        return None,'reflection_infrastructure_abort'
    frozen_sha=state.get('memory_frozen_sha256')
    if frozen_sha is not None and memory.freeze()!=frozen_sha:raise ValueError('frozen memory changed between runs')
    # A game that started but never produced a row: restore the notebook it started with.
    start=state.get('game_start')
    if start and start['row']==len(rows) and not memory.frozen and memory.read()!=start['memory']:
        memory.write(start['memory'],game=start['index'],source='restore_after_incomplete_game')
    # A reflection lost to a pause or failure is re-sent before the next game.
    pending=state.get('pending_reflection')
    if pending:
        phase,index,deal=plan[pending['row']]
        model=model_factory(lineage,pending['row'])
        session=_reflection_session(output,f'{phase}{index:03d}-reflection-retry{pending.get("tries",0)}.jsonl',model,deal,context_for(phase,index),profile,rules,python_backend)
        outcome,stop=run_reflection(session,pending['summary']);close(model)
        if outcome is None:
            pending['tries']=pending.get('tries',0)+1;save()
        else:
            rows[pending['row']]['reflection']={**outcome,'resent_after_pause':True};state.pop('pending_reflection');save()
    failures_this_run={}
    while stop is None and len(rows)<len(plan):
        phase,index,deal=plan[len(rows)]
        if phase=='exam' and frozen_sha is None:frozen_sha=memory.freeze();state['memory_frozen_sha256']=frozen_sha;save()
        key=f'{phase}{index}';attempt=state['attempts'].get(key,0)
        state['attempts'][key]=attempt+1
        state['game_start']={'row':len(rows),'index':index,'memory':memory.read(),'chain':memory.chain};save()
        context=context_for(phase,index);model=None
        started=clock()
        try:
            model=model_factory(lineage,len(rows))
            models=(model,None) if deal.seat==0 else (None,model)
            receipt=run_batched_game(output/(f'{phase}{index:03d}'+(f'-r{attempt}' if attempt else '')),models,shared_budget=wallet,profile=profile.game,
                wall_seconds=7200,referee_allocation_id=referee_allocation_id,session_class=partial(Track2TurnSession,track2=context),
                seed=deal.seed,size=deal.size,tribes=profile.tribes,preset=deal.preset,opponent='crazy',win_spec='capital_capture',
                rules=rules,python_backend=python_backend)
        except BudgetHold as exc:
            close(model);stop='budget_hold:'+str(exc)[:120];break
        session=context.session;outcome=outcome_for_model(receipt)
        if outcome['result']=='incomplete':
            # The infrastructure, not the model, failed: replay the same deal with the same notebook.
            if session is not None:state['replayed_accounting'].append(session.account.report())
            save();close(model);failures_this_run[key]=failures_this_run.get(key,0)+1
            if failures_this_run[key]>infrastructure_retries:stop='infrastructure_abort:'+str((receipt.get('failure')or{}).get('reason'))
            continue
        row=_row(phase,index,deal,receipt,session,outcome,clock()-started,seed_salt)
        if phase=='training':
            summary=game_summary(session.turn_log,outcome,profile.summary_bytes)
            reflection,stop=run_reflection(session,summary)
            if reflection is None:
                row['reflection']={'updated':False,'reason':'pending','pending':True}
                state['pending_reflection']={'row':len(rows),'summary':summary,'tries':0}
            else:row['reflection']=reflection
            row['accounting']=session.account.report()
        close(model)
        rows.append(row);state.pop('game_start',None);save()
        if on_game:on_game(row)
    complete=len(rows)==len(plan) and not state.get('pending_reflection')
    exam_rows=[r for r in rows if r['phase']=='exam']
    accounts=[r['accounting'] for r in rows if r['accounting']]+state['replayed_accounting']
    cost=sum(Decimal(a['cost']) for a in accounts);pending_cost=sum(Decimal(a['pending_cost']) for a in accounts)
    receipt={'protocol':'track2-final-v1','lineage':lineage,'plan_sha256':plan_sha,'complete':complete,'stop':None if complete else (stop or 'not_started'),
             'training_games':len(training),'exam_games':len(exam),'games_played':len(rows),'replayed_games':len(state['replayed_accounting']),
             'training_record':record_of('training'),'exam_record':record_of('exam'),'memory_frozen_sha256':state.get('memory_frozen_sha256'),
             'memory_chain':memory.chain,'exam_metrics':[r['metrics'] for r in exam_rows],'rows':rows,
             'api_charged_usd':str(cost),'api_pending_usd':str(pending_cost),'api_cost_upper_bound_usd':str(cost+pending_cost),'wallet':wallet.report()}
    (output/'lineage-receipt.json').write_text(json.dumps(receipt,indent=2))
    return receipt

def canonical_sha256(value)->str:
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()

def preregistration(*,roster:list[dict],master_seed_commitment:str,exam_maps:list[tuple[int,int,str]],training:list[Deal],lineages:int,
                    rules_sha256:str,harness_commit:str,profile:Track2Profile,caps:dict,seed_salt:str)->dict:
    """Fixed before launch and published as a hash. Seeds appear only as salted commitments until the run ends."""
    if lineages<2:raise ValueError('at least two independent notebook lineages')
    if len(seed_salt)<16:raise ValueError('seed commitments need a secret salt of at least 16 characters')
    exam=exam_deals(exam_maps)
    if len(exam)<8:raise ValueError('at least 8 exam games')
    return {'protocol':'track2-final-v1','roster':roster,'lineages_per_model':lineages,'training_games_per_lineage':len(training),
            'exam_games_per_lineage':len(exam),'training_deals':[d.wire(seed_salt) for d in training],'exam_deals':[d.wire(seed_salt) for d in exam],
            'seed_salt_sha256':hashlib.sha256(seed_salt.encode()).hexdigest(),
            'master_seed_commitment':master_seed_commitment,'rules_sha256':rules_sha256,'harness_commit':harness_commit,
            'rules':{'tribes':list(profile.tribes),'diplomacy':'on','opponent':'Crazy (replica)','win':'capture Crazy capital','round_cap':profile.game.round_cap,
                     'completion_tokens':profile.game.completion_tokens,'reasoning_tokens':profile.game.reasoning_tokens,'memory_bytes':profile.memory_bytes},
            'stopping':'none: every model plays every listed game; infrastructure aborts replay the same deal',
            'baseline':'Track 1 (same harness, notebook disabled) games of the same model on the same exam deals',
            'primary':'per model, paired by exam map (both mirrored seats = one unit): memory win share on the map (all lineages) minus '
                      'baseline win share on the same map; exact two-sided sign test over maps; 95% interval by map-level (cluster) bootstrap; '
                      'every lineage also reported separately; exact counts published; Wilson intervals descriptive only',
            'reproduced_exploit':'every lineage wins at least half of its exam games and the baseline wins at most one eighth of the same exam deals',
            'secondary':['rounds_survived (censored if capital never fell)','capital_fall_round','final_cities','cities_other_than_own_capital'],
            'caps':caps,'disclosed_differences':CLAUDE_CODE_DISCLOSURES,
            'mandatory_choice_rule':'one protected request per current public engine choice outside the ordinary bank; malformed/unresolved reply forfeits turn only, lapses unanswered choice without reward, then normal EndTurn; never a game forfeit'}

# Common release preparation is shared by both tracks; no publishing on import.
from .publication import FORBIDDEN_IN_PUBLICATION,CLAUDE_CODE_DISCLOSURES,publish_manifest,redact_for_publication
