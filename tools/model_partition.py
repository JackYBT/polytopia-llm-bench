"""Process-isolated API envelopes layered on the unchanged shared wallet.

Partitions include every historical charge/pending reserve for that runtime.
They never replace the parent's category, hard, P1, collateral or escrow guards.
"""
from decimal import Decimal
import fcntl
import json
from pathlib import Path

from bench.budget import BudgetHold,CashWalletPause,units,dollars
from bench.series_store import digest,encoded


class ModelPartitionPause(BudgetHold):
    pause_series=True
    route_local=True

    def __init__(self,message:str,*,runtime_id:str,policy_sha256:str,used:int,requested:int,limit:int):
        super().__init__(message)
        self.runtime_id,self.policy_sha256=runtime_id,policy_sha256
        self.used,self.requested,self.limit=used,requested,limit


def make_partition_policy(rows,allocations):
    cash={r['runtime_id']:r['id']for r in rows if r['lane']=='OpenRouter'}
    if (len(cash)!=sum(r['lane']=='OpenRouter'for r in rows)or not cash
            or set(allocations)!=set(cash)):
        raise BudgetHold('partitions require every exact cash runtime and no subscription model')
    canonical_aliases(cash)
    limits={name:dollars(units(value))for name,value in allocations.items()}
    if any(units(v)<=0 for v in limits.values())or sum(units(v)for v in limits.values())>units(920):
        raise BudgetHold('positive cash partitions must sum to at most920')
    result={'version':'cash-model-partitions-v1','runtime_limits_usd':limits,'model_ids':cash}
    return {**result,'sha256':digest(encoded(result))}


def require(policy):
    if (not isinstance(policy,dict)or set(policy)!={'version','runtime_limits_usd','model_ids','sha256'}
            or policy['version']!='cash-model-partitions-v1'
            or policy['sha256']!=digest(encoded({k:v for k,v in policy.items()if k!='sha256'}))):
        raise BudgetHold('exact frozen cash partition policy required')
    limits=policy['runtime_limits_usd'];models=policy['model_ids']
    if (not isinstance(limits,dict)or not limits or set(limits)!=set(models)
            or any(not isinstance(k,str)or not k or not isinstance(models[k],str)
                or not models[k]or models[k].startswith(('anthropic/','openai/'))for k in limits)
            or any(units(v)<=0 for v in limits.values())
            or sum(units(v)for v in limits.values())>units(920)):
        raise BudgetHold('invalid or oversized cash model partitions')
    canonical_aliases(models)
    return {name:units(value)for name,value in limits.items()}


def canonical_aliases(models):
    """Both frozen public and runtime names denote the same historical spend."""
    aliases={}
    for runtime,public in models.items():
        for name in(runtime,public):
            if name in aliases and aliases[name]!=runtime:
                raise BudgetHold('model aliases are ambiguous across partitions')
            aliases[name]=runtime
    return aliases


def scoped_recovery(delegate,policy,own_runtime=None):
    """Other exact pending partitions retain reserve without PID coupling.

    No row is refunded, replayed, settled or cleared here. The supervisor books
    a dead owner; the unchanged shared wallet continues collateralizing it.
    """
    limits=require(policy);report=delegate.report()
    if report['hold']:raise BudgetHold(report['hold'])
    require_global_capacity(delegate,report)
    for row in report['attempts']:
        if row['category']!='api'or row['charged_usd']is not None:continue
        meta=row['meta'];runtime=meta.get('model')
        if (row['state']!='pending'or runtime not in limits
                or meta.get('model_partition_sha256')!=policy['sha256']):
            raise BudgetHold('unpaid API row is not an exact collateralized partition')
        if runtime!=own_runtime:continue
        session=meta.get('session_id')
        with delegate.read_connect()as db:
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table'AND name='active_api_sessions'").fetchone()
            proof=db.execute('SELECT proof FROM active_api_sessions WHERE session_id=?',(session,)).fetchone()if exists else None
        if proof is None:raise BudgetHold('own unpaid API row has no trusted active session')
        from tools.calibration_budget import verified_status
        saved=json.loads(proof[0]);verified_status(Path(saved['status_path']),saved)
    if own_runtime is not None:require_cash_available(report)


