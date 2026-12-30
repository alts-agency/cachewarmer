"""The measurement as data: what each lead spent, read from made-up session logs. prime-agent is a fake."""
import contextlib
import io
import json
import os
import sys
import time as clock
import unittest
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_cli  # noqa: E402
import test_minute  # noqa: E402

ME, NEXT = "durable-quiet", "durable-next"
PING = cachewarmer.PING_TEXT.replace("{time}", "3:05pm")
GOAL = cachewarmer.GOAL_TEXT.replace("{time}", "3:20pm").replace("{file}", "C:/work/goal.md")
WAKE = "CacheWarmer: it is 3:40pm; continue the goal in C:/work/goal.md."
TOKENS = ("read", "written_5m", "written_1h", "out")


def noon(days_ago):
    return datetime.combine(cachewarmer.local_now().date() - timedelta(days=days_ago), time(12)).astimezone()

COMPACTED = cachewarmer.compacted_text({"handoff_file": "docs/NOTES.md"})        # the settings of these tests name none


class Case(test_minute.Case):
    def setUp(self):
        super().setUp()
        now = cachewarmer.local_now()                # never yesterday's: a run just after midnight counts today's steps
        self.stamp = max(now - timedelta(minutes=5), now.replace(hour=0, minute=0, second=0, microsecond=0))
        self.listed = {}

    # ---- log lines -----------------------------------------------------------------------------------------------

    def tick(self, at=None):
        self.stamp = at or self.stamp + timedelta(seconds=1)
        return self.stamp

    def line(self, at, kind="message", **fields):
        return json.dumps({"type": kind, "timestamp": self.tick(at).isoformat(), **fields})

    def step(self, text="", tool=False, read=300_000, write=1000, out=100, usd=0.5, short=False, at=None, call=None, model=None):
        """`call`: (id, the code it runs) for a tool call a result can answer."""
        blocks = ([{"type": "text", "text": text}] if text else []) + (
            [{"type": "toolCall", "name": "python_repl", "id": call[0], "arguments": {"code": call[1]}}] if call
            else [{"type": "toolCall", "name": "bash"}] if tool else [])
        price = {False: 2.0, True: 1.25}[short] * 1e-5
        cost = {"input": 2e-5, "cacheRead": read * 1e-6, "cacheWrite": write * price, "output": 0, "total": usd}
        stamp = self.tick(at)
        return self.line(stamp, message={
            "role": "assistant", "provider": "anthropic", "content": blocks, "timestamp": int(stamp.timestamp() * 1000),
            **({"model": model} if model else {}),
            "usage": {"input": 2, "cacheRead": read, "cacheWrite": write, "output": out, "cost": cost}})

    def result(self, call_id, text, at=None):
        return self.line(at, message={"role": "toolResult", "toolCallId": call_id, "toolName": "python_repl",
                                      "content": [{"type": "text", "text": text}]})

    def typed(self, text, at=None):
        return self.line(at, message={"role": "user", "content": [{"type": "text", "text": text}]})

    def agent(self, text, kind="agent_message", at=None):
        return self.line(at, "custom_message", customType=kind, content=f"[from x] {text}", details={"message": text})

    def log_of(self, name, *lines, cwd=None, first=None, **more):
        """A running session whose log is these lines."""
        path = self.folder / f"durable-{name}.jsonl"
        path.write_text("".join(line + "\n" for line in [first or json.dumps({"type": "session", "id": name}), *lines]),
                        encoding="utf-8")
        row = {**test_cli.row(name, 5), "sessionFile": str(path), **more}
        if cwd:
            row["cwd"] = cwd
        self.listed[name] = row
        self.sessions(*self.listed.values())
        return path

    def add(self, name, *lines):
        with (self.folder / f"durable-{name}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write("".join(line + "\n" for line in lines))

    # ---- what was written ----------------------------------------------------------------------------------------

    def check(self):
        cachewarmer.check()

    def current(self):
        return json.loads((self.home / "state/current.json").read_text(encoding="utf-8"))

    def lead(self, name="quiet"):
        return next(lead for lead in self.current()["leads"] if lead["name"] == name)

    def today(self, name="quiet"):
        return self.lead(name)["today"]

    def day(self, days_ago=0):
        date = (cachewarmer.local_now().date() - timedelta(days=days_ago)).isoformat()
        return self.home / "daily" / f"{date}.json"

    def steps(self, days_ago=0):
        path = self.day(days_ago).with_suffix(".steps.jsonl")
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def measuring_since(self, days_ago=100):
        """The measurement has run before: days that are over after that get their file."""
        (self.home / "state").mkdir(parents=True, exist_ok=True)
        date = (cachewarmer.local_now().date() - timedelta(days=days_ago)).isoformat()
        (self.home / "state/since.json").write_text(json.dumps({"date": date}), encoding="utf-8")

    def handed(self, at, **times):
        """NEXT took over from ME at `at`; `times`: what ME's handoff signals and `handoff begin` had noted."""
        self.settings()
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        state["registered"] = {NEXT: {"purpose": "lead", "when_idle": "warm", "cache": None, "at": at.isoformat(),
                                      "handed_from": {"id": ME, "at": at.isoformat(), "context": 412_000,
                                                      **times}}}
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def handoffs(self):
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        return next(lead for lead in day["leads"] if lead["id"] == NEXT)["handoffs"]

    def settings(self, **values):
        self.home.mkdir(parents=True, exist_ok=True)
        path = self.home / "state.json"
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        state.setdefault("settings", {}).update(values)
        path.write_text(json.dumps(state), encoding="utf-8")


class Kinds(Case):
    def kinds(self, *lines):
        self.log_of("quiet", *lines)
        self.check()
        return [step["kind"] for step in self.steps()]

    def test_a_reply_to_our_keep_warm_ping_is_a_ping(self):
        self.assertEqual(self.kinds(self.typed("go"), self.step("done"), self.agent(PING), self.step("CacheWarmed"),
                                    self.typed("more"), self.step("ok")), ["work", "ping", "work"])

    def test_a_goal_ping_or_a_wake_answered_waiting_with_no_tool_call_is_a_wait(self):
        self.assertEqual(self.kinds(self.agent(GOAL), self.step("waiting: the build"),
                                    self.agent(WAKE), self.step("needs Eve: the price")), ["wait", "wait"])

    def test_work_after_a_goal_ping_is_work_and_so_is_what_follows_a_tool_call(self):
        self.assertEqual(self.kinds(self.agent(GOAL), self.step("waiting: soon", tool=True),
                                    self.step("waiting: the build"),
                                    self.agent(GOAL), self.step("I built it.")), ["work", "work", "work"])

    def test_a_ping_that_carried_a_signal_and_was_acted_on_is_work(self):
        told = "CacheWarmer: handoff signal. " + cachewarmer.ALTHOUGH + " " + PING
        self.assertEqual(self.kinds(self.agent(told), self.step("handing off", tool=True), self.step("done"),
                                    self.agent(told), self.step("CacheWarmed")), ["work", "work", "ping"])

    def test_waiting_said_to_anything_else_is_work(self):
        self.assertEqual(self.kinds(self.typed("status?"), self.step("waiting: the build"),
                                    self.agent(GOAL), self.agent("a worker's report"), self.step("waiting: more"),
                                    self.agent(GOAL), self.agent("beat", "heartbeat"), self.step("waiting: more")),
                         ["work", "work", "work"])

    def test_a_rebuild_is_a_write_of_over_half_of_a_prompt_over_50k_whatever_it_answered(self):
        self.assertEqual(self.kinds(
            self.typed("go"), self.step("a", read=10_000, write=30_000),              # a small prompt
            self.step("b", read=29_000, write=31_000), self.step("c", read=31_000, write=29_000),
            self.agent(PING), self.step("CacheWarmed", read=0, write=200_000)), ["work", "rebuild", "work", "rebuild"])
        self.assertEqual(self.today()["rebuilds"], 2)

    def test_a_request_that_failed_is_no_step_and_the_ping_waits_for_the_next(self):
        failed = json.loads(self.step("", read=0, write=0, out=0))
        failed["message"]["usage"]["input"] = 0
        self.assertEqual(self.kinds(self.agent(PING), json.dumps(failed), self.step("CacheWarmed")), ["ping"])


class Sums(Case):
    def test_tokens_by_kind_and_dollars_by_step_kind(self):
        self.log_of("quiet", self.typed("go"), self.step("a", read=1000, write=200, out=10, usd=1.0, short=True),
                    self.step("b", read=2000, write=300, out=20, usd=2.0),
                    self.agent(PING), self.step("CacheWarmed", usd=0.25, write=0, read=100, out=5),
                    self.agent(GOAL), self.step("waiting: x", usd=0.125, write=0, read=100, out=5),
                    self.step("c", usd=4.0, read=0, write=90_000, out=7))
        self.check()
        today = self.today()
        self.assertEqual({field: today[field] for field in ("steps", "work_steps", "wait_steps", "pings", "rebuilds")},
                         {"steps": 5, "work_steps": 2, "wait_steps": 1, "pings": 1, "rebuilds": 1})
        self.assertEqual(today["tokens"], dict(zip(TOKENS, (3200, 200, 90_300, 47))))
        self.assertEqual(today["usd_equiv"], {"total": 7.375, "work": 3.0, "wait": 0.125, "rebuild": 4.0,
                                              "ping": 0.25})
        first = self.steps()[0]
        self.assertEqual(sorted(first),
                         ["asked_at", "at", "cache", "context", "id", "kind", "model", "opened", "out", "read", "read_price", "turn",
                          "usd", "write_price", "written"])
        self.assertEqual((first["id"], first["context"], first["written"], first["cache"]), (ME, 1202, 200, "5m"))


class Offsets(Case):
    def test_each_line_is_counted_once(self):
        self.log_of("quiet", self.step("a"))
        self.check()
        self.check()
        self.add("quiet", self.step("b"))
        self.check()
        self.assertEqual((self.today()["steps"], len(self.steps())), (2, 2))

    def test_a_line_not_yet_ended_waits_for_its_end(self):
        path = self.log_of("quiet", self.step("a"))
        line = self.step("b")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line[:40])
        self.check()
        self.assertEqual(len(self.steps()), 1)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line[40:] + "\n")
        self.check()
        self.assertEqual(len(self.steps()), 2)

    def test_a_rewritten_file_is_read_again_and_nothing_counted_twice(self):
        one, two = self.step("a"), self.step("b")
        self.log_of("quiet", one, two)
        self.check()
        self.log_of("quiet", one, two, self.step("c"), first=json.dumps({"type": "session", "id": "again"}))
        self.check()
        self.assertEqual(len(self.steps()), 3)
        self.log_of("quiet", self.step("d"))                                       # shorter than what was read
        self.check()
        self.assertEqual(len(self.steps()), 4)


