"""Non-network scripted LLM for batched/public-view/virtual-invoice dry runs."""
import copy,json,random
from pathlib import Path
from decimal import Decimal
import bench_engine,tiktoken
from .compact import unpack,patch,wire
from .cache_policy import CachePolicy

class FakeBatchedModel:
    enabled=False
    def __init__(self,wallet,pricing,label,seed=1):
        self.wallet,self.pricing,self.label=wallet,pricing,label;self.rng=random.Random(seed)
        self.cache_policy=CachePolicy('scripted','Scripted');self.attempts=[];self.turns=0;self.phase=0;self.generations=0
        self.enc=tiktoken.get_encoding('cl100k_base')

    def __call__(self,messages,tools,max_tokens,seconds):
        return self.respond(messages,tools,max_tokens,seconds,bill=True)

    def respond(self,messages,tools,max_tokens,seconds,*,bill=False):
        assert messages[0]['content'].endswith((Path(__file__).resolve().parents[1]/'RULES.md').read_text()), 'full rulebook missing from request'
        prepared=copy.deepcopy(messages)
        if bill:self.cache_policy.prepare(prepared,tools)
        if len(messages)==2:self.turns+=1;self.phase=0
        packet=None
        for message in reversed(messages[1:]):
            try:value=json.loads(message['content'])
            except (ValueError,TypeError):continue
            if 'packet'in value:packet=value['packet'];break
            if 'frames'in value:
                packet=value['frames'][0]['full']
                for frame in value['frames'][1:]:packet=patch(packet,frame['patch'])
                break
        if packet is None:raise ValueError('scripted model needs public packet')
        if self.turns%10==3 and self.phase==0:name,args='legal_moves',{}
        else:
            observation,legal=unpack(packet);game=bench_engine.ViewGame(wire(observation));actions=[]
            for _ in range(4):
                legal=json.loads(game.legal_moves());choices=[i for i,c in enumerate(legal)if not any(k in c for k in ('EndTurn','EndMatch','ExamineRuins'))]
                if not choices:break
                index=choices[self.rng.randrange(len(choices))];action=legal[index]
                try:game.apply(index)
                except ValueError:break
                actions.append(action)
            name,args='submit_turn',{'actions':actions,'notes':'Scripted public-only whole-turn dry run.'}
        self.phase+=1
        message={'role':'assistant','content':None,'tool_calls':[{'id':f'fake-{self.generations}','type':'function','function':{'name':name,'arguments':wire(args)}}]}
        prompt=sum(len(self.enc.encode(m['content']if isinstance(m.get('content'),str)else wire(m)))for m in messages)+len(self.enc.encode(wire(tools)))+128
        fixed=len(self.enc.encode(messages[0]['content']))+len(self.enc.encode(wire(tools)))
        cached=fixed if self.generations else 0
        completion=1024;visible=len(self.enc.encode(wire(message)))
        p=self.pricing;pin=Decimal(p['prompt']);write=max(pin,Decimal(p.get('input_cache_write',p['prompt'])));read=Decimal(p['input_cache_read']);out=Decimal(p['completion'])
        reserve=Decimal(len(wire([messages,tools]).encode())+8192)*write+max_tokens*out
        identifier=self.wallet.reserve('api',reserve,{'fake':True,'model':self.label})if bill else None
        cost=(prompt-cached)*write+cached*read+completion*out
        if bill:self.wallet.settle(identifier,cost,f'fake-generation-{self.generations}')
        response={'id':f'fake-generation-{self.generations}','provider':'Scripted','model':self.label,
          'choices':[{'message':message,'finish_reason':'tool_calls'}],
          'usage':{'prompt_tokens':prompt,'completion_tokens':completion,'cost':str(cost),
                   'completion_tokens_details':{'reasoning_tokens':max(0,completion-visible)},'prompt_tokens_details':{'cached_tokens':cached}},
          'fake':True,'actual_paid_usd':0}
        self.generations+=1
        if bill:self.attempts.append({'state':'success','charged_usd':str(cost),'reservation_usd':str(reserve),'generation_id':response['id'],'usage':response['usage']})
        if bill:self.cache_policy.observe(response,p)
        return response

    def billing_snapshot(self):return copy.deepcopy(self.attempts)
