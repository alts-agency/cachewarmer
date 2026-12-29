"""A message of ours has worked when the log shows it: a keep-warm ping by an answered request after it, a wake by its own
words. Nothing goes to a session the daemon gives as recovering. prime-agent is a fake."""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_breaks  # noqa: E402
import test_cli  # noqa: E402

ME, ago, request, failed, line, ping, status = (getattr(test_breaks, name) for name in (
    "ME", "ago", "request", "failed", "line", "ping", "status"))
WHAT = "it is 2:52pm"
WAKE = f"CacheWarmer: {WHAT}; continue."
SIGNAL = f"{cachewarmer.COMPACT_SIGNAL}\nYour context is large."


def message(text, minutes):
    return line("custom_message", minutes, customType="agent_message", details={"message": text})


def result(minutes, size=1):
    """A tool's result: a line that is no request, no message and no break."""
    return line("message", minutes, message={"role": "toolResult", "content": [{"type": "text", "text": "x" * size}]})


class Ping(test_breaks.Case):
    def each(self):
        """(whether it is the minute check, how old the last request is, how old the ping)."""
        for minute in self.each_check():
            yield minute, *((56, 1) if minute else (55, 15))

    def pinged(self, minutes, every):
        """Its last ping, in the quiet stretch that its log shows."""
        since = self.row_of()["last_use"].isoformat()
        (self.home / "pings.json").write_text(json.dumps({ME: {"at": ago(minutes), "since": since, "every": every}}), encoding="utf-8")

    def test_one_with_no_answered_request_after_it_is_sent_again(self):
        for minute, quiet, pinged in self.each():
            for name, after in (("failed", [failed(pinged - 0.1)]), ("a line", [result(0.5)]), ("nothing", [])):
                with self.subTest(name):
                    self.log_is(request(quiet), ping(pinged), *after, written=0.5)
                    self.last_ping(pinged, since=quiet, goal=None)
                    if minute:                           # the next quarter may be past the 57th minute
                        self.assertIsNotNone(self.row()["next_ping"])
                    [text] = self.tick(short=minute)
                    self.assertIn(cachewarmer.PINGS_ONLY, text)

    def test_it_is_not_sent_again_once_answered_at_work_just_sent_or_with_the_cache_gone(self):
        for minute, quiet, pinged in self.each():
            broke = failed(pinged - 0.1)
            cases = {"answered": ([request(quiet), ping(pinged), request(pinged - 0.1)], pinged, {}),
                     "just sent": ([request(quiet), ping(0.7), failed(0.6)], 0.7, {}),
                     "working": ([request(quiet), ping(pinged), broke], pinged, {"activity": "working"}),
                     "lapsed": ([request(58 if minute else 57), ping(pinged), broke], pinged, {}),
                     "restarted": ([request(quiet), ping(pinged), broke, status("active", 0.5)], pinged, {})}
            for name, (lines, at, more) in cases.items():
                with self.subTest(name):
                    self.log_is(*lines, written=0.5, **more)
                    self.last_ping(at, since=quiet, goal=None)
                    self.assertEqual(self.tick(short=minute), [])

    def test_every_request_failing_ends_with_the_cache_and_leaves_the_spacing(self):
        for before in (55.5, None):                          # None: its first ping of all
            clock, start = [cachewarmer.local_now()], cachewarmer.local_now()
            lines = [request(55 + 55.5), ping(55.1), request(55)]
            self.home.joinpath("pings.json").unlink(missing_ok=True)
            if before:
                self.log_is(*lines)
                self.pinged(55.1, before)
            sent, every = [], []
            with mock.patch.object(cachewarmer, "local_now", lambda: clock[0]):
                for number in range(8):
                    clock[0] = start + timedelta(minutes=number, seconds=5)
                    self.log_is(*lines)
                    if self.tick():
                        sent.append(number)
                        every.append(json.loads((self.home / "pings.json").read_text(encoding="utf-8"))[ME].get("every"))
                        for one in (ping(0), failed(0)):
                            one = json.loads(one)
                            one["timestamp"] = (clock[0] + timedelta(seconds=2)).isoformat()
                            lines.append(json.dumps(one))
            self.assertEqual(sent, [0, 1, 2])
            self.assertEqual(len(set(every)), 1, every)      # a resend writes no 1
            self.assertEqual(every[0], 55.2 if before else None)     # the first of them followed an answered one

    def test_after_a_resend_that_was_answered_the_next_ping_has_the_usual_minute_and_spacing(self):
        for quiet, sends in ((54, 0), (56, 1)):
            self.log_is(request(170), ping(57), failed(56.9), ping(56.1), request(quiet), written=quiet)
            self.pinged(56.1, 55.3)
            self.assertEqual(len(self.tick()), sends)
        self.assertEqual(json.loads((self.home / "pings.json").read_text(encoding="utf-8"))[ME]["every"], 56.1)


