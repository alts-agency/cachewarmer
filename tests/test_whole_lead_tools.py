"""The tools for leads from the home to the window: a new install, the same with the tools on, one with every setting of its
owner's, and a state file from before. The real program on the replay's moved clock, its listing drawn by the real window."""
import json
import re
import sys
import tkinter as tk
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import replay  # noqa: E402
import test_old_names  # noqa: E402
import test_owner  # noqa: E402
import test_sheet  # noqa: E402
import test_tray  # noqa: E402
import test_window  # noqa: E402
import tray  # noqa: E402
from replay import at, me, sess, step  # noqa: E402

ME = me("quiet")
PING = "CacheWarmer: this message only keeps your prompt cache warm. Reply CacheWarmed"
PEOPLE = re.compile(test_owner.NAMED + r"|Ch" r"ief|\b(?:Eve|Ann|Bob)\b")        # the last three: owners in other tests
END = 48 * 60


def two_days():
    """An empty home and one still session of 390,000 tokens. The minute check when a ping is due and, once they have
    stopped, every four hours; the 15-minute check now and then."""
    steps, answered = [step("check")], {}
    for when in (*range(56, 56 * 20, 56), *range(1200, END + 1, 240)):
        steps.append(step("check", "--short", minute=when, **answered))
        answered = {} if when > 56 * 18 else {"modified": {"quiet": when + 0.2}, "append": {"quiet": [
            replay.agent(when + 0.1, PING), replay.reply(when + 0.2, write=500, read=389_500, text="CacheWarmed", usd=0.4)]}}
        if when in (56, 728, 1440, 2160, END):
            steps.append(step("check", minute=when + 1, **answered))
            answered = {}
    return replay.scenario("two_days", [sess("quiet", 0, read=389_000)], *steps, step("list", "--json", minute=END + 2),
                           base=None)


def only_the_tools(name, *steps):
    return replay.scenario(name, [sess("quiet", 0, read=389_000), sess("other", 20)], *steps,
                           state={"settings": {"lead_tools": True}}, base=None,
                           files={"goal.md": replay.GOAL_FILE.replace("Eve", "Someone")})


def asked_everything():
    """Every command, by the session itself, by one that may not, and by the owner."""
    owner = ("--by", "owner")
    return only_the_tools(
        "tools_on", step("check", minute=5), step("list", "--json", minute=6),
        *(step(*args, minute=7, own=own) for own, args in (
            (ME, ()), (ME, ("register", "--purpose", "lead of proj")), (ME, ("goal", "<RUN>/fake/goal.md", "--every", "15")),
            (ME, ("goal", "proof", "1", "x")), (ME, ("goal", "pause", "A or B?")), (ME, ("handoff", "begin")),
            (ME, ("compact", "begin")), (ME, ("wait", "--until", "23:59", "--for", "the job")), (ME, ("goal", "done")),
            (None, ("set", me("other"), "off", *owner)), (me("other"), ("set", me("other"), "on")),
            (me("other"), ("park", ME)), (None, ("goal", "pace", "off", "--id", ME, *owner)),
            (None, ("pause", "--until", "23:59", "--by", "x")), (None, ("handover", ME, me("other"), *owner)))),
        step("check", minute=40), step("daily", minute=41), step("costs", "--json", minute=41), step("list", "--json", minute=42))


def every_help():
    commands = ("", "list", *cachewarmer.EXITS, *cachewarmer.CHANGES)
    return only_the_tools("helps", *(step(*filter(None, (name, "--help"))) for name in commands))


def with_every_setting():
    """An owner with a name and files of their own, at work in a folder that has one of the two files to read again."""
    quiet = sess("quiet", 5, read=309_000, cwd=str(ROOT))
    return replay.scenario(
        "own_settings", [quiet], step("check"), step("compact", "begin", own=ME, minute=1),
        step("check", "--short", minute=4, modified={"quiet": 2.5}, append={"quiet": [
            replay.compaction(2), replay.reply(2.5, read=20_000, write=30_000, text="Compacted.")]}),
        step("handoff", "begin", "--by", "Ann", "--id", ME, minute=5), base=None,
        state={"settings": {"lead_tools": True, "owner": "Ann", "context_plan": 300_000, "compact_gate": "<RUN>/fake/gate.py",
                            "handoff_how": "how: as the team's page says", "handoff_file": "help/notes.md",
                            "read_again": ["README.md", "gone.md"], "records": ["README.md", "help/notes.md"]}},
        files={"gate.py": "import pathlib\npathlib.Path(__file__).with_name('gate-ran.txt').touch()\nprint('the audit is whole')\n"})


def texts(step_):
    return [call[3] for call in step_["sent"]]


