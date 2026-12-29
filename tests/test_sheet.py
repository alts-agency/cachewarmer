"""The window: one test for each state of a row, its pace menu and its sizes."""
import json
import sys
import tkinter as tk
import unittest
from datetime import timedelta
from pathlib import Path
from subprocess import CompletedProcess
from tkinter import font as tkfont
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import tray      # noqa: E402
import test_tray  # noqa: E402
import test_window  # noqa: E402

NOW = test_tray.NOW                                   # 2 Dec 2026, 11:10 pm
SIZES = [380_000, 450_000]
OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"


def at(clock, day=2):
    return f"2026-12-0{day}T{clock}:00+08:00"


def lead(name="homework", **more):
    """A row as the program now lists it: idle, warm, 1 hour."""
    return {**test_tray.row(name, project=name), "sessionId": "id-" + name, "cache": "1h", "state": "idle",
            "stuck": False, "clients": 1, "context": 188_000, "goal": None, "wait": None, "busy_min": None,
            "next_ping": at("23:34"), "idle_min": 9, **more}


def helper(name, to="marketwatch_SGT1512261650", **more):
    """A registered session of the folder marketwatch, with the lead the program names for it."""
    return lead(name, **{"project": "marketwatch", "folder_lead": {"sessionId": "id-" + to, "name": to}, **more})


def goal(every=15, kind=None, text="", when="14:26"):
    reply = {"kind": kind, "text": text, "at": at(when)} if kind else None
    return {"file": "g.md", "every": every, "since": at("10:00"), "last_ping_at": None, "last_reply": reply}


def wait(until=None, file=None, thread=None):
    return {"until": until, "file": file, "thread": thread}


class Machine(test_tray.Fake):
    sizes = SIZES

    def __call__(self, *call):
        if call[0] == "pace":
            for row in self.rows:
                if row["sessionId"] == call[1] and row.get("goal"):
                    row["goal"] = {**row["goal"], "every": None if call[2] == "off" else int(call[2])}
        answer = super().__call__(*call)
        if self.sizes:
            answer["context_sizes"] = self.sizes
        return answer


def said(row):
    """The sentence's parts as (icon, lead-in, words)."""
    return [(part["icon"], part["lead"], part["text"]) for part in row["say"]]


class Refusing(Machine):
    """Answers a list; fails a pace as it is told: by default as a program that will not do it."""

    fails = None

    def __call__(self, *call):
        if call[0] == "pace":
            self.calls.append(call)
            raise self.fails or tray.Refused("homework has no goal")
        return super().__call__(*call)


