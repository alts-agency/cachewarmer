"""uninstall.sh as a user runs it, in the places of test_install_sh.py. A run without both test variables reaches for the
schedule, the start at login and the shell profiles, so each has stand-ins for `uname`, `launchctl`, `systemctl`, `crontab`
and `ps` first on its PATH and a HOME of the test, and the install before it an install.py that makes nothing. Most cases are
on a small folder of made-up files and under dash alone."""
import os
import re
import shutil
import subprocess
import sys
import unittest

import test_install_sh as installing
from test_install_sh import EXPORT, GIT, LINES, LINES_LEFT_OUT, QUESTION, ROOT, load_tests, posix, program, shell_of   # noqa: F401
from test_uninstall_ps1 import ABSENT, KEPT, PROGRAM, SWITCHED_OFF, TASKS_LEFT_OUT

SCRIPT = ROOT / "uninstall.sh"
RAW = "https://raw.githubusercontent.com/alts-agency/cachewarmer/main"
NEW_TERMINAL = "Terminals already open still have it on: open a new one before you install CacheWarmer again."
CRONTAB = "Your crontab still has the line that runs CacheWarmer: remove it with `crontab -e`."
CRON_LINE = "*/15 * * * * PATH=/bin '/a b/python' '/a b/.cachewarmer/cachewarmer.py' check\n"
COMMENT = LINES.decode().splitlines()[0]
AGENTS = ("com.cachewarmer.check", "com.cachewarmer.tray")
UNITS = ("systemd/user/timers.target.wants/cachewarmer.timer", "systemd/user/cachewarmer.timer",
         "systemd/user/cachewarmer.service", "autostart/cachewarmer-tray.desktop")
# launchd and systemd of a computer that does not exist. Each call that changes something is a line in `called`, with
# whether the program was still there.
LAUNCHCTL = """label=${2##*/}
[ "$1" = print ] && { [ -e "$FAKE_DIR/loaded-$label" ]; exit; }
echo "$* $(ls "$HOME/.cachewarmer" | grep -c '^cachewarmer.py$')" >>"$FAKE_DIR/called"
[ "$FAKE_REFUSES" != "$label" ] || { echo "Boot-out failed: 5: Input/output error"; echo "Try again as root."; exit 5; }
rm "$FAKE_DIR/loaded-$label"
[ "$FAKE_REFUSES" != slow ] || { echo "Boot-out failed: 36: Operation now in progress"; exit 36; }
"""
SYSTEMCTL = """[ -z "$FAKE_NO_SESSION" ] || { echo "Failed to connect to bus: No medium found" >&2; exit 1; }
[ "$2" != show-environment ] || exit 0
echo "$* $(ls "$HOME/.cachewarmer" | grep -c '^cachewarmer.py$')" >>"$FAKE_DIR/called"
[ "$FAKE_REFUSES" != "$2" ] || { echo "Failed: Access denied." >&2; exit 1; }
"""
CRON = '[ "$*" = -l ] && [ -e "$FAKE_DIR/crontab" ] || exit 1\ncat "$FAKE_DIR/crontab"\n'
# curl of the lines that a user pastes: both scripts, then as DOWNLOAD
SERVE = f"""case "$*" in
    *{RAW}/install.sh) exec cat "$FAKE_DIR/install.sh" ;;
    *{RAW}/uninstall.sh) exec cat "$FAKE_DIR/uninstall.sh" ;;
esac
""" + installing.DOWNLOAD


