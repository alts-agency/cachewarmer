"""macOS and Linux, faked on any machine: sys.platform, the user's home and every system command. A command
nothing here expects fails the test, so none can reach this machine's scheduler or home folder."""
import io
import os
import plistlib
import stat
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import install   # noqa: E402
import tray      # noqa: E402
from test_install import Clock  # noqa: E402

LABEL, TRAY_LABEL = "com.cachewarmer.check", "com.cachewarmer.tray"


class System:
    """The system's commands. `answers` maps the start of a command line to (exit code, output) or an error."""

    def __init__(self):
        self.ran, self.answers = [], {}

    def __call__(self, args, **_):
        line = " ".join(args)
        self.ran.append(line)
        for start, answer in self.answers.items():
            if line.startswith(start):
                if isinstance(answer, Exception):
                    raise answer
                return CompletedProcess(args, answer[0], answer[1], "")
        raise AssertionError(f"unexpected command: {line}")


class Faked(unittest.TestCase):
    platform = "linux"

    def setUp(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.user = Path(temp.name) / "user"
        self.home = self.user / ".cachewarmer"
        self.system, self.started, self.out = System(), [], io.StringIO()
        environment = mock.patch.dict(os.environ, {"PATH": "/usr/bin:/opt/my bin", "PI_CACHE_RETENTION": "long"})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("XDG_CONFIG_HOME", "CACHEWARMER_PRIME", "TMPDIR", "DISPLAY", "WAYLAND_DISPLAY",
                     "PRIME_AGENT_CODING_AGENT_DIR", "PRIME_AGENT_DAEMON_SOCKET"):
            os.environ.pop(name, None)
        for patch in (mock.patch("sys.platform", self.platform),
                      mock.patch("subprocess.run", self.system),
                      mock.patch("subprocess.Popen", lambda args, **k: self.started.append((args, k))),
                      mock.patch("time.sleep", lambda seconds: None),
                      mock.patch.object(Path, "home", lambda: self.user),
                      mock.patch.object(cachewarmer, "uid", lambda: 501),
                      mock.patch.object(install, "HOME", self.home),
                      mock.patch.object(install, "doctor", lambda: 1),
                      mock.patch.object(install, "missing_packages", lambda: []),
                      mock.patch.object(install, "missing_tk", lambda: False),
                      redirect_stdout(self.out), redirect_stderr(self.out)):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)


class MacInstall(Faked):
    platform = "darwin"

    def setUp(self):
        super().setUp()
        self.agents = self.user / "Library/LaunchAgents"
        self.system.answers = {"launchctl print": (113, "Could not find service"), "launchctl enable": (0, ""),
                               "launchctl bootstrap": (0, ""), "launchctl bootout": (0, "")}

    def plist(self, label):
        return plistlib.loads((self.agents / f"{label}.plist").read_bytes())

    def test_a_launch_agent_runs_the_installed_check_at_each_quarter_hour(self):
        self.assertEqual(install.main([]), 0)
        made = self.plist(LABEL)
        self.assertEqual(made["ProgramArguments"], [sys.executable, str(self.home / "cachewarmer.py"), "check"])
        self.assertEqual(made["StartCalendarInterval"], [{"Minute": m} for m in (0, 15, 30, 45)])
        self.assertEqual(made["EnvironmentVariables"], {"PATH": "/usr/bin:/opt/my bin", "PI_CACHE_RETENTION": "long"})
        self.assertIn(f"launchctl bootstrap gui/501 {self.agents / (LABEL + '.plist')}", self.system.ran)
        self.assertFalse((self.agents / f"{TRAY_LABEL}.plist").exists())
        self.assertFalse(any("bootout" in line for line in self.system.ran))       # nothing was loaded
        self.assertIn("exit 0", self.out.getvalue())

    def test_the_tray_is_a_second_agent_that_starts_at_login(self):
        self.assertEqual(install.main(["--tray"]), 0)
        made = self.plist(TRAY_LABEL)
        self.assertEqual(made["ProgramArguments"], [sys.executable, str(self.home / "tray.pyw")])
        self.assertEqual((made["RunAtLoad"], made["LimitLoadToSessionType"]), (True, "Aqua"))
        self.assertTrue((self.home / "tray.pyw").exists())

    def test_a_loaded_agent_is_taken_out_before_the_new_one_goes_in(self):
        self.system.answers["launchctl print"] = (0, "")
        self.assertEqual(install.main([]), 0)
        ran = [line.split()[1] for line in self.system.ran]
        self.assertEqual(ran, ["print", "bootout", "enable", "bootstrap"])

    def test_a_refused_agent_is_reported(self):
        self.system.answers["launchctl bootstrap"] = (5, "Input/output error")
        self.assertEqual(install.main(["--tray"]), 1)
        self.assertIn("Input/output error", self.out.getvalue())

    def test_uninstall_removes_both_agents_and_keeps_the_choices(self):
        install.main(["--tray"])
        (self.home / "state.json").write_text("{}")
        self.system.answers["launchctl print"] = (0, "")
        self.system.ran.clear()
        self.assertEqual(install.main(["--uninstall"]), 0)
        self.assertEqual(list(self.agents.iterdir()), [])
        for label in (LABEL, TRAY_LABEL):
            self.assertIn(f"launchctl bootout gui/501/{label}", self.system.ran)
        self.assertTrue((self.home / "state.json").exists())

    def test_an_agent_that_will_not_stop_keeps_its_file_and_is_reported(self):
        install.main([])
        self.system.answers.update({"launchctl print": (0, ""), "launchctl bootout": (1, "busy")})
        self.assertEqual(install.main(["--uninstall"]), 1)
        self.assertTrue((self.agents / f"{LABEL}.plist").exists())


