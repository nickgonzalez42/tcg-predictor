#!/usr/bin/env python3
"""
Nightly table of every card's past price change, per condition tier and
trend window — what the catalog's "What already happened" sorts order by.

Until 2026-10-26 the API computed these on request: sorting Magic by
"6 months, % change" meant re-reading the price history of all 110k Magic
cards (28 s on the production box, nothing cached), and five such requests
at once took the site down. The nightly refresh now does the arithmetic
once, here, and the API reads a 500k-row table instead.

One pass over price_history_unified in index order (game, grade, product_id,
date) — the base printing only, as the API's global filter reads it — and
for each series: the latest price, and for each window the price as it stood
at the window's start (see window_change for how that anchor is read without
being fooled by launch listings, stray points or the PriceCharting/TCGplayer
seam). One row per (game, grade, product_id) with pct/usd columns for the four
windows (1w, 1m, 6m, 1y); the cutoffs follow .NET's AddDays/AddMonths/AddYears.
The API shows these same numbers on the tiles (CardMarketData.ApplyMarket), so
the order of a "What already happened" sort always matches what the tiles say.

Written into predictions.db (table card_trends, built as card_trends_new and
swapped in one transaction), which the model block pushes to prod every
night. Non-fatal: on failure the API falls back to computing on demand.

Run:  .venv/bin/python build_card_trends.py [--pc-db ..] [--out-db ..] [--as-of YYYY-MM-DD]
"""

import argparse
import bisect
import calendar
import os
import sqlite3
import statistics
import sys
import time
from datetime import date, datetime, timedelta, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CARDS = os.path.join(REPO, "dotnet", "API", "Data", "cards")
PC_DB = os.path.join(CARDS, "pricecharting.db")
OUT_DB = os.path.join(CARDS, "predictions.db")
WINDOWS = ("1w", "1m", "6m", "1y")
# A new card's first two weeks are presale and launch listings (a $9.99 ask on
# a common that settles at $0.10 a month later): no change is measured from them.
LAUNCH_SKIP_DAYS = 14
# Where a series switches source (PriceCharting's history -> TCGplayer's market
# price, the July 2026 seam) and the two disagree by more than this factor at
# the switch, the change is measured from the switch instead, or not at all.
SEAM_MAX_STEP = 2.0
# One step between consecutive points bigger than this (either way) that the
# series keeps means the source started tracking a different item.
STEP_BREAK = 10.0
# Preorder asks can sit for months before a set comes out (a Star Trek card at
# $99.95 from July to its November release, $3.47 the week it shipped), so
# where the catalog knows a card's release date, its launch weeks run until a
# week after it.
RELEASE_SETTLE_DAYS = 7


def release_dates():
    """{(game, product_id): 'YYYY-MM-DD'} from each catalog's release_date, or,
    for a schema without one (One Piece), its set's TCGplayer publish date from
    the cache game_articles keeps (ml_data/tcgcsv_groups_<game>.json). Never
    touches the network; a game it can't date just keeps the first-price rule."""
    import json
    from games import BASE, GAMES, db_path
    out = {}
    for game in GAMES:
        path = db_path(game)
        if not os.path.exists(path):
            continue
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
            cols = {r[1] for r in con.execute("PRAGMA table_info(cards)")}
            if "release_date" in cols:
                for pid, rel in con.execute(
                        "SELECT product_id, release_date FROM cards WHERE release_date > ''"):
                    out[(game, pid)] = rel[:10]
            else:
                with open(os.path.join(BASE, "ml_data", f"tcgcsv_groups_{game}.json"),
                          encoding="utf-8") as f:
                    groups = {g["name"].strip(): (g.get("publishedOn") or "")[:10]
                              for g in json.load(f).get("results", []) if g.get("name")}
                for pid, set_name in con.execute("SELECT product_id, set_name FROM cards"):
                    if groups.get((set_name or "").strip()):
                        out[(game, pid)] = groups[set_name.strip()]
            con.close()
        except (OSError, ValueError, KeyError, sqlite3.Error) as e:
            print(f"card_trends: no release dates for {game} ({type(e).__name__}); "
                  "its launch weeks run from the first price")
    return out