class Wake(test_breaks.Case):
    def sent_wait(self, *lines, sent=2, **more):
        """Its wait came true and was sent `sent` minutes ago; the log since."""
        self.log_is(request(30), *lines, written=0.5, **more)
        self.put(waits={ME: {"at": ago(60), "until": ago(sent), "file": None, "thread": None, "for": "the job",
                             "sent": ago(sent), "what": WHAT}})

    def waits(self):
        return self.state()["waits"]

    def test_a_restart_line_is_no_arrival_it_is_sent_once_more(self):
        self.sent_wait(status("active", 1))
        with mock.patch.object(cachewarmer, "log") as log:
            real = cachewarmer.send

            def send(*args, **more):
                self.assertFalse([call for call in log.call_args_list if "woken" in call.args[0]])
                return real(*args, **more)
            with mock.patch.object(cachewarmer, "send", send):
                self.assertEqual(self.tick(), [WAKE])
        self.assertEqual((self.waits(), self.tick()), ({}, []))

    def test_its_message_in_the_log_is_arrival_however_it_stands_there(self):
        lines = {"alone": [message(WAKE, 1.9)], "behind a signal": [message(f"{SIGNAL} {WAKE}", 1.9)],
                 "with a goal": [message(f"CacheWarmer: {WHAT}; continue the goal in C:\\goal.md. proofs marked 0 of 2", 1.9)],
                 "as a user's": [line("message", 1.9, message={"role": "user", "content": [{"type": "text", "text": WAKE}]})],
                 "long ago in the log": [message(WAKE, 1.9), *[result(1, 1024 * 1024) for _ in range(5)]],
                 "before one long line": [message(WAKE, 1.9), result(1, 5 * 1024 * 1024)],
                 "then a restart": [message(WAKE, 1.9), status("active", 1)]}
        for name, after in lines.items():
            for more in ({}, {"activity": "working"}):
                with self.subTest(name, **more):
                    (self.home / "cachewarmer.log").unlink(missing_ok=True)
                    self.sent_wait(*after, **more)
                    self.assertEqual((self.tick(), self.waits()), ([], {}))
                    self.assertIn(f"wait: quiet woken, {WHAT}", self.log())

    def test_the_time_a_log_cut_to_the_millisecond_is_not_before_the_send(self):
        self.sent_wait()
        at = cachewarmer.local_now().replace(microsecond=123_900) - timedelta(minutes=2)
        self.edit(lambda state: state["waits"][ME].update(sent=at.isoformat()))
        one = json.loads(message(WAKE, 0))
        one["timestamp"] = at.isoformat(timespec="milliseconds")
        self.log_is(request(30), json.dumps(one))
        self.assertEqual((self.tick(), self.waits()), ([], {}))

    def test_the_same_words_from_before_or_in_anothers_mouth_are_no_arrival(self):
        for name, before in (("before", [message(WAKE, 3)]), ("another wake", [message(WAKE.replace("2:52", "2:51"), 1)]),
                             ("quoted", [message(f"The log said: {WAKE}", 1)]),
                             ("said by itself", [line("message", 1, message={
                                 "role": "assistant", "content": [{"type": "text", "text": WAKE}]})])):
            with self.subTest(name):
                self.sent_wait(*before)
                self.assertEqual(self.tick(), [WAKE])

    def test_a_second_send_with_no_answer_is_the_last(self):
        self.sent_wait(status("active", 1))
        with mock.patch.object(cachewarmer, "send", return_value="timeout") as send:
            self.tick()
            self.tick()
        self.assertEqual((send.call_count, self.waits()), (1, {}))
        self.assertIn("sent twice with no answer", self.log())

    def test_what_a_first_send_leaves_is_known_again_with_a_goal_and_a_file(self):
        """The message as the program sends it, not as this test spells it."""
        self.log_is(request(30), written=30)
        self.goal()
        there = self.folder / "it's  done.txt"
        there.write_text("", encoding="utf-8")
        self.ran("wait", "--file", str(there))
        with mock.patch.object(cachewarmer, "send", return_value="timeout") as send:
            self.tick()
        self.edit(lambda state: state["waits"][ME].update(sent=ago(2)))
        self.log_is(request(30), message(send.call_args.args[1], 1.9), written=1)
        self.assertEqual((self.tick(), self.waits()), ([], {}))

    def answered(self, said, *after, at=20):
        """Its goal's last answer, given `at` minutes ago, and then the wake that got no answer but stands in the log."""
        (self.home / "state.json").unlink(missing_ok=True)
        self.log_is(request(30), written=30)
        self.goal()
        self.sent_wait(message(f"CacheWarmer: {WHAT}; continue the goal in {self.goal_file}. Go on.", 1.9), request(1.5), *after)
        self.edit(lambda state: state["goals"][ME].update(last_reply={**said, "at": ago(at)}))

    def kept(self):
        return "last_reply" in self.state()["goals"][ME]

    def test_a_wake_that_arrived_drops_the_answer_that_waited_whatever_ends_its_wait(self):
        waited, needs = {"kind": "waiting", "text": "for the build"}, {"kind": "needs_owner", "text": "which?"}
        ways = {"the check": self.tick, "a new wait": lambda: self.ran("wait", "--file", str(self.folder / "no.txt")),
                "its wait cleared": lambda: self.ran("wait", "clear"), "a pause": lambda: self.ran("goal", "pause", "which?"),
                "off": lambda: self.ran("set", ME, "off"),
                "registered off": lambda: self.ran("register", "--purpose", "lead of x", "--when-idle", "off")}
        for name, end in ways.items():
            with self.subTest(name):
                self.answered(waited)
                end()
                self.assertNotIn("sent", self.waits().get(ME, {}))
                self.assertFalse(self.kept())
                self.answered(needs)
                end()
                self.assertTrue(self.kept())
                self.answered(waited, at=1)          # said after the wake: it holds
                end()
                self.assertTrue(self.kept())

    def test_the_contract_that_a_wake_with_no_answer_brought_is_not_sent_again(self):
        there = self.folder / "done.txt"
        there.write_text("", encoding="utf-8")
        for anew in (False, True):                   # the owner set the goal anew since: that one was in no wake
            with self.subTest(anew=anew):
                (self.home / "state.json").unlink(missing_ok=True)
                self.log_is(request(30), written=30)
                self.ran("goal", str(self.goal_file), "--every", "15", "--id", ME, "--by", "Eve", own=None)
                self.ran("wait", "--file", str(there))
                with mock.patch.object(cachewarmer, "send", return_value="timeout") as send:
                    self.tick()
                self.assertIn("Proofs as read", send.call_args.args[1])
                self.edit(lambda state: (state["waits"][ME].update(sent=ago(2)),
                                         state["goals"][ME].update(since=ago(1 if anew else 60))))
                self.log_is(request(30), message(send.call_args.args[1], 1.9), written=1)
                self.assertEqual((self.tick(), self.waits()), ([], {}))
                self.assertEqual("contract_due" in self.state()["goals"][ME], anew)

    def test_a_wake_that_did_not_arrive_or_a_dry_run_leaves_the_answer(self):
        waited = {"kind": "waiting", "text": "for the build"}
        self.answered(waited)
        self.run_main("check", "--dry-run")
        self.assertTrue(self.kept())
        self.log_is(request(30), written=30)
        self.ran("wait", "clear")
        self.assertTrue(self.kept())

    # a session that is recovering

    def test_nothing_goes_to_one_that_is_recovering_and_it_is_woken_once_it_runs(self):
        self.sent_wait(status("active", 1), lifecycle="recovering")
        for change in (lambda wait: None, lambda wait: (wait.pop("sent"), wait.pop("what"))):       # sent before, or not yet
            self.edit(lambda state: change(state["waits"][ME]))
            kept = self.waits()
            for short in (True, False):
                self.minute_pings.return_value = short
                self.assertEqual((self.tick(short=short), self.waits()), ([], kept))
            self.assertIn("skipped recovering 1", self.log())
            self.assertNotIn("would wake", self.run_main("check", "--dry-run")[1])
        self.minute_pings.return_value = True
        self.sessions({**test_cli.row("quiet", 1), "sessionFile": str(self.folder / "quiet.jsonl")})
        self.assertEqual((len(self.tick()), self.tick(), self.waits()), (1, [], {}))

    def test_one_that_is_recovering_by_the_list_before_the_send_keeps_its_wait(self):
        self.sent_wait(status("active", 1))
        kept, live = self.waits(), json.loads((self.folder / "sessions.json").read_text(encoding="utf-8"))["sessions"]
        lists = [live, [{**live[0], "lifecycle": "recovering"}]]
        with mock.patch.object(cachewarmer, "prime_rows", lambda *_, **__: lists.pop(0) if len(lists) > 1 else lists[0]):
            self.assertEqual((self.tick(), self.waits()), ([], kept))
        self.assertEqual(self.tick(), [WAKE])

    def test_one_that_is_not_listed_is_sent_to_by_its_id(self):
        self.sent_wait(status("active", 1))
        self.sessions()
        self.assertEqual(self.tick(), [WAKE])
        self.assertEqual(self.sent()[-1][2], ME)


if __name__ == "__main__":
    unittest.main()
