"""`wait --for`, the long wait, the stuck line, the harness goal, the proofs before the contract."""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_goal  # noqa: E402
import test_row  # noqa: E402

ME = test_goal.ME
HANDS = "you are going to wait at "                 # the text at `wait`; test_start holds the whole of it
HOW = "cachewarmer.py compact begin`"


def ahead(minutes):
    return (cachewarmer.local_now() + timedelta(minutes=minutes)).isoformat()


class Waits(test_goal.Case):
    def test_until_needs_for_and_says_the_form(self):
        code, said = self.run_main("wait", "--until", "23:59")
        self.assertEqual(code, 1, said)
        self.assertIn('wait --until needs --for "<what will have happened>"', said)
        self.assertIn('wait --until 17:00 --for "the release job', said)
        self.assertEqual(cachewarmer.load_state()["waits"], {})
        self.ran("wait", "--file", str(self.goal_file))          # a file or a thread needs none

    def test_for_is_kept_listed_and_in_the_keep_warm_ping(self):
        self.ran("wait", "--until", ahead(300), "--for", "the release job's\nresult")
        self.assertEqual(self.row()["wait"]["for"], "the release job's result")
        self.quiet(56)
        cachewarmer.check(short=True)
        self.assertIn("You wait for the release job's result (", self.texts()[0])

    def test_a_wait_without_for_has_no_key_for_it(self):
        self.ran("wait", "--file", str(self.goal_file))
        self.assertNotIn("for", self.row()["wait"])

    def said(self, context, *args, **more):
        (self.home / "state.json").unlink(missing_ok=True)
        self.quiet(5)
        with mock.patch.object(cachewarmer, "context_of", return_value=context), \
                mock.patch.object(cachewarmer, "start_of", return_value=10_000):
            return self.ran("wait", *args, "--for", "the job", **more)

    def test_a_far_wait_by_a_lead_at_or_over_the_size_says_compact_first_and_a_wait_kept_warm_says_nothing(self):
        """Only a time alone that ends later than the limit (20 hours: nothing priced) is a cold."""
        for context, args, line in ((150_000, ("--until", ahead(30 * 60)), True), (100_000, ("--until", ahead(30 * 60)), True),
                                    (99_999, ("--until", ahead(30 * 60)), False), (150_000, ("--until", ahead(120)), False),
                                    (150_000, ("--until", ahead(61)), False), (150_000, ("--until", ahead(19 * 60)), False),
                                    (150_000, ("--until", ahead(21 * 60)), True),
                                    (150_000, ("--file", str(self.goal_file)), False),       # only a time alone is far
                                    (150_000, ("--until", ahead(30), "--file", str(self.goal_file)), False),
                                    (150_000, ("--until", ahead(30 * 60), "--file", str(self.goal_file)), False)):
            said = self.said(context, *args)
            self.assertEqual(HANDS in said, line, (context, args, said))
            self.assertEqual(HOW in said, line, (context, args, said))
            self.assertIn(ME, cachewarmer.load_state()["waits"])         # set either way

    def test_the_far_wait_line_is_a_leads_own_and_not_the_owners(self):
        said = self.said(150_000, "--until", ahead(30 * 60), "--id", ME, "--by", "Eve", own=None)
        self.assertNotIn(HANDS, said)


class Case(test_row.Case):
    def setUp(self):
        super().setUp()
        self.goal()

    def three(self, last="waiting: a build"):
        for text in ("waiting: a build", "needs Eve: a yes", last):
            self.answers(self.said(text))

    def lone(self):
        """Quiet for 20 minutes, one check: what it sends."""
        self.forget()
        self.quiet(20)
        cachewarmer.check(short=True)
        return self.texts()


STUCK = ('CacheWarmer: three answers with nothing done. End the turn the right way: wait (something is due) or goal '
         'pause "<question | options | default>" (only Eve can move it).')


class StuckLine(Case):
    def test_the_third_answer_that_makes_it_stuck_carries_the_stuck_line_once_whatever_its_size(self):
        for context in (150_000, 50_000, None):
            (self.home / "state.json").unlink(missing_ok=True)
            self.goal()
            with mock.patch.object(cachewarmer, "context_of", return_value=context):
                self.three()
                self.assertEqual(self.texts()[-1], STUCK)      # the check that read the third answer said it
                self.assertEqual(self.lone(), [], "once per stuck")
                self.assertNotIn("would tell", self.ran("check", "--dry-run", "--short"))
                self.append(self.typed("go on"))                   # Eve writes: it works again, and is stuck again
                cachewarmer.check(short=True)
                self.three()
                self.assertEqual(self.texts()[-1], STUCK)

    def test_a_goal_that_is_not_stuck_gets_none(self):
        with mock.patch.object(cachewarmer, "context_of", return_value=150_000):
            self.answers(self.said("waiting: a build"))
            self.assertNotIn("three answers", "".join(self.texts() + self.lone()))


class Harness(Case):
    def entry(self, active):
        at = self.tick()
        return json.dumps({"type": "custom", "customType": "thread_goal_state", "timestamp": at.isoformat(), "data": {
            "active": active, "status": "active" if active else "idle", "goalId": "g1", "objective": "ship it"}})

    def test_a_lead_with_a_harness_goal_gets_its_keep_warm_ping_alone(self):
        self.ran("goal", "done")
        self.append(self.entry(True))
        self.assertTrue(self.row()["harness_goal"])
        self.forget()
        self.quiet(56)
        cachewarmer.check(short=True)
        [text] = self.texts()
        self.assertTrue(text.startswith("CacheWarmer: this message only keeps"), text)
        self.assertNotIn("/goal", text)

    def test_nor_does_its_goal_ping_say_a_word_of_it(self):
        self.append(self.entry(True))
        self.pinged_goal()
        self.assertTrue(self.texts()[0].startswith("CacheWarmer goal ping "), self.texts())
        self.assertNotIn("/goal", self.texts()[0])

    def test_a_session_whose_newest_entry_is_not_active_is_not_listed_with_one(self):
        self.append(self.entry(True), self.entry(False))
        self.assertFalse(self.row()["harness_goal"])


class FirstPing(test_goal.Case):
    def first(self):
        self.ran("goal", str(self.goal_file), "--every", "15", "--id", ME, "--by", "Eve", own=None)
        self.forget()
        self.quiet(15)
        cachewarmer.check(short=True)
        return self.texts()[0]

    def test_the_proofs_come_before_the_contract_when_there_are_9_or_fewer(self):
        text = self.first()
        self.assertIn("Proofs as read: 1. the release job is green 2. the page shows it Goal set for quiet:", text)

    def test_over_9_it_is_the_count_and_where_to_read_them(self):
        self.goal_file.write_text(scratch.GOAL_FILE + "".join(f"{n}. proof {n}\n" for n in range(3, 11)),
                                  encoding="utf-8")
        text = self.first()
        self.assertIn(f"10 proofs: read them in {self.goal_file.resolve()}. Goal set for quiet:", text)
        self.assertNotIn("Proofs as read", text)


if __name__ == "__main__":
    unittest.main()
