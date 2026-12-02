#!/usr/bin/env python3
"""The nightly delta's second half: daily prices, graded crawl rows and read dates, sales counts.

build_unified_history.py stages the night's changes to price_history_unified
(and the match rows) in unified_delta.db, and push_data.sh applies that on the
server instead of shipping the multi-GB pricecharting.db. Nothing else in the
database rode along, so between two full pushes (Sundays) the server's other
tables stood still: on Thursday 2026-11-12 its newest daily Near Mint price
was Monday's, card charts were missing the days since, a printing's "now"
price was three days old and "copies sold each week" four.

What changed since the last ship is read off a cursor, one per table:

  a rowid table      every writer uses INSERT OR REPLACE, so a new or
                     re-written row always lands ABOVE the highest rowid the
                     table had before; the mark is a rowid.
  a WITHOUT ROWID    (the three big ones since 2026-11-29, when they were
  table              rebuilt to store each row once) has no rowid. Two
                     triggers note the key of every row inserted or updated
                     in delta_log_<table>, numbered by an AUTOINCREMENT seq;
                     the mark is a seq, and shipped entries are pruned.

The server's copy is a byte copy of ours as of the last full push, so the
rows past the last shipped mark are exactly what it is missing, whatever
their dates. Deletions do not ride (hand review tools only); the next full
push restores parity, as it does for everything else.

  stage      rows above the shipped marks -> ml_data/delta_extras.db
  apply-sql  the SQL the server runs against that file [its path there]
  mark       the staged file was applied: move the marks up, drop the file
  capture    before a full push: note the marks the pushed file carries
  mark-full  the full push landed: adopt the captured marks
  set        hand repair: set T=ROWID [T=ROWID ...]
  status     the marks and how far the local tables are past them
  install    create the change log + triggers on any WITHOUT ROWID table
             that lacks them (the rebuild does this; safe to repeat)

push_data.sh drives all of it; a failure here never fails the push (the marks
stay put, so the next night's file carries the same rows again).
"""
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

from _paths import DATA_DIR as BASE  # data lives in the sibling one-piece/ dir

from _paths import PC_DB
EXTRAS_DB = os.path.join(BASE, "ml_data", "delta_extras.db")
STATE = os.path.join(BASE, "ml_data", "delta_extras_state.json")
PENDING = os.path.join(BASE, "ml_data", "delta_extras_pending.json")

# Every table of pricecharting.db the site reads that the unified delta does
# not carry. Sales ride in every condition: the card page's "copies sold"
# line adds the other four to the Near Mint count. graded_crawled is the day
# each card's PriceCharting page was last READ: the card page dates a graded
# price by it, so an unchanged price still shows how fresh it is. Until
# 2026-12-01 it only reached the server on a full push (a rowid table, one
# small row per page read; it sits before the sales tables so the cap never
# holds it back behind them).
TABLES = ("tcg_nm_history", "graded_price_history", "graded_crawled",
          "tcg_sales_scan", "tcg_sales_history")
READ_STEP = 200_000    # rowids per read: short shared locks next to a crawl
# The server's database runs a rollback journal, where a writer shuts readers
# out from the moment its page cache overflows until it commits. Each new row
# dirties about one index page, so 10,000-row transactions on the default
# 8 MB cache held that lock nearly non-stop and card pages took 10-17 s
# (measured 2026-11-12). Small transactions on a cache that holds all of
# their pages only lock readers out for the commit's write.
APPLY_STEP = 5_000     # rows per transaction on the server
APPLY_CACHE_KB = 131_072
MAX_ROWS = 8_000_000   # further behind than this is a full push's job


def source():
    return sqlite3.connect(f"file:{os.path.normpath(PC_DB)}?mode=ro", uri=True, timeout=120)


def log_of(t):
    return f"delta_log_{t}"


def has_log(conn, t):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                             (log_of(t),)).fetchone())


def has_rowid(conn, t):
    try:
        conn.execute(f"SELECT rowid FROM {t} LIMIT 0")
        return True
    except sqlite3.OperationalError:
        return False


def key_cols(conn, t):
    """The primary key's columns, in key order."""
    return [r[1] for r in sorted((r for r in conn.execute(f"PRAGMA table_info({t})") if r[5]),
                                 key=lambda r: r[5])]


