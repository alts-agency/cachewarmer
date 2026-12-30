"""The replay: what cachewarmer.py sends, prints and writes, in about thirty scenarios, to be compared between two
versions of the code. It says nothing of what is right, only of whether anything changed.

    python tests/replay.py make  <folder>     run the scenarios on this checkout, write one golden file each
    python tests/replay.py check <folder>     run again, print a diff against the golden files, exit 1 when not empty
Options: --code <checkout> (default: this one), --only <name> (one scenario), -j <n> (parallel runs, default 6).

Each scenario is built as files (sessions, their logs, a state, markers, a plan for the fake sends), then each step runs
`cachewarmer.py <args>` as its own process with its own home, `tests/fake_prime.py` for prime-agent, `tests/fake_t3.py`
for t3, `tests/fake_ssh.py` for ssh and a fake `uv`. The clock is fixed by `tests/replay_site/sitecustomize.py`, so the
program is not changed. Recorded per step: exit code, stdout, stderr and each send, t3, ssh and uv call it made; at the
end every file of the home. Paths of the run and of the checkout are written `<RUN>` and `<CODE>`."""
import argparse
import copy
import difflib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
NOW = datetime.fromisoformat("2026-12-10T12:00:00+08:00")
LONG, SHORT = 20.0, 12.5                    # the price of a cache write per million: 1 hour, 5 minutes (input: 10)
GOAL_FILE = ('Eve, 10 Dec: "ship it"\nComplete only when all of this is true on the real thing:\n'
             "1. the release job is green\n2. the page shows it\n")
THREAD = "box:0a1b2c3d-0000-4000-8000-000000000001"
WORKER = "<t3_code_instructions>\nyou are a worker"
# what every scenario's state holds under its own settings: the lead tools on, the owner, and the files a team of leads may name
SETTINGS = {"lead_tools": True, "owner": "Eve", "handoff_how": "how: skill handoff (~/.agents/skills/handoff/SKILL.md)",
            "handoff_file": "docs/HANDOFF.md", "read_again": ["AGENTS.md", "docs/HANDOFF.md", "docs/TASKS.md"],
            "records": ["AGENTS.md", "docs/HANDOFF.md", "docs/TASKS.md", "TASKS.md", "docs/PLANS.md", "docs/DECISIONS.md"]}


# ---- log lines and sessions: every time is minutes from NOW (negative: before it) ---------------------------------

def at(minutes):
    return NOW + timedelta(minutes=minutes)


def reply(when, price=LONG, write=1000, read=300_000, text=None, usd=0.5):
    """An assistant reply with its usage and cost (what says which cache it wrote and how big the context is)."""
    cost = {"input": 2e-05, "cacheRead": read * 1e-6, "cacheWrite": write * price / 1e6, "output": 0, "total": usd}
    blocks = [{"type": "text", "text": text}] if text else []
    return json.dumps({"type": "message", "timestamp": at(when).isoformat(), "message": {
        "role": "assistant", "provider": "anthropic", "content": blocks, "timestamp": int(at(when).timestamp() * 1000),
        "usage": {"input": 2, "cacheRead": read, "cacheWrite": write, "output": 100, "cost": cost}}})


def entry(role, when, *blocks):
    return json.dumps({"type": "message", "timestamp": at(when).isoformat(), "message": {
        "role": role, "content": list(blocks), "timestamp": int(at(when).timestamp() * 1000)}})


def said(when, text):
    return entry("assistant", when, {"type": "text", "text": text})


def typed(when, text):
    return entry("user", when, {"type": "text", "text": text})


def agent(when, text):
    return json.dumps({"type": "custom_message", "customType": "agent_message", "timestamp": at(when).isoformat(),
                       "content": f"[from another] {text}", "details": {"from": "x", "message": text}})


def sess(name, idle=39, price=LONG, activity="idle", lines=(), read=300_000, write=1000, log=True, **row):
    """A running session whose last request was `idle` minutes ago, with `lines` after it."""
    when = -idle
    return {"name": name, "lines": [reply(when, price, write, read), *lines] if log else [],
            "row": {"id": "active-" + name, "sessionId": "durable-" + name, "sessionName": name,
                    "cwd": "\\\\?\\C:\\work\\proj", "activity": activity, "rlmDepth": 0, "lifecycle": "live",
                    "modified": at(when).isoformat(),
                    "firstMessage": "SECRET FIRST MESSAGE", **row}}


