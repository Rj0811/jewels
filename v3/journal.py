"""Independent append-only SQLite event journal, ordered by receipt sequence."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import json
import math
import time

KINDS={"trade","book","quote","bar","candidate","risk","paper_entry","paper_exit","paper_exit_pending","paper_partial_exit","paper_management","feed_reset","intelligence","paper_session_start","paper_session_end","paper_session_status","paper_supervisor_halt","structure_scan","structure_candidate"}

@contextmanager
def writer_lease(path):
    """Cooperating CLI writers hold an independent SQLite lock until shutdown."""
    if str(path)==":memory:":
        yield
        return
    lock=sqlite3.connect(str(Path(path).resolve())+".writer-lock.sqlite",timeout=0)
    try:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise ValueError("cannot acquire journal writer lease (another writer or inaccessible lock)") from exc
        yield
    finally:
        lock.close()


class Journal:
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS events(
          seq INTEGER PRIMARY KEY AUTOINCREMENT,
          symbol TEXT NOT NULL, kind TEXT NOT NULL,
          exchange_ts REAL NOT NULL, observed_ts REAL NOT NULL,
          source_id TEXT, payload TEXT NOT NULL,
          schema_version INTEGER NOT NULL DEFAULT 1,
          UNIQUE(symbol,kind,source_id)
        );
        CREATE INDEX IF NOT EXISTS events_symbol_seq ON events(symbol,seq);
        CREATE INDEX IF NOT EXISTS events_symbol_time ON events(symbol,observed_ts);
        CREATE INDEX IF NOT EXISTS events_symbol_kind_seq ON events(symbol,kind,seq);
        """)
    def append(self,symbol,kind,exchange_ts,payload,*,observed_ts=None,source_id=None):
        observed_ts=time.time() if observed_ts is None else observed_ts
        if kind not in KINDS or not isinstance(symbol,str) or not symbol.strip() or not isinstance(payload,dict):
            raise ValueError("invalid event")
        if not all(math.isfinite(x) and x>0 for x in (exchange_ts,observed_ts)):
            raise ValueError("invalid timestamps")
        if source_id is not None and (not isinstance(source_id,str) or not source_id):
            raise ValueError("invalid source id")
        raw=json.dumps(payload,allow_nan=False,separators=(",",":"),sort_keys=True)
        with self.db:
            cur=self.db.execute("""INSERT INTO events(symbol,kind,exchange_ts,observed_ts,source_id,payload)
                VALUES(?,?,?,?,?,?) ON CONFLICT(symbol,kind,source_id) DO NOTHING""",
                (symbol,kind,exchange_ts,observed_ts,source_id,raw))
            if cur.rowcount:
                return cur.lastrowid
            old=self.db.execute("SELECT exchange_ts,payload FROM events WHERE symbol=? AND kind=? AND source_id=?",
                                (symbol,kind,source_id)).fetchone()
            if old!=(exchange_ts,raw):
                raise ValueError("conflicting duplicate event")
            return None
    def replay(self,symbol,after_seq=0,through_seq=None,*,kinds=None):
        # Freeze the upper bound to avoid chasing new events during replay.
        if through_seq is None:
            through_seq=self.db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
        filters=""
        args=[symbol,after_seq,through_seq]
        if kinds is not None:
            kinds=tuple(kinds)
            if any(k not in KINDS for k in kinds):
                raise ValueError("unknown replay event kind")
            if not kinds:
                return
            filters=" AND kind IN ("+",".join("?" for _ in kinds)+")"
            args.extend(kinds)
        cur=self.db.execute("""SELECT seq,kind,exchange_ts,observed_ts,source_id,payload,schema_version
            FROM events WHERE symbol=? AND seq>? AND seq<=?"""+filters+" ORDER BY seq",args)
        for seq,kind,ets,ots,sid,raw,version in cur:
            yield {"seq":seq,"symbol":symbol,"kind":kind,"exchange_ts":ets,
                   "observed_ts":ots,"source_id":sid,"payload":json.loads(raw),"schema_version":version}
    def close(self):
        self.db.close()
    def __enter__(self):
        return self
    def __exit__(self,*args):
        self.close()
