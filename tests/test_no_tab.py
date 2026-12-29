"""`no tab` stands on a row only when the 0 terminals Prime counts can be trusted: after a session's worker was started again it
counts 0 with the tab still open, until a check has seen a terminal on it. prime-agent is a fake."""
import json
import unittest
from datetime import datetime, timedelta
from unittest import mock

import scratch   # noqa: F401
import cachewarmer
import test_breaks
import test_cli
import tray

ME, ago, failed, request, status = test_breaks.ME, test_breaks.ago, test_breaks.failed, test_breaks.request, test_breaks.status
typed = "the owner's message"
RESTARTED = request(10), status("active", 6)


class Case(test_breaks.Case):
    def log_is(self, *lines, count=0, **more):
        super().log_is(*lines, **{"attachedClients": count, **more})

    def shown(self):
        """(`clients`, `no_tab`, whether the row as the window draws it says `no tab`)."""
        [row] = json.loads(self.ran("list", "--json", own=None))["sessions"]
        drawn = tray.drawn(row, "laptop", cachewarmer.local_now(), None, False, True)
        return row["clients"], row.get("no_tab"), "no tab" in [part["text"] for part in drawn["say"]]

    MARK, NONE = (0, True, True), (0, None, False)

    @property
    def note(self):
        return self.home / "tabs.json"

    def noted(self):
        return json.loads(self.note.read_text(encoding="utf-8"))

    def seen(self, minutes, key=ME):
        self.note.write_text(json.dumps({key: ago(minutes)}), encoding="utf-8")


class Mark(Case):
    def test_a_restart_with_the_tab_open_leaves_it_out_also_after_the_owners_next_message(self):
        self.log_is(*RESTARTED)
        self.assertEqual(self.shown(), self.NONE)
        his = test_breaks.line("message", 5, message={"role": "user", "content": [{"type": "text", "text": typed}]})
        self.log_is(*RESTARTED, his, request(4))
        self.assertEqual(self.shown(), self.NONE)
        self.log_is(*RESTARTED, test_breaks.ping(5), request(4))
        self.assertEqual(self.shown(), self.NONE)

    def test_a_check_that_sees_a_tab_after_the_restart_brings_it_back_until_the_next_restart(self):
        for args in (("check", "--short"), ("check",)):
            with self.subTest(args):
                self.note.unlink(missing_ok=True)
                self.log_is(*RESTARTED, count=1)
                self.ran(*args, own=None)
                self.assertEqual(self.shown(), (1, None, False))
                self.log_is(*RESTARTED)
                self.assertEqual(self.shown(), self.MARK)
                self.ran(*args, own=None)                                    # one that sees none takes nothing back
                self.assertEqual(self.shown(), self.MARK)
                self.log_is(*RESTARTED, status("active", -0.05))
                self.assertEqual(self.shown(), self.NONE)

    def test_the_first_start_of_a_session_is_no_restart(self):
        for lines in ((status("active", 9), request(5)), (status("active", 9),), (request(5),), (), (request(9), status("archived", 5)),
                      (status("active", 9), status("active", 8), request(5)), (failed(9), status("active", 8), request(5)),
                      ("[]", '{"type": "session_state"}', "not json", status("active", 9), request(5))):
            self.log_is(*lines)
            self.assertEqual(self.shown(), self.MARK, lines)
        self.log_is(status("active", 20), *RESTARTED, request(3))
        self.assertEqual(self.shown(), self.NONE)

    def test_a_restart_before_a_tab_was_seen_says_nothing_and_one_after_it_does(self):
        self.log_is(*RESTARTED)
        for minutes, wanted in ((5, self.MARK), (7, self.NONE)):
            self.seen(minutes)
            self.assertEqual(self.shown(), wanted)
        self.seen(5, "durable-other")
        self.assertEqual(self.shown(), self.NONE)

    def test_without_a_count_there_is_none(self):
        for more in ({"count": None}, {"count": "0"}):
            self.log_is(request(5), **more)
            self.assertEqual(self.shown(), (None, None, False))
        self.sessions(test_cli.row("quiet", 5))
        self.assertEqual(self.shown(), (None, None, False))

    def test_a_log_that_is_not_there_tells_of_no_restart(self):
        for path in (str(self.folder / "none.jsonl"), str(self.folder), None):
            self.sessions({**test_cli.row("quiet", 5), "sessionFile": path, "attachedClients": 0})
            self.assertEqual(self.shown(), self.MARK, path)

    def test_one_that_is_off_or_parked_says_only_that(self):
        self.log_is(request(5))
        for state in ({"off": [ME]}, {"parked": {ME: ago(1)}}):
            self.save(**state)
            self.assertEqual(self.shown(), (0, True, False))


