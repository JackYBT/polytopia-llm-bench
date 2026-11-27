"""Trusted referee; bots receive JSON and return a current legal-list index."""
from collections.abc import Callable
from typing import Any
from .engine import Game

Bot = Callable[[dict[str, Any]], int]

def run_match(game: Game, bots: tuple[Bot, Bot], max_actions: int = 20000) -> dict[str, Any]:
    faults = []
    trace = []
    for _ in range(max_actions):
        result = game.result()
        if result['over'] or result['truncated']:
            break
        seat = result['seats'].index(result['current_player'])
        view = game.player_view()
        # Snapshot before calling bot: mutation of the message cannot change authority.
        legal_count = len(view['legal_moves'])
        try:
            action = bots[seat](view)
            if type(action) is not int or not 0 <= action < legal_count:
                raise ValueError('illegal move')
        except (ValueError, TimeoutError, RuntimeError, OSError) as exc:
            faults.append({'seat': seat, 'type': type(exc).__name__, 'detail': str(exc)[:400]})
            return {'winner_seat': 1-seat, 'points': [float(seat==1), float(seat==0)], 'reason': 'forfeit', 'faults': faults, 'actions': trace}
        # Engine errors are infrastructure errors; never charge these to a bot.
        game.apply(action)
        trace.append({'seat': seat, 'index': action, 'version': game.version})
    result = game.result()
    if result['winner'] is not None:
        winner = result['seats'].index(result['winner'])
        reason = 'engine_winner'
    elif result['truncated']:
        a, b = result['scores']
        winner = None if a==b else int(b>a)
        reason = 'turn_cap_score'
    else:
        winner, reason = None, 'action_cap_draw'
    return {'winner_seat': winner, 'points': [.5,.5] if winner is None else [float(winner==0),float(winner==1)],
            'reason': reason, 'scores':result['scores'], 'faults':faults, 'actions':trace}

def paired_deals(seed: int, size: int, tribes: tuple[str, str]) -> list[dict[str, Any]]:
    # Four games: both bot seats for each tribe/position assignment. Same seed,
    # reversed tribe assignment re-generates the board; not claimed geometrically identical.
    return [{'deal':f'{seed}:{size}', 'seed':seed,'size':size,'tribes': ts,'reverse_bots': rev}
            for ts in (tribes, tribes[::-1]) for rev in (False, True)]


def direct_deals(seed: int, size: int, tribes: tuple[str,str]) -> list[dict[str,Any]]:
    """V2.1: identical seed/config/map, entrants swap seats and thus tribes."""
    return [{'deal':f'{seed}:{size}','seed':seed,'size':size,'tribes':tribes,'reverse_bots':False},
            {'deal':f'{seed}:{size}','seed':seed,'size':size,'tribes':tribes,'reverse_bots':True}]
