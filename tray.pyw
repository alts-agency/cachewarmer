"""The tray icon and its window: warm on or off per Prime session, pause all until a time, resume all.

This machine's sessions come from cachewarmer.py directly; those of a second machine, if one is set, over ssh from
its own copy.
"""
import argparse
import contextlib
import ctypes
import json
import math
import os
import platform
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

import cachewarmer

MENU_PAUSE = "09:00"
MUTEX = "CacheWarmer-tray"
PAUSE_CHOICES = [f"{hour:02}:00" for hour in range(6, 15)]
REFRESH_MS = 60_000
BUSY_LONG = 180                                  # minutes in one turn from which a row says so in amber
PACES = ("15", "30", "off")                      # the goal pings of a lead, as its menu offers them
PACE_KEPT = timedelta(days=1)                    # a pace that did not arrive in this long is not sent any more
ROWS_KEPT = timedelta(minutes=10)                # a machine that fails keeps its rows this long from its first failed call
PACE_HEAD = "Goal ping when quiet for"             # the first line of the menu: not a choice
PACE_CHOICES = [("15 minutes", "15"), ("30 minutes", "30"), (None, None), ("No goal pings (keep the goal)", "off")]
PERIODS = {"Today": (0,), "Yesterday": (1,), "Last 7 days": range(6, -1, -1)}     # of the costs view: how many days ago
DASH = "\u2013"                                  # where the costs view has no amount
MODEL = re.compile(r"claude-([a-z]+)-([0-9]{1,2})-([0-9]{1,2})")    # an id with a short form; a date is no minor


def clock(when):
    return f"{when.hour % 12 or 12}:{when:%M} {'am' if when.hour < 12 else 'pm'}"


def until_text(when, now):
    days = (when.date() - now.date()).days
    return clock(when) + ("" if days == 0 else " tomorrow" if days == 1 else f" on {when:%a}")


def when_text(text, now):
    """When something happened: the time today, else the day."""
    when = datetime.fromisoformat(text).astimezone(now.tzinfo)
    return clock(when) if when.date() == now.date() else f"{when.day} {when:%b}"


def since_text(when, now):
    """Since when: the time, with the day when that is not today."""
    when = when.astimezone(now.tzinfo)
    return clock(when) + ("" if when.date() == now.date() else f", {when.day} {when:%b}")


def size_text(tokens):
    return f"{max(1, round(tokens / 1000))}k" if tokens else ""


def started_at(name):
    """The time of day a session's name says it started; "" when it does not."""
    found = cachewarmer.NAME_STAMP.search(name)
    hour, minute = (int(found[1]), int(found[2])) if found else (24, 0)
    return clock(datetime(2000, 1, 1, hour, minute)) if hour < 24 and minute < 60 else ""


def model_text(model):
    """A model's id in short: "Opus 5.6"; one of another form as it is, without its "claude-"."""
    found = MODEL.fullmatch(model or "")
    return f"{found[1].title()} {found[2]}.{found[3]}" if found else (model or "").removeprefix("claude-")


def idle_text(minutes):
    if minutes < 100:
        return f"{minutes} min"
    return f"{minutes // 60} h" if minutes < 48 * 60 else f"{minutes // 1440} d"


def money(usd):
    """An amount of the costs view: "$1,234.56", "-$0.78"."""
    return f"{'-' if usd < 0 else ''}${abs(usd):,.2f}"


def tokens_text(tokens):
    """Tokens in the costs view: "343M", "0.1M", "61k", "<1k"; a dash for none."""
    if tokens >= 99_500_000:
        return f"{round(tokens / 1e6)}M"
    if tokens >= 99_500:
        return f"{tokens / 1e6:.1f}M"
    return f"{round(tokens / 1000)}k" if tokens >= 1000 else "<1k" if tokens else DASH


def summed(rows):
    """The rows of some days as one for each folder, the most spent first, that of all others last. Its `lines`: one for each
    model, the dearest first and what names none (None) last; a row that tells no model has one, with model "". Tokens that
    are not known count as none. What was spent is rounded to cents only here."""
    folders = {}
    for row in rows:
        folders.setdefault(row["name"] and row["name"].casefold(), []).append(row)
    found = []
    for mine in sorted(folders.values(), key=lambda mine: (mine[0]["name"] is None, -sum(row["spent"] for row in mine))):
        models = {}
        for row in mine:
            for one in row.get("models", ()):            # an older version sends none
                line = models.setdefault(one["model"], {"model": one["model"], "read": 0, "written": 0, "spent": 0})
                for key in ("read", "written", "spent"):
                    line[key] += one[key] or 0
        lines = list(models.values()) or [{"model": "", "read": 0, "written": 0, "spent": sum(row["spent"] for row in mine)}]
        lines.sort(key=lambda line: (line["model"] is None, -round(line["spent"], 6), line["model"] or ""))
        found.append({"name": mine[-1]["name"], "saved": round(sum(row["saved"] for row in mine), 2),
                      "lines": [{**line, "spent": round(line["spent"], 2)} for line in lines]})
    return found


# ---- the machines ----------------------------------------------------------------------------------------------
# A backend is called with one change (or "list"), makes it, and answers with that machine's listing; called with
# "costs" it answers with that machine's costs.

def local(command, *args):
    if command == "costs":
        return cachewarmer.costs()
    if command == "pace":
        session_id, value = args
        try:
            cachewarmer.set_pace(None if value == "off" else int(value), session_id, by="owner")
        except ValueError as error:          # no goal any more
            raise Refused(str(error)) from error
    elif command != "list":
        change = {"set": cachewarmer.set_warm, "pause": cachewarmer.pause, "resume": cachewarmer.resume}[command]
        change(*args, by="owner")            # a click in the window
    return cachewarmer.listing()


def ssh_program():
    return cachewarmer.ssh_program()[0]


class Refused(Exception):
    """The program answered and would not make the change: sending it again gets the same."""


def owner_word():
    """The owner's name as it may stand on another machine's shell line, whichever shell that is; else the word `owner`.
    A program there that is a version older knows the name only."""
    try:
        name = cachewarmer.owner()
    except Exception:                        # the state does not read
        return "owner"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]*", name):
        return "owner"
    return f'"{name}"' if " " in name else name


class Remote:
    def __init__(self, host, program):
        self.host, self.program = host, program

    def __call__(self, command, *args):
        # every value is checked here: it ends up on the other machine's shell line
        if command in ("list", "costs"):
            line = command
        elif command == "set":
            line = f"set {cachewarmer.session_id(args[0])} {'on' if args[1] else 'off'}"
        elif command == "pace":
            if args[1] not in PACES:
                raise ValueError("not a pace")
            line = f"goal pace {args[1]} --id {cachewarmer.session_id(args[0])}"
        elif command == "pause":
            line = f"pause --until {datetime.fromisoformat(args[0]).isoformat(timespec='seconds')}"
        else:
            line = "resume"
        if command not in ("list", "costs"):
            line += f" --by {owner_word()} --words owner"      # the owner there, whatever that machine calls them
        done = subprocess.run([ssh_program(), "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", self.host,
                               f"{self.program} {line} --json"], stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=40, creationflags=cachewarmer.NO_WINDOW)
        if done.returncode == 1 and command == "pace":      # the program's own no; ssh's failures are 255
            raise Refused(f"{self.host} refused the pace")
        if done.returncode != 0:
            raise RuntimeError(f"ssh {self.host} {command} failed (exit {done.returncode})")
        return json.loads(done.stdout)


# ---- what the window shows -------------------------------------------------------------------------------------

FAILURE = {**dict.fromkeys(("set", "pace"), "your change is sent again each minute"),        # its row shows it as chosen
           "pause": "it is not paused", "resume": "it may still be paused"}


def titled(name):
    """The name opening a sentence; the rest of it is left as it is written."""
    return name[:1].upper() + name[1:]


def by_whom(row, whats, now):
    """"by <owner>, 10 Dec", or "by you" where no name is set: who made the change that left a row off or parked, and
    when; "" when it does not say."""
    changed = row.get("changed")
    if not changed or changed.get("what") not in whats:
        return ""
    who = "you" if changed["by"] == cachewarmer.OWNER else changed["by"]
    if who.startswith("session "):           # an id says nothing in a row
        who = "itself" if who == f"session {row['sessionId']}" else "a session"
    when = datetime.fromisoformat(changed["at"]).astimezone(now.tzinfo)
    today = who == "itself" and when.date() == now.date()
    return f"by {who}, " + (clock(when) if today else f"{when.day} {when:%b}")


def state_of(row):
    """The row's state as its program says it, with a switch that is still on its way on top; an older program says
    none, and its reason does."""
    reason = row.get("reason")
    state = row.get("state") or {"busy": "working", "parked": "parked"}.get(reason, "idle")
    state = "needs_owner" if state == "needs_max" else state           # an older program's word for it
    if state == "needs_owner" and (row.get("goal") or {}).get("paused"):
        return state                        # parked or not, it is waiting for you
    if not row["warm"]:
        return "parked" if reason in ("parked", cachewarmer.FAR) or state == "parked" else "off"
    return "idle" if state in ("off", "parked") else state


def part(text, look="plain", icon=None, lead="", cut=False, less=()):
    """One part of the sentence under a name. `cut`: the one that is shortened when there is no room. `less`: what it
    gives up before that, as (its turn among the row's parts, the words it keeps; "" when it is left out)."""
    return {"text": text, "look": look, "icon": icon, "lead": lead, "cut": cut, "less": less}


def woken_text(row):
    """How often an Off or parked row was woken in the last 24 hours and what that cost; "" when it was not."""
    woken = row.get("woken_off") or {}
    count, usd = woken.get("count"), woken.get("usd") or 0
    if row["warm"] or not count:
        return ""
    return (f"woken {'once' if count == 1 else f'{count} times'} in 24 h, "
            + (f"${int(usd + .5)}" if usd >= 1 else "under $1"))


def waits_for(wait, now):
    named = [wait.get("until") and "until " + until_text(
                 datetime.fromisoformat(wait["until"]).astimezone(now.tzinfo), now),
             wait.get("file") and "for a file", wait.get("thread") and "for a T3 thread"]
    return "waits " + " or ".join(filter(None, named)) + (f' for "{wait["for"]}"' if wait.get("for") else "")


def proofs_text(goal, listed=False):
    """How many of a goal's proofs the lead has marked (its claim, not a check); `listed`: and which are open."""
    proofs = (goal or {}).get("proofs")
    if not proofs:
        return ""
    return (f"{proofs['marked']} of {proofs['total']} proofs marked"
            + (f", open {' '.join(map(str, proofs['open']))}" if listed and proofs["open"] else ""))


