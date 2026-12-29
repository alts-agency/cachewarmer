"""What runs on GitHub's runners alone: the guards of the ci_ files, how ci_install.py runs a command, its walks of Windows,
of Linux, there also by cron, and of a Mac, how long ci_before.py waits before these and when it lets the Mac's run, and the workflow. Nothing here installs. The real install lines run in the built environment of test_install_ps1.py, one without
Prime and one with a fault in the script, both with both test variables, so that they could make no task and touch no
variable of the account."""
import contextlib
import importlib.util
import io
import json
import os
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401  (puts the program on the path)
import cachewarmer
import ci_before
import fake_prime
import install
import scratch
from test_install_ps1 import NO_PRIME, Place
from test_uninstall_ps1 import ABSENT, SWITCHED_OFF

ROOT = scratch.ROOT
RUNNER = {"CI": "true", "GITHUB_ACTIONS": "true"}
WORKFLOW = ROOT / ".github/workflows/clean.yml"
PUSHED = ["install.ps1", "uninstall.ps1", "install.sh", "uninstall.sh", "install.py", "tray.pyw", "requirements.txt",
          "tests/ci_*.py", ".github/workflows/clean.yml"]
REAL_PATH = os.environ["PATH"]
SERVED = ("install.ps1", "uninstall.ps1", "install.sh", "uninstall.sh", "install.py")      # what a faked walk needs of the commit
with mock.patch.dict(os.environ, RUNNER):
    import ci_install
    import ci_tray
ci_install.PRIME = ROOT / "tmp/no prime here"         # step e moves it aside: never the one of whoever runs the tests
REAL_STAND_IN = ci_install.stand_in
REAL_PRIME = b"Prime's own program"
PING = "CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed 6:53am, with no tool call."
needs_pillow = unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow is not here")

# prints, leaves a child that holds its output until `go` is there, and ends
LEAVES_A_CHILD = """import subprocess, sys
print('the answer', flush=True)
subprocess.Popen([sys.executable, '-c', '''import pathlib, sys, time
folder = pathlib.Path(sys.argv[1])
until = time.time() + 20
while time.time() < until and not (folder / "go").exists():
    time.sleep(0.1)
(folder / "ended").touch()''', sys.argv[1]])
"""


class XWindow:
    """A window of the stand-in for an X screen."""
    def __init__(self, kind, title, viewable, place=(0, 0, 1, 1)):
        self.kind, self.title, self.viewable, self.place = kind, title, viewable, place
        self.got, self.refuses, self.gone = [], False, False         # the events, with their masks

    def get_wm_class(self):
        if self.gone:
            raise XScreen.Error("BadWindow")
        return self.kind and (self.kind, "of any program")

    def get_wm_name(self):
        return self.title

    def get_attributes(self):
        return SimpleNamespace(map_state=2 if self.viewable else 0)

    def get_geometry(self):
        left, top, right, bottom = self.place
        return SimpleNamespace(x=0, y=0, width=right - left, height=bottom - top)

    def send_event(self, event, event_mask, onerror):
        self.got.append((event, event_mask))
        if self.refuses:
            onerror("BadWindow")


class XScreen:
    """A stand-in for python-xlib and the X screen of DISPLAY. A click opens the icon's window `opens_after` seconds later."""
    PLACE = (40, 30, 90, 70)

    class Error(Exception):
        pass

    class NoDisplay(Exception):
        pass

    class Caught:
        error = None

        def __call__(self, error, request=None):
            self.error = error

        def get_error(self):
            return self.error

    def __init__(self, now, opens_after=0):
        self.now, self.opens_after, self.there = now, opens_after, True
        self.icon = XWindow("CacheWarmerSystemTrayIcon", "CacheWarmer", False)
        self.other = XWindow("editor", "a text", True)
        self.nameless = XWindow(None, None, True)
        self.opened = XWindow("tray.pyw", "CacheWarmer", False, self.PLACE)      # its program makes it, and shows it later
        self.windows = [self.nameless, self.other, self.icon, self.opened]
        self.clicked = None
        self.root = SimpleNamespace(query_tree=self.query_tree, translate_coords=lambda window, x, y: SimpleNamespace(
            x=window.place[0] + x, y=window.place[1] + y))

    def query_tree(self):
        if self.icon.got and self.clicked is None:
            self.clicked = self.now()
        self.opened.viewable = (self.clicked is not None and self.opens_after is not None
                                and self.now() >= self.clicked + self.opens_after)
        return SimpleNamespace(children=list(self.windows))

    def connect(self):
        if not self.there:
            raise self.NoDisplay('Bad display name ""')
        return SimpleNamespace(screen=lambda: SimpleNamespace(root=self.root), sync=lambda: None)

    def modules(self):
        error = SimpleNamespace(XError=self.Error, DisplayError=self.NoDisplay, CatchError=self.Caught)
        constants = SimpleNamespace(IsViewable=2, CurrentTime=0, NONE=0, NoEventMask=0)
        event = SimpleNamespace(ButtonPress=lambda **fields: SimpleNamespace(type=4, **fields))
        return {"Xlib": SimpleNamespace(X=constants, error=error, display=SimpleNamespace(Display=self.connect)),
                "Xlib.protocol": SimpleNamespace(event=event)}

    def ci_tray(self, args, clock, image=None):
        """ci_tray.py itself on this screen, whose picture is `image`: what it ended with, None or a sentence."""
        ci_tray.x_display.cache_clear()
        grab = mock.patch("PIL.ImageGrab.grab", return_value=image) if image else contextlib.nullcontext()
        with (mock.patch.dict(sys.modules, self.modules()), mock.patch("sys.platform", "linux"),
              mock.patch.object(ci_tray, "time", clock), grab as grabbed):
            try:
                ci_tray.main(args)
                said = None
            except SystemExit as ended:
                said = ended.code
            finally:
                ci_tray.x_display.cache_clear()
        if grabbed and grabbed.called:
            grabbed.assert_called_once_with(xdisplay="")
        return said


class MacScreen:
    """A stand-in for osascript and Quartz: the process 40 has Tk's menu in the first menu bar and the icon in the second. The
    entry of the icon's menu opens its window `opens_after` seconds later. `osascript` answers only the scripts of ci_tray.py.
    The screen is 200 x 150 points; `scale` times as many pixels are in its picture."""
    BOUNDS = {"X": 40.0, "Y": 20.0, "Width": 100.0, "Height": 90.0}         # of the opened window
    INSIDE = (50, 60, 130, 100)                                             # without title bar and corners
    PROCESS = "tell first process whose unix id is "
    APP = ["About Python", "missing value", "Quit"]
    MENU = ["Open CacheWarmer", "missing value", "Pause all until 07:00", "Resume all", "missing value", "Quit"]

    def __init__(self, now, opens_after=0, closes_after=1000):
        self.now, self.opens_after, self.closes_after = now, opens_after, closes_after
        self.menus = {(1, 1): self.APP, (1, 2): self.APP, (2, 1): self.MENU}
        self.closed = set()                     # the items whose menu is listed only once it is open
        self.fault = lambda asked: None         # may raise, or give what osascript ends with
        self.asked, self.chosen = [], None      # `list`, or what was clicked; and when the entry was
        self.scale, self.grabbed = 1, []        # when the screen was
        self.before, self.after = lambda: self.desktop(), lambda: self.with_window((90, 80))       # what a grab gives, or raises
        self.others = [self.window(1, 40, 25), self.window(2, 99, 0), self.window(3, 40, 101), self.window(4, 40, 0, None)]

    @staticmethod
    def window(number, process, layer, on_screen=True):
        window = {"kCGWindowNumber": number, "kCGWindowOwnerPID": process, "kCGWindowLayer": layer, "kCGWindowAlpha": 1.0,
                  "kCGWindowBounds": MacScreen.BOUNDS if number == 5 else {"X": 0.0, "Y": 0.0, "Width": 9.0, "Height": 9.0}}
        return window if on_screen is None else {**window, "kCGWindowIsOnscreen": on_screen}

    def windows(self, option, window):
        assert (option, window) == (0, 0)
        is_open = (self.chosen is not None and self.opens_after is not None
                   and self.chosen + self.opens_after <= self.now() < self.chosen + self.closes_after)
        return [*self.others, *([self.window(5, 40, 0)] if is_open else [])]

    def desktop(self, *points):
        """A wallpaper of many colours, black at these points."""
        from PIL import Image
        image = Image.linear_gradient("L").resize((200, 150)).convert("RGBA")
        for point in points:
            image.putpixel(point, (0, 0, 0, 255))
        return image.resize((200 * self.scale, 150 * self.scale), Image.Resampling.NEAREST)

    def with_window(self, *points):
        """The same with the opened window, as a Mac draws it: a title bar with a button, round corners through which the
        wallpaper is seen, and white but for these points."""
        from PIL import Image, ImageDraw
        image = self.desktop().resize((200, 150), Image.Resampling.NEAREST)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((40, 20, 139, 109), 10, "white")
        draw.rounded_rectangle((40, 20, 139, 47), 10, "silver")
        draw.ellipse((48, 28, 58, 38), "red")
        for point in points:
            image.putpixel(point, (0, 0, 0, 255))
        return image.resize((200 * self.scale, 150 * self.scale), Image.Resampling.NEAREST)

    def grab(self):
        self.grabbed.append(self.now())
        return self.before() if self.chosen is None else self.after()

    def osascript(self, args, **kwargs):
        program, option, script = args
        assert (program, option, kwargs["timeout"]) == ("/usr/bin/osascript", "-e", 30)
        assert script.count("process") == script.count("first process whose unix id is 40") == 1, script
        click = re.fullmatch(r'tell application "System Events" to tell \(first process whose unix id is 40\) to click '
                             r'(?:menu item "(.*)" of menu 1 of )?menu bar item (\d) of menu bar (\d)', script)
        if not click:
            assert " click " not in script and self.PROCESS in script, script
        entry, place = click and click[1], click and (int(click[3]), int(click[2]))
        self.asked.append((place, entry) if click else "list")
        if ended := self.fault(self.asked[-1]):
            return ended
        if not click:
            return CompletedProcess(args, 0, "\n".join("\t".join(map(str, (*at, *([] if at in self.closed else entries))))
                                                      + ("\t" if at in self.closed else "")
                                                      for at, entries in self.menus.items()) + "\n", "")
        if entry is None:
            self.closed.discard(place)
        else:
            assert entry in self.menus[place] and place not in self.closed
            self.chosen = self.now()
        return CompletedProcess(args, 0, "menu bar item 1 of menu bar 2 of application process Python\n", "")

    def ci_tray(self, args, clock):
        """ci_tray.py itself on this screen: what it ended with, None or a sentence."""
        main = SimpleNamespace(size=SimpleNamespace(width=200.0, height=150.0))
        quartz = SimpleNamespace(CGWindowListCopyWindowInfo=self.windows, kCGWindowListOptionAll=0, kCGNullWindowID=0,
                                 CGMainDisplayID=lambda: 1, CGDisplayBounds={1: main}.get)
        with (mock.patch.dict(sys.modules, Quartz=quartz), mock.patch("sys.platform", "darwin"),
              mock.patch.object(ci_tray.subprocess, "run", self.osascript),
              mock.patch("PIL.ImageGrab.grab", self.grab), mock.patch.object(ci_tray, "time", clock)):
            try:
                return ci_tray.main(args)
            except SystemExit as ended:
                return ended.code


def picture_of_a_screen(*points):
    """A screen of two colours, whose part under the window is white but for these points."""
    from PIL import Image
    image = Image.new("RGB", (100, 80), "navy")
    image.paste("green", (0, 70, 100, 80))
    image.paste("white", XScreen.PLACE)
    for point in points:
        image.putpixel(point, (0, 0, 0))
    return image


class Folder(unittest.TestCase):
    def setUp(self):
        tempfile.gettempdir()           # Python keeps the first answer: not one of a walk, whose folder goes
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.shown = io.StringIO()
        for stream in (redirect_stdout(self.shown), redirect_stderr(io.StringIO())):      # the second: the server's log
            stream.__enter__()
            self.addCleanup(stream.__exit__, None, None, None)


class Guards(unittest.TestCase):
    def test_without_both_variables_neither_goes_on_and_the_sentence_names_what_is_missing(self):
        # not as `__main__`: were a guard gone, this would still install nothing and show no icon
        for name in ("ci_install.py", "ci_tray.py"):
            for there in ({}, {"CI": "true"}, {"GITHUB_ACTIONS": "true"}, {"CI": "1", "GITHUB_ACTIONS": "true"}):
                with self.subTest(name=name, there=there), mock.patch.dict(os.environ, there):
                    for variable in RUNNER.keys() - there.keys():
                        os.environ.pop(variable, None)
                    with self.assertRaises(SystemExit) as ended:
                        runpy.run_path(str(ROOT / "tests" / name), run_name="looked at")
                    said = ended.exception.code         # a text: Python prints it and ends with 1
                    self.assertTrue(said.startswith(name), said)
                    self.assertEqual({variable for variable in RUNNER if f"{variable}=true" in said},
                                     {variable for variable in RUNNER if there.get(variable) != "true"})
                    self.assertEqual(len(said.splitlines()), 1)

    @needs_pillow
    def test_without_both_variables_no_picture_is_made(self):
        # process 0 has no window: were the guard gone, nothing would be clicked, and the grab is a stand-in
        with (tempfile.TemporaryDirectory(dir=ROOT / "tmp") as folder, mock.patch.dict(os.environ),
              mock.patch("PIL.ImageGrab.grab") as grab, mock.patch("sys.argv", ["ci_tray.py", f"{folder}/a/windows.png", "0"])):
            for variable in RUNNER:
                os.environ.pop(variable, None)
            with self.assertRaisesRegex(SystemExit, "takes a picture of the screen, so it runs only on a GitHub runner"):
                runpy.run_path(str(ROOT / "tests/ci_tray.py"), run_name="__main__")
            self.assertEqual(os.listdir(folder), [])
        grab.assert_not_called()


