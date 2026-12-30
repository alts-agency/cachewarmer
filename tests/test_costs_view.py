"""The costs view of the window: a click on `Costs` turns it to what each folder spent and what warming saved."""
import sys
import tkinter as tk
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import font as tkfont
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import tray      # noqa: E402
import test_window  # noqa: E402
from test_tray import DESKTOP, LAPTOP, NOW, SGT, Manual, row  # noqa: E402

YESTERDAY = (NOW - timedelta(days=1)).date().isoformat()
DASH = "\u2013"
NONE = (DASH, DASH)                                          # the tokens of a machine that tells none
OPUS, SONNET, HAIKU, GPT = "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "gpt-6.1-sol"
MINE = [("bedrock", 52.01, 7.80), ("marketwatch", 46.42, -0.78), (None, 0.28, 0)]
OTHERS = [("N2B", 8.77, 4.86)]


def told(machine, rows, date=YESTERDAY):
    """A machine's answer to `costs`, as the version before `models` gives it, with other days around the one asked for."""
    days = [{"date": "2026-11-26", "rows": None}, {"date": date, "rows": None if rows is None else [
        dict(zip(("name", "spent", "saved"), one)) for one in rows]}]
    days.append({"date": "2026-12-02", "rows": [{"name": "today", "spent": 999.0, "saved": 99.0}]})
    return {"machine": machine, "at": NOW.isoformat(), "days": days}


def used(name, saved, *models):
    """A row of `costs`; `models`: (model, read, written, spent) of each."""
    return {"name": name, "spent": round(sum(one[3] for one in models), 6), "saved": saved,
            "models": [dict(zip(("model", "read", "written", "spent"), one)) for one in models]}


def says(machine, *rows, date=YESTERDAY):
    """A machine's answer to `costs` with these rows on one day."""
    return {"machine": machine, "at": NOW.isoformat(), "days": [{"date": date, "rows": list(rows)}]}


WIDEST = used("schoolgardencalendar", -1234.56, (GPT, 342_900_000, 26_900_000, 1234.56), (None, 0, 999, 0.0))


def below(*frames):
    found = list(frames)
    for widget in found:
        found += widget.winfo_children()
    return [w for w in found if isinstance(w, tk.Label) and w.cget("text")]


class View(unittest.TestCase):
    """The window of test_window.py, without running its tests here again."""

    end, loaded, buttons, press = (test_window.Screen.end, test_window.Screen.loaded, test_window.Screen.buttons,
                                   test_window.Screen.press)

    def setUp(self):
        test_window.Screen.setUp(self)
        self.laptop.costs, self.desktop.costs = told("laptop", MINE), told("desktop", OTHERS)
        self.laptop.saved, self.desktop.saved = LAPTOP, DESKTOP
        self.loaded()

    def beside(self):
        """The window open, as only then Tk lays it out, but beside the screen."""
        self.root.overrideredirect(True)
        self.root.geometry("+-5000+0")
        self.root.deiconify()
        self.root.update()

    def all(self):
        return [w.cget("text") for w in below(self.window.top, self.window.list, self.window.foot)]

    def table(self):
        return [w.cget("text") for w in below(self.window.list)]

    def lines(self):
        """The rows by their lines: the words of each strip."""
        return [[w.cget("text") for w in below(strip)] for strip in self.window.list.winfo_children()]

    def head(self):
        return below(self.window.top)[0].cget("text")

    def period(self):
        return self.window.turns["period"].cget("text").removesuffix(f"  {tray.CHEVRON}")

    def choose(self, period):
        """Its button, then the line of its menu."""
        with mock.patch.object(self.window.period_menu, "tk_popup") as popup:
            self.press(self.window.turns["period"])
        popup.assert_called_once()
        self.assertEqual(self.window.period.get(), self.period())       # the one shown is marked
        self.window.period_menu.invoke(period)

    def total(self):
        """The words of the row `Total`; none where it is not there."""
        words = [w.cget("text") for w in below(self.window.foot)]
        first = next((i for i, text in enumerate(words) if text.startswith("Total")), None)
        return [] if first is None else words[first:first + 5]

    def turn(self):
        self.press(self.window.turns["turn"])

    def settle(self):
        test_window.Screen.settle(self)
        self.window.render()

    def click(self):
        self.turn()
        self.settle()

    def escape(self):
        self.root.focus_force()
        self.root.update()
        self.root.event_generate("<Escape>")
        self.root.update()

    def asked(self):
        return [sum(call == ("costs",) for call in machine.calls) for machine in (self.laptop, self.desktop)]

    def minute(self):
        self.tray.minute()
        self.settle()

    def apart(self, scale, high_enough=True):
        """No label is narrower or lower than its words, and none lies on another."""
        self.root.update()
        boxes = []
        for w in below(self.window.top, self.window.list, self.window.foot):
            self.assertGreaterEqual(w.winfo_width(), w.winfo_reqwidth(), (scale, w.cget("text")))
            high = self.root.tk.call("font", "metrics", w.cget("font"), "-linespace")
            if high_enough:
                self.assertGreaterEqual(w.winfo_height(), high, (scale, w.cget("text")))
            boxes.append((w.winfo_rootx(), w.winfo_rooty(), w.winfo_rootx() + w.winfo_width(),
                          w.winfo_rooty() + w.winfo_height(), w.cget("text")))
            self.assertLessEqual(boxes[-1][2], self.root.winfo_rootx() + self.window.px(600), boxes[-1])
        for i, a in enumerate(boxes):
            for b in boxes[:i]:
                self.assertFalse(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3], (scale, a, b))

    def places(self):
        """Where the head, each line and the total have their columns: (where the models start, where the four others end)."""
        left, models, ends = self.root.winfo_rootx(), set(), []
        head = next(w.master for w in below(self.window.top) if w.cget("text") == "Session")
        total = next(w.master for w in below(self.window.foot) if w.cget("text").startswith("Total"))
        for strip in (head, *self.window.list.winfo_children(), total):
            labels = below(strip)
            right = [w for w in labels if w.place_info()["anchor"] == "ne"]
            if right:                                        # else the strip of a machine
                ends.append([w.winfo_rootx() - left + w.winfo_width() for w in right])
                models |= {w.winfo_rootx() - left for w in labels[:-len(right)][-1:] if strip is not total}
        self.assertEqual((len(models), len(ends[0]), ends[-1]), (1, 4, ends[0]))
        self.assertTrue(all(one in (ends[0], ends[0][:3]) for one in ends), ends)
        return [*models, *ends[0]]