class LinuxInstall(Faked):
    def setUp(self):
        super().setUp()
        self.units = self.user / ".config/systemd/user"
        self.autostart = self.user / ".config/autostart/cachewarmer-tray.desktop"
        self.system.answers = {"systemctl --user": (0, ""), "crontab -l": (1, "no crontab")}

    def no_systemd(self):
        self.system.answers["systemctl --user"] = (1, "Failed to connect to bus")

    def test_a_user_timer_runs_the_installed_check_at_each_quarter_hour(self):
        os.environ["CACHEWARMER_PRIME"] = "/opt/100%/prime-agent"
        self.assertEqual(install.main([]), 0)
        service = (self.units / "cachewarmer.service").read_text(encoding="utf-8")
        timer = (self.units / "cachewarmer.timer").read_text(encoding="utf-8")
        script = install.systemd_quote(str(self.home / "cachewarmer.py"), command=True)
        self.assertIn(f"ExecStart={install.systemd_quote(sys.executable, command=True)} {script} check", service)
        for line in ('Environment="PATH=/usr/bin:/opt/my bin"', 'Environment="PI_CACHE_RETENTION=long"',
                     'Environment="CACHEWARMER_PRIME=/opt/100%%/prime-agent"', "Type=oneshot", "TimeoutStartSec=600"):
            self.assertIn(line, service)
        self.assertIn("OnCalendar=*:0/15", timer)
        self.assertIn("WantedBy=timers.target", timer)
        self.assertEqual(self.system.ran, ["systemctl --user show-environment", "systemctl --user daemon-reload",
                                           "systemctl --user enable cachewarmer.timer",
                                           "systemctl --user restart cachewarmer.timer"])
        self.assertFalse(self.autostart.exists())

    def test_a_timer_that_cannot_be_enabled_is_reported(self):
        self.system.answers = {"systemctl --user enable": (1, "refused"), **self.system.answers}
        self.assertEqual(install.main([]), 1)
        self.assertIn("refused", self.out.getvalue())

    def test_a_value_that_would_break_a_line_is_not_copied(self):
        for mark in (chr(10), chr(13)):
            os.environ["TMPDIR"] = "/tmp/a" + mark + "b"
            self.assertNotIn("TMPDIR", install.carried())

    def test_without_a_systemd_user_session_it_says_so_and_prints_the_crontab_line(self):
        for missing in ((1, "Failed to connect to bus"), FileNotFoundError("systemctl")):
            self.system.answers["systemctl --user"] = missing
            self.assertEqual(install.main([]), 1)
        text = self.out.getvalue()
        self.assertIn("no systemd user session", text)
        line = next(line for line in text.splitlines() if line.startswith("*/15 * * * * "))
        for part in ("PI_CACHE_RETENTION=long", "PATH='/usr/bin:/opt/my bin'", "cachewarmer.py", " check"):
            self.assertIn(part, line)
        self.assertFalse(self.units.exists())
        self.assertFalse(any(line.startswith("crontab -") and line != "crontab -l" for line in self.system.ran))

    def test_a_percent_sign_cannot_cut_the_crontab_line(self):
        os.environ["PATH"] = "/a%b"
        self.assertIn("/a" + chr(92) + "%b", install.crontab_line())

    def test_with_the_line_in_the_crontab_the_install_succeeds(self):
        self.no_systemd()
        self.system.answers["crontab -l"] = (0, "*/15 * * * * python3 /h/.cachewarmer/cachewarmer.py check")
        self.assertEqual(install.main([]), 0)
        self.assertIn("your crontab already runs the check", self.out.getvalue())
        self.assertNotIn("Add this line", self.out.getvalue())
        self.assertNotIn("*/15", self.out.getvalue())

    def test_the_tray_goes_into_autostart_and_starts_where_there_is_a_screen(self):
        self.assertEqual(install.main(["--tray"]), 0)
        entry = self.autostart.read_text(encoding="utf-8")
        self.assertIn("[Desktop Entry]", entry)
        self.assertIn(f"{install.desktop_quote(str(self.home / 'tray.pyw'))}", entry)
        self.assertIn('Exec=env "PATH=/usr/bin:/opt/my bin"', entry)
        self.assertEqual(self.started, [])                      # no screen here: at the next login
        os.environ["DISPLAY"] = ":0"
        self.assertEqual(install.main(["--tray"]), 0)
        (args, options), = self.started
        self.assertEqual(args, [sys.executable, str(self.home / "tray.pyw")])
        self.assertTrue(options["start_new_session"])

    def test_the_tray_still_goes_into_autostart_without_systemd(self):
        self.no_systemd()
        self.assertEqual(install.main(["--tray"]), 1)
        self.assertTrue(self.autostart.exists())

    def test_a_python_without_tkinter_stops_the_install_before_anything_changes(self):
        with mock.patch.object(install, "missing_tk", lambda: True):
            self.assertEqual(install.main(["--tray"]), 1)
        self.assertIn("tkinter", self.out.getvalue())
        self.assertFalse(self.user.exists())

    def test_uninstall_removes_the_timer_and_the_autostart_entry_and_keeps_the_choices(self):
        install.main(["--tray"])
        (self.home / "state.json").write_text("{}")
        self.system.ran.clear()
        self.assertEqual(install.main(["--uninstall"]), 0)
        self.assertEqual(list(self.units.iterdir()), [])
        self.assertFalse(self.autostart.exists())
        self.assertIn("systemctl --user disable --now cachewarmer.timer", self.system.ran)
        self.assertTrue((self.home / "state.json").exists())

    def test_a_timer_that_cannot_be_stopped_keeps_its_files_and_is_reported(self):
        install.main([])
        self.system.answers = {"systemctl --user disable": (1, "no"), **self.system.answers}
        self.assertEqual(install.main(["--uninstall"]), 1)
        self.assertTrue((self.units / "cachewarmer.timer").exists())

    def test_uninstall_says_to_take_out_a_crontab_line_it_did_not_write(self):
        self.no_systemd()
        self.system.answers["crontab -l"] = (0, "*/15 * * * * python3 /h/.cachewarmer/cachewarmer.py check")
        self.assertEqual(install.main(["--uninstall"]), 0)
        self.assertIn("crontab -e", self.out.getvalue())

    def test_quoting_for_systemd_and_for_a_desktop_entry(self):
        slash = chr(92)
        self.assertEqual(install.systemd_quote('a "b" $c 5%'), '"a ' + slash + '"b' + slash + '" $c 5%%"')
        self.assertEqual(install.systemd_quote("$c", command=True), '"$$c"')
        self.assertEqual(install.desktop_quote("a $b 5%"), '"a ' + slash * 2 + '$b 5%%"')
        self.assertEqual(install.desktop_quote(slash), '"' + slash * 4 + '"')


