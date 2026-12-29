"""The setting `owner`: whose sessions these are. Who may say `--by`, what is written as `by`, what a click in the window
sends, and the name in what a session is told, in each refusal and in the log."""
import ast
import contextlib
import io
import json
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock

import support  # noqa: F401  (puts the program on the path)
import cachewarmer
import scratch
import test_end
import test_handoff
import test_lead_tools
import test_measure
import test_register
import test_row
import test_short
import test_who
import tray
from test_goal import ago
from test_register import entry

QUIET, LEAD = "durable-quiet", "durable-lead"
NAMED = "M" + "ax"                           # the name the program was written for, put together: no file here holds it
SAID = "Please keep the release on hold until Friday."
LONGEST = "Ann " + "x" * 60                  # as long as a name may be
UNUSABLE = ("cli", "CLI", " Cli\u200e", "session x", "Session x", "session", "", "  ", 5, None, ["Ann"])


class Case(test_register.Case):
    def setUp(self):
        super().setUp()
        for name, value in (("default_state", scratch.SHIPPED), ("HOME", self.home)):
            patch = mock.patch.object(cachewarmer, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("RLM_SESSION_ID", None)
        # `tray.local` is called with no `run_cli` around it: the stand-in there too
        os.environ.update(CACHEWARMER_PRIME=str(scratch.ROOT / "tests/fake_prime.py"), FAKE_DIR=str(self.folder), FAKE_FAIL="")

    def home_of(self, *owner, **state):
        """A home with the lead tools on whose setting `owner` is this, or is not there."""
        self.save(**{**state, "settings": {"lead_tools": True, **state.get("settings", {}), **({"owner": owner[0]} if owner else {})}})

    def ran(self, *args):
        done = self.run_cli(*args)
        self.assertEqual(done.returncode, 0, (args, done.stdout, done.stderr))
        return done.stdout

    def refused(self, *args):
        before = cachewarmer.load_state(whole=True)
        done = self.run_cli(*args)
        self.assertEqual((done.returncode, cachewarmer.load_state(whole=True)), (1, before), (args, done.stdout))
        return done.stderr

    def lead(self, *lines, **row):
        self.sessions(self.logged("lead", 20, *lines) | row, self.logged("quiet", 39))


class Name(Case):
    def test_the_name_in_any_case_and_the_word_owner_are_the_owner(self):
        for by in ("Ann", "ANN", "owner", "Owner", " ann "):
            self.home_of("Ann")
            self.ran("set", QUIET, "off", "--by", by)
            state = self.state()
            self.assertEqual((state["changes"][QUIET]["by"], state["owner_set"][QUIET]["on"]), ("Ann", False), by)
            self.assertTrue(self.log().endswith("set off quiet by Ann\n"), by)

    def test_another_name_is_not(self):
        self.home_of("Ann", paused_until="2999-01-01T09:00")
        for by in ("Eve", "the user", "Ann B", "An", "Eve via x"):
            self.refused("resume", "--by", by)

    def test_with_no_setting_it_is_the_user(self):
        for by in ("the user", "The User", "owner"):
            self.home_of()
            self.ran("pause", "--until", "23:59", "--by", by)
            self.assertEqual(self.state()["changes"]["all"]["by"], "the user")
        self.refused("pause", "--until", "23:58", "--by", "Eve")

    def test_a_row_the_owner_switched_off_or_parked_says_you_or_the_name_that_is_set(self):
        self.sessions(self.logged("quiet", 39))
        for owner, who in (((), "you"), (("",), "you"), (("cli",), "you"), (("Ann",), "Ann")):
            for word, change in (("off", lambda: tray.local("set", QUIET, False)),            # the window's own click
                                 ("off", lambda: self.ran("set", QUIET, "off", "--by", "owner")),
                                 ("parked", lambda: self.ran("park", QUIET, "--by", "owner"))):
                self.home_of(*owner)
                change()
                [row] = tray.local("list")["sessions"]
                now = cachewarmer.local_now()
                self.assertEqual(tray.sentence(row, tray.state_of(row), "", now)[0]["text"],
                                 f"{word}, by {who}, {now.day} {now:%b}".replace("parked,", "parked"), (owner, word))

    def test_a_value_that_would_make_everyone_the_owner_or_cannot_be_used_counts_as_not_set(self):
        for value in UNUSABLE:
            for own in (None, "x"):
                self.home_of(value, paused_until="2999-01-01T09:00")
                with mock.patch.dict(os.environ, {"RLM_SESSION_ID": own} if own else {}):
                    self.refused("resume")
            self.ran("resume", "--by", "the user")

    def test_it_is_one_printable_line_of_at_most_64_characters(self):
        for value, name in ((" Ann\n  Lee ", "Ann Lee"), ("An\u202en", "Ann"), ("a" * 70, "a" * 64), ("Ann\ud800", "Ann"),
                            ("Zoë", "Zoë"), (LONGEST + " y", LONGEST)):
            self.home_of(value)
            self.assertEqual(cachewarmer.owner(), name)
            self.ran("set", QUIET, "off", "--by", value.replace("\ud800", "").replace("\u202e", ""))
            self.assertEqual(self.state()["changes"][QUIET]["by"], name)

    def test_a_quote_and_a_lead_given_outside_a_session_are_cut_in_the_log_too(self):
        """There `--by` comes as it was typed, not from `owner_via`, which cuts a quote made in a session."""
        self.home_of("Ann")
        whole = f'Ann via x: "{"w" * 200}"'
        for by, logged in ((f'Ann via x: "{"w" * 260}"', whole), (f'owner via x: "{"w" * 201}"', whole), (whole, whole),
                           ("ann via " + "n" * 300, "ann via " + "n" * 64), (f'Ann via {"n" * 300}: "yes"', f'Ann via {"n" * 64}: "yes"')):
            self.ran("set", QUIET, "off", "--by", by)
            self.assertTrue(self.log().endswith(f"change: set off quiet by {logged}\n"), by)
            self.assertEqual((cachewarmer.author(logged), self.state()["changes"][QUIET]["by"]), (logged, "Ann"))
        self.refused("handover", QUIET, QUIET[:-1], "--by", f'Ann via x: "{"w" * 260}"')
        self.assertNotIn("w" * 201, self.log())

    def test_what_is_saved_as_the_owners_stays_the_owners(self):
        at = "2026-12-06T10:00:00+08:00"
        self.home_of("Eve", off=[QUIET], changes={QUIET: {"what": "set off", "by": "Eve", "at": at}},
                     owner_set={QUIET: {"on": False, "at": at}}, owner_park={QUIET: at}, parked={QUIET: at})
        since = cachewarmer._since(at)
        self.assertEqual(self.refused("set", QUIET, "on", "--by", "someone"),
                         f"change refused: set on quiet by someone (Eve set it {since})\n")

    def test_a_typed_message_ends_a_park_and_a_goals_pause_as_the_owner(self):
        self.lead(entry(5, content=SAID))
        goal = {"file": "g.md", "every": 15, "since": ago(90)}
        self.home_of("Ann", parked={LEAD: ago(30)},
                     goals={LEAD: {**goal, "paused": {"text": "which?", "at": ago(30), "by": "Ann"}}})
        self.run_cli("check")
        self.assertIn("change: wake lead by Ann\n", self.log())
        self.assertIn("change: goal pause ended for lead by Ann\n", self.log())
        self.assertEqual((self.state()["changes"][LEAD]["by"], self.state()["parked"]), ("Ann", {}))


class InASession(Case):
    def setUp(self):
        super().setUp()
        self.home_of("Ann")
        self.lead(entry(30, content=SAID))
        os.environ["RLM_SESSION_ID"] = LEAD

    WAYS = (("--by", "owner"), ("--by", "Ann"), ("--by", "ann"), ("--by", "owner via x"), ("--by", "Ann via x"))

    def test_every_way_to_say_owner_needs_a_message_that_was_typed(self):
        for way in self.WAYS:
            for words in ((), ("--words", "owner"), ("--words", "this was never typed here")):
                self.assertIn("may not say it is Ann: quote the message of Ann", self.refused("set", QUIET, "off", *way, *words))

    def test_a_quote_of_one_passes_and_the_log_says_how(self):
        for way in self.WAYS:
            self.home_of("Ann")
            self.ran("set", QUIET, "off", *way, "--words", "keep the release on hold")
            self.assertTrue(self.log().endswith('by Ann via lead: "keep the release on hold"\n'), way)
            self.assertEqual(self.state()["changes"][QUIET]["by"], "Ann")

    def test_a_longer_text_that_is_cut_to_the_name_passes_the_gate_no_more_than_the_name(self):
        for name, by in ((LONGEST, LONGEST + "x"), (LONGEST[:-1], LONGEST[:-1] + " x"), (LONGEST, f"{LONGEST} via x")):
            self.home_of(name)
            self.assertIn("quote the message", self.refused("set", QUIET, "off", "--by", by))

    def test_a_name_and_the_words_of_a_window_are_the_owners_without_a_session_only(self):
        self.home_of("Bob")
        self.assertIn("by Ann (only the session itself", self.refused("set", QUIET, "off", "--by", "Ann", "--words", "owner"))
        del os.environ["RLM_SESSION_ID"]
        self.refused("set", QUIET, "off", "--by", "Ann", "--words", "the owner")
        self.refused("set", QUIET, "off", "--words", "owner")
        self.ran("set", QUIET, "off", "--by", "Ann", "--words", "owner")
        self.assertEqual(self.state()["changes"][QUIET]["by"], "Bob")
        self.assertTrue(self.log().endswith("by Bob\n"))


class Hints(Case):
    def test_the_hint_of_a_held_handoff_and_the_card_are_taken_as_printed(self):
        self.lead(entry(30, content=SAID))
        for owner, shown in (((), "'the user'"), (("O'Neil",), shlex.quote("O'Neil")), (("Ann",), "Ann")):
            self.home_of(*owner)
            with mock.patch.dict(os.environ, {"RLM_SESSION_ID": LEAD}):
                held = self.run_cli("handoff", "begin")
                card = self.ran()
            self.assertEqual(held.returncode, 3, held.stderr)
            self.assertIn(f"  `--by {shown} --words", card.splitlines()[-1].replace("` only with his own typed words:", ""))
            for text in (held.stdout, card.splitlines()[-1]):
                self.assertNotRegex(text, r"\{\w+\}|--by " + NAMED)
                self.assertIn(f"--by {shown}", text)
                self.ran("pause", "--until", "23:59", *shlex.split(f"--by {shown}"))
                self.assertEqual(self.state()["changes"]["all"]["by"], cachewarmer.owner())

    def test_the_card_of_one_that_is_off_or_on_the_5_minute_cache_has_its_line_replaced(self):
        self.home_of("Ann", off=[QUIET])
        with mock.patch.dict(os.environ, {"RLM_SESSION_ID": QUIET}):
            off = self.ran()
            self.home_of("Ann")
            self.sessions(self.logged("quiet", 1, price=test_short.SHORT))
            short = self.ran()
        self.assertIn("This session is switched off", off)
        self.assertIn("not while you are switched off", off)
        self.assertIn("This session is on the 5-minute cache and never pinged.", short)
        for text in (off, short):
            self.assertNotIn(cachewarmer.CARD_WARM, text)
            self.assertIn("  `--by Ann` only with", text.splitlines()[-1])

    def test_help_holds_any_name_and_needs_no_state_that_reads(self):
        self.home_of("100% Ann")
        for command, words in (("goal", "what 100% Ann is asked"), ("goal", "with `--by '100% Ann'` from a lead"),
                               ("handoff", "with `--by '100% Ann'`")):
            self.assertIn(words, " ".join(self.help(command).split()))
        (self.home / "state.json").write_text("{", encoding="utf-8")
        self.assertIn("what the user is asked", " ".join(self.help("goal").split()))
        self.assertIn("only when the user asks for a new session", " ".join(self.help().split()))

    def help(self, *command):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ended:
            cachewarmer.main([*command, "--help"])
        self.assertEqual(ended.exception.code, 0)
        return out.getvalue()


class Window(Case):
    def test_a_click_is_written_as_the_owners(self):
        self.home_of("Ann", goals={QUIET: {"file": "g.md", "every": 15, "since": ago(90)}})
        for click in (("set", QUIET, False), ("pace", QUIET, "30"), ("pause", "2999-01-01T09:00"), ("resume",)):
            tray.local(*click)
            self.assertTrue(self.log().endswith(" by Ann\n"), self.log())
        self.assertEqual({change["by"] for change in self.state()["changes"].values()}, {"Ann"})

    def test_another_machine_is_told_the_name_and_that_it_is_the_owner(self):
        for name, by in (("Eve", "Eve"), ("the user", '"the user"'), ('a"; rm x', "owner"), ("-x", "owner"), ("Zoë", "owner"),
                         ("a$b", "owner"), ("%PATH%", "owner"), ("A. B-c_1", '"A. B-c_1"'), (None, "owner")):
            self.home_of(name)
            if name is None:
                (self.home / "state.json").write_text("{", encoding="utf-8")
            with mock.patch("subprocess.run", return_value=CompletedProcess([], 0, "{}", "")) as run:
                tray.Remote("other", "k")("set", "abc-1", False)
                tray.Remote("other", "k")("list")
            self.assertEqual([call.args[0][-1] for call in run.call_args_list],
                             [f"k set abc-1 off --by {by} --words owner --json", "k list --json"])


class Named:
    """Mixin: the settings as they ship, with the lead tools on and this owner."""
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(cachewarmer, "default_state", scratch.SHIPPED)
        patch.start()
        self.addCleanup(patch.stop)
        self.owned()

    def owned(self, *owner, **state):
        self.home.mkdir(parents=True, exist_ok=True)
        settings = {"lead_tools": True, **({"owner": owner[0]} if owner else {}), **state.pop("settings", {})}
        (self.home / "state.json").write_text(json.dumps({**state, "settings": settings}), encoding="utf-8")


class Words(Named, test_handoff.Case):
    def said(self, *args, code=0, own=QUIET):
        given, text = self.run_main(*args, own=own)
        self.assertEqual(given, code, (args, text))
        self.assertNotRegex(text, rf"\b{NAMED}\b|\{{", args)
        return text

    def test_a_signal_ends_with_the_owners_yes(self):
        for owner, yes in (((), "This counts as the user's yes."), (("Ann",), "This counts as Ann's yes."),
                           (("A{size} \\1",), "This counts as A{size} \\1's yes.")):
            self.owned(*owner)
            self.forget()
            self.at(390_000)
            [text] = self.tick()
            self.assertTrue(text.endswith(yes), text)

    def test_every_answer_and_message_names_the_user(self):
        self.at(50_000)
        card = self.said()
        self.assertIn("The user's switches, refused for agents", card)
        self.assertIn("only when the user asks for a new session", card)
        set_ = ("goal", str(self.goal_file), "--every", "15")
        said = self.said(*set_)
        self.assertIn("4. Only the user can move it", said)
        self.assertIn("not an answer to the user ends on 3 or 4", said)
        self.assertIn("it is the user's word.", said)
        self.said("goal", "pace", "off", "--by", "the user", "--id", QUIET, own=None)
        said = self.said(*set_)
        self.assertIn("no goal ping, as the user's pace is off", said)
        self.assertIn("\nThe user's pace stays: off", said)
        self.said("goal", "pace", "15", "--by", "owner", "--id", QUIET, own=None)
        said = self.said("goal", "pause", "A or B?")
        self.assertIn("If any of these can move without the user, do it first", said)
        self.assertIn("and the user's message ends the pause. End your turn", said)
        self.assertTrue(said.endswith("; the user's message reaches you either way.\n"), said)
        self.assertIn("this goal is paused for the user: his message ends the pause",
                      self.run_main("wait", "--until", "23:59", "--for", "x")[1])
        self.assertIn("If the user asked for it", self.said("handoff", "begin", code=3))
        self.assertIn("If the user asked for it", self.said("compact", "begin", code=3))
        self.assertIn("the user's message reaches", self.said("park", QUIET))
        self.assertIn("the user's message reaches", self.said("register", "--purpose", "lead", "--when-idle", "park"))
        self.assertIn("the user's message reaches", self.said("goal", "done"))
        self.at(390_000)
        said = self.said("handoff", "begin", code=3)
        self.assertIn("only the user's word starts a new session", said)
        self.assertIn("If the user did ask", said)
        self.assertIn("compact.run(", self.said("compact", "begin"))

    def test_a_goal_ping_and_a_wake_name_the_user(self):
        self.at(50_000, minutes=20)
        self.said("goal", str(self.goal_file), "--every", "15", "--by", "owner", "--id", QUIET, own=None)
        [first] = self.tick()                            # the contract, to one that did not set it
        self.assertIn("4. Only the user can move it", first)
        self.said("wait", "--file", str(self.goal_file))
        [wake] = self.tick()
        self.assertIn("goal pause (only the user can move it).", wake)
        for text in (first, wake):
            self.assertNotRegex(text, rf"\b{NAMED}\b|\{{")

    def test_a_handover_to_a_parked_session_names_the_user(self):
        self.sessions(self.session(50_000), self.session(40_000, name="next"))
        self.said("goal", str(self.goal_file), "--every", "15")
        self.said("park", "durable-next", "--by", "owner", own=None)
        said = self.said("handover", QUIET, "durable-next", "--by", "owner", own=None)
        self.assertIn("next is parked: it stays cold until the user writes to it.", said)

    def test_a_file_that_is_no_goal_is_answered_with_a_form_that_is_one(self):
        self.goal_file.write_text("nothing", encoding="utf-8")
        said = self.run_main("goal", str(self.goal_file), "--every", "15")[1]
        self.assertIn('as: The user, 10 Dec: "<your words>"', said)
        self.goal_file.write_text(said.split("The form:\n")[1], encoding="utf-8")
        self.said("goal", str(self.goal_file), "--every", "15")

    def test_the_form_passes_as_printed_for_any_name_and_still_does_under_another(self):
        for name in ("3 Bo", "007", "_x", "\U0001F642", "(3)", "5 May", "2nd-floor team", "Zoë", "Ann"):
            self.owned(name)
            self.goal_file.write_text("nothing", encoding="utf-8")
            form = self.run_main("goal", str(self.goal_file), "--every", "15")[1].split("The form:\n")[1]
            self.assertTrue(form.startswith(f"{name}, 10 Dec: "), form)
            for text in (form, f"**{form.replace(chr(10), '**' + chr(10), 1)}"):
                self.goal_file.write_text(text, encoding="utf-8")
                self.said("goal", str(self.goal_file), "--every", "15")
            self.edit(lambda state: state["settings"].update(owner="Someone"))
            self.assertIn("proofs marked 0 of 1", cachewarmer.goal_words(self.state()["goals"][QUIET], "quiet"), name)

    def test_a_first_line_that_names_nobody_is_refused(self):
        for first in ('10 Dec: "ship it"', '10 Dec: "ship it, 12 Dec"', '**10 Dec**: "a, 12 Dec"', '2026-12-10 - "a, 12 Dec"',
                      '1. 10 Dec: "x"', ', 10 Dec: "x"', '3 Bo: "x"', '007 "x"'):
            self.goal_file.write_text(f"{first}\n{cachewarmer.GOAL_MARK}\n1. a\n", encoding="utf-8")
            self.assertIn("naming whose words", " ".join(cachewarmer.read_goal(self.goal_file)[1]), first)

    def test_what_a_user_wrote_is_never_filled(self):
        self.owned("Ann")
        self.goal_file.write_text(scratch.GOAL_FILE.replace("the page shows it", "{owner} and {Owner} see {by}"), encoding="utf-8")
        for args in (("goal", str(self.goal_file), "--every", "15"), ("goal", "pause", "is {owner} right?")):
            said = self.run_main(*args)[1]
            self.assertIn("2. {owner} and {Owner} see {by}\n", said)
        self.assertIn("Goal paused for quiet: is {owner} right?\n", said)
        self.sessions({**self.session(50_000, minutes=20), "sessionName": "{owner}"})
        self.run_main("goal", str(self.goal_file), "--every", "15", "--by", "owner", "--id", QUIET, own=None)
        [text] = self.tick()
        self.assertIn("2. {owner} and {Owner} see {by} Goal set for {owner}: 2 proofs", text)

    def test_the_owners_own_texts_may_hold_the_place(self):
        settings = {"owner": "Ann", "handoff_texts": {"plan": "{size}, says {owner}. {by} {Owner}"}}
        text = cachewarmer.handoff_words(settings, "plan", 390_000, cachewarmer.local_now())
        self.assertEqual(text, "CacheWarmer: 390k, says Ann. {by} {Owner}")
        self.assertTrue(cachewarmer.classify(text, *cachewarmer.patterns_of({**scratch.SHIPPED()["settings"], **settings, "owner": "Bo"})))

    def test_one_that_is_off_or_on_the_5_minute_cache_is_not_told_that_it_is_kept_warm(self):
        for price, off, line in ((test_short.LONG, [QUIET], "This session is switched off"),
                                 (test_short.SHORT, [], "This session is on the 5-minute cache and never pinged.")):
            self.owned("Ann", off=off, goals={QUIET: {"file": str(self.goal_file), "every": 15, "since": ago(90), "proofs": {}}})
            self.at(50_000, price=price)
            for args in (("goal", "pause", "A or B?"), (), ("park", QUIET)):
                text = self.run_main(*args)[1]
                self.assertIn(line, text, args)
                self.assertNotIn("kept warm while", text, args)


class Sent(Named, test_measure.Case):
    """What was sent under one name is known as ours after the setting changed."""
    def texts_of(self, *names):
        old = {**scratch.SHIPPED()["settings"], "owner": "Eve"}
        for name in names:
            yield name, cachewarmer.handoff_words(old, name, 390_000, cachewarmer.local_now())

    NOW = ({}, {"owner": "Ann"})

    def test_the_words_of_a_cold_and_of_stuck_are_ours_and_give_no_turn(self):
        for now in self.NOW:
            settings = {**scratch.SHIPPED()["settings"], **now}
            for name, text in self.texts_of("reborn", "wait", "last_wait", "stuck"):
                self.assertEqual(cachewarmer.classify(text, *cachewarmer.patterns_of(settings)), "goal", (name, now))
                path = self.log_of("quiet", self.typed("go"), self.step("done"), self.agent(text), self.step("ok"))
                since = self.stamp - timedelta(seconds=2)
                self.assertFalse(cachewarmer.given_turn(path, since, settings), (name, now))
                self.add("quiet", self.agent("a worker's report"))
                self.assertTrue(cachewarmer.given_turn(path, since, settings), (name, now))

    def test_a_size_signal_is_found_by_its_own_pattern(self):
        fields = {name: field for name, _, field in cachewarmer.HANDOFF_LEVELS}
        for now in self.NOW:
            settings = {**scratch.SHIPPED()["settings"], **now}
            for name, text in self.texts_of(*fields):
                self.assertTrue(any(p.search(text) for p in cachewarmer.word_patterns(settings, fields[name])), (name, now))

    def test_the_step_that_asks_the_owner_is_a_wait(self):
        goal = test_measure.GOAL
        self.log_of("quiet", self.agent(goal), self.step("needs Eve: a"), self.agent(goal), self.step("needs the user: a"))
        self.check()
        self.assertEqual([step["kind"] for step in self.steps()], ["work", "wait"])


class Asks(Named, test_row.Case):
    def test_a_reply_that_asks_the_owner_is_a_question(self):
        self.goal()
        for text in ("needs the user: A or B?", "**Needs  The User:** A or B?", "3:25pm needs the user: A or B?"):
            self.edit(lambda state: state["goals"][QUIET].update(count=0))
            self.answers(self.said(text))
            self.assertEqual((self.reply()["kind"], self.reply()["text"]), ("needs_owner", "A or B?"), text)
            self.assertEqual(self.row()["state"], "needs_owner", text)

    def test_another_name_is_a_reply_with_no_known_word_and_counts(self):
        self.goal()
        for count in (1, 2):
            self.answers(self.said("needs Eve: a"))
            self.assertEqual((self.reply()["kind"], self.reply()["text"], self.kept()["count"]), ("waiting", "needs Eve: a", count))

    def test_a_time_stamp_in_any_zone_is_passed_over(self):
        for stamp in ("3:25pm SGT · 300k", "3:25pm UTC · 300k", "3:25pm CEST", "26 Dec 3:25pm · 300k", "26 Dec 15:25 EST."):
            self.assertEqual(cachewarmer.asked(f"{stamp}\nneeds Ann: a", "Ann"), ("needs_owner", "a"), stamp)
            self.assertEqual(cachewarmer.asked(f"**{stamp}** waiting: a", "Ann"), ("waiting", "a"), stamp)
        for text, kind in (("needs Ann: a", "needs_owner"), ("NEEDS ANN: a", "needs_owner"), ("WAITING: a", "waiting")):
            self.assertEqual(cachewarmer.asked(f"3:25pm {text}", "Ann"), (kind, "a"), text)
        self.assertIsNone(cachewarmer.asked("3:25pm the tests: a", "Ann"))

    def test_the_name_is_taken_literally(self):
        for name, text, found in (("A.B (x)", "needs A.B (x): a", ("needs_owner", "a")), ("A.B (x)", "needs AxB (x): a", None),
                                  ("the user", "needs Eve: a", None), ("Eve", "Needs eve: a", ("needs_owner", "a")),
                                  ("Eve", "needs Evelyn: a", None), ("Ann Lee", "needs ann \t lee : a", ("needs_owner", "a")),
                                  ("Ann", "waiting: a", ("waiting", "a")), ("waiting", "needs waiting: a", ("needs_owner", "a"))):
            self.assertEqual(cachewarmer.asked(text, name), found, (name, text))


class Refusals(Named, test_end.Case):
    """A refused change, on stderr and in the log, names the owner."""
    NEXT = test_end.NEXT

    def setUp(self):
        super().setUp()
        self.goal_file.write_text(scratch.GOAL_FILE.replace("Eve", "Someone"), encoding="utf-8")

    def refused(self, why, *args, own=None, code=1):
        given, text = self.run_main(*args, own=own)
        self.assertEqual(given, code, (args, text))
        self.assertRegex(text, rf"^change refused: .* \({why}\)\n", args)
        self.assertIn(text.splitlines()[0] + "\n", self.log())

    def test_with_the_tools_off_and_no_owner_set(self):
        self.owned(settings={"lead_tools": False})
        self.at(50_000)
        self.refused("only the user pauses and resumes", "resume", "--by", "x")
        self.refused("only the user pauses and resumes", "pause", "--until", "23:59")
        self.refused("only the session itself or the user may", "set", QUIET, "off", "--by", "x")
        for first, then in (("off", "on"), ("on", "off")):
            self.ran("set", QUIET, first, "--by", "owner", own=None)
            self.refused(r"the user set it \d+ \w{3} \d\d:\d\d", "set", QUIET, then, "--by", "x")

    def test_for_a_session_that_is_another_ones(self):
        self.owned("Ann")
        self.sessions(self.session(50_000), self.session(40_000, name="next"), self.session(40_000, name="third"))
        self.refused("only Ann sets a goal's pace", "goal", "pace", "off", "--id", QUIET)
        for args in (("goal", str(self.goal_file), "--every", "15", "--id", QUIET), ("goal", "done", "--id", QUIET),
                     ("wait", "--until", "23:59", "--for", "x", "--id", QUIET), ("wait", "clear", "--id", QUIET),
                     ("handoff", "begin", "--id", QUIET), ("compact", "begin", "--id", QUIET), ("park", QUIET)):
            self.refused("only the session itself or Ann may", *args, own=self.NEXT)
        self.refused("only the old session or Ann may", "handover", QUIET, self.NEXT, own="durable-third")

    def test_of_a_cache_that_the_session_did_not_declare(self):
        self.owned("Ann")
        self.at(50_000, price=test_short.SHORT)
        self.refused("only the session itself or Ann may", "register", "--purpose", "lead of proj", "--cache", "1h", "--id", QUIET,
                     own=self.NEXT, code=0)

    def test_of_a_park_lifted_by_another(self):
        self.owned("Ann")
        self.at(50_000)
        self.ran("park", QUIET, "--by", "Ann", own=None)
        self.refused(r"Ann parked it \d+ \w{3} \d\d:\d\d", "set", QUIET, "on", "--by", "x")
        self.edit(lambda state: state.update(owner_park={}))                 # its own park, or a handover's
        self.refused("only the session itself or Ann may lift its park", "set", QUIET, "on", "--by", "x")

    def test_one_that_the_owner_switched_off_is_told_who_switches_it_on(self):
        for owner, name in (((), "the user"), (("Ann",), "Ann"), (("A{own} \\1",), "A{own} \\1")):
            self.owned(*owner)
            self.at(50_000)
            self.ran("set", QUIET, "off", "--by", "owner", own=None)
            for args in (("register", "--purpose", "lead of proj"), ("goal", str(self.goal_file), "--every", "15"),
                         ("wait", "--until", "23:59", "--for", "x"), ("goal", "pause", "A or B?"), ("park", QUIET), (),
                         ("goal", "done", "--by", "x")):
                if args[:2] == ("goal", "done"):
                    self.edit(lambda state: state.update(goals={}))
                self.assertIn(f"Only {name} switches it on.", self.run_main(*args)[1], args)

    def test_the_log_of_a_handoff_without_the_word_and_of_an_old_session_that_was_typed_into(self):
        self.owned("Ann", settings={"context_reborn": 40_000})
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"))
        self.ran("register", "--purpose", "lead of proj")
        self.run_main("handoff", "begin")
        self.assertIn(f"handoff begin quiet not begun by session {QUIET}: not on Ann's word\n", self.log())
        self.run_main("handover", QUIET, self.NEXT)
        self.assertIn(f"handover quiet -> next not begun by session {QUIET}: not on Ann's word\n", self.log())
        self.ran("handover", QUIET, self.NEXT, "--by", "Ann", own=None)
        self.written("user", "wait, one more thing", -0.01)
        self.tick()
        self.assertIn("handover: quiet not ended: Ann wrote to it since the handover\n", self.log())

    def test_the_log_of_an_off_after_which_the_owner_wrote(self):
        self.owned("Ann")
        self.at(150_000, minutes=30)
        self.ran("set", QUIET, "off", "--by", "Ann", own=None)
        self.edit(lambda state: state["handoff"][QUIET].update(off_due=ago(40)))
        self.written("user", "one more thing", 20)
        self.tick()
        self.assertIn("quiet not told to compact: Ann wrote to it, or it was woken, since his off\n", self.log())


class NoName(Named, test_lead_tools.Case):
    """With only `lead_tools` set, whatever is asked by whoever: no answer, log line, row or help text has the name of a person."""
    def setUp(self):
        super().setUp()
        self.owned()
        self.goal_file.write_text(scratch.GOAL_FILE.replace("Eve", "Someone"), encoding="utf-8")

    def holds_none(self, text, what):
        self.assertNotRegex(text, NAMED, what)

    def test_every_command_with_and_without_a_right_to_it(self):
        self.sessions(*(self.session(50_000, name=name) for name in ("quiet", "next", "lead")))
        real = (("goal", str(self.goal_file), "--every", "15"), ("goal", "proof", "1", "x"), ("set", QUIET, "on"))
        codes = set()
        for args in (*real, *test_lead_tools.COMMANDS, *test_who.ASKS.values()):
            args = args[:args.index("--by")] if "--by" in args else args
            for own in (None, QUIET, "durable-next"):
                for by in ((), ("--by", "Bob"), ("--by", "owner")):
                    with mock.patch.dict(os.environ, {"RLM_SESSION_ID": own} if own else {}):
                        done = self.run_cli(*args, *by)
                    codes.add(done.returncode)
                    self.holds_none(done.stdout + done.stderr, (args, own, by))
                    self.holds_none(json.dumps(cachewarmer.listing(), ensure_ascii=False), (args, own, by))
        self.assertEqual(codes, {0, 1, 2, 3})
        self.tick()
        for part in ("the user set it", "only the user pauses", "only the session itself or the user may", "by the user\n"):
            self.assertIn(part, self.log())
        self.holds_none(self.log(), "the log")

    def test_every_help_text(self):
        for command in ((), *((name,) for name in (*cachewarmer.EXITS, *cachewarmer.CHANGES, "list"))):
            done = self.run_cli(*command, "--help")
            self.assertIn("usage: ", done.stdout)
            self.holds_none(done.stdout, command)


def strings_that_name(source):
    """[(line, string)] of a program's strings, but for its docstrings, that hold the name of a person."""
    tree = ast.parse(source)
    docs = {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body
            and isinstance(node.body[0], ast.Expr)}
    return [(node.lineno, node.value) for node in ast.walk(tree) if isinstance(node, ast.Constant)
            and isinstance(node.value, str) and id(node) not in docs and NAMED in node.value]


class Strings(unittest.TestCase):
    def test_no_string_of_the_program_names_a_person(self):
        for name in ("cachewarmer.py", "tray.pyw", "start.py", "compact_check.py", "install.py"):
            source = (scratch.ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(strings_that_name(source), [], name)
            for more in (f'x = "only {NAMED} may"', f'x = f"{{1}}: {NAMED} set it {{2}}"', 'def f():\n    """Doc."""\n    return "Ma" "x"'):
                self.assertEqual(len(strings_that_name(f"{source}\n{more}\n")), 1, (name, more))
        self.assertEqual(strings_that_name(f'"""{NAMED}"""\ndef f():\n    """{NAMED}"""\n    return "needs_max"  # {NAMED}\n'), [])

    def test_no_line_of_the_program_names_a_person_or_a_number_of_a_list_nobody_else_has(self):
        """The whole text of every file, comments and docstrings too; the lower case `needs_max` and `max_set`, old words that
        are still read, are not meant."""
        read, passed = self.holds_no_name(scratch.ROOT)
        self.assertLessEqual({".gitignore", "README.md", "install.ps1", "uninstall.ps1", "requirements.txt",
                              "assets/coffee-fill.svg", "cachewarmer.py", "tests/golden/daily_and_list.json"}, read)
        self.assertNotIn("line.json", read | passed)
        self.assertEqual({name.rpartition(".")[2] for name in passed}, {"png", "ico"})

    def test_a_name_in_any_file_is_found_and_said_with_its_line(self):
        (scratch.ROOT / "tmp").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch.ROOT / "tmp") as folder:
            root, text = Path(folder), (scratch.ROOT / ".gitignore").read_text(encoding="utf-8")
            (root / "line.json").write_text(NAMED, encoding="utf-8")
            (root / "tmp").mkdir()
            (root / "tmp/left.txt").write_text(NAMED, encoding="utf-8")
            home = "ho" "me"
            for line in ("", "C:/Users/me/x", "$HOME/.cachewarmer", f'"{home}/state.json"', f"/{home}/<your name>/x",
                         "T3 threads, T10:15:00 and #5C6270", "def test_a_t3_worker_at_10_pm(self):"):
                (root / ".gitignore").write_text(f"{text}{line}\n", encoding="utf-8")
                self.assertEqual(self.holds_no_name(root), ({".gitignore"}, set()), line)
            at = len(text.splitlines()) + 1
            for line in (f"# {NAMED} asked for it", "Ch" "ief", "# see T" "-12", "D" "-34", "def test_t" "48_a_day(self):", "T" "219",
                         "def test_l" "5_a_start(self):", "tests/test_round" "2.py", "until #" "12.", "(card" " 64)", "C:/Users" "/bob/x", "c:\\users" "\\bob",
                         '"C:\\\\Users' '\\\\Bob"', f"/{home}" "/bob/x", "/c/Users" "/me.too/x"):
                (root / ".gitignore").write_text(f"{text}{line}\n", encoding="utf-8")
                with self.assertRaises(AssertionError) as failed:
                    self.holds_no_name(root)
                self.assertIn(f".gitignore:{at}: {line}", str(failed.exception))

    def holds_no_name(self, root):
        """Fails with each line of the files in `root` that names one; returns the files it read and those that are no text."""
        named = re.compile(
            NAMED + r"|Ch" r"ief|\b_?[TD]-[0-9]+"
            r"|(?<![A-Za-z0-9])[Tt][0-9]{2,}(?![0-9:])|(?<![\w&])#[0-9]{1,4}\b|\b[Cc]ard #?[0-9]"      # `_t` and two digits; no time, no colour
            r"|\btest_(?![Tt]3)[A-Za-z]+[0-9]")             # a test called by its number in a list of faults; T3 is a product
        person = re.compile(r"(?:\bUsers|[\\/](?:users|home))[\\/]+([\w.~-]+)")          # whose folder it is
        found, read, passed = [], set(), set()
        for name in files_of(root):
            data = (root / name).read_bytes()
            if b"\0" in data:
                passed.add(name)
                continue
            read.add(name)
            lines = [name, *data.decode("utf-8").splitlines()]
            found += [f"{name}:{at}: {line}" for at, line in enumerate(lines)
                      if named.search(line) or set(person.findall(line)) - {"me", "O"}]      # the made ones of the tests
        if found:
            self.fail("\n".join(found))
        return read, passed


def files_of(root):
    """Every file of the repo but `line.json`, which is not part of the program: those git tracks, or where it gives no list
    (a copy without git), those that are there."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}     # a hook's name another repo
    try:
        listed = subprocess.run(["git", "ls-files", "-z"], cwd=root, env=env, capture_output=True).stdout.decode("utf-8")
    except OSError:
        listed = ""
    names = [name for name in listed.split("\0") if name and (root / name).is_file()] or [
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
        and not {".git", "tmp", "__pycache__"} & set(path.relative_to(root).parts)]
    return [name for name in names if name != "line.json"]


if __name__ == "__main__":
    unittest.main()
