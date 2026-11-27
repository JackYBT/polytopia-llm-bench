"""Only trusted remote referees bind OpenRouter Modal Secrets.
No local credential lookup, dotenv, argv key or fallback. Definition/preflight
never deploys, runs, builds an image or creates a compute container.
"""
import asyncio
import os
import contextvars
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from .budget import BudgetHold

def _bound_referee(modal,image,runner,reference,mode,volumes=None,timeout=7200,*,persistent_secret=False,max_inputs=2,scaledown_window=None,app_name=None):
    if not 0<timeout<=7200:raise ValueError('referee timeout must be1..7200seconds')
    if type(max_inputs)is not int or not(1<=max_inputs<=12 or mode=='fullg1'and max_inputs==132):
        raise ValueError('referee concurrency must be1..12 or exact full132 inputs')
    if not persistent_secret and max_inputs!=2:
        raise ValueError('custom concurrency requires the persistent-secret referee')
    if scaledown_window is not None and (type(scaledown_window)is not int or not 2<=scaledown_window<=60):
        raise ValueError('explicit idle window must be2..60seconds')
    if app_name is not None and (mode!='controlqual' or not __import__('re').fullmatch(r'polytopia-bench-control-qual-[a-f0-9]{12}',app_name)):
        raise ValueError('only a uniquely named control qualification may override its app name')
    app=modal.App(app_name or 'polytopia-bench-'+mode+'-referee')
    cached_key=None  # remote closure memory only; host serialization starts None
    generation_executor=control_executor=None  # created remotely, never pickled
    def take_key(payload):
        nonlocal cached_key
        if modal.is_local():raise BudgetHold('secret referee must execute remotely; no host env fallback')
        if not payload.get('infra_'+mode+'_go_reference'):raise BudgetHold('infra go required before secret use')
        # Modal injects the Secret into this remote environment. Remove it
        # immediately; only referee memory/HTTPS stdin receive the value.
        key=os.environ.pop('OPENROUTER_API_KEY',None) or cached_key
        if not key:raise BudgetHold('named Modal secret missing required key')
        if persistent_secret:cached_key=key
        return key
    if persistent_secret:
        # Synchronous key acquisition finishes before the first await, so
        # inputs cannot race the one-time environment removal. A second async
        # input permits numeric usage polls during a slow generation, without
        # adding a second container or exposing the key to the host.
        async def referee(payload):
            nonlocal generation_executor,control_executor
            key=take_key(payload)
            if generation_executor is None:
                # Backend input slots do not reserve asyncio's default worker
                # threads. Give key/qualification checks their own executor so
                # long generations cannot strand the financial control path.
                controls=max(1,min(2,max_inputs//2))
                generation_executor=ThreadPoolExecutor(max_workers=max(1,max_inputs-controls),thread_name_prefix='bench-generation')
                control_executor=ThreadPoolExecutor(max_workers=controls,thread_name_prefix='bench-control')
            operation=(payload.get('request')or{}).get('operation')
            executor=control_executor if operation in('key','qualify','capacity_status','capacity_release')else generation_executor
            # Preserve asyncio.to_thread's input-context propagation as well as
            # its off-loop execution; only the executor selection changes.
            context=contextvars.copy_context()
            try:return await asyncio.get_running_loop().run_in_executor(executor,partial(context.run,runner,payload,key=key))
            finally:key=None
        referee=modal.concurrent(max_inputs=max_inputs)(referee)
    else:
        def referee(payload):
            key=take_key(payload)
            try:return runner(payload,key=key)
            finally:key=None
    idle={}if scaledown_window is None else{'scaledown_window':scaledown_window}
    referee=app.function(image=image,secrets=[reference],volumes=volumes or {},timeout=timeout,**idle,
                         cpu=(1,1),memory=(2048,2048),max_containers=1,serialized=True)(referee)
    return app,referee,reference

def define_pilot_referee(modal,image,runner,*,volumes=None,timeout=7200):
    reference=modal.Secret.from_name('bench-secret',required_keys=['OPENROUTER_API_KEY'])
    return _bound_referee(modal,image,runner,reference,'pilot',volumes,timeout)

def define_v6_pilot_referee(modal,image,runner,*,timeout=1200):
    # This is a new approved pilot line. The existing10USD secret is already
    # designated for pilots; it does not authorize the smoke-only300USD secret.
    reference=modal.Secret.from_name('bench-secret',required_keys=['OPENROUTER_API_KEY'])
    return _bound_referee(modal,image,runner,reference,'v6pilot',timeout=timeout,persistent_secret=True)

def define_full_referee(modal,image,runner,*,review_cleared=False,jack_approved=False):
    if not review_cleared or not jack_approved:raise BudgetHold('full-run review clearance AND the operator approval required')
    reference=modal.Secret.from_name('bench-secret',required_keys=['OPENROUTER_API_KEY'])
    return _bound_referee(modal,image,runner,reference,'full')

def define_smoke_referee(modal,image,runner,*,volumes=None,timeout=7200):
    # the operator/infra09:3x: this named key is allowed for SMOKE ONLY. The separate
    # full-run function above retains both independent approval gates.
    reference=modal.Secret.from_name('bench-secret',required_keys=['OPENROUTER_API_KEY'])
    return _bound_referee(modal,image,runner,reference,'smoke',volumes,timeout)

def preflight_smoke(modal):
    workspace=modal.Workspace.from_context();workspace.hydrate()
    if workspace.name!='your-modal-workspace':raise BudgetHold('active Modal workspace differs')
    _,_,reference=define_smoke_referee(modal,None,None)
    reference.hydrate()
    return {'workspace':'your-modal-workspace','smoke_secret_exists':True,'key_read':False,'containers_launched':0,'model_calls':0}

def preflight(modal):
    workspace=modal.Workspace.from_context();workspace.hydrate()
    if workspace.name!='your-modal-workspace':raise BudgetHold('active Modal workspace differs from required workspace')
    _,_,reference=define_pilot_referee(modal,None,None)
    reference.hydrate()  # Metadata lookup only; no secret values.
    return {'workspace':'your-modal-workspace','pilot_secret_exists':True,'required_key_metadata_checked':True,
        'containers_launched':0,'model_calls':0,'key_read':False,'actual_paid_usd':0}
