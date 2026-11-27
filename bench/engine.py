"""Only per-player observations cross the match boundary."""
import json
import copy
from typing import Any
try:
    import bench_engine
except ImportError as exc:  # the engine is not distributed with this repository
    raise ImportError('bench_engine is not included in this release; the harness needs an external engine build') from exc

DIPLOMATIC={'PeaceTreaty','BreakPeace','EstablishEmbassy','DestroyEmbassy'}
def public_command(action:dict)->dict:
    """Opaque public diplomacy targets; never reveal a fogged capital location."""
    value=json.loads(json.dumps(action))
    for name in DIPLOMATIC.intersection(value):
        if 'coordinates'in value[name]:value[name]['coordinates']={'x':-1,'y':-1}
    return value

def resolve_public_action(legal:list,action:dict)->int|None:
    return next((i for i,c in enumerate(legal)if public_command(c)==action),None)

class Game:
    def __init__(self, config: dict[str, Any]):
        self.config = copy.deepcopy(config)  # Trusted manifest only, never a player-view field.
        self._game = bench_engine.LocalGame(json.dumps(config))
        self.version = 0

    def legal_moves(self) -> list[dict[str, Any]]:
        return json.loads(self._game.legal_moves())

    def player_view(self) -> dict[str, Any]:
        return {'observation': json.loads(self._game.player_view()),
                'legal_moves': self.legal_moves(), 'version': self.version}

    def apply(self, index: int) -> None:
        if type(index) is not int or not 0 <= index < len(self.legal_moves()):
            raise ValueError('illegal move index')
        self._game.apply(index)
        self.version += 1

    def result(self) -> dict[str, Any]:
        return json.loads(self._game.result())

    def forfeit_turn(self) -> dict[str, Any]:
        receipt=json.loads(self._game.forfeit_turn())
        self.version+=1
        return receipt

def new_game(seed: int = 0, size: int = 11, tribes: tuple[str, str] = ('Bardur', 'Imperius'), max_turns: int = 50) -> Game:
    if size not in (11,14,16,18,20,30):raise ValueError('official board sizes only')
    return Game({'seed': seed, 'size': size, 'tribes': tribes, 'mode': 'Domination',
                 'preset': 'Dryland', 'handicap': [1, 1], 'max_turns': max_turns})

# Handicaps change capital income AND GetStupidity=max(0,2-handicap):
# Easy noise x2, Normal x1, Hard/Crazy none. The serialized label is inert.
# Human model seats remain at handicap1. Strength ordering is unqualified.
AI_DIFFICULTIES = {'Easy': (0, 0), 'Normal': (1, 1), 'Hard': (2, 2), 'Crazy': (3, 4)}
DIFFICULTY = {name.lower(): (handicap, level) for name, (level, handicap) in AI_DIFFICULTIES.items()}

def new_ai_game(seed:int=0,size:int=14,tribes:tuple[str,str]=('Bardur','Bardur'),preset:str='Dryland',model_seat:int=0,max_turns:int=99,difficulty:str='Crazy')->Game:
    """Pinned engine AI: config.rs defines difficulty and per-seat handicap.

    Easy0/Normal1/Hard2/Crazy4 affect income and AI stupidity; setting only
    GameSettings.Difficulty would leave playing strength unchanged.
    """
    if size not in (11,14,16,18,20,30)or model_seat not in (0,1):raise ValueError('official size and model seat required')
    if difficulty not in AI_DIFFICULTIES:raise ValueError('unknown built-in AI difficulty')
    level, handicap = AI_DIFFICULTIES[difficulty]
    # The AI branches on rules_game_mode as well as the capital flag. Might
    # aligns its objective with the capital-only benchmark; setting only the
    # flag on Domination is insufficient (assumption audit, Nov12).
    return Game({'seed':seed,'size':size,'tribes':tribes,'preset':preset,'mode':'Might',
        'handicap':[1,handicap]if model_seat==0 else[handicap,1],'bot_difficulty':level,
        'rules':{'win_by_capital':True,'win_by_extermination':False},'max_turns':max_turns})

def new_crazy_game(seed:int=0,size:int=14,tribes:tuple[str,str]=('Bardur','Bardur'),preset:str='Dryland',model_seat:int=0,max_turns:int=99,difficulty:str='crazy')->Game:
    if difficulty not in DIFFICULTY:raise ValueError('difficulty: easy, normal, hard or crazy')
    return new_ai_game(seed,size,tribes,preset,model_seat,max_turns,difficulty=difficulty.capitalize())
