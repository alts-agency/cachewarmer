"""What keeping a session warm saved, worked out by hand from made-up session logs: 100k of context, read $0.20 and
write $8.00 a million, a ping $0.02."""
import contextlib
import io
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
import test_measure  # noqa: E402
import test_tray  # noqa: E402
import tray  # noqa: E402
from test_measure import GOAL, ME, PING, WAKE, noon  # noqa: E402

SIGNAL = cachewarmer.HANDOFF_TEXTS["plan"].replace("{size}", "250k").replace("{program}", "C:/cachewarmer.py").replace("{owner}", "Eve")
STUCK = cachewarmer.HANDOFF_TEXTS["stuck"].replace("{owner}", "Eve")
COMPACTED = [cachewarmer.compacted_text({"handoff_file": file}) for file in ("", "docs/NOTES.md")]
TOLD = f"{SIGNAL} {cachewarmer.ALTHOUGH} {PING}"
OWN_GOAL = "On with {file} at {time}"
SAID = "On with C:/g.md at 3:05pm x"


class Case(test_measure.CompactionCase):
    def setUp(self):
        super().setUp()
        self.measuring_since()

    def at(self, hours, days_ago=1):
        """So many hours after 9:00 yesterday."""
        return noon(days_ago) + timedelta(hours=hours - 3)

    def reply(self, at, read=100_000, write=1000, usd=0.1, tool=False, short=False, model="opus"):
        line = json.loads(self.step("ok", tool=tool, at=at, read=read, write=write, usd=usd))
        cost = line["message"]["usage"]["cost"]
        cost.update(input=2 * 4e-6, cacheRead=read * 0.2e-6, cacheWrite=write * (5e-6 if short else 8e-6))
        line["message"]["model"] = model
        return json.dumps(line)

    def ping(self, at, **more):
        return "\n".join((self.agent(PING, at=at - timedelta(seconds=9)), self.reply(at, write=0, usd=0.02, **more)))

    def pings(self, count, start):
        """So many pings, 55 minutes apart, the first 55 minutes after `start`."""
        return [self.ping(start + timedelta(minutes=55 * number)) for number in range(1, count + 1)]

    def back(self, at, asked=None, **more):
        """Eve types and gets a reply."""
        return "\n".join((self.typed("go on", at=asked or at - timedelta(seconds=9)), self.reply(at, **more)))

    def fresh(self):
        for kept in (*(self.home / "daily").glob("*"), self.home / "state/offsets.json"):
            kept.unlink(missing_ok=True)

    def on(self, days_ago=1, key=ME):
        """What was saved on that day, by the function and, where the day has a file, by that too."""
        found, path = cachewarmer.saved_on(noon(days_ago).date().isoformat()), self.day(days_ago)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual({lead["id"]: lead["saved"] for lead in data["leads"]}, found)
            self.assertEqual(data["total"]["saved"], round(sum(found.values()), 2))
        return found.get(key, 0)

    def saved(self, *lines, days_ago=1):
        self.fresh()
        self.log_of("quiet", *lines)
        self.check()
        return self.on(days_ago)

    def daily(self, *more, days_ago=1):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--date", noon(days_ago).date().isoformat(), *more]), 0)
        return out.getvalue()

    @contextlib.contextmanager
    def clock(self, now):
        with mock.patch.object(cachewarmer, "local_now", lambda: now):
            yield


class ByHand(Case):
    def test_used_after_10_hours(self):
        self.assertEqual(self.saved(self.back(self.at(0)), *self.pings(10, self.at(0)), self.back(self.at(10))), 0.58)

    def test_used_after_72_hours(self):
        start = self.at(0, 4)
        self.assertEqual(self.saved(self.back(start), *self.pings(78, start), self.back(start + timedelta(hours=72))), -0.78)
        self.assertEqual([self.on(day) for day in (4, 3, 2)], [0, 0, 0])

    def test_39_pings_then_nothing_then_a_cold_return(self):
        start = self.at(0, 3)                                     # lapsed 36:45 after it, back after 48 hours
        self.saved(self.back(start), *self.pings(39, start), self.back(start + timedelta(hours=48), read=0, write=100_000))
        self.assertEqual([self.on(day) for day in (3, 2, 1)], [0, -0.78, 0])

    def test_10_pings_never_used(self):
        self.assertEqual(self.saved(self.back(self.at(0)), *self.pings(10, self.at(0))), -0.2)


