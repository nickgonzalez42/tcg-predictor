#!/usr/bin/env python3
"""
Prerender the SPA's pages as static HTML for crawlers (2026-09-26).

Runs ON PROD (stdlib only) after each data push: the box already holds every
database, so ~200k card stubs regenerate in minutes with no upload. Caddy
serves these ONLY to crawler user-agents at the same URLs (dynamic
rendering); humans keep the full SPA. Content mirrors what the app shows —
same prices, ladder, forecasts — so bot and human views stay equivalent.

Output (atomic swap):  <root>/static/prerender/
    index.html                     homepage snapshot (intro + top movers)
    about|privacy|terms|contact.html
    catalog/{game}/{id}.html       every catalog-visible card

Usage:  python3 prerender_pages.py [--root /srv/tcg]
"""

import argparse
import glob
import html
import itertools
import json
import os
import re
import shutil
import sqlite3
import time
from datetime import date, timedelta

SITE = "https://cardstock.guide"
GAME_LABELS = {
    "pokemon": "Pokémon", "magic": "Magic", "yugioh": "Yu-Gi-Oh!", "onepiece": "One Piece",
    "lorcana": "Lorcana", "digimon": "Digimon", "gundam": "Gundam",
    "starwars": "Star Wars Unlimited", "fleshandblood": "Flesh and Blood",
    "sorcery": "Sorcery", "riftbound": "Riftbound", "cyberpunk": "Cyberpunk",
}
IMG = "https://d18pzythfo0bgy.cloudfront.net"
# AdSense is OFF until the site is approved (2026-10-29): the loader costs
# about 250 KB and three third-party connections on every page view and
# earns nothing while the application is rejected. Flip to True after
# approval; the client app has the same switch in lib/adsense.ts.
ADSENSE_ENABLED = False
ADS = ('<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-3270328826867583" crossorigin="anonymous"></script>' if ADSENSE_ENABLED else "")
CSS = """
:root{--bg:#101623;--text:#e6ebf4;--muted:#8b96ad;--border:#2e3a52;--brand:#3d7dca}
body{margin:0;background:var(--bg);color:var(--text);
font:16px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif}
.wrap{max-width:760px;margin:0 auto;padding:24px 16px 48px}
a{color:var(--brand);text-decoration:none}a:hover{text-decoration:underline}
header{display:flex;gap:14px;align-items:baseline;border-bottom:1px solid var(--border);
padding-bottom:12px;margin-bottom:20px}header .logo{font-weight:800;color:var(--text)}
h1{font-size:24px;margin:8px 0 4px}h2{font-size:18px;margin:24px 0 8px}
.muted{color:var(--muted);font-size:14px}
table{border-collapse:collapse;width:100%;margin:10px 0}
td,th{border-bottom:1px solid var(--border);padding:6px 8px;text-align:left;font-size:14.5px}
img.card{max-width:240px;border-radius:6%/4.3%;float:right;margin:0 0 12px 16px}
img.card[src*="/sorcery/"]{border-radius:10%/7.2%}
footer{border-top:1px solid var(--border);margin-top:32px;padding-top:12px;
color:var(--muted);font-size:13.5px}
.crumbs{color:var(--muted);font-size:13.5px;margin:0 0 6px}
ul.plain{list-style:none;padding:0;margin:8px 0}ul.plain li{padding:3px 0}
"""

NAV = (f'<header><a class="logo" href="{SITE}/">CardStock</a>'
       f'<nav><a href="{SITE}/catalog">Catalog</a> <a href="{SITE}/sets">Sets</a> '
       f'<a href="{SITE}/reports">Reports</a> '
       f'<a href="{SITE}/articles">Articles</a> '
       f'<a href="{SITE}/guides">Guides</a> '
       f'<a href="{SITE}/about">About</a></nav></header>')
FOOT = (f'<footer><p>CardStock tracks trading card prices and publishes model forecasts '
        f'with a public track record. Not financial advice. '
        f'<a href="{SITE}/about">How the forecasts work</a> · '
        f'<a href="{SITE}/privacy">Privacy</a> · <a href="{SITE}/terms">Terms</a> · '
        f'<a href="{SITE}/contact">Contact</a></p></footer>')


# Favicon set (2026-11-02). Google Search reads the icon from the HOME page
# only, and crawlers get THIS prerendered copy, which used to declare no
# icon at all; Google then fell back to /favicon.ico and got the SPA shell.
# Search supports ICO/PNG but not SVG, so the raster files come first.
ICONS = """<link rel="icon" href="/favicon.ico" sizes="48x48">
<link rel="icon" type="image/png" sizes="96x96" href="/favicon-96.png">
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">"""

def ld_script(items):
    """schema.org blocks for the page head (2026-11-24). `</` is escaped so a
    card name can never close the script element."""
    return "".join(
        '<script type="application/ld+json">'
        + json.dumps(it, ensure_ascii=False).replace("</", "<\\/") + "</script>\n"
        for it in (items or []))


