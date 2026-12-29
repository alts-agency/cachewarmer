"""The pause for Eve and its inheritance: goal pause, what ends it, handover, the row."""
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_breaks  # noqa: E402
import test_handoff  # noqa: E402
import test_short  # noqa: E402

ME, NEXT, ago = test_handoff.ME, test_handoff.NEXT, test_handoff.ago
ASK = "price A or B? | A, B | A"
HOW = "how: skill handoff (~/.agents/skills/handoff/SKILL.md)"


class Case(test_handoff.Case):
    def written(self, role, text, minutes_ago):
        """A line the session's log gains: a message of this role (stamped as Prime stamps it), or another agent's."""
        at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        line = ({"type": "custom_message", "customType": "agent_message", "timestamp": at.isoformat(),
                 "details": {"message": text}} if role == "agent" else
                {"type": "message", "timestamp": at.isoformat(), "message": {
                    "role": role, "content": [{"type": "text", "text": text}], "timestamp": int(at.timestamp() * 1000)}})
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")

    def paused(self, context, *more, own=ME):
        """A session of this size with a goal, which then pauses."""
        self.at(context)
        self.goal()
        return self.ran("goal", "pause", ASK, *more, own=own)

    def goal_of(self, key=ME):
        return cachewarmer.load_state()["goals"].get(key, {})

    def parked(self, key=ME):
        return key in cachewarmer.load_state()["parked"]


class Pause(Case):
    def test_at_any_size_it_parks_nothing_and_says_to_end_the_turn(self):
        for context in (50_000, 100_000, 150_000):
            self.forget()
            said = self.paused(context).splitlines()
            self.assertEqual(said[0], f"Goal paused for quiet: {ASK}")
            self.assertEqual(said[1:4], ["Open proofs:", "1. the release job is green", "2. the page shows it"])
            self.assertEqual(said[4], "If any of these can move without Eve, do it first and pause again.")
            self.assertEqual(said[5], f"Goal pings have stopped, and Eve's message ends the pause. {cachewarmer.for_owner(cachewarmer.KEPT_WARM)}")
            self.assertEqual(len(said), 6)
            state = cachewarmer.load_state()
            self.assertEqual(state["goals"][ME]["paused"]["text"], ASK)
            self.assertEqual((state["parked"], state["handoff"]), ({}, {}), context)

    def test_a_size_that_cannot_be_read_changes_nothing_in_it(self):
        self.at(50_000)
        self.goal()
        with mock.patch.object(cachewarmer, "context_of", return_value=None):
            said = self.ran("goal", "pause", ASK)
        self.assertNotIn("size not read", said)
        self.assertTrue(said.endswith(cachewarmer.for_owner(cachewarmer.KEPT_WARM) + "\n"), said)
        self.assertFalse(self.parked())

    def test_the_text_is_needed_and_is_cleaned_and_cut(self):
        self.at(50_000)
        self.goal()
        for args in ((), ("  ",), ("\x00",)):
            code, said = self.run_main("goal", "pause", *args)
            self.assertEqual(code, 1, said)
            self.assertIn("goal pause needs", said)
        code, said = self.run_main("goal", "pause", "x" * 201)
        self.assertEqual(code, 1, said)
        self.assertIn("200 characters at most, yours has 201", said)
        self.assertFalse(self.goal_of().get("paused"))
        self.ran("goal", "pause", "one\nline\x00 " + "x" * 190)
        text = self.goal_of()["paused"]["text"]
        self.assertTrue(text.startswith("one line "), text)

    def test_it_needs_a_goal_and_is_the_sessions_own_or_the_owners(self):
        self.at(50_000)
        code, said = self.run_main("goal", "pause", ASK)
        self.assertIn("has no goal", said)
        self.goal()
        self.sessions(self.session(50_000), self.session(50_000, name="next"))
        code, said = self.run_main("goal", "pause", ASK, "--id", ME, own="durable-next")
        self.assertEqual(code, 1, said)
        self.assertIn("only the session itself or Eve may", said)
        self.assertFalse(self.goal_of().get("paused"))
        self.ran("goal", "pause", ASK, "--id", ME, "--by", "Eve", own=None)
        self.assertTrue(self.goal_of()["paused"])

    def test_the_park_note_ends_the_answer_of_park_and_can_be_empty(self):
        self.paused(50_000)
        self.assertTrue(self.ran("park", ME, "--by", "Eve", own=None).endswith("parked quiet\nPause your heartbeats.\n"))
        self.put(settings={"park_note": ""})
        self.assertEqual(self.ran("park", ME, "--by", "Eve", own=None), "parked quiet\n")


