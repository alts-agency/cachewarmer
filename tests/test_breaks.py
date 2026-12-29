"""A session's cache is gone when something broke it (its worker started again, a compaction, another model), and its age runs
from its last request, whichever check pings it. prime-agent is a fake."""
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_cli  # noqa: E402
import test_cold  # noqa: E402
import test_goal  # noqa: E402
import test_short  # noqa: E402
import tray  # noqa: E402

ME, ago = test_goal.ME, test_goal.ago
OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"
SMALL, BIG = 50_000, 400_000
SAID = "CacheWarmer: you were compacted: read your notes and open tasks again."


def request(minutes, context=SMALL, model=OPUS, **usage):
    line = json.loads(test_short.reply(minutes, test_short.LONG, write=1000, read=context - 1002, read_price=0.51))
    line.update(timestamp=ago(minutes))
    line["message"].update(model=model, content=[{"type": "text", "text": "done"}])
    line["message"]["usage"].update(usage)
    return json.dumps(line)


def failed(minutes):
    line = json.loads(request(minutes, input=0, cacheRead=0, cacheWrite=0, cost={}))
    line["message"]["stopReason"] = "error"
    return json.dumps(line)


def line(kind, minutes, **more):
    return json.dumps({"type": kind, "timestamp": ago(minutes), **more})


def ping(minutes):
    return line("custom_message", minutes, customType="agent_message", details={"message": cachewarmer.PING_TEXT})


def status(word, minutes):
    return line("session_state", minutes, state={"status": word})


def model(name, minutes):
    return line("model_change", minutes, provider="anthropic", modelId=name)


BREAKS = {"restart": lambda minutes: [status("active", minutes)],
          "compaction": lambda minutes: [line("compaction", minutes, tokensBefore=SMALL)],
          "model": lambda minutes: [model(SONNET, minutes)]}


class Case(test_cold.Case):
    def setUp(self):
        super().setUp()
        self.home.mkdir(exist_ok=True)

    def log_is(self, *lines, written=0, **more):
        """The one session's log, last written that many minutes ago as the list has it."""
        path = self.folder / "quiet.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.sessions({**test_cli.row("quiet", written), "sessionFile": str(path), **more})

    def each_check(self):
        """Each of the two that may ping it, from an empty home."""
        for minute in (True, False):
            self.minute_pings.return_value = minute
            for path in (*self.home.glob("*.json"), self.folder / "sent.jsonl"):
                path.unlink(missing_ok=True)
            with self.subTest(minute=minute):
                yield minute

    def listed_as(self):
        row = self.row()
        return row["reason"], row["next_ping"], row["idle_min"]

    def in_the_window(self):
        now = cachewarmer.local_now()
        return tray.drawn(self.row(), "laptop", now, None, False, True)["next"]


class Broken(Case):
    def test_a_restart_long_after_the_last_request_makes_the_cache_no_younger(self):
        for minute in self.each_check():
            self.log_is(request(80), status("active", 40), written=40)
            self.assertEqual(self.listed_as(), ("cold", None, 80))
            self.assertEqual(self.tick(short=minute), [])

    def test_each_break_is_cold_at_once_and_gets_no_ping_until_the_next_request(self):
        for minute in self.each_check():
            for name, broke in BREAKS.items():
                with self.subTest(name):
                    for quiet in (20, 56 if minute else 40):
                        self.log_is(request(quiet), *broke(quiet - 1), written=quiet - 1)
                        self.assertEqual(self.listed_as(), ("cold", None, quiet))
                        self.assertEqual(self.in_the_window(), "cold")
                        self.assertEqual(self.tick(short=minute), [])
                    self.log_is(request(20), *broke(19), request(2, model=SONNET), written=2)
                    reason, when, idle = self.listed_as()
                    self.assertEqual((reason, idle), (None, 2))
                    self.assertIsNotNone(when)

    def test_a_model_taken_back_and_a_line_that_breaks_nothing_leave_the_ping(self):
        for minute in self.each_check():
            quiet = 56 if minute else 40
            for after in ([model(SONNET, 9), model(OPUS, 8)], [status("archived", 9)], [model(OPUS, 9)], [failed(9)]):
                with self.subTest(after):
                    (self.home / "pings.json").unlink(missing_ok=True)
                    self.log_is(request(quiet), *after, written=8)
                    self.assertEqual(self.listed_as()[2], quiet)
                    self.assertEqual(len(self.tick(short=minute)), 1)

    def test_the_first_break_is_told_by_the_order_in_the_log_whatever_the_times(self):
        path = self.folder / "quiet.jsonl"
        for lines, broke in (([request(5), status("active", 90)], "restarted"), ([status("active", 1), request(5)], None),
                             ([request(5), *BREAKS["compaction"](4), status("active", 3)], "compacted"),
                             ([request(5), model(SONNET, 4), status("active", 3), model(OPUS, 2)], "restarted"),
                             ([request(5), model(OPUS, 4), model(SONNET, 3)], "other model"),
                             ([request(5), "[]", '{"type": "message"}', "not json", '{"type": "session_state"}'], None)):
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertEqual(cachewarmer.cache_used(path)[1], broke, lines)

    def test_one_over_its_limit_is_cold_once_it_crashed_also_after_the_hour(self):
        for quiet in (20, 200):
            pinged = request(30 * 60), ping(quiet + 0.2), request(quiet)
            self.log_is(*pinged, written=quiet)
            self.last_ping(quiet + 0.2, since=30 * 60, goal=None)
            self.assertEqual(self.row()["reason"], "over limit")
            self.log_is(*pinged, status("active", quiet - 1), written=quiet - 1)
            self.assertEqual(self.row()["reason"], "cold")
            self.assertEqual(self.tick(), [])

    def test_the_saved_logs_of_two_compactions_and_a_change_of_model(self):
        """Made in the form of real ones (tests/logs), cut where the break is the last line and read to their end."""
        for name in ("compaction_aaaa1111", "compaction_bbbb2222"):
            lines = (ROOT / f"tests/logs/{name}.jsonl").read_text(encoding="utf-8").splitlines()
            cut = next(number for number, one in enumerate(lines) if json.loads(one)["type"] == "compaction")
            path = self.folder / "real.jsonl"
            for upto, broke in ((cut, None), (cut + 1, "compacted"), (len(lines), None)):
                path.write_text("\n".join(lines[:upto]) + "\n", encoding="utf-8")
                last = [one["message"] for one in map(json.loads, lines[:upto]) if one.get("message", {}).get("role") == "assistant"][-1]
                self.assertEqual(cachewarmer.cache_used(path),
                                 (datetime.fromtimestamp(last["timestamp"] / 1000).astimezone(), broke), (name, upto))
        at, broke = cachewarmer.cache_used(ROOT / "tests/logs/model_cccc3333.jsonl")
        self.assertEqual((at.timestamp(), broke), (1794819233.974, None))


