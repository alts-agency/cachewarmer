"""One answer for every way a lead grows (question 1) or goes cold (question 2). prime-agent and t3 are fakes."""
import ast
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_goal  # noqa: E402
import test_handoff  # noqa: E402

ME, NEXT, THREAD, ago = test_goal.ME, test_handoff.NEXT, test_goal.THREAD, test_goal.ago
SMALL, BIG = 50_000, 150_000                      # under and at or over the reborn size (100k)
# what each way says under and over the size: the whole table, written out once more, apart from the code
SAYS = {"wait": (None, "wait"), "off": (None, "reborn"),
        "last warm": (None, "reborn"), "last warm waiting": (None, "last_wait")}


class Case(test_handoff.Case):
    def off_by_owner(self):
        self.ran("set", ME, "off", "--by", "Eve", own=None)

    def written(self, role, text, minutes_ago):
        at = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")
        line = {"type": "message", "timestamp": at, "message": {"role": role, "content": [{"type": "text", "text": text}]}}
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")

    def row_of(self):
        return next(s for s in cachewarmer.list_sessions()[0] if s["sessionId"] == ME)


class Table(Case):
    def answer(self, way, context):
        self.at(context)
        state = cachewarmer.load_state()
        return cachewarmer.cold_words(self.row_of(), state, way, cachewarmer.local_now())

    def test_every_way_of_going_cold_has_an_answer_under_and_over_the_reborn_size(self):
        ways = [row[0] for row in cachewarmer.COLD_WAYS]
        self.assertEqual(sorted(ways), sorted(SAYS), "a way with no answer in the table, or an answer for no way")
        for way in ways:
            for context, said in ((SMALL, SAYS[way][0]), (BIG, SAYS[way][1])):
                name, words = self.answer(way, context)
                self.assertEqual(name, said, (way, context))
                self.assertEqual(bool(words), said in cachewarmer.HANDOFF_TEXTS, (way, context, words))

    def test_a_way_the_table_does_not_know_is_an_error_not_silence(self):
        self.at(BIG)
        with self.assertRaises(KeyError):
            cachewarmer.cold_words(self.row_of(), cachewarmer.load_state(), "a new way", cachewarmer.local_now())

    def test_a_size_that_cannot_be_read_is_left_due_for_an_off(self):
        self.sessions({**self.session(BIG), "sessionFile": str(self.folder / "none.jsonl")})
        state, now = cachewarmer.load_state(), cachewarmer.local_now()
        for way, said in (("off", "unread"), ("wait", None), ("last warm", None)):
            self.assertEqual(cachewarmer.cold_words(self.row_of(), state, way, now)[0], said, way)

    def test_every_way_of_growing_is_answered_and_both_questions_sit_in_one_function_each(self):
        for way in cachewarmer.GROW_TABLE:
            self.at(385_000)
            self.assertEqual([item[0] for item in cachewarmer.grow_words(self.row_of(), cachewarmer.load_state(), way,
                                                                         cachewarmer.local_now())], ["told_at"], way)
            self.at(379_000)
            self.assertEqual(cachewarmer.grow_words(self.row_of(), cachewarmer.load_state(), way,
                                                    cachewarmer.local_now()), [], way)
        tree = ast.parse((ROOT / "cachewarmer.py").read_text(encoding="utf-8"))
        uses = {}
        for function in ast.walk(tree):
            if isinstance(function, ast.FunctionDef):
                for node in ast.walk(function):
                    if isinstance(node, ast.Name) and node.id in ("worth_reborn", "HANDOFF_LEVELS"):
                        uses.setdefault(node.id, set()).add(function.name)
        self.assertEqual(uses, {"worth_reborn": {"cold_words", "_under_line"}, "HANDOFF_LEVELS": {"grow_words"}})

    def test_every_call_names_a_way_of_the_table(self):
        tree = ast.parse((ROOT / "cachewarmer.py").read_text(encoding="utf-8"))
        known = {row[0] for row in cachewarmer.COLD_WAYS}
        named = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "cold_words":
                ways = [node.args[2]]            # a name, or `a if ... else b`
                while ways:
                    way = ways.pop()
                    if isinstance(way, ast.IfExp):
                        ways += [way.body, way.orelse]
                    else:
                        self.assertIsInstance(way, ast.Constant, "a way is named in the call, not worked out")
                        named.add(way.value)
        self.assertEqual(named - known, set())
        self.assertEqual(known - named, set(), "a way in the table that nothing asks for")