def install(conn, tables=TABLES):
    """Change log + triggers for each WITHOUT ROWID table that lacks them.
    -> the tables it set up."""
    done = []
    for t in tables:
        # A table this file does not have (an old copy, a test fixture) has
        # nothing to log; without this its empty key list was a syntax error.
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            (t,)).fetchone():
            continue
        if has_rowid(conn, t) or has_log(conn, t):
            continue
        keys = key_cols(conn, t)
        cols, new = ", ".join(keys), ", ".join(f"NEW.{k}" for k in keys)
        conn.executescript(f"""
            CREATE TABLE {log_of(t)} (seq INTEGER PRIMARY KEY AUTOINCREMENT, {cols});
            CREATE TRIGGER {log_of(t)}_ai AFTER INSERT ON {t}
              BEGIN INSERT INTO {log_of(t)} ({cols}) VALUES ({new}); END;
            CREATE TRIGGER {log_of(t)}_au AFTER UPDATE ON {t}
              BEGIN INSERT INTO {log_of(t)} ({cols}) VALUES ({new}); END;""")
        done.append(t)
    conn.commit()
    return done


def high_mark(conn, t):
    if has_log(conn, t):
        # sqlite_sequence remembers the highest seq ever handed out, so the
        # mark keeps climbing after shipped entries are pruned.
        row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (log_of(t),)).fetchone()
        return row[0] if row else 0
    if not has_rowid(conn, t):
        return None          # rebuilt without a change log: nothing to count from
    return conn.execute(f"SELECT COALESCE(MAX(rowid), 0) FROM {t}").fetchone()[0]


def high_marks(conn):
    return {t: high_mark(conn, t) for t in TABLES}


def prune(marks):
    """Drop the change-log entries at or below the shipped marks. Best effort:
    a miss only leaves entries the next prune takes."""
    try:
        conn = sqlite3.connect(os.path.normpath(PC_DB), timeout=120)
        for t in TABLES:
            if t in marks and has_log(conn, t):
                conn.execute(f"DELETE FROM {log_of(t)} WHERE seq <= ?", (marks[t],))
        conn.commit()
        conn.close()
    except sqlite3.Error as e:
        print(f"delta extras: change log not pruned ({e}); the next ship prunes it")


def read_state():
    with open(STATE) as f:
        return json.load(f)["marks"]


def write_state(marks, via):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"marks": marks, "via": via,
                   "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}, f, indent=1)
    os.replace(tmp, STATE)


def stage():
    if os.path.exists(EXTRAS_DB):
        os.remove(EXTRAS_DB)
    if not os.path.exists(STATE):
        print("delta extras: no marks yet (the next full push sets them)")
        return 3
    marks = read_state()
    src = source()
    upto = high_marks(src)
    # A table with no usable mark waits ALONE too. It used to stop the whole
    # file, so one table new to TABLES (or rebuilt without its change log)
    # would have held the daily prices back with it.
    ready = []
    for t in TABLES:
        if t not in marks or upto[t] is None or upto[t] < marks[t]:
            print(f"delta extras: {t} has no usable mark (new here, or rebuilt?); "
                  f"it waits for a full push")
        else:
            ready.append(t)
    # The cap is spent in TABLES order, the daily prices first and the sales
    # counts last, and a table whose backlog does not fit waits for the full
    # push ALONE. It used to be all or nothing: from 2026-11-20 the all-day
    # sales crawl rewrote millions of sales rows a day, the sum went over the
    # cap, and on two nights of four the daily prices did not ship either.
    ship, room = [], MAX_ROWS
    for t in ready:
        behind = upto[t] - marks[t]
        if behind <= room:
            ship.append(t)
            room -= behind
        else:
            print(f"delta extras: {t} is {behind:,} rows behind, more than is left of the "
                  f"{MAX_ROWS:,} cap; it waits for a full push")
    if not ship:
        return 4
    out = sqlite3.connect(EXTRAS_DB)
    out.execute("CREATE TABLE meta (tbl TEXT PRIMARY KEY, lo INTEGER, upto INTEGER, n INTEGER)")
    for t in ship:
        cols = [r[1] for r in src.execute(f"PRAGMA table_info({t})")]
        out.execute(f"CREATE TABLE x_{t} ({', '.join(cols)})")
        ins = f"INSERT INTO x_{t} VALUES ({','.join('?' * len(cols))})"
        if has_log(src, t):
            # A key logged twice in one read comes out once; across reads a
            # repeat is harmless (the server's INSERT OR REPLACE is idempotent).
            on = " AND ".join(f"l.{k} = t.{k}" for k in key_cols(src, t))
            sel = (f"SELECT DISTINCT {', '.join('t.' + c for c in cols)} FROM {log_of(t)} l "
                   f"JOIN {t} t ON {on} WHERE l.seq > ? AND l.seq <= ?")
        else:
            sel = f"SELECT {', '.join(cols)} FROM {t} WHERE rowid > ? AND rowid <= ? ORDER BY rowid"
        n = 0
        for a in range(marks[t], upto[t], READ_STEP):
            rows = src.execute(sel, (a, min(a + READ_STEP, upto[t]))).fetchall()
            out.executemany(ins, rows)
            n += len(rows)
        out.execute("INSERT INTO meta VALUES (?,?,?,?)", (t, marks[t], upto[t], n))
        print(f"  {t}: {n:,} row(s) ({'change' if has_log(src, t) else 'rowid'} {marks[t]:,} -> {upto[t]:,})")
    out.commit()
    out.close()
    src.close()
    print(f"delta extras staged -> {os.path.normpath(EXTRAS_DB)} "
          f"({os.path.getsize(EXTRAS_DB) / 1e6:.1f} MB)")
    return 0