def compaction(when, before=301_002):
    """The entry prime-agent writes after a compaction in place (its fields as in a real log)."""
    return json.dumps({"type": "compaction", "id": "c0", "parentId": "p0", "timestamp": at(when).isoformat(),
                       "summary": "what was done", "firstKeptEntryId": "k0", "tokensBefore": before, "fromHook": False,
                       "usage": {"input": 2, "cacheRead": before - 2, "cacheWrite": 0, "output": 3000, "cost": {
                           "input": 2e-05, "cacheRead": 0.3, "cacheWrite": 0, "output": 0.15, "total": 0.45}}})


def refined(when):
    """What prime-agent logs for its own request after a compaction (as in a real log)."""
    return json.dumps({"type": "custom", "customType": "model_usage", "timestamp": at(when).isoformat(), "data": {
        "source": "refine", "usage": {"input": 2, "cacheRead": 0, "cacheWrite": 20_000, "output": 900, "cost": {
            "input": 2e-05, "cacheRead": 0, "cacheWrite": 0.4, "output": 0.05, "total": 0.45}}}})


def helper(name, idle=90):
    return sess(name, idle, rlmDepth=1)


def saved(name, idle=90):
    return sess(name, idle, lifecycle="saved")


def worker(name, idle=90):
    return sess(name, idle, firstMessage=WORKER)


def me(name):
    return "durable-" + name


# ---- scenarios -------------------------------------------------------------------------------------------------

def step(*args, minute=0, own=None, env=None, sessions=None, append=None, files=None, plan=None, threads=None,
         remote=None, modified=None, stale=False, activity=None):
    """One run of the program, `minute` minutes after NOW. `own`: it runs in that session (RLM_SESSION_ID).
    `sessions`: written again (rows and logs); `append`: {name: [lines]} added to a session's log; `files`: {name:
    text} written under the run's folder `fake`; `plan`: what the next sends do; `threads`, `remote`: statuses; `modified`: {name: minute} the rows' last write;
    `activity`: {name: activity} the rows from then on.
    The minute task runs every minute, so a `--short` step finds its marker 30 seconds old, unless it is `stale`."""
    return {"args": list(args), "minute": minute, "own": own, "env": env or {}, "sessions": sessions, "append": append, "modified": modified, "stale": stale, "activity": activity,
            "files": files, "plan": plan, "threads": threads, "remote": remote}


def scenario(name, sessions, *steps, state=None, markers=None, files=None, threads=None, remote=None, plan=None, base=SETTINGS):
    """`markers`: {file of the home: seconds from NOW} (the file is made, with that age). `base`: the settings under the
    state's own; None: none, and with no `state` the home starts without a state.json."""
    return {"name": name, "sessions": sessions, "steps": list(steps), "state": state, "markers": markers or {},
            "files": files or {}, "threads": threads, "remote": remote, "plan": plan, "base": base}


def goal_state(*names, every=15, since=-300, **more):
    return {"goals": {me(n): {"file": "<RUN>/fake/goal.md", "every": every, "since": at(since).isoformat(), **more}
                      for n in names}}


def known_wake_and_woken_off(state):
    """`job` has a job 30 hours ahead that its pings pay for (39 at its price): a minute check pings it every 56 minutes,
    also after 24 quiet hours, and the 15-minute check a minute later reads the jobs and measures. `far` waits for a time
    its pings do not pay for: none, and its wake. `off` is woken twice. The first check past midnight writes the day's file."""
    ping, steps = "CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed.", []
    woken = lambda when, usd, text="look at this": [agent(when, text), reply(when + 1, write=300_000, read=0, usd=usd)]  # noqa: E731
    others = {168: {"off": woken(130, 4.0)}, 280: {"off": woken(250, 3.0)},
              1288: {"far": woken(1232.1, 6.0, "CacheWarmer: it is 8:32am; continue.")}}
    for when in range(56, 28 * 56, 56):
        more = others.get(when, {})
        steps.append(step("check", "--short", minute=when, append=more, modified={
            name: datetime.fromisoformat(json.loads(lines[-1])["timestamp"]).timestamp() / 60 - NOW.timestamp() / 60
            for name, lines in more.items()}))
        steps.append(step("check", minute=when + 1, modified={"job": when + 0.2}, append={"job": [
            agent(when + 0.1, ping), reply(when + 0.2, 40.0, 500, text="CacheWarmed", usd=0.3)]}))
        if when == 280:
            steps.append(step("list", "--json", minute=282))
    return scenario("known_wake_and_woken_off", [],          # measured from the day before on: this day gets its file
                    step("check", minute=-1440, sessions=[]),
                    step("wait", "--until", at(1200).isoformat(), "--for", "the job", own=me("far"),
                         sessions=[sess("job", 0, 40.0), sess("far", 5), sess("off", 5)]),
                    step("set", me("off"), "off", "--by", "Eve"), step("check", "--short"),
                    step("check", minute=1), *steps, state=state,
                    files={"schedule.json": json.dumps({"jobs": [{
                        "id": "job-1", "status": "active", "source": "rlm_heartbeat", "sessionId": me("job"),
                        "nextRunAt": at(1800).isoformat()}]})})


