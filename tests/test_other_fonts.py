"""The window with a font wider than Windows', as on Ubuntu and on a Mac: no text touches or crosses an edge."""
import sys
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import font as tkfont
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import tray      # noqa: E402
import test_sheet  # noqa: E402
import test_costs_view  # noqa: E402
from test_costs_view import GPT, MINE, WIDEST, below, says, told  # noqa: E402
from test_sheet import OPUS, SONNET, goal, helper, lead  # noqa: E402

OFF = dict(state="off", warm=False, reason="off", next_ping=None)
PAUSED = "2026-12-03T12:00:00+08:00"


class Fonts(unittest.TestCase):
    end, settle, loaded, draw = (test_sheet.Drawn.end, test_sheet.Drawn.settle, test_sheet.Drawn.loaded,
                                 test_sheet.Drawn.draw)

    def setUp(self):
        test_sheet.Drawn.setUp(self)

    def drawn(self, scale=1):
        for child in self.root.winfo_children():
            child.destroy()
        self.root.tk.call("tk", "scaling", scale * 96 / 72)
        with mock.patch.object(self.root, "winfo_fpixels", lambda distance: 96.0 * scale):
            self.window = self.tray.window = tray.Window(self.root, self.model)

    def words(self, font, text):
        """How wide it is drawn; `font`: a widget's."""
        family, size, *bold = self.root.tk.splitlist(str(font))
        drawn = tkfont.Font(root=self.root, family=family, size=int(size), weight="bold" if bold else "normal")
        return drawn.measure(text)

    def buttons(self):
        """The buttons above the list, by their words: (the width of each, the space beside its words)."""
        found = {}
        for label in self.window.top.winfo_children()[0].winfo_children():
            if str(label.cget("image")):
                width = self.root.tk.call("image", "width", label.cget("image"))
                found[label.cget("text")] = width, (width - self.words(label["font"], label.cget("text"))) / 2
        return found

    def each_button(self):
        """The buttons in each state of the window, and with each time and period: a list of what `buttons` gives."""
        self.draw(lead("a"))
        found = []
        for hhmm in tray.PAUSE_CHOICES:
            self.window.set_time(hhmm)
            found.append(self.buttons())
        self.laptop.until = self.desktop.until = PAUSED
        self.loaded()
        found.append(self.buttons())
        self.laptop.costs = self.desktop.costs = told("laptop", MINE)
        self.window.turn()
        self.settle()
        for period in tray.PERIODS:
            self.window.period.set(period)
            self.window.set_period()
            found.append(self.buttons())
        self.window.turn()
        return found


