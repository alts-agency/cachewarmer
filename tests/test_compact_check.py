"""compact_check.py as a program, against a stand-in for prime-agent that answers with lines in the form of a real one's."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import support
import compact_check  # noqa: E402

ROOT = support.ROOT
ANSWER = ROOT / "tests/logs/check_answer.jsonl"          # a made answer, in the form prime-agent prints
T, D = "T" + "-", "D" + "-"          # a task's and a decision's id begin so; put together, for no file here holds one
SAVED_LOG = ROOT / "tests/logs/compaction_aaaa1111.jsonl"
RECORDS = ["AGENTS.md", "docs/HANDOFF.md", "docs/TASKS.md", "TASKS.md", "docs/PLANS.md", "docs/DECISIONS.md"]
STAND_IN = r'''
import json, os, sys, time
from pathlib import Path
here = Path(__file__).parent
plan = json.loads((here / "plan.json").read_text(encoding="utf-8"))
files = [Path(arg[1:]) for arg in sys.argv[1:] if arg.startswith("@")]
(here / "asked.json").write_text(json.dumps({
    "argv": sys.argv[1:], "cwd": os.getcwd(), "beside": os.listdir(), "env": sorted(os.environ),
    "text": "\n".join(file.read_text(encoding="utf-8") for file in files)}), encoding="utf-8")
time.sleep(plan.get("sleep", 0))
sys.stdout.buffer.write(plan["out"].encode("utf-8"))
sys.exit(plan.get("exit", 0))
'''


def message(role, text, **more):
    return {"type": "message", "timestamp": "2026-11-20T06:00:00.000Z",
            "message": {"role": role, "content": [{"type": "text", "text": text}], **more}}


def result(text):
    return message("toolResult", text, toolName="python_repl")


COMPACTION = {"type": "compaction", "timestamp": "2026-11-20T04:00:00.000Z", "summary": "THE SUMMARY"}


def printed(text, usd=0.21):
    """The lines of the saved answer, with this text and cost in its last ones."""
    lines = [json.loads(line) for line in ANSWER.read_text(encoding="utf-8").splitlines()]
    for line in lines:
        if line["type"] in ("message_end", "turn_end") and line["message"]["role"] == "assistant":
            line["message"]["content"][-1]["text"] = text
            if usd is None:
                del line["message"]["usage"]["cost"]
            else:
                line["message"]["usage"]["cost"]["total"] = usd
    return "\n".join(map(json.dumps, lines)) + "\n"


class CompactCheck(support.Home, unittest.TestCase):
    def setUp(self):
        self.make_folder()
        self.project, self.log_file = self.folder / "project", self.folder / "log.jsonl"
        (self.project / "docs").mkdir(parents=True)
        self.stand_in = self.folder / "stand_in.py"
        self.stand_in.write_text(STAND_IN, encoding="utf-8")
        self.answers(printed('{"asks": [], "facts": ["Eve asked for a blue button.", "The café is owed an answer."]}'))
        self.write(message("user", "make the button blue"))
        self.settings(records=RECORDS)

    def settings(self, **settings):
        self.home.mkdir(exist_ok=True)
        (self.home / "state.json").write_text(json.dumps({"settings": settings}), encoding="utf-8")

    def answers(self, out, **plan):
        (self.folder / "plan.json").write_text(json.dumps({"out": out, **plan}), encoding="utf-8")

    def write(self, *entries):
        self.log_file.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")

    def env(self):
        return {**os.environ, "CACHEWARMER_HOME": str(self.home), "CACHEWARMER_PRIME": str(self.stand_in), "RLM_SESSION_ID": "lead", "RLM_DEPTH": "0",
                "PI_CACHE_RETENTION": "long"}

    def check(self, *more, program=ROOT / "compact_check.py", log=None):
        return subprocess.run([sys.executable, str(program), "--log", str(log or self.log_file), "--folder",
                               str(self.project), *more], env=self.env(), cwd=self.project, capture_output=True,
                              text=True, encoding="utf-8", timeout=60)

    def asked(self):
        return json.loads((self.folder / "asked.json").read_text(encoding="utf-8"))

    def text(self, *more):
        """What the stand-in was given to read, after a check that worked."""
        done = self.check(*more)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return self.asked()["text"]

    def fails(self, done, why):
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertEqual(len(done.stderr.splitlines()), 1, done.stderr)
        self.assertIn(why, done.stderr)

    def test_it_prints_one_object_with_the_facts_and_the_dollars(self):
        done = self.check()
        self.assertEqual((done.returncode, done.stderr, len(done.stdout.splitlines())), (0, "", 1))
        self.assertEqual(json.loads(done.stdout), {
            "facts": ["Eve asked for a blue button.", "The café is owed an answer."], "usd": 0.21})

    def test_the_saved_answer_in_the_form_prime_agent_prints_reads(self):
        (self.project / "docs/TASKS.md").write_text("| S-12 | Make the save button blue | open |", encoding="utf-8")
        self.answers(ANSWER.read_text(encoding="utf-8"))
        answer = json.loads(self.check().stdout)
        self.assertEqual(len(answer["facts"]), 3)
        self.assertGreater(answer["usd"], 0)

    def test_nothing_missing_no_cost_and_a_code_fence_read(self):
        self.answers(printed('```json\n{\n  "asks": [],\n  "facts": []\n}\n```', usd=None))
        self.assertEqual(json.loads(self.check().stdout), {"facts": [], "usd": None})
        self.answers(printed('Here it is:\n```json\n{"facts": ["a {\\"facts\\": []} b"], "asks": []}\n```\nThat is all.'))
        self.assertEqual(json.loads(self.check().stdout), {"facts": ['a {"facts": []} b'], "usd": 0.21})

    def test_only_what_was_said_after_the_last_compaction_is_sent(self):
        self.write(message("user", "OLDEST ASK"), COMPACTION, message("user", "OLD ASK"), COMPACTION,
                   message("user", "NEW ASK"))
        text = self.text()
        self.assertIn("NEW ASK", text)
        for old in ("OLDEST ASK", "OLD ASK", "THE SUMMARY"):
            self.assertNotIn(old, text)
        self.write(message("user", "OLD ASK"), message("user", "NEW ASK"))
        text = self.text()
        self.assertTrue("OLD ASK" in text and "NEW ASK" in text)

    def test_a_compaction_far_before_the_end_is_found(self):
        self.write(message("user", "OLD ASK"), COMPACTION, message("user", "NEW ASK"),
                   *[result("x" * 100_000)] * 50, message("user", "NEWEST ASK"))
        self.assertGreater(self.log_file.stat().st_size, 4 * 1024 * 1024)
        text = self.text()
        self.assertTrue("NEW ASK" in text and "NEWEST ASK" in text)
        self.assertNotIn("OLD ASK", text)

    def test_a_saved_log_reads_and_what_agents_and_the_lead_said_is_whole(self):
        lines = SAVED_LOG.read_text(encoding="utf-8")
        at = '"timestamp": "2026-11-20T06:00:00.000Z"'
        long = "agent words " * 500
        self.log_file.write_text(
            lines + json.dumps({"type": "custom_message", "customType": "agent_message", "content": "x",
                                "details": {"message": long}}) + "\n"
            + json.dumps(message("assistant", "reply words " * 500)) + '\n{"type": "message", ' + at, encoding="utf-8")
        text = self.text()
        self.assertIn(long.strip(), text)
        self.assertIn(("reply words " * 500).strip(), text)

    def test_half_of_an_emoji_in_the_log_does_not_stop_it(self):
        self.write(message("user", "make it \ud83d blue"))
        self.assertIn("make it ? blue", self.text())

    def test_the_records_of_the_folder_are_sent(self):
        for name in ("AGENTS.md", "docs/HANDOFF.md", "docs/TASKS.md", "docs/DECISIONS.md"):
            (self.project / name).write_text(f"what {name} holds: 数", encoding="utf-8")
        text = self.text()
        for name in ("AGENTS.md", "docs/HANDOFF.md", "docs/TASKS.md", "docs/DECISIONS.md"):
            self.assertIn(f"# RECORD {name}\nwhat {name} holds: 数", text)
        self.assertNotIn("left out ...]", text)

    def test_a_folder_without_records_is_said_to_have_none(self):
        self.assertIn("# NO RECORDS\nThe project has none of the usual ones: AGENTS.md, docs/HANDOFF.md, docs/TASKS.md, "
                      "TASKS.md, docs/PLANS.md, docs/DECISIONS.md\n", self.text())

    def test_only_the_records_of_the_setting_are_sent_in_its_order(self):
        for name in ("AGENTS.md", "docs/B.md", "docs/A.md"):
            (self.project / name).write_text(f"what {name} holds", encoding="utf-8")
        self.settings(records=["docs/B.md", "gone.md", "docs/A.md"])
        self.assertIn("# RECORD docs/B.md\nwhat docs/B.md holds\n\n# RECORD docs/A.md\nwhat docs/A.md holds\n\n# THE CONV",
                      self.text())

    def test_without_the_setting_records_it_says_so_and_asks_no_model(self):
        (self.project / "AGENTS.md").write_text("rules", encoding="utf-8")
        for settings in ({}, {"records": None}, {"records": []}, {"records": "AGENTS.md"}, {"records": ["AGENTS.md", 5]}):
            with self.subTest(settings=settings):
                self.settings(**settings)
                self.fails(self.check(), "the setting `records` is missing")
        (self.home / "state.json").unlink()
        self.fails(self.check(), "the setting `records` is missing")
        self.assertFalse((self.folder / "asked.json").exists())

    def test_of_a_record_too_large_the_part_left_out_is_named(self):
        (self.project / "docs/DECISIONS.md").write_text("FIRST" + "d" * 180_000 + "NEWEST", encoding="utf-8")
        text = self.text()
        self.assertIn("[... of docs/DECISIONS.md, characters 20,001 to 120,011 of 180,011 are left out ...]", text)
        self.assertTrue("FIRST" in text and "NEWEST" in text)
        self.assertLess(len(text), 100_000)

    def test_typed_messages_are_whole_and_the_oldest_results_go_first(self):
        ask = "a long ask " * 3000
        results = [result(f"RESULT-{number}. " + "x" * 2000) for number in range(300)]
        self.write(message("user", ask), *results[:150], message("user", "SECOND " + ask), *results[150:])
        text = self.text()
        self.assertIn(ask.strip(), text)
        self.assertIn("SECOND " + ask.strip(), text)
        self.assertNotIn("RESULT-0.", text)
        self.assertIn("RESULT-299.", text)
        self.assertIn("of the oldest tool results and calls are left out]", text)
        self.write(result("x" * 100_000), message("user", ask), result("x" * 100_000))
        self.assertIn(ask.strip(), self.text())

    def test_the_model_runs_in_an_empty_folder_and_not_as_the_lead(self):
        for more, model in (((), "anthropic/claude-sonnet-5-6"), (("--model", "openai/other"), "openai/other")):
            self.text(*more)
            asked = self.asked()
            self.assertEqual(asked["argv"][asked["argv"].index("--model") + 1], model)
            self.assertEqual(asked["beside"], ["check.txt"])
            self.assertFalse(Path(asked["cwd"]).is_relative_to(self.project))
            self.assertFalse(Path(asked["cwd"]).exists())
            self.assertFalse([name for name in asked["env"] if name.startswith("RLM_") or name == "PI_CACHE_RETENTION"])

    def test_a_check_that_did_not_work_says_so_and_prints_no_list(self):
        good = printed('{"asks": [], "facts": []}')
        for out, code, why in ((good, 1, "exit 1"), ("no JSON at all\n", 0, "answered nothing"), ("", 0, "answered nothing"),
                               (printed("I see nothing missing."), 0, "not the JSON"), (printed(""), 0, "answered nothing"),
                               (printed('{"asks": [], "facts": ["cut of'), 0, "not the JSON"), (printed('{"asks": [], "facts": [1]}'), 0, "not the JSON"),
                               (printed('{"asks": [], "facts": "none"}'), 0, "not the JSON"),
                               (printed('{"asks": {}, "facts": {}}'), 0, "not the JSON")):
            with self.subTest(why=why, out=out[-60:]):
                self.answers(out, exit=code)
                self.fails(self.check(), why)

    def test_an_empty_list_that_is_not_the_whole_answer_is_never_nothing_missing(self):
        none = '{"asks": [], "facts": []}'
        for text in (f'Not {none}, but: {{"asks": [], "facts": ["a b","c\\nd"]}}', none + '\nNo: {"asks": [], "facts": ["cut of',
                     f"I could not read the records. {none}", f"{none} is wrong, a decision is missing",
                     '{"asks": [], "facts": ["a"], "facts": []}', '{"asks": [], "facts": [], "error": "no records seen"}',
                     '{"asks": [], "facts": [" "]}'):
            with self.subTest(text=text):
                self.answers(printed(text))
                self.fails(self.check(), "not the JSON")

    def asks(self, *asks, facts=()):
        """What the check lists when the model answers these (words, held) and facts."""
        self.answers(printed(json.dumps({"asks": [{"words": words, "held": held} for words, held in asks],
                                         "facts": list(facts)})))
        done = self.check()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout)["facts"]

    def test_an_ask_that_no_record_holds_is_listed_before_the_facts(self):
        (self.project / "docs/TASKS.md").write_text(f"| {T}12 | the blue button |", encoding="utf-8")
        self.assertEqual(
            self.asks(("later a\n  dark theme", ""), ("the blue button", f"{T}12"), ("größer, 以后", f"{T}99"), facts=["a trap"]),
            ['asked and held by no record: "later a dark theme"', 'asked and held by no record: "größer, 以后"', "a trap"])

    def test_an_id_is_looked_up_whole_and_in_the_whole_records(self):
        (self.project / "docs/DECISIONS.md").write_text("d" * 90_000 + f"\n{D}7: blue\n" + "d" * 90_000, encoding="utf-8")
        (self.project / "docs/TASKS.md").write_text(f"{T}12 one, 见{T}30的, _{T}31_, {T}40b, PORT-5", encoding="utf-8")
        for held in (f"{D}7", f"{T}12", f"{T}12".lower(), f"{T}12, {T}99", f"TASKS.md {T}12: the button", f"{T}30", f"{T}31", f"{T}40b",
                     "the plan line on colours"):
            with self.subTest(held=held):
                self.assertEqual(self.asks(("blue", held)), [])
        for held in (f"{D}8", f"{T}1", f"{T}2", f"{T}1, S-2", f"{T}40", f"{T}5", f"{T}99 the button", " "):
            with self.subTest(held=held):
                self.assertEqual(self.asks(("blue", held)), ['asked and held by no record: "blue"'])
        self.assertNotIn(f"{D}7: blue", self.asked()["text"])

    def test_the_example_of_the_prompt_copied_as_it_stands_holds_nothing(self):
        (self.project / "docs/TASKS.md").write_text(f"| {T}12 | the blue button |", encoding="utf-8")
        self.asks(("blue", ""))
        example = re.search(r'"held": "([^"]+)"', self.asked()["text"])[1]
        for held in (example, f" {example} ", f"`{example}`", f"{example}, {example}"):
            with self.subTest(held=held):
                self.assertEqual(self.asks(("blue", held)), ['asked and held by no record: "blue"'])
        for held in (f"<{T}12>", f"{example} {T}12", "the plan line on <b>colours</b>"):
            with self.subTest(held=held):
                self.assertEqual(self.asks(("blue", held)), [])

    def test_an_answer_with_other_keys_than_asked_for_is_refused(self):
        ask = '{"words": "blue", "held": ""}'
        for text in ('{"facts": ["a"]}', '{"facts": []}', '{"asks": [%s]}' % ask, '{"asks": []}',
                     '{"asks": [%s], "facts": [], "more": 1}' % ask, '{"asks": [%s], "asks": [], "facts": []}' % ask,
                     '{"asks": [{"words": "blue"}], "facts": []}', '{"asks": [{"held": ""}], "facts": []}',
                     '{"asks": [{"words": " ", "held": ""}], "facts": []}', '{"asks": [{"words": 1, "held": ""}], "facts": []}',
                     '{"asks": [{"words": "blue", "held": null}], "facts": []}', '{"asks": ["blue"], "facts": []}',
                     '{"asks": [{"words": "blue", "held": "", "held": "S-1"}], "facts": []}',
                     '{"asks": [{"words": "blue", "held": "", "who": "Eve"}], "facts": []}',
                     '{"asks": [[["words", "blue"], ["held", ""]]], "facts": []}',
                     '{"asks": [%s], "facts": []} {"asks": [], "facts": ["a"]}' % ask):
            with self.subTest(text=text):
                self.answers(printed(text))
                self.fails(self.check(), "not the JSON")

    def test_the_model_is_told_to_look_up_every_ask(self):
        text = self.text()
        self.assertIn("""
