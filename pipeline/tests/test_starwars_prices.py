#!/usr/bin/env python3
"""
The Star Wars console read on a bad connection (2026-12-04). Until then one
dropped connection ended the step, and on the night of 2026-12-03 two timeouts
in a row closed the whole refresh as failed. Now: a page that still fails
after the retries marks its console UNREAD (never a list cut short), an UNREAD
console keeps its last good read, three in a row stop the asking, and a night
with nothing read leaves the file alone. No network, no real database: every
path is in a temp folder and fetch is a stand-in.

Run (from the repo root):
      ../one-piece/.venv/bin/python pipeline/tests/test_starwars_prices.py
"""
import contextlib
import csv
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest

# Before any pipeline import: _paths reads TCG_DATA_DIR.
TMP = tempfile.mkdtemp(prefix="starwars-test-")
os.environ["TCG_DATA_DIR"] = TMP
os.makedirs(os.path.join(TMP, "ml_data"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scrape_starwars_prices as sw    # noqa: E402

SET_A, SET_B = "Spark of Rebellion", "Twin Suns"
SLUG_A = "star-wars-unlimited-spark-of-rebellion"
SLUG_B = "star-wars-unlimited-twin-suns"


def row(pc_id, name, price):
    return (f'<tr id="product-{pc_id}"><td class="title"><a href="#">{name}</a></td>'
            f'<td class="price numeric used_price"><span class="js-price">${price}</span></td></tr>')


def page(rows):
    return "<table>" + "".join(rows) + "</table>"


class Site:
    """Stands in for fetch: answers from a {url-tail: (status, html)} table,
    404 for everything else, and counts the calls."""
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, url):
        tail = url.split("/console/")[1]
        self.calls.append(tail)
        return self.pages.get(tail, (404, ""))


class Base(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, sw, "fetch", sw.fetch)
        self.addCleanup(setattr, sw, "CANDIDATES", sw.CANDIDATES)
        self.addCleanup(setattr, sys, "argv", sys.argv)
        sys.argv = ["scrape_starwars_prices.py"]
        for p in (sw.OUT_CSV, sw.OUT_CSV + ".prev", sw.CACHE_JSON, sw.REVIEW_CSV, sw.CARD_DB):
            if os.path.exists(p):
                os.remove(p)
        con = sqlite3.connect(sw.CARD_DB)
        con.execute("CREATE TABLE cards (product_id INTEGER, name TEXT, card_number TEXT, set_name TEXT)")
        con.executemany("INSERT INTO cards VALUES (?,?,?,?)", [
            (1, "Luke Skywalker", "005/252", SET_A),
            (2, "Darth Vader", "010/252", SET_A),
            (3, "Boba Fett", "007/260", SET_B),
        ])
        con.commit()
        con.close()
        sw.CANDIDATES = {SLUG_A: [SET_A], SLUG_B: [SET_B]}

    def run_main(self, pages):
        site = Site(pages)
        sw.fetch = site
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            sw.main()
        return site, out.getvalue() + err.getvalue()

    def many_consoles(self, n):
        """n made-up consoles for one set. The catalog keeps only that set's
        cards, or main() would add a console of its own for the other set."""
        con = sqlite3.connect(sw.CARD_DB)
        con.execute("DELETE FROM cards WHERE set_name != ?", (SET_A,))
        con.commit()
        con.close()
        slugs = [f"star-wars-unlimited-set-{i}" for i in range(n)]
        sw.CANDIDATES = {s: [SET_A] for s in slugs}
        return slugs

    def csv_rows(self):
        with open(sw.OUT_CSV, newline="") as f:
            return {r["tcg-id"]: r["loose-price"] for r in csv.DictReader(f)}

    GOOD = {SLUG_A: (200, page([row(11, "Luke Skywalker #5", "4.00"), row(12, "Darth Vader #10", "9.00")])),
            SLUG_B: (200, page([row(13, "Boba Fett #7", "2.50")]))}


class CrawlConsole(Base):
    def test_a_missing_console_is_none(self):
        sw.fetch = Site({})
        self.assertIsNone(sw.crawl_console(SLUG_A))

    def test_a_failed_first_page_is_unread(self):
        for status in (0, 403, 500):
            sw.fetch = Site({SLUG_A: (status, "")})
            self.assertIs(sw.crawl_console(SLUG_A), sw.UNREAD, status)

    def test_a_failed_later_page_is_unread_not_a_short_list(self):
        full = page([row(100 + i, f"Card #{i + 1}", "1.00") for i in range(150)])
        sw.fetch = Site({SLUG_A: (200, full), SLUG_A + "?cursor=150": (0, "")})
        self.assertIs(sw.crawl_console(SLUG_A), sw.UNREAD)

    def test_a_404_past_the_first_page_ends_the_console(self):
        full = page([row(100 + i, f"Card #{i + 1}", "1.00") for i in range(150)])
        sw.fetch = Site({SLUG_A: (200, full)})
        self.assertEqual(len(sw.crawl_console(SLUG_A)), 150)


class BadConnection(Base):
    def test_a_good_night_writes_every_console(self):
        _site, text = self.run_main(self.GOOD)
        self.assertEqual(self.csv_rows(), {"1": "$4.00", "2": "$9.00", "3": "$2.50"})
        self.assertNotIn("could not be read", text)
        with open(sw.CACHE_JSON) as f:
            self.assertEqual(sorted(json.load(f)), [SLUG_A, SLUG_B])

    def test_an_unread_console_keeps_its_last_good_read(self):
        self.run_main(self.GOOD)
        tonight = {SLUG_A: (200, page([row(11, "Luke Skywalker #5", "5.00"), row(12, "Darth Vader #10", "9.00")])),
                   SLUG_B: (0, "")}
        _site, text = self.run_main(tonight)
        self.assertEqual(self.csv_rows(), {"1": "$5.00", "2": "$9.00", "3": "$2.50"})
        self.assertIn("1 console page(s) could not be read tonight", text)
        self.assertIn(SLUG_B, text)
        with open(sw.CACHE_JSON) as f:          # the snapshot stays whole for tomorrow
            self.assertEqual(sorted(json.load(f)), [SLUG_A, SLUG_B])

    def test_a_dead_connection_leaves_the_file_alone(self):
        self.run_main(self.GOOD)
        before = open(sw.OUT_CSV).read()
        stamp = os.path.getmtime(sw.OUT_CSV)
        _site, text = self.run_main({SLUG_A: (0, ""), SLUG_B: (0, "")})
        self.assertIn("no console page could be read tonight", text)
        self.assertEqual(open(sw.OUT_CSV).read(), before)
        self.assertEqual(os.path.getmtime(sw.OUT_CSV), stamp)
        with open(sw.CACHE_JSON) as f:
            self.assertEqual(sorted(json.load(f)), [SLUG_A, SLUG_B])

    def test_a_first_run_on_a_dead_connection_writes_nothing(self):
        _site, text = self.run_main({SLUG_A: (0, ""), SLUG_B: (0, "")})
        self.assertIn("no console page could be read tonight", text)
        self.assertFalse(os.path.exists(sw.OUT_CSV))
        self.assertFalse(os.path.exists(sw.CACHE_JSON))

    def test_three_unread_in_a_row_stop_the_asking(self):
        slugs = self.many_consoles(8)
        site, _text = self.run_main({s: (0, "") for s in slugs})
        self.assertEqual(site.calls, slugs[:sw.GIVE_UP_AFTER])

    def test_a_read_between_failures_resets_the_count(self):
        slugs = self.many_consoles(6)
        pages = {s: (0, "") for s in slugs}
        pages[slugs[2]] = (200, page([row(11, "Luke Skywalker #5", "4.00")]))
        site, _text = self.run_main(pages)
        self.assertEqual(site.calls, slugs)      # 2 unread, 1 read, 3 unread: never 3 in a row before the end

    def test_a_missing_console_does_not_count_as_unread(self):
        slugs = self.many_consoles(6)
        site, text = self.run_main({slugs[5]: (200, page([row(11, "Luke Skywalker #5", "4.00")]))})
        self.assertEqual(site.calls, slugs)
        self.assertEqual(self.csv_rows(), {"1": "$4.00"})
        self.assertNotIn("could not be read", text)


class SharedFetch(unittest.TestCase):
    def test_the_script_uses_the_retrying_fetch(self):
        import scrape_gundam_prices as g
        self.assertIs(sw.fetch, g.fetch)


if __name__ == "__main__":
    unittest.main(verbosity=1)