class ProveOff(Faked):
    """`--prove` on macOS and Linux: the clock is faked, a started check touches `last_check` after `takes` seconds, and
    doctor is asked for real words."""
    GOOD = "ok   prime-agent: found, 0 running sessions\nok   last check: 0 min ago"
    BUS = "Failed to connect to bus: No medium found"
    IN_CRONTAB = "*/15 * * * * python3 /h/.cachewarmer/cachewarmer.py check"
    start = "systemctl --user start"

    def setUp(self):
        super().setUp()
        os.environ.pop("XDG_CURRENT_DESKTOP", None)
        self.clock, self.found, self.takes = Clock(), self.GOOD, 7
        broken = Path(self.user.parent) / "stand-in"             # pystray as it is where nothing can show an icon
        broken.mkdir(parents=True)
        (broken / "pystray.py").write_text("raise ValueError('Namespace Gtk not available')")
        for patch in (mock.patch.object(install, "time", self.clock), mock.patch.object(install, "doctor", self.examine),
                      mock.patch.object(sys, "path", [str(broken), *sys.path]), mock.patch.dict(sys.modules)):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)
        sys.modules.pop("pystray", None)
        real = self.system.__call__

        def run(args, **options):
            done = real(args, **options)
            if " ".join(args).startswith(self.start) and done.returncode == 0 and self.takes is not None:
                self.clock.at[self.clock.passed() + self.takes] = self.stamp
            return done
        patch = mock.patch("subprocess.run", run)
        patch.start()
        self.addCleanup(patch.stop)

    def examine(self):
        print(self.found)
        return int("FAIL" in self.found)

    def stamp(self, ago=0, name="last_check"):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / name).touch()
        os.utime(self.home / name, (self.clock.now - ago,) * 2)

    def prove(self, *args):
        self.out.seek(0)
        self.out.truncate()
        self.system.ran.clear()
        self.started.clear()
        code = install.main(["--prove", *args])
        self.said = self.out.getvalue()
        for never in ("Traceback", ": exit ", "Windows", "PowerShell", "No medium found"):
            self.assertNotIn(never, self.said)
        return code, self.said.splitlines()[-1]

    def ran(self, start):
        return [line for line in self.system.ran if line.startswith(start)]


