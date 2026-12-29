"""A session is kept warm until its known next wake (a scheduled job, or its wait's time) while the pings until then cost
less than a rebuild. prime-agent and t3 are fakes."""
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
import support  # noqa: E402
import test_cli  # noqa: E402
import test_cold  # noqa: E402
import test_goal  # noqa: E402
import test_short  # noqa: E402

ME, ago = test_goal.ME, test_goal.ago
READ = 0.51                      # with a write at 20: 38 pings, 55 minutes apart, cost one rebuild (35 hours)
SECRET = "SECRET PROMPT"


def ahead(hours):
    return (cachewarmer.local_now() + timedelta(hours=hours)).isoformat()


def job(hours, key=ME, **more):
    """A row of `schedule list --json`, with the fields of a real one."""
    when = datetime.now(timezone.utc) + timedelta(hours=hours)
    return {"id": "job-1", "status": "active", "source": "rlm_heartbeat", "activeSessionId": "active-quiet",
            "sessionId": key, "prompt": SECRET, "label": SECRET, "schedule": {"kind": "once"},
            "nextRunAt": when.strftime("%Y-%m-%dT%H:%M:%S.000Z"), **more}


class Case(test_cold.Case):
    """One session on the 1-hour cache whose pings pay for 35 hours, quiet for 24.5, its last request 56 minutes ago."""

    def setUp(self):
        super().setUp()
        self.home.mkdir(exist_ok=True)
        self.priced()

    def priced(self, minutes=56, context=50_000, hours=24.5, read=READ):
        """`hours`: its last use was then, and its last request answered our ping; None: that request is its last use."""
        row = self.session(context, minutes)                   # its log, with the end of its own first turn
        path = Path(row["sessionFile"])
        lines = path.read_text(encoding="utf-8").splitlines()[:3]
        lines.append(test_short.reply(hours * 60 if hours else minutes, test_short.LONG, read=context - 1002, read_price=read))
        if hours:                                              # the ping only read: its bill is the price of the read
            self.noted_ping(minutes + 0.2, json.loads(lines[-1]))
            lines += [self.ping_line(minutes + 0.2),
                      test_short.reply(minutes, test_short.LONG, write=0, read=context - 2, read_price=read)]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.sessions(row)

    def noted_ping(self, minutes, used):
        """`pings.json` as a check wrote it, its `since` the time of the request `used`."""
        since = datetime.fromtimestamp(used["message"]["timestamp"] / 1000).astimezone().isoformat()
        (self.home / "pings.json").write_text(json.dumps({ME: {"at": ago(minutes), "since": since, "goal": None}}), encoding="utf-8")

    def ping_line(self, minutes):
        return json.dumps({"type": "custom_message", "customType": "agent_message", "timestamp": ago(minutes),
                           "details": {"message": cachewarmer.PING_TEXT}})

    def jobs(self, *jobs, **listed):
        (self.folder / "schedule.json").write_text(json.dumps({"jobs": list(jobs), **listed}), encoding="utf-8")

    def read(self, *jobs):
        """The 15-minute check reads these jobs."""
        self.jobs(*jobs)
        cachewarmer.read_jobs()

    def kept(self):
        path = self.home / "jobs.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def calls(self):
        path = self.folder / "schedules.jsonl"
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    def far(self, hours=40, *more):
        self.ran("wait", "--until", ahead(hours), "--for", "the job", *more)

    def reason(self):
        return self.row()["reason"]


