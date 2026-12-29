"""Why each rebuild was cold, and how often an Off or parked session was woken. The clock is the test's own: each test
is a lead's life, its replies, Eve's switches and the checks between them, in the order they came. prime-agent is a fake."""
import json
import sys
import unittest
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_measure  # noqa: E402

ME, NEXT, PING = test_measure.ME, test_measure.NEXT, test_measure.PING
BIG = {"read": 0, "write": 300_000}          # a rebuild
WARM = {"read": 300_000, "write": 1000}
NONE = {"count": 0, "usd": 0}
COMPACT = f"{cachewarmer.COMPACT_SIGNAL}\nYour context is 400k."


class Case(test_measure.Case):
    minute = False                           # no minute check runs, unless a test says so

    def setUp(self):
        super().setUp()
        self.now = datetime.combine(cachewarmer.local_now().date() - timedelta(days=20), time(9)).astimezone()
        patch = mock.patch.object(cachewarmer, "local_now", lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)
        self.settings(context_reborn=10 ** 9)            # nothing is said of its size
        self.measuring_since(100)
        self.start("quiet")

    # ---- a life --------------------------------------------------------------------------------------------------

    def start(self, name, **more):
        self.log_of(name, **more)
        self.reply(name=name, usd=1.0)

    def go(self, hours=0.0, minutes=0.0):
        self.now += timedelta(hours=hours, minutes=minutes)

    def wrote(self, name, line, **row):
        self.add(name, line)
        self.listed[name].update(modified=self.now.isoformat(), **row)
        self.sessions(*self.listed.values())

    def reply(self, text="done", name="quiet", tool=False, after=0.01, **usage):
        """A reply; with `tool` its turn goes on."""
        self.go(minutes=after)
        self.wrote(name, self.step(text, tool=tool, at=self.now, **{**WARM, **usage}))

    def agents(self, text="look at this", name="quiet"):
        self.go(minutes=0.01)
        self.wrote(name, self.agent(text, at=self.now))

    def types(self, text="go on with it", name="quiet"):
        self.go(minutes=0.01)
        self.wrote(name, self.line(self.now, message={"role": "user", "content": [{"type": "text", "text": text}],
                                                      "timestamp": int(self.now.timestamp() * 1000)}))

    def woken(self, name="quiet", **usage):
        self.agents(name=name)
        self.reply(name=name, **{**BIG, **usage})

    def activity(self, word, name="quiet"):
        self.listed[name]["activity"] = word
        self.sessions(*self.listed.values())

    def ran(self, *args):
        self.go(minutes=0.01)
        done = self.run_cli(*args)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.go(minutes=0.01)

    def off(self, key=ME):
        self.ran("set", key, "off", "--by", "Eve")

    def on(self, key=ME):
        self.ran("set", key, "on", "--by", "Eve")

    def park(self):
        self.ran("park", ME, "--by", "Eve")

    def warm(self):
        self.ran("register", "--id", ME, "--purpose", "lead", "--when-idle", "warm", "--by", "Eve")

    def short(self):
        cachewarmer.check(short=True)

    # ---- what was noted ------------------------------------------------------------------------------------------

    def lines(self, name="quiet"):
        found = []
        for path in sorted((self.home / "daily").glob("*.steps.jsonl")):
            found += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [line for line in found if line["id"] == "durable-" + name]

    def values(self, key, name="quiet"):
        return [line[key] for line in self.lines(name) if key in line]

    def count(self, name="quiet"):
        return self.row(name)["woken_off"]

    def is_woken(self, count, usd=None):
        found = self.count()
        self.assertEqual(found["count"], count, self.lines())
        if usd is not None:
            self.assertEqual(found, {"count": count, "usd": usd})

    def keep_warm_pings(self):
        return [call for call in self.sent() if cachewarmer.PINGS_ONLY in call[3]]


