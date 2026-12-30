# How it works

This page is for seeing when a session gets a ping, how long it is kept warm, what that costs and how the savings are counted, and for looking up what is measured and why a rebuild was cold.

## When a session gets a ping

With the 1-hour cache, a session on an Anthropic model can sit for about an hour and still read its prompt from the cache. After that, the next turn writes the whole prompt again, at twice the input price. Reading it costs a tenth of the input price or less. So one rebuild costs as much as many pings.

Your system's own scheduler starts a check every 15 minutes. The check looks at your running sessions, sends a short message to each idle one that has been quiet for long enough, and ends. The rule is fixed and uses no model.

| Where | Quiet for | Who sends the ping |
|---|---|---|
| Windows | 55 minutes | a second check, every minute (`check --short`; its task is named `CacheWarmer5m`) |
| macOS and Linux, and Windows while the minute check does not run | 38 minutes | the 15-minute check |

- **The time runs from the last request that was answered.** A request that failed does not make the cache younger, nor does anything else written to the session's log since.
- **A ping that no answered request followed is sent again.** Its request failed, or it never arrived. The next check sends it anew: the minute check until minute 58, the 15-minute check while the cache still lives.
- **On Windows no other check stands behind the minute check.** If it stops, or cannot list or send for those three minutes, a session due then can go cold. Its next turn then pays one rewrite.
- **Each ping is a real turn.** You see it in the session's transcript, the model answers it, and you pay for it.

## How long a session is kept warm

Only while the pings cost less than the one rebuild they save. CacheWarmer takes two prices from the session's own log: what a token cost to read from the cache (r) and to write to it (w). With C tokens of context, a ping costs about C × r, and a rebuild about C × (w − r) more than a read. So warming pays while

    (minutes idle / minutes between pings) × C × r  <  C × (w − r)

C is on both sides. So the time depends on the two prices and on how often the pings go, not on the size of the session.

**An example: 300,000 tokens on Opus 5.6.** These are the prices of 26 Dec 2026, from the logs of real sessions: what the replies were billed, divided by their tokens. A million tokens cost $0.20 to read from the cache and $8 to write to the 1-hour cache. Plain input is $4 and the answer $20.

| Step | Sum | Result |
|---|---|---|
| One ping reads the session | 300,000 × $0.20 a million | $0.06 |
| One rebuild writes it again | 300,000 × $8 a million | $2.40 |
| A rebuild costs more than a read by | $2.40 − $0.06 | $2.34 |
| Pings that cost as much | $2.34 / $0.06 | 39 |
| 39 pings, 55 minutes apart | 39 × 55 minutes | 35 h 45 min |
| The cap comes first | `limit_hours` | 24 hours |
| Pings in 24 hours, 55 minutes apart | 26 × $0.06 | $1.56 |
| The same, 45 minutes apart | 31 × $0.06 | $1.86 |

