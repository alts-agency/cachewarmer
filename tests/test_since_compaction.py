"""What a session was told, whether it is compacting and the size it is measured against count only since its last compaction:
in the list, the row as the window draws it, current.json and the day's file. prime-agent is a fake."""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_breaks  # noqa: E402
import test_measure  # noqa: E402
import tray  # noqa: E402

ME, NEXT, ago, noon = test_breaks.ME, test_measure.NEXT, test_breaks.ago, test_measure.noon
request, failed, line = test_breaks.request, test_breaks.failed, test_breaks.line
SIZE_WORDS = ("compact now", "reminded", "told to compact")


def compaction(minutes):
    return line("compaction", minutes, tokensBefore=400_000)


class Case(test_breaks.Case):
    def noted(self, **minutes):
        """What the state notes of the session, by minutes ago."""
        self.put(handoff={ME: {field: ago(when) for field, when in minutes.items()}},
                 registered={ME: {"purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": ago(5000)}})

    def listed(self):
        code, out = self.run_main("list", "--json")
        self.assertEqual(code, 0)
        return next(row for row in json.loads(out)["sessions"] if row["sessionId"] == ME)

    def drawn(self):
        sizes = cachewarmer.context_sizes(cachewarmer.load_state()["settings"])
        said = tray.drawn(self.listed(), "laptop", cachewarmer.local_now(), sizes, None, True)["say"]
        return " | ".join(filter(None, (part["text"] for part in said)))

    def current(self):
        """state/current.json as a 15-minute check leaves it."""
        self.assertEqual(cachewarmer.check(), 0)
        return next(lead for lead in json.loads((self.home / "state/current.json").read_text(encoding="utf-8"))["leads"]
                    if lead["id"] == ME)


class Told(Case):
    def test_what_was_said_before_the_compaction_is_said_nowhere(self):
        for before in ([], [compaction(90)]):
            with self.subTest(compacted=bool(before)):
                self.noted(told_at=3000, reminded_at=2900)
                self.log_is(request(3100, 390_000), *before, request(80, 60_000), request(3, 390_000), written=3)
                handoff, words = self.listed()["handoff"], self.drawn()
                if before:
                    self.assertIsNone(handoff)
                    self.assertNotRegex(words, "reminded|told to compact")
                else:
                    self.assertEqual([bool(handoff[field]) for field in cachewarmer.HANDOFF_TIMES], [True, True, False, False])
                    self.assertIn("reminded ", words)
                self.assertEqual(self.current()["handoff"], handoff)

    def test_one_said_since_is_shown_and_those_from_before_are_null_beside_it_also_far_back_in_the_log(self):
        long = line("message", 70, message={"role": "toolResult", "content": [{"type": "text", "text": "x" * 5 * 1024 * 1024}]})
        for far in ([], [long]):
            self.noted(told_at=20, reminded_at=2900, began_at=2800)
            self.log_is(request(3100, 390_000), compaction(90), *far, request(3, 390_000), written=3)
            told = self.state()["handoff"][ME]["told_at"]
            self.assertEqual(self.listed()["handoff"], {"told_at": told, "reminded_at": None, "top_at": None, "began_at": None})
            self.assertIn("told to compact", self.drawn())
            self.noted(told_at=100, reminded_at=2900)
            self.assertIsNone(self.listed()["handoff"])

    def test_a_log_that_cannot_be_read_leaves_the_times(self):
        self.noted(told_at=100)
        self.sessions({**test_breaks.test_cli.row("quiet", 3), "sessionFile": str(self.folder / "none.jsonl")})
        self.assertTrue(self.listed()["handoff"]["told_at"])


