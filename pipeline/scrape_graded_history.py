"""
Scrape per-grade monthly price history from PriceCharting product pages.

The official API has no historic endpoint, but each product page embeds a
`VGPC.chart_data` object with monthly series (back to ~2020) per grade tier.
We fetch by the PriceCharting `id` (pc_id) stored during the CSV import, parse
chart_data, and write a long-format `graded_price_history` table.

Grades: used->ungraded, cib->grade7, new->grade8, graded->grade9,
        boxonly->grade95, manualonly->psa10. Prices are pennies; 0 = no data.

Fetching is parallel (thread pool, network-bound); DB writes happen on the main
thread. Resumable via --resume.

Run:  .venv/bin/python scrape_graded_history.py --game pokemon --workers 5 --resume
"""

import argparse
import json
import os
import re
import sqlite3
import ssl
import fcntl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

import certifi

from _paths import DATA_DIR as BASE  # data lives in the sibling one-piece/ dir
from _paths import PC_DB, PRED_DB
import crawl_day
from crawl_day import stop_time, past

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

GRADE_MAP = {
    "used": "ungraded", "cib": "grade7", "new": "grade8",
    "graded": "grade9", "boxonly": "grade95", "manualonly": "psa10",
}
# Dead pages (2026-11-15): a link whose PriceCharting page answers 404/400
# was retried by every launch, ~29 guaranteed failures a run. It is noted in
# graded_dead and left alone until the rotation comes round again. It is NOT
# marked crawled: the graded forecasts gate on a real crawl, and a dead page
# has no fresh price to offer.
DEAD_CODES = ("HTTP 404", "HTTP 400", "HTTP 410")

_print = print


def print(*a, **k):
    """Every log line carries the local time (the daytime agent's log had
    none, so a slow run could not be told from a paused one)."""
    _print(datetime.now().strftime("%m-%d %H:%M"), *a, **k)


CHART_RE = re.compile(r"VGPC\.chart_data\s*=\s*(\{.*?\})\s*;", re.S)
SSL_CTX = ssl.create_default_context(cafile=certifi.where())


def fetch_chart(pc_id: int):
    url = f"https://www.pricecharting.com/game/{pc_id}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as resp:
        html = resp.read().decode("utf-8", "ignore")
    m = CHART_RE.search(html)
    return json.loads(m.group(1)) if m else None


def rows_from_chart(game, product_id, chart):
    out = []
    for series, grade in GRADE_MAP.items():
        for ts_ms, pennies in chart.get(series, []):
            if not pennies:
                continue
            date = time.strftime("%Y-%m-%d", time.gmtime(ts_ms / 1000))
            out.append((game, product_id, grade, date, round(pennies / 100, 2)))
    return out


# Circuit breaker (2026-10-12): PriceCharting answers 403 to everything when
# it blocks us. A 403 already returns without retrying, but the crawl would
# still walk its whole 12,000-page rotation one polite second at a time — an
# hour of guaranteed failures that delays the data push. After this many
# consecutive hard blocks the remaining targets are skipped; they stay
# uncrawled, so the next run picks them up unchanged. Any success resets it.
BLOCK_CODES = (403, 429)
BLOCK_LIMIT = 25
_block_streak = 0
_block_lock = threading.Lock()


def _note_block(code):
    """Returns True once the host looks blocked (call with None on success)."""
    global _block_streak
    with _block_lock:
        _block_streak = _block_streak + 1 if code in BLOCK_CODES else 0
        return _block_streak >= BLOCK_LIMIT


def host_blocked():
    with _block_lock:
        return _block_streak >= BLOCK_LIMIT