class Run(Folder):
    def test_a_child_that_is_left_running_is_not_waited_for(self):
        done = ci_install.run([sys.executable, "-c", LEAVES_A_CHILD, str(self.folder)])
        ended = self.folder / "ended"
        try:
            self.assertFalse(ended.exists(), "it waited for the child")
        finally:
            (self.folder / "go").touch()
            until = time.time() + 30
            while not ended.exists() and time.time() < until:
                time.sleep(0.05)
        self.assertEqual((done.returncode, done.stdout), (0, "the answer\n"))

    def test_one_that_runs_past_its_time_fails_and_shows_what_it_printed(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            ci_install.run([sys.executable, "-c", "import time; print('so far', flush=True); time.sleep(60)"], timeout=5)
        self.assertIn("(still running after 5 seconds)\nso far\n", self.shown.getvalue())

    def test_what_is_left_of_the_time_around_it_ends_a_command_sooner_and_then_none_starts(self):
        with ci_install.allowed(3):
            with self.assertRaisesRegex(ci_install.TimeUp, "still running: "):
                ci_install.run([sys.executable, "-c", "import time; print('so far', flush=True); time.sleep(60)"])
            self.assertIn("(still running after 3 seconds)\nso far\n", self.shown.getvalue())
            with self.assertRaisesRegex(ci_install.TimeUp, "not started any more: "):
                ci_install.run([sys.executable, "-c", f"open({str(self.folder / 'began')!r}, 'w')"])
            with ci_install.allowed(30):            # as for the logs: a time of its own
                self.assertEqual(ci_install.run([sys.executable, "-c", "print('a log')"]).stdout, "a log\n")
        self.assertFalse((self.folder / "began").exists())
        self.assertEqual(ci_install.left(), float("inf"))

    def test_stdout_and_stderr_come_apart_and_are_both_shown(self):
        program = [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(4)"]
        done = ci_install.run(program)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (4, "out\n", "err\n"))
        self.assertIn("(exit 4)\nout\nerr\n", self.shown.getvalue())
        with self.assertRaises(subprocess.CalledProcessError):
            ci_install.run(program, check=True)
        self.assertEqual(self.shown.getvalue().count("(exit 4)\nout\nerr\n"), 2)

    def test_what_is_typed_in_arrives(self):
        done = ci_install.run([sys.executable, "-c", "print(input())"], input="a line\n")
        self.assertEqual(done.stdout, "a line\n")


def write_state(home, **new):
    """What the installed program writes, beside what is there."""
    path = home / "state.json"
    path.write_text(json.dumps({**(json.loads(path.read_text()) if path.exists() else {"off": ["his"]}), **new}))


class Program:
    """The installed program in a faked walk: the switch, the pause, and what a check asks of the program at Prime's path."""
    SENDS = (("active-still", PING),)           # what a check sends where the stand-in lists a session that is due
    DUE = 38                                    # minutes

    def asks_prime(self, *argv):
        """What the program at Prime's path answers. Real Prime was never opened."""
        if self.prime.read_bytes() == REAL_PRIME:
            return '{"sessions": []}'
        return fake_prime.run(list(argv), {"FAKE_DIR": str(self.prime.with_name(ci_install.STAND_IN))})[1]

    def pings(self):
        for session in json.loads(self.asks_prime("sessions", "--json"))["sessions"]:
            idle = datetime.now().astimezone() - datetime.fromisoformat(session["modified"])
            if idle >= timedelta(minutes=self.DUE):
                for to, text in self.SENDS:
                    self.asks_prime("send", "--follow-up", to, text)

    def real_prime_is_back(self):
        self.assertEqual(self.prime.read_bytes(), REAL_PRIME)
        self.assertEqual([path.name for path in self.prime.parent.iterdir() if path.name.endswith(".real")], [])

    def write_pause(self, args, env):
        self.real_prime_is_back()
        write_state(self.home, paused_until=args[args.index("--until") + 1])
        return self.program_ended(args)

    def write_switch(self, args, env):
        self.assertEqual(args[2:], ["set", ci_install.SWITCHED, "off", "--by", "the user"])
        write_state(self.home, off=["his", ci_install.SWITCHED])
        return self.program_ended(args)


class Pinged:
    """Step e, for every walk. `WHO`: who runs the check."""

    def test_the_one_ping_is_printed_and_the_real_prime_is_back(self):
        self.walk()
        self.assertEqual(self.shown.getvalue().count(
            f'\nthe one ping that the checks of {self.WHO} sent: ["send", "--follow-up", "active-still", "{PING}"]\n'), 1)
        self.real_prime_is_back()

    def test_no_ping_or_another_or_two_fail_and_are_counted(self):
        good = ("active-still", PING)
        for sends, count in (((), 0), ((("durable-still", PING),), 1), ((("active-still", "CacheWarmer goal ping"),), 1),
                             ((good, good), 2), ((good, ("another", PING)), 2)):
            with self.subTest(sends=sends):
                self.setUp()
                self.SENDS = sends
                said = self.fails()
                self.assertTrue(said.startswith(f"e. pings that the checks of {self.WHO} sent: {count}; wanted is one, "), said)
                self.assertFalse((self.home / "state.json").exists())        # it went no further
                self.real_prime_is_back()

    def test_a_prime_that_is_a_link_is_the_same_link_after_step_e(self):
        real = self.folder / "versions/prime-agent"
        real.parent.mkdir()
        real.write_bytes(REAL_PRIME)
        try:
            (self.folder / "a link").symlink_to(real)
        except OSError:
            self.skipTest("this account may make no links")
        self.brings_prime = lambda: self.prime.symlink_to(real)
        self.walk()
        self.assertEqual((os.readlink(self.prime), real.read_bytes()), (str(real), REAL_PRIME))

    def test_the_real_prime_is_back_when_the_stand_in_cannot_take_its_place(self):
        def makes_none(folder):
            return folder / "none"
        with mock.patch.object(ci_install, "stand_in", makes_none), self.assertRaises(FileNotFoundError):
            self.walk()
        self.real_prime_is_back()


class QuarterHour:
    """Step e, for the walks whose check comes at a quarter hour."""

    def test_a_check_that_was_running_when_the_stand_in_came_does_not_count(self):
        check, came = self.check, []

        def first_without_the_stand_in(at):
            if at == self.QUARTER - 300:
                came.append(at)
                self.stamp(at)
            else:
                check(at)
        self.check, self.checks = first_without_the_stand_in, [self.QUARTER - 300, self.QUARTER]
        self.walk()
        self.assertEqual(came, [self.QUARTER - 300])
        shown = self.shown.getvalue()
        self.assertIn("\na check after 100 seconds does not count: it asked real Prime\ncheck 1 came after 400 seconds\n", shown)
        self.assertIn("\nthe one ping that ", shown)


class Updated:
    """Step g, for the walks with an icon. `again`: what the second install does besides."""
    GONE = f"g. state.json does not have {ci_install.SWITCHED} in off any more"

    def test_the_line_of_step_g_and_its_environment_are_those_of_step_c(self):
        self.walk()
        (before, _, _), first, second = [typed for typed in self.lines if "/install." in typed[0] and "127.0.0.1" in typed[0]]
        self.assertEqual(first, second)
        self.assertEqual(before, first[0])
        self.assertIn("CACHEWARMER_ZIP", first[1])

    def test_a_setting_that_the_update_loses_fails_and_is_named(self):
        other = "2026-01-02T03:04:00+00:00"
        for lost, found in ((lambda: write_state(self.home, off=["his"]), self.GONE),
                            (lambda: write_state(self.home, paused_until=None), "g. state.json has a pause until None, not until "),
                            (lambda: write_state(self.home, paused_until=other), f"g. state.json has a pause until {other}, not until "),
                            (lambda: (self.home / "state.json").unlink(), "g. state.json does not have his in off any more")):
            with self.subTest(found=found):
                self.setUp()
                self.again = lost
                self.assertTrue(self.fails().startswith(found))
                self.assertTrue((self.home / "venv").exists())          # it went no further

    def test_a_second_line_that_does_not_work_or_does_not_update_fails(self):
        for name, value, found in (("last", "Not everything works yet: no.", "g. the last line of the install is: Not everything works yet: no."),
                                   ("doctor", [*self.DOCTOR[:3], "FAIL last check: old"], "g. FAIL last check: old"),
                                   ("updating", "Installing", "g. the install line did not say that it is updating")):
            with self.subTest(name=name):
                self.setUp()
                self.again = lambda: setattr(self, name, value)
                self.assertEqual(self.fails(), found)

    def test_a_switch_that_was_refused_fails_and_nothing_is_installed_again(self):
        self.switch = lambda args, env: self.program_ended(args)
        self.assertEqual(self.fails(), f"g. {ci_install.SWITCHED} was not switched off")
        self.assertEqual(sum("/install." in line and "127.0.0.1" in line for line, *_ in self.lines), 2)

    def test_a_removal_that_takes_the_switch_or_the_pause_fails(self):
        for lost, found in ((lambda: write_state(self.home, off=["his"]), self.GONE.replace("g. ", "h. ")),
                            (lambda: write_state(self.home, paused_until=None), "h. state.json has a pause until None, not until ")):
            with self.subTest(found=found):
                self.setUp()
                self.spoils = lost
                self.assertTrue(self.fails().startswith(found))


class Faulty:
    """For the walks with a removal: what a fault in the served scripts does to them."""

    def test_the_fault_in_the_removal_leaves_start_py_and_fails_step_h(self):
        removes = self.removes

        def by_the_script():            # it takes the programs that the served script names
            self.leaves = [name for name in ci_install.PROGRAMS if name.encode() not in self.removal]
            return removes()
        self.removes = by_the_script
        with mock.patch.dict(os.environ, FAULT="remove"):
            self.assertEqual(self.fails(), f"h. still there: {self.home / 'start.py'}")
        shown = self.shown.getvalue()
        self.assertLess(shown.index("FAULT=remove: uninstall.ps1 and uninstall.sh are served with "), shown.index("\na. "))


class Beside:
    """A stand-in for threading.Event in a faked walk: who waits for it does so by the walk's clock, which `passes` moves on, and
    never past a moment at which the thread of the pictures still has something to do."""
    def __init__(self, walk):
        self.walk, self.ended, self.wakes = walk, False, None
        walk.beside.append(self)

    def set(self):
        self.ended = True

    def is_set(self):
        return self.ended

    def wait(self, seconds):
        self.wakes = self.walk.now + seconds
        while not self.ended and self.walk.now < self.wakes:
            time.sleep(0.001)
        self.wakes = None
        return self.ended

    def passes(self, seconds):
        end = self.walk.now + seconds
        while True:
            while photographers() and not (self.wakes and self.wakes > self.walk.now):
                time.sleep(0.001)
            if self.walk.now >= end:
                return
            self.walk.now = min(end, self.wakes or end)


def photographers():
    return [thread for thread in threading.enumerate() if thread.name == ci_install.PHOTOGRAPHER]


class OwnPythons:
    """For the walks that are not a Mac's."""

    def test_no_picture_is_taken_beside_the_install_and_no_background_items_are_asked_for(self):
        with (mock.patch.object(ci_install, "pictures_of_the_install") as taken,
              mock.patch.object(ci_install, "background_items") as items):
            self.walk()
        taken.assert_not_called()
        items.assert_not_called()

    def test_no_python_is_moved_and_its_place_is_not_asked_for(self):
        with (mock.patch.object(ci_install, "pythons") as pythons, mock.patch.object(ci_install, "python_home") as home,
              mock.patch.object(ci_install, "no_python_of_its_own") as aside):
            self.walk()
        for asked in (pythons, home, aside):
            asked.assert_not_called()
        self.assertNotIn("sudo", str(self.ran))


@unittest.skipUnless((ROOT / ".git").exists(), "a copy without git has no commit to serve")
class Walk(OwnPythons, Pinged, Updated, Faulty, Program, Folder):
    """The whole walk of Windows. PowerShell, Prime, the program and the clock are faked: nothing is typed or started."""
    WHO, DUE = "the minute task CacheWarmer5m", 55
    CONSOLE = (1, "ConsoleWindowClass", "the runner's own", True, "cmd.exe (7)")
    RUNS = "CacheWarmer is running. Its icon is in the tray, next to the clock."
    DOCTOR = ["ok   prime-agent: found, 0 running sessions", "ok   1-hour cache: on", "ok   scheduled task: there",
              "ok   last check: 0 min ago"]

    def setUp(self):
        super().setUp()
        self.appdata = self.folder / "roaming"
        with mock.patch.dict(os.environ, APPDATA=str(self.appdata)):
            self.link = install.shortcut()
        for name in ("user/Documents", "user/.local/share/prime-agent", "temp/cachewarmer-old", self.link.parent):
            (self.folder / name).mkdir(parents=True)
        self.home, self.prime = self.folder / "user/.cachewarmer", self.folder / "user/.local/share/prime-agent/prime-agent.exe"
        self.makes, self.says, self.brings_prime = [], NO_PRIME, lambda: self.prime.write_bytes(REAL_PRIME)        # steps a and b
        self.last, self.doctor = self.RUNS, self.DOCTOR                      # steps c and d
        self.programs = dict.fromkeys(ci_install.TASKS, str(self.home / "venv/Scripts/pythonw.exe"))
        self.sessions = lambda: CompletedProcess([], 0, "[]\n", "")
        self.tray = f'"{self.home / "venv/Scripts/pythonw.exe"}" "{self.home / "tray.pyw"}"'
        self.tasks, self.processes, self.account = [], [(100, 1, "python tests/ci_install.py")], None      # the computer
        self.terminal = lambda: self.account                                 # what one has that Explorer opens
        self.answers, self.opened = self.write_answer, []                    # how it answers, and the files it opened
        self.now, self.checks = 1000, [1040, 1100, 1160]                     # step e: the clock, and when a check comes
        self.looks, self.windows = 0, lambda look: [self.CONSOLE]            # what each look at the screen finds, from 0 on
        self.click = lambda: CompletedProcess([], 0, "the window opened\n", "")                # step f
        self.switch, self.pause = self.write_switch, self.write_pause       # step g
        self.updating, self.again = "Updating", lambda: None
        self.leaves, self.spoils, self.stops = [], lambda: None, None        # step h
        self.lines, self.ran = [], []                                        # typed, and started otherwise
        self.real_run = ci_install.run

    def program_ended(self, args):
        return CompletedProcess(args, 0, "", "")

    def write_answer(self, folder):
        """What the .cmd file does: see Terminal."""
        has = self.terminal()
        (folder / ci_install.ANSWER).write_text("" if has is None else f"PI_CACHE_RETENTION={has}\n")

    def look(self):
        self.assertEqual((self.prime.read_bytes(), (self.home / "state.json").exists()), (b"the stand-in", False))        # step e
        self.looks += 1
        return self.windows(self.looks - 1)

    def pair(self, number):
        """One icon: the venv's Python and its child."""
        return [(number, 7, self.tray), (number + 1, number, self.tray.replace("\\", "/"))]

    def sleep(self, seconds):
        self.now += seconds
        while self.checks and self.checks[0] <= self.now:
            self.minute_check(self.checks.pop(0))

    def minute_check(self, at):
        stamp = self.home / "last_minute_check"
        stamp.touch()
        os.utime(stamp, (at, at))
        self.pings()

    def installs(self):
        """All that an install leaves, also one that updates."""
        self.real_prime_is_back()
        update = self.home.exists()
        self.home.mkdir(exist_ok=True)
        for name in ci_install.INSTALLED:
            path = self.home / name
            path.mkdir(exist_ok=True) if name in ("assets", "__pycache__", "venv") else path.write_text("")
        (self.home / "cachewarmer.log").write_text("what the log says\n")
        self.link.touch()
        self.minute_check(self.now)
        self.tasks, self.account = list(ci_install.TASKS), "long"
        self.processes = [self.processes[0], *self.pair(201 if update else 101)]
        if update:
            self.again()
        return self.updating if update else "Installing"

    def removes(self):
        """What uninstall.ps1 does, but for what it `leaves` here, and what it says."""
        self.real_prime_is_back()
        if self.stops:
            return [self.stops]
        there = [name for name in ci_install.INSTALLED if (self.home / name).exists()]
        if not there:
            return [ABSENT]
        for name in set(there) - set(self.leaves):
            path = self.home / name
            path.rmdir() if path.is_dir() else path.unlink()
        self.tasks = [name for name in self.tasks if name in self.leaves]
        if "link" not in self.leaves:
            self.link.unlink()
        self.processes = self.processes[:2 if "tray" in self.leaves else 1]
        if "long" not in self.leaves:
            self.account = None
        self.spoils()
        return [f"CacheWarmer is removed. Your settings and the log are still in {self.home}: delete that folder if you do not "
                "want them.", SWITCHED_OFF]

    def typed(self, line, env, timeout=300):
        self.lines.append((line, dict(env), timeout))
        if line == "irm https://app.primeintellect.ai/prime-agent/install.ps1 | iex":
            if self.brings_prime:
                self.brings_prime()
            return CompletedProcess([], 0, "ok: installed\n", "")
        if line.startswith("Get-ScheduledTask "):
            said = [f"{name}: {program} | Ready, Interactive, last run 1/1/2026 00:01:00, last result 7, next run soon"
                    for name, program in self.programs.items()]
            print("\n".join(said))
            return CompletedProcess([], 0, "\n".join(said) + "\n", "")
        if "Win32_Process" in line:
            said = [*(f"task {name}" for name in self.tasks), 
                    *(f"process {number} {parent} {line}" for number, parent, line in self.processes), "that is all"]
            return CompletedProcess([], 0, "\n".join(said) + "\n", "")
        if line == "[Environment]::GetEnvironmentVariable('PI_CACHE_RETENTION', 'User')":
            return CompletedProcess([], 0, "" if self.account is None else f"{self.account}\n", "")
        if served := re.fullmatch(r"irm (http://127\.0\.0\.1:\d+/uninstall\.ps1) \| iex", line):
            self.removal = urllib.request.urlopen(served[1]).read()
            self.assertTrue(self.removal.startswith(b"# Removes CacheWarmer from Windows"))
            return CompletedProcess([], 0, "\n".join(self.removes()) + "\n", "")
        self.script = urllib.request.urlopen(re.fullmatch(r"irm (http://127\.0\.0\.1:\d+/install\.ps1) \| iex", line)[1]).read()
        if not self.prime.exists():
            for name in self.makes:
                name() if callable(name) else (self.folder / name).mkdir()
            return CompletedProcess([], 0, self.says + "\n", "a line of the shell's own\n")
        with zipfile.ZipFile(env["CACHEWARMER_ZIP"]) as release:
            self.assertIn("cachewarmer/install.py", release.namelist())
        doing = self.installs()
        return CompletedProcess([], 0, f"{doing} CacheWarmer in {self.home} ...\n{self.last}\n", "")

    def run_(self, args, env=None, timeout=300, **kwargs):
        if args[0] == "git":
            return self.real_run([*args, *SERVED], env, timeout, **kwargs)
        self.ran.append((args, timeout))
        if args[0] == "explorer.exe":
            _, script = args
            self.assertTrue(os.path.isabs(script))
            self.assertEqual(Path(script).read_bytes().decode("ascii"), ci_install.ASKS.replace("\n", "\r\n"))
            self.opened.append(Path(script))
            self.answers(Path(script).parent)
            return CompletedProcess(args, 1, "", "")            # as the real one ends
        if args[0] == str(self.prime):
            return self.sessions()
        if args[1] == str(ROOT / "tests/ci_tray.py"):
            self.assertEqual((args[0], args[2:]), (str(self.home / "venv/Scripts/python.exe"),
                                                   [str(self.folder / "runner/pictures/windows.png"), "101", "102"]))
            self.real_prime_is_back()
            return self.click()
        self.assertEqual(args[:2], [str(self.home / "venv/Scripts/python.exe"), str(self.home / "cachewarmer.py")])
        if args[2] in ("set", "pause"):
            return (self.switch if args[2] == "set" else self.pause)(args, env)
        self.assertEqual(args[2:], ["doctor"])
        print("\n".join(self.doctor))
        return CompletedProcess(args, 0, "\n".join(self.doctor) + "\n", "")

    def walk(self, **inherited):
        here = {"USERPROFILE": str(self.folder / "user"), "TEMP": str(self.folder / "temp"), "TMP": str(self.folder / "temp"),
                "APPDATA": str(self.appdata), "RUNNER_TEMP": str(self.folder / "runner")}
        clock = SimpleNamespace(monotonic=lambda: self.now, sleep=self.sleep)

        def stand_in(folder):               # the .exe itself is made only on Windows: see StandIn
            (folder / "prime-agent.exe").write_bytes(b"the stand-in")
            return folder / "prime-agent.exe"
        if ci_install.stand_in is not REAL_STAND_IN:
            stand_in = ci_install.stand_in
        with (mock.patch.dict(os.environ, {**here, **inherited}), mock.patch.object(ci_install, "stand_in", stand_in),
              mock.patch.multiple(ci_install, typed=self.typed, run=self.run_, WINDOWS=True, MAC=False, HOME=self.home, PRIME=self.prime,
                                  time=clock, windows=self.look)):
            try:
                ci_install.main()
            finally:
                self.assertNotIn(ci_install.WATCH, [thread.name for thread in threading.enumerate()])
                self.assertEqual([script for script in self.opened if script.parent.exists()], [])

    def fails(self, *found):
        """It ends with these words, and the log and what Windows says of the tasks are shown."""
        with self.assertRaises(AssertionError) as failed:
            self.walk()
        for words in found:
            self.assertIn(words, str(failed.exception))
        self.assertIn("last result 7", self.shown.getvalue())
        self.assertEqual("what the log says" in self.shown.getvalue(), (self.home / "cachewarmer.log").exists())
        self.assertFalse(self.shown.getvalue().endswith("\nok\n"))
        return str(failed.exception)

    def typed_installs(self):
        return [(env, timeout) for line, env, timeout in self.lines if "/install.ps1" in line and "127.0.0.1" in line]

    def test_all_steps_pass(self):
        self.makes = ["temp/of-another-program"]
        self.walk()
        self.assertTrue(self.script.startswith(b"# Installs CacheWarmer on Windows"))
        self.assertNotIn(b"\r", self.script)
        self.assertEqual(re.findall(r"(?m)^([a-z])\. ", self.shown.getvalue()), ["a", "b", "c", "d", "e", "f", "g", "h"])
        self.assertEqual(re.findall(r"(?m)^step (.*)$", self.shown.getvalue()), [
            "a took 0 seconds", "b took 0 seconds", "c took 0 seconds", "d took 0 seconds", "e took 100 seconds",
            "f took 0 seconds", "g took 0 seconds", "h took 0 seconds"])
        self.assertTrue(self.shown.getvalue().endswith("\nthe walk took 100 of its 1080 seconds\nok\n"))
        self.assertEqual(self.ran[0], ([str(self.prime), "sessions", "--json"], 60))
        self.assertEqual([timeout for line, _, timeout in self.lines if line.startswith("irm ")], [300, 600, 600, 600, 300, 300])
        self.assertEqual(json.loads((self.home / "state.json").read_text())["off"], ["his", ci_install.SWITCHED])

    def test_explorer_opens_a_new_terminal_in_the_steps_d_g_and_h(self):
        self.walk()
        self.assertEqual(len(set(self.opened)), 3)
        self.assertEqual(re.findall(r"(?m)^(?:step (\w) took|a new terminal has PI_CACHE_RETENTION: (.*)$)", self.shown.getvalue()), [
            ("a", ""), ("b", ""), ("c", ""), ("", "['long']"), ("d", ""), ("e", ""), ("f", ""), ("", "['long']"), ("g", ""),
            ("", "none"), ("h", "")])

    def test_a_new_terminal_that_is_not_on_the_one_hour_cache_fails_though_the_account_is(self):
        for has, said in ((None, "none"), ("short", "['short']")):
            with self.subTest(has=has):
                self.setUp()
                self.terminal = lambda: has
                self.assertEqual(self.fails(), f"d. PI_CACHE_RETENTION of a new terminal is not long, but {said}")
                self.assertEqual(self.account, "long")
        self.setUp()
        self.again = lambda: setattr(self, "terminal", lambda: None)
        self.assertEqual(self.fails(), "g. PI_CACHE_RETENTION of a new terminal is not long, but none")

    def test_a_new_terminal_that_does_not_have_after_the_removal_what_the_account_had_before_the_install_fails(self):
        still = "h. a new terminal still has PI_CACHE_RETENTION: ['long']"
        for before, has, found in ((None, "long", still), ("short", "long", still), ("short", "short", None),
                                   ("short", None, "h. a new terminal has no PI_CACHE_RETENTION, which was short before the install")):
            with self.subTest(before=before, has=has):
                self.setUp()
                self.account = before
                self.spoils = lambda: (setattr(self, "account", before), setattr(self, "terminal", lambda: has))
                if found:
                    self.assertEqual(self.fails(), found)
                else:
                    self.walk()

    def test_a_new_terminal_that_does_not_answer_or_not_wholly_fails_after_30_seconds(self):
        def half(folder):
            (folder / f"{ci_install.ANSWER}.part").write_text("PI_CACHE_RETENTION=lo")

        def hangs(folder):
            self.now += 30
            raise subprocess.TimeoutExpired("explorer.exe", 30)
        for answers in (lambda folder: None, half, hangs):
            with self.subTest(answers=answers):
                self.setUp()
                self.answers = answers
                self.assertEqual(self.fails(), "d. no new terminal answered within 30 seconds after Explorer was asked to open one")
                self.assertAlmostEqual(self.now, 1030)

    def test_an_answer_that_comes_late_is_waited_for_but_not_past_the_time_of_the_walk(self):
        sleep = self.sleep

        def answers_late(seconds):
            sleep(seconds)
            if self.now >= 1029 and len(self.opened) == 1 and self.opened[0].parent.exists():
                self.write_answer(self.opened[0].parent)
        self.answers = lambda folder: self.write_answer(folder) if len(self.opened) > 1 else None
        self.sleep = answers_late
        self.walk()
        self.assertIn("\nstep d took 29 seconds\n", self.shown.getvalue())
        self.setUp()
        self.sleep = sleep
        self.sessions = lambda: setattr(self, "now", 2070) or CompletedProcess([], 0, "[]\n", "")
        self.checks, self.answers = [], lambda folder: None
        self.assertEqual(self.fails(), "d. this step was cut, 1080 of the walk's 1080 seconds are used; no new terminal answered so far")

    def test_a_folder_or_another_sentence_before_prime_fails_and_is_named(self):
        for makes, says, found in ((["user/.cachewarmer"], NO_PRIME, ".cachewarmer"),
                                   (["temp/cachewarmer-0a1b"], NO_PRIME, "cachewarmer-0a1b"),
                                   ([], "Install stopped: no.", "Install stopped: no."),
                                   ([], f"{NO_PRIME}\nand more", "and more")):
            with self.subTest(found=found):
                self.setUp()
                self.makes, self.says = makes, says
                with self.assertRaises(AssertionError) as failed:
                    self.walk()
                self.assertIn(found, str(failed.exception))
                self.assertNotIn("cachewarmer-old", str(failed.exception))

    def test_no_prime_after_its_line_fails_and_the_install_line_is_not_typed_again(self):
        self.brings_prime = None
        self.fails("b. ", "prime-agent.exe")
        self.assertEqual(len(self.typed_installs()), 1)          # step a's
        self.assertEqual(self.ran, [])

    def test_a_prime_that_does_not_answer_is_said_and_the_walk_goes_on(self):
        self.sessions = lambda: self.real_run(
            [sys.executable, "-c", "import time; print('so far', flush=True); time.sleep(60)"], timeout=5)
        self.walk()
        shown = self.shown.getvalue()
        self.assertIn("\nso far\n", shown)
        self.assertLess(shown.index("gave no answer in 60 seconds"), shown.index("\nc. "))
        self.assertTrue(shown.endswith("\nok\n"))

    def test_a_prime_that_answers_with_an_error_is_no_fault_of_step_b(self):
        self.sessions = lambda: CompletedProcess([], 1, "", "not logged in\n")
        self.walk()

    def test_the_install_line_gets_the_zip_and_the_yes_and_never_the_test_variables(self):
        for inherited in ({}, {"CACHEWARMER_DIR": str(self.folder / "elsewhere"), "CACHEWARMER_NO_START": "1"}):
            with self.subTest(inherited=inherited):
                self.setUp()
                self.walk(**inherited)
                (before, _), (env, _), _ = self.typed_installs()
                self.assertEqual((Path(env["CACHEWARMER_ZIP"]).name, env["CACHEWARMER_ONE_HOUR"]), ("cachewarmer.zip", "yes"))
                self.assertNotIn("CACHEWARMER_ZIP", before)
                for name in ("CACHEWARMER_DIR", "CACHEWARMER_NO_START"):
                    self.assertNotIn(name, before)
                    self.assertNotIn(name, env)
                    for line, removal, _ in self.lines:
                        self.assertFalse("/uninstall.ps1" in line and name in removal)

    def test_a_line_of_doctor_that_failed_or_is_missing_fails(self):
        unread = "FAIL prime-agent: its session list cannot be read (RuntimeError: prime-agent sessions failed (exit 1))"
        for lines, found in (([unread, *self.DOCTOR[1:]], unread), (self.DOCTOR[:3], "four lines"),
                             ([*self.DOCTOR[:3], "FAIL last check: none yet"], "FAIL last check")):
            with self.subTest(found=found):
                self.setUp()
                self.doctor = lines
                self.fails(found)

    def test_another_last_line_fails_and_is_shown(self):
        for last in ("Not everything works yet: see the lines with FAIL above.", "Install stopped: Windows did not say.", ""):
            with self.subTest(last=last):
                self.setUp()
                self.last = last
                self.fails(f"the last line of the install is: {last}")

    def test_a_task_that_starts_another_program_or_is_not_there_fails(self):
        for task in ci_install.TASKS:
            for program in (r"C:\Python312\pythonw.exe", None):
                with self.subTest(task=task, program=program):
                    self.setUp()
                    self.programs[task] = program
                    if program is None:
                        del self.programs[task]
                    self.assertTrue(self.fails().endswith(f"the task {task} starts {program}"))

    def one_trace(self, name):
        """Makes what an install leaves of this name, alone. Returns how it is named."""
        if name in ci_install.TASKS:
            self.tasks = [name]
            return f"the task {name}"
        if name == "link":
            self.link.touch()
            return str(self.link)
        if name == "tray":
            self.processes.append((50, 7, self.tray))
            return f"the process {self.tray}"
        if name == "long":
            self.account = "long"
            return "PI_CACHE_RETENTION of the account, which is long"
        self.home.mkdir()
        (self.home / name).touch()
        return str(self.home / name)

    TRACES = (*ci_install.TASKS, "link", "tray", "long", *ci_install.INSTALLED)

    def test_any_one_trace_after_step_a_fails_and_is_named(self):
        for name in self.TRACES:
            with self.subTest(name=name):
                self.setUp()
                named = []
                self.makes = [lambda: named.append(self.one_trace(name))]
                with self.assertRaises(AssertionError) as failed:
                    self.walk()
                self.assertRegex(str(failed.exception), r"^a\. ")
                self.assertTrue(str(failed.exception).endswith(f"traces of an install: {named[0]}"), failed.exception)

    def test_a_question_that_windows_did_not_answer_is_not_no_trace(self):
        typed = self.typed
        self.typed = lambda line, env, **kwargs: (CompletedProcess([], 1, "", "Access is denied.\n") if "Win32_Process" in line
                                                  else typed(line, env, **kwargs))
        self.assertIn("did not say which tasks", self.fails())

    def test_fewer_than_two_checks_of_the_scheduler_fail_after_their_time(self):
        for checks, came in (([], 0), ([1050], 1), ([1050, 1241], 1)):
            with self.subTest(checks=checks):
                self.setUp()
                self.checks = checks
                self.fails(f"e. the minute task CacheWarmer5m got {came} of 2 checks through")
                self.assertEqual(self.now, 1240)
                self.real_prime_is_back()
                self.assertIn("next run soon", self.shown.getvalue())
                self.assertFalse((self.home / "state.json").exists())        # it went no further

    def test_when_the_time_of_the_walk_is_over_the_step_is_named_and_the_logs_are_shown(self):
        self.sessions = lambda: setattr(self, "now", 1900) or CompletedProcess([], 0, "[]\n", "")
        self.checks = []
        self.assertTrue(self.fails().startswith("e. this step was cut, 1080 of the walk's 1080 seconds are used; "))
        self.assertEqual(self.now, 2080)
        self.real_prime_is_back()

    def test_the_second_check_may_come_at_the_very_end(self):
        self.checks = [1050, 1240]
        self.walk()

    def test_a_ping_that_goes_after_the_second_checks_stamp_is_waited_for(self):
        pings, sleep = self.pings, self.sleep
        for after, sent in ((29, 1), (31, 0)):
            with self.subTest(after=after):
                self.setUp()
                self.checks = [1040, 1100]
                self.pings = lambda: None
                self.sleep = lambda seconds: (sleep(seconds), pings() if self.now == 1100 + after else None)
                if sent:
                    self.walk()
                    self.assertIn("\nstep e took 129 seconds\n", self.shown.getvalue())
                else:
                    self.fails("e. pings that the checks of the minute task CacheWarmer5m sent: 0; ")
                    self.assertEqual(self.now, 1130)

    def test_the_wait_for_the_ping_ends_with_the_time_of_the_walk(self):
        self.sessions = lambda: setattr(self, "now", 1960) or CompletedProcess([], 0, "[]\n", "")
        self.checks, self.SENDS = [2000, 2070], ()
        self.fails("e. pings that the checks of the minute task CacheWarmer5m sent: 0; ")
        self.assertEqual(self.now, 2080)

    def test_no_console_window_shows_in_step_e_and_what_is_no_new_visible_console_is_no_fault(self):
        for name, other in (("only the one from before", []), ("hidden", [(2, "ConsoleWindowClass", "", False, "8")]),
                            ("of another class", [(2, "Shell_TrayWnd", "", True, "8")])):
            with self.subTest(name=name):
                self.setUp()
                self.windows = lambda look: [self.CONSOLE, *(other if look else [])]
                self.walk()
                step = self.shown.getvalue().partition("\ne. ")[2].partition("\nstep e took ")[0]
                looks = int(re.search(r"(?m)^no console window showed in (\d+) looks$", step)[1])
                self.assertEqual(looks, self.looks - 1)
                self.assertGreater(looks, 0)

    def test_a_console_window_that_shows_in_a_single_look_fails_step_e_and_is_named(self):
        for kind in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"):
            with self.subTest(kind=kind):
                self.setUp()
                flash = (2, kind, "a title", True, r"C:\of\it.exe (8)")
                self.windows = lambda look: [self.CONSOLE, *([flash] if look == 1 else [])]
                self.assertEqual(self.fails(), f"e. a console window showed: class {kind}, title `a title`, process C:\\of\\it.exe (8)")
                self.assertNotIn("no console window showed", self.shown.getvalue())
                self.real_prime_is_back()

    def test_a_new_console_that_is_hidden_first_and_shown_later_fails(self):
        later, sleep = threading.Event(), self.sleep
        self.sleep = lambda seconds: (later.wait(20), sleep(seconds))
        self.windows = lambda look: (look >= 3 and later.set()) or [(2, "ConsoleWindowClass", "", look == 2, "8")] * (look > 0)
        self.assertTrue(self.fails().startswith("e. a console window showed: "))

    def test_a_look_that_fails_is_not_no_window(self):
        def windows(look):
            if look == at:
                raise OSError("Access is denied.")
            return []
        for at, name in ((0, "the first look"), (1, "look 1")):
            with self.subTest(at=at):
                self.setUp()
                self.windows = windows
                self.assertEqual(self.fails(), f"e. {name} for console windows failed: OSError: Access is denied.")
                self.real_prime_is_back()

    def test_a_console_window_in_a_step_that_fails_for_another_reason_is_shown_too(self):
        self.checks = []
        self.windows = lambda look: [(2, "ConsoleWindowClass", "a title", True, "8")] if look else []
        self.fails("e. the minute task CacheWarmer5m got 0 of 2 checks through")
        self.assertEqual(self.shown.getvalue().count("\na console window showed: class ConsoleWindowClass, title `a title`, process 8\n"), 1)

    def test_no_process_of_the_icon_fails(self):
        self.last_check = self.minute_check
        self.minute_check = lambda at: self.last_check(at) or self.processes.__delitem__(slice(1, None))
        self.assertEqual(self.fails(), "f. no process of the icon runs")

    def test_a_click_that_failed_fails_and_its_sentence_is_named(self):
        self.click = lambda: CompletedProcess([], 1, "click\n", "The window did not open.\n")
        self.assertEqual(self.fails(), "f. ci_tray.py ended with exit 1: The window did not open.")
        self.assertTrue((self.home / "venv").exists())          # it went no further

    def test_a_screen_that_gives_no_picture_fails_in_step_f_and_is_named(self):
        def grab():
            raise OSError("screen grab failed")

        def click():
            """ci_tray.py itself, once the window is open."""
            with (mock.patch.multiple(ci_tray, windows=lambda processes: [Click.OPEN], area=lambda window: Click.PLACE, grab=grab,
                                      on_top=lambda x, y: Click.OPEN[:3]),
                  self.assertRaises(SystemExit) as ended):
                ci_tray.take_picture(self.folder / "runner/pictures/windows.png", {101, 102})
            return CompletedProcess([], 1, "", f"{ended.exception.code}\n")
        self.click = click
        self.assertEqual(self.fails(), "f. ci_tray.py ended with exit 1: The screen gave no picture: screen grab failed.")

    def test_an_error_of_the_icon_or_its_window_in_the_log_fails_and_is_named(self):
        for error in ("window: TclError: bad geometry", "tray stopped: OSError: no icon"):
            with self.subTest(error=error):
                self.setUp()
                self.click = lambda: (self.home / "cachewarmer.log").write_text(
                    f"2026-01-01 00:00:00 a check\n2026-01-01 00:01:00 {error}\nwhat the log says\n") and CompletedProcess([], 0, "", "")
                self.assertEqual(self.fails(), f"f. the log has: 2026-01-01 00:01:00 {error}")

    def test_the_program_takes_the_switch_and_the_pause_as_they_are_given_and_a_check_leaves_them(self):
        (self.folder / "sessions.json").write_text('{"sessions": []}')
        ended = []

        def program(args, env):
            ended.append(self.real_run([sys.executable, str(ROOT / "cachewarmer.py"), *args[2:]], {
                **env, "CACHEWARMER_HOME": str(self.home), "FAKE_DIR": str(self.folder),
                "CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py")}))
            return ended[-1]
        self.switch = self.pause = program
        self.again = lambda: [program(["", "", *check], dict(os.environ)) for check in (["check"], ["check", "--short"])]
        self.walk()
        self.assertEqual([done.returncode for done in ended], [0, 0, 0, 0])
        state = json.loads((self.home / "state.json").read_text())
        self.assertEqual((state["off"], state["owner_set"][ci_install.SWITCHED]["on"]), ([ci_install.SWITCHED], False))
        until = cachewarmer.moment(state["paused_until"])
        self.assertAlmostEqual((until - cachewarmer.local_now()).total_seconds(), 20 * 3600, delta=180)

    def test_a_pause_that_was_refused_fails_and_nothing_is_removed(self):
        self.pause = lambda args, env: CompletedProcess(args, 1, "", "change refused\n")
        self.fails("the pause until ", " was not set")
        self.assertTrue((self.home / "venv").exists())

    def test_other_than_one_new_icon_after_the_update_fails_and_is_named(self):
        for icons, found in ((lambda: [], "g. no process of the icon runs"),
                             (lambda: [*self.pair(201), *self.pair(301)], "g. 2 icons run, not one: the processes 201, 301"),
                             (lambda: self.pair(101), "g. the icon from before the update still runs: the process 101, 102"),
                             (lambda: self.pair(101)[1:], "g. the icon from before the update still runs: the process 102")):
            with self.subTest(found=found):
                self.setUp()
                self.again = lambda: self.processes.__setitem__(slice(1, None), icons())
                self.assertEqual(self.fails(), found)

    def test_each_single_leftover_of_the_removal_fails_and_is_named(self):
        for name in self.TRACES:
            with self.subTest(name=name):
                self.setUp()
                self.leaves = [name]
                named = {"link": str(self.link), "tray": f"the process {self.tray}", "long": "PI_CACHE_RETENTION of the account, which is long"}.get(
                    name, f"the task {name}" if name in ci_install.TASKS else str(self.home / name))
                also = ("; PI_CACHE_RETENTION of the account is long, and was None before the install; a new terminal still has "
                        "PI_CACHE_RETENTION: ['long']") if name == "long" else ""
                self.assertEqual(self.fails(), f"h. still there: {named}{also}")

    def test_a_variable_that_is_not_put_back_as_it_was_fails(self):
        for before, after in ((None, "short"), ("short", None)):
            with self.subTest(before=before):
                self.setUp()
                self.account = before
                self.spoils = lambda: setattr(self, "account", after)
                self.fails(f"h. PI_CACHE_RETENTION of the account is {after}, and was {before} before the install")
        self.setUp()
        self.account = "short"
        self.spoils = lambda: setattr(self, "account", "short")
        self.walk()

    def test_a_removal_that_takes_the_settings_or_the_log_fails(self):
        other = '{"paused_until": "2026-01-02T03:04:00+00:00"}'
        for spoils, found in ((lambda home: (home / "state.json").unlink(), "state.json has a pause until None"),
                              (lambda home: (home / "state.json").write_text(other), "a pause until 2026-01-02T03:04:00+00:00"),
                              (lambda home: (home / "state.json").write_text("{"), "state.json has a pause until None"),
                              (lambda home: (home / "cachewarmer.log").unlink(), "h. cachewarmer.log is gone")):
            with self.subTest(found=found):
                self.setUp()
                self.spoils = lambda: spoils(self.home)
                self.fails(found)

    def test_a_removal_that_stopped_fails_and_its_sentence_is_shown(self):
        self.stops = "Removal stopped: Windows did not remove the scheduled task CacheWarmer (no). Restart Windows."
        self.fails(self.stops, "still there: ")

    def test_a_second_removal_that_finds_something_fails(self):
        removes, said = self.removes, []
        self.removes = lambda: said.append(1) or (removes() if len(said) == 1 else ["CacheWarmer is removed."])
        self.fails("h. typed once more", "CacheWarmer is removed.")

    def test_what_an_install_leaves_is_what_the_removal_takes(self):
        script = (ROOT / "uninstall.ps1").read_text(encoding="ascii")
        programs = re.findall(r"'([^']+)'", re.search(r"\$programs = (.*)", script)[1])
        self.assertEqual(ci_install.PROGRAMS, tuple(programs))
        others = re.findall(r"'([^']+)'", re.search(r"\$names = .*\.new\" \}\) \+ (.*)", script)[1])
        note = re.search(r'\$note = "\$dir\\(\w+)"', script)[1]
        self.assertEqual(ci_install.INSTALLED, (*programs, *(f"{name}.new" for name in programs), *others, note))
        for sentence in (ci_install.ABSENT, ci_install.SWITCHED_OFF, "CacheWarmer is removed.",
                         ci_install.REMOVED.partition("removed.")[2].format("${dir}")):
            self.assertIn(sentence, script)

    def test_the_tasks_are_those_of_the_program(self):
        self.assertEqual(ci_install.TASKS, (cachewarmer.TASK, cachewarmer.SHORT_TASK))


