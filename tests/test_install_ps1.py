"""install.ps1 as a user runs it: in a PowerShell process, with a folder of the test's own in place of every folder it may
write to. Each run has both test variables or, where the test is about them, no Prime to go on with: none of them can reach
Task Scheduler, the variables of the account or the real ~/.cachewarmer. The one test of the account's variables puts a
stand-in in their place and an install.py that does nothing. pip gets two empty packages made here, so nothing needs the network. A run takes
seconds, mostly of waiting, so the tests run side by side (`load_tests`), each with folders of its own."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401

SCRIPT = ROOT / "install.ps1"
NO_PRIME = ("CacheWarmer keeps Prime sessions warm, and Prime is not on this computer. Get it from "
            "https://github.com/PrimeIntellect-ai/prime-agent and run this line again.")
PYTHON_ORG = "https://www.python.org/downloads/windows/"
REAL_PYTHON = Path(sys.base_prefix)
PROGRAM = ("cachewarmer.py", "tray.pyw", "install.py", "requirements.txt", "start.py", "compact_check.py")
AT_ONCE = threading.BoundedSemaphore(max(4, (os.cpu_count() or 4) // 2))         # PowerShells, over all the tests
BREAKS = "import sys\nsys.exit(1)\n"
STOPPED = "CacheWarmer's icon was stopped for the update; the same line finishes the job."
# A stand-in for the tray, which answers as long as it runs and ends with the test. The second sleeps like it, but Windows
# lets nobody end it who has no handle of it yet.
TRAY = "import sys\nfor line in sys.stdin:\n    print(line.strip(), flush=True)\n"
UNENDING = """import ctypes
from ctypes import wintypes
sd = ctypes.c_void_p()
make = ctypes.windll.advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
make.argtypes = wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p
assert make("D:(D;;0x0001;;;WD)(A;;0x1fffff;;;WD)", 1, ctypes.byref(sd), None)
put = ctypes.windll.kernel32.GetCurrentProcess
put.restype = wintypes.HANDLE
guard = ctypes.windll.advapi32.SetKernelObjectSecurity
guard.argtypes = wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p
assert guard(put(), 4, sd)
""" + TRAY
QUESTION = ("Prime keeps a session's cache for 5 minutes. CacheWarmer needs the 1-hour cache. With it, what is new in each "
            "message costs 2 times the normal input price to store, instead of 1.25 times; reading it back costs the same "
            "tenth as before. Switch it on? [y/N]")
CACHE_LEFT_OUT = "Left out: the variable PI_CACHE_RETENTION"
RESTART = ("Sessions already open stay on the 5-minute cache. Restart Windows when it suits you, then every new session is on "
           "the 1-hour cache.")
NOT_WARM = "No session is kept warm until the 1-hour cache is on. Run the same line again and it asks again."
# In place of [Environment] in the script: the account's variables of a computer that does not exist.
ACCOUNT = """class Account {
  static [object] GetEnvironmentVariable($name, $whose) { return [Environment]::GetEnvironmentVariable("FAKE_$whose") }
  static [void] SetEnvironmentVariable($name, $value, $whose) {
    if ($env:FAKE_REFUSES) { throw 'Access is denied.' }
    Write-Host "SET $name=$value for $whose, note: [$([IO.File]::ReadAllText("$env:USERPROFILE\\.cachewarmer\\cache_set_by_install"))]"
  }
}
"""
TRACES = ("At line:", "CLIXML", "Traceback", "FullyQualifiedErrorId")
# What must be the same in the user's window before and after; written so that it makes no variable itself.
WINDOW = """
$state = { [ordered]@{ variables = @(Get-Variable -Scope Global | ForEach-Object Name | Sort-Object)
  environment = @(Get-ChildItem Env: | ForEach-Object { "$($_.Name)=$($_.Value)" } | Sort-Object); folder = "$(Get-Location)"
  errors = "$ErrorActionPreference"; progress = "$ProgressPreference"; code = "$(Get-Variable LASTEXITCODE -ValueOnly -ErrorAction Ignore)"
  protocol = "$([Net.ServicePointManager]::SecurityProtocol)" } | ConvertTo-Json -Compress -Depth 3 }
$before = $null; $after = $null
$before = & $state
Get-Content -Raw -LiteralPath $env:TEST_SCRIPT | iex
$after = & $state
"BEFORE $before"; "AFTER $after"; 'the window is still open'
"""


def whole(folder):
    """What a deletion that went through a link would change."""
    return [sorted(path.name for path in place.iterdir() if path.name != "__pycache__")
            for place in (folder, folder / "Lib", folder / "DLLs")]


def release(path, leave_out=(), **instead):
    """A zip as GitHub makes it of a release: everything under one folder."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as made:
        for name in PROGRAM:
            if name not in leave_out:
                text = instead.get(name.partition(".")[0])
                made.writestr(f"cachewarmer-1/{name}", (ROOT / name).read_bytes() if text is None else text)
        for asset in (ROOT / "assets").iterdir():
            made.write(asset, f"cachewarmer-1/assets/{asset.name}")
    return path


