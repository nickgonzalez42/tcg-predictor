#!/usr/bin/env python3
"""
The 2026-11-15 rules: which exact PriceCharting suggestions may be linked
unseen (build_pricecharting.vet_exact), and what the graded crawl takes on
(dead pages wait out a rotation, a short due list is topped up with the
pages crawled longest ago). No network, no real database.

Run (from the repo root):
      ../one-piece/.venv/bin/python -m unittest discover -s pipeline/tests -v
"""
import contextlib
import io
import os
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_before = set(sys.modules)
import build_pricecharting as bp       # noqa: E402
import scrape_graded_history as gh     # noqa: E402
# The other test modules point TCG_DATA_DIR at a temp folder before their
# first pipeline import; leave them a clean slate (nothing here reads a path).
for _m in set(sys.modules) - _before:
    if os.path.dirname(getattr(sys.modules[_m], "__file__", None) or "") == sys.path[0]:
        del sys.modules[_m]


def sug(pid, pc_id, pc_name):
    return {"game": "magic", "product_id": str(pid), "pc_id": str(pc_id),
            "pc_name": pc_name, "source": bp.EXACT}


class VetExact(unittest.TestCase):
    def vet(self, rows, cards):
        link, hold, drop = bp.vet_exact("magic", rows, cards)
        return ([r["pc_id"] for r in link], [r["pc_id"] for r, _ in hold],
                [r["pc_id"] for r in drop])

    def test_plain_card_plain_page_links(self):
        rows = [sug(1, 10, "Augment Orphan #231")]
        self.assertEqual(self.vet(rows, {1: ("Augment Orphan", "231", '["Normal","Foil"]', "Normal")}),
                         (["10"], [], []))

    def test_pair_keeps_our_printing(self):
        rows = [sug(1, 10, "Shelob #516"), sug(1, 11, "Shelob [Foil} #516")]
        cards = {1: ("Shelob (Borderless)", "516", '["Normal","Foil"]', "Normal")}
        self.assertEqual(self.vet(rows, cards), (["10"], [], ["11"]))
        cards = {1: ("Shelob (Borderless)", "516", '["Normal","Foil"]', "Foil")}
        self.assertEqual(self.vet(rows, cards), (["11"], [], ["10"]))

    def test_only_the_other_printing_is_held(self):
        rows = [sug(1, 11, "Edgar Markov [Showcase Foil] #328")]
        cards = {1: ("Edgar Markov (Showcase)", "328", '["Normal","Foil"]', "Normal")}
        self.assertEqual(self.vet(rows, cards), ([], ["11"], []))
        cards = {1: ("Edgar Markov (Showcase)", "328", '["Foil"]', "Foil")}   # foil-only product
        self.assertEqual(self.vet(rows, cards), (["11"], [], []))

    def test_already_linked_card_drops_the_late_page(self):
        rows = [sug(1, 11, "Risa [Foil] #293")]
        cards = {1: ("Risa", "293", '["Normal","Foil"]', "Normal")}
        link, hold, drop = bp.vet_exact("magic", rows, cards, linked={1})
        self.assertEqual((link, hold, [r["pc_id"] for r in drop]), ([], [], ["11"]))

    def test_card_named_for_its_foil_links_before_printings_are_read(self):
        rows = [sug(1, 11, "Kes, Evolving Telepath [Surge Foil] #45")]
        cards = {1: ("Kes, Evolving Telepath (Surge Foil)", "45", None, None)}
        self.assertEqual(self.vet(rows, cards), (["11"], [], []))
        self.assertEqual(self.vet([sug(1, 10, "Kes, Evolving Telepath #45")], cards), ([], ["10"], []))

    def test_autograph_page_is_the_signed_card(self):
        rows = [sug(1, 11, "Geordi La Forge [Borderless Autograph] #1706")]
        cards = {1: ("Geordi La Forge (Borderless) (Signed)", "1706", '["Foil"]', "Foil")}
        self.assertEqual(self.vet(rows, cards), (["11"], [], []))
        rows = [sug(1, 10, "Captain James T. Kirk #1701")]
        cards = {1: ("Captain James T. Kirk (Borderless) (Signed)", "1701", '["Foil"]', "Foil")}
        self.assertEqual(self.vet(rows, cards), ([], ["10"], []))

    def test_number_mismatch_is_held(self):
        rows = [sug(1, 10, "U.S.S. Enterprise-A, Free Spirit #43")]
        cards = {1: ("U.S.S. Enterprise-A, Free Spirit (Showcase)", "550", '["Normal"]', "Normal")}
        self.assertEqual(self.vet(rows, cards), ([], ["10"], []))
        cards = {1: ("Pikachu", "043/198", '["Normal"]', "Normal")}           # zero padding, set total
        self.assertEqual(self.vet([sug(1, 10, "Pikachu #43")], cards), (["10"], [], []))
        cards = {1: ("Inteleon", "SWSH113", '["Normal"]', "Normal")}          # not a plain number: no check
        self.assertEqual(self.vet([sug(1, 10, "Inteleon #113")], cards), (["10"], [], []))

    def test_signed_card_never_takes_the_plain_page(self):
        rows = [sug(1, 10, "Captain Jean-Luc Picard #7")]
        cards = {1: ("Captain Jean-Luc Picard (Borderless) (Signed)", "7", '["Normal"]', "Normal")}
        self.assertEqual(self.vet(rows, cards), ([], ["10"], []))

    def test_unknown_card_links_as_before(self):
        self.assertEqual(self.vet([sug(1, 10, "Anything [Foil] #1")], {}), (["10"], [], []))