class Compacting(Case):
    def test_the_row_says_compacting_for_the_hour_after_compact_begin(self):
        for context, word in ((460_000, "compact now"), (430_000, "reminded"), (390_000, "reminded")):
            for began, lines, said in ((10, [], "compacting"), (61, [], word), (10, [compaction(5)], None),
                                       (10, [compaction(20)], "compacting")):
                with self.subTest(context=context, began=began, compactions=len(lines)):
                    self.noted(told_at=15, reminded_at=14, compact_began_at=began)
                    self.log_is(request(200, context), *lines, request(3, context), written=3)
                    words = self.drawn()
                    if said == "compacting":
                        self.assertIn("compacting", words)
                        self.assertNotRegex(words, "|".join(SIZE_WORDS))
                    else:
                        self.assertNotIn("compacting", words)
                        self.assertIn(said or ("compact now" if context > 450_000 else ""), words)
                    self.assertEqual(self.listed().get("handing_off"), "compacting" if said == "compacting" else None)

    def test_a_later_handoff_begin_says_handing_off_and_a_small_one_says_nothing(self):
        self.log_is(request(3, 460_000), written=3)
        self.noted(compact_began_at=10, began_at=5)
        self.assertIn("handing off", self.drawn())
        self.noted(compact_began_at=5, began_at=10)
        self.assertIn("compacting", self.drawn())
        self.log_is(request(3, 100_000), written=3)
        self.assertNotIn("compacting", self.drawn())