class Text(unittest.TestCase):
    def test_plain_ascii_with_the_line_to_paste_and_unix_line_ends(self):
        text = SCRIPT.read_bytes()
        self.assertEqual([], [byte for byte in text if byte > 127])
        self.assertNotIn(b"\r", text)
        self.assertIn(f"curl -fsSL {RAW}/uninstall.sh | sh\n".encode(), text)
        self.assertEqual(b"remove_cachewarmer", text.splitlines()[-1])

    def test_what_both_scripts_have_is_the_same(self):
        """Each script is loaded alone, so both have the ways to find the icon and to read a profile."""
        def function(path, name):
            return re.search(rf"^    {name}\(\) \{{.*?(^    \}}$|\}}$)", path.read_text(encoding="ascii"), re.S | re.M)[0]
        for name in ("say", "full", "profile_sets_it", "is_python", "is_tray", "trays"):
            with self.subTest(name):
                self.assertEqual(function(installing.SCRIPT, name), function(SCRIPT, name))
        own, other = (path.read_text(encoding="ascii") for path in (SCRIPT, installing.SCRIPT))
        for words in ("Set both or neither, then run this line again.'", "Run this line again without sudo, as the user who runs Prime.'",
                      "CacheWarmer's icon did not stop in 15 seconds. Choose Quit in its menu, then run this line again.",
                      LINES_LEFT_OUT, "note=$dir/cache_set_by_install", "config=${XDG_CONFIG_HOME:-$HOME/.config}",
                      "autostart=$config/autostart/cachewarmer-tray.desktop"):
            self.assertIn(words, own)
            self.assertIn(words, other)

    def test_what_it_says_where_the_thing_is_the_same_is_what_windows_says(self):
        own, other = (re.sub(r"\$\{?\w+\}?", "$", path.read_text(encoding="ascii")) for path in (SCRIPT, ROOT / "uninstall.ps1"))
        for words in (ABSENT, SWITCHED_OFF, *TASKS_LEFT_OUT, "CacheWarmer is removed.$", "Removal stopped: $",
                      " Your settings and the log are still in $: delete that folder if you do not want them."):
            self.assertIn(words, own)
            self.assertIn(words, other)


