"""CI only: CacheWarmer on a throwaway runner that has never seen it. `.github/workflows/clean.yml` starts it on Windows, on
Linux and on a Mac.

It goes the way of a stranger: the scripts of the commit are served from this computer and the install line is typed into a
real PowerShell, on Linux into a new interactive bash, on a Mac into a new interactive zsh. Each step is printed with its
letter: a, the line before Prime is there; b, Prime by its own line, never opened; c, the install line; d, all of doctor is
ok, a new terminal is on the 1-hour cache and, on Windows, the tasks start the program's own Python; e, the scheduler's own
next checks, on Linux and on a Mac the quarter hour of the timer or the LaunchAgent, waited for once, and the one ping that
they send: only for this step a stand-in for prime-agent (fake_prime.py), which lists one still session, takes the place of
Prime's program, and only checks that began after that count; on Windows no console window may show meanwhile; f, a click on
the installed icon opens its window (ci_tray.py), a picture of the screen with it goes to pictures/windows.png, linux.png or
mac.png in the folder that RUNNER_TEMP names, and the log has no error of the two; g, a switch and a pause are set and the
install line is typed again: it updates, both are still there, and one new icon runs in place of the old one; h, the remove
line, which leaves nothing but the settings, as g set them, and the log, and after which a new terminal has the cache setting
from before the install. On Windows Explorer opens that terminal, as for a person, so it has Explorer's environment.
On a Mac a click on the icon opens its menu, so in step f `Open CacheWarmer` is chosen there. What a person sees there when the
icon first comes is kept too: from the moment in step c at which the background check's plist is there, the screen is taken every
2 seconds, six times at most, to mac-install-1.png and so on beside mac.png, and after step c the log has macOS' own list of
background items. A picture or a list that fails is said in one line and fails no step.
The Mac walk is that of a Mac without a Python of its own, as Apple ships it: each Python of the runner that install.sh could
take is moved aside during step c and back before step d. So uv must bring one, and steps d and g ask that the program's
environment is made with that one; step d also prints which it is.
After each step it says how long that took: a job is cut after 20 minutes, on a Mac after 10, so all steps together have
WALK_WITHIN seconds, on a Mac MAC_WALK_WITHIN, and the walk then fails with a sentence that names the step. A Mac whose
time is over before the next quarter hour fails at once in step e, before Prime's program is touched. Linux needs a systemd
user session and a screen.

    python tests/ci_install.py crontab        on Linux only

goes the same way without a user session and without a screen: the install prints a line for the crontab, which is put in as
it stands, cron runs the check at the quarter hour (e), and the same install line then says that CacheWarmer runs (d). There is
no icon, so no f and no g. At the end the crontab is as it was found.

With FAULT=install or FAULT=remove in the environment a wrong file name is put into the served install scripts or removal
scripts, and the walk must fail: with `install` in step d, by the crontab in step c, with `remove` in step h. Empty or `none`:
the scripts are served as they are.
"""
import contextlib
import functools
import glob
import http.server
import json
import math
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ci_before import until_quarter

missing = [f"{name}=true" for name in ("CI", "GITHUB_ACTIONS") if os.environ.get(name) != "true"]
if missing:
    sys.exit(f"ci_install.py installs CacheWarmer for real, so it runs only on a GitHub runner; missing here: {' and '.join(missing)}.")
ROOT = Path(__file__).resolve().parent.parent

HOME = Path.home() / ".cachewarmer"
WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
NO_PRIME = ("CacheWarmer keeps Prime sessions warm, and Prime is not on this computer. Get it from "
            "https://github.com/PrimeIntellect-ai/prime-agent and run this line again.")
PRIME_IN_HOME = ".local/share/prime-agent/prime-agent.exe" if WINDOWS else ".local/bin/prime-agent"
PRIME = Path.home() / PRIME_IN_HOME
PRIME_ADDRESS = "https://app.primeintellect.ai/prime-agent"
TASKS = ("CacheWarmer", "CacheWarmer5m")
PROGRAMS = ("cachewarmer.py", "tray.pyw", "start.py", "compact_check.py")
INSTALLED = (*PROGRAMS, *(f"{name}.new" for name in PROGRAMS), "assets", "__pycache__", "venv", "cache_set_by_install")
LINUX_FILES = ("systemd/user/timers.target.wants/cachewarmer.timer", "systemd/user/cachewarmer.timer",
               "systemd/user/cachewarmer.service", "autostart/cachewarmer-tray.desktop")        # in ~/.config
LINUX_INSTALLED = (*INSTALLED, "python", "old_venv_told", "cache_set_by_install.new", "cache_set_by_install.old")
AGENTS = ("com.cachewarmer.check", "com.cachewarmer.tray")      # a Mac's LaunchAgents: the check and the icon
PROFILE_LINES = (b"# CacheWarmer: the 1-hour cache of Prime", b"export PI_CACHE_RETENTION=long")        # in `profile_name`
# Where install.sh looks for a Python on a Mac besides the folders of PATH, and the names it looks for there.
PYTHON_PLACES = ("/opt/homebrew/bin", "/usr/local/bin", "/Library/Frameworks/Python.framework/Versions/3.*/bin")
PYTHON_NAMES = ("python3", *(f"python3.{minor}" for minor in range(12, 100)))
MACOS_FOLDERS = ("/usr/bin", "/bin")            # nobody can change these, and install.sh takes no Python of macOS' own
ASIDE = ".aside"                # the end of a name that install.sh does not look for
PROCESSES = Path("/proc")
OWN_CHECKS, OWN_CHECKS_WITHIN = 2, 240          # of the minute task, and the seconds in which they must have come
TIMER_CHECKS, TIMER_CHECKS_WITHIN = 1, 930      # of the timer, the LaunchAgent or cron: each quarter hour
STAND_IN = "cachewarmer-stand-in"               # the folder of the stand-in for prime-agent, beside Prime's program
STILL = "active-still"          # the id by which its one session is sent to
# How long that session is still when step e begins, in minutes: pinged from 38 to 57, by the minute check from 55 to 58. So it
# is due at the first check that counts and still is at the end of the wait, on Windows at the second minute check.
STILL_FOR, STILL_FOR_MINUTE_TASK = 39, 55.2
PING = "CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed "        # how it begins
PING_WITHIN = 30                # seconds after the minute check's stamp, which it sets before it sends
CONSOLES = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS")      # the classic console's window, Windows Terminal's
LOOK_EVERY = 0.01               # seconds between two looks for one: it may only flash up
WATCH = "the watch for console windows"         # the name of its thread
PICTURES, PICTURE_EVERY = 6, 2  # of a Mac's screen during step c: how many at most, and the seconds from one to the next
PICTURE_WITHIN = 10             # seconds for each
PLIST_EVERY = 0.2               # seconds between two looks for the plist, after which they begin
PHOTOGRAPHER = "the pictures of the install"    # the name of their thread
ITEMS_WITHIN = 15               # seconds for macOS' list of background items
WALK_WITHIN = 1080              # seconds for all steps: the job is cut after 1,200, and needs some for what it does besides
MAC_WALK_WITHIN = 540           # there a minute counts ten, so the job is cut after 600. It goes with BEFORE in ci_before.py
AFTERWARDS_WITHIN = 15          # for each command that comes after a walk, or after a step also when the walk's time is over:
                                # those that show the logs, the one for the crontab, and those that put a Python back