def wheel(folder, name, version, module, text=""):
    info = f"{name}-{version}.dist-info"
    with zipfile.ZipFile(folder / f"{name}-{version}-py3-none-any.whl", "w") as made:
        made.writestr(f"{module}/__init__.py", text)
        made.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        made.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        made.writestr(f"{info}/RECORD", "")


class Text(unittest.TestCase):
    def test_plain_ascii_and_nothing_that_closes_the_window(self):
        text = SCRIPT.read_bytes()
        self.assertEqual([], [byte for byte in text if byte > 127])
        for line in text.decode("ascii").splitlines():
            self.assertNotRegex(line.partition("#")[0].strip(), r"^exit\b")
        self.assertIn(b"irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.ps1 | iex", text)


class Place:
    """The folders of a test, the scripts run in them, and what such a run must leave: also for test_uninstall_ps1.py."""
    shell = ""

    @classmethod
    def setUpClass(cls):
        cls.exe = shutil.which(cls.shell)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        cls.addClassCleanup(temp.cleanup)
        cls.shared = Path(temp.name)
        cls.wheels = cls.shared / "wheels"
        cls.wheels.mkdir()
        wheel(cls.wheels, "pystray", "0.19.5", "pystray")
        wheel(cls.wheels, "pillow", "13.0.0", "PIL")
        cls.zip = release(cls.shared / "release.zip")
        # one whole install, of which the tests that need an installed CacheWarmer take a copy
        cls.first, cls.done, cls.installing = cls.new_place(cls.shared / "first"), None, threading.Lock()

    @classmethod
    def first_install(cls):
        with cls.installing:
            cls.done = cls.done or cls.run_in(cls.first)
        return cls.done

    @classmethod
    def new_place(cls, base):
        # a PowerShell that lives longer than some seconds saves its cache of modules in AppData/Local of the user's folder,
        # and in the current folder where there is none
        for name in ("temp", "local", "user/AppData/Local", "bin", "here"):
            (base / name).mkdir(parents=True)
        return base

    @classmethod
    def environment(cls, base, python=True, **changes):
        """Nothing of this computer's PATH but Windows and PowerShell: the real winget would really install a Python."""
        windows = Path(os.environ["SystemRoot"])
        path = [base / "bin", windows / "System32", windows / "System32/WindowsPowerShell/v1.0", Path(cls.exe).parent]
        if python:
            path.insert(1, REAL_PYTHON)
        kept = ("SystemRoot", "SystemDrive", "ComSpec", "PATHEXT", "windir", "OS", "ProgramData", "ProgramFiles",
                "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")
        env = {name: os.environ[name] for name in kept if name in os.environ}
        env.update(PATH=os.pathsep.join(map(str, path)), TEMP=str(base / "temp"), TMP=str(base / "temp"),
                   LOCALAPPDATA=str(base / "local"), APPDATA=str(base / "user/roaming"), USERPROFILE=str(base / "user"),
                   PIP_NO_INDEX="1", PIP_FIND_LINKS=cls.wheels.as_uri(), TEST_SCRIPT=str(SCRIPT),
                   CACHEWARMER_PRIME=str(ROOT / "tests/fake_prime.py"), CACHEWARMER_ZIP=str(cls.zip),
                   CACHEWARMER_DIR=str(cls.target(base)), CACHEWARMER_NO_START="1", FAKE_DIR=str(base),
                   POWERSHELL_TELEMETRY_OPTOUT="1")          # with it PowerShell 7 can hang in an empty user folder
        env.update(changes)
        return {name: value for name, value in env.items() if value is not None}

    @staticmethod
    def target(base):
        return base / "Ann O'Neil" / ".cachewarmer"

    @classmethod
    def run_in(cls, base, *command, typed=None, **changes):
        """`typed`: what comes in at a window that can ask; without it the window cannot."""
        command = command or ("-File", str(SCRIPT))
        cannot_ask = ["-NonInteractive"] if typed is None else []
        with AT_ONCE:
            return subprocess.run([cls.exe, "-NoProfile", *cannot_ask, "-ExecutionPolicy", "Bypass", *command],
                                  env=cls.environment(base, **changes), cwd=base / "here", input=typed or "",
                                  capture_output=True, text=True, errors="replace", timeout=120)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.base = self.new_place(Path(temp.name) / "own")

    def installed(self, own_environment=False):
        """An installed CacheWarmer. Its environment is the first install's, by a link: only for a test that leaves it as it
        is, because a copy of its many files takes longer than the rest of a test."""
        self.first_install()
        first, home = self.target(self.first), self.target(self.base)
        shutil.copytree(first, home, ignore=None if own_environment else shutil.ignore_patterns("venv"))
        if not own_environment:
            subprocess.run(f'cmd /c mklink /J "{home / "venv"}" "{first / "venv"}"', check=True, stdin=subprocess.DEVNULL,
                           capture_output=True)
            # before the folder it is in is deleted; uninstall.ps1 takes the link away itself
            self.addCleanup(lambda: os.path.lexists(home / "venv") and os.rmdir(home / "venv"))
        return home

    def stopped(self, done, *words):
        """One sentence says it, with these words in it, and nothing is left behind."""
        said = done.stdout + done.stderr
        lines = [line for line in said.splitlines() if line.startswith("Install stopped:")]
        self.assertEqual(1, len(lines), said)
        self.assertEqual(1, said.count("Install stopped:"), said)
        for word in words:
            self.assertIn(word, lines[0])
        for trace in TRACES:
            self.assertNotIn(trace, said)
        self.assertEqual([], os.listdir(self.base / "temp"))

    def only_powershells_own(self, user):
        """PowerShell itself makes AppData in an empty user folder, whatever it runs."""
        self.assertLessEqual(set(os.listdir(user)), {"AppData"})

    def tray(self, folder, python, *before, text=TRAY, name="tray.pyw"):
        """A tray.pyw of this folder that runs, started as the shortcut does; with another name another program."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
        made = subprocess.Popen([str(python), *before, str(folder / name)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, cwd=self.base)

        def end():
            made.kill()
            made.communicate()
        self.addCleanup(end)
        self.runs(made)
        return made

    def runs(self, tray):
        """An environment's pythonw.exe is two processes: the answer is the inner one's, which ends with the outer."""
        tray.stdin.write("here\n")
        tray.stdin.flush()
        self.assertEqual("here\n", tray.stdout.readline())
        self.assertIsNone(tray.poll())

    def gone(self, tray):
        """The pipe ends only when no process holds it any more."""
        tray.wait(5)
        self.assertEqual("", tray.stdout.read())

    def went_through(self, done):
        said = done.stdout + done.stderr
        self.assertIn("Left out: the tray\n", said)
        self.assertNotIn("stopped", said)

    def window(self, base, setting="", **changes):
        done = self.run_in(base, "-Command", setting + WINDOW, **changes)
        lines = done.stdout.splitlines()
        self.assertEqual("the window is still open", lines[-1], done.stdout + done.stderr)
        before, after = (json.loads(line.partition(" ")[2]) for line in lines[-3:-1])
        self.assertEqual(before, after)
        return done


class Cases(Place):
    # ---- it installs ---------------------------------------------------------------------------------------------

    def test_it_installs_into_a_folder_with_a_space_and_an_apostrophe(self):
        done = self.first_install()
        home, said = self.target(self.first), done.stdout + done.stderr
        self.assertNotIn("Install stopped", said)
        self.assertIn(f"Installing CacheWarmer in {home} ...", said)
        for part in ("the scheduled tasks", "the start at login", "the tray", "the first check"):
            self.assertIn(f"Left out: {part}\n", said)
        for name in ("cachewarmer.py", "tray.pyw", "assets/cachewarmer.ico"):
            self.assertEqual((ROOT / name).read_bytes(), (home / name).read_bytes())
        ran = subprocess.run([home / "venv/Scripts/python.exe", "-I", "-c",
                              "import sys, tkinter, pystray, PIL; print(sys.prefix)"], capture_output=True, text=True)
        self.assertEqual(str(home / "venv"), ran.stdout.strip(), ran.stderr)
        for empty in ("temp", "local", "here"):
            self.assertEqual([], os.listdir(self.first / empty), empty)
        self.only_powershells_own(self.first / "user")

    def test_a_second_run_keeps_the_choices_and_the_environment_and_renews_the_files(self):
        home = self.installed()
        (home / "state.json").write_text('{"kept": 1}', encoding="utf-8")
        (home / "tray.pyw").write_text("old", encoding="utf-8")
        done = self.run_in(self.base)
        self.assertIn("Left out: the tray\n", done.stdout, done.stderr)
        self.assertEqual('{"kept": 1}', (home / "state.json").read_text(encoding="utf-8"))
        self.assertEqual((ROOT / "tray.pyw").read_bytes(), (home / "tray.pyw").read_bytes())
        self.assertTrue(os.path.isjunction(home / "venv"))       # not made anew

    def test_an_environment_that_does_not_run_is_made_anew(self):
        venv = self.target(self.base) / "venv"
        (venv / "Scripts").mkdir(parents=True)
        shutil.copyfile(REAL_PYTHON / "Lib/venv/scripts/nt/python.exe", venv / "Scripts/python.exe")
        (venv / "pyvenv.cfg").write_text("home = C:\\no such\\Python\nversion = 3.12.0\n", encoding="utf-8")
        (venv / "mark").touch()
        done = self.run_in(self.base)
        self.assertIn("Left out: the tray\n", done.stdout, done.stderr)
        self.assertFalse((venv / "mark").exists())

    # ---- the tray that runs --------------------------------------------------------------------------------------

    def test_an_update_stops_this_folders_tray_and_loses_nothing(self):
        home = self.installed()
        kept = {"state.json": b'{"settings": {"limit_hours": 7}}', "cachewarmer.log": b"a line\r\n",
                "daily/2026-01-02.json": b"{}\n", "venv/kept by the update": b""}
        (home / "daily").mkdir()
        for name, text in kept.items():
            (home / name).write_bytes(text)
        (home / "cachewarmer.py").write_text("old", encoding="utf-8")
        python = home / "venv/Scripts/pythonw.exe"
        own, other = self.tray(home, python), self.tray(self.base / "other/.cachewarmer", python)
        done = self.run_in(self.base)
        self.went_through(done)
        self.assertIn(f"Updating CacheWarmer in {home} ...", done.stdout)
        self.assertNotIn("Installing", done.stdout)
        self.gone(own)
        self.runs(other)
        self.assertEqual(kept, {name: (home / name).read_bytes() for name in kept})
        self.assertEqual((ROOT / "cachewarmer.py").read_bytes(), (home / "cachewarmer.py").read_bytes())

    def test_a_tray_of_the_systems_python_is_stopped_and_a_program_that_only_names_it_is_not(self):
        home, python = self.installed(), REAL_PYTHON / "pythonw.exe"
        editor = self.base / "editor.py"
        editor.write_text(TRAY, encoding="utf-8")
        own = [self.tray(home, python), self.tray(Path(str(home).upper()), python, "-X", "utf8", "-I")]
        others = [self.tray(home, python, str(editor)), self.tray(home.with_name(".cachewarmer2"), python)]
        self.went_through(self.window(self.base))
        for tray in own:
            self.gone(tray)
        for tray in others:
            self.runs(tray)

    def broken_environment(self, home):
        (home / "venv/pyvenv.cfg").write_text("home = C:\\no such\\Python\nversion = 3.12.0\n", encoding="utf-8")
        (home / "venv/mark").touch()

    def made_anew(self, home):
        self.assertFalse((home / "venv/mark").exists())
        subprocess.run([home / "venv/Scripts/python.exe", "-I", "-c", "import pystray"], check=True)

    def test_a_tray_of_an_environment_that_no_longer_runs(self):
        home = self.installed(own_environment=True)
        tray = self.tray(home, home / "venv/Scripts/pythonw.exe")
        self.broken_environment(home)
        self.went_through(self.run_in(self.base))
        self.gone(tray)
        self.made_anew(home)

    def hanging_check(self, home):
        """The minute task's check in a broken environment: it stays, with an error box, which is hidden where Windows
        allows it."""
        hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
        check = subprocess.Popen([str(home / "venv/Scripts/pythonw.exe"), "cachewarmer.py", "check", "--short"], cwd=home,
                                 env=self.environment(self.base, CACHEWARMER_HOME=str(home)), startupinfo=hidden)

        def end():
            check.kill()
            check.wait()
        self.addCleanup(end)
        with self.assertRaises(subprocess.TimeoutExpired):
            check.wait(3)
        return check

    def test_a_check_that_hangs_in_an_environment_that_no_longer_runs(self):
        home = self.installed(own_environment=True)
        self.broken_environment(home)
        other = home.with_name(".cachewarmer2")
        (other / "venv/Scripts").mkdir(parents=True)
        for name in ("pyvenv.cfg", "Scripts/pythonw.exe"):
            shutil.copyfile(home / "venv" / name, other / "venv" / name)
        own, others = self.hanging_check(home), self.hanging_check(other)
        self.went_through(self.run_in(self.base))
        self.assertIsNotNone(own.poll())
        self.assertIsNone(others.poll())
        self.made_anew(home)

    def test_an_update_leaves_a_check_alone_that_runs(self):
        home = self.installed(own_environment=True)
        check = self.tray(home, home / "venv/Scripts/pythonw.exe", name="a check.py")
        self.went_through(self.run_in(self.base))
        self.runs(check)

    def test_an_environment_that_is_made_only_at_the_third_try(self):
        home = self.installed(own_environment=True)
        self.broken_environment(home)
        (self.base / "bin/python.cmd").write_text(
            f'@echo %* | findstr /C:"-m venv" >nul || goto run\n@echo try>>"{self.base}\\tries.txt"\n'
            f'@findstr /N "try" "{self.base}\\tries.txt" | findstr "^3:" >nul || exit /b 1\n'
            f':run\n@"{REAL_PYTHON}\\python.exe" %*\n')
        self.went_through(self.run_in(self.base, python=False))
        self.assertEqual(3, len((self.base / "tries.txt").read_text().splitlines()))
        self.made_anew(home)

    def test_a_file_of_a_broken_environment_that_another_program_holds(self):
        home = self.installed(own_environment=True)
        self.broken_environment(home)
        with (home / "venv/Scripts/pythonw.exe").open("rb"):
            self.stopped(self.run_in(self.base), str(home / "venv"), "CacheWarmer's own check", "box of Python")
        self.went_through(self.run_in(self.base))
        self.made_anew(home)

    def test_a_failure_before_the_stop_leaves_the_tray_alone(self):
        home = self.installed()
        tray = self.tray(home, home / "venv/Scripts/pythonw.exe")
        other = release(self.base / "other.zip", leave_out=("cachewarmer.py",))
        done = self.run_in(self.base, CACHEWARMER_ZIP=str(other))
        self.stopped(done, "other.zip")
        self.assertNotIn("icon", done.stdout + done.stderr)
        self.runs(tray)

    def stopped_after_the_tray(self, tray, done, *words):
        self.stopped(done, *words)
        self.assertEqual(1, (done.stdout + done.stderr).count(STOPPED), done.stdout + done.stderr)
        self.gone(tray)

    def test_packages_that_do_not_come_after_the_stop(self):
        home = self.installed()
        tray = self.tray(home, home / "venv/Scripts/pythonw.exe")
        more = release(self.base / "more.zip", requirements="nosuchpackage==1\n")
        self.stopped_after_the_tray(tray, self.run_in(self.base, CACHEWARMER_ZIP=str(more)), "nosuchpackage", STOPPED)
        self.went_through(self.run_in(self.base))

    def test_an_environment_that_cannot_be_made_anew_after_the_stop(self):
        home = self.installed(own_environment=True)
        tray = self.tray(home, home / "venv/Scripts/pythonw.exe")
        self.broken_environment(home)
        (self.base / "bin/python.cmd").write_text('@echo %* | findstr /C:"-m venv" >nul && exit /b 1\n@exit /b 0\n')
        self.stopped_after_the_tray(tray, self.run_in(self.base, python=False), str(home / "venv"), STOPPED)
        (self.base / "bin/python.cmd").unlink()
        self.went_through(self.run_in(self.base))
        self.made_anew(home)

    def test_a_file_that_is_held_open_after_the_stop(self):
        """install.py says itself why it stopped; what was stopped comes after it."""
        home = self.installed()
        tray = self.tray(home, home / "venv/Scripts/pythonw.exe")
        with (home / "cachewarmer.py").open("rb"):
            done = self.run_in(self.base)
        self.stopped_after_the_tray(tray, done, "cachewarmer.py cannot be written")
        self.assertEqual(STOPPED, done.stdout.splitlines()[-1])
        self.assertNotIn(NOT_WARM, done.stdout)
        self.went_through(self.run_in(self.base))

    def test_a_tray_that_does_not_stop(self):
        home = self.installed()
        tray = self.tray(home, REAL_PYTHON / "pythonw.exe", text=UNENDING)
        done = self.run_in(self.base)
        self.stopped(done, "did not stop in 15 seconds", "Quit")
        self.assertNotIn(STOPPED, done.stdout)
        self.runs(tray)

    # ---- Prime ---------------------------------------------------------------------------------------------------

    def test_without_prime_one_sentence_and_nothing_is_written(self):
        (self.base / "bin/prime-agent.cmd").write_text("@exit /b 0\n")           # Python starts no .cmd by that name
        done = self.run_in(self.base, CACHEWARMER_PRIME=None)
        self.assertEqual(NO_PRIME, (done.stdout + done.stderr).strip())
        self.assertFalse(self.target(self.base).parent.exists())
        (self.base / "bin/prime-agent.cmd").unlink()
        done = self.run_in(self.base, CACHEWARMER_PRIME=None)
        self.assertEqual(NO_PRIME, (done.stdout + done.stderr).strip())

    def test_prime_is_found_where_the_program_looks(self):
        """A zip that is not there is the next thing the script stops at."""
        own = self.base / "user/.local/share/prime-agent/prime-agent.exe"
        own.parent.mkdir(parents=True)
        own.touch()
        self.stopped(self.run_in(self.base, CACHEWARMER_PRIME=None, CACHEWARMER_ZIP="gone.zip"), "gone.zip")
        own.unlink()
        (self.base / "bin/prime-agent.exe").touch()
        self.stopped(self.run_in(self.base, CACHEWARMER_PRIME=None, CACHEWARMER_ZIP="gone.zip"), "gone.zip")

    def test_a_prime_variable_that_names_nothing_is_named(self):
        self.stopped(self.run_in(self.base, CACHEWARMER_PRIME=r"C:\no such\prime-agent.exe"), "CACHEWARMER_PRIME",
                     r"C:\no such\prime-agent.exe")
        self.stopped(self.run_in(self.base, CACHEWARMER_PRIME='"C:\\quoted\\prime-agent.exe"'), "CACHEWARMER_PRIME")

    # ---- the 1-hour cache ----------------------------------------------------------------------------------------

    def note(self, text=None):
        """The note of the install in this test's folder; with a text it is written first, as an earlier install did."""
        note = self.target(self.base) / "cache_set_by_install"
        if text is not None:
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text(text, encoding="utf-8")
        return note

    def other_zip(self):
        return str(release(self.base / "other.zip", leave_out=("cachewarmer.py",)))

    def switched_on(self, done, before=""):
        self.went_through(done)
        self.assertEqual(1, done.stdout.splitlines().count(CACHE_LEFT_OUT), done.stdout)
        self.assertEqual(before.encode(), self.note().read_bytes())
        self.assertNotIn(NOT_WARM, done.stdout)
        self.assertNotIn(RESTART, done.stdout)              # nothing was switched on

    def left_off(self, done):
        self.went_through(done)
        self.assertEqual(NOT_WARM, done.stdout.splitlines()[-1], done.stdout)
        self.assertNotIn(CACHE_LEFT_OUT, done.stdout)
        self.assertNotIn(RESTART, done.stdout)
        self.assertFalse(self.note().exists())

    def says_yes(self, typed, **before):
        self.installed()
        self.note("an earlier value")
        done = self.run_in(self.base, typed=typed, **before)
        self.assertEqual(1, done.stdout.count(QUESTION), done.stdout)
        self.switched_on(done, *before.values())

    def test_a_yes_is_noted(self):
        self.says_yes("y\n")

    def test_a_yes_in_capitals_is_noted_with_the_value_from_before(self):
        self.says_yes(" YES \n", PI_CACHE_RETENTION="short")

    def says_no(self, typed):
        self.installed()
        self.note("short")                                  # of an earlier install: stale, for the variable is not set
        done = self.run_in(self.base, typed=typed)
        self.assertEqual(1, done.stdout.count(QUESTION), done.stdout)
        self.left_off(done)

    def test_a_no(self):
        self.says_no("n\n")

    def test_enter_only_is_a_no(self):
        self.says_no("\n")

    def test_what_only_begins_like_a_yes_is_a_no(self):
        self.says_no("yep\n")

    def test_no_input_at_all_is_a_no(self):
        self.says_no("")

    def test_a_window_that_cannot_ask_is_a_no(self):
        self.says_no(None)

    def already_on(self, note):
        self.installed()
        self.note(note)
        done = self.run_in(self.base, typed="n\n", PI_CACHE_RETENTION="long")
        self.went_through(done)
        for line in (QUESTION, CACHE_LEFT_OUT, RESTART, NOT_WARM):
            self.assertNotIn(line, done.stdout)
        self.assertEqual(note, self.note().read_text(encoding="utf-8") if self.note().exists() else None)

    def test_a_1_hour_cache_that_is_on_is_not_asked_about(self):
        self.already_on(None)

    def test_a_1_hour_cache_that_an_earlier_install_switched_on(self):
        self.already_on("short")

    def answered_beforehand(self, answer, typed, outcome):
        self.installed()
        done = self.run_in(self.base, typed=typed, CACHEWARMER_ONE_HOUR=answer)
        self.assertNotIn("Switch it on?", done.stdout)
        outcome(done)

    def test_a_yes_given_beforehand(self):
        self.answered_beforehand("yes", "n\n", self.switched_on)

    def test_a_no_given_beforehand(self):
        self.answered_beforehand("no", "y\n", self.left_off)

    def test_an_installer_that_breaks_after_a_yes(self):
        self.installed()
        broken = release(self.base / "broken.zip", install=BREAKS)
        done = self.run_in(self.base, typed="y\n", CACHEWARMER_ZIP=str(broken))
        self.stopped(done, "ended with 1")
        self.assertLess(done.stdout.index(CACHE_LEFT_OUT), done.stdout.index("Install stopped:"))
        self.assertEqual(b"", self.note().read_bytes())

    def test_a_failure_before_the_switch_switches_nothing_on(self):
        zip_file = self.other_zip()
        for typed in ("y\n", "n\n"):
            with self.subTest(typed):
                self.note("short")
                done = self.run_in(self.base, typed=typed, CACHEWARMER_ZIP=zip_file)
                self.stopped(done, "other.zip")
                self.assertNotIn(CACHE_LEFT_OUT, done.stdout)
                self.assertNotIn(NOT_WARM, done.stdout)
                self.assertFalse(self.note().exists())

    def test_without_prime_nothing_is_asked_and_the_note_stays(self):
        self.note("short")
        done = self.run_in(self.base, typed="y\n", CACHEWARMER_PRIME=None)
        self.assertEqual(NO_PRIME, (done.stdout + done.stderr).strip())
        self.assertEqual("short", self.note().read_text(encoding="utf-8"))

    def with_an_account(self, **changes):
        """Without the test variables, in a home of the test's own. This window's own value is `long`: it does not count."""
        text = SCRIPT.read_text(encoding="ascii")
        self.assertEqual(2, text.count("[Environment]::"))
        script = self.base / "script.ps1"
        script.write_text(ACCOUNT + text.replace("[Environment]::", "[Account]::"), encoding="ascii")
        self.first_install()
        home = self.base / "user/.cachewarmer"
        home.mkdir()
        subprocess.run(f'cmd /c mklink /J "{home / "venv"}" "{self.target(self.first) / "venv"}"', check=True,
                       stdin=subprocess.DEVNULL, capture_output=True)
        self.addCleanup(os.rmdir, home / "venv")             # before the folder it is in is deleted
        stub = release(self.base / "stub.zip", install="print('INSTALL.PY')\n")
        return self.run_in(self.base, "-File", str(script), typed="y\n", CACHEWARMER_ZIP=str(stub), CACHEWARMER_DIR=None,
                           CACHEWARMER_NO_START=None, PI_CACHE_RETENTION="long", **changes)

    def account_set(self, noted, **account):
        done = self.with_an_account(**account)
        self.assertEqual([f"SET PI_CACHE_RETENTION=long for User, note: [{noted}]", RESTART, "INSTALL.PY"],
                         done.stdout.splitlines()[-3:], done.stdout + done.stderr)

    def test_the_accounts_variable_is_set_and_then_the_restart_is_said(self):
        self.account_set("")

    def test_the_accounts_own_value_goes_before_the_computers(self):
        self.account_set("short", FAKE_USER="short", FAKE_MACHINE="long")

    def test_the_computers_value_is_not_noted_as_the_accounts(self):
        self.account_set("", FAKE_MACHINE="short")

    def test_a_1_hour_cache_that_is_on_for_the_whole_computer(self):
        done = self.with_an_account(FAKE_MACHINE="long")
        self.assertNotIn(QUESTION, done.stdout)
        self.assertEqual("INSTALL.PY", done.stdout.splitlines()[-1], done.stdout + done.stderr)

    def test_a_variable_that_windows_does_not_set(self):
        self.stopped(self.with_an_account(FAKE_REFUSES="1"), "did not switch the 1-hour cache on", "Access is denied")
        self.assertFalse((self.base / "user/.cachewarmer/cache_set_by_install").exists())

    # ---- Python --------------------------------------------------------------------------------------------------

    def no_python(self, **changes):
        """Nothing here may reach the real winget."""
        before = whole(REAL_PYTHON)
        done = self.run_in(self.base, "-Command", "Get-Command winget, python, py -All -ErrorAction Ignore | Where-Object { "
                           "-not $_.Source.StartsWith($env:FAKE_DIR + '\\') } | ForEach-Object { \"FOREIGN $($_.Source)\"; exit }; "
                           "& $env:TEST_SCRIPT", python=False, **changes)
        self.assertNotIn("FOREIGN", done.stdout)
        self.assertEqual(before, whole(REAL_PYTHON))
        return done

    def winget(self, *lines):
        (self.base / "bin/winget.cmd").write_text("\n".join(["@echo off", f'echo %*>>"{self.base}\\asked.txt"', *lines, ""]))

    def test_without_a_python_winget_brings_one(self):
        (self.base / "bin/python.cmd").write_text("@echo Python was not found 1>&2\n@exit /b 9009\n")     # as the Store's does
        link = self.base / "local/Programs/Python/Python312"
        self.addCleanup(lambda: os.path.lexists(link) and os.rmdir(link))        # before the folder it is in is deleted
        self.winget(f'mkdir "{link.parent}"', f'mklink /J "{link}" "{REAL_PYTHON}" >nul')
        before = whole(REAL_PYTHON)
        done = self.no_python()
        self.assertIn("No Python 3.12 or newer with tkinter found.", done.stdout, done.stderr)
        self.assertIn("Left out: the tray\n", done.stdout, done.stderr)
        asked = (self.base / "asked.txt").read_text().splitlines()
        self.assertEqual(1, len(asked))
        self.assertIn("--id Python.Python.3.12 --scope user", asked[0])
        self.assertTrue((self.target(self.base) / "venv/Scripts/python.exe").exists())
        os.rmdir(link)
        self.assertEqual(before, whole(REAL_PYTHON))

    def test_without_a_python_and_without_winget(self):
        self.stopped(self.no_python(), PYTHON_ORG)

    def test_a_winget_that_brings_nothing(self):
        self.winget("exit /b 5")
        self.stopped(self.no_python(), PYTHON_ORG, "ended with 5")

    def test_a_python_that_cannot_make_an_environment(self):
        (self.base / "bin/python.cmd").write_text('@echo %* | findstr /C:"-m venv" >nul && (echo Traceback 1>&2 & exit /b 1)\n'
                                                  "@exit /b 0\n")
        self.stopped(self.run_in(self.base, python=False), str(self.target(self.base) / "venv"))

    # ---- what stops it -------------------------------------------------------------------------------------------

    def test_a_zip_that_is_not_cachewarmer(self):
        broken = self.base / "broken.zip"
        broken.write_text("no zip")
        self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=str(broken)), "broken.zip")
        other = release(self.base / "other.zip", leave_out=("cachewarmer.py",))
        self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=str(other)), "other.zip")
        self.assertFalse(self.target(self.base).exists())

    def test_one_of_the_two_test_variables_alone(self):
        for one in ({"CACHEWARMER_DIR": None}, {"CACHEWARMER_NO_START": None}, {"CACHEWARMER_NO_START": "0"}):
            with self.subTest(one):              # no Prime: a script that went on would still get nowhere
                self.stopped(self.run_in(self.base, CACHEWARMER_PRIME=None, **one), "CACHEWARMER_DIR", "CACHEWARMER_NO_START")
        self.only_powershells_own(self.base / "user")

    def test_a_setting_of_pip_does_not_move_the_packages_or_is_named(self):
        packages = self.installed(own_environment=True) / "venv/Lib/site-packages"
        elsewhere = str(self.base / "elsewhere")
        moved = {"PIP_USER": "1", "PIP_TARGET": elsewhere, "PIP_PREFIX": elsewhere}      # at once: each alone moves them
        for settings in (moved, {"PIP_DRY_RUN": "1"}):           # no switch of pip overrules the last
            with self.subTest(settings):
                shutil.rmtree(packages / "pystray")
                shutil.rmtree(packages / "pystray-0.19.5.dist-info")
                done = self.run_in(self.base, **settings)
                if settings is moved:
                    self.assertIn("Left out: the tray\n", done.stdout, done.stderr)
                    self.assertFalse(Path(elsewhere).exists())
                else:
                    self.stopped(done, "PIP_DRY_RUN")

    def cannot_run_with(self, name, value):
        self.installed()
        done = self.run_in(self.base, **{name: value})
        self.stopped(done, f"({name})")
        self.assertNotIn("Fatal Python error", done.stdout + done.stderr)

    def test_a_python_home_that_is_not_there_is_named(self):
        self.cannot_run_with("PYTHONHOME", r"C:\nowhere")

    def test_a_python_path_with_a_broken_module_is_named(self):
        (self.base / "bin/tkinter.py").write_text("raise ImportError\n")
        self.cannot_run_with("PYTHONPATH", str(self.base / "bin"))

    def test_a_python_that_does_not_look_beside_the_program_is_named(self):
        self.cannot_run_with("PYTHONSAFEPATH", "1")

    def test_an_installer_that_breaks_before_it_can_speak(self):
        self.installed()
        for name, text in (("silent", BREAKS), ("trace", "import nosuchmodule\n")):
            with self.subTest(name):
                made = release(self.base / f"{name}.zip", install=text)
                self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=str(made)), "ended with 1")

    def test_what_lies_in_the_current_folder_is_not_run(self):
        self.installed()
        for name in ("cachewarmer.py", "runpy.py", "venv.py", "pip.py"):
            (self.base / "here" / name).write_text("raise SystemExit(9)\n")
        self.assertIn("Left out: the tray\n", self.run_in(self.base).stdout)

    # ---- the user's window ---------------------------------------------------------------------------------------

    def test_the_window_is_as_it_was_after_an_install(self):
        self.installed()
        self.assertIn("Left out: the tray\n", self.window(self.base).stdout)

    def test_the_window_is_as_it_was_after_a_failure(self):
        self.stopped(self.window(self.base, CACHEWARMER_ZIP="gone.zip"), "gone.zip")

    def test_a_window_with_strict_settings_of_its_own(self):
        self.installed()
        strict = ("Set-StrictMode -Version Latest; $ErrorActionPreference = 'Stop'; $global:LASTEXITCODE = 7; "
                  "$PSNativeCommandUseErrorActionPreference = $true; ")
        broken = release(self.base / "broken.zip", install=BREAKS)
        self.stopped(self.window(self.base, strict, CACHEWARMER_ZIP=str(broken)), "ended with 1")


