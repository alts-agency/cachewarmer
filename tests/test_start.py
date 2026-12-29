"""One definition of a start
(the daily measurement's), the held register, the hold that ends with a park, the dry run that writes nothing, a ping
that is passed over, the wait text, prime-agent and t3 are fakes."""
import contextlib
import io
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_cold  # noqa: E402
import test_goal  # noqa: E402
import test_pays  # noqa: E402
import test_reborn  # noqa: E402
import test_short  # noqa: E402

ME, ago = test_goal.ME, test_goal.ago
BIG = 150_000


class Case(test_reborn.Case):
    """A session whose log is built here, line by line, as a real one is (every line has its own time)."""

    def stamp(self, minutes_ago):
        return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")

    def user(self, text="go", minutes_ago=300):
        return json.dumps({"type": "message", "timestamp": self.stamp(minutes_ago),
                           "message": {"role": "user", "content": [{"type": "text", "text": text}]}})

    def agent(self, text, minutes_ago=299):
        return json.dumps({"type": "custom_message", "customType": "agent_message", "timestamp": self.stamp(minutes_ago),
                           "details": {"message": text}})

    def reply(self, prompt, tool=False, minutes_ago=298, **usage):
        """A reply that held `prompt` tokens at its start: with a tool call, or with text and none."""
        entry = json.loads(test_short.reply(minutes_ago, test_short.LONG, write=1000, read=prompt - 1002, output=50))
        entry["timestamp"] = self.stamp(minutes_ago)
        entry["message"]["content"] = ([{"type": "toolCall", "id": "1", "name": "bash", "arguments": {}}] if tool
                                       else [{"type": "text", "text": "done"}])
        entry["message"]["usage"].update(usage)
        return json.dumps(entry)

    def log(self, *entries, minutes=6):
        """The one running session, quiet for `minutes`, whose log these lines are."""
        self.sessions(self.session(BIG, minutes, start=None))
        (self.folder / "quiet.jsonl").write_text("\n".join(entries) + "\n", encoding="utf-8")

    def start(self):
        return cachewarmer.start_of(self.row_of(), cachewarmer.load_state())

    def measured(self):
        """What the daily measurement calls the start of this log: `context_after` once it has read all of it."""
        mark = {"file": str(self.folder / "quiet.jsonl"), "offset": 0}
        cachewarmer.read_log(ME, mark, cachewarmer.patterns_of(cachewarmer.load_state()["settings"]))
        return mark["start"]["context_after"] if mark.get("start", {}).get("done") else None

    def bytes_of_state(self):
        path = self.home / "state.json"
        return path.read_bytes() if path.exists() else None


