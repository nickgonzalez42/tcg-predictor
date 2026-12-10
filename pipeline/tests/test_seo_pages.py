"""What a search engine reads off the generated pages (2026-11-24)."""
import contextlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import prerender_pages as pp
import report_pages as rp
import set_pages as sp

LAW = (415805, "Trafalgar Law", "ST-02: Starter Deck 2", "Super Rare", "ST02-009", None, 16.68)


def blocks(page_html):
    return [json.loads(m) for m in re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', page_html, re.S)]


class CardPage(unittest.TestCase):
    def test_title_names_the_number_and_the_set(self):
        self.assertEqual(pp.card_title("Trafalgar Law", "ST02-009", "ST-02: Starter Deck 2"),
                         "Trafalgar Law ST02-009 Price & Forecast - ST-02: Starter Deck 2")
        # no number (Sorcery), and a name that already carries it
        self.assertEqual(pp.card_title("Miracle Workers", None, "Beta"),
                         "Miracle Workers Price & Forecast - Beta")
        self.assertEqual(pp.card_title("Resource (RP-030)", "RP-030", "Promo"),
                         "Resource (RP-030) Price & Forecast - Promo")

    def test_worth_answer_uses_the_page_numbers(self):
        text = pp.worth_block("Trafalgar Law", 16.68, {"psa10": 120.0},
                              [("1m", 17.21, 14.0, 19.0), ("12m", 16.94, 14.0, 29.0)],
                              "November 24, 2026", sale=("2026-11-16", "2026-11-23"))
        self.assertIn("What is Trafalgar Law worth?", text)
        self.assertIn("sells for about $16.68 as of November 24, 2026", text)
        self.assertIn("A PSA 10 goes for about $120.00.", text)
        self.assertIn("$17.21 a month from now (+3.2%)", text)
        self.assertIn("$16.94 in a year (+1.6%)", text)
        self.assertEqual(pp.worth_block("X", None, None, [], "today"), "")

    def test_product_block_spans_the_prices_shown(self):
        ld = pp.card_ld("onepiece", "One Piece", LAW, {"grade9": 40.0, "psa10": 120.0}, "d")
        self.assertEqual(ld["@type"], "Product")
        self.assertEqual(ld["name"], "Trafalgar Law (ST02-009)")
        self.assertEqual(ld["offers"], {"@type": "AggregateOffer", "priceCurrency": "USD",
                                        "lowPrice": "16.68", "highPrice": "120.00"})

    def test_page_carries_valid_blocks_and_one_site_name(self):
        out = pp.page("/x", 'A </script> "card"', "d", "<p>b</p>",
                      ld=[{"@type": "Thing", "name": "</script><b>"}])
        self.assertEqual(blocks(out)[0]["name"], "</script><b>")
        self.assertEqual(out.count("| CardStock</title>"), 1)
        home = pp.page("/", "CardStock: prices", "d", "b", bare_title=True)
        self.assertIn("<title>CardStock: prices</title>", home)
        self.assertIn('property="og:image"', home)          # every page has a share picture

    def test_set_slug_matches_the_set_page_generator(self):
        for name in ("ST-02: Starter Deck 2 (Super Pre-Release)", "Royal Blood", "Évolutions"):
            self.assertEqual(pp.slugify(name), sp.slugify(name))


class Beside(unittest.TestCase):
    """A table read in card-id order beside the cards (2026-12-10)."""

    def test_each_card_gets_its_own_rows(self):
        b = pp.Beside(iter([(1, "a"), (1, "b"), (3, "c"), (7, "d")]))
        self.assertEqual(b.of(1), [("a",), ("b",)])
        self.assertEqual(b.of(2), [])
        self.assertEqual(b.of(3), [("c",)])
        self.assertEqual(b.of(5), [])
        self.assertEqual(b.of(7), [("d",)])
        self.assertEqual(b.of(9), [])

    def test_rows_of_cards_never_asked_about_are_passed_over(self):
        b = pp.Beside(iter([(1, "a"), (2, "b"), (3, "c")]))
        self.assertEqual(b.of(3), [("c",)])

    def test_no_rows_at_all(self):
        b = pp.Beside(iter(()))
        self.assertEqual((b.of(1), b.of(2)), ([], []))

    def test_asking_out_of_order_is_an_error_not_a_missing_forecast(self):
        b = pp.Beside(iter([(1, "a"), (2, "b")]))
        b.of(2)
        self.assertRaises(ValueError, b.of, 1)
        self.assertRaises(ValueError, b.of, 2)


class WholeRun(unittest.TestCase):
    """main() over a small root: every card page carries its own card's
    ladder, forecasts, reason and last sale, and nobody else's."""

    CARDS = ("CREATE TABLE cards (product_id INTEGER PRIMARY KEY, name, set_name, rarity, "
             "card_number, description, near_mint_price, image_path)")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "data", "cards"))
        pc = sqlite3.connect(os.path.join(self.root, "data", "cards", "pricecharting.db"))
        pc.execute("CREATE TABLE pricecharting (game, product_id, ungraded, grade7, grade8, "
                   "grade9, grade95, psa10, PRIMARY KEY (game, product_id))")
        pc.executemany("INSERT INTO pricecharting VALUES (?,?,?,?,?,?,?,?)", [
            ("magic", 10, 9.0, None, None, 30.0, None, 50.0),
            ("magic", 15, 1.0, None, None, None, None, 999.0),     # not in the catalog
            ("yugioh", 30, 2.0, None, None, None, None, 77.0)])
        pc.commit(), pc.close()
        for game, rows in (("magic", [(10, "Sol Ring", "Alpha", "Rare", "1", "Tap for two.", 10.0, "i"),
                                      (20, "Plains", "Alpha", "Land", "2", None, 1.0, "i"),
                                      (30, "Forest", "Alpha", "Land", "3", None, 2.0, "i"),
                                      (40, "No Art", "Alpha", "Land", "4", None, 2.0, None)]),
                           ("yugioh", [(10, "Kuriboh", "LOB", "Common", "LOB-1", None, 4.0, "i")])):
            c = sqlite3.connect(os.path.join(self.root, "data", f"{game}_cards.db"))
            c.execute(self.CARDS)
            c.executemany("INSERT INTO cards VALUES (?,?,?,?,?,?,?,?)", rows)
            c.commit(), c.close()

    def tearDown(self):
        self.tmp.cleanup()

    def predictions(self, sales=True):
        p = sqlite3.connect(os.path.join(self.root, "data", "cards", "predictions.db"))
        p.execute("CREATE TABLE forecasts (game, product_id, target, horizon, base_price, "
                  "forecast_price, low, high, reason, printing DEFAULT '', "
                  "PRIMARY KEY (game, product_id, printing, target, horizon))")
        p.executemany("INSERT INTO forecasts VALUES (?,?,?,?,?,?,?,?,?,?)", [
            ("magic", 10, "ungraded", "12m", 10.0, 15.0, 9.0, 20.0, "Sol Ring year", ""),
            ("magic", 10, "ungraded", "1m", 10.0, 12.0, 11.0, 13.0, "Sol Ring month", ""),
            ("magic", 10, "ungraded", "1m", 10.0, 99.0, 98.0, 99.5, "the foil's", "Foil"),
            ("magic", 10, "psa10", "1m", 50.0, 66.0, 60.0, 70.0, "the slab's", ""),
            ("magic", 15, "ungraded", "1m", 1.0, 44.0, 43.0, 45.0, "nobody's", ""),
            ("magic", 30, "ungraded", "1m", 4.0, 5.0, 4.0, 6.0, "Forest month", ""),
            ("yugioh", 10, "ungraded", "1m", 4.0, 3.0, 2.0, 4.0, "Kuriboh month", "")])
        if sales:
            p.execute("CREATE TABLE card_sales (game, product_id, last_sale_week, counted_on, "
                      "PRIMARY KEY (game, product_id)) WITHOUT ROWID")
            p.execute("INSERT INTO card_sales VALUES ('magic', 10, '2026-11-30', '2026-12-08')")
        p.commit(), p.close()

    def run_main(self, *extra):
        saved = sys.argv
        sys.argv = ["prerender_pages.py", "--root", self.root, *extra]
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                pp.main()
        finally:
            sys.argv = saved
        return out.getvalue()

    def card(self, game, pid):
        with open(os.path.join(self.root, "static", "prerender", "catalog", game, f"{pid}.html"),
                  encoding="utf-8") as f:
            return f.read()

    def test_each_page_has_its_own_numbers(self):
        self.predictions()
        self.assertIn("prerendered 4 card pages", self.run_main())
        sol, plains, forest, kuriboh = (self.card("magic", 10), self.card("magic", 20),
                                        self.card("magic", 30), self.card("yugioh", 10))
        self.assertIn("<td>1M forecast</td><td>$12.00</td>", sol)
        self.assertIn("<td>12M forecast</td><td>$15.00</td>", sol)
        self.assertLess(sol.index("1M forecast"), sol.index("12M forecast"))
        self.assertIn("<td>PSA 10</td><td>$50.00</td>", sol)
        self.assertIn("Over the next year:</strong> Sol Ring year", sol)
        self.assertIn("Over the next month:</strong> Sol Ring month", sol)
        self.assertIn("A Near Mint copy of Sol Ring sells for about $10.00", sol)
        self.assertNotIn("$99.00", sol)                    # the foil's call
        self.assertNotIn("$66.00", sol)                    # the slab's call
        # the card between two that have a forecast has none, and no ladder
        self.assertNotIn("Model price forecasts", plains)
        self.assertNotIn("PSA 10", plains)
        self.assertIn("TCGplayer's Near Mint market price for Plains is $1.00", plains)
        # a card after rows that belong to no page: its own call, scaled to today's price
        self.assertIn("<td>1M forecast</td><td>$2.50</td>", forest)
        self.assertIn("Forest month", forest)
        self.assertNotIn("nobody's", sol + plains + forest)
        # the same id in another game keeps to its own game
        self.assertIn("<td>1M forecast</td><td>$3.00</td>", kuriboh)
        self.assertNotIn("Sol Ring", kuriboh)
        self.assertNotIn("PSA 10", kuriboh)                # yugioh 30's ladder is not card 10's
        self.assertFalse(os.path.exists(os.path.join(
            self.root, "static", "prerender", "catalog", "magic", "40.html")))   # no picture, no page
        with open(os.path.join(self.root, "static", "prerender", "index.html"), encoding="utf-8") as f:
            home = f.read()
        self.assertIn("tracks 4 cards", home)
        self.assertLess(home.index("Magic card prices"), home.index("Yu-Gi-Oh! card prices"))

    def test_set_mates_are_dearest_first_and_never_the_card_itself(self):
        self.predictions()
        self.run_main()
        mates = re.findall(r"/catalog/magic/(\d+)'>", self.card("magic", 20))
        self.assertEqual(mates, ["10", "30"])

    def test_a_night_without_the_sales_or_forecast_tables_still_writes_pages(self):
        p = sqlite3.connect(os.path.join(self.root, "data", "cards", "predictions.db"))
        p.close()
        self.assertIn("prerendered 4 card pages", self.run_main())
        sol = self.card("magic", 10)
        self.assertNotIn("Model price forecasts", sol)
        self.assertIn("TCGplayer's Near Mint market price for Sol Ring is $10.00", sol)
        self.assertIn("<td>PSA 10</td><td>$50.00</td>", sol)

    def test_a_test_run_limit_takes_the_same_cards_in_both_passes(self):
        self.predictions()
        self.assertIn("prerendered 2 card pages", self.run_main("--games", "magic", "--limit", "2"))
        self.assertEqual(re.findall(r"/catalog/magic/(\d+)'>", self.card("magic", 20)), ["10"])


class ReportPage(unittest.TestCase):
    def test_report_title_says_what_it_is_and_the_headline_stays(self):
        out = rp.page("weekly-market-report-2026-11-20", "Decliners outnumbered gainers",
                      "2026-11-20", "summary", "<p>body</p>")
        self.assertIn("<title>Trading Card Market Report, Nov 20, 2026: "
                      "Decliners outnumbered gainers | CardStock</title>", out)
        self.assertIn('<meta property="og:title" content="Decliners outnumbered gainers">', out)
        types = [b["@type"] for b in blocks(out)]
        self.assertEqual(types, ["NewsArticle", "BreadcrumbList"])
        self.assertTrue(blocks(out)[0]["image"])

    def test_article_title_is_its_headline(self):
        out = rp.page("set-report-onepiece-2026-11-10", "Heroines Is Up", "2026-11-10",
                      "summary", "<p>body</p>", base="articles", section="Set report")
        self.assertIn("<title>Heroines Is Up | CardStock</title>", out)


if __name__ == "__main__":
    unittest.main()
