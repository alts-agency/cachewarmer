import json
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402

SGT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 2, 23, 10, tzinfo=SGT)


def session(idle_min=45, activity="idle", sid="s1"):
    return {"sessionId": sid, "id": "a" + sid, "name": sid, "project": "p", "activity": activity,
            "modified": NOW - timedelta(minutes=idle_min)}


def why(s, state=None, since=None, now=NOW):
    return cachewarmer.why_not(s, state or cachewarmer.default_state(), since or s["modified"], now)


class Settings(unittest.TestCase):
    def test_the_defaults_fit_someone_with_one_machine(self):
        settings = scratch.SHIPPED()["settings"]
        self.assertEqual(settings, {
            "lead_tools": False, "owner": "the user", "limit_hours": 24, "wait_hours": 72, "name": "", "host": "", "host_name": "",
            "remote": "python .cachewarmer/cachewarmer.py",
            "ping_text": "CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed {time}, with no tool call.",
            "goal_text": "CacheWarmer goal ping {time}: continue the goal in {file}.",
            "context_plan": 380_000, "context_top": 450_000, "usage_command": [],
            "context_remind": 420_000, "context_reborn": 100_000, "reborn_times": 1.5, "handoff_texts": {},
            "handoff_how": "", "handoff_file": "", "read_again": [], "records": [], "park_note": "Pause your heartbeats.",
            "signal_idle_min": 5, "off_idle_min": 15, "usage_file": "", "week_stop": 97})

    def test_a_saved_value_stays_over_a_new_default_also_after_a_write(self):
        mine = {"lead_tools": True, "owner": "Ann", "limit_hours": 7, "wait_hours": 9, "ping_text": "my own words", "host": "box", "remote": "python D:/kw/cachewarmer.py",
                "name": "here", "host_name": "there", "goal_text": "on",
                "context_plan": 300_000, "context_top": 420_000, "usage_command": ["usage"],
                "context_remind": 350_000, "context_reborn": 50_000, "reborn_times": 2, "handoff_texts": {"plan": "go"},
                "signal_idle_min": 3, "off_idle_min": 6, "handoff_how": "see skill x", "handoff_file": "a.md",
                "read_again": ["b.md"], "records": ["c.md"], "park_note": "", "usage_file": "x.txt", "week_stop": 90}
        (scratch.ROOT / "tmp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch.ROOT / "tmp") as temp, mock.patch.object(cachewarmer, "HOME", Path(temp)):
            (Path(temp) / "state.json").write_text(json.dumps({"off": ["a"], "settings": mine}))
            self.assertEqual(cachewarmer.load_state()["settings"], mine)
            with mock.patch.object(cachewarmer, "_target", return_value=("b", "b", None, False)):
                cachewarmer.set_warm("b", False)
            self.assertEqual(cachewarmer.load_state()["settings"], mine)

    def test_a_key_added_to_the_default_state_survives_an_update(self):
        real = cachewarmer.default_state
        (scratch.ROOT / "tmp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch.ROOT / "tmp") as temp, mock.patch.object(cachewarmer, "HOME", Path(temp)), \
                mock.patch.object(cachewarmer, "default_state", lambda: {**real(), "novelty": {}}):
            cachewarmer._update(lambda state: state["novelty"].update(a=1))
            cachewarmer._update(lambda state: None)
            self.assertEqual(cachewarmer.load_state()["novelty"], {"a": 1})

    def test_every_field_of_a_handoff_entry_is_listed_once_and_each_cold_word_is_carried_on_by_a_handover(self):
        fields = [field for group in cachewarmer.HANDOFF_FIELDS.values() for field in group]
        self.assertEqual(len(fields), len(set(fields)))
        self.assertTrue({*cachewarmer.HANDOFF_TIMES, *cachewarmer.COLD_TIMES.values()} <= set(cachewarmer.HANDOFF_FIELDS["said"]))


class Held(unittest.TestCase):
    """What holds a message of ours: one `held` for a ping and for a wake (a wake is held by what holds a ping, but for a
    T3 worker, and by a goal paused for Eve)."""

    def held(self, wake, state_change=None, **row):
        state = cachewarmer.default_state()
        if state_change:
            state_change(state)
        return cachewarmer.held({**session(), **row}, state, NOW, wake=wake)

    def test_a_worker_holds_a_ping_and_not_a_wake(self):
        self.assertEqual(self.held(False, worker=True), cachewarmer.WORKER)
        self.assertIsNone(self.held(True, worker=True))

    def test_a_goal_paused_for_owner_holds_a_wake_and_not_a_ping(self):
        def paused(state):
            state["goals"]["s1"] = {"file": "g.md", "every": 15, "since": NOW.isoformat(), "paused": {"at": NOW.isoformat()}}
        self.assertIsNone(self.held(False, paused))
        self.assertEqual(self.held(True, paused), "goal paused")

    def test_what_holds_a_ping_holds_a_wake(self):
        for reason, change, row in (("off", lambda state: state["off"].append("s1"), {}),
                                    ("parked", lambda state: state["parked"].update(s1=NOW.isoformat()), {}),
                                    ("paused", lambda state: state.update(paused_until=(NOW + timedelta(hours=1)).isoformat()), {}),
                                    ("busy", None, {"activity": "working"})):
            for wake in (False, True):
                self.assertEqual(self.held(wake, change, **row), reason)

    def test_a_session_that_is_not_listed_is_held_by_its_id_alone(self):
        state = cachewarmer.default_state()
        state["goals"]["s1"] = {"file": "g.md", "every": 15, "since": NOW.isoformat(), "paused": {"at": NOW.isoformat()}}
        self.assertIsNone(cachewarmer.held({"sessionId": "s1"}, state, NOW, wake=True))
        state["off"].append("s1")
        self.assertEqual(cachewarmer.held({"sessionId": "s1"}, state, NOW, wake=True), "off")


class CacheKind(unittest.TestCase):
    def test_a_session_is_on_5_minutes_or_on_1_hour_pinged_by_the_minute_check_or_the_other(self):
        for row, kind in (({"short": True, "minute": False}, "5m"), ({"short": False, "minute": True}, "minute"),
                          ({"short": False, "minute": False}, "1h"), ({}, "1h"), ({"short": None}, "1h")):
            self.assertEqual(cachewarmer.cache_kind(row), kind)


class Rule(unittest.TestCase):
    def test_a_quiet_session_is_pinged_from_38_minutes_idle(self):
        self.assertIsNone(why(session(38)))
        self.assertEqual(why(session(37.9)), "recent")

    def test_a_check_two_minutes_late_still_finds_a_session_warm(self):
        # written just after 22:20. Under a 40 minute bound the 23:00 check called it recent, and a next check
        # that ran at 23:17:05 called it cold. With 38 the 23:00 check already pings it.
        s = {**session(), "modified": NOW.replace(hour=22, minute=20, second=1)}
        self.assertIsNone(why(s, now=NOW.replace(hour=23, minute=0, second=1)))
        self.assertEqual(why(s, now=NOW.replace(hour=23, minute=17, second=5)), "cold")

    def test_a_new_session_is_warm_by_default_and_an_off_one_is_skipped(self):
        state = cachewarmer.default_state()
        self.assertIsNone(why(session(), state))
        state["off"] = ["s1"]
        self.assertEqual(why(session(), state), "off")

    def test_a_busy_session_is_never_pinged(self):
        self.assertEqual(why(session(300, "working")), "busy")
        self.assertEqual(why(session(300, "something-new")), "busy")

    def test_pause_all_holds_until_its_time_and_no_longer(self):
        state = cachewarmer.default_state()
        state["paused_until"] = (NOW + timedelta(minutes=1)).isoformat()
        self.assertEqual(why(session(), state), "paused")
        state["paused_until"] = NOW.isoformat()
        self.assertIsNone(why(session(), state))

    def test_over_the_limit_counts_from_the_last_real_activity(self):
        s = session(45)
        self.assertEqual(why(s, since=NOW - timedelta(hours=20)), "over limit")
        self.assertIsNone(why(s, since=NOW - timedelta(hours=19.9)))
        self.assertEqual(why(session(20 * 60)), "over limit")

    def test_a_cold_session_is_never_pinged(self):
        self.assertIsNone(why(session(56)))
        self.assertEqual(why(session(57)), "cold")

    def test_after_a_nights_pause_a_session_is_cold_not_pinged(self):
        state = cachewarmer.default_state()
        state["paused_until"] = (NOW - timedelta(minutes=5)).isoformat()
        self.assertEqual(why(session(9 * 60), state), "cold")

    def test_the_other_reasons_come_before_cold(self):
        self.assertEqual(why(session(90, "working")), "busy")
        self.assertEqual(why(session(90), since=NOW - timedelta(hours=21)), "over limit")
        state = cachewarmer.default_state()
        state["paused_until"] = (NOW + timedelta(hours=1)).isoformat()
        self.assertEqual(why(session(90), state), "paused")
        state["off"] = ["s1"]
        self.assertEqual(why(session(90), state), "off")

    def test_the_limit_is_a_setting(self):
        state = cachewarmer.default_state()
        state["settings"]["limit_hours"] = 1
        self.assertEqual(why(session(60), state), "over limit")


class RealActivity(unittest.TestCase):
    """When a session was last used, by who opened its turns: a ping writes to the log too, and that must not restart the limit."""
    PING = cachewarmer.PING_TEXT.replace("{time}", "3:05pm")
    GOAL = "CacheWarmer goal ping 3:05pm: continue the goal in g.md."

    def at(self, minutes):
        return NOW - timedelta(minutes=minutes)

    def said(self, minutes, text, **more):
        return {"type": "custom_message", "customType": "agent_message", "timestamp": self.at(minutes).isoformat(),
                "details": {"message": text}, **more}

    def reply(self, minutes, tool=False, tokens=9, **more):
        content = [{"type": "toolCall", "id": "1", "name": "bash", "arguments": {}}] if tool else [{"type": "text", "text": "ok"}]
        return {"type": "message", "timestamp": self.at(minutes).isoformat(), "message": {
            "role": "assistant", "content": content, "timestamp": int(self.at(minutes).timestamp() * 1000),
            "usage": {"input": 0, "cacheRead": tokens, "cacheWrite": 0}, **more}}

    def used(self, *lines, ping=None, **settings):
        """How many minutes before NOW the log says it was last used; the list's own time is 7."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.jsonl"
            path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
            settings = {**cachewarmer.default_state()["settings"], **settings}
            return (NOW - cachewarmer.last_use(path, settings, ping, self.at(7))) / timedelta(minutes=1)

    def test_our_ping_and_its_answer_are_no_use_however_late(self):
        for late in (59, 56, 20):
            self.assertEqual(self.used(self.reply(300), self.said(60, self.PING), self.reply(late)), 300, late)
        told = f"CacheWarmer: you are about to go cold at 150k. {cachewarmer.ALTHOUGH} {self.PING}"
        self.assertEqual(self.used(self.reply(300), self.said(60, told), self.reply(59)), 300)
        mine = "Still there at {time}?"
        self.assertEqual(self.used(self.reply(300), self.said(60, "Still there at 3:05pm?"), self.reply(59), ping_text=mine), 300)

    def test_a_ping_s_turn_that_worked_for_more_than_3_minutes_is_use(self):
        for end, used in ((58, 300), (57, 300), (56, 56)):
            self.assertEqual(self.used(self.reply(300), self.said(60, self.PING), self.reply(59.5, tool=True), self.reply(end)), used)

    def test_a_turn_of_many_steps_goes_by_the_same_rules(self):
        for minutes, used in ((2.5, 300), (4, None)):              # how long after the ping it ended
            steps = [self.reply(60 - minutes * n / 100, tool=True) for n in range(100)]
            end = 60 - minutes
            for last in ([self.reply(end)], [self.reply(end), self.said(end - 1, self.PING), self.reply(end - 2)],
                         [self.reply(end, tokens=0, stopReason="error"), self.reply(end)]):
                self.assertAlmostEqual(self.used(self.reply(300), self.said(60, self.PING), *steps, *last), used or end, places=3)
        steps = [self.reply(60 - n / 10, tool=True) for n in range(100)]
        self.assertEqual(self.used(self.said(61, "go on"), *steps, self.said(50, self.PING), self.reply(49)), 49)   # into its turn

    def test_a_signal_before_a_ping_in_the_user_s_own_words_is_a_ping(self):
        settings = {**cachewarmer.default_state()["settings"], "ping_text": "Still there at {time}? Reply ok."}
        patterns = cachewarmer.patterns_of(settings)
        cold = "CacheWarmer: you are about to go cold at 150k. Compact first. " + cachewarmer.handoff_words(
            settings, "reborn", 150_000, NOW).split("Compact first. ")[1]
        for text, kind in ((f"{cold} Still there at 3:05pm? Reply ok.", "told"), (cold, "goal"), (self.GOAL, "goal"),
                           ("CacheWarmer: 3:05pm has come; continue. Still there at 3:05pm? Reply ok.", "goal"),
                           ("Somebody wrote: Still there at 3:05pm? Reply ok.", None)):
            self.assertEqual(cachewarmer.classify(text, *patterns), kind, text)

    def test_a_goal_ping_is_use_when_it_called_a_tool(self):
        for text, more in ((self.GOAL, {}), (f"CacheWarmer: compact signal\nYour context is 380k. {self.GOAL}", {}),
                           ("Go on with g.md", {"goal_text": "Go on with {file}"})):
            self.assertEqual(self.used(self.reply(300), self.said(60, text), self.reply(50), **more), 300, text)
            self.assertEqual(self.used(self.reply(300), self.said(60, text), self.reply(59.9, tool=True), self.reply(59), **more), 59)

    def test_whatever_else_opens_a_turn_is_use(self):
        for line in (self.said(60, "the worker is done"), self.said(60, "CacheWarmer: 3:05pm has come; continue."),
                     self.said(60, "CacheWarmer: the file is there; continue the goal in g.md. Go on."),
                     self.said(60, "CacheWarmer: compact signal\nYour context is 380k."),
                     self.said(60, "", customType="heartbeat_prompt"), self.said(60, "", customType="async_bash_completion"),
                     self.said(60, "", customType="goal_context")):
            self.assertEqual(self.used(self.reply(300), self.said(61, self.PING), self.reply(60.5), line, self.reply(59)), 59, line)
            if "compact signal" not in str(line):         # words of ours alone make no turn of a ping theirs
                self.assertEqual(self.used(self.reply(300), self.said(61, self.PING), line, self.reply(59)), 59, line)
        self.assertEqual(self.used(self.reply(300), self.said(61, self.PING), self.said(60, "", customType="session_renamed"),
                                   self.reply(59)), 300)

    def test_a_request_that_failed_is_no_use_and_a_message_after_it_opens_a_turn(self):
        failed = self.reply(58, tokens=0, stopReason="error")
        theirs = self.said(60, "go on")
        self.assertEqual(self.used(self.reply(300), theirs, failed), 300)
        self.assertEqual(self.used(self.reply(300), theirs, failed, self.reply(57)), 57)                       # tried again
        self.assertEqual(self.used(self.reply(300), theirs, failed, self.said(50, self.PING), self.reply(49)), 300)
        cut = self.reply(58, tokens=0, stopReason="aborted")
        self.assertEqual(self.used(self.reply(300), theirs, cut, self.said(50, self.PING), self.reply(49)), 300)

    def test_a_reply_with_no_message_goes_with_the_turn_before_it(self):
        self.assertEqual(self.used(self.reply(300), self.said(60, self.PING), self.reply(59), self.reply(30)), 300)
        self.assertEqual(self.used(self.said(300, "go on"), self.reply(299), self.reply(30)), 30)

    def test_a_log_of_pings_alone_gives_its_oldest_answered_request(self):
        pings = [line for at in (300, 240, 180) for line in (self.said(at, self.PING), self.reply(at - 1))]
        self.assertEqual(self.used(*pings), 299)

    def test_where_the_log_tells_nothing_our_ping_s_since_stands_and_else_the_list_s_time(self):
        ping = {"at": self.at(7.1).isoformat(), "since": self.at(400).isoformat()}
        for lines in ((), (self.said(60, "go on"),), (self.reply(60, tokens=0),)):
            self.assertEqual((self.used(*lines, ping=ping), self.used(*lines)), (400, 7), lines)
        self.assertEqual(self.used(self.reply(60), ping=ping), 60)                                             # the log decides
        settings = cachewarmer.default_state()["settings"]
        for path in (None, "no-such.jsonl"):
            self.assertEqual(cachewarmer.last_use(path, settings, ping, self.at(7)), self.at(400))


class NextPing(unittest.TestCase):
    def at(self, idle_min, now=NOW, **kw):
        s = session(idle_min, **kw)
        return cachewarmer.next_ping(s, cachewarmer.default_state(), s["modified"], now)

    def test_the_rows_at_11_10_pm(self):
        for idle, want in ((39, "23:15"), (28, "23:30"), (13, "23:45"), (12, "23:45"), (4, "23:45")):
            when, reason = self.at(idle)
            self.assertEqual((when.strftime("%H:%M"), reason), (want, None), idle)
        self.assertEqual(self.at(1)[0], datetime(2026, 12, 3, 0, 0, tzinfo=SGT))

    def test_already_due_is_the_next_check_not_now(self):
        # written 22:35, so due at the 23:15 check that is just starting: the one after is the next
        self.assertEqual(self.at(35, NOW.replace(minute=15))[0].strftime("%H:%M"), "23:30")

    def test_a_session_that_will_be_cold_by_the_next_check_has_no_next_ping(self):
        self.assertEqual(self.at(50)[0].strftime("%H:%M"), "23:15")     # 55 minutes then, 56 a minute later
        self.assertEqual(self.at(51), (None, "cold"))                   # 57 a minute after the quarter hour
        self.assertEqual(self.at(600), (None, "cold"))

    def test_reaching_38_exactly_on_a_check_is_that_check(self):
        self.assertEqual(self.at(33)[0].strftime("%H:%M"), "23:15")

    def test_the_check_runs_a_little_after_the_quarter_hour(self):
        s = {**session(), "modified": NOW.replace(hour=22, minute=18, second=3)}
        self.assertEqual(cachewarmer.next_ping(s, cachewarmer.default_state(), s["modified"], NOW.replace(minute=1)),
                         (None, "cold"))

    def test_no_next_ping_says_why(self):
        self.assertEqual(self.at(45, activity="working"), (None, "busy"))
        s = session(45)
        state = cachewarmer.default_state()
        state["off"] = ["s1"]
        self.assertEqual(cachewarmer.next_ping(s, state, s["modified"], NOW), (None, "off"))
        state = cachewarmer.default_state()
        state["paused_until"] = (NOW + timedelta(hours=9)).isoformat()
        self.assertEqual(cachewarmer.next_ping(s, state, s["modified"], NOW), (None, "paused"))
        since = NOW - timedelta(hours=19, minutes=58)
        self.assertEqual(cachewarmer.next_ping(s, cachewarmer.default_state(), since, NOW), (None, "over limit"))


class PauseTime(unittest.TestCase):
    def test_a_time_earlier_in_the_day_is_tomorrow(self):
        self.assertEqual(cachewarmer.next_time("09:00", NOW), datetime(2026, 12, 3, 9, 0, tzinfo=SGT))

    def test_a_time_later_today_is_today(self):
        self.assertEqual(cachewarmer.next_time("09:00", NOW.replace(hour=1)), NOW.replace(hour=9, minute=0))

    def test_now_itself_means_tomorrow(self):
        self.assertEqual(cachewarmer.next_time("23:10", NOW), NOW + timedelta(days=1))

    def test_across_a_month_end(self):
        now = datetime(2026, 12, 31, 23, 59, tzinfo=SGT)
        self.assertEqual(cachewarmer.next_time("00:00", now), datetime(2027, 1, 1, tzinfo=SGT))

    def test_a_pause_end_without_a_time_zone_is_local_time(self):
        state = {"paused_until": "2999-01-01T09:00"}
        self.assertEqual(cachewarmer.paused_until(state, NOW), datetime(2999, 1, 1, 9).astimezone())

    def test_bad_times_are_refused(self):
        for text in ("24:00", "9", "09:60", "nine", ""):
            with self.assertRaises(ValueError, msg=text):
                cachewarmer.next_time(text, NOW)


if __name__ == "__main__":
    unittest.main()
