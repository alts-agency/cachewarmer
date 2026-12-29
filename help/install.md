# Install, update and remove CacheWarmer

This page is for installing CacheWarmer, with the one line or by hand, and for the time after: see that it works, mend what does not, update it, remove it.

You need [prime-agent](https://github.com/PrimeIntellect-ai/prime-agent) on the computer. It does not have to be open while you install. Then paste the one line of your system, on the machine itself: [Windows](#windows), [macOS](#macos), [Linux](#linux). It does the rest. Under each line stands what it does, step by step, and how to install by hand.

## Switch on the 1-hour cache

Prime keeps a session's cache for 5 minutes. CacheWarmer needs the 1-hour cache: a session on the other one is [never pinged](how-it-works.md#sessions-on-the-5-minute-cache). So two things are yours to do:

1. **Say yes when the install asks.** It asks only where the 1-hour cache is not on yet. With it, what is new in each message costs 2 times the normal input price to store, instead of 1.25 times; reading it back costs the same as before. Only `y` or `yes` switches it on. After any other answer CacheWarmer is installed, but no session is kept warm. Paste the line again and it asks again.
2. **Then restart the computer when it suits you.** Sessions already open stay on the 5-minute cache and are not kept warm. After the restart, every session you open is on the 1-hour cache.

By hand there is no question: you switch it on yourself, as the first step.

## Windows

Paste this into PowerShell. It needs no administrator rights.

    irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.ps1 | iex

What it does:

1. It looks for prime-agent. Without it, it says so and changes nothing.
2. It asks about [the 1-hour cache](#switch-on-the-1-hour-cache), where that is not on. It never stops Prime.
3. It takes your Python, 3.12 or newer. If you have none, it installs Python 3.12 for your account with winget.
4. It puts the latest release into `.cachewarmer` in your user folder, with a Python environment of its own in `.cachewarmer\venv`. Nothing is installed into your Python.
5. It makes the scheduled tasks `CacheWarmer` and `CacheWarmer5m`, and starts the tray icon, which comes back at each login.
6. It waits for the first checks, prints what [`doctor`](#check-that-it-works) finds, and says whether CacheWarmer is running.

The checks run while you are logged on to Windows. If you have a scheduled task named `prime-agent daemon`, they run under the same account settings as that one.

**By hand** you need Python 3.12 or newer. Switch on the 1-hour cache first:

    setx PI_CACHE_RETENTION long

Restart Windows. Download the [latest release](https://github.com/alts-agency/cachewarmer/releases/latest) and unpack it, open a terminal in its folder, then:

    python -m pip install -r requirements.txt
    python install.py --tray

This copies the program to `.cachewarmer` in your user folder, with [`start.py`](settings.md#start-a-session) and [`compact_check.py`](lead-tools.md#what-the-records-do-not-hold), and makes the same tasks and the same icon.

## macOS

Paste this into a terminal, as the user who runs prime-agent and without `sudo`:

    curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.sh | sh

What it does:

1. It looks for prime-agent. Without it, it says so and changes nothing.
2. It asks about [the 1-hour cache](#switch-on-the-1-hour-cache), where neither your terminal nor your shell profile has it on.
3. It takes your Python, 3.12 or newer with tkinter; the one that macOS brings is older. If you have none, `uv`, which comes with prime-agent's own installer, brings Python 3.12 into `~/.cachewarmer/python`. Without `uv` it stops and names what to install.
4. It puts the latest release into `~/.cachewarmer`, with a Python environment of its own in `~/.cachewarmer/venv`. Nothing is installed into your Python.
5. After a yes it adds two lines to the end of your shell profile, a comment and `export PI_CACHE_RETENTION=long`, and names the file. For zsh that is `~/.zshrc`, or the one in `ZDOTDIR`. For bash it is `~/.bash_profile`, or `~/.bash_login` or `~/.profile` where you have that one instead. For another shell it gives you the line to add yourself.
6. It makes two LaunchAgents in `~/Library/LaunchAgents`: `com.cachewarmer.check` for the check, and `com.cachewarmer.tray` for the icon in the menu bar, now and at each login.
7. It waits for the first check, prints what [`doctor`](#check-that-it-works) finds, and says whether CacheWarmer is running.

The check runs while you are logged in.

macOS may tell you that `python` can run in the background. In System Settings, under General, Login Items & Extensions, you find two items named `python`, which may be shown as from an unknown developer. They are CacheWarmer's check and its icon: leave both on.

**By hand** you need Python 3.12 or newer; Homebrew's also needs `brew install python-tk`. Add `export PI_CACHE_RETENTION=long` to your shell profile and restart the Mac. Download the [latest release](https://github.com/alts-agency/cachewarmer/releases/latest) and unpack it, open a terminal in its folder, then:

    python3 -m venv ~/.cachewarmer-venv
    ~/.cachewarmer-venv/bin/python -m pip install -r requirements.txt
    ~/.cachewarmer-venv/bin/python install.py --tray

Leave the folder `~/.cachewarmer-venv` where it is: CacheWarmer runs from it.

## Linux

Paste this into a terminal, as the user who runs prime-agent and without `sudo`:

    curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.sh | sh

It is the same line as on macOS and takes [the same steps](#macos). Here this is different:

- **Python:** it tries the system's own first, which needs tkinter and venv. If there is neither a Python that fits nor `uv`, it stops and names the command that brings one.
- **Shell profile:** for bash the two lines go to the end of `~/.bashrc`.
- **The check** is the systemd user timer `cachewarmer.timer` in `~/.config/systemd/user`. It runs while you are logged in. To keep it running after you log out, run `loginctl enable-linger`.
- **Without a systemd user session** the install prints a line for your crontab. Add it with `crontab -e`, then paste the one line again: it says whether the check works. A later install leaves your crontab as it is. For a new line, after a variable changed, remove the old one first.
- **The icon** starts at each desktop login, by `~/.config/autostart/cachewarmer-tray.desktop`. Without a screen there is none. If you update a computer with a desktop over ssh, its icon stops and starts again at your next login there.

**By hand** you need a `python3` 3.12 or newer and the [packages for the icon](#packages-for-the-icon). Add `export PI_CACHE_RETENTION=long` to your shell profile and restart the computer. Download the [latest release](https://github.com/alts-agency/cachewarmer/releases/latest) and unpack it, open a terminal in its folder, then:

    python3 -m venv --system-site-packages ~/.cachewarmer-venv
    ~/.cachewarmer-venv/bin/python -m pip install -r requirements.txt
    ~/.cachewarmer-venv/bin/python install.py --tray

Leave the folder `~/.cachewarmer-venv` where it is: CacheWarmer runs from it. For a machine without a screen, run only `python3 install.py`: that needs no environment and no packages.

### Packages for the icon

Your sessions are kept warm without an icon too. To see it:

- GNOME needs an AppIndicator extension for the icon. Ubuntu has it built in; on Debian and Fedora, install it.
- Under Wayland the system's own Python must be 3.12 or newer, as in Ubuntu 24.04 and Debian 13. On an older system, use [the commands](window.md#from-a-terminal) in place of the window.
- Under Wayland the icon also needs the packages below.

On Debian and Ubuntu, this line installs them. Elsewhere, install venv, tkinter, gi and the AppIndicator library for your system's Python.

    sudo apt install python3-venv python3-tk python3-gi gir1.2-ayatanaappindicator3-0.1

After that:

- You use the one line: paste it again.
- You install by hand: go on with the commands of [**By hand**](#linux).

## After the install

Every session starts with warm on. Open the window and switch off those you do not want pinged.

### Check that it works

`doctor` looks for everything CacheWarmer needs. Each line it prints begins with `ok` or `FAIL`. The install runs it for you at its end.

**You used the one line?** On Windows, paste this into PowerShell:

    & "$HOME/.cachewarmer/venv/Scripts/python.exe" "$HOME/.cachewarmer/cachewarmer.py" doctor

On macOS and Linux, paste this into a terminal:

    ~/.cachewarmer/venv/bin/python ~/.cachewarmer/cachewarmer.py doctor

**You installed by hand?** Use your own Python, on macOS and Linux with `python3` for `python`:

    python $HOME/.cachewarmer/cachewarmer.py doctor

### Write the other commands

These guides write every command as `python $HOME/.cachewarmer/cachewarmer.py ...`, or with `~` for `$HOME`. After the one line, put your system's `doctor` line from above in its place, without the word `doctor`: your terminal may have no `python` that works. After an install by hand on macOS or Linux, write `python3` for `python`.

### Mend a line that fails

Some lines need you to **install again**. Your settings and the log stay.

- You used the one line: paste it again ([Windows](#windows), [macOS](#macos), [Linux](#linux)).
- You installed by hand: quit the tray from its menu, then run the `install.py` command of your system again, in the folder with CacheWarmer's files.

| The line says | What to do |
|---|---|
| `prime-agent: not found` | Install [prime-agent](https://github.com/PrimeIntellect-ai/prime-agent). If you have it, [say where it is](#say-where-prime-agent-is) |
| `prime-agent: its session list cannot be read` | Open Prime once and run `doctor` again. If the line stays, restart the computer |
| `prime-agent: none of the 4 rows of its session list can be read` | [Update](#update) CacheWarmer: your prime-agent writes its list in a form this version does not know |
| `1-hour cache: off` | After the one line: install again and answer `y`, then restart the computer. By hand on Windows: run `setx PI_CACHE_RETENTION long`, then restart Windows. By hand on macOS and Linux: add `export PI_CACHE_RETENTION=long` to your shell profile, restart the computer, then install again. On macOS and Linux, run `doctor` from a new terminal: an old one does not know the change |
| `missing. Run install.py.` | The schedule is not there: install again. If a Linux install gives you a line for your crontab, add it with `crontab -e` |
| `there, but CacheWarmer5m has got no check through` | Windows only. Run `doctor` again after a minute. If the line stays, install again. Until then your sessions are still pinged, by the 15-minute check |
| `last check: none yet` | Run `doctor` again after the next quarter hour. If the line stays, install again |
| `last check: 45 min ago, over 20` | The computer slept, or you were logged out: run `doctor` again after the next quarter hour. If the line stays, install again. The last lines of `.cachewarmer/cachewarmer.log` in your user folder say what stopped the checks |
| `usage: no reading` or `usage: reading 90 min old, over 60` | You see this line only with the [setting](settings.md#every-setting) `usage_command`. Run that command yourself: it must print `week <n>%` within 20 seconds. With `usage_file` set, that file must be under an hour old. Then run `doctor` again after the next quarter hour |

`ok   prime-agent: found, not open now: its sessions are kept warm once it is` is no failure: there is no session to keep warm until you open Prime.

The schedule's line also says after how many idle minutes your sessions are pinged, and by which check.

From the third day on there is one more line, which never fails: `went cold yesterday with no known reason:`, with names or `none`. CacheWarmer should have kept a session named there warm. Most often the computer slept, no check ran, or the session was not running. [Why a rebuild was cold](how-it-works.md#why-a-rebuild-was-cold) has the reasons it does know.

### Say where prime-agent is

CacheWarmer looks for prime-agent where its installer puts it, in your user folder: `.local\share\prime-agent\prime-agent.exe` on Windows, `.local/bin/prime-agent` on macOS and Linux. Then it looks on `PATH`. If yours is somewhere else, set `CACHEWARMER_PRIME` to its full path.

- Windows: run `setx CACHEWARMER_PRIME "<full path>"`, then sign out and in again.
- macOS and Linux: add `export CACHEWARMER_PRIME="<full path>"` to your shell profile, open a new terminal and install again.

### Change a variable on macOS and Linux

The install copies these variables from your terminal into the schedule and the icon's start: `PATH`, `TMPDIR`, `PI_CACHE_RETENTION`, `CACHEWARMER_PRIME`, `CACHEWARMER_T3`, `PRIME_AGENT_CODING_AGENT_DIR` and `PRIME_AGENT_DAEMON_SOCKET`. After you change one, open a new terminal and install again. If your crontab runs the check, take its line out first, so that you get a new one.

### Update

Paste the one line again, also after an install by hand. It stops the icon, brings the latest release and starts the new icon. Your settings and the log stay.

By hand: quit the tray from its menu, put the new files in the place of the old ones and run the `install.py` command again.

With [a second machine](settings.md#a-second-machine), update that one first: what you change in a new window does not reach an old CacheWarmer there.

## Uninstall

These lines remove CacheWarmer, also after an install by hand. If one stops half way, paste it again and it finishes. A second machine needs the line of its own system.

**Windows**, in PowerShell:

    irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/uninstall.ps1 | iex

It removes the scheduled tasks, the start at login, the icon, the program and its Python environment.

**macOS and Linux**, in a terminal:

    curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/uninstall.sh | sh

It removes the schedule, the start at login, the icon, the program, its Python environment and a Python that the install put into `~/.cachewarmer`. Open a new terminal before you install CacheWarmer again: an old one still has the 1-hour cache on.

**The 1-hour cache** is switched off again if the install switched it on. If you did that yourself, it stays on.

**What is left**, for you to keep or delete:

| What | Where |
|---|---|
| Your settings, the log and the day files | the folder `.cachewarmer` in your user folder |
| Windows: Python 3.12, if the install brought it | the list of installed apps in Windows' settings |
| Windows, after an install by hand: the packages `pystray` and `pillow` | your own Python |
| macOS and Linux, after an install by hand: its Python environment | `~/.cachewarmer-venv` |
| Linux: a line you added to your crontab | `crontab -e` |

To take away only the schedule and the start at login, run `python install.py --uninstall` (on macOS and Linux `python3`) in the folder with CacheWarmer's files.
