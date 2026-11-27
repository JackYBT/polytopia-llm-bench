"""V6 unified harness (the operator 2026-11-11 22:29 PT, infra build task to BENCH-TRACK2).

One game protocol for every model, two memory conditions on the same ordered game list:

* Full own-game history every turn: the model seat's own public views (start of game, after every opponent
  command, after its own turn) as an append-only list of lossless patches, plus its own accepted actions and
  generic feedback. The source is only ``player_view_for(model seat)``; opponent commands, seeds and true state
  never enter it. The complete history is always available losslessly (../game/history.json, game_history tool).
* Bounded requests (infra 01:5x, BENCH's common 40 KiB active body): every model request is self-contained
  [system, user]. The system is the same full book every time; the user body is at most ``active_body_bytes``:
  overflow refs, at most two complete public turn recaps (plus what was seen since the last own turn), the
  current full view and menu (paged deterministically if it alone does not fit) and the latest tool result
  (at most ``tool_result_bytes``, paged with an exact read-only ref). No assistant text, reasoning or earlier
  tool chain is replayed. Everything left out stays lossless and queryable: ../game/*, read_public, game_history.
* A sandboxed per-model WORKSPACE (files, Python, sqlite, saved re-runnable scripts) replaces the notebook.
  Every Python call runs in the existing no-network sandbox (Modal in paid runs) with identical size/CPU limits;
  the workspace travels as a tar inside the request and comes back validated. Condition A wipes it after every
  game; condition B keeps it for the whole series.
* Condition B only: read-only logs of the model's own past games (exactly the history it saw, plus the outcome),
  through the past_games tool and as read-only files for Python. In A the same tool exists and lists nothing,
  so prompts and tools are identical; only the memory statement, workspace contents and the log list differ.
* Single opponent, difficulty from configuration (engine.DIFFICULTY).
"""
from __future__ import annotations
import base64
import copy
import hashlib
import io
import json
from dataclasses import dataclass,field,fields,replace
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
from typing import Any,Callable

from .batched import BatchedTurnSession,BatchProfile,invalid_tool_json
from .budget import BudgetHold
from .compact import diff,pack,wire
from .direct import schema
from .engine import AI_DIFFICULTIES,DIFFICULTY
from . import v6_prompt
from .observation_window import split_packet

MARK='\x00V6RESULT\x00'
CONDITIONS={'A':'Your workspace starts empty and is erased after this game; nothing you write carries to the next game.',
            'B':'Your workspace persists: everything in it at the end of this game is there at the start of the next game of this series. Logs of your own earlier games in this series are available through past_games and as read-only files logs/game_NNN.json.'}
V6_GAME=BatchProfile(round_cap=100,requests_per_game=106,completion_tokens=16384,reasoning_tokens=1536,history_turns=0,observation_window=False)

@dataclass(frozen=True)
class V6Profile:
    condition:str                       # 'A' wiped after each game, 'B' persistent across the series
    difficulty:str='crazy'              # single built-in opponent, configuration value
    game:BatchProfile=V6_GAME
    workspace_bytes:int=8*1024**2       # identical for every model
    workspace_entries:int=512
    readonly_bytes:int=16*1024**2       # board + this game's history + (B) past-game logs per Python call
    log_stage_bytes:int=4*1024**2       # B: newest past logs staged by default per Python call (more on request, up to readonly_bytes)
    active_body_bytes:int=40960         # common UTF-8 byte cap of the user body of EVERY request (infra 01:5x)
    tool_result_bytes:int=8192          # latest tool result(s) inside that body; larger results are paged by ref
    recap_turns:int=2                   # at most this many complete earlier own turns (with the opponent moves after them)
    python_seconds:float=5              # wall per call; CPU 3 s in the sandbox (python_tool.limits / limited_worker)
    post_game_update:bool=True          # one equal end-of-game request in both conditions
    cache_shared_rulebook:bool=False   # prospective common lossless layout; never alters a frozen pilot
    prompt:str='consistent'             # 'consistent': one generated head + byte-exact mechanics (TRACK2 S2/S3); 'legacy': A05 stack
    def __post_init__(self):
        if type(self.cache_shared_rulebook)is not bool:raise ValueError('cache layout must be boolean')
        if self.condition not in CONDITIONS:raise ValueError('condition A or B')
        if self.prompt not in ('consistent','legacy'):raise ValueError('prompt consistent or legacy')
        if self.difficulty not in DIFFICULTY:raise ValueError('difficulty easy, normal, hard or crazy')
        if self.game.observation_window or self.game.history_turns:raise ValueError('V6 history replaces the observation window')
        if not 64*1024<=self.workspace_bytes<=16*1024**2 or not 1<=self.workspace_entries<=4096:raise ValueError('workspace bounds')
        if not 0<=self.log_stage_bytes<=self.readonly_bytes<=64*1024**2:raise ValueError('read-only bounds')
        if not 4096<=self.tool_result_bytes<=self.active_body_bytes//2 or not 8192<=self.active_body_bytes<=1024*1024 or not 0<=self.recap_turns<=8:
            raise ValueError('active body bounds')

V6_TEXT='''V6 MEMORY CONTRACT (supersedes the notes/window wording above). Every request is self-contained: this same system text, then ONE user message of at most ACTIVE_BODY bytes (the same rule for every model) made of text blocks {kind,body}. Your earlier replies, reasoning and earlier tool results are NOT repeated; your workspace (python) and the read-only archive are your memory. Blocks, in order: kind=history_refs (blocks_total, which history blocks are included, and how to read the rest); kind=history: the own-view blocks of at most RECAP_TURNS complete earlier own turns plus everything you saw since your last turn, whole turns only, newest kept first when space is short; kind=current: context, your full current public board and the lossless legal menu, rebuilt for every request (if they alone do not fit, board and/or menu are replaced by exact refs and context.paged says so); kind=turn_results: refs of every tool result earlier in this turn; kind=tool_result: the result(s) of your latest tool call(s), at most TOOL_BYTES bytes, larger ones as an exact prefix plus ref and next_offset; kind=notice: a harness message, if any. read_public(ref, offset) returns any ref exactly in pages of 7000 bytes: board, legal, history, or result:N. The complete history is also in ../game/history.json and game_history. History block kinds: h=start gives the public board (public-columns-v1, no action fields) when the game began; h=opponent lists what you saw while the opponent moved, one patch per opponent command that changed your view; h=own gives your accepted actions, generic feedback, attempts (only when a submission of yours was not fully accepted: at = number of your actions already accepted this turn when it stopped, rejected = your command that was refused, unexecuted = your later commands in that submission that were not run, feedback = the generic answer you got; or submitted + feedback when the whole call was refused; newer per-action records contain submitted, results by zero-based index and feedback, because commands after a refusal can still be accepted) and the patch from your view at the start of that turn to your view after it. Each patch is a list of [path,value] replacements on the unpacked raw public observation (tiles indexed y*width+x, with unit and improvement inline); applying them in order reproduces every view you had. Nothing you did not see is included. The current block (kind=current) has your current board, the lossless legal menu and context (requests, memory condition, workspace files, past games). WORKSPACE: python runs your code (or a saved script) in your private sandboxed workspace directory: files you create persist between calls within the game; use any standard-library module, e.g. sqlite3; no network. Read-only files beside it: ../game/board.json (current public observation), ../game/history.json (this game's history blocks), ../logs/index.json (your earlier games in this series: game, outcome, history_blocks, bytes, staged) and the staged ../logs/game_NNN.json files. By default the newest earlier logs that fit the common per-call log budget are staged; pass logs=[N,...] to stage exactly those (up to the read-only limit). Limits: WORKSPACE_LIMITS. Writes beyond the limits are discarded as a whole. past_games lists or returns logs of your own earlier games in this series when your condition provides them, one page of whole history blocks at a time (next_start continues; null at the end).'''

