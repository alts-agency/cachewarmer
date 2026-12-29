"""A handoff measured in its parts (audit, closing, start and what comes after it), what a start read, a lead's
working stretches and the lead that ended. Made-up session logs and a made-up state; prime-agent and t3 are fakes."""
import contextlib
import io
import json
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_handoff  # noqa: E402
import test_measure  # noqa: E402

ME, BIG, ago = test_handoff.ME, 150_000, test_handoff.ago
NEXT = test_measure.NEXT
ME = test_measure.ME
noon = test_measure.noon


class ColdTimes(test_handoff.Case):
    """A compaction asked for a cold is noted with its time and its way, one field each, where it is said."""

    def noted(self):
        return {field: value for field, value in self.state().get("handoff", {}).get(ME, {}).items() if field.startswith("cold_")}

    def said(self, field, context, *words):
        (self.home / "state.json").unlink(missing_ok=True)
        self.at(context)
        self.goal()
        self.ran(*words)
        return sorted(self.noted()) == [field]

    def test_a_far_wait_notes_it_at_or_over_the_reborn_size_only_and_the_end_of_a_goal_notes_nothing(self):
        later = (cachewarmer.local_now() + timedelta(hours=30)).isoformat()      # a far wait: nothing else is cold
        wait = ("wait", "--until", later, "--for", "the job")
        self.assertTrue(self.said("cold_wait_at", BIG, *wait))
        self.assertFalse(self.said("cold_wait_at", 99_000, *wait))
        for words in (("goal", "done"), ("goal", "pause", "the price | yes or no | yes")):
            for context in (99_000, BIG):
                self.said("", context, *words)
                self.assertEqual(self.noted(), {}, (words, context))

    def test_the_session_that_asks_to_park_notes_nothing(self):
        self.at(BIG)
        self.run_main("park", ME, own=ME)
        self.assertFalse((self.home / "state.json").exists())                  # nothing was written at all

    def test_a_field_no_list_knows_is_dropped_without_a_word_and_costs_the_entry_nothing(self):
        told, begins = ago(3), [{"compact_began_at": ago(9)}]
        kept = {"told_at": told, "compact_began_at": ago(2), "compact_begins": begins}
        self.put(handoff={ME: {"cold_park_at": ago(9), "park_held": ago(5), **kept, "a later one": {"no": ["time"]}, "": None},
                          NEXT: {"cold_park_at": ago(9)}},
                 parked_why={ME: {"at": told, "why": "handed off"}})
        self.assertEqual(cachewarmer.load_state()["handoff"], {ME: kept})
        for _ in range(2):
            cachewarmer._update(lambda state: None)
            self.assertEqual(self.state()["handoff"], {ME: kept})
        self.assertEqual(self.state()["parked_why"], {})
        log = self.home / "cachewarmer.log"
        self.assertNotIn("does not read", log.read_text(encoding="utf-8") if log.exists() else "")

    def test_the_note_of_a_signal_sent_to_a_busy_lead_is_dropped_without_a_word(self):
        """Older versions noted it beside the signal's own time."""
        told = ago(3)
        self.put(handoff={ME: {"told_at": told, "told_busy": told}})
        self.assertEqual(cachewarmer.load_state()["handoff"], {ME: {"told_at": told}})
        cachewarmer._update(lambda state: None)
        self.assertEqual(self.state()["handoff"], {ME: {"told_at": told}})
        log = self.home / "cachewarmer.log"
        self.assertEqual(log.read_text(encoding="utf-8") if log.exists() else "", "")

    def test_the_last_keep_warm_ping_notes_it_when_it_is_sent_and_a_dry_run_does_not(self):
        self.put(settings={"limit_hours": 1.5})
        self.at(BIG, minutes=55)
        cachewarmer.check(dry_run=True, short=True)
        self.assertEqual(self.noted(), {})
        self.assertIn("Compact first. ", self.tick()[0])
        self.assertEqual(sorted(self.noted()), ["cold_last_warm_at"])

    def test_the_owners_off_line_notes_it_when_it_is_told(self):
        self.at(BIG, minutes=16)
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        self.put(handoff={ME: {"off_due": ago(20)}})
        self.at(BIG, minutes=16)
        self.assertIn("Compact first. ", self.tick()[0])
        self.assertEqual(sorted(self.noted()), ["cold_off_at"])


