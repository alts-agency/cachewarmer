"""Kept warm only while it pays: the limit from a session's own prices, the daily line, when the present turn of a
session was opened, and T3 workers left alone."""
import contextlib
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import test_breaks
import test_register
import test_short
import cachewarmer
import test_last_use
import tray

agent, typed, worked, ping, request = (test_last_use.agent, test_last_use.typed, test_last_use.worked,
                                         test_breaks.ping, test_breaks.request)
READ = 0.25                      # Fable's price of a cache read per million, as prime-agent logs it


def custom(kind, minutes):
    return test_breaks.line("custom_message", minutes, customType=kind, content="x", details={"message": "x"})


def broken_off(minutes, *before):
    """A reply the owner stopped while it was calling a tool."""
    one = json.loads(worked(minutes))
    one["message"].update(stopReason="aborted", content=[*before, *one["message"]["content"]])
    return json.dumps(one)


def result(minutes, size):
    return test_breaks.line("message", minutes, message={"role": "toolResult", "content": [{"type": "text", "text": "x" * size}]})


class Case(test_register.Case):
    @contextlib.contextmanager
    def at_home(self):
        """cachewarmer in this process, on this test's own folder and stand-in prime-agent."""
        env = {"CACHEWARMER_PRIME": str(test_register.test_cli.ROOT / "tests/fake_prime.py"),
               "FAKE_DIR": str(self.folder)}
        with mock.patch.dict(os.environ, env), mock.patch.object(cachewarmer, "HOME", self.home):
            yield


