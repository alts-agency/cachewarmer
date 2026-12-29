"""Faults that were found and fixed, each with the test that failed before its fix."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import support  # noqa: E402


class Home(unittest.TestCase):
    def setUp(self):
        (scratch.ROOT / "tmp").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=scratch.ROOT / "tmp")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        patch = mock.patch.object(cachewarmer, "HOME", self.home)
        patch.start()
        self.addCleanup(patch.stop)


class LogRotation(Home):
    def test_a_rotation_that_fails_does_not_stop_the_line_being_written(self):
        (self.home / "cachewarmer.log").write_text("x" * cachewarmer.LOG_LIMIT, encoding="utf-8")
        for error in (PermissionError, FileNotFoundError):
            with mock.patch.object(cachewarmer.os, "replace", side_effect=error):
                cachewarmer.log("still here")
            self.assertIn("still here", (self.home / "cachewarmer.log").read_text(encoding="utf-8"))

    def test_a_full_log_is_rotated_as_before(self):
        (self.home / "cachewarmer.log").write_text("x" * cachewarmer.LOG_LIMIT, encoding="utf-8")
        cachewarmer.log("new line")
        self.assertTrue((self.home / "cachewarmer.log.1").exists())
        self.assertEqual((self.home / "cachewarmer.log").read_text(encoding="utf-8").count("new line"), 1)


class PrimeBounded(unittest.TestCase):
    def test_prime_runs_through_bounded_and_answers_as_run_did(self):
        with mock.patch.object(cachewarmer, "prime_command", return_value=["prime-agent"]), \
                mock.patch.object(cachewarmer, "bounded", return_value=(0, b'{"sessions": []}')) as bounded:
            done = cachewarmer.prime("sessions", "--json", timeout=7)
        self.assertEqual(bounded.call_args.args[:2], (["prime-agent", "sessions", "--json"], 7))
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, '{"sessions": []}', ""))

    def test_a_prime_that_outlives_its_timeout_raises_as_run_did(self):
        with mock.patch.object(cachewarmer, "prime_command", return_value=["prime-agent"]), \
                mock.patch.object(cachewarmer, "bounded", return_value=(None, b"")):
            with self.assertRaises(cachewarmer.subprocess.TimeoutExpired):
                cachewarmer.prime("sessions", timeout=3)

    def test_a_nonzero_exit_is_a_return_code_not_an_error(self):
        with mock.patch.object(cachewarmer, "prime_command", return_value=["prime-agent"]), \
                mock.patch.object(cachewarmer, "bounded", return_value=(3, b"no")):
            self.assertEqual(cachewarmer.prime("stop", "x").returncode, 3)


class BoundedKill(unittest.TestCase):
    def test_a_taskkill_that_hangs_itself_still_answers_that_the_command_hung(self):
        slow = cachewarmer.subprocess.TimeoutExpired(["taskkill"], 10)
        command = [sys.executable, "-c", "import time; print('begun', flush=True); time.sleep(60)"]
        started = []
        popen = cachewarmer.subprocess.Popen

        def start(*args, **kwargs):
            started.append(popen(*args, **kwargs))
            return started[-1]

        with mock.patch.object(cachewarmer.sys, "platform", "win32"), \
                mock.patch.object(cachewarmer.subprocess, "Popen", side_effect=start), \
                mock.patch.object(cachewarmer.subprocess, "run", side_effect=slow) as run:
            try:
                code, output = cachewarmer.bounded(command, 3)
            finally:
                ended = started[0].poll() is not None
                started[0].kill()
                started[0].wait(10)
        self.assertEqual(run.call_args.args[0][0], "taskkill")
        self.assertEqual((code, output.strip()), (None, b"begun"))
        self.assertTrue(ended)                                   # process.kill() still came after it

    def test_a_command_that_outlives_its_kill_still_answers_that_it_hung(self):
        slow = cachewarmer.subprocess.TimeoutExpired(["uv"], 5)
        with mock.patch.object(cachewarmer.subprocess, "Popen") as popen, \
                mock.patch.object(cachewarmer.subprocess, "run"):
            popen.return_value.wait.side_effect = slow
            self.assertEqual(cachewarmer.bounded(["uv"], 1), (None, b""))
        popen.return_value.kill.assert_called_once_with()


class HungList(support.Home, unittest.TestCase):
    """A whole check with prime-agent's session list hanging at the calls `hung` (1: the check's first)."""

    def setUp(self):
        self.make_folder()
        self.sessions(support.row("one", 50), support.row("two", 51))

    def check(self, *hung, args=("check",), clock=None):
        self.looks, answer = 0, support.prime

        def prime(*argv, timeout=60):
            if argv[0] == "sessions":
                self.looks += 1
                if self.looks in hung:
                    raise subprocess.TimeoutExpired(["prime-agent", *argv], timeout)
            return answer(*argv, timeout=timeout)

        with mock.patch.object(support, "prime", prime), \
                mock.patch.object(cachewarmer.time, "monotonic", clock or cachewarmer.time.monotonic):
            return self.run_cli(*args).returncode

    def names(self):
        return sorted(argv[2] for argv in self.sent())

    def test_a_first_list_that_hangs_is_asked_for_again_and_the_due_are_pinged(self):
        self.assertEqual(self.check(1), 0)
        self.assertEqual(self.names(), ["active-one", "active-two"])
        self.assertNotIn("check failed", self.log())

    def test_the_minute_check_too(self):
        self.sessions(support.row("one", 56), support.row("two", 57))
        self.home.mkdir()
        (self.home / "last_minute_check").touch()
        with mock.patch.object(cachewarmer.sys, "platform", "win32"):
            self.assertEqual(self.check(1, 3, args=("check", "--short")), 0)
        self.assertEqual(self.names(), ["active-one", "active-two"])

    def test_a_look_before_a_ping_that_hangs_does_not_stop_the_others(self):
        self.assertEqual(self.check(2, 4), 0)
        self.assertEqual(self.names(), ["active-one", "active-two"])       # each once

    def test_a_look_before_a_wake_that_hangs_does_not_lose_the_wake(self):
        self.sessions(support.row("one", 5))
        past = (cachewarmer.local_now() - cachewarmer.timedelta(minutes=1)).isoformat()
        with mock.patch.object(cachewarmer, "HOME", self.home):
            cachewarmer._update(lambda state: state["waits"].update(
                {"durable-one": {"at": past, "until": past, "file": None, "thread": None}}))
        self.assertEqual(self.check(2), 0)
        self.assertEqual(self.names(), ["active-one"])
        self.assertIn("wait: one woken", self.log())

    def test_a_look_before_a_signal_that_hangs_does_not_lose_the_signal(self):
        session = {"sessionId": "durable-one", "name": "one", "file": None, "listed": cachewarmer.local_now()}
        with mock.patch.object(cachewarmer, "lone_words", return_value=[("told_at", "words", None)]), \
                mock.patch.object(cachewarmer, "deliver", return_value=None) as deliver, \
                mock.patch.object(cachewarmer, "HOME", self.home), \
                mock.patch.object(cachewarmer, "list_sessions",
                                  side_effect=[subprocess.TimeoutExpired("x", 1), ([session], 0, 0)]):
            self.assertEqual(cachewarmer.tell_due([session], set(), cachewarmer.time.monotonic() + 60), [])
        deliver.assert_called_once()

    def test_a_list_that_hangs_twice_fails_the_check_and_sends_nothing(self):
        self.assertEqual(self.check(1, 2), 1)
        self.assertEqual((self.looks, self.sent()), (2, []))
        self.assertIn("check failed: TimeoutExpired", self.log())

    def test_past_the_deadline_a_hung_list_is_not_asked_for_again(self):
        clock = iter([0] + [cachewarmer.DEADLINE + 1] * 20)
        self.assertEqual(self.check(1, clock=lambda: next(clock)), 1)
        self.assertEqual(self.looks, 1)


class PingsUnderTheLock(Home):
    def test_a_ping_noted_by_a_check_that_read_the_file_earlier_does_not_erase_the_other_checks_ping(self):
        now = cachewarmer.local_now()
        mine = cachewarmer.load_pings()                     # this check read the file when it started: nothing in it
        other = cachewarmer.load_pings()
        cachewarmer.remember(other, "durable-x", now, now - cachewarmer.timedelta(minutes=40))     # the other one pinged x
        cachewarmer.remember(mine, "durable-y", now, now - cachewarmer.timedelta(minutes=45))
        self.assertEqual(sorted(cachewarmer.load_pings()), ["durable-x", "durable-y"])
        self.assertEqual(sorted(mine), ["durable-x", "durable-y"])          # and this check knows of x now

    def test_the_every_of_a_ping_comes_from_the_ping_before_it_in_the_file(self):
        now = cachewarmer.local_now()
        since = now - cachewarmer.timedelta(minutes=90)
        first, second = {}, {}
        cachewarmer.remember(first, "durable-x", now - cachewarmer.timedelta(minutes=10), since)
        cachewarmer.remember(second, "durable-x", now, since)         # `second` never saw the first ping
        self.assertEqual(cachewarmer.load_pings()["durable-x"]["every"], 10.0)


class LockAndRead(Home):
    def test_the_posix_lock_gives_up_after_ten_seconds_as_the_windows_one_does(self):
        class Fcntl:
            LOCK_EX, LOCK_NB, tries = 2, 4, 0

            def flock(self, handle, how):
                if not how & self.LOCK_NB:
                    raise AssertionError("a lock that waits for ever")
                self.tries += 1
                raise BlockingIOError

        fcntl = Fcntl()
        with mock.patch.object(cachewarmer.sys, "platform", "linux"), mock.patch.dict(sys.modules, {"fcntl": fcntl}), \
                mock.patch.object(cachewarmer.time, "sleep") as slept:
            with self.assertRaises(BlockingIOError), cachewarmer._locked():
                pass
        self.assertEqual((fcntl.tries, slept.call_count), (200, 199))

    def test_a_state_that_is_refused_while_the_writer_swaps_it_is_read_again(self):
        (self.home / "state.json").write_text('{"off": ["durable-a"]}', encoding="utf-8")
        real = cachewarmer.Path.read_text
        refused = [PermissionError, PermissionError]

        def read(path, *args, **kwargs):
            if path.name == "state.json" and refused:
                raise refused.pop()
            return real(path, *args, **kwargs)
        with mock.patch.object(cachewarmer.Path, "read_text", read), mock.patch.object(cachewarmer.time, "sleep"):
            self.assertEqual(cachewarmer.load_state()["off"], ["durable-a"])

    def test_a_state_that_stays_refused_still_raises(self):
        (self.home / "state.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(cachewarmer.Path, "read_text", side_effect=PermissionError), \
                mock.patch.object(cachewarmer.time, "sleep"):
            with self.assertRaises(PermissionError):
                cachewarmer.load_state()


class DroppedEntries(Home):
    def written(self, state):
        (self.home / "state.json").write_text(cachewarmer.json.dumps(state), encoding="utf-8")

    def lines(self):
        path = self.home / "cachewarmer.log"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def test_what_is_dropped_for_good_by_a_write_is_said_once_in_the_log(self):
        now = cachewarmer.local_now().isoformat()
        self.written({"goals": {"durable-goal": {"file": "g.md", "every": 15, "since": "not a time"},
                                "durable-fine": {"file": "g.md", "every": 15, "since": now}},
                      "waits": {"durable-wait": {"at": "nope", "until": None, "file": None, "thread": None}},
                      "starts": {"durable-start": {"tokens": 0, "at": now}},
                      "owner_pace": {"durable-pace": 7},
                      "handoff": {"durable-note": {"told_at": "nope"}}})
        cachewarmer.load_state()
        self.assertEqual(self.lines(), [])                       # a look writes nothing, and says nothing
        cachewarmer._update(lambda state: None)
        said = "\n".join(self.lines())
        for kind, key in (("goals", "durable-"), ("waits", "durable-"), ("starts", "durable-"), ("owner_pace", "durable-"),
                          ("handoff", "durable-")):
            self.assertIn(f"state: {kind} {key}", said)
        self.assertEqual(len(self.lines()), 5)
        cachewarmer._update(lambda state: None)
        self.assertEqual(len(self.lines()), 5)                   # gone: nothing more to say

    def test_a_state_with_nothing_to_drop_says_nothing(self):
        cachewarmer._update(lambda state: state["off"].append("durable-a"))
        cachewarmer._update(lambda state: None)
        self.assertEqual(self.lines(), [])


class UnpricedWrite(Home):
    def log_of(self, cost):
        usage = {"input": 10, "output": 5, "cacheRead": 0, "cacheWrite": 1000, "cost": cost}
        line = {"type": "message", "timestamp": "2026-12-10T12:00:00.000Z",
                "message": {"role": "assistant", "provider": "anthropic", "timestamp": 1765368000000, "usage": usage}}
        path = self.home / "log.jsonl"
        path.write_text(cachewarmer.json.dumps(line) + "\n", encoding="utf-8")
        return path

    def test_a_write_with_no_input_price_is_not_said_to_be_on_1_hour(self):
        path = self.log_of({"input": 0, "output": 0.001, "cacheRead": 0, "cacheWrite": 0.01, "total": 0.011})
        self.assertIsNone(cachewarmer.last_write(path))

    def test_a_priced_write_is_read_as_before(self):
        path = self.log_of({"input": 0.00003, "output": 0.001, "cacheRead": 0, "cacheWrite": 0.006, "total": 0.0073})
        self.assertEqual(cachewarmer.last_write(path)[0], False)


if __name__ == "__main__":
    unittest.main()