class Quiet(Case):
    def test_a_paused_goal_gets_no_goal_ping_and_the_keep_warm_pings_go_on_at_any_size(self):
        for context in (50_000, 150_000):
            (self.home / "state.json").unlink(missing_ok=True)
            self.paused(context)
            self.forget()
            self.at(context, minutes=56)
            [text] = self.tick()
            self.assertTrue(text.startswith("CacheWarmer: this message only keeps"), text)
            self.assertNotIn("goal ping", text)
            self.forget()
            self.at(context, minutes=20)
            self.assertEqual(self.tick(), [])

    def test_a_wake_of_a_paused_goal_has_no_goal_clause(self):
        self.at(150_000, minutes=56)
        self.goal()
        self.ran("wait", "--until", "23:59", "--for", "the job")
        self.ran("goal", "pause", ASK)             # a pause drops the wait: nothing wakes it
        self.assertNotIn(ME, cachewarmer.load_state()["waits"])

    def test_the_row_and_the_listing_say_needs_owner_with_the_text(self):
        self.paused(150_000)
        row = self.row()
        self.assertEqual(row["state"], "needs_owner")
        self.assertEqual(row["goal"]["paused"]["text"], ASK)
        lead, = cachewarmer.current(cachewarmer.list_sessions()[0], cachewarmer.load_state(),
                                    cachewarmer.local_now())["leads"]
        self.assertEqual(lead["state"], "needs_owner")
        self.assertEqual(lead["goal"]["paused"]["text"], ASK)


class Ends(Case):
    def test_only_the_owners_typed_message_ends_the_pause_and_the_park(self):
        self.paused(50_000)
        self.ran("park", ME, "--by", "Eve", own=None)       # a pause that Eve parked: his typing ends both
        for role, text in (("agent", "from the lead"), ("user", "[T3 Code: a worker says]"),
                           ("user", "<provider_quota_resumed>"), ("assistant", "still here")):
            self.written(role, text, -1)
            self.tick()
            self.assertTrue(self.goal_of().get("paused"), (role, text))
            self.assertTrue(self.parked())
        self.written("user", "go on, take A", -1)
        self.tick()
        self.assertNotIn("paused", self.goal_of())
        self.assertFalse(self.parked())

    def test_a_pause_that_is_not_parked_ends_by_his_message_too(self):
        self.paused(150_000)
        self.written("user", "A", -1)
        self.assertEqual(self.row()["state"], "idle")
        self.tick()
        self.assertNotIn("paused", self.goal_of())

    def test_the_goal_set_again_or_the_owners_pace_ends_it(self):
        for end in (("goal", None), ("goal", "pace")):
            self.paused(150_000)
            if end[1]:
                self.ran("goal", "pace", "30", "--id", ME, "--by", "Eve", own=None)
            else:
                self.goal()
            self.assertNotIn("paused", self.goal_of(), end)
            (self.home / "state.json").unlink()


