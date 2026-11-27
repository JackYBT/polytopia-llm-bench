"""Lossless public menus and a bounded, cache-stable in-game conversation.

Inputs are already-public packets, intended actions and generic feedback. There
is no engine, filesystem, model-policy or truth-state input in this module.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from .compact import diff, patch, wire

MENU_CODEC = '''The legal block is public-menu-v1 OR public-menu-v2, whichever is smaller. v1: action_types=[[command,[field names]]]; an actions row=[type index,field values in that order]. v2: groups=[{name,fields,count,columns}], one column per field. Each column has count values in exactly one form: {one:v} repeats v; {values:[...]} supplies literal values; {dictionary:[...],indices:[...]} selects dictionary[index] for each index; {fields:[...],rows:[[...]]} creates objects by zipping fields with each row. Row j of a group is {name:{field_k:column_k[j]}}. Optional schedule=[group index per legal move] restores original move order, taking each group's next row; without schedule, read groups in order. Submit decoded command OBJECTS, never menu rows or indices. Format example only: a Move command with fields player_id=1, unit_id=7, from={x:2,y:2}, to={x:1,y:1} is {"Move":{"player_id":1,"unit_id":7,"from":{"x":2,"y":2},"to":{"x":1,"y":1}}}. Call submit_turn with {"actions":[that command object]}; CommandName is a placeholder for the outer key, never a literal field. Use actual commands/values from your view; the example is not a recommended move.'''

WINDOW_CODEC = '''The user message is a sequence of text blocks, each containing {kind,body}. kind=user is a public observation; kind=assistant is a historical recap, not a new request. Every user frame includes the current lossless legal menu. public-menu-v1 has action_types=[command,field names] and action rows=[type index,field values]. public-menu-v2 groups by command+field order; each group has name,fields,count,columns. A column is one repeated value, literal values, dictionary+indices, or object fields+rows. Optional schedule gives group indices in original move order; consume each group's next row. Submit full normal command objects, never menu indices. Observation full is a complete public-columns-v1 board without action fields; patch is path/value replacements to the preceding board. A window starts with a full checkpoint and has at most two newer boards. Historical assistant recaps contain accepted actions and generic feedback only. Notebook is supplied at the checkpoint, never hidden in the fixed rulebook prefix.'''


def cache_block_index(blocks: list[dict]) -> int:
    """V6 caches immutable history, excluding the changing current suffix.

    Exactly one user breakpoint preserves Claude Code's four-breakpoint limit.
    Legacy observation-window messages retain their existing last-block rule.
    """
    if len(blocks)>1:
        try:
            last=json.loads(blocks[-1]['text']);previous=json.loads(blocks[-2]['text'])
            if last.get('kind') in ('current','game_over') and previous.get('kind')=='history':return len(blocks)-2
        except (KeyError,TypeError,ValueError):pass
    return len(blocks)-1


def window_blocks(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """One user message for both API and CLI transports, with stable blocks.

    The transport may mark only the last block for caching. Moving that marker
    forward keeps prior text blocks identical; a flattened JSON string would
    lose their explicit cache boundaries. No provider fields are added here.
    """
    blocks = []
    for message in messages:
        if message['role'] not in ('user', 'assistant'):
            raise ValueError('only public observations and recaps belong in a window')
        blocks.append({'type': 'text', 'text': wire({'kind': message['role'], 'body': json.loads(message['content'])})})
    return blocks


def blocks_window(blocks: list[dict[str, Any]]) -> list[dict[str, str]]:
    messages = []
    for block in blocks:
        if block.get('type') != 'text':
            raise ValueError('public window blocks must be text')
        value = json.loads(block['text'])
        if set(value) != {'kind', 'body'} or value['kind'] not in ('user', 'assistant'):
            raise ValueError('invalid public window block')
        messages.append({'role': value['kind'], 'content': wire(value['body'])})
    return messages


def _column(values: list[Any]) -> dict[str, Any]:
    candidates = [{'values': values}]
    unique, indices, lookup = [], [], {}
    for value in values:
        key = wire(value)  # JSON distinguishes false/0 and preserves object order.
        if key not in lookup:
            lookup[key] = len(unique)
            unique.append(value)
        indices.append(lookup[key])
    if len(unique) == 1:
        candidates.append({'one': unique[0]})
    candidates.append({'dictionary': unique, 'indices': indices})
    if values and all(isinstance(v, dict) and tuple(v) == tuple(values[0]) for v in values):
        fields = list(values[0])
        candidates.append({'fields': fields, 'rows': [list(v.values()) for v in values]})
    return copy.deepcopy(min(candidates, key=lambda value: len(wire(value).encode())))


def _uncolumn(column: dict[str, Any], count: int) -> list[Any]:
    if set(column) == {'one'}:
        return [copy.deepcopy(column['one']) for _ in range(count)]
    if set(column) == {'values'}:
        values = column['values']
    elif set(column) == {'dictionary', 'indices'}:
        values = [column['dictionary'][i] for i in column['indices']]
    elif set(column) == {'fields', 'rows'}:
        assert all(len(row) == len(column['fields']) for row in column['rows'])
        values = [dict(zip(column['fields'], row)) for row in column['rows']]
    else:
        raise ValueError('unknown public-menu column codec')
    if len(values) != count:
        raise ValueError('public-menu column length')
    return copy.deepcopy(values)


def pack_legal(commands: list[dict[str, Any]]) -> dict[str, Any]:
    groups, lookup, schedule = [], {}, []
    for command in commands:
        if not isinstance(command, dict) or len(command) != 1:
            raise ValueError('one command name required')
        name, args = next(iter(command.items()))
        if not isinstance(args, dict):
            raise ValueError('command fields must be an object')
        signature = (name, tuple(args))
        if signature not in lookup:
            lookup[signature] = len(groups)
            groups.append({'name': name, 'fields': list(args), 'rows': []})
        index = lookup[signature]
        groups[index]['rows'].append(list(args.values()))
        schedule.append(index)
    result = {'format': 'public-menu-v2', 'groups': []}
    default_order = []
    for index, group in enumerate(groups):
        count = len(group['rows'])
        columns = [_column([row[i] for row in group['rows']]) for i in range(len(group['fields']))]
        result['groups'].append({'name': group['name'], 'fields': group['fields'], 'count': count, 'columns': columns})
        default_order.extend([index] * count)
    if schedule != default_order:
        result['schedule'] = schedule
    types = [[g['name'], g['fields']] for g in groups]
    positions = [0] * len(groups)
    actions = []
    for index in schedule:
        actions.append([index, *groups[index]['rows'][positions[index]]])
        positions[index] += 1
    original = {'format': 'public-menu-v1', 'action_types': types, 'actions': actions}
    return min((original, result), key=lambda value: len(wire(value).encode()))


def unpack_legal(menu: dict[str, Any]) -> list[dict[str, Any]]:
    if menu.get('format') == 'public-menu-v1':
        commands = []
        for row in menu['actions']:
            name, fields = menu['action_types'][row[0]]
            if len(row) != len(fields) + 1:
                raise ValueError('public-menu row width')
            commands.append({name: dict(zip(fields, row[1:]))})
        return commands
    if menu.get('format') != 'public-menu-v2':
        raise ValueError('unknown public menu')
    groups, default_order = [], []
    for index, group in enumerate(menu['groups']):
        fields, count = group['fields'], group['count']
        if count < 0 or len(fields) != len(group['columns']):
            raise ValueError('public-menu shape')
        columns = [_uncolumn(c, count) for c in group['columns']]
        groups.append([{group['name']: {name: columns[i][j] for i, name in enumerate(fields)}} for j in range(count)])
        default_order.extend([index] * count)
    positions = [0] * len(groups)
    result = []
    for index in menu.get('schedule', default_order):
        result.append(groups[index][positions[index]])
        positions[index] += 1
    if positions != [len(group) for group in groups]:
        raise ValueError('incomplete public-menu schedule')
    return result


def split_packet(packet: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if packet.get('format') != 'public-columns-v1':
        raise ValueError('expected an existing public packet')
    board = copy.deepcopy(packet)
    actions, types = board.pop('actions'), board.pop('action_types')
    commands = []
    for row in actions:
        name, fields = types[row[0]]
        if len(fields) != len(row) - 1:
            raise ValueError('command row width')
        commands.append({name: dict(zip(fields, row[1:]))})
    return board, pack_legal(commands)


@dataclass(frozen=True)
class WindowProfile:
    previous_turns: int = 2
    history_bytes: int = 65536

    def __post_init__(self) -> None:
        if not 0 <= self.previous_turns <= 2 or not 0 <= self.history_bytes <= 65536:
            raise ValueError('bounded in-game window required')


class ObservationWindow:
    """One instance per game. A full checkpoint plus at most two newer boards.

    Prior messages stay byte-identical until a reset; only a new delta/recap is
    appended, so automatic or last-message caching can reuse their prefix.
    Call finish once per own turn. Auxiliaries stay in that turn's local loop.
    """
    def __init__(self, profile: WindowProfile = WindowProfile()) -> None:
        self.profile = profile
        self.messages: list[dict[str, str]] = []
        self.previous: dict[str, Any] | None = None
        self.turns = 0
        self.pending = False
        self.last_reset_reason: str | None = None
        self.notebook: str | None = None

    def begin(self, packet: dict[str, Any], context: dict[str, Any], *, notebook: str = '') -> list[dict[str, str]]:
        if self.pending:
            raise ValueError('finish the previous own turn first')
        if not isinstance(notebook, str) or len(notebook.encode()) > 3072:
            raise ValueError('bounded notebook text required')
        if self.notebook is not None and notebook != self.notebook:
            raise ValueError('notebook is frozen during a game')
        self.notebook = notebook
        board, legal = split_packet(packet)
        reset = self.previous is None or self.turns >= self.profile.previous_turns + 1
        reason = 'new_game' if self.previous is None else 'turn_window'
        if len(wire(self.messages).encode()) > self.profile.history_bytes:
            reset, reason = True, 'history_bytes'
        if reset:
            self.messages, self.turns = [], 0
            observation = {'full': board}
            self.last_reset_reason = reason
        else:
            changes = diff(self.previous, board)
            delta = {'patch': changes}
            full = {'full': board}
            observation = delta if len(wire(delta).encode()) < len(wire(full).encode()) else full
            self.last_reset_reason = None
        current = {'context': copy.deepcopy(context), 'observation': observation, 'legal': legal}
        if reset:
            current['notebook'] = notebook  # never part of the fixed rulebook prefix
        self.messages.append({'role': 'user', 'content': wire(current)})
        self.previous, self.pending = board, True
        return copy.deepcopy(self.messages)

    def finish(self, accepted: list[dict[str, Any]], *, notes: str = '', feedback: list[str] | None = None) -> None:
        if not self.pending:
            raise ValueError('no own turn is pending')
        if len(notes.encode()) > 50:
            raise ValueError('notes exceed the common bound')
        feedback = feedback or []
        if any(item not in ('move blocked', 'action unavailable', 'turn forfeited') for item in feedback):
            raise ValueError('only generic public feedback belongs in history')
        recap = {'accepted_actions': copy.deepcopy(accepted), 'notes': notes, 'feedback': feedback}
        self.messages.append({'role': 'assistant', 'content': wire(recap)})
        self.pending, self.turns = False, self.turns + 1


def decode_window(messages: list[dict[str, str]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    board = None
    legal = None
    for message in messages:
        if message['role'] != 'user':
            continue
        value = json.loads(message['content'])
        observation = value['observation']
        if 'full' in observation:
            board = copy.deepcopy(observation['full'])
        else:
            if board is None:
                raise ValueError('delta needs a public checkpoint')
            board = patch(board, observation['patch'])
        legal = unpack_legal(value['legal'])
    if board is None or legal is None:
        raise ValueError('empty public observation window')
    return board, legal
