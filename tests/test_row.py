"""What the tray's row needs: the reply to a goal ping, stuck, the row's state."""
import json
import re
import unittest.mock
import sys
import time
import unittest
from unittest import mock
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_cli  # noqa: E402
import test_goal  # noqa: E402
import tray  # noqa: E402

ME, THREAD, ago = test_goal.ME, test_goal.THREAD, test_goal.ago


def soon():
    """A time a few hours from now: a near wait at any hour of the day (23:59 is a far one before about 04:00)."""
    return (cachewarmer.local_now() + timedelta(hours=3)).isoformat()


class Case(test_goal.Case):
    stamp = None

    def tick(self):
        """Each log entry a second after the one before it, and well after now: a line is often made before the check
        that pings runs, and is its reply only if it is stamped after that ping."""
        now = cachewarmer.local_now()
        self.stamp = max(now + timedelta(seconds=10), (self.stamp or now) + timedelta(seconds=1))
        return self.stamp

    def entry(self, role, *blocks, at=None):
        at = at or self.tick()
        message = {"role": role, "content": list(blocks), "timestamp": int(at.timestamp() * 1000)}
        return json.dumps({"type": "message", "timestamp": at.isoformat(), "message": message})

    def quiet(self, minutes, **more):
        """A session's log only grows: what came after its first line stays."""
        path = self.folder / "quiet.jsonl"
        after = path.read_text(encoding="utf-8").splitlines()[1:] if path.exists() else []
        super().quiet(minutes, **more)
        self.append(*after)

    def said(self, text, **more):
        return self.entry("assistant", {"type": "text", "text": text}, **more)

    def tool(self):
        return self.entry("assistant", {"type": "toolCall", "name": "bash"})

    def typed(self, text, **more):
        return self.entry("user", {"type": "text", "text": text}, **more)

    def agent(self, text, kind="agent_message"):
        return json.dumps({"type": "custom_message", "customType": kind, "timestamp": self.tick().isoformat(),
                           "content": f"[from another] {text}", "details": {"from": "x", "message": text}})

    def append(self, *lines):
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write("".join(line + "\n" for line in lines))

    def pinged_goal(self):
        """Quiet for 20 minutes, and sent its goal ping."""
        self.forget()
        self.quiet(20)
        cachewarmer.check(short=True)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("goal ping", self.texts()[0])

    def answers(self, *lines):
        """These lines are logged after a goal ping, and the next check reads them."""
        self.pinged_goal()
        self.append(*lines)
        cachewarmer.check(short=True)

    def forget(self):
        """Before the next ping: Windows' clock moves in ~15 ms steps, and two pings in one step look like one."""
        last = self.state()["goals"].get(ME, {}).get("last_ping_at")
        while last and cachewarmer.local_now() <= cachewarmer.moment(last):
            time.sleep(0.001)
        super().forget()

    def kept(self):
        return self.state()["goals"][ME]

    def reply(self):
        return self.kept().get("last_reply")


