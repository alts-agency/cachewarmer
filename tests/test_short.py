"""The 5-minute cache: found from a session's log, listed as such and never pinged; the minute check; `start.py`."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import install  # noqa: E402
import start  # noqa: E402
import support  # noqa: E402
import test_cli  # noqa: E402

LONG, SHORT = 20.0, 12.5      # Fable's price of a cache write per million, input being 10


def reply(minutes_ago, write_price=SHORT, write=1000, read=300000, provider="anthropic", read_price=None, output=None):
    """`read_price`: what a cache read cost per million; without it the log says nothing about that. `output`: the
    tokens it wrote, and what they cost at 5 dollars a million."""
    sent = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    cost = {"input": 2e-05, "cacheWrite": write * write_price / 1e6}
    if read_price:
        cost["cacheRead"] = read * read_price / 1e6
    usage = {"input": 2, "cacheRead": read, "cacheWrite": write, "cost": cost}
    if output is not None:
        usage["output"], cost["output"] = output, output * 5 / 1e6
    return json.dumps({"type": "message", "message": {
        "role": "assistant", "provider": provider, "timestamp": int(sent.timestamp() * 1000), "usage": usage}})


class LastWrite(unittest.TestCase):
    def billed(self, *lines):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.jsonl"
            path.write_text("\n".join(['{"type":"session"}', *lines]) + "\n", encoding="utf-8")
            return cachewarmer.last_write(str(path))

    def used(self, *lines):
        """How many minutes ago the last request that used the cache was sent."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.jsonl"
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return round((datetime.now(timezone.utc) - cachewarmer.cache_used(path)[0]).total_seconds() / 60)

    def test_the_price_of_the_write_says_which_cache(self):
        self.assertTrue(self.billed(reply(1))[0])
        self.assertFalse(self.billed(reply(1, LONG))[0])

    def test_the_newest_write_wins_over_an_earlier_one(self):
        self.assertTrue(self.billed(reply(60, LONG), reply(1))[0])
        self.assertFalse(self.billed(reply(60), reply(1, LONG))[0])

    def test_a_reply_that_only_read_is_the_last_request(self):
        lines = reply(9), reply(2, write=0)
        self.assertEqual((self.billed(*lines)[0], self.used(*lines)), (True, 2))

    def test_a_failed_request_did_not_touch_the_cache(self):
        failed = json.loads(reply(1, write=0, read=0))           # as the harness logs one
        failed["message"].update(stopReason="error", content=[])
        failed["message"]["usage"]["input"] = 0
        self.assertEqual(self.used(reply(9), json.dumps(failed)), 9)

    def test_a_newest_write_that_cannot_be_priced_does_not_fall_back_to_an_older_one(self):
        unpriced = json.loads(reply(1, LONG))
        unpriced["message"]["usage"]["input"] = 0
        self.assertIsNone(self.billed(reply(10, SHORT), json.dumps(unpriced)))

    def test_nothing_to_tell_means_one_hour(self):
        self.assertIsNone(self.billed(reply(1, provider="openai-codex")))
        self.assertIsNone(self.billed('{"cut": "assistant'))
        self.assertIsNone(cachewarmer.last_write(None))
        self.assertIsNone(cachewarmer.last_write(str(ROOT / "no-such.jsonl")))


class Rhythm(unittest.TestCase):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    state = cachewarmer.default_state()

    def why(self, seconds, **more):
        session = {"sessionId": "a", "activity": "idle", "modified": self.now - timedelta(seconds=seconds), **more}
        return cachewarmer.why_not(session, self.state, session["modified"], self.now)

    def test_a_5_minute_session_is_never_due_and_has_no_next_ping(self):
        self.assertEqual({self.why(s, short=True) for s in (1, 170, 284, 285, 3360, 90000)}, {"5-minute cache"})
        session = {"sessionId": "a", "activity": "idle", "short": True, "modified": self.now - timedelta(seconds=90)}
        self.assertEqual(cachewarmer.next_ping(session, self.state, session["modified"], self.now), (None, "5-minute cache"))

    def test_a_1_hour_session_is_as_before(self):
        self.assertEqual([self.why(s) for s in (240, 38 * 60, 57 * 60)], ["recent", None, "cold"])

    def test_what_holds_every_ping_and_the_end_of_a_handover_come_first(self):
        self.assertEqual(self.why(200, short=True, activity="working"), "busy")
        self.assertEqual(self.why(200, short=True, worker=True), "T3 worker")
        for more, reason in (({"off": ["a"]}, "off"), ({"ends": {"a": {"at": self.now.isoformat(), "tries": 0, "to": "b"}}}, "ending"),
                             ({"paused_until": (self.now + timedelta(hours=1)).isoformat()}, "paused")):
            with mock.patch.object(self, "state", {**self.state, **more}):
                self.assertEqual(self.why(200, short=True), reason)