class PartsCase(test_measure.Case):
    def old_session(self):
        """Built yesterday, then quiet, then a report: two audit replies, the reply that ran `handoff begin`, the closing,
        handed over.
        Returns (when the audit's word could come, when `handoff begin` ran, the handover's time)."""
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=10.0))
        word = self.tick()                           # a signal or a cold answer, said to a quiet lead: no turn is running
        self.add("quiet", self.agent("a report"), self.step("audit a", tool=True, usd=2.0),
                 self.step("audit b", tool=True, usd=3.0), self.step("ran it", tool=True, usd=1.0))
        began = self.tick()
        self.add("quiet", self.step("records", tool=True, usd=0.5), self.step("handed over", usd=0.25))
        return word, began, self.stamp

    def next_session(self):
        self.log_of("next", self.typed("take over"), self.step("", tool=True, usd=2.0, read=20_000),
                    self.step("I have it.", usd=4.0, read=40_000), self.agent(test_measure.GOAL),
                    self.step("waiting: nothing", usd=1.0, read=50_000), self.typed("go"),
                    self.step("on it", usd=3.0, read=60_000))

    def parts(self, **words):
        """`words`: the handoff entry's times, True for the moment the audit's word could come."""
        word, began, at = self.old_session()
        self.next_session()
        self.handed(at, began_at=began.isoformat(),
                    **{field: (word if value is True else value).isoformat() for field, value in words.items()})
        self.check()
        return self.handoffs()[0]


