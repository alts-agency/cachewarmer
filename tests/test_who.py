"""Who may say `--by Eve`: a call with no session behind it, and a depth-0 Prime lead that quotes a message
Eve typed in its own log (`--words`). Nobody else; the refusal says why."""
import os
import unittest

import support  # noqa: F401  (puts the program on the path)
import cachewarmer
import scratch
import test_register
from test_register import entry

SAID = "Please keep the release on hold until Friday, and tell me before you touch the desktop."
LEAD = "durable-lead"
ASKS = {"set": ("set", "durable-quiet", "off"), "park": ("park", "durable-quiet"), "pause": ("pause", "--until", "23:59"),
        "resume": ("resume",), "pace": ("goal", "pace", "15", "--id", "durable-quiet"),
        "begin": ("handoff", "begin", "--id", "durable-quiet"),
        "register": ("register", "--id", "durable-quiet", "--purpose", "x", "--when-idle", "warm"),
        "handover": ("handover", "durable-quiet", "durable-lead")}


class Who(test_register.Case):
    def setUp(self):
        super().setUp()
        self.any_size()
        self.lead(entry(30, content=SAID))

    def lead(self, *lines, **row):
        """The session that runs the commands, with these lines in its log, and a second one to act on."""
        lead = self.logged("lead", 20, *lines)
        self.sessions(lead | row, self.logged("quiet", 39))
        os.environ["RLM_SESSION_ID"] = LEAD

    def ask(self, what, words=None, by="Eve"):
        return self.run_cli(*ASKS[what], "--by", by, *(["--words", words] if words is not None else []))

    # (a) no session behind the call: the tray, his own shell
    def test_a_call_with_no_session_behind_it_is_the_owner(self):
        os.environ.pop("RLM_SESSION_ID")
        self.assertEqual(self.ask("set").returncode, 0)
        self.assertEqual(self.state()["changes"]["durable-quiet"]["by"], "Eve")
        self.assertIn("change: set off quiet by Eve\n", self.log())

    # (c) a depth-0 Prime lead that carries his word
    def test_a_lead_that_quotes_a_message_the_owner_typed_in_its_own_log_acts_for_him_and_the_log_says_how(self):
        for what in ("pause", "register", "set"):
            done = self.ask(what, "keep the release on hold")
            self.assertEqual(done.returncode, 0, (what, done.stderr))
        self.assertEqual(self.state()["changes"]["durable-quiet"]["by"], "Eve")
        self.assertIn('change: set off quiet by Eve via lead: "keep the release on hold"\n', self.log())
        self.assertEqual(self.state()["owner_set"]["durable-quiet"]["on"], False)       # and it is Eve's, as his own is

    def test_the_words_are_found_with_spaces_made_one_and_case_left_out(self):
        self.assertEqual(self.ask("set", "  KEEP the   RELEASE\non hold").returncode, 0)
        self.assertIn('by Eve via lead: "KEEP the RELEASE on hold"', self.log())

    def test_the_whole_message_is_a_part_of_it(self):
        self.assertEqual(self.ask("set", SAID).returncode, 0)

    def test_every_command_that_takes_by_is_held_to_it(self):
        for what in ASKS:
            for words in (None, "", "the release is on hold, he said", "keep the release"[:11]):
                done = self.ask(what, words)
                self.assertEqual(done.returncode, 1, (what, words))
                self.assertIn("quote the message of Eve that says it", done.stderr)
        self.assertFalse((self.home / "state.json").exists() and self.state().get("changes"))

    def test_words_a_message_of_his_does_not_hold_are_refused(self):
        done = self.ask("set", "tell me before you touch the laptop")
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"session {LEAD} may not say it is Eve: quote the message of Eve that says it", done.stderr)
        self.assertIn(f"change refused: set durable-quiet by Eve (session {LEAD} may not say it is Eve", self.log())

    def test_what_is_not_a_message_he_typed_does_not_count(self):
        for line in (entry(25, role="assistant", content="Keep the release on hold until Friday, as asked"),
                     entry(25, kind="agent_message"),
                     entry(25, content="[T3 Code] Keep the release on hold until Friday, as asked"),
                     entry(25, content="<t3_code_instructions> keep the release on hold until Friday"),
                     entry(25, role="toolResult", content="keep the release on hold until Friday")):
            self.lead(line)
            self.assertEqual(self.ask("set", "keep the release on hold until Friday").returncode, 1, line[:80])

    def test_another_sessions_log_is_not_his_word_to_this_one(self):
        other = self.logged("other", 20, entry(30, content="Never touch the production database again."))
        self.sessions(self.logged("lead", 20, entry(30, content=SAID)), self.logged("quiet", 39), other)
        self.assertEqual(self.ask("set", "never touch the production").returncode, 1)

    def test_a_whole_message_of_any_length_can_be_carried_as_he_says_yes(self):
        """'Yes' may be his whole answer."""
        for said, words, code in (("Yes", "yes", 0), ("Yes.", "YES", 0), ("Yes, but only the laptop", "yes", 1),
                                  ("Go on", "go", 1), ("Go on", "go on.", 0)):
            self.lead(entry(30, content=said))
            self.assertEqual(self.ask("set", words).returncode, code, (said, words))
        self.assertIn('by Eve via lead: "yes"', self.log())

    def test_the_refusal_and_the_card_say_both_ways(self):
        done = self.ask("set", "no")
        for words in ("his newest message", "12 or more characters of one he typed"):
            self.assertIn(words, done.stderr)
            self.assertIn(words, cachewarmer.CARD)

    def test_the_first_message_of_a_lead_is_a_program_s_and_never_his_word(self):
        """Every lead starts with 'Read AGENTS.md of this folder and take over', written by a program."""
        first = "Read AGENTS.md of this folder and take over"
        self.lead(entry(60, content=first), firstMessage=first)
        for words in ("Read AGENTS.md", first, "take over"):
            self.assertEqual(self.ask("set", words).returncode, 1, words)
        self.lead(entry(60, content=first), entry(30, content=SAID), firstMessage=first)
        self.assertEqual(self.ask("set", "keep the release on hold").returncode, 0)        # what he typed after it is his

    def test_a_whole_short_message_counts_only_while_it_is_the_newest_he_typed(self):
        """A `yes` of nine days ago is not a yes to anything now."""
        self.lead(entry(60, content="Yes"), entry(30, content="Carry on with the laptop, and leave the desktop alone."))
        self.assertEqual(self.ask("set", "yes").returncode, 1)
        self.assertEqual(self.ask("set", "Carry on with the laptop").returncode, 0)        # a part of 12 or more, of the newest
        self.lead(entry(60, content="Yes"), entry(30, content="ok"))
        self.assertEqual(self.ask("set", "yes").returncode, 1)
        self.assertEqual(self.ask("set", "ok.").returncode, 0)                           # the newest, whole
        self.lead(entry(60, content="Yes"))
        self.assertEqual(self.ask("set", "yes").returncode, 0)

    def test_a_part_of_twelve_characters_or_more_counts_from_any_message_he_typed(self):
        self.lead(entry(60, content=SAID), entry(30, content="ok"), entry(10, content="and the laptop"))
        self.assertEqual(self.ask("set", "keep the release on hold").returncode, 0)
        self.assertEqual(self.ask("set", SAID).returncode, 0)

    def test_the_pause_a_lead_makes_for_him_is_noted_by_owner_alone(self):
        """`paused.by` is read like `changes`, `Eve`; the log has the words."""
        goal = self.folder / "goal.md"
        goal.write_text(scratch.GOAL_FILE, encoding="utf-8")
        done = self.run_cli("goal", str(goal), "--every", "30")
        self.assertEqual(done.returncode, 0, done.stderr)
        done = self.run_cli("goal", "pause", "which page | a or b | a", "--by", "Eve", "--words", "keep the release on hold")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.state()["goals"][LEAD]["paused"]["by"], "Eve")
        self.assertIn('change: goal pause lead by Eve via lead: "keep the release on hold"', self.log())

    def test_a_part_must_be_at_least_twelve_characters(self):
        self.assertEqual(self.ask("set", "on hold until").returncode, 0)             # 13
        self.assertEqual(self.ask("set", "on hold unti").returncode, 0)              # 12
        self.assertEqual(self.ask("set", "on hold unt").returncode, 1)               # 11
        self.assertEqual(self.ask("set", "                 on  hold   ").returncode, 1)     # spaces are not characters

    # nobody else
    def test_a_t3_thread_may_not(self):
        self.lead(entry(30, content=SAID), firstMessage="<t3_code_instructions> do it")
        done = self.ask("set", "keep the release on hold")
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"session {LEAD} is a T3 thread: it may not say it is Eve", done.stderr)

    def test_a_sub_agent_may_not(self):
        self.lead(entry(30, content=SAID), rlmDepth=1)
        done = self.ask("set", "keep the release on hold")
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"session {LEAD} is a sub-agent: it may not say it is Eve", done.stderr)

    def test_a_session_that_is_not_listed_may_not(self):
        os.environ["RLM_SESSION_ID"] = "durable-gone"
        done = self.ask("set", "keep the release on hold")
        self.assertEqual(done.returncode, 1)
        self.assertIn("session durable-gone is not a listed Prime session: it may not say it is Eve", done.stderr)

    def test_a_list_that_cannot_be_read_refuses_too(self):
        done = self.run_cli(*ASKS["set"], "--by", "Eve", "--words", "keep the release on hold", fail="sessions")
        self.assertEqual(done.returncode, 1)
        self.assertIn("may not say it is Eve", done.stderr)
        self.assertNotIn("SECRET", done.stderr + self.log())

    def test_a_refusal_changes_nothing(self):
        self.ask("set", "no such words in his log")
        self.assertFalse((self.home / "state.json").exists() and self.state().get("changes"))

    def test_by_a_name_that_is_not_the_owner_is_not_asked_for_words(self):
        self.assertEqual(self.run_cli("set", "durable-quiet", "off", "--by", "lead").returncode, 1)        # as before: only Eve
        self.assertEqual(self.run_cli("register", "--id", LEAD, "--purpose", "x", "--when-idle", "warm",
                                      "--by", "me").returncode, 0)

    def test_the_owner_via_cannot_be_said_by_a_session_in_the_name(self):
        done = self.ask("set", None, by="Eve via lead: \"keep the release on hold\"")
        self.assertEqual(done.returncode, 1)
        self.assertIn("quote the message of Eve that says it", done.stderr)


class Found(unittest.TestCase):
    def test_the_comparison(self):
        """(words, his message, found in the newest he typed, found in an older one)"""
        for words, text, newest, older in (
                ("keep  the RELEASE", "x Keep the\n release y", True, True), ("keep the re", "keep the release", False, False),
                ("abcdefghijkl", "x ABCDEFGHIJKL y", True, True), ("abcdefghijkl", "abcdefghijk", False, False),
                ("yes", "Yes", True, False), ("yes", "Yes.", True, False), ("Yes!", "yes", True, False),
                (" go  on ", "Go on?!", True, False), ("yes", "Yes, but only the laptop", False, False),
                ("yes", "say yes to it please", False, False), ("", "Yes", False, False), (".", "...", False, False),
                ("go", "ok go", False, False), ("go on and on", "Go on and on!", True, True)):
            self.assertEqual(cachewarmer.quoted(words, text, True), newest, (words, text))
            self.assertEqual(cachewarmer.quoted(words, text, False), older, (words, text, "an older one"))


if __name__ == "__main__":
    unittest.main()
