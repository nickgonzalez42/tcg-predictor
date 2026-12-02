"""The nightly delta ships rows above a rowid mark, so the crawls must not
re-write rows that have not changed, and one oversized table must not hold
the others back."""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import backfill_tcg_nm_history as nm
import delta_extras as dx
import scrape_graded_history as gh


def response(newest_qty):
    return {"result": [{"variant": "Normal", "condition": "Near Mint", "buckets": [
        {"bucketStartDate": "2026-11-02", "quantitySold": "4", "transactionCount": "3",
         "lowSalePrice": "1.5", "highSalePrice": "2", "marketPrice": "1.8"},
        {"bucketStartDate": "2026-11-09", "quantitySold": str(newest_qty), "transactionCount": "1",
         "lowSalePrice": None, "highSalePrice": "2", "marketPrice": "1.9"}]}]}


class Sales(unittest.TestCase):
    def test_only_the_changed_bucket_gets_a_new_rowid(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(nm.SALES_SCHEMA if hasattr(nm, "SALES_SCHEMA") else """
            CREATE TABLE tcg_sales_history (game TEXT NOT NULL, product_id INTEGER NOT NULL,
              variant TEXT NOT NULL, condition TEXT NOT NULL, bucket_date TEXT NOT NULL,
              quantity_sold REAL, transaction_count REAL, low_sale REAL, high_sale REAL,
              market_price REAL, PRIMARY KEY (game, product_id, variant, condition, bucket_date));
            CREATE TABLE tcg_sales_scan (game TEXT NOT NULL, product_id INTEGER NOT NULL,
              fetched_at TEXT, PRIMARY KEY (game, product_id));""")
        self.assertEqual(nm.record_sales(conn, "magic", 7, response(1)), 2)
        before = dict(conn.execute("SELECT bucket_date, rowid FROM tcg_sales_history"))
        nm.record_sales(conn, "magic", 7, response(1))          # nothing changed
        self.assertEqual(dict(conn.execute("SELECT bucket_date, rowid FROM tcg_sales_history")),
                         before)
        nm.record_sales(conn, "magic", 7, response(2))          # the newest week moved
        after = dict(conn.execute("SELECT bucket_date, rowid FROM tcg_sales_history"))
        self.assertEqual(after["2026-11-02"], before["2026-11-02"])
        self.assertGreater(after["2026-11-09"], before["2026-11-09"])
        self.assertEqual(conn.execute("SELECT quantity_sold FROM tcg_sales_history "
                                      "WHERE bucket_date='2026-11-09'").fetchone()[0], 2.0)


def bucket(d, qty, market, cond="Near Mint", variant="Normal"):
    return {"variant": variant, "condition": cond, "buckets": [
        {"bucketStartDate": d, "quantitySold": str(qty), "transactionCount": str(qty),
         "lowSalePrice": "0", "highSalePrice": "0", "marketPrice": str(market)}]}


class NothingRows(unittest.TestCase):
    """A week that holds nothing, for a condition other than Near Mint, is not a row."""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(nm.SALES_SCHEMA)

    def stored(self):
        return self.conn.execute("SELECT variant, condition, bucket_date, quantity_sold, market_price "
                                 "FROM tcg_sales_history ORDER BY 1,2,3").fetchall()

    def test_an_empty_week_of_another_condition_is_skipped_when_near_mint_marks_it(self):
        h = {"result": [bucket("2026-11-02", 0, 0), bucket("2026-11-02", 0, 0, "Damaged"),
                        bucket("2026-11-02", 0, 4.5, "Lightly Played"),
                        bucket("2026-11-02", 2, 0, "Heavily Played")]}
        self.assertEqual(nm.record_sales(self.conn, "magic", 7, h), 4)        # every bucket is counted
        self.assertEqual(self.stored(), [
            ("Normal", "Heavily Played", "2026-11-02", 2.0, 0.0),             # copies sold
            ("Normal", "Lightly Played", "2026-11-02", 0.0, 4.5),             # a market price is data
            ("Normal", "Near Mint", "2026-11-02", 0.0, 0.0)])                 # the week's marker stays
        before = dict(self.conn.execute("SELECT condition, rowid FROM tcg_sales_history"))
        nm.record_sales(self.conn, "magic", 7, h)                             # the same answer again
        self.assertEqual(dict(self.conn.execute("SELECT condition, rowid FROM tcg_sales_history")), before)

    def test_without_a_near_mint_row_the_empty_week_is_kept(self):
        h = {"result": [bucket("2026-11-02", 0, 0, "Damaged"), bucket("2026-11-02", 0, 0, "Damaged", "Foil"),
                        bucket("2026-11-02", 1, 3, "Near Mint", "Foil")]}
        nm.record_sales(self.conn, "magic", 7, h)
        self.assertEqual([r[:3] for r in self.stored()], [
            ("Foil", "Near Mint", "2026-11-02"), ("Normal", "Damaged", "2026-11-02")])

    def test_a_stored_week_that_empties_is_written_as_empty(self):
        nm.record_sales(self.conn, "magic", 7, {"result": [
            bucket("2026-11-02", 1, 5), bucket("2026-11-02", 3, 2, "Damaged")]})
        nm.record_sales(self.conn, "magic", 7, {"result": [
            bucket("2026-11-02", 1, 5), bucket("2026-11-02", 0, 0, "Damaged")]})
        self.assertIn(("Normal", "Damaged", "2026-11-02", 0.0, 0.0), self.stored())

    def test_a_stored_near_mint_row_marks_the_week_for_a_later_fetch(self):
        nm.record_sales(self.conn, "magic", 7, {"result": [bucket("2026-11-02", 1, 5)]})
        nm.record_sales(self.conn, "magic", 7, {"result": [bucket("2026-11-02", 0, 0, "Damaged")]})
        self.assertEqual([r[1] for r in self.stored()], ["Near Mint"])


class ChangeLog(unittest.TestCase):
    """A WITHOUT ROWID table ships by its change log, a rowid table by rowid."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, "pc.db")
        conn = sqlite3.connect(self.src)
        conn.executescript("""
            CREATE TABLE tcg_nm_history (game TEXT NOT NULL, product_id INTEGER NOT NULL,
              printing TEXT NOT NULL DEFAULT '', date TEXT NOT NULL, price REAL NOT NULL,
              PRIMARY KEY (game, product_id, printing, date)) WITHOUT ROWID;
            CREATE TABLE graded_price_history (game TEXT NOT NULL, product_id INTEGER NOT NULL,
              printing TEXT NOT NULL DEFAULT '', grade TEXT NOT NULL, date TEXT NOT NULL, price REAL NOT NULL,
              PRIMARY KEY (game, product_id, printing, grade, date)) WITHOUT ROWID;
            CREATE TABLE tcg_sales_history (game TEXT NOT NULL, product_id INTEGER NOT NULL,
              variant TEXT NOT NULL, condition TEXT NOT NULL, bucket_date TEXT NOT NULL, quantity_sold REAL,
              PRIMARY KEY (game, product_id, variant, condition, bucket_date)) WITHOUT ROWID;
            CREATE TABLE tcg_sales_scan (game TEXT NOT NULL, product_id INTEGER NOT NULL, fetched_at TEXT,
              PRIMARY KEY (game, product_id));
            CREATE TABLE graded_crawled (game TEXT NOT NULL, product_id INTEGER NOT NULL, crawled_at TEXT,
              PRIMARY KEY (game, product_id));
            INSERT INTO graded_crawled VALUES ('magic', 1, '2026-11-01T09:00:00+00:00');
            INSERT INTO tcg_nm_history VALUES ('magic', 1, '', '2026-11-01', 5.0);
            INSERT INTO tcg_sales_scan VALUES ('magic', 1, 'a');""")
        conn.commit()
        conn.close()
        self.old = (dx.PC_DB, dx.EXTRAS_DB, dx.STATE, dx.PENDING)
        dx.PC_DB, dx.EXTRAS_DB = self.src, os.path.join(self.tmp, "x.db")
        dx.STATE, dx.PENDING = os.path.join(self.tmp, "s.json"), os.path.join(self.tmp, "p.json")

    def tearDown(self):
        dx.PC_DB, dx.EXTRAS_DB, dx.STATE, dx.PENDING = self.old

    def write(self, sql, *args):
        conn = sqlite3.connect(self.src)
        conn.execute(sql, args)
        conn.commit()
        conn.close()

    def staged(self):
        x = sqlite3.connect(dx.EXTRAS_DB)
        out = {t: sorted(x.execute(f"SELECT * FROM x_{t}").fetchall())
               for (t,) in x.execute("SELECT tbl FROM meta").fetchall()}
        x.close()
        return out

    def test_a_table_with_no_cursor_waits_for_a_full_push_alone(self):
        # The three big tables have no change log here. The two that keep a
        # rowid still ship: one table without a mark must not hold the rest.
        dx.write_state({t: 0 for t in dx.TABLES}, "test")
        self.assertEqual(dx.stage(), 0)
        self.assertEqual(self.staged(), {
            "graded_crawled": [("magic", 1, "2026-11-01T09:00:00+00:00")],
            "tcg_sales_scan": [("magic", 1, "a")]})
        dx.capture()
        self.assertEqual(dx.mark_full(), 1)                      # marks are not adopted without one

    def test_rows_written_after_install_ship_once_and_the_log_is_pruned(self):
        conn = sqlite3.connect(self.src)
        self.assertEqual(dx.install(conn), ["tcg_nm_history", "graded_price_history", "tcg_sales_history"])
        self.assertEqual(dx.install(conn), [])                   # safe to repeat
        conn.close()
        dx.capture()
        self.assertEqual(dx.mark_full(), 0)                      # a full push: nothing owed
        self.write("INSERT OR REPLACE INTO tcg_nm_history VALUES ('magic', 1, '', '2026-11-02', 6.0)")
        self.write("INSERT OR REPLACE INTO tcg_nm_history VALUES ('magic', 1, '', '2026-11-02', 6.5)")
        self.write("UPDATE tcg_nm_history SET price = 5.5 WHERE date = '2026-11-01'")
        self.write("INSERT INTO graded_price_history VALUES ('magic', 1, '', 'psa10', '2026-11-01', 90.0)")
        self.write("INSERT OR REPLACE INTO tcg_sales_scan VALUES ('magic', 1, 'b')")
        # The page was read again and nothing on it had changed: no price row
        # is written, and the read date still has to reach the server.
        self.write("INSERT OR REPLACE INTO graded_crawled VALUES ('magic', 1, '2026-11-28T09:00:00+00:00')")
        self.write("INSERT OR REPLACE INTO graded_crawled VALUES ('magic', 2, '2026-11-28T09:01:00+00:00')")
        self.assertEqual(dx.stage(), 0)
        self.assertEqual(self.staged(), {
            "tcg_nm_history": [("magic", 1, "", "2026-11-01", 5.5), ("magic", 1, "", "2026-11-02", 6.5)],
            "graded_price_history": [("magic", 1, "", "psa10", "2026-11-01", 90.0)],
            "graded_crawled": [("magic", 1, "2026-11-28T09:00:00+00:00"),
                               ("magic", 2, "2026-11-28T09:01:00+00:00")],
            "tcg_sales_scan": [("magic", 1, "b")],
            "tcg_sales_history": []})
        self.assertEqual(dx.mark(), 0)
        conn = sqlite3.connect(self.src)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM delta_log_tcg_nm_history").fetchone()[0], 0)
        conn.close()
        self.assertEqual(dx.stage(), 0)                          # nothing new: an empty file, marks hold
        self.assertEqual({t: len(r) for t, r in self.staged().items()},
                         {t: 0 for t in dx.TABLES})
        dx.mark()
        self.write("INSERT OR REPLACE INTO tcg_nm_history VALUES ('magic', 2, 'Foil', '2026-11-03', 1.0)")
        self.assertEqual(dx.stage(), 0)                          # the seq kept climbing past the prune
        self.assertEqual(self.staged()["tcg_nm_history"], [("magic", 2, "Foil", "2026-11-03", 1.0)])

    def test_a_logged_row_deleted_before_the_ship_is_left_out(self):
        conn = sqlite3.connect(self.src)
        dx.install(conn)
        conn.close()
        dx.capture()
        dx.mark_full()
        self.write("INSERT INTO tcg_nm_history VALUES ('magic', 3, '', '2026-11-03', 1.0)")
        self.write("DELETE FROM tcg_nm_history WHERE product_id = 3")
        self.assertEqual(dx.stage(), 0)
        self.assertEqual(self.staged()["tcg_nm_history"], [])

    def test_the_server_is_told_to_drop_the_change_log(self):
        conn = sqlite3.connect(self.src)
        dx.install(conn)
        conn.close()
        dx.capture()
        dx.mark_full()
        self.write("INSERT INTO tcg_nm_history VALUES ('magic', 3, '', '2026-11-03', 1.0)")
        dx.stage()
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            dx.apply_sql(dx.EXTRAS_DB)
        sql = out.getvalue()
        self.assertIn("DROP TRIGGER IF EXISTS delta_log_tcg_nm_history_ai;", sql)
        server = sqlite3.connect(self.src)                       # a byte copy of ours, triggers and all
        server.executescript(sql.replace(".timeout 60000", ""))
        self.assertEqual(server.execute("SELECT name FROM sqlite_master WHERE type='trigger' "
                                        "OR name LIKE 'delta_log_%'").fetchall(), [])
        self.assertEqual(server.execute("SELECT price FROM tcg_nm_history WHERE product_id=3").fetchone()[0], 1.0)
        server.close()


class Graded(unittest.TestCase):
    def test_unwritten_keeps_new_and_changed_points(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE graded_price_history (game TEXT, product_id INTEGER, "
                     "printing TEXT NOT NULL DEFAULT '', grade TEXT, date TEXT, price REAL)")
        conn.executemany("INSERT INTO graded_price_history VALUES ('magic',7,?,?,?,?)", [
            ("", "psa10", "2026-10-01", 50.0), ("", "psa10", "2026-11-01", 55.0),
            ("Foil", "psa10", "2026-12-01", 99.0)])          # another printing's series
        rows = [("magic", 7, "psa10", "2026-10-01", 50.0),    # same
                ("magic", 7, "psa10", "2026-11-01", 56.0),    # revised
                ("magic", 7, "psa10", "2026-12-01", 99.0),    # new for the page's series
                ("magic", 7, "grade9", "2026-10-01", 50.0)]   # new grade
        self.assertEqual(gh.unwritten(conn, "magic", 7, rows), rows[1:])


class Stage(unittest.TestCase):
    def test_a_table_new_to_the_list_does_not_hold_the_others_back(self):
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "pc.db")
        conn = sqlite3.connect(src)
        for t in dx.TABLES:
            conn.execute(f"CREATE TABLE {t} (k INTEGER)")
            conn.executemany(f"INSERT INTO {t} VALUES (?)", [(i,) for i in range(5)])
        conn.commit()
        conn.close()
        old = (dx.PC_DB, dx.EXTRAS_DB, dx.STATE)
        dx.PC_DB, dx.EXTRAS_DB, dx.STATE = src, os.path.join(tmp, "x.db"), os.path.join(tmp, "s.json")
        try:
            # The state file predates graded_crawled joining TABLES.
            dx.write_state({t: 2 for t in dx.TABLES if t != "graded_crawled"}, "test")
            self.assertEqual(dx.stage(), 0)
            x = sqlite3.connect(dx.EXTRAS_DB)
            staged = dict(x.execute("SELECT tbl, n FROM meta"))
            x.close()
            self.assertEqual(staged, {t: 3 for t in dx.TABLES if t != "graded_crawled"})
            dx.mark()
            self.assertNotIn("graded_crawled", dx.read_state())    # still waiting for its mark
            dx.set_marks(["graded_crawled=4"])                     # the hand repair gives it one
            self.assertEqual(dx.stage(), 0)
            x = sqlite3.connect(dx.EXTRAS_DB)
            self.assertEqual(x.execute("SELECT k FROM x_graded_crawled").fetchall(), [(4,)])
            x.close()
        finally:
            dx.PC_DB, dx.EXTRAS_DB, dx.STATE = old

    def test_an_oversized_table_waits_alone(self):
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "pc.db")
        conn = sqlite3.connect(src)
        for t in dx.TABLES:
            conn.execute(f"CREATE TABLE {t} (k INTEGER)")
            conn.executemany(f"INSERT INTO {t} VALUES (?)", [(i,) for i in range(5)])
        conn.executemany("INSERT INTO tcg_sales_history VALUES (?)", [(i,) for i in range(40)])
        conn.commit()
        conn.close()
        old = (dx.PC_DB, dx.EXTRAS_DB, dx.STATE, dx.MAX_ROWS)
        dx.PC_DB, dx.EXTRAS_DB, dx.STATE = src, os.path.join(tmp, "x.db"), os.path.join(tmp, "s.json")
        dx.MAX_ROWS = 20
        try:
            dx.write_state({t: 2 for t in dx.TABLES}, "test")
            self.assertEqual(dx.stage(), 0)
            x = sqlite3.connect(dx.EXTRAS_DB)
            staged = dict(x.execute("SELECT tbl, n FROM meta"))
            x.close()
            self.assertEqual(staged, {"tcg_nm_history": 3, "graded_price_history": 3,
                                      "graded_crawled": 3, "tcg_sales_scan": 3})
            dx.mark()
            marks = dx.read_state()
            self.assertEqual(marks["tcg_nm_history"], 5)
            self.assertEqual(marks["tcg_sales_history"], 2)      # still owed
        finally:
            dx.PC_DB, dx.EXTRAS_DB, dx.STATE, dx.MAX_ROWS = old


if __name__ == "__main__":
    unittest.main()