class Reply(Case):
    def setUp(self):
        super().setUp()
        self.goal()

    def test_each_form_is_read_after_its_ping(self):
        for text, kind, words in (
                ("waiting: the builder's tests", "waiting", "the builder's tests"),
                ("needs Eve: the price", "needs_owner", "the price"),
                ("NEEDS EVE:   the price  ", "needs_owner", "the price"),
                ("'waiting: a build'", "waiting", "a build"),
                ("**Needs Eve:** pick one", "needs_owner", "pick one"),
                ("waiting : pick 'A'", "waiting", "pick 'A'"),
                ("3:25pm\nwaiting: a build", "waiting", "a build"),
                ("20 NOV 3:25pm SGT\n\nwaiting: a build", "waiting", "a build"),
                ("3:25pm · 300k\nneeds Eve: a yes", "needs_owner", "a yes"),
                ("3:25pm. waiting: a build", "waiting", "a build"),
                ("15:25 waiting: a build\nand more\nlines", "waiting", "a build"),
                ("waiting:\nthe next line", "waiting", "the next line"),
                ("waiting: one\ttab\x00 and nul", "waiting", "one tab and nul"),
                ("waiting: " + "x" * 300, "waiting", "x" * 200)):
            self.edit(lambda state: state["goals"][ME].update(count=0))     # not about being stuck
            self.answers(self.said(text))
            self.assertEqual((self.reply() or {}).get("kind"), kind, text)
            self.assertEqual(self.reply()["text"], words, text)

    def test_it_is_kept_with_its_time_and_given_in_the_list(self):
        self.answers(self.said("waiting: a build"))
        goal = self.row()["goal"]
        self.assertEqual(sorted(goal), ["every", "file", "last_ping_at", "last_reply", "proofs", "since"])
        self.assertEqual(sorted(goal["last_reply"]), ["at", "kind", "text"])
        self.assertLess(goal["last_ping_at"], goal["last_reply"]["at"])

    def test_the_first_text_counts_and_work_clears_it(self):
        self.answers(self.said("waiting: a build"), self.said("needs Eve: no"))
        self.assertEqual(self.reply()["kind"], "waiting")
        self.answers(self.said("I will run the tests."), self.said("waiting: a build"))   # prose: the first text, kept
        self.assertEqual((self.reply()["kind"], self.reply()["text"]), ("waiting", "I will run the tests."))
        self.answers(self.tool(), self.said("3:25pm\nDone: it is built."))                 # after work: work
        self.assertIsNone(self.reply())
        self.answers(self.tool(), self.said("We are waiting: for nothing, here is the work."))
        self.assertIsNone(self.reply())

    def test_nothing_is_read_before_the_ping_or_without_one(self):
        self.quiet(1)
        self.append(self.said("waiting: from before"))
        cachewarmer.check(short=True)
        self.assertIsNone(self.reply())
        (self.folder / "quiet.jsonl").unlink()                 # a log whose last line is from before the ping,
        self.edit(lambda state: state["goals"][ME].pop("seen"))             # and has not been read
        self.edit(lambda state: state["goals"][ME].update(since=ago(30)))
        old = self.said("waiting: older than the ping", at=cachewarmer.local_now() - timedelta(minutes=19))
        self.pinged_goal()
        self.append(old)
        cachewarmer.check(short=True)
        self.assertIsNone(self.reply())

    def test_a_reply_not_yet_there_is_read_by_a_later_check(self):
        self.pinged_goal()
        cachewarmer.check(short=True)
        self.append(self.said("waiting: a build"))
        cachewarmer.check(short=True)
        self.assertEqual(self.reply()["text"], "a build")
        self.assertEqual(self.kept()["count"], 1)
        cachewarmer.check(short=True)
        self.assertEqual(self.kept()["count"], 1)                    # read once

    def test_the_first_reply_after_the_goal_is_set_counts_though_it_read_the_goal_first(self):
        """As the proof of stuck showed: the first ping's turn opens the goal's file."""
        self.answers(self.tool(), self.said("needs Eve: the price"))
        self.assertEqual((self.kept().get("count", 0), self.reply()["kind"]), (1, "needs_owner"))
        for count in (2, 3):
            self.answers(self.said("needs Eve: the price"))
            self.assertEqual(self.kept()["count"], count)

    def test_only_one_tool_calling_reply_is_forgiven_on_the_first_ping(self):
        self.answers(self.tool(), self.tool(), self.said("waiting: the suite"))
        self.assertEqual((self.kept().get("count", 0), self.reply()["kind"]), (0, "waiting"))

    def test_the_one_forgiven_is_remembered_from_one_check_to_the_next(self):
        self.pinged_goal()
        self.append(self.tool())
        cachewarmer.check(short=True)
        self.append(self.tool(), self.said("waiting: the suite"))
        cachewarmer.check(short=True)
        self.assertEqual((self.kept().get("count", 0), self.reply()["kind"]), (0, "waiting"))

    def test_a_tool_call_before_the_text_means_work_but_the_text_is_still_shown(self):
        self.answers(self.said("The goal is read."))               # the first reply is behind it
        for _ in range(3):
            self.answers(self.tool(), self.tool(), self.said("waiting: CI on the next commit"))
            self.assertEqual((self.kept().get("count", 0), self.reply()["text"]), (0, "CI on the next commit"))
        self.pinged_goal()
        self.append(self.tool())
        cachewarmer.check(short=True)                       # the call is read at one check, its text at the next
        self.append(self.said("needs Eve: the price"))
        cachewarmer.check(short=True)
        self.assertEqual((self.kept().get("count", 0), self.reply()["kind"]), (0, "needs_owner"))
        self.assertEqual(self.row()["state"], "needs_owner")
        self.pinged_goal()
        self.append(self.tool(), self.said("The tests pass and it is committed."))
        cachewarmer.check(short=True)
        self.assertIsNone(self.reply())

    def test_the_row_does_not_say_waiting_after_later_work(self):
        self.answers(self.said("waiting: the build"))
        self.append(self.agent("exit 0", kind="async_bash_completion"), self.tool(), self.said("Built and committed."))
        cachewarmer.check(short=True)
        self.assertIsNone(self.reply())

    def test_a_reply_to_a_later_message_is_not_the_pings_reply(self):
        for later in (lambda: self.typed("what are you waiting for?"), lambda: self.agent("how is it going?")):
            self.pinged_goal()                                  # its turn ends with no text (error, abort)
            self.append(later(), self.said("waiting: the build"))
            cachewarmer.check(short=True)
            self.assertEqual((self.kept().get("count", 0), self.reply()), (0, None))

    def test_a_bold_stamp_line_and_a_blank_one_before_the_form(self):
        self.answers(self.said("**5:48pm · 318k**\n\nneeds Eve: the price"))
        self.assertEqual(self.reply()["text"], "the price")

    def test_a_reply_cannot_turn_the_rows_text_round(self):
        self.answers(self.said("waiting: a \u202ebuild\u2066 \u200fnow"))
        self.assertEqual(self.reply()["text"], "a build now")

    def test_a_settings_text_that_begins_with_the_time_matches_only_at_the_start(self):
        ours = cachewarmer.our_texts({"ping_text": "{time} keep warm", "goal_text": "{file}: go on"})
        self.assertTrue(any(p.match("3:25pm keep warm You wait for 4pm") for p in ours))
        self.assertFalse(any(p.match("Why did you not keep warm yesterday?") for p in ours))

    def test_replies_are_read_for_every_session_with_a_goal(self):
        theirs = self.folder / "next.jsonl"
        self.sessions({**self.logged("quiet", 20), "sessionName": "quiet"}, self.logged("next", 20))
        self.ran("goal", str(self.goal_file), "--every", "15", "--id", "durable-next", own="durable-next")
        cachewarmer.check(short=True)
        for path, words in ((self.folder / "quiet.jsonl", "one"), (theirs, "two")):
            with path.open("a", encoding="utf-8") as handle:
                handle.write(self.said(f"waiting: {words}") + "\n")
        cachewarmer.check(short=True)
        self.assertEqual([self.state()["goals"][key]["last_reply"]["text"] for key in (ME, "durable-next")],
                         ["one", "two"])

    def test_a_tool_call_before_the_tail_means_it_worked_and_what_it_then_says_is_shown(self):
        for work, count in (([self.tool], 0), ([], 2)):
            self.edit(lambda state: state["goals"][ME].update(count=0))
            self.answers(self.said("waiting: a build"))
            self.pinged_goal()
            self.append(*(call() for call in work), *(self.entry("toolResult", {"type": "text", "text": "x" * 500}) for _ in range(9)),
                        self.said("waiting: late"))
            with mock.patch.object(cachewarmer, "LOG_TAIL", 1000):
                cachewarmer.check(short=True)
            self.assertEqual((self.reply()["text"], self.kept().get("count", 0)), ("late", count))


