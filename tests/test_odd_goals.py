"""The goal contract in odd cases: a prose answer, the handover, the pause, the far wait, the stuck line, the first line's date."""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_contract  # noqa: E402
import test_goal  # noqa: E402
import test_pause  # noqa: E402
import test_long_wait  # noqa: E402

ME, NEXT = test_goal.ME, "durable-next"
MARK, HEAD = test_contract.MARKER, test_contract.HEAD
OLD_GOAL_TEXT = ("CacheWarmer goal ping {time}: continue the goal in {file}. Do the next step that needs nobody. If "
                 "nothing can be done now, reply with no tool call: 'needs Eve: <what>' when only Eve can move it, else "
                 "'waiting: <for what>'.")


class Installed(test_contract.Case):
    """A saved goal text is the person's, whatever it holds (also the default of an older version); a
    saved `short_ping_text` of an older version is read by nothing."""

    def test_a_saved_goal_text_stays_as_it_is_saved(self):
        self.goal()
        for saved in ("Go on with {file} at {time}.", OLD_GOAL_TEXT):
            self.edit(lambda state: state["settings"].update(goal_text=saved))
            self.assertEqual(cachewarmer.load_state()["settings"]["goal_text"], saved)

    def test_a_saved_short_ping_text_is_not_read(self):
        settings = {**cachewarmer.default_state()["settings"], "short_ping_text": "Go on."}
        self.assertEqual(len(cachewarmer.our_texts(settings)), len(cachewarmer.our_texts(cachewarmer.default_state()["settings"])))
        self.assertFalse(any(pattern.match("Go on.") for pattern in cachewarmer.our_texts(settings)))


class Idle(test_long_wait.Case):
    """The contract no longer teaches `waiting:`, so an answer in prose is the stuck case."""

    def test_three_answers_in_prose_make_a_lead_stuck(self):
        for text in ("Nothing more I can do now; the price question is Eve's.",
                     "Still blocked on Eve's answer, ending the turn.", "No further steps that need nobody."):
            self.answers(self.said(text))
        goal = self.kept()
        self.assertEqual(goal["count"], 3)
        self.assertEqual(goal["last_reply"]["kind"], "waiting")
        self.assertTrue(goal["last_reply"]["text"].startswith("No further steps"))

    def test_the_reply_text_is_cut_to_200_characters(self):
        self.answers(self.said("x" * 300))
        self.assertEqual(len(self.reply()["text"]), 200)

    def test_work_before_the_prose_does_not_count(self):
        self.answers(self.said("The goal is read."))                # the first reply is behind it
        self.answers(self.tool(), self.said("Done with that step, and the next is Eve's."))
        self.assertEqual(self.kept().get("count", 0), 0)
        self.assertIsNone(self.reply())


