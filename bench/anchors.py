"""Host-only opponents. Greedy policy is never in the authoring context."""
import random
from typing import Any

class RandomBot:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)

    def __call__(self, view: dict[str, Any]) -> int:
        return self.rng.randrange(len(view['legal_moves']))

class GreedyBot:
    def __call__(self, view: dict[str, Any]) -> int:
        weights = {'Capture':100, 'CityReward':95, 'Attack':80, 'Build':60,
                   'Research':50, 'Train':40, 'Move':20, 'EndTurn':-100}
        return max(range(len(view['legal_moves'])), key=lambda i: weights.get(next(iter(view['legal_moves'][i])), 0))