@unittest.skipUnless(sys.platform == "win32", "install.ps1 is for Windows")
class InWindowsPowerShell(Cases, unittest.TestCase):
    shell = "powershell"


@unittest.skipUnless(sys.platform == "win32" and shutil.which("pwsh"), "Windows with PowerShell 7 (pwsh) on PATH")
class InPowerShell7(Cases, unittest.TestCase):
    shell = "pwsh"


class SideBySide(unittest.TestSuite):
    """The tests of this file at once: each reports to a result of its own, which is then handed on in order."""

    def run(self, result, debug=False):
        tests = list(self)
        classes = [kind for kind in {type(test): None for test in tests}
                   if hasattr(kind, "shell") and not getattr(kind, "__unittest_skip__", False)]

        def alone(test):
            own = unittest.TestResult()
            test.run(own)
            return own

        with ThreadPoolExecutor(len(tests) or 1) as pool:       # most of them wait, for `AT_ONCE` or the first install
            try:
                list(pool.map(lambda kind: kind.setUpClass(), classes))
                for test, own in zip(tests, pool.map(alone, tests)):
                    result.startTest(test)
                    result.failures += own.failures
                    result.errors += own.errors
                    result.skipped += own.skipped
                    if own.wasSuccessful() and not own.skipped:
                        result.addSuccess(test)
                    result.stopTest(test)
            finally:
                for kind in classes:
                    kind.doClassCleanups()
        return result


def load_tests(loader, tests, pattern):
    return SideBySide(test for group in tests for test in group)


if __name__ == "__main__":
    unittest.main()
