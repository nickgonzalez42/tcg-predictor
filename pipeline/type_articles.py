#!/usr/bin/env python3
"""
Card-type articles (2026-11-14, user: "add in 'card type performance' that is
a historical analysis of certain kinds of high value card, by title. In One
Piece for example there are manga and SP cards ... It should look at the
overall history, expected performance, and highlight a few examples").

A card type is a named kind of chase card a game prints across many sets,
told by its title (game_articles.CARD_TYPES). Where the set article follows
one release and the game article one week, this one follows the type over
its whole priced history:

  card-type-{game}-{type}-{date}   the dearest cards, the group's price index
                                   month by month against the game's other
                                   expensive cards, the typical path after
                                   release, a few example cards with their
                                   full history and the model's calls, how
                                   often the cards actually sell, the
                                   model's outlook, and every card in one
                                   table

Rewritten the day it shipped (2026-11-14, user: "some of the sections are
awkward ... think about what a reader would want to see and read"): the
price-band chart, the one-row-per-set table, the week-on-week sales
comparison and the one-month picks table went; how often these cards sell
(most weeks only a few copies, and a third of them not at all in two
months, so some prices are asking prices) and the every-card table came in.

Same sources and the same prose contract as game_articles.py, which plans
and stores these (kind 'type', focus = the type key).
"""

import bisect
import collections
import re
import sqlite3
import statistics
import sys
from datetime import date, timedelta

import game_articles as ga
from game_articles import (
    GAMES, CARD_TYPES, CDN, MOVERS_N, PICKS_N, MIN_BASE, r1, prune, esc, money, pct,
    line_chart, card_link, game_moves, move_stats,
)
from market_report import phone_twin, day_label
from article_editorial import write_type_article

MONTH_TOL = 31            # a monthly reading may be interpolated across two months
STEP_MIN_CARDS = 5        # an index step needs this many cards priced on both months
STEP_MAX_RATIO = 3.0      # one card tripling in a month does not move the group
ANCHOR_MAX_DAYS = 45      # age curve: first price within this long of the release
AGE_MONTHS = (3, 6, 12, 18, 24)
AGE_MIN_CARDS = 4
TOP_N = 6
TABLE_MAX = 150           # the every-card table stops here (a 1,000-card type would be a 1,000-card page)
EXAMPLES_N = 4
EXAMPLE_MIN_DAYS = 180    # an example's chart needs half a year of prices
SELL_WEEKS = 26           # the weekly sales line
QUIET_WEEKS = 8           # "has not sold lately"
SELL_MIN_COVER = 0.6      # share of the cards whose sales must be freshly fetched
COMPARE_FLOORS = ((200, 200), (20, 20), (0, 5))   # (type median at least, other cards at least)
HIGH_LADDER = [("under $250", 0, 250), ("$250 to $500", 250, 500), ("$500 to $1,000", 500, 1000),
               ("$1,000 to $2,500", 1000, 2500), ("$2,500 and up", 2500, None)]
ga.BAND_SHORT.update({"under $250": "under $250", "$250 to $500": "$250-500", "$500 to $1,000": "$500-1k",
                      "$1,000 to $2,500": "$1k-2.5k", "$2,500 and up": "$2.5k+"})


def members_of(cat, spec):
    """A type is told by its title (name_tag) or, where the game names the
    kind in the rarity line and not the title, by its rarity (2026-11-16:
    Pokemon's Special Illustration Rares carry nothing in the title)."""
    rarity = spec.get("rarity")
    if rarity:
        out = {pid: c for pid, c in cat.items() if c["rarity"] == rarity}
    else:
        tag, skip = spec["name_tag"], spec.get("skip_prefix")
        out = {pid: c for pid, c in cat.items()
               if tag in c["name"] and not (skip and c["name"].startswith(skip))}
    # skip_sets: sets that reprint the kind by the hundred at a dollar or two
    # (2026-11-27: Yu-Gi-Oh! Starlight Rare is 409 chase cards plus 199 in
    # Rarity Collection 5 and the 2025 Mega-Pack, median $2.99 and $1.17; a
    # $0.29 one was the article's featured faller). Matched inside the set name.
    sets = spec.get("skip_sets")
    if sets:
        out = {pid: c for pid, c in out.items() if not any(s in (c["set"] or "") for s in sets)}
    return out


def steady_path(path, start=""):
    """No step beyond STEP_MAX_RATIO between two readings of [(day, price)]
    on or after `start`. Such a step is a price source changing hands or one
    stray reading, not a move."""
    s = [p for d_, p in (path or []) if d_ >= start and p > 0]
    return all(1 / STEP_MAX_RATIO <= b / a <= STEP_MAX_RATIO for a, b in zip(s, s[1:]))


def month_grid(first, today):
    """Month starts from the first reading's month to today's, then today."""
    d = date.fromisoformat(first).replace(day=1)
    out = []
    while d <= today:
        out.append(d.isoformat())
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    if out[-1] != today.isoformat():
        out.append(today.isoformat())
    return out


def monthly_prices(paths, grid):
    """{pid: [price on each grid date or None]}: ga.price_on's rule (exact,
    else interpolated between neighbours no more than 2 * MONTH_TOL days
    apart, else held up to MONTH_TOL days) found by bisection, since the
    comparison group is every card that was ever dear enough and price_on
    walks the whole series for each date."""
    out = {}
    for pid, series in paths.items():
        if not series:
            continue
        days = [d for d, _p in series]
        row = []
        for day in grid:
            k = bisect.bisect_right(days, day) - 1
            if k < 0:
                row.append(None)
                continue
            d0, p0 = series[k]
            if d0 == day:
                row.append(p0)
                continue
            gap = (date.fromisoformat(day) - date.fromisoformat(d0)).days
            if k + 1 < len(series):
                d1, p1 = series[k + 1]
                span = (date.fromisoformat(d1) - date.fromisoformat(d0)).days
                if span <= 2 * MONTH_TOL:
                    row.append(p0 + (p1 - p0) * gap / span)
                    continue
            row.append(p0 if gap <= MONTH_TOL else None)
        out[pid] = row
    return out


