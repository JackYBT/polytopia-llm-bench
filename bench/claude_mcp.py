"""MCP stdio server that exposes the bench tools to Claude Code WITHOUT executing them.

Claude Code is only the transport for Claude models on the operator's CLAUDE_PLAN subscription. The bench
session stays the single place where tools run and where the per-turn protocol (request and
tool limits, forfeits) is enforced. Each ``tools/call`` is handed to the harness through a
rendezvous directory and blocks until the harness writes the session's own tool result:

    pending/<seq>.json  {"name", "arguments"}     written here
    done/<seq>.json     {"text"}                  written by bench.claude_code
    stop                                           harness ended the turn: kill own process group

No network, no file access beyond the rendezvous directory, no tool logic of its own.
"""
import json
import os
import signal
from pathlib import Path
import sys
import time

POLL_SECONDS=.05

def _send(message:dict)->None:
    sys.stdout.write(json.dumps(message)+'\n');sys.stdout.flush()

def _harness_alive(pid:int|None)->bool:
    if pid is None:return True
    try:os.kill(pid,0);return True
    except ProcessLookupError:return False
    except PermissionError:return True

def _abandon()->None:
    """Harness gone or wait too long: kill our own process group (the CLI included) so it can never send another request."""
    os.killpg(os.getpgrp(),signal.SIGKILL)

def _wait_result(root:Path,seq:int,pid:int|None=None,wait_seconds:float|None=None)->str|None:
    done=root/'done'/f'{seq}.json';deadline=None if wait_seconds is None else time.monotonic()+wait_seconds
    while True:
        if done.exists():return json.loads(done.read_text())['text']
        if (root/'stop').exists():_abandon()
        if not _harness_alive(pid) or (deadline is not None and time.monotonic()>=deadline):_abandon()
        time.sleep(POLL_SECONDS)

def serve(spec:dict,root:Path,stdin=sys.stdin)->None:
    (root/'pending').mkdir(parents=True,exist_ok=True);(root/'done').mkdir(exist_ok=True)
    tools=[{'name':t['name'],'description':t.get('description',''),'inputSchema':t.get('parameters') or {'type':'object'}} for t in spec['tools']]
    seq=0
    for line in stdin:
        if not line.strip():continue
        request=json.loads(line);method=request.get('method');ident=request.get('id')
        if ident is None:continue   # notifications
        if method=='initialize':
            version=(request.get('params') or {}).get('protocolVersion','2025-06-18')
            _send({'jsonrpc':'2.0','id':ident,'result':{'protocolVersion':version,'capabilities':{'tools':{}},'serverInfo':{'name':'bench','version':'1'}}})
        elif method=='tools/list':
            _send({'jsonrpc':'2.0','id':ident,'result':{'tools':tools}})
        elif method=='tools/call':
            params=request.get('params') or {}
            if (root/'stop').exists():_abandon()   # never hand Claude Code an error result it would answer with a request
            pending=root/'pending'/f'{seq}.json';temporary=pending.with_suffix('.tmp')
            temporary.write_text(json.dumps({'name':params.get('name'),'arguments':params.get('arguments') or {}}));os.replace(temporary,pending)
            text=_wait_result(root,seq,spec.get('harness_pid'),spec.get('wait_seconds'));seq+=1
            _send({'jsonrpc':'2.0','id':ident,'result':{'content':[{'type':'text','text':text}]}})
        elif method=='ping':
            _send({'jsonrpc':'2.0','id':ident,'result':{}})
        else:
            _send({'jsonrpc':'2.0','id':ident,'error':{'code':-32601,'message':'method not found'}})

if __name__=='__main__':
    root=Path(sys.argv[1]);serve(json.loads((root/'spec.json').read_text()),root)
