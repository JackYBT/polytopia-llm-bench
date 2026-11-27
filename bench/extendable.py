"""Append-only campaign schedule/model registry, reusing V6 series checkpoints."""
from __future__ import annotations

from dataclasses import asdict, replace
from pathlib import Path

from .budget import BudgetHold
from .series_store import ROOT, SIZES, atomic, code_pins, digest, encoded, extend_series, locked, model_pin_safe, normalize_deals, read


def _head(root: Path) -> tuple[dict, dict]:
    head = read(root/'campaign-head.json')
    revision = read(root/'campaign-revisions'/(head['revision']+'.json'))
    if digest(encoded(revision)) != head['revision']: raise BudgetHold('campaign revision changed')
    return head, revision


def _publish(root: Path, revision: dict) -> dict:
    sha = digest(encoded(revision))
    atomic(root/'campaign-revisions'/(sha+'.json'), revision, immutable=True)
    atomic(root/'campaign-head.json', {'revision': sha})
    return {'revision': sha, 'deals': len(revision['deals']), 'models': list(revision['models']), 'dispatch': False}


def create_campaign(root: Path, *, deals: list[dict], profile, models: dict[str, dict],
                    announced_horizon: int, reason: str, rules: Path = ROOT/'RULES-LOSSLESS-CANDIDATE.md') -> dict:
    root = Path(root); root.mkdir(parents=True, exist_ok=False); root.chmod(0o700)
    if profile.condition != 'A': raise ValueError('register condition A template; B changes memory condition only')
    deals = normalize_deals(deals)
    if type(announced_horizon) is not int or announced_horizon < len(deals): raise ValueError('horizon covers deals')
    if not models or not reason.strip(): raise ValueError('models and preregistration reason required')
    revision = {'version': 1, 'parent': None, 'deals': deals, 'profile': asdict(profile),
                'announced_horizon': announced_horizon, 'models': model_pin_safe(models), 'reason': reason,
                'allowed_sizes': sorted(SIZES),
                'protocol': {'source_sha256': code_pins(), 'rules_sha256': digest(rules.read_bytes())}}
    with locked(root): return _publish(root, revision)


def amend_campaign(root: Path, *, expected_revision: str, reason: str,
                   additions: list[dict] | None = None, models: dict[str, dict] | None = None,
                   announced_horizon: int | None = None, new_sizes: list[int] | None = None) -> dict:
    """No source/model/profile mutation, no deleted deals and no dispatch."""
    root = Path(root)
    with locked(root):
        head, old = _head(root)
        if head['revision'] != expected_revision: raise BudgetHold('stale campaign revision')
        if not reason.strip() or not (additions or models): raise ValueError('append-only change and reason required')
        models = model_pin_safe(models or {})
        if set(models).intersection(old['models']): raise ValueError('cannot replace an existing model/settings pin')
        sizes = set(old['allowed_sizes']) if new_sizes is None else set(new_sizes)
        if not set(old['allowed_sizes']) <= sizes: raise ValueError('cannot remove preregistered dimensions')
        deals = normalize_deals(old['deals']+(additions or []), sizes)
        horizon = old['announced_horizon'] if announced_horizon is None else announced_horizon
        if type(horizon) is not int or horizon < max(old['announced_horizon'], len(deals)):
            raise ValueError('horizon cannot shrink')
        new = {**old, 'parent': head['revision'], 'reason': reason, 'deals': deals,
               'announced_horizon': horizon, 'models': {**old['models'], **models}, 'allowed_sizes': sorted(sizes)}
        return _publish(root, new)


def run_registered_series(root: Path, model_id: str, condition: str, model_factory, *, profile,
                          wallet, rules: Path, python_backend, wall_seconds: float = 7200,
                          on_game=None, run_game_fn=None) -> dict:
    """Caller supplies an independently admitted transport; this adds no paid path."""
    from .v6 import CONDITION_DIRS, RICH_KEYS, condition_name, run_v6_series
    root = Path(root); head, revision = _head(root)
    if condition not in CONDITION_DIRS or model_id not in revision['models']:
        raise ValueError("registered model and A, B, A' or B' condition required")
    if condition_name(profile) != condition:
        raise ValueError('profile does not match the named condition')
    # A'/B' (the operator 2026-11-17 02:54): the registered A template plus the rich memory channel only; the channel's own
    # values are pinned in the lineage's series manifest (asdict of the profile).
    template = {k: v for k, v in asdict(replace(profile, condition='A')).items() if k not in RICH_KEYS}
    if template != revision['profile']:
        raise BudgetHold('profile differs from preregistered campaign')
    if revision['protocol'] != {'source_sha256': code_pins(), 'rules_sha256': digest(rules.read_bytes())}:
        raise BudgetHold('campaign source or full rules changed')
    lineage = root/'series'/digest(model_id.encode())/CONDITION_DIRS[condition]
    lineage.parent.mkdir(parents=True, exist_ok=True)
    resume = (lineage/'series-checkpoint.json').is_file()
    if resume:
        # Catch up registration only. extend_series takes a per-lineage lock;
        # an active game writer therefore refuses concurrent schedule mutation.
        state = read(lineage/'series-checkpoint.json')
        old = read(lineage/'revisions'/(state['revision']+'.json'))
        if revision['deals'][:len(old['deals'])] != old['deals']:
            raise BudgetHold('campaign would reorder a lineage prefix')
        if len(old['deals']) < len(revision['deals']):
            extend_series(lineage, revision['deals'][len(old['deals']):], expected_revision=state['revision'],
                          reason=revision['reason'], announced_horizon=revision['announced_horizon'], new_sizes=revision['allowed_sizes'])
    result = run_v6_series(lineage, model_factory, profile=profile, deals=revision['deals'], wallet=wallet,
        rules=rules, python_backend=python_backend, wall_seconds=wall_seconds, on_game=on_game,
        run_game_fn=run_game_fn, resume=resume, model_pin=revision['models'][model_id],
        announced_horizon=revision['announced_horizon'], allowed_sizes=set(revision['allowed_sizes']))
    return {**result, 'campaign_revision': head['revision'], 'model_id': model_id, 'lineage': str(lineage)}


def fixed_grid(seed_index: int = 0, both_seats: bool = False) -> list[dict]:
    """All24cells in fixed seat0; optional future opposite-seat suffix only."""
    sizes = (11, 14, 16, 18)
    types = ('Dryland', 'Lakes', 'Continents', 'Archipelago', 'Waterworld', 'Pangea')
    if type(seed_index) is not int or seed_index < 0: raise ValueError('seed index >=0')
    rows = []
    for i, size in enumerate(sizes):
        for j in range(6):
            preset = types[(i+j) % 6]
            seed = int(digest(f'polytopia-G-v1|{seed_index}|{size}|{preset}'.encode())[:15], 16)
            rows.append({'seed': seed, 'size': size, 'preset': preset, 'seat': 0})
    return rows + [{**r, 'seat': 1-r['seat']} for r in rows] if both_seats else rows