class MacProve(ProveOff):
    platform = "darwin"
    start = "launchctl kickstart"

    def setUp(self):
        super().setUp()
        running = "x = {\n\tstate = running\n\n\tpid = 4711\n}"
        self.system.answers = {"launchctl print gui/501/com.cachewarmer.tray": (0, running),
                               "launchctl print": (113, "Could not find service"), "launchctl": (0, "")}

    def test_one_check_is_started_and_the_last_line_says_where_the_icon_is(self):
        self.assertEqual(self.prove("--tray"),
                         (0, "CacheWarmer is running. Its icon is in the menu bar, next to the clock."))
        self.assertEqual(self.ran("launchctl kickstart"), [f"launchctl kickstart gui/501/{LABEL}"])
        self.assertEqual(self.clock.passed(), 17)                # the check at 7, then the tray is watched for 10

    def test_a_tray_that_ends_just_after_it_was_seen_did_not_start(self):
        self.clock.at[9] = lambda: self.system.answers.update(
            {"launchctl print gui/501/com.cachewarmer.tray": (0, "\tstate = exited")})
        self.assertEqual(self.prove("--tray"), (3, "Not everything works yet: the tray icon did not start. "
                                                   f"See {self.home / 'cachewarmer.log'}."))

    def test_a_refused_tray_does_not_stop_the_checks(self):
        self.system.answers = {f"launchctl bootstrap gui/501 {install.agent_file(TRAY_LABEL)}": (5, "Input/output error"),
                               **self.system.answers}
        self.assertEqual(self.prove("--tray"),
                         (3, "Not everything works yet: the tray icon is missing: macOS did not make the start at login. "
                             "Restart the computer, then run this line again."))
        self.assertEqual(len(self.ran("launchctl kickstart")), 1)
        self.assertIn(self.GOOD, self.said)

    def test_without_the_tray_no_package_is_asked_for_and_its_file_is_still_new(self):
        with mock.patch.object(install, "missing_packages", side_effect=AssertionError), \
                mock.patch.object(install, "missing_tk", side_effect=AssertionError):
            self.assertEqual(self.prove(), (0, "CacheWarmer is running."))
        self.assertTrue((self.home / "tray.pyw").exists())
        self.assertFalse(install.agent_file(TRAY_LABEL).exists())

    def test_a_tray_that_is_loaded_but_has_no_process_is_no_tray(self):
        self.system.answers["launchctl print gui/501/com.cachewarmer.tray"] = (0, "\tlast exit code = 1\n\tstate = exited")
        code, last = self.prove("--tray")
        self.assertEqual(code, 3)
        self.assertIn("the tray icon did not start", last)

    def test_a_refusal_stops_it_in_one_line(self):
        self.system.answers = {"launchctl bootstrap": (5, "Input/output error"), **self.system.answers}
        code, last = self.prove("--tray")
        self.assertEqual((code, last), (4, "Install stopped: macOS did not make the scheduled check. Restart the computer, "
                                           "then run this line again."))
        self.assertEqual(self.said.splitlines(), [last])

    def test_a_check_that_is_not_started(self):
        self.system.answers = {"launchctl kickstart": (3, "no such process"), **self.system.answers}
        self.assertEqual(self.prove(), (3, "Not everything works yet: macOS did not start the check. Restart the computer, "
                                           "then run this line again."))

    def test_a_python_without_tkinter_and_a_folder_that_is_closed(self):
        with mock.patch.object(install, "missing_tk", lambda: True):
            code, last = self.prove("--tray")
        self.assertEqual(code, 4)
        self.assertIn("python-tk", last)
        self.assertFalse(self.home.exists())
        closed = install.agent_file(LABEL)
        with mock.patch.object(cachewarmer, "private", side_effect=PermissionError(13, "Permission denied", str(closed))):
            code, last = self.prove()
        self.assertEqual((code, last), (4, f"Install stopped: {closed} cannot be written. See that you may write in that "
                                           "folder, then run this line again."))