class OneStart(Case):
    """The start is where the daily measurement ends it: the first reply with text and no tool call,
    or the 40th step."""

    def test_a_message_in_the_middle_of_the_first_turn_does_not_fix_a_start_too_small(self):
        self.log(self.user("Read the handoff"), self.reply(40_000, tool=True), self.user("ok go on", 297),
                 self.reply(104_000, minutes_ago=296))
        self.assertEqual((self.start(), self.measured()), (104_000, 104_000))

    def test_a_harness_notice_in_the_middle_is_no_end_of_the_turn_either(self):
        self.log(self.user("big job"), self.reply(20_000, tool=True), self.user("[T3 Code notice] x", 297),
                 self.reply(300_000, minutes_ago=296))
        self.assertEqual((self.start(), self.measured()), (300_000, 300_000))

    def test_a_lead_that_read_its_start_then_worked_300k_in_one_first_turn_is_told(self):
        steps = [self.user("take over")] + [self.reply(60_000 + n * 100, tool=True) for n in range(40)]
        steps += [self.reply(60_000 + n * 40_000, tool=True) for n in range(1, 7)] + [self.reply(300_000, minutes_ago=7)]
        self.log(*steps)
        self.assertEqual((self.start(), self.measured()), (63_900, 63_900))         # the 40th step
        self.assertEqual(self.cold("off")[0], "reborn")

    def test_a_compaction_moves_the_start_to_the_request_after_it_and_not_the_measurements(self):
        ping = cachewarmer.PING_TEXT.replace("{time}", "3:05pm")
        compaction = json.dumps({"type": "compaction", "timestamp": self.stamp(297),
                                 "data": {"usage": {"input": 5, "cacheRead": 0, "cacheWrite": 0, "output": 900}}})
        self.log(self.user(), self.reply(30_000, tool=True), self.agent(ping), self.reply(31_000, minutes_ago=297),
                 compaction, self.reply(60_000, tool=True, minutes_ago=296), self.reply(70_000, minutes_ago=295))
        self.assertEqual((self.start(), self.measured()), (60_000, 70_000))          # a ping's answer is no part of the measured one

    def test_only_a_session_with_under_40_steps_and_no_text_reply_is_under(self):
        self.log(self.user(), *[self.reply(100_000 + n * 10_000, tool=True) for n in range(5)])
        self.assertEqual((self.start(), self.measured()), (None, None))
        self.assertEqual(self.cold("last warm")[0], None)                            # under: nothing said
        self.log(self.user(), *[self.reply(60_000 + n * 1000, tool=True) for n in range(40)])
        self.assertEqual((self.start(), self.measured()), (99_000, 99_000))

    def test_a_reply_with_a_part_left_out_or_empty_is_read_as_the_measurement_reads_it(self):
        entry = json.loads(self.reply(50_000))
        usage = entry["message"]["usage"]
        usage.pop("output")
        usage["cacheRead"] = None
        self.log(self.user(), json.dumps(entry))
        self.assertEqual((self.start(), self.measured()), (usage["input"] + usage["cacheWrite"],) * 2)

    def test_the_log_is_read_only_as_far_as_the_start_needs(self):
        self.log(self.user(), self.reply(80_000), *[self.user("more") for _ in range(300)])
        real, lines = cachewarmer.measure_line, []
        with mock.patch.object(cachewarmer, "measure_line", side_effect=lambda *a: lines.append(1) or real(*a)):
            self.assertEqual(self.start(), 80_000)
        self.assertEqual(len(lines), 2)

    def test_current_json_gives_the_start_the_measurement_gives(self):
        self.log(self.user(), self.reply(40_000, tool=True), self.user("ok", 297), self.reply(104_000, minutes_ago=296))
        lead = cachewarmer.current(cachewarmer.list_sessions()[0], cachewarmer.load_state(),
                                   cachewarmer.local_now())["leads"][0]
        self.assertEqual((lead["start_tokens"], self.measured()), (104_000, 104_000))

    def test_the_size_is_never_in_what_the_row_or_a_text_says(self):
        self.log(self.user(), self.reply(104_000), self.reply(170_000, minutes_ago=6))
        words = [self.cold(way)[1] for way in ("wait", "off", "last warm")]
        shown = json.dumps(cachewarmer.listing()["sessions"])
        for text in (*words, shown, cachewarmer.CARD):
            for size in ("156000", "156,000", "156k"):
                self.assertNotIn(size, text)


class WhileTheStartIsUnknown(Case):
    """Eve's Off line stays due, as while the size is unread, and is not dropped."""

    def test_the_off_line_stays_due_until_the_start_is_known_then_it_is_said(self):
        self.sessions(self.session(BIG, 16, start=None))
        self.off_by_owner()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(20)))
        self.assertEqual(self.tick(), [])
        self.assertIn("off_due", self.state()["handoff"][ME])
        self.sessions(self.session(BIG, 16, start=40_000))
        [text] = self.tick()
        self.assertIn("Compact first. ", text)

    def test_the_other_ways_read_an_unknown_start_as_under(self):
        for way, said in (("wait", None), ("last warm", None)):
            self.assertEqual(self.cold(way, BIG, start=None)[0], said, way)