class Rule(Case):
    def test_a_job_its_pings_pay_for_keeps_it_warm_past_the_cap(self):
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.reason(), "over limit")
        self.read(job(5.5))
        [text] = self.tick()
        self.assertIn("keeps your prompt cache warm", text)

    def test_a_job_that_is_no_known_wake_changes_nothing(self):
        for other in (job(-1), job(5, status="paused"), job(5, source="quota_resume"), job(5, key="durable-other"),
                      job(-48, source="quota_resume"), job(5, nextRunAt=None), job(5, nextRunAt="soon"), job(5, sessionId=None)):
            self.read(other)
            self.assertEqual(self.tick(), [], other)
            self.assertEqual(self.reason(), "over limit", other)

    def test_a_job_that_does_not_read_does_not_cost_the_others(self):
        self.read("junk", None, {}, job(5, nextRunAt=7), job(5, sessionId=["x"]), job(5))
        self.assertEqual(len(self.tick()), 1)

    def test_a_job_too_far_ahead_is_ignored(self):
        self.read(job(40))
        self.assertEqual(self.reason(), "over limit")
        self.priced(hours=20)
        self.assertEqual(len(self.tick()), 1)                  # as today: 20 hours is within the cap

    def test_a_far_time_beside_a_file_is_ignored(self):
        self.far(40, "--file", str(self.folder / "none.txt"))
        self.assertEqual(self.reason(), "over limit")
        self.priced(hours=20)
        self.assertEqual(len(self.tick()), 1)

    def test_a_near_time_beside_a_file_is_a_known_wake(self):
        self.far(5, "--file", str(self.folder / "none.txt"))
        self.assertEqual(len(self.tick()), 1)

    def test_a_far_wait_is_kept_warm_for_a_job_before_it_and_only_for_that(self):
        self.far()
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.reason(), "far wait")
        self.read(job(40), job(5))                             # the earlier counts
        self.assertEqual(len(self.tick()), 1)
        self.read()
        self.assertEqual(self.reason(), "far wait")

    def test_off_parked_and_paused_come_first(self):
        self.read(job(5))
        for command, reason in ((("set", ME, "off"), "off"), (("park", ME), "parked"), (("pause", "--until", "23:59"), "paused")):
            self.ran(*command, "--by", "Eve", own=None)
            self.assertEqual(self.tick(), [], reason)
            self.assertEqual(self.reason(), reason)
            self.ran("resume", "--by", "Eve", own=None)
            self.ran("set", ME, "on", "--by", "Eve", own=None)

    def test_one_that_compacted_at_its_last_ping_stays_over_limit(self):
        self.read(job(5))
        with mock.patch.object(cachewarmer, "left_cold", return_value=True):
            self.assertEqual(self.tick(), [])
            self.assertEqual(self.reason(), "over limit")


class Words(Case):
    def test_a_ping_before_a_wake_in_20_minutes_is_not_called_the_last(self):
        self.read(job(1 / 3))
        for context in (50_000, 150_000):
            self.priced(context=context)
            (self.folder / "sent.jsonl").unlink(missing_ok=True)
            [text] = self.tick()
            self.assertNotRegex(text, "compact|go cold")
            self.assertIsNone(self.reason())

    def test_without_the_job_that_lead_is_told(self):
        self.priced(context=150_000, hours=23.5)
        self.assertRegex(self.tick()[0], "compact first|compact begin")

    def test_a_far_wait_tells_a_big_lead_also_with_a_job_before_it(self):
        self.priced(5, 400_000, hours=None)
        self.read(job(5))
        said = self.ran("wait", "--until", ahead(40), "--for", "the job")
        self.assertIn("you are going to wait at 400k: compact first", said)
        self.assertIn("cold_wait_at", self.state()["handoff"][ME])

    def test_a_wait_its_pings_pay_for_says_nothing(self):
        self.priced(5, 400_000, hours=None)
        self.assertEqual(self.ran("wait", "--until", ahead(30), "--for", "the job").strip(), "waiting: quiet")