def page(path, title, desc, body, og_image=None, ld=None, bare_title=False):
    # og:image + summary_large_image turn every link pasted into Discord,
    # Slack or X into a rich card-art preview — the cheapest ad the site has.
    # bare_title: the title already names the site (the home page's does).
    t, d = html.escape(title), html.escape(desc)
    full = t if bare_title else f"{t} | CardStock"
    # Every page carries a share picture (2026-11-24): the home page and the
    # hubs had none, so a link to cardstock.guide itself previewed as bare text.
    og_image = og_image or f"{SITE}/og-image.png?v=4"
    og_img = (f'<meta property="og:image" content="{html.escape(og_image)}">\n'
              f'<meta name="twitter:card" content="summary_large_image">\n')
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{full}</title>
<meta name="description" content="{d}">
<link rel="canonical" href="{SITE}{path}">
{ICONS}
<meta name='impact-site-verification' value='7bff3025-2f3e-4682-9142-9dbdfc5ec089'>
<meta property="og:title" content="{t}"><meta property="og:description" content="{d}">
<meta property="og:url" content="{SITE}{path}"><meta property="og:site_name" content="CardStock">
{og_img}{ld_script(ld)}{ADS}
<style>{CSS}</style></head>
<body><div class="wrap">{NAV}{body}{FOOT}</div></body></html>"""


def money(v):
    return f"${v:,.2f}" if v is not None else "n/a"


GRADE_COLS = [("ungraded", "Ungraded"), ("grade7", "Grade 7"), ("grade8", "Grade 8"),
              ("grade9", "Grade 9"), ("grade95", "Grade 9.5"), ("psa10", "PSA 10")]


HZ_WORDS = {"1m": "the next month", "6m": "the next six months", "12m": "the next year"}


def reason_block(reasons):
    """The model's written reasoning, which is the one genuinely unique piece
    of prose a card page owns (2026-10-25). Two horizons: the year-ahead call
    carries the trajectory story, the month-ahead one the near-term read."""
    out = []
    for h in ("12m", "1m"):
        text = (reasons or {}).get(h)
        if not text:
            continue
        out.append(f'<p><strong>Over {HZ_WORDS[h]}:</strong> {html.escape(text)}</p>')
    if not out:
        return ""
    return ("<h2>Why we expect this</h2>" + "".join(out) +
            f'<p class="muted">Every forecast is saved the day it is made and checked '
            f'against the real price when its date arrives. The whole record, misses '
            f'included, is on the <a href="{SITE}/about">track record page</a>.</p>')


def slugify(name):
    """A set page's slug, exactly as pipeline/set_pages.py makes it."""
    s = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")
    return s[:80] or "set"


def card_title(name, number, set_name):
    """One title per card (2026-11-24). "{name} price & forecast" was shared
    by 122,278 of the 231,676 card pages: every printing of a card, every
    Pikachu. With the number and the set it is shared by 22."""
    head = f"{name} {number}" if number and number not in name else name
    return f"{head} Price & Forecast" + (f" - {set_name}" if set_name else "")


QUIET_WEEKS = 4      # the app's sales table: no Near Mint copy in the last four full weeks


def day_label(iso):
    """2026-06-08 -> Jun 8, 2026."""
    try:
        d = date.fromisoformat(str(iso)[:10])
    except (TypeError, ValueError):
        return str(iso or "")
    return f"{d:%b} {d.day}, {d.year}"


def quiet_weeks(sale):
    """Full weeks without a Near Mint sale before the sales were last counted:
    the app's own count (CardDetails' sales table). sale = (last_sale_week,
    counted_on); None when the card has no sale on record or no dates."""
    try:
        last, counted = date.fromisoformat(sale[0]), date.fromisoformat(sale[1])
    except (TypeError, ValueError, IndexError):
        return None
    running = counted - timedelta(days=counted.weekday())     # the week the count fell in
    return max((running - last).days // 7 - 1, 0)


def price_line(name, nm, as_of, sale):
    """The sentence that states the price, and what stands behind it.

    It used to read "sells for about $X ... going by TCGplayer sales" for
    every card (2026-12-01: so did a $3,898.96 card with no Near Mint sale
    in 23 weeks). `sale` is the card's row of the nightly card_sales table,
    (last_sale_week, counted_on), or None when the sales crawl has not
    reached the card or the table is not there: then the line claims
    nothing about sales. A card that sold inside the last QUIET_WEEKS full
    weeks keeps the old wording; a quiet one says how long it has been and
    that the price may be an asking price, as the app's card page does."""
    n, price = html.escape(name), money(nm)
    market = f"TCGplayer's Near Mint market price for {n} is {price} as of {as_of}."
    if not sale:
        return market
    last, counted = sale
    if not last:
        return (f"{market} We have no Near Mint sale of it on record (sales last counted "
                f"{day_label(counted)}), so the price may reflect asking prices rather than sales.")
    quiet = quiet_weeks(sale)
    if quiet is None:
        return market
    if quiet < QUIET_WEEKS:
        return f"A Near Mint copy of {n} sells for about {price} as of {as_of}, going by TCGplayer sales."
    return (f"{market} No Near Mint copies sold on TCGplayer in the {quiet} weeks before we last "
            f"counted ({day_label(counted)}); the last sale was the week of {day_label(last)}. "
            f"The price may reflect asking prices rather than recent sales.")


def worth_block(name, nm, ladder, fc, as_of, sale=None):
    """The answer to "what is this card worth", in sentences (2026-11-24):
    the question people type, and text a search snippet or an AI assistant
    can quote whole. The numbers are the ones in the tables under it."""
    if not nm:
        return ""
    out = [price_line(name, nm, as_of, sale)]
    psa10 = (ladder or {}).get("psa10")
    if psa10:
        out.append(f"A PSA 10 goes for about {money(psa10)}.")
    by_h = {h: f for h, f, _lo, _hi in fc}
    if by_h.get("1m"):
        line = (f"We expect about {money(by_h['1m'])} a month from now "
                f"({(by_h['1m'] / nm - 1) * 100:+.1f}%)")
        if by_h.get("12m"):
            line += (f" and about {money(by_h['12m'])} in a year "
                     f"({(by_h['12m'] / nm - 1) * 100:+.1f}%)")
        out.append(line + ".")
    return f"<h2>What is {html.escape(name)} worth?</h2><p>{' '.join(out)}</p>"


def crumb_ld(trail):
    """trail = [(name, absolute url)], the page itself last."""
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": u}
                                for i, (n, u) in enumerate(trail)]}


