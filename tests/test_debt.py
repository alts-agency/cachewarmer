"""What a cold answer leaves standing (the line his off left
due) does not stand after the session was woken and worked: its log was written to after that answer. prime-agent
and t3 are fakes."""
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_goal  # noqa: E402
import test_start  # noqa: E402

ME, ago = test_goal.ME, test_goal.ago
BIG = 150_000
WAKE = "CacheWarmer: the job is done; continue."
SIGNAL = ("CacheWarmer: compact signal\nYour context is 150k. At the next end of a piece of work do your audit, then run "
          "`python cachewarmer.py compact begin` and do what it answers. This counts as Eve's yes.")


class Case(test_start.Case):
    def line(self, text, minutes_ago=0):
        """What an agent wrote into the session's log (a wake, a ping)."""
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(self.agent(text, minutes_ago) + "\n")

    def ping(self):
        return cachewarmer.PING_TEXT.replace("{time}", "3:05pm")


class DueLines(Case):
    def off_line(self):
        self.sessions(self.session(BIG, 16, start=40_000))
        self.off_by_owner()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(20)))

    def test_the_line_stands_where_another_agents_words_hold_continue(self):
        self.off_line()
        self.line("the review is green; continue with the next card", 5)
        self.assertIn("you are about to go cold", self.tick()[0])

    def test_the_line_stands_where_only_our_keep_warm_ping_came_after(self):
        self.off_line()
        self.line(self.ping(), 5)
        self.assertIn("you are about to go cold", self.tick()[0])

    def test_a_wake_after_his_off_drops_the_line_and_says_why(self):
        self.off_line()
        self.line(WAKE, 5)
        self.assertEqual(self.tick(), [])
        self.assertNotIn("off_due", self.state()["handoff"].get(ME, {}))
        self.assertIn("it was woken, since his off", (self.home / "cachewarmer.log").read_text(encoding="utf-8"))

    def test_a_size_signal_that_went_alone_leaves_his_off_line_due(self):
        self.sessions(self.session(400_000, 16, start=40_000))
        self.off_by_owner()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(20)))
        first = self.tick()
        self.assertIn("CacheWarmer: compact signal\n", first[0])             # the signal goes alone
        self.sessions(self.session(400_000, 16, start=40_000))
        self.line(first[0], 4)                                            # as it lands in the log
        self.assertIn("go cold at 400k. Compact first. ", self.tick()[0])             # and his line follows it


if __name__ == "__main__":
    unittest.main()
