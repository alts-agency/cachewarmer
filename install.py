"""Install CacheWarmer on this machine.

    python install.py            copy cachewarmer.py to ~/.cachewarmer, run it every 15 minutes and print what
                                 cachewarmer.py doctor finds
    python install.py --tray     the same, and tray.pyw and assets/ there, its icon from login (the machine you sit at)
    python install.py --tray --prove     the same, then it starts the check once (on Windows both checks), waits until it
                                 got through and says as its last line whether CacheWarmer runs. Exit 0: it does;
                                 3: installed, but something does not work yet; 4: the install stopped
    python install.py --prove    the same without the icon, on macOS and Linux
    python install.py --uninstall

Two lines do more than this file. The first brings the release and a Python environment, and runs this file from there; it
also updates. The second also stops the tray and removes the program, and needs no Python. On Windows, in PowerShell:

    irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.ps1 | iex
    irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/uninstall.ps1 | iex

On macOS and Linux, in a terminal:

    curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.sh | sh
    curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/uninstall.sh | sh

The 15-minute run is the system's own: a scheduled task "CacheWarmer" on Windows, a LaunchAgent on macOS, a systemd
user timer on Linux (without systemd the line for your crontab is printed).

For tests, only together: CACHEWARMER_DIR (a folder in place of ~/.cachewarmer) and CACHEWARMER_NO_START=1 (only the files
are copied; what else the command would do is left out, and said).
"""
import argparse
import base64
import io
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from importlib import util
from pathlib import Path

import cachewarmer

HERE = Path(__file__).resolve().parent
# the real home, not `cachewarmer.HOME`: CACHEWARMER_HOME is only the tests' override, the tasks do not carry it, so the
# installer puts the program where they look. CACHEWARMER_DIR counts only with CACHEWARMER_NO_START=1 (`main`): no task
# ever names that folder
TEST_DIR, TEST_NO_START = "CACHEWARMER_DIR", "CACHEWARMER_NO_START"
HOME = Path(os.environ.get(TEST_DIR) or Path.home() / ".cachewarmer").absolute()
TASK, NO_WINDOW = cachewarmer.TASK, cachewarmer.NO_WINDOW
TRAY_AGENT = "com.cachewarmer.tray"
STAMPS = {TASK: "last_check", cachewarmer.SHORT_TASK: "last_minute_check"}      # what each task's check touches
CHECKS_WITHIN, TRAY_WITHIN = 90, 30      # seconds that --prove waits for them
TRAY_STAYS = 10          # seconds that a tray seen on macOS or Linux must run on: one that fails is there at first too
DESKTOP_ASKED = 5        # times, a second apart, before its no counts: a desktop may still be starting
PROCESSES = Path("/proc")                # Linux
RUNNING = "CacheWarmer is running."
MADE, CRON, NO_SCHEDULE = "made", "cron", "none"             # what --prove finds to start the checks
TK_PACKAGE = "your system's package for it (Debian, Ubuntu: python3-tk; Homebrew: python-tk)"
# what a login shell has and launchd, systemd, cron and a desktop's autostart do not: copied into what is made here
CARRIED = ("PATH", "TMPDIR", cachewarmer.CACHE_VAR, "CACHEWARMER_PRIME", "CACHEWARMER_T3", "PRIME_AGENT_CODING_AGENT_DIR",
           "PRIME_AGENT_DAEMON_SOCKET")


def put(source, target):
    """Copy beside the place and move it there whole: a check that starts in between imports the old file or the new one,
    never half of one."""
    beside = target.with_name(target.name + ".new")
    shutil.copyfile(source, beside)
    try:
        cachewarmer.replace_retrying(beside, target)
    except OSError:
        beside.unlink(missing_ok=True)
        raise


def quoted(text):
    """A PowerShell single-quoted string, which the curly quotes U+2018 to U+201B end as well."""
    text = str(text)
    for quote in "'" + "".join(map(chr, range(0x2018, 0x201C))):
        text = text.replace(quote, quote * 2)
    return "'" + text + "'"


def pythonw():
    return Path(sys.executable).with_name("pythonw.exe")


def shortcut():
    return Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/CacheWarmer.lnk"