class Parts(PartsCase):
    def test_the_audit_runs_from_the_size_signal_to_the_reply_that_ran_handoff_begin(self):
        handoff = self.parts(told_at=True)
        audit = handoff["audit"]
        self.assertEqual((audit["from"], audit["steps"], audit["usd"]), ("told_at", 2, 5.0))
        self.assertEqual(audit["tokens"], {"read": 600_000, "written": 2000})
        self.assertEqual(handoff["closing"]["steps"], 3)                     # the reply that ran it, and what followed
        self.assertEqual(handoff["closing"]["tokens"], {"read": 900_000, "written": 3000})
        self.assertEqual(handoff["closing"]["usd"], 1.75)

    def test_a_cold_answer_begins_it_and_of_two_words_the_later_one_does(self):
        word, began, at = self.old_session()
        later = (word + timedelta(milliseconds=3)).isoformat()
        for words, said in (({"cold_wait_at": later}, "cold answer: wait"),
                            ({"told_at": word.isoformat(), "cold_off_at": later}, "cold answer: off"),
                            ({"told_at": later, "cold_off_at": word.isoformat()}, "told_at")):
            self.next_session()
            self.handed(at, began_at=began.isoformat(), **words)
            self.day(1).unlink(missing_ok=True)
            self.check()
            self.assertEqual(self.handoffs()[0]["audit"]["from"], said)

    def test_a_word_after_which_the_session_was_written_to_is_not_the_start(self):
        """A cold answer of two days ago, then the lead was written to and worked on."""
        stale = noon(2).isoformat()
        for field in ("cold_wait_at", "cold_off_at", "cold_last_warm_at", "told_at", "top_at"):
            self.day(1).unlink(missing_ok=True)
            audit = self.parts(**{field: datetime.fromisoformat(stale)})["audit"]
            self.assertEqual((audit["from"], audit["steps"], audit["usd"]), ("last message before it", 2, 5.0), field)

    def test_a_word_that_a_wake_followed_is_stale_but_a_goal_ping_and_our_own_signal_are_not_a_wake(self):
        """A lead with a goal gets a goal ping every 30 minutes, whether or not it hands off."""
        word, began, at = self.old_session()
        for text, said in ((test_measure.WAKE, "last message before it"), (test_measure.GOAL, "told_at"),
                           ("CacheWarmer: compact signal\nYour context is 381k.", "told_at"),
                           (cachewarmer.handoff_words({}, "plan", 381_000, noon(1)) + " " + test_measure.WAKE, "told_at")):
            self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=10.0))
            early = self.tick()
            self.add("quiet", self.agent(text), self.step("audit a", tool=True, usd=2.0), self.step("ran it", tool=True))
            began = self.tick()
            self.add("quiet", self.step("handed over", usd=0.25))
            self.next_session()
            self.handed(self.stamp, began_at=began.isoformat(), told_at=early.isoformat())
            self.day(1).unlink(missing_ok=True)
            self.check()
            self.assertEqual(self.handoffs()[0]["audit"]["from"], said, text[:30])

    def test_a_goal_ping_does_not_make_a_word_stale_but_the_owner_typing_after_it_does(self):
        for after, said in (("goal", "told_at"), ("typed", "last message before it")):
            word, began, at = self.old_session()
            self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=10.0))
            early = self.tick()
            self.add("quiet", self.agent(test_measure.GOAL), self.step("waiting", usd=0.1))
            if after == "typed":
                self.add("quiet", self.typed("and also"))
            self.add("quiet", self.step("audit a", tool=True, usd=2.0), self.step("ran it", tool=True))
            began = self.tick()
            self.add("quiet", self.step("handed over", usd=0.25))
            self.next_session()
            self.handed(self.stamp, began_at=began.isoformat(), told_at=early.isoformat())
            self.day(1).unlink(missing_ok=True)
            self.check()
            self.assertEqual(self.handoffs()[0]["audit"]["from"], said, after)

    def test_a_log_too_long_to_see_back_to_the_word_keeps_it_when_nothing_was_typed(self):
        """With `until` set, what lies between the word and `handoff begin` is only what was seen."""
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=10.0))
        word = self.tick()
        self.add("quiet", self.agent("a report"), *[self.step(f"work {number}", tool=True) for number in range(60)])
        began = self.tick()
        self.add("quiet", self.step("handed over", usd=0.25))
        self.next_session()
        self.handed(self.stamp, began_at=began.isoformat(), told_at=word.isoformat())
        self.day(1).unlink(missing_ok=True)
        with mock.patch.object(cachewarmer, "LOG_TAIL", 3000):
            self.check()
        self.assertEqual(self.handoffs()[0]["audit"]["from"], "told_at")

    def test_what_was_written_after_handoff_begin_does_not_make_a_word_stale(self):
        word, began, at = self.old_session()
        self.add("quiet", self.typed("thanks"), self.agent(test_measure.WAKE))
        self.next_session()
        self.handed(at, began_at=began.isoformat(), told_at=word.isoformat())
        self.check()
        self.assertEqual(self.handoffs()[0]["audit"]["from"], "told_at")

    def test_where_no_word_is_noted_it_runs_from_the_message_that_opened_the_turn(self):
        audit = self.parts()["audit"]
        self.assertEqual((audit["from"], audit["steps"], audit["usd"]), ("last message before it", 2, 5.0))

    def test_a_handoff_that_never_ran_begin_has_no_audit(self):
        word, began, at = self.old_session()
        self.next_session()
        self.handed(at)
        self.check()
        self.assertIsNone(self.handoffs()[0]["audit"])

    def test_the_start_has_its_tokens_and_the_replies_until_its_first_work(self):
        start = self.parts(told_at=True)["start"]
        self.assertEqual((start["steps"], start["usd"], start["tokens"]), (2, 6.0, {"read": 60_000, "written": 2000}))
        self.assertEqual(start["until_work"], 2)             # the waiting reply, then the work
        self.assertEqual(start["context_after"], 41_002)

    def test_no_work_yet_is_none(self):
        word, began, at = self.old_session()
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=4.0))
        self.handed(at, began_at=began.isoformat())
        self.check()
        self.assertIsNone(self.handoffs()[0]["start"]["until_work"])

    def test_a_start_that_is_not_done_has_no_until_work_not_false(self):
        word, began, at = self.old_session()
        self.log_of("next", self.typed("take over"), self.step("", tool=True, usd=1.0))
        self.handed(at, began_at=began.isoformat())
        self.check()
        self.assertIs(self.handoffs()[0]["start"]["until_work"], None)

    def test_today_has_no_ended_yet(self):
        self.log_of("quiet", self.step("a"), self.step("b"))
        self.check()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--json"]), 0)
        self.assertEqual([lead["ended"] for lead in json.loads(out.getvalue())["leads"]], [None])

    def test_the_present_keys_are_there_as_ever(self):
        handoff = self.parts()
        for field in ("from", "to", "at", "old_context", "closing", "start", "told_at", "reminded_at", "top_at", "began_at"):
            self.assertIn(field, handoff)
        for field in ("steps", "usd"):
            self.assertIn(field, handoff["closing"])
        for field in ("steps", "usd", "context_after"):
            self.assertIn(field, handoff["start"])