class GradedTargets(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        gh.ensure_table(self.conn)
        self.conn.executescript(
            "CREATE TABLE pricecharting (game TEXT, product_id INTEGER, pc_id INTEGER, psa10 REAL);"
            "CREATE TABLE tcg_nm_history (game TEXT, product_id INTEGER, date TEXT, price REAL);")
        now = datetime.now(timezone.utc)
        self.ago = lambda d: (now - timedelta(days=d)).isoformat()
        for pid, days in ((1, 30), (2, 25), (3, 22), (4, 5), (5, 40)):
            self.conn.execute("INSERT INTO pricecharting VALUES ('magic',?,?,?)", (pid, pid * 100, 10.0))
            self.conn.execute("INSERT INTO graded_crawled VALUES ('magic',?,?)", (pid, self.ago(days)))

    def gather(self, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return gh.gather_targets("magic", self.conn, True, None, 28, **kw)

    def test_due_and_early(self):
        due, early = self.gather(fill_days=21)
        self.assertEqual(sorted(t[1] for t in due), [1, 5])
        self.assertEqual([t[2] for t in sorted(early)], [2, 3])      # oldest first, card 4 too fresh
        self.assertEqual(self.gather()[1], [])

    def test_dead_page_waits_a_rotation(self):
        self.conn.execute("INSERT INTO graded_dead VALUES ('magic',5,500,'HTTP 404',3,?)", (self.ago(2),))
        self.assertEqual([t[1] for t in self.gather()[0]], [1])
        self.conn.execute("UPDATE graded_dead SET last_try=?", (self.ago(29),))
        self.assertEqual(sorted(t[1] for t in self.gather()[0]), [1, 5])
        # relinked to another page: tried at once
        self.conn.execute("UPDATE graded_dead SET last_try=?, pc_id=999", (self.ago(2),))
        self.assertEqual(sorted(t[1] for t in self.gather()[0]), [1, 5])


class ShowcaseTargets(unittest.TestCase):
    """The front page's cards go first in the graded crawl, once a day each."""

    def setUp(self):
        import tempfile
        self.conn = sqlite3.connect(":memory:")
        gh.ensure_table(self.conn)
        self.conn.execute(
            "CREATE TABLE pricecharting (game TEXT, product_id INTEGER, pc_id INTEGER, psa10 REAL)")
        now = datetime.now(timezone.utc)
        ago = lambda h: (now - timedelta(hours=h)).isoformat()          # noqa: E731
        # 1 read two days ago, 2 read an hour ago, 3 never read, 4 has no page, 5 not on the front page
        for pid, pc_id in ((1, 100), (2, 200), (3, 300), (4, None), (5, 500)):
            self.conn.execute("INSERT INTO pricecharting VALUES ('magic',?,?,?)", (pid, pc_id, 10.0))
        for pid, hours in ((1, 48), (2, 1), (5, 48)):
            self.conn.execute("INSERT INTO graded_crawled VALUES ('magic',?,?)", (pid, ago(hours)))
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.pred = os.path.join(self.dir.name, "predictions.db")
        self._old = gh.PRED_DB
        gh.PRED_DB = self.pred
        self.addCleanup(lambda: setattr(gh, "PRED_DB", self._old))

    def picks(self, rows):
        pd = sqlite3.connect(self.pred)
        pd.execute("CREATE TABLE showcase (kind TEXT, game TEXT, product_id INTEGER)")
        pd.executemany("INSERT INTO showcase VALUES (?,?,?)", rows)
        pd.commit()
        pd.close()

    def targets(self, games=("magic",), have=()):
        with contextlib.redirect_stdout(io.StringIO()):
            return gh.showcase_targets(self.conn, set(games), have=have)

    def test_stale_and_unread_front_page_cards_only(self):
        self.picks([("featured", "magic", 1), ("expected", "magic", 1), ("featured", "magic", 2),
                    ("featured", "magic", 3), ("expected", "magic", 4), ("featured", "pokemon", 9)])
        self.assertEqual(self.targets(), [("magic", 1, 100, 10.0), ("magic", 3, 300, 10.0)])

    def test_cards_already_on_the_watch_list_are_not_repeated(self):
        self.picks([("featured", "magic", 1), ("featured", "magic", 3)])
        self.assertEqual(self.targets(have={("magic", 1)}), [("magic", 3, 300, 10.0)])

    def test_a_game_not_being_crawled_is_left_out(self):
        self.picks([("featured", "magic", 1)])
        self.assertEqual(self.targets(games=("pokemon",)), [])

    def test_no_table_or_no_file_is_not_an_error(self):
        self.assertEqual(self.targets(), [])                 # no predictions file at all
        sqlite3.connect(self.pred).close()                   # a file with no showcase table
        self.assertEqual(self.targets(), [])


if __name__ == "__main__":
    unittest.main()