class Handover(Case):
    def two(self, parent="durable-quiet"):
        """The old one at 150k, paused, and a new one whose log says whose child it is."""
        self.at(150_000)
        self.goal()
        self.ran("goal", "pause", ASK)
        self.word()
        new = self.session(5_000, 1, name="next")
        path = Path(new["sessionFile"])
        header = json.dumps({"type": "session", "id": "durable-next",
                             **({"parentSession": f"C:\\logs\\2026\\{parent}.jsonl"} if parent else {})})
        path.write_text(header + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        self.sessions(self.session(150_000), new)

    def test_the_pause_moves_and_parks_nothing_whoever_the_successor_is(self):
        for parent, own, more in (("durable-quiet", ME, ()), (None, ME, ()), ("durable-other", ME, ()), (None, None, ("--by", "Eve"))):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.two(parent)
            said = self.ran("handover", ME, NEXT, *more, own=own)
            state = cachewarmer.load_state()
            self.assertEqual(state["goals"][NEXT]["paused"]["text"], ASK, (parent, more))
            self.assertEqual(state["parked"], {}, (parent, more))
            self.assertNotIn(ME, state["goals"])
            self.assertIn("The pause moved with the goal", said)
            self.assertNotIn("is parked", said)
            new = next(row for row in cachewarmer.list_sessions()[0] if row["sessionId"] == NEXT)
            self.assertEqual(cachewarmer.held(new, state, cachewarmer.local_now(), wake=True), "goal paused")   # the wake is held

    def test_a_park_of_the_owner_on_the_old_one_is_carried_with_the_pause(self):
        self.two()
        self.ran("park", ME, "--by", "Eve", own=None)
        said = self.ran("handover", ME, NEXT)
        self.assertTrue(self.parked(NEXT))
        self.assertTrue(self.goal_of(NEXT)["paused"])
        self.assertIn("next is parked: it stays cold until Eve writes to it.", said)


class HandoverAtTheColdMoments(Case):
    """Told to hand off at Eve's off or the last warm moment, the session's successor is parked by the
    handover (CacheWarmer keeps it cold until Eve writes); at no other word."""

    def two(self, parent="durable-quiet", minutes=16, context=150_000, **told):
        self.at(context, minutes=minutes)
        self.put(handoff={ME: {"began_at": ago(40), **told}})         # on Eve's word
        new = self.session(5_000, 1, name="next")
        path = Path(new["sessionFile"])
        header = json.dumps({"type": "session", "id": "durable-next",
                             **({"parentSession": f"C:\\logs\\2026\\{parent}.jsonl"} if parent else {})})
        path.write_text(header + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        self.sessions(self.session(context, minutes=minutes), new)

    def cold(self, way, context=150_000, plan=None, **state):
        """One that is handing off goes cold by this way: what the check sent to it."""
        (self.home / "state.json").unlink(missing_ok=True)
        self.forget()
        self.put(settings={"limit_hours": 1.5}, **state)
        self.two(minutes=16 if way == "off" else 55, context=context)
        if way == "off":
            self.ran("set", ME, "off", "--by", "Eve", own=None)
            self.edit(lambda state: state["handoff"][ME].update(off_due=ago(16)))
        (self.folder / "plan.json").write_text(json.dumps(plan or []), encoding="utf-8")
        before = len(self.texts())
        cachewarmer.check(short=True)
        return " ".join(self.texts()[before:])

    def test_the_child_of_one_handing_off_that_went_cold_is_parked_though_nothing_told_it_to_compact(self):
        for way in ("off", "last warm"):
            text = self.cold(way)
            self.assertEqual("only keeps your prompt cache warm" in text, way == "last warm", text)
            self.assertNotIn("compact", text)
            self.assertNotIn(cachewarmer.COLD_TIMES[way], self.state()["handoff"][ME])      # the day file: it was not told
            self.assertIn("quiet not told to compact: handing off", self.log())
            self.assertIn("next is parked: it stays cold until Eve writes to it.", self.ran("handover", ME, NEXT), way)
            self.assertTrue(self.parked(NEXT), way)
            self.assertNotIn("cold_held_at", self.state()["registered"][NEXT]["handed_from"])
        self.sessions(self.session(20_000, minutes=55, name="next"))
        before = len(self.texts())
        cachewarmer.check(short=True)
        self.assertEqual(self.texts()[before:], [])                 # it stays cold

    def test_the_child_of_one_handing_off_is_not_parked_where_no_told_one_s_would_be(self):
        wait = {"at": ago(60), "until": None, "file": "the-file", "thread": None}
        for what, more in (("small", {"context": 50_000}), ("holds a wait", {"waits": {ME: wait}}),
                           ("the ping failed", {"plan": [{"exit": 1}] * 2}), ("Eve wrote", {})):
            self.cold("last warm", **more)
            if what == "Eve wrote":
                self.written("user", "go on with it", -1)
            self.ran("handover", ME, NEXT)
            self.assertFalse(self.parked(NEXT), what)

    def test_an_old_session_the_owner_still_uses_is_told_before_a_far_wait_unless_its_begin_is_of_the_last_24_hours(self):
        far = ("wait", "--until", (cachewarmer.local_now() + timedelta(days=2)).isoformat(), "--for", "the job")
        for began, handed, told in ((None, 1, True), (None, 5 * 24 * 60, True), (25 * 60, 26 * 60, True), (23 * 60, 60, True),
                                    (23 * 60, 24 * 60, False)):          # begun before the handover: that used it; after: a new one
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.sessions(self.session(455_000), self.session(5_000, name="next"))
            self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
            self.ran("handover", ME, NEXT, "--by", "Eve", own=None)
            self.written("user", "go on here", 0)
            self.edit(lambda state: (state["registered"][NEXT]["handed_from"].update(at=ago(handed)),
                                     began and state["handoff"].setdefault(ME, {}).update(began_at=ago(began))))
            self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
            self.assertEqual("you are going to wait at 455k: compact first" in self.ran(*far), told, (began, handed))

    def test_the_child_of_a_lead_told_at_the_owners_off_or_the_last_warm_ping_is_parked(self):
        for field in ("cold_off_at", "cold_last_warm_at"):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.put(settings={"limit_hours": 1.5}, off=[ME] if field == "cold_off_at" else [])
            self.two(minutes=100, **{field: ago(30)})
            said = self.ran("handover", ME, NEXT)
            self.assertTrue(self.parked(NEXT), field)
            self.assertIn("next is parked: it stays cold until Eve writes to it.", said)
            self.assertIn("next parked by handover", self.log())
            self.assertNotIn("goal paused", self.log().splitlines()[-1])

    def test_no_other_word_parks_it(self):
        for told in ({"began_at": ago(30)}, {"told_at": ago(30)}, {"top_at": ago(30)}, {"cold_wait_at": ago(30)},
                     {"cold_last_warm_waiting_at": ago(30)}):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.two(**told)
            said = self.ran("handover", ME, NEXT)
            self.assertFalse(self.parked(NEXT), told)
            self.assertNotIn("is parked", said)

    def test_a_session_that_is_no_child_is_parked_only_by_the_owner(self):
        for own, more in ((ME, ()), (None, ("--by", "Eve"))):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.put(off=[ME])
            self.two(parent=None, cold_off_at=ago(30))
            self.ran("handover", ME, NEXT, *more, own=own)
            self.assertEqual(self.parked(NEXT), bool(more), more)

    def test_a_lead_that_quotes_the_owner_parks_what_its_plain_handover_parks_and_no_more(self):
        """`Eve via <lead>` is his word, but it is the lead that runs it: only its own successor is parked."""
        word = ("--by", "Eve", "--words", "start a new session")
        for parent in (None, "durable-other", "durable-quiet"):
            for begin in (True, False):
                (self.home / "state.json").unlink(missing_ok=True)
                self.forget()
                self.put(off=[ME])
                self.two(parent, cold_off_at=ago(5))
                self.edit(lambda state: state["handoff"][ME].pop("began_at"))
                self.written("user", "Please start a new session for this", 20)
                if begin:
                    self.ran("handoff", "begin", *word)
                said = self.ran("handover", ME, NEXT, *(() if begin else word))
                self.assertEqual((self.parked(NEXT), "is parked" in said), (parent == "durable-quiet",) * 2, (parent, begin))

    def test_a_lead_that_quotes_the_owner_is_told_to_compact_before_its_own_far_wait_and_no_other_is(self):
        word = ("--by", "Eve", "--words", "wait for the release job")
        far = ("wait", "--until", (cachewarmer.local_now() + timedelta(days=2)).isoformat(), "--for", "the job")
        for own, more, told in ((ME, (), True), (ME, word, True), (NEXT, ("--id", ME, *word), False),
                                (None, ("--id", ME, "--by", "Eve"), False)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.two()
            self.edit(lambda state: state["handoff"][ME].pop("began_at"))      # handing off, it is not told
            for name in ("quiet", "next"):
                with (self.folder / f"{name}.jsonl").open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"type": "message", "timestamp": ago(20), "message": {
                        "role": "user", "content": "Please wait for the release job"}}) + "\n")
            said = self.ran(*far, *more, own=own)
            self.assertEqual(("compact first" in said, "cold_wait_at" in self.state()["handoff"].get(ME, {})), (told, told), (own, more))

    def test_a_log_longer_than_the_tail_that_nobody_typed_in_still_parks_it(self):
        """The audit and the handoff write the whole tail after the word; only Eve's typing counts."""
        self.put(off=[ME])
        self.two(cold_off_at=ago(30))
        for number in range(60):
            self.written("assistant", "x" * 80_000, 20 - number / 10)
        self.assertGreater((self.folder / "quiet.jsonl").stat().st_size, cachewarmer.LOG_TAIL)
        self.ran("handover", ME, NEXT)
        self.assertTrue(self.parked(NEXT))

    def test_not_when_it_was_written_to_after_the_word(self):
        self.put(off=[ME])
        self.two(cold_off_at=ago(30))
        self.written("user", "go on with it", 5)
        self.ran("handover", ME, NEXT)
        self.assertFalse(self.parked(NEXT))