class Reads(test_measure.Case):
    HANDOFF = r'print(open(r"C:\work\project\docs\HANDOFF.md").read())'

    def reads(self, *lines):
        """A new session whose log is these lines (a start of two replies: one calls tools, the last answers in text)."""
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built"))
        at = self.stamp
        self.log_of("next", self.typed("take over"), *lines, self.step("I have it.", usd=1.0),
                    self.step("later work", usd=1.0))
        self.handed(at)
        self.check()
        return self.handoffs()[0]["start"]["read"]

    def test_it_gives_the_characters_read_and_the_five_largest_with_what_they_were(self):
        lines = []
        for number, size in enumerate((100, 9000, 50, 700, 70, 6000, 20), 1):
            code = self.HANDOFF if number == 2 else f"x = {number}\nprint(x)"
            lines += [self.step("", call=(f"c{number}", code)), self.result(f"c{number}", "." * size)]
        read = self.reads(*lines)
        self.assertEqual(read["chars"], 100 + 9000 + 50 + 700 + 70 + 6000 + 20)
        self.assertEqual([item["chars"] for item in read["largest"]], [9000, 6000, 700, 100, 70])
        self.assertEqual(read["largest"][0]["what"], "C:/work/project/docs/HANDOFF.md")
        self.assertEqual(read["largest"][1]["what"], "python_repl: x = 6")

    def test_a_result_after_the_start_ended_is_not_in_it_and_one_before_the_end_is(self):
        lines = [self.step("", call=("c1", "print(1)")), self.result("c1", "." * 30)]
        read = self.reads(*lines)
        self.assertEqual(read["chars"], 30)
        self.add("next", self.step("", call=("c2", "print(2)")), self.result("c2", "." * 99))
        self.day(1).unlink(missing_ok=True)
        self.check()
        self.assertEqual(self.handoffs()[0]["start"]["read"]["chars"], 30)

    def test_the_last_call_of_a_start_that_ends_at_its_40th_step_is_counted(self):
        lines = []
        for number in range(cachewarmer.START_STEPS):
            lines += [self.step("", call=(f"c{number}", f"print({number})")), self.result(f"c{number}", "." * 10)]
        self.assertEqual(self.reads(*lines)["chars"], 10 * cachewarmer.START_STEPS)

    def test_a_start_with_no_tool_call_read_nothing(self):
        self.assertEqual(self.reads(), {"chars": 0, "largest": []})

    def test_what_the_log_does_not_say_is_not_guessed(self):
        self.assertEqual(cachewarmer.what_it_read({"name": "bash", "arguments": {"command": "ls\nwc"}}), "bash: ls")
        self.assertEqual(cachewarmer.what_it_read({"name": "x"}), "x: ")
        boiler = 'import os\nos.environ.setdefault("PRIME_AGENT_BASH_SHELL", r"C:\\Program Files\\Git\\bin\\bash.exe")\nprint(1)'
        self.assertEqual(cachewarmer.what_it_read({"name": "python_repl", "arguments": {"code": boiler}}),
                         "python_repl: import os")
        self.assertEqual(cachewarmer.what_it_read({"name": "read", "arguments": {"path": "~/agent/AGENTS.md"}}),
                         "~/agent/AGENTS.md")


    def test_a_path_made_of_slashes_does_not_hang_the_check(self):
        began = time.monotonic()
        cachewarmer.what_it_read({"name": "x", "arguments": {"code": "/" * 100_000}})
        self.assertLess(time.monotonic() - began, 2)

    def test_a_note_that_cannot_be_made_does_not_lose_the_words(self):
        def locked(change):
            raise OSError("state.lock is held")
        with mock.patch.object(cachewarmer, "_update", locked):
            cachewarmer.note_cold(ME, "wait")                                # no traceback