class BreakEven(Case):
    def priced(self, price, idle=3.5, **more):
        return self.logged_lines("quiet", idle, test_short.reply(idle, price, read_price=READ, **more))

    def logged_lines(self, name, minutes, *lines):
        path = self.folder / f"{name}.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {**test_register.test_cli.row(name, minutes), "sessionFile": str(path)}

    def limit(self, state=None):
        """How long after its own last activity the one running session is still pinged, in minutes."""
        with self.at_home():
            session = cachewarmer.list_sessions()[0][0]
        return round(cachewarmer.limit_of(session, state or cachewarmer.default_state()).total_seconds() / 60)

    def hours(self, limit_hours):
        state = cachewarmer.default_state()
        state["settings"]["limit_hours"] = limit_hours
        return state

    def test_1_hour_pays_for_79_pings_of_45_minutes(self):
        self.sessions(self.priced(test_short.LONG, 39))
        self.assertEqual(self.limit(self.hours(72)), 79 * 45)        # about 60 h, under a safety cap of 72

    def test_a_ping_with_its_reply_in_the_log_is_counted_whole(self):
        """A real ping also writes its own few hundred tokens and an answer: it costs more than a read of the context."""
        ping = {"type": "custom_message", "customType": "agent_message", "timestamp": datetime.now(timezone.utc).isoformat(),
                "details": {"message": cachewarmer.PING_TEXT.replace("{time}", "3:05pm")}}
        before = test_short.reply(41, test_short.LONG, read_price=READ)
        answer = test_short.reply(39, test_short.LONG, write=300, read=300_000, read_price=READ, output=20)
        self.sessions(self.logged_lines("quiet", 39, before))
        without = self.limit(self.hours(72))
        self.sessions(self.logged_lines("quiet", 39, before, json.dumps(ping), answer))
        with_ping = self.limit(self.hours(72))
        write, read = test_short.LONG / 1e6, READ / 1e6
        billed = 2e-05 + 300 * write + 300_000 * read + 20 * 5 / 1e6
        pings = (write - read) * (2 + 300_000 + 300) / billed
        self.assertEqual(without, 79 * 45)
        self.assertEqual(with_ping, round(45 * pings))
        self.assertLess(with_ping, without)

    def test_a_ping_worded_by_the_ping_text_setting_is_counted_whole(self):
        """Eve's own `ping_text` does not hold our phrase: the one test the measurement uses finds the ping all the same."""
        words = "CacheWarmer (Eve 2 Dec): keeps the prompt cache warm and catches stalled work. It is {time}."
        ping = {"type": "custom_message", "customType": "agent_message", "timestamp": datetime.now(timezone.utc).isoformat(),
                "details": {"message": words.replace("{time}", "3:05pm")}}
        self.assertNotIn(cachewarmer.PINGS_ONLY, words)
        before = test_short.reply(41, test_short.LONG, read_price=READ)
        answer = test_short.reply(39, test_short.LONG, write=300, read=300_000, read_price=READ, output=20)
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "state.json").write_text(json.dumps({"settings": {"ping_text": words}}), encoding="utf-8")
        self.sessions(self.logged_lines("quiet", 39, before, json.dumps(ping), answer))
        write, read = test_short.LONG / 1e6, READ / 1e6
        billed = 2e-05 + 300 * write + 300_000 * read + 20 * 5 / 1e6
        self.assertEqual(self.limit(self.hours(72)), round(45 * (write - read) * (2 + 300_000 + 300) / billed))

    def test_a_ping_message_without_a_reply_yet_counts_as_before(self):
        ping = {"type": "custom_message", "customType": "agent_message", "timestamp": datetime.now(timezone.utc).isoformat(),
                "details": {"message": cachewarmer.PING_TEXT.replace("{time}", "3:05pm")}}
        self.sessions(self.logged_lines("quiet", 39, test_short.reply(41, test_short.LONG, read_price=READ),
                                        json.dumps(ping)))
        self.assertEqual(self.limit(self.hours(72)), 79 * 45)

    def test_on_the_5_minute_cache_it_is_the_5_minutes_of_the_cache_whatever_the_prices(self):
        for row in (self.priced(test_short.SHORT), self.logged("quiet", 3.5, price=test_short.SHORT)):
            self.sessions(row)
            self.assertEqual(self.limit(self.hours(72)), 5)

    def test_the_limit_you_set_stays_the_cap(self):
        self.sessions(self.priced(test_short.LONG, 39))
        self.assertEqual(self.limit(self.hours(30)), 30 * 60)

    def test_the_safety_cap_is_24_hours(self):
        self.sessions(self.priced(80.0, 39))                         # dear writes: 319 pings, 239 h
        self.assertEqual(self.limit(), 24 * 60)

    def test_with_no_prices_the_limits_are_as_before(self):
        self.sessions(self.logged("quiet", 39))                      # no read price
        self.assertEqual(self.limit(), 20 * 60)
        self.sessions(test_register.test_cli.row("quiet", 39))      # no log at all
        self.assertEqual(self.limit(), 20 * 60)

    def test_a_read_as_dear_as_a_write_says_nothing(self):
        self.sessions(self.logged_lines("quiet", 39, test_short.reply(39, test_short.LONG, read_price=test_short.LONG)))
        self.assertEqual(self.limit(), 20 * 60)

    def test_the_read_price_may_come_from_a_newer_reply(self):
        self.sessions(self.logged_lines("quiet", 39, test_short.reply(45, test_short.LONG, read=0),
                                        test_short.reply(39, write=0, read_price=READ)))
        self.assertEqual(self.limit(self.hours(72)), 79 * 45)

    def test_prices_of_the_other_cache_than_the_declared_one_are_not_used(self):
        for price, declared, limit in ((test_short.LONG, "5m", 5), (test_short.SHORT, "1h", 20 * 60)):
            self.sessions(self.priced(price, 39))
            self.save(registered={"durable-quiet": {"purpose": "p", "when_idle": "warm", "cache": declared,
                                                    "at": test_register.ago(1)}})
            self.assertEqual(self.limit(), limit, declared)

    def test_the_real_spacing_of_its_pings_counts(self):
        self.sessions(self.priced(test_short.LONG, 39))
        now = datetime.now(timezone.utc)
        self.home.mkdir(parents=True)
        (self.home / "pings.json").write_text(json.dumps({"durable-quiet": {
            "at": now.isoformat(), "since": now.isoformat(), "every": 50}}), encoding="utf-8")
        self.assertEqual(self.limit(self.hours(72)), 79 * 50)

    def test_a_spacing_shorter_than_the_ping_delay_is_not_believed(self):
        self.sessions(self.priced(test_short.LONG, 39))
        self.home.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc).isoformat()                 # a send that timed out and never landed
        (self.home / "pings.json").write_text(json.dumps({"durable-quiet": {"at": now, "since": now, "every": 15}}))
        self.assertEqual(self.limit(self.hours(72)), 79 * 45)

    def test_the_second_ping_of_a_stretch_notes_the_spacing_and_a_new_stretch_keeps_it(self):
        pings, since = {}, cachewarmer.local_now() - timedelta(hours=2)
        first = cachewarmer.local_now()
        with self.at_home():
            cachewarmer.remember(pings, "a", first, since)
            self.assertNotIn("every", pings["a"])
            cachewarmer.remember(pings, "a", first + timedelta(minutes=45), since)
            self.assertEqual(pings["a"]["every"], 45)
            cachewarmer.remember(pings, "a", first + timedelta(hours=9), since + timedelta(hours=8))
        self.assertEqual(pings["a"]["every"], 45)

    def test_past_what_pays_it_is_over_limit_and_not_pinged(self):
        self.home.mkdir(parents=True)
        (self.home / "state.json").write_text('{"settings": {"limit_hours": 72}}', encoding="utf-8")
        for idle in (79 * 45 - 5, 79 * 45 + 5):
            now = datetime.now(timezone.utc)
            ping = {"type": "custom_message", "customType": "agent_message", "timestamp": (now - timedelta(minutes=40.1)).isoformat(),
                    "details": {"message": cachewarmer.PING_TEXT}}
            self.sessions(self.logged_lines("quiet", 40, test_short.reply(idle, test_short.LONG, read_price=READ), json.dumps(ping),
                                            test_short.reply(40, test_short.LONG, write=0, read_price=READ)))
            (self.home / "pings.json").write_text(json.dumps({"durable-quiet": {
                "at": (now - timedelta(minutes=40.1)).isoformat(),
                "since": (now - timedelta(minutes=idle)).isoformat()}}), encoding="utf-8")
            self.run_cli("check")
            self.assertEqual(len(self.sent()), 1, idle)
        self.assertEqual(self.row()["reason"], "over limit")