class Place(installing.Place):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for name, text in (("launchctl", LAUNCHCTL), ("systemctl", SYSTEMCTL), ("crontab", CRON), ("ps", "exit 1\n")):
            program(cls.stand_ins / name, text)
        if not GIT:                     # what only these stand-ins need
            (cls.tools / "ls").exists() or (cls.tools / "ls").symlink_to(shutil.which("ls"))

    def remove(self, **changes):
        return self.run_in(self.base, SCRIPT, **{"python": None, **changes})

    def install(self, shell="/bin/zsh", **changes):
        """With a yes, and an install.py that makes nothing."""
        done = self.run_in(self.base, **{"SHELL": shell, "PI_CACHE_RETENTION": None, "CACHEWARMER_ONE_HOUR": "yes", **changes})
        self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
        return done

    def testing(self):
        return {"CACHEWARMER_DIR": posix(self.target(self.base)), "CACHEWARMER_NO_START": "1"}

    def small(self, *names, note=None):
        """A folder with these files of an install and his own ones."""
        home = self.target(self.base)
        for name, text in {**dict.fromkeys(names or ("cachewarmer.py",), b"x"), **KEPT}.items():
            (home / name).parent.mkdir(parents=True, exist_ok=True)
            (home / name).write_bytes(text)
        if note is not None:
            (home / "cache_set_by_install").write_text(note, encoding="utf-8", newline="\n")
        return home

    def sentence(self):
        return (f"CacheWarmer is removed. Your settings and the log are still in {posix(self.target(self.base))}: delete that "
                "folder if you do not want them.")

    def says(self, done, *lines):
        self.assertEqual((0, list(lines)), (done.returncode, done.said.splitlines()))

    def removal_stopped(self, done, *words):
        self.assertNotEqual(0, done.returncode)
        self.assertTrue(done.last.startswith("Removal stopped: "), done.said)
        self.assertEqual(1, done.said.count("Removal stopped:"), done.said)
        for word in words:
            self.assertIn(word, done.last)

    def is_removed(self, kept=KEPT):
        """Only what is his is left, as it was."""
        home = self.target(self.base)
        self.assertEqual(kept, {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*") if path.is_file()})
        self.assertEqual({name.partition("/")[0] for name in kept}, set(os.listdir(home)))

    def profiles(self):
        """What is in the user's folder beside CacheWarmer's own and Prime."""
        home = self.home(self.base)
        return {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*")
                if path.is_file() and path.relative_to(home).parts[0] not in (".cachewarmer", ".local")}


class InBothShells(Place):
    def at_the_terminal(self, line, typed="", **changes):
        """The line pasted into a terminal whose `sh` is this shell."""
        program(self.base / "bin/sh", f'exec "{posix(self.exe)}" "$@"\n')
        program(self.base / "bin/curl", SERVE)
        shutil.copy(installing.Place.script.__func__(type(self), self.base), self.base / "install.sh")
        shutil.copy(SCRIPT, self.base / "uninstall.sh")
        (self.base / "nothing").touch()
        window = {}
        if GIT:
            hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
            window = {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": hidden}
        env = {"PI_CACHE_RETENTION": None, "CACHEWARMER_ZIP": None, "FAKE_ARCHIVE": posix(self.stub), "SHELL": "/bin/zsh", **changes}
        with installing.windows.AT_ONCE:
            done = subprocess.run([sys.executable, "-c", installing.TERMINAL, typed, str(self.base / "nothing"),
                                   str(self.base / "screen"), self.exe, "-c", line],
                                  env=self.environment(self.base, **env), cwd=self.base / "here", timeout=120, **window)
        said = (self.base / "screen").read_text(encoding="utf-8")
        self.assertEqual(0, done.returncode, said)
        return said.rstrip()

    def pasted(self):
        """The two lines as the README and the install page have them, the same for both systems."""
        readme, page = ((ROOT / name).read_text(encoding="utf-8") for name in ("README.md", "help/install.md"))
        for name, times in (("install", 2), ("uninstall", 1)):
            line = f"curl -fsSL {RAW}/{name}.sh | sh"
            self.assertEqual(times, page.count(f"\n    {line}\n"))
            self.assertEqual(name == "install", readme.count(f"\n```sh\n{line}\n```\n"))
            yield line

    def test_the_pasted_lines_install_update_and_remove(self):
        install, remove = self.pasted()
        profile = self.home(self.base) / ".zshrc"
        profile.write_bytes(b"alias a=b")
        said = self.at_the_terminal(install, "y\r")
        self.assertIn(QUESTION, said)
        self.assertTrue(said.endswith("INSTALL.PY"), said)
        self.assertEqual(b"alias a=b\n" + LINES, profile.read_bytes())
        home = self.small("cachewarmer.py", "tray.pyw", "assets/a.ico")          # what the stand-in did not copy
        said = self.at_the_terminal(install)
        self.assertIn("Updating CacheWarmer in ", said)
        self.assertNotIn(QUESTION, said)
        self.assertTrue((home / "venv/bin/python").exists())
        said = self.at_the_terminal(remove)
        self.assertIn("CacheWarmer is removed. ", said)
        self.assertTrue(said.endswith(NEW_TERMINAL), said)
        self.is_removed()
        self.assertEqual({".zshrc": b"alias a=b"}, self.profiles())
        self.assertTrue(self.at_the_terminal(remove).endswith(ABSENT))

    def test_the_pasted_lines_with_the_real_install_py(self):
        install, remove = self.pasted()
        self.installed()                     # its environment is a link: the packages are not brought once more
        home, real = self.target(self.base), {"python": installing.REAL, "DISPLAY": ":0", "FAKE_ARCHIVE": posix(self.release), **self.testing()}
        said = self.at_the_terminal(install, "y\r", **real)
        self.assertIn(LINES_LEFT_OUT, said)
        self.assertTrue(said.endswith("Left out: doctor"), said)
        doctor = "~/.cachewarmer/venv/bin/python ~/.cachewarmer/cachewarmer.py doctor"
        self.assertIn(f"\n    {doctor}\n", (ROOT / "help/install.md").read_text(encoding="utf-8"))
        self.assertIn("last check: none yet", self.at_the_terminal(f"{doctor} || :", python=installing.REAL))
        self.small("cachewarmer.py.new")
        self.assertIn("Updating CacheWarmer in ", self.at_the_terminal(install, "n\r", **real))
        self.assertEqual((ROOT / "cachewarmer.py").read_bytes(), (home / "cachewarmer.py").read_bytes())
        said = self.at_the_terminal(remove, **self.testing())
        for line in (*TASKS_LEFT_OUT, "CacheWarmer is removed. "):
            self.assertIn(line, said)
        self.assertNotIn(LINES_LEFT_OUT, said)
        self.is_removed()
        self.assertEqual({}, self.profiles())
        self.assertTrue((self.target(self.first) / "venv/bin/python").exists())

    def test_a_script_that_was_cut_does_nothing(self):
        self.small(*PROGRAM, note="")
        (self.home(self.base) / ".zshrc").write_bytes(LINES)
        text = SCRIPT.read_bytes()
        for size in (len(text) // 2, len(text) // 9, len(text) - 5):
            with self.subTest(size):
                cut = self.base / "cut.sh"
                cut.write_bytes(text[:size])
                for piped in (False, True):
                    self.assertEqual("", self.run_in(self.base, cut, piped, python=None).said)
        self.assertEqual({*PROGRAM, "cache_set_by_install", *(name.partition("/")[0] for name in KEPT)},
                         set(os.listdir(self.target(self.base))))
        self.assertEqual({".zshrc": LINES}, self.profiles())

    def test_a_timer_that_the_system_keeps(self):
        self.small(*PROGRAM, note="")
        for name in UNITS:
            program(self.home(self.base) / ".config" / name, "x\n")
        for refuses in ("disable", "stop"):
            self.removal_stopped(self.remove(FAKE_REFUSES=refuses), "(Failed: Access denied)", "run this line again")
            self.assertTrue((self.target(self.base) / "cachewarmer.py").exists())
            self.assertTrue((self.home(self.base) / ".config" / UNITS[1]).exists())
        self.says(self.remove(), self.sentence())
        self.is_removed()


class Cases(InBothShells):
    # ---- the schedule and the start at login ---------------------------------------------------------------------

    def agents(self):
        folder = self.home(self.base) / "Library/LaunchAgents"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "other.plist").write_bytes(b"his")
        for label in AGENTS:
            (folder / f"{label}.plist").touch()
            (self.base / f"loaded-{label}").touch()

    def test_the_agents_of_a_mac(self):
        for refuses in ("", "slow"):
            with self.subTest(refuses):
                self.small(*PROGRAM)
                self.agents()
                self.says(self.remove(FAKE_SYSTEM="Darwin", FAKE_REFUSES=refuses), self.sentence())
                self.assertEqual([f"bootout gui/1000/{label} 1" for label in AGENTS], installing.called(self.base))
                self.assertEqual({"Library/LaunchAgents/other.plist": b"his"}, self.profiles())
                self.is_removed()
                (self.base / "called").unlink()

    def test_an_agent_that_macos_keeps(self):
        program(self.base / "bin/sleep", "exit 0\n")
        for label, what in zip(AGENTS, ("the scheduled check", "the start at login")):
            with self.subTest(label):
                self.small(*PROGRAM)
                self.agents()
                done = self.remove(FAKE_SYSTEM="Darwin", FAKE_REFUSES=label)
                self.removal_stopped(done, f"macOS did not remove {what} (Boot-out failed: 5: Input/output error). Restart")
                self.assertIn(f"Library/LaunchAgents/{label}.plist", self.profiles())
                self.assertTrue((self.target(self.base) / "cachewarmer.py").exists())
                self.says(self.remove(FAKE_SYSTEM="Darwin"), self.sentence())
                self.is_removed()

    def test_the_timer_and_the_entry_of_linux_with_a_session_and_without(self):
        for session, folder in ((True, ".config"), (False, ".config"), (True, "xdg")):
            with self.subTest(session=session, folder=folder):
                self.small(*PROGRAM)
                for name in (*UNITS, "systemd/user/other.timer"):
                    program(self.home(self.base) / folder / name, "x\n")
                self.says(self.remove(FAKE_NO_SESSION="" if session else "1",
                                      XDG_CONFIG_HOME=f"{posix(self.home(self.base))}/xdg" if folder == "xdg" else None),
                          self.sentence())
                self.assertEqual([f"--user {call}" for call in (
                    "disable --now cachewarmer.timer 1", "stop cachewarmer.service 1", "daemon-reload 1")] if session else [],
                    installing.called(self.base))
                self.assertEqual({f"{folder}/systemd/user/other.timer"}, set(self.profiles()))
                shutil.rmtree(self.home(self.base) / folder)
                (self.base / "called").unlink(missing_ok=True)

    def test_each_part_alone_is_a_half_removed_install(self):
        home = self.home(self.base)
        for name in (*UNITS, "Library/LaunchAgents/com.cachewarmer.tray.plist"):
            with self.subTest(name):
                file = home / ("" if name.startswith("Library") else ".config") / name
                program(file, "x\n")
                self.says(self.remove(FAKE_SYSTEM="Darwin" if name.startswith("Library") else "Linux"), "CacheWarmer is removed.")
                self.assertFalse(file.exists())
        for name in ("compact_check.py", "cachewarmer.py.new", "assets/a.ico", "venv/pyvenv.cfg", "python/cpython/bin/python3",
                     "old_venv_told", "cache_set_by_install.old"):
            with self.subTest(name):
                self.small(name)
                self.says(self.remove(), self.sentence())
                self.is_removed()

    def test_a_crontab_line_and_an_environment_made_by_hand_are_named_and_left(self):
        old = program(self.home(self.base) / ".cachewarmer-venv/bin/python", "exit 0\n")
        crontab = self.base / "crontab"
        crontab.write_text("0 1 * * * mine\n" + CRON_LINE)
        self.small()
        self.says(self.remove(), self.sentence(), CRONTAB,
                  f"{posix(old.parent.parent)}, the environment of an install by hand, is left. You may delete that folder.")
        self.assertTrue(old.exists())
        self.says(self.remove(), ABSENT, CRONTAB)
        self.assertEqual("0 1 * * * mine\n" + CRON_LINE, crontab.read_text())
        crontab.write_text("# " + CRON_LINE)
        self.says(self.remove(), ABSENT)

    # ---- the folder ----------------------------------------------------------------------------------------------

    def test_only_what_is_his_stays_and_no_python_is_needed(self):
        for command in ("python", "python3"):
            self.assertIsNone(shutil.which(command, path=self.environment(self.base, python=None)["PATH"]))
        self.small(*PROGRAM, "tray.pyw.new", "assets/a.ico", "__pycache__/x.pyc", "venv/bin/python", "python/cpython/bin/python3",
                   "old_venv_told", note="")
        self.says(self.remove(), self.sentence())
        self.is_removed()
        self.says(self.remove(), ABSENT)
        self.is_removed()

    def test_a_link_goes_and_what_it_leads_to_stays(self):
        home, other = self.small(), self.base / "other"
        (other / "in").mkdir(parents=True)
        (other / "in/file").write_bytes(b"kept")
        if GIT:
            subprocess.run(f'cmd /c mklink /J "{home / "venv"}" "{other}"', check=True, stdin=subprocess.DEVNULL, capture_output=True)
        else:
            (home / "venv").symlink_to(other)
        self.says(self.remove(), self.sentence())
        self.assertFalse(os.path.lexists(home / "venv"))
        self.is_removed()
        self.assertEqual(b"kept", (other / "in/file").read_bytes())

    def test_a_file_that_cannot_be_removed(self):
        self.small(*PROGRAM, note="")
        real = posix(shutil.which("rm", path=str(self.tools)))
        rm = program(self.base / "bin/rm", f'case "$*" in *tray.pyw) echo "rm: $2: Permission denied" >&2; exit 1 ;; esac\nexec "{real}" "$@"\n')
        program(self.base / "bin/sleep", "exit 0\n")
        self.removal_stopped(self.remove(), "/tray.pyw: Permission denied). See that you may write")
        self.assertTrue((self.target(self.base) / "cache_set_by_install").exists())
        rm.unlink()
        self.says(self.remove(), self.sentence())
        self.is_removed()

    def test_nothing_installed(self):
        for system in ("Linux", "Darwin"):
            self.says(self.remove(FAKE_SYSTEM=system), ABSENT)
        self.assertEqual([".local"], os.listdir(self.home(self.base)))
        self.assertEqual([], installing.called(self.base))
        self.assertEqual([], os.listdir(self.base / "temp") + os.listdir(self.base / "here"))

    def test_an_empty_folder_goes_too(self):
        (self.target(self.base) / "assets").mkdir(parents=True)
        self.says(self.remove(), "CacheWarmer is removed.")
        self.assertEqual([".local"], os.listdir(self.home(self.base)))

    def test_the_icon_of_this_folder_alone_is_ended(self):
        process = installing.InDash.process
        home = self.small(*PROGRAM)
        other = process(self, self.base / "other/.cachewarmer/tray.pyw")[0]
        icon, _ = process(self, home / "tray.pyw")
        self.says(self.remove(), self.sentence())
        icon.wait(10)
        self.assertIsNone(other.poll())
        self.is_removed()

    # ---- the profiles --------------------------------------------------------------------------------------------

    def off(self, done):
        self.assertEqual((0, [SWITCHED_OFF, NEW_TERMINAL]), (done.returncode, done.said.splitlines()[-2:]), done.said)

    def test_install_update_and_removal_leave_the_profile_to_the_byte(self):
        profile = self.home(self.base) / ".zshrc"
        for before in (b"a=1\r\n\xff b\n", b"a=1\n\xffb", None):
            with self.subTest(before):
                before is None or profile.write_bytes(before)
                self.install()
                before is None or self.install()
                self.assertIn(LINES, profile.read_bytes())
                self.off(self.remove())
                self.assertEqual({} if before is None else {".zshrc": before}, self.profiles())
                self.assertFalse(self.target(self.base).exists())
                profile.unlink(missing_ok=True)

    def test_an_install_after_it(self):
        self.install()
        self.off(self.remove())
        done = self.install(PI_CACHE_RETENTION="long")
        self.assertIn("no line that sets it was found in ", done.said)
        self.assertEqual({}, self.profiles())
        done = self.run_in(self.base, SHELL="/bin/zsh", PI_CACHE_RETENTION=None)
        self.assertIn(QUESTION, done.said)

    def test_a_profile_that_is_a_link_stays_one(self):
        home = self.home(self.base)
        real = home / "dot files/zshrc"
        real.parent.mkdir()
        # by way of a second link, and with Git's own kind, as in test_install_sh.py
        make = program(self.base / "link.sh", 'cd "$HOME" && ln -s "../zshrc" "dot files/more/z" && ln -s "dot files/more/z" .zshrc '
                                              '&& [ -L .zshrc ]\n')
        (real.parent / "more").mkdir()
        real.write_bytes(b"mine")
        if self.run_in(self.base, make, MSYS="winsymlinks:sys").returncode:
            self.skipTest("this computer makes no links")
        look = program(self.base / "look.sh", 'cd "$HOME" && [ -L .zshrc ] && [ -L "dot files/more/z" ] && echo link\n')
        for before in (b"mine", b"mine\n"):
            real.write_bytes(before)
            self.install()
            self.assertIn(LINES, real.read_bytes())
            self.off(self.remove())
            self.assertEqual(before, real.read_bytes())
            self.assertEqual("link", self.run_in(self.base, look).last)
        # what the link leads to was not there: it is emptied, not taken away
        real.unlink()
        self.install()
        self.off(self.remove())
        self.assertEqual(b"", real.read_bytes())
        self.assertEqual({"zshrc", "more"}, set(os.listdir(real.parent)))

    def test_two_shells_and_a_file_that_the_note_does_not_name(self):
        home = self.home(self.base)
        (home / ".zshrc").write_bytes(b"mine")
        self.install("/bin/bash")
        self.install("/bin/zsh")
        self.assertEqual({".bashrc", ".zshrc"}, set(self.profiles()))
        self.off(self.remove())
        self.assertEqual({".zshrc": b"mine"}, self.profiles())
        self.install("/bin/zsh")
        (home / ".bashrc").write_bytes(b"b\n" + LINES)
        self.off(self.remove())
        self.assertEqual({".zshrc": b"mine", ".bashrc": b"b\n"}, self.profiles())

    def test_the_lines_alone_in_each_file_it_could_have_chosen(self):
        home, zdot = self.home(self.base), self.base / "zdot"
        zdot.mkdir()
        for name in (".zshrc", ".bashrc", ".bash_profile", ".bash_login", ".profile"):
            (home / name).write_bytes(b"a\n" + LINES)
        (zdot / ".zshrc").write_bytes(LINES)
        self.says(self.remove(ZDOTDIR=posix(zdot)), "CacheWarmer is removed.", SWITCHED_OFF, NEW_TERMINAL)
        self.assertEqual({b"a\n"}, set(self.profiles().values()))
        self.assertEqual(b"", (zdot / ".zshrc").read_bytes())
        self.says(self.remove(ZDOTDIR=posix(zdot)), ABSENT)

    def test_lines_below_ours_are_kept(self):
        profile = self.home(self.base) / ".zshrc"
        profile.write_bytes(b"alias a=b")
        self.install()
        profile.write_bytes(profile.read_bytes() + b"echo x\n")
        self.off(self.remove())
        self.assertEqual(b"alias a=b\necho x\n", profile.read_bytes())
        for was, before, below in (("absent", b"", b"echo x"), ("no line end", b"alias a=b\n", b"\n"),
                                   ("whole", b"alias a=b\n", b"echo x\n")):
            with self.subTest(was):
                self.small(note=f"{was}\n{posix(profile)}\n")
                profile.write_bytes(before + LINES + below)
                self.off(self.remove())
                self.assertEqual(before + below, profile.read_bytes())

    def test_the_lines_twice_or_without_their_last_line_end_or_with_his_own_above(self):
        profile = self.home(self.base) / ".zshrc"
        note = f"no line end\n{posix(profile)}\n"
        for text, left in ((b"a\n" + LINES + b"b\n" + LINES + LINES, b"a\nb"), (b"a\n" + LINES[:-1], b"a"),
                           (b"\n\n" + LINES, b"\n"), (LINES, b"")):
            with self.subTest(text):
                self.small(note=note)
                profile.write_bytes(text)
                self.off(self.remove())
                self.assertEqual({".zshrc": left}, self.profiles())

    def test_a_line_of_his_own_stays(self):
        profile = self.home(self.base) / ".zshrc"
        for text in (f"a\n{EXPORT}\n", f'{COMMENT}\n{EXPORT[:-4]}"long"\n', f"{COMMENT}\n\n{EXPORT}\n", f"{COMMENT}\r\n{EXPORT}\r\n",
                     f"{COMMENT}\n  {EXPORT}", f"{EXPORT}\n{COMMENT}\n", f"{COMMENT}\n{EXPORT} # mine\n"):
            with self.subTest(text):
                self.small(note=f"whole\n{posix(profile)}\n")
                profile.write_bytes(text.encode())
                self.says(self.remove(), self.sentence())
                self.assertEqual({".zshrc": text.encode()}, self.profiles())
        own = 'export PI_CACHE_RETENTION="long"\n'.encode()          # below ours: those go, and the cache stays on
        profile.write_bytes(LINES + own)
        self.says(self.remove(), "CacheWarmer is removed. Your settings and the log are still in "
                  f"{posix(self.target(self.base))}: delete that folder if you do not want them.")
        self.assertEqual({".zshrc": own}, self.profiles())

    def test_a_line_of_his_own_in_another_file_keeps_the_cache_on(self):
        home, zdot, own = self.home(self.base), self.base / "zdot", f"{EXPORT}\n".encode()
        zdot.mkdir()
        for ours, file in ((".zshrc", home / ".zshenv"), (".zshrc", home / ".zprofile"), (".zshrc", home / ".zlogin"),
                           (".zshrc", zdot / ".zshenv"), (".bashrc", home / ".zshrc"), (".zshrc", home / ".profile")):
            with self.subTest(ours, file=file):
                (home / ours).write_bytes(LINES)
                file.write_bytes(own)
                self.says(self.remove(ZDOTDIR=posix(zdot) if file.parent == zdot else None), "CacheWarmer is removed.")
                self.assertEqual((b"", own), ((home / ours).read_bytes(), file.read_bytes()))
            file.unlink()
        (home / ".zshrc").write_bytes(LINES)
        (home / ".zshenv").write_bytes(b"# " + own)
        self.off(self.remove())

    def test_a_profile_that_cannot_be_written_is_whole_and_the_next_run_finishes(self):
        home, profile = self.small(*PROGRAM), self.home(self.base) / ".zshrc"
        text = b"a=1\n" + LINES + b"b=2\n"
        real = {name: posix(shutil.which(name, path=str(self.tools))) for name in ("head", "mv", "mktemp")}
        for name, instead in (("head", 'case "$1" in -c) shift; "$real" -c 3; exit 0 ;; esac'), ("mv", "exit 1"), ("mktemp", "exit 1")):
            with self.subTest(name):
                self.small(*PROGRAM, note=f"whole\n{posix(profile)}\n")
                profile.write_bytes(text)
                broken = program(self.base / "bin" / name, f'real="{real[name]}"\n{instead}\nexec "$real" "$@"\n')
                self.removal_stopped(self.remove(), f"{posix(profile)} could not be written", "run this line again")
                self.assertEqual({".zshrc": text}, self.profiles())
                self.assertTrue((home / "cache_set_by_install").exists())
                broken.unlink()
                self.off(self.remove())
                self.assertEqual({".zshrc": b"a=1\nb=2\n"}, self.profiles())
                self.is_removed()

    @unittest.skipIf(GIT, "Windows has no such rights")
    def test_the_rights_of_a_profile_stay(self):
        profile = self.home(self.base) / ".zshrc"
        for rights in (0o600, 0o644, 0o755):
            profile.write_bytes(b"a\n" + LINES)
            profile.chmod(rights)
            self.off(self.remove())
            self.assertEqual((b"a\n", rights), (profile.read_bytes(), profile.stat().st_mode & 0o777))

    # ---- the test variables, and what stops it before it begins ------------------------------------------------

    def test_with_the_test_variables_nothing_outside_the_folder_is_touched(self):
        home = self.home(self.base)
        for system in ("Linux", "Darwin"):
            for lines in (True, False):
                with self.subTest(system, lines=lines):
                    self.small(*PROGRAM, "venv/x", note="")
                    self.agents()
                    for name in UNITS:
                        program(home / ".config" / name, "x\n")
                    (home / ".bashrc").write_bytes(LINES if lines else b"a\n")
                    before = self.profiles()
                    self.says(self.remove(FAKE_SYSTEM=system, **self.testing()), *TASKS_LEFT_OUT,
                              *([LINES_LEFT_OUT] if lines else []), self.sentence())
                    self.assertEqual(before, self.profiles())
                    self.assertEqual([], installing.called(self.base))
                    self.is_removed()
                    self.says(self.remove(FAKE_SYSTEM=system, **self.testing()), ABSENT)

    def test_what_stops_it_before_it_begins(self):
        self.small(*PROGRAM)
        for changes, words in (({"CACHEWARMER_DIR": "/nowhere"}, "CACHEWARMER_NO_START"), ({"CACHEWARMER_NO_START": "1"}, "CACHEWARMER_DIR"),
                               ({"FAKE_ID": "0"}, "not for root"), ({"FAKE_SYSTEM": "FreeBSD"}, "FreeBSD"),
                               ({"FAKE_SYSTEM": "MINGW64_NT-10.0"}, "uninstall.ps1 | iex")):
            with self.subTest(changes):
                self.removal_stopped(self.remove(**changes), words)
                self.assertTrue((self.target(self.base) / "cachewarmer.py").exists())

    def test_ctrl_c_and_the_same_line_again(self):
        self.small(*PROGRAM, note=f"absent\n{posix(self.home(self.base))}/.zshrc\n")
        profile = self.home(self.base) / ".zshrc"
        profile.write_bytes(b"a\n" + LINES)
        mv = program(self.base / "bin/mv", "kill -INT 0\nsleep 5\n")
        self.removal_stopped(self.remove(), "it was interrupted")
        self.assertEqual({".zshrc": b"a\n" + LINES}, self.profiles())
        mv.unlink()
        self.off(self.remove())
        self.assertEqual({".zshrc": b"a\n"}, self.profiles())
        self.is_removed()


@unittest.skipUnless(shell_of("dash"), "no dash here (on Windows: Git's)")
class InDash(Cases, unittest.TestCase):
    shell = "dash"


@unittest.skipUnless(shell_of("sh"), "no sh here (on Windows: Git's)")
class InSh(InBothShells, unittest.TestCase):
    shell = "sh"


if __name__ == "__main__":
    unittest.main()