def sentence(row, state, size, now, answered=None):
    """What the row says under its name; nothing when there is nothing to say. `answered`:
    when its machine gave the row, from which its minutes count back (default: now)."""
    reason, goal, wait = row.get("reason"), row.get("goal"), row.get("wait")
    wakes = [part(woken_text(row), "warnsemi")] * bool(woken_text(row))
    quiet = lambda words, icon=None: [part(words, "muted", icon, cut=True), *wakes]
    if state == "parked":
        if row.get("parked_why") == "handed off":
            return quiet("parked, handed off", "moon")
        if reason == cachewarmer.FAR and (wait or {}).get("until"):     # cold till its wake, parked or stuck or asking
            return quiet("parked till " + until_text(datetime.fromisoformat(wait["until"]).astimezone(now.tzinfo), now),
                         "moon")
        who = by_whom(row, ("park", "register park"), now)
        return quiet(f"parked {who}".strip(), "moon")
    if state == "off":
        if row.get("off_by_rule"):          # whoever ran the `register`
            return quiet("off, registered without a reason")
        who = by_whom(row, ("set off", "register off"), now)
        return quiet(f"off, {who}" if who else cachewarmer.WORKER if reason == cachewarmer.WORKER else "off")
    # what stands beside the row's own words gives way to them: first the proofs, last that it has no tab
    said = [part("no tab", "warnsemi", "notab", less=[(4, "")])] if row.get("no_tab") else []
    reply, busy = (goal or {}).get("last_reply"), row.get("busy_min") or 0
    since = [part(f"since {when_text(reply['at'], now)}", "soft")] if reply else []
    if state == "working":
        if busy >= BUSY_LONG:
            start = since_text((answered or now) - timedelta(minutes=busy), now)
            said.append(part(f"in one turn since {start}", "warnsemi", "working", cut=True))
        else:
            said.append(part("working on its goal" if goal else "working", "run", "working", cut=True))
            said += [part(proofs_text(goal, True), "soft", less=[(1, proofs_text(goal)), (2, "")])] * bool(proofs_text(goal))
    elif state == "needs_owner" and (goal or {}).get("paused"):
        parked = "parked, goal open" if reason == "parked" else ""
        tail = ", ".join(filter(None, [parked, proofs_text(goal)]))
        less = [(1, parked)] * bool(proofs_text(goal)) + [(2, "")] * bool(parked)
        said += [part(goal["paused"]["text"], icon="need", lead="needs you:", cut=True),
                 *[part(tail, "soft", less=less)] * bool(tail)]
    elif state == "needs_owner" and reply:
        said += [part(reply["text"], icon="need", lead="needs you:", cut=True), *since]
    elif state == "stuck":
        words = f"waiting: {reply['text']}" if reply else ""
        said += [part(words, icon="stuck", lead="stuck", cut=True), *since]
    elif wait:
        said.append(part(waits_for(wait, now), icon="wait", cut=True))
        said += [part(proofs_text(goal), "soft", less=[(1, "")])] * bool(proofs_text(goal))
    elif reply and reply["kind"] == "waiting":
        said += [part(f"waiting: {reply['text']}", icon="reply", cut=True), *since]
    elif reason == "over limit":
        said.append(part("over limit: warming no longer pays", "muted", cut=True))
    elif reason == "ending":
        said.append(part("being ended after its handover", "muted", cut=True))
    if row.get("harness_goal"):
        said.append(part("active", "warnsemi", lead="harness goal:", less=[(3, "")]))
    said += wakes
    if state in ("needs_owner", "stuck"):     # the lead's words need the room, and the size's box says it
        return said
    handoff = row.get("handoff") or {}
    if size and row.get("handing_off"):     # on the owner's word: nothing asks it to compact
        said += [part(row["handing_off"], "warn")] * (reason != "ending")
    elif size == "top":
        said.append(part("compact now", "warnsemi"))
    elif size == "amber" and handoff.get("reminded_at"):
        said.append(part(f"reminded {when_text(handoff['reminded_at'], now)}", "warn"))
    elif size == "amber" and handoff.get("told_at"):
        said.append(part(f"told to compact {when_text(handoff['told_at'], now)}", "warn"))
    return said


def never_pinged(row):
    """Whether a row's session is on the 5-minute cache of a version that pings no such session, busy or not."""
    return bool(row.get("never_pinged")) or row.get("reason") == cachewarmer.SHORT_CACHE


def flag(row, state):
    """The pace button of a row with a goal; None without one, and for a program that cannot set a pace."""
    goal = row.get("goal")
    if not goal or "state" not in row:
        return None
    every = goal.get("every")
    if state in ("off", "parked"):          # no goal ping goes: the hollow flag, whatever else
        look = "off" if every is None else "held"
    else:
        look = ("stopped" if row.get("stuck") else "off" if every is None
                else "held" if row.get("wait") or goal.get("paused") or never_pinged(row) else "on")
    off = "No pings" if state in ("off", "parked") else "No goal pings"      # the row's own, or the goal's pace
    words = {"stopped": "stopped", "off": off}.get(look, f"{every} min")     # the menu's words, short
    return {"look": look, "words": words, "pace": "off" if every is None else str(every)}


def helper_name(session, folder):
    """A helper's own name: its session's without the start stamp and the folder's name in front; else the folder's."""
    name, front = cachewarmer.NAME_STAMP.sub("", session), len(folder) + 1
    if (name + "_")[:front].casefold() == (folder + "_").casefold():
        name = name[front:]
    return name or folder


def drawn(row, machine, now, sizes, paused, reachable, answered=None):
    """A row as the window draws it: the words, and which look each has."""
    state, reason, busy = state_of(row), row.get("reason"), row.get("busy_min") or 0
    context = row.get("context")
    size = ""
    if sizes and context and state not in ("off", "parked"):          # a quiet row: no box
        size = "top" if context >= sizes[1] else "amber" if context >= sizes[0] else ""
    if not reachable:
        next_text, kind = "Unreachable", "muted"
    elif state in ("off", "parked"):
        next_text, kind = "", "muted"
    elif paused:
        next_text, kind = "Paused", "paused"
    elif busy >= BUSY_LONG:
        next_text, kind = f"busy {idle_text(busy)}", "look"
    elif reason in ("busy", "over limit", "cold", "ending"):
        next_text, kind = {"over limit": "none"}.get(reason, reason), "muted"
    elif never_pinged(row):
        next_text, kind = "none", "muted"
    elif row["next_ping"]:
        next_text, kind = clock(datetime.fromisoformat(row["next_ping"]).astimezone(now.tzinfo)), "time"
    else:                                # just switched on or resumed: the answer on its way knows
        next_text, kind = "\u2026", "muted"
    tone = "quiet" if state in ("off", "parked") else {"needs_owner": "need", "stuck": "stuck"}.get(state, "")
    warm = row["warm"] or reason == cachewarmer.FAR          # a far wait is not the owner's off: the switch reads on
    return {"machine": machine, "sessionId": row["sessionId"], "session": row["name"],
            "name": row["project"] or row["name"], "again": "",
            "lead": (row.get("folder_lead") or {}).get("sessionId"),
            "model": model_text(row.get("model")), "model_wrong": row.get("model_ok") is False,
            "cache": "5 min" if row.get("cache") == "5m" else "", "context": size_text(context),
            "size": size, "idle": idle_text(row["idle_min"]), "next": next_text, "kind": kind, "warm": warm,
            # what the title counts: at work or pinged next, or just switched on or resumed and its answer on the way
            "kept": (row["warm"] and not never_pinged(row)
                     and reason not in ("over limit", "cold", "ending", cachewarmer.FAR)),
            "reachable": reachable, "tone": tone if reachable else "", "flag": flag(row, state),
            "say": sentence(row, state, size, now, answered) if reachable else []}


def tell_apart(rows):
    """Rows of one machine in their order, a helper under its lead by its own name. Those under the same name say when
    each started, else what each session is called."""
    leads = {row["sessionId"]: row["lead"] for row in rows}
    under = {}                                   # the helpers of each lead; None: the rows that stand on their own
    for row in rows:
        if row["lead"] not in leads or leads[row["lead"]] in leads:      # no such row here, or it is a helper itself
            row["lead"] = None
        else:
            row["name"] = helper_name(row["session"], row["name"])
        under.setdefault(row["lead"], []).append(row)
    for group in under.values():
        names = [row["name"] for row in group]
        for row in group:
            if names.count(row["name"]) > 1:
                row["again"] = started_at(row["session"]) or row["session"]
        group.sort(key=lambda row: (row["name"].casefold(), row["session"].casefold()))
    return [row for first in under.get(None, []) for row in (first, *under.get(first["sessionId"], []))]


def one_thread():
    return ThreadPoolExecutor(max_workers=1)


def kept_change(entry):
    """A change read back from pending.json as (call, when it is too late or None); None when it makes no sense."""
    try:
        call, expires = entry
        call = tuple(call)
        if call[0] == "set":
            _, session_id, on = call
            sound = cachewarmer.session_id(session_id) and isinstance(on, bool) and expires is None
        elif call[0] == "pace":
            _, session_id, value = call
            sound = cachewarmer.session_id(session_id) and value in PACES and cachewarmer.moment(expires)
        else:
            sound = cachewarmer.moment(expires) and (call == ("resume",) or call == ("pause", expires))
    except (ArithmeticError, LookupError, OSError, TypeError, ValueError, argparse.ArgumentTypeError):
        return None
    return (call, expires) if sound else None


def key_of(call):
    """What a change is about: a later change of the same thing replaces it. None for what only asks."""
    return None if call[0] in ("list", "costs") else (call[0], call[1]) if call[0] in ("set", "pace") else "pause"