class Off(Case):
    def test_two_wakes_an_hour_apart_are_off_and_count_with_what_they_cost(self):
        self.off()
        self.check()
        self.assertEqual((self.values("unwarmed"), self.values("held")), (["off"], ["off"]))
        for usd in (4.0, 3.0):
            self.go(2)
            self.woken(usd=usd)
            self.check()
        self.is_woken(2, 7)
        self.assertEqual((self.values("cold"), self.values("woken")), (["off", "off"], ["off", "off"]))
        self.assertEqual(self.keep_warm_pings(), [])

    def test_a_small_prompt_counts_as_does_a_wake_into_a_warm_cache_and_a_turn_once(self):
        self.off()
        self.check()
        self.go(2)
        self.woken(read=0, write=20_000, usd=0.10)
        self.check()
        self.go(minutes=20)
        self.agents()
        self.reply("", tool=True, read=20_000, write=100, usd=0.02)
        self.reply("", tool=True, read=20_000, write=100, usd=0.5)
        self.reply(read=20_000, write=100, usd=0.5)
        self.check()
        self.is_woken(2, 0.12)
        self.assertEqual(self.values("cold"), [])

    def test_a_turn_that_two_checks_read_counts_once(self):
        self.off()
        self.check()
        self.go(2)
        self.agents()
        self.reply("", tool=True, **BIG)
        self.check()
        self.reply()
        self.check()
        self.is_woken(1)

    def test_the_owner_switches_it_on_before_the_next_check(self):
        self.off()
        self.check()
        self.go(2)
        self.woken(usd=4.0)
        self.on()
        self.agents()
        self.reply()
        self.check()
        self.assertEqual(self.values("cold"), ["off"])
        self.is_woken(1, 4)

    def test_switched_on_and_then_written_to_is_no_wake(self):
        for stop, word in ((self.off, "off"), (self.park, "parked")):
            for start in (self.on, self.warm):
                for checks in (0, 2):
                    with self.subTest(word=word, start=start.__name__, checks=checks):
                        self.reply()
                        stop()
                        self.check()
                        self.go(30)
                        self.check()
                        start()
                        before = len(self.values("cold"))
                        for _ in range(checks):
                            self.go(minutes=15)
                            self.check()
                        self.go(minutes=1)
                        self.types()
                        self.reply(**BIG)
                        self.check()
                        self.assertEqual(self.values("cold")[before:], [word])
                        self.is_woken(0)

    def test_switched_on_while_the_cache_lived_leaves_nothing(self):
        self.off()
        self.check()
        self.go(minutes=20)
        self.on()
        self.types()
        self.reply()
        self.check()
        self.assertEqual((self.values("cold"), self.values("woken")), ([], []))
        self.is_woken(0)

    def test_off_and_on_again_before_the_cache_lapsed(self):
        self.off()
        self.check()
        self.assertEqual(self.values("unwarmed"), ["off"])
        self.go(minutes=20)
        self.on()
        self.check()
        self.assertEqual((self.values("unwarmed"), self.values("held")), ([], []))

    def test_an_off_set_again_or_a_park_or_a_registration_says_nothing_of_the_replies_before_it(self):
        for again in (self.off, self.park, self.warm):
            for steps in (True, False):
                with self.subTest(again=again.__name__, steps=steps):
                    self.on()
                    self.reply()
                    self.off()
                    self.check()
                    self.on()
                    self.activity("working")
                    self.types()
                    for _ in range(3):
                        self.go(minutes=15)
                        if steps:
                            self.reply("", tool=True)
                        self.check()
                    self.reply()
                    self.activity("idle")
                    self.agents()
                    self.reply()
                    again()
                    self.check()
                    self.is_woken(0)

    def test_our_own_words_are_no_wake_and_an_agents_after_them_is(self):
        self.off()
        self.check()
        self.go(minutes=10)
        self.agents(COMPACT)
        self.reply("", tool=True)
        self.reply("compacted")
        self.check()
        self.assertEqual(self.values("woken"), [])
        self.is_woken(0)
        self.agents()
        self.reply()
        self.check()
        self.is_woken(1)
        self.assertNotIn("pending", " ".join(field for line in self.lines() for field in line))

    def test_two_rebuilds_ten_minutes_apart_are_off_and_unknown(self):
        self.off()
        self.check()
        self.go(2)
        self.woken()
        self.go(minutes=10)
        self.woken()
        self.check()
        self.assertEqual(self.values("cold"), ["off", "unknown"])
        self.is_woken(2)

    def test_a_turn_cut_short_that_goes_on_after_the_cache_went_is_a_wake(self):
        self.reply("", tool=True)
        self.off()
        self.check()
        self.go(30)
        self.reply("", tool=True, **BIG)
        self.check()
        self.assertEqual(self.values("cold"), ["off"])
        self.is_woken(1)

    def test_a_wake_a_day_ago_is_not_in_it(self):
        self.off()
        self.check()
        self.go(2)
        self.woken()
        self.check()
        self.go(23.5)
        self.is_woken(1)
        self.go(1.5)
        self.is_woken(0, 0)

    def test_one_that_stopped_after_its_wake_is_measured_too(self):
        self.off()
        self.check()
        self.go(2)
        self.woken()
        self.sessions()
        self.check()
        self.assertEqual((self.values("cold"), self.values("woken")), (["off"], ["off"]))
        self.assertEqual(self.lines()[-1]["held"], "off")

    def test_a_check_again_with_nothing_new_writes_no_file_anew(self):
        self.off()
        self.check()
        with mock.patch.object(cachewarmer, "note_steps") as note:
            self.go(minutes=15)
            self.check()
        note.assert_not_called()


class Parked(Case):
    def parked(self):
        self.park()
        self.check()
        self.go(5)

    def is_his(self):
        self.assertEqual((self.values("cold"), self.values("woken")), (["parked"], ["parked"]), self.lines())
        self.is_woken(1)

    def test_a_minute_check_ends_the_park_before_the_reply(self):
        self.parked()
        self.types()
        self.short()
        self.reply(**BIG)
        self.check()
        self.is_his()

    def test_a_minute_check_ends_it_after_the_reply(self):
        self.parked()
        self.types()
        self.reply(**BIG)
        self.go(minutes=0.05)
        self.short()
        self.agents()                        # and what comes after it is no wake
        self.reply()
        self.check()
        self.is_his()

    def test_the_check_that_measures_the_reply_ends_it(self):
        self.parked()
        self.types()
        self.reply(**BIG)
        self.go(minutes=5)
        self.check()
        self.is_his()

    def test_a_check_ends_it_while_he_is_answered(self):
        self.parked()
        self.types()
        self.activity("working")
        self.check()
        self.assertEqual(self.lines()[-1].get("held"), "parked")
        self.go(minutes=5)
        self.reply(**BIG)
        self.activity("idle")
        self.go(minutes=5)
        self.check()
        self.is_his()