class Current(Case):
    def test_its_fields_are_the_ones_named(self):
        goal_file = self.folder / "goal.md"
        goal_file.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.log_of("quiet", self.step("a"), cwd="\\\\?\\C:\\work\\proj", attachedClients=1)
        self.settings(name="laptop")
        for args in (("goal", str(goal_file), "--every", "30", "--id", ME, "--by", "Eve"),
                     ("wait", "--until", (cachewarmer.local_now() + timedelta(hours=3)).isoformat(), "--for", "the job", "--id", ME, "--by", "Eve")):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cachewarmer.main(list(args)), 0)
        self.check()
        current = self.current()
        self.assertEqual(sorted(current), ["at", "leads", "machine"])
        self.assertEqual(current["machine"], "laptop")
        lead = current["leads"][0]
        self.assertEqual(sorted(lead), sorted((
            "id", "name", "project", "purpose", "cache", "state", "busy_min", "idle_min", "context_tokens",
            "clients", "goal", "wait", "today", "handoff", "start_tokens", "stretches")))
        self.assertEqual(sorted(lead["goal"]), ["every", "file", "last_ping_at", "last_reply", "proofs", "since"])
        self.assertEqual(sorted(lead["wait"]), ["file", "thread", "until"])
        self.assertEqual(sorted(lead["today"]), sorted((
            "steps", "work_steps", "wait_steps", "pings", "rebuilds", "tokens", "usd_equiv")))
        self.assertEqual((lead["id"], lead["name"], lead["project"], lead["state"], lead["clients"],
                          lead["context_tokens"], lead["cache"]),
                         (ME, "quiet", "proj", "waiting", 1, 301002, "1h"))

    def test_a_goal_past_limit_hours_adds_no_field(self):
        goal_file = self.folder / "goal.md"
        goal_file.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.log_of("quiet", self.step("a"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cachewarmer.main(["goal", str(goal_file), "--every", "30", "--id", ME, "--by", "Eve"]), 0)
        self.settings(limit_hours=0)
        self.check()
        self.assertEqual(sorted(self.lead()["goal"]), ["every", "file", "last_ping_at", "last_reply", "proofs", "since"])

    def test_no_goal_and_no_wait_are_null_and_a_t3_worker_is_no_lead(self):
        self.log_of("quiet", self.step("a"))
        self.log_of("worker", self.step("a"), firstMessage="<t3_code_instructions> do it")
        self.check()
        self.assertEqual([lead["name"] for lead in self.current()["leads"]], ["quiet"])
        self.assertEqual((self.lead()["goal"], self.lead()["wait"]), (None, None))
        self.assertEqual({step["id"] for step in self.steps()}, {ME})

    def test_the_minute_check_measures_nothing(self):
        self.log_of("quiet", self.step("a"))
        cachewarmer.check(short=True)
        self.assertFalse((self.home / "state").exists() or (self.home / "daily").exists())


class Daily(Case):
    def two_days(self):
        self.measuring_since()
        self.log_of("quiet", self.step("old", at=noon(1), read=100_000, usd=1.0),
                    self.step("on", read=110_000, usd=2.0), self.step("on", read=130_000, usd=3.0),
                    self.step("small", read=40_000, usd=0.5), cwd="C:\\work\\alpha")
        self.log_of("other", self.step("old", at=noon(1), usd=10.0), cwd="C:\\work\\beta")
        self.log_of("third", self.step("old", at=noon(1), usd=100.0), cwd="C:\\work\\beta")
        self.stamp = cachewarmer.local_now()
        self.add("quiet", self.step("today", usd=7.0))

    def test_yesterdays_file_is_written_once_with_totals_and_projects(self):
        self.two_days()
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        self.assertEqual(sorted(day), ["date", "leads", "machine", "projects", "total"])
        leads = {lead["name"]: lead for lead in day["leads"]}
        self.assertEqual(sorted(leads), ["other", "quiet", "third"])
        self.assertEqual(sorted(leads["quiet"]),
                         ["context", "ended", "handoff", "handoffs", "id", "name", "project", "saved", "stretches", "today"])
        self.assertEqual(leads["quiet"]["today"]["steps"], 4)
        self.assertEqual(leads["quiet"]["context"],
                         {"start": 101_002, "end": 41_002, "max": 131_002, "growth_per_step": 10_000})
        self.assertEqual((day["total"]["steps"], day["total"]["usd_equiv"]["total"]), (6, 116.5))
        self.assertEqual({name: block["usd_equiv"]["total"] for name, block in day["projects"].items()},
                         {"alpha": 6.5, "beta": 110.0})
        self.assertFalse(self.day().exists())                          # today is not over
        self.assertEqual(self.today()["usd_equiv"]["total"], 7.0)
        self.day(1).write_text('{"kept": 1}', encoding="utf-8")
        self.check()
        self.assertEqual(json.loads(self.day(1).read_text(encoding="utf-8")), {"kept": 1})

    def test_files_older_than_90_days_go(self):
        self.measuring_since()
        self.log_of("quiet", self.step("ancient", at=noon(120)), self.step("old", at=noon(80)))
        (self.home / "daily").mkdir(parents=True)
        for days in (91, 120, 89):
            self.day(days).write_text("{}", encoding="utf-8")
            self.day(days).with_suffix(".steps.jsonl").write_text("", encoding="utf-8")
        self.check()
        self.assertEqual([self.day(days).exists() for days in (91, 120, 89, 80)], [False, False, True, True])
        self.assertEqual((len(self.steps(80)), len(self.steps(120))), (1, 0))

    def test_the_allowance_only_with_a_usage_command(self):
        self.log_of("quiet", self.step("a"))
        self.check()
        self.assertFalse((self.home / "state/usage.json").exists())
        says = self.folder / "usage.txt"
        self.settings(usage_command=[sys.executable, "-c",
                                     f"print(open(r'{says}', encoding='utf-8').read())"])
        for week in ("session 5% week 31%", "week 33% (resets later)", "no number today"):
            says.write_text(week, encoding="utf-8")
            self.check()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["allowance"],
                         {"claude_week_percent_start": 31, "claude_week_percent_end": 33})

    def test_the_command_prints_a_table_or_the_file(self):
        self.two_days()
        self.check()
        yesterday = noon(1).date().isoformat()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--date", yesterday]), 0)
        table = out.getvalue()
        for word in ("quiet", "other", "alpha", "total", "116.50"):
            self.assertIn(word, table)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--date", yesterday, "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue()), json.loads(self.day(1).read_text(encoding="utf-8")))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--json"]), 0)                  # today, not yet written
        self.assertEqual(json.loads(out.getvalue())["total"]["usd_equiv"]["total"], 7.0)


class Handoffs(Case):
    def test_the_old_ones_closing_and_the_new_ones_start(self):
        """The old one stopped before this was ever run: its log lies beside the new one's."""
        self.measuring_since()
        self.log_of("quiet", self.typed("build it", at=noon(1)), self.step("work", usd=10.0),
                    self.typed("hand off"), self.step("records", tool=True, usd=1.0))
        at = self.stamp
        self.add("quiet", self.step("told", usd=0.25), self.agent(PING), self.step("CacheWarmed", usd=0.5),
                 self.agent("beat", "heartbeat"), self.step("still here", usd=0.25))
        del self.listed["quiet"]
        self.log_of("next", self.typed("take over"), self.step("", tool=True, usd=2.0, read=20_000),
                    self.step("narrating", tool=True, usd=3.0, read=30_000),
                    self.step("I have it.", usd=4.0, read=40_000), self.step("on", usd=50.0))
        self.handed(at)
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        leads = {lead["id"]: lead for lead in day["leads"]}
        self.assertEqual(leads[ME]["handoffs"], [])
        self.assertEqual(leads[NEXT]["handoffs"], [{
            "from": ME, "to": NEXT, "at": at.isoformat(), "old_context": 412_000,
            "audit": None,
            "closing": {"steps": 2, "usd": 1.25, "tokens": {"read": 600_000, "written": 2000}},
            "start": {"steps": 3, "usd": 9.0, "context_after": 41_002, "tokens": {"read": 90_000, "written": 3000},
                      "until_work": 1, "read": {"chars": 0, "largest": []}},
            "told_at": None, "reminded_at": None, "top_at": None, "began_at": None}])


