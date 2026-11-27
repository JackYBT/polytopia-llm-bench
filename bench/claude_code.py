"""Claude models through the Claude Code CLI on the operator's CLAUDE_PLAN subscription (the operator, 2026-11-11 08:1x PT).

Same call signature as the OpenRouter model: ``model(messages, tools, max_tokens, seconds)`` returns an
OpenAI-shaped reply, so BatchedTurnSession / Track2TurnSession and the per-turn protocol are unchanged.

One CLI process per turn (a new ``[system, user]`` conversation). Claude Code is only the transport:
* the system prompt is replaced with the bench system prompt (``--system-prompt-file``);
* all built-in tools are off (``--tools ""``), no settings/CLAUDE.md/skills, no tool-search placeholder;
* the bench tools come from ``bench.claude_mcp``, which executes nothing: each call is handed back to
  the session through a rendezvous directory, the session runs it under its own limits, and its result
  is written back. So every Claude API request equals exactly one session request;
* when the session ends the turn (accepted submit, forfeit, limits) the process is stopped while it is
  blocked on a tool call, so Claude Code never sends an extra request.

Disclosed differences from the API path (cannot be removed under a subscription login): Claude Code adds
an Agent SDK identity line, an account e-mail reminder and an Environment block (cwd, OS, model name,
date) to every request; tools are named ``mcp__bench__<tool>``; reasoning is adaptive at the requested
effort with the same output ceiling (no token budget can be set).

The login never leaves this machine: never run this inside Modal, never export credentials.
"""
from __future__ import annotations
from .setup_clock import begin_call as setup_begin, prepare as setup_prepare, deadline as setup_deadline, finish_wait as setup_finish
import copy
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from .budget import BudgetHold
from .cache_policy import CachePolicy
from .observation_window import cache_block_index

CLI=('claude-auto',)   # binding (infra 08:1x): CLAUDE_PLAN only via claude-auto, which never falls back to PRIMARY
PREFIX='mcp__bench__'
MCP_SERVER=Path(__file__).with_name('claude_mcp.py')
ENV={'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC':'1','ENABLE_TOOL_SEARCH':'false','CLAUDE_CODE_DISABLE_CLAUDE_MDS':'1',
     'DISABLE_AUTO_COMPACT':'1','DISABLE_COMPACT':'1',
     'CLAUDE_CODE_DISABLE_AUTO_MEMORY':'1','CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK':'1','CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK':'1',
     'CLAUDE_CODE_DISABLE_REFUSAL_RETRY':'1','MCP_TOOL_TIMEOUT':'7200000','MCP_TIMEOUT':'60000','DISABLE_TELEMETRY':'1',
     'MAX_MCP_OUTPUT_TOKENS':'500000'}
# Claude Code replaces large tool results with a file reference (review: 70 KB persisted, 45 KB verbatim). Larger results
# would reach Claude differently from the API path and write game data into the CLI config dir, so they are refused.
TOOL_RESULT_LIMIT_BYTES=40_000
MCP_WAIT_SECONDS=3600   # MCP server kills the CLI group well before MCP_TOOL_TIMEOUT could fire a request
STRIP_ENV=('OPENROUTER_API_KEY','HTTP_PROXY','HTTPS_PROXY','http_proxy','https_proxy')
STRIP_PREFIXES=('CLAUDE','ANTHROPIC')   # no inherited OAuth token, config dir, nested-session or API variables
WRAPPER_PAUSE_TEXT='CLAUDE_PLAN account unavailable'
FINISH={'tool_use':'tool_calls','end_turn':'stop','stop_sequence':'stop','max_tokens':'length','refusal':'content_filter'}
ALLOWED_RATE_STATUS=('allowed','allowed_warning')

from .subscription import SubscriptionPause

class ToolResultTooLarge(RuntimeError):
    """A session tool result too large for Claude Code to pass verbatim."""