class T3Worker(Case):
    FIRST = "<t3_code_instructions>\nSECRET RULES\n</t3_code_instructions>\nSECRET TASK"

    def setUp(self):
        super().setUp()
        self.sessions({**self.logged("quiet", 39), "firstMessage": self.FIRST})

    def test_an_unregistered_one_is_not_pinged_and_says_so(self):
        self.run_cli("check")
        self.assertEqual(self.sent(), [])
        self.assertIn("skipped T3 worker 1", self.log())
        self.assertNotIn("SECRET", self.log())
        row = self.row()
        self.assertEqual((row["purpose"], row["reason"], row["warm"], row["registered"], row["next_ping"]),
                         ("T3 worker", "T3 worker", False, False, None))
        done = self.run_cli("list", "--json")
        self.assertNotIn("SECRET", done.stdout)

    def test_registering_does_not_warm_it(self):
        self.register()                                              # --when-idle warm
        self.run_cli("check")
        self.assertEqual(self.sent(), [])
        row = self.row()
        self.assertEqual((row["purpose"], row["registered"], row["reason"], row["warm"]),
                         ("lead of proj", True, "T3 worker", False))

    def test_the_owner_switching_it_on_warms_it(self):
        self.run_cli("set", "durable-quiet", "on", "--by", "Eve")
        self.run_cli("check")
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual((self.row()["warm"], self.row()["purpose"]), (True, None))

    def test_a_set_on_by_anyone_else_does_not(self):
        self.run_cli("set", "durable-quiet", "on")
        self.run_cli("check")
        self.assertEqual(self.sent(), [])

    def test_a_first_message_that_only_mentions_the_tag_is_no_worker(self):
        for first in ("read <t3_code_instructions>", None, ["<t3_code_instructions>"]):
            self.sessions({**self.logged("quiet", 39), "firstMessage": first})
            self.assertTrue(self.row()["warm"], first)