class Ended(Case):
    """An Off or a park ends once; what is changed after that is no word of the replies between."""

    def itself(self):
        """The README's own command for a lead, run by the lead."""
        with mock.patch.dict("os.environ", {"RLM_SESSION_ID": ME}):
            self.ran("register", "--purpose", "lead of x", "--when-idle", "warm")

    def noted(self, stop, hours=30):
        stop()
        self.check()
        self.go(hours)
        self.check()
        self.go(minutes=2)

    def test_a_lead_registers_itself_after_the_owner_switched_it_on(self):
        for stop, word in ((self.off, "off"), (self.park, "parked")):
            with self.subTest(word=word):
                self.noted(stop)
                self.on()
                self.types()
                self.reply("", tool=True, usd=4.0, **BIG)
                self.itself()
                self.reply()
                self.check()
                self.assertEqual(self.values("cold")[-1], word)
                self.is_woken(0)
                self.go(2)
                self.reply()

    def test_a_wake_before_the_switch_still_counts_when_the_lead_registers_after_it(self):
        self.noted(self.off)
        self.woken(usd=4.0)
        self.on()
        self.types()
        self.reply()
        self.itself()
        self.check()
        self.is_woken(1, 4)

    def test_switched_on_off_and_on_again_between_two_checks(self):
        self.noted(self.off)
        self.on()
        self.types()
        self.reply(usd=4.0, **BIG)
        self.off()
        self.on()
        self.check()
        self.is_woken(0)

    def test_switches_from_before_the_last_check_do_not_hide_a_wake(self):
        self.off()
        self.on()
        self.noted(self.off)
        self.woken(usd=4.0)
        self.on()
        self.check()
        self.is_woken(1, 4)

    def test_a_switch_the_log_no_longer_has_is_not_guessed(self):
        self.noted(self.off)
        self.woken(usd=4.0)
        self.on()
        (self.home / "cachewarmer.log").unlink()
        self.check()
        self.is_woken(0)

    def test_a_session_named_anew_after_the_switch(self):
        self.noted(self.off)
        self.on()
        self.types()
        self.reply(usd=4.0, **BIG)
        self.listed["quiet"]["sessionName"] = "lead of x"
        self.sessions(*self.listed.values())
        self.itself()
        self.check()
        self.assertEqual(self.values("woken"), [])

    def his_turns(self):
        self.types()
        self.reply(usd=4.0, **BIG)
        for _ in range(3):
            self.go(minutes=2)
            self.types()
            self.reply()

    def test_only_the_first_of_his_turns_is_a_wake_of_a_parked_session(self):
        self.noted(self.park)
        self.his_turns()
        self.check()
        self.is_woken(1, 4)

    def test_so_it_is_when_a_minute_check_ended_the_park_and_the_lead_registers_itself(self):
        self.noted(self.park)
        self.types()
        self.short()
        self.reply(usd=4.0, **BIG)
        self.go(minutes=2)
        self.types()
        self.reply()
        self.itself()
        self.check()
        self.is_woken(1, 4)

    def test_so_it_is_when_the_session_stops_before_the_next_check(self):
        self.noted(self.park)
        self.his_turns()
        self.sessions()
        self.check()
        self.assertEqual(self.values("woken"), ["parked"])
        self.assertFalse({"held", "unwarmed"} & self.lines()[-1].keys())
        self.go(1)                           # and it is back
        self.sessions(*self.listed.values())
        self.woken()
        self.check()
        self.is_woken(1, 4)

    def test_an_agents_wake_before_he_types_counts_too(self):
        self.noted(self.park)
        self.woken(usd=3.0)
        self.go(minutes=2)
        self.his_turns()
        self.check()
        self.is_woken(2, 7)

    def long_turn(self):
        """The rebuild that answers him opens a turn that writes more than is read of a log's end."""
        self.reply("", tool=True, usd=4.0, **BIG)
        for number in range(6):
            self.go(minutes=0.1)
            self.wrote("quiet", self.result(str(number), "x" * 1_000_000, at=self.now))
            self.reply("", tool=True, usd=0.1)
        self.reply(usd=0.1)

    def test_a_long_turn_after_his_message_hides_neither_it_nor_the_wake(self):
        for ended in ("minute check", "check at work", "this check"):
            for again in (False, True):
                with self.subTest(ended=ended, again=again):
                    self.noted(self.park)
                    self.types()
                    if ended == "minute check":
                        self.short()
                    elif ended == "check at work":
                        self.activity("working")
                        self.check()
                    self.long_turn()
                    self.activity("idle")
                    if again:
                        self.go(minutes=2)
                        self.types()
                        self.reply(usd=0.5)
                    self.check()
                    self.is_woken(1, 4)
                    self.assertNotIn(ME, json.loads((self.home / "state.json").read_text(encoding="utf-8"))["parked"])
                    self.agents()            # the park is over
                    self.reply()
                    self.check()
                    self.is_woken(1, 4)

    def test_he_is_answered_while_a_check_runs(self):
        self.noted(self.park)
        real = cachewarmer.read_allowance

        def meanwhile(*args):
            self.types()
            self.reply(usd=0.5)
            return real(*args)
        with mock.patch.object(cachewarmer, "read_allowance", meanwhile):
            self.check()
        self.assertFalse({"held", "unwarmed"} & self.lines()[-1].keys())
        self.short()
        self.go(minutes=4)
        self.agents()
        self.reply(usd=0.5)
        self.check()
        self.is_woken(1, 0.5)

    def test_he_types_while_a_check_runs_and_is_answered_after_it(self):
        self.noted(self.park)
        real = cachewarmer.read_allowance

        def meanwhile(*args):
            self.types()
            return real(*args)
        with mock.patch.object(cachewarmer, "read_allowance", meanwhile):
            self.check()
        self.reply(usd=4.0, **BIG)
        self.agents()
        self.reply()
        self.check()
        self.is_woken(1, 4)


