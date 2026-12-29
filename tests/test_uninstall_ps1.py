"""uninstall.ps1 as a user runs it, in the places of test_install_ps1.py. Every run has both test variables, so none can
reach Task Scheduler, the start at login, the variables of the account or the real ~/.cachewarmer. The tests of what those
variables leave out run a copy of the script in which stand-ins have taken the place of all that reaches them."""
import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path

import test_install_ps1 as installing
from test_install_ps1 import ROOT, load_tests   # noqa: F401  (`load_tests`: these tests run side by side too)

SCRIPT = ROOT / "uninstall.ps1"
ABSENT = "CacheWarmer is not on this computer."
SWITCHED_OFF = "The 1-hour cache is switched off again, as it was before the install."
TASKS_LEFT_OUT = ["Left out: removing the scheduled tasks", "Left out: removing the start at login"]
CACHE_LEFT_OUT = "Left out: the variable PI_CACHE_RETENTION"
PROGRAM = ("cachewarmer.py", "tray.pyw", "start.py", "compact_check.py")
KEPT = {"state.json": b'{"settings": {"limit_hours": 7}}', "cachewarmer.log": b"a line\r\n",
        "daily/2026-01-02.json": b"{}\n", "notes.new": b"his"}
# Task Scheduler and the account's variables of a computer that does not exist. The variable of the account is FAKE_User of
# this process, set by the real call, so that its removal is a real one. Each call is a line of the output.
STAND_INS = """
function Get-FakeTask($TaskPath, $TaskName, $ErrorAction) {
  if ("$env:FAKE_TASKS".Split(',') -contains $TaskName) { return 'a task' }
  Write-Error 'No such task.' -ErrorId 'CmdletizationQuery_NotFound_TaskName' -ErrorAction Stop
}
function Remove-FakeTask($TaskPath, $TaskName, [switch]$Confirm, $ErrorAction) {
  if ($env:FAKE_REFUSES -eq 'task') { throw 'Access is denied.' }
  Write-Host "TASK $TaskName, program there: $([IO.File]::Exists("$env:CACHEWARMER_DIR\\cachewarmer.py"))"
}
class Account {
  static [object] GetEnvironmentVariable($name, $whose) { return [Environment]::GetEnvironmentVariable("FAKE_$whose") }
  static [void] SetEnvironmentVariable($name, $value, $whose) {
    if ($env:FAKE_REFUSES -eq 'variable') { throw 'Access is denied.' }
    [Environment]::SetEnvironmentVariable("FAKE_$whose", $value, 'Process')
    $left = Get-ChildItem Env: | Where-Object { $_.Name -eq "FAKE_$whose" } | ForEach-Object { "[$($_.Value)]" }
    Write-Host "VARIABLE $left, note there: $([IO.File]::Exists("$env:CACHEWARMER_DIR\\cache_set_by_install"))"
  }
}
"""


class Text(unittest.TestCase):
    def test_plain_ascii_and_nothing_that_closes_the_window(self):
        text = SCRIPT.read_bytes()
        self.assertEqual([], [byte for byte in text if byte > 127])
        for line in text.decode("ascii").splitlines():
            self.assertNotRegex(line.partition("#")[0].strip(), r"\bexit\b")
        self.assertIn(b"irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/uninstall.ps1 | iex", text)

    def test_the_tray_is_found_as_the_install_finds_it(self):
        """Each script is loaded alone, so both have the pattern."""
        lines = [next(line for line in path.read_text(encoding="ascii").splitlines() if "$asScript = " in line)
                 for path in (SCRIPT, installing.SCRIPT)]
        self.assertEqual(*lines)