def task_script():
    """Where Prime's daemon has a task, run as it does (so also when logged off, if it does that).
    Otherwise only while logged on, which needs no rights."""
    argument = f'"{HOME / "cachewarmer.py"}" check'
    return f"""$ErrorActionPreference = 'Stop'
$daemon = Get-ScheduledTask -TaskName 'prime-agent daemon' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($daemon) {{ $principal = $daemon.Principal }}
else {{ $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\\$env:USERNAME" -LogonType Interactive -RunLevel Limited }}
$action = New-ScheduledTaskAction -Execute {quoted(pythonw())} -Argument {quoted(argument)}
$now = Get-Date
$start = $now.Date.AddHours($now.Hour).AddMinutes(([math]::Floor($now.Minute / 15) + 1) * 15)
$trigger = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Minutes 15)
$settings = New-ScheduledTaskSettingsSet -Priority 5 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName '{TASK}' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
$short = New-ScheduledTaskAction -Execute {quoted(pythonw())} -Argument {quoted(argument + " --short")}
$every = New-ScheduledTaskTrigger -Once -At $now.AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
$brief = New-ScheduledTaskSettingsSet -Priority 5 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName '{cachewarmer.SHORT_TASK}' -Action $short -Trigger $every -Principal $principal -Settings $brief -Force | Out-Null
$made = Get-ScheduledTask -TaskName '{TASK}'
"task {TASK}: $($made.Principal.UserId), $($made.Principal.LogonType), first run $start"
"""


def shortcut_script():
    return ("$ErrorActionPreference = 'Stop';"
            f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({quoted(shortcut())});"
            f"$s.TargetPath = {quoted(pythonw())};"
            f"$s.Arguments = {quoted(chr(34) + str(HOME / 'tray.pyw') + chr(34))};"
            f"$s.WorkingDirectory = {quoted(HOME)};"
            f"$s.IconLocation = {quoted(str(HOME / 'assets/cachewarmer.ico') + ',0')};"
            "$s.Save()")


def uninstall_script():
    return ("$ErrorActionPreference = 'Stop';"
            f"if (Get-ScheduledTask -TaskName '{TASK}' -ErrorAction SilentlyContinue) "
            f"{{ Unregister-ScheduledTask -TaskName '{TASK}' -Confirm:$false }};"
            f"if (Get-ScheduledTask -TaskName '{cachewarmer.SHORT_TASK}' -ErrorAction SilentlyContinue) "
            f"{{ Unregister-ScheduledTask -TaskName '{cachewarmer.SHORT_TASK}' -Confirm:$false }};"
            f"if (Test-Path -LiteralPath {quoted(shortcut())}) {{ Remove-Item -LiteralPath {quoted(shortcut())} }}")


def start_script():
    return ("$ErrorActionPreference = 'Stop';"
            + "".join(f"Start-ScheduledTask -TaskName '{task}';" for task in STAMPS)
            + f"'started a check of {' and of '.join(STAMPS)}'")


def tray_script():
    """Ends with 0 when a tray of this folder runs. The question's own process is no python, so it never finds itself."""
    return (f"$ErrorActionPreference = 'Stop'; $tray = {quoted(HOME / 'tray.pyw')};"
            "$found = Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%'\" | Where-Object "
            "{ $_.CommandLine -and $_.CommandLine.IndexOf($tray, [StringComparison]::OrdinalIgnoreCase) -ge 0 };"
            "if ($found) { exit 0 } else { exit 1 }")


def run_powershell(script):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                          timeout=120, creationflags=NO_WINDOW)


def powershell(script):
    done = run_powershell(script)
    print(done.stdout.strip())
    if done.returncode:
        print(done.stderr.strip()[-2000:], file=sys.stderr)
    return done.returncode


def start(link):
    """Through Explorer, so the tray does not die with the shell that ran the install."""
    subprocess.run(["explorer.exe", str(link)])


def doctor():
    """The installed copy looks for what CacheWarmer needs; what it finds is printed here."""
    done = subprocess.run([sys.executable, str(HOME / "cachewarmer.py"), "doctor"], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, errors="replace", timeout=120, creationflags=NO_WINDOW)
    print((done.stdout + done.stderr).strip())
    return done.returncode