class LinuxProve(ProveOff):
    IN_TRAY = "CacheWarmer is running. Its icon is in the tray, next to the clock."
    PERHAPS = "CacheWarmer is running. Its icon is in the tray, if this desktop shows one."
    NOT_SEEN = "CacheWarmer is running. This desktop shows no icons by itself, so you do not see one."
    NO_SCREEN = "CacheWarmer is running. There is no screen here, so there is no icon."
    CRONTAB = ("Not everything works yet: add the line above with crontab -e. The same line as this one then says whether it "
               "runs.")
    APT = "sudo apt install python3-venv python3-tk python3-gi gir1.2-ayatanaappindicator3-0.1"

    def setUp(self):
        super().setUp()
        self.autostart = self.user / ".config/autostart/cachewarmer-tray.desktop"
        self.system.answers = {"systemctl --user": (0, ""), "crontab -l": (1, "no crontab")}
        self.processes = self.user.parent / "proc"
        (self.processes / "self").mkdir(parents=True)
        for patch in (mock.patch.object(install, "PROCESSES", self.processes),
                      mock.patch.object(cachewarmer, "uid", lambda: self.processes.stat().st_uid)):
            patch.start()
            self.addCleanup(patch.stop)
        self.process(42, "/usr/bin/python3", str(self.home / "tray.pyw"))
        self.gi("Gtk", "AyatanaAppIndicator3")
        self.old_tray(None)

    def process(self, number, *words):
        (self.processes / str(number)).mkdir(exist_ok=True)
        (self.processes / str(number) / "cmdline").write_bytes("".join(word + chr(0) for word in words).encode())

    def gi(self, *names):
        """The system's gi with these namespaces; none: no gi."""
        def require_version(name, version):
            if name not in names:
                raise ValueError(f"Namespace {name} not available")
        sys.modules["gi"] = types.SimpleNamespace(require_version=require_version) if names else None

    def old_tray(self, owned):
        """X11's tray for old-style icons: there, not there, or (None) no display that answers."""
        shown = mock.Mock()
        shown.get_default_screen.return_value = 0
        shown.intern_atom.side_effect = lambda name: {"_NET_SYSTEM_TRAY_S0": 7}[name]
        shown.get_selection_owner.side_effect = lambda atom: object() if owned else 0
        opened = mock.Mock(side_effect=OSError("no display")) if owned is None else lambda: shown
        display = types.SimpleNamespace(Display=opened)
        x11 = types.SimpleNamespace(X=types.SimpleNamespace(NONE=0), display=display)
        sys.modules.update({"Xlib": x11, "Xlib.display": display})

    def watcher(self, answer):
        self.system.answers["busctl --user call"] = {True: (0, "b true"), False: (0, "b false")}.get(
            answer, (1, "Failed to connect to bus"))

    def apt(self, version):
        self.system.answers["env LC_ALL=C apt-cache policy python3"] = (127, "env: no such file") if version is None else (
            0, f"python3:\n  Installed: {version}\n  Candidate: {version}\n  Version table:")

    def test_no_screen_and_no_entry(self):
        for args in ((), ("--tray",)):
            self.assertEqual(self.prove(*args), (0, self.NO_SCREEN))
            self.assertEqual(self.ran("systemctl --user start"), ["systemctl --user start --no-block cachewarmer.service"])
            self.assertEqual((self.autostart.exists(), self.started), (False, []))

    def test_no_screen_and_an_entry_from_before(self):
        for args in ((), ("--tray",)):
            self.autostart.parent.mkdir(parents=True, exist_ok=True)
            self.autostart.write_text("Exec=env /old/python tray.pyw")
            self.assertEqual(self.prove(*args), (0, "CacheWarmer is running. There is no screen here: its icon starts at your "
                                                    "next login at the desktop."))
            self.assertIn(install.desktop_quote(sys.executable), self.autostart.read_text(encoding="utf-8"))
            self.assertIn("starts at your next login", self.said.splitlines()[0])
        self.takes = None
        self.assertEqual(self.prove()[0], 3)
        self.assertIn("starts at your next login", self.said)
        self.autostart.write_text("Exec=env /old/python tray.pyw")
        self.takes = 7
        with mock.patch.object(install, "missing_packages", lambda: ["pystray"]):    # it could not start the icon
            self.assertEqual(self.prove(), (0, self.NO_SCREEN))
        self.assertIn("/old/python", self.autostart.read_text())

    def test_the_desktop_says_whether_the_icon_is_seen(self):
        for variable in ("DISPLAY", "WAYLAND_DISPLAY"):
            with mock.patch.dict(os.environ, {variable: ":0"}):
                self.old_tray(False)
                for desktop, answer, last in (
                        ("KDE", True, self.IN_TRAY), ("ubuntu:GNOME", None, self.PERHAPS), ("sway", False, self.NOT_SEEN),
                        ("GNOME", False, self.NOT_SEEN + " GNOME needs the AppIndicator extension for it.")):
                    with self.subTest(variable=variable, answer=answer), \
                            mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": desktop}):
                        self.watcher(answer)
                        self.assertEqual(self.prove("--tray"), (0, last))
                        self.assertEqual((len(self.started), self.autostart.exists()), (1, True))
                        self.assertEqual(len(self.ran("busctl")), 5 if answer is False else 1)

    def test_a_desktop_that_is_still_starting_is_asked_again(self):
        os.environ["WAYLAND_DISPLAY"] = "wayland-0"
        self.watcher(False)
        self.clock.at[19] = lambda: self.watcher(True)
        self.assertEqual(self.prove("--tray"), (0, self.IN_TRAY))

    def test_on_x11_an_old_style_tray_is_enough_and_the_watcher_only_with_the_libraries(self):
        os.environ["DISPLAY"] = ":0"
        for names, old, watcher, last in ((("Gtk", "AppIndicator3"), True, False, self.IN_TRAY), ((), True, False, self.IN_TRAY),
                                          (("Gtk", "AppIndicator3"), False, True, self.IN_TRAY),
                                          ((), False, True, self.NOT_SEEN), (("Gtk",), False, True, self.NOT_SEEN)):
            with self.subTest(names=names, old=old):
                self.gi(*names)
                self.old_tray(old)
                self.watcher(watcher)
                self.assertEqual(self.prove("--tray"), (0, last))

    def test_wayland_without_the_libraries_warms_without_an_icon(self):
        os.environ["WAYLAND_DISPLAY"] = "wayland-0"
        promise, running = "The same line as this one then brings it.", "CacheWarmer is running without an icon. "
        for names in (("AyatanaAppIndicator3",), ("Gtk",), ()):
            for version, answer, there, never in (
                    ("3.12.3-0ubuntu2.1", True, [self.APT, promise], []),
                    ("3.12.3-0ubuntu2.1", None, [self.APT, "if this desktop shows such icons"], [promise]),
                    ("3.13.5-1", False, [self.APT, "no icons by itself", "AppIndicator extension as well"], [promise, "comes"]),
                    ("3.11.2-1", True, ["too old for the icon"], ["apt", promise]),
                    ("(none)", True, ["too old for the icon"], ["apt", promise]),
                    (None, True, ["system Python 3.12 or newer with venv, tkinter, gi", promise], ["apt"])):
                with self.subTest(names=names, version=version), \
                        mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
                    self.gi(*names)
                    self.watcher(answer)
                    self.apt(version)
                    self.autostart.parent.mkdir(parents=True, exist_ok=True)
                    self.autostart.write_text("old")
                    code, last = self.prove("--tray")
                    self.assertEqual((code, self.started, self.autostart.exists()), (0, [], False))
                    self.assertTrue(last.startswith(running), last)
                    for part in there:
                        self.assertIn(part, last)
                    for part in never:
                        self.assertNotIn(part, last)

    def test_the_stamp_from_before_proves_nothing_and_the_minute_check_is_not_waited_for(self):
        self.takes = None
        self.stamp(ago=120)
        self.assertEqual(self.prove(), (3, "Not everything works yet: CacheWarmer got no check through in 90 seconds. "
                                           f"See {self.home / 'cachewarmer.log'}."))
        self.assertEqual(self.clock.passed(), 90)

    def test_no_session_and_no_crontab_line(self):
        for answer in ((1, self.BUS), FileNotFoundError("systemctl")):
            self.system.answers["systemctl --user"] = answer
            self.assertEqual(self.prove(), (3, self.CRONTAB))
            self.assertTrue(self.said.splitlines()[-2].startswith("*/15 * * * * "))
            self.assertEqual((self.clock.passed(), self.ran("systemctl --user start")), (0, []))

    def test_no_session_with_the_line_in_the_crontab(self):
        self.system.answers.update({"systemctl --user": (1, self.BUS), "crontab -l": (0, self.IN_CRONTAB)})
        cron = "cron runs the check at the next quarter hour. Run this line again after that."
        for found, last in ((self.GOOD, (0, self.NO_SCREEN)),
                            ("ok   prime-agent: found\nFAIL last check: none yet.", (3, f"Not everything works yet: {cron}")),
                            ("ok   prime-agent: found\nFAIL 1-hour cache: off\nFAIL last check: none yet.",
                             (3, f"Not everything works yet: see the lines with FAIL above. And {cron}")),
                            *((f"FAIL prime-agent: {prime}\nFAIL last check: none yet.",
                               (3, f"Not everything works yet: see the lines with FAIL above.{more} And {cron}"))
                              for prime, more in (
                                  ("not found. Install it, or add", ""),
                                  ("none of the 4 rows of its session list can be read", ""),
                                  ("its session list cannot be read (RuntimeError: x)",
                                   " Open Prime once, then run this line again.")))):
            self.found = found
            self.assertEqual(self.prove(), last)
            self.assertNotIn("*/15", self.said)
            self.assertEqual((self.clock.passed(), self.started, self.ran("systemctl --user start")), (0, [], []))

    def test_a_tray_that_dies_just_after_it_was_seen_is_no_icon(self):
        os.environ["DISPLAY"] = ":97"
        dead = (3, f"Not everything works yet: the tray icon did not start. See {self.home / 'cachewarmer.log'}.")
        for answers in ({}, {"systemctl --user": (1, self.BUS), "crontab -l": (0, self.IN_CRONTAB)}):
            self.system.answers.update(answers)
            self.process(42, "/usr/bin/python3", str(self.home / "tray.pyw"))
            seen = self.clock.passed() + (2 if answers else 9)
            self.clock.at[seen] = lambda: self.process(42)
            self.assertEqual(self.prove("--tray"), dead)

    def test_an_autostart_entry_that_cannot_be_made_does_not_stop_the_checks(self):
        os.environ["DISPLAY"] = ":0"
        self.autostart.parent.parent.mkdir(parents=True)
        self.autostart.parent.write_text("a file")
        why = (f"the tray icon is missing: {self.autostart.parent} cannot be written. See that you may write in that folder, "
               "then run this line again.")
        self.assertEqual(self.prove("--tray"), (3, f"Not everything works yet: {why}"))
        self.assertEqual((len(self.ran("systemctl --user start")), self.started), (1, []))
        self.assertIn(self.GOOD, self.said)
        self.system.answers["systemctl --user"] = (1, self.BUS)
        self.assertEqual(self.prove("--tray"), (3, f"{self.CRONTAB} And {why}"))
        self.system.answers["systemctl --user"] = (0, "")
        self.gi()
        self.watcher(True)
        self.apt(None)
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):      # no entry can be there: nothing to take away
            self.assertEqual(self.prove("--tray")[0], 0)
        os.environ.pop("DISPLAY")
        self.assertEqual(self.prove(), (0, self.NO_SCREEN))

    def test_an_entry_that_cannot_be_written_or_taken_away_does_not_stop_the_checks(self):
        self.autostart.parent.mkdir(parents=True)
        self.autostart.write_text("old")
        closed = PermissionError(13, "Permission denied", str(self.autostart))
        real = cachewarmer.private

        def private(path):
            if path == self.autostart:
                raise closed
            return real(path)
        last = (3, f"Not everything works yet: the tray icon is missing: {self.autostart} cannot be written. See that you may "
                   "write in that folder, then run this line again.")
        with mock.patch.object(cachewarmer, "private", private):
            self.assertEqual(self.prove(), last)                 # no screen: the entry is written anew
        self.gi()
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}), \
                mock.patch.object(Path, "unlink", side_effect=closed):
            self.assertEqual(self.prove("--tray"), last)

    def test_a_refused_timer_stops_it_before_an_icon_is_started(self):
        os.environ["DISPLAY"] = ":0"
        for answer in ((1, "refused"), PermissionError("systemctl")):
            self.system.answers = {"systemctl --user enable": answer, **self.system.answers}
            code, last = self.prove("--tray")
            self.assertEqual((code, self.said.splitlines(), self.started), (4, [last], []))
            self.assertEqual(last, "Install stopped: Linux did not make the scheduled check. Restart the computer, then run "
                                   "this line again.")
            del self.system.answers["systemctl --user enable"]

    def test_only_a_python_with_this_folders_tray_is_its_tray(self):
        os.environ["DISPLAY"] = ":0"
        for words in (("python3", "/elsewhere/tray.pyw"), ("vim", str(self.home / "tray.pyw")), ()):    # the last: a zombie
            self.process(42, *words)
            self.assertEqual(self.prove("--tray")[0], 3)
        self.process(42, "/usr/bin/python3", str(self.home / "tray.pyw"))
        with mock.patch.object(cachewarmer, "uid", lambda: self.processes.stat().st_uid + 1):
            self.assertFalse(install.tray_runs())
        self.assertTrue(install.tray_runs())


