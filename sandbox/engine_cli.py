"""Practice-only engine CLI. Tournament state is in a separate host process."""
import argparse
import json
import sys
from bench_engine import LocalGame
p=argparse.ArgumentParser()
p.add_argument('command',choices=['new_game','legal_moves','apply','player_view','run_match'])
p.add_argument('--seed',type=int,default=0)
a=p.parse_args()
g=LocalGame(json.dumps({'tribes':['Bardur','Imperius'],'seed':a.seed,'size':11,'handicap':[1,1],'max_turns':50}))
def view():
    return {'observation':json.loads(g.player_view()),'legal_moves':json.loads(g.legal_moves())}
if a.command=='run_match':
    import random
    while not (json.loads(g.result())['over'] or json.loads(g.result())['truncated']):
        g.apply(random.randrange(len(json.loads(g.legal_moves()))))
    print(g.result())
else:
    print(json.dumps(view()),flush=True)
    for line in sys.stdin:
        request=json.loads(line)
        if 'apply' in request: g.apply(request['apply'])
        print(json.dumps(view()),flush=True)
