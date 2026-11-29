#!/usr/bin/env python3
"""One-off (2026-11-29): rewrite one-piece/tcg_csv.db from a row a night to
a row a change (see condition_store.py), and prove nothing was lost.

    migrate_condition_sparse.py            # build tcg_csv.db.sparse beside the old file, verify
    migrate_condition_sparse.py --swap     # after a clean verify: the old file becomes
                                           # tcg_csv.db.dense-<date>, the new one takes its place

The old file is only read. verify() walks both files in key order and
compares every dense row with what the new file gives back for that SKU and
night; one difference stops it.
"""
import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import condition_store as cs
from _paths import DATA_DIR as BASE

CSV_DB = os.path.join(BASE, "tcg_csv.db")
NEW_DB = CSV_DB + ".sparse"
# The unary plus keeps SQLite from walking the key index (one random read of
# the table per row); it scans the table once and sorts instead.
ORDERED = ("SELECT game, product_id, printing, condition, date, market, low, low_ship "
           "FROM condition_history ORDER BY +game, +product_id, +printing, +condition, +date")
BATCH = 200_000


def game_nights(old):
    out = {}
    for g, d, n in old.execute("SELECT game, date, COUNT(*) FROM condition_history GROUP BY game, date"):
        out.setdefault(g, {})[d] = n
    return out


def sparse_rows(key_rows, order, index):
    """One SKU's dense rows [(date, market, low, low_ship)] in date order ->
    the rows the change-only table holds for it."""
    out, prev_i, prev = [], None, None
    for d, *vals in key_rows:
        i = index[d]
        if prev_i is None or i != prev_i + 1:
            if prev_i is not None:
                out.append((order[prev_i + 1], None, None, None))     # it dropped out, then came back
            out.append((d, *vals))
        elif vals != prev:
            out.append((d, *vals))
        prev_i, prev = i, vals
    if prev_i is not None and prev_i + 1 < len(order):
        out.append((order[prev_i + 1], None, None, None))
    return out


def by_key(cursor):
    """(key, [(date, market, low, low_ship), ...]) from a key-ordered cursor."""
    key, rows = None, []
    for g, pid, pr, cond, d, m, lo, ls in cursor:
        k = (g, pid, pr, cond)
        if k != key:
            if key is not None:
                yield key, rows
            key, rows = k, []
        rows.append((d, m, lo, ls))
    if key is not None:
        yield key, rows


def convert(old, new, say=lambda *_: None):
    nulls = old.execute("SELECT COUNT(*) FROM condition_history WHERE market IS NULL").fetchone()[0]
    if nulls:
        sys.exit(f"{nulls} dense row(s) have no market price; a NULL market means 'gone' in the new table")
    cs.init(new)
    gn = game_nights(old)
    new.executemany("INSERT INTO condition_nights VALUES (?,?,?)",
                    [(g, d, n) for g, ds in gn.items() for d, n in ds.items()])
    order = {g: sorted(ds) for g, ds in gn.items()}
    index = {g: {d: i for i, d in enumerate(o)} for g, o in order.items()}
    dense = sparse = 0
    buf = []
    for (g, pid, pr, cond), rows in by_key(old.execute(ORDERED)):
        dense += len(rows)
        for r in sparse_rows(rows, order[g], index[g]):
            buf.append((g, pid, pr, cond, *r))
        if len(buf) >= BATCH:
            new.executemany("INSERT INTO condition_history VALUES (?,?,?,?,?,?,?,?)", buf)
            sparse += len(buf)
            buf = []
            say(f"  {dense:,} dense row(s) read, {sparse:,} written")
    new.executemany("INSERT INTO condition_history VALUES (?,?,?,?,?,?,?,?)", buf)
    sparse += len(buf)
    new.commit()
    return {"dense": dense, "sparse": sparse, "nights": sum(len(o) for o in order.values())}


def dense_from(new):
    """What the new file says the dense table held, in the same key order."""
    order = {}
    for g, d in new.execute("SELECT game, date FROM condition_nights ORDER BY game, date"):
        order.setdefault(g, []).append(d)
    cur = new.execute("SELECT game, product_id, printing, condition, date, market, low, low_ship "
                      "FROM condition_history ORDER BY game, product_id, printing, condition, date")
    for key, changes in by_key(cur):
        i, state = 0, None
        for d in order[key[0]]:
            while i < len(changes) and changes[i][0] <= d:
                state = changes[i][1:]
                i += 1
            if state is not None and state[0] is not None:
                yield (*key, d, *state)


def verify(old, new, say=lambda *_: None):
    """Every dense row, in order, against the new file's account. -> rows compared."""
    n = 0
    theirs = dense_from(new)
    for row in old.execute(ORDERED):
        got = next(theirs, None)
        if got != row:
            sys.exit(f"MISMATCH at dense row {n + 1:,}: old {row!r}, new file gives {got!r}")
        n += 1
        if n % 5_000_000 == 0:
            say(f"  {n:,} row(s) agree")
    extra = next(theirs, None)
    if extra is not None:
        sys.exit(f"MISMATCH: the new file gives a row the old one never had: {extra!r}")
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--swap", action="store_true", help="put the verified new file in place")
    args = ap.parse_args()
    say = lambda s: print(f"[{time.strftime('%H:%M:%S')}] {s}", flush=True)
    if args.swap:
        if not os.path.exists(NEW_DB + ".verified"):
            sys.exit("no verified new file; run without --swap first")
        kept = f"{CSV_DB}.dense-{time.strftime('%Y%m%d')}"
        os.rename(CSV_DB, kept)
        os.rename(NEW_DB, CSV_DB)
        os.remove(NEW_DB + ".verified")
        say(f"swapped: {CSV_DB} is the change-only file; the dense one is {kept}")
        return 0
    for f in (NEW_DB, NEW_DB + ".verified"):
        if os.path.exists(f):
            os.remove(f)
    old = sqlite3.connect(f"file:{CSV_DB}?mode=ro", uri=True)
    new = sqlite3.connect(NEW_DB)
    new.execute("PRAGMA journal_mode=OFF")
    new.execute("PRAGMA synchronous=OFF")
    new.execute("PRAGMA cache_size=-262144")
    say(f"converting {CSV_DB} ({os.path.getsize(CSV_DB) / 1e9:.2f} GB)")
    stats = convert(old, new, say)
    new.close()
    say(f"converted: {stats['dense']:,} dense row(s) -> {stats['sparse']:,} "
        f"({100 * stats['sparse'] / max(stats['dense'], 1):.1f}%), {stats['nights']} game night(s); "
        f"new file {os.path.getsize(NEW_DB) / 1e9:.2f} GB")
    new = sqlite3.connect(f"file:{NEW_DB}?mode=ro", uri=True)
    check = new.execute("PRAGMA integrity_check").fetchone()[0]
    if check != "ok":
        sys.exit(f"integrity_check: {check}")
    say("integrity_check ok; comparing every row")
    n = verify(old, new, say)
    say(f"verified: all {n:,} dense row(s) come back from the new file")
    open(NEW_DB + ".verified", "w").write(f"{n}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