REMOVED = "CacheWarmer is removed. Your settings and the log are still in {}: delete that folder if you do not want them."
SWITCHED_OFF = "The 1-hour cache is switched off again, as it was before the install."
NEW_TERMINAL = "Terminals already open still have it on: open a new one before you install CacheWarmer again."     # not on Windows
ABSENT = "CacheWarmer is not on this computer."
CRONTAB_BEGINS = "*/15 * * * * "
ADD_THE_LINE = ("Not everything works yet: add the line above with crontab -e. The same line as this one then says whether it "
                "runs.")
CRONTAB_LEFT = "Your crontab still has the line that runs CacheWarmer: remove it with `crontab -e`."
SWITCHED = "00000000-0000-4000-8000-000000000001"        # a session that nobody has: a full id is taken as it is given
SESSION_AND_SCREEN = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY")
# What FAULT may ask for besides `none`: the file name that is changed, and the scripts in which it is.
FAULTS = {"install": ("requirements.txt", ("install.ps1", "install.sh")),
          "remove": ("start.py", ("uninstall.ps1", "uninstall.sh"))}
WRONG_NAME = "no-such-file"
TERMINAL_WITHIN = 30            # seconds for the answer of a new terminal on Windows
ANSWER = "answer.txt"           # the file with it. It is there only when it is whole: until then it has another name
# What that terminal runs. `set` writes `PI_CACHE_RETENTION=long`, or nothing where there is no such variable. It leaves its
# folder, which could not be deleted else, and `exit` stands in the last line so that this file is not read again after it.
ASKS = f"""@echo off
cd /d "%SystemRoot%"
>"%~dp0{ANSWER}.part" 2>nul set PI_CACHE_RETENTION
ren "%~dp0{ANSWER}.part" {ANSWER} & exit
"""
ends = math.inf                 # when the time of what runs now is over, on the clock of time.monotonic


class TimeUp(AssertionError):
    """The time that `allowed` gave is over."""


@contextlib.contextmanager
def allowed(seconds):
    """No command and no wait in here runs longer than these seconds from now, all together."""
    global ends
    outside, ends = ends, time.monotonic() + seconds
    try:
        yield
    finally:
        ends = outside


def left():
    return ends - time.monotonic()


def walk_within():
    return MAC_WALK_WITHIN if MAC else WALK_WITHIN


def run(args, env=None, timeout=300, **kwargs):
    """Its output goes to files: a child that it leaves running would hold a pipe open. Both are shown, however it ends."""
    name, seconds = " ".join(map(str, args)), min(timeout, left())
    if seconds <= 0:
        raise TimeUp(f"not started any more: {name}")
    with tempfile.TemporaryFile("w+", errors="replace") as out, tempfile.TemporaryFile("w+", errors="replace") as err:
        ended = "did not start"
        try:
            done = subprocess.run(args, stdout=out, stderr=err, text=True, env=env, timeout=seconds, **kwargs)
            ended = f"exit {done.returncode}"
        except subprocess.TimeoutExpired:
            ended = f"still running after {seconds:.0f} seconds"
            if seconds < timeout:
                raise TimeUp(f"still running: {name}") from None
            raise
        except subprocess.CalledProcessError as failed:
            ended = f"exit {failed.returncode}"
            raise
        finally:
            for file in (out, err):
                file.seek(0)
            stdout, stderr = out.read(), err.read()
            print(f"$ {name}  ({ended})\n{stdout}{stderr}", flush=True)
    done.stdout, done.stderr = stdout, stderr
    return done


def doctor(env, python, terminal=False):
    """The installed copy's lines: [prime-agent, cache, schedule, last check]. `terminal`: typed into a new one."""
    args = [str(python), str(HOME / "cachewarmer.py"), "doctor"]
    lines = (typed(shlex.join(args), env) if terminal else run(args, env)).stdout.splitlines()
    assert len(lines) == 4, "doctor did not print its four lines"
    return lines


def ok(lines, *numbers):
    for number in numbers:
        assert lines[number].startswith("ok"), lines[number]


def show_logs():
    for name in ("cachewarmer.log", "launchd.err"):
        if (HOME / name).exists():
            print((HOME / name).read_text(errors="replace"))
    if WINDOWS:
        asks = [tasks]
    elif MAC:
        asks = [functools.partial(agent, label) for label in AGENTS]
    else:
        asks = [functools.partial(run, args) for args in (
            ["crontab", "-l"], ["systemctl", "--user", "list-timers", "cachewarmer.timer"],
            ["journalctl", "--user", "-u", "cachewarmer.service", "-n", "30", "--no-pager"])]
    for ask in asks:
        # one that hangs or is not there hides neither the others nor why the walk failed
        with contextlib.suppress(TimeUp, OSError), allowed(AFTERWARDS_WITHIN):
            ask()