class Linux(Program, Folder):
    """A Linux for a walk, on any system. Only `run` is faked, but for git: nothing is typed or started."""
    ARGUMENTS = ()
    PLATFORM, MAC, SHELL, PROFILE, PICTURE = "linux", False, "bash", ".bashrc", "linux.png"
    SCHEDULED = tuple(f".config/{name}" for name in ci_install.LINUX_FILES)         # in the user's folder
    RUNS = "CacheWarmer is running. This desktop shows no icons by itself, so you do not see one."
    DOCTOR = ["ok   prime-agent: found, 0 running sessions", "ok   1-hour cache: on", "ok   systemd timer: there",
              "ok   last check: 0 min ago"]
    BASH = ("bash: cannot set terminal process group (1234): Inappropriate ioctl for device\n"
            "bash: no job control in this shell\nexit\n")
    PRIME_LINE = "curl -fsSL https://app.primeintellect.ai/prime-agent/install.sh | sh"
    LONG = b"# CacheWarmer: the 1-hour cache of Prime\nexport PI_CACHE_RETENTION=long\n"
    NEW_TERMINAL = "Terminals already open still have it on: open a new one before you install CacheWarmer again."
    WHO = "cachewarmer.timer"
    BEGAN, QUARTER = 1000, 1400                 # the walk, and the timer's first own check

    def setUp(self):
        super().setUp()
        self.user = self.folder / "user"
        self.home, self.prime, self.bashrc = self.user / ".cachewarmer", self.user / ".local/bin/prime-agent", self.user / self.PROFILE
        for folder in (self.prime.parent, self.user / ".config/systemd/user", self.folder / "temp/cachewarmer-old"):
            folder.mkdir(parents=True)
        self.bashrc.write_bytes(b"alias ll='ls -l'")
        self.processes = self.folder / "proc"
        self.process("1", "/sbin/init")
        self.process("20", "/usr/bin/editor", f"--{self.home / 'tray.pyw'}")            # another program
        (self.processes / "30").mkdir()         # one that ended meanwhile
        (self.processes / "meminfo").touch()
        self.now, self.checks = self.BEGAN, [self.QUARTER, self.QUARTER + 900]          # step e: the clock, and when a check comes
        self.click = lambda args: (0, "the window opened\n")                 # step f
        self.prime_does, self.switch, self.pause = lambda: None, self.write_switch, self.write_pause
        self.updating, self.again = "Updating", lambda: None                 # step g
        self.leaves, self.spoils, self.stops, self.exit = [], lambda: None, None, 0     # step h
        self.makes, self.says, self.code, self.brings_prime = lambda: None, NO_PRIME, 1, lambda: self.prime.write_bytes(REAL_PRIME)     # a, b
        self.last, self.doctor, self.writes = self.RUNS, self.DOCTOR, self.LONG                      # steps c and d
        self.stderr = self.BASH
        self.lines, self.ran = [], []                                        # typed, and started otherwise
        self.real_run = ci_install.run

    def answer(self, args, code, text, stderr=""):
        print(f"{text}{stderr}")                    # as `run` shows both
        return CompletedProcess(args, code, text, stderr)

    def process(self, number, *words):
        (self.processes / number).mkdir(parents=True)
        (self.processes / number / "cmdline").write_bytes("\0".join((*words, "")).encode())

    def tray(self, number="40"):
        self.process(number, str(self.home / "venv/bin/python"), str(self.home / "tray.pyw"))

    def sleep(self, seconds):
        self.now += seconds
        while self.checks and self.checks[0] <= self.now:
            self.check(self.checks.pop(0))

    def check(self, at):
        self.asks_prime("schedule", "list", "--json")
        self.pings()
        self.stamp(at)

    def stamp(self, at):
        (self.home / "last_check").touch()
        os.utime(self.home / "last_check", (at, at))

    def program_ended(self, args):
        return 0, ""

    def quits(self):
        """Every icon ends."""
        for number in ("40", "41", "42"):
            (self.processes / number / "cmdline").unlink(missing_ok=True)

    def installs(self):
        """All that an install leaves."""
        if (self.home / "venv").exists():
            self.quits()
            self.tray("41")
            self.check(self.now)
            return self.again()
        self.home.mkdir()
        for name in ci_install.LINUX_INSTALLED:
            path = self.home / name
            path.mkdir() if name in ("assets", "__pycache__", "venv", "python") else path.write_text("")
        for name in self.SCHEDULED:
            path = self.user / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        (self.home / "cachewarmer.log").write_text("what the log says\n")
        self.tray()
        self.check(self.now)
        self.was = self.bashrc.read_bytes() if self.bashrc.exists() else None
        with self.bashrc.open("ab") as profile:
            profile.write(b"\n" + self.writes)

    def removes(self):
        """What uninstall.sh does, but for what it `leaves` here: its exit code, what it says, and its errors."""
        self.real_prime_is_back()
        if self.stops:
            return 1, "", f"{self.stops}\n"
        there = [path for path in (*(self.home / name for name in ci_install.LINUX_INSTALLED),
                                   *(self.user / name for name in self.SCHEDULED)) if path.exists()]
        if not there:
            return 0, f"{ABSENT}\n", ""
        for path in there:
            if not any(path.as_posix().endswith(f"/{name}") for name in self.leaves):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        if "tray" not in self.leaves:
            self.quits()
        self.bashrc.unlink() if self.was is None else self.bashrc.write_bytes(self.was)
        self.spoils()
        said = (f"CacheWarmer is removed. Your settings and the log are still in {self.home}: delete that folder if you do not "
                "want them.", SWITCHED_OFF, self.NEW_TERMINAL)
        return self.exit, "\n".join(said) + "\n", ""

    def run_(self, args, env=None, timeout=300, **kwargs):
        if args[0] == "git":
            return self.real_run([*args, *SERVED], env, timeout, **kwargs)
        if args[:2] == [str(self.home / "venv/bin/python"), str(self.home / "cachewarmer.py")]:
            self.assertIn(args[2], ("set", "pause"))
            return self.answer(args, *(self.switch if args[2] == "set" else self.pause)(args, env))
        if args[1] == str(ROOT / "tests/ci_tray.py"):
            self.assertEqual((args[0], args[2:]), (str(self.home / "venv/bin/python"),
                                                   [str(self.folder / "runner/pictures" / self.PICTURE), "40"]))
            self.real_prime_is_back()
            return self.answer(args, *self.click(args[2:]))
        if args[0] != self.SHELL:
            self.ran.append(args)
            return self.answer(args, 0, "what the journal says\n" if args[0] == "journalctl" else "[]\n")
        self.assertEqual((args[1], len(args), kwargs), ("-ic", 3, {"stdin": subprocess.DEVNULL}))
        self.lines.append((args[2], dict(env), timeout))
        code, text, *errors = self.bash(args[2], env)
        return self.answer(args, code, text, self.stderr + "".join(errors))

    def bash(self, line, env):
        """The exit code and the stdout of a line, and what it says on stderr itself."""
        if line == self.PRIME_LINE:
            if self.brings_prime:
                self.brings_prime()
            self.prime_does()
            return 0, "installed\n"
        if line == "printenv PI_CACHE_RETENTION":
            has = self.bashrc.exists() and b"\nexport PI_CACHE_RETENTION=long\n" in b"\n" + self.bashrc.read_bytes()
            return (0, "long\n") if has or "terminal" in self.leaves and not (self.home / "venv").exists() else (1, "")
        if line == shlex.join([str(self.home / "venv/bin/python"), str(self.home / "cachewarmer.py"), "doctor"]):
            return 0, "\n".join(self.doctor) + "\n"
        if address := re.fullmatch(r"curl -fsSL (http://127\.0\.0\.1:\d+/uninstall\.sh) \| sh", line):
            self.removal = urllib.request.urlopen(address[1]).read()
            self.assertTrue(self.removal.startswith(b"#!/bin/sh\n# Removes CacheWarmer from macOS"))
            return self.removes()
        address = re.fullmatch(r"curl -fsSL (http://127\.0\.0\.1:\d+/install\.sh) \| sh", line)
        self.assertTrue(address, f"not a line of the walk: {line}")
        self.script = urllib.request.urlopen(address[1]).read()
        if not self.prime.exists():
            self.makes()
            return self.code, self.says + "\n"
        with tarfile.open(env["CACHEWARMER_ZIP"], "r:gz") as release:
            self.assertIn("cachewarmer/install.py", release.getnames())
        update = (self.home / "venv").exists()
        return self.installs() or (0, f"{self.updating if update else 'Installing'} CacheWarmer in {self.home} ...\n{self.last}\n")

    def walk(self, **inherited):
        here = {"HOME": str(self.user), "TMPDIR": str(self.folder / "temp"), "XDG_CONFIG_HOME": str(self.user / ".config"),
                "SHELL": "/bin/zsh", "RUNNER_TEMP": str(self.folder / "runner")}
        clock = SimpleNamespace(monotonic=lambda: self.now, sleep=self.sleep)
        with (mock.patch.dict(os.environ, {**here, **inherited}), mock.patch("sys.platform", self.PLATFORM),
              mock.patch.multiple(ci_install, run=self.run_, WINDOWS=False, MAC=self.MAC, HOME=self.home, PRIME=self.prime,
                                  PROCESSES=self.processes, time=clock,
                                  until_quarter=lambda _: 900 - (self.now - self.QUARTER) % 900),
              mock.patch.object(ci_install, "no_console_window") as watch):
            try:
                ci_install.main(self.ARGUMENTS)
            finally:
                watch.assert_not_called()