class Sheet(unittest.TestCase):
    def setUp(self):
        test_tray.Model.setUp(self)
        self.laptop, self.desktop = Machine(), Machine()
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: NOW,
                                pool=test_tray.Manual)

    settle = test_tray.Model.settle

    def rows(self, *rows):
        self.laptop.rows = list(rows)
        self.model.refresh()
        self.settle()
        return self.model.view()["rows"]

    def one(self, row):
        return self.rows(row)[0]

    def check(self, row, tone, flag, nxt, parts):
        shown = self.one(row)
        look = shown["flag"] and (shown["flag"]["look"], shown["flag"]["words"])
        self.assertEqual((shown["tone"], look, shown["next"], said(shown)), (tone, flag, nxt, parts))
        return shown

    def test_idle_kept_warm(self):
        shown = self.check(lead(), "", None, "11:34 pm", [])
        self.assertEqual((shown["name"], shown["cache"], shown["context"], shown["size"], shown["idle"]),
                         ("homework", "", "188k", "", "9 min"))

    def test_has_a_goal(self):
        self.check(lead(state="working", activity="working", reason="busy", next_ping=None, goal=goal()),
                   "", ("on", "15 min"), "busy", [("working", "", "working on its goal")])
        self.check(lead(state="waiting", goal=goal(30, "waiting", "the builder’s tests", "20:54")),
                   "", ("on", "30 min"), "11:34 pm",
                   [("reply", "", "waiting: the builder’s tests"), (None, "", "since 8:54 pm")])

    def test_waits_for_something_code_can_watch(self):
        for waited, words in ((wait(until=at("23:35")), "waits until 11:35 pm"),
                              (wait(until=at("09:00", 3)), "waits until 9:00 am tomorrow"),
                              (wait(thread="t-1"), "waits for a T3 thread"), (wait(file="x"), "waits for a file"),
                              (wait(file="x", thread="t-1"), "waits for a file or for a T3 thread")):
            self.check(lead(state="waiting", goal=goal(15, "waiting", "old words"), wait=waited),
                       "", ("held", "15 min"), "11:34 pm", [("wait", "", words)])
        self.check(lead(state="waiting", wait=wait(file="x")), "", None, "11:34 pm",
                   [("wait", "", "waits for a file")])

    def test_a_far_wait_is_parked_till_the_time(self):
        far = lead(state="parked", warm=False, reason="far wait", parked_why="far wait", next_ping=None,
                   wait=wait(until=at("09:00", 3)))
        shown = self.check(far, "quiet", None, "", [("moon", "", "parked till 9:00 am tomorrow")])
        self.assertTrue(shown["warm"])                                    # its switch does not read off: Eve did not switch it
        self.assertFalse(self.one({**far, "reason": "parked", "parked_why": None})["warm"])
        self.check({**far, "goal": goal(15)}, "quiet", ("held", "15 min"), "",
                   [("moon", "", "parked till 9:00 am tomorrow")])

    def test_a_stuck_or_needs_owner_row_that_waits_far_keeps_its_time(self):
        """`parked_why` is there only for a row that is parked, the row's reason is on every one."""
        for state in ("stuck", "needs_owner"):
            far = lead(state=state, warm=False, reason="far wait", parked_why=None, next_ping=None,
                       wait=wait(until=at("09:00", 3)), goal=goal(15, "waiting", "the supplier\u2019s price file", "13:40"))
            shown = self.one(far)
            self.assertEqual(said(shown)[0], ("moon", "", "parked till 9:00 am tomorrow"), state)
            self.assertTrue(shown["warm"])

    def test_stuck(self):
        self.check(lead(state="stuck", stuck=True, goal=goal(15, "waiting", "the supplier’s price file", "13:40")),
                   "stuck", ("stopped", "stopped"), "11:34 pm",
                   [("stuck", "stuck", "waiting: the supplier’s price file"), (None, "", "since 1:40 pm")])

    def test_running_with_no_terminal(self):
        self.check(lead(no_tab=True), "", None, "11:34 pm", [("notab", "", "no tab")])
        for more in ({"clients": 0}, {"clients": None}):            # Prime's own number, all that an older version gives
            self.check(lead(**more), "", None, "11:34 pm", [])
        self.check(lead(no_tab=True, state="waiting", wait=wait(until=at("23:35"))), "", None, "11:34 pm",
                   [("notab", "", "no tab"), ("wait", "", "waits until 11:35 pm")])

    def test_working_past_the_floor(self):
        busy = dict(state="working", reason="busy", next_ping=None, context=392_000)
        shown = self.check(lead(**busy), "", None, "busy", [("working", "", "working")])
        self.assertEqual((shown["context"], shown["size"]), ("392k", "amber"))
        told = {"told_at": at("15:02"), "reminded_at": None}
        self.check(lead(**busy, handoff=told), "", None, "busy",
                   [("working", "", "working"), (None, "", "told to compact 3:02 pm")])
        self.check(lead(**busy, handoff={**told, "reminded_at": at("15:40")}), "", None, "busy",
                   [("working", "", "working"), (None, "", "reminded 3:40 pm")])

    def test_context_at_the_top(self):
        shown = self.check(lead(state="working", reason="busy", next_ping=None, context=456_000), "", None, "busy",
                           [("working", "", "working"), (None, "", "compact now")])
        self.assertEqual(shown["size"], "top")

    def test_a_lead_that_hands_off_is_not_told_to_compact(self):
        busy = dict(state="working", reason="busy", next_ping=None, handoff={"told_at": at("15:02"), "began_at": at("15:30")})
        for context in (392_000, 456_000):
            for word in ("handing off", "handed off"):
                self.check(lead(**busy, context=context, handing_off=word), "", None, "busy",
                           [("working", "", "working"), (None, "", word)])
        self.check(lead(**busy, context=188_000, handing_off="handing off"), "", None, "busy", [("working", "", "working")])
        self.check(lead(reason="ending", next_ping=None, context=456_000, handing_off="handed off"), "", None, "ending",
                   [(None, "", "being ended after its handover")])

    def test_parked(self):
        parked = dict(state="parked", warm=False, reason="parked", next_ping=None)
        itself = {"what": "park", "by": "session id-homework", "at": at("13:05")}
        shown = self.check(lead(**parked, changed=itself, no_tab=True, context=400_000), "quiet", None, "",
                           [("moon", "", "parked by itself, 1:05 pm")])
        self.assertEqual((shown["context"], shown["size"]), ("400k", ""))              # no box on a quiet row
        self.check(lead(**parked, changed={**itself, "by": "Eve"}), "quiet", None, "",
                   [("moon", "", "parked by Eve, 2 Dec")])
        self.check(lead(**parked, changed={**itself, "by": cachewarmer.OWNER}), "quiet", None, "",
                   [("moon", "", "parked by you, 2 Dec")])
        self.check(lead(**parked), "quiet", None, "", [("moon", "", "parked")])

    def test_off_says_who_did_it_or_that_it_registered_without_a_reason(self):
        off = dict(state="off", warm=False, reason="off", next_ping=None)
        itself = {"what": "register off", "by": "session id-homework", "at": at("13:05")}
        reason = "off, registered without a reason"
        for changed in (itself, {**itself, "by": "session another"}, {**itself, "what": "wake", "by": "Eve"}, None):
            self.check(lead(**off, off_by_rule=True, changed=changed), "quiet", None, "", [(None, "", reason)])
        self.check(lead(**off, off_by_rule=True, changed=itself, woken_off={"count": 2, "usd": 3}), "quiet", None, "",
                   [(None, "", reason), (None, "", "woken 2 times in 24 h, $3")])
        self.check(lead(**off, changed=itself), "quiet", None, "", [(None, "", "off, by itself, 1:05 pm")])
        self.check(lead(**off, changed={**itself, "what": "set off", "by": "Eve"}), "quiet", None, "", [(None, "", "off, by Eve, 2 Dec")])
        self.check(lead(**off, changed={**itself, "what": "set off", "by": cachewarmer.OWNER}), "quiet", None, "",
                   [(None, "", "off, by you, 2 Dec")])

    def test_no_goal_quiet_for_long(self):
        self.check(lead(reason="over limit", next_ping=None), "", None, "none",
                   [(None, "", "over limit: warming no longer pays")])

    def test_an_old_session_being_ended_after_its_handover_says_so(self):
        self.check(lead(reason="ending", next_ping=None), "", None, "ending",
                   [(None, "", "being ended after its handover")])

    def test_hands_off_two_rows_of_one_folder_say_when_each_started(self):
        new = lead("homework_SGT0212261502", project="homework", state="waiting", wait=wait(thread="t-1"))
        old = lead("homework_SGT0212261330", project="homework", state="parked", warm=False, reason="parked")
        other = lead("atlas-press_SGT0212260900", project="atlas-press")
        self.assertEqual([(r["name"], r["again"]) for r in self.rows(new, old, other)],
                         [("atlas-press", ""), ("homework", "1:30 pm"), ("homework", "3:02 pm")])
        zones = [lead("webshop_steward_UTC1512261650", project="webshop"), lead("webshop_HTTP2", project="webshop")]
        self.assertEqual({r["again"] for r in self.rows(*zones)}, {"4:50 pm", "webshop_HTTP2"})
        unstamped = [lead("one", project="p"), lead("two", project="p")]
        self.assertEqual([r["again"] for r in self.rows(*unstamped)], ["one", "two"])
        self.assertEqual(self.one(lead("a session", project=""))["name"], "a session")

    def test_a_helper_stands_under_its_lead_by_its_own_name(self):
        def shown(*rows):
            self.rows(*rows)
            return [(r["name"], r["again"], bool(r["lead"])) for r in self.model.view()["rows"]]
        first, second = "marketwatch_SGT1512261650", "marketwatch_SGT0412262022"
        steward, audit = helper("marketwatch_steward_SGT1512261650"), helper("marketwatch_audit_SGT1512261650")
        boss, top = lead(first, project="marketwatch"), ("marketwatch", "", False)
        self.assertEqual(shown(steward, boss), [top, ("steward", "", True)])
        self.assertEqual(shown(steward, lead("n"), lead("atlas-press"), boss, audit),
                         [("atlas-press", "", False), top, ("audit", "", True), ("steward", "", True), ("n", "", False)])
        self.assertEqual(shown(steward, boss, lead(second, project="marketwatch")),
                         [("marketwatch", "8:22 pm", False), ("marketwatch", "4:50 pm", False), ("steward", "", True)])
        self.assertEqual(shown(boss, steward, helper("marketwatch_steward_SGT2811261605")),
                         [top, ("steward", "4:50 pm", True), ("steward", "4:05 pm", True)])
        self.assertEqual(shown(boss, helper("steward"), helper("marketwatch_steward")),
                         [top, ("steward", "marketwatch_steward", True), ("steward", "steward", True)])
        for name, short in (("marketwatch_SGT2811261605", "marketwatch"), ("marketwatch__SGT2811261605", "marketwatch"),
                            ("marketwatcher_x_SGT2811261605", "marketwatcher_x"), ("MarketWatch_QA", "QA"),
                            ("marketwatch_steward_UTC2811261605", "steward"), ("marketwatch_HTTP2", "HTTP2"),
                            ("steward_marketwatch_x", "steward_marketwatch_x")):
            self.assertEqual(shown(boss, helper(name)), [top, (short, "", True)], name)

    def test_a_helper_whose_lead_is_not_on_its_machine_stands_on_its_own(self):
        steward = helper("marketwatch_steward_SGT1512261650")
        self.desktop.rows = [lead("marketwatch_SGT1512261650", project="marketwatch")]
        for rows in ([steward], [steward, lead("marketwatch_x", project="marketwatch")]):
            shown = self.rows(*rows)
            self.assertEqual({(r["name"], r["lead"]) for r in shown}, {("marketwatch", None)})
        self.assertEqual([bool(r["again"]) for r in shown], [True, True, False])
        a, b = helper("a", to="b"), helper("b", to="a")              # never listed so: still no row is lost
        for rows in ([a, b], [helper("a", to="a")], [helper("c", to="a"), a, b], [{**a, "folder_lead": None}]):
            self.assertEqual(len([r for r in self.rows(*rows) if r["machine"] == "laptop"]), len(rows))

    def test_busy_in_one_turn_for_3_hours(self):
        self.check(lead(state="working", reason="busy", next_ping=None, busy_min=191), "", None, "busy 3 h",
                   [("working", "", "in one turn since 7:59 pm")])
        for minutes, since in ((1390, "12:00 am"), (1391, "11:59 pm, 1 Dec"), (1440 * 2, "11:10 pm, 30 Nov")):
            row = lead(state="working", reason="busy", next_ping=None, busy_min=minutes)
            said_now = tray.sentence(row, "working", "", NOW)
            self.assertEqual(said_now[0]["text"], f"in one turn since {since}")

    def test_needs_you(self):
        asks = goal(15, "needs_owner", "pick which of the three sign-in pages", "14:26")
        self.check(lead(state="needs_owner", goal=asks), "need", ("on", "15 min"), "11:34 pm",
                   [("need", "needs you:", "pick which of the three sign-in pages"), (None, "", "since 2:26 pm")])
        self.check(lead(state="needs_owner", stuck=True, goal=asks), "need", ("stopped", "stopped"), "11:34 pm",
                   [("need", "needs you:", "pick which of the three sign-in pages"), (None, "", "since 2:26 pm")])
        old = {**asks, "last_reply": {**asks["last_reply"], "at": at("14:26", 1)}}
        self.assertEqual(self.one(lead(state="needs_owner", goal=old))["say"][-1]["text"], "since 1 Dec")
        paused = {**goal(), "paused": {"text": "A or B?", "at": at("22:00")}}
        older = {**asks, "last_reply": {**asks["last_reply"], "kind": "needs_max"}}
        parked = {"goal": paused, "warm": False, "reason": "parked"}
        for was, more in (({"goal": older}, {"goal": asks}), (parked, parked)):        # an older program's word
            drawn = self.one(lead(state="needs_max", **was))
            self.assertEqual(drawn, self.one(lead(state="needs_owner", **more)))
            self.assertEqual((drawn["tone"], drawn["say"][0]["lead"]), ("need", "needs you:"))

    def test_proofs_marked_follow_the_goals_row_and_a_pause_for_the_owner_shows_its_question(self):
        counts = {"marked": 5, "total": 7, "open": [4, 6]}
        self.check(lead(state="working", activity="working", reason="busy", next_ping=None,
                        goal={**goal(), "proofs": counts}), "", ("on", "15 min"), "busy",
                   [("working", "", "working on its goal"), (None, "", "5 of 7 proofs marked, open 4 6")])
        self.check(lead(state="waiting", goal={**goal(), "proofs": {"marked": 2, "total": 5, "open": [3, 4, 5]}},
                        wait=wait(until=at("23:35"))), "", ("held", "15 min"), "11:34 pm",
                   [("wait", "", "waits until 11:35 pm"), (None, "", "2 of 5 proofs marked")])
        paused = {**goal(), "proofs": {"marked": 3, "total": 4, "open": [4]},
                  "paused": {"text": "price A or B? default A", "at": at("22:00")}}
        for more, tail in (({"warm": False, "reason": "parked"}, "parked, goal open, 3 of 4 proofs marked"),
                           ({}, "3 of 4 proofs marked")):
            self.check(lead(state="needs_owner", goal=paused, **more), "need", ("held", "15 min"), "11:34 pm", [("need", "needs you:", "price A or B? default A"), (None, "", tail)])

    def test_a_wait_says_what_it_waits_for_and_a_harness_goal_is_named(self):
        self.check(lead(state="waiting", wait={**wait(until=at("23:35")), "for": "the release job's result"}),
                   "", None, "11:34 pm", [("wait", "", 'waits until 11:35 pm for "the release job\'s result"')])
        self.check(lead(harness_goal=True), "", None, "11:34 pm", [(None, "harness goal:", "active")])

    def test_goal_pings_off(self):
        self.check(lead(state="waiting", goal=goal(None, "waiting", "the builder’s tests", "14:30")),
                   "", ("off", "No goal pings"), "11:34 pm",
                   [("reply", "", "waiting: the builder’s tests"), (None, "", "since 2:30 pm")])

    def test_a_goal_whose_pace_is_off_says_no_goal_pings_and_a_row_that_is_off_or_parked_says_no_pings(self):
        for state, reason in (("idle", None), ("off", "off"), ("parked", "parked")):
            warm = state == "idle"
            row = lead(state=state, warm=warm, reason=reason, next_ping=None, goal=goal(None))
            words = "No goal pings" if state == "idle" else "No pings"
            self.assertEqual(self.one(row)["flag"]["words"], words, state)
            self.assertEqual(self.one(lead(state=state, warm=warm, reason=reason, next_ping=None, goal=goal(15)))["flag"]["words"],
                             "15 min", state)

    def test_switched_off(self):
        off = dict(state="off", warm=False, reason="off", next_ping=None)
        changed = {"what": "set off", "by": "Eve", "at": at("20:00", 1)}
        self.check(lead(**off, changed=changed), "quiet", None, "", [(None, "", "off, by Eve, 1 Dec")])
        self.check(lead(**{**off, "reason": "T3 worker"}), "quiet", None, "", [(None, "", "T3 worker")])

    def test_paused_and_unreachable_stay_as_they_were(self):
        self.laptop.until = at("09:00", 3)
        self.assertEqual(self.one(lead())["next"], "Paused")
        self.laptop.until, self.laptop.broken = None, True
        self.model.refresh()
        self.settle()
        self.model.now = lambda: NOW + timedelta(minutes=11)
        self.model.refresh()
        self.settle()
        shown = self.model.view()["rows"][0]
        self.assertEqual((shown["next"], shown["reachable"], shown["tone"]), ("Unreachable", False, ""))

    def test_a_switch_shows_at_once_over_what_the_row_said(self):
        self.rows(lead(state="needs_owner", goal=goal(15, "needs_owner", "x")))
        self.model.set_warm("laptop", "id-homework", False)
        shown = self.model.view()["rows"][0]
        self.assertEqual((shown["tone"], shown["next"], said(shown)), ("quiet", "", [(None, "", "off")]))

    def test_a_row_from_an_older_program_is_drawn_as_its_states_were(self):
        self.laptop.sizes = None
        old = [test_tray.row("busy", reason="busy"), test_tray.row("off", warm=False, reason="off"),
               test_tray.row("time"), {**test_tray.row("goal"), "goal": {"file": "g", "every": 15, "since": at("10:00")}},
               test_tray.row("over", reason="over limit")]
        shown = {r["name"]: r for r in self.rows(*({**r, "project": r["name"]} for r in old))}
        self.assertEqual([(n, r["next"], r["tone"], r["flag"], r["context"], said(r)) for n, r in shown.items()], [
            ("busy", "busy", "", None, "", [("working", "", "working")]), ("goal", "11:15 pm", "", None, "", []),
            ("off", "", "quiet", None, "", [(None, "", "off")]),
            ("over", "none", "", None, "", [(None, "", "over limit: warming no longer pays")]),
            ("time", "11:15 pm", "", None, "", [])])

    def test_the_two_sizes_are_the_machines_settings(self):
        self.laptop.sizes, self.desktop.sizes = [100_000, 200_000], None
        self.desktop.rows = [lead("d", context=500_000)]
        got = {r["name"]: r["size"] for r in self.rows(lead("a", context=99_999), lead("b", context=100_000),
                                                       lead("c", context=200_000))}
        self.assertEqual(got, {"a": "", "b": "amber", "c": "top", "d": ""})
        self.assertEqual([self.one(lead(context=c))["context"] for c in (None, 400)], ["", "1k"])

    def test_an_off_or_parked_row_says_how_often_it_was_woken_and_what_that_cost(self):
        off = dict(state="off", warm=False, reason="off", next_ping=None,
                   changed={"what": "set off", "by": "Eve", "at": at("20:00")})
        parked = dict(state="parked", warm=False, reason="parked", next_ping=None)
        far = {**parked, "reason": cachewarmer.FAR, "wait": wait(until=at("09:00", 3))}
        for row, count, usd, words, woken in (
                (off, 8, 14.2, "off, by Eve, 2 Dec", "woken 8 times in 24 h, $14"),
                (parked, 1, 2.0, "parked", "woken once in 24 h, $2"),
                (parked, 2, 7.0, "parked", "woken 2 times in 24 h, $7"),
                (parked, 3, 2.5, "parked", "woken 3 times in 24 h, $3"),
                (parked, 1, 0.996, "parked", "woken once in 24 h, under $1"),
                ({**parked, "parked_why": "handed off"}, 1, 1, "parked, handed off", "woken once in 24 h, $1"),
                (far, 1, 2.0, "parked till 9:00 am tomorrow", "woken once in 24 h, $2")):
            shown = self.one(lead(**row, woken_off={"count": count, "usd": usd}))
            self.assertEqual([part["text"] for part in shown["say"]], [words, woken])
        worker = {**off, "reason": "T3 worker", "changed": None}
        for row in (off, parked, far, worker):
            before = self.one(lead(**row))
            for nothing in (None, {"count": 0, "usd": 0}):
                self.assertEqual(self.one(lead(**row, woken_off=nothing)), before)

    def test_a_warm_row_says_nothing_about_wakes(self):
        woken = {"count": 3, "usd": 9.0}
        self.check(lead(woken_off=woken), "", None, "11:34 pm", [])
        self.rows(lead(state="off", warm=False, reason="off", next_ping=None, woken_off=woken))
        self.model.set_warm("laptop", "id-homework", True)
        self.assertEqual(said(self.model.view()["rows"][0]), [])

    # ---- the pace menu ----

    def test_each_of_the_menus_three_commands_goes_to_the_rows_machine_and_shows_at_once(self):
        self.desktop.rows = [lead("d", goal=goal(15))]
        self.model.refresh()
        self.settle()
        for value, look in (("30", ("on", "30 min")), ("off", ("off", "No goal pings")), ("15", ("on", "15 min"))):
            self.model.set_pace("desktop", "id-d", value)
            flag = self.model.view()["rows"][-1]["flag"]
            self.assertEqual((flag["look"], flag["words"]), look)
            self.settle()
            self.assertEqual(self.desktop.calls[-1], ("pace", "id-d", value))
        self.assertNotIn("pace", [call[0] for call in self.laptop.calls])

    def test_a_long_turn_keeps_its_start_while_its_machine_does_not_answer(self):
        self.desktop.rows = [lead("d", state="working", reason="busy", next_ping=None, busy_min=200)]
        self.model.refresh()
        self.settle()
        before = self.model.view()["rows"]
        self.assertEqual(said(before[-1]), [("working", "", "in one turn since 7:50 pm")])
        self.desktop.broken = True
        for minutes in (1, 5, 10):
            self.model.now = lambda: NOW + timedelta(minutes=minutes)
            self.model.refresh()
            self.settle()
            self.assertEqual(self.model.view()["rows"], before, minutes)

    def test_a_pace_that_did_not_arrive_is_kept_and_sent_again(self):
        self.desktop.rows = [lead("d", goal=goal(15))]
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.set_pace("desktop", "id-d", "off")
        self.settle()
        self.assertEqual(self.model.view()["warnings"], ["Desktop not reached: your change is sent again each minute."])
        self.assertEqual(self.model.view()["rows"][-1]["flag"]["words"], "No goal pings")        # what was chosen
        kept = json.loads((cachewarmer.HOME / "pending.json").read_text(encoding="utf-8"))
        until = (NOW + timedelta(days=1)).isoformat(timespec="seconds")      # then it is too old to send
        self.assertEqual(kept, {"desktop": [[["pace", "id-d", "off"], until]]})
        again = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: NOW, pool=test_tray.Manual)
        self.assertEqual(list(again.data["desktop"]["unsent"]), [("pace", "id-d")])
        self.desktop.broken, self.desktop.calls = False, []
        self.model.retry()
        self.settle()
        self.assertEqual((self.desktop.calls, self.model.view()["warnings"]), ([("pace", "id-d", "off")], []))

    def test_a_pace_for_a_goal_that_is_gone_is_given_up(self):
        self.desktop.rows = [lead("d", goal=goal(15))]
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.set_pace("desktop", "id-d", "off")
        self.settle()
        self.desktop.broken, self.desktop.rows = False, [lead("d")]
        self.model.refresh()
        self.settle()
        self.assertEqual((self.model.view()["warnings"], self.model.data["desktop"]["unsent"]), ([], {}))

    def test_a_pace_waiting_does_not_keep_the_machine_from_being_listed(self):
        self.desktop = Refusing(lead("d", goal=goal(15)))
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: NOW,
                                pool=test_tray.Manual)
        self.model.refresh()
        self.settle()
        self.desktop.fails = RuntimeError("ssh timed out")
        self.model.set_pace("desktop", "id-d", "off")
        self.settle()
        self.desktop.rows = [lead("d", state="needs_owner", goal=None)]       # its goal was over before it got there
        self.model.retry()
        self.model.refresh()
        self.settle()
        row = self.model.view()["rows"][-1]
        self.assertTrue(row["reachable"], self.model.view())
        self.model.retry()
        self.assertEqual(self.model.data["desktop"]["unsent"], {})

    def test_a_pace_the_program_refuses_is_dropped_with_a_note(self):
        self.desktop = Refusing(lead("d", goal=goal(15)))
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: NOW,
                                pool=test_tray.Manual)
        self.model.refresh()
        self.settle()
        self.model.set_pace("desktop", "id-d", "off")
        self.settle()
        view = self.model.view()
        self.assertEqual(view["warnings"], ["Desktop: the pace was refused."])
        self.assertTrue(view["rows"][-1]["reachable"])
        self.assertEqual((self.model.data["desktop"]["unsent"], view["rows"][-1]["flag"]["words"]), ({}, "15 min"))
        self.desktop.calls = []
        self.model.retry()
        self.model.refresh()
        self.settle()
        self.assertEqual(self.desktop.calls, [("list",)])

    def test_a_refusal_is_told_from_a_machine_that_is_not_reached(self):
        with mock.patch.object(tray.cachewarmer, "set_pace", side_effect=ValueError("x has no goal")):
            self.assertRaises(tray.Refused, tray.local, "pace", "abc-1", "off")
        remote = tray.Remote("far", "python cachewarmer.py")
        for code, kind in ((1, tray.Refused), (255, RuntimeError)):
            with mock.patch.object(tray.subprocess, "run", return_value=mock.Mock(returncode=code, stdout="")):
                self.assertRaises(kind, remote, "pace", "abc-1", "off")
                self.assertRaises(RuntimeError, remote, "set", "abc-1", True)

    def test_a_pace_kept_for_over_a_day_is_not_sent(self):
        self.desktop.rows = [lead("d", goal=goal(15))]
        clock = [NOW]
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: clock[0],
                                pool=test_tray.Manual)
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.set_pace("desktop", "id-d", "off")
        self.settle()
        clock[0] += timedelta(hours=25)
        self.desktop.broken, self.desktop.calls = False, []
        with mock.patch.object(tray.cachewarmer, "log") as log:
            self.model.retry()
            self.settle()
        self.assertEqual((self.desktop.calls, self.model.data["desktop"]["unsent"]), ([], {}))
        self.assertIn("pace", log.call_args[0][0])
        kept = {"desktop": [[["pace", "id-d", "off"], None], [["pace", "id-e", "99"], at("18:00")]]}
        (cachewarmer.HOME / "pending.json").write_text(json.dumps(kept), encoding="utf-8")
        again = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: NOW, pool=test_tray.Manual)
        self.assertEqual(again.data["desktop"]["unsent"], {})                # no time, or no pace: not taken

    def test_the_pace_goes_by_the_programs_own_command(self):
        with mock.patch("subprocess.run", return_value=CompletedProcess([], 0, '{"sessions": []}', "")) as run:
            remote = tray.Remote("other", "python x/cachewarmer.py")
            for value in ("15", "30", "off"):
                remote("pace", "abc-1", value)
            with self.assertRaises(Exception):
                remote("pace", "abc-1", "15; rm x")
        self.assertEqual([c.args[0][-1].split("cachewarmer.py ")[1] for c in run.call_args_list],
                         [f"goal pace {value} --id abc-1 --by Eve --words owner --json" for value in ("15", "30", "off")])
        with mock.patch.object(cachewarmer, "set_pace") as paced, \
                mock.patch.object(cachewarmer, "listing", lambda: {}):
            for value in ("15", "30", "off"):
                tray.local("pace", "abc-1", value)
        self.assertEqual(paced.call_args_list, [mock.call(every, "abc-1", by="owner") for every in (15, 30, None)])


