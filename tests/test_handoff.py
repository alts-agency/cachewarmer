"""The handoff signals: what a lead is told about the size of its context, at its goal's end and at its last warm
moment. prime-agent and t3 are fakes."""
import json
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import tray      # noqa: E402
import test_cli  # noqa: E402
import test_goal  # noqa: E402
import test_short  # noqa: E402

ME, NEXT, ago = test_goal.ME, "durable-next", test_goal.ago


class Case(test_goal.Case):
    def session(self, context, minutes=6, name="quiet", price=test_short.LONG, start=10_000, **more):
        """A running session of this many tokens of context, quiet for `minutes`. Its first turn, `start` tokens at its
        end (None: it is still in its first turn), was 3 days ago: a message, its reply (text, no tool: where the daily
        measurement ends a start), the next message. `start` is what that reply held, as `start_tokens` reads it."""
        path = self.folder / f"{name}.jsonl"
        lines = []
        if start:
            old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
            say = {"type": "message", "timestamp": old,
                   "message": {"role": "user", "content": [{"type": "text", "text": "Read AGENTS.md and take over"}]}}
            first = json.loads(test_short.reply(3 * 24 * 60, price, write=1000, read=start - 1002, output=50))
            first["timestamp"], first["message"]["content"] = old, [{"type": "text", "text": "Taken over."}]
            lines = [json.dumps(say), json.dumps(first),
                     json.dumps({"type": "custom_message", "customType": "agent_message", "timestamp": old,
                                 "details": {"message": "The worker is done: go on with the next piece."}})]
        lines.append(test_short.reply(minutes, price, write=1000, read=context - 1002))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {**test_cli.row(name, minutes), "sessionFile": str(path), **more}

    def at(self, context, minutes=6, **more):
        """The one session there is."""
        self.sessions(self.session(context, minutes, **more))

    def tick(self, short=True):
        """One check; returns what it sent."""
        before = len(self.sent())
        self.assertEqual(cachewarmer.check(short=short), 0)
        return self.texts()[before:]

    def times(self, key=ME):
        entry = self.state().get("handoff", {}).get(key, {}) if (self.home / "state.json").exists() else {}
        return sorted(field for field in entry if field.endswith("_at"))

    def put(self, **state):
        """Add to the saved state."""
        saved = self.state() if (self.home / "state.json").exists() else {}
        self.save(**{**saved, **state})