@unittest.skipUnless((ROOT / ".git").exists(), "a copy without git has no commit to serve")
class LinuxWalk(OwnPythons, Pinged, QuarterHour, Updated, Faulty, Linux):
    """The whole walk with a user session and a screen."""

    def fails(self, *found):
        """It ends with these words, and the timer, the journal and the log, where there is one, are shown."""
        with self.assertRaises(AssertionError) as failed:
            self.walk()
        for words in found:
            self.assertIn(words, str(failed.exception))
        self.assertEqual(self.ran[-3], ["crontab", "-l"])
        self.assertEqual(self.ran[-2], ["systemctl", "--user", "list-timers", "cachewarmer.timer"])
        self.assertIn("what the journal says", self.shown.getvalue())
        self.assertEqual(self.ran[-1][:4], ["journalctl", "--user", "-u", "cachewarmer.service"])
        self.assertEqual("what the log says" in self.shown.getvalue(), (self.home / "cachewarmer.log").exists())
        self.assertFalse(self.shown.getvalue().endswith("\nok\n"))
        return str(failed.exception)

    def test_all_steps_pass_with_and_without_the_lines_of_the_shell_on_stderr(self):
        for stderr in (self.BASH, ""):
            with self.subTest(stderr=stderr):
                self.setUp()
                self.stderr = stderr
                self.walk()
                shown = self.shown.getvalue()
                self.assertEqual(re.findall(r"(?m)^([a-z])\. ", shown), ["a", "b", "c", "d", "e", "f", "g", "h"])
                self.assertEqual(re.findall(r"(?m)^step (\w) took (\d+) seconds$", shown), [
                    ("a", "0"), ("b", "0"), ("c", "0"), ("d", "0"), ("e", str(self.QUARTER - self.BEGAN)),
                    ("f", "0"), ("g", "0"), ("h", "0")])
                self.assertEqual(self.bashrc.read_bytes(), b"alias ll='ls -l'")
                self.assertTrue(shown.endswith("\nok\n"))
                self.assertEqual(shown.count(self.BASH), len(self.lines) if stderr else 0)
                self.assertTrue(self.script.startswith(b"#!/bin/sh\n# Installs CacheWarmer on macOS or Linux"))
                self.assertNotIn(b"\r", self.script)
                self.assertEqual(self.ran, [[str(self.prime), "sessions", "--json"]])
                self.assertEqual([timeout for *_, timeout in self.lines], [300, 600, 600, 300, 300, 600, *[300] * 5])

    def test_each_line_has_bash_as_its_shell_and_only_the_install_line_the_archive(self):
        self.walk(CACHEWARMER_DIR=str(self.folder / "elsewhere"), CACHEWARMER_NO_START="1", PI_CACHE_RETENTION="long")
        for _, env, _ in self.lines:
            self.assertEqual(env["SHELL"], "/bin/bash")
            for name in ("CACHEWARMER_DIR", "CACHEWARMER_NO_START", "PI_CACHE_RETENTION"):
                self.assertNotIn(name, env)
        self.assertEqual([(Path(env["CACHEWARMER_ZIP"]).name, env["CACHEWARMER_ONE_HOUR"]) if "CACHEWARMER_ZIP" in env else None
                          for _, env, _ in self.lines], [
            None, None, ("cachewarmer.tar.gz", "yes"), None, None, ("cachewarmer.tar.gz", "yes"), *[None] * 5])

    def test_what_changed_before_prime_fails_and_is_named(self):
        def more():
            with self.bashrc.open("ab") as profile:
                profile.write(b"\n")
        for makes, found in ((more, "~/.bashrc is not as it was"), (lambda: self.bashrc.unlink(), "~/.bashrc is not as it was"),
                             (lambda: self.home.mkdir(), ".cachewarmer"),
                             (lambda: (self.user / ".config/systemd/user/cachewarmer.timer").touch(), "cachewarmer.timer"),
                             (lambda: (self.folder / "temp/cachewarmer-0a1b").mkdir(), "cachewarmer-0a1b")):
            with self.subTest(found=found):
                self.setUp()
                self.makes = makes
                self.assertRegex(self.fails(found), r"^a\. (?!it )")
                self.assertEqual(len(self.lines), 1)

    def test_any_one_trace_after_step_a_fails_and_is_named(self):
        def file(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        for name in (*ci_install.LINUX_FILES, *ci_install.LINUX_INSTALLED, *self.LONG.decode().splitlines(), "tray"):
            with self.subTest(name=name):
                self.setUp()
                if name == "tray":
                    self.makes, named = self.tray, f"the process {self.home / 'venv/bin/python'} {self.home / 'tray.pyw'}"
                elif name in ci_install.LINUX_FILES or name in ci_install.LINUX_INSTALLED:
                    path = (self.user / ".config" if name in ci_install.LINUX_FILES else self.home) / name
                    self.makes, named = lambda: file(path), str(path)
                else:
                    self.makes, named = lambda: self.bashrc.write_text(f"{name}\n"), f"the line in ~/.bashrc: {name}"
                said = self.fails()
                self.assertRegex(said, r"^a\. ")
                self.assertTrue(said.endswith(f"traces of an install: {named}"), said)

    def test_another_sentence_or_exit_before_prime_fails(self):
        for says, code, found in ((NO_PRIME, 0, "it ended with exit 0, not 1"), ("", 1, "the one sentence"),
                                  (f"{NO_PRIME}\nand more", 1, "and more")):
            with self.subTest(found=found):
                self.setUp()
                self.says, self.code = says, code
                self.fails("a. ", found)

    def test_no_prime_after_its_line_fails(self):
        self.brings_prime = None
        self.fails("b. ", "prime-agent")
        self.assertEqual(len(self.lines), 2)

    def test_another_last_line_fails_and_is_shown(self):
        for last in ("Not everything works yet: see the lines with FAIL above.", "CacheWarmer is running without an icon."):
            with self.subTest(last=last):
                self.setUp()
                self.last = last
                self.fails(f"d. the last line of the install is: {last}")

    def test_a_new_terminal_without_the_one_hour_cache_fails(self):
        self.writes = b""
        self.fails("d. PI_CACHE_RETENTION of a new terminal is not long")

    def test_a_line_of_doctor_that_failed_or_is_missing_fails(self):
        for lines, found in ((["FAIL prime-agent: none", *self.DOCTOR[1:]], "FAIL prime-agent"), (self.DOCTOR[:3], "four lines"),
                             ([*self.DOCTOR[:3], "FAIL last check: none yet"], "FAIL last check")):
            with self.subTest(found=found):
                self.setUp()
                self.doctor = lines
                self.fails(found)

    def test_no_check_of_the_timer_fails_after_its_time_and_shows_the_journal(self):
        for checks in ([], [self.BEGAN + 931]):
            with self.subTest(checks=checks):
                self.setUp()
                self.checks = checks
                self.fails("e. cachewarmer.timer got 0 of 1 checks through by itself in 930 seconds")
                self.assertEqual(self.now, self.BEGAN + 930)
                self.assertFalse((self.home / "state.json").exists())        # it went no further

    def test_the_check_may_come_at_the_very_end(self):
        self.checks = [self.BEGAN + 930]
        self.walk()

    def test_a_check_while_doctor_is_asked_does_not_count_and_the_next_one_is_waited_for(self):
        bash = self.bash
        for following, cut in ((self.QUARTER + 600, False), (self.QUARTER + 900, True)):
            with self.subTest(following=following):
                self.setUp()
                self.checks = [self.QUARTER, following]

                def quarter_hour_in_step_d(line, env):
                    if line.endswith(" doctor") and self.now < self.QUARTER:
                        self.sleep(self.QUARTER - self.now)
                    return bash(line, env)
                self.bash = quarter_hour_in_step_d
                if cut:
                    self.assertEqual(self.fails(), "e. this step was cut, 1080 of the walk's 1080 seconds are used; "
                                                   "cachewarmer.timer got 0 of 1 checks through by itself in 680 seconds")
                    self.assertEqual(self.now, self.BEGAN + 1080)
                    self.real_prime_is_back()
                else:
                    self.walk()
                    self.assertIn("\nstep e took 600 seconds\n", self.shown.getvalue())
                    self.assertEqual(self.shown.getvalue().count("\nthe one ping that "), 1)

    def screen_for_step_f(self, opens_after=0, points=((60, 50),)):
        """Step f by ci_tray.py itself on a stand-in for the screen, by the clock of the walk."""
        screen = XScreen(lambda: self.now, opens_after)
        clock = SimpleNamespace(monotonic=lambda: self.now, sleep=self.sleep)

        def click(args):
            said = screen.ci_tray(args, clock, picture_of_a_screen(*points))
            return (0, "") if said is None else (1, "", f"{said}\n")
        self.click = click
        return screen

    @needs_pillow
    def test_the_click_opens_the_window_and_the_picture_is_kept(self):
        for opens_after, took in ((0, 10), (29, 39)):
            with self.subTest(opens_after=opens_after):
                self.setUp()
                self.screen_for_step_f(opens_after)
                self.walk()
                self.assertRegex(self.shown.getvalue(), rf"\nstep f took {took} seconds\n")
                self.assertTrue((self.folder / "runner/pictures/linux.png").is_file())
                self.assertTrue(self.shown.getvalue().endswith("\nok\n"))

    @needs_pillow
    def test_each_single_fault_of_step_f_fails_and_is_named(self):
        def no_icon():
            self.screen_for_step_f().windows.pop(2)

        def an_error():
            self.screen_for_step_f()
            click = self.click

            def and_log(args):
                (self.home / "cachewarmer.log").write_text("2026-01-01 00:01:00 window: TclError: bad\nwhat the log says\n")
                return click(args)
            self.click = and_log
        ended = "f. ci_tray.py ended with exit 1: "
        for fault, said in (
                (no_icon, f"{ended}The icon of the processes 40 has no X window, so pystray shows it in another way and there is "
                          "nothing to click."),
                (lambda: self.screen_for_step_f(None), f"{ended}The window did not open within 30 seconds after the click on the icon."),
                (lambda: self.screen_for_step_f(points=()), f"{ended}The picture shows nothing of the window: the part under it, "
                                                            "(40, 30, 90, 70), is one single colour or off the screen."),
                (an_error, "f. the log has: 2026-01-01 00:01:00 window: TclError: bad")):
            with self.subTest(said=said):
                self.setUp()
                fault()
                self.assertEqual(self.fails(), said)
                self.assertTrue((self.home / "venv").exists())          # it went no further

    def test_no_process_of_the_icon_fails(self):
        check = self.check
        self.check = lambda at: check(at) or at == self.QUARTER and (self.processes / "40/cmdline").unlink()
        self.assertEqual(self.fails(), "f. no process of the icon runs")

    def test_when_the_time_is_over_as_step_f_would_begin_it_is_named_and_the_logs_are_shown(self):
        self.prime_does, self.checks = lambda: self.sleep(150), [self.BEGAN + 1080]
        self.click = lambda args: self.fail("it was begun")
        self.assertEqual(self.fails(), "f. this step was not begun: 1080 of the walk's 1080 seconds are used")
        self.assertIn("\nstep e took 930 seconds\n", self.shown.getvalue())

    def test_when_the_time_is_over_as_step_g_would_begin_it_is_named_and_nothing_is_installed_again(self):
        self.click = lambda args: self.sleep(self.BEGAN + 1080 - self.now) or (0, "")
        self.switch = lambda args, env: self.fail("it was begun")
        self.assertEqual(self.fails(), "g. this step was not begun: 1080 of the walk's 1080 seconds are used")
        self.assertEqual(sum("/install.sh" in line and "127.0.0.1" in line for line, *_ in self.lines), 2)

    def test_other_than_one_new_icon_after_the_update_fails_and_is_named(self):
        for icons, found in (([], "g. no process of the icon runs"), (["41", "42"], "g. 2 icons run, not one: the processes "),
                             (["40"], "g. the icon from before the update still runs: the process 40")):
            with self.subTest(found=found):
                self.setUp()

                def again():
                    self.quits()
                    for number in icons:
                        (self.processes / number).mkdir(exist_ok=True)
                        (self.processes / number / "cmdline").write_bytes(f"python\0{self.home / 'tray.pyw'}\0".encode())
                self.again = again
                self.assertTrue(self.fails().startswith(found))

    def test_a_profile_that_the_update_writes_again_fails_and_is_named(self):
        def twice():
            with self.bashrc.open("ab") as profile:
                profile.write(b"\n" + self.LONG)
        self.again = twice
        self.assertEqual(self.fails(), "g. ~/.bashrc is not as it was before the update")

    def test_a_log_that_hangs_or_is_not_there_hides_neither_the_others_nor_the_reason(self):
        self.last = "no"
        run = self.run_

        def without(args, *rest, **kwargs):
            done = run(args, *rest, **kwargs)
            if args[0] == "crontab":
                raise FileNotFoundError("crontab")
            if args[0] == "systemctl":
                raise ci_install.TimeUp("still running")
            return done
        self.run_ = without
        self.fails("d. the last line of the install is: no")

    def test_a_last_check_that_only_went_away_is_no_check(self):
        self.pause, self.checks = lambda *_: self.fail("it went on"), []
        sleep = self.sleep
        self.sleep = lambda seconds: (sleep(seconds), (self.home / "last_check").unlink(missing_ok=True))
        self.fails("e. cachewarmer.timer got 0 of 1")

    def test_a_pause_that_was_refused_fails_and_nothing_is_removed(self):
        self.pause = lambda args, env: (1, "")
        self.fails("the pause until ", " was not set")
        self.assertTrue((self.home / "venv").exists())

    def test_each_single_leftover_of_the_removal_fails_and_is_named(self):
        for name in (*ci_install.LINUX_FILES, *ci_install.LINUX_INSTALLED):
            with self.subTest(name=name):
                self.setUp()
                path = (self.user / ".config" if name in ci_install.LINUX_FILES else self.home) / name
                self.leaves = [name if name in ci_install.LINUX_FILES else f".cachewarmer/{name}"]
                self.assertEqual(self.fails(), f"h. still there: {path}")
        self.setUp()
        self.leaves = ["tray"]
        self.assertEqual(self.fails(), f"h. still there: the process {self.home / 'venv/bin/python'} {self.home / 'tray.pyw'}")

    def test_one_of_the_two_lines_left_in_the_profile_fails_and_is_named(self):
        for line in self.LONG.splitlines():
            with self.subTest(line=line):
                self.setUp()
                self.spoils = lambda: self.bashrc.write_bytes(self.was + b"\n" + line + b"\n")
                self.fails(f"h. still there: the line in ~/.bashrc: {line.decode()}; ~/.bashrc is not as it was before the install line")

    def test_a_profile_that_differs_in_one_byte_fails(self):
        for spoils in (lambda: self.bashrc.write_bytes(self.was + b"\n"), lambda: self.bashrc.write_bytes(self.was[:-1]),
                       lambda: self.bashrc.write_bytes(self.was.replace(b"-l", b"-a")), lambda: self.bashrc.unlink()):
            self.setUp()
            self.spoils = spoils
            self.assertEqual(self.fails(), "h. ~/.bashrc is not as it was before the install line")

    def test_a_profile_that_primes_line_changed_or_that_was_not_there_passes(self):
        def more():
            with self.bashrc.open("ab") as profile:
                profile.write(b"\nexport PATH=/of/prime\r\n")
        self.prime_does = more
        self.walk()
        self.assertTrue(self.bashrc.read_bytes().endswith(b"/of/prime\r\n"))
        self.setUp()
        self.bashrc.unlink()
        self.walk()
        self.assertFalse(self.bashrc.exists())

    def test_a_new_terminal_that_still_has_the_one_hour_cache_fails(self):
        self.leaves = ["terminal"]
        self.assertEqual(self.fails(), "h. a new terminal still has PI_CACHE_RETENTION: ['long']")

    def test_a_removal_that_takes_the_settings_or_the_log_fails(self):
        for spoils, found in ((lambda: (self.home / "state.json").unlink(), "state.json has a pause until None"),
                              (lambda: (self.home / "state.json").write_text("{}"), "state.json has a pause until None"),
                              (lambda: (self.home / "cachewarmer.log").unlink(), "h. cachewarmer.log is gone")):
            self.setUp()
            self.spoils = spoils
            self.fails(found)

    def test_a_removal_that_stopped_or_ended_with_an_error_fails_and_is_shown(self):
        self.stops = "Removal stopped: Linux did not remove the scheduled check (no). Restart the computer, then run this line again."
        self.assertTrue(self.fails("still there: ").startswith(f"h. {self.stops}; "))
        self.assertIn(f"{self.BASH}{self.stops}\n", self.shown.getvalue())
        self.setUp()
        self.exit = 1
        self.assertEqual(self.fails(), "h. it ended with exit 1, not 0")

    def test_a_second_removal_that_finds_something_fails(self):
        removes, said = self.removes, []
        self.removes = lambda: said.append(1) or (removes() if len(said) == 1 else (0, "CacheWarmer is removed.\n", ""))
        self.fails("h. typed once more", "CacheWarmer is removed.")

    def test_what_an_install_leaves_is_what_the_removal_takes(self):
        script = (ROOT / "uninstall.sh").read_text(encoding="ascii")
        others = re.search(r"(?m)^    names='(.*)'$", script)[1].split()
        programs = re.search(r"for name in (cachewarmer\.py .*); do names=", script)[1].split()
        self.assertEqual(sorted(ci_install.LINUX_INSTALLED),
                         sorted([*programs, *(f"{name}.new" for name in programs), *others, "cache_set_by_install"]))
        for line in ci_install.PROFILE_LINES:
            self.assertIn(f"='{line.decode()}'\n", script)
        for sentence in (ci_install.ABSENT, ci_install.SWITCHED_OFF, ci_install.NEW_TERMINAL, "CacheWarmer is removed.",
                         ci_install.REMOVED.partition("removed.")[2].format("$dir")):
            self.assertIn(sentence, script)

    def test_what_it_looks_for_is_what_the_program_makes(self):
        script = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
        for path in ci_install.LINUX_FILES:
            self.assertIn(path.removeprefix("systemd/user/"), script)
        self.assertIn(".local/bin/prime-agent", (ROOT / "install.sh").read_text(encoding="utf-8"))


@unittest.skipUnless((ROOT / ".git").exists(), "a copy without git has no commit to serve")
class MacWalk(Pinged, QuarterHour, Updated, Linux):
    """The whole walk of a Mac: the same computer with zsh and its profile, `ps` and `launchctl`."""
    PLATFORM, MAC, SHELL, PROFILE, PICTURE = "darwin", True, "/bin/zsh", ".zshrc", "mac.png"
    WHO = "com.cachewarmer.check"
    LABELS = ("com.cachewarmer.check", "com.cachewarmer.tray")
    SCHEDULED = tuple(f"Library/LaunchAgents/{label}.plist" for label in LABELS)
    RUNS = "CacheWarmer is running. Its icon is in the menu bar, next to the clock."
    DOCTOR = [*Linux.DOCTOR[:2], "ok   LaunchAgent com.cachewarmer.check: there", Linux.DOCTOR[3]]
    BASH = "zsh: can't set tty pgrp: inappropriate ioctl for device\n"
    FRAMEWORK = "/Library/Frameworks/Python.framework/Versions/3.12"

    def setUp(self):
        super().setUp()
        self.loaded = set()
        self.python = self.home / "python/cpython-3.12-macos-aarch64-none/bin"     # the `home` of the program's environment
        self.path, self.brew, self.framework, self.macos = (
            Path(os.path.realpath(self.folder)) / name for name in ("on path", "brew/bin", "python.org/Versions/3.12/bin", "usr/bin"))
        for folder in (self.path, self.brew, self.framework, self.macos):
            folder.mkdir(parents=True)
        self.on_path = [self.path, self.macos]
        self.moves, self.refuses, self.during = [], lambda path: False, lambda: None      # step c: `sudo mv`, and the install itself
        self.process("21", "/usr/bin/vim", f"{self.home / 'tray.pyw'}.txt")           # another program
        self.process("22")                      # one without a command line
        self.beside, self.taken, self.listed = [], [], []           # the pictures: when, and the command; the lists: the step before
        self.takes, self.lists = lambda: (0, ""), lambda: (0, "Name: what macOS says\n")

    def tray(self, number="40"):
        self.process(number, f"{self.FRAMEWORK}/Resources/Python.app/Contents/MacOS/Python", str(self.home / "tray.pyw"))

    def installs(self):
        if not self.home.exists():
            self.during()
        answer = super().installs()
        (self.home / "venv/pyvenv.cfg").write_text(f"home = {self.python}\nversion = 3.12.10\n")
        self.loaded = set(self.LABELS)
        return answer

    def removes(self):
        if not self.stops:
            self.loaded = {label for label in self.loaded if f"loaded {label}" in self.leaves}
        return super().removes()

    def run_(self, args, env=None, timeout=300, **kwargs):
        if args[0] == "ps":
            self.assertEqual(args[1:], ["-A", "-ww", "-o", "pid=", "-o", "command="])
            there = [(path.parent.name, path.read_text().replace("\0", " ")) for path in self.processes.glob("*/cmdline")]
            return self.answer(args, 0, "".join(f"{number:>5} {command}\n" for number, command in there))
        if args[0] == "launchctl":
            self.assertEqual(args[1], "print")
            domain, _, label = args[2].rpartition("/")
            self.assertEqual(domain, "gui/501")
            self.ran.append(args)
            return self.answer(args, *((0, f"{label} = what launchctl says\n") if label in self.loaded else
                                       (113, "", f'Could not find service "{label}"\n')))
        if args[0] == "sudo":
            self.assertGreater(ci_install.left(), 0)        # else the real `run` starts nothing
            _, move, *paths = args
            source, target = map(Path, paths)
            self.assertEqual((move, source.parent), ("mv", target.parent))
            self.assertIn(Path(os.path.realpath(self.folder)), source.parents)          # never one of whoever runs the tests
            self.moves.append((source, target))
            if self.refuses(source) or not os.path.lexists(source):
                return self.answer(args, 1, "", f"mv: rename {source}: Operation not permitted\n")
            source.rename(target)
            return self.answer(args, 0, "")
        if args[0] == "/usr/sbin/screencapture":
            self.assertTrue((self.folder / "runner/pictures").is_dir())         # it makes none itself
            self.taken.append((self.now, args))
            return self.answer(args, *self.takes())
        if args[0] == "/bin/sh":
            self.assertEqual((args[1:], timeout), (["-c", "sudo sfltool dumpbtm; exit $?"], 15))
            self.listed.append(re.findall(r"(?m)^step (\w) took", self.shown.getvalue())[-1])
            return self.answer(args, *self.lists())
        self.assertNotIn(args[0], ("bash", "crontab", "systemctl", "journalctl"))
        if args[0] == "git":                    # the real one, which this computer's PATH leads to
            with mock.patch.dict(os.environ, PATH=REAL_PATH):
                return super().run_(args, {**env, "PATH": REAL_PATH}, timeout, **kwargs)
        return super().run_(args, env, timeout, **kwargs)

    def walk(self, **inherited):
        places = (str(self.brew), str(self.framework.parent.parent / "3.*/bin"))
        with (mock.patch.object(os, "getuid", lambda: 501, create=True),
              mock.patch.multiple(ci_install, PYTHON_PLACES=places, MACOS_FOLDERS=(str(self.macos),),
                                  threading=SimpleNamespace(Thread=threading.Thread, Event=lambda: Beside(self)))):
            try:
                super().walk(**{"SHELL": "/bin/bash", "PATH": os.pathsep.join(map(str, self.on_path)), **inherited})
            finally:
                self.assertEqual(photographers(), [])

    def plist_comes(self, before, after):
        """In step c the plist is there after so many seconds, and the install line goes on for so many."""
        def during():
            self.beside[0].passes(before)
            plist = self.user / self.SCHEDULED[0]
            plist.parent.mkdir(parents=True)
            plist.touch()
            self.came = self.now
            self.beside[0].passes(after)
            self.ended = self.now
        self.during = during

    def test_the_screen_is_taken_six_times_from_the_plist_on_and_in_step_c_alone(self):
        self.plist_comes(30, 20)
        self.again = lambda: self.beside[0].passes(20)          # step g
        self.walk()
        self.assertEqual([args for _, args in self.taken], [
            ["/usr/sbin/screencapture", "-x", str(self.folder / f"runner/pictures/mac-install-{number}.png")] for number in range(1, 7)])
        first = self.taken[0][0]
        self.assertTrue(self.came <= first <= self.came + ci_install.PLIST_EVERY + 0.001, (self.came, first))
        for number, (at, _) in enumerate(self.taken):
            self.assertAlmostEqual(at, first + 2 * number)
        self.assertEqual((len(self.beside), self.listed), (1, ["c"]))
        shown = self.shown.getvalue()
        self.assertEqual(shown.count("\nmacOS' own list of background items, now that the install line has run:\nName: what macOS says\n"), 1)
        self.assertNotIn("no fault of the walk", shown)
        self.assertTrue(shown.endswith("\nok\n"))

    def test_a_picture_that_takes_long_does_not_move_the_next_one(self):
        self.plist_comes(1, 20)
        self.takes = lambda: setattr(self, "now", self.now + 1.5) or (0, "")
        self.walk()
        self.assertEqual([round(at - self.taken[0][0], 3) for at, _ in self.taken], [0, 2, 4, 6, 8, 10])

    def test_no_picture_is_taken_after_the_install_line_also_when_it_failed(self):
        for fails in (False, True):
            with self.subTest(fails=fails):
                self.setUp()
                self.plist_comes(1, 5)
                during = self.during

                def and_fails():
                    during()
                    raise AssertionError("no")
                if fails:
                    self.during = and_fails
                    self.assertEqual(self.fails(), "c. no")
                else:
                    self.walk()
                self.assertEqual(len(self.taken), 3)
                self.assertLess(self.taken[-1][0], self.ended)
                self.assertEqual(self.listed, [] if fails else ["c"])

    def test_without_a_plist_no_picture_is_taken_and_the_walk_fails_as_it_did(self):
        self.SCHEDULED, self.last = (), "no"
        self.during = lambda: self.beside[0].passes(20)
        self.assertEqual(self.fails(), "d. the last line of the install is: no")
        self.assertEqual(self.taken, [])

    def test_a_picture_or_a_list_that_fails_is_said_in_one_line_and_the_walk_goes_on(self):
        def raises(error):
            def fault():
                raise error
            return fault
        gone = FileNotFoundError(2, "No such file or directory")
        for fault, why in ((lambda: (1, "", "could not create image from display\n"), "exit 1"), (raises(gone), str(gone)),
                           (raises(subprocess.TimeoutExpired("it", 9)), "Command 'it' timed out after 9 seconds"),
                           (raises(ci_install.TimeUp("still running: it")), "still running: it")):
            with self.subTest(why=why):
                self.setUp()
                self.plist_comes(1, 20)
                self.takes = self.lists = fault
                self.walk()
                shown = self.shown.getvalue()
                self.assertEqual(re.findall(r"(?m)^(.*) failed, which is no fault of the walk: (.*)$", shown), [
                    *((f"picture {number} of the install", why) for number in range(1, 7)), ("the list of background items", why)])
                self.assertTrue(shown.endswith("\nok\n"))

    def test_a_folder_for_the_pictures_that_cannot_be_made_is_said_and_the_walk_goes_on(self):
        (self.folder / "runner").touch()
        self.plist_comes(1, 20)
        self.walk()
        self.assertEqual(self.taken, [])
        self.assertEqual(self.shown.getvalue().count("\nthe pictures of the install failed, which is no fault of the walk: "), 1)

    def fails(self, *found):
        """It ends with these words, and what launchctl says of both labels and the log, where there is one, are shown."""
        with self.assertRaises(AssertionError) as failed:
            self.walk()
        for words in found:
            self.assertIn(words, str(failed.exception))
        self.assertEqual(self.ran[-2:], [["launchctl", "print", f"gui/501/{label}"] for label in self.LABELS])
        logs = self.shown.getvalue().rpartition("\nthe walk took ")[2]
        for label in self.LABELS:
            self.assertIn(f"{label} = what" if label in self.loaded else f'find service "{label}"', logs)
        self.assertEqual("what the log says" in logs, (self.home / "cachewarmer.log").exists())
        self.assertFalse(self.shown.getvalue().endswith("\nok\n"))
        return str(failed.exception)

    def screen_for_step_f(self, **screen):
        """Step f by ci_tray.py itself on a stand-in for a Mac, by the clock of the walk."""
        mac = MacScreen(lambda: self.now, **screen)
        clock = SimpleNamespace(monotonic=lambda: self.now, sleep=self.sleep)

        def click(args):
            said = mac.ci_tray(args, clock)
            return (0, "") if said is None else (1, "", f"{said}\n")
        self.click = click

    @needs_pillow
    def test_the_icon_is_clicked_and_a_window_that_does_not_open_fails_in_step_f(self):
        self.screen_for_step_f(opens_after=3)
        self.walk()
        self.assertIn("\nstep f took 13 seconds\n", self.shown.getvalue())
        self.assertTrue((self.folder / "runner/pictures/mac.png").is_file())
        self.setUp()
        self.screen_for_step_f(opens_after=None)
        self.assertEqual(self.fails(), "f. ci_tray.py ended with exit 1: The window did not open within 30 seconds after the click on "
                                       "the icon.")
        self.assertTrue((self.home / "venv").exists())          # it went no further

    def test_an_error_of_the_icon_or_its_window_in_the_log_fails_and_is_named(self):
        for error in ("window: TclError: bad geometry", "tray stopped: OSError: no icon"):
            with self.subTest(error=error):
                self.setUp()
                self.click = lambda args: (self.home / "cachewarmer.log").write_text(
                    f"2026-01-01 00:01:00 {error}\nwhat the log says\n") and (0, "")
                self.assertEqual(self.fails(), f"f. the log has: 2026-01-01 00:01:00 {error}")

    def test_all_steps_pass_and_the_python_is_shown(self):
        clicks = []
        self.click = lambda args: clicks.append(args) or (0, "")
        self.walk()
        self.assertEqual(clicks, [[str(self.folder / "runner/pictures/mac.png"), "40"]])        # `run_` looks at the Python
        shown = self.shown.getvalue()
        self.assertEqual(re.findall(r"(?m)^([a-z])\. ", shown), ["a", "b", "c", "d", "e", "f", "g", "h"])
        self.assertEqual(re.findall(r"(?m)^step (\w) took (\d+) seconds$", shown), [
            ("a", "0"), ("b", "0"), ("c", "0"), ("d", "0"), ("e", str(self.QUARTER - self.BEGAN)),
            ("f", "0"), ("g", "0"), ("h", "0")])
        self.assertIn("\ne. The next quarter hour of com.cachewarmer.check comes through", shown)
        self.assertEqual(shown.count(f": home = {self.python}\n"), 1)
        self.assertEqual(self.moves, [])                # this runner has none
        self.assertTrue(shown.endswith("\nthe walk took 400 of its 540 seconds\nok\n"))
        self.assertEqual(self.bashrc.read_bytes(), b"alias ll='ls -l'")

    def add_pythons(self, *paths):
        for path in paths:
            path.write_text(f"was {path}")

    def there(self):
        """{path: what it holds, or where it leads} of all in the folders in which install.sh looks."""
        return {path: os.readlink(path) if path.is_symlink() else path.read_text()
                for folder in (self.path, self.brew, self.framework, self.macos) for path in folder.iterdir() if path.is_symlink() or path.is_file()}

    def moved_once(self, *paths):
        """Each of these was moved once and put back once, and nothing else was."""
        away, back = self.moves[:len(paths)], self.moves[len(paths):]
        self.assertEqual(sorted(source for source, _ in away), sorted(paths))
        self.assertEqual(sorted(back), sorted((target, source) for source, target in away))

    def test_the_runners_pythons_are_away_while_the_install_line_runs_and_back_in_step_d(self):
        theirs = [self.path / "python3", self.path / "python3.14", self.brew / "python3.20", self.framework / "python3.12"]
        others = [self.path / "python3.11", self.path / "python3.12-config", self.framework / "python3.1", self.path / "python",
                  self.macos / "python3", self.macos / "python3.12"]
        self.add_pythons(*theirs, *others)
        (self.brew / "python3.13").mkdir()              # a folder is no Python
        had, seen = self.there(), []
        self.during = lambda: seen.append(self.there())
        bash = self.bash

        def in_step_d(line, env):
            if line.endswith(" doctor"):
                seen.append(self.there())
            return bash(line, env)
        self.bash = in_step_d
        self.walk()
        during, *after = seen
        self.assertEqual([path for path in theirs if path in during], [])
        self.assertEqual({path: during[path] for path in others}, {path: had[path] for path in others})
        for path in during.keys() - set(others):
            self.assertNotIn(path.name, ci_install.PYTHON_NAMES)
        self.assertTrue((self.brew / "python3.13").is_dir())
        self.assertEqual(after, [had, had])             # in step d, and in step g
        self.moved_once(*theirs)
        for path in theirs:
            self.assertEqual(self.shown.getvalue().count(f"\na Python of the runner, out of the way during this step: {path}\n"), 1)

    def test_a_folder_named_twice_is_gone_through_once_and_one_that_is_not_named_in_full_never(self):
        self.on_path = [self.path, self.brew, f"{self.path}{os.sep}", "", ".", self.folder / "none", self.framework, self.path]
        theirs = [self.path / "python3", self.brew / "python3.13", self.framework / "python3.12"]
        self.add_pythons(*theirs)
        had = self.there()
        self.walk()
        self.moved_once(*theirs)
        self.assertEqual(self.there(), had)

    def test_a_folder_that_a_link_on_path_leads_to_is_gone_through_once(self):
        current = self.framework.parent.parent / "Current"
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(self.framework.parent), str(current))         # any account may make this one
        else:
            current.symlink_to(self.framework.parent)
        theirs = [self.framework / "python3", self.framework / "python3.12"]
        self.add_pythons(*theirs)
        self.on_path = [current / "bin", self.path]
        had = self.there()
        self.walk()
        self.moved_once(*theirs)
        self.assertEqual(self.there(), had)

    def test_a_python_that_is_a_link_is_moved_as_that_link(self):
        self.add_pythons(self.framework / "python3.12")
        try:
            (self.framework / "python3").symlink_to("python3.12")
            (self.path / "python3").symlink_to(self.framework / "python3")
        except OSError:
            self.skipTest("this account may make no links")
        had = self.there()
        self.walk()
        self.moved_once(self.framework / "python3.12", self.framework / "python3", self.path / "python3")
        self.assertEqual(self.there(), had)

    def test_the_pythons_are_back_when_the_install_line_fails_or_runs_out_of_time(self):
        def cut():
            self.now = self.BEGAN + 540
            raise ci_install.TimeUp("still running: the install line")

        def breaks():
            raise AssertionError("no")
        for during, found in ((breaks, "c. no"),
                              (cut, "c. this step was cut, 540 of the walk's 540 seconds are used; still running: the install line")):
            with self.subTest(found=found):
                self.setUp()
                theirs = [self.path / "python3", self.framework / "python3.12"]
                self.add_pythons(*theirs)
                had, self.during = self.there(), during
                self.assertEqual(self.fails(), found)
                self.moved_once(*theirs)
                self.assertEqual(self.there(), had)

    def test_a_python_that_cannot_be_moved_fails_step_c_and_those_before_it_are_back(self):
        first, second, third = self.path / "python3", self.path / "python3.14", self.framework / "python3.12"
        self.add_pythons(first, second, third)
        had, self.refuses = self.there(), lambda path: path == second
        self.during = lambda: self.fail("the install line was typed")
        self.assertEqual(self.fails(), f"c. {second} could not be moved out of the way")
        self.assertEqual([source.name for source, _ in self.moves], ["python3", "python3.14", f"python3{ci_install.ASIDE}"])
        self.assertEqual(self.there(), had)

    def test_a_python_that_cannot_be_put_back_fails_step_c_and_the_others_are_back(self):
        for hangs in (False, True):
            with self.subTest(hangs=hangs):
                self.setUp()
                first, second = self.path / "python3", self.framework / "python3.12"
                self.add_pythons(first, second)

                def refuses(path):
                    if path.name == f"python3{ci_install.ASIDE}" and hangs:
                        raise ci_install.TimeUp("still running")
                    return path.name == f"python3{ci_install.ASIDE}"
                self.refuses = refuses
                self.assertEqual(self.fails(), f"c. not put back: {first}")
                self.assertTrue(second.exists())

    def test_an_environment_of_another_python_than_uvs_fails_in_step_d_and_in_step_g_and_names_it(self):
        other = f"{self.FRAMEWORK}/bin"
        self.python = other
        self.assertRegex(self.fails(), rf"^d\. .*: home = {re.escape(other)}$")
        self.setUp()
        self.again = lambda: setattr(self, "python", other)
        self.assertRegex(self.fails(), rf"^g\. .*: home = {re.escape(other)}$")
        self.setUp()
        self.python = f"{self.home}/python-of-another/bin"
        self.assertRegex(self.fails(), r"^d\. .*python-of-another/bin$")

    def test_an_environment_that_names_no_python_fails_in_step_d(self):
        installs = self.installs
        self.installs = lambda: (installs(), (self.home / "venv/pyvenv.cfg").unlink())[0]
        self.assertRegex(self.fails(), r"^d\. .*: no pyvenv\.cfg names it$")

    def test_the_places_and_names_of_a_python_are_those_of_install_sh(self):
        script = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn(f"for folder in {' '.join(ci_install.PYTHON_PLACES)}; do", script)
        self.assertIn('for python in "$1"/python3 "$1"/python3.1[2-9] "$1"/python3.[2-9][0-9]; do', script)
        self.assertEqual(ci_install.PYTHON_NAMES, ("python3", *(f"python3.1{last}" for last in range(2, 10)),
                                                   *(f"python3.{first}{last}" for first in range(2, 10) for last in range(10))))
        self.assertIn('"Darwin /usr/bin/python3"', script)
        self.assertEqual(ci_install.MACOS_FOLDERS, ("/usr/bin", "/bin"))

    def test_each_line_is_typed_into_zsh_and_has_it_as_its_shell(self):
        # a line that is typed into anything else fails in `run_`
        gone = {"ZDOTDIR": str(self.folder / "elsewhere"), "CACHEWARMER_DIR": str(self.folder / "elsewhere"),
                "CACHEWARMER_NO_START": "1", "PI_CACHE_RETENTION": "long"}
        self.walk(**gone)
        self.assertEqual(len(self.lines), 11)
        for _, env, _ in self.lines:
            self.assertEqual(env["SHELL"], "/bin/zsh")
            self.assertFalse(gone.keys() & env.keys())

    def test_any_one_trace_after_step_a_fails_and_is_named(self):
        def file(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        for name in (*self.SCHEDULED, *self.LABELS, *ci_install.LINUX_INSTALLED, *self.LONG.decode().splitlines(), "tray"):
            with self.subTest(name=name):
                self.setUp()
                if name == "tray":
                    self.makes = self.tray
                    named = f"the process {self.FRAMEWORK}/Resources/Python.app/Contents/MacOS/Python {self.home / 'tray.pyw'}"
                elif name in self.LABELS:
                    self.makes, named = lambda: self.loaded.add(name), f"the loaded LaunchAgent {name}"
                elif name in self.SCHEDULED or name in ci_install.LINUX_INSTALLED:
                    path = (self.user if name in self.SCHEDULED else self.home) / name
                    self.makes, named = lambda: file(path), str(path)
                else:
                    self.makes, named = lambda: self.bashrc.write_text(f"{name}\n"), f"the line in ~/.zshrc: {name}"
                said = self.fails()
                self.assertRegex(said, r"^a\. ")
                self.assertTrue(said.endswith(f"traces of an install: {named}"), said)

    def test_each_single_leftover_of_the_removal_fails_and_is_named(self):
        icon = f"the process {self.FRAMEWORK}/Resources/Python.app/Contents/MacOS/Python "
        for leaves, named in (*((name, lambda name=name: str(self.user / name)) for name in self.SCHEDULED),
                              *((f"loaded {label}", lambda label=label: f"the loaded LaunchAgent {label}") for label in self.LABELS),
                              *((f".cachewarmer/{name}", lambda name=name: str(self.home / name)) for name in ci_install.LINUX_INSTALLED),
                              ("tray", lambda: f"{icon}{self.home / 'tray.pyw'}")):
            with self.subTest(leaves=leaves):
                self.setUp()
                self.leaves = [leaves]
                self.assertEqual(self.fails(), f"h. still there: {named()}")

    def test_one_of_the_two_lines_left_in_the_profile_fails_and_is_named(self):
        for line in self.LONG.splitlines():
            with self.subTest(line=line):
                self.setUp()
                self.spoils = lambda: self.bashrc.write_bytes(self.was + b"\n" + line + b"\n")
                self.fails(f"h. still there: the line in ~/.zshrc: {line.decode()}; ~/.zshrc is not as it was before the install line")

    def test_a_profile_that_was_not_there_must_be_gone_again_and_another_the_same_to_the_byte(self):
        self.bashrc.unlink()
        self.walk()
        self.assertFalse(self.bashrc.exists())
        for there, spoils in ((False, lambda: self.bashrc.touch()), (True, lambda: self.bashrc.unlink()),
                              (True, lambda: self.bashrc.write_bytes(self.was.replace(b"-l", b"-a"))),
                              (True, lambda: self.bashrc.write_bytes(self.was + b"\n"))):
            self.setUp()
            if not there:
                self.bashrc.unlink()
            self.spoils = spoils
            self.assertEqual(self.fails(), "h. ~/.zshrc is not as it was before the install line")

    def test_a_profile_that_changed_before_prime_or_in_the_update_fails(self):
        def more():
            with self.bashrc.open("ab") as profile:
                profile.write(b"\n")
        self.makes = more
        self.assertEqual(self.fails(), "a. ~/.zshrc is not as it was")
        self.setUp()
        self.again = more
        self.assertEqual(self.fails(), "g. ~/.zshrc is not as it was before the update")

    def test_other_than_one_new_icon_after_the_update_fails_and_is_named(self):
        for icons, found in (([], "g. no process of the icon runs"), (["41", "42"], "g. 2 icons run, not one: the processes "),
                             (["40"], "g. the icon from before the update still runs: the process 40")):
            with self.subTest(found=found):
                self.setUp()

                def again():
                    self.quits()
                    for number in icons:
                        shutil.rmtree(self.processes / number, ignore_errors=True)
                        self.tray(number)
                self.again = again
                self.assertTrue(self.fails().startswith(found))

    def test_a_home_with_a_space_hides_no_icon(self):
        self.home = self.folder / "a user/.cachewarmer"
        self.tray()
        with (mock.patch.multiple(ci_install, run=self.run_, HOME=self.home, MAC=True), redirect_stdout(io.StringIO())):
            self.assertEqual(list(ci_install.unix_icon()), ["40"])

    def test_a_ps_that_did_not_answer_is_not_no_icon(self):
        run = self.run_
        self.run_ = lambda args, *rest, **kwargs: (CompletedProcess(args, 1, "", "no") if args[0] == "ps" else
                                                   run(args, *rest, **kwargs))
        self.assertEqual(self.fails(), "a. ps did not say which processes there are")

    def test_without_a_check_at_the_quarter_hour_the_walk_ends_after_its_540_seconds(self):
        for checks in ([], [self.BEGAN + 541]):
            with self.subTest(checks=checks):
                self.setUp()
                self.checks = checks
                self.assertEqual(self.fails(), "e. this step was cut, 540 of the walk's 540 seconds are used; com.cachewarmer.check "
                                               "got 0 of 1 checks through by itself in 540 seconds")
                self.assertEqual(self.now, self.BEGAN + 540)
                self.assertFalse((self.home / "state.json").exists())        # it went no further

    def test_a_walk_that_cannot_reach_the_next_quarter_hour_fails_at_once_and_leaves_prime_alone(self):
        self.QUARTER = self.BEGAN               # the one that it was meant to catch
        self.prime_does, self.checks = lambda: self.sleep(60), [self.QUARTER + 900]
        with mock.patch.object(ci_install, "still_session") as moved:
            self.assertEqual(self.fails(), "e. the next quarter hour comes in 840 seconds, and the walk has only 480 left: the Mac's "
                                           "runner came too late, which is no fault of CacheWarmer. `Re-run all jobs` repeats the run")
        moved.assert_not_called()
        self.real_prime_is_back()
        self.assertEqual(self.now, self.BEGAN + 60)             # no wait
        self.assertEqual(re.findall(r"(?m)^([a-z])\. ", self.shown.getvalue()), ["a", "b", "c", "d", "e"])

    def test_what_it_looks_for_is_what_the_program_makes(self):
        self.assertEqual(ci_install.AGENTS, (cachewarmer.AGENT, install.TRAY_AGENT))
        for label in ci_install.AGENTS:
            self.assertTrue(install.agent_file(label).as_posix().endswith(f"/Library/LaunchAgents/{label}.plist"))
        self.assertIn("com.cachewarmer.check com.cachewarmer.tray", (ROOT / "uninstall.sh").read_text(encoding="ascii"))


@unittest.skipUnless((ROOT / ".git").exists(), "a copy without git has no commit to serve")
class CrontabWalk(OwnPythons, Pinged, QuarterHour, Linux):
    """The whole walk without a user session and without a screen: a faked cron runs the check once the line is in."""
    ARGUMENTS, WHO = ("crontab",), "cron"
    RUNS = "CacheWarmer is running. There is no screen here, so there is no icon."
    LINE = "*/15 * * * * PATH=/usr/bin:/bin PI_CACHE_RETENTION=long '/home/me/a b/venv/bin/python' /home/me/.cachewarmer/cachewarmer.py check"
    ADD = "Not everything works yet: add the line above with crontab -e. The same line as this one then says whether it runs."
    LEFT = "Your crontab still has the line that runs CacheWarmer: remove it with `crontab -e`."
    HAD = "# his own\n0 1 * * * backup\n"

    def setUp(self):
        super().setUp()
        self.crontab, self.given, self.asked = self.HAD, [], []         # what it holds, what was put in, how it was called
        self.printed, self.first, self.first_exit, self.tells = f"no session here:\n{self.LINE}\n", self.ADD, 3, [self.LEFT]
        self.refuses = False

    def check(self, at):
        if self.LINE in (self.crontab or "").splitlines():
            super().check(at)

    def installs(self):
        if (self.home / "venv").exists():
            return None
        self.home.mkdir()
        for name in ("cachewarmer.py", "tray.pyw", "cache_set_by_install"):
            (self.home / name).touch()
        (self.home / "venv").mkdir()
        (self.home / "cachewarmer.log").write_text("what the log says\n")
        self.was = self.bashrc.read_bytes()
        with self.bashrc.open("ab") as profile:
            profile.write(b"\n" + self.LONG)
        self.process("40")
        return self.first_exit, f"Installing CacheWarmer ...\n{self.printed}{self.first}\n"

    def removes(self):
        code, text, errors = super().removes()
        first, *others = text.splitlines()
        return code, "\n".join((first, *self.tells, *others)) + "\n", errors

    def run_(self, args, env=None, timeout=300, **kwargs):
        if args[0] != "crontab":
            return super().run_(args, env, timeout, **kwargs)
        self.asked.append((args[1], ci_install.left()))
        if args[1] == "-l":
            return self.answer(args, *((1, "", "no crontab for him\n") if self.crontab is None else (0, self.crontab)))
        if args[1] == "-" and self.refuses and not self.given:
            self.given.append(kwargs["input"])
            return self.answer(args, 1, "", "bad minute\n")
        if args[1] == "-":
            self.given.append(kwargs["input"])
        self.crontab = kwargs["input"] if args[1] == "-" else None
        return self.answer(args, 0, "")

    def fails(self, *found, had=HAD):
        """It ends with these words, the crontab as it was then is shown, and after that it is as it was found."""
        self.crontab = had
        with self.assertRaises(AssertionError) as failed:
            self.walk()
        for words in found:
            self.assertIn(words, str(failed.exception))
        self.assertEqual(self.crontab, had)
        self.assertEqual([how for how, _ in self.asked[-2:]], ["-l", "-r" if had is None else "-"])
        self.assertEqual([left for _, left in self.asked[-2:]], [15, 15])
        self.assertIn("what the journal says", self.shown.getvalue())
        self.assertRegex(self.shown.getvalue(), r"\nthe walk took \d+ of its 1080 seconds\n")
        self.assertFalse(self.shown.getvalue().endswith("\nok\n"))
        return str(failed.exception)

    def test_all_steps_pass_and_the_printed_line_goes_in_as_it_stands_behind_what_was_there(self):
        for had in (self.HAD, None):
            with self.subTest(had=had):
                self.setUp()
                self.crontab = had
                self.walk(XDG_RUNTIME_DIR="/run/user/1", DBUS_SESSION_BUS_ADDRESS="unix:", DISPLAY=":0", WAYLAND_DISPLAY="w")
                shown = self.shown.getvalue()
                self.assertEqual(re.findall(r"(?m)^([a-z])\. ", shown), ["a", "b", "c", "e", "d", "d", "h"])
                self.assertEqual(re.findall(r"(?m)^step (\w) took (\d+) seconds$", shown), [
                    ("a", "0"), ("b", "0"), ("c", "0"), ("e", str(self.QUARTER - self.BEGAN)), ("d", "0"), ("h", "0")])
                self.assertTrue(shown.endswith("\nok\n"))
                self.assertIn("\nthe walk took 400 of its 1080 seconds\n", shown)
                self.assertEqual(self.given[0], (had or "") + self.LINE + "\n")
                self.assertEqual(self.crontab, had)
                self.assertEqual([how for how, _ in self.asked], ["-l", "-", "-r" if had is None else "-"])
                self.assertEqual(sum("/install.sh" in line and "127.0.0.1" in line for line, *_ in self.lines), 3)
                for _, env, _ in self.lines:
                    self.assertFalse({"XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY"} & env.keys())

    def test_each_single_fault_fails_and_is_named(self):
        for name, value, found in (
                ("printed", "", "c. the install printed no line that begins with */15 * * * * "),
                ("printed", self.LINE.replace("*/15", "*") + "\n", "c. the install printed no line that begins with */15 * * * * "),
                ("first", self.RUNS, f"c. the last line of the install is: {self.RUNS}"),
                ("first_exit", 0, "c. the install ended with exit 0, not 3"),
                ("refuses", True, "c. crontab did not take the printed line: exit 1"),
                ("checks", [], "e. cron got 0 of 1 checks through by itself in 930 seconds"),
                ("last", self.ADD, f"d. the last line of the install is: {self.ADD}"),
                ("doctor", [*self.DOCTOR[:2], "FAIL systemd user timer: missing", self.DOCTOR[3]], "FAIL systemd user timer: missing"),
                ("tells", [], self.LEFT)):
            for had in (self.HAD, None):
                with self.subTest(name=name, found=found, had=had):
                    self.setUp()
                    setattr(self, name, value)
                    self.fails(found, had=had)

    def test_a_check_that_the_install_itself_got_through_is_not_crons(self):
        installs = self.installs
        self.installs = lambda: (installs(), Linux.check(self, self.now))[0]
        self.checks = []
        self.fails("e. cron got 0 of 1")

    def test_a_check_that_never_comes_is_waited_for_no_longer_than_the_walk_has(self):
        self.prime_does, self.checks = lambda: self.sleep(200), []
        self.assertTrue(self.fails().startswith("e. this step was cut, 1080 of the walk's 1080 seconds are used; cron got 0 of 1"))
        self.assertEqual(self.now, self.BEGAN + 1080)
        self.assertIn(f"\n{self.LINE}\n", self.shown.getvalue().partition("the walk took 1080 ")[2])

    def test_a_step_does_not_begin_when_the_time_is_over(self):
        self.prime_does, self.checks = lambda: self.sleep(200), [self.BEGAN + 1080]
        self.assertEqual(self.fails(), "d. this step was not begun: 1080 of the walk's 1080 seconds are used")
        self.assertNotIn("\nd. ", self.shown.getvalue())
        self.assertNotIn("step d took", self.shown.getvalue())

    def test_a_command_that_runs_past_the_time_is_cut_and_its_step_is_named(self):
        def hangs():
            self.now = self.BEGAN + 1078
            self.real_run([sys.executable, "-c", "import time; time.sleep(60)"])
        self.prime_does = hangs
        self.assertRegex(self.fails(), r"^b\. this step was cut, 1078 of the walk's 1080 seconds are used; still running: ")

    def test_the_sentences_are_those_of_the_program(self):
        self.assertEqual(ci_install.ADD_THE_LINE, f"Not everything works yet: {install.not_working(install.NO_SCHEDULE, False)}")
        self.assertTrue(install.crontab_line().startswith(ci_install.CRONTAB_BEGINS))
        self.assertIn(f"say '{ci_install.CRONTAB_LEFT}'\n", (ROOT / "uninstall.sh").read_text(encoding="ascii"))


class Ways(Folder):
    """Which way an argument and a system lead to. Nothing is run."""

    def main(self, platform, *args):
        with (mock.patch("sys.platform", platform), mock.patch.object(ci_install, "WINDOWS", platform == "win32"),
              mock.patch.object(ci_install, "MAC", platform == "darwin"),
              mock.patch.object(ci_install, "HOME", self.folder / "none"), mock.patch.object(ci_install, "run") as run,
              mock.patch.object(ci_install, "stranger") as stranger):
            try:
                ci_install.main(args)
                said = None
            except SystemExit as ended:
                said = ended.code           # a text: Python prints it and ends with 1
        run.assert_not_called()
        return said, [call.args[0] for call in stranger.call_args_list]

    def test_the_way_by_the_crontab_is_for_linux_and_by_its_argument_alone(self):
        self.assertEqual(self.main("linux"), (None, [ci_install.walk]))
        self.assertEqual(self.main("linux", "crontab"), (None, [ci_install.crontab_walk]))
        self.assertEqual(self.main("win32"), (None, [ci_install.walk]))
        self.assertEqual(self.main("darwin"), (None, [ci_install.walk]))
        for platform, args in (("win32", ["crontab"]), ("darwin", ["crontab"]), ("linux", ["cron"]), ("linux", ["crontab", "more"])):
            with self.subTest(platform=platform, args=args):
                said, called = self.main(platform, *args)
                self.assertEqual(said, "ci_install.py takes no argument but crontab, and that on Linux only; given: "
                                       f"{' '.join(args)}.")
                self.assertEqual(called, [])


@unittest.skipUnless((ROOT / ".git").exists(), "a copy without git has no commit to serve")
class Fault(Folder):
    """What `served` gives for each value of FAULT."""
    SCRIPTS = SERVED[:4]

    def served(self, fault, suffix=".zip"):
        """The scripts as they are fetched, and the files of the archive."""
        with tempfile.TemporaryDirectory(dir=self.folder) as folder, mock.patch.dict(os.environ):
            os.environ.pop("FAULT", None)
            if fault is not None:
                os.environ["FAULT"] = fault
            archive = Path(folder) / f"cachewarmer{suffix}"
            with ci_install.served(archive) as address:
                scripts = {name: urllib.request.urlopen(f"{address}/{name}").read() for name in self.SCRIPTS}
            if suffix == ".zip":
                with zipfile.ZipFile(archive) as release:
                    return scripts, {name: release.read(name) for name in release.namelist()}
            with tarfile.open(archive) as release:
                return scripts, {file.name: release.extractfile(file).read() for file in release if file.isfile()}

    def test_only_the_scripts_of_the_fault_differ_in_that_one_name_and_the_archive_never(self):
        commit = {name: subprocess.run(["git", "cat-file", "blob", f"HEAD:{name}"], cwd=ROOT, check=True, capture_output=True).stdout
                  for name in self.SCRIPTS}
        for suffix in (".zip", ".tar.gz"):
            archive = self.served(None, suffix)[1]
            self.assertIn("cachewarmer/requirements.txt", archive)
            for fault, changed, name in ((None, (), b""), ("", (), b""), ("none", (), b""),
                                         ("install", ("install.ps1", "install.sh"), b"requirements.txt"),
                                         ("remove", ("uninstall.ps1", "uninstall.sh"), b"start.py")):
                with self.subTest(suffix=suffix, fault=fault):
                    self.shown.truncate(0)
                    scripts, files = self.served(fault, suffix)
                    self.assertEqual(files, archive)
                    self.assertEqual("FAULT=" in self.shown.getvalue(), bool(changed))
                    for script in self.SCRIPTS:
                        self.assertEqual(scripts[script] != commit[script], script in changed, script)
                        self.assertNotIn(b"no-such-file", commit[script])
                        if script in changed:
                            self.assertNotIn(name, scripts[script])
                            self.assertEqual(scripts[script].replace(b"no-such-file", name), commit[script])

    def test_another_value_stops_with_a_sentence_that_names_the_three(self):
        for fault in ("instal", "Install", " "):
            with self.subTest(fault), self.assertRaises(SystemExit) as ended:
                self.served(fault)
            self.assertEqual(ended.exception.code, f"FAULT is one of none, install, remove; given: {fault}.")

    def test_a_script_that_does_not_name_the_file_any_more_stops_the_walk(self):
        with (mock.patch.dict(ci_install.FAULTS, remove=("gone.py", ("uninstall.ps1", "uninstall.sh"))),
              self.assertRaises(SystemExit) as ended):
            self.served("remove")
        self.assertEqual(ended.exception.code,
                         "The fault `remove` cannot be put in: uninstall.ps1 does not name gone.py any more.")


# an icon that is never shown; prints its process id once it can be clicked, a line at each click, and ends with its stdin
HIDDEN_ICON = """import os, sys
import pystray
from PIL import Image
def ready(icon):
    print(os.getpid(), flush=True)
    sys.stdin.read()
    os._exit(0)
menu = pystray.Menu(pystray.MenuItem('Other', lambda: print('other', flush=True)),
                    pystray.MenuItem('Open', lambda: print('open', flush=True), default=True))
pystray.Icon('CacheWarmer', Image.new('RGB', (16, 16)), 'CacheWarmer', menu).run(setup=ready)
"""


# a window that is never shown; prints whether its process counts in pixels, and whether its place is the one Tk knows
HIDDEN_WINDOW = """import ctypes, sys, tkinter
sys.path.insert(0, sys.argv[1])
import ci_tray
ci_tray.count_in_pixels()
root = tkinter.Tk()
root.withdraw()
root.geometry('300x200+70+50')
root.update()
x, y = root.winfo_rootx(), root.winfo_rooty()
handle = ctypes.WinDLL('user32').GetParent(root.winfo_id())
print((bool(ctypes.WinDLL('user32').IsProcessDPIAware()), ci_tray.area(handle) == (x, y, x + 300, y + 200)))
"""


# a window that is never shown and answers messages; prints its handle, and ends with its stdin
HIDDEN_ANSWERING = """import ctypes, sys, threading, tkinter
root = tkinter.Tk()
root.withdraw()
root.update()
print(ctypes.WinDLL('user32').GetParent(root.winfo_id()), flush=True)
ended = threading.Event()
threading.Thread(target=lambda: (sys.stdin.read(), ended.set()), daemon=True).start()
def look():
    root.quit() if ended.is_set() else root.after(20, look)
look()
root.mainloop()
"""


class Click(Folder):
    """ci_tray.py. The windows, the clock and the screen are faked, but for the last three tests, whose icons and windows are
    their own and never shown."""
    ICONS = [(1, "CacheWarmer123SystemTrayIcon", "", False), (2, "CacheWarmer123SystemTrayIcon", "", False)]
    CLOSED, OPEN = (3, "TkTopLevel", "CacheWarmer", False), (3, "TkTopLevel", "CacheWarmer", True)
    PLACE = XScreen.PLACE                       # of the opened window, on a screen of 100 x 80

    def click(self, there, opens_at=None, platform="win32", closes_at=1000, grab=None, on_top=lambda x, y: Click.OPEN[:3]):
        """What it ended with, the windows it clicked, and how long it waited. `grab`: what stands in for the screen. `on_top`:
        what lies on top at a point."""
        clicked, now = [], [100.0]
        self.raised, self.asked = [], []            # (the window, when), and the points
        self.picture, self.grabbed = self.folder / "pictures/windows.png", []

        def screen():
            self.grabbed.append(now[0] - 100)
            return grab()
        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))

        def windows(processes):
            self.assertEqual(processes, {7, 8})
            is_open = clicked and opens_at is not None and 100 + opens_at <= now[0] < 100 + closes_at
            return [*there, self.OPEN] if is_open else there

        with (mock.patch("sys.platform", platform),
              mock.patch.multiple(ci_tray, windows=windows, click=lambda handle: clicked.append(handle) or True, time=clock,
                                  count_in_pixels=lambda: None, grab=screen, area={3: self.PLACE}.get,
                                  put_on_top=lambda handle: self.raised.append((handle, now[0] - 100)) or True,
                                  on_top=lambda x, y: self.asked.append((x, y)) or on_top(x, y))):
            try:
                said = ci_tray.main([str(self.picture), "7", "8"])
            except SystemExit as ended:
                said = ended.code           # a text: Python prints it and ends with 1
        return said, clicked, now[0] - 100

    @needs_pillow
    def test_the_icons_windows_are_clicked_and_the_opened_one_is_waited_for_and_had_time_to_fill(self):
        from PIL import Image
        for opens_at in (0, 29):
            image = picture_of_a_screen((60, 50))
            said, clicked, waited = self.click([*self.ICONS, self.CLOSED], opens_at, grab=lambda: image)
            self.assertEqual((said, clicked), (None, [1, 2]))
            self.assertAlmostEqual(waited, opens_at + 10, delta=0.3)
            self.assertEqual(self.grabbed, [waited])
            self.assertEqual(self.raised, [(3, waited - 10)])
            self.assertEqual(set(self.asked), self.POINTS)
            with Image.open(self.picture) as saved:
                self.assertEqual((saved.format, saved.size, saved.tobytes()), ("PNG", (100, 80), image.tobytes()))
        self.assertIn("the window CacheWarmer opened 29", self.shown.getvalue())

    @needs_pillow
    def test_a_picture_with_one_colour_under_the_window_fails_and_is_kept(self):
        for points in ((), ((39, 50), (90, 50), (60, 29), (60, 70))):           # the second: right beside the window
            with self.subTest(points=points):
                said, *_ = self.click(self.ICONS, 0, grab=lambda: picture_of_a_screen(*points))
                self.assertEqual(said, "The picture shows nothing of the window: the part under it, (40, 30, 90, 70), is one "
                                       "single colour or off the screen.")
                self.assertTrue(self.picture.is_file())
        for point in ((40, 30), (89, 69)):
            with self.subTest(point=point):
                self.assertIsNone(self.click(self.ICONS, 0, grab=lambda: picture_of_a_screen(point))[0])

    # the middle of PLACE, and 16 pixels inwards from its corners
    POINTS = {(65, 50), (56, 46), (56, 53), (73, 46), (73, 53)}

    @needs_pillow
    def test_another_window_on_top_at_a_single_point_fails_is_named_and_the_picture_is_kept(self):
        console = (9, "CASCADIA_HOSTING_WINDOW_CLASS", "C:\\of\\the runner\\Host.exe")
        many = [(x, y) for x in range(41, 89, 3) for y in range(31, 69, 3)]
        for point in self.POINTS:
            for when in ("before", "after", "both"):        # the picture was taken
                with self.subTest(point=point, when=when):
                    def on_top(x, y):
                        covers = when == "both" or (when == "after") == bool(self.grabbed)
                        return console if (x, y) == point and covers else self.OPEN[:3]
                    shutil.rmtree(self.folder / "pictures", ignore_errors=True)
                    said, *_ = self.click(self.ICONS, 0, grab=lambda: picture_of_a_screen(*many), on_top=on_top)
                    self.assertEqual(said, "The window is covered: class CASCADIA_HOSTING_WINDOW_CLASS, title "
                                           "`C:\\of\\the runner\\Host.exe`, lies over it, so the picture does not show it.")
                    self.assertTrue(self.picture.is_file())

    @needs_pillow
    def test_a_point_off_the_screen_where_no_window_is_covers_nothing(self):
        self.assertIsNone(self.click(self.ICONS, 0, grab=lambda: picture_of_a_screen((60, 50)), on_top=lambda x, y: None)[0])

    @needs_pillow
    def test_what_lies_off_the_screen_is_no_colour_of_the_picture(self):
        from PIL import Image
        white = Image.new("RGB", (100, 80), "white")
        for place in ((-20, 10, 50, 40), (60, 50, 130, 120), (100, 0, 150, 40), (-32000, -32000, -31900, -31900), (0, 0, 0, 0)):
            self.assertFalse(ci_tray.shows_something(white, place), place)
        self.assertTrue(ci_tray.shows_something(picture_of_a_screen(), (-20, 10, 50, 40)))

    def test_a_screen_that_gives_no_picture_and_a_window_that_closed_again_fail(self):
        def none():
            raise OSError("screen grab failed")
        self.assertEqual(self.click(self.ICONS, 0, grab=none)[0], "The screen gave no picture: screen grab failed.")
        self.assertFalse(self.picture.exists())
        said, *_ = self.click(self.ICONS, 0, closes_at=5)
        self.assertEqual(said, "The window was closed again within 10 seconds, so there is no picture of it.")
        self.assertEqual(self.grabbed, [])

    def test_a_window_that_does_not_open_fails_after_30_seconds(self):
        said, clicked, waited = self.click([*self.ICONS, self.CLOSED, (4, "tooltips", "", True)])
        self.assertEqual((said, clicked), ("The window did not open within 30 seconds after the click on the icon.", [1, 2]))
        self.assertAlmostEqual(waited, 30, delta=0.3)

    def test_without_a_window_of_the_icon_or_with_an_open_one_nothing_is_clicked(self):
        for there, found in (([], "no window of the icon in the processes 7, 8."), ([self.CLOSED], "no window of the icon"),
                             ([*self.ICONS, self.OPEN], "was open before the click")):
            with self.subTest(found=found):
                said, clicked, waited = self.click(there)
                self.assertIn(found, said)
                self.assertEqual((clicked, waited), ([], 0))

    def test_on_another_system_it_says_one_sentence(self):
        self.assertEqual(self.click(self.ICONS, platform="freebsd14"),
                         ("ci_tray.py has no way to click the icon on this system yet.", [], 0))

    def mac_click(self, prepare=lambda mac: None, **screen):
        """As `click`, on a stand-in for a Mac, which is returned too."""
        self.picture = self.folder / "pictures/mac.png"
        shutil.rmtree(self.picture.parent, ignore_errors=True)
        now = [100.0]
        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        mac = MacScreen(lambda: now[0], **screen)
        prepare(mac)
        said = mac.ci_tray([str(self.picture), "40"], clock)
        return said, mac, now[0] - 100

    ICON, CHOSEN = ((2, 1), None), ((2, 1), "Open CacheWarmer")

    @needs_pillow
    def test_on_a_mac_the_icon_is_clicked_and_its_entry_chosen_in_whichever_menu_bar_it_is(self):
        from PIL import Image

        def first_bar(mac):
            mac.menus = {(1, 1): mac.MENU}
        for prepare, asked in ((lambda mac: None, ["list", self.ICON, self.CHOSEN]),
                               (first_bar, ["list", ((1, 1), None), ((1, 1), "Open CacheWarmer")]),
                               (lambda mac: mac.closed.add((2, 1)), ["list", self.ICON, "list", self.CHOSEN])):
            for opens_after in (0, 29):
                with self.subTest(asked=asked, opens_after=opens_after):
                    said, mac, waited = self.mac_click(prepare, opens_after=opens_after)
                    self.assertEqual((said, mac.asked), (None, asked))
                    self.assertAlmostEqual(waited, opens_after + 10, delta=0.3)
                    self.assertEqual(mac.grabbed, [100, 100 + waited])
                    with Image.open(self.picture) as saved:
                        self.assertEqual((saved.format, saved.tobytes()), ("PNG", mac.after().tobytes()))
        shown = self.shown.getvalue()
        self.assertIn("\nmenu bar 2, item 1: Open CacheWarmer, missing value, Pause all until 07:00, ", shown)
        self.assertIn("\nmenu bar 2, item 1: no menu\n", shown)
        self.assertIn(f"\nthe screen, 200 x 150, is in {self.picture}; the window is at {MacScreen.INSIDE}\n", shown)

    @needs_pillow
    def test_on_a_mac_a_screencapture_that_fails_is_said_in_one_sentence(self):
        def fails():
            raise subprocess.CalledProcessError(1, ["screencapture", "-x", "/var/a.png"])

        def none():
            raise OSError("cannot identify image file '/var/a.png'")
        failed = "Command '['screencapture', '-x', '/var/a.png']' returned non-zero exit status 1."
        for fault, found in ((fails, failed), (none, "cannot identify image file '/var/a.png'.")):
            said, mac, waited = self.mac_click(lambda mac: setattr(mac, "before", fault))
            self.assertEqual((said, mac.asked, waited), (f"The screen gave no picture before the click: {found}", [], 0))
            said, mac, _ = self.mac_click(lambda mac: setattr(mac, "after", fault))
            self.assertEqual((said, mac.asked[-1]), (f"The screen gave no picture: {found}", self.CHOSEN))
            self.assertFalse(self.picture.exists())

    @needs_pillow
    def test_on_a_mac_only_the_part_under_the_window_counts_at_any_scale_and_a_refused_picture_is_kept(self):
        def noted(image):
            """The same pixels, with another note of the file they came from."""
            image.info["date"] = "later"
            return image
        same, single = "looks as it did before the click.", "is one single colour or off the screen."
        for scale in (1, 2):
            place = tuple(edge * scale for edge in MacScreen.INSIDE)
            for name, after, why in (
                    ("a window that shows something", lambda mac: mac.with_window((90, 80)), None),
                    ("its first and its last point", lambda mac: mac.with_window((50, 60), (129, 99)), None),
                    ("an empty window", lambda mac: mac.with_window(), single),
                    ("an empty one, and points beside it", lambda mac: mac.with_window((10, 10), (180, 90), (90, 130)), single),
                    ("the desktop alone", lambda mac: noted(mac.desktop()), same),
                    ("a change of one point under it", lambda mac: mac.desktop((90, 80)), None),
                    ("changes beside it alone", lambda mac: mac.desktop((30, 80), (145, 80), (90, 10), (90, 115), (180, 145)), same)):
                with self.subTest(name=name, scale=scale):
                    said, mac, _ = self.mac_click(lambda mac: (setattr(mac, "scale", scale), setattr(mac, "after", lambda: after(mac))))
                    self.assertEqual(said, why and f"The picture shows nothing of the window: the part under it, {place}, {why}")
                    self.assertTrue(self.picture.is_file())

    @needs_pillow
    def test_on_a_mac_a_menu_without_the_entry_is_said_and_nothing_is_chosen(self):
        def others(mac):
            mac.menus[2, 1] = ["Open", "Quit"]
        for prepare, asked in ((others, ["list"]), (lambda mac: mac.menus.clear(), ["list"]),
                               (lambda mac: (others(mac), mac.closed.add((2, 1))), ["list", self.ICON, "list"])):
            said, mac, waited = self.mac_click(prepare)
            self.assertEqual((said, mac.asked, waited), (
                "The process 40 has no menu with the entry Open CacheWarmer in a menu bar.", asked, 0))

    @needs_pillow
    def test_on_a_mac_an_osascript_that_is_refused_or_hangs_is_said_in_one_line(self):
        refused = "execution error: osascript is not allowed\nassistive access. (-25211)\n"
        for at, doing in (("list", "list the menus of the process 40"), (self.ICON, "click menu bar item 1 of menu bar 2"),
                          (self.CHOSEN, "choose Open CacheWarmer")):
            def refuses(asked):
                return CompletedProcess([], 1, "", refused) if asked == at else None

            def hangs(asked):
                if asked == at:
                    raise subprocess.TimeoutExpired("osascript", 30)
            for fault, found in ((refuses, f"osascript was asked to {doing} and ended with exit 1: execution error: osascript is not "
                                           "allowed assistive access. (-25211)"),
                                 (hangs, f"osascript hangs: asked to {doing}, it gave no answer within 30 seconds.")):
                with self.subTest(found=found):
                    said, mac, _ = self.mac_click(lambda mac: setattr(mac, "fault", fault))
                    self.assertEqual((said, mac.asked[-1]), (found, at))

    @needs_pillow
    def test_on_a_mac_a_window_that_was_open_does_not_open_or_closes_again_fails(self):
        said, mac, waited = self.mac_click(lambda mac: mac.others.append(mac.window(6, 40, 0)))
        self.assertEqual((said, mac.asked, waited), (
            "The window of the processes 40 was open before the click, so a click shows nothing.", [], 0))
        # those that are there all the time: of another process, in another layer, and not on the screen
        said, _, waited = self.mac_click(lambda mac: mac.others.append(mac.window(6, 40, 0, False)), opens_after=None)
        self.assertEqual(said, "The window did not open within 30 seconds after the click on the icon.")
        self.assertAlmostEqual(waited, 30, delta=0.3)
        self.assertIn("(4, 0, None, False)", self.shown.getvalue())
        self.assertEqual(self.mac_click(closes_after=5)[0],
                         "The window was closed again within 10 seconds, so there is no picture of it.")

    def x_click(self, prepare=lambda screen: None, image=None, **screen):
        """As `click`, on a stand-in for the X screen, which is returned too."""
        now = [100.0]
        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        x = XScreen(lambda: now[0], **screen)
        prepare(x)
        return x.ci_tray([str(self.folder / "pictures/linux.png"), "7"], clock, image), x, now[0] - 100

    @needs_pillow
    def test_on_linux_only_the_window_of_the_icon_gets_one_press_of_the_left_button(self):
        said, x, waited = self.x_click(image=picture_of_a_screen((60, 50)), opens_after=3)
        self.assertIsNone(said)
        self.assertAlmostEqual(waited, 13, delta=0.3)
        (event, mask), = x.icon.got
        self.assertEqual((event.type, event.detail, event.window, event.root, mask), (4, 1, x.icon, x.root, 0))
        self.assertEqual([window.got for window in (x.other, x.nameless, x.opened)], [[], [], []])
        self.assertIn("the window is at (40, 30, 90, 70)", self.shown.getvalue())
        self.assertTrue((self.folder / "pictures/linux.png").is_file())

    @needs_pillow
    def test_on_linux_and_on_a_mac_no_window_is_put_on_top_and_none_is_asked_for(self):
        with mock.patch.object(ci_tray, "put_on_top") as put, mock.patch.object(ci_tray, "on_top") as asked:
            self.assertIsNone(self.x_click(image=picture_of_a_screen((60, 50)))[0])
            self.assertIsNone(self.mac_click()[0])
        put.assert_not_called()
        asked.assert_not_called()

    def test_on_linux_the_window_of_the_icon_is_not_the_opened_one_also_when_it_is_on_the_screen(self):
        def only_the_icon(x):
            x.windows, x.icon.viewable = [x.other, x.icon], True
        said, x, waited = self.x_click(only_the_icon)
        self.assertEqual((said, len(x.icon.got)), ("The window did not open within 30 seconds after the click on the icon.", 1))
        self.assertAlmostEqual(waited, 30, delta=0.3)

    def test_on_linux_no_screen_no_icon_or_a_refused_press_is_said_and_a_window_that_closed_meanwhile_is_passed_over(self):
        self.assertEqual(self.x_click(lambda x: setattr(x, "there", False))[0],
                         'ci_tray.py found no X screen: Bad display name ""')
        said, x, waited = self.x_click(lambda x: setattr(x.icon, "gone", True))
        self.assertEqual((said, x.icon.got, waited), (
            "The icon of the processes 7 has no X window, so pystray shows it in another way and there is nothing to click.", [], 0))
        self.x_click(lambda x: (setattr(x.other, "gone", True), setattr(x.icon, "refuses", True)), opens_after=None)
        self.assertIn("click on CacheWarmerSystemTrayIcon: refused\n", self.shown.getvalue())

    def hidden_icon(self):
        icon = subprocess.Popen([sys.executable, "-c", HIDDEN_ICON], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(icon.communicate, timeout=30)
        return icon, icon.stdout.readline().strip()

    @unittest.skipUnless(sys.platform == "win32", "the messages of Windows")
    def test_the_click_runs_the_default_entry_of_the_given_process_and_of_no_other(self):
        (icon, number), (other, _) = self.hidden_icon(), self.hidden_icon()
        with mock.patch.multiple(ci_tray, OPENED_WITHIN=2, count_in_pixels=lambda: None):       # it would hold for all tests
            for given, found in ((number, "did not open"), (str(os.getpid()), "no window of the icon")):
                with self.assertRaises(SystemExit) as ended:
                    ci_tray.main([str(self.folder / "windows.png"), given])
                self.assertIn(found, ended.exception.code)
        self.assertEqual(icon.communicate(timeout=30)[0], "open\n")
        self.assertEqual(other.communicate(timeout=30)[0], "")

    @unittest.skipUnless(sys.platform == "win32", "the windows of Windows")
    def test_the_place_of_a_window_is_that_of_its_inside_in_pixels(self):
        done = subprocess.run([sys.executable, "-c", HIDDEN_WINDOW, str(ROOT / "tests")], env={**os.environ, **RUNNER},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout, "(True, True)\n", done.stderr)

    @unittest.skipUnless(sys.platform == "win32", "the windows of Windows")
    def test_a_window_of_another_process_is_put_on_top_and_a_hidden_one_stays_hidden(self):
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32")
        other = subprocess.Popen([sys.executable, "-c", HIDDEN_ANSWERING], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(other.communicate, timeout=30)
        handle = int(other.stdout.readline())
        window = wintypes.HWND(handle)

        def topmost():
            return bool(user32.GetWindowLongW(window, -20) & 0x8)           # GWL_EXSTYLE, WS_EX_TOPMOST
        self.assertFalse(topmost())
        self.assertTrue(ci_tray.put_on_top(handle))
        until = time.time() + 20
        while not topmost() and time.time() < until:                        # the call does not wait for the window
            time.sleep(0.05)
        self.assertEqual((topmost(), bool(user32.IsWindowVisible(window))), (True, False))


@unittest.skipUnless(sys.platform == "win32" and (ROOT / ".git").exists(), "Windows PowerShell, and a commit to serve")
class RealLine(Place, unittest.TestCase):
    shell = "powershell"

    def test_with_the_fault_in_it_the_install_stops_and_copies_no_program(self):
        (self.base / "commit").mkdir()
        archive = self.base / "commit/cachewarmer.zip"
        with (redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), mock.patch.dict(os.environ, FAULT="install"),
              ci_install.served(archive) as address):
            env = self.environment(self.base, CACHEWARMER_ZIP=str(archive))
            self.assertEqual((env["CACHEWARMER_DIR"], env["CACHEWARMER_NO_START"]), (str(self.target(self.base)), "1"))
            done = ci_install.typed(f"irm {address}/install.ps1 | iex", env, cwd=self.base / "here")
        self.stopped(done, f"{archive} is not CacheWarmer: its program files are not in it")
        self.assertFalse(self.target(self.base).exists())

    def test_typed_without_prime_it_says_the_one_sentence_and_makes_no_folder(self):
        empty = self.base / "empty"
        empty.mkdir()
        (self.base / "commit").mkdir()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), ci_install.served(self.base / "commit/cachewarmer.zip") as address:
            for inherited in ({}, {"CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py")}):
                with self.subTest(inherited=inherited), mock.patch.dict(os.environ, inherited):
                    env = self.environment(self.base, CACHEWARMER_PRIME=None, USERPROFILE=str(empty))
                    self.assertNotIn("CACHEWARMER_PRIME", env)
                    self.assertEqual((env["CACHEWARMER_DIR"], env["CACHEWARMER_NO_START"]), (str(self.target(self.base)), "1"))
                    done = ci_install.typed(f"irm {address}/install.ps1 | iex", env, cwd=self.base / "here")
                    self.assertEqual(done.stdout, f"{NO_PRIME}\n", done.stderr)
                    self.only_powershells_own(empty)
                    self.assertFalse(self.target(self.base).exists())
                    self.assertEqual(os.listdir(self.base / "temp"), [])


