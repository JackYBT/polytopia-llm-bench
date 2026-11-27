"""Neutral direct play: common byte/call budgets, public tools, explicit failures."""
from dataclasses import dataclass, asdict
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import time
from typing import Any, Callable
from .engine import Game
from .view_tools import ViewTools, render
from .python_tool import run_python
from .errors import InfrastructureAbort, ModelForfeit

@dataclass(frozen=True)
class TurnBudget:
    # Infrastructure watchdog only; speed is not a play budget.
    seconds: float = 1800
    calls: int = 8
    tools: int = 12
    proxy_bytes: int = 8_000_000
    output_per_call: int = 16384
    rejections: int = 3
    actions: int = 64
    memory_bytes: int = 2048
    ceiling_retries: int = 1

@dataclass
class Accounting:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    reasoning_unknown_calls: int = 0
    cached_tokens: int = 0
    failed_calls: int = 0
    unknown_cost_requests: int = 0
    unreserved_failed_requests: int = 0
    cost: Decimal = Decimal('0')
    pending_cost: Decimal = Decimal('0')

    def add(self, response: dict) -> None:
        usage = response['usage']
        for key in ('prompt_tokens', 'completion_tokens'):
            if type(usage.get(key)) is not int or usage[key] < 0:
                raise InfrastructureAbort('missing or invalid usage')
        reasoning = (usage.get('completion_tokens_details') or {}).get('reasoning_tokens')
        if reasoning is not None and (type(reasoning) is not int or not 0 <= reasoning <= usage['completion_tokens']):
            raise InfrastructureAbort('reasoning must be inside completion tokens')
        cost = Decimal(str(usage['cost']))
        if not cost.is_finite() or cost < 0:
            raise InfrastructureAbort('invalid response cost')
        self.calls += 1
        self.prompt_tokens += usage['prompt_tokens']
        self.completion_tokens += usage['completion_tokens']
        self.reasoning_tokens += reasoning or 0
        self.reasoning_unknown_calls += reasoning is None and usage['completion_tokens'] > 0
        self.cached_tokens += (usage.get('prompt_tokens_details') or {}).get('cached_tokens', 0)
        self.cost += cost

    def sync(self, model: Callable) -> None:
        if not hasattr(model, 'billing_snapshot'):
            return
        records = [*getattr(model, 'infrastructure_replay_billing', []), *model.billing_snapshot()]
        self.calls = len(records)
        self.failed_calls = sum(r['state'] != 'success' for r in records)
        self.cost = sum((Decimal(r['charged_usd']) for r in records if r['charged_usd'] is not None), Decimal(0))
        self.pending_cost = sum((Decimal(r['reservation_usd']) for r in records if r['charged_usd'] is None), Decimal(0))
        self.unknown_cost_requests = sum(r['charged_usd'] is None for r in records)
        self.prompt_tokens = sum(r.get('usage', {}).get('prompt_tokens', 0) for r in records)
        self.completion_tokens = sum(r.get('usage', {}).get('completion_tokens', 0) for r in records)
        splits=[((r.get('usage', {}).get('completion_tokens_details') or {}).get('reasoning_tokens'),
                 r.get('usage', {}).get('completion_tokens',0))for r in records]
        self.reasoning_tokens = sum(value or 0 for value,_ in splits)
        self.reasoning_unknown_calls = sum(value is None and total>0 for value,total in splits)
        self.cached_tokens = sum((r.get('usage', {}).get('prompt_tokens_details') or {}).get('cached_tokens', 0) for r in records)

    def report(self) -> dict:
        return {**asdict(self), 'reasoning_tokens':None if self.reasoning_unknown_calls else self.reasoning_tokens,
                'reported_reasoning_tokens':self.reasoning_tokens,'reasoning_split_status':'unreported_for_some_calls'if self.reasoning_unknown_calls else'reported',
                'cost': str(self.cost), 'pending_cost': str(self.pending_cost),
                'cost_upper_bound': None if self.unreserved_failed_requests else str(self.cost + self.pending_cost),
                'cost_status': 'pending_reconciliation' if self.unknown_cost_requests else 'exact',
                'total_tokens': self.prompt_tokens + self.completion_tokens}

def schema(name:str,description:str,properties:dict,required:list[str])->dict:
    return {'type':'function','function':{'name':name,'description':description,'parameters':
        {'type':'object','properties':properties,'required':required,'additionalProperties':False}}}

