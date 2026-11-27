"""Neutral GPT transport through the admitted GPT_PLAN Codex subscription lane.

Use gpt_plan_lane(): private0700 CODEX_HOME, bench-only config/catalog, and auth.json
SYMLINKED to the existing GPT_PLAN login. Never copy/refresh/login or use PRIMARY/API.
Every request is the same full-book [system,user] packet plus common dynamic
bench tools. Medium effort; the common65536 reply ceiling is post-hoc because
Codex does not expose an output-token request cap. These API differences and
schema normalization are disclosed in CODEX-GPT_PLAN-LANE.md.
"""
from __future__ import annotations
from .setup_clock import begin_call as setup_begin, setup_phase, deadline as setup_deadline
import base64
from collections import deque
import copy
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import tempfile
import threading
import time

from .budget import BudgetHold
from .cache_policy import CachePolicy

CODEX=('codex',)
AUTH_SOURCE=Path.home()/'.codex'/'auth.json'
MODELS_CACHE=Path.home()/'.codex'/'models_cache.json'
REFRESH_PLACEHOLDER='disabled-by-polytopia-bench'
TOKEN_MARGIN_SECONDS=3600            # pause rather than start a game on a token about to expire
QUOTA_PAUSE_PERCENT=97               # infra22:33: pause at97% in ANY supplied plan window
STRIP_PREFIXES=('CODEX','OPENAI','OPENROUTER','ANTHROPIC','CLAUDE')
FEATURES_OFF=('code_mode','code_mode_host','multi_agent','multi_agent_v2','current_time_reminder','sleep_tool','skill_search',
              'plugins','apps','goals','image_generation','browser_use','browser_use_external','computer_use','in_app_browser',
              'tool_suggest','shell_tool','unified_exec','view_image','hooks','workspace_dependencies','realtime_conversation',
              'memories','mentions_v2','shell_snapshot')
CATALOG_DROP=('tool_mode','multi_agent_version','multi_agent_reasoning_effort')
TRUNCATION_TOKENS=200_000            # far above the common 40,000-byte tool-result bound: results reach the model verbatim
RAW_ITEMS=('message','reasoning','function_call','function_call_output')   # anything else is a Codex tool outside the bench
RPC_EVENT_LIMIT=4096
RPC_EVENT_BYTES=16*1024**2
FOREIGN_ITEMS=('commandExecution','fileChange','mcpToolCall','webSearch','imageGeneration','collabAgentToolCall','contextCompaction','imageView')

class SubscriptionPause(BudgetHold):
    """Codex quota, rate limit or login not usable now: pause (never a loss), resume later."""
    pause_series=True

def model_slug(model_id:str)->str:
    return model_id.split('/',1)[1] if model_id.startswith('openai/') else model_id

def config_toml(*,base_url:str|None=None,catalog:Path)->str:
    lines=['approval_policy = "never"','sandbox_mode = "read-only"','web_search = "disabled"','model_reasoning_summary = "none"',
           'project_doc_max_bytes = 0','project_doc_fallback_filenames = []','include_permissions_instructions = false',
           'include_apps_instructions = false','include_collaboration_mode_instructions = false','include_environment_context = false',
           'check_for_update_on_startup = false','cli_auth_credentials_store = "file"','model_auto_compact_token_limit = 100000000',
           f'model_catalog_json = {json.dumps(str(catalog))}']
    if base_url:   # tests: scripted local endpoint, dummy key, no login involved
        lines+=['model_provider = "bench_fake"','[model_providers.bench_fake]','name = "bench_fake"',f'base_url = {json.dumps(base_url)}',
                'wire_api = "responses"','env_key = "BENCH_FAKE_KEY"','request_max_retries = 0','stream_max_retries = 0']
    lines+=['[history]','persistence = "none"','[analytics]','enabled = false','[skills]','include_instructions = false',
            '[skills.bundled]','enabled = false','[tools.experimental_request_user_input]','enabled = false','[features]']
    lines+=[f'{name} = false' for name in FEATURES_OFF]
    return '\n'.join(lines)+'\n'

GPT_PLAN_HOME=Path.home()/'.codex-plan'   # GPT plan lane: a separate Codex home, never the default one; never codex login

