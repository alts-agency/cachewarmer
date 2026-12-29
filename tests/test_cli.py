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
import support  # noqa: E402


row = support.row


class Cli(support.Home, unittest.TestCase):
    """The program as a process: `run_cli` here starts Python, as the scheduled task does. The test classes of the other
    files run it in the test process (support.run_cli)."""

    def setUp(self):
        self.make_folder()
        # 39: still under 57 minutes just after the next check, whenever the test runs
        self.sessions(row("quiet", 39), row("fresh", 5), row("working", 90, "working"),
                      row("helper", 90, depth=1), row("saved", 90, lifecycle="saved"))

    def run_cli(self, *args, python=sys.executable, fail=""):
        env = dict(os.environ, CACHEWARMER_HOME=str(self.home), CACHEWARMER_PRIME=str(ROOT / "tests/fake_prime.py"),
                   FAKE_DIR=str(self.folder), FAKE_FAIL=fail)
        return subprocess.run([python, str(ROOT / "cachewarmer.py"), *args], env=env, capture_output=True,
                              text=True, timeout=60)

    def test_check_pings_only_the_due_root_session_and_queues_it(self):
        done = self.run_cli("check")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([call[:3] for call in self.sent()], [["send", "--follow-up", "active-quiet"]])
        self.assertRegex(self.sent()[0][3], r"^CacheWarmer: .* Reply CacheWarmed \d{1,2}:\d\d[ap]m, with no tool call\.$")
        self.assertIn("pinged 1 (quiet); skipped busy 1, recent 1", self.log())
        self.assertEqual(len(self.log().splitlines()), 1)
        self.assertNotIn("SECRET", self.log())
        self.assertNotIn("prompt cache", self.log())

    def test_dry_run_prints_the_plan_and_writes_nothing(self):
        done = self.run_cli("check", "--dry-run")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("would ping", done.stdout)
        self.assertEqual(self.sent(), [])
        self.assertFalse(self.home.exists())

    def test_list_gives_the_window_its_rows_and_writes_nothing(self):
        data = self.listed()
        self.assertIsNone(data["paused_until"])
        self.assertEqual([s["name"] for s in data["sessions"]], ["quiet", "fresh", "working"])
        quiet, fresh, working = data["sessions"]
        self.assertEqual((quiet["project"], quiet["idle_min"], quiet["warm"]), ("proj", 39, True))
        self.assertTrue(quiet["next_ping"] and fresh["next_ping"])
        self.assertEqual((working["next_ping"], working["reason"]), (None, "busy"))
        self.assertFalse(self.home.exists())

    def test_the_listing_says_whether_the_cache_is_the_1_hour_one(self):
        with mock.patch.dict(os.environ, {"PI_CACHE_RETENTION": "long"}):
            self.assertTrue(self.listed()["cache_long"])

    def test_set_off_and_on(self):
        scratch.tools_on(self.home)
        self.assertEqual(self.run_cli("set", "durable-quiet", "off", "--by", "Eve").returncode, 0)
        self.assertEqual(self.listed()["sessions"][0]["reason"], "off")
        self.run_cli("check")
        self.assertEqual(self.sent(), [])
        self.run_cli("set", "durable-quiet", "on", "--by", "Eve")
        self.run_cli("check")
        self.assertEqual(len(self.sent()), 1)

    def test_a_session_id_that_could_reach_a_shell_is_refused(self):
        self.assertNotEqual(self.run_cli("set", "a; rm x", "off").returncode, 0)
        self.assertFalse(self.home.exists())

    def test_pause_until_is_the_next_such_time_and_resume_ends_it(self):
        scratch.tools_on(self.home)
        now = datetime.now().astimezone()
        earlier = now - timedelta(minutes=2)
        self.assertEqual(self.run_cli("pause", "--until", f"{earlier:%H:%M}", "--by", "Eve").returncode, 0)
        until = datetime.fromisoformat(self.listed()["paused_until"])
        self.assertTrue(timedelta(hours=23) < until - now < timedelta(hours=24))
        self.run_cli("check")
        self.assertEqual(self.sent(), [])
        self.assertIn("paused 3", self.log())
        self.assertEqual(self.run_cli("resume", "--by", "Eve").returncode, 0)
        self.assertIsNone(self.listed()["paused_until"])

    def test_the_limit_is_reached_although_each_ping_writes_to_the_session_log(self):
        self.sessions(row("quiet", 45))
        self.run_cli("check")
        pings = json.loads((self.home / "pings.json").read_text())
        # as if that ping went out 45 minutes ago, after 21 hours of nothing
        ago = datetime.now().astimezone() - timedelta(minutes=45)
        pings["durable-quiet"] = {"at": ago.isoformat(), "since": (ago - timedelta(hours=21)).isoformat()}
        (self.home / "pings.json").write_text(json.dumps(pings))
        self.sessions(row("quiet", 44.5))
        self.run_cli("check")
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.listed()["sessions"][0]["reason"], "over limit")

    def test_a_failed_send_is_logged_and_not_remembered_as_a_ping(self):
        self.assertEqual(self.run_cli("check", fail="send").returncode, 1)
        self.assertIn("failed 1 (quiet: exit 1)", self.log())
        self.assertFalse((self.home / "pings.json").exists())

    def test_a_failing_prime_agent_is_logged_without_its_output(self):
        self.assertEqual(self.run_cli("check", fail="sessions").returncode, 1)
        self.assertIn("check failed", self.log())
        self.assertNotIn("SECRET", self.log())

    def test_a_damaged_state_file_sends_nothing(self):
        self.home.mkdir()
        (self.home / "state.json").write_text("{half")
        self.assertEqual(self.run_cli("check").returncode, 1)
        self.assertEqual(self.sent(), [])
        self.assertIn("check failed", self.log())

    def test_the_log_rotates_at_200_kb(self):
        self.home.mkdir()
        (self.home / "cachewarmer.log").write_text("x" * (200 * 1024))
        self.run_cli("check")
        self.assertEqual((self.home / "cachewarmer.log.1").stat().st_size, 200 * 1024)
        self.assertEqual(len(self.log().splitlines()), 1)

    @unittest.skipUnless(Path(sys.executable).with_name("pythonw.exe").exists(), "Windows pythonw only")
    def test_the_check_works_without_a_console(self):
        done = self.run_cli("check", python=str(Path(sys.executable).with_name("pythonw.exe")))
        self.assertEqual(done.returncode, 0)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("pinged 1 (quiet)", self.log())

    # ---- what can change between the list and a send ----

    def plan(self, *steps):
        (self.folder / "plan.json").write_text(json.dumps(list(steps)))

    def ids(self):
        return [sent[2] for sent in self.sent()]

    def three(self):
        self.sessions(row("one", 45), row("two", 45), row("three", 45))

    def test_a_pause_set_while_pings_go_out_stops_the_rest(self):
        self.three()
        later = (datetime.now().astimezone() + timedelta(hours=1)).isoformat()
        self.plan({"files": {"home/state.json": json.dumps({"paused_until": later})}})
        self.assertEqual(self.run_cli("check").returncode, 0)
        self.assertEqual(self.ids(), ["active-one"])
        self.assertIn("pinged 1 (one); skipped paused 2", self.log())

    def test_a_switch_turned_off_or_a_session_turned_busy_meanwhile_gets_nothing(self):
        self.three()
        busy = json.dumps({"sessions": [row("one", 45), row("two", 45), row("three", 45, "working")]})
        self.plan({"files": {"home/state.json": json.dumps({"off": ["durable-two"]}), "sessions.json": busy}})
        self.run_cli("check")
        self.assertEqual(self.ids(), ["active-one"])
        self.assertIn("skipped busy 1, off 1", self.log())

    def test_a_failed_send_is_tried_once_more_in_the_same_run(self):
        self.sessions(row("quiet", 45))
        self.plan({"exit": 3})
        self.assertEqual(self.run_cli("check").returncode, 0)
        self.assertEqual(len(self.sent()), 2)
        self.assertIn("pinged 1 (quiet)", self.log())
        self.assertNotIn("failed", self.log())

    def test_two_failures_are_reported_with_the_exit_code(self):
        self.sessions(row("quiet", 45))
        self.plan({"exit": 3}, {"exit": 3}, {"exit": 3})
        self.assertEqual(self.run_cli("check").returncode, 1)
        self.assertEqual(len(self.sent()), 2)
        self.assertIn("failed 1 (quiet: exit 3)", self.log())

    def test_a_send_that_times_out_may_have_landed_so_it_is_recorded_and_not_repeated(self):
        self.sessions(row("quiet", 45))
        sends = self.in_process(send=subprocess.TimeoutExpired("prime-agent", 20))
        self.assertEqual(self.checked, 1)
        self.assertEqual(len(sends), 1)
        self.assertIn("durable-quiet", json.loads((self.home / "pings.json").read_text()))
        self.assertIn("failed 1 (quiet: timeout)", self.log())

    def test_the_run_stops_at_its_deadline_and_says_so(self):
        self.three()
        clock = iter([0, 1] + [cachewarmer.DEADLINE + 1] * 20)
        with mock.patch.object(cachewarmer.time, "monotonic", lambda: next(clock)):
            sends = self.in_process()
        self.assertEqual((len(sends), self.checked), (1, 1))
        self.assertIn("pinged 1 (one); skipped none; deadline: 2 not tried", self.log())

    def in_process(self, send=None):
        """A check in this process, for faults a child process cannot be given; returns the sends."""
        sends, real = [], cachewarmer.prime

        def prime(*args, **kw):
            if args[0] != "send":
                return real(*args, **kw)
            sends.append(args)
            self.assertEqual(kw["timeout"], 20)
            if send:
                raise send
            return subprocess.CompletedProcess(args, 0, "", "")
        env = {"CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py"), "FAKE_DIR": str(self.folder)}
        with mock.patch.dict(os.environ, env), mock.patch.object(cachewarmer, "HOME", self.home), \
                mock.patch.object(cachewarmer, "prime", prime):
            self.checked = cachewarmer.check()
        return sends

    # ---- files and rows that are not as expected ----

    def test_a_pings_file_of_the_wrong_shape_does_not_stop_the_check_and_is_said_once(self):
        for bad in ("[1, 2]", '{"durable-quiet": {"at": "2026-01-01T00:00:00"}, "x": 5}', "{half"):
            with self.subTest(bad):
                self.sessions(row("quiet", 45))
                self.home.mkdir(exist_ok=True)
                (self.home / "pings.json").write_text(bad)
                (self.home / "cachewarmer.log").unlink(missing_ok=True)
                self.listed()
                self.assertFalse((self.home / "cachewarmer.log").exists())       # list reads only
                self.assertEqual((self.home / "pings.json").read_text(), bad)
                done = self.run_cli("check")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.log().count("pings.json"), 1)
                self.assertIn("pinged 1 (quiet)", self.log())

    def test_one_malformed_row_does_not_stop_the_others(self):
        broken = row("broken", 45)
        del broken["modified"]
        self.sessions(broken, "not a row", {**row("quiet", 45), "cwd": None})
        self.assertEqual(self.run_cli("check").returncode, 0)
        self.assertEqual(self.ids(), ["active-quiet"])
        self.assertIn("unreadable 2", self.log())
        self.assertEqual([s["name"] for s in self.listed()["sessions"]], ["quiet"])

    def test_sessions_the_daemon_gives_as_recovering_are_counted_and_nothing_is_sent_to_them(self):
        """When every lead is `recovering`, a check that saw none and said nothing would hide it."""
        self.sessions(row("quiet", 45), row("lost", 45, lifecycle="recovering"), row("slow", 50, lifecycle="recovering"),
                      row("deeper", 45, lifecycle="recovering", depth=1))
        self.assertEqual(self.run_cli("check").returncode, 0)
        self.assertEqual(self.ids(), ["active-quiet"])
        self.assertIn("skipped recovering 2", self.log())          # the two leads; a sub-agent is none of its business
        dry = self.run_cli("check", "--dry-run")
        self.assertIn("skipped recovering 2", dry.stdout)

    def test_the_check_says_nothing_of_recovering_where_none_is(self):
        self.sessions(row("quiet", 45), row("gone", 45, lifecycle="stopped"))
        self.assertEqual(self.run_cli("check").returncode, 0)
        self.assertNotIn("recovering", self.log())

    def test_files_saved_with_a_byte_order_mark_are_read(self):
        self.home.mkdir()
        (self.home / "state.json").write_text(json.dumps({"off": ["durable-quiet"]}), encoding="utf-8-sig")
        self.assertEqual(self.run_cli("check").returncode, 0)
        self.assertNotIn("active-quiet", self.ids())

    def test_a_dry_run_survives_a_name_the_console_cannot_print(self):
        self.sessions(row("arrow " + chr(0x2192), 45))
        with mock.patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}):
            done = self.run_cli("check", "--dry-run")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_name_with_a_newline_cannot_write_its_own_log_line(self):
        self.sessions({**row("quiet", 45), "sessionName": "a\n2026-01-01 check: pinged 9"})
        self.run_cli("check")
        self.assertEqual(len(self.log().splitlines()), 1)

    def test_a_session_compacting_parked_or_running_something_is_busy(self):
        for flag in ("isCompacting", "isQuotaParked", "isBashRunning", "hasRunningSubagents"):
            with self.subTest(flag):
                self.sessions({**row("quiet", 45), flag: True})
                self.run_cli("check")
                self.assertEqual(self.sent(), [])
                self.assertEqual(self.listed()["sessions"][0]["reason"], "busy")

    def test_an_earlier_ping_is_remembered_when_another_is_sent(self):
        self.sessions(row("one", 45))
        self.run_cli("check")
        self.sessions(row("two", 45))
        self.run_cli("check")
        self.assertEqual(sorted(json.loads((self.home / "pings.json").read_text())), ["durable-one", "durable-two"])

    def test_the_ping_text_is_a_setting(self):
        self.home.mkdir()
        (self.home / "state.json").write_text(json.dumps({"settings": {"ping_text": "hello {time}"}}))
        self.run_cli("check")
        self.assertRegex(self.sent()[0][3], r"^hello \d{1,2}:\d\d[ap]m$")

    def test_a_swap_windows_refuses_for_a_moment_is_retried(self):
        real, refusals = os.replace, [PermissionError(), PermissionError()]

        def replace(*args):
            if refusals:
                raise refusals.pop()
            return real(*args)
        with mock.patch.object(cachewarmer, "HOME", self.home), mock.patch("os.replace", replace), \
                mock.patch.object(cachewarmer, "_target", return_value=("abc", "abc", None, False)):
            cachewarmer.set_warm("abc", False)
        self.assertEqual(json.loads((self.home / "state.json").read_text())["off"], ["abc"])

    # ---- is the check running ----

    def test_the_listing_says_how_long_ago_a_check_got_through(self):
        self.assertIsNone(self.listed()["unchecked_min"])            # never installed, never checked
        self.home.mkdir()
        old = time.time() - 40 * 60
        (self.home / "cachewarmer.py").write_text("")                  # installed 40 minutes ago, no check since
        os.utime(self.home / "cachewarmer.py", (old, old))
        self.assertEqual(self.listed()["unchecked_min"], 40)
        self.run_cli("check", "--dry-run")
        self.run_cli("check", fail="sessions")
        self.assertEqual(self.listed()["unchecked_min"], 40)
        self.run_cli("pause", "--until", "09:00", "--by", "Eve")
        self.run_cli("check")                                        # a paused check is a check
        self.assertEqual(self.listed()["unchecked_min"], 0)

    def test_a_check_whose_every_send_fails_does_not_count(self):
        self.run_cli("check", fail="send")
        self.assertFalse((self.home / "last_check").exists())

    # ---- the tray's one call per change ----

    def test_a_change_can_answer_with_the_listing(self):
        scratch.tools_on(self.home)
        until = (datetime.now().astimezone() + timedelta(hours=5)).replace(microsecond=0).isoformat()
        for args, check in ((("set", "durable-quiet", "off", "--by", "Eve"), lambda d: self.assertFalse(d["sessions"][0]["warm"])),
                            (("pause", "--until", until, "--by", "Eve"), lambda d: self.assertEqual(d["paused_until"], until)),
                            (("resume", "--by", "Eve"), lambda d: self.assertIsNone(d["paused_until"]))):
            done = self.run_cli(*args, "--json")
            self.assertEqual(done.returncode, 0, done.stderr)
            check(json.loads(done.stdout))
        self.assertIn("paused until", self.run_cli("pause", "--until", "09:00", "--by", "Eve").stdout)   # the older forms stay

    def test_a_pause_end_that_is_no_time_is_refused(self):
        for text in ("tomorrow", "24:00", "9"):
            self.assertEqual(self.run_cli("pause", "--until", text).returncode, 1, text)
        self.assertFalse((self.home / "state.json").exists())


if __name__ == "__main__":
    unittest.main()