class ScopedModelBudget:
    """Transparent parent-wallet proxy; only API admission is additionally scoped.

    A per-runtime file lock spans the parent's real atomic admission. Different
    runtimes never share this lock, so one route waiting cannot block another.
    Settlements and durable unknown bookings retain the exact parent methods.
    """
    def __init__(self,delegate,runtime_id,policy):
        limits=require(policy)
        if runtime_id not in limits:raise BudgetHold('runtime has no cash partition')
        self.delegate=delegate;self.runtime_id=runtime_id;self.partition_policy=policy
        self.partition_limit=limits[runtime_id]
        with delegate.connect()as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS model_partition_policy('
                'id INTEGER PRIMARY KEY,policy_sha256 TEXT NOT NULL,policy TEXT NOT NULL)')
            old=db.execute('SELECT policy_sha256,policy FROM model_partition_policy WHERE id=1').fetchone()
            frozen=encoded(policy).decode()
            if old is not None and old!=(policy['sha256'],frozen):
                raise BudgetHold('cash partition allocation cannot change on resume')
            if old is None:db.execute('INSERT INTO model_partition_policy VALUES(1,?,?)',(policy['sha256'],frozen))

    def __getattr__(self,name):return getattr(self.delegate,name)

    def assert_recovered(self):scoped_recovery(self.delegate,self.partition_policy,self.runtime_id)

    def _scoped_used(self,db):
        rows=db.execute("SELECT reserve,charged,meta FROM attempts WHERE category='api'").fetchall()
        aliases=canonical_aliases(self.partition_policy['model_ids'])
        return sum(charged if charged is not None else reserve for reserve,charged,meta in rows
            if aliases.get(json.loads(meta).get('model'))==self.runtime_id)

    def reserve(self,category,amount,meta=None):
        if category!='api':return self.delegate.reserve(category,amount,meta)
        value=units(amount);meta=dict(meta or{})
        if meta.get('model')!=self.runtime_id:
            raise BudgetHold('cash worker cannot reserve for another model')
        if 'model_partition_sha256'in meta and meta['model_partition_sha256']!=self.partition_policy['sha256']:
            raise BudgetHold('cash worker partition identity differs')
        lock_path=self.path.with_name(self.path.name+'.model-partition-'+digest(self.runtime_id.encode())+'.lock')
        with lock_path.open('a')as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.delegate.read_connect()as db:
                saved=db.execute('SELECT policy_sha256,policy FROM model_partition_policy WHERE id=1').fetchone()
                if saved!=(self.partition_policy['sha256'],encoded(self.partition_policy).decode()):
                    raise BudgetHold('durable partition policy changed; money truth unavailable')
                used=self._scoped_used(db)
            if used+value>self.partition_limit:
                raise ModelPartitionPause('cash model partition exhausted; no dispatch',
                    runtime_id=self.runtime_id,policy_sha256=self.partition_policy['sha256'],
                    used=used,requested=value,limit=self.partition_limit)
            report=self.delegate.report()
            if report['hold']:raise BudgetHold(report['hold'])
            require_cash_available(report)
            # Payload preparation and this per-model queue can outlive the
            # earlier cached poll. Refresh after both, immediately before the
            # unchanged atomic cash guard. No credential reaches this process.
            context=getattr(self.delegate,'wait_context',None)
            runtime=getattr(getattr(context,'model',None),'full_runtime',None)
            if runtime is not None:
                runtime.key_fields(force=True)
                runtime.require_key_credit()
            # The delegate still enforces ALL original atomic money guards.
            return self.delegate.reserve(category,amount,{**meta,
                'model_partition_sha256':self.partition_policy['sha256']})

    def partition_report(self):
        with self.delegate.read_connect()as db:used=self._scoped_used(db)
        return {'runtime_id':self.runtime_id,'policy_sha256':self.partition_policy['sha256'],
            'limit_usd':dollars(self.partition_limit),'charged_plus_reserved_usd':dollars(used),
            'available_usd':dollars(max(0,self.partition_limit-used)),
            'wallet_id':self.delegate.report()['wallet_id']}


class SubscriptionBudget:
    """No cash-model API capability; other exact pending reserves remain spent."""
    def __init__(self,delegate,policy):
        require(policy);self.delegate=delegate;self.partition_policy=policy
    def __getattr__(self,name):return getattr(self.delegate,name)
    def reserve(self,category,amount,meta=None):
        if category=='api':raise BudgetHold('subscription worker has no API reservation capability')
        return self.delegate.reserve(category,amount,meta)
    def assert_recovered(self):scoped_recovery(self.delegate,self.partition_policy)


def require_cash_available(report:dict)->None:
    """Cash capability only; global truth and all original caps stay visible."""
    if report['hold']:raise BudgetHold(report['hold'])
    api=report['categories']['api']
    if report.get('cash_hold') or units(api['charged_usd'])+units(api['pending_usd'])>=units(api['limit_usd']):
        raise CashWalletPause('cash API admission paused; no dispatch')


def validate_partition_pause(wallet,error:ModelPartitionPause,row:dict)->None:
    """Do not turn identity/corruption errors into harmless local exhaustion."""
    if not isinstance(wallet,ScopedModelBudget) or row['lane']!='OpenRouter':
        raise BudgetHold('partition pause has no exact cash owner')
    report=wallet.report()
    if report['hold']:raise BudgetHold(report['hold'])
    require_global_capacity(wallet,report,error.requested)
    with wallet.delegate.read_connect()as db:
        saved=db.execute('SELECT policy_sha256,policy FROM model_partition_policy WHERE id=1').fetchone()
    if saved!=(wallet.partition_policy['sha256'],encoded(wallet.partition_policy).decode()):
        raise BudgetHold('durable partition policy changed; money truth unavailable')
    proof=wallet.partition_report()
    if (row['runtime_id']!=wallet.runtime_id
            or row['id']!=wallet.partition_policy['model_ids'][wallet.runtime_id]
            or error.runtime_id!=wallet.runtime_id
            or error.policy_sha256!=wallet.partition_policy['sha256']
            or error.limit!=wallet.partition_limit
            or any(type(v)is not int or v<0 for v in(error.used,error.requested,error.limit))
            or error.used+error.requested<=error.limit
            or units(proof['charged_plus_reserved_usd'])<error.used):
        raise BudgetHold('partition exhaustion proof differs from exact owner/policy')


def require_global_capacity(wallet,report:dict,requested:int=0)->None:
    """A local pause cannot hide a concurrent financial/cap failure."""
    if report['hold']:raise BudgetHold(report['hold'])
    if type(requested)is not int or requested<0:raise BudgetHold('invalid reservation proof')
    used=units(report['charged_usd'])+units(report['pending_usd'])
    if used>=min(wallet.total,wallet.reservation_stop())or used+requested>min(wallet.total,wallet.reservation_stop()):
        raise BudgetHold('shared campaign money cap/stop')
    from tools.compute_allowance import category_limit
    if any(units(v['charged_usd'])+units(v['pending_usd'])>category_limit(report,k)
           for k,v in report['categories'].items()):
        raise BudgetHold('shared category exceeds immutable limit')
