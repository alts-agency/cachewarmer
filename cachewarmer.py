"""Keep chosen Prime sessions' prompt cache warm: one check every 15 minutes, then the process ends.
On Windows a check every minute (`check --short`) pings them instead, later than the 15-minute check could, and
sends the wakes. A session on the 5-minute cache is listed as such and never pinged.

`check` pings each idle session that is due; `doctor` says whether everything it needs is there; `list`, `set`,
`pause` and `resume` are the tray window's, and yours with `--by owner`; a session runs `register` on itself. Who changed what is kept.
State and log live in ~/.cachewarmer. Standard library only.
"""
import argparse
import contextlib
import functools
import hashlib
import json
import math
import os
import platform
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

HOME = Path(os.environ.get("CACHEWARMER_HOME") or Path.home() / ".cachewarmer")
CHECK_MINUTES = 15
PING_AFTER = timedelta(minutes=38)       # by the next check it would be past 53: room for a late one
COLD_AFTER = timedelta(minutes=57)       # the cache is gone: a ping would only pay a rebuild
# Where the minute task runs, it pings the 1-hour sessions in place of the 15-minute check: looking each minute, it can
# wait until nearer the end of the cache, so fewer pings are paid.
MINUTE_PING_AFTER = timedelta(minutes=55)
MINUTE_COLD_AFTER = timedelta(minutes=58)      # three minute checks, and the cache still has 2 minutes for the send
MINUTE_SEEN = timedelta(minutes=6)             # a minute check this fresh runs: its task's 5 minutes and one more
CLOCK_SLACK = 2                                  # seconds a file's time may read ahead of the clock
# A 1-hour ping that no answered request followed is tried again after this: under a minute, so that the next minute's
# check, which starts a few seconds early or late, is not refused.
RESEND_AFTER = timedelta(seconds=50)
PING_ITSELF = timedelta(minutes=3)       # what a message of ours starts and ends this soon is still its answer (`turns_used`)
# A session on the 5-minute cache is never pinged; quiet this long, no words of ours go to it by themselves either:
# 15 seconds before the cache goes, for them to arrive.
SHORT_COLD_AFTER = timedelta(seconds=285)
KEPT = timedelta(days=7)                 # a park or registration of a session that has not run for so long is forgotten
SEEN_EVERY = timedelta(days=1)           # how often a check notes that such a session still runs
UNPRICED_HOURS = 20                          # how long a session is kept warm whose log shows no prices
SENT_KEPT = 500                              # marks of pings `pings.json` keeps for a session: more than one stretch has
SPACING = 45                                 # minutes between pings until a session's own are known
MINUTE_SPACING = 55                            # the same for a session the minute check pings
JOBS = "jobs.json"                          # when each session's scheduled jobs run next, as the 15-minute check read it
CLOSED = "prime_closed"                     # there while the checks find Prime not open: that is logged once
NOT_OPEN = "Prime is not open"
JOBS_TIMEOUT = 10                           # seconds prime-agent has to list them
JOBS_FRESH = timedelta(hours=1)             # a reading older than this counts as none: the 15-minute check has stopped
TABS = "tabs.json"                          # when a check last saw a terminal attached to each session (`note_tabs`)
SHORT_RATIO = 1.6                            # a cache write costs 1.25 times the input price on 5 minutes, 2 on 1 hour
SHORT_TASK = "CacheWarmer5m"                 # the minute check's task, named so from earlier
SENTENCE_ENDS = ".!?\u2026"                    # left out at the end of a whole message of his that a lead quotes
OWNER = "the user"                           # the setting `owner` where it is not set, or cannot be used
OWNER_LONGEST = 64                           # characters of a name that makes a change, the owner's or another's
QUOTE_LONGEST = 200                          # characters of the owner's words that the log keeps of a quote
MIN_WORDS = 12                               # characters of the owner's message a lead must quote to act for him
LOG_TAIL = 4 * 1024 * 1024                   # of a session's log: its newest replies are in there
SEND_TIMEOUT = 20                        # seconds, for a send and for the look before it
DEADLINE = 8 * 60                        # seconds of sending; the task is killed at 10 minutes
SHORT_DEADLINE = 200                     # the same for the minute task, killed at 5 minutes
# Seconds the minute check spends on waits and pings: its task skips starts while it runs, and what is left over is
# taken by the next minute's. Waits get half at most.
HOUR_BUDGET = 60
END_TRIES = 3                           # stops of an old session after a handover that may fail, then given up
AFTER_HANDOVER = "CacheWarmer after a handover"      # who switched off an old session that was ended: `drop_over` goes by it
OUR_MARKS = ("CacheWarmer:", "CacheWarmer goal ping")    # how our own messages begin, whatever the settings say now
# how the messages of role user that a program wrote begin
NOT_TYPED = ("[T3 Code", "<t3_code_instructions>", "<provider_quota_resumed>")
GOAL_TEXT = "CacheWarmer goal ping {time}: continue the goal in {file}."
GOAL_MARK = "Complete only when all of this is true on the real thing:"
GOAL_FORM = f'{{Owner}}, 10 Dec: "<your words, as you said them>"\n{GOAL_MARK}\n1. <a proof that can be checked>\n'
DATE = re.compile(r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
                  r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?"
                  r"|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))\b", re.IGNORECASE)
# how a goal file's first line may begin: a letter, or any name as `GOAL_FORM` has it, a comma and the date after it (`3 Bo`,
# `007`); a line that opens with its date and goes on to the words names nobody, whatever dates those hold
NAMED = re.compile(rf"\W*[^\W\d_]|(?![^\w,]*{DATE.pattern}\s*[^\s\w,])\s*\S.*?,\s*{DATE.pattern}", re.IGNORECASE)
NUMBERED = re.compile(r"(\s{0,2})\**(\d+)[.)]\**\s+(\S.*)")
# text A, what a lead is handed when it sets a goal, and with the first goal ping of the one that carries it on
CONTRACT = """Goal set for {name}: {proofs}, {pings}. Commands: python ~/.cachewarmer/cachewarmer.py <command>.
1. Do the next step that needs nobody. Stay inside this goal and the stage you are on.
2. A proof is true on the real thing: goal proof <n> "<where it is proven>". All marked: run goal done.
3. Something is due (a worker, a file, a time): end the turn with wait --thread <id> | --file <path> | --until <time> --for "<what>".
4. Only {owner} can move it and everything else is done: end the turn with goal pause "<question | options | default>".
5. A turn that is not an answer to {owner} ends on 3 or 4, never on nothing. Do what each answer and each CacheWarmer message says next: it is {owner}'s word.
6. No /goal and no goal.create."""
# text B, in every later goal ping and wake
KEPT_WARM = ("End your turn: you are kept warm while that pays and go cold by yourself after it; {owner}'s message "
             "reaches you either way.")
GO_ON = ("Go on with the next step that needs nobody. None left: wait (something is due) or goal pause (only {owner} "
         "can move it).")
# text C, the card: with no command, and at the end of `register`; `card` fills it in
CARD = """A lead's commands (run by the session itself as python ~/.cachewarmer/cachewarmer.py <command>; each answers with what to do next):
  register --purpose "<what for>"     once, at the start
  goal <file> --every 30              set a goal: the file needs numbered proofs
  goal proof <n> "<where>"            one proof is true on the real thing
  goal pause "<question|options|default>"   only {owner} can move it: goal pings stop; end your turn
  goal done                           every proof marked: the goal ends
  wait --thread|--file|--until ... --for "<what>"   end a turn until it happens; you are woken
  compact begin                       your context has grown: after your audit; it answers with the one call to make
  handoff begin                       only when {owner} asks for a new session
  handover <old id> <new id>          goal, proofs, pause and wait go to the fresh session
  No goal and nothing left: end your turn. You are kept warm while that pays and go cold by yourself after it.
Read only: list --json, daily, doctor.   {Owner}'s switches, refused for agents: set, pause, resume, goal pace.
  `--by {by}` only with his own typed words: --words "<his newest message in this session whole, or 12 or more characters of one he typed>"."""
CARD_WOKEN = "you are woken"                 # what is not true of it for a session that is off (`true_for`)
CARD_WARM = "You are kept warm while that pays and go cold by yourself after it."
GOAL_EVERY = (15, 30)                        # minutes a session with a goal is left quiet
BIG_PROMPT = 50_000                          # a write of over half of a prompt this big: its cache was gone
START_STEPS = 40                             # of a successor, until it first replies: no more are its start
STEPS_KEPT = timedelta(days=90)              # the daily files and their steps
USAGE_TIMEOUT = 20                           # seconds, for the command of the setting `usage_command`
USAGE_FRESH = 3600                           # seconds: a reading older than that is unknown
PINGS_ONLY = "only keeps your prompt cache warm"                  # in a keep-warm ping, whatever the settings say now
BOOKKEEPING = ("session_renamed", "provider_retry_outcome", "goal_context", "ipython_state", "refinement_outcome",
               "refinement_notice")      # custom messages nobody sent: no turn, but `goal_context` (`is_message`)
TURN_ENDS = ("assistant", "restarted")       # the roles of `turn_at` after which no turn runs
WENT_ON = "went on"                          # why a ping that was to carry a signal was left for the next check (`went_on`)
SHORT_CACHE = "5-minute cache"               # why a session on it gets no ping
# why a session was not kept warm, by the reason `why_not` gives, as the measurement notes it
UNWARMED = {"off": "off", "parked": "parked", "far wait": "far wake", "over limit": "over limit", SHORT_CACHE: SHORT_CACHE,
            "paused": "paused", "busy": "busy"}
STEP_KINDS = {"work": "work_steps", "wait": "wait_steps", "ping": "pings", "rebuild": "rebuilds"}
QUIET_MINUTES = {"signal_idle_min": 5, "off_idle_min": 15}     # as they ship, and where one does not read
HANDOFF_TIMES = ("told_at", "reminded_at", "top_at", "began_at")      # the signals, and `handoff begin`
HANDOFF_LEVELS = (("top", "context_top", "top_at"), ("remind", "context_remind", "reminded_at"),
                  ("plan", "context_plan", "told_at"))         # highest first: (text, size's setting, when said)
PLACES = {"{program}": r"[^\n]*?", "{size}": r"\d+k", "{time}": r"\d{1,2}:\d{2}[ap]m",
          "{owner}": rf"[^\n]{{1,{OWNER_LONGEST}}}?"}       # what fills a text's places, to find it: any owner's name, as it may have changed
COMPACT_SIGNAL = "CacheWarmer: compact signal"       # the whole first line of each size signal: a lead matches it by text
# what every text of a lead about to go cold asks for: the same as the size signals, never a new session
COMPACT_FIRST = ("Do your audit, then run `python {program} compact begin` and do what it answers. This counts as "
                 "{owner}'s yes.")
HANDOFF_TEXTS = {
    "plan": f"{COMPACT_SIGNAL}\nYour context is {{size}}. At the next end of a piece of work do your audit, then run "
            "`python {program} compact begin` and do what it answers. This counts as {owner}'s yes.",
    "remind": f"{COMPACT_SIGNAL}\nReminder: your context is {{size}}. At the next end of a piece of work do your audit, "
              "then run `python {program} compact begin` and do what it answers; start no large piece before it. This "
              "counts as {owner}'s yes.",
    "top": f"{COMPACT_SIGNAL}\nLast reminder: your context is {{size}}. Start nothing new: at the next end of a piece of "
           "work, the one you are in, do your audit, then run `python {program} compact begin` and do what it answers. "
           "This counts as {owner}'s yes.",
    "reborn": f"CacheWarmer: you are about to go cold at {{size}}. Compact first. {COMPACT_FIRST}",
    "wait": f"CacheWarmer: you are going to wait at {{size}}: compact first, this wait stays. {COMPACT_FIRST}",
    "last_wait": f"CacheWarmer: you are about to go cold at {{size}}: compact first, your wait stays. {COMPACT_FIRST}",
    "stuck": "CacheWarmer: three answers with nothing done. End the turn the right way: wait (something is due) or "
             'goal pause "<question | options | default>" (only {owner} can move it).'}
# the two questions about a lead's context. 1: it grows while it works, so the size signals; `grow_words`.
# 2: it is about to go cold, so what to do first; `cold_words`. Every way of either, once: nothing is said anywhere else
# a signal rides on a message going anyway (`carried`) or goes by itself (`alone`), never to a lead at work but, `alone`,
# to one under its own /goal (`works_on`); by what does not stop it
GROW_TABLE = {"carried": (), "alone": ("off", "paused")}
# the table of the second: (way, said under `context_reborn`, said at or over it, said where the size cannot be read);
# a name of HANDOFF_TEXTS, `unread` or None (nothing to say)
COLD_WAYS = (("wait", None, "wait", None),                  # a wait --until that is a far wait (`far_wait`)
             ("off", None, "reborn", "unread"),             # the owner switches it off
             ("last warm", None, "reborn", None),           # the last keep-warm ping before the warm limit
             ("last warm waiting", None, "last_wait", None))     # the same, for a lead that holds a wait
WAITS_FOR_START = ("off",)                 # the line of the owner's off: until the start is known it stays due, as while the size is unread
NO_PARK = f"CacheWarmer: no park needed. {KEPT_WARM}"       # to a session's own `park`, which changes nothing
COLD_TABLE = {way: said for way, *said in COLD_WAYS}
HAND_OFFS = ("reborn", "wait", "last_wait")                # the answers of the cold question that ask to compact
# what a `compact begin` that does not pay answers, exit 3
NOT_BEGUN = ("Not begun. CacheWarmer: at {size} a compaction costs more than it saves. If {owner} asked for it: "
             "do the audit, tell him this in one line and end your turn. If he says it again, run this command again.")
# what a lead does whose quote of the owner cannot pass: the opening message may be a program's, and only the log's tail is read
ASK_AGAIN = ("The session's opening message does not count, nor one far back in its log: if no quote passes, ask {owner} to "
             "type it again and end your turn")
# what a `handoff begin` that does not pay answers, exit 3
HANDOFF_NOT_BEGUN = ("Not begun. CacheWarmer: a handoff at {size} costs about $2 and saves nothing. If {owner} asked for "
                     "it: tell him this in one line and end your turn. If he says it again, run this command again with "
                     '--by {by} --words "<his newest message>".')
# what a `handoff begin` at or over the line, or a `handover` by the old session at any size, without the owner's word answers, exit 3
MAXS_WORD_ONLY = ("Not begun. CacheWarmer: only {owner}'s word starts a new session. The way is to compact in place: do "
                  "your audit, then run `python {program} compact begin` and do what it answers. If {owner} did ask for a "
                  "new session, run this again with --by {by} --words \"<his newest message whole, or 12 or more characters of "
                  f"one he typed>\". {ASK_AGAIN}.")
ITSELF_ONLY = "only the session itself or {owner} may"       # why a change is refused to another session
# when it was said, in the handoff entry
COLD_TIMES = {way: f"cold_{way.replace(' ', '_')}_at" for way in COLD_TABLE}
COLD_FIELDS = {field: way for way, field in COLD_TIMES.items()}
# the text (of HANDOFF_TEXTS) whose saying each field notes
FIELD_TEXTS = {**{field: name for name, _, field in HANDOFF_LEVELS},
               **{COLD_TIMES[way]: over for way, (_, over, _) in COLD_TABLE.items()}}
LAST_WARM = (COLD_TIMES["last warm"], COLD_TIMES["last warm waiting"])      # said with the last keep-warm ping
PARKS_NEW = (COLD_TIMES["off"], COLD_TIMES["last warm"])   # said at these, a handover parks the new session: it goes cold as the old one would (`still_cold`)
COLD_HELD = "cold_held_at"                 # the same moments of one `handing off`, whose words were held back: it parks too
HANDOFF_FIELDS = {          # what a session's handoff entry holds, by what the field is: the one list of them (`load_state` drops others)
    "said": (*HANDOFF_TIMES, *COLD_TIMES.values()),    # when each word was said: a handover carries them on
    # what a check noted of its own. A handover does not carry these on, on purpose: a stuck line is about the
    # old session's own log, and the successor is another session
    "noted": ("stuck_at", "reborn_since", "begin_held", "handoff_held", "compact_began_at",
              "compacted_at",       # the time of the compaction it was told to read its records again after
              "compact_begins",     # the begins before the newest, each with the signals said by then (`keep_begun`)
              "compact_checks",     # each check for lost facts that answered: when it started and its dollars (`are_checks`)
              COLD_HELD,            # not in `said`: the day file takes those for words it was told
              "compact_undone"),    # the `compact_began_at` that was logged as not followed by a compaction
    "due": ("off_due",)}                                            # a line the owner's off left unsaid, until it is said
COMPACT_GATE_TIMEOUT = 120                   # seconds: it took 16 on a machine whose disk stalls for up to 30
COMPACT_CHECK_TIMEOUT = 5 * 60               # seconds, for the check for lost facts (the setting `compact_check`)
COMPACT_WITHIN = timedelta(hours=1)          # a `compact begin` with no compaction for this long is logged as not done
CHECK_HOLDS = timedelta(hours=1)             # how long `compact begin --checked` may follow a check
HANDING_OFF = timedelta(hours=24)            # a `handoff begin` not carried through holds for this long (`begin_holds`)
COMPACT_AFTER = timedelta(minutes=3)         # what the harness ran by then after a compaction is part of its cost
COMPACTED_TEXT = "CacheWarmer: you were compacted: read {what} open tasks again."      # filled in by `compacted_text`
COMPACTED_FORM = re.escape(COMPACTED_TEXT).replace(re.escape("{what}"), r"(?:your notes and|[^\n]+? and your)")     # any file
WAKE_FORM = r"CacheWarmer: [^\n]*; continue(?:\.| the goal in )"
# the start of each message of ours that no setting words: the goal ping's mark, a signal's first line, a wake
OUR_WORDS = re.compile("|".join((*map(re.escape, (OUR_MARKS[1], COMPACT_SIGNAL)), COMPACTED_FORM, WAKE_FORM)))
GIVES_WORK = re.compile(f"{re.escape(OUR_MARKS[1])}|{WAKE_FORM}")      # those of ours that are a real message (`opener`)
# how a reply's line of a session's log begins, as Prime writes it: with `"toolCall"` behind it, it called a tool
CALLS_TOOL = re.compile(rb'\{"type": ?"message",[^{]*"message": ?\{"role": ?"assistant"')
TOOL_RESULT = re.compile(rb'\{"type": ?"message",[^{]*"message": ?\{"role": ?"toolResult"')       # and a tool's result
SESSION_MAPS = ("parked", "registered", "goals", "waits", "handoff")    # kept by session, forgotten after KEPT days gone
LEAD_MAPS = (*SESSION_MAPS, "owner_park", "owner_pace", "ends", "handed_over")             # what the tools for leads keep
OLD_NAMES = {"max_set": "owner_set", "max_park": "owner_park", "max_pace": "owner_pace"}      # what state.json called them before
HANDED_MAPS = ("registered", "goals", "waits")                          # what a handover moves to the session that goes on
WEEK_UNKNOWN = "the week's reading is unknown"
FAR = "far wait"                           # why a session with a wait that ends later than warming pays gets no ping
LEFT_COLD = ("off", "parked", "over limit", FAR, "cold", SHORT_CACHE)      # why the pings let a session go cold (`still_cold`)
WORD_COMES = timedelta(minutes=1)             # a word noted as said stands in an idle session's log by then: `deliver` notes it and sends it
ALTHOUGH = "Do that although what follows asks for no tool call."   # between a signal and the keep-warm ping
STUCK_AT = 3                                 # goal pings in a row answered by asking or waiting: they stop
REPLY_STAMP = re.compile(r"(?:\d{1,2} [A-Za-z]{3} )?\d{1,2}:\d{2}(?: ?[ap]m)?(?-i: [A-Z]{3,4}\b)?(?: · \d+k)?[\s.,:·-]*",
                   re.IGNORECASE)               # a time stamp a reply may start with, in any zone; its capitals keep `needs` out of it
NAME_STAMP = re.compile(r"_[A-Z]{3,4}\d{6}(\d\d)(\d\d)$")     # a Prime session's name ends in when it started: its zone, DDMMYYHHMM
T3_TIMEOUT = 10                              # to read one thread's state
THREAD_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z:._-]{0,127}")     # it reaches t3.cmd: nothing a shell reads
HALTED_FLAGS = ("isCompacting", "isQuotaParked")         # busy, and not at work: nothing of ours goes, under a /goal either
BUSY_FLAGS = (*HALTED_FLAGS, "isBashRunning", "hasRunningSubagents")
WORKER = "T3 worker"                         # a thread T3 Code started on the prime provider: not warmed unless the owner switches it on
WORKER_OPENS = "<t3_code_instructions>"      # how its first message begins
CACHE_VAR = "PI_CACHE_RETENTION"         # "long": prime-agent asks for the 1-hour cache, the one worth keeping
TASK = "CacheWarmer"                     # the scheduled task install.py makes on Windows
AGENT = "com.cachewarmer.check"          # the LaunchAgent it makes on macOS
TIMER = "cachewarmer.timer"              # the systemd user timer it makes on Linux
UNCHECKED_AFTER = 20                     # minutes without a check before the window and doctor say so
LOG_LIMIT = 200 * 1024
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
REBORN_TIMES = 1.5                       # a lead is told to compact at this many times what it held after its first turn
PING_TEXT = "CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed {time}, with no tool call."
# a keep-warm ping to a session with a wait ends with this: its net, should what it waits for never come
WAITING = (" You wait for {what}; if that is no longer right, this one call is allowed: python "
           "{program} wait clear.")
# how a T3 thread's run can end. Any other state, one a later T3 may add too, is not an end
ENDED = ("completed", "failed", "interrupted", "cancelled", "rolled_back")
# what could break a message into lines, or hide in it
# control characters, line separators and the marks that turn a text's direction round
CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
PATH = re.compile(r"[A-Za-z]:[\\/]+[^\s'\"<>|*?(){}\[\],]+|~?/[^\s'\"<>|*?(){}\[\],]*[\w.-]/[^\s'\"<>|*?(){}\[\],]+")
CACHE_MINUTES = {"5m": 5, "1h": 60}
HANDOFF_COST = ("holds the old session's replies from the word that began its handoff to its handover (audit and "
                "closing) and the new session's replies up to its first answer in text (start); leaves out a handoff that "
                "never ran `handoff begin` (no audit), what the old session read before it was told, what the new one "
                "reads and writes after its start, and its cold wake if it goes cold")
COMPACTION_COST = ("holds the replies from the signal or the turn of `compact begin` to the compaction (audit), the compaction, "
                   "what the harness ran within three minutes after it and the replies up to the first with text (after); "
                   "one with a part not known is not in the median")
CHECKED_COST = f"{COMPACTION_COST}; where a check for lost facts ran before it, the cost holds that check too (check)"
ASKED, ASKED_CHARS = 3, 200              # how many typed messages a compaction's row holds, and how much of each
ASKED_READ = 20_000                      # characters of a message that are looked at: a pasted file is far longer
MASK = "***"
HIDDEN = "\0"                            # one for each letter of a value; no text typed has one: `printable`
# a key by its known form. No `\b`: a letter of another script may stand right before it
KEY_FORMS = re.compile(
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY.*?(?:-----END [A-Z ]{0,40}PRIVATE KEY-----|$)"
    r"|(?<![A-Za-z0-9])(?:[spr]k[-_][A-Za-z0-9_-]{6,}"
    r"|gh[a-z]_[A-Za-z0-9]{4,}|github_pat_[A-Za-z0-9_]+|glpat-[A-Za-z0-9_-]+"
    r"|A[KS]IA[A-Z0-9]{4,}|xox[a-z]-[A-Za-z0-9-]+|AIza[A-Za-z0-9_-]{16,}"
    r"|eyJ[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*){0,4})")
# what is named a key or a password: the name (group 1) stays, the value goes, whatever it looks like. The name may be bold
# or quoted. Joined by a word or an arrow only, the value must look like one: `the password is wrong` is no password
PASS_NAMES = (r"(?:pass(?:words?|wd|phrase|code|key)|pwd|pswd|(?<![A-Za-z])(?:pass|pw|pin|otp)"
              r"|(?<=[a-z])(?-i:Pass|Pw)|(?<=[A-Z])(?-i:PASS|PW))")
KEY_NAMES = (r"(?:secrets?|token|credentials?|authorization|(?<![A-Za-z])(?:api|access|private|auth|ssh)?key"
             r"|(?<=[a-z])(?-i:Key)|(?<=[A-Z])(?-i:KEY))")
MARKUP = r"""["'`*_~]{0,4}"""
JOINED = MARKUP + r" (?:is|was|->|=>|\|) "
KEY_VALUE = r"""(?:"[^"]+"|'[^']+'|`[^`]+`|\S*[^\s,;.)]|\S+)"""
KEY_NAMED = re.compile(
    rf"((?:{PASS_NAMES}|{KEY_NAMES}){MARKUP} ?[:=\uff1a]{{1,2}}>?[*_]{{0,3}} ?(?:bearer |basic )?"
    r"|--[a-z-]{0,30}(?:key|token|secret|pass|password) "
    rf"|{PASS_NAMES}{JOINED}(?=\S{{0,60}}\d)|(?:password|passphrase){MARKUP} (?=\S{{0,60}}\d)"
    # after a key's name also a file, a task, a time or an address may stand: only letters mixed with digits
    rf"|{KEY_NAMES}{JOINED}(?![A-Z]{{1,4}}-\d|\d{{4}}-\d\d|https?://)(?=\S{{0,60}}\d)(?=\S{{0,60}}[A-Za-z])(?=\S{{6}})"
    r"|(?<![A-Za-z])bearer (?=\S{0,60}\d|\S{16}|(?<=(?-i:Bearer) )(?!auth|token|header|scheme|credential)\S{8}))"
    + KEY_VALUE, re.IGNORECASE)
# what a sentence names is looked at from its sign, as few stand in a text (`_value_named`). After `is:` any value goes;
# after another sign only one with a digit, and only where a password's name stands up to four words, or a word in brackets,
# before it, on one line and in one sentence. The dot of a shortened word (`St.`, `J.`, `e.g.`) ends no sentence
VERB = "(?:is|was|are)"
COLON = r" ?[:=\uff1a]{1,2}>?[*_]{0,3}"
SIGN = re.compile(rf"(?:(?P<verb> {VERB}){COLON}|{COLON}| (?:is|was)(?= ))[ \n]?(?:bearer |basic )?", re.IGNORECASE)
NAME_PARTS = ("pass", "pw", "pswd", "pin", "otp", "secret", "token", "credential", "authorization", "key")    # in every name
NAME_BEFORE = re.compile(rf"(?:{PASS_NAMES}|{KEY_NAMES})s?{MARKUP}$", re.IGNORECASE)
SHORTENED = (r"""["'`*_(\[]{0,4}(?:(?:[a-z]\.){0,5}[a-z]|st|mt|ft|dr|mrs?|ms|prof|jr|sr|etc|vs|approx|incl|excl|ext|dept|acct?|tel"""
             r"|ave|rd|blvd|bldg|apt|inc|ltd|corp|co|bros|gov|univ|intl|misc|temp|vol|nr|nos?(?=\. \d))\.")
WORD = rf""" (?!(?!{SHORTENED}["'`*_)\]]{{0,4}} )\S{{0,80}}[.!?\u2026]["'`*_)\]]{{0,4}} )[^\s\u3002\uff01\uff1f]{{1,80}}"""
WORDS_BEFORE = re.compile(rf"{PASS_NAMES}{MARKUP},?(?:(?:{WORD}){{1,4}}|\([^\s()]{{1,60}}\)) ?$", re.IGNORECASE)
ADDRESS = re.compile(r"\W{0,3}(?:[a-z]{2,9}://|[a-z]:[\\/])", re.IGNORECASE)
HAS_DIGIT = re.compile(r"""\S{0,60}\d|"[^"\n]{0,60}\d|'[^'\n]{0,60}\d|`[^`\n]{0,60}\d""")
VALUE = re.compile(KEY_VALUE)
KEY_IN_ADDRESS = re.compile(r"(://[^\s/:@]{0,60}:)[^\s/@]+(?=@)")       # https://user:password@host
# where any other key may stand: an address is looked at piece by piece, as its path is made of words
KEY_RUNS = re.compile(r"https?://\S+|[A-Za-z0-9+/_=-]{16,}")
# a full commit id is no key where the word or the address before it says what it is; alone it reads as a key
COMMIT_ID = re.compile(
    r"((?<![A-Za-z0-9])(?:(?:commits?|sha1?|rev|revision|reverts?|merge|checkout|cherry-pick|head|tree|blob|blame|raw)"
    r"(?: (?:id|hash))?(?: (?:is|at))?[^A-Za-z0-9]{1,4}|compare/[\w./-]{0,80}?\.{2,3}"
    r"|githubusercontent\.com/[\w.-]{1,80}/[\w.-]{1,80}/)"
    r"(?:[0-9a-f]{7,40}(?:\.{2,3}|,? and |,? )){0,20}[0-9a-f]{40}(?![A-Za-z0-9]))", re.IGNORECASE)
FULL_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


def default_state():
    """Settings: `lead_tools`: only `true` switches the tools for leads on (`without_leads`); `owner`: the name of the
    person whose sessions these are (`owner`).
    `host` is the ssh name of a second machine ("": there is none) and `remote` how CacheWarmer is run
    there; `name` and `host_name` are what the window calls the two ("": the computer's name, the host).
    `goals` and `waits`, by session: what `goal` and `wait` keep; `handoff`: when it was told each of the handoff
    signals and began. `context_plan`, `context_remind` and `context_top`: the context sizes, in tokens, of those
    signals; the window boxes a session's size from the first and fills the box from the last. From `context_reborn` a
    lead that ends is told to compact: from the larger of that and `reborn_times` (1.5) times what the
    lead held at the end of its own first turn (`starts`, by session). `limit_hours`: the most a session is kept warm
    with no known wake ahead (`known_wake`); `wait_hours`: how long a wait that never comes true stays.
    `handoff_texts`: your own words, by name. `signal_idle_min`: the quiet before a signal goes by itself;
    `off_idle_min`: how long it does nothing of its own, after your pace off, before what follows that goes.
    `handoff_how`: ends the answer of `handoff begin`; `handoff_file`: the file a compacted lead reads again;
    `read_again`: the files of its folder that the `compact.run` call names; `records`: those that compact_check.py takes
    for the project's records. Empty: none.
    `usage_command`: a command (a list of arguments) that prints `week <n>%`, how much of the week's allowance
    is used; `usage_file`: the file behind that line, whose time says how old it is (an hour or more: unknown); `week_stop`: from that percent no compaction is asked."""
    return {"off": [], "parked": {}, "paused_until": None, "registered": {}, "changes": {}, "seen": {}, "owner_set": {}, "owner_park": {},
            "goals": {}, "waits": {}, "owner_pace": {}, "handoff": {},
            "parked_why": {},            # always empty, nothing reads it: the runs in tests/golden hold it
            "starts": {}, "ends": {},
            "settings": {"lead_tools": False, "owner": OWNER,
                         "limit_hours": 24, "wait_hours": 72, "ping_text": PING_TEXT, "name": "", "host": "", "host_name": "",
                         "remote": "python .cachewarmer/cachewarmer.py", "goal_text": GOAL_TEXT,
                         "context_plan": 380_000, "context_top": 450_000, "usage_command": [], "usage_file": "", "week_stop": 97,
                         "context_remind": 420_000, "context_reborn": 100_000, "reborn_times": REBORN_TIMES,
                         "handoff_texts": {},
                         "handoff_how": "", "handoff_file": "", "read_again": [], "records": [],
                         "park_note": "Pause your heartbeats.",
                         **QUIET_MINUTES}}


# ---- small tools ------------------------------------------------------------------------------------------------

def lead_tools(state):
    """Whether the tools for leads are on: goals, waits, parks, registrations, and every word to a session but a ping."""
    return state["settings"].get("lead_tools") is True


def tools_off():
    """What a command for leads answers while those tools are off; "": they are on."""
    return "" if lead_tools(load_state()) else (
        f'The lead tools are off: "lead_tools": true under "settings" in {(HOME / "state.json").as_posix()} switches them on.')


def owner(settings=None):
    """The name of the person whose sessions these are, by these settings or those of the state (one that does not read
    raises). `cli` and `session ...` are what `author` calls a caller that gives no name: as a name of the owner they
    would make each of those the owner."""
    name = (load_state()["settings"] if settings is None else settings).get("owner")
    if not isinstance(name, str):
        return OWNER
    name = printable(one_line(name)).encode("utf-8", "ignore").decode("utf-8")     # half a character cannot be written
    name = _cut(name)
    return OWNER if name.lower() in ("", "cli", "session") or name.lower().startswith("session ") else name


def owner_shown():
    """`owner` for a text that is said also where the state does not read."""
    with contextlib.suppress(Exception):
        return owner()
    return owner(default_state()["settings"])


def filled(text, **places):
    """The text with each of these places (`{size}`) filled, all in one go: what fills one may hold braces too."""
    return re.sub(r"\{(\w+)\}", lambda place: places.get(place[1], place[0]), text)


def for_owner(text, **places):
    """One of our own texts with the owner's name in it, and these `places` filled: `{owner}` as it is, `{Owner}` where it
    opens a sentence, `{by}` as a shell takes it. Never for a text that holds a user's words: those may have braces."""
    name = owner_shown()
    return filled(text, owner=name, Owner=name[:1].upper() + name[1:], by=shlex.quote(name), **places)


def card():
    return for_owner(CARD)


def _cut(name):
    """The name of who makes a change, on one line and no longer than one may be."""
    return one_line(name)[:OWNER_LONGEST].rstrip()


def local_now():
    return datetime.now().astimezone()


def moment(text):
    """An ISO time; one without a zone (typed into a file) is local."""
    return datetime.fromisoformat(text).astimezone()


def clock(now):
    return f"{now:%I:%M%p}".lstrip("0").lower()


def printable(text):
    """A path or a name as it may go into a message."""
    return CONTROL.sub("", str(text))


def one_line(text):
    """The words of `text` on one line, single spaces."""
    return " ".join(text.split())


def masked(text):
    """The lines of `text` as one, with each key in it as `MASK`: the known forms, what is named one, and any other run
    that reads as one. What the later rules find is `HIDDEN` until the end, so that each finds its place in `text`."""
    text = _without(text, [found.span() for found in KEY_FORMS.finditer(text.replace("\n", " "))], lambda key: MASK)
    text = KEY_IN_ADDRESS.sub(lambda found: found[1] + MASK, text)
    line = text.replace("\n", " ")
    values, found = [], KEY_NAMED.search(line)
    while found:                         # a value may itself be, or end with, the name of the next one
        values.append((found.end(1), found.end()))
        found = KEY_NAMED.search(line, max(found.end(1), found.end() - 60))
    line = _without(line, values)
    line = "".join(piece if number % 2 else KEY_RUNS.sub(        # every second piece is a commit's id
        lambda run: re.sub(r"[A-Za-z0-9+_=-]{16,}", lambda part: _unless_key(part[0]), run[0]) if "://" in run[0]
        else _unless_key(run[0]), piece) for number, piece in enumerate(COMMIT_ID.split(line)))
    small = text.lower()
    if any(part in small for part in NAME_PARTS):
        line = _without(line, [value.span() for sign in SIGN.finditer(text) if (value := _value_named(text, sign))])
    return re.sub(HIDDEN + "+", MASK, line)


def _hidden(key):
    return HIDDEN * len(key)


def _without(line, spans, hide=_hidden):
    """`line` with these spans of it hidden, in the order of their starts; they may overlap."""
    pieces, end = [], 0
    for start, stop in spans:
        if stop > end:
            start = max(start, end)
            pieces += [line[end:start], hide(line[start:stop])]
            end = stop
    return "".join([*pieces, line[end:]])


def _value_named(text, sign):
    """The value behind this `sign`, where the words before it name it a password or a key; else None."""
    start, at = sign.start(), sign.end()
    if not sign["verb"] or not NAME_BEFORE.search(text, max(0, start - 20), start):
        if "\n" in sign[0] or not HAS_DIGIT.match(text, at):
            return None
        first = last = start
        for _ in range(5):               # the name and four words
            first = max(text.rfind(" ", max(0, start - 420), first), 0)
            last = first if last == start else last
        # a dot right before ` is` or `:` ends no sentence either: the blank behind it is not shown to the pattern
        ends = sign[0][0] == " " and (text[start - 1] != "." or sign[0][1].isupper())
        if not WORDS_BEFORE.search(text, first, start + ends):
            return None
        if not sign[0][-1].isspace() and not sign["verb"] and ADDRESS.match(text, last):
            return None                  # the colon of an address
    return VALUE.match(text, at)


def _unless_key(run):
    """`run`, hidden where it reads as a key: 20 letters and digits mixed with nothing between them, or letters and
    digits (and small and capital letters) that take turns far more often than in words, dates and paths."""
    bare = FULL_ID.sub("", run)          # a session's id is no key
    turns = len(re.findall(r"(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])|(?<=[a-z])(?=[A-Z])", bare))
    long = any(re.search("[0-9]", part) and re.search("[A-Za-z]", part) for part in re.findall("[A-Za-z0-9]{20,}", bare))
    return _hidden(run) if long or re.search("[0-9]", bare) and turns >= max(5, len(bare) / 6) else run


def program_path(quoted=False):
    """This file's path as a message gives it: forward slashes, Prime's shell on Windows is a bash; `quoted`: in double
    quotes when it holds a space."""
    program = Path(__file__).resolve().as_posix()
    return f'"{program}"' if quoted and " " in program else program


def log(line):
    make_home()
    path = HOME / "cachewarmer.log"
    try:
        if path.exists() and path.stat().st_size >= LOG_LIMIT:
            os.replace(path, HOME / "cachewarmer.log.1")
    except OSError:
        pass                 # the other check has the log open, or took the same decision: rotation can wait
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"{local_now():%Y-%m-%d %H:%M:%S} {line}\n")


def make_home(home=None):
    """CacheWarmer's folder; on macOS and Linux nobody but its user gets in. Windows: its own rules stay."""
    home = home or HOME
    home.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        home.chmod(0o700)


def private(path):
    """The file, there and the user's alone before anything is put in it (macOS and Linux)."""
    path.touch(mode=0o600)
    path.chmod(0o600)                    # one that was already there keeps its old mode otherwise
    return path


def _write_json(name, value):
    make_home()
    temp = HOME / f"{name}.{os.getpid()}.tmp"
    temp.write_text(json.dumps(value, indent=1), encoding="utf-8")
    replace_retrying(temp, HOME / name)


def replace_retrying(source, target):
    for attempt in range(5):             # Windows refuses the swap while another process is reading the file
        try:
            return os.replace(source, target)
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.1)


@contextlib.contextmanager
def _locked(lock="state.lock", seconds=10):
    """One writer of state.json at a time: what another process wrote between our read and our write would be lost.
    `lock`: another file for another one-at-a-time (a start of a session, start.py); `seconds` it waits for it."""
    make_home()
    tries = max(1, round(seconds / 0.05))
    with private(HOME / lock).open("a") as handle:      # closing it frees the lock
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0)
            take = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            take = lambda: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for attempt in range(tries):     # Windows' own waiting form tries once a second: ten seconds here, on both
            try:
                take()
                break
            except OSError:
                if attempt == tries - 1:
                    raise
                time.sleep(0.05)
        yield


def _update(change):
    with _locked():
        state = load_state(report=True)
        change(state)
        # A window that was not restarted still runs the code it started with, which knows only the old names and drops
        # any other: what the owner chose would be gone with its first write. So a file that had the old names keeps
        # them, as copies that such a program carries on and the next read takes; one that never had them gets none.
        # They end when a tray starts (`drop_old_names`). Where none runs they stay, and harm nothing: a check cannot
        # tell for sure that no older window is open.
        state.update({old: state[new] for old, new in OLD_NAMES.items() if old in state})
        _write_json("state.json", state)


def drop_old_names():
    """Take the names of `OLD_NAMES` out of state.json; what stood only under them is kept under the new ones. Only for
    a tray that holds the one-tray lock: it alone knows that no older window runs. What fails is a line in the log."""
    try:
        try:
            if not OLD_NAMES.keys() & _read_state().keys():
                return                   # before the lock, which would make a file
        except FileNotFoundError:
            return
        with _locked():
            state = load_state(report=True)
            if OLD_NAMES.keys() & state.keys():
                _write_json("state.json", {key: value for key, value in state.items() if key not in OLD_NAMES})
    except Exception as error:           # whatever is wrong with the file, the tray starts
        if not state_unread():
            with contextlib.suppress(OSError):      # a full disk takes no line either
                log(f"state: the old names stay: {type(error).__name__}: {one_line(str(error))[:200]}")


# what reading state.json, or a time in it, raises when it does not read: torn, nested too deep, a date no clock holds
UNREAD = (OSError, TypeError, ValueError, AttributeError, OverflowError, RecursionError)
_unread_said = False                     # whether the log has said it since state.json last read


def state_unread():
    """Whether state.json does not read now, its pause included. For the tray, which asks as long as it is open: the log
    says it once, until the file reads again."""
    global _unread_said
    try:
        paused_until(load_state(), local_now())
        _unread_said = False
        return False
    except UNREAD as error:
        if not _unread_said:
            with contextlib.suppress(OSError):
                log(f"state: not read: {type(error).__name__}: {one_line(str(error))[:200]}")
                _unread_said = True
        return True


# ---- the rule --------------------------------------------------------------------------------------------------

def paused_until(state, now):
    """The time the pause ends, or None when nothing is paused."""
    text = state.get("paused_until")
    until = moment(text) if text else None
    return until if until and until > now else None


def is_parked(session, state):
    """It was parked and the owner has not typed into it since: heartbeats and agents only move `modified`."""
    at, typed = state["parked"].get(session["sessionId"]), session.get("typed")
    return bool(at) and not (typed and typed > moment(at))


def is_paused(session, state):
    """Its goal is paused for the owner, and he has not typed into it since."""
    pause = (state["goals"].get(session["sessionId"]) or {}).get("paused")
    typed = session.get("typed")
    return bool(pause) and not (typed and typed > moment(pause["at"]))


def pays_for(session):
    """How long after its own last activity the pings of a session cost less than one rebuild: `pays`, from its own
    prices; without it 20 hours. One on the 5-minute cache is never pinged: its cache lives 5 minutes by itself."""
    if cache_kind(session) == "5m":
        return timedelta(minutes=CACHE_MINUTES["5m"])
    pays = session.get("pays")
    return timedelta(hours=UNPRICED_HOURS) if pays is None else pays


def limit_of(session, state):
    """How long after its own last activity a session with no known wake ahead is still pinged: while that pays, and
    `limit_hours` is a safety cap over it. One with a `known_wake` is pinged until then, past the cap too."""
    return min(timedelta(hours=state["settings"]["limit_hours"]), pays_for(session))


def known_wake(session, state, since, now):
    """The next time something is known to wake it: the earliest still ahead of its scheduled jobs (`load_jobs`) and its
    wait's time that its pings pay for, or None. One later than that is no reason to warm it, nor to stop."""
    until = (state["waits"].get(session["sessionId"]) or {}).get("until")
    times = [*session.get("jobs", ()), *([moment(until)] if until else [])]
    return min((at for at in times if at > now and at - since <= pays_for(session)), default=None)


def cache_kind(session):
    """`5m`: on the 5-minute cache, never pinged. `minute`: on the 1-hour cache and pinged by the minute check. `1h`: the
    other ones."""
    return "5m" if session.get("short") else "minute" if session.get("minute") else "1h"


def ping_window(session):
    """(how long quiet before it is pinged, how long quiet before its cache is taken as gone), on the 1-hour cache.
    `minute`: pinged by the minute check."""
    if cache_kind(session) == "minute":
        return MINUTE_PING_AFTER, MINUTE_COLD_AFTER
    return PING_AFTER, COLD_AFTER


def cache_gone(session, now, broken=True):
    """Whether a session's cache is gone, the one test of it: something broke it since the last request that used it, or
    that was too long ago. `broken` False: by the clock alone."""
    cold = SHORT_COLD_AFTER if cache_kind(session) == "5m" else ping_window(session)[1]
    return bool(broken and session.get("broken")) or now - session["modified"] >= cold


def minute_pings():
    """Whether the minute check pings the 1-hour sessions, or the 15-minute check as it always did. The minute check on
    Windows when one got through lately: a task that is missing, disabled or failing leaves them to the other."""
    if sys.platform != "win32":
        return False
    try:
        age = time.time() - (HOME / "last_minute_check").stat().st_mtime
    except OSError:
        return False
    return -CLOCK_SLACK <= age < MINUTE_SEEN.total_seconds()    # a stamp from before a clock set back is no proof


def held(session, state, now, told=(), wake=False):
    """What stops every kind of ping: off, parked, T3 worker, paused or busy, in that order; None: nothing. `told`:
    reasons that do not count, for words of ours that are no ping (an Off or paused session is still told its size).
    `wake`: for the message of a wait that has come true: a T3 worker is woken, and a goal paused for the owner holds it.
    A session not listed is only its id (`{"sessionId": key}`): it has no work and no goal that is read."""
    if session["sessionId"] in state["off"] and "off" not in told:
        return "off"
    if is_parked(session, state):
        return "parked"
    if session.get("worker") and not wake:
        return WORKER
    if paused_until(state, now) and "paused" not in told:
        return "paused"
    if session.get("activity", "idle") != "idle" and "busy" not in told:
        return "busy"
    if wake and "activity" in session and is_paused(session, state):
        return "goal paused"
    return None


def far_wait(session, state, since):
    """Its wait is a time alone that ends later than keeping it warm pays: nothing keeps it warm until then, and
    the wait's own wake is its one message. Read from the wait each time, so nothing is written for it. By the price alone:
    neither `limit_hours` nor a job that comes before it counts here (`why_not` asks for a `known_wake` first)."""
    wait = state["waits"].get(session["sessionId"])
    return bool(wait and wait.get("until") and not (wait.get("file") or wait.get("thread"))
                and moment(wait["until"]) - since > pays_for(session))


def why_not(session, state, since, now, wake=None):
    """None: ping it now. Otherwise off, parked, T3 worker, paused, busy, ending, 5-minute cache, far wait, cold (something
    broke its cache), over limit, cold (by the clock) or recent, in that order. `wake`: the `known_wake` of an earlier moment, for a look ahead that may go past it (`next_ping`)."""
    reason = held(session, state, now)
    if reason:
        return reason
    note = state["ends"].get(session["sessionId"])
    if note and not note.get("held"):       # a handover's old session is being closed: a ping would only keep it
        return "ending"                     # (not while its successor is away: it is then the only copy, and kept)
    if cache_kind(session) == "5m":
        return SHORT_CACHE
    wake = wake or known_wake(session, state, since, now)
    if not wake and far_wait(session, state, since):
        return FAR
    if session.get("broken"):               # whatever it would cost to keep: there is nothing to keep
        return "cold"
    if session.get("left_cold") or not wake and now - since >= limit_of(session, state):
        return "over limit"
    if cache_gone(session, now):
        return "cold"
    return "recent" if now - session["modified"] < ping_window(session)[0] else None


def goal_why_not(session, state, since, last, now):
    """None: send its goal ping now. Otherwise why not. It is work and not warming, so neither the price limit nor a cold
    cache stops it; on the 5-minute cache none goes: nearly every one would write the whole prompt again. `since`,
    `last`: its own last activity and our last ping; it has been quiet since the later of that activity and its last goal
    ping, keep-warm pings not counting."""
    goal = state["goals"].get(session["sessionId"])
    if not goal:
        return "no goal"
    reason = held(session, state, now)
    if reason:
        return reason
    if cache_kind(session) == "5m":
        return SHORT_CACHE
    if goal["every"] is None:
        return "goal off"                              # the owner's pace
    if is_paused(session, state):
        return "goal paused"                           # only the owner can move it
    if session["sessionId"] in state["waits"]:        # it said what it waits for: until then there is nothing to do
        return "waiting"
    if goal.get("count", 0) >= STUCK_AT:              # asking it again gets the same answer
        return "stuck"
    if last and last.get("goal"):
        since = max(since, moment(last["goal"]))
    # the last ping went some seconds into its check: without room for that, the check an interval later is too early
    slack = timedelta(seconds=30) if cache_kind(session) == "minute" else timedelta(minutes=2)
    return None if now - since >= timedelta(minutes=goal["every"]) - slack else "recent"


def next_ping(session, state, since, now):
    """(time of the check that will ping it, None), or (None, why there is none). A wake known now holds for the
    whole look ahead: the session is woken before a ping that would come after it, so it is not going cold."""
    wake = known_wake(session, state, since, now)
    reason = why_not(session, state, since, now, wake)
    if reason in ("off", "parked", WORKER, "paused", "busy", "ending", SHORT_CACHE, FAR, "over limit"):
        return None, reason
    minute = cache_kind(session) == "minute"  # the minute check pings it
    minutes = 1 if minute else CHECK_MINUTES
    step = timedelta(minutes=minutes)
    when = now.replace(minute=now.minute - now.minute % minutes, second=0, microsecond=0) + step
    while why_not(session, state, since, when, wake) == "recent":
        when += step
    slack = timedelta(seconds=10) if minute else timedelta(minutes=1)     # the check starts after the quarter
    late = why_not(session, state, since, when + slack, wake)
    return (None, late) if late else (when, None)


def next_time(text, now):
    """The next moment the clock reads HH:MM, strictly after now."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if not match:
        raise ValueError(f"time must be HH:MM, got {text!r}")
    when = now.replace(hour=int(match[1]), minute=int(match[2]), second=0, microsecond=0)
    if when <= now:
        when += timedelta(days=1)
    return when.replace(tzinfo=None).astimezone()      # that day's own offset, across a clock change


# ---- files -----------------------------------------------------------------------------------------------------

def without_leads(state):
    """The state as it is acted on. While the tools for leads are off, what is saved for them is left out, so that all
    that goes by it falls silent; the file keeps it for when they are on again."""
    if lead_tools(state):
        return state
    return {**{key: value for key, value in state.items() if key != "off_by_rule"}, **{key: {} for key in LEAD_MAPS}}


def with_leads(state):
    """This state with what is saved for leads, whether or not their tools are on: for what tells of the past (the day's
    file, the costs) and acts on nothing."""
    return state if lead_tools(state) else load_state(whole=True)


def _read_state():
    """state.json as it is saved."""
    for attempt in range(5):             # Windows refuses the read while the writer swaps the file
        try:
            return json.loads((HOME / "state.json").read_text(encoding="utf-8-sig"))
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.1)


def load_state(report=False, whole=False):
    """The saved state over the defaults. A damaged file raises: guessing could ping through a pause. An entry that does
    not read is left out; `report` (the read of a write, which makes the loss for good) says each one in the log.
    Every reader gets it `without_leads`; a write must have it `whole`, or it would lose what is saved for them."""
    state, lost = default_state(), []
    try:
        saved = _read_state()
    except FileNotFoundError:
        return state
    for key in state.keys() - {"settings", "parked_why"}:
        state[key] = saved.get(key, state[key])
    state.update({new: saved[old] for old, new in OLD_NAMES.items() if old in saved and new not in saved})
    if report and any(old in saved for old in OLD_NAMES):        # for `_update`, which fills them, and `drop_old_names`
        state.update(dict.fromkeys(OLD_NAMES))
    if saved.get("handed_over"):         # no default: `keep_used`
        state["handed_over"] = _sound(saved["handed_over"], _is_time, lost, "handed_over")
    marks = saved.get("off_by_rule")     # no default either: `_switch`
    marks = marks if isinstance(marks, list) else []
    lost += [("off_by_rule", str(key)) for key in marks if not isinstance(key, str)]
    if ids := [key for key in marks if isinstance(key, str)]:
        state["off_by_rule"] = ids
    for key, fits in (("owner_pace", lambda every: every is None or every in GOAL_EVERY),
                      ("ends", lambda entry: _is_time(entry["at"]) and type(entry["tries"]) is int
                                  and isinstance(entry["to"], str))):
        state[key] = _sound(state[key], fits, lost, key)
    was = state["handoff"] if isinstance(state["handoff"], dict) else {}
    known = {field for group in HANDOFF_FIELDS.values() for field in group}    # any other, of another version, goes unsaid
    was = {key: {field: at for field, at in entry.items() if field in known} if isinstance(entry, dict) else entry
           for key, entry in was.items()}
    noted = {key: {field: at for field, at in entry.items()
                   if (are_begins(at) if field == "compact_begins" else are_checks(at) if field == "compact_checks"
                       else _is_time(at))}
             for key, entry in was.items() if isinstance(entry, dict)}
    for entry in noted.values():
        if "compact_began_at" not in entry:            # the begins before it are nothing without it (`drop_over`)
            entry.pop("compact_begins", None)
    lost += [("handoff", key) for key, entry in was.items() if not isinstance(entry, dict) or len(noted[key]) != len(entry)]
    state["handoff"] = {key: entry for key, entry in noted.items() if entry}
    state["goals"] = _sound(state["goals"], lambda goal: isinstance(goal["file"], str)
                            and goal["every"] in (*GOAL_EVERY, None) and _is_time(goal["since"]), lost, "goals")
    for key, goal in state["goals"].items():       # what was read from its log: one that does not read is forgotten
        reply = goal.get("last_reply")
        if isinstance(reply, dict) and reply.get("kind") == "needs_max":       # an older version's word for it
            reply["kind"] = "needs_owner"
        for field, fits in GOAL_ADDED.items():
            if field in goal and not fits(goal[field]):
                del goal[field]
                lost.append(("goals", key, field))
    state["starts"] = _sound(state["starts"], lambda entry: type(entry["tokens"]) is int and entry["tokens"] > 0
                             and _is_time(entry["at"]), lost, "starts")
    state["waits"] = _sound(state["waits"], lambda wait: _is_time(wait["at"]) and
                            (wait["until"] is None or _is_time(wait["until"])) and "file" in wait and "thread" in wait
                            and ("sent" not in wait or _is_time(wait["sent"]) and isinstance(wait["what"], str)),
                            lost, "waits")
    state["settings"].update(saved.get("settings", {}))
    for kind, key, *field in lost if report else ():
        log(f"state: {kind} {key[:8]} dropped" + (f" its {field[0]}" if field else "") + ": it does not read")
    return state if report or whole else without_leads(state)


def _sound(entries, check, lost, kind):
    """The entries that can be used: one that does not read would end every check. The others are added to `lost`."""
    good = {}
    for key, entry in entries.items() if isinstance(entries, dict) else ():
        with contextlib.suppress(KeyError, TypeError, ValueError):
            if check(entry):
                good[key] = entry
                continue
        lost.append((kind, key))
    return good


def _is_time(text):
    try:
        return bool(moment(text))
    except (TypeError, ValueError):
        return False


def _is_reply(reply):
    return (isinstance(reply, dict) and reply.get("kind") in ("needs_owner", "waiting")
            and isinstance(reply.get("text"), str) and _is_time(reply.get("at")))


# what `heard` and a goal ping add to a goal
GOAL_ADDED = {"seen": _is_time, "last_ping_at": _is_time, "answered": _is_time, "waited": _is_time, "worked": _is_time,
              "forgiven": _is_time, "proofs": lambda proofs: isinstance(proofs, dict),
              "contract_due": lambda due: due is True,
              "paused": lambda pause: isinstance(pause, dict) and isinstance(pause.get("text"), str)
              and _is_time(pause.get("at")),
              "count": lambda count: type(count) is int, "last_reply": _is_reply}


def is_owner(by):
    """The owner: by name or as `owner`, in any case, or either `via <lead>: "<words>"` (what `owner_via` makes of a lead
    that carries the owner's word)."""
    return bool(by) and (_via_lead(by) or owner_himself(by))


def owner_himself(by):
    """The owner and nobody between (the tray, a terminal), not `<owner> via <lead>`: it is the lead that runs that one,
    on the owner's word. Looked at as `author` cuts it: a longer text that is cut to the owner's name is the owner's too,
    and so has to pass the gate in `main`."""
    return bool(by) and not _via_lead(by) and _cut(by).lower() in (owner().lower(), "owner")


def _via_lead(by):
    return one_line(by).lower().startswith((f"{owner().lower()} via ", "owner via "))


def author(by):
    """Who makes a change, on one line: as said, else the Prime session this runs in, else the command line. A lead
    that carries the owner's word is `<owner> via <lead>: "<the words>"` in the log, the lead and the words cut here: outside
    a session `by` comes as it was typed, not from `owner_via`."""
    own = os.environ.get("RLM_SESSION_ID")
    if owner_himself(by):
        return owner()
    if is_owner(by):
        text = re.sub("^owner(?= via )", lambda _: owner(), one_line(by), flags=re.IGNORECASE)
        at = len(f"{owner()} via ")
        lead, quote, words = text[at:].partition(': "')
        if len(words) > QUOTE_LONGEST + 1:       # the 1: the quote's own end
            words = words[:QUOTE_LONGEST] + '"'
        return text[:at] + _cut(lead) + quote + words
    return _cut(by or "") or (f"session {own}" if own else "cli")


def _noted(what, by):
    return {"what": what, "by": owner() if is_owner(by) else by, "at": local_now().isoformat()}


class Refused(ValueError):
    """A change that whoever asks for it may not make."""


def _since(text):
    when = moment(text)
    return f"{when.day} {when:%b %H:%M}"


def _against(state, key, what, session, running):
    """Why someone who is not the owner may not make this change; None when they may. `session`: its row, when it is
    running; `running`: whether it is, None when the list cannot be read."""
    if what.startswith("goal pace"):         # how often it is pushed is the owner's to say
        return for_owner("only {owner} sets a goal's pace")
    if what.startswith(("goal", "wait", "handoff", "compact")):    # the session's own business, on or off, parked or not
        return None if os.environ.get("RLM_SESSION_ID") == key else for_owner(ITSELF_ONLY)
    if key == "all":                     # it is the window's button: his alone
        return for_owner("only {owner} pauses and resumes")
    stops = what in ("set off", "park", "register off", "register park")
    switch = state["owner_set"].get(key)
    if switch and switch["on"] == (what in ("set off", "register off")):
        return for_owner("{owner} set it {since}", since=_since(switch["at"]))
    park = state["owner_park"].get(key)    # his park holds while it is the one in force and he has not typed since
    if (what not in ("set off", "register off") and park and park == state["parked"].get(key)
            and is_parked(session or {"sessionId": key}, state)):
        return for_owner("{owner} parked it {since}", since=_since(park))
    if stops and os.environ.get("RLM_SESSION_ID") != key and not (what == "set off" and running is False):
        return for_owner(ITSELF_ONLY)
    # a park ends its goal pings: nobody else starts them, and their cost, again
    if (what in ("set on", "register warm") and key in state["parked"] and os.environ.get("RLM_SESSION_ID") != key
            and is_parked(session or {"sessionId": key}, state)):
        return for_owner(f"{ITSELF_ONLY} lift its park")
    return None


def _refused(what, name, by, why):
    line = f"change refused: {what} {name} by {by} ({why})"
    log(line)
    return line


ENDS_WAIT = ("wait", "goal pause", "set off", "park", "register")          # the changes that may drop or replace a wait


def _change(key, name, what, by, apply, session=None, running=True, rule=None):
    """Make one change, keep who made it (the latest for each session; `all` for a pause) and log it. Returns None,
    or the refusal: then `apply(state, refused)` leaves the switch, the park and the pause as they are. `rule`: what the
    program's own rule makes of it, given the state: another `what`, which nobody is refused and which keeps the wait; ""
    for no change of the switch (`apply` is told `refused`); None: the rule says nothing."""
    by, refusal = author(by), []
    if session and what.startswith(ENDS_WAIT):
        woke(key, session, load_state()["waits"].get(key))         # before its wait, which knows of the wake, goes

    def change(state):
        nonlocal what
        ruled = rule(state) if rule else None
        what = what if ruled is None else ruled
        why = None if is_owner(by) or ruled is not None else _against(without_leads(state), key, what, session, running)
        apply(state, bool(why) or not what)
        if why:
            refusal.append(why)
            return
        if not what:
            return
        if ruled is None and lead_tools(state) and what in ("set off", "park", "register off", "register park", "goal done"):
            state["waits"].pop(key, None)
        if what.startswith(("goal", "wait", "handoff", "compact")):
            return                       # logged only: `changes` goes on saying who switched it off or parked it
        switch = state["owner_set"].get(key)
        if not is_owner(by) and switch and not switch["on"] and what in ("set off", "register off"):
            return                       # off as the owner set it: the row goes on saying that he did
        state["changes"][key] = _noted(what, by)
        if is_owner(by) and what in ("set on", "set off", "register warm", "register off"):
            state["owner_set"][key] = {"on": not what.endswith("off"), "at": state["changes"][key]["at"]}
        if is_owner(by) and what in ("park", "register park"):
            state["owner_park"][key] = state["parked"][key]
    _update(change)
    if refusal:
        return _refused(what, name, by, refusal[0])
    if what:
        log(f"change: {what} {name} by {by}")
    return None


def _switch(state, key, off, by_rule=False):
    """Switch a session off or on. `off_by_rule` marks those that `register` itself switched off, for want of a reason:
    any other off, and every switch on, takes the mark away. It is in the state only once it holds something."""
    for name, holds in (("off", off), ("off_by_rule", off and by_rule)):
        state[name] = sorted({*state.get(name, ())} - {key} | ({key} if holds else set()))
    if not state["off_by_rule"]:
        del state["off_by_rule"]


def is_off_by_rule(state, key):
    """Whether it is off only because it registered without a reason: the owner did not switch it off,
    nor did it ask for it."""
    return (key in state["off"] and key in state.get("off_by_rule", ())
            and (state["owner_set"].get(key) or {}).get("on") is not False)


def off_line(key, name=None):
    """What a session that is off is told, and the way that switches it on; "" for one that is on. `key`: its whole id, as
    the command found it: the start of one, looked up again after the change, may fit another too; `name`: what someone
    else is to read it as."""
    state = load_state()
    if key not in state["off"]:
        return ""
    own, short = os.environ.get("RLM_SESSION_ID") == key, on_short(key)
    if (state["owner_set"].get(key) or {}).get("on") is False or not_a_lead(key):       # registering warms no T3 worker
        way = for_owner("Only {owner} switches it on.")
    else:
        way = (("To be woken by its waits" if short else "To be kept warm") + ", register again"
               + ("" if own else f" with --id {key}")
               + ("." if is_lead(state["registered"].get(key)) else f'{" with" if own else " and"} --why "<reason>".'))
    return (f"{'This session' if own else name or key[:8]} is switched off: it gets no ping, for a goal neither, and is "
            f"not woken by a wait. {way}"
            + (" On the 5-minute cache it is never pinged, switched on or not." if short else ""))


def on_short(key):
    """Whether the session runs on the 5-minute cache; False where that cannot be read."""
    with contextlib.suppress(Exception):
        return any(session["sessionId"] == key and cache_kind(session) == "5m"
                   for session in list_sessions(timeout=SEND_TIMEOUT)[0])
    return False


def short_line(key, name=None):
    """What a session on the 5-minute cache is told; "" for any other. `key`, `name`: as `off_line` has them."""
    who = "This session" if os.environ.get("RLM_SESSION_ID") == key else name or key[:8]
    return f"{who} is on the 5-minute cache and never pinged." if on_short(key) else ""


def true_for(words, off, key, name=None):
    """Words for a session, with what is not true of it replaced: by its `off_line` while it is off ("": it is on), and
    that it is kept warm by its `short_line` on the 5-minute cache."""
    full, warm = card(), for_owner(KEPT_WARM)
    line = off or (short_line(key, name) if full in words or warm in words else "")
    if not line:
        return words
    true = full.replace(CARD_WARM, line)
    if off:
        true = true.replace(CARD_WOKEN, "not while you are switched off")
    return words.replace(full, true).replace(warm, f"End your turn. {line}")


def _target(text):
    """(id, name, its row when it is running, whether it is: None when the list cannot be read) of the session a
    switch names. A full id is taken as given, so that one that stopped, or runs on another machine, can still be
    switched off; the start of an id must fit exactly one session of this machine."""
    try:
        running = {s["sessionId"]: s for s in list_sessions(timeout=SEND_TIMEOUT)[0]}
    except Exception:
        running = None
    if running and text in running:
        return text, running[text]["name"], running[text], True
    if FULL_ID.fullmatch(text):
        return text, text[:8], None, None if running is None else False
    try:
        listed = prime_rows(True, timeout=SEND_TIMEOUT)         # the saved ones too
    except RuntimeError as error:
        raise type(error)(f"{error}: give the full id")
    rows = {row["sessionId"]: row for row in listed if row.get("rlmDepth") == 0}
    found = [text] if text in rows else [key for key in rows if key.startswith(text)]
    if len(found) != 1:
        raise ValueError(f"{len(found)} sessions have an id starting with {text}")
    key = found[0]
    name = printable(one_line(rows[key].get("sessionName") or "")) or key[:8]
    return key, name, (running or {}).get(key), None if running is None else key in running


def _running(text):
    """The one running session with this id, or whose id starts with it."""
    sessions = list_sessions()[0]
    found = ([s for s in sessions if s["sessionId"] == text]
             or [s for s in sessions if s["sessionId"].startswith(text)])
    if len(found) != 1:
        raise ValueError(f"{len(found)} running sessions have an id starting with {text}")
    return found[0]


def set_warm(text, on, by=None):
    key, name, session, running = _target(text)

    def apply(state, refused):
        if refused:
            return
        was = key in state["off"]
        _switch(state, key, not on)
        if on:                             # the off that words were due for is over, whether the tools for leads are on or not
            state["handoff"].get(key, {}).pop("off_due", None)
        if not lead_tools(state):          # a park stays for when they are on, and no words are due then for this off
            return
        if on:
            state["parked"].pop(key, None)
        elif is_owner(by) and not was:       # a lead he switches off may be big: told, as after his pace off
            state["handoff"].setdefault(key, {})["off_due"] = local_now().isoformat()
    refusal = _change(key, name, f"set {'on' if on else 'off'}", by, apply, session, running)
    if refusal:
        raise Refused(refusal)


def park(text, by=None):
    """No pings for a running session, named by its id or the start of it, until the owner types into it. Returns (its
    name, None); or, for the session itself, (its name, `NO_PARK`) and nothing changes: a lead does not park itself, as it
    is kept warm while that pays and goes cold by itself after it. The owner's park and a handover's are never held back."""
    session = _running(text)
    key, at = session["sessionId"], local_now().isoformat()
    if _itself(session, by):
        return session["name"], NO_PARK
    refusal = _change(key, session["name"], "park", by,
                      lambda state, refused: None if refused else state["parked"].update({key: at}), session)
    if refusal:
        raise Refused(refusal)
    return session["name"], None


def _itself(session, by):
    """Whether a session asks for its own park: it is the session this runs in, and no word of the owner's goes with it."""
    return not is_owner(by) and os.environ.get("RLM_SESSION_ID") == session["sessionId"]


def purpose_of_name(session):
    """What an unregistered session is for, from a name of the form <folder>_<zone><time>, the folder's lead,
    or <folder>_<role>_<zone><time>, that role: so it is known without a step that the session must remember."""
    if NAME_STAMP.search(session["name"]):
        parts = session["name"].split("_")
        role = " ".join(parts[1:-1]) or "lead"
        return f"{role} of {parts[0]}"
    return None


def register(text, purpose, when_idle="warm", cache=None, by=None, boot=None, why=None):
    """A session says what it is for, what its idle time should get (applied once, now) and which cache it is on.
    `text`: its id or the start of it; None: the Prime session this runs in. Registering alone keeps only a lead warm:
    any other session needs a reason (`why`), and without one it is switched off. Returns its id, its name and what was refused,
    or None: the rest is registered all the same."""
    text = text or os.environ.get("RLM_SESSION_ID")
    if not text:
        raise ValueError("no --id, and RLM_SESSION_ID is not set")
    session = _running(text)
    key, at = session["sessionId"], local_now().isoformat()
    others = not is_owner(by) and os.environ.get("RLM_SESSION_ID") != key
    kept_cache = []
    no_park = when_idle == "park" and _itself(session, by)               # registered, but not parked
    by_rule = False

    def said(old):
        """What it says of itself; a line not given now stays as it was."""
        lines = {field: one_line(given) if given is not None else (old or {}).get(field)
                 for field, given in (("boot", boot), ("why", why))}
        return {"purpose": one_line(purpose), "when_idle": when_idle, "cache": cache, "at": at,
                **{field: line for field, line in lines.items() if line}}

    def rule(state):
        nonlocal by_rule
        old, switch = state["registered"].get(key), state["owner_set"].get(key)
        entry = said(old)
        stranger = others and old            # one stops no session that is registered, and starts none
        if (when_idle != "warm" or is_owner(by) or session.get("worker") or is_lead(entry) or entry.get("why")
                or switch and not (switch["on"] and stranger)):      # the owner's: on it warms, off it is refused, as ever
            return None
        if stranger or others and key in state["off"]:
            return ""
        by_rule = True
        return "register off"

    def apply(state, refused):
        old = state["registered"].get(key)
        entry = said(old)
        if old and not cache and old.get("cache"):      # what it was started on is not lost by registering again
            entry.update(cache=old["cache"], at=old["at"])
        # what it declared stays, and so does when it did; a cache nobody declared, a stranger may still fill in
        if old and others and (old.get("cache") or not cache):
            entry.update(cache=old.get("cache"), at=old["at"])
            if cache and cache != old.get("cache"):
                kept_cache.append(cache)
        elif others and cache and session.get("cache") not in (None, cache):
            entry["cache"] = None            # a stranger's cache that the session's own log contradicts
            kept_cache.append(cache)
        if old and old.get("handed_from"):
            entry["handed_from"] = old["handed_from"]
        if entry["at"] != at:
            entry["last_at"] = at            # `at` goes with the cache: when it registered last is kept beside it
        state["registered"][key] = entry
        state["ends"].pop(key, None)         # it goes on after its handover (`handed_on`): it is not stopped
        if refused:
            return
        if when_idle == "off" or by_rule:
            _switch(state, key, True, by_rule)
        elif when_idle == "park":
            state["parked"][key] = at
        else:
            _switch(state, key, False)
            state["parked"].pop(key, None)
    if no_park:                          # not a park: the registration is saved, and nothing else changes
        _update(lambda state: apply(state, True))
        return key, session["name"], NO_PARK
    refusal = _change(key, session["name"], f"register {when_idle}", by, apply, session, rule=rule)
    if kept_cache:
        line = _refused(f"register --cache {cache}", session["name"], author(by), for_owner(ITSELF_ONLY))
        refusal = refusal or line
    return key, session["name"], refusal


def _saved(key):
    """(name, log, folder) of a session that has stopped; Nones when the saved list does not give it."""
    with contextlib.suppress(Exception):
        for row in prime_rows(True, timeout=SEND_TIMEOUT):
            if row.get("sessionId") == key:
                name = printable(one_line(row.get("sessionName") or ""))
                return name or None, row.get("sessionFile"), row.get("cwd")
    return None, None, None


def same_folder(first, second):
    """Whether two folders, as the list names them, are one; not when either is unknown."""
    one = [os.path.normcase(os.path.normpath(path.removeprefix("\\\\?\\"))) for path in (first, second) if path]
    return len(one) == 2 and one[0] == one[1]


def handed_on(state, key, path):
    """Whether another session has taken over from this one: it handed over (`last_handover`) and that `still_stands`."""
    last = last_handover(state, key)
    return bool(last) and still_stands(state, key, path, last)


def still_stands(state, key, path, made, until=None):
    """Whether a session is handed off since its handover of then (`made`), the one test of it: since then neither was it
    registered again nor did the owner type into it, by its log (`path`), which is read only here. From either on it is a
    session like any other. `until`: only what came before that time takes it away."""
    made = moment(made)
    if any(made <= at and (not until or at < until) for at in registrations(state, key)):
        return False
    # from a millisecond before, as `end_old` has it
    typed_at = typed_after(path, made - timedelta(milliseconds=1), newest=not until)
    return not typed_at or bool(until) and typed_at >= until


def last_handover(state, key):
    """When this session last handed over, by its successors' registrations and what `keep_used` kept of those that are
    gone; None: never."""
    made = [entry["handed_from"] for entry in state["registered"].values() if entry.get("handed_from")]
    times = [handed["at"] for handed in made if handed["id"] == key]
    return max((*times, *filter(None, [state.get("handed_over", {}).get(key)])), key=moment, default=None)


def keep_used(state, entry):
    """Before a registration goes: when the session it took over from handed over stays in `handed_over`, for good, as
    the owner's word for that stays used however long both are away, and that session stays handed on until it is used again
    (`handed_on`). The map is in the state only once it holds something."""
    handed = entry.get("handed_from")
    if handed:
        state.setdefault("handed_over", {})[handed["id"]] = last_handover(state, handed["id"])


def word_counts(state, key, at):
    """Whether the owner's word of then is good for a new session: one word is good for one handover, so only one later than
    the last from this session. A word with no time (None) counts only where there was none."""
    last = last_handover(state, key)
    return not last or bool(at) and moment(at) > moment(last)


def _unfit_handover(state, was, key, file, folder, session):
    """Why this handover is not made; None when it may be. `file`, `folder`: the old session's."""
    switch, park, goals = state["owner_set"].get(was), state["owner_park"].get(was), state["goals"]
    # what the owner set stays on the old one, so by itself it is handed over once
    stopped = (was in state["owner_pace"] or was in state["off"] and switch and not switch["on"]
               or park and park == state["parked"].get(was))
    began = state["handoff"].get(was, {}).get("began_at")
    made = handed_on(state, was, file) and not (began and word_counts(state, was, began))      # a begin since is a new one
    # told to hand off or begun (a begin that was held is not, of either kind, nor is a check for lost facts)
    signalled = bool(state["handoff"].get(was, {}).keys() - {"begin_held", "handoff_held", "compact_checks"})
    if not (any(was in state[kind] for kind in HANDED_MAPS) or (stopped or signalled) and not made):
        return "the old session has nothing to hand over"
    same_goal = (key in goals and was in goals          # a successor sets the goal it takes on at once
                 and os.path.normcase(goals[key]["file"]) == os.path.normcase(goals[was]["file"]))
    if key in state["waits"] or key in goals and not same_goal:
        return "the new session already holds a goal or a wait"
    if not same_folder(folder, session["folder"]):
        return "the new session is not in the old one's folder"
    return None


def _copy_owners_stop(state, was, key, row, at):
    """What the owner switched off or parked stays off or parked in the session that goes on, unless he switched that on."""
    mine = state["owner_set"].get(key)
    if mine and mine["on"]:
        return
    switch, park = state["owner_set"].get(was), state["owner_park"].get(was)
    off = was in state["off"] and switch and not switch["on"]
    parked = park and park == state["parked"].get(was) and is_parked(row or {"sessionId": was}, state)
    if off:
        _switch(state, key, True)
        state["owner_set"][key] = {"on": False, "at": switch["at"]}
    if parked:                      # parked from now: what he types into the new one later ends it, not what he did
        state["parked"][key] = state["owner_park"][key] = at
    if (off or parked) and was in state["changes"]:
        state["changes"][key] = state["changes"][was]


def _switch_by_handover(state, was, key, by):
    """The switch of the session that goes on, by the registration it now has: what is kept warm by registering is not
    left off by `register`'s rule, and what is not does not come on because its old session, which was off, is gone. What
    the owner set and what the session asked for stay. Returns the change made, or None."""
    entry, off = state["registered"][key], key in state["off"]
    if key in state["owner_set"]:
        return None
    if is_lead(entry) or entry.get("why"):
        if not is_off_by_rule(state, key):
            return None
    elif off or was not in state["off"]:
        return None
    _switch(state, key, not off, by_rule=True)
    what = "register warm" if off else "register off"
    state["changes"][key] = _noted(what, by)
    return what


def handover(old, new, by=None, said_at=None):
    """A lead handing off: its registration, goal and wait go to the session that goes on, which must be running, in the
    same folder, with no wait of its own and no goal but the same one; the owner's pace and what he switched off or parked
    apply there too. By the owner, or by the old session on his word: its `handoff begin` since its last compaction, or his
    word here, typed at `said_at`; either only when later than the last handover from it (`word_counts`). `handed_from`
    keeps the old one's last context size. Returns the new one's id, both names, the goal that went, whether the new one is parked, and None; or, without his word, the words that name `compact begin` last: nothing changes."""
    session = _running(new)
    key = session["sessionId"]
    was, name, row, _ = _target(old)
    if was == key:
        raise ValueError("the old and the new session are the same one")
    saved, file, folder = (None, row.get("file"), row.get("folder")) if row else _saved(was)
    name = saved or name
    held = load_state()
    if not (row or file) and not any(was in held[kind] for kind in HANDED_MAPS):
        raise ValueError(f"no session {old}, running or saved")
    by, what, refusal = author(by), f"handover {name} -> {session['name']}", []
    if not is_owner(by) and os.environ.get("RLM_SESSION_ID") != was:
        raise Refused(_refused("handover", what.removeprefix("handover "), by, for_owner("only the old session or {owner} may")))
    entry = held["handoff"].get(was, {})
    if not (owner_himself(by) or (is_owner(by) or noted_since(entry, file, ("began_at",)))
            and word_counts(held, was, said_at if is_owner(by) else entry["began_at"])):
        return key, name, session["name"], None, False, _not_on_owners_word(what, by)
    at, context = local_now().isoformat(), context_of(file)
    child = owner_himself(by) or child_of(session.get("file"), was)      # an agent parks no session but its own successor
    moved, switched = [], []

    def move(state):
        why = _unfit_handover(state, was, key, file, folder, session)
        if why:
            refusal.append(why)
            return
        _copy_owners_stop(state, was, key, row, at)
        # the old one keeps its own: still running, it is not told again
        times = {field: when for field, when in state["handoff"].get(was, {}).items()
                 if field in HANDOFF_FIELDS["said"]}
        for gone in (was, key):
            keep_used(state, state["registered"].get(gone) or {})
        kept, own = state["registered"].pop(was, None) or {}, state["registered"].get(key) or {}
        # the declared cache and when it was declared go together, and not onto a session known to be on the other
        declared = ({"cache": kept["cache"], "at": at}
                    if kept.get("cache") and session.get("cache") in (None, kept["cache"])
                    else {field: own[field] for field in ("cache", "at") if field in own})
        lines = {field: line for field in ("boot", "why") if (line := kept.get(field) or own.get(field))}
        named = own if is_lead(own) and not is_lead(kept) else kept or own         # a lead stays one
        state["registered"][key] = {
            "purpose": named.get("purpose", purpose_of_name(session) or ""),
            "when_idle": (kept or own).get("when_idle", "warm"), "cache": None, "at": at, **declared,
            **lines, **({"last_at": at} if declared.get("at", at) != at else {}),
            "handed_from": {"id": was, "at": at, "context": context, **times}}
        if kept and (what_now := _switch_by_handover(state, was, key, by)):
            switched.append(what_now)
        if was in state["owner_pace"]:            # copied: the old one, still running, is not freed of it
            state["owner_pace"].setdefault(key, state["owner_pace"][was])
        # its goal and its wait have not moved yet: what its next ping goes by is as it was
        if child and key not in state["parked"] and still_cold(was, row, file, state, moment(at)):
            state["parked"][key] = at                # the cold moment the old one was told is the new one's, too
        goal, wait = state["goals"].pop(was, None), state["waits"].pop(was, None)
        if goal:                    # not what was heard from the old one: the new one has its own log
            if key not in state["goals"]:
                state["goals"][key] = {field: goal[field] for field in ("file", "every", "since")}
                if "proofs" in goal:         # one with proofs: they go, and the new one is handed the contract
                    state["goals"][key].update(proofs=goal["proofs"], contract_due=True)
            elif "proofs" in goal:           # it set the same goal itself, and has read the contract: marks, where none
                state["goals"][key]["proofs"] = {**goal["proofs"], **state["goals"][key].get("proofs", {})}
            if goal.get("paused"):           # from now: its first message, which looks typed, is not the owner's
                state["goals"][key]["paused"] = {**goal["paused"], "at": at}     # a pause is no cold: it parks nothing
        if key in state["goals"] and key in state["owner_pace"]:
            state["goals"][key]["every"] = state["owner_pace"][key]
        if wait:                     # a wake on its way to the old one did not reach the new one
            state["waits"][key] = {field: value for field, value in wait.items()
                                   if field not in (*WAKE_SENT, "failed")}
        if key in state["parked"]:           # by the cold moment above, or the owner's park carried over: it stays cold
            moved.append(True)
        state["ends"].pop(key, None)         # what goes on is not stopped: one may get back what it handed over
        if row:                      # the check ends the old one when it is idle and quiet (`end_old`)
            state["ends"][was] = {"at": at, "tries": 0, "to": key}
    _update(move)
    if refusal:
        raise Refused(_refused("handover", what.removeprefix("handover "), by, refusal[0]))
    log(f"change: {what} by {by}")
    for what_now in switched:
        log(f"change: {what_now} {session['name']} by {by}")
    goal = load_state()["goals"].get(key)
    if moved:
        log(f"change: {session['name']} parked by handover")
    return key, name, session["name"], goal, bool(moved), None


def still_cold(key, row, path, state, now):
    """Whether a session that hands over is cold since a noted moment at which a handover parks the new one (`PARKS_NEW`,
    `COLD_HELD`): the pings leave it cold (`next_ping`), and nothing gave it a turn since that moment (`given_turn`), read
    back as far as it. `row`: as it is listed; None: it does not run, gets no ping, and its off counts while it holds."""
    noted = {field: moment(at) for field, at in state["handoff"].get(key, {}).items() if field in (*PARKS_NEW, COLD_HELD)}
    if not row and key not in state["off"]:
        noted.pop(COLD_TIMES["off"], None)
    if not noted or not path:
        return False
    if row:
        # it may run the command itself, and a pause of all or its own end (`ends`) makes it no less cold
        idle, alone = {**row, "activity": "idle"}, {**state, "paused_until": None, "ends": {}}
        # as it is, and as it will be once a ping on its way is answered (`last_warm`): that one may be its last
        looks = idle, {**idle, "modified": now, "broken": None}
        if not any(next_ping(look, alone, row["last_use"], now)[1] in LEFT_COLD for look in looks):
            return False
    last, settings = max(noted, key=noted.get), state["settings"]
    word = word_patterns(settings, last) if last in FIELD_TEXTS else ()     # at `COLD_HELD` nothing was said
    return not given_turn(path, noted[last], settings, load_pings().get(key), word, noted[last] if word else None)


def end_old(running, state, now, whole=True):
    """The sessions a handover left running (`ends`), ended: stopped, and off CacheWarmer's lists (a ping
    would wake it). When it is idle and quiet `signal_idle_min`, and the owner has typed nothing into it since the
    handover (where he writes is his: then never, and said once). Not while the new session (`to`) is not running:
    the old log is then the only copy of what it knew (said once). The one row is read again right before the stop. A
    stop that fails is tried at the next check, 3 times in all. A successor that is away for over `KEPT` days is given
    up on, the note dropped; one that is back clears `held`. `whole`: the list has every row (none unreadable or
    recovering): a session that is in it is judged as now, one that is missing from a list that is not whole waits. A session that is not running any more loses its note;
    one that a stop had failed for (it may have timed out and still stopped) counts as ended."""
    sessions = {s["sessionId"]: s for s in running}
    for key, note in state["ends"].items():
        session = sessions.get(key)
        if not session and not whole:
            continue
        name, ended = session["name"] if session else key[:8], not session and note["tries"] > 0
        if session and note.get("held") and note["to"] in sessions:      # back: it is being ended again, and not pinged
            note.pop("held")
            _update(lambda fresh: fresh["ends"].get(key, {}).pop("held", None))
        if ended:
            log(f"handover: {name} ended")
        # from a millisecond before: a log cuts its times to that, and what came in the same moment may be the owner's
        since = moment(note["at"]) - timedelta(milliseconds=1)
        if session and written_since(session.get("file"), since, patterns_of(state["settings"])[0]):
            log(f"handover: {name} not ended: " + for_owner("{owner} wrote to it since the handover"))
        elif session and note["to"] not in sessions:
            if not whole:
                continue                 # it may be one of the rows that did not read
            if now - moment(note["at"]) > KEPT:
                log(f"handover: {name} given up: its successor did not come back")
            else:
                if not note.get("held"):
                    log(f"handover: {name} not ended: its successor is not running")
                    note["held"] = True
                    _update(lambda fresh: fresh["ends"].get(key, {}).update(held=True))
                continue
        elif session:
            if session["activity"] != "idle" or now - session["written"] < idle_for(state["settings"], "signal_idle_min"):
                continue
            try:                         # the list is as old as the check's start: another agent may have woken it since
                again = next((row for row in prime_rows(timeout=SEND_TIMEOUT) if row.get("sessionId") == key), None)
                if not again or is_busy(again):
                    continue
                done = prime("stop", key, timeout=SEND_TIMEOUT)
                ended = done.returncode == 0
                if not ended and (is_closed(done) or not_open()):
                    return
            except PrimeClosed:          # no try of a stop: looked at again once it is open
                return
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
                pass
            tries = note["tries"] + 1
            if ended or tries >= END_TRIES:
                log(f"handover: {name} " + ("ended" if ended else "given up: it would not stop"))
            else:
                log(f"handover: {name} not stopped (try {tries} of {END_TRIES}), tried again at the next check")
                _update(lambda fresh: fresh["ends"].get(key, {}).update(tries=tries))
                continue

        def forget(fresh):
            fresh["ends"].pop(key, None)
            if ended:
                _switch(fresh, key, True)
                fresh["changes"][key] = _noted("set off", AFTER_HANDOVER)
        _update(forget)


def used_again(session, state):
    """Whether a session that `end_old` switched off is one like any other again, so that this off is over: it is no longer
    handed over (`handed_on`). Not where the owner switched it off himself. `state`: with what is saved for leads, also
    while their tools are off."""
    key = session["sessionId"]
    change = state["changes"].get(key) or {}
    return (key in state["off"] and (change.get("what"), change.get("by")) == ("set off", AFTER_HANDOVER)
            and (state["owner_set"].get(key) or {}).get("on") is not False
            and bool(last_handover(state, key)) and not handed_on(state, key, session.get("file")))


def drop_over(state, sessions, now):
    """Forget what is over: the park of a session the owner has typed into, the off of one ended after its handover that is
    `used_again`, and the park and registration of one not running for 7 days. `sessions` are all the running ones. Writes
    only when there is something to write."""
    running = {s["sessionId"]: s for s in sessions}
    maps = [state[kind] for kind in SESSION_MAPS]
    parked, registered, goals, waits, handoff = maps
    woken = {key: at for key, at in parked.items() if key in running and not is_parked(running[key], state)}
    held = parked.keys() | registered.keys() | goals.keys() | waits.keys() | handoff.keys()
    own_off = set(state["off"]) - state["owner_set"].keys()         # CacheWarmer's own, pruned once gone for KEPT days
    kept = held                          # what is saved while the tools for leads are off has its time noted too
    whole = with_leads(state)
    if not lead_tools(state):
        kept = set().union(*(whole[kind] for kind in SESSION_MAPS))
    seen = {key: now.isoformat() for key in (kept | own_off) & running.keys()
            if key not in state["seen"] or now - moment(state["seen"][key]) >= SEEN_EVERY}
    gone = {}
    for key in held - running.keys():
        times = (state["seen"].get(key), parked.get(key), registered.get(key, {}).get("at"),
                 goals.get(key, {}).get("since"), waits.get(key, {}).get("at"), waits.get(key, {}).get("until"),
                 # `compact_begins` holds older ones than the `compact_began_at` beside it
                 *(at for field, at in handoff.get(key, {}).items() if field not in ("compact_begins", "compact_checks")),
                 *(one["at"] for one in handoff.get(key, {}).get("compact_checks", ())))
        if now - max(moment(at) for at in times if at) > KEPT:
            gone[key] = tuple(kind.get(key) for kind in maps)
    pruned = {key for key in own_off - running.keys()
              if (times := [at for at in (state["seen"].get(key), state["changes"].get(key, {}).get("at")) if at])
              and now - max(moment(at) for at in times) > KEPT}
    unpaused = {key: state["goals"][key]["paused"]["at"] for key in running
                if (state["goals"].get(key) or {}).get("paused") and not is_paused(running[key], state)}
    back = {key: whole["changes"][key] for key in running if used_again(running[key], whole)}
    if not (woken or seen or gone or unpaused or pruned or back):
        return
    ended, resumed, switched = [], [], []

    def forget(fresh):                   # an entry made anew since we read it stays
        for key, change in back.items():         # before the parks: the end of one takes the place of this entry
            if key in fresh["off"] and fresh["changes"].get(key) == change:
                _switch(fresh, key, False)
                fresh["changes"][key] = _noted("set on", "owner")
                switched.append(running[key]["name"])
        for key, at in woken.items():
            if fresh["parked"].get(key) == at:
                del fresh["parked"][key]
                fresh["changes"][key] = _noted("wake", "owner")
                ended.append(running[key]["name"])
        for key, at in unpaused.items():
            pause = (fresh["goals"].get(key) or {}).get("paused")
            if pause and pause["at"] == at:
                del fresh["goals"][key]["paused"]
                resumed.append(running[key]["name"])
        kinds = [fresh[kind] for kind in SESSION_MAPS]
        for key, was in gone.items():
            if tuple(kind.get(key) for kind in kinds) == was:
                keep_used(fresh, fresh["registered"].get(key) or {})
                for kind in kinds:
                    kind.pop(key, None)
        for key in pruned - fresh["owner_set"].keys():
            _switch(fresh, key, False)
        held = set().union(*kinds, fresh["off"])
        fresh["seen"] = {key: at for key, at in {**fresh["seen"], **seen}.items() if key in held}
        fresh["owner_park"] = {key: at for key, at in fresh["owner_park"].items() if fresh["parked"].get(key) == at}
        fresh["starts"] = {key: entry for key, entry in fresh["starts"].items()
                           if key in running or now - moment(entry["at"]) <= KEPT}
        fresh["changes"] = {key: value for key, value in fresh["changes"].items()
                            if key == "all" or key in held or key in fresh["off"] or now - moment(value["at"]) <= KEPT}
    _update(forget)
    for name in switched:
        log(f"change: set on {name} by {owner()}")
    for name in ended:
        log(f"change: wake {name} by {owner()}")
    for name in resumed:
        log(f"change: goal pause ended for {name} by {owner()}")


def pause(until_text, now=None, by=None):
    """Until HH:MM (the next time the clock reads it) or an ISO instant."""
    if re.fullmatch(r"\d{1,2}:\d{2}", until_text):
        until = next_time(until_text, now or local_now())
    else:
        until = moment(until_text)
    refusal = _change("all", "all", "pause", by,
                      lambda state, refused: None if refused else state.update(paused_until=until.isoformat()))
    if refusal:
        raise Refused(refusal)
    return until


def resume(by=None):
    refusal = _change("all", "all", "resume", by,
                      lambda state, refused: None if refused else state.update(paused_until=None))
    if refusal:
        raise Refused(refusal)


def _own(text):
    """(id, name, row when it is running) of the session a goal or a wait is for: the one named, or the Prime session
    this runs in."""
    text = text or os.environ.get("RLM_SESSION_ID")
    if not text:
        raise ValueError("no --id, and RLM_SESSION_ID is not set")
    return _target(text)[:3]


def _keep(what, text, by, kind, entry, unfit=None, again=None):
    """Set (`entry`) or drop (None) the goal or the wait of a session, as the session itself or the owner. `unfit`: why
    a session, by its row, cannot take it; None when it can. `again`: what to set, given the state. Returns its id and name."""
    key, name, session = _own(text)
    why = session and unfit and unfit(session)
    if why:
        raise Refused(_refused(what, name, author(by), why))

    def apply(state, refused):
        if refused:
            return
        if entry is None:
            state[kind].pop(key, None)
        else:
            state[kind][key] = again(state, key, entry) if again else entry
        if kind == "waits" and entry and key in state["goals"]:      # it knows what it is waiting for
            state["goals"][key].update(waited=entry["at"], count=0)
    refusal = _change(key, name, what, by, apply, session)
    if refusal:
        raise Refused(refusal)
    return key, name


def read_goal(path):
    """({number: the proof as written}, what the file lacks of its form). The form: a first line that names whose words
    and their date, `GOAL_MARK`, and numbered proofs after it, up to a blank line that follows another paragraph, an
    `Out of scope` or a heading."""
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError) as error:       # ValueError: not UTF-8, or a path with a null in it
        return {}, [f"a file that reads ({type(error).__name__})"]
    first = next((line for line in lines if line.strip()), "")
    lacks = [] if NAMED.match(first) and DATE.search(first) else [
        for_owner('a first line naming whose words and their date, as: {Owner}, 10 Dec: "<your words>"')]
    marks = [at for at, line in enumerate(lines) if line.strip(" \t*#_>") == GOAL_MARK]
    proofs, current, twice, ended, late, sub = {}, None, [], False, False, False
    for line in lines[marks[0] + 1:] if marks else ():
        found = NUMBERED.match(line)
        if found and found[1]:           # an indented number is a proof only when it is the next one, and no sub-list
            found = None if sub or int(found[2]) != max(proofs, default=0) + 1 else found     # is under way
            sub = found is None
        elif found or not line.strip():
            sub = False
        if re.match(r"\s*(out of scope|#)", line, re.IGNORECASE):
            break
        if ended:                        # the proofs ended: another one after a paragraph would be dropped unseen
            late = late or bool(found)
        elif found:
            number = int(found[2])
            current = None if number in proofs else number
            if current is None:
                twice.append(number)
            else:
                proofs[number] = found[3].strip()
        elif not line.strip():
            current = None
        elif current is None:
            ended = True
        else:
            proofs[current] += " " + line.strip()
    if not marks:
        lacks.append(f"the line '{GOAL_MARK}'")
    if not proofs and (marks or not any(NUMBERED.match(line) for line in lines)):
        lacks.append("at least one numbered proof after that line, as: 1. <a proof that can be checked>")
    lacks += [f"number {number} is used twice" for number in sorted(set(twice))]
    if late:
        lacks.append("a numbered line after the proofs ended: keep the proofs together")
    return proofs, lacks


def marked_of(goal, proofs):
    """The numbers of the proofs marked, as the file reads now: a mark of a proof whose words have changed is none."""
    return [number for number in sorted(proofs) if (goal.get("proofs") or {}).get(str(number), {}).get("text") == proofs[number]]


def contract_words(name, count, every, off=False, short=False):
    pings = (for_owner("no goal ping, as {owner}'s pace is off") if not every
             else "no goal ping on the 5-minute cache" if short
             else "no goal ping while it is switched off" if off
             else f"a ping every {every} minutes of quiet")
    return for_owner(CONTRACT, name=name, proofs=f"{count} proof{'' if count == 1 else 's'}", pings=pings)


def carries_contract(goal):
    """Whether `goal_words` of this goal is text A: one with proofs, due the contract, and a file that reads."""
    return bool(goal and "proofs" in goal and goal.get("contract_due") and not read_goal(goal["file"])[1])


def goal_words(goal, name, short=False):
    """What a goal ping or a wake says after its first words: text A for a carrier that has not read it, else text B;
    a goal set before the proofs says only what to do next. `short`: to a session on the 5-minute cache."""
    go_on = for_owner(GO_ON)
    if "proofs" not in goal:
        return go_on
    proofs, lacks = read_goal(goal["file"])
    if lacks:
        return f"The goal file no longer reads as a goal: fix it. {go_on}"
    if goal.get("contract_due"):
        head = ("Proofs as read: " + " ".join(f"{number}. {words}" for number, words in proofs.items())
                if len(proofs) <= 9 else f"{len(proofs)} proofs: read them in {goal['file']}.")
        return f"{head} " + " ".join(contract_words(name, len(proofs), goal["every"], short=short).splitlines())
    marked = marked_of(goal, proofs)
    stale = sorted(int(n) for n in goal["proofs"] if n.isdigit() and int(n) not in marked)
    changed = (f"Proof{'s' if len(stale) > 1 else ''} {', '.join(map(str, stale))} changed in the file: "
               f"{'their marks are' if len(stale) > 1 else 'its mark is'} dropped. " if stale else "")
    if len(marked) == len(proofs):
        return f"{changed}proofs marked {len(proofs)} of {len(proofs)}. All marked: run goal done."
    return (f"{changed}proofs marked {len(marked)} of {len(proofs)}, open "
            f"{' '.join(str(n) for n in proofs if n not in marked)}. {go_on}")


def drop_stale(goal):
    """Take from the goal the marks of proofs that read differently now. A file that does not read loses none."""
    if goal and goal.get("proofs"):
        proofs, lacks = read_goal(goal["file"])
        for key, mark in list(goal["proofs"].items()):
            if not lacks and not (key.isdigit() and proofs.get(int(key)) == mark.get("text")):
                del goal["proofs"][key]


def set_proof(text, number, where, by=None):
    """A proof of the goal's file is true on the real thing, and `where` it is proven: the session's claim, kept with
    the goal. Returns what the session is told."""
    where = printable(one_line(str(where or ""))).strip()[:200]
    key, name, _ = _own(text)
    goal = load_state()["goals"].get(key)
    if not goal:
        raise ValueError(f"{name} has no goal")
    if "proofs" not in goal:
        raise ValueError("this goal was set before proofs: set it again with goal <file>")
    proofs, lacks = read_goal(goal["file"])
    if lacks:
        raise ValueError("the goal file no longer reads as a goal: fix it first")
    number = int(number) if str(number).isdigit() else None
    if number not in proofs:
        raise ValueError(f"no proof {number or 'like that'} in the file now; its proofs are {', '.join(map(str, proofs))}")
    if not where:
        raise ValueError('goal proof needs where it is proven: goal proof <n> "<where>"')
    mark = {"where": where, "text": proofs[number], "at": local_now().isoformat()}

    def apply(state, refused):
        fresh = state["goals"].get(key)
        if not refused and fresh:
            fresh.setdefault("proofs", {})[str(number)] = mark
    refusal = _change(key, name, "goal proof", by, apply)
    if refusal:
        raise Refused(refusal)
    marked = marked_of({"proofs": {**goal["proofs"], str(number): mark}}, proofs)
    left = [n for n in proofs if n not in marked]
    return (f"proof {number} marked for {name}: proofs {len(marked)} of {len(proofs)}"
            + (f", open {' '.join(map(str, left))}." if left else ". All marked: run goal done."))


def not_a_lead(key):
    """Whether the session is a T3 worker or deeper than 0, by prime-agent's own list; False where it cannot be read."""
    try:
        row = next(row for row in prime_rows(timeout=SEND_TIMEOUT) if row.get("sessionId") == key)
    except Exception:
        return False
    first = row.get("firstMessage")
    return bool(row.get("rlmDepth")) or isinstance(first, str) and first.startswith(WORKER_OPENS)


def set_goal(file, every, text=None, by=None):
    """Keep the session at the goal in `file`: pinged to go on after `every` minutes of quiet. Returns its id and name, what to
    say when the owner's pace stands in the place of `every`, the proofs as read and the pace in force."""
    path = Path(file).resolve()
    if not path.is_file():
        raise ValueError(f"no such file: {file}")
    if every not in GOAL_EVERY:
        raise ValueError(f"--every {' or '.join(map(str, GOAL_EVERY))} is needed")
    own = text or os.environ.get("RLM_SESSION_ID")
    if own and not_a_lead(own):
        raise Refused(_refused("goal", own[:8], author(by), "only a lead holds a goal"))
    proofs, lacks = read_goal(path)
    if lacks:
        line = _refused("goal", _own(text)[1], author(by), "the file lacks " + "; ".join(lacks))
        raise Refused("\n".join([line, *(f"- {part}" for part in lacks), "The form:", for_owner(GOAL_FORM.rstrip())]))
    owner_sets, stays, now_every = is_owner(by), [], [every]

    def again(state, key, new):
        kept = _again(state["goals"].get(key), new)
        kept.setdefault("proofs", {})
        kept.pop("paused", None)
        if os.environ.get("RLM_SESSION_ID") == key:
            kept.pop("contract_due", None)         # it ran this: it was handed the contract
        else:
            kept["contract_due"] = True
        if key in state["owner_pace"]:
            if owner_sets:
                state["owner_pace"][key] = every
            elif state["owner_pace"][key] != every:
                kept["every"] = state["owner_pace"][key]
                stays.append(for_owner(f"{{Owner}}'s pace stays: {kept['every'] or 'off'}"))
        now_every[0] = kept["every"]
        return kept
    key, name = _keep("goal", text, by, "goals", {"file": str(path), "every": every, "since": local_now().isoformat()},
                 lambda session: "only a lead holds a goal" if session.get("thread")
                 else "a session on the 5-minute cache is never pinged" if cache_kind(session) == "5m" else None, again)
    return key, name, stays, proofs, now_every[0]


def _again(old, new):
    """The goal `new` over `old`: the same file keeps what was heard from the session."""
    if old and old["file"] == new["file"]:
        new = {**{field: old[field] for field in GOAL_ADDED if field in old}, **new}
    return new


def set_pace(every, text=None, by=None):
    """The owner's own pace for a session's goal pings, which outlives the goal, until he sets one again; None: no goal
    pings. One he sets again for a stuck lead starts it afresh."""
    key, name, _ = _own(text)
    if is_owner(by) and key not in load_state()["goals"]:
        raise ValueError(f"{name} has no goal")

    def apply(state, refused):
        goal = state["goals"].get(key)
        if refused or not goal:
            return
        state["owner_pace"][key] = goal["every"] = every
        if is_owner(by):
            goal.pop("paused", None)         # his word on the pace is his answer
        if every and goal.get("count", 0) >= STUCK_AT:
            goal["count"] = 0
    refusal = _change(key, name, f"goal pace {every or 'off'}", by, apply)
    if refusal:
        raise Refused(refusal)
    return name


def end_goal(text=None, by=None):
    """The goal ends. A lead's `goal done` is refused while a proof is unmarked; the owner's never is."""
    if not is_owner(by):
        key, name, _ = _own(text)
        goal = load_state()["goals"].get(key)
        if goal and "proofs" in goal:
            proofs, lacks = read_goal(goal["file"])
            left = [number for number in proofs if number not in marked_of(goal, proofs)]
            why = ("the goal file no longer reads as a goal: fix it first" if lacks else
                   f'proofs open: {", ".join(map(str, left))}. Mark each with goal proof <n> "<where>" once it is true '
                   "on the real thing" if left else None)
            if why:
                raise Refused(_refused("goal done", name, author(by), why))
    return _keep("goal done", text, by, "goals", None)


def pause_goal(text, words, by=None):
    """The goal waits for the owner: its pings stop and a wake is held; the keep-warm pings go on to the limit. Returns its
    id, its name and what the session is told."""
    words = printable(one_line(str(words or ""))).strip()
    if not words:
        raise ValueError('goal pause needs the question, the options and your default: goal pause "<question | options | default>"')
    if len(words) > 200:                     # the owner reads it on a row: cut short it would ask him half a question
        raise ValueError(f"goal pause takes 200 characters at most, yours has {len(words)}: only the question, the "
                         "options and your default; the rest belongs where you keep your records")
    key, name, session = _own(text)
    goal = load_state()["goals"].get(key)
    if not goal:
        raise ValueError(f"{name} has no goal")
    at = local_now().isoformat()

    def apply(state, refused):
        fresh = state["goals"].get(key)
        if refused or not fresh:
            return
        fresh["paused"] = {"text": words, "at": at, "by": owner() if is_owner(by) else author(by)}
        state["waits"].pop(key, None)            # it waits for the owner now, and for nothing else
    refusal = _change(key, name, "goal pause", by, apply, session)
    if refusal:
        raise Refused(refusal)
    proofs = read_goal(goal["file"])[0] if "proofs" in goal else {}
    left = [number for number in proofs if number not in marked_of(goal, proofs)]
    lines = [f"Goal paused for {name}: {words}"]
    if left:
        lines += ["Open proofs:", *(f"{number}. {proofs[number]}" for number in left),
                  for_owner("If any of these can move without {owner}, do it first and pause again.")]
    return key, name, lines + [for_owner(f"Goal pings have stopped, and {{owner}}'s message ends the pause. {KEPT_WARM}")]


def child_of(path, old):
    """Whether the log at `path` names the session `old` as its parent: a session handed off to is its child."""
    try:
        with open(path, "rb") as handle:
            parent = json.loads(handle.readline()).get("parentSession")
        return old in Path(str(parent).replace("\\", "/")).name
    except UNREAD:
        return False


def _not_on_owners_word(what, by):
    """Log that a new session was not begun without the owner's word; the words that say so."""
    log(f"change: {what} not begun by {author(by)}: " + for_owner("not on {owner}'s word"))
    return for_owner(MAXS_WORD_ONLY, program=program_path(True))


def begin_handoff(text=None, by=None, said_at=None):
    """The session says it starts handing off: what it spends from here on is its handoff's `closing`. Returns (its
    name, None); or (its name, the words that say why not), and nothing begins: one that does not pay (`_handoff_held`), or
    one without the owner's word, at any size. `said_at`: when he typed the words a lead quotes; those from before its last
    handover are used (`word_counts`)."""
    key, name, session = _own(text)
    if not is_owner(by) and os.environ.get("RLM_SESSION_ID") != key:
        raise Refused(_refused("handoff begin", name, author(by), for_owner(ITSELF_ONLY)))
    words = _handoff_held(session, key, by, said_at) if session else None
    if words:
        return name, words
    if not is_owner(by):
        return name, _not_on_owners_word(f"handoff begin {name}", by)
    if not owner_himself(by) and not word_counts(load_state(), key, said_at):
        return name, _not_on_owners_word(f"handoff begin {name}", by)
    _keep("handoff begin", text, by, "handoff", {"began_at": local_now().isoformat()},
          again=lambda state, key, new: {**{f: at for f, at in state["handoff"].get(key, {}).items()
                                            if f not in ("begin_held", "handoff_held")}, **new})
    return name, None


def _under_line(session, state, context):
    """Whether a session of this many tokens has not reached the size from which a new start or a compaction pays."""
    start = start_of(session, state)
    return not (worth_reborn(state["settings"], context, start)
                or not start and type(size := state["settings"].get("context_reborn")) is int
                and context >= size)           # no start known: the plain size decides


def _handoff_held(session, key, by, said_at):
    """The words of a handoff that does not pay, said to the session itself, also where it quotes the owner, until it quotes
    what he typed (at `said_at`) after they were first said; None where it is not held. Free, as in `_not_begun`: the owner
    himself, a size signal said, a lead at or over the line, a handoff that began already (`begin_holds`). A compaction begun is not:
    it says nothing about a new session. The note, `handoff_held`, is its own: `begin_held` is of `compact begin`."""
    if owner_himself(by) or os.environ.get("RLM_SESSION_ID") != key:
        return None
    state = load_state()
    entry, context = state["handoff"].get(key, {}), context_of(session.get("file"))
    if (not context or sizes_said(entry, session.get("file")) or begin_holds(session, state, local_now())
            or not _under_line(session, state, context)):
        return None
    if not noted_since(entry, session.get("file"), ("handoff_held",)):
        _update(lambda fresh: fresh["handoff"].setdefault(key, {}).update(handoff_held=local_now().isoformat()))
        log(f"change: handoff begin {session['name']} held back by session {key}: it saves nothing")
    elif is_owner(by) and said_at and moment(said_at) > moment(entry["handoff_held"]):
        return None                      # he was told, and has said it again
    return for_owner(HANDOFF_NOT_BEGUN, size=f"{context // 1000}k")


def _not_begun(session, key, by):
    """The words of a compaction that does not pay, said to the session itself at its first ask; None where it may begin.
    Free: the owner himself (the tray, a terminal: not `<owner> via <lead>`, a lead that quotes him is the session itself), a
    handoff or compaction that began already or a size signal said, a lead at or over the line. What was noted before the
    last compaction counts for nothing (`noted_since`)."""
    if owner_himself(by) or os.environ.get("RLM_SESSION_ID") != key:
        return None
    state = load_state()
    entry, context = state["handoff"].get(key, {}), context_of(session.get("file"))
    noted = noted_since(entry, session.get("file"), (*HANDOFF_TIMES, "compact_began_at", "begin_held"))
    if not context or set(noted) - {"begin_held"} or not _under_line(session, state, context):
        return None
    told = "begin_held" in noted
    if told and typed_after(session.get("file"), moment(entry["begin_held"]), newest=True):
        return None                      # the owner has typed since it was said: it begins as it always did
    if not told:
        _update(lambda fresh: fresh["handoff"].setdefault(key, {}).update(begin_held=local_now().isoformat()))
        log(f"change: compact begin {session['name']} held back by session {key}: it does not pay")
    return for_owner(NOT_BEGUN, size=f"{context // 1000}k")


def _compact_command(value, what):
    """(argv, None) of the setting `compact_<what>`, the audit `gate` or the `check` for lost facts, or (None, reason) when
    it cannot be run."""
    if isinstance(value, str):
        path = Path(value).expanduser()
        if not path.is_file():
            return None, f"{what} script not found: {path}"
        return ([sys.executable, str(path)] if path.suffix.lower() == ".py" else [str(path)]), None
    if isinstance(value, list) and all(isinstance(part, str) and part for part in value):
        head = Path(value[0]).expanduser()
        if head.suffix.lower() == ".py":
            if not head.is_file():
                return None, f"{what} script not found: {head}"
            return [sys.executable, str(head), *value[1:]], None
        return [str(head) if value[0].startswith("~") else value[0], *value[1:]], None
    return None, f"compact_{what} must be a path or command list"


def lost_facts(check, path, folder):
    """(what was said in the session and no record holds, the check's dollars or None) as the command of the setting
    `compact_check` answers. Raises when it did not work: that is never an empty list."""
    command, missing = _compact_command(check, "check")
    if missing:
        raise ValueError(missing)
    if not (path and folder):
        raise ValueError("the session's log or folder is not known")
    with tempfile.TemporaryFile() as errors:
        code, raw = bounded([*command, "--log", str(path), "--folder", folder], COMPACT_CHECK_TIMEOUT, errors)
        errors.seek(0)
        said = errors.read().decode("utf-8", errors="replace").strip().splitlines()
    if code is None:
        raise ValueError(f"it ran over {COMPACT_CHECK_TIMEOUT} seconds")
    if code:
        raise ValueError(f"exit {code}" + (f", {printable(said[-1])[:200]}" if said else ""))
    with contextlib.suppress(AttributeError, KeyError, RecursionError, TypeError, ValueError):
        answer = json.loads(raw.decode("utf-8"))
        facts, usd = answer["facts"], answer.get("usd")
        if isinstance(facts, list) and all(isinstance(fact, str) and fact.strip() for fact in facts):
            return [printable(one_line(fact)) for fact in facts], usd if _is_usd(usd) else None
    raise ValueError("its answer does not read")


def _is_usd(value):
    return type(value) in (int, float) and 0 <= value < float("inf")


def are_checks(value):
    """Whether this is what `begin_compact` keeps of its checks for lost facts; `usd` None: the check did not say."""
    return isinstance(value, list) and bool(value) and all(
        isinstance(one, dict) and one.keys() == {"at", "usd"} and _is_time(one["at"])
        and (one["usd"] is None or _is_usd(one["usd"])) for one in value)


def _was_checked(entry, path):
    """Whether a check for lost facts was made within `CHECK_HOLDS` and since the session's last compaction."""
    return any(local_now() - moment(one["at"]) < CHECK_HOLDS and noted_since(one, path, ("at",))
               for one in entry.get("compact_checks", ()))


def _compact_line(key, name, folder, state):
    """The one `compact.run("...")` line a `compact begin` that is let through prints from the session's registration."""
    parts = [f"session {name} ({key})"]
    if folder:
        parts.append(f"folder {folder.replace(chr(92), '/')}")
        root = Path(folder)
        if root.is_dir():
            paths = [rel for rel in names_in(state["settings"], "read_again") if (root / rel).is_file()]
            if paths:
                parts.append("read " + ", ".join(paths))
    goal = state["goals"].get(key)
    if goal:
        goal_path = str(goal["file"]).replace("\\", "/")
        parts.append(f"goal {goal_path}" + (" (paused)" if goal.get("paused") else ""))
    wait = state["waits"].get(key)
    if wait:
        items = [f"{kind}={str(wait[kind]).replace(chr(92), '/')}" for kind in ("until", "file", "thread") if wait.get(kind)]
        if wait.get("for"):
            items.append(f"for {one_line(wait['for'])}")
        if items:
            parts.append("wait " + " ".join(items))
    boot = (state["registered"].get(key) or {}).get("boot")
    if boot:
        parts.append(f"boot: {one_line(boot)}")
    prompt = "Keep: " + "; ".join(parts) + "."       # a path in it stays as it is, also with two spaces in a row
    return f"compact.run({json.dumps(prompt, ensure_ascii=False)})"


def begin_compact(text=None, by=None, checked=False, quote=None):
    """Check the size guard and, where one is set, the audit gate before in-place compaction, then, where the setting
    `compact_check` is set, what no record holds: facts found hold it until the lead says that it wrote them down
    (`checked`: no second check). `quote`: what a lead that carries the owner's word quoted. Returns (name, output, exit_code)."""
    key, name, session = _own(text)
    if not is_owner(by) and os.environ.get("RLM_SESSION_ID") != key:
        raise Refused(_refused("compact begin", name, author(by), for_owner(ITSELF_ONLY)))
    path, folder = (session.get("file"), session.get("folder")) if session else _saved(key)[1:]
    again = f"python {program_path(True)} compact begin"       # as whoever runs this one can run it
    whom = "" if os.environ.get("RLM_SESSION_ID") == key else f" --id {key} --by {shlex.quote(owner())}" + (
        f" --words {shlex.quote(one_line(quote))}" if quote else "")
    if checked and not _was_checked(load_state()["handoff"].get(key, {}), path):
        return name, ("Not begun: no check of this session in the last hour and since its last compaction. Run "
                      f"`{again}{whom}` and do what it answers."), 3
    words = _not_begun(session, key, by) if session else None
    if words:
        return name, words, 3
    state = load_state()
    gate = state["settings"].get("compact_gate")
    folder = (folder or "").removeprefix("\\\\?\\")
    if gate:
        command, missing = _compact_command(gate, "gate")
        if missing:
            return name, f"Not begun: {missing}", 2
        try:
            with contextlib.chdir(folder) if folder and Path(folder).is_dir() else contextlib.nullcontext():
                code, raw = bounded(command, COMPACT_GATE_TIMEOUT)
        except OSError as error:
            return name, f"Not begun: gate script could not run: {error}", 2
        if code is None:
            return name, f"Not begun: the gate script ran over {COMPACT_GATE_TIMEOUT} seconds. Run this command again.", 2
        if code != 0:
            detail = raw.decode("utf-8", errors="replace").strip()
            return name, (f"Not begun.\n{detail}" if detail else "Not begun."), 3
    check, failed = state["settings"].get("compact_check"), []
    if check and not checked:
        at = local_now().isoformat()         # before it reads the log: what is said from here on it may not have seen
        try:
            facts, usd = lost_facts(check, path, folder)
        except Exception as error:           # whatever it was, the gate alone decides then, where there is one
            decided = "the audit gate alone decided" if gate else "nothing was checked, as no audit gate is set"
            failed = [f"The check for lost facts did not work ({printable(' '.join(str(error).splitlines()))}): {decided}."]
        else:                                # beside what the entry holds: `begin_held` goes when it is begun
            then = f"within the hour, run `{again} --checked{whom}`"
            try:
                _update(lambda fresh: fresh["handoff"].setdefault(key, {}).setdefault("compact_checks", []).append(
                    {"at": at, "usd": usd}))
            except Exception as error:       # the facts are given only here: they are said all the same
                then = (f"run `{again}{whom}`, which checks once more, as this check could not be noted "
                        f"({type(error).__name__}),")
            if facts:
                return name, "\n".join([
                    "Not begun: this was said in the session and no record holds it:", *(f"- {fact}" for fact in facts),
                    "Write each into the record where it belongs (one that stands there after all needs nothing), then, "
                    f"{then} and do what it answers."]), 3
    _keep("compact begin", text, by, "handoff", {"compact_began_at": local_now().isoformat()},
          again=lambda state, key, new: {**{f: at for f, at in state["handoff"].get(key, {}).items() if f != "begin_held"},
                                         **keep_begun(state["handoff"].get(key, {})), **new})
    return name, "\n".join([*failed, _compact_line(key, name, folder, load_state())]), 0


def set_wait(until=None, file=None, thread=None, text=None, by=None, remote=False, why=None):
    """Wake the session when the time has come, the file is there or the T3 thread has ended, whichever is first.
    `remote`: the thread is on the second machine; `why`: what will have happened, which a time needs. Returns its id and name,
    and, for a lead at `context_reborn` or more whose wait is a far one (`far_wait`: it goes cold), the line to compact
    first. A wait that is kept warm says nothing about it."""
    if not (until or file or thread):
        raise ValueError("nothing to wait for: --until, --file or --thread")
    why = printable(one_line(str(why or ""))).strip()[:200]
    if until and not why:
        raise ValueError('wait --until needs --for "<what will have happened>", as: wait --until 17:00 --for '
                         '"the release job\'s result"')
    if thread and not THREAD_ID.fullmatch(thread):
        raise ValueError("not a thread id")
    if remote and not thread:
        raise ValueError("--remote goes with --thread")
    if remote and not load_state()["settings"]["host"]:
        raise ValueError("there is no second machine: the setting `host` is empty")
    if thread and (remote_thread_state if remote else thread_state)(thread) is None:
        where = f" on {other_machine()}" if remote else ""
        raise ValueError(f"T3{where} does not know thread {thread}, or cannot be read")
    if until:      # the minute it is means now, not tomorrow
        until = (next_time(until, local_now() - timedelta(minutes=1)) if re.fullmatch(r"\d{1,2}:\d{2}", until)
                 else moment(until)).isoformat()
    seen = []

    def unfit(session):
        seen.append(session)                 # it looks at the row too
        if is_paused(session, load_state()):
            return for_owner("this goal is paused for {owner}: his message ends the pause")

    key, name = _keep("wait", text, by, "waits", {"until": until, "file": str(Path(file).resolve()) if file else None,
                                             "thread": thread, "at": local_now().isoformat(),
                                             **({"remote": True} if remote else {}), **({"for": why} if why else {})},
                 unfit)
    state = load_state()
    if (owner_himself(by) or not seen or is_owner(by) and os.environ.get("RLM_SESSION_ID") != seen[0]["sessionId"]
            or not far_wait(seen[0], state, local_now())):
        return key, name, None
    what, words = cold_words(seen[0], state, "wait", local_now())
    if what in HAND_OFFS:
        note_cold(seen[0]["sessionId"], "wait")
    return key, name, words or None


def clear_wait(text=None, by=None):
    return _keep("wait clear", text, by, "waits", None)


# ---- the ping files --------------------------------------------------------------------------------------------

def _ping_record(entry):
    try:
        return bool(moment(entry["at"]) and moment(entry["since"]))
    except (KeyError, TypeError, ValueError):
        return False


def load_pings(repair=False):
    """Our own pings by session. Written only by `check`, so the window's writes cannot collide with it.
    What cannot be read is left out; `repair` (the check) also says so once and rewrites the file."""
    try:
        saved = json.loads((HOME / "pings.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except ValueError:
        saved = None
    good = {key: value for key, value in saved.items() if _ping_record(value)} if isinstance(saved, dict) else {}
    if repair and good != saved:
        log(f"pings.json unreadable in part or whole: kept {len(good)}")
        _write_json("pings.json", good)
    return good


def load_pending():
    """The window's changes that have not reached another machine yet. Written only by the tray."""
    try:
        saved = json.loads((HOME / "pending.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        log(f"pending.json unreadable: {type(error).__name__}")
        return {}
    return saved if isinstance(saved, dict) else {}


def save_pending(changes):
    _write_json("pending.json", changes)


def unchecked_minutes(now):
    """Minutes since a check last got through, or since the install if none has; None when neither is known."""
    for name in ("last_check", "cachewarmer.py"):
        try:
            return int((now.timestamp() - (HOME / name).stat().st_mtime) // 60)
        except FileNotFoundError:
            pass
    return None


# ---- the measurement -------------------------------------------------------------------------------------------

def calls_of(entry):
    """The tool calls a reply makes that can be matched with a result."""
    content = (entry.get("message") or {}).get("content")
    return [block for block in content if isinstance(block, dict) and block.get("type") == "toolCall"
            and block.get("id")] if isinstance(content, list) else []


def what_it_read(call):
    """What a tool call says it read: the first path in its arguments, else the tool and the first line it ran."""
    arguments = call.get("arguments")
    text = "\n".join(str(value) for value in arguments.values() if isinstance(value, str)) if isinstance(
        arguments, dict) else str(arguments or "")
    text = "\n".join(line for line in text.splitlines() if "PRIME_AGENT_BASH_SHELL" not in line)    # every lead's first line
    found = PATH.search(text[:2000])
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return (re.sub(r"[\\/]+", "/", found[0]).rstrip(".:;") if found else f"{call.get('name', 'tool')}: {line}")[:120]


def note_result(mark, message):
    """A tool result of a session's start: the characters it brought in, and the five largest with what they were."""
    start = mark.get("start") or {}
    calls = start.get("calls")
    if not calls or message.get("toolCallId") not in calls:
        return
    what = calls.pop(message["toolCallId"])
    content = message.get("content")
    chars = sum(len(str(block.get("text", ""))) for block in content if isinstance(block, dict)) if isinstance(
        content, list) else len(str(content or ""))
    start["chars"] = start.get("chars", 0) + chars
    largest = sorted([*start.get("largest", []), [chars, what]], key=lambda item: -item[0])[:5]
    start["largest"] = largest
    if start["done"] and not calls:
        del start["calls"]


def note_compaction(mark, entry):
    """A `compaction` entry of a session's log, once: a log that was read again gives nothing twice."""
    at, before = moment(entry["timestamp"].replace("Z", "+00:00")).isoformat(), entry.get("tokensBefore")
    noted = mark.setdefault("compactions", [])
    if all(one["at"] != at for one in noted):
        noted.append({"at": at, "before": before if type(before) is int else None, "text_at": None})


def broken_by(entry, model):
    """Why a session's cache is gone after this line of its log, whatever the clock says: `restarted` (its worker was started
    again), `compacted`, `other model` (a change to another than `model`, which its last request ran on; None: not known);
    None: the line breaks nothing. Before the first request there is nothing to break: that is for the caller to know."""
    kind, status, chosen = entry.get("type"), entry.get("state"), entry.get("modelId")
    if kind == "session_state" and isinstance(status, dict) and status.get("status") == "active":
        return "restarted"
    if kind == "compaction":
        return "compacted"
    return "other model" if kind == "model_change" and model and _is_model(chosen) and chosen != model else None


def note_break(mark, entry):
    """Keep in `mark` what broke the cache since the session's last request: {why: when}. A model taken back before any
    request broke nothing. A compaction is in the mark already (`note_compaction`) and is not kept twice."""
    if "first" not in mark:              # no request yet
        return
    why = broken_by(entry, mark.get("model"))
    if why and why != "compacted":
        at = moment(entry["timestamp"].replace("Z", "+00:00")).isoformat()
        mark.setdefault("breaks", {}).setdefault(why, at)
    elif entry["type"] == "model_change" and entry.get("modelId") == mark.get("model"):
        mark.get("breaks", {}).pop("other model", None)


def first_break(mark, at):
    """(why, when) of the first break of the cache between the session's last request and the one at `at`; None: none."""
    if "first" not in mark:              # it is the log's first request
        return None
    found = list(mark.get("breaks", {}).items())
    for one in reversed(mark.get("compactions", ())):
        if "context_after" in one:       # answered: it and those before it are older than the last request
            break
        found.append(("compacted", one["at"]))
    return min((one for one in found if moment(one[1]) <= moment(at)), key=lambda one: moment(one[1]), default=None)


def opener(kind, text, goal_words=()):
    """What a message makes of the turn it opens, by its `classify` (`kind`): `ping`, a keep-warm ping, also one that carries
    a signal; `ours`, only words of ours (a size signal, the words after a compaction, the stuck line); `real`, whatever
    gives the session work. A goal ping or a wake is real wherever it stands in the message: a signal may go before it
    (`deliver`). `goal_words`: how one begins in the words of the setting `goal_text`."""
    if kind in ("ping", "told"):
        return "ping"
    return "ours" if kind == "goal" and not any(p.search(text) for p in (GIVES_WORK, *goal_words)) else "real"


def note_reply(mark, role):
    """Keep in `mark` what a reply, or a request that `failed`, makes of the turn under way, for `passed_over`."""
    if role == "failed":
        mark["failed"] = True
        return
    mark.pop("failed", None)
    if role == "work":
        mark["replied"] = True
    else:
        mark.pop("replied", None)


def passed_over(mark, role):
    """Whether a message (`is_message`) changes nothing: one that nobody wrote (a heartbeat, a command that ended, the
    session's own /goal), into a turn at work that has replied and whose last request did not fail. One that comes before
    the turn's first reply is answered with what opened it, and counts."""
    return role not in ("user", "agent") and bool(mark.get("replied")) and not mark.get("failed")


def end_turn(mark):
    """A session's worker was started again: the turn it was in is over, and the next message opens one."""
    mark.pop("turn", None)
    mark.pop("replied", None)


def note_message(mark, entry, role, text, patterns, goal_words=(), sent=None):
    """The one rule of which message opens a turn, kept in `mark` as `measure_line` has it (`pending`, `failed`, `turn`,
    `replied`, `opened`, `asked_at`), for a message of the log that is not `passed_over` and what `said` gives of it. `sent`:
    which ping of ours it is, `ping` or `goal`, where that is known without its words. Returns whether it opened a new one."""
    mark["pending"] = sent or (classify(text, *patterns) if role in ("user", "agent") else None)
    at = moment(entry["timestamp"].replace("Z", "+00:00")).isoformat()
    by = "real" if sent == "goal" else opener(mark["pending"], text, goal_words)
    running = not mark.pop("failed", None) and mark.get("turn")
    if not running or by == "real" != mark.get("opened", "real"):
        mark.update(opened=by, asked_at=at)
    if not running:
        mark.pop("replied", None)
    mark["turn"] = running or at
    return not running


def compacts_on(first):
    """The model that Prime's setting `auxiliaryModel` (`provider/model`) names for compactions, for the session whose log
    begins with the line `first`: of its own folder, else of the user; None: neither names one. The settings are only read."""
    folders = [os.path.expanduser(os.environ.get("PRIME_AGENT_CODING_AGENT_DIR") or "~/.prime/agent")]
    with contextlib.suppress(AttributeError, TypeError, ValueError):
        cwd = json.loads(first).get("cwd")
        if os.path.isabs(cwd):
            folders.insert(0, Path(cwd, ".prime/agent"))
    for folder in folders:
        named = load_kept(Path(folder, "settings.json")).get("auxiliaryModel")
        if model := named.partition("/")[2].strip() if isinstance(named, str) else "":
            return model
    return None


def measure_line(key, entry, mark, patterns, goal_words=(), whose=OWNER, auxiliary=None):
    """The step a log line is (one request with its usage), or None. `mark` keeps what the next lines need: which of
    our messages is being answered, when the turn under way opened (`turn`: any message after a reply that called no
    tool or after its worker was started again opens one; `failed`: its last request did, so that a message after it opens
    another; `replied`: it has, and is at work: `passed_over`), what opened it and when that came (`opened`, `asked_at`: a real
    message into a turn that was not real makes it so) and the replies up to the session's first answer (`start`); each compaction (`compactions`), with when the first reply with text came after it; and
    the model of the last request and what broke its cache since (`model`, `breaks`): the step of the next one carries the
    first break as `broken`, (why, when), which `note_wakes` takes off. A request that failed and used no cache
    (as `answered_at` has it) is a step like any other, with `failed`: it leaves the model, the breaks and the
    compactions as they were, and `lapses`, `kept_replies` and `note_wakes` pass over it.
    `whose`: the owner's name, as `asked` has it. `auxiliary`: gives what `compacts_on` says of this log, asked only for
    a compaction; without it, or where it names none, a compaction is on the model of the last request."""
    kind = entry["type"]
    role, text = said(entry)
    if entry.get("customType") in BOOKKEEPING and not is_message(entry, role):
        return None
    note_break(mark, entry)
    if broken_by(entry, None) == "restarted":
        end_turn(mark)
        return None
    if role == "toolResult":
        note_result(mark, entry["message"])
        return None
    if is_message(entry, role):
        if not passed_over(mark, role):
            note_message(mark, entry, role, text, patterns, goal_words)
        return None
    if kind == "compaction":             # noted before its usage is looked at: it may have none
        note_compaction(mark, entry)
    aside = kind in ("compaction", "branch_summary") or entry.get("customType") == "model_usage"
    if not aside and role not in ("assistant", "work", "failed"):
        return None
    if not aside:
        note_reply(mark, role)
    holder = entry.get("data") or entry.get("message") or entry
    usage = holder["usage"]
    read, written, out = (int(usage.get(part) or 0) for part in ("cacheRead", "cacheWrite", "output"))
    prompt = int(usage.get("input") or 0) + read + written
    if not prompt + out:                 # a request that failed: the message is still to be answered
        if role == "assistant":          # broken off before it counted anything: its turn is over all the same
            mark["turn"] = None
        return None
    usd = float((usage.get("cost") or {}).get("total") or 0)
    at = moment(entry["timestamp"].replace("Z", "+00:00")).isoformat()
    step = {"id": key, "at": at, "kind": "work", "context": None, "read": read, "written": written, "out": out,
            "usd": usd, "cache": written and write_kind(usage) or None, "turn": mark.get("turn") or at}
    if aside:                            # a compaction or refine request: work, and no part of the context
        model = (auxiliary and auxiliary() or mark.get("model")) if kind == "compaction" else holder.get("modelId")
        return {**step, "model": model if _is_model(model) else None}
    pending, mark["pending"] = mark.get("pending"), mark.get("pending") if role == "failed" else None
    answered_ping = pending == "ping" or pending == "told" and role != "work"         # a signal acted on is work
    if answered_ping:                    # a ping that found the cache gone is a `rebuild` below: the day's line still counts it
        step["by_ping"] = True
    step["kind"] = ("rebuild" if prompt > BIG_PROMPT and written * 2 > prompt else "ping" if answered_ping
                    else "wait" if pending == "goal" and role == "assistant" and asked(text, whose) else "work")
    step["context"] = prompt
    # null where the log does not say: a reply's line without the keys is of an older version (`saved_on`)
    model = entry["message"].get("model")
    step.update(read_price=price(usage, "cacheRead"), model=model if _is_model(model) else None,
                write_price=price(usage, "cacheWrite") if write_kind(usage) == "1h" else None,
                opened=mark.get("opened", "real"), asked_at=mark.get("asked_at") or step["turn"])
    unanswered = role == "failed" and not (read or written)
    if unanswered:
        step["failed"] = True
    else:
        mark.pop("model", None)
        if step["model"]:
            mark["model"] = step["model"]
        if broke := first_break(mark, at):
            step["broken"] = broke
        mark.pop("breaks", None)
    mark["cache"] = written and step["cache"] or mark.get("cache")
    step["cache"] = mark["cache"] if written else None
    mark["turn"] = step["turn"] if role != "assistant" else None
    mark.setdefault("first", at)
    last = (mark.get("compactions") or [None])[-1]
    if last and not unanswered and moment(at) > moment(last["at"]):
        last.setdefault("context_after", prompt)
        if text and role != "failed" and not answered_ping and not last["text_at"]:
            last["text_at"] = at
    start = mark.setdefault("start", {"steps": 0, "usd": 0.0, "context_after": 0, "done": False,
                                      "read_tokens": 0, "written_tokens": 0})
    if not start["done"] and step["kind"] != "ping":
        start.update(steps=start["steps"] + 1, usd=start["usd"] + usd, context_after=prompt)
        if "read_tokens" in start:       # one that began before these were kept has no count
            start.update(read_tokens=start["read_tokens"] + read, written_tokens=start["written_tokens"] + written)
            for call in calls_of(entry):
                start.setdefault("calls", {})[call["id"]] = what_it_read(call)
        start["done"] = bool(role == "assistant" and text) or start["steps"] >= START_STEPS
    return step


def read_log(key, mark, patterns, ours=None, goal_words=(), whose=OWNER):
    """The steps a session's log has gained since the last read, whose end `mark` keeps. A file that shrank or whose
    first line changed is read again from its start. `ours` is given (id, at) of each reply to a message of ours.
    `goal_words`: as `opener` has it; `whose`: as `asked` has it."""
    found = []
    try:
        with open(mark["file"], "rb") as handle:
            first = handle.readline()
            if not first.endswith(b"\n"):
                return found
            head = hashlib.sha1(first).hexdigest()
            if mark.get("head") != head or handle.seek(0, os.SEEK_END) < mark["offset"]:
                for field in ("pending", "cache", "first", "turn", "replied", "opened", "asked_at", "start", "model", "breaks"):
                    mark.pop(field, None)
                mark.update(head=head, offset=0)
            handle.seek(mark["offset"])
            auxiliary = functools.cache(lambda: compacts_on(first))
            for line in handle:
                if not line.endswith(b"\n"):
                    break                # still being written
                mark["offset"] += len(line)
                pending = mark.get("pending")
                try:
                    step = measure_line(key, json.loads(line), mark, patterns, goal_words, whose, auxiliary)
                except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
                    continue
                if step:
                    found.append(step)
                    if ours is not None and pending and step["context"] is not None:
                        ours.add((key, step["at"]))
    except (OSError, KeyError, TypeError):
        pass
    return found


def load_kept(name):
    """One of the measurement's own files, or by its whole path a file of Prime's settings; {} when there is none or it
    does not read."""
    try:
        saved = json.loads((HOME / name).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def day_file(date, steps=False):
    return HOME / "daily" / f"{date}{'.steps.jsonl' if steps else '.json'}"


def load_steps(date):
    """The steps of one day, oldest first, each once."""
    found = {}
    with contextlib.suppress(OSError):
        for line in day_file(date, True).read_text(encoding="utf-8", errors="replace").splitlines():
            with contextlib.suppress(KeyError, TypeError, ValueError):
                step = json.loads(line)
                if moment(step["at"]):
                    found[step["id"], step["at"]] = step
    return sorted(found.values(), key=lambda step: moment(step["at"]))


def save_steps(steps, oldest):
    """Add each step to its day's file, unless it is there: a log that was read again gives nothing twice. One for a
    day whose totals are written already is marked `late`: they stay as they are."""
    days = {}
    for step in steps:
        days.setdefault(step["at"][:10], []).append(step)
    for date, new in days.items():
        if date < oldest:
            continue
        have = {(step["id"], step["at"]) for step in load_steps(date)}
        late = {"late": True} if day_file(date).exists() else {}
        lines = [json.dumps({**step, **late}) + "\n" for step in new if (step["id"], step["at"]) not in have]
        with _locked(), day_file(date, True).open("a+b") as handle:      # `note_steps` writes the file anew
            if handle.seek(0, os.SEEK_END):
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":             # a line a check died on: not joined to the next
                    lines.insert(0, "\n")
            handle.write("".join(lines).encode("utf-8"))


def kept_steps(first="", last="9999-12-31", read=None):
    """{session id: its steps in every day's file that is kept, from the day `first` up to `last` where given, oldest
    first}. `read`: `load_steps`, or one that keeps what it has read."""
    own, read = {}, read or load_steps
    for path in (HOME / "daily").glob("*.steps.jsonl"):
        date = path.name.removesuffix(".steps.jsonl")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) and first <= date <= last:
            for step in read(date):
                own.setdefault(step["id"], []).append(step)
    return {key: sorted(mine, key=lambda step: moment(step["at"])) for key, mine in own.items()}


def kept_replies():
    """{session id: its replies in every day's file that is kept, oldest first}; a request that `failed` is none."""
    return {key: mine for key, steps in kept_steps().items()
            if (mine := [step for step in steps if step.get("context") is not None and not step.get("failed")])}


def lapses(replies):
    """When the cache each of a session's replies left lapses: its `at` and the life its last cache write gave it (as
    `stretches` has it). A request that `failed` left none: it has the lapse of the one before it."""
    life, found = next((step["cache"] for step in replies if step.get("cache")), "1h"), []
    for step in replies:
        life = step.get("cache") or life
        found.append(found[-1] if found and step.get("failed")
                     else moment(step["at"]) + timedelta(minutes=CACHE_MINUTES[life]))
    return found


def switched_on(names, change, switch, since):
    """When a session was first switched on after `since` (the last measurement), as cachewarmer.log says: the state keeps
    only the latest change, which may be a second switch or the lead registering itself. `names`: what the log may call it.
    `switch`: the owner's latest, whose time the state has to the microsecond, as the latest change's. None: it was not. A latest change (`change`) that is a switch on and not found there raises LookupError: the log does
    not reach back, and one before it may be missing too."""
    ways = ("set on", "register warm")
    last = moment(change["at"]) if change.get("what") in ways and _is_time(change.get("at")) else None
    exact = [last, moment(switch["at"]) if switch.get("on") and _is_time(switch.get("at")) else None]
    times, found = [], not last or last <= since
    for name in ("cachewarmer.log.1", "cachewarmer.log"):
        with contextlib.suppress(OSError):
            for line in (HOME / name).read_text(encoding="utf-8", errors="replace").splitlines():
                stamp, what = line[:19], next((way for way in ways if line[20:].startswith(f"change: {way} ")), None)
                if not (what and _is_time(stamp) and any(line[20:].startswith(f"change: {what} {one} by ") for one in names)):
                    continue
                at = moment(stamp)               # to the second, and written just after the change
                at = next((one for one in exact if one and -timedelta(seconds=1) < at - one < timedelta(seconds=2)), at)
                found = found or at == last
                if at >= since.replace(microsecond=0):
                    times.append(at)
    if not found:
        raise LookupError
    return min(times, default=None)


def held_when(session, path, names, state, now, newest, times):
    """(`off` or `parked`, a test of whether a reply newly read came while the session was so, by its time); (None, None):
    nothing sure is known. It is so now: since the latest time the state has. It was at the last measurement (`held` on
    `newest`, the last line before): until it was switched on, and a park until the owner typed; the reply to him, the first of
    the new ones (`times`) after his message, is the last that counts."""
    key = session["sessionId"]
    change, handed = state["changes"].get(key) or {}, state["registered"].get(key, {}).get("handed_from") or {}
    word = held(session, state, now)
    if word in ("off", "parked"):
        since = max((moment(at) for at in (change.get("at"), state["parked"].get(key), handed.get("at")) if _is_time(at)),
                    default=None)
        return word, lambda at: not since or at > since
    was, measured = (newest or {}).get("held"), load_kept("state/current.json").get("at")
    if not was or not _is_time(measured):
        return None, None
    try:
        on = switched_on(names, change, state["owner_set"].get(key) or {}, moment(measured))
    except LookupError:
        return None, None
    seen = moment(newest["at"])
    typed_at = typed_after(path, seen) if was == "parked" else None
    if not (on or typed_at):
        return None, None
    answer = typed_at and min((at for at in times if at >= typed_at), default=typed_at)
    return was, lambda at: at > seen and not (on and at >= on) and not (answer and at > answer)


def note_wakes(steps, replies, ours, leads, state, now):
    """Put on the new lines, before they are saved, `cold` (why the cache a rebuild wrote again was gone) and `woken` (this
    reply is a wake of an Off or parked session: by an agent, a job or the owner, not by a message of `ours`). `replies`, those
    of the files, gets the new ones too. `leads`: {id: (its row, its log, its names)}. A rebuild is `restarted`, `compacted` or
    `other model` where that broke the cache (`broken_by`; the first since the reply before counts) while it still lived by the
    clock, however late the rebuild came; a reply on another model with no line that says so is a change at that moment. Where the
    cache had lapsed before the break, or is the 5-minute one and lapsed since, the reason is what a check noted (`unwarmed`)."""
    new, broken = {}, {(step["id"], step["at"]): step.pop("broken") for step in steps if "broken" in step}
    for step in steps:
        if step["context"] is not None and not step.get("failed"):
            new.setdefault(step["id"], []).append(step)
    for key, mine in new.items():
        old = replies.get(key, [])
        have = {step["at"] for step in old}
        mine = {step["at"]: step for step in mine if step["at"] not in have}
        every = replies[key] = sorted([*old, *mine.values()], key=lambda step: moment(step["at"]))
        word, so = held_when(*leads[key], state, now, old[-1] if old else None, [moment(at) for at in mine])
        before = lapse = None
        for step, ends in zip(every, lapses(every)):
            if step["at"] in mine:
                at = moment(step["at"])
                gone = bool(before) and at >= lapse
                if step["kind"] == "rebuild":
                    other = before and step["model"] and before.get("model") not in (None, step["model"])
                    why, when = broken.get((key, step["at"])) or ("other model" if other else None, step["at"])
                    # a 5-minute cache goes by itself, mostly before a check has noted why
                    short = gone and lapse - moment(before["at"]) == timedelta(minutes=CACHE_MINUTES["5m"])
                    broke = why and before and moment(before["at"]) <= moment(when) < lapse and not short
                    step["cold"] = (why if broke else gone and before.get("unwarmed")
                                    or (SHORT_CACHE if short else "unknown"))
                opens = not before or before.get("turn") != step["turn"] or step["kind"] == "rebuild" and gone
                if word and opens and (key, step["at"]) not in ours and so(at):
                    step["woken"] = word
            before, lapse = step, ends


def unwarmed_since(session, state, since, reason):
    """When the reason a session is not kept warm began; None: not known, or it always held. A turn, and a pause whose time
    is not known, may have begun only now: they count where a check noted them while the cache lived."""
    key = session["sessionId"]
    if reason == "off":                  # one a handover copied has the old session's time: it began with that
        change, handed = state["changes"].get(key) or {}, state["registered"].get(key, {}).get("handed_from") or {}
        own = change.get("what") in ("set off", "register off")
        return max((moment(at) for at in (change.get("at"), handed.get("at")) if own and _is_time(at)), default=None)
    if reason == "parked":
        return moment(state["parked"][key])
    if reason == FAR:
        return moment(state["waits"][key]["at"])
    if reason in ("paused", "busy"):
        change = state["changes"].get("all") or {}
        known = reason == "paused" and change.get("what") == "pause" and _is_time(change.get("at"))
        return moment(change["at"]) if known else local_now()
    return None if session.get("left_cold") or reason == SHORT_CACHE else since + limit_of(session, state)


def note_unwarmed(keys, replies, leads, state, now):
    """Keep on the line of each lead's newest reply what its next wake removes: `unwarmed`, why the cache goes, settled
    when it lapses; and `held`, whether the lead is Off or parked now. One not running is looked at for these two only."""
    pings, notes = load_pings(), {}
    for key in keys:
        if not replies.get(key):
            continue
        last, lapse = replies[key][-1], lapses(replies[key])[-1]
        (session, path, _), since = leads[key], None
        running = "written" in session
        if running:
            # a break is not noted: the rebuild's own line has it (`note_wakes`), and one after the lapse changes nothing
            session = {**session, "broken": None}
            if moment(last["at"]) > session["written"]:          # it came after the sessions were listed
                session = {**session, "modified": moment(last["at"])}
                session["last_use"] = last_use(path, state["settings"], pings.get(key), session["modified"])
                session["left_cold"] = session.get("left_cold") and left_cold(
                    path, state["handoff"].get(key, {}), state["settings"], pings.get(key))
            since = session["last_use"]
            reason = why_not(session, state, since, now)
        else:
            reason = held(session, state, now)
        busy = reason == "busy"
        if reason in ("paused", "busy") and (cache_kind(session) == "5m" or lapse - moment(last["at"])
                                             == timedelta(minutes=CACHE_MINUTES["5m"])):
            reason = SHORT_CACHE         # it is never pinged: the pause or the turn changed nothing
        why, was = UNWARMED.get(reason), last.get("unwarmed")
        if now < lapse:                  # `cold` comes minutes before the lapse, too late for a ping: what was noted is why
            why = was or why if busy or reason == "cold" else why
        elif was or why and (began := unwarmed_since(session, state, since, reason)) and began >= lapse:
            why = was
        word = reason if reason in ("off", "parked") else None
        # the owner typed and his reply is still to come: that one counts (`held_when`). It is at work on it, or the park is still
        # in the state: he typed after the sessions were listed
        if (not word and running and last.get("held") == "parked" and typed_after(path, moment(last["at"]))
                and (key in state["parked"] or session.get("activity", "idle") != "idle"
                     and (state["changes"].get(key) or {}).get("what") not in ("set on", "register warm"))):
            word = "parked"
        if (why, word) != (was, last.get("held")):
            notes.setdefault(last["at"][:10], {})[key, last["at"]] = {"unwarmed": why, "held": word}
    for date, noted in notes.items():
        note_steps(date, noted)


def note_steps(date, notes):
    """Write keys of some lines of a day's file of steps anew; None takes one away. All else in the file stays as it is."""
    path = day_file(date, True)
    with _locked():
        try:
            lines = path.read_bytes().split(b"\n")
        except FileNotFoundError:        # a day no longer kept
            return
        for number, line in enumerate(lines):
            with contextlib.suppress(KeyError, TypeError, ValueError):
                step = json.loads(line)
                noted = {**step, **notes[step["id"], step["at"]]}
                lines[number] = json.dumps({field: value for field, value in noted.items()
                                            if value is not None or field not in ("unwarmed", "held")}).encode("utf-8")
        temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temp.write_bytes(b"\n".join(lines))
        replace_retrying(temp, path)


def woken_lately(now):
    """{session id: how often it was woken while Off or parked in the last 24 hours, and what the first reply of each
    wake cost}, for those that were."""
    since, found = now - timedelta(hours=24), {}
    for date in sorted({since.date().isoformat(), now.date().isoformat()}):
        for step in load_steps(date):
            if step.get("woken") and moment(step["at"]) > since:
                mine = found.setdefault(step["id"], {"count": 0, "usd": 0})
                mine.update(count=mine["count"] + 1, usd=round(mine["usd"] + step["usd"], 6))
    return found


def block(steps):
    """What some steps come to: how many of each kind, their tokens and what they would have cost."""
    count = dict.fromkeys(STEP_KINDS.values(), 0)
    tokens = dict.fromkeys(("read", "written_5m", "written_1h", "out"), 0)
    usd = dict.fromkeys(("total", "work", "wait", "rebuild", "ping"), 0.0)
    for step in steps:
        if step["context"] is not None:                  # a compaction or refine request is no step of the session's
            count[STEP_KINDS[step["kind"]]] += 1
        tokens["read"] += step["read"]
        tokens["written_5m" if step["cache"] == "5m" else "written_1h"] += step["written"]
        tokens["out"] += step["out"]
        usd[step["kind"]] += step["usd"]
        usd["total"] += step["usd"]
    return {"steps": sum(count.values()), **count, "tokens": tokens,
            "usd_equiv": {kind: round(value, 6) for kind, value in usd.items()}}


def saved_from(date):
    """The first day whose steps `saved_on` reads for `date`: 5 days before it, or 2 more than `limit_hours` spans where
    that is more. A run of pings ends at that limit or before it, and no file is kept longer than `STEPS_KEPT`."""
    back = max(5, math.ceil(load_state()["settings"]["limit_hours"] / 24) + 2)
    return (datetime.fromisoformat(date).date() - timedelta(days=min(back, STEPS_KEPT.days))).isoformat()


def saved_on(date, kept=None):
    """{session id: the dollars, in whole cents, that keeping it warm saved on `date`; below 0: lost}, of each that has a
    step that day or whose pings were settled then; None: a reply of that day is of an older version. The first reply to a
    real message (`opener`) after a run of keep-warm pings saved what it read from the cache at the price of a 1-hour write
    less that of a read, where the message came an hour or more after the last real use, less what the pings were billed;
    all of it counts on the day of that reply. A run whose cache lapsed first is minus its cost on the day it did: no real
    message came before that, or its reply is of a later day, when the file of the day of the lapse held the run already.
    One whose cache still lives is not counted yet. Other replies in a turn that is not real only renew the cache,
    and a request that `failed` is no reply: only what a ping's cost counts.
    `kept`: `kept_steps(saved_from(date), date)`, when already read."""
    kept, found = kept_steps(saved_from(date), date) if kept is None else kept, {}
    replies = {key: [step for step in steps if step.get("context") is not None] for key, steps in kept.items()}
    if any(step["at"][:10] == date and not {"opened", "asked_at", "write_price"} <= step.keys()
           for mine in replies.values() for step in mine):
        return None
    for key, mine in replies.items():
        settled, writes = [], {}                                 # what counts on `date`; the last write price by model
        used = lapse = run = None                                # the last real use; what the pings not settled yet cost
        for step, ends in zip(mine, lapses(mine)):
            at, model = moment(step["at"]), step.get("model")
            writes[model] = step.get("write_price") or writes.get(model)
            is_ping = step["kind"] == "ping" or step.get("by_ping")
            real = not is_ping and step.get("opened", "real") == "real"
            asked_at = moment(step.get("asked_at") or step.get("turn") or step["at"]) if real else at
            if run is not None and (asked_at >= lapse or at.date() > lapse.date()):
                settled += [-run] if lapse.date().isoformat() == date else []
                run = None
            if is_ping:
                run = (run or 0) + step["usd"]
            elif real and not step.get("failed"):
                if run is not None and step["at"][:10] == date:
                    prices = step.get("read_price"), writes[model]
                    away = used is not None and asked_at - used >= timedelta(minutes=CACHE_MINUTES["1h"])
                    settled.append((step["read"] * (prices[1] - prices[0]) if away and all(prices) else 0) - run)
                used, run = at, None
            lapse = max(ends, at)        # a ping that failed after the lapse counts on its own day
        if run is not None and lapse <= local_now() and lapse.date().isoformat() == date:
            settled.append(-run)
        if settled or any(step["at"][:10] == date for step in kept[key]):
            found[key] = round(sum(settled), 2) + 0.0            # no -0.0
    return found


def saved_sum(saved):
    """The sum of `saved_on`: of the cents each session shows."""
    return round(sum(saved.values()), 2) + 0.0


def day_saved(date):
    """What warming saved on a day that is over, in all: its file's number, or where it has no file (a day without work)
    what `saved_on` works out; None: it has none."""
    if day_file(date).exists():
        return (load_kept(f"daily/{date}.json").get("total") or {}).get("saved")
    found = saved_on(date)
    return None if found is None else saved_sum(found)


def over_known(date, now):
    """Whether the number of a day that is over can be told. A day without work leaves no file: its number is known once
    a check of a later day has measured. Steps without a file wait for it, and the first day measured gets none."""
    if day_file(date).exists():
        return True
    first, last = load_kept("state/since.json").get("date"), load_kept("state/current.json").get("at")
    return bool(not day_file(date, True).exists() and first and date > first and _is_time(last)
                and date < moment(last).astimezone(now.tzinfo).date().isoformat() <= now.date().isoformat())


def costs_of(date, now, marks, read):
    """The leads of a day for `costs`, each with what `daily` has of it: `project`, `today` and `saved`, and the `steps`
    that make up its `today`; None: the day has no number (yet). From its file, or where it has none from its steps, read
    by `read` (`load_steps`)."""
    first = load_kept("state/since.json").get("date")
    if not first or date <= first or date < now.date().isoformat() and not over_known(date, now):
        return None
    if day_file(date).exists():
        data = load_kept(f"daily/{date}.json")
        if (data.get("total") or {}).get("saved") is None:
            return None
        own = {}
        for step in read(date):
            if not step.get("late"):
                own.setdefault(step["id"], []).append(step)
        return [{**lead, "steps": own.get(lead["id"], [])} for lead in data["leads"]]
    saved = saved_on(date, kept_steps(saved_from(date), date, read))
    if saved is None:
        return None
    own = {key: [] for key in saved}
    for step in read(date):
        own.setdefault(step["id"], []).append(step)
    return [{"project": marks.get(key, {}).get("project", ""), "today": block(mine), "saved": saved.get(key, 0.0),
             "steps": mine} for key, mine in own.items()]


def models_of(steps, spent):
    """What each model read, wrote and cost in the steps of a row of `costs`, the one that cost most first and those that name
    none last. Steps that do not come to `spent`, what the row was billed, tell nothing: all of it is of no known model."""
    if not steps and spent or abs(round(sum(step["usd"] for step in steps) - spent, 6)) > 0.01:
        return [{"model": None, "read": None, "written": None, "spent": spent}]
    own = {}
    for step in steps:
        own.setdefault(step.get("model"), []).append(step)
    found = [{"model": model, "read": sum(step["read"] for step in mine), "written": sum(step["written"] for step in mine),
              "spent": round(sum(step["usd"] for step in mine), 6)} for model, mine in own.items()]
    return sorted(found, key=lambda one: (one["model"] is None, -one["spent"], one["model"] or ""))


def costs():
    """What each folder's sessions were billed, by model too, and what warming them saved, for each of the last 7 days: a
    row for each folder of a session registered now, and one with no name for all others. Where none is registered, each
    folder has its row, and the one with no name is for sessions without a folder. Reads the measurement's files only:
    no session's log, and it starts no program."""
    state, now, marks = with_leads(load_state()), local_now(), load_kept("state/offsets.json")
    names = {}                           # the folders as written, by how they are compared
    for key in state["registered"]:
        if project := marks.get(key, {}).get("project"):
            names.setdefault(project.casefold(), project)
    read, days = functools.cache(load_steps), []         # one file of steps serves several days
    for ago in range(6, -1, -1):
        date, own, rows = (now.date() - timedelta(days=ago)).isoformat(), {}, []
        leads = costs_of(date, now, marks, read)
        for lead in leads or ():
            if lead["project"] and not state["registered"]:
                names.setdefault(lead["project"].casefold(), lead["project"])
            own.setdefault(names.get(lead["project"].casefold()), []).append(lead)
        for name, mine in own.items():
            spent = round(sum(lead["today"]["usd_equiv"]["total"] for lead in mine), 6)
            rows.append({"name": name, "spent": spent, "saved": round(sum(lead["saved"] for lead in mine), 2) + 0.0,
                         "models": models_of([step for lead in mine for step in lead["steps"]], spent)})
        days.append({"date": date, "rows": None if leads is None else
                     sorted(rows, key=lambda row: (row["name"] is None, -row["spent"]))})
    return {"machine": state["settings"]["name"] or platform.node(), "at": now.isoformat(), "days": days}


def dollars(usd):
    return f"{'-' if usd < 0 else ''}${abs(usd):.2f}"


def growth(steps):
    """A day's context sizes. `growth_per_step`: the mean rise from one step to the next, a fall (a compaction)
    counting as none."""
    sizes = [step["context"] for step in steps if step["context"] is not None] or [0]
    rise = sum(max(0, after - before) for before, after in zip(sizes, sizes[1:]))
    return {"start": sizes[0], "end": sizes[-1], "max": max(sizes),
            "growth_per_step": round(rise / max(1, len(sizes) - 1))}


def steps_on(key, day):
    """The steps of a session on a day, oldest first, pings left out."""
    return [step for step in load_steps(day.isoformat()) if step["id"] == key and step["kind"] != "ping"]


def steps_near(key, at):
    """The steps of a session on the day of `at` and the days beside it, oldest first, pings left out."""
    return [step for days in (-1, 0, 1) for step in steps_on(key, at.date() + timedelta(days=days))]


def part_of(steps):
    """A part of a handoff: its replies, what they read and wrote in tokens, and what they cost."""
    return {"steps": sum(step["context"] is not None for step in steps),
            "usd": round(sum(step["usd"] for step in steps), 6),
            "tokens": {"read": sum(step["read"] for step in steps), "written": sum(step["written"] for step in steps)}}


def closing_steps(handed):
    """(the old session's steps near the handover, those of its closing): its replies from `handoff begin` to the end of
    the turn that holds the handover, with the reply that ran the command; without it, those of its last turn of work
    before the handover. Pings are no part of it."""
    at, began = moment(handed["at"]), handed.get("began_at")
    steps = steps_near(handed["id"], at)
    mine = []
    if _is_time(began) and moment(began) <= at:
        mine = [step for step in steps if moment(step["at"]) >= moment(began) and moment(step["turn"]) <= at]
        before = [step for step in steps if moment(step["at"]) < moment(began)]
        if mine and before and before[-1]["turn"] == mine[0]["turn"]:     # the reply that ran `handoff begin`
            mine.insert(0, before[-1])
    if not mine:
        work = [step for step in steps if moment(step["at"]) <= at and step["kind"] != "wait"
                and step["context"] is not None]
        mine = [step for step in steps if work and step["turn"] == work[-1]["turn"]]
    return steps, mine


def stretches(steps):
    """A lead's working stretches: runs of its replies with no gap longer than its cache lives (the kind its last cache
    write said, 1 hour before one), a gap being taken from the reply before, a keep-warm ping too: a ping is what kept
    the cache alive. Only replies that are no ping are in a stretch, and one that rebuilt the cache begins one. Each:
    when, how many replies, and its context's start, end, largest and growth per reply."""
    every = sorted((step for step in steps if step["context"] is not None), key=lambda step: moment(step["at"]))
    life, runs, before = next((step["cache"] for step in every if step["cache"]), "1h"), [], None
    for step in every:
        if step["kind"] != "ping":
            if (not runs or step["kind"] == "rebuild"
                    or moment(step["at"]) - moment(before["at"]) > timedelta(minutes=CACHE_MINUTES[life])):
                runs.append([])
            runs[-1].append(step)
        life, before = step["cache"] or life, step
    return [{"from": run[0]["at"], "to": run[-1]["at"], "steps": len(run), "context": growth(run)} for run in runs]


def turn_at(path, mark):
    """(whether a turn was running in a session at `mark`, what was said in it after that, oldest first, as (time, role,
    text), the roles as `said` gives them), by its log, read back as far as that and not only the tail: one turn may have
    written more. As `turn_opened` has it: a message (`is_message`) opens a turn, one that nobody wrote as `harness`; a reply
    that calls no tool ends it, a request that failed only as `failed_last` has it, and so does its worker being started
    again (`restarted`). (None, []) for a log that cannot be read."""
    after, later = [], None              # `later`: the role of the line after this one, for `failed_last`
    for lines in log_parts(path):
        for line in reversed(lines):
            if after and TOOL_RESULT.match(line):
                continue                 # most of a log's bytes, and the reply that called the tool stands before it
            try:
                entry = json.loads(line)
                at, (role, text) = moment(entry["timestamp"].replace("Z", "+00:00")), said(entry)
                role = failed_last(role or ("harness" if is_message(entry, role) else None), later)
                later = role or later
                if broken_by(entry, None) == "restarted":
                    role = "restarted"
            except (AttributeError, KeyError, TypeError, ValueError):
                continue                 # not a message
            if at <= mark and role == "toolResult":
                continue                 # the reply before it says whether its turn goes on
            if role and at <= mark:
                return role not in TURN_ENDS, after[::-1]
            if role:
                after.append((at, role, text))
    return False if after else None, after[::-1]


def brings(role, text, patterns):
    """Whether this is a message of ours that brought the words of these `word_patterns`."""
    return role == "agent" and text.startswith(OUR_MARKS) and any(pattern.search(text) for pattern in patterns)


def reached_at(entry, field, path, settings, until):
    """When the word a handoff entry notes in `field` reached the lead; None: not by `until`. The one rule for the audits,
    `left_cold` and `ended`. The noted time is when it was sent, and that is it for a cold answer, and for a size signal
    sent while the lead's log shows no turn running, or whose log cannot be read. Any other, and one before which a
    message that nobody wrote opened a turn (the harness going on with its /goal, a heartbeat, any other), is read when the
    lead is through with what it was at: the time its message stands in the log."""
    if field in COLD_FIELDS:
        return entry[field]
    running, after = turn_at(path, moment(entry[field]))
    if not running and next((role for _, role, _ in after if role != "restarted"), None) != "harness":
        return entry[field]
    patterns = word_patterns(settings, field)
    return next((at.isoformat() for at, role, text in after if at <= until and brings(role, text, patterns)), None)


def in_audit_of(entry, field, signal, path, settings, began):
    """Whether the size signal noted in `signal` came into the audit that the words of the last keep-warm ping, noted in
    `field`, had begun: before the turn ended that those began, or any after them where the lead `began` within
    `COMPACT_WITHIN` of those words, as `left_cold` has it (a signal goes as soon as a turn ends, and the audit may take
    more than one: it waits for its agents, or runs `compact begin` in the next)."""
    told, sent, patterns = moment(entry[field]), moment(entry[signal]), word_patterns(settings, field)
    if told <= sent and began - told <= COMPACT_WITHIN:
        return True
    after = turn_at(path, told)[1]
    own = next((number for number, (_, role, text) in enumerate(after) if brings(role, text, patterns)), 0)
    end = next((at for at, role, _ in after[own:] if role in TURN_ENDS), None)
    return bool(after) and told <= sent and (not end or sent < end)


def word_before(entry, path, settings, began, after=None):
    """The word that began an audit, as (its field, when it reached the lead): of the size signals and cold answers a
    handoff entry notes as said before `began` (and after `after`), the latest that reached the lead by then (`reached_at`)
    and after which it was not written to (the owner, a wake; not the wake that brought the word itself). (None, None): none. A
    size signal that came into the audit which the words of its last keep-warm ping began does not take their place
    (`in_audit_of`)."""
    pings, reached = patterns_of(settings)[0], {}
    for field in (*HANDOFF_TIMES[:3], *COLD_FIELDS):
        if (_is_time(entry.get(field)) and moment(entry[field]) <= began and (not after or moment(entry[field]) > after)
                and (at := reached_at(entry, field, path, settings, began))):
            reached[field] = at
    fresh = (field for field in sorted(reached, key=lambda field: moment(reached[field]), reverse=True)
             if not written_since(path, moment(reached[field]), pings, began, goals=False,
                                  but=word_patterns(settings, field)))        # each is a look back over the log: no more than it takes
    word = next(fresh, None)
    if word in HANDOFF_TIMES:
        word = next((field for field in fresh if field in LAST_WARM
                     and in_audit_of(entry, field, word, path, settings, began)), word)
    return word, word and reached[word]


def word_name(field):
    return f"cold answer: {COLD_FIELDS[field]}" if field in COLD_FIELDS else field


def audit_of(handed, path, settings):
    """What the old session spent from the word that began its handoff to `handoff begin`: the latest size signal or cold
    answer that reached it before (`word_before`; `from` says which, `at` when it did); without one, from the turn that ran
    it. Its turns, tokens and cost, the closing not in it. None: it did not run `handoff begin`, or no reply is known."""
    steps, mine = closing_steps(handed)
    began = handed.get("began_at")
    if not (mine and _is_time(began) and moment(began) <= moment(handed["at"])):
        return None
    word, reached = word_before(handed, path, settings, moment(began))
    kind, since = (word_name(word), reached) if word else ("last message before it", mine[0]["turn"])
    first = moment(mine[0]["at"])
    before = [step for step in steps if moment(since) <= moment(step["at"]) < first]
    return {"from": kind, "at": since, **part_of(before)}


def until_work(key, start, at):
    """The replies of a new session, pings not counted, from the end of its start to its first step of work, that one
    counted; None: not yet. `start`: what the measurement kept."""
    mine = [step for step in steps_near(key, at) if step["context"] is not None]
    for number, step in enumerate(mine[start["steps"]:], 1):
        if step["kind"] == "work":
            return number
    return None


def handoffs_of(key, date, marks, settings):
    """The handoff that started this session, when the handover was made on `date`. `start` is null for a session that
    had run on its own before it took over."""
    mark = marks.get(key, {})
    handed, start = mark.get("handed_from"), mark.get("start")
    if not (handed and handed["at"][:10] == date):
        return []
    if not start or moment(handed["at"]) - moment(mark["first"]) > timedelta(hours=1):
        start = None
    closing, path = closing_steps(handed)[1], marks.get(handed["id"], {}).get("file")
    # the words of before its last compaction began no handoff
    words = (*HANDOFF_TIMES[:3], *COLD_FIELDS)
    noted = noted_since(handed, path, words, moment(handed.get("began_at") or handed["at"]))
    handed = {field: value for field, value in handed.items() if field not in words or field in noted}
    return [{"from": handed["id"], "to": key, "at": handed["at"], "old_context": handed.get("context"),
             "audit": audit_of(handed, path, settings),
             "closing": part_of(closing) if closing else None,
             "start": start and {"steps": start["steps"], "usd": round(start["usd"], 6),
                                 "context_after": start["context_after"],
                                 "tokens": {"read": start["read_tokens"], "written": start["written_tokens"]}
                                 if "read_tokens" in start else None,
                                 "until_work": until_work(key, start, moment(handed["at"])) if start["done"] else None,
                                 "read": {"chars": start.get("chars", 0),
                                          "largest": [{"chars": chars, "what": what}
                                                      for chars, what in start.get("largest", [])]}
                                 if "read_tokens" in start else None},
             **{field: handed.get(field) for field in HANDOFF_TIMES},
             **{field: handed[field] for field in COLD_TIMES.values() if handed.get(field)}}]


def keep_begun(entry):
    """The `compact_begins` of a handoff entry whose `compact begin` or signals are about to be written over: each begin
    with the signals said by then, as the measurement may not have looked since. {} where there is none to keep."""
    began, kept = entry.get("compact_began_at"), [one for one in entry.get("compact_begins", ())
                                                 if local_now() - moment(one["compact_began_at"]) < KEPT]
    if began and all(one["compact_began_at"] != began for one in kept):
        kept.append({field: entry[field] for field in ("compact_began_at", *HANDOFF_TIMES[:3], *COLD_FIELDS)
                     if entry.get(field)})
    return {"compact_begins": kept} if kept else {}


def are_begins(value):
    """Whether this is what `keep_begun` keeps."""
    return isinstance(value, list) and all(isinstance(one, dict) and "compact_began_at" in one
                                           and all(map(_is_time, one.values())) for one in value)


def note_begun(compactions, entry, path, settings):
    """Beside each new compaction, what the state says of it now, as a later signal or `compact begin` writes over that:
    `began_at` (its `compact begin`, within `COMPACT_WITHIN` before it, or None), the word that began the audit, and,
    only where a check for lost facts ran since the compaction before it, the known dollars of those (`check`)."""
    begins = [one for one in (*entry.get("compact_begins", ()), entry) if one.get("compact_began_at")]
    for number, one in enumerate(compactions):
        if "began_at" in one:
            continue
        at, before = moment(one["at"]), moment(compactions[number - 1]["at"]) if number else None
        own = [begin for begin in begins if at - COMPACT_WITHIN <= (began := moment(begin["compact_began_at"])) <= at
               and (not before or began > before)]
        begin = max(own, key=lambda begin: moment(begin["compact_began_at"]), default={})
        word, reached = (word_before(begin, path, settings, moment(begin["compact_began_at"]), before) if begin
                         else (None, None))
        one.update(began_at=begin.get("compact_began_at"), word=word and word_name(word), word_at=reached)
        checks = [ran["usd"] for ran in entry.get("compact_checks", ()) if ran["usd"] is not None
                  and moment(ran["at"]) <= at and (not before or moment(ran["at"]) > before)]
        if checks:
            one["check"] = round(sum(checks), 6)


def compactions_of(key, date, marks):
    """A lead's compactions on `date`, each with its size before and after and its cost in parts: `audit`, the
    `compaction` itself, `harness`, the replies `after` it and the `check` for lost facts before it (null: none ran, or
    it did not say). A part the log does not tell (yet) is null."""
    noted, rows = marks.get(key, {}).get("compactions") or [], []
    for number, one in enumerate(noted):
        if one["at"][:10] != date:
            continue
        at, began = moment(one["at"]), one.get("began_at")
        last = moment(noted[number - 1]["at"]) if number else None
        following = moment(noted[number + 1]["at"]) if number + 1 < len(noted) else None
        until = one["text_at"] and moment(one["text_at"])
        # back to the day its audit began, however long the lead was idle before; on to the day of its first text reply
        first = max(moment(marks[key].get("first") or one["at"]), last or at - STEPS_KEPT).date()
        steps, day, audit = [], at.date(), None
        while True:
            steps = [step for step in steps_on(key, day) if not last or moment(step["at"]) > last] + steps
            before = [step for step in steps if step["context"] is not None and moment(step["at"]) <= at
                      and not step.get("by_ping")]                 # a ping that found the cache gone is no part of it
            ran = [step for step in before if began and moment(step["at"]) > moment(began)]
            since = one.get("word_at") or before and (ran or before[-1:])[0]["turn"]       # else the turn that ran it or ended in it
            if day <= first or before and day <= min(moment(time).date() for time in (since, began or since)):
                break
            day -= timedelta(days=1)
        mine = [step for step in before if moment(step["at"]) >= moment(since)]
        if mine:
            audit = {"from": one.get("word") or "last message before it", "at": since, **part_of(mine)}
        sizes = [step["context"] for step in steps if step["context"] is not None and moment(step["at"]) <= at]
        for days in range(1, max(1, ((until or at).date() - at.date()).days) + 1):
            steps += steps_on(key, at.date() + timedelta(days=days))
        steps = [step for step in steps if not following or moment(step["at"]) < following]
        after = [step for step in steps if step["context"] is not None and moment(step["at"]) > at and not step.get("by_ping")]
        call = [step for step in steps if step["context"] is None and step["at"] == one["at"]]
        ran_after = [step for step in steps if step["context"] is None and at < moment(step["at"]) <= at + COMPACT_AFTER]
        parts = {"audit": audit, "compaction": part_of(call) if call else None,
                 "harness": part_of(ran_after) if local_now() - at > COMPACT_AFTER else None,
                 "after": part_of([step for step in after if moment(step["at"]) <= until]) if until else None,
                 "check": {"usd": one["check"]} if "check" in one else None}
        known = [part["usd"] for part in parts.values() if part]
        rows.append({"id": key, "at": one["at"], "began_at": began, "unbegun": not began,
                     "context_before": one["before"] or (sizes[-1] if sizes else None), "context_after": one.get("context_after"),
                     **parts, "usd": round(sum(known), 6) if known else None})
    return rows


class TypedLog:
    """What a person typed into a session, and when it was compacted, by its log: read back only as far as was asked for,
    and no part of it twice, as one check may ask for it on several days."""

    def __init__(self, path):
        self.parts, self.back, self.read = log_parts(path), None, False
        self.found = []                  # (when, what was typed; None: a compaction), as they stand in the log

    def asked_after(self, at):
        """The first `ASKED` messages typed after `at` and before the next compaction, oldest first, each on one line,
        its keys masked and then cut; None: the log cannot be read."""
        while (self.back is None or self.back > at) and (lines := next(self.parts, None)) is not None:
            self.read, first, found = True, None, []
            for line in lines:
                if first and b'"user"' not in line and b'"compaction"' not in line:
                    continue
                with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
                    entry = json.loads(line)
                    when = moment(entry["timestamp"].replace("Z", "+00:00"))
                    first = first or when
                    role, text = said(entry)
                    if entry["type"] == "compaction" or typed(role, text) and text.strip():
                        found.append((when, None if entry["type"] == "compaction" else text[:ASKED_READ]))
            self.back, self.found = first or self.back, found + self.found
        asked = []
        for when, text in sorted(self.found, key=lambda one: one[0]):
            if when <= at:
                continue
            if text is None or len(asked) == ASKED:
                break
            lines = (printable(one_line(line)) for line in text.splitlines() if line.strip())
            asked.append(masked("\n".join(lines))[:ASKED_CHARS])
        return asked if self.read else None


def typed_log(key, marks, logs):
    """The `TypedLog` of a session; `logs` keeps those of one check."""
    return logs.setdefault(key, TypedLog(marks.get(key, {}).get("file")))


def compaction_total(compactions):
    """The day's compactions: how many, how many of them with no `compact begin`, how many have every part known, and
    the median cost of those in usd; and what that cost holds and leaves out."""
    whole = [row["usd"] for row in compactions if all(row[part] for part in ("audit", "compaction", "harness", "after"))]
    return {"count": len(compactions), "unbegun": sum(row["unbegun"] for row in compactions), "counted": len(whole),
            "median_usd": round(statistics.median(whole), 6) if whole else None,
            "note": CHECKED_COST if any(row.get("check") for row in compactions) else COMPACTION_COST}


def lacks_asked(row, noted, path, written):
    """Whether more may have been typed after a compaction than its row in a day's file of the time `written` holds: it has
    fewer than `ASKED`, none of `noted`, the compactions an earlier check knew, had followed by then, and the log was
    written to since. A row of an older version has no such list and gets none."""
    asked = row.get("asked_after", ...)
    if asked is ... or asked and len(asked) >= ASKED:
        return False
    try:
        changed = os.path.getmtime(path) >= written
    except (OSError, TypeError):
        return False
    return asked is None or changed and not any(
        moment(row["at"]) < moment(one["at"]) and moment(one["at"]).timestamp() <= written for one in noted)


def write_day(date, data, looked):
    """A day's file. Its time is when its logs were looked at, just before: what is typed while it is written is newer."""
    _write_json(f"daily/{date}.json", data)
    os.utime(day_file(date), (looked, looked))


def finish_compactions(date, marks, now, logs, looked, known):
    """A day's file that was written before a compaction of that day was over (its first reply with text came later, or
    what was typed after it) gets those rows again once the log has told; nothing else in it changes. `logs`, `looked` and `known` (the
    compactions the last check knew, by session): as `measure` has them."""
    data, written = load_kept(f"daily/{date}.json"), day_file(date).stat().st_mtime
    stale = more = asks = unread = False
    leads = [lead for lead in data.get("leads", ()) if lead.get("compactions")]
    for lead in leads:
        mark = marks.get(lead["id"], {})
        noted = {one["at"]: one for one in mark.get("compactions", ())}
        if any((one := noted.get(row["at"])) and (
                not row["after"] and one["text_at"] or row["context_after"] is None and one.get("context_after")
                or not row["harness"] and now - moment(row["at"]) > COMPACT_AFTER) for row in lead["compactions"]):
            fresh = {row["at"]: row for row in compactions_of(lead["id"], date, marks)}
            lead["compactions"] = [{**fresh.get(row["at"], row), **{field: row[field] for field in row.keys() & {"asked_after"}}}
                                   for row in lead["compactions"]]
            stale = True
        for row in lead["compactions"]:
            if lacks_asked(row, known.get(lead["id"], ()), mark.get("file"), written):
                asked = typed_log(lead["id"], marks, logs).asked_after(moment(row["at"]))
                asks, unread = True, unread or asked is None
                if asked is not None and (row["asked_after"] is None or len(asked) > len(row["asked_after"])):
                    row["asked_after"], more = asked, True
    if stale:
        data["total"]["compactions"] = compaction_total([row for lead in leads for row in lead["compactions"]])
    looked = written if unread else looked                   # a log that did not open now is looked at again
    if stale or more:
        write_day(date, data, looked)
    elif asks:
        os.utime(day_file(date), (looked, looked))


def handoff_total(handoffs):
    """The day's handoffs: how many, how many have a start to price, how many of those have no audit, and the median
    cost of audit + closing + start in usd; and what that cost holds and leaves out."""
    priced = [sum((part or {}).get("usd", 0) for part in (h["audit"], h["closing"], h["start"])) for h in handoffs
              if h["start"]]
    return {"count": len(handoffs), "counted": len(priced),
            "without_audit": sum(1 for h in handoffs if h["start"] and not h["audit"]),
            "median_usd": round(statistics.median(priced), 6) if priced else None, "note": HANDOFF_COST}


def day_end(date):
    """The midnight that ends this day."""
    return datetime.combine(datetime.fromisoformat(date).date() + timedelta(days=1), datetime.min.time()).astimezone()


def stopped_at(mark):
    """When a lead that runs no more stopped: the last check that saw it (`seen`), or the newest line its log has of that
    day where that is later, as it may have gone on for minutes after that check."""
    seen = mark.get("seen")
    if not _is_time(seen):
        return seen
    end = day_end(moment(seen).date().isoformat())
    times = (kind_and_time(line)[1] for line in lines_back(mark.get("file"), b'"timestamp"'))
    last = next((at for at in times if at and at < end), None)
    return last.isoformat() if last and last > moment(seen) else seen


def ended_of(key, date, marks, state, mine):
    """How a lead ended on `date`, or None: the first of handed over (where that `still_stands` when the day ends),
    parked, switched off and stopped (`stopped_at`) on that day, its last size, all its replies (pings too, as far back as its steps are kept), and the word that ended
    it: `signal` (`which`), `cold answer` (`which` is the way) or `none`; the latest since its last compaction before the end
    (`noted_since`) that reached it before it ended, and when it did (`reached_at`): a signal sent into its last turn and
    never read is none."""
    mark, handed = marks.get(key, {}), [m["handed_from"] for m in marks.values()
                                        if (m.get("handed_from") or {}).get("id") == key]
    change = state["changes"].get(key) or {}
    ways = [("handed over", h["at"]) for h in handed if _is_time(h["at"]) and h["at"][:10] == date
            and still_stands(state, key, mark.get("file"), h["at"], day_end(date))]
    ways += [("parked", state["parked"][key])] if key in state["parked"] else []
    ways += [("switched off", change["at"])] if (
        key in state["off"] and not is_off_by_rule(state, key) and str(change.get("what", "")).endswith("off")) else []
    ways += [("stopped", stopped_at(mark))] if str(mark.get("seen"))[:10] == date else []
    ways = [(how, at) for how, at in ways if _is_time(at) and at[:10] == date]
    if not ways:
        return None
    how, at = min(ways, key=lambda way: moment(way[1]))
    entry = {**{field: value for h in handed for field, value in h.items()}, **state["handoff"].get(key, {})}
    said = {field: reached for field in noted_since(entry, mark.get("file"), (*HANDOFF_TIMES[:3], *COLD_FIELDS), moment(at))
            if moment(entry[field]) <= moment(at)
            and (reached := reached_at(entry, field, mark.get("file"), state["settings"], moment(at)))}
    word = max(said, key=lambda field: moment(said[field]), default=None)
    replies, day = 0, max(moment(mark.get("first") or date + "T00:00:00+00:00").date(),
                          datetime.fromisoformat(date).date() - STEPS_KEPT)
    while day <= datetime.fromisoformat(date).date():
        replies += sum(step["id"] == key and step["context"] is not None for step in load_steps(day.isoformat()))
        day += timedelta(days=1)
    return {"how": how, "at": at, "last_context": growth(mine)["end"], "replies": replies,
            "word": "none" if not word else "cold answer" if word in COLD_FIELDS else "signal",
            "which": COLD_FIELDS.get(word, word), "word_at": word and said[word]}


def day_data(date, marks, state, logs=None):
    """The day's file: per lead and per project what its steps come to. `logs`: the check's own, as `typed_log` has them."""
    steps, leads, projects, own = load_steps(date), [], {}, {}
    for step in steps:
        own.setdefault(step["id"], []).append(step)
    compacted = {key: rows for key in marks if (rows := compactions_of(key, date, marks))}
    logs = {} if logs is None else logs
    for key, rows in compacted.items():
        for row in rows:
            row["asked_after"] = typed_log(key, marks, logs).asked_after(moment(row["at"]))
        own.setdefault(key, [])          # one that did nothing else that day, and whose compaction has no usage
    saved = saved_on(date)
    for key in saved or ():
        own.setdefault(key, [])          # one whose last pings of the day before turned out unused
    for key, mine in own.items():
        mark = marks.get(key, {})
        project = mark.get("project", "")
        projects.setdefault(project, []).extend(mine)
        ended = ended_of(key, date, marks, state, mine) if date < local_now().date().isoformat() else None
        leads.append({"id": key, "name": mark.get("name", key[:8]), "project": project, "today": block(mine),
                      "context": growth(mine), "stretches": stretches(mine),
                      "ended": ended,
                      "handoffs": handoffs_of(key, date, marks, state["settings"]),
                      "handoff": shown_handoff(state, key, mark.get("file"), moment(ended["at"]) if ended else day_end(date)),
                      **({"saved": saved.get(key, 0.0)} if saved is not None else {}),
                      **({"compactions": compacted[key]} if key in compacted else {}),
                      **({"cold": cold} if (cold := [{"at": step["at"], "why": step.get("cold", "unknown"), "usd": step["usd"]}
                                                     for step in mine if step["kind"] == "rebuild"]) else {})})
    data = {"machine": state["settings"]["name"] or platform.node(), "date": date, "leads": leads,
            "total": block(steps), "projects": {project: block(mine) for project, mine in projects.items()}}
    if saved is not None:
        data["total"]["saved"] = saved_sum(saved)
    if any(lead["handoffs"] for lead in leads):
        data["total"]["handoffs"] = handoff_total([h for lead in leads for h in lead["handoffs"]])
    if compacted:
        data["total"]["compactions"] = compaction_total([row for rows in compacted.values() for row in rows])
    week = load_kept("state/usage.json").get(date)
    if week:
        data["allowance"] = {"claude_week_percent_start": week[0], "claude_week_percent_end": week[1]}
    return data


def fresh_file(path):
    """Whether this file was written within the last hour (what `week_reading` calls a reading that is not old)."""
    try:
        return -CLOCK_SLACK <= time.time() - Path(path).expanduser().stat().st_mtime < USAGE_FRESH
    except (OSError, TypeError, ValueError):
        return False


def read_allowance(settings, now):
    """Keep the day's first and last reading of the week's allowance, from the setting `usage_command`: a line with
    `week <n>%`. The line can be stale (a feed that stopped repeats its last one): where the setting `usage_file` names the
    file behind it, one not written within the hour is no reading."""
    command = settings.get("usage_command")
    if not (isinstance(command, list) and command):
        return
    if settings.get("usage_file") and not fresh_file(settings["usage_file"]):
        log("usage reading not taken: its file is missing or older than an hour")
        return
    try:
        code, output = bounded(command, USAGE_TIMEOUT, errors=subprocess.DEVNULL)
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        log(f"usage_command failed: {type(error).__name__}")
        return
    if code is None:
        log("usage_command failed: TimeoutExpired")
        return
    # a reader that failed repeats its last good line and says it is stale: no reading
    fresh = "\n".join(line for line in output.decode("utf-8", "replace").splitlines()
                      if "STALE" not in line and "UNKNOWN" not in line)
    found = re.search(r"\bweek (\d+(?:\.\d+)?)%", fresh, re.IGNORECASE)
    if not found:
        return
    week = float(found[1])
    week = int(week) if week == int(week) else week
    kept, date = load_kept("state/usage.json"), now.date().isoformat()
    kept[date] = [kept.get(date, [week])[0], week]
    oldest = (now.date() - STEPS_KEPT).isoformat()
    _write_json("state/usage.json", {day: seen for day, seen in kept.items() if day >= oldest})


def current(sessions, state, now):
    """state/current.json: the leads as they are now, with what each has done today."""
    own = {}
    for step in load_steps(now.date().isoformat()):
        own.setdefault(step["id"], []).append(step)
    leads, by_id = [], {s["sessionId"]: s for s in sessions}
    for row in listing(sessions)["sessions"]:
        wait, goal = row["wait"], row["goal"]
        if goal:                         # none of a session's words go into the file
            reply = goal["last_reply"]
            goal = {**goal, "last_reply": reply and {"kind": reply["kind"], "at": reply["at"]}}
        leads.append({"id": row["sessionId"], **{field: row[field] for field in
                      ("name", "project", "purpose", "cache", "state", "busy_min", "idle_min")},
                      "context_tokens": row["context"], "start_tokens": start_of(by_id[row["sessionId"]], state),
                      "clients": row["clients"],
                      "goal": goal, "handoff": row["handoff"], "stretches": stretches(own.get(row["sessionId"], [])),
                      "wait": wait and {field: wait[field] for field in ("until", "file", "thread")},
                      "today": block(own.get(row["sessionId"], []))})
    return {"machine": state["settings"]["name"] or platform.node(), "at": now.isoformat(), "leads": leads}


def measure(running, state, now):
    """The 15-minute check's measurement (leads only: no T3 worker): what each log gained goes into its day's steps,
    state/current.json is written anew, and each day that is over gets its file once."""
    make_home()
    for folder in ("state", "daily"):
        (HOME / folder).mkdir(exist_ok=True)
    first = load_kept("state/since.json").get("date")
    if not first:                        # the day of the first measurement: it and the days before get no totals
        first = now.date().isoformat()
        _write_json("state/since.json", {"date": first})
    settings, whole = state["settings"], with_leads(state)
    leads = [session for session in running if not session.get("thread")]
    for session in leads:
        keep_start(session, state)
    marks, names = load_kept("state/offsets.json"), {}
    compacted = {key: list(mark.get("compactions", ())) for key, mark in marks.items()}      # as the last check left them
    for session in leads:
        key = session["sessionId"]
        mark = marks.setdefault(key, {})
        names[key] = {mark.get("name"), session["name"]}         # it may have been named anew since
        mark.update(file=session["file"], name=session["name"], project=session["project"], seen=now.isoformat())
        handed = whole["registered"].get(key, {}).get("handed_from")
        if handed:                       # kept here: a second handoff takes it out of the registration
            mark["handed_from"] = handed
            if session["file"]:          # the old one may have stopped before it was ever read: its log lies beside
                marks.setdefault(handed["id"], {"file": str(Path(session["file"]).with_name(f"{handed['id']}.jsonl")),
                                                "name": handed["id"][:8], "project": session["project"]})
    read_allowance(settings, now)
    patterns, goal_words, whose = patterns_of(settings), text_starts(settings["goal_text"]), owner(settings)
    steps, ours = [], set()
    for key, mark in marks.items():
        mark.setdefault("offset", 0)
        steps += read_log(key, mark, patterns, ours, goal_words, whose)
        if any("began_at" not in one for one in mark.get("compactions", ())):     # the state as it is after that read
            note_begun(mark["compactions"], load_state(whole=True)["handoff"].get(key, {}), mark.get("file"), settings)
    today, oldest = now.date().isoformat(), (now.date() - STEPS_KEPT).isoformat()
    # `state` is from the check's start: a park that ended since, or a switch, is only in the file
    fresh, seen, listed, replies = load_state(), local_now(), {s["sessionId"]: s for s in leads}, kept_replies()
    known = {key: ({**listed.get(key, {"sessionId": key}),        # what he typed since the list was made ends a park too
                    **({"typed": typed_after(mark.get("file"), moment(fresh["parked"][key]))} if key in fresh["parked"] else {})},
                   mark.get("file"), names.get(key, {mark.get("name")}) - {None} | {key[:8]}) for key, mark in marks.items()}
    note_wakes(steps, replies, ours, known, fresh, seen)
    save_steps(steps, oldest)            # before the marks: a check that dies here reads those lines again
    running_ids = {session["sessionId"] for session in leads}
    marks = {key: mark for key, mark in marks.items()
             if key in running_ids or mark.get("file") and os.path.exists(mark["file"])
             and time.time() - os.path.getmtime(mark["file"]) < STEPS_KEPT.total_seconds()}
    _write_json("state/offsets.json", marks)
    now_on = current(leads, state, now)
    with _locked():
        _write_json("state/current.json", now_on)
    looked, logs = time.time(), {}       # what was typed is read from here on, each log at most once in this check
    for path in (HOME / "daily").iterdir():
        found = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(\.json|\.steps\.jsonl)", path.name)
        if not found:                    # another program's file
            continue
        date = found[1]
        if date < oldest:
            path.unlink(missing_ok=True)
        elif first < date < today and found[2] != ".json" and not day_file(date).exists():
            write_day(date, day_data(date, marks, whole, logs), looked)
    for date in sorted({one["at"][:10] for mark in marks.values() for one in mark.get("compactions", ())}):
        if oldest <= date < today and day_file(date).exists():
            finish_compactions(date, marks, now, logs, looked, compacted)
    note_unwarmed(marks, replies, known, fresh, seen)


def daily(date, as_json):
    """The `daily` command: a day's file, or what its steps so far come to, as it is or as a table."""
    date = date or local_now().date().isoformat()
    written = load_kept(f"daily/{date}.json")
    data = written or day_data(date, load_kept("state/offsets.json"), with_leads(load_state()))
    if as_json:
        print(json.dumps(data, indent=1))
        return 0
    if not data.get("leads"):
        print(f"no data for {date}")
        return 0
    head = ("steps", "work", "wait", "ping", "rebuild")
    money = ("total", "work", "wait", "ping", "rebuild")

    def row(name, project, today, saved, size="", handoffs=""):
        counts = (today["steps"], *(today[STEP_KINDS[kind]] for kind in head[1:]))
        print(f"{name[:27]:28}{project[:15]:16}" + "".join(f"{count:>8}" for count in counts)
              + "".join(f"{today['usd_equiv'][kind]:>10.2f}" for kind in money)
              + (f"{saved:>10.2f}" if saved is not None else " " * 10) + f"{size:>10}{handoffs:>10}")

    print(f"{data.get('date', date)}  {data.get('machine', '')}  (dollars: what the replies would cost on the API)")
    first = load_kept("state/since.json").get("date")
    if not written and first and date <= first:
        print(f"partial: measured from {first}; of that day and before, only what the logs read since then hold")
    print(f"{'lead':28}{'project':16}" + "".join(f"{word:>8}" for word in head)
          + "".join(f"{'$ ' + word:>10}" for word in (*money, "saved")) + f"{'ctx max':>10}{'handoffs':>10}")
    for lead in sorted(data.get("leads", []), key=lambda lead: -lead["today"]["usd_equiv"]["total"]):
        row(lead["name"], lead["project"], lead["today"], lead.get("saved"), lead["context"]["max"], len(lead["handoffs"]) or "")
    if data.get("total"):
        row("total", "", data["total"], data["total"].get("saved"))
    handed = (data.get("total") or {}).get("handoffs")
    if handed:
        median = f"median ${handed['median_usd']:.2f} of audit + closing + start of {handed['counted']}" if handed[
            "counted"] else "none priced"
        print(f"handoffs: {handed['count']}, {median}, {handed['without_audit']} of them with no audit; {handed['note']}")
    compacted = (data.get("total") or {}).get("compactions")
    if compacted:
        median = f"median ${compacted['median_usd']:.2f} of audit + compaction + harness + after of {compacted['counted']}" \
            if compacted["counted"] else "none priced"
        print(f"compactions: {compacted['count']}, {median}, {compacted['unbegun']} of them with no `compact begin`; "
              f"{compacted['note']}")
    week = data.get("allowance")
    if week:
        print(f"week's allowance used: {week['claude_week_percent_start']}% to {week['claude_week_percent_end']}%")
    return 0


def load_ping_counts():
    """{"sessions": {id: {file, pings}}, "reported": date}; what makes no sense is left out. A read that is refused
    raises: taken for an empty file, the next write would lose the pings in it."""
    try:
        saved = json.loads((HOME / "daily.json").read_text(encoding="utf-8-sig"))
        entries = saved["sessions"].items()
    except (AttributeError, FileNotFoundError, KeyError, TypeError, ValueError):
        return {"sessions": {}}
    sessions = {}
    for key, entry in entries:
        try:
            sessions[key] = {"file": entry["file"], "pings": [at for at in entry["pings"] if moment(at)]}
            if entry.get("goals"):
                sessions[key]["goals"] = [at for at in entry["goals"] if moment(at)]
        except (KeyError, TypeError, ValueError):
            continue
    return {**saved, "sessions": sessions}


def note_ping(session, at, goal=False):
    """For the daily line: this ping, kept apart when it is a goal ping, and where the session's log is. Written by the check that sends it."""
    with _locked():                      # the 15-minute check marks its daily line in the same file
        data = load_ping_counts()
        entry = data["sessions"].setdefault(session["sessionId"], {"pings": []})
        entry["file"] = session.get("file")
        entry.setdefault("goals" if goal else "pings", []).append(at.isoformat())
        oldest = at.date() - KEPT        # by whole days: the oldest one `daily_line` may still have to say counts from midnight
        for key, value in list(data["sessions"].items()):
            for kind in ("pings", "goals"):
                if kind in value:
                    value[kind] = [sent for sent in value[kind] if moment(sent).date() >= oldest]
            if not (value["pings"] or value.get("goals")):
                del data["sessions"][key]
        _write_json("daily.json", data)


def daily_line(now):
    """The first 15-minute check of a day logs a line for each day that is over and was not said yet, oldest first: those from
    the day it last looked on (`reported`), no more than the last 7, and all 7 where that is not known."""
    today = now.date()
    with _locked():                      # the minute check notes its pings in the same file
        data = load_ping_counts()        # before the mark: a refused read is tried at the next check
        first = today - KEPT
        with contextlib.suppress(TypeError, ValueError):        # none yet, or no date
            first = max(first, datetime.fromisoformat(data.get("reported")).date())
        if first == today:
            return
        data["reported"] = today.isoformat()     # before the sums, so that a file that cannot be read is not tried every check
        _write_json("daily.json", data)
    for back in range((today - first).days, 0, -1):
        try:
            say_day((today - timedelta(days=back)).isoformat(), data["sessions"])
        except Exception as error:       # the later days are said all the same
            log(f"daily line failed: {type(error).__name__}: {str(error)[:100]}")


def say_day(date, sessions):
    """Log what the pings of a day that is over cost and what warming saved, as the measurement has it. `sessions`: the pings
    noted, as `load_ping_counts` has them. A day with neither, and nothing saved or lost, has no line."""
    count, aimed = (sum(moment(at).date().isoformat() == date for entry in sessions.values()
                        for at in entry.get(kind, ())) for kind in ("pings", "goals"))
    measured = not (count or aimed) or day_file(date, True).exists()     # pings and no steps: the measurement failed
    cost = sum(step["usd"] for step in load_steps(date) if step.get("by_ping") or step["kind"] == "ping")
    saved = day_saved(date) if measured or day_file(date).exists() else None
    if count or aimed or saved:
        said = [f"pings {count}, their cache cost " + (f"${cost:.2f}" if measured else "not measured")]
        said += [f"goal pings {aimed}"] if aimed else []
        said += [f"warming saved {dollars(saved)}"] if saved is not None else []
        log(f"daily {date}: {'; '.join(said)}")


# ---- outside programs: prime-agent, t3, ssh --------------------------------------------------------------------

def prime_command():
    path = os.environ.get("CACHEWARMER_PRIME")
    if not path:
        # by full path: a scheduled run's PATH may lack it. Off Windows the launcher, which sets the daemon's socket
        where = ".local/share/prime-agent/prime-agent.exe" if sys.platform == "win32" else ".local/bin/prime-agent"
        home = Path.home() / where
        path = str(home) if home.exists() else "prime-agent"
    return [sys.executable, path] if path.endswith(".py") else [path]


def prime(*args, timeout=60):
    """prime-agent, as `subprocess.run` would answer (a TimeoutExpired when it ran too long), but through `bounded`: a
    wrapper that leaves a child holding the pipe cannot keep this call past its time."""
    command = prime_command() + list(args)
    with tempfile.TemporaryFile() as errors:
        code, output = bounded(command, timeout, errors=errors)
        errors.seek(0)
        said = errors.read()
    if code is None:
        raise subprocess.TimeoutExpired(command, timeout)
    return subprocess.CompletedProcess(command, code, output.decode("utf-8", "replace"), said.decode("utf-8", "replace"))


def send(session, text, timeout=SEND_TIMEOUT):
    """None when sent, else what went wrong: exit N, timeout, the error's name, or NOT_OPEN: Prime closed meanwhile."""
    try:
        done = prime("send", "--follow-up", session["id"], text, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError as error:
        return type(error).__name__
    if done.returncode == 0:
        return None
    return NOT_OPEN if is_closed(done) or not_open() else f"exit {done.returncode}"


def bounded(command, timeout, errors=subprocess.STDOUT):
    """(exit code, what it printed) of a command that may hang; the code is None when it was still running after
    `timeout` seconds and was ended, with all it started. A pipe would be held open by what a killed `uv` or `.cmd`
    leaves running, so it prints to a file."""
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                   creationflags=NO_WINDOW)
        try:
            code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            code = None
            if sys.platform == "win32":
                with contextlib.suppress(subprocess.TimeoutExpired):     # slow itself: the answer is still "it hung"
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=10, creationflags=NO_WINDOW)     # its children too
            process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(5)
        output.seek(0)
        return code, output.read()


def t3_command():
    path = os.environ.get("CACHEWARMER_T3")
    if not path:
        home = Path.home() / ".local/bin" / ("t3.cmd" if sys.platform == "win32" else "t3")
        path = str(home) if home.exists() else shutil.which("t3") or "t3"     # a scheduled run's PATH may lack it
    return [sys.executable, path] if path.endswith(".py") else [path]


def ssh_program():
    """On Windows its own ssh by full path, as the tray runs it: another one first on the PATH may not see the same
    keys."""
    if sys.platform != "win32":
        return ["ssh"]
    return [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/OpenSSH/ssh.exe")]


def other_machine():
    """What the second machine is called."""
    settings = load_state()["settings"]
    return printable(settings["host_name"] or settings["host"])


def remote_thread_state(thread):
    """`thread_state` of a thread on the machine of the setting `host`; None without one."""
    host = load_state()["settings"]["host"]
    return thread_state(thread, host) if host else None


def thread_state(thread, host=None):
    """(the T3 thread's status, whether it stands at a request that needs an answer); None when it cannot be read."""
    if not THREAD_ID.fullmatch(str(thread)):             # before it reaches a shell, here or there
        return None
    show = ["thread", "show", thread, "--json", "--messages", "0"]
    command = (ssh_program() + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, " ".join(["t3", *show])]
               if host else t3_command() + show)
    try:
        code, output = bounded(command, T3_TIMEOUT, subprocess.DEVNULL)
        shown = json.loads(output.decode("utf-8", "replace"))["thread"] if code == 0 else None
        status, asked = shown["status"], (shown.get("pendingRequestCount") or 0) > 0
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired):
        return None
    return (status, asked) if isinstance(status, str) and re.fullmatch(r"[A-Za-z_-]{1,30}", status) else None


def command(*args):
    """(exit code, what it printed) of one of the system's own commands; (None, why) when it cannot be run."""
    try:
        done = subprocess.run(list(args), stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"{type(error).__name__}: {error}"
    return done.returncode, ((done.stdout or "") + (done.stderr or "")).strip()


def log_tail(path):
    """The last lines of a session's log, newest first; none when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, handle.seek(0, os.SEEK_END) - LOG_TAIL))
            return handle.read().split(b"\n")[::-1]
    except (OSError, TypeError):
        return []


def log_parts(path):
    """A session's log from its end to its start, an eighth of `LOG_TAIL` at a time, which takes half the time of reading
    it by whole tails: the whole lines of each part, in their order. One that lies within a single line has none, and the
    next is then twice as long."""
    with contextlib.suppress(OSError, TypeError), open(path, "rb") as handle:
        end, cut, size = handle.seek(0, os.SEEK_END), b"", max(1, LOG_TAIL // 8)
        while end:
            start = max(0, end - size)
            handle.seek(start)
            lines = (handle.read(end - start) + cut).split(b"\n")
            cut = lines.pop(0) if start else b""             # its beginning is in the part before
            yield lines
            end, size = start, max(1, LOG_TAIL // 8) if lines else size * 2


def lines_back(path, *needles, parts=None):
    """The lines of a session's log that hold one of `needles`, newest first, read back as far as the caller asks for more:
    the one walk of what reads a cache's age, its prices and its last use. `parts`: 1, over the log's tail and no further."""
    for lines in [log_tail(path)[::-1]] if parts else log_parts(path):
        for line in reversed(lines):
            for needle in needles:       # no `any`: a log has tens of thousands of lines
                if needle in line:
                    yield line
                    break


def entries_back(path, *needles, parts=None):
    """The lines `lines_back` gives that parse as JSON objects, as dicts. What a reader does with an entry that lacks what
    it wants is its own."""
    for line in lines_back(path, *needles, parts=parts):
        with contextlib.suppress(ValueError):
            entry = json.loads(line)
            if isinstance(entry, dict):
                yield entry


def entries_since(path, since, *needles):
    """(when it was written, the entry) of each line of a session's log after `since` that holds one of `needles`, newest
    first, read back as far as that time and only as far as the caller asks for more. Only those lines are parsed, and of
    each part of the log one for its time: a stretch that holds none of them ends the walk too."""
    for lines in log_parts(path):
        for line in reversed(lines):
            for needle in needles:
                if needle in line:
                    break
            else:
                continue
            try:
                entry = json.loads(line)
                at = moment(entry["timestamp"].replace("Z", "+00:00"))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            if at <= since:
                return
            yield at, entry
        oldest = next((at for _, at in map(kind_and_time, lines) if at), None)
        if oldest and oldest <= since:
            return


def text_in(content):
    """The first text a message's content holds; "" when it holds none."""
    if isinstance(content, str):
        return content
    return next((str(block["text"]) for block in content or [] if block.get("type") == "text"
                 and str(block.get("text") or "").strip()), "")


def typed(role, text):
    """A message that a person typed: of role user, and not one a program wrote (a few are logged as role user)."""
    return role == "user" and not text.startswith(NOT_TYPED)


def classify(text, pings, ours=()):
    """Which of our messages this is: `ping`, keep-warm: the text of the settings (`pings`, from `our_texts`), or our
    mark with the phrase of every default text; `told`, one that carries a signal before it (the work it asks for, not a
    ping); `goal`, a goal ping, a wake or a signal (`ours`: every text of ours, from `patterns_of`); None: not ours. The mark
    alone is not enough: an agent may write about a project of this name."""
    if text.startswith(OUR_MARKS) and ALTHOUGH in text:
        return "told"
    if any(p.match(text) for p in pings) or text.startswith(OUR_MARKS) and PINGS_ONLY in text:
        return "ping"
    if not any(p.match(text) for p in ours):
        return None
    # a signal before a ping in words that do not ask for no tool call: `deliver` puts no ALTHOUGH between them
    return "told" if not GIVES_WORK.search(text) and any(p.search(text) for p in pings) else "goal"


def sent_mark(text):
    """What `pings.json` keeps of a message we sent, to know it again in a log: none of its words."""
    return hashlib.sha1(one_line(text).encode("utf-8", "replace")).hexdigest()[:12]


def told_by_ours(text, goal):
    """Whether the texts we ship are enough to know this ping of ours again (`goal`: a goal ping), whatever the settings say
    by then."""
    kind = classify(text, *patterns_of({"ping_text": PING_TEXT, "goal_text": GOAL_TEXT}))
    return kind == "goal" and OUR_MARKS[1] in text if goal else kind in ("ping", "told")


def is_ping(text, pings):
    """Whether a message is one of our keep-warm pings. The one test of `ping_billed`."""
    return classify(text, pings) == "ping"


def write_kind(usage):
    """5m or 1h, by what the cache write cost beside the input price; None when it does not say."""
    try:
        cost = usage["cost"]
        short = cost["cacheWrite"] / usage["cacheWrite"] < SHORT_RATIO * cost["input"] / usage["input"]
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return None
    return "5m" if short else "1h"


def typed_messages(path):
    """The messages the owner typed into the session, newest first, as (the log's message, its text, when it was logged or
    None), from the log's tail alone: a quote of him counts no further back. Heartbeats, agent messages and finished
    commands are logged as `custom_message`; a few programs' messages are of role user too."""
    for entry in entries_back(path, b'"user"', parts=1):
        try:
            message = entry["message"]
            text = text_in(message.get("content"))
            if typed(message["role"], text):
                at = str(entry.get("timestamp")).replace("Z", "+00:00")
                yield message, text, at if _is_time(at) else None
        except (AttributeError, KeyError, TypeError):
            continue


def typed_after(path, since, newest=False):
    """When the owner first typed into a session after `since`, by its log; None: he did not. Read back as far as that time, not
    only the tail: the turn that answers him may have written more than a tail after his message. `newest`: when he last
    did, read back only as far as that message. A line with no time of its own has its message's."""
    def when(line):
        with contextlib.suppress(ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError):
            entry = json.loads(line)
            message = entry.get("message") or {}
            at = (moment(entry["timestamp"].replace("Z", "+00:00")) if "timestamp" in entry
                  else datetime.fromtimestamp(message["timestamp"] / 1000).astimezone())
            return at, typed(message.get("role"), text_in(message.get("content")))
        return None, False

    first = None
    for lines in log_parts(path):
        times = [at for at, his in (when(line) for line in lines if b'"user"' in line) if his and at > since]
        if times and newest:
            return max(times)
        first = min([*times, *filter(None, [first])], default=None)
        oldest = next((at for at, _ in map(when, lines) if at), None)
        if oldest and oldest <= since:
            break
    return first


def quoted(words, text, newest):
    """Whether `words` are the owner's message `text`: whole (any length: 'Yes'; the sentence mark at its end left out) only
    where it is the newest he typed in that session, else a part of at least MIN_WORDS characters of it. Spaces made
    one, case left out."""
    words, text = one_case(words), one_case(text)
    whole = words.rstrip(SENTENCE_ENDS).rstrip()
    return newest and bool(whole) and whole == text.rstrip(SENTENCE_ENDS).rstrip() or len(words) >= MIN_WORDS and words in text


def one_case(text):
    """A message as two are compared: spaces made one, case left out."""
    return " ".join(text.split()).lower()


def typed_before_tail(path, text):
    """Whether a message of role user with this text (as `one_case` has it) stands in a session's log before its tail.
    Read from the start and only as far as the first: the opening message is near it."""
    try:
        with open(path, "rb") as handle:
            tail = handle.seek(0, os.SEEK_END) - LOG_TAIL
            handle.seek(0)
            while handle.tell() < tail:
                line = handle.readline()
                if b'"user"' in line:
                    with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
                        message = json.loads(line)["message"]
                        if message["role"] == "user" and one_case(text_in(message.get("content"))) == text:
                            return True
    except (OSError, TypeError):
        pass
    return False


def owner_via(own, words):
    """(who, None, when he typed it) for a session that carries the owner's word, (None, why, None) for any that may not say it
    is the owner: a depth-0 Prime lead of this machine's list, no T3 thread, that quotes `words` of a message he typed in
    its own log (the newest that holds them)."""
    whose = owner()
    try:
        row = next((row for row in prime_rows(timeout=SEND_TIMEOUT) if row.get("sessionId") == own), None)
    except Exception:
        return None, f"session {own} may not say it is {whose}: the list of sessions cannot be read", None
    first = (row or {}).get("firstMessage")
    is_not = ("is not a listed Prime session" if row is None else "is a sub-agent" if row.get("rlmDepth") != 0 else
              "is a T3 thread" if isinstance(first, str) and first.startswith(WORKER_OPENS) else None)
    if is_not:
        return None, f"session {own} {is_not}: it may not say it is {whose}", None
    path, first = row.get("sessionFile"), one_case(first) if isinstance(first, str) else None
    before = first is not None and typed_before_tail(path, first)
    said = [(text, at) for _, text, at in typed_messages(path)]
    same = [number for number, (text, _) in enumerate(said) if one_case(text) == first]
    if same and not before:
        del said[same[-1]]               # the opening message, the oldest with its text: a program may have written it
    found = [at for number, (text, at) in enumerate(said) if quoted(words or "", text, number == 0)]
    if not found:
        return None, (f"session {own} may not say it is {whose}: quote the message of {whose} that says it "
                      f'(--words "<his newest message whole, or {MIN_WORDS} or more characters of one he typed>"). {for_owner(ASK_AGAIN)}'), None
    name = printable(one_line(row.get("sessionName") or "")) or own[:8]
    return f'{whose} via {name}: "{" ".join(words.split())[:QUOTE_LONGEST]}"', None, found[0]


def price(usage, part):
    """What one token of `part` ("cacheRead", "cacheWrite") cost in this reply; None when it does not say."""
    try:
        return usage["cost"][part] / usage[part] or None
    except (ArithmeticError, KeyError, TypeError):
        return None


def ping_billed(path, pings=(), model=None, parts=None):
    """(what the newest keep-warm ping of ours that fits was billed, the tokens of that request), from a session's log;
    None where none does. Its first answer says it, a request that failed being none. It fits when that answer called no
    tool, read more from the cache than it wrote (else it was a rebuild) and was made on `model`; any other, and one that
    carried a signal, is passed over for the one before it. `pings`: as `is_ping` has it; `parts`: as `lines_back` has it."""
    after = []                           # the lines since the message before them, newest first
    for line in lines_back(path, b'"assistant"', b'"user"', b'"agent_message"', parts=parts):
        if b'"user"' not in line and b'"agent_message"' not in line:
            after.append(line)           # a reply: parsed only where a ping stands before it
            continue
        with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
            role, text = said(json.loads(line))
            if role not in ("user", "agent"):
                after.append(line)       # a reply that holds the word
                continue
            answers, after = reversed(after), []
            if is_ping(text, pings) and (billed := answer_billed(answers, model)):
                return billed
    return None


def answer_billed(lines, model):
    """(what it was billed, its tokens) of the first answer in these lines, oldest first; None: it does not fit, as
    `ping_billed` has it, or there is none."""
    for line in lines:
        with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
            entry = json.loads(line)
            role = said(entry)[0]
            if role == "work":
                return None              # an answer that called a tool is work, not what a ping costs
            if role != "assistant":
                continue
            reply = entry["message"]
            usage = reply["usage"]
            if reply.get("model") != model or not (usage.get("cacheRead") or 0) > (usage.get("cacheWrite") or 0):
                return None
            cost = usage["cost"]
            billed = cost.get("total") or sum(value for value in cost.values() if type(value) in (int, float))
            tokens = sum(usage[part] for part in ("input", "cacheRead", "cacheWrite"))
            return (billed, tokens) if billed else None
    return None


def last_write(path, pings=(), pinged=True):
    """(on the 5-minute cache?, when that write was, pays), as a session's log tells it:
    what Anthropic billed for the newest cache write, however far back. None when the log does not say, and the session is then treated as on 1 hour.
    `pays`: how many pings, each a read of the whole context at r a token, cost what one rebuild costs over a read,
    w - r: the context's size is on both sides, so (w - r) / r; where the log holds a ping of ours that fits
    (`ping_billed`), on the model of that write, that ping was billed more than a read (it writes a few hundred tokens and
    answers): (w - r) x the context / its bill. None without both prices. `pinged`: whether a ping of ours is known; if
    not, one is looked for in the tail alone."""
    read = None
    for line in lines_back(path, b'"assistant"'):
        try:
            reply = json.loads(line)["message"]
            if reply["role"] != "assistant":
                continue
            usage = reply["usage"]
            if not (usage["cacheRead"] or usage["cacheWrite"]):
                continue                 # a request that failed, or one that never touched the cache
            if reply["provider"] != "anthropic":
                return None
            at = datetime.fromtimestamp(reply["timestamp"] / 1000).astimezone()
            read = read or price(usage, "cacheRead")
            if usage["cacheWrite"]:
                kind = write_kind(usage)
                if kind is None or not usage["cost"]["input"]:
                    return None          # an older write may be of the other cache; no input price: it does not say
                write = usage["cost"]["cacheWrite"] / usage["cacheWrite"]
                ping = ping_billed(path, pings, reply.get("model"), None if pinged else 1) if read and write > read else None
                pays = (write - read) * ping[1] / ping[0] if ping else (write - read) / read if read else None
                return kind == "5m", at, pays if pays and write > read else None
        except (ArithmeticError, KeyError, OSError, TypeError, ValueError):
            continue                     # not a reply of ours
    return None


def answered_at(entry):
    """When the request of this reply was sent; None: it was not answered. It has tokens, and one that broke off counts only
    where it used the cache."""
    reply = entry["message"]
    usage = reply["usage"]
    if usage.get("cacheRead") or usage.get("cacheWrite") or usage.get("input") and said(entry)[0] != "failed":
        return datetime.fromtimestamp(reply["timestamp"] / 1000).astimezone()
    return None


def cache_used(path):
    """(when the last request that was answered was sent, what broke the cache since: the first `broken_by`, or None), the
    one reading of a cache's age, for any provider. One that reports no cache tokens counts too: some providers never report
    a write, and it may have made the cache anew; one that failed does not. The order in the log decides, not the times; of the changes of
    model only the newest counts: one taken back broke nothing. Read back as far as that request, however much was written
    after it. None: no request in the log reports cache tokens, so it says nothing of a cache, or it cannot be read."""
    after, changed, found = [], False, None      # `after`: what may have broken it, newest first
    for line in lines_back(path, b'"assistant"', b'"session_state"', b'"compaction"', b'"model_change"'):
        with contextlib.suppress(ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError):
            entry = json.loads(line)
            if entry["type"] == "message":
                reply = entry["message"]
                if reply["role"] != "assistant":
                    continue
                cached = reply["usage"].get("cacheRead") or reply["usage"].get("cacheWrite")
                if not found and (at := answered_at(entry)):
                    broke = (broken_by(one, reply.get("model")) for one in reversed(after))
                    found = at, next(filter(None, broke), None)
                if cached and found:
                    return found
            elif entry["type"] != "model_change":
                after.append(entry)
            elif not changed and _is_model(entry.get("modelId")):
                after.append(entry)
                changed = True
    return None


def is_message(entry, role):
    """Whether a log's entry, of this role by `said`, is a message that opens a turn where none runs. Of `BOOKKEEPING` only
    `goal_context` is: Prime going on with the session's own /goal."""
    return role == "user" or entry["type"] == "custom_message" and (
        entry.get("customType") == "goal_context" or entry.get("customType") not in BOOKKEEPING)


def calls_tool(line):
    """Whether a log's line is a reply that is `work` by `said`, told without parsing it; one that may have broken off is left
    to `said`."""
    return CALLS_TOOL.match(line) and b'"toolCall"' in line and b'"error"' not in line and b'"aborted"' not in line


def log_turns(path, since=None):
    """The turns of a session's log, newest first and read back only as far as the caller asks for more: each a list of
    (line, role, text), oldest first, the roles as `said` gives them, from a message after a reply that called no tool to
    the last reply before the next such message (`is_message`). One with a request that failed in it may hold more than
    one turn (`note_message`).
    Of many replies in a row that call a tool only the newest and the oldest are given. Once they span more than
    `PING_ITSELF` the turn is use whoever opened it: it is then given from the newest of them on, and nothing is read back
    any further. With `since` it is not cut there: all is read back to that time, and the newest line up to it is given too,
    which says whether a turn was running then. Where its worker was started again, that line is given as `restarted`."""
    turn, message, calls, newest = [], False, 0, None        # `message`: the line after this one is one
    for line in lines_back(path, b'"assistant"', b'"user"', b'"custom_message"', b'"session_state"'):
        before = since and (at := kind_and_time(line)[1]) and at <= since
        if calls_tool(line):
            calls, message = calls + 1, False
            if calls == 1:
                newest = answer_of(line)
            if calls > 2 and newest:
                turn[-1] = line, "work", ""
                if not since and not calls & calls - 1 and (answer := answer_of(line)) and newest[1] - answer[1] > PING_ITSELF:
                    yield turn[-2::-1]
                    return
            else:
                turn.append((line, "work", ""))
            if before:
                break
            continue
        calls = 0
        with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
            entry = json.loads(line)
            role, text = said(entry)
            opens = is_message(entry, role)
            if opens:
                moment(entry["timestamp"].replace("Z", "+00:00"))        # without a time it opens nothing
            elif broken_by(entry, None) == "restarted":
                turn.append((line, "restarted", ""))
                if before:
                    break
                continue
            elif role not in ("assistant", "work", "failed"):
                continue
            if role == "assistant" and message:
                yield turn[::-1]
                turn = []
            turn.append((line, role, text))
            message = opens
            if before:
                break
    if turn:
        yield turn[::-1]


def turn_opened(path):
    """When the present turn of a session at work was opened, by its log, read back as far as that and not only the tail: the
    one reading of it. It is the first message (`is_message`) after a reply that called no tool, after a request that failed
    and ended its turn (`failed_last`), or after its worker was started again; one that came into the running turn opens
    nothing. None: the newest turn has ended and no message came since (only a background command or sub-agents run), or the
    log does not say."""
    opened = later = None                # `later`: the role of the line after this one
    for line in lines_back(path, b'"assistant"', b'"user"', b'"custom_message"', b'"session_state"'):
        if calls_tool(line):
            later = "work"
            continue
        with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
            entry = json.loads(line)
            role = said(entry)[0]
            if is_message(entry, role):
                opened = moment(entry["timestamp"].replace("Z", "+00:00"))
                later = role or "harness"            # `failed_last` knows a message nobody wrote by this
            elif failed_last(role, later) == "assistant" or broken_by(entry, None) == "restarted":
                return opened
            else:
                later = role or later
    return opened


def answer_of(line):
    """(when the request of this reply was sent, when the reply was written) by its line of the log; None: `answered_at`
    says it was not answered."""
    with contextlib.suppress(ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError):
        entry = json.loads(line)
        if at := answered_at(entry):
            written = entry.get("timestamp")
            return at, moment(written.replace("Z", "+00:00")) if _is_time(written) else at
    return None


def turns_used(path, settings, ping, since=None, word=(), told=None):
    """The turns of a session's log, newest first, each with who opened it and whether it is use: the one rule of both, for
    `last_use` and `given_turn`. Every turn is use, but that of a goal ping that called no tool, and that of a keep-warm
    ping, however late its answer: unless it called a tool and went on for more than `PING_ITSELF` after the ping
    (`note_message` says which message opens one, `passed_over` which changes nothing). A log's first
    turns with no message before them are use. Of each:
    `opened`: when; None: before what was read;
    `ours`: by words of ours that ask for no work (`opener`), also where a ping came behind them, or by the message that
    brought the word asked about: by its `word_patterns` (`word`), or, as the settings may have other words by now, as the
    message of ours that came right after it was noted (`told`);
    `use`: by more than pings and words of ours;
    `asked`: when the owner, an agent or a wake last wrote into it, or a goal ping came that it then called a tool for;
    `replies`: (line, whether it is use, or the time of the ping where that hangs on how long it went on), for `used_at`.
    A ping of ours is known by its words, and by its mark in `pings.json` (`ping`, the session's entry there; `remember`)
    where it was sent in others than those of now or in none of its own. `since`: as `log_turns` has it."""
    patterns, goal_words = patterns_of(settings), text_starts(settings["goal_text"])
    marks = (ping or {}).get("sent")
    marks = marks if isinstance(marks, dict) else {}
    goal_ping = [re.compile(re.escape(OUR_MARKS[1])), *goal_words]
    for lines in log_turns(path, since):
        mark, tool, goal = {}, False, None                   # `goal`: when a goal ping came that no tool was called for yet
        turns = [{"opened": None, "ours": False, "use": True, "asked": None, "replies": []}]
        for line, role, text in lines:
            turn = turns[-1]
            if role == "restarted":
                end_turn(mark)
                continue
            if role in ("assistant", "work", "failed"):
                note_reply(mark, role)
                tool = tool or role == "work"
                if role != "failed":
                    mark["turn"] = role == "work" and (mark.get("turn") or True)
                if role == "work" and goal:
                    turn["asked"], goal = goal, None
                by = mark.get("opened", "real")
                turn["replies"].append((line, turn["use"] or by == "ours" or tool and (by == "real" or moment(mark["asked_at"]))))
                continue
            if passed_over(mark, role):
                continue
            entry = json.loads(line)
            at = moment(entry["timestamp"].replace("Z", "+00:00"))
            sent = marks.get(sent_mark(text)) if marks and role in ("user", "agent") else None
            sent = sent if sent in ("ping", "goal") else None
            opens = note_message(mark, entry, role, text, patterns, goal_words, sent)
            by = opener(mark["pending"], text, goal_words)
            brought = brings(role, text, word) or bool(told) and role == "agent" and text.startswith(OUR_MARKS) and (
                told < at <= told + WORD_COMES and not GIVES_WORK.match(text))
            led = role == "agent" and classify(text, *patterns) == "told"        # a ping behind words of ours
            if opens:
                tool, goal = False, None
                turn = {"opened": at, "ours": brought or led or not sent and by == "ours", "use": False, "asked": None, "replies": []}
                turns.append(turn)
            if sent == "goal" or not sent and mark["pending"] == "goal" and any(pattern.search(text) for pattern in goal_ping):
                goal = None if brought else at
            elif not sent and by == "real":
                turn["use"] = True
                if role in ("user", "agent") and not brought:
                    turn["asked"], goal = at, None
        yield from reversed(turns)


def used_at(turn):
    """When the last answered request (`answered_at`) that is use was sent in this turn of `turns_used`; None: none was."""
    for line, use in reversed(turn["replies"]):
        if use and (answer := answer_of(line)) and (use is True or answer[1] - use > PING_ITSELF):
            return answer[0]
    return None


def last_use(path, settings, ping, modified):
    """When a session was last used, the one reading of it: when the last answered request was sent in the newest turn that is
    use (`turns_used`, `used_at`). A log with only pings gives its oldest answered request. Where the log tells nothing: the
    `since` of our last `ping`, as the list's time (`modified`) moves with each ping; that time only where there is none."""
    oldest = None
    for turn in turns_used(path, settings, ping):
        if at := used_at(turn):
            return at
        oldest = next((answer[0] for answer in (answer_of(line) for line, _ in turn["replies"]) if answer), oldest)
    return oldest or (moment(ping["since"]) if ping else modified)


def said(entry):
    """(role, text) of one line of a session's log. Beyond the log's own roles: `agent`, another agent's message;
    `finished`, a background command that ended; `work`, a reply that calls a tool; `failed`, a request that broke off,
    whatever it had said by then: the harness tries it again in the same turn (`failed_last`); None: nobody wrote it. A
    reply that was `aborted` ends its turn also where it was calling a tool: the call never ran, and its words answer nothing."""
    if entry["type"] == "message":
        content = entry["message"].get("content")
        role, text = entry["message"]["role"], text_in(content)
        if role == "assistant" and entry["message"].get("stopReason") == "error":
            role = "failed"
        elif role == "assistant" and isinstance(content, list) and any(
                block.get("type") == "toolCall" for block in content):
            if entry["message"].get("stopReason") == "aborted":
                return role, ""
            role = "work"
        return role, text
    if entry.get("customType") == "agent_message":
        return "agent", str((entry.get("details") or {}).get("message") or text_in(entry.get("content")))
    if entry.get("customType") == "async_bash_completion":
        return "finished", ""
    return None, ""                      # a heartbeat: nobody wrote it to the session, and nothing happened


def failed_last(role, after):
    """The role of an entry, by that of the next one in the log (`after`): a request that `failed` was the end of its turn,
    as an `assistant` reply is, where a message opens the next one. Followed by work, or by nothing yet, it is not."""
    return "assistant" if role == "failed" and after in ("user", "agent", "finished", "harness") else role


def log_after(path, mark, *needles):
    """What was said in a session after `mark`, by its log, newest first, as (time, role, text), the roles as `said` gives
    them, a tool's result left out: read back as far as that time, and only as far as the caller asks for more. `needles`:
    only the lines holding one of these."""
    later = None
    for at, entry in entries_since(path, mark, *needles or (b'"assistant"', b'"user"', b'"agent_message"', b'"async_bash_completion"')):
        try:
            role, text = said(entry)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue                     # not a message
        yield at, failed_last(role, later), text
        later = role or later


def context_of(path):
    """The tokens of a session's last request, as the newest reply in its log says that has them, however much was written
    after it; None: none does, or the context was compacted after that reply."""
    for entry in entries_back(path, b'"compaction"', b'"assistant"'):
        if entry.get("type") == "compaction":
            return None
        if held := prompt_of(entry):
            return held
    return None


def prompt_of(entry):
    """The tokens a request held (input, cache read and write), by its reply in the log; None: no reply, or a request that
    failed, which says 0."""
    with contextlib.suppress(KeyError, TypeError, ValueError):
        reply = entry["message"]
        parts = [reply["usage"][part] for part in ("input", "cacheRead", "cacheWrite")]
        if reply["role"] == "assistant" and all(type(part) is int for part in parts):
            return sum(parts) or None
    return None


def model_of(path):
    """The model a session runs on: the newer in its log of the last reply's and the last `model_change`, which the harness
    does not write each time the model changes. Read back past the tail where that has neither; None: neither."""
    for entry in entries_back(path, b'"assistant"', b'"model_change"'):
        reply = entry.get("message")
        if isinstance(reply, dict) and reply.get("role") == "assistant" and _is_model(reply.get("model")):
            return reply["model"]
        if entry.get("type") == "model_change" and _is_model(entry.get("modelId")):
            return entry["modelId"]
    return None


def _is_model(text):
    return isinstance(text, str) and bool(text)


def kind_and_time(line):
    """(the type of a log line, when it was written); (None, None): it does not say both."""
    with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
        entry = json.loads(line)
        return entry["type"], moment(entry["timestamp"].replace("Z", "+00:00"))
    return None, None


def compacted_at(path, since=None, until=None):
    """When the session was last compacted, by the newest `compaction` entry of its log, of those up to `until` where that
    is given; None: not since `since` (without it: never). Read backwards by `log_parts`, as far as that time and not only
    the tail: a long busy stretch may have written more than a tail after it."""
    for lines in log_parts(path):
        for line in reversed(lines):
            if b'"compaction"' in line:
                kind, at = kind_and_time(line)
                if kind == "compaction" and (not until or at <= until):
                    return at if not since or at > since else None
        oldest = since and next((at for _, at in map(kind_and_time, lines) if at), None)
        if oldest and oldest <= since:
            return None
    return None


def after_compaction(path):
    """(whether the session's log holds a compaction, the tokens of the first request after the newest one; None: none
    yet). Read back as far as that compaction."""
    later = []
    for line in lines_back(path, b'"compaction"', b'"assistant"'):
        if b'"compaction"' in line and kind_and_time(line)[0] == "compaction":
            break
        later.append(line)
    else:
        return False, None
    for line in reversed(later):
        with contextlib.suppress(ValueError):
            if held := prompt_of(json.loads(line)):
                return True, held
    return True, None


def names_in(settings, key):
    """The file names of a setting that is a list of them; any other value names none."""
    names = settings.get(key)
    return names if isinstance(names, list) and all(isinstance(name, str) for name in names) else []


def handoff_file(settings):
    """The setting `handoff_file` as it was written: a name may hold two spaces in a row; "" where it is not set."""
    file = settings.get("handoff_file")
    return file if isinstance(file, str) and file.strip() else ""


def compacted_text(settings):
    """What a lead is told after a compaction."""
    file = handoff_file(settings)
    return COMPACTED_TEXT.replace("{what}", f"{printable(file)} and your" if file else "your notes and")


def opened_records(path, settings):
    """Whether the session opened its `handoff_file` since its last compaction: a tool call after the newest `compaction`
    entry of its log whose arguments hold the bare file name, in any folder and any case. Read backwards as `compacted_at`
    does; a reply that only speaks of it is none. Without that setting never: nothing says what it should have read."""
    # as it stands in the arguments, letters such as an umlaut as they are: escaped, their case would count
    name = json.dumps(PureWindowsPath(handoff_file(settings)).name, ensure_ascii=False)[1:-1].lower()
    if not name:
        return False
    for lines in log_parts(path):
        for line in reversed(lines):
            if b'"compaction"' not in line and b'"toolCall"' not in line:
                continue
            with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
                entry = json.loads(line)
                moment(entry["timestamp"].replace("Z", "+00:00"))        # without a time `compacted_at` passes it over too
                if entry["type"] == "compaction":
                    return False
                if said(entry)[0] == "work" and any(
                        block.get("type") == "toolCall" and name in json.dumps(block.get("arguments"), ensure_ascii=False).lower()
                        for block in entry["message"]["content"]):
                    return True
    return False


def harness_goal(path):
    """Whether the newest `thread_goal_state` entry of the session's log says its own /goal is active. Read
    backwards as far as that entry and not only the tail: a long stretch may have written more than a tail after it."""
    for lines in log_parts(path):
        for line in reversed(lines):
            if b"thread_goal_state" in line:
                with contextlib.suppress(KeyError, TypeError, ValueError):
                    entry = json.loads(line)
                    if entry["customType"] == "thread_goal_state":
                        return entry["data"]["active"] is True
    return False


def works_on(session):
    """Whether it is at work under its own active /goal: Prime begins its next turn as the last one ends, so no check finds
    its turn ended. Not while it is compacted or waits for its quota."""
    return session.get("activity", "idle") != "idle" and not session.get("halted") and harness_goal(session.get("file"))


def works_again(role, text, pings, goals=True, but=()):
    """Whether this message makes a session work again, as `written_since` has it."""
    return typed(role, text) or (
        role == "agent" and text.startswith(OUR_MARKS) and (goals and text.startswith(OUR_MARKS[1]) or "; continue" in text)
        and not is_ping(text, pings) and not any(pattern.search(text) for pattern in but))


def written_since(path, since, pings, until=None, goals=True, but=()):
    """Whether the session works again since then (a cold answer's debt does not outlive the wake): the owner typed, a
    wake (`CacheWarmer: <what>; continue`) or, with `goals`, a goal ping of ours came (no signal, stuck line or keep-warm
    ping of ours: `pings` are the patterns of those, as `is_ping` has them). `until`: only what came by then. `but`: a
    message of ours that holds one of these is none: the word asked about rode on it (noted just before it is sent)."""
    return any(works_again(role, text, pings, goals, but) for at, role, text in log_after(path, since, b'"user"', b'"agent_message"')
               if not until or at <= until)


def given_turn(path, since, settings, ping=None, word=(), told=None):
    """Whether something gave the session a turn since then, by the rule `last_use` goes by (`turns_used`, which has `ping`,
    `word` and `told`): a turn opened after it that is use, answered yet or not, or a message of the owner, an agent or a wake, or a
    goal ping it worked on, into any turn. Words of ours that ask for no work give none, however long it worked on them, and
    nor does the turn that brought `word`: the word asked about rode on it (noted just before it is sent)."""
    for turn in turns_used(path, settings, ping, since, word, told):
        if turn["asked"] and turn["asked"] > since:
            return True
        if turn["opened"] and turn["opened"] > since and not turn["ours"] and (turn["use"] or used_at(turn)):
            return True
    return False


def left_cold(path, entry, settings, ping=None):
    """Whether a lead compacted on the word of its last keep-warm ping and nothing has given it a turn after that
    compaction (`given_turn`; `ping`: its entry in `pings.json`): it stays past its limit, as one that did not obey.
    What came during the audit does not count, nor does a size signal, whenever it is sent or read; but the owner's
    message or a wake ends the word (`word_before`), and so does any turn where the compaction came over `COMPACT_WITHIN`
    after it: it was then at other work."""
    field = max((field for field in LAST_WARM if entry.get(field)), key=lambda field: moment(entry[field]), default=None)
    if not field:
        return False
    told = moment(entry[field])
    compactions = [at for at, line in entries_since(path, told, b'"compaction"') if line.get("type") == "compaction"]     # newest first
    if not compactions or word_before(entry, path, settings, compactions[0])[0] != field:
        return False
    since = compactions[-1] if compactions[-1] - told <= COMPACT_WITHIN else told
    return not given_turn(path, since, settings, ping, word_patterns(settings, field), told)


def start_tokens(path, patterns):
    """What a session's first reply held (input, cache read and write) where the daily measurement ends its start: its
    first reply with text and no tool call, or the `START_STEPS`th step (`measure_line` says which; the one definition).
    Read from the head of the log as far as that. None: it has not ended yet, or the log does not say."""
    mark = {}
    try:
        with open(path, "rb") as handle:
            for line in handle:
                if not line.endswith(b"\n"):
                    break                # still being written
                try:
                    measure_line("", json.loads(line), mark, patterns)
                except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
                    continue
                if mark.get("start", {}).get("done"):
                    return mark["start"]["context_after"] or None
    except (OSError, TypeError):
        pass
    return None


def is_busy(row):
    return row.get("activity") != "idle" or any(row.get(flag) for flag in BUSY_FLAGS)


def _session(row, state, pings, minute):
    """One row of prime-agent's list as ours; None when it is not a running Prime session itself."""
    if row.get("rlmDepth") != 0 or row.get("lifecycle") != "live":
        return None
    session_id, active = row["sessionId"], row["id"]
    if not (isinstance(session_id, str) and isinstance(active, str)):
        raise TypeError("id")
    folders = [part for part in re.split(r"[\\/]", (row.get("cwd") or "").removeprefix("\\\\?\\")) if part]
    session = {"sessionId": session_id, "id": active, "file": row.get("sessionFile"),
            "name": printable(one_line(row.get("sessionName") or "")) or session_id[:8],     # one log line
            "project": printable(folders[-1]) if folders else "", "activity": "working" if is_busy(row) else "idle",
            "modified": moment(row["modified"]), "folder": row.get("cwd"),
            "halted": any(row.get(flag) for flag in HALTED_FLAGS)}
    session["written"] = session["modified"]      # the log's last write
    session["last_use"] = last_use(row.get("sessionFile"), state["settings"], pings.get(session_id), session["written"])
    used = cache_used(row.get("sessionFile"))
    if used:                             # the cache's time runs from the request, not from a later log write
        session["modified"], session["broken"] = used
    # without a request that used the cache there is no write to look for
    last = used and last_write(row.get("sessionFile"), patterns_of(state["settings"])[0], session_id in pings)
    entry = state["registered"].get(session_id, {})
    # its first message is only looked at, never kept or shown. Only the owner's switch warms it, not registering.
    first = row.get("firstMessage")
    session["thread"] = isinstance(first, str) and first.startswith(WORKER_OPENS)    # T3's, switched on or not
    if session["thread"] and not state["owner_set"].get(session_id, {}).get("on"):
        session["worker"] = True
    clients = row.get("attachedClients")         # terminals attached to it; None: the row does not say
    session["clients"] = clients if isinstance(clients, int) else None
    declared = entry.get("cache")        # what it registered wins over the guess, until a later write says what it is
    if declared and last and last[1] > moment(entry["at"]):
        declared = None
    session.update(cache=declared or (("5m" if last[0] else "1h") if last else None),
                   cache_from="declared" if declared else "detected" if last else "unknown")
    short = session["cache"] == "5m"
    if short:
        session["short"] = True
    session["minute"] = minute and not short     # a 1-hour one the minute check pings, not the 15-minute one
    if last and last[2] and not short and not last[0]:       # the prices of the other cache would say something else
        every = pings.get(session_id, {}).get("every")
        least = ping_window(session)[0] / timedelta(minutes=1)                  # no real spacing is shorter
        if not (isinstance(every, (int, float)) and least <= every <= 24 * 60):
            every = MINUTE_SPACING if session["minute"] else SPACING
        session["pays"] = timedelta(minutes=every * last[2])
    held = [at for at in (state["parked"].get(session_id), ((state["goals"].get(session_id) or {}).get("paused") or {}).get("at"))
            if _is_time(at)]
    if held:                             # his newest message since the earlier of the two ends each that is older than it
        session["typed"] = typed_after(row.get("sessionFile"), min(map(moment, held)), newest=True)
    session["left_cold"] = left_cold(row.get("sessionFile"), state["handoff"].get(session_id, {}), state["settings"],
                                     pings.get(session_id))
    return session


class PrimeClosed(RuntimeError):
    """Prime is not open: its background program does not run, so there is no session. No failure of a check."""


def is_closed(done):
    """Whether this call of prime-agent failed only because Prime is not open, by what it printed."""
    if done.returncode != 1:
        return False
    said = done.stdout + done.stderr
    return ("Failed to connect to the Prime Agent daemon" in said
            and ("ENOENT" in said or "ECONNREFUSED" in said))


def prime_rows(everything=False, timeout=60):
    """The rows of prime-agent's session list (`everything`: the saved ones too). A failed call raises, with its exit
    code only: its output carries first messages. PrimeClosed: Prime is not open."""
    done = prime("sessions", "--json", *(["--all"] if everything else []), timeout=timeout)
    if is_closed(done):
        raise PrimeClosed(NOT_OPEN)
    if done.returncode != 0:
        raise RuntimeError(f"prime-agent sessions failed (exit {done.returncode})")
    return json.loads(done.stdout)["sessions"]


def not_open():
    """Whether Prime is not open, asked for after another call of prime-agent failed; False where that cannot be read."""
    try:
        prime_rows(timeout=SEND_TIMEOUT)
    except PrimeClosed:
        return True
    except Exception:
        pass
    return False


def read_jobs():
    """Keep in JOBS when each session's scheduled jobs run next, for this check and all that list the sessions before the
    next one. A reading that fails is kept as `failed`, with no jobs, and said once; no jobs at all: no file. While Prime
    is not open the file stays as it is. Nothing else of a job is kept: its prompt is the session's own."""
    jobs, failure = {}, None
    try:
        done = prime("schedule", "list", "--json", timeout=JOBS_TIMEOUT)
        listed = (json.loads(done.stdout).get("jobs") or []) if done.returncode == 0 else []
        if done.returncode != 0:
            failure = f"exit {done.returncode}"
        elif not isinstance(listed, list):
            failure = "no list of jobs"
    except subprocess.TimeoutExpired:
        failure = "timeout"
    except Exception as error:           # its name only: the output carries prompts
        failure = type(error).__name__
    if failure and not_open():
        return
    for job in () if failure else listed:
        with contextlib.suppress(ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError):
            key, at = job["sessionId"], job["nextRunAt"]
            # a quota pause's job is no known wake: one was seen still active two days after its time
            if job["status"] == "active" and job.get("source") != "quota_resume" and isinstance(key, str) and job_time(at):
                jobs.setdefault(key, []).append(at)
    try:
        if failure and not load_kept(JOBS).get("failed"):
            log(f"scheduled jobs not read ({failure}): sessions are warmed as without them")
        if jobs or failure:
            _write_json(JOBS, {"read_at": local_now().isoformat(), "jobs": jobs, **({"failed": True} if failure else {})})
        else:
            (HOME / JOBS).unlink(missing_ok=True)
    except OSError as error:
        log(f"{JOBS} not written: {type(error).__name__}")


def job_time(text):
    return moment(text.replace("Z", "+00:00"))


def load_jobs(now):
    """{session id: the times its scheduled jobs run next}, as the last 15-minute check kept them (`read_jobs`); {} when
    that is over JOBS_FRESH ago or does not read."""
    kept = load_kept(JOBS)
    try:
        if not -timedelta(seconds=CLOCK_SLACK) <= now - moment(kept["read_at"]) <= JOBS_FRESH:
            return {}
        return {key: [job_time(at) for at in times] for key, times in kept["jobs"].items()}
    except (ArithmeticError, AttributeError, KeyError, OSError, TypeError, ValueError):
        return {}


def load_tabs(now):
    """{session id: when a check last saw a terminal attached to it}, as `note_tabs` keeps them; an entry that is no time, or
    one ahead of the clock, is left out."""
    tabs = {}
    for key, at in load_kept(TABS).items():
        with contextlib.suppress(ArithmeticError, OSError, TypeError, ValueError):
            if (seen := moment(at)) <= now + timedelta(seconds=CLOCK_SLACK):
                tabs[key] = seen
    return tabs


def note_tabs(running, recovering, now):
    """Keep in TABS, for `no_tab`, when each running session was listed with a terminal attached: that time and nothing else.
    One that is not listed any more is dropped once its time is over KEPT ago."""
    seen = {session["sessionId"]: session["listed"] for session in running
            if (session.get("clients") or 0) >= 1 and session.get("listed")}
    if not seen and not (HOME / TABS).exists():
        return
    with _locked():                      # the other check writes this file too, and may have listed them later
        kept = load_tabs(now)
        listed = {*(session["sessionId"] for session in running), *recovering}
        tabs = {key: at for key, at in kept.items() if key in listed or now - at <= KEPT}
        tabs.update({key: max(at, tabs.get(key, at)) for key, at in seen.items()})
        if tabs != kept:
            _write_json(TABS, {key: at.isoformat() for key, at in tabs.items()})


def used_before(path, restart):
    """Whether a request was answered before this entry of a session's log: read from its start, where the first one is."""
    with contextlib.suppress(OSError, TypeError), open(path, "rb") as handle:
        for line in handle:
            if b'"session_state"' in line:
                with contextlib.suppress(ValueError):
                    if json.loads(line) == restart:
                        return False
            if b'"assistant"' in line and answer_of(line):
                return True
    return False


def no_tab(session, tabs):
    """Whether a listed session has no terminal attached, the one reading of it: Prime counts exactly 0, and that can be
    trusted. After its worker was started again Prime counts 0 with the tab still open, so from a restart on, one with an
    answered request before it, a 0 says nothing until a check has seen a terminal on it again (`tabs`, by `load_tabs`).
    Its log is read only for a 0, and for a restart no further back than that time."""
    count = session.get("clients")
    if type(count) is not int or count != 0:
        return False
    path, seen = session.get("file"), tabs.get(session["sessionId"], datetime.min.replace(tzinfo=timezone.utc))
    # the newest is enough: what was answered before an older one was answered before it too
    restart = next((entry for _, entry in entries_since(path, seen, b'"session_state"')
                    if broken_by(entry, None) == "restarted"), None)
    return restart is None or not used_before(path, restart)


def list_sessions(timeout=60):
    """(the running Prime sessions: no sub-agents, nothing saved or archived; how many rows were unreadable; the ids of the
    leads the daemon gives as `lifecycle: recovering`, which are not running yet: nothing is sent to one)."""
    listed = local_now()                 # before the call: what a log gained while it ran counts as since then (`went_on`)
    rows = prime_rows(timeout=timeout)
    try:
        state = load_state()
    except (AttributeError, OSError, ValueError):
        state = default_state()          # whoever acts on the state reads it again, and fails there
    try:
        pings = load_pings()
    except OSError:
        pings = {}
    found, unreadable, recovering, minute, jobs = [], 0, [], minute_pings(), load_jobs(local_now())
    for row in rows:
        try:
            session = _session(row, state, pings, minute)
            if isinstance(row, dict) and row.get("rlmDepth") == 0 and row.get("lifecycle") == "recovering":
                recovering.append(row.get("sessionId"))
        except (AttributeError, KeyError, TypeError, ValueError):
            unreadable += 1
            continue
        if session:
            session["jobs"], session["listed"] = jobs.get(session["sessionId"], []), listed
            found.append(session)
    return found, unreadable, recovering


def list_to_send(stop, timeout=SEND_TIMEOUT):
    """`list_sessions` for a check that is to send: one list that hangs must not cost the round its pings and wakes, so
    it is asked for once more, unless `stop` (on the monotonic clock) has passed. A list that fails is not."""
    try:
        return list_sessions(timeout=timeout)
    except subprocess.TimeoutExpired:
        if time.monotonic() >= stop:
            raise
    return list_sessions(timeout=timeout)


# ---- what CacheWarmer needs ------------------------------------------------------------------------------------

def cache_is_long():
    """Set in this process, or for the Windows user: what the prime-agent daemon reads when it starts."""
    if os.environ.get(CACHE_VAR) == "long":
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return winreg.QueryValueEx(key, CACHE_VAR)[0] == "long"
    except (ImportError, OSError):
        return False


def uid():
    return os.getuid()                   # not there on Windows: asked only on macOS


def in_crontab():
    """The line install.py prints where there is no systemd, put there by the user."""
    code, text = command("crontab", "-l")
    if code != 0:
        return False
    script = re.compile(r"cachewarmer\.py\S* check\b")
    return any(script.search(line) for line in text.splitlines() if not line.lstrip().startswith("#"))


def task_exists(task=TASK):
    if sys.platform == "darwin":
        return command("launchctl", "print", f"gui/{uid()}/{AGENT}")[0] == 0
    if sys.platform != "win32":
        timer = all(command("systemctl", "--user", question, TIMER)[0] == 0
                    for question in ("is-enabled", "is-active"))
        return timer or in_crontab()
    try:
        done = subprocess.run(["schtasks", "/query", "/tn", task], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=30, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def _prime_listed():
    try:
        sessions, unreadable, _ = list_sessions()
    except FileNotFoundError:
        if sys.platform == "win32":
            how = ("run `setx CACHEWARMER_PRIME <its full path>` and sign out and in again, so that the task and the "
                   "tray see it too.")
        else:
            how = ("add `export CACHEWARMER_PRIME=<its full path>` to your shell profile and run install.py again from "
                   "a new shell, so that the check and the tray get it too.")
        return False, f"prime-agent: not found. Install it, or {how}"
    except PrimeClosed:
        return True, "prime-agent: found, not open now: its sessions are kept warm once it is"
    except Exception as error:
        return False, f"prime-agent: its session list cannot be read ({type(error).__name__}: {str(error)[:100]})"
    if unreadable and not sessions:
        return False, f"prime-agent: none of the {unreadable} rows of its session list can be read"
    return True, f"prime-agent: found, {len(sessions)} running sessions" + (
        f", {unreadable} rows unreadable" if unreadable else "")


def _cache_set():
    if cache_is_long():
        return True, f"1-hour cache: on ({CACHE_VAR}=long)"
    if sys.platform == "win32":
        how = f"Run `setx {CACHE_VAR} long`, then restart the prime-agent daemon (restarting Windows does)."
    else:
        how = (f"Add `export {CACHE_VAR}=long` to your shell profile, restart the prime-agent daemon (restarting the "
               "computer does), then run install.py again from a new shell: the check and the tray get it from there.")
    return False, (f"1-hour cache: off. {how} Sessions are then on the 5-minute cache and are not "
                   "kept warm.")


def _task_made():
    what = {"win32": f"scheduled task {TASK}", "darwin": f"LaunchAgent {AGENT}"}.get(
        sys.platform, f"systemd user timer {TIMER} or crontab line")
    if not task_exists():
        return False, f"{what}: missing. Run install.py."
    if minute_pings():
        return True, (f"{what}: there; 1-hour sessions are pinged at {MINUTE_PING_AFTER.seconds // 60} min idle, by "
                      f"the minute check ({SHORT_TASK})")
    usual = f"1-hour sessions are pinged at {PING_AFTER.seconds // 60} min idle by it"
    try:
        age = int((time.time() - (HOME / "last_minute_check").stat().st_mtime) // 60)
    except FileNotFoundError:
        age = None                       # none yet
    if sys.platform == "win32" and task_exists(SHORT_TASK):
        since = (f"for {age} min" if age is not None and age >= 0
                 else "yet (the first runs within a minute of the install)")
        return False, (f"{what}: there, but {SHORT_TASK} has got no check through {since}, so {usual}. "
                       f"See {HOME / 'cachewarmer.log'}.")
    return True, f"{what}: there; {usual}"


def _checked_lately():
    try:
        minutes = int((time.time() - (HOME / "last_check").stat().st_mtime) // 60)
    except FileNotFoundError:
        return False, "last check: none yet. The first runs at the next quarter hour; run doctor again after it."
    if minutes < UNCHECKED_AFTER:
        return True, f"last check: {minutes} min ago"
    return False, f"last check: {minutes} min ago, over {UNCHECKED_AFTER}. See {HOME / 'cachewarmer.log'}."


def _usage_read():
    """A line only where `usage_command` is set: how old the week's reading is, or that there is none (an unknown reading
    asks for no compaction, and nothing else would say that the reader does not run). Says when `usage_file` is empty. Any
    entry will do, not today's alone: the file's age says the reader runs (the first check of a day writes its entry)."""
    empty = ""
    try:
        settings = load_state()["settings"]
        if not settings.get("usage_command"):
            return []
        empty = "" if settings.get("usage_file") else "; usage_file is empty: the line is trusted as printed"
        kept = HOME / "state/usage.json"
        age = (time.time() - kept.stat().st_mtime) / 60 if load_kept("state/usage.json") else None
    except OSError:
        age = None
    except Exception:                    # a state that does not read is said by the other lines
        return []
    if age is None:
        return [(False, f"usage: no reading, so no lead about to go cold is told to compact{empty}")]
    fresh = age < USAGE_FRESH / 60
    return [(fresh, f"usage: reading {int(age)} min old" + ("" if fresh else f", over {USAGE_FRESH // 60}: unknown") + empty)]


def _went_cold():
    """A line, never a failure, where yesterday was measured whole: the sessions whose cache lapsed inside `limit_hours`
    with no known reason, by the rebuild that followed yesterday. A rebuild while the cache still lived, with nothing in the log
    that broke it, is `unknown` too, and none of them; nor is one after a restart, a compaction or a change of model."""
    try:
        yesterday, first = local_now().date() - timedelta(days=1), load_kept("state/since.json").get("date")
        if not first or first >= yesterday.isoformat():
            return []
        limit = timedelta(hours=load_state()["settings"]["limit_hours"])
        marks, own, cold = load_kept("state/offsets.json"), {}, []
        for back in range(math.ceil(limit / timedelta(days=1)), -1, -1):       # the days the reply before can be of
            for step in load_steps((yesterday - timedelta(days=back)).isoformat()):
                if step.get("context") is not None and not step.get("failed"):
                    own.setdefault(step["id"], []).append(step)
        for key, mine in own.items():
            for before, lapse, step in zip(mine, lapses(mine), mine[1:]):
                at = moment(step["at"])
                if (step["at"][:10] == yesterday.isoformat() and step.get("kind") == "rebuild"
                        and step.get("cold", "unknown") == "unknown" and lapse <= at <= moment(before["at"]) + limit):
                    cold.append((lapse, marks.get(key, {}).get("name", key[:8])))
        names = ", ".join(dict.fromkeys(name for _, name in sorted(cold)))
    except Exception:                    # what does not read is said by the other lines, or is nothing to fail for
        return []
    return [(True, f"went cold yesterday with no known reason: {names or 'none'}")]


def doctor():
    """Is everything there that CacheWarmer needs? One line each; nothing is changed. 0 when all pass."""
    results = [check() for check in (_prime_listed, _cache_set, _task_made, _checked_lately)]
    results += _went_cold() + _usage_read()
    for passed, line in results:
        print(f"{'ok  ' if passed else 'FAIL'} {line}")
    return 0 if all(passed for passed, _ in results) else 1


# ---- what is said to a session besides a ping ------------------------------------------------------------------

def handoff_text(settings, name):
    """The text of this name, the setting's or ours, its lines kept. It begins as every message of ours does."""
    texts = settings.get("handoff_texts")
    text = str((texts if isinstance(texts, dict) else {}).get(name) or HANDOFF_TEXTS[name])
    text = text if text.startswith(OUR_MARKS) else f"CacheWarmer: {text}"
    return "\n".join(printable(line) for line in text.split("\n"))


def handoff_words(settings, name, context, now):
    """`handoff_text`, filled in: each place of `PLACES`."""
    return filled(handoff_text(settings, name), program=printable(program_path(True)), size=f"{(context or 0) // 1000}k",
                  time=clock(now), owner=owner(settings))


def word_patterns(settings, field):
    """What finds the words a handoff entry notes in `field` (a size signal or a cold answer) in a message that brought
    them, whatever it says before and after: those of the settings and those we ship, any size, time, path and owner's
    name in them."""
    return text_patterns(settings, FIELD_TEXTS[field])


def text_patterns(settings, name):
    """`word_patterns` of the handoff text of this name."""
    texts = {handoff_text(settings, name), handoff_text({}, name)}
    return [re.compile("".join(PLACES.get(part) or re.escape(part) for part in re.split(r"(\{\w+\})", text)))
            for text in texts]


def worth_reborn(settings, context, start):
    """Whether a session about to go cold holds enough that a fresh one is cheaper to wake: `context_reborn`, or
    `reborn_times` its own start, whichever is more. A session that has not ended its first turn, or whose start cannot
    be read, has not reached its size."""
    size, times = settings.get("context_reborn"), settings.get("reborn_times")
    if not (context and start and type(size) is int):
        return False
    return context >= max(size, (times if type(times) in (int, float) and times > 0 else REBORN_TIMES) * start)


def patterns_of(settings):
    """How our own messages begin: (the keep-warm pings, every one)."""
    said = [pattern for name in HANDOFF_TEXTS for pattern in text_patterns(settings, name)]
    return our_texts({**settings, "goal_text": ""}), [*our_texts(settings), *said, OUR_WORDS]


def start_of(session, state):
    """The size a session is measured against, the one reading of it: what its first request after its last compaction held;
    without a compaction its first turn's (`start_tokens`), as `state` keeps it (the real check does), else read from its log
    now. Writes nothing. None where it is not known yet."""
    compacted, held = after_compaction(session.get("file"))
    if compacted:
        return held
    kept = state["starts"].get(session["sessionId"])
    return kept["tokens"] if kept else start_tokens(session.get("file"), patterns_of(state["settings"]))


def keep_start(session, state):
    """Only the real check (`measure`) keeps a start, the first turn's also after a compaction, so that it is read once and
    nothing moves it."""
    key = session["sessionId"]
    tokens = None if key in state["starts"] else start_tokens(session.get("file"), patterns_of(state["settings"]))
    if tokens:
        entry = {"tokens": tokens, "at": local_now().isoformat()}
        state["starts"][key] = entry
        _update(lambda fresh: fresh["starts"].setdefault(key, entry))


def week_stops(settings, now):
    """Why no compaction is asked at the week's end, or None. Off where `usage_command` is not set. The reading is the
    last one the check kept, and it counts for an hour (`usage.json` is written at each good reading), so just after midnight
    it is yesterday's: older, or none of these two days, is unknown, and unknown asks for no compaction either."""
    if not settings.get("usage_command"):
        return None
    kept, today = load_kept("state/usage.json"), now.date()
    reading = kept.get(today.isoformat()) or kept.get((today - timedelta(days=1)).isoformat())
    stop = settings.get("week_stop")
    stop = stop if type(stop) in (int, float) and stop > 0 else 97
    if not (reading and fresh_file(HOME / "state/usage.json")):
        return WEEK_UNKNOWN
    return f"the week is at {reading[-1]:g}%" if reading[-1] >= stop else None


class Told(str):
    """The words to compact said for a cold, with the way it was said by: `deliver` notes the time (`COLD_TIMES`). "":
    held back from one that is `handing off`, and `deliver` notes that (`COLD_HELD`)."""
    way = None

    def __new__(cls, words, way):
        told = super().__new__(cls, words)
        told.way = way
        return told


def note_cold(key, way, at=None):
    """Note that this session was told to compact for a cold, by this way: the day file's audit starts from it. A note
    that cannot be made (the lock is held) is not worth the words that go with it: they are said all the same."""
    if key:
        with contextlib.suppress(OSError):
            def note(state):
                entry = state["handoff"].setdefault(key, {})
                entry.update({**(keep_begun(entry) if entry.get(COLD_TIMES[way]) else {}),
                              COLD_TIMES[way]: at or local_now().isoformat()})
            _update(note)


def cold_words(session, state, way, now):
    """Question 2, the only place that asks it: a lead is about to go cold, by this `way` (a name in COLD_WAYS; an
    unknown one is a KeyError, not silence). Returns (what, words): `what` as the table says it, `words` its text where
    it is one of HANDOFF_TEXTS, `size not read: run <way> again` for `unread`, else ''. While its `handoff begin` holds
    nothing asks it to compact: the answer is that of a small one, a `Told` "" at a cold that parks the new session."""
    under, over, unread = COLD_TABLE[way]
    settings, context = state["settings"], context_of(session.get("file"))
    start = start_of(session, state) if context else None
    what = (unread if not context or not start and way in WAITS_FOR_START
            else over if worth_reborn(settings, context, start) else under)
    if what == over and over != under and (why := week_stops(settings, now)):
        what = unread if why == WEEK_UNKNOWN and way in WAITS_FOR_START else under     # the lines of the owner's off wait for a reading
        if what == under:
            log(f"cold: {way}: no compaction asked, {why}")
    if what == over and over != under and begin_holds(session, state, now):
        return under, Told("", way) if COLD_TIMES[way] in PARKS_NEW else ""
    if what in HANDOFF_TEXTS:
        words = handoff_words(settings, what, context, now)
        return what, Told(words, way) if what in HAND_OFFS else words
    return what, f"size not read: run {way} again" if what == "unread" else ""


def idle_for(settings, name):
    """One of the two quiet times, the setting's or ours."""
    minutes = settings.get(name)
    return timedelta(minutes=minutes if type(minutes) in (int, float) and minutes >= 0 else QUIET_MINUTES[name])


def unreached(session, state, now, way):
    """Why nothing of ours goes to this session besides a ping: where pings are held, except that one the owner switched off, or
    paused with all, is still told when no ping carries it, and one off by `register`'s rule is told as if it were on; a T3
    thread, or one that has handed over. One that `works_on` is told `alone`, at work as it is. None: it can be told. An
    unknown way is a KeyError."""
    key, told = session["sessionId"], GROW_TABLE[way]
    if is_off_by_rule(state, key):
        told = (*told, "off")
    elif (state["owner_set"].get(key) or {}).get("on") is not False:       # of the others only the owner's Off
        told = tuple(reason for reason in told if reason != "off")
    reason = held(session, state, now, told=told)
    if reason == "busy" and way == "alone" and works_on(session):      # `busy` is the last `held` looks at
        reason = None
    return reason or session.get("thread") or handed_on(state, key, session.get("file"))


def noted_since(entry, path, fields, until=None):
    """Which of these fields a handoff entry notes since the session's last compaction, the one reading of what it was told
    and began. `until`: the last one by then, for what is told of a day that is over."""
    noted = [field for field in fields if _is_time(entry.get(field))]
    compacted = compacted_at(path, min(moment(entry[field]) for field in noted), until) if noted else None
    return [field for field in noted if not compacted or moment(entry[field]) >= compacted]


def begin_holds(session, state, now):
    """Whether it ran `handoff begin` within `HANDING_OFF` and since its last compaction, no `compact begin` came after
    it, and no handover has used it (`word_counts`).
    The one rule of the row (`handing_off`) and of every word that asks to compact (`grow_words`, `cold_words`)."""
    entry = state["handoff"].get(session["sessionId"], {})
    began, compact = entry.get("began_at"), entry.get("compact_began_at")
    return bool(began and now - moment(began) < HANDING_OFF and noted_since(entry, session.get("file"), ("began_at",))
                and word_counts(state, session["sessionId"], began)
                and not (compact and moment(compact) > moment(began)))


def compact_holds(session, state, now):
    """Whether it ran `compact begin` within `COMPACT_WITHIN` and since its last compaction: the row says `compacting`
    (`handing_off`) and no size signal goes (`grow_words`)."""
    entry = state["handoff"].get(session["sessionId"], {})
    return bool(noted_since(entry, session.get("file"), ("compact_began_at",))
                and now - moment(entry["compact_began_at"]) < COMPACT_WITHIN)


def sizes_said(entry, path):
    """The size signals a handoff entry notes as said (their fields) since the session's last compaction: each stretch
    between compactions has its own."""
    return noted_since(entry, path, HANDOFF_TIMES[:3])


def grow_words(session, state, way, now):
    """Question 1, the only place that asks it: its context grows while it works. [(the field that notes it, the words,
    the note)], only the highest size signal due, none for a size or a higher one said (`sizes_said`), none while its
    `handoff begin` holds (`begin_holds`) or its `compact begin` does (`compact_holds`). It rides on a message that is
    going to it anyway (`carried`) or goes `alone`, with no wait for quiet; to one at work neither goes (`unreached`): it
    would be read when the turn ends, with a size that is old by then. One that `works_on` is told `alone` all the same:
    its size may be one turn old when it is read."""
    key, settings = session["sessionId"], state["settings"]
    entry = state["handoff"].get(key, {})
    if unreached(session, state, now, way) or begin_holds(session, state, now) or compact_holds(session, state, now):
        return []
    context, said = context_of(session.get("file")), sizes_said(entry, session.get("file"))
    for name, setting, field in HANDOFF_LEVELS:
        if field in said:
            return []                                   # this size or a higher one was said
        size = settings.get(setting)
        if context and type(size) is int and 0 < size <= context:
            return [(field, handoff_words(settings, name, context, now), now.isoformat())]
    return []


def compacted_words(session, state, now):
    """After a compaction, `compact begin` before it or not, a lead goes on from a summary: it is told once to read its
    records again, as `due_words` gives it; where it has opened them since (`opened_records`) the words are "", and
    `deliver` only notes it. Only one that is registered or ran `compact begin`; a compaction over `KEPT`
    old is no news (at the first check of this version every lead's log may hold one)."""
    key = session["sessionId"]
    entry = state["handoff"].get(key, {})
    if key not in state["registered"] and not entry.get("compact_began_at"):
        return []
    told = entry.get("compacted_at")
    at = compacted_at(session.get("file"), max(now - KEPT, moment(told)) if told else now - KEPT)
    if not at:
        return []
    read = opened_records(session.get("file"), state["settings"])
    return [("compacted_at", "" if read else compacted_text(state["settings"]), at.isoformat())]


def note_undone(running, state, now):
    """Log once each `compact begin` that no compaction followed within `COMPACT_WITHIN`. It stays noted as begun."""
    for session in running:
        key = session["sessionId"]
        entry = state["handoff"].get(key, {})
        began = entry.get("compact_began_at")
        if not began or entry.get("compact_undone") == began or now - moment(began) < COMPACT_WITHIN:
            continue
        told = entry.get("compacted_at")
        if told and moment(told) > moment(began) or compacted_at(session.get("file"), moment(began)):
            continue
        noted = []

        def note(fresh):                 # one begun again since stays to be looked at
            mine = fresh["handoff"].get(key, {})
            if mine.get("compact_began_at") == began and mine.get("compact_undone") != began:
                mine["compact_undone"] = began
                noted.append(True)
        _update(note)
        if noted:
            log(f"handoff: {session['name']} compact begun, not done")


def due_words(session, state, now, alone=True):
    """What is due to be said to a session besides a ping, as [(the field that notes it, the words, the note)]: the size
    signal (`grow_words`), to read its records again after a compaction (`compacted_words`), the words for a goal that is
    stuck, and what follows the owner setting its goal's pace to off or
    switching it off (`cold_words`). Nothing goes to one at work, but the first two `alone` to one that `works_on`.
    To one whose turn has ended the size signal and the words
    after a compaction go at once, on a message that is going to it anyway or `alone`; the stuck line goes `alone` only
    when it has first been quiet `signal_idle_min`. What follows an off waits, either way, until it has
    done nothing of its own for `off_idle_min` since then (`last_use`), and is dropped (its words are "", the note says why) when the
    owner has written to it: it works again. Nothing where pings are held (but see `unreached`), to a T3 thread, or to one that has handed over, nor to any while
    the tools for leads are off."""
    key = session["sessionId"]
    way = "alone" if alone else "carried"
    if not lead_tools(state) or unreached(session, state, now, way):
        return []
    entry, settings, goal = state["handoff"].get(key, {}), state["settings"], state["goals"].get(key)
    still = session.get("activity", "idle") == "idle"       # one that `works_on` gets only its size and what follows a compaction
    offs = still and entry.get("off_due") and key in state["off"]
    reply = (goal or {}).get("last_reply")
    stuck = bool(still and goal and reply and goal.get("count", 0) >= STUCK_AT and not goal.get("paused")
                 and entry.get("stuck_at") != reply["at"])
    compacted = compacted_words(session, state, now)
    if (entry.get("top_at") and not (offs or stuck or compacted)
            and "top_at" in sizes_said(entry, session.get("file"))):       # nothing more
        return []
    due = grow_words(session, state, way, now)
    early = alone and now - session["written"] < idle_for(settings, "signal_idle_min")     # for the stuck line by itself
    if stuck and not early:       # once for each time it became stuck: the reply that made it so
        due.append(("stuck_at", handoff_words(settings, "stuck", context_of(session.get("file")), now), reply["at"]))
    if offs and not due:          # a size signal and the Off line together: only the signal
        off = moment(entry["off_due"])
        if written_since(session.get("file"), off, patterns_of(settings)[0]):
            due.append(("off_due", "", for_owner("{owner} wrote to it, or it was woken, since his off")))
        else:
            what, words = cold_words(session, state, "off", now)
            if what != "unread" and now - max(session["last_use"], off) >= idle_for(settings, "off_idle_min"):
                due.append(("off_due", words, "nothing to say at its size"))
    signals = sum(field in HANDOFF_TIMES for field, _, _ in due)
    due[signals:signals] = compacted      # first, as what the rest is read with, but a size signal's first line stays the first
    return due


def went_on(session, due, alone=False):
    """Whether a size signal or the words after a compaction are `due` to a session that is not as it was listed any more, by
    its log: a turn began or a compaction came since. Asked just before a send: then nothing is sent and nothing noted, and
    the next check looks again. The end of the turn that ran before is no news: only what opens one, or work with no end yet.
    Under an active /goal a turn always began: where only these go, `alone`, only a compaction counts."""
    ours = [field in HANDOFF_TIMES[:3] or field == "compacted_at" for field, _, _ in due]
    if not any(ours):
        return False
    path, listed = session.get("file"), session["listed"]
    if alone and all(ours) and harness_goal(path):
        return bool(compacted_at(path, listed))
    roles = [role for _, role, _ in turn_at(path, listed)[1]]
    return bool(roles and (roles[-1] not in TURN_ENDS or not {"user", "agent", "finished", "harness"}.isdisjoint(roles))
                or compacted_at(path, listed))


def last_warm(session, state, since, now):
    """For the keep-warm ping being sent: what to do first when it is the last one a lead gets, `reborn`, or
    what a wait asks for. Not to one that a goal ping will still follow. Once in a quiet stretch; as `due_words`."""
    key = session["sessionId"]
    goal = state["goals"].get(key)
    if not lead_tools(state) or session.get("thread") or handed_on(state, key, session.get("file")):
        return []
    if goal and goal_why_not(session, state, since, None, now) in (None, "recent"):
        return []                                                  # its goal pings go on: this is not the last
    warmed = {**session, "modified": now, "written": now, "broken": None}          # as it will be once this ping is answered
    if next_ping(warmed, state, since, now)[1] not in ("over limit", FAR):
        return []
    words = cold_words(session, state, "last warm waiting" if key in state["waits"] else "last warm", now)[1]
    return [("reborn_since", words, since.isoformat())] if words or isinstance(words, Told) else []


def one_more(session, state, last, since, now):
    """Whether a session that gets no ping any more (`over limit`, `far wait`) is due one all the same, to be told what
    `last_warm` says: its last ping (`last`) was not known as the last one, as the wake it was kept warm for is gone (its
    job went, or was not read) or its pings turned out to cost more than was reckoned. At the time that ping would have
    gone, so that a wake read again by then saves it. Once in a quiet stretch, and not to one told as it set its wait."""
    entry, wait = state["handoff"].get(session["sessionId"], {}), state["waits"].get(session["sessionId"])
    if not last or moment(last["since"]) != since or last.get("goal") == last["at"] or session.get("left_cold"):
        return False                                               # no keep-warm ping yet, or it did as it was told
    if now - session["modified"] < ping_window(session)[0] or cache_gone(session, now) or week_stops(state["settings"], now):
        return False
    told = entry.get(COLD_TIMES["wait"])
    if entry.get("reborn_since") == since.isoformat() or wait and told and moment(told) >= moment(wait["at"]):
        return False
    return bool(last_warm(session, state, since, now))


def warm_why_not(session, state, last, since, now):
    """`why_not` for a check that is to ping: None also for the `one_more` of a lead that was not told."""
    reason = why_not(session, state, since, now)
    return None if reason in ("over limit", FAR) and one_more(session, state, last, since, now) else reason


def deliver(session, text, due, sent=None):
    """Send `text` ("": nothing of its own), led by what is `due` to be said, and note that as said. Returns None when
    sent or nothing was left to send, else what went wrong. A send that clearly failed leaves it due. `sent`: a list that is
    given the message as it goes."""
    key, said, noted, dropped = session.get("sessionId"), [], {}, []

    def take(state):                # noted before it is sent: two checks may look at the same moment
        before = state["handoff"].get(key)
        entry = dict(before or {})
        # a size signal from before a compaction is said again
        again = ({"reborn_since", "stuck_at", "compacted_at", *HANDOFF_TIMES[:3]}
                 - set(sizes_said(entry, session.get("file"))))
        for field, words, note in due:
            if field in HANDOFF_FIELDS["due"]:
                if not entry.pop(field, None):
                    continue
            elif entry.get(field) == note or entry.get(field) and field not in again:
                continue
            else:
                if entry.get(field) and field in HANDOFF_TIMES:
                    entry.update(keep_begun(entry))
                entry[field] = note
            held = isinstance(words, Told) and not words
            if held:
                entry[COLD_HELD] = local_now().isoformat()
            elif isinstance(words, Told):                      # said for a cold: when
                if entry.get(COLD_TIMES[words.way]):
                    entry.update(keep_begun(entry))
                entry[COLD_TIMES[words.way]] = local_now().isoformat()
            if field == "compacted_at" and not words:          # it has read them, whatever becomes of this send
                before = {**(before or {}), field: note}
            (said if words else dropped).append((field, words or ("handing off" if held else note)))
        if said or dropped:
            noted.update(before=before, after=entry)
            state["handoff"][key] = entry

    def give_back(state):
        if state["handoff"].get(key, {}) == noted["after"]:            # untouched since
            state["handoff"].pop(key, None)
            if noted["before"]:
                state["handoff"][key] = noted["before"]
    if due:
        _update(take)
    for field, why in dropped:
        log(f"handoff: {session['name']} not told to " + ("read its records: it has" if field == "compacted_at"
                                                         else f"compact: {why}"))
    lead = " ".join(words for _, words in said)
    if lead and "no tool call" in text:
        lead += f" {ALTHOUGH}"
    message = " ".join(part for part in (lead, text) if part)
    if not message:
        return None
    if sent is not None:
        sent.append(message)
    failure = send(session, message)
    if failure not in (None, "timeout"):
        if said or noted and noted["after"].get(COLD_HELD) != (noted["before"] or {}).get(COLD_HELD):
            _update(give_back)
    elif said:
        log(f"handoff: {session['name']} told ({', '.join(field for field, _ in said)})")
    return failure


def lone_words(session, state, now):
    """`due_words` for a message of its own. Into a cache that is gone none of our words go: saying them would write the
    whole context again, so they wait until the session has run. What is dropped is dropped all the same. The words after a
    compaction are for a cache that a compaction broke: only the clock holds them back."""
    due = due_words(session, state, now)
    return [item for item in due if not item[1] or not cache_gone(session, now, broken=item[0] != "compacted_at")]


# ---- the pings -------------------------------------------------------------------------------------------------

def remember(pings, session_id, at, since, goal=False, text="", used=None):
    """Keep this ping, and `every`: the minutes between this session's last two keep-warm pings of one idle stretch, which a
    ping sent again leaves as it was: one after a ping that no request answered (`used`: when the last answered one was sent);
    `goal`: when its last goal ping went, whatever was sent since; `sent`, only where the settings have words of their own
    (`told_by_ours`): which ping each `text` was, by its `sent_mark`, for `last_use` to know it after those words changed."""
    with _locked():             # the other check writes this file too, from the list it read when it began
        pings.update(load_pings())
        last = pings.get(session_id)
        pings[session_id] = {"at": at.isoformat(), "since": since.isoformat()}
        if goal or (last and last.get("goal")):
            pings[session_id]["goal"] = at.isoformat() if goal else last["goal"]
        again = last and used and moment(last["at"]) >= used
        if not goal and last and not again and last["since"] == since.isoformat() and last.get("goal") != last["at"]:
            pings[session_id]["every"] = round((at - moment(last["at"])).total_seconds() / 60, 1)
        elif last and "every" in last:
            pings[session_id]["every"] = last["every"]
        marks = (last or {}).get("sent")
        marks = dict(marks) if isinstance(marks, dict) else {}
        if text and not told_by_ours(text, goal):
            marks[sent_mark(text)] = "goal" if goal else "ping"
        if marks:
            pings[session_id]["sent"] = dict(list(marks.items())[-SENT_KEPT:])
        old = at - timedelta(days=7)
        for key in [key for key, value in pings.items() if moment(value["at"]) <= old]:
            del pings[key]
        _write_json("pings.json", pings)


def awaited(wait):
    """What a wait waits for, in words: what will have happened, when the session said it, and by when."""
    what = (wait["until"] and clock(moment(wait["until"])), wait["file"] and f"the file {Path(wait['file']).name}",
            wait["thread"] and f"T3 thread {wait['thread']}")
    when = " or ".join(part for part in what if part)
    return printable(f"{wait['for']} ({when})" if wait.get("for") else when)


def waiting_text(wait):
    return WAITING.replace("{program}", program_path(True)).replace("{what}", awaited(wait))


def tell_due(running, skip, stop):
    """Say what is due to those no ping or wake took it to. Returns what failed."""
    state, now, failed = load_state(), local_now(), []
    waiting = [s["sessionId"] for s in running if s["sessionId"] not in skip and lone_words(s, state, now)]
    if not waiting:
        return failed
    found = {s["sessionId"]: s for s in list_to_send(stop)[0]}       # looked at again before sending
    for key in waiting:
        if time.monotonic() >= stop:
            break
        session, now = found.get(key), local_now()
        due = session and lone_words(session, load_state(), now)
        if due and not went_on(session, due, alone=True):
            failure = deliver(session, "", due)
            if failure == NOT_OPEN:
                raise PrimeClosed(NOT_OPEN)
            if failure:
                failed.append(f"{session['name']}: {failure}")
    return failed


def ping(session_id, pings, stop, goal=False):
    """Ping one session that was due, looking again before each try: a pause, a switch or its own work may have
    come since the list. `goal`: its goal ping, not the keep-warm one. Returns ("sent", None), ("failed", why), ("skipped", reason) or ("late", None)."""
    failure = None
    for _ in range(2):                   # a clean failure is tried once more
        if time.monotonic() >= stop:
            break
        found = {s["sessionId"]: s for s in list_to_send(stop)[0]}
        state, now, session = load_state(), local_now(), found.get(session_id)
        since = session and session["last_use"]
        last = pings.get(session_id)
        if not session:
            reason = "gone"
        else:
            reason = (goal_why_not(session, state, since, last, now) if goal
                      else warm_why_not(session, state, last, since, now))
        # not a goal ping: its own interval spaces it. This request had its ping, and the reply may only not be in the log
        # yet; later the ping goes again: its request failed, or it never arrived, whatever else the log has gained
        if (not goal and not reason and last and moment(last["at"]) >= session["modified"]
                and now - moment(last["at"]) < RESEND_AFTER):
            reason = "pinged"
        if reason:
            return ("failed", failure) if failure else ("skipped", reason)
        # {time} first: a path may hold those letters
        if goal:
            text = (state["settings"]["goal_text"].replace("{time}", clock(now))
                    .replace("{file}", printable(state["goals"][session_id]["file"])))
            text += " " + printable(goal_words(state["goals"][session_id], session["name"]))
            told = carries_contract(state["goals"][session_id])
        else:
            text = state["settings"]["ping_text"].replace("{time}", clock(now))
        wait = state["waits"].get(session_id)           # never beside a goal ping: a wait holds those
        if wait and "sent" not in wait:                 # one whose wake is on its way is not asked about
            text += waiting_text(wait)
        due = due_words(session, state, now, alone=False)
        if not goal:
            due += last_warm(session, state, since, now)
        if went_on(session, due):
            return ("failed", failure) if failure else ("skipped", WENT_ON)
        sent = []
        failure = deliver(session, text, due, sent)
        if failure == NOT_OPEN:
            raise PrimeClosed(NOT_OPEN)
        if failure in (None, "timeout"):     # a send that timed out may have landed: record it, do not repeat it
            remember(pings, session_id, now, since, goal, "".join(sent), session["modified"])
            if goal:                     # its reply is looked for from here on
                _update(lambda fresh: fresh["goals"].get(session_id, {}).update(last_ping_at=now.isoformat()))
                _update(lambda fresh: drop_stale(fresh["goals"].get(session_id)))
                if told:
                    _update(lambda fresh: fresh["goals"].get(session_id, {}).pop("contract_due", None))
            try:
                note_ping(session, now, goal)
            except Exception as error:       # the count is worth less than the pings still to send
                log(f"daily.json not written: {type(error).__name__}")
            return ("failed", failure) if failure else ("sent", None)
    return ("failed", failure) if failure else ("late", None)


# ---- what a session with a goal says ----------------------------------------------------------------------------

def asked(text, whose):
    """(needs_owner or waiting, the rest of that line) when a reply begins `needs <whose>:`, the owner's name, or `waiting:`,
    after a time stamp if it starts with one; None: any other reply, which is work."""
    quote = text.strip()[:1] if text.strip()[:1] in ("'", '"', "`") else ""
    start = text.lstrip(" \t\r\n*_>#'\"`")
    stamp = REPLY_STAMP.match(start)
    if stamp:
        start = start[stamp.end():].lstrip(" \t\r\n*_>#'\"`")
    name = r"[^\S\r\n]+".join(map(re.escape, ("needs", *whose.split())))
    found = re.match(rf"({name}|waiting)[*_]*\s*:[*_]*", start, re.IGNORECASE)
    if not found:
        return None
    rest = start[found.end():].strip()
    words = printable(one_line(rest.splitlines()[0]) if rest else "").strip("* ")
    if quote and words.endswith(quote):
        words = words[:-1]
    return "waiting" if found[1].lower() == "waiting" else "needs_owner", words[:200]


def text_starts(text):
    """What finds a ping in these words of a setting; [] for a text with no words of its own."""
    parts = re.split(r"(\{time\}|\{file\})", text)
    if not "".join(parts[::2]).strip():
        return []
    return [re.compile("".join(          # a time as `clock` writes it, so that it is the message's own start
        r"\d{1,2}:\d{2}[ap]m" if part == "{time}" else r"[^\n]*?" if part == "{file}" else re.escape(part)
        for part in parts), re.DOTALL)]


def our_texts(settings):
    """What CacheWarmer's own pings begin with, in the words of these settings."""
    return [start for text in (settings["ping_text"], PING_TEXT, settings["goal_text"]) for start in text_starts(text)]


def heard(goal, path, ours, waits, whose):
    """`goal` after what its session's log holds since the last look. The reply to the last goal ping is the first text
    the session wrote after it that calls no tool. A tool call before it is work: the count starts again, and what the
    reply then asks is shown and not counted (`worked`: the ping that was worked on); but after the first ping since the
    goal was set, one such reply is passed over (`forgiven`), since the session had its file to read. `count`: how many in a row asked
    the owner or waited, with no work and no wait registered. What he or an agent writes, and a background command that ends,
    end that and the wait for a reply. `ours`: our own pings' texts. `waits`: whether a wait is registered now.
    `whose`: as `asked` has it."""
    goal = dict(goal)
    pinged = goal.get("last_ping_at")
    due = bool(pinged) and goal.get("answered") != pinged

    def goes_on():
        goal.pop("last_reply", None)
        if goal.get("count"):
            goal["count"] = 0

    for at, role, text in reversed(list(log_after(path, moment(goal.get("seen") or goal["since"])))):
        goal["seen"] = at.isoformat()
        # what the owner types always counts; our pings and wakes arrive as another agent's messages
        happened = (role == "finished" or typed(role, text)
                    or role == "agent" and not (text.startswith(NOT_TYPED) or classify(text, ours, ours)))
        answering = due and at >= moment(pinged)
        if happened:
            goes_on()
            if answering:
                goal["answered"], due = pinged, False
        elif role == "work" and answering:
            goes_on()
            if goal.get("answered") or goal.get("forgiven") == pinged:
                goal["worked"] = pinged
            goal["forgiven"] = pinged
        elif role == "assistant" and answering and text:
            goal["answered"], due = pinged, False
            counts = not (goal.get("worked") == pinged or waits
                          or goal.get("waited") and moment(goal["waited"]) >= moment(pinged))
            asks = asked(text, whose)
            if not asks:
                if not counts:               # work, or a wait: its words are work's
                    goes_on()
                    continue
                # the contract teaches no `waiting:`: a reply with no tool call that begins with neither word is that
                asks = ("waiting", printable(one_line(text))[:200])
            goal["last_reply"] = {"kind": asks[0], "text": asks[1], "at": at.isoformat()}
            if counts:
                goal["count"] = goal.get("count", 0) + 1
    return goal


def goal_replies(sessions, state):
    """Look at the log of each running session with a goal, and say once when it has become stuck."""
    ours, whose = patterns_of(state["settings"])[1], owner(state["settings"])
    for session in sessions:
        key = session["sessionId"]
        goal = state["goals"].get(key)
        if not goal:
            continue
        new = heard(goal, session.get("file"), ours, key in state["waits"], whose)
        if new == goal:
            continue
        _swap("goals", key, goal, new)
        state["goals"][key] = new
        if goal.get("count", 0) < STUCK_AT <= new.get("count", 0):
            log(f"goal: {session['name']} stuck ({new['last_reply']['text']})")


# ---- a session that waits ---------------------------------------------------------------------------------------

def wait_met(wait, now, stop):
    """What became true of what the session waits for; None: nothing yet. A thread is looked up last, and not past
    `stop`: it takes the longest."""
    if wait["until"] and now >= moment(wait["until"]):
        return f"it is {clock(now)}"
    if wait["file"] and os.path.exists(wait["file"]):
        return f"{wait['file']} is there"
    if wait["thread"] and time.monotonic() < stop:
        remote = wait.get("remote")
        status, asked = (remote_thread_state if remote else thread_state)(wait["thread"]) or (None, False)
        thread = f"thread {wait['thread']}" + (f" on {other_machine()}" if remote else "")
        if status in ENDED:
            return f"{thread} ended ({status})"
        if asked:
            return f"{thread} waits for an answer"
    return None


def _swap(kind, key, old, new):
    """Replace this wait or goal by `new`, or drop it (None). One that was ended or made anew meanwhile stays as it
    is."""
    def change(state):
        if state[kind].get(key) == old:
            if new is None:
                del state[kind][key]
            else:
                state[kind][key] = new
    _update(change)


# what a wait holds of its wake once that was sent: when, what came true, whether it held the goal's words and in them its contract
WAKE_SENT = ("sent", "what", "told", "contract")


def _awake(goal, wait, later=False):
    """A woken session no longer waits for what its last reply said; what it asked the owner stands. `wait`: the one it was
    woken for, with `WAKE_SENT`; a goal set since was not in the wake. `later`: the wake is found in the log only now, and
    what the session said after it stands too."""
    if not goal:
        return
    sent, reply = moment(wait["sent"]), goal.get("last_reply")
    if moment(goal["since"]) <= sent:
        if wait.get("told"):
            drop_stale(goal)
        if wait.get("contract"):
            goal.pop("contract_due", None)
    if reply and reply["kind"] == "waiting" and not (later and moment(reply["at"]) > sent):
        del goal["last_reply"]


def woke(key, session, wait):
    """Whether the wake of this wait, sent with no answer, arrived all the same; its goal is then as after any wake."""
    if not (wait and "sent" in wait and wake_arrived(session.get("file"), wait)):
        return False
    _update(lambda fresh: _awake(fresh["goals"].get(key), wait, later=True))
    return True


def local_first(waits):
    """This machine's waits before the other's: a machine that does not answer takes the time there is for them."""
    return sorted(waits.items(), key=lambda item: bool(item[1].get("remote")))


def wake_text(what):
    """How a wake begins, whatever it goes on with."""
    return printable(f"CacheWarmer: {what}; continue")


def wake_arrived(path, wait):
    """Whether the message of a wait's wake stands in the session's log since it was `sent`, alone or behind other words of
    ours: the one reading of it. Read back as far as that time, however much was written after the message."""
    # from a millisecond before: a log cuts its times to that
    text, since = wake_text(wait["what"]), moment(wait["sent"]) - timedelta(milliseconds=1)
    for line in lines_back(path, b'"timestamp"'):
        with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
            entry = json.loads(line)
            if moment(entry["timestamp"].replace("Z", "+00:00")) < since:
                return False
            role, words = said(entry)
            if role in ("user", "agent") and words.startswith(OUR_MARKS) and text in words:
                return True
    return False


def wake_waits(running, stop, dry_run=False, recovering=()):
    """Send each session whose wait has come true one message, and drop that wait. Not during a pause of all, not one
    that is off or parked; a busy one keeps its wait, as does one of the `recovering` (ids, as `list_sessions` gives them).
    One that is not listed at all (the daemon put it away) is sent to by its id. A send that got no answer keeps its wait,
    with the time: the next check drops it if the message is in the session's log (`wake_arrived`), else sends once more.
    Returns the ids sent to, or that would be, and those that `went_on`."""
    state, woken = load_state(), set()
    listed = {session["sessionId"]: session for session in running}
    for key, wait in local_first(state["waits"]):
        if key in recovering:
            continue
        session, sent = listed.get(key), wait.get("sent")
        name = session["name"] if session else key[:8]
        if sent and session and (wake_arrived(session.get("file"), wait) if dry_run else woke(key, session, wait)):
            if not dry_run:
                _swap("waits", key, wait, None)
                log(f"wait: {name} woken, {wait['what']}")
            continue
        if sent and local_now() - moment(sent) < RESEND_AFTER:      # just sent, or another check is at it
            continue
        if held(session or {"sessionId": key}, state, local_now(), wake=True):
            continue
        what = wait["what"] if sent else wait_met(wait, local_now(), stop)
        if not what:
            continue
        what = printable(what)
        if dry_run:
            print(f"would wake {name}: {what}")
            woken.add(key)
            continue
        if time.monotonic() >= stop:
            break
        # looked at again: a message, a stop or another wait may have come since
        again, _, not_yet = list_to_send(stop)
        if key in (not_yet or ()):
            continue
        session = next((s for s in again if s["sessionId"] == key), None)
        claimed, goals = {**wait, "sent": local_now().isoformat(), "what": what}, []

        def claim(fresh):       # marked before it is sent: two checks may look at the same moment, or one be killed
            if fresh["waits"].get(key) == wait and not held(session or {"sessionId": key}, fresh, local_now(), wake=True):
                goal = fresh["goals"].get(key)
                # the owner's pace off, or the goal paused for him: it is not gone back to
                goals.append(goal if goal and goal["every"] and not goal.get("paused") else None)
                claimed.update(told=bool(goals[0]), contract=carries_contract(goals[0]))
                fresh["waits"][key] = claimed

        _update(claim)
        if not goals:
            continue
        on = goals[0]
        short = bool(session) and cache_kind(session) == "5m"
        message = wake_text(what) + (f" the goal in {on['file']}. {goal_words(on, name, short)}" if on else ".")
        due = due_words(session, load_state(), local_now(), alone=False) if session else []
        if went_on(session, due):                    # it is at work again, and keeps its wait as a busy one does
            _swap("waits", key, claimed, wait)
            woken.add(key)                           # this check leaves it alone: the next one looks again
            continue
        failure = deliver(session or {"id": key}, printable(message), due)
        if failure == NOT_OPEN:                      # as if it had not been tried
            _swap("waits", key, claimed, wait)
            raise PrimeClosed(NOT_OPEN)
        if failure is None or failure == "timeout" and sent:        # the second try is the last
            woken.add(key)
            _swap("waits", key, claimed, None)
            _update(lambda fresh: _awake(fresh["goals"].get(key), claimed))
            log(f"wait: {name} woken, {what}" if failure is None
                else f"wait: {name} sent twice with no answer, dropped, {what}")
        elif failure == "timeout":
            woken.add(key)
            log(f"wait: {name} sent with no answer, looked at again at the next check")
        else:                    # park, off, `goal done` or `wait clear` during the send: it does not come back
            if not wait.get("failed"):           # said once, then tried at every check
                log(f"wait: {name} not woken ({failure})")
            kept = {field: value for field, value in wait.items() if field not in WAKE_SENT}
            _swap("waits", key, claimed, {**kept, "failed": True})
    return woken


def drop_old_waits(sessions, state, now):
    """A wait `wait_hours` old that is not true is dropped, and said once: it holds the goal pings back, and what it
    waits for may never come. Its age counts from the later of when it was set and its time."""
    if not state["waits"]:
        return
    cap, names = timedelta(hours=state["settings"]["wait_hours"]), {s["sessionId"]: s["name"] for s in sessions}
    stop = time.monotonic() + T3_TIMEOUT        # a thread that cannot be looked at by then is left for the next check
    old = {}
    for key, wait in local_first(state["waits"]):
        age = now - max(moment(wait[field]) for field in ("at", "until") if wait[field])
        if age < cap or "sent" in wait or wait["thread"] and time.monotonic() >= stop or wait_met(wait, now, stop):
            continue
        old[key] = wait
    for key, wait in old.items():
        _swap("waits", key, wait, None)
        del state["waits"][key]
        log(f"wait: {names.get(key, key[:8])} dropped, too old")


def plan_pings(sessions, state, pings, now, dry_run):
    """Which of the check's `sessions` are due a ping now, and why each of the others is not: (`due`, `skipped`: the
    reasons, counted). Marks each `goal_due`: a goal ping goes in the keep-warm one's place. A dry run says each one."""
    due, skipped = [], {}
    for session in sessions:
        last = pings.get(session["sessionId"])
        since = session["last_use"]
        reason = warm_why_not(session, state, last, since, now)
        session["goal_due"] = goal_why_not(session, state, since, last, now) is None      # in the keep-warm one's place
        if dry_run:
            idle = int((now - since).total_seconds() // 60)
            plan = "would goal ping" if session["goal_due"] else "would ping" if reason is None else "skip: " + reason
            print(f"{plan:16} idle {idle:>5} min  {session['name']}")
        if reason and not session["goal_due"]:
            skipped[reason] = skipped.get(reason, 0) + 1
        else:
            due.append(session)
    return due, skipped


def send_pings(due, skipped, running, pings, state, now, began, short, pinger, say, dry_run, recovering=()):
    """Send the `due` pings, and the waits' wakes and the handoff signals among them; a dry run says what it would. What
    ping skipped is added to `skipped`. Returns what was done: `pinged` and `goaled` (names), `failed` (name: why),
    `late` (not tried for want of time), `stopped` (why it stopped, or None), `closed` (whether Prime closed meanwhile: nothing more is
    tried, which is no failure) and `reached` (ids a ping went or may have gone to, or that `went_on`)."""
    got = {"pinged": [], "goaled": [], "failed": [], "late": 0, "stopped": None, "closed": False, "reached": set()}
    if dry_run:
        got["pinged"] = [session["name"] for session in due if not session["goal_due"]]
        got["goaled"] = [session["name"] for session in due if session["goal_due"]]
        woken = wake_waits(running, began + DEADLINE, True, recovering) if pinger else set()
        carried = {session["sessionId"] for session in due} | woken       # a ping or a wake takes it along
        for session in running if say else ():
            told = (due_words(session, state, now, alone=False) if session["sessionId"] in carried
                    else lone_words(session, state, now))
            fields = [field for field, words, _ in told if words]
            if fields:
                print(f"would tell {session['name']}: {', '.join(fields)}")
        return got
    stop = began + (SHORT_DEADLINE if short else DEADLINE)
    # one bound for the waits and the pings of the minute check: a T3 that hangs can take half of it
    hour_stop, woken = min(stop, time.monotonic() + HOUR_BUDGET) if short else stop, set()
    if pinger:               # the waits first, since a session that is woken needs no goal ping beside it
        try:
            woken = wake_waits(running, min(stop, time.monotonic() + HOUR_BUDGET / 2) if short else stop,
                               recovering=recovering)
        except PrimeClosed:
            got["closed"] = True
            return got
        except Exception as error:
            log(f"waits not looked at: {type(error).__name__}: {str(error)[:100]}")
    # whoever has been quiet longest, but a cold session's goal ping after every cache that can still be saved
    due.sort(key=lambda session: (cache_gone(session, now), session["modified"]))
    for index, session in enumerate(due):
        if session["sessionId"] in woken:
            continue
        goal, left = session["goal_due"], len(due) - index
        try:
            outcome, detail = ping(session["sessionId"], pings, hour_stop, goal)
        except PrimeClosed:
            got["closed"] = True
            return got
        except Exception as error:   # the list or the state cannot be read now: guessing could ping wrongly
            got["stopped"] = f"{type(error).__name__}, {left} not tried"
            break
        if outcome in ("sent", "failed") or detail == WENT_ON:       # not looked at again by this check
            got["reached"].add(session["sessionId"])
        if outcome == "sent":
            got["goaled" if goal else "pinged"].append(session["name"])
        elif outcome == "failed":
            got["failed"].append(f"{session['name']}: {detail}")
        elif outcome == "skipped":
            skipped[detail] = skipped.get(detail, 0) + 1
        else:
            got["late"] = left
            break
    if say:
        try:
            got["failed"] += tell_due(running, got["reached"] | woken, stop)
        except PrimeClosed:
            got["closed"] = True
        except Exception as error:
            log(f"handoff signals not sent: {type(error).__name__}: {str(error)[:100]}")
    return got


def check_summary(got, skipped, unreadable, due, state, short, dry_run):
    """Say what the check did (a dry run prints it, the minute check logs a line only when something happened, as does
    the other where Prime closed meanwhile, else that one always) and write its stamps: `last_check`, and `minute_failed` when the minute check's pings all failed."""
    pinged, goaled, failed, late, stopped = (got[name] for name in ("pinged", "goaled", "failed", "late", "stopped"))
    summary = f"pinged {len(pinged)}" + (f" ({', '.join(pinged)})" if pinged else "")
    if goaled:
        summary += f"; goal pinged {len(goaled)} ({', '.join(goaled)})"
    if failed:
        summary += f"; failed {len(failed)} ({', '.join(failed)})"
    summary += "; skipped " + (", ".join(f"{name} {count}" for name, count in sorted(skipped.items())) or "none")
    if unreadable:
        summary += f"; unreadable {unreadable}"
    if late:
        summary += f"; deadline: {late} not tried"
    if stopped:
        summary += f"; stopped: {stopped}"
    if dry_run:
        print(f"dry run, nothing sent: {summary.replace('goal pinged', 'would goal ping').replace('pinged', 'would ping', 1)}")
        if goaled:
            print(f"each goal ping: \"{state['settings']['goal_text']}\"")
        if pinged:
            print(f"each with: prime-agent send --follow-up <id> \"{state['settings']['ping_text']}\"")
    elif short:                          # every minute: a line only when something happened; last_check is not its
        if pinged or goaled or failed or late or stopped:
            log(summary)
    else:
        # the minute check's pings all failed since the last of these checks: the same says so as ever
        try:
            failing = -CLOCK_SLACK <= time.time() - (HOME / "minute_failed").stat().st_mtime < CHECK_MINUTES * 60
        except FileNotFoundError:
            failing = False
        if got["closed"] or not (late or stopped or failing or (failed and not (pinged or goaled))):
            make_home()
            (HOME / "last_check").touch()
        if not got["closed"] or pinged or goaled or failed:
            log(summary)
    if short and not dry_run:
        if pinged or goaled:
            (HOME / "minute_failed").unlink(missing_ok=True)
        elif due and (late or stopped or failed):
            make_home()
            (HOME / "minute_failed").touch()


def after_check(state, running, now, short):
    """What follows a real check: forget what is over; the 15-minute check also measures and says the days
    that are over."""
    drop_over(state, running, now)
    if short:
        return
    try:
        measure(running, state, now)
    except Exception as error:
        log(f"measurement failed: {type(error).__name__}: {str(error)[:100]}")
    try:                         # after it: the day's last steps are in the day's file
        daily_line(now)
    except Exception as error:
        log(f"daily line failed: {type(error).__name__}: {str(error)[:100]}")


def say_closed():
    """Log that Prime is not open: once, by the first of the two checks that sees it."""
    with contextlib.suppress(FileExistsError):
        (HOME / CLOSED).touch(exist_ok=False)
        log(f"{NOT_OPEN}: nothing to keep warm")


def check_closed(short, dry_run):
    """What a check does while Prime is not open: it got through, with nothing to keep warm. The state is left as it is:
    an empty list says nothing of a session here."""
    if dry_run:
        print(f"dry run, nothing sent: {NOT_OPEN}: nothing to keep warm")
        return 0
    if not short:
        make_home()
        (HOME / "last_check").touch()
    say_closed()
    return 0


def check(dry_run=False, short=False):
    """`short`, run every minute, pings the 1-hour sessions where `minute_pings` says so; the 15-minute check pings them
    elsewhere, and does the rest everywhere: it alone reads the scheduled jobs. The one that pings them counts those on the
    5-minute cache as skipped; the 15-minute check's log line counts all that are skipped, by whichever of the two."""
    began = time.monotonic()
    if not (short or dry_run):
        read_jobs()                      # before the sessions are listed: this check's plan has them
    closed = False
    try:
        running, unreadable, recovering = list_to_send(began + (SHORT_DEADLINE if short else DEADLINE),
                                                       SEND_TIMEOUT if short else 60)
    except PrimeClosed:
        closed = True
    if short and not dry_run:            # it got through: what minute_pings goes by
        make_home()
        (HOME / "last_minute_check").touch()
    state, now = load_state(), local_now()
    if closed:
        return check_closed(short, dry_run)
    if not dry_run:
        with contextlib.suppress(OSError):       # not there, or the other check has it
            (HOME / CLOSED).unlink()
        try:
            note_tabs(running, recovering or (), now)
        except Exception as error:       # the pings go all the same
            with contextlib.suppress(OSError):
                if not short:            # said by one of the two checks, not every minute
                    log(f"{TABS} not written: {type(error).__name__}")
    pings = load_pings(repair=not (short or dry_run))      # one check repairs it: the two can run at the same moment
    pinger = short == minute_pings()         # one of the two looks at goals' hours and at waits
    sessions = [session for session in running
                if (pinger if cache_kind(session) == "5m" else (cache_kind(session) == "minute") == short)]
    say = short or not minute_pings()        # a signal goes by itself from the minute check; where none runs, the other
    if pinger and not dry_run:
        try:
            goal_replies(running, state)       # first: it replaces a goal only as it was loaded
        except Exception as error:
            log(f"replies not read: {type(error).__name__}: {str(error)[:100]}")
        drop_old_waits(running, state, now)
        try:
            note_undone(running, state, now)
        except Exception as error:
            log(f"compact begun not looked at: {type(error).__name__}: {str(error)[:100]}")
        try:
            end_old(running, state, now, not unreadable and not recovering)
        except Exception as error:
            log(f"handover: old session not ended: {type(error).__name__}: {str(error)[:100]}")
    due, skipped = plan_pings(sessions, state, pings, now, dry_run)
    if recovering:
        skipped["recovering"] = len(recovering)   # the daemon has not got them running: nothing is sent to one
    got = send_pings(due, skipped, running, pings, state, now, began, short, pinger, say, dry_run, recovering or ())
    if not (short or dry_run):               # its line counts those left to the minute check too, but for the ones due now
        others = [session for session in running if session not in sessions]
        for reason, count in plan_pings(others, state, pings, now, False)[1].items():
            skipped[reason] = skipped.get(reason, 0) + count
    check_summary(got, skipped, unreadable, due, state, short, dry_run)
    if got["closed"]:
        say_closed()
    if not dry_run:
        after_check(state, running, now, short)
    return 1 if got["failed"] or got["late"] or got["stopped"] else 0


def _shown(entries, session, fields):
    entry = entries.get(session["sessionId"])
    return {field: entry.get(field) for field in fields} if entry else None


def _shown_wait(waits, session):
    """A wait as the list gives it; `remote` only where its thread is on the second machine."""
    shown = _shown(waits, session, ("until", "file", "thread"))
    if shown and waits[session["sessionId"]].get("remote"):
        shown["remote"] = True
    if shown and waits[session["sessionId"]].get("for"):
        shown["for"] = waits[session["sessionId"]]["for"]
    return shown


def _shown_goal(session, state):
    """A goal as the list gives it."""
    shown = _shown(state["goals"], session, ("file", "every", "since", "last_ping_at", "last_reply"))
    if shown and is_paused(session, state):
        pause = state["goals"][session["sessionId"]]["paused"]
        shown["paused"] = {"text": pause["text"], "at": pause["at"]}
    goal = state["goals"].get(session["sessionId"])
    if shown and "proofs" in goal:             # the counts only: what the session wrote of them stays in the state
        found, lacks = read_goal(goal["file"])
        if not lacks:
            marked = marked_of(goal, found)
            shown["proofs"] = {"marked": len(marked), "total": len(found),
                               "open": [number for number in found if number not in marked]}
    return shown


def shown_handoff(state, key, path, until=None):
    """When a session was told each signal and began its handoff, since its last compaction (`noted_since`, which has `path`,
    its log, and `until`); None: none of it."""
    entry = state["handoff"].get(key, {})
    noted = noted_since(entry, path, HANDOFF_TIMES, until)
    return {field: entry[field] if field in noted else None for field in HANDOFF_TIMES} if noted else None


def handing_off(session, state, now):
    """What the row says instead of the words about compacting. `handed off`: another session has taken over from it (`handed_on`);
    `handing off`: its `handoff begin` holds (`begin_holds`); `compacting`: its `compact begin` does (`compact_holds`); None:
    none of them, and a grown one is to compact."""
    if handed_on(state, session["sessionId"], session.get("file")):
        return "handed off"
    if begin_holds(session, state, now):
        return "handing off"
    return "compacting" if compact_holds(session, state, now) else None


def parked_why(key, state, path):
    """What a park came after, for the row to say: `handed off` (`handed_on`, which has `path`), or None (`changed` says the
    rest)."""
    parked = state["parked"].get(key)
    after = parked and handed_on(state, key, path) and moment(parked) >= moment(last_handover(state, key))
    return "handed off" if after else None


def state_of(session, state):
    """(the row's one word, whether it is stuck): off, parked, working, needs_owner, stuck, waiting or idle, in that
    order."""
    key = session["sessionId"]
    goal = state["goals"].get(key) or {}
    stuck = goal.get("count", 0) >= STUCK_AT
    said = (goal.get("last_reply") or {}).get("kind")
    word = ("off" if key in state["off"] or session.get("worker") else "needs_owner" if is_paused(session, state)
            else "parked" if is_parked(session, state) else "working" if session["activity"] != "idle"
            else "needs_owner" if said == "needs_owner" else "stuck" if stuck
            else "waiting" if said == "waiting" or key in state["waits"] else "idle")
    return word, stuck


def context_sizes(settings):
    """[from where the window boxes a context size, from where it fills the box]; None when they do not read."""
    sizes = [settings.get("context_plan"), settings.get("context_top")]
    return sizes if all(type(size) is int and size > 0 for size in sizes) else None


def model_unlisted(model, settings):
    """Whether a session's model is known and not one of the setting `models_ok`; one that does not read marks none."""
    listed = settings.get("models_ok")
    listed = [one for one in listed if _is_model(one)] if isinstance(listed, list) else []
    return bool(model and listed) and model not in listed


def is_lead(entry):
    """Whether a session is registered as `lead of ...`."""
    return str((entry or {}).get("purpose")).lower().startswith("lead of ")


def registrations(state, key):
    """The times known of a session's registrations; none where it is not registered. Where the declared cache stays its
    `at` is the old one, and `last_at` has the newer; in a registration from before that field only `changes` may."""
    entry, change = state["registered"].get(key), state["changes"].get(key) or {}
    if entry is None:
        return []
    times = [entry.get("at"), entry.get("last_at"),
             change.get("at") if str(change.get("what")).startswith("register") else None]
    return [moment(at) for at in times if _is_time(at)]


def registered_at(state, key):
    """When a session registered last."""
    return max(registrations(state, key), default=datetime.min.replace(tzinfo=timezone.utc))


def folder_lead(session, sessions, state):
    """The running lead of a registered helper's folder, the one registered last; None: it is a lead itself or not
    registered, or its folder has none."""
    entry = state["registered"].get(session["sessionId"])
    if not entry or is_lead(entry):
        return None
    leads = [other for other in sessions if is_lead(state["registered"].get(other["sessionId"]))
             and same_folder(session.get("folder"), other.get("folder"))
             and not handed_on(state, other["sessionId"], other.get("file"))]
    lead = max(leads, key=lambda other: registered_at(state, other["sessionId"]), default=None)
    return lead and {"sessionId": lead["sessionId"], "name": lead["name"]}


def saved_yesterday(state, now):
    """What warming saved yesterday, for the window's foot; None where that is not known (`over_known`)."""
    date = (now.date() - timedelta(days=1)).isoformat()
    usd = day_saved(date) if over_known(date, now) else None
    return None if usd is None else {"date": date, "machine": state["settings"]["name"] or platform.node(), "usd": usd}


def listing(sessions=None):
    """Everything the window shows for this machine. Reads only. `sessions`: those to show, when already listed."""
    closed = False
    try:
        sessions = list_sessions()[0] if sessions is None else sessions
    except PrimeClosed:
        sessions, closed = [], True
    state, now = load_state(), local_now()
    tools = lead_tools(state)
    until, woken, tabs = paused_until(state, now), woken_lately(now), load_tabs(now)
    rows = []
    for session in sessions:
        since = session["last_use"]
        when, reason = next_ping(session, state, since, now)
        entry = state["registered"].get(session["sessionId"])
        opened = turn_opened(session.get("file")) if session["activity"] != "idle" else None
        word, stuck = state_of(session, state)
        model = model_of(session.get("file"))
        if reason == FAR and word == "waiting":
            word = "parked"                  # it is cold till its wake: the row says so by itself
        rows.append({"sessionId": session["sessionId"], "name": session["name"], "project": session["project"],
                     "idle_min": int((now - since).total_seconds() // 60),
                     "busy_min": max(0, int((now - opened).total_seconds() // 60)) if opened else None,
                     "warm": session["sessionId"] not in state["off"] and reason not in ("parked", FAR, WORKER),
                     "cache": session.get("cache"), "cache_from": session.get("cache_from", "unknown"),
                     "purpose": entry.get("purpose") if entry else WORKER if session.get("worker")
                     else purpose_of_name(session) if tools else None,
                     "registered": bool(entry),
                     "changed": state["changes"].get(session["sessionId"]),
                     **({"off_by_rule": True} if is_off_by_rule(state, session["sessionId"]) else {}),
                     "next_ping": when.isoformat() if when else None, "reason": reason,
                     # whatever reason comes before it; a machine of an older version, which pings such a one, has no such field
                     **({"never_pinged": True} if cache_kind(session) == "5m" else {}),
                     "state": word, "stuck": stuck, "clients": session["clients"],
                     **({"no_tab": True} if no_tab(session, tabs) else {}),
                     "context": context_of(session.get("file")), "model": model,
                     **({"model_ok": False} if model_unlisted(model, state["settings"]) else {}),
                     **({"folder_lead": lead} if (lead := folder_lead(session, sessions, state)) else {}),
                     "goal": _shown_goal(session, state), "harness_goal": harness_goal(session.get("file")),
                     "parked_why": (FAR if reason == FAR else parked_why(session["sessionId"], state, session.get("file")))
                     if word == "parked" else None,
                     "wait": _shown_wait(state["waits"], session),
                     "handoff": shown_handoff(state, session["sessionId"], session.get("file")),
                     "woken_off": (None if session.get("thread")         # not measured
                                   else woken.get(session["sessionId"], {"count": 0, "usd": 0})),
                     **({"handing_off": handing} if (handing := handing_off(session, state, now)) else {})})
    return {**({} if tools else {"lead_tools": False}), **({"prime_open": False} if closed else {}),
            "paused_until": until.isoformat() if until else None, "unchecked_min": unchecked_minutes(now),
            "cache_long": cache_is_long(), "context_sizes": context_sizes(state["settings"]) if tools else None,
            "saved": saved_yesterday(state, now), "sessions": rows}


def session_id(text):
    if not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", text):
        raise argparse.ArgumentTypeError("not a session id")
    return text


def failed_lately():
    """Whether the minute check logged a failure within the hour; if not, this one counts as logged."""
    marker = HOME / "short_failed"
    try:
        if 0 <= time.time() - marker.stat().st_mtime < 3600:
            return True
    except FileNotFoundError:
        pass
    make_home()
    marker.touch()
    return False


def make_parser():
    whose = owner_shown().replace("%", "%%")         # argparse fills in a help text
    parser = argparse.ArgumentParser(prog="cachewarmer", description="Keep chosen Prime sessions' prompt cache warm.")
    commands = parser.add_subparsers(dest="command")
    checking = commands.add_parser("check", help="ping what is due (the scheduled tasks run this)")
    checking.add_argument("--dry-run", action="store_true", help="print the plan, send and write nothing")
    checking.add_argument("--short", action="store_true",
                          help="the check of every minute, which sends the 1-hour pings and the wakes")
    commands.add_parser("list", help="sessions with warm, next ping and pause").add_argument(
        "--json", action="store_true", required=True)
    commands.add_parser("costs", help="what each folder's sessions cost and what warming saved, for each of the last 7 days"
                        ).add_argument("--json", action="store_true", required=True)
    commands.add_parser("doctor", help="is everything there that CacheWarmer needs")
    counting = commands.add_parser("daily", help="what each lead spent on one day")
    counting.add_argument("--date", metavar="YYYY-MM-DD", help="default: today, so far",
                          type=lambda text: datetime.strptime(text, "%Y-%m-%d").date().isoformat())
    counting.add_argument("--json", action="store_true", help="the day's file")
    warm = commands.add_parser("set", help="warm on or off for one session")
    warm.add_argument("sessionId", type=session_id)
    warm.add_argument("value", choices=["on", "off"])
    parking = commands.add_parser("park", help="no pings for a session until you type into it")
    parking.add_argument("sessionId", type=session_id, help="a running session's id, or the start of it")
    joining = commands.add_parser("register", help="a session says what it is for and what its idle time gets")
    joining.add_argument("--id", type=session_id, help="default: RLM_SESSION_ID, the session this runs in")
    joining.add_argument("--purpose", required=True)
    joining.add_argument("--when-idle", default="warm", choices=["warm", "park", "off"], help="default: warm")
    joining.add_argument("--cache", choices=["1h"], help="default: what it declared before, else read from the session's log")
    joining.add_argument("--boot", help="one line to keep in mind after a compaction")
    joining.add_argument("--why", help="why a session that is no `lead of ...` is to be kept warm; without it, it is switched off")
    until = commands.add_parser("pause", help="pause all until a time")
    until.add_argument("--until", required=True, metavar="HH:MM or ISO time")
    aim = commands.add_parser("goal", help="a goal the session is pinged to go on with, or `done`")
    aim.add_argument("what", help="the goal's file, or: done, or: pace")
    aim.add_argument("rest", nargs="*", help=f"after `pace`: 15, 30 or off ({whose}'s); after `pause`: what {whose} is asked")
    aim.add_argument("--every", type=int, choices=GOAL_EVERY, help="minutes of quiet before each ping")
    waiting = commands.add_parser("wait", help="wake this session when something has happened, or `clear`")
    waiting.add_argument("clear", nargs="?", choices=["clear"])
    waiting.add_argument("--until", metavar="HH:MM or ISO time")
    waiting.add_argument("--file", help="until this file is there")
    waiting.add_argument("--thread", help="until this T3 thread has ended")
    waiting.add_argument("--remote", action="store_true", help="the thread is on the machine of the setting `host`")
    waiting.add_argument("--for", dest="why", metavar="WHAT", help="what will have happened: needed with --until")
    giving = commands.add_parser("handoff", help=f"only when {whose} asks for a new session: it says it starts")
    giving.add_argument("what", choices=["begin"])
    compacting = commands.add_parser("compact", help="check the audit gate, where one is set, and print the compact.run call")
    compacting.add_argument("what", choices=["begin"])
    compacting.add_argument("--checked", action="store_true",
                            help="the facts that `compact begin` listed are written down: it is not checked again")
    handing = commands.add_parser("handover", help="a session's registration, goal and wait go to the one taking over")
    handing.add_argument("old", type=session_id)
    handing.add_argument("new", type=session_id, help="a running session's id, or the start of it")
    for command in (aim, waiting, giving, compacting):
        command.add_argument("--id", type=session_id, help="default: RLM_SESSION_ID, the session this runs in")
    for command in (warm, parking, joining, aim, waiting, giving, compacting, handing, until,
                    commands.add_parser("resume", help="end the pause")):
        command.add_argument("--by", metavar="WHO", help="who makes the change, for the log")
        command.add_argument("--words", help=f"with `--by {shlex.quote(whose)}` from a lead: what {whose} typed to it, quoted")
        command.add_argument("--json", action="store_true", help="answer with the listing")
    return parser


# The commands. A handler of EXITS answers by itself and returns the exit code. A handler of CHANGES makes a change and
# says it (nothing, where the answer is the `--json` listing) and returns an exit code only where it is not 0: `main`
# prints the listing after it, for `--json`. `list` has none: it is only the listing.

def _answer(args, off, key, name, *lines):
    """Print what a command answers, as it is true for this session and its `off_line` (`true_for`): the line stands in it
    or after it. With `--json` only that line is said, on stderr."""
    if args.json:
        if off:
            print(off, file=sys.stderr)
    else:
        said = true_for("\n".join(lines), off, key, name)
        print(said, *([off] if off and off not in said else []), sep="\n")


def _set(args, own):
    set_warm(args.sessionId, args.value == "on", args.by)


def _park(args, own):
    name, words = park(args.sessionId, args.by)
    if words:
        _answer(args, off_line(own), own, name, for_owner(words))
    elif not args.json:
        print(f"parked {name}", *filter(None, [load_state()["settings"].get("park_note")]), sep="\n")


def _register(args, own):
    key, name, refusal = register(args.id, args.purpose, args.when_idle, args.cache, args.by, args.boot, args.why)
    if refusal and refusal != NO_PARK:
        print(refusal, file=sys.stderr)
    off = off_line(key, name)
    _answer(args, off, key, name, *([for_owner(NO_PARK)] if refusal == NO_PARK else []), f"registered {name}",
            *([] if args.json or off or own and not_a_lead(own) else [card()]))


def _pause(args, own):
    ends = pause(args.until, by=args.by)
    if not args.json:
        print(f"paused until {ends:%Y-%m-%d %H:%M}")


def _resume(args, own):
    resume(args.by)


def _goal(args, own):
    if (args.what == "pace" and (len(args.rest) != 1 or args.rest[0] not in (*map(str, GOAL_EVERY), "off"))
            or args.what not in ("pace", "pause", "proof") and args.rest):
        raise ValueError("`goal pace` takes 15, 30 or off, and nothing else does")
    if args.what == "pause":
        key, name, lines = pause_goal(args.id, " ".join(args.rest), args.by)
        _answer(args, off_line(key, name), key, name, *lines)
    elif args.what == "proof":
        told = set_proof(args.id, (args.rest or [""])[0], " ".join(args.rest[1:]), args.by)
        if not args.json:
            print(told)
    elif args.rest:
        name = set_pace(None if args.rest[0] == "off" else int(args.rest[0]), args.id, args.by)
        if not args.json:
            print(f"goal pace {args.rest[0]} for {name}")
    elif args.what == "done":
        key, name = end_goal(args.id, args.by)
        if not is_owner(args.by):
            _answer(args, off_line(key, name), key, name, f"goal done for {name}", for_owner(KEPT_WARM))
        elif not args.json:
            print(f"goal done for {name}")
    else:
        key, name, stays, proofs, pace = set_goal(args.what, args.every, args.id, args.by)
        off = off_line(key, name)
        _answer(args, off, key, name, "Proofs as read:", *(f"{number}. {words}" for number, words in proofs.items()),
                contract_words(name, len(proofs), pace, bool(off)), *stays)


def _handoff(args, own):
    name, words = begin_handoff(args.id, args.by, args.said_at)
    if not args.json:
        print(*([words] if words else [f"handoff begun for {name}",
                                       *filter(None, [load_state()["settings"].get("handoff_how")])]), sep="\n")
    return 3 if words else None


def _compact(args, own):
    if load_state()["settings"].get("compact_check"):       # its facts are given only here: a pipe on Windows may be cp1252
        getattr(sys.stdout, "reconfigure", lambda **_: None)(encoding="utf-8", errors="replace")
    _, words, code = begin_compact(args.id, args.by, args.checked, args.words)
    if not args.json:
        print(words)
    return code or None


def _handover(args, own):
    key, was, now_on, goal, parked, words = handover(args.old, args.new, args.by, args.said_at)
    if words:
        if not args.json:
            print(words)
        return 3
    lines, off, short = [f"handed over {was} to {now_on}"], off_line(key, now_on), short_line(key, now_on)
    if goal and "proofs" in goal:
        lines.append(contract_words(now_on, len(read_goal(goal["file"])[0]), goal["every"], bool(off), bool(short)))
    if parked:
        lines.append(f"{now_on} is parked: " + for_owner("it stays cold until {owner} writes to it."))
    if goal and goal.get("paused"):
        lines.append("The pause moved with the goal: its pings and its wake are held, as on the old session.")
    if short and not off:
        lines.append(f"{short} No goal ping goes to it"
                     + ("." if parked or goal and goal.get("paused") else ", but a wait still wakes it."))
    _answer(args, off, key, now_on, *lines)


def _wait(args, own):
    if args.clear and (args.until or args.file or args.thread or args.remote or args.why):
        raise ValueError("`wait clear` takes nothing to wait for")
    key, name, words = ((*clear_wait(args.id, args.by), None) if args.clear else
                        set_wait(args.until, args.file, args.thread, args.id, args.by, args.remote, args.why))
    if not args.clear:
        _answer(args, off_line(key, name), key, name, f"waiting: {name}", *filter(None, [words]))
    elif not args.json:
        print(f"no longer waiting: {name}")


def _costs(args, own):
    print(json.dumps(costs()))
    return 0


EXITS = {"check": lambda args, own: check(args.dry_run, args.short), "doctor": lambda args, own: doctor(),
         "daily": lambda args, own: daily(args.date, args.json), "costs": _costs}
CHANGES = {"set": _set, "park": _park, "register": _register, "pause": _pause, "resume": _resume, "goal": _goal,
           "handoff": _handoff, "compact": _compact, "handover": _handover, "wait": _wait}
FOR_LEADS = ("register", "goal", "wait", "park", "handoff", "compact", "handover")   # answered by `tools_off` while those are off


def main(argv=None):
    if sys.stdout:                      # a name the console cannot print must not end a dry run
        getattr(sys.stdout, "reconfigure", lambda **_: None)(errors="replace")
    given = sys.argv[1:] if argv is None else argv
    if given and given[0] in FOR_LEADS and not {"-h", "--help"} & set(given):      # before a usage error: it would refuse anyway
        without = ""
        with contextlib.suppress(Exception):         # a state that does not read is said by the command itself
            without = tools_off()
        if without:
            as_json = any(len(arg) > 2 and "--json".startswith(arg) for arg in given)     # argparse takes a shortened one too
            print(without, file=sys.stderr if as_json else sys.stdout)
            return 3
    args = make_parser().parse_args(argv)
    try:
        own = os.environ.get("RLM_SESSION_ID")
        if args.command is None:
            if not (own and not_a_lead(own)):
                off = without = ""
                with contextlib.suppress(Exception):         # a state that does not read says nothing of the switch
                    without = tools_off()
                    off = own and off_line(own)
                print(without or (true_for(card(), off, own) if own else card()))
            return 0
        if args.command in ("goal", "wait", "handoff", "compact", "register") and not (getattr(args, "id", None) or own):
            line = shlex.join(sys.argv[1:] if argv is None else argv)
            raise Refused("no session id: run it in the session itself, as\n"
                          f"RLM_SESSION_ID=<your session id> python {program_path()} {line}\n"
                          + for_owner("({owner}: with --id <session id> --by {by})"))
        args.said_at = None
        if own and is_owner(getattr(args, "by", None)):
            args.by, why, args.said_at = owner_via(own, args.words)
            if why:
                whom = getattr(args, "sessionId", getattr(args, "old", getattr(args, "id", "all"))) or own
                print(_refused(args.command, whom, owner(), why), file=sys.stderr)
                return 1
        elif not own and getattr(args, "by", None) and one_line(args.words or "").lower() == "owner":
            args.by = "owner"                # a window on another machine, whose name for the owner may be another
        if args.command in EXITS:
            return EXITS[args.command](args, own)
        code = CHANGES[args.command](args, own) if args.command in CHANGES else None
        if args.json:
            print(json.dumps(listing()))
        if code:
            return code
        return 0
    except Refused as refusal:          # logged already
        print(refusal, file=sys.stderr)
        return 1
    except PrimeClosed as closed:
        print(f"{args.command} failed: {closed}", file=sys.stderr)
        return 1
    except Exception as error:          # under pythonw there is nowhere to print: the log is where a failure shows
        message = f"{args.command} failed: {type(error).__name__}: {str(error)[:200]}"
        if args.command == "check" and not args.dry_run and not (args.short and failed_lately()):
            log(message)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