class Stuck(Case):
    def setUp(self):
        super().setUp()
        self.goal()

    def three(self, last="waiting: a build"):
        for text in ("waiting: a build", "needs Eve: a yes", last):
            self.answers(self.said(text))

    def due(self):
        """Whether a goal ping goes to it after 20 quiet minutes."""
        self.forget()
        self.quiet(20)
        cachewarmer.check(short=True)
        return len(self.sent())

    def test_three_in_a_row_with_no_wait_stop_the_goal_pings_and_the_log_says_so_once(self):
        self.answers(self.said("waiting: a build"))
        self.answers(self.said("needs Eve: a yes"))
        self.assertEqual(self.due(), 1)
        self.append(self.said("waiting: a build"))
        cachewarmer.check(short=True)
        self.assertEqual(self.kept()["count"], 3)
        self.assertEqual(self.log().count("goal: quiet stuck (a build)"), 1)
        for _ in range(2):
            self.assertEqual(self.due(), 0)
        self.assertFalse((self.home / "cachewarmer.log").exists())     # said once, not at each check
        self.forget()
        self.quiet(56)
        cachewarmer.check(short=True)
        self.assertIn("only keeps your prompt cache warm", self.texts()[0])
        self.assertEqual((self.row()["state"], self.row()["stuck"]), ("stuck", True))

    def test_work_starts_the_count_again(self):
        self.answers(self.said("waiting: a build"))
        self.answers(self.said("waiting: a build"))
        self.answers(self.tool(), self.said("Built the next part."))
        self.answers(self.said("waiting: a build"))
        self.assertEqual(self.kept()["count"], 1)

    def test_a_message_typed_or_from_an_agent_ends_it(self):
        for write in (lambda: self.typed("here is the price"), lambda: self.agent("the build is done"),
                      lambda: self.typed("CacheWarmer is not what I meant"),
                      lambda: self.agent("CacheWarmer: tests are green, review PR 12.")):
            self.three()
            self.assertEqual(self.due(), 0)
            wrote = write()
            self.append(wrote)
            self.assertEqual(self.due(), 1, wrote)
            self.assertEqual((self.kept()["count"], self.reply()), (0, None))

    def test_a_programs_message_or_one_of_ours_does_not(self):
        self.edit(lambda state: state["settings"].update(ping_text="Warm at {time}: nothing to do"))
        self.three()
        for wrote in (self.typed("[T3 Code: a worker ended]"), self.agent("CacheWarmer: it is 3pm; continue."),
                      self.agent("CacheWarmer goal ping 3pm: continue the goal in x."),
                      self.agent("Warm at 3:25pm: nothing to do You wait for 4pm; if that"),
                      self.agent("still here", kind="heartbeat_prompt")):
            self.append(wrote)
            self.assertEqual(self.due(), 0, wrote)

    def test_a_finished_background_command_ends_it(self):
        self.three()
        self.assertEqual(self.due(), 0)
        self.append(self.agent("exit 0", kind="async_bash_completion"), self.tool(), self.said("Built and committed."))
        self.assertEqual(self.due(), 1)

    def test_what_the_owner_types_always_counts_even_with_the_products_name(self):
        self.three()
        self.append(self.typed("CacheWarmer: why are you stuck?"))
        self.assertEqual(self.due(), 1)

    def test_the_owner_setting_a_pace_on_a_stuck_lead_starts_it_again(self):
        self.three()
        self.run_main("goal", "pace", "15", "--id", ME, "--by", "Eve", own=None)
        self.assertEqual((self.due(), self.row()["stuck"]), (1, False))

    def test_a_registered_wait_ends_it_and_one_registered_with_the_reply_keeps_it_from_counting(self):
        self.three()
        self.ran("wait", "--until", "23:59", "--for", "the job")
        self.assertEqual(self.kept()["count"], 0)
        self.ran("wait", "clear")
        self.assertEqual(self.due(), 1)
        self.ran("wait", "--until", "23:59", "--for", "the job")             # registered after the ping, in the turn that answers it
        self.ran("wait", "clear")
        self.append(self.said("waiting: till midnight"))
        cachewarmer.check(short=True)
        self.assertEqual((self.kept()["count"], self.reply()["text"]), (0, "till midnight"))

    def test_setting_the_same_goal_again_does_not_end_it_a_new_goal_starts_at_nothing(self):
        self.three()
        self.goal()
        self.assertEqual(self.due(), 0)
        other = self.folder / "next-goal.md"
        other.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.ran("goal", str(other), "--every", "15")
        self.assertEqual(self.due(), 1)

    def test_needs_owner_wins_over_stuck_and_says_both(self):
        self.three(last="needs Eve: the price")
        row = self.row()
        self.assertEqual((row["state"], row["stuck"]), ("needs_owner", True))

    def test_a_wake_leaves_what_it_asks_the_owner(self):
        self.answers(self.said("needs Eve: the price"))
        self.ran("wait", "--file", str(self.goal_file))
        cachewarmer.check(short=True)
        self.assertEqual(self.reply()["kind"], "needs_owner")

    def test_a_wake_ends_the_waiting_words(self):
        self.answers(self.said("waiting: the file"))
        self.ran("wait", "--file", str(self.goal_file))
        cachewarmer.check(short=True)
        self.assertIsNone(self.reply())


