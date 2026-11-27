"""Common tool-result ceiling before any API or subscription transport sees it."""
from __future__ import annotations

import hashlib
from typing import Any

from .compact import wire

TOOL_RESULT_BYTES = 40000


def bound_tool_result(value: Any) -> tuple[Any, dict | None]:
    original = wire(value).encode()
    if len(original) <= TOOL_RESULT_BYTES:
        return value, None
    # A valid JSON envelope, never an apparently complete but cut-off packet.
    # Results are public data; narrow inspect/rules/Python queries can retrieve
    # needed subsets. The complete public menu remains in the turn observation.
    envelope = {'truncated': True, 'original_bytes': len(original),
                'text_prefix': '', 'message': 'Tool result exceeded the common byte limit. '
                'This prefix is incomplete; narrow the query or print fewer fields.'}
    lower, upper = 0, len(original)
    while lower < upper:
        middle = (lower+upper+1)//2
        envelope['text_prefix'] = original[:middle].decode(errors='ignore')
        if len(wire(envelope).encode()) <= TOOL_RESULT_BYTES:
            lower = middle
        else:
            upper = middle-1
    envelope['text_prefix'] = original[:lower].decode(errors='ignore')
    return envelope, {'original_bytes': len(original), 'sent_bytes': len(wire(envelope).encode()),
                      'original_sha256': hashlib.sha256(original).hexdigest()}
