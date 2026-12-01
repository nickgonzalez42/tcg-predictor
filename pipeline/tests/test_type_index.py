"""The card-type articles' price index (2026-12-01).

The comparison line of one article read +0.0% over three months, six months,
a year and since the start, and a title leaned on it ("...While Pricier Cards
Stayed Flat"). Two faults: a median step that lands on the many cards whose
price did not change that month, and a comparison group picked by today's
price."""
import os
import random
import statistics
import sys
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import game_articles as ga
import type_articles as ta

GRID = ["2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01"]


def path(*prices):
    return list(zip(GRID, prices))


class Step(unittest.TestCase):
    def test_unchanged_prices_do_not_hide_the_movers(self):
        # six cards never move, four fall 10% a month: the group fell, and
        # the median step said exactly 0.0 every month
        paths = {i: path(50, 50, 50, 50) for i in range(6)}
        paths.update({10 + i: path(100, 90, 81, 72.9) for i in range(4)})
        index = ta.chained_index(paths, GRID)
        self.assertEqual(index[0], 0.0)
        self.assertLess(index[-1], -5)
        # four of ten cards down 27.1%, six flat: 0.729 ** 0.4
        self.assertAlmostEqual(index[-1], (0.729 ** 0.4 - 1) * 100, places=6)

    def test_chaining_adds_up_over_a_fixed_basket(self):
        # the property the median did not have: month steps multiplied
        # together equal the same average taken over the whole span
        rnd = random.Random(7)
        paths = {}
        for i in range(40):
            p, row = rnd.uniform(5, 500), []
            for _ in GRID:
                row.append(p)
                p *= rnd.choice([1.0, 1.0, rnd.uniform(0.6, 1.6)])
            paths[i] = path(*row)
        whole = statistics.geometric_mean(s[-1][1] / s[0][1] for s in paths.values())
        self.assertAlmostEqual(ta.chained_index(paths, GRID)[-1], (whole - 1) * 100, places=6)

    def test_a_card_joins_without_moving_the_index(self):
        paths = {i: path(10, 10, 10, 10) for i in range(5)}
        paths[9] = [(GRID[2], 500.0), (GRID[3], 500.0)]      # first priced in March
        self.assertEqual(ta.chained_index(paths, GRID), [0.0, 0.0, 0.0, 0.0])

    def test_a_step_beyond_the_cap_is_left_out(self):
        paths = {i: path(10, 10, 10, 10) for i in range(5)}
        paths[9] = path(10, 10, 45, 45)                       # a price source changing hands
        self.assertEqual(ta.chained_index(paths, GRID)[-1], 0.0)

    def test_thin_months_hold_the_level(self):
        paths = {i: path(10, 11, 12.1, 13.31) for i in range(ta.STEP_MIN_CARDS - 1)}
        self.assertEqual(ta.chained_index(paths, GRID), [None] * 4)


class Comparison(unittest.TestCase):
    def test_membership_is_the_price_at_the_time(self):
        # ten cards at $40 that fell to $10 are under a $20 floor today; ten
        # at $10 that climbed to $40 are over it. Picked by today's price the
        # "$20 and up" group only ever rose.
        fell = {i: path(40, 30, 22, 10) for i in range(10)}
        rose = {100 + i: path(10, 14, 25, 40) for i in range(10)}
        at = ta.monthly_prices({**fell, **rose}, GRID)
        counts = []
        index = ta.chain(at, GRID, floor=20, counts=counts)
        # Jan->Feb and Feb->Mar: only the falling ten were $20+ going in.
        self.assertEqual(counts[1:3], [10, 10])
        self.assertAlmostEqual(index[2], (22 / 40 - 1) * 100, places=6)
        # Mar->Apr: both tens were $20+ in March
        self.assertEqual(counts[3], 20)
        self.assertLess(index[-1], 0)

    def test_no_floor_counts_every_card(self):
        at = ta.monthly_prices({i: path(1, 1, 1, 1) for i in range(6)}, GRID)
        counts = []
        ta.chain(at, GRID, counts=counts)
        self.assertEqual(counts, [0, 6, 6, 6])


