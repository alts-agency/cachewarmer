"""The tools for leads are off until the setting `lead_tools` is true: a new install only sends pings. What was saved for
them stays in the file and does nothing until they are on again. prime-agent is a fake."""
import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import start  # noqa: E402
import test_cold  # noqa: E402

ME, ago = test_cold.ME, test_cold.ago
SAVED = ("goals", "waits", "parked", "owner_park", "owner_pace", "registered")
GOLDEN = ROOT / "tests/golden"
COMMANDS = (("register", "--purpose", "helper of x"), ("register", "--purpose", "lead of x", "--when-idle", "park", "--id", ME),
            ("goal", "no-such.md", "--every", "15"), ("goal", "pace", "15", "--id", ME, "--by", "Eve"), ("goal", "done"),
            ("goal", "pause", "which?"), ("wait", "--until", "12:00", "--for", "x"), ("wait", "clear"), ("wait",),
            ("park", ME, "--by", "Eve"), ("park", "no-such"), ("handoff", "begin"), ("compact", "begin", "--id", ME),
            ("handover", ME, "durable-next", "--by", "Eve"),
            # and with an argument missing or wrong
            ("register",), ("register", "--why", "x"), ("goal",), ("goal", "x", "--every", "20"), ("park",), ("handoff",),
            ("handoff", "end"), ("compact",), ("handover", "a"), ("wait", "--no-such"))


class Case(test_cold.Case):
    marks_first = False

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(cachewarmer, "default_state", scratch.without_tools)
        patch.start()
        self.addCleanup(patch.stop)

    def tools(self, on):
        saved = self.state() if (self.home / "state.json").exists() else {}
        self.save(**{**saved, "settings": {**saved.get("settings", {}), "lead_tools": on}})

    def saved_things(self):
        """A goal, a wait whose time has come, a park, a registration and a pace, each of its own session."""
        self.save(goals={"durable-goal": {"file": str(self.goal_file), "every": 15, "since": ago(300), "proofs": {}}},
                  waits={"durable-waits": {"until": ago(10), "file": None, "thread": None, "at": ago(60), "for": "the job"}},
                  parked={"durable-parked": ago(50)}, registered={"durable-lead": {
                      "purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": ago(60)}},
                  settings={"lead_tools": False})
        self.edit(lambda state: state.update(owner_pace={"durable-goal": 15}, owner_park=dict(state["parked"])))
        self.sessions(*(self.session(50_000, minutes, name=name) for name, minutes in
                        (("goal", 30), ("waits", 20), ("parked", 56), ("lead", 20))))

    def files(self):
        return {name: path.read_bytes() if (path := self.home / name).exists() else None
                for name in ("state.json", "cachewarmer.log")}


