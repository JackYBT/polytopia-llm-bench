"""Dormant global-registration entrypoint; no env root means no exposed tools.

BENCH_AGY_ROOT is set only on a benchmark invocation. This bridge never discovers
or reads login/config stores and never executes a benchmark tool. Registration
of this executable is a separate operator action; importing it does nothing.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys

BENCH_TOOLS = {'game_history', 'inspect', 'legal_moves', 'past_games', 'python',
               'read_public', 'rules_lookup', 'simulate', 'submit_turn'}


def main() -> None:
    root_text = os.environ.get('BENCH_AGY_ROOT')
    if not root_text:
        for line in sys.stdin:
            request = json.loads(line)
            if request.get('id') is None:
                continue
            method = request.get('method')
            if method == 'initialize':
                result = {'protocolVersion': (request.get('params') or {}).get('protocolVersion', '2025-06-18'),
                          'capabilities': {'tools': {}}, 'serverInfo': {'name': 'bench-dormant', 'version': '1'}}
            elif method == 'tools/list':
                result = {'tools': []}
            elif method == 'ping':
                result = {}
            else:
                print(json.dumps({'jsonrpc': '2.0', 'id': request['id'],
                                  'error': {'code': -32601, 'message': 'No active benchmark rendezvous.'}}), flush=True)
                continue
            print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
        return
    root = Path(root_text)
    if not root.is_absolute() or not root.is_dir() or root.is_symlink():
        raise ValueError('Explicit absolute benchmark rendezvous required.')
    spec = json.loads((root / 'spec.json').read_bytes())
    names = [tool['name'] for tool in spec['tools']]
    if not names or len(set(names)) != len(names) or not set(names) <= BENCH_TOOLS:
        raise ValueError('Only unique native benchmark tool names may be exposed.')
    module_spec = importlib.util.spec_from_file_location('bench_stdio', Path(__file__).with_name('claude_mcp.py'))
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    module.serve(spec, root)


if __name__ == '__main__':
    main()
