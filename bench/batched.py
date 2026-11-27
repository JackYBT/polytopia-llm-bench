"""Whole-turn direct play: one submission, at most two extra interactions.
All planning data comes from a public observation. No anchor policy is imported.
"""
from dataclasses import dataclass
import copy,json,time,random,math
from .direct import TurnSession,TurnBudget,TOOLS
from .compact import pack,diff,wire
from .errors import InfrastructureAbort,ModelForfeit
from .openrouter import ProviderHTTPError
from .tool_results import bound_tool_result
from .observation_window import MENU_CODEC,WINDOW_CODEC,ObservationWindow,window_blocks

CODEC='''Public encoding is lossless. state contains global/self metadata. players, tiles, units and improvements are column tables: fields names plus rows. tile index=y*width+x. fog is the canonical unexplored tile; x/y are restored from index. Visible tile rows replace fog, then unit/improvement rows attach by index. A sequence frames starts with a full packet; subsequent path/value patches replace dictionary keys or array indices. It reconstructs the exact current public packet, never hidden state.\n'''+MENU_CODEC
POLICY='''Play Polytopia directly using the COMPLETE rulebook below. No external data/training. Return only structured tool calls with compact ordered actions; no visible prose or repeated board. Optional notes are at most50 UTF-8 bytes (a conservative upper bound of50tokens). Submit one ordered action list for your whole turn; the referee checks each ordered command, skips only refused commands and reports their public status; a refusal leaves the turn open unless you explicitly EndTurn. Up to three model requests and three tool executions per turn, including at most two auxiliary tools. The game-wide model-request bank is supplied below; one primary request is reserved for every remaining own turn in theROUND_CAP-round game; only the extra bank can be used for auxiliary/retry requests. Generic rejections can use remaining requests. No more than one submit_turn per response. A1 text/unparseable or length reply forfeits the turn without a retry. A1 settled tool_calls with invalid JSON forfeits only the current turn, without repair or re-ask; the game continues and is scored. Only your bounded notes and explicitly supplied prior own-turn window persist; opponent private state is never supplied. Public legal/planning tools can disagree with truth; rejection feedback is generic. Diplomacy follows normal engine rules. Own unit IDs are stable public aliases. Reasoning is inside the common completion ceiling. Financial/cache/provider failures are infrastructure aborts, not losses.\n'''

def invalid_tool_json(calls: list[dict]) -> bool:
    """A5: broken provider tool arguments never execute or become a loss."""
    try:
        for call in calls:
            json.loads(call['function']['arguments'])
    except (KeyError, TypeError, ValueError):
        return True
    return False

def classify_reply(calls,schemas):
    """A3 distinguishes well-formed auxiliary requests from final submissions."""
    if not calls:return False,False
    registry={s['function']['name']:s['function']['parameters']for s in schemas}
    finals=0
    for call in calls:
        try:
            function=call['function'];name=function['name'];args=json.loads(function['arguments'])
            schema=registry[name]
            if not isinstance(args,dict)or not set(schema.get('required',[]))<=args.keys()or not args.keys()<=schema['properties'].keys():return False,False
            for key,value in args.items():
                kind=schema['properties'][key]['type']
                if kind=='string'and not isinstance(value,str)or kind=='array'and not isinstance(value,list)or kind=='integer'and type(value)is not int:return False,False
            if name=='submit_turn':
                finals+=1
                if finals>1:return False,False
                for action in args['actions']:
                    if not isinstance(action,dict)or len(action)!=1:return False,False
                    command,fields=next(iter(action.items()))
                    if not isinstance(fields,dict)or not command.isidentifier()or not command[0].isupper():return False,False
        except (KeyError,TypeError,ValueError):return False,False
    return True,bool(finals)

