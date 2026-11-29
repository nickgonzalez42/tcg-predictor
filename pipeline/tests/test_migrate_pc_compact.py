"""The one-off rebuild of pricecharting.db: same rows, stored once."""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import backfill_tcg_nm_history as nm
import delta_extras as dx
import migrate_pc_compact as mig

OLD_SCHEMA = """
CREATE TABLE tcg_sales_history (game TEXT NOT NULL, product_id INTEGER NOT NULL,
  variant TEXT NOT NULL DEFAULT 'Normal', condition TEXT NOT NULL DEFAULT 'Near Mint',
  bucket_date TEXT NOT NULL,   -- bucket start
  quantity_sold REAL, transaction_count REAL, low_sale REAL, high_sale REAL, market_price REAL,
  PRIMARY KEY (game, product_id, variant, condition, bucket_date)
    );
CREATE INDEX idx_tcgsales_game_pid ON tcg_sales_history(game, product_id);
CREATE TABLE tcg_sales_scan (game TEXT NOT NULL, product_id INTEGER NOT NULL, fetched_at TEXT,
  PRIMARY KEY (game, product_id));
CREATE TABLE tcg_nm_history (game TEXT NOT NULL, product_id INTEGER NOT NULL, printing TEXT NOT NULL DEFAULT '',
  date TEXT NOT NULL, price REAL NOT NULL, PRIMARY KEY (game, product_id, printing, date));
CREATE INDEX idx_tcgnm_game_pid ON tcg_nm_history(game, product_id);
CREATE TABLE graded_price_history (game TEXT NOT NULL, product_id INTEGER NOT NULL,
  printing TEXT NOT NULL DEFAULT '', grade TEXT NOT NULL, date TEXT NOT NULL, price REAL NOT NULL,
  PRIMARY KEY (game, product_id, printing, grade, date));
CREATE TABLE price_history_unified (game TEXT NOT NULL, product_id INTEGER NOT NULL,
  printing TEXT NOT NULL DEFAULT '', grade TEXT NOT NULL, date TEXT NOT NULL, price REAL NOT NULL,
  source TEXT NOT NULL, PRIMARY KEY (game, product_id, printing, grade, date));
CREATE INDEX idx_history_tier ON price_history_unified (game, grade, product_id, date, price);
CREATE TABLE tcg_depth_history (game TEXT NOT NULL, product_id INTEGER NOT NULL, date TEXT NOT NULL,
  total_listings INTEGER, max_fulfillable INTEGER, lowest_price REAL, market_price REAL,
  PRIMARY KEY (game, product_id, date));
CREATE INDEX idx_tcgdepth_game_pid ON tcg_depth_history(game, product_id);
CREATE TABLE pricecharting (game TEXT NOT NULL, product_id INTEGER NOT NULL, pc_id INTEGER, psa10 REAL,
  PRIMARY KEY (game, product_id));
CREATE TABLE match_dirty (game TEXT NOT NULL, product_id INTEGER NOT NULL, marked_at TEXT NOT NULL,
  PRIMARY KEY (game, product_id)) WITHOUT ROWID;
CREATE TABLE tcg_sku_map (game TEXT NOT NULL, sku_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
  PRIMARY KEY (game, sku_id));
CREATE INDEX idx_skumap_pid ON tcg_sku_map(game, product_id);
"""
E = (0.0, 0.0, 0.0, 0.0, 0.0)             # a week that holds nothing
SALES = [   # (pid, variant, condition, week, qty, txn, low, high, market)
    (1, "Normal", "Near Mint", "2026-11-02", *E),                      # the week's marker: stays
    (1, "Normal", "Damaged", "2026-11-02", *E),                        # nothing, and marked: goes
    (1, "Normal", "Lightly Played", "2026-11-02", 0.0, 0.0, 0.0, 0.0, 4.5),   # a market price: stays
    (1, "Normal", "Heavily Played", "2026-11-02", None, 0.0, None, None, None),  # nothing (NULLs): goes
    (1, "Normal", "Near Mint", "2026-11-09", 2.0, 1.0, 5.0, 5.0, 5.0),
    (1, "Normal", "Damaged", "2026-11-09", 1.0, 1.0, 2.0, 2.0, 2.0),   # copies sold: stays
    (1, "Foil", "Damaged", "2026-11-02", *E),                          # no Near Mint row for Foil: stays
    (2, "Normal", "Moderately Played", "2026-11-02", *E),              # another card, unmarked: stays
]


def old_db(path):
    c = sqlite3.connect(path)
    c.executescript(OLD_SCHEMA)
    c.executemany("INSERT INTO tcg_sales_history VALUES ('magic',?,?,?,?,?,?,?,?,?)", SALES)
    for i in range(1, 41):       # written out of key order, like the crawl does
        pid = (i * 7) % 13
        c.execute("INSERT OR REPLACE INTO tcg_nm_history VALUES ('magic',?,?,?,?)",
                  (pid, "" if i % 3 else "Foil", f"2026-11-{1 + i % 28:02d}", float(i)))
        c.execute("INSERT OR REPLACE INTO graded_price_history VALUES ('magic',?,'',?,?,?)",
                  (pid, "psa10" if i % 2 else "grade9", f"2026-{1 + i % 12:02d}-01", float(i)))
        c.execute("INSERT OR REPLACE INTO price_history_unified VALUES ('magic',?,'',?,?,?,'tcg')",
                  (pid, "ungraded", f"2026-{1 + i % 12:02d}-01", float(i)))
        c.execute("INSERT OR REPLACE INTO tcg_depth_history VALUES ('magic',?,?,?,?,?,?)",
                  (pid, f"2026-11-{1 + i % 28:02d}", i, i, 1.0, 1.5))
    c.executemany("INSERT INTO pricecharting VALUES ('magic',?,?,?)", [(1, 11, 9.0), (2, None, None), (3, 33, 1.0)])
    c.execute("DELETE FROM pricecharting WHERE product_id = 2")       # a gap in the rowids
    c.execute("INSERT INTO pricecharting VALUES ('magic', 4, 44, 2.0)")
    c.execute("INSERT INTO match_dirty VALUES ('magic', 1, 'now')")
    c.executemany("INSERT INTO tcg_sales_scan VALUES ('magic',?,?)", [(1, "a"), (2, "b")])
    c.executemany("INSERT INTO tcg_sku_map VALUES ('magic',?,?)", [(100, 1), (101, 1)])
    c.commit()
    return c


class Rebuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old, self.new = os.path.join(self.tmp, "pc.db"), os.path.join(self.tmp, "pc.db.compact")
        c = old_db(self.old)
        self.marks = {"tcg_nm_history": c.execute("SELECT MAX(rowid) FROM tcg_nm_history").fetchone()[0] - 3,
                      "graded_price_history": c.execute("SELECT MAX(rowid) FROM graded_price_history").fetchone()[0],
                      "tcg_sales_scan": 2,
                      "tcg_sales_history": 0}
        self.owed_nm = sorted(c.execute("SELECT * FROM tcg_nm_history WHERE rowid > ?",
                                        (self.marks["tcg_nm_history"],)).fetchall())
        c.close()

    def test_every_row_comes_across_and_the_nothing_rows_do_not(self):
        counts = mig.build(self.old, self.new, self.marks)
        self.assertEqual(counts["tcg_sales_history"], len(SALES) - 2)
        n = mig.verify(self.old, self.new)
        self.assertGreater(n, 100)
        new = sqlite3.connect(self.new)
        gone = {(r[0], r[1], r[2], r[3]) for r in SALES} - set(new.execute(
            "SELECT product_id, variant, condition, bucket_date FROM tcg_sales_history"))
        self.assertEqual(gone, {(1, "Normal", "Damaged", "2026-11-02"), (1, "Normal", "Heavily Played", "2026-11-02")})
        # the writer's rule and the rebuild's rule are the same rule
        marked = {(r[1], r[3]) for r in SALES if r[0] == 1 and r[2] == "Near Mint"}
        self.assertEqual({(r[0], r[1], r[2], r[3]) for r in SALES
                          if nm.nothing_row(r[2], r[4:], r[0] == 1 and (r[1], r[3]) in marked)}, gone)
        for t in mig.CONVERT:
            with self.assertRaises(sqlite3.OperationalError):
                new.execute(f"SELECT rowid FROM {t}")
        names = {r[0] for r in new.execute("SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")}
        self.assertEqual(names, {"idx_history_tier", "idx_skumap_pid"})
        self.assertEqual(new.execute("SELECT rowid, product_id FROM pricecharting ORDER BY 1").fetchall(),
                         [(1, 1), (3, 3), (4, 4)])              # other tables keep their rowids
        plan = " ".join(r[3] for r in new.execute(
            "EXPLAIN QUERY PLAN SELECT price FROM tcg_nm_history WHERE game='magic' AND product_id=5"))
        self.assertIn("PRIMARY KEY", plan)
        self.assertNotIn("SCAN", plan)
        new.close()

    def test_the_next_delta_carries_what_the_server_lacks(self):
        mig.build(self.old, self.new, self.marks)
        saved = (dx.PC_DB, dx.EXTRAS_DB, dx.STATE, dx.PENDING)
        dx.PC_DB, dx.EXTRAS_DB = self.new, os.path.join(self.tmp, "x.db")
        dx.STATE, dx.PENDING = os.path.join(self.tmp, "s.json"), os.path.join(self.tmp, "p.json")
        try:
            dx.write_state({"tcg_nm_history": 0, "graded_price_history": 0, "tcg_sales_history": 0,
                            "tcg_sales_scan": self.marks["tcg_sales_scan"]}, "rebuild")
            self.assertEqual(dx.stage(), 0)
            x = sqlite3.connect(dx.EXTRAS_DB)
            self.assertEqual(sorted(x.execute("SELECT * FROM x_tcg_nm_history").fetchall()), self.owed_nm)
            self.assertEqual(x.execute("SELECT COUNT(*) FROM x_graded_price_history").fetchone()[0], 0)
            self.assertEqual(x.execute("SELECT COUNT(*) FROM x_tcg_sales_history").fetchone()[0], len(SALES) - 2)
            self.assertEqual(x.execute("SELECT COUNT(*) FROM x_tcg_sales_scan").fetchone()[0], 0)
            x.close()
        finally:
            dx.PC_DB, dx.EXTRAS_DB, dx.STATE, dx.PENDING = saved

    def test_verify_catches_a_changed_value_and_a_missing_row(self):
        mig.build(self.old, self.new, None)
        c = sqlite3.connect(self.new)
        c.execute("UPDATE graded_price_history SET price = price + 0.01 WHERE "
                  "(product_id, grade, date) = (SELECT product_id, grade, date FROM graded_price_history LIMIT 1)")
        c.commit()
        c.close()
        with self.assertRaises(SystemExit):
            mig.verify(self.old, self.new)
        mig.build(self.old, self.new, None)
        c = sqlite3.connect(self.new)
        c.execute("DELETE FROM tcg_sales_history WHERE condition = 'Near Mint' AND bucket_date = '2026-11-02'")
        c.commit()
        c.close()
        with self.assertRaises(SystemExit):
            mig.verify(self.old, self.new)


if __name__ == "__main__":
    unittest.main()
