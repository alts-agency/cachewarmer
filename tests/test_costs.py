"""`costs --json`: what each folder's sessions were billed and what warming saved, for each of the last 7 days, from
made-up session logs as in test_saved.py: 100k of context, read $0.20 and write $8.00 a million, a ping $0.02."""
import contextlib
import json
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_docs  # noqa: E402
import test_saved  # noqa: E402
import tray  # noqa: E402
from test_measure import noon  # noqa: E402


class Case(test_saved.Case):
    def setUp(self):
        super().setUp()
        self.sessions()
        self.registered("quiet")

    def registered(self, *names):
        self.settings(name="laptop")
        path = self.home / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["registered"] = {f"durable-{name}": {"purpose": "lead of it", "when_idle": "warm", "cache": None,
                                                   "at": noon(1).isoformat()} for name in names}
        path.write_text(json.dumps(state), encoding="utf-8")

    def costs(self):
        done = self.run_cli("costs", "--json")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout)

    def rows(self, days_ago=1):
        day = self.costs()["days"][6 - days_ago]
        self.assertEqual(day["date"], noon(days_ago).date().isoformat())
        return day["rows"]

    def adds_up(self, days_ago):
        rows, total = self.rows(days_ago), json.loads(self.daily("--json", days_ago=days_ago))["total"]
        self.assertEqual(round(sum(row["saved"] for row in rows), 2), total["saved"])
        self.assertAlmostEqual(sum(row["spent"] for row in rows), total["usd_equiv"]["total"], delta=0.00001)
        return rows

    def used(self, name, count, folder, days_ago=1, **more):
        """Used at 9:00, `count` pings, and back so many hours later."""
        start = self.at(0, days_ago)
        self.log_of(name, self.back(start), *self.pings(count, start), self.back(start + timedelta(hours=count), **more),
                    cwd="C:\\work\\" + folder)

    def late_pings(self, days_ago=2, name="quiet"):
        """A ping whose cache lapses just after the midnight that ends that day."""
        late = noon(days_ago) + timedelta(hours=10, minutes=40)
        self.log_of(name, self.back(late), *self.pings(1, late))


