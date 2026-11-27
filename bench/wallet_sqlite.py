"""Reviewed wallet connection policy. Import is inert; no canonical migration.

Only BEGIN IMMEDIATE may retry, and only while no transaction has begun. DML,
COMMIT, reserve/settle callbacks and responses are never replayed here.
"""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time

BUSY_SECONDS=30
BEGIN_ATTEMPTS=2
BEGIN_RETRY_SECONDS=.05


def busy(error):
    code=getattr(error,'sqlite_errorcode',None)
    return isinstance(code,int)and code&255 in(sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED)


def _begin_once(db,sql,parameters):
    return sqlite3.Connection.execute(db,sql,parameters)


class WalletConnection(sqlite3.Connection):
    def execute(self,sql,parameters=(),/):
        if not isinstance(sql,str)or sql.strip().rstrip(';').upper()!='BEGIN IMMEDIATE':
            return super().execute(sql,parameters)
        for attempt in range(BEGIN_ATTEMPTS):
            try:return _begin_once(self,sql,parameters)
            except sqlite3.OperationalError as error:
                if(self.in_transaction or not busy(error)or attempt+1>=BEGIN_ATTEMPTS):raise
                time.sleep(BEGIN_RETRY_SECONDS)


def writer(path):
    """Open exact WAL/FULL connection; caller owns transaction and close.

    WAL conversion is a real database operation. Call only after independent
    money admission. A failed mode/sync setup closes and fails, never retries.
    """
    db=sqlite3.connect(Path(path),timeout=BUSY_SECONDS,isolation_level='DEFERRED',factory=WalletConnection)
    try:
        db.execute('PRAGMA busy_timeout=30000')
        mode=db.execute('PRAGMA journal_mode=WAL').fetchone()[0]
        if mode.lower()!='wal':raise sqlite3.OperationalError('wallet WAL mode unavailable')
        db.execute('PRAGMA synchronous=FULL')
        if db.execute('PRAGMA synchronous').fetchone()[0]!=2:raise sqlite3.OperationalError('wallet FULL sync unavailable')
        return db
    except BaseException:db.close();raise


def reader(path):
    """Fresh live mode=ro view, never immutable, never journal-mode mutation.

    Old retained DELETE-journal parents remain readable before migration. This
    connection cannot convert them or alter money even if caller attempts DML.
    """
    db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=BUSY_SECONDS)
    try:
        db.execute('PRAGMA busy_timeout=30000');db.execute('PRAGMA query_only=ON')
        return db
    except BaseException:db.close();raise
