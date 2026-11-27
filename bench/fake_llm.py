"""Scripted tool-calling response generator; never opens a network connection."""
import json
class FakeLLM:
    def __init__(self,exercise_tools:bool=True):self.step=0;self.exercise=exercise_tools
    def __call__(self,messages,tools,max_tokens,seconds):
        if messages[-1]['role']=='user':self.phase=0
        sequence=[('rules_lookup',{'topic':'EndTurn'}),('inspect',{'tile':0}),
                  ('simulate',{'actions':[]}),('python',{'code':'print(len(json.loads(game.legal_moves())))'}),
                  ('legal_moves',{}),('submit_turn',{'actions':[],'notes':'Fake model; only public tools.'})]
        name,args=sequence[self.phase] if self.exercise else sequence[-1]
        self.phase+=1
        self.step+=1
        message={'role':'assistant','content':None,'tool_calls':[{'id':f'fake-{self.step}',
                 'type':'function','function':{'name':name,'arguments':json.dumps(args)}}]}
        prompt=(len(json.dumps(messages))+len(json.dumps(tools)))//4
        return {'id':f'fake-{self.step}','model':'scripted-fake','choices':[{'message':message,'finish_reason':'tool_calls'}],
                'usage':{'prompt_tokens':prompt,'completion_tokens':32,'cost':0,
                         'completion_tokens_details':{'reasoning_tokens':0},'prompt_tokens_details':{'cached_tokens':0}},
                'fake_token_estimate':True}