class Shown(View):
    def test_the_view_of_two_machines(self):
        self.turn()
        self.assertEqual((self.head(), self.table(), self.total()), ("Loading…", [], []))
        self.settle()
        self.assertEqual(self.head(), "Warming saved $11.88")
        self.assertEqual(self.period(), "Yesterday")
        self.assertEqual(self.total(), ["Total", *NONE, "$107.48", "$11.88"])
        self.assertTrue(set(tray.COSTS_SAID) <= set(self.all()))
        self.assertFalse(self.buttons("Pause all"))
        by_strip = {text: [w.cget("text") for w in below(strip)] for strip in self.window.list.winfo_children()
                    for text in [w.cget("text") for w in below(strip)][:1]}
        self.assertEqual(list(by_strip.values()), [
            ["Laptop"], ["bedrock", *NONE, "$52.01", "$7.80"], ["marketwatch", *NONE, "$46.42", "-$0.78"],
            ["others", *NONE, "$0.28", DASH],
            ["Desktop"], ["N2B", *NONE, "$8.77", "$4.86"]])
        colours = {w.cget("text"): w["fg"] for w in below(self.window.list)}
        self.assertEqual([colours[text] for text in ("$52.01", "$7.80", "-$0.78", "others", "$0.28", DASH)],
                         [tray.TEXT, tray.ACCENT, tray.WARN, tray.MUTED, tray.MUTED, tray.MUTED])

    def test_names_what_was_saved_and_the_total_stand_out(self):
        self.click()
        font = self.window.font
        type_of = {w.cget("text"): (str(w.cget("font")), w["fg"]) for w in below(self.window.foot, self.window.list)}
        for words, size, semi, colour in (
                ("bedrock", 14, True, tray.TEXT), ("$52.01", 13, False, tray.TEXT), ("$7.80", 13, True, tray.ACCENT),
                ("-$0.78", 13, True, tray.WARN), ("others", 14, False, tray.MUTED), ("$0.28", 13, False, tray.MUTED),
                (DASH, 13, False, tray.MUTED), ("Total", 14, True, tray.TEXT), ("$107.48", 14, True, tray.TEXT),
                ("$11.88", 14, True, tray.ACCENT), *((line, 13, False, tray.TEXT) for line in tray.COSTS_SAID)):
            as_tk_says_it = str(tk.Label(self.root, font=font(size, semi)).cget("font"))
            self.assertEqual(type_of[words], (as_tk_says_it, colour), words)
        total = next(w for w in below(self.window.foot) if w.cget("text") == "Total").master
        line = next(w for w in total.winfo_children() if not isinstance(w, tk.Label))
        self.assertEqual((total["bg"], line["bg"], line.place_info()["y"]), (tray.BG, tray.TEXT, "0"))

    def test_the_total_is_the_sum_of_the_cents_shown(self):
        self.desktop.costs = told("desktop", [])
        for usd, shown, total in ((1.004, "$1.00", "$2.00"), (1.006, "$1.01", "$2.02"), (1234.56, "$1,234.56", "$2,469.12"),
                                  (-0.004, "$0.00", "$0.00")):
            self.laptop.costs = told("laptop", [("a", abs(usd), usd), ("b", abs(usd), usd)])
            self.click()
            dash = usd == -0.004
            self.assertEqual(sorted(self.table()), sorted(["Laptop", "Desktop", "a", "b", *NONE * 2, shown, shown,
                                                           *[DASH if dash else shown] * 2]))
            self.assertEqual((self.total(), self.head()), (["Total", *NONE, total, DASH if dash else total],
                                                           f"Warming saved {total}"))
            self.turn()

    def test_sessions_and_escape_give_the_list_back(self):
        self.beside()
        before = self.all()
        self.click()
        self.assertNotEqual(self.all(), before)
        self.turn()
        self.assertEqual(self.all(), before)
        self.click()
        self.escape()
        self.assertEqual((self.all(), self.root.state()), (before, "normal"))
        self.escape()
        self.assertEqual(self.root.state(), "withdrawn")

    def test_a_closed_window_opens_on_the_list(self):
        self.beside()
        before = self.all()
        self.click()
        self.root.tk.call(self.root.protocol("WM_DELETE_WINDOW"))
        self.assertEqual(self.root.state(), "withdrawn")
        self.minute()
        self.assertEqual(self.asked(), [1, 1])
        with mock.patch.object(self.window, "work_area", lambda: [-6000, 0, -5000, 900]), \
                mock.patch.object(self.root, "focus_force"):
            self.window.open()
        self.settle()
        self.assertEqual((self.all(), self.asked()), (before, [1, 1]))

    def test_the_focus_goes_with_the_button_and_stays_over_a_redraw(self):
        self.beside()
        self.root.focus_force()
        self.window.turns["turn"].focus_set()
        self.root.update()
        self.window.turns["turn"].event_generate("<Return>")
        self.settle()
        self.root.update()
        button = self.window.turns["turn"]
        self.assertEqual((button.cget("text"), self.root.focus_get()), ("Sessions", button))

    def test_only_the_rows_scroll(self):
        self.laptop.costs = told("laptop", [(f"s{number}", 1.0, 0.5) for number in range(60)])
        with mock.patch.object(self.window, "work_area", lambda: [0, 0, 1000, self.window.px(700)]):
            self.beside()
            self.click()
            self.root.update()
            high = self.root.winfo_height()
            self.assertLessEqual(high, self.window.px(700))
            foot = self.window.foot
            self.assertTrue(self.window.bar.winfo_manager())
            self.assertEqual(foot.winfo_height(), foot.winfo_reqheight())
            labels = below(foot)
            self.assertEqual(len(labels), 9)
            for label in labels:
                end = label.winfo_rooty() - self.root.winfo_rooty() + label.winfo_height()
                self.assertLessEqual(end, high, label.cget("text"))
            self.assertGreaterEqual(foot.winfo_y(), self.window.holder.winfo_y() + self.window.holder.winfo_height())
            place = [label.winfo_rooty() for label in labels]
            self.window.scroll(20)
            self.root.update()
            self.assertGreater(self.window.canvas.yview()[0], 0)
            self.assertEqual([label.winfo_rooty() for label in labels], place)
            self.settle()                                    # nothing new: it stays where it was scrolled to
            self.assertGreater(self.window.canvas.yview()[0], 0)
            self.turn()
            self.assertEqual(self.window.canvas.yview()[0], 0)

    def test_nothing_overlaps_or_is_cut_at_any_scale(self):
        big = [("schoolgardencalendar", 1234.56, 1234.56), ("marketwatch", 46.42, -1234.56), (None, 0.28, 0)]
        for scale in (1, 1.5):
            for child in self.root.winfo_children():
                child.destroy()
            self.root.tk.call("tk", "scaling", scale * 96 / 72)
            self.window = self.tray.window = tray.Window(self.root, self.model)
            self.laptop.rows, self.desktop.saved = [row("schoolgardencalendar")], None
            self.laptop.costs = told("laptop", big)
            self.loaded()
            self.beside()
            self.assertIn("Yesterday: warming saved $66.90, laptop only", self.all())
            words, button = below(self.window.foot)
            self.assertLess(words.winfo_x() + words.winfo_width(), button.winfo_x())
            for desktop in (told("desktop", OTHERS), None):
                self.desktop.costs = desktop
                self.click()
                self.assertIn("schoolgardencalendar", self.table())
                self.apart(scale)
                for x, head in ((510, "Spent"), (584, "Saved")):
                    ends = {w.winfo_rootx() - self.root.winfo_rootx() + w.winfo_width()
                            for w in below(self.window.top, self.window.list, self.window.foot)
                            if w.cget("text") in (head, "$1,234.56")}
                    self.assertTrue(any(abs(end - self.window.px(x)) <= 1 for end in ends), (scale, head, ends))
                self.turn()


