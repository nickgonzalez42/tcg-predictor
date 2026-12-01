#!/usr/bin/env python3
"""
Fill every report's `hero` column with its interactive picture
(2026-10-30). New reports get one when they are written (market_report.py);
this gives the archive the same one without regenerating a word of it.

The hero lived at the head of body_html for a few hours; it is a column of
its own now, so the reports index can show it on each card without
fetching bodies. This also strips that leading copy out of any body that
still carries it. Nothing a report actually says is touched, and re-running
is safe: the hero is rebuilt from the report's own stored `thumb` facts.

    backfill_report_heroes.py            # dry run
    backfill_report_heroes.py --apply

2026-12-01: the articles' heroes are redrawn here too (their stored `thumb`
carries the same facts plus the headline, chip label and index line), so a
change to the picture itself, like the headline lines now carrying their
measured width, reaches every stored page without rewriting any of them.
`--only reports` or `--only articles` limits the run.
"""

import argparse
import datetime
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA_DIR as BASE
from report_thumbnail import render_svg, stat_faults

from _paths import PRED_DB
LEADING_HERO = re.compile(r'^\s*<svg class="report-hero-svg".*?</svg>', re.S)


def long_date(iso):
    try:
        return datetime.date.fromisoformat(iso[:10]).strftime("%B %-d, %Y")
    except ValueError:
        return iso


def redraw(title, published_at, thumb):
    """A hero from a row's stored facts: exactly what was drawn when the
    report (market_report.py) or the article (game_articles.hero_and_thumb)
    was written."""
    t = json.loads(thumb)
    for fault in stat_faults(t.get("stats")):
        print(f"  !! {title[:50]!r}: {fault}")
    return t, render_svg(t.get("kind", "market"), t.get("headline") or title, long_date(published_at),
                         stats=[tuple(x) for x in t.get("stats", [])],
                         cards=[tuple(x) for x in t.get("cards", [])],
                         spark=[tuple(x) for x in t.get("spark", [])],
                         label=t.get("label"),
                         spark_line=tuple(t["spark_line"]) if t.get("spark_line") else None)


def main():
    ap = argparse.ArgumentParser(description="Backfill report and article hero graphics")
    ap.add_argument("--db", default=PRED_DB)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--only", choices=["reports", "articles"], help="one table (default: both)")
    args = ap.parse_args()

    conn = sqlite3.connect(args.db, timeout=60)
    for col in ("thumb", "hero"):
        try:
            conn.execute(f"ALTER TABLE reports ADD COLUMN {col} TEXT")
            print(f"added the {col} column")
        except sqlite3.OperationalError:
            pass
    updates = []
    if args.only != "articles":
        rows = conn.execute("SELECT slug, title, published_at, body_html, thumb FROM reports "
                            "ORDER BY published_at DESC").fetchall()
        for slug, title, published_at, body, thumb in rows:
            if not thumb:
                print(f"  {slug:36s} no facts to draw from, skipped")
                continue
            t, svg = redraw(title, published_at, thumb)
            stripped = LEADING_HERO.sub("", body or "", count=1)
            moved = len(stripped) != len(body or "")
            updates.append((svg, stripped, slug))
            print(f"  {slug:36s} hero set ({len(t.get('cards', []))} cards, "
                  f"{len(t.get('spark', []))} bars)"
                  + ("; removed the copy from the body" if moved else ""))
    print(f"\n{len(updates)} report(s) to update")
    art = []
    if args.only != "reports":
        try:
            rows = conn.execute("SELECT slug, title, published_at, thumb FROM articles "
                                "ORDER BY published_at DESC").fetchall()
        except sqlite3.OperationalError:
            rows = []          # no articles table yet
        for slug, title, published_at, thumb in rows:
            if not thumb:
                print(f"  {slug:44s} no facts to draw from, skipped")
                continue
            _t, svg = redraw(title, published_at, thumb)
            art.append((svg, slug))
        print(f"{len(art)} article(s) to update")
    if not args.apply:
        print("dry run: pass --apply to write")
        return
    conn.executemany("UPDATE reports SET hero = ?, body_html = ? WHERE slug = ?", updates)
    conn.executemany("UPDATE articles SET hero = ? WHERE slug = ?", art)
    conn.commit()
    conn.close()
    print(f"wrote {len(updates)} report(s) and {len(art)} article(s) -> {os.path.normpath(args.db)}")


if __name__ == "__main__":
    main()