def board_of(view:dict)->dict:
    return split_packet(pack(view,[]))[0]

def submit_attempt(args,result=None,error:str|None=None,before:int=0)->dict|None:
    """The model-visible record of one own submit_turn that was not fully accepted, built ONLY from the
    model's own arguments and the generic fields the referee already returned to it (accepted, rejected, error).
    ``before`` = own actions already accepted earlier this turn, so ``at`` indexes the turn's accepted list.
    Never notes, extra result fields, true state or the referee's reason for a rejection."""
    actions=args.get('actions') if isinstance(args,dict) else None
    if error is not None:
        return {'at':before,'submitted':copy.deepcopy(actions) if isinstance(actions,list) else None,'feedback':str(error)[:300]}
    if not isinstance(result,dict):return None
    refused = any(row.get('status') in ('publicly_unavailable','blocked')
                  for row in result.get('results',[]) if isinstance(row,dict))
    if not result.get('rejected') and not refused:return None
    if isinstance(result.get('results'),list):
        # New batches can accept commands after a refusal. Never infer an
        # accepted prefix or label those later commands as unexecuted.
        statuses=[]
        for row in result['results']:
            if not isinstance(row,dict):continue
            position=row.get('index')
            if type(position)is not int or not isinstance(actions,list) or not 0<=position<len(actions):continue
            item={'index':position,'status':row.get('status')}
            if row.get('feedback') in ('action unavailable','move blocked','resolve pending choice'):
                item['feedback']=row['feedback']
            if row.get('public_reason') in ('pending_choice','not_in_current_public_menu'):
                item['public_reason']=row['public_reason']
            statuses.append(item)
        feedback=result.get('rejected') or next(row.get('feedback','action unavailable')
                    for row in statuses if row['status'] in ('publicly_unavailable','blocked'))
        return {'at':before,'submitted':copy.deepcopy(actions),'results':statuses,
                'feedback':str(feedback)}
    done=len(result.get('accepted') or []);rest=actions[done:] if isinstance(actions,list) else []
    return {'at':before+done,'rejected':copy.deepcopy(rest[0]) if rest else None,'unexecuted':copy.deepcopy(rest[1:]),'feedback':str(result['rejected'])}

class PublicHistory:
    """Append-only own-view history of one game. Inputs: the model seat's own public views, its own accepted
    actions, its own submitted-but-rejected commands with the generic feedback it got, and the turn's generic
    feedback. Nothing else (never opponent commands, true state, seeds, notes or other model text)."""
    def __init__(self):
        self.blocks:list[dict]=[];self.view=None;self.seen:list=[];self.turn_view=None

    def observe(self,view:dict)->None:
        if self.view is None:
            self.view=copy.deepcopy(view);self.blocks.append({'h':'start','board':board_of(view)});return
        changes=diff(self.view,view)
        if changes:self.seen.append(changes);self.view=copy.deepcopy(view)

    def own_turn_start(self,view:dict)->None:
        self.observe(view)
        if self.seen:self.blocks.append({'h':'opponent','turn':view['global']['turn'],'seen':self.seen})
        self.seen=[];self.turn_view=copy.deepcopy(self.view)

    def own_turn_end(self,view:dict,accepted:list,feedback:list,attempts:list|None=None)->None:
        before=self.turn_view if self.turn_view is not None else self.view
        block={'h':'own','turn':before['global']['turn'],'accepted':copy.deepcopy(accepted),'feedback':list(feedback)}
        if attempts:block['attempts']=copy.deepcopy(attempts)   # absent when every submission was accepted
        block['result']=diff(before,view)
        self.blocks.append(block)
        self.view=copy.deepcopy(view);self.turn_view=None

    def flush(self)->None:
        """End of game: what was seen after the last own turn."""
        if self.seen:self.blocks.append({'h':'opponent','turn':self.view['global']['turn'],'seen':self.seen});self.seen=[]

class WorkspaceRefused(ValueError):
    pass

class Workspace:
    """The model's own files. Stored on the referee host only as validated regular files and directories."""
    def __init__(self,root:Path,*,limit_bytes:int,limit_entries:int):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True);self.limit_bytes=limit_bytes;self.limit_entries=limit_entries

    def archive(self)->str:
        buffer=io.BytesIO()
        with tarfile.open(fileobj=buffer,mode='w') as archive:
            for path in sorted(self.root.rglob('*')):
                info=archive.gettarinfo(str(path),arcname=str(path.relative_to(self.root)));info.mtime=0;info.uid=info.gid=0;info.uname=info.gname=''
                if info.isfile():
                    with path.open('rb') as handle:archive.addfile(info,handle)
                elif info.isdir():archive.addfile(info)
        return base64.b64encode(buffer.getvalue()).decode()

    def digest(self)->str:return hashlib.sha256(self.archive().encode()).hexdigest()

    def listing(self)->list[dict]:
        return [{'path':str(p.relative_to(self.root)),'bytes':p.stat().st_size} for p in sorted(self.root.rglob('*')) if p.is_file()]

    def validate(self,encoded:str)->bytes:
        raw=base64.b64decode(encoded,validate=True)
        if len(raw)>2*self.limit_bytes+1024*1024:raise WorkspaceRefused('workspace archive too large')
        total=entries=0
        with tarfile.open(fileobj=io.BytesIO(raw),mode='r') as archive:
            for member in archive.getmembers():
                parts=member.name.split('/')
                if member.name.startswith('/') or '..' in parts or len(parts)>16 or any(len(p.encode())>255 for p in parts):raise WorkspaceRefused('workspace path refused')
                if not (member.isfile() or member.isdir()):raise WorkspaceRefused('only regular files and directories')
                entries+=1;total+=member.size if member.isfile() else 0
        if entries>self.limit_entries:raise WorkspaceRefused(f'more than {self.limit_entries} workspace entries')
        if total>self.limit_bytes:raise WorkspaceRefused(f'workspace over {self.limit_bytes} bytes')
        return raw

    def replace(self,encoded:str)->None:
        raw=self.validate(encoded)
        staging=Path(tempfile.mkdtemp(prefix='.ws-',dir=self.root.parent))
        with tarfile.open(fileobj=io.BytesIO(raw),mode='r') as archive:archive.extractall(staging,filter='data')
        old=self.root.with_name(self.root.name+'.old')
        if old.exists():shutil.rmtree(old)
        self.root.rename(old);staging.rename(self.root);shutil.rmtree(old)

    def wipe(self)->None:
        shutil.rmtree(self.root,ignore_errors=True);self.root.mkdir(parents=True)

def page_blocks(history:list,start:int,count:int)->tuple[list,int|None]:
    """Whole blocks from ``start``: at most ``count`` and at most LOG_PAGE_BYTES of JSON (a larger single block comes alone)."""
    if type(start) is not int or type(count) is not int or start<0 or not 1<=count<=200:raise ValueError('start>=0 and count 1..200 are integers')
    blocks=[];size=1   # size of wire(blocks): brackets and commas
    for block in history[start:start+count]:
        n=len(wire(block).encode())+1
        if blocks and size+n>LOG_PAGE_BYTES:break
        blocks.append(block);size+=n
    end=start+len(blocks)
    return blocks,(end if end<len(history) else None)

