"""A wait that is a time alone and ends later than keeping the session warm pays gets no keep-warm
ping; it shows as parked till then, and its one wake is the wait's own. prime-agent and t3 are fakes."""
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_cold  # noqa: E402
import test_goal  # noqa: E402

ME, THREAD, ago = test_goal.ME, test_goal.THREAD, test_goal.ago
SMALL = 50_000


def ahead(hours):
    return (cachewarmer.local_now() + timedelta(hours=hours)).isoformat()


class Case(test_cold.Case):
    """One session, quiet 56 minutes: a keep-warm ping is due (the limit it is kept to is 20 hours: nothing priced)."""

    def due(self, *wait, **settings):
        """What a check sends to it, with this wait set."""
        self.forget()
        (self.home / "state.json").unlink(missing_ok=True)
        self.at(SMALL, minutes=56)
        if settings:
            self.put(settings=settings)
        if wait:
            self.ran("wait", *wait)
        return self.tick()

    def until(self, hours, **settings):
        return self.due("--until", ahead(hours), "--for", "the job", **settings)


class FarWait(Case):
    def test_without_a_wait_it_is_pinged(self):
        self.assertEqual(len(self.due()), 1)

    def test_a_time_alone_later_than_the_limit_is_not_pinged_and_is_read_from_the_wait_each_time(self):
        self.assertEqual(self.until(30), [])
        self.assertEqual(self.state()["parked"], {})                       # nothing is written to `parked`
        self.assertIn(ME, self.state()["waits"])
        self.at(SMALL, minutes=56)
        self.assertEqual(self.tick(), [])                       # at the next check as well
        self.assertEqual(self.row()["reason"], "far wait")

    def test_a_time_alone_that_ends_sooner_than_the_limit_is_pinged_through(self):
        self.assertEqual(len(self.until(5)), 1)

    def test_the_limit_is_what_the_session_pays_for_and_not_the_safety_cap(self):
        self.assertEqual(len(self.until(3, limit_hours=2)), 1)
        self.assertEqual(self.until(30, limit_hours=72), [])               # no prices: 20 hours
        self.assertEqual(self.row()["reason"], "far wait")

    def test_a_file_or_a_thread_is_pinged_through_even_with_a_time(self):
        self.assertEqual(len(self.due("--file", str(self.goal_file))), 1)
        self.assertEqual(len(self.due("--thread", THREAD)), 1)
        self.assertEqual(len(self.due("--until", ahead(30), "--file", str(self.goal_file), "--for", "the job")), 1)
        self.assertEqual(len(self.due("--until", ahead(30), "--thread", THREAD, "--for", "the job")), 1)

    def test_the_owner_off_a_park_and_a_pause_of_all_stay_what_they_were(self):
        self.until(30)
        self.off_by_owner()
        self.assertEqual(self.row()["reason"], "off")
        self.ran("set", ME, "on", "--by", "Eve", own=None)
        self.ran("park", ME, "--by", "Eve", own=None)
        self.assertEqual(self.row()["reason"], "parked")
        self.ran("set", ME, "on", "--by", "Eve", own=None)
        self.ran("pause", "--until", "23:59", "--by", "Eve", own=None)
        self.assertEqual(self.row()["reason"], "paused")

    def test_the_list_says_parked_by_itself(self):
        self.until(30)
        row = self.row()
        self.assertEqual((row["reason"], row["state"], row["warm"], row["next_ping"], row["parked_why"]),
                         ("far wait", "parked", False, None, "far wait"))
        self.assertEqual(row["wait"]["until"][:16], ahead(30)[:16])

    def test_a_near_wait_is_not_parked_in_the_list(self):
        self.until(5)
        row = self.row()
        self.assertEqual((row["state"], row["warm"], row["parked_why"]), ("waiting", True, None))

    def test_its_one_wake_comes_at_the_time(self):
        self.assertEqual(self.until(30), [])
        self.edit(lambda state: state["waits"][ME].update(until=ago(1)))     # the time has come
        self.at(SMALL, minutes=56)
        [text] = self.tick()
        self.assertIn("continue", text)
        self.assertNotIn(ME, self.state()["waits"])

    def test_its_goal_is_not_pinged_while_it_waits_as_before(self):
        self.goal()
        self.assertEqual(self.until(30), [])
        self.assertEqual(self.row()["reason"], "far wait")

    def test_the_edge_is_exact_one_second_later_is_far(self):
        self.at(SMALL, minutes=56)
        state, session = cachewarmer.load_state(), cachewarmer.list_sessions()[0][0]
        since = cachewarmer.local_now() - timedelta(minutes=56)
        end = since + cachewarmer.pays_for(session)
        for seconds, far in ((-1, False), (0, False), (1, True)):
            state["waits"][ME] = {"until": (end + timedelta(seconds=seconds)).isoformat(), "file": None, "thread": None}
            self.assertEqual(cachewarmer.far_wait(session, state, since), far, seconds)

    def test_a_lead_that_works_again_moves_its_since_and_is_no_longer_far(self):
        self.assertEqual(self.until(19.5), [])                              # quiet 56 minutes: 19.5 h is past 20 h from then
        self.assertEqual(self.row()["reason"], "far wait")
        self.at(SMALL, minutes=5)                                          # it worked again 5 minutes ago
        self.assertNotEqual(self.row()["reason"], "far wait")              # 19.5 h is within 20 h from now: not parked any more

    def test_parked_why_is_there_only_where_the_row_is_parked(self):
        self.until(30)
        self.goal()
        self.edit(lambda state: state["goals"][ME].update(count=cachewarmer.STUCK_AT))
        row = self.row()
        self.assertEqual((row["reason"], row["state"], row["parked_why"]), ("far wait", "stuck", None))


if __name__ == "__main__":
    unittest.main()
