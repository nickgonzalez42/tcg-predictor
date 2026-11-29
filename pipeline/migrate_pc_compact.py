#!/usr/bin/env python3
"""One-off (2026-11-29): rebuild pricecharting.db so each row is stored once.

The five big tables were rowid tables with a composite PRIMARY KEY, which
SQLite keeps as two b-trees: the table (rowid -> row) and the key's index
(key -> rowid), each about the size of the data. Three of them also carried
a (game, product_id) index that only repeated the start of that key. Half of
the 18.6 GB file was index. This writes a new file beside the old one where

  * tcg_sales_history, tcg_nm_history, graded_price_history,
    price_history_unified and tcg_depth_history are WITHOUT ROWID: the row
    lives in the key's b-tree, once, in key order;
  * the three redundant (game, product_id) indexes are gone (the key serves
    those lookups);
  * tcg_sales_history loses its "nothing" rows: a week with no copies, no
    orders, no sale prices and no market price, for a condition other than
    Near Mint, where that printing's Near Mint row for the week exists (see
    backfill_tcg_nm_history.nothing_row; no reader looks at them);
  * every other table, index and row is copied as it is, rowids included;
  * the three tables the nightly delta ships get their change log
    (delta_extras.install), seeded with the rows the server does not have
    yet (those above the old rowid marks).

    migrate_pc_compact.py           # build pricecharting.db.compact, verify it
    migrate_pc_compact.py --swap    # after a clean verify: the old file moves to
                                    # one-piece/pricecharting.db.rowid-<date> (out of the
                                    # repo tree), the new one takes its place, the delta
                                    # marks move to the new cursors

Nothing writes to the old file. Stop every writer first (the crawl agents,
the nightly): rows written after the copy starts would be left behind.
"""
import argparse
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import delta_extras as dx
from _paths import DATA_DIR, PC_DB

NEW_DB = os.path.normpath(PC_DB) + ".compact"
STAMP = NEW_DB + ".verified"
CONVERT = ("tcg_sales_history", "tcg_nm_history", "graded_price_history",
           "price_history_unified", "tcg_depth_history")
DROP_INDEXES = ("idx_tcgsales_game_pid", "idx_tcgnm_game_pid", "idx_tcgdepth_game_pid")
# The rows of tcg_sales_history that are not carried over, as SQL over alias s
# of the OLD table (o.). Kept in step with backfill_tcg_nm_history.nothing_row.
NOTHING = """(s.condition != 'Near Mint'
    AND COALESCE(s.quantity_sold, 0) = 0 AND COALESCE(s.transaction_count, 0) = 0
    AND COALESCE(s.low_sale, 0) = 0 AND COALESCE(s.high_sale, 0) = 0
    AND COALESCE(s.market_price, 0) = 0
    AND EXISTS (SELECT 1 FROM o.tcg_sales_history n
                 WHERE n.game = s.game AND n.product_id = s.product_id AND n.variant = s.variant
                   AND n.condition = 'Near Mint' AND n.bucket_date = s.bucket_date))"""
FETCH = 100_000


def keep_clause(t):
    return f" WHERE NOT {NOTHING}" if t == "tcg_sales_history" else ""


def columns(conn, schema, t):
    return [r[1] for r in conn.execute(f"PRAGMA {schema}.table_info({t})")]