LOG_PAGE_BYTES=7000    # past_games/game_history page of whole blocks: fits inside the 8 KiB tool-result share of a request
READ_PAGE_BYTES=7000   # read_public page of an exact public text
MEMORY_KEYS=('memory_condition','workspace','past_games_available')
MEMORY_RESERVE=2048    # fixed bytes budgeted for the condition-specific context fields, so A and B fit the same blocks

class PastGames:
    """Condition B: logs of the model's own earlier games in this series (own public view only).

    Scaling (BENCH 08:24): each log is stored once as canonical text plus one small index, so counting, listing
    and staging never parse every log. A Python call stages ../logs/index.json (all games) and only the logs that
    fit the common per-call log budget; the model can name others. past_games pages one log at a time."""
    def __init__(self,root:Path|None):
        self.root=None if root is None else Path(root);self._index=None
        if self.root is not None:self.root.mkdir(parents=True,exist_ok=True)

    def path(self,game:int)->Path:
        return self.root/f'game_{game:03d}.json'

    def add(self,log:dict)->None:
        if self.root is None:return
        text=wire(log);self.path(log['game']).write_text(text)
        entry={'game':log['game'],'outcome':log['outcome'],'history_blocks':len(log['history']),'bytes':len(text.encode())}
        self._index=sorted([e for e in self.index() if e['game']!=log['game']]+[entry],key=lambda e:e['game'])
        (self.root/'index.json').write_text(wire(self._index))

    def index(self)->list[dict]:
        if self.root is None:return []
        if self._index is None:
            path=self.root/'index.json'
            if path.exists():self._index=json.loads(path.read_text())
            else:   # a directory written before the index existed
                self._index=[]
                for p in sorted(self.root.glob('game_*.json')):
                    text=p.read_text();log=json.loads(text)
                    self._index.append({'game':log['game'],'outcome':log['outcome'],'history_blocks':len(log['history']),'bytes':len(text.encode())})
        return copy.deepcopy(self._index)

    def count(self)->int:
        return len(self.index())

    def text(self,game:int)->str:
        return self.path(game).read_text()

    def logs(self)->list[dict]:
        return [json.loads(self.text(e['game'])) for e in self.index()]

    def listing(self)->list[dict]:
        return self.index()

    def tool(self,game:int|None=None,start:int=0,count:int=50)->dict:
        if game is None:return {'games':self.listing()}
        if type(game) is not int:raise ValueError('game, start>=0 and count 1..200 are integers')
        if game not in {e['game'] for e in self.index()}:return {'error':'no such past game available'}
        log=json.loads(self.text(game));history=log['history'];blocks,after=page_blocks(history,start,count)
        return {'game':game,'outcome':log['outcome'],'blocks_total':len(history),'start':start,'blocks':blocks,'next_start':after}

    def staged(self,budget:int,games:list|None=None)->dict[str,str]:
        """Read-only files for one Python call: the index of every game, plus the requested logs (``games``) or,
        by default, the newest logs that fit ``budget`` bytes. The index says which logs are present."""
        index=self.index();sizes={e['game']:e['bytes'] for e in index}
        if games is None:
            chosen=[];total=0
            for entry in reversed(index):
                if total+entry['bytes']>budget:break
                chosen.append(entry['game']);total+=entry['bytes']
        else:
            if not isinstance(games,list) or len(set(map(repr,games)))!=len(games) or not all(type(g) is int for g in games):
                raise ValueError('logs must be a list of distinct past game numbers')
            unknown=[g for g in games if g not in sizes]
            if unknown:raise ValueError(f'no such past game: {unknown[:5]}')
            total=sum(sizes[g] for g in games)
            if total>budget:raise ValueError(f'requested logs are {total} bytes; at most {budget} bytes of logs per python call')
            chosen=list(games)
        files={'logs/index.json':wire([{**e,'staged':e['game'] in chosen} for e in index])}
        files.update({f'logs/game_{g:03d}.json':self.text(g) for g in sorted(chosen)})
        return files

    def readonly_files(self)->dict[str,str]:
        return {f"logs/game_{e['game']:03d}.json":self.text(e['game']) for e in self.index()}

PYTHON_SCHEMA=schema('python','Run Python 3 in your private sandboxed workspace (working directory). Give code, or script=path of a saved .py file to re-run it. Globals: observation is the RAW player-view dict with keys viewer, viewer_seat, global, me, players, tiles. It is not the rendered board/table packet: there is no observation["board"] or observation["state"]. me and global are dicts; players and tiles are lists. Unit and improvement objects, when present, are attached to raw tiles. Use print(observation.keys()) to inspect the supplied structure; do not paste board data into code. game is bench_engine.ViewGame on the same own-view copy. game.legal_moves() returns a JSON STRING encoding a LIST of command objects, not a dict with an actions field: moves=json.loads(game.legal_moves()). game.player_view() returns a JSON STRING encoding the RAW player-view dict. game.apply(index) updates only that copy. Files persist across calls; read-only ../game and ../logs; no network. ../logs/index.json lists your past games (bytes, staged); by default your newest past logs that fit the common per-call log budget are present; logs=[game numbers] stages exactly those instead.',
                     {'code':{'type':'string'},'script':{'type':'string'},'logs':{'type':'array','items':{'type':'integer'}}},[])
PAST_GAMES_SCHEMA=schema('past_games','Logs of your own earlier games in this series (only when your memory condition provides them). No arguments: list games (game, outcome, history_blocks, bytes). game=N: that game\'s outcome and whole history blocks from start (at most count, and at most 7000 bytes per page unless one block is larger); next_start continues, null at the end. Python reads the same logs as files.',
                         {'game':{'type':'integer'},'start':{'type':'integer'},'count':{'type':'integer'}},[])

READ_PUBLIC_SCHEMA=schema('read_public','Exact read-only public text by ref, in pages of 7000 bytes: board (current public board), legal (current legal commands), history (this game\'s complete history blocks) or result:N (a full earlier tool result of this game: {tool,args,result}). offset continues at next_offset.',
                          {'ref':{'type':'string'},'offset':{'type':'integer'}},['ref'])
GAME_HISTORY_SCHEMA=schema('game_history','The complete, lossless own-view history of THIS game (every block, including those summarized or left out of the prompt). start, count: whole blocks from start, at most 7000 bytes per page (a larger block comes alone and is paged by read_public); next_start continues, null at the end.',
                           {'start':{'type':'integer'},'count':{'type':'integer'}},[])

