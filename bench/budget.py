"""One durable, atomic campaign wallet. No credential or private state is stored."""
from decimal import Decimal, ROUND_CEILING
import json,os,sqlite3,time,uuid
from contextlib import contextmanager
from pathlib import Path
from .wallet_sqlite import writer,reader

class BudgetHold(RuntimeError):pass

class CashWalletPause(BudgetHold):
    """API admission is unavailable; subscriptions retain non-API capability."""
    pause_series = True
    def __init__(self,message,*,requested=None):
        super().__init__(message)
        self.requested=requested
SCALE=Decimal(10)**9

def units(amount):
    value=Decimal(str(amount))
    if not value.is_finite() or value<0:raise ValueError('finite nonnegative dollars required')
    return int((value*SCALE).to_integral_value(rounding=ROUND_CEILING))

def dollars(amount):return str(Decimal(amount)/SCALE)

class SharedBudget:
    def __init__(self,path:Path,total,limits:dict,*,stop_at=None,after_commit=None):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.after_commit=after_commit
        self.total=units(total);self.limits={k:units(v)for k,v in limits.items()}
        if sum(self.limits.values())>self.total:raise ValueError('category envelopes exceed campaign cap')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY,total INTEGER,limits TEXT,hold TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY,category TEXT,reserve INTEGER,charged INTEGER,state TEXT,meta TEXT,generation TEXT,created REAL)')
            row=db.execute('SELECT total,limits FROM config WHERE id=1').fetchone()
            encoded=json.dumps(self.limits,sort_keys=True)
            if row and row!=(self.total,encoded):raise ValueError('cannot silently change a campaign cap')
            if not row:db.execute('INSERT INTO config VALUES(1,?,?,NULL)',(self.total,encoded))
            db.execute('CREATE TABLE IF NOT EXISTS stops(id INTEGER PRIMARY KEY,threshold INTEGER)')
            stored=db.execute('SELECT threshold FROM stops WHERE id=1').fetchone()
            threshold=self.total if stop_at is None else units(stop_at)
            if threshold>self.total:raise ValueError('stop threshold exceeds hard cap')
            if stored and stop_at is not None and stored[0]!=threshold:raise ValueError('cannot change stop threshold')
            self.stop_at=stored[0]if stored else threshold
            if not stored:db.execute('INSERT INTO stops VALUES(1,?)',(threshold,))
            db.execute('CREATE TABLE IF NOT EXISTS cash_holds('
                       'id INTEGER PRIMARY KEY,reason TEXT NOT NULL,evidence TEXT NOT NULL)')
        os.chmod(self.path,0o600)

    @contextmanager
    def connect(self):
        db=writer(self.path)
        try:
            with db:yield db
        finally:db.close()

    @contextmanager
    def read_connect(self):
        db=reader(self.path)
        try:yield db
        finally:db.close()

    def flush(self):
        if self.after_commit:self.after_commit()

    def reservation_stop(self):
        """Default immutable stop; a separately authorized policy may specialize."""
        return self.stop_at

    def category_reservation_limit(self, category: str, db: sqlite3.Connection) -> int:
        """Default category guard; a reviewed exact allowance may specialize."""
        return self.limits[category]

    def reserve(self,category,amount,meta=None):
        if category not in self.limits:raise ValueError('unknown budget category')
        value=units(amount);identifier=uuid.uuid4().hex
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            hold=db.execute('SELECT hold FROM config').fetchone()[0]
            if hold:raise BudgetHold(hold)
            rows=db.execute('SELECT category,COALESCE(charged,reserve) FROM attempts').fetchall()
            used=sum(x[1]for x in rows);category_used=sum(x[1]for x in rows if x[0]==category)
            category_limit=self.category_reservation_limit(category,db)
            if used+value>self.total:raise BudgetHold('campaign reservation cap')
            if category!='api'and category_used+value>category_limit:raise BudgetHold('campaign reservation cap')
            if used+value>self.reservation_stop():raise BudgetHold('campaign stop threshold; no dispatch')
            if category=='api' and db.execute('SELECT 1 FROM cash_holds WHERE id=1').fetchone():
                raise CashWalletPause('cash API admission paused; no dispatch')
            if category_used+value>category_limit:
                raise CashWalletPause('campaign API reservation cap; no dispatch',requested=value)
            db.execute('INSERT INTO attempts VALUES(?,?,?,NULL,?,?,NULL,?)',(identifier,category,value,'pending',json.dumps(meta or {},sort_keys=True),time.time()))
        self.flush()
        return identifier

    def settle(self,identifier,amount,generation=None):
        value=units(amount);over=False
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT reserve,charged FROM attempts WHERE id=?',(identifier,)).fetchone()
            if row is None or row[1] is not None:raise ValueError('unknown/already settled reservation')
            db.execute('UPDATE attempts SET charged=?,state=?,generation=? WHERE id=?',(value,'settled',generation,identifier))
            over=value>row[0]
            if over:db.execute('UPDATE config SET hold=?',('actual charge exceeded reservation',))
            elif not db.execute("SELECT 1 FROM attempts WHERE state='uncertain'").fetchone():
                db.execute("UPDATE config SET hold=NULL WHERE hold='uncertain request cost'")
        self.flush()
        if over:raise BudgetHold('actual charge exceeded reservation; charge retained')

    def uncertain(self,identifier,generation=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE attempts SET state='uncertain',generation=COALESCE(?,generation) WHERE id=? AND charged IS NULL",(generation,identifier))
            db.execute("UPDATE config SET hold=COALESCE(hold,'uncertain request cost')")
        self.flush()

    def shrink_compute_bound(self,identifier,amount,evidence):
        """Reduce a pending compute envelope after terminal resource evidence.

        This is NOT a bill settlement: keep the smaller proven upper bound
        pending until native billing arrives. Never apply to API/unknown costs.
        """
        value=units(amount)
        if value<=0 or not isinstance(evidence,dict) or evidence.get('containers_remaining')!=0 or evidence.get('max_containers')!=1:
            raise ValueError('positive compute bound and terminal single-container evidence required')
        seconds=Decimal(str(evidence.get('wall_seconds_upper',-1)))
        rate=Decimal(str(evidence.get('usd_per_second_upper',-1)))
        if not seconds.is_finite()or not rate.is_finite()or seconds<=0 or rate<=0 or value<units(seconds*rate):
            raise ValueError('compute amount must cover the complete wall/resource upper bound')
        with self.connect()as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT category,reserve,charged,state,meta FROM attempts WHERE id=?',(identifier,)).fetchone()
            if row is None or row[0]!='compute' or row[2]is not None or row[3]!='pending' or value>row[1]:
                raise ValueError('only pending compute reservations may shrink')
            meta=json.loads(row[4]);meta['prior_bound_usd']=dollars(row[1]);meta['terminal_bound_evidence']=evidence
            db.execute('UPDATE attempts SET reserve=?,meta=? WHERE id=?',(value,json.dumps(meta,sort_keys=True),identifier))
        self.flush()

    def halt(self,reason):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE config SET hold=COALESCE(hold,?)',(reason,))
        self.flush()

    def pause_cash(self, reason:str, evidence:str)->None:
        """Persist a cash-only capability pause without changing global truth."""
        if not reason.strip() or not evidence.strip():raise ValueError('cash pause reason and evidence required')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO cash_holds VALUES(1,?,?)',(reason,evidence))
        self.flush()

    def release_reviewed_cash_hold(self, reason:str, evidence:str)->None:
        """Explicit operator recovery; never clear a genuine global hold."""
        if not reason.strip() or not evidence.strip():raise ValueError('cash recovery reason and evidence required')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM attempts WHERE category='api' AND charged IS NULL").fetchone():
                raise BudgetHold('reconcile all API receipts before releasing cash hold')
            old=db.execute('SELECT reason FROM cash_holds WHERE id=1').fetchone()
            if old is None:raise ValueError('no cash hold to release')
            db.execute('CREATE TABLE IF NOT EXISTS recoveries(created REAL,previous_hold TEXT,reason TEXT,evidence TEXT)')
            db.execute('INSERT INTO recoveries VALUES(?,?,?,?)',(time.time(),'cash: '+old[0],reason,evidence))
            db.execute('DELETE FROM cash_holds WHERE id=1')
        self.flush()

    def assert_recovered(self):
        # Called by the campaign entry point on restart, before constructing models.
        with self.read_connect() as db:
            if db.execute("SELECT 1 FROM attempts WHERE charged IS NULL AND category='api'").fetchone():
                raise BudgetHold('pending receipts require recovery before resume')
            hold=db.execute('SELECT hold FROM config').fetchone()[0]
            if hold:raise BudgetHold(hold)

    def release_reviewed_hold(self,reason:str,evidence:str):
        """Explicit trusted-operator recovery, never an automatic retry/reset.
        Reconcile every unknown API bill first; preserve caps and audit evidence.
        """
        if not reason.strip() or not evidence.strip():raise ValueError('review reason and evidence required')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM attempts WHERE category='api' AND charged IS NULL").fetchone():
                raise BudgetHold('reconcile all API receipts before releasing hold')
            db.execute('CREATE TABLE IF NOT EXISTS recoveries(created REAL,previous_hold TEXT,reason TEXT,evidence TEXT)')
            old=db.execute('SELECT hold FROM config').fetchone()[0]
            db.execute('INSERT INTO recoveries VALUES(?,?,?,?)',(time.time(),old,reason,evidence))
            db.execute('UPDATE config SET hold=NULL')
        self.flush()

    def report(self):
        with self.read_connect() as db:
            rows=db.execute('SELECT id,category,reserve,charged,state,meta,generation FROM attempts').fetchall()
            hold=db.execute('SELECT hold FROM config').fetchone()[0]
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cash_holds'").fetchone()
            cash=db.execute('SELECT reason,evidence FROM cash_holds WHERE id=1').fetchone() if exists else None
            allowance=None
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'AND name='bench_compute_allowance_20261115'").fetchone():
                from tools.compute_allowance import read_allowance
                import hashlib
                allowance=read_allowance(db,hashlib.sha256(str(self.path.resolve()).encode()).hexdigest())
        categories={}
        for category,limit in self.limits.items():
            subset=[r for r in rows if r[1]==category]
            charged=sum(r[3]or 0 for r in subset);pending=sum(r[2]for r in subset if r[3]is None)
            categories[category]={'limit_usd':dollars(limit),'charged_usd':dollars(charged),'pending_usd':dollars(pending),'available_usd':dollars(max(0,limit-charged-pending))}
        import hashlib
        report={'wallet_id':hashlib.sha256(str(self.path.resolve()).encode()).hexdigest(),'categories':categories,'cap_usd':dollars(self.total),'stop_at_usd':dollars(self.stop_at),'hold':hold,'cash_hold':None if cash is None else {'reason':cash[0],'evidence':cash[1]},'charged_usd':dollars(sum(r[3]or 0 for r in rows)),
                'pending_usd':dollars(sum(r[2]for r in rows if r[3]is None)),
                'available_usd':dollars(max(0,self.total-sum(r[3]if r[3]is not None else r[2]for r in rows))),
                'attempts':[{'id':r[0],'category':r[1],'reservation_usd':dollars(r[2]),'charged_usd':None if r[3]is None else dollars(r[3]),'state':r[4],'meta':json.loads(r[5]),'generation_id':r[6]}for r in rows]}
        if allowance is not None:
            from tools.compute_allowance import annotate_report
            annotate_report(report,allowance)
        return report