def build(old_path, new_path, marks, say=lambda *_: None):
    """Write the compact copy. marks: {table: old rowid mark} for the delta's
    tables, or None to seed nothing. -> {table: rows copied}."""
    if os.path.exists(new_path):
        os.remove(new_path)
    new = sqlite3.connect(f"file:{new_path}?mode=rwc", uri=True)
    new.isolation_level = None
    page = sqlite3.connect(f"file:{old_path}?mode=ro", uri=True).execute("PRAGMA page_size").fetchone()[0]
    new.execute(f"PRAGMA page_size = {page}")
    new.execute("PRAGMA journal_mode = OFF")
    new.execute("PRAGMA synchronous = OFF")
    new.execute("PRAGMA cache_size = -524288")
    new.execute("PRAGMA threads = 4")
    new.execute(f"ATTACH 'file:{old_path}?mode=ro' AS o")
    objects = new.execute("SELECT type, name, tbl_name, sql FROM o.sqlite_master "
                          "WHERE name NOT LIKE 'sqlite_%' ORDER BY type DESC, name").fetchall()
    other = [o for o in objects if o[0] not in ("table", "index")]
    if other:
        sys.exit(f"the old file has objects this script does not copy: {[(o[0], o[1]) for o in other]}")
    counts = {}
    # The biggest table first: its sort needs the most scratch room, and the
    # new file is still empty then.
    tables = sorted((o for o in objects if o[0] == "table"),
                    key=lambda o: (o[1] not in CONVERT, CONVERT.index(o[1]) if o[1] in CONVERT else 0, o[1]))
    for _type, t, _tbl, sql in tables:
        t0 = time.time()
        cols = columns(new, "o", t)
        col_list = ", ".join(cols)
        if t in CONVERT:
            if "WITHOUT ROWID" in sql.upper():
                sys.exit(f"{t} is already WITHOUT ROWID; this file was converted before")
            new.execute(sql.rstrip().rstrip(";") + " WITHOUT ROWID")
            keys = dx.key_cols(new, t)
            # Unary plus: scan the old table once and sort, instead of walking
            # its key index with one random read of the table per row.
            order = ", ".join(f"+s.{k}" for k in keys)
            new.execute(f"INSERT INTO main.{t} ({col_list}) SELECT {', '.join('s.' + c for c in cols)} "
                        f"FROM o.{t} s{keep_clause(t)} ORDER BY {order}")
        else:
            new.execute(sql)
            if "WITHOUT ROWID" in sql.upper():
                new.execute(f"INSERT INTO main.{t} ({col_list}) SELECT {col_list} FROM o.{t}")
            else:
                new.execute(f"INSERT INTO main.{t} (rowid, {col_list}) SELECT rowid, {col_list} FROM o.{t}")
        counts[t] = new.execute(f"SELECT COUNT(*) FROM main.{t}").fetchone()[0]
        say(f"  {t}: {counts[t]:,} row(s) in {time.time() - t0:.0f}s"
            f"{' (WITHOUT ROWID)' if t in CONVERT else ''}")
    for _type, name, _tbl, sql in objects:
        if _type == "index" and sql and name not in DROP_INDEXES:
            t0 = time.time()
            new.execute(sql)
            say(f"  index {name} in {time.time() - t0:.0f}s")
    logged = dx.install(new)
    say(f"  change log on: {', '.join(logged)}")
    if marks is not None:
        for t in logged:
            keys = ", ".join(dx.key_cols(new, t))
            # Only keys that made it across: the stage step joins the log to
            # the table, but a dropped "nothing" row should not sit in it.
            n = new.execute(
                f"INSERT INTO {dx.log_of(t)} ({keys}) SELECT {', '.join('s.' + k for k in dx.key_cols(new, t))} "
                f"FROM o.{t} s WHERE s.rowid > ?"
                + (f" AND NOT {NOTHING}" if t == "tcg_sales_history" else ""), (marks[t],)).rowcount
            say(f"  {t}: {n:,} row(s) above the old mark {marks[t]:,} seeded for the next delta")
    new.execute("DETACH o")
    new.close()
    return counts


def checksum(conn, sql):
    """(rows, order-free checksum) of a query's rows."""
    n = total = x = 0
    cur = conn.execute(sql)
    while True:
        rows = cur.fetchmany(FETCH)
        if not rows:
            return n, total, x
        for r in rows:
            h = hash(r)
            total = (total + h) & 0xFFFFFFFFFFFFFFFF
            x ^= h
        n += len(rows)