def chain(at, grid, floor=None, counts=None):
    """% vs the first drawable month, per grid date, from monthly_prices().
    Each step is the GEOMETRIC MEAN of the per-card ratios over the cards
    priced on both months, so a card joins the index the month after it is
    first priced and never moves it by arriving. None before the first step
    with STEP_MIN_CARDS cards.

    The step was the median ratio until 2026-12-01. Two faults, both
    measured on real groups that day. (1) A quarter to a half of a group's
    prices do not change in a given month (a market price only moves on a
    sale), so the median sat on one of those and read exactly 1: Digimon's
    other $20+ cards showed +0.0% over 3 months, 6 months, a year and since
    the start, while the 206 of them priced a year earlier were down 5.0%
    at the median and 12.8% on average. (2) Chained medians do not add up
    even without ties: over a fixed basket of 44 Gundam cards the chained
    median said -13.0% for a year in which the median card rose 5.6%. The
    geometric mean is the one step that chains exactly (over a fixed basket
    it equals the geometric mean of the cards' whole-period changes), and a
    card whose price did not move counts as no move rather than deciding
    the answer.

    With `floor`, a card counts in a step only when its price at the START
    of that step was at or above the floor. That is the comparison group
    ("the game's other cards at $20 and up"): picked by what a card cost at
    the time, never by what it costs today. Picking by today's price keeps
    the cards that climbed over the floor and drops the ones that fell
    under it, which flattered the group (Gundam's other $20+ cards: +8.1%
    for the year as published, -18.6% for the cards that were $20+ at the
    time, same step rule).

    counts, when given, is filled with the number of cards in each step."""
    out, level = [None] * len(grid), None
    if counts is not None:
        counts[:] = [0] * len(grid)
    for i in range(1, len(grid)):
        ratios = [v[i] / v[i - 1] for v in at.values()
                  if v[i] and v[i - 1] and (floor is None or v[i - 1] >= floor)]
        ratios = [r for r in ratios if 1 / STEP_MAX_RATIO <= r <= STEP_MAX_RATIO]
        if counts is not None:
            counts[i] = len(ratios)
        if len(ratios) < STEP_MIN_CARDS:
            if level is not None:
                out[i] = (level - 1) * 100       # a thin month holds the level
            continue
        if level is None:
            level, out[i - 1] = 1.0, 0.0
        level *= statistics.geometric_mean(ratios)
        out[i] = (level - 1) * 100
    return out


def chained_index(paths, grid, floor=None):
    """chain() over price paths {pid: [(date, price)]}."""
    return chain(monthly_prices(paths, grid), grid, floor)


def ever_at(pc, game, floor):
    """Ids whose ungraded price was at or above `floor` on any day we hold,
    any printing: the candidates for the comparison group. A superset is
    fine; chain() decides month by month from the base printing's path."""
    ids = set()
    try:
        for sql in ("SELECT DISTINCT product_id FROM price_history_unified "
                    "WHERE game=? AND grade='ungraded' AND price>=?",
                    "SELECT DISTINCT product_id FROM tcg_nm_history WHERE game=? AND price>=?"):
            ids.update(r[0] for r in pc.execute(sql, (game, floor)))
    except sqlite3.OperationalError as e:
        print(f"type_articles: read failed ({e}); that part is left out", flush=True)
        return set()
    return ids


OTHERS_CHUNK = 2000       # cards read at a time for the comparison group (the paths are not kept)


def comparison_index(pc, game, cat, members, floor, grid):
    """(index, cards in the latest step) for the game's other cards that
    were at `floor` or more going into each month."""
    was = ever_at(pc, game, floor)
    pids = [pid for pid in cat if pid not in members and pid in was]
    at = {}
    for k in range(0, len(pids), OTHERS_CHUNK):
        at.update(monthly_prices(ga.blended_paths(pc, game, pids[k:k + OTHERS_CHUNK]), grid))
    counts = []
    index = chain(at, grid, floor, counts)
    return index, next((n for n in reversed(counts) if n), 0)


def back(grid, index, today, months):
    """The index's change over the last `months`, or None when it does not
    reach back that far."""
    cut = (today - timedelta(days=round(30.44 * months))).isoformat()
    past = [(d, v) for d, v in zip(grid, index) if v is not None and d <= cut]
    now = next((v for v in reversed(index) if v is not None), None)
    if not past or now is None:
        return None
    return ((100 + now) / (100 + past[-1][1]) - 1) * 100


def index_facts(grid, index, today):
    pts = [(d, v) for d, v in zip(grid, index) if v is not None]
    if len(pts) < 4:
        return None
    hi, lo = max(pts, key=lambda p: p[1]), min(pts, key=lambda p: p[1])
    return {"from": pts[0][0][:7], "to": pts[-1][0], "index_now_pct": r1(pts[-1][1]),
            "past_year_pct": r1(back(grid, index, today, 12)),
            "past_six_months_pct": r1(back(grid, index, today, 6)),
            "past_three_months_pct": r1(back(grid, index, today, 3)),
            "peak": {"month": hi[0][:7], "pct": r1(hi[1])}, "trough": {"month": lo[0][:7], "pct": r1(lo[1])}}


def hero_line(grid, index, today):
    """The index over the past year, against its level a year ago (the whole
    history when it is shorter than that)."""
    pts = [(g, v) for g, v in zip(grid, index) if v is not None]
    cut = (today - timedelta(days=365)).isoformat()
    past = [p for p in pts if p[0] <= cut]
    if past:
        base = past[-1]
        pts = [(g, ((100 + v) / (100 + base[1]) - 1) * 100) for g, v in pts if g >= base[0]]
    return pts


def yr_sign(idx, year_median):
    """True when the index's past year and the median card with a year of
    prices point opposite ways."""
    yr = idx.get("past_year_pct") if idx else None
    return yr is not None and year_median is not None and yr * year_median < 0


_PRICIER = re.compile(r"\b(?:Pricier|Pricey|Priciest|Costlier|Dearer|(?:More |Most )?Expensive|High[- ]Priced) Cards\b")


def name_comparison(headline, floor):
    """The comparison group is the game's other cards above a price floor,
    not cards that cost more than this type: seven of the first seventeen
    titles called it "Pricier Cards" or "Expensive Cards". The title names
    it as the table does."""
    return _PRICIER.sub(f"Other ${floor:,.0f}+ Cards", headline) if headline else headline


def month_label(iso):
    return date.fromisoformat(iso).strftime("%b %Y")


def carries(headline, value, money_figure=False):
    """True when the headline states this figure: 57.0 as "57" or "57.0",
    -12.6 as "12.6" (the wording carries the direction), a price as
    "$672.31" or "$672". The picture above the article shows the same
    figure, so a headline with another number is not used."""
    if not headline or value is None:
        return False
    v = abs(value)
    forms = {f"{v:,.2f}", f"{v:,.0f}", f"{v:.2f}", f"{v:.0f}"} if money_figure else {f"{v:.1f}"}
    if not money_figure and f"{v:.1f}".endswith(".0"):
        forms.add(f"{v:.0f}")
    return any(re.search(rf"(?<![\d.,]){re.escape(f)}(?![\d]|[.,]\d)", headline) for f in forms)