@dataclass(frozen=True)
class BatchProfile:
    round_cap:int=30
    calls:int=3
    requests_per_game:int=36
    auxiliary_tools:int=2
    tool_executions:int=3
    completion_tokens:int=3072
    reasoning_tokens:int=1536
    amendment_a1:bool=True
    amendment_a2:bool=True
    amendment_a3:bool=True
    effort:str='low'
    history_turns:int=0
    history_bytes:int=65536
    seconds:float=1800
    # Final common protocol (BENCH 1680880/48c923d): one user message of stable text blocks = full public
    # checkpoint + up to two newer boards with recaps and the lossless legal menu. Off for archived receipts.
    observation_window:bool=False
    protected_mandatory:bool=True
    def __post_init__(self):
        if not 1<=self.round_cap<=100 or not self.round_cap<=self.requests_per_game<=3*self.round_cap:raise ValueError('game request bank bounds')
        if not 1<=self.calls<=3 or not 0<=self.auxiliary_tools<=2 or not 1<=self.tool_executions<=3:raise ValueError('batched interaction bounds')
        if not 0<self.reasoning_tokens<self.completion_tokens:raise ValueError('reserve visible output capacity')
        if not 512<=self.completion_tokens<=65536 or self.effort not in ('low','medium','high','default'):raise ValueError('completion/effort bounds')
        if not 0<=self.history_turns<=2 or not 0<=self.history_bytes<=65536:raise ValueError('history bounds')
        if self.observation_window and self.history_turns:raise ValueError('the observation window replaces history_turns')

