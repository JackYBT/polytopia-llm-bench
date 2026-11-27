"""PRIMARY 2026-11-25 05:56: decode representation without repairing content."""
from __future__ import annotations

import copy
import json
import math
import re
from typing import Any

RULE = 'L1-L4-20261125-0556'
INTEGER = re.compile(r'-?(?:0|[1-9][0-9]*)\Z')
PREFIXES = ('mcp__bench__', 'mcp_bench_', 'bench__')


def valid(value: Any, schema: dict) -> bool:
    """Validate the benchmark's JSON schemas, without engine legality changes."""
    kind = schema.get('type')
    types = {'object': lambda x: isinstance(x, dict), 'array': lambda x: isinstance(x, list),
             'string': lambda x: isinstance(x, str), 'integer': lambda x: type(x) is int,
             'number': lambda x: type(x) in (int, float) and math.isfinite(x),
             'boolean': lambda x: type(x) is bool, 'null': lambda x: x is None}
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(k in types and types[k](value) for k in kinds):
            return False
    if 'enum' in schema and value not in schema['enum']:
        return False
    if 'const' in schema and value != schema['const']:
        return False
    if 'anyOf' in schema and not any(valid(value, s) for s in schema['anyOf']):
        return False
    if 'oneOf' in schema and sum(valid(value, s) for s in schema['oneOf']) != 1:
        return False
    if isinstance(value, dict):
        properties = schema.get('properties', {})
        if not set(schema.get('required', [])) <= value.keys():
            return False
        extra = value.keys() - properties.keys()
        additional = schema.get('additionalProperties', True)
        if extra and additional is False:
            return False
        if any(not valid(v, properties[k] if k in properties else additional if isinstance(additional, dict) else {})
               for k, v in value.items()):
            return False
    elif isinstance(value, list):
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', math.inf):
            return False
        if any(not valid(v, schema.get('items', {})) for v in value):
            return False
    elif isinstance(value, str):
        if not schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', math.inf):
            return False
        if 'pattern' in schema and re.search(schema['pattern'], value) is None:
            return False
    elif type(value) in (int, float):
        if not schema.get('minimum', -math.inf) <= value <= schema.get('maximum', math.inf):
            return False
    return True


def decode_value(value: Any, schema: dict, path: str = '$') -> tuple[Any, list[dict]]:
    """One JSON decode at each typed argument; never edit action fields."""
    if not schema:
        return copy.deepcopy(value), []
    changes = []
    if isinstance(value, str) and schema.get('type') not in (None, 'string'):
        if schema.get('type') == 'integer':
            if INTEGER.fullmatch(value):
                value = int(value)
                changes.append({'rule': 'L2', 'path': path})
        else:
            try:
                decoded = json.loads(value)
            except (ValueError, TypeError):
                decoded = value
            if decoded != value:
                value = decoded
                changes.append({'rule': 'L1', 'path': path})
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            result[key], events = decode_value(child, schema.get('properties', {}).get(key, {}), path+'.'+key)
            changes.extend(events)
        value = result
    elif isinstance(value, list):
        # Unspecified action-object fields are engine content, not typed tool
        # arguments. Their strings must remain byte-for-byte equivalent.
        result = []
        for index, child in enumerate(value):
            item_schema = schema.get('items', {})
            if item_schema:
                child, events = decode_value(child, item_schema, path+'[%d]' % index)
                changes.extend(events)
            result.append(child)
        value = result
    return value, changes


def text_candidate(text: str) -> Any:
    """Accept one complete JSON value, including inside a single code fence.

    Prose may surround the value. Two top-level object/array candidates are
    ambiguous even if only one matches. A malformed outer container never
    authorizes extraction or repair of one of its nested values.
    """
    decoder = json.JSONDecoder()
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    values = []
    position = 0
    while position < len(text):
        if text[position] not in '{[':
            position += 1
            continue
        try:
            value, end = decoder.raw_decode(text, position)
        except ValueError:
            raise ValueError('Malformed JSON candidate') from None
        values.append(value)
        position = end
    if len(values) != 1:
        raise ValueError('Exactly one JSON candidate is required')
    return values[0]


def decode_message(message: dict, tools: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return execution calls separately from the unchanged native message."""
    registry = {t['function']['name']: t['function']['parameters'] for t in tools}
    calls = copy.deepcopy(message.get('tool_calls') or [])
    events = []
    if not calls:
        candidate = text_candidate(message.get('content') or '')
        candidate, changes = decode_value(candidate, registry['submit_turn'])
        if not valid(candidate, registry['submit_turn']):
            raise ValueError('Text JSON does not match submit_turn')
        calls = [{'id': 'decoded-final-submit-turn', 'type': 'function', 'function': {
            'name': 'submit_turn', 'arguments': json.dumps(candidate, ensure_ascii=False)}}]
        events = [{'rule': 'L3', 'path': '$'}] + changes
    else:
        for call in calls:
            function = call['function']
            name = function['name']
            # Native adapters already identify their exposed namespace. Only
            # a known bare tool or the exact benchmark prefixes can resolve.
            if name not in registry:
                for prefix in PREFIXES + ('unexposed:',):
                    if name.startswith(prefix) and name[len(prefix):] in registry:
                        function['name'] = name = name[len(prefix):]
                        events.append({'rule': 'L4', 'path': '$.name'})
                        break
            if name not in registry:
                raise ValueError('Unknown benchmark tool')
            original = json.loads(function['arguments'])
            value, changes = decode_value(original, registry[name])
            if changes:
                if not valid(value, registry[name]):
                    raise ValueError('Decoded arguments do not match schema')
                function['arguments'] = json.dumps(value, ensure_ascii=False)
                events.extend(changes)
    return calls, events