class Sampling(unittest.TestCase):
    def test_same_readings_as_price_on(self):
        rnd = random.Random(3)
        d0 = date(2024, 1, 1)
        grid = ta.month_grid("2024-01-01", date(2026, 3, 17))
        for _ in range(60):
            days = sorted(rnd.sample(range(0, 800), rnd.randint(1, 60)))
            series = [((d0 + timedelta(days=k)).isoformat(), rnd.uniform(1, 900)) for k in days]
            got = ta.monthly_prices({1: series}, grid)[1]
            want = [ga.price_on(series, d, ta.MONTH_TOL) for d in grid]
            self.assertEqual(got, want)


class Title(unittest.TestCase):
    def test_the_comparison_group_is_named_as_the_table_names_it(self):
        self.assertEqual(
            ta.name_comparison("Digimon's Rare Pull Cards Fell 12.3 Percent While Pricier Cards Stayed Flat", 20),
            "Digimon's Rare Pull Cards Fell 12.3 Percent While Other $20+ Cards Stayed Flat")
        self.assertEqual(
            ta.name_comparison("Gundam's SP Cards Are Down 45.6 Percent, Worse Than Its Expensive Cards", 200),
            "Gundam's SP Cards Are Down 45.6 Percent, Worse Than Its Other $200+ Cards")
        plain = "One Piece Manga Cards Are Up 65.9 Percent over the Past Year"
        self.assertEqual(ta.name_comparison(plain, 200), plain)

    def test_opposite_signs_ask_for_the_note(self):
        self.assertTrue(ta.yr_sign({"past_year_pct": -4.6}, 28.5))
        self.assertFalse(ta.yr_sign({"past_year_pct": -4.6}, -2.0))
        self.assertFalse(ta.yr_sign({"past_year_pct": None}, 28.5))
        self.assertFalse(ta.yr_sign(None, 28.5))


class Selling(unittest.TestCase):
    """How often a group sells: the weeks counted end where the fetches make them final."""

    def db(self, fetched):
        import sqlite3
        pc = sqlite3.connect(":memory:")
        pc.execute("CREATE TABLE tcg_sales_scan (game, product_id, fetched_at)")
        pc.execute("CREATE TABLE tcg_sales_history (game, product_id, variant, condition, bucket_date, quantity_sold)")
        pids = list(range(1, 11))
        pc.executemany("INSERT INTO tcg_sales_scan VALUES ('g', ?, ?)", [(p, fetched) for p in pids])
        rows = []
        for p in pids[:8]:                       # eight cards sell every week; 9 and 10 never
            for wk in ("2026-11-09", "2026-11-16", "2026-11-23"):
                rows.append(("g", p, "Normal", "Near Mint", wk, 2))
        pc.executemany("INSERT INTO tcg_sales_history VALUES (?,?,?,?,?,?)", rows)
        return pc, {p: {"price": 100.0 - p, "name": f"Card {p}"} for p in pids}

    def test_fetched_this_week(self):
        pc, members = self.db("2026-11-30T03:00:00+00:00")           # Monday, the article's own day
        rec = ta.selling_record(pc, "g", members, date(2026, 11, 30))
        self.assertEqual(rec["weeks"][-1], "2026-11-23")              # the week that ended Sunday
        self.assertEqual(rec["per_week"][-1], 16)

    def test_a_monday_article_fetched_on_sunday_steps_back_a_week(self):
        pc, members = self.db("2026-11-29T08:48:00+00:00")           # Sunday: last week still running
        rec = ta.selling_record(pc, "g", members, date(2026, 11, 30))
        self.assertIsNotNone(rec)
        self.assertEqual(rec["weeks"][-1], "2026-11-16")              # the last week the fetch saw whole
        self.assertEqual(rec["per_week"][-1], 16)
        self.assertEqual(len(rec["weeks"]), ta.SELL_WEEKS)
        self.assertEqual(sorted(rec["quiet"]), [9, 10])               # never sold: asking prices

    def test_older_fetches_still_give_nothing(self):
        pc, members = self.db("2026-11-20T08:48:00+00:00")
        self.assertIsNone(ta.selling_record(pc, "g", members, date(2026, 11, 30)))


if __name__ == "__main__":
    unittest.main()
