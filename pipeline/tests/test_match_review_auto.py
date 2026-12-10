"""The card link review by a Claude call: what is asked, what a reply may do."""
import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import match_review as mr
import match_review_auto as ma


def card(name="Sol Ring", number="12", printings=("Normal", "Foil"), base="Normal", price=3.0,
         set_name="Commander", rarity="Rare"):
    return {"name": name, "set": set_name, "number": number, "rarity": rarity, "price": price,
            "printings": list(printings), "base": base}


def item(kind="link", pid=1, pc=100, title="Sol Ring #12", game="magic", **kw):
    it = {"kind": kind, "game": game, "product_id": pid, "pc_id": pc, "card": card(**kw),
          "page_title": title, "page_set": "Magic Commander", "page_price": 3.1,
          "lists_ours": True, "note": ""}
    if kind == "suggestion":
        it["row"] = {"game": game, "product_id": str(pid), "pc_id": str(pc), "pc_name": title,
                     "source": ma.HOLD_PREFIX + "x", "created": "", "console": ""}
    return it


class Files(unittest.TestCase):
    """Each test gets its own review files; nothing real is touched."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        self.old = (mr.REVIEWED_CSV, mr.OVERRIDES_CSV, mr.SUGGEST_CSV, ma.LEDGER_CSV)
        mr.REVIEWED_CSV = os.path.join(d, "reviewed.csv")
        mr.OVERRIDES_CSV = os.path.join(d, "overrides.csv")
        mr.SUGGEST_CSV = os.path.join(d, "suggestions.csv")
        ma.LEDGER_CSV = os.path.join(d, "ledger.csv")

    def tearDown(self):
        mr.REVIEWED_CSV, mr.OVERRIDES_CSV, mr.SUGGEST_CSV, ma.LEDGER_CSV = self.old
        self.dir.cleanup()

    def suggestions(self, rows):
        with open(mr.SUGGEST_CSV, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=mr.SUGGEST_FIELDS)
            w.writeheader()
            for game, pid, pc, source in rows:
                w.writerow({"game": game, "product_id": pid, "pc_id": pc, "pc_name": f"page {pc}",
                            "source": source, "created": "2026-12-01", "console": ""})

    def read(self, path):
        if not os.path.exists(path):
            return []
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))


class NumberConflict(unittest.TestCase):
    def test_differs(self):
        self.assertTrue(ma.number_conflict("043/156", "Electabuzz", "Electabuzz #58"))

    def test_same_with_zeros_and_total(self):
        self.assertFalse(ma.number_conflict("207/204", "Vine Entrance", "Vine Entrance #207"))
        self.assertFalse(ma.number_conflict("012", "Sol Ring", "Sol Ring #12"))

    def test_no_plain_number_is_no_conflict(self):
        self.assertFalse(ma.number_conflict("OP18-047", "Mr.1", "Mr.1 [Foil] OP18-047"))
        self.assertFalse(ma.number_conflict(None, "DON!! Card (Sanji)", "DON!! Card [Sanji]"))
        self.assertFalse(ma.number_conflict("12", "Sol Ring", "Sol Ring"))

    def test_tokens_are_exempt(self):
        self.assertFalse(ma.number_conflict("8", "Copy // Officer Token", "Copy // Officer [Token] #3"))


class Parse(unittest.TestCase):
    def setUp(self):
        self.batch = [item("link", 1), item("suggestion", 2, 200), item("link", 3)]

    def test_reads_verdicts(self):
        out = ma.parse(json.dumps({"verdicts": [
            {"id": 1, "verdict": "confirm", "reason": "same card"},
            {"id": "2", "verdict": "DROP", "reason": "foil page"}]}), self.batch)
        self.assertEqual(out, {0: ("confirm", "same card"), 1: ("drop", "foil page")})

    def test_fence_and_chatter(self):
        out = ma.parse('Here you go:\n```json\n{"verdicts": [{"id": 3, "verdict": "doubt"}]}\n```', self.batch)
        self.assertEqual(out, {2: ("doubt", "")})

    def test_a_verdict_of_the_wrong_kind_is_no_answer(self):
        out = ma.parse(json.dumps({"verdicts": [
            {"id": 1, "verdict": "link"}, {"id": 2, "verdict": "confirm"},
            {"id": 3, "verdict": "yes"}]}), self.batch)
        self.assertEqual(out, {})

    def test_unknown_and_repeated_ids(self):
        out = ma.parse(json.dumps({"verdicts": [
            {"id": 9, "verdict": "confirm"}, {"id": 0, "verdict": "confirm"},
            {"id": 1, "verdict": "doubt"}, {"id": 1, "verdict": "confirm"},
            "junk", {"verdict": "confirm"}]}), self.batch)
        self.assertEqual(out, {0: ("doubt", "")})

    def test_not_json(self):
        self.assertEqual(ma.parse("I could not decide.", self.batch), {})
        self.assertEqual(ma.parse("", self.batch), {})
        self.assertEqual(ma.parse('{"verdicts": "all fine"}', self.batch), {})
        self.assertEqual(ma.parse("[1, 2]", self.batch), {})


class Call(unittest.TestCase):
    def test_the_call_has_no_tools(self):
        cmd = ma.claude_cmd("claude")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(cmd[:2], ["claude", "-p"])
        self.assertEqual(cmd[-2:], ["--output-format", "text"])


class Batches(unittest.TestCase):
    def test_one_game_each_and_size(self):
        items = [item("link", n) for n in range(5)] + [item("link", n, game="lorcana") for n in range(3)]
        out = ma.batches(items, size=2)
        self.assertEqual([len(b) for b in out], [2, 2, 1, 2, 1])
        self.assertTrue(all(len({it["game"] for it in b}) == 1 for b in out))

    def test_a_cards_pages_stay_together(self):
        items = [item("link", 1), item("suggestion", 7, 70), item("suggestion", 7, 71), item("link", 2)]
        out = ma.batches(items, size=2)
        self.assertEqual([[it["pc_id"] for it in b] for b in out], [[100], [70, 71], [100]])

    def test_describe(self):
        batch = [item("link", 1), item("suggestion", 7, 70), item("suggestion", 7, 71)]
        batch[0]["page_price"] = None
        lines = [json.loads(ln) for ln in ma.describe(batch).splitlines()]
        self.assertEqual([d["id"] for d in lines], [1, 2, 3])
        self.assertNotIn("page_price", lines[0])
        self.assertNotIn("same_card_as", lines[0])
        self.assertEqual(lines[1]["same_card_as"], [3])
        self.assertEqual(lines[2]["same_card_as"], [2])
        self.assertEqual(lines[0]["priced_on"], "Normal")
        self.assertEqual(lines[0]["game"], "Magic")


class Rule(unittest.TestCase):
    def test_plain_answers_pass(self):
        batch = [item("link", 1), item("suggestion", 2, 200), item("suggestion", 3, 300), item("link", 4)]
        out = ma.rule(batch, {0: ("confirm", "a"), 1: ("link", "b"), 2: ("drop", "c"), 3: ("doubt", "d")})
        self.assertEqual([(v, a) for _it, v, a, _r in out],
                         [("confirm", "confirm"), ("link", "link"), ("drop", "drop"), ("doubt", "keep")])

    def test_a_yes_against_the_numbers_is_set_aside(self):
        batch = [item("link", 1, title="Sol Ring #99"), item("suggestion", 2, 200, title="Sol Ring #99")]
        out = ma.rule(batch, {0: ("confirm", "same"), 1: ("link", "same")})
        self.assertEqual([(v, a) for _it, v, a, _r in out], [("doubt", "keep"), ("unsure", "keep")])
        self.assertIn("collector numbers differ", out[0][3])

    def test_a_no_against_the_numbers_stands(self):
        batch = [item("suggestion", 2, 200, title="Sol Ring #99")]
        self.assertEqual(ma.rule(batch, {0: ("drop", "other card")})[0][2], "drop")

    def test_two_pages_picked_for_one_card(self):
        batch = [item("suggestion", 7, 70), item("suggestion", 7, 71), item("suggestion", 8, 80)]
        out = ma.rule(batch, {0: ("link", "a"), 1: ("link", "b"), 2: ("link", "c")})
        self.assertEqual([(v, a) for _it, v, a, _r in out],
                         [("unsure", "keep"), ("unsure", "keep"), ("link", "link")])

    def test_one_page_picked_of_two(self):
        batch = [item("suggestion", 7, 70), item("suggestion", 7, 71)]
        out = ma.rule(batch, {0: ("link", "a"), 1: ("drop", "b")})
        self.assertEqual([a for _it, _v, a, _r in out], ["link", "drop"])


class Apply(Files):
    def test_confirm(self):
        ma.apply(ma.rule([item("link", 5, 500)], {0: ("confirm", "same card")}))
        self.assertEqual([(r["game"], r["product_id"], r["pc_id"], r["status"])
                          for r in self.read(mr.REVIEWED_CSV)], [("magic", "5", "500", "claude")])
        self.assertEqual(mr.load_reviewed(), {("magic", 5): 500})
        self.assertEqual(self.read(ma.LEDGER_CSV)[0]["applied"], "confirmed")
        self.assertFalse(os.path.exists(mr.OVERRIDES_CSV))

    def test_doubt_writes_only_the_ledger(self):
        ma.apply(ma.rule([item("link", 5, 500)], {0: ("doubt", "foil page")}))
        self.assertFalse(os.path.exists(mr.REVIEWED_CSV))
        led = self.read(ma.LEDGER_CSV)
        self.assertEqual((led[0]["verdict"], led[0]["applied"], led[0]["reason"]), ("doubt", "left", "foil page"))

    def test_link_pins_marks_and_clears_the_cards_suggestions(self):
        self.suggestions([("magic", 7, 70, "held"), ("magic", 7, 71, "held"), ("magic", 8, 80, "held")])
        batch = [item("suggestion", 7, 70), item("suggestion", 7, 71)]
        ma.apply(ma.rule(batch, {0: ("link", "the plain page"), 1: ("drop", "foil page")}))
        ov = self.read(mr.OVERRIDES_CSV)
        self.assertEqual([(r["game"], r["product_id"], r["pc_id"]) for r in ov], [("magic", "7", "70")])
        self.assertIn("Claude review", ov[0]["note"])
        self.assertEqual(self.read(mr.REVIEWED_CSV)[0]["status"], "linked")
        self.assertEqual([r["product_id"] for r in self.read(mr.SUGGEST_CSV)], ["8"])

    def test_drop_takes_one_row(self):
        self.suggestions([("magic", 7, 70, "held"), ("magic", 7, 71, "held")])
        ma.apply(ma.rule([item("suggestion", 7, 71)], {0: ("drop", "foil page")}))
        self.assertEqual([r["pc_id"] for r in self.read(mr.SUGGEST_CSV)], ["70"])
        self.assertFalse(os.path.exists(mr.OVERRIDES_CSV))

    def test_unsure_leaves_the_row(self):
        self.suggestions([("magic", 7, 70, "held")])
        ma.apply(ma.rule([item("suggestion", 7, 70)], {0: ("unsure", "cannot tell")}))
        self.assertEqual(len(self.read(mr.SUGGEST_CSV)), 1)
        self.assertEqual(self.read(ma.LEDGER_CSV)[0]["verdict"], "unsure")

    def test_a_card_linked_meanwhile_is_not_linked_again(self):
        self.suggestions([("magic", 7, 70, "held")])
        mr.append_override("magic", 7, 999, "by hand")
        out = ma.apply(ma.rule([item("suggestion", 7, 70)], {0: ("link", "same")}))
        self.assertEqual(out[0][1]["verdict"], "unsure")
        self.assertEqual(len(self.read(mr.OVERRIDES_CSV)), 1)
        self.assertFalse(os.path.exists(mr.REVIEWED_CSV))

    def test_a_hand_made_unlink_is_not_overturned(self):
        self.suggestions([("magic", 7, 70, "held")])
        mr.append_override("magic", 7, 0, "no page existed")
        out = ma.apply(ma.rule([item("suggestion", 7, 70)], {0: ("link", "its page exists now")}))
        self.assertEqual(out[0][1]["verdict"], "unsure")
        self.assertEqual(ma.load_overrides()[("magic", 7)][0], 0)

    def test_dry_run_writes_nothing(self):
        self.suggestions([("magic", 7, 70, "held")])
        out = ma.apply(ma.rule([item("link", 5, 500), item("suggestion", 7, 70)],
                               {0: ("confirm", "a"), 1: ("link", "b")}), dry=True)
        self.assertEqual([row["applied"] for _it, row in out], ["confirmed", "linked"])
        self.assertFalse(os.path.exists(mr.REVIEWED_CSV))
        self.assertFalse(os.path.exists(mr.OVERRIDES_CSV))
        self.assertFalse(os.path.exists(ma.LEDGER_CSV))
        self.assertEqual(len(self.read(mr.SUGGEST_CSV)), 1)


class Queue(Files):
    """A match table of three linked Magic cards, with the reads replaced."""

    def setUp(self):
        super().setUp()
        self.saved = (ma.linked_now, ma.card_facts, ma.page_facts)
        # product_id -> (pc_id, pc_name, pc_console, ungraded)
        self.linked = {1: (100, "Sol Ring #12", "Magic Commander", 3.0),
                       2: (201, "Arcane Signet #5", "Magic Commander", None),
                       3: (300, "Command Tower #9", "Magic Commander", 1.0)}
        ma.linked_now = lambda game: dict(self.linked) if game == "magic" else {}
        ma.card_facts = lambda game, pids: {p: card(name=f"Card {p}", number=None)
                                            for p in pids if p != 66}
        ma.page_facts = lambda game: {200: ("Magic Commander", "Arcane Signet [Foil] #5", 9.0, 2),
                                      201: ("Magic Commander", "Arcane Signet #5", 2.5, 2)}

    def tearDown(self):
        ma.linked_now, ma.card_facts, ma.page_facts = self.saved
        super().tearDown()


class Gather(Queue):
    def test_links(self):
        mr.append_reviewed([["magic", 1, 100, "baseline", "t"], ["magic", 2, 200, "baseline", "t"]])
        mr.append_override("magic", 2, 201, "the non-foil page")
        items, spent = ma.gather(["magic"])
        self.assertEqual([(it["product_id"], it["pc_id"]) for it in items], [(3, 300), (2, 201)])
        self.assertEqual(spent, [])
        new, moved = items
        self.assertEqual(new["note"], "a new link")
        self.assertIn("it was page 200", moved["note"])
        self.assertIn("Arcane Signet [Foil] #5", moved["note"])
        self.assertIn("the non-foil page", moved["note"])
        self.assertEqual((moved["page_title"], moved["page_price"], moved["lists_ours"]),
                         ("Arcane Signet #5", 2.5, True))
        self.assertEqual((new["page_title"], new["page_price"], new["lists_ours"]),
                         ("Command Tower #9", 1.0, None))

    def test_a_doubt_is_not_asked_twice(self):
        mr.append_reviewed([["magic", 1, 100, "baseline", "t"], ["magic", 2, 201, "baseline", "t"]])
        ma.append_ledger([{"at": "t", "kind": "link", "game": "magic", "product_id": 3, "pc_id": 300,
                           "verdict": "doubt", "applied": "left", "reason": "x"}])
        self.assertEqual(ma.gather(["magic"])[0], [])
        self.assertEqual(len(ma.gather(["magic"], again=True)[0]), 1)
        self.linked[3] = (301, "Command Tower #9", "Magic Commander", 1.0)     # the link moved
        self.assertEqual([it["pc_id"] for it in ma.gather(["magic"])[0]], [301])

    def test_suggestions(self):
        mr.append_reviewed([["magic", p, self.linked[p][0], "baseline", "t"] for p in self.linked])
        mr.append_override("magic", 50, 555, "by hand")
        mr.append_override("magic", 51, 0, "no page existed")
        self.suggestions([
            ("magic", 1, 109, ma.HOLD_PREFIX + "two pages"),          # card already linked
            ("magic", 50, 500, ma.HOLD_PREFIX + "two pages"),         # an override decides it
            ("magic", 51, 510, "special-print page — needs review"),   # unlinked by hand
            ("magic", 54, 540, ma.HOLD_PREFIX + "only the foil page is listed"),
            ("magic", 52, 520, "special-print page — needs review"),
            ("magic", 53, 530, ma.EXACT),                             # the matcher's own
            ("magic", 66, 660, ma.HOLD_PREFIX + "x"),                 # not in the catalog
            ("lorcana", 60, 600, ma.HOLD_PREFIX + "x")])              # another game
        items, spent = ma.gather(["magic"])
        self.assertEqual([(it["product_id"], it["pc_id"]) for it in items], [(54, 540), (52, 520)])
        self.assertEqual(sorted(int(r["product_id"]) for r, _why in spent), [1, 50, 51, 66])
        self.assertIn("unlinked by hand", dict((int(r["product_id"]), why) for r, why in spent)[51])
        self.assertEqual(items[0]["note"], "held because: only the foil page is listed")
        self.assertEqual(items[1]["note"], "held because: special-print page — needs review")
        self.assertTrue(all(it["lists_ours"] for it in items))

        ma.clear_spent(spent)
        self.assertEqual(sorted(int(r["product_id"]) for r in self.read(mr.SUGGEST_CSV)), [52, 53, 54, 60])
        self.assertEqual({r["verdict"] for r in self.read(ma.LEDGER_CSV)}, {"spent"})


class Titles(Queue):
    def test_a_link_titled_with_our_own_name_is_read_from_its_page(self):
        self.linked = {4: (400, "Card 4", None, None),          # pc-match's placeholder
                       5: (500, "", None, None),
                       6: (600, "Card 6", None, None)}
        items, _ = ma.gather(["magic"])
        self.assertEqual([(it["product_id"], it["page_title"], it["untitled"]) for it in items],
                         [(6, None, True), (5, None, True), (4, None, True)])
        saved = ma.read_page
        pages = {600: ("Card 6 [Foil] #6", {6}), 500: (None, None), 400: ("Card 4 #4", {99})}
        asked = []
        ma.read_page = lambda pc: asked.append(pc) or pages[pc]
        try:
            out = ma.fill_titles(items)
            self.assertEqual([(it["product_id"], it["page_title"], it["lists_ours"]) for it in out],
                             [(6, "Card 6 [Foil] #6", True), (4, "Card 4 #4", False)])
            asked.clear()
            fresh, _ = ma.gather(["magic"])
            self.assertEqual(len(ma.fill_titles(fresh, limit=1)), 1)     # the rest wait
            self.assertEqual(asked, [600])
        finally:
            ma.read_page = saved

    def test_a_titled_link_is_not_read(self):
        items, _ = ma.gather(["magic"])
        saved = ma.read_page
        ma.read_page = lambda pc: self.fail("read a page that has a title")
        try:
            self.assertEqual(len(ma.fill_titles(items)), 3)
        finally:
            ma.read_page = saved


class Run(Queue):
    """main() with the call replaced: what a night prints and writes."""

    def run_main(self, reply, argv=()):
        saved = (ma.ask, ma._find_cli, sys.argv)
        ma._find_cli = lambda: "claude"
        ma.ask = (lambda cli, prompt: reply(prompt)) if callable(reply) else (lambda cli, prompt: reply)
        sys.argv = ["match_review_auto.py", "--games", "magic", *argv]
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                ma.main()
        finally:
            ma.ask, ma._find_cli, sys.argv = saved
        return buf.getvalue()

    def test_a_night(self):
        mr.append_reviewed([["magic", 1, 100, "baseline", "t"]])
        self.suggestions([("magic", 51, 510, ma.HOLD_PREFIX + "only the foil page is listed")])
        answer = json.dumps({"verdicts": [{"id": 1, "verdict": "confirm", "reason": "same"},
                                          {"id": 2, "verdict": "doubt", "reason": "foil page"},
                                          {"id": 3, "verdict": "drop", "reason": "foil page"}]})

        def reply(prompt):
            # one game, so one call: the two links, then the suggestion
            self.assertEqual(prompt.count('"our_card"'), 3)
            return answer, None
        out = self.run_main(reply)
        self.assertIn("card links: 1 confirmed, 1 doubted; suggestions: 0 linked, 1 dropped, 0 unsure; "
                      "0 left for the next run", out)
        self.assertEqual(mr.load_reviewed()[("magic", 3)], 300)
        self.assertNotIn(("magic", 2), mr.load_reviewed())
        self.assertEqual(self.read(mr.SUGGEST_CSV), [])
        self.assertIn("doubt", out)
        self.assertNotIn("confirm  ", out)          # a plain yes is counted, not listed

    def test_a_failed_call_changes_nothing(self):
        out = self.run_main((None, "exit 1: Not logged in"))
        self.assertIn("the Claude call failed (exit 1: Not logged in); 3 item(s) wait", out)
        self.assertIn("0 confirmed", out)
        self.assertIn("3 left for the next run", out)
        self.assertFalse(os.path.exists(mr.REVIEWED_CSV))
        self.assertFalse(os.path.exists(ma.LEDGER_CSV))

    def test_an_answer_that_is_not_json(self):
        out = self.run_main(("Sure, they all look fine.", None))
        self.assertIn("no usable answer for 3 item(s)", out)
        self.assertFalse(os.path.exists(mr.REVIEWED_CSV))

    def test_out_of_time_asks_nothing(self):
        called = []
        out = self.run_main(lambda prompt: called.append(1) or ("{}", None), ["--max-minutes", "-1"])
        self.assertEqual(called, [])
        self.assertIn("3 left for the next run", out)

    def test_nothing_waiting(self):
        mr.append_reviewed([["magic", p, self.linked[p][0], "baseline", "t"] for p in self.linked])
        self.assertIn("card links: nothing to review", self.run_main(("{}", None)))

    def test_dry_run(self):
        answer = json.dumps({"verdicts": [{"id": n, "verdict": "confirm", "reason": "same"} for n in (1, 2, 3)]})
        out = self.run_main((answer, None), ["--dry-run"])
        self.assertIn("3 confirmed", out)
        self.assertIn("DRY RUN", out)
        self.assertFalse(os.path.exists(mr.REVIEWED_CSV))


if __name__ == "__main__":
    unittest.main()