def add_months(d, months):
    """.NET DateTime.AddMonths: same day in the target month, clamped."""
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def cutoffs(today):
    return {
        "1w": (today - timedelta(days=7)).isoformat(),
        "1m": add_months(today, -1).isoformat(),
        "6m": add_months(today, -6).isoformat(),
        "1y": add_months(today, -12).isoformat(),
    }


def broken(pts, i):
    """True when the series steps by more than STEP_BREAK between consecutive
    points after index i and stays there: the source changed what it tracks
    (a trophy card priced as its $8 base print for a year, then at $35,500), so
    no change measured across the step means anything. A single stray point
    that the next one undoes is not a break."""
    last = len(pts) - 1
    k = i
    while k < last:
        a, b = pts[k][1], pts[k + 1][1]
        if a > 0 and b > 0 and not 1 / STEP_BREAK <= b / a <= STEP_BREAK:
            if k + 1 == last:
                return True
            c = pts[k + 2][1]
            if c > 0 and 1 / 3 <= c / a <= 3:
                k += 2
                continue
            return True
        k += 1
    return False


# window_change's tag for a window whose stored anchor would be a launch-week
# price: (NEED_DAILY, start, fallback). The anchor then comes from the daily
# Near Mint series at `start` (daily_anchor), else `fallback`.
NEED_DAILY = "daily"


def launch_end_of(pts, released):
    """The first day after a series' launch weeks (see window_change): a week
    after the card's release date when the catalog knows it (presale asks come
    before it, the hype price of launch day just after), else LAUNCH_SKIP_DAYS
    after its first price."""
    if released:
        return (date.fromisoformat(released[:10]) + timedelta(days=RELEASE_SETTLE_DAYS)).isoformat()
    return (date.fromisoformat(pts[0][0][:10]) + timedelta(days=LAUNCH_SKIP_DAYS)).isoformat()


def daily_anchor(src, game, pid, start, before):
    """Median of a card's first three daily Near Mint prices on or after
    `start` and before `before` (today's point), or 0.0 when it has none."""
    try:
        prices = [p for (p,) in src.execute(
            "SELECT price FROM tcg_nm_history WHERE game=? AND product_id=? AND printing='' "
            "AND date >= ? AND date < ? ORDER BY date LIMIT 3",
            (game, pid, start, before[:10])) if p and p > 0]
    except sqlite3.OperationalError:     # a history DB without the daily table
        return 0.0
    return statistics.median(prices) if prices else 0.0