class BatchedTurnSession(TurnSession):
    def __init__(self,*args,profile=BatchProfile(),**kwargs):
        self.profile=profile;self.history=[];self.window=ObservationWindow() if profile.observation_window else None
        super().__init__(*args,budget=TurnBudget(calls=profile.calls,tools=profile.tool_executions,output_per_call=profile.completion_tokens,seconds=profile.seconds,memory_bytes=50),**kwargs)
        self.tool_schemas=copy.deepcopy(self.tool_schemas)
        if profile.amendment_a1:self.tool_schemas[-1]['function']['parameters']['properties']['notes']['maxLength']=50
        # Claude Code emits MCP definitions alphabetically. Give API entrants
        # the same definition order before hashing/cache preparation.
        self.tool_schemas.sort(key=lambda tool:tool['function']['name'])

    def _completion_for_ceiling(self,reply):
        """Only the admitted Grok route has a visible-only nominal ceiling.

        Hidden tokens still count in usage, cost and its original context/dollar
        bounds. A validated length reply then reaches the same A1 path as every
        other model, with no continuation or additional request.
        """
        total=reply['usage']['completion_tokens']
        runtime=getattr(self.model,'full_runtime',None)
        row=getattr(self.model,'full_row',{})
        if runtime is None or not row.get('visible_only_cap'):return total
        from tools.provider_failure import enabled as local_failures
        from tools.grok_d4 import enabled as admitted_grok,MODEL
        if row.get('id')!=MODEL or not local_failures(runtime)or not admitted_grok(runtime.plan):return total
        from tools.api_lanes import receipt_contract,generation_attribution
        usage,_,_,_,reasoning=receipt_contract(reply,grok=True)
        generation_attribution(runtime.wallet.report(),self.model,reply)
        if usage['prompt_tokens']+total>row['context_length']:
            raise ValueError('Grok total context exceeds pinned route')
        return total-reasoning

    def _request(self,messages,effort,seconds):
        setattr(self.model,'reasoning_max_tokens',self.profile.reasoning_tokens if self.profile.amendment_a1 else None)
        active=self.profile.amendment_a1 and self.profile.amendment_a2
        setattr(self.model,'transport_a2',active)
        if not active:return super()._request(messages,effort,seconds)
        deadline=self._now()+seconds
        # Each protected mandatory decision adds its one initial dispatch, not
        # another retry bank. The original five-attempt ordinary A2 bank stays.
        attempt_limit=5+getattr(self,'_mandatory_slots_this_turn',0)
        while self._transport_attempts_this_turn<attempt_limit:
            if self._active_transport_clock() and deadline-self._now()<=0:
                raise InfrastructureAbort('A2 active request budget exhausted')
            self._transport_attempts_this_turn+=1
            self.stats['transport_attempts']+=1
            try:return super()._request(messages,effort,max(.1,deadline-self._now()))
            except ProviderHTTPError as exc:
                if not exc.pre_generation or exc.has_generation or not(exc.status==429 or 500<=exc.status<=599):raise
                self.stats['transport_failures']+=1
                remaining_attempts=attempt_limit-self._transport_attempts_this_turn
                self.journal.write({'type':'transport_failure','http_status':exc.status,'diagnostic':exc.diagnostic,'utc':time.time(),'remaining_attempts':remaining_attempts,'model_reask':False})
                if not remaining_attempts:raise
                base=(5,15,45,120)[min(self._transport_failures_this_turn,3)]
                self._transport_failures_this_turn+=1
                delay=base*random.SystemRandom().uniform(.8,1.2)
                try:delay=max(delay,float(exc.retry_after or 0))
                except (TypeError,ValueError):pass
                if self._active_transport_clock():
                    # Backoff is infrastructure time. Bound it independently
                    # in real time; never extend an individual HTTP timeout.
                    if (not math.isfinite(delay) or delay<0 or delay>self.profile.seconds
                            or deadline-self._now()<=0):raise
                elif delay>=deadline-self._now():raise
                self.journal.write({'type':'transport_backoff','seconds':delay,'utc':time.time(),'model_reask':False})
                self._wait_transport(delay)
        raise RuntimeError('A2 transport attempt allowance exhausted')

    def _wait_transport(self,delay):
        if self._active_transport_clock():
            if not math.isfinite(delay) or not 0<=delay<=self.profile.seconds:
                raise InfrastructureAbort('invalid bounded A2 infrastructure wait')
            # _now() subtracts pauses as they are credited. Using that clock
            # here would keep moving the wait's endpoint and never finish.
            end=time.monotonic()+delay
            while time.monotonic()<end:
                if getattr(self.model,'on_transport_wait',None):self.model.on_transport_wait()
                remaining=end-time.monotonic()
                if remaining<=0:break
                started=time.monotonic()
                try:time.sleep(min(30,remaining))
                finally:
                    elapsed=time.monotonic()-started
                    if not math.isfinite(elapsed) or elapsed<0:
                        raise InfrastructureAbort('invalid A2 infrastructure pause clock')
                    self.model.infrastructure_pause_total=float(getattr(self.model,'infrastructure_pause_total',0))+elapsed
                    self.model.backoff_wait_total=float(getattr(self.model,'backoff_wait_total',0))+elapsed
            return
        end=self._now()+delay
        while end>self._now():
            if getattr(self.model,'on_transport_wait',None):self.model.on_transport_wait()
            time.sleep(max(0,min(30,end-self._now())))

    def _active_transport_clock(self):
        runtime=getattr(self.model,'full_runtime',None)
        plan=getattr(runtime,'plan',None)
        return isinstance(plan,dict)and bool(plan.get('throughput'))

    def packet(self):return pack(self.public(),self.view_tools().legal_moves())

    def turn_allowance(self):
        future_primary=max(0,self.profile.round_cap-1-self.stats['turns'])
        ordinary=self.stats.get('model_requests',0)-self.stats.get('mandatory_requests',0)
        return min(self.profile.calls,max(0,self.profile.requests_per_game-ordinary-future_primary))

    def mandatory_choice_key(self):
        """Admission uses only the public current choice and own accepted history."""
        observation=self.public();pending=observation['me'].get('pending_trigger')
        if pending is None:return None
        return wire([observation['global']['turn'],pending,getattr(self,'_mandatory_resolutions',0)])

    def _fallback(self,reason):
        result=self.submit([])
        self.journal.write({'type':'fallback','reason':reason,'result':result})
        if result.get('turn_continues'):
            # A1 is a turn forfeit. Lapse unanswered own choices without ever
            # selecting a reward or making a strategic referee decision.
            receipt=self.game.forfeit_turn()
            self._forced_choice_forfeit=True
            self.stats['actions']+=int(receipt.get('end_turn_executed',False))
            self.journal.write({'type':'mandatory_choice_turn_forfeit','reason':reason,'receipt':receipt,'game_forfeited':False})

    def context(self,packet):
        retained=copy.deepcopy(self.history[-self.profile.history_turns:]) if self.profile.history_turns else []
        while retained and len(wire(retained).encode())>self.profile.history_bytes:retained.pop(0)
        packets=[x['packet']for x in retained]+[packet]
        frames=[{'full':packets[0]}]+[{'patch':diff(a,b)}for a,b in zip(packets,packets[1:])]
        return {'notes':self.notes,'game_requests_remaining':self.profile.requests_per_game-self.stats.get('model_requests',0)+self.stats.get('mandatory_requests',0),'requests_this_turn':self.request_budget_state()['ordinary_requests_including_this'],'turn_budget':self.request_budget_state(),'frames':frames,'past_own_replies':[x['replies']for x in retained],
                'history_turns_retained':len(retained)}

    def window_context(self)->dict:
        """Small per-turn fields that ride in each window frame (board and menu come from the window)."""
        return {'notes':self.notes,'game_requests_remaining':self.profile.requests_per_game-self.stats.get('model_requests',0)+self.stats.get('mandatory_requests',0),'requests_this_turn':self.request_budget_state()['ordinary_requests_including_this'],'turn_budget':self.request_budget_state()}

    def request_budget_state(self)->dict:
        """Public interaction slots at the imminent dispatch, never a new bank."""
        state=getattr(self,'_turn_budget_state',None)
        if state is not None:return dict(state)
        return {'ordinary_requests_including_this':self.turn_allowance(),
                'ordinary_requests_after_this':max(0,self.turn_allowance()-1),
                'auxiliary_tools_remaining':self.profile.auxiliary_tools,
                'tool_executions_remaining':self.profile.tool_executions,
                'reserved_mandatory_request':False,'final_submission_required':False}

    def request_budget_notice(self)->str:
        state=self.request_budget_state()
        if state['reserved_mandatory_request']:
            return ('Reserved mandatory-choice request outside the ordinary bank: return exactly one submit_turn '
                    'containing one currently legal mandatory action. No auxiliary call or additional final request.')
        text=(f"Turn budget INCLUDING THIS REPLY: {state['ordinary_requests_including_this']} ordinary requests, "
              f"{state['auxiliary_tools_remaining']} auxiliary tools and {state['tool_executions_remaining']} tool executions remain. ")
        if state['final_submission_required']:
            text+='This reply MUST include exactly one submit_turn. No additional final-answer request will be added; an auxiliary result gets no follow-up request. '
        else:text+='Finish with submit_turn within this bank; no extra final-answer request is added. '
        if not state['auxiliary_tools_remaining']:text+='No auxiliary tools remain.'
        return text

    def turn_messages(self,packet)->list:
        """The turn's opening [system, user] conversation. V6 overrides with full public history."""
        if self.window is None:
            return [{'role':'system','content':self.system_prompt()},{'role':'user','content':wire(self.context(packet))}]
        frames=self.window.begin(packet,self.window_context(),notebook=self.window_notebook())
        return [{'role':'system','content':self.system_prompt()},{'role':'user','content':window_blocks(frames)}]

    def turn_finished(self,accepted:list,feedback:list)->None:
        """Recap = accepted actions + generic feedback only; never the model's text or reasoning."""
        if self.window is not None:self.window.finish(accepted,notes=self.notes,feedback=feedback)

    def window_notebook(self)->str:
        return ''   # Track 1: no notebook. Track 2 overrides with the frozen-for-this-game notebook.

    def _tool(self,name,args):
        if name=='submit_turn' and self.profile.amendment_a1 and isinstance(args,dict) and isinstance(args.get('notes'),str):
            raw=args['notes'].encode()
            if len(raw)>self.budget.memory_bytes:
                args=copy.deepcopy(args);args['notes']=raw[:self.budget.memory_bytes].decode(errors='ignore')
                self.journal.write({'type':'memory_truncated','original_bytes':len(raw),'retained_bytes':len(args['notes'].encode()),'actions_unchanged':True})
        if name=='legal_moves':return {'packet':self.packet()}
        if name=='simulate':
            result=self.view_tools().simulate(**args)
            if 'observation'in result:
                from .view_tools import ViewTools
                observation=result.pop('observation');legal=result.pop('legal_moves',None)
                if legal is None:legal=ViewTools(observation,self.rules).legal_moves()
                result['packet']=pack(observation,legal)
            return result
        return super()._tool(name,args)

    def system_prompt(self)->str:
        """Fixed per-game prefix: policy, codec, profile, complete rulebook, contracts."""
        settings={'round_cap':self.profile.round_cap,'game_requests':self.profile.requests_per_game,'completion_ceiling':self.profile.completion_tokens,'effort':self.profile.effort,'history_turns':self.profile.history_turns}
        codec=CODEC
        if self.window is not None:settings['observation_window']=True;codec=CODEC+'\n'+WINDOW_CODEC
        system=POLICY.replace('theROUND_CAP-round game',f'the{self.profile.round_cap}-round game')+codec+'\n'+wire(settings)+'\nCOMPLETE RULEBOOK\n'+self.rules.read_text()
        if self.profile.protected_mandatory:
            system+='\nMandatory-choice amendment: the game-wide bank and per-turn caps above cover ordinary requests. Each current public mandatory engine choice always has one protected request outside that bank, even after ordinary calls are spent. Use that protected reply only to submit_turn with precisely one currently legal command resolving the displayed choice; no auxiliary tool or discretionary actions. A malformed, truncated or unresolved protected reply forfeits this turn, never the game. Unanswered choices lapse without any reward or selected option; normal EndTurn then runs. Already committed actions remain. The shared money/time guard still binds. Every tool result has a common40000UTF8-byte JSON ceiling; oversized replies are explicitly marked incomplete.'
        if self.profile.amendment_a1:
            system += '\nOUTPUT CONTRACT A1: Decide briefly. Call submit_turn with {"actions":[ordered command objects],"notes":"optional <=50 UTF-8 bytes"}. Use command objects {"CommandName":{"field":value,...}}, never a flattened type/build object. Decode each action row with its action_types name and field names. Omit notes or keep them <=50 bytes. No prose or repeated board. '+self.profile.effort.capitalize()+' reasoning with requested'+str(self.profile.reasoning_tokens)+'-token reasoning budget,'+str(self.profile.completion_tokens)+'total. Truncated or unparseable action lists forfeit this turn, with no retry.'
        if self.profile.amendment_a1 and self.profile.amendment_a3:
            system+='\nA3: Valid auxiliary tool calls are allowed within the existing extra-call bank. Use at most2 auxiliary tools and3 ordinary model requests this turn. You must finish with a parseable submit_turn; exhausting the bank without it forfeits the turn. Malformed or truncated replies forfeit immediately without re-asking.'
        system+='\nA1: Invalid JSON in a settled model tool reply forfeits this turn before any tool executes; the game continues and is scored. No continuation, re-ask or JSON repair. A malformed post-game workspace update is skipped, preserving the game result and prior workspace.'
        return system

    def play_turn(self):
        from .lenient_decode import RULE, decode_message
        replay = getattr(self.model, 'committed_replay', None)
        decode_policy = lambda reply=False: replay.decode_policy(self, for_reply=reply) if replay is not None else RULE
        decode_firings = {rule: False for rule in ('L1','L2','L3','L4')}
        self._transport_attempts_this_turn=0;self._transport_failures_this_turn=0
        self._mandatory_slots_this_turn=0
        self._forced_choice_forfeit=False
        self.stats.setdefault('transport_attempts',0);self.stats.setdefault('transport_failures',0)
        self._turn_budget_state=None
        start=self._now();packet=self.packet();replies=[]
        messages=self.turn_messages(packet)
        turn_accepted=[];turn_feedback=[]
        self.journal.write({'type':'turn_start','profile':'batched','messages':messages,'decode_rule':decode_policy()})
        completed=False;infrastructure=None;calls=tools=aux=rejects=used=retries=0;effort=self.profile.effort
        self.stats.setdefault('model_requests',0)
        self.stats.setdefault('mandatory_requests',0)
        self._mandatory_resolutions=getattr(self,'_mandatory_resolutions',0)
        self.stats.setdefault('forfeit_turns',0)
        forfeit_reason=None;seen_final=False
        ordinary_allowance=self.turn_allowance();ordinary_used=0;protected_seen=set()
        while True:
            protected=False
            if ordinary_used<ordinary_allowance:ordinary_used+=1
            else:
                key=self.mandatory_choice_key() if self.profile.protected_mandatory else None
                if key is None or key in protected_seen:break
                protected=True;protected_seen.add(key)
                self._mandatory_slots_this_turn+=1
                self.journal.write({'type':'mandatory_choice_request_reserved','public_choice_key':key,'outside_extra_bank':True})
            size=len(wire([messages,self.tool_schemas]).encode())
            if used+size>self.budget.proxy_bytes:break
            remaining=self.profile.seconds-(self._now()-start)
            if getattr(self,'active_game_clock',None) is not None:
                remaining=min(remaining,self.active_game_clock.remaining())
            if getattr(self,'game_deadline',None) is not None:
                remaining=min(remaining,self.game_deadline-time.monotonic())
            if remaining<=0:infrastructure='infrastructure_watchdog';break
            self._turn_budget_state={
                'ordinary_requests_including_this':0 if protected else max(0,ordinary_allowance-ordinary_used+1),
                'ordinary_requests_after_this':0 if protected else max(0,ordinary_allowance-ordinary_used),
                'auxiliary_tools_remaining':0 if protected else max(0,self.profile.auxiliary_tools-aux),
                'tool_executions_remaining':1 if protected else max(0,self.profile.tool_executions-tools),
                'reserved_mandatory_request':protected,
                'final_submission_required':protected or ordinary_used>=ordinary_allowance}
            messages.append({'role':'user','content':self.request_budget_notice()})
            calls+=1
            if not(self.profile.amendment_a1 and self.profile.amendment_a2):self.stats['model_requests']+=1
            try:reply=self._request(messages,effort,remaining)
            except ProviderHTTPError as exc:
                infrastructure='transient_provider_retries_exhausted'
                self.journal.write({'type':'provider_http_error','status':exc.status,'pre_generation':exc.pre_generation,'accounting':self.account.report()})
                if self.profile.amendment_a1 and self.profile.amendment_a2:break
                if not exc.pre_generation:break
                try:delay=max(0,float(exc.retry_after or 1))
                except (ValueError,TypeError):delay=1
                # Waiting beyond a turn deadline is never an entrant loss.
                if delay>min(60,remaining):break
                time.sleep(delay)
                continue
            except (RuntimeError,TimeoutError,OSError,ValueError) as exc:
                if getattr(exc,'pause_series',False):raise   # subscription quota: pause the series, never an infra abort or loss
                infrastructure='provider_or_budget_'+type(exc).__name__
                self.journal.write({'type':'infrastructure_abort','reason':infrastructure,'accounting':self.account.report()});break
            if self.profile.amendment_a1 and self.profile.amendment_a2:self.stats['model_requests']+=1
            if protected:self.stats['mandatory_requests']+=1
            self.journal.write({'type':'provider_response','raw':reply})
            infrastructure=None
            try:
                choice=reply['choices'][0];message=choice['message'];finish=choice.get('finish_reason')
                if not isinstance(message,dict):raise ValueError('assistant message required')
                if self._completion_for_ceiling(reply)>self.profile.completion_tokens:
                    infrastructure='provider_output_ceiling_exceeded'
                    self.journal.write({'type':'provider_contract_violation','requested_completion_tokens':self.profile.completion_tokens,
                        'reported_completion_tokens':reply['usage']['completion_tokens'],'generation_id':reply.get('id'),
                        'action':'abort unrated; retain cost; no retry'})
                    break
                out=message.get('tool_calls')or []
                if not isinstance(out,list):raise ValueError('tool calls must be array')
                # A1 (05:24 PT): settled model-authored invalid arguments are
                # rejected by classify_reply below and forfeit only this turn.
            except (KeyError,TypeError,IndexError,ValueError):infrastructure='invalid_provider_response';break
            used+=size+len(wire(message).encode());replies.append(copy.deepcopy(message))
            self.journal.write({'type':'response','raw':reply,'finish_reason':finish,'effort':effort})
            decoded_final = False
            if decode_policy(True) == RULE and finish != 'length':
                try:
                    out, decoded = decode_message(message, self.tool_schemas)
                except (KeyError, TypeError, ValueError):
                    decoded = []  # The unchanged classifier refuses the original reply.
                if decoded:
                    for event in decoded:
                        decode_firings[event['rule']] = True
                    decoded_final = any(e['rule']=='L3' for e in decoded)
                    self.journal.write({'type':'lenient_decode','rule':RULE,'changes':decoded,
                                        'execution_calls':out,'original_reply_unchanged':True})
            if self.profile.amendment_a1 and self.profile.amendment_a3:
                valid,final=classify_reply(out,self.tool_schemas)
                mandatory_invalid=False
                if protected and valid:
                    mandatory_invalid=not final or len(out)!=1 or out[0].get('function',{}).get('name')!='submit_turn'
                    if not mandatory_invalid:
                        actions=json.loads(out[0]['function']['arguments'])['actions']
                        mandatory_invalid=len(actions)!=1 or actions[0]not in self.view_tools().legal_moves()
                    if mandatory_invalid:valid=False
                seen_final=seen_final or final
                if finish=='length' or not valid:
                    forfeit_reason='output_length'if finish=='length'else'mandatory_choice_unresolved'if mandatory_invalid else'malformed_reply'
                    self.stats['forfeit_turns']+=1
                    self.journal.write({'type':'forfeit_turn','reason':forfeit_reason,'actions':[],'retry':False})
                    break
            elif self.profile.amendment_a1:
                parseable=False
                for call in out:
                    try:
                        arguments=json.loads(call['function']['arguments'])
                        if call['function']['name']=='submit_turn' and isinstance(arguments,dict) and isinstance(arguments.get('actions'),list) and all(isinstance(a,dict)and len(a)==1 and isinstance(next(iter(a.values())),dict)and next(iter(a)).isidentifier()and next(iter(a))[0].isupper()for a in arguments['actions']):parseable=True
                    except (KeyError,TypeError,ValueError):pass
                if finish=='length' or not parseable:
                    forfeit_reason='output_length' if finish=='length' else 'no_parseable_actions'
                    self.stats['forfeit_turns']+=1
                    self.journal.write({'type':'forfeit_turn','reason':forfeit_reason,'actions':[],'retry':False})
                    break
            if out:messages.append(message)
            elif message.get('content'):messages.append(message)
            if not out:
                messages.append({'role':'user','content':'Return a complete submit_turn or permitted tool call. One low-effort retry remains only within the common request allowance.'})
            submitted=False
            for call in out:
                value=None;name=None
                try:
                    name=call['function']['name'];args=json.loads(call['function']['arguments'])
                    if tools>=self.profile.tool_executions and not protected:raise ValueError('tool allowance exhausted')
                    if name=='submit_turn':
                        if submitted:raise ValueError('one submission per response')
                        submitted=True
                    else:
                        if aux>=self.profile.auxiliary_tools:raise ValueError('auxiliary allowance exhausted')
                        aux+=1
                    tools+=1;value=self._tool(name,args)
                    if name=='submit_turn' and isinstance(value,dict):
                        turn_accepted.extend(value.get('accepted') or [])
                        self._mandatory_resolutions+=sum(bool(set(action)&{'CityReward','PeaceRequestResponse'})for action in value.get('accepted')or[])
                        if value.get('rejected') in ('move blocked','action unavailable'):turn_feedback.append(value['rejected'])
                    if name=='submit_turn':
                        completed=not value.get('turn_continues',True)
                        if not completed:
                            rejects+=1;self.stats['rejections']+=1
                            value['packet']=self.packet()
                except (ValueError,TypeError,KeyError,TimeoutError) as exc:value={'error':str(exc)[:300]}
                value,truncation=bound_tool_result(value)
                if truncation:self.journal.write({'type':'tool_result_truncated','tool':name,**truncation})
                self.journal.write({'type':'tool','call':call,'result':value})
                messages.append({'role':'tool','tool_call_id':call.get('id','invalid'),'content':wire(value)})
                if completed:break
            if completed:break
            if decoded_final:
                # L3 admits the final answer once. It never asks the model to
                # repair refused actions or adds another native generation.
                break
            if finish=='length' or not out:
                if retries>=1:break
                retries+=1;effort='low';self.stats['ceiling_retries']+=1
            else:effort=self.profile.effort
            if tools>=self.profile.tool_executions:ordinary_used=ordinary_allowance
        if self.profile.amendment_a1 and self.profile.amendment_a3 and not completed and not infrastructure and not forfeit_reason and not seen_final:
            forfeit_reason='bank_exhausted_without_final'
            self.stats['forfeit_turns']+=1
            self.journal.write({'type':'forfeit_turn','reason':forfeit_reason,'actions':[],'retry':False})
        if not completed and not infrastructure:
            self.stats['budget_exhaustions']+=1
            try:self._fallback(infrastructure or forfeit_reason or 'batched_interaction_budget')
            except ModelForfeit:
                if not infrastructure:raise
        if self._forced_choice_forfeit and not forfeit_reason:
            forfeit_reason='mandatory_choice_unresolved';self.stats['forfeit_turns']+=1
        if forfeit_reason:turn_feedback.append('turn forfeited')
        self.turn_finished(turn_accepted,turn_feedback)
        if self.profile.history_turns:
            self.history.append({'packet':packet,'replies':replies})
            self.history=self.history[-self.profile.history_turns:]
        if not infrastructure or replies:self.stats['turns']+=1
        self.stats['tools']+=tools
        result={'calls':calls,'tools':tools,'auxiliary_tools':aux,'rejections':rejects,'completed':completed,
                'elapsed_seconds':self._now()-start,'infrastructure_abort':infrastructure,'proxy_bytes':used,'forfeit_reason':forfeit_reason,
                'decode_rule':decode_policy(True),'decode_firings':decode_firings}
        self.journal.write({'type':'turn_end',**result});return result