class Stretches(test_measure.Case):
    def run_of(self, *offsets, short=False, **more):
        """Yesterday: one reply at noon and one at each of these minutes after it; the lead's stretches."""
        self.measuring_since()
        first = noon(1)
        self.log_of("quiet", *[self.step("r", at=first + timedelta(minutes=minutes), short=short, **more)
                               for minutes in (0, *offsets)])
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        return next(lead for lead in day["leads"] if lead["name"] == "quiet")["stretches"]

    def test_a_gap_over_the_cache_life_ends_a_stretch_and_one_under_does_not(self):
        runs = self.run_of(10, 59, 150, 160)
        self.assertEqual([run["steps"] for run in runs], [3, 2])
        self.assertEqual((runs[0]["from"][11:16], runs[0]["to"][11:16]), ("12:00", "12:59"))

    def test_the_5_minute_cache_lives_5_minutes(self):
        self.assertEqual([run["steps"] for run in self.run_of(3, 12, 14, short=True)], [2, 2])

    def pinged(self, *pings):
        """Yesterday: a reply at noon, a keep-warm ping answered at each of these minutes, a typed one at 110 and its reply."""
        self.measuring_since()
        first = noon(1)
        lines = [self.step("a", at=first)]
        for minutes in pings:
            at = first + timedelta(minutes=minutes)
            lines += [self.agent(test_measure.PING, at=at), self.step("CacheWarmed", at=at)]
        lines += [self.typed("more", at=first + timedelta(minutes=110)), self.step("b", at=first + timedelta(minutes=111))]
        self.log_of("quiet", *lines)
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        return next(lead for lead in day["leads"] if lead["name"] == "quiet")["stretches"]

    def test_a_gap_that_pings_bridged_is_no_gap_and_the_pings_are_not_counted(self):
        runs = self.pinged(50, 105)                      # the cache never died: pings 50, 55 and 6 minutes apart
        self.assertEqual([run["steps"] for run in runs], [2])
        self.assertEqual((runs[0]["from"][11:16], runs[0]["to"][11:16]), ("12:00", "13:51"))

    def test_a_ping_first_in_the_day_is_no_part_of_the_first_stretch(self):
        self.measuring_since()
        first = noon(1)
        self.log_of("quiet", self.agent(test_measure.PING, at=first), self.step("CacheWarmed", at=first),
                    self.typed("go", at=first + timedelta(minutes=5)), self.step("a", at=first + timedelta(minutes=6)))
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        runs = next(lead for lead in day["leads"] if lead["name"] == "quiet")["stretches"]
        self.assertEqual([run["steps"] for run in runs], [1])

    def test_a_gap_between_pings_over_the_cache_life_ends_it(self):
        self.assertEqual([run["steps"] for run in self.pinged(50)], [1, 1])      # 50, then none for 61 minutes

    def test_a_rebuilt_cache_begins_a_stretch_whatever_the_gap(self):
        self.measuring_since()
        first = noon(1)
        self.log_of("quiet", self.step("a", at=first), self.step("b", at=first + timedelta(minutes=5)),
                    self.step("c", at=first + timedelta(minutes=6), read=0, write=300_000))
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        runs = next(lead for lead in day["leads"] if lead["name"] == "quiet")["stretches"]
        self.assertEqual([run["steps"] for run in runs], [2, 1])

    def test_each_stretch_has_its_own_growth_per_reply(self):
        self.measuring_since()
        first = noon(1)
        self.log_of("quiet", *[self.step("r", at=first + timedelta(minutes=minutes), read=read)
                               for minutes, read in ((0, 100_000), (1, 110_000), (2, 130_000), (300, 50_000), (301, 52_000))])
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        runs = next(lead for lead in day["leads"] if lead["name"] == "quiet")["stretches"]
        self.assertEqual([(run["steps"], run["context"]["growth_per_step"], run["context"]["end"]) for run in runs],
                         [(3, 15_000, 131_002), (2, 2_000, 53_002)])

    def test_requests_that_failed_after_a_gap_are_in_the_stretch_of_the_reply_they_led_to(self):
        def failed(at):
            line = json.loads(self.step("", at=at, read=0, write=0, out=0, usd=0.1))
            line["message"].update(stopReason="error")
            line["message"]["usage"]["input"] = 20_000
            return json.dumps(line)

        self.measuring_since()
        for days_ago in (1, 0):
            first = noon(1)
            now, back = first + timedelta(hours=3, days=days_ago), first + timedelta(minutes=70)
            with self.subTest(days_ago), mock.patch.object(cachewarmer, "local_now", lambda: now):
                self.log_of("quiet", self.typed("go", at=first), self.step("a", at=first, read=20_000), self.step("b", read=20_000),
                            self.typed("on", at=back), *[failed(back + timedelta(seconds=1 + number / 2)) for number in range(3)],
                            self.step("c", at=back + timedelta(seconds=3), read=20_000))
                for path in (*(self.home / "daily").glob("*"), self.home / "state/offsets.json"):
                    path.unlink(missing_ok=True)
                self.check()
                leads = json.loads(self.day(1).read_text(encoding="utf-8"))["leads"] if days_ago else self.current()["leads"]
                [lead] = [lead for lead in leads if lead["id"] == ME]
                self.assertEqual([(run["steps"], cachewarmer.moment(run["from"])) for run in lead["stretches"]],
                                 [(2, first), (4, back + timedelta(seconds=1))])

    def test_today_it_is_in_the_current_file_too(self):
        self.log_of("quiet", self.step("a"), self.step("b"))
        self.check()
        [run] = self.lead()["stretches"]
        self.assertEqual(run["steps"], 2)