def tools_off_two_days():
    """A new install, and one still session of 390,000 tokens: checks for two days. Its keep-warm pings are answered, and
    they are all it is sent: 18 of them, then warming no longer pays."""
    ping = "CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed."
    steps, answered = [], {}
    for number, when in enumerate(range(56, 48 * 60 + 56, 56), 1):
        steps.append(step("check", "--short", minute=when, **answered))
        answered = {} if number > 18 else {"modified": {"quiet": when + 0.2}, "append": {"quiet": [
            agent(when + 0.1, ping), reply(when + 0.2, write=500, read=390_000, text="CacheWarmed", usd=0.4)]}}
        if number % 13 == 0:                     # the 15-minute check measures, and writes the day's file past midnight
            steps.append(step("check", minute=when + 1, **answered))
            answered = {}
    return scenario("tools_off_two_days", [sess("quiet", 0, read=390_000)], step("check"), *steps,
                    step("list", "--json", minute=48 * 60 + 57), base=None)


def tools_off_with_saved():
    """What was saved for leads while their tools were on, and they are off now: it stays as it is and does nothing. The
    parked session is pinged, and a switch off and on again leaves the wait and the park. The file is one from before the
    fields `owner_park` and `owner_pace` had these names: it keeps the old ones beside them."""
    held = {"until": at(-10).isoformat(), "file": None, "thread": None, "at": at(-60).isoformat(), "for": "the job"}
    off_and_on = [step("set", me(name), value, "--by", "Eve", minute=minute) for minute, name, value in
                  ((3, "waits", "off"), (4, "waits", "on"), (5, "parked", "off"), (6, "parked", "on"))]
    return scenario("tools_off_with_saved", [sess("goal", 30), sess("waits", 20), sess("parked", 56), sess("lead", 20)],
                    step("check", "--short"), step("check", minute=1), step("check", "--short", minute=2), *off_and_on,
                    step("check", "--short", minute=30), step("check", minute=31), step("list", "--json", minute=32),
                    state={**goal_state("goal"), "waits": {me("waits"): held}, "parked": {me("parked"): at(-50).isoformat()},
                           "max_park": {me("parked"): at(-50).isoformat()}, "max_pace": {me("goal"): 15},
                           "registered": {me("lead"): {"purpose": "lead of proj", "when_idle": "warm", "cache": None,
                                                       "at": at(-60).isoformat()}},
                           "settings": {"lead_tools": False, "owner": "Eve"}},
                    files={"goal.md": GOAL_FILE}, base={})