class Rules(Case):
    def after(self, *lines, count=2, **more):
        """Used at 9:00, `count` pings, then these lines: the last ping of two is at 10:50, its cache lapses at 11:50."""
        return self.saved(self.back(self.at(0)), *self.pings(count, self.at(0)), *lines, **more)

    def test_a_return_within_the_hour_is_minus_the_ping(self):
        """By when the message came, not its reply."""
        self.assertEqual(self.after(self.back(self.at(0.95)), count=1), -0.02)
        self.assertEqual(self.after(self.back(self.at(1.2), asked=self.at(0.99)), count=1), -0.02)
        self.assertEqual(self.after(self.back(self.at(1.2), asked=self.at(1)), count=1), 0.76)

    def test_a_size_signal_between_is_passed_over(self):
        signal = self.agent(SIGNAL, at=self.at(1.9)), self.reply(self.at(1.92), tool=True, usd=5), self.reply(self.at(1.95), usd=5)
        self.assertEqual(self.after(*signal, self.back(self.at(2))), 0.74)
        self.assertEqual(self.after(*signal, self.back(self.at(2.9))), 0.74)          # the signal's replies renewed the cache
        self.assertEqual(self.after(*signal), -0.04)

    def test_a_signal_on_a_ping_that_is_worked_on_is_passed_over(self):
        told = self.agent(TOLD, at=self.at(1.9)), self.reply(self.at(1.92), tool=True, usd=5), self.reply(self.at(1.95), usd=5)
        self.assertEqual(self.after(*told, self.back(self.at(2))), 0.74)

    def test_a_real_message_into_a_turn_that_was_not_makes_it_real(self):
        lines = (self.agent(SIGNAL, at=self.at(1.9)), self.reply(self.at(1.92), tool=True),
                 self.typed("and this", at=self.at(1.93)), self.reply(self.at(1.95)))
        self.assertEqual(self.after(*lines), 0.74)
        self.assertEqual([step["opened"] for step in self.steps(1)], ["real", "ping", "ping", "ours", "real"])

    def test_a_signal_into_a_real_turn_leaves_it_real(self):
        self.assertEqual(self.after(self.typed("go", at=self.at(1.9)), self.agent(SIGNAL, at=self.at(1.91)), self.reply(self.at(1.92))), 0.74)

    def test_whatever_gives_work_is_real_behind_a_signal_too(self):
        for text in (GOAL, WAKE, "CacheWarmer: the file is there; continue.", f"{SIGNAL} {GOAL}", f"{SIGNAL} {WAKE}", "a worker's report"):
            self.assertEqual(self.after(self.agent(text, at=self.at(1.9)), self.reply(self.at(1.92))), 0.74, text)
        for kind in ("heartbeat_prompt", "async_bash_completion", "session_slash_command"):
            self.assertEqual(self.after(self.agent("beat", kind, at=self.at(1.9)), self.reply(self.at(1.92))), 0.74, kind)

    def test_the_words_of_the_setting_goal_text_are_real_and_words_of_ours_are_not(self):
        for settings, real in (({}, (GOAL,)), ({"goal_text": OWN_GOAL}, (SAID, GOAL))):
            self.settings(**settings)
            for text in real:
                for said in (text, f"{SIGNAL} {text}"):
                    self.assertEqual(self.after(self.agent(said, at=self.at(1.9)), self.reply(self.at(1.92))), 0.74, said)
            for text in (SIGNAL, *COMPACTED, STUCK):
                self.assertEqual(self.after(self.agent(text, at=self.at(1.9)), self.reply(self.at(1.92))), -0.04, text)
                self.assertEqual(self.steps(1)[-1]["opened"], "ours", text)

    def test_no_shipped_text_of_a_signal_or_a_cold_answer_is_real(self):
        settings = cachewarmer.default_state()["settings"]
        patterns, goal = cachewarmer.patterns_of(settings), cachewarmer.text_starts(settings["goal_text"])
        for name, text in {**cachewarmer.HANDOFF_TEXTS, **dict(zip(("compacted", "compacted, a file"), COMPACTED))}.items():
            text = text.replace("{size}", "250k").replace("{program}", "C:/cachewarmer.py").replace("{owner}", "Ann")
            self.assertEqual(cachewarmer.opener(cachewarmer.classify(text, *patterns), text, goal), "ours", name)

    def test_a_compaction_between_leaves_little_to_read(self):
        self.assertEqual(self.after(self.compaction(3.0, at=self.at(1.9)), self.back(self.at(2), read=10_000, write=5000)), 0.04)

    def test_a_return_on_the_next_day_counts_whole_on_it(self):
        start = self.at(10, 2)                                    # 19:00, 10 pings, back at 5:00
        self.assertEqual(self.saved(self.back(start), *self.pings(10, start), self.back(start + timedelta(hours=10))), 0.58)
        self.assertEqual(self.on(2), 0)

    def test_a_run_still_warm_is_not_counted(self):
        self.log_of("quiet", self.back(self.at(0)), *self.pings(2, self.at(0)))
        lapse = self.at(0) + timedelta(minutes=170)
        for now, usd in ((lapse - timedelta(minutes=1), 0), (lapse, -0.04)):
            with self.clock(now):
                self.check()
                self.assertEqual(self.on(0), usd)                 # that day is today by this clock

    def test_the_write_price_is_the_last_known_one_of_the_session_and_model(self):
        self.assertEqual(self.after(self.back(self.at(2), write=0)), 0.74)
        self.assertEqual(self.after(self.back(self.at(2), short=True)), 0.74)               # a 5-minute write does not say it
        self.assertEqual(self.after(self.back(self.at(2), write=0, model="sonnet")), -0.04)
        first = self.back(self.at(0), write=0)
        self.assertEqual(self.saved(first, *self.pings(2, self.at(0)), self.back(self.at(2), write=0)), -0.04)
        self.assertIsNone(self.steps(1)[0]["write_price"])

    def test_pings_and_then_a_ping_that_found_the_cache_gone(self):
        """The computer slept: the first run is lost, the next one is used."""
        late = self.agent(PING, at=self.at(6)), self.reply(self.at(6.01), read=0, write=100_000, usd=0.8)
        self.assertEqual(self.after(*late, self.back(self.at(6.5))), round(-0.04 - 0.8 + 0.78, 2))

    def test_a_reply_with_no_message_belongs_to_what_opened_the_last_turn(self):
        """The harness going on by itself after our ping: nobody came back."""
        self.assertEqual(self.after(self.reply(self.at(1.9))), -0.04)

    def test_the_first_replies_of_a_log_are_a_real_use(self):
        self.assertEqual(self.saved(self.reply(self.at(0)), *self.pings(2, self.at(0)), self.back(self.at(2))), 0.74)