def window_change(pts, dates, cutoff, today, released=None):
    """(pct, usd) of the latest price against the window's anchor, or None.

    pts: [(date, price, source)] date-ascending for one series; dates: the
    same dates, for bisect. The anchor is the price as it stood at the window's
    start (the last point on or before it), read so one bad point can't own the
    ranking (2026-11-13, user: "the history percent order on the catalog is not
    working" -- the top and bottom of every past-change sort were artifacts):
      - everything up to RELEASE_SETTLE_DAYS after a card's release date
        (`released`, when known; else its first LAUNCH_SKIP_DAYS days) is
        presale and launch asks (a $9.99 common that settles at $0.09), so
        a window reaching back into them measures from the first price after
        them (NEED_DAILY: the daily series has the price where the stored
        month-end points don't), and a card still inside them has no change yet;
      - the anchor is the median of its point and its same-source neighbours
        when it has one on each side, so a single stray listing is not the
        baseline;
      - when the anchor's source differs from today's, the new source's start
        (the median of its first three points before today, since its very
        first point is sometimes a stray) is checked against the old source's
        last price; if they disagree by more than SEAM_MAX_STEP (the unscaled
        PriceCharting -> TCGplayer seam, or PriceCharting's November 2025 break
        behind it), the change is measured from that new-source start when it
        lies in the window's first half, and otherwise there is no number;
      - a series that jumps by more than STEP_BREAK and stays there (broken())
        has no number for the window.
    """
    latest_d, latest_p, latest_s = pts[-1]
    last = len(pts) - 1
    launch_end = launch_end_of(pts, released)
    if launch_end >= latest_d[:10]:
        return None                       # still inside its launch weeks
    launch = cutoff < launch_end
    # The anchor stands for the price at `start`; a window that begins before
    # the first price we have (collection began after the launch weeks)
    # measures from that first price.
    start = max(cutoff, launch_end)
    i = max(bisect.bisect_right(dates, start) - 1, 0)
    if dates[i] < launch_end:
        # The stored series (month-end points plus today) has no price between
        # the launch weeks and `start`, only a launch-week one. The daily
        # series has (the caller reads it); without it, the first stored price
        # after the launch weeks will do.
        j = bisect.bisect_left(dates, launch_end)
        fallback = None
        if j < last and pts[j][1] > 0:
            fallback = ((latest_p / pts[j][1] - 1) * 100, latest_p - pts[j][1])
        return (NEED_DAILY, start, fallback)
    if pts[i][2] != latest_s:
        j = next(k for k in range(i + 1, len(pts)) if pts[k][2] == latest_s)
        head = [pts[k][1] for k in range(j, min(j + 3, last))]
        if not head:
            return None
        start = statistics.median(head)
        prev = pts[j - 1][1]
        step = start / prev if prev > 0 else float("inf")
        if not 1 / SEAM_MAX_STEP <= step <= SEAM_MAX_STEP:
            c = date.fromisoformat(cutoff)
            if (pts[j][0] > (c + (today - c) / 2).isoformat() or start <= 0
                    or broken([(pts[j][0], start, latest_s)] + pts[j + 1:], 0)):
                return None
            return (latest_p / start - 1) * 100, latest_p - start
    anchor = pts[i][1]
    if not launch and 0 < i < last - 1 and pts[i - 1][2] == pts[i][2] == pts[i + 1][2]:
        anchor = sorted((pts[i - 1][1], anchor, pts[i + 1][1]))[1]
    # The break scan starts from the anchor as read, so a stray anchor point
    # that the median replaced does not count as a step of its own.
    if anchor <= 0 or broken([(pts[i][0], anchor, pts[i][2])] + pts[i + 1:], 0):
        return None
    return (latest_p / anchor - 1) * 100, latest_p - anchor


