import base64
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib import machinery, util
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import install  # noqa: E402


class Install(unittest.TestCase):
    """PowerShell and Explorer are faked: no test touches Task Scheduler or the Startup folder."""

    def setUp(self):
        for redirect in (redirect_stdout, redirect_stderr):
            quiet = redirect(io.StringIO())
            quiet.__enter__()
            self.addCleanup(quiet.__exit__, None, None, None)
        (ROOT / "tmp").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "home"
        self.scripts, self.started, self.doctored = [], [], []
        windows = mock.patch("sys.platform", "win32")
        windows.start()
        self.addCleanup(windows.stop)
        for target, name, value in ((install, "HOME", self.home),
                                    (install, "powershell", lambda s: self.scripts.append(s) or 0),
                                    (install, "start", self.started.append),
                                    (install, "doctor", lambda: self.doctored.append(True) or 1),
                                    (install, "missing_packages", lambda: []),
                                    (install, "missing_tk", lambda: False)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_file_is_copied_beside_its_place_and_put_there_whole(self):
        written = []
        real = shutil.copyfile

        def spy(source, target):
            written.append(Path(target).name)
            return real(source, target)
        with mock.patch.object(install.shutil, "copyfile", spy):
            self.assertEqual(install.main(["--tray"]), 0)
        self.assertTrue(written and all(name.endswith(".new") for name in written), written)
        self.assertEqual((self.home / "cachewarmer.py").read_bytes(), (ROOT / "cachewarmer.py").read_bytes())
        self.assertEqual(sorted(path.name for path in self.home.rglob("*.new")), [])

    def test_a_swap_refused_is_tried_again_and_a_swap_that_stays_refused_leaves_no_new_file(self):
        source, target = self.home.parent / "from.py", self.home.parent / "to.py"
        source.write_text("new", encoding="utf-8")
        target.write_text("old", encoding="utf-8")
        real, refused = install.os.replace, []

        def twice(a, b):
            refused.append(a)
            if len(refused) <= 2:
                raise PermissionError(5, "held")
            return real(a, b)
        with mock.patch.object(install.os, "replace", twice), mock.patch("time.sleep") as slept:
            install.put(source, target)
        self.assertEqual((target.read_text(encoding="utf-8"), len(refused), slept.call_count), ("new", 3, 2))
        target.write_text("old", encoding="utf-8")
        with mock.patch.object(install.os, "replace", side_effect=PermissionError(5, "held")) as always, \
                mock.patch("time.sleep"), self.assertRaises(PermissionError):
            install.put(source, target)
        self.assertEqual((always.call_count, target.read_text(encoding="utf-8")), (5, "old"))
        self.assertEqual(sorted(path.name for path in self.home.parent.glob("*.new")), [])

    def test_install_copies_the_program_and_registers_the_quarter_hour_task(self):
        self.assertEqual(install.main([]), 0)
        self.assertEqual((self.home / "cachewarmer.py").read_bytes(), (ROOT / "cachewarmer.py").read_bytes())
        script, = self.scripts
        for part in ("Register-ScheduledTask -TaskName 'CacheWarmer'", "pythonw.exe", "cachewarmer.py\" check",
                     "'prime-agent daemon'", "-LogonType Interactive -RunLevel Limited",
                     "-RepetitionInterval (New-TimeSpan -Minutes 15)", "-AllowStartIfOnBatteries",
                     "-DontStopIfGoingOnBatteries", "-MultipleInstances IgnoreNew", "-ExecutionTimeLimit"):
            self.assertIn(part, script)
        self.assertNotIn("RepetitionDuration", script)
        self.assertEqual(self.started, [])

    def test_the_tray_gets_a_login_shortcut_and_is_started_through_explorer(self):
        self.assertEqual(install.main(["--tray"]), 0)
        self.assertEqual(len(self.scripts), 2)
        self.assertIn("CacheWarmer.lnk", self.scripts[1])
        self.assertIn("tray.pyw", self.scripts[1])
        self.assertEqual(self.started, [install.shortcut()])

    def test_the_tray_runs_from_the_same_place_as_the_check(self):
        install.main(["--tray"])
        assets = [f"assets/{path.name}" for path in (ROOT / "assets").iterdir()]
        self.assertIn("assets/LICENSE-phosphor.txt", assets)
        for name in ("cachewarmer.py", "tray.pyw", *assets):
            self.assertEqual((self.home / name).read_bytes(), (ROOT / name).read_bytes(), name)
        link = self.scripts[1]
        self.assertIn(f"$s.IconLocation = {install.quoted(str(self.home / 'assets/cachewarmer.ico') + ',0')}", link)
        self.assertIn(str(self.home / "tray.pyw"), link)
        self.assertIn(f"$s.WorkingDirectory = {install.quoted(self.home)}", link)
        self.assertNotIn(str(ROOT / "tray.pyw"), link)

    def test_nothing_but_the_program_is_copied(self):
        program = ["cachewarmer.py", "compact_check.py", "start.py"]
        assets = [f"assets/{path.name}" for path in (ROOT / "assets").iterdir()]
        for args, files in (([], program), (["--tray"], [*program, "tray.pyw", *assets])):
            self.assertEqual(install.main(args), 0)
            self.assertEqual(sorted(path.relative_to(self.home).as_posix() for path in self.home.rglob("*")
                                    if path.is_file()), sorted(files), args)

    def test_the_launcher_is_copied_too(self):
        self.assertEqual(install.main([]), 0)
        self.assertEqual((self.home / "start.py").read_bytes(), (ROOT / "start.py").read_bytes())

    def test_the_check_for_lost_facts_is_copied_too_where_it_is_there(self):
        self.assertEqual(install.main([]), 0)
        self.assertEqual((self.home / "compact_check.py").read_bytes(), (ROOT / "compact_check.py").read_bytes())

    def test_a_machine_without_the_tray_needs_only_the_two_files(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as setup:
            for name in ("cachewarmer.py", "install.py"):
                (Path(setup) / name).write_bytes((ROOT / name).read_bytes())
            with mock.patch.object(install, "HERE", Path(setup)):
                self.assertEqual(install.main([]), 0)
        self.assertFalse((self.home / "tray.pyw").exists())
        self.assertFalse((self.home / "compact_check.py").exists())
        self.assertFalse((self.home / "assets").exists())

    @unittest.skipIf(util.find_spec("PIL") is None, "Pillow is not installed")
    def test_the_installed_tray_draws_from_the_installed_icons(self):
        install.main(["--tray"])
        loader = machinery.SourceFileLoader("installed_tray", str(self.home / "tray.pyw"))
        installed = util.module_from_spec(util.spec_from_loader("installed_tray", loader))
        loader.exec_module(installed)
        self.assertEqual(installed.ASSETS, (self.home / "assets").resolve())
        self.assertEqual(installed.coffee(32).size, (32, 32))

    def test_a_second_install_replaces_the_icon(self):
        install.main(["--tray"])
        (self.home / "assets/coffee-16.png").write_bytes(b"old")   # left by the last install
        self.assertEqual(install.main(["--tray"]), 0)
        name = "assets/coffee-16.png"
        self.assertEqual((self.home / name).read_bytes(), (ROOT / name).read_bytes())

    def test_the_install_ends_with_the_doctor_and_still_succeeds(self):
        self.assertEqual(install.main(["--tray"]), 0)                # a first install has had no check yet
        self.assertEqual(self.doctored, [True])
        with mock.patch.object(install, "powershell", lambda s: 1):
            install.main([])
        install.main(["--uninstall"])
        self.assertEqual(self.doctored, [True])

    def test_curly_quotes_end_no_string_either(self):
        for code in (0x2018, 0x2019, 0x201A, 0x201B):
            self.assertEqual(install.quoted("O" + chr(code) + "B"), "'O" + chr(code) * 2 + "B'")

    def test_missing_tray_packages_stop_the_install_before_anything_changes(self):
        with mock.patch.object(install, "missing_packages", lambda: ["pystray"]):
            self.assertEqual(install.main(["--tray"]), 1)
        self.assertEqual(self.scripts, [])
        self.assertFalse(self.home.exists())

    def test_a_task_that_cannot_be_registered_is_reported(self):
        with mock.patch.object(install, "powershell", lambda s: 1):
            self.assertEqual(install.main(["--tray"]), 1)
        self.assertEqual(self.started, [])

    def test_uninstall_removes_the_task_and_the_shortcut_and_keeps_the_choices(self):
        self.home.mkdir()
        (self.home / "state.json").write_text("{}")
        self.assertEqual(install.main(["--uninstall"]), 0)
        script, = self.scripts
        self.assertIn("Unregister-ScheduledTask -TaskName 'CacheWarmer' -Confirm:$false", script)
        self.assertIn("CacheWarmer.lnk", script)
        self.assertTrue((self.home / "state.json").exists())

    def test_quotes_in_a_path_cannot_end_the_string(self):
        self.assertEqual(install.quoted("C:/it's"), "'C:/it''s'")


    def test_without_prove_the_same_scripts_run_in_the_same_order_and_the_doctor_is_asked_once(self):
        with mock.patch.object(install, "run_powershell", side_effect=AssertionError("no look for the tray")):
            self.assertEqual(install.main(["--tray"]), 0)
        self.assertEqual(len(self.scripts), 2)
        self.assertIn("Register-ScheduledTask -TaskName 'CacheWarmer5m'", self.scripts[0])
        self.assertIn("CreateShortcut", self.scripts[1])
        self.assertNotIn("Start-ScheduledTask", "".join(self.scripts))
        self.assertEqual((len(self.started), self.doctored), (1, [True]))

    def test_without_prove_a_file_that_stays_held_raises_as_ever(self):
        with mock.patch.object(install, "put", side_effect=PermissionError(13, "held")), self.assertRaises(PermissionError):
            install.main(["--tray"])

    def test_one_test_variable_without_the_other_changes_nothing(self):
        for alone in ({"CACHEWARMER_DIR": str(self.home)}, {"CACHEWARMER_NO_START": "1"},
                      {"CACHEWARMER_DIR": str(self.home), "CACHEWARMER_NO_START": "yes"}):
            for args in (["--tray"], ["--tray", "--prove"], ["--uninstall"]):
                with self.subTest(alone=alone, args=args), mock.patch.dict(os.environ, alone), \
                        redirect_stderr(io.StringIO()) as said:
                    self.assertEqual(install.main(args), 2)
                    self.assertEqual(len(said.getvalue().splitlines()), 1)
                    self.assertIn("go together", said.getvalue())
        self.assertEqual((self.scripts, self.started, self.doctored), ([], [], []))
        self.assertFalse(self.home.exists())


class Clock:
    """In place of `time` in install.py: a sleep takes no time, and `at` says what happens at which second."""

    def __init__(self):
        self.began = self.now = time.time()
        self.at = {}

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.now += seconds
        for second in [second for second in self.at if self.began + second <= self.now]:
            self.at.pop(second)()

    def passed(self):
        return round(self.now - self.began)


class Prove(Install):
    """`--tray --prove`; the tests of `Install` are not run again."""
    GOOD = "ok   prime-agent: found, 0 running sessions\nok   last check: 0 min ago"

    def setUp(self):
        super().setUp()
        self.clock, self.found, self.looks = Clock(), self.GOOD, 0
        self.tray = True
        for name, value in (("time", self.clock), ("doctor", self.examine), ("tray_runs", self.look)):
            patch = mock.patch.object(install, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def examine(self):
        self.doctored.append(self.clock.passed())
        print(self.found)
        return int("FAIL" in self.found)

    def look(self):
        self.looks += 1
        return self.tray

    def stamp(self, name, ago=0):
        self.home.mkdir(exist_ok=True)
        (self.home / name).touch()
        os.utime(self.home / name, (self.clock.now - ago,) * 2)

    def checks_at(self, second, *names):
        self.clock.at[second] = lambda: [self.stamp(name) for name in names]

    def prove(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = install.main(["--tray", "--prove", *args])
        self.said, self.failed = out.getvalue(), err.getvalue()
        for trace in ("Traceback", "CLIXML", "At line:"):
            self.assertNotIn(trace, self.said + self.failed)
        return code, (self.said + self.failed).splitlines()[-1]

    def test_both_checks_are_started_once_and_what_works_is_said_last(self):
        self.checks_at(7, "last_check", "last_minute_check")
        self.assertEqual(self.prove(), (0, "CacheWarmer is running. Its icon is in the tray, next to the clock."))
        made, link, begun = self.scripts
        self.assertIn("Register-ScheduledTask", made)
        self.assertIn("CreateShortcut", link)
        self.assertEqual([begun.count(f"Start-ScheduledTask -TaskName '{task}'") for task in ("CacheWarmer", "CacheWarmer5m")],
                         [1, 1])
        self.assertEqual((self.doctored, self.started), ([7], [install.shortcut()]))
        self.assertLess(self.said.index("Waiting"), self.said.index("ok   prime-agent"))

    def test_a_tray_that_is_not_there_is_looked_for_30_seconds(self):
        self.checks_at(5, "last_check", "last_minute_check")
        self.tray = False
        self.assertEqual(self.prove(), (3, "Not everything works yet: the tray icon did not start. "
                                           f"See {self.home / 'cachewarmer.log'}."))
        self.assertEqual(self.clock.passed(), 35)

    def test_a_tray_that_comes_late_is_seen(self):
        self.checks_at(5, "last_check", "last_minute_check")
        self.tray = False
        self.clock.at[20] = lambda: setattr(self, "tray", True)
        self.assertEqual(self.prove()[0], 0)

    def test_the_stamps_of_the_copy_before_prove_nothing(self):
        for renewed, named in (((), "CacheWarmer and CacheWarmer5m"), (("last_check",), "CacheWarmer5m"),
                               (("last_minute_check",), "CacheWarmer")):
            with self.subTest(renewed=renewed):
                self.clock.began = self.clock.now
                for name in ("last_check", "last_minute_check"):
                    self.stamp(name, ago=120)
                self.checks_at(3, *renewed)
                self.assertEqual(self.prove(), (3, f"Not everything works yet: {named} got no check through in 90 seconds. "
                                                   f"See {self.home / 'cachewarmer.log'}."))
                self.assertEqual(self.clock.passed(), 90)

    def test_a_fail_of_the_doctor_comes_first_and_prime_is_to_be_opened_only_where_its_list_cannot_be_read(self):
        for found, more in (("FAIL prime-agent: its session list cannot be read (RuntimeError: prime-agent sessions failed "
                             "(exit 2))\nok   1-hour cache: on", " Open Prime once, then run this line again."),
                            ("FAIL prime-agent: not found. Install it, or run `setx`\nok   1-hour cache: on", ""),
                            ("FAIL prime-agent: none of the 4 rows of its session list can be read\nok   1-hour cache: on", ""),
                            ("ok   prime-agent: found, 0 running sessions\nFAIL 1-hour cache: off", "")):
            with self.subTest(found=found):
                self.found = found
                self.assertEqual(self.prove(), (3, "Not everything works yet: see the lines with FAIL above." + more))
                self.assertIn(found, self.said)

    def test_a_prime_that_is_closed_is_no_failure(self):
        self.checks_at(3, "last_check", "last_minute_check")
        self.found = "ok   prime-agent: found, not open now: its sessions are kept warm once it is\nok   last check: 0 min ago"
        self.assertEqual(self.prove(), (0, "CacheWarmer is running. Its icon is in the tray, next to the clock."))

    def test_a_task_not_started_and_a_doctor_without_an_answer(self):
        def held(script):
            if "Start-ScheduledTask" in script:
                raise subprocess.TimeoutExpired("powershell", 120)
            return 0
        for powershell in (held, lambda script: int("Start-ScheduledTask" in script)):
            with mock.patch.object(install, "powershell", powershell):
                code, last = self.prove()
            self.assertEqual(code, 3)
            self.assertRegex(last, "^Not everything works yet: Windows did not start CacheWarmer and CacheWarmer5m")
        for broken in (mock.Mock(side_effect=subprocess.TimeoutExpired("doctor", 120)), mock.Mock(side_effect=OSError("x")),
                       lambda: print("Traceback (most recent call last):") or 1):
            with mock.patch.object(install, "doctor", broken):
                code, last = self.prove()
            self.assertEqual(code, 3)
            self.assertRegex(last, "^Not everything works yet: ")

    def stopped(self, *parts):
        code, last = self.prove()
        self.assertEqual(code, 4)
        self.assertEqual(self.failed.splitlines(), [last])
        self.assertRegex(last, "^Install stopped: ")
        for part in parts:
            self.assertIn(part, last)
        self.assertEqual(self.doctored, [])

    @unittest.skipUnless(os.name == "nt", "only Windows holds an open file")
    def test_a_file_held_open_stops_the_install(self):
        self.home.mkdir()
        (self.home / "cachewarmer.py").write_text("old")
        with (self.home / "cachewarmer.py").open():
            self.stopped(str(self.home / "cachewarmer.py"), "Close the program")
        self.assertEqual((self.scripts, sorted(path.name for path in self.home.iterdir())), ([], ["cachewarmer.py"]))

    def test_whatever_else_stops_it_is_one_line_too(self):
        def silent(script):
            raise subprocess.TimeoutExpired(["powershell", "At line:1"], 120)
        for name, value, part in (("powershell", silent, "no answer in 120 seconds"),
                                  ("powershell", lambda script: 1, "the scheduled tasks"),
                                  ("powershell", lambda script: int("CreateShortcut" in script), "the start at login"),
                                  ("missing_packages", lambda: ["pystray"], "pystray"),
                                  ("missing_tk", lambda: True, "tkinter"),
                                  ("HERE", self.home.parent / "empty", "Get CacheWarmer's files again"),
                                  ("start", mock.Mock(side_effect=ValueError("two\nlines")), "ValueError: two lines"),
                                  ("start", mock.Mock(side_effect=KeyboardInterrupt), "interrupted")):
            with self.subTest(part=part), mock.patch.object(install, name, value):
                self.stopped(part)

    def test_a_folder_that_cannot_be_made_stops_it(self):
        self.home.write_text("a file")
        self.stopped(str(self.home), "cannot be written")

    @unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell only")
    def test_the_error_text_of_a_real_script_is_not_shown(self):
        def real(script):
            done = install.run_powershell("$ErrorActionPreference = 'Stop'; Get-Item 'C:/no such file'")
            self.assertIn("CLIXML", done.stderr)
            print(done.stderr, file=sys.stderr)
            return done.returncode
        with mock.patch.object(install, "powershell", real):
            self.stopped("the scheduled tasks")

    def test_it_is_refused_where_it_does_not_belong(self):
        for platform, args in (("win32", ["--prove"]), ("win32", ["--tray", "--prove", "--uninstall"]),
                               ("win32", ["--prove", "--uninstall"]), ("darwin", ["--prove", "--uninstall"]),
                               ("linux", ["--tray", "--prove", "--uninstall"])):
            with self.subTest(platform=platform, args=args), mock.patch("sys.platform", platform), \
                    self.assertRaises(SystemExit) as end:
                install.main(args)
            self.assertEqual(end.exception.code, 2)
        self.assertEqual(self.scripts, [])
        self.assertFalse(self.home.exists())


for name in [name for name in dir(Install) if name.startswith("test_")]:
    setattr(Prove, name, None)                   # they run once, in `Install`


class TestFolder(unittest.TestCase):
    """The two variables are read when install.py starts: each run is its own process, in which nothing of the system
    can be called."""
    RUN = ("import sys, install\n"
           "def never(*_): raise AssertionError('the system was asked')\n"
           "install.run_powershell = install.powershell = install.start = install.doctor = never\n"
           "install.missing_packages, install.missing_tk = list, bool\n"
           "sys.exit(install.main(sys.argv[1:]))")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "Ann O'Neil"

    def run_install(self, *args):
        env = {**os.environ, "CACHEWARMER_DIR": str(self.folder), "CACHEWARMER_NO_START": "1"}
        done = subprocess.run([sys.executable, "-c", self.RUN, *args], cwd=ROOT, env=env, capture_output=True, text=True,
                              timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout.splitlines()

    def test_only_the_files_are_written_and_what_was_left_out_is_said(self):
        most = ["Left out: the scheduled tasks", "Left out: the start at login", "Left out: the tray"]
        self.assertEqual(self.run_install("--tray"), [*most, "Left out: doctor"])
        for name in ("cachewarmer.py", "tray.pyw", "start.py", "compact_check.py", "assets/cachewarmer.ico"):
            self.assertEqual((self.folder / name).read_bytes(), (ROOT / name).read_bytes(), name)
        self.assertEqual(self.run_install("--tray", "--prove"), [*most, "Left out: the first check", "Left out: doctor"])

    def test_off_windows_prove_needs_no_tray_and_still_brings_its_files(self):
        for platform in ("darwin", "linux"):
            shutil.rmtree(self.folder, ignore_errors=True)
            with mock.patch.object(TestFolder, "RUN", self.RUN.replace("sys.exit", f"sys.platform = '{platform}'; sys.exit")):
                self.assertEqual(self.run_install("--prove"), ["Left out: the scheduled tasks", "Left out: the first check",
                                                               "Left out: doctor"])
            for name in ("cachewarmer.py", "tray.pyw", "assets/cachewarmer.ico"):
                self.assertEqual((self.folder / name).read_bytes(), (ROOT / name).read_bytes(), name)

    def test_the_uninstall_leaves_its_removals_out(self):
        self.assertEqual(self.run_install("--uninstall"),
                         ["Left out: removing the scheduled tasks", "Left out: removing the start at login"])
        self.assertFalse(self.folder.exists())


@unittest.skipUnless(os.name == "nt", "Windows only")
class TrayLook(unittest.TestCase):
    def test_only_a_tray_of_this_folder_is_found_and_only_while_it_runs(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp:
            here, other = Path(temp) / "Ann O'Neil", Path(temp) / "Ben"
            for folder in (here, other):
                folder.mkdir()
                (folder / "tray.pyw").write_text("import sys; sys.stdin.read()")      # until its test ends it

            def runs(folder):
                with mock.patch.object(install, "HOME", folder):
                    return install.tray_runs()
            with subprocess.Popen([sys.executable, str(here / "tray.pyw")], stdin=subprocess.PIPE):
                self.assertTrue(runs(here))
                self.assertFalse(runs(other))
            self.assertFalse(runs(here))


class DoctorCopy(unittest.TestCase):
    def test_it_is_the_installed_copy_that_is_asked_and_its_words_are_printed(self):
        done = subprocess.CompletedProcess([], 1, "FAIL 1-hour cache\n", "")
        with mock.patch("subprocess.run", return_value=done) as run, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(install.doctor(), 1)
        self.assertEqual(run.call_args.args[0], [sys.executable, str(install.HOME / "cachewarmer.py"), "doctor"])
        self.assertIn("FAIL 1-hour cache", out.getvalue())


@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell only")
class Scripts(unittest.TestCase):
    def parses(self, script):
        """PowerShell reads the script and runs none of it."""
        data = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        check = f"[void][scriptblock]::Create([Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{data}')))"
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                               "$ErrorActionPreference = 'Stop'; " + check], capture_output=True, timeout=60)
        return done.returncode == 0

    def test_every_script_the_install_runs_is_good_powershell(self):
        self.assertFalse(self.parses("'open"))                     # the check itself can fail
        with mock.patch.object(install, "HOME", Path("C:/Users/O" + chr(0x2019) + "Brien's/.cachewarmer")):
            for script in (install.task_script(), install.shortcut_script(), install.uninstall_script(),
                           install.start_script(), install.tray_script()):
                self.assertTrue(self.parses(script), script)

    def test_both_tasks_run_at_normal_priority(self):
        """Without one Windows gives a task 7: below normal for the processor, low for the disk."""
        made = [line for line in install.task_script().splitlines() if "New-ScheduledTaskSettingsSet" in line]
        self.assertEqual([line.split(" = ")[0] for line in made], ["$settings", "$brief"])
        for line in made:
            self.assertIn(" -Priority 5 ", line)


if __name__ == "__main__":
    unittest.main()