class ShortCheck(support.Home, unittest.TestCase):
    """The commands, with one session on each cache beside the rows Cli's tests use."""

    def logged(self, name, minutes_ago, price=SHORT, **more):
        path = self.folder / f"{name}.jsonl"
        path.write_text(reply(minutes_ago, price) + "\n", encoding="utf-8")
        return {**test_cli.row(name, minutes_ago, **more), "sessionFile": str(path)}

    def setUp(self):
        test_cli.Cli.setUp(self)
        self.old = json.loads((self.folder / "sessions.json").read_text(encoding="utf-8"))["sessions"]
        self.sessions(*self.old, self.logged("five", 3.5), self.logged("hour", 3.5, LONG))

    def test_a_quiet_minute_writes_nothing(self):
        self.sessions(self.logged("five", 3.5), self.logged("busy", 3.5, activity="working"), self.logged("cold", 6))
        self.assertEqual(self.run_cli("check", "--short").returncode, 0)
        self.assertEqual(self.sent(), [])
        self.assertFalse((self.home / "cachewarmer.log").exists())

    def test_a_minute_check_that_cannot_run_says_so_once_an_hour(self):
        for _ in range(2):
            self.assertEqual(self.run_cli("check", "--short", fail="sessions").returncode, 1)
        self.assertEqual(self.log().count("check failed"), 1)
        marker = self.home / "short_failed"
        os.utime(marker, (time.time() - 3660,) * 2)
        self.run_cli("check", "--short", fail="sessions")
        self.assertEqual(self.log().count("check failed"), 2)
        for _ in range(2):                   # the 15-minute check says it every time, as before
            self.run_cli("check", fail="sessions")
        self.assertEqual(self.log().count("check failed"), 4)

    def test_the_window_is_told_which_cache(self):
        caches = {s["name"]: s["cache"] for s in self.listed()["sessions"]}
        self.assertEqual((caches["five"], caches["hour"], caches["quiet"]), ("5m", "1h", None))        # a session with no log: unknown


