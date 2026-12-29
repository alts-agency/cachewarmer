"""install.sh as a user runs it: by dash and by the sh of Git on Windows, with a PATH of the test's own that leads to
stand-ins for what a Mac or a Linux computer has. A run with the real install.py has both test variables: that Python is a
Windows one, and without them it would make real scheduled tasks. A run without them has an install.py that only writes
down what it was given. It has no CACHEWARMER_NO_START, so it may write a shell profile: HOME is a folder of the test, and
the 1-hour cache is on beforehand but where the test is about it. One environment for each shell is real; in all else a
Python that answers at once takes its place. The cases run side by side, as those of test_install_ps1.py."""
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

import test_install_ps1 as windows
from test_install_ps1 import NO_PRIME, NOT_WARM, PROGRAM, QUESTION, ROOT, STOPPED, load_tests   # noqa: F401  (side by side)

SCRIPT = ROOT / "install.sh"
SYSTEMS_PLACES = ("/usr/bin", "/opt/homebrew/bin", "/usr/local/bin", "/Library/Frameworks")
# where Git for Windows has its shells; git itself is in Git/cmd or in Git/mingw64/bin
GIT = next((folder / "usr/bin" for folder in Path(shutil.which("git") or "none").resolve().parents
            if (folder / "usr/bin/sh.exe").exists()), Path("none")) if sys.platform == "win32" else None
TOOLS = ("sh", "dash", "cat", "cp", "cut", "dd", "dirname", "env", "grep", "head", "id", "ln", "mkdir", "mktemp", "mv", "readlink",
         "rm", "rmdir", "sed", "sleep", "sort", "tail", "touch", "tr", "uname", "wc")
PYTHON_ORG = "https://www.python.org/downloads/"
APT = "sudo apt install python3-venv python3-tk"
UV = "`curl -LsSf https://astral.sh/uv/install.sh | sh`"
EXPORT = "export PI_CACHE_RETENTION=long"
LINES = f"# CacheWarmer: the 1-hour cache of Prime\n{EXPORT}\n".encode()
RESTART = ("Sessions already open stay on the 5-minute cache. Restart the computer when it suits you, then every new session is "
           "on the 1-hour cache.")
LINES_LEFT_OUT = "Left out: the two lines in the shell profile"
# It writes down its arguments and its environment, and says one line.
INSTALLER = """import json, os, sys
with open(os.path.join(os.environ["FAKE_DIR"], "installer.json"), "w") as file:
    json.dump({"arguments": sys.argv[1:], "environment": dict(os.environ)}, file)
print("INSTALL.PY")
"""
# A Python of a Mac or of Linux, which is the real one here. A Windows one makes Scripts and no bin, and reads /c/ as a
# folder of its drive: Git's sh writes such a path anew for it, but none with an apostrophe. The switch that shows an
# environment the packages of the system is noted and left out: this computer may have the real pystray.
REAL = """#!/bin/sh
native() { printf '%s\\n' "$1" | sed 's|^\\(--[a-z]*=\\)\\{0,1\\}/\\([a-z]\\)/|\\1\\2:/|'; }
own=${0%/*}/../Scripts/python.exe
[ -e "$own" ] || own=$REAL_PYTHON
if [ -n "$SystemRoot$SYSTEMROOT" ]; then
    for word; do
        shift
        case $word in
            /[a-z]/* | --*=/[a-z]/*) word=$(native "$word") ;;
        esac
        set -- "$@" "$word"
    done
    [ -z "$CACHEWARMER_DIR" ] || export CACHEWARMER_DIR="$(native "$CACHEWARMER_DIR")"
fi
case "$*" in
    *"-m venv"*)
        for last; do :; done
        echo "venv $*" >>"$FAKE_DIR/called"
        "$own" -I -m venv --clear "$last" || exit
        [ -e "$last/bin/python" ] || { mkdir "$last/bin" && cp "$0" "$last/bin/python"; } ;;
    *) exec "$own" "$@" ;;
esac
"""
# The same for a case that is not about Python: an environment is a copy of this file, and every package is there.
QUICK = """#!/bin/sh
case "$*" in
    *"-m venv"*)
        for last; do :; done
        echo "venv $*" >>"$FAKE_DIR/called"
        shown=false
        case "$*" in *--system-site-packages*) shown=true ;; esac
        rm -rf "$last" && mkdir -p "$last/bin" && cp "$0" "$last/bin/python" &&
            printf 'home = %s\\ninclude-system-site-packages = %s\\n' "${0%/*}" "$shown" >"$last/pyvenv.cfg" &&
            { [ "$shown" = false ] || [ ! -e "${0%/*}/gi" ] || cp "${0%/*}/gi" "$last/bin/gi"; } ;;
    *"-m pip"*) echo "pip $*" >>"$FAKE_DIR/called" ;;
    *" gi; sys."*) [ -e "${0%/*}/gi" ] ;;
    *tkinter*) [ "$3" != "${3#*ensurepip}" ] || exit 0; exit "${FAKE_NO_TKINTER:-0}" ;;
    *look.py*) ;;
    *) exec "$REAL_PYTHON" "$@" ;;
esac
"""
# uv, one of those that also put a python3.12 where the user's own programs are.
BRINGS = """echo "uv $*, into $UV_PYTHON_INSTALL_DIR" >>"$FAKE_DIR/called"
echo half >"$TMPDIR/half"
own=${UV_PYTHON_BIN_DIR:-$HOME/.local/bin}
mkdir -p "$UV_PYTHON_INSTALL_DIR/cpython-3.12-here/bin" "$own"
cp "$FAKE_DIR/brought" "$UV_PYTHON_INSTALL_DIR/cpython-3.12-here/bin/python3"
cp "$FAKE_DIR/brought" "$own/python3.12"
"""
# A stand-in for a running icon: an sh under the name of a Python, with this as its script. It says its process id, waits
# for the test's end and writes down when it is ended.
TRAY = """echo $$
trap 'echo "ended $0" >>"$FAKE_DIR/called"; exit' TERM
read -r end
"""
# curl: the answer of GitHub, then the archive.
DOWNLOAD = """case "$*" in
    *releases/latest*) printf '{"tag_name": "v1", "tarball_url": "https://api.github.com/the/tarball"}' >"$3" ;;
    *) cp "$FAKE_ARCHIVE" "$3" ;;
esac
"""

# Runs a command in a terminal of its own, with a file as its input as `curl | sh` has a pipe there, types what it is told
# to and writes what the screen then shows into a file: the command itself must have the terminal as its output. On Windows
# this program must be started with a console of its own.
TERMINAL = """import os, subprocess, sys
typed, script, screen, *command = sys.argv[1:]
if sys.platform == "win32":
    import ctypes, msvcrt
    from ctypes import wintypes
    class Key(ctypes.Structure):
        _fields_ = [("type", wintypes.WORD), ("down", wintypes.BOOL), ("repeat", wintypes.WORD), ("code", wintypes.WORD),
                    ("scan", wintypes.WORD), ("letter", wintypes.WCHAR), ("state", wintypes.DWORD)]
    kernel, count = ctypes.windll.kernel32, wintypes.DWORD()
    keys = [Key(1, down, 1, 13 if letter == "\\r" else 0, 0, letter, 0) for letter in typed for down in (1, 0)]
    put, shown = os.open("CONIN$", os.O_RDWR), os.open("CONOUT$", os.O_RDWR)
    with open(script, "rb") as text:
        output = wintypes.HANDLE(msvcrt.get_osfhandle(shown))
        kernel.SetConsoleScreenBufferSize(output, wintypes._COORD(200, 300))
        assert kernel.WriteConsoleInputW(wintypes.HANDLE(msvcrt.get_osfhandle(put)), (Key * len(keys))(*keys),
                                         len(keys), ctypes.byref(count))
        code = subprocess.run(command, stdin=text, stdout=shown, stderr=shown, timeout=100).returncode
        said = ctypes.create_unicode_buffer(200 * 300 + 1)
        assert kernel.ReadConsoleOutputCharacterW(output, said, 200 * 300, wintypes._COORD(0, 0), ctypes.byref(count))
    said = said.value
else:
    import fcntl, pty, termios
    ours, theirs = pty.openpty()
    with open(script, "rb") as text:
        running = subprocess.Popen(command, stdin=text, stdout=theirs, stderr=theirs, start_new_session=True,
                                   preexec_fn=lambda: fcntl.ioctl(1, termios.TIOCSCTTY, 0))
    os.close(theirs)
    os.write(ours, typed.encode())
    said = b""
    try:
        while more := os.read(ours, 4096):
            said += more
    except OSError:                 # its end, on Linux
        pass
    said, code = said.decode(errors="replace"), running.wait(100)
with open(screen, "w", encoding="utf-8") as file:
    file.write(said)
sys.exit(code)
"""


