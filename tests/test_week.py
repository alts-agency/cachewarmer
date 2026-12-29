"""At the week's end (the reading of `usage_command` at 97% or more, the setting `week_stop`) the
cold question asks for no compaction, and the log says why. A reading older than an hour, or with no number, is unknown, and
unknown asks for no compaction either and holds neither a wake nor a ping. No `usage_command`: as without the rule.
prime-agent and t3 are fakes."""
import json
import os
import sys
import time
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_cold  # noqa: E402
import test_goal  # noqa: E402

ME, ago = test_goal.ME, test_goal.ago
BIG = test_cold.BIG
SAYS = test_cold.SAYS


class Case(test_cold.Case):
    def reading(self, week=None, old=0, day=None):
        """The week's allowance as the 15-minute check keeps it (`state/usage.json`), taken `old` minutes ago."""
        folder = self.home / "state"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "usage.json"
        day = day or cachewarmer.local_now().date().isoformat()
        path.write_text(json.dumps({day: [week, week]} if week is not None else {}), encoding="utf-8")
        stamp = time.time() - old * 60
        os.utime(path, (stamp, stamp))

    def command(self, **more):
        self.put(settings={"usage_command": ["usage"], **more})

    def cold(self, way, context=BIG):
        self.at(context)
        return cachewarmer.cold_words(self.row_of(), cachewarmer.load_state(), way, cachewarmer.local_now())

    def logtext(self):
        path = self.home / "cachewarmer.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""


class TheWeeksEnd(Case):
    def test_without_a_usage_command_it_is_as_without_the_rule(self):
        self.reading(100)
        for way, (under, over) in SAYS.items():
            self.assertEqual(self.cold(way)[0], over, way)

    def test_every_way_of_the_table_asks_for_no_hand_off_at_97_or_more(self):
        self.command()
        self.reading(97)
        for way, (under, over) in SAYS.items():
            name, words = self.cold(way)
            self.assertEqual(name, under, way)
            self.assertFalse(words and "ompact first" in words, (way, words))
        self.assertIn("no compaction asked, the week is at 97%", self.logtext())

    def test_under_97_it_asks_as_before(self):
        self.command()
        self.reading(96)
        for way, (under, over) in SAYS.items():
            self.assertEqual(self.cold(way)[0], over, way)

    def test_the_line_is_the_setting_week_stop(self):
        self.command(week_stop=90)
        self.reading(92)
        self.assertEqual(self.cold("last warm")[0], None)
        self.command(week_stop=95)
        self.assertEqual(self.cold("last warm")[0], "reborn")
        self.assertEqual(cachewarmer.default_state()["settings"]["week_stop"], 97)

    def test_a_small_session_is_parked_as_ever_whatever_the_week_says(self):
        self.command()
        self.reading(100)
        self.assertEqual(self.cold("last warm", 50_000)[0], None)


class Unknown(Case):
    def test_a_reading_older_than_an_hour_or_with_no_number_asks_for_no_hand_off_and_says_so(self):
        self.command()
        for week, old, day in ((20, 61, None), (None, 0, None), (20, 0, "2026-01-01")):
            self.reading(week, old, day)
            self.assertEqual(self.cold("last warm")[0], None, (week, old, day))
            self.assertIn("no compaction asked, the week's reading is unknown", self.logtext())
        self.reading(20, 59)
        self.assertEqual(self.cold("last warm")[0], "reborn")                # 59 minutes old is a reading

    def test_unknown_holds_neither_a_ping_nor_a_wake(self):
        self.command()
        self.reading(None)
        self.at(50_000, minutes=56)
        self.assertEqual(len(self.tick()), 1)                               # the keep-warm ping goes
        self.ran("wait", "--until", cachewarmer.local_now().isoformat(), "--for", "the job")
        self.at(50_000, minutes=1)
        self.assertIn("continue", self.tick()[-1])                          # and the wake

    def test_an_unknown_reading_leaves_his_off_line_due_until_there_is_one(self):
        self.command()
        self.reading(None)
        self.sessions(self.session(BIG, 16, start=40_000))
        self.off_by_owner()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(20)))
        self.assertEqual(self.tick(), [])
        self.assertIn("off_due", self.state()["handoff"][ME])                  # not dropped
        self.reading(20)                                                       # the reader is back
        self.assertIn("Compact first. ", self.tick()[0])

    def test_at_97_or_more_his_off_line_has_nothing_to_wait_for(self):
        self.command()
        self.reading(98)
        self.sessions(self.session(BIG, 16, start=40_000))
        self.off_by_owner()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(20)))
        self.assertEqual(self.tick(), [])
        self.assertNotIn("off_due", self.state()["handoff"].get(ME, {}))