class Model:
    """What each machine last answered, and the changes still on their way, shown on top of it. `backends` maps a
    machine's name to the way it is asked; the first is this machine. One worker per machine keeps a slow ssh
    away from this one and a machine's jobs in order. Everything here runs on the UI thread; only the backends run
    on the workers.

    A change stays in `unsent` from the click until it has arrived or its time has passed, and is sent again each
    minute; those for another machine are also in pending.json, so a restart of the tray forgets none.

    `costing`: the window shows the costs. Each machine's `costs` is then (the day it was asked, its answer; None: it
    failed), or None until something came since the view was opened; a costs call touches nothing else here but `asked`.
    `period`: which of PERIODS it shows; an answer has the days of all of them.

    `tools`: whether a machine's last answer had the tools for leads on; an older copy's does not say: on.

    `failed`: from when the calls to a machine fail, anew after longer than ROWS_KEPT without a call. `asked`: when the
    other machine was last asked; None for this one.

    `loading`: the window was opened on rows more than ROWS_KEPT old, and the machine has not answered or failed since.

    `closed`: by the machine's last answer Prime is not open there, so it has no rows."""

    def __init__(self, backends, now=cachewarmer.local_now, pool=one_thread):
        self.backends, self.now, self.here = backends, now, next(iter(backends))
        self.pools = {name: pool() for name in backends}
        self.data = {name: {"rows": [], "paused_until": None, "unchecked_min": None, "cache_long": None,
                            "sizes": None, "saved": None, "error": False, "loaded": False, "answered": None,
                            "asked": None, "failed": None, "pending": [], "warnings": {}, "unsent": {}, "costs": None,
                            "costs_asked": None, "tools": None, "loading": False, "closed": False}
                     for name in backends}
        self.alerts, self.costing, self.period = [], False, "Yesterday"
        self.saved = cachewarmer.load_pending()
        for name, data in self.data.items():
            entries = self.saved.get(self._host(name)) if name != self.here else None
            for change in map(kept_change, entries if isinstance(entries, list) else []):
                if change:
                    data["unsent"][key_of(change[0])] = change

    def _host(self, name):
        return getattr(self.backends[name], "host", name)

    def _save(self):
        keep = {self._host(name): [[list(call), expires] for call, expires in data["unsent"].values()]
                for name, data in self.data.items() if name != self.here and data["unsent"]}
        if keep != self.saved and not self._other_left_out():
            try:
                cachewarmer.save_pending(keep)
                self.saved = keep
            except OSError as error:
                cachewarmer.log(f"window: pending.json not written: {type(error).__name__}")

    def _other_left_out(self):
        """Whether a second machine may be set that is not shown, as when the state file did not read at the start: what
        waits for it stays in pending.json."""
        if len(self.data) > 1:
            return False
        try:
            return bool(cachewarmer.load_state()["settings"]["host"])
        except cachewarmer.UNREAD:
            return True

    def _asks(self, name):
        """The other machine is asked now. When it was not for longer than its rows are kept (the window was closed, the
        computer slept), its failing counts from now."""
        data, now = self.data[name], self.now()
        if name != self.here:
            if self._unasked(data, now):
                data["failed"] = now
            data["asked"] = now

    def _unasked(self, data, now):
        return bool(data["asked"]) and now - data["asked"] > ROWS_KEPT

    def _submit(self, name, call):
        self._asks(name)
        self.data[name]["pending"].append((call, self.pools[name].submit(self.backends[name], *call)))

    def refresh(self):
        for name, data in self.data.items():
            self._asks(name)                     # also when a list from before the computer slept is still on its way
            # a change on its way answers with a listing only when it is made: a refused one must not stop the lists
            if not any(call[0] == "list" for call, _ in data["pending"]):
                self._submit(name, ("list",))

    def opened(self):
        """The window came up: ask for the rows. Where they are old their next pings have passed: they are not shown."""
        self.refresh()
        for data in self.data.values():
            data["loading"] = bool(data["answered"]) and self.now() - data["answered"] > ROWS_KEPT

    def open_costs(self):
        """Show the costs from here on, yesterday's first, and ask for them; what an earlier opening's call brings counts."""
        self.drain()                             # what came before the click does not
        self.costing, self.period = True, "Yesterday"
        for data in self.data.values():
            data["costs"] = None
        self.ask_costs()

    def ask_costs(self):
        for name, data in self.data.items():
            if not any(call[0] == "costs" for call, _ in data["pending"]):
                data["costs_asked"] = self.now().date()      # one call at a time: that of the one on its way
                self._submit(name, ("costs",))

    def _write(self, name, call, expires=None):
        key = key_of(call)
        self.data[name]["warnings"].pop(key, None)
        self.data[name]["unsent"].pop(key, None)
        self.data[name]["unsent"][key] = (call, expires)
        self._save()                             # before it is sent: the tray may quit while it is on its way
        self._submit(name, call)

    def set_warm(self, name, session_id, on):
        self._write(name, ("set", session_id, on))

    def set_pace(self, name, session_id, value):
        until = (self.now() + PACE_KEPT).isoformat(timespec="seconds")    # a later choice may be made elsewhere
        self._write(name, ("pace", session_id, value), until)

    def pause_all(self, hhmm):
        until = cachewarmer.next_time(hhmm, self.now()).isoformat(timespec="seconds")    # one instant for both
        for name in self.data:
            self._write(name, ("pause", until), until)

    def _lifted(self, name):
        """When a resume of this machine stops mattering: the end of the pause it lifts, as far as is known here;
        a day when none is."""
        waiting = self.data[name]["unsent"].get("pause", (None, None))[1]
        end = self.paused(name) or (waiting and cachewarmer.moment(waiting))
        return end if end and end > self.now() else self.now() + timedelta(days=1)

    def resume_all(self):
        for name in self.data:
            self._write(name, ("resume",), self._lifted(name).isoformat(timespec="seconds"))

    def retry(self):
        """Send again every change that has not arrived; give up one whose time has passed."""
        for name, data in self.data.items():
            for key, (call, expires) in list(data["unsent"].items()):
                if expires and cachewarmer.moment(expires) <= self.now():
                    if call[0] == "pace":
                        cachewarmer.log(f"window: {name} pace {call[2]} for {call[1]} not sent for a day: dropped")
                    del data["unsent"][key]
                    data["warnings"].pop(key, None)
                elif not self._coming(name, key):
                    self._submit(name, call)
        self._save()

    def _coming(self, name, key):
        return any(key_of(call) == key for call, _ in self.data[name]["pending"])

    def reread(self):
        """This machine's pause from its file: it may have been set by hand, and reading it costs nothing."""
        if cachewarmer.state_unread():               # nonsense is found here, not at every tick
            return
        with contextlib.suppress(*cachewarmer.UNREAD):    # torn since: the next minute says so
            self.data[self.here]["paused_until"] = cachewarmer.load_state()["paused_until"]

    def drain(self):
        """Take in what the workers brought back. True when there was something."""
        changed = False
        for name, data in self.data.items():
            while data["pending"] and data["pending"][0][1].done():
                call, future = data["pending"].pop(0)
                changed, error = True, future.exception()
                # this machine fails every call while its state file does not read: that is said once, not by each
                if not (name == self.here and cachewarmer.state_unread()) and error:
                    cachewarmer.log(f"window: {name} {call[0]} failed: {type(error).__name__}: {str(error)[:200]}")
                if call[0] == "costs":                         # an older copy fails it and still lists: no more than this
                    if self.costing:
                        data["costs"] = (data["costs_asked"], None if error else future.result())
                    continue
                if call[0] != "list":
                    self._outcome(name, call, error)
                if not isinstance(error, Refused):             # it answered: it is there
                    if error and not data["error"]:            # the first since its last answer
                        data["failed"] = self.now()
                    data["error"], data["loading"] = bool(error), False
                if not error:
                    result = future.result()
                    data.update(rows=result["sessions"], paused_until=result["paused_until"],
                                unchecked_min=result.get("unchecked_min"), cache_long=result.get("cache_long"),
                                sizes=result.get("context_sizes"), saved=result.get("saved"), loaded=True,
                                tools=result.get("lead_tools") is not False, answered=self.now(),
                                closed=result.get("prime_open") is False)
                    if not data["closed"]:                     # its goals are not gone, only not listed
                        self._drop_paces(name)
        return changed

    def _drop_paces(self, name):
        """A pace still to send for a goal that is gone would be refused every minute for ever."""
        data = self.data[name]
        goals = {row["sessionId"] for row in data["rows"] if row.get("goal")}
        gone = [key for key in data["unsent"] if key[0] == "pace" and key[1] not in goals and not self._coming(name, key)]
        for key in gone:
            cachewarmer.log(f"window: {name} pace for {key[1]} dropped: it has no goal")
            del data["unsent"][key]
            data["warnings"].pop(key, None)
        if gone:
            self._save()

    def _outcome(self, name, call, error):
        data, key = self.data[name], key_of(call)
        if isinstance(error, Refused) and not self._coming(name, key):
            data["unsent"].pop(key, None)
            self._save()
            self._warn(data, key, f"{titled(name)}: the pace was refused.")
        elif not error:
            if not self._coming(name, key):                  # else a later change of the same thing decides
                data["unsent"].pop(key, None)
                self._save()
            data["warnings"] = {kept: text for kept, text in data["warnings"].items() if kept in data["unsent"]}
        elif key in data["unsent"] and not self._coming(name, key):     # else a later change, or its time, decides
            who = f"{titled(name)} {'did not answer' if name == self.here else 'not reached'}"
            self._warn(data, key, f"{who}: {FAILURE[call[0]]}.")

    def _warn(self, data, key, text):
        """A sentence that already stands, for this change or another, is not told again."""
        if text not in data["warnings"].values():
            self.alerts.append(text)
        data["warnings"][key] = text

    def shown(self, name):
        """(rows, pause end text) as they will be once what is on its way has landed. A switch or a pace that failed is
        still to come: it is sent again. A pause that failed is not shown: until it lands the machine pings."""
        data = self.data[name]
        until, warm, paces = data["paused_until"], {}, {}
        waiting = [call for call, _ in data["unsent"].values() if call[0] in ("set", "pace")]
        for call in waiting + [call for call, _ in data["pending"]]:
            if call[0] == "pause":
                until = call[1]
            elif call[0] == "resume":
                until = None
            elif call[0] == "set":
                warm[call[1]] = call[2]
            elif call[0] == "pace":
                paces[call[1]] = None if call[2] == "off" else int(call[2])
        rows = []
        for row in data["rows"]:
            row = {**row, "warm": warm.get(row["sessionId"], row["warm"])}
            if row["sessionId"] in paces and row.get("goal"):
                row["goal"] = {**row["goal"], "every": paces[row["sessionId"]]}
            rows.append(row)
        return rows, until

    def paused(self, name):
        """The end of this machine's pause while it lasts, else None."""
        return cachewarmer.paused_until({"paused_until": self.shown(name)[1]}, self.now())

    def goal_column(self):
        """Whether a machine that has answered has the tools for leads on; before any has, this machine's setting says it,
        so that the head does not jump at the first answer."""
        told = [data["tools"] for data in self.data.values() if data["loaded"]]
        if told:
            return any(told)
        try:
            return cachewarmer.lead_tools(cachewarmer.load_state())
        except cachewarmer.UNREAD:
            return True

    def foot(self):
        """What warming saved yesterday on the machines that say it; "" for nothing to say."""
        if not all(data["loaded"] or data["error"] for data in self.data.values()):
            return ""
        yesterday = (self.now().date() - timedelta(days=1)).isoformat()
        told = [data["saved"] for data in self.data.values()       # one not reached keeps its last answer: not used
                if not data["error"] and data["saved"] and data["saved"]["date"] == yesterday]
        if not told:
            return ""
        only = f", {told[0]['machine']} only" if len(told) < len(self.data) else ""
        usd = round(sum(saved["usd"] for saved in told), 2)
        return f"Yesterday: warming saved {cachewarmer.dollars(usd)}{only}"

    def view(self):
        now = self.now()
        rows, notes, warnings, late = [], [], [], {}
        pauses = {name: self.paused(name) for name in self.data}
        for name, data in self.data.items():
            there = not data["error"] or bool(data["answered"]) and (
                now - data["failed"] <= ROWS_KEPT or self._unasked(data, now))
            mine = tell_apart([drawn(row, name, now, data["sizes"], bool(pauses[name]), there, data["answered"])
                               for row in self.shown(name)[0]])
            rows += [{**row, "next": ""} for row in mine] if data["loading"] else mine
            if data["error"] and data["rows"] and len(self.data) > 1:        # its strip says it
                late[name] = (f", not {'listed' if name == self.here else 'reached'} since "
                              f"{since_text(data['answered'], now)}")
            elif data["error"]:
                notes.append(f"{titled(name)} {'sessions could not be listed' if name == self.here else 'not reached'}.")
            elif not data["loaded"]:
                notes.append(f"Loading {name} sessions…")
            elif data["closed"]:
                notes.append(f"{titled(name)}: {cachewarmer.NOT_OPEN}." if len(self.data) > 1 else f"{cachewarmer.NOT_OPEN}.")
            warnings += dict.fromkeys(data["warnings"].values())
            if not data["error"] and (data["unchecked_min"] or 0) > cachewarmer.UNCHECKED_AFTER:
                warnings.append(f"{titled(name)}: no check for {data['unchecked_min']} min")
        short = [name for name, d in self.data.items() if not d["error"] and d["cache_long"] is False]
        if short:                                # an older copy's listing does not say: no warning
            warnings.append(f"1-hour cache is off ({' and '.join(short)}): run cachewarmer.py doctor.")
        until = max(filter(None, pauses.values()), default=None)
        if until:
            for name, data in self.data.items():
                if data["error"] and not data["warnings"] and not pauses[name]:
                    warnings.append(f"{titled(name)} not reached: it may still be pinging.")
            awake = [n for n, d in self.data.items() if d["loaded"] and not d["error"] and not pauses[n]]
            if awake and not any(data["warnings"] for data in self.data.values()):
                warnings.append(f"Only the {' and '.join(n for n in pauses if pauses[n])} is paused.")
        known = [row for row in rows if row["reachable"]]
        if any(data["loading"] for data in self.data.values()):
            title = "Loading…"
        elif until:
            title = f"Paused until {until_text(until.astimezone(now.tzinfo), now)}"
        elif any(data["loaded"] for data in self.data.values()):
            title = f"{sum(row['kept'] for row in known)} of {len(known)} warm"
        else:
            title = "Not listed" if all(data["error"] for data in self.data.values()) else "Loading…"
        if not rows and not notes:
            notes.append("No Prime sessions running.")
        return {"title": title, "paused": bool(until), "rows": rows, "late": late, "notes": notes, "warnings": warnings,
                "foot": self.foot(), "goal_column": self.goal_column()}

    def costs(self):
        """What the costs view shows of its period. Every amount is in whole cents here, so the totals are the sums of what
        is shown. A machine's days count from the one after its last without a number, and those of all machines from the
        latest such day: `since`, where that is not the first of the period."""
        today, view = self.now().date(), self.view()
        dates = [(today - timedelta(days=ago)).isoformat() for ago in PERIODS[self.period]]
        machines, told, answered, waiting = [], [], False, False
        for name, data in self.data.items():
            day, answer = data["costs"] or (None, None)
            if day != today:                     # asked before midnight: it has that day only as far as it was then
                waiting = True
                continue
            counted, late = {}, f", {'could not be read' if name == self.here else 'not reached'}"
            if answer:
                answered, late = True, ", not measured yet"
                known = {one["date"]: one["rows"] for one in answer["days"]      # not one over here that still runs there
                         if one["date"] == today.isoformat() or answer["at"][:10] > one["date"]}
                for date in dates:
                    rows = known.get(date)
                    counted = {} if rows is None else {**counted, date: rows}
            if counted:
                told.append(answer["machine"])
                late = ""
            machines.append({"name": name, "late": late, "days": counted})
        first = max((min(machine["days"]) for machine in machines if machine["days"]), default=dates[0])
        for machine in machines:
            machine["rows"] = summed(row for date, rows in machine.pop("days").items() if date >= first for row in rows)
        title, note, total = "Warming saved", "", None
        if waiting:
            title = "Loading…"
        elif not told:
            machines, note = [], "Not measured yet." if answered else "Not reached."
        else:
            rows = [row for machine in machines for row in machine["rows"]]
            saved = round(sum(row["saved"] for row in rows), 2)
            line = {key: sum(line[key] for row in rows for line in row["lines"]) for key in ("read", "written", "spent")}
            when = datetime.fromisoformat(first)
            since = f" since {when.day} {when:%b}" if first > dates[0] else ""
            only = f", {told[0]} only" if len(told) < len(self.data) else ""
            title = f"{title} {money(saved)}{since}"
            total = {"name": f"Total{since}{only}", "saved": saved, "lines": [{**line, "model": "", "spent": round(line["spent"], 2)}]}
        return {"title": title, "paused": False, "warnings": view["warnings"], "machines": machines, "note": note,
                "total": total, "period": self.period}

    def close(self):
        for pool in self.pools.values():
            pool.shutdown(wait=False, cancel_futures=True)


