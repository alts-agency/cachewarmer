"""Where the minute task runs (Windows) it pings the 1-hour sessions too, at 55 minutes; else everything is as before."""
import contextlib
import io
import json
import os
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import support  # noqa: E402
import test_cli  # noqa: E402
import test_register  # noqa: E402
import test_short  # noqa: E402

LONG, SHORT = test_short.LONG, test_short.SHORT


class Case(test_register.Case):
    """Checks run in this process, with the answer to "does the minute task ping?" set by each test."""
    minute = True

    def setUp(self):
        super().setUp()
        self.minute_pings = mock.Mock(return_value=self.minute)
        for patch in (mock.patch.object(cachewarmer, "HOME", self.home),
                      mock.patch.object(cachewarmer, "minute_pings", self.minute_pings),
                      mock.patch.dict(os.environ, {"CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py"),
                                                   "FAKE_DIR": str(self.folder)})):
            patch.start()
            self.addCleanup(patch.stop)

    def quiet(self, minutes, **more):
        self.sessions({**self.logged("quiet", minutes), **more})

    def pinged(self):
        return [call[2].removeprefix("active-") for call in self.sent()]

    def forget(self):
        for path in (self.folder / "sent.jsonl", self.home / "pings.json", self.home / "cachewarmer.log"):
            path.unlink(missing_ok=True)

    def row(self, name="quiet"):
        return next(row for row in cachewarmer.listing()["sessions"] if row["name"] == name)