def card_ld(game, label, r, ladder, desc):
    """The card as a schema.org Product. This is a price guide, not a shop,
    so the offer is an AggregateOffer: the lowest and highest price the page
    shows (Near Mint up to PSA 10), which is what the card sells for."""
    pid, name, _set, _rarity, number, _text, nm = r
    prod = {"@context": "https://schema.org", "@type": "Product",
            "name": f"{name} ({number})" if number and number not in name else name,
            "image": f"{IMG}/{game}/{pid}.jpg", "description": desc,
            "url": f"{SITE}/catalog/{game}/{pid}", "category": f"{label} trading card"}
    prices = [v for v in [nm] + [(ladder or {}).get(c) for c, _ in GRADE_COLS[1:]] if v]
    if prices:
        prod["offers"] = {"@type": "AggregateOffer", "priceCurrency": "USD",
                          "lowPrice": f"{min(prices):.2f}", "highPrice": f"{max(prices):.2f}"}
    return prod


def card_body(game, r, ladder, fc, reasons=None, label=None, hub="/catalog",
              set_path=None, mates=(), as_of="", sale=None):
    """hub: the game's set index (or the catalog); set_path: the card's set
    page when there is one; mates: [(product_id, name, price)] other cards
    of the set, dearest first."""
    pid, name, set_name, rarity, number, desc, nm = r
    e = html.escape
    label = label or game
    rows = []
    if nm is not None:
        rows.append(f"<tr><td>Near Mint market price</td><td>{money(nm)}</td></tr>")
    for col, glabel in GRADE_COLS[1:]:
        v = ladder.get(col) if ladder else None
        if v:
            rows.append(f"<tr><td>{glabel}</td><td>{money(v)}</td></tr>")
    fc_rows = "".join(
        f"<tr><td>{h.upper()} forecast</td><td>{money(f_price)}</td>"
        f"<td class='muted'>range {money(lo)} – {money(hi)}</td></tr>"
        for h, f_price, lo, hi in fc)
    img = f'<img class="card" src="{IMG}/{game}/{pid}.jpg" alt="{e(name)} card image">'
    d = f"<p>{e(desc)}</p>" if desc else ""
    # Where the card sits (2026-11-24): a card page linked to nothing but the
    # site's menu, so a crawler that landed on one could not reach its set or
    # the cards next to it.
    trail = [f'<a href="{SITE}/">CardStock</a>',
             f'<a href="{SITE}{hub}">{e(label)} card prices</a>']
    if set_name:
        trail.append(f'<a href="{SITE}{set_path}">{e(set_name)}</a>' if set_path
                     else e(set_name))
    crumbs = '<p class="crumbs">' + " › ".join(trail) + "</p>"
    related = ""
    if mates and set_name:
        items = "".join(
            f"<li><a href='{SITE}/catalog/{game}/{mp}'>{e(mn)}</a> "
            f"<span class='muted'>{money(mnm)}</span></li>" for mp, mn, mnm in mates)
        every = (f"<p><a href='{SITE}{set_path}'>Every card in {e(set_name)}, with its "
                 f"price →</a></p>" if set_path else "")
        related = f"<h2>More from {e(set_name)}</h2><ul class='plain'>{items}</ul>{every}"
    return (f'{crumbs}{img}<h1>{e(name)}</h1>'
            f'<p class="muted">{e(set_name or "")} · {e(rarity or "")}'
            + (f' · #{e(number)}' if number else '') + f' · {e(label)}</p>'
            + worth_block(name, nm, ladder, fc, as_of, sale) +
            f'<table>{"".join(rows)}</table>'
            + (f'<h2>Model price forecasts</h2><table>{fc_rows}</table>' if fc_rows else '')
            + reason_block(reasons)
            + (f'<h2>Card text</h2>{d}' if d else '') + related +
            f'<p><a href="{SITE}/catalog/{game}/{pid}">Interactive price chart, full history '
            f'and past-forecast track record →</a></p>')


PROSE = {
    "about": None,   # filled below; About mirrors the SPA page's current copy
}


def write(root_new, rel, content):
    p = os.path.join(root_new, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)


class Beside:
    """One table's rows for one game, read in card-id order beside the cards.

    rows: an iterator of tuples that START with a product_id and are sorted
    by it (the query's ORDER BY). of(pid) returns that card's rows without
    the id, [] when it has none. The cards are walked in the same order, so
    the table is read once, front to back, and nothing of it is kept: the
    forecasts and their written reasons for every game at once were most of
    the 800 MB this script was killed at (see main)."""

    def __init__(self, rows):
        self._groups = itertools.groupby(rows, key=lambda r: r[0])
        self._pid, self._rows = None, []
        self._asked, self._done = None, False

    def of(self, pid):
        # Asking out of order would skip rows without a word, and a page
        # would quietly lose its forecast. Better no pages tonight.
        if self._asked is not None and pid <= self._asked:
            raise ValueError(f"cards not in id order: {pid} after {self._asked}")
        self._asked = pid
        while not self._done and (self._pid is None or self._pid < pid):
            try:
                self._pid, group = next(self._groups)
                self._rows = [r[1:] for r in group]
            except StopIteration:
                self._done, self._pid, self._rows = True, None, []
        return self._rows if self._pid == pid else []