class Rows(Case):
    def test_a_folder_with_a_registered_session_is_one_row_and_all_others_are_the_last(self):
        self.used("quiet", 2, "bedrock")
        self.used("old", 10, "BedRock")                              # not registered any more; the same folder
        self.used("stray", 3, "proof", usd=50)
        self.used("lost", 3, "")
        self.used("big", 3, "zebra", usd=9)
        self.registered("quiet", "big")
        self.check()
        rows = self.adds_up(1)
        self.assertEqual([row["name"] for row in rows], ["zebra", "bedrock", None])
        self.assertEqual([(row["spent"], row["saved"]) for row in rows[1:]], [(0.64, 1.32), (50.42, 1.44)])
        self.assertEqual(rows[1]["models"], [{"model": "opus", "read": 1_600_000, "written": 4000, "spent": 0.64}])

    def example(self, days_ago=1):
        """The same three folders, one of them in two spellings, and a session without one."""
        self.used("quiet", 2, "bedrock", days_ago)
        self.used("old", 10, "BedRock", days_ago)
        self.used("stray", 3, "proof", days_ago, usd=50)
        start = self.at(0, days_ago)
        self.log_of("lost", self.back(start), *self.pings(3, start), self.back(start + timedelta(hours=3)), cwd="/")
        self.check()

    def names(self, days_ago=1):
        return [row["name"] and row["name"].casefold() for row in self.adds_up(days_ago)]

    def test_where_none_is_registered_each_folder_is_a_row(self):
        self.registered()
        self.example()
        self.assertTrue(self.day(1).exists())
        self.assertEqual(self.names(), ["proof", "bedrock", None])
        bedrock = self.rows()[1]
        self.assertEqual((bedrock["spent"], bedrock["saved"]), (0.64, 1.32))
        (self.home / "state/offsets.json").unlink()                  # the day's file names them by itself
        self.assertEqual(self.names(), ["proof", "bedrock", None])

    def test_where_none_is_registered_today_from_its_steps_too(self):
        with self.clock(noon(0) + timedelta(hours=11)):
            self.registered()
            self.example(0)
            self.assertFalse(self.day(0).exists())
            self.assertEqual(self.names(0), ["proof", "bedrock", None])

    def test_two_spellings_on_two_days_are_one_row_of_the_week(self):
        self.registered()
        self.used("before", 2, "BEDROCK", 3)
        self.example()
        self.assertEqual(self.names(3), ["bedrock"])
        week = tray.summed(row for day in self.costs()["days"] for row in day["rows"] or ())
        self.assertEqual([row["name"] and row["name"].casefold() for row in week], ["proof", "bedrock", None])

    def test_one_registration_keeps_all_others_in_the_last_row_also_with_the_tools_off(self):
        self.example()
        for tools in (True, False):
            with self.subTest(tools=tools):
                self.settings(name="laptop", lead_tools=tools)
                self.assertIn("durable-quiet", (self.home / "state.json").read_text(encoding="utf-8"))
                rows = self.adds_up(1)
                self.assertEqual([(row["name"] and row["name"].casefold(), row["spent"], row["saved"]) for row in rows],
                                 [("bedrock", 0.64, 1.32), (None, 50.42, 1.44)])

    def test_a_registered_session_of_no_known_folder_names_none(self):
        self.registered("never seen")
        self.example()
        self.assertEqual(self.names(), [None])

    def test_today_from_its_steps_adds_up_too(self):
        with self.clock(noon(0) + timedelta(hours=11)):
            self.used("quiet", 2, "bedrock", 0, read=100_123)
            self.used("stray", 3, "proof", 0, read=77_777)
            self.late_pings(1, "late")
            self.check()
            rows = self.adds_up(0)
            self.assertEqual([row["name"] for row in rows], ["bedrock", None])
            self.assertTrue(all(row["spent"] > 0 for row in rows))
            self.adds_up(1)

    def test_what_it_says_beside_the_days(self):
        said = self.costs()
        self.assertEqual(list(said), ["machine", "at", "days"])
        self.assertEqual(said["machine"], "laptop")
        self.assertEqual([day["date"] for day in said["days"]], [noon(ago).date().isoformat() for ago in range(6, -1, -1)])

    def test_the_flag_is_required(self):
        self.assertEqual(self.run_cli("costs").returncode, 2)

    def test_pings_that_lapsed_on_a_day_with_no_step(self):
        start = noon(2) + timedelta(hours=2, minutes=5)              # the last of 10 is at 23:15
        self.log_of("other", self.back(self.at(0)), cwd="C:\\work\\else")
        self.log_of("quiet", self.back(start), *self.pings(10, start))
        self.check()
        self.assertTrue(self.day(1).exists())
        self.assertIn({"name": "proj", "spent": 0, "saved": -0.2, "models": []}, self.adds_up(1))

    def test_a_day_with_a_file_is_that_file_whatever_its_steps_got_late(self):
        self.used("quiet", 2, "bedrock")
        self.check()
        before = self.rows(1)
        self.used("later", 10, "bedrock")
        self.check()
        self.assertTrue(any(step.get("late") for step in self.steps(1)))
        self.assertEqual(self.adds_up(1), before)