def gpt_plan_lane(model_id:str,**options)->'CodexAppServerModel':
    """The admitted GPT plan lane (infra 22:14): GPT_PLAN account only, a clean bench CODEX_HOME (no AGENTS.md, skills, MCP,
    memories or plugins; bench config_toml), auth.json a symlink to the GPT_PLAN login (no login, no copy), GPT_PLAN model catalog.
    Measured 2026-11-12 on codex-cli 0.163: no -c override or thread/start field suppresses CODEX_HOME/AGENTS.md, so
    running inside the GPT_PLAN home itself is not neutral; this is the only per-run configuration that is."""
    options.setdefault('models_cache',GPT_PLAN_HOME/'models_cache.json')
    return CodexAppServerModel(model_id,link_auth=GPT_PLAN_HOME/'auth.json',**options)

def config_overrides(*,base_url:str|None=None,catalog:Path)->list[str]:
    """The same isolation as config_toml, as ``-c`` overrides on top of an existing CODEX_HOME (GPT_PLAN mode). They replace
    every bench-relevant key of that home's own config (model, effort, sandbox, notify, features, instructions)."""
    values={'approval_policy':'"never"','sandbox_mode':'"read-only"','web_search':'"disabled"','model_reasoning_summary':'"none"',
            'model_verbosity':'"medium"','notify':'[]','project_doc_max_bytes':'0','project_doc_fallback_filenames':'[]',
            'include_permissions_instructions':'false','include_apps_instructions':'false','include_collaboration_mode_instructions':'false',
            'include_environment_context':'false','check_for_update_on_startup':'false','model_auto_compact_token_limit':'100000000',
            'model_catalog_json':json.dumps(str(catalog)),'history.persistence':'"none"','analytics.enabled':'false',
            'skills.include_instructions':'false','skills.bundled.enabled':'false','tools.experimental_request_user_input.enabled':'false',
            'service_tier':'"default"'}
    if base_url:
        values.update({'model_provider':'"bench_fake"','model_providers.bench_fake.name':'"bench_fake"','model_providers.bench_fake.base_url':json.dumps(base_url),
                       'model_providers.bench_fake.wire_api':'"responses"','model_providers.bench_fake.env_key':'"BENCH_FAKE_KEY"',
                       'model_providers.bench_fake.request_max_retries':'0','model_providers.bench_fake.stream_max_retries':'0'})
    values.update({f'features.{name}':'false' for name in FEATURES_OFF})
    return [item for key,value in values.items() for item in ('-c',f'{key}={value}')]

def catalog_entry(slug:str,cache:Path=MODELS_CACHE)->dict:
    entries=[m for m in json.loads(Path(cache).read_text()).get('models',[]) if m.get('slug')==slug]
    if not entries:raise SubscriptionPause(f'{slug} is not in the Codex model catalog of this account')
    entry=copy.deepcopy(entries[0])
    for key in CATALOG_DROP:entry.pop(key,None)
    entry.update(experimental_supported_tools=[],use_responses_lite=False,support_verbosity=False,
                 truncation_policy={'mode':'tokens','limit':TRUNCATION_TOKENS})
    return entry

def token_seconds_left(auth:dict)->float:
    payload=auth['tokens']['access_token'].split('.')[1];payload+='='*(-len(payload)%4)
    return json.loads(base64.urlsafe_b64decode(payload))['exp']-time.time()