def build(pc_db, out_db, today):
    t0 = time.time()
    rel = release_dates()
    cut = cutoffs(today)
    cut_list = [(w, cut[w]) for w in WINDOWS]
    src = sqlite3.connect(f"file:{pc_db}?mode=ro", uri=True, timeout=600)
    # Autocommit mode: transactions are managed explicitly below (one for the
    # bulk load, one for the swap); Python's implicit BEGIN would otherwise
    # collide with them.
    out = sqlite3.connect(out_db, timeout=600, isolation_level=None)
    out.execute("BEGIN")
    out.execute("DROP TABLE IF EXISTS card_trends_new")
    out.execute("""CREATE TABLE card_trends_new (
        game TEXT NOT NULL, grade TEXT NOT NULL, product_id INTEGER NOT NULL,
        latest_date TEXT, latest_price REAL,
        pct_1w REAL, usd_1w REAL, pct_1m REAL, usd_1m REAL,
        pct_6m REAL, usd_6m REAL, pct_1y REAL, usd_1y REAL,
        as_of TEXT NOT NULL)""")

    rows_in = rows_out = 0
    buf = []
    cur_key = None
    pts = []
    young = [0]    # windows anchored on the daily series

    def flush():
        nonlocal rows_out
        if cur_key is None or not pts:
            return
        dates = [p[0] for p in pts]
        released = rel.get((cur_key[0], cur_key[2]))
        vals = [*cur_key, pts[-1][0], pts[-1][1]]
        daily = {}     # start -> daily anchor, each read once per series
        for _w, c in cut_list:
            ch = window_change(pts, dates, c, today, released)
            if isinstance(ch, tuple) and ch[0] == NEED_DAILY:
                _tag, start, ch = ch
                if cur_key[1] == "ungraded":    # the daily series is Near Mint
                    if start not in daily:
                        daily[start] = daily_anchor(src, cur_key[0], cur_key[2],
                                                    start, pts[-1][0])
                    if daily[start]:
                        ch = ((pts[-1][1] / daily[start] - 1) * 100, pts[-1][1] - daily[start])
                        young[0] += 1
            vals += list(ch) if ch else [None, None]
        vals.append(today.isoformat())
        buf.append(vals)
        rows_out += 1
        if len(buf) >= 5000:
            out.executemany("INSERT INTO card_trends_new VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", buf)
            buf.clear()

    # The index (game, grade, product_id, date, price) orders the walk; rows
    # arrive date-ascending within a series (the printing filter and the
    # source already read each row, so selecting source costs nothing more).
    q = ("SELECT game, grade, product_id, date, price, source FROM price_history_unified "
         "WHERE printing='' ORDER BY game, grade, product_id, date")
    for game, grade, pid, d, price, source in src.execute(q):
        rows_in += 1
        key = (game, grade, pid)
        if key != cur_key:
            flush()
            cur_key, pts = key, []
        pts.append((d, price, source or ""))
    flush()
    if buf:
        out.executemany("INSERT INTO card_trends_new VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", buf)
    out.execute("COMMIT")
    src.close()

    out.execute("BEGIN")
    out.execute("DROP TABLE IF EXISTS card_trends")
    out.execute("ALTER TABLE card_trends_new RENAME TO card_trends")
    out.execute("CREATE INDEX IF NOT EXISTS idx_card_trends_game_grade ON card_trends (game, grade)")
    out.execute("COMMIT")
    out.close()
    print(f"card_trends: {young[0]:,} young-card windows anchored on the daily series")
    print(f"card_trends: {rows_out:,} series from {rows_in:,} history rows "
          f"(as of {today}, cutoffs {cut['1w']}/{cut['1m']}/{cut['6m']}/{cut['1y']}) "
          f"in {time.time() - t0:.0f}s -> {out_db}")


# ---------------------------------------------------------------------------
# When each card last sold (2026-12-01)
# ---------------------------------------------------------------------------
# The crawler's card page said every card "sells for about $X ... going by
# TCGplayer sales", including one at $3,898.96 with no Near Mint sale in 23
# weeks. The app's card page knows better (its sales table reads the weekly
# counts), but the page crawlers get is written on the server by
# prerender_pages.py, and 53M rows of tcg_sales_history are not something a
# 1.9 GB server can walk every night. So the Mac boils the counts down to one
# row a card here and predictions.db carries it over:
#
#   card_sales(game, product_id, variant, last_sale_week, counted_on)
#
# variant is the printing the app's sales table shows for the card (its base
# printing when the sales name one that way, else the printing with the most
# Near Mint copies sold: CardsController.Sales.cs); last_sale_week the Monday
# of the last week a Near Mint copy of it sold (NULL: none on record);
# counted_on the day the sales were last fetched. A card the sales crawl has
# never reached has no row.
def base_printings(data_dir=None):
    """{(game, product_id): base_printing} from the card databases."""
    try:
        from _paths import DATA_DIR
        from games import GAMES
    except ImportError:
        return {}
    out = {}
    for game, g in GAMES.items():
        path = os.path.join(data_dir or DATA_DIR, g["db"])
        if not os.path.exists(path):
            continue
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if "base_printing" in {r[1] for r in con.execute("PRAGMA table_info(cards)")}:
                for pid, bp in con.execute("SELECT product_id, base_printing FROM cards WHERE base_printing IS NOT NULL"):
                    out[(game, pid)] = bp
        finally:
            con.close()
    return out


def shown_variant(variants, base):
    """The printing the app's sales table shows: variants = {name: Near Mint
    copies sold}, in the order the sales table lists them."""
    if not variants:
        return None
    if base in variants:
        return base
    return max(variants, key=lambda v: variants[v])     # the first of equals, as the API's stable sort gives


