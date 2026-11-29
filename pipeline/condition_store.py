#!/usr/bin/env python3
"""condition_history, stored as changes instead of a row a night (2026-11-29).

one-piece/tcg_csv.db keeps what every TCGplayer SKU (card, printing,
condition) was priced at each night the Seller Portal export ran. Written
densely that was 900,000 rows a night, 5.9 GB in six weeks, and three rows in
four repeated the night before. Now:

  condition_history   a row only on a night a SKU's (market, low, low_ship)
                      differs from its last row. The values hold on every
                      later night of that game until the SKU's next row. A row
                      whose market is NULL marks the night the SKU dropped out
                      of the export (a priced SKU always has a market price).
  condition_nights    the nights each game's export was imported, and how many
                      SKUs it priced. "Every later night" means these.

Nothing is lost: night() and series() give back exactly the rows the dense
table held, and migrate_condition_sparse.py proved that row for row when it
converted the old file. Both tables are WITHOUT ROWID (the row is stored once,
in key order) and carry no second index.

Write through write_night() only. It keeps the table right when a night is
imported twice (--force) or out of order.
"""

DDL = """
CREATE TABLE IF NOT EXISTS condition_history (
    game       TEXT    NOT NULL,
    product_id INTEGER NOT NULL,
    printing   TEXT    NOT NULL,
    condition  TEXT    NOT NULL,
    date       TEXT    NOT NULL,   -- the night these values start to hold
    market     REAL,               -- NULL: the SKU left the export that night
    low        REAL,
    low_ship   REAL,
    PRIMARY KEY (game, product_id, printing, condition, date)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS condition_nights (
    game TEXT    NOT NULL,
    date TEXT    NOT NULL,
    rows INTEGER NOT NULL,         -- SKUs priced that night
    PRIMARY KEY (game, date)
) WITHOUT ROWID;
"""


def init(conn):
    conn.executescript(DDL)


def nights(conn, game):
    return [d for (d,) in conn.execute(
        "SELECT date FROM condition_nights WHERE game=? ORDER BY date", (game,))]


def _state(conn, game, day, inclusive):
    """{(product_id, printing, condition): (market, low, low_ship)} as it stood
    on the game's newest night before `day` (or through it, when inclusive)."""
    op = "<=" if inclusive else "<"
    out = {}
    # A bare column beside MAX() comes from the row that holds the maximum.
    for pid, pr, cond, m, lo, ls, _d in conn.execute(
            "SELECT product_id, printing, condition, market, low, low_ship, MAX(date) "
            f"FROM condition_history WHERE game=? AND date {op} ? "
            "GROUP BY product_id, printing, condition", (game, day)):
        if m is not None:
            out[(pid, pr, cond)] = (m, lo, ls)
    return out


def _write_diff(conn, game, day, before, after):
    """Replace `day`'s rows with what turns `before` into `after`."""
    conn.execute("DELETE FROM condition_history WHERE game=? AND date=?", (game, day))
    rows = [(game, *k, day, *v) for k, v in after.items() if before.get(k) != v]
    rows += [(game, *k, day, None, None, None) for k in before if k not in after]
    conn.executemany("INSERT INTO condition_history VALUES (?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def write_night(conn, game, day, rows):
    """Record one night's export: rows = [(product_id, printing, condition,
    market, low, low_ship)], every SKU the night priced. -> rows written.
    The caller owns the transaction."""
    tonight = {(pid, pr, cond): (m, lo, ls) for pid, pr, cond, m, lo, ls in rows if m is not None}
    later = conn.execute("SELECT MIN(date) FROM condition_nights WHERE game=? AND date > ?",
                         (game, day)).fetchone()[0]
    # A night that is not the newest (a backlog file imported late, a forced
    # re-import of an older day): the next night's rows only said how it
    # differed from the night before it, so they are rewritten against this one.
    after_later = _state(conn, game, later, inclusive=True) if later else None
    n = _write_diff(conn, game, day, _state(conn, game, day, inclusive=False), tonight)
    if later:
        _write_diff(conn, game, later, tonight, after_later)
    conn.execute("INSERT OR REPLACE INTO condition_nights VALUES (?,?,?)", (game, day, len(tonight)))
    return n


def night(conn, game, day):
    """Every SKU priced on one night, as the dense table held it:
    {(product_id, printing, condition): (market, low, low_ship)}. None when
    that night's export was never imported."""
    if not conn.execute("SELECT 1 FROM condition_nights WHERE game=? AND date=?",
                        (game, day)).fetchone():
        return None
    return _state(conn, game, day, inclusive=True)


def series(conn, game, product_id, printing, condition):
    """One SKU night by night: [(date, market, low, low_ship)], oldest first,
    one entry for each night it was priced."""
    changes = conn.execute(
        "SELECT date, market, low, low_ship FROM condition_history "
        "WHERE game=? AND product_id=? AND printing=? AND condition=? ORDER BY date",
        (game, product_id, printing, condition)).fetchall()
    out, i, cur = [], 0, None
    for d in nights(conn, game):
        while i < len(changes) and changes[i][0] <= d:
            cur = changes[i][1:]
            i += 1
        if cur is not None and cur[0] is not None:
            out.append((d, *cur))
    return out
