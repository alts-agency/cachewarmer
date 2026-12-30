# The window

This page is for reading and using the CacheWarmer window: what each mark and word in it means, how to switch a session or pause them all, how to do the same from a terminal, who may change what, and what other programs can read.

## Use

Open the window from the tray icon. On Windows, click the icon. On macOS, and on Linux with AppIndicator, a click opens the menu: choose "Open CacheWarmer".

![The CacheWarmer window: five sessions with their model, context, time idle, next ping and a switch for each](images/sessions.png)

You see your running sessions, how long each has been idle and when it will next be pinged. There you can:

- **Switch one session.** Its switch turns warm on or off.
- **Pause them all.** Choose a time, an hour from 6 am to 2 pm, and click "Pause all until". The pause ends the next time the clock reads that hour. Until then the head says `Paused until 9:00 am`.
- **Resume them all.** While they are paused, the button says "Resume all".

The tray menu has "Pause all until 9:00 am" and "Resume all" too, and "Quit", which ends the tray. Escape closes the window.

**On Linux without AppIndicator** the icon is a plain Xorg one: the [packages for the icon](install.md#packages-for-the-icon) are missing, or the desktop shows only old-style tray icons. A click opens the window, but there is no menu and no notification. You end the tray with `pkill -f tray.pyw`. A desktop with no tray at all shows no icon: use [the commands](#from-a-terminal).

### How many are warm

The head says how many sessions are kept warm: `3 of 5 warm`. It counts those that are at work or will get a next ping. One you have just switched on or resumed counts too, until its machine has answered.

A session that is off, parked, `cold`, over its limit, being ended or on the [5-minute cache](how-it-works.md#sessions-on-the-5-minute-cache) is not counted, also where its switch is on.

When you open the window and a machine's last answer is more than 10 minutes old, the head says `Loading…` and its rows stand without a next ping. That lasts until each such machine has answered or failed. `Not listed` stands there when no machine has answered since the tray started and each has failed.

### When Prime is not open

There is no session then, so there is nothing to keep warm. The head says `0 of 0 warm`, and your sessions are back once you open Prime.

| In place of the rows | When |
|---|---|
| `Prime is not open.` | with one machine |
| `Laptop: Prime is not open.` | with two machines: on the one it names. The rows of the other stay as they are, and the head counts those |

### A session's row

Each session is a row under its folder's name. With two machines, the rows are grouped by machine.

Two sessions of one folder are told apart by when each started, if its name ends in a time stamp: `_<zone><DDMMYYHHMM>`, the zone in three or four capital letters, as `_UTC1512261650`. Else they are told apart by their names.

| Mark | What it means |
|---|---|
| `Opus 5.6` | the column `Model`: the model of its last reply, or the one it was changed to since; in amber where it is not in the [setting](settings.md#every-setting) `models_ok`. An id of another form stands as it is, without `claude-`, cut where it is longer than the column; empty where its log names none |
| `5 min` | the session is on the [5-minute cache](how-it-works.md#sessions-on-the-5-minute-cache) and never pinged; left out where a row needs the room for its start time |
| Context | the tokens of its last request |
| Idle | the time since the last request of a turn that was not our keep-warm ping |
| Next ping | when it is pinged next, or one of the [words in place of a time](#words-in-place-of-a-time) |
| Switch | warm on or off |
| `working` | it is in a turn |
| `in one turn since ...` | one turn for 3 hours or more, since the message that opened it (with the day, where that is not today): it may be stuck |
| `no tab` | no terminal is attached to it. Left out where that is not sure: after the session's worker was started again (as after a crash), until a terminal has been seen attached to it again, and while Prime gives no count |
| `over limit: warming no longer pays` | nothing but pings has happened in it for as long as [warming it pays](how-it-works.md#how-long-a-session-is-kept-warm), or for `limit_hours`, and no [known wake](how-it-works.md#a-known-wake) that its pings pay for is ahead |
| Grey row, `off`, `by you, 6 Dec` | its switch is off, with who did that and when; `by <owner>` where the [setting](settings.md#every-setting) `owner` has your name |
| `woken 8 times in 24 h, $14` | on a row that is off: how often it was [woken](how-it-works.md#why-a-rebuild-was-cold) all the same in the last 24 hours, and what the first reply of each wake cost, not the work after it |
| `T3 worker` | T3 Code started it as a worker (its first message begins `<t3_code_instructions>`); only you switching it on warms it |

Where the line under a name has no room for all of it, what the session does keeps its place, and so does `woken ...`. `harness goal: active` (the session has a /goal of [the harness's own](lead-tools.md#a-goal)) and `no tab` are left out, in that order, as far as needed. After that the words are shortened.

With the tools for leads on there are [more marks](lead-tools.md#in-the-window).

### Words in place of a time

| Next ping says | Why no time stands there |
|---|---|
| nothing | it is off or parked, or the window was just opened and its machine has not answered yet |
| `…` | you have just switched it on or resumed, and its machine has not answered yet |
| `Paused` | everything is paused |
| `busy` | it is working, compacting, parked on quota, or running a command or sub-agents |
| `busy 4 h` | the same, in one turn for 3 hours or more, counted from the message that opened it |
| `cold` | its cache is gone, or will be before the next check can ping it. It is kept warm again after you next use it. [When that is](#when-a-session-is-cold) |
| `none` | it is over its limit, or on the [5-minute cache](how-it-works.md#sessions-on-the-5-minute-cache) |
| `Unreachable` | its machine has not answered for [more than 10 minutes](#when-a-machine-does-not-answer) |

### When a session is cold

- It has been quiet for 58 minutes or more, or will have been at its next check: after a pause or a sleeping computer, say. Where the 15-minute check pings it, that is 57 minutes, so `cold` can stand there up to a quarter of an hour earlier.
- Or, since its last request, its worker was started again (after a crash, say), its context was compacted or its model was changed.

### When a machine does not answer

Here `Laptop` is the machine you sit at and `Desktop` is a [second one](settings.md#a-second-machine).

| The window says | When |
|---|---|
| `Laptop sessions could not be listed.` | the machine you sit at does not answer; if you have a second one, this stands only while there are no rows of the first to show |
| `Laptop did not answer: your change is sent again each minute.` | a switch you clicked has not arrived there yet |
| `Laptop, not listed since 10:45 pm` | with two machines, on the line with its name: from when its rows are |
| `Desktop, not reached since 10:45 pm` | with two machines, the same for the second |
| `Desktop not reached.` | with two machines, while there are no rows of the second to show |
| `Desktop not reached: your change is sent again each minute.` | with two machines, a switch you clicked has not arrived on the second yet |

For 10 minutes from the first call that failed, the rows stay as they were and their switches work. Each switch shows what you chose, which is sent again each minute until it arrives. After the 10 minutes the rows say `Unreachable`.

For the other machine, more than 10 minutes in which it was not asked do not count: a closed window calls no machine to list its rows, and a sleeping computer calls none at all. The 10 minutes then begin anew with the next call, so its rows are there when you open the window.

A machine that runs an older CacheWarmer shows the same rows without the context size and the model.

### Warnings

| Under the head | When |
|---|---|
| `Laptop: no check for 25 min` | no check has got through for more than 20 minutes |
| `1-hour cache is off (laptop): run cachewarmer.py doctor.` | the 1-hour cache is off: [switch it on](install.md#switch-on-the-1-hour-cache) |

### What warming saved yesterday

Under the list, always in sight, one line says [what warming saved](how-it-works.md#what-it-saved) yesterday, with two machines the sum of both. The button `Costs` stands right of it.

| Foot | When |
|---|---|
| `Yesterday: warming saved $70.34` | every machine told its sum; below zero the pings cost more than they saved: `-$0.03`; nothing warmed or saved: `$0.00` |
| `Yesterday: warming saved $66.90, laptop only` | the other machine was not reached, has no number for yesterday (yet), or runs an older version; the name is the setting `name` of the machine that told |
| no words | no machine can tell, or one has not answered yet since the tray started |

### The costs view

A click on `Costs` shows what each folder's sessions spent, on which model, and what warming them saved. `Sessions` at its foot, or Escape, turns the window back. A closed window opens on the list.

![The Costs view: five folders, what each spent and what warming saved, with the total at the foot](images/costs.png)

The head has the sum: `Warming saved $70.34`. The button right of it has the period:

- `Yesterday`, on which the view opens each time;
- `Today`, so far;
- `Last 7 days`, today and the six days before.

The table has the machines in the order of the list, and in each the folder that spent most first. A folder has a line for each model it used in the period, the one that cost most first. Its name and what was saved stand on its first line only.

| In the table | What it means |
|---|---|
| `Model` | the model, in short: `Opus 5.6`; one of another provider by its id: `gpt-6.1-sol`. A compaction stands under the model Prime compacts with, which can be another than the session's |
| `not named` | the last line of a folder: what was measured before the model was kept, or what nothing names a model for |
| `Cache read` | the tokens that model read from the cache: it had seen them before, and they are cheap. `343M` and `26.9M` are millions, `61k` thousands, `<1k` is fewer than 1,000, a dash is none, or not known |
| `Cache written` | the tokens it wrote to the cache: new ones, which are dear. Written as `Cache read` |
| `Spent` | all that the folder's sessions were billed for that model in the period, pings and compactions too. It also holds the answers, and the prompt tokens that were not cached: next to nothing on Claude, but on models of other providers they can be most of it |
| `Saved` | what warming them saved: green above zero, amber below, where the pings cost more than they saved; a dash is nothing |
| `others` | the last row: the sessions without a folder. Once a session is [registered](lead-tools.md#register-a-session), only the folders of registered sessions are named, and all other sessions are in `others` |
| `Total` | all lines added up: the tokens, and the cents shown |

Two models under one name can be two sessions, a session that was moved to another model, or a session and its compactions. The list of sessions says which model each one is on now.

Each machine is asked (`costs --json`) at the click and then every minute while this view is open, never otherwise. The head says `Loading…` until each has answered or failed. Choosing another period asks no machine.

**The last 7 days** count only from the day after the last one without a number (a day before the measurement or the day of the update, say), and on both machines from the same day. Where that is not the first of the seven, the head and the total say from when: `Warming saved $12.34 since 25 Dec`. From midnight to the first 15-minute check yesterday has no number yet, so for those minutes the seven days count from today.

| In place of amounts, or beside them | When |
|---|---|
| a row with no model and dashes for the tokens | with two machines: the other one runs an older version, which tells no models; what it spent and saved is in the sums. Or the folder spent nothing in the period, and only pings are counted in `Saved` |
| `Desktop, not reached` | with two machines: the second did not answer, or runs an older version without `costs` |
| `Laptop, could not be read` | with two machines: the one you sit at did not answer |
| `Desktop, not measured yet` | with two machines: it has no number for the period (yet): for yesterday after midnight, until its first 15-minute check, say |
| `Total, laptop only`, `Total since 25 Dec, laptop only` | with two machines: the other one has one of those three lines and is not in the sums; the name is the setting `name` of the machine that told |
| a machine's name with no row under it | with two machines: nothing was spent or saved there in the period |
| `Not measured yet.` | no machine has a number |
| `Not reached.` | no machine answered |

### From a terminal

    python $HOME/.cachewarmer/cachewarmer.py check --dry-run    # what the next check would send; sends nothing
    python $HOME/.cachewarmer/cachewarmer.py check --short --dry-run    # the same for the minute check
    python $HOME/.cachewarmer/cachewarmer.py list --json
    python $HOME/.cachewarmer/cachewarmer.py set <sessionId> off --by owner
    python $HOME/.cachewarmer/cachewarmer.py pause --until 09:00 --by owner
    python $HOME/.cachewarmer/cachewarmer.py resume --by owner

The one line gives CacheWarmer a Python of its own: [what to write in place of `python`](install.md#write-the-other-commands).

`set` takes a full id or the start of one that fits a single session.

`--by owner` marks a change as yours, and so does your name, `--by "<name>"`, as the [setting](settings.md#every-setting) `owner` has it. From a lead, both need `--words`: see [how a lead passes on your word](#how-a-lead-passes-on-your-word).

`list --json` is for other programs: [its fields](#the-fields-of-list---json).

## Who may change what

What you do yourself, no one else undoes:

- A session you switched on or off is not switched the other way.
- Pausing all and resuming are yours alone.

You do it yourself in the window, with `--by <your name>` (the [setting](settings.md#every-setting) `owner`, `the user` where it is not set) or with `--by owner`. Capitals make no difference in either.

**Others** may do this:

- Switching off, which stops the warming, is for the session itself or for you. A session is itself when `RLM_SESSION_ID` in its shell is its id.
- Anyone may switch off a session that is not running.
- Anyone may switch a session on, with three exceptions:
  - One you switched off, or parked, is for you alone.
  - One parked by anyone else is for the session itself or for you.
  - A T3 Code worker is warmed only when you switch it on. From anyone else the command is taken and logged, and the worker stays unwarmed.
- Parks, goals, waits and handovers have [rules of their own](lead-tools.md#who-may-change-what).

**A refused change** leaves things as they were. The log says `change refused: ...` with the reason in brackets, which calls you by the setting `owner`: `only <owner> pauses and resumes`, or `<owner> set it 26 Dec 04:40`. `set`, `pause` and `resume` then exit 1.

### Who counts as you

Three things, and no other:

- **A call with no session behind it**, so with no `RLM_SESSION_ID`: the tray, or your own shell with `--by <your name>` or `--by owner`. Without `--by` your shell is only `cli`, and what is yours alone does not work from it.
- **A message you typed into a session.** That is what ends a [park](lead-tools.md#park-a-session-until-you-return).
- **A lead that passes on your word**, as below: a Prime session of depth 0.

With no session behind it, `--by <any name> --words owner` is you too, whatever this machine calls you. The window of your other computer says it so, as your name may be another there.

**The known limit:** a call with no session behind it that gives your name is taken as you. So the rule holds back a lead that does not mean to say it is you. It does not hold back one that clears its environment (`env -u RLM_SESSION_ID`), or a program that is not a Prime session.

### How a lead passes on your word

It adds your words to the command: `--by <your name> --words "<your sentence or a part of it>"`, or the same with `--by owner`. The program looks for them in that lead's own log. They must be one of these:

- **Your newest message there, whole,** however short: `Yes` will do. The sentence mark at its end may be left out.
- **At least 12 characters of any message you typed there.**

In both, spaces are made one and capitals make no difference. These never count:

- The session's opening message, which a program may have written. The same words typed again later do count.
- A message more than 4 MB back in the log.
- An older short message: it is not a word for anything now.

A change made so is logged as `change: set off <name> by <your name> via <lead>: "<words>"`. Without words, or where they are not found, the answer is `quote the message of <your name> that says it`. A T3 thread, a sub-agent (depth over 0) and a session the list does not have are refused with the reason.

All the commands that take `--by` hold to this.

## Who changed what

`set`, `park`, `pause`, `resume`, `register`, `goal`, `wait`, `handoff`, `compact` and `handover` take `--by <who>`. Without it the change is by `session <RLM_SESSION_ID>` inside a Prime session, else by `cli`. `--by owner`, your name and a click in the window are all written as the name in the setting `owner`.

- **The log** has one line for each change: `change: set off <session> by <your name>`.
- **`state.json`** keeps the latest for each session under `changes`, and a pause or resume under `all`. Goals, waits, handoffs, compactions and handovers are only logged, so that a row goes on saying who switched it off or parked it.

## The fields of `list --json`

The answer is one object. At its top:

| Field | What it is | `null` or absent |
|---|---|---|
| `lead_tools` | `false`: the [tools for leads](lead-tools.md) are off | absent while they are on |
| `prime_open` | `false`: Prime is not open on this machine, so `sessions` is empty | absent while it is open |
| `paused_until` | when the pause of all ends | `null` when nothing is paused |
| `unchecked_min` | the minutes since a check last got through, or since the install if none has | `null` when neither is known |
| `cache_long` | `true` or `false`: whether the [1-hour cache](install.md#switch-on-the-1-hour-cache) is switched on where the command runs | |
| `context_sizes` | for leads: the [settings](lead-tools.md#settings) `context_plan` and `context_top`, as a list | `null` when they are not two whole numbers above zero, and with the tools for leads off |
| `saved` | [what warming saved](how-it-works.md#what-it-saved) yesterday | `null` when that is not known |
| `sessions` | a row for each running session, with the fields below | |

Every time in it is an ISO time with its offset from UTC, as `2026-12-26T14:35:00+08:00`.

### Of each session

| Field | What it is | `null` or absent |
|---|---|---|
| `sessionId` | its full id | |
| `name` | its name; without one, the first 8 characters of its id | |
| `project` | the name of its folder, without the path; empty where it has none | |
| `idle_min` | the minutes since the last request of a turn that was not our keep-warm ping | |
| `busy_min` | how many minutes ago its present turn was opened, by its log | `null` when it is idle, and when it is busy with no turn under way: only a background command or sub-agents run |
| `warm` | `true`: its switch is on. `false`: it is off, or its `reason` is `parked`, `far wait` or `T3 worker` | |
| `cache` | `5m` or `1h` | `null` when unknown |
| `cache_from` | how `cache` is known: `declared` (it registered so), `detected` (from its log) or `unknown` | |
| `purpose` | what it [registered](lead-tools.md#register-a-session) for. Not registered: `T3 worker` for one of those, else, with the tools for leads on, what its name says | `null` when none of these says it |
| `registered` | `true` or `false`; `false` with the tools for leads off | |
| `changed` | the latest change of its switch or park: `what`, `by` and `at` | `null` when there was none |
| `off_by_rule` | for leads, `true`: it is off because it [registered without a reason](lead-tools.md#register-a-session) | absent on every other session |
| `next_ping` | when it is pinged next | `null` when no ping is ahead: `reason` says why |
| `reason` | why no ping is ahead: `off`, `parked`, `T3 worker`, `paused`, `busy`, `ending`, `5-minute cache`, `far wait`, `over limit` or `cold` | `null` when `next_ping` has a time |
| `never_pinged` | `true`: it is on the [5-minute cache](how-it-works.md#sessions-on-the-5-minute-cache) | absent on every other session |
| `state` | [one word](#the-words-of-state) for what it does | |
| `stuck` | for leads, `true` or `false`: three goal pings in a row were answered by asking or waiting. Also beside the `state` `needs_owner` | |
| `clients` | how many terminals are attached to it, as Prime counts them. It can be 0 with the tab open after the session's worker was started again: `no_tab` says whether a 0 is true | `null` when unknown |
| `no_tab` | `true`: no terminal is attached to it, and that is sure | absent when one is attached, when `clients` is `null`, and after its worker was started again until a check has seen a terminal on it |
| `context` | the tokens of its last request | `null` when unknown, and after a compaction until its next reply |
| `model` | the id of the model its newest reply came from or, where that is newer, of the one it was last changed to | `null` when its log says neither |
| `model_ok` | `false`: its model is not in the [setting](settings.md#every-setting) `models_ok` | absent where the model is in it or unknown, or the setting names none |
| `folder_lead` | for leads, `sessionId` and `name` of the lead of its folder: the running session registered as `lead of ...` there that is not `handed off`, of several the one registered last | absent unless it is registered with a purpose other than `lead of ...` and its folder has such a lead |
| `goal` | for leads, its [goal](lead-tools.md#a-goal): [its fields](#inside-goal-wait-and-handoff) | `null` without one |
| `harness_goal` | `true` or `false`: whether a /goal of [the harness's own](lead-tools.md#a-goal) is active in it, by its log | |
| `parked_why` | what its park came from: `handed off` or `far wait` | `null` for any other park, and when it is not parked |
| `wait` | for leads, what it [waits](lead-tools.md#a-goal) for: [its fields](#inside-goal-wait-and-handoff) | `null` without one |
| `handoff` | for leads, when it was told each signal and began its handoff: [its fields](#inside-goal-wait-and-handoff) | `null` for none of them since its last compaction |
| `woken_off` | how often it was [woken while off or parked](how-it-works.md#why-a-rebuild-was-cold) in the last 24 hours (`count`), and what that cost (`usd`) | `null` for a T3 thread |
| `handing_off` | for leads: `handing off`; `handed off`, until you type into it or it is registered again; or `compacting` | absent on every other session |

### The words of `state`

The first of these that holds:

1. `off`: it is off, or a T3 Code worker you have not switched on.
2. `needs_owner`: its goal is paused for you.
3. `parked`: it is parked.
4. `working`: it is at work.
5. `needs_owner`: its last answer to a goal ping asks for you.
6. `stuck`: as the field `stuck` has it.
7. `waiting`: its last answer to a goal ping was that it waits, or it holds a wait. With the `reason` `far wait` the word is `parked`.
8. `idle`: none of these.

### Inside `goal`, `wait` and `handoff`

These are there for leads only.

| In | Field | What it is | `null` or absent |
|---|---|---|---|
| `goal` | `file` | the goal's file, with its full path | |
| `goal` | `every` | the minutes of quiet before each goal ping | `null` while your pace is off |
| `goal` | `since` | when the goal was set | |
| `goal` | `last_ping_at` | when the last goal ping went | `null` before the first |
| `goal` | `last_reply` | its last answer that asked or waited: `kind` (`needs_owner` or `waiting`), `text` and `at` | `null` without one |
| `goal` | `paused` | the pause for you: `text`, what it asks, and `at` | absent when the goal is not paused |
| `goal` | `proofs` | the proofs it has marked: `marked` and `total`, both counts, and `open`, the numbers still open | absent when the goal was set without proofs, or its file does not read as a goal |
| `wait` | `until` | the time it waits for | `null` without one |
| `wait` | `file` | the file it waits for | `null` without one |
| `wait` | `thread` | the T3 thread it waits for | `null` without one |
| `wait` | `remote` | `true`: that thread is on the second machine | absent when it is not |
| `wait` | `for` | what will have happened by then, in its own words | absent when it gave none |
| `handoff` | `told_at` | when the first [handoff signal](lead-tools.md#handoff-signals) was said, at `context_plan` | `null` when not since its last compaction |
| `handoff` | `reminded_at` | the same for the second, at `context_remind` | `null` when not since its last compaction |
| `handoff` | `top_at` | the same for the last, at `context_top` | `null` when not since its last compaction |
| `handoff` | `began_at` | when its handoff began | `null` when not since its last compaction |