class Wider(Fonts):
    """15 in 100 wider than Windows'. Another system draws with its own font, which is the one to try there."""

    taller = sys.platform == "win32"                 # made wider by its size, so its lines are too high as well

    def font(window, size, semi=False, bold=False):
        size = -round(window.px(size) * 1.15)
        return ("Segoe UI", size, "bold") if bold else ("Segoe UI Semibold" if semi else "Segoe UI", size)

    def setUp(self):
        super().setUp()
        if sys.platform == "win32":
            for patch in (mock.patch.object(tray.tkfont, "families", lambda root: ()),
                          mock.patch.object(tray.Window, "font", type(self).font)):
                patch.start()
                self.addCleanup(patch.stop)
        self.drawn()

    def test_each_button_has_space_on_both_sides_and_stays_as_wide(self):
        said = self.each_button()
        self.assertEqual(sum(len(buttons) for buttons in said), 2 * len(tray.PAUSE_CHOICES) + 1 + len(tray.PERIODS))
        for buttons in said:
            for words, (_, space) in buttons.items():
                self.assertGreaterEqual(space, self.window.px(12), words)
        times = {width for buttons in said[:len(tray.PAUSE_CHOICES)] for words, (width, _) in buttons.items() if "m  " in words}
        periods = {width for buttons in said[-len(tray.PERIODS):] for width, _ in buttons.values()}
        self.assertEqual((len(times), len(periods)), (1, 1))
        self.assertEqual(int(self.window.canvas.cget("width")), self.window.px(600))

    def test_the_goals_button_holds_its_words_and_the_names_stand_right_of_it(self):
        first = "marketwatch_SGT1512261650"
        self.draw(lead("on", goal=goal(15)), lead("no pace", goal=goal(None)), lead("off", goal=goal(None), **OFF),
                  lead("stuck", state="stuck", stuck=True, goal=goal(15)),
                  lead(first, project="marketwatch"), helper("marketwatch_b_SGT1512261650", goal=goal(None)))
        self.assertEqual(len(self.window.flags), 5)
        px = self.window.px
        for (_, session), button in self.window.flags.items():
            words = next(item for item in button.find_all() if button.type(item) == "text")
            icon = button.find_all()[1]
            said, width = button.itemcget(words, "text"), int(button["width"])
            end = button.coords(words)[0] + max(self.words(button.itemcget(words, "font"), line) for line in said.split("\n"))
            self.assertGreaterEqual(button.coords(icon)[0], px(5), said)
            self.assertLessEqual(end, px(1) + width - px(5), said)
            left, top, right, bottom = button.bbox(words)
            if not self.taller:
                self.assertLessEqual(bottom - top, px(32), said)
            names = [int(w.place_info()["x"]) for w in button.master.winfo_children()
                     if isinstance(w, tk.Label) and w.cget("text")]
            self.assertGreaterEqual(min(names), int(button.place_info()["x"]) + px(1) + width + px(8), said)

    def test_no_word_of_a_row_is_cut_or_meets_the_next_one(self):
        first, early = "marketwatch_SGT1512261650", "marketwatch_steward_SGT2811261250"
        rows = [lead(first, project="marketwatch", model=OPUS, idle_min=99, goal=goal(None)),
                helper("marketwatch_steward_SGT1512261650", model=OPUS, idle_min=99),
                helper(early, model=OPUS, idle_min=99, context=1_400_000)]
        busy = lead("busy", state="working", reason="busy", next_ping=None, busy_min=2820, idle_min=99)
        self.draw(*rows, busy)
        self.assertIn("12:50 pm", self.fits())
        self.window.shown, view = None, self.model.view()
        for row in view["rows"]:
            row.update(next="Unreachable", kind="muted", say=[])
        with mock.patch.object(self.model, "view", lambda: view):
            self.window.render()
        self.assertIn("Unreachable", self.fits())

    def test_a_short_name_stays_whole_beside_its_start_time_and_the_goals_button(self):
        first, late, early = "marketwatch_SGT1512261650", "marketwatch_steward_SGT1512261650", "marketwatch_steward_SGT2811261250"
        haiku = {"model": "claude-haiku-4-5-20251001"}
        for pace in (15, None):
            for more in ({}, {"model": OPUS}, {"model": SONNET, "model_ok": False, "context": 392_000, "idle_min": 99}, haiku,
                         {**haiku, "context": 392_000, "idle_min": 99}):
                with self.subTest(pace=pace, more=more):
                    self.draw(lead(first, project="marketwatch", goal=goal(pace), **more), helper(late, **more),
                              helper(early, **more), lead("cachewarmer_SGT1512261650", project="cachewarmer", cache="5m", **more),
                              lead("cachewarmer_SGT1512261250", project="cachewarmer", cache="5m", **more))
                    said = self.fits()
                    self.assertEqual([said.count(words) for words in ("marketwatch", "steward", "4:50 pm", "12:50 pm", "5 min")],
                                     [1, 2, 2, 2, 2], said)
                    self.assertEqual(sum(words.startswith("cac") for words in said), 2, said)

    def test_the_head_stays_whole_over_a_long_session_name(self):
        self.draw(lead("marketwatch-data-pipeline-nightly-import", goal=goal(15), model=OPUS, context=45_000))
        self.assertEqual(self.fits([self.head()]), ["Goal", "Session", "Model", "Context", "Idle", "Next ping", "Warm"])

    def test_the_costs_stay_whole_and_apart_in_columns_of_one_place(self):
        view = test_costs_view.View
        for scale in (1, 1.5):
            self.drawn(scale)
            self.laptop.costs, self.desktop.costs = says("laptop", WIDEST), None
            self.laptop.costs["days"].insert(0, {"date": "2026-11-30", "rows": None})
            self.laptop.costs["days"].append({"date": "2026-12-02", "rows": []})
            view.beside(self)
            self.window.turn()
            self.settle()
            for period, name in (("Yesterday", "Total, laptop only"), ("Last 7 days", "Total since 1 Dec, laptop only")):
                self.window.period.set(period)
                self.window.set_period()
                self.window.render()
                view.apart(self, scale, not self.taller)
                words = [w.cget("text") for w in below(self.window.top, self.window.list, self.window.foot)]
                for whole in (GPT, "not named", "343M", "$1,234.56", "-$1,234.56", *tray.COSTS_HEAD.values(), *tray.COSTS_SAID, name):
                    self.assertIn(whole, words, scale)
                self.assertEqual(len({str(w["font"]) for w in below(self.window.foot) if w.cget("text") in tray.COSTS_SAID}), 1)
                at, designed = view.places(self), [self.window.px(x) for x in list(tray.COSTS_AT.values())[1:]]
                self.assertTrue(all(here <= there for here, there in zip(at, designed)), (scale, at))
                self.assertEqual(at[-1], designed[-1])
                self.gaps(at, designed)
            self.window.turn()

    def gaps(self, at, designed):
        """Every two words of a line are 5 or more apart, and a column that moved is no further from the words right of it."""
        strips = {w.master for w in below(self.window.top, self.window.list, self.window.foot) if w.place_info().get("anchor") == "ne"}
        closest = [self.window.px(600)] * 4                  # right of the model, cache read, cache written, spent
        for strip in strips:
            boxes = sorted((w.winfo_rootx(), w.winfo_rootx() + w.winfo_width()) for w in below(strip))
            boxes = [(start - self.root.winfo_rootx(), end - self.root.winfo_rootx()) for start, end in boxes]
            for before, after in zip(boxes, boxes[1:]):
                self.assertGreaterEqual(after[0] - before[1], self.window.px(5), boxes)
                column = 0 if before[0] == at[0] else at.index(before[1]) if before[1] in at[1:] else None
                if column is not None:
                    closest[column] = min(closest[column], after[0] - before[1])
        for column, gap in enumerate(closest):
            if at[column] < designed[column]:
                self.assertLessEqual(gap, self.window.px(8), (column, at))

    def head(self):
        """The strip with the columns' names."""
        return next(label.master for strip in self.window.top.winfo_children() for label in strip.winfo_children()
                    if isinstance(label, tk.Label) and label.cget("text") == "Session")

    def fits(self, frames=None):
        """The words of the rows' first lines and of the head, each whole in its label and apart from the next."""
        frames = frames or {switch.master for switch in self.window.switches.values()} | {self.head()}
        seen = []
        for frame in frames:
            line = []
            for label in frame.winfo_children():
                if not isinstance(label, tk.Label) or not label.cget("text") or int(label.place_info()["y"]) > self.window.px(20):
                    continue
                text, place = label.cget("text"), label.place_info()
                x, width, size = int(place["x"]), int(place["width"]), self.words(label["font"], text)
                self.assertLessEqual(size, width, text)
                box = x
                x += width - size if label.cget("anchor") == "e" else 0
                line.append((x, x + size, text, box))
            line.sort()
            for before, after in zip(line, line[1:]):
                self.assertGreaterEqual(after[0] - before[1], self.window.px(3), (before, after))
                self.assertGreaterEqual(after[3], before[1], (before, after))        # nor does its empty part cover it
            seen += [text for _, _, text, _ in line]
        return seen


