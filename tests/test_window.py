"""The real Window and Tray on a hidden Tk root, with fake machines and a fake pystray."""
import sys
import tempfile
import tkinter as tk
from tkinter import font as tkfont
import types
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import tray      # noqa: E402
from test_tray import DESKTOP, LAPTOP, NOW, Fake, Manual, row  # noqa: E402


class Item:
    def __init__(self, text, action, default=False, enabled=True):
        self.text, self.action, self.default, self._enabled = text, action, default, enabled

    def __call__(self, icon):
        self.action(icon, self)

    @property
    def enabled(self):
        return self._enabled(self) if callable(self._enabled) else self._enabled


class Menu(list):
    SEPARATOR = Item("-", None)

    def __init__(self, *items):
        super().__init__(items)


class Icon:
    def __init__(self, name, image, title, menu):
        self.title, self.menu, self.notices = title, menu, []

    def notify(self, message, title):
        self.notices.append(message)

    def run_detached(self, setup=None):                     # Windows and macOS
        pass

    def run(self):                                          # Linux: on a thread of its own
        pass

    def update_menu(self):
        pass

    def stop(self):
        pass


class Screen(unittest.TestCase):
    """Real Tk on this system's own branches; only the tray library is faked."""

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"no display: {error}")
        self.root.withdraw()
        self.addCleanup(self.end)
        (ROOT / "tmp").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        pystray = types.SimpleNamespace(Icon=Icon, Menu=Menu, MenuItem=Item)
        for patch in (mock.patch.object(cachewarmer, "HOME", Path(temp.name)),
                      mock.patch.dict(sys.modules, {"pystray": pystray})):
            patch.start()
            self.addCleanup(patch.stop)
        self.clock = NOW
        self.laptop, self.desktop = Fake(row("alpha")), Fake(row("desk"))
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: self.clock,
                                pool=Manual)
        self.tray = tray.Tray(self.root, self.model)
        self.window = self.tray.window

    def end(self):
        for timer in self.root.tk.call("after", "info"):
            self.root.after_cancel(timer)
        self.root.destroy()

    def settle(self):
        for pool in self.model.pools.values():
            while pool.step():
                pass
        self.model.drain()

    def loaded(self):
        self.model.refresh()
        self.settle()
        self.window.render()
        self.laptop.calls.clear()
        self.desktop.calls.clear()

    def buttons(self, words):
        found, below = [], [self.window.top]
        while below:
            widget = below.pop()
            below += widget.winfo_children()
            if isinstance(widget, tk.Label) and widget.cget("takefocus") and words in str(widget.cget("text")):
                found.append(widget)
        return found

    def press(self, widget):
        self.root.update_idletasks()
        widget.winfo_id()                        # on a hidden root the window is made only when asked for
        widget.event_generate("<Button-1>")

    def pick(self, text):
        next(item for item in self.tray.icon.menu if item.text.startswith(text))(self.tray.icon)
        self.tray.tick()

    def test_a_switch_click_turns_its_session_the_other_way(self):
        self.loaded()
        self.press(self.window.switches[("desktop", "id-desk")])
        self.settle()
        self.assertEqual(self.desktop.calls, [("set", "id-desk", False)])

    def test_the_pause_and_resume_buttons(self):
        self.loaded()
        self.press(self.buttons("Pause all until")[0])
        self.settle()
        self.assertEqual(self.desktop.calls[-1][0], "pause")
        self.window.render()
        self.press(self.buttons("Resume all")[0])
        self.settle()
        self.assertEqual(self.desktop.calls[-1], ("resume",))

    def test_the_menu_pauses_and_resumes(self):
        self.loaded()
        self.pick("Pause all until")
        self.settle()
        self.assertEqual([calls[-1][0] for calls in (self.laptop.calls, self.desktop.calls)], ["pause", "pause"])
        self.pick("Resume all")
        self.settle()
        self.assertEqual(self.desktop.calls[-1], ("resume",))

    def test_nothing_is_asked_while_the_window_is_closed(self):
        self.loaded()
        for _ in range(3):
            self.tray.minute()
            self.tray.tick()
        self.assertEqual([p.waiting for p in self.model.pools.values()], [[], []])

    def test_both_machines_are_asked_once_at_the_start(self):
        self.desktop.until = "2026-12-03T09:00:00+08:00"
        self.tray.start()
        self.settle()
        self.assertEqual(self.desktop.calls, [("list",)])
        self.assertTrue(self.tray.pause_end())

    def test_what_waited_in_the_file_goes_out_at_the_start(self):
        (cachewarmer.HOME / "pending.json").write_text(
            '{"desktop": [[["pause", "2026-12-03T09:00:00+08:00"], "2026-12-03T09:00:00+08:00"]]}')
        self.model = self.tray.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop},
                                                  now=lambda: self.clock, pool=Manual)
        self.window.model = self.model
        self.tray.start()
        self.settle()
        self.assertEqual(self.desktop.calls, [("pause", "2026-12-03T09:00:00+08:00"), ("list",)])
        self.assertEqual(self.laptop.calls, [("list",)])

    def test_a_waiting_pause_is_retried_with_the_window_closed(self):
        self.loaded()
        self.desktop.broken = True
        self.pick("Pause all until")
        self.settle()
        self.desktop.broken, self.desktop.calls = False, []
        self.tray.minute()
        self.settle()
        self.assertEqual([call[0] for call in self.desktop.calls], ["pause"])
        self.assertEqual(self.laptop.calls[-1][0], "pause")          # and the laptop was not listed

    def test_a_pause_typed_into_the_laptops_file_is_seen_within_a_minute(self):
        self.loaded()
        self.assertIsNone(self.tray.pause_end())
        (cachewarmer.HOME / "state.json").write_text('{"paused_until": "2999-01-01T09:00"}')
        self.tray.minute()
        self.assertEqual(self.tray.pause_end().year, 2999)
        (cachewarmer.HOME / "state.json").write_text('{"paused_until": "soon"}')
        self.tray.minute()
        self.assertEqual(self.tray.pause_end().year, 2999)           # nonsense changes nothing, and breaks nothing

    def test_the_time_menu_is_made_once_and_sets_the_time(self):
        self.loaded()
        with mock.patch.object(tk.Menu, "tk_popup") as popup:
            for _ in range(2):
                self.press(self.buttons("9:00 am")[0])
        self.assertEqual(popup.call_count, 2)
        self.assertEqual(sum(isinstance(child, tk.Menu) for child in self.root.winfo_children()), 3)   # and the pace's, the period's
        self.window.time_menu.invoke("7:00 am")
        self.assertTrue(self.buttons("7:00 am"))

    def texts(self):
        found, below = [], [self.window.list]
        while below:
            widget = below.pop()
            below += widget.winfo_children()
            if isinstance(widget, tk.Label) and widget.cget("text"):
                found.append(str(widget.cget("text")))
        return found

    def test_a_row_shows_the_cache_and_who_switched_it_off(self):
        self.laptop.rows = [{**row("a"), "warm": False, "reason": "off", "cache": "5m",
                             "changed": {"what": "set off", "by": "Eve", "at": "2026-12-02T20:00:00+08:00"}}]
        self.loaded()
        self.assertIn("5 min", self.texts())
        self.assertIn("off, by Eve, 2 Dec", self.texts())

    def test_a_long_name_gives_way_to_the_cache_and_the_model_column(self):
        self.laptop.rows = [{**row("a long name " * 4), "cache": "5m"}]
        self.loaded()
        below = [self.window.list]
        for widget in below:
            below += widget.winfo_children()
        labels = {w.cget("text"): w for w in below if isinstance(w, tk.Label) and w.cget("text")}
        name = next(text for text in labels if text.startswith("a long"))
        self.assertTrue(name.endswith("\u2026"), name)
        label = labels["5 min"]
        font = tkfont.Font(root=self.root, font=label.cget("font"))
        self.assertGreaterEqual(int(label.place_info()["width"]), font.measure("5 min"))
        end = int(label.place_info()["x"]) + font.measure("5 min")
        self.assertLessEqual(end, self.window.px(244))          # before the model's column

    def test_a_failure_is_told_once(self):
        self.loaded()
        self.desktop.broken = True
        self.pick("Pause all until")
        self.settle()
        self.tray.tick()
        self.tray.tick()
        self.assertEqual(self.tray.icon.notices, ["Desktop not reached: it is not paused."])
        self.assertEqual(self.model.alerts, [])

    def test_changes_that_wait_for_the_same_reason_are_told_in_one_sentence(self):
        until = (NOW + timedelta(days=1)).isoformat()
        waiting = [[["set", "id-desk", False], None], [["pace", "id-desk", "off"], until], [["set", "id-b", True], None]]
        told = "Desktop not reached: your change is sent again each minute."

        def refuses(*call):
            raise tray.Refused("no")
        paces = [[["pace", name, "off"], until] for name in ("id-desk", "id-b")]
        for kept, answer, words in ((waiting, self.desktop, told), (paces, refuses, "Desktop: the pace was refused.")):
            for together in (True, False):                           # each call ends on its own: rarely in one tick
                with self.subTest(words=words, together=together):
                    cachewarmer.save_pending({"desktop": kept})
                    self.desktop.broken = True
                    self.model = tray.Model({"laptop": self.laptop, "desktop": answer}, now=lambda: self.clock, pool=Manual)
                    self.tray = tray.Tray(self.root, self.model)
                    for _ in range(2):                               # and not again the next minute
                        self.model.retry()
                        while self.model.pools["desktop"].step():
                            if not together:
                                self.tray.tick()
                        self.tray.tick()
                    self.assertEqual(self.tray.icon.notices, [words])

    def test_an_icon_that_cannot_notify_is_not_asked_to(self):         # pystray on plain Xorg
        self.loaded()
        self.tray.icon.HAS_NOTIFICATION = False
        self.desktop.broken = True
        self.pick("Pause all until")
        self.settle()
        self.tray.tick()
        self.assertEqual(self.tray.icon.notices, [])

    def head(self):
        """The title as it is drawn."""
        band = self.window.top.winfo_children()[0]
        return next(w.cget("text") for w in band.winfo_children() if isinstance(w, tk.Label))

    def nexts(self):
        return [r["next"] for r in self.window.shown["rows"]]

    def beside(self):
        """`open`, beside the screen and without the keys of whoever works here."""
        self.root.overrideredirect(True)
        for patch in (mock.patch.object(self.window, "work_area", lambda: [-6000, 0, -5000, 1000]),
                      mock.patch.object(self.root, "focus_force"), mock.patch.object(self.root, "lift")):
            patch.start()
            self.addCleanup(patch.stop)

    def later(self, **time):
        self.clock += timedelta(**time)

    def test_a_window_opened_on_old_rows_says_loading_until_both_have_answered(self):
        self.beside()
        self.loaded()
        self.later(minutes=11)
        self.window.open()
        self.root.update()
        self.assertEqual((self.head(), self.nexts()), ("Loading…", ["", ""]))
        self.assertEqual(len(self.window.switches), 2)
        for machine, head, nexts in (("laptop", "Loading…", ["11:15 pm", ""]), ("desktop", "2 of 2 warm", ["11:15 pm"] * 2)):
            self.model.pools[machine].step()
            self.tray.tick()
            self.assertEqual((self.head(), self.nexts()), (head, nexts))

    def test_a_window_brought_back_from_the_task_bar_says_loading_as_well(self):
        self.beside()
        self.loaded()
        self.window.open()
        self.root.update()
        self.settle()
        self.root.overrideredirect(False)                    # else it cannot be made an icon
        self.root.iconify()
        self.root.update()
        self.later(minutes=11)
        self.root.deiconify()
        self.root.update()
        self.assertEqual((self.head(), self.nexts()), ("Loading…", ["", ""]))
        self.settle()
        self.window.render()
        self.assertEqual(self.head(), "2 of 2 warm")

    def test_the_map_of_an_opening_does_not_bring_loading_back_after_a_failure(self):
        self.beside()
        self.loaded()
        for _ in range(2):                                   # opened, closed, and opened again
            self.later(minutes=11)
            self.desktop.broken = True
            self.window.open()
            self.assertEqual(self.head(), "Loading…")
            self.settle()
            self.root.update()                               # only now its <Map>
            self.assertEqual((self.head(), self.nexts()), ("2 of 2 warm", ["11:15 pm"] * 2))
            self.settle()
            self.window.close()

    def test_a_click_on_the_icon_while_the_window_is_up_marks_nothing(self):
        self.beside()
        self.loaded()
        self.window.open()
        self.root.update()
        self.settle()
        self.desktop.broken = True
        for _ in range(30):
            self.later(minutes=1)
            self.tray.minute()
            self.assertNotEqual(self.head(), "Loading…")
            self.settle()
        self.window.open()
        self.window.render()
        self.root.update()
        self.assertEqual((self.head(), self.nexts()), ("1 of 1 warm", ["11:15 pm", "Unreachable"]))

    def test_during_a_pause_the_opened_window_keeps_resume_all(self):
        self.beside()
        self.laptop.until = self.desktop.until = "2026-12-03T09:00:00+08:00"
        self.loaded()
        self.later(minutes=11)
        self.window.open()
        self.root.update()
        self.assertIn("Loading…", self.head())
        self.assertTrue(self.buttons("Resume all"))
        self.settle()
        self.window.render()
        self.assertIn("Paused until 9:00 am tomorrow", self.head())

    def foot(self, laptop, desktop=None):
        """Draw with these; the foot's words, and how tall the window is. It is open, as only then Tk lays it out, but
        beside the screen and without a frame, so it takes nobody's keys."""
        self.root.overrideredirect(True)
        self.root.geometry("+-5000+0")
        self.root.deiconify()
        self.laptop.saved, self.desktop.saved = laptop, desktop
        self.loaded()
        self.root.update()
        words = [w.cget("text") for w in self.window.foot.winfo_children() if isinstance(w, tk.Label)]
        return words, self.root.winfo_height()

    def test_the_foot_stands_under_the_list_with_its_button_also_without_words(self):
        none, low = self.foot(None)
        words, high = self.foot(LAPTOP, DESKTOP)
        self.assertEqual((none, words), (["Costs"], ["Yesterday: warming saved $70.34", "Costs"]))
        foot, holder = self.window.foot, self.window.holder
        self.assertEqual((high, foot.winfo_height()), (low, self.window.px(28)))
        self.assertGreaterEqual(foot.winfo_y(), holder.winfo_y() + holder.winfo_height())
        self.assertEqual(self.foot(None), (["Costs"], low))          # and no words are left when they go

    def test_the_foot_stays_in_the_window_when_the_list_is_taller_than_the_screen(self):
        self.laptop.rows = [row(f"s{number}") for number in range(60)]
        with mock.patch.object(self.window, "work_area", lambda: [0, 0, 1000, self.window.px(700)]):
            words, high = self.foot(LAPTOP, DESKTOP)
        foot = self.window.foot
        self.assertTrue(words and self.window.bar.winfo_manager())
        self.assertLessEqual(high, self.window.px(700))
        self.assertLessEqual(foot.winfo_y() + foot.winfo_height(), high)
        self.assertGreaterEqual(foot.winfo_height(), foot.winfo_reqheight())
        self.assertGreaterEqual(foot.winfo_y(), self.window.holder.winfo_y() + self.window.holder.winfo_height())


if __name__ == "__main__":
    unittest.main()