class Private(Faked):
    """Off Windows the home folder and the files made outside it are the user's alone. Windows has no such modes
    (and a 0o700 mkdir there would change the folder's access list), so the calls are watched, not the disk."""

    def setUp(self):
        super().setUp()
        self.modes, real = {}, Path.chmod

        def chmod(path, mode, **options):
            self.modes[path.name] = mode
            real(path, mode, **options)
        patch = mock.patch.object(Path, "chmod", chmod)
        patch.start()
        self.addCleanup(patch.stop)
        self.system.answers = {"launchctl print": (113, ""), "launchctl": (0, ""), "systemctl --user": (0, "")}

    def test_on_linux(self):
        self.assertEqual(install.main(["--tray"]), 0)
        self.assertEqual(self.modes, {".cachewarmer": 0o700, "cachewarmer.service": 0o600,
                                      "cachewarmer.timer": 0o600, "cachewarmer-tray.desktop": 0o600})

    def test_on_a_mac(self):
        with mock.patch("sys.platform", "darwin"):
            self.assertEqual(install.main(["--tray"]), 0)
        self.assertEqual(self.modes, {".cachewarmer": 0o700, f"{LABEL}.plist": 0o600, f"{TRAY_LABEL}.plist": 0o600})

    def test_the_trays_lock_file_and_a_home_made_by_the_log(self):
        fcntl = types.SimpleNamespace(flock=lambda *a: None, LOCK_EX=2, LOCK_NB=4)
        with mock.patch.dict(sys.modules, {"fcntl": fcntl}), mock.patch.object(cachewarmer, "HOME", self.home):
            cachewarmer.log("x")
            self.assertEqual(self.modes, {".cachewarmer": 0o700})
            self.assertTrue(tray.only_instance())
        tray._lock.close()
        self.assertEqual(self.modes["tray.lock"], 0o600)

    def test_windows_is_left_alone(self):
        with mock.patch("sys.platform", "win32"), mock.patch.object(cachewarmer, "HOME", self.home):
            cachewarmer.log("x")
        self.assertEqual(self.modes, {})