class Note(Case):
    def test_it_holds_a_session_and_the_time_it_was_listed_and_nothing_else(self):
        for short in (True, False):
            self.note.unlink(missing_ok=True)
            self.log_is(request(5), count=2)
            before = cachewarmer.local_now()
            cachewarmer.check(short=short)
            [(key, at)] = self.noted().items()
            self.assertEqual(key, ME)
            self.assertTrue(before <= datetime.fromisoformat(at) <= cachewarmer.local_now())

    def test_a_list_a_dry_run_and_a_check_that_sees_no_tab_make_none(self):
        self.log_is(request(5), count=1)
        self.ran("list", "--json", own=None)
        for args in (("--dry-run",), ("--short", "--dry-run")):
            self.ran("check", *args, own=None)
        for count in (0, None):
            self.log_is(request(5), count=count)
            for short in (True, False):
                cachewarmer.check(short=short)
        self.assertFalse(self.note.exists())

    def test_a_damaged_file_or_entry_is_no_note(self):
        ahead = (cachewarmer.local_now() + timedelta(days=1)).isoformat()        # of before the clock was set back
        for text in ("not json", "[]", *(json.dumps({ME: at}) for at in ("soon", 5, None, {}, ahead))):
            with self.subTest(text):
                self.note.write_text(text, encoding="utf-8")
                self.log_is(*RESTARTED)
                self.assertEqual(self.shown(), self.NONE)
                for short in (True, False):
                    self.assertEqual(cachewarmer.check(short=short), 0)
                self.log_is(*RESTARTED, count=1)
                self.assertEqual(cachewarmer.check(short=True), 0)
                self.log_is(*RESTARTED)
                self.assertEqual(self.shown(), self.MARK)

    def test_a_write_that_fails_stops_no_ping(self):
        write = cachewarmer._write_json

        def full(name, value):
            if name == "tabs.json":
                raise OSError("disk full")
            write(name, value)
        for minute in self.each_check():
            self.log_is(request(56 if minute else 40), count=1, written=40)
            with mock.patch.object(cachewarmer, "_write_json", full):
                self.assertEqual(len(self.tick(short=minute)), 1)
            self.assertFalse(self.note.exists())
        self.assertIn("tabs.json not written: OSError", self.log())

    def test_a_listed_sessions_stays_and_one_not_listed_goes_after_7_days(self):
        days = 24 * 60
        old = {ME: ago(8 * days), "durable-gone": ago(8 * days), "durable-lately": ago(6 * days), "durable-back": ago(8 * days)}
        for short in (True, False):
            self.note.write_text(json.dumps(old), encoding="utf-8")
            self.log_is(request(5))
            [row] = json.loads((self.folder / "sessions.json").read_text(encoding="utf-8"))["sessions"]
            self.sessions(row, test_cli.row("back", 5, lifecycle="recovering"))
            cachewarmer.check(short=short)
            self.assertEqual(sorted(self.noted()), ["durable-back", "durable-lately", ME])

    def test_the_slower_of_two_checks_takes_no_later_time_back(self):
        now = cachewarmer.local_now()
        for back in (0, 3):
            cachewarmer.note_tabs([{"sessionId": ME, "clients": 1, "listed": now - timedelta(minutes=back)}], (), now)
        self.assertEqual(self.noted(), {ME: now.isoformat()})


if __name__ == "__main__":
    unittest.main()
