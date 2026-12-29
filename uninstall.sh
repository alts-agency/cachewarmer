#!/bin/sh
# Removes CacheWarmer from macOS or Linux. Paste this line into a terminal:
#
#   curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/uninstall.sh | sh
#
# It takes away the schedule, the start at login, the running icon, the program with its environment and a Python that the
# install brought, and the two lines of the install in the shell profile. It leaves the settings, the logs and the day
# files. It needs no Python. Broken off at any point, the same line finishes it.
#
# For tests, in the environment only: CACHEWARMER_DIR (another folder than ~/.cachewarmer) and CACHEWARMER_NO_START=1 (no
# schedule, no start at login, no shell profile; each is named as left out), only together.
#
# As in install.sh, all of it is one function that the last line calls, so a download cut in the middle runs nothing.
# Plain POSIX sh, for macOS' old bash and Debian's dash; plain ASCII.

exec 3>&2 2>/dev/null

remove_cachewarmer() {
    exec 2>&3 3>&- </dev/null           # the script is read to its end: nothing that is started here takes the input
    beside=             # the new text of a profile, not in its place yet
    switched_off=       # what is still to be said of the 1-hour cache: the next run finds it off and does not say it
    comment='# CacheWarmer: the 1-hour cache of Prime'
    export_line='export PI_CACHE_RETENTION=long'

    say() { printf '%s\n' "$1"; }

    stop() {
        say "Removal stopped: $1${switched_off:+ $switched_off $new_terminal}" >&2
        exit 1
    }

    clean() {
        trap '' INT TERM HUP
        [ -z "$beside" ] || rm -f "$beside"
    }

    # Whether a file, a folder or a link of this name is there; a link also when what it leads to is gone.
    there() { [ -e "$1" ] || [ -L "$1" ]; }

    # The first line of what a command said, for a sentence.
    why() {
        line=$(say "$1" | sed -n '/[^[:space:]]/{p;q;}')
        say "${line%.}"
    }

    # A link goes, and what it leads to stays. A check that still runs may write into a folder that is being removed.
    remove() {
        there "$1" || return 0
        tried=1
        until said=$(rm -rf "$1" 2>&1); do
            [ "$tried" -lt 3 ] ||
                stop "a file of CacheWarmer could not be removed ($(why "$said")). See that you may write in its folder, then run this line again."
            tried=$((tried + 1))
            sleep 1
        done
    }

    # From here to `stop_tray` as in install.sh, a copy because each script is loaded alone.
    full() {
        case $1 in
            /*) say "$1" ;;
            *) say "$PWD/$1" ;;
        esac
    }

    # Whether a line of the profile, outside a comment, gives the variable the value `long`, however the user wrote it.
    profile_sets_it() {
        ends='[:blank:];&|'
        word="([^$ends\"'\\#]|\\\\.|'[^']*'|\"([^\"\\]|\\\\.)*\")#*"
        sets="(PI_CACHE_RETENTION=(long|\"long\"|'long')|\"PI_CACHE_RETENTION=long\"|'PI_CACHE_RETENTION=long')([$ends]|\$)"
        LC_ALL=C grep -qE -e "^(($word|[$ends])*[$ends])?$sets" -e "^(([^$ends#]#*|[$ends])*[$ends])?$sets" "$profile" 2>/dev/null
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

    # Ends the icon that runs from this folder.
    stop_tray() {
        found=$(trays)
        waited=0
        while [ -n "$found" ]; do
            [ "$waited" -lt 15 ] ||
                stop "CacheWarmer's icon did not stop in 15 seconds. Choose Quit in its menu, then run this line again."
            for process in $found; do kill "$process" 2>/dev/null; done         # it may have ended by itself
            sleep 1
            waited=$((waited + 1))
            found=$(trays)
        done
    }

    # ---- the schedule and the start at login, as install.py makes them ----

    is_loaded() { launchctl print "gui/$(id -u)/$1" >/dev/null 2>&1; }

    # Takes out the LaunchAgent $1, which is $2, then its file.
    remove_agent() {
        if is_loaded "$1" && ! said=$(launchctl bootout "gui/$(id -u)/$1" 2>&1); then
            waited=0
            while is_loaded "$1"; do            # it may only have been slow to end
                [ "$waited" -lt 5 ] || stop "macOS did not remove $2 ($(why "$said")). Restart the computer, then run this line again."
                waited=$((waited + 1))
                sleep 1
            done
        fi
        remove "$agents/$1.plist"
    }

    # Without a session, as over ssh, nothing answers: then the files alone go, also the link that `enable` made.
    remove_timer() {
        session=
        ! systemctl --user show-environment >/dev/null 2>&1 || session=1
        if [ -n "$session" ]; then
            [ ! -e "$units/cachewarmer.timer" ] || said=$(systemctl --user disable --now cachewarmer.timer 2>&1) ||
                stop "Linux did not remove the scheduled check ($(why "$said")). Restart the computer, then run this line again."
            # that does not end a check that runs
            [ ! -e "$units/cachewarmer.service" ] || said=$(systemctl --user stop cachewarmer.service 2>&1) ||
                stop "Linux did not end the check that runs ($(why "$said")). Restart the computer, then run this line again."
        fi
        for name in timers.target.wants/cachewarmer.timer cachewarmer.timer cachewarmer.service; do remove "$units/$name"; done
        [ -z "$session" ] || systemctl --user daemon-reload >/dev/null 2>&1
    }

    # The line that install.py prints where there is no systemd, put there by the user. As `in_crontab` in cachewarmer.py.
    tell_crontab() {
        [ -z "$testing" ] || return 0
        ! crontab -l 2>/dev/null | grep -v '^[[:space:]]*#' | grep -q 'cachewarmer\.py[^[:space:]]* check' ||
            say 'Your crontab still has the line that runs CacheWarmer: remove it with `crontab -e`.'
    }

    # ---- the shell profiles ----

    # Runs $1 for each file that install.sh wrote to by its note, and for each it could have chosen. `profile` is the file,
    # `was` how the note says it was before.
    each_profile() {
        if there "$note"; then
            [ -f "$note" ] && [ -r "$note" ] || stop "$note could not be read. See that you may read it, then run this line again."
            while IFS= read -r was && { IFS= read -r profile || [ -n "$profile" ]; }; do "$1"; done <"$note"
        fi
        was=
        for profile in "$(full "${ZDOTDIR:-$HOME}")/.zshrc" "${HOME%/}/.zshrc" "${HOME%/}/.bashrc" "${HOME%/}/.bash_profile" \
            "${HOME%/}/.bash_login" "${HOME%/}/.profile"; do "$1"; done
    }

    # Sets `pairs` to the numbers of the lines where the two lines begin, just as install.sh writes them. Any other way to
    # set the variable is the user's own.
    find_lines() {
        pairs= number=0 before=
        [ -f "$profile" ] || return
        if [ ! -r "$profile" ]; then
            [ -z "$was" ] || stop "$profile could not be read. See that you may read it, then run this line again."
            return 1
        fi
        while IFS= read -r line || [ -n "$line" ]; do
            number=$((number + 1))
            [ "$before" != "$comment" ] || [ "$line" != "$export_line" ] || pairs="$pairs $((number - 1))"
            before=$line
        done <"$profile"
        [ -n "$pairs" ]
    }

    look_for_lines() { ! find_lines || has_lines=1; }

    size_of() { say "$(($(wc -c)))"; }          # macOS puts spaces before it

    # The text of `real` without the pairs. By head and tail: sed and awk may add a line end to a last line without one.
    other_lines() {
        from=1
        for pair in $pairs; do
            [ "$pair" -eq "$from" ] || head -n $((pair - 1)) "$real" | tail -n "+$from"
            from=$((pair + 2))
        done
        tail -n "+$from" "$real"
    }

    # Takes the two lines out of the profile. The new text is made beside the file, with its rights, and moved over it
    # whole; where the profile is a link, that is the file it leads to.
    take_out() {
        find_lines || return 0
        refused="$profile could not be written, so CacheWarmer's two lines for the 1-hour cache are still in it. See that you may write to that file and in its folder, or take the lines out yourself, then run this line again."
        real=$profile
        while [ -L "$real" ]; do
            to=$(readlink "$real") || stop "$refused"
            case $to in
                /*) real=$to ;;
                *) real=${real%/*}/$to ;;
            esac
        done
        size=$(size_of <"$real")
        for pair in $pairs; do size=$((size - ${#comment} - ${#export_line} - 2)); done
        follows=$(tail -n "+$((pair + 2))" "$real" | size_of)
        [ "$follows" -gt 0 ] || [ -z "$(tail -c 1 "$real")" ] || size=$((size + 1))       # the last line has no line end
        [ "$(other_lines | size_of)" = "$size" ] || stop "$refused"
        # Only with nothing below the lines can the file be as it was: else the line end that the install added parts the
        # user's old last line from his new one.
        case $was:$follows:$size in
            'no line end:0:0') ;;
            'no line end:0:'*) size=$((size - 1)) ;;
        esac
        if [ "$was:$follows:$size" = absent:0:0 ] && [ ! -L "$profile" ]; then
            rm -f "$profile" 2>/dev/null || stop "$refused"
        else
            beside=$(mktemp "$real.XXXXXXXX" 2>/dev/null) || stop "$refused"
            (           # not in braces: what a Ctrl+C says would go where the errors go
                cp -p "$real" "$beside" &&
                    if [ "$size" -eq 0 ]; then cat /dev/null >"$beside"; else other_lines | head -c "$size" >"$beside"; fi &&
                    [ "$(size_of <"$beside")" = "$size" ] && mv -f "$beside" "$real"
            ) 2>/dev/null || stop "$refused"
            beside=
        fi
        taken=1
    }

    look_if_set() { ! profile_sets_it || still_on=1; }

    # Whether a line of the user's own keeps the cache on: in one of those files, or in another that a shell reads at its
    # start. help/settings.md has him write one into ~/.zshenv for a second machine.
    is_still_on() {
        still_on=
        each_profile look_if_set
        for folder in "$(full "${ZDOTDIR:-$HOME}")" "${HOME%/}"; do
            for profile in "$folder/.zshenv" "$folder/.zprofile" "$folder/.zlogin"; do look_if_set; done
        done
        [ -n "$still_on" ]
    }

    trap clean EXIT
    trap 'stop "it was interrupted. Run this line again."' INT TERM HUP
    system=$(uname -s)
    case $system in
        Darwin | Linux) ;;
        MINGW* | MSYS* | CYGWIN* | Windows*) stop 'this script is for macOS and Linux. On Windows, paste this line into PowerShell: irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/uninstall.ps1 | iex' ;;
        *) stop "this script is for macOS and Linux, and this computer runs $system." ;;
    esac
    [ "$(id -u)" != 0 ] || stop 'CacheWarmer is installed for one user, not for root. Run this line again without sudo, as the user who runs Prime.'
    if [ -n "$CACHEWARMER_DIR$CACHEWARMER_NO_START" ] && { [ -z "$CACHEWARMER_DIR" ] || [ "$CACHEWARMER_NO_START" != 1 ]; }; then
        stop 'CACHEWARMER_DIR (a folder) and CACHEWARMER_NO_START=1 are for tests and go together. Set both or neither, then run this line again.'
    fi
    [ -n "$HOME" ] || stop 'the variable HOME is not set. Open a new terminal and run this line again.'
    testing=$CACHEWARMER_NO_START
    dir=$(full "${CACHEWARMER_DIR:-${HOME%/}/.cachewarmer}")
    dir=${dir%/}
    note=$dir/cache_set_by_install
    agents=$HOME/Library/LaunchAgents
    config=${XDG_CONFIG_HOME:-$HOME/.config}
    units=$config/systemd/user
    autostart=$config/autostart/cachewarmer-tray.desktop
    new_terminal='Terminals already open still have it on: open a new one before you install CacheWarmer again.'
    [ ! -d "$dir" ] || [ -x "$dir" ] || stop "$dir could not be opened. See that you may open that folder, then run this line again."

    # only what an install puts there, by name: everything else in the folder is the user's
    names='assets __pycache__ venv python old_venv_told cache_set_by_install.new cache_set_by_install.old'
    for name in cachewarmer.py tray.pyw start.py compact_check.py; do names="$name $name.new $names"; done
    installed=
    for name in $names cache_set_by_install; do ! there "$dir/$name" || installed=1; done
    has_lines=
    each_profile look_for_lines
    if [ -z "$testing" ]; then
        [ -z "$has_lines" ] || installed=1
        if [ "$system" = Darwin ]; then
            for name in com.cachewarmer.check com.cachewarmer.tray; do
                ! there "$agents/$name.plist" && ! is_loaded "$name" || installed=1
            done
        else
            for name in "$units/timers.target.wants/cachewarmer.timer" "$units/cachewarmer.timer" "$units/cachewarmer.service" \
                "$autostart"; do ! there "$name" || installed=1; done
        fi
    fi
    if [ -z "$installed" ]; then
        say 'CacheWarmer is not on this computer.'
        tell_crontab
        return 0
    fi

    if [ -n "$testing" ]; then
        say 'Left out: removing the scheduled tasks'
        say 'Left out: removing the start at login'
    elif [ "$system" = Darwin ]; then
        remove_agent com.cachewarmer.check 'the scheduled check'
        remove_agent com.cachewarmer.tray 'the start at login'
    else
        remove_timer
        remove "$autostart"
    fi
    stop_tray
    for name in $names; do remove "$dir/$name"; done
    taken=
    if [ -z "$testing" ]; then
        each_profile take_out
    elif [ -n "$has_lines" ]; then
        say 'Left out: the two lines in the shell profile'
    fi
    [ -z "$taken" ] || is_still_on || switched_off='The 1-hour cache is switched off again, as it was before the install.'
    # The note goes last: while it is there, CacheWarmer counts as not removed, and it says how the profiles were.
    remove "$note"
    left=
    # an empty folder holds nothing of his
    rmdir "$dir" 2>/dev/null || ! there "$dir" ||
        left=" Your settings and the log are still in $dir: delete that folder if you do not want them."
    say "CacheWarmer is removed.$left"
    tell_crontab
    [ -n "$testing" ] || [ ! -d "$HOME/.cachewarmer-venv" ] ||
        say "$HOME/.cachewarmer-venv, the environment of an install by hand, is left. You may delete that folder."
    if [ -n "$switched_off" ]; then
        say "$switched_off"
        say "$new_terminal"
    fi
}

remove_cachewarmer