class NeverPinged(support.Home, unittest.TestCase):
    """The commands as a session on the 5-minute cache, and those beside it, run into them; the minute check runs."""
    ME, NEXT, LINE = "durable-quiet", "durable-next", "is on the 5-minute cache and never pinged"
    WARM = "kept warm while that pays"
    logged = ShortCheck.logged

    def setUp(self):
        self.make_folder()
        support.install(self)
        self.minute = mock.Mock(return_value=True)
        for patch in (mock.patch.object(cachewarmer, "minute_pings", self.minute), mock.patch.dict(os.environ)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("RLM_SESSION_ID", None)
        self.home.mkdir()
        self.goal_file = self.folder / "goal.md"
        self.goal_file.write_text(scratch.GOAL_FILE, encoding="utf-8")

    def tearDown(self):                      # whatever was run
        self.assertEqual([name for name in ("pings5.json", "daily5.json") if (self.home / name).exists()], [])

    def quiet(self, minutes, price=SHORT, name="quiet", **more):
        """The one session: its last request `minutes` ago."""
        self.sessions(self.big(minutes, price, name, **more))

    def big(self, minutes, price=SHORT, name="quiet", read=300_000, **more):
        row = self.logged(name, minutes, price, **more)
        Path(row["sessionFile"]).write_text(reply(minutes, price, read=read) + "\n", encoding="utf-8")
        return row

    def ran(self, *args, own=None, code=0):
        with mock.patch.dict(os.environ, {"RLM_SESSION_ID": own} if own else {}):
            done = self.run_cli(*args)
        self.assertEqual(done.returncode, code, done.stderr)
        return done.stdout + done.stderr

    def checks(self):
        """Every way of a check; what they printed."""
        return "".join(self.ran("check", *args) for args in (("--short", "--dry-run"), ("--dry-run",), ("--short",), ()))

    def row(self, name="quiet"):
        return next(row for row in self.listed()["sessions"] if row["name"] == name)

    def state(self):
        return json.loads((self.home / "state.json").read_text(encoding="utf-8"))

    def save(self, **state):
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def a_goal(self, key=ME):
        return {key: {"file": str(self.goal_file), "every": 15, "since": datetime.now(timezone.utc).isoformat(), "proofs": {}}}

    def test_no_check_of_either_kind_pings_it_however_long_it_is_quiet(self):
        for minute in (True, False):
            self.minute.return_value = minute
            for minutes in (1, 3.5, 10, 56, 1500):
                self.quiet(minutes)
                said = self.checks()
                self.assertEqual((self.sent(), "would ping 0" in said, "would goal" in said), ([], True, False), minutes)
                row = self.row()
                self.assertEqual((row["cache"], row["reason"], row["next_ping"], row["warm"]), ("5m", "5-minute cache", None, True))
            self.assertIn("skipped 5-minute cache 1", self.log().splitlines()[-1])

    def test_its_row_says_never_pinged_also_while_it_is_busy_or_off_and_no_other_row_does(self):
        self.sessions(self.big(5), self.big(5, name="busy", activity="working"), self.big(5, name="off"), self.big(5, LONG, "hour"))
        self.save(off=["durable-off"])
        rows = {row["name"]: (row["reason"], row.get("never_pinged")) for row in self.listed()["sessions"]}
        self.assertEqual(rows, {"quiet": ("5-minute cache", True), "busy": ("busy", True), "off": ("off", True), "hour": (None, None)})

    def test_the_files_of_the_older_version_are_neither_read_nor_written(self):
        self.quiet(3.5)
        for name, text in (("pings5.json", '{"durable-quiet": {"at": "x"}}'), ("daily5.json", "{cut")):
            (self.home / name).write_text(text, encoding="utf-8")
        self.checks()
        self.listed()
        for name, text in (("pings5.json", '{"durable-quiet": {"at": "x"}}'), ("daily5.json", "{cut")):
            self.assertEqual((self.home / name).read_text(encoding="utf-8"), text)
            (self.home / name).unlink()

    def test_no_words_of_ours_go_into_its_gone_cache_by_themselves(self):
        for minutes in (10, 56):
            self.quiet(minutes, read=400_000)
            self.assertNotIn("would tell", self.checks())
            self.assertEqual(self.sent(), [], minutes)
        self.save(settings={"signal_idle_min": 2})
        self.quiet(3, read=400_000)                      # its cache still lives
        self.ran("check", "--short")
        self.assertIn("compact signal", self.sent()[0][3])

    def test_it_is_told_its_size_when_its_turn_has_ended_as_a_1_hour_one_is(self):
        for minutes, price in ((1, SHORT), (10, LONG)):
            (self.home / "state.json").unlink(missing_ok=True)
            before = len(self.sent())
            self.quiet(minutes, price, read=400_000, activity="working")
            self.ran("check", "--short")
            self.assertEqual(self.sent()[before:], [], price)
            self.quiet(minutes, price, read=400_000)
            self.ran("check", "--short")
            self.assertEqual(["compact signal" in call[3] for call in self.sent()[before:]], [True], price)

    def test_a_wait_for_a_time_past_its_cache_is_told_to_compact_first_and_one_for_a_file_is_not(self):
        until = ("wait", "--until", (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(), "--for", "the job")
        self.save(starts={self.ME: {"tokens": 10_000, "at": datetime.now(timezone.utc).isoformat()}})
        self.quiet(1, read=400_000)
        self.assertIn("compact first", self.ran(*until, own=self.ME))
        self.assertEqual(self.ran("wait", "--file", str(self.folder / "x"), own=self.ME), "waiting: quiet\n")
        self.quiet(1, LONG, read=400_000)
        self.assertEqual(self.ran(*until, own=self.ME), "waiting: quiet\n")

    def test_a_goal_from_before_gets_no_ping_and_a_wait_still_one_wake_whose_contract_says_so(self):
        there = self.folder / "done.txt"
        self.save(goals={self.ME: {**self.a_goal()[self.ME], "contract_due": True}})
        self.quiet(56)
        self.checks()
        self.assertEqual(self.sent(), [])
        self.ran("wait", "--file", str(there), own=self.ME)
        self.checks()
        self.assertEqual((self.sent(), self.row()["state"]), ([], "waiting"))
        there.write_text("x", encoding="utf-8")
        self.ran("check", "--short")
        self.ran("check", "--short")
        [call] = self.sent()
        self.assertIn("done.txt is there; continue the goal in", call[3])
        self.assertIn("no goal ping on the 5-minute cache", call[3])
        self.assertNotIn("a ping every", call[3])

    def test_the_row_of_one_with_a_far_wait_gives_the_true_reason_and_off_comes_first(self):
        self.quiet(10)
        self.ran("wait", "--until", (datetime.now(timezone.utc) + timedelta(hours=9)).isoformat(), "--for", "x", own=self.ME)
        row = self.row()
        self.assertEqual((row["reason"], row["state"], row["parked_why"]), ("5-minute cache", "waiting", None))
        self.ran("set", self.ME, "off", "--by", "Eve")
        self.assertEqual((self.row()["reason"], self.row()["warm"]), ("off", False))

    def test_no_answer_says_that_it_is_kept_warm_and_on_the_1_hour_cache_each_does_as_before(self):
        asks = (("park", self.ME), ("goal", "pause", "a or b?"), ("goal", "done"), ("register", "--purpose", "lead of proj"), ())
        for price in (SHORT, LONG):
            for args in asks:
                goal = self.a_goal()
                goal[self.ME].pop("proofs")
                self.save(goals=goal)
                self.quiet(1, price)
                said = self.ran(*args, own=self.ME)
                self.assertEqual((self.WARM in said, f"This session {self.LINE}." in said), (price == LONG, price == SHORT), (args, said))
                if args[:1] in (("register",), ()):
                    self.assertIn("wait --thread|--file|--until", said)
                    self.assertIn("you are woken", said)
                if args[:1] == ("register",):
                    self.assertTrue(said.startswith("registered quiet\nA lead's commands"))
                elif args:
                    self.assertIn("nd your turn", said)

    def test_where_its_cache_cannot_be_read_the_answers_stay(self):
        self.quiet(1)
        with mock.patch.dict(os.environ, {"RLM_SESSION_ID": self.ME}):
            done = self.run_cli(fail="sessions")
        self.assertEqual((done.returncode, done.stdout.rstrip("\n")), (0, cachewarmer.card()))

    def test_a_goal_that_a_handover_moves_there_is_said_to_get_no_ping(self):
        for price in (SHORT, LONG):
            for paused in (False, True):
                self.sessions(self.big(20, LONG), self.big(20, price, "next"))
                goal = self.a_goal()
                if paused:
                    goal[self.ME]["paused"] = {"text": "a or b?", "at": datetime.now(timezone.utc).isoformat()}
                self.save(goals=goal, registered={self.ME: {
                    "purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": datetime.now(timezone.utc).isoformat()}})
                said = self.ran("handover", self.ME, self.NEXT, "--by", "Eve")
                self.assertIn(self.NEXT, self.state()["goals"])
                if price == LONG:
                    self.assertIn("a ping every 15 minutes of quiet", said)
                    self.assertNotIn("5-minute", said)
                    continue
                self.assertNotIn("a ping every", said)
                self.assertIn("no goal ping on the 5-minute cache", said)
                self.assertIn(f"next {self.LINE}. No goal ping goes to it", said)
                self.assertEqual("a wait still wakes it" in said, not paused)
                self.checks()
                self.assertNotIn("active-next", [call[2] for call in self.sent()])

    def test_a_helper_there_is_told_that_a_reason_brings_it_its_wakes_and_no_ping(self):
        there = self.folder / "there.txt"
        there.write_text("x", encoding="utf-8")
        steward = ("register", "--purpose", "steward")
        self.quiet(56)
        said = self.ran(*steward, own=self.ME)
        self.assertIn('To be woken by its waits, register again with --why "<reason>". On the 5-minute cache it is never pinged', said)
        self.assertNotIn("kept warm", said)
        self.assertEqual(self.row()["reason"], "off")
        for args in (("wait", "--file", str(there)), ("park", self.ME), ()):
            said = self.ran(*args, own=self.ME)
            self.assertIn("On the 5-minute cache it is never pinged", said, args)
            self.assertNotIn("kept warm", said, args)
        said = self.ran(*steward, "--why", "x", own=self.ME)
        self.assertNotIn("kept warm", said)
        self.ran("wait", "--file", str(there), own=self.ME)
        self.checks()
        self.assertEqual([call[3] for call in self.sent()], [f"CacheWarmer: {there.resolve()} is there; continue."])
        self.quiet(56, LONG)
        self.save()
        self.assertIn('To be kept warm, register again with --why "<reason>".\n', self.ran(*steward, own=self.ME))
        self.assertIn(self.WARM, self.ran(*steward, "--why", "x", own=self.ME))

    def test_one_that_the_owner_switched_off_is_promised_no_warmth_either(self):
        self.quiet(1)
        self.ran("set", self.ME, "off", "--by", "Eve")
        said = self.ran("goal", "done", own=self.ME)
        self.assertIn("Only Eve switches it on. On the 5-minute cache it is never pinged, switched on or not.", said)
        self.assertNotIn("kept warm", said)

    def test_no_option_or_help_offers_the_5_minute_cache_and_an_old_registration_of_it_lists(self):
        self.quiet(5, LONG)
        said = self.ran("register", "--purpose", "lead of proj", "--cache", "5m", own=self.ME, code=2)
        self.assertIn("usage: ", said)
        self.ran("register", "--purpose", "lead of proj", "--cache", "1h", own=self.ME)
        self.assertEqual(self.row()["cache"], "1h")
        self.save(registered={self.ME: {"purpose": "p", "when_idle": "warm", "cache": "5m",
                                        "at": datetime.now(timezone.utc).isoformat()}})
        self.assertEqual((self.row()["cache"], self.row()["reason"]), ("5m", "5-minute cache"))
        for args in (("--help",), ("register", "--help"), ("check", "--help")):
            self.assertNotRegex(self.ran(*args), r"(^|[^0-9])5(m|-minute| min)")

    def test_only_a_lead_and_a_helper_with_a_reason_on_the_1_hour_cache_are_kept_warm(self):
        self.sessions(*(self.big(56, SHORT if name == "five" else LONG, name) for name in ("lead", "helper", "reason", "five")))
        for name, *more in (("lead", "lead of proj"), ("helper", "steward"), ("reason", "steward", "--why", "answers every hour"),
                            ("five", "lead of other")):
            self.ran("register", "--purpose", *more, own=f"durable-{name}")
        self.ran("check", "--short")
        self.assertEqual(sorted(call[2] for call in self.sent()), ["active-lead", "active-reason"])
        self.assertRegex(self.log().splitlines()[-1], r" pinged 2 \((lead, reason|reason, lead)\); skipped 5-minute cache 1, off 1$")
        rows = {row["name"]: row for row in self.listed()["sessions"]}
        self.assertEqual((rows["helper"]["warm"], rows["helper"]["reason"], rows["helper"]["off_by_rule"]), (False, "off", True))
        self.assertEqual((rows["five"]["cache"], rows["five"]["reason"], rows["five"]["next_ping"]), ("5m", "5-minute cache", None))
        self.assertEqual(self.state()["registered"]["durable-reason"]["why"], "answers every hour")
        self.ran("check")
        self.assertEqual(len(self.sent()), 2)


class Setup(unittest.TestCase):
    def test_install_makes_and_removes_the_minute_task(self):
        with mock.patch.object(install, "pythonw", return_value=Path("pythonw.exe")):
            made = install.task_script()
        self.assertIn("-TaskName 'CacheWarmer5m'", made)
        self.assertIn('check --short', made)
        self.assertIn("(New-TimeSpan -Minutes 1)", made)
        self.assertIn("Unregister-ScheduledTask -TaskName 'CacheWarmer5m'", install.uninstall_script())

    def test_the_new_session_gets_the_long_cache_and_none_of_the_callers_kernel(self):
        venv = str(ROOT / "venv")
        env = start.session_env({"PATH": os.pathsep.join([os.path.join(venv, "Scripts"), "C:/bin"]),
                                    "PI_CACHE_RETENTION": "short", "RLM_SESSION_ID": "x", "VIRTUAL_ENV": venv,
                                    "UV_CACHE_DIR": "y", "PRIME_AGENT_BASH_SHELL": "bash"}, [venv])
        self.assertEqual((env["PI_CACHE_RETENTION"], env["PATH"]), ("long", "C:/bin"))
        self.assertFalse({"RLM_SESSION_ID", "VIRTUAL_ENV", "UV_CACHE_DIR"} & set(env))
        self.assertEqual(env["PRIME_AGENT_BASH_SHELL"], "bash")

    def test_the_launcher_picks_its_own_new_session(self):
        mine = {"sessionId": "new", "rlmDepth": 0, "cwd": "\\\\?\\" + str(ROOT), "firstMessage": "Read  AGENTS.md now"}
        rows = [{**mine, "sessionId": "old"}, {**mine, "rlmDepth": 1}, {**mine, "firstMessage": "other"}, mine]
        self.assertIs(start.new_row(rows, {"old"}, str(ROOT), "Read AGENTS.md now"), mine)


class Sending(unittest.TestCase):
    """ping() and check() in this process, with prime-agent stood in for."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patch = mock.patch.object(cachewarmer, "HOME", Path(temp.name))
        patch.start()
        self.addCleanup(patch.stop)
        now = datetime.now().astimezone()
        self.due = {"sessionId": "a", "id": "active-a", "name": "a", "activity": "idle", "minute": True,
                    **dict.fromkeys(("modified", "written", "last_use"), now - timedelta(minutes=56))}

    def test_a_session_that_got_busy_since_the_list_is_not_pinged(self):
        busy = {**self.due, "activity": "working"}
        with mock.patch.object(cachewarmer, "list_sessions", return_value=([busy], 0, 0)), \
                mock.patch.object(cachewarmer, "prime") as prime:
            self.assertEqual(cachewarmer.ping("a", {}, time.monotonic() + 60), ("skipped", "busy"))
        prime.assert_not_called()

    def test_one_found_on_the_5_minute_cache_since_the_list_is_not_pinged(self):
        short = {**self.due, "minute": False, "short": True}
        with mock.patch.object(cachewarmer, "list_sessions", return_value=([short], 0, 0)), \
                mock.patch.object(cachewarmer, "prime") as prime:
            self.assertEqual(cachewarmer.ping("a", {}, time.monotonic() + 60), ("skipped", "5-minute cache"))
        prime.assert_not_called()

    def test_the_minute_check_ends_inside_its_tasks_5_minutes(self):
        listed, stops = [], []
        with mock.patch.object(cachewarmer, "minute_pings", return_value=True), \
                mock.patch.object(cachewarmer, "list_sessions",
                               side_effect=lambda timeout=60: listed.append(timeout) or ([self.due], 0, 0)), \
                mock.patch.object(cachewarmer, "ping",
                                  side_effect=lambda i, p, stop, goal=False:
                                  stops.append(stop - time.monotonic()) or ("sent", None)):
            cachewarmer.check(short=True)
        # the first list, then sending until `stop`, then the last try's own list and send;
        # a wait's thread may be looked up just before `stop` too
        worst = listed[0] + stops[0] + cachewarmer.T3_TIMEOUT + 2 * cachewarmer.SEND_TIMEOUT
        self.assertLess(worst, 5 * 60)


class Launcher(unittest.TestCase):
    """start.main with prime-agent and the pseudo-terminal stood in for: nothing real is started or stopped."""
    RUNNING = '[{"isDefault": true, "pid": 1}]'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "s.jsonl"
        self.mine = {"sessionId": "new", "rlmDepth": 0, "cwd": str(ROOT), "firstMessage": "hello",
                     "sessionFile": str(self.log)}

    def launch(self, argv, listings, billed=None, status=RUNNING, status_exit=0, spawn=None, out=None,
               rename_exit=0):
        listings = list(listings)

        def rows():
            item = listings.pop(0) if len(listings) > 1 else listings[0]
            if isinstance(item, Exception):
                raise item
            return item

        def prime(*args, **_):
            return mock.Mock(returncode=status_exit if args[0] == "status" else rename_exit if args[0] == "rename" else 0,
                             stdout=status)

        self.winpty = mock.Mock()
        self.winpty.PtyProcess.spawn.return_value.read.side_effect = EOFError
        self.winpty.PtyProcess.spawn.side_effect = spawn
        out, self.stdout = out or io.StringIO(), io.StringIO()      # `out`: stderr, where all but the json line goes
        with mock.patch.dict(sys.modules, {"winpty": self.winpty}), \
                mock.patch.object(start, "rows", side_effect=rows), \
                mock.patch.object(cachewarmer, "register") as self.register, \
                mock.patch.object(cachewarmer, "prime", side_effect=prime) as self.prime, \
                mock.patch.object(cachewarmer, "last_write", return_value=billed), \
                mock.patch.object(start.time, "sleep"), contextlib.redirect_stderr(out), \
                contextlib.redirect_stdout(self.stdout):
            code = start.main(argv)
        return code, out.getvalue() if isinstance(out, io.StringIO) else ""

    def new(self, *more):
        return ["--cwd", str(ROOT), "--name", "lead", "--prompt", "hello", "--wait", "1", *more]

    def now(self):
        return False, datetime.now().astimezone() + timedelta(seconds=30)

    def commands(self):
        return [call.args[0] for call in self.prime.call_args_list]

    def test_a_session_is_started_with_the_long_cache_and_the_one_json_line_is_all_stdout(self):
        for more in (("--cache", "1h"), ()):
            code, err = self.launch(self.new(*more), [[], [self.mine]], self.now())
            self.assertEqual(code, 0, err)
            self.assertEqual(self.stdout.getvalue(),
                             '{"session_id": "new", "name": "lead", "first_reply_seen": true}\n')
            self.assertEqual(self.winpty.PtyProcess.spawn.call_args.kwargs["env"]["PI_CACHE_RETENTION"], "long")
            self.register.assert_called_once_with("new", f"lead of {ROOT.name}", "warm", "1h")
            self.assertIn("on the 1-hour cache", err)
            self.assertIn("session new", err)

    def test_a_resume_and_the_5_minute_cache_are_refused_and_the_help_names_neither(self):
        for argv in (["--resume", "abc"], ["--cwd", "x", "--name", "y", "--prompt", "z", "--cache", "5m"],
                     ["--cwd", "x", "--name", "y"]):
            err = io.StringIO()
            with self.assertRaises(SystemExit) as stop:
                self.launch(argv, [[]], out=err)
            self.assertEqual(stop.exception.code, 2)
            self.assertIn("usage: ", err.getvalue())
            self.winpty.PtyProcess.spawn.assert_not_called()
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            start.main(["--help"])
        for word in ("5m", "5-minute", "5 minutes", "resume"):
            self.assertNotIn(word, out.getvalue())

    def test_with_no_session_or_no_first_reply_there_is_no_json_line_and_the_reason_is_on_stderr(self):
        for listings, billed, words in (([[]], None, "no session seen"), ([[], [self.mine]], None, "no reply after 1 s")):
            code, err = self.launch(self.new(), listings, billed)
            self.assertEqual((code, self.stdout.getvalue()), (1, ""))
            self.assertIn(words, err)

    def test_a_log_that_shows_the_other_cache_is_exit_2_with_no_json_line(self):
        code, err = self.launch(self.new(), [[], [self.mine]], (True, self.now()[1]))
        self.assertEqual((code, self.stdout.getvalue()), (2, ""))
        self.assertIn("WARNING, its log shows a 5-minute cache write; stop it", err)
        self.assertIn("session new", err)

    def test_the_other_model_than_asked_is_exit_2_with_no_json_line(self):
        with mock.patch.object(start, "reply_model", return_value="claude-sonnet-5-5"):
            code, err = self.launch(self.new("--model", "anthropic/claude-haiku-5-5"), [[], [self.mine]], self.now())
        self.assertEqual((code, self.stdout.getvalue()), (2, ""))
        self.assertIn("it answers on claude-sonnet-5-5, not on anthropic/claude-haiku-5-5", err)

    def test_a_start_holds_the_lock_from_the_list_to_the_reply_and_frees_it(self):
        held = []

        def spawned(*args, **more):
            try:
                with cachewarmer._locked("start.lock", 0.1):
                    held.append(False)
            except OSError:
                held.append(True)
            return mock.DEFAULT
        with mock.patch.object(start, "rows", wraps=start.rows):
            code, err = self.launch(self.new(), [[], [self.mine]], self.now(), spawn=spawned)
        self.assertEqual((code, held), (0, [True]), err)
        with cachewarmer._locked("start.lock", 0.1):         # free again once it ended
            pass

    def test_a_second_start_waits_for_the_first_and_gives_up_with_the_reason_never_a_wrong_id(self):
        with cachewarmer._locked("start.lock"), mock.patch.object(start, "LOCK_WAIT", 0.1):
            code, err = self.launch(self.new(), [[], [self.mine]], self.now())
        self.assertEqual((code, self.stdout.getvalue()), (1, ""))
        self.assertIn("another start", err)
        self.winpty.PtyProcess.spawn.assert_not_called()

    def test_report_no_session_seen_says_so_with_what_the_terminal_showed(self):
        code, out = self.launch(self.new(), [[]])
        self.assertEqual(code, 1)
        self.assertIn("no session seen after 1 s; one may still have started: look in `prime-agent sessions`", out)
        self.assertIn("The terminal showed:", out)

    def test_report_a_session_with_no_reply_is_not_confirmed(self):
        code, out = self.launch(self.new(), [[], [self.mine]])
        self.assertEqual(code, 1)
        self.assertIn("new lead: no reply after 1 s, cache not confirmed", out)

    def test_report_a_rename_that_failed_is_said_with_the_command_that_does_it(self):
        code, out = self.launch(self.new(), [[], [self.mine]], self.now(), rename_exit=1)
        self.assertEqual(code, 0, out)
        self.assertIn("new (not renamed: run prime-agent rename new lead): on the 1-hour cache", out)

    def test_a_new_session_whose_log_shows_5_minutes_is_registered_on_no_cache(self):
        self.launch(self.new("--purpose", "tester"), [[], [self.mine]], (True, self.now()[1]))
        self.register.assert_called_once_with("new", "tester", "warm", None)

    def test_a_new_session_is_a_lead_of_its_folder_and_a_helper_that_is_off_is_said_on_stderr(self):
        for folder in ("C:\\work\\proj", "C:\\work\\proj\\"):
            self.assertEqual(start.parse(["--cwd", folder, "--name", "n", "--prompt", "p"])[0].purpose, "lead of proj")
        self.assertTrue(cachewarmer.is_lead({"purpose": start.parse(
            ["--cwd", os.path.abspath(os.sep), "--name", "n", "--prompt", "p"])[0].purpose}))
        real, listed = cachewarmer.register, {"sessionId": "new", "name": "lead", "activity": "idle", "cache": None}
        with tempfile.TemporaryDirectory() as home, mock.patch.object(cachewarmer, "HOME", Path(home)), \
                mock.patch.dict(os.environ), mock.patch.object(cachewarmer, "_running", return_value=listed), \
                mock.patch.object(cachewarmer, "not_a_lead", return_value=False), \
                mock.patch.object(cachewarmer, "last_write", return_value=None):
            os.environ.pop("RLM_SESSION_ID", None)
            for more, off in ((("--purpose", "steward"), True), ((), False)):
                with mock.patch.object(start, "cachewarmer", wraps=cachewarmer) as wrapped:
                    wrapped.CACHE_VAR, wrapped.HOME = cachewarmer.CACHE_VAR, Path(home)
                    wrapped.register.side_effect = real
                    code, err = self.launch(self.new(*more), [[], [self.mine]], self.now())
                self.assertEqual((code, json.loads(self.stdout.getvalue())["session_id"]), (0, "new"), err)
                self.assertEqual(self.stdout.getvalue().count("\n"), 1)
                self.assertEqual([line for line in err.splitlines() if "switched off" in line and "--id new" in line and "--why" in line] != [], off, err)

    def test_a_list_that_fails_while_waiting_does_not_lose_the_new_session(self):
        for error in (RuntimeError("x"), subprocess.TimeoutExpired("x", 1), ValueError("x")):
            code, out = self.launch(self.new(), [[], error, [self.mine]], self.now())
            self.assertEqual(code, 0, out)
            self.assertEqual(out.splitlines()[0], "session new")

    def test_the_id_is_out_before_the_reply(self):
        code, out = self.launch(self.new(), [[], [self.mine], RuntimeError("x")])
        self.assertEqual((code, out.splitlines()[0]), (1, "session new"))

    def test_a_name_that_is_already_running_gets_no_second_session(self):
        running = {"sessionId": "old", "lifecycle": "live", "sessionName": "lead"}
        code, out = self.launch(self.new(), [[running]])
        self.assertEqual(code, 1)
        self.assertIn("old", out)
        self.winpty.PtyProcess.spawn.assert_not_called()

    def test_each_call_before_the_wait_has_a_short_timeout(self):
        self.launch(self.new(), [[], [self.mine]], self.now())
        self.assertEqual({call.kwargs.get("timeout") for call in self.prime.call_args_list
                          if call.args[0] != "rename"},
                         {cachewarmer.SEND_TIMEOUT})
        with mock.patch.object(cachewarmer, "prime",
                               return_value=mock.Mock(returncode=0, stdout='{"sessions": []}')) as prime:
            start.rows()
        self.assertEqual(prime.call_args.kwargs["timeout"], cachewarmer.SEND_TIMEOUT)

    def test_a_name_the_output_cannot_hold_does_not_fail_a_start_that_worked(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        self.assertEqual(self.launch(self.new("--name", "x \u2192 y"), [[], [self.mine]], self.now(), out=out)[0], 0)

    def test_with_no_daemon_no_client_is_started(self):
        for status, code in (("[]", 0), ("not json", 0), (self.RUNNING, 1)):
            self.assertEqual(self.launch(self.new(), [[]], status=status, status_exit=code)[0], 1)
            self.winpty.PtyProcess.spawn.assert_not_called()

    def test_a_new_session_on_another_model_than_asked_is_said(self):
        self.log.write_text('{"message": {"role": "assistant", "model": "claude-haiku-5-5"}}\n', encoding="utf-8")
        code, out = self.launch(self.new(), [[], [self.mine]], self.now())
        self.assertEqual(code, 2, out)
        self.assertIn("claude-haiku-5-5", out)
        code, out = self.launch(self.new("--model", "anthropic/claude-haiku-5-5"), [[], [self.mine]], self.now())
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
