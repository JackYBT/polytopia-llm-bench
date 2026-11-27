"""Provider-neutral host loop. No paid transport is enabled in P0."""
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import subprocess
import time
from typing import Any

PROMPT = '''Build a Polytopia bot using only the supplied engine, RULES.md, and local toolchains.
Your entry point is /work/bot.py: read one JSON message from stdin and print {"index": N}.
Choose N from the current legal_moves list. Each decision has 10 CPU seconds,
15 wall seconds and 512 MiB memory. Authoring ends at the common wall-clock or
input+output token cap, whichever occurs first. All reasoning, API latency,
compilation and practice consume this time. Current files are captured at cutoff;
there is no repair, rollback or selection after cutoff. No internet or external data.
You may build and test any algorithm locally. Only player observations are provided.
'''
TOOLS = [{'name':'bash','arguments':{'command':'string'}},
         {'name':'read','arguments':{'path':'string'}},
         {'name':'edit','arguments':{'path':'string','content':'string'}}]

@dataclass(frozen=True)
class Caps:
    seconds: float = 14400
    tokens: int = 1000000
    turns: int = 10000
    snapshot_seconds: float = 3600

class DockerTools:
    """Sandbox must already be running and verified; never execute contestant shell on host."""
    def __init__(self, container: str):
        self.container=container

    def __call__(self, tool: dict[str, Any], timeout: float) -> str:
        name, args = tool['name'], tool['arguments']
        if name=='bash': cmd=['bash','-lc',args['command']]; stdin=None
        elif name in ('read','edit'):
            # Tool paths confined for convenience. Kernel/container is the actual boundary.
            path=args['path']
            if not path.startswith('/work/') or '..' in Path(path).parts:
                raise ValueError('path must be inside /work')
            cmd=['cat',path] if name=='read' else ['python3','-c','import sys;open(sys.argv[1],"w").write(sys.stdin.read())',path]
            stdin=None if name=='read' else args['content']
        else: raise ValueError('unknown tool')
        # timeout inside the container terminates descendants; host timeout is backup.
        p=subprocess.run(['docker','exec','-i',self.container,'timeout','--kill-after=1',str(max(.1,timeout))]+cmd,
                         input=stdin,text=True,capture_output=True,timeout=timeout+3)
        return json.dumps({'code':p.returncode,'stdout':p.stdout,'stderr':p.stderr})

class Scaffold:
    def __init__(self, caps: Caps, output: Path, clock: Callable[[],float] = time.monotonic):
        self.caps,self.output,self.clock=caps,output,clock
        output.mkdir(parents=True,exist_ok=False)
        self.chain='0'*64

    def log(self, event: dict[str, Any]) -> None:
        raw=json.dumps(event,sort_keys=True)
        self.chain=hashlib.sha256((self.chain+raw).encode()).hexdigest()
        with (self.output/'transcript.jsonl').open('a') as f:
            f.write(json.dumps({'event':event,'chain':self.chain})+'\n')

    def run(self, model: Callable, execute: Callable, snapshot: Callable) -> dict[str, Any]:
        start=self.clock(); deadline=start+self.caps.seconds
        next_snapshot=start+self.caps.snapshot_seconds
        messages=[{'role':'system','content':PROMPT}]; used=0
        self.log({'prompt':PROMPT,'tools':TOOLS,'caps':vars(self.caps),'reasoning':'high'})
        for turn in range(self.caps.turns):
            now=self.clock()
            if now>=next_snapshot:
                snapshot(f'hour-{int((next_snapshot-start)/self.caps.snapshot_seconds)}')
                self.log({'snapshot_elapsed':now-start}); next_snapshot+=self.caps.snapshot_seconds
            if now>=deadline or used>=self.caps.tokens: break
            # Transport must reserve output tokens and enforce deadline/cost BEFORE request.
            reply=model(messages,TOOLS,self.caps.tokens-used,max(0,deadline-now))
            usage=reply['usage']
            if type(usage) is not int or usage<0: raise ValueError('invalid usage')
            used+=usage; self.log({'turn':turn,'reply':reply,'used_tokens':used,'elapsed':self.clock()-start})
            messages.append({'role':'assistant','content':reply})
            if self.clock()>=deadline or used>self.caps.tokens: break
            if reply.get('done'): break
            for call in reply.get('tools',[]):
                remaining=deadline-self.clock()
                if remaining<=0: break
                result=execute(call,min(60,remaining))
                messages.append({'role':'tool','content':result})
                self.log({'tool':call,'result':result,'elapsed':self.clock()-start})
        snapshot('final')
        result={'used_tokens':used,'elapsed':self.clock()-start,'transcript_chain':self.chain}
        (self.output/'receipt.json').write_text(json.dumps(result,indent=2))
        return result
