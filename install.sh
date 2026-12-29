#!/bin/sh
# Installs CacheWarmer on macOS or Linux, or updates it. Paste this line into a terminal:
#
#   curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.sh | sh
#
# CACHEWARMER_ONE_HOUR, `yes` or `no` in the environment, answers the question about the 1-hour cache beforehand.
#
# For tests, in the environment only: CACHEWARMER_DIR (another folder than ~/.cachewarmer) and CACHEWARMER_NO_START=1 (no
# schedule, no start at login, no tray, no line in the shell profile; each is named as left out), only together;
# CACHEWARMER_ZIP (a local .tar.gz or .zip in place of the download).
#
# The script comes through the input: all of it is one function that the last line calls, so a download cut in the middle
# runs nothing, and the shell's own complaint about it is kept back until then. Plain POSIX sh, for macOS' old bash and
# Debian's dash; plain ASCII. Nothing is exported: install.py copies some variables into the schedule it makes.

exec 3>&2 2>/dev/null

install_cachewarmer() {
    exec 2>&3 3>&- </dev/null           # the script is read to its end: nothing that is started here takes the input
    work=
    bringing=           # uv is putting a Python into CacheWarmer's folder, and that is not known to work yet
    asking=             # the question stands on the screen, without a line end
    ended=              # the icon was stopped, and the new one is not there yet
    unfinished="CacheWarmer's icon was stopped for the update; the same line finishes the job."

    say() { printf '%s\n' "$1"; }

    stop() {
        say "Install stopped: $1${ended:+ $unfinished}" >&2
        exit 1
    }

    clean() {
        trap '' INT TERM HUP
        [ -n "$work" ] || return
        set -- "$work"
        [ -z "$bringing" ] || set -- "$work" "$dir/python"
        # what was interrupted may still be ending, and writing there
        rm -rf "$@" 2>/dev/null || { sleep 1; rm -rf "$@"; }
        [ -z "$bringing" ] || rmdir "$dir" 2>/dev/null          # where nothing else is in it
    }

    # Every program of this name on PATH, one in a line. A folder that is not named in full counts for nothing: the
    # scheduled check starts elsewhere.
    programs() {
        rest=$PATH:
        while [ -n "$rest" ]; do
            folder=${rest%%:*}
            rest=${rest#*:}
            case $folder in
                /*) [ ! -f "$folder/$1" ] || [ ! -x "$folder/$1" ] || say "$folder/$1" ;;
            esac
        done
    }

    # As `prime_command` in cachewarmer.py.
    has_prime() {
        if [ -z "$CACHEWARMER_PRIME" ]; then
            [ -e "$HOME/.local/bin/prime-agent" ] || [ -n "$(programs prime-agent)" ]
            return
        fi
        case $CACHEWARMER_PRIME in
            *.py | */*) [ ! -f "$CACHEWARMER_PRIME" ] || return 0 ;;
            *) [ -z "$(programs "$CACHEWARMER_PRIME")" ] || return 0 ;;
        esac
        stop "CACHEWARMER_PRIME is set to $CACHEWARMER_PRIME, and no program is there. Set it to the full path of prime-agent or take it out, then run this line again."
    }

    # Sets `profile` to the file the user's login shell reads in each terminal; empty for another shell than zsh and bash.
    find_profile() {
        profile=
        case ${SHELL##*/} in
            zsh) profile=${ZDOTDIR:-$HOME} name=.zshrc ;;
            bash)
                profile=$HOME name=.bashrc
                if [ "$system" = Darwin ]; then
                    # as a login shell it reads only the first of these: a new one would switch the user's own off
                    for name in .bash_profile .bash_login .profile .bash_profile; do
                        [ ! -e "${profile%/}/$name" ] || break
                    done
                fi ;;
            *) return ;;
        esac
        profile=$(full "${profile%/}/$name")
    }

    # Whether a line of the profile, outside a comment, gives the variable the value `long`, however the user wrote it.
    # A `#` begins a comment only at the start of a word and outside quotes. So the first pattern takes what stands before
    # as whole words; the second, for a line that ends a longer quoted text, only asks that no word there begins with `#`.
    profile_sets_it() {
        ends='[:blank:];&|'
        word="([^$ends\"'\\#]|\\\\.|'[^']*'|\"([^\"\\]|\\\\.)*\")#*"
        sets="(PI_CACHE_RETENTION=(long|\"long\"|'long')|\"PI_CACHE_RETENTION=long\"|'PI_CACHE_RETENTION=long')([$ends]|\$)"
        LC_ALL=C grep -qE -e "^(($word|[$ends])*[$ends])?$sets" -e "^(([^$ends#]#*|[$ends])*[$ends])?$sets" "$profile" 2>/dev/null
    }

    # Whether the user wants the 1-hour cache. It costs money, so only a clear yes is one. The script comes through the
    # input, so the answer comes from the terminal itself.
    read_one_hour() {
        case $CACHEWARMER_ONE_HOUR in
            [Yy][Ee][Ss]) return 0 ;;
            [Nn][Oo]) return 1 ;;
        esac
        question="Prime keeps a session's cache for 5 minutes. CacheWarmer needs the 1-hour cache. With it, what is new in each message costs 2 times the normal input price to store, instead of 1.25 times; reading it back costs the same tenth as before. Switch it on? [y/N] "
        if ! (: </dev/tty >/dev/tty) 2>/dev/null; then          # nobody can answer
            say "$question"
            return 1
        fi
        printf '%s' "$question" >/dev/tty
        asking=1
        read -r answer </dev/tty || { answer=; echo >/dev/tty; }            # nobody pressed Enter
        asking=
        case $answer in
            [Yy] | [Yy][Ee][Ss]) return 0 ;;
        esac
        return 1
    }

    # Writes the 1-hour cache into the profile. The note comes first, so that the lines are never there without it.
    switch_on() {
        [ -n "$profile" ] || return 0               # another shell: the last line gives him the line
        if [ "$CACHEWARMER_NO_START" = 1 ]; then
            say 'Left out: the two lines in the shell profile'
            return
        fi
        ! profile_sets_it || return 0               # written since the question
        trap '' INT TERM HUP                        # both or none; start_installer sets it anew
        refused="$profile could not be written, so the 1-hour cache is not on. See that you may write to that file, or set PI_CACHE_RETENTION=long for your shell yourself, then run this line again."
        was=whole end=
        if [ ! -e "$profile" ]; then
            was=absent
        elif [ ! -f "$profile" ] || [ ! -r "$profile" ]; then
            stop "$refused"
        elif [ -n "$(tail -c 1 "$profile")" ]; then
            was='no line end'
            end='
'
        fi
        size=0
        [ "$was" = absent ] || size=$(($(wc -c <"$profile")))
        : >"$work/noted"
        [ ! -f "$note" ] || cp "$note" "$work/noted" || stop "$note could not be read. See that you may read it, then run this line again."
        noted=
        (
            while IFS= read -r before && IFS= read -r file; do
                [ "$file" != "$profile" ] || { before=$was noted=1; }
                printf '%s\n' "$before" "$file" || exit 1
            done <"$work/noted"
            [ -n "$noted" ] || printf '%s\n' "$was" "$profile"
        ) >"$work/note" && printf '%s# CacheWarmer: the 1-hour cache of Prime\nexport PI_CACHE_RETENTION=long\n' "$end" >"$work/lines" ||
            stop "$work could not be written. See that the disk is not full, then run this line again."
        # The old note stays beside the new one until the lines are there: to put it back must not need room on the disk.
        if ! { { [ ! -f "$note" ] || cp "$note" "$note.old"; } && cp "$work/note" "$note.new" && mv -f "$note.new" "$note"; } 2>/dev/null; then
            rm -f "$note.new" "$note.old"
            stop "$note could not be written. See that you may write in that folder, then run this line again."
        fi
        # by cat, which writes it all at once: a shell's own printf may do it line by line
        if ! { cat "$work/lines" >>"$profile"; } 2>/dev/null; then
            take_back
            if [ -f "$note.old" ]; then mv -f "$note.old" "$note"; else rm -f "$note"; fi
            stop "$refused"
        fi
        rm -f "$note.old"
        say "The 1-hour cache is switched on by two lines at the end of $profile."
        say 'Sessions already open stay on the 5-minute cache. Restart the computer when it suits you, then every new session is on the 1-hour cache.'
    }

    # Cuts off what a write that broke off, as on a full disk, left at the end of the profile. All before it is not touched.
    take_back() {
        [ -f "$profile" ] || return
        [ "$(($(wc -c <"$profile")))" -eq "$size" ] || dd of="$profile" bs=1 seek="$size" count=0 </dev/null 2>/dev/null
        [ "$was" != absent ] || [ -L "$profile" ] || rm -f "$profile"
    }

    # The names of the variables that are set, of these names (a pattern of grep -E), as a list for a sentence.
    names() {
        list=
        for name in $(env | grep -E "^($1)=" | cut -d= -f1 | sort); do list=${list:+$list, }$name; done
        say "$list"
    }

    # Whether this Python runs, is new enough and has these modules. Only running it tells.
    runs() {
        "$1" -I -c "import sys, $2; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1
    }

    # Sets `python` to one of this folder that can make CacheWarmer's environment, and has the module $2 where one is named.
    python_in() {
        for python in "$1"/python3 "$1"/python3.1[2-9] "$1"/python3.[2-9][0-9]; do
            # macOS' own is too old, and may open a dialog for the developer tools
            [ "$system $python" != "Darwin /usr/bin/python3" ] || continue
            [ -f "$python" ] && [ -x "$python" ] && runs "$python" "tkinter, venv, ensurepip${2:+, $2}" && return
        done
        return 1
    }

    find_python() {
        # the system's own first: only that one can see the system's `gi`, which the icon may need
        ! has_desktop || ! python_in /usr/bin gi || return 0
        [ "$system" != Linux ] || ! python_in /usr/bin || return 0
        rest=$PATH:
        while [ -n "$rest" ]; do
            folder=${rest%%:*}
            rest=${rest#*:}
            case $folder in
                /*) ! python_in "${folder%/}" || return 0 ;;
            esac
        done
        # where Homebrew and python.org put it: this terminal's PATH may not lead there
        for folder in /opt/homebrew/bin /usr/local/bin /Library/Frameworks/Python.framework/Versions/3.*/bin; do
            ! python_in "$folder" || return 0
        done
        # the one that uv brought before
        for folder in "$dir"/python/*/bin; do
            ! python_in "$folder" || return 0
        done
        return 1
    }

    # Whether this is a Linux with a desktop. The entry that starts the icon at login tells it where this shell has no
    # screen, as over ssh.
    has_desktop() {
        [ "$system" = Linux ] && { [ -n "$DISPLAY$WAYLAND_DISPLAY" ] || [ -e "$autostart" ]; }
    }

    # Whether the python3 that apt has is `new` enough or too `old`: its packages for venv and tkinter are for that one
    # alone. Nothing where there is no apt, or it has none.
    apt_python() {
        [ -n "$(programs apt)" ] || return
        version=$(LC_ALL=C apt-cache policy python3 2>/dev/null |
            sed -n 's/^ *Candidate: \([0-9]*:\)\{0,1\}\([0-9][0-9]*\)\.\([0-9][0-9]*\).*/\2 \3/p')
        [ -n "$version" ] || return
        if [ "${version% *}" -gt 3 ] || { [ "${version% *}" -eq 3 ] && [ "${version#* }" -ge 12 ]; }; then
            say new
        else
            say old
        fi
    }

    # Sets `python` to a Python that uv brings, or stops with the way to get one by hand.
    get_python() {
        how='Install Python 3.12 or newer with tkinter from https://www.python.org/downloads/ and run this line again.'
        apt=
        if [ "$system" = Darwin ]; then
            brew=
            for folder in /usr/local/bin /opt/homebrew/bin; do [ ! -x "$folder/brew" ] || brew=$folder/brew; done
            [ -z "$(programs brew)" ] || brew=brew
            [ -z "$brew" ] || how="Run \`$brew install python-tk@3.12\`, then run this line again."
        else
            apt=$(apt_python)
            [ "$apt" != new ] || how='Run `sudo apt install python3-venv python3-tk`, then run this line again.'
        fi
        uv=$(programs uv | head -n 1)
        [ -n "$uv" ] || [ ! -f "$HOME/.local/bin/uv" ] || [ ! -x "$HOME/.local/bin/uv" ] || uv=$HOME/.local/bin/uv
        if [ -z "$uv" ]; then
            [ "$apt" != old ] || how='Run `curl -LsSf https://astral.sh/uv/install.sh | sh`, then run this line again.'
            stop "there is no Python 3.12 or newer with tkinter on this computer. $how"
        fi
        say 'No Python 3.12 or newer with tkinter found. Installing Python 3.12 for your account with uv ...'
        bringing=1
        rm -rf "$dir/python"            # what is there does not work, and uv would leave it as it is
        # By variables and not by switches: an older uv stops at a switch it does not know. One that puts a python3.12 on
        # the user's PATH all the same puts it into the temporary folder, where no uv.toml of this folder counts either.
        (cd "$work" && UV_PYTHON_INSTALL_DIR=$dir/python UV_PYTHON_INSTALL_BIN=0 UV_PYTHON_BIN_DIR=$work/bin UV_NO_CACHE=1 \
            TMPDIR=$work "$uv" python install 3.12)
        code=$?
        find_python || stop "uv did not give a working Python (it ended with $code). $how"
        bringing=
    }

    # Makes $work/archive the archive of the latest release. Prints why, when it cannot.
    download() {
        curl -fsSL -o "$work/release.json" https://api.github.com/repos/alts-agency/cachewarmer/releases/latest 2>&1 || return
        url=$("$python" -I -c 'import json, sys
print(json.load(open(sys.argv[1], "rb"))["tarball_url"])' "$work/release.json" 2>/dev/null) || {
            say 'its answer names no release'
            return 1
        }
        curl -fsSL -o "$archive" "$url" 2>&1
    }

    # Sets `release` to the folder of the unpacked release.
    get_release() {
        if [ -n "$CACHEWARMER_ZIP" ]; then
            archive=$(full "$CACHEWARMER_ZIP")
            [ -f "$archive" ] || stop "CACHEWARMER_ZIP names $archive, and no file is there. Set it to a .tar.gz or .zip of CacheWarmer or take it out, then run this line again."
            say "Using $archive ..."
        else
            say 'Downloading CacheWarmer from GitHub ...'
            archive=$work/cachewarmer.tar.gz
            why=$(download) || stop "CacheWarmer could not be downloaded from GitHub (${why%.}). See that this computer is online and run this line again, or try it later."
        fi
        # by Python: a clean Debian has no unzip
        why=$("$python" -I -c 'import sys, tarfile, zipfile
name, folder = sys.argv[1:]
try:
    if tarfile.is_tarfile(name):
        tarfile.open(name).extractall(folder, filter="data")
    else:
        zipfile.ZipFile(name).extractall(folder)
except Exception as error:
    sys.exit(print(" ".join(str(error).split()).rstrip(".")) or 1)' "$archive" "$work/release" 2>/dev/null) ||
            stop "$archive could not be unpacked ($why). Run this line again."
        for release in "$work/release" "$work/release"/*; do        # GitHub puts everything under one folder
            [ ! -f "$release/cachewarmer.py" ] || [ ! -f "$release/tray.pyw" ] || [ ! -f "$release/install.py" ] ||
                [ ! -f "$release/requirements.txt" ] || return 0
        done
        stop "$archive is not CacheWarmer: its program files are not in it. Run this line again."
    }

    full() {
        case $1 in
            /*) say "$1" ;;
            *) say "$PWD/$1" ;;
        esac
    }

    # Whether the environment there sees all that `python` could give it: the icon may need the system's `gi`, and an
    # environment of another Python, or one made without the system's packages, never sees that.
    sees_enough() {
        has_desktop || return 0
        case $python in
            /usr/bin/*) ! runs "$python" gi || runs "$own" gi ;;
        esac
    }

    # Whether this names a Python: python, python3.12, macOS' Python; not a program like python-editor.
    is_python() {
        name=${1##*/}
        case $name in
            [Pp]ython*[!0-9.tdw]*) return 1 ;;
            [Pp]ython*) ;;
            *) return 1 ;;
        esac
    }

    # Whether the command that comes in, a word in a line, is a Python with this folder's tray.pyw as its script.
    is_tray() {
        IFS= read -r word && is_python "$word" || return
        while IFS= read -r word; do
            case $word in
                "$dir/tray.pyw") return 0 ;;
                -[WX]) IFS= read -r word ;;
                -*) ;;
                *) return 1 ;;          # another script, which only has the file open
            esac
        done
        return 1
    }

    # The user's processes that are the icon of this folder, one in a line.
    trays() {
        if [ "$system" = Linux ]; then          # a small one has no ps
            for process in $(grep -lsF -e "$dir/tray.pyw" /proc/[0-9]*/cmdline); do
                process=${process%/cmdline}
                [ ! -O "$process" ] || ! tr '\0' '\n' 2>/dev/null <"$process/cmdline" | is_tray || say "${process#/proc/}"
            done 2>/dev/null
            return
        fi
        # here the words stand in one line, and a folder may have a space: cut at the full path, the switches before it off
        me=$(id -u)
        ps -A -ww -o pid= -o uid= -o command= 2>/dev/null | while read -r process user line; do
            [ "$user" = "$me" ] || continue
            case "$line " in
                *" $dir/tray.pyw "*) line=${line%%" $dir/tray.pyw"*} ;;
                *) continue ;;
            esac
            while :; do
                before=${line% *}
                case ${line##* } in
                    "$line" | -*/*) break ;;            # one word is left, or the end of a folder like `a -b`
                    -*) line=$before; continue ;;
                esac
                case ${before##* } in
                    "$before") break ;;
                    -[WX]) line=${before% *} ;;
                    *) break ;;
                esac
            done
            case $line in
                *' /'*) ;;              # a program and a file of its own before this one
                *) ! is_python "$line" || say "$process" ;;
            esac
        done
    }

    # Ends the icon that runs from this folder: it would keep the new one from starting.
    stop_tray() {
        found=$(trays)
        [ -n "$found" ] || return 0
        ended=1
        waited=0
        while [ -n "$found" ]; do
            if [ "$waited" -ge 15 ]; then
                ended=
                stop "CacheWarmer's icon did not stop in 15 seconds. Choose Quit in its menu, then run this line again."
            fi
            for process in $found; do kill "$process" 2>/dev/null; done         # it may have ended by itself
            sleep 1
            waited=$((waited + 1))
            found=$(trays)
        done
    }

    # CacheWarmer's own environment: kept while it runs and sees enough, else made anew. What Python and pip unpack
    # meanwhile goes into this script's temporary folder: they leave it behind when they are interrupted.
    make_environment() {
        if ! runs "$own" 'tkinter, venv, pip' || ! sees_enough; then
            say "Making CacheWarmer's own Python environment in $dir/venv ..."
            set -- -I -m venv --clear
            [ "$system" != Linux ] || set -- "$@" --system-site-packages        # else it never sees the system's `gi`
            TMPDIR=$work "$python" "$@" "$dir/venv" >/dev/null 2>&1 && runs "$own" 'tkinter, venv, pip' ||
                stop "Python could not make its environment in $dir/venv. See that you may write in that folder, then run this line again."
        fi
        say "$doing the packages it needs ..."
        # no cache: it would stay behind in the user's folder. The first switches overrule a PIP_ variable or a pip.conf
        # that would put the packages elsewhere; what these say of an index or a proxy still counts
        said=$(TMPDIR=$work "$own" -I -m pip --python= install --no-user --target= "--prefix=$dir/venv" --no-cache-dir --disable-pip-version-check --no-input -r "$release/requirements.txt" 2>&1)
        code=$?
        settings=$(names 'PIP_[^=]*')
        settings=${settings:+, and that no setting of pip is in the way (set here: $settings)}
        if [ "$code" -ne 0 ]; then
            why=$(say "$said" | sed -n 's/^ERROR: //p' | tail -n 1 | cut -c 1-200)
            stop "Python could not install the packages CacheWarmer needs ($why). See that this computer is online$settings, then run this line again."
        fi
        "$own" -I -c "$look" >/dev/null 2>&1 ||
            stop "the packages CacheWarmer needs are not in $dir/venv, though pip reported no error. See that this computer is online$settings, then run this line again."
    }

    # The tray and doctor start this Python with the user's own variables, which `-I` leaves out. So a script that needs
    # what the tray needs is started that way once: a file beside it, tkinter and the packages.
    look_with_variables() {
        mkdir "$work/look"
        : >"$work/look/beside.py"
        say "import beside; $look" >"$work/look/look.py"
        ! "$own" "$work/look/look.py" >/dev/null 2>&1 || return 0
        set -- "$(names 'PYTHONHOME|PYTHONPATH|PYTHONSAFEPATH|PYTHONPLATLIBDIR')"
        [ -z "$1" ] || stop "CacheWarmer's Python does not work with a variable that is set on this computer ($1). Take it out of your shell profile, open a new terminal and run this line again."
        stop "CacheWarmer's Python in $dir/venv does not start its program. Delete that folder, then run this line again."
    }

    # Whether what starts CacheWarmer, or what the user wrote into his crontab, still names the environment of an install
    # by hand.
    old_environment_used() {
        {
            crontab -l
            cat "$config/systemd/user/cachewarmer.service" "$autostart" "$HOME/Library/LaunchAgents/com.cachewarmer.check.plist" \
                "$HOME/Library/LaunchAgents/com.cachewarmer.tray.plist"
        } 2>/dev/null | grep -v '^[[:space:]]*#' | grep -qF '.cachewarmer-venv/'
    }

    # Copies the program and makes the schedule. It writes straight to the terminal, and says itself how it went; only when
    # it breaks before it can is that said here, and its trace is kept back. `-I` leaves out the current folder and the
    # user's variables; the release is put on the path by name.
    start_installer() {
        interrupted=
        trap 'interrupted=1' INT TERM HUP       # it says that itself
        # where something may have to be said before its last line, that one is written into this file
        last=
        [ ! -d "$HOME/.cachewarmer-venv" ] || [ -e "$dir/old_venv_told" ] || last=$work/last
        set -- --tray --prove
        if [ "$system" = Linux ] && [ -z "$DISPLAY$WAYLAND_DISPLAY" ]; then
            set -- --prove
            [ -z "$ended" ] || [ -e "$autostart" ] ||
                say "CacheWarmer's icon was stopped for the update. The same line, run in a terminal at the desktop, starts it again."
        fi
        set -- "$own" -I -c "$run_installer" "$last" "$release" "$@"
        # for this run alone: it copies the variable into the schedule, and this terminal may be older than the line
        if [ -n "$one_hour" ]; then PI_CACHE_RETENTION=long "$@"; else "$@"; fi
        code=$?
        if [ -s "$last" ]; then
            case $code in
                # a line for the crontab must stay just above the last one, which speaks of `the line above`
                0 | 3) grep -qF 'the line above' "$last" || old_environment_used || {
                    touch "$dir/old_venv_told" 2>/dev/null
                    say "$HOME/.cachewarmer-venv is no longer used by CacheWarmer. You may delete that folder."
                } ;;
            esac
            cat "$last"
        fi
        [ "$code" -ne 4 ] || [ -z "$ended" ] || say "$unfinished" >&2
        case $code in
            0 | 3)
                if [ -z "$one_hour" ]; then
                    say 'No session is kept warm until the 1-hour cache is on. Run the same line again and it asks again.'
                elif [ -n "$wanted" ] && [ -z "$profile" ]; then
                    say "The 1-hour cache is not on for new sessions yet. Add this line to your shell's profile yourself, then restart the computer when it suits you: export PI_CACHE_RETENTION=long"
                fi ;;
        esac
        case $code in
            0 | 3 | 4) exit "$code" ;;
        esac
        [ -z "$interrupted" ] || stop 'it was interrupted. Run this line again.'
        stop "CacheWarmer's install.py broke off (it ended with $code). Run this line again."
    }

    # With a file named, all that install.py says is shown as it comes, but for what it says last: a line waits half a
    # second for another one or for the end.
    run_installer='import sys, runpy, threading
class Held:
    def __init__(self, out):
        self.out, self.held, self.lock, self.timer = out, "", threading.RLock(), None
    def __getattr__(self, name):
        return getattr(self.out, name)
    def write(self, text):
        with self.lock:
            self.held += text
            self.show(self.held.rstrip("\n").rfind("\n") + 1)
            self.timer = threading.Timer(0.5, self.waited)
            self.timer.daemon = True
            self.timer.start()
        return len(text)
    def waited(self):
        with self.lock:
            if self.timer is threading.current_thread():        # else more came meanwhile
                self.show(len(self.held))
    def show(self, size):
        self.out.write(self.held[:size])
        self.out.flush()
        self.held = self.held[size:]
    def keep(self, name):
        with self.lock:
            self.timer = None
            with open(name, "wb") as file:
                file.write(self.held.encode(self.out.encoding, "replace"))
            self.held = ""
class Errors:
    def __init__(self, held, out):
        self.before, self.out = held, out
    def __getattr__(self, name):
        return getattr(self.out, name)
    def write(self, text):
        with self.before.lock:
            self.before.show(len(self.before.held))
        return self.out.write(text)
last = sys.argv.pop(1)
sys.path.insert(0, sys.argv[1])
sys.excepthook = lambda *error: None
sys.argv[:2] = [sys.argv[1] + "/install.py"]
if last:
    sys.stdout = held = Held(sys.stdout)
    sys.stderr = Errors(held, sys.stderr)
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
finally:
    if last:
        sys.stdout = held.out
        held.keep(last)'

    trap clean EXIT
    trap '[ -z "$asking" ] || echo >/dev/tty; stop "it was interrupted. Run this line again."' INT TERM HUP
    # pystray is found and not imported: that opens the display, and fails where no icon can show
    look='import sys, importlib.util, tkinter, PIL; sys.exit(importlib.util.find_spec("pystray") is None)'
    system=$(uname -s)
    case $system in
        Darwin | Linux) ;;
        MINGW* | MSYS* | CYGWIN* | Windows*) stop 'this script is for macOS and Linux. On Windows, paste this line into PowerShell: irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.ps1 | iex' ;;
        *) stop "this script is for macOS and Linux, and this computer runs $system." ;;
    esac
    [ "$(id -u)" != 0 ] || stop 'CacheWarmer is installed for one user, not for root. Run this line again without sudo, as the user who runs Prime.'
    if [ -n "$CACHEWARMER_DIR$CACHEWARMER_NO_START" ] && { [ -z "$CACHEWARMER_DIR" ] || [ "$CACHEWARMER_NO_START" != 1 ]; }; then
        stop 'CACHEWARMER_DIR (a folder) and CACHEWARMER_NO_START=1 are for tests and go together. Set both or neither, then run this line again.'
    fi
    [ -n "$HOME" ] || stop 'the variable HOME is not set. Open a new terminal and run this line again.'
    dir=$(full "${CACHEWARMER_DIR:-${HOME%/}/.cachewarmer}")
    dir=${dir%/}
    own=$dir/venv/bin/python
    config=${XDG_CONFIG_HOME:-$HOME/.config}
    autostart=$config/autostart/cachewarmer-tray.desktop
    note=$dir/cache_set_by_install      # read by what removes CacheWarmer: for each profile how it was, then its path

    if ! has_prime; then
        say 'CacheWarmer keeps Prime sessions warm, and Prime is not on this computer. Get it from https://github.com/PrimeIntellect-ai/prime-agent and run this line again.'
        exit 1
    fi
    temp=$(full "${TMPDIR:-/tmp}")
    work=$(mktemp -d "${temp%/}/cachewarmer-XXXXXXXX" 2>/dev/null) ||
        stop "no folder could be made in $temp. See that you may write there, then run this line again."
    find_profile
    one_hour=           # the 1-hour cache is on, or will be
    wanted=             # the user said yes to it in this run
    only_here=          # this terminal has it, and the profile does not say why
    if [ "$PI_CACHE_RETENTION" = long ]; then           # as `cache_is_long` in cachewarmer.py
        one_hour=1
        [ -z "$profile" ] || profile_sets_it || only_here=1
    elif [ -n "$profile" ] && profile_sets_it; then
        one_hour=1
    elif read_one_hour; then
        one_hour=1 wanted=1
    fi
    find_python || get_python
    get_release
    doing=Installing
    [ ! -f "$dir/cachewarmer.py" ] || doing=Updating
    say "$doing CacheWarmer in $dir ..."
    stop_tray
    make_environment
    look_with_variables
    [ -z "$wanted" ] || switch_on
    [ -z "$only_here" ] ||
        say "This terminal has the 1-hour cache on, but no line that sets it was found in $profile. If you do not set it somewhere else yourself, open a new terminal and run the same line again, which then asks."
    start_installer
}

install_cachewarmer