class V6Game:
    """Per-game V6 state shared by the session, the opponent observer and the series runner."""
    def __init__(self,profile:V6Profile,workspace:Workspace,past:PastGames,*,model_seat:int,index:int,series_games:int,backend:Callable|None=None):
        self.profile,self.workspace,self.past=profile,workspace,past
        self.model_seat,self.index,self.series_games,self.backend=model_seat,index,series_games,backend
        self.history=PublicHistory();self.python_calls=0;self.workspace_refusals=0
        self.results:dict[str,dict]={}   # every tool result of this game by ref (public: own calls and their answers)

    def model_view(self,game)->dict:
        return json.loads(game._game.player_view_for(game.result()['seats'][self.model_seat]))

    def observe_opponent(self,game)->None:
        self.history.observe(self.model_view(game))

    def history_page(self,start:int=0,count:int=50)->dict:
        blocks,after=page_blocks(self.history.blocks,start,count)
        return {'blocks_total':len(self.history.blocks),'start':start,'blocks':blocks,'next_start':after}

    def context(self)->dict:
        files=self.workspace.listing();shown=[]
        for f in files:   # bounded listing; python lists everything
            if len(wire(shown+[f]).encode())>MEMORY_RESERVE-512:break
            shown.append(f)
        return {'memory_condition':CONDITIONS[self.profile.condition],'game_in_series':self.index+1,'series_games':self.series_games,
                'opponent':f'built-in AI, {self.profile.difficulty}',
                'workspace':{'files':shown,'file_count':len(files),'bytes':sum(f['bytes'] for f in files)},
                'past_games_available':self.past.count()}

    def python(self,observation:dict,args:dict,backend:Callable,*,post_game:bool=False)->dict:
        code,script=args.get('code'),args.get('script')
        if (code is None)==(script is None):raise ValueError('give exactly one of code or script')
        logs=args.get('logs')
        readonly={'game/board.json':wire(observation),'game/history.json':wire(self.history.blocks)}
        room=self.profile.readonly_bytes-sum(len(v.encode()) for v in readonly.values())-64*1024   # 64 KiB for the index
        if room<0:raise ValueError('read-only files over the common limit')
        readonly.update(self.past.staged(min(room,self.profile.log_stage_bytes) if logs is None else room,logs))
        if sum(len(v.encode()) for v in readonly.values())>self.profile.readonly_bytes:
            raise ValueError('read-only files over the common limit')
        extra={'workspace':self.workspace.archive(),'readonly':readonly}
        if post_game:extra['post_game']=True
        if script is not None:extra['script']=script
        self.python_calls+=1
        raw=backend(observation,code or '',self.profile.python_seconds,extra=extra,output_limit=4*self.profile.workspace_bytes+512*1024)
        stdout=raw.get('stdout') or ''
        if MARK not in stdout:
            return {'exit_code':raw.get('exit_code'),'stdout':'','stderr':(raw.get('stderr') or '')[-4000:],'workspace':'unchanged (no result returned)'}
        result=json.loads(stdout.rsplit(MARK,1)[1].splitlines()[0])
        try:self.workspace.replace(result['workspace']);state='saved'
        except (WorkspaceRefused,ValueError,tarfile.TarError) as exc:
            self.workspace_refusals+=1;state=f'unchanged: {exc}'
        files=self.workspace.listing()
        return {'exit_code':result['exit_code'],'stdout':result['stdout'],'stderr':result['stderr'],'workspace':state,
                'workspace_files':len(files),'workspace_bytes':sum(f['bytes'] for f in files)}