class OffAndPauseAll(Case):
    def test_an_off_lead_over_the_first_size_is_told_once_alone_and_gets_no_ping(self):
        self.off_by_owner()
        self.at(385_000, minutes=56)                         # a keep-warm ping would be due
        [text] = self.tick()
        self.assertRegex(text, r"^CacheWarmer: compact signal\nYour context is 385k")
        self.assertNotIn("keeps your prompt cache warm", text)
        self.assertEqual(self.times(), ["told_at"])
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.row()["reason"], "off")

    def test_only_while_its_cache_is_warm(self):
        self.off_by_owner()
        self.at(385_000, minutes=90)                         # the cache is gone: saying it would write all again
        self.assertEqual(self.tick(), [])
        self.at(385_000, minutes=0)
        self.assertEqual(len(self.tick()), 1)

    def test_an_off_lead_is_told_each_higher_size_once_too(self):
        self.off_by_owner()
        said = []
        for context in (385_000, 425_000, 426_000, 455_000):
            self.at(context)
            said += [len(self.tick())]
        self.assertEqual(said, [1, 1, 0, 1])

    def test_parked_busy_a_thread_and_a_handed_over_lead_are_not_told_though_off(self):
        worker = {"firstMessage": "<t3_code_instructions> do it"}
        for what, set_up, more in (("parked", ("park", ME, "--by", "Eve"), {}), ("busy", None, {"activity": "working"}),
                                   ("a thread", None, worker)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.at(455_000, **more)
            self.off_by_owner()
            if set_up:
                self.ran(*set_up, own=None)
            self.assertEqual(self.tick(), [], what)
        (self.home / "state.json").unlink(missing_ok=True)
        self.put(off=[ME], owner_set={ME: {"on": False, "at": ago(2)}}, registered={NEXT: {"purpose": "lead", "when_idle": "warm", "cache": None, "at": ago(1),
                                              "handed_from": {"id": ME, "at": ago(1), "context": 400_000}}})
        self.at(455_000)
        self.assertEqual(self.tick(), [])

    def test_a_pause_of_all_says_it_the_same_and_pings_nothing(self):
        self.at(385_000, minutes=56)
        self.ran("pause", "--until", "23:59", "--by", "Eve", own=None)
        [text] = self.tick()
        self.assertRegex(text, r"^CacheWarmer: compact signal\nYour context is 385k")
        self.assertNotIn("keeps your prompt cache warm", text)
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.row()["reason"], "paused")

    def test_under_the_first_size_nothing_is_said_to_one_that_is_off_or_paused(self):
        self.off_by_owner()
        self.at(379_000)
        self.assertEqual(self.tick(), [])
        (self.home / "state.json").unlink()
        self.ran("pause", "--until", "23:59", "--by", "Eve", own=None)
        self.assertEqual(self.tick(), [])


class Park(Case):
    def park(self, *more, own=ME):
        return self.run_main("park", ME, *more, own=own)

    def parked(self):
        return ME in cachewarmer.load_state()["parked"]

    def test_the_session_itself_is_not_parked_at_any_size_and_is_told_so_in_the_one_line(self):
        for context in (SMALL, 100_000, BIG, None):
            (self.home / "state.json").unlink(missing_ok=True)
            if context is None:                                      # a size that cannot be read
                self.sessions({**self.session(BIG), "sessionFile": str(self.folder / "none.jsonl")})
            else:
                self.at(context)
            before = (self.home / "state.json").read_bytes() if (self.home / "state.json").exists() else None
            code, said = self.park()
            self.assertEqual((code, said, self.parked()), (0, cachewarmer.for_owner(cachewarmer.NO_PARK) + "\n", False), context)
            after = (self.home / "state.json").read_bytes() if (self.home / "state.json").exists() else None
            self.assertEqual(after, before, context)

    def test_the_line_is_exactly_this(self):
        self.assertEqual(cachewarmer.for_owner(cachewarmer.NO_PARK), "CacheWarmer: no park needed. End your turn: you are kept warm while that "
                         "pays and go cold by yourself after it; Eve's message reaches you either way.")

    def test_the_owner_parks_at_any_size_by_the_command_and_so_does_the_tray(self):
        self.at(BIG)
        code, said = self.park("--by", "Eve", own=None)
        self.assertEqual((code, self.parked(), said.splitlines()[0]), (0, True, "parked quiet"))

    def test_another_session_is_refused_as_ever_whatever_the_size(self):
        self.at(BIG)
        code, said = self.park(own="someone-else")
        self.assertEqual((code, self.parked()), (1, False))
        self.assertIn("only the session itself or Eve may", said)


