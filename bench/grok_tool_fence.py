"""Private Grok PreToolUse fence; no tool execution, credentials or raw logging."""
from __future__ import annotations
import json
from pathlib import Path
import sys


def validate(name: str, arguments: object, allowed: set[str]) -> bool:
    if not isinstance(arguments, dict): return False
    if name == 'search_tool':
        # Search only returns the sole already-pinned MCP catalog; no file loader.
        return not any(k in arguments for k in ('file', 'tool_input_file', 'path'))
    if name == 'use_tool':
        if set(arguments) != {'tool_name', 'tool_input'}: return False
        target = arguments['tool_name']
        return isinstance(target, str) and target.startswith('bench__') and target[7:] in allowed and isinstance(arguments['tool_input'], dict)
    for prefix in ('bench__', 'mcp__bench__'):
        if name.startswith(prefix): return name[len(prefix):] in allowed
    return False


def main() -> None:
    try:
        spec = json.loads(Path(sys.argv[1]).read_text()); event = json.load(sys.stdin)
        allowed = {x['name'] for x in spec['tools']}
        ok = event.get('toolInputTruncated') is False and validate(event.get('toolName', event.get('tool_name', '')), event.get('toolInput', event.get('tool_input')), allowed)
    except Exception:
        ok = False
    print(json.dumps({'decision': 'allow'} if ok else {'continue': False, 'stopReason': 'benchmark tool fence refused nonbench or non-inline invocation'}))


if __name__ == '__main__': main()