class ClaudeCodeModel:
    enabled=True
    subscription_transport=True

    def __init__(self,model_id:str,*,shared_budget=None,cli:tuple=CLI,base_url:str|None=None,scratch:Path|None=None,effort:str='low',cwd:Path|None=None):
        self.model=model_id;self.shared_budget=shared_budget;self.cli=tuple(cli);self.base_url=base_url
        self.cache_policy=CachePolicy('claude-code','Anthropic via Claude Code (CLAUDE_PLAN subscription)',model_id=model_id,enforce_qualification=False)
        self.scratch=Path(scratch or tempfile.mkdtemp(prefix='bench-claude-code-'));self.scratch.mkdir(parents=True,exist_ok=True)
        self.reasoning_effort=effort;self.attempts=[];self.requests=0;self.noise_lines=0;self.subscription_events=[]
        self.cwd=Path(cwd) if cwd else self.scratch/'cwd'   # shown to Claude in Claude Code's Environment block: keep it neutral and constant
        self._proc=None;self._root=None;self._conversation=None;self._outstanding=[];self._seq=0;self._buffer='';self._spec_names=set()

    # ------------------------------------------------------------------ public interface
    def __call__(self,messages:list,tools:list,max_tokens:int,seconds:float)->dict:
        setup_begin(self)
        deadline=time.monotonic()+seconds
        if self._continues(messages):self._deliver_tool_results(messages,deadline)
        else:self._start(messages,tools,max_tokens)
        reply=self._read_reply(deadline)
        choice=reply['choices'][0];calls=choice['message'].get('tool_calls') or []
        if choice['finish_reason']!='tool_calls' or not calls or not all(c['function']['name'] in self._spec_names for c in calls):
            # Claude Code would continue on its own (max_tokens continuation, unknown-tool error result): stop it now.
            self.close();return reply
        self._conversation=copy.deepcopy(messages)+[choice['message']]
        self._outstanding=[c['id'] for c in calls]
        return reply

    def billing_snapshot(self)->list:return copy.deepcopy(self.attempts)

    def close(self)->None:
        if self._proc is not None:
            try:os.killpg(self._proc.pid,signal.SIGKILL)   # whole group (CLI + MCP server) at once: no tool result is ever returned
            except ProcessLookupError:pass
            try:self._proc.wait(10)
            except subprocess.TimeoutExpired:pass
        if self._proc is not None and self._proc.stdout and not self._proc.stdout.closed:self._proc.stdout.close()
        self._proc=None;self._conversation=None;self._outstanding=[];self._buffer=''
        for leftover in (self.scratch/'tmp').glob('claude-auto*'):leftover.unlink(missing_ok=True)   # tee file of a killed wrapper

    def __del__(self):
        try:self.close()
        except Exception:pass

    # ------------------------------------------------------------------ conversation plumbing
    def _continues(self,messages:list)->bool:
        """True when ``messages`` is the previous request + our reply + one tool result per outstanding call."""
        if self._proc is None or self._proc.poll() is not None or self._conversation is None or not self._outstanding:return False
        known=len(self._conversation)
        if messages[:known]!=self._conversation:return False
        tail=messages[known:]
        return [m.get('role') for m in tail]==['tool']*len(self._outstanding) and [m.get('tool_call_id') for m in tail]==self._outstanding

    @setup_prepare('CLI filesystem and process bootstrap', wait_for_init=True)
    def _start(self,messages:list,tools:list,max_tokens:int)->None:
        self.close()
        user=messages[1].get('content') if len(messages)==2 else None
        blocks=isinstance(user,list) and all(isinstance(b,dict) and b.get('type')=='text' and isinstance(b.get('text'),str) and set(b)<={'type','text'} for b in user)
        if [m.get('role') for m in messages]!=['system','user'] or not isinstance(messages[0].get('content'),str) or not (isinstance(user,str) or blocks):
            raise ValueError('Claude Code transport starts conversations from exactly [system, user] with text or text blocks')
        self._root=Path(tempfile.mkdtemp(prefix='turn-',dir=self.scratch));self._seq=0
        specs=[{'name':t['function']['name'],'description':t['function'].get('description',''),'parameters':t['function'].get('parameters')} for t in tools]
        self._spec_names={s['name'] for s in specs}
        (self._root/'spec.json').write_text(json.dumps({'tools':specs,'harness_pid':os.getpid(),'wait_seconds':MCP_WAIT_SECONDS}))
        (self._root/'system.txt').write_text(messages[0]['content'])
        (self._root/'mcp.json').write_text(json.dumps({'mcpServers':{'bench':{'type':'stdio','command':sys.executable,
                                                                               'args':['-I',str(MCP_SERVER),str(self._root)]}}}))
        work=self.cwd;work.mkdir(parents=True,exist_ok=True)   # constant cwd keeps the Environment block (and cache) stable
        env={k:v for k,v in os.environ.items() if k not in STRIP_ENV and not k.startswith(STRIP_PREFIXES)}
        env.update(ENV);env['CLAUDE_CODE_MAX_OUTPUT_TOKENS']=str(max_tokens)
        temporary=self.scratch/'tmp';temporary.mkdir(exist_ok=True);env['TMPDIR']=str(temporary)   # wrapper tee files stay in our scratch
        if self.base_url:env['ANTHROPIC_BASE_URL']=self.base_url   # tests: local scripted endpoint only
        command=[*self.cli,'-p','--model',self.model,'--system-prompt-file',str(self._root/'system.txt'),'--tools','',
                 '--mcp-config',str(self._root/'mcp.json'),'--strict-mcp-config','--setting-sources','','--disable-slash-commands',
                 '--no-session-persistence','--effort',self.reasoning_effort or 'low','--output-format','stream-json','--verbose',
                 '--include-partial-messages',*(['--input-format','stream-json'] if blocks else []),'--permission-mode','bypassPermissions','--allowedTools',','.join(PREFIX+s['name'] for s in specs)]
        self._proc=subprocess.Popen(command,cwd=work,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                    text=True,start_new_session=True)
        if blocks:   # observation window: the same text blocks, unflattened, so prior frames stay byte-identical
            # Mark only the last block (same rule as the API path); Claude Code keeps it (4 breakpoints total).
            content=[dict(b) for b in user];content[cache_block_index(content)]['cache_control']={'type':'ephemeral','ttl':'1h'}
            self._proc.stdin.write(json.dumps({'type':'user','message':{'role':'user','content':content}})+'\n')
        else:self._proc.stdin.write(user)
        self._proc.stdin.close()

    def _deliver_tool_results(self,messages:list,deadline:float)->None:
        tail=messages[len(self._conversation):];calls={c['id']:c for c in self._conversation[-1].get('tool_calls') or []}
        for message in tail:
            if len(message['content'].encode())>TOOL_RESULT_LIMIT_BYTES:
                self.close();raise ToolResultTooLarge(f'tool result over {TOOL_RESULT_LIMIT_BYTES} bytes cannot reach Claude Code verbatim')
            call=calls[message['tool_call_id']];pending=self._root/'pending'/f'{self._seq}.json'
            while not pending.exists():
                if time.monotonic()>=deadline:self.close();raise TimeoutError('Claude Code did not issue the tool call')
                if self._proc.poll() is not None:self.close();raise RuntimeError('Claude Code exited before the tool call')
                time.sleep(.02)
            issued=json.loads(pending.read_text())
            if issued['name']!=call['function']['name'] or issued['arguments']!=json.loads(call['function']['arguments']):
                self.close();raise RuntimeError('tool call order differs between Claude Code and the session')
            done=self._root/'done'/f'{self._seq}.json';temporary=done.with_suffix('.tmp')
            temporary.write_text(json.dumps({'text':message['content']}));os.replace(temporary,done);self._seq+=1

    def _events(self,deadline:float):
        while True:
            while '\n' not in self._buffer:
                remaining=setup_deadline(self,deadline)-time.monotonic()
                if remaining<=0:self.close();raise TimeoutError('Claude Code reply deadline')
                ready,_,_=select.select([self._proc.stdout],[],[],min(remaining,1.))
                if not ready:continue
                chunk=os.read(self._proc.stdout.fileno(),65536).decode()
                if not chunk:
                    try:code=self._proc.wait(5)
                    except subprocess.TimeoutExpired:code=None
                    self.close()
                    if code==75:raise SubscriptionPause('claude-auto: CLAUDE_PLAN account unavailable (exit 75)')
                    raise RuntimeError('Claude Code exited without a reply')
                self._buffer+=chunk
            line,self._buffer=self._buffer.split('\n',1)
            if not line.strip():continue
            try:event=json.loads(line)
            except ValueError:
                # claude-auto merges stderr into stdout (e.g. the CLI's unrecognized_model notice); never model output.
                if WRAPPER_PAUSE_TEXT in line:self.close();raise SubscriptionPause('claude-auto: CLAUDE_PLAN account unavailable')
                self.noise_lines+=1;continue
            yield event

    def _read_reply(self,deadline:float)->dict:
        start=None;blocks={};stop_reason=None;output=None;generation_seen=False
        try:
            for event in self._events(deadline):
                kind=event.get('type')
                if kind=='system' and event.get('subtype') in ('compact_boundary','auto_compact','compaction'):
                    self.close();raise RuntimeError('Claude Code compacted the benchmark prompt')
                if kind=='system' and event.get('subtype')=='init':
                    setup_finish(self)
                    servers={s.get('name'):s.get('status') for s in event.get('mcp_servers') or []}
                    if servers.get('bench')!='connected':self.close();raise RuntimeError('bench MCP server not connected')
                elif kind=='assistant':
                    generation_seen=generation_seen or bool((event.get('message') or {}).get('content'))
                    served=(event.get('message') or {}).get('model')
                    if served is not None and served!=self.model:self.close();raise RuntimeError('served model differs from the pinned model')
                elif kind=='result':
                    served=set((event.get('modelUsage') or {}).keys())
                    if served and served!={self.model}:self.close();raise RuntimeError('result lists a model other than the pinned model')
                    if event.get('is_error'):self.close();raise SubscriptionPause('claude code ended with an error result: '+str(event.get('subtype'))[:80])
                elif kind=='rate_limit_event':
                    info=event.get('rate_limit_info') or {}
                    status=info.get('status')
                    # These categorical fields contain no account identity/token.
                    # Retain an overage event even when it immediately pauses us.
                    def label(value):
                        return value if isinstance(value,str) and len(value)<=80 and all(c.isalnum()or c in '_-' for c in value) else None
                    record={'status':label(status),'isUsingOverage':info.get('isUsingOverage') if type(info.get('isUsingOverage'))is bool else None,
                            'overageStatus':label(info.get('overageStatus'))}
                    reset = info.get('resetsAt')
                    if type(reset) in (int, float) and 0 < reset < 10**12:
                        record['reset_at'] = reset
                    self.subscription_events.append(record)
                    if getattr(self,'on_subscription_event',None):self.on_subscription_event(record)
                    if info.get('isUsingOverage') is True:
                        self.close();raise SubscriptionPause('CLAUDE_PLAN paid overage is forbidden')
                    if status not in ALLOWED_RATE_STATUS:
                        self.close();raise SubscriptionPause(getattr(self,'account_label','CLAUDE_PLAN')+' rate limit',pre_generation=status in ('rejected','rate_limited') and not generation_seen,generated=generation_seen,reset_at=info.get('resetsAt'))
                elif kind=='stream_event':
                    raw=event.get('event') or {};name=raw.get('type')
                    if name=='message_start':start=raw['message'];generation_seen=True
                    elif name=='content_block_start':blocks[raw['index']]={'block':copy.deepcopy(raw['content_block']),'json':''}
                    elif name=='content_block_delta':
                        delta=raw['delta'];entry=blocks[raw['index']]
                        if delta.get('type')=='text_delta':entry['block']['text']=entry['block'].get('text','')+delta['text']
                        elif delta.get('type')=='input_json_delta':entry['json']+=delta.get('partial_json','')
                    elif name=='message_delta':stop_reason=(raw.get('delta') or {}).get('stop_reason');output=(raw.get('usage') or {}).get('output_tokens')
                    elif name=='message_stop':
                        if start is None or output is None:self.close();raise RuntimeError('incomplete Claude Code stream')
                        return self._reply(start,[blocks[i] for i in sorted(blocks)],stop_reason,output)

        except SubscriptionPause as pause:
            if generation_seen or start is not None or blocks:
                pause.generated=True;pause.pre_generation=False
            raise

    def _reply(self,start:dict,blocks:list,stop_reason:str|None,output:int)->dict:
        if start.get('model')!=self.model:
            self.close();raise RuntimeError('served model differs from the pinned model')   # no silent fallback
        text='';calls=[]
        for entry in blocks:
            block=entry['block']
            if block['type']=='text':text+=block.get('text','')
            elif block['type']=='tool_use':
                name=block['name'];arguments=entry['json'] or json.dumps(block.get('input') or {})
                # Only exposed names map back; anything else stays visibly invalid for classify_reply.
                mapped=(name if name in self._spec_names else name[len(PREFIX):] if name.startswith(PREFIX) and name[len(PREFIX):] in self._spec_names else 'unexposed:'+name)
                calls.append({'id':block['id'],'type':'function','function':{'name':mapped,'arguments':arguments}})
        base=start.get('usage') or {};read=base.get('cache_read_input_tokens') or 0;write=base.get('cache_creation_input_tokens') or 0
        usage={'prompt_tokens':(base.get('input_tokens') or 0)+read+write,'completion_tokens':output,
               'prompt_tokens_details':{'cached_tokens':read,'cache_write_tokens':write},'cost':'0'}
        self.requests+=1
        self.attempts.append({'state':'success','charged_usd':'0','reservation_usd':'0','generation_id':start.get('id'),'usage':usage,
                              'transport':'claude_code_subscription','served_model':start.get('model')})
        message={'role':'assistant','content':text or None}
        if calls:message['tool_calls']=calls
        return {'id':start.get('id'),'provider':'Anthropic (Claude Code subscription)','model':self.model,
                'choices':[{'message':message,'finish_reason':FINISH.get(stop_reason,stop_reason)}],'usage':usage}