class WhatStillGoes(Case):
    def test_a_crashed_session_gets_its_goal_ping(self):
        for minute in self.each_check():
            self.log_is(request(30), status("active", 29), written=29)
            self.goal(every=15)
            [text] = self.tick(short=minute)
            self.assertIn("continue the goal in", text)

    def test_a_crashed_session_whose_wait_has_come_true_is_woken(self):
        self.log_is(request(30), status("active", 29), written=29)
        self.ran("wait", "--until", cachewarmer.local_now().isoformat(), "--for", "the job")
        [text] = self.tick()
        self.assertIn("; continue.", text)

    def test_a_far_wait_keeps_its_row_and_gets_no_ping(self):
        for quiet in (1, 20, 55, 56, 57, 58, 300):
            self.log_is(request(quiet), status("active", 0), written=0)
            until = (cachewarmer.local_now() + timedelta(days=5)).isoformat()
            self.ran("wait", "--until", until, "--for", "the job")
            self.last_ping(quiet + 56, since=quiet, goal=None)
            row = self.row()
            self.assertEqual((row["reason"], row["state"], row["parked_why"]), ("far wait", "parked", "far wait"))
            self.assertEqual(self.tick(), [], quiet)

    def test_the_words_after_a_compaction_go_alone_and_no_ping_behind_them(self):
        for quiet in (1, 55):
            (self.home / "state.json").unlink(missing_ok=True)
            self.log_is(request(quiet, BIG), *BREAKS["compaction"](quiet), written=quiet)
            self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
            self.assertEqual(self.row()["reason"], "cold")
            self.assertEqual((self.tick(), self.tick()), ([SAID], []), quiet)
        (self.home / "state.json").unlink()
        self.log_is(request(70, BIG), *BREAKS["compaction"](5), written=5)          # it had lapsed by the clock
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.assertEqual(self.tick(), [])

    def test_a_restarted_lead_hears_no_size_of_its_own_until_it_has_run(self):
        self.log_is(request(7, BIG), status("active", 6), written=6)
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.assertEqual(self.tick(), [])
        self.log_is(request(7, BIG), status("active", 6), request(1, BIG), written=1)
        [text] = self.tick()
        self.assertEqual(text.split("\n")[0], cachewarmer.COMPACT_SIGNAL)


