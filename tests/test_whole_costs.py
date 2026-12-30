"""The costs from the session's log to the window: a full day of made-up logs measured by the real check, this
machine asked through `tray.local`, a second one faked. The amounts as in test_saved.py."""
import sys
import tkinter as tk
import types
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_costs  # noqa: E402
import test_costs_view  # noqa: E402
import test_window  # noqa: E402
import tray  # noqa: E402
from test_measure import noon  # noqa: E402
from test_tray import Fake, Manual, row  # noqa: E402

View = test_costs_view.View


def cents(text):
    """An amount on a label in cents; a dash is 0."""
    return 0 if text == test_costs_view.DASH else round(float(text.replace("$", "").replace(",", "")) * 100)


class Whole(test_costs.Case):
    end, press, buttons, settle = (test_window.Screen.end, test_window.Screen.press, test_window.Screen.buttons,
                                   View.settle)
    head, table, total, turn, choose, period = View.head, View.table, View.total, View.turn, View.choose, View.period
    lines, two_and_a_compaction = View.lines, test_costs.Models.two_and_a_compaction

    def setUp(self):
        super().setUp()
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"no display: {error}")
        self.root.withdraw()
        self.addCleanup(self.end)
        self.log_of("two", *self.day_of(3, read=77_777, usd=0.337), cwd="C:\\work\\Bedrock")
        self.log_of("quiet", *self.day_of(10, read=100_123, usd=1.114), cwd="C:\\work\\bedrock")
        self.log_of("loop", *self.day_of(10, comes_back=False), cwd="C:\\work\\marketwatch")       # nobody came: -$0.20
        self.log_of("stray", *self.day_of(2, usd=50.004), cwd="C:\\work\\proof")
        self.registered("quiet", "loop")
        self.morning = noon(0) - timedelta(hours=4)
        patch = mock.patch.object(cachewarmer, "local_now", lambda: self.morning)
        patch.start()
        self.addCleanup(patch.stop)
        self.check()                                         # writes yesterday's file; today has no step
        self.desktop = Fake(row("desk"))
        self.quiet_desktop()
        self.here = mock.Mock(side_effect=tray.local)
        self.model = tray.Model({"laptop": self.here, "desktop": self.desktop}, now=lambda: self.morning, pool=Manual)
        pystray = types.SimpleNamespace(Icon=test_window.Icon, Menu=test_window.Menu, MenuItem=test_window.Item)
        with mock.patch.dict(sys.modules, {"pystray": pystray}):
            self.tray = tray.Tray(self.root, self.model)
        self.window = self.tray.window
        self.model.refresh()
        self.settle()

    def day_of(self, count, comes_back=True, **more):
        """Used at 9:00 yesterday, `count` pings, and back so many hours later."""
        start = self.at(0)
        return [self.back(start, **more), *self.pings(count, start),
                *([self.back(start + timedelta(hours=count), **more)] if comes_back else [])]

    def quiet_desktop(self):
        yesterday = noon(1).date().isoformat()
        self.desktop.costs = {"machine": "desktop", "at": self.morning.isoformat(), "days": [
            {"date": noon(ago).date().isoformat(), "rows": []} for ago in range(6, -1, -1)]}
        self.desktop.saved = {"date": yesterday, "machine": "desktop", "usd": 0.0}

    def foot(self):
        return test_costs_view.below(self.window.foot)[0].cget("text")

    def of_daily(self):
        """`$ saved` in the total row of `daily --date`."""
        line = next(line for line in self.daily().splitlines() if line.startswith("total "))
        return float(line.split()[-1])

    def adds(self):
        """The rows as {name: (spent, saved)} in cents; the total row is their sum."""
        rows = {}
        for words in self.lines():
            if len(words) == 6:                              # a folder's first line: its name, a model, tokens, spent, saved
                name, saved = words[0], cents(words.pop())
                rows[name] = 0, saved
            if len(words) > 1:                               # else a machine
                rows[name] = rows[name][0] + cents(words[-1]), rows[name][1]
        self.assertEqual([sum(column) for column in zip(*rows.values())], [cents(text) for text in self.total()[3:]])
        return rows

    def test_one_number_everywhere(self):
        saved = self.of_daily()
        self.assertGreater(saved, 0)
        self.assertEqual(self.foot(), f"Yesterday: warming saved ${saved:.2f}")
        self.turn()
        self.settle()
        self.assertEqual((self.head(), self.total()[4]), (f"Warming saved ${saved:.2f}", f"${saved:.2f}"))
        rows = self.adds()
        self.assertEqual(list(rows), ["bedrock", "marketwatch", "others"])
        self.assertEqual(rows["marketwatch"], (30, -20))
        self.assertEqual(self.table()[-1], "Desktop")
        self.assertEqual(self.total()[0], "Total")
        mine = self.table()[:-1]
        self.turn()
        self.desktop.broken = True                           # the second machine off
        self.model.refresh()
        self.settle()
        self.assertEqual(self.foot(), f"Yesterday: warming saved ${saved:.2f}, laptop only")
        self.turn()
        self.settle()
        self.assertEqual(self.table(), [*mine, "Desktop, not reached"])
        self.assertEqual((self.total()[0], self.head()), ("Total, laptop only", f"Warming saved ${saved:.2f}"))
        self.adds()

    def test_a_session_on_two_models_compacted_on_a_third(self):
        self.fresh()
        self.two_and_a_compaction()                          # in place of the log of `quiet`; `two` is of the same folder
        self.model.refresh()
        self.settle()
        saved = f"${self.of_daily():.2f}"
        self.assertEqual(self.foot(), f"Yesterday: warming saved {saved}")
        self.turn()
        self.settle()
        self.assertEqual((self.head(), self.total()[4]), (f"Warming saved {saved}", saved))
        lines = self.lines()
        first = [words[0] for words in lines].index("bedrock")
        self.assertEqual([len(words) for words in lines[first:first + 4]], [6, 4, 4, 6])
        self.assertEqual([lines[first][1], *lines[first + 1], *lines[first + 2]],
                         ["opus", "sonnet", test_costs_view.DASH, tray.tokens_text(150_000), "$1.00", "haiku", "0.1M", "1k", "$0.50"])
        self.assertEqual([words[1] for words in lines if words[0] == "marketwatch"], ["opus"])
        self.assertEqual(list(self.adds()), ["bedrock", "marketwatch", "others"])
        self.assertEqual([len(words) for words in lines], [1, 6, 4, 4, 6, 6, 1])        # one line for each of the others

    def test_the_morning_after_with_no_step_yet(self):
        saved = f"${self.of_daily():.2f}"
        self.assertEqual(self.steps(0), [])
        self.turn()
        self.settle()
        self.assertEqual((self.period(), self.total()[4]), ("Yesterday", saved))
        self.choose("Today")
        self.assertEqual((self.head(), self.table(), self.total()[3]), ("Warming saved $0.00", ["Laptop", "Desktop"], "$0.00"))
        self.choose("Last 7 days")
        self.assertEqual((self.head(), self.total()[0]), (f"Warming saved {saved}", "Total"))
        self.adds()
        self.measuring_since(3)                              # the days up to then have no number
        self.model.ask_costs()
        self.settle()
        since = f"since {noon(2).day} {noon(2):%b}"
        self.assertEqual((self.head(), self.total()[0]), (f"Warming saved {saved} {since}", f"Total {since}"))

    def test_the_list_and_the_checks_never_ask_for_costs(self):
        self.assertEqual(([call.args for call in self.here.mock_calls], self.desktop.calls), ([("list",)], [("list",)]))
        with mock.patch.object(cachewarmer, "costs", side_effect=AssertionError("not for a check")) as costs:
            self.assertEqual((cachewarmer.check(), cachewarmer.check(short=True)), (0, 0))
        costs.assert_not_called()


if __name__ == "__main__":
    unittest.main()