def build():
    quiet, mix = sess("quiet", 39), [sess("quiet", 39), sess("fresh", 5), sess("working", 90, activity="working"),
                                     helper("helper"), saved("saved")]
    fresh_minute = {"last_minute_check": -30}
    cold = sess("quiet", 57)
    state = lambda **more: {"settings": {"context_reborn": 10 ** 9}, **more}        # noqa: E731  no size signal
    return [
        known_wake_and_woken_off(state()),           # first: it is the longest
        tools_off_two_days(), tools_off_with_saved(),
        scenario("quiet_1h_due", [quiet], step("check"), step("check", minute=10), step("check", minute=20)),
        scenario("mixed_dry_run", mix, step("check", "--dry-run"), step("check"), step("check", "--dry-run", minute=1)),
        scenario("five_minute_session", [sess("quiet", 3, SHORT)], step("check", "--short"), step("check", "--short", minute=4),
                 step("check", "--short", minute=20), step("list", "--json", minute=20), markers=fresh_minute),
        scenario("minute_check_pings_1h", [sess("quiet", 56)], step("check", "--short"), step("check", minute=1),
                 step("check", "--short", minute=5), markers=fresh_minute),
        scenario("minute_check_failed", [sess("quiet", 56)], step("check", "--short"), step("check", minute=1),
                 plan=[{"exit": 1}, {"exit": 1}], markers=fresh_minute),
        scenario("send_fails_cleanly", [quiet, sess("other", 45)], step("check"), step("check", minute=1),
                 plan=[{"exit": 3}, {"exit": 3}, {"exit": 0}, {"exit": 0}]),
        scenario("cold_over_limit_and_busy", [cold, sess("old", 1500), sess("busy", 50, activity="working")],
                 step("check"), step("check", minute=60)),
        scenario("parked_then_typed", [quiet], step("park", me("quiet"), "--by", "Eve"), step("check", minute=1),
                 step("check", minute=2, append={"quiet": [typed(1, "back")]}), step("list", "--json", minute=2)),
        scenario("off_by_owner_and_by_itself", [quiet, sess("other", 45)],
                 step("set", me("quiet"), "off", "--by", "Eve"), step("check", minute=1),
                 step("set", me("other"), "off", own=me("other")), step("check", minute=2),
                 step("set", me("quiet"), "on", own=me("quiet")), step("check", minute=3),
                 step("set", me("quiet"), "on", "--by", "Eve"), step("check", minute=4)),
        scenario("pause_all_and_resume", [quiet], step("pause", "--until", "23:59", "--by", "Eve"), step("check"),
                 step("pause", "--until", "23:59", own=me("quiet")), step("resume", "--by", "Eve", minute=1),
                 step("check", minute=2)),
        scenario("goal_ping_each_pace", [sess("quiet", 20), sess("slow", 20)], step("check", "--dry-run"),
                 step("goal", "<RUN>/fake/goal.md", "--every", "30", "--id", me("slow"), "--by", "Eve"),
                 step("goal", "<RUN>/fake/goal.md", "--every", "15", "--id", me("quiet"), "--by", "Eve"),
                 step("check", "--short"), step("check", "--short", minute=10), step("check", "--short", minute=20),
                 step("goal", "pace", "30", "--id", me("quiet"), "--by", "Eve", minute=21),
                 step("check", "--short", minute=40), step("goal", "pace", "off", "--id", me("quiet"), "--by", "Eve", minute=41),
                 step("check", "--short", minute=70), files={"goal.md": GOAL_FILE}, markers=fresh_minute),
        scenario("goal_set_by_the_session", [sess("quiet", 5)],
                 step("goal", "<RUN>/fake/goal.md", "--every", "15", own=me("quiet")),
                 step("goal", "done", own=me("quiet")), step("goal", "proof", "1", "the release job is green", own=me("quiet")),
                 step("goal", "proof", "2", "the page shows it", own=me("quiet")), step("goal", "done", own=me("quiet")),
                 step("goal", "done", "--id", me("quiet"), "--by", "Eve", minute=1),
                 files={"goal.md": GOAL_FILE}, markers=fresh_minute),
        scenario("goal_paused_for_owner", [sess("quiet", 20)],
                 step("goal", "pause", "which of the two?", own=me("quiet")), step("check", "--short"),
                 step("check", "--short", minute=30, append={"quiet": [typed(29, "the first")]}), state=goal_state("quiet"),
                 files={"goal.md": GOAL_FILE}, markers=fresh_minute),
        scenario("goal_stuck_after_three_answers", [sess("quiet", 20)],
                 step("check", "--short"),
                 *[step("check", "--short", minute=m, modified={"quiet": m - 19.5},
                        append={"quiet": [agent(m - 19.8, "CacheWarmer goal ping 12:00pm: continue the goal in goal.md."),
                                          reply(m - 19.5, write=500, text="needs Eve: which of the two?")]}) for m in (20, 40, 60, 80)],
                 state=goal_state("quiet"), files={"goal.md": GOAL_FILE}, markers=fresh_minute),
        scenario("wait_until_a_time", [sess("quiet", 5)],
                 step("wait", "--until", "12:30", "--for", "the job", own=me("quiet")), step("check", "--short", minute=10),
                 step("check", "--short", minute=31), step("check", "--short", minute=32),
                 step("wait", "clear", own=me("quiet"), minute=33), markers=fresh_minute),
        scenario("wait_for_a_file", [sess("quiet", 5)],
                 step("wait", "--file", "<RUN>/fake/done.txt", own=me("quiet")), step("check", "--short", minute=1),
                 step("check", "--short", minute=2, files={"done.txt": "x"}), step("check", "--short", minute=3),
                 markers=fresh_minute),
        scenario("wait_for_a_thread", [sess("quiet", 5), sess("other", 5)],
                 step("wait", "--thread", THREAD, own=me("quiet")), step("wait", "--thread", THREAD, own=me("other")),
                 step("check", "--short", minute=1), step("check", "--short", minute=2, threads={THREAD: "completed"}),
                 step("check", "--short", minute=3), threads={THREAD: "running"}, markers=fresh_minute),
        scenario("wait_for_a_thread_that_asks", [sess("quiet", 5)],
                 step("wait", "--thread", THREAD, own=me("quiet")),
                 step("check", "--short", minute=1, threads={THREAD: {"status": "running", "pendingRequestCount": 1}}),
                 threads={THREAD: "running"}, markers=fresh_minute),
        scenario("wait_for_a_thread_here_that_is_junk", [sess("quiet", 5)],
                 step("wait", "--thread", THREAD, own=me("quiet")),
                 step("check", "--short", minute=1, threads={THREAD: "junk"}),
                 step("check", "--short", minute=2, threads={}), threads={THREAD: "running"}, markers=fresh_minute),
        scenario("wait_for_a_thread_on_the_other_machine", [sess("quiet", 5)],
                 step("wait", "--thread", THREAD, "--remote", own=me("quiet")), step("check", "--short", minute=1),
                 step("check", "--short", minute=2, remote={THREAD: "completed"}), remote={THREAD: "running"},
                 state={"settings": {"host": "ws", "host_name": "desktop"}}, markers=fresh_minute),
        scenario("register_each_way", [sess("quiet", 39), sess("other", 45), sess("third", 50)],
                 step("register", "--purpose", "lead", "--when-idle", "warm", own=me("quiet")),
                 step("register", "--purpose", "a\nlead", "--when-idle", "off", "--id", me("other"), "--by", "Eve"),
                 step("register", "--purpose", "lead", "--when-idle", "park", "--cache", "1h", own=me("third")),
                 step("list", "--json"), step("check", minute=1)),
        scenario("handover_with_goal_and_pause", [sess("old", 20), sess("new", 2)],
                 step("register", "--purpose", "lead of proj", "--when-idle", "warm", own=me("old")),
                 step("wait", "--until", "23:59", "--for", "the job", own=me("old")),
                 step("goal", "pause", "which?", own=me("old")),
                 step("handover", me("old"), me("new"), "--by", "Eve"), step("check", "--short", minute=1),
                 state=goal_state("old"), files={"goal.md": GOAL_FILE}, markers=fresh_minute),
        scenario("handoff_begin_and_sizes", [sess("a", 20, read=390_000), sess("b", 20, read=430_000),
                                              sess("c", 20, read=460_000)],
                 step("check", "--short"), step("check", "--short", minute=1), step("handoff", "begin", own=me("c")),
                 step("check", "--short", minute=30), step("check", minute=31), markers=fresh_minute),
        scenario("far_wait", [sess("quiet", 5)],
                 step("wait", "--until", "15:00", "--for", "the job", own=me("quiet")), step("check", minute=10),
                 step("check", minute=60), step("check", "--short", minute=180),
                 step("check", "--short", minute=181), state={"settings": {"limit_hours": 1}}, markers=fresh_minute),
        scenario("far_wait_by_price", [sess("quiet", 5)],          # its prices pay for 19 pings, and `limit_hours` is not it
                 step("wait", "--until", "2026-12-11T18:00:00+08:00", "--for", "the job", own=me("quiet")),
                 step("check", minute=10), step("check", "--short", minute=50), step("check", minute=60),
                 step("list", "--json", minute=61), step("check", "--short", minute=1800),
                 step("check", "--short", minute=1801), state={"settings": {"limit_hours": 72}}, markers=fresh_minute),
        scenario("handoff_begin_under_the_line", [sess("small", 20, read=50_000)],
                 step("handoff", "begin", own=me("small")),
                 state={"settings": {"context_reborn": 100_000},
                        "starts": {me("small"): {"tokens": 50_000, "at": at(-300).isoformat()}}}),
        scenario("compact_begin_and_after", [sess("quiet", 5), sess("idle", 5)],
                 step("register", "--purpose", "lead of proj", "--when-idle", "warm", own=me("quiet")),
                 step("goal", "<RUN>/fake/goal.md", "--every", "30", own=me("quiet")),
                 step("wait", "--until", "16:00", "--for", "the job", own=me("quiet")),
                 step("compact", "begin", own=me("quiet")), step("compact", "begin", own=me("idle")),
                 step("check", "--short", minute=8, modified={"quiet": 2.5}, append={"quiet": [
                     compaction(2), reply(2.5, read=20_000, write=30_000, text="Compacted.")]}),
                 step("check", "--short", minute=9), step("check", "--short", minute=59),
                 step("check", "--short", minute=60), step("check", "--short", minute=61),
                 state={"settings": {"compact_gate": "<RUN>/fake/gate.py"}},
                 files={"goal.md": GOAL_FILE, "gate.py": "raise SystemExit(0)\n"}, markers=fresh_minute),
        scenario("compact_day_file", [sess("quiet", 5)],          # measured from this day on: the next one gets a file
                 step("check"), step("register", "--purpose", "lead of proj", "--when-idle", "warm", own=me("quiet")),
                 step("compact", "begin", own=me("quiet"), minute=1450, append={"quiet": [
                     typed(1440, "do the audit"), reply(1445, read=390_000), reply(1449, read=391_000)]}),
                 step("check", minute=1470, modified={"quiet": 1460}, append={"quiet": [
                     compaction(1452, 392_002), refined(1453), reply(1455, read=20_000, write=30_000),
                     reply(1456, read=51_000, text="I have read them."), typed(1458, "compact"), reply(1459, read=60_000),
                     compaction(1460, 61_002)]}),
                 step("check", minute=2200), step("daily", "--date", "2026-12-11", minute=2201),
                 step("daily", "--date", "2026-12-11", "--json", minute=2201),
                 state={"settings": {"compact_gate": "<RUN>/fake/gate.py"}}, files={"gate.py": "raise SystemExit(0)\n"}),
        scenario("busy_told_its_size",                            # one at work and one quiet pass 200k; `after` was compacted: told as their turns end
                 [sess("busy", 0, read=198_000, activity="working"), sess("quiet", 3, read=204_000),
                  sess("small", 0, read=198_000, activity="working"), sess("after", 0, read=150_000, activity="working")],
                 step("register", "--purpose", "lead of proj", "--when-idle", "warm", own=me("after")),
                 step("check", "--short"),
                 step("check", "--short", minute=1, append={
                     "busy": [typed(0.2, "build"), reply(0.5, read=204_000)],
                     "after": [compaction(0.3, 151_002), reply(0.6, read=20_000, write=30_000)]}),
                 step("check", "--short", minute=2), step("check", "--short", minute=3),
                 step("check", "--short", minute=4, append={"busy": [reply(3.5, read=235_000)]}),
                 step("check", "--short", minute=5, append={"busy": [reply(4.5, read=239_000, text="Built.")]},
                      modified={"busy": 4.5, "after": 4.5}, activity={"busy": "idle", "after": "idle"}),
                 step("check", "--short", minute=6),
                 step("check", "--short", minute=60, activity={"busy": "working"}), step("list", "--json", minute=60),
                 state={"settings": {"context_plan": 200_000, "context_remind": 230_000}}, markers=fresh_minute),
        scenario("reborn_known_small_and_unknown_start",
                 [sess("known", 50, read=400_000), sess("small", 50, read=120_000), sess("unknown", 50, read=400_000)],
                 step("check", "--dry-run"), step("check"), step("check", minute=2),
                 state={"settings": {"context_reborn": 100_000, "limit_hours": 1},
                        "starts": {me(n): {"tokens": 100_000, "at": at(-300).isoformat()} for n in ("known", "small")}}),
        scenario("last_warm_and_last_warm_waiting", [sess("a", 50, read=400_000), sess("b", 50, read=400_000)],
                 step("wait", "--until", "23:59", "--for", "the job", own=me("b")), step("check"), step("check", minute=1),
                 state={"settings": {"limit_hours": 1, "context_reborn": 100_000},
                        "starts": {me(n): {"tokens": 100_000, "at": at(-300).isoformat()} for n in ("a", "b")}}),
        scenario("last_warm_waiting_for_a_file", [sess("a", 50, read=400_000), sess("b", 50, read=400_000)],
                 step("wait", "--file", "<RUN>/fake/done.txt", "--for", "the job", own=me("b")), step("check"), step("check", minute=1),
                 state={"settings": {"limit_hours": 1, "context_reborn": 100_000},
                        "starts": {me(n): {"tokens": 100_000, "at": at(-300).isoformat()} for n in ("a", "b")}}),
        scenario("pace_off_and_cold_cache_lines", [sess("quiet", 70), sess("other", 70)],
                 step("goal", "pace", "off", "--id", me("quiet"), "--by", "Eve"), step("check"), step("check", minute=40),
                 step("check", minute=80), state={**goal_state("quiet", "other"), "settings": {"context_reborn": 100_000}},
                 files={"goal.md": GOAL_FILE}),
        scenario("daily_and_list", [sess("quiet", 39), sess("busy", 50, activity="working")],
                 step("check"), step("daily", "--date", "2026-12-10"), step("daily", "--json"), step("list", "--json"),
                 step("daily", "--date", "2026-12-09", "--json")),
        scenario("refusals_and_bad_input", [quiet],
                 step("set", me("quiet"), "off", "--by", "Eve", own=me("quiet")), step("pause", "--until", "never"),
                 step("goal", "x.md", "--every", "15", own="someone-else", env={}), step("wait", "clear", "--until", "12:00"),
                 step("park", "no-such"), step("goal", "pace", "7", "--id", me("quiet"), "--by", "Eve"), step()),
        scenario("sessions_list_fails_or_is_odd", [quiet, {**sess("odd", 45), "row": {"id": 5, "sessionId": 6}}],
                 step("check"), step("check", env={"FAKE_FAIL": "sessions"}), step("check", env={"FAKE_FAIL": "send"}, minute=60)),
    ]


