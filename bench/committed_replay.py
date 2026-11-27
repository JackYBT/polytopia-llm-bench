"""Reconstruct a subscription partial without repeating a model generation.

Only trusted, hash-chained local journals are inputs. Every archived request and
every deterministic tool result must match before the first live dispatch.
Reconstruction events have their own journal and never inflate played-turn rates.
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from .budget import BudgetHold
from .direct import Journal


def checked_events(path: Path) -> list[dict]:
    chain = '0' * 64
    events = []
    for line in path.read_text().splitlines():
        row = json.loads(line)
        event = row['event']
        raw = json.dumps(event, sort_keys=True, ensure_ascii=False)
        chain = hashlib.sha256((chain + raw).encode()).hexdigest()
        if row.get('chain') != chain:
            raise BudgetHold('Committed replay journal chain differs')
        events.append(event)
    if not events:
        raise BudgetHold('Committed replay requires a nonempty source journal')
    return events


class ReconstructionJournal:
    def __init__(self, normal: Journal, replay: 'CommittedReplay') -> None:
        self.normal, self.replay = normal, replay
        self.reconstruction = Journal(normal.path.with_name('reconstruction.jsonl'))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.normal, name)

    def write(self, event: dict) -> None:
        if self.replay.replaying and event.get('type') == 'tool':
            self.replay.validate_tool(event)
        (self.reconstruction if self.replay.replaying else self.normal).write(event)


class CommittedReplay:
    def __init__(self, journal: Path, *, cause: str, cell: int, allow_settled_boundary: bool = False) -> None:
        self.source = journal.resolve()
        credit_path=journal.with_name('RESUME-CLOCK.json')
        credits={}
        if credit_path.exists():
            proof=json.loads(credit_path.read_text())
            if proof.get('authority')!='PRIMARY 2026-11-25 06:25' or proof.get('derived_journal_sha256')!=hashlib.sha256(journal.read_bytes()).hexdigest():
                raise BudgetHold('Reclassified clock proof differs from replay journal')
            audit=Path(proof['audit'])
            if hashlib.sha256(audit.read_bytes()).hexdigest()!=proof['audit_sha256']:
                raise BudgetHold('Reclassified clock audit hash differs')
            if not any(row['cell']==cell and row['journal_sha256']==proof['original_journal_sha256'] and row['reopen_under_MAIN_0625'] for row in json.loads(audit.read_text())['walls']):
                raise BudgetHold('Reclassified wall was not admitted by the audit')
            credits=proof['settled_request_setup_credits']
        self.cause, self.cell = cause, cell
        game_receipt = journal.parent / 'game.json'
        if game_receipt.exists():
            failure = json.loads(game_receipt.read_text()).get('failure') or {}
            if failure.get('classification') == 'model_turn_timeout' or failure.get('reason') == 'turn_wall_900s':
                raise BudgetHold('Model timeouts cannot use infrastructure resume')
        parent = journal.parent / 'RESUME.json'
        self.sources = ([Path(p) for p in json.loads(parent.read_text())['source_journals']]
                        if parent.exists() else []) + [self.source]
        self.records = []
        self.target = None
        self.tools = []
        self.python_checkpoints = {}
        self.index = self.tool_index = 0
        self.virtual_seconds = 0.0
        self.replaying = True
        self.selected = None
        policy = None
        self.reply_decode_rule = None
        self.strict_live_round = None
        self.allow_settled_boundary = allow_settled_boundary
        for source in self.sources:
            request = None
            elapsed = 0.0
            workspace = None
            events = checked_events(source)
            ends = [event for event in events if event.get('type') == 'turn_end']
            if ends and ends[-1].get('elapsed_seconds', 0) >= 900 and ends[-1].get('infrastructure_abort') in ('provider_or_budget_TimeoutError', 'provider_or_budget_RouteTimeout', 'turn_wall_900s'):
                raise BudgetHold('Model own-turn walls cannot use infrastructure resume')
            for event in events:
                kind = event.get('type')
                if kind == 'turn_start':
                    policy = event.get('decode_rule')
                elif kind == 'model_request':
                    policy = event.get('decode_rule', policy)
                    request, elapsed = event, 0.0
                elif kind == 'request_timing':
                    elapsed = event.get('active_elapsed_seconds',event['elapsed_seconds'])
                elif kind == 'response' and request is not None:
                    key=hashlib.sha256(json.dumps(request,sort_keys=True).encode()).hexdigest()
                    credit=float(credits.get(key,0))
                    if not 0<=credit<=elapsed:raise BudgetHold('Replay setup credit exceeds settled request time')
                    self.records.append((request, event['raw'], elapsed-credit, policy))
                    request = None
                elif kind == 'tool':
                    if workspace is not None:
                        self.python_checkpoints[len(self.tools)] = workspace
                        workspace = None
                    self.tools.append(event)
                elif kind == 'python_workspace_checkpoint':
                    workspace = event['archive']
            self.target = request
        self.target_decode_rule = policy
        if self.target is None and not (allow_settled_boundary and ends and not ends[-1].get('infrastructure_abort')):
            raise BudgetHold('Committed replay requires settled replies and one unanswered request')

    def decode_policy(self, session: Any, *, for_reply: bool = False) -> str | None:
        from .lenient_decode import RULE
        if self.replaying:
            if for_reply:
                return self.reply_decode_rule
            if self.selected is not None:
                return self.selected[3]
            if self.index < len(self.records):
                return self.records[self.index][3]
            return self.target_decode_rule
        if self.strict_live_round is not None and session.game.result()['turn'] <= self.strict_live_round:
            return None
        return RULE

    def bind(self, session: Any) -> None:
        self.session = session
        session.model.infrastructure_replay_billing = []
        self.output = session.journal.path.parent
        self.normal_journal = session.journal
        session.journal = ReconstructionJournal(session.journal, self)
        original_now = session._now
        session._now = lambda: original_now() + self.virtual_seconds
        self.prior_tool = session._tool
        session._tool = self.tool

    @staticmethod
    def same_request(left: dict, right: dict) -> bool:
        normalized_left = {**left, 'effort': left.get('nominal_profile_effort', left.get('effort'))}
        normalized_right = {**right, 'effort': right.get('nominal_profile_effort', right.get('effort'))}
        return all(normalized_left.get(key) == normalized_right.get(key) for key in
                   ('messages', 'tool_schemas', 'effort', 'reply_ceiling'))

    def before_request(self, request: dict) -> None:
        if not self.replaying:
            return
        expected = self.records[self.index][0] if self.index < len(self.records) else self.target
        if expected is not None and not self.same_request(request, expected):
            raise BudgetHold('Committed replay request differs; no live model request allowed')
        if self.index < len(self.records):
            self.selected = self.records[self.index]
            self.reply_decode_rule = self.selected[3]
            return
        if self.tool_index != len(self.tools):
            raise BudgetHold('Committed replay has unapplied archived tools')
        self.replaying = False
        if self.target is not None and self.target_decode_rule is None:
            # An old in-flight turn completes under its original parser.
            # The new decoder starts at the following own turn.
            self.strict_live_round = self.session.game.result()['turn']
        clock = getattr(self.session, 'active_game_clock', None)
        if clock is not None:
            clock.seconds -= self.virtual_seconds
        receipt = {'epoch': time.time(), 'cell': self.cell, 'cause': self.cause,
                   'source_journals': [str(p) for p in self.sources],
                   'replayed_settled_requests': self.index,
                   'replayed_tools': self.tool_index, 'new_model_calls_during_reconstruction': 0,
                   'request_exact': True, 'model_attempt_consumed': False,
                   'gap_seconds': max(0, time.time() - self.source.stat().st_mtime),
                   'current_round': self.session.game.result()['turn'],
                   'request_sha256': hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()}
        receipt['settled_turn_boundary'] = self.target is None
        receipt['decode_switch'] = {'rule': 'L1-L4-20261125-0556',
            'strict_live_round': self.strict_live_round,
            'first_lenient_round': self.session.game.result()['turn'] + (self.strict_live_round is not None)}
        (self.output / 'RESUME.json').write_text(json.dumps(receipt, indent=2) + '\n')
        self.normal_journal.write({'type': 'infrastructure_resume', **receipt})

    def reply(self) -> dict:
        if self.selected is None:
            raise BudgetHold('Replay response was not admitted')
        _, response, elapsed, policy = self.selected
        self.virtual_seconds += elapsed
        self.index += 1
        self.selected = None
        self.session.account.add(response)
        if str(response['usage'].get('cost')) != '0':
            raise BudgetHold('Committed subscription reconstruction requires zero API cost')
        self.session.model.infrastructure_replay_billing.append({
            'state':'success', 'charged_usd':'0', 'reservation_usd':'0',
            'generation_id':response.get('id'), 'usage':copy.deepcopy(response['usage']),
            'infrastructure_reconstruction':True})
        return copy.deepcopy(response)

    def tool(self, name: str, args: dict) -> Any:
        if not self.replaying:
            return self.prior_tool(name, args)
        if self.tool_index >= len(self.tools):
            raise BudgetHold('Replay has no committed result for this tool')
        archived = self.tools[self.tool_index]
        call = archived['call']['function']
        if name != call['name'] or args != json.loads(call['arguments']):
            raise BudgetHold('Replay tool call differs from the committed call')
        expected = archived['result']
        # A zero-file Python workspace has no mutation to reconstruct. Preserve
        # the exact original stdout/error rather than rerunning arbitrary code.
        if name == 'python' and self.tool_index in self.python_checkpoints:
            self.session.v6.workspace.replace(self.python_checkpoints[self.tool_index])
            self.session.v6.python_calls += 1
            result = copy.deepcopy(expected)
        elif name == 'python' and expected.get('workspace_files') == 0:
            if self.session.v6.workspace.listing():
                raise BudgetHold('Replay expected an empty Python workspace')
            self.session.v6.python_calls += 1
            result = copy.deepcopy(expected)
        else:
            result = self.prior_tool(name, args)
        return result

    def validate_tool(self, event: dict) -> None:
        if self.tool_index >= len(self.tools) or event != self.tools[self.tool_index]:
            raise BudgetHold('Replay tool result differs; no live model request allowed')
        self.tool_index += 1