class OtherReasons(Case):
    def over(self):
        """Quiet past what its pings pay for (17 hours), the last ping answered before that."""
        self.reply()
        since = self.now
        self.go(17)
        at = self.now
        self.agents(test_measure.PING)
        self.reply("CacheWarmed", usd=0.32)
        (self.home / "pings.json").write_text(json.dumps({ME: {"at": at.isoformat(), "since": since.isoformat()}}),
                                              encoding="utf-8")
        self.go(minutes=50)
        self.check()

    def test_kept_warm_to_its_limit(self):
        self.over()
        self.assertEqual(self.values("unwarmed"), ["over limit"])
        self.go(5)
        self.woken()
        self.check()
        self.assertEqual(self.values("cold"), ["over limit"])
        self.is_woken(0)

    def test_over_the_limit_and_then_off_is_woken_while_off(self):
        for on in (False, True):
            with self.subTest(on=on):
                before = len(self.values("cold"))
                self.over()
                self.go(3)
                self.off()
                self.check()
                self.go(3)
                self.woken()
                if on:
                    self.on()
                self.check()
                self.assertEqual(self.values("cold")[before:], ["over limit"])
                self.is_woken(1)
                self.go(30)
                self.on()

    def test_a_far_wait(self):
        for minute in (False, True):
            with self.subTest(minute=minute):
                self.minute_pings.return_value = minute
                before = len(self.values("cold"))
                self.reply()
                self.ran("wait", "--until", (self.now + timedelta(hours=40)).isoformat(), "--for", "the job", "--id", ME,
                         "--by", "Eve")
                self.check()
                self.assertEqual(self.lines()[-1]["unwarmed"], "far wake")
                self.go(40)
                sent = len(self.sent())
                self.short() if minute else self.check()
                [call] = self.sent()[sent:]
                self.agents(call[3])
                self.reply(**BIG)
                self.go(minutes=10)
                self.check()
                self.assertEqual(self.values("cold")[before:], ["far wake"])
                self.is_woken(0)

    def test_unknown(self):
        self.woken()                         # no check has seen the session yet, and its first reply is one
        self.log_of("other")
        self.reply(name="other", **BIG)
        self.check()
        self.reply("", tool=True)
        self.go(minutes=1)
        self.wrote("quiet", self.line(self.now, "compaction", tokensBefore=300_000))
        self.go(minutes=5)
        self.reply(**BIG)
        self.check()
        self.assertEqual((self.values("cold"), self.values("cold", "other")), (["unknown", "compacted"], ["unknown"]))

    def test_a_reply_that_came_after_the_list_is_not_judged_by_what_was_before_it(self):
        """Quiet for 30 hours when the check began, it is woken while the check runs."""
        self.go(30)
        real = cachewarmer.read_allowance

        def meanwhile(*args):
            self.add("quiet", self.agent("look", at=self.now), self.step("ok", at=self.now, **BIG))
            return real(*args)
        with mock.patch.object(cachewarmer, "read_allowance", meanwhile):
            self.check()
        self.assertNotIn("unwarmed", self.lines()[-1])

    def test_a_five_minute_cache_lapses_after_five_minutes(self):
        self.reply(short=True)
        self.go(minutes=8)
        self.off()                           # its cache was gone by then
        self.check()
        self.go(1)
        self.woken()
        self.check()
        self.assertEqual(self.values("cold"), ["5-minute cache"])
        self.is_woken(1)

    def test_a_session_on_the_5_minute_cache_says_so_in_the_day_whether_a_check_came_between_or_not(self):
        for between in (False, True):
            before = len(self.values("cold"))
            self.reply(short=True)
            self.go(minutes=1)
            if between:
                self.check()
                self.assertEqual(self.lines()[-1].get("unwarmed"), "5-minute cache")
            self.go(minutes=30)
            self.reply(short=True, **BIG)
            self.check()
            self.assertEqual(self.values("cold")[before:], ["5-minute cache"], between)


class PausedOrBusy(Case):
    """Everything paused, or one long tool call: known reasons, and `doctor` does not name the session."""

    def pause(self, hours=11.0):
        self.ran("pause", "--until", (self.now + timedelta(hours=hours)).isoformat(), "--by", "Eve")

    def checks(self, hours):
        """A check each 15 minutes."""
        for _ in range(round(hours * 4)):
            self.go(minutes=15)
            self.check()

    def named(self):
        """What doctor says a day later."""
        with mock.patch.object(cachewarmer, "local_now", lambda: self.now + timedelta(days=1)):
            [(passed, line)] = cachewarmer._went_cold()
        self.assertTrue(passed)
        return line.split(": ")[1]

    def is_cold(self, *words, named="none"):
        self.check()
        self.assertEqual(self.values("cold"), list(words), self.lines())
        self.assertEqual(self.named(), named)

    def test_cold_in_a_pause_over_night_and_the_day_file_says_it(self):
        self.go(13)
        self.reply()
        self.go(minutes=10)
        self.pause(10.8)
        self.checks(11)
        self.assertEqual((self.values("unwarmed"), self.values("held")), (["paused"], []))
        self.go(minutes=20)
        self.woken()
        self.is_cold("paused")
        self.assertEqual(self.values("woken"), [])
        date = self.now.date().isoformat()
        self.go(24)
        self.check()
        day = json.loads((self.home / "daily" / f"{date}.json").read_text(encoding="utf-8"))
        self.assertEqual([one["why"] for lead in day["leads"] for one in lead.get("cold", ())], ["paused"])

    def test_a_pause_that_ends_in_the_last_two_minutes_is_the_reason(self):
        self.minute_pings.return_value = True
        self.go(minutes=10)
        self.pause()
        self.checks(0.5)
        self.go(minutes=18)
        self.ran("resume", "--by", "Eve")
        self.check()
        self.go(2)
        self.woken()
        self.is_cold("paused")

    def test_a_pause_that_ends_in_time_for_a_ping_leaves_nothing(self):
        self.pause()
        self.checks(0.25)
        self.assertEqual(self.values("unwarmed"), ["paused"])
        self.ran("resume", "--by", "Eve")
        self.checks(0.25)
        self.assertEqual(self.values("unwarmed"), [])

    def test_a_pause_no_check_had_noted_counts_only_if_it_was_set_before_the_lapse(self):
        for after, word, named in ((50, "paused", "none"), (70, "unknown", "quiet")):
            with self.subTest(after=after):
                self.reply()
                before = len(self.values("cold"))
                self.go(minutes=after)
                self.pause(3)
                self.go(minutes=30)
                self.check()
                self.go(minutes=30)
                self.woken()
                self.check()
                self.assertEqual(self.values("cold")[before:], [word])
                self.assertEqual(self.named(), named)
                self.ran("resume", "--by", "Eve")

    def test_a_long_tool_call(self):
        self.reply("", tool=True)
        self.activity("working")
        self.checks(2)
        self.assertEqual(self.values("unwarmed"), ["busy"])
        self.reply(**BIG)
        self.is_cold("busy")

    def test_a_turn_that_began_after_the_lapse_is_not_the_reason(self):
        self.go(minutes=70)
        self.agents()
        self.activity("working")
        self.check()
        self.go(minutes=5)
        self.reply(**BIG)
        self.is_cold("unknown", named="quiet")

    def test_busy_takes_no_reason_away(self):
        self.off()
        self.check()
        self.activity("working")
        self.on()
        self.checks(2)
        self.reply(**BIG)
        self.is_cold("off")

    def test_the_5_minute_cache_stays_the_reason(self):
        for stop in (self.pause, lambda: self.activity("working")):
            for between in (False, True):
                for running in (True, False):
                    with self.subTest(between=between, running=running):
                        before = len(self.values("cold"))
                        self.reply("", tool=True, short=True)
                        stop()
                        if not running:
                            self.sessions()
                        self.go(minutes=2)
                        if between:
                            self.check()
                        self.go(minutes=70)
                        self.check()
                        self.reply(short=True, **BIG)
                        self.check()
                        self.assertEqual(self.values("cold")[before:], ["5-minute cache"])
                        self.assertEqual(self.named(), "none")
                        self.ran("resume", "--by", "Eve")
                        self.activity("idle")

    def test_off_on_the_5_minute_cache_and_off_in_a_pause_stay_off(self):
        for short in (False, True):
            with self.subTest(short=short):
                before = len(self.values("cold"))
                self.reply(short=short)
                self.pause()
                self.off()
                self.check()
                self.checks(2)
                self.woken(short=short)
                self.check()
                self.assertEqual(self.values("cold")[before:], ["off"])
                self.assertEqual(self.values("woken")[-1:], ["off"])
                self.ran("resume", "--by", "Eve")
                self.on()