class WritesNothing(Case):
    """A dry run and `current()` write no state; only the real check keeps a start."""

    def test_a_dry_run_leaves_state_json_byte_for_byte(self):
        self.sessions(self.session(BIG, 16, start=40_000))
        self.off_by_owner()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(20)))
        before = self.bytes_of_state()
        self.assertEqual(cachewarmer.check(dry_run=True, short=True), 0)
        self.assertEqual(self.bytes_of_state(), before)
        self.assertEqual(json.loads(before).get("starts", {}), {})

    def test_current_and_a_park_write_no_start(self):
        self.sessions(self.session(120_000, start=104_000))
        before = self.bytes_of_state()
        cachewarmer.current(cachewarmer.list_sessions()[0], cachewarmer.load_state(), cachewarmer.local_now())
        self.cold("off")
        self.assertEqual(self.bytes_of_state(), before)

    def test_the_real_check_keeps_the_start_once_and_nothing_moves_it(self):
        self.sessions(self.session(120_000, start=104_000))
        running, now = cachewarmer.list_sessions()[0], cachewarmer.local_now()
        cachewarmer.measure(running, cachewarmer.load_state(), now)
        self.assertEqual(self.state()["starts"][ME]["tokens"], 104_000)
        self.sessions(self.session(120_000, start=30_000))                # the head of the log is other now
        cachewarmer.measure(cachewarmer.list_sessions()[0], cachewarmer.load_state(), now)
        self.assertEqual(self.state()["starts"][ME]["tokens"], 104_000)
        self.assertEqual(self.cold("off")[0], None)


class OwnRegisterPark(Case):
    """`register --when-idle park` by the session itself saves the registration and parks nothing."""

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"RLM_SESSION_ID": ME}), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cachewarmer.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_it_keeps_the_wait_notes_no_change_and_parks_nothing_at_any_size(self):
        for context in (50_000, BIG):
            (self.home / "state.json").unlink(missing_ok=True)
            self.sessions(self.session(context))
            self.ran("wait", "--until", "23:59", "--for", "the job")
            code, said, _ = self.cli("register", "--purpose", "lead", "--when-idle", "park")
            self.assertEqual(code, 0, said)
            state = self.state()
            self.assertEqual((ME in state["waits"], ME in state["parked"], ME in state["changes"]), (True, False, False))
            self.assertEqual(state["registered"][ME]["purpose"], "lead")                 # the registration is saved

    def test_after_goal_done_it_says_the_line_and_registers(self):
        self.sessions(self.session(BIG))
        self.goal()
        self.ran("goal", "done")
        code, said, _ = self.cli("register", "--purpose", "lead", "--when-idle", "park")
        self.assertEqual(code, 0, said)
        self.assertTrue(said.startswith(cachewarmer.for_owner(cachewarmer.NO_PARK) + "\nregistered quiet"), said)
        self.assertEqual((ME in self.state()["registered"], ME in self.state()["parked"]), (True, False))

    def test_the_line_is_on_stdout_once_and_a_json_answer_is_the_listing_only(self):
        self.sessions(self.session(BIG))
        code, said, error = self.cli("register", "--purpose", "lead", "--when-idle", "park")
        self.assertEqual((code, error, said.splitlines()[0]), (0, "", cachewarmer.for_owner(cachewarmer.NO_PARK)))
        self.assertEqual(said.count(cachewarmer.for_owner(cachewarmer.NO_PARK)), 1)
        code, said, _ = self.cli("park", ME, "--json")
        self.assertEqual(code, 0)
        self.assertNotIn("held", json.loads(said))
        self.assertEqual(self.state()["parked"], {})

    def test_the_owner_registering_it_parked_does_park_it(self):
        self.sessions(self.session(BIG))
        self.ran("register", "--id", ME, "--purpose", "lead", "--when-idle", "park", "--by", "Eve", own=None)
        self.assertIn(ME, self.state()["parked"])


