# Security

This page says what CacheWarmer sends, runs and stores, and how to report a security problem.

## Report a problem

Report it privately through GitHub: [open a report](https://github.com/alts-agency/cachewarmer/security/advisories/new). Please do not open a public issue for it.

## What it sends

- **A ping, to a session of yours.** It is one short message: `CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed <time>, with no tool call.` The setting `ping_text` changes it.
- **Only a running, idle session at the top level gets one.** A session at work, a sub-agent, a session whose log shows the 5-minute cache, and one you switched off or paused get none. A T3 Code worker gets one only once you switch it on.
- **A ping is a turn of that session.** Prime sends it to your own provider, with the session's context, like any message you type.

With the [tools for leads](help/lead-tools.md) on, which they are not as shipped, it also sends:

- **Goal pings,** with the path of the goal's file and its proofs.
- **More in the ping of a session that waits:** what it waits for, in the words it gave, and the command that ends the wait.
- **A message when what a session waits for has come true.** It says what: the time, the path of the file, or the id and the state of the T3 Code thread. It also goes to a session on the 5-minute cache, a T3 Code worker or a session that is not running.
- **A word on a session's size or state:** when it has grown big, was compacted, goes cold, or has answered three goal pings with nothing done. It goes before another message or alone, and also to a session you switched off or paused with all. The first two can reach a session at work.

Each of these messages is a turn of that session too, paid like a ping. The settings `goal_text` and `handoff_texts` change the words of goal pings and of the messages on size, going cold and being stuck.

After a handover it also stops the old session, once that one is idle.

**Outside a session's own turns, its text goes to a model in one case only.** `compact_check.py` sends what was said in a session since its last compaction, with long tool calls and results cut, and the files named in the setting `records`. It sends them through `prime-agent` to the model it is given. It runs only when the setting `compact_check` names it and a `compact begin` is run, or when you run it yourself. A command of your own in `compact_check` is given the path of the session's log and its folder instead.

## Whom it talks to

CacheWarmer opens no port and calls no web service. It talks to other programs on your computer. If you set a second computer, it reaches that one with your own `ssh`. There it asks for the list of sessions and the costs, and passes on your clicks: a session's id, on or off, a pause, how often a goal is pinged, and your name from the setting `owner`. For a session that waits for a T3 Code thread there, it asks for the state of that thread. The list and the costs are shown in the window and not stored. The state of the thread is written to `cachewarmer.log` and sent to the session that waits for it.

## What it runs

- `prime-agent`: to list sessions and their scheduled jobs and to send; with the tools for leads also to stop a session after a handover; in `compact_check.py` to ask the model; in `start.py` to start and name a session.
- Your scheduler's commands, to see whether its check is scheduled: `schtasks` on Windows, `launchctl` on macOS, `systemctl` and `crontab -l` on Linux.
- `ssh`, only where a second computer is set.
- `t3`, only for a session that waits for a T3 Code thread, here or on the second computer.
- `taskkill` on Windows, to end a program it started that hangs.
- What you name yourself in the settings `usage_command`, `compact_check` and `compact_gate`.

## What it stores

All its files are in `.cachewarmer` in your user folder. On macOS and Linux only your user can open that folder. On Windows it has the rules of your user folder.

CacheWarmer asks for no key or password. But it reads the log files of your sessions, and those hold whatever was said there. The texts below are copied from them or given by a session. Known forms of keys and passwords are masked in the messages after a compaction, and in no other text.

### For everyone

- **Names, times and numbers.** Names of sessions, folders and models, paths of session logs, tokens, prices, and when each ping went. They are in most of its files.
- **When a terminal was last seen attached to a session.** The session's id and that time, in `tabs.json`.
- **Your words, when a session quotes them.** A session can ask for a change on your word, and quotes what you typed. `cachewarmer.log` keeps up to 200 characters of the quote, whether the change was made, refused or not begun.
- **The name given with a change.** Up to 64 characters, in `cachewarmer.log` and with the session's last change in `state.json`.
- **What you typed after a compaction.** The first three messages, up to 200 characters of each, in the file of that day, `daily/<date>.json`.
- **What a session read at its start.** Of the five largest things, and of a call that has no result yet: the path, or the tool and the first line it ran, up to 120 characters. It is in `state/offsets.json`, and for a session that took over from another also in the file of that day.

How long they stay:

- `cachewarmer.log` is renamed to `cachewarmer.log.1` at 200 KB, in place of the one before. So a line stays until the log has been renamed twice.
- The files in `daily` are deleted after 90 days.
- A time in `tabs.json` stays while the session is listed, and after that until it is 7 days old.
- An entry in `state/offsets.json` stays while the session runs, and after that until its log has not been written to for 90 days.

### With the tools for leads on

In `state.json`:

- **A registration:** the purpose, the reason to keep it warm and the line to keep in mind (`--boot`), each whole.
- **A goal's last answer:** up to 200 characters of what the session replied to a goal ping, until it goes on or answers the next one, or the goal ends or is handed over. A wake drops it too, unless it asked you something.
- **A paused goal's question:** up to 200 characters, until the pause ends.
- **A goal's proofs:** the text of each marked proof, whole, and where it is proven, up to 200 characters, until the goal ends or the proof is changed.
- **What a wait is for:** up to 200 characters, until the wait is over. While the message that wakes the session is on its way, also what has come true.

A handover passes the registration, the paused question, the proofs and the wait on to the new session, and drops the last answer. All of them go once a session has not run for 7 days, or 7 days after the time it waits for, where that is later. If you switch the tools off, what is saved stays in the file until you switch them on again.

In other files:

- `state/current.json` has the purpose of each registered session and a paused goal's question, up to 200 characters. Every 15-minute check writes this file anew, so the question stays until the first check after the pause ends.
- `cachewarmer.log` has up to 200 characters of the last reply of a session that is stuck at its goal. It also names what each session was woken for: the time, the path of the file, or the id and the state of the T3 Code thread. Both stay as long as the other lines of the log.

### Outside its folder

What `prime-agent`, `t3` and your own commands answer goes through a temporary file of your system, which is gone once it is read. `compact_check.py` puts the text it sends into a temporary folder and deletes it after the answer.

Removing CacheWarmer leaves your settings, the log and the day files. Delete the folder `.cachewarmer` if you do not want them.

## What the install does

The install script fetches the latest release from GitHub and the packages in `requirements.txt` from PyPI, or from the index your `pip` is set to. Where it finds no fitting Python, `winget` brings one on Windows, and `uv`, if you have it, on macOS and Linux.

- **On Windows** it runs PowerShell, Python and `pip`, and `explorer.exe` to start the icon.
- **On macOS and Linux** it runs `curl`, Python, `pip` and your system's own small tools, `crontab -l`, and `launchctl` on macOS or `systemctl` on Linux. On Linux it also asks `busctl` and `apt-cache` what is there.
- **At its end** it starts the check and the icon and runs `doctor`, which look for `prime-agent` and the schedule.

Outside its folder it makes the scheduled check and the start at login. It switches on Prime's 1-hour cache only if you say yes: a variable of your account on Windows, two lines in your shell profile elsewhere. [Install by hand, update and remove](help/install.md) has each step. Removing it, with the one line or by hand, runs PowerShell on Windows, `launchctl` on macOS and `systemctl` and `crontab -l` on Linux.