class ByTheMinuteCheck(Case):
    def test_a_1_hour_session_is_pinged_from_55_minutes_and_is_cold_at_58(self):
        for minutes, sends in ((39, 0), (54, 0), (55, 1), (56, 1), (57, 1), (58, 0)):
            self.forget()
            self.quiet(minutes)
            self.assertEqual(cachewarmer.check(short=True), 0)
            self.assertEqual(self.pinged(), ["quiet"] * sends, minutes)
        self.assertEqual(self.row()["reason"], "cold")

    def test_its_ping_is_logged_and_kept_like_any_1_hour_ping(self):
        self.quiet(55)
        cachewarmer.check(short=True)
        self.assertIn(" pinged 1 (quiet); ", self.log())
        self.assertIn("durable-quiet", json.loads((self.home / "pings.json").read_text(encoding="utf-8")))
        self.assertIn("durable-quiet", json.loads((self.home / "daily.json").read_text(encoding="utf-8"))["sessions"])
        self.assertFalse((self.home / "last_check").exists())
        self.assertTrue((self.home / "last_minute_check").exists())

    def test_one_stretch_gets_one_ping_even_before_its_reply_is_logged(self):
        self.quiet(56)
        cachewarmer.check(short=True)
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])

    def test_the_15_minute_check_sends_it_nothing_and_does_the_rest(self):
        for minutes, skipped in ((39, "recent 1"), (56, "none")):       # one that is due is the minute check's
            self.forget()
            self.quiet(minutes)
            self.assertEqual(cachewarmer.check(), 0)
            self.assertEqual(self.sent(), [], minutes)
            self.assertTrue(self.log().endswith(f" pinged 0; skipped {skipped}\n"), self.log())
        self.assertTrue((self.home / "last_check").exists())
        self.assertTrue((self.home / "state/current.json").exists())
        self.assertFalse((self.home / "last_minute_check").exists())

    def far(self, quiet, *others):
        """`far` has been quiet for `quiet` minutes of its wait of 40 hours; then both checks run in the same minute."""
        self.sessions(self.logged("far", quiet), *others)
        until = cachewarmer.local_now() + timedelta(hours=40, minutes=-quiet)
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "state.json").write_text(json.dumps({"waits": {"durable-far": {
            "until": until.isoformat(), "file": None, "thread": None, "for": "the job",
            "at": (until - timedelta(hours=40)).isoformat()}}}), encoding="utf-8")
        (self.home / "cachewarmer.log").unlink(missing_ok=True)
        cachewarmer.check(short=True)
        by_minute = self.log() if (self.home / "cachewarmer.log").exists() else ""
        cachewarmer.check()
        return by_minute, self.log().removeprefix(by_minute).splitlines()[0].split(" ", 2)[2]

    def test_a_far_wait_is_counted_in_each_15_minute_line_until_its_one_wake(self):
        for quiet in (0, 15, 39, 56, 58, 900, 1500, 2399):
            self.assertEqual(self.far(quiet), ("", "pinged 0; skipped far wait 1"), quiet)
        self.assertEqual(self.sent(), [])
        self.far(2401)
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["far"])

    def test_a_quiet_lead_beside_a_far_wait_is_counted_and_one_that_is_due_is_sent_one_ping(self):
        self.assertEqual(self.far(600, self.logged("quiet", 20)), ("", "pinged 0; skipped far wait 1, recent 1"))
        by_minute, line = self.far(600, self.logged("quiet", 56))
        self.assertIn(" pinged 1 (quiet); skipped far wait 1", by_minute)
        self.assertEqual((line, self.pinged()), ("pinged 0; skipped far wait 1", ["quiet"]))

    def test_a_5_minute_session_beside_it_is_skipped_and_counted(self):
        self.sessions(self.logged("quiet", 56), self.logged("five", 3.5, price=SHORT))
        self.home.mkdir(parents=True)
        (self.home / "state.json").write_text('{"settings": {"ping_text": "move your tasks"}}', encoding="utf-8")
        cachewarmer.check(short=True)
        self.assertEqual([(call[2], call[3]) for call in self.sent()], [("active-quiet", "move your tasks")])
        self.assertRegex(self.log(), r"^\S+ \S+ pinged 1 \(quiet\); skipped 5-minute cache 1\n$")

    def test_a_5_minute_session_is_counted_once_in_the_15_minute_line_whichever_check_has_it(self):
        self.sessions(self.logged("five", 3, price=SHORT), self.logged("off", 3, price=SHORT),
                      {**self.logged("busy", 3, price=SHORT), "activity": "working"}, self.logged("quiet", 20))
        self.home.mkdir(parents=True)
        (self.home / "state.json").write_text('{"off": ["durable-off"]}', encoding="utf-8")
        for minute in (True, False):
            self.minute_pings.return_value = minute
            (self.home / "cachewarmer.log").unlink(missing_ok=True)
            cachewarmer.check(short=True)
            self.assertFalse((self.home / "cachewarmer.log").exists(), minute)
            cachewarmer.check()
            self.assertIn(" pinged 0; skipped 5-minute cache 1, busy 1, off 1, recent 1\n", self.log(), minute)
        self.assertEqual(self.sent(), [])

    def test_a_minute_check_that_cannot_list_does_not_count_as_one_that_got_through(self):
        with mock.patch.object(cachewarmer, "list_sessions", side_effect=RuntimeError("no list")):
            with self.assertRaises(RuntimeError):
                cachewarmer.check(short=True)
        self.assertFalse((self.home / "last_minute_check").exists())

    def test_1_hour_pings_that_all_fail_hold_back_the_last_check_as_before(self):
        self.quiet(56)
        (self.folder / "plan.json").write_text(json.dumps([{"exit": 1}, {"exit": 1}]), encoding="utf-8")
        self.assertEqual(cachewarmer.check(short=True), 1)
        cachewarmer.check()
        self.assertFalse((self.home / "last_check").exists())        # the window and doctor then warn
        os.utime(self.home / "minute_failed", (time.time() - 16 * 60,) * 2)
        cachewarmer.check()
        self.assertTrue((self.home / "last_check").exists())

    def test_a_dry_run_leaves_no_trace_of_a_minute_check(self):
        self.quiet(55)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cachewarmer.check(dry_run=True, short=True)
        self.assertIn("would ping 1 (quiet)", out.getvalue())
        self.assertFalse((self.home / "last_minute_check").exists())

    def test_next_ping_is_the_minute_at_which_it_has_been_quiet_55(self):
        self.quiet(20)
        row = self.row()
        wait = datetime.fromisoformat(row["next_ping"]) - datetime.now(timezone.utc)
        self.assertTrue(timedelta(minutes=34) < wait <= timedelta(minutes=36), wait)
        self.assertEqual(datetime.fromisoformat(row["next_ping"]).second, 0)

    def test_the_limit_counts_a_ping_every_55_minutes(self):
        line = test_short.reply(20, LONG, read_price=1.0)
        self.sessions(self.logged_lines(line))
        by_minute = cachewarmer.list_sessions()[0][0]["pays"]
        self.minute_pings.return_value = False
        before = cachewarmer.list_sessions()[0][0]["pays"]
        self.assertAlmostEqual(by_minute / before, 55 / 45, places=6)

    def test_a_spacing_seen_before_under_55_minutes_is_not_taken(self):
        self.sessions(self.logged_lines(test_short.reply(20, LONG, read_price=1.0)))
        usual = cachewarmer.list_sessions()[0][0]["pays"]
        self.home.mkdir(parents=True)
        now = datetime.now(timezone.utc).isoformat()
        for every, longer in ((45, 1.0), (56, 56 / 55)):
            (self.home / "pings.json").write_text(
                json.dumps({"durable-quiet": {"at": now, "since": now, "every": every}}), encoding="utf-8")
            self.assertAlmostEqual(cachewarmer.list_sessions()[0][0]["pays"] / usual, longer, places=6, msg=every)

    def logged_lines(self, line):
        path = self.folder / "quiet.jsonl"
        path.write_text(line + "\n", encoding="utf-8")
        return {**test_cli.row("quiet", 20), "sessionFile": str(path)}