def rows_or_none(conn, sql, args):
    """A query's rows; none at all when its table is not there yet (the
    first night of a new table), as the old whole-table loads allowed."""
    try:
        return conn.execute(sql, args)
    except sqlite3.Error:
        return iter(())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/srv/tcg")
    ap.add_argument("--games", help="comma-separated subset (a test run)")
    ap.add_argument("--limit", type=int, help="cards per game (a test run)")
    args = ap.parse_args()
    t0 = time.time()
    data = os.path.join(args.root, "data")
    cards_dir = os.path.join(data, "cards")
    out_final = os.path.join(args.root, "static", "prerender")
    out_new = out_final + "-new"
    if os.path.exists(out_new):
        shutil.rmtree(out_new)

    # Memory (2026-12-10). This used to load, for every game at once, each
    # ladder, each forecast with its written reason and each last-sale row
    # into dicts, and then each game's cards with their card text. On the
    # 1.9 GB server it was killed for memory at about 800 MB on four nights
    # (12-04, 12-05, 12-07, 12-08); the reasons alone are 181 MB of text.
    # Every table here is keyed by product_id and the cards come in that
    # order, so each game's rows are now read beside its cards (Beside) and
    # only the set lists are held. Measured on a copy of the 12-10 data,
    # all twelve games, 232,791 card pages, every file the same byte for
    # byte: peak memory 875 MB before, 50 MB after. Processor time is the
    # same; on the Mac the run took 80 to 105 s against 72 to 77, because
    # the reads now fall between the file writes instead of before them
    # (with the writes switched off, 37 s against 34).
    pc = sqlite3.connect(os.path.join(cards_dir, "pricecharting.db"))
    pred = sqlite3.connect(os.path.join(cards_dir, "predictions.db"))
    try:
        top = pred.execute(
            "SELECT game, product_id, base_price, forecast_price FROM forecasts "
            "WHERE target='ungraded' AND horizon='1m' AND printing='' AND base_price >= 10 "
            "ORDER BY forecast_price/base_price DESC LIMIT 20").fetchall()
    except sqlite3.Error:
        top = []
    try:
        reports = pred.execute(
            "SELECT slug, title, published_at, summary FROM reports "
            "ORDER BY published_at DESC").fetchall()
    except sqlite3.Error:
        reports = []
    try:   # per-game articles (2026-11-06); the table appears with the first run
        articles = pred.execute(
            "SELECT slug, title, published_at, summary FROM articles "
            "ORDER BY published_at DESC, slug").fetchall()
    except sqlite3.Error:
        articles = []

    # The set pages that exist (pipeline/set_pages.py ships this list with
    # them): a card links to its set page only when there is one.
    try:
        with open(os.path.join(args.root, "static", "sets", "manifest.txt"),
                  encoding="utf-8") as f:
            set_paths = {line.strip() for line in f if line.startswith("/sets")}
    except OSError:
        set_paths = set()
    as_of = f"{date.today():%B} {date.today().day}, {date.today().year}"

    n_cards = 0
    per_game = {}                 # game -> card pages written
    top_names = {}                # the names of the home page's twenty top calls
    top_keys = {(g, pid) for g, pid, _b, _f in top}
    grade_cols = [c for c, _ in GRADE_COLS]
    for db in sorted(glob.glob(os.path.join(data, "*_cards.db"))):
        game = os.path.basename(db).replace("_cards.db", "")
        if args.games and game not in args.games.split(","):
            continue
        label = GAME_LABELS.get(game, game)
        which = ("FROM cards WHERE near_mint_price IS NOT NULL AND image_path IS NOT NULL "
                 "AND name IS NOT NULL")
        # product_id is the cards table's key, so this is the order it was
        # always read in; it is spelled out because Beside depends on it.
        by_id = " ORDER BY product_id" + (f" LIMIT {int(args.limit)}" if args.limit else "")
        conn = sqlite3.connect(db)
        # First pass: who is in which set (a card page lists its set-mates).
        # It needs no order, so SQLite answers it from idx_cards_catalog
        # alone and the table is still read only once (0.4 s for all games
        # against 7 s). A test run's LIMIT must pick the same cards in both
        # passes, so only then is this one ordered too.
        by_set = {}
        for pid, name, sname, nm in conn.execute(
                "SELECT product_id, name, set_name, near_mint_price " + which
                + (by_id if args.limit else "")):
            if sname and sname.strip():
                by_set.setdefault(sname.strip(), []).append((pid, name, nm))
        # Dearest first, ties by id: what the stable sort by price gave when
        # the cards arrived in id order.
        for members in by_set.values():
            members.sort(key=lambda m: (-(m[2] or 0), m[0]))
        slug_uses = {}
        for sname in by_set:
            slug_uses[slugify(sname)] = slug_uses.get(slugify(sname), 0) + 1
        hub = f"/sets/{game}" if f"/sets/{game}" in set_paths else "/catalog"
        # Second pass: one card at a time, with its card text, and this
        # game's ladders, forecasts and last sales read beside it.
        ladder_of = Beside(pc.execute(
            "SELECT product_id, ungraded, grade7, grade8, grade9, grade95, psa10 "
            "FROM pricecharting WHERE game=? ORDER BY product_id", (game,)))
        calls_of = Beside(rows_or_none(
            pred, "SELECT product_id, horizon, base_price, forecast_price, low, high, reason "
                  "FROM forecasts WHERE game=? AND target='ungraded' AND printing='' "
                  "AND horizon IN ('1m','6m','12m') ORDER BY product_id", (game,)))
        # When each card last sold (build_card_trends.build_sales, 2026-12-01).
        # No table (the first night, or its step failed): every card page
        # states the market price and claims nothing about sales.
        sale_of = Beside(rows_or_none(
            pred, "SELECT product_id, last_sale_week, counted_on FROM card_sales "
                  "WHERE game=? ORDER BY product_id", (game,)))
        for r in conn.execute(
                "SELECT product_id, name, set_name, rarity, card_number, description, "
                "near_mint_price " + which + by_id):
            pid, name = r[0], r[1]
            sname = (r[2] or "").strip()
            # Two sets whose names make the same slug: set_pages gives the
            # second a suffix this file cannot know, so neither gets a link.
            sp = f"/sets/{game}/{slugify(sname)}"
            set_path = sp if sname and slug_uses.get(slugify(sname)) == 1 and sp in set_paths else None
            mates = [m for m in by_set.get(sname, []) if m[0] != pid][:8]
            ladder = ladder_of.of(pid)
            ladder = dict(zip(grade_cols, ladder[0])) if ladder else None
            calls = calls_of.of(pid)          # [(horizon, base, forecast, low, high, reason)]
            reasons = {h: why for h, _base, _fp, _lo, _hi, why in calls if why}
            sale = sale_of.of(pid)
            # The model's call is a return from the price it saw; the page
            # applies it to today's price, as the app does (2026-11-06).
            fc = []
            for h, base, fp, lo, hi, _why in sorted(
                    calls, key=lambda x: {"1m": 0, "6m": 1, "12m": 2}[x[0]]):
                k = r[6] / base if r[6] and base else 1.0
                fc.append((h, fp * k, lo * k, hi * k))
            body = card_body(game, r, ladder, fc, reasons or None, label=label,
                             hub=hub, set_path=set_path, mates=mates, as_of=as_of,
                             sale=sale[0] if sale else None)
            # Forecast in the description = the hook in a link preview.
            fc_bit = ""
            if fc and r[6]:
                _h, fp, _lo, _hi = fc[0]
                if fp and r[6] > 0:
                    fc_bit = f" 1-month forecast {money(fp)} ({(fp / r[6] - 1) * 100:+.1f}%)."
            psa_bit = f" PSA 10 {money(ladder['psa10'])}." if ladder and ladder.get("psa10") else ""
            where = ", ".join(x for x in (r[4], sname) if x)
            desc = (f"{name} ({where}) price: {money(r[6])} Near Mint.{psa_bit}{fc_bit} "
                    f"Graded prices and AI forecasts with a public accuracy record.")
            trail = [("CardStock", f"{SITE}/"), (f"{label} card prices", f"{SITE}{hub}")]
            if set_path:
                trail.append((sname, f"{SITE}{set_path}"))
            trail.append((name, f"{SITE}/catalog/{game}/{pid}"))
            write(out_new, f"catalog/{game}/{pid}.html",
                  page(f"/catalog/{game}/{pid}", card_title(name, r[4], sname), desc, body,
                       og_image=f"{IMG}/{game}/{pid}.jpg",
                       ld=[card_ld(game, label, r, ladder, desc), crumb_ld(trail)]))
            if (game, pid) in top_keys:
                top_names[(game, pid)] = name
            per_game[game] = per_game.get(game, 0) + 1
            n_cards += 1
        conn.close()
    pc.close()
    pred.close()

    movers = "".join(
        f"<tr><td><a href='{SITE}/catalog/{g}/{pid}'>{html.escape(top_names.get((g, pid), str(pid)))}</a></td>"
        f"<td>{html.escape(GAME_LABELS.get(g, g))}</td><td>{money(b)}</td><td>{money(f)}</td></tr>"
        for g, pid, b, f in top if (g, pid) in top_names)
    # The home page (2026-11-24): its title said "CardStock" twice, it carried
    # no structured data (crawlers get THIS copy, not the app shell that has
    # it) and it linked to no game, set, article or guide.
    # Most cards first. Games with the same count (a test run's LIMIT) keep
    # file order; they used to come out of a set, in an order that changed
    # from one run to the next.
    games_here = sorted(per_game, key=lambda g: -per_game[g])
    game_links = "".join(
        f"<li><a href='{SITE}{'/sets/' + g if '/sets/' + g in set_paths else '/catalog?game=' + g}'>"
        f"{html.escape(GAME_LABELS.get(g, g))} card prices</a></li>" for g in games_here)
    latest = "".join(
        f"<li><a href='{SITE}/articles/{html.escape(slug)}'>{html.escape(title)}</a></li>"
        for slug, title, _pub, _sum in articles[:6])
    latest_reports = "".join(
        f"<li><a href='{SITE}/reports/{html.escape(slug)}'>{html.escape(title)}</a></li>"
        for slug, title, _pub, _sum in reports[:3])
    home_ld = [
        {"@context": "https://schema.org", "@type": "WebSite", "name": "CardStock",
         "alternateName": ["CardStock Guide", "cardstock.guide"], "url": f"{SITE}/",
         "description": "Trading card prices and price predictions, checked in public."},
        {"@context": "https://schema.org", "@type": "Organization", "name": "CardStock",
         "url": f"{SITE}/", "logo": f"{SITE}/apple-touch-icon.png",
         "email": "hello@cardstock.guide"},
    ]
    write(out_new, "index.html", page(
        "/", "CardStock: Trading Card Prices and Price Predictions",
        "Daily trading card prices and AI price predictions for Pokémon, Magic, Yu-Gi-Oh!, "
        "One Piece, Lorcana and seven more games, with every forecast checked in public.",
        f"<h1>Trading card prices and price predictions, with receipts</h1>"
        f"<p>CardStock tracks {n_cards:,} cards across twelve games, publishes model price "
        f"forecasts for one month to a year ahead, and checks every forecast in public once "
        f"its date arrives. Weekly <a href='{SITE}/reports'>market reports</a> round up what "
        f"moved; the <a href='{SITE}/about'>About page</a> explains the model in plain "
        f"language.</p><h2>Model's top 1-month calls right now</h2>"
        f"<table><tr><th>Card</th><th>Game</th><th>Price</th><th>1M forecast</th></tr>"
        f"{movers}</table>"
        f"<h2>Card prices by game</h2><ul class='plain'>{game_links}</ul>"
        + (f"<h2>Latest articles</h2><ul class='plain'>{latest}</ul>"
           f"<p><a href='{SITE}/articles'>All articles →</a></p>" if latest else "")
        + (f"<h2>Latest market reports</h2><ul class='plain'>{latest_reports}</ul>"
           f"<p><a href='{SITE}/reports'>All reports →</a></p>" if latest_reports else "")
        + f"<p>New to card prices? Start with the <a href='{SITE}/guides'>guides</a> or the "
          f"<a href='{SITE}/guides/faq'>questions people ask us</a>.</p>",
        ld=home_ld, bare_title=True))

    # ---- hub pages (2026-10-25) --------------------------------------------
    # /catalog, /reports and /guides rendered nothing at all without
    # JavaScript: a crawler saw a bare title where a human sees the whole
    # site. Each hub now lists what it holds, so the three entry points carry
    # real content and link onward to the pages worth crawling.
    game_rows = "".join(
        f"<tr><td><a href='{SITE}{'/sets/' + g if '/sets/' + g in set_paths else '/catalog?game=' + g}'>"
        f"{html.escape(GAME_LABELS.get(g, g))}</a></td><td>{n:,} cards</td></tr>"
        for g, n in sorted(per_game.items(), key=lambda kv: -kv[1]))
    write(out_new, "catalog.html", page(
        "/catalog", "Trading Card Price Catalog: Prices and Forecasts for 12 Games",
        "Browse trading card prices and model forecasts across twelve games, with "
        "graded price ladders and a public forecast track record.",
        f"<h1>Card price catalog</h1>"
        f"<p>Every card CardStock prices, across twelve trading card games: the Near Mint "
        f"market price, the graded ladder from Grade 7 to PSA 10, a price history chart, and "
        f"model forecasts one month, six months and a year ahead. Each forecast is saved and "
        f"checked against the real price once its date arrives, and the "
        f"<a href='{SITE}/about'>track record</a> shows how that has gone.</p>"
        f"<h2>Games we price</h2><table><tr><th>Game</th><th>Priced cards</th></tr>"
        f"{game_rows}</table>"
        f"<p>Prices come from daily TCGplayer sales for raw cards and PriceCharting's "
        f"per-grade history for graded ones. The weekly "
        f"<a href='{SITE}/reports'>market report</a> rounds up what moved.</p>"))

    report_rows = "".join(
        f"<li><a href='{SITE}/reports/{html.escape(slug)}'>{html.escape(title)}</a>"
        f"<div class='muted'>{html.escape(day_label(published))} · {html.escape(summary or '')}</div></li>"
        for slug, title, published, summary in reports[:40])
    write(out_new, "reports.html", page(
        "/reports", "Weekly Trading Card Market Reports",
        "A data-driven look at the week in trading card prices, published every Friday: the "
        "biggest movers, what each game did, and the model's accuracy scorecard.",
        f"<h1>Weekly reports</h1>"
        f"<p>Every Friday CardStock publishes two reports. The market report covers what "
        f"actually moved: the week's biggest risers and fallers, how each game traded, and the "
        f"groups and sets behind the moves. The model report is the running scorecard of how "
        f"our own forecasts have done, checked against the real prices, misses included. The "
        f"archive below goes back to the first report.</p>"
        f"<ul>{report_rows}</ul>" if reports else
        f"<h1>Weekly reports</h1><p>The first weekly report lands this Friday.</p>"))

    article_rows = "".join(
        f"<li><a href='{SITE}/articles/{html.escape(slug)}'>{html.escape(title)}</a>"
        f"<div class='muted'>{html.escape(day_label(published))} · {html.escape(summary or '')}</div></li>"
        for slug, title, published, summary in articles[:60])
    write(out_new, "articles.html", page(
        "/articles", "Trading Card Game Articles: Set Reports and Price Trends",
        "Articles on every game we track: its newest set, its other new releases and how "
        "the whole game traded, with the cards, the charts and the model's outlook.",
        f"<h1>Game articles</h1>"
        f"<p>Every game we track gets a set report and a game report on no fixed day: "
        f"about every three weeks for the biggest games, about every five for the rest. "
        f"The set report takes turns between the newest set (the "
        f"chase cards, the movers, the rarities, its path since release) and the game's "
        f"other recent releases (promos, decks, side products); the game report covers "
        f"the whole game (the week's drift, which sets moved, the biggest movers and how "
        f"our model has been doing on it). Card type reports follow one kind of card, like "
        f"One Piece Manga cards, through its whole price history.</p>"
        f"<ul>{article_rows}</ul>" if articles else
        f"<h1>Game articles</h1><p>The first game articles land this week.</p>"))

    guides = []
    for gp in sorted(glob.glob(os.path.join(args.root, "static", "guides", "*.html"))):
        slug = os.path.basename(gp)[:-5]
        if slug == "index":            # the hub itself (static-content/guides/index.html)
            continue
        try:
            with open(gp, encoding="utf-8") as f:
                head = f.read(4000)
        except OSError:
            continue
        t = re.search(r"<title>(.*?)</title>", head, re.S)
        d = re.search(r'<meta name="description" content="(.*?)"', head, re.S)
        title = html.unescape(t.group(1).split("|")[0].strip()) if t else slug
        guides.append((slug, title, html.unescape(d.group(1).strip()) if d else ""))
    guide_rows = "".join(
        f"<li><a href='{SITE}/guides/{html.escape(slug)}'>{html.escape(title)}</a>"
        + (f"<div class='muted'>{html.escape(desc)}</div>" if desc else "") + "</li>"
        for slug, title, desc in guides)
    write(out_new, "guides.html", page(
        "/guides", "Trading Card Price Guides: How Card Prices Work",
        "Plain-English guides to trading card prices: reading a price chart, what grading does "
        "to value, where card prices come from, and the vocabulary of the market.",
        f"<h1>Guides</h1>"
        f"<p>Short, plain-English explainers on how the card market works and how to read the "
        f"numbers on this site.</p><ul>{guide_rows}</ul>" if guides else
        f"<h1>Guides</h1><p>Guides are on the way.</p>"))

    write(out_new, "about.html", page("/about", "How Our Trading Card Price Predictions Work", "Where CardStock's prices come from, what the forecasting model weighs, how every prediction is checked against the real price, and what the ranges mean.", PROSE["about"]))
    write(out_new, "privacy.html", page("/privacy", "Privacy Policy", "How CardStock handles your data, cookies, and advertising.", PROSE["privacy"]))
    write(out_new, "terms.html", page("/terms", "Terms of Service", "The terms for using CardStock.", PROSE["terms"]))
    write(out_new, "contact.html", page("/contact", "Contact", "Get in touch with CardStock.", PROSE["contact"]))

    old = out_final + "-old"
    if os.path.exists(old):
        shutil.rmtree(old)
    if os.path.exists(out_final):
        os.rename(out_final, old)
    os.rename(out_new, out_final)
    if os.path.exists(old):
        shutil.rmtree(old)
    print(f"prerendered {n_cards:,} card pages + home/about/privacy/terms/contact "
          f"in {time.time() - t0:.0f}s -> {out_final}")


