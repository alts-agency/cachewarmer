"""doctor: what CacheWarmer needs, each faked both ways so that this machine's own setup cannot carry a test."""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import install   # noqa: E402
import cachewarmer  # noqa: E402


def registry(value=None):
    """A winreg whose HKCU\\Environment holds this value, or none."""
    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def open_key(root, path):
        assert (root, path) == ("HKCU", "Environment")
        return Key()

    def query(key, name):
        assert name == "PI_CACHE_RETENTION"
        if value is None:
            raise FileNotFoundError(name)
        return value, 1
    return types.SimpleNamespace(HKEY_CURRENT_USER="HKCU", OpenKey=open_key, QueryValueEx=query)


class Cache(unittest.TestCase):
    def on(self, env, winreg):
        with mock.patch.dict(os.environ), mock.patch.dict(sys.modules, {"winreg": winreg}):
            os.environ.pop("PI_CACHE_RETENTION", None)
            if env is not None:
                os.environ["PI_CACHE_RETENTION"] = env
            return cachewarmer.cache_is_long()

    def test_set_in_this_process_or_for_the_user(self):
        self.assertTrue(self.on("long", registry()))
        self.assertTrue(self.on(None, registry("long")))
        self.assertTrue(self.on("long", None))

    def test_not_set_or_set_to_something_else(self):
        self.assertFalse(self.on(None, registry()))
        self.assertFalse(self.on("short", registry("short")))
        self.assertFalse(self.on(None, None))                # no winreg: not Windows


@mock.patch("sys.platform", "win32")
class Task(unittest.TestCase):
    def test_the_task_is_there_when_schtasks_finds_it(self):
        for code, there in ((0, True), (1, False)):
            with mock.patch("subprocess.run", return_value=CompletedProcess([], code, "", "")) as run:
                self.assertEqual(cachewarmer.task_exists(), there)
        self.assertEqual(run.call_args.args[0][1:], ["/query", "/tn", install.TASK])

    def test_no_schtasks_or_a_hung_one_is_no_task(self):
        for error in (FileNotFoundError(), TimeoutExpired("schtasks", 30)):
            with mock.patch("subprocess.run", side_effect=error):
                self.assertFalse(cachewarmer.task_exists())


