"""Typed fingerprints for carried scientific gates. No services or credentials."""
from __future__ import annotations
import ast
import json
from pathlib import Path
import tempfile

from .budget import BudgetHold
from .series_store import digest,encoded
ROOT=Path(__file__).resolve().parents[1]
CONTROL_FILES=('bench/engine.py','bench/view_tools.py','bench/game_runner.py')
CONTROL_NODES={
 'bench/direct.py':('TurnSession.public','TurnSession.view_tools','TurnSession.submit','TurnSession._tool'),
 'bench/batched.py':('BatchedTurnSession.packet','BatchedTurnSession.request_budget_state','BatchedTurnSession.turn_messages'),
 'bench/v6.py':('PublicHistory','Workspace','PastGames','V6Game','V6TurnSession.submit','V6TurnSession.turn_messages','V6TurnSession.active_body','V6TurnSession._tool'),
 'bench/v6_prompt.py':('mechanics_of','enum_maps','name_board','protocol_head','game_facts')}

def node(tree:ast.AST,path:str)->ast.AST:
    current=tree
    for name in path.split('.'):
        current=next(n for n in current.body if isinstance(n,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef))and n.name==name)
    return current

def ast_sha(value:ast.AST)->str:return digest(ast.dump(value,include_attributes=False).encode())

def control_fingerprints(root:Path=ROOT)->dict:
    result={p:digest((root/p).read_bytes())for p in CONTROL_FILES}
    for filename,names in CONTROL_NODES.items():
        tree=ast.parse((root/filename).read_text())
        for name in names:result[filename+':'+name]=ast_sha(node(tree,name))
    return result

def e01_fingerprints(text:str|None=None)->dict:
    function=node(ast.parse(text or(ROOT/'bench/series_store.py').read_text()),'transport_pin')
    loop=next(n for n in function.body if isinstance(n,ast.For)and isinstance(n.target,ast.Name)and n.target.id=='name')
    if not {'_send','_private_http','_native_http'}<=set(ast.literal_eval(loop.iter)):
        raise BudgetHold('E01 required instance-shadow method set missing')
    shadow=next(n for n in loop.body if isinstance(n,ast.If)and 'vars(model)'in ast.unparse(n.test))
    proxy=next(n for n in function.body if isinstance(n,ast.If)and ast.unparse(n.test)=="hasattr(model, 'proxy_env')")
    remote=next(n for n in function.body if isinstance(n,ast.If)and ast.unparse(n.test)=='remote is not None')
    return {'instance_shadow_refusal':ast_sha(shadow),'actual_proxy_route':ast_sha(proxy),'actual_remote_definition':ast_sha(remote)}

def profile_binding()->dict:
    from .full_run import profile_for
    from .direct import TurnBudget
    p=profile_for({'id':'control'},'A','normal')
    return {'round_cap':p.game.round_cap,'ordinary_game_request_bank':p.game.requests_per_game,
            'ordinary_requests_per_turn':p.game.calls,'max_actions_per_list':TurnBudget().actions,
            'reply_ceiling':p.game.completion_tokens,'effort':p.game.effort,
            'reasoning_nominal':p.game.reasoning_tokens,'active_body_bytes':p.active_body_bytes,
            'cache_shared_rulebook':p.cache_shared_rulebook}

def opening_fingerprint()->dict:
    """The actual common head/observation/menu, including disabled cache-layout branch."""
    from .batched import BatchProfile
    from .direct import Journal
    from .engine import new_crazy_game
    from .v6 import V6Profile,V6Game,V6TurnSession,Workspace,PastGames
    with tempfile.TemporaryDirectory(prefix='bench-gate-probe-')as tmp:
        root=Path(tmp);p=V6Profile(condition='A',difficulty='normal',prompt='consistent',game=BatchProfile(round_cap=100,requests_per_game=300,completion_tokens=65536,reasoning_tokens=4096,effort='medium',seconds=900))
        game=new_crazy_game(seed=5,size=14,difficulty='normal')
        v=V6Game(p,Workspace(root/'workspace',limit_bytes=p.workspace_bytes,limit_entries=p.workspace_entries),PastGames(None),model_seat=0,index=0,series_games=1)
        s=V6TurnSession(game,lambda *a:None,ROOT/'RULES-LOSSLESS-CANDIDATE.md',Journal(root/'journal.jsonl'),profile=p.game,v6=v)
        return {'system':digest(s.system_prompt().encode()),'schemas':digest(encoded(s.tool_schemas)),'packet':digest(encoded(s.packet()))}

def candidate_binding()->dict:
    return {'engine_sha256':digest((ROOT/'bench_engine.so').read_bytes()),
            'rules_sha256':digest((ROOT/'RULES-LOSSLESS-CANDIDATE.md').read_bytes()),'profile':profile_binding()}

def validate_global_gate(plan:dict,name:str,data:dict)->None:
    expected=candidate_binding()
    if data.get('gate_kind')!=name or data.get('binding')!=expected:
        raise BudgetHold('required gate engine/rules/profile binding differs: '+name)
    refs=data.get('references')
    if not isinstance(refs,list)or not refs:raise BudgetHold('required gate references missing: '+name)
    for ref in refs:
        path=Path(ref['path'])
        if not ref.get('sha256')or not path.is_file()or digest(path.read_bytes())!=ref['sha256']:
            raise BudgetHold('required gate referenced evidence changed: '+name)
    if name=='controls':
        if data.get('qualification_source_commit')!='63f24e3' or data.get('implementation_fingerprints')!=control_fingerprints()or data.get('opening_fingerprint')!=opening_fingerprint():
            raise BudgetHold('carried control implementation/prompt changed')
    elif name=='E01':
        if data.get('qualification_source_commit')!='d97b8ad' or data.get('implementation_fingerprints')!=e01_fingerprints():
            raise BudgetHold('carried E01 relevant implementation changed')
    elif name=='controller_rehearsal':
        required={'actual_controller':True,'durable_game_commits':816,'lineages':34,'models':17,'resume_replayed_games':0}
        if any(data.get(k)!=v for k,v in required.items()):raise BudgetHold('full controller rehearsal nonqualifying')
        if data.get('controller_source_sha256')!=digest((ROOT/'bench/full_run.py').read_bytes())or data.get('rehearsal_source_sha256')!=digest((ROOT/'tools/full_rehearse.py').read_bytes()):
            raise BudgetHold('full rehearsal controller/source changed')
        if len(data.get('real_engine_one_turn_A_B',[]))!=2:raise BudgetHold('full rehearsal real engine pair missing')
        referenced={str(Path(r['path']).resolve()) for r in refs}
        for value in data['real_engine_one_turn_A_B']:
            directory=Path(value);directory=directory if directory.is_absolute()else ROOT/directory
            if str((directory/'game.json').resolve())not in referenced:
                raise BudgetHold('rehearsal engine-game evidence not hash-bound')
