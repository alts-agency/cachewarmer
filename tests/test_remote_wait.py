"""A wait on a T3 thread of the other machine (`wait --thread <id> --remote`). ssh, t3 and prime-agent are fakes."""
import json
import sys
import time
import unittest
from unittest import mock

import test_goal
from test_goal import ME, ROOT, THREAD, cachewarmer


class Case(test_goal.Case):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(cachewarmer, "ssh_program",
                                  lambda: [sys.executable, str(ROOT / "tests/fake_ssh.py")])
        patch.start()
        self.addCleanup(patch.stop)
        self.settings(host="box", host_name="The Desk")
        self.remote("running")

    def settings(self, **more):
        path = self.home / "state.json"
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        state.setdefault("settings", {}).update(more)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")

    def remote(self, status):
        """What the other machine says of the thread; None: it is not reached."""
        path = self.folder / "remote.json"
        if status is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps({THREAD: status}), encoding="utf-8")

    def calls(self, name="sshcalls.jsonl"):
        path = self.folder / name
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def waits(self):
        self.ran("wait", "--thread", THREAD, "--remote")

    def woken(self):
        cachewarmer.check(short=True)
        return self.texts()


class Remote(Case):
    def test_it_is_kept_listed_and_read_by_ssh_alone(self):
        self.waits()
        self.assertIs(self.state()["waits"][ME]["remote"], True)
        self.assertIs(self.row()["wait"]["remote"], True)
        self.assertEqual(self.calls(), [["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "box",
                                         f"t3 thread show {THREAD} --json --messages 0"]])
        self.assertEqual(self.calls("t3calls.jsonl"), [])

    def test_a_wait_on_a_thread_here_says_nothing_of_remote(self):
        self.ran("wait", "--thread", THREAD)
        self.assertNotIn("remote", self.state()["waits"][ME])
        self.assertNotIn("remote", self.row()["wait"])
        self.assertEqual(self.calls(), [])

    def test_refused_without_a_second_machine(self):
        self.settings(host="")
        code, text = self.run_main("wait", "--thread", THREAD, "--remote")
        self.assertEqual(code, 1, text)
        self.assertIn("`host`", text)
        self.assertIsNone(self.row()["wait"])
        self.assertEqual(self.calls() + self.calls("t3calls.jsonl"), [])

    def test_refused_when_it_cannot_be_read(self):
        for status in (None, "junk"):
            self.remote(status)
            code, text = self.run_main("wait", "--thread", THREAD, "--remote")
            self.assertEqual(code, 1, text)
            self.assertIn("The Desk", text)
        self.assertIsNone(self.row()["wait"])

    def test_remote_goes_with_a_thread_and_a_shells_characters_never_reach_ssh(self):
        for args in (("--remote",), ("--until", "23:59", "--for", "the job", "--remote"), ("--thread", 'x"&calc', "--remote"),
                     ("--thread=-x", "--remote")):
            self.assertNotEqual(self.run_main("wait", *args)[0], 0, args)
        self.assertEqual(self.run_main("wait", "clear", "--remote")[0], 1)
        self.assertIsNone(self.row()["wait"])
        self.assertEqual(self.calls(), [])

    def test_unreadable_is_not_yet_and_the_end_wakes_with_the_machines_name(self):
        self.waits()
        for status in (None, "junk", "running"):
            self.remote(status)
            self.assertEqual(self.woken(), [], status)
        self.assertIn("wait", self.row())
        self.remote("completed")
        self.assertEqual(self.woken(), [f"CacheWarmer: thread {THREAD} on The Desk ended (completed); continue."])
        self.assertIsNone(self.row()["wait"])

    def test_a_request_there_wakes_and_a_machine_without_a_name_goes_by_its_host(self):
        self.settings(host_name="")
        self.waits()
        self.remote({"status": "running", "pendingRequestCount": 1})
        self.assertEqual(self.woken(), [f"CacheWarmer: thread {THREAD} on box waits for an answer; continue."])

    def test_a_host_taken_out_of_the_settings_later_is_not_yet(self):
        self.waits()
        self.settings(host="")
        self.remote("completed")
        self.assertEqual(self.woken(), [])                       # and the thread is not looked for on this machine
        self.assertEqual((len(self.calls()), self.calls("t3calls.jsonl")), (1, []))
        self.assertIsNotNone(self.row()["wait"])

    def test_an_ssh_that_hangs_is_ended_and_is_not_yet(self):
        self.waits()
        self.remote("hang")
        began = time.monotonic()
        with mock.patch.object(cachewarmer, "T3_TIMEOUT", 1):
            self.assertIsNone(cachewarmer.remote_thread_state(THREAD))
        self.assertLess(time.monotonic() - began, 20)
        self.assertEqual(cachewarmer.T3_TIMEOUT, 10)

    def test_it_shares_the_waits_time_in_a_minute_run(self):
        names = [f"held{number}" for number in range(9)]
        self.sessions(*(self.logged(name, 5) for name in names), self.logged("quiet", 56))
        for name in names:
            self.ran("wait", "--thread", THREAD, "--remote", own=f"durable-{name}")
        clock = [1000.0]

        def hangs(thread):
            clock[0] += cachewarmer.T3_TIMEOUT
        with mock.patch.object(cachewarmer.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(cachewarmer, "remote_thread_state", side_effect=hangs) as looked:
            cachewarmer.check(short=True)
        self.assertEqual(looked.call_count, cachewarmer.HOUR_BUDGET // 2 // cachewarmer.T3_TIMEOUT)
        self.assertEqual(self.pinged(), ["quiet"])


if __name__ == "__main__":
    unittest.main()
