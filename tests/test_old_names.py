"""The fields `owner_set`, `owner_park` and `owner_pace` of state.json were `max_set`, `max_park` and `max_pace`: a file
with the old names loses nothing the owner chose, also while a window that was not restarted still writes the old way."""
import gc
import json
import subprocess
import sys
import tkinter as tk
import types
import unittest
from pathlib import Path
from unittest import mock

import test_owner
import test_window
import cachewarmer
import tray
from test_goal import ago

QUIET, PARKED, GOAL, OTHER = "durable-quiet", "durable-parked", "durable-goal", "durable-other"
NAMES = {"max_set": "owner_set", "max_park": "owner_park", "max_pace": "owner_pace"}
FORCED = """import gc, threading, unittest
import test_old_names

def collect():
    thread = threading.Thread(target=gc.collect)
    thread.start()
    thread.join()

class Forced(test_old_names.TrayStarts):
    def runTest(self):
        self.home_of("Ann")
        self.runs(lambda shown: self.settle(shown.model))
        collect()
        print("collected")

class Fails(test_old_names.TrayStarts):
    def runTest(self):
        self.home_of("Ann")
        self.runs(lambda shown: self.fail("on purpose"))

gc.disable()
for case in (Forced(), Fails()):
    result = unittest.TestResult()
    case.run(result)
    collect()
    print(type(case).__name__, result.skipped, [text for _, text in result.failures + result.errors])
"""
LEADS = ("owner_park", "owner_pace", "goals", "waits", "parked")


class Case(test_owner.Case):
    def before(self, **settings):
        """A file as the program wrote it before; returns what it holds, under the names of today."""
        at, goal = ago(50), {"file": "g.md", "every": 15, "since": ago(300)}
        saved = {"off": [QUIET], "parked": {PARKED: at},
                 "goals": {GOAL: goal, OTHER: {**goal, "every": None}},
                 "waits": {GOAL: {"until": ago(-600), "file": None, "thread": None, "at": ago(60), "for": "the job"}}}
        chosen = {"max_set": {QUIET: {"on": False, "at": at}}, "max_park": {PARKED: at}, "max_pace": {GOAL: 15, OTHER: None}}
        self.save(**saved, **chosen, settings={"lead_tools": True, "owner": "Ann", **settings})
        self.sessions(*(self.logged(name, 20) for name in ("quiet", "parked", "goal", "other", "more")))
        return {**saved, **{NAMES[old]: value for old, value in chosen.items()}}

    def holds(self, wanted):
        state = self.state()
        self.assertEqual({key: state[key] for key in wanted}, wanted)

    def copies(self):
        state = self.state()
        self.assertEqual({old: state.get(old) for old in NAMES}, {old: state[new] for old, new in NAMES.items()})

    def older_program_writes(self, change=lambda state: None):
        """What a program from before makes of the file: it knows the old names, and drops every key it does not know."""
        known = cachewarmer.default_state().keys() - set(NAMES.values()) | NAMES.keys()
        state = {**dict.fromkeys(NAMES, {}), **{key: value for key, value in self.state().items() if key in known}}
        change(state)
        self.save(**state)