def backends():
    """This machine, and the second one when a host is set. A state file that does not read is no reason not to start:
    then this machine alone, whose list says what is wrong."""
    try:
        settings = cachewarmer.load_state()["settings"]
    except cachewarmer.UNREAD:
        settings = cachewarmer.default_state()["settings"]
    here = settings["name"] or platform.node() or "this computer"
    found = {here: local}
    if settings["host"]:
        there = settings["host_name"] or settings["host"]
        if there == here:
            there = f"{there} ({settings['host']})"
        found[there] = Remote(settings["host"], settings["remote"])
    return found


# ---- drawing ---------------------------------------------------------------------------------------------------

BG, CARD, LINE, ROWLINE = "#F5F6F8", "#FFFFFF", "#E4E6EB", "#EEF0F3"
TEXT, MUTED, ACCENT, ACCENT_HOVER = "#1B1D22", "#5F6573", "#2E6B60", "#24544B"
WARN, WARNBG = "#8A5000", "#FCEFD8"
NEED, NEEDSOFT, STUCKBG, EDGE = "#8F2711", "#F9DED7", "#F9D47C", "#C9CDD5"
# a row by its tone: (its ground, the name and the size, what is said more quietly: model, cache, idle, since)
TONES = {"": (CARD, TEXT, MUTED), "quiet": (CARD, MUTED, MUTED), "need": (NEED, CARD, NEEDSOFT),
         "stuck": (STUCKBG, TEXT, TEXT)}
ON_DARK = "#8FCFC2"                              # the icon on a dark taskbar; ACCENT on a light one
ASSETS = Path(__file__).resolve().parent / "assets"
WIDTH = 600                                      # all sizes are at 96 dpi and scaled
GOAL_X, NAME_X, HELPER_X = 12, 84, 104           # the column Goal; where a row's name and its sentence start; a helper's
MODEL_X = 244                                    # the column right of the name
CONTEXT_END, BOX_END = 384, 392                  # where the context's size ends, and the box around it
IDLE_END, NEXT_END = 452, 530                    # where the time idle and the next ping end
PLACES = {"names": 0, "model": 0, "context": 0, "idle": 0}      # how far right of the design's each column stands
COSTS_AT = {"name": 16, "model": 204, "read": 344, "written": 430, "spent": 510, "saved": 584}      # the columns of the costs
COSTS_HEAD = {"name": "Session", "model": "Model", "read": "Cache read", "written": "Cache written", "spent": "Spent",
              "saved": "Saved"}                  # view: where the first two start and the others end
BUTTON_SPACE = 12                                # left and right of a button's widest words
FLAG_WIDTH, FLAG_SPACE = 64, 6                   # the goal's button, and what is left and right of its `15 min`
COSTS_SAID = ("Cache read: tokens the model had seen before, cheap. Cache written: new ones, dear.",
              "The rest of Spent is what it answered and what was not cached.",
              "Saved: the cold start you or an agent did not pay on coming back, less the pings.")
MOON, CHEVRON = chr(0x263E), chr(0x02C5)


def _smooth(width, height, background, paint):
    """Draw at four times the size and shrink: Tk itself draws no smooth edges."""
    from PIL import Image, ImageDraw
    image = Image.new("RGBA", (width * 4, height * 4), background)
    paint(ImageDraw.Draw(image), 4)
    return image.resize((width, height), Image.LANCZOS)


def coffee(size, colour=ACCENT):
    """CacheWarmer's icon in one colour: Phosphor's coffee, drawn for each size by tools/build_assets.py."""
    from PIL import Image
    path = ASSETS / f"coffee-{size}.png"
    with Image.open(path if path.exists() else ASSETS / "coffee-256.png") as drawn:
        alpha = drawn.convert("RGBA").getchannel("A")
    if alpha.width != size:
        alpha = alpha.resize((size, size), Image.LANCZOS)
    image = Image.new("RGBA", alpha.size, colour)
    image.putalpha(alpha)
    return image


def icon_paint(name, colour, ground, size):
    """The design's icons, drawn on its 12 by 12 grid; `ground` fills what is cut out of one."""
    def paint(draw, k):
        unit = size * k / 12

        def at(*points):
            return [(x * unit, y * unit) for x, y in points]

        def box(x0, y0, x1, y1):
            return (x0 * unit, y0 * unit, x1 * unit, y1 * unit)

        def line(*points):
            draw.line(at(*points), colour, round(1.4 * unit), "curve")

        if name == "flag":
            draw.polygon(at((2, 11.5), (2, 1), (11.5, 1), (9.6, 4.4), (11.5, 7.8), (3.4, 7.8), (3.4, 11.5)), colour)
        elif name == "flag-off":
            line((2.7, 11.5), (2.7, 1.7), (10.7, 1.7), (9, 4.4), (10.7, 7.3), (2.7, 7.3))
        elif name == "stuck":
            draw.polygon(at((3.5, 0), (8.5, 0), (12, 3.5), (12, 8.5), (8.5, 12), (3.5, 12), (0, 8.5), (0, 3.5)),
                         colour)
            for left in (3.5, 6.7):
                draw.rectangle(box(left, 3.2, left + 1.8, 8.8), ground)
        elif name == "need":
            draw.rounded_rectangle(box(.5, .5, 11.5, 9.5), 2 * unit, colour)
            draw.polygon(at((2.5, 9), (2.5, 12), (6, 9)), colour)
            for top, bottom in ((2, 5.8), (6.6, 8.4)):
                draw.rectangle(box(5, top, 7, bottom), ground)
        elif name == "reply":
            line((1, 1.5), (11, 1.5), (11, 8.5), (6, 8.5), (3, 11), (3, 8.5), (1, 8.5), (1, 1.5), (11, 1.5))
        elif name == "wait":
            draw.ellipse(box(.3, .3, 11.7, 11.7), None, colour, round(1.4 * unit))
            line((6, 3), (6, 6.3), (8.2, 7.6))
        elif name == "working":
            draw.polygon(at((2, 1), (11, 6), (2, 11)), colour)
        elif name == "moon":
            draw.ellipse(box(.6, .6, 11.6, 11.6), colour)
            draw.ellipse(box(5.9, -.5, 15.5, 9.1), ground)
        elif name == "notab":
            draw.rectangle(box(1, 2, 11, 9), None, colour, round(1.4 * unit))
            line((4, 11.5), (8, 11.5))
            line((1, 11), (11, 1))
        elif name in ("right", "left"):
            tip, back = (11, 7) if name == "right" else (1, 5)
            line((12 - tip, 6), (tip, 6))
            line((back, 2), (tip, 6), (back, 10))
    return paint