class Cases(installing.Place):
    def remove(self, *command, **changes):
        return self.run_in(self.base, *(command or ("-File", str(SCRIPT))), **{"python": False, **changes})

    def small(self, *names, note=None):
        """A folder with these files of an install, his own ones, and no real environment."""
        home = self.target(self.base)
        for name, text in {**dict.fromkeys(names, b"x"), **KEPT}.items():
            (home / name).parent.mkdir(parents=True, exist_ok=True)
            (home / name).write_bytes(text)
        if note is not None:
            (home / "cache_set_by_install").write_text(note, encoding="utf-8")
        return home

    def says(self, done, *lines):
        self.assertEqual(list(lines), (done.stdout + done.stderr).splitlines())

    def is_removed(self, home, kept=KEPT):
        """Only what is his is left, as it was."""
        left = {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*") if path.is_file()}
        self.assertEqual(dict(kept), left)
        self.assertEqual({name.partition("/")[0] for name in kept}, set(os.listdir(home)))

    @staticmethod
    def sentence(home):
        return (f"CacheWarmer is removed. Your settings and the log are still in {home}: delete that folder if you do not "
                "want them.")

    def removal_stopped(self, done, *words):
        said = (done.stdout + done.stderr).splitlines()
        self.assertEqual(1, sum("Removal stopped:" in line for line in said), said)
        self.assertTrue(said[-1].startswith("Removal stopped: "), said)
        for word in words:
            self.assertIn(word, said[-1])
        for trace in installing.TRACES:
            self.assertNotIn(trace, "\n".join(said))

    # ---- the whole way -------------------------------------------------------------------------------------------

    def test_an_install_an_update_and_the_removal(self):
        home = self.target(self.base)
        self.assertIn(CACHE_LEFT_OUT, self.run_in(self.base, typed="y\n").stdout)
        for name, text in KEPT.items():
            (home / name).parent.mkdir(exist_ok=True)
            (home / name).write_bytes(text)
        self.went_through(self.run_in(self.base, PI_CACHE_RETENTION="long"))
        self.assertTrue((home / "cache_set_by_install").exists())
        self.lists_sessions(home)
        self.says(self.remove(PI_CACHE_RETENTION="long"), *TASKS_LEFT_OUT, CACHE_LEFT_OUT, self.sentence(home))
        self.is_removed(home)
        self.says(self.remove(PI_CACHE_RETENTION="long"), ABSENT)
        self.is_removed(home)
        self.assertEqual([], os.listdir(self.base / "temp"))

    def lists_sessions(self, home):
        """The install page's commands after the one line and by hand, with this folder in the place of the user's."""
        page = (ROOT / "help/install.md").read_text(encoding="utf-8")
        command = '& "$HOME/.cachewarmer/venv/Scripts/python.exe" "$HOME/.cachewarmer/cachewarmer.py" doctor'
        self.assertIn(f"    {command}\n", page)
        (self.base / "sessions.json").write_text('{"sessions": []}', encoding="utf-8")
        by_hand = "python $HOME/.cachewarmer/cachewarmer.py doctor"
        self.assertIn(f"    {by_hand}\n", page)
        for line in (command.replace("$HOME/.cachewarmer", str(home)),
                     by_hand.replace("$HOME/.cachewarmer/cachewarmer.py", f'"{home}/cachewarmer.py"')):
            done = self.remove("-Command", line.replace("doctor", "list --json"), CACHEWARMER_HOME=str(home), python=line.startswith("python"))
            self.assertIn("sessions", json.loads(done.stdout), done.stderr)
        for made in set(os.listdir(home)) - {*PROGRAM, "assets", "venv", "cache_set_by_install",
                                             *(name.partition("/")[0] for name in KEPT)}:
            self.assertFalse((home / made).is_dir(), made)       # what the program itself wrote: not of this test
            (home / made).unlink()

    def test_his_own_choice_after_the_install_stays(self):
        home = self.installed()
        self.went_through(self.run_in(self.base, typed="y\n"))
        self.assertTrue((home / "cache_set_by_install").exists())
        self.went_through(self.run_in(self.base, typed="n\n"))
        self.says(self.remove(PI_CACHE_RETENTION="long"), *TASKS_LEFT_OUT, self.sentence(home))

    # ---- what is broken or half there ----------------------------------------------------------------------------

    def test_a_broken_program_and_an_environment_without_its_python(self):
        home = self.small(*PROGRAM, "tray.pyw.new", "assets/a.ico", "assets/a.ico.new", "__pycache__/x.pyc",
                          "venv/pyvenv.cfg", "venv/Lib/x.py")
        (home / "cachewarmer.py").write_text("no Python at all (", encoding="utf-8")
        (home / "venv/Lib/x.py").chmod(0o444)
        self.says(self.remove(), *TASKS_LEFT_OUT, self.sentence(home))
        self.is_removed(home)

    def test_a_link_goes_and_what_it_leads_to_stays(self):
        home, other = self.small("cachewarmer.py"), self.base / "other"
        (other / "in").mkdir(parents=True)
        (other / "in/file").write_text("kept", encoding="utf-8")
        (home / "assets").mkdir()
        for link in (home / "venv", home / "assets/link"):
            subprocess.run(f'cmd /c mklink /J "{link}" "{other}"', check=True, stdin=subprocess.DEVNULL, capture_output=True)
        self.says(self.remove(), *TASKS_LEFT_OUT, self.sentence(home))
        self.is_removed(home)
        self.assertEqual("kept", (other / "in/file").read_text(encoding="utf-8"))

    def test_each_part_alone_is_a_half_removed_install(self):
        for name in ("compact_check.py", "cachewarmer.py.new", "assets/a.ico", "venv/pyvenv.cfg"):
            with self.subTest(name):
                home = self.small(name)
                self.says(self.remove(), *TASKS_LEFT_OUT, self.sentence(home))
                self.is_removed(home)

    def test_a_removal_that_was_cut_off_before_the_variable(self):
        home = self.small(note="")
        self.says(self.remove(PI_CACHE_RETENTION="long"), *TASKS_LEFT_OUT, CACHE_LEFT_OUT, self.sentence(home))
        self.is_removed(home)
        self.says(self.remove(PI_CACHE_RETENTION="long"), ABSENT)

    def test_nothing_installed(self):
        self.says(self.remove(), ABSENT)
        self.assertFalse(self.target(self.base).parent.exists())
        home = self.small()
        self.says(self.remove(), ABSENT)
        self.is_removed(home)

    # ---- the 1-hour cache ----------------------------------------------------------------------------------------

    def test_the_variable_is_named_only_with_the_note_and_long(self):
        for note, value in (("", "short"), ("", None), ("", "LONG"), (None, "long")):
            with self.subTest(note=note, value=value):
                home = self.small("cachewarmer.py", note=note)
                self.says(self.remove(PI_CACHE_RETENTION=value), *TASKS_LEFT_OUT, self.sentence(home))
                self.is_removed(home)

    # ---- what runs or is held ------------------------------------------------------------------------------------

    def test_the_tray_of_this_folder_is_stopped_and_another_runs_on(self):
        home = self.installed(own_environment=True)
        python = home / "venv/Scripts/pythonw.exe"
        own = self.tray(home, python)
        other = self.tray(self.base / "other/.cachewarmer", installing.REAL_PYTHON / "pythonw.exe")
        self.says(self.remove(), *TASKS_LEFT_OUT, self.sentence(home))
        self.gone(own)
        self.runs(other)
        self.is_removed(home, kept={})

    def test_a_file_that_is_held_for_some_seconds(self):
        home = self.small("cachewarmer.py", "venv/held")
        held = (home / "venv/held").open("rb")
        self.addCleanup(held.close)
        # from when the script is at work, not from when PowerShell began to start
        waiting = threading.Thread(target=self.close_later, args=(held, home / "cachewarmer.py"))
        waiting.start()
        done = self.remove()
        waiting.join()
        self.says(done, *TASKS_LEFT_OUT, self.sentence(home))
        self.is_removed(home)

    @staticmethod
    def close_later(held, first):
        for _ in range(600):
            if not first.exists():
                break
            threading.Event().wait(0.1)
        threading.Event().wait(5)
        held.close()

    def test_a_file_that_is_held_for_good(self):
        home = self.small("cachewarmer.py", "venv/held", note="")
        with (home / "venv/held").open("rb"):
            done = self.remove(PI_CACHE_RETENTION="long")
        self.removal_stopped(done, str(home / "venv\\held"), "run this line again")
        self.assertNotIn(CACHE_LEFT_OUT, done.stdout)
        self.assertTrue((home / "cache_set_by_install").exists())
        self.says(self.remove(PI_CACHE_RETENTION="long"), *TASKS_LEFT_OUT, CACHE_LEFT_OUT, self.sentence(home))
        self.is_removed(home)

    # ---- what the test variables leave out, on stand-ins ---------------------------------------------------------

    def on_stand_ins(self):
        text = SCRIPT.read_text(encoding="ascii")
        for real, fake, times in (("[Environment]::", "[Account]::", 2), ("Unregister-ScheduledTask", "Remove-FakeTask", 1),
                                  ("Get-ScheduledTask", "Get-FakeTask", 1),
                                  ("$testing = $env:CACHEWARMER_NO_START -eq '1'", "$testing = $false", 1)):
            self.assertEqual(times, text.count(real), real)
            text = text.replace(real, fake)
        self.assertNotIn("ScheduledTask ", text)
        script = self.base / "script.ps1"
        script.write_text(STAND_INS + text, encoding="ascii")
        return str(script)

    def with_stand_ins(self, **changes):
        return self.remove("-File", self.on_stand_ins(), **changes)

    def at_login(self):
        link = self.base / "user/roaming/Microsoft/Windows/Start Menu/Programs/Startup/CacheWarmer.lnk"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.write_bytes(b"x")
        return link

    BOTH = {"FAKE_TASKS": "CacheWarmer,CacheWarmer5m"}

    def test_the_tasks_go_first_and_the_variable_before_the_note(self):
        for note, left in (("", ""), ("short", "[short]")):
            with self.subTest(note):
                home, link = self.small(*PROGRAM, note=note), self.at_login()
                self.says(self.with_stand_ins(FAKE_User="long", **self.BOTH),
                          "TASK CacheWarmer, program there: True", "TASK CacheWarmer5m, program there: True",
                          f"VARIABLE {left}, note there: True", self.sentence(home), SWITCHED_OFF)
                self.is_removed(home)
                self.assertFalse(link.exists())

    def test_the_accounts_variable_stays_without_the_note(self):
        home = self.small("cachewarmer.py")
        self.says(self.with_stand_ins(FAKE_User="long"), self.sentence(home))

    def test_a_task_or_the_start_at_login_alone_is_a_half_removed_install(self):
        self.says(self.with_stand_ins(FAKE_TASKS="CacheWarmer5m"), "TASK CacheWarmer5m, program there: False",
                  "CacheWarmer is removed.")                                     # there is no folder to name
        link, home = self.at_login(), self.small()
        self.says(self.with_stand_ins(), self.sentence(home))
        self.assertFalse(link.exists())
        self.says(self.with_stand_ins(), ABSENT)

    def test_a_task_or_a_variable_that_windows_keeps(self):
        home = self.small("cachewarmer.py", note="")
        self.removal_stopped(self.with_stand_ins(FAKE_REFUSES="task", FAKE_User="long", **self.BOTH),
                             "the scheduled task CacheWarmer", "Access is denied")
        self.assertTrue((home / "cachewarmer.py").exists())
        self.removal_stopped(self.with_stand_ins(FAKE_REFUSES="variable", FAKE_User="long"), "1-hour cache", "Access is denied")
        self.assertTrue((home / "cache_set_by_install").exists())
        self.assertIn(SWITCHED_OFF, self.with_stand_ins(FAKE_User="long").stdout)
        self.is_removed(home)

    # ---- the test variables and the user's window ----------------------------------------------------------------

    def test_one_of_the_two_test_variables_alone(self):
        """On the stand-ins as well: a script that went on would remove what is really on this computer."""
        home = self.small("cachewarmer.py", note="")
        for one in ({"CACHEWARMER_DIR": None}, {"CACHEWARMER_NO_START": None}, {"CACHEWARMER_NO_START": "0"}):
            with self.subTest(one):
                done = self.with_stand_ins(**one, **self.BOTH)
                self.assertEqual(1, len((done.stdout + done.stderr).splitlines()), done.stdout + done.stderr)
                self.removal_stopped(done, "CACHEWARMER_DIR", "CACHEWARMER_NO_START")
                self.assertTrue((home / "cachewarmer.py").exists())

    def test_the_window_is_as_it_was(self):
        strict = ("Set-StrictMode -Version Latest; $ErrorActionPreference = 'Stop'; $global:LASTEXITCODE = 7; ")
        home = self.small("cachewarmer.py", note="")
        there = {"TEST_SCRIPT": str(SCRIPT), "PI_CACHE_RETENTION": "long"}
        self.assertIn(self.sentence(home), self.window(self.base, strict, **there).stdout)
        self.assertIn(ABSENT, self.window(self.base, **there).stdout)
        there["TEST_SCRIPT"] = self.on_stand_ins()
        self.assertIn("Removal stopped:", self.window(self.base, **there, CACHEWARMER_NO_START="0").stdout)


@unittest.skipUnless(sys.platform == "win32", "uninstall.ps1 is for Windows")
class InWindowsPowerShell(Cases, unittest.TestCase):
    shell = "powershell"


@unittest.skipUnless(sys.platform == "win32" and shutil.which("pwsh"), "Windows with PowerShell 7 (pwsh) on PATH")
class InPowerShell7(Cases, unittest.TestCase):
    shell = "pwsh"


if __name__ == "__main__":
    unittest.main()
