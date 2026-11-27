"""AGY lifecycle hook: deny every execution except exact bench MCP tools.

This script does not execute tools, inspect credentials, or persist hook inputs.
It receives only the documented hook payload on stdin. An unknown event, bad
input, or missing spec produces a denial, never an allow or permission bypass.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

PREFIX = 'mcp_bench_'
UNAVAILABLE_TOOLS = frozenset({'list_resources', 'read_resource', 'manage_task'})
UNAVAILABLE_REASON = 'Tool not available in this benchmark.'


def evaluate(payload: dict, spec: dict) -> dict:
    """AGY documents deny as a hard block before execution."""
    if not isinstance(payload, dict) or payload.get('hookEventName') != 'PreToolUse':
        return {'decision': 'deny', 'reason': 'Bench permits only explicit PreToolUse calls.'}
    call = payload.get('toolCall')
    expected = {PREFIX + tool['name'] for tool in spec['tools']}
    if isinstance(call, dict) and call.get('name') in UNAVAILABLE_TOOLS:
        return {'decision': 'deny', 'reason': UNAVAILABLE_REASON}
    if not isinstance(call, dict) or call.get('name') not in expected:
        return {'decision': 'deny', 'reason': 'Non-benchmark tool execution is forbidden.'}
    if not isinstance(call.get('args'), dict):
        return {'decision': 'deny', 'reason': 'Benchmark tool arguments must be an object.'}
    return {'decision': 'allow', 'reason': 'Exact benchmark MCP tool; execution remains with referee.'}


def main() -> None:
    result = {'decision': 'deny', 'reason': 'Malformed or unavailable benchmark fence.'}
    try:
        root = Path(sys.argv[1]).resolve(strict=True)
        Path(sys.argv[2]).resolve(strict=True)
        payload = json.load(sys.stdin)
        spec = json.loads((root / 'spec.json').read_bytes())
        result = evaluate(payload, spec)
        call = payload.get('toolCall') if isinstance(payload, dict) else None
        name = call.get('name') if isinstance(call, dict) else None
        safe_name = name if isinstance(name, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', name) else '<invalid>'
        # No arguments, prompts, transcript paths or other hook context.
        with (root / 'fence-audit.jsonl').open('a') as stream:
            stream.write(json.dumps({'tool': safe_name, 'decision': result['decision'], 'reason': result['reason']}) + '\n')
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        pass
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
