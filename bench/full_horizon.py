"""One wallet-bound physical compute horizon, retained across every restart."""
from datetime import datetime,timezone
from pathlib import Path
import math,time
from .budget import BudgetHold
from .series_store import atomic,digest,encoded,read

DAYS_SECONDS=14*86400
CLEANUP_SECONDS=1200 # includes900s maximum request plus bounded owned-app cleanup


def load_horizon(path:Path,wallet_id:str,*,now:float|None=None,create=False)->dict:
    stamp=time.time()if now is None else now
    path=Path(path)
    if not path.exists():
        if not create:raise BudgetHold('original full physical horizon missing')
        value={'version':1,'wallet_id':wallet_id,'started_epoch':stamp,
               'physical_deadline_epoch':stamp+DAYS_SECONDS,
               'dispatch_deadline_epoch':stamp+DAYS_SECONDS-CLEANUP_SECONDS,
               'cleanup_reserve_seconds':CLEANUP_SECONDS}
        try:atomic(path,value,immutable=True)
        except FileExistsError:pass # racing startup may read, never renew
    value=read(path)
    start=value.get('started_epoch')
    if value.get('wallet_id')!=wallet_id or type(start)not in(int,float)or not math.isfinite(start):raise BudgetHold('full physical horizon identity invalid')
    if value.get('physical_deadline_epoch')!=start+DAYS_SECONDS or value.get('dispatch_deadline_epoch')!=start+DAYS_SECONDS-CLEANUP_SECONDS or value.get('cleanup_reserve_seconds')!=CLEANUP_SECONDS:raise BudgetHold('full physical horizon changed')
    if stamp>=value['dispatch_deadline_epoch']:raise BudgetHold('original full14day horizon exhausted; no renewal')
    return value


def horizon_sha(value:dict)->str:return digest(encoded(value))