def shell_of(name):
    path = GIT / f"{name}.exe" if GIT else shutil.which(name)
    return str(path) if path and Path(path).exists() else None


def posix(path):
    """As a shell names it: on Windows /c/... for C:\\..."""
    path = Path(path).absolute()
    return f"/{path.drive[0].lower()}{path.as_posix()[2:]}" if path.drive else str(path)


def archive(path, leave_out=(), **instead):
    """What `windows.release` makes, as a .tar.gz where the name says so."""
    if path.suffix == ".zip":
        return windows.release(path, leave_out, **instead)
    made = windows.release(path.with_name(path.name + ".zip"), leave_out, **instead)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        with zipfile.ZipFile(made) as zipped:
            zipped.extractall(folder)
        with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as tar:
            tar.add(Path(folder) / "cachewarmer-1", "cachewarmer-1")
    made.unlink()
    return path


def program(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.startswith("#!") else "#!/bin/sh\n" + text, encoding="ascii", newline="\n")
    path.chmod(0o755)
    return path


def called(base):
    return (base / "called").read_text().splitlines() if (base / "called").exists() else []


class Text(unittest.TestCase):
    def test_plain_ascii_with_the_line_to_paste_and_unix_line_ends(self):
        text = SCRIPT.read_bytes()
        self.assertEqual([], [byte for byte in text if byte > 127])
        self.assertNotIn(b"\r", text)
        self.assertIn(b"curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.sh | sh\n", text)
        self.assertEqual(b"install_cachewarmer", text.splitlines()[-1])

    def test_only_scripts_for_sh_get_an_attribute(self):
        lines = subprocess.run(["git", "ls-files", "--eol", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                               capture_output=True, text=True).stdout.splitlines()
        if not lines:
            self.skipTest("not a git repository")
        for line in lines:
            about, name = line.split("\t")
            self.assertEqual(name.endswith(".sh"), "eol=lf" in about, line)
            self.assertTrue(name.endswith(".sh") or about.rstrip().endswith("attr/"), line)

    def test_what_it_says_where_the_thing_is_the_same_is_what_windows_says(self):
        own, other = (re.sub(r"\$\w+|\$\([^)]*\)", "$", path.read_text(encoding="ascii"))
                      for path in (SCRIPT, windows.SCRIPT))
        for words in (NO_PRIME, f'"{QUESTION} "', NOT_WARM, "Downloading CacheWarmer from GitHub ...", "Making CacheWarmer's own Python environment in $",
                      "the packages it needs ...", "and no program is there. Set it to the full path of prime-agent",
                      "is not CacheWarmer: its program files are not in it. Run this line again.",
                      "are for tests and go together. Set both or neither, then run this line again.",
                      "No Python 3.12 or newer with tkinter found. Installing Python 3.12 for your account with ",
                      "CacheWarmer's icon did not stop in 15 seconds. Choose Quit in its menu, then run this line again.", STOPPED,
                      "though pip reported no error. See that this computer is online$, then run this line again."):
            self.assertIn(words, own)
            self.assertIn(words, other)


class Place:
    """The folders of a test, the script run in them, and what such a run must leave."""
    shell = ""

    @classmethod
    def setUpClass(cls):
        cls.exe = shell_of(cls.shell)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        cls.addClassCleanup(temp.cleanup)
        cls.shared = Path(temp.name)
        cls.wheels = cls.shared / "wheels"
        cls.wheels.mkdir()
        # as the real one does on a computer without a screen
        windows.wheel(cls.wheels, "pystray", "0.19.5", "pystray", "raise ValueError('Namespace Gtk not available')\n")
        windows.wheel(cls.wheels, "pillow", "13.0.0", "PIL")
        cls.release = archive(cls.shared / "release.tar.gz")
        cls.stub = archive(cls.shared / "stub.tar.gz", install=INSTALLER)
        cls.stand_ins = cls.shared / "bin"
        program(cls.stand_ins / "uname", 'echo "${FAKE_SYSTEM:-Linux}"\n')
        program(cls.stand_ins / "id", 'echo "${FAKE_ID:-1000}"\n')
        for name in ("curl", "launchctl", "systemctl", "crontab"):
            program(cls.stand_ins / name, f'echo "{name} $*" >>"$FAKE_DIR/called"\nexit 1\n')
        cls.tools = GIT
        if not GIT:                      # a folder of its own: /usr/bin has a Python
            cls.tools = cls.shared / "tools"
            cls.tools.mkdir()
            for name in TOOLS + ("chmod",):
                if found := shutil.which(name):
                    (cls.tools / name).symlink_to(found)
        cls.first, cls.done, cls.installing = cls.new_place(cls.shared / "first"), None, threading.Lock()

    @classmethod
    def new_place(cls, base):
        for name in ("temp", "bin", "here", "fixed"):
            (base / name).mkdir(parents=True)
        program(cls.home(base) / ".local/bin/prime-agent", "exit 0\n")
        return base

    @staticmethod
    def home(base):
        return base / "Ann O'Neil"

    @classmethod
    def target(cls, base):
        return cls.home(base) / ".cachewarmer"

    @classmethod
    def environment(cls, base, python=QUICK, **changes):
        if python:
            program(base / "bin/python3", python)
        kept = ("SystemRoot", "SystemDrive", "ComSpec", "PATHEXT", "windir", "OS", "NUMBER_OF_PROCESSORS")
        env = {name: os.environ[name] for name in kept if name in os.environ}
        env.update(PATH=os.pathsep.join(map(str, (base / "bin", cls.stand_ins, cls.tools))), HOME=posix(cls.home(base)),
                   USERPROFILE=str(cls.home(base)), TMPDIR=posix(base / "temp"), TEMP=str(base / "temp"),
                   TMP=str(base / "temp"), PIP_NO_INDEX="1", PIP_FIND_LINKS=cls.wheels.as_uri(),
                   REAL_PYTHON=posix(sys.executable), FAKE_DIR=posix(base), CACHEWARMER_ZIP=posix(cls.stub),
                   PI_CACHE_RETENTION="long", SHELL="/bin/sh")          # a bash without it takes the account's
        env.update(changes)
        return {name: value for name, value in env.items() if value is not None}

    @classmethod
    def script(cls, base):
        """The real file, or where this computer's own Python would be found a copy that looks in the test's folder."""
        if GIT:
            return SCRIPT
        return cls.with_fixed_places(base)

    @staticmethod
    def with_fixed_places(base):
        text = SCRIPT.read_text(encoding="ascii")
        for place in SYSTEMS_PLACES:
            text = re.sub(re.escape(place) + r"(?=[/ ;\n])", f'"$FAKE_DIR"/fixed{place}', text)
        return program(base / "script.sh", text)

    @classmethod
    def run_in(cls, base, script=None, piped=False, **changes):
        script = script or cls.script(base)
        with windows.AT_ONCE:
            done = subprocess.run([cls.exe, *([] if piped else [posix(script)])], env=cls.environment(base, **changes),
                                  cwd=base / "here",
                                  input=script.read_bytes() if piped else b"", stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, timeout=120, start_new_session=True)
        done.said = done.stdout.decode(errors="replace").replace("\r\n", "\n")
        done.last = done.said.rstrip("\n").rpartition("\n")[2]
        return done

    @classmethod
    def for_tests(cls, base):
        """The variables of a run with the real install.py."""
        return {"CACHEWARMER_DIR": posix(cls.target(base)), "CACHEWARMER_NO_START": "1",
                "CACHEWARMER_ZIP": posix(cls.release)}

    @classmethod
    def first_install(cls):
        with cls.installing:
            cls.done = cls.done or cls.run_in(cls.first, python=REAL, DISPLAY=":0", **cls.for_tests(cls.first))
        return cls.done

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.base = self.new_place(Path(temp.name) / "own")

    def installed(self):
        """An installed CacheWarmer with the first install's environment, by a link: a test leaves that as it is."""
        self.first_install()
        first, home = self.target(self.first), self.target(self.base)
        shutil.copytree(first, home, ignore=shutil.ignore_patterns("venv"))
        self.link(first / "venv", home / "venv")
        return home

    def link(self, source, link):
        if not GIT:
            link.symlink_to(source)
            return
        subprocess.run(f'cmd /c mklink /J "{link}" "{source}"', check=True, stdin=subprocess.DEVNULL, capture_output=True)
        # before the folder it is in is deleted; what removes CacheWarmer took it away already
        self.addCleanup(lambda: os.path.lexists(link) and os.rmdir(link))

    def installer(self, base=None):
        return json.loads(((base or self.base) / "installer.json").read_text())

    def stopped(self, done, *words):
        """One last sentence says it, with these words in it, and nothing is left behind."""
        self.assertNotEqual(0, done.returncode)
        self.assertTrue(done.last.startswith("Install stopped: "), (done.returncode, done.said))
        self.assertEqual(1, done.said.count("Install stopped:"), done.said)
        self.assertNotIn("Traceback", done.said)
        for word in words:
            self.assertIn(word, done.last)
        self.assertEqual([], os.listdir(self.base / "temp"))

    def nothing_written(self):
        self.assertFalse(self.target(self.base).exists())
        for empty in ("temp", "here"):
            self.assertEqual([], os.listdir(self.base / empty))


class InBothShells(Place):
    def test_it_installs_into_a_folder_with_a_space_and_an_apostrophe(self):
        done, home = self.first_install(), self.target(self.first)
        self.assertEqual(0, done.returncode, done.said)
        self.assertTrue(done.said.startswith(f"Using {posix(self.release)} ...\nInstalling CacheWarmer in {posix(home)} ...\n"
                                             f"Making CacheWarmer's own Python environment in {posix(home)}/venv ...\n"
                                             "Installing the packages it needs ...\n"), done.said)
        self.assertEqual([f"Left out: {part}" for part in ("the scheduled tasks", "the start at login", "the tray",
                                                           "the first check", "doctor")], done.said.splitlines()[4:])
        for name in ("cachewarmer.py", "tray.pyw", "assets/cachewarmer.ico"):
            self.assertEqual((ROOT / name).read_bytes(), (home / name).read_bytes())
        self.assertEqual({".cachewarmer", ".local"}, set(os.listdir(self.home(self.first))))
        self.assertEqual(["bin"], os.listdir(self.home(self.first) / ".local"))
        for empty in ("temp", "here"):
            self.assertEqual([], os.listdir(self.first / empty))
        self.assertEqual(1, len(called(self.first)))
        self.assertIn("--clear --system-site-packages", called(self.first)[0])       # else the icon has no `gi`
        folder = "Lib" if GIT else f"lib/python3.{sys.version_info[1]}"
        self.assertIn("ValueError", (home / "venv" / folder / "site-packages/pystray/__init__.py").read_text())

    def test_through_the_input_as_curl_gives_it(self):
        done = self.run_in(self.base, piped=True, DISPLAY=":0")
        self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
        self.assertEqual(["--tray", "--prove"], self.installer()["arguments"])
        self.assertTrue((self.target(self.base) / "venv/bin/python").exists())

    def test_a_script_that_was_cut_does_nothing(self):
        text = self.script(self.base).read_bytes()
        for size in (len(text) // 2, len(text) // 9, len(text) - 5):
            with self.subTest(size):
                cut = self.base / "cut.sh"
                cut.write_bytes(text[:size])
                for piped in (False, True):
                    self.assertEqual("", self.run_in(self.base, cut, piped).said)
                self.nothing_written()
                self.assertEqual([], called(self.base))

    def in_a_terminal(self, typed, **changes):
        """The script as `curl | sh` runs it in a window, with these keys. Gives the exit code and the whole screen."""
        window = {}
        if GIT:
            hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
            window = {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": hidden}
        screen = self.base / "screen"
        with windows.AT_ONCE:
            done = subprocess.run([sys.executable, "-c", TERMINAL, typed, str(self.script(self.base)), str(screen), self.exe],
                                  env=self.environment(self.base, **{"PI_CACHE_RETENTION": None, **changes}),
                                  cwd=self.base / "here", timeout=120, **window)
        return done.returncode, screen.read_text(encoding="utf-8").rstrip()

    def test_a_yes_in_a_terminal(self):
        profile = self.home(self.base) / ".zshrc"
        profile.write_bytes(b"mine\n")
        code, said = self.in_a_terminal("y\r", SHELL="/bin/zsh")
        self.assertEqual((0, 1), (code, said.count(QUESTION)), said)
        self.assertTrue(said.endswith("INSTALL.PY"), said)
        self.assertEqual(b"mine\n" + LINES, profile.read_bytes())
        self.assertEqual("long", self.installer()["environment"]["PI_CACHE_RETENTION"])

    def test_an_archive_that_is_broken(self):
        broken = self.base / "broken.tar.gz"
        broken.write_bytes(self.stub.read_bytes()[:20000])
        self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=posix(broken)), "broken.tar.gz could not be unpacked (")
        self.nothing_written()


class Cases(InBothShells):
    # ---- the packages, for real ----------------------------------------------------------------------------------

    def test_a_second_run_keeps_the_choices_and_the_environment_and_renews_the_files(self):
        home = self.installed()
        (home / "state.json").write_bytes(b'{"kept": 1}\r\n')
        (home / "tray.pyw").write_text("old", encoding="utf-8")
        done = self.run_in(self.base, python=REAL, FAKE_SYSTEM="Darwin", **self.for_tests(self.base))
        self.assertEqual((0, "Left out: doctor"), (done.returncode, done.last), done.said)
        self.assertIn(f"Updating CacheWarmer in {posix(home)} ...\nUpdating the packages it needs ...\n", done.said)
        self.assertEqual(b'{"kept": 1}\r\n', (home / "state.json").read_bytes())
        self.assertEqual((ROOT / "tray.pyw").read_bytes(), (home / "tray.pyw").read_bytes())
        self.assertEqual([], called(self.base))                          # the environment was not made anew

    def test_an_icon_that_cannot_show_does_not_stop_a_computer_without_a_screen(self):
        self.installed()
        done = self.run_in(self.base, python=REAL)
        self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
        self.assertEqual(["--prove"], self.installer()["arguments"])

    def test_a_setting_of_pip_does_not_move_the_packages_or_is_named(self):
        elsewhere = posix(self.base / "elsewhere")
        done = self.run_in(self.base, python=REAL, FAKE_SYSTEM="Darwin", PIP_DRY_RUN="1", PIP_TARGET=elsewhere)
        self.stopped(done, "the packages CacheWarmer needs are not in", "PIP_DRY_RUN")
        self.assertNotIn("--system-site-packages", called(self.base)[0])
        done = self.run_in(self.base, python=REAL, FAKE_SYSTEM="Darwin", PIP_USER="1", PIP_PREFIX=elsewhere,
                           PIP_TARGET=elsewhere)
        self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
        self.assertFalse(Path(self.base / "elsewhere").exists())

    def test_packages_that_do_not_come(self):
        self.installed()
        more = archive(self.base / "more.tar.gz", requirements="nosuchpackage==1\n")
        self.stopped(self.run_in(self.base, python=REAL, CACHEWARMER_ZIP=posix(more)), "nosuchpackage", "PIP_NO_INDEX")

    def test_a_variable_of_python_that_is_in_the_way_is_named(self):
        self.installed()
        (self.base / "bin/tkinter.py").write_text("raise ImportError\n")
        for name, value in (("PYTHONPATH", str(self.base / "bin")), ("PYTHONSAFEPATH", "1")):
            with self.subTest(name):
                self.stopped(self.run_in(self.base, python=REAL, **{name: value}), f"({name})")

    # ---- what install.py is given --------------------------------------------------------------------------------

    def given(self, *arguments, **changes):
        done = self.run_in(self.base, **changes)
        self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
        found = self.installer()
        self.assertEqual(list(arguments), found["arguments"])
        return found["environment"]

    def test_the_icon_only_where_there_is_a_screen_and_no_variable_of_the_scripts_own(self):
        note = self.base / "note.py"
        note.write_text(INSTALLER)
        plain = program(self.base / "plain.sh", '"$REAL_PYTHON" "$FAKE_DIR/note.py"\n')
        for arguments, changes in ((["--tray", "--prove"], {"FAKE_SYSTEM": "Darwin"}),
                                   (["--tray", "--prove"], {"DISPLAY": ":0"}),
                                   (["--tray", "--prove"], {"WAYLAND_DISPLAY": "wayland-0"}),
                                   (["--prove"], {"DISPLAY": ""})):
            with self.subTest(changes):
                self.run_in(self.base, plain, **changes)
                before = self.installer()["environment"]
                after = self.given(*arguments, **changes)
                for shells_own in ("_", "SHLVL"):
                    before.pop(shells_own, None)
                    after.pop(shells_own, None)
                self.assertEqual(before, after)

    def test_an_installer_that_ends_otherwise(self):
        for code, broke in ((3, False), (4, False), (1, True)):
            with self.subTest(code):
                made = archive(self.base / f"{code}.tar.gz", install=f"import sys\nprint('ITS LAST')\nsys.exit({code})\n")
                done = self.run_in(self.base, CACHEWARMER_ZIP=posix(made))
                if broke:
                    self.stopped(done, "ended with 1")
                else:
                    self.assertEqual((code, "ITS LAST"), (done.returncode, done.last), done.said)
        trace = archive(self.base / "trace.tar.gz", install="import nosuchmodule\n")
        self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=posix(trace)), "ended with 1")

    # ---- the 1-hour cache ----------------------------------------------------------------------------------------

    def cache_note(self):
        """The note of the install, as pairs of how a profile was and its path; None where there is none."""
        note = self.target(self.base) / "cache_set_by_install"
        if not note.exists():
            return None
        lines = note.read_text(encoding="utf-8").splitlines()
        return list(zip(lines[::2], lines[1::2], strict=True))

    def asked(self, shell="/bin/zsh", **changes):
        """A run without the variable, and the value install.py found."""
        done = self.run_in(self.base, SHELL=shell, **{"PI_CACHE_RETENTION": None, **changes})
        self.assertEqual(0, done.returncode, done.said)
        return done, self.installer()["environment"].get("PI_CACHE_RETENTION")

    def says_yes(self, shell="/bin/zsh", **changes):
        done, value = self.asked(shell, CACHEWARMER_ONE_HOUR="yes", **changes)
        self.assertEqual("long", value)
        self.assertNotIn("Switch it on?", done.said)
        self.assertNotIn(NOT_WARM, done.said)
        return done

    def files(self):
        """What is in the user's folder beside CacheWarmer's own and Prime."""
        return {path.relative_to(self.home(self.base)).as_posix() for path in self.home(self.base).rglob("*")
                if path.is_file() and path.relative_to(self.home(self.base)).parts[0] not in (".cachewarmer", ".local")}

    def test_a_no_in_a_terminal(self):
        for typed in ("n\r", "\r"):
            with self.subTest(typed):
                code, said = self.in_a_terminal(typed, SHELL="/bin/zsh")
                self.assertEqual((0, 1), (code, said.count(QUESTION)), said)
                self.assertTrue(said.endswith(NOT_WARM), said)
                self.assertEqual((set(), None), (self.files(), self.cache_note()))
                self.assertNotIn("PI_CACHE_RETENTION", self.installer()["environment"])

    def test_no_terminal_and_a_no_given_beforehand(self):
        for answer, asked in ((None, 1), ("NO", 0), ("y", 1)):
            with self.subTest(answer):
                done, value = self.asked(CACHEWARMER_ONE_HOUR=answer, PI_CACHE_RETENTION="longer")
                self.assertEqual((asked, NOT_WARM, "longer"), (done.said.count(QUESTION), done.last, value), done.said)
                self.assertEqual((set(), None), (self.files(), self.cache_note()))

    def goes_to_the_end_once(self, *cases):
        profile = self.home(self.base) / ".zshrc"
        for before, was in cases:
            with self.subTest(before):
                before is None or profile.write_bytes(before)
                done = self.says_yes()
                self.assertTrue(done.said.endswith(f"at the end of {posix(profile)}.\n{RESTART}\nINSTALL.PY\n"), done.said)
                for run in ("first", "second"):
                    self.assertEqual((before or b"") + b"\n" * (was == "no line end") + LINES, profile.read_bytes())
                    self.assertEqual([(was, posix(profile))], self.cache_note())
                    if run == "first":
                        done, value = self.asked()
                        self.assertEqual("long", value)
                        for words in (QUESTION, RESTART, NOT_WARM, "This terminal has"):
                            self.assertNotIn(words, done.said)
                self.assertEqual({".zshrc"}, self.files())
                profile.unlink()
                shutil.rmtree(self.target(self.base))

    def test_a_yes_goes_to_the_end_of_a_profile_once(self):
        self.goes_to_the_end_once((b"a=1\n\xff b\r\n", "whole"), (b"a=1\nb", "no line end"))

    def test_a_yes_goes_to_a_profile_that_is_empty_or_not_there_once(self):
        self.goes_to_the_end_once((b"", "whole"), (None, "absent"))

    def test_a_profile_that_is_a_link_stays_one(self):
        real = self.home(self.base) / "dot files/zshrc"
        real.parent.mkdir()
        real.write_bytes(b"mine")
        # Git's own kind of link needs no right that a user of Windows lacks; its shells follow it, Python does not
        make = program(self.base / "link.sh", 'cd "$HOME" && ln -s "dot files/zshrc" .zshrc && [ -L .zshrc ]\n')
        if self.run_in(self.base, make, MSYS="winsymlinks:sys").returncode:
            self.skipTest("this computer makes no links")
        self.says_yes()
        self.asked()
        self.assertEqual(b"mine\n" + LINES, real.read_bytes())
        self.assertEqual([("no line end", f"{posix(self.home(self.base))}/.zshrc")], self.cache_note())
        look = program(self.base / "look.sh", 'cd "$HOME" && [ -L .zshrc ] && echo link\n')
        # a PATH without Git's programs: elsewhere the tests have only those of TOOLS
        self.assertEqual("link", self.run_in(self.base, look, PATH=str(self.base / "bin")).last)

    def test_another_shell_later_is_asked_again_and_the_note_keeps_both(self):
        home = self.home(self.base)
        (home / ".zshrc").write_bytes(b"mine")
        self.says_yes("/bin/bash")
        self.assertIn(QUESTION, self.asked()[0].said)
        self.says_yes()
        self.assertEqual((LINES, b"mine\n" + LINES), ((home / ".bashrc").read_bytes(), (home / ".zshrc").read_bytes()))
        bash, zsh = f"{posix(home)}/.bashrc", f"{posix(home)}/.zshrc"
        self.assertEqual([("absent", bash), ("no line end", zsh)], self.cache_note())
        (home / ".bashrc").write_bytes(b"new\n")                 # the user took the lines out: its place in the note stays
        self.says_yes("/bin/bash")
        self.assertEqual([("whole", bash), ("no line end", zsh)], self.cache_note())

    def test_the_profile_of_each_shell(self):
        home, other = self.home(self.base), self.base / "zdot"
        other.mkdir()
        for shell, system, there, changes, expected in (
                ("/bin/zsh", "Darwin", (), {}, home / ".zshrc"),
                ("/usr/local/bin/zsh", "Linux", (), {"ZDOTDIR": f"{posix(other)}/"}, other / ".zshrc"),
                ("/bin/bash", "Linux", (".bash_profile",), {}, home / ".bashrc"),
                ("/bin/bash", "Darwin", (".profile", ".bashrc"), {}, home / ".profile"),
                ("/bin/bash", "Darwin", (".profile", ".bash_login"), {}, home / ".bash_login"),
                ("/bin/bash", "Darwin", (".profile", ".bash_login", ".bash_profile"), {}, home / ".bash_profile"),
                ("/bin/bash", "Darwin", (), {}, home / ".bash_profile")):
            with self.subTest(expected.name, there=there):
                for name in there:
                    (home / name).touch()
                self.says_yes(shell, FAKE_SYSTEM=system, **changes)
                self.assertEqual(LINES, expected.read_bytes())
                self.assertEqual([posix(expected)], [path for _, path in self.cache_note()])
                self.assertEqual({*there, *([expected.name] if expected.parent == home else [])}, self.files())
                for name in self.files():
                    self.assertEqual(LINES if home / name == expected else b"", (home / name).read_bytes())
                    (home / name).unlink()
                shutil.rmtree(self.target(self.base))

    def test_another_shell_gets_the_line_to_add_himself(self):
        fish = "/usr/bin/fish"
        done = self.says_yes(fish)
        self.assertTrue(done.last.endswith(f": {EXPORT}"), done.said)
        self.assertNotIn(RESTART, done.said)
        self.assertEqual(NOT_WARM, self.asked(fish)[0].last)
        self.assertEqual("INSTALL.PY", self.asked(fish, PI_CACHE_RETENTION="long")[0].last)
        self.assertEqual((set(), None), (self.files(), self.cache_note()))
        stops = archive(self.base / "4.tar.gz", install="import sys\nprint('ITS LAST')\nsys.exit(4)\n")
        for answer in ("yes", "no"):
            done = self.run_in(self.base, CACHEWARMER_ZIP=posix(stops), PI_CACHE_RETENTION=None, CACHEWARMER_ONE_HOUR=answer)
            self.assertEqual((4, "ITS LAST"), (done.returncode, done.last), done.said)

    def test_what_counts_as_set_in_the_profile(self):
        profile = self.home(self.base) / ".zshrc"
        for line, counts in ((EXPORT, True), ('export PI_CACHE_RETENTION="long"', True),
                             ("  export PI_CACHE_RETENTION='long'  # mine", True),
                             ("PI_CACHE_RETENTION=long; export PI_CACHE_RETENTION", True),
                             ("export A='#a' \"PI_CACHE_RETENTION=long\"", True),
                             (f"PS1='%~ # '; {EXPORT}", True), (f'A="\\" # " B=$# C=it\\\'s; {EXPORT}', True),
                             (f"end of a longer text'; {EXPORT}", True), (f"A='b' # 'c'; {EXPORT}", False),
                             (f"# {EXPORT}", False), (f"a=1 # {EXPORT}", False), ("export PI_CACHE_RETENTION=longer", False),
                             ("export MY_PI_CACHE_RETENTION=long", False), ("export PI_CACHE_RETENTION=short", False)):
            with self.subTest(line):
                profile.write_text(f"first\n{line}\nlast", newline="\n")
                before = profile.read_bytes()
                # an archive that is not there is the next thing the script stops at
                done = self.run_in(self.base, SHELL="/bin/zsh", PI_CACHE_RETENTION=None, CACHEWARMER_ZIP="gone.zip")
                self.stopped(done, "gone.zip")
                self.assertEqual(not counts, QUESTION in done.said, done.said)
                if counts:
                    done, value = self.asked(PI_CACHE_RETENTION="long")
                    self.assertEqual((False, False), (QUESTION in done.said, "This terminal has" in done.said), done.said)
                self.assertEqual((before, None), (profile.read_bytes(), self.cache_note()))

    def test_a_terminal_that_has_it_while_the_profile_does_not_say_why(self):
        for shell, name in (("/bin/zsh", ".zshrc"), ("/bin/bash", ".bashrc")):
            done, value = self.asked(shell, PI_CACHE_RETENTION="long", CACHEWARMER_ONE_HOUR="yes")
            self.assertEqual("long", value)
            self.assertNotIn(QUESTION, done.said)
            self.assertTrue(done.said.endswith(
                "This terminal has the 1-hour cache on, but no line that sets it was found in "
                f"{posix(self.home(self.base))}/{name}. If you do not set it somewhere else yourself, open a new terminal and "
                "run the same line again, which then asks.\nINSTALL.PY\n"), done.said)
            self.assertEqual((set(), None), (self.files(), self.cache_note()))

    def test_a_failure_after_a_yes_leaves_no_line_and_the_note_as_it_was(self):
        yes = {"SHELL": "/bin/zsh", "PI_CACHE_RETENTION": None, "CACHEWARMER_ONE_HOUR": "yes"}
        other = archive(self.base / "other.tar.gz", leave_out=("cachewarmer.py",))
        self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=posix(other), **yes), "is not CacheWarmer")
        self.nothing_written()
        gone = f"{posix(self.base)}/gone"
        self.stopped(self.run_in(self.base, ZDOTDIR=gone, **yes), f"{gone}/.zshrc could not be written")
        self.assertEqual((set(), None), (self.files(), self.cache_note()))
        self.says_yes("/bin/bash")
        note = self.cache_note()
        self.stopped(self.run_in(self.base, ZDOTDIR=gone, **yes), f"{gone}/.zshrc could not be written")
        (self.home(self.base) / ".zshrc").mkdir()
        self.stopped(self.run_in(self.base, **yes), "/.zshrc could not be written")
        self.assertEqual(note, self.cache_note())
        self.assertEqual([], [name for name in os.listdir(self.target(self.base)) if name.endswith(".new")])

    def test_a_disk_that_fills_up_leaves_the_profile_and_the_note_as_they_were(self):
        yes = {"SHELL": "/bin/zsh", "PI_CACHE_RETENTION": None, "CACHEWARMER_ONE_HOUR": "yes"}
        profile, note = self.home(self.base) / ".zshrc", self.target(self.base) / "cache_set_by_install"
        # from the write to the profile on, nothing more can be written
        real = {name: posix(shutil.which(name, path=str(self.tools))) for name in ("cat", "cp")}
        program(self.base / "bin/cat", f"""case "$*" in
    */lines) head -c "$FAKE_WRITES" "$1"; touch "$FAKE_DIR/full"; exit 1 ;;
esac
exec "{real['cat']}" "$@"
""")
        program(self.base / "bin/cp", f'[ ! -e "$FAKE_DIR/full" ] || exit 1\nexec "{real["cp"]}" "$@"\n')
        for before, noted, writes in ((b"a=1\n", None, 60), (b"a=\xff", b"whole\n/other\n", 1), (None, None, 60),
                                      (b"", b"whole\n/other\n", 0)):
            with self.subTest(before, noted=noted):
                if before is not None:
                    profile.write_bytes(before)
                if noted:
                    note.parent.mkdir(parents=True)
                    note.write_bytes(noted)
                self.stopped(self.run_in(self.base, FAKE_WRITES=str(writes), **yes), "/.zshrc could not be written")
                self.assertEqual(before, profile.read_bytes() if profile.exists() else None)
                self.assertEqual(noted, note.read_bytes() if note.exists() else None)
                self.assertEqual([], [name for name in os.listdir(note.parent) if name.startswith(note.name + ".")])
                (self.base / "full").unlink()
                profile.unlink(missing_ok=True)
                shutil.rmtree(note.parent)

    def test_with_the_test_variables_a_yes_is_left_out(self):
        self.installed()
        done = self.run_in(self.base, python=REAL, SHELL="/bin/zsh", PI_CACHE_RETENTION=None, CACHEWARMER_ONE_HOUR="yes",
                           DISPLAY=":0", **self.for_tests(self.base))
        self.assertEqual((0, 1), (done.returncode, done.said.splitlines().count(LINES_LEFT_OUT)), done.said)
        self.assertNotIn(RESTART, done.said)
        self.assertEqual((set(), None), (self.files(), self.cache_note()))

    # ---- Prime ---------------------------------------------------------------------------------------------------

    def test_without_prime_one_sentence_and_nothing_is_written_or_fetched(self):
        shutil.rmtree(self.home(self.base) / ".local")
        done = self.run_in(self.base, CACHEWARMER_ZIP=None)
        self.assertEqual(NO_PRIME + "\n", done.said)
        self.assertNotEqual(0, done.returncode)
        self.nothing_written()
        self.assertEqual([], os.listdir(self.home(self.base)))
        self.assertEqual([], called(self.base))

    def test_prime_is_found_where_the_program_looks(self):
        """An archive that is not there is the next thing the script stops at."""
        def gone(**changes):
            self.stopped(self.run_in(self.base, CACHEWARMER_ZIP="gone.zip", **changes), "/here/gone.zip, and no file")
        gone()
        shutil.rmtree(self.home(self.base) / ".local")
        gone(CACHEWARMER_PRIME=posix(ROOT / "tests/fake_prime.py"))
        program(self.base / "bin/prime-agent", "exit 0\n")
        gone()
        gone(CACHEWARMER_PRIME="prime-agent")

    def test_a_prime_variable_that_names_nothing_is_named(self):
        for named in ("/no such/prime-agent", "no-such-prime"):
            with self.subTest(named):
                self.stopped(self.run_in(self.base, CACHEWARMER_PRIME=named), f"CACHEWARMER_PRIME is set to {named},")
        self.nothing_written()

    # ---- Python --------------------------------------------------------------------------------------------------

    def no_python(self, *words, **changes):
        done = self.run_in(self.base, **{"python": "exit 1\n", **changes})
        self.stopped(done, "there is no Python 3.12 or newer", *words)
        self.nothing_written()
        return done.last

    def test_no_python_on_a_mac(self):
        self.assertNotIn("brew", self.no_python(PYTHON_ORG, FAKE_SYSTEM="Darwin"))
        program(self.base / "bin/brew", "exit 1\n")
        self.assertNotIn(PYTHON_ORG, self.no_python("`brew install python-tk@3.12`", FAKE_SYSTEM="Darwin"))

    def test_no_python_on_linux(self):
        self.assertNotIn("apt", self.no_python(PYTHON_ORG))
        program(self.base / "bin/apt", "exit 1\n")
        no_tkinter = QUICK, {"FAKE_NO_TKINTER": "1"}
        # LC_ALL is set for that one command; without it apt answers in the user's language
        for candidate, (python, changes), helps in (
                ("3.11.2-1", ("echo Python 3.11.2\nexit 1\n", {}), False), ("3.10.6-1~22.04.1", no_tkinter, False),
                ("(none)", no_tkinter, False), ("3.12.3-0ubuntu2.1", no_tkinter, True), ("1:3.14.0-1", no_tkinter, True),
                ("4.0.1-1", no_tkinter, True)):
            with self.subTest(candidate):
                program(self.base / "bin/apt-cache", f'[ "$LC_ALL $*" = "C policy python3" ] || exit 1\necho "python3:"\n'
                        f'echo "  Installed: (none)"\necho "  Candidate: {candidate}"\n')
                way = APT if helps else PYTHON_ORG if candidate == "(none)" else UV
                last = self.no_python(way, python=python, **changes)
                self.assertEqual([way], [other for other in (APT, PYTHON_ORG, UV) if other in last])

    def test_a_python_is_looked_for_by_other_names_and_in_other_folders(self):
        fixed, script = self.base / "fixed", self.with_fixed_places(self.base)
        for place, system in ((self.base / "bin/python3.12", "Linux"), (self.base / "bin/python3.20", "Darwin"),
                              (fixed / "usr/bin/python3", "Linux"), (fixed / "opt/homebrew/bin/python3.13", "Darwin"),
                              (fixed / "usr/local/bin/python3", "Darwin"),
                              (fixed / "Library/Frameworks/Python.framework/Versions/3.14/bin/python3", "Darwin")):
            with self.subTest(place.name):
                program(place, QUICK)
                done = self.run_in(self.base, script, python="exit 1\n", FAKE_SYSTEM=system)
                self.assertEqual("INSTALL.PY", done.last, done.said)
                place.unlink()
                shutil.rmtree(self.target(self.base))

    def test_the_systems_python_goes_first_on_linux_and_is_not_run_on_a_mac(self):
        noting = 'echo "$0" >>"$FAKE_DIR/called"\n'
        program(self.base / "fixed/usr/bin/python3", noting + QUICK.partition("\n")[2])
        script, path = self.with_fixed_places(self.base), os.pathsep.join(map(str, (
            self.base / "fixed/usr/bin", self.base / "bin", self.stand_ins, self.tools)))
        for system, first in (("Linux", True), ("Darwin", False)):
            with self.subTest(system):
                done = self.run_in(self.base, script, FAKE_SYSTEM=system, PATH=path)
                self.assertEqual("INSTALL.PY", done.last, done.said)
                self.assertEqual(first, "fixed/usr/bin/python3" in "".join(called(self.base)))
                (self.base / "called").unlink()
                shutil.rmtree(self.target(self.base))

    def autostart(self, names="CacheWarmer"):
        entry = self.home(self.base) / ".config/autostart/cachewarmer-tray.desktop"
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(f"[Desktop Entry]\nExec=env {names}\n")
        return entry

    def test_an_environment_without_gi_is_made_anew_once_the_systems_python_has_it_and_there_is_a_desktop(self):
        """Else the icon never comes, though the user installed what its last line names."""
        script, venv = self.with_fixed_places(self.base), self.target(self.base) / "venv"
        system = self.base / "fixed/usr/bin"
        program(system / "python3", 'echo "$*" | grep -q "(3, 12)" && exit 1\n')            # 3.11

        def made_anew(**changes):
            venv.is_dir() and (venv / "mark").touch()
            done = self.run_in(self.base, script, **{"DISPLAY": ":0", **changes})
            self.assertEqual("INSTALL.PY", done.last, done.said)
            self.assertEqual("Making CacheWarmer's own" in done.said, not (venv / "mark").exists())
            return not (venv / "mark").exists()

        self.assertTrue(made_anew())
        (system / "gi").touch()
        self.assertFalse(made_anew())                    # its `gi` is of no use to a newer one
        (system / "gi").unlink()
        program(system / "python3", QUICK)
        self.assertFalse(made_anew())                    # new enough, and nothing to gain
        program(system / "python3", "exit 1\n")
        program(system / "python3.13", QUICK)
        (system / "gi").touch()
        self.assertFalse(made_anew(FAKE_SYSTEM="Darwin"))
        self.assertFalse(made_anew(DISPLAY=None))
        entry = self.autostart()
        self.assertTrue(made_anew(DISPLAY=None))         # over ssh
        self.assertIn(posix(system), (venv / "pyvenv.cfg").read_text())
        self.assertFalse(made_anew(DISPLAY=None))
        entry.unlink()
        (venv / "bin/gi").unlink()                       # made by hand, without the system's packages
        self.assertTrue(made_anew(DISPLAY=None, WAYLAND_DISPLAY="wayland-0"))
        self.assertFalse(made_anew())

    def test_a_system_python_with_gi_goes_before_one_without(self):
        script, system = self.with_fixed_places(self.base), self.base / "fixed/usr/bin"
        program(system / "python3", QUICK.replace('[ -e "${0%/*}/gi" ]', "exit 1"))
        program(system / "python3.14", 'echo "ran $0" >>"$FAKE_DIR/called"\n' + QUICK.partition("\n")[2])
        (system / "gi").touch()
        for screen, first in ((":0", True), (None, False)):
            done = self.run_in(self.base, script, DISPLAY=screen)
            self.assertEqual("INSTALL.PY", done.last, done.said)
            self.assertEqual(first, "python3.14" in "".join(called(self.base)))
            (self.base / "called").unlink()
            shutil.rmtree(self.target(self.base))

    # ---- a Python that uv brings ---------------------------------------------------------------------------------

    def uv(self, text=BRINGS, brought=QUICK, place="bin"):
        program(self.base / "brought", brought)
        return program(self.base / place / "uv", text)

    def test_uv_brings_a_python_once(self):
        home = self.target(self.base)
        for place in ("bin", "Ann O'Neil/.local/bin"):
            with self.subTest(place):
                uv = self.uv(place=place)
                for run in ("first", "second"):
                    done = self.run_in(self.base, python="exit 1\n", **self.for_tests(self.base) | {
                        "CACHEWARMER_ZIP": posix(self.stub)})
                    self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
                    self.assertEqual(run == "first", "No Python 3.12 or newer with tkinter found. Installing Python 3.12 "
                                     "for your account with uv ...\n" in done.said)
                self.assertEqual([f"uv python install 3.12, into {posix(home)}/python"],
                                 [line for line in called(self.base) if line.startswith("uv")])
                self.assertEqual({"prime-agent"}, set(os.listdir(self.home(self.base) / ".local/bin")) - {"uv"})
                self.assertEqual([], [name for name in self.installer()["environment"] if name.startswith("UV_")])
                self.assertEqual([], os.listdir(self.base / "temp"))
                self.assertIn(f"home = {posix(home)}/python/cpython-3.12-here/bin", (home / "venv/pyvenv.cfg").read_text())
                uv.unlink()
                (self.base / "called").unlink()
                shutil.rmtree(home)

    def test_uv_that_brings_no_python_that_works(self):
        program(self.base / "bin/apt", "exit 1\n")
        fails = 'mkdir -p "$UV_PYTHON_INSTALL_DIR/half"\necho "error: no network" >&2\nexit 2\n'
        for candidate, system, way in (("3.12.3-0", "Linux", APT), ("3.11.2-1", "Linux", PYTHON_ORG),
                                       ("", "Darwin", PYTHON_ORG)):
            program(self.base / "bin/apt-cache", f'echo "  Candidate: {candidate}"\n')
            for text, brought, code in ((fails, QUICK, 2), (BRINGS, 'case "$*" in *tkinter*) exit 1 ;; esac\n', 0)):
                with self.subTest((candidate, code)):
                    self.uv(text, brought)
                    done = self.run_in(self.base, python="exit 1\n", FAKE_SYSTEM=system)
                    self.stopped(done, f"uv did not give a working Python (it ended with {code}). ", way)
                    self.nothing_written()

    def test_a_python_of_uv_that_broke_is_brought_anew(self):
        broken = program(self.target(self.base) / "python/cpython-3.12-here/bin/python3", "exit 1\n")
        self.uv()
        self.assertEqual("INSTALL.PY", self.run_in(self.base, python="exit 1\n").last)
        self.assertEqual(QUICK, broken.read_text())

    # ---- the icon that runs --------------------------------------------------------------------------------------

    def process(self, script, *arguments, text=TRAY):
        """A running stand-in for a Python with this script: the process and its id, as a shell knows it."""
        python = self.base / "Python 3/python3.12"
        if not python.with_suffix(".12.exe" if GIT else ".12").exists():
            python.parent.mkdir()
            shutil.copy(self.exe, f"{python}.exe" if GIT else python)
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(text, newline="\n")
        started = subprocess.Popen([f"{python}.exe" if GIT else str(python), posix(script), *arguments],
                                   env=self.environment(self.base), stdin=subprocess.PIPE, stdout=subprocess.PIPE)

        def end():
            started.stdin.close()
            started.wait(20)
            started.stdout.close()
        self.addCleanup(end)
        return started, started.stdout.readline().decode().strip()

    def test_the_icon_of_this_folder_alone_is_ended_before_anything_changes(self):
        tray = self.target(self.base) / "tray.pyw"
        others = [self.process(self.base / "other/.cachewarmer/tray.pyw")[0],
                  self.process(self.base / "editor.py", posix(tray))[0]]
        icon, _ = self.process(tray)
        done = self.run_in(self.base, DISPLAY=":0")
        self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
        icon.wait(10)
        self.assertEqual([None, None], [other.poll() for other in others])
        self.assertEqual(f"ended {posix(tray)}", called(self.base)[0])
        self.assertTrue(called(self.base)[1].startswith("venv "))
        self.assertNotIn("icon", done.said)

    def test_the_icon_on_a_mac_where_ps_gives_its_words_in_one_line(self):
        tray = self.target(self.base) / "tray.pyw"
        _, other = self.process(self.base / "editor.py")
        program(self.base / "bin/ps", 'while read -r id rest; do ! kill -0 "$id" 2>/dev/null || printf "%s\\n" "$id $rest"; '
                                      'done <"$FAKE_DIR/processes"\n')
        own, venv = posix(tray), f"{posix(tray.parent)}/venv/bin"
        not_it = [f"{other} 1000 {words}" for words in (
            f"/usr/bin/vim {own}", f"{venv}/python /opt/python3 {own}", f"{venv}/python -m idlelib {own}", f"-zsh {own}",
            f"{venv}/python3 -W ignore edit {own}", f"/opt/python-editor {own}", f"{venv}/python {own}.txt",
            f"{venv}/python {posix(self.base)}/tray.pyw")] + [f"{other} 1001 {venv}/python {own}"]
        for command in (f"{venv}/python", "/opt/Python.app/Contents/MacOS/Python -I -X dev", "python3.13 -Wignore -W error",
                        "/opt/a -b/python3"):
            with self.subTest(command):
                icon, process = self.process(tray)
                (self.base / "processes").write_text("\n".join([*not_it, f"  {process}  1000 {command} {own}", ""]),
                                                     newline="\n")
                done = self.run_in(self.base, FAKE_SYSTEM="Darwin")
                self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
                icon.wait(10)
        self.assertEqual(4, sum(line.startswith("ended") for line in called(self.base)))

    def test_an_icon_that_stays(self):
        program(self.base / "bin/sleep", 'echo sleep >>"$FAKE_DIR/called"\n')
        self.process(self.target(self.base) / "tray.pyw", text="trap '' TERM\n" + TRAY.replace("trap", ": #"))
        done = self.run_in(self.base)
        self.stopped(done, "CacheWarmer's icon did not stop in 15 seconds. Choose Quit in its menu, then run this line again.")
        self.assertNotIn(STOPPED, done.said)
        self.assertEqual(["sleep"] * 15, called(self.base))

    def test_a_failure_before_the_icon_is_stopped_leaves_it_and_one_after_it_says_so(self):
        icon, _ = self.process(self.target(self.base) / "tray.pyw")
        other = archive(self.base / "other.tar.gz", leave_out=("cachewarmer.py",))
        self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=posix(other)), "is not CacheWarmer")
        self.assertIsNone(icon.poll())
        no_packages = QUICK.replace('*"-m pip"*) ', '*"-m pip"*) echo "ERROR: no network"; exit 1; ')
        done = self.run_in(self.base, python=no_packages)
        self.stopped(done, "could not install the packages CacheWarmer needs (no network)")
        self.assertTrue(done.last.endswith(f" {STOPPED}"), done.said)
        shutil.rmtree(self.target(self.base) / "venv")
        self.process(self.target(self.base) / "tray.pyw")
        stops = archive(self.base / "4.tar.gz", install="import sys\nprint('Install stopped: x.', file=sys.stderr)\nsys.exit(4)\n")
        done = self.run_in(self.base, CACHEWARMER_ZIP=posix(stops), DISPLAY=":0")
        self.assertEqual((4, f"Install stopped: x.\n{STOPPED}\n"), (done.returncode, done.said[-len(STOPPED) - 21:]))

    def test_an_icon_that_nothing_starts_again_is_named(self):
        tray, note = self.target(self.base) / "tray.pyw", ("CacheWarmer's icon was stopped for the update. The same line, run "
                                                           "in a terminal at the desktop, starts it again.\nINSTALL.PY\n")
        self.assertNotIn("icon", self.run_in(self.base).said)            # none ran
        self.process(tray)
        done = self.run_in(self.base)
        self.assertTrue(done.said.endswith(note), done.said)
        self.process(tray)
        self.autostart()
        self.assertNotIn("icon", self.run_in(self.base).said)
        self.assertEqual(2, sum(line.startswith("ended") for line in called(self.base)))

    # ---- an install by hand --------------------------------------------------------------------------------------

    def by_hand(self):
        old = self.home(self.base) / ".cachewarmer-venv"
        program(old / "bin/python", "exit 0\n")
        return old

    def note(self):
        return f"{posix(self.home(self.base))}/.cachewarmer-venv is no longer used by CacheWarmer. You may delete that folder.\n"

    def test_the_old_environment_is_named_once_and_left(self):
        old = self.by_hand()
        for code in (0, 3):
            made = archive(self.base / f"{code}.tar.gz", install=f"import sys\nprint('ONE')\nprint('LAST')\nsys.exit({code})\n")
            for said in (self.note(), ""):
                done = self.run_in(self.base, CACHEWARMER_ZIP=posix(made))
                self.assertTrue(done.said.endswith(f"packages it needs ...\nONE\n{said}LAST\n"), done.said)
                self.assertEqual(code, done.returncode)
            shutil.rmtree(self.target(self.base))
        self.assertEqual(["bin/python"], [path.relative_to(old).as_posix() for path in old.rglob("*") if path.is_file()])

    def test_the_old_environment_is_not_named_while_something_uses_it(self):
        self.by_hand()
        home = self.home(self.base)
        program(self.base / "bin/crontab", 'cat "$FAKE_DIR/crontab"\n')
        made = archive(self.base / "3.tar.gz", install="import sys\nprint('LAST')\nsys.exit(3)\n")
        names = f"{posix(home)}/.cachewarmer-venv/bin/python x"
        for uses in (self.base / "crontab", home / ".config/systemd/user/cachewarmer.service",
                     home / ".config/autostart/cachewarmer-tray.desktop",
                     home / "Library/LaunchAgents/com.cachewarmer.check.plist",
                     home / "Library/LaunchAgents/com.cachewarmer.tray.plist"):
            with self.subTest(uses.name):
                uses.parent.mkdir(parents=True, exist_ok=True)
                uses.write_text(names)
                self.assertNotIn("no longer used", self.run_in(self.base, CACHEWARMER_ZIP=posix(made)).said)
                uses.write_text(f"# {names}\n")
                self.assertIn(self.note() + "LAST", self.run_in(self.base, CACHEWARMER_ZIP=posix(made)).said)
                shutil.rmtree(self.target(self.base))

    def test_the_old_environment_is_not_named_where_it_says_little_or_would_be_in_the_way(self):
        self.by_hand()
        for text, last in (("print('LINE')\nprint('add the line above with crontab -e.')\nsys.exit(3)", "LINE\nadd the line"),
                           ("print('ONE')\nprint('Install stopped: x.', file=sys.stderr)\nsys.exit(4)", "ONE\nInstall stopped: x."),
                           ("print('ONE')\nnosuchname", "ONE\nInstall stopped: CacheWarmer's install.py broke off")):
            with self.subTest(last):
                made = archive(self.base / "made.tar.gz", install=f"import sys\n{text}\n")
                done = self.run_in(self.base, CACHEWARMER_ZIP=posix(made))
                self.assertIn(f"needs ...\n{last}", done.said)
                self.assertNotIn("no longer used", done.said)
                self.assertNotIn("Traceback", done.said)

    def test_what_install_py_says_is_shown_while_it_runs(self):
        made = archive(self.base / "slow.tar.gz", install="""import os, sys, time
from pathlib import Path
print("FIRST", flush=True)
until = time.monotonic() + 30
while not Path(os.environ["FAKE_DIR"], "seen").exists() and time.monotonic() < until:
    time.sleep(0.05)
print("SEEN" if time.monotonic() < until else "NOT SEEN")
""")
        for old in (False, True):
            with self.subTest(old):
                old and self.by_hand()
                (self.base / "seen").unlink(missing_ok=True)
                with subprocess.Popen([self.exe, posix(self.script(self.base))], cwd=self.base / "here", text=True,
                                      env=self.environment(self.base, CACHEWARMER_ZIP=posix(made)), stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as running:
                    said = []
                    for line in running.stdout:
                        said.append(line)
                        if line == "FIRST\n":
                            (self.base / "seen").touch()
                self.assertEqual(["FIRST\n", *([self.note()] if old else []), "SEEN\n"], said[-3 if old else -2:])

    def test_a_python_that_cannot_make_an_environment(self):
        broken = QUICK.replace('rm -rf "$last"', "echo Traceback; exit 1")
        self.stopped(self.run_in(self.base, python=broken), posix(self.target(self.base) / "venv"))

    # ---- the release ---------------------------------------------------------------------------------------------

    def test_the_latest_release_is_downloaded(self):
        program(self.base / "bin/curl", 'echo "$*" >>"$FAKE_DIR/called"\n' + DOWNLOAD)
        done = self.run_in(self.base, CACHEWARMER_ZIP=None, FAKE_ARCHIVE=posix(self.stub))
        self.assertEqual((0, "INSTALL.PY"), (done.returncode, done.last), done.said)
        self.assertTrue(done.said.startswith("Downloading CacheWarmer from GitHub ...\nInstalling CacheWarmer in "))
        urls = [line.rpartition(" ")[2] for line in called(self.base)[:2]]
        self.assertEqual(["https://api.github.com/repos/alts-agency/cachewarmer/releases/latest",
                          "https://api.github.com/the/tarball"], urls)
        self.assertEqual([], os.listdir(self.base / "temp"))

    def test_a_download_that_fails(self):
        refused = "echo 'curl: (22) The requested URL returned error: 404' >&2\nexit 22\n"
        for name, text, why in (("the first", refused, "404"), ("no release", 'echo "{}" >"$3"\n', "names no release"),
                                ("the second", DOWNLOAD.replace('cp "$FAKE_ARCHIVE" "$3"', refused.replace("\n", ";", 1)
                                                                .strip()), "404")):
            with self.subTest(name):
                program(self.base / "bin/curl", text)
                self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=None), "could not be downloaded from GitHub", why)
                self.nothing_written()

    def test_an_archive_that_is_not_cachewarmer(self):
        for name in ("other.tar.gz", "other.zip"):
            with self.subTest(name):
                other = archive(self.base / name, leave_out=("cachewarmer.py",))
                self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=posix(other)), f"{name} is not CacheWarmer")
        broken = self.base / "broken.zip"
        broken.write_text("no zip")
        self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=posix(broken)), "broken.zip could not be unpacked (")
        self.nothing_written()

    def test_a_zip_with_its_files_at_the_top(self):
        flat = self.base / "flat.zip"
        with zipfile.ZipFile(flat, "w") as made:
            for name in PROGRAM:
                made.writestr(name, INSTALLER if name == "install.py" else (ROOT / name).read_bytes())
        self.assertEqual("INSTALL.PY", self.run_in(self.base, CACHEWARMER_ZIP=posix(flat)).last)

    # ---- what stops it before it begins --------------------------------------------------------------------------

    def test_one_of_the_two_test_variables_alone(self):
        for one in ({"CACHEWARMER_DIR": "/nowhere"}, {"CACHEWARMER_NO_START": "1"},
                    {"CACHEWARMER_DIR": "/nowhere", "CACHEWARMER_NO_START": "0"}):
            with self.subTest(one):
                self.stopped(self.run_in(self.base, **one), "CACHEWARMER_DIR", "CACHEWARMER_NO_START")
        self.nothing_written()

    def test_root_and_other_systems(self):
        self.stopped(self.run_in(self.base, FAKE_ID="0"), "not for root")
        self.stopped(self.run_in(self.base, FAKE_SYSTEM="MINGW64_NT-10.0"), "PowerShell", "install.ps1 | iex")
        self.stopped(self.run_in(self.base, FAKE_SYSTEM="FreeBSD"), "FreeBSD")
        self.nothing_written()

    def test_ctrl_c(self):
        """It reaches all that runs in the terminal, as this does."""
        program(self.base / "bin/curl", "kill -INT 0\nsleep 5\n")
        self.stopped(self.run_in(self.base, CACHEWARMER_ZIP=None), "it was interrupted")
        self.nothing_written()
        # ensurepip and pip unpack in a temporary folder of their own, and leave it when they are ended
        for step in ("venv", "pip"):
            with self.subTest(step):
                ended = f'case "$*" in *"-m {step}"*) mktemp -d "$TMPDIR/tmpXXXXXXXX"; kill -INT 0; sleep 5 ;; esac\n'
                python = QUICK.replace("#!/bin/sh\n", "#!/bin/sh\n" + ended)
                self.stopped(self.run_in(self.base, python=python), "it was interrupted")


@unittest.skipUnless(shell_of("dash"), "no dash here (on Windows: Git's)")
class InDash(Cases, unittest.TestCase):
    shell = "dash"


@unittest.skipUnless(shell_of("sh"), "no sh here (on Windows: Git's)")
class InSh(InBothShells, unittest.TestCase):
    shell = "sh"


if __name__ == "__main__":
    unittest.main()
