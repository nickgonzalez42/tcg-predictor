"""condition_history stored as changes: what goes in dense must come back dense."""
import os
import random
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import condition_store as cs
import migrate_condition_sparse as mig

G = "onepiece"
A, B, C = (1, "Normal", "Near Mint"), (1, "Normal", "Lightly Played"), (2, "Foil", "Near Mint")


def rows(d):
    return [(*k, *v) for k, v in d.items()]


class Store(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        cs.init(self.c)

    def stored(self):
        return self.c.execute("SELECT product_id, printing, condition, date, market, low, low_ship "
                              "FROM condition_history ORDER BY 1,2,3,4").fetchall()

    def test_a_repeat_night_writes_nothing_and_reads_back_whole(self):
        one = {A: (5.0, 4.5, 5.5), B: (4.0, 3.5, 4.4)}
        self.assertEqual(cs.write_night(self.c, G, "2026-11-01", rows(one)), 2)
        self.assertEqual(cs.write_night(self.c, G, "2026-11-02", rows(one)), 0)
        self.assertEqual(cs.night(self.c, G, "2026-11-02"), one)
        self.assertEqual(len(self.stored()), 2)

    def test_a_change_in_any_of_the_three_prices_is_a_row(self):
        cs.write_night(self.c, G, "2026-11-01", rows({A: (5.0, 4.5, 5.5)}))
        self.assertEqual(cs.write_night(self.c, G, "2026-11-02", rows({A: (5.0, 4.5, 5.6)})), 1)
        self.assertEqual(cs.night(self.c, G, "2026-11-01"), {A: (5.0, 4.5, 5.5)})
        self.assertEqual(cs.night(self.c, G, "2026-11-02"), {A: (5.0, 4.5, 5.6)})

    def test_a_sku_that_leaves_and_returns(self):
        cs.write_night(self.c, G, "2026-11-01", rows({A: (5.0, 4.5, 5.5), B: (4.0, 3.5, 4.4)}))
        cs.write_night(self.c, G, "2026-11-02", rows({A: (5.0, 4.5, 5.5)}))
        cs.write_night(self.c, G, "2026-11-03", rows({A: (5.0, 4.5, 5.5), B: (4.0, 3.5, 4.4)}))
        self.assertEqual(cs.night(self.c, G, "2026-11-02"), {A: (5.0, 4.5, 5.5)})
        self.assertEqual(cs.night(self.c, G, "2026-11-03"), {A: (5.0, 4.5, 5.5), B: (4.0, 3.5, 4.4)})
        self.assertEqual(cs.series(self.c, G, *B), [("2026-11-01", 4.0, 3.5, 4.4), ("2026-11-03", 4.0, 3.5, 4.4)])
        self.assertEqual(cs.series(self.c, G, *A), [(d, 5.0, 4.5, 5.5) for d in
                                                    ("2026-11-01", "2026-11-02", "2026-11-03")])

    def test_a_night_never_imported_reads_as_none(self):
        cs.write_night(self.c, G, "2026-11-01", rows({A: (5.0, 4.5, 5.5)}))
        self.assertIsNone(cs.night(self.c, G, "2026-11-02"))
        self.assertIsNone(cs.night(self.c, "magic", "2026-11-01"))

    def test_another_games_rows_are_not_this_games(self):
        cs.write_night(self.c, G, "2026-11-01", rows({A: (5.0, 4.5, 5.5)}))
        cs.write_night(self.c, "magic", "2026-11-01", rows({A: (9.0, 8.0, 9.5)}))
        cs.write_night(self.c, "magic", "2026-11-02", rows({}))
        self.assertEqual(cs.night(self.c, G, "2026-11-01"), {A: (5.0, 4.5, 5.5)})
        self.assertEqual(cs.night(self.c, "magic", "2026-11-02"), {})

    def test_importing_the_same_night_twice_changes_nothing(self):
        one, two = {A: (5.0, 4.5, 5.5)}, {A: (6.0, 4.5, 5.5), C: (1.0, 0.9, 1.9)}
        cs.write_night(self.c, G, "2026-11-01", rows(one))
        cs.write_night(self.c, G, "2026-11-02", rows(two))
        before = self.stored()
        cs.write_night(self.c, G, "2026-11-02", rows(two))
        cs.write_night(self.c, G, "2026-11-01", rows(one))
        self.assertEqual(self.stored(), before)

    def test_nights_in_any_order_store_the_same_rows(self):
        rnd = random.Random(7)
        keys = [(p, pr, c) for p in (1, 2, 3) for pr in ("Normal", "Foil") for c in ("Near Mint", "Damaged")]
        dense = {}
        for i in range(1, 13):
            dense[f"2026-11-{i:02d}"] = {k: (float(rnd.choice((1, 1, 1, 2))), 0.5, float(rnd.choice((1, 3))))
                                         for k in keys if rnd.random() > 0.25}
        days = sorted(dense)
        for d in days:
            cs.write_night(self.c, G, d, rows(dense[d]))
        in_order = self.stored()
        for d in days:
            self.assertEqual(cs.night(self.c, G, d), dense[d], d)
        for _ in range(5):
            other = sqlite3.connect(":memory:")
            cs.init(other)
            shuffled = days[:]
            rnd.shuffle(shuffled)
            for d in shuffled:
                cs.write_night(other, G, d, rows(dense[d]))
            self.assertEqual(other.execute(
                "SELECT product_id, printing, condition, date, market, low, low_ship "
                "FROM condition_history ORDER BY 1,2,3,4").fetchall(), in_order, shuffled)

    def test_a_corrected_older_night_leaves_the_later_nights_as_they_were(self):
        cs.write_night(self.c, G, "2026-11-01", rows({A: (5.0, 4.5, 5.5)}))
        cs.write_night(self.c, G, "2026-11-02", rows({A: (5.0, 4.5, 5.5)}))
        cs.write_night(self.c, G, "2026-11-03", rows({A: (5.0, 4.5, 5.5)}))
        cs.write_night(self.c, G, "2026-11-02", rows({A: (7.0, 4.5, 5.5), B: (1.0, 1.0, 1.0)}))
        self.assertEqual(cs.night(self.c, G, "2026-11-01"), {A: (5.0, 4.5, 5.5)})
        self.assertEqual(cs.night(self.c, G, "2026-11-02"), {A: (7.0, 4.5, 5.5), B: (1.0, 1.0, 1.0)})
        self.assertEqual(cs.night(self.c, G, "2026-11-03"), {A: (5.0, 4.5, 5.5)})


class Migration(unittest.TestCase):
    """The one-off conversion of the dense file, and its row-for-row proof."""

    def dense_db(self, nights_):
        c = sqlite3.connect(":memory:")
        c.execute("CREATE TABLE condition_history (game TEXT NOT NULL, product_id INTEGER NOT NULL, "
                  "printing TEXT NOT NULL, condition TEXT NOT NULL, date TEXT NOT NULL, market REAL, "
                  "low REAL, low_ship REAL, PRIMARY KEY (game, product_id, printing, condition, date))")
        for (g, d), dd in nights_.items():
            c.executemany("INSERT INTO condition_history VALUES (?,?,?,?,?,?,?,?)",
                          [(g, *k, d, *v) for k, v in dd.items()])
        return c

    def test_converted_rows_match_the_writer_and_expand_back(self):
        rnd = random.Random(3)
        keys = [(p, pr, c) for p in range(1, 9) for pr in ("Normal", "Foil") for c in ("Near Mint", "Damaged")]
        dense = {}
        for g in ("magic", "onepiece"):
            for i in range(1, 15):
                if g == "magic" and i in (4, 9):
                    continue                       # a night that game's export failed
                dense[(g, f"2026-11-{i:02d}")] = {
                    k: (float(rnd.choice((1, 1, 1, 2))), None if rnd.random() < 0.1 else 0.5, 1.0)
                    for k in keys if rnd.random() > 0.2}
        old = self.dense_db(dense)
        new = sqlite3.connect(":memory:")
        stats = mig.convert(old, new)
        self.assertEqual(stats["dense"], sum(len(v) for v in dense.values()))
        self.assertLess(stats["sparse"], stats["dense"])
        self.assertEqual(mig.verify(old, new), stats["dense"])
        by_writer = sqlite3.connect(":memory:")
        cs.init(by_writer)
        for (g, d) in sorted(dense, key=lambda k: k[1]):
            cs.write_night(by_writer, g, d, [(*k, *v) for k, v in dense[(g, d)].items()])
        q = "SELECT * FROM condition_history ORDER BY 1,2,3,4,5"
        self.assertEqual(new.execute(q).fetchall(), by_writer.execute(q).fetchall())
        q = "SELECT * FROM condition_nights ORDER BY 1,2"
        self.assertEqual(new.execute(q).fetchall(), by_writer.execute(q).fetchall())

    def test_verify_catches_a_lost_row(self):
        dense = {("magic", "2026-11-01"): {A: (5.0, 4.5, 5.5)}, ("magic", "2026-11-02"): {A: (6.0, 4.5, 5.5)}}
        old = self.dense_db(dense)
        new = sqlite3.connect(":memory:")
        mig.convert(old, new)
        new.execute("DELETE FROM condition_history WHERE date='2026-11-02'")
        with self.assertRaises(SystemExit):
            mig.verify(old, new)


if __name__ == "__main__":
    unittest.main()
