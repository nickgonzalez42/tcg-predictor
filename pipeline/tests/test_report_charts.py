"""Charts and pictures in reports and articles (2026-12-01): a second, narrow
drawing of each chart for phones, dates a reader would write, and a hero
headline that keeps to its measured width in any font."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import game_articles as ga
import market_report as mr
import report_pages as rp
import type_articles as ta
from report_thumbnail import render_svg

DATES = ["2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01"]
SERIES = [("Rare Pull cards", [0.0, 4.0, -3.2, -11.9], "#ffcb05"),
          ("Other $20+ cards", [0.0, -2.0, -9.0, -20.5], "#8b96ad")]


def sizes(svg):
    return [float(x) for x in re.findall(r"font-size='([\d.]+)'", svg)]


def split(twin):
    """(wide svg, narrow svg) out of a phone_twin string."""
    m = re.match(r"(<svg.*?</svg>)<template class='report-narrow'>(<svg.*?</svg>)</template>$", twin, re.S)
    assert m, twin[:200]
    return m.group(1), m.group(2)


class Twin(unittest.TestCase):
    def test_line_chart_is_drawn_twice(self):
        wide, narrow = split(mr.line_chart(DATES, SERIES, title="Digimon Rare Pull cards: price index since Oct 2025"))
        self.assertIn("class='report-chart report-chart--wide'", wide)
        self.assertIn("viewBox='0 0 640 ", wide)
        self.assertIn(f"viewBox='0 0 {mr.NARROW_W} ", narrow)
        self.assertNotIn("report-chart--wide", narrow)

    def test_the_wide_drawing_is_the_one_we_had(self):
        wide, _ = split(mr.line_chart(DATES, SERIES, title="T"))
        self.assertEqual(wide.replace(" report-chart--wide", ""), mr._line_chart(DATES, SERIES, title="T"))
        rows = [("Pokemon", 1.2, "12,000 cards"), ("Star Wars Unlimited", -2.1, "900 cards")]
        wide, _ = split(mr.bar_chart(rows, title="Median move by game"))
        self.assertEqual(wide.replace(" report-chart--wide", ""), mr._bar_chart(rows, title="Median move by game"))

    def test_narrow_type_is_legible_on_a_phone(self):
        # a 360-unit drawing on a 358 px column: type of 11 units is about 11 px
        for twin in (mr.line_chart(DATES, SERIES, title="A title that is long enough to need a second line on a phone"),
                     mr.bar_chart([("A very long set name that will not fit beside its value", 12.3, "1,234 cards")],
                                  title="Median move by set"),
                     ta.history_chart(list(zip(DATES, [10.0, 12.0, 11.0, 14.0])), 14.0, {"1m": 2.0, "6m": 5.0, "12m": -3.0}, "Card")):
            _wide, narrow = split(twin)
            self.assertGreaterEqual(min(sizes(narrow)), 11)

    def test_narrow_line_chart_names_every_series_with_its_close(self):
        _wide, narrow = split(mr.line_chart(DATES, SERIES))
        self.assertIn(">Rare Pull cards -11.9%<", narrow)
        self.assertIn(">Other $20+ cards -20.5%<", narrow)

    def test_narrow_labels_start_inside_the_drawing(self):
        _wide, narrow = split(mr.line_chart(DATES, SERIES, title="T"))
        for x, anchor in re.findall(r"<text x='([\d.]+)'[^>]*?(?:text-anchor='(\w+)')?[^>]*>", narrow):
            self.assertGreaterEqual(float(x), 0)
            self.assertLessEqual(float(x), mr.NARROW_W)

    def test_empty_chart_stays_empty(self):
        self.assertEqual(mr.line_chart(DATES, [("x", [None] * 4, "#fff")]), "")
        self.assertEqual(mr.bar_chart([]), "")

    def test_static_page_opens_the_template(self):
        body = "<p>a</p>" + mr.line_chart(DATES, SERIES)
        out = rp.narrow_charts(body)
        self.assertNotIn("<template", out)
        self.assertEqual(out.count("<div class='report-narrow'>"), 1)
        self.assertEqual(out.count("<svg"), 2)
        # the opening section's end is still found with the extra drawing in the way
        spliced = rp.after_opening(out + "<h2>Next</h2><p>b</p>", "<aside>x</aside>")
        self.assertIn("</div><aside>x</aside><h2>Next</h2>", spliced)

    def test_compare_chart_twin(self):
        entry = {"cards": [{"set": "Old Set", "_path": [(0, 0.0), (30, -10.0)], "next_1m_pct": -5.0,
                            "next_6m_pct": None, "next_12m_pct": None}],
                 "own_path": [(0, 50.0), (30, 40.0)]}
        wide, narrow = split(ga.compare_chart(entry, 30, 40.0, {"1m": 3.0, "6m": 8.0, "12m": 12.0}))
        self.assertIn("today · day 30", wide)
        self.assertIn(">today<", narrow)
        self.assertIn("class='report-compare-chart report-chart--wide'", wide)


class Dates(unittest.TestCase):
    def test_a_date_as_a_reader_writes_it(self):
        self.assertEqual(mr.day_label("2026-11-20"), "Nov 20, 2026")
        self.assertEqual(mr.day_label("2025-04-05T00:00:00"), "Apr 5, 2025")
        self.assertEqual(mr.day_label(None), "")
        self.assertEqual(mr.day_label("soon"), "soon")

    def test_written_text_never_carries_a_stored_date(self):
        import article_editorial as ae
        self.assertEqual(ae._style("Wing Gundam at $9,999.00, last sold 2026-06-01; it rose 3.2 percent."),
                         "Wing Gundam at $9,999.00, last sold June 1, 2026; it rose 3.2 percent.")
        self.assertEqual(ae._style("Card 2026-13-45 stays."), "Card 2026-13-45 stays.")      # not a date

    def test_window_line(self):
        self.assertEqual(ga.window_line({"start": "2026-11-20", "end": "2026-11-27"}),
                         " Price window: Nov 20, 2026 to Nov 27, 2026, ungraded market prices.")


class Hero(unittest.TestCase):
    def test_headline_lines_carry_their_measured_width(self):
        svg = render_svg("type", "Digimon Rare Pull cards", "November 30, 2026",
                         stats=[("62", "priced cards", None), ("$85", "median price", None)])
        lines = re.findall(r'<text x="64" y="\d+" font-family="[^"]+" font-weight="900" font-size="(\d+)" '
                           r'textLength="(\d+)" lengthAdjust="spacingAndGlyphs"', svg)
        self.assertTrue(lines)
        for _size, width in lines:
            self.assertLessEqual(int(width), 640)     # the column the headline is wrapped to
            self.assertGreater(int(width), 0)
        # the stat figures too
        self.assertEqual(svg.count('font-size="46" textLength="'), 2)



class LineEnds(unittest.TestCase):
    """The chart beside a table prints each line's close; the table now carries that figure."""

    def test_rows_get_the_figure_their_line_ends_on(self):
        rows = [{"set": "Vivid Voltage", "median_move_pct": -3.1}, {"set": "No Line", "median_move_pct": 1.0}]
        ga.line_ends(rows, "set", [("Vivid Voltage", [0.0, -1.2, -3.84, None])])
        self.assertEqual(rows[0]["average_move_pct"], -3.8)
        self.assertEqual(ga.avg_cell(rows[0]), "-3.8%")
        self.assertIsNone(rows[1]["average_move_pct"])
        self.assertEqual(ga.avg_cell(rows[1]), "–")

    def test_the_writer_is_told_there_are_two_figures(self):
        for sections, key in ((ga.GAME_SECTIONS, "sets"), (ga.SET_SECTIONS, "rarity"), (ga.RECENT_SECTIONS, "products")):
            self.assertIn("average_move_pct", dict(sections)[key])


class HeroStats(unittest.TestCase):
    """A picture's stats must be believable: one read "143215800% INSIDE THE RANGE" for a month."""

    def test_the_fault_that_shipped(self):
        from report_thumbnail import stat_faults
        bad = [["3,836,970", "forecasts checked", None], ["143215800%", "inside the range", "up"],
               ["±9.3%", "typical miss", None]]
        faults = stat_faults(bad)
        self.assertEqual(len(faults), 1)
        self.assertIn("143215800% inside the range", faults[0])

    def test_real_stats_pass(self):
        from report_thumbnail import stat_faults
        self.assertEqual(stat_faults([["11,036,966", "forecasts checked", None], ["80%", "inside the range", "up"],
                                      ["64%", "direction right", "up"], ["±11.2%", "typical miss", None],
                                      ["+252.0%", "past year", "up"], ["$85", "median price", None],
                                      ["-36.3%", "since Sep 2025", "down"]]), [])

    def test_empty_and_absurd(self):
        from report_thumbnail import stat_faults
        self.assertEqual(len(stat_faults([["", "priced cards", None], ["101%", "direction right", "up"],
                                          ["+12000.0%", "past year", "up"]])), 3)


if __name__ == "__main__":
    unittest.main()