class Midnight(Case):
    """At 0:05 am the newest reading is one of yesterday."""

    def at_five_past(self, kept, old=10):
        """What a big session about to go cold is told, and the log; `kept`: {how many days ago: its readings}."""
        now = cachewarmer.local_now().replace(hour=0, minute=5)
        self.command()
        self.reading(None)
        path = self.home / "state/usage.json"
        path.write_text(json.dumps({(now.date() - timedelta(days=ago)).isoformat(): seen for ago, seen in kept.items()}))
        stamp = time.time() - old * 60
        os.utime(path, (stamp, stamp))
        (self.home / "cachewarmer.log").unlink(missing_ok=True)
        self.at(BIG)
        state = cachewarmer.load_state()
        return (cachewarmer.week_stops(state["settings"], now),
                cachewarmer.cold_words(self.row_of(), state, "last warm", now)[0], self.logtext())

    def test_yesterdays_last_reading_counts_for_its_hour(self):
        why, told, said = self.at_five_past({1: [90, 98]})
        self.assertEqual((why, told), ("the week is at 98%", None))
        self.assertIn("no compaction asked, the week is at 98%", said)
        self.assertEqual(self.at_five_past({1: [80, 85]}), (None, "reborn", ""))

    def test_an_older_one_is_unknown(self):
        for kept, old in (({1: [80, 85]}, 61), ({2: [80, 85]}, 10), ({}, 10)):
            why, told, said = self.at_five_past(kept, old)
            self.assertEqual((why, told), ("the week's reading is unknown", None), (kept, old))
            self.assertIn("no compaction asked, the week's reading is unknown", said)

    def test_a_reading_of_today_goes_before_yesterdays(self):
        self.assertEqual(self.at_five_past({1: [90, 98], 0: [1, 1]}), (None, "reborn", ""))


class TheReading(Case):
    def reader(self, says, file=None, **more):
        folder = self.folder / "usage.txt"
        folder.write_text(says, encoding="utf-8")
        self.put(settings={"usage_command": [sys.executable, "-c", f"print(open(r'{folder}', encoding='utf-8').read())"],
                           **({"usage_file": str(file)} if file else {}), **more})
        (self.home / "state").mkdir(parents=True, exist_ok=True)          # as `measure` makes it
        cachewarmer.read_allowance(cachewarmer.load_state()["settings"], cachewarmer.local_now())

    def stored(self):
        return json.loads((self.home / "state/usage.json").read_text(encoding="utf-8")) if (
            self.home / "state/usage.json").exists() else {}

    def test_the_line_of_the_usage_command_is_read_for_the_week(self):
        self.reader("[usage] Claude week 1% (resets Tue 1pm SGT), session 0% (not started), read 3pm")
        self.assertEqual(list(self.stored().values()), [[1, 1]])

    def test_a_file_older_than_an_hour_is_not_a_reading(self):
        source = self.folder / "claude.txt"
        source.write_text("x", encoding="utf-8")
        old = time.time() - 61 * 60
        os.utime(source, (old, old))
        self.reader("[usage] Claude week 100% (resets Tue 1pm SGT)", source)
        self.assertEqual(self.stored(), {})
        self.assertIn("usage reading not taken", self.logtext())
        os.utime(source, None)
        self.reader("[usage] Claude week 31% (resets Tue 1pm SGT)", source)
        self.assertEqual(list(self.stored().values()), [[31, 31]])

    def test_a_missing_file_is_no_reading_either(self):
        self.reader("[usage] Claude week 100%", self.folder / "none.txt")
        self.assertEqual(self.stored(), {})


if __name__ == "__main__":
    unittest.main()