class Closing(Case):
    def old(self, *lines):
        """The old session's log: a turn of work, then these; yesterday."""
        self.measuring_since()
        first = self.typed("build", at=noon(1))
        self.log_of("quiet", first, self.step("built", usd=10.0), *[line() for line in lines])
        return self.stamp

    def closing(self, at, **times):
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=4.0))
        self.handed(at, **times)
        self.check()
        closing = self.handoffs()[0]["closing"]
        return {field: closing[field] for field in ("steps", "usd")}

    def handing_off(self):
        return self.old(lambda: self.typed("hand off"), lambda: self.step("records", tool=True, usd=1.0),
                        lambda: self.step("handed over", usd=0.25))

    def test_pings_after_the_handoff_are_not_its_closing(self):
        at = self.handing_off()
        self.add("quiet", self.agent(PING), self.step("CacheWarmed", usd=0.5),
                 self.agent(PING), self.step("CacheWarmed", usd=0.5))
        self.assertEqual(self.closing(at), {"steps": 2, "usd": 1.25})

    def test_a_message_after_the_handoff_does_not_replace_its_closing(self):
        at = self.handing_off()
        self.add("quiet", self.agent("a late report"), self.step("noted", usd=0.1))
        self.assertEqual(self.closing(at), {"steps": 2, "usd": 1.25})

    def test_a_report_in_the_middle_of_the_turn_does_not_cut_it(self):
        at = self.old(lambda: self.typed("hand off"), lambda: self.step("records", tool=True, usd=1.0),
                      lambda: self.agent("a worker's report"), lambda: self.step("handing over", tool=True, usd=0.5))
        self.assertEqual(self.closing(at), {"steps": 2, "usd": 1.5})

    def test_it_is_the_last_turn_of_work_not_the_ping_answered_since(self):
        """Eve hands it over while it is idle."""
        at = self.old(lambda: self.agent(PING), lambda: self.step("CacheWarmed", usd=0.5))
        self.assertEqual(self.closing(at), {"steps": 1, "usd": 10.0})

    def long_handing_off(self):
        """Told or begun in the turn before the one that hands over: (that moment, the handover's)."""
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=10.0),
                    self.typed("more"), self.step("on it", tool=True, usd=2.0))
        then = self.tick()
        self.add("quiet", self.step("done", usd=3.0), self.agent("a report"), self.step("records", tool=True, usd=1.0))
        at = self.stamp
        self.add("quiet", self.step("handed over", usd=0.5), self.agent("late"), self.step("noted", usd=9.0))
        return then, at

    def test_from_where_handoff_begin_was_run(self):
        """The reply that ran the command is the first of it."""
        began, at = self.long_handing_off()
        self.assertEqual(self.closing(at, began_at=began.isoformat()), {"steps": 4, "usd": 6.5})

    def test_a_begin_between_two_turns_takes_nothing_from_the_turn_before(self):
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=10.0))
        began = self.tick()
        self.add("quiet", self.typed("hand off"), self.step("records", tool=True, usd=1.0),
                 self.step("handed over", usd=0.5))
        self.assertEqual(self.closing(self.stamp, began_at=began.isoformat()), {"steps": 2, "usd": 1.5})

    def test_when_it_was_told_does_not_change_the_closing(self):
        told, at = self.long_handing_off()
        self.assertEqual(self.closing(at, told_at=told.isoformat()), {"steps": 2, "usd": 1.5})

    def test_a_ping_does_not_count_into_the_new_ones_start(self):
        at = self.handing_off()
        self.log_of("next", self.typed("take over"), self.step("", tool=True, usd=1.0), self.agent(PING),
                    self.step("CacheWarmed", usd=0.5), self.step("I have it.", usd=4.0))
        self.handed(at)
        self.check()
        start = self.handoffs()[0]["start"]
        self.assertEqual((start["steps"], start["usd"]), (2, 5.0))

    def test_a_handover_to_a_session_that_had_run_is_on_the_day_of_the_handover(self):
        at = self.handing_off()
        self.log_of("next", self.step("old work", at=noon(2)), self.typed("take over", at=at),
                    self.step("I have it.", usd=4.0))
        self.handed(at)
        self.check()
        self.assertEqual(len(self.handoffs()), 1)
        self.assertEqual((self.handoffs()[0]["start"], self.handoffs()[0]["closing"]["steps"]), (None, 2))


class Times(Case):
    def test_each_lead_and_each_handoff_carry_the_four_times(self):
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=1.0))
        at = self.stamp
        self.log_of("next", self.typed("take over"), self.step("I have it.", usd=4.0))
        times = {"told_at": noon(2).isoformat(), "reminded_at": None, "top_at": noon(1).isoformat(), "began_at": None}
        self.handed(at, told_at=times["told_at"], top_at=times["top_at"])
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        state["handoff"] = {ME: {field: value for field, value in times.items() if value}}
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        leads = {lead["id"]: lead for lead in day["leads"]}
        self.assertEqual((leads[ME]["handoff"], leads[NEXT]["handoff"]), (times, None))
        self.assertEqual({field: leads[NEXT]["handoffs"][0][field] for field in times}, times)
        current = {lead["id"]: lead for lead in self.current()["leads"]}
        self.assertEqual((current[ME]["handoff"], current[NEXT]["handoff"]), (times, None))


