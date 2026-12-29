import itertools
import json
import re
import sys
import tempfile
import unittest
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import tray      # noqa: E402

SGT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 2, 23, 10, tzinfo=SGT)


def row(name, warm=True, reason=None, next_ping="2026-12-02T23:15:00+08:00", idle=39, project=None):
    return {"sessionId": "id-" + name, "name": name, "project": project or name, "idle_min": idle, "warm": warm,
            "next_ping": None if reason else next_ping, "reason": reason}


class Fake:
    """A machine: takes a change, answers with its listing."""

    def __init__(self, *rows):
        self.rows, self.until, self.calls, self.broken, self.unchecked = list(rows), None, [], False, 0
        self.cache = self.saved = None          # None: a copy from before the listing said it
        self.more = {}                           # what else its listing has
        self.answers_null = False                # a new copy that does not know what was saved
        self.costs = None                        # its answer to `costs`; None: an older copy, which exits 2

    def __call__(self, *call):
        self.calls.append(call)
        if self.broken:
            raise RuntimeError("not reached")
        if call == ("costs",):
            if self.costs is None:
                raise RuntimeError("ssh desktop costs failed (exit 2)")
            return self.costs
        if call[0] == "pause":
            self.until = call[1]
        if call[0] == "resume":
            self.until = None
        if call[0] == "set":
            for r in self.rows:
                if r["sessionId"] == call[1]:
                    r["warm"] = call[2]
        answer = {"paused_until": self.until, "unchecked_min": self.unchecked, "sessions": [dict(r) for r in self.rows]}
        if self.cache is not None:
            answer["cache_long"] = self.cache
        if self.saved is not None or self.answers_null:
            answer["saved"] = self.saved
        answer.update(self.more)
        return answer


class Manual:
    """A worker that works when the test says so."""

    def __init__(self):
        self.waiting = []

    def submit(self, function, *args):
        future = Future()
        self.waiting.append((future, function, args))
        return future

    def step(self):
        if not self.waiting:
            return False
        future, function, args = self.waiting.pop(0)
        try:
            future.set_result(function(*args))
        except Exception as error:
            future.set_exception(error)
        return True

    def shutdown(self, **_):
        self.waiting.clear()


NINE = "2026-12-03T09:00:00+08:00"


def saved(machine, usd):
    """What a machine's listing says of the day before NOW."""
    return {"date": "2026-12-01", "machine": machine, "usd": usd}


LAPTOP, DESKTOP = saved("laptop", 66.9), saved("desktop", 3.44)
OLD = {**LAPTOP, "date": "2026-11-30"}