# a console program: gives its window the title that it is given, says so, and ends with its stdin
CONSOLE = """import ctypes, sys
ctypes.WinDLL('kernel32').SetConsoleTitleW(sys.argv[1])
print('ready', flush=True)
sys.stdin.read()
"""


@unittest.skipUnless(sys.platform == "win32", "the windows of Windows")
class ConsoleWindow(Folder):
    """The real look, at a console of its own, which is minimized and does not take the focus."""

    def console(self, flags):
        """Starts it. Returns its process id and the windows with its title, once there is one or some seconds went by."""
        title = f"a console of the tests {os.getpid()} {flags}"
        minimized = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=7)       # SW_SHOWMINNOACTIVE
        program = subprocess.Popen([sys.executable, "-c", CONSOLE, title], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                   creationflags=flags, startupinfo=minimized)
        self.addCleanup(program.communicate, timeout=30)
        self.assertEqual(program.stdout.readline(), "ready\n")
        until, found = time.time() + (20 if flags == subprocess.CREATE_NEW_CONSOLE else 2), []
        while not found and time.time() < until:
            time.sleep(0.05)
            found = [window for window in ci_install.windows() if title in window[2]]
        return program.pid, found

    def test_a_console_is_found_and_one_without_a_window_is_not(self):
        _, ((_, kind, _, visible, process),) = self.console(subprocess.CREATE_NEW_CONSOLE)
        self.assertIn(kind, ci_install.CONSOLES)
        self.assertTrue(visible)
        self.assertRegex(process, r"(?i)\.exe \(\d+\)$")
        self.assertEqual(self.console(subprocess.CREATE_NO_WINDOW)[1], [])

    def test_the_watch_itself_fails_for_it(self):
        # another program of this computer may open a console meanwhile: so only its own is asked for
        with self.assertRaisesRegex(AssertionError, "^e. a console window showed: class ") as failed, ci_install.no_console_window():
            _, ((_, kind, _, _, process),) = self.console(subprocess.CREATE_NEW_CONSOLE)
        self.assertRegex(str(failed.exception), f"class {kind}, title `[^`]*`, process {re.escape(process)}")