class Midnight(Case):
    def both(self, start, asked, reply, wanted):
        """[the day before, the day of the reply] worked out just after each one's midnight and a day later."""
        before = [self.back(start), *self.pings(1, start), self.typed("go on", at=asked)]
        midnight = noon(2) + timedelta(hours=12)
        self.log_of("quiet", *before)
        with self.clock(midnight + timedelta(minutes=1)):
            self.check()
            self.assertEqual(self.on(1), wanted[0])               # the same day: `noon` goes by this clock
        self.add("quiet", self.reply(reply))
        self.check()
        self.assertEqual([self.on(2), self.on(1)], wanted)        # the file of the day before is as it was written
        self.fresh()
        self.check()
        self.assertEqual([self.on(2), self.on(1)], wanted)

    def test_a_message_answered_after_midnight_counts_on_the_day_of_the_reply(self):
        midnight = noon(2) + timedelta(hours=12)
        self.both(midnight - timedelta(minutes=90), midnight - timedelta(minutes=1), midnight + timedelta(minutes=2), [0, 0.76])

    def test_a_cache_that_lapsed_before_midnight_and_a_reply_after_it(self):
        midnight = noon(2) + timedelta(hours=12)
        self.both(midnight - timedelta(minutes=125), midnight - timedelta(minutes=20), midnight + timedelta(minutes=10), [-0.02, 0])

    def test_a_row_for_a_session_that_only_had_pings_settled_that_day(self):
        midnight = noon(2) + timedelta(hours=12)
        self.log_of("other", self.back(self.at(0)))               # yesterday has a file
        self.assertEqual(self.saved(self.back(midnight - timedelta(minutes=80)), *self.pings(1, midnight - timedelta(minutes=80))), -0.02)
        self.assertEqual(self.on(2), 0)
        lead = next(lead for lead in json.loads(self.day(1).read_text(encoding="utf-8"))["leads"] if lead["id"] == ME)
        self.assertEqual((lead["today"]["steps"], lead["saved"]), (0, -0.02))