class Model(unittest.TestCase):
    def setUp(self):
        (ROOT / "tmp").mkdir(exist_ok=True)                  # a failure is logged: not in the real ~/.cachewarmer
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        patch = mock.patch.object(cachewarmer, "HOME", Path(temp.name))
        patch.start()
        self.addCleanup(patch.stop)
        self.laptop = Fake(row("gamma"), row("alpha", reason="busy", idle=3), row("beta", warm=False,
                                                                                            reason="off"))
        self.desktop = Fake(row("delta", idle=13), row("A2A", reason="over limit", idle=1500))
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: NOW, pool=Manual)

    def step(self, machine):
        self.model.pools[machine].step()
        self.model.drain()

    def settle(self):
        for pool in self.model.pools.values():
            while pool.step():
                pass
        self.model.drain()

    def lines(self):
        return [(r["name"], r["machine"], r["idle"], r["next"]) for r in self.model.view()["rows"]]

    def test_the_page_has_the_words_for_a_machine_that_fails_and_says_which_need_two(self):
        page = (ROOT / "help/window.md").read_text(encoding="utf-8")
        rows = dict(re.findall(r"^\| `([^`]+)` \| (.+) \|$", page.split("\n### When a machine does not answer\n")[1], re.MULTILINE))
        now, shown = datetime(2026, 12, 2, 22, 45, tzinfo=SGT), {1: set(), 2: set()}
        nothing = {"at": now.isoformat(), "machine": "x", "days": []}
        for names, answered, costs in itertools.product((["laptop"], ["laptop", "desktop"]), (True, False), (None, nothing)):
            machines = {name: Fake(row(name)) for name in names}
            for machine in machines.values():
                machine.broken, machine.costs = not answered, costs
            self.model = tray.Model(machines, now=lambda: now, pool=Manual)
            self.model.refresh()
            self.settle()
            for name, machine in machines.items():
                machine.broken = True
                self.model.set_warm(name, f"id-{name}", False)
            self.settle()
            view, words = self.model.view(), shown[len(names)]
            words.update(view["notes"], view["warnings"], (tray.titled(name) + late for name, late in view["late"].items()))
            for failing in (*names, None):           # the costs: this one fails, another has its days or none
                for name, machine in machines.items():
                    machine.broken = name == failing
                    machine.costs = costs and {**nothing, "machine": name, "days": [{"date": "2026-12-01", "rows": []}]
                                               if name == "laptop" and len(names) == 2 else []}
                self.model.open_costs()
                self.settle()
                view = self.model.costs()
                words.update(filter(None, [view["note"], *(tray.titled(one["name"]) + one["late"]
                                                           for one in view["machines"] if one["late"])]))
        self.assertIn("Laptop sessions could not be listed.", shown[1])
        self.assertIn("Desktop, not reached", shown[2])
        for word in shown[1] | shown[2]:
            with self.subTest(word):
                self.assertIn(word, rows)
                self.assertEqual(rows[word].startswith("with two machines"), word not in shown[1])

    def test_laptop_rows_show_before_the_desktop_has_answered(self):
        self.model.refresh()
        self.step("laptop")
        view = self.model.view()
        self.assertEqual([r["name"] for r in view["rows"]], ["alpha", "beta", "gamma"])
        self.assertEqual(view["notes"], ["Loading desktop sessions…"])

    def test_one_flat_list_laptop_first_alphabetical(self):
        self.model.refresh()
        self.settle()
        self.assertEqual(self.lines(), [
            ("alpha", "laptop", "3 min", "busy"), ("beta", "laptop", "39 min", ""),
            ("gamma", "laptop", "39 min", "11:15 pm"), ("A2A", "desktop", "25 h", "none"),
            ("delta", "desktop", "13 min", "11:15 pm")])
        self.assertEqual((self.model.view()["title"], self.model.view()["paused"]), ("3 of 5 warm", False))

    def test_the_title_counts_only_what_is_at_work_or_pinged_next(self):
        del self.model.data["desktop"]
        far = row("far", warm=False, reason="far wait")
        self.laptop.rows = [row("over", reason="over limit"), row("cold", reason="cold"), row("ending", reason="ending"), far,
                            row("off", warm=False, reason="off"), row("parked", warm=False, reason="parked"),
                            {**row("short", reason="5-minute cache"), "never_pinged": True}, row("busy", reason="busy"),
                            row("on")]
        self.model.refresh()
        self.settle()
        view = self.model.view()
        self.assertEqual(view["title"], "2 of 9 warm")
        self.assertEqual({r["name"]: r["warm"] for r in view["rows"]}, {
            "over": True, "cold": True, "ending": True, "far": True, "off": False, "parked": False, "short": True,
            "busy": True, "on": True})
        self.laptop.rows = [{**row("busy", reason="busy"), "never_pinged": True},
                            {**row("asks", warm=False, reason="parked"), "state": "needs_owner",
                             "goal": {"every": 15, "paused": {"text": "a yes"}}}]
        self.model.refresh()
        self.settle()
        self.assertEqual(self.model.view()["title"], "0 of 2 warm")

    def test_a_row_just_switched_on_or_resumed_counts_until_the_answer_says_why_it_is_not_pinged(self):
        del self.model.data["desktop"]
        self.laptop.rows = [row("a", warm=False, reason="off"), row("b")]
        said = lambda: (self.model.view()["title"], [r["next"] for r in self.model.view()["rows"]])      # noqa: E731
        self.model.refresh()
        self.settle()
        self.assertEqual(said(), ("1 of 2 warm", ["", "11:15 pm"]))
        self.model.set_warm("laptop", "id-a", True)
        self.assertEqual(said(), ("2 of 2 warm", ["\u2026", "11:15 pm"]))
        self.laptop.rows = [row("a", reason="cold"), row("b")]
        self.settle()
        self.assertEqual(said(), ("1 of 2 warm", ["cold", "11:15 pm"]))
        self.laptop.rows, self.laptop.until = [row("a", reason="paused"), row("b", reason="paused")], NINE
        self.model.refresh()
        self.settle()
        self.model.resume_all()
        self.assertEqual(said(), ("2 of 2 warm", ["\u2026", "\u2026"]))

    def test_a_row_on_the_5_minute_cache_has_no_next_ping_and_is_not_counted_and_its_switch_reads_as_set(self):
        del self.model.data["desktop"]
        short = lambda name, **more: {**row(name, reason="5-minute cache", **more), "cache": "5m"}      # noqa: E731
        older = {**row("c"), "cache": "5m"}                  # an older machine still pings such a one, and gives no such reason
        for third, title in ((row("c"), "1 of 3 warm"), (short("c"), "0 of 3 warm"), (older, "1 of 3 warm")):
            self.laptop.rows = [short("a"), short("b"), third]
            self.model.refresh()
            self.step("laptop")
            view = self.model.view()
            self.assertEqual(view["title"], title)
            self.assertEqual([(r["cache"], r["next"], r["kind"], r["warm"], r["say"]) for r in view["rows"][:2]],
                             [("5 min", "none", "muted", True, [])] * 2)
        self.assertEqual((view["rows"][2]["cache"], view["rows"][2]["next"]), ("5 min", "11:15 pm"))
        self.laptop.rows = [{**short("a"), "warm": False, "reason": "off"}]
        self.model.refresh()
        self.step("laptop")
        self.assertEqual((self.model.view()["rows"][0]["warm"], self.model.view()["title"]), (False, "0 of 1 warm"))

    def test_a_session_on_the_5_minute_cache_is_not_counted_whatever_reason_comes_first(self):
        del self.model.data["desktop"]
        for reason in ("busy", "ending", "5-minute cache", "off", "paused"):          # the last two: just switched on, resumed
            older = "0 of 1 warm" if reason == "ending" else "1 of 1 warm"       # an older machine's, without the field
            for never, title in (({"never_pinged": True}, "0 of 1 warm"), ({}, older)):
                if reason == "5-minute cache" and not never:
                    continue
                self.laptop.rows = [{**row("a", reason=reason), "cache": "5m", **never}]
                self.model.refresh()
                self.step("laptop")
                view = self.model.view()
                self.assertEqual((view["title"], view["rows"][0]["warm"]), (title, True), reason)
                if never:
                    self.assertEqual(view["rows"][0]["next"], reason if reason in ("busy", "ending") else "none")

    def test_a_cold_session_says_so_in_grey(self):
        self.laptop.rows = [row("gone", reason="cold", idle=600)]
        self.model.refresh()
        self.settle()
        first = self.model.view()["rows"][0]
        self.assertEqual((first["next"], first["kind"], first["warm"]), ("cold", "muted", True))

    def test_a_row_says_its_cache_and_who_switched_it_off_or_parked_it(self):
        changed = {"what": "set off", "by": "Eve", "at": "2026-12-02T20:00:00+08:00"}
        self.laptop.rows = [
            {**row("a", warm=False, reason="off"), "cache": "5m", "changed": changed},
            {**row("b", warm=False, reason="parked"), "cache": "1h",
             "changed": {**changed, "what": "park", "by": "session 0123456789abcdef"}},
            {**row("c"), "cache": None, "changed": changed},                          # on again: who is not said
            row("d", warm=False, reason="off"),                                       # an older copy's listing
            {**row("e", warm=False, reason="parked"), "changed": {**changed, "what": "park", "by": "session id-e"}}]
        self.model.refresh()
        self.step("laptop")
        self.assertEqual([(r["cache"], [p["text"] for p in r["say"]]) for r in self.model.view()["rows"]], [
            ("5 min", ["off, by Eve, 2 Dec"]), ("", ["parked by a session, 2 Dec"]), ("", []), ("", ["off"]),
            ("", ["parked by itself, 8:00 pm"])])

    def test_a_row_of_an_older_machine_that_says_it_flipped_is_drawn_without_a_word_of_it(self):
        self.laptop.rows = [{**row("a"), "cache": "1h", "started": "5m", "flipped": True},
                            {**row("b"), "cache": "5m", "started": "5m", "flipped": False}]
        self.model.refresh()
        self.step("laptop")
        self.assertEqual([(r["cache"], [p["text"] for p in r["say"]]) for r in self.model.view()["rows"]],
                         [("", []), ("5 min", [])])

    def test_a_t3_worker_is_off_and_says_so_until_you_switch_it_on(self):
        self.laptop.rows = [row("w", warm=False, reason="T3 worker")]
        self.model.refresh()
        self.settle()
        first = self.model.view()["rows"][0]
        self.assertEqual((first["next"], first["warm"], first["say"][0]["text"]), ("", False, "T3 worker"))
        self.model.set_warm("laptop", "id-w", True)
        first = self.model.view()["rows"][0]
        self.assertEqual((first["next"], first["warm"]), ("\u2026", True))

    def test_a_row_busy_for_3_hours_says_for_how_long_in_amber(self):
        changed = {"what": "set off", "by": "Eve", "at": "2026-12-02T20:00:00+08:00"}
        self.laptop.rows = [{**row("a", reason="busy"), "busy_min": 179}, {**row("b", reason="busy"), "busy_min": 240},
                            {**row("c", warm=False, reason="off"), "busy_min": 180, "changed": changed},
                            {**row("d", reason="busy"), "busy_min": None}, row("e", reason="busy")]
        self.model.refresh()
        self.settle()
        rows = self.model.view()["rows"][:5]
        self.assertEqual([(r["next"], r["kind"]) for r in rows], [
            ("busy", "muted"), ("busy 4 h", "look"), ("", "muted"), ("busy", "muted"), ("busy", "muted")])
        self.assertEqual((rows[2]["warm"], rows[2]["say"][0]["text"]), (False, "off, by Eve, 2 Dec"))

    def test_a_parked_session_reads_like_off_and_one_click_wakes_it(self):
        self.laptop.rows = [row("done", warm=False, reason="parked")]
        self.model.refresh()
        self.settle()
        first = self.model.view()["rows"][0]
        self.assertEqual((first["next"], first["warm"], first["say"][0]["text"]), ("", False, "parked"))
        self.model.set_warm("laptop", "id-done", True)
        self.assertTrue(self.model.view()["rows"][0]["warm"])

    def test_a_switch_goes_to_its_own_machine_and_shows_at_once(self):
        self.model.refresh()
        self.settle()
        self.model.set_warm("desktop", "id-delta", False)
        self.assertEqual(self.lines()[-1][3], "")
        self.settle()
        self.assertIn(("set", "id-delta", False), self.desktop.calls)
        self.assertNotIn("set", [c[0] for c in self.laptop.calls])

    def test_an_older_list_does_not_flip_a_switch_back(self):
        self.model.refresh()
        self.settle()
        self.model.refresh()
        self.model.set_warm("laptop", "id-gamma", False)
        self.step("laptop")                             # the list asked for before the click
        self.assertEqual(self.lines()[2][3], "")

    def test_pause_all_and_resume_all_act_on_both_machines(self):
        self.model.refresh()
        self.settle()
        self.model.pause_all("09:00")
        self.settle()
        view = self.model.view()
        self.assertEqual((view["title"], view["paused"]), ("Paused until 9:00 am tomorrow", True))
        self.assertEqual({r["next"] for r in view["rows"]}, {"Paused", ""})
        self.assertEqual(self.laptop.calls[-1], ("pause", NINE))
        self.assertEqual(self.desktop.calls[-1], ("pause", NINE))
        self.model.resume_all()
        self.settle()
        self.assertFalse(self.model.view()["paused"])
        self.assertIn(("resume",), self.desktop.calls)

    def test_a_pause_that_did_not_reach_the_desktop_is_said(self):
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.pause_all("09:00")
        self.settle()
        view = self.model.view()
        self.assertTrue(view["paused"])
        self.assertEqual(view["warnings"], ["Desktop not reached: it is not paused."])
        self.assertEqual([r["next"] for r in view["rows"] if r["machine"] == "desktop"], ["none", "11:15 pm"])
        self.assertEqual(self.model.alerts, ["Desktop not reached: it is not paused."])
        self.desktop.broken = False
        self.model.pause_all("09:00")
        self.settle()
        self.assertEqual(self.model.view()["warnings"], [])

    def test_only_one_machine_paused_is_said(self):
        self.desktop.until = (NOW + timedelta(hours=2)).isoformat()
        self.model.refresh()
        self.settle()
        view = self.model.view()
        self.assertEqual(view["title"], "Paused until 1:10 am tomorrow")
        self.assertEqual(view["warnings"], ["Only the desktop is paused."])

    def test_an_unreachable_desktop_leaves_the_laptop_working(self):
        self.desktop.broken = True
        self.model.refresh()
        self.settle()
        view = self.model.view()
        self.assertEqual(len(view["rows"]), 3)
        self.assertEqual(view["notes"], ["Desktop not reached."])

    # ---- a machine that answered before and now does not ----

    def fails(self, **later):
        """The view after the desktop, listed at NOW, did not answer a list this much later."""
        self.desktop.broken = True
        self.model.now = lambda: NOW + timedelta(**later)
        self.model.refresh()
        self.settle()
        return self.model.view()

    def test_one_failed_call_keeps_the_rows_and_the_strip_says_since_when(self):
        self.model.refresh()
        self.settle()
        before = self.model.view()
        self.assertEqual(before["late"], {})
        for minutes in (1, 11):
            view = self.fails(minutes=minutes)
            self.assertEqual((view["rows"], view["title"]), (before["rows"], before["title"]))
            self.assertEqual((view["late"], view["notes"]), ({"desktop": ", not reached since 11:10 pm"}, []))
        self.desktop.broken = False
        self.model.refresh()
        self.settle()
        self.assertEqual(self.model.view(), before)

    def test_after_10_minutes_the_rows_are_unreachable_and_the_strip_keeps_the_time(self):
        self.model.refresh()
        self.settle()
        for minutes in range(1, 12):                                 # the window stays open: a call each minute
            view = self.fails(minutes=minutes)
            self.assertEqual(view["rows"][-1]["reachable"], True, minutes)
        for later, since in (({"minutes": 11, "seconds": 1}, "11:10 pm"), ({"minutes": 60}, "11:10 pm, 2 Dec")):
            for minutes in range(12, later["minutes"]):
                self.fails(minutes=minutes)
            view = self.fails(**later)
            rows = [r for r in view["rows"] if r["machine"] == "desktop"]
            self.assertEqual([(r["next"], r["reachable"]) for r in rows], [("Unreachable", False)] * 2)
            self.assertEqual((view["title"], view["late"]), ("2 of 3 warm", {"desktop": f", not reached since {since}"}))
        self.desktop.broken = False
        self.model.refresh()
        self.settle()
        view = self.model.view()
        self.assertEqual((view["title"], view["late"], view["notes"]), ("3 of 5 warm", {}, []))

    def test_the_10_minutes_count_from_the_first_failed_call_however_old_the_last_answer(self):
        self.model.refresh()
        self.settle()
        before = self.model.view()["rows"]
        for minutes in (120, 130):                                   # the window was closed for 2 hours
            view = self.fails(minutes=minutes)
            self.assertEqual((view["rows"], view["title"]), (before, "3 of 5 warm"))
            self.assertEqual(view["late"], {"desktop": ", not reached since 11:10 pm, 2 Dec"})
        view = self.fails(minutes=130, seconds=1)
        self.assertEqual([r["next"] for r in view["rows"][-2:]], ["Unreachable"] * 2)
        self.assertEqual(view["late"], {"desktop": ", not reached since 11:10 pm, 2 Dec"})
        self.desktop.broken = False                                  # it answers, and fails anew
        self.model.refresh()
        self.settle()
        for minutes in (200, 210):
            view = self.fails(minutes=minutes)
            self.assertEqual((view["rows"], view["late"]), (before, {"desktop": ", not reached since 1:20 am"}))
        self.assertEqual(self.fails(minutes=211)["rows"][-1]["next"], "Unreachable")

    def desk(self):
        """What the desktop's rows say of the next ping, and since when they were not listed."""
        view = self.model.view()
        return [r["next"] for r in view["rows"] if r["machine"] == "desktop"], view["late"].get("desktop")

    def test_the_10_minutes_do_not_run_while_the_window_is_closed(self):
        self.model.refresh()
        self.settle()
        before = self.model.view()["rows"]
        since = ", not reached since 11:10 pm, 2 Dec"
        self.fails(minutes=1)                                        # and the window is closed, or the laptop sleeps
        self.model.now = lambda: NOW + timedelta(hours=2)
        self.assertEqual(self.model.view()["rows"], before)          # drawn before anything was asked
        self.model.refresh()
        self.assertEqual((self.model.view()["rows"], self.desk()[1]), (before, since))       # and before it answered
        self.model.set_warm("desktop", "id-delta", False)
        self.settle()
        self.assertEqual((self.model.view()["rows"][-1]["warm"], self.desk()[1]), (False, since))
        for minutes in range(121, 131):
            self.assertTrue(self.fails(minutes=minutes)["rows"][-1]["reachable"], minutes)
        self.fails(minutes=130, seconds=1)
        self.assertEqual(self.desk(), (["Unreachable"] * 2, since))
        self.fails(hours=5)                                          # closed again, and opened: anew
        self.assertNotIn("Unreachable", self.desk()[0])
        self.desktop.broken = False
        self.model.retry()
        self.settle()
        self.assertEqual((self.desk()[1], self.desktop.rows[0]["warm"]), (None, False))

    def test_a_list_on_its_way_when_the_laptop_slept_does_not_make_the_rows_unreachable(self):
        self.model.refresh()
        self.settle()
        self.fails(minutes=1)
        self.model.now = lambda: NOW + timedelta(minutes=2)
        self.model.refresh()
        self.model.now = lambda: NOW + timedelta(hours=2)            # it woke, that list still out
        self.model.refresh()
        self.assertNotIn("Unreachable", self.desk()[0])
        self.settle()
        self.assertNotIn("Unreachable", self.desk()[0])

    def test_this_machine_and_calls_that_go_on_while_the_window_is_closed_count_as_ever(self):
        self.model.refresh()
        self.settle()
        self.laptop.broken = True
        self.model.set_warm("desktop", "id-delta", False)
        self.fails(minutes=1)
        for minutes in range(2, 60):                                 # closed: only the change is sent again
            self.model.now = lambda: NOW + timedelta(minutes=minutes)
            self.model.retry()
            self.settle()
        view = self.fails(minutes=60)
        self.assertEqual({r["next"] for r in view["rows"]}, {"Unreachable"})

    def test_a_switch_clicked_while_it_fails_is_kept_and_arrives(self):
        self.model.refresh()
        self.settle()
        self.fails(minutes=1)
        self.model.set_warm("desktop", "id-delta", False)
        self.assertFalse(self.model.view()["rows"][-1]["warm"])
        self.settle()
        self.assertEqual(self.kept(), {"desktop": [[["set", "id-delta", False], None]]})
        for minutes in (2, 3):                                       # its own call failed, and each one after it
            view = self.fails(minutes=minutes)
            self.assertEqual((view["rows"][-1]["warm"], view["rows"][-1]["next"], view["title"]), (False, "", "2 of 5 warm"))
            self.model.retry()
            self.settle()
            self.assertEqual(self.model.view()["warnings"], ["Desktop not reached: your change is sent again each minute."])
        self.restart(minutes=4)                                      # and after a restart, once the rows are there
        self.desktop.broken = False
        self.model.refresh()
        self.settle()
        self.assertFalse(self.model.view()["rows"][-1]["warm"])
        self.assertTrue(self.desktop.rows[0]["warm"])                # the machine itself has not got it yet
        self.model.retry()
        self.settle()
        self.assertEqual((self.kept(), self.model.view()["rows"][-1]["warm"], self.model.view()["late"]), ({}, False, {}))
        self.assertEqual((self.model.view()["warnings"], self.desktop.rows[0]["warm"]), ([], False))

    def test_the_note_stays_without_rows_and_for_the_only_machine(self):
        self.desktop.rows = []
        self.model.refresh()
        self.settle()
        view = self.fails(minutes=1)
        self.assertEqual((view["late"], view["notes"]), ({}, ["Desktop not reached."]))
        del self.model.data["desktop"]
        self.laptop.broken = True
        view = self.fails(minutes=2)
        self.assertEqual((view["late"], view["notes"]), ({}, ["Laptop sessions could not be listed."]))
        self.assertEqual(view["title"], "2 of 3 warm")

    def test_a_refused_change_does_not_move_the_time_of_the_rows(self):
        self.model.refresh()
        self.settle()
        self.model.now = lambda: NOW + timedelta(minutes=5)

        def refuses(*call):
            raise tray.Refused("no")
        self.model.backends["desktop"] = refuses
        self.model.set_pace("desktop", "id-delta", "15")
        self.settle()
        self.assertEqual((self.model.view()["late"], self.model.data["desktop"]["answered"]), ({}, NOW))
        self.model.backends["desktop"] = self.desktop
        self.assertEqual(self.fails(minutes=6)["late"], {"desktop": ", not reached since 11:10 pm"})

    def test_a_switch_that_failed_shows_what_was_chosen_until_it_arrives(self):
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.set_warm("desktop", "id-delta", False)
        self.settle()
        self.assertFalse(self.model.view()["rows"][-1]["warm"])
        self.assertEqual(self.model.view()["warnings"], ["Desktop not reached: your change is sent again each minute."])

    # ---- the window opened on old rows ----

    def opened(self, **later):
        """The view as the window comes up this much after both were listed, before anything has answered."""
        self.model.refresh()
        self.settle()
        self.before = self.model.view()
        self.model.now = lambda: NOW + timedelta(**later)
        self.model.opened()
        return self.model.view()

    def test_old_rows_have_no_next_ping_and_the_title_says_loading_until_each_has_answered(self):
        view = self.opened(minutes=11)
        self.assertEqual(view, {**self.before, "title": "Loading…", "rows": [{**r, "next": ""} for r in self.before["rows"]]})
        self.step("laptop")
        view = self.model.view()
        self.assertEqual((view["title"], view["rows"][:3], [r["next"] for r in view["rows"][3:]]),
                         ("Loading…", self.before["rows"][:3], ["", ""]))
        self.step("desktop")
        self.assertEqual(self.model.view(), self.before)

    def test_rows_of_9_minutes_ago_stand_as_they_were(self):
        for minutes in (9, 10):
            self.assertEqual(self.opened(minutes=minutes), self.before)
            self.settle()
            self.model.now = lambda: NOW

    def test_a_failure_ends_the_loading_and_the_rows_are_those_of_a_machine_that_does_not_answer(self):
        self.opened(minutes=11)
        self.desktop.broken = True
        self.settle()
        view = self.model.view()
        self.assertEqual((view["title"], view["rows"], view["late"]),
                         ("3 of 5 warm", self.before["rows"], {"desktop": ", not reached since 11:10 pm"}))
        self.assertNotIn("Loading…", {self.fails(minutes=minutes)["title"] for minutes in range(12, 41)})

    def test_a_refused_change_or_the_costs_do_not_end_the_loading(self):
        self.desktop.costs = {"days": []}

        def answers(*call):
            if call[0] == "pace":
                raise tray.Refused("no")
            return self.desktop(*call)
        self.model.backends["desktop"] = answers
        self.model.refresh()
        self.settle()
        self.model.now = lambda: NOW + timedelta(minutes=11)
        self.model.set_pace("desktop", "id-delta", "15")
        self.model.open_costs()
        self.model.opened()
        for _ in range(2):                                           # the pace, the costs; then the list
            self.step("desktop")
            self.assertEqual((self.model.view()["title"], self.desk()[0]), ("Loading…", ["", ""]))
        self.settle()
        self.assertEqual(self.model.view()["title"], "3 of 5 warm")

    def test_a_pause_says_loading_too_and_keeps_its_band(self):
        self.laptop.until = self.desktop.until = NINE
        view = self.opened(minutes=11)
        self.assertEqual((view["title"], view["paused"], {r["next"] for r in view["rows"]}), ("Loading…", True, {""}))
        self.settle()
        self.assertEqual(self.model.view()["title"], "Paused until 9:00 am tomorrow")

    # ---- a change that did not get there ----

    def unreached_pause(self):
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.pause_all("09:00")
        self.settle()
        self.model.alerts.clear()
        self.desktop.calls.clear()

    def test_a_pause_that_did_not_get_there_is_sent_again_until_it_does(self):
        self.unreached_pause()
        self.model.retry()
        self.settle()
        self.assertEqual(self.desktop.calls, [("pause", NINE)])
        self.assertEqual(self.model.view()["warnings"], ["Desktop not reached: it is not paused."])
        self.assertEqual(self.model.alerts, [])                      # told once, not every minute
        self.desktop.broken = False
        self.model.retry()
        self.settle()
        self.assertEqual((self.desktop.until, self.model.view()["warnings"]), (NINE, []))
        self.desktop.calls.clear()
        self.model.retry()
        self.assertFalse(self.model.pools["desktop"].waiting)

    def test_a_pause_whose_time_has_passed_is_given_up(self):
        self.unreached_pause()
        self.model.now = lambda: NOW + timedelta(hours=10)
        self.model.retry()
        self.assertFalse(self.model.pools["desktop"].waiting)
        self.assertNotIn("Desktop not reached: it is not paused.", self.model.view()["warnings"])

    def test_resume_all_takes_a_waiting_pause_back(self):
        # the pause must not come after the resume, in memory or from the file
        self.unreached_pause()
        self.desktop.broken = False
        self.model.retry()                                           # the pause is on its way again
        self.model.resume_all()
        self.settle()
        self.model.retry()
        self.settle()
        self.assertIsNone(self.desktop.until)
        self.assertEqual(self.desktop.calls[-1], ("resume",))

    def test_a_resume_ordered_while_a_retry_fails_is_not_undone(self):
        self.unreached_pause()
        self.model.retry()
        self.model.resume_all()
        self.settle()                                                # both fail
        self.desktop.calls.clear()
        self.model.retry()
        self.settle()
        self.assertEqual(self.desktop.calls, [("resume",)])

    def test_a_switch_is_sent_again_whichever_way(self):
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.set_warm("desktop", "id-delta", False)
        self.model.set_warm("desktop", "id-A2A", True)
        self.settle()
        self.desktop.broken, self.desktop.calls = False, []
        self.model.retry()
        self.settle()
        self.assertEqual(self.desktop.calls, [("set", "id-delta", False), ("set", "id-A2A", True)])

    # ---- and is not forgotten when the tray restarts ----

    def restart(self, **later):
        """The tray quits (nothing on its way arrives) and starts again on the same files."""
        self.model.close()
        now = NOW + timedelta(**later)
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: now, pool=Manual)
        self.laptop.calls.clear()
        self.desktop.calls.clear()
        self.model.retry()
        self.settle()
        return self.desktop.calls

    def kept(self):
        path = cachewarmer.HOME / "pending.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def test_a_pause_that_did_not_arrive_is_sent_at_the_next_start_until_it_lands(self):
        self.unreached_pause()
        self.assertEqual(self.restart(), [("pause", NINE)])          # still broken
        self.assertEqual(self.model.view()["warnings"], ["Desktop not reached: it is not paused."])
        self.desktop.broken = False
        self.assertEqual(self.restart(), [("pause", NINE)])
        self.assertEqual((self.desktop.until, self.kept()), (NINE, {}))
        self.assertEqual(self.restart(), [])

    def test_a_change_still_on_its_way_when_the_tray_quits_is_not_lost(self):
        self.model.pause_all("09:00")
        self.assertEqual(self.restart(), [("pause", NINE)])
        self.assertEqual(self.laptop.calls, [])                      # only the other machine's is kept in the file

    def test_resumes_and_switches_are_kept_too(self):
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.resume_all()
        self.model.set_warm("desktop", "id-delta", False)
        self.model.set_warm("desktop", "id-A2A", True)
        self.settle()
        self.desktop.broken = False
        self.assertEqual(self.restart(), [("resume",), ("set", "id-delta", False), ("set", "id-A2A", True)])
        self.assertEqual(self.kept(), {})

    def test_a_pause_taken_back_by_a_resume_that_landed_is_gone_from_the_file(self):
        self.unreached_pause()
        self.desktop.broken = False
        self.model.resume_all()
        self.settle()
        self.assertEqual(self.kept(), {})
        self.assertEqual(self.restart(), [])

    def test_a_pause_whose_time_has_passed_is_dropped_from_the_file(self):
        self.unreached_pause()
        self.desktop.broken = False
        self.assertEqual(self.restart(hours=10), [])
        self.assertEqual(self.kept(), {})

    def test_a_resume_lasts_as_long_as_the_pause_it_lifts(self):
        self.desktop.until = NINE
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.resume_all()
        self.settle()
        self.model.resume_all()                                      # pressed again: the same end
        self.settle()
        self.assertEqual(self.restart(hours=9), [("resume",)])       # 8:10 am
        self.assertEqual(self.restart(hours=10), [])                 # 9:10 am: that pause is over by itself

    def test_a_resume_of_a_pause_nobody_here_knows_of_is_given_a_day(self):
        self.desktop.broken = True
        self.model.resume_all()
        self.settle()
        self.assertEqual(self.restart(hours=23), [("resume",)])
        self.assertEqual(self.restart(hours=25), [])

    def test_an_earlier_twin_that_lands_does_not_settle_a_later_change(self):
        self.model.refresh()
        self.settle()
        for on in (False, True, False):
            self.model.set_warm("desktop", "id-delta", on)
        self.step("desktop")                                         # off and on arrive
        self.step("desktop")
        self.desktop.broken = True
        self.step("desktop")                                         # the last off does not
        self.assertEqual(self.model.view()["warnings"], ["Desktop not reached: your change is sent again each minute."])
        self.desktop.broken = False
        self.assertEqual(self.restart(), [("set", "id-delta", False)])

    def test_a_failure_that_comes_after_its_time_leaves_no_warning(self):
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.pause_all("09:00")
        self.model.now = lambda: NOW + timedelta(hours=10)
        self.model.retry()
        self.settle()
        self.assertEqual(self.model.view()["warnings"], [])

    def test_a_damaged_file_or_a_strange_entry_does_not_stop_the_tray(self):
        path = cachewarmer.HOME / "pending.json"
        far = "0001-01-01T00:00:00"                                  # Windows cannot place it in a zone
        path.write_text(json.dumps({"desktop": [[["resume"], far], [["pause", far], far]]}))
        self.assertEqual(self.restart(), [])
        for text in ("{half", "[1]", '{"desktop": 7}'):
            path.write_text(text)
            self.assertEqual(self.restart(), [])
        good = ["set", "id-A2A", False]
        path.write_text(json.dumps({"gone": [[good, None]], "desktop": [
            None, [["pause", "soon"], "soon"], [["set", "a; rm x", True], None], [["resume"], None],
            [["format"], None], [good, None]]}))
        self.assertEqual(self.restart(), [tuple(good)])
        self.assertEqual(self.kept(), {})

    def test_kept_changes_belong_to_the_host_not_to_what_the_window_calls_it(self):
        self.desktop.host, self.desktop.broken = "box", True
        self.model.set_warm("desktop", "id-A2A", False)
        self.settle()
        self.assertEqual(list(self.kept()), ["box"])
        self.model = tray.Model({"laptop": self.laptop, "renamed": self.desktop}, now=lambda: NOW, pool=Manual)
        self.desktop.calls.clear()
        self.model.retry()
        self.settle()
        self.assertEqual(self.desktop.calls, [("set", "id-A2A", False)])

    # ---- is the check running ----

    def test_a_machine_whose_check_has_not_run_is_named(self):
        self.laptop.unchecked, self.desktop.unchecked = 40, 20
        self.model.refresh()
        self.settle()
        self.assertEqual(self.model.view()["warnings"], ["Laptop: no check for 40 min"])
        self.laptop.unchecked, self.desktop.unchecked = None, 21
        self.model.refresh()
        self.settle()
        self.assertEqual(self.model.view()["warnings"], ["Desktop: no check for 21 min"])
        self.desktop.broken = True
        self.model.refresh()
        self.settle()
        self.assertEqual(self.model.view()["warnings"], [])

    # ---- is the cache the 1-hour one ----

    def test_machines_without_the_1_hour_cache_are_named_on_one_line(self):
        def warned(laptop, desktop):
            self.laptop.cache, self.desktop.cache = laptop, desktop
            self.model.refresh()
            self.settle()
            return self.model.view()["warnings"]
        self.assertEqual(warned(True, None), [])
        self.assertEqual(warned(True, False), ["1-hour cache is off (desktop): run cachewarmer.py doctor."])
        self.assertEqual(warned(False, False), ["1-hour cache is off (laptop and desktop): run cachewarmer.py doctor."])
        self.desktop.broken = True
        self.assertEqual(warned(True, False), [])

    def test_lists_do_not_pile_up_behind_a_slow_machine(self):
        for _ in range(5):
            self.model.refresh()
        self.assertEqual(len(self.model.pools["desktop"].waiting), 1)

    def test_one_job_makes_a_change_and_brings_the_listing(self):
        self.model.refresh()
        self.settle()
        self.model.set_warm("desktop", "id-delta", False)
        self.assertEqual(len(self.model.pools["desktop"].waiting), 1)

    def test_two_changes_that_both_fail_show_the_later_switch_and_no_pause(self):
        self.model.refresh()
        self.settle()
        self.desktop.broken = True
        self.model.set_warm("desktop", "id-delta", False)
        self.model.set_warm("desktop", "id-delta", True)
        self.settle()
        self.assertTrue(self.model.view()["rows"][-1]["warm"])
        self.model.pause_all("09:00")
        self.model.pause_all("09:00")
        self.settle()
        self.assertIsNone(self.model.paused("desktop"))

    def test_a_pause_with_the_desktop_gone_quiet_says_it_may_still_be_pinging(self):
        self.laptop.until = NINE
        self.desktop.broken = True
        self.model.refresh()
        self.settle()
        self.assertEqual(self.model.view()["warnings"], ["Desktop not reached: it may still be pinging."])

    # ---- what warming saved yesterday ----

    def foot(self, laptop=None, desktop=None):
        self.laptop.saved, self.desktop.saved = laptop, desktop
        self.model.refresh()
        self.settle()
        return self.model.view()["foot"]

    def test_the_foot_adds_up_both_machines(self):
        self.assertEqual(self.foot(LAPTOP, DESKTOP), "Yesterday: warming saved $70.34")
        self.assertEqual(self.foot(LAPTOP, saved("desktop", -70.0)), "Yesterday: warming saved -$3.10")

    def test_nothing_saved_is_said_so(self):
        for one, other in ((0, 0), (0.0, -0.0), (0.03, -0.03)):
            self.assertEqual(self.foot(saved("laptop", one), saved("desktop", other)), "Yesterday: warming saved $0.00")

    def test_the_foot_says_which_machine_alone_told_by_the_name_it_sent(self):
        self.assertEqual(self.foot(saved("laptop", -0.03)), "Yesterday: warming saved -$0.03, laptop only")
        self.assertEqual(self.foot(LAPTOP, OLD), "Yesterday: warming saved $66.90, laptop only")
        self.laptop.answers_null = True
        self.assertEqual(self.foot(None, DESKTOP), "Yesterday: warming saved $3.44, desktop only")
        self.model = tray.Model({"laptop": self.laptop, "ws": self.desktop}, now=lambda: NOW, pool=Manual)
        self.assertEqual(self.foot(None, DESKTOP), "Yesterday: warming saved $3.44, desktop only")

    def test_a_machine_of_an_older_version_did_not_tell(self):
        self.desktop.more = {"wasted": {"date": "2026-12-01", "machine": "desktop", "usd": 2.9, "leads": []}}
        self.assertEqual(self.foot(LAPTOP), "Yesterday: warming saved $66.90, laptop only")

    def test_a_machine_not_reached_no_longer_counts_whatever_it_said_before(self):
        self.foot(LAPTOP, DESKTOP)
        self.desktop.broken = True
        self.assertEqual(self.foot(LAPTOP, DESKTOP), "Yesterday: warming saved $66.90, laptop only")
        self.laptop.broken = True
        self.assertEqual(self.foot(LAPTOP, DESKTOP), "")

    def test_no_foot_where_no_machine_can_tell_or_one_is_still_asked(self):
        self.model.refresh()
        self.laptop.saved = LAPTOP
        self.step("laptop")
        self.assertEqual(self.model.view()["foot"], "")
        self.assertEqual(self.foot(), "")
        self.assertEqual(self.foot(OLD, {**DESKTOP, "date": "2026-11-30"}), "")
        self.foot(LAPTOP, DESKTOP)
        self.model.now = lambda: NOW + timedelta(hours=1)            # past midnight, before the next answers
        self.assertEqual(self.model.view()["foot"], "")

    def test_one_machine_set_up_has_no_ending(self):
        self.model = tray.Model({"laptop": self.laptop}, now=lambda: NOW, pool=Manual)
        self.assertEqual(self.foot(LAPTOP), "Yesterday: warming saved $66.90")


