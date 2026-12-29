"""A goal and a wait: what a session asks to be sent while its work is open. prime-agent and t3 are fakes."""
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
import test_cli  # noqa: E402
import test_minute  # noqa: E402
import test_short  # noqa: E402

ME, THREAD = "durable-quiet", "box:0a1b2c3d-0000-4000-8000-000000000001"


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


class Case(test_minute.Case):
    def setUp(self):
        super().setUp()
        self.goal_file = self.folder / "goal.md"
        self.goal_file.write_text(scratch.GOAL_FILE, encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"CACHEWARMER_T3": str(ROOT / "tests/fake_t3.py")})
        patch.start()
        self.addCleanup(patch.stop)
        self.quiet(5)
        self.threads(status="running")

    marks_first = True           # `goal done` by a lead is refused with a proof open: these tests are not about that

    def run_main(self, *args, own=ME):
        if self.marks_first and args[:2] == ("goal", "done") and "--by" not in args:
            for number in (1, 2):
                self.run_main("goal", "proof", str(number), "x", *args[2:], own=own)
        out = io.StringIO()
        env = {"RLM_SESSION_ID": own} if own else {}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            if not own:
                os.environ.pop("RLM_SESSION_ID", None)
            code = cachewarmer.main(list(args))
        return code, out.getvalue()

    def ran(self, *args, **more):
        code, text = self.run_main(*args, **more)
        self.assertEqual(code, 0, text)
        return text

    def goal(self, every=15, **more):
        self.ran("goal", str(self.goal_file), "--every", str(every), **more)

    def word(self):
        """Eve's word for a new session: what the old one needs before it may run `handover`."""
        self.ran("handoff", "begin", "--id", ME, "--by", "Eve", own=None)

    def state(self):
        return json.loads((self.home / "state.json").read_text(encoding="utf-8"))

    def edit(self, change):
        state = self.state()
        change(state)
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def texts(self):
        return [call[3] for call in self.sent()]

    def threads(self, **statuses):
        (self.folder / "threads.json").write_text(json.dumps({THREAD: statuses["status"]}), encoding="utf-8")

    def last_ping(self, minutes, since=90, name="pings.json", **more):
        (self.home / name).write_text(json.dumps({ME: {
            "at": ago(minutes), "since": ago(since), "goal": ago(minutes), **more}}), encoding="utf-8")


class Goal(Case):
    def test_it_is_kept_with_the_full_path_listed_and_ended(self):
        before = os.getcwd()
        os.chdir(self.folder)
        self.addCleanup(os.chdir, before)
        self.ran("goal", "goal.md", "--every", "30")
        os.chdir(before)
        goal = self.row()["goal"]
        self.assertEqual((goal["file"], goal["every"], sorted(goal)),
                         (str(self.goal_file.resolve()), 30, ["every", "file", "last_ping_at", "last_reply", "proofs", "since"]))
        self.assertIn(f"change: goal quiet by session {ME}", self.log())
        self.ran("goal", "done")
        self.assertIsNone(self.row()["goal"])
        self.assertIn(f"change: goal done quiet by session {ME}", self.log())

    def test_registering_keeps_it(self):
        self.goal()
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.assertEqual(self.row()["goal"]["every"], 15)

    def test_only_the_session_itself_or_the_owner_may(self):
        for own in ("someone-else", None):
            code, text = self.run_main("goal", str(self.goal_file), "--every", "15", "--id", ME, own=own)
            self.assertEqual(code, 1, text)
            self.assertIn("only the session itself or Eve may", text)
            self.assertEqual(self.run_main("wait", "--until", "23:59", "--for", "the job", "--id", ME, own=own)[0], 1)
        self.assertIsNone(self.row()["goal"])
        self.assertIsNone(self.row()["wait"])
        self.ran("goal", str(self.goal_file), "--every", "15", "--id", ME, "--by", "Eve", own=None)
        self.assertEqual(self.run_main("goal", "done", "--id", ME, own="someone-else")[0], 1)
        self.assertEqual(self.row()["goal"]["every"], 15)

    def test_a_file_that_is_not_there_or_no_interval_is_refused(self):
        self.assertEqual(self.run_main("goal", str(self.folder / "none.md"), "--every", "15")[0], 1)
        self.assertEqual(self.run_main("goal", str(self.goal_file))[0], 1)
        self.assertIsNone(self.row()["goal"])

    def test_on_a_session_the_owner_switched_off_it_may_still_end_and_the_row_still_says_who(self):
        self.goal()
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        self.ran("wait", "--until", "23:59", "--for", "the job")
        self.ran("wait", "clear")
        self.ran("goal", "done")
        self.assertEqual((self.row()["changed"]["what"], self.row()["changed"]["by"]), ("set off", "Eve"))

    def test_it_is_forgotten_with_a_session_that_has_not_run_for_7_days(self):
        self.goal()
        self.ran("wait", "--until", "23:59", "--for", "the job")
        self.sessions()
        cachewarmer.check()
        self.assertIn(ME, self.state()["goals"])
        self.edit(lambda state: (state["goals"][ME].update(since=ago(60 * 24 * 8)),
                                 state["waits"][ME].update(at=ago(60 * 24 * 8), until=ago(60 * 24 * 8)),
                                 state.update(seen={})))
        cachewarmer.check()
        self.assertEqual((self.state()["goals"], self.state()["waits"]), ({}, {}))

    def test_entries_that_make_no_sense_are_dropped_and_the_check_goes_on(self):
        self.goal()
        self.edit(lambda state: state.update(goals={ME: {"file": "x"}, "b": 5}, waits={ME: {"until": "soon"}}))
        self.quiet(56)
        self.assertEqual(cachewarmer.check(short=True), 0)
        self.assertEqual(len(self.sent()), 1)                       # the plain keep-warm ping