class CodexAppServerModel:
    enabled=True
    subscription_transport=True

    def __init__(self,model_id:str,*,shared_budget=None,codex:tuple=CODEX,base_url:str|None=None,scratch:Path|None=None,
                 effort:str='medium',cwd:Path|None=None,auth_source:Path=AUTH_SOURCE,models_cache:Path=MODELS_CACHE,
                 quota_pause_percent:float=QUOTA_PAUSE_PERCENT,codex_home:Path|None=None,link_auth:Path|None=None):
        self.model=model_slug(model_id);self.shared_budget=shared_budget;self.codex=tuple(codex);self.base_url=base_url
        self.enabled=base_url is None   # a scripted local endpoint is a fake model: no subscription request is possible
        self.cache_policy=CachePolicy('codex-app-server','OpenAI via Codex app-server (ChatGPT subscription)',model_id=self.model,enforce_qualification=False)
        self.scratch=Path(scratch or tempfile.mkdtemp(prefix='bench-codex-'));self.scratch.mkdir(parents=True,exist_ok=True)
        self.cwd=Path(cwd) if cwd else self.scratch/'cwd'
        self.reasoning_effort=effort;self.auth_source=Path(auth_source);self.models_cache=Path(models_cache);self.quota_pause_percent=quota_pause_percent
        self.attempts=[];self.requests=0;self.transport_retries=0;self.extra_backend_requests=0;self.available_models=None;self.rate_limits=None;self.catalog_sha=None
        self._proc=None;self._queue=None;self._rpc=0;self._home=None
        # infra 22:14 lane: clean bench home whose auth.json is a SYMLINK to the GPT_PLAN login (never copied, never refreshed by the bench).
        self.link_auth=None if link_auth is None else Path(link_auth);self._auth_digest=None;self.auth_integrity=[]
        # GPT_PLAN mode: run in that existing CODEX_HOME (its own login, never copied); bench isolation via -c overrides.
        self.codex_home=None if codex_home is None else Path(codex_home)
        if self.codex_home is not None and models_cache==MODELS_CACHE:self.models_cache=self.codex_home/'models_cache.json'
        self._thread=None;self._turn=None;self._conversation=None;self._outstanding=[];self._pending={};self._spec_names=set()
        self._event_backlog=deque();self._event_backlog_bytes=0;self._public_call=False
        self._retry_target=None;self._cleanup_notifications=0

    # ------------------------------------------------------------------ public interface
    def __call__(self,messages:list,tools:list,max_tokens:int,seconds:float)->dict:
        setup_begin(self)
        deadline=time.monotonic()+seconds
        self._begin_retry_audit();self._public_call=True
        try:
            if self._continues(messages):self._deliver_tool_results(messages)
            else:self._start(messages,tools)
            reply=self._read_reply(setup_deadline(self,deadline),max_tokens)
        finally:self._public_call=False
        choice=reply['choices'][0];calls=choice['message'].get('tool_calls') or []
        if choice['finish_reason']!='tool_calls' or not calls or not all(c['function']['name'] in self._spec_names for c in calls):
            self._end_turn();return reply
        self._conversation=copy.deepcopy(messages)+[choice['message']]
        self._outstanding=[c['id'] for c in calls]
        return reply

    def billing_snapshot(self)->list:return copy.deepcopy(self.attempts)

    def close(self)->None:
        assert self._home is None or self.codex_home is None or Path(self._home)!=self.codex_home   # never remove a real Codex home
        try:self._end_turn()
        except Exception:pass
        self._abort_process()
        if self._home is not None and self.link_auth is not None:
            intact=self._check_link()
            unchanged=self.auth_integrity[-1]['login_unchanged']
            if not intact or not unchanged:
                kept=Path(str(self._home)+'-auth-replaced');os.rename(self._home,kept);self._home=None   # keep any rotated login; never delete it
                raise SubscriptionPause(f'Codex auth link or owner login changed; kept {kept} for the owner, lane paused')
        if self._home is not None:shutil.rmtree(self._home,ignore_errors=True)   # removes only the scratch home/symlink, never its login target
        self._home=None

    def __del__(self):
        try:self.close()
        except Exception:pass

    def _abort_process(self)->None:
        """Kill this owned app-server without another interrupt RPC or recursive close."""
        proc=self._proc;self._proc=None;self._queue=None
        if proc is None:return
        try:os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        try:proc.wait(10)
        except subprocess.TimeoutExpired:pass
        for stream in (proc.stdin,proc.stdout):
            try:stream.close()
            except (OSError,ValueError):pass

    def _check_link(self)->bool:
        """True while auth.json is still our symlink to the GPT_PLAN login. Records whether that login changed during the game."""
        link=self._home/'auth.json'
        intact=link.is_symlink() and Path(os.readlink(link))==self.link_auth
        digest=hashlib.sha256(self.link_auth.read_bytes()).hexdigest() if self.link_auth.exists() else None
        self.auth_integrity.append({'symlink_intact':intact,'login_unchanged':digest==self._auth_digest})
        return intact

    # ------------------------------------------------------------------ app-server process
    def _launch(self)->None:
        if self.codex_home is not None:return self._launch_in_home()
        if self.base_url is None and self.link_auth is None:
            raise SubscriptionPause('copied-auth lane retired: use gpt_plan_lane; no PRIMARY auth read')
        self._home=Path(tempfile.mkdtemp(prefix='codex-home-',dir=self.scratch));os.chmod(self._home,0o700)
        catalog=self._home/'catalog.json'
        entry=catalog_entry(self.model,self.models_cache)
        catalog.write_text(json.dumps({'models':[entry]}))
        self.catalog_sha=hashlib.sha256(json.dumps(entry,sort_keys=True).encode()).hexdigest()
        (self._home/'config.toml').write_text(config_toml(base_url=self.base_url,catalog=catalog))
        env={k:v for k,v in os.environ.items() if not k.startswith(STRIP_PREFIXES)}
        env['CODEX_HOME']=str(self._home)
        if self.base_url:env['BENCH_FAKE_KEY']='fake-local-endpoint'
        else:
            auth=json.loads((self.link_auth or self.auth_source).read_text())
            if auth.get('auth_mode')!='chatgpt' or not (auth.get('tokens') or {}).get('access_token'):
                raise SubscriptionPause('Codex is not logged in with ChatGPT on this machine (never run codex login from the bench)')
            if token_seconds_left(auth)<TOKEN_MARGIN_SECONDS:raise SubscriptionPause('Codex access token near expiry; wait for Codex to refresh it')
            del auth
        if self.link_auth is not None:
            os.symlink(self.link_auth,self._home/'auth.json')   # no copy: the GPT_PLAN login file itself, read by Codex only
            self._auth_digest=hashlib.sha256(self.link_auth.read_bytes()).hexdigest()
        elif not self.base_url:
            raise SubscriptionPause('copied-auth lane retired (infra 22:14): use gpt_plan_lane(), a clean home linked to the GPT_PLAN login')
        self.cwd.mkdir(parents=True,exist_ok=True)
        self._proc=subprocess.Popen([*self.codex,'app-server'],cwd=self.cwd,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL,text=True,bufsize=1,start_new_session=True)
        if getattr(self,'on_process_started',None):self.on_process_started(self._proc) # owned PID escrow before any server RPC
        self._queue=queue.Queue();threading.Thread(target=self._reader,args=(self._proc,self._queue),daemon=True).start()
        self._request('initialize',{'clientInfo':{'name':'polytopia-bench','version':'1'},'capabilities':{'experimentalApi':True}})
        self._send({'jsonrpc':'2.0','method':'initialized'})
        listed=self._request('model/list',{})
        self.available_models=[m.get('id') for m in listed.get('data',[])]
        if self.model not in self.available_models:raise SubscriptionPause(f'{self.model} not offered to this Codex account')
        if not self.base_url:self._check_quota(self._request('account/rateLimits/read',{}))

    def _launch_in_home(self)->None:
        """GPT_PLAN mode. The login stays in that home and is only read (mode and expiry); the bench never copies, refreshes or
        rewrites it. The access token must outlive the game by TOKEN_MARGIN_SECONDS, so Codex has no reason to refresh."""
        # Codex always injects CODEX_HOME/AGENTS.md (and AGENTS.override.md) as a user message; no config switch turns it
        # off (measured 2026-11-12: 9,240 bytes of the owner's agent instructions in every request). That would make
        # the prompt differ from the API lane and leak private text, so this mode refuses such a home (fail closed).
        for name in ('AGENTS.md','AGENTS.override.md'):
            if (self.codex_home/name).exists():raise SubscriptionPause(f'{self.codex_home} has {name}: Codex would add it to every prompt; not a fair lane')
        work=Path(tempfile.mkdtemp(prefix='codex-gpt_plan-',dir=self.scratch));catalog=work/'catalog.json'
        entry=catalog_entry(self.model,self.models_cache);catalog.write_text(json.dumps({'models':[entry]}))
        self.catalog_sha=hashlib.sha256(json.dumps(entry,sort_keys=True).encode()).hexdigest()
        env={k:v for k,v in os.environ.items() if not k.startswith(STRIP_PREFIXES)}
        env['CODEX_HOME']=str(self.codex_home)
        if self.base_url:env['BENCH_FAKE_KEY']='fake-local-endpoint'
        else:
            auth=json.loads((self.codex_home/'auth.json').read_text())
            if auth.get('auth_mode')!='chatgpt' or not (auth.get('tokens') or {}).get('access_token'):
                raise SubscriptionPause('the GPT_PLAN Codex home is not logged in with ChatGPT (never run codex login from the bench)')
            if token_seconds_left(auth)<TOKEN_MARGIN_SECONDS:raise SubscriptionPause('GPT_PLAN access token near expiry; wait for its own refresh')
            del auth
        self.cwd.mkdir(parents=True,exist_ok=True)
        import re
        servers=re.findall(r'^\[mcp_servers\.([A-Za-z0-9_-]+)\]',(self.codex_home/'config.toml').read_text(),re.M) if (self.codex_home/'config.toml').exists() else []
        disable=[x for name in servers for x in ('-c',f'mcp_servers.{name}.enabled=false')]   # never start that home's MCP servers
        self._proc=subprocess.Popen([*self.codex,'app-server',*config_overrides(base_url=self.base_url,catalog=catalog),*disable],cwd=self.cwd,env=env,
                                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,bufsize=1,start_new_session=True)
        if getattr(self,'on_process_started',None):self.on_process_started(self._proc) # owned PID escrow before any server RPC
        self._queue=queue.Queue();threading.Thread(target=self._reader,args=(self._proc,self._queue),daemon=True).start()
        self._request('initialize',{'clientInfo':{'name':'polytopia-bench','version':'1'},'capabilities':{'experimentalApi':True}})
        self._send({'jsonrpc':'2.0','method':'initialized'})
        listed=self._request('model/list',{})
        self.available_models=[m.get('id') for m in listed.get('data',[])]
        if self.model not in self.available_models:raise SubscriptionPause(f'{self.model} not offered to this Codex account')
        if not self.base_url:self._check_quota(self._request('account/rateLimits/read',{}))

    @staticmethod
    def _reader(proc,sink):
        for line in proc.stdout:
            try:sink.put(json.loads(line))
            except ValueError:pass
        sink.put(None)

    def _send(self,message:dict)->None:
        self._proc.stdin.write(json.dumps(message)+'\n');self._proc.stdin.flush()

    def _next(self,deadline:float,*,raw_only:bool=False)->dict:
        while True:
            remaining=deadline-time.monotonic()
            if remaining<=0:self._abort_process();raise TimeoutError('Codex reply deadline')
            if not raw_only and self._event_backlog:
                message,size=self._event_backlog.popleft();self._event_backlog_bytes-=size
                return message
            try:message=self._queue.get(timeout=min(remaining,1.))
            except queue.Empty:continue
            if message is None:self._abort_process();raise RuntimeError('Codex app-server exited')
            return message

    def _request(self,method:str,params:dict,seconds:float=120)->dict:
        self._rpc+=1;ident=f'bench-{self._rpc}';self._send({'jsonrpc':'2.0','id':ident,'method':method,'params':params})
        deadline=time.monotonic()+seconds
        while True:
            # A pending RPC must not cycle previously deferred notifications.
            message=self._next(deadline,raw_only=True)
            if message.get('id')==ident and 'method' not in message:
                if 'error' in message:raise RuntimeError('Codex RPC failed; response omitted from logs')
                return message.get('result') or {}
            if self._relevant_notification(message.get('method')):
                size=len(json.dumps(message,ensure_ascii=False,separators=(',',':')).encode())
                if len(self._event_backlog)>=RPC_EVENT_LIMIT or self._event_backlog_bytes+size>RPC_EVENT_BYTES:
                    self._abort_process();raise SubscriptionPause('Codex bounded RPC notification backlog exceeded')
                self._event_backlog.append((message,size));self._event_backlog_bytes+=size
            else:self._observe(message)

    @staticmethod
    def _relevant_notification(method):
        return isinstance(method,str)and(method=='error'or method.startswith(('rawResponse/','rawResponseItem/','item/'))
            or method in('turn/started','turn/completed','model/rerouted'))

    def _begin_retry_audit(self):
        from .codex_retry import RetryAudit
        self._retry_audit=RetryAudit(self.requests+1);self._retry_lifetime_before=self.transport_retries
        self._retry_target=None;self._cleanup_before=self._cleanup_notifications

    def _event_is_current(self,method,params):
        if not self._relevant_notification(method):return True
        thread=params.get('threadId');turn=params.get('turnId')
        if method in('turn/started','turn/completed'):
            value=params.get('turn');turn=value.get('id')if isinstance(value,dict)else None
        if not isinstance(thread,str)or not thread or not isinstance(turn,str)or not turn:
            self._retry_audit.identity_failure=True
            runtime=getattr(self,'full_runtime',None)
            if runtime is not None:runtime.log({'type':'codex_event_identity_failure','model':self.full_row['id'],
                'thread_present':isinstance(thread,str)and bool(thread),'turn_present':isinstance(turn,str)and bool(turn)})
            self._abort_process();raise SubscriptionPause('Codex event lacks required thread/turn identity')
        if(thread,turn)!=self._retry_target:
            self._retry_audit.foreign_notifications=min(RPC_EVENT_LIMIT,self._retry_audit.foreign_notifications+1)
            return False
        return True

    def _observe(self,message:dict)->None:
        """Bookkeeping notifications that may arrive while waiting for an RPC reply."""
        method=message.get('method');params=message.get('params') or {}
        if method=='account/rateLimits/updated':self.rate_limits=params
        elif method=='turn/completed' and params.get('threadId')==self._thread and isinstance(params.get('turn'),dict) and params['turn'].get('id')==self._turn:self._turn_done=True

    def _check_quota(self,limits:dict)->None:
        self.rate_limits=limits
        windows=limits.get('rateLimits')
        if windows is None:windows={}
        if not isinstance(windows,dict):raise SubscriptionPause('Codex quota windows unavailable')
        if limits.get('ordinaryUsageAllowed') is False or windows.get('rateLimitReachedType'):
            raise SubscriptionPause('Codex usage limit reached')
        for label in ('primary','secondary'):
            if label not in windows or windows[label] is None:continue
            window=windows[label]
            value=window.get('usedPercent') if isinstance(window,dict) else None
            if type(value) not in (int,float) or not 0<=value<=100:
                raise SubscriptionPause(f'Codex {label} window usage unavailable')
            if value>=self.quota_pause_percent:
                raise SubscriptionPause(f'Codex {label} window {value}% used (pause at {self.quota_pause_percent}%)')

    # ------------------------------------------------------------------ conversation plumbing
    def _continues(self,messages:list)->bool:
        if self._proc is None or self._proc.poll() is not None or self._conversation is None or not self._outstanding:return False
        known=len(self._conversation)
        if messages[:known]!=self._conversation:return False
        tail=messages[known:]
        return [m.get('role') for m in tail]==['tool']*len(self._outstanding) and [m.get('tool_call_id') for m in tail]==self._outstanding

    def _start(self,messages:list,tools:list)->None:
        with setup_phase(self, 'CLI initialization and tool registration before turn request'):
            self._end_turn()
            user=messages[1].get('content') if len(messages)==2 else None
            blocks=isinstance(user,list) and all(isinstance(b,dict) and b.get('type')=='text' and isinstance(b.get('text'),str) and set(b)<={'type','text','cache_control'} for b in user)
            if [m.get('role') for m in messages]!=['system','user'] or not isinstance(messages[0].get('content'),str) or not (isinstance(user,str) or blocks):
                raise ValueError('Codex transport starts conversations from exactly [system, user] with text or text blocks')
            if self._proc is None or self._proc.poll() is not None:self.close();self._launch()
            elif not self.base_url and self.rate_limits:self._check_quota(self.rate_limits)
            specs=[{'type':'function','name':t['function']['name'],'description':t['function'].get('description',''),
                    'inputSchema':t['function'].get('parameters') or {'type':'object'}} for t in tools]
            self._spec_names={s['name'] for s in specs}
            started=self._request('thread/start',{'model':self.model,'cwd':str(self.cwd),'ephemeral':True,'environments':[],'sandbox':'read-only',
                                                  'approvalPolicy':'never','baseInstructions':messages[0]['content'],'dynamicTools':specs,'experimentalRawEvents':True})
            thread=started.get('thread') or {}
            if started.get('model',self.model)!=self.model:self.close();raise RuntimeError('Codex thread model differs from the pinned model')
            self._thread=thread['id']
            inputs=[{'type':'text','text':b['text']} for b in user] if blocks else [{'type':'text','text':user}]
        turn=self._request('turn/start',{'threadId':self._thread,'input':inputs,'model':self.model,'effort':self.reasoning_effort,'summary':'none'})
        self._turn=(turn.get('turn') or {}).get('id')

    def _deliver_tool_results(self,messages:list)->None:
        for message in messages[len(self._conversation):]:
            ident=self._pending.pop(message['tool_call_id'])
            self._send({'jsonrpc':'2.0','id':ident,'result':{'contentItems':[{'type':'inputText','text':message['content']}],'success':True}})
        self._conversation=None;self._outstanding=[]

    def _end_turn(self)->None:
        """Interrupt an unfinished Codex turn while its tool calls are unanswered: no further model request."""
        if self._proc is not None and self._proc.poll() is None and self._thread and self._turn:
            try:
                self._request('turn/interrupt',{'threadId':self._thread,'turnId':self._turn},seconds=60)
                deadline=time.monotonic()+60
                while not self._turn_done:
                    message=self._next(deadline)
                    params=message.get('params')or{}
                    if(message.get('method')=='turn/completed'and params.get('threadId')==self._thread
                            and isinstance(params.get('turn'),dict)and params['turn'].get('id')==self._turn):break
                    if self._relevant_notification(message.get('method')):
                        self._cleanup_notifications=min(RPC_EVENT_LIMIT,self._cleanup_notifications+1)
                    self._answer_unexpected(message)
            except (TimeoutError,RuntimeError):self._abort_process()
        self._thread=None;self._turn=None;self._conversation=None;self._outstanding=[];self._pending={};self._turn_done=False

    _turn_done=False

    def _answer_unexpected(self,message:dict)->bool:
        """Decline any server request other than our own tool calls (approvals, user input, elicitation)."""
        if 'id' in message and 'method' in message and message['method']!='item/tool/call':
            self._send({'jsonrpc':'2.0','id':message['id'],'error':{'code':-32601,'message':'not available in the benchmark'}});return True
        self._observe(message);return False

    def _read_reply(self,deadline:float,max_tokens:int)->dict:
        calls=[];raw_calls=[];text='';usage=None;response_id=None;started=time.monotonic();self._turn_done=False
        if not self._public_call:self._begin_retry_audit()
        audit=self._retry_audit
        if not isinstance(self._thread,str)or not self._thread or not isinstance(self._turn,str)or not self._turn:
            self._abort_process();raise SubscriptionPause('Codex requested thread/turn identity unavailable')
        self._retry_target=(self._thread,self._turn);audit.bind(*self._retry_target)
        ready=False;tail_events=0;tail_bytes=0;foreign_tools=False
        while True:
            if ready:
                if time.monotonic()>=deadline:self._abort_process();raise TimeoutError('Codex reply deadline')
                # Drain notifications already received, never wait for future
                # model activity once a complete reply is available.
                if self._event_backlog:message=self._next(deadline)
                else:
                    try:message=self._queue.get_nowait()
                    except queue.Empty:break
                    if message is None:self._abort_process();raise RuntimeError('Codex app-server exited')
                tail_events+=1
                tail_bytes+=len(json.dumps(message,ensure_ascii=False,separators=(',',':')).encode())
                if tail_events>RPC_EVENT_LIMIT or tail_bytes>RPC_EVENT_BYTES:
                    self._abort_process();raise SubscriptionPause('Codex bounded reply notification tail exceeded')
            else:message=self._next(deadline)
            method=message.get('method');params=message.get('params') or {}
            if not isinstance(params,dict):self._abort_process();raise SubscriptionPause('Codex notification parameters malformed')
            if not self._event_is_current(method,params):continue
            if method!='error':audit.observe(method or '',params)
            if 'id' in message and method=='item/tool/call':
                calls.append({'id':params['callId'],'type':'function','function':{'name':params['tool'] if params['tool'] in self._spec_names else 'unexposed:'+str(params['tool']),
                                                                                    'arguments':json.dumps(params.get('arguments'))}})
                self._pending[params['callId']]=message['id']
            elif self._answer_unexpected(message):
                self.close();raise RuntimeError(f'Codex asked for {method}: outside the benchmark tools')
            elif method=='item/completed':
                item=params.get('item') or {}
                if item.get('type')=='agentMessage':text+=item.get('text') or ''
                elif item.get('type') in FOREIGN_ITEMS:self.close();raise RuntimeError(f'Codex produced a {item.get("type")} item')
            elif method=='rawResponse/completed':usage=params.get('usage');response_id=params.get('responseId')   # before the tool call is dispatched
            elif method=='rawResponseItem/completed':
                item=params.get('item') or {}
                if item.get('type') not in RAW_ITEMS:self.close();raise RuntimeError(f'Codex produced a {item.get("type")} item')
                if item.get('type')=='function_call':raw_calls.append(item)
            elif method=='model/rerouted':self.close();raise RuntimeError('Codex rerouted the request to another model')
            elif method=='error':
                event=audit.error(params)
                if event['will_retry']:self.transport_retries+=1
                runtime=getattr(self,'full_runtime',None)
                if runtime is not None:runtime.log({'type':'codex_transport_retry','model':self.full_row['id'],'record':event})
                if not event['eligible']:
                    self._abort_process()
                    raise SubscriptionPause('Codex unqualified retry; sanitized evidence retained; no generated re-ask')
            elif method=='turn/completed':
                self._turn_done=True;status=(params.get('turn') or {}).get('status')
                if status!='completed':
                    error=json.dumps((params.get('turn') or {}).get('error') or {})[:200]
                    self.close();raise RuntimeError(f'Codex turn {status}: {error}')
                self._turn=None
            if not foreign_tools and usage is not None and any(c.get('name') not in self._spec_names for c in raw_calls):
                # Codex answers an unknown tool name itself and would continue: hand the reply back now; the caller interrupts.
                self.extra_backend_requests+=1;foreign_tools=True   # upper bound: possible follow-up request
                calls=[{'id':c.get('call_id'),'type':'function','function':{'name':c.get('name') if c.get('name') in self._spec_names else 'unexposed:'+str(c.get('name')),
                                                                          'arguments':c.get('arguments') or '{}'}} for c in raw_calls]
                ready=True
            if (calls and usage is not None and len(calls)>=len(raw_calls)) or self._turn_done:ready=True
        return self._reply(calls,text,usage,max_tokens,time.monotonic()-started,response_id)

    def _reply(self,calls:list,text:str,usage:dict|None,max_tokens:int,seconds:float,response_id:str|None)->dict:
        if usage is None:self.close();raise RuntimeError('Codex reply without token usage')
        output=usage.get('outputTokens') or 0;finish='tool_calls' if calls else 'stop';over=output>max_tokens
        if over:finish='length';calls=[];text=''   # common completion ceiling: same outcome (and count) as a truncated API reply
        record={'prompt_tokens':usage.get('inputTokens') or 0,'completion_tokens':min(output,max_tokens),
                'prompt_tokens_details':{'cached_tokens':usage.get('cachedInputTokens') or 0,'cache_write_tokens':usage.get('cacheWriteInputTokens') or 0},
                'completion_tokens_details':{'reasoning_tokens':min(usage.get('reasoningOutputTokens') or 0,min(output,max_tokens))},'cost':'0'}
        if over:record['uncapped_completion_tokens']=output
        self.requests+=1
        audit=getattr(self,'_retry_audit',None)
        proof=audit.proof()if audit is not None else None
        if proof is not None:proof.update(lifetime_before=self._retry_lifetime_before,lifetime_after=self.transport_retries,
            cleanup_notifications=self._cleanup_notifications-getattr(self,'_cleanup_before',self._cleanup_notifications))
        self.attempts.append({'state':'success','charged_usd':'0','reservation_usd':'0','generation_id':response_id,'usage':record,
                              'transport':'codex_app_server_subscription','served_model':self.model,'seconds':round(seconds,3),
                              'over_completion_ceiling':over,'transport_retries':self.transport_retries,'retry_audit':proof})
        message={'role':'assistant','content':text or None}
        if calls:message['tool_calls']=calls
        return {'id':response_id,'provider':'OpenAI (Codex app-server subscription)','model':self.model,
                'choices':[{'message':message,'finish_reason':finish}],'usage':record}