class Days(Case):
    def test_the_first_check_writes_no_day_total_of_only_some_leads(self):
        """`gone` spent 100 yesterday and stopped before the measurement was installed."""
        self.log_of("gone", self.step("a", at=noon(1), usd=100.0))
        del self.listed["gone"]
        self.stamp = noon(1)
        self.log_of("quiet", self.step("a", usd=1.0))
        self.check()
        self.check()
        self.assertFalse(self.day(1).exists())
        self.assertEqual(len(self.steps(1)), 1)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--date", noon(1).date().isoformat()]), 0)
        self.assertIn("partial", out.getvalue())

    def test_a_log_first_seen_later_adds_nothing_to_a_written_day(self):
        self.measuring_since()
        self.log_of("quiet", self.step("a", at=noon(1), usd=1.0))
        self.check()
        written = self.day(1).read_bytes()
        self.stamp = noon(1)
        self.log_of("woken", self.step("a", usd=5.0))
        self.check()
        self.assertEqual(self.day(1).read_bytes(), written)
        self.assertEqual({step["id"]: step.get("late") for step in self.steps(1)},
                         {ME: None, "durable-woken": True})

    def test_a_day_is_the_local_one_though_the_log_writes_utc(self):
        self.measuring_since()
        early = datetime.combine(noon(1).date(), time(0, 30)).astimezone()
        line = json.loads(self.step("a", at=early))
        line["timestamp"] = early.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self.log_of("quiet", json.dumps(line))
        self.check()
        self.assertEqual([step["at"][:10] for step in self.steps(1)], [noon(1).date().isoformat()])

    def test_a_day_without_data_says_so(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--date", "2020-01-01"]), 0)
        self.assertIn("no data", out.getvalue())

    def test_another_programs_file_in_daily_is_not_deleted(self):
        self.log_of("quiet", self.step("a"))
        (self.home / "daily").mkdir(parents=True)
        theirs = self.day(91).with_suffix(".workers.json")
        theirs.write_text("{}", encoding="utf-8")
        self.check()
        self.assertTrue(theirs.exists())


class CompactionCase(Case):
    """A lead compacted in place: a row of the day file with its size before and after and its cost in parts."""
    PARTS = ("audit", "compaction", "harness", "after")

    def compaction(self, usd=1.0, at=None, **more):
        usage = {"usage": {"input": 2, "cacheRead": 0, "cacheWrite": 150_000, "output": 3000, "cost": {"total": usd}}}
        return self.line(at, "compaction", **{"summary": "s", "tokensBefore": 385_000, **(usage if usd is not None else {}), **more})

    def harness(self, usd, at=None):
        return self.line(at, "custom", customType="model_usage", data={"source": "refine", "usage": {
            "input": 2, "cacheRead": 0, "cacheWrite": 20_000, "output": 90, "cost": {"total": usd}}})

    def noted(self, **times):
        self.settings()
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        state["handoff"] = {ME: {field: at.isoformat() for field, at in times.items()}}
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def data(self, days_ago=1):
        return json.loads(self.day(days_ago).read_text(encoding="utf-8"))

    def rows(self, days_ago=1):
        self.check()
        return next(lead for lead in self.data(days_ago)["leads"] if lead["id"] == ME).get("compactions")

    def usd(self, row):
        return [row[part] and row[part]["usd"] for part in self.PARTS]


class Compactions(CompactionCase):
    def begun(self):
        """Yesterday: a signal, two replies of audit, the one that ran `compact begin`, and the end of that turn."""
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=10.0))
        told = self.tick()
        self.add("quiet", self.agent("CacheWarmer: compact signal\nYour context is 381k."),
                 self.step("audit", tool=True, usd=0.5), self.step("", tool=True, usd=0.25))
        began = self.tick()
        self.add("quiet", self.step("compacting", usd=0.25))
        return told, began

    def after(self, *more):
        self.add("quiet", *more, self.agent(COMPACTED), self.step("", tool=True, read=40_000, usd=0.5),
                 self.step("I have read them.", read=50_000, usd=0.125), self.step("on", read=60_000, usd=50.0))

    def test_a_begun_one_has_its_four_parts_from_the_signal_to_the_first_reply_with_text(self):
        told, began = self.begun()
        self.add("quiet", self.compaction(1.0))
        at = self.stamp
        self.after(self.harness(0.25), self.harness(0.5))
        self.add("quiet", self.harness(7.0, at=at + timedelta(minutes=4)))           # not of the compaction any more
        self.noted(told_at=told, compact_began_at=began)
        [row] = self.rows()
        self.assertEqual(self.usd(row), [1.0, 1.0, 0.75, 0.625])
        self.assertEqual({field: row[field] for field in row if field not in self.PARTS}, {
            "id": ME, "at": at.isoformat(), "began_at": began.isoformat(), "unbegun": False, "context_before": 385_000,
            "context_after": 41_002, "check": None, "usd": 3.375, "asked_after": []})
        self.assertEqual((row["audit"]["from"], row["audit"]["at"], row["audit"]["steps"]), ("told_at", told.isoformat(), 3))
        total = self.data()["total"]["compactions"]
        self.assertEqual([total[field] for field in ("count", "unbegun", "counted", "median_usd")], [1, 0, 1, 3.375])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--date", noon(1).date().isoformat()]), 0)
        self.assertIn("compactions: 1, median $3.38 of audit + compaction + harness + after of 1, 0 of them", out.getvalue())

    def audit_after(self, *messages, field="told_at"):
        """The word is noted, these messages come and are answered in a turn of its own, a later turn runs `compact begin`."""
        self.day(1).unlink(missing_ok=True)
        (self.home / "state/offsets.json").unlink(missing_ok=True)
        (self.home / "daily" / f"{noon(1).date()}.steps.jsonl").unlink(missing_ok=True)
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1)), self.step("built", usd=10.0))
        told = self.tick()
        for text in messages:
            self.add("quiet", self.agent(text), self.step("", tool=True, usd=0.5), self.step("", tool=True, usd=0.5),
                     self.step("audited", usd=0.5))
        self.add("quiet", self.agent("a report"), self.step("", tool=True, usd=0.25))
        began = self.tick()
        self.add("quiet", self.step("compacting", usd=0.25), self.compaction())
        self.after()
        self.noted(**{field: told, "compact_began_at": began})
        [row] = self.rows()
        return row["audit"]["from"], row["audit"]["steps"], row["audit"]["usd"]

    def words(self, name, **settings):
        return cachewarmer.handoff_words(settings, name, 391_000, cachewarmer.local_now())

    def test_a_signal_that_rides_on_a_wake_is_the_start_of_the_audit_as_one_sent_alone_is(self):
        for name, _, field in cachewarmer.HANDOFF_LEVELS:
            for text in (self.words(name), f"{self.words(name)} {WAKE}",
                         f"{self.words(name)} {COMPACTED} CacheWarmer: it is 3:40pm; continue."):
                self.assertEqual(self.audit_after(text, field=field), (field, 5, 2.0), text)
        self.assertEqual(self.audit_after(f"{self.words('reborn')} {WAKE}", field="cold_off_at"), ("cold answer: off", 5, 2.0))

    def test_so_is_one_in_the_owners_own_words(self):
        own = {"plan": "CacheWarmer: at {time} you hold {size} (100%); continue to a good end.\nThen: {program} compact begin"}
        self.settings(handoff_texts=own)
        self.assertEqual(self.audit_after(f"{self.words('plan', handoff_texts=own)} {WAKE}"), ("told_at", 5, 2.0))

    def test_a_wake_after_the_word_still_makes_it_stale_whatever_else_rides_on_it(self):
        stale = ("last message before it", 2, 0.5)
        self.assertEqual(self.audit_after(self.words("plan"), WAKE), stale)
        self.assertEqual(self.audit_after(f"{self.words('plan')} {WAKE}", WAKE), stale)
        self.assertEqual(self.audit_after(f"{COMPACTED} {WAKE}", field="cold_wait_at"), stale)

    def in_turn(self, *lines, **times):
        """The row of a compaction at 12:55 yesterday whose lead worked from 9:00; `lines`: (minute from 10:00, log line)
        beside its replies; `times`: what the state notes, in minutes from 10:00."""
        for kept in ("state/offsets.json", f"daily/{noon(1).date()}.steps.jsonl"):
            (self.home / kept).unlink(missing_ok=True)
        self.day(1).unlink(missing_ok=True)
        self.measuring_since()
        made = [(minute, line(self.ten(minute))) for minute, line in lines]
        log = [line for _, line in sorted(made, key=lambda one: one[0])]
        self.log_of("quiet", *log, first=self.line(self.ten(-61), "session"))
        self.noted(**{field: self.ten(minute) for field, minute in times.items()})
        [row] = self.rows()
        return row

    def ten(self, minutes):
        return noon(1) - timedelta(hours=2) + timedelta(minutes=minutes)

    def work(self, minute, usd, text=""):
        return minute, lambda at: self.step(text, tool=not text, usd=usd, at=at)

    def told(self, minute, name="plan"):
        return minute, lambda at: self.agent(self.words(name), at=at)

    def late(self):
        """A turn from 9:00 to 10:40, then the audit, `compact begin` at 10:50 and the compaction."""
        return [(-60, lambda at: self.typed("build", at=at)), self.work(-30, 8.0), self.work(20, 4.0),
                self.work(40, 2.0, "built"), self.work(45, 0.5), self.work(51, 0.25, "compacting"),
                (55, lambda at: self.compaction(at=at)), self.work(56, 0.125, "read")]

    def test_a_signal_sent_into_a_turn_begins_the_audit_where_it_is_read(self):
        read = self.ten(41).isoformat()
        for more in ([], [(20.5, lambda at: self.typed("and also", at=at))]):
            row = self.in_turn(*self.late(), self.told(41), *more, told_at=0, compact_began_at=50)
            self.assertEqual((row["audit"]["from"], row["audit"]["at"], row["audit"]["usd"]), ("told_at", read, 0.75))
        row = self.in_turn(*self.late(), self.told(41), (43, lambda at: self.typed("and also", at=at)), told_at=0, compact_began_at=50)
        self.assertEqual(row["audit"]["from"], "last message before it")          # written to after it was read

    def test_a_turn_that_the_harness_opened_is_running_before_its_first_reply(self):
        for kind in ("goal_context", "heartbeat_prompt", "agent_message"):
            row = self.in_turn(self.work(-30, 8.0, "built"), (0, lambda at: self.agent("go on", kind, at=at)), *self.late()[2:],
                               self.told(41), told_at=0.1, compact_began_at=50)
            self.assertEqual((row["audit"]["from"], row["audit"]["at"], row["audit"]["steps"], row["audit"]["usd"]),
                             ("told_at", self.ten(41).isoformat(), 2, 0.75), kind)

    def test_a_message_of_an_unknown_kind_right_after_the_signal_puts_its_reading_off_as_a_heartbeat_does(self):
        for kind, read in (("goal_context", 41), ("heartbeat_prompt", 41), ("something_new", 41), ("session_renamed", 0.1)):
            with self.subTest(kind):
                row = self.in_turn(self.work(-30, 8.0, "built"), (0.2, lambda at: self.agent("x", kind, at=at)), *self.late()[2:],
                                   self.told(41), told_at=0.1, compact_began_at=50)
                self.assertEqual((row["audit"]["from"], row["audit"]["at"]), ("told_at", self.ten(read).isoformat()))

    def test_a_signal_sent_after_the_worker_was_started_again_counts_from_when_it_was_sent(self):
        restart = (30, lambda at: self.line(at, "session_state", state={"status": "active"}))
        [turn, first, second, *_], rest = self.late(), self.late()[4:]
        row = self.in_turn(turn, first, second, restart, self.told(41), *rest, told_at=40, compact_began_at=50)
        self.assertEqual((row["audit"]["from"], row["audit"]["at"]), ("told_at", self.ten(40).isoformat()))
        entry, path = {"told_at": self.ten(40).isoformat()}, self.folder / "durable-quiet.jsonl"
        self.assertEqual(cachewarmer.word_before(entry, path, cachewarmer.default_state()["settings"], self.ten(50)),
                         ("told_at", self.ten(40).isoformat()))

    def test_a_signal_sent_while_the_log_shows_no_turn_running_counts_from_when_it_was_sent(self):
        log = [(-60, lambda at: self.typed("build", at=at)), self.work(-30, 8.0, "built"), *self.late()[4:]]
        for more in ([], [self.told(41)]):
            row = self.in_turn(*log, *more, told_at=0, compact_began_at=50)
            self.assertEqual((row["audit"]["from"], row["audit"]["at"]), ("told_at", self.ten(0).isoformat()))

    def test_a_turn_longer_than_the_tail_of_the_log_is_read_back_to_the_signal(self):
        with mock.patch.object(cachewarmer, "LOG_TAIL", 1500):
            row = self.in_turn(*self.late(), self.told(41), told_at=0, compact_began_at=50)
        self.assertEqual((row["audit"]["from"], row["audit"]["at"]), ("told_at", self.ten(41).isoformat()))

    def test_a_signal_not_read_before_compact_begin_is_no_word(self):
        """In every field as if none had been noted, whether its message comes after the compaction or not at all."""
        log = [(-60, lambda at: self.typed("build", at=at)), self.work(-30, 8.0), self.work(20, 4.0),
               self.work(31, 0.25, "compacting"), (55, lambda at: self.compaction(at=at)), self.work(57, 0.125, "read")]
        for after in ([], [self.told(56)]):
            plain = self.in_turn(*log, *after, compact_began_at=30)
            self.assertEqual((plain["audit"]["from"], plain["audit"]["at"], plain["audit"]["usd"]),
                             ("last message before it", self.ten(-60).isoformat(), 12.25))
            self.assertEqual(self.in_turn(*log, *after, told_at=0, compact_began_at=30), plain)
            self.assertEqual(self.data()["total"]["compactions"]["counted"], 1)

    def test_a_higher_signal_not_read_in_time_leaves_the_audit_to_the_first(self):
        row = self.in_turn(*self.late(), self.told(41), self.told(58, "remind"), told_at=0, reminded_at=46, compact_began_at=50)
        self.assertEqual((row["audit"]["from"], row["audit"]["at"]), ("told_at", self.ten(41).isoformat()))

    def test_a_log_that_cannot_be_read_leaves_the_noted_time(self):
        entry = {"told_at": self.ten(0).isoformat()}
        settings = cachewarmer.default_state()["settings"]
        self.assertEqual(cachewarmer.word_before(entry, self.folder / "none.jsonl", settings, self.ten(9)),
                         ("told_at", entry["told_at"]))

    def test_with_no_signal_the_audit_is_the_turn_that_ran_compact_begin(self):
        _, began = self.begun()
        self.add("quiet", self.typed("go on"), self.step("compacting now", usd=2.0), self.compaction())
        self.after()
        self.noted(compact_began_at=began)
        [row] = self.rows()
        self.assertEqual((row["audit"]["from"], row["audit"]["usd"]), ("last message before it", 3.0))

    def test_without_compact_begin_it_is_marked_and_its_audit_is_the_turn_that_ended_in_it(self):
        told, _ = self.begun()
        self.add("quiet", self.typed("compact now"), self.step("closing", tool=True, usd=0.5), self.step("ok", usd=0.25),
                 self.compaction())
        self.after()
        at = self.stamp
        for times in ({}, {"told_at": told}, {"compact_began_at": told - timedelta(hours=2)},       # one begun and not done
                      {"compact_began_at": at + timedelta(minutes=1)}):
            self.noted(**times)
            self.day(1).unlink(missing_ok=True)
            (self.home / "state/offsets.json").unlink(missing_ok=True)
            [row] = self.rows()
            self.assertEqual((row["unbegun"], row["began_at"], row["audit"]["usd"]), (True, None, 0.75), times)
        self.assertEqual(self.data()["total"]["compactions"]["unbegun"], 1)

    def test_a_part_the_log_lacks_is_null(self):
        self.measuring_since()
        self.log_of("quiet", self.compaction(None, at=noon(1), tokensBefore=None), first=self.line(noon(1), "session"))
        self.log_of("other", self.step("a", at=noon(1)))                                   # the day has a file
        [row] = self.rows()
        self.assertEqual({field: row[field] for field in row if field not in ("at", "harness")}, {
            "id": ME, "began_at": None, "unbegun": True, "context_before": None, "context_after": None, "audit": None,
            "compaction": None, "after": None, "check": None, "usd": 0.0, "asked_after": []})
        self.assertEqual(row["harness"]["usd"], 0.0)                                       # known: it ran nothing
        total = self.data()["total"]["compactions"]
        self.assertEqual((total["count"], total["counted"], total["median_usd"]), (1, 0, None))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cachewarmer.main(["daily", "--date", noon(1).date().isoformat()])
        self.assertIn("compactions: 1, none priced, 1 of them", out.getvalue())

    def test_no_usage_keeps_the_other_parts_and_no_text_reply_yet_is_null_not_a_part_of_it(self):
        self.begun()
        self.add("quiet", self.compaction(None, tokensBefore="many"), self.step("", tool=True, read=40_000, usd=0.5))
        [row] = self.rows()
        self.assertEqual(self.usd(row), [1.0, None, 0.0, None])
        self.assertEqual((row["context_before"], row["context_after"], row["usd"]), (301_002, 41_002, 1.0))

    def test_a_ping_is_no_part_of_it_nor_its_first_reply(self):
        self.begun()
        self.add("quiet", self.compaction(), self.agent(PING), self.step("CacheWarmed", read=0, write=60_000, usd=9.0))
        self.after()
        [row] = self.rows()
        self.assertEqual((row["after"]["usd"], row["context_after"]), (0.625, 60_002))

    def test_two_in_a_day_each_have_their_own_though_the_state_keeps_the_last(self):
        told, began = self.begun()
        self.add("quiet", self.compaction(1.0))
        self.after()
        self.noted(told_at=told, compact_began_at=began)
        self.check()                                         # a check between the two reads the first and what the state says
        self.day(1).unlink()
        self.add("quiet", self.typed("again"), self.step("audit", tool=True, usd=0.75))
        second = self.tick()
        self.noted(told_at=told, compact_began_at=second)
        self.add("quiet", self.compaction(2.0))
        self.after()
        rows = self.rows()
        self.assertEqual([(row["began_at"], row["audit"]["from"], self.usd(row)) for row in rows],
                         [(began.isoformat(), "told_at", [1.0, 1.0, 0.0, 0.625]),
                          (second.isoformat(), "last message before it", [0.75, 2.0, 0.0, 0.625])])
        self.day(1).unlink()                                 # the log is read again from its start: still two, the same
        offsets = json.loads((self.home / "state/offsets.json").read_text(encoding="utf-8"))
        offsets[ME]["head"] = "another"
        (self.home / "state/offsets.json").write_text(json.dumps(offsets), encoding="utf-8")
        self.assertEqual(self.rows(), rows)

    def test_a_first_reply_days_after_and_an_audit_days_before_are_in_the_row(self):
        """The machine was off, or the lead idle, over a weekend: no check ran in between."""
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(9)), self.step("", tool=True, usd=0.25),
                    self.step("built", usd=0.5, at=noon(8)), self.compaction(1.0, at=noon(5)),
                    self.step("", tool=True, usd=0.5, read=40_000, at=noon(2)), self.step("read", usd=0.4, at=noon(1)))
        [row] = self.rows(5)
        self.assertEqual((self.usd(row), row["usd"], row["context_after"]), ([0.75, 1.0, 0.0, 0.9], 2.65, 41_002))
        self.assertEqual(self.data(5)["total"]["compactions"]["counted"], 1)

    def test_one_just_before_midnight_is_completed_in_the_written_file_and_nothing_else_of_it_changes(self):
        self.measuring_since()
        at = noon(1) + timedelta(hours=11, minutes=58)
        self.log_of("quiet", self.typed("build", at=at - timedelta(minutes=2)), self.step("built", usd=0.5),
                    self.compaction(1.0, at=at))

        def rows(minutes):
            with mock.patch.object(cachewarmer, "local_now", lambda: at + timedelta(minutes=minutes)):
                self.check()
            return self.data()["leads"][0]["compactions"]
        self.assertEqual(self.usd(rows(2.5)[0]), [0.5, 1.0, None, None])                    # written at 00:00:30
        written = self.data()
        self.add("quiet", self.harness(0.25, at=at + timedelta(minutes=2, seconds=50)),
                 self.step("", tool=True, usd=0.4, at=at + timedelta(minutes=5)))
        self.assertEqual(self.usd(rows(10)[0]), [0.5, 1.0, 0.25, None])
        self.add("quiet", self.step("read", usd=0.3, at=at + timedelta(minutes=12)),
                 self.typed("again"), self.step("more", usd=5.0), self.compaction(2.0))      # not the newest one any more
        [row] = rows(30)
        self.assertEqual((self.usd(row), row["usd"]), ([0.5, 1.0, 0.25, 0.7], 2.45))
        now = self.data()
        self.assertEqual((now["total"]["compactions"]["counted"], now["total"]["compactions"]["median_usd"]), (1, 2.45))
        for data in (written, now):
            del data["leads"][0]["compactions"], data["total"]["compactions"]
        self.assertEqual(now, written)
        with mock.patch.object(cachewarmer, "compactions_of", side_effect=AssertionError("it is over: not looked at again")):
            before = self.day(1).read_bytes()
            self.assertEqual(rows(45), [row])
        self.assertEqual(self.day(1).read_bytes(), before)
        self.assertNotIn("measurement failed", (self.home / "cachewarmer.log").read_text(encoding="utf-8"))

    def test_a_day_with_none_has_no_such_fields(self):
        self.measuring_since()
        self.log_of("quiet", self.step("a", at=noon(1)))
        self.assertIsNone(self.rows())
        self.assertNotIn("compactions", self.data()["total"])