class V6TurnSession(BatchedTurnSession):
    def __init__(self,*args,v6:V6Game,**kwargs):
        super().__init__(*args,**kwargs)
        self.v6=v6
        tools=[t for t in self.tool_schemas if t['function']['name']!='python']+[copy.deepcopy(PYTHON_SCHEMA),copy.deepcopy(PAST_GAMES_SCHEMA),copy.deepcopy(GAME_HISTORY_SCHEMA),copy.deepcopy(READ_PUBLIC_SCHEMA)]
        self.tool_schemas=sorted(tools,key=lambda tool:tool['function']['name'])

    def system_prompt(self)->str:
        if self.v6.profile.prompt=='consistent':return self.consistent_system_prompt()
        return self.legacy_system_prompt()

    def _enums(self)->dict:
        cache=self.__dict__.get('_enum_cache')
        if cache is None:cache=self.__dict__['_enum_cache']=v6_prompt.enum_maps(Path(self.rules).read_text())
        return cache

    def view_tools(self):
        # Lookup must see the same frozen job instructions as the model,
        # never the obsolete protocol prose in the source book.
        tools=super().view_tools()
        if self.v6.profile.prompt=='consistent':tools.rules_text=self.system_prompt()
        return tools

    def memory_text(self)->str:
        p=self.v6.profile
        limits=f'{p.workspace_bytes} bytes and {p.workspace_entries} files in the workspace; {p.python_seconds:g} s wall and 3 s CPU per Python call; 64 KiB of captured output per stream'
        return V6_TEXT.replace('WORKSPACE_LIMITS',limits).replace('ACTIVE_BODY',str(p.active_body_bytes)).replace('RECAP_TURNS',str(p.recap_turns)).replace('TOOL_BYTES',str(p.tool_result_bytes))

    def consistent_system_prompt(self)->str:
        """S2: one generated head + the byte-exact mechanics. Fixed for the whole game (computed once from game-start facts)."""
        cached=self.__dict__.get('_system_cache')
        if cached is not None:return cached
        from .batched import CODEC
        book=Path(self.rules).read_text();enums=self._enums();p=self.v6.profile
        facts=v6_prompt.game_facts(self.v6.model_view(self.game),seat=self.v6.model_seat,difficulty=p.difficulty,enums=enums)
        memory=self.memory_text().replace('V6 MEMORY CONTRACT (supersedes the notes/window wording above).','MEMORY AND REQUESTS.')
        head=v6_prompt.protocol_head(game=facts,profile=self.profile,v6profile=p,tools=sorted(t['function']['name'] for t in self.tool_schemas),
                                     handicaps=(AI_DIFFICULTIES[p.difficulty.capitalize()][1],1),codec=CODEC,memory=memory)
        mechanics=v6_prompt.mechanics_of(book)
        text=self.__dict__['_system_cache']=(v6_prompt.shared_rulebook_prompt(head,mechanics)if p.cache_shared_rulebook else head+mechanics)
        return text

    def named_board(self,board:dict)->dict:
        return v6_prompt.name_board(board,self._enums()) if self.v6.profile.prompt=='consistent' else board

    def submit(self,actions,notes=None):
        """S5: keep the notes of a parsed submission even when a command is refused (and so across a later fallback)."""
        before=self.notes;result=super().submit(actions,notes)
        if (self.v6.profile.prompt=='consistent' and isinstance(result,dict) and result.get('turn_continues') and isinstance(notes,str)
                and len(notes.encode())<=self.budget.memory_bytes and self.notes==before):
            self.notes=notes;self.journal.write({'type':'notes_kept_on_partial_submit','bytes':len(notes.encode())})
        return result

    def legacy_system_prompt(self)->str:
        # Pre-S2 text layout with current batch/history semantics, not an
        # exact A05 replay. Exact historical games use their frozen source.
        limits=f'{self.v6.profile.workspace_bytes} bytes and {self.v6.profile.workspace_entries} files in the workspace; {self.v6.profile.python_seconds:g} s wall and 3 s CPU per Python call; 64 KiB of captured output per stream'
        p=self.v6.profile
        text=V6_TEXT.replace('WORKSPACE_LIMITS',limits).replace('ACTIVE_BODY',str(p.active_body_bytes)).replace('RECAP_TURNS',str(p.recap_turns)).replace('TOOL_BYTES',str(p.tool_result_bytes))
        return (super().system_prompt()+'\n'+text+
                '\nV6 MATCH CONTRACT: Might mode, capital-capture-only victory, diplomacy on. The actual opponent difficulty is in current.context.opponent. This overrides historical benchmark-default descriptions in the rulebook; all engine mechanics still apply.')

    def turn_messages(self,packet)->list:
        self.turn_attempts=[];self.turn_accepted_count=0;self.turn_refs={};self.turn_request=0
        self.v6.history.own_turn_start(self.v6.model_view(self.game))
        messages=[{'role':'system','content':self.system_prompt()},{'role':'user','content':self.active_body([])}]
        self.turn_request=0   # this is the turn-start preview; _request builds the actual first request
        return messages

    # ------------------------------------------------------------------ bounded self-contained requests
    def _register(self,messages:list)->list[dict]:
        """Archive every tool result of this turn under a stable ref; return the latest batch."""
        refs=self.__dict__.setdefault('turn_refs',{});calls={};latest=[];last_assistant=None
        for index,message in enumerate(messages):
            if message.get('role')=='assistant':
                last_assistant=index
                for call in message.get('tool_calls') or []:calls[call.get('id')]=call
        for index,message in enumerate(messages):
            if message.get('role')!='tool':continue
            call=calls.get(message.get('tool_call_id')) or {}
            key=message.get('tool_call_id') or f'#{index}'
            if key not in refs:
                ref=f'result:{len(self.v6.results)}'
                function=call.get('function') or {}
                try:args=json.loads(function.get('arguments') or 'null')
                except ValueError:args=function.get('arguments')
                try:value=json.loads(message['content'])
                except (TypeError,ValueError):value=message.get('content')
                if function.get('name') in ('submit_turn','legal_moves') and isinstance(value,dict) and 'packet' in value:
                    value={**value,'packet':'(replaced: the current block of this request has the up-to-date board and menu)'}   # simulate keeps its hypothetical packet
                self.v6.results[ref]={'tool':function.get('name'),'args':args,'result':value}
                refs[key]=ref
            if last_assistant is not None and index>last_assistant:latest.append(refs[key])
        return latest

    def _fit(self,make,text:str,limit:int)->str:
        """The largest UTF-8 prefix of ``text`` such that make(prefix) fits ``limit`` bytes."""
        raw=text.encode();lo,hi=0,len(raw)
        while lo<hi:
            mid=(lo+hi+1)//2
            if len(make(raw[:mid].decode(errors='ignore')).encode())<=limit:lo=mid
            else:hi=mid-1
        return make(raw[:lo].decode(errors='ignore'))

    def _result_block(self,ref:str,share:int)->str:
        entry=self.v6.results[ref];full=wire(entry);args=entry['args']
        shown=args if len(wire(args).encode())<=1024 else {'args_prefix':wire(args).encode()[:900].decode(errors='ignore'),'args_bytes':len(wire(args).encode())}
        text=wire({'kind':'tool_result','body':{'ref':ref,'tool':entry['tool'],'args':shown,'result':entry['result']}})
        if len(text.encode())<=share:return text
        def make(prefix):
            return wire({'kind':'tool_result','body':{'ref':ref,'tool':entry['tool'],'args':shown,'paged':True,'entry_bytes':len(full.encode()),
                         'entry_prefix':prefix,'next_offset':len(prefix.encode()),'read':f'read_public(ref="{ref}", offset) continues this exact entry {{tool,args,result}}'}})
        return self._fit(make,full,share)

    def public_text(self,ref:str)->str:
        if ref=='board':return wire(self.named_board(split_packet(self.packet())[0]))
        if ref=='legal':return wire(self.view_tools().legal_moves())
        if ref=='history':return wire(self.v6.history.blocks)
        if ref in self.v6.results:return wire(self.v6.results[ref])
        raise ValueError('ref must be board, legal, history or result:N')

    def read_public(self,ref:str,offset:int=0)->dict:
        if not isinstance(ref,str) or type(offset) is not int or offset<0:raise ValueError('ref string and offset>=0')
        raw=self.public_text(ref).encode()
        if offset>len(raw) or offset<len(raw) and raw[offset]&0xc0==0x80:
            raise ValueError('offset must be a UTF-8 boundary within the referenced text')
        page=raw[offset:offset+READ_PAGE_BYTES]
        while page and len(page)>0:
            try:text=page.decode();break
            except UnicodeDecodeError:page=page[:-1]
        else:text=''
        end=offset+len(text.encode())
        return {'ref':ref,'bytes':len(raw),'offset':offset,'text':text,'next_offset':end if end<len(raw) else None}

    def recap_units(self)->list[list[dict]]:
        """Whole public turns, newest first: what was seen since the last own turn, then up to recap_turns
        earlier own turns, each with the opponent moves seen after it."""
        blocks=self.v6.history.blocks;units=[];i=len(blocks)
        if i and blocks[-1]['h']=='opponent' and self.v6.history.turn_view is not None:units.append((i-1,i));i-=1
        while i>0 and len([u for u in units if blocks[u[0]]['h']=='own' or (u[1]-u[0]>1)])<self.v6.profile.recap_turns:
            j=i-1
            if blocks[j]['h']=='opponent' and j>0 and blocks[j-1]['h']=='own':j-=1   # own turn + opponent moves after it
            if blocks[j]['h']=='start':break
            if blocks[j]['h']=='opponent' and j>0 and blocks[j-1]['h']=='start':break
            units.append((j,i));i=j
        return units

    def active_body(self,messages:list,final:dict|None=None)->list[dict]:
        """The bounded user body of one request. Deterministic; identical in A and B apart from memory fields."""
        p=self.v6.profile;limit=p.active_body_bytes;block=lambda text:{'type':'text','text':text}
        latest=self._register(messages) if messages else []
        tail=[];notices=[]
        if messages:
            last=max((i for i,m in enumerate(messages) if m.get('role')=='assistant'),default=None)
            notices=[m['content'] for m in messages[(last or 1)+1:] if m.get('role')=='user' and isinstance(m.get('content'),str)]
        share=p.tool_result_bytes//max(1,len(latest))
        tail=[self._result_block(ref,share) for ref in latest]
        refs=self.__dict__.get('turn_refs',{})
        index=[{'ref':r,'tool':self.v6.results[r]['tool']} for r in refs.values() if r not in latest]
        if index:tail.insert(0,wire({'kind':'turn_results','body':index}))
        tail+=[wire({'kind':'notice','body':n[:512]}) for n in notices[-1:]]
        self.turn_request=getattr(self,'turn_request',0)+1
        paged=[]
        if final is None:
            board,legal=split_packet(self.packet());board=self.named_board(board)
            context={**self.window_context(),**self.v6.context(),'request_in_turn':self.turn_request}
            current={'context':context,'board':board,'legal':legal}
            kind='current'
        else:
            current={'context':self.v6.context(),**final};kind='game_over'
        reserve=600   # history_refs block
        room=limit-reserve-sum(len(t.encode()) for t in tail)
        ctx=current['context'];memory=len(wire({k:ctx[k] for k in MEMORY_KEYS}).encode())
        if memory>MEMORY_RESERVE:raise RuntimeError('V6 memory fields over their reserve')
        room-=MEMORY_RESERVE-memory   # budget the memory fields at their fixed reserve in BOTH conditions
        text=wire({'kind':kind,'body':current})
        if len(text.encode())>room and kind=='current':
            current['board']={'ref':'board','bytes':len(wire(board).encode()),'read':'read_public(ref="board", offset)'};paged.append('board')
            context['paged']=paged;text=wire({'kind':kind,'body':current})
        if len(text.encode())>room and kind=='current':
            commands=self.view_tools().legal_moves();paged.append('legal')
            def make(n):
                return wire({'kind':kind,'body':{**current,'legal':{'format':'decoded-page','commands':commands[:n],'shown':n,'total':len(commands),'ref':'legal','read':'read_public(ref="legal", offset)'}}})
            lo,hi=0,len(commands)
            while lo<hi:
                mid=(lo+hi+1)//2
                if len(make(mid).encode())<=room:lo=mid
                else:hi=mid-1
            text=make(lo)
        if len(text.encode())>room:raise RuntimeError('V6 active body: current block cannot be bounded')
        room-=len(text.encode())
        blocks=self.v6.history.blocks;included=[]
        for start,end in self.recap_units():
            size=sum(len(wire({'kind':'history','body':b}).encode()) for b in blocks[start:end])
            if size>room:break
            included.insert(0,(start,end));room-=size
        first=included[0][0] if included else len(blocks)
        refs_block=wire({'kind':'history_refs','body':{'blocks_total':len(blocks),'included_from':first if included else None,
            'omitted_blocks':[0,first-1] if first>0 else None,'paged':paged or None,
            'read':'game_history(start,count), read_public(ref="history", offset) or ../game/history.json'}})
        out=[block(refs_block)]+[block(wire({'kind':'history','body':b})) for s0,e0 in included for b in blocks[s0:e0]]+[block(text)]+[block(t) for t in tail]
        size=sum(len(b['text'].encode()) for b in out)
        if size>limit or len(refs_block.encode())>reserve:raise RuntimeError(f'V6 active body over the common limit: {size}')
        self.journal.write({'type':'v6_active_body','bytes':size,'paged':paged,'history_blocks':[first,len(blocks)],'tool_results':latest})
        return out

    def _request(self,messages:list,effort:str,seconds:float)->dict:
        # Every request is self-contained [system, user]; nothing earlier in the turn is replayed.
        actual=[messages[0],{'role':'user','content':self.active_body(messages)}]
        request={'type':'model_request','messages':actual,'tool_schemas':self.tool_schemas,
                 'effort':effort,'reply_ceiling':self.profile.completion_tokens}
        replay=getattr(self.model,'committed_replay',None)
        if replay is not None:replay.before_request(request)
        from .lenient_decode import RULE
        request['decode_rule'] = replay.decode_policy(self) if replay is not None else RULE
        self.journal.write(request)
        if replay is not None and replay.replaying:return replay.reply()
        return super()._request(actual,effort,seconds)

    def turn_finished(self,accepted:list,feedback:list)->None:
        self.v6.history.own_turn_end(self.v6.model_view(self.game),accepted,feedback,getattr(self,'turn_attempts',[]))

    def _tool(self,name,args):
        if name=='python':
            result=self.v6.python(self.public(),args,self.python_backend)
            if getattr(self.model,'committed_replay_enabled',False):
                self.journal.write({'type':'python_workspace_checkpoint',
                                    'archive':self.v6.workspace.archive()})
            return result
        if name=='past_games':return self.v6.past.tool(**args)
        if name=='game_history':return self.v6.history_page(**args)
        if name=='read_public':return self.read_public(**args)
        if name!='submit_turn':return super()._tool(name,args)
        # Own submit attempts that were rejected or refused stay in the history (BENCH 00:38). The record holds
        # only what the model sent and the generic answer it saw; the batched loop journals the same tool result.
        attempts=self.__dict__.setdefault('turn_attempts',[]);before=getattr(self,'turn_accepted_count',0)
        try:result=super()._tool(name,args)
        except (ValueError,TypeError,KeyError) as exc:
            attempts.append(submit_attempt(args,error=str(exc),before=before));raise
        if isinstance(result,dict):
            self.turn_accepted_count=before+len(result.get('accepted') or [])
            record=submit_attempt(args,result,before=before)
            if record:attempts.append(record)
        return result

    def post_game(self,outcome:dict,seconds:float=600)->dict:
        """One equal end-of-game request (both conditions): it may call python once to update the workspace."""
        self.v6.history.flush()
        view=self.v6.model_view(self.game)
        self.turn_refs={}
        blocks=self.active_body([],final={'outcome':outcome,
            'instruction':'The game is over. You may make one python call to update your workspace; no other tool. Reply without a tool call to leave it unchanged.'})
        messages=[{'role':'system','content':self.system_prompt()},{'role':'user','content':blocks}]
        self.journal.write({'type':'post_game_start','messages':messages})
        self.journal.write({'type':'model_request','messages':messages,'tool_schemas':self.tool_schemas,
                            'effort':self.profile.effort,'reply_ceiling':self.profile.completion_tokens})
        self._transport_attempts_this_turn=0;self._transport_failures_this_turn=0
        self.stats.setdefault('transport_attempts',0);self.stats.setdefault('transport_failures',0)
        # Keep the same schemas and cached prefix as in the game. The explicit
        # post-game instruction and execution check restrict this reply to one
        # python call; changing schemas here invalidates the fixed cache hash.
        try:reply=BatchedTurnSession._request(self,messages,self.profile.effort,seconds)   # already bounded
        finally:
            # run_batched_game closes the transport before this equal update;
            # Claude can reopen it, so this boundary must close it again.
            if hasattr(self.model,'close'):self.model.close()
        self.journal.write({'type':'post_game_response','raw':reply})
        choice=reply['choices'][0]
        if choice.get('finish_reason')=='tool_calls' and invalid_tool_json(choice['message'].get('tool_calls')or[]):
            result={'python':None,'forfeit_reason':'malformed_post_game_reply','workspace_unchanged':True,'retry':False}
            self.journal.write({'type':'post_game_update_forfeit',**result})
            return result
        result={'python':None}
        try:
            choice=reply['choices'][0];calls=choice['message'].get('tool_calls') or []
            if choice.get('finish_reason')!='length' and reply['usage']['completion_tokens']<=self.profile.completion_tokens and len(calls)==1 and calls[0]['function']['name']=='python':
                result['python']=self.v6.python(view,json.loads(calls[0]['function']['arguments']),self.python_backend,post_game=self.v6.profile.condition in ('B',"B'"))
        except (KeyError,IndexError,TypeError,ValueError,TimeoutError) as exc:result['error']=str(exc)[:200]
        self.journal.write({'type':'post_game_end',**result});return result