class Off(Case):
    def test_only_true_switches_them_on(self):
        for value, sent in ((None, 0), (False, 0), ("true", 0), (1, 0), (True, 1)):
            (self.home / "state.json").unlink(missing_ok=True)
            if value is not None:
                self.tools(value)
            self.at(390_000)
            texts = self.tick()
            self.assertEqual(len(texts), sent, value)
        self.assertTrue(texts[0].startswith("CacheWarmer: compact signal"))

    def test_no_word_but_the_ping_goes_to_a_big_session_however_it_goes_cold(self):
        for more in ({}, {"off": [ME], "owner_set": {ME: {"on": False, "at": ago(20)}}, "handoff": {ME: {"off_due": ago(20)}}},
                     {"registered": {ME: {"purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": ago(60)}},
                      "handoff": {ME: {"compact_began_at": ago(30)}}}):
            for minutes in (1, 6, 16, 55):
                self.forget()
                self.save(settings={"lead_tools": False, "limit_hours": 1.5}, **more)
                self.at(455_000, minutes=minutes)
                texts = self.tick()
                self.assertEqual(len(texts), int(minutes == 55 and not more.get("off")), (more, minutes))
                self.assertTrue(all(text.startswith(cachewarmer.PING_TEXT.split("{")[0]) for text in texts), texts)

    def test_each_command_answers_one_sentence_and_changes_nothing(self):
        self.saved_things()
        cachewarmer.log("before")
        before = self.files()
        for args in COMMANDS:
            for own in (ME, None):
                code, text = self.run_main(*args, own=own)
                self.assertEqual(code, 3, args)
                self.assertRegex(text, r'^The lead tools are off: "lead_tools": true under "settings" in \S+/state\.json .*\.\n$')
                self.assertIn((self.home / "state.json").as_posix(), text)
        self.assertEqual({args[0] for args in COMMANDS}, set(cachewarmer.FOR_LEADS))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cachewarmer.main(["wait", "clear", "--json"]), 3)
            self.assertEqual(cachewarmer.main(["register", "--js"]), 3)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", text * 2))
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as stop:
            cachewarmer.main(["goal", "--help"])
        self.assertEqual((stop.exception.code, "usage: " in out.getvalue()), (0, True))
        self.assertEqual(self.run_main(own=ME), (0, text))
        self.assertEqual(self.run_main(own=None), (0, text))
        self.assertEqual(self.files(), before)

    def test_the_list_says_so_and_nothing_of_a_lead(self):
        name = "proj_steward_SGT1012261200"
        worker = {"firstMessage": "<t3_code_instructions> do it"}
        self.sessions(self.session(390_000, name=name), self.session(50_000, name="worker", **worker))
        listed = cachewarmer.listing()
        row, other = listed["sessions"]
        self.assertEqual((listed["lead_tools"], listed["context_sizes"]), (False, None))
        self.assertEqual((row["purpose"], row["registered"], other["purpose"]), (None, False, "T3 worker"))
        self.tools(True)
        listed = cachewarmer.listing()
        self.assertNotIn("lead_tools", listed)
        self.assertEqual((listed["context_sizes"], listed["sessions"][0]["purpose"]), ([380_000, 450_000], "steward of proj"))

    def test_what_is_saved_shows_nothing_either(self):
        self.saved_things()
        self.edit(lambda state: state.update(off=["durable-lead"], off_by_rule=["durable-lead"],
                                             handoff={"durable-waits": {"told_at": ago(9), "began_at": ago(8)}}))
        for row in cachewarmer.listing()["sessions"]:
            self.assertEqual([row[field] for field in ("goal", "wait", "handoff", "parked_why", "purpose", "registered")],
                             [None] * 5 + [False], row["name"])
            self.assertFalse({"off_by_rule", "folder_lead", "handing_off"} & row.keys())
            self.assertEqual(row["warm"], row["name"] != "lead")          # off stays off, whoever did it

    def test_a_handover_whose_successor_is_gone_shows_nothing_and_is_kept(self):
        self.at(470_000)
        handed = {ME: ago(3000)}
        self.save(handed_over=handed)
        for on, said in ((False, None), (True, "handed off"), (False, None)):
            self.tools(on)
            code, text = self.run_main("list", "--json", own=None)
            [row] = json.loads(text)["sessions"]
            self.assertEqual((code, row.get("handing_off")), (0, said), on)
            self.assertEqual(self.tick(), [], on)
            self.tick(short=False)
            self.assertEqual(self.state()["handed_over"], handed, on)          # what is saved stays

    def test_a_start_registers_nothing_and_says_the_sentence(self):
        self.at(50_000)
        args = SimpleNamespace(name="quiet", purpose="lead of proj", cache="1h", wait=1, model="x/claude")
        row = {"sessionId": ME, "sessionFile": str(self.folder / "quiet.jsonl")}
        for on in (False, True):
            self.tools(on)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                    mock.patch.object(start, "reply_model", return_value="claude"):
                self.assertEqual(start.report(args, row, (False, None, None, None), True, ""), 0)
            self.assertEqual("The lead tools are off" in err.getvalue(), not on)
            self.assertEqual(ME in self.state().get("registered", {}), on)
            self.assertTrue(json.loads(out.getvalue())["first_reply_seen"])

    def test_what_is_not_about_leads_answers_the_same(self):
        said = []
        for on in (True, False):
            (self.home / "state.json").unlink(missing_ok=True)
            self.forget()
            self.tools(on)
            self.at(50_000)
            said.append([self.run_main(*args, own=None) for args in (
                ("pause", "--until", "2999-01-01T09:00", "--by", "Eve"), ("resume", "--by", "Eve"), ("resume", "--by", "x"),
                ("set", ME, "off", "--by", "Eve"), ("set", ME, "on", "--by", "x"), ("set", ME, "on", "--by", "Eve"),
                ("daily",), ("daily", "--json"), ("doctor",), ("costs", "--json"))])
            said[-1] = re.sub(r'"at": "[^"]+"|(?<=Eve set it )[^)]*', "", json.dumps(said[-1]).replace('\\"', '"'))
        self.assertEqual(*said)