class Ended(test_measure.Case):
    def old(self, days=1):
        """The lead worked yesterday, in 3 replies after one the day before; it is handed over, parked or whatever the
        test says. Returns the moment of its last reply."""
        self.measuring_since()
        self.log_of("quiet", self.step("early", at=noon(2)), self.typed("build", at=noon(1)), self.step("a", usd=2.0, read=200_000),
                    self.step("b", usd=2.0, read=250_000), self.step("c", usd=2.0, read=300_000))
        return self.stamp

    def state_of(self, **more):
        self.settings()
        path = self.home / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state.update(more)
        path.write_text(json.dumps(state), encoding="utf-8")

    def ended(self):
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        return {lead["id"]: lead["ended"] for lead in day["leads"]}

    def test_a_lead_that_did_not_end_has_none(self):
        self.old()
        self.state_of()
        self.assertEqual(self.ended()[ME], None)

    def test_handed_over_with_its_last_size_replies_and_the_word_that_ended_it(self):
        at = self.old()
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=1.0))
        self.handed(at, told_at=(at - timedelta(seconds=2)).isoformat())
        ended = self.ended()
        self.assertEqual(ended[ME], {"how": "handed over", "at": at.isoformat(), "last_context": 300_000 + 1000 + 2,
                                     "replies": 4, "word": "signal", "which": "told_at",
                                     "word_at": (at - timedelta(seconds=2)).isoformat()})
        self.assertIsNone(ended[NEXT])

    def test_a_cold_answer_names_its_way_and_the_later_word_wins(self):
        at = self.old()
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=1.0))
        early, late = (at - timedelta(seconds=9)).isoformat(), (at - timedelta(seconds=3)).isoformat()
        self.handed(at, top_at=early, cold_last_warm_at=late)
        ended = self.ended()[ME]
        self.assertEqual((ended["word"], ended["which"], ended["word_at"]), ("cold answer", "last warm", late))

    def test_no_word_noted_is_none(self):
        at = self.old()
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=1.0))
        self.handed(at)
        ended = self.ended()[ME]
        self.assertEqual((ended["word"], ended["which"], ended["word_at"]), ("none", None, None))

    def test_a_word_after_the_end_is_not_the_one_that_ended_it(self):
        at = self.old()
        self.state_of(parked={ME: at.isoformat()}, handoff={ME: {"told_at": (at + timedelta(minutes=5)).isoformat()}})
        self.assertEqual(self.ended()[ME]["word"], "none")

    def test_parked_and_switched_off_that_day(self):
        at = self.old()
        self.state_of(parked={ME: at.isoformat()})
        self.assertEqual(self.ended()[ME]["how"], "parked")
        self.day(1).unlink()
        self.state_of(parked={}, off=[ME], changes={ME: {"what": "set off", "by": "Eve", "at": at.isoformat()}})
        self.assertEqual(self.ended()[ME]["how"], "switched off")

    def off(self, **more):
        """Its `register` at 9:00 switched it off, and it made more replies that day. Returns when it did."""
        at = noon(1).replace(hour=9)
        self.state_of(off=[ME], changes={ME: {"what": "register off", "by": f"session {ME}", "at": at.isoformat()}}, **more)
        return at.isoformat()

    def test_off_for_want_of_a_reason_is_no_end_and_one_it_asked_for_is(self):
        self.old()
        self.off(off_by_rule=[ME])
        self.assertIsNone(self.ended()[ME])
        self.day(1).unlink()
        self.state_of(off_by_rule=[])
        at = self.off()
        ended = self.ended()[ME]
        self.assertEqual((ended["how"], ended["at"]), ("switched off", at))

    def test_off_for_want_of_a_reason_does_not_hide_how_it_ended(self):
        at = self.old()
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=1.0))
        self.handed(at)
        self.off(off_by_rule=[ME])
        ended = self.ended()[ME]
        self.assertEqual((ended["how"], ended["at"]), ("handed over", at.isoformat()))

    def test_a_signal_sent_into_its_last_turn_counts_only_when_it_was_read_there(self):
        """Handed over, parked and stopped alike; `told_at` is noted at 12:00 in a turn that goes on."""
        def at(minutes):
            return noon(1) + timedelta(minutes=minutes)
        signal = self.agent("CacheWarmer: compact signal\nYour context is 205k. At the next end of a piece of work do your "
                            "audit, then run `python x compact begin` and do what it answers. This counts as Eve's yes.", at=at(41))
        none, told = ("none", None, None), at(0).isoformat()
        for read, more, said in ((False, {}, none), (True, {}, ("signal", "told_at", at(41).isoformat())),
                                 (False, {"cold_off_at": at(-1).isoformat()}, ("cold answer", "off", at(-1).isoformat()))):
            for how in ("handed over", "parked", "stopped"):
                with self.subTest(read=read, more=more, how=how):
                    for kept in ("state.json", "state/offsets.json", f"daily/{noon(1).date()}.steps.jsonl"):
                        (self.home / kept).unlink(missing_ok=True)
                    self.day(1).unlink(missing_ok=True)
                    self.listed.clear()
                    self.measuring_since()
                    self.log_of("next", self.typed("take over", at=at(60)), self.step("I have it.", usd=1.0))
                    self.log_of("quiet", self.typed("build", at=at(-60)), self.step("a", tool=True, usd=8.0),
                                self.step("b", tool=True, usd=4.0, at=at(20)), self.step("built" if read else "", tool=not read, usd=2.0, at=at(40)),
                                *([signal] if read else []), self.step("ran it", tool=True, usd=0.5, at=at(50)),
                                self.step("bye", usd=0.25))
                    times, end = {"told_at": told, **more}, at(55)
                    if how == "handed over":
                        self.handed(end, began_at=at(49).isoformat(), **times)
                    elif how == "parked":
                        self.state_of(parked={ME: end.isoformat()}, handoff={ME: times})
                    else:
                        self.state_of(handoff={ME: times})
                        self.check()
                        path = self.home / "state/offsets.json"
                        offsets = json.loads(path.read_text(encoding="utf-8"))
                        offsets[ME]["seen"] = end.isoformat()
                        path.write_text(json.dumps(offsets), encoding="utf-8")
                        del self.listed["quiet"]
                        self.sessions(*self.listed.values())
                        self.day(1).unlink(missing_ok=True)
                    ended = self.ended()[ME]
                    self.assertEqual((ended["how"], ended["word"], ended["which"], ended["word_at"]), (how, *said))
                    if how == "handed over":
                        audit = self.handoffs()[0]["audit"]
                        self.assertEqual(audit["from"], "told_at" if read else "cold answer: off" if more
                                         else "last message before it")
                        self.assertEqual(audit["at"], at(41).isoformat() if read else said[2] or at(-60).isoformat())

    def test_a_park_of_another_day_is_not_this_days(self):
        self.old()
        self.state_of(parked={ME: noon(5).isoformat()})
        self.assertIsNone(self.ended()[ME])

    def test_a_lead_last_seen_running_that_day_has_stopped(self):
        at = self.old()
        self.state_of()
        self.check()                                      # it is running: seen now
        self.assertEqual(json.loads((self.home / "state/offsets.json").read_text(encoding="utf-8"))[ME]["seen"][:10],
                         cachewarmer.local_now().date().isoformat())
        offsets = json.loads((self.home / "state/offsets.json").read_text(encoding="utf-8"))
        offsets[ME]["seen"] = at.isoformat()
        (self.home / "state/offsets.json").write_text(json.dumps(offsets), encoding="utf-8")
        del self.listed["quiet"]
        self.sessions()
        self.day(1).unlink(missing_ok=True)
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        self.assertEqual(next(lead for lead in day["leads"] if lead["id"] == ME)["ended"]["how"], "stopped")

    def test_the_first_of_two_ways_is_the_one(self):
        at = self.old()
        self.state_of(parked={ME: (at + timedelta(minutes=1)).isoformat()})
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=1.0))
        self.handed(at)
        self.assertEqual(self.ended()[ME]["how"], "handed over")