class Models(View):
    """A line for each model of a folder."""

    def test_each_model_has_a_line_the_dearest_first_and_the_total_is_that_of_both_machines(self):
        self.laptop.costs = says("laptop", used("bedrock", 0.58, (SONNET, 0, 1_300_000, 10.25), (OPUS, 300_700_000, 3_400_000, 120.50)),
                                 used("bay", 0, (OPUS, 26_900_000, 70_600, 2.123)), used(None, -0.2, (HAIKU, 999, 0, 0.28)))
        self.desktop.costs = told("desktop", OTHERS)         # the version before: it is in the sums of the dollars
        self.click()
        self.assertEqual(self.lines(), [
            ["Laptop"], ["bedrock", "Opus 5.6", "301M", "3.4M", "$120.50", "$0.58"], ["Sonnet 5.6", DASH, "1.3M", "$10.25"],
            ["bay", "Opus 5.6", "26.9M", "71k", "$2.12", DASH], ["others", "Haiku 5.5", "<1k", DASH, "$0.28", "-$0.20"],
            ["Desktop"], ["N2B", *NONE, "$8.77", "$4.86"]])
        self.assertEqual(self.total(), ["Total", "328M", "4.8M", "$141.92", "$5.24"])
        self.assertEqual(self.head(), "Warming saved $5.24")
        words = [w.cget("text") for w in below(self.window.foot)]
        self.assertEqual(words[:4], [
            "Cache read: tokens the model had seen before, cheap. Cache written: new ones, dear.",
            "The rest of Spent is what it answered and what was not cached.",
            "Saved: the cold start you or an agent did not pay on coming back, less the pings.", "Sessions"])
        colours = {w.cget("text"): w["fg"] for w in below(self.window.list)}
        self.assertEqual({text for text, colour in colours.items() if colour == tray.MUTED}, {
            "Laptop", "Desktop", "301M", "3.4M", "1.3M", "26.9M", "71k", "others", "Haiku 5.5", "<1k", "$0.28", DASH})

    def test_what_names_no_model_is_last_whatever_it_cost(self):
        self.laptop.costs = says("laptop", used("bay", 1.0, (None, 0, 520_000, 9.0), (SONNET, 1000, 1000, 1.0), (GPT, 1000, 1000, 1.0)),
                                 used("sea", 0, (None, None, None, 2.0)))
        self.click()
        self.assertEqual(self.lines()[1:5], [["bay", "Sonnet 5.6", "1k", "1k", "$1.00", "$1.00"], [GPT, "1k", "1k", "$1.00"],
                                             ["not named", DASH, "0.5M", "$9.00"], ["sea", "not named", *NONE, "$2.00", DASH]])
        colours = {w.cget("text"): w["fg"] for w in below(self.window.list)}
        self.assertEqual((colours["not named"], colours[GPT], colours["$9.00"]), (tray.MUTED, tray.TEXT, tray.TEXT))

    def test_the_total_adds_up_the_cents_of_the_lines(self):
        self.laptop.costs = says("laptop", used("bay", 0, (OPUS, 600, 0, 1.004), (SONNET, 600, 0, 1.004)))
        self.desktop.costs = says("desktop")
        self.click()
        self.assertEqual([line[-2 if len(line) > 4 else -1] for line in self.lines()[1:3]], ["$1.00", "$1.00"])
        self.assertEqual(self.total(), ["Total", "1k", DASH, "$2.00", DASH])        # the tokens whole, then shortened

    def test_a_model_is_one_line_over_the_days_of_the_period(self):
        first, last = (used("bay", 1.0, (OPUS, 60_000, 10, usd), *more) for usd, more in (
            (10.004, [(SONNET, 0, 5, 9.0)]), (5.004, [(HAIKU, 0, 5, 9.5), (None, 0, 1, 0.1)])))
        rows = [[first], [last], [{"name": "Bay", "spent": 0, "saved": -0.2, "models": []}]]
        self.laptop.costs = {**says("laptop"), "days": [{"date": (NOW - timedelta(days=2 - ago)).date().isoformat(), "rows": rows[ago]}
                                                        for ago in range(3)]}
        self.desktop.costs = {**self.laptop.costs, "days": [{**day, "rows": []} for day in self.laptop.costs["days"]]}
        self.click()
        self.choose("Today")
        self.assertEqual(self.lines()[1], ["Bay", *NONE, "$0.00", "-$0.20"])
        self.assertEqual(self.total(), ["Total", *NONE, "$0.00", "-$0.20"])
        self.choose("Last 7 days")
        self.assertEqual(self.lines()[1:5], [["Bay", "Opus 5.6", "0.1M", "<1k", "$15.01", "$1.80"], ["Haiku 5.5", DASH, "<1k", "$9.50"],
                                             ["Sonnet 5.6", DASH, "<1k", "$9.00"], ["not named", DASH, "<1k", "$0.10"]])

    def test_tokens_in_words(self):
        for tokens, words in ((342_900_000, "343M"), (99_500_000, "100M"), (99_499_999, "99.5M"), (26_900_000, "26.9M"), (99_500, "0.1M"),
                              (99_499, "99k"), (99_400, "99k"), (70_600, "71k"), (1000, "1k"), (999, "<1k"), (1, "<1k"), (0, DASH)):
            self.assertEqual(tray.tokens_text(tokens), words, tokens)

    def test_a_folder_reads_as_one_and_16_of_them_scroll_between_head_and_foot(self):
        one, two = (OPUS, 1000, 1000, 2.0), (SONNET, 0, 1000, 1.0)
        self.laptop.costs = says("laptop", used("three", 0, (HAIKU, 1, 1, 9.0), one, two), used("single", 0, one),
                                 *(used(f"s{number}", 0.5, one, two) for number in range(14)))
        self.desktop.costs = says("desktop")
        with mock.patch.object(self.window, "work_area", lambda: [0, 0, 1000, self.window.px(700)]):
            self.beside()
            self.click()
            self.root.update()
            strips = self.window.list.winfo_children()
            seen = [(round(strip.winfo_height() / self.window.scale), int(below(strip)[0].place_info()["y"]) / self.window.scale,
                     sum(type(child) is tk.Frame for child in strip.winfo_children())) for strip in strips[1:8]]
            self.assertEqual([(high, round(top), rules) for high, top, rules in seen], [
                (24, 4, 0), (20, 0, 0), (24, 0, 0), (24, 4, 1), (24, 0, 0), (24, 4, 1), (24, 0, 0)])
            self.assertEqual([strip.winfo_height() for strip, words in zip(strips, self.lines()) if words[0] == "single"], [self.window.px(28)])
            self.assertTrue(self.window.bar.winfo_manager())
            high, still = self.root.winfo_height(), below(self.window.top, self.window.foot)
            self.assertLessEqual(high, self.window.px(700))
            places = [label.winfo_rooty() - self.root.winfo_rooty() for label in still]
            self.assertTrue(all(0 <= y and y + label.winfo_height() <= high for y, label in zip(places, still)))
            self.window.scroll(20)
            self.root.update()
            self.assertGreater(self.window.canvas.yview()[0], 0)
            self.assertEqual([label.winfo_rooty() - self.root.winfo_rooty() for label in still], places)

    @unittest.skipUnless(sys.platform == "win32", "the places are made for Windows' font")
    def test_with_windows_font_each_column_is_as_designed(self):
        for scale in (1, 1.5):
            for child in self.root.winfo_children():
                child.destroy()
            self.root.tk.call("tk", "scaling", scale * 96 / 72)
            with mock.patch.object(self.root, "winfo_fpixels", lambda distance: 96.0 * scale):
                self.window = self.tray.window = tray.Window(self.root, self.model)
            self.laptop.costs, self.desktop.costs = says("laptop", WIDEST), None
            self.beside()
            self.click()
            self.assertEqual(self.lines()[1:3], [["schoolgardencalendar", GPT, "343M", "26.9M", "$1,234.56", "-$1,234.56"],
                                                 ["not named", DASH, "<1k", "$0.00"]])
            self.assertEqual(self.total(), ["Total, laptop only", "343M", "26.9M", "$1,234.56", "-$1,234.56"])
            self.apart(scale)
            self.assertEqual(self.places(), [self.window.px(x) for x in (204, 344, 430, 510, 584)])
            fonts = {str(w.cget("font")) for w in below(self.window.foot) if w.cget("text") in tray.COSTS_SAID}
            self.assertEqual(fonts, {str(tk.Label(self.root, font=self.window.font(13)).cget("font"))})
            self.turn()