class GoalPing(Case):
    def test_at_15_and_at_30_minutes_with_the_text_and_the_file(self):
        for every in (15, 30):
            self.goal(every)
            self.forget()
            self.quiet(every - 1)
            cachewarmer.check(short=True)
            self.assertEqual(self.sent(), [], every)
            self.quiet(every)
            cachewarmer.check(short=True)
            self.assertEqual(self.pinged(), ["quiet"], every)
            text = self.texts()[0]
            self.assertTrue(text.startswith("CacheWarmer goal ping "), text)
            self.assertIn(f"continue the goal in {self.goal_file.resolve()}. proofs marked 0 of 2, open 1 2. Go on with the next step", text)
            self.assertNotIn("{", text)
            self.assertIn(" pinged 0; goal pinged 1 (quiet); ", self.log())

    def test_after_a_quick_answer_the_next_one_comes_after_the_interval_not_at_the_next_check(self):
        self.goal()
        for minutes, sends in ((14, 0), (16, 1)):
            self.forget()
            self.quiet(minutes)                          # its "waiting: ..." reply, just after our ping
            self.last_ping(minutes + 0.1)
            cachewarmer.check(short=True)
            self.assertEqual(len(self.sent()), sends, minutes)

    def test_one_goal_ping_even_before_its_reply_is_logged(self):
        self.goal()
        self.quiet(20)
        cachewarmer.check(short=True)
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])

    def test_none_while_busy_off_parked_paused_or_for_a_t3_worker(self):
        self.goal()
        self.quiet(20, activity="working")
        cachewarmer.check(short=True)
        self.quiet(20, firstMessage="<t3_code_instructions>\nrules")
        cachewarmer.check(short=True)
        self.quiet(20)
        for stop, undo in ((("set", ME, "off"), ("set", ME, "on")), (("park", ME), ("set", ME, "on")),
                           (("pause", "--until", "23:59"), ("resume",))):
            self.ran(*stop, "--by", "Eve", own=None)
            cachewarmer.check(short=True)
            self.ran(*undo, "--by", "Eve", own=None)
        self.assertEqual(self.sent(), [])
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])               # the goal itself stayed through all of them

    def test_neither_the_price_limit_nor_cold_stops_it(self):
        self.goal()
        self.quiet(60 * 30)                                      # over every keep-warm limit, and cold
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])

    def test_setting_it_again_starts_its_hours_again(self):
        self.goal()
        self.edit(lambda state: state["goals"][ME].update(since=ago(60 * 73), over=True))
        self.goal()
        self.quiet(20)
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])

    def test_a_goal_done_between_the_list_and_the_send_gets_nothing(self):
        self.goal()
        self.quiet(20)
        real = cachewarmer.ping

        def done_first(*args, **more):
            self.ran("goal", "done")
            return real(*args, **more)

        with mock.patch.object(cachewarmer, "ping", done_first):
            cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])

    def test_without_the_minute_task_the_15_minute_check_sends_it(self):
        self.minute_pings.return_value = False
        self.goal()
        self.quiet(20)
        cachewarmer.check()
        self.assertEqual(self.pinged(), ["quiet"])
        self.assertTrue((self.home / "last_check").exists())

    def test_with_the_minute_task_the_15_minute_check_leaves_it(self):
        self.goal()
        self.quiet(20)
        cachewarmer.check()
        self.assertEqual(self.sent(), [])

    def test_a_goal_ping_to_a_cold_session_goes_after_the_caches_that_can_still_be_saved(self):
        self.goal()
        self.sessions(self.logged("quiet", 300), self.logged("warm", 56))
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["warm", "quiet"])

    def test_a_5_minute_session_with_a_goal_from_before_gets_no_ping_of_either_kind(self):
        self.goal()
        for minutes in (3.5, 16, 56, 120):
            self.sessions(self.logged("quiet", minutes, price=test_short.SHORT))
            for short in (True, False):
                cachewarmer.check(short=short)
            self.assertEqual(self.sent(), [], minutes)
        self.assertIn("pinged 0; skipped 5-minute cache 1", self.log())     # by the 15-minute check: the minute check says nothing by itself
        self.assertEqual(cachewarmer.goal_why_not(
            cachewarmer.list_sessions()[0][0], cachewarmer.load_state(), cachewarmer.local_now(), None,
            cachewarmer.local_now()), "5-minute cache")

    def test_it_is_not_a_spacing_for_the_price_limit_and_is_counted_apart_for_the_day(self):
        self.goal()
        self.quiet(24)                                   # its reply to a keep-warm ping: the same quiet stretch
        at, since = (cachewarmer.local_now() - timedelta(minutes=m) for m in (25, 90))    # as the check writes them
        (self.home / "pings.json").write_text(
            json.dumps({ME: {"at": at.isoformat(), "since": since.isoformat(), "every": 56}}), encoding="utf-8")
        cachewarmer.check(short=True)
        entry = json.loads((self.home / "pings.json").read_text(encoding="utf-8"))[ME]
        self.assertEqual((entry["every"], entry["goal"]), (56, entry["at"]))
        day = json.loads((self.home / "daily.json").read_text(encoding="utf-8"))["sessions"][ME]
        self.assertEqual((len(day["goals"]), day["pings"]), (1, []))

    def test_the_daily_line_names_goal_pings_and_leaves_them_out_of_the_price_figures(self):
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        self.home.mkdir(parents=True)
        (self.home / "daily").mkdir()
        (self.home / "daily" / f"{yesterday.astimezone().date()}.steps.jsonl").write_text("", encoding="utf-8")   # measured
        (self.home / "daily.json").write_text(json.dumps({"sessions": {ME: {
            "file": None, "pings": [], "goals": [yesterday.isoformat()] * 2}}}), encoding="utf-8")
        cachewarmer.daily_line(cachewarmer.local_now())
        self.assertIn(": pings 0, their cache cost $0.00; goal pings 2; warming saved $0.00", self.log())

    def test_a_dry_run_says_it_and_writes_nothing(self):
        self.goal()
        self.quiet(20)
        before = (self.home / "state.json").read_text(encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cachewarmer.check(dry_run=True, short=True)
        self.assertIn("would goal ping", out.getvalue())
        self.assertEqual(self.sent(), [])
        self.assertEqual((self.home / "state.json").read_text(encoding="utf-8"), before)


class SecondRead(Case):
    """Odd cases of the goal ping and the wait."""

    def waits(self, *args):
        self.ran("wait", *args)

    def a_file_that_is_there(self):
        self.waits("--file", str(self.goal_file))

    def sent_aged(self, seconds):
        """The wake's send was `seconds` ago: the time until the next check."""
        self.edit(lambda state: state["waits"][ME].update(
            sent=(cachewarmer.local_now() - timedelta(seconds=seconds)).isoformat()))

    def pause(self):
        self.ran("pause", "--until", "23:59", "--by", "Eve", own=None)

    # only a listed end, or a request that waits for an answer

    def test_a_thread_that_has_not_ended_wakes_nobody(self):
        self.waits("--thread", THREAD)
        for status in ("preparing", "queued", "waiting", "idle", "some_new_state"):
            self.threads(status=status)
            cachewarmer.check(short=True)
            self.assertEqual(self.sent(), [], status)

    def test_every_end_of_a_thread_wakes(self):
        for status in ("completed", "failed", "interrupted", "cancelled", "rolled_back"):
            self.forget()
            self.threads(status="running")
            self.waits("--thread", THREAD)
            self.threads(status=status)
            cachewarmer.check(short=True)
            self.assertEqual(self.texts(), [f"CacheWarmer: thread {THREAD} ended ({status}); continue."])

    def test_a_thread_that_stands_at_a_request_wakes_its_lead(self):
        self.waits("--thread", THREAD)
        self.threads(status={"status": "running", "pendingRequestCount": 1})
        cachewarmer.check(short=True)
        self.assertEqual(self.texts(), [f"CacheWarmer: thread {THREAD} waits for an answer; continue."])

    # a goal ping whose turn failed

    def test_a_goal_ping_whose_turn_failed_is_followed_by_another(self):
        self.goal()
        failed = json.dumps({"type": "message", "message": {
            "role": "assistant", "provider": "anthropic", "stopReason": "error",
            "timestamp": int((cachewarmer.local_now() - timedelta(minutes=29.8)).timestamp() * 1000),
            "usage": {"input": 0, "cacheRead": 0, "cacheWrite": 0, "cost": {}}}})
        self.sessions({**self.logged("quiet", 40, failed), "modified": ago(29.8)})
        self.last_ping(30, since=40)
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["quiet"])

    def test_the_words_a_failed_request_broke_off_in_are_no_answer_to_a_goal_ping(self):
        now = cachewarmer.local_now()
        log, lines = self.folder / "broken.jsonl", []
        for minutes, more in ((3, {"stopReason": "error"}), (2, {})):
            lines.append(json.dumps({"type": "message", "timestamp": (now - timedelta(minutes=minutes)).isoformat(), "message": {
                "role": "assistant", "content": [{"type": "text", "text": f"needs Eve: {minutes}"}], **more}}))
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            goal = cachewarmer.heard({"since": ago(60), "last_ping_at": ago(5)}, log, [], False, "Eve")
            self.assertEqual(goal.get("last_reply", {}).get("text"), None if more else "2")

    # a wait that is true is never dropped unread

    def test_a_wait_until_a_time_past_limit_hours_still_wakes(self):
        self.waits("--until", "2099-01-01T09:00", "--for", "the job")
        self.edit(lambda state: state["waits"][ME].update(at=ago(60 * 73)))
        cachewarmer.check(short=True)
        self.assertIsNotNone(self.row()["wait"], "its time is far ahead: it is not old yet")
        self.edit(lambda state: state["waits"][ME].update(until=ago(1)))
        cachewarmer.check(short=True)
        self.assertEqual(len(self.sent()), 1, self.log())

    def test_an_old_wait_that_came_true_is_sent_not_dropped(self):
        self.a_file_that_is_there()
        self.edit(lambda state: state["waits"][ME].update(at=ago(60 * 73)))
        self.pause()
        cachewarmer.check(short=True)
        self.assertIsNotNone(self.row()["wait"], "held by the pause, and true: kept")
        self.ran("resume", "--by", "Eve", own=None)
        cachewarmer.check(short=True)
        self.assertEqual(len(self.sent()), 1)
        self.assertNotIn("too old", self.log())

    # a pause of all holds wakes

    def test_a_pause_of_all_holds_a_wake_and_keeps_the_wait(self):
        self.a_file_that_is_there()
        self.pause()
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])
        self.assertIsNotNone(self.row()["wait"])
        self.ran("resume", "--by", "Eve", own=None)
        cachewarmer.check(short=True)
        self.assertEqual(len(self.sent()), 1)

    # the pace

    def test_the_15_minute_check_keeps_a_15_and_a_30_minute_pace(self):
        self.minute_pings.return_value = False
        for every in (15, 30):
            self.forget()
            self.goal(every)
            self.quiet(every - 0.1)              # sent 6 seconds into the check one interval ago
            self.last_ping(every - 0.1)
            cachewarmer.check()
            self.assertEqual(self.pinged(), ["quiet"], every)
            self.forget()
            self.quiet(every - 3)
            self.last_ping(every - 3)
            cachewarmer.check()
            self.assertEqual(self.sent(), [], every)

    def test_the_minute_check_keeps_the_pace_to_half_a_minute(self):
        self.goal()
        for minutes, sends in ((14.3, 0), (14.7, 1)):
            self.forget()
            self.quiet(minutes)
            self.last_ping(minutes)
            cachewarmer.check(short=True)
            self.assertEqual(len(self.sent()), sends, minutes)

    # no goal on the 5-minute cache

    def test_a_goal_is_refused_on_the_5_minute_cache(self):
        self.sessions(self.logged("quiet", 3, price=test_short.SHORT))
        code, text = self.run_main("goal", str(self.goal_file), "--every", "15")
        self.assertEqual(code, 1, text)
        self.assertIn("a session on the 5-minute cache is never pinged", text)
        self.assertNotIn("1 hour", text)
        self.assertEqual(len(text.strip().splitlines()), 1)
        self.assertIsNone(self.row()["goal"])

    # a session the daemon put away

    def test_a_wait_of_a_session_that_is_no_longer_listed_wakes_it_by_its_id(self):
        self.a_file_that_is_there()
        self.sessions()
        cachewarmer.check(short=True)
        self.assertEqual([call[2] for call in self.sent()], [ME])
        self.assertNotIn(ME, self.state()["waits"])

    def test_a_far_wait_of_a_session_long_gone_is_not_forgotten_before_its_time(self):
        self.waits("--until", "2099-01-01T09:00", "--for", "the job")
        self.edit(lambda state: (state["waits"][ME].update(at=ago(60 * 24 * 8)), state.update(seen={})))
        self.sessions()
        cachewarmer.check()
        self.assertIn(ME, self.state()["waits"])

    # a wake whose send timed out

    def timed_out_wake(self):
        self.a_file_that_is_there()
        with mock.patch.object(cachewarmer, "send", return_value="timeout"):
            cachewarmer.check(short=True)
        self.assertIsNotNone(self.row()["wait"])

    def test_it_is_not_sent_again_within_the_same_minute(self):
        self.timed_out_wake()
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])

    def test_it_is_sent_once_more_when_the_log_was_not_written_since(self):
        self.timed_out_wake()
        self.sent_aged(60)
        with mock.patch.object(cachewarmer, "send", return_value="timeout") as send:
            cachewarmer.check(short=True)
            self.assertIsNone(self.row()["wait"])        # once more, and no third time
            cachewarmer.check(short=True)
        self.assertEqual(send.call_count, 1)
        self.assertIn("is there; continue.", send.call_args.args[1])

    def test_it_is_dropped_without_a_send_when_its_message_is_in_the_log(self):
        self.a_file_that_is_there()
        with mock.patch.object(cachewarmer, "send", return_value="timeout") as send:
            cachewarmer.check(short=True)
        self.sent_aged(60)
        self.quiet(0.2, activity="working")
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "custom_message", "customType": "agent_message", "timestamp": ago(0.5),
                                     "details": {"message": send.call_args.args[1]}}) + "\n")
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])
        self.assertIsNone(self.row()["wait"])
        self.assertIn("wait: quiet woken", self.log())

    def test_the_keep_warm_ping_says_nothing_of_a_wait_whose_wake_is_on_its_way(self):
        self.timed_out_wake()
        state = cachewarmer.load_state()
        self.assertIn("sent", state["waits"][ME])
        self.sent_aged(5)
        self.quiet(56)
        cachewarmer.check(short=True)
        self.assertNotIn("You wait for", "".join(self.texts()))

    # a failed send puts the wait back only if nothing ended it meanwhile

    def test_a_failed_send_does_not_bring_back_a_wait_ended_during_it(self):
        self.any_size()
        for stop in (("wait", "clear"), ("goal", "done"), ("park", ME, "--by", "Eve"), ("set", ME, "off")):
            self.forget()
            self.edit(lambda state: [state.get(key, {}).clear() for key in ("parked", "owner_park", "owner_set")])      # as if lifted
            self.ran("set", ME, "on")
            self.a_file_that_is_there()

            def ended_meanwhile(*args, **more):
                self.ran(*stop, own=None if "Eve" in stop else ME)
                return "exit 1"
            with mock.patch.object(cachewarmer, "send", ended_meanwhile):
                cachewarmer.check(short=True)
            self.assertNotIn(ME, self.state()["waits"], stop)

    # the rest

    def test_a_brace_in_the_goals_path_is_not_filled_and_no_newline_goes_into_a_message(self):
        odd = self.folder / "{time}.md"
        odd.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.ran("goal", str(odd), "--every", "15")
        self.quiet(20)
        cachewarmer.check(short=True)
        self.assertIn("{time}.md.", self.texts()[0])
        self.forget()
        self.edit(lambda state: state["goals"][ME].update(file="a\nb\rc\x00d.md"))
        self.quiet(20)
        cachewarmer.check(short=True)
        self.assertIn("in abcd.md.", self.texts()[0])
        self.forget()
        self.waits("--until", "23:59", "--for", "the job")
        self.edit(lambda state: state["waits"][ME].update(file="no\nsuch\u2028file"))
        self.quiet(56)
        cachewarmer.check(short=True)
        self.assertIn("or the file nosuchfile);", self.texts()[0])

    def test_until_the_minute_it_is_means_now(self):
        now = cachewarmer.local_now().replace(hour=10, minute=0, second=40, microsecond=0)
        with mock.patch.object(cachewarmer, "local_now", return_value=now):
            self.waits("--until", "10:00", "--for", "the job")
            self.assertLessEqual(datetime.fromisoformat(self.state()["waits"][ME]["until"]), now)
            self.waits("--until", "09:59", "--for", "the job")
            self.assertGreater(datetime.fromisoformat(self.state()["waits"][ME]["until"]), now + timedelta(hours=23))

    def test_a_thread_t3_does_not_know_is_refused(self):
        code, text = self.run_main("wait", "--thread", "box:not-there")
        self.assertEqual(code, 1, text)
        self.assertIn("T3 does not know", text)
        self.assertIsNone(self.row()["wait"])


