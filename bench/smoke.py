"""One bounded smoke campaign, never a full-run launcher or credential reader.

The caller supplies the common-core game runner, numeric billing poll and owned
app cleanup. The same durable wallet covers every key, fees and compute. A route
404 is recorded without changing model ID; all other infrastructure failures stop.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Callable

from .budget import BudgetHold, SharedBudget
from .openrouter import ProviderHTTPError

MODELS = (
    'openai/gpt-6-astra', 'openai/gpt-6.1-sol', 'google/gemini-4-carbon',
    'x-ai/grok-4.7', 'deepseek/deepseek-v4-pro-0813', 'qwen/qwen3.8-max-prime',
    'moonshotai/kimi-k3.1-pro', 'mistralai/mistral-large-4-0', 'z-ai/glm-5.3',
    'deepseek/deepseek-v4.1-flash',
)
CAP = Decimal('15')
STOP = Decimal('12')
DISCLOSED_CLAUDE_DIFFERENCES = (
    'The Claude Code CLAUDE_PLAN subscription adds three irreducible CLI blocks: SDK identity, account reminder, and environment date/model/cwd.',
    'Tool definitions are alphabetical; MCP names have their transport prefix.',
    'Claude subscription reasoning is adaptive at effort low; an independent1536-token reasoning cap cannot be pinned.',
    'The account email is redacted from published transcripts; it is never published.',
)


def make_plan(rules: Path, *, seed: int, ordered_models: list[str], review_sha256: str,
              protocol_sha256: str, worker_image_id: str) -> dict:
    if len(ordered_models) != len(MODELS) or set(ordered_models) != set(MODELS):
        raise ValueError('smoke requires exactly the ten requested OpenRouter IDs')
    if type(seed) is not int or not 0 <= seed < 2**64:
        raise ValueError('one unsigned map seed required')
    if any(len(value) != 64 or any(c not in '0123456789abcdef' for c in value)
           for value in (review_sha256, protocol_sha256)):
        raise ValueError('frozen review and protocol hashes required')
    return {'mode': 'smoke-only', 'rules_sha256': hashlib.sha256(rules.read_bytes()).hexdigest(),
            'review_sha256': review_sha256, 'protocol_sha256': protocol_sha256,
            'worker_image_id': worker_image_id, 'models': list(ordered_models),
            'game': {'seed': seed, 'size': 14, 'preset': 'Dryland', 'tribes': ['Bardur', 'Bardur'],
                     'model_seat': 0, 'opponent': 'crazy', 'diplomacy': True,
                     'win_spec': 'capital_capture', 'round_cap': 100, 'requests_per_game': 106,
                     'reasoning_tokens': 1536, 'effort': 'low', 'completion_tokens': 3072},
            'mandatory_choices': 'one protected request per public choice outside ordinary bank; malformed/unresolved reply forfeits turn only; unanswered choices lapse without reward then normal EndTurn',
            'disclosed_claude_differences': list(DISCLOSED_CLAUDE_DIFFERENCES),
            'track1_games_per_model': 1, 'track2_games': 1,
            'track2_model_rule': 'first completed model in preregistered ascending quote order',
            'notebook_timing': 'adjacent_after_first_completed',
            'cap_usd': str(CAP), 'stop_at_usd': str(STOP), 'full_run_enabled': False}


def write_preregistration(path: Path, plan: dict) -> str:
    """Never overwrite a registered game set after seeing a result."""
    raw = json.dumps(plan, sort_keys=True, indent=2).encode() + b'\n'
    with path.open('xb') as stream:
        stream.write(raw)
    return hashlib.sha256(raw).hexdigest()


def require_ready(plan: dict, evidence: dict) -> None:
    if len(plan.get('models', [])) != len(MODELS) or set(plan['models']) != set(MODELS):
        raise BudgetHold('smoke roster changed')
    game = plan.get('game', {})
    expected = {'size': 14, 'preset': 'Dryland', 'tribes': ['Bardur', 'Bardur'],
                'model_seat': 0, 'opponent': 'crazy', 'diplomacy': True,
                'win_spec': 'capital_capture', 'round_cap': 100, 'requests_per_game': 106,
                'reasoning_tokens': 1536, 'effort': 'low', 'completion_tokens': 3072}
    if any(game.get(k) != value for k, value in expected.items()):
        raise BudgetHold('smoke game contract changed')
    for key in ('rules_sha256', 'protocol_sha256', 'review_sha256', 'worker_image_id'):
        if evidence.get(key) != plan[key]:
            raise BudgetHold('smoke qualification differs: ' + key)
    required = ('step1_opus_full_game_reviewed', 'step1_fable_full_game_reviewed',
                'step2_review_closed', 'real_image_isolation_passed',
                'secret_existence_preflight_passed', 'smoke_key_binding_approved')
    if any(evidence.get(key) is not True for key in required):
        raise BudgetHold('smoke prerequisites remain open')
    if plan.get('full_run_enabled') is not False or plan.get('mode') != 'smoke-only':
        raise BudgetHold('smoke cannot enable a full campaign')


def numeric_billing(value: dict) -> dict:
    """Never retain a whole key response, request headers or transport errors."""
    output = {'key_usage': [], 'modal_cost_usd': None, 'invoice_may_lag': True}
    fields = ('limit', 'limit_remaining', 'usage', 'is_free_tier')
    for row in value['key_usage']:
        item = {}
        for field in fields:
            number = row.get(field)
            if field == 'is_free_tier':
                if type(number) is not bool:
                    raise BudgetHold('invalid numeric billing receipt')
            else:
                if number is None or isinstance(number, bool):
                    raise BudgetHold('bounded key limit required')
                try:
                    parsed = Decimal(str(number))
                except Exception:
                    raise BudgetHold('invalid numeric billing receipt') from None
                if not parsed.is_finite() or parsed < 0:
                    raise BudgetHold('invalid numeric billing receipt')
                number = str(parsed)
            item[field] = number
        output['key_usage'].append(item)
    compute = Decimal(str(value['modal_cost_usd']))
    if not output['key_usage'] or not compute.is_finite() or compute < 0:
        raise BudgetHold('incomplete billing receipt')
    output['modal_cost_usd'] = str(compute)
    return output


def run_smoke(plan: dict, evidence: dict, wallet: SharedBudget, *,
              run_one: Callable, poll_billing: Callable, stop_owned_apps: Callable,
              save: Callable) -> dict:
    """Run no more than ten baseline games and one cheapest-available notebook game.

    run_one(job,wallet) must use the unified core and this exact wallet. Transport
    retries belong to that core's A2 bank, never to this campaign loop. Partial
    game receipts and request reservations remain durable if a callback fails.
    """
    require_ready(plan, evidence)
    report = wallet.report()
    if Decimal(report['cap_usd']) != CAP or Decimal(report['stop_at_usd']) != STOP:
        raise BudgetHold('smoke needs one persistent $15/$12 wallet across all keys')
    wallet.assert_recovered()
    result = {'plan': plan, 'games': [], 'billing': [], 'failure': None,
              'full_run_started': False, 'publication_authorized': False}
    completed = []

    def checkpoint() -> None:
        result['wallet'] = wallet.report()
        save(result)

    def attempt(model: str, notebook: bool) -> None:
        wallet.assert_recovered()
        current = wallet.report()
        if Decimal(current['charged_usd']) + Decimal(current['pending_usd']) >= STOP:
            raise BudgetHold('smoke stop threshold reached')
        job = {'model': model, 'notebook_enabled': notebook, **plan['game']}
        entry = {'model': model, 'track': 2 if notebook else 1, 'finished': False}
        result['games'].append(entry)
        checkpoint()  # Mark attempted before dispatch: no hidden game restart.
        try:
            unavailable=plan.get('unavailable_routes',{}).get(model)
            if unavailable:
                entry.update(skip=unavailable,api_attempted=False)
                return
            receipt = run_one(job, wallet)
            if receipt.get('model') != model:
                raise BudgetHold('smoke serving model substitution')
            entry['receipt'] = receipt
            entry['finished'] = receipt.get('rated') is True
            if not entry['finished']:
                raise BudgetHold('smoke game infrastructure abort')
            if not notebook:
                completed.append(model)
        except ProviderHTTPError as exc:
            if exc.status != 404 or exc.has_generation or not exc.pre_generation:
                raise
            # A 404 is a skip only after the transport proved no bill is pending.
            wallet.assert_recovered()
            entry['skip'] = 'requested route unavailable (404); no substitution'
        finally:
            result['billing'].append(numeric_billing(poll_billing(wallet)))
            checkpoint()

    try:
        result['billing'].append(numeric_billing(poll_billing(wallet)))
        notebook_played=False
        for model in plan['models']:
            attempt(model, False)
            # New preregistrations keep the cheapest completed model's games
            # together. Archived plans without this field retain their frozen
            # after-roster order; never silently rewrite an active game set.
            if completed and not notebook_played and plan.get('notebook_timing')=='adjacent_after_first_completed':
                attempt(completed[0],True)
                notebook_played=True
        if completed and not notebook_played:
            attempt(completed[0], True)
        elif not completed:
            raise BudgetHold('no available model for notebook smoke')
    except Exception as exc:
        result['failure'] = type(exc).__name__
        wallet.halt('smoke stopped: ' + type(exc).__name__)
    finally:
        # Never stop foreign apps. Caller must return a fresh owned-container
        # inventory, including referees and Python tool workers, after app stop.
        try:
            cleanup = stop_owned_apps()
            result['cleanup'] = cleanup
            if cleanup.get('containers_remaining') != 0:
                result['failure'] = 'cleanup_not_zero'
                wallet.halt('smoke cleanup needs operator attention')
        except Exception as exc:
            result['failure'] = 'cleanup_' + type(exc).__name__
            wallet.halt('smoke cleanup failed')
        checkpoint()
    return result