class Daily(Case):
    """The daily line, from the steps of a session with 400k tokens of context on the 1-hour cache."""
    day = datetime.now().astimezone().date() - timedelta(days=1)

    def at(self, hour, minute=0, days=0):
        day = self.day + timedelta(days=days)
        return datetime(day.year, day.month, day.day, hour, minute).astimezone()

    def story(self, pings, turns=(), ping_usd=0.10):
        """The day's steps, as the measurement keeps them: own turns and pings. `ping_usd`: what each ping was billed; None: no steps."""
        self.home.mkdir(parents=True, exist_ok=True)
        steps = [{"id": "durable-x", "at": when.isoformat(), "kind": kind, "context": 400000, "read": 400000, "written": 0, "out": 1,
                  "usd": usd, "cache": None, "turn": when.isoformat(), "read_price": READ / 1e6, "model": "opus",
                  "write_price": 20 / 1e6, "opened": opened, "asked_at": when.isoformat()}
                 for times, kind, usd, opened in ((turns, "work", 5.0, "real"), (pings, "ping", ping_usd, "ping")) for when in times]
        for step in steps if ping_usd is not None else ():
            file = self.home / "daily" / f"{step['at'][:10]}.steps.jsonl"
            file.parent.mkdir(parents=True, exist_ok=True)
            with file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(step) + "\n")
        (self.home / "daily.json").write_text(json.dumps({"sessions": {"durable-x": {
            "file": None, "pings": [when.isoformat() for when in pings]}}}), encoding="utf-8")
        self.sessions()

    def line(self):
        done = self.run_cli("check")
        self.assertEqual(done.returncode, 0, done.stderr)
        return [line.split(" ", 2)[2] for line in self.log().splitlines() if " daily " in line]

    def pinged_twice(self, back):
        """Own turn at 10:00, pings at 10:45 and 11:30, the next own turn at `back`."""
        self.story([self.at(10, 45), self.at(11, 30)], [self.at(10), back])

    def test_the_first_check_of_a_day_says_once_what_yesterdays_pings_saved(self):
        self.pinged_twice(self.at(12))
        wanted = [f"daily {self.day}: pings 2, their cache cost $0.20; warming saved $7.70"]
        self.assertEqual(self.line(), wanted)
        self.assertEqual(self.line(), wanted)

    def test_a_turn_within_the_hour_saved_nothing(self):
        self.story([self.at(10, 45)], [self.at(10), self.at(10, 55)])
        self.assertEqual(self.line(), [f"daily {self.day}: pings 1, their cache cost $0.10; warming saved -$0.10"])

    def test_a_return_counts_on_the_day_of_the_turn_and_a_ping_on_its_own(self):
        self.story([self.at(23, 45, days=-1)], [self.at(23, days=-1), self.at(0, 30)])
        self.noted(reported=str(self.day))                           # the day before had its own line
        self.assertEqual(self.line(), [f"daily {self.day}: pings 0, their cache cost $0.00; warming saved $7.80"])

    def test_a_day_with_no_steps_file_says_the_cost_is_not_measured_and_no_number(self):
        self.story([self.at(10, 45), self.at(11, 30)], ping_usd=None)
        self.assertEqual(self.line(), [f"daily {self.day}: pings 2, their cache cost not measured"])

    def test_the_check_measures_before_it_says_the_day(self):
        calls = []
        with mock.patch.object(cachewarmer, "daily_line", lambda now: calls.append("daily")), \
                mock.patch.object(cachewarmer, "measure", lambda *args: calls.append("measure")):
            cachewarmer.after_check(cachewarmer.load_state(), [], cachewarmer.local_now(), False)
        self.assertEqual(calls, ["measure", "daily"])

    def test_a_day_with_nothing_to_say_has_no_line_and_a_dry_run_writes_none(self):
        self.pinged_twice(self.at(12))
        self.run_cli("check", "--dry-run")
        self.assertNotIn("reported", (self.home / "daily.json").read_text())
        (self.home / "daily" / f"{self.day}.steps.jsonl").unlink()
        self.story([])
        self.assertEqual(self.line(), [])

    def away(self, *days, reported=None, unmeasured=()):
        """Pings at 10:45 and 11:30 of each day so many days ago, after an own turn at 10:00 and with the next at 12:00.
        `reported`: how many days ago the lines were last said, or what stands there in its place."""
        def on(day, *times):
            return [self.at(hour, minute, days=1 - day) for hour, minute in times]
        self.story([at for day in days for at in on(day, (10, 45), (11, 30))],
                   [at for day in days for at in on(day, (10, 0), (12, 0))])
        for day in unmeasured:
            (self.home / "daily" / f"{self.date(day)}.steps.jsonl").unlink()
        if reported is not None:
            self.noted(reported=self.date(reported) if type(reported) is int else reported)
        (self.home / "state").mkdir(exist_ok=True)               # measuring for long: each of these days gets its file
        (self.home / "state/since.json").write_text(json.dumps({"date": self.date(50)}), encoding="utf-8")

    def noted(self, **more):
        path = self.home / "daily.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **more}), encoding="utf-8")

    def date(self, days_ago):
        return (self.day + timedelta(days=1 - days_ago)).isoformat()

    def says(self, *days, pings=2):
        return [f"daily {self.date(day)}: pings {pings}, their cache cost $0.20; warming saved $7.70" for day in days]

    def test_each_day_since_the_last_one_said_gets_its_line_oldest_first_and_once(self):
        self.away(4, 3, 2, 1, reported=3)
        self.assertEqual(self.line(), self.says(3, 2, 1))
        files = {path.name: path.read_bytes() for path in (self.home / "daily").iterdir()}
        self.assertEqual(self.line(), self.says(3, 2, 1))
        self.assertEqual({path.name: path.read_bytes() for path in (self.home / "daily").iterdir()}, files)
        for day in (3, 2, 1):
            total = json.loads(self.run_cli("daily", "--date", self.date(day), "--json").stdout)["total"]
            self.assertEqual((total["usd_equiv"]["ping"], total["saved"]), (0.2, 7.7))

    def test_a_day_in_between_has_no_line_with_nothing_to_say_and_says_when_it_was_not_measured(self):
        self.away(4, 2, 1, reported=4, unmeasured=[2])
        self.assertEqual(self.line(), [*self.says(4), f"daily {self.date(2)}: pings 2, their cache cost not measured", *self.says(1)])

    def test_no_more_than_seven_days_are_said_also_where_the_last_one_is_not_known(self):
        for reported in (10, None, "soon", 5, ["x"]):
            self.away(*range(9, 0, -1), reported=10)
            self.noted(reported=reported if type(reported) is not int else self.date(reported))
            (self.home / "cachewarmer.log").unlink(missing_ok=True)
            with self.subTest(reported=reported):
                self.assertEqual(self.line(), self.says(*range(5 if reported == 5 else 7, 0, -1)))
            for path in (self.home / "daily").iterdir():
                path.unlink()

    def test_the_oldest_day_is_counted_whole_also_after_a_ping_of_the_same_check(self):
        self.story([self.at(1, days=-6), self.at(23, 59, days=-7)])
        self.noted(reported=self.date(10))
        self.sessions(self.logged("quiet", 39))
        self.assertEqual(self.line(), [f"daily {self.date(7)}: pings 1, their cache cost $0.10; warming saved -$0.20"])
        self.assertEqual(len(self.sent()), 1)
        pings = [at for entry in json.loads((self.home / "daily.json").read_text())["sessions"].values() for at in entry["pings"]]
        self.assertEqual(len(pings), 2)                              # the one of 8 days ago is dropped

    def test_a_day_that_cannot_be_summed_does_not_keep_the_later_ones_from_being_said(self):
        self.away(3, 2, 1, reported=3)
        real = cachewarmer.load_steps

        def load_steps(date):
            if date == self.date(2):
                raise ValueError("odd")
            return real(date)
        with self.at_home(), mock.patch.object(cachewarmer, "load_steps", load_steps), \
                mock.patch.object(cachewarmer, "day_saved", lambda date: 7.7):
            cachewarmer.daily_line(cachewarmer.local_now())
        said = [line.split(" ", 2)[2] for line in self.log().splitlines()]
        self.assertEqual(said, [*self.says(3), "daily line failed: ValueError: odd", *self.says(1)])

    def test_a_last_day_said_that_is_still_to_come_says_nothing_and_is_set_right(self):
        self.away(2, 1, reported=-3)
        self.assertEqual(self.line(), [])
        self.assertEqual(json.loads((self.home / "daily.json").read_text())["reported"], self.date(0))

    def test_every_ping_sent_is_noted_with_the_sessions_log(self):
        self.sessions(self.logged("quiet", 39))
        self.run_cli("check")
        noted = json.loads((self.home / "daily.json").read_text())["sessions"]["durable-quiet"]
        self.assertEqual((noted["file"], len(noted["pings"])), (str(self.folder / "quiet.jsonl"), 1))

    def refusing(self, name):
        real = type(self.home).read_text

        def read_text(path, *args, **kwargs):
            if path.name == name:
                raise PermissionError("held by another program")
            return real(path, *args, **kwargs)
        return mock.patch.object(type(self.home), "read_text", read_text)

    def test_a_refused_read_leaves_the_pings_that_are_there(self):
        self.story([self.at(10, 45)])
        kept = (self.home / "daily.json").read_text()
        session = {"sessionId": "new", "file": "x"}
        with self.at_home(), self.refusing("daily.json"), self.assertRaises(PermissionError):
            cachewarmer.note_ping(session, cachewarmer.local_now())
        self.assertEqual((self.home / "daily.json").read_text(), kept)

    def test_a_refused_read_leaves_the_days_line_to_the_next_check(self):
        self.pinged_twice(self.at(12))
        with self.at_home():
            with self.refusing("daily.json"), self.assertRaises(PermissionError):
                cachewarmer.daily_line(cachewarmer.local_now())
            self.assertNotIn("reported", (self.home / "daily.json").read_text())
            cachewarmer.daily_line(cachewarmer.local_now())
        self.assertIn(f"daily {self.day}: pings 2", self.log())

    def test_a_damaged_file_stops_neither_the_ping_nor_the_check(self):
        self.home.mkdir(parents=True)
        for text in ("{cut", '{"sessions": {"a": 3, "b": {"pings": ["x"]}}}', "[]"):
            self.sessions(self.logged("quiet", 39))
            (self.home / "daily.json").write_text(text)
            (self.home / "pings.json").unlink(missing_ok=True)
            self.assertEqual(self.run_cli("check").returncode, 0, text)
        self.assertEqual(len(self.sent()), 3)