def missing_packages():
    return [name for module, name in (("pystray", "pystray"), ("PIL", "Pillow")) if util.find_spec(module) is None]


def missing_tk():
    return util.find_spec("_tkinter") is None


# ---- Windows ---------------------------------------------------------------------------------------------------

def windows_install(tray, failed=lambda what: 1):
    """`failed`: what a step that Windows refused comes to."""
    if powershell(task_script()):
        return failed("the scheduled tasks")
    if tray:
        if powershell(shortcut_script()):
            return failed("the start at login")
        start(shortcut())
        print(f"tray icon started, and again at each login ({shortcut()})")
    return 0


def windows_uninstall():
    if powershell(uninstall_script()):
        return 1
    print(f"removed the task and the login shortcut; {HOME} (your choices, the log) is kept. "
          "A running tray icon: Quit in its menu.")
    return 0


# ---- macOS and Linux -------------------------------------------------------------------------------------------

def step(*args):
    """Run one of the system's commands and show what it said."""
    code, text = cachewarmer.command(*args)
    print(f"{' '.join(args)}: exit {code}" + (f"\n{text}" if text else ""), flush=True)
    return code


def silent(*args):
    """In place of `step` with --prove: 0 or 1, and nothing is shown. A command that cannot be run has failed too."""
    return 0 if cachewarmer.command(*args)[0] == 0 else 1


def carried():
    found = {name: os.environ.get(name) for name in CARRIED}
    return {name: value for name, value in found.items() if value and "\n" not in value and "\r" not in value}


def program(name, *args):
    return [sys.executable, str(HOME / name), *args]


# ---- macOS -----------------------------------------------------------------------------------------------------

def agent_file(label):
    return Path.home() / "Library/LaunchAgents" / f"{label}.plist"


def agent(label, **keys):
    return {"Label": label, "EnvironmentVariables": carried(), "StandardErrorPath": str(HOME / "launchd.err"), **keys}


def agent_loaded(label):
    return cachewarmer.command("launchctl", "print", f"gui/{cachewarmer.uid()}/{label}")[0] == 0


def unload(label, run=step):
    return run("launchctl", "bootout", f"gui/{cachewarmer.uid()}/{label}") if agent_loaded(label) else 0


def load(label, keys, run=step):
    path, domain = agent_file(label), f"gui/{cachewarmer.uid()}"
    path.parent.mkdir(parents=True, exist_ok=True)
    unload(label, run)                   # a loaded agent keeps its old file until it is taken out
    cachewarmer.private(path).write_bytes(plistlib.dumps(keys))
    run("launchctl", "enable", f"{domain}/{label}")
    for _ in range(5):                   # the one just taken out may still be on its way
        if run("launchctl", "bootstrap", domain, str(path)) == 0:
            return 0
        time.sleep(1)
    return 1


def mac_install(tray, failed=lambda what: 1, run=step):
    """`failed`: what an agent that macOS refused comes to."""
    quarters = [{"Minute": minute} for minute in range(0, 60, cachewarmer.CHECK_MINUTES)]
    if load(cachewarmer.AGENT, agent(cachewarmer.AGENT, ProgramArguments=program("cachewarmer.py", "check"),
                                     StartCalendarInterval=quarters), run):
        return failed("the scheduled check")
    return mac_tray(failed, run) if tray else 0


def mac_tray(failed, run):
    if load(TRAY_AGENT, agent(TRAY_AGENT, ProgramArguments=program("tray.pyw"), RunAtLoad=True,
                              LimitLoadToSessionType="Aqua", WorkingDirectory=str(HOME)), run):
        return failed("the start at login")
    print(f"tray icon started, and again at each login ({agent_file(TRAY_AGENT)})")
    return 0


def mac_uninstall():
    failed = False
    for label in (cachewarmer.AGENT, TRAY_AGENT):
        if unload(label):
            failed = True
        else:
            agent_file(label).unlink(missing_ok=True)
    if failed:
        return 1
    print(f"removed the LaunchAgents (a running tray icon stops with its own); {HOME} (your choices, the log) is kept.")
    return 0


# ---- Linux -----------------------------------------------------------------------------------------------------

def config_home():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def timer_file():
    return config_home() / "systemd/user" / cachewarmer.TIMER