class Signals(Case):
    def test_each_size_has_its_signal_with_the_size_and_the_command(self):
        for context, field, what in ((381_000, "told_at", "Your context is"),
                                     (421_000, "reminded_at", "Reminder: "),
                                     (451_000, "top_at", "Start nothing new")):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.at(context)
            [text] = self.tick()
            self.assertEqual(text.split("\n")[0], "CacheWarmer: compact signal")
            for words in (what, f"{context // 1000}k", "Eve's yes", "at the next end of a piece of work", "do your audit",
                          "cachewarmer.py compact begin`"):
                self.assertIn(words.lower(), text.lower())
            self.assertNotRegex(text.lower(), "hand ?off")
            self.assertEqual(self.times(), [field])
        self.assertIn("handoff: quiet", self.log())

    def test_under_the_first_size_nothing_is_said(self):
        self.at(379_999)
        self.assertEqual(self.tick(), [])

    def test_one_at_work_gets_nothing_and_one_signal_with_its_size_then_when_its_turn_has_ended(self):
        for more in ({"activity": "working"}, {"hasRunningSubagents": True}, {"isBashRunning": True}, {"isCompacting": True}):
            (self.home / "state.json").unlink(missing_ok=True)
            self.put(settings={"context_plan": 200_000})
            for context, minutes in ((199_000, 0), (205_000, 0), (205_000, 6), (206_000, 57), (210_000, 0)):
                self.at(context, minutes=minutes, **more)
                self.assertEqual((self.tick(), self.times()), ([], []), (more, context, minutes))
            self.at(214_000, minutes=0)                      # its turn has just ended
            [text] = self.tick()
            self.assertTrue(text.startswith("CacheWarmer: compact signal\nYour context is 214k"), text)
            self.assertEqual(self.sent()[-1][:2], ["send", "--follow-up"])
            self.assertEqual(set(self.state()["handoff"][ME]), {"told_at"})
            self.assertEqual(self.tick(), [])

    def test_two_sizes_passed_in_one_turn_are_one_signal_the_higher_one(self):
        self.put(settings={"context_plan": 200_000, "context_remind": 230_000})
        for context in (205_000, 235_000):
            self.at(context, minutes=0, activity="working")
            self.assertEqual(self.tick(), [])
        self.at(236_000, minutes=0)
        [text] = self.tick()
        self.assertIn("\nReminder: your context is 236k", text)
        self.assertEqual((self.tick(), self.times()), ([], ["reminded_at"]))

    def test_one_that_turns_idle_or_busy_between_the_list_and_the_send_gets_it_once(self):
        def after(first, second):
            """One check whose list shows `first` and the one made before the send `second`; what it sent."""
            listed, before = [first, second], len(self.sent())
            real = cachewarmer.list_to_send

            def then(*args, **more):
                self.at(385_000, **listed.pop(0)) if listed else None
                return real(*args, **more)
            with mock.patch.object(cachewarmer, "list_to_send", then):
                self.assertEqual(cachewarmer.check(short=True), 0)
            return len(self.sent()) - before
        busy, quiet, idle = {"activity": "working", "minutes": 0}, {"minutes": 6}, {"minutes": 1}
        self.assertEqual((after(busy, idle), after(idle, idle), after(quiet, quiet), after(busy, busy)), (0, 1, 0, 0))
        (self.home / "state.json").unlink()
        self.assertEqual((after(quiet, busy), after(busy, busy), after(quiet, quiet)), (0, 0, 1))

    def meanwhile(self, *entries):
        """One check: its log gains these just after the list made before the send. What it sent."""
        real, looks, log = cachewarmer.list_to_send, [], self.folder / "quiet.jsonl"

        def then(*args, **more):
            got = real(*args, **more)
            looks.append(1)
            if len(looks) == 2:
                time.sleep(0.03)                             # past one tick of Windows' clock: a real list takes longer
                with log.open("a", encoding="utf-8") as handle:
                    handle.writelines(json.dumps({"timestamp": cachewarmer.local_now().isoformat(), **entry}) + "\n"
                                      for entry in entries)
                time.sleep(0.03)
            return got
        with mock.patch.object(cachewarmer, "list_to_send", then):
            sent = self.tick()
        self.assertGreaterEqual(len(looks), 2)
        return sent

    def test_a_turn_or_a_compaction_since_the_list_sends_nothing_and_notes_nothing(self):
        call = {"type": "message", "message": {"role": "assistant", "content": [{"type": "toolCall", "name": "bash"}]}}
        said = {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}}
        typed = {"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": "go on"}]}}
        agent = {"type": "custom_message", "customType": "agent_message", "details": {"message": "the build is green"}}
        beat = {"type": "custom_message", "customType": "heartbeat_prompt"}
        done = {"type": "custom_message", "customType": "async_bash_completion"}
        for way, minutes in (("alone", 1), ("ping", 55), ("goal ping", 20), ("wake", 1)):
            for what in ([typed], [agent], [beat], [done], [call], [typed, call, said], [{"type": "compaction"}]):
                with self.subTest(way=way, what=what):
                    (self.home / "state.json").unlink(missing_ok=True)
                    self.forget()
                    self.put(registered={ME: {"purpose": "lead", "when_idle": "warm", "cache": None, "at": ago(90)}})
                    self.at(385_000, minutes=minutes)
                    if way == "goal ping":
                        self.goal()
                    if way == "wake":
                        self.ran("wait", "--until", cachewarmer.local_now().isoformat(), "--for", "the job")
                    before = {kind: self.state().get(kind) for kind in ("waits", "goals", "handoff")}
                    self.assertEqual(self.meanwhile(*what), [])
                    after = self.state()
                    self.assertEqual({kind: after.get(kind) or before[kind] for kind in before}, before)
                    self.assertFalse(after.get("handoff"))
                    [text] = self.tick()                     # still listed as idle: what is due now
                    self.assertTrue(text.startswith(cachewarmer.compacted_text({}) if what[0]["type"] == "compaction"
                                                    else cachewarmer.COMPACT_SIGNAL), text)

    def test_the_end_of_the_turn_before_is_no_new_turn(self):
        self.at(385_000, minutes=1)
        said = {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}}
        self.assertEqual(len(self.meanwhile(said, {"type": "session_info"})), 1)

    def test_a_turn_however_long_is_not_told_nor_is_its_gone_cache_when_it_ends(self):
        for more in ({"hasRunningSubagents": True}, {"activity": "working"}, {}):
            self.at(385_000, minutes=90, **more)
            self.assertEqual(self.tick(), [], more)
        self.at(385_000, minutes=0)
        self.assertEqual((len(self.tick()), self.tick()), (1, []))

    def test_nothing_to_a_busy_one_whatever_else_it_is(self):
        took_over = {NEXT: {"purpose": "lead", "when_idle": "warm", "cache": None, "at": ago(1),
                            "handed_from": {"id": ME, "at": ago(1), "context": 400_000}}}
        lead = {ME: {"purpose": "lead", "when_idle": "warm", "cache": None, "at": ago(90)}}
        for what, set_up, state, more in (
                ("off", ("set", ME, "off", "--by", "Eve"), {}, {}), ("parked", ("park", ME, "--by", "Eve"), {}, {}),
                ("paused", ("pause", "--until", "2099-01-01T12:00:00+08:00", "--by", "Eve"), {}, {}),
                ("a T3 thread", None, {}, {"firstMessage": "<t3_code_instructions> do it"}),
                ("handed over", None, {"registered": {**lead, **took_over}}, {}),
                ("handing off", None, {"handoff": {ME: {"began_at": ago(23 * 60)}}}, {}),
                ("nothing", None, {}, {})):
            with self.subTest(what=what):
                (self.home / "state.json").unlink(missing_ok=True)
                self.put(settings={"context_plan": 200_000}, **{"registered": lead, **state})
                self.at(205_000, minutes=0, activity="working", **more)
                log = self.folder / "quiet.jsonl"            # and it was compacted, which it was not told
                first, *rest = log.read_text(encoding="utf-8").splitlines()
                log.write_text("\n".join([first, json.dumps({"type": "compaction", "timestamp": ago(24 * 60)}), *rest]) + "\n",
                               encoding="utf-8")
                if set_up:
                    self.ran(*set_up, own=None)
                self.assertEqual(self.tick(), [])

    def test_a_busy_one_gets_no_stuck_line_and_no_wake(self):
        self.goal()
        self.at(150_000)
        self.ran("wait", "--until", cachewarmer.local_now().isoformat(), "--for", "the job")
        self.edit(lambda state: state["goals"][ME].update(count=3, last_reply={
            "kind": "waiting", "text": "waiting: x", "at": ago(9)}))
        self.at(150_000, activity="working")
        self.assertEqual((self.tick(), self.times()), ([], []))
        self.assertIn(ME, self.state()["waits"])
        self.at(150_000)
        [text] = self.tick()                                 # idle: both come as ever
        self.assertIn("three answers with nothing done", text)
        self.assertIn("; continue", text)

    def test_it_waits_for_no_quiet(self):
        self.at(385_000, minutes=0)
        self.assertEqual(len(self.tick()), 1)

    def test_each_is_said_once_and_a_size_that_falls_says_nothing_again(self):
        said = []
        for context in (385_000, 386_000, 425_000, 390_000, 425_000, 455_000, 425_000, 455_000):
            self.at(context)
            said += [(context, len(self.tick()))]
        self.assertEqual(said, [(385_000, 1), (386_000, 0), (425_000, 1), (390_000, 0), (425_000, 0), (455_000, 1),
                                (425_000, 0), (455_000, 0)])

    def test_a_jump_says_only_the_highest(self):
        self.at(430_000)
        [text] = self.tick()
        self.assertIn("Reminder: ", text)
        self.assertEqual(self.times(), ["reminded_at"])
        self.at(385_000)                                     # it fell with no compaction: the lower one is not said after
        self.assertEqual(self.tick(), [])

    def test_nothing_to_one_that_is_off_parked_paused_a_thread_deeper_or_handed_on(self):
        worker = {"firstMessage": "<t3_code_instructions> do it"}
        for what, set_up, more in (            # an off one and one in a pause of all are told: tests/test_cold.py
                ("parked", ("park", ME, "--by", "Eve"), {}),
                ("a T3 thread", None, worker),
                ("a T3 thread Eve switched on", ("set", ME, "on", "--by", "Eve"), worker),
                ("a sub-agent", None, {"rlmDepth": 1})):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.at(455_000, **more)
            if set_up:
                self.ran(*set_up, own=None)
            self.assertEqual(self.tick(), [], what)
        (self.home / "state.json").unlink(missing_ok=True)
        self.put(registered={NEXT: {"purpose": "lead", "when_idle": "warm", "cache": None, "at": ago(1),
                                    "handed_from": {"id": ME, "at": ago(1), "context": 400_000}}})
        self.at(455_000)
        self.assertEqual(self.tick(), [])

    def test_it_is_the_minute_check_that_says_it_and_the_other_only_where_none_runs(self):
        self.at(385_000)
        self.assertEqual(self.tick(short=False), [])
        self.minute_pings.return_value = False
        self.assertEqual(len(self.tick(short=False)), 1)

    def test_with_a_goal_ping_it_is_one_message_the_signal_first(self):
        self.goal()
        self.at(385_000, minutes=20)
        [text] = self.tick()
        self.assertRegex(text, r"(?s)^CacheWarmer: compact signal\n.* CacheWarmer goal ping ")
        self.assertEqual(self.times(), ["told_at"])
        self.assertIn("last_ping_at", self.state()["goals"][ME])

    def test_with_a_keep_warm_ping_it_is_one_message_the_signal_first(self):
        self.at(385_000, minutes=55)
        [text] = self.tick()
        self.assertRegex(text, r"(?s)^CacheWarmer: compact signal\n.* Do that although what follows asks for no tool call\. "
                               r"CacheWarmer: this message only keeps your prompt cache warm\.")
        self.assertEqual(self.times(), ["told_at"])
        self.assertEqual(self.tick(), [])

    def test_with_a_wake_it_is_one_message_the_signal_first(self):
        self.at(385_000)
        self.ran("wait", "--until", cachewarmer.local_now().isoformat(), "--for", "the job")
        [text] = self.tick()
        self.assertRegex(text, r"(?s)^CacheWarmer: compact signal\n.* CacheWarmer: it is .*; continue\.$")
        self.assertEqual((self.state()["waits"], self.times()), ({}, ["told_at"]))

    def test_the_stuck_line_alone_waits_for_the_quiet_which_is_a_setting(self):
        for settings, minutes in (({}, 5), ({"signal_idle_min": 10}, 10), ({"signal_idle_min": 1}, 1)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.put(settings=settings)
            self.goal()
            self.edit(lambda state: state["goals"][ME].update(count=3, last_ping_at=ago(1), answered=ago(1), last_reply={
                "kind": "waiting", "text": "waiting: x", "at": ago(9)}))
            self.at(385_000, minutes=minutes - 1)
            [text] = self.tick()                             # the signal goes at once, without it
            self.assertNotIn("three answers with nothing done", text)
            self.assertEqual((self.tick(), self.times()), ([], ["told_at"]))
            self.at(385_000, minutes=minutes)
            [text] = self.tick()
            self.assertEqual((text, self.tick()), (cachewarmer.for_owner(cachewarmer.HANDOFF_TEXTS["stuck"]), []))

    def test_a_message_that_goes_anyway_carries_it_however_short_the_quiet(self):
        self.put(settings={"signal_idle_min": 30})
        self.at(385_000, minutes=0)
        self.ran("wait", "--until", cachewarmer.local_now().isoformat(), "--for", "the job")
        [text] = self.tick()
        self.assertRegex(text, r"(?s)^CacheWarmer: compact signal\n.* CacheWarmer: it is ")
        self.goal()
        self.at(425_000, minutes=20)
        [text] = self.tick()
        self.assertRegex(text, r"(?s)^CacheWarmer: compact signal\nReminder: .* CacheWarmer goal ping ")

    def test_a_keep_warm_ping_carries_hand_off_now_however_short_the_quiet(self):
        self.put(settings={"signal_idle_min": 90})
        self.at(455_000, minutes=56)
        [text] = self.tick()
        self.assertRegex(text, r"(?s)^CacheWarmer: compact signal\n.*Start nothing new.* CacheWarmer: this message only keeps")

    def test_none_goes_by_itself_into_a_cache_that_is_gone(self):
        """It would write the whole context again only to say it: it is said when the session has run again."""
        self.at(455_000, minutes=90)
        self.assertEqual((self.tick(), self.times()), ([], []))
        self.at(455_000)
        self.assertEqual(len(self.tick()), 1)

    def test_a_goal_ping_to_a_cold_one_carries_it(self):
        self.goal()
        self.at(455_000, minutes=90)
        [text] = self.tick()
        self.assertRegex(text, r"(?s)^CacheWarmer: compact signal\n.* CacheWarmer goal ping ")

    def test_a_send_that_failed_leaves_it_due(self):
        self.at(385_000)
        (self.folder / "plan.json").write_text(json.dumps([{"exit": 1}]), encoding="utf-8")
        cachewarmer.check(short=True)
        self.assertEqual(self.times(), [])
        self.assertEqual(len(self.tick()), 1)
        self.assertEqual(self.times(), ["told_at"])

    def test_the_texts_and_sizes_are_settings(self):
        self.put(settings={"context_plan": 100_000, "context_remind": 200_000, "context_top": 300_000,
                           "handoff_texts": {"plan": "mine, {size}"}})
        self.at(150_000)
        self.assertEqual(self.tick(), ["CacheWarmer: mine, 150k"])         # marked as ours, whatever was typed
        self.at(250_000)
        self.assertIn("Reminder: ", self.tick()[0])                          # a text not given keeps its own

    def test_a_goals_stuck_count_is_not_reset_by_it(self):
        self.goal()
        self.edit(lambda state: state["goals"][ME].update(count=2, last_ping_at=ago(30), answered=ago(30),
                                                          seen=ago(30)))
        self.at(385_000)
        [text] = self.tick()
        path = self.folder / "quiet.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "custom_message", "customType": "agent_message",
                                     "timestamp": cachewarmer.local_now().isoformat(), "content": text,
                                     "details": {"message": text}}) + "\n")
        cachewarmer.check(short=True)
        self.assertEqual(self.state()["goals"][ME]["count"], 2)

    def test_a_dry_run_names_who_would_be_told_and_notes_nothing(self):
        self.at(455_000)
        said = self.ran("check", "--short", "--dry-run", own=None)
        self.assertIn("would tell quiet: top_at", said)
        self.assertEqual((self.sent(), self.times()), ([], []))


    def test_no_signal_for_a_size_from_before_a_compaction(self):
        self.at(455_000)
        log = self.folder / "quiet.jsonl"
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "compaction", "timestamp": cachewarmer.local_now().isoformat(),
                                     "summary": "what was done"}) + "\n")
        self.assertEqual((self.tick(), self.times()), ([], []))
        with log.open("a", encoding="utf-8") as handle:             # its next reply says its size again
            handle.write(test_short.reply(6, test_short.LONG, write=1000, read=383_998) + "\n")
        self.assertIn("385k", self.tick()[0])

    def grown(self, context, compacted=None, minutes=6):
        """The session at this size; `compacted`: minutes ago, where its context was compacted before its last reply. The
        entry is made, in the form of a real log."""
        self.at(context, minutes)
        if compacted is None:
            return
        log = self.folder / "quiet.jsonl"
        *old, last = log.read_text(encoding="utf-8").splitlines()
        at = (datetime.now(timezone.utc) - timedelta(minutes=compacted)).isoformat(timespec="milliseconds")
        entry = {"type": "compaction", "id": "3f0c", "parentId": "9a1b", "timestamp": at.replace("+00:00", "Z"),
                 "summary": "what was done", "firstKeptEntryId": "77aa", "tokensBefore": 385_000, "details": {},
                 "fromHook": False, "usage": {"input": 2, "cacheRead": 385_000, "cacheWrite": 0, "output": 900}}
        log.write_text("\n".join([*old, json.dumps(entry), last]) + "\n", encoding="utf-8")

    def test_each_stretch_between_compactions_has_its_own_signals_once_each(self):
        old = {"told_at": ago(60), "reminded_at": ago(50), "top_at": ago(40)}
        self.put(handoff={ME: {**old, "began_at": ago(30)}})
        self.grown(385_000)
        self.assertEqual(self.tick(), [])                       # no compaction since: all is said
        self.grown(60_000, compacted=20)
        self.assertEqual(self.tick(), [])                       # small again: nothing under the first size
        for context, field in ((385_000, "told_at"), (425_000, "reminded_at"), (455_000, "top_at")):
            self.grown(context, compacted=20)
            [text] = self.tick()
            self.assertTrue(text.startswith("CacheWarmer: compact signal\n"), text)
            self.assertNotEqual(self.state()["handoff"][ME][field], old[field])
            self.assertEqual(self.tick(), [], field)
        self.grown(385_000, compacted=20)
        self.assertEqual(self.tick(), [])                       # the higher ones of this stretch were said

    def test_a_signal_of_before_a_compaction_is_said_again_with_a_message_that_goes_anyway(self):
        self.put(handoff={ME: {"top_at": ago(300)}})
        self.grown(385_000, compacted=200, minutes=55)
        [text] = self.tick()
        self.assertRegex(text, r"(?s)^CacheWarmer: compact signal\n.* CacheWarmer: this message only keeps")

    def test_a_compaction_further_back_than_the_tail_of_the_log_counts(self):
        self.put(handoff={ME: {"told_at": ago(60)}})
        self.grown(385_000, compacted=20)
        with mock.patch.object(cachewarmer, "LOG_TAIL", 500):
            self.assertEqual((len(self.tick()), self.tick()), (1, []))

    def test_a_compaction_from_before_the_signal_or_with_no_time_changes_nothing(self):
        self.put(handoff={ME: {"told_at": ago(20)}})
        self.grown(385_000, compacted=60)
        self.assertEqual(self.tick(), [])
        log = self.folder / "quiet.jsonl"
        log.write_text('{"type": "compaction"}\n["compaction"]\n' + log.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(self.tick(), [])

    def test_two_checks_at_the_same_moment_say_it_once_after_a_compaction_too(self):
        self.put(handoff={ME: {"told_at": ago(60)}})
        self.grown(385_000, compacted=20)
        [session] = cachewarmer.list_sessions()[0]
        now = cachewarmer.local_now()
        due = cachewarmer.due_words(session, cachewarmer.load_state(), now)
        for later in (0, 1):
            [(field, words, _)] = due
            cachewarmer.deliver(session, "", [(field, words, (now + timedelta(seconds=later)).isoformat())])
        self.assertEqual(len(self.sent()), 1)

    def test_a_send_that_timed_out_counts_as_said(self):
        self.at(385_000)
        with mock.patch.object(cachewarmer, "send", return_value="timeout"):
            cachewarmer.check(short=True)
        self.assertEqual((self.times(), self.tick()), (["told_at"], []))

    def test_a_dry_run_lists_who_the_check_would_send_to_and_no_other(self):
        def dry():
            return self.ran("check", "--short", "--dry-run", own=None)
        self.at(455_000, minutes=90)                            # its cache is gone: nothing goes by itself
        self.assertNotIn("would tell", dry())
        self.goal()
        self.assertIn("would tell quiet: top_at", dry())        # a goal ping goes, and carries it
        self.ran("goal", "done", own=ME)
        self.put(settings={"signal_idle_min": 30})
        self.ran("wait", "--until", cachewarmer.local_now().isoformat(), "--for", "the job")
        self.at(455_000, minutes=3)
        self.assertIn("would tell quiet: top_at", dry())        # a wake goes, however short the quiet


class Begin(Case):
    SIZES = (50_000, 150_000, 385_000, 425_000, 455_000)
    SIGNALS = {"told_at": ago(9), "reminded_at": ago(8), "top_at": ago(7), "cold_off_at": ago(6)}

    def fresh(self, context, **entry):
        """The session at this size and nothing saved but its handoff entry."""
        (self.home / "state.json").unlink(missing_ok=True)
        self.forget()
        self.at(context)
        if entry:
            self.put(handoff={ME: entry})

    def typed(self, text, minutes_ago=2):
        """Eve types this into the session."""
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "message", "timestamp": ago(minutes_ago), "message": {
                "role": "user", "content": [{"type": "text", "text": text}]}}) + "\n")

    def test_without_the_owners_word_it_is_not_begun_at_or_over_the_line_and_names_compact_begin(self):
        for context in self.SIZES[1:]:
            for entry in ({}, self.SIGNALS, {"began_at": ago(5)}, {"begin_held": ago(5)}):
                self.fresh(context, **entry)
                self.typed("do the handoff")                 # typed, but not quoted: the lead has to say it is his word
                for again in (1, 2):
                    code, said = self.run_main("handoff", "begin")
                    self.assertEqual((code, said.splitlines()[0][:10]), (3, "Not begun."), (context, entry, again))
                    self.assertIn("cachewarmer.py compact begin`", said)
                    self.assertNotIn("handoff begun", said)
                self.assertEqual(cachewarmer.load_state()["handoff"].get(ME, {}), entry, (context, entry))
        self.assertIn("change: handoff begin quiet not begun", self.log())

    def test_a_size_that_cannot_be_read_and_a_name_that_is_not_the_owner_are_not_begun_either(self):
        self.assertEqual(self.run_main("handoff", "begin")[0], 3)            # it is in no list
        self.sessions({**self.session(50_000), "sessionFile": str(self.folder / "none.jsonl")})
        self.assertEqual(self.run_main("handoff", "begin")[0], 3)
        self.assertEqual(self.run_main("handoff", "begin", "--by", "lead")[0], 3)
        code, said = self.run_main("handoff", "begin", "--json")
        self.assertEqual((code, json.loads(said)["sessions"][0]["handoff"]), (3, None))

    def test_with_the_owners_word_it_begins_at_the_first_ask_at_or_over_the_line_or_told_its_size(self):
        for context in self.SIZES:
            for entry in (self.SIGNALS,) if context < 100_000 else ({}, self.SIGNALS, {"begin_held": ago(5)}):
                self.fresh(context, **entry)
                self.typed("Please start a new session for this")
                said = self.ran("handoff", "begin", "--by", "Eve", "--words", "start a new session")
                self.assertEqual(said.splitlines()[0], "handoff begun for quiet", (context, entry))
                self.assertIn("began_at", self.state()["handoff"][ME])
                self.assertNotIn("begin_held", self.state()["handoff"][ME])
                self.assertIn('change: handoff begin quiet by Eve via quiet: "start a new session"', self.log())
                self.fresh(context, **entry)
                self.ran("handoff", "begin", "--id", ME, "--by", "Eve", own=None)
                self.assertIn("began_at", self.state()["handoff"][ME])
        self.assertIn("change: handoff begin quiet by Eve\n", self.log())

    COSTS = ('Not begun. CacheWarmer: a handoff at 50k costs about $2 and saves nothing. If Eve asked for it: tell him this in '
             'one line and end your turn. If he says it again, run this command again with --by Eve --words "<his newest '
             'message>".\n')
    QUOTE = ("--by", "Eve", "--words", "start a new session")

    def held(self, *more):
        self.assertEqual(self.run_main("handoff", "begin", *more), (3, self.COSTS), more)
        self.assertNotIn("began_at", self.times())
        row = json.loads(self.run_main("list", "--json")[1])["sessions"][0]
        self.assertIsNone(row["handoff"])
        self.assertNotEqual(row.get("handing_off"), "handing off")

    def test_under_the_line_it_says_what_it_costs_until_the_owner_says_it_again(self):
        for first in ((), self.QUOTE):
            self.fresh(50_000)
            self.typed("Please start a new session for this")
            self.held(*first)
            noted = self.state()["handoff"][ME]
            self.assertEqual(list(noted), ["handoff_held"])
            self.held(*self.QUOTE)                          # nothing typed since
            self.held()
            self.typed("Yes, do it all the same", -1)
            self.held()                                     # typed, but not quoted
            self.held(*self.QUOTE)                          # nor is a quote of what he said before he was told
            self.assertEqual(self.state()["handoff"][ME], noted)
            self.assertIn("handoff begun for quiet",
                          self.ran("handoff", "begin", "--by", "Eve", "--words", "yes, do it all the same"))
            self.assertEqual(list(self.state()["handoff"][ME]), ["began_at"])
            self.assertIn("handoff begun", self.ran("handoff", "begin", *self.QUOTE))        # begun, it is not held
            self.assertEqual(self.log().count("handoff begin quiet held back by session durable-quiet: it saves nothing"), 1)

    def test_the_owner_himself_is_never_held_and_a_lead_that_grew_over_the_line_no_more(self):
        self.fresh(50_000)
        self.held()
        self.ran("handoff", "begin", "--id", ME, "--by", "Eve", own=None)
        self.assertEqual(list(self.state()["handoff"][ME]), ["began_at"])
        self.fresh(99_999)
        self.typed("Please start a new session for this")
        self.assertIn("a handoff at 99k", self.run_main("handoff", "begin", *self.QUOTE)[1])
        self.at(100_000)
        self.typed("Please start a new session for this")
        self.ran("handoff", "begin", *self.QUOTE)

    def test_a_held_compaction_is_no_held_handoff_nor_the_other_way_round(self):
        for note in ("begin_held", "compact_began_at"):
            self.fresh(50_000, **{note: ago(5)})
            self.typed("Please start a new session for this")
            self.held(*self.QUOTE)
        self.fresh(50_000, handoff_held=ago(5))
        self.typed("Please compact")
        code, said = self.run_main("compact", "begin")
        self.assertEqual((code, said[:39]), (3, "Not begun. CacheWarmer: at 50k a compac"))
        self.assertEqual(sorted(self.state()["handoff"][ME]), ["begin_held", "handoff_held"])

    def test_a_compaction_clears_the_note_of_a_held_handoff(self):
        self.fresh(50_000, handoff_held=ago(30))
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "compaction", "timestamp": ago(20)}) + "\n"
                         + test_short.reply(10, test_short.LONG, write=1000, read=48_998, output=50) + "\n")
        self.typed("Please start a new session for this")
        self.held(*self.QUOTE)
        self.typed("Yes, start a new session", -1)
        self.ran("handoff", "begin", *self.QUOTE)

    def test_a_held_handoff_is_nothing_to_hand_over(self):
        self.pair(50_000, handoff_held=ago(5))
        code, said = self.run_main("handover", ME, NEXT, "--by", "Eve", own=None)
        self.assertEqual(code, 1)
        self.assertIn("the old session has nothing to hand over", said)

    def test_words_the_owner_did_not_type_begin_nothing(self):
        self.fresh(455_000)
        self.typed("Carry on with the page")
        for words in ((), ("--words", "start a new session")):
            code, said = self.run_main("handoff", "begin", "--by", "Eve", *words)
            self.assertEqual(code, 1, said)
            self.assertIn("quote the message of Eve that says it", said)
        self.assertEqual(self.times(), [])

    def test_a_short_request_that_is_not_his_newest_has_a_way_out_in_the_answer(self):
        """`handoff`, then `ok thanks`: no quote of the first can pass (tests/test_who.py), so the answer says what to do."""
        for context in (100_000, 400_000):
            self.fresh(context)
            self.typed("handoff", 4)
            self.typed("ok thanks", 2)
            quote = ("handoff", "begin", "--by", "Eve", "--words", "handoff")
            self.assertEqual(self.run_main(*quote)[0], 1)
            said = self.run_main("handoff", "begin")[1]
            for words in ("his newest message whole", f"{cachewarmer.MIN_WORDS} or more characters of one he typed",
                          "if no quote passes, ask Eve to type it again and end your turn."):
                self.assertIn(words, said)
            self.typed("start a new session", 0)             # he does, and a quote of that begins
            self.assertIn("handoff begun", self.ran(*quote[:-1], "start a new session"))

    ASKED = "Finish the page, then start a new session"

    def opened(self, *after, context=401_000):
        """A session whose opening message is ASKED, with these lines after it."""
        self.fresh(context)
        self.at(context, firstMessage=self.ASKED)
        log = self.folder / "quiet.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines()
        opening = json.dumps({"type": "message", "timestamp": ago(4000), "message": {
            "role": "user", "content": [{"type": "text", "text": self.ASKED}]}})
        log.write_text("\n".join([opening, *lines, *after]) + "\n", encoding="utf-8")

    def refused(self, words):
        code, said = self.run_main("handoff", "begin", "--by", "Eve", "--words", words)
        self.assertEqual(code, 1, said)
        self.assertIn("opening message does not count", said)
        self.assertIn("ask Eve to type it again and end your turn", said)
        self.assertEqual(self.times(), [])

    def begun(self, words):
        self.assertIn("handoff begun", self.ran("handoff", "begin", "--by", "Eve", "--words", words))

    RESULTS = [json.dumps({"type": "message", "message": {"role": "toolResult", "content": [
        {"type": "text", "text": 'a "user" ' + "x" * 100_000}]}})] * 45            # over 4 MB

    def test_the_opening_message_counts_only_once_the_owner_types_it_again(self):
        for words in (self.ASKED, "start a new session"):
            self.opened()
            self.refused(words)
            self.typed("ok thanks", 3)
            self.refused(words)
            self.typed(self.ASKED)
            self.begun(words)

    def test_a_repeat_counts_with_the_opening_message_before_the_tail_of_the_log(self):
        self.opened(*self.RESULTS)
        self.refused(self.ASKED)
        self.typed(self.ASKED)
        self.begun(self.ASKED)

    def test_the_opening_message_in_the_tail_of_a_log_longer_than_it_does_not_count(self):
        self.opened()
        log = self.folder / "quiet.jsonl"
        size = log.stat().st_size
        log.write_text(json.dumps({"type": "session", "id": ME}) + "\n" + log.read_text(encoding="utf-8"), encoding="utf-8")
        with mock.patch.object(cachewarmer, "LOG_TAIL", size + (log.stat().st_size - size) // 2):     # cut in line 1
            self.refused(self.ASKED)
            self.typed(self.ASKED)
        with mock.patch.object(cachewarmer, "LOG_TAIL", log.stat().st_size - 5):
            self.begun(self.ASKED)

    def test_a_request_with_4_mb_after_it_counts_once_the_owner_types_it_again(self):
        said = "Please start a new session for this"
        self.fresh(401_000)
        self.typed(said, 5)
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write("\n".join(self.RESULTS) + "\n")
        self.refused(said)
        self.typed(said)
        self.begun(said)

    def test_a_handover_begun_before_the_install_still_ends(self):
        began = ago(5)
        self.sessions(self.session(390_000), self.session(30_000, name="next"))
        self.put(handoff={ME: {"told_at": ago(20), "began_at": began}})
        self.ran("handover", ME, NEXT)
        handed = self.state()["registered"][NEXT]["handed_from"]
        self.assertEqual((handed["id"], handed["began_at"]), (ME, began))
        self.tick()
        self.assertIn("handover: quiet ended", self.log())
        self.assertEqual(self.state()["ends"], {})

    def pair(self, context=455_000, **entry):
        """The old session at this size, and one that may go on in its folder."""
        self.fresh(context, **entry)
        self.sessions(self.session(context), self.session(30_000, name="next"))

    def not_handed(self, *more):
        """`handover` by the old session answers as `handoff begin` does without Eve's word, and changes nothing."""
        path = self.home / "state.json"
        before = path.read_bytes() if path.exists() else None
        for again in (1, 2):
            code, said = self.run_main("handover", ME, NEXT, *more)
            self.assertEqual((code, said), (3, self.run_main("handoff", "begin")[1]), again)
            self.assertIn("cachewarmer.py compact begin`", said)
        self.assertEqual(path.read_bytes() if path.exists() else None, before)
        self.assertIn("change: handover quiet -> next not begun by", self.log())

    def test_a_lead_only_told_to_compact_does_not_hand_over(self):
        self.pair()
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.goal()
        self.ran("wait", "--file", str(self.folder / "later.txt"))
        self.assertTrue(self.tick()[0].startswith(cachewarmer.COMPACT_SIGNAL))
        self.assertEqual(self.times(), ["top_at"])
        self.not_handed()
        self.not_handed("--by", "lead")
        self.tick()
        self.assertFalse((self.folder / "stops.jsonl").exists())

    def test_neither_does_one_that_is_registered_or_has_nothing_or_began_a_compaction(self):
        self.pair(150_000)
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.not_handed()
        for entry in ({}, self.SIGNALS, {"begin_held": ago(5)}, {"compact_began_at": ago(5)}):
            self.pair(**entry)
            self.not_handed()
        code, said = self.run_main("handover", ME, NEXT, "--json")
        self.assertEqual((code, len(json.loads(said)["sessions"])), (3, 2))

    def test_with_the_owners_word_at_the_begin_or_at_the_handover_it_goes_through_and_the_old_one_is_ended(self):
        word = ("--by", "Eve", "--words", "start a new session")
        for begin in (True, False):
            self.pair()
            self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
            self.typed("Please start a new session for this", 7)
            if begin:
                self.ran("handoff", "begin", *word)
            self.assertIn("handed over quiet to next", self.ran("handover", ME, NEXT, *(() if begin else word)))
            self.assertEqual(sorted(self.state()["ends"]), [ME])
            self.tick()
            self.assertIn("handover: quiet ended", self.log())
            self.assertEqual(self.state()["ends"], {})

    def test_words_the_owner_did_not_type_hand_nothing_over_and_the_owner_himself_is_free(self):
        self.pair()
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        code, said = self.run_main("handover", ME, NEXT, "--by", "Eve", "--words", "start a new session")
        self.assertEqual((code, self.state()["ends"]), (1, {}), said)
        self.ran("handover", ME, NEXT, "--by", "Eve", own=None)
        self.assertEqual(sorted(self.state()["ends"]), [ME])

    def test_a_begin_from_before_the_last_compaction_is_no_word_for_this_one(self):
        for began, compacted, code in ((9, 5, 3), (5, 9, 0)):
            self.pair(began_at=ago(began))
            with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"type": "compaction", "timestamp": ago(compacted)}) + "\n")
            if code:
                self.not_handed()
            else:
                self.ran("handover", ME, NEXT)

    ASK = ("--by", "Eve", "--words", "start a new session")
    THIRD = "durable-third"

    def used(self, begin=True):
        """Eve asked once and the old session handed over to `next`; then he types his No, and it sets a goal."""
        self.pair()
        self.sessions(self.session(455_000), self.session(30_000, name="next"), self.session(30_000, name="third"))
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.typed("Please start a new session for this", 7)
        if begin:
            self.ran("handoff", "begin", *self.ASK)
        self.ran("handover", ME, NEXT, *(() if begin else self.ASK))
        self.typed("No, stay here and do the invoices, no more new sessions", 0)
        self.goal()

    def refused_as_used(self, new=THIRD):
        before = (self.home / "state.json").read_bytes()
        for command in (("handover", ME, new), ("handover", ME, new, *self.ASK), ("handoff", "begin", *self.ASK)):
            code, said = self.run_main(*command)
            self.assertEqual((code, said[:10]), (3, "Not begun."), command)
        self.assertEqual((self.home / "state.json").read_bytes(), before)

    def test_one_word_of_the_owner_is_good_for_one_handover(self):
        for begin in (True, False):
            self.used(begin)
            first = self.state()["registered"][NEXT]["handed_from"]
            self.assertEqual("began_at" in first, begin)
            self.refused_as_used()
            self.assertIn(ME, self.state()["goals"])
            for _ in range(2):
                self.tick()
            self.assertFalse((self.folder / "stops.jsonl").exists())
            self.typed("Now start a new session, please", -1)                 # he asks again: once more, and only once
            self.ran("handoff", "begin", *self.ASK)
            self.ran("handover", ME, self.THIRD)
            self.assertEqual(self.state()["registered"][NEXT]["handed_from"], first)
            self.assertIn(self.THIRD, self.state()["goals"])

    def test_a_new_word_hands_over_a_session_that_has_registered_nothing_since(self):
        self.used()
        self.ran("goal", "done", "--id", ME, "--by", "Eve", own=None)
        self.typed("Now start a new session, please", -1)
        self.ran("handoff", "begin", *self.ASK)
        self.ran("handover", ME, self.THIRD)
        self.assertNotEqual(self.run_main("handover", ME, self.THIRD)[0], 0)

    def week_later(self, *running):
        """8 days in which only these ran, and a check; the old session's log stays as it is."""
        path = self.folder / "quiet.jsonl"
        log = path.read_text(encoding="utf-8")
        sessions = {ME: self.session(455_000), NEXT: self.session(30_000, name="next"),
                    self.THIRD: self.session(30_000, name="third")}
        path.write_text(log, encoding="utf-8")
        old = (cachewarmer.local_now() - timedelta(days=8)).isoformat()

        def age(state):
            for key in sessions.keys() - set(running):
                state["seen"][key] = old
                for kind, field in (("registered", "at"), ("goals", "since")):
                    if key in state[kind]:
                        state[kind][key][field] = old
                for field in state["handoff"].get(key, {}):
                    state["handoff"][key][field] = old
        self.edit(age)
        self.sessions(*(sessions[key] for key in running))
        said = self.tick(short=False)
        self.sessions(*sessions.values())
        return said

    def test_a_used_word_stays_used_when_the_new_session_hands_over_too(self):
        self.used()
        self.ran("handover", NEXT, self.THIRD, "--by", "Eve", own=None)
        self.assertEqual(list(self.state()["registered"]), [self.THIRD])
        self.refused_as_used(NEXT)
        self.week_later(ME)
        self.assertEqual(self.state()["registered"], {})
        self.refused_as_used(NEXT)

    def test_a_used_word_stays_used_when_one_or_both_were_away_for_a_week(self):
        for running in ((ME,), ()):
            self.used()
            self.week_later(*running)
            self.assertEqual(self.state()["registered"], {}, running)
            self.goal()
            self.refused_as_used()
            self.typed("Now start a new session, please", -1)
            self.ran("handoff", "begin", *self.ASK)
            self.ran("handover", ME, self.THIRD)

    def test_a_lead_the_owner_stays_in_is_told_its_size_again_once_its_successor_is_gone_for_a_week(self):
        self.used()
        self.ran("goal", "done", "--id", ME, "--by", "Eve", own=None)
        self.week_later(ME)
        self.sessions(self.session(455_000))
        self.assertEqual(self.row().get("handing_off"), "handed off")
        self.assertEqual(self.tick(), [])
        self.typed("Go on with the invoices", 0)             # after the handover, which this test made just now
        self.assertIsNone(self.row().get("handing_off"))
        said = [text for _ in range(2) for text in self.tick()]
        self.assertEqual([text.split("\n")[0] for text in said], [cachewarmer.COMPACT_SIGNAL])

    def test_the_owner_himself_hands_over_again_with_no_new_word(self):
        self.used()
        self.ran("handover", ME, self.THIRD, "--by", "Eve", own=None)
        self.assertIn(self.THIRD, self.state()["goals"])

    def test_no_text_asks_for_a_new_session(self):
        """The one line that names one says that it is the owner who asks for it."""
        for name, text in {**cachewarmer.HANDOFF_TEXTS, "not begun": cachewarmer.NOT_BEGUN}.items():
            self.assertNotRegex(text.lower(), r"new session|fresh session|hand[ -]?(off|over)|successor", name)
        named = [line.strip() for line in cachewarmer.CARD.splitlines() if "new session" in line.lower()]
        self.assertEqual([line.split("  ")[0] for line in named], ["handoff begin"])
        self.assertTrue(named[0].endswith("only when {owner} asks for a new session"), named)

    def test_refused_for_another_session(self):
        self.sessions(self.session(385_000), self.session(100_000, name="next"))
        for own in (NEXT, None):
            code, said = self.run_main("handoff", "begin", "--id", ME, own=own)
            self.assertEqual(code, 1, said)
            self.assertIn("only the session itself or Eve may", said)
        code, said = self.run_main("handoff", "begin", "--id", ME, "--by", "Eve", own=NEXT)
        self.assertEqual(code, 1, said)
        self.assertEqual(self.times(), [])

    def shown(self):
        """What `list --json` says of it, and the last words of its row in the window."""
        listed = json.loads(self.ran("list", "--json", own=None))
        [row] = [row for row in listed["sessions"] if row["sessionId"] == ME]
        size = "top" if row["context"] >= listed["context_sizes"][-1] else "amber"
        return row.get("handing_off"), tray.sentence(row, tray.state_of(row), size, cachewarmer.local_now())[-1]["text"]

    def test_for_24_hours_it_holds_back_every_signal_and_the_row_says_handing_off(self):
        self.at(391_000)
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.typed("Please start a new session for this", 7)
        self.ran("handoff", "begin", "--by", "Eve", "--words", "Please start a new session for this")
        for began, context in ((1, 391_000), (20, 425_000), (24 * 60 - 1, 455_000)):
            self.edit(lambda state: state["handoff"][ME].update(began_at=ago(began)))
            self.at(context)
            self.assertEqual(self.tick(), [], began)
            self.assertEqual(self.shown(), ("handing off",) * 2, began)
        self.at(455_000, minutes=55)                             # a keep-warm ping goes, and carries none
        [text] = self.tick()
        self.assertTrue(text.startswith("CacheWarmer: this message only keeps"), text)
        self.assertEqual(self.times(), ["began_at"])

    def test_one_not_carried_through_is_told_as_any_lead_after_24_hours(self):
        for began in (24 * 60, 3 * 24 * 60 - 60):                 # the start of the session's log is 3 days back
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.put(handoff={ME: {"began_at": ago(began)}})
            self.at(425_000)
            [text] = self.tick()
            self.assertTrue(text.startswith("CacheWarmer: compact signal\nReminder: "), text)
            handing, words = self.shown()
            self.assertIsNone(handing)
            self.assertRegex(words, r"^reminded \d")
            self.at(455_000)
            [text] = self.tick()
            self.assertTrue(text.startswith("CacheWarmer: compact signal\nLast reminder: "), text)
            self.assertEqual(self.shown(), (None, "compact now"))
            self.assertEqual(self.tick(), [])

    def test_a_compact_begin_or_a_compaction_since_lets_the_signals_come_again(self):
        self.put(handoff={ME: {"began_at": ago(90), "compact_began_at": ago(10)}})
        self.at(425_000)
        self.assertEqual(self.tick(), [])                        # its compaction may still come
        self.put(handoff={ME: {"began_at": ago(90), "compact_began_at": ago(70)}})
        self.assertIn("Reminder: ", self.tick()[0])
        self.put(handoff={ME: {"began_at": ago(30)}})
        Signals.grown(self, 425_000, compacted=20)
        self.assertIn("Reminder: ", self.tick()[0])

    def test_going_cold_it_is_not_told_to_compact_for_24_hours(self):
        far = (cachewarmer.local_now() + timedelta(days=2)).isoformat()
        wait = {"at": ago(60), "until": None, "file": "the-file", "thread": None}

        def said(way, began):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.put(settings={"limit_hours": 1.5}, handoff={ME: {"began_at": ago(began)}},
                     waits={ME: wait} if way == "last warm waiting" else {})
            self.at(150_000, minutes=55 if way.startswith("last") else 16)
            if way == "wait":
                return self.ran("wait", "--until", far, "--for", "the job")
            if way == "off":
                self.ran("set", ME, "off", "--by", "Eve", own=None)
                self.edit(lambda state: state["handoff"][ME].update(off_due=ago(16)))
            return " ".join(self.tick())
        for way in cachewarmer.COLD_TABLE:
            self.assertNotIn("compact", said(way, 23 * 60).lower(), way)
            self.assertNotIn(cachewarmer.COLD_TIMES[way], self.times(), way)
            self.assertIn("compact begin", said(way, 25 * 60), way)
        said("off", 23 * 60)
        self.assertIn("quiet not told to compact: handing off", self.log())

    def test_the_list_says_who_is_handing_off_until_a_compaction_or_a_later_compact_begin(self):
        def shown():
            return next(row for row in cachewarmer.listing()["sessions"] if row["sessionId"] == ME).get("handing_off")
        self.at(455_000)
        self.tick()
        self.assertIsNone(shown())
        self.ran("handoff", "begin", "--id", ME, "--by", "Eve", own=None)
        self.assertEqual(shown(), "handing off")
        self.put(handoff={ME: {"began_at": ago(30), "top_at": ago(10)}})
        self.assertEqual(shown(), "handing off")                 # nor does a signal said since end it
        self.put(handoff={ME: {"began_at": ago(24 * 60)}})
        self.assertIsNone(shown())                               # a day old, and never carried through
        self.put(handoff={ME: {"began_at": ago(30), "compact_began_at": ago(10)}})
        self.assertEqual(shown(), "compacting")
        self.put(handoff={ME: {"began_at": ago(10), "compact_began_at": ago(30)}})
        self.assertEqual(shown(), "handing off")
        self.put(handoff={ME: {"began_at": ago(30)}})
        Signals.grown(self, 455_000, compacted=20)
        self.assertIsNone(shown())                               # grown again since: that handoff was not made

    def test_the_list_says_who_has_handed_over_with_or_without_a_begin(self):
        self.sessions(self.session(455_000), self.session(30_000, name="next"))
        self.goal()
        self.ran("handover", ME, NEXT, "--by", "Eve", own=None)
        self.assertEqual({row["sessionId"]: row.get("handing_off") for row in cachewarmer.listing()["sessions"]},
                         {ME: "handed off", NEXT: None})

    def test_a_lead_with_nothing_registered_can_hand_over_once(self):
        self.sessions(self.session(390_000), self.session(30_000, name="next"))
        self.ran("handoff", "begin", "--id", ME, "--by", "Eve", own=None)
        self.ran("handover", ME, NEXT)
        self.assertEqual(self.state()["registered"][NEXT]["handed_from"]["id"], ME)
        self.assertNotEqual(self.run_main("handover", ME, NEXT)[0], 0)


