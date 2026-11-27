"""Qualify actual normalized provider usage on substantive game requests only."""
from dataclasses import dataclass,field
from decimal import Decimal
import hashlib,json
from .budget import BudgetHold
from .observation_window import cache_block_index

class CacheRetentionError(BudgetHold):
    """Known, settled cache miss; distinct from route/rate/privacy failures."""
    pause_series=False

class ProviderContractError(BudgetHold):
    """Receipt-only fault; never used for prefix, admission or ledger failures.

    A caller may isolate this fault only after proving this exact generation's
    unique committed charge. The exception class alone is not money evidence.
    """
    def __init__(self,message,*,generation_id,contract):
        super().__init__(message)
        self.generation_id=generation_id
        self.contract=contract

@dataclass
class CachePolicy:
    provider_slug:str
    provider_name:str
    mode:str='automatic'
    model_id:str|None=None
    minimum_read_fraction:float=.75
    prefix_hash:str|None=None
    samples:list=field(default_factory=list)
    qualified:bool=False
    consecutive_misses:int=0
    enforce_qualification:bool=True
    allowed_provider_names:tuple=()
    allowed_model_ids:tuple=()

    def prepare(self,messages,tools):
        if not messages or messages[0]['role']!='system':raise ValueError('fixed system prefix required')
        encoded=json.dumps([messages[0]['content'],tools],sort_keys=True,ensure_ascii=False).encode()
        digest=hashlib.sha256(encoded).hexdigest()
        if self.prefix_hash and self.prefix_hash!=digest:raise BudgetHold('cached rules/schema prefix changed')
        self.prefix_hash=digest
        if self.mode not in ('automatic','explicit','anthropic_1h'):raise ValueError('unknown cache policy')
        if self.mode!='automatic':
            marker={'type':'ephemeral'}
            if self.mode=='anthropic_1h':marker['ttl']='1h'
            content=messages[0]['content']
            from .v6_prompt import SHARED_RULEBOOK_BOUNDARY,MECHANICS_INTRO
            if isinstance(content,str)and content.startswith(MECHANICS_INTRO)and SHARED_RULEBOOK_BOUNDARY in content:
                prefix,separator,suffix=content.partition(SHARED_RULEBOOK_BOUNDARY)
                messages[0]['content']=[{'type':'text','text':prefix,'cache_control':marker},
                                       {'type':'text','text':separator+suffix}]
            else:messages[0]['content']=[{'type':'text','text':content,'cache_control':marker}]
            # Observation window: mark only the LAST block of the window message; earlier blocks stay byte-identical
            # turn to turn, so the provider reuses them through its breakpoint lookback.
            if len(messages)>1 and messages[1]['role']=='user' and isinstance(messages[1].get('content'),list) and messages[1]['content']:
                index=cache_block_index(messages[1]['content'])
                messages[1]['content'][index]=dict(messages[1]['content'][index],cache_control=dict(marker))

    def observe(self,response,pricing):
        usage=response.get('usage') or {};prompt=usage.get('prompt_tokens');details=usage.get('prompt_tokens_details') or {};cached=details.get('cached_tokens',0)
        if self.model_id is not None and response.get('model')not in(self.allowed_model_ids or(self.model_id,)):raise BudgetHold('resolved model differs from frozen roster ID')
        if response.get('provider')not in (self.allowed_provider_names or(self.provider_name,)):
            raise ProviderContractError('provider receipt missing or differs from pinned provider',generation_id=response.get('id'),contract='provider')
        if type(prompt)is not int or prompt<=0 or type(cached)is not int or not 0<=cached<=prompt:
            raise ProviderContractError('invalid native cache usage',generation_id=response.get('id'),contract='cache_usage')
        tiers=[pricing]+[t for t in pricing.get('overrides',[])if t.get('min_prompt_tokens',0)<=prompt]
        incoming=max(Decimal(str(t.get(k,0)))for t in tiers for k in ('prompt','input_cache_write','input_cache_write_1h'))
        read=max(Decimal(str(t.get('input_cache_read',t.get('prompt',0))))for t in tiers)
        outgoing=max(Decimal(str(t.get(k,0)))for t in tiers for k in ('completion','internal_reasoning'))
        fee=max(Decimal(str(t.get('request',0)))for t in tiers)
        quote=(prompt-cached)*incoming+cached*read+usage['completion_tokens']*outgoing+fee
        cost=Decimal(str(usage['cost']))
        choice=(response.get('choices') or [{}])[0]
        self.samples.append({'generation_id':response.get('id'),'fake':response.get('fake',False),'prompt_tokens':prompt,'cached_tokens':cached,'read_fraction':cached/prompt,'cost_usd':str(cost),'quote_upper_usd':str(quote),'prefix_hash':self.prefix_hash,'provider':response['provider'],'model':response.get('model'),
            'completion_tokens':usage['completion_tokens'],'reasoning_tokens':(usage.get('completion_tokens_details')or{}).get('reasoning_tokens'),
            'finish_reason':choice.get('finish_reason')})
        if cost>quote*Decimal('1.05')+Decimal('.000001'):
            raise ProviderContractError('actual bill exceeds pinned cache/rate quote',generation_id=response.get('id'),contract='rate')
        if len(self.samples)>=2:
            self.consecutive_misses=self.consecutive_misses+1 if cached/prompt<self.minimum_read_fraction else 0
            if not self.qualified and self.consecutive_misses and self.enforce_qualification:raise CacheRetentionError('initial cache qualification failed')
            if self.consecutive_misses>=2 and self.enforce_qualification:raise CacheRetentionError('sustained cache retention failure')
            if not self.consecutive_misses:self.qualified=True