TOOLS=[schema('rules_lookup','Look up the supplied rulebook.',{'topic':{'type':'string'}},['topic']),
       schema('legal_moves','Current legal actions computed from the public observation.',{},[]),
       schema('inspect','Inspect a public tile, own unit id or city tile index.',{k:{'type':'integer'} for k in ('tile','unit','city')},[]),
       schema('simulate','Own actions in a reconstructed public view. No opponent turns; unknowns stay unknown.',{'actions':{'type':'array','items':{'type':'object'}}},['actions']),
       schema('python','Run Python in a fresh isolated no-network process. Globals: observation is the RAW public dict with keys viewer, viewer_seat, global, me, players, tiles; it is NOT a rendered state/full/window/column packet. For example observation["me"]["currency"] and observation["tiles"][tile_index]. game is bench_engine.ViewGame on that same public copy. game.legal_moves() and game.player_view() return JSON STRINGS: use moves=json.loads(game.legal_moves()) and view=json.loads(game.player_view()). game.apply(index) applies one index from its current legal list; no opponent/end-turn or hidden exploration simulation. json and bench_engine are preimported; read-only engine source is available. Example: print(observation["me"]["currency"], len(json.loads(game.legal_moves()))).',{'code':{'type':'string'}},['code']),
       schema('submit_turn','Submit command objects in order. Each refused action is skipped; later commands still run. Per-action status distinguishes a public-menu refusal from a generic hidden-state blockage. A refusal or pending choice leaves the turn open unless you explicitly EndTurn. After a fully successful list, end turn. Optional notes replace your bounded memory.',{'actions':{'type':'array','items':{'type':'object'},'description':'A JSON array of command objects. Never a quoted string containing JSON.'},'notes':{'type':'string'}},['actions'])]

INTRO='''Play Polytopia directly. You are the player, not a bot author. Use the same supplied rulebook and tools each turn. No training or external data. Legal moves, simulation and Python use ONLY your public view; a public move may be blocked in truth. Rejections give generic client-style feedback. Simulation assumes canonical defaults for missing private facts, never simulates opponent replies and never reveals unknown tiles. Choose command objects, not stale indices. Submit a list for this turn; end-turn is appended. A valid prefix may commit before a rejection; inspect the refreshed view. Write your own notes in submit_turn; only these bounded notes persist to your next turn. Full transcripts are retained outside your context. Own unit IDs are stable public aliases. Diplomacy actions are disabled in this benchmark variant. Reasoning effort starts high; one length/empty retry uses low within the same call and 16384-token output cap, including reasoning. Native usage is billing only; turn admission uses common UTF-8 bytes.\n'''

class Journal:
    def __init__(self,path:Path):
        self.path=path;path.parent.mkdir(parents=True,exist_ok=True);self.chain='0'*64
        if path.exists():raise ValueError('transcript already exists')
    def write(self,event:dict)->None:
        native=getattr(self, 'native_effort', None)
        if native is not None and 'effort' in event:
            event={**event, 'nominal_profile_effort':event['effort'], 'effort':native}
        raw=json.dumps(event,sort_keys=True,ensure_ascii=False)
        self.chain=hashlib.sha256((self.chain+raw).encode()).hexdigest()
        with self.path.open('a') as f:f.write(json.dumps({'event':event,'chain':self.chain},ensure_ascii=False)+'\n')