- an answer that is owed, to whom and on what

Then go through every message under "A PERSON TYPED", one by one, the oldest first. One message often holds several asks. \
For each thing the person wants that the conversation does not show as done, also one put off with words such as "later", \
"eventually", "in future", "low priority": find the record line that holds it. What nobody does now is what gets lost, so \
a put-off ask counts like any other. A decision that only repeats his words is no holder when something is still to be \
done: a task or a plan has to hold it. Give each in "asks": his own words, and in "held" the id of the task, stage or plan \
line that holds it, or "" when none does.
""", text)
        self.assertIn("""
Answer with one JSON object and nothing else: {"asks": [{"words": "...", "held": "<its id>"}, {"words": "...", "held": ""}], \
"facts": ["...", "..."]}. Do not repeat in "facts" what is in "asks". Nothing was asked and nothing is missing: \
{"asks": [], "facts": []}.
""", text)

    def test_lines_that_do_not_read_after_a_compaction_are_not_nothing_said(self):
        self.write(message("user", "OLD ASK"), COMPACTION, {"type": "message", "message": {"text": "NEW ASK"}})
        self.fails(self.check(), "nothing said can be read")

    def test_a_log_or_a_folder_that_cannot_be_read_asks_no_model(self):
        self.fails(self.check(log=self.folder / "none.jsonl"), "none.jsonl")
        self.log_file.write_text("not a log\n", encoding="utf-8")
        self.fails(self.check(), "nothing said can be read")
        self.write(message("user", "hello"))
        self.fails(self.check("--folder", str(self.folder / "gone  away")), f"no such folder: {self.folder / 'gone  away'}")
        self.assertFalse((self.folder / "asked.json").exists())

    def test_nothing_said_since_the_compaction_costs_nothing(self):
        self.write(message("user", "OLD ASK"), COMPACTION)
        self.assertEqual(json.loads(self.check().stdout), {"facts": [], "usd": 0})
        self.assertFalse((self.folder / "asked.json").exists())

    def test_a_model_that_hangs_is_ended_at_the_limit(self):
        self.answers(printed('{"asks": [], "facts": []}'), sleep=50)
        out, err, began, here = io.StringIO(), io.StringIO(), time.monotonic(), os.getcwd()
        with mock.patch.dict(os.environ, self.env()), mock.patch.object(compact_check, "LIMIT", 2), \
                mock.patch.object(compact_check.cachewarmer, "HOME", self.home), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = compact_check.main(["--log", str(self.log_file), "--folder", str(self.project)])
        self.assertLess(time.monotonic() - began, 30)
        self.assertEqual((code, out.getvalue(), os.getcwd()), (1, "", here))
        self.assertIn("did not answer in 2 seconds", err.getvalue())

    def test_it_writes_nothing_beside_itself_in_the_project_or_in_the_log(self):
        for name in ("cachewarmer.py", "compact_check.py"):
            (self.home / name).write_bytes((ROOT / name).read_bytes())
        (self.project / "AGENTS.md").write_text("rules", encoding="utf-8")
        before = self.log_file.read_bytes()
        done = self.check(program=self.home / "compact_check.py")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(path.name for path in self.home.iterdir()), ["cachewarmer.py", "compact_check.py", "state.json"])
        self.assertEqual(sorted(path.name for path in self.project.rglob("*")), ["AGENTS.md", "docs"])
        self.assertEqual(self.log_file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