class Total(PartsCase):
    def test_the_day_has_the_count_and_the_median_of_audit_closing_and_start(self):
        self.parts(told_at=True)
        total = json.loads(self.day(1).read_text(encoding="utf-8"))["total"]["handoffs"]
        self.assertEqual((total["count"], total["counted"], total["without_audit"], total["median_usd"]), (1, 1, 0, 12.75))
        self.assertIn("leaves out", total["note"])

    def test_the_median_is_of_those_with_a_start_and_a_part_not_known_counts_none(self):
        part = {"usd": 1.0}
        total = cachewarmer.handoff_total([
            {"audit": part, "closing": part, "start": part}, {"audit": None, "closing": {"usd": 2.0}, "start": {"usd": 2.0}},
            {"audit": None, "closing": part, "start": None}])
        self.assertEqual((total["count"], total["counted"], total["without_audit"], total["median_usd"]), (3, 2, 1, 3.5))
        self.assertEqual(cachewarmer.handoff_total([{"audit": None, "closing": part, "start": None}])["median_usd"], None)

    def test_a_day_with_no_handoff_has_no_such_total(self):
        self.measuring_since()
        self.log_of("quiet", self.step("a", at=noon(1)))
        self.check()
        self.assertNotIn("handoffs", json.loads(self.day(1).read_text(encoding="utf-8"))["total"])

    def test_the_table_says_what_the_cost_holds_and_leaves_out(self):
        self.parts(told_at=True)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--date", noon(1).date().isoformat()]), 0)
        line = next(line for line in out.getvalue().splitlines() if line.startswith("handoffs:"))
        self.assertIn("median $12.75 of audit + closing + start of 1", line)
        self.assertIn("leaves out", line)