class WithoutTheMinuteTask(Case):
    minute = False

    def test_the_15_minute_check_pings_at_38_as_before(self):
        for minutes, sends in ((37, 0), (39, 1), (56, 1), (57, 0)):
            self.forget()
            self.quiet(minutes)
            cachewarmer.check()
            self.assertEqual(self.pinged(), ["quiet"] * sends, minutes)

    def test_where_no_minute_check_counts_a_run_of_it_leaves_the_1_hour_session_alone(self):
        self.quiet(56)
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])


class SecondRead(Case):
    """Odd cases of the 55-minute ping."""

    def wrote(self, requested, written):
        """The last request was `requested` min ago; the log was last written `written` min ago."""
        path = self.folder / "quiet.jsonl"
        path.write_text(test_short.reply(requested, LONG) + "\n", encoding="utf-8")
        self.sessions({**test_cli.row("quiet", written), "sessionFile": str(path)})

    def ping_aged(self, seconds):
        """The kept ping was `seconds` ago: the time that passes until the next minute's check."""
        pings = json.loads((self.home / "pings.json").read_text(encoding="utf-8"))
        for entry in pings.values():
            entry["at"] = (datetime.fromisoformat(entry["at"]) - timedelta(seconds=seconds)).isoformat()
        (self.home / "pings.json").write_text(json.dumps(pings), encoding="utf-8")

    def test_the_55_minutes_run_from_the_last_request_not_from_a_later_log_write(self):
        self.wrote(requested=62, written=56)                # the cache is gone: a ping would pay a rewrite
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), [])
        self.assertEqual(self.row()["reason"], "cold")
        self.wrote(requested=56, written=2)                 # a late write does not make the cache any younger
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])

    def test_without_the_minute_check_they_run_from_the_last_request_too(self):
        self.minute_pings.return_value = False
        self.wrote(requested=62, written=39)
        cachewarmer.check()
        self.assertEqual(self.pinged(), [])
        self.assertEqual(self.row()["reason"], "cold")

    def sends(self, minutes_between, aged, **wrote):
        """How many sends three minute checks make when each send times out."""
        self.quiet(55)
        with mock.patch.object(cachewarmer, "send", return_value="timeout") as send:
            cachewarmer.check(short=True)
            for index in range(2):
                self.ping_aged(aged)
                if wrote:
                    self.wrote(**wrote)
                else:
                    self.quiet(55 + minutes_between * (index + 1))
                cachewarmer.check(short=True)
        return send.call_count

    def test_a_send_that_did_not_arrive_is_tried_again_at_the_next_minute(self):
        self.assertEqual(self.sends(1, aged=60), 3)

    def test_it_is_not_tried_again_within_the_same_minute(self):
        self.assertEqual(self.sends(0, aged=0), 1)

    def test_one_whose_log_only_moved_is_sent_again_and_an_answered_request_holds_it_back(self):
        self.assertEqual(self.sends(1, aged=60, requested=56, written=0), 3)
        (self.home / "pings.json").unlink()
        self.assertEqual(self.sends(1, aged=60, requested=0.5, written=0), 1)

    def test_a_failure_followed_by_a_success_does_not_hold_back_the_last_check(self):
        self.quiet(55)
        (self.folder / "plan.json").write_text(json.dumps([{"exit": 1}, {"exit": 1}]), encoding="utf-8")
        cachewarmer.check(short=True)       # fails
        cachewarmer.check(short=True)       # a minute later: sent
        self.assertEqual(self.pinged()[-1], "quiet")
        cachewarmer.check()
        self.assertTrue((self.home / "last_check").exists())

    def test_a_failed_marker_in_the_future_does_not_hold_back_the_last_check(self):
        self.home.mkdir(parents=True)
        (self.home / "minute_failed").touch()
        os.utime(self.home / "minute_failed", (time.time() + 7200,) * 2)
        cachewarmer.check()
        self.assertTrue((self.home / "last_check").exists())

    def timed(self, *rows, seconds=20):
        """A minute check where every send takes `seconds` and times out: (the names tried in order, how long)."""
        self.sessions(*rows)
        clock, order = [1000.0], []

        def slow(session, *args, **more):
            order.append(session["name"])
            clock[0] += seconds
            return "timeout"
        with mock.patch.object(cachewarmer.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(cachewarmer, "send", slow):
            cachewarmer.check(short=True)
        return order, clock[0] - 1000.0

    def test_hung_sends_end_within_two_minutes(self):
        _, took = self.timed(*(self.logged(f"s{number}", 55) for number in range(8)))
        self.assertLess(took, 2 * 60)

    def test_the_longest_quiet_goes_first(self):
        order, _ = self.timed(self.logged("young", 55), self.logged("oldest", 57), self.logged("middle", 56), seconds=1)
        self.assertEqual(order, ["oldest", "middle", "young"])

    # what no test held before

    def test_one_1_hour_ping_that_fails_while_another_goes_does_not_hold_back_the_last_check(self):
        self.sessions(self.logged("first", 57), self.logged("second", 56))
        (self.folder / "plan.json").write_text(json.dumps([{"exit": 1}, {"exit": 1}]), encoding="utf-8")
        self.assertEqual(cachewarmer.check(short=True), 1)
        cachewarmer.check()
        self.assertTrue((self.home / "last_check").exists())

    def test_a_late_or_stopped_minute_run_that_sent_no_1_hour_ping_holds_back_the_last_check(self):
        for patch in (mock.patch.object(cachewarmer, "SHORT_DEADLINE", -1),
                      mock.patch.object(cachewarmer, "ping", side_effect=RuntimeError("no list"))):
            self.forget()
            (self.home / "last_check").unlink(missing_ok=True)
            (self.home / "minute_failed").unlink(missing_ok=True)
            self.quiet(55)
            with patch:
                self.assertEqual(cachewarmer.check(short=True), 1)
            self.assertEqual(self.sent(), [])
            cachewarmer.check()
            self.assertFalse((self.home / "last_check").exists(), self.log())


class WhichOfTheTwo(Case):
    """The one function that decides, here the real one."""

    def setUp(self):
        real = cachewarmer.minute_pings
        super().setUp()
        patch = mock.patch.object(cachewarmer, "minute_pings", real)
        patch.start()
        self.addCleanup(patch.stop)
        self.task = mock.Mock(return_value=True)
        patch = mock.patch.object(cachewarmer, "task_exists", self.task)
        patch.start()
        self.addCleanup(patch.stop)

    def stamp(self, minutes_ago):
        self.home.mkdir(parents=True, exist_ok=True)
        path = self.home / "last_minute_check"
        path.touch()
        os.utime(path, (time.time() - minutes_ago * 60,) * 2)

    def decides(self, platform="win32"):
        with mock.patch.object(sys, "platform", platform):
            return cachewarmer.minute_pings()

    def test_windows_with_a_minute_check_that_got_through_lately(self):
        self.assertFalse(self.decides())             # none yet, or no task
        self.stamp(5)                                # its longest run and the wait for the next minute
        self.assertTrue(self.decides())
        for platform in ("darwin", "linux"):
            self.assertFalse(self.decides(platform), platform)
        self.stamp(7)                                # the task is gone, disabled or failing
        self.assertFalse(self.decides())
        self.task.assert_not_called()                # asked at every listing: no process for it

    def schedule_line(self, platform="win32"):
        with mock.patch.object(sys, "platform", platform):
            return cachewarmer._task_made()

    def test_a_stamp_ahead_of_the_clock_does_not_count(self):
        self.stamp(-120)                             # the clock was set back two hours
        self.assertFalse(self.decides())
        self.stamp(-0.01)                            # a file's time can read a moment ahead
        self.assertTrue(self.decides())

    def test_doctor_does_not_pass_a_minute_task_that_has_not_got_a_check_through(self):
        for minutes_ago in (None, -120):
            if minutes_ago:
                self.stamp(minutes_ago)
            passed, line = self.schedule_line()
            self.assertFalse(passed, line)
            self.assertIn("CacheWarmer5m has got no check through yet", line)
            self.assertIn("pinged at 38 min", line)

    def test_doctor_elsewhere_says_nothing_of_a_minute_task(self):
        self.stamp(30)
        for platform in ("darwin", "linux"):
            passed, line = self.schedule_line(platform)
            self.assertTrue(passed, line)
            self.assertNotIn("CacheWarmer5m", line)

    def test_doctor_says_which_of_the_two_pings_the_1_hour_sessions(self):
        self.task.side_effect = lambda name=None: name != cachewarmer.SHORT_TASK
        passed, line = self.schedule_line()
        self.assertTrue(passed)
        self.assertIn("1-hour sessions are pinged at 38 min idle", line)
        self.task.side_effect = None
        self.stamp(1)
        passed, line = self.schedule_line()
        self.assertTrue(passed)
        self.assertIn("1-hour sessions are pinged at 55 min idle, by the minute check", line)

    def test_doctor_fails_a_minute_task_that_no_longer_gets_through(self):
        self.stamp(30)
        passed, line = self.schedule_line()
        self.assertFalse(passed)
        self.assertIn("CacheWarmer5m has got no check through for 30 min", line)
        self.assertIn("pinged at 38 min", line)


@unittest.skipUnless(sys.platform == "win32", "only Windows has the minute task")
class OneAfterTheOther(Case):
    def test_after_a_minute_check_got_through_the_15_minute_check_leaves_the_pings_to_it(self):
        mock.patch.stopall()
        support.install(self)
        for patch in (mock.patch.object(cachewarmer, "HOME", self.home),
                      mock.patch.dict(os.environ, {"CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py"),
                                                   "FAKE_DIR": str(self.folder)})):
            patch.start()
            self.addCleanup(patch.stop)
        self.quiet(39)
        cachewarmer.check(short=True)
        cachewarmer.check()
        self.assertEqual(self.sent(), [])
        self.quiet(55)
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])

    def test_a_second_run_by_hand_takes_the_pings_over_for_it_is_the_same_check(self):
        mock.patch.stopall()
        support.install(self)
        for patch in (mock.patch.object(cachewarmer, "HOME", self.home),
                      mock.patch.dict(os.environ, {"CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py"),
                                                   "FAKE_DIR": str(self.folder)})):
            patch.start()
            self.addCleanup(patch.stop)
        self.quiet(56)
        cachewarmer.check(short=True)       # the first only leaves its stamp
        self.assertEqual(self.sent(), [])
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])


class DailyFile(Case):
    """The minute check now notes 1-hour pings in the file the 15-minute check marks its daily line in."""

    def waits_for_the_lock(self, work):
        done = threading.Event()
        with cachewarmer._locked():
            thread = threading.Thread(target=lambda: (work(), done.set()), daemon=True)
            thread.start()
            early = done.wait(0.4)
        thread.join(15)
        self.assertFalse(early, "it did not wait for the other writer")
        self.assertTrue(done.is_set())

    def test_a_ping_is_noted_with_the_lock_held(self):
        session = {"sessionId": "a", "file": None}
        self.waits_for_the_lock(lambda: cachewarmer.note_ping(session, cachewarmer.local_now()))

    def test_the_daily_mark_is_written_with_the_lock_held(self):
        self.waits_for_the_lock(lambda: cachewarmer.daily_line(cachewarmer.local_now()))


if __name__ == "__main__":
    unittest.main()
