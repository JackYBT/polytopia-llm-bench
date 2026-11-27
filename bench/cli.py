import argparse
import json
from .engine import new_game
from .referee import run_match
from .anchors import RandomBot, GreedyBot

def main() -> None:
    parser=argparse.ArgumentParser()
    parser.add_argument('command', choices=['new_game','legal_moves','apply','player_view','run_match'])
    parser.add_argument('--seed',type=int,default=0)
    args=parser.parse_args()
    game=new_game(args.seed)
    if args.command=='run_match':
        print(json.dumps(run_match(game,(RandomBot(0),GreedyBot())))); return
    # Stateful JSONL: initial view followed by {"apply":index}; no full state export.
    print(json.dumps(game.player_view()),flush=True)
    import sys
    for line in sys.stdin:
        request=json.loads(line)
        if 'apply' in request: game.apply(request['apply'])
        print(json.dumps(game.player_view()),flush=True)

if __name__=='__main__': main()