class OwnerSwitchesOff(Case):
    def off_for(self, minutes):
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(minutes)))

    def large_off(self, context=BIG, minutes=16):
        self.at(context, minutes=minutes)
        self.off_by_owner()
        self.off_for(20)

    def test_the_off_notes_a_line_due_and_switching_on_takes_it_back(self):
        self.at(BIG)
        self.off_by_owner()
        self.assertIn("off_due", self.state()["handoff"][ME])
        self.ran("set", ME, "on", "--by", "Eve", own=None)
        self.assertNotIn("off_due", self.state()["handoff"].get(ME, {}))

    def test_at_or_over_the_size_the_reborn_text_comes_once_after_the_quiet_minutes(self):
        self.large_off()
        [text] = self.tick()
        self.assertTrue(text.startswith(f"CacheWarmer: you are about to go cold at {BIG // 1000}k. Compact first. "), text)
        self.assertNotIn("keeps your prompt cache warm", text)
        self.assertEqual(self.tick(), [])
        self.assertNotIn("off_due", self.state()["handoff"].get(ME, {}))

    def test_not_before_off_idle_min_after_the_off_nor_while_the_session_is_less_quiet(self):
        self.large_off(minutes=14)
        self.assertEqual(self.tick(), [])
        self.at(BIG, minutes=16)
        self.off_for(5)
        self.assertEqual(self.tick(), [])
        self.off_for(20)
        self.assertEqual(len(self.tick()), 1)

    def test_not_when_the_owner_typed_into_it_since(self):
        self.large_off()
        self.written("user", "go on with it", 5)
        self.assertEqual(self.tick(), [])
        self.assertNotIn("off_due", self.state()["handoff"].get(ME, {}))
        self.assertIn("wrote to it", self.log())
        self.at(BIG, minutes=16)
        self.assertEqual(self.tick(), [])

    def test_under_the_size_nothing_is_said_and_the_line_is_gone(self):
        self.large_off(SMALL)
        self.assertEqual(self.tick(), [])
        self.assertNotIn("off_due", self.state()["handoff"].get(ME, {}))

    def test_a_size_not_read_leaves_it_due_and_a_gone_cache_waits_for_the_session_to_run(self):
        self.large_off()
        from unittest import mock
        with mock.patch.object(cachewarmer, "context_of", return_value=None):
            self.assertEqual(self.tick(), [])
        self.assertIn("off_due", self.state()["handoff"][ME])
        self.at(BIG, minutes=90)
        self.assertEqual(self.tick(), [])
        self.assertIn("off_due", self.state()["handoff"][ME])
        self.at(BIG, minutes=16)
        self.assertEqual(len(self.tick()), 1)