def selling_record(pc, game, members, today):
    """How often these cards actually change hands: Near Mint copies sold per
    complete week over SELL_WEEKS for the whole group, each card's copies in
    that span and the week of its last recorded sale. Only cards whose sales
    were fetched after the last complete week closed count; None under
    SELL_MIN_COVER of the group."""
    pids = list(members)
    marks = ",".join("?" * len(pids))
    try:
        scans = dict(pc.execute(
            f"SELECT product_id, fetched_at FROM tcg_sales_scan WHERE game=? AND product_id IN ({marks})",
            [game, *pids]).fetchall())
        rows = pc.execute(
            f"SELECT product_id, bucket_date, SUM(quantity_sold) FROM tcg_sales_history WHERE game=? "
            f"AND condition='Near Mint' AND product_id IN ({marks}) GROUP BY 1, 2", [game, *pids]).fetchall()
    except sqlite3.OperationalError as e:
        print(f"type_articles: read failed ({e}); that part is left out", flush=True)
        return None
    # The weeks counted end where the fetches make them final. Normally that
    # is this week's Monday. An article dated on a Monday had its cards
    # fetched the day before (the watch list is made a night ahead), when the
    # week just ended was still running, so it never got this section: the
    # 11-30 Digimon article called an asking price "the top prize" with
    # nothing to say it had not sold since April. With too few fetches since
    # this Monday the count steps back one week, to the weeks the fetches
    # since the Monday before do cover, rather than saying nothing.
    for back in (0, 1):
        week_open = ga.monday_of(today) - timedelta(days=7 * back)
        fresh = {pid for pid, f in scans.items() if f and f[:10] >= week_open.isoformat()}
        if len(fresh) >= max(TOP_N, SELL_MIN_COVER * len(pids)):
            break
    else:
        return None
    weeks = [(week_open - timedelta(days=7 * k)).isoformat() for k in range(SELL_WEEKS, 0, -1)]
    per_week = {w: 0.0 for w in weeks}
    copies = {pid: 0.0 for pid in fresh}
    last = {}
    for pid, d, n in rows:
        if pid not in fresh or not n:
            continue
        if d < week_open.isoformat():
            last[pid] = max(last.get(pid, ""), d)
        if d in per_week:
            per_week[d] += n
            copies[pid] += n
    quiet_cut = (week_open - timedelta(days=7 * QUIET_WEEKS)).isoformat()
    quiet = sorted((pid for pid in fresh if last.get(pid, "") < quiet_cut), key=lambda p: -members[p]["price"])
    return {"weeks": weeks, "per_week": [per_week[w] for w in weeks], "copies": copies, "last": last,
            "covered": len(fresh), "of": len(pids), "quiet": quiet}


def collect_type(pc, pred, game, cat, tkey, synth, window, young, today, attrs=None):
    spec = CARD_TYPES[game][tkey]
    label = GAMES[game]["label"]
    members = members_of(cat, spec)
    if len(members) < TOP_N:
        return None
    baseline, latest, _dates = window
    names = {pid: c["name"] for pid, c in members.items()}
    moves = game_moves(synth, game, baseline, latest, names, young) if baseline else []
    moves = [m for m in moves if not m[5]]
    by_pid = {m[0]: m for m in moves}

    paths = ga.blended_paths(pc, game, members)
    first = min((s[0][0] for s in paths.values() if s), default=None)
    grid = month_grid(first, today) if first else []
    index = chained_index(paths, grid) if grid else []

    prices = sorted(c["price"] for c in members.values())
    median_price = statistics.median(prices)
    floor = next(f for m, f in COMPARE_FLOORS if median_price >= m)
    other_index, others_n = comparison_index(pc, game, cat, members, floor, grid) if grid else ([], 0)
    if others_n < 10:
        other_index = []
    # The charts start where the group's index does, not at one card's first price.
    k = next((i for i, v in enumerate(index) if v is not None), 0)
    grid, index, other_index = grid[k:], index[k:], other_index[k:]
    # ...and the comparison line starts at zero there too. It kept its level
    # from its own first month, so under "Since Jan 2021" the other cards
    # opened at -13.5% and their "+45.0%" was not a change since that month.
    base = next((v for v in other_index if v is not None), None)
    if base:
        other_index = [None if v is None else ((1 + v / 100) / (1 + base / 100) - 1) * 100
                       for v in other_index]

    # Each card over the last year and since we first priced it.
    year_ago = (today - timedelta(days=365)).isoformat()
    def steady(pid):
        """No step between two readings in the past year beyond STEP_MAX_RATIO.
        Such a step is a price source changing hands or one stray reading
        (Heart of Fyendal $188 to $1,594 in a day, Stardust Dragon measured
        from a single $6,062 month), not a move: the index already leaves
        those steps out, and a card with one gets no one-year figure, so it
        is neither listed with one nor featured as a climber or a faller
        (2026-11-24: six of eight articles featured at least one)."""
        return steady_path(paths.get(pid), year_ago)

    year, since = {}, {}
    for pid, c in members.items():
        s = paths.get(pid) or []
        was = ga.price_on(s, year_ago, MONTH_TOL) if s else None
        if was and steady(pid):
            year[pid] = (c["price"] / was - 1) * 100
        # The same rule over the card's whole path for its change since we
        # first priced it (2026-11-27: the rebuilt Fabled article said Heart
        # of Fyendal was "up 564.0 percent since first priced"; its base
        # printing had changed from a $190 one to a $1,594 one in a step).
        if s and s[0][1] > 0 and (today - date.fromisoformat(s[0][0])).days >= 60 and steady_path(s):
            since[pid] = (c["price"] / s[0][1] - 1) * 100

    # Cards first priced inside the past year: the index counts each from
    # its second month on, the one-year figures above cannot.
    newcomers = sum(1 for pid in members if (paths.get(pid) or [("",)])[0][0] > year_ago)

    releases = {}
    for pid, c in members.items():
        releases.setdefault((c["release"] or "", c["set"] or "Unlisted"), []).append(pid)
    waves = []
    for (rel, s), pids in sorted(releases.items()):
        ys = [year[p] for p in pids if p in year]
        ss = [since[p] for p in pids if p in since]
        waves.append({"set": s, "released": rel or None, "cards": len(pids),
                      "median_price_usd": round(statistics.median(members[p]["price"] for p in pids), 2),
                      "median_past_year_pct": r1(statistics.median(ys)) if ys else None,
                      "median_since_first_priced_pct": r1(statistics.median(ss)) if ss else None})

    # The typical path by age: each card against its first price after release.
    by_age = {m: [] for m in AGE_MONTHS}
    for pid, c in members.items():
        s, rel = paths.get(pid) or [], c["release"]
        if not s or not rel:
            continue
        start = next(((d, p) for d, p in s if d >= rel), None)
        if not start or (date.fromisoformat(start[0]) - date.fromisoformat(rel)).days > ANCHOR_MAX_DAYS:
            continue
        for m in AGE_MONTHS:
            day = date.fromisoformat(rel) + timedelta(days=round(30.44 * m))
            p = ga.price_on(s, day.isoformat(), MONTH_TOL) if day <= today else None
            if p:
                by_age[m].append((p / start[1] - 1) * 100)
    curve = []
    for m in AGE_MONTHS:
        v = sorted(by_age[m])
        if len(v) >= AGE_MIN_CARDS:
            q = statistics.quantiles(v, n=4)
            curve.append({"months_since_release": m, "cards": len(v), "median_pct": r1(q[1]),
                          "lower_quarter_pct": r1(q[0]), "upper_quarter_pct": r1(q[2])})

    model = ga.model_calls(pred, game, set(members))
    calls, picks = ga.forecast_bits(pred, game, cat, pids=set(members), min_pick=MIN_BASE)

    selling = selling_record(pc, game, members, today)
    traded = selling["copies"] if selling else {}

    # A few cards that tell the story, one role each, each with enough
    # history to draw.
    top = sorted(members, key=lambda p: -members[p]["price"])

    def old_enough(pid):
        s = paths.get(pid) or []
        return bool(s) and (today - date.fromisoformat(s[0][0])).days >= EXAMPLE_MIN_DAYS
    # The card at the top of the price list is only "the dearest" when
    # someone has paid that lately. With no Near Mint sale in QUIET_WEEKS its
    # price is an asking price, so the example is the dearest card that has
    # sold, and the asked one keeps its place in the list and the totals.
    quiet = set(selling["quiet"]) if selling else set()
    lead = next((p for p in top if p not in quiet and p in traded and old_enough(p)), None) \
        if top[0] in quiet else None
    roles = [("the dearest with a recent sale", lead)] if lead else \
        [("the highest asking price" if top[0] in quiet else "the dearest", top[0])]
    if year:                      # steady cards only (see steady() above)
        up, down = max(year, key=year.get), min(year, key=year.get)
        if year[up] > 0:
            roles.append(("the past year's biggest climber", up))
        if year[down] < 0:        # "biggest faller" once sat on a card up 10.5%
            roles.append(("the past year's biggest faller", down))
    busy = sorted((p for p in traded if traded[p] > 0 and old_enough(p)), key=lambda p: -traded[p])
    if busy:
        roles.append((f"the most traded of the last {SELL_WEEKS} weeks", busy[0]))
    examples, seen = [], set()
    for role, pid in roles:
        if pid in seen or not old_enough(pid) or not ga.has_art(game, pid):
            continue
        seen.add(pid)
        examples.append({"role": role, "pid": pid})
        if len(examples) == EXAMPLES_N:
            break

    discussed = top[:TOP_N] + [e["pid"] for e in examples] + [p[0] for p in picks]
    return {
        "game": game, "label": label, "type": tkey, "spec": spec, "members": members,
        "week": {"start": baseline, "end": latest}, "stats": move_stats(moves), "by_pid": by_pid,
        "paths": paths, "grid": grid, "index": index, "other_index": other_index,
        "others": others_n, "other_floor": floor,
        "year": year, "since": since, "newcomers": newcomers, "waves": waves, "curve": curve, "top": top[:TOP_N],
        "examples": examples, "model_calls": model, "calls": calls, "picks": picks,
        "medians": ga.set_forecast_medians(pred, game, cat, set(members)),
        "record": ga.record_for(pred, game), "selling": selling,
        "ladder": [(b, sum(1 for p in prices if p >= lo and (hi is None or p < hi)))
                   for b, lo, hi in (HIGH_LADDER if median_price >= 100 else ga.LADDER)],
        "about": ga.about_lines(attrs, discussed), "discussed": discussed,
    }


