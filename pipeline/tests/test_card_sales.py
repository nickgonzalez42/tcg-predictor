"""When a card last sold, and what the crawler's card page says about its
price (2026-12-01). The page said every card "sells for about $X ... going
by TCGplayer sales", one with no Near Mint sale in 23 weeks included."""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import build_card_trends as bt
import prerender_pages as pp


class Table(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pc = os.path.join(self.tmp.name, "pc.db")
        self.out = os.path.join(self.tmp.name, "pred.db")
        con = sqlite3.connect(self.pc)
        con.execute("CREATE TABLE tcg_sales_scan (game, product_id, fetched_at, PRIMARY KEY (game, product_id))")
        con.execute("""CREATE TABLE tcg_sales_history (game, product_id, variant, condition, bucket_date,
                       quantity_sold, transaction_count, low_sale, high_sale, market_price,
                       PRIMARY KEY (game, product_id, variant, condition, bucket_date)) WITHOUT ROWID""")
        scan = [("g", 1, "2026-11-23T08:00:00+00:00"), ("g", 2, "2026-11-23T08:00:00+00:00"),
                ("g", 3, "2026-11-23T08:00:00+00:00"), ("g", 4, None), ("g", 5, "2026-11-20T01:00:00+00:00")]
        con.executemany("INSERT INTO tcg_sales_scan VALUES (?,?,?)", scan)
        rows = [
            # card 1: its base printing is Foil; Normal sold more and later, and is not what the page shows
            ("g", 1, "Foil", "Near Mint", "2026-06-08", 1), ("g", 1, "Foil", "Near Mint", "2026-09-07", 0),
            ("g", 1, "Foil", "Lightly Played", "2026-10-05", 2),
            ("g", 1, "Normal", "Near Mint", "2026-11-16", 9),
            # card 2: no base printing on file -> the printing with the most Near Mint copies
            ("g", 2, "Normal", "Near Mint", "2026-11-09", 5), ("g", 2, "Foil", "Near Mint", "2026-11-16", 1),
            # a bucket dated past today is not a sale yet
            ("g", 2, "Normal", "Near Mint", "2027-01-04", 3),
            # card 3: counted, only other conditions ever sold
            ("g", 3, "Normal", "Damaged", "2026-10-05", 1),
            # card 4: rows but never marked as counted -> no row
            ("g", 4, "Normal", "Near Mint", "2026-11-16", 1),
            # card 5: counted, nothing in the sales table at all
        ]
        con.executemany("INSERT INTO tcg_sales_history (game, product_id, variant, condition, bucket_date, quantity_sold) "
                        "VALUES (?,?,?,?,?,?)", rows)
        con.commit(); con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def table(self):
        con = sqlite3.connect(self.out)
        rows = {r[1]: r[2:] for r in con.execute("SELECT * FROM card_sales")}
        con.close()
        return rows

    def test_one_row_a_counted_card(self):
        n = bt.build_sales(self.pc, self.out, date(2026, 12, 1), printings={("g", 1): "Foil"})
        t = self.table()
        self.assertEqual(n, 4)
        self.assertEqual(t[1], ("Foil", "2026-06-08", "2026-11-23"))
        self.assertEqual(t[2], ("Normal", "2026-11-09", "2026-11-23"))
        self.assertEqual(t[3], ("Normal", None, "2026-11-23"))
        self.assertEqual(t[5], (None, None, "2026-11-20"))
        self.assertNotIn(4, t)

    def test_a_rebuild_replaces_the_table(self):
        bt.build_sales(self.pc, self.out, date(2026, 12, 1), printings={})
        bt.build_sales(self.pc, self.out, date(2026, 12, 1), printings={("g", 1): "Foil"})
        self.assertEqual(self.table()[1][0], "Foil")

    def test_shown_variant(self):
        self.assertEqual(bt.shown_variant({"Normal": 9, "Foil": 1}, "Foil"), "Foil")
        self.assertEqual(bt.shown_variant({"Normal": 9, "Foil": 1}, "Holofoil"), "Normal")
        self.assertEqual(bt.shown_variant({"Normal": 0, "Foil": 0}, None), "Normal")
        self.assertIsNone(bt.shown_variant({}, "Foil"))


class Line(unittest.TestCase):
    AS_OF = "December 1, 2026"

    def test_quiet_weeks_as_the_app_counts_them(self):
        # last sale the week of Jun 8, counted Monday Nov 23: 23 full weeks with nothing
        self.assertEqual(pp.quiet_weeks(("2026-06-08", "2026-11-23")), 23)
        # sold the week of Nov 2, counted Tue Dec 1: Nov 9, 16 and 23 were quiet
        self.assertEqual(pp.quiet_weeks(("2026-11-02", "2026-12-01")), 3)
        self.assertEqual(pp.quiet_weeks(("2026-11-30", "2026-12-01")), 0)     # this week
        self.assertIsNone(pp.quiet_weeks((None, "2026-12-01")))

    def test_a_card_that_sells_keeps_its_line(self):
        line = pp.price_line("Agumon", 12.5, self.AS_OF, ("2026-11-02", "2026-12-01"))
        self.assertEqual(line, "A Near Mint copy of Agumon sells for about $12.50 as of December 1, 2026, "
                               "going by TCGplayer sales.")

    def test_a_quiet_card_says_so(self):
        line = pp.price_line("Philosopher's Stone (Foil)", 3898.96, self.AS_OF, ("2026-06-08", "2026-11-23"))
        self.assertNotIn("sells for", line)
        self.assertIn("is $3,898.96 as of December 1, 2026.", line)
        self.assertIn("No Near Mint copies sold on TCGplayer in the 23 weeks before we last counted (Nov 23, 2026)", line)
        self.assertIn("the last sale was the week of Jun 8, 2026", line)
        self.assertIn("may reflect asking prices rather than recent sales", line)

    def test_no_sale_on_record(self):
        line = pp.price_line("Charizard", 4988.12, self.AS_OF, (None, "2026-11-27"))
        self.assertNotIn("sells for", line)
        self.assertIn("no Near Mint sale of it on record (sales last counted Nov 27, 2026)", line)

    def test_an_uncounted_card_claims_nothing_about_sales(self):
        for sale in (None, ("garbage", "2026-11-27")):
            line = pp.price_line("New Card", 5.0, self.AS_OF, sale)
            self.assertEqual(line, "TCGplayer's Near Mint market price for New Card is $5.00 as of December 1, 2026.")

    def test_the_block_uses_it(self):
        block = pp.worth_block("Agumon", 12.5, {}, [], self.AS_OF, ("2026-06-08", "2026-11-23"))
        self.assertIn("<h2>What is Agumon worth?</h2>", block)
        self.assertNotIn("sells for", block)


if __name__ == "__main__":
    unittest.main()