class FromBefore(Case):
    def test_a_write_that_changes_nothing_keeps_all_of_it_under_the_new_names(self):
        wanted = self.before()
        state = cachewarmer.load_state()
        self.assertEqual({key: state[key] for key in wanted}, wanted)
        self.assertFalse(NAMES.keys() & state.keys())
        for _ in range(2):
            cachewarmer._update(lambda state: None)
            self.holds(wanted)
            self.copies()
        self.assertIn("Ann set it ", self.refused("set", QUIET, "on", "--by", "someone"))
        self.assertIn("Ann parked it ", self.refused("set", PARKED, "on", "--by", "someone"))

    def test_with_the_tools_off_a_write_keeps_the_parks_and_paces_for_when_they_are_on_again(self):
        wanted = self.before(lead_tools=False)
        self.ran("set", "durable-more", "off", "--by", "Ann")
        self.edit_state(settings={"lead_tools": True, "owner": "Ann"})
        state = cachewarmer.load_state()
        for kind in ("owner_park", "owner_pace", "goals", "waits"):
            self.assertEqual(state[kind], wanted[kind], kind)
        self.assertEqual(state["owner_set"].keys(), {QUIET, "durable-more"})

    def test_an_older_program_that_writes_in_between_loses_nothing_and_what_it_changed_counts(self):
        wanted = self.before()
        cachewarmer._update(lambda state: None)
        self.older_program_writes()
        self.assertFalse(set(NAMES.values()) & self.state().keys())
        self.assertIn("Ann set it ", self.refused("set", QUIET, "on", "--by", "someone"))
        cachewarmer._update(lambda state: None)
        self.holds(wanted)
        self.older_program_writes(lambda state: state["max_pace"].update({GOAL: 30}))
        self.ran("set", QUIET, "on", "--by", "Ann")
        self.assertEqual((self.state()["owner_pace"][GOAL], self.state()["owner_set"][QUIET]["on"]), (30, True))
        self.copies()

    def test_one_old_name_is_enough_and_where_both_are_the_new_one_counts(self):
        self.home_of("Ann", max_pace={GOAL: 15}, owner_pace={GOAL: 30}, owner_set={QUIET: {"on": False, "at": ago(5)}})
        cachewarmer._update(lambda state: None)
        self.assertEqual(self.state()["owner_pace"], {GOAL: 30})
        self.copies()

    def test_what_a_change_takes_away_does_not_come_back_from_the_old_name(self):
        self.before()
        cachewarmer._update(lambda state: state.update(owner_park={}))
        self.assertEqual((cachewarmer.load_state()["owner_park"], self.state()["max_park"]), ({}, {}))


class Tray(Case):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(cachewarmer, "_unread_said", False)      # each tray is a process of its own
        patch.start()
        self.addCleanup(patch.stop)

    def said(self):
        return [line[20:] for line in self.log().splitlines()] if (self.home / "cachewarmer.log").exists() else []


class Dropped(Tray):
    """`drop_old_names`: what a tray that starts does."""

    def drop(self):
        cachewarmer.drop_old_names()
        self.assertEqual([key for key in self.state() if key.startswith("max_")], [])

    def test_the_old_names_go_for_good_and_all_they_held_stays(self):
        for lead_tools in (True, False):
            wanted = self.before(lead_tools=lead_tools)
            wanted["settings"] = {**cachewarmer.default_state()["settings"], "lead_tools": lead_tools, "owner": "Ann"}
            self.drop()
            self.holds(wanted)
            for _ in range(2):
                cachewarmer._update(lambda state: None)
                self.assertFalse(NAMES.keys() & self.state().keys())
                self.holds(wanted)
            self.assertIn("Ann set it ", self.refused("set", QUIET, "on", "--by", "someone"))
            self.edit_state(settings={"lead_tools": True, "owner": "Ann"})
            self.assertIn("Ann parked it ", self.refused("set", PARKED, "on", "--by", "someone"))
            state = cachewarmer.load_state()
            self.assertEqual({key: state[key] for key in LEADS}, {key: wanted[key] for key in LEADS})
        self.assertFalse([line for line in self.said() if line.startswith("state: ")])

    def test_a_pace_that_does_not_read_is_left_out_and_said(self):
        self.home_of("Ann", max_pace={GOAL: 15, OTHER: 7})
        self.drop()
        self.assertEqual(self.state()["owner_pace"], {GOAL: 15})
        self.assertEqual(self.said(), ["state: owner_pace durable- dropped: it does not read"])

    def test_where_both_are_the_new_one_counts(self):
        self.home_of("Ann", max_pace={GOAL: 15}, owner_pace={GOAL: 30})
        self.drop()
        self.assertEqual(self.state()["owner_pace"], {GOAL: 30})

    def test_what_an_older_program_wrote_last_is_taken_over(self):
        wanted = self.before()
        cachewarmer._update(lambda state: None)
        self.older_program_writes(lambda state: state["max_pace"].update({GOAL: 30}))
        self.drop()
        self.holds({**wanted, "owner_pace": {GOAL: 30, OTHER: None}})

    def test_a_file_without_them_is_left_as_it_is_and_none_is_made(self):
        cachewarmer.drop_old_names()
        self.assertFalse(self.home.exists() and list(self.home.iterdir()))
        self.home_of("Ann", owner_pace={GOAL: 15, OTHER: 7}, owner_set={QUIET: {"on": False, "at": ago(5)}})
        saved = (self.home / "state.json").read_bytes()
        cachewarmer.drop_old_names()
        self.assertEqual((self.home / "state.json").read_bytes(), saved)
        self.assertEqual([path.name for path in self.home.iterdir()], ["state.json"])

    def test_what_cannot_be_read_locked_or_written_is_one_line(self):
        self.before()
        path = self.home / "state.json"
        whole = path.read_bytes()
        failing = mock.Mock(side_effect=OSError("no\nspace"))
        for saved, broken in ((b"{ torn", "log"), (b"[]", "log"), (whole, "_locked"), (whole, "_write_json")):
            cachewarmer._unread_said = False              # another tray
            path.write_bytes(saved)
            with mock.patch.object(cachewarmer, broken, cachewarmer.log if broken == "log" else failing):
                cachewarmer.drop_old_names()
            [line] = self.said()
            self.assertTrue(line.startswith("state: not read: " if broken == "log" else "state: the old names stay: "), line)
            self.assertEqual(path.read_bytes(), saved)
            (self.home / "cachewarmer.log").unlink()
        with mock.patch.object(cachewarmer, "_locked", failing), mock.patch.object(cachewarmer, "log", failing):
            cachewarmer.drop_old_names()          # a full disk takes no line either