class PingsPassedOver(test_pays.BreakEven):
    """`ping_billed` takes the newest ping that fits: not one that carried a signal, whose reply called a tool or
    that wrote the cache again."""

    def ping(self, text=None):
        return json.dumps({"type": "custom_message", "customType": "agent_message",
                           "timestamp": datetime.now(timezone.utc).isoformat(),
                           "details": {"message": text or cachewarmer.PING_TEXT.replace("{time}", "3:05pm")}})

    def answer(self, output, tool=False):
        entry = json.loads(test_short.reply(39, test_short.LONG, write=300, read=300_000, read_price=test_pays.READ,
                                            output=output))
        if tool:
            entry["message"]["content"] = [{"type": "toolCall", "id": "1", "name": "bash", "arguments": {}}]
        return json.dumps(entry)

    def limit_of_log(self, *lines):
        before = test_short.reply(41, test_short.LONG, read_price=test_pays.READ)
        self.sessions(self.logged_lines("quiet", 39, before, *lines))
        return self.limit(self.hours(72))

    def test_a_ping_that_landed_on_a_cold_cache_does_not_set_pays_for_ever(self):
        cold = test_short.reply(39, test_short.LONG, write=300_000, read=0, read_price=test_pays.READ, output=20)
        used = test_short.reply(38, test_short.LONG, write=0, read_price=test_pays.READ)
        self.assertEqual(self.limit_of_log(self.ping(), cold, used), 79 * 45)

    def test_a_ping_that_carried_a_signal_is_passed_over_for_the_one_before(self):
        plain = self.limit_of_log(self.ping(), self.answer(20))
        self.assertLess(plain, 79 * 45)                                                # it was counted whole
        signal = f"CacheWarmer: handoff signal, your context is 380k. {cachewarmer.ALTHOUGH} {cachewarmer.PING_TEXT}"
        self.assertEqual(self.limit_of_log(self.ping(), self.answer(20), self.ping(signal), self.answer(4000)), plain)

    def test_a_ping_whose_reply_called_a_tool_is_passed_over_for_the_one_before(self):
        plain = self.limit_of_log(self.ping(), self.answer(20))
        self.assertEqual(self.limit_of_log(self.ping(), self.answer(20), self.ping(), self.answer(4000, tool=True)), plain)

    def test_the_newest_that_fits_is_taken(self):
        quick, long = self.limit_of_log(self.ping(), self.answer(20)), self.limit_of_log(self.ping(), self.answer(4000))
        self.assertGreater(quick, long)
        self.assertEqual(self.limit_of_log(self.ping(), self.answer(4000), self.ping(), self.answer(20)), quick)


class OneOrder(Case):
    """A lead over the first size that goes cold gets the size signal and a cold answer: both ask for the same."""
    def same(self, *texts):
        for text in texts:
            self.assertIn("cachewarmer.py compact begin`", text)
            self.assertNotRegex(text.lower(), "hand ?off|fresh session")

    def test_a_far_wait_and_the_signal_after_it(self):
        self.sessions(self.session(401_000, 16, start=40_000))
        said = self.ran("wait", "--until", test_goal.ago(-30 * 60), "--for", "x")
        [text] = self.tick()
        self.same(said, text)

    def test_the_signal_and_the_line_of_the_owners_off_after_it(self):
        self.sessions(self.session(401_000, 16, start=40_000))
        self.off_by_owner()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(20)))
        [first], [then] = self.tick(), self.tick()
        self.same(first, then)

    def test_both_in_the_last_keep_warm_ping_with_and_without_a_wait(self):
        for waits in ({}, {ME: {"at": ago(60), "until": None, "file": "the-file", "thread": None}}):
            self.forget()
            (self.home / "state.json").unlink(missing_ok=True)
            self.put(settings={"limit_hours": 1.5}, waits=waits)
            self.sessions(self.session(401_000, 55, start=40_000))
            [text] = self.tick()
            self.same(text)
            self.assertEqual(text.count("compact begin`"), 2)


class WaitText(Case):
    """The text at `wait` is about a wait; the last warm ping of a waiting lead keeps the cold wording."""

    def test_wait_says_it_is_going_to_wait_and_the_last_warm_ping_says_it_is_about_to_go_cold(self):
        self.sessions(self.session(BIG))
        said = self.ran("wait", "--until", test_goal.ago(-30 * 60), "--for", "the job")      # far: 30 hours
        self.assertIn("CacheWarmer: you are going to wait at 150k: compact first, this wait stays. Do your audit, then run ", said)
        self.assertNotIn("about to go cold", said)
        state = cachewarmer.load_state()
        words = cachewarmer.cold_words(self.row_of(), state, "last warm waiting", cachewarmer.local_now())[1]
        self.assertTrue(words.startswith("CacheWarmer: you are about to go cold at 150k: compact first, your wait stays."), words)


if __name__ == "__main__":
    unittest.main()
