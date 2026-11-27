"""Tools operate on one public observation; no authoritative Game is accepted here."""
import copy
import json
from pathlib import Path
from typing import Any
import bench_engine

LIMIT_ACTIONS=64

class ViewTools:
    def __init__(self, observation: dict[str, Any], rules: Path, *, rules_text: str | None = None):
        self.observation=copy.deepcopy(observation)
        self.rules=rules
        self.rules_text=rules_text

    def legal_moves(self) -> list[dict[str, Any]]:
        return json.loads(bench_engine.ViewGame(json.dumps(self.observation)).legal_moves())

    def inspect(self, tile: int | None = None, unit: int | None = None, city: int | None = None) -> dict[str, Any]:
        if sum(x is not None for x in (tile,unit,city))!=1:
            raise ValueError('supply exactly one tile, unit or city id')
        if tile is not None or city is not None:
            index=tile if tile is not None else city
            if type(index) is not int or not 0<=index<len(self.observation['tiles']):
                raise ValueError('tile index out of range')
            value=self.observation['tiles'][index]
            if city is not None:return {'tile':index,'improvement':value['improvement']}
            return copy.deepcopy(value)
        for value in self.observation['tiles']:
            if value['unit'] and value['unit']['id']==unit:return copy.deepcopy(value['unit'])
        return {'unknown':True}

    def rules_lookup(self, topic: str) -> dict[str, Any]:
        if not isinstance(topic,str) or not 1<=len(topic)<=120:raise ValueError('topic length1..120')
        lines=(self.rules.read_text() if self.rules_text is None else self.rules_text).splitlines();matches=[]
        for i,line in enumerate(lines):
            if topic.casefold() in line.casefold():
                matches.append({'line':i+1,'text':'\n'.join(lines[max(0,i-2):min(len(lines),i+5)])})
                if len(matches)==8:break
        return {'matches':matches,'limit':8}

    def simulate(self, actions: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(actions,list) or len(actions)>LIMIT_ACTIONS:raise ValueError('at most64 actions')
        game=bench_engine.ViewGame(json.dumps(self.observation))
        accepted=[]
        for step,action in enumerate(actions):
            legal=json.loads(game.legal_moves())
            if action not in legal:
                return {'accepted':accepted,'error':f'action {step} not legal in public copy','observation':json.loads(game.player_view())}
            game.apply(legal.index(action));accepted.append(action)
        return {'accepted':accepted,'observation':json.loads(game.player_view()),'legal_moves':json.loads(game.legal_moves())}

def render(observation: dict[str,Any], legal: list[dict[str,Any]]) -> str:
    g=observation['global'];width=g['width'];rows=[]
    for y in range(g['height']):
        rows.append(' '.join('?' if not t['explored'] else str(t['terrain']) for t in observation['tiles'][y*width:(y+1)*width]))
    # Complete public details are retained; no lossy symbol hides unit/city state.
    visible=[dict(index=i,**t) for i,t in enumerate(observation['tiles']) if t['explored']]
    return '\n'.join([f"TURN {g['turn']} PLAYER {observation['viewer']} BOARD {width}x{g['height']}",
        'Terrain IDs; ? = unknown',*rows,'SELF '+json.dumps(observation['me'],sort_keys=True),
        'PLAYERS '+json.dumps(observation['players'],sort_keys=True),'VISIBLE TILES '+json.dumps(visible,sort_keys=True),
        'LEGAL ACTIONS '+json.dumps([{'index':i,'action':a} for i,a in enumerate(legal)],sort_keys=True)])