def cut(words, font, room):
    """`words`, ending in an ellipsis where they do not fit into `room` pixels."""
    if font.measure(words) <= room:
        return words
    while words and font.measure(words + "\u2026") > room:
        words = words[:-1]
    return words.rstrip() + "\u2026"


def tray_size():
    """The size to give the tray icon. pystray hands Windows an .ico with Pillow's sizes up to this one, and Windows
    loads its large icon from it (twice the taskbar's). shortcut: at 125 and 175% (40, 56) Pillow's .ico has no such
    size and Windows resizes one made from 64; give pystray our own .ico if the icon looks soft there."""
    try:
        size = ctypes.windll.user32.GetSystemMetrics(11)         # SM_CXICON
    except AttributeError:                                       # not Windows
        return 64
    return size if size in (32, 48, 64) else 64


class Window:
    def __init__(self, root, model):
        from PIL import ImageTk
        self.photo = ImageTk.PhotoImage
        self.root, self.model = root, model
        # a Mac's Tk counts in points, 72 to the inch, and the screen's scale comes on top by itself
        self.scale = 1 if sys.platform == "darwin" else root.winfo_fpixels("1i") / 96
        families = set(tkfont.families(root))
        self.family = next((f for f in ("Segoe UI Variable Text", "Segoe UI") if f in families), "TkDefaultFont")
        self.designed = self.family != "TkDefaultFont"       # Windows' font: the columns' places are made for it
        self.semi = next((f for f in ("Segoe UI Variable Text Semibold", "Segoe UI Semibold") if f in families), None)
        self.pause_at, self.shown, self.images, self.switches, self.flags = MENU_PAUSE, None, {}, {}, {}
        self.turns = {}                      # the button that turns the window to the costs, or back; that of their period
        self.paced = None                    # the row whose pace menu is open
        self.up = False                      # whether the present opening is known to the model
        root.title("CacheWarmer")
        root.configure(bg=BG)
        root.resizable(False, False)
        self.icons = [self.photo(coffee(self.px(size))) for size in (32, 16)]     # taskbar, title bar
        root.iconphoto(True, *self.icons)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda event: self.turn() if self.model.costing else self.close())
        self.top = tk.Frame(root, bg=BG)
        self.top.pack(fill="x")
        holder = tk.Frame(root, bg=CARD)
        holder.pack(fill="both", expand=True)
        self.holder, self.foot = holder, tk.Frame(root, bg=BG)
        self.foot.pack(side="bottom", fill="x", before=holder)
        self.canvas = tk.Canvas(holder, bg=CARD, highlightthickness=0, bd=0, width=self.px(WIDTH), height=1,
                                yscrollincrement=self.px(41))
        self.bar = ttk.Scrollbar(holder, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.list = None
        self.time_menu = tk.Menu(root, tearoff=0, font=self.font(13))
        for hhmm in PAUSE_CHOICES:
            self.time_menu.add_command(label=clock(datetime.strptime(hhmm, "%H:%M")),
                                       command=lambda h=hhmm: self.set_time(h))
        self.pace = tk.StringVar(root)
        self.pace_menu = tk.Menu(root, tearoff=0, font=self.font(13))
        self.pace_menu.add_command(label=PACE_HEAD, state="disabled")
        for label, value in PACE_CHOICES:
            if value:
                self.pace_menu.add_radiobutton(label=label, value=value, variable=self.pace, command=self.picked)
            else:
                self.pace_menu.add_separator()
        self.period = tk.StringVar(root)
        self.period_menu = tk.Menu(root, tearoff=0, font=self.font(13))
        for label in PERIODS:
            self.period_menu.add_radiobutton(label=label, value=label, variable=self.period, command=self.set_period)
        root.bind_all("<MouseWheel>", self.wheel)
        if sys.platform.startswith("linux"):                 # X11 sends the wheel as two buttons
            root.bind_all("<Button-4>", lambda event: self.scroll(-1))
            root.bind_all("<Button-5>", lambda event: self.scroll(1))
        root.bind("<Map>", self.restored)
        root.bind("<Unmap>", self.gone)

    def px(self, value):
        return round(value * self.scale)

    def font(self, size, semi=False, bold=False):
        if bold:
            return (self.family, -self.px(size), "bold")
        if semi:
            return (self.semi, -self.px(size)) if self.semi else (self.family, -self.px(size), "bold")
        return (self.family, -self.px(size))

    # ── pictures ──

    def cached(self, key, make):
        if key not in self.images:
            self.images[key] = self.photo(make())
        return self.images[key]

    def box(self, width, height, fill, background, corners):
        w, h = self.px(width), self.px(height)
        return self.cached(("box", w, h, fill, background, corners), lambda: _smooth(
            w, h, background, lambda d, k: d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), self.px(4) * k, fill,
                                                               corners=corners)))

    def switch_image(self, on, held, background):
        def make():
            from PIL import Image
            w, h = self.px(40), self.px(20)

            def paint(draw, k):
                s = self.scale * k
                need = background == NEED                # on the red row: a white track and a red knob
                track = (CARD if need else ACCENT) if on else CARD
                draw.rounded_rectangle((0, 0, w * k - 1, h * k - 1), h * k / 2, track, track if on else "#6B7180",
                                       round(s))
                left = (24 if on else 4) * s
                draw.ellipse((left, 4 * s, left + 12 * s, 16 * s), (NEED if need else CARD) if on else "#5C6270")
            image = _smooth(w, h, background, paint)
            return Image.blend(Image.new("RGBA", image.size, background), image, 0.45) if held else image
        return self.cached(("switch", on, held, background), make)

    # ── widgets ──

    def clickable(self, parent, command, background, **options):
        """A label that is a button: focus ring, Tab, Space and Enter, which a Tk button with a picture lacks."""
        label = tk.Label(parent, bg=background, bd=0, padx=0, pady=0, takefocus=1, cursor="hand2",
                         highlightthickness=self.px(1), highlightbackground=background, highlightcolor=TEXT, **options)
        for event in ("<Button-1>", "<Return>", "<space>"):
            label.bind(event, lambda e: command())
        return label

    def button(self, parent, text, command, width, background, corners=(True,) * 4, among=()):
        """`among`: the words it may also have: it is wide enough for each, so that it does not move with them."""
        font = self.exact(13, True)
        width = max(width, *(self.units(font.measure(words)) + 2 * BUTTON_SPACE for words in (text, *among)))
        picture = lambda fill: self.box(width, 34, fill, background, corners)
        label = self.clickable(parent, command, background, text=text, fg="#FFFFFF", font=self.font(13, True),
                               compound="center", image=picture(ACCENT))
        label.bind("<Enter>", lambda e: label.configure(image=picture(ACCENT_HOVER)))
        label.bind("<Leave>", lambda e: label.configure(image=picture(ACCENT)))
        return label

    def text(self, parent, text, x, y, width, height, size=13, colour=TEXT, semi=False, anchor="w"):
        label = tk.Label(parent, text=text, bg=parent["bg"], fg=colour, font=self.font(size, semi), anchor=anchor,
                         bd=0, padx=0, pady=0)
        label.place(x=self.px(x), y=self.px(y), width=self.px(width), height=self.px(height))
        return label

    def strip(self, parent, height, background):
        frame = tk.Frame(parent, bg=background, width=self.px(WIDTH), height=self.px(height))
        frame.pack(fill="x")
        frame.pack_propagate(False)
        return frame

    def choose_time(self, anchor):
        self.time_menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())

    def set_time(self, hhmm):
        self.pause_at, self.shown = hhmm, None
        self.render()

    def choose_period(self, anchor):
        self.period.set(self.model.period)
        self.period_menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())

    def set_period(self):
        self.model.period = self.period.get()
        self.canvas.yview_moveto(0)
        self.render()

    def act(self, action, *args):
        action(*args)
        self.render()

    def turn(self):
        """From the list to the costs, or back; each starts at its top."""
        if self.model.costing:
            self.model.costing = False
        else:
            self.model.open_costs()
        self.canvas.yview_moveto(0)
        self.render()

    def close(self):
        self.model.costing = False           # it opens on the list again
        self.root.withdraw()

    def choose_pace(self, anchor, key, current):
        self.paced = key
        self.pace.set(current)
        self.pace_menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())

    def picked(self):
        self.act(self.model.set_pace, *self.paced, self.pace.get())

    def put(self, parent, x, y, width, height, **options):
        """A label at a place given in pixels."""
        label = tk.Label(parent, bg=parent["bg"], bd=0, padx=0, pady=0, anchor="w", **options)
        label.place(x=x, y=y, width=width, height=height)
        return label

    def measure(self, font):
        """With Windows' font it makes whole points of the pixels, and 14 at 100% comes out as 13: its places allow for it."""
        return tkfont.Font(root=self.root, font=font) if self.designed else self.drawn_as(font)

    def exact(self, size, semi=False):
        return self.drawn_as(self.font(size, semi))

    def drawn_as(self, font):
        """The font as a label draws it."""
        family, high, *bold = font
        return tkfont.Font(root=self.root, family=family, size=high, weight="bold" if bold else "normal")

    def units(self, pixels):
        """Pixels as a size at 96 dpi, never less."""
        return math.ceil(pixels / self.scale)

    def places(self, rows, goal=True):
        """How far each column moves, as PLACES: not at all with Windows' font. With another the words of the goal's button
        push the names right and those of the next ping the time idle left; the context and the model then move right,
        into what the rows leave free, as far as the names need it."""
        if self.designed:
            return PLACES
        wide = lambda words, size, semi=False: self.units(self.exact(size, semi).measure(words)) if words else 0
        flags = [wide(line, 12, True) for row in rows if row["flag"] for line in self.flag_lines(row["flag"]["words"])]
        names = max(0, 16 + max(flags, default=0) + 2 * FLAG_SPACE - FLAG_WIDTH) if goal else 0
        idle = -max(0, max((wide(row["next"], 13, row["kind"] == "look") for row in rows), default=0) + 5 - (NEXT_END - IDLE_END))
        # the head's words are a row too
        context = min([IDLE_END + idle - wide("Idle", 12) - 6 - CONTEXT_END, *(
            IDLE_END + idle - wide(row["idle"], 13) - 6 - (BOX_END if row["size"] else CONTEXT_END) for row in rows)])
        model = min([CONTEXT_END - wide("Context", 12) - 6 - wide("Model", 12) - MODEL_X, *(
            (BOX_END - 16 if row["size"] else CONTEXT_END) - wide(row["context"], 13, True) - 6
            - min(self.model_room(row), wide(row["model"], 12, row["model_wrong"])) - MODEL_X for row in rows)])
        need = max((self.left(row, NAME_X + names if goal else GOAL_X, names) + self.whole(row["name"])
                    + sum(8 + self.wide(words, self.font(size)) for words, size in ((row["again"], 13), (row["cache"], 12)) if words)
                    + 8 - MODEL_X for row in rows), default=0)
        context = max(0, min(context, need - model))
        return {"names": names, "model": max(0, min(model + context, need)), "context": context, "idle": idle}

    def model_room(self, row):
        """The model's column is 80 wide. With another font one that is cut anyway leaves some of it to the names."""
        fits = self.units(self.exact(12, row["model_wrong"]).measure(row["model"])) <= 80
        return 80 if self.designed or fits else 62

    def left(self, row, left, right):
        """Where a row's name starts; `left`: that of a row under no lead, `right`: how far the names moved."""
        return HELPER_X + right if row["lead"] else left

    def wide(self, words, font):
        return math.ceil(self.measure(font).measure(words) / self.scale) + 2 if words else 0

    def whole(self, name):
        """The width of a folder's name. At 14 px Tk measures Windows' font some 8% wider than it draws it: so it is
        measured ten times as large."""
        return math.ceil(self.measure(self.font(140, True)).measure(name) / 10 / self.scale) + 2

    def flag_lines(self, words):
        """The words of the goal's button by line: with another font than Windows' the long ones stand in two."""
        return words.rsplit(" ", 1) if words.startswith("No ") and not self.designed else [words]

    # ── drawing the whole window ──

    def render(self):
        costing = self.model.costing
        view = self.model.costs() if costing else self.model.view()
        if view == self.shown:
            return
        focus = self.root.focus_get()
        focused = next(((kind, key) for kind in ("switches", "flags", "turns")
                        for key, widget in getattr(self, kind).items() if widget == focus), None)
        self.shown, self.switches, self.flags, self.turns = view, {}, {}, {}
        for child in self.top.winfo_children():
            child.destroy()
        background = WARNBG if view["paused"] else BG
        band = self.strip(self.top, 64, background)
        title = f"{MOON}  {view['title']}" if view["paused"] else view["title"]
        tk.Label(band, text=title, bg=background, fg=WARN if view["paused"] else TEXT,
                 font=self.font(18, True), bd=0).pack(side="left", padx=(self.px(16), 0))
        if costing:
            period = self.button(band, f"{view['period']}  {CHEVRON}", lambda: self.choose_period(period), 113, background,
                                 among=[f"{label}  {CHEVRON}" for label in PERIODS])
            period.pack(side="right", padx=(0, self.px(15)))
            self.turns["period"] = period
        elif view["paused"]:
            self.button(band, "Resume all", lambda: self.act(self.model.resume_all), 91, background).pack(
                side="right", padx=(0, self.px(15)))
        else:
            time = self.button(band, f"{clock(datetime.strptime(self.pause_at, '%H:%M'))}  {CHEVRON}",
                               lambda: self.choose_time(time), 93, background, (False, True, True, False),
                               [f"{clock(datetime.strptime(hhmm, '%H:%M'))}  {CHEVRON}" for hhmm in PAUSE_CHOICES])
            time.pack(side="right", padx=(0, self.px(15)))
            self.button(band, "Pause all until", lambda: self.act(self.model.pause_all, self.pause_at), 109,
                        background, (True, False, False, True)).pack(side="right")
        for warning in view["warnings"]:
            line = self.strip(self.top, 28, WARNBG)
            self.text(line, warning, 16, 2, WIDTH - 32, 22, 12, WARN, True)
        tk.Frame(self.top, bg=LINE, height=1).pack(fill="x")
        rows = self.costs(view) if costing else self.sessions(view)
        old, self.list = self.list, rows
        position = self.canvas.yview()[0]
        self.canvas.delete("all")
        self.canvas.create_window(0, 0, window=rows, anchor="nw", width=self.px(WIDTH))
        if old:
            old.destroy()
        self.fit(position)
        if focused and focused[1] in getattr(self, focused[0]):
            getattr(self, focused[0])[focused[1]].focus_set()

    def sessions(self, view):
        """The list, with its head above it and its foot under it."""
        head = self.strip(self.top, 26, CARD)
        goal = [("Goal", GOAL_X, 60, "w")] if view["goal_column"] else []
        places = self.places(view["rows"], bool(goal))
        left = NAME_X + places["names"] if goal else GOAL_X        # without that column the names stand in its place
        context, idle = self.boxed("Context", 12, False, 54), self.boxed("Idle", 12, False, 56)
        for words, x, width, anchor in (*goal, ("Session", left, 120, "w"), ("Model", MODEL_X + places["model"], 80, "w"),
                                        ("Context", CONTEXT_END + places["context"] - context, context, "e"),
                                        ("Idle", IDLE_END + places["idle"] - idle, idle, "e"),
                                        ("Next ping", NEXT_END - 70, 70, "e"), ("Warm", 540, 50, "w")):
            self.text(head, words, x, 3, width, 20, 12, MUTED, anchor=anchor)
        strips = len(self.model.data) > 1                # which machine, once above its rows
        if not (strips and view["rows"]):                # a strip draws the line under the head itself
            tk.Frame(self.top, bg=LINE, height=1).pack(fill="x")

        rows, machine = tk.Frame(self.canvas, bg=CARD), None
        for row in view["rows"]:
            under = 0                                    # the line above a row is one of its 40 or 52
            if row["machine"] != machine and strips:
                self.machine(rows, row["machine"], view["late"].get(row["machine"], ""))
            elif machine:
                tk.Frame(rows, bg=ROWLINE, height=1).pack(fill="x")
                under = 1
            machine = row["machine"]
            self.row(rows, row, bool(self.model.paused(machine)), under, left, places)
        for note in view["notes"]:
            if view["rows"] or rows.winfo_children():
                tk.Frame(rows, bg=ROWLINE, height=1).pack(fill="x")
            self.text(self.strip(rows, 42, CARD), note, 16, 10, WIDTH - 32, 22, 13, MUTED)
        self.draw_foot("Costs", view["foot"])
        return rows

    def costs(self, view):
        """What each folder spent, by model, and what warming it saved, with the head above it, the total and the foot under it."""
        strips, rows = len(self.model.data) > 1, tk.Frame(self.canvas, bg=CARD)
        head = {column: (words, 12, False, MUTED) for column, words in COSTS_HEAD.items()}
        total = view["total"] and self.amounts(view["total"], view["total"]["lines"][0], 14)
        drawn = [[[self.amounts(row, line) for line in row["lines"]] for row in machine["rows"]] for machine in view["machines"]]
        at = self.costs_at([head, *([total] if total else []), *(line for told in drawn for lines in told for line in lines)])
        if view["note"]:                                 # in place of the table
            self.text(self.strip(rows, 42, CARD), view["note"], 16, 10, WIDTH - 32, 22, 13, MUTED)
        else:
            self.columns(self.strip(self.top, 26, CARD), head, 3, at)
            if not (strips and view["machines"]):        # a strip draws the line under the head itself
                tk.Frame(self.top, bg=LINE, height=1).pack(fill="x")
        for machine, told in zip(view["machines"], drawn):
            if strips:
                self.machine(rows, machine["name"], machine["late"])
            for index, lines in enumerate(told):
                for number, line in enumerate(lines):
                    top = 0 if number else 4             # 4 above a folder's first line and 4 under its last
                    frame = self.strip(rows, top + 20 + (4 if number == len(lines) - 1 else 0), CARD)
                    if index and not number:
                        tk.Frame(frame, bg=ROWLINE).place(x=0, y=0, relwidth=1, height=1)
                    self.columns(frame, line, top, at)
        self.draw_foot("Sessions", total=total, at=at)
        return rows

    def amounts(self, row, line, size=13):
        """A line of a row of the costs, or of their total (`size` 14), as its columns: (words, size, semibold, colour) of each.
        The name and what was saved stand on the row's first line only."""
        total, others, found = size == 14, row["name"] is None, {}
        first, soft = line is row["lines"][0], MUTED if others else TEXT
        if first:
            found["name"] = "others" if others else row["name"], 14, not others, soft
        if line["model"] != "":
            words = cut("not named" if line["model"] is None else model_text(line["model"]), self.exact(13), self.px(80))
            found["model"] = words, 13, False, MUTED if line["model"] is None else soft
        for column in ("read", "written"):
            found[column] = tokens_text(line[column]), size, total, TEXT if total else MUTED
        found["spent"] = money(line["spent"]), size, total, soft
        if first:
            saved = row["saved"]
            found["saved"] = (money(saved) if saved else DASH, size, total or bool(saved),
                              ACCENT if saved > 0 else WARN if saved < 0 else MUTED)
        return found

    def costs_at(self, lines):
        """Where each column of the costs stands, as COSTS_AT. With another font than Windows' each moves left as far as the
        words right of it need, on whichever of the lines they are widest."""
        at = dict(COSTS_AT)
        if self.designed:
            return at
        for column, right in (("spent", "saved"), ("written", "spent"), ("read", "written"), ("model", "read")):
            for line in lines:
                if column in line and right in line:
                    end = at[right] - self.drawn_wide(*line[right]) - 6
                    at[column] = min(at[column], end - (self.drawn_wide(*line[column]) if column == "model" else 0))
        return at

    def drawn_wide(self, words, size, semi=False, colour=None):
        """The width of a label that is as wide as its words."""
        return self.units(self.exact(size, semi).measure(words))

    def columns(self, frame, line, y, at, room=None):
        """The words of a line of the costs, each label only as wide as they are: its empty part would cover the one beside it.
        `room`: for the name, up to 8 before the model where none is given."""
        for column, (words, size, semi, colour) in line.items():
            if column == "name":
                words = cut(words, self.exact(size, semi), self.px(room or at["model"] - 8 - at["name"]))
            label = self.text(frame, words, at[column], y, 0, 20, size, colour, semi)
            label.place(width="", anchor="nw" if column in ("name", "model") else "ne")

    def draw_foot(self, turn, words="", total=None, at=None):
        """What stands under the list or the costs, outside what scrolls; `turn`: its button, to the other of the two; `at`:
        where the columns of the costs stand."""
        for child in self.foot.winfo_children():
            child.destroy()
        y = 0
        if total:
            frame = tk.Frame(self.foot, bg=BG)
            frame.place(x=0, y=0, relwidth=1, height=self.px(34))
            tk.Frame(frame, bg=TEXT).place(x=0, y=0, relwidth=1, height=1)
            room = 264 if self.designed else at["read"] - self.drawn_wide(*total["read"]) - 6 - at["name"]
            self.columns(frame, total, 7, at, room)
            y = 34
        if turn == "Sessions":
            tk.Frame(self.foot, bg=LINE).place(x=0, y=self.px(y), relwidth=1, height=1)
            size = 13 if max(self.drawn_wide(line, 13) for line in COSTS_SAID) <= WIDTH - 32 else 12
            for number, line in enumerate(COSTS_SAID):
                label = self.text(self.foot, line, 16, 0, WIDTH - 32, 18, size)
                label.place(y=self.px(y + 7) + self.px(18) * number)         # so that no rounding lays one on another
            y += 67
        tk.Frame(self.foot, bg=LINE).place(x=0, y=self.px(y), relwidth=1, height=1)
        if words:
            self.text(self.foot, words, 16, y + 3, 440, 22, 12, MUTED)
        there = turn == "Costs"
        button = self.clickable(self.foot, self.turn, BG, text=turn, fg=ACCENT, font=self.font(12, True),
                                compound="right" if there else "left",
                                image=self.icon("right" if there else "left", ACCENT, BG))
        button.configure(padx=self.px(4))                    # also between the word and its arrow
        edge = self.px(4) + self.px(1)                       # the arrow stands on the window's margin
        button.place(x=self.px(WIDTH - 16) + edge if there else self.px(16) - edge, y=self.px(y + 3),
                     height=self.px(22), anchor="ne" if there else "nw")
        self.turns["turn"] = button
        self.foot.configure(height=self.px(y + 28))

    def machine(self, parent, name, late):
        """The strip above a machine's rows; `late`: since when it does not answer, "" when it does."""
        strip = self.strip(parent, 24, BG)
        for y in (0, self.px(24) - 1):
            tk.Frame(strip, bg=LINE).place(x=0, y=y, width=self.px(WIDTH), height=1)
        self.text(strip, titled(name) + late, 12, 3, WIDTH - 24, 18, 12, WARN if late else MUTED, True)

    def row(self, parent, row, held, under, left, places):
        tone, tall = row["tone"], bool(row["say"])
        background, strong, soft = TONES[tone]
        height, top = (52, 8) if tall else (40, 11)          # `top`: of the line with the name
        frame = self.strip(parent, height - under, background)
        key, right = (row["machine"], row["sessionId"]), places["names"]
        if row["flag"]:
            self.flag(frame, row["flag"], tone, height, key, row["reachable"], FLAG_WIDTH + right)
        left = self.left(row, left, right)
        if row["lead"]:                                      # from the lead above, down and across to the name
            for x, y, width, tallness in ((90 + right, 0, 1, top + 9), (90 + right, top + 9, 10, 1)):
                tk.Frame(frame, bg=EDGE).place(x=self.px(x), y=self.px(y), width=self.px(width),
                                               height=self.px(tallness))
        model = MODEL_X + places["model"]
        self.name(frame, row, left, model, top, strong, soft)
        if row["model"]:                                     # on the name's baseline
            words = cut(row["model"], self.measure(self.font(12, row["model_wrong"])), self.px(self.model_room(row)))
            colour = soft if not row["model_wrong"] else strong if tone == "need" else WARN
            self.text(frame, words, model, top + 1, self.boxed(words, 12, row["model_wrong"], 80), 18, 12, colour, row["model_wrong"])
        if row["context"]:
            self.size(frame, row, places["context"], top, background, strong)
        idle = IDLE_END + places["idle"]
        room = self.boxed(row["idle"], 13, False, 56)
        self.text(frame, row["idle"], idle - room, top, room, 18, 13, soft, anchor="e")
        colour = {"time": strong, "paused": WARN, "look": WARN, "muted": MUTED}[row["kind"]]
        colour = strong if tone in ("need", "stuck") else colour
        self.text(frame, row["next"], idle + 2, top, NEXT_END - idle - 2, 18, 13, colour, row["kind"] == "look", "e")
        image = self.switch_image(row["warm"], held or not row["reachable"], background)
        if row["reachable"]:
            switch = self.clickable(frame, lambda: self.act(self.model.set_warm, *key, not row["warm"]),
                                    background, image=image)
            switch.bind("<FocusIn>", lambda e: self.reveal(frame))
            self.switches[key] = switch
        else:
            switch = tk.Label(frame, image=image, bg=background, bd=0)
        switch.place(x=self.px(539) - self.px(1), y=self.px(top - 1) - self.px(1))
        if tall:
            self.say(frame, row["say"], left, tone)

    def boxed(self, words, size, semi, width):
        """The width of a label whose empty part would lie over the column beside it, which another font moves closer."""
        return width if self.designed else min(width, self.units(self.exact(size, semi).measure(words)) + 1)

    def name(self, frame, row, left, model, top, strong, soft):
        """The folder's name, what tells two rows apart, the 5-minute cache, up to 8 before the model's column, `model`. The name
        gives way when it is long; a start time is never cut."""
        wide, big, whole = self.wide, self.measure(self.font(140, True)), self.whole(row["name"])
        least = min(24 if self.designed else 40, whole)      # with a wider font 24 is a single letter
        for cache in dict.fromkeys((row["cache"], "")):      # left out whole where the name would keep less
            minutes = wide(cache, self.font(12))
            space = model - 8 - left - (minutes + 8 if minutes else 0)
            # a long session name goes first, down to 60 or what the widest start time takes
            again = min(wide(row["again"], self.font(13)), max(60, wide("12:00 pm", self.font(13)), space - whole - 8))
            room = space - (again + 8 if again else 0)
            if room >= least:
                break
        name, x = cut(row["name"], big, self.px(room) * 10), left
        if big.measure(name) <= self.px(room) * 10:          # else there is no room for its ellipsis either
            width = min(math.ceil(big.measure(name) / 10 / self.scale) + 2, room)
            # 4 more than measured, which at 125% falls short of the last letter; 20 high for a g's tail
            self.text(frame, name, x, top - 1, width + 4, 20, 14, strong, True)
            x += width + 8
        if again:
            words = cut(row["again"], self.measure(self.font(13)), self.px(again))
            self.text(frame, words, x, top, again, 18, 13, soft)
            x += again + 8
        if cache:                                            # on the name's baseline
            self.text(frame, cache, x, top + 1, minutes, 18, 12, soft)

    def size(self, frame, row, right, top, background, strong):
        """The context size: plain, in an amber box, or in a filled one; `right`: how far it moved."""
        if not row["size"]:
            room = self.boxed(row["context"], 13, True, 54)
            self.text(frame, row["context"], CONTEXT_END + right - room, top, room, 18, 13, strong, True, "e")
            return
        full = row["size"] == "top"
        font = self.font(13, True, bold=full)
        width, height = self.measure(font).measure(row["context"]) + self.px(16), self.px(20)
        fill, edge = (WARN, CARD if row["tone"] == "need" else WARN) if full else (WARNBG, WARN)
        picture = self.cached(("pill", width, fill, edge, background), lambda: _smooth(
            width, height, background, lambda d, k: d.rounded_rectangle(
                (0, 0, width * k - 1, height * k - 1), height * k / 2, fill, edge, round(self.scale * k))))
        tk.Label(frame, text=row["context"], image=picture, compound="center", fg=CARD if full else WARN, font=font,
                 bg=background, bd=0, padx=0, pady=0).place(x=self.px(BOX_END + right) - width, y=self.px(top - 1), width=width,
                                                            height=height)

    def icon(self, name, colour, ground):
        size = self.px(12)
        return self.cached(("icon", name, colour, ground),
                           lambda: _smooth(size, size, ground, icon_paint(name, colour, ground, size)))

    def flag(self, frame, flag, tone, height, key, reachable, wide):
        """The goal's button: its pace, and whether the pings run."""
        background, ring = TONES[tone][0], self.px(1)
        width, tallness, look = self.px(wide), self.px(32), flag["look"]
        button = tk.Canvas(frame, width=width, height=tallness, bg=background, bd=0, highlightthickness=ring,
                           highlightbackground=background, highlightcolor=TEXT, takefocus=int(reachable),
                           cursor="hand2" if reachable else "")
        edge = CARD if tone in ("need", "stuck") else WARN if look == "stopped" else EDGE
        boxed = lambda line: self.cached(("flag", line, background, width), lambda: _smooth(
            width, tallness, background, lambda d, k: d.rounded_rectangle(
                (0, 0, width * k - 1, tallness * k - 1), self.px(6) * k, CARD, line, round(self.scale * k))))
        box = button.create_image(ring, ring, image=boxed(edge), anchor="nw")
        words, mark = {"on": (TEXT, NEED if tone == "need" else ACCENT), "stopped": (WARN, WARN)}.get(
            look, (MUTED, MUTED))
        name = {"on": "flag", "stopped": "stuck"}.get(look, "flag-off")
        font, lines = self.font(12, True), self.flag_lines(flag["words"])
        total = self.px(16) + max(map(self.measure(font).measure, lines))
        x = ring + (width - total) // 2
        button.create_image(x, ring + (tallness - self.px(12)) // 2, image=self.icon(name, mark, CARD), anchor="nw")
        button.create_text(x + self.px(16), ring + tallness // 2, text="\n".join(lines), font=font, fill=words,
                           anchor="w")
        if reachable:
            for event in ("<Button-1>", "<Return>", "<space>"):
                button.bind(event, lambda e: self.choose_pace(button, key, flag["pace"]))
            button.bind("<FocusIn>", lambda e: self.reveal(frame))
            button.bind("<Enter>", lambda e: button.itemconfigure(box, image=boxed(ACCENT)))
            button.bind("<Leave>", lambda e: button.itemconfigure(box, image=boxed(edge)))
            self.flags[key] = button
        button.place(x=self.px(10) - ring, y=self.px((height - 32) // 2) - ring)

    def laid(self, parts, left, tone):
        """(each part's font, the gap before each, the room left for the words of the part marked `cut`)."""
        fonts = [self.font(13, tone == "need" or part["look"] == "warnsemi") for part in parts]
        gaps, fixed = [], 0
        for index, part in enumerate(parts):
            before = parts[index - 1] if index else None
            # a little more room where a fixed mark meets the words it is beside
            gap = 0 if not before else 8 if part["look"] == "soft" or before["look"] != "soft" and not (
                before["cut"] or part["cut"]) else 12
            gaps.append(self.px(gap))
            fixed += self.px(gap) + (self.px(16) if part["icon"] else 0)
            if part["lead"]:
                part_lead = self.measure(self.font(13, bold=True)).measure(part["lead"])
                fixed += part_lead + self.px(8 if part["lead"] == "stuck" else 4)
            if not part["cut"]:
                fixed += self.measure(fonts[index]).measure(part["text"])
        return fonts, gaps, self.px(590) - self.px(left) - fixed

    def say(self, frame, parts, left, tone):
        """The sentence under a name, its parts side by side. Only the part marked `cut` gives way; where it would keep
        less than 60, the others first give up what their `less` says, one turn at a time."""
        background, strong, soft = TONES[tone]
        quiet = tone == "quiet"
        colours = {"plain": strong, "run": strong, "soft": soft if tone == "need" else strong,
                   "warn": strong if tone == "need" else WARN, "warnsemi": strong if tone == "need" else WARN,
                   "muted": soft if tone == "need" else MUTED}
        turns = sorted((turn, index, words) for index, part in enumerate(parts) for turn, words in part["less"])
        kept = dict(enumerate(parts))
        fonts, gaps, room = self.laid(parts, left, tone)
        least = min([self.px(60), *(self.measure(font).measure(part["text"])
                                    for part, font in zip(parts, fonts) if part["cut"])])
        while turns and room < least:
            _, index, words = turns.pop(0)
            if words:
                kept[index] = {**kept[index], "text": words}
            else:
                del kept[index]
            parts = list(kept.values())
            fonts, gaps, room = self.laid(parts, left, tone)
        x, y, tallness = self.px(left), self.px(28), self.px(18)
        for part, font, gap in zip(parts, fonts, gaps):
            x += gap
            colour = MUTED if quiet and part["look"] != "warnsemi" else colours[part["look"]]
            if part["icon"]:
                mark = ACCENT if part["look"] == "run" else colour
                self.put(frame, x, y + self.px(3), self.px(12), self.px(12),
                         image=self.icon(part["icon"], mark, background))
                x += self.px(16)
            if part["lead"]:
                bold = self.font(13, bold=True)
                width = self.measure(bold).measure(part["lead"])
                self.put(frame, x, y, width + self.px(2), tallness, text=part["lead"], font=bold, fg=colour)
                x += width + self.px(8 if part["lead"] == "stuck" else 4)
            words = cut(part["text"], self.measure(font), max(0, room)) if part["cut"] else part["text"]
            width = self.measure(font).measure(words)
            if words:
                self.put(frame, x, y, width + self.px(2), tallness, text=words, font=font, fg=colour)
                x += width

    def work_area(self):
        """[left, top, right, bottom] of the screen without its bars."""
        try:
            rect = (ctypes.c_long * 4)()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, rect, 0)
            return list(rect)
        except AttributeError:           # not Windows. shortcut: room guessed for a bar above and one below
            return [0, self.px(28), self.root.winfo_screenwidth(), self.root.winfo_screenheight() - self.px(48)]

    def fit(self, position=0):
        """As tall as the list, up to the screen; a scrollbar only past that."""
        self.root.update_idletasks()
        _, top, right, bottom = self.work_area()
        need = self.list.winfo_reqheight()
        fixed = self.top.winfo_reqheight() + self.foot.winfo_reqheight()
        room = bottom - top - fixed - self.px(56)
        height = min(need, room)
        scrolls = need > room
        if scrolls:
            self.bar.pack(side="right", fill="y")
        else:
            self.bar.pack_forget()
        self.canvas.configure(height=height, scrollregion=(0, 0, self.px(WIDTH), need))
        self.canvas.yview_moveto(position if scrolls else 0)
        self.root.update_idletasks()
        width = self.px(WIDTH) + (self.bar.winfo_reqwidth() if scrolls else 0)
        total = fixed + height
        place = f"{width}x{total}"
        if self.root.state() == "normal" and self.root.winfo_height() > 1:
            # keep the bottom edge where it is while rows come and go, and a new scrollbar on the screen
            grown, wider = total - self.root.winfo_height(), width - self.root.winfo_width()
            if grown or wider:
                x = min(self.root.winfo_x(), right - width - self.px(12)) if wider > 0 else self.root.winfo_x()
                up = 0 if sys.platform == "darwin" else grown        # a Mac's icon is at the top: keep that edge
                place += f"+{x}+{max(top, self.root.winfo_y() - up)}"
        self.root.geometry(place)

    def reveal(self, frame):
        first, last = self.canvas.yview()
        whole = max(1, self.list.winfo_height())
        start, end = frame.winfo_y() / whole, (frame.winfo_y() + frame.winfo_height()) / whole
        if start < first:
            self.canvas.yview_moveto(start)
        elif end > last:
            self.canvas.yview_moveto(first + end - last)

    def wheel(self, event):
        self.scroll(-1 if event.delta > 0 else 1)

    def scroll(self, units):
        if self.bar.winfo_ismapped():
            self.canvas.yview_scroll(units, "units")

    def visible(self):
        return self.root.state() == "normal"

    def open(self):
        """Bring the window up above the tray, and ask both machines again."""
        if self.visible():
            self.model.refresh()
        else:
            self.model.opened()
            self.up, self.shown = True, None
            self.render()
            self.root.deiconify()
            self.root.update_idletasks()
            _, top, right, bottom = self.work_area()
            frame = self.root.winfo_rooty() - self.root.winfo_y()
            x = right - self.root.winfo_width() - self.px(12)
            y = max(top, bottom - self.root.winfo_height() - max(frame, self.px(31)) - self.px(12))
            if sys.platform == "darwin":
                y = top                                      # under the menu bar, where the icon is
            self.root.geometry(f"+{x}+{y}")
            self.dress()
        if sys.platform == "darwin" and (app := mac_app()):
            app.activateIgnoringOtherApps_(True)             # else the window opens behind the app in front
        self.root.lift()
        self.root.focus_force()

    def restored(self, event):
        """It is on the screen: brought back from the task bar, or by `open`, which has told the model already."""
        if event.widget is self.root and self.visible():
            if self.up:
                self.model.refresh()
            else:
                self.model.opened()
            self.up = True
            self.render()

    def gone(self, event):
        if event.widget is self.root and not self.visible():     # else it is up again already
            self.up = False

    def dress(self):
        """A title bar in the window's own colour."""
        try:
            handle = ctypes.windll.user32.GetParent(self.root.winfo_id())
            colour = ctypes.c_int(int(BG[5:7] + BG[3:5] + BG[1:3], 16))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 35, ctypes.byref(colour), ctypes.sizeof(colour))
        except (AttributeError, OSError):
            pass


# ---- the program -----------------------------------------------------------------------------------------------

_lock = None


def only_instance():
    """macOS and Linux: False when another tray holds the lock file. The system frees it when that one ends."""
    global _lock
    import fcntl
    cachewarmer.make_home()
    handle = cachewarmer.private(cachewarmer.HOME / "tray.lock").open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    _lock = handle                       # open as long as the tray runs
    return True


def taskbar_is_dark():
    try:
        import winreg
        path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, "SystemUsesLightTheme")[0] == 0
    except (ImportError, OSError):
        return False