class State(Case):
    def state_of(self):
        row = self.row()
        return row["state"], row["stuck"]

    def test_each_of_the_seven(self):
        self.any_size()
        self.assertEqual(self.state_of(), ("idle", False))
        self.quiet(5, activity="working")
        self.assertEqual(self.state_of(), ("working", False))
        self.quiet(5)
        self.ran("wait", "--until", soon(), "--for", "the job")
        self.assertEqual(self.state_of(), ("waiting", False))
        self.ran("wait", "clear")
        self.goal()
        self.answers(self.said("waiting: a build"))
        self.assertEqual(self.state_of(), ("waiting", False))
        self.answers(self.said("needs Eve: a yes"))
        self.assertEqual(self.state_of(), ("needs_owner", False))
        self.edit(lambda state: state["goals"][ME].update(count=3, last_reply={
            "kind": "waiting", "text": "x", "at": ago(1)}))
        self.assertEqual(self.state_of(), ("stuck", True))
        self.ran("park", ME, "--by", "Eve", own=None)
        self.assertEqual(self.state_of()[0], "parked")
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        self.assertEqual(self.state_of()[0], "off")

    def test_a_lead_at_work_is_working_whatever_it_last_asked(self):
        self.goal()
        self.answers(self.said("needs Eve: a yes"))
        self.quiet(5, activity="working")
        self.assertEqual(self.state_of()[0], "working")

    def test_a_t3_worker_that_is_not_switched_on_is_off(self):
        self.quiet(5, firstMessage="<t3_code_instructions>\nrules")
        self.assertEqual(self.state_of()[0], "off")

    def test_entries_that_make_no_sense_do_not_end_the_check(self):
        self.goal()
        self.edit(lambda state: state["goals"][ME].update(count="many", last_reply="x", seen="soon"))
        self.quiet(20)
        self.assertEqual(cachewarmer.check(short=True), 0)
        self.assertEqual(self.row()["state"], "idle")