# ---- running one -----------------------------------------------------------------------------------------------

def norm(value, paths):
    """Every path of the run and of the checkout written the same way, in strings, lists and dicts."""
    if isinstance(value, str):
        for text, name in paths:
            value = value.replace(text, name)
        return value
    if isinstance(value, list):
        return [norm(item, paths) for item in value]
    if isinstance(value, dict):
        return {norm(key, paths): norm(item, paths) for key, item in value.items()}
    return value


def lines_of(path, seen):
    """The lines of a file added since the last look: the first `seen` are known."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line) for line in lines[seen:]], len(lines)


def run_one(case, code):
    run = Path(tempfile.mkdtemp(dir=ROOT / "tmp", prefix="replay-")).resolve()
    try:
        return play(case, code, run)
    finally:
        shutil.rmtree(run, ignore_errors=True)


def play(case, code, run):
    home, fake, bin_, profile = run / "home", run / "fake", run / "bin", run / "profile"
    for folder in (fake, bin_, profile):
        folder.mkdir()
    (bin_ / "uv.cmd").write_text('@echo %* >> "%FAKE_DIR%\\uvcalls.txt"\r\n@if exist "%FAKE_DIR%\\uvfail" (echo it did not start & exit /b 3)\r\n'
                                 '@exit /b 0\r\n', encoding="utf-8")
    paths = [(str(run), "<RUN>"), (run.as_posix(), "<RUN>"), (str(code), "<CODE>"), (code.as_posix(), "<CODE>"),
             (platform.node(), "<HOST>")]
    inside = lambda text: text.replace("<RUN>", run.as_posix())          # noqa: E731
    for name, text in case["files"].items():
        (fake / name).write_text(text, encoding="utf-8")
    home.mkdir()
    state, base = case["state"] or {}, case["base"]
    if base is not None:
        state = {**state, "settings": {**base, **state.get("settings", {})}}
    if state:
        (home / "state.json").write_text(inside(json.dumps(state)), encoding="utf-8")
    for name, seconds in case["markers"].items():
        home.mkdir(exist_ok=True)
        (home / name).touch()
        stamp = (NOW + timedelta(seconds=seconds)).timestamp()
        os.utime(home / name, (stamp, stamp))
    seen = {"sent.jsonl": 0, "t3calls.jsonl": 0, "sshcalls.jsonl": 0}
    steps, rows = [], copy.deepcopy(case["sessions"])      # one session is in several scenarios, and these run at once
    for number, then in enumerate(case["steps"]):
        if then["sessions"] is not None or number == 0:
            rows = copy.deepcopy(then["sessions"]) if then["sessions"] is not None else rows
            (fake / "sessions.json").write_text(json.dumps({"sessions": [one["row"] for one in rows]}), encoding="utf-8")
            for one in rows:
                if one["lines"]:
                    (fake / f"{one['name']}.jsonl").write_text("\n".join(one["lines"]) + "\n", encoding="utf-8")
                    one["row"]["sessionFile"] = str(fake / f"{one['name']}.jsonl")
            (fake / "sessions.json").write_text(json.dumps({"sessions": [one["row"] for one in rows]}), encoding="utf-8")
        for name, minute in (then["modified"] or {}).items():
            next(one for one in rows if one["name"] == name)["row"]["modified"] = at(minute).isoformat()
            (fake / "sessions.json").write_text(json.dumps({"sessions": [one["row"] for one in rows]}), encoding="utf-8")
        for name, activity in (then["activity"] or {}).items():
            next(one for one in rows if one["name"] == name)["row"]["activity"] = activity
            (fake / "sessions.json").write_text(json.dumps({"sessions": [one["row"] for one in rows]}), encoding="utf-8")
        for name, lines in (then["append"] or {}).items():
            with (fake / f"{name}.jsonl").open("a", encoding="utf-8") as handle:
                handle.write("".join(line + "\n" for line in lines))
        for name, text in (then["files"] or {}).items():
            (fake / name).write_text(text, encoding="utf-8")
        for name, wanted in (("plan.json", then["plan"] or (case["plan"] if number == 0 else None)),
                             ("threads.json", then["threads"] if then["threads"] is not None else case["threads"]),
                             ("remote.json", then["remote"] if then["remote"] is not None else case["remote"])):
            if wanted is not None:
                (fake / name).write_text(json.dumps(wanted), encoding="utf-8")
        if "--short" in then["args"] and not then["stale"]:
            home.mkdir(exist_ok=True)
            (home / "last_minute_check").touch()
            marked = (NOW + timedelta(minutes=then["minute"], seconds=-30)).timestamp()
            os.utime(home / "last_minute_check", (marked, marked))
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("CACHEWARMER_", "RLM_", "FAKE_", "PI_", "PRIME_", "REPLAY_"))}
        env.update(CACHEWARMER_HOME=str(home), CACHEWARMER_PRIME=str(TESTS / "fake_prime.py"),
                   CACHEWARMER_T3=str(TESTS / "fake_t3.py"), FAKE_DIR=str(fake), REPLAY_SSH=str(TESTS / "fake_ssh.py"),
                   REPLAY_NOW=(NOW + timedelta(minutes=then["minute"])).isoformat(),
                   PYTHONPATH=str(TESTS / "replay_site"), PYTHONHASHSEED="0", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                   PATH=str(bin_) + os.pathsep + os.environ.get("SystemRoot", "") + "\\System32", USERPROFILE=str(profile),
                   HOME=str(profile), COLUMNS="200")
        if then["own"]:
            env["RLM_SESSION_ID"] = then["own"]
        env.update(then["env"])
        before = datetime.now().timestamp() - 1
        done = subprocess.run([sys.executable, str(code / "cachewarmer.py"), *map(inside, then["args"])], env=env,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                              cwd=str(run))
        stamp = (NOW + timedelta(minutes=then["minute"])).timestamp()      # what this run wrote is of its time
        for path in home.rglob("*") if home.exists() else ():
            if path.is_file() and path.stat().st_mtime >= before:
                os.utime(path, (stamp, stamp))
        recorded = {"args": then["args"], "minute": then["minute"], "own": then["own"], "code": done.returncode,
                    "stdout": done.stdout, "stderr": done.stderr}
        for name, key in (("sent.jsonl", "sent"), ("t3calls.jsonl", "t3"), ("sshcalls.jsonl", "ssh")):
            recorded[key], seen[name] = lines_of(fake / name, seen[name])
        uv = fake / "uvcalls.txt"
        recorded["uv"] = uv.read_text(encoding="utf-8").splitlines() if uv.exists() else []
        uv.unlink(missing_ok=True)
        steps.append(norm(recorded, paths))
    files = {}
    for path in sorted(home.rglob("*")) if home.exists() else []:
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            name = path.relative_to(home).as_posix()
            files[name] = (norm(json.loads(text), paths) if name.endswith(".json") and text.strip()
                           else norm(text.splitlines(), paths))
    return {"scenario": case["name"], "steps": steps, "home": files}


def run_all(code, only=None, jobs=6):
    (ROOT / "tmp").mkdir(exist_ok=True)
    cases = [case for case in build() if not only or case["name"] == only]
    with ThreadPoolExecutor(jobs) as pool:
        return {case["name"]: json.dumps(done, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
                for case, done in zip(cases, pool.map(lambda case: run_one(case, code), cases))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("action", choices=["make", "check"])
    parser.add_argument("folder")
    parser.add_argument("--code", default=str(ROOT), help="the checkout to run (default: this one)")
    parser.add_argument("--only")
    parser.add_argument("-j", type=int, default=6)
    args = parser.parse_args(argv)
    code, folder = Path(args.code).resolve(), Path(args.folder)
    made = run_all(code, args.only, args.j)
    if args.action == "make":
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in made.items():
            (folder / f"{name}.json").write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {len(made)} golden files to {folder}")
        return 0
    differ = []
    for name, text in made.items():
        path = folder / f"{name}.json"
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        if old != text:
            differ += difflib.unified_diff(old.splitlines(), text.splitlines(), f"golden/{name}", f"now/{name}", lineterm="")
    missing = [] if args.only else sorted(p.stem for p in folder.glob("*.json") if p.stem not in made)
    differ += [f"golden file without a scenario: {name}" for name in missing]
    if differ:
        print("\n".join(differ))
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main())
