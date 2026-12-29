"""The goal contract: the file's form, the texts a lead is handed, the pause for Eve and the proofs."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_goal  # noqa: E402

ME, NEXT = test_goal.ME, "durable-next"
MARKER = "Complete only when all of this is true on the real thing:"
HEAD = 'Eve, 10 Dec: "ship the release"\n'
CONTRACT = ("Goal set for {name}: {proofs}, a ping every {every} minutes of quiet. Commands: python "
            "~/.cachewarmer/cachewarmer.py <command>.\n"
            "1. Do the next step that needs nobody. Stay inside this goal and the stage you are on.\n"
            '2. A proof is true on the real thing: goal proof <n> "<where it is proven>". All marked: run goal done.\n'
            "3. Something is due (a worker, a file, a time): end the turn with wait --thread <id> | --file <path> | "
            '--until <time> --for "<what>".\n'
            "4. Only Eve can move it and everything else is done: end the turn with goal pause "
            '"<question | options | default>".\n'
            "5. A turn that is not an answer to Eve ends on 3 or 4, never on nothing. Do what each answer and each CacheWarmer message says next: "
            "it is Eve's word.\n"
            "6. No /goal and no goal.create.")
ONE_LINE = " ".join(CONTRACT.splitlines())
LINE = ("proofs marked 0 of 2, open 1 2. Go on with the next step that needs nobody. None left: wait (something is due) or "
        "goal pause (only Eve can move it).")
CARD_FIRST = ("A lead's commands (run by the session itself as python ~/.cachewarmer/cachewarmer.py <command>; each "
              "answers with what to do next):")


class Case(test_goal.Case):
    marks_first = False

    def write(self, text):
        self.goal_file.write_text(text, encoding="utf-8")

    def refused(self, *args, **more):
        code, text = self.run_main(*args, **more)
        self.assertEqual(code, 1, text)
        return text

    def set_up_next(self):
        """A fresh session beside "quiet", running in the same folder."""
        self.sessions(self.logged("quiet", 5), self.logged("next", 0))
        self.word()


class Form(Case):
    def test_a_file_in_the_form_is_set_and_its_proofs_are_printed_as_read(self):
        self.write(f"{HEAD}\n{MARKER}\n\n1. the release job is green\n   on the real runner\n2) the page shows it\n\n"
                   "Out of scope:\n- 3. the docs\n")
        said = self.ran("goal", str(self.goal_file), "--every", "30")
        self.assertIn("1. the release job is green on the real runner", said)
        self.assertIn("2. the page shows it", said)
        self.assertNotIn("the docs", said)
        self.assertIn(CONTRACT.format(name="quiet", proofs="2 proofs", every=30), said)
        self.assertEqual(self.state()["goals"][ME]["proofs"], {})

    def test_each_part_that_is_missing_is_named_and_nothing_is_set(self):
        first, line = "- a first line naming whose words and their date", f"- the line '{MARKER}'"
        proof = "- at least one numbered proof"
        for text, missing in (
                (f"{MARKER}\n1. a\n", {first}),
                (f"ship the release\n{MARKER}\n1. a\n", {first}),
                (f"10 Dec: ship it\n{MARKER}\n1. a\n", {first}),
                (f"{HEAD}1. a\n", {line}),
                (f"{HEAD}Complete only when all of this is true:\n1. a\n", {line}),
                (f"{HEAD}{MARKER}\n\n- a\n", {proof}),
                (f"{HEAD}{MARKER}\n\nOut of scope:\n1. a\n", {proof}),
                ("ship it", {first, line, proof})):
            self.write(text)
            said = self.refused("goal", str(self.goal_file), "--every", "15")
            self.assertEqual({part for part in (first, line, proof) if part in said}, missing, text + said)
            self.assertEqual(cachewarmer.load_state()["goals"], {}, text)
        self.assertIn("change refused: goal quiet", self.log())

    def test_a_number_used_twice_is_refused(self):
        self.write(f"{HEAD}{MARKER}\n1. a\n2. b\n2. c\n")
        self.assertIn("2 is used twice", self.refused("goal", str(self.goal_file), "--every", "15"))

    def test_other_dates_and_a_byte_order_mark_are_read(self):
        for first in ("Eve, Dec 10: go", "Eve 2026-12-10: go", "# Eve's words, 10 December 2026: go"):
            self.goal_file.write_text(f"{first}\n{MARKER}\n1. a\n", encoding="utf-8-sig")
            self.ran("goal", str(self.goal_file), "--every", "15")

    def test_a_t3_worker_and_a_deeper_session_hold_no_goal(self):
        for row in ({"firstMessage": "<t3_code_instructions>\nrules"}, {"rlmDepth": 1}):
            self.quiet(5, **row)
            for who in ({}, {"own": None}):
                args = ("--id", ME, "--by", "Eve") if who else ()
                said = self.refused("goal", str(self.goal_file), "--every", "15", *args, **who)
                self.assertIn("only a lead holds a goal", said)
            self.assertEqual(cachewarmer.load_state()["goals"], {})


class Texts(Case):
    def test_a_goal_ping_carries_the_proofs_line(self):
        self.goal(15)
        self.forget()
        self.quiet(15)
        cachewarmer.check(short=True)
        text, = self.texts()
        self.assertRegex(text, r"^CacheWarmer goal ping \d?\d:\d\d[ap]m: continue the goal in ")
        self.assertTrue(text.endswith(f"{self.goal_file.resolve()}. {LINE}"), text)
        self.assertNotIn("reply with no tool call", text)

    def test_a_wake_carries_it_too(self):
        self.goal()
        self.ran("wait", "--until", test_goal.ago(0), "--for", "the job")
        cachewarmer.check(short=True)
        self.assertTrue(self.texts()[0].endswith(f"{self.goal_file.resolve()}. {LINE}"), self.texts())

    def test_a_goal_set_before_the_proofs_runs_on_without_a_count(self):
        self.goal()
        self.edit(lambda state: state["goals"][ME].pop("proofs"))
        self.write("ship it")
        self.forget()
        self.quiet(15)
        cachewarmer.check(short=True)
        self.assertTrue(self.texts()[0].endswith(f"{self.goal_file.resolve()}. {LINE.split('. ', 1)[1]}"), self.texts())

    def test_a_goal_the_owner_set_for_it_carries_the_contract_once(self):
        self.ran("goal", str(self.goal_file), "--every", "15", "--id", ME, "--by", "Eve", own=None)
        self.forget()
        self.quiet(15)
        cachewarmer.check(short=True)
        first, = self.texts()
        self.assertIn(ONE_LINE.format(name="quiet", proofs="2 proofs", every=15), first)
        self.forget()
        self.quiet(15)
        cachewarmer.check(short=True)
        self.assertTrue(self.texts()[0].endswith(LINE), self.texts())

    def test_the_one_who_set_it_is_not_told_again(self):
        self.ran("goal", str(self.goal_file), "--every", "15", "--id", ME, "--by", "Eve", own=None)
        self.goal()                          # the session sets it itself: it read the contract
        self.forget()
        self.quiet(15)
        cachewarmer.check(short=True)
        self.assertTrue(self.texts()[0].endswith(LINE), self.texts())

    def test_handover_prints_it_and_the_new_carriers_first_ping_holds_it(self):
        self.goal()
        self.set_up_next()
        said = self.ran("handover", ME, NEXT)
        contract = CONTRACT.format(name="next", proofs="2 proofs", every=15)
        self.assertIn(contract, said)
        for heard in (True, False):
            self.forget()
            self.sessions(self.logged("quiet", 5), self.logged("next", 15))
            cachewarmer.check(short=True)
            text = next(text for text in self.texts() if text.startswith("CacheWarmer goal ping"))
            self.assertEqual(" ".join(contract.splitlines()) in text, heard, text)
            self.assertEqual(LINE in text, not heard, text)

    def test_with_no_command_a_lead_gets_the_card_and_a_worker_does_not(self):
        said = self.ran()
        self.assertTrue(said.startswith(CARD_FIRST), said)
        for command in ("register --purpose", "goal <file> --every 30", "goal proof <n>", "goal pause", "goal done",
                        "wait --thread|--file|--until", "compact begin", "handover <old id> <new id>", "No goal and nothing left: end your turn",
                        "list --json, daily, doctor", "set, pause, resume, goal pace"):
            self.assertIn(command, said)
        [line] = [line for line in said.splitlines() if "handoff begin" in line]
        self.assertIn("only when Eve asks for a new session", line)
        self.assertNotRegex(said.lower(), "hand(ing)? off")
        self.quiet(5, firstMessage="<t3_code_instructions>\nrules")
        self.assertNotIn("goal pause", self.ran())

    def test_register_ends_with_the_card(self):
        said = self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.assertIn("registered quiet", said)
        self.assertIn(CARD_FIRST, said)
        self.assertGreater(said.index(CARD_FIRST), said.index("registered quiet"))

    def test_a_command_with_no_session_id_is_refused_with_the_line_to_run(self):
        program = Path(cachewarmer.__file__).resolve().as_posix()
        for args in (("goal", "done"), ("wait", "clear"), ("handoff", "begin"),
                     ("register", "--purpose", "two words", "--when-idle", "warm")):
            said = self.refused(*args, own=None)
            line = " ".join(f"'{arg}'" if " " in arg else arg for arg in args)
            self.assertIn(f"RLM_SESSION_ID=<your session id> python {program} {line}", said)


class Proofs(Case):
    def setUp(self):
        super().setUp()
        self.goal()

    def marks(self):
        return cachewarmer.load_state()["goals"][ME]["proofs"]

    def ping_text(self):
        self.forget()
        self.quiet(15)
        cachewarmer.check(short=True)
        return self.texts()[0]

    def test_a_proof_is_marked_with_where_it_is_proven_and_the_pings_count_it(self):
        said = self.ran("goal", "proof", "1", "the", "runner", "log")
        self.assertIn("proof 1 marked for quiet: proofs 1 of 2, open 2", said)
        self.assertEqual(self.marks()["1"]["where"], "the runner log")
        self.assertEqual(self.marks()["1"]["text"], "the release job is green")
        self.assertTrue(self.ping_text().endswith(
            "proofs marked 1 of 2, open 2. Go on with the next step that needs nobody. None left: wait (something is due) or "
            "goal pause (only Eve can move it)."))
        self.assertIn("All marked: run goal done.", self.ran("goal", "proof", "2", "the page"))
        self.assertTrue(self.ping_text().endswith("proofs marked 2 of 2. All marked: run goal done."))

    def test_only_a_numbered_proof_of_the_file_as_it_reads_now_with_a_place(self):
        for args, why in ((("5", "x"), "1, 2"), (("two", "x"), "1, 2"), (("1",), "where")):
            said = self.refused("goal", "proof", *args)
            self.assertIn(why, said)
        self.assertEqual(self.marks(), {})

    def test_an_agent_cannot_mark_another_sessions_goal_and_the_owner_can(self):
        self.sessions(self.logged("quiet", 5), self.logged("next", 5))
        said = self.refused("goal", "proof", "1", "x", "--id", ME, own=NEXT)
        self.assertIn("only the session itself or Eve may", said)
        self.assertEqual(self.marks(), {})
        self.ran("goal", "proof", "1", "x", "--id", ME, "--by", "Eve", own=None)
        self.assertIn("1", self.marks())

    def test_a_proof_whose_words_change_loses_its_mark_and_the_next_ping_says_which(self):
        self.ran("goal", "proof", "1", "x")
        self.ran("goal", "proof", "2", "y")
        self.write(scratch.GOAL_FILE.replace("is green", "is green on the desktop"))
        self.assertEqual(self.row()["goal"]["proofs"], {"marked": 1, "total": 2, "open": [1]})
        text = self.ping_text()
        self.assertIn("Proof 1 changed in the file: its mark is dropped.", text)
        self.assertIn("proofs marked 1 of 2, open 1.", text)
        self.assertEqual(list(self.marks()), ["2"])
        self.assertNotIn("changed in the file", self.ping_text())

    def test_goal_done_by_a_lead_is_refused_while_a_proof_is_open_and_the_owner_never(self):
        self.ran("goal", "proof", "1", "x")
        said = self.refused("goal", "done")
        self.assertIn("proofs open: 2", said)
        self.assertIn(ME, cachewarmer.load_state()["goals"])
        self.ran("goal", "done", "--id", ME, "--by", "Eve", own=None)
        self.assertNotIn(ME, cachewarmer.load_state()["goals"])
        self.goal()
        self.ran("goal", "proof", "1", "x")
        self.ran("goal", "proof", "2", "y")
        self.assertIn("goal done for quiet", self.ran("goal", "done"))

    def test_a_file_that_no_longer_reads_cannot_end_the_goal_for_a_lead(self):
        self.write("gone")
        self.assertIn("no longer reads as a goal", self.refused("goal", "done"))

    def test_the_row_and_the_current_file_carry_the_count_and_none_of_the_words(self):
        self.ran("goal", "proof", "2", "a secret place")
        self.assertEqual(self.row()["goal"]["proofs"], {"marked": 1, "total": 2, "open": [1]})
        lead, = cachewarmer.current(cachewarmer.list_sessions()[0], cachewarmer.load_state(),
                                    cachewarmer.local_now())["leads"]
        self.assertEqual(lead["goal"]["proofs"], {"marked": 1, "total": 2, "open": [1]})
        self.assertNotIn("secret", json.dumps(lead))

    def test_the_marks_go_with_the_goal_to_the_new_session(self):
        self.ran("goal", "proof", "1", "x")
        self.set_up_next()
        self.ran("handover", ME, NEXT)
        self.assertEqual(list(cachewarmer.load_state()["goals"][NEXT]["proofs"]), ["1"])


if __name__ == "__main__":
    unittest.main()