class Pace(Case):
    def setUp(self):
        super().setUp()
        self.goal()

    def pace(self, value, own=None, by=("--by", "Eve")):
        return self.run_main("goal", "pace", value, "--id", ME, *by, own=own)

    def goal_pinged(self, minutes):
        self.forget()
        self.quiet(minutes)
        cachewarmer.check(short=True)
        return sum("goal ping" in text for text in self.texts())

    def test_off_keeps_the_goal_and_sends_no_goal_ping_the_keep_warm_one_goes_on(self):
        self.assertEqual(self.pace("off")[0], 0)
        self.assertIn("change: goal pace off quiet by Eve", self.log())
        self.assertEqual(self.goal_pinged(20), 0)
        goal = self.row()["goal"]
        self.assertEqual((goal["file"], goal["every"]), (str(self.goal_file.resolve()), None))
        self.assertEqual(self.goal_pinged(56), 0)
        self.assertIn("only keeps your prompt cache warm", self.texts()[0])

    def test_30_and_15(self):
        self.assertEqual(self.pace("30")[0], 0)
        self.assertEqual((self.goal_pinged(20), self.goal_pinged(31)), (0, 1))
        self.assertEqual(self.pace("off")[0], 0)
        self.assertEqual(self.pace("15")[0], 0)
        self.assertEqual((self.row()["goal"]["every"], self.goal_pinged(20)), (15, 1))

    def test_only_the_owner_sets_it(self):
        for own in (ME, "durable-other", None):
            code, said = self.pace("off", own=own, by=())
            self.assertEqual(code, 1, own)
            self.assertIn("only Eve sets a goal's pace", said)
        self.assertEqual(self.kept()["every"], 15)
        self.assertEqual(self.pace("off", own=ME)[0], 1)               # a session may not say it is Eve

    def test_setting_the_goal_again_does_not_undo_it(self):
        self.pace("off")
        said = self.ran("goal", str(self.goal_file), "--every", "15")
        self.assertIn("Eve's pace stays: off", said)
        self.assertIsNone(self.kept()["every"])
        self.pace("30")
        self.ran("goal", str(self.goal_file), "--every", "15")
        self.assertEqual(self.kept()["every"], 30)

    def test_goal_done_and_a_new_goal_do_not_lift_it(self):
        self.pace("off")
        self.ran("goal", "done")
        said = self.ran("goal", str(self.goal_file), "--every", "15")
        self.assertIn("Eve's pace stays: off", said)
        self.assertIsNone(self.kept()["every"])
        self.assertEqual(self.goal_pinged(20), 0)

    def test_a_goal_the_owner_sets_himself_replaces_his_pace(self):
        self.pace("off")
        self.ran("goal", str(self.goal_file), "--every", "30", "--id", ME, "--by", "Eve", own=None)
        self.assertEqual(self.kept()["every"], 30)
        self.ran("goal", "done")
        self.ran("goal", str(self.goal_file), "--every", "15")
        self.assertEqual(self.kept()["every"], 30)

    def test_it_takes_a_goal_and_a_value(self):
        self.assertNotEqual(self.run_main("goal", "pace", "off", "--id", "durable-next", "--by", "Eve", own=None)[0], 0)
        self.assertEqual(self.run_main("goal", "pace", "--id", ME, "--by", "Eve", own=None)[0], 1)
        self.assertEqual(self.run_main("goal", str(self.goal_file), "15", own=ME)[0], 1)
        self.assertEqual(self.kept()["every"], 15)


class Fields(Case):
    def test_clients_is_what_the_list_says_or_null(self):
        self.assertIsNone(self.row()["clients"])
        self.quiet(5, attachedClients=2)
        self.assertEqual(self.row()["clients"], 2)
        self.quiet(5, attachedClients=0)
        self.assertEqual(self.row()["clients"], 0)

    def used(self, **usage):
        line = json.loads(self.said("x"))
        line["message"]["usage"] = usage
        return json.dumps(line)

    def test_context_is_the_tokens_of_the_last_request(self):
        self.assertEqual(self.row()["context"], 301002)
        self.append(self.used(input=0, cacheRead=0, cacheWrite=0), self.typed("hello"))     # a request that failed
        self.assertEqual(self.row()["context"], 301002)
        self.append(self.used(input=5, cacheRead=10, cacheWrite=0))
        self.assertEqual(self.row()["context"], 15)

    def test_context_is_null_when_the_log_does_not_say(self):
        (self.folder / "quiet.jsonl").write_text(self.used(input="1", cacheRead="2", cacheWrite="3") + "\n",
                                                 encoding="utf-8")
        self.assertIsNone(self.row()["context"])


NEXT = "durable-next"