@unittest.skipUnless(os.name == "posix", "file modes: macOS and Linux only")
class RealModes(unittest.TestCase):
    def test_a_loose_home_is_closed_and_a_private_file_is_the_users_alone(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp:
            home = Path(temp) / "home"
            home.mkdir(mode=0o755)
            with mock.patch.object(cachewarmer, "HOME", home):
                cachewarmer.make_home()
            cachewarmer.private(home / "a.plist").write_text("x")
            self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in (home, home / "a.plist")], [0o700, 0o600])


class RunnerCrontab(unittest.TestCase):
    """ci_install.py puts the runner's crontab back as it found it. Its commands are faked: nothing is run."""

    def restored(self, code, text):
        with mock.patch.dict(os.environ, {"CI": "true", "GITHUB_ACTIONS": "true"}):
            import ci_install
        with mock.patch.object(ci_install, "run") as run:
            ci_install.restore_crontab(CompletedProcess([], code, text, ""))
        return run.call_args.args[0], run.call_args.kwargs.get("input")

    def test_none_before_is_none_after(self):
        self.assertEqual(self.restored(1, ""), (["crontab", "-r"], None))

    def test_the_one_before_comes_back(self):
        self.assertEqual(self.restored(0, "0 1 * * * backup"), (["crontab", "-"], "0 1 * * * backup"))


class Prime(Faked):
    def test_off_windows_it_is_the_launcher_by_its_full_path(self):
        launcher = self.user / ".local/bin/prime-agent"
        for platform in ("linux", "darwin"):
            with mock.patch("sys.platform", platform):
                self.assertEqual(cachewarmer.prime_command(), ["prime-agent"])
                launcher.parent.mkdir(parents=True, exist_ok=True)
                launcher.touch()
                self.assertEqual(cachewarmer.prime_command(), [str(launcher)])
                launcher.unlink()

    def test_on_windows_it_is_the_program_as_before(self):
        program = self.user / ".local/share/prime-agent/prime-agent.exe"
        program.parent.mkdir(parents=True)
        program.touch()
        with mock.patch("sys.platform", "win32"):
            self.assertEqual(cachewarmer.prime_command(), [str(program)])