TYPE_SECTIONS = [
    ("history", "the story of the group's price over its whole priced history, told as a shape in plain words: when "
                "it fell, when it sat flat, when it climbed and where it is now (index, with its peak and trough "
                "months), then the past year against the game's other expensive cards (index.comparison) and how "
                "many cards rose or fell in that year. Do NOT recite every figure: the chart draws both lines and "
                "a small table under it carries the numbers"),
    ("after", "what has typically happened to one of these cards after its set released (age_curve: the median "
              "card and the middle half around it at each age, each against its own first price after release): "
              "the question a collector asks about a new one. Say plainly what that path has looked like, as a "
              "tendency with its range and the number of cards behind each point, never a promise and never advice"),
    ("examples", "a few cards that tell the story, each with the role it carries: its price, its change over the "
                 "past year, when it last sold, and the model's six-month and one-year calls on it (each has its "
                 "own chart: the card's whole history, then the model's three calls as dotted yellow)"),
    ("selling", "how often these cards actually change hands (selling): Near Mint copies sold per week across the "
                "whole group over the last half year, how many of the cards sold at all in the last eight weeks, "
                "and the dearest cards with no recent sale and when each last sold. A price with no recent sale "
                "behind it is an asking price; say so plainly, it is the most useful caution in the piece"),
    ("outlook", "what to expect: the model's median one-month, six-month and one-year calls on the group beside "
                "what the group did over the past year and what the path after release shows; be straight about "
                "what has been checked: model.record_on_this_game is the one-month record when the game has "
                "one, and when it is absent NOTHING has been checked yet, the one-month calls included "
                "(model.note says which case this is; never claim a checked record the facts do not carry). "
                "Tendencies, never advice"),
]


def history_chart(path, price, calls, name):
    """The chart for a desktop and, in a template, for a phone (phone_twin)."""
    return phone_twin(_history_chart(path, price, calls, name),
                      _history_chart(path, price, calls, name, narrow=True))


