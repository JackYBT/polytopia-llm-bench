"""Reporting-only OpenAI credit ledger. Campaign caps live in SharedBudget.

the operator's 02:3x correction: no per-key dollar threshold. Only a provider billing
error exhausts a key. Neither credentials nor provider error text enter here.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time
import uuid


class CreditLedger:
    def __init__(self,path:Path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect()as db:
            db.executescript('CREATE TABLE IF NOT EXISTS keys(slot INTEGER PRIMARY KEY,exhausted INTEGER,reason TEXT);'
                'CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY,slot INTEGER,model TEXT,state TEXT,generation TEXT,usage TEXT,list_price_usd TEXT,created REAL);')
            for slot in (1,2):db.execute('INSERT OR IGNORE INTO keys VALUES(?,0,NULL)',(slot,))
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path,timeout=10)
        try:
            with db:yield db
        finally:db.close()

    def available(self)->list[int]:
        with self.connect()as db:return [r[0]for r in db.execute('SELECT slot FROM keys WHERE exhausted=0 ORDER BY slot')]

    def exhaust(self,slot:int,reason:str)->None:
        if slot not in (1,2)or reason not in ('insufficient_quota','billing_error'):raise ValueError('canonical key exhaustion required')
        with self.connect()as db:db.execute('UPDATE keys SET exhausted=1,reason=? WHERE slot=?',(reason,slot))

    def record(self,slot:int,model:str,state:str,*,generation:str|None=None,usage:dict|None=None,cost:str|None=None)->None:
        if slot not in (1,2)or state not in ('success','billing_error','transport_error','unknown'):raise ValueError('invalid ledger event')
        with self.connect()as db:db.execute('INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)',
            (uuid.uuid4().hex,slot,model,state,generation,json.dumps(usage or {},sort_keys=True),cost,time.time()))

    def report(self)->dict:
        from decimal import Decimal
        with self.connect()as db:
            keys=list(db.execute('SELECT slot,exhausted,reason FROM keys ORDER BY slot'))
            calls=list(db.execute('SELECT slot,state,list_price_usd FROM calls'))
        return {'purpose':'reporting only; no per-key spend stop',
            'basis':'native token usage at standard list-price upper rates; uncached input at write price, not an invoice', 'keys':[
            {'slot':slot,'exhausted':bool(exhausted),'reason':reason,
             'attempts':sum(s==slot for s,_,_ in calls),'generations':sum(s==slot and state=='success'for s,state,_ in calls),
             'billing_failures':sum(s==slot and state=='billing_error'for s,state,_ in calls),
             'transport_errors':sum(s==slot and state=='transport_error'for s,state,_ in calls),
             'list_price_consumption_usd':str(sum((Decimal(cost)for s,_,cost in calls if s==slot and cost is not None),Decimal(0))),
             'unknown_requests':sum(s==slot and state=='unknown'for s,state,_ in calls)}for slot,exhausted,reason in keys]}