class Schedule(Faked):
    def test_on_a_mac_it_is_the_loaded_agent(self):
        with mock.patch("sys.platform", "darwin"):
            for answer, there in (((0, ""), True), ((113, ""), False), (FileNotFoundError(), False)):
                self.system.answers = {f"launchctl print gui/501/{LABEL}": answer}
                self.assertEqual(cachewarmer.task_exists(), there)

    def test_on_linux_it_is_an_enabled_and_running_timer(self):
        self.system.answers = {"systemctl --user is-enabled cachewarmer.timer": (0, "enabled"),
                               "systemctl --user is-active cachewarmer.timer": (0, "active")}
        self.assertTrue(cachewarmer.task_exists())
        self.system.answers["systemctl --user is-active cachewarmer.timer"] = (3, "inactive")
        self.system.answers["crontab -l"] = (1, "")
        self.assertFalse(cachewarmer.task_exists())

    def test_or_a_line_in_the_crontab_that_is_not_commented_out(self):
        line = "*/15 * * * * python3 '/h/my files/.cachewarmer/cachewarmer.py' check"
        for text, there in ((line, True), ("# " + line, False), ("0 1 * * * backup", False)):
            self.system.answers = {"systemctl --user": FileNotFoundError(), "crontab -l": (0, text)}
            self.assertEqual(cachewarmer.task_exists(), there, text)
        self.system.answers["crontab -l"] = FileNotFoundError()
        self.assertFalse(cachewarmer.task_exists())

    def test_doctor_speaks_of_this_system(self):
        for platform, words in (("darwin", "LaunchAgent"), ("linux", "systemd user timer")):
            with mock.patch("sys.platform", platform), mock.patch.object(cachewarmer, "task_exists", lambda: False):
                self.assertIn(words, cachewarmer._task_made()[1])
                with mock.patch.object(cachewarmer, "cache_is_long", lambda: False):
                    cache = cachewarmer._cache_set()[1]
                with mock.patch.object(cachewarmer, "list_sessions", mock.Mock(side_effect=FileNotFoundError())):
                    prime = cachewarmer._prime_listed()[1]
            for line, part in ((cache, "export PI_CACHE_RETENTION=long"), (prime, "CACHEWARMER_PRIME")):
                self.assertIn(part, line)
                self.assertIn("install.py", line)
                self.assertNotIn("setx", line)


class Icon:
    def __init__(self):
        self.calls, self.visible = [], False

    def run(self):
        self.calls.append("run")

    def run_detached(self, setup=None):
        self.calls.append(("run_detached", setup is not None))


class TrayPerPlatform(Faked):
    def test_ssh_is_the_windows_one_there_and_the_one_on_the_path_elsewhere(self):
        self.assertEqual(tray.ssh_program(), "ssh")
        with mock.patch("sys.platform", "win32"):
            self.assertTrue(tray.ssh_program().endswith("ssh.exe"))

    def test_on_linux_the_icon_runs_its_own_loop_on_a_thread(self):
        icon = Icon()
        thread = tray.show_icon(icon)
        thread.join(5)
        self.assertEqual(icon.calls, ["run"])

    def test_on_a_mac_it_shares_tks_loop_and_is_shown_from_this_thread(self):
        icon = Icon()
        app = mock.Mock()                                      # a real one made before Tk's would break the window tests
        with mock.patch("sys.platform", "darwin"), mock.patch.object(tray, "mac_app", lambda: app):
            self.assertIsNone(tray.show_icon(icon))
        self.assertEqual((icon.calls, icon.visible), ([("run_detached", True)], True))
        app.setActivationPolicy_.assert_called_once_with(1)

    def test_on_windows_nothing_changed(self):
        icon = Icon()
        with mock.patch("sys.platform", "win32"):
            self.assertIsNone(tray.show_icon(icon))
        self.assertEqual(icon.calls, [("run_detached", False)])

    def test_a_second_tray_finds_the_lock_taken(self):
        held = []

        def flock(handle, how):
            if held:
                raise BlockingIOError
            held.append(handle)
        fcntl = types.SimpleNamespace(flock=flock, LOCK_EX=2, LOCK_NB=4)
        with mock.patch.dict(sys.modules, {"fcntl": fcntl}), mock.patch.object(cachewarmer, "HOME", self.home):
            self.assertTrue(tray.only_instance())
            self.assertFalse(tray.only_instance())
        self.assertFalse(held[0].closed)                       # the lock lasts as long as the handle
        held[0].close()

    def test_gi_without_an_indicator_library_falls_back_to_xorg(self):
        real, tried = __import__, []

        def fake(name, *args, **kwargs):
            if name != "pystray":
                return real(name, *args, **kwargs)
            tried.append(os.environ.get("PYSTRAY_BACKEND"))
            if len(tried) == 1:
                raise ValueError("Namespace AyatanaAppIndicator3 not available")
            return "pystray on xorg"
        os.environ.pop("PYSTRAY_BACKEND", None)
        with mock.patch("builtins.__import__", fake):
            self.assertEqual(tray.load_pystray(), "pystray on xorg")
        self.assertEqual(tried, [None, "xorg"])


if __name__ == "__main__":
    unittest.main()