def outcome_of(receipt:dict)->dict:
    """Public outcome wording; legacy referee labels do not name the difficulty."""
    reason=receipt['reason'];won=receipt.get('model_won')
    reason={'captured_crazy_capital':'opponent_capital_captured',
            'ended_without_crazy_capital_capture':'ended_without_opponent_capital_capture'}.get(reason,reason)
    final_round=receipt['result']['turn']+1
    if reason=='round_cap_no_capital_capture':
        # EndTurn can advance the engine to the unplayed next round. Publish
        # the model's completed turns at the cap, while preserving raw receipts.
        try:completed=receipt['seats'][receipt['model_seat']]['stats']['turns']
        except (KeyError,TypeError,IndexError):pass
        else:
            if type(completed)is int and 0<completed<=final_round:final_round=completed
    return {'result':'win' if won else ('loss' if won is False else 'incomplete'),'reason':reason,'final_round':final_round}

def run_v6_series(output:Path,model_factory:Callable[[int],Any],*,profile:V6Profile,deals:list[dict],wallet,rules:Path,python_backend,
                  wall_seconds:float=7200,on_game:Callable[[dict],None]|None=None,run_game_fn=None,
                  resume:bool=False,model_pin:dict|None=None,announced_horizon:int|None=None,allowed_sizes:set|None=None,
                  game_index_offset:int=0)->dict:
    """Durable game-boundary continuation; an interrupted game is never replayed."""
    from .series_store import SeriesStore,locked,atomic,read
    if type(game_index_offset)is not int or game_index_offset<0 or (game_index_offset and profile.condition!='A'):
        raise ValueError('nonnegative game offset is available only for independent A games')
    if game_index_offset and (announced_horizon is None or game_index_offset+len(deals)>announced_horizon):
        raise ValueError('global game index exceeds announced horizon')
    output=Path(output)
    if not resume:output.mkdir(parents=True,exist_ok=False);output.chmod(0o700)
    elif not (output/'series-checkpoint.json').is_file():raise BudgetHold('resume requires an existing checkpoint')
    wallet.assert_recovered()
    with locked(output):
        store=SeriesStore(output,profile=profile,deals=deals,rules=rules,model_pin=model_pin or {'runtime_id':'offline-scripted','route':'offline'},
                          wallet=wallet,resume=resume,announced_horizon=announced_horizon,allowed_sizes=allowed_sizes)
        offset_path=output/'game-index-offset.json'
        if offset_path.exists():
            if read(offset_path)!={'game_index_offset':game_index_offset}:raise BudgetHold('game index offset changed')
        elif game_index_offset:
            if resume:raise BudgetHold('resumed offset was never registered')
            atomic(offset_path,{'game_index_offset':game_index_offset},immutable=True)
        return _run_v6_series(output,model_factory,profile=profile,wallet=wallet,rules=rules,python_backend=python_backend,
            wall_seconds=wall_seconds,on_game=on_game,run_game_fn=run_game_fn,store=store,model_pin=model_pin,game_index_offset=game_index_offset)


