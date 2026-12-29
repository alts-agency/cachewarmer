"""Prime is not open: no failure of a check, of doctor or of the window, and nothing saved is lost by it."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402
import support   # noqa: E402
import cachewarmer  # noqa: E402
from test_tray import Fake, Manual, NOW, row as shown_row, tray  # noqa: E402

LINE = "Prime is not open: nothing to keep warm"
OTHER = "Error: Failed to connect to the Prime Agent daemon: connect EACCES. Socket: x\n"


class Checks(support.Home, unittest.TestCase):
    def setUp(self):
        self.make_folder()
        self.home.mkdir()
        self.sessions(support.row("one", 56))

    def close(self, text=support.CLOSED[0]):
        (self.folder / "closed.txt").write_text(text, encoding="utf-8")

    def open(self):
        (self.folder / "closed.txt").unlink()

    def lines(self):
        return [line[20:] for line in self.log().splitlines()] if (self.home / "cachewarmer.log").exists() else []

    def state(self):
        return json.loads((self.home / "state.json").read_text(encoding="utf-8"))

    def test_both_checks_get_through_and_the_log_has_one_line(self):
        for text in support.CLOSED:
            for first, second in ((("check",), ("check", "--short")), (("check", "--short"), ("check",))):
                with self.subTest(text=text, first=first):
                    self.setUp()
                    self.close(text)
                    for args in (first, second, first, second):
                        done = self.run_cli(*args)
                        self.assertEqual((done.returncode, done.stderr), (0, ""))
                        self.assertTrue((self.home / ("last_minute_check" if "--short" in args else "last_check")).exists())
                    self.assertEqual((self.lines(), self.sent()), ([LINE], []))

    def test_a_failure_with_another_text_or_exit_stays_one(self):
        for short in ([], ["--short"]):
            with self.subTest(short=short):
                self.setUp()
                self.close(OTHER)
                self.assertEqual(self.run_cli("check", *short).returncode, 1)
                self.assertIn("check failed: RuntimeError: prime-agent sessions failed (exit 1)", self.lines())
                self.assertFalse((self.home / "last_check").exists() or (self.home / "last_minute_check").exists())
                self.assertEqual(self.run_cli("list", "--json").returncode, 1)
        for code, out, err, closed in ((1, support.CLOSED[0], "", True), (2, "", support.CLOSED[0], False),
                                       (1, "", "ENOENT", False)):
            done = subprocess.CompletedProcess([], code, out, err)
            self.assertEqual(cachewarmer.is_closed(done), closed)

    def test_a_dry_run_says_it_and_writes_nothing(self):
        self.close()
        done = self.run_cli("check", "--dry-run")
        self.assertEqual((done.returncode, done.stdout), (0, f"dry run, nothing sent: {LINE}\n"))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_once_it_is_open_the_next_check_pings_and_all_that_was_saved_is_there(self):
        (self.home / "state.json").write_text('{"settings": {"lead_tools": true, "owner": "Eve"}}', encoding="utf-8")
        self.sessions(*(support.row(name, 1) for name in ("one", "goal", "wait", "off")))
        (self.folder / "goal.md").write_text(scratch.GOAL_FILE, encoding="utf-8")
        later = (cachewarmer.local_now() + cachewarmer.timedelta(hours=3)).isoformat()
        for args in (("register", "--id", "durable-one", "--purpose", "lead of one"),
                     ("goal", str(self.folder / "goal.md"), "--every", "30", "--id", "durable-goal"),
                     ("wait", "--until", later, "--for", "the job", "--id", "durable-wait"), ("set", "durable-off", "off")):
            done = self.run_cli(*args, "--by", "Eve")
            self.assertEqual(done.returncode, 0, done.stderr)
        jobs = {"read_at": cachewarmer.local_now().isoformat(), "jobs": {"durable-one": [later]}}
        (self.home / "jobs.json").write_text(json.dumps(jobs), encoding="utf-8")
        before = self.state()
        self.close()
        for args in (("check",), ("check", "--short"), ("check",)):
            self.run_cli(*args)
        self.assertEqual(self.state(), before)
        self.assertEqual(json.loads((self.home / "jobs.json").read_text(encoding="utf-8")), jobs)
        self.open()
        self.sessions(support.row("one", 56), *(support.row(name, 1) for name in ("goal", "wait", "off")))
        self.assertEqual(self.run_cli("check", "--short").returncode, 0)
        self.assertEqual([call[2] for call in self.sent()], ["active-one"])
        for kind in ("registered", "goals", "waits", "off"):
            self.assertEqual(self.state()[kind], before[kind], kind)
        self.close()                             # closed again: said again
        self.run_cli("check", "--short")
        self.assertEqual(self.lines().count(LINE), 2)

    def plan(self, *steps):
        """What the next sends do; `True`: Prime closes as it answers this one."""
        (self.folder / "plan.json").write_text(json.dumps([
            {"exit": code, "files": {"closed.txt": support.CLOSED[0]} if closes else {}} for code, closes in steps]), encoding="utf-8")

    def test_prime_closes_during_a_check_with_pings_due(self):
        for short in ([], ["--short"]):
            for step, said in (((0, True), ["pinged 1 (one); skipped none", LINE]), ((1, True), [LINE])):
                with self.subTest(short=short, step=step):
                    self.setUp()
                    self.sessions(support.row("one", 57 if short else 51), support.row("two", 56 if short else 50))
                    self.plan(step)
                    if short:                            # the minute check runs, so it pings the 1-hour sessions
                        (self.home / "last_minute_check").touch()
                    done = self.run_cli("check", *short)
                    self.assertEqual((done.returncode, done.stderr, self.lines()), (0, "", said))
                    self.assertTrue((self.home / ("last_minute_check" if short else "last_check")).exists())
                    self.assertFalse((self.home / "minute_failed").exists())
                    self.assertEqual(self.run_cli("check", *short).returncode, 0)
                    self.assertEqual(self.lines(), said)             # said once, also by the next check
                    self.assertEqual(len(self.sent()), 1)

    def test_a_send_that_fails_while_prime_is_open_stays_a_failure(self):
        self.assertEqual(self.run_cli("check", fail="send").returncode, 1)
        self.assertEqual(self.lines(), ["pinged 0; failed 1 (one: exit 1); skipped none"])

    def test_a_wait_and_a_signal_that_prime_closes_on_are_left_as_they_were(self):
        (self.home / "state.json").write_text('{"settings": {"lead_tools": true, "owner": "Eve"}}', encoding="utf-8")
        self.sessions(support.row("one", 1), support.row("two", 1))
        (self.folder / "there").write_text("", encoding="utf-8")
        for name in ("one", "two"):
            done = self.run_cli("wait", "--file", str(self.folder / "there"), "--id", f"durable-{name}", "--by", "Eve")
            self.assertEqual(done.returncode, 0, done.stderr)
        before, lines = self.state()["waits"], len(self.lines())
        self.plan((0, True))
        self.assertEqual(self.run_cli("check").returncode, 0)            # the first is woken, the second not reached
        (left, kept), = self.state()["waits"].items()
        self.assertEqual(kept, before[left])
        self.assertEqual(self.lines()[lines + 1:], [LINE])
        self.open()
        self.plan((1, True))
        self.assertEqual(self.run_cli("check").returncode, 0)            # closed at the send itself
        self.assertEqual(self.state()["waits"], {left: kept})
        self.assertEqual(self.lines()[lines + 2:], [LINE])
        self.open()
        self.assertEqual(self.run_cli("check").returncode, 0)
        self.assertEqual(self.state()["waits"], {})
        due, session = [("stuck_at", "go on", "x")], {"id": "active-one", "sessionId": "durable-one", "name": "one"}
        for listed in (mock.Mock(side_effect=cachewarmer.PrimeClosed()), mock.Mock(return_value=([session], 0, []))):
            with mock.patch.object(cachewarmer, "HOME", self.home), mock.patch.object(cachewarmer, "list_to_send", listed), \
                    mock.patch.object(cachewarmer, "lone_words", return_value=due), \
                    mock.patch.object(cachewarmer, "went_on", return_value=False), \
                    mock.patch.object(cachewarmer, "send", return_value=cachewarmer.NOT_OPEN):
                got = cachewarmer.send_pings([], {}, [session], {}, self.state(), cachewarmer.local_now(), time.monotonic(),
                                             True, False, True, False)
            self.assertEqual((got["closed"], got["failed"], self.state().get("handoff", {})), (True, [], {}))

    def test_an_old_session_is_not_given_up_because_prime_closes(self):
        now = cachewarmer.local_now()
        note = {"at": (now - cachewarmer.timedelta(hours=1)).isoformat(), "to": "new", "tries": 2}
        ago = now - cachewarmer.timedelta(minutes=50)
        old = {"sessionId": "old", "name": "old", "file": None, "activity": "idle", "written": ago}
        state = {**cachewarmer.default_state(), "ends": {"old": dict(note)}}
        row = {**support.row("x", 50), "sessionId": "old"}
        failed = subprocess.CompletedProcess([], 1, "", "")
        for rows in ([cachewarmer.PrimeClosed()], [[row], cachewarmer.PrimeClosed()]):       # at the look, at the stop
            with mock.patch.object(cachewarmer, "HOME", self.home), \
                    mock.patch.object(cachewarmer, "prime_rows", side_effect=rows), \
                    mock.patch.object(cachewarmer, "prime", return_value=failed), \
                    mock.patch.object(cachewarmer, "_update") as update:
                cachewarmer.end_old([old, {**old, "sessionId": "new"}], state, now)
            update.assert_not_called()
            self.assertEqual((state["ends"], self.lines()), ({"old": note}, []))

    def test_no_command_names_the_programs_own_class(self):
        self.close()
        for args in (("set", "durable-one", "off"), ("register", "--id", "durable-one", "--purpose", "lead of one")):
            (self.home / "state.json").write_text('{"settings": {"lead_tools": true}}', encoding="utf-8")
            done = self.run_cli(*args)
            self.assertEqual(done.returncode, 1)
            self.assertTrue(done.stderr.startswith(f"{args[0]} failed: Prime is not open"), done.stderr)

    def test_schedules_that_fail_while_prime_is_open_are_said_as_before(self):
        self.run_cli("check", fail="schedule")
        self.assertIn("scheduled jobs not read (exit 2): sessions are warmed as without them", self.lines())

    def test_doctor_and_the_list(self):
        self.close()
        done = self.run_cli("doctor")
        self.assertEqual(done.stdout.splitlines()[0],
                         "ok   prime-agent: found, not open now: its sessions are kept warm once it is")
        self.assertIn("FAIL last check: none yet", done.stdout)
        self.run_cli("check")
        self.assertIn("ok   last check: 0 min ago", self.run_cli("doctor").stdout)
        self.assertEqual((self.listed()["sessions"], self.listed()["prime_open"]), ([], False))
        self.open()
        self.assertNotIn("prime_open", self.listed())

    def test_the_program_itself_reads_what_prime_agent_writes_to_stderr(self):
        self.close()
        env = {**os.environ, "CACHEWARMER_HOME": str(self.home), "CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py"),
               "FAKE_DIR": str(self.folder)}
        done = subprocess.run([sys.executable, str(ROOT / "cachewarmer.py"), "check"], env=env, capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr, self.lines()), (0, "", [LINE]))


class Shown(unittest.TestCase):
    def setUp(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        patch = mock.patch.object(cachewarmer, "HOME", Path(temp.name))
        patch.start()
        self.addCleanup(patch.stop)
        self.laptop, self.desktop = Fake(), Fake(shown_row("delta"))
        self.laptop.more = {"prime_open": False}

    def view(self, **machines):
        self.model = tray.Model(machines, now=lambda: NOW, pool=Manual)
        self.model.refresh()
        return self.settle()

    def settle(self):
        for pool in self.model.pools.values():
            while pool.step():
                pass
        self.model.drain()
        view = self.model.view()
        return view["title"], view["notes"], [row["name"] for row in view["rows"]]

    def test_one_computer(self):
        self.assertEqual(self.view(laptop=self.laptop), ("0 of 0 warm", ["Prime is not open."], []))

    def test_with_a_second_one_the_note_names_it_and_the_other_keeps_its_rows(self):
        self.assertEqual(self.view(laptop=self.laptop, desktop=self.desktop),
                         ("1 of 1 warm", ["Laptop: Prime is not open."], ["delta"]))
        self.assertEqual(self.view(laptop=self.desktop, desktop=self.laptop),
                         ("1 of 1 warm", ["Desktop: Prime is not open."], ["delta"]))

    def test_opened_again_the_rows_are_back(self):
        self.view(laptop=self.laptop)
        self.laptop.more, self.laptop.rows = {}, [shown_row("gamma")]
        self.model.refresh()
        self.assertEqual(self.settle(), ("1 of 1 warm", [], ["gamma"]))

    def test_a_pace_on_its_way_is_not_dropped_while_the_goals_are_not_listed(self):
        self.view(laptop=self.laptop, desktop=self.desktop)
        self.desktop.more, self.desktop.rows = {"prime_open": False}, []
        call = ("pace", "id-delta", "30")
        self.model.data["desktop"]["unsent"][tray.key_of(call)] = (call, None)
        self.model.refresh()
        self.settle()
        self.assertIn(tray.key_of(call), self.model.data["desktop"]["unsent"])

    def test_no_list_at_all_ends_the_loading(self):
        self.laptop.broken = True
        self.assertEqual(self.view(laptop=self.laptop), ("Not listed", ["Laptop sessions could not be listed."], []))
        self.model = tray.Model({"laptop": self.laptop, "desktop": self.desktop}, now=lambda: NOW, pool=Manual)
        self.model.refresh()
        self.model.pools["laptop"].step()
        self.model.drain()
        self.assertEqual(self.model.view()["title"], "Loading…")
        self.desktop.broken = True
        self.assertEqual(self.settle()[0], "Not listed")


if __name__ == "__main__":
    unittest.main()
