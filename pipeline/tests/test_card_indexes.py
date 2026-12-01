"""card_indexes.py: the catalog's covering index is built once, left alone when
it is right, rebuilt when its column list changes, and takes the columns a
game's table has (One Piece's older table has no release_date)."""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import card_indexes as ci  # noqa: E402

FULL = """CREATE TABLE cards (product_id INTEGER PRIMARY KEY, name TEXT, set_name TEXT,
    rarity TEXT, card_number TEXT, description TEXT, release_date TEXT, image_path TEXT,
    near_mint_price REAL, raw_json TEXT, printings TEXT, base_printing TEXT)"""
OLD = """CREATE TABLE cards (product_id INTEGER PRIMARY KEY, name TEXT, set_name TEXT,
    rarity TEXT, image_path TEXT, near_mint_price REAL, printings TEXT, base_printing TEXT)"""


def make(path, ddl, rows=200):
    con = sqlite3.connect(path)
    con.execute(ddl)
    cols = [r[1] for r in con.execute("PRAGMA table_info(cards)")]
    for i in range(rows):
        row = {"product_id": i, "name": f"Card {i}", "set_name": f"Set {i % 7}", "rarity": "Rare",
               "image_path": "x.jpg" if i % 9 else "", "near_mint_price": i * 0.5 if i % 4 else None,
               "raw_json": "{}" * 400, "description": "d" * 300}
        keys = [c for c in cols if c in row]
        con.execute(f"INSERT INTO cards ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})",
                    [row[k] for k in keys])
    con.commit()
    con.close()


def index_sql(path):
    con = sqlite3.connect(path)
    row = con.execute("SELECT sql FROM sqlite_master WHERE name=?", (ci.NAME,)).fetchone()
    con.close()
    return row[0] if row else None


class CardIndexes(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "magic_cards.db")

    def tearDown(self):
        self.dir.cleanup()

    def test_built_then_left_alone(self):
        make(self.path, FULL)
        self.assertEqual(ci.ensure(self.path, check_only=True), "missing")
        self.assertIsNone(index_sql(self.path))
        self.assertEqual(ci.ensure(self.path), "built")
        self.assertEqual(ci.ensure(self.path), "ok")
        for col in ci.COLUMNS:
            self.assertIn(col, index_sql(self.path))

    def test_older_table_takes_the_columns_it_has(self):
        make(self.path, OLD)
        self.assertEqual(ci.ensure(self.path), "built")
        self.assertNotIn("release_date", index_sql(self.path))
        self.assertEqual(ci.ensure(self.path), "ok")

    def test_a_different_column_list_is_replaced(self):
        make(self.path, FULL)
        con = sqlite3.connect(self.path)
        con.execute(f"CREATE INDEX {ci.NAME} ON cards (set_name, name)")
        con.commit()
        con.close()
        self.assertEqual(ci.ensure(self.path, check_only=True), "missing")
        self.assertEqual(ci.ensure(self.path), "rebuilt")
        self.assertIn("near_mint_price", index_sql(self.path))

    def test_the_catalog_listing_reads_the_index_not_the_table(self):
        make(self.path, FULL)
        ci.ensure(self.path)
        con = sqlite3.connect(self.path)
        plan = " ".join(r[3] for r in con.execute(
            "EXPLAIN QUERY PLAN SELECT product_id FROM cards WHERE image_path IS NOT NULL "
            "AND image_path <> '' AND near_mint_price IS NOT NULL AND lower(set_name) IN ('set 3')"))
        con.close()
        self.assertIn("COVERING INDEX " + ci.NAME, plan)

    def test_a_database_without_a_card_table_is_skipped(self):
        sqlite3.connect(self.path).close()
        self.assertEqual(ci.ensure(self.path), "no table")


if __name__ == "__main__":
    unittest.main()