class CheckAndAsked(CompactionCase):
    """What the checks for lost facts before a compaction cost, and what was typed after it."""
    KEY = "sk-ant-" + "api03-" + "aB3dE6gH9k" * 4

    def checked(self, *checks, **times):
        """The handoff entry holds these checks, each (when it started, its dollars)."""
        self.noted(**times)
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        state["handoff"].setdefault(ME, {})["compact_checks"] = [{"at": at.isoformat(), "usd": usd} for at, usd in checks]
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def compacted(self, *after, at=None):
        """A lead compacted yesterday at noon (or `at`), and its log after that."""
        self.measuring_since()
        at = at or noon(1)
        self.log_of("quiet", self.typed("build", at=at - timedelta(minutes=10)), self.step("built", usd=0.5),
                    self.compaction(1.0, at=at), self.step("I have read them.", read=50_000, usd=0.25), *after)
        return at

    def asked(self):
        return [row["asked_after"] for row in self.rows()]

    def line_of_daily(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--date", noon(1).date().isoformat()]), 0)
        return next(line for line in out.getvalue().splitlines() if line.startswith("compactions: "))

    def test_the_checks_before_a_compaction_are_a_part_of_its_cost(self):
        at = self.compacted()
        self.checked((at - timedelta(minutes=9), 0.21), (at - timedelta(minutes=5), None), (at - timedelta(minutes=2), 0.1))
        [row] = self.rows()
        self.assertEqual((row["check"], self.usd(row), row["usd"]), ({"usd": 0.31}, [0.5, 1.0, 0.0, 0.25], 2.06))
        total = self.data()["total"]["compactions"]
        self.assertEqual((total["counted"], total["median_usd"]), (1, 2.06))
        self.assertIn("check for lost facts", total["note"])
        self.assertIn("check for lost facts", self.line_of_daily())
        self.assertNotIn("0.31", self.log())

    def test_with_no_check_or_no_known_cost_all_is_as_before(self):
        at = self.compacted()
        self.checked((at - timedelta(minutes=9), None), (at + timedelta(minutes=9), 0.4))       # and one after it
        [row] = self.rows()
        self.assertEqual((row["check"], row["usd"]), (None, 1.75))
        self.assertEqual(self.data()["total"]["compactions"], {
            "count": 1, "unbegun": 1, "counted": 1, "median_usd": 1.75, "note": cachewarmer.COMPACTION_COST})
        self.assertEqual(self.line_of_daily(), "compactions: 1, median $1.75 of audit + compaction + harness + after of 1, "
                         f"1 of them with no `compact begin`; {cachewarmer.COMPACTION_COST}")

    def test_two_22_minutes_apart_have_each_its_own_check_and_its_own_messages(self):
        at, later = noon(1), noon(1) + timedelta(minutes=22)
        self.compacted()
        self.add("quiet", self.typed("one"), self.compaction(2.0, at=later), self.step("read", usd=0.25), self.typed("two"))
        self.checked((at - timedelta(minutes=3), 0.21), (later - timedelta(minutes=3), 0.1))
        rows = self.rows()
        self.assertEqual([(row["check"], row["asked_after"]) for row in rows], [({"usd": 0.21}, ["one"]), ({"usd": 0.1}, ["two"])])

    def test_the_first_three_that_a_person_typed_in_their_order_however_much_came_after(self):
        long = "word " * 100
        self.compacted(self.agent("a report"), self.typed("first\n\n  of all"), self.agent(PING), self.typed("[T3 Code] do it"),
                       self.typed(long), self.typed("<provider_quota_resumed>"), self.typed("  "), self.typed("third"), self.typed("fourth"),
                       *(self.result(f"r{number}", "x" * 1024 * 1024) for number in range(5)))
        self.assertGreater((self.folder / "durable-quiet.jsonl").stat().st_size, cachewarmer.LOG_TAIL)
        self.assertEqual(self.asked(), [["first of all", long[:200], "third"]])

    def test_nobody_typed_is_empty_and_a_log_that_is_gone_is_null(self):
        self.compacted(self.agent("a report"))
        self.assertEqual(self.asked(), [[]])
        (self.folder / "durable-quiet.jsonl").unlink()
        marks = json.loads((self.home / "state/offsets.json").read_text(encoding="utf-8"))
        date = noon(1).date().isoformat()
        self.assertIsNone(cachewarmer.day_data(date, marks, cachewarmer.load_state())["leads"][0]["compactions"][0]["asked_after"])

    def test_keys_are_masked_before_the_cut_and_words_stay(self):
        plain = "see https://github.com/acme-internal/cachewarmer/issues/34"
        edge = "ab " * 63 + "x"                              # 190 characters: the key would be cut in two
        self.compacted(self.typed(f"use {self.KEY} for it"), self.typed(edge + " " + self.KEY + " end"), self.typed(plain))
        [[first, second, third]] = self.asked()
        self.assertEqual((first, third), ("use *** for it", plain))
        self.assertTrue(second.startswith(edge + " ***"), second)
        for path in self.home.rglob("*"):
            if path.is_file():
                self.assertNotIn(self.KEY[:12], path.read_text(encoding="utf-8"), path)
        for name in ("cachewarmer.log", "state/current.json", "state/offsets.json", "state.json"):
            if (self.home / name).exists():
                self.assertNotIn("acme-internal", (self.home / name).read_text(encoding="utf-8"), name)

    def test_what_is_masked_and_what_is_not(self):
        mixed = "aB3dE6gH9k" * 3
        for text, shown in ((f"ghp_{mixed}, ok", "***, ok"), (f"github_pat_{mixed} ok", "*** ok"), ("AKIA" + "Q7" * 8, "***"),
                            ("xoxb-" + "12-ab-cd", "***"), (f"Authorization: Bearer {mixed}", "Authorization: Bearer ***"),
                            (f"Bearer {mixed}", "Bearer ***"), ("eyJ" + "hbGci.eyJz.c2ln", "***"), ("KEY" + "=abc go", "KEY=*** go"),
                            ("token" + ": abc go", "token: *** go"), ("DB_PASSWORD" + "='a b' go", "DB_PASSWORD=*** go"),
                            ('{"apiKey"' + ': "abc", "n": 1}', '{"apiKey": ***, "n": 1}'),
                            ("https://bob" + ":pw@host.com/a", "https://bob:***@host.com/a"),
                            (f"https://x.com/d/{mixed}/edit", "https://x.com/d/***/edit"), (f"it is {mixed}.", "it is ***."),
                            ("\u5bc6\u94a5" + self.KEY + "\u3002", "\u5bc6\u94a5***\u3002")):
            self.assertEqual(cachewarmer.masked(text), shown)
        for text in ("B219 OK", f"T{'-'}378 by 2026-12-23T10:15:00+08:00", "the bearer of news", "the password is wrong", "monkey: 3",
                     "tokens: 205k", "C:/Users/me/projects/webshop-41/main/tests/test_checkout.py", "getTheNameOfTheDayFile",
                     "session 0a1b2c3d-4e5f-7a6b-8c7d-9e8f0a1b2c3d", "\u4eca\u65e5\u306f\u3001caf\u00e9"):
            self.assertEqual(cachewarmer.masked(text), text)

    def test_short_names_and_bold_ones_and_keys_without_a_digit_are_masked_too(self):
        value = "hunter" + "2x9"
        self.compacted(self.typed(f"use DB_PASS={value} and smtp pass: {value} ok"),
                       self.typed(f"**password**: {value}, and sk-" + "abcdefghijklmnop"))
        self.assertEqual(self.asked(), [["use DB_PASS=*** and smtp pass: *** ok", "**password**: ***, and ***"]])
        for name in ("pass", "PASS", "pw", "passcode", "PIN", "MYSQLPASS", "dbPass", "`pw`", "__pass__", "DB_PW", "secret"):
            for join in ("=", ": ", " = ", " := ", " is ", " -> ", " | "):
                self.assertEqual(cachewarmer.masked(f"{name}{join}{value} ok"), f"{name}{join}*** ok")
        for text, shown in ((f"the token is {value}.", "the token is ***."), (f"**password:** {value} ok", "**password:** *** ok"),
                            ("pw: `a b` ok", "pw: *** ok"), ("Bearer " + "abcdefghijkl", "Bearer ***")):
            self.assertEqual(cachewarmer.masked(text), shown)
        for text in ("bypass: 3, compass: 4, spin: 2", "the tests pass now, 12 of 12", "the pass is done", f"the key is T{'-'}378",
                     "the token is 2026-12-23T10:15", "the key is https://x.com/issues/34", "sk-learn", "Bearer authentication"):
            self.assertEqual(cachewarmer.masked(text), text)

    def test_a_password_after_is_and_a_colon_or_some_words_after_its_name_is_masked_too(self):
        value, words = "Hunter" + "2x9", "correct" + " horse"
        shown = {f"{before}{given}{after}": f"{before}***{after}" for before, given, after in (
            ("my password is: ", value, ""), ("the pw is: ", value, ""), ("my api key is: ", "ab12" + "cd34", ""),
            ("the password was: ", value, ""), ("my PIN is: ", "48" + "21", ""), ("password is = ", value, ""),
            ("password is: ", f'"{words}"', " ok"), ("password here: ", value, ""), ("Password (new): ", value, ""),
            ("my password for the shop is ", value, ""), ("the passwords are: ", "abc", " ok"), ("my api keys are: ", "abc", " ok"),
            ("the password is: ", "wrong", ""), ("Password(new): ", value, ", ok"),
            ("**Password** (new) = ", value, "."), ("the password for the shop was ", f'"{words} 9"', " ok"),
            ("password for my new shop is: ", value, ""), ("password for https://x.com:8080/a is ", value, ""),
            ("password for shop 2: it is ", value, ""), ("the password for St. Gallen is ", value, ""),
            ("my password for Dr. Smith is: ", value, ""), ("password (Mr. Smith): ", value, ""), ("password no. 2: ", value, ""),
            ("password for the shop etc. is ", value, ""), ("password for J. R. Smith was ", value, ""),
            ("password (e.g. shop) is ", value, ""), ("password for the U.S. shop is ", value, ""),
            ("password for my shop. is ", value, ""), ("password for Acme Corp. = ", value, ""))}
        shown |= {f"password is:{value} ok": "password *** ok", f"password is:\n{value} ok": "password is: *** ok",
                  f"password for the shop: db2_password = '{words} 1' ok": "password for the shop: *** = *** ok"}
        for text, masked in shown.items():
            with self.subTest(text=text):
                self.assertEqual(cachewarmer.masked(text), masked)
        kept = ("the password is wrong", "the pass is done", f"the key is T{'-'}378", "the token is 2026-12-23T10:15", "bypass: 3",
                "the tests pass now, 12 of 12", "I changed the password. Version is 3", "I changed the password today. Version is 3",
                "I changed the password today. version is 3", "I lost the password again! Version is 3", "is the password lost? Is 3 ok",
                "the password (is it new?) Version is 3", "see the password page https://x.com:80/issues/34",
                "the password test C:/shop/test_3.py")
        for text in kept:
            with self.subTest(text=text):
                self.assertEqual(cachewarmer.masked(text), text)
        # a value may be the name of the next one, which is masked then too, and a long run is masked whole
        for text, masked in ((f"the credentials are:\npassword: {value}\nuser: max", "the credentials are: *** *** user: max"),
                             (f"the secrets are:\nDB_PASS: {value}\nAPI_KEY: ab12" + "cd34", "the secrets are: *** *** API_KEY: ***"),
                             ("the api keys are:\nSTRIPE_KEY = ab12" + "cd34", "the api keys are: *** = ***"),
                             (f"the credentials are: password {value}", "the credentials are: *** ***"),
                             ("my api key is: key: ab12" + "cd34", "my api key is: *** ***"),
                             (f"the token is: Bearer {value}", "the token is: Bearer ***"),
                             ("the key is: password is: abc", "the key is: *** is: ***"),
                             (f"--password is: {value}", "--password *** ***"), (f"PIN {value}={value}", "PIN ***"),
                             (f"password was:{value},password is: abc", "password *** is: ***")):
            with self.subTest(text=text):
                self.assertEqual(cachewarmer.masked(text), masked)
        # a known key counts as `***` for what stands around it, however long it is
        known = "sk-" + "a1" * 40
        for text, masked in ((f"API_KEY={known} {value}", "API_KEY=*** ***"), (f"token:{known} {value}", "token:*** ***"),
                             (f"password_{known}: {value}", "password_***: ***"), (f"password is {known},{value}", "password is ***"),
                             (f"password is:{known} {value}", "password is:*** ***")):
            with self.subTest(text=text):
                self.assertEqual(cachewarmer.masked(text), masked)
        for heading in ("credentials:", "my passwords:", "the credentials are:", "secrets =", "token: Bearer", "password for the shop:"):
            for named in ("password: ", "password:", "password is: ", "password is:", "password is ", "password ", "passwords are: ",
                          "PIN is: ", "PIN: ", "password (new): ", "password(new): ", "password for the shop is ", "**password**: ",
                          "password here: ", "DB_PASS=", "api_key: ", "api key is: ", "--token ", '"password": '):
                for between in ("\n", " "):
                    with self.subTest(heading=heading, named=named, between=between):
                        self.assertNotIn(value, cachewarmer.masked(f"{heading}{between}{named}{value}\nthanks"))
        self.compacted(self.typed(f"hi\r\n\r\nmy password for the shop is {value}\nthanks"), self.typed("fix the password\nversion is 3"),
                       self.typed(f"password:\n{value}"))
        self.assertEqual(self.asked(), [["hi my password for the shop is *** thanks", "fix the password version is 3", "password: ***"]])
        self.compacted(self.typed(f"the credentials are:\npassword: {value}\nuser: max"))
        (self.home / "daily").joinpath(self.day(1).name).unlink()
        self.assertEqual(self.asked(), [["the credentials are: *** *** user: max"]])

    def test_a_commit_s_id_stays_and_a_key_beside_it_does_not(self):
        commit, site = "a8a5b17d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b", "https://github.com/acme-internal/cachewarmer"
        texts = [f"see {site}/commit/{commit}", f"commit {commit}", f"commits {commit} and {commit}, ok"]
        self.compacted(*map(self.typed, texts))
        self.assertEqual(self.asked(), [texts])
        for text in (f"{site}/pull/34/commits/{commit}", f"{site}/compare/{commit}...{commit}", f"{site}/compare/main...{commit}",
                     f"{site}/blob/{commit}/README.md#L3", f"revert `{commit}`", f"the commit is {commit}.",
                     f"https://raw.githubusercontent.com/a/b/{commit}/x.py"):
            self.assertEqual(cachewarmer.masked(text), text)
        for text, shown in ((f"token: {commit}", "token: ***"), (f"it is {commit}", "it is ***"),
                            (f"{site}/blob/{commit}/x?token={commit}", f"{site}/blob/{commit}/x?token=***"),
                            (f"commit {commit} with {commit}", f"commit {commit} with ***")):
            self.assertEqual(cachewarmer.masked(text), shown)

    def test_one_typed_the_next_morning_is_added_to_the_written_file_and_nothing_else_changes(self):
        at = self.compacted(at=noon(1) + timedelta(hours=11, minutes=50))
        self.assertEqual(self.asked(), [[]])
        written = self.data()
        self.add("quiet", self.typed("where is my list?", at=at + timedelta(hours=8)), self.step("here", usd=9.0))
        with mock.patch.object(cachewarmer, "log_parts", side_effect=cachewarmer.log_parts) as reads:
            self.assertEqual(self.asked(), [["where is my list?"]])
            count = reads.call_count
            before = self.day(1).read_bytes()
            self.assertEqual(self.asked(), [["where is my list?"]])
            self.assertEqual((self.day(1).read_bytes(), reads.call_count - count), (before, count - 1))    # not read again
        now = self.data()
        now["leads"][0]["compactions"][0]["asked_after"] = []
        self.assertEqual(now, written)
        self.add("quiet", self.typed("and this?"), self.compaction(2.0), self.typed("after the second"))
        self.assertEqual(self.asked(), [["where is my list?", "and this?"]])
        (self.folder / "durable-quiet.jsonl").unlink()
        self.assertEqual(self.asked(), [["where is my list?", "and this?"]])
        self.assertNotIn("measurement failed", self.log())

    def test_one_log_is_read_once_for_all_its_days(self):
        self.measuring_since()
        self.log_of("quiet", self.step("built", at=noon(4)), self.compaction(1.0), self.step("read"))
        self.assertEqual(self.rows(4)[0]["asked_after"], [])
        self.add("quiet", *(line for days in (3, 2) for line in (
            self.typed("late"), self.step("built", at=noon(days)), self.compaction(1.0), self.step("read"))), self.typed("last"))
        reads, parts = [], cachewarmer.log_parts
        with mock.patch.object(cachewarmer, "log_parts", lambda path: (reads.append(1) or part for part in parts(path))), \
                mock.patch.object(cachewarmer, "harness_goal", return_value=False), \
                mock.patch.object(cachewarmer, "last_write", return_value=None), \
                mock.patch.object(cachewarmer, "model_of", return_value=None), \
                mock.patch.object(cachewarmer, "context_of", return_value=None), \
                mock.patch.object(cachewarmer, "last_use", return_value=cachewarmer.local_now()), \
                mock.patch.object(cachewarmer, "after_compaction", return_value=(False, None)), \
                mock.patch.object(cachewarmer, "cache_used", return_value=None):       # the row's own looks back are not of these
            self.assertEqual(self.rows(2)[0]["asked_after"], ["last"])
        self.assertEqual(len(reads), 1)
        self.assertEqual([self.data(days)["leads"][0]["compactions"][0]["asked_after"] for days in (4, 3)], [["late"], ["late"]])

    def test_a_row_of_the_version_before_stays_as_it_is(self):
        self.compacted()
        self.check()
        data = self.data()
        del data["leads"][0]["compactions"][0]["asked_after"], data["leads"][0]["compactions"][0]["check"]
        self.day(1).write_text(json.dumps(data), encoding="utf-8")
        self.add("quiet", self.typed("late"), self.step("yes"))
        self.check()
        self.assertEqual(self.data(), data)

    def test_a_row_completed_with_its_log_unreadable_keeps_its_messages(self):
        """The first reply with text was read by one check; the next, which completes the row, cannot open the log."""
        self.measuring_since()
        self.log_of("quiet", self.step("built", at=noon(1)), self.compaction(1.0), self.typed("one"))
        self.assertEqual(self.asked(), [["one"]])
        self.add("quiet", self.step("read", usd=0.25), self.typed("two"))
        with mock.patch.object(cachewarmer, "log_parts", lambda path: iter(())):
            [row] = self.rows()
        self.assertEqual((row["after"]["usd"], row["asked_after"]), (0.25, ["one"]))
        self.assertEqual(self.asked(), [["one", "two"]])     # it opens again: what was missed is added


class SavedCompactions(CompactionCase):
    """Two made logs of leads, in the form of real ones (tests/logs): one the harness refined after, one it did not."""

    def saved(self, name, **times):
        """The day file's row for this log, read at noon of the day after its compaction."""
        lines = (ROOT / f"tests/logs/compaction_{name}.jsonl").read_text(encoding="utf-8").splitlines()
        at = next(cachewarmer.moment(line["timestamp"].replace("Z", "+00:00")) for line in map(json.loads, lines)
                  if line["type"] == "compaction")
        now = datetime.combine(at.date() + timedelta(days=1), time(12)).astimezone()
        with mock.patch.object(cachewarmer, "local_now", lambda: now):
            self.measuring_since()
            self.log_of("quiet", *lines[1:], first=lines[0])
            if times:
                self.noted(**{field: cachewarmer.moment(value) for field, value in times.items()})
            [row] = self.rows()
        return row

    def test_a_compaction_with_what_the_harness_ran_after_it(self):
        row = self.saved("bbbb2222")
        self.assertEqual([round(usd, 2) for usd in self.usd(row)], [4.09, 2.86, 1.22, 0.91])
        self.assertEqual((row["unbegun"], row["context_before"], row["context_after"]), (True, 340_810, 62_020))
        self.assertEqual(row["asked_after"], [])
        self.assertEqual(row["usd"], round(sum(self.usd(row)), 6))

    def test_a_compaction_that_nothing_followed_but_replies(self):
        row = self.saved("aaaa1111")
        self.assertEqual([round(usd, 2) for usd in self.usd(row)], [1.63, 0.93, 0.0, 0.3])
        self.assertEqual((row["unbegun"], row["context_before"], row["context_after"]), (True, 375_410, 60_020))
        self.assertEqual(row["asked_after"], ["words"])                     # 26 seconds after it, two before it

    def test_the_rebuild_after_it_is_named_compacted(self):
        for name in ("bbbb2222", "aaaa1111"):
            row = self.saved(name)
            at = cachewarmer.moment(row["at"])
            path = next(path for path in (self.home / "daily").glob("*.json") if path.stem == at.date().isoformat())
            [lead] = [lead for lead in json.loads(path.read_text(encoding="utf-8"))["leads"] if lead["id"] == ME]
            self.assertEqual([one["why"] for one in lead["cold"]], ["compacted"], name)
            self.assertGreater(cachewarmer.moment(lead["cold"][0]["at"]), at)

    def test_a_saved_log_whose_model_changed_with_no_line_that_says_so(self):
        lines = (ROOT / "tests/logs/model_cccc3333.jsonl").read_text(encoding="utf-8").splitlines()
        at = cachewarmer.moment(json.loads(lines[-1])["timestamp"].replace("Z", "+00:00"))
        with mock.patch.object(cachewarmer, "local_now", lambda: at + timedelta(minutes=5)):
            self.log_of("quiet", *lines[1:], first=lines[0])
            self.check()
        path = self.home / "daily" / f"{at.date().isoformat()}.steps.jsonl"
        steps = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([step["cold"] for step in steps if step["model"] == "claude-opus-5-6" and "cold" in step][:1], ["other model"])

    def test_begun_it_counts_from_the_turn_that_ran_it(self):
        row = self.saved("aaaa1111", compact_began_at="2026-11-17T09:59:00+00:00")
        self.assertEqual((row["unbegun"], row["audit"]["from"]), (False, "last message before it"))
        self.assertEqual(round(row["audit"]["usd"], 2), 1.63)


    def test_a_signal_sent_into_its_long_turn_and_not_read_there_is_no_word(self):
        """The turn ran from 09:48:13 to 09:59:23, with a message of Eve and two of agents that came while it did."""
        began = {"compact_began_at": "2026-11-17T09:59:00+00:00"}
        plain = self.saved("aaaa1111", **began)
        for sent in ("09:48:25", "09:53:25", "09:57:50"):
            for kept in ("state/offsets.json", "daily/2026-11-17.json", "daily/2026-11-17.steps.jsonl"):
                (self.home / kept).unlink(missing_ok=True)
            self.assertEqual(self.saved("aaaa1111", told_at=f"2026-11-17T{sent}+00:00", **began), plain, sent)


class Robust(Case):
    def test_the_compaction_and_refine_requests_are_counted_out_of_context(self):
        usage = {"input": 4, "output": 500, "cacheRead": 0, "cacheWrite": 20_000,
                 "cost": {"input": 4e-5, "output": 0.025, "cacheWrite": 0.25, "total": 0.27504}}
        self.log_of("quiet", self.step("a", usd=1.0), self.line(None, "compaction", usage=usage),
                    self.line(None, "custom", customType="model_usage", data={"source": "refine", "usage": usage}))
        self.check()
        today = self.today()
        self.assertEqual((today["steps"], today["work_steps"], today["rebuilds"]), (1, 1, 0))
        self.assertEqual((today["usd_equiv"]["total"], today["usd_equiv"]["work"]), (1.55008, 1.55008))
        self.assertEqual(today["tokens"]["out"], 1100)
        self.assertEqual([step["context"] for step in self.steps()], [301_002, None, None])
        self.stamp = cachewarmer.local_now()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cachewarmer.main(["daily", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["leads"][0]["context"]["end"], 301_002)

    def models(self, *lines, user=None, own=None):
        """The `model` of each line of a compaction or refine request after a check, with these words in the settings of the
        user and of the session's folder (None: no file)."""
        for kept in (*(self.home / "daily").glob("*"), self.home / "state/offsets.json"):
            kept.unlink(missing_ok=True)
        work, users = self.folder / "work", self.folder / "users"
        files = {users / "settings.json": user, work / ".prime/agent/settings.json": own}
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.unlink(missing_ok=True) if text is None else path.write_text(text, encoding="utf-8")
        cwd = ("\\\\?\\" if os.name == "nt" else "") + str(work)
        self.log_of("quiet", *lines, first=json.dumps({"type": "session", "id": "quiet", "cwd": cwd}))
        with mock.patch.dict(os.environ, {"PRIME_AGENT_CODING_AGENT_DIR": str(users)}):
            self.assertEqual(cachewarmer.check(), 0)
        self.assertEqual({path: path.read_text(encoding="utf-8") if path.exists() else None for path in files}, files)
        log = self.home / "cachewarmer.log"
        self.assertNotIn("measurement failed", log.read_text(encoding="utf-8") if log.exists() else "")
        return [step["model"] for step in self.steps() if step["context"] is None]

    USAGE = {"input": 8, "output": 4101, "cacheRead": 0, "cacheWrite": 53_082, "cost": {"total": 0.4}}

    def test_a_compaction_is_on_the_model_that_primes_settings_name_else_on_the_sessions_own(self):
        sonnet, haiku = (json.dumps({"auxiliaryModel": f"anthropic/{name}"}) for name in ("claude-sonnet-5-6", "claude-haiku-5-5"))
        opus = "claude-opus-5-6"
        lines = self.step("a", model=opus), self.line(None, "compaction", usage=self.USAGE)
        for user, own, model in (
                (sonnet, None, "claude-sonnet-5-6"), (sonnet, haiku, "claude-haiku-5-5"), (None, haiku, "claude-haiku-5-5"),
                (sonnet, '{"compaction": {}}', "claude-sonnet-5-6"), (sonnet, "{half", "claude-sonnet-5-6"),
                (None, None, opus), ("{half", None, opus), ("[1]", "", opus), ('{"auxiliaryModel": 5}', None, opus),
                ('{"auxiliaryModel": "sonnet"}', None, opus), ('{"auxiliaryModel": "anthropic/"}', None, opus),
                ('{"auxiliaryModel": "router/anthropic/x"}', None, "anthropic/x")):
            with self.subTest(user=user, own=own):
                self.assertEqual(self.models(*lines, user=user, own=own), [model])
        self.assertEqual(self.models(lines[1], self.step("a", model=opus)), [None])          # nothing before it: not guessed

    def test_a_refine_request_is_on_the_model_its_line_names_whatever_the_settings_say(self):
        def refined(**more):
            return self.line(None, "custom", customType="model_usage", data={"source": "refine_review", "usage": self.USAGE, **more})
        named = json.dumps({"auxiliaryModel": "anthropic/claude-sonnet-5-6"})
        self.assertEqual(self.models(self.step("a", model="claude-opus-5-6"), refined(modelId="claude-fable-5-2"), refined(),
                                     self.line(None, "branch_summary", usage=self.USAGE), user=named), ["claude-fable-5-2", None, None])

    def test_the_settings_are_read_once_for_a_log_and_only_for_a_compaction(self):
        reply, compaction = self.step("a"), self.line(None, "compaction", usage=self.USAGE)
        with mock.patch.object(cachewarmer, "compacts_on", return_value="x") as asked:
            self.models(reply)
            head = self.folder / "head.jsonl"
            head.write_text(f"{compaction}\n{reply}\n", encoding="utf-8")
            self.assertEqual(cachewarmer.start_tokens(head, cachewarmer.patterns_of(cachewarmer.default_state()["settings"])), 301_002)
            asked.assert_not_called()
            self.assertEqual(self.models(compaction, reply, self.line(None, "compaction", usage=self.USAGE)), ["x", "x"])
        asked.assert_called_once()

    def test_current_json_holds_no_words_of_a_session(self):
        goal = self.folder / "goal.md"
        goal.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.log_of("quiet", self.step("a"))
        with contextlib.redirect_stdout(io.StringIO()):
            cachewarmer.main(["goal", str(goal), "--every", "30", "--id", ME, "--by", "Eve"])
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        state["goals"][ME]["last_reply"] = {"kind": "needs_owner", "text": "the price of the secret thing",
                                            "at": cachewarmer.local_now().isoformat()}
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.check()
        self.assertNotIn("secret thing", (self.home / "state/current.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(self.lead()["goal"]["last_reply"]), ["at", "kind"])

    def test_the_usage_command_limit_holds_when_it_starts_a_child(self):
        old, cachewarmer.USAGE_TIMEOUT = cachewarmer.USAGE_TIMEOUT, 1
        child = "import subprocess,sys; subprocess.run([sys.executable,'-c','import time; time.sleep(6)'])"
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            began = clock.monotonic()
            cachewarmer.read_allowance({"usage_command": [sys.executable, "-c", child]}, cachewarmer.local_now())
            self.assertLess(clock.monotonic() - began, 4)
        finally:
            cachewarmer.USAGE_TIMEOUT = old

    def test_a_stale_reading_is_no_reading(self):
        says = "[usage] UNKNOWN, do not wait on it; last good: [usage] Claude week 30% - STALE: read failed"
        (self.home / "state").mkdir(parents=True, exist_ok=True)
        cachewarmer.read_allowance({"usage_command": [sys.executable, "-c", f"print({says!r})"]}, cachewarmer.local_now())
        self.assertFalse((self.home / "state/usage.json").exists())

    def test_a_bookkeeping_line_between_our_ping_and_its_reply_leaves_it_a_ping(self):
        self.log_of("quiet", self.agent(PING), self.line(None, "custom_message", customType="provider_retry_outcome",
                                                         content="retried"), self.step("CacheWarmed"))
        self.check()
        self.assertEqual([step["kind"] for step in self.steps()], ["ping"])

    def test_a_request_that_failed_with_a_bill_ends_neither_the_turn_nor_the_start_nor_answers_a_ping(self):
        patterns, mark = cachewarmer.patterns_of(cachewarmer.default_state()["settings"]), {}

        def line(minute, role, *content, **more):
            usage = {"input": 5, "output": 5, "cacheRead": 1000, "cacheWrite": 0, "cost": {"total": 0.1}}
            return cachewarmer.measure_line("a", {"type": "message", "timestamp": f"2026-12-23T01:{minute:02}:00Z", "message": {
                "role": role, "content": list(content), **({"usage": usage} if role == "assistant" else {}), **more}}, mark, patterns)
        text, call = {"type": "text", "text": "I will"}, {"type": "toolCall", "id": "t", "name": "bash", "arguments": {}}
        line(1, "user", text)
        first, broken, again = (line(2, "assistant", call), line(3, "assistant", text, stopReason="error"),
                                line(4, "assistant", call))
        self.assertEqual((first["turn"], broken["turn"], again["turn"]), (first["turn"],) * 3)
        self.assertEqual((broken["usd"], mark["start"]["done"]), (0.1, False))
        line(5, "assistant", text, stopReason="error")           # the turn ends in this one: a message opens the next
        line(6, "user", text)
        self.assertEqual(cachewarmer.moment(line(7, "assistant", call)["turn"]), cachewarmer.moment("2026-12-23T01:06:00+00:00"))
        line(8, "user", {"type": "text", "text": PING})
        self.assertEqual([line(9, "assistant", stopReason="error")["kind"], line(10, "assistant", text)["kind"]], ["ping"] * 2)

    def test_what_a_ping_was_billed_is_read_from_its_reply_not_from_a_request_that_failed(self):
        failed, reply = json.loads(self.step("")), json.loads(self.step("CacheWarmed"))
        failed["message"].update(stopReason="error", content=[], usage={"input": 0, "cacheRead": 0, "cacheWrite": 0, "cost": {}})
        self.log_of("quiet", self.agent(PING), json.dumps(reply))
        pings, path = cachewarmer.patterns_of(cachewarmer.default_state()["settings"])[0], self.folder / "durable-quiet.jsonl"
        billed = cachewarmer.ping_billed(path, pings)
        self.assertTrue(billed)
        self.log_of("quiet", self.agent(PING), json.dumps(failed), json.dumps(reply))
        self.assertEqual(cachewarmer.ping_billed(path, pings), billed)

    def test_a_torn_last_line_of_the_steps_file_costs_no_step(self):
        self.log_of("quiet", self.step("a"))
        (self.home / "daily").mkdir(parents=True)
        self.day().with_suffix(".steps.jsonl").write_text('{"id": "x", "at": "20', encoding="utf-8")
        self.check()
        self.assertEqual(len(cachewarmer.load_steps(cachewarmer.local_now().date().isoformat())), 1)

    def test_a_longer_file_with_another_first_line_is_read_again(self):
        self.log_of("quiet", self.step("a"), self.step("b"))
        self.check()
        self.log_of("quiet", self.step("c"), self.step("d"), self.step("e"),
                    first=json.dumps({"type": "session", "id": "another one altogether"}))
        self.check()
        self.assertEqual(len(self.steps()), 5)

    def test_a_check_that_dies_writing_the_steps_reads_those_lines_again(self):
        self.log_of("quiet", self.step("a"))

        def broken(*args):
            raise OSError("disk full")

        old, cachewarmer.save_steps = cachewarmer.save_steps, broken
        try:
            self.check()
        finally:
            cachewarmer.save_steps = old
        self.check()
        self.assertEqual(len(self.steps()), 1)

    def test_a_measurement_that_fails_leaves_the_check_done(self):
        self.log_of("quiet", self.step("a"))

        def broken(*args):
            raise ZeroDivisionError

        old, cachewarmer.measure = cachewarmer.measure, broken
        try:
            self.assertEqual(cachewarmer.check(), 0)
        finally:
            cachewarmer.measure = old
        self.assertIn("measurement failed: ZeroDivisionError",
                      (self.home / "cachewarmer.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