NOW26 = datetime(2026, 12, 26, 15, 0, tzinfo=SGT)
WEEK = {"desktop": [[], [], None, None, None, [("N2B", 1.0, 0.5)], [("N2B", 2.0, 0.25)]],
        "laptop": [[], [], None, None, None, [("bedrock", 10.004, 1.0), ("zoo", 11.0, 0), (None, 90.0, 0)],
                   [("Bedrock", 5.004, -0.25), ("late", 0.5, -0.1), (None, 1.0, 0.1)]]}


def week(machine, days, now=NOW26):
    """Its answer: the rows of the 7 days up to `now`, today last."""
    return {"machine": machine, "at": now.isoformat(), "days": [
        {"date": (now - timedelta(days=6 - index)).date().isoformat(), "rows": None if rows is None else [
            dict(zip(("name", "spent", "saved"), one)) for one in rows]} for index, rows in enumerate(days)]}


class Periods(View):
    def setUp(self):
        super().setUp()
        self.clock = NOW26
        self.told(**WEEK)

    def told(self, laptop, desktop):
        self.laptop.costs, self.desktop.costs = week("laptop", laptop), desktop and week("desktop", desktop)

    def shown(self, period):
        self.choose(period)
        self.assertEqual(self.period(), period)
        return self.head(), self.table(), self.total()

    def test_each_period_shows_its_days_and_asks_nobody(self):
        self.click()
        yesterday = ("Warming saved $1.50", ["Laptop", "zoo", *NONE, "$11.00", DASH, "bedrock", *NONE, "$10.00", "$1.00", "others", *NONE,
                                             "$90.00", DASH, "Desktop", "N2B", *NONE, "$1.00", "$0.50"], ["Total", *NONE, "$112.00", "$1.50"])
        self.assertEqual((self.period(), self.head(), self.table(), self.total()), ("Yesterday", *yesterday))
        calls = list(self.laptop.calls), list(self.desktop.calls)
        self.assertEqual(self.shown("Today"), ("Warming saved $0.00", [
            "Laptop", "Bedrock", *NONE, "$5.00", "-$0.25", "late", *NONE, "$0.50", "-$0.10", "others", *NONE, "$1.00", "$0.10",
            "Desktop", "N2B", *NONE, "$2.00", "$0.25"], ["Total", *NONE, "$8.50", DASH]))
        self.assertEqual(self.shown("Last 7 days"), ("Warming saved $1.50 since 25 Dec", [      # 10.004 + 5.004: added, then rounded
            "Laptop", "Bedrock", *NONE, "$15.01", "$0.75", "zoo", *NONE, "$11.00", DASH, "late", *NONE, "$0.50", "-$0.10",
            "others", *NONE, "$91.00", "$0.10",
            "Desktop", "N2B", *NONE, "$3.00", "$0.75"], ["Total since 25 Dec", *NONE, "$120.51", "$1.50"]))
        self.assertEqual(self.shown("Yesterday"), yesterday)
        self.assertEqual((self.laptop.calls, self.desktop.calls), calls)
        self.assertFalse(any(data["pending"] for data in self.model.data.values()))
        self.choose("Last 7 days")
        self.turn()
        self.assertNotIn("period", self.window.turns)
        self.click()
        self.assertEqual(self.period(), "Yesterday")

    def test_the_minute_and_an_answer_on_its_way_keep_the_choice(self):
        self.tray.start()
        self.settle()
        self.beside()
        self.turn()
        self.assertEqual(self.shown("Today"), ("Loading…", [], []))
        self.settle()
        self.assertEqual((self.period(), self.total()), ("Today", ["Total", *NONE, "$8.50", DASH]))
        self.minute()
        self.assertEqual((self.period(), self.total()), ("Today", ["Total", *NONE, "$8.50", DASH]))

    def test_all_machines_count_from_the_latest_first_day(self):
        self.told(WEEK["laptop"], [*WEEK["desktop"][:5], None, WEEK["desktop"][6]])
        self.click()
        self.assertEqual(self.shown("Last 7 days"), ("Warming saved $0.00 since 26 Dec", [
            "Laptop", "Bedrock", *NONE, "$5.00", "-$0.25", "late", *NONE, "$0.50", "-$0.10", "others", *NONE, "$1.00", "$0.10",
            "Desktop", "N2B", *NONE, "$2.00", "$0.25"], ["Total since 26 Dec", *NONE, "$8.50", DASH]))

    def test_none_has_a_number_and_the_button_still_works(self):
        self.told([None] * 7, [None] * 7)
        self.click()
        for period in ("Last 7 days", "Today", "Yesterday"):
            self.assertEqual(self.shown(period), ("Warming saved", ["Not measured yet."], []))

    def test_a_null_today_leaves_a_machine_no_day_of_the_week(self):
        self.told(WEEK["laptop"], [*WEEK["desktop"][:6], None])
        self.click()
        self.assertEqual(self.shown("Last 7 days")[1:], (
            ["Laptop", "Bedrock", *NONE, "$15.01", "$0.75", "zoo", *NONE, "$11.00", DASH, "late", *NONE, "$0.50", "-$0.10",
             "others", *NONE, "$91.00", "$0.10",
             "Desktop, not measured yet"], ["Total since 25 Dec, laptop only", *NONE, "$117.51", "$0.75"]))

    def test_a_quiet_today_is_a_number(self):
        full = [[("bedrock", 1.0, 0.1)]] * 7
        self.told(full, [[("N2B", 2.0, 0.2)]] * 6 + [[]])
        self.click()
        self.assertEqual(self.shown("Last 7 days"), ("Warming saved $1.90", [
            "Laptop", "bedrock", *NONE, "$7.00", "$0.70", "Desktop", "N2B", *NONE, "$12.00", "$1.20"], ["Total", *NONE, "$19.00", "$1.90"]))
        self.assertEqual(self.shown("Today"), ("Warming saved $0.10", ["Laptop", "bedrock", *NONE, "$1.00", "$0.10", "Desktop"],
                                               ["Total", *NONE, "$1.00", "$0.10"]))
        self.turn()
        self.told([*full[:6], []], [[]] * 7)
        self.click()
        self.assertEqual(self.shown("Today"), ("Warming saved $0.00", ["Laptop", "Desktop"], ["Total", *NONE, "$0.00", DASH]))

    def test_past_midnight_the_days_move_on(self):
        self.click()
        self.choose("Last 7 days")
        self.clock = NOW26 + timedelta(hours=10)
        self.window.render()
        self.assertEqual((self.period(), self.head()), ("Last 7 days", "Loading…"))
        for name, machine in (("laptop", self.laptop), ("desktop", self.desktop)):
            machine.costs = week(name, [*WEEK[name][1:6], None, []], self.clock)      # before the first check of the day
        self.model.ask_costs()
        self.settle()
        self.assertEqual((self.head(), self.total()), ("Warming saved $0.00 since 27 Dec", ["Total since 27 Dec", *NONE, "$0.00", DASH]))
        self.assertEqual(self.shown("Yesterday")[1], ["Not measured yet."])

    def test_a_choice_starts_at_the_top_and_leaves_the_focus_on_the_button(self):
        self.told([[(f"s{number}", 1.0, 0.5) for number in range(60)]] * 7, [[]] * 7)
        with mock.patch.object(self.window, "work_area", lambda: [0, 0, 1000, self.window.px(700)]):
            self.beside()
            self.click()
            self.root.update()
            self.window.scroll(20)
            self.assertGreater(self.window.canvas.yview()[0], 0)
            self.root.focus_force()
            self.window.turns["period"].focus_set()
            self.root.update()
            self.choose("Today")
            self.root.update()
            self.assertEqual((self.window.canvas.yview()[0], self.root.focus_get()), (0, self.window.turns["period"]))

    def test_since_and_laptop_only_fit_at_any_scale(self):
        long = "WMwm folder " * 5                            # 60 characters
        for scale in (1, 1.5):
            for child in self.root.winfo_children():
                child.destroy()
            self.root.tk.call("tk", "scaling", scale * 96 / 72)
            self.window = self.tray.window = tray.Window(self.root, self.model)
            self.told([[], [], None, None, None, [],
                       [("schoolgardencalendar", 1234.56, 1234.56), (long, 1234.56, -1234.56), (None, 1234.56, 1234.56)]], None)
            self.loaded()
            self.beside()
            self.click()
            head, table, total = self.shown("Last 7 days")
            name = next(words for words in table if words.startswith("WMwm"))
            self.assertTrue(name.endswith("\u2026") and long.startswith(name[:-1]), name)
            self.assertEqual((head, sorted(table), total), (
                "Warming saved $1,234.56 since 25 Dec",
                sorted(["Laptop", "schoolgardencalendar", name, "others", *NONE * 3, *["$1,234.56"] * 5, "-$1,234.56",
                        "Desktop, not reached"]),
                ["Total since 25 Dec, laptop only", *NONE, "$3,703.68", "$1,234.56"]))
            self.apart(scale)
            button = self.window.turns["period"]
            words = tkfont.Font(root=self.root, font=button.cget("font")).measure(button.cget("text"))
            self.assertLessEqual(words + self.window.px(12), self.window.px(113), scale)
            self.turn()