class Walk(unittest.TestCase):
    head = test_sheet.Drawn.head
    labels = test_sheet.Drawn.labels
    end, settle, loaded = test_window.Screen.end, test_window.Screen.settle, test_window.Screen.loaded

    @classmethod
    def setUpClass(cls):
        (ROOT / "tmp").mkdir(exist_ok=True)
        with ThreadPoolExecutor(4) as pool:
            cls.new, cls.on, cls.helps, cls.own = pool.map(
                lambda case: replay.run_one(case, ROOT), (two_days(), asked_everything(), every_help(), with_every_setting()))

    def draw(self, step_):
        """What the window shows of a home that answered `list --json` so."""
        listing = json.loads(step_["stdout"])
        test_window.Screen.setUp(self)                   # skips where there is no display
        self.laptop = self.desktop = test_tray.Fake()    # `loaded` forgets their calls
        self.model = self.tray.model = self.window.model = tray.Model(
            {"laptop": lambda *call: listing}, now=lambda: at(step_["minute"]), pool=test_tray.Manual)
        self.loaded()
        return " | ".join(map(str, self.labels()))

    def test_a_new_install_only_sends_pings_until_they_no_longer_pay(self):
        self.assertEqual({step["code"] for step in self.new["steps"]}, {0})
        sent = [(step["minute"], text) for step in self.new["steps"] for text in texts(step)]
        self.assertGreater(len(sent), 0)
        self.assertEqual([text for _, text in sent if not re.fullmatch(re.escape(PING) + r" \d+:\d\d[ap]m, with no tool call\.", text)], [])
        self.assertLess(sent[-1][0], END / 2)
        [row] = json.loads(self.new["steps"][-1]["stdout"])["sessions"]
        self.assertEqual((row["reason"], row["next_ping"], row["warm"]), ("over limit", None, True))

    def test_its_window_has_no_goal_column(self):
        words = self.draw(self.new["steps"][-1])
        self.assertEqual(list(self.head()), ["Session", "Model", "Context", "Idle", "Next ping", "Warm"])
        self.assertIn("390k", words)
        self.assertNotRegex(words, "Goal|compact now|registered|parked")

    def test_with_only_the_tools_on_the_signal_comes_and_nothing_names_a_person(self):
        [signal] = [text for text in texts(self.on["steps"][0]) if text.startswith("CacheWarmer: compact signal\n")]
        self.assertIn("\nYour context is 390k. ", signal)
        self.assertTrue(signal.endswith(" This counts as the user's yes."), signal)
        self.assertEqual({step["code"] for step in self.on["steps"]}, {0, 1, 3})
        for step_ in self.on["steps"] + self.helps["steps"]:
            for text in (step_["stdout"], step_["stderr"], *texts(step_)):
                self.assertNotRegex(text, PEOPLE, step_["args"])
        self.assertNotRegex(json.dumps(self.on["home"], ensure_ascii=False), PEOPLE)
        self.assertIn(" by the user", "\n".join(self.on["home"]["cachewarmer.log"]))
        for step_ in self.helps["steps"]:
            self.assertEqual((step_["code"], step_["stdout"][:7]), (0, "usage: "), step_["args"])

    def test_its_window_has_the_goal_column(self):
        words = self.draw(self.on["steps"][1])
        self.assertEqual(list(self.head())[0], "Goal")
        self.assertIn("told to compact 12:05 pm", words)
        self.assertNotRegex(words, PEOPLE)

    def test_an_owner_with_settings_of_their_own_is_told_in_their_words(self):
        checked, begun, after, handoff = self.own["steps"]
        self.assertEqual(texts(checked), [
            "CacheWarmer: compact signal\nYour context is 310k. At the next end of a piece of work do your audit, then run "
            "`python <CODE>/cachewarmer.py compact begin` and do what it answers. This counts as Ann's yes."])
        self.assertEqual((begun["code"], handoff["code"]), (0, 0), begun["stdout"] + handoff["stdout"])
        self.assertIn("README.md", begun["stdout"])
        self.assertNotIn("gone.md", begun["stdout"])
        self.assertEqual(texts(after), ["CacheWarmer: you were compacted: read help/notes.md and your open tasks again."])
        self.assertIn("how: as the team's page says", handoff["stdout"])


class FromBefore(test_old_names.Case):
    def test_a_state_file_from_before_keeps_all_that_was_chosen(self):
        wanted, more, asking = self.before(), "durable-more", test_old_names.OTHER
        reply = {"kind": "needs_max", "text": "A or B?", "at": test_old_names.ago(5)}         # the word of before
        saved = self.state()
        saved["goals"][asking]["last_reply"] = reply
        self.save(**saved)
        wanted["goals"] = {**wanted["goals"], asking: {**wanted["goals"][asking], "last_reply": {**reply, "kind": "needs_owner"}}}
        rows = self.rows()
        self.assertEqual((rows[asking]["state"], rows[asking]["goal"]["last_reply"]),
                         ("needs_owner", wanted["goals"][asking]["last_reply"]))

        def same():
            state = cachewarmer.load_state()
            for key, value in wanted.items():
                held = state[key]
                self.assertEqual([name for name in held if name != more] if isinstance(held, list)
                                 else {name: held[name] for name in held if name != more}, value, key)
            self.assertEqual(self.rows(), rows)
            self.assertIn("Ann set it ", self.refused("set", test_old_names.QUIET, "on", "--by", "someone"))
            self.assertIn("Ann parked it ", self.refused("set", test_old_names.PARKED, "on", "--by", "someone"))
        same()
        self.ran("set", more, "off", "--by", "Ann")
        self.assertIn(more, self.state()["off"])
        self.assertEqual(self.state()["goals"], wanted["goals"])
        same()
        cachewarmer.drop_old_names()                         # what a tray that starts does
        self.assertFalse(test_old_names.NAMES.keys() & self.state().keys())
        same()
        log = self.home / "cachewarmer.log"
        self.assertNotIn("dropped", log.read_text(encoding="utf-8") if log.exists() else "")

    def rows(self):
        """What the window is told of each session that has something chosen: its switch, park, pace, goal and wait."""
        return {row["sessionId"]: {key: row[key] for key in ("warm", "state", "reason", "goal", "wait", "parked_why")}
                for row in self.listed()["sessions"] if row["name"] != "more"}


if __name__ == "__main__":
    unittest.main()