class TurnTime(test_breaks.Case):
    """When the present turn was opened, by the session's log: `busy_min`, and what the row makes of it."""

    def busy_with(self, *lines, activity="working", **more):
        self.log_is(*lines, activity=activity, **more)
        return self.row()["busy_min"]

    def drawn(self, now=None):
        now = now or cachewarmer.local_now()
        row = tray.drawn(self.row(), "laptop", now, None, False, True)
        return row["next"], [part["text"] for part in row["say"]]

    def test_twelve_turns_in_4_hours_count_from_the_last_whatever_an_old_file_says(self):
        turns = [one for at in range(240, 4, -20) for one in (typed(at), worked(at - 1), request(at - 2))]
        first = (cachewarmer.local_now() - timedelta(minutes=240)).isoformat()
        (self.home / "busy.json").write_text(json.dumps({test_breaks.ME: first}), encoding="utf-8")
        self.assertEqual(self.busy_with(*turns, typed(4), worked(3)), 4)
        self.assertEqual(self.drawn(), ("busy", ["working"]))
        self.assertEqual(cachewarmer.check(), 0)
        self.assertEqual(json.loads((self.home / "busy.json").read_text(encoding="utf-8")), {test_breaks.ME: first})
        self.assertEqual(self.row()["busy_min"], 4)

    def test_one_long_turn_is_read_back_past_the_tail_at_the_first_look(self):
        """Also where a message came into it: an agent's, a ping of ours, the owner's, the harness's own."""
        steps = [one for at in range(240, 0, -40) for one in (worked(at), result(at - 1, 1024 * 1024))]
        into = {"nothing": [], "an agent": [agent(100, "the worker is done")], "a ping": [ping(100)],
                "the owner": [typed(100)], "a heartbeat": [custom("heartbeat_prompt", 100)],
                "a restart of the turn's request": [test_breaks.failed(100)]}
        for name, lines in into.items():
            with self.subTest(name):
                log = [request(300), typed(245), *steps[:8], *lines, *steps[8:], worked(1)]
                self.assertEqual(self.busy_with(*log), 245)
                self.assertGreater((self.folder / "quiet.jsonl").stat().st_size, cachewarmer.LOG_TAIL)
        now = cachewarmer.local_now()
        since = tray.since_text(now - timedelta(minutes=self.row()["busy_min"]), now)
        self.assertEqual(self.drawn(now), ("busy 4 h", [f"in one turn since {since}"]))
        self.assertFalse((self.home / "busy.json").exists())
        self.assertEqual(cachewarmer.check(), 0)
        self.assertFalse((self.home / "busy.json").exists())
        [kept] = json.loads((self.home / "state/current.json").read_text(encoding="utf-8"))["leads"]
        self.assertEqual(kept["busy_min"], 245)

    def test_any_message_opens_a_turn_and_bookkeeping_none(self):
        for kind in ("agent_message", "async_bash_completion", "heartbeat_prompt", "goal_context", "something_new"):
            for before in (request(30), test_breaks.failed(30)):
                with self.subTest(kind):
                    self.assertEqual(self.busy_with(typed(40), before, custom(kind, 5), worked(4)), 5)
        for kind in cachewarmer.BOOKKEEPING:
            if kind != "goal_context":
                with self.subTest(kind):
                    self.assertIsNone(self.busy_with(typed(40), request(30), custom(kind, 5), worked(4)))
                    self.assertEqual(self.busy_with(request(50), typed(40), worked(30), custom(kind, 5), worked(4)), 40)

    def both(self, *lines):
        """Whether a turn runs by this log: by what the row goes by, and by what the last look before a send goes by."""
        self.log_is(*lines, activity="working")
        path = self.folder / "quiet.jsonl"
        return cachewarmer.turn_opened(path) is not None, cachewarmer.turn_at(path, cachewarmer.local_now())[0]

    def test_the_row_and_the_look_before_a_send_agree_on_whether_a_turn_runs(self):
        for kind in ("agent_message", "async_bash_completion", "heartbeat_prompt", "goal_context", "something_new",
                     *cachewarmer.BOOKKEEPING):
            opens = kind == "goal_context" or kind not in cachewarmer.BOOKKEEPING
            with self.subTest(kind):
                self.assertEqual(self.both(typed(40), request(30), custom(kind, 5)), (opens, opens))
                self.assertEqual(self.both(typed(40), worked(30), custom(kind, 5)), (True, True))
                self.assertEqual(self.both(typed(40), worked(30), test_breaks.status("active", 20), custom(kind, 5)), (opens, opens))
                self.assertEqual(self.both(typed(40), request(30), custom(kind, 5), request(4)), (False, False))
        path = self.folder / "quiet.jsonl"
        self.log_is(typed(40), test_breaks.failed(30), custom("something_new", 5))       # that request was the end of its turn
        self.assertIs(cachewarmer.turn_at(path, cachewarmer.moment(test_breaks.ago(20)))[0], False)

    def test_a_restart_ends_the_turn_for_both_whatever_result_its_call_got(self):
        broken = [request(50), typed(40), worked(30), test_breaks.status("active", 20)]
        for more in ([], [result(19, 9)], [custom("session_renamed", 19)]):
            self.assertEqual(self.both(*broken, *more), (False, False))
        self.assertEqual(self.both(*broken, typed(5)), (True, True))
        self.assertEqual(self.both(typed(40), worked(30), result(29, 9)), (True, True))
        self.assertEqual(self.both(typed(40), broken_off(30), result(29, 9)), (False, False))

    def test_a_worker_that_was_started_again_has_left_its_turn(self):
        broken = [request(300), typed(245), worked(240), test_breaks.status("active", 20)]
        self.assertEqual(self.busy_with(*broken, typed(5), worked(4)), 5)
        self.assertIsNone(self.busy_with(*broken))
        self.assertEqual(self.busy_with(*broken[:3], test_breaks.status("archived", 20), typed(5), worked(4)), 245)

    def test_a_turn_broken_off_in_a_tool_call_has_ended(self):
        cut = [request(310), typed(300), worked(290), broken_off(280)]
        self.assertEqual(self.busy_with(*cut, activity="idle"), None)
        self.assertEqual(cachewarmer.check(), 0)
        self.assertEqual(self.busy_with(*cut, typed(5), worked(4)), 5)
        self.assertEqual(self.drawn(), ("busy", ["working"]))
        self.assertEqual(self.busy_with(*cut, typed(5), *[worked(4 - at / 10) for at in range(9)]), 5)
        self.assertIsNone(self.busy_with(*cut))                      # only a background command runs

    def test_every_reader_of_turns_has_it_ended(self):
        path, now = self.folder / "quiet.jsonl", cachewarmer.local_now()
        words = {"type": "text", "text": "I run the tests now."}
        self.log_is(request(310), typed(300), worked(290), broken_off(280, words))
        self.assertIs(cachewarmer.turn_at(path, now)[0], False)
        # a ping after it opens a turn of its own, which is no use
        self.log_is(request(310), typed(300), worked(290), broken_off(280), ping(60), request(59.9), written=59)
        self.assertEqual(self.row()["idle_min"], 280)
        # the measurement: the next message opens a new turn
        mark, patterns = {}, cachewarmer.patterns_of(cachewarmer.default_state()["settings"])
        for one in (typed(300), worked(290), broken_off(280), typed(5)):
            cachewarmer.measure_line("", json.loads(one), mark, patterns)
        self.assertEqual(round((now - cachewarmer.moment(mark["turn"])).total_seconds() / 60), 5)
        # its words are no answer to a goal ping
        path.write_text(broken_off(3, words) + "\n", encoding="utf-8")
        goal = {"since": test_breaks.ago(60), "last_ping_at": test_breaks.ago(5)}
        heard = cachewarmer.heard(goal, path, [], False, "Eve")
        self.assertEqual((heard.get("count"), heard.get("last_reply"), heard.get("answered")), (None, None, None))

    def test_no_turn_under_way_is_null(self):
        self.assertIsNone(self.busy_with(typed(245), worked(240), request(200), activity="idle", isBashRunning=True))
        self.assertEqual(self.drawn(), ("busy", ["working"]))
        self.assertIsNone(self.busy_with(request(300), typed(245), worked(4), activity="idle"))
        for lines in ([], ["not json", "[]", '{"type": "message"}'], [worked(4)],
                      ['{"type": "message", "timestamp": "never", "message": {"role": "user", "content": "x"}}']):
            self.assertIsNone(self.busy_with(*lines), lines)
        for file in ({}, {"sessionFile": None}, {"sessionFile": str(self.folder / "none.jsonl")}, {"sessionFile": str(self.folder)}):
            self.sessions({**test_register.test_cli.row("quiet", 1, "working"), **file})
            self.assertIsNone(self.row()["busy_min"], file)

    def test_a_first_turn_and_a_message_stamped_a_moment_ahead(self):
        self.assertEqual(self.busy_with(typed(200), worked(4)), 200)
        self.assertEqual(self.busy_with(request(9), typed(-0.5)), 0)