def fetch_one(game, product_id, pc_id, delay):
    if host_blocked():
        return product_id, None, "host blocked"
    if delay:
        time.sleep(delay)
    patient = bool(os.environ.get("TCG_PATIENT"))
    attempt = 0
    while attempt < 3:
        attempt += 1
        try:
            chart = fetch_chart(pc_id)
            _note_block(None)          # a real response clears the streak
            if not chart:
                return product_id, None, "no chart_data"
            return product_id, rows_from_chart(game, product_id, chart), None
        except urllib.error.HTTPError as e:
            if e.code == 429 and not _note_block(e.code):
                time.sleep(20 * attempt)   # rate limited: back off and retry
                continue
            _note_block(e.code)
            return product_id, None, f"HTTP {e.code}"
        except Exception as e:
            # No response at all = network trouble. In patient mode (multi-day
            # backfill) wait out the outage instead of burning through cards.
            if patient:
                print(f"    [patient] {type(e).__name__} — waiting 5 min before "
                      f"retrying pc_id {pc_id}", flush=True)
                time.sleep(300)
                attempt = 0
                continue
            return product_id, None, str(e)
    return product_id, None, "429 after retries"


def ensure_table(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS graded_price_history (
            game       TEXT    NOT NULL,
            product_id INTEGER NOT NULL,
            grade      TEXT    NOT NULL,
            date       TEXT    NOT NULL,
            price      REAL    NOT NULL,
            PRIMARY KEY (game, product_id, grade, date)
        );

        -- Cards whose chart PAGE has been crawled. This must be its own table:
        -- pc-match appends daily snapshot rows into graded_price_history BEFORE
        -- this crawl runs, so "has any history row" would wrongly mark every
        -- matched card as done and the deep chart backfill would never happen.
        CREATE TABLE IF NOT EXISTS graded_crawled (
            game       TEXT    NOT NULL,
            product_id INTEGER NOT NULL,
            crawled_at TEXT,
            PRIMARY KEY (game, product_id)
        );

        CREATE TABLE IF NOT EXISTS graded_dead (
            game       TEXT    NOT NULL,
            product_id INTEGER NOT NULL,
            pc_id      INTEGER,
            code       TEXT,
            fails      INTEGER NOT NULL DEFAULT 1,
            last_try   TEXT,
            PRIMARY KEY (game, product_id)
        );
        """
    )


def refresh_live():
    """True while the nightly refresh is running. Its pc-graded-new step
    crawls the SAME host at the same politeness budget."""
    return crawl_day.refresh_live()      # the refresh's lock, not the process list


def unwritten(conn, game, product_id, rows):
    """The (game, product_id, grade, date, price) rows the page's own series
    does not already hold with that price."""
    have = {(g, d): p for g, d, p in conn.execute(
        "SELECT grade, date, price FROM graded_price_history "
        "WHERE game=? AND product_id=? AND printing=''", (game, product_id))}
    return [r for r in rows if have.get((r[2], r[3])) != r[4]]


WATCH_FILE = os.path.join(BASE, "ml_data", "article_watch.json")


def watch_targets(conn, games):
    """[(game, product_id, pc_id, psa10)] for the cards tomorrow's articles
    will discuss (game_articles.write_watch), minus those crawled since the
    list was made. They go first in the day's crawl, and they are all the
    nightly step still fetches (2026-11-20)."""
    try:
        with open(WATCH_FILE, encoding="utf-8") as f:
            w = json.load(f)
    except (OSError, ValueError):
        return []
    if (w.get("for") or "") < datetime.now(timezone.utc).date().isoformat():
        return []
    made = w.get("made") or ""
    out, seen = [], set()
    for c in w.get("cards", []):
        key = (c.get("game"), int(c.get("pid") or 0))
        if key[0] not in games or key in seen:
            continue
        seen.add(key)
        row = conn.execute("SELECT pc_id, psa10 FROM pricecharting WHERE game=? AND product_id=? "
                           "AND pc_id IS NOT NULL", key).fetchone()
        crawled = conn.execute("SELECT crawled_at FROM graded_crawled WHERE game=? AND product_id=?",
                               key).fetchone()
        if row and not (crawled and (crawled[0] or "") >= made):
            out.append((*key, row[0], row[1]))
    if out:
        print(f"watch list: {len(out)} article card(s) (for {w.get('for')}) go first", flush=True)
    return out


SHOWCASE_FRESH_H = 20     # a front-page card's page is read at most once in this many hours


def showcase_targets(conn, games, have=()):
    """[(game, product_id, pc_id, psa10)] for the cards on the front page
    (pick_showcase's table: the featured scene, the movers tiles, the ticker;
    about 100 cards), minus `have` and minus those whose page was read in the
    last SHOWCASE_FRESH_H hours, so the hourly relaunches read each once a
    day. They are the cards a visitor is most likely to open, and their
    graded prices then carry a read date of today or yesterday instead of one
    up to a rotation old (2026-12-02). Never fatal: with no table, or the
    predictions file busy, the crawl goes on without them."""
    try:
        pd = sqlite3.connect(f"file:{os.path.normpath(PRED_DB)}?mode=ro", uri=True, timeout=10)
        try:
            picks = pd.execute("SELECT DISTINCT game, product_id FROM showcase "
                               "ORDER BY game, product_id").fetchall()
        finally:
            pd.close()
    except sqlite3.Error:
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=SHOWCASE_FRESH_H)).isoformat()
    out, seen = [], set(have)
    for game, pid in picks:
        key = (game, int(pid))
        if game not in games or key in seen:
            continue
        seen.add(key)
        row = conn.execute("SELECT pc_id, psa10 FROM pricecharting WHERE game=? AND product_id=? "
                           "AND pc_id IS NOT NULL", key).fetchone()
        crawled = conn.execute("SELECT crawled_at FROM graded_crawled WHERE game=? AND product_id=?",
                               key).fetchone()
        if row and not (crawled and (crawled[0] or "") >= cutoff):
            out.append((*key, row[0], row[1]))
    if out:
        print(f"front page: {len(out)} card(s) shown on the home page go first", flush=True)
    return out


def gather_targets(game, conn, resume, limit, refresh_days,
                   fast_price=None, fast_days=None, fill_days=None):
    """Due pages for one game as (game, product_id, pc_id) — value-first.

    Two cadences (2026-10-29): a true monthly pass over all 154,814 graded
    cards needs 5,160 a night, which the night cannot give. A card whose raw
    price is at or above --fast-tier-price is due again after
    --fast-refresh-days (monthly); the long tail — 89k cards under a dollar,
    where a graded price moving a few cents changes nothing — falls back to
    --refresh-days (quarterly). That is ~2,520 a night, about today's budget.
    """
    done = set()
    last = {}       # product_id -> crawled_at, for the early top-up
    if resume:
        if refresh_days:
            # Rotation: a card counts as "done" only if it was crawled within the
            # last refresh_days. Older crawls (and never-crawled cards) fall back
            # into the target list, so graded prices keep refreshing from the
            # public product pages now that the paid daily-snapshot CSV is gone.
            # Ordered by psa10 DESC, value refreshes first each night.
            now = datetime.now(timezone.utc)
            cutoff = (now - timedelta(days=refresh_days)).isoformat()
            fast_cutoff = ((now - timedelta(days=fast_days)).isoformat()
                           if fast_price is not None and fast_days else None)
            price = {}
            if fast_cutoff:
                price = {pid: p for pid, p in conn.execute(
                    "SELECT product_id, MAX(price) FROM tcg_nm_history "
                    "WHERE game=? AND date >= date('now','-60 day') GROUP BY product_id",
                    (game,))}
            for pid, crawled in conn.execute(
                    "SELECT product_id, crawled_at FROM graded_crawled WHERE game=?", (game,)):
                if not crawled:
                    continue
                due_after = (fast_cutoff if fast_cutoff and (price.get(pid) or 0) >= fast_price
                             else cutoff)
                if crawled > due_after:
                    done.add(pid)
                    last[pid] = crawled
            # A dead page waits out a full rotation before it is tried again
            # (a re-link to a different page is tried at once).
            dead = {pid: pc for pid, pc in conn.execute(
                "SELECT product_id, pc_id FROM graded_dead WHERE game=? AND last_try > ?",
                (game, cutoff))}
        else:
            done = set(r[0] for r in conn.execute(
                "SELECT product_id FROM graded_crawled WHERE game=?", (game,)))

    linked = list(conn.execute(
        "SELECT product_id, pc_id, psa10 FROM pricecharting "
        "WHERE game=? AND pc_id IS NOT NULL "
        "ORDER BY psa10 DESC NULLS LAST", (game,)))
    dead = dead if resume and refresh_days else {}
    targets = [(game, pid, pc, psa10) for pid, pc, psa10 in linked
               if pid not in done and dead.get(pid) != pc]
    if limit:
        targets = targets[:limit]
    # Early top-up candidates: still fresh, but crawled at least fill_days
    # ago. main() takes the oldest of them when the due list is short.
    early = []
    if fill_days is not None and resume and refresh_days:
        fill_cutoff = (datetime.now(timezone.utc) - timedelta(days=fill_days)).isoformat()
        early = [(last[pid], game, pid, pc, psa10) for pid, pc, psa10 in linked
                 if pid in last and last[pid] < fill_cutoff]
    skipped = sum(1 for pid, pc, _ in linked if pid not in done and dead.get(pid) == pc)
    print(f"[{game}] {len(targets)} due | {len(done)} fresh"
          + (f" | {skipped} dead page(s) waiting" if skipped else ""), flush=True)
    return targets, early


def scrape_targets(conn, targets, workers, delay, yield_to_refresh=False, stop=None):
    ok = fail = dead = total_rows = 0
    pc_of = {(g, pid): pc for g, pid, pc, _ in targets}
    announced = False
    per_game = {}
    err_samples = {}
    t0 = time.time()
    # Work in chunks (2026-10-29): between chunks the workers are idle, so
    # the main thread can COMMIT and then pause for the nightly refresh with
    # nothing in flight and no lock held — a days-long catch-up run used to
    # sail straight into the 19:05 refresh, whose own pc-graded-new step hits
    # this same host (the 2026-10-12 two-day block), and an open transaction
    # across that pause would have stalled the refresh's writers.
    CHUNK = 100
    i = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for c0 in range(0, len(targets), CHUNK):
            if host_blocked():
                if not announced:
                    announced = True
                    print(f"  PriceCharting blocked us ({BLOCK_LIMIT} refusals in a row) — "
                          f"skipping the remaining {len(targets) - i:,} page(s); they stay "
                          f"uncrawled for the next run.", flush=True)
                break
            if past(stop):
                print(f"  stop time reached: {len(targets) - i:,} page(s) wait for "
                      f"tomorrow", flush=True)
                break
            if yield_to_refresh and refresh_live():
                # Leave instead of pausing (2026-11-20): a paused run held the
                # crawl lock all night. The hourly launch after the refresh
                # starts again from a fresh oldest-first list.
                conn.commit()
                print(f"  refresh is live: stopping with {len(targets) - i:,} page(s) "
                      f"left for the next launch", flush=True)
                break
            futs = {ex.submit(fetch_one, game, pid, pc, delay): game
                    for game, pid, pc, _psa10 in targets[c0:c0 + CHUNK]}
            for fut in as_completed(futs):
                i += 1
                game = futs[fut]
                g = per_game.setdefault(game, {"ok": 0, "fail": 0, "rows": 0})
                product_id, rows, err = fut.result()
                if err in DEAD_CODES:
                    dead += 1
                    conn.execute(
                        "INSERT INTO graded_dead (game, product_id, pc_id, code, fails, last_try) "
                        "VALUES (?,?,?,?,1,?) ON CONFLICT(game, product_id) DO UPDATE SET "
                        "pc_id=excluded.pc_id, code=excluded.code, fails=fails+1, "
                        "last_try=excluded.last_try",
                        (game, product_id, pc_of.get((game, product_id)), err,
                         datetime.now(timezone.utc).isoformat()))
                    conn.commit()
                elif err and err != "no chart_data":
                    fail += 1
                    g["fail"] += 1
                    err_samples[err] = err_samples.get(err, 0) + 1
                else:
                    # "no chart_data" counts as crawled: the page exists but PC has
                    # no chart for it yet — retrying nightly forever buys nothing.
                    if rows:
                        # Only new or changed points are written: an unchanged
                        # row re-written gets a new rowid, and the nightly
                        # delta (delta_extras.py) ships every row above its
                        # rowid mark, so each crawl sent the card's whole
                        # chart to the server again (2026-11-24).
                        conn.executemany(
                            "INSERT OR REPLACE INTO graded_price_history "
                            "(game, product_id, grade, date, price) VALUES (?,?,?,?,?)",
                            unwritten(conn, game, product_id, rows))
                        total_rows += len(rows)
                        g["rows"] += len(rows)
                    conn.execute(
                        "INSERT OR REPLACE INTO graded_crawled VALUES (?,?,?)",
                        (game, product_id, datetime.now(timezone.utc).isoformat()))
                    conn.execute("DELETE FROM graded_dead WHERE game=? AND product_id=?",
                                 (game, product_id))
                    ok += 1
                    g["ok"] += 1
                    # Commit every page (2026-11-02). Every 50 pages at ~0.2/s
                    # held a write transaction open for ~4 minutes, and the
                    # sales-volume crawl sharing this database gave up after
                    # 60 s: 189 "database is locked" crash-relaunches between
                    # 10-29 and 11-02. A commit is one fsync per page here.
                    conn.commit()
                if i % 200 == 0:
                    rate = i / (time.time() - t0)
                    eta = (len(targets) - i) / rate / 3600 if rate else 0
                    print(f"  {i}/{len(targets)} ok={ok} fail={fail} rows={total_rows} "
                          f"| {rate:.1f}/s ETA {eta:.1f}h", flush=True)
    conn.commit()
    for game, g in sorted(per_game.items()):
        print(f"[{game}] done: ok={g['ok']} fail={g['fail']} rows={g['rows']}", flush=True)
    print(f"TOTAL done: ok={ok} fail={fail} rows={total_rows}"
          + (f" | {dead} dead page(s) set aside (table graded_dead)" if dead else ""),
          flush=True)
    if err_samples:
        print("  error breakdown:", flush=True)
        for msg, n in sorted(err_samples.items(), key=lambda x: -x[1])[:6]:
            print(f"    {n:5d}  {msg[:90]}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default="pokemon", help="game, or 'all'")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--delay", type=float, default=1.0, help="per-request delay (seconds)")
    ap.add_argument("--limit", type=int, default=None,
                    help="cap per game (guards a game mid-onboarding)")
    ap.add_argument("--total-limit", type=int, default=None,
                    help="cap the whole run across games; due pages compete on "
                         "psa10 value regardless of game, so a cohort of pages "
                         "maturing at once can never blow up the night")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--fast-tier-price", type=float, default=None,
                    help="cards at or above this raw NM price re-crawl after "
                         "--fast-refresh-days instead of --refresh-days")
    ap.add_argument("--fast-refresh-days", type=float, default=30.0)
    ap.add_argument("--yield-to-refresh", action="store_true",
                    help="pause while the nightly refresh runs. REQUIRED for the "
                         "daytime agent: the refresh's own pc-graded-new step "
                         "crawls the same host, and two at once is what got this "
                         "IP blocked for two days (2026-10-12). Never set this "
                         "when running AS a refresh step — it would find its own "
                         "parent and sleep forever.")
    ap.add_argument("--fill", type=int, default=None,
                    help="when fewer pages than this are due, top the run up "
                         "with the pages crawled longest ago (at least "
                         "--fill-min-days back). Due dates bunch up, 121k pages "
                         "inside one week of November 2026 against ~13.7k a day; "
                         "starting early on quiet days spreads them out")
    ap.add_argument("--fill-min-days", type=float, default=21.0)
    ap.add_argument("--continuous", action="store_true",
                    help="after the overdue pages, keep going through every "
                         "other page, crawled longest ago first (never one "
                         "crawled within --fill-min-days), until the nightly "
                         "refresh starts. The daytime agent's mode (2026-11-20)")
    ap.add_argument("--watch-only", action="store_true",
                    help="only the cards tomorrow's articles discuss "
                         "(article_watch.json) and the front page's cards: all the nightly step fetches")
    ap.add_argument("--stop-at", default=None,
                    help="HH:MM local: start no new chunk after this (the "
                         "nightly refresh starts 19:05, Saturdays 18:20)")
    ap.add_argument("--refresh-days", type=float, default=None,
                    help="re-crawl a card once its last crawl is older than this "
                         "many days (rotation); without it --resume skips forever")
    args = ap.parse_args()

    from games import priced_games
    games = priced_games() if args.game == "all" else [args.game]
    # A long busy timeout: a reader holding a shared lock (a forecast run or
    # the dev API reading price history) made a commit here fail with
    # "database is locked" after the default 5 s on 2026-10-25, killing the
    # night's refresh 100 minutes in. Waiting beats dying.
    # One graded crawl at a time (2026-10-29): the daytime agent relaunches
    # hourly and must never overlap itself or the nightly step.
    lock = open(os.path.join(BASE, ".graded_crawl.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another graded crawl is running — exiting", flush=True)
        return
    if args.yield_to_refresh and refresh_live():
        # Leave instead of waiting (2026-11-15): a waiting run held the lock
        # all night, so the refresh's own graded step found it taken, and it
        # was still going at the next launch. The agent launches every two
        # hours through the day; the next one starts the work.
        print("refresh is live — leaving it to the next launch", flush=True)
        return

    stop = stop_time(args.stop_at)
    if past(stop):
        print(f"past the {args.stop_at} stop time: nothing started", flush=True)
        return

    conn = sqlite3.connect(PC_DB, timeout=600)
    # The sales-volume crawl writes this same file all day. A roomier page
    # cache keeps each batch on a RESERVED lock instead of escalating to
    # EXCLUSIVE, so neither crawl blocks the other for long.
    conn.execute("PRAGMA cache_size=-65536")
    ensure_table(conn)
    watch = watch_targets(conn, set(games))
    watch += showcase_targets(conn, set(games), have={(g, p) for g, p, _pc, _v in watch})
    if args.watch_only:
        scrape_targets(conn, watch, args.workers, args.delay, args.yield_to_refresh, stop)
        conn.close()
        return
    targets, early = [], []
    for game in games:
        due, soon = gather_targets(game, conn, args.resume, args.limit,
                                   args.refresh_days, args.fast_tier_price,
                                   args.fast_refresh_days,
                                   args.fill_min_days if args.fill or args.continuous
                                   else None)
        targets.extend(due)
        early.extend(soon)
    if args.continuous:
        early.sort()                       # crawled longest ago first
        print(f"continuous: {len(targets):,} overdue, then {len(early):,} more page(s), "
              f"oldest first" + (f" (from {early[0][0][:10]})" if early else ""), flush=True)
        targets.extend(t[1:] for t in early)
        args.fill = None
    if watch:
        first = {(g, p) for g, p, _pc, _v in watch}
        targets = watch + [t for t in targets if (t[0], t[1]) not in first]
    if args.fill and len(targets) < args.fill and early:
        early.sort()                       # crawled longest ago first
        take = early[:args.fill - len(targets)]
        print(f"top-up: {len(take)} page(s) crawled {args.fill_min_days:g}+ days ago "
              f"go early ({len(early):,} could)", flush=True)
        targets.extend(t[1:] for t in take)
    if args.total_limit and len(targets) > args.total_limit:
        # Value-first, but with a per-game floor (2026-09-29): a pure global
        # psa10 ranking starved the cheap games entirely once the budget
        # tightened — a 2,400-page night gave digimon 5 pages, starwars 2,
        # onepiece 1 while pokemon/yugioh ate the rest. Each game keeps its
        # own most valuable dues up to the floor (a quarter of the budget
        # split evenly), then the remainder competes on psa10 across games,
        # so every game's ladder keeps rotating while expensive cards still
        # refresh most often.
        floor = max(1, args.total_limit // (4 * max(1, len(games))))
        by_game = {}
        for t in targets:
            by_game.setdefault(t[0], []).append(t)  # per-game order is psa10 DESC
        keep, rest = [], []
        for ts in by_game.values():
            keep.extend(ts[:floor])
            rest.extend(ts[floor:])
        rest.sort(key=lambda t: t[3] if t[3] is not None else -1, reverse=True)
        print(f"total budget: {args.total_limit} of {len(targets)} due pages "
              f"(per-game floor {floor}, remainder by psa10)", flush=True)
        targets = keep + rest[:max(0, args.total_limit - len(keep))]
    scrape_targets(conn, targets, args.workers, args.delay, args.yield_to_refresh, stop)
    conn.close()


if __name__ == "__main__":
    main()