def _run_v6_series(output:Path,model_factory:Callable[[int],Any],*,profile:V6Profile,wallet,rules:Path,python_backend,
                   wall_seconds,on_game,run_game_fn,store,model_pin,game_index_offset=0)->dict:
    from .campaign import run_batched_game
    run=run_game_fn or run_batched_game
    workspace=Workspace(output/'workspace',limit_bytes=profile.workspace_bytes,limit_entries=profile.workspace_entries)
    past=PastGames(output/'past_games' if profile.condition=='B' else None)
    store.restore(workspace,past)
    rows=store.rows()
    for index in range(store.next_index,len(store.deals)):
        deal=store.deals[index]
        if profile.condition=='A':workspace.wipe()
        start_digest=workspace.digest()
        global_index=index+game_index_offset
        rich=isinstance(profile,V6RichProfile)   # B'/A': subclasses only; A/B use the unchanged classes
        v6=(V6RichGame if rich else V6Game)(profile,workspace,past,model_seat=deal['seat'],index=global_index,series_games=store.revision['announced_horizon'])
        sessions=[]
        def factory(game,model,rules_path,journal,profile=None,v6=v6,**options):
            session=(V6RichTurnSession if isinstance(v6,V6RichGame) else V6TurnSession)(game,model,rules_path,journal,profile=profile,v6=v6,**options);sessions.append(session);return session
        model=model_factory(index)
        if getattr(model,'enabled',False):
            if not model_pin or getattr(model,'model',None)!=model_pin.get('runtime_id'):
                if hasattr(model,'close'):model.close()
                raise BudgetHold('explicit matching runtime model pin required for paid play')
            policy=getattr(model,'cache_policy',None)
            if policy is None or policy.provider_slug!=model_pin.get('provider'):
                if hasattr(model,'close'):model.close()
                raise BudgetHold('model route differs from frozen checkpoint')
        if getattr(model,'enabled',False):
            from .series_store import verify_transport
            try:verify_transport(model,model_pin)
            except BaseException:
                if hasattr(model,'close'):model.close()
                raise
        store.begin(index,workspace)
        models=(model,None) if deal['seat']==0 else (None,model)
        try:
            receipt=run(output/f'game-{index:03d}',models,shared_budget=wallet,profile=profile.game,wall_seconds=wall_seconds,session_class=factory,
                        seed=deal['seed'],size=deal.get('size',14),tribes=('Bardur','Bardur'),preset=deal.get('preset','Dryland'),opponent='crazy',
                        win_spec='capital_capture',rules=rules,python_backend=python_backend,difficulty=profile.difficulty,opponent_observer=v6.observe_opponent)
        except BaseException as exc:
            v6.history.flush();store.pause(index,workspace,v6.history.blocks,type(exc).__name__)
            if hasattr(model,'close'):model.close()
            raise
        outcome=outcome_of(receipt);update=None
        try:
            if receipt['reason']!='infrastructure_abort' and profile.post_game_update and sessions:update=sessions[0].post_game(outcome)
            else:v6.history.flush()
        except BaseException as exc:
            v6.history.flush();store.pause(index,workspace,v6.history.blocks,'post_game_'+type(exc).__name__)
            (output/f'game-{index:03d}'/'public_log.json').write_text(wire({'game':global_index,'outcome':outcome,'history':v6.history.blocks}))
            raise
        finally:
            if hasattr(model,'close'):model.close()
            # Include final updates and failures in per-game cost/token totals,
            # as well as in the shared wallet; never report only match cost.
            if sessions:
                receipt['post_game_accounting']=sessions[0].account.report()
                receipt['post_game_billing_attempts']=model.billing_snapshot()
                receipt['post_game_wallet']=wallet.report()
                (output/f'game-{index:03d}'/'game.json').write_text(json.dumps(receipt,indent=2))
        log={'game':global_index,'outcome':outcome,'history':v6.history.blocks}
        (output/f'game-{index:03d}'/'public_log.json').write_text(wire(log))
        if receipt['reason']=='infrastructure_abort':
            # Preserve the partial game and workspace, but never advance its
            # cursor or silently re-ask a model when resume is requested.
            store.pause(index,workspace,v6.history.blocks,receipt['reason'])
            break
        past.add(log)
        row={'game':global_index,'deal':deal,'outcome':outcome,'reason':receipt['reason'],'workspace_start_sha256':start_digest,
             'workspace_end_sha256':workspace.digest(),'python_calls':v6.python_calls,'workspace_refusals':v6.workspace_refusals,
             'history_blocks':len(v6.history.blocks),'post_game_update':None if update is None else bool(update.get('python'))}
        rows.append(row)
        store.complete(index,row,workspace,model)
        if profile.condition=='A':workspace.wipe()
        if on_game:on_game(row)
        if receipt['reason']=='infrastructure_abort':break
    if profile.condition=='A':workspace.wipe()
    summary={'condition':profile.condition,'difficulty':profile.difficulty,'games':rows}
    (output/'series.json').write_text(json.dumps(summary,indent=1))
    return summary


# ================================================================ B'/A' rich memory channel (the operator 2026-11-17 02:54 PT)
# A and B are untouched: V6Profile, V6Game and V6TurnSession (and every gate-fingerprinted node) are unchanged, so their
# pins, prompts and requests stay byte-identical. B'/A' use the subclasses below, selected only for a V6RichProfile:
# the per-turn submit_turn note holds up to 2,000 UTF-8 bytes (A/B: 50), and the workspace file notes.md is shown
# automatically in every request (first 2,048 B) so using memory costs no tool call. Everything else is as in B / A:
# B' persists the workspace (and so notes.md) across the series, A' wipes it after each game.
NOTE_BYTES_DEFAULT=50
AUTOSHOW_OVERHEAD=512   # fixed bytes for the autoshow block's JSON frame and fields, on top of autoshow_max_bytes
AUTOSHOW_NAME=re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}')