def autostart_file():
    return config_home() / "autostart/cachewarmer-tray.desktop"


def systemd_quote(text, command=False):
    """One quoted word of a unit file; on a command line a $ would be read as a variable too."""
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"' + (text.replace("$", "$$") if command else text) + '"'


def desktop_quote(text):
    """One quoted argument of a .desktop Exec line: quoted for the command line, then escaped as a value."""
    for mark in ("\\", '"', "`", "$"):
        text = text.replace(mark, "\\" + mark)
    return '"' + text.replace("\\", "\\\\").replace("%", "%%") + '"'


def crontab_line():
    words = [f"{name}={shlex.quote(value)}" for name, value in carried().items()]
    words += [shlex.quote(word) for word in program("cachewarmer.py", "check")]
    return "*/15 * * * * " + " ".join(words).replace("%", "\\%")       # a bare % would end the command


def user_systemd():
    return cachewarmer.command("systemctl", "--user", "show-environment")


def no_session():
    """Why no systemd user session answers here; None when one does."""
    code, why = user_systemd()
    return None if code == 0 else why.splitlines()[0] if why else f"exit {code}"


def tell_crontab(why=""):
    """Without a session: 0 when the user's crontab runs the check, else the line for it is printed."""
    here = "no systemd user session here" + (f" ({why})" if why else "")
    if cachewarmer.in_crontab():
        print(f"{here}: your crontab already runs the check. For a new line, remove that one and install again.")
        return 0
    print(f"{here}: CacheWarmer made no schedule. Add this line yourself with `crontab -e`:\n{crontab_line()}",
          flush=True)
    return 1


def make_timer():
    why = no_session()
    return tell_crontab(why) if why else enable_timer()


def enable_timer(run=step):
    timer = timer_file()
    timer.parent.mkdir(parents=True, exist_ok=True)
    lines = "".join(f"Environment={systemd_quote(f'{name}={value}')}\n" for name, value in carried().items())
    words = " ".join(systemd_quote(word, command=True) for word in program("cachewarmer.py"))
    cachewarmer.private(timer.with_suffix(".service")).write_text(
        f"[Unit]\nDescription=CacheWarmer check\n\n[Service]\nType=oneshot\nTimeoutStartSec=600\n"
        f"{lines}ExecStart={words} check\n", encoding="utf-8")
    cachewarmer.private(timer).write_text(
        "[Unit]\nDescription=CacheWarmer check every 15 minutes\n\n[Timer]\nOnCalendar=*:0/15\n"
        "AccuracySec=1s\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n", encoding="utf-8")
    for args in (["daemon-reload"], ["enable", cachewarmer.TIMER], ["restart", cachewarmer.TIMER]):
        if run("systemctl", "--user", *args):
            return 1
    return 0