def restore_crontab(had):
    """As `crontab -l` found it: where there was none, none is left, not an empty one."""
    if had.returncode == 0:
        run(["crontab", "-"], input=had.stdout)
    else:
        run(["crontab", "-r"])


def fault_asked():
    fault = os.environ.get("FAULT") or "none"           # on a push it is empty
    if fault not in ("none", *FAULTS):
        sys.exit(f"FAULT is one of none, {', '.join(FAULTS)}; given: {fault}.")
    return fault


def put_in(fault, folder):
    """Changes the scripts in this folder, an unpacked copy of the commit."""
    name, scripts = FAULTS[fault]
    for script in scripts:
        was = (folder / script).read_bytes()
        if name.encode() not in was:
            sys.exit(f"The fault `{fault}` cannot be put in: {script} does not name {name} any more.")
        (folder / script).write_bytes(was.replace(name.encode(), WRONG_NAME.encode()))
    print(f"FAULT={fault}: {' and '.join(scripts)} are served with {WRONG_NAME} in place of {name}, so this walk must fail",
          flush=True)


@contextlib.contextmanager
def served(archive):
    """The address at which the scripts of the commit are served, out of an archive of it, a .zip or a .tar.gz, made here. The
    fault that FAULT asks for is put into the served scripts alone."""
    fault = fault_asked()
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}     # a hook's name another repo
    # without autocrlf, which would turn the scripts into CRLF: the real address serves them with LF
    run(["git", "-c", "core.autocrlf=false", "archive", "--prefix=cachewarmer/", "-o", str(archive), "HEAD"], env, cwd=ROOT,
        check=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as release:
            release.extractall(archive.parent)
    else:
        with tarfile.open(archive) as release:
            release.extractall(archive.parent, filter="data")
    if fault != "none":
        put_in(fault, archive.parent / "cachewarmer")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(archive.parent / "cachewarmer"))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()        # how soon it sees the end
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()


def typed(line, env, **kwargs):
    """A line typed into the PowerShell that every Windows has, elsewhere into a new bash, on a Mac a zsh, that reads its
    profile as a terminal's does; in this environment and no other. Without a terminal it complains on stderr: judge only
    stdout."""
    if not WINDOWS:
        return run(["/bin/zsh" if MAC else "bash", "-ic", line], env, stdin=subprocess.DEVNULL, **kwargs)
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return run([str(powershell), "-NoProfile", "-Command", line], env, stdin=subprocess.DEVNULL, **kwargs)


def script_line(address, name):
    """The line a stranger pastes on this system, for the script of this name at this address."""
    return f"irm {address}/{name}.ps1 | iex" if WINDOWS else f"curl -fsSL {address}/{name}.sh | sh"


def tasks():
    """What Windows says of the two tasks, which is also shown: {name: the program it starts}."""
    line = ("Get-ScheduledTask -TaskName " + ", ".join(f"'{name}'" for name in TASKS) + " | ForEach-Object { "
            "$info = $_ | Get-ScheduledTaskInfo; '{0}: {1} | {2}, {3}, last run {4}, last result {5}, next run {6}' -f "
            "$_.TaskName, $_.Actions[0].Execute, $_.State, $_.Principal.LogonType, $info.LastRunTime, $info.LastTaskResult, "
            "$info.NextRunTime }")
    said = typed(line, dict(os.environ)).stdout.splitlines()
    return dict(task.split(" | ")[0].split(": ", 1) for task in said if task.startswith(TASKS))


def retention():
    """The account's PI_CACHE_RETENTION; None: it has none."""
    done = typed("[Environment]::GetEnvironmentVariable('PI_CACHE_RETENTION', 'User')", dict(os.environ))
    assert done.returncode == 0, "Windows did not say what PI_CACHE_RETENTION of the account is"
    return done.stdout.removesuffix("\n") if done.stdout else None


def agent(label):
    """What a Mac says of this LaunchAgent, which is also shown; exit 0: it is loaded."""
    return run(["launchctl", "print", f"gui/{os.getuid()}/{label}"])


def agent_file(label):
    return Path(os.environ["HOME"]) / f"Library/LaunchAgents/{label}.plist"


def mac_icon():
    """As `linux_icon`. `ps` gives the words of a command in one line, and a folder may have a space: so the whole path is
    looked for, as a word."""
    done = run(["ps", "-A", "-ww", "-o", "pid=", "-o", "command="])
    assert done.returncode == 0, "ps did not say which processes there are"
    processes = [line.split(None, 1) for line in done.stdout.splitlines()]
    return {number: command[0].strip() for number, *command in processes
            if command and f" {HOME / 'tray.pyw'} " in f" {command[0]} "}


def linux_icon():
    """{process id: command line} of the icon: one process."""
    found = {}
    for process in PROCESSES.iterdir():
        try:
            words = os.fsdecode((process / "cmdline").read_bytes()).split("\0") if process.name.isdigit() else []
        except OSError:                 # it ended meanwhile
            continue
        if str(HOME / "tray.pyw") in words:
            found[process.name] = " ".join(words).strip()
    return found


def unix_icon():
    return mac_icon() if MAC else linux_icon()


def unix_traces():
    if MAC:
        scheduled = [agent_file(label) for label in AGENTS]
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        scheduled = [config / name for name in LINUX_FILES]
    found = [str(path) for path in (*scheduled, *(HOME / name for name in LINUX_INSTALLED)) if os.path.lexists(path)]
    if MAC:
        found += [f"the loaded LaunchAgent {label}" for label in AGENTS if agent(label).returncode == 0]
    lines = (profile(os.environ) or b"").splitlines()
    found += [f"the line in {profile_name()}: {line.decode()}" for line in PROFILE_LINES if line in lines]
    return found + [f"the process {line}" for line in unix_icon().values()]