class Wait(Case):
    def waits(self, *args):
        self.ran("wait", *args)

    def due(self, **fields):
        self.edit(lambda state: state["waits"][ME].update(fields))

    def test_by_time_it_wakes_once_and_is_dropped(self):
        self.goal()
        self.waits("--until", "23:59", "--for", "the job")
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])
        self.due(until=ago(1))
        cachewarmer.check(short=True)
        cachewarmer.check(short=True)
        self.assertEqual(len(self.sent()), 1)
        self.assertRegex(self.texts()[0], rf"^CacheWarmer: it is \d?\d:\d\d[ap]m; continue the goal in ")
        self.assertIn(f"{self.goal_file.resolve()}. proofs marked 0 of 2", self.texts()[0])
        self.assertRegex(self.log(), r"wait: quiet woken, it is \d?\d:\d\d[ap]m")
        self.assertIsNone(self.row()["wait"])

    def test_a_t3_that_hangs_takes_none_of_the_1_hour_pings_time(self):
        names = [f"held{number}" for number in range(9)]
        self.sessions(*(self.logged(name, 5) for name in names), self.logged("quiet", 56))
        for name in names:
            self.ran("wait", "--thread", THREAD, own=f"durable-{name}")
        clock = [1000.0]

        def hangs(thread):
            clock[0] += cachewarmer.T3_TIMEOUT
        with mock.patch.object(cachewarmer.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(cachewarmer, "thread_state", side_effect=hangs) as looked:
            cachewarmer.check(short=True)
        self.assertEqual(looked.call_count, cachewarmer.HOUR_BUDGET // 2 // cachewarmer.T3_TIMEOUT)
        self.assertEqual(self.pinged(), ["quiet"])

    def test_a_hung_t3_and_hung_sends_together_end_within_two_minutes(self):
        waiting = [f"held{number}" for number in range(9)]
        self.sessions(*(self.logged(name, 5) for name in waiting),
                      *(self.logged(f"due{number}", 55) for number in range(8)))
        for name in waiting:
            self.ran("wait", "--thread", THREAD, own=f"durable-{name}")
        clock, tried = [1000.0], []

        def hangs(thread):
            clock[0] += cachewarmer.T3_TIMEOUT

        def slow(session, *args, **more):
            tried.append(session["name"])
            clock[0] += 20
            return "timeout"
        listing = cachewarmer.list_sessions

        def listed(*args, **more):
            clock[0] += 5                               # a busy daemon: each look before a send costs
            return listing(*args, **more)
        with mock.patch.object(cachewarmer.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(cachewarmer, "thread_state", side_effect=hangs), \
                mock.patch.object(cachewarmer, "list_sessions", listed), \
                mock.patch.object(cachewarmer, "send", slow):
            cachewarmer.check(short=True)
        self.assertLess(clock[0] - 1000.0, 2 * 60)
        self.assertTrue(tried, "no 1-hour ping was tried")

    def test_by_file_made_absolute_and_without_a_goal(self):
        before = os.getcwd()
        os.chdir(self.folder)
        self.addCleanup(os.chdir, before)
        self.waits("--file", "built.txt")
        os.chdir(before)
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])
        built = self.folder.resolve() / "built.txt"
        built.write_text("", encoding="utf-8")
        cachewarmer.check(short=True)
        self.assertEqual(self.texts(), [f"CacheWarmer: {built} is there; continue."])

    def test_by_thread_once_it_is_neither_running_nor_starting(self):
        self.waits("--thread", THREAD)
        for status in ("running", "starting", "junk"):
            self.threads(status=status)
            cachewarmer.check(short=True)
            self.assertEqual(self.sent(), [], status)
        (self.folder / "threads.json").write_text("{}", encoding="utf-8")      # no such thread
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])
        self.threads(status="completed")
        cachewarmer.check(short=True)
        self.assertEqual(self.texts(), [f"CacheWarmer: thread {THREAD} ended (completed); continue."])
        call = json.loads((self.folder / "t3calls.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(call, ["thread", "show", THREAD, "--json", "--messages", "0"])

    def test_a_thread_read_that_hangs_is_not_yet(self):
        self.waits("--thread", THREAD)
        self.threads(status="hang")
        with mock.patch.object(cachewarmer, "T3_TIMEOUT", 1):
            self.assertEqual(cachewarmer.check(short=True), 0)
        self.assertEqual(self.sent(), [])
        self.assertIsNotNone(self.row()["wait"])

    def test_several_whichever_comes_first(self):
        self.waits("--until", "23:59", "--for", "the job", "--file", str(self.folder / "never"), "--thread", THREAD)
        self.threads(status="failed")
        cachewarmer.check(short=True)
        self.assertIn("ended (failed)", self.texts()[0])
        self.assertIsNone(self.row()["wait"])

    def test_a_thread_id_a_shell_could_read_or_nothing_to_wait_for_is_refused(self):
        for args in (("--thread", 'x"&calc'), ("--thread", "-x"), ()):
            code = 1
            with contextlib.suppress(SystemExit):
                code = self.run_main("wait", *args)[0]
            self.assertEqual(code, 1, args)
        self.assertIsNone(self.row()["wait"])

    def test_a_busy_session_keeps_its_wait_until_it_is_idle(self):
        self.waits("--until", "23:59", "--for", "the job")
        self.due(until=ago(1))
        self.quiet(1, activity="working")
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])
        self.assertIsNotNone(self.row()["wait"])
        self.quiet(1)
        cachewarmer.check(short=True)
        self.assertEqual(len(self.sent()), 1)

    def test_park_off_and_goal_done_drop_it_and_clear_does(self):
        self.any_size()
        for stop in (("park", ME, "--by", "Eve"), ("set", ME, "off"), ("goal", "done"), ("wait", "clear"),
                     ("register", "--id", ME, "--purpose", "p", "--when-idle", "park", "--by", "Eve"),
                     ("register", "--purpose", "p", "--when-idle", "off")):
            self.edit(lambda state: [state.get(key, {}).clear() for key in ("parked", "owner_park", "owner_set")])      # as if lifted
            self.ran("set", ME, "on")
            self.waits("--until", "23:59", "--for", "the job")
            self.ran(*stop, own=None if "Eve" in stop else ME)
            self.assertNotIn(ME, self.state()["waits"], stop)

    def test_a_pause_holds_goal_pings(self):
        self.goal()
        self.quiet(20)
        self.ran("pause", "--until", "23:59", "--by", "Eve", own=None)
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])
        self.ran("resume", "--by", "Eve", own=None)
        cachewarmer.check(short=True)
        self.assertIn("goal ping", self.texts()[0])

    def kinds_of_wait(self):
        """(the arguments, how the keep-warm ping names it)"""
        until = (cachewarmer.local_now() + timedelta(hours=2)).replace(second=0, microsecond=0)
        never = self.folder / "never.txt"
        return ((("--until", until.isoformat(), "--for", "the job"), f"the job ({cachewarmer.clock(until)})"),
                (("--file", str(never)), "the file never.txt"),
                (("--thread", THREAD), f"T3 thread {THREAD}"),
                (("--thread", THREAD, "--file", str(never)), f"the file never.txt or T3 thread {THREAD}"))

    def test_every_wait_holds_goal_pings_back_and_the_keep_warm_ping_names_it(self):
        self.goal()
        self.threads(status="running")
        for wait, named in self.kinds_of_wait():
            self.forget()
            self.waits(*wait)
            self.quiet(20)
            cachewarmer.check(short=True)
            self.assertEqual(self.sent(), [], wait)
            self.quiet(56)
            cachewarmer.check(short=True)
            self.assertRegex(self.texts()[0], r"^CacheWarmer: this message only keeps your prompt cache warm\.", wait)
            self.assertTrue(self.texts()[0].endswith(
                f" You wait for {named}; if that is no longer right, this one call is allowed: "
                f"python {Path(cachewarmer.__file__).resolve().as_posix()} wait clear."), self.texts()[0])

    def test_without_a_wait_the_keep_warm_ping_says_nothing_of_one(self):
        self.quiet(56)
        cachewarmer.check(short=True)
        self.assertNotIn("You wait for", self.texts()[0])

    def test_a_wait_limit_hours_old_is_dropped_and_the_goal_pings_go_on(self):
        self.goal()
        self.threads(status="running")
        self.waits("--thread", THREAD)
        self.quiet(20)
        self.due(at=ago(60 * 71))
        cachewarmer.check(short=True)
        self.assertEqual(self.sent(), [])
        self.assertIsNotNone(self.row()["wait"])
        self.due(at=ago(60 * 73))
        cachewarmer.check(short=True)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("goal ping", self.texts()[0])
        self.assertIsNone(self.row()["wait"])
        self.assertEqual(self.log().count("wait: quiet dropped, too old"), 1)

    def test_a_dry_run_drops_no_old_wait(self):
        self.waits("--thread", THREAD)
        self.due(at=ago(60 * 73))
        with contextlib.redirect_stdout(io.StringIO()):
            cachewarmer.check(dry_run=True, short=True)
        self.assertIsNotNone(self.row()["wait"])

    def test_a_woken_session_gets_no_ping_beside_it(self):
        for goal in (False, True):
            self.forget()
            if goal:
                self.goal()
            self.quiet(56)                                   # its keep-warm ping is due too
            self.waits("--file", str(self.goal_file))
            cachewarmer.check(short=True)
            self.assertEqual(len(self.sent()), 1, goal)
            self.assertIn("is there", self.texts()[0])

    def test_a_send_that_fails_keeps_the_wait_and_is_said_once(self):
        self.waits("--file", str(self.goal_file))
        (self.folder / "plan.json").write_text(json.dumps([{"exit": 1}, {"exit": 1}]), encoding="utf-8")
        cachewarmer.check(short=True)
        cachewarmer.check(short=True)
        self.assertIsNotNone(self.row()["wait"])
        self.assertEqual(self.log().count("wait: quiet not woken (exit 1)"), 1)
        cachewarmer.check(short=True)
        self.assertIsNone(self.row()["wait"])

    def test_without_the_minute_task_the_15_minute_check_looks(self):
        self.minute_pings.return_value = False
        self.waits("--file", str(self.goal_file))
        cachewarmer.check()
        self.assertEqual(len(self.sent()), 1)

    def test_with_the_minute_task_the_15_minute_check_does_not(self):
        self.waits("--file", str(self.goal_file))
        cachewarmer.check()
        self.assertEqual(self.sent(), [])

    def test_a_dry_run_says_it_and_keeps_the_wait(self):
        self.waits("--file", str(self.goal_file))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cachewarmer.check(dry_run=True, short=True)
        self.assertIn("would wake", out.getvalue())
        self.assertEqual(self.sent(), [])
        self.assertIsNotNone(self.row()["wait"])

    def test_the_listing_carries_it(self):
        self.waits("--until", "23:59", "--for", "the job", "--thread", THREAD)
        wait = self.row()["wait"]
        self.assertEqual((wait["thread"], wait["file"], sorted(wait)), (THREAD, None, ["file", "for", "thread", "until"]))
        self.assertEqual(datetime.fromisoformat(wait["until"]).minute, 59)


if __name__ == "__main__":
    unittest.main()