def load_pystray():
    """pystray picks its own way to draw the icon. On Linux with python3-gi but no AppIndicator library it raises
    ValueError instead of going on to the next way: ask for Xorg then."""
    try:
        import pystray
    except ValueError:
        os.environ["PYSTRAY_BACKEND"] = "xorg"
        import pystray
    return pystray


def mac_app():
    """The Mac's application object, which Tk and the icon share; None where PyObjC is missing."""
    try:
        from AppKit import NSApplication
    except ImportError:
        return None
    return NSApplication.sharedApplication()


def show_icon(icon):
    """Put the icon up beside Tk's loop, which keeps the main thread. Returns the icon's own thread, if it has one."""
    if sys.platform == "win32":
        icon.run_detached()
    elif sys.platform == "darwin":
        # Tk's loop serves the icon too: no thread, and Cocoa is only touched from this one
        icon.run_detached(setup=lambda shown: None)
        icon.visible = True
        if app := mac_app():
            app.setActivationPolicy_(1)                      # no Dock icon for a menu bar program
    else:
        # Linux: pystray needs a loop of its own, which run_detached does not start for GTK or AppIndicator
        thread = threading.Thread(target=icon.run, daemon=True)
        thread.start()
        return thread


class Tray:
    def __init__(self, root, model):
        pystray = load_pystray()
        self.thread = None
        self.root, self.model, self.window = root, model, Window(root, model)
        self.asked = queue.Queue()               # menu clicks, handed from the tray's thread to Tk's
        self.state, self.ticks, self.done = None, 0, False
        item = pystray.MenuItem
        menu = pystray.Menu(
            item("Open CacheWarmer", self.later(self.window.open), default=True),
            pystray.Menu.SEPARATOR,
            item(f"Pause all until {clock(datetime.strptime(MENU_PAUSE, '%H:%M'))}",
                 self.later(lambda: self.window.act(model.pause_all, MENU_PAUSE))),
            item("Resume all", self.later(lambda: self.window.act(model.resume_all)),
                 enabled=lambda entry: bool(self.pause_end())),
            pystray.Menu.SEPARATOR,
            item("Quit", self.later(self.quit)))
        self.icon = pystray.Icon("CacheWarmer", coffee(tray_size(), ON_DARK if taskbar_is_dark() else ACCENT),
                                 "CacheWarmer", menu)

    def later(self, action):
        return lambda icon, entry: self.asked.put(action)

    def pause_end(self):
        return max(filter(None, map(self.model.paused, self.model.data)), default=None)

    def start(self):
        self.thread = show_icon(self.icon)
        self.model.retry()                       # what did not arrive before the tray last quit
        self.model.refresh()                     # a pause on either machine shows from the start
        self.tick()
        self.root.after(REFRESH_MS, self.minute)

    def tick(self):
        self.root.after(150, self.tick)
        while not self.asked.empty():
            self.asked.get()()
            if self.done:
                return
        if self.model.drain() and self.window.visible():
            self.window.render()
        alerts, self.model.alerts = self.model.alerts, []
        if alerts and not self.window.visible() and getattr(self.icon, "HAS_NOTIFICATION", True):    # Xorg: none
            self.icon.notify(" ".join(alerts), "CacheWarmer")
        self.ticks += 1
        if self.ticks % 7 != 1:                  # about once a second is plenty for the menu and the tooltip
            return
        end = self.pause_end()
        if end != self.state:                    # the menu is made ahead of the click: remake it
            self.state = end
            self.icon.title = (f"CacheWarmer · paused until {until_text(end, self.model.now())}" if end
                               else "CacheWarmer")
            self.icon.update_menu()

    def minute(self):
        self.root.after(REFRESH_MS, self.minute)
        self.model.retry()
        if self.window.visible():
            self.model.refresh()
            if self.model.costing:
                self.model.ask_costs()
            self.window.render()
        else:
            self.model.reread()                  # closed: nothing is listed and ssh is not touched

    def quit(self):
        self.done = True
        self.model.close()
        self.icon.stop()
        if self.thread:
            self.thread.join(2)                              # lets the icon leave the panel
        self.root.destroy()


def main():
    alone = False                # whether it is certain that no other tray runs, one from before an update either
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CacheWarmer")
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX)
        if ctypes.windll.kernel32.GetLastError() == 183:       # one icon is enough
            return
        alone = bool(handle)     # none, as when the other tray runs as administrator: nothing is known
    except (AttributeError, OSError):
        pass
    if sys.platform != "win32":
        if not only_instance():
            return
        alone = True
    if alone:
        cachewarmer.drop_old_names()
    try:
        root = tk.Tk()
        root.withdraw()
        root.report_callback_exception = lambda kind, value, trace: cachewarmer.log(
            f"window: {kind.__name__}: {str(value)[:200]}")
        Tray(root, Model(backends())).start()
        root.mainloop()
    except Exception as error:
        cachewarmer.log(f"tray stopped: {type(error).__name__}: {str(error)[:200]}")
        raise
    os._exit(0)              # a worker waiting on ssh would keep the process, and its one-icon lock, for 40 s


if __name__ == "__main__":
    main()