class TurnSession:
    def __init__(self, game: Game, model: Callable, rules: Path, journal: Journal,
                 budget: TurnBudget = TurnBudget(), python_backend=run_python):
        self.game, self.model, self.rules, self.journal, self.budget = game, model, rules, journal, budget
        self.python_backend = python_backend
        if getattr(model, 'native_effort', None) is not None:
            self.journal.native_effort = model.native_effort
        self.tool_schemas = TOOLS
        self.notes = ''
        self.account = Accounting()
        self.stats = {'tools': 0, 'rejections': 0, 'turns': 0, 'actions': 0,
                      'budget_exhaustions': 0, 'infrastructure_timeouts': 0, 'ceiling_retries': 0, 'request_latency_seconds': []}

    def public(self) -> dict:
        return json.loads(self.game._game.player_view())

    def _now(self) -> float:
        """Session budget clock excludes proven infrastructure pauses, never the real game watchdog."""
        import math
        paused=float(getattr(self.model,'infrastructure_pause_total',0))
        if not math.isfinite(paused) or paused<0:raise InfrastructureAbort('invalid infrastructure pause clock')
        return time.monotonic()-paused

    def view_tools(self) -> ViewTools:
        return ViewTools(self.public(), self.rules)

    def submit(self, actions: list, notes: str | None = None) -> dict:
        if not isinstance(actions, list) or len(actions) > self.budget.actions:
            raise ValueError('action list limit')
        if notes is not None and (not isinstance(notes, str) or len(notes.encode()) > self.budget.memory_bytes):
            raise ValueError('notes exceed memory cap')
        player = self.public()['viewer']
        accepted = []
        results = []
        for position, action in enumerate(actions):
            if self.public()['viewer'] != player:
                break
            if action not in self.view_tools().legal_moves():
                # This distinction uses only the observation already available
                # to the player, never a true-state validation reason.
                pending = self.public()['me'].get('pending_trigger') is not None
                results.append({'index': position, 'status': 'publicly_unavailable',
                                'feedback': 'resolve pending choice' if pending else 'action unavailable',
                                'public_reason': 'pending_choice' if pending else 'not_in_current_public_menu'})
                continue
            legal = self.game.legal_moves()
            from .engine import resolve_public_action
            index=resolve_public_action(legal,action)
            if index is None:
                results.append({'index': position, 'status': 'blocked',
                                'feedback': 'move blocked' if 'Move' in action else 'action unavailable'})
                continue
            try:
                self.game.apply(index)
            except ValueError:
                results.append({'index': position, 'status': 'blocked', 'feedback': 'action unavailable'})
                continue
            except RuntimeError as exc:
                raise InfrastructureAbort('referee engine failure') from exc
            accepted.append(action)
            results.append({'index': position, 'status': 'accepted'})
            self.stats['actions'] += 1
            if self.game.result()['over']:
                break
        result = self.game.result()
        for position in range(len(results), len(actions)):
            results.append({'index': position, 'status': 'not_executed',
                            'feedback': 'game ended' if result['over'] else 'turn ended'})
        refused = [row for row in results if row['status'] in ('publicly_unavailable', 'blocked')]
        if result['current_player'] == player and not result['over'] and refused:
            pending = self.public()['me'].get('pending_trigger') is not None
            return {'accepted': accepted, 'results': results,
                    'rejected': 'resolve pending choice' if pending else
                                ('action unavailable' if refused[0]['feedback'] == 'resolve pending choice' else refused[0]['feedback']),
                    'turn_continues': True}
        if result['current_player'] == player and not result['over']:
            legal = self.game.legal_moves()
            end = next((i for i, command in enumerate(legal) if 'EndTurn' in command), None)
            if end is None:
                return {'accepted': accepted, 'results': results, 'rejected': 'resolve pending choice', 'turn_continues': True}
            try:
                self.game.apply(end)
            except RuntimeError as exc:
                raise InfrastructureAbort('referee end-turn failure') from exc
            self.stats['actions'] += 1
        if notes is not None:
            self.notes = notes
        return {'accepted': accepted, 'results': results, 'turn_continues': False}

    def _fallback(self, reason: str) -> None:
        result = self.submit([])
        self.journal.write({'type': 'fallback', 'reason': reason, 'result': result})
        if result.get('turn_continues'):
            raise ModelForfeit('budget exhausted with mandatory choice')

    def _tool(self, name: str, args: dict) -> dict:
        tools = self.view_tools()
        if name == 'legal_moves': return {'actions': tools.legal_moves()}
        if name == 'rules_lookup': return tools.rules_lookup(**args)
        if name == 'inspect': return tools.inspect(**args)
        if name == 'simulate': return tools.simulate(**args)
        if name == 'python': return self.python_backend(self.public(), args['code'])
        if name == 'submit_turn': return self.submit(**args)
        raise ValueError('unknown tool')

    def _request(self, messages: list, effort: str, seconds: float) -> dict:
        # Native usage is billed and reported, never used for turn admission.
        setattr(self.model, 'reasoning_effort', effort)
        if getattr(self.model,'subscription_transport',False):
            self.model.on_subscription_event=lambda event:self.journal.write({'type':'subscription_status',**event})
        self.model.on_lane_setup=lambda event:self.journal.write({'type':'lane_setup_time',**event})
        setup_before=float(getattr(self.model,'lane_setup_seconds',0))
        request_start=time.perf_counter()
        try:
            response = self.model(messages, self.tool_schemas, self.budget.output_per_call, seconds)
            self.account.add(response)
            return response
        except (TimeoutError, RuntimeError, OSError) as exc:
            if not hasattr(self.model, 'billing_snapshot'):
                self.account.calls += 1
                self.account.failed_calls += 1
                self.account.unknown_cost_requests += 1
                self.account.unreserved_failed_requests += 1
            raise exc
        finally:
            elapsed=time.perf_counter()-request_start
            self.stats['request_latency_seconds'].append(elapsed)
            self.journal.write({'type':'request_timing','elapsed_seconds':elapsed,'effort':effort,
                'lane_setup_seconds':float(getattr(self.model,'lane_setup_seconds',0))-setup_before,
                'active_elapsed_seconds':max(0,elapsed-(float(getattr(self.model,'lane_setup_seconds',0))-setup_before))})
            self.account.sync(self.model)
            if hasattr(self.model, 'billing_snapshot'):
                self.journal.write({'type':'billing_ledger','attempts':self.model.billing_snapshot()})

    def play_turn(self) -> dict:
        start = self._now()
        calls = tools_used = rejects = proxy_used = retries = 0
        effort = 'high'
        messages = [{'role': 'system', 'content': INTRO + self.rules.read_text()},
                    {'role': 'user', 'content': 'YOUR NOTES: ' + self.notes + '\n' + render(self.public(), self.view_tools().legal_moves())}]
        self.journal.write({'type': 'turn_start', 'player': self.public()['viewer'],
                            'budget': asdict(self.budget), 'messages': messages})
        completed = False
        infrastructure = None
        while calls < self.budget.calls and tools_used < self.budget.tools:
            size = len(json.dumps([messages, TOOLS], ensure_ascii=False, sort_keys=True).encode())
            if proxy_used + size > self.budget.proxy_bytes:
                break
            remaining = self.budget.seconds - (self._now() - start)
            if remaining <= 0:
                infrastructure = 'infrastructure_watchdog'
                break
            calls += 1
            try:
                reply = self._request(messages, effort, remaining)
            except (TimeoutError, RuntimeError, OSError, ValueError) as exc:
                infrastructure = 'provider_timeout' if isinstance(exc, TimeoutError) else 'provider_failure'
                self.journal.write({'type': infrastructure, 'detail': type(exc).__name__, 'billing': self.account.report()})
                break
            try:
                choice = reply['choices'][0]
                message = choice['message']
                if not isinstance(message, dict): raise ValueError('invalid assistant message')
                finish = choice.get('finish_reason')
                if reply['usage']['completion_tokens'] > self.budget.output_per_call:
                    raise InfrastructureAbort('provider exceeded output ceiling')
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                infrastructure = 'invalid_provider_response'
                self.journal.write({'type': infrastructure, 'detail': type(exc).__name__})
                break
            proxy_used += size + len(json.dumps(message, ensure_ascii=False, sort_keys=True).encode())
            self.journal.write({'type': 'response', 'raw': reply, 'finish_reason': finish,
                                'effort': effort, 'turn_proxy_bytes': proxy_used})
            messages.append(message)
            # A usable submit is processed even if a completed response arrives
            # after the infrastructure deadline. Latency never silently erases it.
            calls_out = message.get('tool_calls') or []
            if not isinstance(calls_out, list): calls_out = []
            if not calls_out:
                # Raw response remains in the journal; do not send an invalid
                # empty assistant message back to a provider on the common retry.
                if not message.get('content'):messages.pop()
                messages.append({'role':'user','content':'No complete tool call returned. Retry once within the same output ceiling.'})
            for call in calls_out:
                if tools_used >= self.budget.tools: break
                tools_used += 1
                try:
                    name = call['function']['name']
                    args = json.loads(call['function']['arguments'])
                    value = self._tool(name, args)
                    if name == 'submit_turn':
                        if value.get('rejected'):
                            rejects += 1; self.stats['rejections'] += 1
                        completed = not value.get('turn_continues', True)
                        if not completed: value['observation'] = render(self.public(), self.view_tools().legal_moves())
                except (ValueError, TypeError, KeyError, TimeoutError) as exc:
                    value = {'error': str(exc)[:300]}
                self.journal.write({'type': 'tool', 'call': call, 'result': value})
                messages.append({'role': 'tool', 'tool_call_id': call.get('id', 'invalid'), 'content': json.dumps(value)})
                if completed or rejects >= self.budget.rejections: break
            if completed or rejects >= self.budget.rejections: break
            if finish == 'length' or not calls_out:
                if retries < self.budget.ceiling_retries:
                    retries += 1; effort = 'low'; self.stats['ceiling_retries'] += 1
                    self.journal.write({'type': 'ceiling_retry', 'effort': 'low', 'counts_against_calls': True})
                else: break
            else: effort = 'high'
        if not completed:
            self.stats['budget_exhaustions'] += 1
            try:
                self._fallback(infrastructure or 'common_play_budget')
            except ModelForfeit:
                if not infrastructure: raise
        if infrastructure:
            self.stats['infrastructure_timeouts'] += int('timeout' in infrastructure or 'watchdog' in infrastructure)
        self.stats['tools'] += tools_used
        self.stats['turns'] += 1
        report = {'calls': calls, 'tools': tools_used, 'proxy_bytes': proxy_used, 'rejections': rejects,
                  'elapsed_seconds': self._now() - start, 'completed': completed,
                  'infrastructure_abort': infrastructure}
        self.journal.write({'type': 'turn_end', **report})
        return report
