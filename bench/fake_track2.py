"""Non-network scripted model for Track 2 plumbing tests. Never a strength result."""
import copy,json,random
from decimal import Decimal
import bench_engine
from .cache_policy import CachePolicy
from .compact import patch,unpack,wire
from .observation_window import blocks_window,decode_window

class FakeTrack2Model:
    enabled=False
    def __init__(self,seed:int=1,cost:str='.001',on_call=None):
        self.rng=random.Random(seed);self.cost=Decimal(cost);self.attempts=[];self.requests=[];self.on_call=on_call
        self.cache_policy=CachePolicy('scripted','Scripted')

    def __call__(self,messages,tools,max_tokens,seconds):
        self.requests.append(copy.deepcopy(messages))
        if self.on_call:self.on_call()
        content=messages[-1]['content'];last=content if isinstance(content,list) else json.loads(content)
        if isinstance(last,dict) and 'post_game'in last:
            outcome=last['post_game']['outcome']
            name,args='write_memory',{'memory':(last['memory_now']+f"\ng{len(self.requests)}:{outcome['result']}/{outcome['reason']}/t{outcome['final_turn']}").strip()}
            if 'ONLY a JSON object' in last.get('instruction',''):   # final design: plain JSON notebook, no tool call
                usage={'prompt_tokens':1000,'completion_tokens':100,'prompt_tokens_details':{'cached_tokens':900},'cost':str(self.cost)}
                self.attempts.append({'state':'success','charged_usd':str(self.cost),'reservation_usd':str(self.cost),'generation_id':f'fake-{len(self.requests)}','usage':usage})
                return {'id':f'fake-{len(self.requests)}','provider':'Scripted','model':'scripted','fake':True,
                        'choices':[{'message':{'role':'assistant','content':wire(args)},'finish_reason':'stop'}],'usage':usage}
        else:
            # A rejected submission returns a refreshed packet in the tool result.
            packet=None if isinstance(last,list) else last.get('packet')
            if isinstance(last,list):   # observation window: decode the public blocks
                board,legal_window=decode_window(blocks_window(last))
                packet={**board,'action_types':[],'actions':[]}
            elif packet is None:
                packet=last['frames'][0]['full']
                for frame in last['frames'][1:]:packet=patch(packet,frame['patch'])
            observation,_=unpack(packet);game=bench_engine.ViewGame(wire(observation));actions=[]
            for _ in range(4):
                legal=json.loads(game.legal_moves())
                choices=[i for i,c in enumerate(legal)if not any(k in c for k in ('EndTurn','EndMatch','ExamineRuins'))]
                if not choices:break
                index=self.rng.choice(choices)
                try:game.apply(index)
                except ValueError:break  # public copy refuses an unknown outcome; submit the prefix
                actions.append(legal[index])
            name,args='submit_turn',{'actions':actions}
        message={'role':'assistant','content':None,'tool_calls':[{'id':f'fake-{len(self.requests)}','type':'function','function':{'name':name,'arguments':wire(args)}}]}
        usage={'prompt_tokens':1000,'completion_tokens':100,'prompt_tokens_details':{'cached_tokens':900},'cost':str(self.cost)}
        self.attempts.append({'state':'success','charged_usd':str(self.cost),'reservation_usd':str(self.cost),'generation_id':f'fake-{len(self.requests)}','usage':usage})
        return {'id':f'fake-{len(self.requests)}','provider':'Scripted','model':'scripted','fake':True,
                'choices':[{'message':message,'finish_reason':'tool_calls'}],'usage':usage}

    def billing_snapshot(self):return copy.deepcopy(self.attempts)