def _history_chart(path, price, calls, name, narrow=False):
    """One card's whole priced history by date, in dollars, then the model's
    1M, 6M and 1Y calls as hollow dots on a dotted line at equal distances
    (the set article's comparison chart with dates for ages and no
    comparables). `narrow` is the phone drawing: a 360-unit canvas with 11
    and 12 unit type; the three calls' dollar figures go in one line under
    the axis, since three figures 40 units apart run together on the dots."""
    W, H, PL, PR, PT, PB = (360, 232, 56, 14, 36, 50) if narrow else (560, 200, 50, 30, 30, 34)
    HF = 0.58 if narrow else 0.62
    TF, NF = (11, 12) if narrow else (10, 11)       # tick and figure type
    span = W - PL - PR
    hx = PL + HF * span
    slot = {h: PL + span * (HF + (1 - HF) * (k + 1) / 3) for k, (h, _d) in enumerate(ga.COMP_HORIZONS)}
    pts = [(date.fromisoformat(d), p) for d, p in path if p >= price * 0.05]
    if len(pts) < 2:
        return ""
    d0, d1 = pts[0][0], pts[-1][0]
    days = max((d1 - d0).days, 1)
    hist = ga.thin([((d - d0).days / days, p) for d, p in pts], 80)
    hist[-1] = (1.0, price)
    fc = [(h, price * (1 + calls[h] / 100)) for h, _d in ga.COMP_HORIZONS if calls.get(h) is not None]
    vals = [p for _x, p in hist] + [v for _h, v in fc]
    lo, hi = min(vals), max(vals)
    pad = max((hi - lo) * 0.14, hi * 0.04)
    lo, hi = max(0.0, lo - pad), hi + pad
    step = next((s for s in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000)
                 if (hi - lo) / s <= 6), 20000)
    ticks = [v * step for v in range(int(lo // step) + 1, int(hi // step) + 1)]
    Y = lambda v: H - PB - (H - PT - PB) * (v - lo) / (hi - lo)
    X = lambda f: PL + HF * span * f
    muted = "var(--text-muted, #8b96ad)"
    dollars = lambda v: f"${v:,.0f}" if v >= 20 else f"${v:,.2f}"
    out = [f"<svg class='report-compare-chart' viewBox='0 0 {W} {H}' role='img' "
           f"xmlns='http://www.w3.org/2000/svg'><title>{esc(name)}: price history and the model's calls</title>"]
    for v in ticks:
        out.append(f"<line x1='{PL}' y1='{Y(v):.1f}' x2='{W - PR}' y2='{Y(v):.1f}' "
                   f"stroke='var(--border, #2e3a52)' opacity='0.55'/>"
                   f"<text class='report-compare-tick' x='{PL - 6}' y='{Y(v) + 3.5:.1f}' text-anchor='end' "
                   f"font-size='{TF}' fill='{muted}'>${v:,.0f}</text>")
    out.append(f"<line x1='{hx:.1f}' y1='{PT - 8}' x2='{hx:.1f}' y2='{H - PB}' stroke='{muted}' opacity='0.45'/>")
    out.append(f"<text class='report-compare-tick' x='{PL}' y='{H - PB + 16}' font-size='{TF}' fill='{muted}'>{d0.strftime('%b %Y')}</text>")
    out.append(f"<text class='report-compare-tick' x='{hx:.1f}' y='{H - PB + 16}' text-anchor='middle' font-size='{TF}' fill='{muted}'>today</text>")
    for (h, _d), lab in zip(ga.COMP_HORIZONS, ("+1M", "+6M", "+1Y")):
        if calls.get(h) is None:      # no "+1Y" under an empty slot (games with no one-year model)
            continue
        out.append(f"<text class='report-compare-tick' x='{slot[h]:.1f}' y='{H - PB + 16}' text-anchor='middle' font-size='{TF}' fill='{muted}'>{lab}</text>")
    out.append(f"<text class='report-compare-tick' x='{W - PR:.1f}' y='{PT - 12}' text-anchor='end' font-size='{TF}' "
               f"fill='{muted}'>{'dotted = model forecast' if fc else 'no model call for this card yet'}</text>")
    out.append(f"<polyline points='{' '.join(f'{X(f):.1f},{Y(p):.1f}' for f, p in hist)}' fill='none' "
               "stroke='#ffcb05' stroke-width='2.2'/>")
    if fc:
        line = [(hx, price)] + [(slot[h], v) for h, v in fc]
        out.append(f"<polyline points='{' '.join(f'{x:.1f},{Y(v):.1f}' for x, v in line)}' fill='none' "
                   "stroke='#ffcb05' stroke-width='2' stroke-dasharray='2 5' stroke-linecap='round'/>")
    out.append(f"<circle cx='{hx:.1f}' cy='{Y(price):.1f}' r='3.5' fill='#ffcb05'/>")
    out.append(f"<text class='report-compare-num' x='{hx - 6:.1f}' y='{max(PT - 2, Y(price) - 9):.1f}' text-anchor='end' "
               f"font-size='{NF}' font-weight='600' fill='var(--text, #e8edf5)'>{dollars(price)}</text>")
    for h, v in fc:
        y = Y(v)
        out.append(f"<circle cx='{slot[h]:.1f}' cy='{y:.1f}' r='3.5' fill='var(--panel, #141c2e)' stroke='#ffcb05' stroke-width='2'/>")
        if not narrow:
            out.append(f"<text class='report-compare-num' x='{slot[h]:.1f}' y='{max(PT - 2, y - 11):.1f}' text-anchor='middle' "
                       f"font-size='{NF}' font-weight='600' fill='var(--text, #e8edf5)'>{dollars(v)}</text>")
    if narrow and fc:
        named = {"1m": "1M", "6m": "6M", "12m": "1Y"}
        out.append(f"<text class='report-compare-num' x='{PL}' y='{H - 8}' font-size='{NF}' font-weight='600' "
                   f"fill='var(--text, #e8edf5)'>{esc(' · '.join(f'{named.get(h, h)} {dollars(v)}' for h, v in fc))}</text>")
    out.append("</svg>")
    return "".join(out)


def card_picker(game, spec, members, year, mc, sell, first):
    """Every card of the type as a scrollable list beside one detail panel.
    Each row carries its own hidden detail block (art, price, set, the past
    year, the model's calls, last sale, a link to the card page); the app
    (useReportBodyEffects) and the static page (report_pages.PICKER_JS) show
    the picked row's block in the panel. `first` is the card shown at rest."""
    last = sell["last"] if sell else {}

    def detail(pid):
        c = members[pid]
        calls = mc.get(pid, {})
        facts = [("Set", esc(c["set"] or "")), ("Released", esc(day_label(c["release"])))]
        if pid in year:
            facts.append(("Past year", f"<span class='report-{'up' if year[pid] >= 0 else 'down'}'>{pct(year[pid])}</span>"))
        for h, lab in (("6m", "Model, 6 months"), ("12m", "Model, 1 year")):
            if calls.get(h) is not None:
                facts.append((lab, pct(calls[h])))
        if sell:
            w = last.get(pid)
            facts.append(("Last sold", date.fromisoformat(w).strftime("%b %-d, %Y") if w else "no sale on record"))
            facts.append((f"Sold in {SELL_WEEKS} weeks", f"{sell['copies'].get(pid, 0):,.0f} Near Mint"))
        rows = "".join(f"<span class='report-picker-key'>{k}</span><span>{v}</span>" for k, v in facts if v)
        return (f"<img src='{CDN}/{game}/{pid}.jpg' alt='{esc(c['name'])}' loading='lazy'>"
                f"<div class='report-picker-info'><span class='report-picker-title'>{esc(c['name'])}</span>"
                f"<span class='report-picker-big'>{money(c['price'])}</span>"
                f"<div class='report-picker-facts'>{rows}</div>"
                f"<a class='report-picker-open' href='/catalog/{game}/{pid}'>Open the card page</a></div>")
    items = []
    listed = sorted(members, key=lambda p: -members[p]["price"])[:TABLE_MAX]
    for pid in listed:
        c = members[pid]
        move = (f"<span class='report-picker-move report-{'up' if year[pid] >= 0 else 'down'}'>{pct(year[pid])}</span>"
                if pid in year else "<span class='report-picker-move'></span>")
        items.append(f"<div class='report-picker-item{' report-picker-on' if pid == first else ''}'>"
                     f"<span class='report-picker-name'>{esc(c['name'])}</span>"
                     f"<span class='report-picker-price'>{money(c['price'])}</span>{move}"
                     f"<div class='report-picker-detail'>{detail(pid)}</div></div>")
    n = len(members)
    head = (f"All {n} {esc(spec['label'])} Cards" if n <= TABLE_MAX
            else f"The {TABLE_MAX} Most Expensive {esc(spec['label'])} Cards")
    return (f"<h2>{head}</h2>"
            f"<p>{'Dearest first' if n <= TABLE_MAX else f'The dearest {TABLE_MAX} of {n:,}'}, "
            f"with each card's change over the past year where we have a year of prices. "
            f"Pick a card to see it.</p>"
            f"<div class='report-picker'><div class='report-picker-list'>{''.join(items)}</div>"
            f"<div class='report-picker-view'>{detail(first)}</div></div>")


def build_type_article(d, today, no_prose=False):
    game, label, spec, members = d["game"], d["label"], d["spec"], d["members"]
    plural = spec["plural"]
    sell = d["selling"]
    mc, ab, year, since = d["model_calls"], d["about"], d["year"], d["since"]
    prices = sorted(c["price"] for c in members.values())
    n, median_price, total = len(prices), statistics.median(prices), sum(prices)
    rels = sorted(c["release"] for c in members.values() if c["release"])
    idx = index_facts(d["grid"], d["index"], today)
    other = index_facts(d["grid"], d["other_index"], today) if d["other_index"] else None
    compared = f"{label}'s other cards at ${d['other_floor']:,.0f} and up"
    rose = sum(1 for v in year.values() if v > 0.5)
    fell = sum(1 for v in year.values() if v < -0.5)
    last_sale = sell["last"] if sell else {}
    # A price with no Near Mint sale behind it in QUIET_WEEKS is what someone
    # is asking, not what the card sells for (2026-12-01: Digimon's Omnimon
    # (Rare Pull) led its article as "the $4,999.98 top prize"; its last Near
    # Mint sale was in April, at about $1,220). Known only where the sales
    # were fetched; every place a price is stated then says so.
    asking = set(sell["quiet"]) if sell else set()
    asked = sum(members[p]["price"] for p in asking)
    sold_prices = [members[p]["price"] for p in (sell["copies"] if sell else {}) if p not in asking]
    # The index and the cards with a year of prices can point opposite ways
    # and both be right: the index also counts the cards first priced during
    # the year, and a new card usually falls after release (the same article
    # read "down 12.3 percent over the past year" beside "ten rose and three
    # fell, a median gain of 28.5 percent" with no word on why).
    year_median = statistics.median(year.values()) if year else None

    def sold_on(pid):
        w = last_sale.get(pid)
        return date.fromisoformat(w).strftime("%b %-d, %Y") if w else None

    def card_facts(pid, **extra):
        c = members[pid]
        return {"name": c["name"], "set": c["set"], "released": c["release"], "price_usd": round(c["price"], 2),
                "past_year_pct": r1(year.get(pid)), "since_first_priced_pct": r1(since.get(pid)),
                "first_priced": (d["paths"].get(pid) or [("",)])[0][0][:7] or None,
                "last_near_mint_sale_week_of": last_sale.get(pid) if sell else None,
                "near_mint_copies_sold_in_26_weeks": round(sell["copies"].get(pid, 0)) if sell else None,
                "model_call_1m_pct": mc.get(pid, {}).get("1m"), "model_call_6m_pct": mc.get(pid, {}).get("6m"),
                "model_call_12m_pct": mc.get(pid, {}).get("12m"), "about": ab.get(pid),
                "price_is_an_asking_price": (f"no Near Mint sale in {QUIET_WEEKS} weeks: this price is what is "
                                             "being asked, not what the card last sold for")
                if pid in asking else None, **extra}

    sections = [s for s in TYPE_SECTIONS
                if not ((s[0] == "history" and not idx)
                        or (s[0] == "after" and len(d["curve"]) < 2)
                        or (s[0] == "examples" and not d["examples"])
                        or (s[0] == "selling" and not sell))]
    big = max(d["waves"], key=lambda w: w["cards"]) if d["waves"] else None
    selling_facts = None
    if sell:
        wk = sell["per_week"]
        sold_lately = sell["covered"] - len(sell["quiet"])
        selling_facts = {
            "meaning": (f"Near Mint copies sold on TCGplayer, all printings, per complete Monday-to-Sunday week "
                        f"over the last {SELL_WEEKS} weeks, across the {sell['covered']} of {sell['of']} cards "
                        "with final sales data; other conditions are not counted"),
            "copies_per_week_median": round(statistics.median(wk)), "busiest_week_copies": round(max(wk)),
            "quietest_week_copies": round(min(wk)), "copies_in_26_weeks": round(sum(wk)),
            "cards_sold_in_last_8_weeks": sold_lately, "cards_with_no_sale_in_8_weeks": len(sell["quiet"]),
            "dearest_with_no_recent_sale": [{"name": members[p]["name"], "price_usd": round(members[p]["price"], 2),
                                             "last_near_mint_sale_week_of": last_sale.get(p)}
                                            for p in sell["quiet"][:5]]}
    # The one number the title states and the picture shows. The past year
    # when the index reaches back that far; else the change since the index
    # began (the picture's line is the whole index then, ending on that
    # number); else the median price. Titles used to take any figure from the
    # pack when there was no past year (2026-11-24: "Fell 2.4 Percent" over a
    # picture that showed a dollar total).
    yr = idx["past_year_pct"] if idx else None
    since_pct = idx["index_now_pct"] if idx and yr is None else None
    began = month_label(d["grid"][0]) if idx else None
    if yr is not None:
        figure = {"value_pct": yr, "what": "the group's price change over the past year (index.past_year_pct)"}
    elif since_pct is not None:
        figure = {"value_pct": since_pct,
                  "what": f"the group's price change since {began}, the first month of its index "
                          "(index.index_now_pct); there is no past-year figure yet, so do not call it a year"}
    else:
        figure = {"value_usd": round(median_price, 2), "what": "the median price of the group's cards"}
    per_set = collections.Counter(c["set"] or "Unlisted" for c in members.values())
    most = per_set.most_common(1)[0]
    facts = {
        "game": label, "card_type": spec["label"], "what_it_is": spec["what"],
        "headline_figure": figure,
        "per_set": {"sets": len(per_set), "median_cards_in_a_set": statistics.median(per_set.values()),
                    "fewest_in_a_set": min(per_set.values()),
                    "most_in_a_set": {"set": most[0], "cards": most[1]}},
        "scope": ((f"every priced {label} card of the rarity {spec['rarity']}" if spec.get("rarity")
                   else f"every priced {label} card whose title carries {spec['name_tag']}")
                  + (f", the {spec['skip_note']} left out" if spec.get("skip_note") else "")),
        "as_of": today.isoformat(),
        "totals": {"cards_priced": n, "sets": len({c["set"] for c in members.values()}),
                   "first_release": rels[0] if rels else None, "newest_release": rels[-1] if rels else None,
                   "median_price_usd": round(median_price, 2), "cheapest_usd": round(prices[0], 2),
                   "dearest_usd": round(prices[-1], 2),
                   "dearest_usd_is_an_asking_price": True if d["top"][0] in asking else None,
                   "dearest_with_a_sale_in_8_weeks_usd": round(max(sold_prices), 2)
                   if d["top"][0] in asking and sold_prices else None,
                   "group_value_usd": round(total, 2),
                   "group_value_usd_from_asking_prices": round(asked, 2) if total and asked / total >= 0.2 else None,
                   "biggest_release": {"set": big["set"], "cards": big["cards"]} if big else None},
        "dearest": [card_facts(pid) for pid in d["top"]],
        "index": ({**idx, "basis": ("each month's step is the average move of the cards priced in both months (a "
                                    "geometric mean: a card that doubles and a card that halves cancel, and a card "
                                    "whose price did not change counts as no change), so a newly released card "
                                    "joins the month after it is first priced; index_now, peak and trough are "
                                    "against the first month; past_year, past_six_months and past_three_months "
                                    "are the change from that long ago to today"),
                   "comparison": ({"group": compared, "cards": d["others"],
                                   "basis": (f"the same index over {label}'s other cards, each month counting the "
                                             f"cards that were at ${d['other_floor']:,.0f} or more going into that "
                                             "month, whatever they cost today; 'cards' is how many stood in the "
                                             "latest month"), **other} if other else None)}
                  if idx else None),
        "past_year": ({"cards_with_a_year_of_prices": len(year), "rose": rose, "fell": fell,
                       "median_pct": r1(year_median),
                       "cards_first_priced_within_the_year": d["newcomers"] or None,
                       "note": ((f"index.past_year_pct and these counts measure different cards: the index also "
                                 f"counts the {d['newcomers']} cards first priced during the year, each from its "
                                 "second month on, and these counts cover only the cards priced a full year. If "
                                 "you cite both, say so in a clause; never set them side by side as if one "
                                 "contradicted the other")
                                if d["newcomers"] and yr_sign(idx, year_median) else None)} if year else None),
        "age_curve": ({"basis": (f"each card against its own first price within {ANCHOR_MAX_DAYS} days of its set's "
                                 "release; cards we only began pricing later are left out, so the older sets are "
                                 "thin here; 'cards' says how many stand behind each point"),
                       "points": d["curve"]} if len(d["curve"]) >= 2 else None),
        "examples": [card_facts(e["pid"], role=e["role"]) for e in d["examples"]],
        "selling": selling_facts,
        "model": {"calls_1m": d["calls"],
                  "median_calls": {h: {"pct": r1(v), "cards": k} for h, (v, k) in d["medians"].items()},
                  "record_on_this_game": d["record"],
                  "note": ("the record is for one-month calls only; the six-month and one-year calls have not been "
                           "out long enough to check, so they are untested" if d["record"] else
                           "there is NO checked record for this game yet: none of the model's calls on it, the "
                           "one-month ones included, has been out long enough to check, so every call here is "
                           "untested")},
        "context": {"compared_against": compared} if other else None,
    }
    prose = {} if no_prose else (write_type_article(prune(facts), sections) or {})

    title = (f"{label} {plural}: {pct(yr)} over the past year across {n} cards" if yr is not None
             else f"{label} {plural}: {pct(since_pct)} since {began} across {n} cards" if since_pct is not None
             else f"{label} {plural}: {n} priced, median {money(median_price)}")
    lede = (f"{label} has {n} priced {plural} across {facts['totals']['sets']} sets, at a median "
            f"{money(median_price)}."
            + (f" As a group they are {pct(yr)} against a year ago." if yr is not None else
               f" As a group they are {pct(since_pct)} since {began}." if since_pct is not None else ""))
    written = name_comparison(prose.get("headline"), d["other_floor"]) if other else prose.get("headline")
    if written and not (carries(written, figure.get("value_pct")) if "value_pct" in figure
                        else carries(written, figure["value_usd"], money_figure=True)):
        print(f"type_articles: headline without the picture's figure, ours stands: {written!r}", file=sys.stderr)
        written = None
    title = written or title
    lede = prose.get("lede") or lede

    body = [f"<p class='report-lede'>{esc(lede)}</p>"]

    # Every card first, as a list to pick from (2026-11-14, user: the
    # six-dearest block was "not informative or interesting"; the list of
    # cards moves to the top, scrollable, a picked card showing its art,
    # price and details).
    body.append(card_picker(game, spec, members, year, mc, sell, d["top"][0]))

    # History
    if idx:
        series = [(plural, d["index"], "#ffcb05")]
        if other:
            series.append((f"Other ${d['other_floor']:,.0f}+ cards", d["other_index"], "#8b96ad"))
        chart = line_chart(d["grid"], series, title=f"{label} {plural}: price index since {month_label(d['grid'][0])}",
                           xfmt=month_label)
        table = ""
        if other:
            cell = lambda v: pct(v) if v is not None else ""
            table = ("<table class='report-table'><thead><tr><th>Change over</th>"
                     f"<th>{esc(plural)}</th><th>Other ${d['other_floor']:,.0f}+ cards</th></tr></thead><tbody>"
                     + "".join(f"<tr><td>{lab}</td><td>{cell(idx[k])}</td><td>{cell(other[k])}</td></tr>"
                               for lab, k in (("Past 3 months", "past_three_months_pct"),
                                              ("Past 6 months", "past_six_months_pct"),
                                              ("Past year", "past_year_pct"),
                                              (f"Since {month_label(d['grid'][0])}", "index_now_pct"))
                               # an index under a year old has no "Past year": no row of blanks
                               if idx[k] is not None or other[k] is not None)
                     + "</tbody></table>")
        txt = (f"Since {month_label(d['grid'][0])} the group's index stands at {pct(idx['index_now_pct'])}"
               + (f", and {pct(yr)} against a year ago" if yr is not None else "") + "."
               + (f" Of the {len(year)} cards with a year of prices, {rose} are up and {fell} are down." if year else "")
               + (f" The index also counts the {d['newcomers']} cards first priced during the year."
                  if year and d["newcomers"] and yr_sign(idx, year_median) else ""))
        body.append(ga.section(prose, "history", "The Whole History", txt, chart + table,
                               f"{plural} against {compared}, month by month."))

    # After release
    if len(d["curve"]) >= 2:
        xs = [f"{c['months_since_release']} mo" for c in d["curve"]]
        chart = line_chart(xs, [("Median card", [c["median_pct"] for c in d["curve"]], "#ffcb05"),
                                ("Upper quarter", [c["upper_quarter_pct"] for c in d["curve"]], "#7fb0ea"),
                                ("Lower quarter", [c["lower_quarter_pct"] for c in d["curve"]], "#8b96ad")],
                           title=f"{label} {plural}: price against the first price after release, by age",
                           xfmt=lambda s: s, xticks="all")
        first, last = d["curve"][0], d["curve"][-1]
        body.append(ga.section(
            prose, "after", "What Happens After Release",
            f"{first['months_since_release']} months after release the median card stood {pct(first['median_pct'])} "
            f"against its first price ({first['cards']} cards); at {last['months_since_release']} months, "
            f"{pct(last['median_pct'])} ({last['cards']} cards).",
            chart, "The typical path by months since release; half the cards sit between the outer lines."))

    # Examples
    rows = []
    for e in d["examples"]:
        pid = e["pid"]
        c = members[pid]
        meta = " · ".join(filter(None, [
            money(c["price"]) + (" asked" if pid in asking else ""),
            f"{pct(year[pid])} in a year" if pid in year else None,
            (f"last sold {sold_on(pid)}" if sold_on(pid) else "no sale on record") if sell else None]))
        rows.append(f"<div class='report-compare-row report-compare-row--solo'>"
                    f"<a class='report-compare-card' href='/catalog/{game}/{pid}'>"
                    f"<img src='{CDN}/{game}/{pid}.jpg' alt='{esc(c['name'])}' loading='lazy'>"
                    f"<span class='report-compare-name'><span class='report-compare-swatch-own'></span>{esc(c['name'])}</span>"
                    f"<span class='report-compare-meta'>{esc(meta)}</span></a>"
                    f"<div class='report-compare-like'><span class='report-compare-label'>"
                    f"{esc(e['role'][0].upper() + e['role'][1:])} · {esc(c['set'] or '')}"
                    f"{' · released ' + esc(day_label(c['release'])) if c['release'] else ''}</span></div>"
                    f"{history_chart(d['paths'].get(pid) or [], c['price'], mc.get(pid, {}), c['name'])}</div>")
    if rows:
        e0 = members[d["examples"][0]["pid"]]
        body.append(ga.section(
            prose, "examples", "A Few Cards That Tell the Story",
            (f"{e0['name']} carries the highest price, {money(e0['price'])}, an asking price: it has had no "
             f"Near Mint sale in {QUIET_WEEKS} weeks." if d["examples"][0]["pid"] in asking else
             f"{e0['name']} is {d['examples'][0]['role']} at {money(e0['price'])}."),
            f"<div class='report-compare'>{''.join(rows)}</div>",
            "Each card's whole priced history, then the model's one-month, six-month and one-year calls."))

    # How often they sell
    if sell:
        f = selling_facts
        chart = line_chart(sell["weeks"], [("Copies sold", sell["per_week"], "#ffcb05")],
                           title=f"{label} {plural}: Near Mint copies sold per week, all {sell['covered']} cards together",
                           xfmt=lambda s: date.fromisoformat(s).strftime("%b %-d"), yfmt=lambda v: f"{v:,.0f}")
        table = ""
        if sell["quiet"]:
            table = ("<table class='report-table'><thead><tr><th>No Near Mint sale in "
                     f"{QUIET_WEEKS} weeks</th><th>Price shown</th><th>Last sold</th></tr></thead><tbody>"
                     + "".join(f"<tr><td>{card_link(game, p, members[p]['name'])}</td><td>{money(members[p]['price'])}</td>"
                               f"<td>{sold_on(p) or 'none on record'}</td></tr>" for p in sell["quiet"][:8])
                     + "</tbody></table>")
        body.append(ga.section(
            prose, "selling", "How Often They Actually Sell",
            f"Across all {sell['covered']} cards, a typical week sees {f['copies_per_week_median']} Near Mint copies "
            f"sold. {f['cards_with_no_sale_in_8_weeks']} of the cards have had no Near Mint sale in {QUIET_WEEKS} "
            "weeks, so the price shown for those is an asking price, not a recent sale.",
            chart + table,
            f"Near Mint copies per week for the whole group; the table lists the dearest cards with no sale in {QUIET_WEEKS} weeks."))

    # Outlook
    c, rec, med = d["calls"], d["record"], d["medians"]
    txt = ""
    if med:
        txt = "The model's median call on the group is " + ", ".join(
            f"{pct(v)} over {ga.HORIZON_LABEL[h].lower()}" for h, (v, _k) in med.items()) + "."
    if rec:
        txt += (f" On {label} its one-month forecasts have missed by {rec['typical_miss_pct']} percent "
                f"on average, against {rec['flat_baseline_miss_pct']} percent for assuming no change; the "
                "six-month and one-year calls have not been out long enough to check.")
    extra = ""
    if med:
        rws = "".join(f"<tr><td>{ga.HORIZON_LABEL[h]}</td><td>{pct(v)}</td><td>{k}</td></tr>"
                      for h, (v, k) in med.items())
        extra = ("<table class='report-table'><thead><tr><th>Window</th><th>Model, median call</th><th>Cards</th>"
                 f"</tr></thead><tbody>{rws}</tbody></table>")
    links = (f"More on {esc(label)} is under <a href='/articles?game={game}'>its articles</a>; how the forecasts "
             "are made and checked is on the About page.")
    body.append(ga.model_corner(prose, "outlook", "What to Expect", txt or f"The model has no calls on {plural} yet.",
                                [], game, None, links, extra=extra))

    # The article ends on the outlook (2026-11-14, user: the sign-off joke
    # and the scope note under it read as "weird"); no closer, no footnote.

    # The picture stays light (2026-11-14, user: "this is too crowded"): the
    # group's name alone as its headline, three short stats in whole
    # dollars, and the index over the past year only (the whole index when
    # it is younger than a year), so the line ends on the same number the
    # title states.
    stats = [[f"{n}", "priced cards", None], [f"${median_price:,.0f}", "median price", None]]
    stats.append([f"{yr:+.1f}%", "past year", "up" if yr >= 0 else "down"] if yr is not None
                 else [f"{since_pct:+.1f}%", f"since {began}", "up" if since_pct >= 0 else "down"]
                 if since_pct is not None else [f"${total:,.0f}", "group value", None])
    cards = [[game, pid, members[pid]["name"]] for pid in d["top"] if ga.has_art(game, pid)][:3]
    drawn = hero_line(d["grid"], d["index"], today)
    hero, thumb = ga.hero_and_thumb("type", game, title, today, stats, cards,
                                    ([g for g, _v in drawn], [v for _g, v in drawn]) if drawn else None,
                                    headline=f"{label} {plural}")
    return {"slug": f"card-type-{game}-{d['type']}-{today.isoformat()}", "kind": "type", "focus": d["type"],
            "game": game, "set_name": plural, "title": title, "summary": lede,
            "body_html": "".join(body), "thumb": thumb, "hero": hero}