class Models(Case):
    """`models` of a row: what each model read, wrote and cost."""
    MODELS = [{"model": "opus", "read": 200_000, "written": 2000, "spent": 3.0},
              {"model": "sonnet", "read": 0, "written": 150_000, "spent": 1.0},
              {"model": "haiku", "read": 100_000, "written": 1000, "spent": 0.5}]

    def two_and_a_compaction(self, days_ago=1, named="anthropic/sonnet", usd=1.0):
        """A session on two models, compacted once on a third."""
        users = self.folder / "users"
        users.mkdir(exist_ok=True)
        (users / "settings.json").write_text(json.dumps({"auxiliaryModel": named}), encoding="utf-8")
        start = self.at(0, days_ago)
        at = [start + timedelta(minutes=5 * number) for number in range(4)]
        self.log_of("quiet", self.back(at[0], model="haiku", usd=0.5), self.back(at[1], usd=1.0), self.compaction(usd, at=at[2]),
                    self.back(at[3], usd=2.0), cwd="C:\\work\\bedrock")
        with mock.patch.dict("os.environ", {"PRIME_AGENT_CODING_AGENT_DIR": str(users)}):
            self.check()

    def lines(self, change, days_ago=1):
        """The day's steps file with its lines as `change` leaves them."""
        lines = self.steps(days_ago)
        change(lines)
        self.day(days_ago).with_suffix(".steps.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    def test_each_model_of_a_day_with_a_file_and_of_today_the_dearest_first(self):
        with self.clock(noon(0) + timedelta(hours=11)):
            for ago in (1, 0):
                self.fresh()
                self.two_and_a_compaction(ago)
                self.assertEqual(self.day(ago).exists(), ago == 1)
                [row] = self.adds_up(ago)
                self.assertEqual((row["models"], row["spent"]), (self.MODELS, 4.5))

    def test_equal_cost_goes_by_name_and_two_sessions_of_a_folder_are_one_sum(self):
        self.used("quiet", 0, "bedrock", model="b")
        self.used("old", 0, "BedRock", model="a")
        self.used("more", 0, "bedrock", model="b", usd=0.1)
        self.used("last", 0, "bedrock", model="a")
        self.check()
        self.assertEqual([(one["model"], one["read"], one["spent"]) for one in self.rows(1)[0]["models"]],
                         [("a", 200_000, 0.2), ("b", 200_000, 0.2)])

    def test_lines_that_name_no_model_are_last_also_where_they_cost_most(self):
        self.two_and_a_compaction(usd=9.0)
        self.lines(lambda lines: [line.pop("model") for line in lines if line["context"] is None])       # as an older version wrote it
        [row] = self.adds_up(1)
        self.assertEqual(row["models"], [self.MODELS[0], self.MODELS[2], {"model": None, "read": 0, "written": 150_000, "spent": 9.0}])

    def test_a_late_line_changes_nothing_and_steps_that_do_not_add_up_tell_no_model(self):
        self.two_and_a_compaction()
        [before] = self.rows(1)
        self.lines(lambda lines: lines.append({**lines[0], "at": self.at(3).isoformat(), "model": "other", "late": True}))
        self.assertEqual(self.rows(1), [before])
        unknown = [{**before, "models": [{"model": None, "read": None, "written": None, "spent": 4.5}]}]
        self.lines(lambda lines: lines[0].update(usd=lines[0]["usd"] + 0.01))
        self.assertEqual(self.rows(1)[0]["models"][2]["spent"], 0.51)                  # within a cent
        self.lines(lambda lines: lines[0].update(usd=lines[0]["usd"] + 0.04))
        self.assertEqual(self.rows(1), unknown)
        self.day(1).with_suffix(".steps.jsonl").unlink()
        self.assertEqual(self.rows(1), unknown)


class NoWork(Case):
    def test_today_without_a_step(self):
        self.used("quiet", 2, "bedrock")
        with self.clock(noon(0) - timedelta(hours=11, minutes=30)):
            self.check()
        with self.clock(noon(0)):                                    # a check of today has run
            self.assertEqual(self.rows(0), [])
            self.assertEqual(len(self.rows(1)), 1)
        with self.clock(noon(-1)):                                   # none has: yesterday is not known, the day before has its file
            self.assertEqual([day["rows"] and len(day["rows"]) for day in self.costs()["days"]][4:], [1, None, []])

    def test_pings_of_late_yesterday_that_lapsed_today(self):
        self.used("other", 2, "bedrock", 2)
        self.late_pings(1)
        with self.clock(noon(0)):
            self.check()
            self.assertEqual(self.adds_up(0), [{"name": "proj", "spent": 0, "saved": -0.02, "models": []}])
            self.assertEqual([len(self.rows(day)) for day in (1, 2)], [1, 1])

    def test_a_quiet_day_between_two_measured_ones(self):
        self.used("quiet", 2, "bedrock", 3)
        self.used("other", 2, "bedrock", 1)
        self.check()
        self.assertFalse(self.day(2).exists())
        self.assertEqual([len(self.rows(day)) for day in (3, 2, 1)], [1, 0, 1])


class NoNumber(Case):
    def test_a_reply_line_of_an_older_version(self):
        with self.clock(noon(0) + timedelta(hours=11)):
            for ago in (1, 0):
                self.used(f"s{ago}", 2, "bedrock", ago)
            self.check()
            for ago in (1, 0):
                self.assertEqual(len(self.rows(ago)), 1)
                path, lines = self.day(ago).with_suffix(".steps.jsonl"), self.steps(ago)
                del lines[1]["opened"]
                path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
                self.day(ago).unlink(missing_ok=True)
            self.check()
            self.assertTrue(self.day(1).exists())
            self.assertEqual([self.rows(1), self.rows(0)], [None, None])

    def test_the_first_day_measured_and_those_before_it(self):
        with self.clock(noon(0) + timedelta(hours=11)):
            for ago in (2, 1, 0):
                self.used(f"s{ago}", 2, "bedrock", ago)
            self.check()
            for since, known in ((3, [1, 1, 1]), (2, [None, 1, 1]), (1, [None, None, 1]), (0, [None, None, None])):
                self.measuring_since(since)
                self.assertEqual([day["rows"] and len(day["rows"]) for day in self.costs()["days"]][4:], known)
            (self.home / "state/since.json").unlink()
            self.assertEqual([day["rows"] for day in self.costs()["days"]], [None] * 7)

    def test_yesterday_waits_for_the_first_check_of_today(self):
        for worked in (True, False):
            with self.subTest(worked=worked):
                self.fresh()
                self.used("quiet", 2, "bedrock", 1 if worked else 3)
                with self.clock(noon(1) + timedelta(hours=9)):
                    self.check()
                with self.clock(noon(0) - timedelta(hours=4)):
                    self.assertEqual((self.rows(1), cachewarmer.listing()["saved"]), (None, None))
                    self.check()
                    rows = self.rows(1)
                    self.assertEqual(len(rows), worked)
                    self.assertEqual(cachewarmer.listing()["saved"]["usd"], round(sum(row["saved"] for row in rows), 2))

    def test_an_empty_home_and_files_that_do_not_read(self):
        self.assertEqual([day["rows"] for day in self.costs()["days"]][:6], [None] * 6)
        self.used("quiet", 2, "bedrock")
        self.check()
        self.day(1).write_text("{half", encoding="utf-8")
        self.assertIsNone(self.rows(1))


class Reading(Case):
    @contextlib.contextmanager
    def counted(self):
        """The days whose steps are read, in the order they are."""
        opened, real = [], cachewarmer.load_steps
        with mock.patch.object(cachewarmer, "load_steps", lambda date: opened.append(date) or real(date)):
            yield opened

    def days(self, *ago):
        return sorted(noon(day).date().isoformat() for day in ago)

    def test_how_far_back_it_reads(self):
        (self.home / "daily").mkdir()
        for ago in range(90):
            step = {"id": test_saved.ME, "at": noon(ago).isoformat(), "kind": "work", "context": 1, "read": 1, "written": 0, "out": 0,
                    "usd": 0.1, "cache": None, "opened": "real", "asked_at": noon(ago).isoformat(), "write_price": None}
            self.day(ago).with_suffix(".steps.jsonl").write_text(json.dumps(step) + "\n", encoding="utf-8")
        today = noon(0).date().isoformat()
        with self.counted() as opened:
            cachewarmer.saved_on(today)
        self.assertEqual(sorted(opened), self.days(*range(6)))
        for ago in (3, 2):                                           # quiet days, each with days of its own to read
            self.day(ago).with_suffix(".steps.jsonl").unlink()
        (self.home / "state/current.json").write_text(json.dumps({"at": noon(0).isoformat()}), encoding="utf-8")
        with self.counted() as opened:
            days = cachewarmer.costs()["days"]
        self.assertEqual([day["rows"] for day in days][3:5], [[], []])
        self.assertEqual(sorted(opened), self.days(*range(9)))                 # each once
        self.assertGreaterEqual(min(opened), self.days(11)[0])
        filed, kept = noon(1).date().isoformat(), cachewarmer.load_steps(noon(1).date().isoformat())
        self.day(1).write_text(json.dumps({"date": filed, "total": {"saved": 0.0}, "leads": [
            {"id": test_saved.ME, "project": "proj", "today": cachewarmer.block(kept), "saved": 0.0}]}), encoding="utf-8")
        with self.counted() as opened:
            days = cachewarmer.costs()["days"]
        self.assertEqual([one["read"] for one in days[5]["rows"][0]["models"]], [1])   # a day with its file: its steps too
        self.assertEqual(sorted(opened), self.days(*range(9)))
        self.day(1).unlink()
        for hours, back in ((240, 12), (24, 5), (73, 6), (1e9, 89)):
            self.settings(limit_hours=hours)
            with self.counted() as opened:
                cachewarmer.saved_on(today)
            self.assertEqual(sorted(opened), self.days(*(ago for ago in range(back + 1) if ago not in (2, 3))), hours)

    def test_it_opens_no_log_starts_nothing_and_writes_nothing(self):
        with self.clock(noon(0)):
            self.used("quiet", 2, "bedrock")
            self.late_pings(1, "late")
            self.check()
            before = {path: path.read_bytes() for path in self.home.rglob("*") if path.is_file()}
            no = mock.Mock(side_effect=AssertionError("not for this"))
            with contextlib.ExitStack() as stack:
                for name in ("list_sessions", "typed_log", "read_log", "day_data", "_write_json", "log"):
                    stack.enter_context(mock.patch.object(cachewarmer, name, no))
                said = self.costs()
                self.assertEqual(self.costs(), said)
            self.assertEqual([len(day["rows"]) for day in said["days"]][5:], [2, 1])
            self.assertEqual({path: path.read_bytes() for path in self.home.rglob("*") if path.is_file()}, before)


class Page(Case):
    """The tables on help/how-it-works.md, held against what the two commands answer on days that have rows."""

    def rows_under(self, begins, first=r"`(\w+)`"):
        """The first cells of the table after the line that begins so."""
        table = "\n".join(test_docs.prose(test_docs.HOW)).split(f"\n{begins}")[1].split("\n\n")[1]
        return sorted(re.findall(rf"^\| {first} \|", table, re.MULTILINE))

    def test_every_field_of_both_answers_has_its_line_and_no_other_has_one(self):
        self.used("quiet", 2, "bedrock")
        self.used("stray", 3, "proof")
        self.check()
        said = self.costs()
        rows = [row for day in said["days"] for row in day["rows"] or ()]
        self.assertEqual([row["name"] for row in rows], ["bedrock", None])
        fields = {("the answer", key) for key in said} | {("a day", key) for day in said["days"] for key in day}
        fields |= {("a row", key) for row in rows for key in row} | {("a model", key) for row in rows for one in row["models"] for key in one}
        self.assertEqual(self.rows_under("`costs --json` has ", r"([a-z ]+) \| `(\w+)`"), sorted(fields))
        self.assertEqual(self.rows_under("`list --json` has "), sorted(json.loads(self.run_cli("list", "--json").stdout)["saved"]))


if __name__ == "__main__":
    unittest.main()