class Compacted(Case):
    """The first reply after a compaction, by whether the cache still lived."""

    def compacts(self, after=1.0):
        self.go(minutes=after)
        self.wrote("quiet", self.line(self.now, "compaction", tokensBefore=300_000))

    def test_a_warm_one_in_one_check_or_in_two_and_the_day_file_says_it(self):
        for between in (False, True):
            with self.subTest(between=between):
                before = len(self.values("cold"))
                self.reply()
                self.check()
                self.compacts()
                if between:
                    self.check()
                self.go(minutes=2)
                self.reply(usd=2.0, **BIG)
                self.check()
                self.check()
                self.assertEqual(self.values("cold")[before:], ["compacted"])
                self.assertEqual(self.lines()[-1]["kind"], "rebuild")
        date = self.now.date().isoformat()
        self.go(24)
        self.check()
        day = json.loads((self.home / "daily" / f"{date}.json").read_text(encoding="utf-8"))
        [lead] = [lead for lead in day["leads"] if lead["id"] == ME]
        self.assertEqual([(one["why"], one["usd"]) for one in lead["cold"]], [("compacted", 2.0)] * 2)
        self.assertEqual(lead["today"]["rebuilds"], 2)

    def test_only_the_first_reply_after_it(self):
        self.compacts()
        self.compacts()                      # twice, and one reply
        self.reply(**BIG)
        self.reply(**BIG)                    # the cache lived, and no compaction came between
        self.off()
        self.check()
        self.go(2)
        self.woken()
        self.check()
        self.assertEqual(self.values("cold"), ["compacted", "unknown", "off"])

    def test_a_first_reply_that_is_no_rebuild_leaves_nothing_for_the_next(self):
        self.compacts()
        self.reply(read=20_000, write=100)
        self.reply(**BIG)
        self.check()
        self.assertEqual(self.values("cold"), ["unknown"])

    def test_a_cache_that_lapsed_before_it_or_after_it_keeps_its_reason(self):
        for quiet, then, off, word in ((120, 2, False, "unknown"), (120, 2, True, "off"),
                                       (50, 20, False, "compacted"), (50, 20, True, "compacted")):
            with self.subTest(quiet=quiet, then=then, off=off):
                before = len(self.values("cold"))
                self.on()
                self.reply()
                if off:
                    self.off()
                    self.check()
                self.compacts(quiet)
                self.go(minutes=then)
                self.reply(**BIG)
                self.check()
                self.assertEqual(self.values("cold")[before:], [word])

    def test_a_five_minute_cache_has_lapsed_after_six(self):
        self.reply(short=True)
        self.compacts()
        self.go(minutes=5)
        self.reply(short=True, **BIG)
        self.compacts()
        self.go(minutes=2)
        self.reply(short=True, **BIG)
        self.check()
        self.assertEqual(self.values("cold"), ["5-minute cache", "compacted"])


