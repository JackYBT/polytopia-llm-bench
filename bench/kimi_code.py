"""Kimi Code 2.5.2 subscription transport with the unchanged referee interface.

Each self-contained benchmark request starts a fresh native session. The custom
agent body is the exact system text. Only the nine native MCP declarations are
allowed. The MCP server executes nothing. A fixed transport acknowledgement
drains the native tool batch, with the native model-step limit fixed to one.
No model sees that acknowledgement. The original assistant entry then provides
raw tool JSON and the provider finish reason. The referee is the sole executor.
Date and auto-permission reminders are unavoidable native user-message residue.
No login store is read, copied or changed by this adapter.
"""
from __future__ import annotations
from .setup_clock import begin_call as setup_begin, prepare as setup_prepare, deadline as setup_deadline, finish_wait as setup_finish
import hashlib,json,os,select,signal,subprocess,sys,tempfile,time
from pathlib import Path
from .claude_code import ClaudeCodeModel, PREFIX, MCP_SERVER
from .agy_cli import write_private_diagnostic
from .subscription import SubscriptionPause

CLI=('kimi',)
MODEL='kimi-code/k3.1-pro'
PROVIDER_MODEL='k3.1-pro'
NAMES={'game_history','inspect','legal_moves','past_games','python','read_public',
       'rules_lookup','simulate','submit_turn'}

class KimiTransportNotReady(SubscriptionPause):
    """Observable native transport mismatch; never a counted model attempt."""