class Failing(View):
    def test_an_older_desktop_is_not_reached_here_and_untouched_in_the_list(self):
        self.desktop.costs = None
        before = self.all(), self.model.view()
        self.click()
        self.assertEqual(self.table()[-1], "Desktop, not reached")
        self.assertEqual((self.total(), self.head()), (["Total, laptop only", *NONE, "$98.71", "$7.02"], "Warming saved $7.02"))
        for _ in range(12):                                  # each minute for longer than rows are kept
            self.clock += timedelta(minutes=1)
            self.model.refresh()
            self.model.ask_costs()
            self.settle()
        self.tray.tick()
        self.assertEqual((self.tray.icon.notices, self.model.alerts), ([], []))
        self.turn()
        self.assertEqual((self.all(), self.model.view()), before)
        self.assertIn(("desktop", "id-desk"), self.window.switches)

    def test_a_waiting_pause_is_sent_beside_a_costs_call_and_not_settled_by_it(self):
        self.desktop.broken = True
        self.model.pause_all("09:00")
        self.settle()
        warned = self.model.view()["warnings"]
        self.assertTrue(warned)
        self.turn()
        self.assertIn(warned[0], self.all())                 # the amber line stands above the table too
        self.model.pools["desktop"].step()                   # the costs call fails
        self.model.drain()
        self.assertEqual((self.model.view()["warnings"], list(self.model.data["desktop"]["unsent"])), (warned, ["pause"]))
        self.model.ask_costs()
        self.model.retry()
        self.assertEqual([call[0] for call, _ in self.model.data["desktop"]["pending"]], ["costs", "pause"])
        self.desktop.broken = False
        self.model.pools["desktop"].step()                   # it answers: the pause is still to arrive
        self.model.drain()
        self.assertEqual(list(self.model.data["desktop"]["unsent"]), ["pause"])
        self.settle()
        self.assertTrue(self.desktop.until)

    def test_this_machine_failing(self):
        self.laptop.costs = None
        self.click()
        self.assertEqual(self.table()[0], "Laptop, could not be read")
        self.assertEqual(self.total(), ["Total, desktop only", *NONE, "$8.77", "$4.86"])

    def test_no_number(self):
        for laptop, desktop, words in ((told("laptop", None), told("desktop", None), "Not measured yet."),
                                       (told("laptop", None), None, "Not measured yet."), (None, None, "Not reached."),
                                       (told("laptop", MINE, "2026-11-30"), None, "Not measured yet.")):
            self.laptop.costs, self.desktop.costs = laptop, desktop
            self.click()
            self.assertEqual((self.table(), self.total(), self.head()), ([words], [], "Warming saved"))
            self.assertNotIn("Spent", self.all())
            self.turn()

    def test_null_on_one_is_left_out_and_no_work_is_counted(self):
        self.desktop.costs = told("desktop", None)
        self.click()
        self.assertEqual(self.table()[-1], "Desktop, not measured yet")
        self.assertEqual(self.total()[0], "Total, laptop only")
        self.turn()
        self.desktop.costs = told("desktop", [])
        self.click()
        self.assertEqual((self.table()[-1], self.total()), ("Desktop", ["Total", *NONE, "$98.71", "$7.02"]))
        self.turn()
        self.laptop.costs = told("laptop", [])
        self.click()
        self.assertEqual((self.head(), self.table(), self.total()),
                         ("Warming saved $0.00", ["Laptop", "Desktop"], ["Total", *NONE, "$0.00", DASH]))

    def test_one_machine_has_no_strip(self):
        self.model = self.tray.model = self.window.model = tray.Model({"laptop": self.laptop}, now=lambda: self.clock,
                                                                      pool=Manual)
        self.click()
        self.assertEqual((self.table()[0], self.total()[0]), ("bedrock", "Total"))
        self.assertNotIn("Laptop", self.table())