def has_screen():
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def make_autostart():
    entry = autostart_file()
    entry.parent.mkdir(parents=True, exist_ok=True)
    words = [f"{name}={value}" for name, value in carried().items()] + program("tray.pyw")
    cachewarmer.private(entry).write_text("[Desktop Entry]\nType=Application\nName=CacheWarmer\nTerminal=false\n"
                     f"Exec=env {' '.join(map(desktop_quote, words))}\n", encoding="utf-8")
    if has_screen():
        subprocess.Popen(program("tray.pyw"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, cwd=str(HOME))
        print(f"tray icon started, and again at each login ({entry})")
    else:
        print(f"the tray icon starts at your next login ({entry}); there is no screen to start it on now")


def linux_install(tray):
    code = make_timer()
    if tray:
        make_autostart()                 # the icon does not need the timer: it is made either way
    return code


def linux_uninstall():
    timer = timer_file()
    session = user_systemd()[0] == 0
    if timer.exists() and session and step("systemctl", "--user", "disable", "--now", cachewarmer.TIMER):
        return 1
    wanted = timer.parent / "timers.target.wants" / timer.name           # left behind where nothing could disable it
    for path in (wanted, timer, timer.with_suffix(".service"), autostart_file()):
        path.unlink(missing_ok=True)
    if session:
        step("systemctl", "--user", "daemon-reload")
    if cachewarmer.in_crontab():
        print("your crontab still runs CacheWarmer: remove that line with `crontab -e`.")
    print(f"removed the timer and the autostart entry; {HOME} (your choices, the log) is kept. "
          "A running tray icon: Quit in its menu.")
    return 0


# ---- Linux, the icon with --prove ------------------------------------------------------------------------------

def linux_tray_runs():
    """Looked up among the user's own processes: a try for tray.lock could end a tray that is just starting."""
    script = str(HOME / "tray.pyw")
    for process in PROCESSES.iterdir():
        try:
            if process.name.isdigit() and process.stat().st_uid == cachewarmer.uid():
                words = os.fsdecode((process / "cmdline").read_bytes()).split("\0")
                if Path(words[0]).name.startswith("python") and script in words[1:]:
                    return True
        except OSError:                  # it ended meanwhile
            pass
    return False


def has_indicator():
    """Whether this Python has what pystray's AppIndicator way needs. pystray itself is not imported to find out: that
    picks a way at once, opens the display, and fails where there is none."""
    def there(name, version):
        try:
            gi.require_version(name, version)
            return True
        except ValueError:
            return False
    try:
        import gi
        return there("Gtk", "3.0") and (there("AppIndicator3", "0.1") or there("AyatanaAppIndicator3", "0.1"))
    except Exception:                    # none, or one built for another Python
        return False


def takes_indicators():
    """Whether the desktop shows AppIndicator icons; None: no answer."""
    code, text = cachewarmer.command("busctl", "--user", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
                                     "org.freedesktop.DBus", "NameHasOwner", "s", "org.kde.StatusNotifierWatcher")
    said = re.search(r"^b (true|false)$", text, re.MULTILINE)
    return said[1] == "true" if code == 0 and said else None


def takes_old_icons():
    """Whether an X11 desktop has a tray for old-style icons, asked as pystray does; None: no answer."""
    try:
        from Xlib import X, display
        x11 = display.Display()
        try:
            tray = x11.intern_atom(f"_NET_SYSTEM_TRAY_S{x11.get_default_screen()}")
            return x11.get_selection_owner(tray) != X.NONE
        finally:
            x11.close()
    except Exception:
        return None


def desktop_shows_icons():
    """Whether the icon that pystray makes here can be seen: True, False, or None where the desktop does not say."""
    if os.environ.get("WAYLAND_DISPLAY"):
        questions = [takes_indicators]
    else:
        questions = [takes_old_icons, *([takes_indicators] if has_indicator() else [])]
    for asked in range(DESKTOP_ASKED):
        if asked:
            time.sleep(1)
        answers = [question() for question in questions]
        if True in answers:
            return True
        if None in answers:
            return None
    return False


def on_gnome():
    return "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")


def icon_started():
    """The last line where the tray runs: that is not yet an icon one sees."""
    shown = desktop_shows_icons()
    if shown:
        return f"{RUNNING} Its icon is in the tray, next to the clock."
    if shown is None:
        return f"{RUNNING} Its icon is in the tray, if this desktop shows one."
    return f"{RUNNING} This desktop shows no icons by itself, so you do not see one." + (
        " GNOME needs the AppIndicator extension for it." if on_gnome() else "")


def icon_missing():
    """The last line where this Python cannot make an icon that Wayland shows: what would bring it, and no promise that
    would not hold. The system's `gi` works only with the system's own Python, so that one's version counts."""
    running = "CacheWarmer is running without an icon."
    code, text = cachewarmer.command("env", "LC_ALL=C", "apt-cache", "policy", "python3")
    if code in (None, 127):              # no apt here
        needs = "The icon needs a system Python 3.12 or newer with venv, tkinter, gi and the AppIndicator library."
    else:
        version = re.search(r"Candidate: (?:\d+:)?(\d+)\.(\d+)", text)
        if not version or (int(version[1]), int(version[2])) < (3, 12):
            return f"{running} This system's Python is too old for the icon, which needs Python 3.12 or newer."
        needs = "For the icon, run `sudo apt install python3-venv python3-tk python3-gi gir1.2-ayatanaappindicator3-0.1`."
    shown = desktop_shows_icons()
    if shown:
        then = "The same line as this one then brings it."
    elif shown is None:
        then = "Then run the same line as this one: the icon comes if this desktop shows such icons."
    else:
        then = "This desktop shows no icons by itself" + (
            ": GNOME needs the AppIndicator extension as well." if on_gnome() else ".")
    return f"{running} {needs} {then}"


