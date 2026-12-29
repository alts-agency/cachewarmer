"""What the owner types ends a handover and a goal's pause, however far back it is; and a handover parks the new session
only if the old one is still cold."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import tray      # noqa: E402
import test_breaks  # noqa: E402
import test_end  # noqa: E402
import test_short  # noqa: E402

ME, NEXT, THIRD, ago = test_end.ME, test_end.NEXT, "durable-third", test_end.test_pause.ago
DAY = 24 * 60
BIG = cachewarmer.LOG_TAIL + 2 ** 20


class Case(test_end.Case):
    def line(self, line, name="quiet"):
        with (self.folder / f"{name}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def answered(self, minutes_ago, context=470_000, tool=False, name="quiet"):
        """A reply of this size, stamped as Prime stamps it; `tool`: it calls one."""
        line = json.loads(test_short.reply(minutes_ago, test_short.LONG, write=1000, read=context - 1002))
        line["timestamp"] = ago(minutes_ago)
        line["message"]["content"] = [{"type": "toolCall", "id": "t", "name": "bash", "arguments": {}} if tool else
                                      {"type": "text", "text": "Done."}]
        self.line(json.dumps(line), name)

    def much(self, minutes_ago):
        """A tool result longer than the tail."""
        self.written("toolResult", "x" * BIG, minutes_ago)

    def shown(self, key=ME):
        """What `list --json` says of it, and the words of its row in the window."""
        listed = json.loads(self.ran("list", "--json", own=None))
        [row] = [row for row in listed["sessions"] if row["sessionId"] == key]
        size = "top" if (row["context"] or 0) >= listed["context_sizes"][-1] else "amber"
        return row, " ".join(part["text"] for part in tray.sentence(row, tray.state_of(row), size, cachewarmer.local_now()))

    def fresh(self):
        (self.home / "state.json").unlink(missing_ok=True)
        self.forget()

    def two(self, *then, **state):
        """Handed over two days ago; its log then gains what `then` says, and an answer 20 minutes ago."""
        self.fresh()
        self.sessions(self.session(470_000, minutes=2 * DAY + 5), self.session(30_000, minutes=1, name="next"))
        self.put(registered={NEXT: {"purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": ago(2 * DAY),
                                    "handed_from": {"id": ME, "at": ago(2 * DAY), "context": 470_000}}}, **state)
        for step in then:
            step()
        self.answered(20)

    def told(self):
        return [text.split("\n")[0] for text in self.tick()]


class HandedOver(Case):
    def test_the_owners_message_ends_it_and_it_is_told_its_size_once(self):
        def his():
            self.written("user", "go on here", 60)
        for then in ((his,), (his, lambda: self.answered(50, tool=True), lambda: self.much(40))):
            self.two(*then)
            row, words = self.shown()
            self.assertNotIn("handing_off", row)
            self.assertNotIn("handed off", words)
            self.assertEqual(self.told(), [cachewarmer.COMPACT_SIGNAL])
            self.assertEqual(self.told(), [])

    def test_without_it_or_with_an_agents_message_it_stays_handed_off(self):
        for then in ((), (lambda: self.written("agent", "the worker is done", 60),),
                     (lambda: self.written("user", "[T3 Code: a worker says]", 60),),
                     (lambda: self.written("user", "do the handover", 2 * DAY + 1),)):
            self.two(*then)
            row, words = self.shown()
            self.assertEqual(row["handing_off"], "handed off")
            self.assertIn("handed off", words)
            self.assertEqual(self.told(), [])

    def test_one_whose_successor_is_gone_stays_handed_off_too(self):
        self.two()
        self.put(registered={}, handed_over={ME: ago(2 * DAY)})
        self.assertEqual(self.shown()[0]["handing_off"], "handed off")
        self.written("user", "go on here", 10)
        self.assertNotIn("handing_off", self.shown()[0])

    def test_one_that_registers_again_is_a_session_like_any_other_and_is_not_stopped(self):
        for again in (True, False):
            self.fresh()
            self.handed()
            self.assertEqual(self.shown()[0]["handing_off"], "handed off")
            if again:
                self.ran("register", "--purpose", "lead of proj")
                self.assertNotIn("handing_off", self.shown()[0])
                self.assertNotEqual(self.shown()[0]["reason"], "ending")
                self.assertEqual(self.state()["ends"], {})
            for _ in range(3):
                self.tick()
            self.assertEqual(self.stops(), [] if again else [ME])

    def test_one_that_registers_again_with_a_change_that_is_refused_is_not_stopped_either(self):
        self.handed()
        self.edit(lambda state: (state["off"].append(ME),
                                 state["owner_set"].update({ME: {"on": False, "at": ago(1)}})))
        self.run_main("register", "--purpose", "lead of proj")
        self.assertIn(ME, self.state()["registered"])
        self.assertEqual(self.state()["ends"], {})

    def test_a_chain_leaves_each_handed_off_until_its_owner_types_into_it(self):
        self.handed()
        self.sessions(self.session(150_000, minutes=1), self.session(100_000, minutes=1, name="next"),
                      self.session(30_000, minutes=1, name="third"))
        self.ran("handover", NEXT, THIRD, "--by", "Eve", own=None)
        self.assertEqual([self.shown(key)[0].get("handing_off") for key in (ME, NEXT, THIRD)],
                         ["handed off", "handed off", None])
        state = cachewarmer.load_state()
        self.assertFalse(cachewarmer.word_counts(state, ME, ago(5)))
        self.assertFalse(cachewarmer.word_counts(state, NEXT, ago(5)))
        self.written("user", "go on here", -0.01)
        self.assertEqual([self.shown(key)[0].get("handing_off") for key in (ME, NEXT)], [None, "handed off"])
        self.assertFalse(cachewarmer.word_counts(cachewarmer.load_state(), ME, ago(5)))

    def test_one_that_gets_its_work_back_is_not_stopped(self):
        self.handed()
        self.ran("handover", NEXT, ME, "--by", "Eve", own=None)
        self.assertEqual(list(self.state()["ends"]), [NEXT])
        self.assertEqual([self.shown(key)[0].get("handing_off") for key in (ME, NEXT)], [None, "handed off"])


class Ended(Case):
    """The check has stopped the old session and put it in `off`; then it runs again."""
    MARK = {"what": "set off", "by": "CacheWarmer after a handover", "at": ago(2 * DAY - 10)}
    ROW = "off, by CacheWarmer after a handover"

    def stopped(self, registered=True):
        """By the real commands and one check; then `quiet` is listed again."""
        self.fresh()
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"))
        if registered:
            self.ran("register", "--purpose", "lead of proj")
        self.word()
        self.ran("handover", ME, NEXT, "--by", "Eve", own=None)
        self.tick()
        self.assertIn(ME, self.state()["off"])
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"))

    def ended(self, *then, **state):
        self.two(*then, off=[ME], changes={ME: self.MARK}, **state)

    def his(self):
        self.written("user", "go on here", 60)

    def is_off(self):
        return ME in self.state()["off"]

    def test_what_the_owner_types_switches_it_on_again(self):
        self.stopped()
        self.written("user", "go on here", -0.01)
        self.answered(-0.02)
        self.tick()
        row, words = self.shown()
        self.assertEqual((self.is_off(), row["state"], row["warm"], bool(row["next_ping"])), (False, "idle", True, True))
        self.assertNotIn("off", words)
        change = self.state()["changes"][ME]
        self.assertEqual((change["what"], change["by"]), ("set on", "Eve"))
        self.assertNotIn(ME, self.state()["owner_set"])
        self.tick()
        self.assertEqual(len(self.lines("change: set on quiet by Eve")), 1)

    def test_one_ended_two_days_ago_is_told_its_size_once(self):
        self.ended(self.his)
        self.assertEqual(self.told() + self.told(), [cachewarmer.COMPACT_SIGNAL])
        self.assertEqual(self.told(), [])

    def test_without_the_owners_message_it_stays_off(self):
        for then in ((), (lambda: self.written("agent", "the worker is done", 60),)):
            self.ended(*then)
            for _ in range(3):
                self.assertEqual(self.told(), [])
            self.assertTrue(self.is_off())
            self.assertIn(self.ROW, self.shown()[1])

    def test_the_owners_own_switch_decides_and_stays(self):
        for on in (False, True):
            switch = {ME: {"on": on, "at": ago(3 * DAY)}}
            self.ended(self.his, owner_set=switch)
            self.told()
            self.assertEqual(self.is_off(), not on)
            self.assertEqual(self.state()["owner_set"], switch)

    def test_a_switch_made_while_the_check_runs_stays(self):
        self.ended(self.his)
        state, running = cachewarmer.load_state(), cachewarmer.list_sessions()[0]
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        cachewarmer.drop_over(state, running, cachewarmer.local_now())
        self.assertTrue(self.is_off())
        self.assertFalse(self.state()["owner_set"][ME]["on"])

    def test_with_the_tools_for_leads_off_only_what_the_owner_types_switches_it_on(self):
        for typed in (False, True):
            self.stopped()
            self.edit(lambda state: state["settings"].update(lead_tools=False))
            if typed:
                self.written("user", "go on here", -0.01)
            self.tick()
            self.tick()
            self.assertEqual(self.is_off(), not typed)
            self.assertIn(NEXT, self.state()["registered"])

    def test_one_that_was_parked_too_is_switched_on_as_its_park_ends(self):
        self.ended(self.his, parked={ME: ago(3 * DAY)})
        self.tick()
        self.assertEqual((self.is_off(), self.parked()), (False, False))
        self.assertTrue(self.shown()[0]["warm"])

    def test_one_that_gets_its_work_back_is_switched_on_registered_before_or_not(self):
        for registered in (True, False):
            self.stopped(registered)
            self.ran("handoff", "begin", "--id", NEXT, "--by", "Eve", own=None)
            self.ran("handover", NEXT, ME, "--by", "Eve", own=None)
            self.tick()
            self.assertFalse(self.is_off(), registered)
            self.assertTrue(self.shown()[0]["warm"])

    def test_one_registered_since_without_a_reason_is_switched_on_and_told_its_size_once(self):
        for minutes in (90, 30):                     # before the owner typed, and after
            self.ended(self.his)
            self.edit(lambda state: state["registered"].update({ME: {
                "purpose": "steward", "when_idle": "warm", "cache": None, "at": ago(minutes)}}))
            self.assertEqual(self.told() + self.told() + self.told(), [cachewarmer.COMPACT_SIGNAL], minutes)
            self.assertFalse(self.is_off(), minutes)

    def test_one_that_another_session_registers_is_switched_on_and_one_off_by_its_own_registering_is_not(self):
        for own in (NEXT, ME):
            self.stopped()
            self.ran("register", "--id", ME, "--purpose", "steward", own=own)
            self.tick()
            self.assertEqual((self.is_off(), ME in self.state().get("off_by_rule", ())), (own == ME,) * 2)


class Pause(Case):
    def held(self, pause, park=None):
        self.fresh()
        self.sessions(self.session(150_000, minutes=130))
        self.goal()
        self.ran("goal", "pause", "price A or B? | A, B | A")
        self.edit(lambda state: (state["goals"][ME]["paused"].update(at=ago(pause)),
                                 state["parked"].update({ME: ago(park)} if park else {})))

    def test_a_message_further_back_than_the_tail_ends_the_pause(self):
        for role, ends in (("user", True), ("agent", False)):
            self.held(100)
            self.written(role, "take A", 60)
            self.answered(50, 150_000, tool=True)
            self.much(40)
            row, words = self.shown()
            self.assertEqual((row["state"] == "needs_owner", "price A or B" in words), (not ends, not ends), role)
            before = self.log().count("goal pause ended")
            self.tick()
            self.assertEqual(self.log().count("goal pause ended") - before, int(ends), role)
            self.assertEqual(bool(self.goal_of().get("paused")), not ends, role)

    def test_a_park_and_a_pause_each_end_by_a_message_after_their_own_time(self):
        for messages, park, pause in (((90, 70), False, False), ((90,), False, True), ((110,), True, True)):
            for long in (False, True):
                self.held(80, park=100)
                for at in messages:
                    self.written("user", "go on", at)
                if long:
                    self.much(60)
                self.tick()
                self.assertEqual((self.parked(), bool(self.goal_of().get("paused"))), (park, pause), (messages, long))


class StillCold(Case):
    """Eve hands `quiet` over to `next`: parked, only where `quiet` is still cold and had no turn since it was told."""
    LIMIT = 30 * 60

    def noted(self, minutes=LIMIT, activity="idle", **state):
        self.fresh()
        self.put(**state)
        self.sessions(self.session(150_000, minutes=minutes, activity=activity), self.session(5_000, minutes=1, name="next"))
        self.ran("register", "--purpose", "lead of proj", "--id", ME, "--by", "Eve", own=None)
        self.edit(lambda fresh: fresh.update(state))         # registering switches it on

    def given(self, running=True):
        """Whether `next` is parked by the handover."""
        if not running:
            quiet, new = json.loads((self.folder / "sessions.json").read_text(encoding="utf-8"))["sessions"]
            self.sessions(new)
            (self.folder / "saved.json").write_text(json.dumps({"sessions": [quiet]}), encoding="utf-8")
        said = self.ran("handover", ME, NEXT, "--by", "Eve", own=None)
        self.assertEqual("next is parked" in said, self.parked(NEXT))
        return self.parked(NEXT)

    def words(self, way, minutes_ago, tail=""):
        """Our words of that cold in its log, as `deliver` sends them."""
        settings = cachewarmer.load_state()["settings"]
        text = cachewarmer.handoff_words(settings, cachewarmer.FIELD_TEXTS[cachewarmer.COLD_TIMES[way]], 150_000,
                                         cachewarmer.local_now())
        self.written("agent", text + tail, minutes_ago)

    def ping(self, minutes_ago):
        """The last keep-warm ping with the words before it."""
        self.words("last warm", minutes_ago, f" {cachewarmer.ALTHOUGH} {cachewarmer.filled(cachewarmer.PING_TEXT, time='3:05pm')}")

    def test_off_it_is_parked_while_it_is_off_and_nobody_else_gave_it_a_turn(self):
        def worked():
            self.words("off", 30)
            for at in range(29, 2, -2):
                self.answered(at, 150_000, tool=True)
            self.answered(2, 150_000)
        for what, off, then, parked in (("off", True, None, True),
                                        ("it answered our words for long", True, worked, True),
                                        ("switched on again", False, None, False),
                                        ("switched on, and it had answered", False, worked, False),
                                        ("an agent wrote", True, lambda: self.written("agent", "the worker is done", 10), False),
                                        ("a heartbeat", True, lambda: (self.line(test_breaks.line(
                                            "custom_message", 10, customType="heartbeat_prompt")), self.answered(9, 150_000)), False),
                                        ("Eve wrote", True, lambda: self.written("user", "go on", 10), False)):
            for running in (True, False):
                self.noted(minutes=40, off=[ME] if off else [], handoff={ME: {"cold_off_at": ago(30)}})
                if then:
                    then()
                self.assertEqual(self.given(running), parked, (what, running))

    def test_the_last_warm_words_park_it_unless_its_answer_was_long_work(self):
        def short():
            self.ping(10)
            self.answered(9.9, 150_000)

        def work():
            self.ping(10)
            for at in range(9, 1, -1):
                self.answered(at, 150_000, tool=True)
            self.answered(1, 150_000)
        pause = {"paused_until": (cachewarmer.local_now() + cachewarmer.timedelta(hours=3)).isoformat()}
        for what, then, running, more, parked in (
                ("idle", short, True, {}, True), ("working", short, True, {"activity": "working"}, True),
                ("not running", short, False, {}, True), ("a pause of all", short, True, pause, True),
                ("long work", work, True, {}, False),
                ("no answer yet", lambda: self.ping(0.1), True, {}, True)):
            self.noted(handoff={ME: {"cold_last_warm_at": ago(10 if then else 0.1)}}, **more)
            then()
            self.assertEqual(self.given(running), parked, what)

    def test_one_that_was_told_and_compacted_parks_it_until_a_heartbeat_gave_it_a_turn(self):
        """Over its limit, or its cache gone by the clock since: only what gave it a turn since the word tells."""
        def heartbeat():
            self.line(test_breaks.line("custom_message", 90, customType="heartbeat_prompt"))
            self.answered(89, 60_000)
        for then, parked in ((None, True), (heartbeat, False)):
            for running in (True, False):
                self.noted(handoff={ME: {"cold_last_warm_at": ago(120)}})
                self.ping(119.9)
                self.answered(119, 150_000)
                self.line(test_breaks.line("compaction", 110))
                self.answered(109, 60_000)
                if then:
                    then()
                self.assertEqual(self.given(running), parked, (bool(then), running))

    def test_words_of_a_setting_that_changed_since_are_still_the_words_it_was_told(self):
        """It worked on them for 10 minutes; `handoff_texts`, with our ping behind them or the owner's own, says others now."""
        for way in ("last warm", "off"):
            for own in ({}, {"ping_text": "Still there at {time}?"}):
                for then, parked in ((None, True), (lambda: self.written("agent", "CacheWarmer: tests are green.", 45), False)):
                    field = cachewarmer.COLD_TIMES[way]
                    self.noted(minutes=40, handoff={ME: {field: ago(50.1)}}, **({"off": [ME]} if way == "off" else {}))
                    self.edit(lambda state: state["settings"].update(handoff_texts={"reborn": "Pack up at {size}."}, **own))
                    behind = own.get("ping_text") or f"{cachewarmer.ALTHOUGH} {cachewarmer.PING_TEXT}"
                    self.words(way, 50, "" if way == "off" else " " + behind.replace("{time}", "3:05pm"))
                    for at in range(49, 40, -2):
                        self.answered(at, 150_000, tool=True)
                        if then and at == 47:
                            then()
                    self.answered(40, 150_000)
                    self.edit(lambda state: state["settings"].pop("handoff_texts"))
                    with self.subTest(way=way, own=own, parked=parked):
                        self.assertEqual(self.given(running=False), parked)

    def test_one_whose_cache_lapsed_by_the_clock_since_is_still_cold(self):
        """Inside its limit: only the clock says it."""
        self.noted(minutes=101, handoff={ME: {"cold_last_warm_at": ago(100)}})
        self.assertEqual(self.shown()[0]["reason"], "cold")
        self.assertTrue(self.given())

    def test_the_last_ping_on_its_way_and_its_cache_still_warm_parks_it(self):
        """As it is it would get one more: only with that ping answered it is past its limit."""
        for minutes, parked in ((56, True), (20, False)):
            self.noted(minutes=minutes, settings={"limit_hours": 1.5}, handoff={ME: {"cold_last_warm_at": ago(0.1)}})
            self.ping(0.1)
            self.assertEqual(self.given(), parked, minutes)

    def test_a_moment_whose_words_were_held_back_parks_it_alone(self):
        for minutes, parked in ((self.LIMIT, True), (5, False)):
            self.noted(minutes=minutes, handoff={ME: {"cold_held_at": ago(4)}})
            self.assertEqual(self.given(), parked, minutes)

    def test_a_log_longer_than_the_tail_is_read_back_to_the_moment(self):
        for his, parked in ((None, True), (25, False)):
            self.noted(minutes=40, off=[ME], handoff={ME: {"cold_off_at": ago(30)}})
            if his:
                self.written("user", "go on with it", his)
            for number in range(60):
                self.written("assistant", "x" * 80_000, 20 - number / 10)
            self.assertGreater((self.folder / "quiet.jsonl").stat().st_size, cachewarmer.LOG_TAIL)
            self.assertEqual(self.given(), parked, his)


class OneReading(unittest.TestCase):
    def test_what_he_typed_is_read_by_one_function(self):
        code = (ROOT / "cachewarmer.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\b(last_typed|typed_since)\b", code))


del test_end                                      # so that its tests are not collected again from here

if __name__ == "__main__":
    unittest.main()
