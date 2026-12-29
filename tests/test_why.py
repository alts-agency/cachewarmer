"""Registering keeps only a lead warm: any other session needs `--why`, and without one it is switched off and told so."""
import contextlib
import io
import json
import os
import unittest
from unittest import mock

import support  # noqa: F401  (puts the program on the path)
import scratch
import cachewarmer
import test_cli
import test_handoff
import test_row
import test_short

ME, NEXT, LEAD, ago = test_handoff.ME, test_handoff.NEXT, "durable-lead", test_handoff.ago
STEWARD = ("register", "--purpose", "steward")
WHY = ("--why", "answers every hour")


class Case(test_row.Case):
    session, hand = test_handoff.Case.session, test_row.Handover.hand

    def apart(self, *args, own=ME):
        """(stdout, stderr) of a command that ends with 0."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop("RLM_SESSION_ID", None)
            if own:
                os.environ["RLM_SESSION_ID"] = own
            code = cachewarmer.main(list(args))
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue(), err.getvalue()

    def fresh(self):
        self.forget()
        (self.home / "state.json").unlink(missing_ok=True)

    def forget(self):
        for path in (self.folder / "sent.jsonl", *self.home.glob("pings*.json"), self.home / "cachewarmer.log"):
            path.unlink(missing_ok=True)

    def by_rule(self, name="quiet"):
        """(warm, off by the rule) as the list gives them."""
        row = self.row(name)
        return row["warm"], row.get("off_by_rule")

    def saved(self, name):
        """A stopped session, which only the saved list has."""
        rows = json.loads((self.folder / "sessions.json").read_text(encoding="utf-8"))["sessions"]
        (self.folder / "saved.json").write_text(json.dumps({"sessions": [*rows, {**test_cli.row(name, 900), "lifecycle": "saved"}]}), encoding="utf-8")

    def checked(self):
        """What both checks send."""
        self.forget()
        cachewarmer.check(short=True)
        cachewarmer.check()
        return self.texts()


class Register(Case):
    def setUp(self):
        super().setUp()
        self.quiet(56)

    def test_a_helper_without_a_reason_is_switched_off_and_told_how_to_be_kept_warm(self):
        out, err = self.apart(*STEWARD)
        first, line = out.splitlines()
        self.assertEqual((first, err), ("registered quiet", ""))
        self.assertIn("switched off", line)
        self.assertIn('register again with --why "<reason>"', line)
        row = self.row()
        self.assertEqual((row["warm"], row["reason"], row["changed"]["what"], row["off_by_rule"]), (False, "off", "register off", True))
        self.assertIn(f"change: register off quiet by session {ME}", self.log())
        self.assertEqual(self.checked(), [])

    def test_with_a_reason_it_is_warm_and_keeps_the_reason_until_it_is_taken_away(self):
        self.ran(*STEWARD)
        said = self.ran(*STEWARD, "--why", " answers\nevery  hour ")
        self.assertIn(cachewarmer.card(), said)
        self.assertNotIn("switched off", said)
        self.assertEqual(self.state()["registered"][ME]["why"], "answers every hour")
        self.assertNotIn("off_by_rule", self.state())
        self.assertEqual(self.by_rule(), (True, None))
        self.assertEqual(len(self.checked()), 1)
        self.ran(*STEWARD)
        self.assertEqual(self.by_rule(), (True, None))
        self.assertIn("--why", self.ran(*STEWARD, "--why", " "))
        self.assertEqual(self.by_rule(), (False, True))

    def test_a_lead_is_warm_as_before(self):
        for args in (("lead of proj",), ("Lead of proj", "--when-idle", "warm")):
            self.fresh()
            said = self.ran("register", "--purpose", *args)
            self.assertEqual(said, f"registered quiet\n{cachewarmer.card()}\n")
            self.assertEqual(self.by_rule(), (True, None))
            self.assertEqual(len(self.checked()), 1)

    def test_the_owners_own_switch_stays(self):
        self.ran("set", ME, "on", "--by", "Eve", own=None)
        out, err = self.apart(*STEWARD)
        self.assertEqual((out, err), (f"registered quiet\n{cachewarmer.card()}\n", ""))
        self.assertEqual(self.by_rule(), (True, None))
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        for more in (("--why", "x"), ()):
            out, err = self.apart(*STEWARD, *more)
            self.assertIn("change refused: register warm quiet", err)
            self.assertIn("Only Eve switches it on", out)
            self.assertNotIn("--why", out)
            self.assertNotIn(cachewarmer.card(), out)
            self.assertEqual(self.by_rule(), (False, None))

    def test_one_the_owner_switched_on_ends_a_park_that_is_not_his_and_an_off_that_came_after(self):
        """The park a handover gives, and the off of `end_old`: registering ends both, as before `--why`."""
        self.ran("set", ME, "on", "--by", "Eve", own=None)
        kept = self.state()
        ended = {"off": [ME], "changes": {ME: {"what": "set off", "by": "CacheWarmer after a handover", "at": ago(9)}}}
        for held in ({"parked": {ME: ago(5)}}, ended):
            for args, own in ((STEWARD, ME), *([((*STEWARD, "--id", ME), LEAD)] if held is ended else [])):
                self.save(**{**kept, **held})
                self.assertFalse(self.row()["warm"])
                self.assertEqual(self.ran(*args, own=own), f"registered quiet\n{cachewarmer.card()}\n")
                self.assertEqual((self.by_rule(), self.state()["parked"]), ((True, None), {}))
                self.assertTrue(self.row()["next_ping"])
        self.save(**{**kept, "parked": {ME: ago(5)}, "owner_park": {}})
        self.edit(lambda state: state.update(owner_park=dict(state["parked"])))         # his own park holds, as ever
        self.assertIn("Eve parked it", self.apart(*STEWARD)[1])
        self.assertEqual(self.row()["reason"], "parked")

    def test_the_start_of_an_id_that_a_stopped_session_shares_still_gets_the_line(self):
        self.saved("quietold")
        said = self.ran("register", "--id", "durable-qui", "--purpose", "steward")
        self.assertIn('with --why "<reason>"', said)
        self.assertEqual(self.by_rule(), (False, True))

    def test_the_answer_needs_no_second_look_at_the_list(self):
        self.ran(*STEWARD)
        find, looks = cachewarmer._target, []
        def once(text):
            looks.append(text)
            if len(looks) > 1:
                raise RuntimeError("no list")
            return find(text)
        for args in (("goal", str(self.goal_file), "--every", "30"), ("wait", "--file", str(self.goal_file)),
                     ("goal", "pause", "which?"), ("goal", "done")):
            looks.clear()
            with mock.patch.object(cachewarmer, "_target", once):
                said = self.ran(*args, "--id", "durable-qui", "--by", "Eve", own=None)
            self.assertEqual("quiet is switched off" in said, args != ("goal", "done"), said)      # his `done` says no more

    def test_by_owner_it_warms(self):
        self.ran(*STEWARD, "--id", ME, "--by", "Eve", own=None)
        self.assertEqual(self.by_rule(), (True, None))

    def test_a_t3_worker_is_registered_as_before(self):
        self.quiet(56, firstMessage="<t3_code_instructions>\nrules")
        self.assertEqual(self.ran(*STEWARD), "registered quiet\n")
        self.assertEqual((self.state()["off"], self.row()["reason"]), ([], cachewarmer.WORKER))

    def test_someone_else_switches_a_helper_off_only_at_its_first_registration(self):
        for own in (LEAD, None):
            self.fresh()
            out, _ = self.apart(*STEWARD, "--id", ME, own=own)
            self.assertIn(f"--id {ME}", out)
            self.assertIn("--why", out)
            self.assertEqual(self.by_rule(), (False, True))
            self.fresh()
            self.ran("register", "--purpose", "lead of proj")
            out, err = self.apart(*STEWARD, "--id", ME, own=own)
            self.assertNotIn("switched off", out + err)
            self.assertEqual((self.by_rule(), self.state()["registered"][ME]["purpose"]), ((True, None), "steward"))

    def test_the_way_the_line_names_works_for_someone_else(self):
        for more in ((*STEWARD, "--why", "x"), ("register", "--purpose", "lead of proj")):
            self.fresh()
            self.ran(*STEWARD)
            self.assertIn("switched off", self.ran(*STEWARD, "--id", ME, own=LEAD))
            self.assertEqual(self.by_rule(), (False, True))
            self.assertNotIn("switched off", self.ran(*more, "--id", ME, own=LEAD))
            self.assertEqual(self.by_rule(), (True, None))
            self.assertEqual(len(self.checked()), 1)

    def test_an_off_it_asked_for_does_not_become_one_by_the_rule(self):
        for asked in ((*STEWARD, "--when-idle", "off"), ("set", ME, "off")):
            self.fresh()
            self.ran(*asked)
            self.ran(*STEWARD, "--id", ME, own=LEAD)
            self.assertEqual(self.by_rule(), (False, None))

    def test_every_other_switch_takes_the_mark_away(self):
        for args, own in ((("set", ME, "off"), ME), (("set", ME, "off", "--by", "Eve"), None), (("set", ME, "on"), ME),
                          ((*STEWARD, "--when-idle", "off"), ME)):
            self.fresh()
            self.ran(*STEWARD)
            self.ran(*args, own=own)
            self.assertNotIn("off_by_rule", self.state(), args)

    def test_the_mark_goes_when_the_off_is_forgotten(self):
        self.ran(*STEWARD)
        old = ago(8 * 24 * 60)
        self.edit(lambda state: (state["registered"][ME].update(at=old), state["changes"][ME].update(at=old), state.update(seen={ME: old})))
        self.sessions()
        cachewarmer.check()
        self.assertEqual((self.state()["off"], "off_by_rule" in self.state()), ([], False))

    def test_a_mark_that_does_not_read_is_left_out_and_the_rest_kept(self):
        self.ran(*STEWARD)
        for junk, left in ((5, None), ({"a": 1}, None), ("text", None), ([5, None, {}], None), ([ME, 5], [ME])):
            self.edit(lambda state: state.update(off_by_rule=junk))
            state = cachewarmer.load_state(report=True)
            self.assertEqual((state.get("off_by_rule"), state["off"], ME in state["registered"]), (left, [ME], True), junk)

    def test_a_wait_set_before_is_kept_and_wakes_it_once_it_gave_a_reason(self):
        self.ran("wait", "--file", str(self.goal_file))
        self.ran(*STEWARD)
        self.assertIn(ME, self.state()["waits"])
        self.assertEqual(self.checked(), [])
        self.ran(*STEWARD, *WHY)
        self.assertIn("is there", self.checked()[0])

    def test_one_registered_before_this_version_keeps_its_switch(self):
        self.save(registered={ME: {"purpose": "steward", "when_idle": "warm", "cache": None, "at": ago(90)}})
        self.assertEqual(len(self.checked()), 1)
        self.assertEqual(self.by_rule(), (True, None))

    def test_with_json_the_line_is_on_stderr(self):
        out, err = self.apart(*STEWARD, "--json")
        self.assertEqual(json.loads(out)["sessions"][0]["off_by_rule"], True)
        self.assertEqual((err.count("\n"), "--why" in err), (1, True))
        self.assertEqual(self.apart(*STEWARD, *WHY, "--json")[1], "")


class Told(Case):
    """The rule takes the warming away and nothing else."""

    def size(self, context, minutes=0, *lines, **more):
        row = self.session(context, minutes, **more)
        if lines:
            path = self.folder / "quiet.jsonl"
            path.write_text("".join(line + "\n" for line in (*lines, path.read_text(encoding="utf-8").splitlines()[-1])), encoding="utf-8")
        self.sessions(row)

    def sends(self, switch, context, minutes, *lines, **more):
        self.fresh()
        self.size(50_000)
        for args, own in switch:
            self.ran(*args, own=own)
        self.size(context, minutes, *lines, **more)
        for _ in range(2):
            cachewarmer.check(short=True)
        return [text.split("\n")[0][:33] for text in self.texts()]

    RULE = ((STEWARD, ME),)
    ITSELF = (((*STEWARD, "--when-idle", "off"), ME),)
    OWNER = ((STEWARD, ME), (("set", ME, "off", "--by", "Eve"), None))

    def test_its_size_when_its_turn_has_ended_with_a_cache_that_lives(self):
        signal = ["CacheWarmer: compact signal"]
        for switch, told in ((self.RULE, signal), (self.ITSELF, []), (self.OWNER, signal)):
            self.assertEqual(self.sends(switch, 461_000, 0, activity="working"), [], switch)
            self.assertEqual(self.sends(switch, 461_000, 0), told, switch)
            self.assertEqual(self.sends(switch, 461_000, 70), [], switch)
        self.assertFalse(any("keeps your prompt cache warm" in text for text in self.texts()))

    def test_to_read_its_records_again_after_a_compaction(self):
        said = ["CacheWarmer: you were compacted: r"[:33]]
        for minutes, more, told in ((0, {"activity": "working"}, []), (0, {}, said), (6, {}, said)):
            line = json.dumps({"type": "compaction", "timestamp": ago(minutes + 1)})
            self.assertEqual(self.sends(self.RULE, 51_000, minutes, line, **more), told)
            self.assertEqual(self.sends(self.ITSELF, 51_000, minutes, line, **more), [])


    def test_as_one_that_is_on_it_is_not_told_what_it_has_read_nor_its_size_after_compact_begin(self):
        call = json.dumps({"type": "message", "timestamp": ago(6.5), "message": {"role": "assistant", "content": [
            {"type": "toolCall", "id": "t", "name": "read", "arguments": {"path": "docs/HANDOFF.md"}}]}})
        line = json.dumps({"type": "compaction", "timestamp": ago(7)})
        with_file = lambda: self.save(settings={"handoff_file": "docs/HANDOFF.md"})      # noqa: E731
        with mock.patch.object(self, "fresh", lambda: (type(self).fresh(self), with_file())):
            self.assertEqual(self.sends(self.RULE, 51_000, 6, line, call), [])
        self.assertIn("quiet not told to read its records: it has", self.log())
        for began, sends in ((10, 0), (70, 1)):
            self.fresh()
            self.size(461_000, 0)
            self.ran(*STEWARD)
            self.edit(lambda state: state.update(handoff={ME: {"compact_began_at": ago(began)}}))
            cachewarmer.check(short=True)
            self.assertEqual(len(self.sent()), sends, began)


class Answers(Case):
    """What a session that is off is told in the place of being kept warm, pinged or woken."""
    WARM = ("kept warm while that pays", "you are woken", "a ping every")

    def commands(self):
        self.goal_file.write_text(scratch.GOAL_FILE, encoding="utf-8")
        return [("wait", "--file", str(self.goal_file)), ("wait", "clear"), ("goal", str(self.goal_file), "--every", "30"),
                ("goal", "pause", "which?"), ("goal", "done"), ("park", ME), ()]

    def test_each_command_says_it_is_off_and_the_way_that_fits(self):
        for switch, way in (((STEWARD, ME), '--why "<reason>"'), ((("set", ME, "off", "--by", "Eve"), None), "Only Eve switches it on"),
                            (((*STEWARD, "--when-idle", "off"), ME), '--why "<reason>"'),
                            ((("register", "--purpose", "lead of proj", "--when-idle", "off"), ME), "register again.")):
            self.fresh()
            self.ran(*switch[0], own=switch[1])
            for args in self.commands():
                said = self.ran(*args)
                if args == ("wait", "clear"):
                    self.assertEqual(said, "no longer waiting: quiet\n")
                    continue
                self.assertEqual((said.count("is switched off:"), said.count(way)), (1, 1), (args, said))
                self.assertEqual("--why" in said, "--why" in way, args)
                for warm in self.WARM:
                    self.assertNotIn(warm, said, args)
        self.assertIn("handover <old id> <new id>", said)              # no command: the card's commands are all there

    def test_the_first_words_stay(self):
        self.ran(*STEWARD)
        self.assertTrue(self.ran("wait", "--file", str(self.goal_file)).startswith("waiting: quiet\nThis session is switched off"))
        self.assertTrue(self.ran("park", ME).startswith("CacheWarmer: no park needed. End your turn. This session is switched off"))
        said = self.ran(*STEWARD, "--when-idle", "park")
        self.assertEqual((said.count("switched off"), said.splitlines()[-1]), (1, "registered quiet"))
        self.assertIn("no goal ping while it is switched off", self.ran("goal", str(self.goal_file), "--every", "30"))

    def test_registering_as_off_prints_no_card(self):
        said = self.ran(*STEWARD, "--when-idle", "off")
        self.assertNotIn("A lead's commands", said)
        self.assertIn("switched off", said)

    def test_words_of_its_own_are_not_changed(self):
        self.goal_file.write_text(scratch.GOAL_FILE.replace("1. ", "1. you are woken: ", 1), encoding="utf-8")
        self.ran(*STEWARD)
        self.assertIn("1. you are woken: ", self.ran("goal", str(self.goal_file), "--every", "30"))

    def test_with_json_the_line_is_on_stderr(self):
        self.ran(*STEWARD)
        for args in self.commands()[:-1]:
            if args == ("goal", "done"):
                self.ran("goal", "proof", "1", "x"), self.ran("goal", "proof", "2", "x")
            out, err = self.apart(*args, "--json")
            json.loads(out)
            self.assertEqual(err.count("is switched off"), args != ("wait", "clear"), args)

    def test_one_that_is_on_is_told_what_it_always_was(self):
        self.ran("register", "--purpose", "lead of proj")
        said, warm = [self.ran(*args) for args in self.commands()], cachewarmer.for_owner(cachewarmer.KEPT_WARM)
        self.assertEqual((said[0], said[4], said[5], said[6]), ("waiting: quiet\n", f"goal done for quiet\n{warm}\n",
                                                               f"{cachewarmer.for_owner(cachewarmer.NO_PARK)}\n", f"{cachewarmer.card()}\n"))
        self.assertIn("a ping every 30 minutes of quiet", said[2])
        self.assertTrue(said[3].endswith(f"{warm}\n"))
        self.assertNotIn("switched off", "".join(said))
        self.assertEqual(self.ran(own=None), f"{cachewarmer.card()}\n")

    def test_a_state_that_does_not_read_gives_the_card_as_ever(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "state.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.ran(), f"{cachewarmer.card()}\n")


class Handover(Case):
    def setUp(self):
        super().setUp()
        self.fresh()

    def fresh(self):
        super().fresh()
        self.sessions(self.logged("quiet", 56), self.logged("next", 56))

    def over(self):
        code, said = self.hand(None, "--by", "Eve")
        self.assertEqual(code, 0, said)
        return said

    def new(self, *more, purpose="steward", own=NEXT):
        self.ran("register", "--id", NEXT, "--purpose", purpose, *more, own=own)

    def became(self):
        return self.state()["registered"][NEXT]

    def woken(self):
        return any("is there" in text for text in self.checked())

    def test_the_reason_or_the_leads_purpose_switches_a_successor_that_is_off_by_the_rule_on(self):
        for old, why in (((*STEWARD, *WHY), WHY[1]), (("register", "--purpose", "lead of proj"), None)):
            self.fresh()
            self.ran(*old)
            self.ran("wait", "--file", str(self.goal_file))
            with mock.patch.dict(os.environ):
                os.environ.pop("RLM_SESSION_ID", None)
                cachewarmer.register("durable-next", "steward", "warm", "1h")
            self.assertEqual(self.by_rule("next"), (False, True))
            self.assertNotIn("switched off", self.over())
            row = self.row("next")
            self.assertEqual((self.by_rule("next"), row["changed"]["what"], self.became().get("why")), ((True, None), "register warm", why))
            self.assertEqual(self.became()["purpose"], old[2])
            self.assertTrue(row["next_ping"])
            self.assertIn("change: register warm next by Eve", self.log())
            self.assertTrue(self.woken())

    def test_a_successor_that_is_a_lead_or_has_a_reason_stays_so(self):
        self.ran("register", "--purpose", "lead")
        self.ran("wait", "--file", str(self.goal_file))
        self.new(purpose="lead of proj")
        self.over()
        self.assertEqual((self.by_rule("next"), self.became()["purpose"]), ((True, None), "lead of proj"))
        self.assertTrue(self.woken())
        self.fresh()
        self.ran("register", "--purpose", "lead")
        self.new("--why", "x")
        self.over()
        self.assertEqual((self.by_rule("next"), self.became()["purpose"], self.became()["why"]), ((True, None), "lead", "x"))

    def test_the_start_of_the_new_ones_id_that_a_stopped_session_shares_still_gets_the_line(self):
        self.ran(*STEWARD)
        self.new()
        self.saved("nextold")
        code, said = self.hand(None, "--by", "Eve", new="durable-ne")
        self.assertEqual((code, "next is switched off" in said, f"--id {NEXT}" in said), (0, True, True), said)

    def test_one_the_owner_switched_on_ends_the_park_a_handover_gave_it(self):
        self.ran("set", NEXT, "on", "--by", "Eve", own=None)
        self.ran(*STEWARD)
        self.edit(lambda state: state.update(handoff={ME: {"cold_last_warm_at": ago(1)}}))
        self.assertIn("next is parked", self.over())
        self.new()
        self.assertEqual((self.by_rule("next"), self.state()["parked"]), ((True, None), {}))
        self.assertTrue(self.row("next")["next_ping"])

    def test_an_off_of_the_owner_or_of_its_own_stays(self):
        for old in (("lead of proj",), ("steward", *WHY), ("steward",)):
            for args, own in ((("set", NEXT, "off", "--by", "Eve"), None), ((*STEWARD, "--when-idle", "off"), NEXT)):
                self.fresh()
                self.ran("register", "--purpose", *old)
                self.ran(*args, own=own)
                self.assertIn("next is switched off", self.over())
                self.assertEqual(self.by_rule("next"), (False, None), (old, args))

    def test_one_parked_by_owner_and_typed_into_is_still_off_by_the_rule(self):
        self.ran("register", "--purpose", "lead of proj")
        self.new()
        self.ran("park", NEXT, "--by", "Eve", own=None)
        self.assertEqual(self.row("next").get("off_by_rule"), True)
        self.edit(lambda state: (state["parked"].update({NEXT: ago(5)}), state["owner_park"].update({NEXT: ago(5)})))
        with (self.folder / "next.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(self.typed("go on", at=cachewarmer.local_now()) + "\n")
        cachewarmer.check(short=True)
        self.assertEqual((self.row("next")["changed"]["what"], self.by_rule("next")), ("wake", (False, True)))
        self.over()
        self.assertEqual(self.by_rule("next"), (True, None))

    def test_the_old_ones_off_goes_to_a_successor_that_never_registered(self):
        for args in (STEWARD, (*STEWARD, "--when-idle", "off"), None):
            self.fresh()
            self.ran(*(args or (*STEWARD, *WHY)))
            if args is None:                                 # it took its reason back, and switched itself off
                self.edit(lambda state: state["registered"][ME].pop("why"))
                self.ran("set", ME, "off")
            said = self.over()
            self.assertIn("next is switched off", said)
            self.assertIn(f"--id {NEXT}", said)
            self.assertIn("--why", said)
            self.assertEqual((self.by_rule("next"), self.row("next")["changed"]["what"]), ((False, True), "register off"), args)
            self.assertNotIn("active-next", [call[2] for call in self.sent()] if self.checked() else [])

    def test_the_owner_on_a_lead_and_one_that_never_registered_leave_it_on(self):
        self.ran(*STEWARD)
        self.ran("set", NEXT, "on", "--by", "Eve", own=None)
        self.over()
        self.assertEqual(self.by_rule("next"), (True, None))
        self.fresh()
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "off")
        self.over()
        self.assertEqual(self.by_rule("next"), (True, None))
        self.fresh()
        self.goal()
        self.ran("set", ME, "off")
        self.over()
        self.assertEqual(self.by_rule("next"), (True, None))

    def test_a_wait_that_moves_to_one_that_stays_off_is_said_and_wakes_it_later(self):
        for new in (True, False):
            self.fresh()
            self.ran("set", ME, "on", "--by", "Eve", own=None)
            self.ran(*STEWARD)
            self.ran("wait", "--file", str(self.goal_file))
            if new:
                self.new()
            said = self.over()
            self.assertEqual(("next is switched off" in said, "not woken by a wait" in said, "--why" in said), (new,) * 3)
            self.assertEqual((self.row("next")["warm"], NEXT in self.state()["waits"]), (not new, True))
            if new:
                self.assertFalse(self.woken())
                self.new("--why", "x", own=LEAD)
            self.assertTrue(self.woken())

    def test_a_goal_that_moves_is_said_to_get_no_ping(self):
        self.ran(*STEWARD)
        self.goal(30)
        said = self.over()
        self.assertIn("no goal ping while it is switched off", said)
        self.assertNotIn("a ping every", said)


del test_handoff, test_row, test_short

if __name__ == "__main__":
    unittest.main()