def apply_sql(remote="/tmp/delta_extras.db"):
    d = sqlite3.connect(f"file:{EXTRAS_DB}?mode=ro", uri=True)
    print(f"ATTACH '{remote}' AS d;")
    print(".timeout 60000")
    print(f"PRAGMA cache_size = -{APPLY_CACHE_KB};")
    # After a full push the server's file carries our change log and its
    # triggers. Nothing ships onward from the server, so there they would
    # only pile up entries; the next full push brings them back, and this
    # drops them again. A no-op on a copy that never had them.
    print("BEGIN IMMEDIATE;")
    for t in TABLES:
        print(f"DROP TRIGGER IF EXISTS {log_of(t)}_ai; DROP TRIGGER IF EXISTS {log_of(t)}_au; "
              f"DROP TABLE IF EXISTS {log_of(t)};")
    print("COMMIT;")
    for t, n in d.execute("SELECT tbl, n FROM meta ORDER BY rowid"):
        cols = ", ".join(r[1] for r in d.execute(f"PRAGMA table_info(x_{t})"))
        for a in range(0, n, APPLY_STEP):
            print(f"BEGIN IMMEDIATE; INSERT OR REPLACE INTO {t} ({cols}) "
                  f"SELECT {cols} FROM d.x_{t} WHERE rowid > {a} AND rowid <= {a + APPLY_STEP}; COMMIT;")
    print("SELECT 'extras applied';")
    return 0


def mark():
    d = sqlite3.connect(f"file:{EXTRAS_DB}?mode=ro", uri=True)
    marks = read_state()
    marks.update({t: upto for t, upto in d.execute("SELECT tbl, upto FROM meta")})
    d.close()
    write_state(marks, "delta")
    os.remove(EXTRAS_DB)  # shipped; ml_data rides other syncs, keep it lean
    prune(marks)
    print(f"delta extras: marks -> {marks}")
    return 0


def capture():
    if os.path.exists(PENDING):
        os.remove(PENDING)
    src = source()
    with open(PENDING, "w") as f:
        json.dump(high_marks(src), f)
    return 0


def mark_full():
    if not os.path.exists(PENDING):
        print("delta extras: no capture to adopt")
        return 1
    with open(PENDING) as f:
        marks = json.load(f)
    if any(v is None for v in marks.values()):
        print("delta extras: a table has no cursor (run `delta_extras.py install`); marks not set")
        return 1
    write_state(marks, "full")
    os.remove(PENDING)
    prune(marks)
    print(f"delta extras: marks (full push) -> {marks}")
    return 0


def set_marks(pairs):
    marks = read_state() if os.path.exists(STATE) else {}
    for p in pairs:
        t, _, v = p.partition("=")
        if t not in TABLES:
            sys.exit(f"unknown table {t!r}")
        marks[t] = int(v)
    write_state(marks, "hand")
    print(f"delta extras: marks -> {marks}")
    return 0


def status():
    if not os.path.exists(STATE):
        print("no marks yet")
        return 0
    with open(STATE) as f:
        st = json.load(f)
    src = source()
    now = high_marks(src)
    print(f"marks set {st['updated']} via {st['via']}")
    for t in TABLES:
        if now[t] is None:
            print(f"  {t}: no cursor (WITHOUT ROWID and no change log; run install)")
            continue
        print(f"  {t} ({'change log' if has_log(src, t) else 'rowid'}): shipped to "
              f"{st['marks'].get(t, 0):,}, local at {now[t]:,} (+{now[t] - st['marks'].get(t, 0):,})")
    return 0


def install_cmd():
    conn = sqlite3.connect(os.path.normpath(PC_DB), timeout=120)
    done = install(conn)
    conn.close()
    print(f"delta extras: change log set up on {', '.join(done) if done else 'nothing (all tables have a cursor)'}")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    run = {"stage": stage, "apply-sql": apply_sql, "mark": mark, "capture": capture,
           "mark-full": mark_full, "status": status, "install": install_cmd}.get(cmd)
    if cmd == "set":
        sys.exit(set_marks(sys.argv[2:]))
    if cmd == "apply-sql":
        sys.exit(apply_sql(*sys.argv[2:3]))
    if not run:
        sys.exit(__doc__)
    sys.exit(run())