@unittest.skipUnless(sys.platform == "win32", "the .cmd file of Windows")
class Terminal(Folder):
    """The .cmd file that Explorer opens on the runner. Here `cmd` runs it without a window, and nothing is opened."""

    def test_it_writes_what_the_variable_is_or_that_there_is_none(self):
        without = {key: value for key, value in os.environ.items() if not key.upper().startswith("PI_CACHE_RETENTION")}
        for name in ("plain", "with a space"):
            for has, answer in (({"PI_CACHE_RETENTION": "long"}, ["long"]), ({}, []), ({"PI_CACHE_RETENTION": "a & b=c"}, ["a & b=c"]),
                                ({"PI_CACHE_RETENTION_OTHER": "long"}, [])):
                with self.subTest(name=name, has=has):
                    folder = self.folder / name
                    folder.mkdir()
                    script = folder / "terminal.cmd"
                    script.write_text(ci_install.ASKS, encoding="ascii", newline="\r\n")
                    done = subprocess.run(f'cmd /c ""{script}""', cwd=folder, env={**without, **has}, stdin=subprocess.DEVNULL,
                                          capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
                    self.assertEqual((done.stdout, done.stderr), (b"", b""))
                    self.assertEqual(sorted(os.listdir(folder)), [ci_install.ANSWER, "terminal.cmd"])
                    self.assertEqual(ci_install.answered(folder), answer)
                    shutil.rmtree(folder)


class StandIn(Folder):
    """The stand-in for prime-agent as this system runs it, asked by the real program. Prime is looked for in the user's folder
    and then on the PATH: so the user folder is a new one, and no check starts before the stand-in is in it."""

    def checks(self, minutes, *arguments, times=1):
        """How many pings were sent after each of these checks, with the session still for so many minutes."""
        user = self.folder / f"a user {minutes}"
        prime, home = user / ci_install.PRIME_IN_HOME, user / "an empty home"
        prime.parent.mkdir(parents=True)
        home.mkdir()
        prime.write_bytes(REAL_PRIME)
        env = {key: value for key, value in os.environ.items() if not key.startswith(("CACHEWARMER_", "FAKE_", "PRIME_AGENT_"))}
        env.update(USERPROFILE=str(user), HOME=str(user), CACHEWARMER_HOME=str(home))
        if "--short" in arguments:
            (home / "last_minute_check").touch()
        sent = []
        with mock.patch.object(ci_install, "PRIME", prime):
            with ci_install.still_session(minutes) as folder:
                for _ in range(times):
                    self.assertTrue(prime.is_file() and prime.read_bytes() != REAL_PRIME, "the stand-in is not there")
                    done = ci_install.run([sys.executable, str(ROOT / "cachewarmer.py"), "check", *arguments], env)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    sent.append(len(ci_install.recorded(folder, "sent.jsonl")))
                if sent[-1]:
                    ci_install.one_ping("this test", folder)
                self.assertEqual(len(ci_install.recorded(folder, "schedules.jsonl")), 0 if "--short" in arguments else times)
        self.assertEqual(prime.read_bytes(), REAL_PRIME)
        return sent

    def test_the_real_check_pings_the_session_that_is_still_for_39_minutes_and_not_one_for_20(self):
        self.assertEqual(self.checks(ci_install.STILL_FOR), [1])
        self.assertEqual(self.checks(20), [0])

    @unittest.skipUnless(sys.platform == "win32", "the minute check pings on Windows alone")
    def test_the_real_minute_check_pings_it_once_and_the_next_one_does_not(self):
        self.assertEqual(self.checks(ci_install.STILL_FOR_MINUTE_TASK, "--short", times=2), [1, 1])


class Before(unittest.TestCase):
    def test_the_wait_at_these_times(self):
        for at, seconds in (("10:00:00", 450), ("10:06:30", 60), ("10:07:30", 0), ("10:08:00", 0), ("10:08:30", 0),
                            ("10:08:31", 839), ("10:14:59", 451), ("23:59:00", 510)):
            with self.subTest(at=at):
                self.assertEqual(ci_before.seconds_to_wait(datetime.fromisoformat(f"2026-12-27 {at}")), seconds)

    def test_from_every_second_of_an_hour_it_ends_390_to_450_seconds_before_a_quarter_hour(self):
        for second in range(3600):
            now = datetime(2026, 12, 27, 10) + timedelta(seconds=second)
            wait = ci_before.seconds_to_wait(now)
            self.assertTrue(0 <= wait <= 840, (now, wait))
            self.assertTrue(390 <= 900 - (second + wait) % 900 <= 450, (now, wait))

    def test_it_says_whether_the_mac_runs_and_how_long_it_waits_and_sleeps_once(self):
        for at, seconds, quarter in (("10:00:00.700", 450, "10:15"), ("10:08:00", 0, "10:15"), ("10:08:31", 839, "10:30"),
                                     ("23:59:00", 510, "00:15")):
            with (self.subTest(at=at), mock.patch.object(ci_before, "datetime") as clock,
                  mock.patch.object(ci_before.time, "sleep") as sleep, redirect_stdout(io.StringIO()) as said):
                clock.now.return_value = datetime.fromisoformat(f"2026-12-27 {at}")
                with mock.patch.dict(os.environ, {"EVENT": "workflow_dispatch", "FAULT": "none"}):
                    os.environ.pop("GITHUB_OUTPUT", None)
                    ci_before.main()
                sleep.assert_called_once_with(seconds)
                self.assertEqual(said.getvalue(), "The Mac's walk runs, started by hand.\n"
                                                  f"Waiting {seconds} seconds, so that the walks that need it begin shortly before "
                                                  f"the quarter hour {quarter}.\n")

    def walk(self, begins, first, after, mac=False):
        """The real wait of step e between steps of `first` and `after` seconds, in a walk that begins so many seconds after the quarter
        hour it was meant to catch: how it failed, None when it is green, and the seconds after which the check came."""
        now = [9000 + begins]
        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        day = SimpleNamespace(now=lambda: datetime(2026, 12, 27) + timedelta(seconds=now[0]))
        failed = None
        with (mock.patch.multiple(ci_install, time=clock, datetime=day, WINDOWS=False, MAC=mac, last_own_check=lambda: now[0] // 900,
                                  show_logs=lambda: None, still_session=contextlib.nullcontext, one_ping=lambda *_: None,
                                  recorded=lambda *_: ["asked"]), redirect_stdout(io.StringIO()) as said):
            try:
                with ci_install.all_steps():
                    ci_install.timed("d", clock.sleep, first)
                    ci_install.timed("e", ci_install.own_checks)
                    ci_install.timed("f", clock.sleep, after)
                    ci_install.timed("g", clock.sleep, 0)
            except AssertionError as problem:
                failed = str(problem)
        return failed, [int(seconds) for seconds in re.findall(r"check 1 came after (\d+) seconds", said.getvalue())]

    def test_a_mac_whose_runner_came_308_seconds_late_or_at_once_is_green(self):
        for ended in (-450, -390):              # when the job `before` did
            self.assertEqual(self.walk(ended + 313, 45, 60, mac=True), (None, [-ended - 358]))
            self.assertEqual(self.walk(ended + 25, 45, 60, mac=True), (None, [-ended - 70]))

    def test_a_missed_quarter_hour_is_waited_out_on_linux_while_the_time_lasts(self):
        for begins in (-450, -390):
            self.assertEqual(self.walk(begins, 100, 60), (None, [-begins - 100]))
        self.assertEqual(self.walk(0, 60, 60), (None, [840]))           # where a Mac ends at once
        for begins, first in ((5, 100), (60, 100), (300, 100), (-100, 120)):        # green, and the late check shows it
            failed, (came,) = self.walk(begins, first, 60)
            self.assertIsNone(failed)
            self.assertGreater(came, ci_before.BEFORE)
        failed, came = self.walk(-390, 400, 60)
        self.assertTrue(failed.startswith("e. this step was cut"), failed)
        self.assertEqual(came, [])
        self.assertTrue(self.walk(-100, 120, 200)[0].startswith("g. this step was not begun"))

    def test_a_mac_waits_only_for_a_quarter_hour_that_comes_before_its_time_is_over(self):
        self.assertEqual(self.walk(-390, 350, 60, mac=True), (None, [40]))
        for begins, first, quarter, left in ((-390, 400, 890, 140), (0, 60, 840, 480), (10, 120, 770, 420), (300, 120, 480, 420),
                                             (360, 120, 420, 420)):
            failed, came = self.walk(begins, first, 60, mac=True)
            self.assertTrue(failed.startswith(f"e. the next quarter hour comes in {quarter} seconds, and the walk has only {left} left: "),
                            failed)
            self.assertEqual(came, [])
        for begins, ends in ((361, "g. this step was not begun"), (400, "g. this step was not begun"), (520, None), (700, None)):
            failed, (came,) = self.walk(begins, 120, 60, mac=True)              # its runner came so late that it reaches the next one
            self.assertEqual((failed and failed.partition(":")[0], came), (ends, 780 - begins))

    def test_the_texts_say_what_a_missed_quarter_hour_does_and_what_to_do_then(self):
        files = {file: " ".join(re.sub(r"(?m)^ *# ", "", file.read_text(encoding="utf-8")).replace("`", "").split())
                 for file in (WORKFLOW, ROOT / "ARCHITECTURE.md", ROOT / "tests/ci_before.py", ROOT / "tests/ci_install.py")}
        *advise, _ = files
        for file, text in files.items():
            with self.subTest(file=file.name):
                self.assertNotRegex(text, r"\b300 seconds|\bfive minutes|\b480\b|\b9 minutes|on a Mac after 9\b|\b23 minutes")
                self.assertNotRegex(text, r"In all these cases|BEFORE( in \S+)? is raised")
        for file in advise:
            text, late = files[file], "these" if file.name == "ci_before.py" else ci_before.BEFORE
            with self.subTest(file=file.name):
                self.assertIn("waits for the next one as long as its time lasts", text)
                self.assertIn(f"came after more than {late} seconds", text)
                self.assertIn("in step e or later", text)
                self.assertIn("at once in step e", text)
                self.assertRegex(text, "steps a to d( were slow)?[.] ")
                self.assertRegex(text, "When a Mac missed (it|the quarter hour), repeat the run with Re-run all jobs[.] Where walks miss it again "
                                       "and again, on a Mac or on Linux, raise (this|BEFORE in (tests/)?ci_before.py), but only together with "
                                       "MAC_WALK_WITHIN in (tests/)?ci_install.py and the limit of the job mac( in clean.yml)?, because a "
                                       "Mac whose runner comes at once waits that much longer[.] Mind the 150 counted minutes of a run")
        self.assertIn("the Mac's runner came 308 seconds after this job had ended, those of Linux after 23.", files[WORKFLOW])


class MacRuns(unittest.TestCase):
    """When ci_before.py lets the Mac's walk run, each time in a small git repository whose commits have the dates given."""
    HOUR = 60

    def setUp(self):
        temp = tempfile.TemporaryDirectory()             # not in this repository, which git would find from there
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "a b"
        self.root.mkdir()
        self.now = 1798300000
        self.git("init", "-q")
        self.commit(0, "README.md", *ci_before.MAC_FILES, "install.ps1", "uninstall.ps1", "tests/ci_install.py")

    def git(self, *arguments):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_COMMITTER_DATE=f"{self.now} +0000",
                   GIT_AUTHOR_DATE="1700000000 +0000")
        return subprocess.run(["git", "-c", "user.name=me", "-c", "user.email=me@example.com", *arguments], cwd=self.root,
                              env=env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, minutes, *names):
        """A commit so many minutes after the one before it that changes these files; its id."""
        self.now += minutes * 60
        for name in names:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            with (self.root / name).open("a", encoding="utf-8") as file:
                file.write("changed\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a change")
        return self.git("rev-parse", "HEAD")

    def runs(self, before, event="push"):
        return ci_before.mac_runs(event, before, self.root)[0]

    def test_a_push_runs_it_only_when_it_changed_something_that_a_mac_installs(self):
        for name in ("tests/ci_install.py", "install.ps1", "uninstall.ps1"):
            with self.subTest(name):
                before = self.git("rev-parse", "HEAD")
                self.commit(5 * self.HOUR, name)
                self.assertFalse(self.runs(before))
        for name in ci_before.MAC_FILES:
            with self.subTest(name):
                before = self.git("rev-parse", "HEAD")
                last = self.commit(5 * self.HOUR, name, "README.md")
                self.assertEqual(ci_before.mac_runs("push", before, self.root), (True, f"changed: {name}"))
                self.commit(5 * self.HOUR, "tests/ci_install.py")
                self.assertTrue(self.runs(before))            # not in the last commit of the push
                self.assertFalse(self.runs(last))

    def test_a_push_of_the_icon_and_its_window_alone_runs_it(self):
        before = self.git("rev-parse", "HEAD")
        last = self.commit(5 * self.HOUR, "tray.pyw")
        self.assertEqual(ci_before.mac_runs("push", before, self.root), (True, "changed: tray.pyw"))
        self.commit(5 * self.HOUR, "tests/ci_install.py")
        self.assertFalse(self.runs(last))

    def test_a_file_that_a_push_moved_away_or_deleted_has_changed(self):
        before = self.git("rev-parse", "HEAD")
        self.now += 5 * self.HOUR * 60
        self.git("mv", "install.sh", "other.sh")
        moved = self.commit(0, "tests/ci_install.py")
        self.assertTrue(self.runs(before))
        self.commit(5, "tests/ci_install.py")
        self.assertTrue(self.runs(moved))                     # by the chain alone

    def test_a_chain_of_pushes_that_ended_each_others_runs_counts_as_a_whole(self):
        self.commit(5 * self.HOUR, "install.sh")
        for _ in range(5):
            before = self.git("rev-parse", "HEAD")
            self.commit(10, "tests/ci_install.py")
        self.assertTrue(self.runs(before))

    def test_a_gap_of_30_minutes_ends_the_chain_and_other_commits_do_not_bridge_it(self):
        for between in (False, True):
            for gap, expected in ((29, True), (30, False)):
                with self.subTest(gap=gap, between=between):
                    before = self.commit(5 * self.HOUR, "install.sh")
                    if between:
                        before = self.commit(15, "README.md")
                        gap -= 15
                    self.commit(gap, "tests/ci_install.py")
                    self.assertIs(self.runs(before), expected)

    def test_by_hand_it_always_runs_and_by_nothing_else_but_a_push(self):
        before = self.git("rev-parse", "HEAD")
        self.commit(5 * self.HOUR, "README.md")
        self.assertTrue(self.runs("", event="workflow_dispatch"))
        self.assertTrue(self.runs(before, event="workflow_dispatch"))
        self.assertFalse(self.runs(before, event="schedule"))

    def test_it_runs_where_git_does_not_know_the_commit_before(self):
        self.commit(5 * self.HOUR, "tests/ci_install.py")
        for before in ("0" * 40, "1234567890" * 4, ""):
            with self.subTest(before):
                runs, why = ci_before.mac_runs("push", before, self.root)
                self.assertTrue(runs)
                self.assertTrue(why.startswith("git does not say what changed: fatal: "), why)
        with mock.patch.object(ci_before.subprocess, "run", side_effect=OSError("no git")):
            self.assertTrue(self.runs("0" * 40))

    def test_the_answer_is_written_once_before_the_wait_and_what_stood_there_is_kept(self):
        output = self.root.parent / "output"
        before = self.git("rev-parse", "HEAD")
        self.commit(5 * self.HOUR, "tests/ci_install.py")
        by_hand = "workflow_dispatch"
        for event, fault, answer in (("push", "", "mac=false\n"), (by_hand, "", "mac=true\n"), (by_hand, "none", "mac=true\n"),
                                     (by_hand, "install", "mac=false\n"), (by_hand, "remove", "mac=false\n")):
            output.write_text("other=1\n", encoding="utf-8")
            at_the_wait = []
            env = {"EVENT": event, "COMMIT_BEFORE": before, "GITHUB_OUTPUT": str(output), "FAULT": fault}
            with (self.subTest(event=event, fault=fault), mock.patch.dict(os.environ, env), mock.patch.object(ci_before, "ROOT", self.root),
                  mock.patch.object(ci_before.time, "sleep", lambda _: at_the_wait.append(output.read_text(encoding="utf-8"))),
                  redirect_stdout(io.StringIO()) as said):
                ci_before.main()
                self.assertEqual(f"does not run, started by hand with the fault `{fault}`" in said.getvalue(),
                                 fault in ci_install.FAULTS)
                self.assertEqual(at_the_wait, ["other=1\n" + answer])
                self.assertEqual(output.read_text(encoding="utf-8"), "other=1\n" + answer)

    def test_its_names_are_files_here_and_the_chain_has_exactly_the_paths_of_the_push(self):
        self.assertEqual(sorted(ci_before.MAC_FILES), sorted(["install.sh", "uninstall.sh", "install.py", "tray.pyw",
                                                              "requirements.txt", ".github/workflows/clean.yml"]))
        for name in ci_before.MAC_FILES:
            self.assertTrue((ROOT / name).is_file(), name)
        self.assertEqual(sorted(ci_before.CHAIN_PATHS), sorted(PUSHED))