def tasks_and_icon():
    """What Windows has now: (the names of the tasks, {process id: (its parent's, command line)} of the icon, whose venv makes
    it two)."""
    line = ("$ErrorActionPreference = 'Stop'; "
            "Get-ScheduledTask -TaskName 'CacheWarmer*' | ForEach-Object { 'task ' + $_.TaskName }; "
            "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine } | "
            "ForEach-Object { 'process ' + $_.ProcessId + ' ' + $_.ParentProcessId + ' ' + $_.CommandLine }; 'that is all'")
    said = typed(line, dict(os.environ)).stdout.splitlines()
    assert said[-1:] == ["that is all"], "Windows did not say which tasks and processes there are"
    tray = str(HOME / "tray.pyw").replace("/", "\\").lower()
    processes = [trace.split(" ", 3)[1:] for trace in said if trace.startswith("process ")]
    return ([trace.removeprefix("task ") for trace in said if trace.startswith("task ")],
            {number: (parent, line) for number, parent, line in processes if tray in line.replace("/", "\\").lower()})


def icon_processes():
    """{process id: its parent's} of the icon, elsewhere than on Windows without the parent's. There must be one at least."""
    found = {number: parent for number, (parent, _) in tasks_and_icon()[1].items()} if WINDOWS else dict.fromkeys(unix_icon())
    assert found, "no process of the icon runs"
    return found


def traces():
    """All that an install leaves and is there now, each named. Settings, logs and day files are none."""
    if not WINDOWS:
        return unix_traces()
    names, icon = tasks_and_icon()
    link = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/CacheWarmer.lnk"
    found = [*(f"the task {name}" for name in names), *(f"the process {line}" for _, line in icon.values())]
    found += [str(path) for path in (link, *(HOME / name for name in INSTALLED)) if os.path.lexists(path)]
    if retention() == "long":
        found.append("PI_CACHE_RETENTION of the account, which is long")
    return found


def names(env):
    """What an install would add to: the top of the user folder, and its own folders in the temporary one."""
    user, temp = (env["USERPROFILE"], env.get("TMP") or env["TEMP"]) if WINDOWS else (env["HOME"], env.get("TMPDIR") or "/tmp")
    return {*Path(user).iterdir(), *Path(temp).glob("cachewarmer-*")}


def profile_name():
    """The file that a new terminal reads, and that install.sh picks by the SHELL which `stranger` sets."""
    return "~/.zshrc" if MAC else "~/.bashrc"


def profile(env):
    """What that file holds, to the byte; None: there is none."""
    path = Path(env["HOME"]) / profile_name().removeprefix("~/")
    return path.read_bytes() if path.exists() else None


def cache_setting(env):
    """Where the install switches the 1-hour cache on: the variable of the account, elsewhere all of the profile."""
    return retention() if WINDOWS else profile(env)


def new_terminal(env):
    """What a new terminal has as PI_CACHE_RETENTION, as lines: none where it has no such variable."""
    return terminal_by_explorer(env) if WINDOWS else typed("printenv PI_CACHE_RETENTION", env).stdout.splitlines()


def terminal_by_explorer(env):
    """As `new_terminal`. A terminal that a person opens on Windows has the environment of the Explorer that runs, and so has a
    file that is opened through it; `env` does not reach it."""
    # one that hangs may still hold the folder: that must not hide the sentence below
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        script = Path(folder).resolve() / "terminal.cmd"
        script.write_text(ASKS, encoding="ascii", newline="\r\n")
        until = time.monotonic() + TERMINAL_WITHIN
        with contextlib.suppress(subprocess.TimeoutExpired):        # its exit code says nothing either: only the answer counts
            run(["explorer.exe", str(script)], env, timeout=TERMINAL_WITHIN)
        while not (script.parent / ANSWER).exists():
            rest = until - time.monotonic()
            assert rest > 0, f"no new terminal answered within {TERMINAL_WITHIN} seconds after Explorer was asked to open one"
            if left() <= 0:
                raise TimeUp("no new terminal answered so far")
            time.sleep(min(0.2, rest, left()))
        has = answered(script.parent)
    print(f"a new terminal has PI_CACHE_RETENTION: {has or 'none'}", flush=True)
    return has


def answered(folder):
    lines = [line.partition("=") for line in (folder / ANSWER).read_text(encoding="utf-8", errors="replace").splitlines()]
    return [value for name, _, value in lines if name.upper() == "PI_CACHE_RETENTION"]      # `set` also lists longer names


def own_python(windowed=False):
    """The Python of the program's own environment."""
    if not WINDOWS:
        return HOME / "venv/bin/python"
    return HOME / "venv/Scripts" / ("pythonw.exe" if windowed else "python.exe")


def before_prime(address, env):
    print("a. The install line before Prime is there: the one sentence, and no trace of an install", flush=True)
    before, had = names(env), None if WINDOWS else profile(env)
    done = typed(script_line(address, "install"), env)
    said = done.stdout.splitlines()
    changed = sorted(map(str, names(env) ^ before))
    faults = []
    if said != [NO_PRIME]:
        faults.append(f"it did not say the one sentence, but {said}")
    if not WINDOWS and done.returncode != 1:
        faults.append(f"it ended with exit {done.returncode}, not 1")
    if not WINDOWS and profile(env) != had:
        faults.append(f"{profile_name()} is not as it was")
    if changed:
        faults.append(f"not there before, or gone: {', '.join(changed)}")
    if found := traces():
        faults.append(f"traces of an install: {', '.join(found)}")
    assert not faults, "a. " + "; ".join(faults)