class Handover(Case):
    def setUp(self):
        super().setUp()
        self.both()

    def both(self):
        self.old = {**self.logged("quiet", 20), "sessionName": "quiet"}
        self.new = self.logged("next", 1)
        self.sessions(self.old, self.new)

    def lead(self):
        """The old one with a registration, a goal at Eve's pace of 30 and a wait."""
        self.ran("register", "--id", ME, "--purpose", "lead of proj", "--when-idle", "warm", "--cache", "1h")
        self.goal()
        self.run_main("goal", "pace", "30", "--id", ME, "--by", "Eve", own=None)
        self.ran("wait", "--until", soon(), "--for", "the job")
        self.word()

    def hand(self, own=ME, *more, old=ME, new=NEXT):
        return self.run_main("handover", old, new, *more, own=own)

    def kinds(self, key):
        state = self.state()
        return [key in state[kind] for kind in ("registered", "goals", "waits")]

    def test_what_moves(self):
        self.lead()
        before = self.state()
        self.edit(lambda state: state["goals"][ME].update(count=2, last_reply={
            "kind": "waiting", "text": "x", "at": ago(1)}, last_ping_at=ago(2)))
        code, said = self.hand()
        self.assertEqual(code, 0, said)
        state = self.state()
        self.assertEqual((self.kinds(ME), self.kinds(NEXT)), ([False] * 3, [True] * 3))
        entry = state["registered"][NEXT]
        self.assertEqual((entry["purpose"], entry["when_idle"], entry["cache"]), ("lead of proj", "warm", "1h"))
        self.assertEqual(sorted(entry["handed_from"]), ["at", "began_at", "context", "id"])
        self.assertEqual((entry["handed_from"]["id"], entry["handed_from"]["context"]), (ME, 301002))
        goal = state["goals"][NEXT]
        self.assertEqual(sorted(goal), ["contract_due", "every", "file", "proofs", "since"])
        self.assertEqual(state["owner_pace"], {ME: 30, NEXT: 30})
        self.assertEqual((goal["every"], goal["since"]), (30, before["goals"][ME]["since"]))
        self.assertEqual(state["waits"][NEXT], before["waits"][ME])
        self.assertIn("change: handover quiet -> next by", self.log())

    def test_when_the_old_one_was_told_to_hand_off_goes_along(self):
        self.lead()
        times = {field: ago(10 + index) for index, field in
                 enumerate(("told_at", "reminded_at", "top_at", "began_at"))}
        self.edit(lambda state: state.update(handoff={ME: dict(times)}))
        self.assertEqual(self.hand()[0], 0)
        handed = self.state()["registered"][NEXT]["handed_from"]
        self.assertEqual({field: handed[field] for field in times}, times)
        self.assertEqual(self.state()["handoff"][ME], times)       # the old one, still running, is not told again

    def test_by_the_old_one_and_by_owner(self):
        for own, more in ((ME, ()), (None, ("--by", "Eve"))):
            (self.home / "state.json").unlink(missing_ok=True)
            self.goal()
            if own:
                self.word()
            code, said = self.hand(own, *more)
            self.assertEqual(code, 0, said)
            self.assertEqual((self.kinds(ME)[1], self.kinds(NEXT)[1]), (False, True))

    def refused(self, why, own=ME, *more, **ids):
        before = self.state()
        code, said = self.hand(own, *more, **ids)
        self.assertEqual(code, 1, said)
        self.assertIn(why, said)
        self.assertEqual(self.state(), before)

    def test_refused_for_anyone_else_the_new_one_too(self):
        self.lead()
        for own in (NEXT, "durable-other", None):
            self.refused("only the old session or Eve may", own)
        self.assertIn("change refused: handover quiet -> next", self.log())

    def test_refused_when_the_new_one_has_a_goal_or_a_wait_of_its_own(self):
        other = self.folder / "theirs.md"
        other.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.lead()
        for set_up, undo in ((("goal", str(other), "--every", "30"), ("goal", "done")),
                             (("wait", "--until", "23:59", "--for", "the job"), ("wait", "clear"))):
            self.ran(*set_up, own=NEXT)
            self.refused("already holds", ME)
            self.refused("already holds", None, "--by", "Eve")
            self.ran(*undo, own=NEXT)

    def test_refused_when_the_new_one_works_in_another_folder(self):
        self.lead()
        self.sessions(self.old, {**self.new, "cwd": "C:\\work\\other"})
        self.refused("folder")
        self.sessions(self.new)                                  # stopped, and its saved row names no folder
        saved = {field: value for field, value in self.old.items() if field != "cwd"}
        (self.folder / "saved.json").write_text(json.dumps({"sessions": [saved]}), encoding="utf-8")
        self.refused("folder", None, "--by", "Eve")

    def test_refused_when_there_is_nothing_to_move_so_not_twice(self):
        self.ran("goal", str(self.goal_file), "--every", "15", "--id", NEXT, own=NEXT)
        self.ran("goal", "done", own=NEXT)
        self.refused_nothing()
        self.lead()
        self.assertEqual(self.hand()[0], 0)
        self.ran("wait", "clear", own=NEXT)
        self.ran("goal", "done", own=NEXT)
        self.refused_nothing()

    def refused_nothing(self):
        before = self.state() if (self.home / "state.json").exists() else None
        code, said = self.hand(None, "--by", "Eve")
        self.assertEqual(code, 1, said)
        self.assertIn("nothing to hand over", said)
        self.assertEqual(self.state() if (self.home / "state.json").exists() else None, before)

    def test_the_owners_off_goes_to_the_new_one_too(self):
        self.goal()
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        self.word()
        self.assertEqual(self.hand()[0], 0)
        self.assertIn(NEXT, self.state()["off"])
        self.assertEqual((self.row("next")["state"], self.row("next")["changed"]["by"]), ("off", "Eve"))
        self.assertEqual(self.run_main("set", NEXT, "on", own=NEXT)[0], 1)         # as his own switch is

    def test_a_park_of_the_owners_goes_to_the_new_one_too_and_the_sessions_own_off_does_not(self):
        self.goal()
        self.ran("park", ME, "--by", "Eve", own=None)
        self.word()
        self.assertEqual(self.hand()[0], 0)
        self.assertEqual(self.row("next")["state"], "parked")
        self.assertEqual(self.run_main("set", NEXT, "on", own=NEXT)[0], 1)
        (self.home / "state.json").unlink()
        self.goal()
        self.ran("set", ME, "off")
        self.word()
        self.assertEqual(self.hand()[0], 0)
        self.assertNotIn(NEXT, self.state()["off"])

    def test_a_new_one_the_owner_switched_on_stays_on(self):
        self.goal()
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        self.ran("set", NEXT, "on", "--by", "Eve", own=None)
        self.word()
        self.assertEqual(self.hand()[0], 0)
        self.assertNotIn(NEXT, self.state()["off"])

    def test_a_5m_declaration_does_not_move_onto_a_1h_session(self):
        self.ran("register", "--id", ME, "--purpose", "lead of proj", "--when-idle", "warm")
        self.edit(lambda state: state["registered"][ME].update(cache="5m"))        # by an older version
        self.edit(lambda state: state["goals"].update({ME: {
            "file": str(self.goal_file), "every": 15, "since": ago(30)}}))
        self.sessions(self.old, self.logged("next", 20))                 # a 1-hour log
        was = self.row("next")["cache"]
        self.assertEqual(self.hand(None, "--by", "Eve")[0], 0)
        self.assertEqual((was, self.row("next")["cache"]), ("1h", "1h"))
        self.forget()
        cachewarmer.check(short=True)
        self.assertEqual(sum("goal ping" in text for text in self.texts()), 1, self.sent())

    def test_the_new_one_must_run_and_be_another(self):
        self.lead()
        before = self.state()
        self.sessions(self.old)
        self.assertNotEqual(self.hand()[0], 0)
        self.assertNotEqual(self.hand(new=ME)[0], 0)
        self.assertEqual(self.state(), before)

    def test_the_old_one_may_have_stopped(self):
        self.lead()
        self.sessions(self.new)
        (self.folder / "saved.json").write_text(json.dumps({"sessions": [self.old]}), encoding="utf-8")
        code, said = self.hand(None, "--by", "Eve")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.state()["registered"][NEXT]["handed_from"]["context"], 301002)
        self.assertEqual(self.kinds(NEXT), [True] * 3)
        self.assertIn("change: handover quiet -> next by", self.log())

    def test_a_stopped_one_that_is_nowhere_and_holds_nothing_is_a_mistake(self):
        self.sessions(self.new)
        self.assertNotEqual(self.hand(None, "--by", "Eve", old="12345678-1234-1234-1234-123456789012")[0], 0)
        self.assertFalse((self.home / "state.json").exists() and self.state()["registered"])

    def test_the_new_one_keeps_what_the_old_one_has_not(self):
        self.ran("register", "--id", NEXT, "--purpose", "the new lead", "--when-idle", "warm", own=NEXT)
        mine = self.state()["registered"][NEXT]
        self.goal()
        self.word()
        self.assertEqual(self.hand()[0], 0)
        entry = self.state()["registered"][NEXT]
        self.assertEqual((entry["purpose"], entry["at"]), ("the new lead", mine["at"]))
        self.assertEqual(entry["handed_from"]["id"], ME)
        self.ran("register", "--id", NEXT, "--purpose", "again", "--when-idle", "warm", own=NEXT)
        self.assertEqual(self.state()["registered"][NEXT]["handed_from"], entry["handed_from"])

    def test_the_old_one_is_not_freed_from_the_owners_pace(self):
        self.lead()
        self.assertEqual(self.hand()[0], 0)
        self.ran("goal", str(self.goal_file), "--every", "15")
        self.assertEqual(self.state()["goals"][ME]["every"], 30)

    def test_a_handover_made_is_not_made_again_when_the_owner_had_stopped_the_old_one(self):
        for stop in (("set", ME, "off"), ("park", ME)):
            (self.home / "state.json").unlink(missing_ok=True)
            self.ran(*stop, "--by", "Eve", own=None)
            self.assertEqual(self.hand(None, "--by", "Eve")[0], 0)
            code, said = self.hand(None, "--by", "Eve")
            self.assertEqual((code, "nothing to hand over" in said), (1, True), said)

    def test_a_new_one_that_set_the_same_goal_first_still_gets_what_the_owner_set(self):
        self.lead()
        self.run_main("goal", "pace", "off", "--id", ME, "--by", "Eve", own=None)
        self.ran("set", ME, "off", "--by", "Eve", own=None)
        self.ran("goal", str(self.goal_file), "--every", "15", "--id", NEXT, own=NEXT)
        mine = self.state()["goals"][NEXT]
        code, said = self.hand()
        self.assertEqual(code, 0, said)
        state = self.state()
        self.assertEqual(state["goals"][NEXT], {**mine, "every": None})
        self.assertNotIn(ME, state["goals"])
        self.assertEqual((state["owner_pace"][NEXT], NEXT in state["off"]), (None, True))
        self.assertEqual(state["registered"][NEXT]["handed_from"]["id"], ME)

    def test_the_owners_pace_on_the_new_one_is_not_lost(self):
        self.goal()
        self.run_main("goal", "pace", "30", "--id", ME, "--by", "Eve", own=None)
        self.ran("goal", str(self.goal_file), "--every", "15", "--id", NEXT, own=NEXT)
        self.run_main("goal", "pace", "off", "--id", NEXT, "--by", "Eve", own=None)
        self.ran("goal", "done", own=NEXT)
        self.word()
        self.assertEqual(self.hand()[0], 0)
        self.assertIsNone(self.state()["goals"][NEXT]["every"])

    def test_a_wake_on_its_way_to_the_old_one_is_sent_to_the_new_one(self):
        self.ran("wait", "--file", str(self.goal_file))
        self.edit(lambda state: state["waits"][ME].update(sent=ago(1), what="it is 3pm", failed=True))
        self.word()
        self.assertEqual(self.hand()[0], 0)
        self.assertEqual(sorted(self.state()["waits"][NEXT]), ["at", "file", "thread", "until"])
        self.forget()
        cachewarmer.check(short=True)
        self.assertEqual(self.pinged(), ["next"])
        self.assertIn("is there", self.texts()[0])