class Names(unittest.TestCase):
    """Whatever the machines are called, by the same rules."""

    def setUp(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        for patch in (mock.patch.object(cachewarmer, "HOME", self.home),
                      mock.patch("platform.node", return_value="MYPC42")):
            patch.start()
            self.addCleanup(patch.stop)

    def saved(self, **settings):
        (self.home / "state.json").write_text(json.dumps({"settings": settings}))

    def test_out_of_the_box_there_is_this_computer_and_no_ssh(self):
        found = tray.backends()
        self.assertEqual(found, {"MYPC42": tray.local})

    def test_a_second_machine_is_a_setting_and_goes_by_its_host_name(self):
        self.saved(host="box")
        found = tray.backends()
        self.assertEqual(list(found), ["MYPC42", "box"])
        self.assertEqual((found["box"].host, found["box"].program), ("box", "python .cachewarmer/cachewarmer.py"))

    def test_both_names_can_be_chosen(self):
        self.saved(host="other", name="laptop", host_name="desktop")
        self.assertEqual(list(tray.backends()), ["laptop", "desktop"])

    def test_two_machines_called_the_same_stay_two(self):
        self.saved(host="box", name="pc", host_name="pc")
        self.assertEqual(list(tray.backends()), ["pc", "pc (box)"])

    def test_a_name_keeps_its_capitals_and_this_machine_is_the_first(self):
        mine, other = Fake(row("a")), Fake(row("b"))
        model = tray.Model({"MYPC42": mine, "homeNAS": other}, now=lambda: NOW, pool=Manual)

        def settle():
            for pool in model.pools.values():
                while pool.step():
                    pass
            model.drain()
        mine.broken = other.broken = True
        model.refresh()
        settle()
        self.assertEqual(model.view()["notes"], ["MYPC42 sessions could not be listed.", "HomeNAS not reached."])
        model.set_warm("MYPC42", "id-a", False)
        model.set_warm("homeNAS", "id-b", False)
        settle()
        self.assertEqual(model.view()["warnings"], ["MYPC42 did not answer: your change is sent again each minute.",
                                                    "HomeNAS not reached: your change is sent again each minute."])
        (self.home / "state.json").write_text(json.dumps({"paused_until": "2999-01-01T09:00"}))
        model.reread()
        self.assertTrue(model.paused("MYPC42"))
        self.assertIsNone(model.paused("homeNAS"))


class Backends(unittest.TestCase):
    def test_the_desktop_is_asked_over_ssh_without_a_window_or_a_prompt(self):
        with mock.patch("subprocess.run", return_value=CompletedProcess([], 0, json.dumps({"sessions": []}), "")) as run:
            remote = tray.Remote("other", "python x/cachewarmer.py")
            self.assertEqual(remote("list"), {"sessions": []})
            remote("set", "abc-1", False)
            remote("pause", NINE)
            remote("resume")
            remote("costs")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0][0], tray.ssh_program())
        self.assertEqual(commands[0][-2:], ["other", "python x/cachewarmer.py list --json"])
        self.assertIn("BatchMode=yes", commands[0])
        self.assertEqual([c[-1].split("cachewarmer.py ")[1] for c in commands[1:]],
                         ["set abc-1 off --by Eve --words owner --json", f"pause --until {NINE} --by Eve --words owner --json",
                          "resume --by Eve --words owner --json", "costs --json"])
        self.assertEqual(commands[-1][:-1], commands[0][:-1])

    def test_nothing_that_could_reach_the_remote_shell_is_sent(self):
        with mock.patch("subprocess.run") as run:
            remote = tray.Remote("other", "python x/cachewarmer.py")
            for call in (("set", "a; rm x", True), ("pause", "9; rm x")):
                with self.assertRaises(Exception):
                    remote(*call)
        run.assert_not_called()

    def test_an_ssh_failure_is_an_error(self):
        with mock.patch("subprocess.run", return_value=CompletedProcess([], 255, "", "timed out")):
            with self.assertRaises(RuntimeError):
                tray.Remote("other", "python k")("list")

    def test_the_laptop_is_asked_directly(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        listing = {"paused_until": None, "sessions": []}
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp, \
                mock.patch.object(cachewarmer, "HOME", Path(temp)), \
                mock.patch.object(cachewarmer, "listing", lambda: listing), \
                mock.patch.object(cachewarmer, "_target", lambda key: (key, key, None, False)):
            self.assertIs(tray.local("set", "abc", False), listing)
            tray.local("pause", NINE)
            state = cachewarmer.load_state()
            self.assertEqual((state["off"], state["paused_until"]), (["abc"], NINE))
            tray.local("resume")
            state = cachewarmer.load_state()
            self.assertIsNone(state["paused_until"])
            self.assertEqual({key: change["by"] for key, change in state["changes"].items()},
                             {"abc": "Eve", "all": "Eve"})
            before = (cachewarmer.HOME / "state.json").read_bytes()
            with mock.patch.object(cachewarmer, "costs", return_value={"days": []}) as costs:
                self.assertIs(tray.local("costs"), costs.return_value)
            self.assertEqual((cachewarmer.HOME / "state.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