class LastRequest(Case):
    def test_it_is_found_behind_a_line_longer_than_the_tail(self):
        long = line("message", 3, message={"role": "toolResult", "content": [{"type": "text", "text": "x" * 5 * 1024 * 1024}]})
        for written in (0, 56, 500):
            (self.home / "pings.json").unlink(missing_ok=True)
            self.log_is(request(56), long, written=written)
            self.assertEqual(self.listed_as()[2], 56)
            self.assertEqual(len(self.tick()), 1)

    def test_a_ping_whose_request_failed_is_sent_again_by_the_15_minute_check(self):
        self.minute_pings.return_value = False
        self.log_is(request(40), written=40)
        self.assertEqual(len(self.tick(short=False)), 1)
        self.last_ping(15, since=55, goal=None)
        self.log_is(request(55), failed(14.9), written=14.9)
        self.assertEqual(len(self.tick(short=False)), 1)
        self.last_ping(15, since=55, goal=None)
        self.log_is(request(55), written=55)                 # it never arrived: the same
        self.assertEqual(len(self.tick(short=False)), 1)

    def test_without_a_request_that_used_the_cache_the_lists_time_stays(self):
        bare = {"input": SMALL, "cacheRead": 0, "cacheWrite": 0}
        for lines, idle in (([], 30), ([request(80, **bare)], 80), ([failed(80)], 30), ([status("active", 80)], 30)):
            self.log_is(*lines, written=30)                  # its last use is its last answered request all the same
            self.assertEqual(self.listed_as()[2], idle, lines)
            self.assertNotEqual(self.row()["reason"], "cold")
        self.sessions({**test_cli.row("quiet", 30), "sessionFile": str(self.folder / "none.jsonl")})
        self.assertEqual(self.listed_as()[2], 30)

    def test_another_provider_has_its_last_request_too(self):
        for minute in self.each_check():
            one = json.loads(request(80))
            one["message"]["provider"] = "openai-codex"
            self.log_is(json.dumps(one), failed(5), written=5)
            self.assertEqual(self.listed_as(), ("cold", None, 80))
            self.assertEqual(self.tick(short=minute), [])

    def test_a_request_that_reports_no_cache_ends_cold_and_starts_the_age_anew(self):
        """As the first reply after a lapse or a break is on a provider that reports no cache writes."""
        def gpt(minutes, **usage):
            one = json.loads(request(minutes, model="gpt-5.5", **{"input": SMALL, "cacheRead": 0, "cacheWrite": 0, **usage}))
            one["message"]["provider"] = "openai-codex"
            return one
        cached = json.dumps(gpt(180, input=2000, cacheRead=48_000))
        begun = {"lapse": [cached], "restart": [cached, status("active", 150)], "compaction": [cached, *BREAKS["compaction"](150)],
                 "model": [request(180), model("gpt-5.5", 150)]}
        for minute in self.each_check():
            quiet = 56 if minute else 40
            for name, lines in begun.items():
                with self.subTest(name):
                    (self.home / "pings.json").unlink(missing_ok=True)
                    self.log_is(*lines, json.dumps(gpt(2)), written=2)
                    reason, when, idle = self.listed_as()
                    self.assertEqual((reason, idle), (None, 2))
                    self.assertIsNotNone(when)
                    self.log_is(*lines, json.dumps(gpt(quiet)), failed(5), written=5)
                    self.assertEqual(self.listed_as()[2], quiet)
                    self.assertEqual(len(self.tick(short=minute)), 1)
                    (self.home / "pings.json").unlink()
                    broke_off = gpt(4)
                    broke_off["message"]["stopReason"] = "error"         # it counted its prompt, and failed all the same
                    self.log_is(*lines, json.dumps(broke_off), written=4)
                    self.assertEqual(self.listed_as(), ("cold", None, 180))
                    self.log_is(*lines, json.dumps(gpt(quiet)), status("active", 1), written=1)
                    self.assertEqual(self.listed_as(), ("cold", None, quiet))

    def test_a_provider_that_reports_no_cache_is_pinged_until_its_limit(self):
        clock = [cachewarmer.local_now()]
        path, sent = self.folder / "quiet.jsonl", []
        path.write_text("", encoding="utf-8")

        def answered(*before):
            one = json.loads(request(0, input=SMALL, cacheRead=0, cacheWrite=0))
            one["message"].update(provider="openai-codex", timestamp=int(clock[0].timestamp() * 1000))
            one["timestamp"] = clock[0].isoformat()
            with path.open("a", encoding="utf-8") as handle:
                handle.write("".join(text + "\n" for text in (*before, json.dumps(one))))
            self.sessions({**test_cli.row("quiet", 0), "modified": clock[0].isoformat(), "sessionFile": str(path)})
        with mock.patch.object(cachewarmer, "local_now", lambda: clock[0]):
            answered()
            for _ in range(24):
                clock[0] += timedelta(minutes=56)
                if said := self.tick():
                    sent.append(clock[0])
                    asked = {"type": "custom_message", "customType": "agent_message", "timestamp": clock[0].isoformat(),
                             "details": {"message": said[0]}}
                    clock[0] += timedelta(seconds=4)
                    answered(json.dumps(asked))
            self.assertEqual(len(sent), 21)
            self.assertEqual(self.row()["reason"], "over limit")


if __name__ == "__main__":
    unittest.main()