class TwoChecks(Case):
    def test_a_log_cut_anywhere_gives_the_same(self):
        lines = "\n".join((self.back(self.at(0)), *self.pings(2, self.at(0)), self.agent(SIGNAL, at=self.at(1.9)),
                           self.reply(self.at(1.92), tool=True), self.typed("go", at=self.at(1.93)), self.reply(self.at(1.95)),
                           *self.pings(1, self.at(1.95)), self.back(self.at(2.98)))).splitlines()
        whole = self.saved(*lines)
        self.assertEqual(whole, 0.74 + 0.76)
        steps = self.steps(1)
        for cut in range(1, len(lines)):
            self.fresh()
            self.log_of("quiet", *lines[:cut])
            self.check()
            self.day(1).unlink(missing_ok=True)
            self.add("quiet", *lines[cut:])
            self.check()
            self.assertEqual((self.on(), [{**step, "cold": 0} for step in self.steps(1)]), (whole, [{**step, "cold": 0} for step in steps]), cut)

    def test_a_log_read_again_from_its_start_keeps_nothing_of_the_old_one(self):
        self.log_of("quiet", self.back(self.at(0)), *self.pings(1, self.at(0)))
        self.check()
        self.log_of("quiet", self.reply(self.at(5)), first=json.dumps({"type": "session", "id": "again"}))
        self.check()
        self.assertEqual((self.steps(1)[-1]["opened"], self.steps(1)[-1]["asked_at"]), ("real", self.at(5).isoformat()))


class OlderVersion(Case):
    def older(self, days_ago, *numbers):
        path, lines = self.day(days_ago).with_suffix(".steps.jsonl"), self.steps(days_ago)
        for number in numbers or range(len(lines)):
            for field in ("opened", "asked_at", "write_price"):
                del lines[number][field]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        for days in (1, 2):
            self.day(days).unlink(missing_ok=True)
        self.check()

    def test_a_day_with_one_line_of_it_has_no_number(self):
        self.log_of("other", self.back(self.at(0)))
        self.saved(self.back(self.at(0)), *self.pings(2, self.at(0)), self.back(self.at(2)))
        self.older(1, 1)
        data = json.loads(self.day(1).read_text(encoding="utf-8"))
        self.assertEqual([lead for lead in data["leads"] if "saved" in lead], [])
        self.assertNotIn("saved", data["total"])
        self.assertIsNone(cachewarmer.saved_on(noon(1).date().isoformat()))
        lines = self.daily().splitlines()
        head = next(line for line in lines if line.startswith("lead "))
        end = head.index("$ saved") + len("$ saved")
        self.assertEqual({line.split()[0]: line[end - 10:end].strip() for line in lines if line.split()[0] in ("quiet", "other", "total")},
                         {"quiet": "", "other": "", "total": ""})

    def test_the_first_full_day_after_it_has_one(self):
        start = self.at(10, 2)                                    # 19:00, 10 pings, back at 5:00
        self.saved(self.back(start), *self.pings(10, start), self.back(start + timedelta(hours=10)))
        self.older(2)
        self.assertEqual(self.on(1), 0.58)
        self.assertNotIn("saved", json.loads(self.day(2).read_text(encoding="utf-8"))["total"])


class OneNumber(Case):
    def test_the_column_adds_up_to_the_total_the_json_and_the_logs_line(self):
        for name, count, read in (("a", 10, 100_123), ("b", 3, 77_777), ("c", 1, 55_555), ("d", 5, 1000)):
            back = [self.back(self.at(count), read=read)] if name != "d" else []
            self.log_of(name, self.back(self.at(0)), *self.pings(count, self.at(0)), *back)
        (self.home / "daily.json").write_text(json.dumps({"sessions": {ME: {"file": None, "pings": [self.at(1).isoformat()], "goals": []}}}))
        self.check()
        lines = self.daily().splitlines()
        head = next(line for line in lines if line.startswith("lead "))
        end = head.index("$ saved") + len("$ saved")
        shown = {line.split()[0]: line[end - 10:end].strip() for line in lines if line.split()[0] in ("a", "b", "c", "d", "total")}
        self.assertEqual(shown, {"a": "0.58", "b": "0.55", "c": "-0.02", "d": "-0.10", "total": "1.01"})
        self.assertEqual(json.loads(self.daily("--json"))["total"]["saved"], 1.01)
        self.assertIn(f"daily {noon(1).date()}: pings 1, their cache cost $0.38; warming saved $1.01\n", self.log())

    def said(self, *lines, pings=(), goals=()):
        self.fresh()
        self.log_of("quiet", *lines)
        (self.home / "daily.json").write_text(json.dumps({"sessions": {ME: {
            "file": None, "pings": [at.isoformat() for at in pings], "goals": [at.isoformat() for at in goals]}}}))
        (self.home / "cachewarmer.log").unlink(missing_ok=True)
        self.check()
        return [line.split(": ", 1)[1] for line in self.log().splitlines() if " daily " in line]

    def test_the_logs_line(self):
        pinged = self.back(self.at(0)), *self.pings(2, self.at(0))
        self.assertEqual(self.said(*pinged, pings=[self.at(1)] * 2, goals=[self.at(1)]),
                         ["pings 2, their cache cost $0.04; goal pings 1; warming saved -$0.04"])
        self.assertEqual(self.said(self.back(self.at(0))), [])                             # no ping, nothing saved or lost
        late = noon(2) + timedelta(hours=10, minutes=40)          # settled yesterday, a day with no work and no file
        self.assertEqual(self.said(self.back(late), *self.pings(1, late)), ["pings 0, their cache cost $0.00; warming saved -$0.02"])
        self.assertEqual(self.said(pings=[self.at(1)]), ["pings 1, their cache cost not measured"])