class Start(Case):
    LINES = (request(400, 150_000), compaction(300), failed(290), request(280, 60_000), request(55, 120_000))

    def test_a_compacted_lead_is_measured_against_its_first_request_since(self):
        for lines, start, told in ((self.LINES, 60_000, True), ((self.LINES[0], *self.LINES[2:]), 150_000, False)):
            with self.subTest(start=start):
                self.forget()
                (self.home / "state.json").unlink(missing_ok=True)
                self.put(settings={"limit_hours": 1.5})
                self.noted(compacted_at=300)
                self.log_is(*lines, written=55)
                [text] = self.tick()                             # its last keep-warm ping
                self.assertEqual("compact first" in text.lower(), told, text)
                self.assertEqual(self.current()["start_tokens"], start)
                self.assertEqual(self.state()["starts"][ME]["tokens"], 150_000)      # the first turn's, whatever came after

    def test_with_no_request_since_the_compaction_there_is_none(self):
        self.log_is(*self.LINES[:3], written=290)
        self.noted()
        self.assertIsNone(self.current()["start_tokens"])
        self.assertEqual(self.state()["starts"][ME]["tokens"], 150_000)

    def test_the_saved_logs_of_two_compactions(self):
        for name, first, since in (("compaction_aaaa1111", 332_910, 60_020), ("compaction_bbbb2222", 280_220, 62_020)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.log_is(*(ROOT / f"tests/logs/{name}.jsonl").read_text(encoding="utf-8").splitlines(), written=5)
            self.noted()
            self.assertEqual(self.current()["start_tokens"], since)
            self.assertEqual(self.state()["starts"][ME]["tokens"], first)


class DayFile(test_measure.CompactionCase):
    """Yesterday's file, by a check of today: the lead worked until noon and was parked or handed over then."""

    def log_with(self, compacted):
        for kept in (self.home / "state.json", self.home / "state/offsets.json", *(self.home / "daily").glob("*")):
            kept.unlink(missing_ok=True)
        self.measuring_since()
        self.log_of("quiet", self.typed("build", at=noon(1) - timedelta(hours=5)), self.step("a", read=390_000),
                    self.compaction(1.0, at=compacted), self.step("b", read=60_000, at=max(compacted, noon(1)) + timedelta(minutes=1)))

    def day_with(self, compacted, **told):
        self.log_with(compacted)
        self.noted(**told)
        path = self.home / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["parked"] = {ME: (noon(1) + timedelta(minutes=5)).isoformat()}
        path.write_text(json.dumps(state), encoding="utf-8")
        return self.lead_of()

    def lead_of(self):
        self.check()
        return next(lead for lead in self.data()["leads"] if lead["id"] == ME)

    def test_the_word_that_ended_it_is_one_since_its_last_compaction_before_the_end(self):
        told = noon(1) - timedelta(hours=4)
        for field, word in (("reminded_at", "signal"), ("cold_off_at", "cold answer")):
            for compacted, said in ((noon(1) - timedelta(hours=1), "none"), (noon(1) + timedelta(minutes=10), word),
                                    (cachewarmer.local_now(), word)):
                with self.subTest(field=field, compacted=compacted):
                    lead = self.day_with(compacted, **{field: told})
                    self.assertEqual((lead["ended"]["how"], lead["ended"]["word"]), ("parked", said))
                    if field == "reminded_at":
                        self.assertEqual(lead["handoff"] and lead["handoff"]["reminded_at"],
                                         None if said == "none" else told.isoformat())

    def stopped(self, *after, parked=None, seen=noon(1), **told):
        """A lead at work since 7:00, last seen running by the check of `seen`, whose log then has `after`; it is gone since."""
        self.log_with(noon(1) - timedelta(hours=4, minutes=30))
        path = self.log_of("quiet", self.typed("build", at=noon(1) - timedelta(hours=5)), self.step("a", read=390_000), *after)
        self.noted(**told)
        self.check()
        marks = self.home / "state/offsets.json"
        for kept, change in ((marks, lambda saved: saved[ME].update(seen=seen.isoformat())),
                             (self.home / "state.json", lambda saved: saved.update(parked={ME: parked.isoformat()} if parked else {}))):
            saved = json.loads(kept.read_text(encoding="utf-8"))
            change(saved)
            kept.write_text(json.dumps(saved), encoding="utf-8")
        self.day(1).unlink()
        del self.listed["quiet"]
        self.sessions()
        self.assertTrue(path.exists())
        return self.lead_of()

    def test_one_that_stopped_after_the_last_check_that_saw_it_ended_with_its_log(self):
        told, compacted = noon(1) - timedelta(hours=4), noon(1) + timedelta(minutes=5)
        reply = self.step("b", read=60_000, at=compacted + timedelta(minutes=1))
        for after, end in (([self.compaction(1.0, at=compacted), reply], compacted + timedelta(minutes=1)),
                           ([self.compaction(1.0, at=compacted)], compacted)):
            for field in ("reminded_at", "cold_off_at"):
                with self.subTest(field=field, end=end):
                    lead = self.stopped(*after, **{field: told})
                    ended = lead["ended"]
                    self.assertEqual((ended["how"], ended["at"], ended["word"], lead["handoff"]),
                                     ("stopped", end.isoformat(), "none", None))
        later = noon(1) + timedelta(minutes=3)                   # the minute check told it, after the last 15-minute one
        ended = self.stopped(reply, told_at=later)["ended"]
        self.assertEqual((ended["word"], ended["word_at"]), ("signal", later.isoformat()))
        ended = self.stopped(reply, parked=later)["ended"]       # it still ran when it was parked
        self.assertEqual((ended["how"], ended["at"]), ("parked", later.isoformat()))
        ended = self.stopped(reminded_at=told)["ended"]          # nothing in its log since: the check's time stands
        self.assertEqual((ended["at"], ended["word"]), (noon(1).isoformat(), "signal"))

    def test_one_that_ran_past_midnight_unseen_ends_that_day_with_its_last_line_of_it(self):
        told, last = noon(1) - timedelta(hours=4), noon(1).replace(hour=23, minute=58)
        midnight = noon(0).replace(hour=0)
        lead = self.stopped(self.step("late", at=last), self.compaction(1.0, at=midnight), reminded_at=told,
                            seen=last - timedelta(minutes=5))
        self.assertEqual((lead["ended"]["at"], lead["ended"]["word"]), (last.isoformat(), "signal"))

    def test_a_lead_that_did_not_end_keeps_what_that_day_said_when_it_is_compacted_after_midnight(self):
        told = noon(1) - timedelta(hours=4)
        for compacted, shown in ((noon(1), None), (noon(0).replace(hour=0, minute=1), told.isoformat())):
            self.log_with(compacted)
            self.noted(told_at=told)
            lead = self.lead_of()
            self.assertIsNone(lead["ended"])
            self.assertEqual(lead["handoff"] and lead["handoff"]["told_at"], shown)

    def test_a_handoff_names_no_word_from_before_the_compaction(self):
        told, end = noon(1) - timedelta(hours=4), noon(1) + timedelta(minutes=5)
        for compacted, said in ((noon(1) - timedelta(hours=1), None), (noon(1) + timedelta(minutes=10), told.isoformat())):
            self.log_with(compacted)
            self.log_of("next", self.typed("take over", at=end), self.step("I have it.", usd=1.0))
            self.handed(end, told_at=told.isoformat(), began_at=(noon(1) + timedelta(seconds=30)).isoformat())
            lead = self.lead_of()
            [handoff] = self.handoffs()
            self.assertEqual(handoff["told_at"], said)
            self.assertEqual(handoff["audit"]["from"], "told_at" if said else "last message before it")
            self.assertEqual(lead["ended"]["word"], "signal" if said else "none")


if __name__ == "__main__":
    unittest.main()