class KimiCodeModel(ClaudeCodeModel):
    native_effort = 'high'
    def __init__(self,model_id=MODEL,*,cli=CLI,zero_home=None,zero_prefix=(),**kwargs):
        if model_id!=MODEL:raise ValueError('Kimi Code model must remain pinned')
        super().__init__(model_id,cli=cli,**kwargs)
        self.cache_policy.provider_slug='kimi-code-subscription'
        self.cache_policy.provider_name='Moonshot Kimi Code subscription'
        self.zero_home=Path(zero_home) if zero_home else None
        self.zero_prefix=tuple(zero_prefix)
        self._wire=None;self._wire_offset=0;self._wire_buffer='';self._rows=[]
        self._stdout='';self._stderr=bytearray();self._pipe_eof=set()

    def close(self):
        proc=getattr(self,'_proc',None)
        if proc is not None:
            if proc.poll() is None:
                try:os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                except PermissionError:
                    # A dying native process can lose its signalable group.
                    # Popen still owns this unreaped child; never search PIDs.
                    try:proc.kill()
                    except (ProcessLookupError,PermissionError):pass
            try:proc.wait(timeout=10)
            except subprocess.TimeoutExpired:pass
            for stream in [proc.stdout,proc.stderr]:
                if stream is not None and not stream.closed:
                    try:
                        while select.select([stream],[],[],0)[0]:
                            part=os.read(stream.fileno(),65536)
                            if not part:break
                            if stream is proc.stderr:self._stderr.extend(part)
                    except (OSError,ValueError):pass
                    stream.close()
            root=getattr(self,'_root',None)
            if root is not None:
                write_private_diagnostic(root/'stderr-redacted.log',bytes(self._stderr).decode(errors='replace'))
                (root/'process-exit.json').write_text(json.dumps({'returncode':proc.returncode,'epoch':time.time(),
                    'signals_limited_to_own_started_group':True}))
        self._proc=None;self._conversation=None;self._outstanding=[]

    @setup_prepare('CLI filesystem and process bootstrap', wait_for_init=True)
    def _prepare(self,messages,tools,max_tokens):
        self.close()
        if [m.get('role') for m in messages]!=['system','user'] or not isinstance(messages[0].get('content'),str):
            raise ValueError('Kimi starts from the same self-contained system and user request')
        user=messages[1].get('content')
        if isinstance(user,list):
            if not all(set(b)<={'type','text'} and b.get('type')=='text' for b in user):
                raise ValueError('Only the same benchmark text blocks are supported')
            user=''.join(b['text'] for b in user)
        if not isinstance(user,str):raise ValueError('Benchmark user input must be text')
        self._user=user
        specs=[{'name':t['function']['name'],'description':t['function'].get('description',''),
                'parameters':t['function'].get('parameters')} for t in tools]
        if {s['name'] for s in specs}!=NAMES or len(specs)!=9:raise ValueError('Exactly nine frozen tools required')
        self._spec_names=NAMES.copy();self._specs=specs;self._system=messages[0]['content'];self._max_tokens=max_tokens
        self._root=Path(tempfile.mkdtemp(prefix='kimi-turn-',dir=self.scratch));root=self._root
        work=root/'cwd';(work/'.git').mkdir(parents=True);(work/'.kimi-code').mkdir()
        (root/'empty-skills').mkdir()
        (root/'system.txt').write_text(self._system)
        (root/'spec.json').write_text(json.dumps({'tools':specs,'harness_pid':os.getpid(),'wait_seconds':3600}))
        names=sorted(PREFIX+n for n in NAMES)
        # Kimi trims the agent-file template before rendering it. This native
        # variable is always empty, so it preserves exact leading/trailing
        # system whitespace without adding any model-facing text.
        agent='---\nname: bench-kimi\ndescription: Frozen benchmark protocol\ntools: '+json.dumps(names)+'\nsubagents: []\n---\n${role_additional}'+self._system+'${role_additional}'
        (root/'agent.md').write_text(agent)
        (work/'.kimi-code/mcp.json').write_text(json.dumps({'mcpServers':{'bench':{
            'command':sys.executable,'args':['-I','-B',str(MCP_SERVER),str(root)],
            'enabledTools':sorted(NAMES),'deferred':False,'startupTimeoutMs':30000,'toolTimeoutMs':3600000}}}))
        env={k:v for k,v in os.environ.items() if k.lower() not in ('http_proxy','https_proxy','all_proxy')
             and not k.startswith(('OPENROUTER_','ANTHROPIC_','CLAUDE_','KIMI_MODEL_'))
             and k not in ('KIMI_CODE_BASE_URL','KIMI_CODE_OAUTH_HOST','KIMI_OAUTH_HOST','KIMI_CODE_HOME')}
        env.update(KIMI_CODE_TRUST_WORKSPACE='1',KIMI_MODEL_MAX_COMPLETION_TOKENS=str(max_tokens),
            KIMI_LOOP_MAX_ATTEMPTS_PER_STEP='1',
            KIMI_LOOP_MAX_STEPS_PER_TURN='1',KIMI_CODE_INFINITE_RETRY='0',
            KIMI_DISABLE_TELEMETRY='1',KIMI_CODE_BACKGROUND_KEEP_ALIVE_ON_EXIT='0')
        home=Path.home()/'.kimi-code'
        if self.zero_home is not None:
            # Local tests use only an isolated dummy provider and OS network denial.
            home=self.zero_home;env['KIMI_CODE_HOME']=str(home)
            if not self.zero_prefix:raise ValueError('Local test home requires external-network denial')
        project='wd_cwd_'+hashlib.sha256(str(work.resolve()).encode()).hexdigest()[:12]
        self._native_project=home/'sessions'/project
        self._wire=None;self._wire_offset=0;self._wire_buffer='';self._rows=[]
        self._stdout='';self._stderr=bytearray();self._pipe_eof=set()
        cmd=[*self.zero_prefix,*self.cli,'--agent-file',str(root/'agent.md'),
             '--skills-dir',str(root/'empty-skills'),'-m',self.model,'--output-format','stream-json','-p',user]
        (root/'invocation.json').write_text(json.dumps({'cli':list(self.cli),'model':self.model,
            'system_sha256':hashlib.sha256(self._system.encode()).hexdigest(),
            'user_sha256':hashlib.sha256(user.encode()).hexdigest(),'fresh_native_session':True,
            'maximum_native_model_steps':1,'maximum_attempts_per_step':1,
            'requested_effort':None,'nominal_profile_effort':self.reasoning_effort,'actual_effort':'high','completion_ceiling':max_tokens,
            'native_thinking':'high model default; no forced unsupported medium wire setting',
            'native_tool_allowlist':names,'login_untouched':True}))
        self._proc=subprocess.Popen(cmd,cwd=work,env=env,stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)

    def _poll(self,deadline):
        callback=getattr(self,'on_transport_wait',None)
        if callback:callback()
        if time.monotonic()>=setup_deadline(self,deadline):raise TimeoutError('Kimi reply deadline')
        streams=[s for s in [self._proc.stdout,self._proc.stderr] if s.fileno() not in self._pipe_eof]
        if streams:
            ready,_,_=select.select(streams,[],[],.025)
            for stream in ready:
                data=os.read(stream.fileno(),65536)
                if not data:self._pipe_eof.add(stream.fileno());continue
                if stream is self._proc.stdout:self._stdout+=data.decode(errors='replace')
                else:self._stderr.extend(data)
        if self._wire is None and self._native_project.exists():
            paths=list(self._native_project.glob('session_*/agents/main/wire.jsonl'))
            if len(paths)>1:raise KimiTransportNotReady('Fresh Kimi workspace has multiple native sessions')
            if paths:self._wire=paths[0]
        if self._wire is not None:
            with self._wire.open() as stream:
                stream.seek(self._wire_offset);data=stream.read();self._wire_offset=stream.tell()
            self._wire_buffer+=data
            while '\n' in self._wire_buffer:
                line,self._wire_buffer=self._wire_buffer.split('\n',1)
                if line.strip():
                    row=json.loads(line);self._rows.append(row)
                    if row.get('type')=='llm.request':setup_finish(self,ended_epoch=row['time']/1000)
        error=bytes(self._stderr).decode(errors='replace')
        if any(s in error.lower() for s in ['429','rate limit','rate_limit','quota exceeded','quota warning','usage limit','usage balance exhausted','too many requests']):
            raise SubscriptionPause('Kimi quota or rate warning; lane stops immediately',generated=bool(self._rows))
        for line in self._stdout.splitlines():
            try:e=json.loads(line)
            except ValueError:continue
            if e.get('type')=='turn.step.retrying':raise KimiTransportNotReady('Kimi attempted an unqualified internal retry')

    def _validate(self):
        bound=[e for e in self._rows if e.get('type')=='profile.bind']
        requests=[e for e in self._rows if e.get('type')=='llm.request']
        if not bound or not requests:return False
        if len(bound)!=1 or len(requests)!=1:raise KimiTransportNotReady('Kimi emitted more than one model request in one benchmark request')
        profile=bound[0];request=requests[0]
        names=sorted(PREFIX+n for n in NAMES)
        if (profile.get('systemPrompt')!=self._system or sorted(profile.get('activeToolNames',[]))!=names
            or profile.get('modelAlias')!=self.model or request.get('modelAlias')!=self.model
            or request.get('model')!=PROVIDER_MODEL or request.get('thinkingEffort')!='high'
            or request.get('maxTokens')!=self._max_tokens):
            raise KimiTransportNotReady('Kimi native system, catalog, model or effort differs from the frozen request')
        discoveries=[e for e in self._rows if e.get('type')=='mcp.tools_discovered' and e.get('serverName')=='bench']
        expected=[{'name':s['name'],'description':s['description'],'inputSchema':s['parameters']} for s in self._specs]
        if len(discoveries)!=1 or discoveries[0].get('tools')!=expected:
            raise KimiTransportNotReady('Kimi native MCP schemas differ from the exact nine benchmark tools')
        residue=[]
        user_messages=[]
        for row in self._rows:
            if row.get('type')!='context.append_message':continue
            message=row.get('message',{});origin=message.get('origin',{})
            if origin.get('kind')=='user':
                user_messages.append(''.join(b.get('text','') for b in message.get('content',[]) if b.get('type')=='text'))
            if origin.get('kind')=='injection':
                if origin.get('variant') not in ['date_change','permission_mode']:
                    raise KimiTransportNotReady('Kimi added an unqualified model-facing reminder')
                residue.append({'variant':origin['variant'],'content':message.get('content')})
        if user_messages!=[self._user]:raise KimiTransportNotReady('Kimi native user text differs from the constructed benchmark bytes')
        (self._root/'native-admission.json').write_text(json.dumps({'system_exact':True,
            'nine_tools_exact':True,'schemas_exact':True,'user_text_exact':True,'model':request['model'],
            'model_alias':self.model,'effort':request['thinkingEffort'],'native_requests':1,
            'native_user_message_residue':residue,'native_wire':str(self._wire)},indent=2))
        return True

    def __call__(self,messages,tools,max_tokens,seconds):
        if type(max_tokens) is not int or max_tokens<=0:raise ValueError('Positive completion ceiling required')
        if getattr(self,'before_request',None):self.before_request()
        setup_begin(self)
        deadline=time.monotonic()+seconds
        self._prepare(messages,tools,max_tokens)
        try:
            while True:
                self._poll(deadline)
                usage=[e for e in self._rows if e.get('type')=='usage.record']
                loops=[e['event'] for e in self._rows if e.get('type')=='context.append_loop_event']
                calls=[e for e in loops if e.get('type')=='tool.call']
                ends=[e for e in loops if e.get('type')=='step.end']
                pending=list((self._root/'pending').glob('*.json'))
                if usage and pending and self._validate():
                    # The native step is complete before any tool is prepared.
                    # Drain its rendezvous without running any benchmark tool.
                    # max_steps_per_turn=1 prevents another model request.
                    # This exposes the original raw assistant entry, including
                    # malformed JSON that Kimi's executor otherwise coerces to {}.
                    for path in pending:
                        done=self._root/'done'/path.name
                        if not done.exists():
                            tmp=done.with_suffix('.tmp')
                            tmp.write_text(json.dumps({'text':'Transport acknowledgement. No benchmark tool executed.'}))
                            tmp.replace(done)
                original=[e['message'] for e in self._rows if e.get('type')=='agent.message.appended'
                          and e.get('message',{}).get('message',{}).get('role')=='assistant']
                if usage and ends and original:
                    if not self._validate():continue
                    if len(original)!=1:raise KimiTransportNotReady('Kimi emitted multiple assistant generations')
                    return self._reply_native(usage[-1],loops,calls,ends,original[0])
                if self._proc.poll() is not None:
                    self._poll(deadline)
                    # Re-evaluate the now-drained wire on the next iteration.
                    if not usage or not original:
                        raise KimiTransportNotReady('Kimi exited without an accounted original generation; redacted diagnostic retained')
        finally:self.close()

    def _reply_native(self,record,loops,calls,ends,original):
        u=record.get('usage',{})
        if type(u.get('output')) is not int:raise KimiTransportNotReady('Kimi native output usage missing')
        native=original['message']
        text=''.join(p.get('text','') for p in native.get('content',[]) if p.get('type')=='text')
        mapped=[]
        for call in native.get('toolCalls',[]):
            name=call['name'];short=name[len(PREFIX):] if name.startswith(PREFIX) and name[len(PREFIX):] in NAMES else 'unexposed:'+name
            args=call.get('arguments',{});arguments=args if isinstance(args,str) else json.dumps(args)
            mapped.append({'id':call['id'],'type':'function','function':{'name':short,'arguments':arguments}})
        reason='tool_calls' if mapped else 'stop'
        finish=original.get('meta',{}).get('finish',{})
        if (finish.get('finishReason') in ['length','truncated','max_tokens','max_output_tokens']
                or finish.get('rawFinishReason') in ['length','max_tokens','max_output_tokens']):reason='length'
        elif finish.get('rawFinishReason')=='content_filter':reason='content_filter'
        usage={'prompt_tokens':sum(v for k,v in u.items() if k.startswith('input') and type(v) is int),
            'completion_tokens':u['output'],'prompt_tokens_details':{'cached_tokens':u.get('inputCacheRead',0),
                'cache_write_tokens':u.get('inputCacheCreation',0)},'cost':'0'}
        message={'role':'assistant','content':text or None}
        if mapped:message['tool_calls']=mapped
        self.requests+=1;ident='kimi-'+self._root.name+'-'+str(self.requests)
        self.attempts.append({'state':'success','charged_usd':'0','reservation_usd':'0',
            'generation_id':ident,'usage':usage,'transport':'kimi_code_subscription','served_model':PROVIDER_MODEL})
        (self._root/'response-metadata.json').write_text(json.dumps({'native_usage':u,'finish_reason':reason,
            'tool_call_count':len(mapped),'has_text':bool(text),'native_wire':str(self._wire),
            'native_model_steps':1,'transport_acknowledgements_not_shown_to_model':True,
            'original_provider_finish':finish}))
        return {'id':ident,'model':self.model,'provider':'Moonshot Kimi Code subscription',
            'choices':[{'message':message,'finish_reason':reason}],'usage':usage}