class Broken(Case):
    """A restart or a change of model takes the cache at that moment: the rebuild after it says so, however late it comes."""
    FABLE, OPUS = "claude-fable-5-2", "claude-opus-5-6"

    def restarts(self, status="active", after=5.0):
        self.go(minutes=after)
        self.wrote("quiet", self.line(self.now, "session_state", state={"status": status}))

    def compacts(self, after=1.0):
        self.go(minutes=after)
        self.wrote("quiet", self.line(self.now, "compaction", tokensBefore=300_000))

    def changes(self, model, after=1.0):
        self.go(minutes=after)
        self.wrote("quiet", self.line(self.now, "model_change", provider="anthropic", modelId=model))

    def fails(self):
        self.go(minutes=1)
        self.wrote("quiet", self.line(self.now, message={
            "role": "assistant", "model": self.FABLE, "stopReason": "error", "content": [],
            "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "cost": {"total": 0}}}))

    def rebuilt(self, word, minutes=0.0, **more):
        """The rebuild that comes now has this reason, and none is left for the one right after it."""
        self.go(minutes=minutes)
        self.reply(**{**BIG, "model": self.FABLE, **more})
        self.check()
        self.assertEqual(self.lines()[-1]["cold"], word, self.lines()[-1])
        self.reply(**{**BIG, "model": self.FABLE, **more})
        self.check()
        self.assertEqual(self.lines()[-1]["cold"], "unknown")

    def test_a_restart_in_one_check_or_in_two_and_the_day_file_says_it(self):
        for later in (50, 5 * 60):
            for between in (False, True):
                for off in (False, True):
                    with self.subTest(later=later, between=between, off=off):
                        self.on()
                        self.reply(model=self.FABLE)
                        self.restarts()
                        self.restarts(after=0.1)             # two in a row are common
                        if off:
                            self.off()
                        if between:
                            self.check()
                        self.rebuilt("restarted", later)
        date = self.now.date().isoformat()
        self.go(24)
        self.check()
        day = json.loads((self.home / "daily" / f"{date}.json").read_text(encoding="utf-8"))
        self.assertIn("restarted", [one["why"] for lead in day["leads"] for one in lead.get("cold", ())])

    def test_the_log_of_a_crash(self):
        """The ping that came 55 minutes after the last request read 500 tokens and wrote the rest."""
        self.reply(read=79_500, write=1000, model=self.OPUS)
        self.restarts(after=5)
        self.go(minutes=50)
        self.agents(PING)
        self.reply(read=500, write=80_000, usd=0.64, model=self.OPUS)
        self.check()
        self.assertEqual((self.lines()[-1]["cold"], self.lines()[-1]["by_ping"]), ("restarted", True))

    def test_a_change_of_model(self):
        self.reply(model=self.FABLE)
        self.changes(self.OPUS)
        self.rebuilt("other model", 5, model=self.OPUS)
        self.changes(self.FABLE)
        self.rebuilt("other model", 5 * 60)

    def test_a_change_taken_back_in_one_check_or_in_two_is_none(self):
        for between in (False, True):
            with self.subTest(between=between):
                self.reply(model=self.OPUS)
                self.changes(self.FABLE)
                if between:
                    self.check()
                self.changes(self.OPUS)
                self.rebuilt("unknown", 5, model=self.OPUS)

    def test_a_change_with_no_line_that_says_so_counts_at_the_reply(self):
        self.reply(model=self.FABLE)
        self.rebuilt("other model", 10, model=self.OPUS)
        self.rebuilt("unknown", 70)          # the hour had passed by then
        self.reply()                         # a reply that names no model tells nothing
        self.rebuilt("unknown", 10, model=self.OPUS)

    def test_a_cache_that_had_lapsed_before_the_break_keeps_its_reason(self):
        for breaks in (self.compacts, self.restarts, lambda: self.changes(self.OPUS)):
            for off, word in ((False, "unknown"), (True, "off")):
                with self.subTest(off=off):
                    self.on()
                    self.reply(model=self.FABLE)
                    if off:
                        self.off()
                        self.check()
                    self.go(2)
                    breaks()
                    self.reply(**BIG, model=self.OPUS)
                    self.check()
                    self.assertEqual(self.lines()[-1]["cold"], word)

    def test_the_first_of_several_breaks_counts(self):
        self.reply(model=self.FABLE)
        self.compacts()
        self.restarts()
        self.changes(self.OPUS)
        self.rebuilt("compacted", 5, model=self.OPUS)
        self.changes(self.FABLE)
        self.restarts()
        self.changes(self.OPUS)              # the first one is taken back, the restart stays
        self.rebuilt("restarted", 5, model=self.OPUS)

    def test_what_breaks_nothing(self):
        path = self.log_of("new", self.line(self.now, "session_state", state={"status": "active"}))
        self.assertTrue(path.exists())
        self.reply(name="new", **BIG)        # it began with that line, and this is its first reply
        self.check()
        self.assertEqual(self.values("cold", "new"), ["unknown"])
        self.reply(model=self.FABLE)
        self.restarts("archived")
        self.wrote("quiet", self.line(self.now, "session_state", state="active"))
        self.wrote("quiet", self.line(self.now, "model_change", modelId=None))
        self.rebuilt("unknown", 5)

    def test_a_failed_request_and_the_steps_of_a_compaction_clear_nothing(self):
        self.reply(model=self.FABLE)
        self.restarts()
        self.fails()
        self.check()
        used = {"input": 4, "output": 100, "cacheRead": 0, "cacheWrite": 90_000, "cost": {"total": 1.0}}
        self.wrote("quiet", self.line(self.now, "custom", customType="model_usage", data={"usage": used}))
        self.go(minutes=1)
        self.wrote("quiet", self.line(self.now, "compaction", tokensBefore=300_000, usage=used))
        self.check()
        self.rebuilt("restarted", 5)

    def test_a_log_that_is_read_anew_brings_no_break_along(self):
        self.reply(model=self.FABLE)
        self.restarts()
        self.check()
        self.log_of("quiet", first=json.dumps({"type": "session", "id": "anew"}))
        self.reply(**BIG, model=self.FABLE)
        self.check()
        self.assertEqual(self.lines()[-1]["cold"], "unknown")

    def test_a_line_of_the_steps_has_no_new_key(self):
        self.reply(model=self.FABLE)
        self.rebuilt("unknown", 5)
        keys = set(self.lines()[-2])
        self.restarts()
        self.rebuilt("restarted", 5)
        self.assertEqual(set(self.lines()[-2]), keys)


class Handover(Case):
    def test_the_off_a_handover_copies_does_not_reach_back(self):
        self.off()
        self.check()
        self.go(24)
        self.start("next")
        for _ in range(2):
            self.agents(name="next")
            self.reply(name="next")
        self.ran("handover", ME, NEXT, "--by", "Eve")
        self.check()
        self.assertEqual((self.row("next")["reason"], self.count("next")), ("off", NONE))
        self.go(minutes=10)
        self.woken(name="next")
        self.check()
        self.assertEqual(self.count("next")["count"], 1)


class Before(Case):
    """A home as the version before left it."""

    def older(self):
        """Its lines and its marks as they were: no line has a new key."""
        for path in (self.home / "daily").glob("*.steps.jsonl"):
            lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            for line in lines:
                for key in ("unwarmed", "held", "cold", "woken"):
                    line.pop(key, None)
            path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    def test_the_first_check_looks_back(self):
        for later, why in ((0, "off"), (3 * 24, "unknown")):
            with self.subTest(later=later):
                before = len(self.values("cold"))
                self.on()
                self.reply()
                self.check()
                self.go(later)
                self.off()
                self.older()
                self.go(5 * 24 - later)
                self.check()
                self.go(1)
                self.woken()
                self.check()
                self.assertEqual(self.values("cold")[-1:], [why])
                self.is_woken(1)
                self.go(30)

    def test_lines_that_do_not_parse_stay(self):
        self.check()
        [path] = (self.home / "daily").glob("*.steps.jsonl")
        with path.open("ab") as handle:
            handle.write(b'{"id": "durable-quiet", "at": "junk"}\n[1]\n\xff{"torn')
        self.off()
        self.check()
        data = path.read_bytes()
        self.assertNotIn("failed", self.log())
        self.assertTrue(data.endswith(b'{"id": "durable-quiet", "at": "junk"}\n[1]\n\xff{"torn'), data)
        self.assertIn(b'"held": "off"', data)
        self.assertEqual(self.count(), NONE)
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])


class Shown(Case):
    def test_a_t3_thread_is_not_measured(self):
        self.start("worker", firstMessage="<t3_code_instructions>\nyou are a worker")
        self.start("switched", firstMessage="<t3_code_instructions>\nyou are a worker")
        self.off("durable-worker")
        self.on("durable-switched")
        self.check()
        self.go(2)
        self.woken("worker")
        self.check()
        self.assertEqual((self.count("worker"), self.count("switched"), self.count()), (None, None, NONE))

    def test_the_day_file_says_why_for_every_rebuild(self):
        self.start("other")
        self.off()
        self.check()
        self.go(2)
        self.woken(usd=4.0)
        self.go(minutes=5)
        self.woken(usd=3.0)
        self.check()
        [path] = (self.home / "daily").glob("*.steps.jsonl")          # a line of the version before has no reason
        path.write_text(path.read_text(encoding="utf-8").replace(', "cold": "unknown"', ""), encoding="utf-8")
        date = self.now.date().isoformat()
        self.go(24)
        self.check()
        day = json.loads((self.home / "daily" / f"{date}.json").read_text(encoding="utf-8"))
        leads = {lead["id"]: lead for lead in day["leads"]}
        cold = leads[ME]["cold"]
        self.assertEqual([(one["why"], one["usd"]) for one in cold], [("off", 4.0), ("unknown", 3.0)])
        self.assertEqual([one["at"] for one in cold], [line["at"] for line in self.lines()[-2:]])
        self.assertEqual(len(cold), leads[ME]["today"]["rebuilds"])
        self.assertNotIn("cold", leads["durable-other"])


class Lines(Case):
    """What a log may hold beside messages and replies."""
    SIGNAL = f"{cachewarmer.COMPACT_SIGNAL}\nYour context is 200k."

    def restart(self):
        self.go(minutes=0.01)
        self.wrote("quiet", self.line(self.now, "session_state", state={"status": "active"}))

    def nobody(self, kind):
        """A message that nobody wrote. Returns its time."""
        self.go(minutes=0.01)
        self.wrote("quiet", self.line(self.now, "custom_message", customType=kind, content="go on"))
        return self.now.isoformat()

    def breaks_off(self, tokens=50_000, usd=0.25):
        """A request that failed, having counted its prompt (or nothing) and used no cache."""
        self.go(minutes=0.01)
        line = json.loads(self.step("", at=self.now, read=0, write=0, out=0, usd=usd))
        line["message"].update(stopReason="error")
        line["message"]["usage"]["input"] = tokens
        self.wrote("quiet", json.dumps(line))

    def last(self, *keys):
        self.check()
        return tuple(self.lines()[-1].get(key) for key in keys)

    def saved_so_far(self):
        return cachewarmer.saved_on(self.now.date().isoformat())[ME]


class ACrashInsideATurn(Lines):
    def test_a_wake_after_it_is_counted_as_after_a_turn_that_had_ended(self):
        for tool in (True, False):
            with self.subTest(tool=tool):
                self.types()
                self.reply("", tool=tool)
                self.go(minutes=5)
                self.restart()
                self.off()
                self.go(minutes=15)
                self.check()
                before = self.count()["count"]
                self.go(minutes=20)
                self.agents()
                asked = self.now.isoformat()
                self.reply(**BIG)
                self.assertEqual(self.last("cold", "turn", "woken"), ("restarted", asked, "off"))
                self.is_woken(before + 1)
                self.on()

    def test_a_ping_after_it_opens_a_turn_of_its_own(self):
        self.types()
        self.reply("", tool=True)
        self.restart()
        self.go(minutes=50)
        self.agents(PING)
        asked = self.now.isoformat()
        self.reply("CacheWarmed", **BIG)
        self.assertEqual(self.last("opened", "turn", "asked_at"), ("ping", asked, asked))

    def test_a_reply_broken_off_before_it_counted_anything_ends_its_turn_too(self):
        self.types()
        self.reply("", tool=True)
        self.go(minutes=0.01)
        line = json.loads(self.step("", tool=True, at=self.now, read=0, write=0, out=0, usd=0))
        line["message"].update(stopReason="aborted")
        line["message"]["usage"]["input"] = 0
        self.wrote("quiet", json.dumps(line))
        self.types()
        asked = self.now.isoformat()
        self.reply()
        self.assertEqual(self.last("opened", "turn", "asked_at"), ("real", asked, asked))


class NobodyWroteIt(Lines):
    KINDS = ("goal_context", "heartbeat_prompt", "async_bash_completion")

    def test_a_goal_of_its_own_opens_a_turn_of_work_after_a_signal(self):
        self.agents(self.SIGNAL)
        self.reply("noted")
        for kind in self.KINDS:
            with self.subTest(kind):
                asked = self.nobody(kind)
                self.reply("", tool=True)
                self.assertEqual(self.last("opened", "turn", "asked_at"), ("real", asked, asked))
                self.reply()
                self.agents(self.SIGNAL)
                self.reply("noted")

    def test_bookkeeping_between_a_ping_and_its_answer_leaves_it_a_ping(self):
        for kind in cachewarmer.BOOKKEEPING:
            if kind != "goal_context":
                self.agents(PING)
                self.nobody(kind)
                self.reply("CacheWarmed")
                self.assertEqual(self.last("kind", "opened"), ("ping", "ping"), kind)

    def test_into_a_ping_at_work_it_changes_nothing_also_between_two_checks(self):
        for kind in self.KINDS:
            for between in (False, True):
                with self.subTest(kind, between=between):
                    self.types()
                    self.reply()
                    used, settled = self.now, self.saved_now()
                    self.go(minutes=50)
                    self.agents(PING)
                    asked = self.now.isoformat()
                    self.reply("", tool=True, usd=0.25)
                    if between:
                        self.check()
                    self.nobody(kind)
                    self.reply(usd=0.25)
                    self.assertEqual(self.last("opened", "turn", "asked_at"), ("ping", asked, asked))
                    [session] = cachewarmer.list_sessions()[0]
                    self.assertLess(abs(session["last_use"] - used), timedelta(seconds=1))
                    self.assertEqual(self.saved_so_far(), settled)

    def saved_now(self):
        self.check()
        return self.saved_so_far()

    def test_before_the_first_reply_or_after_the_turn_it_is_real(self):
        for kind in self.KINDS:
            for ended in (True, False):
                with self.subTest(kind, ended=ended):
                    self.types()
                    self.reply()
                    self.go(minutes=50)
                    self.agents(PING)
                    if ended:
                        self.reply("CacheWarmed")
                    asked = self.nobody(kind)
                    self.reply()
                    self.assertEqual(self.last("opened", "asked_at"), ("real", asked))

    def test_after_a_request_that_failed_it_opens_a_turn(self):
        self.agents(PING)
        self.reply("", tool=True)
        self.breaks_off(0)
        asked = self.nobody("heartbeat_prompt")
        self.reply()
        self.assertEqual(self.last("opened", "turn"), ("real", asked))


class ItFailedAndUsedNoCache(Lines):
    def breaks(self):
        yield "restarted", self.restart
        yield "compacted", lambda: self.wrote("quiet", self.compaction(usd=None, at=self.now))
        yield "other model", lambda: self.wrote("quiet", self.line(self.now, "model_change", modelId="claude-other-1"))

    compaction = test_measure.CompactionCase.compaction

    def test_the_break_before_it_is_the_reason_of_the_rebuild_after_it(self):
        for tokens in (50_000, 0):
            for between in (False, True):
                for why, broke in self.breaks():
                    with self.subTest(why, tokens=tokens, between=between):
                        self.reply(model="claude-one-1")
                        self.go(minutes=1)
                        broke()
                        self.types()
                        self.breaks_off(tokens)
                        self.assertEqual(self.row("quiet")["reason"], "cold")
                        if between:
                            self.check()
                        self.go(minutes=10)
                        self.reply(model="claude-other-1" if why == "other model" else "claude-one-1", **BIG)
                        self.assertEqual(self.last("kind", "cold"), ("rebuild", why))
                        self.reply(model="claude-one-1")
                        self.check()

    def test_a_compaction_is_measured_by_the_request_that_was_answered(self):
        self.wrote("quiet", self.compaction(usd=None, at=self.now))
        self.breaks_off()
        self.reply(read=0, write=20_000)
        self.check()
        [mark] = json.loads((self.home / "state/offsets.json").read_text(encoding="utf-8"))[ME]["compactions"]
        self.assertEqual(mark["context_after"], 20_002)

    def test_a_ping_that_failed_so_keeps_its_kind_and_its_dollars(self):
        self.check()
        self.go(minutes=50)
        self.agents(PING)
        self.breaks_off(usd=0.25)
        self.assertEqual(self.last("kind", "by_ping", "context", "failed", "usd"), ("ping", True, 50_000, True, 0.25))
        self.reply("CacheWarmed", usd=0.5)
        self.assertEqual(self.last("kind", "failed"), ("ping", None))
        [lead] = self.current()["leads"]
        self.assertEqual((lead["today"]["usd_equiv"]["ping"], lead["today"]["usd_equiv"]["work"]), (0.75, 1.0))
        self.go(3)
        self.assertEqual(self.saved_so_far(), -0.75)

    def test_a_ping_that_failed_after_the_cache_lapsed_counts_too(self):
        """Its request ran over the lapse, which was on the day before."""
        self.now = self.now.replace(hour=22, minute=59)
        self.reply()
        self.now = self.now.replace(hour=23, minute=57)
        self.agents(PING)
        self.go(minutes=6)
        self.breaks_off(usd=0.25)
        self.breaks_off(usd=0.5)
        self.check()
        self.go(3)
        self.assertEqual(self.saved_so_far(), -0.75)

    def test_a_real_request_that_failed_so_settles_no_run_of_pings(self):
        def life(fails):
            self.now = self.now.replace(hour=9, minute=0) + timedelta(days=1)
            self.types()
            self.reply()
            for _ in range(2):
                self.go(minutes=50)
                self.agents(PING)
                self.reply("CacheWarmed", write=0, usd=0.25)
            self.go(minutes=20)
            self.types()
            if fails:
                self.breaks_off()
            self.reply()
            self.check()
            return self.saved_so_far()
        whole = life(False)
        self.assertGreater(whole, 0)
        self.assertEqual(life(True), whole)

    def test_it_renews_nothing_for_one_that_is_off_and_is_no_wake_of_its_own(self):
        self.off()
        self.check()
        self.go(minutes=31)
        self.agents()
        self.breaks_off()
        self.check()
        self.go(minutes=40)
        self.woken()
        self.assertEqual(self.last("cold", "woken"), ("off", "off"))
        self.is_woken(1)

    def test_doctor_names_none_that_lapsed_unless_nothing_says_why(self):
        self.now = self.now.replace(hour=9)
        self.reply()
        self.go(minutes=30)
        self.breaks_off()
        self.go(minutes=40)
        self.reply(**BIG)                                # 70 minutes after the reply before: it did lapse, and no check saw why
        self.check()
        self.assertEqual(self.values("cold"), ["unknown"])
        self.go(24)
        self.assertEqual(cachewarmer._went_cold(), [(True, "went cold yesterday with no known reason: quiet")])


if __name__ == "__main__":
    unittest.main()
