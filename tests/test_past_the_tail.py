"""What stands more than a tail (4 MB) back in a session's log counts as it does close to its end: its size, what it answered
a goal ping, what the owner typed after a handover or his Off, and a compaction after its last keep-warm words."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_breaks  # noqa: E402
import test_owner_back  # noqa: E402

ME, ago = test_owner_back.ME, test_owner_back.ago


class Case(test_owner_back.Case):
    def many(self, minutes_ago, role="toolResult"):
        """60 lines that together are longer than the tail."""
        for _ in range(60):
            self.written(role, "x" * 80_000, minutes_ago)

    def current(self):
        self.tick(short=False)
        return next(row for row in json.loads((self.home / "state/current.json").read_text(encoding="utf-8"))["leads"]
                    if row["id"] == ME)


class HandedOver(Case):
    def test_the_owners_message_keeps_it_from_being_stopped_however_much_came_after(self):
        for after in (lambda: None, lambda: self.much(-0.02), lambda: self.many(-0.02)):
            self.fresh()
            self.handed()
            self.written("user", "go on", -0.01)
            after()
            self.assertNotIn("handing_off", self.shown()[0])
            self.tick()
            self.assertEqual(self.stops(), [])
            self.assertEqual(len(self.lines("handover: quiet not ended: Eve wrote to it since the handover")), 1)
            self.assertEqual(self.state()["ends"], {})

    def test_without_one_it_is_ended(self):
        def reports():
            for _ in range(30):
                self.written("agent", "a long closing report " * 10, -0.01)
        for number, (after, tail) in enumerate(((lambda: self.much(-0.01), cachewarmer.LOG_TAIL),
                                                (lambda: self.many(-0.01), cachewarmer.LOG_TAIL), (reports, 3000)), 1):
            self.fresh()
            self.handed()
            after()
            with mock.patch.object(cachewarmer, "LOG_TAIL", tail):
                self.tick()
            self.assertEqual(self.stops(), [ME] * number)

    def test_a_wake_keeps_it_running_and_the_row_handed_off(self):
        self.handed()
        self.written("agent", "CacheWarmer: it is 3:05pm; continue", -0.01)
        self.much(-0.02)
        self.assertEqual(self.shown()[0]["handing_off"], "handed off")
        self.tick()
        self.assertEqual(self.stops(), [])


class Size(Case):
    def lead(self, *then):
        self.fresh()
        self.at(460_000, minutes=20)
        for step in then:
            step()

    def test_a_size_before_the_tail_is_shown_and_told_once(self):
        for long in (lambda: None, lambda: self.much(15), lambda: self.many(15)):
            self.lead(long)
            row, words = self.shown()
            self.assertEqual(row["context"], 460_000)
            self.assertIn("compact now", words)
            [text] = self.tick()
            self.assertTrue(text.startswith(cachewarmer.COMPACT_SIGNAL), text)
            self.assertEqual(self.tick(), [])
            self.assertEqual(self.current()["context_tokens"], 460_000)

    def test_after_a_compaction_there_is_none(self):
        self.lead(lambda: self.line(test_breaks.line("compaction", 18)), lambda: self.much(15))
        self.assertIsNone(self.shown()[0]["context"])
        self.assertNotIn(cachewarmer.COMPACT_SIGNAL, " ".join(self.tick()))


class Goal(Case):
    def asked(self, *then):
        """A goal, its ping 10 minutes ago, then this."""
        self.fresh()
        self.at(150_000, minutes=20)
        self.goal()
        self.edit(lambda state: state["goals"][ME].update(since=ago(30), last_ping_at=ago(10)))
        self.written("agent", "CacheWarmer goal ping 3:05pm: continue the goal in C:/a.md.", 10)
        for step in then:
            step()
        self.tick()
        return self.goal_of()

    def says(self, text, minutes_ago):
        self.written("assistant", text, minutes_ago)

    def test_an_answer_before_the_tail_is_shown(self):
        for long in (lambda: None, lambda: self.much(8), lambda: self.many(8)):
            goal = self.asked(lambda: self.says("needs Eve: A or B?", 9), long)
            self.assertEqual((goal["last_reply"]["text"], goal["count"]), ("A or B?", 1))
            row, words = self.shown()
            self.assertEqual(row["state"], "needs_owner")
            self.assertIn("A or B?", words)

    def test_a_tool_call_before_the_tail_is_work_and_without_it_the_answer_counts(self):
        for tool, count in ((True, 0), (False, 1)):
            self.fresh()
            goal = self.asked(lambda: self.edit(lambda state: state["goals"][ME].update(forgiven=ago(25), answered=ago(25))),
                              *[lambda: self.answered(9, 150_000, tool=True)] * tool,
                              lambda: self.many(8), lambda: self.says("waiting: late", 7))
            self.assertEqual((goal["last_reply"]["text"], goal.get("count", 0)), ("late", count), tool)


class Off(Case):
    def test_only_a_message_of_the_owner_after_it_drops_the_words(self):
        for his, long in ((False, self.much), (False, self.many), (True, self.much), (True, self.many)):
            self.fresh()
            self.at(300_000, minutes=60)
            self.ran("set", ME, "off", "--by", "Eve", own=None)
            self.edit(lambda state: state["handoff"][ME].update(off_due=ago(50)))
            if his:
                self.written("user", "go on with it", 45)
            self.answered(44, 300_000, tool=True)
            long(43)
            self.answered(40, 300_000)
            said = self.tick()
            self.assertEqual([text.startswith("CacheWarmer: you are about to go cold") for text in said], [] if his else [True])
            self.assertEqual("wrote to it, or it was woken" in self.log(), his)


class LeftCold(Case):
    def cold(self, *then, **handoff):
        self.fresh()
        self.at(150_000, minutes=300)
        self.put(handoff={ME: {"cold_last_warm_at": ago(200), **handoff}})
        for step in (lambda: self.line(test_breaks.line("compaction", 190)), *then):
            step()
        return cachewarmer.left_cold(self.folder / "quiet.jsonl", self.state()["handoff"][ME],
                                     cachewarmer.load_state()["settings"])

    def test_a_compaction_before_the_tail_is_found_and_so_is_who_wrote_after_it(self):
        for long in (lambda: None, lambda: self.much(180), lambda: self.many(180)):
            self.assertTrue(self.cold(long))
            self.assertTrue(self.cold(long, cold_last_warm_waiting_at=ago(210)))
            for role in ("user", "agent"):
                self.assertFalse(self.cold(lambda: self.written(role, "go on", 185), long), role)
            self.assertFalse(self.cold(lambda: self.written("user", "go on", 195) or self.line(
                test_breaks.line("compaction", 190)), long))

    def test_a_command_that_ended_counts_only_where_it_was_idle(self):
        def ended():
            self.line(json.dumps({"type": "custom_message", "customType": "async_bash_completion", "timestamp": ago(170)}))
        for tool in (True, False):
            self.assertEqual(self.cold(lambda: self.answered(185, tool=tool), lambda: self.many(180), ended), tool)


class Reach(Case):
    def test_a_stretch_of_tool_results_is_not_read_past_the_asked_time(self):
        self.at(150_000, minutes=300)
        for at in range(200, 0, -10):
            self.many(at)
        real, read = cachewarmer.log_parts, []
        with mock.patch.object(cachewarmer, "log_parts", lambda path: (read.append(1) or part for part in real(path))):
            self.assertEqual(list(cachewarmer.log_after(self.folder / "quiet.jsonl", cachewarmer.moment(ago(15)))), [])
        self.assertLess(len(read), 25)                      # of about 190

    def test_a_quote_of_the_owner_counts_from_the_tail_alone(self):
        for far, code in ((False, 0), (True, 1)):
            self.fresh()
            self.at(150_000, minutes=60)
            self.written("user", "switch the quiet one off for now", 50)
            if far:
                self.much(40)
            got, said = self.run_main("set", ME, "off", "--by", "owner", "--words", "switch the quiet one off")
            self.assertEqual(got, code, said)


if __name__ == "__main__":
    unittest.main()