def real_prime(env):
    """Returns `cache_setting` after it: what Prime's line changed there is not CacheWarmer's."""
    print("b. Prime by its own public line, not opened", flush=True)
    typed(script_line(PRIME_ADDRESS, "install"), env, timeout=600)
    assert PRIME.is_file(), f"b. Prime's line left no {PRIME}"
    try:
        run([str(PRIME), "sessions", "--json"], env, timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:           # an answer too: what a Prime that was never opened does
        print("prime-agent sessions --json gave no answer in 60 seconds; what it said so far is above", flush=True)
    return cache_setting(env)


def pythons(env):
    """Every Python that install.sh could take on this Mac, but for those of macOS and of CacheWarmer. A folder that comes up
    twice, also by a link, counts once."""
    folders = [folder for folder in env.get("PATH", "").split(os.pathsep) if os.path.isabs(folder)]
    folders += [folder for place in PYTHON_PLACES for folder in glob.glob(place)]
    return [path for folder in dict.fromkeys(map(os.path.realpath, folders)) if folder not in MACOS_FOLDERS
            for path in (os.path.join(folder, name) for name in PYTHON_NAMES) if os.path.isfile(path)]


@contextlib.contextmanager
def no_python_of_its_own(env):
    """In here this Mac has no Python that install.sh could take. All are back afterwards, however this ends."""
    found, stuck = pythons(env), []
    try:
        for python in found:
            print(f"a Python of the runner, out of the way during this step: {python}", flush=True)
            done = run(["sudo", "mv", python, python + ASIDE])
            assert done.returncode == 0, f"{python} could not be moved out of the way"
        yield
    finally:
        for python in found:
            if os.path.lexists(python + ASIDE):
                # a time of its own: the walk's may be over. One that hangs does not keep the others away
                with contextlib.suppress(TimeUp), allowed(AFTERWARDS_WITHIN):
                    run(["sudo", "mv", python + ASIDE, python])
            if not os.path.lexists(python):
                stuck.append(python)
                print(f"not put back: {python}", flush=True)
    assert not stuck, f"not put back: {', '.join(stuck)}"


def pictures():
    """The folder that the workflow keeps."""
    return Path(os.environ["RUNNER_TEMP"]) / "pictures"


def may_fail(what, args, timeout):
    """Runs a command that only shows something: when it fails, one line says so, and the walk goes on."""
    try:
        code = run(args, timeout=timeout).returncode
        fault = f"exit {code}" if code else None
    except (TimeUp, OSError, subprocess.TimeoutExpired) as error:
        fault = error
    if fault:
        print(f"{what} failed, which is no fault of the walk: {fault}", flush=True)


@contextlib.contextmanager
def pictures_of_the_install():
    """In here a Mac's screen is taken from the moment the background check's plist is there. The thread that does it ends with
    this, also when what is in here fails. It must not use `allowed`, whose time is that of all threads."""
    over = threading.Event()

    def take():
        try:
            while not over.wait(PLIST_EVERY):
                if agent_file(AGENTS[0]).exists():
                    break
            pictures().mkdir(parents=True, exist_ok=True)
            for number in range(1, PICTURES + 1):
                if over.is_set():
                    return
                began, picture = time.monotonic(), pictures() / f"mac-install-{number}.png"
                may_fail(f"picture {number} of the install", ["/usr/sbin/screencapture", "-x", str(picture)], PICTURE_WITHIN)
                over.wait(max(0, began + PICTURE_EVERY - time.monotonic()))
        except Exception as error:          # it would end only this thread
            print(f"the pictures of the install failed, which is no fault of the walk: {type(error).__name__}: {error}", flush=True)

    thread = threading.Thread(target=take, name=PHOTOGRAPHER, daemon=True)
    thread.start()
    try:
        yield
    finally:
        over.set()
        thread.join()


def background_items():
    """By a shell that stays the parent: nobody but root may end `sudo`, so `run` would wait for one that hangs for ever."""
    print("macOS' own list of background items, now that the install line has run:", flush=True)
    may_fail("the list of background items", ["/bin/sh", "-c", "sudo sfltool dumpbtm; exit $?"], ITEMS_WITHIN)


def install_line(address, archive, env):
    print("c. The install line, with a yes to the 1-hour cache" + (", on a Mac without a Python of its own" if MAC else ""),
          flush=True)
    if not MAC:
        return type_install(address, archive, env)
    with no_python_of_its_own(env), pictures_of_the_install():
        return type_install(address, archive, env)


def type_install(address, archive, env):
    env = {**env, "CACHEWARMER_ZIP": str(archive), "CACHEWARMER_ONE_HOUR": "yes"}
    return typed(script_line(address, "install"), env, timeout=600)


def line_for_crontab(address, archive, env, had):
    """Step c without a user session. `had`: what `crontab -l` answered before."""
    done = install_line(address, archive, env)
    said, faults = done.stdout.splitlines(), []
    line = next((line for line in said if line.startswith(CRONTAB_BEGINS)), None)
    if line is None:
        faults.append(f"the install printed no line that begins with {CRONTAB_BEGINS}")
    if said[-1:] != [ADD_THE_LINE]:
        faults.append(f"the last line of the install is: {said[-1] if said else ''}")
    if done.returncode != 3:
        faults.append(f"the install ended with exit {done.returncode}, not 3")
    assert not faults, "c. " + "; ".join(faults)
    done = run(["crontab", "-"], input=(had.stdout if had.returncode == 0 else "") + line + "\n")
    assert done.returncode == 0, f"c. crontab did not take the printed line: exit {done.returncode}"


def works_by_cron(address, archive, env):
    print("d. The same install line once more, now that cron runs the check", flush=True)
    all_works(type_install(address, archive, env), env)


def all_works(done, env):
    print("d. CacheWarmer runs, every line of doctor is ok, " + (
        "the tasks start its own Python without a window, " if WINDOWS else "") + "and a new terminal is on the 1-hour cache",
          flush=True)
    if MAC:
        print(f"the Python that the install took: {python_home()}", flush=True)
    works(done, env)


def python_home():
    """The line of the program's own environment that names the Python it was made with."""
    try:
        lines = (HOME / "venv/pyvenv.cfg").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    return next((line for line in lines if line.startswith("home = ")), "no pyvenv.cfg names it")


def works(done, env):
    """All that step d asks, each once. `done`: the install line."""
    last = (done.stdout.splitlines() or [""])[-1]
    assert last.startswith("CacheWarmer is running."), f"the last line of the install is: {last}"
    if MAC:
        home = python_home()
        assert HOME / "python" in Path(home.removeprefix("home = ")).parents, (
            f"CacheWarmer's environment is not made with the Python that uv brought into {HOME / 'python'}: {home}")
    has = new_terminal(env)
    assert has == ["long"], f"PI_CACHE_RETENTION of a new terminal is not long, but {has or 'none'}"
    ok(doctor(env, own_python(), terminal=not WINDOWS), 0, 1, 2, 3)
    if not WINDOWS:
        return
    found = tasks()
    for name in TASKS:
        program = found.get(name)
        assert program and Path(program) == own_python(windowed=True), f"the task {name} starts {program}"


def last_own_check():
    """When the minute task, elsewhere the timer's service, the LaunchAgent or cron, last got a check through; None:
    never."""
    try:
        return (HOME / ("last_minute_check" if WINDOWS else "last_check")).stat().st_mtime_ns
    except FileNotFoundError:
        return None


def stand_in(folder):
    """Makes a program in this folder that is tests/fake_prime.py with the folder as its FAKE_DIR, which no scheduler passes
    on. Returns its path."""
    fake = str(ROOT / "tests/fake_prime.py")
    if not WINDOWS:
        program = folder / "prime-agent"
        program.write_text(f"#!/bin/sh\nexport FAKE_DIR={shlex.quote(str(folder))}\n"
                           f'exec {shlex.quote(sys.executable)} {shlex.quote(fake)} "$@"\n', encoding="utf-8", newline="\n")
        program.chmod(0o755)
        return program
    from pip._vendor.distlib.scripts import ScriptMaker         # it makes the .exe that pip makes for a program
    source = folder / "source/prime-agent.py"           # not in the folder itself: ScriptMaker takes it for made there
    source.parent.mkdir()
    source.write_text(f"#!python\nimport os, runpy\nos.environ['FAKE_DIR'] = {str(folder)!r}\n"
                      f"runpy.run_path({fake!r}, run_name='__main__')\n", encoding="utf-8")
    made, = ScriptMaker(str(source.parent), str(folder)).make(source.name)
    return Path(made)


@contextlib.contextmanager
def still_session(minutes):
    """Prime's program is moved aside, and the stand-in is in its place, with one session that is still for so many minutes.
    Gives the folder in which it records what it is asked. That folder stays: a check may still be running the program."""
    folder, aside = PRIME.with_name(STAND_IN), PRIME.with_name(f"{PRIME.name}.real")
    folder.mkdir()

    def listed(idle):
        modified = datetime.now(timezone.utc) - timedelta(minutes=idle)
        return json.dumps({"sessions": [{
            "id": STILL, "sessionId": "durable-still", "sessionName": "still", "cwd": str(folder), "activity": "idle",
            "rlmDepth": 0, "lifecycle": "live", "modified": modified.isoformat().replace("+00:00", "Z")}]})
    (folder / "sessions.json").write_text(listed(minutes), encoding="utf-8")
    # at the first send the session has answered: else the next minute check rightly pings it again
    (folder / "plan.json").write_text(json.dumps([{"files": {"sessions.json": listed(0)}}]), encoding="utf-8")
    made = stand_in(folder)
    PRIME.rename(aside)         # a link stays a link, and Windows renames a program also while it runs
    try:
        made.rename(PRIME)
        yield folder
    finally:
        if os.path.lexists(PRIME):
            PRIME.rename(made)
        aside.rename(PRIME)


def recorded(folder, name):
    """The calls that the stand-in recorded in this file of its folder."""
    path = folder / name
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def one_ping(who, folder):
    """The checks that count came through: they sent one ping, to the still session."""
    until = time.monotonic() + min(PING_WITHIN if WINDOWS else 0, left())
    while not (sent := recorded(folder, "sent.jsonl")) and (rest := until - time.monotonic()) > 0:
        time.sleep(min(1, rest))
    good = [call for call in sent if call[:3] == ["send", "--follow-up", STILL] and len(call) == 4 and call[3].startswith(PING)]
    assert len(sent) == len(good) == 1, (f"e. pings that the checks of {who} sent: {len(sent)}; wanted is one, to {STILL}, that "
                                         f"begins with `{PING}`; sent: {json.dumps(sent)}")
    print(f"the one ping that the checks of {who} sent: {json.dumps(sent[0])}", flush=True)


def process_name(number):
    """The program of this process, with its number, which is all that is left when it has ended."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    process = wintypes.HANDLE(kernel32.OpenProcess(0x1000, False, number))          # PROCESS_QUERY_LIMITED_INFORMATION
    path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    if process:
        kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
        kernel32.CloseHandle(process)
    return f"{path.value or 'one that has ended'} ({number})"


def windows():
    """All top-level windows of Windows now: [(handle, class, title, visible, process)]. The process is named only for a visible
    console. What fails in here raises: ctypes would drop an error inside the callback, so that one only collects."""
    import ctypes
    from ctypes import wintypes
    user32, handles, found = ctypes.WinDLL("user32", use_last_error=True), [], []
    collect = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(lambda handle, _: handles.append(handle) or True)
    if not user32.EnumWindows(collect, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    for handle in handles:
        window, process = wintypes.HWND(handle), wintypes.DWORD()
        kind, title = ctypes.create_unicode_buffer(257), ctypes.create_unicode_buffer(257)
        if not user32.GetClassNameW(window, kind, 257):
            if ctypes.get_last_error() == 1400:         # ERROR_INVALID_WINDOW_HANDLE: it closed meanwhile
                continue
            raise ctypes.WinError(ctypes.get_last_error())
        user32.GetWindowTextW(window, title, 257)
        user32.GetWindowThreadProcessId(window, ctypes.byref(process))
        visible = bool(user32.IsWindowVisible(window))
        named = process_name(process.value) if visible and kind.value in CONSOLES else str(process.value)
        found.append((handle, kind.value, title.value, visible, named))
    return found


@contextlib.contextmanager
def no_console_window():
    """Fails when a console window shows in here that was not there before. The looking has a thread of its own, because it
    may only flash up; the thread ends with this, also when what is in here fails, and what it saw is then printed."""
    faults, looks, over = [], 0, threading.Event()

    def consoles():
        return [window for window in windows() if window[1] in CONSOLES]

    def failed(sentence):
        faults.append(sentence)
        print(sentence, flush=True)

    def watch():
        nonlocal looks
        try:
            last = False
            while not last:
                last = over.is_set()            # one more look after the end, so there is always one
                for handle, kind, title, visible, process in consoles():
                    if visible and handle not in known:
                        known.add(handle)
                        failed(f"a console window showed: class {kind}, title `{title}`, process {process}")
                looks += 1
                over.wait(LOOK_EVERY)
        except Exception as error:          # it would end only this thread
            failed(f"look {looks + 1} for console windows failed: {type(error).__name__}: {error}")

    try:
        known = {handle for handle, *_ in consoles()}
    except Exception as error:
        raise AssertionError(f"e. the first look for console windows failed: {type(error).__name__}: {error}") from error
    thread = threading.Thread(target=watch, name=WATCH, daemon=True)
    thread.start()
    try:
        yield
    finally:
        over.set()
        thread.join()
    assert not faults, "e. " + "; ".join(faults)
    print(f"no console window showed in {looks} looks", flush=True)


def own_checks(who=None):
    """`who`: who runs the check where it is not the system's own scheduler."""
    if WINDOWS:
        print("e. The minute task's own next checks come through, nobody starts them, and no console window shows", flush=True)
        who, wanted, within = f"the minute task {TASKS[1]}", OWN_CHECKS, OWN_CHECKS_WITHIN
    else:
        who = who or (AGENTS[0] if MAC else "cachewarmer.timer")
        print(f"e. The next quarter hour of {who} comes through, and nobody starts it", flush=True)
        wanted, within = TIMER_CHECKS, TIMER_CHECKS_WITHIN
    if MAC:             # each minute of a wait for nothing counts ten there; on Linux the walk is long enough for the next one
        quarter, rest = until_quarter(datetime.now()), left()
        assert quarter < rest, (f"e. the next quarter hour comes in {quarter} seconds, and the walk has only {int(rest)} left: the "
                                "Mac's runner came too late, which is no fault of CacheWarmer. `Re-run all jobs` repeats the run")
    with (still_session(STILL_FOR_MINUTE_TASK if WINDOWS else STILL_FOR) as folder,
          no_console_window() if WINDOWS else contextlib.nullcontext()):
        seen = last_own_check()             # one from before, the install's own too, never saw the stand-in
        came, began = 0, time.monotonic()
        while came < wanted:
            waited = time.monotonic() - began
            assert waited < within, f"e. {who} got {came} of {wanted} checks through by itself in {within} seconds"
            rest = left()
            if rest <= 0:
                raise TimeUp(f"{who} got {came} of {wanted} checks through by itself in {waited:.0f} seconds")
            time.sleep(min(1, rest))
            now = last_own_check()
            if now in (seen, None):
                continue
            seen = now
            # one that was running when the stand-in came. The minute check asks for no schedules: there the second one saw it
            if not WINDOWS and not (recorded(folder, "schedules.jsonl") or recorded(folder, "sent.jsonl")):
                print(f"a check after {time.monotonic() - began:.0f} seconds does not count: it asked real Prime", flush=True)
                continue
            came += 1
            print(f"check {came} came after {time.monotonic() - began:.0f} seconds", flush=True)
        one_ping(who, folder)


def icon_clicked(env):
    print("f. " + ("The installed icon is clicked, Open CacheWarmer is chosen, its window opens" if MAC else
                   "A click on the installed icon opens its window")
          + ", the screen gives a picture of it, and the log has no error of the two", flush=True)
    icon = icon_processes()
    system = "windows" if WINDOWS else "mac" if MAC else "linux"
    picture = pictures() / f"{system}.png"
    done = run([str(own_python()), str(ROOT / "tests/ci_tray.py"), str(picture), *icon], env)
    assert done.returncode == 0, f"f. ci_tray.py ended with exit {done.returncode}: {(done.stderr.splitlines() or [''])[-1]}"
    log = (HOME / "cachewarmer.log").read_text(encoding="utf-8", errors="replace").splitlines()
    faults = [line for line in log if "window: " in line or "tray stopped: " in line]
    assert not faults, f"f. the log has: {'; '.join(faults)}"


def settings():
    """(the ids switched off, until when all is paused) as state.json has them; none of both where no file reads."""
    try:
        state = json.loads((HOME / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], None
    return state.get("off", []), state.get("paused_until")


def not_kept(kept):
    """What of these `settings` is gone or another now, each named."""
    (off, until), (now_off, now_until) = kept, settings()
    faults = [f"state.json does not have {key} in off any more" for key in off if key not in now_off]
    if now_until != until:
        faults.append(f"state.json has a pause until {now_until}, not until {until}")
    return faults


def pause(env):
    """A setting that an update and the removal must leave: all is paused. Returns the `settings` with it."""
    until = (datetime.now().astimezone() + timedelta(hours=20)).isoformat(timespec="minutes")
    done = run([str(own_python()), str(HOME / "cachewarmer.py"), "pause", "--until", until,
                "--by", "the user"], env)
    kept = settings()
    assert done.returncode == 0 and kept[1], f"the pause until {until} was not set"
    return kept


def update(address, archive, env):
    """Returns the `settings` that it set and the update kept."""
    print("g. The same install line updates: a switch and a pause are still there, and one new icon runs", flush=True)
    done = run([str(own_python()), str(HOME / "cachewarmer.py"), "set", SWITCHED, "off", "--by", "the user"], env)
    kept = pause(env)
    assert done.returncode == 0 and SWITCHED in kept[0], f"{SWITCHED} was not switched off"
    old, had = icon_processes(), None if WINDOWS else profile(env)
    done = type_install(address, archive, env)
    works(done, env)
    faults = not_kept(kept)
    if not any(line.startswith("Updating CacheWarmer in ") for line in done.stdout.splitlines()):
        faults.append("the install line did not say that it is updating")
    if not WINDOWS and profile(env) != had:
        faults.append(f"{profile_name()} is not as it was before the update")
    icon = icon_processes()
    icons = [number for number, parent in icon.items() if parent not in icon]       # on Windows one icon is a parent and its child
    if len(icons) != 1:
        faults.append(f"{len(icons)} icons run, not one: the processes {', '.join(icons)}")
    if stayed := [number for number in icon if number in old]:
        faults.append(f"the icon from before the update still runs: the process {', '.join(stayed)}")
    assert not faults, "; ".join(faults)
    return kept


def remove_line(address, env, before, kept, *crontab):
    """`before`: what `cache_setting` was before the install. `kept`: the `settings` that must be left. `crontab`: the
    sentence on the line in it, where there is one."""
    print("h. The remove line: no trace of the install is left, and the settings and the log are", flush=True)
    done = typed(script_line(address, "uninstall"), env)
    said = done.stdout.splitlines()
    faults = [line for line in done.stderr.splitlines() if line.startswith("Removal stopped: ")]
    wanted = [REMOVED.format(HOME), *crontab, SWITCHED_OFF, *([] if WINDOWS else [NEW_TERMINAL])]
    if said != wanted:
        faults.append(f"it did not say {wanted}, but {said}")
    if not WINDOWS and done.returncode != 0:
        faults.append(f"it ended with exit {done.returncode}, not 0")
    if found := traces():
        faults.append(f"still there: {', '.join(found)}")
    if (now := cache_setting(env)) != before:
        faults.append(f"PI_CACHE_RETENTION of the account is {now}, and was {before} before the install" if WINDOWS else
                      f"{profile_name()} is not as it was before the install line")
    if (has := new_terminal(env)) != ([before] if WINDOWS and before else []):
        faults.append(f"a new terminal still has PI_CACHE_RETENTION: {has}" if has else
                      f"a new terminal has no PI_CACHE_RETENTION, which was {before} before the install")
    faults += not_kept(kept)
    if not (HOME / "cachewarmer.log").is_file():
        faults.append("cachewarmer.log is gone")
    assert not faults, "h. " + "; ".join(faults)
    said = typed(script_line(address, "uninstall"), env).stdout.splitlines()
    assert said == [ABSENT, *crontab], f"h. typed once more, it did not say {[ABSENT, *crontab]}, but {said}"


def stranger(way):
    """`way`: `walk` or `crontab_walk`."""
    # the test variables would make an install that leaves out what is looked at here
    env = {key: value for key, value in os.environ.items() if key not in ("CACHEWARMER_DIR", "CACHEWARMER_NO_START")}
    if not WINDOWS:
        env["SHELL"] = "/bin/zsh" if MAC else "/bin/bash"       # as a login has it: by it the script finds the profile
        env.pop("PI_CACHE_RETENTION", None)         # a new terminal must have it from the profile
        env.pop("ZDOTDIR", None)                    # it would name another folder for zsh's profile
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / ("cachewarmer.zip" if WINDOWS else "cachewarmer.tar.gz")
        with served(archive) as address:
            way(address, archive, env)
    print("ok")


def timed(letter, step, *args):
    """A step of the walk, and how long it took, also when it failed: what it says then begins with its letter. None begins
    when the time of the walk is over."""
    def used():
        return f"{walk_within() - left():.0f} of the walk's {walk_within()} seconds are used"
    assert left() > 0, f"{letter}. this step was not begun: {used()}"
    began = time.monotonic()
    try:
        return step(*args)
    except TimeUp as cut:
        raise AssertionError(f"{letter}. this step was cut, {used()}; {cut}") from None
    except AssertionError as failed:
        if str(failed).startswith(f"{letter}. "):
            raise
        raise AssertionError(f"{letter}. {failed}") from failed
    finally:
        print(f"step {letter} took {time.monotonic() - began:.0f} seconds", flush=True)


@contextlib.contextmanager
def all_steps():
    """Around the steps of a walk: their time together, and the logs when one fails."""
    try:
        with allowed(walk_within()):
            try:
                yield
            finally:
                print(f"the walk took {walk_within() - left():.0f} of its {walk_within()} seconds", flush=True)
    except Exception:
        show_logs()
        raise


def walk(address, archive, env):
    with all_steps():
        timed("a", before_prime, address, env)
        before = timed("b", real_prime, env)
        done = timed("c", install_line, address, archive, env)
        if MAC:
            background_items()
        timed("d", all_works, done, env)
        timed("e", own_checks)
        timed("f", icon_clicked, env)
        kept = timed("g", update, address, archive, env)
        timed("h", remove_line, address, env, before, kept)


def crontab_walk(address, archive, env):
    """Linux without a user session and without a screen: cron runs the check."""
    env = {key: value for key, value in env.items() if key not in SESSION_AND_SCREEN}
    with allowed(AFTERWARDS_WITHIN):
        had = run(["crontab", "-l"])
    try:
        with all_steps():
            timed("a", before_prime, address, env)
            before = timed("b", real_prime, env)
            timed("c", line_for_crontab, address, archive, env, had)
            timed("e", own_checks, "cron")
            timed("d", works_by_cron, address, archive, env)
            timed("h", lambda: remove_line(address, env, before, pause(env), CRONTAB_LEFT))
    finally:                    # after the logs, which show the crontab as the failed step had it
        with allowed(AFTERWARDS_WITHIN):
            restore_crontab(had)


def main(args=()):
    if args and (list(args) != ["crontab"] or WINDOWS or MAC):
        sys.exit(f"ci_install.py takes no argument but crontab, and that on Linux only; given: {' '.join(args)}.")
    assert not HOME.exists(), f"{HOME} is already there: not a fresh runner"
    stranger(crontab_walk if args else walk)


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")        # what a command printed is shown, also what this window has no letter for
    main(sys.argv[1:])