def verify(old_path, new_path, say=lambda *_: None):
    """Every table: same rows in both files (the old one minus the sales
    table's nothing-rows). Stops at the first difference. -> rows compared."""
    conn = sqlite3.connect(f"file:{new_path}?mode=ro", uri=True)
    conn.execute(f"ATTACH 'file:{old_path}?mode=ro' AS o")
    check = conn.execute("PRAGMA main.integrity_check").fetchone()[0]
    if check != "ok":
        sys.exit(f"integrity_check: {check}")
    say("  integrity_check ok")
    old_tables = {r[0] for r in conn.execute("SELECT name FROM o.sqlite_master WHERE type='table' "
                                             "AND name NOT LIKE 'sqlite_%'")}
    new_tables = {r[0] for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type='table' "
                                             "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'delta_log_%'")}
    if old_tables != new_tables:
        sys.exit(f"table lists differ: {sorted(old_tables ^ new_tables)}")
    old_idx = {r[0] for r in conn.execute("SELECT name FROM o.sqlite_master WHERE type='index' AND sql IS NOT NULL")}
    new_idx = {r[0] for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type='index' AND sql IS NOT NULL")}
    if old_idx - new_idx != set(DROP_INDEXES) or new_idx - old_idx:
        sys.exit(f"index lists differ beyond the three dropped: {sorted(old_idx ^ new_idx)}")
    total = 0
    for t in sorted(old_tables):
        cols = ", ".join(columns(conn, "o", t))
        if columns(conn, "main", t) != columns(conn, "o", t):
            sys.exit(f"{t}: column lists differ")
        rowid = "" if t in CONVERT or not dx.has_rowid(conn, f"o.{t}") else "rowid, "
        a = checksum(conn, f"SELECT {rowid}{', '.join('s.' + c for c in columns(conn, 'o', t))} "
                           f"FROM o.{t} s{keep_clause(t)}")
        b = checksum(conn, f"SELECT {rowid}{cols} FROM main.{t}")
        if a != b:
            sys.exit(f"MISMATCH in {t}: old {a[0]:,} row(s) checksum {a[1]:x}/{a[2]:x}, "
                     f"new {b[0]:,} row(s) checksum {b[1]:x}/{b[2]:x}")
        say(f"  {t}: {a[0]:,} row(s) agree")
        total += a[0]
    # The dropped sales rows, counted a second way: by what the two files hold.
    was, near = conn.execute("SELECT COUNT(*), SUM(condition = 'Near Mint') FROM o.tcg_sales_history").fetchone()
    now, near_now, priced, sold = conn.execute(
        "SELECT COUNT(*), SUM(condition = 'Near Mint'), SUM(COALESCE(market_price, 0) > 0), "
        "SUM(COALESCE(quantity_sold, 0) > 0) FROM main.tcg_sales_history").fetchone()
    priced_was, sold_was = conn.execute(
        "SELECT SUM(COALESCE(market_price, 0) > 0), SUM(COALESCE(quantity_sold, 0) > 0) "
        "FROM o.tcg_sales_history").fetchone()
    if (near, priced_was, sold_was) != (near_now, priced, sold):
        sys.exit(f"sales rows that must all survive did not: Near Mint {near} -> {near_now}, "
                 f"with a market price {priced_was} -> {priced}, with copies sold {sold_was} -> {sold}")
    say(f"  tcg_sales_history: {(was or 0) - (now or 0):,} nothing-row(s) left behind of {was or 0:,}; every Near Mint "
        f"row, every row with a market price and every row with a sale is there")
    conn.close()
    return total


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--swap", action="store_true", help="put the verified new file in place")
    args = ap.parse_args()
    say = lambda s: print(f"[{time.strftime('%H:%M:%S')}] {s}", flush=True)
    old = os.path.normpath(PC_DB)
    for side in ("-journal", "-wal"):
        if os.path.exists(old + side):
            sys.exit(f"{old + side} exists: a writer is (or was) in the middle of something")
    if args.swap:
        if not os.path.exists(STAMP):
            sys.exit("no verified new file; run without --swap first")
        if os.path.getmtime(old) > os.path.getmtime(STAMP):
            sys.exit("the old file was written after the new one was verified; rebuild")
        # Out of the repo tree: the repo is public and ignores only *.db.
        kept = os.path.join(DATA_DIR, f"{os.path.basename(old)}.rowid-{time.strftime('%Y%m%d')}")
        os.rename(old, kept)
        os.rename(NEW_DB, old)
        os.remove(STAMP)
        conn = sqlite3.connect(f"file:{old}?mode=ro", uri=True)
        marks = dx.read_state() if os.path.exists(dx.STATE) else {}
        for t in dx.TABLES:
            if dx.has_log(conn, t):
                marks[t] = 0          # everything in the seeded log is still owed to the server
        conn.close()
        dx.write_state(marks, "rebuild")
        say(f"swapped: {old} is the compact file; the old one is {kept}")
        say(f"delta marks -> {marks}")
        return 0
    marks = dx.read_state() if os.path.exists(dx.STATE) else None
    say(f"rebuilding {old} ({os.path.getsize(old) / 1e9:.2f} GB) -> {NEW_DB}")
    if os.path.exists(STAMP):
        os.remove(STAMP)
    before = os.path.getmtime(old)
    build(old, NEW_DB, marks, say)
    say(f"built: {os.path.getsize(NEW_DB) / 1e9:.2f} GB; verifying")
    n = verify(old, NEW_DB, say)
    if os.path.getmtime(old) != before:
        sys.exit("the old file changed while it was being copied (a writer was running); rebuild")
    with open(STAMP, "w") as f:
        json.dump({"rows": n, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
    say(f"verified: {n:,} row(s) agree across every table")
    return 0


if __name__ == "__main__":
    sys.exit(main())