OPUS, SONNET = test_breaks.OPUS, test_breaks.SONNET
PLAIN = {OPUS: 55 * (8 - 0.2) / 0.2, SONNET: 55 * (4 - 0.2) / 0.2}        # minutes: 35 h 45 min, 17 h 25 min
LONG_LINE = test_breaks.line("message", 58, message={"role": "toolResult", "content": [
    {"type": "text", "text": "x" * (cachewarmer.LOG_TAIL + 1000)}]})


class PriceOfAPing(test_breaks.Case):
    """How long warming pays goes by a ping that read the cache on the model of the newest write, not by one that wrote it
    again or was answered on another model."""

    def reply(self, minutes, read, write, model=OPUS, output=20, tool=False):
        entry = json.loads(test_short.reply(minutes, {OPUS: 8.0, SONNET: 4.0}[model], write, read, read_price=0.2, output=output))
        entry["timestamp"] = test_breaks.ago(minutes)
        entry["message"]["usage"]["cost"]["input"] = {OPUS: 8, SONNET: 4}[model] / 1e6       # two tokens, at half the write's price
        entry["message"].update(model=model, content=[{"type": "text", "text": "CacheWarmed"}] + (
            [{"type": "toolCall", "id": "1", "name": "bash", "arguments": {"role": "user"}}] if tool else []))
        return json.dumps(entry)

    def ping(self, minutes, before=""):
        return test_breaks.line("custom_message", minutes, customType="agent_message", details={
            "message": before + cachewarmer.PING_TEXT.replace("{time}", "3:05pm")})

    def typed(self, minutes):
        return test_breaks.line("message", minutes, message={"role": "user", "content": [{"type": "text", "text": "go on"}]})

    def pays(self, *lines, quiet=56):
        """How many minutes warming pays by this log, whose last request is that old."""
        self.log_is(*lines, written=quiet)
        self.last_ping(60, since=30 * 60, goal=None)
        [session] = cachewarmer.list_sessions()[0]
        return session["pays"].total_seconds() / 60

    def by_ping(self, read, write, output, model=OPUS):
        dear = {OPUS: 8, SONNET: 4}[model]
        return 55 * (dear - 0.2) * (2 + read + write) / (dear + read * 0.2 + write * dear + output * 5)

    def test_after_a_ping_that_rebuilt_the_cache_a_used_session_is_kept_warm(self):
        for read, wrote in ((500, 80_000), (500, 20_000), (0, 80_000), (30_000, 30_000)):
            with self.subTest(wrote=wrote):
                before, after = [self.reply(180, 1000, wrote)], [self.typed(57), self.reply(56, read + wrote, 0)]
                without = self.pays(*before, *after)
                self.assertAlmostEqual(without, PLAIN[OPUS])
                bad = [self.ping(61), self.reply(60, read, wrote)]
                self.assertAlmostEqual(self.pays(*before, *bad, *after), without)
                self.log_is(*before, *bad, self.typed(3), self.reply(2, read + wrote, 0), written=2)
                row = self.row()
                self.assertIsNone(row["reason"])
                self.assertIsNotNone(row["next_ping"])
                self.assertNotIn("over limit", self.in_the_window() or "")
                self.log_is(*before, *bad, *after, written=56)
                self.assertEqual(len(self.tick()), 1)

    def test_a_good_ping_before_the_one_that_rebuilt_it_is_the_price(self):
        good = [self.reply(300, 0, 300_000), self.ping(200), self.reply(199, 300_000, 300, output=4000)]
        rebuilt = [self.ping(61), self.reply(60, 500, 300_000)]
        use = [self.typed(57), self.reply(56, 300_000, 0)]
        self.assertAlmostEqual(self.pays(*good, *rebuilt, *use), self.by_ping(300_000, 300, 4000))

    def test_a_ping_on_the_model_before_is_no_price_and_a_later_one_on_the_present_is(self):
        change = [self.reply(300, 0, 300_000), self.ping(200), self.reply(199, 300_000, 300),
                  self.typed(180), self.reply(179, 0, 300_000, SONNET), self.reply(178, 300_000, 0, SONNET)]
        self.assertAlmostEqual(self.pays(*change), PLAIN[SONNET])
        later = [self.ping(57), self.reply(56, 300_000, 300, SONNET)]
        self.assertAlmostEqual(self.pays(*change, *later), self.by_ping(300_000, 300, 20, SONNET))

    def test_signals_and_answers_that_called_a_tool_are_passed_over_whatever_they_hold(self):
        good = [self.reply(300, 0, 300_000), self.ping(200), self.reply(199, 300_000, 300)]
        for other in ([self.ping(57, f"CacheWarmer: handoff signal. {cachewarmer.ALTHOUGH} "), self.reply(56, 300_000, 300, output=4000)],
                      [self.ping(57), self.reply(56, 300_000, 300, output=4000, tool=True), self.reply(56, 300_000, 300, output=9000)]):
            self.assertAlmostEqual(self.pays(*good, *other), self.by_ping(300_000, 300, 20))

    def test_a_ping_and_the_newest_write_are_found_behind_the_tail(self):
        good = [self.reply(300, 0, 300_000), self.ping(200), self.reply(199, 300_000, 300)]
        use = self.reply(56, 300_000, 0)
        self.assertAlmostEqual(self.pays(*good, LONG_LINE, use), self.by_ping(300_000, 300, 20))
        self.assertAlmostEqual(self.pays(good[0], LONG_LINE, use), PLAIN[OPUS])
        self.assertEqual(self.row()["cache"], "1h")

    def test_the_answer_may_stand_in_the_part_after_its_ping(self):
        ping, *after = self.ping(200), self.reply(199, 300_000, 300), self.typed(57), self.reply(56, 300_000, 0)
        end = len("\n".join(after)) + 1
        for tail in (end - 1, end, end + 1, end + 40, end + len(ping), 300):
            with mock.patch.object(cachewarmer, "LOG_TAIL", tail):
                self.assertAlmostEqual(self.pays(self.reply(300, 0, 300_000), ping, *after), self.by_ping(300_000, 300, 20), msg=tail)

    def test_without_a_ping_of_ours_known_none_is_looked_for_behind_the_tail(self):
        self.pays(self.reply(300, 0, 300_000), LONG_LINE, self.reply(56, 300_000, 300))
        for known, parts in ((True, None), (False, 1)):
            if not known:
                (self.home / "pings.json").unlink()
            with mock.patch.object(cachewarmer, "ping_billed", return_value=None) as looked:
                cachewarmer.list_sessions()
            self.assertEqual(looked.call_args.args[-1], parts)


if __name__ == "__main__":
    unittest.main()