class Saved(Case):
    def test_it_does_nothing_stays_as_it_was_and_goes_on_when_they_are_on_again(self):
        self.saved_things()
        before = {kind: self.state()[kind] for kind in SAVED}
        self.assertEqual(self.tick(short=False) + self.tick(), [mock.ANY])          # the parked one's ping, and no more
        self.assertEqual(self.pinged(), ["parked"])
        for name in ("waits", "parked"):
            for value in ("off", "on"):
                self.ran("set", f"durable-{name}", value, "--by", "Eve", own=None)
        self.assertEqual({kind: self.state()[kind] for kind in SAVED}, before)
        self.assertNotIn("off_due", json.dumps(self.state()))
        self.tools(True)
        self.forget()
        texts = self.tick()
        self.assertEqual(sorted(self.pinged()), ["goal", "waits"])
        self.assertTrue(any("CacheWarmer: it is" in text and "; continue." in text for text in texts), texts)
        self.assertTrue(any("goal ping" in text for text in texts), texts)
        self.assertEqual(self.row("parked")["reason"], "parked")

    def test_a_switch_on_ends_the_words_due_for_an_off_of_before(self):
        self.tools(True)
        self.at(150_000, minutes=30)
        self.off_by_owner()
        self.edit(lambda state: state["handoff"][ME].update(off_due=ago(40)))
        self.tools(False)
        self.ran("set", ME, "on", "--by", "Eve", own=None)
        self.off_by_owner()
        self.assertNotIn("off_due", json.dumps(self.state()))
        self.tools(True)
        self.assertEqual(self.tick(), [])

    def test_the_costs_and_the_day_tell_of_what_is_saved_as_with_the_tools_on(self):
        handed = {"id": "durable-old", "at": ago(1)}
        self.at(150_000, minutes=2)
        said = []
        for on in (True, False):
            for path in self.home.glob("*/*"):
                path.unlink()
            self.save(registered={ME: {"purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": ago(60),
                                       "handed_from": handed}},
                      handoff={ME: {"told_at": handed["at"], "compacted_at": handed["at"]}}, settings={"lead_tools": on})
            (self.home / "state").mkdir(exist_ok=True)
            (self.home / "state/since.json").write_text('{"date": "2020-01-01"}', encoding="utf-8")
            self.tick(short=False)
            marks = json.loads((self.home / "state/offsets.json").read_text(encoding="utf-8"))
            self.assertEqual(marks[ME]["handed_from"], handed)
            rows = [row["name"] for day in json.loads(self.ran("costs", "--json", own=None))["days"] for row in day["rows"] or ()]
            [path] = [path for path in (self.home / "daily").glob("*.json")]           # written once, for good
            [lead] = json.loads(path.read_text(encoding="utf-8"))["leads"]
            path.unlink()                # and the command, from the steps
            self.assertEqual(json.loads(self.ran("daily", "--date", path.stem, "--json", own=None))["leads"], [lead])
            self.assertEqual((set(rows), lead["handoff"]["told_at"]), ({"proj"}, handed["at"]))
            said.append((rows, lead))
        self.assertEqual(*said)

    def test_a_saved_park_does_not_make_it_refuse_a_switch_on(self):
        self.saved_things()
        self.edit(lambda state: state.update(off=["durable-parked"]))
        self.ran("set", "durable-parked", "on", "--by", "someone", own=None)
        self.assertEqual((self.state()["off"], list(self.state()["parked"])), ([], ["durable-parked"]))
        self.tools(True)
        self.assertEqual(self.run_main("set", "durable-parked", "on", "--by", "someone", own=None)[0], 1)

    def test_a_goal_of_ten_days_ago_whose_session_ran_meanwhile_is_not_forgotten(self):
        self.saved_things()
        for kind, field in (("goals", "since"), ("waits", "at"), ("waits", "until"), ("registered", "at")):
            self.edit(lambda state: next(iter(state[kind].values())).update({field: ago(10 * 24 * 60)}))
        self.edit(lambda state: state.update(parked={"durable-parked": ago(10 * 24 * 60)}, owner_park={}, owner_pace={},
                                             seen=dict.fromkeys(["durable-goal"], ago(9 * 24 * 60))))
        self.tick()
        self.sessions()
        self.tick()
        self.tools(True)
        with mock.patch.object(cachewarmer, "wake_waits", return_value=set()), \
                mock.patch.object(cachewarmer, "drop_old_waits"):
            self.tick()
        for kind in ("goals", "waits", "registered", "parked"):
            self.assertEqual(len(self.state()[kind]), 1, kind)

    def test_the_windows_pace_is_refused_as_for_a_goal_that_is_gone(self):
        self.saved_things()
        before = self.files()
        with self.assertRaisesRegex(ValueError, "has no goal"):
            cachewarmer.set_pace(30, "durable-goal", by="Eve")
        self.assertEqual(self.files(), before)


class TwoDays(unittest.TestCase):
    """What the replay's scenario of a new install holds: tests/replay.py checks that the program still does it."""
    def test_a_still_session_is_sent_pings_only_and_they_stop(self):
        steps = json.loads((GOLDEN / "tools_off_two_days.json").read_text(encoding="utf-8"))["steps"]
        sent = [(step["minute"], call[3]) for step in steps for call in step["sent"]]
        self.assertEqual([minute for minute, _ in sent], list(range(56, 56 * 19, 56)))
        self.assertTrue(all(text.startswith(cachewarmer.PING_TEXT.split("{")[0]) and text.endswith("with no tool call.")
                            for _, text in sent))
        self.assertGreaterEqual(steps[-1]["minute"], 48 * 60)


if __name__ == "__main__":
    unittest.main()