class Successor(test_pause.Case):
    """A handover to a successor that holds the goal already, and one that is no child."""

    def successor(self, parent="durable-quiet"):
        new = self.session(5_000, 16, name="next")
        path = Path(new["sessionFile"])
        header = json.dumps({"type": "session", "id": NEXT,
                             **({"parentSession": f"C:\\logs\\2026\\{parent}.jsonl"} if parent else {})})
        path.write_text(header + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        self.sessions(self.session(150_000, 16), new)

    def old(self):
        self.at(150_000, minutes=16)
        self.goal()
        self.ran("goal", "proof", "1", "the log")
        self.word()

    def test_a_successor_that_set_the_same_goal_gets_the_marks_and_the_pause(self):
        self.old()
        self.ran("goal", "pause", test_pause.ASK)
        self.successor()
        self.ran("goal", str(self.goal_file), "--every", "15", own=NEXT)     # the handoff skill: "or the new one registers it"
        self.ran("goal", "proof", "2", "the page", own=NEXT)
        said = self.ran("handover", ME, NEXT)
        goal = self.goal_of(NEXT)
        self.assertEqual(sorted(goal["proofs"]), ["1", "2"], "its own mark stays, the old one's comes")
        self.assertEqual(goal["paused"]["text"], test_pause.ASK)
        self.assertFalse(self.parked(NEXT))
        self.assertIn("The pause moved with the goal", said)
        self.assertNotIn(ME, cachewarmer.load_state()["goals"])

    def test_the_same_goal_with_no_pause_moves_the_marks_only(self):
        self.old()
        self.successor()
        self.ran("goal", str(self.goal_file), "--every", "15", own=NEXT)
        self.ran("handover", ME, NEXT)
        goal = self.goal_of(NEXT)
        self.assertIn("1", goal["proofs"])
        self.assertNotIn("paused", goal)
        self.assertFalse(self.parked(NEXT))

    def test_a_successor_that_is_no_child_is_not_parked_and_is_not_told_to_park(self):
        self.old()
        self.ran("goal", "pause", test_pause.ASK)
        self.successor(parent=None)
        said = self.ran("handover", ME, NEXT)
        self.assertFalse(self.parked(NEXT))
        self.assertNotIn(NEXT, self.state()["handoff"])
        self.assertNotIn("told to park", said)
        self.assertEqual(self.tick(), [])

    def test_a_child_of_a_paused_goal_is_not_parked_and_has_nothing_noted(self):
        self.old()
        self.ran("goal", "pause", test_pause.ASK)
        self.successor()
        self.ran("handover", ME, NEXT)
        self.assertFalse(self.parked(NEXT))
        self.assertNotIn(NEXT, self.state()["handoff"])


class Forms(test_contract.Case):
    def read(self, text):
        self.write(text)
        return cachewarmer.read_goal(self.goal_file)

    def test_a_numbered_line_after_the_proofs_ended_is_refused(self):
        said = "a numbered line after the proofs ended: keep the proofs together"
        proofs, lacks = self.read(f"{HEAD}{MARK}\n1. a\n\nNote: the next two matter too.\n\n2. b\n3. c\n")
        self.assertIn(said, lacks)
        for text in (f"{HEAD}{MARK}\n1. a\n\nOut of scope:\n- x\n\n2. b\n", f"{HEAD}{MARK}\n1. a\n\n2. b\n   more\n", f"{HEAD}{MARK}\n1. a\n\nOut of scope:\n- 2. not mine\n",
                     f"{HEAD}{MARK}\n1. a\n# Notes\n2. later notes\n"):
            proofs, lacks = self.read(text)
            self.assertEqual([lack for lack in lacks if "after the proofs" in lack], [], text)
        self.write(f"{HEAD}{MARK}\n1. a\n\nNote\n\n2. b\n")
        self.assertIn(said, self.refused("goal", str(self.goal_file), "--every", "15"))
        self.assertEqual(cachewarmer.load_state()["goals"], {})

    def test_dates_in_the_forms_people_write(self):
        for first in ('Eve, 10th Dec: "x"', 'Eve, Dec 10th: "x"', 'Eve, 22nd March: "x"', 'Eve, 10/12/2026: "x"',
                      'Eve, 1/2/26: "x"', 'Eve (Thursday 10 December 2026): "x"', 'Eve, 2026-12-10: "x"'):
            proofs, lacks = self.read(f"{first}\n{MARK}\n1. a\n")
            self.assertEqual(lacks, [], first)
        for first in ('Eve, some day: "x"', 'Eve, 3rd place: "x"', "Eve, version 1/2: x"):
            self.assertTrue(self.read(f"{first}\n{MARK}\n1. a\n")[1], first)

    def test_a_bold_number_is_a_proof(self):
        proofs, lacks = self.read(f"{HEAD}{MARK}\n**1.** a\n**2.** b\n3) c\n")
        self.assertEqual((lacks, proofs), ([], {1: "a", 2: "b", 3: "c"}))

    def test_an_indented_number_is_a_proof_only_if_it_is_the_next_number(self):
        proofs, lacks = self.read(f"{HEAD}{MARK}\n1. a\n  1. sub one\n  2. sub two\n2. b\n")
        self.assertEqual(lacks, [])
        self.assertEqual(sorted(proofs), [1, 2])
        self.assertIn("sub one", proofs[1])
        self.assertEqual(proofs[2], "b")
        proofs, lacks = self.read(f"{HEAD}{MARK}\n1. a\n 2. b\n")           # the next number: a proof
        self.assertEqual((lacks, sorted(proofs)), ([], [1, 2]))
        proofs, lacks = self.read(f"{HEAD}{MARK}\n1. a\n1. again\n")         # not indented: twice, as before
        self.assertEqual(lacks, ["number 1 is used twice"])


class Paused(test_pause.Case):
    """A paused goal holds a wake."""

    def test_wait_is_refused_while_the_goal_is_paused(self):
        self.paused(150_000)
        code, said = self.run_main("wait", "--until", test_goal.ago(0), "--for", "x")
        self.assertEqual(code, 1, said)
        self.assertIn("this goal is paused for Eve: his message ends the pause", said)
        self.assertEqual(cachewarmer.load_state()["waits"], {})

    def test_a_wait_in_the_state_of_a_paused_lead_wakes_nobody_and_stays(self):
        self.paused(150_000)
        self.put(waits={ME: {"until": test_goal.ago(1), "file": None, "thread": None, "at": test_goal.ago(30)}})
        before = len(self.sent())
        cachewarmer.check(short=True)
        self.assertEqual(self.texts()[before:], [])
        self.assertIn(ME, cachewarmer.load_state()["waits"])

    def test_a_wait_set_before_a_pause_that_ended_is_not_kept_from_waking(self):
        self.at(150_000)
        self.goal()
        self.ran("wait", "--until", test_goal.ago(0), "--for", "x")
        before = len(self.sent())
        cachewarmer.check(short=True)
        self.assertTrue(any("continue" in text for text in self.texts()[before:]))


class LongWait(test_goal.Case):
    """The long-wait line is for a time alone that ends later than the limit, and for nothing else."""

    def test_only_a_time_alone_later_than_the_limit_gets_it(self):
        far = test_long_wait.ahead(30 * 60)
        for args, line in ((("--until", far), True), (("--until", test_long_wait.ahead(21 * 60)), True),
                           (("--until", test_long_wait.ahead(120)), False), (("--until", test_long_wait.ahead(61)), False),
                           (("--until", test_long_wait.ahead(59)), False), (("--file", str(self.goal_file)), False),
                           (("--thread", test_goal.THREAD), False),
                           (("--until", far, "--file", str(self.goal_file)), False),
                           (("--until", test_long_wait.ahead(30), "--thread", test_goal.THREAD), False)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.quiet(5)
            with mock.patch.object(cachewarmer, "context_of", return_value=150_000), \
                    mock.patch.object(cachewarmer, "start_of", return_value=10_000):
                said = self.ran("wait", *args, *(("--for", "the job") if "--until" in args else ()))
            self.assertEqual(test_long_wait.HANDS in said, line, (args, said))


class Carried(test_long_wait.Case):
    """The contract is spent only by a message that carried it."""

    def spoil(self):
        self.edit(lambda state: state["goals"][ME].update(contract_due=True))
        self.write("no longer a goal")

    def write(self, text):
        self.goal_file.write_text(text, encoding="utf-8")

    def test_a_ping_that_said_the_file_does_not_read_keeps_the_contract_due(self):
        self.spoil()
        self.pinged_goal()
        self.assertIn("no longer reads as a goal", self.texts()[0])
        self.assertTrue(self.kept().get("contract_due"))
        self.goal_file.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.forget()
        self.quiet(40)
        before = len(self.sent())
        cachewarmer.check(short=True)
        self.assertIn("Goal set for", self.texts()[before])
        self.assertNotIn("contract_due", self.kept())

    def test_a_wake_that_said_the_file_does_not_read_keeps_it_too(self):
        self.spoil()
        self.ran("wait", "--until", test_goal.ago(0), "--for", "x")
        before = len(self.sent())
        cachewarmer.check(short=True)
        self.assertIn("no longer reads as a goal", "".join(self.texts()[before:]))
        self.assertTrue(self.kept().get("contract_due"))


class StuckLine(test_long_wait.Case):
    """The stuck line is no park line."""

    def test_the_setting_can_word_it(self):
        self.edit(lambda state: state["settings"].update(handoff_texts={"stuck": "CacheWarmer: go and wait."}))
        self.three()
        self.assertEqual(self.texts()[-1], "CacheWarmer: go and wait.")


class Texts(test_contract.Case):
    """The words of the contract."""

    def test_rule_5_says_it_is_for_a_turn_that_is_no_answer_to_the_owner(self):
        self.assertIn("5. A turn that is not an answer to Eve ends on 3 or 4, never on nothing. Do what each answer and "
                      "each CacheWarmer message says next: it is Eve's word.", cachewarmer.for_owner(cachewarmer.CONTRACT))

    def test_text_b_says_proofs_marked(self):
        self.goal()
        self.ran("goal", "proof", "1", "the log")
        self.assertIn("proofs marked 1 of 2, open 2. Go on", cachewarmer.goal_words(self.state()["goals"][ME], "quiet"))
        self.ran("goal", "proof", "2", "the page")
        self.assertIn("proofs marked 2 of 2. All marked: run goal done.",
                      cachewarmer.goal_words(self.state()["goals"][ME], "quiet"))


if __name__ == "__main__":
    unittest.main()