class GoalEnd(Case):
    """The end of a goal (done, pause, pace off) says nothing about a handoff at any size and parks nothing."""
    def done(self, context, *more, own=ME):
        self.at(context)
        self.goal()
        return self.ran("goal", "done", *more, own=own).strip().splitlines()

    def test_goal_done_says_to_end_the_turn_at_any_size_and_parks_nothing(self):
        for context in (50_000, 120_000, 450_000):
            self.assertEqual(self.done(context)[-1], cachewarmer.for_owner(cachewarmer.KEPT_WARM), context)
            self.assertEqual(self.state()["parked"], {}, context)
            self.assertNotIn(ME, self.state()["handoff"], context)

    def test_goal_done_by_owner_prints_no_line_for_the_lead(self):
        self.assertEqual(self.done(120_000, "--id", ME, "--by", "Eve", own=None), ["goal done for quiet"])

    def test_goal_done_asks_nothing_when_the_size_cannot_be_read(self):
        self.at(400_000)
        self.goal()
        with mock.patch.object(cachewarmer, "list_sessions", side_effect=RuntimeError("daemon busy")):
            self.assertEqual(self.ran("goal", "done").strip().splitlines()[-1], cachewarmer.for_owner(cachewarmer.KEPT_WARM))

    def test_the_owner_setting_the_pace_off_leaves_nothing_due_and_says_nothing(self):
        self.at(150_000, minutes=16)
        self.goal()
        self.ran("goal", "pace", "off", "--id", ME, "--by", "Eve", own=None)
        self.assertEqual(self.state()["handoff"], {})
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.state()["parked"], {})