class Workflow(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.lines = [line for line in (re.sub(r"(^|\s)#.*", "", line).rstrip() for line in self.text.splitlines()) if line]

    def under(self, key):
        """The lines under a key at the left edge."""
        after = self.lines[self.lines.index(f"{key}:") + 1:]
        return after[:next((at for at, line in enumerate(after) if line[0] != " "), len(after))]

    def test_it_runs_by_hand_and_on_a_push_to_main_that_changed_one_of_these_files(self):
        by_hand = ["    inputs:", "      fault:",
                   "        description: A wrong file name in the install or the removal scripts, which must turn the run red",
                   "        type: choice", "        options: [none, install, remove]", "        default: none"]
        self.assertEqual(self.under("on"), ["  workflow_dispatch:", *by_hand, "  push:", "    branches: [main]", "    paths:",
                                            *(f"      - {name}" for name in PUSHED)])
        for name in PUSHED:
            self.assertTrue(list(ROOT.glob(name)), name)

    def test_it_may_only_read_and_holds_no_secret(self):
        self.assertEqual(self.under("permissions"), ["  contents: read"])
        self.assertEqual(self.text.count("permissions:"), 1)
        self.assertNotIn("secrets", self.text)
        self.assertEqual(self.text.count("persist-credentials: false"), self.text.count("uses: actions/checkout@"))

    def test_a_new_push_ends_the_run_before_it(self):
        group, cancel = self.under("concurrency")
        self.assertEqual(cancel, "  cancel-in-progress: true")

        def of(repository, event, fault=None):
            return re.sub(r"\$\{\{ (.*?) \}\}", lambda asked: self.answer(asked[1], repository, event, fault), group)
        by_hand, real = "workflow_dispatch", "  group: clean--refs/heads/main"
        faults = ["  group: clean-install-refs/heads/main", "  group: clean-remove-refs/heads/main"]
        for repository, push in (("alts-agency/cachewarmer", real), ("someone/cachewarmer", f"{real}-skipped")):
            with self.subTest(repository):
                self.assertEqual(of(repository, "push"), push)      # elsewhere it has no job to run, and ends none started by hand
                self.assertEqual([of(repository, by_hand, fault) for fault in ("", "none", "install", "remove")], [real, real, *faults])

    @staticmethod
    def answer(asked, repository, event, fault=None):
        """What GitHub makes of an expression on main. `and` and `or` of Python give one of their two sides, as && and || do there."""
        return eval(asked.replace("&&", "and").replace("||", "or"), {
            "github": SimpleNamespace(repository=repository, event_name=event, ref="refs/heads/main"),
            "inputs": SimpleNamespace(fault=fault)})

    def test_a_push_tries_the_install_in_the_programs_own_repository_alone_and_by_hand_it_starts_in_any(self):
        jobs = re.split(r"(?m)^  (?=\S)", "\n".join(self.under("jobs")))[1:]
        for job in jobs[:2]:                                        # `before`, without which the last three are skipped, and `windows`
            asked, = re.findall(r"(?m)^    if: (.*)$", job)
            for repository, event, runs in (("alts-agency/cachewarmer", "push", True), ("someone/cachewarmer", "push", False),
                                            ("alts-agency/cachewarmer", "workflow_dispatch", True),
                                            ("someone/cachewarmer", "workflow_dispatch", True)):
                with self.subTest(job=job.partition(":")[0], repository=repository, event=event):
                    self.assertIs(self.answer(asked, repository, event), runs)

    def test_the_texts_say_where_a_push_runs_what_starts_none_and_name_no_other_repository(self):
        for file in (WORKFLOW, ROOT / "ARCHITECTURE.md"):
            text = " ".join(re.sub(r"(?m)^ *# ", "", file.read_text(encoding="utf-8")).replace("`", "").split())
            with self.subTest(file=file.name):
                self.assertIn("push tries the install only in alts-agency/cachewarmer, the program's own repository", text)
                self.assertRegex(text, r"other files alone \(cachewarmer\.py, start\.py, compact_check\.py, assets\) starts no run "
                                       r"and is tried by hand\.")
                self.assertRegex(text, r"has a group of its own(:| and) (it )?ends no run started by hand\.")
                self.assertEqual(set(re.findall(r"[\w.-]+/cachewarmer\b(?![./])", text)), {"alts-agency/cachewarmer"})

    def test_the_fault_reaches_the_scripts_as_a_variable_alone(self):
        self.assertEqual(self.under("env"), ["  FAULT: ${{ inputs.fault }}"])
        self.assertEqual([line for line in self.lines if "inputs." in line],
                         [self.under("concurrency")[0], "  FAULT: ${{ inputs.fault }}"])
        self.assertEqual("\n".join(self.lines).count("FAULT"), 1)

    def test_every_action_is_pinned_and_every_job_has_its_limit(self):
        uses = re.findall(r"\buses:\s*(\S+)", "\n".join(self.lines))
        self.assertTrue(uses)
        for action in uses:
            self.assertRegex(action, r"^[\w./-]+@[0-9a-f]{40}$")
        jobs = re.split(r"(?m)^  (?=\S)", "\n".join(self.under("jobs")))[1:]
        self.assertEqual([job.partition(":")[0] for job in jobs], ["before", "windows", "linux", "linux-crontab", "mac"])
        self.assertEqual(re.findall(r"runs-on: (.*)", "\n".join(jobs)),
                         ["ubuntu-latest", "windows-latest", "ubuntu-latest", "ubuntu-latest", "macos-latest"])
        self.assertEqual([re.findall(r"(?m)^    timeout-minutes: (.*)$", job) for job in jobs],
                         [["20"], ["20"], ["20"], ["20"], ["10"]])
        self.assertEqual(ci_install.MAC_WALK_WITHIN, 540)            # below the 600 of its job

    def test_the_walks_of_linux_and_the_mac_need_the_job_that_waits_and_windows_does_not(self):
        jobs = re.split(r"(?m)^  (?=\S)", "\n".join(self.under("jobs")))[1:]
        self.assertEqual({job.partition(":")[0]: re.findall(r"(?m)^    needs: (.*)$", job) for job in jobs},
                         {"before": [], "windows": [], "linux": ["before"], "linux-crontab": ["before"],
                          "mac": ["before"]})
        self.assertRegex(jobs[0], r"uses: actions/checkout@[0-9a-f]{40}\n        with:\n          persist-credentials: false\n"
                                  r"          fetch-depth: 0\n      - id: before\n        run: python3 tests/ci_before\.py\n"
                                  r"        env:\n          EVENT: \$\{\{ github\.event_name \}\}\n"
                                  r"          COMMIT_BEFORE: \$\{\{ github\.event\.before \}\}\n?$")
        self.assertIn("    outputs:\n      mac: ${{ steps.before.outputs.mac }}\n    steps:\n", jobs[0])

    def test_the_pictures_are_kept_for_14_days_also_after_a_failed_walk(self):
        text, uses = "\n".join(self.lines), set()
        for job, following, walk in (("windows", "\n  linux:", "        shell: cmd\n"), ("linux", "\n  linux-crontab:", "ci_install.py\n"),
                                     ("mac", None, "ci_install.py\n")):
            with self.subTest(job=job):
                _, _, step = text[text.index(f"\n  {job}:"):following and text.index(following)].partition(walk)
                self.assertRegex(step.splitlines()[0], r"^      - uses: actions/upload-artifact@[0-9a-f]{40}$")
                uses.add(step.splitlines()[0])
                self.assertEqual(step.splitlines()[1:], [
                    "        if: always()", "        with:", f"          name: pictures-{job}",
                    "          path: ${{ runner.temp }}/pictures", "          retention-days: 14"])
        self.assertEqual(len(uses), 1)

    def test_the_walk_is_started_from_cmd_and_without_the_test_variables(self):
        self.assertIn("      - run: python tests/ci_install.py\n        shell: cmd", "\n".join(self.lines))
        for name in ("CACHEWARMER_DIR", "CACHEWARMER_NO_START"):
            self.assertNotIn(name, self.text)

    def test_on_linux_the_user_session_is_there_before_the_walk_which_has_a_screen(self):
        text = "\n".join(self.lines)
        linux = text[text.index("  linux:"):text.index("  linux-crontab:")]
        steps = ['sudo loginctl enable-linger "$USER"', "XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}",
                 '- run: xvfb-run -a -s "-screen 0 1280x1024x24" python3 tests/ci_install.py']
        places = [linux.index(step) for step in steps]
        self.assertEqual(places, sorted(places))

    def test_the_walk_by_the_crontab_has_neither_a_user_session_nor_a_screen(self):
        text = "\n".join(self.lines)
        job = text[text.index("  linux-crontab:"):text.index("\n  mac:")]
        self.assertTrue(job.endswith("      - run: python3 tests/ci_install.py crontab"))
        for word in ("enable-linger", "XDG_RUNTIME_DIR", "xvfb-run"):
            self.assertNotIn(word, job)

    def test_the_mac_goes_by_the_answer_of_before_alone_and_those_of_linux_have_no_condition_of_their_own(self):
        jobs = re.split(r"(?m)^  (?=\S)", "\n".join(self.under("jobs")))[1:]
        own = "github.event_name == 'workflow_dispatch' || github.repository == 'alts-agency/cachewarmer'"
        self.assertEqual([re.findall(r"(?m)^    if: (.*)$", job) for job in jobs],
                         [[own], [own], [], [], ["needs.before.outputs.mac == 'true'"]])       # none has always()
        self.assertRegex(jobs[-1], r"    steps:\n      - uses: actions/checkout@[0-9a-f]{40}\n        with:\n"
                                   r"          persist-credentials: false\n      - run: python3 tests/ci_install\.py\n"
                                   r"      - uses: actions/upload-artifact@")


if __name__ == "__main__":
    unittest.main()
