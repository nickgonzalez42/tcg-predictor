"""The catalog's covering index on every game's card table.

Why (2026-12-01): a catalog request first lists the ids of the cards that
match its filters, and the card tables had no index at all, so that list was a
read of the whole table: 586 MB for Magic, whose rows carry the full TCGplayer
JSON. On the 1.9 GB server the table does not stay in memory, so the read came
off the disk nearly every time and a Magic catalog page took 20 to 45 seconds.
The index below holds only the columns those listings touch (15 MB for
Magic), and SQLite reads it instead of the table for any query that asks for
nothing else: the catalog's id lists, the set and rarity lists, the newest-set
pick, the name search.

The card databases are sent whole to the server every night, so the index has
to exist in the Mac's files: deploy/push_data.sh runs this right before it
sends them. Safe to run any number of times; a table that was rebuilt without
the index gets it back, and a change to COLUMNS replaces the old index.

    card_indexes.py                 every *_cards.db in the data folder
    card_indexes.py --dir <folder>  the same for another folder (the server's)
    card_indexes.py --check         report only, change nothing (exit 1 if any
                                    database lacks the index)
"""

import argparse
import glob
import os
import re
import sqlite3
import sys
import time

NAME = "idx_cards_catalog"
# Every column the API's slim catalog queries read (CardExtensions.WithArt /
# VisibleInCatalog / Search / Filter / PriceRange, CardsController.Page,
# BuildFilters, LatestSet). product_id is the table's rowid, which every
# SQLite index carries already. A query that needs any other column goes to
# the table, so a new column in those queries belongs here too.
COLUMNS = ("set_name", "rarity", "name", "near_mint_price", "image_path",
           "printings", "base_printing", "release_date")


def _same(a, b):
    squash = lambda s: re.sub(r"\s+", " ", (s or "").strip().rstrip(";")).lower()
    return squash(a) == squash(b)


def wanted_sql(con):
    """The CREATE INDEX for this database, or None when it has no card table.
    One Piece's older table has no release_date; the index takes the columns
    that exist."""
    have = {r[1] for r in con.execute("PRAGMA table_info(cards)")}
    if not have:
        return None
    cols = [c for c in COLUMNS if c in have]
    return f"CREATE INDEX {NAME} ON cards ({', '.join(cols)})"


def ensure(path, check_only=False):
    """Returns 'ok', 'built', 'rebuilt', 'missing' (check only) or 'no table'."""
    con = sqlite3.connect(path, timeout=120)
    try:
        want = wanted_sql(con)
        if want is None:
            return "no table"
        row = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (NAME,)).fetchone()
        if row and _same(row[0], want):
            return "ok"
        if check_only:
            return "missing"
        with con:
            if row:
                con.execute(f"DROP INDEX {NAME}")
            con.execute(want)
        return "rebuilt" if row else "built"
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", help="folder holding the *_cards.db files")
    ap.add_argument("--check", action="store_true", help="report only")
    args = ap.parse_args()
    folder = args.dir
    if not folder:
        from _paths import DATA_DIR
        folder = DATA_DIR
    paths = sorted(glob.glob(os.path.join(folder, "*_cards.db")))
    if not paths:
        print(f"card indexes: no *_cards.db in {folder}")
        return 1
    bad = 0
    for path in paths:
        t0 = time.time()
        try:
            state = ensure(path, args.check)
        except sqlite3.Error as e:
            state = f"FAILED ({e})"
        if state == "missing" or state.startswith("FAILED"):
            bad += 1
        took = f" in {time.time() - t0:.1f}s" if state in ("built", "rebuilt") else ""
        print(f"card indexes: {os.path.basename(path)} {state}{took}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