class NoOtherAfterAll(Case):
    """A ping that was not known as the last one, and then no other is to come: the lead is told in one more, once."""
    COLD = "^CacheWarmer: you are about to go cold at 200k"

    def again(self, minutes=56, context=200_000, hours=25, read=READ):
        """The next time a ping is due in the same quiet stretch."""
        self.priced(minutes, context, hours, read)
        return self.tick()

    def answered(self, minutes, used=None):
        """The log after its first keep-warm ping, `minutes` ago, billed also for what it wrote and answered. `used`: when
        its last use was, as `pings.json` has it, if not 56 minutes before that ping."""
        self.priced(56 + minutes, 200_000, hours=None)
        path = self.folder / "quiet.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        use = json.loads(lines[-1])
        if used:
            use["message"]["timestamp"] = round(datetime.fromisoformat(used).timestamp() * 1000)
        self.noted_ping(minutes + 0.2, use)
        lines[-1:] = [json.dumps(use), self.ping_line(minutes + 0.2)]
        reply = test_short.reply(minutes, test_short.LONG, write=300, read=200_000, read_price=READ, output=30)
        path.write_text("\n".join([*lines, reply]) + "\n", encoding="utf-8")
        self.sessions({**test_cli.row("quiet", minutes), "sessionFile": str(path)})

    def test_a_wait_that_turns_far_with_the_first_ping_s_bill(self):
        self.priced(5, 200_000, hours=None)
        self.assertEqual(self.ran("wait", "--until", ahead(33.5), "--for", "the job").strip(), "waiting: quiet")
        self.answered(5)
        self.assertEqual(self.reason(), "far wait")
        self.assertEqual(self.tick(), [])                      # not before a ping would be due
        self.answered(56)
        [text] = self.tick()
        self.assertRegex(text, self.COLD + ": compact first, your wait stays")
        self.assertIn("keeps your prompt cache warm", text)
        self.assertIn("cold_last_warm_waiting_at", self.state()["handoff"][ME])
        kept = json.loads((self.home / "pings.json").read_text(encoding="utf-8"))[ME]["since"]
        self.answered(56, used=kept)
        self.assertEqual(self.tick(), [])                      # once
        self.assertEqual(self.reason(), "far wait")

    def test_a_far_wait_that_was_told_when_it_was_set_is_not_told_again(self):
        self.priced(5, 200_000, hours=None)
        self.assertIn("compact first", self.ran("wait", "--until", ahead(40), "--for", "the job"))
        self.read(job(5))
        self.assertEqual(len(self.again(hours=2)), 1)
        self.read()
        self.assertEqual(self.again(hours=3), [])

    def test_a_failed_reading_past_the_cap(self):
        self.read(job(6.5))
        [text] = self.again(hours=23.5)
        self.assertNotRegex(text, "compact|go cold")
        self.jobs(job(5))
        self.priced(50, 200_000, hours=25)
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "schedule"}):
            self.assertEqual(self.tick(short=False), [])
        self.assertEqual(self.tick(), [])                      # a good reading before the ping is due saves it
        [text] = self.again()
        self.assertRegex(text, self.COLD + r"\. Compact first")
        self.jobs(job(4.75))
        self.priced(9, 200_000, hours=25.2)                    # that ping kept the cache: the next reading finds it warm
        self.tick(short=False)
        self.assertIsNone(self.reason())

    def test_a_job_that_is_gone_or_did_not_come(self):
        for jobs in ((), (job(-0.5),), (job(40),)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.read(*jobs)
            self.assertRegex(" ".join(self.again()), self.COLD, jobs)

    def test_not_to_one_that_needs_no_word(self):
        goal = {"file": str(self.goal_file), "every": 30, "since": ago(60)}
        for state in ({"off": [ME]}, {"parked": {ME: ago(1)}}, {"paused_until": ahead(5)},
                      {"goals": {ME: goal}},
                      {"registered": {"durable-next": {"purpose": "lead", "when_idle": "warm", "cache": None, "at": ago(60),
                                                       "handed_from": {"id": ME, "at": ago(60), "context": 200_000}}}}):
            (self.home / "state.json").unlink(missing_ok=True)
            self.put(**state)
            self.assertNotRegex(" ".join(self.again()), "compact|go cold|only keeps", state)      # a goal ping at most
        (self.home / "state.json").unlink()
        self.assertEqual(self.again(context=50_000), [])       # small
        self.assertEqual(self.again(minutes=70), [])           # cold already
        with mock.patch.object(cachewarmer, "left_cold", return_value=True):
            self.assertEqual(self.again(), [])
        self.assertEqual(len(self.again()), 1)


class Reading(Case):
    def test_only_the_15_minute_check_reads_and_once(self):
        self.jobs(job(5.5))
        cachewarmer.check(short=True)
        with contextlib.redirect_stdout(io.StringIO()):
            cachewarmer.check(dry_run=True)
        cachewarmer.listing()
        self.assertEqual((self.calls(), self.kept()), (0, None))
        cachewarmer.check()
        self.assertEqual(self.calls(), 1)
        self.assertEqual(len(self.tick()), 1)                  # the minute check goes by what was kept
        self.assertEqual(self.calls(), 1)

    def test_where_no_minute_check_runs_the_same_check_pings_for_it(self):
        self.minute_pings.return_value = False
        self.priced(45, read=0.4)                              # 45 minutes between pings
        self.last_ping(45.2, since=24.5 * 60, goal=None, every=55)
        self.jobs(job(5.5))
        cachewarmer.check()
        self.assertEqual(self.pinged(), ["quiet"])

    def test_what_is_kept_is_the_times_and_no_word_of_a_job(self):
        self.read(job(5), job(7), job(5, source="quota_resume"))
        kept = self.kept()
        self.assertEqual(sorted(kept), ["jobs", "read_at"])
        self.assertEqual([len(times) for times in kept["jobs"].values()], [2])
        self.assertNotIn("SECRET", json.dumps(kept))

    def test_no_jobs_leave_no_file_and_no_line(self):
        for listed in ({"jobs": []}, {}, {"jobs": None}, {"jobs": [job(5, source="quota_resume")]}):
            self.read(job(5))
            (self.folder / "schedule.json").write_text(json.dumps(listed), encoding="utf-8")
            cachewarmer.read_jobs()
            self.assertIsNone(self.kept(), listed)
        self.assertFalse((self.home / "cachewarmer.log").exists())

    def test_a_reading_over_an_hour_old_or_damaged_counts_as_none(self):
        self.read(job(5))
        kept = self.kept()
        path = self.home / "jobs.json"
        for minutes, reason in ((59, None), (61, "over limit"), (-10, "over limit")):
            path.write_text(json.dumps({**kept, "read_at": ago(minutes)}), encoding="utf-8")
            self.assertEqual(self.reason(), reason, minutes)
        for text in ("", "[]", '{"read_at": 5}', json.dumps({**kept, "jobs": [1]}), json.dumps({**kept, "jobs": {ME: ["x"]}})):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(self.reason(), "over limit", text)

    def test_an_answer_that_is_no_list_of_jobs_is_a_failure_and_the_old_jobs_go(self):
        for text in ("not json", "[]", '"x"', '{"jobs": {"a": 1}}', '{"jobs": "x"}', ""):
            self.read(job(5))
            self.assertIsNone(self.reason())
            (self.folder / "schedule.json").write_text(text, encoding="utf-8")
            cachewarmer.read_jobs()
            self.assertEqual((self.kept()["failed"], self.kept()["jobs"]), (True, {}), text)
            self.assertEqual(self.tick(), [], text)

    def test_a_call_that_hangs_is_ended_and_the_check_goes_on(self):
        slow = self.folder / "slow_prime.py"
        slow.write_text("import sys, time\nsys.path.insert(0, %r)\nimport fake_prime\n"
                        "if sys.argv[1] == 'schedule':\n    time.sleep(60)\n"
                        "print(fake_prime.run(sys.argv[1:])[1])\n" % str(ROOT / "tests"), encoding="utf-8")
        self.minute_pings.return_value = False
        self.priced(45, hours=5)
        with mock.patch.dict(os.environ, {"CACHEWARMER_PRIME": str(slow)}), \
                mock.patch.object(cachewarmer, "JOBS_TIMEOUT", 1):
            self.assertEqual(cachewarmer.check(), 0)
        self.assertEqual(self.pinged(), ["quiet"])
        self.assertIn("scheduled jobs not read (timeout)", self.log())
        self.assertTrue(self.kept()["failed"])


class Processes(support.Home, unittest.TestCase):
    """The checks as the scheduled task runs them: each a process of its own."""
    setUp, run_cli = test_cli.Cli.setUp, test_cli.Cli.run_cli

    def line_count(self):
        return self.log().count("scheduled jobs not read (exit 2)")

    def test_a_failure_is_said_once_until_a_reading_has_worked(self):
        for listed in ({"jobs": [job(5, key="durable-quiet")]}, {"jobs": []}):
            (self.home / "cachewarmer.log").unlink(missing_ok=True)
            (self.home / "jobs.json").unlink(missing_ok=True)
            (self.folder / "schedule.json").write_text(json.dumps(listed), encoding="utf-8")
            for lines in (1, 1):
                if (self.home / "pings.json").exists():      # real checks are 15 minutes apart
                    kept = json.loads((self.home / "pings.json").read_text(encoding="utf-8"))
                    kept["durable-quiet"]["at"] = ago(15)
                    (self.home / "pings.json").write_text(json.dumps(kept), encoding="utf-8")
                (self.folder / "sent.jsonl").unlink(missing_ok=True)
                self.assertEqual(self.run_cli("check", fail="schedule").returncode, 0)
                self.assertEqual([call[2] for call in self.sent()], ["active-quiet"])
                self.assertEqual(self.line_count(), lines)
            self.run_cli("check")
            self.assertEqual((self.home / "jobs.json").exists(), bool(listed["jobs"]))
            self.run_cli("check", fail="schedule")
            self.assertEqual(self.line_count(), 2)
            self.assertNotIn("SECRET", self.log())


if __name__ == "__main__":
    unittest.main()
