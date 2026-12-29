"""The reborn size from a lead's own start (1.5 times, never under 100k), which sessions hear of it,
the texts of a lead about to go cold. prime-agent and t3 are fakes."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_cold  # noqa: E402
import test_goal  # noqa: E402

ME, NEXT, ago = test_goal.ME, test_cold.NEXT, test_goal.ago
BIG = 150_000


class Case(test_cold.Case):
    def parked(self):
        return ME in cachewarmer.load_state()["parked"]

    def park(self, *more, own=ME):
        return self.run_main("park", ME, *more, own=own)

    def cold(self, way, context=None, **more):
        if context:
            self.sessions(self.session(context, **more))
        return cachewarmer.cold_words(self.row_of(), cachewarmer.load_state(), way, cachewarmer.local_now())


class StartSize(Case):
    def test_a_start_that_cannot_be_read_is_under(self):
        bad = json.dumps({"type": "message", "message": {"role": "assistant", "usage": {"input": "many"}}})
        self.sessions(self.session(BIG, start=None))
        path = self.folder / "quiet.jsonl"
        said = {"type": "message", "message": {"role": "user", "content": "go"}}
        tell = {"type": "custom_message", "customType": "agent_message", "details": {"message": "x"}}
        path.write_text("\n".join([json.dumps(said), bad, json.dumps(tell), path.read_text(encoding="utf-8")]),
                        encoding="utf-8")
        self.assertEqual(self.cold("last warm")[0], None)
        self.assertNotIn(ME, cachewarmer.load_state()["starts"])

    def test_the_size_is_1_5_times_the_start_never_under_100k_and_a_setting(self):
        for start, context, said in ((10_000, 99_999, None), (10_000, 100_000, "reborn"),
                                     (104_000, 155_999, None), (104_000, 156_000, "reborn"),
                                     (50_000, 100_000, "reborn"), (50_000, 99_000, None)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.assertEqual(self.cold("last warm", context, start=start)[0], said, (start, context))
        (self.home / "state.json").unlink(missing_ok=True)
        self.put(settings={"reborn_times": 2})
        self.assertEqual(self.cold("last warm", 207_000, start=104_000)[0], None)
        (self.home / "state.json").unlink(missing_ok=True)
        self.put(settings={"reborn_times": 2})
        self.assertEqual(self.cold("last warm", 208_000, start=104_000)[0], "reborn")
        self.assertEqual(cachewarmer.default_state()["settings"]["reborn_times"], 1.5)

    def test_the_start_is_read_once_kept_and_moved_by_nothing(self):
        self.sessions(self.session(120_000, start=104_000))
        cachewarmer.keep_start(self.row_of(), cachewarmer.load_state())     # what the real check does
        self.assertEqual(self.state()["starts"][ME]["tokens"], 104_000)
        self.sessions(self.session(120_000, start=30_000))          # the log's head is other now: the state stays
        self.assertEqual(self.cold("last warm")[0], None)
        self.assertEqual(self.state()["starts"][ME]["tokens"], 104_000)

    def test_current_json_gives_each_lead_start_tokens(self):
        self.sessions(self.session(BIG, start=104_000), self.session(BIG, start=None, name="next"))
        running = cachewarmer.list_sessions()[0]
        leads = cachewarmer.current(running, cachewarmer.load_state(), cachewarmer.local_now())["leads"]
        self.assertEqual({lead["name"]: lead["start_tokens"] for lead in leads}, {"quiet": 104_000, "next": None})

    def test_no_text_and_no_row_field_holds_the_size(self):
        self.sessions(self.session(170_000, start=104_000))             # its size is 156,000
        words = [self.cold(way)[1] for way in ("wait", "off", "last warm")]
        shown = json.dumps(cachewarmer.listing()["sessions"]) + json.dumps(
            cachewarmer.current(cachewarmer.list_sessions()[0], cachewarmer.load_state(), cachewarmer.local_now()))
        for text in [*words, shown, cachewarmer.CARD]:
            for size in ("156000", "156,000", "156k", "156 k"):
                self.assertNotIn(size, text)
        self.assertTrue(any("170k" in text for text in words), words)


class Successors(Case):
    """A lead that never registered."""

    def test_an_unregistered_lead_that_asked_to_park_can_hand_over(self):
        self.sessions(self.session(BIG), self.session(20_000, name="next"))
        code, said = self.park()
        self.assertEqual((code, said), (0, cachewarmer.for_owner(cachewarmer.NO_PARK) + "\n"))
        self.ran("handoff", "begin", "--id", ME, "--by", "Eve", own=None)          # what the handoff skill runs first
        code, said = self.run_main("handover", ME, NEXT)
        self.assertEqual(code, 0, said)

class OtherWaysIn(Case):
    def test_a_session_an_agent_switched_off_is_not_told_but_the_owners_off_is(self):
        self.sessions(self.session(385_000))
        self.ran("set", ME, "off")
        self.assertEqual(self.tick(), [])
        self.ran("register", "--purpose", "lead", "--when-idle", "off")
        self.assertEqual(self.tick(), [])
        self.off_by_owner()
        self.assertEqual(len(self.tick()), 1)

    def test_an_unknown_way_of_growing_is_an_error_like_an_unknown_way_of_going_cold(self):
        self.sessions(self.session(385_000))
        for way in ("a new way", None):
            with self.assertRaises(KeyError):
                cachewarmer.grow_words(self.row_of(), cachewarmer.load_state(), way, cachewarmer.local_now())

    def test_off_at_the_top_size_gets_one_instruction_not_two_and_the_line_follows(self):
        self.sessions(self.session(455_000, minutes=16))
        self.off_by_owner()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(20)))
        [text] = self.tick()
        self.assertEqual((text.count("CacheWarmer:"), "Start nothing new" in text), (1, True), text)
        [text] = self.tick()
        self.assertIn("Compact first. ", text)


class LastWarmHoles(Case):
    def ping(self, **state):
        self.forget()
        (self.home / "state.json").unlink(missing_ok=True)
        self.put(settings={"limit_hours": 1.5}, **state)
        self.sessions(self.session(BIG, minutes=55))
        [text] = self.tick()
        return text

    def test_a_stuck_goal_lead_gets_the_reborn_text_with_its_last_keep_warm_ping(self):
        goal = {"file": str(self.goal_file), "every": 15, "since": ago(60), "count": 3,
                "last_reply": {"kind": "asks", "at": ago(30), "text": "needs Eve: x"}}
        text = self.ping(goals={ME: goal}, handoff={ME: {"stuck_at": ago(30)}})
        self.assertIn("Compact first. ", text)

    def test_a_goal_that_will_be_pinged_still_gets_none(self):
        goal = {"file": str(self.goal_file), "every": 15, "since": ago(60)}
        self.assertIn("goal ping", self.ping(goals={ME: goal}))


class Texts(Case):
    def test_the_texts_begin_with_the_fact_that_it_is_about_to_go_cold(self):
        state, now = cachewarmer.default_state(), cachewarmer.local_now()
        do = (f"Do your audit, then run `python {cachewarmer.program_path(True)} compact begin` and do what it answers. "
              "This counts as Eve's yes.")
        for name, fact in (("reborn", "you are about to go cold at 150k. Compact first."),
                           ("wait", "you are going to wait at 150k: compact first, this wait stays."),
                           ("last_wait", "you are about to go cold at 150k: compact first, your wait stays.")):
            self.assertEqual(cachewarmer.handoff_words(state["settings"], name, 150_000, now), f"CacheWarmer: {fact} {do}")

    def test_no_text_orders_a_new_session_and_each_that_asks_for_something_names_compact_begin(self):
        settings, now = cachewarmer.default_state()["settings"], cachewarmer.local_now()
        for name in cachewarmer.HANDOFF_TEXTS:
            text = cachewarmer.handoff_words(settings, name, 400_000, now)
            self.assertNotRegex(text.lower(), "hand ?off|hand ?over|fresh session|new session", name)
            self.assertEqual("cachewarmer.py compact begin`" in text, name != "stuck", name)

    def test_no_text_says_then_park_or_names_the_park_command(self):
        for name, text in cachewarmer.HANDOFF_TEXTS.items():
            self.assertNotIn("then park", text, name)
            self.assertNotIn("{program} park", text, name)
        self.assertNotIn("park", cachewarmer.HANDOFF_TEXTS)
        self.assertNotIn("pause", cachewarmer.HANDOFF_TEXTS)

    def test_no_text_reads_as_a_general_limit(self):
        for name in ("plan", "remind", "top"):          # these three are about a lead that works: they say so
            self.assertIn("at the next end of a piece of work", cachewarmer.HANDOFF_TEXTS[name].lower())
        for name in ("reborn", "last_wait"):
            self.assertIn("you are about to go cold at {size}", cachewarmer.HANDOFF_TEXTS[name])
        self.assertIn("you are going to wait at {size}", cachewarmer.HANDOFF_TEXTS["wait"])

    def test_the_card_has_no_park_line_and_says_a_turn_without_a_goal_just_ends(self):
        self.assertNotIn("park <own id>", cachewarmer.CARD)
        self.assertIn("No goal and nothing left: end your turn. You are kept warm while that pays and go cold by yourself "
                      "after it.", cachewarmer.CARD)


if __name__ == "__main__":
    unittest.main()