class Shown(Case):
    def test_a_goal_is_never_said_to_be_over_by_time(self):
        self.goal()
        self.edit(lambda state: state["goals"][ME].update(since=ago(73 * 60)))
        self.assertNotIn("over", self.row()["goal"])

    def test_names_come_without_what_could_turn_or_break_a_line(self):
        self.quiet(5, sessionName="a\u202eb\x07c", cwd="C:\\work\\pro\u2066j")
        row = cachewarmer.listing()["sessions"][0]
        self.assertEqual((row["name"], row["project"]), ("abc", "proj"))


class Order(Case):
    def test_a_machine_that_does_not_answer_leaves_the_local_waits_looked_at(self):
        looked, clock = [], [0.0]

        def remote(thread):                      # ssh's own time out, to a machine that is asleep
            clock[0] += 5
            looked.append(thread)

        at = cachewarmer.local_now().isoformat()
        waits = {f"id-{n}": {"until": None, "file": None, "thread": f"far-{n}", "at": at, "remote": True}
                 for n in range(1, 7)}
        waits["id-9"] = {"until": None, "file": None, "thread": "here", "at": at}
        cachewarmer._update(lambda state: state["waits"].update(waits))
        with mock.patch.object(cachewarmer, "remote_thread_state", remote), \
                mock.patch.object(cachewarmer, "thread_state", looked.append), \
                mock.patch.object(time, "monotonic", lambda: clock[0]):
            cachewarmer.wake_waits([], clock[0] + cachewarmer.HOUR_BUDGET / 2)
        self.assertEqual(looked[0], "here", looked)