# ---- prose (mirrors the SPA pages; update together when those change) ------
PROSE["about"] = """
<h1>How the forecasts work</h1>
<p class="muted">Updated October 2026 · model version forecast-deep-v4.5 · retrained on every data refresh</p>
<p>CardStock treats trading cards like a market you can actually study. Every card gets a price
forecast for 1 month, 6 months, and 1 year ahead, for the raw card and each graded tier, next to
real graded price history. Weekly market reports round up the biggest movers and a public
scorecard of how the model's own predictions have performed. None of it is financial advice.</p>
<h2>Where the numbers come from</h2>
<p>What each card <em>is</em> comes from TCGplayer's catalog. What each card <em>costs</em> comes
from two places: raw prices are TCGplayer's sales-backed market price, collected on every refresh;
graded prices come from PriceCharting's per-grade sales history. Prices also police each other:
a market price is only trusted while real sales stand behind it — a frozen price that disagrees
with fresh sales elsewhere gets flagged, reviewed, and switched to the sales-backed source. When
neither source has defensible data, the card shows no price at all.</p>
<h2>What the model weighs</h2>
<p>Price momentum and volatility, the card's set and its price relative to set-mates, game-wide
and hobby-wide trends, the card's name and text, its printed characteristics and artwork, how
many copies sell each week and how many are listed for sale, and the model's own trailing
forecast errors per card and per set. Under the hood: gradient-boosted decision trees
per game, tier, and timeframe, trained on historical outcomes with held-out validation.</p>
<h2>How we keep it honest</h2>
<p>Every published forecast is saved, and once its date arrives it is checked against what the
price actually did. Misses stay on display on each card's chart. The weekly report publishes
how far off we were, which way we lean, and how often prices landed inside our ranges, whether
flattering or not.</p>
<h2>What the low-to-high range means</h2>
<p>Every forecast carries a price and a range around it. The range is built so the real price
lands inside it four times out of five. The fifth time it lands outside, and that is the deal
we are offering rather than a mistake we are hiding. So 80% is a mark we aim for, not a score
we try to beat. A range that catches 95% of prices is too wide to tell you anything: say a card
will land between $5 and $500 and you are never wrong and never useful. A range that catches
60% is too narrow, and it looks confident while overselling what we know. Each range is
stretched against our own past misses, card by card, until it holds that four-in-five share in
practice. How close the single price in the middle usually lands is a separate number, the
typical miss, and both are on the <a href="https://cardstock.guide/about">track record
page</a>.</p>
<p>New cards carry no regular forecast until they have at least two months of clean price
history. Cards with no price at all yet — an upcoming set on pre-order, or one released days
ago — instead get a clearly labeled predicted launch price, built only from what the card is:
how its rarity has priced in the game's recent sets, what earlier cards of the same character
fetched at launch, the set's structure, its printed stats, and its artwork. The method is tested
on each game's most recent sets as if they were unreleased, the typical miss from that test
(often 50–100% — these are ballpark, ranking-grade calls) is printed beside every estimate, and
each estimate is archived and checked against the card's first two months of real trading. That
checked record is published in the weekly report and feeds back into the next night's estimates.
A card still unpriced two months after its release comes off the site (no estimate stays up
longer than three months) — unless the rest of its set is actively trading: one unsold chase
card in an otherwise priced set keeps its estimate until its first sale posts. The cutoffs
exist to clear products that never actually released.</p>
"""
PROSE["privacy"] = """
<h1>Privacy Policy</h1>
<p class="muted">Last updated: July 14, 2026</p>
<h2>What we collect</h2>
<p>If you create an account, we store your email address and the cards you track (portfolio and
watchlist entries, including quantities, grades, and any purchase prices or notes you enter).
That's it. We don't collect names, addresses, or payment details.</p>
<h2>How it's used</h2>
<p>Your tracked cards exist solely to power your portfolio and watchlist. We don't sell or share
your personal data with third parties.</p>
<h2>Server logs and analytics</h2>
<p>Our server keeps a standard access log of the requests it receives: the time, the page
or data requested, the referring site, your browser's user agent and its IP address. We use
it to count visitors, see which cards and pages people read, and spot abuse. Logs roll over
automatically and are kept for about 90 days, and we do not use them to build a profile of
you or share them with anyone.</p>

<p>To count which pages are read we also send our own server a short ping on each page you
open, carrying the page's address and nothing else. It sets no cookie, stores no identifier,
and goes nowhere but our own server.</p>

<h2>Cookies</h2>
<p>We use a session cookie to keep you signed in. If advertising is enabled, Google AdSense and
its partners may set cookies to serve ads, including personalized ads. Third-party vendors,
including Google, use cookies to serve ads based on your prior visits to this and other websites.
You can opt out of personalized advertising at
<a href="https://www.google.com/settings/ads" rel="noreferrer">Google Ads Settings</a>.</p>
<h2>Price data</h2>
<p>Card prices and market data shown on this site are aggregated from public sources and are
informational only. Nothing here is financial advice.</p>
<h2>Contact</h2>
<p>Questions about this policy? Use our <a href="https://cardstock.guide/contact">contact
page</a> or email <a href="mailto:hello@cardstock.guide">hello@cardstock.guide</a>.</p>
"""
PROSE["terms"] = """
<h1>Terms of Service</h1>
<p class="muted">Last updated: July 15, 2026</p>
<p>By using CardStock (the "Service," at cardstock.guide) you agree to these terms. If you don't
agree, please don't use the Service.</p>
<h2>What CardStock is</h2>
<p>CardStock is an informational tool for tracking trading-card prices and viewing
machine-generated price forecasts, provided for research and entertainment.</p>
<h2>Not financial advice</h2>
<p>Nothing on CardStock is financial, investment, or trading advice. Price forecasts are model
estimates that are frequently wrong, and past performance does not predict future results. Any
decision to buy, sell, or hold a card is yours alone. Do your own research.</p>
<h2>Accounts</h2>
<p>You're responsible for activity under your account and for keeping your login secure. Provide
a valid email. We may suspend or remove accounts that abuse the Service or violate these terms.</p>
<h2>Your content</h2>
<p>You keep ownership of comments and other content you post, and grant us a non-exclusive
license to display it on the Service. Don't post content that is illegal, hateful, harassing,
deceptive, infringing, spam, or otherwise objectionable. We may remove content or hide it via
automated moderation at our discretion.</p>
<h2>Acceptable use</h2>
<p>Don't scrape, bulk-download, overload, reverse-engineer, or attempt to disrupt the Service,
and don't use it to break the law or infringe others' rights.</p>
<h2>Data and accuracy</h2>
<p>Prices, histories, and forecasts are aggregated from third-party and public sources and are
provided "as is." They may be delayed, incomplete, or inaccurate. Card names, images, and
trademarks belong to their respective owners; CardStock is not affiliated with or endorsed by
any card publisher.</p>
<h2>Intellectual property</h2>
<p>The site design, original text, and the forecasting models are ours. You may use the Service
for personal, non-commercial purposes.</p>
<h2>Disclaimers</h2>
<p>The Service is provided "as is" and "as available," without warranties of any kind, express
or implied, including merchantability, fitness for a particular purpose, and non-infringement.</p>
<h2>Limitation of liability</h2>
<p>To the maximum extent permitted by law, CardStock and its operators are not liable for any
indirect, incidental, or consequential damages, or for any losses arising from your use of the
Service or reliance on its data or forecasts.</p>
<h2>Changes</h2>
<p>We may update these terms; continued use after changes means you accept them. Material
changes are reflected in the "last updated" date above.</p>
<h2>Contact</h2>
<p>Questions about these terms? Reach us via the
<a href="https://cardstock.guide/contact">contact page</a>.</p>
"""
PROSE["contact"] = """
<h1>Contact</h1>
<p>Questions, feedback, a data correction, or a bug? The
<a href="https://cardstock.guide/contact">live contact page</a> has a message form that goes
straight to the team, or email
<a href="mailto:hello@cardstock.guide">hello@cardstock.guide</a>. Add your email if you'd like
a reply.</p>
"""

if __name__ == "__main__":
    main()