class Doctor(unittest.TestCase):
    def setUp(self):
        windows = mock.patch("sys.platform", "win32")
        windows.start()
        self.addCleanup(windows.stop)
        (ROOT / "tmp").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "home"
        self.cache, self.task, self.sessions = True, True, lambda **_: ([{}, {}], 0, 0)
        for name, value in (("HOME", self.home), ("cache_is_long", lambda: self.cache),
                            ("task_exists", lambda *_: self.task), ("list_sessions", lambda **k: self.sessions(**k))):
            patch = mock.patch.object(cachewarmer, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def checked(self, minutes_ago=3):
        self.home.mkdir(exist_ok=True)
        stamp = self.home / "last_check"
        stamp.touch()
        os.utime(stamp, (time.time() - minutes_ago * 60,) * 2)
        (self.home / "last_minute_check").touch()            # the minute task, made too, got through just now

    def run_doctor(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cachewarmer.main(["doctor"])
        lines = out.getvalue().splitlines()
        return code, [line for line in lines if line.startswith("FAIL")], out.getvalue()

    def test_all_there(self):
        self.checked()
        code, failed, text = self.run_doctor()
        self.assertEqual((code, failed), (0, []))
        self.assertEqual(len(text.splitlines()), 4)
        self.assertIn("2 running sessions", text)

    def test_the_5_minute_cache_fails_and_says_what_to_do(self):
        self.checked()
        self.cache = False
        code, (line,), _ = self.run_doctor()
        self.assertEqual(code, 1)
        for part in ("PI_CACHE_RETENTION", "setx PI_CACHE_RETENTION long", "daemon", "restart", "5-minute"):
            self.assertIn(part, line)

    def test_prime_agent_missing_or_unreadable(self):
        self.checked()
        for error, words in ((FileNotFoundError(), "setx CACHEWARMER_PRIME"),
                             (RuntimeError("prime-agent sessions failed (exit 3)"), "exit 3")):
            def fail(**_):
                raise error
            self.sessions = fail
            code, (line,), _ = self.run_doctor()
            self.assertEqual(code, 1)
            self.assertIn(words, line)
        self.sessions = lambda **_: ([], 4, 0)                # rows, and not one of them can be read
        self.assertIn("4", self.run_doctor()[1][0])

    def test_no_task(self):
        self.checked()
        self.task = False
        code, (line,), _ = self.run_doctor()
        self.assertEqual(code, 1)
        self.assertIn("install.py", line)

    def test_the_last_check_must_be_under_20_minutes_old(self):
        self.checked(19)
        self.assertEqual(self.run_doctor()[0], 0)
        self.checked(21)
        code, (line,), _ = self.run_doctor()
        self.assertEqual(code, 1)
        self.assertIn("21 min", line)

    def test_a_fresh_install_has_had_no_check_and_doctor_writes_nothing(self):
        code, (minute, line), _ = self.run_doctor()
        self.assertEqual(code, 1)
        self.assertIn("no check through yet", minute)
        self.assertIn("none yet", line)
        self.assertFalse(self.home.exists())

    def usage(self, minutes_old=None, day=0, **settings):
        """`usage_command` set (and what else), the week's reading kept `minutes_old` ago (none: no file), as of the day
        `day` days ago."""
        self.checked()
        self.home.mkdir(exist_ok=True)
        (self.home / "state.json").write_text(json.dumps({"settings": {"usage_command": ["usage"], **settings}}), encoding="utf-8")
        if minutes_old is not None:
            (self.home / "state").mkdir(exist_ok=True)
            kept = self.home / "state/usage.json"
            kept.write_text(json.dumps({(cachewarmer.local_now().date() - timedelta(days=day)).isoformat(): [20, 20]}),
                            encoding="utf-8")
            os.utime(kept, (time.time() - minutes_old * 60,) * 2)
        return self.run_doctor()

    def test_a_usage_command_gets_one_line_with_the_age_of_its_reading(self):
        code, failed, text = self.usage(7, usage_file="x.txt")
        self.assertEqual((code, failed, len(text.splitlines())), (0, [], 5))
        self.assertIn("usage: reading 7 min old", text.splitlines()[-1])
        self.assertNotIn("usage_file", text)

    def test_no_reading_or_one_over_an_hour_old_fails_and_a_usage_file_not_set_is_said(self):
        code, (line,), _ = self.usage(None)
        self.assertEqual(code, 1)
        self.assertIn("usage: no reading", line)
        self.assertIn("usage_file is empty", line)
        code, (line,), _ = self.usage(90, usage_file="x.txt")
        self.assertIn("usage: reading 90 min old, over 60: unknown", line)
        self.assertNotIn("usage_file", line)

    def test_a_reading_of_yesterday_in_a_file_a_minute_old_is_a_reading_in_the_quarter_hour_after_midnight(self):
        """Doctor asks whether the reader runs; the first check of the day writes the new entry."""
        code, failed, text = self.usage(1, day=1, usage_file="x.txt")
        self.assertEqual((code, failed), (0, []))
        self.assertIn("usage: reading 1 min old", text.splitlines()[-1])

    def test_a_state_that_cannot_be_read_does_not_end_doctor_in_an_unbound_name(self):
        for error in (PermissionError("busy"), FileNotFoundError("gone")):
            with mock.patch.object(cachewarmer, "load_state", side_effect=error):
                (passed, line), = cachewarmer._usage_read()
            self.assertFalse(passed)
            self.assertIn("usage: no reading", line)

    def test_without_a_usage_command_doctor_has_its_four_lines_as_ever(self):
        self.checked()
        self.assertEqual(len(self.run_doctor()[2].splitlines()), 4)

    # ---- the sessions that went cold yesterday ---------------------------------------------------------------------

    def cold(self, *steps, since=9, **settings):
        """What doctor says went cold; `steps`: (session, days ago, hour, more). `since`: days since the first measurement."""
        self.checked()
        today = cachewarmer.local_now().replace(hour=0, minute=0, second=0, microsecond=0)
        for folder in ("state", "daily"):
            shutil.rmtree(self.home / folder, ignore_errors=True)
            (self.home / folder).mkdir()
        (self.home / "state.json").write_text(json.dumps({"settings": settings}), encoding="utf-8")
        if since is not None:
            (self.home / "state/since.json").write_text(
                json.dumps({"date": (today.date() - timedelta(days=since)).isoformat()}), encoding="utf-8")
        (self.home / "state/offsets.json").write_text(json.dumps({key: {"name": "lead " + key} for key in "ab"}), encoding="utf-8")
        for key, ago, hour, more in steps:
            at = (today - timedelta(days=ago) + timedelta(hours=hour)).isoformat()
            with (self.home / "daily" / f"{at[:10]}.steps.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"id": key, "at": at, "kind": "work", "context": 1000, "cache": "1h", **more}) + "\n")
                handle.write('{"id": "a", "at": "junk"}\n[1]\n{"torn\n')
        code, failed, text = self.run_doctor()
        self.assertEqual((code, failed), (0, []))
        lines = [line for line in text.splitlines() if "went cold" in line]
        self.assertTrue(all(line.startswith("ok   went cold yesterday with no known reason: ") for line in lines))
        return [line.split(": ")[1] for line in lines]

    def test_a_session_that_went_cold_yesterday_with_no_known_reason_is_named(self):
        lost = {"kind": "rebuild", "cold": "unknown"}
        old = {"kind": "rebuild"}                                # a line of an older version
        for steps, names in (
                ([("a", 1, 9, {}), ("a", 1, 12, lost)], "lead a"),
                ([("a", 1, 9, {}), ("a", 1, 12, old)], "lead a"),
                ([("a", 2, 23.5, {}), ("a", 1, 1, lost)], "lead a"),
                ([("a", 1, 9, {}), ("a", 1, 11, {**lost, "by_ping": True})], "lead a"),
                ([("a", 1, 9, {}), ("a", 1, 12, lost), ("a", 1, 15, lost)], "lead a"),
                ([("a", 1, 9, {}), ("b", 1, 7, {}), ("b", 1, 12, lost), ("a", 1, 11, lost)], "lead b, lead a"),
                ([("no-name-kept", 1, 9, {}), ("no-name-kept", 1, 12, lost)], "no-name-"),
                ([], "none"),
                ([("a", 1, 9, {}), ("a", 1, 9.08, lost)], "none"),
                ([("a", 1, 12, lost)], "none"),
                ([("a", 1, 9, {"context": None}), ("a", 1, 12, lost)], "none"),      # a compaction is no reply
                ([("a", 2, 6, {}), ("a", 1, 12, lost)], "none"),                     # 30 hours
                ([("a", 0, 0, {}), ("a", 0, 2, lost)], "none"),
                ([("a", 2, 9, {}), ("a", 2, 12, lost)], "none"),
                *(([("a", 1, 9, {}), ("a", 1, 12, {**lost, "cold": why})], "none")
                  for why in ("off", "over limit", "restarted", "compacted", "other model", "paused", "busy"))):
            with self.subTest(steps=steps):
                self.assertEqual(self.cold(*steps), [names])
        self.assertEqual(self.cold(("a", 2, 6, {}), ("a", 1, 12, lost), limit_hours=30), ["lead a"])
        self.assertEqual(self.cold(("a", 1, 9, {}), ("a", 1, 12, lost), limit_hours=2), ["none"])

    def test_a_day_that_was_not_measured_whole_has_no_such_line(self):
        steps = ("a", 1, 9, {}), ("a", 1, 12, {"kind": "rebuild", "cold": "unknown"})
        for since, said in ((None, []), (0, []), (1, []), (2, ["lead a"])):
            with self.subTest(since=since):
                self.assertEqual(self.cold(*steps, since=since), said)

    def test_what_cannot_be_read_is_no_failure(self):
        self.checked()
        for error in (PermissionError("busy"), ValueError("junk")):
            with mock.patch.object(cachewarmer, "load_kept", side_effect=error):
                self.assertEqual(cachewarmer._went_cold(), [])


if __name__ == "__main__":
    unittest.main()