class NotBegun(Case):
    """A `compact begin` of the session itself that does not pay is held once; Eve's word wins."""
    LINE = ("Not begun. CacheWarmer: at 50k a compaction costs more than it saves. If Eve asked "
            "for it: do the audit, tell him this in one line and end your turn. If he says it again, run this command again.")

    def begin(self, *more, own=ME):
        saved = self.state() if (self.home / "state.json").exists() else {}
        self.put(settings={**saved.get("settings", {}), "compact_gate": [sys.executable, "-c", "pass"]})      # it passes
        return self.run_main("compact", "begin", *more, own=own)

    def began(self):
        return "compact_began_at" in self.state().get("handoff", {}).get(ME, {})

    def test_a_compaction_that_does_not_pay_is_not_begun_exit_3_and_the_line_on_stdout(self):
        self.at(50_000)
        code, said = self.begin()
        self.assertEqual((code, said), (3, self.LINE + "\n"))
        self.assertFalse(self.began())
        self.assertIn("begin_held", self.state()["handoff"][ME])
        self.assertIn("change: compact begin quiet held back", self.log())
        self.assertNotIn("handoff begin", self.log())
        self.assertEqual(self.begin()[0], 3)                    # Eve has not typed since: it holds
        self.assertFalse(self.began())

    def test_the_json_answer_exits_3_too(self):
        self.at(50_000)
        code, said = self.begin("--json")
        self.assertEqual(code, 3)
        self.assertNotIn("Not begun", said)

    def test_once_the_owner_has_typed_into_the_session_since_it_begins_as_ever(self):
        self.at(50_000)
        self.begin()
        self.written("user", "do the compaction", -1)
        code, said = self.begin()
        self.assertEqual((code, said[:12]), (0, "compact.run("))
        self.assertTrue(self.began())
        self.assertNotIn("begin_held", self.state()["handoff"][ME])

    def test_only_the_owners_typed_message_lifts_it_not_a_wake_a_ping_an_agent_or_a_program(self):
        self.at(50_000)
        self.begin()
        for role, text in (("agent", "the worker is done"), ("agent", "CacheWarmer: the job is done; continue."),
                           ("user", "<provider_quota_resumed>"), ("user", "[T3 Code: a worker says]"),
                           ("agent", "CacheWarmer goal ping at 3:05pm: go on"), ("assistant", "still here")):
            self.written(role, text, -1)
            self.assertEqual(self.begin()[0], 3, (role, text))
        self.written("user", "do the compaction", -1)
        self.assertEqual(self.begin()[0], 0)

    def test_a_message_of_the_owner_before_the_not_begun_does_not_lift_it(self):
        self.at(50_000)
        self.written("user", "audit and hand off", 30)
        self.assertEqual(self.begin()[0], 3)
        self.assertEqual(self.begin()[0], 3)

    def test_a_lead_that_quotes_the_owners_old_words_is_held_as_the_session_itself_until_he_types(self):
        """Only the literal Eve (the tray, a terminal) is free; `Eve via <lead>` is the lead."""
        self.at(50_000)
        self.written("user", "please audit this lead and hand off after", 60)
        quote = ("--by", "Eve", "--words", "audit this lead and hand off")
        self.assertEqual(self.begin(*quote)[0], 3)
        self.assertFalse(self.began())
        self.assertEqual(self.begin(*quote)[0], 3)
        self.written("user", "do the compaction", -1)
        code, said = self.begin(*quote)
        self.assertEqual((code, said[:12]), (0, "compact.run("))
        self.assertTrue(self.began())

    def test_after_a_handoff_begun_on_the_owners_word_it_is_not_held(self):
        self.at(50_000)
        self.ran("handoff", "begin", "--id", ME, "--by", "Eve", own=None)
        self.assertEqual(self.begin()[0], 0)
        self.assertNotIn("begin_held", self.state()["handoff"][ME])

    def test_where_the_start_cannot_be_read_the_plain_size_decides(self):
        """At or over `context_reborn` it begins; under it, it is held."""
        for context, code in ((120_000, 0), (500_000, 0), (50_000, 3)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.at(context, start=None)
            self.assertEqual(self.begin()[0], code, context)

    def test_a_setting_that_is_not_a_number_is_no_error_where_the_start_cannot_be_read(self):
        """`context_reborn` null or text is held as `Not begun`, never a TypeError."""
        for size in (None, "abc"):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.at(300_000, start=None)
            self.put(settings={**cachewarmer.load_state()["settings"], "context_reborn": size})
            code, said = self.begin()
            self.assertEqual((code, said.splitlines()[0][:10]), (3, "Not begun."), (size, said))

    def test_at_or_over_the_line_a_session_told_a_size_and_the_owner_are_never_held(self):
        for context, told, more, own in ((100_000, {}, (), ME), (150_000, {}, (), ME), (50_000, {"told_at": ago(5)}, (), ME),
                                         (50_000, {}, ("--id", ME, "--by", "Eve"), None)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.at(context)
            if told:
                self.put(handoff={ME: told})
            code, said = self.begin(*more, own=own)
            self.assertEqual((code, said[:12]), (0, "compact.run("), (context, told, more))
            self.assertTrue(self.began())

    def test_a_size_that_cannot_be_read_begins(self):
        self.sessions({**self.session(50_000), "sessionFile": str(self.folder / "none.jsonl")})
        self.assertEqual(self.begin()[0], 0)

    def test_another_session_is_refused_as_ever_and_a_handover_after_a_hold_has_nothing_to_hand_over(self):
        self.at(50_000)
        self.sessions(self.session(50_000), self.session(5_000, name="next"))
        code, said = self.begin("--id", ME, own="durable-next")
        self.assertEqual(code, 1)
        self.assertIn("only the session itself or Eve may", said)
        self.assertEqual(self.begin()[0], 3)
        code, said = self.run_main("handover", ME, NEXT, "--by", "Eve", own=None)
        self.assertEqual(code, 1)
        self.assertIn("nothing to hand over", said)


class TheWordsAfterAnOff(Case):
    """They wait for `off_idle_min` since it was last used, whatever its log gained since."""

    def told(self, minutes, *more):
        for name in ("state.json", "sent.jsonl"):
            (self.home / name).unlink(missing_ok=True)
        self.forget()
        self.at(200_000, minutes=minutes, start=20_000)
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(off_due=ago(25)))
        for line in more:
            with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        if more:
            path = self.folder / "sessions.json"
            listed = json.loads(path.read_text(encoding="utf-8"))
            listed["sessions"][0]["modified"] = ago(2)
            path.write_text(json.dumps(listed), encoding="utf-8")
        return [text[:49] for text in self.tick()]

    def test_a_failed_request_or_an_archived_line_does_not_hold_them(self):
        for more in ((), (test_breaks.failed(2),), (test_breaks.status("archived", 2),)):
            self.assertEqual(self.told(30, *more), ["CacheWarmer: you are about to go cold at 200k. Co"], more)
            self.assertEqual(self.told(10, *more), [], more)

    def test_none_go_into_a_cache_that_a_restart_broke(self):
        self.assertEqual(self.told(30, test_breaks.status("active", 2)), [])


if __name__ == "__main__":
    unittest.main()