def build_sales(pc_db, out_db, today, printings=None):
    t0 = time.time()
    src = sqlite3.connect(f"file:{pc_db}?mode=ro", uri=True)
    src.execute("PRAGMA busy_timeout=600000")
    counted = {(g, pid): f[:10] for g, pid, f in src.execute(
        "SELECT game, product_id, fetched_at FROM tcg_sales_scan WHERE fetched_at IS NOT NULL")}
    printings = base_printings() if printings is None else printings
    rows, cur_key, variants, last = [], None, {}, {}

    def close(key):
        if key is None or key not in counted:
            return
        v = shown_variant(variants, printings.get(key))
        rows.append((key[0], key[1], v, last.get(v), counted[key]))
    # One pass in primary-key order: a card's rows arrive together.
    for g, pid, variant, sold, week in src.execute(
            "SELECT game, product_id, variant, "
            "       SUM(CASE WHEN condition = 'Near Mint' THEN quantity_sold ELSE 0 END), "
            "       MAX(CASE WHEN condition = 'Near Mint' AND quantity_sold > 0 AND bucket_date <= ? "
            "                THEN bucket_date END) "
            "FROM tcg_sales_history GROUP BY game, product_id, variant", (today.isoformat(),)):
        if (g, pid) != cur_key:
            close(cur_key)
            cur_key, variants, last = (g, pid), {}, {}
        variants[variant] = sold or 0
        last[variant] = week
    close(cur_key)
    src.close()
    have = {(g, pid) for g, pid, *_ in rows}
    rows += [(g, pid, None, None, day) for (g, pid), day in counted.items() if (g, pid) not in have]

    out = sqlite3.connect(out_db, timeout=120)
    out.execute("PRAGMA busy_timeout=120000")
    out.execute("DROP TABLE IF EXISTS card_sales_new")
    out.execute("""CREATE TABLE card_sales_new (
        game TEXT NOT NULL, product_id INTEGER NOT NULL, variant TEXT,
        last_sale_week TEXT, counted_on TEXT NOT NULL,
        PRIMARY KEY (game, product_id)) WITHOUT ROWID""")
    out.executemany("INSERT INTO card_sales_new VALUES (?,?,?,?,?)", rows)
    out.execute("DROP TABLE IF EXISTS card_sales")
    out.execute("ALTER TABLE card_sales_new RENAME TO card_sales")
    out.commit()
    out.close()
    sold = sum(1 for r in rows if r[3])
    print(f"card_sales: {len(rows):,} counted cards, {sold:,} with a Near Mint sale on record "
          f"in {time.time() - t0:.0f}s -> {out_db}")
    return len(rows)


def main():
    ap = argparse.ArgumentParser(description="Nightly past-change table for the catalog's history sorts")
    ap.add_argument("--pc-db", default=PC_DB)
    ap.add_argument("--out-db", default=OUT_DB)
    ap.add_argument("--as-of", help="YYYY-MM-DD (default: today, UTC)")
    ap.add_argument("--sales-only", action="store_true", help="only the card_sales table")
    args = ap.parse_args()
    today = date.fromisoformat(args.as_of) if args.as_of else datetime.now(timezone.utc).date()
    if not args.sales_only:
        build(args.pc_db, args.out_db, today)
    # Its own failure must not cost the trends table above, and the crawler
    # pages fall back to a line that claims nothing about sales.
    try:
        build_sales(args.pc_db, args.out_db, today)
    except Exception as e:                      # noqa: BLE001
        print(f"build_card_trends: card_sales: non-fatal error: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    # Non-fatal for the refresh: without the table the API computes on demand
    # (slowly) — the night's push must still go out.
    try:
        main()
    except Exception as e:                      # noqa: BLE001
        print(f"build_card_trends: NON-FATAL ERROR: {type(e).__name__}: {e}", file=sys.stderr)
    sys.exit(0)