class Drawn(unittest.TestCase):
    """The same on the real widgets."""

    end, settle, loaded, press = (test_window.Screen.end, test_window.Screen.settle, test_window.Screen.loaded,
                                  test_window.Screen.press)

    def setUp(self):
        test_window.Screen.setUp(self)
        self.laptop, self.desktop = Machine(), Machine()
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: NOW,
                                pool=test_tray.Manual)
        self.tray.model = self.window.model = self.model

    def measured(self, font):
        """The font of a widget, measured as the window measures it: exactly where it is not Windows'."""
        if self.window.designed:
            return tkfont.Font(root=self.root, font=font)
        return self.window.drawn_as(self.root.tk.splitlist(str(font)))

    def draw(self, *rows, desktop=()):
        self.laptop.rows, self.desktop.rows = list(rows), list(desktop)
        self.loaded()

    def labels(self):
        found, below = {}, [self.window.list]
        while below:
            widget = below.pop()
            below += widget.winfo_children()
            if isinstance(widget, tk.Label) and widget.cget("text"):
                found[str(widget.cget("text"))] = widget
        return found

    def colours(self, text):
        widget = self.labels()[text]
        return widget["fg"], widget["bg"]

    def test_a_woken_off_row_is_grey_with_its_wakes_in_amber(self):
        self.draw(lead(state="off", warm=False, reason="off", next_ping=None, woken_off={"count": 8, "usd": 14.2},
                       changed={"what": "set off", "by": "Eve", "at": at("20:00")}))
        self.assertEqual(self.colours("off, by Eve, 2 Dec")[0], tray.MUTED)
        self.assertEqual(self.colours("woken 8 times in 24 h, $14")[0], tray.WARN)
        self.assertEqual(str(self.labels()["woken 8 times in 24 h, $14"]["font"]), str(tk.Label(self.root, font=self.window.font(13, True))["font"]))

    def paused(self, question, proofs=None, **more):
        """A parked row whose goal is paused for Eve."""
        asks = {**goal(), "proofs": proofs, "paused": {"text": question, "at": at("22:00")}}
        return lead(state="needs_owner", warm=False, reason="parked", next_ping=None, goal=asks, **more)

    def sentence(self):
        """The sentence's labels as (words, x, end of the words), from left to right."""
        found = []
        for words, widget in self.labels().items():
            if int(widget.place_info().get("y", 0)) == self.window.px(28):
                x = int(widget.place_info()["x"])
                found.append((words, x, x + self.measured(widget["font"]).measure(words)))
        return sorted(found, key=lambda label: label[1])

    def test_a_red_row_leaves_parts_out_for_its_wakes_and_nothing_overlaps_at_any_scale(self):
        proofs, long = {"marked": 2, "total": 5, "open": [3, 4, 5]}, "pick which of the three sign-in pages we ship"
        eight, many = {"count": 8, "usd": 14.2}, {"count": 118, "usd": 1400}
        all_of_it = dict(proofs=proofs, no_tab=True, harness_goal=True)
        woken, most = "woken 8 times in 24 h, $14", "woken 118 times in 24 h, $1400"
        off = lead(state="off", warm=False, reason="off", next_ping=None, woken_off=eight,
                   changed={"what": "set off", "by": "a very long name " * 9, "at": at("20:00")})
        for scale in (1, 1.25, 1.5):
            self.root.tk.call("tk", "scaling", scale * 96 / 72)
            self.window = tray.Window(self.root, self.model)
            self.assertAlmostEqual(self.window.scale, scale, 2)
            for row, words in (
                    (self.paused("a yes", woken_off=eight), ["needs you:", "a yes", "parked, goal open", woken]),
                    (self.paused("a yes", proofs, woken_off=eight),
                     ["needs you:", "a yes", "parked, goal open", woken]),
                    (self.paused(long, **all_of_it, woken_off=eight), ["no tab", "needs you:", "pick", woken]),
                    (self.paused(long, **all_of_it, woken_off=many), ["no tab", "needs you:", "pick", most]),
                    (off, ["off, by a very", woken])):
                with self.subTest(scale=scale, words=words):
                    self.draw(row)
                    line = self.sentence()
                    self.assertEqual(len(line), len(words), line)
                    for (text, x, end), start, after in zip(line, words, line[1:] + [("", self.window.px(590), 0)]):
                        whole = start not in ("pick", "off, by a very")
                        self.assertTrue(text == start if whole else text.startswith(start) and text.endswith("…"), text)
                        self.assertLessEqual(end, after[1], line)
                        if start == "pick":
                            self.assertGreaterEqual(after[1] - x, self.window.px(60))
                    if words[0] != "off, by a very":
                        self.assertEqual(self.colours(words[-1])[0], "#FFFFFF")

    def test_a_red_row_gives_up_only_what_it_must_with_and_without_wakes(self):
        proofs = {"marked": 2, "total": 5, "open": [3, 4, 5]}
        self.draw(self.paused("a yes", proofs, harness_goal=True, woken_off={"count": 8, "usd": 14.2}))
        self.assertEqual([words for words, _, _ in self.sentence()],
                         ["needs you:", "a yes", "harness goal:", "active", "woken 8 times in 24 h, $14"])
        row = self.paused("a yes", proofs, no_tab=True, harness_goal=True)
        self.draw(row)
        before = self.sentence()
        self.assertEqual([words for words, _, _ in before],
                         ["no tab", "needs you:", "a yes", "parked, goal open", "harness goal:", "active"])
        self.draw({**row, "woken_off": {"count": 0, "usd": 0}})
        self.assertEqual(self.sentence(), before)
        self.draw(self.paused("a yes", proofs))
        self.assertEqual([words for words, _, _ in self.sentence()],
                         ["needs you:", "a yes", "parked, goal open, 2 of 5 proofs marked"])

    def test_the_needs_you_row_is_dark_red_and_the_stuck_row_amber(self):
        asks, waits = goal(15, "needs_owner", "a yes"), goal(15, "waiting", "a file")
        self.draw(lead("asks", state="needs_owner", goal=asks), lead("stalls", state="stuck", stuck=True, goal=waits),
                  lead("fine"))
        self.assertEqual(self.colours("asks"), ("#FFFFFF", "#8F2711"))
        self.assertEqual(self.colours("a yes"), ("#FFFFFF", "#8F2711"))
        self.assertEqual(self.colours("stalls"), ("#1B1D22", "#F9D47C"))
        self.assertEqual(self.colours("waiting: a file"), ("#1B1D22", "#F9D47C"))
        self.assertEqual(self.colours("fine"), ("#1B1D22", "#FFFFFF"))

    def test_amber_words_and_quiet_rows(self):
        self.draw(lead("busy", state="working", reason="busy", next_ping=None, busy_min=200, no_tab=True),
                  lead("off", state="off", warm=False, reason="off", next_ping=None))
        for text in ("busy 3 h", "no tab"):
            self.assertEqual(self.colours(text)[0], "#8A5000", text)
        self.assertEqual(self.colours("off")[0], tray.MUTED)

    def test_the_sizes_look(self):
        self.draw(lead("a", context=212_000), lead("b", context=392_000), lead("c", context=456_000))
        found = self.labels()
        self.assertEqual((found["212k"]["fg"], str(found["212k"]["image"])), ("#1B1D22", ""))
        self.assertEqual(found["392k"]["fg"], "#8A5000")
        self.assertEqual(found["456k"]["fg"], "#FFFFFF")
        self.assertTrue(str(found["392k"]["image"]) and str(found["456k"]["image"]))

    def test_a_long_reply_is_cut_and_its_since_kept(self):
        words = "pick which of the three sign-in pages we should ship to the first users this week and tell the team"
        self.draw(lead("a", state="needs_owner", goal=goal(15, "needs_owner", words)))
        found = self.labels()
        cut = next(text for text in found if text.startswith("pick which"))
        self.assertTrue(cut.endswith("…") and len(cut) < len(words), cut)
        since = found["since 2:26 pm"]
        font = self.measured(found[cut].cget("font"))
        end = int(found[cut].place_info()["x"]) + font.measure(cut)
        self.assertLessEqual(end, int(since.place_info()["x"]))
        small = self.measured(since.cget("font"))
        self.assertLessEqual(int(since.place_info()["x"]) + small.measure("since 2:26 pm"), self.window.px(590))

    def test_the_strips_name_the_machines(self):
        self.draw(lead("a"), desktop=[lead("b")])
        self.assertIn("Laptop", self.labels())
        self.assertIn("Desktop", self.labels())
        self.desktop.broken = True
        self.loaded()
        self.assertEqual(self.labels()["Desktop, not reached since 11:10 pm"]["fg"], tray.WARN)
        self.assertIn(("desktop", "id-b"), self.window.switches)
        self.desktop.broken = False
        self.loaded()
        self.assertEqual(self.labels()["Desktop"]["fg"], tray.MUTED)
        self.model = self.window.model = tray.Model({"laptop": self.laptop}, now=lambda: NOW, pool=test_tray.Manual)
        self.loaded()
        self.assertNotIn("Laptop", self.labels())

    def test_the_flag_button_opens_the_menu_and_the_menu_sets_the_pace(self):
        self.draw(lead("a"), desktop=[lead("d", goal=goal(15))])
        self.assertEqual(list(self.window.flags), [("desktop", "id-d")])
        button = self.window.flags[("desktop", "id-d")]
        words = [button.itemcget(item, "text") for item in button.find_all() if button.type(item) == "text"]
        self.assertEqual(words, ["15 min"])
        with mock.patch.object(tk.Menu, "tk_popup") as popup:
            self.press(button)
        popup.assert_called_once()
        menu = self.window.pace_menu
        self.assertEqual([menu.entrycget(i, "label") for i in (0, 1, 2, 4)],
                         ["Goal ping when quiet for", "15 minutes", "30 minutes", "No goal pings (keep the goal)"])
        self.assertEqual(menu.entrycget(0, "state"), "disabled")          # a line that says what the choices are
        self.assertEqual(self.window.pace.get(), "15")
        menu.invoke(2)
        self.settle()
        self.assertEqual(self.desktop.calls, [("pace", "id-d", "30")])

    def test_the_flag_button_takes_the_accent_edge_under_the_pointer(self):
        self.draw(lead("a", goal=goal(15)))
        button = self.window.flags[("laptop", "id-a")]
        box = button.find_all()[0]
        rest = button.itemcget(box, "image")
        button.event_generate("<Enter>")
        over = button.itemcget(box, "image")
        button.event_generate("<Leave>")
        self.assertNotEqual(over, rest)
        self.assertEqual(button.itemcget(box, "image"), rest)

    def test_a_parked_row_says_that_it_handed_off(self):
        changed = {"what": "park", "by": "session id-a", "at": at("13:05")}
        row = {**lead("a", warm=False, reason="parked", state="parked", changed=changed), "parked_why": "handed off"}
        drawn = tray.drawn(row, "laptop", NOW, SIZES, False, True)
        self.assertEqual(said(drawn), [("moon", "", "parked, handed off")])

    def test_a_row_that_gets_no_goal_ping_has_no_filled_flag(self):
        for name, more in (("off", dict(state="off", warm=False, reason="off", next_ping=None)),
                           ("parked", dict(state="parked", warm=False, reason="parked", next_ping=None)),
                           ("stuck and off", dict(state="off", warm=False, stuck=True, next_ping=None)),
                           ("stuck and parked", dict(state="parked", warm=False, stuck=True, next_ping=None))):
            with self.subTest(name):
                row = {**lead(goal=goal(15)), **more}
                flag = tray.drawn(row, "laptop", NOW, SIZES, False, True)["flag"]
                self.assertEqual((flag["look"], flag["words"]), ("held", "15 min"))

    def test_the_question_stays_readable_beside_the_size(self):
        asks = goal(15, "needs_owner", "pick which of the three sign-in pages we ship", "14:26")
        stalls = goal(15, "waiting", "the three sign-in pages to be picked by someone", "14:26")
        for state, more in (("needs_owner", dict(goal=asks, context=456_000, no_tab=True)),
                            ("needs_owner", dict(goal=asks, context=392_000, handoff={"told_at": at("15:02")})),
                            ("stuck", dict(goal=stalls, context=456_000, stuck=True))):
            with self.subTest(state, context=more["context"]):
                self.draw(lead("a", state=state, **more))
                found = self.labels()
                self.assertFalse([text for text in found if "compact" in text])
                words = next(widget for text, widget in found.items() if text.startswith(("pick", "waiting: the")))
                self.assertGreaterEqual(len(words.cget("text")), 25, words.cget("text"))
                size = found[f"{more['context'] // 1000}k"]
                self.assertTrue(str(size["image"]))                      # the size box says it
                since = found["since 2:26 pm"]
                self.assertLessEqual(int(since.place_info()["x"]) + since.winfo_reqwidth(), self.window.px(592))

    def test_on_the_dark_red_row_the_switch_is_white_and_so_is_the_edge_of_the_full_box(self):
        asks = goal(15, "needs_owner", "a yes")
        self.draw(lead("asks", state="needs_owner", goal=asks, context=456_000), lead("fine"))
        def track(session):                      # a pixel of the switch's track, left of its knob
            image = str(self.window.switches[("laptop", session)].cget("image"))
            return self.root.tk.call(image, "get", self.window.px(10), self.window.px(10))
        self.assertEqual(track("id-asks"), (255, 255, 255))
        self.assertNotEqual(track("id-fine"), (255, 255, 255))
        pills = {key[2:4] for key in self.window.images if key[0] == "pill"}
        self.assertEqual(pills, {(tray.WARN, tray.CARD)})

    def test_a_stopped_flag_has_its_own_edge(self):
        self.draw(lead("a", goal=goal(15), stuck=True), lead("b", goal=goal(15)))
        edges = {key[1] for key in self.window.images if key[0] == "flag"}
        self.assertEqual(edges, {tray.WARN, tray.EDGE})
        self.window.images.clear()
        self.window.shown = None
        self.draw(lead("a", state="stuck", goal=goal(15), stuck=True))
        self.assertEqual({key[1] for key in self.window.images if key[0] == "flag"}, {tray.CARD})

    def test_the_focus_comes_back_to_a_flag_after_a_redraw_and_an_unreachable_one_takes_none(self):
        self.draw(lead("a", goal=goal(15)))
        old = self.window.flags[("laptop", "id-a")]
        self.laptop.rows = [lead("a", goal=goal(30))]
        self.model.refresh()
        self.settle()
        # the focus is only played: a test takes none from whoever works at this screen
        with mock.patch.object(self.root, "focus_get", return_value=old), \
                mock.patch.object(tk.Misc, "focus_set", autospec=True) as focus:
            self.window.render()
        button = self.window.flags[("laptop", "id-a")]
        self.assertIsNot(button, old)
        self.assertEqual([call.args[0] for call in focus.call_args_list], [button])
        self.laptop.broken = True
        self.model.refresh()
        self.settle()
        self.model.now = lambda: NOW + timedelta(minutes=11)
        self.model.refresh()
        self.settle()
        self.window.render()
        self.assertEqual(self.window.flags, {})

    def test_a_pace_on_its_way_shows_on_the_flag(self):
        self.draw(lead("a", goal=goal(15)))
        self.model.set_pace("laptop", "id-a", "30")
        self.assertEqual(self.model.view()["rows"][0]["flag"]["words"], "30 min")

    def test_two_rows_of_one_folder_keep_the_folders_name_whole(self):
        long = "cloudpainter"
        self.draw({**lead("a", project=long), "name": "one with a long session name and no time"},
                  {**lead("b", project=long), "name": "another one like it"})
        self.assertEqual(len([w for w in self.every_label() if w.cget("text") == long]), 2)

    LEADS = "marketwatch_SGT1512261650", "marketwatch_SGT0412262022"

    def leads(self, *names, **more):
        return [{**lead(name, project="marketwatch"), **more} for name in names or self.LEADS]

    def names_at(self):
        """Where the names stand beside the column Goal: further right where another font than Windows' needs it."""
        return tray.NAME_X + self.window.places(self.window.shown["rows"])["names"]

    def model_at(self):
        """Where the column `Model` stands: 244, and further right where another font needs the room for the names."""
        return tray.MODEL_X + self.window.places(self.window.shown["rows"], self.window.shown["goal_column"])["model"]

    def model_ends(self, session):
        """In pixels where a row's model must have ended: with another font at the row's context."""
        if self.window.designed:
            return self.window.px(330)
        after = self.line(session, self.model_at() + 1, 600)
        return int(after[0].place_info()["x"])

    def line(self, session, start=84, end=None, machine="laptop"):
        """The labels of the line with a session's name, from the left, up to the column `Model`."""
        end = self.model_at() if end is None else end
        frame = self.window.switches[(machine, session)].master
        found = [w for w in frame.winfo_children() if isinstance(w, tk.Label) and w.cget("text")
                 and self.window.px(start) <= int(w.place_info()["x"]) < self.window.px(end)
                 and int(w.place_info()["y"]) < self.window.px(20)]
        return sorted(found, key=lambda w: int(w.place_info()["x"]))

    def column(self, session, machine="laptop"):
        """The words in a row's column `Model`; its label starts at the column."""
        found = self.line(session, self.model_at(), self.model_at() + 1, machine)
        for label in found:
            self.assertEqual(int(label.place_info()["x"]), self.window.px(self.model_at()))
        return [str(w.cget("text")) for w in found]

    def words(self, session):
        return [str(w.cget("text")) for w in self.line(session)]

    def test_a_row_shows_its_model_and_no_longer_1_h(self):
        self.draw(lead("a", model=OPUS))
        self.assertEqual((self.words("id-a"), self.column("id-a")), (["a"], ["Opus 5.6"]))
        label = self.labels()["Opus 5.6"]
        self.assertEqual((label["fg"], str(label["font"])),
                         (tray.MUTED, str(tk.Label(self.root, font=self.window.font(12))["font"])))
        self.assertNotIn("1 h", self.labels())

    def test_a_model_that_is_not_approved_is_amber_and_white_on_the_red_row(self):
        wrong = {"model": "claude-fable-5-2", "model_ok": False}
        asks = goal(15, "needs_owner", "a yes")
        semi = str(tk.Label(self.root, font=self.window.font(12, True))["font"])
        for more, colour in (({}, tray.WARN), ({"state": "needs_owner", "goal": asks}, "#FFFFFF"),
                             ({"state": "off", "warm": False, "reason": "off", "next_ping": None}, tray.WARN)):
            self.draw(lead("a", **wrong, **more))
            label = self.labels()["Fable 5.2"]
            self.assertEqual((label["fg"], str(label["font"])), (colour, semi), more)

    def test_the_flag_of_a_goal_on_the_5_minute_cache_is_hollow_as_no_goal_ping_goes(self):
        looks = lambda **more: (lambda flag: (flag["look"], flag["words"]))(tray.flag(lead(cache="5m", **more), "idle"))      # noqa: E731
        for never in ({"reason": "5-minute cache"}, {"reason": "busy", "never_pinged": True}):
            self.assertEqual(looks(goal=goal(15), **never), ("held", "15 min"), never)
            self.assertEqual(looks(goal=goal(None), **never), ("off", "No goal pings"), never)
        self.assertEqual(looks(goal=goal(15)), ("on", "15 min"))              # an older machine pings it

    def test_the_5_minutes_stand_right_of_the_name(self):
        self.draw(lead("a", model=OPUS, cache="5m"), lead("b" * 40, model=OPUS, cache="5m"),
                  lead("c", model=None, cache="5m"))
        self.assertEqual((self.words("id-a"), self.column("id-a")), (["a", "5 min"], ["Opus 5.6"]))
        self.assertEqual(self.words("id-" + "b" * 40)[1:], ["5 min"])
        self.assertEqual((self.words("id-c"), self.column("id-c")), (["c", "5 min"], []))

    def test_a_model_without_a_short_form(self):
        for model, words in ((OPUS, "Opus 5.6"), ("claude-haiku-4-5-20251001", "haiku-4-5-20251001"),
                             ("claude-opus-4-20250514", "opus-4-20250514"), ("gpt-5.5", "gpt-5.5"),
                             (OPUS + "\n", "opus-5-6\n"), (None, ""), ("", "")):
            self.assertEqual(tray.model_text(model), words)
        self.draw(lead("a", model="claude-haiku-4-5-20251001"))
        self.assertRegex(self.column("id-a")[0], "^haiku-4-.*\u2026$")

    def test_a_listing_without_the_new_keys_draws_no_model(self):
        self.draw(lead("a"), {**test_tray.row("b"), "cache": "1h"})
        self.assertEqual((self.words("id-a"), self.words("id-b")), (["a"], ["b"]))
        self.assertEqual((self.column("id-a"), self.column("id-b")), ([], []))

    def test_two_leads_of_one_folder_keep_their_start_times_and_models_whole(self):
        early = "marketwatch_SGT1512261250"
        for more, tail, model in (({"model": OPUS}, [], ["Opus 5.6"]), ({"model": OPUS, "cache": "5m"}, ["5 min"], ["Opus 5.6"]),
                                  ({"model": SONNET, "model_ok": False, "cache": "5m"}, ["5 min"], ["Sonnet 5.6"]),
                                  ({"model": None, "cache": "5m"}, ["5 min"], [])):
            for names, times in ((self.LEADS, ("4:50 pm", "8:22 pm")),
                                 ((early, self.LEADS[1]), ("12:50 pm", "8:22 pm"))):
                self.draw(*self.leads(*names, **more))
                for name, time in zip(names, times):
                    words = self.words("id-" + name)
                    self.assertEqual((words[1:], self.column("id-" + name)), ([time, *tail], model))
                    if tail:                             # beside `5 min` too there is no room for all of the name
                        self.assertTrue(words[0].startswith("m") and words[0].endswith("\u2026"), words)
                    else:
                        self.assertEqual(words[0], "marketwatch")

    def test_nothing_on_the_name_line_overlaps_at_any_scale(self):
        wrong = {"model": SONNET, "model_ok": False}
        long, haiku, odd = "a long name " * 4, "claude-haiku-4-5-20251001", "claude-" + "m" * 30 + "-5-6"
        early = "marketwatch_SGT1512261250"
        cases = [[lead(long, model=model, cache=cache)] for model in (OPUS, haiku, odd, None) for cache in ("1h", "5m")]
        cases += [[lead(long, **wrong, cache=cache)] for cache in ("1h", "5m")]
        cases += [self.leads(early, self.LEADS[1], **more, cache=cache) for cache in ("1h", "5m")
                  for more in ({"model": OPUS}, wrong, {"model": haiku}, {"model": None})]
        cases += [self.leads("one with a long session name", "another one like it", **more, cache="5m")
                  for more in ({"model": OPUS}, wrong, {"model": haiku})]
        for scale in (1, 1.25, 1.5):
            for child in self.root.winfo_children():
                child.destroy()
            self.root.tk.call("tk", "scaling", scale * 96 / 72)
            self.window = tray.Window(self.root, self.model)
            self.assertAlmostEqual(self.window.scale, scale, 2)
            bold = str(tk.Label(self.root, font=self.window.font(14, True))["font"])
            for rows in cases:
                self.draw(*rows)
                for row in rows:
                    line = self.line(row["sessionId"])
                    self.assertTrue(line)
                    starts = [int(w.place_info()["x"]) for w in line[1:]] + [self.window.px(self.model_at())]
                    model = self.line(row["sessionId"], self.model_at(), self.model_at() + 1)
                    self.assertEqual(len(model), bool(row["model"]))
                    for label, after in zip(line + model, starts + [self.model_ends(row["sessionId"])]):
                        text = label.cget("text")
                        size = self.measured(label.cget("font")).measure(text)
                        if str(label.cget("font")) == bold:       # the name: measured as the window does
                            size = self.window.measure(self.window.font(140, True)).measure(text) / 10
                        else:
                            self.assertGreaterEqual(int(label.place_info()["width"]), size, (scale, text))
                        self.assertLess(int(label.place_info()["x"]) + size, after,
                                        (scale, self.words(row["sessionId"])))

    # ---- a helper under its lead ----

    LEAD, STEWARD = LEADS[0], "marketwatch_steward_SGT1512261650"

    def at_scale(self, scale):
        for child in self.root.winfo_children():
            child.destroy()
        self.root.tk.call("tk", "scaling", scale * 96 / 72)
        self.window = self.tray.window = tray.Window(self.root, self.model)
        self.assertAlmostEqual(self.window.scale, scale, 2)

    def frame(self, session):
        return self.window.switches[("laptop", "id-" + session)].master

    def edges(self, session):
        """The line to the lead, as (x, y, width, height) of its pieces."""
        return [tuple(int(w.place_info()[side]) for side in ("x", "y", "width", "height"))
                for w in self.frame(session).winfo_children() if type(w) is tk.Frame and w["bg"] == tray.EDGE]

    def under(self, session):
        """The labels of the sentence under a session's name, from the left, its icons left out."""
        return sorted((w for w in self.frame(session).winfo_children() if isinstance(w, tk.Label) and w.cget("text")
                       and int(w.place_info()["y"]) == self.window.px(28)), key=lambda w: int(w.place_info()["x"]))

    def fits(self, session):
        """No text of the row's two lines reaches into the next one or past the line's end."""
        for line, end in ((self.line("id-" + session), self.window.px(self.model_at())),
                          (self.line("id-" + session, self.model_at(), self.model_at() + 1), self.model_ends("id-" + session)),
                          (self.under(session), self.window.px(590))):
            starts = [int(w.place_info()["x"]) for w in line[1:]] + [end]
            for label, after in zip(line, starts):
                text, font = label.cget("text"), str(label.cget("font"))
                size = self.measured(font).measure(text)
                if font == str(tk.Label(self.root, font=self.window.font(14, True))["font"]):
                    size = self.window.measure(self.window.font(140, True)).measure(text) / 10
                else:
                    self.assertGreaterEqual(int(label.place_info()["width"]), size, (self.window.scale, text))
                self.assertLessEqual(int(label.place_info()["x"]) + size, after, (self.window.scale, text))

    def test_a_helper_is_indented_under_its_lead_with_a_line(self):
        audit = "marketwatch_audit_SGT1512261650"
        self.draw(helper(self.STEWARD, no_tab=True), lead("atlas-press"), *self.leads(self.LEAD, no_tab=True), helper(audit))
        self.assertEqual([key[1] for key in self.window.switches],
                         ["id-atlas-press", "id-" + self.LEAD, "id-" + audit, "id-" + self.STEWARD])
        px = self.window.px
        for session, words, x in ((self.LEAD, "marketwatch", 84), (self.STEWARD, "steward", 104), (audit, "audit", 104)):
            self.assertEqual(self.words("id-" + session), [words])
            self.assertEqual(int(self.line("id-" + session)[0].place_info()["x"]), px(x))
            if session != audit:
                icon = next(w for w in self.frame(session).winfo_children() if isinstance(w, tk.Label)
                            and w.cget("image") and int(w.place_info()["y"]) > px(28))
                self.assertEqual(int(icon.place_info()["x"]), px(x))
            pieces = self.edges(session)
            self.assertEqual(len(pieces), 0 if x == 84 else 2)
            if pieces:
                (down, top, _, tall), (across, y, wide, _) = pieces
                self.assertEqual((down, top, across, tall), (px(90), 0, px(90), y))
                self.assertTrue(px(74) < down and across + wide < px(104))

    def test_a_helper_without_its_lead_stands_at_the_left_without_a_line(self):
        self.draw(helper(self.STEWARD), desktop=self.leads(self.LEAD))
        self.assertEqual((self.words("id-" + self.STEWARD), self.edges(self.STEWARD)), (["marketwatch"], []))
        self.assertEqual(int(self.line("id-" + self.STEWARD)[0].place_info()["x"]), self.window.px(84))

    def test_a_helpers_switch_goal_and_focus_are_its_own_and_it_counts(self):
        rows = [helper(self.STEWARD, goal=goal(15)), *self.leads(self.LEAD, goal=goal(15))]
        self.draw(*rows)
        self.assertEqual(self.model.view()["title"], "2 of 2 warm")
        key = ("laptop", "id-" + self.STEWARD)
        with mock.patch.object(tk.Menu, "tk_popup") as popup:
            self.press(self.window.flags[key])
        popup.assert_called_once()
        self.window.pace_menu.invoke(2)
        self.settle()
        self.assertEqual(self.laptop.calls, [("pace", key[1], "30")])
        self.laptop.calls.clear()
        self.press(self.window.switches[key])
        self.settle()
        self.assertEqual(self.laptop.calls, [("set", key[1], False)])
        self.window.render()
        self.assertEqual(self.model.view()["title"], "1 of 2 warm")
        for kind in ("switches", "flags"):
            old = getattr(self.window, kind)[key]
            self.window.shown = None
            with mock.patch.object(self.root, "focus_get", return_value=old), \
                    mock.patch.object(tk.Misc, "focus_set", autospec=True) as focus:
                self.window.render()
            self.assertEqual([call.args[0] for call in focus.call_args_list], [getattr(self.window, kind)[key]])

    def test_helpers_of_one_name_show_their_times_and_models_whole_at_any_scale(self):
        later, early = "marketwatch_steward_SGT2811261605", "marketwatch_steward_SGT1512261250"
        wrong = {"model": SONNET, "model_ok": False}
        off = dict(state="off", warm=False, reason="off", next_ping=None, woken_off={"count": 8, "usd": 14.2})
        for scale in (1, 1.25, 1.5):
            self.at_scale(scale)
            for more, tail in (({}, []), ({"model": OPUS, "cache": "5m"}, ["Opus 5.6"]),
                               ({**wrong, "cache": "5m"}, ["Sonnet 5.6"]), (wrong, ["Sonnet 5.6"]),
                               ({**off, **wrong}, ["Sonnet 5.6"])):
                minutes = ["5 min"] if more.get("cache") else []
                for first, time in ((self.STEWARD, "4:50 pm"), (early, "12:50 pm")):
                    self.draw(*self.leads(self.LEAD), helper(first, **more), helper(later, **more))
                    for session, start in ((first, time), (later, "4:05 pm")):
                        words = self.words("id-" + session)
                        self.assertEqual((words[1:], self.column("id-" + session)), ([start, *minutes], tail))
                        self.assertEqual(len(self.edges(session)), 2)
                        self.fits(session)
            self.draw(*self.leads(self.LEAD), helper(self.STEWARD, model=OPUS, cache="5m"))
            words = self.words("id-" + self.STEWARD)
            self.assertEqual((words, self.column("id-" + self.STEWARD)), (["steward", "5 min"], ["Opus 5.6"]))
            self.fits(self.STEWARD)

    def test_a_helpers_red_row_keeps_its_question_and_its_wakes_at_any_scale(self):
        proofs, long = {"marked": 2, "total": 5, "open": [3, 4, 5]}, "pick which of the three sign-in pages we ship"
        for scale in (1, 1.25, 1.5):
            self.at_scale(scale)
            for woken, words in (({"count": 8, "usd": 14.2}, "woken 8 times in 24 h, $14"),
                                 ({"count": 118, "usd": 1400}, "woken 118 times in 24 h, $1400")):
                asks = self.paused(long, proofs, no_tab=True, harness_goal=True, woken_off=woken)
                self.draw(*self.leads(self.LEAD), {**helper(self.STEWARD), **{key: asks[key] for key in (
                    "state", "warm", "reason", "next_ping", "goal", "no_tab", "harness_goal", "woken_off")}})
                line = self.under(self.STEWARD)
                question = next(w for w in line if w.cget("text").startswith("pick"))
                self.assertGreaterEqual(int(line[-1].place_info()["x"]) - int(question.place_info()["x"]),
                                        self.window.px(60))
                self.assertEqual(line[-1].cget("text"), words)
                self.fits(self.STEWARD)

    def test_the_rows_own_words_keep_their_room_beside_every_other_part_at_any_scale(self):
        proofs, long = {"marked": 2, "total": 5, "open": [3, 4, 5]}, "pick which of the three sign-in pages we ship"
        asks = {**goal(), "paused": {"text": long, "at": at("22:00")}}
        parked = dict(state="needs_owner", warm=False, reason="parked", next_ping=None)
        busy = dict(state="working", reason="busy", next_ping=None, goal={**goal(), "proofs": proofs})
        waits = dict(state="waiting", wait=wait(until=at("09:00", 3)), goal={**goal(), "proofs": proofs})
        told = dict(context=392_000, handoff={"told_at": at("15:02"), "reminded_at": None})
        cases = [("pick", {**parked, "goal": {**asks, "proofs": proofs}}), ("pick", {**parked, "goal": asks}),
                 ("pick", dict(state="needs_owner", goal={**asks, "proofs": proofs})),
                 ("pick", dict(state="needs_owner", goal=goal(15, "needs_owner", long))),
                 ("waiting", dict(state="stuck", stuck=True, goal=goal(15, "waiting", long))),
                 ("waiting", {**dict(state="waiting", goal=goal(15, "waiting", long)), **told}),
                 ("working", busy), ("working", {**busy, **told}), ("waits", waits), ("waits", {**waits, **told}),
                 ("off, by", dict(state="off", warm=False, reason="off", next_ping=None,
                                  changed={"what": "set off", "by": "a very long name " * 9, "at": at("20:00")}))]
        besides = {}, {"no_tab": True}, {"harness_goal": True}, {"no_tab": True, "harness_goal": True}
        starts, rows = {}, []
        for start, more in cases:                    # each on a lead's row and on its helper's
            for beside in besides:
                first = f"lead_{len(rows)}"
                rows += [*self.leads(first, **more, **beside), helper(f"helper_{len(rows)}", to=first, **more, **beside)]
                starts.update({row["name"]: start for row in rows[-2:]})
        for scale in (1, 1.25, 1.5):
            self.at_scale(scale)
            self.draw(*rows)
            for session, start in starts.items():
                line = self.under(session)
                said = [w.cget("text") for w in line]
                with self.subTest(scale=scale, session=session, said=said):
                    at_x = [int(w.place_info()["x"]) for w in line] + [self.window.px(590)]
                    index = next((i for i, words in enumerate(said) if words.startswith(start[:3])), None)
                    self.assertIsNotNone(index)
                    self.assertGreaterEqual(at_x[index + 1] - at_x[index], self.window.px(60))
                    self.fits(session)

    def test_the_whole_sample_at_any_scale_and_from_an_older_copy(self):
        off = lead("atlas-press", model=OPUS, state="off", warm=False, reason="off", next_ping=None,
                   changed={"what": "set off", "by": "Eve", "at": at("20:00")}, woken_off={"count": 8, "usd": 14.2})
        steward = helper(self.STEWARD, model="claude-fable-5-2", model_ok=False, no_tab=True)
        rows = [off, steward, *self.leads(self.LEAD, model=OPUS)]
        old = [{key: value for key, value in row.items() if key not in ("model", "model_ok", "folder_lead", "woken_off")}
               for row in rows]
        for scale in (1, 1.25, 1.5):
            self.at_scale(scale)
            self.draw(*rows)
            self.assertEqual([self.words(key[1]) + self.column(key[1]) for key in self.window.switches],
                             [["atlas-press", "Opus 5.6"], ["marketwatch", "Opus 5.6"], ["steward", "Fable 5.2"]])
            self.assertEqual(self.colours("Fable 5.2")[0], tray.WARN)
            self.assertEqual([w.cget("text") for w in self.under("atlas-press")],
                             ["off, by Eve, 2 Dec", "woken 8 times in 24 h, $14"])
            for session in ("atlas-press", self.LEAD, self.STEWARD):
                self.fits(session)
            self.draw(*old)
            self.assertEqual([self.words(key[1]) for key in self.window.switches],
                             [["atlas-press"], ["marketwatch", "4:50 pm"], ["marketwatch", "4:50 pm"]])
            self.assertEqual(self.edges(self.STEWARD), [])

    def test_the_models_stand_under_their_head_and_the_longest_name_whole_at_any_scale(self):
        longest = "schoolgardencalendar"
        for scale in (1, 1.25, 1.5):
            self.at_scale(scale)
            for more, words in (({"model": OPUS}, "Opus 5.6"), ({"model": SONNET, "model_ok": False}, "Sonnet 5.6")):
                self.draw(lead(longest, **more), *self.leads(self.LEAD, **more), helper(self.STEWARD, **more),
                          desktop=[lead("far", **more)])
                self.assertEqual(self.words("id-" + longest), [longest])
                for session in (longest, self.LEAD, self.STEWARD):
                    self.assertEqual(self.column("id-" + session), [words])
                    self.fits(session)
                self.assertEqual(self.column("id-far", "desktop"), [words])
            heads = {w.cget("text"): w for strip in self.window.top.winfo_children() for w in strip.winfo_children()
                     if isinstance(w, tk.Label)}
            self.assertEqual(int(heads["Model"].place_info()["x"]), self.window.px(self.model_at()))
            row = {w.cget("text"): w for w in self.frame(longest).winfo_children() if isinstance(w, tk.Label)}
            for head, under in (("Context", "188k"), ("Idle", "9 min"), ("Next ping", "11:34 pm")):      # right-aligned
                ends = [int(w.place_info()["x"]) + int(w.place_info()["width"]) for w in (heads[head], row[under])]
                self.assertAlmostEqual(*ends, delta=1, msg=(scale, head))

    def test_the_name_of_a_session_has_the_room_the_folders_leaves(self):
        self.draw({**lead("a", project="web"), "name": "the first session"}, {**lead("b", project="web"), "name": "b"})
        self.assertEqual(self.words("id-a"), ["web", "the first session"])

    def test_a_name_has_a_few_pixels_to_spare(self):
        self.draw(lead("domainhandler"))
        label = self.labels()["domainhandler"]
        big = self.window.measure(self.window.font(140, True))             # as the window measures it
        self.assertGreaterEqual(int(label.place_info()["width"]), big.measure("domainhandler") / 10 + 4)

    # ---- the column Goal ----

    HEAD = ["Session", "Model", "Context", "Idle", "Next ping", "Warm"]

    def tools_off(self, *machines):
        """What the program lists while the tools for leads are off."""
        for machine in machines:
            machine.sizes, machine.more = None, {"lead_tools": False, "context_sizes": None}

    def alone(self):
        self.model = self.tray.model = self.window.model = tray.Model({"laptop": self.laptop}, now=lambda: NOW,
                                                                      pool=test_tray.Manual)

    def head(self):
        """The words of the head with where each starts, at 96 dpi."""
        strips = [strip.winfo_children() for strip in self.window.top.winfo_children()]
        found = next(labels for labels in strips if "Session" in [w.cget("text") for w in labels if isinstance(w, tk.Label)])
        return {w.cget("text"): round(int(w.place_info()["x"]) / self.window.scale) for w in found}

    def starts(self, session, machine="laptop"):
        """Where a row's name and its sentence start."""
        labels = [w for w in self.window.switches[(machine, "id-" + session)].master.winfo_children()
                  if isinstance(w, tk.Label) and (w.cget("text") or w.cget("image"))]
        lines = [[int(w.place_info()["x"]) for w in labels if (int(w.place_info()["y"]) >= self.window.px(28)) == below]
                 for below in (False, True)]
        return [round(min(line) / self.window.scale) for line in lines if line]

    def test_with_the_lead_tools_off_there_is_no_goal_column_and_the_names_stand_in_its_place(self):
        self.alone()
        for scale in (1, 1.25, 1.5):
            self.at_scale(scale)
            self.tools_off(self.laptop)
            self.draw(lead("a", no_tab=True, context=390_000), lead("b", context=460_000))
            self.assertEqual(list(self.head()), self.HEAD)
            self.assertEqual((self.head()["Session"], self.starts("a"), self.starts("b")), (12, [12, 12], [12]))
            self.assertEqual((self.window.flags, str(self.labels()["390k"]["image"])), ({}, ""))
            self.assertNotIn("compact now", self.labels())
            without = self.head()
            self.laptop.sizes, self.laptop.more = SIZES, {}              # switched on, or a copy from before the setting
            self.draw(lead("a", no_tab=True, goal=goal(15)), lead("b", context=460_000))
            self.assertEqual(self.head(), {"Goal": 12, **without, "Session": self.names_at()})
            self.assertEqual((self.starts("a"), self.starts("b")), ([self.names_at()] * 2, [self.names_at()] * 2))
            self.assertEqual(list(self.window.flags), [("laptop", "id-a")])

    def test_one_machine_with_the_lead_tools_on_keeps_the_goal_column_for_both_also_when_it_fails(self):
        self.tools_off(self.laptop)
        self.draw(lead("a"), desktop=[lead("d", goal=goal(15))])
        for broken in (False, True):
            self.desktop.broken = broken
            self.loaded()
            self.assertEqual((self.head()["Goal"], self.head()["Session"]), (12, self.names_at()))
            self.assertEqual((self.starts("a"), self.starts("d", "desktop")), ([self.names_at()], [self.names_at()]))
        self.desktop.broken = False
        self.tools_off(self.desktop)
        self.draw(lead("a"), desktop=[lead("d")])
        for broken in (False, True):
            self.desktop.broken = broken
            self.loaded()
            self.assertEqual(list(self.head()), self.HEAD)
            self.assertEqual((self.starts("a"), self.starts("d", "desktop")), ([12], [12]))

    def test_before_the_first_answer_this_machines_own_setting_says_whether_there_is_a_goal_column(self):
        file = cachewarmer.HOME / "state.json"
        with mock.patch.object(cachewarmer, "default_state", scratch.SHIPPED):
            for text, there in ((None, False), ('{"settings": {"lead_tools": true}}', True),
                                ('{"settings": {"lead_tools": false}}', False), ("{ torn", True), ("[]", True),
                                ('{"settings": 5}', True)):
                with self.subTest(text):
                    if text:
                        file.write_text(text)
                    self.window.shown = None
                    self.window.render()
                    self.assertEqual("Goal" in self.head(), there)
            self.laptop.broken = True                                    # a failure is no answer
            self.loaded_only("laptop")
            self.assertIn("Goal", self.head())
            self.tools_off(self.desktop)
            self.loaded_only("desktop")                                  # the first answer decides over the file
            self.assertEqual(list(self.head()), self.HEAD)

    def loaded_only(self, name):
        self.model.refresh()
        while self.model.pools[name].step():
            pass
        self.model.drain()
        self.window.render()

    def test_a_long_name_has_the_room_of_the_missing_goal_column_up_to_the_model(self):
        long = "a very long name of a folder that fits nowhere"
        self.alone()
        for scale in (1, 1.25, 1.5):
            self.at_scale(scale)
            lengths = []
            for off in (False, True):
                self.laptop.sizes, self.laptop.more = SIZES, {}
                if off:
                    self.tools_off(self.laptop)
                self.draw(lead(long, model=OPUS))
                (name,) = self.line("id-" + long, 12)
                self.assertTrue(name.cget("text").endswith("\u2026"))
                size = self.window.measure(self.window.font(140, True)).measure(name.cget("text")) / 10
                self.assertLess(int(name.place_info()["x"]) + size, self.window.px(self.model_at()))
                self.assertEqual(self.column("id-" + long), ["Opus 5.6"])
                lengths.append(len(name.cget("text")))
            self.assertGreater(lengths[1], lengths[0])

    def test_the_head_stays_without_goal_after_a_switch_and_after_the_costs(self):
        self.tools_off(self.laptop, self.desktop)
        self.draw(lead("a"), desktop=[lead("d")])
        for on in (False, True):
            self.press(self.window.switches[("laptop", "id-a")])
            self.assertEqual(list(self.head()), self.HEAD)               # as clicked, and as answered
            self.settle()
            self.window.render()
            self.assertEqual(list(self.head()), self.HEAD)
            self.assertEqual(self.laptop.calls[-1], ("set", "id-a", on))
        self.window.turn()
        self.settle()
        self.window.render()
        self.window.turn()
        self.assertEqual(list(self.head()), self.HEAD)
        self.assertEqual(self.starts("a"), [12])

    def every_label(self):
        found, below = [], [self.window.list]
        while below:
            widget = below.pop()
            below += widget.winfo_children()
            if isinstance(widget, tk.Label) and widget.cget("text"):
                found.append(widget)
        return found

    def test_rows_with_something_to_say_are_taller(self):
        self.draw(lead("a"), lead("b", no_tab=True))
        self.root.update_idletasks()
        heights = [int(frame.cget("height")) for frame in self.window.list.winfo_children()
                   if int(frame.cget("height")) > 1]
        # the second row's line above it is one of its 52 pixels
        self.assertEqual(heights, [self.window.px(24), self.window.px(40), self.window.px(51)])


class Listed(unittest.TestCase):
    def test_the_list_gives_the_two_sizes_from_the_settings(self):
        test_tray.Model.setUp(self)
        with mock.patch.object(cachewarmer, "list_sessions", lambda *a, **k: ([], 0, 0)):
            self.assertEqual(cachewarmer.listing()["context_sizes"], SIZES)
            (cachewarmer.HOME / "state.json").write_text('{"settings": {"context_plan": 1, "context_top": 2}}')
            self.assertEqual(cachewarmer.listing()["context_sizes"], [1, 2])
            (cachewarmer.HOME / "state.json").write_text('{"settings": {"context_plan": "x", "context_top": 2}}')
            self.assertIsNone(cachewarmer.listing()["context_sizes"])


if __name__ == "__main__":
    unittest.main()