class LastWarmEverywhere(Case):
    """The last keep-warm ping, 55 minutes quiet: also to a lead whose goal will send no goal ping, and to one that
    waits. `limit_hours` says that no other would follow."""

    def ping(self, context=150_000, hours=1.5, **state):
        self.forget()
        (self.home / "state.json").unlink(missing_ok=True)
        self.put(settings={"limit_hours": hours}, **state)
        self.at(context, minutes=55)
        [text] = self.tick()
        return text

    def goal_state(self, **fields):
        return {"goals": {ME: {"file": str(self.goal_file), "every": 15, "since": ago(60), **fields}}}

    def test_a_goal_with_pace_off_or_paused_gets_the_reborn_text(self):
        paused = {"paused": {"text": "which one?", "at": ago(10), "by": "session"}}
        for fields in ({"every": None}, paused):
            text = self.ping(**self.goal_state(**fields))
            self.assertRegex(text, r"^CacheWarmer: you are about to go cold at 150k\. Compact first\. .* CacheWarmer: this message "
                                   r"only keeps", (fields, text))

    def test_a_lead_that_waits_gets_the_wait_text(self):
        wait = {"at": ago(60), "until": None, "file": "the-file", "thread": None}
        for goal in ({}, self.goal_state()):
            text = self.ping(waits={ME: wait}, **goal)
            self.assertRegex(text, r"^CacheWarmer: you are about to go cold at 150k: compact first, your wait stays\.",
                             (goal, text))
            self.assertNotRegex(text.lower(), "hand off|fresh session")

    def test_a_goal_that_will_be_pinged_gets_none_and_none_under_the_size(self):
        self.assertIn("goal ping", self.ping(**self.goal_state()))
        wait = {"at": ago(60), "until": None, "file": "the-file", "thread": None}
        for state in (self.goal_state(every=None), {"waits": {ME: wait}}):
            self.assertTrue(self.ping(99_000, **state).startswith("CacheWarmer: this message only keeps"), state)

    def test_it_is_said_once_for_a_goal_or_a_wait_as_for_any(self):
        self.ping(**self.goal_state(every=None))
        self.assertIn("reborn_since", self.state()["handoff"][ME])


class GoalHasNoEndByTime(Case):
    def test_a_goal_set_30_days_ago_still_gets_its_goal_ping(self):
        self.goal()
        self.edit(lambda state: state["goals"][ME].update(since=ago(60 * 24 * 30)))
        self.at(100_000, minutes=20)
        self.assertEqual(len(self.tick()), 1)
        self.assertIn("goal ping", self.texts()[-1])
        self.assertNotIn("goal: quiet over limit", self.log())
        self.assertNotIn("over", self.row()["goal"])

    def test_a_saved_over_mark_is_ignored_and_the_old_words_are_gone(self):
        self.goal()
        self.edit(lambda state: state["goals"][ME].update(over=True))
        self.at(100_000, minutes=20)
        self.assertEqual(len(self.tick()), 1)
        for gone in ("goal_over", "note_goals_over"):
            self.assertFalse(hasattr(cachewarmer, gone), gone)

    def test_a_wait_without_a_time_is_dropped_after_wait_hours_not_limit_hours(self):
        self.goal()
        self.ran("wait", "--thread", THREAD)
        self.at(100_000, minutes=20)
        self.put(settings={"limit_hours": 1})
        self.edit(lambda state: state["waits"][ME].update(at=ago(60 * 3)))
        self.assertEqual(self.tick(), [])
        self.assertIsNotNone(self.row()["wait"], "3 hours old is not old: wait_hours is 72")
        self.edit(lambda state: state["waits"][ME].update(at=ago(60 * 73)))
        self.assertEqual(len(self.tick()), 1)
        self.assertIsNone(self.row()["wait"])
        self.assertEqual(self.log().count("wait: quiet dropped, too old"), 1)
        self.put(settings={"wait_hours": 1})
        self.ran("wait", "--thread", THREAD)
        self.edit(lambda state: state["waits"][ME].update(at=ago(90)))
        self.at(100_000, minutes=20)
        self.tick()
        self.assertIsNone(self.row()["wait"])

    def test_limit_hours_is_read_for_the_warm_limit_only(self):
        tree = ast.parse((ROOT / "cachewarmer.py").read_text(encoding="utf-8"))
        where = set()
        for function in ast.walk(tree):
            if isinstance(function, ast.FunctionDef):
                for node in ast.walk(function):
                    if isinstance(node, ast.Constant) and node.value == "limit_hours":
                        where.add(function.name)
        self.assertEqual(where, {"default_state", "limit_of", "_went_cold", "saved_from"})      # the last two stop nothing: a line of doctor, how far back `saved_on` reads

    def test_the_defaults(self):
        settings = cachewarmer.default_state()["settings"]
        self.assertEqual((settings["limit_hours"], settings["wait_hours"]), (24, 72))


if __name__ == "__main__":
    unittest.main()