class TrayStarts(Tray):
    """`tray.main` with the window, the icon and the lock calls faked."""

    def start(self, platform="win32", handle=5, error=0, taken=False):
        """What state.json held when the window was made; None: the tray did not start."""
        def flock(file, _):
            if taken and str(file.name).endswith("tray.lock"):
                raise OSError("taken")
        kernel = types.SimpleNamespace(CreateMutexW=mock.Mock(**{"side_effect" if isinstance(handle, Exception) else "return_value": handle}),
                                       GetLastError=lambda: error)
        windll = types.SimpleNamespace(kernel32=kernel, shcore=mock.Mock(), shell32=mock.Mock())
        locks = {"fcntl": types.SimpleNamespace(flock=flock, LOCK_EX=2, LOCK_NB=4),
                 "msvcrt": types.SimpleNamespace(locking=lambda *a: None, LK_NBLCK=2)}
        seen, path = [], self.home / "state.json"

        class Tray:
            def __init__(self, root, model):
                self.model = model

            def start(self):
                self.model.retry()
        root = lambda: seen.append(path.read_bytes()) or mock.Mock()
        with mock.patch.object(tray, "ctypes", types.SimpleNamespace(**({"windll": windll} if platform == "win32" else {}))), \
                mock.patch.dict(sys.modules, locks), mock.patch("sys.platform", platform), \
                mock.patch.object(tray.tk, "Tk", root), mock.patch.object(tray, "Tray", Tray), \
                mock.patch.object(tray.os, "_exit") as ended:
            tray.main()
        if tray._lock:
            tray._lock.close()
            tray._lock = None
        self.assertEqual((ended.called, len(seen)), (bool(seen), int(bool(seen))))
        return seen[0] if seen else None

    def test_one_that_holds_the_lock_takes_them_out_before_anything_else(self):
        for platform in ("win32", "linux", "darwin"):
            wanted = self.before()
            self.assertFalse(NAMES.keys() & json.loads(self.start(platform)).keys(), platform)
            self.holds(wanted)

    def test_one_too_many_changes_nothing(self):
        self.before()
        saved = (self.home / "state.json").read_bytes()
        for how in ({"error": 183}, {"platform": "linux", "taken": True}, {"platform": "darwin", "taken": True}):
            self.assertIsNone(self.start(**how), how)
            self.assertEqual((self.home / "state.json").read_bytes(), saved)

    def test_one_that_cannot_tell_starts_and_leaves_them(self):
        self.before()
        saved = (self.home / "state.json").read_bytes()
        for handle in (0, None, OSError("denied"), AttributeError("none")):
            self.assertEqual(self.start(handle=handle, error=5), saved, handle)
            self.assertEqual((self.home / "state.json").read_bytes(), saved)

    def runs(self, steps):
        """The real `main`, window, `Tray.start` and Model; only the icon, the lock call and Tk's loop are not."""
        try:
            tk.Tk().destroy()
        except tk.TclError as error:
            self.skipTest(f"no display: {error}")
        self.addCleanup(gc.collect)              # when this fails, the error holds the window until the test has ended
        made, real = [], tray.Tray

        def make(*args):
            made.append(real(*args))
            return made[0]

        def loop(root):
            root.report_callback_exception = lambda kind, value, trace: self.fail(f"{kind.__name__}: {value}")
            try:
                steps(made[0])
            finally:
                for timer in root.tk.call("after", "info"):
                    root.after_cancel(timer)
                made[0].model.close()
                root.destroy()
        kernel = types.SimpleNamespace(CreateMutexW=lambda *a: 5, GetLastError=lambda: 0)
        windll = types.SimpleNamespace(kernel32=kernel, shcore=mock.Mock(), shell32=mock.Mock())
        pystray = types.SimpleNamespace(Icon=test_window.Icon, Menu=test_window.Menu, MenuItem=test_window.Item)
        try:
            with mock.patch.object(tray, "ctypes", types.SimpleNamespace(windll=windll)), \
                    mock.patch.dict(sys.modules, {"pystray": pystray}), mock.patch.object(tray, "Tray", make), \
                    mock.patch.object(tray.tk.Tk, "mainloop", loop), mock.patch.object(tray.os, "_exit"):
                tray.main()
            self.assertEqual(len(made), 1)
        finally:
            made.clear()
            gc.collect()        # Tk's remains must be freed on the thread that made them: in another one Tcl ends the process

    def settle(self, model):
        """What is on its way has come back and is taken in."""
        for data in model.data.values():
            for _, future in data["pending"]:
                future.exception(timeout=30)
        model.drain()

    def test_nothing_of_the_window_is_left_for_another_thread_to_free(self):
        done = subprocess.run([sys.executable, "-c", FORCED], cwd=Path(__file__).parent, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        said = done.stdout + done.stderr
        self.assertNotIn("Tcl_AsyncDelete", said)
        self.assertEqual(done.returncode, 0, said)
        if "no display" in said:
            self.skipTest("no display")
        self.assertIn("collected\nForced [] []\nFails [] [", said)
        self.assertIn("on purpose", said)

    def test_a_file_that_does_not_read_is_one_line_until_it_reads_again(self):
        self.sessions(self.logged("quiet", 20))
        path, whole = self.home / "state.json", {"settings": {"lead_tools": True, "owner": "Ann"}}
        pauses = [json.dumps({**whole, "paused_until": until}).encode()
                  for until in ("soon", "9999-12-31T23:59:00-08:00", "0001-01-01T00:00:00+14:00")]
        for torn in (b"{ torn", b"[]", b"[" * 100_000, *pauses):
            cachewarmer._unread_said = False                  # another tray
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(torn)

            def ticks(shown, visible):
                with mock.patch.object(shown.window, "visible", lambda: visible), \
                        mock.patch.object(shown.window, "render"):
                    for _ in range(3):
                        shown.minute()
                        self.settle(shown.model)

            def steps(shown):
                model = shown.model
                self.settle(model)
                ticks(shown, False)
                model.open_costs()
                model.set_warm(model.here, QUIET, False)      # a click, sent again at every minute
                ticks(shown, True)
                if torn not in pauses:                     # a nonsense pause lets a click be written
                    self.assertEqual(path.read_bytes(), torn)
                self.assertIn(f"{tray.titled(model.here)} sessions could not be listed.", model.view()["notes"])
                [line] = [line for line in self.said() if not line.startswith("change: ")]
                self.assertTrue(line.startswith("state: not read: "), line)
                for visible in (True, False):                 # mended, and torn again: that is news
                    self.save(**whole)
                    ticks(shown, visible)
                    self.assertEqual(model.data[model.here]["error"], not visible)      # closed: nothing is listed
                    path.write_bytes(torn)
                    ticks(shown, visible)
                self.assertEqual(len([line for line in self.said() if "not read" in line]), 3, self.said())
            self.runs(steps)
            (self.home / "cachewarmer.log").unlink()

    def test_an_entry_with_an_impossible_time_stays_in_the_file_and_is_said_once(self):
        never = "9999-12-31T23:59:00-23:00"
        wait = {"until": never, "file": None, "thread": None, "at": ago(60)}
        for entry in ({"goals": {GOAL: {"file": "g.md", "every": 15, "since": never}}}, {"waits": {GOAL: wait}},
                      {"handoff": {GOAL: {"told_at": never}}}):
            self.before()
            self.edit_state(**entry)
            saved = (self.home / "state.json").read_bytes()
            for args in (("set", QUIET, "on"), ("pause", "--until", "23:59"), ("resume",), ("park", QUIET),
                         ("goal", "pace", "off", "--id", GOAL)):
                done = self.run_cli(*args, "--by", "owner")
                self.assertEqual(done.returncode, 1, args)
                self.assertIn("OverflowError", done.stderr, args)
                self.assertEqual((self.home / "state.json").read_bytes(), saved, args)
            (self.home / "cachewarmer.log").unlink(missing_ok=True)
            cachewarmer._unread_said = False                  # another tray

            def steps(shown):
                for _ in range(3):
                    shown.model.refresh()
                    self.settle(shown.model)
                self.assertIn(f"{tray.titled(shown.model.here)} sessions could not be listed.", shown.model.view()["notes"])
            self.runs(steps)
            self.assertEqual(self.said(), ["state: not read: OverflowError: date value out of range"])
            self.assertEqual((self.home / "state.json").read_bytes(), saved)

    def test_what_else_fails_on_this_machine_is_still_said(self):
        self.home_of("Ann")

        def steps(shown):
            self.settle(shown.model)
            with mock.patch.object(cachewarmer, "listing", side_effect=RuntimeError("no daemon")):
                shown.model.refresh()
                self.settle(shown.model)
            self.assertTrue(self.said()[-1].endswith(" list failed: RuntimeError: no daemon"), self.said())
        self.runs(steps)

    def test_a_torn_file_stops_no_tray_and_loses_no_change_for_the_other_machine(self):
        self.home_of("Ann", settings={"host": "other"})
        whole = (self.home / "state.json").read_bytes()
        waiting = {"other": [[["set", "abc-1", False], None]]}
        cachewarmer.save_pending(waiting)
        (self.home / "state.json").write_bytes(b"{ torn")
        self.assertEqual(self.start(), b"{ torn")
        self.assertEqual((self.home / "state.json").read_bytes(), b"{ torn")
        [line] = self.log().splitlines()
        self.assertIn(" state: not read: JSONDecodeError: ", line)
        model = tray.Model(tray.backends())
        model.retry()
        self.assertEqual(cachewarmer.load_pending(), waiting)
        (self.home / "state.json").write_bytes(whole)         # mended while that tray runs
        model.retry()
        self.assertEqual(cachewarmer.load_pending(), waiting)
        self.home_of("Ann")                                   # no second machine any more
        model.retry()
        self.assertEqual(cachewarmer.load_pending(), {})


class NeverHadThem(Case):
    def test_no_command_writes_an_old_name(self):
        for state in (None, {"owner_set": {}, "settings": {"lead_tools": True, "owner": "Ann"}}):
            (self.home / "state.json").unlink(missing_ok=True)
            if state:
                self.save(**state)
            by = ("--by", "owner")
            for args in (("set", QUIET, "off", *by), ("set", QUIET, "on", *by), ("pause", "--until", "23:59", *by),
                         ("resume", *by), ("park", QUIET, *by), ("register", "--purpose", "lead of x", "--id", QUIET, *by),
                         ("goal", "pace", "off", "--id", QUIET, *by), ("list", "--json"), ("check",), ("check", "--short"),
                         ("daily",), ("doctor",)):
                self.run_cli(*args)
                saved = self.state()
                self.assertEqual([key for key in saved if key.startswith("max_")], [], args)
            self.assertEqual("owner_set" in saved, True)


class OlderWord(Case):
    def test_a_saved_needs_max_is_kept_and_read_as_needs_owner(self):
        for kind in ("needs_max", "needs_owner"):
            said = {"kind": kind, "text": "A or B?", "at": ago(5)}
            now = {**said, "kind": "needs_owner"}
            self.home_of("Ann", goals={QUIET: {"file": "g.md", "every": 15, "since": ago(300), "last_reply": said}})
            self.assertEqual(cachewarmer.load_state()["goals"][QUIET]["last_reply"], now)
            [row] = json.loads(self.ran("list", "--json"))["sessions"]
            self.assertEqual((row["state"], row["goal"]["last_reply"]), ("needs_owner", now))
            cachewarmer._update(lambda state: None)
            self.assertEqual(self.state()["goals"][QUIET]["last_reply"], now)
            self.assertNotIn("dropped", self.log() if (self.home / "cachewarmer.log").exists() else "")


if __name__ == "__main__":
    unittest.main()