class Listed(Case):
    """`saved` of `list --json`: yesterday's total."""

    def setUp(self):
        super().setUp()
        self.settings(name="laptop")
        self.date = noon(1).date().isoformat()
        self.sessions()

    def write(self, name, value):
        path = self.home / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def measured(self, at):
        self.write("state/current.json", {"at": at.isoformat()})

    def told(self):
        return cachewarmer.listing()["saved"]

    def test_no_file_and_no_steps_is_a_day_without_work_once_today_is_measured(self):
        self.assertIsNone(self.told())                               # never measured
        self.measured(noon(1))
        self.assertIsNone(self.told())
        self.measured(noon(0))
        self.assertEqual(self.told(), {"date": self.date, "machine": "laptop", "usd": 0})
        self.measuring_since(1)                                      # the first day gets no totals
        self.assertIsNone(self.told())

    def test_steps_without_a_file_or_a_file_without_it_is_not_known(self):
        self.measured(noon(0))
        self.write(f"daily/{self.date}.steps.jsonl", {})
        self.assertIsNone(self.told())
        for data in ({"leads": [{"id": ME}], "total": {}}, {"leads": []}):
            self.write(f"daily/{self.date}.json", data)
            self.assertIsNone(self.told())
        (self.home / f"daily/{self.date}.json").write_text("{half", encoding="utf-8")
        self.assertIsNone(self.told())

    def test_a_day_without_work_has_the_pings_that_lapsed_in_it(self):
        late = noon(2) + timedelta(hours=10, minutes=40)
        self.saved(self.back(late), *self.pings(1, late))
        self.assertFalse(self.day(1).exists())
        self.assertEqual(self.told(), {"date": self.date, "machine": "laptop", "usd": -0.02})

    def test_a_file_of_the_version_before_with_wasted_and_no_saved(self):
        self.saved(self.back(self.at(0)), *self.pings(10, self.at(0)), self.back(self.at(10)))
        data = json.loads(self.day(1).read_text(encoding="utf-8"))
        for one in (*data["leads"], data["total"]):
            del one["saved"]
            one["wasted"] = {"cold": 0.0, "pings": 0.0, "size": 0.4, "total": 0.4}
        self.write(f"daily/{self.date}.json", data)
        lines = self.daily().splitlines()
        head = next(line for line in lines if line.startswith("lead "))
        end = head.index("$ saved") + len("$ saved")
        self.assertEqual([line[end - 10:end].strip() for line in lines if line.split()[0] in ("quiet", "total")], ["", ""])
        self.assertIsNone(self.told())

    def test_the_listing_the_day_file_and_the_foot_say_the_same(self):
        self.log_of("a", self.back(self.at(0)), *self.pings(10, self.at(0)), self.back(self.at(10), read=100_123))
        self.log_of("b", self.back(self.at(0)), *self.pings(3, self.at(0)), self.back(self.at(3), read=77_777), cwd="C:\\work\\bedrock")
        self.log_of("c", self.back(self.at(0)), *self.pings(5, self.at(0)))
        self.check()
        told = json.loads(self.run_cli("list", "--json").stdout)
        self.assertNotIn("wasted", told)
        self.assertEqual(told["saved"], {"date": self.date, "machine": "laptop", "usd": 1.03})
        self.assertEqual(json.loads(self.daily("--json"))["total"]["saved"], 1.03)
        model = tray.Model({"laptop": tray.local}, pool=test_tray.Manual)
        self.addCleanup(model.close)
        model.refresh()
        model.pools["laptop"].step()
        model.drain()
        self.assertEqual(model.view()["foot"], "Yesterday: warming saved $1.03")


if __name__ == "__main__":
    unittest.main()