@unittest.skipUnless(sys.platform == "win32", "another system's own font is tried above")
class Verdana(Wider):
    """As wide as the font of Ubuntu, and no higher than it."""

    taller = False

    def font(window, size, semi=False, bold=False):
        return ("Verdana", -window.px(size), "bold") if semi or bold else ("Verdana", -window.px(size))


@unittest.skipUnless(sys.platform == "win32", "another system's own font is tried above")
class Arial(Wider):
    """Narrower than the font of Ubuntu, as a Mac's is."""

    taller = False

    def font(window, size, semi=False, bold=False):
        return ("Arial", -window.px(size), "bold") if semi or bold else ("Arial", -window.px(size))


@unittest.skipUnless(sys.platform == "win32", "the places are made for Windows' font")
class Windows(Fonts):
    def test_with_its_own_font_every_place_is_as_designed_at_any_scale(self):
        for scale in (1, 1.25, 1.5, 1.75, 2):
            self.drawn(scale)
            widths = {width for buttons in self.each_button() for width, _ in buttons.values()}
            self.assertEqual(widths, {self.window.px(width) for width in (109, 93, 91, 113)}, scale)
            self.laptop.until = self.desktop.until = None
            self.draw(lead("a", goal=goal(None)), lead("b", goal=goal(None), **OFF))
            for button in self.window.flags.values():
                self.assertEqual(int(button["width"]), self.window.px(64), scale)
                names = [int(w.place_info()["x"]) for w in button.master.winfo_children()
                         if isinstance(w, tk.Label) and w.cget("text")]
                self.assertEqual(min(names), self.window.px(84), scale)


if __name__ == "__main__":
    unittest.main()