class LastWarm(Case):
    """A lead with no goal, 55 minutes quiet: this ping goes. `limit_hours` says whether another would."""

    def ping(self, context=150_000, hours=1.5, **state):
        self.forget()
        (self.home / "state.json").unlink(missing_ok=True)
        self.put(settings={"limit_hours": hours}, **state)
        self.at(context, minutes=55)
        [text] = self.tick()
        return text

    def test_the_last_keep_warm_ping_carries_reborn_then_park(self):
        text = self.ping()
        self.assertRegex(text, r"^CacheWarmer: you are about to go cold at 150k\. Compact first\. .* Do that although what follows "
                               r"asks for no tool call\. CacheWarmer: this message only keeps")

    def test_a_ping_that_is_not_the_last_is_as_ever(self):
        self.assertTrue(self.ping(hours=3).startswith("CacheWarmer: this message only keeps"))

    def test_nothing_is_added_under_the_size_with_a_goal_or_a_wait(self):
        goal = {"file": str(self.goal_file), "every": None, "since": ago(60)}
        wait = {"at": ago(60), "until": None, "file": "the-file", "thread": None}
        for context, state in ((99_000, {}), (99_000, {"goals": {ME: goal}}), (99_000, {"waits": {ME: wait}})):
            self.assertTrue(self.ping(context, **state).startswith("CacheWarmer: this message only keeps"),
                            (context, state))

    def test_it_is_said_once_in_one_quiet_stretch(self):
        self.ping()
        since = self.state()["handoff"][ME]["reborn_since"]
        self.forget()                                          # its log says the same last use as before
        self.edit(lambda state: state["handoff"][ME].update(reborn_since=since))
        [text] = self.tick()
        self.assertTrue(text.startswith("CacheWarmer: this message only keeps"), text)


    def test_a_lead_that_handed_over_and_a_t3_thread_get_no_reborn_line(self):
        handed = {"purpose": "lead", "when_idle": "warm", "cache": None, "at": ago(60),
                  "handed_from": {"id": ME, "at": ago(60), "context": 150_000}}
        self.assertTrue(self.ping(registered={NEXT: handed}).startswith("CacheWarmer: this message only keeps"))
        (self.home / "state.json").unlink()
        self.forget()
        self.put(settings={"limit_hours": 1.5})
        self.at(150_000, minutes=55, firstMessage="<t3_code_instructions> do it")
        self.ran("set", ME, "on", "--by", "Eve", own=None)
        [text] = self.tick()
        self.assertTrue(text.startswith("CacheWarmer: this message only keeps"), text)


class Shown(Case):
    FOUR = ["began_at", "reminded_at", "told_at", "top_at"]

    def test_the_list_gives_each_row_its_four_times_or_null(self):
        self.at(385_000)
        self.assertIsNone(self.row()["handoff"])
        self.tick()
        shown = self.row()["handoff"]
        self.assertEqual(sorted(shown), self.FOUR)
        self.assertEqual([bool(shown[field]) for field in self.FOUR], [False, False, True, False])

    def test_a_session_gone_for_a_week_is_forgotten(self):
        week = (cachewarmer.local_now() - timedelta(days=8)).isoformat()
        self.put(handoff={"durable-gone": {"told_at": week}, ME: {"told_at": week}}, seen={"durable-gone": week})
        self.at(100_000)
        self.tick(short=False)
        self.assertEqual(list(self.state()["handoff"]), [ME])

    def test_a_saved_time_that_does_not_read_is_dropped(self):
        self.put(handoff={ME: {"told_at": "soon"}, "durable-next": "nonsense"})
        self.at(385_000)
        self.assertEqual(len(self.tick()), 1)


if __name__ == "__main__":
    unittest.main()