@dataclass(frozen=True)
class V6RichProfile(V6Profile):
    note_max_bytes:int=2000             # per-turn submit_turn note, within the game only (as the 50-byte note)
    autoshow_file:str|None='notes.md'   # workspace file shown in every request; None disables
    autoshow_max_bytes:int=2048         # bytes of that file shown (UTF-8 boundary, visible TRUNCATED marker)
    def __post_init__(self):
        super().__post_init__()
        if self.prompt!='consistent':raise ValueError("A'/B' use the consistent prompt only")
        if type(self.note_max_bytes)is not int or not NOTE_BYTES_DEFAULT<=self.note_max_bytes<=4096:raise ValueError('note bytes 50..4096')
        if self.autoshow_file is not None and (not isinstance(self.autoshow_file,str) or not AUTOSHOW_NAME.fullmatch(self.autoshow_file)):
            raise ValueError('autoshow file: one plain workspace file name')
        if type(self.autoshow_max_bytes)is not int or not 256<=self.autoshow_max_bytes<=8192:raise ValueError('autoshow bytes 256..8192')
        if self.note_max_bytes+self.autoshow_reserve()>self.active_body_bytes//4:raise ValueError('memory channel over a quarter of the active body')
    def autoshow_reserve(self)->int:
        return 0 if self.autoshow_file is None else self.autoshow_max_bytes+AUTOSHOW_OVERHEAD

RICH_KEYS=('note_max_bytes','autoshow_file','autoshow_max_bytes')
NAMED_CONDITIONS={"A":('A',False),"B":('B',False),"A'":('A',True),"B'":('B',True)}
CONDITION_DIRS={"A":'A',"B":'B',"A'":'Ap',"B'":'Bp'}   # path-safe names for series directories

def v6_profile(name:str,**kwargs)->V6Profile:
    """The profile of a named condition: A/B exactly as before; A'/B' with the rich memory channel."""
    if name not in NAMED_CONDITIONS:raise ValueError("condition A, B, A' or B'")
    condition,rich=NAMED_CONDITIONS[name]
    return (V6RichProfile if rich else V6Profile)(condition=condition,**kwargs)

def with_rich_channel(profile:V6Profile,**channel)->V6RichProfile:
    """B'/A' from an existing A/B profile (e.g. full_run.profile_for(row,'B',...)): every field kept, channel added.
    Lets the integration build B'/A' without editing the gate-bound controller source."""
    if isinstance(profile,V6RichProfile):raise ValueError('already a rich profile')
    return V6RichProfile(**{f.name:getattr(profile,f.name) for f in fields(V6Profile)},**channel)

def condition_name(profile:V6Profile)->str:
    return profile.condition+("'" if isinstance(profile,V6RichProfile) else '')

def utf8_prefix(text:str,limit:int)->str:
    """Longest prefix of text whose UTF-8 encoding fits limit bytes (never splits a character)."""
    return text.encode()[:limit].decode(errors='ignore')

class V6RichGame(V6Game):
    def autoshow(self)->str|None:
        """The wire text of the autoshow block (the first bytes of the workspace notes file), or None if disabled.

        Read from the referee's copy of the workspace, so it costs the model no tool call. Its rendered size never
        exceeds autoshow_reserve(), the fixed space budgeted in every request of A' and B'."""
        p=self.profile;name=p.autoshow_file
        if name is None:return None
        limit=p.autoshow_max_bytes;reserve=p.autoshow_reserve()
        path=self.workspace.root/name
        raw=path.read_bytes() if path.is_file() and not path.is_symlink() else None
        def make(text,total):
            body={'file':name,'exists':raw is not None,'file_bytes':total,'shown_bytes':len(text.encode()),'limit_bytes':limit}
            if raw is not None and len(text.encode())<total:
                body['marker']=f'TRUNCATED: only the first {len(text.encode())} of {total} bytes are shown; the rest is in the file (python)'
            body['text']=text
            return wire({'kind':'autoshow','body':body})
        if raw is None:return make('',0)
        text=utf8_prefix(raw.decode('utf-8',errors='replace'),limit)
        if len(make(text,len(raw)).encode())>reserve:   # many quotes/newlines/control characters encode longer: show less
            lo,hi=0,len(text)
            while lo<hi:
                mid=(lo+hi+1)//2
                if len(make(text[:mid],len(raw)).encode())<=reserve:lo=mid
                else:hi=mid-1
            text=text[:lo]
        out=make(text,len(raw))
        if len(out.encode())>reserve:raise RuntimeError('autoshow block over its reserve')
        return out

class V6RichTurnSession(V6TurnSession):
    """A'/B' session: the base V6 session with the larger note, its visible truncation marker and the autoshow block."""
    def __init__(self,*args,v6:V6RichGame,**kwargs):
        super().__init__(*args,v6=v6,**kwargs)
        limit=v6.profile.note_max_bytes
        self.budget=replace(self.budget,memory_bytes=limit)
        for tool in self.tool_schemas:
            if tool['function']['name']=='submit_turn':tool['function']['parameters']['properties']['notes']['maxLength']=limit

    def consistent_system_prompt(self)->str:
        cached=self.__dict__.get('_rich_system')
        if cached is not None:return cached
        text=super().consistent_system_prompt()
        if text.count(v6_prompt.NOTES_50)!=1:raise RuntimeError('base NOTES paragraph not found exactly once')
        text=self.__dict__['_rich_system']=text.replace(v6_prompt.NOTES_50,v6_prompt.notes_text(self.v6.profile))
        return text

    def window_context(self)->dict:
        context=super().window_context();cut=self.__dict__.get('_note_cut')
        if cut is not None and self.notes==cut[0]:   # visible marker while the stored note is a cut one
            context['notes_truncated']=f'TRUNCATED: your notes had {cut[1]} bytes; only the first {len(cut[0].encode())} were kept'
        return context

    def _tool(self,name,args):
        if name=='submit_turn' and isinstance(args,dict) and isinstance(args.get('notes'),str):
            raw=args['notes'].encode();limit=self.v6.profile.note_max_bytes
            self._note_cut=(utf8_prefix(args['notes'],limit),len(raw)) if len(raw)>limit else None
        return super()._tool(name,args)

    def active_body(self,messages:list,final:dict|None=None)->list[dict]:
        """The base body built inside (cap - fixed autoshow reserve), then the autoshow block after history_refs."""
        real=self.v6.profile;shown=self.v6.autoshow()
        if shown is None:return super().active_body(messages,final)
        self.v6.profile=replace(real,active_body_bytes=real.active_body_bytes-real.autoshow_reserve())
        try:out=super().active_body(messages,final)
        finally:self.v6.profile=real
        out.insert(1,{'type':'text','text':shown})
        size=sum(len(b['text'].encode()) for b in out)
        if size>real.active_body_bytes:raise RuntimeError(f'V6 active body over the common limit: {size}')
        self.journal.write({'type':'v6_autoshow','bytes':len(shown.encode()),'body_bytes':size})
        return out