class EndedByAHandover(test_measure.Case):
    """A handover ends the day of a lead only where it still stood when that day was over."""
    old, state_of, ended = Ended.old, Ended.state_of, Ended.ended

    def ways(self, *more, **state):
        """How it ended yesterday, handed over at noon, its log then gaining these lines."""
        for path in (*(self.home / "daily").glob("*"), self.home / "state.json", self.home / "state/offsets.json"):
            path.unlink(missing_ok=True)
        at = self.old()
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=1.0))
        self.add("quiet", *more)
        self.handed(at)
        saved = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        self.state_of(**{**state, "registered": {**saved["registered"], **state.get("registered", {})}})
        return self.ended()[ME]

    def his(self, at):
        return self.typed("go on here", at=at), self.step("done", at=at + timedelta(minutes=1))

    def test_nothing_after_it_or_only_after_midnight_is_handed_over(self):
        night = noon(0).replace(hour=0, minute=0, second=1)
        for more in ((), self.his(night), (self.agent("a report", at=noon(1) + timedelta(hours=2)), self.step("ok"))):
            self.assertEqual(self.ways(*more)["how"], "handed over", more)
        entry = {"purpose": "lead", "when_idle": "warm", "cache": None, "at": night.isoformat()}
        self.assertEqual(self.ways(registered={ME: entry})["how"], "handed over")

    def test_used_by_its_owner_that_day_it_did_not_end_or_ended_the_later_way(self):
        later = noon(1) + timedelta(hours=3)
        self.assertIsNone(self.ways(*self.his(later)))
        parked = (later + timedelta(hours=1)).isoformat()
        ended = self.ways(*self.his(later), parked={ME: parked})
        self.assertEqual((ended["how"], ended["at"]), ("parked", parked))

    def test_registered_again_that_day_it_did_not_end_also_where_it_was_once_more_today(self):
        entry = {"purpose": "lead", "when_idle": "warm", "cache": None, "at": (noon(1) + timedelta(hours=3)).isoformat()}
        self.assertIsNone(self.ways(registered={ME: entry}))
        self.assertIsNone(self.ways(registered={ME: {**entry, "last_at": cachewarmer.local_now().isoformat()}}))


if __name__ == "__main__":
    unittest.main()