class Parked(Case):
    both, lead, hand = Handover.both, Handover.lead, Handover.hand

    def why(self, name="quiet"):
        return self.row(name).get("parked_why")

    def test_a_park_the_session_asks_for_after_its_goal_ended_is_none_and_says_no_why(self):
        self.any_size()
        self.goal()
        self.ran("goal", "done")
        self.ran("park", ME)
        self.assertEqual((self.state()["parked"], self.why()), ({}, None))

    def test_the_old_one_parked_after_its_handover_says_handed_off(self):
        self.both()
        self.lead()
        self.assertEqual(self.hand()[0], 0)
        self.ran("park", ME, "--by", "Eve", own=None)
        self.assertEqual((self.why(), self.why("next")), ("handed off", None))
        listed = re.search(r"(?m)^\| `parked_why` \| (.*) \|$", (ROOT / "help/window.md").read_text(encoding="utf-8"))[1]
        self.assertEqual(re.findall("`(.*?)`", listed), [self.why(), cachewarmer.FAR, "null"])       # what it can be, no more


class ParkedAfterAHandover(Case):
    both, lead, hand, why = Handover.both, Handover.lead, Handover.hand, Parked.why

    def handed(self):
        self.both()
        self.lead()
        self.assertEqual(self.hand()[0], 0)

    def gone(self, state):
        """The registration of its successor goes; `handed_over` alone knows of the handover."""
        cachewarmer.keep_used(state, state["registered"][NEXT])
        del state["registered"][NEXT]

    def words(self):
        row, now = self.row(), cachewarmer.local_now()
        return tray.sentence(row, tray.state_of(row), "", now)[0]["text"]

    def park(self):
        self.ran("park", ME, "--by", "Eve", own=None)

    def test_also_where_the_registration_of_its_successor_is_gone(self):
        self.handed()
        self.edit(self.gone)
        self.park()
        self.assertEqual((self.why(), self.words()), ("handed off", "parked, handed off"))

    def test_not_where_its_owner_used_it_or_it_was_registered_again(self):
        def types():
            self.append(self.entry("user", {"type": "text", "text": "go on here"}, at=cachewarmer.local_now()))

        def registers():
            self.ran("register", "--id", ME, "--purpose", "lead of x", "--when-idle", "warm", "--by", "Eve", own=None)
        for again in (types, registers):
            for gone in (False, True):
                with self.subTest(again.__name__, gone=gone):
                    self.setUp()
                    self.handed()
                    if gone:
                        self.edit(self.gone)
                    time.sleep(0.02)                 # its time in the log is to the millisecond
                    again()
                    time.sleep(0.02)
                    self.park()
                    self.assertIsNone(self.why())
                    self.assertTrue(self.words().startswith("parked by Eve, "), self.words())


del test_goal                                     # so that its tests are not collected again from here

if __name__ == "__main__":
    unittest.main()
