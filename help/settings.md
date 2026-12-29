# Settings

This page is for changing how CacheWarmer keeps your sessions warm, with every setting and variable, for showing a second machine in the same window, and for starting a session with one command.

Settings are in `.cachewarmer/state.json` in your user folder, under `settings`. The file appears the first time you pause or switch something. You can also write it yourself with only the settings you change:

    {"settings": {"limit_hours": 12}}

## Every setting

| Name | Default | What it is |
|---|---|---|
| `lead_tools` | `false` | Only `true` switches on the [tools for leads](lead-tools.md). What happens while they are off stands under the table |
| `owner` | `the user` | Your name: who the sessions belong to. Which names count stands under the table |
| `limit_hours` | 24 | A safety cap: after this many hours with nothing but pings a session is left alone, whatever its prices say. Only a [known wake](how-it-works.md#a-known-wake) that its pings pay for goes past it |
| `ping_text` | "CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed {time}, with no tool call." | The message sent. `{time}` becomes the time of the ping (like 9:15pm), so the reply in the transcript shows when the cache was warmed. A session with a [wait](lead-tools.md#a-goal) gets one sentence on it after this text |
| `models_ok` | not set | A list of model ids, as `["claude-opus-5-6"]`: a session on any other model is marked [in the window](window.md#a-sessions-row) and [in `list --json`](window.md#of-each-session). Missing, empty or not a list: nothing is marked |
| `usage_command` | `[]` | A command that prints how much of the week's allowance is used. Empty: nothing is run |
| `usage_file` | `""` | The file that the line of `usage_command` comes from. Empty: the line is trusted as printed |
| `host` | empty | The ssh name of [a second machine](#a-second-machine). Empty: there is none |
| `name` | the computer's name | What the window calls this machine |
| `host_name` | the value of `host` | What the window calls the second machine |
| `remote` | `python .cachewarmer/cachewarmer.py` | The command that runs CacheWarmer on the second machine. Its relative path starts from the folder an ssh login opens in, normally your user folder there |

**`lead_tools`** switches on [registering](lead-tools.md#register-a-session), [parks](lead-tools.md#park-a-session-until-you-return), [goals and waits](lead-tools.md#a-goal) and [handoff signals](lead-tools.md#handoff-signals). While it is off, a session is sent keep-warm pings and nothing else. `register`, `goal`, `wait`, `park`, `handoff`, `compact` and `handover` then change nothing: whatever their arguments, they answer with one sentence and exit 3. `list --json` has `lead_tools` `false` at its top. What was saved for a lead stays in the file and does nothing until the tools are on again.

**`owner`** is one line, of which 64 characters are used. A change made with `--by` and this name, in any casing, or with the word `owner`, is [yours](window.md#who-may-change-what), and your changes are written down under the name. A value that is empty, no text, `cli`, `session` or begins with `session ` counts as not set: those stand for a caller that gives no name.

**`usage_command`** is a list of arguments that begins with the program's full path. It runs at each 15-minute check, for at most 20 seconds, and must print `week <n>%`, in any casing. A line that says `STALE` or `UNKNOWN` is no reading. The number goes into [the day's file](how-it-works.md#the-days-files) as `allowance`.

**`usage_file`** tells CacheWarmer how old that line is, by the time the file was last written. If that was not within the hour, the line is no reading. The last good reading then counts until it is an hour old; after that the week is unknown.

The tray reads `host`, `name`, `host_name` and `remote` when it starts, so quit and reopen it after changing them.

The settings that only the tools for leads read are on [their own page](lead-tools.md#settings).

## Variables

| Name | What it is for |
|---|---|
| `PI_CACHE_RETENTION` | [Switch on the 1-hour cache](install.md#switch-on-the-1-hour-cache) |
| `CACHEWARMER_PRIME` | [Say where prime-agent is](install.md#say-where-prime-agent-is) |
| `CACHEWARMER_T3` | Say where `t3` is, for [goals and waits](lead-tools.md#a-goal) |
| `CACHEWARMER_ONE_HOUR` | Answer the install's question about the 1-hour cache beforehand, as below |

On macOS and Linux the install copies some variables into the schedule. After you change one, [install again](install.md#change-a-variable-on-macos-and-linux).

**`CACHEWARMER_ONE_HOUR`** is read by the one-line install where the 1-hour cache is not on yet. `yes` switches it on. `no` leaves it off, and then no session is kept warm. With any other value the install asks. Set it in the same terminal, before you paste the install line.

On Windows, in PowerShell:

    $env:CACHEWARMER_ONE_HOUR = 'yes'

On macOS and Linux:

    export CACHEWARMER_ONE_HOUR=yes

## A second machine

The tray can also show and steer the sessions of one more machine over ssh (on Windows with Windows' own OpenSSH, elsewhere the `ssh` on your `PATH`). That machine needs Python, prime-agent, the 1-hour cache, and an ssh login with a key (CacheWarmer cannot answer a password prompt).

1. Run the one line of its system there ([Install](install.md)), or copy `cachewarmer.py` and `install.py` to it and run `python install.py`. Its check also runs only while its user is logged on (a Windows machine with the `prime-agent daemon` task, or a Linux one with lingering on, is the exception).
2. Make CacheWarmer there answer over ssh. What that takes depends on its system:
   - **macOS and Linux, the cache:** the window asks it over ssh, which reads no interactive profile, so put the `export PI_CACHE_RETENTION=long` line where ssh sees it too (`~/.zshenv` for zsh; for bash at the top of `~/.bashrc`). The two lines that the one line adds to the profile are not enough for that.
   - **macOS and Linux, the program:** on your own machine, set [`remote`](#every-setting) to `.cachewarmer/venv/bin/python .cachewarmer/cachewarmer.py`, which is CacheWarmer's own Python after the one line. After an install by hand, with a `python3` 3.12 or newer there, it is `python3 .cachewarmer/cachewarmer.py`.
   - **Windows:** `remote` starts with `python` as shipped, so a `python` 3.12 or newer must answer there. The one line may have installed CacheWarmer without one. See it with `ssh <host> python --version`; if that names no such version, install Python from [python.org](https://www.python.org/downloads/windows/) there, with "Add python.exe to PATH" ticked.
3. On your own machine, set [`host`](#every-setting) to the name you use in `ssh <host>`, and restart the tray.

If a pause, a resume or a switch does not reach that machine, the tray sends it again every minute, also after a restart of the tray, until it arrives. A pause is given up once its end has passed. A resume is given up once the pause it lifts would have ended anyway, or after a day when the tray knows of no pause.

## Start a session

`start.py` starts one session on the 1-hour cache, with its first message, and tells you when the first reply is in. It runs on Windows only.

```
uv run --no-project --with pywinpty python $HOME/.cachewarmer/start.py --cwd <folder> --name <name> --prompt-file <file>
```

`uv` finds the Python for this command or brings it, so it is the same after either install. For CacheWarmer's other commands see [what to write in place of `python`](install.md#write-the-other-commands).

| Option | Default | What it is |
|---|---|---|
| `--cwd` | none, you give it | The folder the session works in |
| `--name` | none, you give it | The session's name. One that a running session already has is refused |
| `--prompt-file` | none, you give it or `--prompt` | The file with the first message, in UTF-8 |
| `--prompt` | none, you give it or `--prompt-file` | The first message itself |
| `--model` | `anthropic/claude-fable-5-2` | The model, as `<provider/model>`. It decides what the session costs |
| `--thinking` | `medium` | The thinking level |
| `--purpose` | `lead of <the folder's name>` | What the session is [registered](lead-tools.md#register-a-session) as. Only with the [setting](#every-setting) `lead_tools` on: with it off the session starts all the same, and stderr says that the tools are off |
| `--wait` | `240` | How many seconds it waits for the first reply |

Once the first reply is in and all is as you asked, it prints exactly one line on stdout:

```
{"session_id": "...", "name": "...", "first_reply_seen": true}
```

Everything else goes to stderr, the session's id as soon as the session exists. It ends with one of three exit codes:

- `0`: the session runs on the 1-hour cache and on the model you asked for. Only then is the line on stdout.
- `1`: no session, or no first reply in time. stderr has the reason, and the id if there is a session. It also starts nothing when the name is taken or no prime-agent daemon answers.
- `2`: the session runs, but its log shows the other cache or another model than you asked for. Its id is on stderr. A command with an option wrong or missing ends with `2` as well: it prints how to use it and starts nothing.

One start runs at a time on a machine, so that two in one folder cannot take each other's session. It holds the file `start.lock` in `.cachewarmer` until the first reply. A second start waits up to 7 minutes, then ends with `1` and says so: run it again.

The session starts on the machine that `start.py` runs on. To start one on [a second machine](#a-second-machine) with Windows, copy the file with the first message there and run `start.py` through ssh. `<host>` is the setting `host`, and `start.py` is beside the program that `remote` names:

```
scp <file> <host>:prompt.txt
ssh <host> uv run --no-project --with pywinpty python .cachewarmer/start.py --cwd <folder on that machine> --name <name> --prompt-file prompt.txt
```

The line on stdout comes back through ssh.