class Asked(View):
    def test_costs_are_asked_only_while_the_view_is_open(self):
        self.tray.start()
        self.settle()
        self.beside()
        with mock.patch.object(self.root, "focus_force"):
            self.window.open()
        self.minute()
        self.assertEqual(self.asked(), [0, 0])
        self.click()
        self.assertEqual(self.asked(), [1, 1])
        self.minute()
        self.assertEqual(self.asked(), [2, 2])
        for _ in range(3):                                   # none on top of one on its way
            self.tray.minute()
        self.settle()
        self.assertEqual(self.asked(), [3, 3])
        self.root.withdraw()                                 # out of sight, as minimised: the view stays, nothing is asked
        self.minute()
        self.assertEqual((self.asked(), self.head()), ([3, 3], "Warming saved $11.88"))
        self.root.deiconify()
        self.root.update()
        self.turn()
        self.minute()
        self.assertEqual(self.asked(), [3, 3])

    def held(self):
        """The laptop has answered, the desktop's call is still on its way; back to the list and to the costs again."""
        self.turn()
        self.model.pools["laptop"].step()
        self.model.drain()
        self.window.render()
        self.assertEqual((self.head(), self.table()[1], self.total()), ("Loading…", "bedrock", []))
        self.turn()
        self.turn()
        self.assertEqual((self.head(), self.table()), ("Loading…", []))
        self.assertEqual(len(self.model.pools["desktop"].waiting), 1)

    def test_a_call_of_an_earlier_opening_counts_when_it_answers_after_the_click(self):
        self.held()
        self.settle()
        self.assertEqual((self.asked()[1], self.total()), (1, ["Total", *NONE, "$107.48", "$11.88"]))

    def test_and_so_does_its_failure(self):
        self.held()
        self.desktop.broken = True
        self.settle()
        self.assertEqual((self.table()[-1], self.head()), ("Desktop, not reached", "Warming saved $7.02"))

    def test_what_came_while_the_list_was_shown_is_not_used(self):
        for taken_in in (True, False):                       # by a tick before the click, or not yet
            with self.subTest(taken_in=taken_in):
                self.turn()
                self.turn()
                for pool in self.model.pools.values():
                    pool.step()
                if taken_in:
                    self.model.drain()
                asked = self.asked()
                self.turn()
                self.assertEqual((self.head(), self.table()), ("Loading…", []))
                self.settle()
                self.assertEqual(self.asked(), [count + 1 for count in asked])
                self.turn()

    def test_past_midnight_the_day_that_ran_until_then_is_not_shown_as_over(self):
        self.click()
        self.clock = NOW + timedelta(hours=1)
        self.window.render()
        self.assertEqual((self.head(), self.table()), ("Loading…", []))
        self.ran(self.clock.isoformat())
        self.laptop.costs["days"][-1]["rows"] = None         # as `costs` answers before the first check of the day
        self.model.ask_costs()
        self.settle()
        self.assertEqual((self.table()[0], self.total()[0]), ("Laptop, not measured yet", "Total, desktop only"))

    def ran(self, at):
        """Both machines answer with a number for 2 Dec, as asked at this time of their own clock."""
        for name, machine in (("laptop", self.laptop), ("desktop", self.desktop)):
            machine.costs = {**told(name, None), "at": at}
            machine.costs["days"][-1]["rows"] = [{"name": "a", "spent": 5.0, "saved": 1.0}]

    def test_an_answer_on_its_way_over_midnight_is_not_shown_as_yesterday(self):
        self.ran("2026-12-02T23:59:50+08:00")
        self.clock = NOW.replace(hour=23, minute=59, second=50)
        self.turn()
        self.clock += timedelta(seconds=20)
        self.settle()
        self.assertEqual((self.head(), self.table(), self.total()), ("Loading…", [], []))
        for machine in (self.laptop, self.desktop):
            machine.costs = {**told("laptop", None), "at": self.clock.isoformat()}
            machine.costs["days"][-1]["rows"] = None
        self.tray.start()                                    # its minutes run on
        self.beside()
        self.minute()
        self.assertEqual((self.table(), self.total()), (["Not measured yet."], []))

    def test_a_day_that_still_runs_on_the_machine_that_answers_has_no_number_yet(self):
        self.clock = NOW + timedelta(hours=1)                # past midnight here; its clock is behind, or in another zone
        self.ran("2026-12-02T23:59:58+08:00")
        self.click()
        self.assertEqual((self.table(), self.total()), (["Not measured yet."], []))
        self.turn()
        self.ran("2026-12-03T00:20:00+08:00")
        self.click()
        self.assertEqual(self.total(), ["Total", *NONE, "$10.00", "$2.00"])


if __name__ == "__main__":
    unittest.main()