A session whose log shows no such prices is kept warm for 20 hours, or for `limit_hours` where that is less. A [known wake](#a-known-wake) can go past the 24 hours while its pings still pay.

A real ping costs a little more than the read, as it also writes its own few words to the cache and is answered. CacheWarmer counts that too:

- **What a ping costs** is what the newest one in the log was billed, in whatever words `ping_text` has. It passes over a ping that carried a handoff signal, one whose answer called a tool, one that wrote as much to the cache as it read, or more, and one answered on another model than the newest cache write. Until there is one that fits, a ping counts as a read.
- **The minutes between pings** are those between this session's last two. Until it has two, they are 55, or 45 where the 15-minute check pings it.
- **Idle** is counted from the session's own last activity, not from a ping.
- **The 20 hours** also hold for a session that [registered](lead-tools.md#register-a-session) as on the 1-hour cache when its newest write was on the 5-minute one.

Past its time the session gets no more pings, and its row says `over limit`.

### A known wake

Where CacheWarmer knows when a session is woken next, it pings it until then, also past `limit_hours`, as long as the pings until then cost less than the rebuild. Without prices they may go on for the 20 hours.

The known wake is the earliest time still ahead of the session's scheduled jobs in prime-agent and of its own [wait](lead-tools.md#a-goal) (`--until`, with or without a file or a thread). One later than the pings pay for does not count:

- With a job that far ahead, the session is warmed as if it had none.
- A wait that is a time alone and that far ahead stops the pings at once: the row says `parked till` and the time. With a nearer job before it, the session is kept warm until that job has run.

A session that is off, parked or paused gets no ping, whatever is ahead.

**Where the jobs come from.** The 15-minute check runs `prime-agent schedule list --json` once and gives it 10 seconds. It takes the active jobs, but not those of a quota pause (`source` `quota_resume`). For the minute check, the list and the window it keeps them in `.cachewarmer/jobs.json`: when it read them (`read_at`) and the times by session (`jobs`), nothing else of a job. A reading counts for one hour. While no session has a job there is no such file.

When a reading fails, the file has the mark `failed` and no jobs, and the sessions are warmed as without jobs. The log says so once, until a reading has worked again. While Prime is not open, the file stays as it was.

## Sessions on the 5-minute cache

A session on the 5-minute cache is listed as such and never pinged, for a [goal](lead-tools.md#a-goal) neither: keeping it warm would take a ping every few minutes. [Switch on the 1-hour cache](install.md#switch-on-the-1-hour-cache) to have your sessions kept warm. A session keeps the cache it was started on until it is started again.

CacheWarmer sees the cache by what the newest cache write in the session's log cost: 1.25 times the input price is the 5-minute cache, 2 times the 1-hour one.

- **In the window** the row says `5 min` and, in the place of the next ping, `none`.
- **In `list --json`** the row has `cache` `5m`, `reason` `5-minute cache` and `next_ping` `null`. `warm` still says how its switch stands. `never_pinged` is `true`, also while another reason, as `busy`, comes first.
- **In the log** the 15-minute check counts it: `skipped 5-minute cache 1`. So does a line of the minute check, where that runs.

## What it saved

What warming saved is the rebuilds you did not have to pay for, less what the pings cost. Above zero, keeping your sessions warm paid off. Below zero, the pings cost more than they saved. The window shows it for [yesterday](window.md#what-warming-saved-yesterday) at its foot, and [for each folder](window.md#the-costs-view) under `Costs`.

It is one calculation, made at the first reply to each [real message](#what-counts-as-a-real-message) of a session that got keep-warm pings since its last real use:

    saved = the tokens that reply read from the cache × (the price of a 1-hour cache write − the price of a cache read) − what those pings were billed

The last real use is the session's last reply in a turn that a real message opened.

- **The first part counts only after an hour:** where the message came 60 minutes or more after that last real use. Within the hour the cache was there without the pings. The first part is also 0 where the measurement has no earlier real use of the session.
- **The pings are taken off in every case.** So the number goes below 0 by itself once they cost more than the cold start: `warming saved -$3.60`.
- **The prices are those the replies were billed at.** Where the reply wrote nothing to the 1-hour cache, the last known price of such a write of that session and model holds. With none known the first part is 0.

All dollars are what prime-agent writes into the session log for each reply, at API prices. On a subscription, read the dollars as a measure of your limits, not as money spent.

### What counts as a real message

Whatever gives the session work:

- a message you typed, or one from another agent;
- a wake, a scheduled job or a heartbeat;
- a background command that ended;
- a goal ping. It and a wake count also where a size signal goes before them.

Not real are a keep-warm ping, a size signal, the words after a compaction and the line for a stuck goal. A turn that one of these opened is passed over, but its replies renew the cache.

A real message that comes into such a turn makes it real from there on. One that nobody wrote (a heartbeat, a command that ended, the session's own `/goal`) does so only before the turn's first reply.

### On which day it counts

- **A return** counts whole on the day the message was answered, however many days the pings span, also where the message came before midnight.
- **Pings that were not used** count as minus their cost on the day their cache lapsed: 60 minutes after the session's last reply, or 5 on the 5-minute cache, with no real message before that. A cold return later adds nothing for them.
- **A message that came in time but was answered on a later day than the lapse** changes nothing: the pings count as not used.
- **Pings whose cache still lives** are not counted yet.
- **A request that failed and used no cache** is no reply. It renews nothing, and only what a ping's was billed counts.
- **A goal ping** is work, not warming: its cost is not taken off.

Each session's number of a day is rounded once, to whole cents, and every sum is a sum of those cents. So it is the same number everywhere: `saved` on each lead of the [day's file](#the-days-files) and on its `total`, the column `$ saved` of `daily`, and the line in the log. A lead that did nothing on a day but had pings settled on it has a row in that day's file.

A day with a reply line of an older version (the day of the update) has no `saved`, and a file written before is never given one. The column is then blank.

### The log's line for each day

The first 15-minute check of a day writes one line for the day before. After some days with the computer off, it writes one for each day since it last did, oldest first, back to 7 days ago. Each machine does so for its own sessions:

    daily 2026-12-23: pings 231, their cache cost $9.72; goal pings 12; warming saved $71.94

- **The cost** is the measured one of that day's keep-warm pings. A ping that found the cache gone, and wrote it again, is in it.
- **Goal pings** are counted apart, and their cost is not in it. A day without one does not name them.
- **A day without `saved`** has a line that ends before `warming saved`.
- **A day with pings that the measurement has no file for** says `their cache cost not measured`, and nothing of what warming saved.
- **A day with no ping, no goal ping and nothing saved or lost** has no line.

To count the pings, `daily.json` keeps those of today and of the 7 whole days before it.

### What other programs can read

`list --json` has yesterday's total as `saved`, beside `sessions`:

| Field | What it is |
|---|---|
| `date` | yesterday's date |
| `machine` | the [setting](settings.md#every-setting) `name`, else the computer's name |
| `usd` | the dollars saved. For a day with no line in its [steps file](#the-days-files), which has no `.json` either, it is 0, or minus the pings whose cache lapsed that day |

All of `saved` is `null` in these cases:

- The day's file has no number, as on the day of an update.
- There is no file, and no check has measured today yet.
- There is no file yet, and the day's steps wait for it.
- There is no file, and the measurement began that day or later, or has not begun.

`costs --json` has what was spent and saved on each of the last 7 days, by folder:

| In | Field | What it is | `null` |
|---|---|---|---|
| the answer | `machine` | the setting `name`, else the computer's name | |
| the answer | `at` | now | |
| the answer | `days` | the seven days, oldest first, today last | |
| a day | `date` | its date | |
| a day | `rows` | a row for each folder, the one that spent most first. For a day with no line in its [steps file](#the-days-files) it is `[]`, or the rows of the pings whose cache lapsed that day | when [the day has no number](#days-without-a-number) |
| a row | `name` | the folder, with all its sessions of that day together. Folders are told apart by their last part, capitals or not | for the sessions without a folder: one row, the last |
| a row | `spent` | the dollars all its sessions were billed that day: pings, compactions and the harness's own calls too | |
| a row | `saved` | the dollars warming them saved | |
| a row | `models` | what each model came to in `spent`, the dearest first and one that is not known last. `[]` where the row has only pings whose cache lapsed that day | |
| a model | `model` | its id | for the lines without one, and where the day's steps do not add up to `spent`: then this is the only entry |
| a model | `read` | the tokens it read from the cache | where the day's steps do not add up to `spent` |
| a model | `written` | the tokens it wrote to it | where the day's steps do not add up to `spent` |
| a model | `spent` | the dollars it was billed | |

Once a session is [registered](lead-tools.md#register-a-session), only the folders of registered sessions have a row of their own, and all other sessions are in the row with `name` `null`. A registration saved before the setting `lead_tools` was switched off still counts.

The rows add up to the total of `daily`. The command reads the measurement's own files and `state.json`, no session's log, and writes nothing.

#### Days without a number

In `costs --json` the `rows` of these days are `null`:

- the first day measured and those before it: on a new install all seven;
- a day with a reply line of an older version;
- a day that is over and has no number in its file;
- a day that is over and has no file yet: its steps wait for one, or no check has measured on a later day.

## What it measures

This is for other programs, and for looking up what a number means. The 15-minute check reads what each lead has done since it last looked, and keeps it in files in `.cachewarmer`. A lead here is any running Prime session that is no T3 Code worker, registered or not. The minute check measures nothing.

| File | What is in it |
|---|---|
| `state/current.json` | each lead as it is now, with its day so far: [its fields](#statecurrentjson) |
| `daily/<date>.json` and `daily/<date>.steps.jsonl` | a day that is over, and each step of a day: [the day's files](#the-days-files) |

### The kinds of step

A **step** is one reply in a session's log with its usage. Every `steps` counts these. Each is of one kind, the first that fits:

| Kind | The step |
|---|---|
| `rebuild` | wrote over half of a prompt of more than 50,000 tokens to the cache: the cache was gone |
| `ping` | answered a keep-warm ping |
| `wait` | answered a goal ping or a wake with `waiting:` or `needs <owner>:` and no tool call |
| `work` | anything else |

A compaction or refine request is no step and no part of the context. But its tokens and dollars count, as `work`.

### `state/current.json`

Each 15-minute check writes it anew.

| In | Field | What it is | `null` |
|---|---|---|---|
| the file | `machine` | the [setting](settings.md#every-setting) `name`, else the computer's name | |
| the file | `at` | when the check ran | |
| the file | `leads` | a row for each lead, with the fields below | |
| a lead | `id` | its full id | |
| a lead | `name` | its name; without one, the first 8 characters of its id | |
| a lead | `project` | the name of its folder, without the path; empty where it has none | |
| a lead | `purpose` | what it [registered](lead-tools.md#register-a-session) for; not registered, with the tools for leads on, what its name says | when neither says it |
| a lead | `cache` | `5m` or `1h` | when unknown |
| a lead | `state` | [one word](window.md#the-words-of-state) for what it does | |
| a lead | `busy_min` | how many minutes ago its present turn was opened | when it is idle, or only a background command or sub-agents run |
| a lead | `idle_min` | the minutes since the last request of a turn that was not our keep-warm ping | |
| a lead | `context_tokens` | the tokens of its last request | when unknown, and after a compaction until its next reply |
| a lead | `start_tokens` | the size it is measured against: what its first request after its last compaction held. Without a compaction, what it held at the end of its start: [`start.context_after`](lead-tools.md#what-handoffs-and-compactions-cost) | while there is no such request, or the start is not over |
| a lead | `clients` | how many terminals are attached to it, as Prime counts them. It can be 0 with the tab open after the session's worker was started again | when unknown |
| a lead | `goal` | its [goal](lead-tools.md#a-goal) | without one |
| a lead | `wait` | what it [waits](lead-tools.md#a-goal) for | without one |
| a lead | `handoff` | when it was told each signal and began its handoff | for none of them since its last compaction |
| a lead | `today` | its steps since midnight, their tokens and their cost: [its fields](#today-context-and-stretches) | |
| a lead | `stretches` | when it worked since midnight: [a list](#today-context-and-stretches) | |

Inside `goal`, `wait` and `handoff` are [the fields that `list --json` has there](window.md#inside-goal-wait-and-handoff), with these differences:

- **`last_reply`** in `goal` has only `kind` and `at`, no word of the reply.
- **`wait`** has only `until`, `file` and `thread`, so no `for` and no `remote`.

Two fields of `goal` are the same as there, and absent where there is nothing to say:

- **`paused`** holds the question the session asked, in its own words. It is there until the first check after the pause ends.
- **`proofs`** has the counts and the numbers still open, not the text of a proof.

### `today`, `context` and `stretches`

The [day's file](#the-days-files) has all three for each lead. `state/current.json` has `today` and `stretches`, and a `context` in each stretch.

| In | Field | What it is |
|---|---|---|
| `today` | `steps` | how many steps, of all four kinds |
| `today` | `work_steps` | those of the kind `work` |
| `today` | `wait_steps` | those of the kind `wait` |
| `today` | `pings` | those of the kind `ping` |
| `today` | `rebuilds` | those of the kind `rebuild` |
| `today` | `tokens` | the tokens, in the four fields below |
| `today` | `usd_equiv` | the dollars, in the five fields below |
| `tokens` | `read` | read from the cache |
| `tokens` | `written_5m` | written to the 5-minute cache |
| `tokens` | `written_1h` | written to the 1-hour cache |
| `tokens` | `out` | answered |
| `usd_equiv` | `total` | what all of it cost |
| `usd_equiv` | `work` | the part of the kind `work`, compaction and refine requests too |
| `usd_equiv` | `wait` | the part of the kind `wait` |
| `usd_equiv` | `rebuild` | the part of the kind `rebuild` |
| `usd_equiv` | `ping` | the part of the kind `ping` |
| `context` | `start` | the prompt of the first step, in tokens |
| `context` | `end` | that of the last step |
| `context` | `max` | the largest |
| `context` | `growth_per_step` | the mean rise from one step to the next; a fall counts as none |
| a stretch | `from` | when its first step was answered |
| a stretch | `to` | when its last step was answered |
| a stretch | `steps` | how many steps are in it |
| a stretch | `context` | the four fields of `context`, over this stretch |

None of them is ever `null`: without a step the numbers are 0 and `stretches` is `[]`.

**Where the log does not tell which cache a step wrote to,** the write counts as the kind of the session's last write before it that is known. With none known it is in `written_1h`, and so is every such write of a compaction or refine request.

**A stretch** is a run of a lead's steps with no gap longer than its cache lives:

- **Its last cache write before the gap says how long:** 5 minutes or 1 hour. Before its first cache write of the day, the kind of that first write counts. Only on a day with no write it is the 1-hour cache. A write for which no kind is known does not count here.
- **A gap runs from the step before it,** also where that is a keep-warm ping, as the ping kept the cache alive.
- **Steps of the kind `ping`** are in no stretch.
- **A `rebuild`** begins a new one.

### The day's files

For what each lead did on one day. The command prints it as a table, or with `--json` as the file of that day:

    python $HOME/.cachewarmer/cachewarmer.py daily [--date YYYY-MM-DD] [--json]

Without `--date` it is today so far. The one line gives CacheWarmer a Python of its own: [what to write in place of `python`](install.md#write-the-other-commands).

Both files are in `.cachewarmer`. They are deleted once their day is more than 90 days ago, and nothing else in the folder `daily` is touched.

#### `daily/<date>.json`

The day in sums. The first 15-minute check of a later day writes it, once, for each day after the first one measured. A day with no line in its steps file, the one below, has none. One with only keep-warm pings has its file: what they cost is in it. Only [a compaction that was not over by then](lead-tools.md#what-handoffs-and-compactions-cost) is completed in it later.

| In | Field | What it is | `null`, or not there |
|---|---|---|---|
| the file | `machine` | the [setting](settings.md#every-setting) `name`, else the computer's name | |
| the file | `date` | the day | |
| the file | `leads` | a row for each lead, with the fields below | |
| the file | `total` | the whole day: the fields of [`today`](#today-context-and-stretches), and those below | |
| the file | `projects` | for each folder, by its name, the fields of [`today`](#today-context-and-stretches) | |
| the file | `allowance` | how much of the week's allowance was used | not there without a reading that day, so never without the [setting](settings.md#every-setting) `usage_command` |
| a lead | `id` | its full id | |
| a lead | `name` | its name; without one, the first 8 characters of its id | |
| a lead | `project` | the name of its folder, without the path; empty where it has none | |
| a lead | `today` | its steps of that day, their tokens and their cost: [its fields](#today-context-and-stretches) | |
| a lead | `context` | how large it was: [its fields](#today-context-and-stretches) | |
| a lead | `stretches` | when it worked: [a list](#today-context-and-stretches) | |
| a lead | `ended` | how it ended that day, with the fields below | `null` when it did not, and while the day is not over |
| a lead | `handoffs` | the handovers to it that day and [what each cost](lead-tools.md#what-handoffs-and-compactions-cost); `[]` without one | |
| a lead | `handoff` | when it was told each signal and began its own handoff: [its fields](window.md#inside-goal-wait-and-handoff) | `null` for none of them since its last compaction |
| a lead | `saved` | the dollars [warming saved](#what-it-saved); `0` where nothing was saved or lost, below 0 where it lost | not there: the number is not known |
| a lead | `compactions` | its compactions and [what each cost](lead-tools.md#what-handoffs-and-compactions-cost), with the tools for leads off too. Each holds the first three messages you typed after it, in your own words | not there without one |
| a lead | `cold` | its rebuilds, with the fields below | not there without one |
| `total` | `saved` | the sum of the leads' `saved` | not there: the number is not known |
| `total` | `handoffs` | the day's handovers: how many, and [their median cost](lead-tools.md#what-handoffs-and-compactions-cost) | not there without one |
| `total` | `compactions` | the day's compactions: how many, and [their median cost](lead-tools.md#what-handoffs-and-compactions-cost) | not there without one |
| `ended` | `how` | `handed over`, `parked`, `switched off` or `stopped`: whichever came first that day | |
| `ended` | `at` | when | |
| `ended` | `last_context` | the tokens of its last step that day | |
| `ended` | `replies` | all its replies, pings too, as far back as its steps are kept | |
| `ended` | `word` | [what CacheWarmer had told it](lead-tools.md#what-handoffs-and-compactions-cost) before: `signal`, `cold answer` or `none` | |
| `ended` | `which` | which signal or answer | `null` where `word` is `none` |
| `ended` | `word_at` | when that reached it | `null` where `word` is `none` |
| a rebuild in `cold` | `at` | when it was answered | |
| a rebuild in `cold` | `why` | [why the cache was gone](#why-a-rebuild-was-cold) | |
| a rebuild in `cold` | `usd` | the dollars it was billed | |
| `allowance` | `claude_week_percent_start` | the day's first reading, in percent | |
| `allowance` | `claude_week_percent_end` | its last | |

- **A missing `saved` never means that nothing was saved.** It is missing on all leads and on `total` together: on [a day with a reply line of an older version](#on-which-day-it-counts), and in a file written before CacheWarmer counted it.
- **`switched off`** is not said of a lead that was switched off because it [registered without a reason](lead-tools.md#register-a-session): it works on.

#### `daily/<date>.steps.jsonl`

One line for each step of the day, and for each compaction or refine request. Each 15-minute check adds what is new.

| In | Field | What it is | `null` |
|---|---|---|---|
| every line | `id` | the full id of the lead | |
| every line | `at` | when it was answered | |
| every line | `kind` | [one of four](#the-kinds-of-step) | |
| every line | `context` | the whole prompt, in tokens | on a compaction or refine line |
| every line | `read` | the tokens read from the cache | |
| every line | `written` | the tokens written to it | |
| every line | `out` | the tokens answered | |
| every line | `usd` | the dollars it was billed | |
| every line | `cache` | `5m` or `1h`: the cache it wrote to | without a write, and where [no kind is known](#today-context-and-stretches) |
| every line | `turn` | when its turn opened | |
| every line | `model` | the model that answered. On a compaction's line, the one Prime is set to compact with | where neither the log nor a setting names one |
| a reply | `read_price` | the dollars billed for one token read from the cache | where it read none, or the log does not say |
| a reply | `write_price` | the dollars billed for one token written to the 1-hour cache | where it wrote none, wrote to the 5-minute one, or the log does not say |
| a reply | `opened` | what opened its turn: `real`, `ping` or `ours` | |
| a reply | `asked_at` | when that message came | |
| some lines | `by_ping` | `true`: it answered a keep-warm ping, whatever its `kind` | |
| some lines | `failed` | `true`: the request broke off and used no cache | |
| some lines | `late` | `true`: it was read after the day's `.json` was written, which does not hold it | |
| some lines | `cold` | on a `rebuild`: [why the cache was gone](#why-a-rebuild-was-cold) | |
| some lines | `woken` | `off` or `parked`: it [woke a lead](#a-wake) that was so | |
| some lines | `unwarmed` | on a lead's newest reply: [why it is not kept warm](#why-a-rebuild-was-cold). Older ones keep what they had | |
| some lines | `held` | on a lead's newest reply: `off` or `parked`, where the last check found it so. Older ones keep what they had | |

- **A compaction or refine line** has the fields of every line, and none that only a reply has. Its `context` is `null`.
- **A field of `some lines`** is there only where it has something to say.
- **A reply's line without one of the four fields of a reply** is of an older version.
- **A compaction's model** is not in the log. It is what Prime's setting `auxiliaryModel` names when the line is read: in `.prime/agent/settings.json` of the session's folder, else in the user's, in `~/.prime/agent` or where `PRIME_AGENT_CODING_AGENT_DIR` says. Where neither names one, it is the model of the session's last reply.
- **A compaction or refine line of an older version** has no `model`.
- **A turn** opens with a message after a reply that called no tool, or after the session's worker was started again. On a line outside a turn, `turn` is its own `at`.
- **`opened`** is `real` for [a message that gives work](#what-counts-as-a-real-message). It is `ping` for a keep-warm ping, also one that carried a signal, and `ours` for words of CacheWarmer's own, such as a size signal.
- **A ping that found the cache gone** has the kind `rebuild` and `by_ping`.
- **A `failed` request** keeps its `kind` and its dollars. It renewed no cache, so what follows is measured from the reply before it.

## Why a rebuild was cold

The reason of a rebuild is the one that held when the cache went, not the one that holds when the session is woken. A row that says `woken 8 times in 24 h` is about [a wake](#a-wake), further down.

The line of the rebuild has the reason as `cold`, and the [day's file](#the-days-files) as `why`:

| `cold` | Why the session was not kept warm |
|---|---|
| `off` | it was switched off |
| `parked` | it was parked |
| `far wake` | its wait is a time alone, too far ahead for its pings to pay |
| `over limit` | its pings no longer paid, or `limit_hours` was reached |
| `5-minute cache` | it was on the [5-minute cache](#sessions-on-the-5-minute-cache), and 5 minutes had passed. That cache is never kept warm, so this is the reason also where all was paused, the session was busy, or something broke the cache in those 5 minutes |
| `paused` | everything was paused |
| `busy` | it was in a turn with no request to its cache for an hour: one long tool call. Only where a check saw it before the cache lapsed, and no other reason was noted |
| `restarted` | its worker was started again, as after a crash |
| `compacted` | its context was [compacted](lead-tools.md#what-handoffs-and-compactions-cost). This is the first reply after it, which writes the new, smaller prompt. The same money is in the compaction's own row, as `after` |
| `other model` | its model was changed: each model has a cache of its own. A model changed back before any request is no change |
| `unknown` | anything else: the cache still lived and nothing in the log says why it was written again, it was the session's first reply, the computer slept, the session was not running, or no check saw why. In the day's file also a rebuild whose line has no `cold`, from an older version |

### Broken, or lapsed by the clock

A cache goes in one of two ways, and the first to come gives the reason.

**Something broke it:** `restarted`, `compacted` or `other model`. The cache is gone at that moment.

- **It counts only while the cache still lived.** A break after the cache had lapsed changes nothing.
- **It stays the reason however late the rebuild comes,** also where the session was switched off in between.
- **Of several breaks** since the reply before, the first counts.
- **It is read from the session's log** when the rebuild is there, and never noted beforehand.

**It lapsed by the clock:** one hour after the session's reply before, or 5 minutes on the 5-minute cache. All the other reasons but `unknown` are of this kind.

- **Each 15-minute check notes the reason that holds then,** as `unwarmed` on the line of the session's newest reply.
- **A reason noted while the cache lived stays** once it has lapsed.
- **Where none was noted by then,** a later check still notes one that had begun before the cache lapsed.

### A wake

A wake is work that comes to a session while it is switched off or parked. An agent, a scheduled job, a heartbeat or you can wake it. The window counts the wakes of the last 24 hours, as in `woken 8 times in 24 h, $14`, and `list --json` has them as [`woken_off`](window.md#of-each-session).

- **What is counted** is the first reply of each turn that came while the session was so, whatever the size of its prompt. A turn that was cut short and goes on after the cache had gone counts too, if it writes the cache again.
- **The dollars are those of that first reply only.** It is the one that pays for a cache that is gone. The work after it is not in the sum.
- **On its line** in the day's steps it has `woken`, with `off` or `parked`.
- **It shows** after the next 15-minute check.

These are no wake:

- a message of CacheWarmer's own, as the one to compact or to read its records again;
- the first message after you switched the session on;
- what you type into a parked session after your first message. That first one is a wake, though it ends the park.

**The reason of its rebuild is a separate thing.** A session that went over its limit and was switched off after that is woken while off, and its `cold` is `over limit`.

**A wake can be missed.** Where it is not sure that the session was off or parked when a reply came, that reply is left out:

- The Off or the park began and ended between two 15-minute checks.
- It was set again between two of them. The replies before that are left out.
- The session was switched on since the last check, and `cachewarmer.log` no longer has the line that says when.

An Off or a park that ended before the next check is still known by `held`: what the session was at the last check, whatever became of its cache.

## What the numbers do not mean

- **Dollars** are [not always money you spent](#what-it-saved).
- **A `rebuild` is not always a cache that ran out.** It is any large write: after the cache's time, after a compaction, or a big first prompt.
- **`work` is no proof of progress.** It is the rest: a turn spent looking whether something is done counts, and so does the answer to a heartbeat of another program.
- **`tokens` is not the whole prompt.** Uncached input tokens are in `context` only.
- **Not every session is in them.** One that started and stopped between two checks is not seen. Sub-agents and T3 Code workers are not counted.
- **A count in `state/current.json` is not live.** It is as of the last 15-minute check.

## What it never does

[Security](../SECURITY.md) says which sessions never get a ping, what is sent into a session, and whom CacheWarmer talks to. No scheduled check ever sends what was said in a session to a model outside that session's own turns.

What it did, you can read in its log, `.cachewarmer/cachewarmer.log`:

| Line | When |
|---|---|
| `pinged 1 (api); skipped busy 1, off 2` | at each 15-minute check that got through: the names of the sessions pinged, and how many were skipped for each reason |
| `pinged 0; failed 1 (api: exit 1); skipped none` | the same line where a ping could not be sent: the session and why |
| either of these two | at a minute check, only when it sent something or could not send what was due |
| `check failed: RuntimeError: prime-agent sessions failed (exit 2)` | when a check itself failed, as here where the sessions could not be listed and nothing was sent. The 15-minute check says so each time, the minute check at most once an hour |
| `Prime is not open: nothing to keep warm` | once, at the first check that finds Prime closed, or during which it closes. The checks after it get through too and add no line until Prime is open |
| `change: set off api by the user` | at each change: [who changed what](window.md#who-changed-what) |
| `daily 2026-12-23: pings 231, ...` | once a day: [what the pings saved](#what-it-saved) |

A single step of a check that failed has a line of its own, as `measurement failed: ...`. With the [tools for leads](lead-tools.md) on, so have the wakes, the size signals, a goal that is stuck and a handover's end.

Where the minute check runs, the line of the 15-minute check also counts the sessions it leaves to that one: `skipped far wait 1, recent 1`. `skipped recovering 2` counts leads that prime-agent lists as `lifecycle: recovering`, so has not got running yet. Nothing is sent to one, and its wait stays until it runs.