def linux_icon(tray):
    """Make the icon as far as this computer can show one. Returns whether a tray was started, and what gives the last
    line."""
    if not has_screen():                 # perhaps a desktop that is updated over ssh: the entry says so
        # without --tray nobody asked for the packages: an entry that names a Python without them would start nothing
        if autostart_file().exists() and not missing_packages() and not missing_tk():
            make_autostart()
            return False, lambda: f"{RUNNING} There is no screen here: its icon starts at your next login at the desktop."
        return False, lambda: f"{RUNNING} There is no screen here, so there is no icon."
    if not tray:
        return False, lambda: RUNNING
    if os.environ.get("WAYLAND_DISPLAY") and not has_indicator():
        if os.path.lexists(autostart_file()):
            autostart_file().unlink()
        return False, icon_missing
    make_autostart()
    return True, icon_started


# ---- --prove ---------------------------------------------------------------------------------------------------

class Stopped(Exception):
    """The install cannot go on: what failed and what the user can do."""


def system():
    return {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux")


def restart():
    return f"Restart {'Windows' if sys.platform == 'win32' else 'the computer'}, then run this line again."


def refused(what):
    raise Stopped(f"{system()} did not make {what}. {restart()}")


def why_stopped(error):
    """What failed and what the user can do, in one line and in no program's own error text."""
    if isinstance(error, Stopped):
        return str(error)
    if isinstance(error, KeyboardInterrupt):
        return "it was interrupted. Run this line again."
    if isinstance(error, subprocess.TimeoutExpired):
        asked = "PowerShell" if sys.platform == "win32" else system()
        return f"{asked} gave no answer in {error.timeout:.0f} seconds. {restart()}"
    path = isinstance(error, OSError) and (error.filename2 or error.filename)
    if path and Path(path).is_relative_to(HOME):
        return (f"{path} cannot be written. Close the program that has it open, see that you may write in that folder, "
                "then run this line again.")
    if path and sys.platform != "win32" and any(Path(path).is_relative_to(place) for place in (
            agent_file(TRAY_AGENT).parent, config_home())):
        return f"{path} cannot be written. See that you may write in that folder, then run this line again."
    if path and Path(path).is_relative_to(HERE):
        return f"{path} is missing or cannot be read. Get CacheWarmer's files again, then run this line again."
    said = " ".join(f"{type(error).__name__}: {error}".split())[:200]
    return f"something unexpected went wrong ({said}). Run this line again."


def within(seconds, reached):
    """Wait until `reached()`, asked about once a second, but no longer than that."""
    until = time.monotonic() + seconds
    while not reached():
        if time.monotonic() >= until:
            return False
        time.sleep(1)
    return True


def stamps():
    """macOS and Linux have one schedule, and no check there touches the other stamp."""
    return STAMPS if sys.platform == "win32" else {TASK: STAMPS[TASK]}


def late_checks(began):
    """The tasks of which no check got through since then. Doctor cannot tell: after an update the old copy's stamps are
    still fresh enough for it."""
    def renewed(stamp):
        try:
            return (HOME / stamp).stat().st_mtime > began
        except OSError:
            return False
    return [task for task, stamp in stamps().items() if not renewed(stamp)]


def tray_runs():
    if sys.platform == "darwin":
        code, text = cachewarmer.command("launchctl", "print", f"gui/{cachewarmer.uid()}/{TRAY_AGENT}")
        return code == 0 and re.search(r"^\s*pid = \d+", text, re.MULTILINE) is not None
    if sys.platform != "win32":
        return linux_tray_runs()
    try:
        return run_powershell(tray_script()).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def checks_started():
    """Start each check once. Linux does not wait for its end: `within` does."""
    try:
        if sys.platform == "win32":
            return powershell(start_script()) == 0
        if sys.platform == "darwin":
            return silent("launchctl", "kickstart", f"gui/{cachewarmer.uid()}/{cachewarmer.AGENT}") == 0
        return silent("systemctl", "--user", "start", "--no-block", timer_file().with_suffix(".service").name) == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def tray_stays():
    if not within(TRAY_WITHIN, tray_runs):
        return False
    return sys.platform == "win32" or not within(TRAY_STAYS, lambda: not tray_runs())


def not_working(schedule, tray):
    """Start the checks and look whether all of CacheWarmer works: what does not, or None. `schedule` and `tray` as
    `proven_parts` gives them."""
    if schedule == NO_SCHEDULE:
        return "add the line above with crontab -e. The same line as this one then says whether it runs."
    log, late, windows = f"See {HOME / 'cachewarmer.log'}.", [], sys.platform == "win32"
    if schedule != CRON:
        began = time.time()
        if not checks_started():
            return f"{system()} did not start {' and '.join(STAMPS) if windows else 'the check'}. {restart()}"
        print(f"Waiting until the first check{'s' if windows else ''} got through, up to {CHECKS_WITHIN} seconds ...",
              flush=True)
        within(CHECKS_WITHIN, lambda: not late_checks(began))
        late = late_checks(began)
    print("What CacheWarmer needs (python cachewarmer.py doctor):", flush=True)
    said = io.StringIO()
    try:
        with redirect_stdout(said):
            code = doctor()
    except subprocess.TimeoutExpired as error:
        return f"doctor gave no answer in {error.timeout:.0f} seconds. Open Prime once, then run this line again."
    lines = said.getvalue().strip().splitlines()
    if code and not any(line.startswith("FAIL") for line in lines):
        return f"doctor itself broke off. {log}"         # what it said is a traceback, of no use to the user
    print("\n".join(lines), flush=True)
    if code:
        failed, cron = [line for line in lines if line.startswith("FAIL")], ""
        if schedule == CRON and any(line.startswith("FAIL last check") for line in failed):
            cron = "cron runs the check at the next quarter hour. Run this line again after that."
            if len(failed) == 1:
                return cron
        # opening Prime helps only a list that cannot be read: a Prime that is closed or was never opened is no failure
        return "see the lines with FAIL above." + (
            " Open Prime once, then run this line again."
            if lines[0].startswith("FAIL prime-agent: its session list cannot be read") else "") + (
            f" And {cron}" if cron else "")
    if late:
        who = " and ".join(late) if windows else "CacheWarmer"
        return f"{who} got no check through in {CHECKS_WITHIN} seconds. {log}"
    if tray and not tray_stays():
        return f"the tray icon did not start. {log}"
    return None


def mac_icon(tray):
    if tray:
        mac_tray(refused, silent)
    return tray, lambda: RUNNING + (" Its icon is in the menu bar, next to the clock." if tray else "")


def icon_or_why(make, tray):
    """What `make` returns, and why there is no icon where it failed: the checks are there by then and go on without it."""
    try:
        return *make(tray), None
    except Exception as error:
        return False, None, f"the tray icon is missing: {why_stopped(error)}"


def proven_parts(tray):
    """Make the schedule and the icon. Returns which schedule there is, whether a tray was started, what gives the last
    line when all is well (asked after the checks, when the desktop has had time for the icon), and why the icon could
    not be made, or None."""
    if sys.platform == "win32":
        windows_install(True, refused)
        return MADE, True, lambda: f"{RUNNING} Its icon is in the tray, next to the clock.", None
    if sys.platform == "darwin":
        mac_install(False, refused, silent)
        return MADE, *icon_or_why(mac_icon, tray)
    why = no_session()
    if not why and enable_timer(silent):
        refused("the scheduled check")
    icon = icon_or_why(linux_icon, tray)
    if not why:
        return MADE, *icon
    return NO_SCHEDULE if tell_crontab() else CRON, *icon       # its line is printed last: "the line above"


def proven_install(tray, files_only):
    """The install whose last line says how it went. What the system's commands say of their errors is not shown."""
    for stream in (sys.stdout, sys.stderr):      # a letter the console does not have is no reason to stop
        getattr(stream, "reconfigure", lambda **_: None)(errors="replace", line_buffering=True)
    try:
        with redirect_stderr(io.StringIO()):
            if tray and (missing := missing_packages()):
                raise Stopped(f"this Python lacks {' and '.join(missing)}. Run: \"{sys.executable}\" -m pip install "
                              f"{' '.join(missing)}, then run this line again.")
            if tray and missing_tk():
                raise Stopped("this Python has no tkinter, which the window needs. " + (
                    "Run Python's installer again, choose Modify and tick tcl/tk, then run this line again."
                    if sys.platform == "win32" else f"Install {TK_PACKAGE}, then run this line again."))
            copy_program(True)                   # also without the icon: no old tray.pyw beside a new cachewarmer.py
            if not files_only:
                schedule, started, last, no_icon = proven_parts(tray)
    except (Exception, KeyboardInterrupt) as error:
        print(f"Install stopped: {why_stopped(error)}", file=sys.stderr)
        return 4
    if files_only:
        return left_out("the scheduled tasks", *(["the start at login", "the tray"] if tray else []), "the first check",
                        "doctor")
    try:
        with redirect_stderr(io.StringIO()):
            wrong = not_working(schedule, started)
            if no_icon:
                wrong = f"{wrong} And {no_icon}" if wrong else no_icon
            works = None if wrong else last()
    except (Exception, KeyboardInterrupt) as error:
        wrong = f"whether it runs was not seen to the end ({type(error).__name__}). Run this line again."
    if wrong:
        print(f"Not everything works yet: {wrong}")
        return 3
    print(works)
    return 0


# ---- the command -----------------------------------------------------------------------------------------------

def left_out(*parts):
    """With the test variables set: what the command would have done besides the files."""
    for part in parts:
        print(f"Left out: {part}")
    return 0


def copy_program(tray):
    cachewarmer.make_home(HOME)
    for name in ("cachewarmer.py", "tray.pyw") if tray else ("cachewarmer.py",):
        put(HERE / name, HOME / name)
    if (HERE / "start.py").exists():  # starts a session (Windows); the check itself does not need it
        put(HERE / "start.py", HOME / "start.py")
    else:
        print("start.py is not beside install.py: not copied (needed only to start a session).")
    if (HERE / "compact_check.py").exists():
        put(HERE / "compact_check.py", HOME / "compact_check.py")
    if tray:
        (HOME / "assets").mkdir(exist_ok=True)
        for path in (HERE / "assets").iterdir():
            put(path, HOME / "assets" / path.name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tray", action="store_true", help="also put the tray icon in this machine's login")
    parser.add_argument("--uninstall", action="store_true", help="remove the schedule and the tray's start at login")
    parser.add_argument("--prove", action="store_true", help="start the check once, wait until it got through, and say "
                        "whether CacheWarmer runs (on Windows only with --tray)")
    args = parser.parse_args(argv)
    if args.prove and (args.uninstall or sys.platform == "win32" and not args.tray):
        parser.error("--prove does not go with --uninstall, and on Windows it needs --tray")
    folder, no_start = os.environ.get(TEST_DIR), os.environ.get(TEST_NO_START)
    files_only = bool(folder and no_start == "1")
    if (folder or no_start) and not files_only:
        print(f"{TEST_DIR} (a folder) and {TEST_NO_START}=1 are for tests and go together: set both or neither.",
              file=sys.stderr)
        return 2
    install, uninstall = {"win32": (windows_install, windows_uninstall), "darwin": (mac_install, mac_uninstall)}.get(
        sys.platform, (linux_install, linux_uninstall))
    if args.uninstall:
        return left_out("removing the scheduled tasks", "removing the start at login") if files_only else uninstall()
    if args.prove:
        return proven_install(args.tray, files_only)
    if args.tray and missing_packages():
        print(f"missing: {', '.join(missing_packages())}. Run: python -m pip install -r "
              f"{HERE / 'requirements.txt'}", file=sys.stderr)
        return 1
    if args.tray and missing_tk():
        print(f"this Python has no tkinter, which the window needs: install {TK_PACKAGE}.", file=sys.stderr)
        return 1
    copy_program(args.tray)
    if files_only:
        return left_out("the scheduled tasks", *(["the start at login", "the tray"] if args.tray else []), "doctor")
    code = install(args.tray)
    if code and sys.platform in ("win32", "darwin"):
        return code
    print("What CacheWarmer needs (python cachewarmer.py doctor):", flush=True)
    doctor()                             # a first install has had no check yet: its words, not the exit code
    return code


if __name__ == "__main__":
    sys.exit(main())
