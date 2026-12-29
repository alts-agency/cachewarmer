"""`compact begin` and `register --boot`: audit gate, size guard, state note and `compact.run(...)` line."""
import ast
import json
import os
import re
import shlex
import subprocess
import sys
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch  # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_handoff  # noqa: E402
import test_short  # noqa: E402

ME, NEXT = test_handoff.ME, test_handoff.NEXT
FILES = {"handoff_file": "docs/HANDOFF.md", "read_again": ["AGENTS.md", "docs/HANDOFF.md", "docs/TASKS.md"]}


class CompactCase(test_handoff.Case):
    def make_project(self, *files):
        """A real project folder on disk with the named relative files created."""
        project = self.folder / "project"
        project.mkdir(exist_ok=True)
        for rel in files:
            path = project / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# {rel}\n", encoding="utf-8")
        return project

    def make_gate(self, name, code, out="", check_cwd=False):
        """A Python gate script that prints `out` and exits `code`."""
        script = self.folder / f"{name}.py"
        body = ["import os, sys"]
        if check_cwd:
            body.append("print('CWD=' + os.getcwd())")
        if out:
            body.append(f"print({out!r})")
        body.append(f"sys.exit({code})")
        script.write_text("\n".join(body) + "\n", encoding="utf-8")
        return script

    def set_gate(self, gate):
        state = self.state() if (self.home / "state.json").exists() else {}
        settings = {**FILES, **state.get("settings", {}), "compact_gate": str(gate)}
        self.save(**{**state, "settings": settings})


class CompactBegin(CompactCase):
    def test_passing_gate_notes_compact_began_at_and_prints_one_compact_run_line(self):
        project = self.make_project("AGENTS.md", "docs/HANDOFF.md", "docs/TASKS.md")
        gate = self.make_gate("pass_gate", 0, out='{"new_name": "ignored"}')
        self.at(385_000, cwd=str(project))
        self.set_gate(gate)
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm",
                 "--boot", "Continue step 7 after compaction")
        self.goal()
        self.ran("wait", "--until", "2099-01-01T12:00:00+08:00", "--for", "nightly build")

        code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 0, out)
        lines = [line for line in out.splitlines() if line.strip()]
        compact_lines = [line for line in lines if line.startswith("compact.run(")]
        self.assertEqual(len(compact_lines), 1, out)
        line = compact_lines[0]
        self.assertNotIn("ignored", out)
        for expected in ("quiet", ME, project.as_posix(), "AGENTS.md", "docs/HANDOFF.md", "docs/TASKS.md",
                         str(self.goal_file).replace("\\", "/"), "nightly build",
                         "Continue step 7 after compaction"):
            self.assertIn(expected, line)
        entry = self.state()["handoff"][ME]
        self.assertIn("compact_began_at", entry)

    def test_only_existing_start_paths_are_named(self):
        project = self.make_project("docs/HANDOFF.md")
        gate = self.make_gate("pass_gate", 0)
        self.at(385_000, cwd=str(project))
        self.set_gate(gate)

        code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 0, out)
        self.assertIn("docs/HANDOFF.md", out)
        self.assertNotIn("AGENTS.md", out)
        self.assertNotIn("TASKS.md", out)

    def test_failing_gate_prints_not_begun_with_output_exits_3_and_leaves_state_clean(self):
        project = self.make_project("docs/HANDOFF.md")
        gate = self.make_gate("fail_gate", 1, out="audit incomplete: docs/HANDOFF.md stale")
        self.at(385_000, cwd=str(project))
        self.set_gate(gate)

        code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 3, out)
        self.assertIn("Not begun", out)
        self.assertIn("audit incomplete: docs/HANDOFF.md stale", out)
        self.assertNotIn("compact.run(", out)
        self.assertNotIn("compact_began_at", self.state().get("handoff", {}).get(ME, {}))

    def test_missing_or_unrunnable_gate_exits_2_and_leaves_state_clean(self):
        project = self.make_project("docs/HANDOFF.md")
        self.at(385_000, cwd=str(project))
        self.set_gate(self.folder / "no_such_gate.py")

        code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 2, out)
        self.assertNotIn("compact.run(", out)
        self.assertNotIn("compact_began_at", self.state().get("handoff", {}).get(ME, {}))

        # OSError from bounded -> exit 2
        gate = self.make_gate("pass_gate", 0)
        self.set_gate(gate)
        with mock.patch.object(cachewarmer, "bounded", side_effect=OSError("cannot exec")):
            code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 2, out)
        self.assertNotIn("compact_began_at", self.state().get("handoff", {}).get(ME, {}))

    def test_without_a_gate_it_goes_on(self):
        self.at(390_000, cwd=str(self.make_project("docs/HANDOFF.md")))
        for state in ({}, {"settings": {"compact_gate": None}}, {"settings": {"compact_gate": ""}}, {"settings": {"compact_gate": []}}):
            with self.subTest(state=state):
                self.save(**state)
                code, out = self.run_main("compact", "begin")
                self.assertEqual((code, len(out.splitlines()), out.startswith("compact.run(")), (0, 1, True), out)
                self.assertNotIn("read ", out)                 # `read_again` is not set
                self.assertIn("compact_began_at", self.state()["handoff"][ME])

    def test_read_again_names_the_files_of_its_list_that_are_there_in_its_order(self):
        self.at(385_000, cwd=str(self.make_project("docs/NOTES.md", "TASKS.md", "a.md")))
        for names, said in ((["AGENTS.md", "docs/NOTES.md"], "; read docs/NOTES.md."), (["docs/NOTES.md", "a.md"], "; read docs/NOTES.md, a.md."),
                            (["docs/TASKS.md"], None), ("a.md", None), (["a.md", 5], None), (None, None), ({"a.md": 1}, None)):
            with self.subTest(names=names):
                self.save(settings={"read_again": names})
                code, out = self.run_main("compact", "begin")
                self.assertEqual((code, "read " in out), (0, bool(said)), out)
                self.assertIn(said or "compact.run(", out)

    def test_a_path_with_two_spaces_in_a_row_stays_as_it_is(self):
        project = self.make_project("my  notes.md", "my  goal.md")
        folder = project.rename(self.folder / "my  project")
        self.goal_file = folder / "my  goal.md"
        self.goal_file.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.at(385_000, cwd=str(folder))
        self.save(settings={"read_again": ["my  notes.md"]})
        self.goal()
        self.ran("wait", "--file", str(folder / "my  end.txt"))
        out = self.ran("compact", "begin")
        for said in (f"folder {folder.as_posix()};", "read my  notes.md;", f"goal {self.goal_file.as_posix()};",
                     f"file={folder.as_posix()}/my  end.txt"):
            self.assertIn(said, out)

    def test_a_gate_over_the_limit_says_how_long_and_to_run_again_exits_2_and_leaves_state_clean(self):
        self.assertEqual(cachewarmer.COMPACT_GATE_TIMEOUT, 120)
        project = self.make_project("docs/HANDOFF.md")
        gate = self.folder / "slow_gate.py"
        gate.write_text("import time\ntime.sleep(20)\n", encoding="utf-8")
        self.at(385_000, cwd=str(project))
        self.set_gate(gate)

        with mock.patch.object(cachewarmer, "COMPACT_GATE_TIMEOUT", 1):
            code, out = self.run_main("compact", "begin")
        self.assertEqual((code, out.strip()),
                         (2, "Not begun: the gate script ran over 1 seconds. Run this command again."))
        self.assertNotIn("compact_began_at", self.state().get("handoff", {}).get(ME, {}))

    def test_gate_runs_in_session_folder(self):
        project = self.make_project("docs/HANDOFF.md")
        gate = self.make_gate("cwd_gate", 1, check_cwd=True)
        self.at(385_000, cwd=str(project))
        self.set_gate(gate)

        code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 3, out)
        self.assertIn(str(project.resolve()), out)

    def test_under_size_without_the_owners_word_reuses_not_begun_then_passes_after_the_owner_types(self):
        project = self.make_project("docs/HANDOFF.md")
        gate = self.make_gate("pass_gate", 0)
        row = self.session(50_000, start=40_000, cwd=str(project))
        self.sessions(row)
        self.set_gate(gate)

        code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 3, out)
        self.assertIn("Not begun", out)
        self.assertNotIn("compact_began_at", self.state().get("handoff", {}).get(ME, {}))
        self.assertIn("begin_held", self.state()["handoff"][ME])

        # Eve types into the session -> next compact begin runs the gate and succeeds
        entry = {"type": "message", "timestamp": test_handoff.ago(-1),
                 "message": {"role": "user", "content": [{"type": "text", "text": "compact now please"}]}}
        with Path(row["sessionFile"]).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
        code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 0, out)
        self.assertIn("compact.run(", out)
        self.assertIn("compact_began_at", self.state()["handoff"][ME])
        self.assertNotIn("begin_held", self.state()["handoff"][ME])

    def told_and_compacted(self, told, compacted):
        """A session of 60k now, told its size and compacted those many minutes ago, whose gate passes."""
        self.at(385_000)
        self.set_gate(self.make_gate("pass_gate", 0))
        self.edit(lambda state: state.setdefault("handoff", {}).update({ME: {
            field: test_handoff.ago(told) for _, _, field in cachewarmer.HANDOFF_LEVELS}}))
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "compaction", "timestamp": test_handoff.ago(compacted)}) + "\n"
                         + test_short.reply(6, test_short.LONG, write=1000, read=60_000 - 1002) + "\n")

    def test_a_size_said_before_the_last_compaction_does_not_lift_the_guard(self):
        self.told_and_compacted(told=60, compacted=20)
        for _ in range(2):                                   # asked again, it is held again
            code, out = self.run_main("compact", "begin")
            self.assertEqual((code, out[:22]), (3, "Not begun. CacheWarmer"), out)
            self.assertNotIn("compact.run(", out)
        entry = self.state()["handoff"][ME]
        self.assertNotIn("compact_began_at", entry)
        self.assertIn("told_at", entry)                      # what was said stays noted

    def test_a_size_said_after_the_last_compaction_lifts_it_as_before(self):
        self.told_and_compacted(told=10, compacted=20)
        code, out = self.run_main("compact", "begin")
        self.assertEqual((code, out[:12]), (0, "compact.run("), out)
        self.assertIn("compact_began_at", self.state()["handoff"][ME])

    def test_a_size_signal_that_arrives_after_the_compaction_does_not_lift_it(self):
        self.told_and_compacted(told=21, compacted=20)
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "custom_message", "customType": "agent_message", "timestamp": test_handoff.ago(5),
                                     "details": {"message": cachewarmer.handoff_words({}, "plan", 205_000, cachewarmer.local_now())}}) + "\n")
        code, out = self.run_main("compact", "begin")
        self.assertEqual(code, 3, out)
        self.assertTrue(out.startswith("Not begun. CacheWarmer: at 60k a compaction costs more than it saves."), out)

    def typed(self, text, minutes_ago=-1):
        """Eve types this into the session."""
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "message", "timestamp": test_handoff.ago(minutes_ago), "message": {
                "role": "user", "content": [{"type": "text", "text": text}]}}) + "\n")

    def test_a_held_one_is_logged_under_its_own_name(self):
        """It was logged as `handoff begin` before."""
        self.at(50_000)
        self.assertEqual(self.run_main("compact", "begin")[0], 3)
        self.assertIn("change: compact begin quiet held back", self.log())
        self.assertNotIn("handoff begin", self.log())

    def test_begun_after_a_hold_it_prints_its_line_again_until_a_compaction(self):
        self.at(50_000)
        self.set_gate(self.make_gate("pass_gate", 0))
        self.assertEqual(self.run_main("compact", "begin")[0], 3)
        self.typed("yes, compact")
        for _ in range(3):
            code, out = self.run_main("compact", "begin")
            self.assertEqual((code, out[:12]), (0, "compact.run("), out)
            self.assertNotIn("begin_held", self.state()["handoff"][ME])
        self.assertEqual(self.log().count("held back"), 1)

    def test_nothing_noted_before_the_last_compaction_lifts_the_guard(self):
        for noted in ("compact_began_at", "begin_held", "began_at"):
            with self.subTest(noted=noted):
                (self.home / "state.json").unlink(missing_ok=True)
                self.told_and_compacted(told=60, compacted=20)
                self.edit(lambda state: state["handoff"].update({ME: {noted: test_handoff.ago(40)}}))
                self.typed("yes, compact", 5 if noted == "begin_held" else 30)
                for _ in range(2):
                    code, out = self.run_main("compact", "begin")
                    self.assertEqual((code, out[:22]), (3, "Not begun. CacheWarmer"), out)
                self.typed("yes, compact this too")              # his answer to this one counts
                self.assertEqual(self.run_main("compact", "begin")[0], 0)

    def test_refused_for_another_session(self):
        project = self.make_project("docs/HANDOFF.md")
        gate = self.make_gate("pass_gate", 0)
        self.sessions(self.session(385_000, cwd=str(project)), self.session(100_000, name="next"))
        self.set_gate(gate)
        code, out = self.run_main("compact", "begin", "--id", ME, own=NEXT)
        self.assertEqual(code, 1, out)
        self.assertIn("only the session itself or Eve may", out)
        self.assertNotIn("compact_began_at", self.state().get("handoff", {}).get(ME, {}))

    def test_compact_began_at_is_in_handoff_fields(self):
        all_fields = [f for group in cachewarmer.HANDOFF_FIELDS.values() for f in group]
        self.assertIn("compact_began_at", all_fields)
        self.assertEqual(len(all_fields), len(set(all_fields)))


class CheckCase(CompactCase):
    """The setting `compact_check` names a stand-in that finds two facts."""
    FACTS = ["Eve asked for a blue button.", "The caf\u00e9 is owed an answer, \u4eca\u65e5."]
    BEGIN, CHECKED = ("compact", "begin"), ("compact", "begin", "--checked")

    def setUp(self):
        super().setUp()
        self.project = self.make_project("docs/HANDOFF.md")
        self.at(385_000, cwd=str(self.project))
        self.set_gate(self.make_gate("pass_gate", 0))
        self.answers({"facts": self.FACTS, "usd": 0.21})

    def answers(self, out, code=0, err="", sleep=0, more=()):
        """The setting names a check that notes how it was started and answers this."""
        script = self.folder / "check.py"
        script.write_text("import sys, time\n"
                          f"open({str(self.folder / 'started.txt')!r}, 'a', encoding='utf-8').write(ascii(sys.argv[1:]) + '\\n')\n"
                          f"time.sleep({sleep})\nprint({err!r}, file=sys.stderr)\n"
                          f"print({(out if isinstance(out, str) else json.dumps(out))!r})\nsys.exit({code})\n", encoding="utf-8")
        self.setting([str(script), *more] if more else str(script))

    def setting(self, value):
        self.put(settings={**self.state()["settings"], "compact_check": value})

    def started(self):
        path = self.folder / "started.txt"
        return [ast.literal_eval(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def entry(self):
        return self.state().get("handoff", {}).get(ME, {})

    def compacted(self, minutes):
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "compaction", "timestamp": test_handoff.ago(minutes)}) + "\n"
                         + test_short.reply(minutes, test_short.LONG, write=1000, read=60_000 - 1002) + "\n"
                         + test_short.reply(0, test_short.LONG, write=1000, read=385_000 - 1002) + "\n")

    def begins(self, *words):
        code, out = self.run_main(*(words or self.BEGIN))
        self.assertEqual((code, out.count("compact.run(")), (0, 1), out)
        self.assertIn("compact_began_at", self.entry())
        return out

    def holds(self, *words):
        code, out = self.run_main(*(words or self.BEGIN))
        self.assertEqual((code, out[:9], out.count("compact.run(")), (3, "Not begun", 0), out)
        self.assertNotIn("compact_began_at", self.entry())
        return out


class LostFacts(CheckCase):
    """The setting `compact_check`: `compact begin` holds until what no record holds is written down."""

    def test_it_lists_the_facts_and_holds_and_checked_prints_the_line_without_a_second_check(self):
        out = self.holds()
        for fact in self.FACTS:
            self.assertIn(f"\n- {fact}\n", out)
        self.assertIn(f"`python {cachewarmer.program_path(True)} compact begin --checked`", out)
        self.assertEqual([one["usd"] for one in self.entry()["compact_checks"]], [0.21])
        self.assertTrue(self.begins(*self.CHECKED).startswith("compact.run("))
        self.assertEqual(len(self.started()), 1)
        self.assertEqual(len(self.entry()["compact_checks"]), 1)            # kept for the day file
        for words in (*self.FACTS, "blue button", "blue"):
            self.assertNotIn(words, self.log())
            self.assertNotIn(words, json.dumps(self.state(), ensure_ascii=False))

    def test_not_set_or_empty_nothing_is_checked_and_the_answer_is_the_line_alone(self):
        for value in (None, "", []):
            self.setting(value)
            self.assertTrue(self.begins().startswith("compact.run("))
        self.assertEqual((self.started(), "compact_checks" in self.entry()), ([], False))

    def test_a_yes_of_the_owner_lets_checked_through_the_size_guard_too(self):
        self.sessions(self.session(60_000, start=50_000, cwd=str(self.project)))
        self.assertIn("at 60k a compaction costs more than it saves.", self.holds())
        self.assertEqual(self.started(), [])
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "message", "timestamp": test_handoff.ago(-1), "message": {
                "role": "user", "content": [{"type": "text", "text": "yes, compact"}]}}) + "\n")
        held = self.entry()["begin_held"]
        self.assertIn(self.FACTS[0], self.holds())
        self.assertEqual(self.entry()["begin_held"], held)
        self.begins(*self.CHECKED)
        self.assertNotIn("begin_held", self.entry())

    def test_nothing_missing_prints_the_line_at_once(self):
        self.answers({"facts": [], "usd": 0.1})
        self.assertTrue(self.begins().startswith("compact.run("))
        self.assertEqual([one["usd"] for one in self.entry()["compact_checks"]], [0.1])

    def test_dollars_that_are_not_known_are_kept_as_none(self):
        for more in ({"usd": None}, {}, {"usd": "0.2"}, {"usd": True}, {"usd": float("nan")}, {"usd": -1}):
            self.answers({"facts": ["a"], **more})
            self.holds()
        self.assertEqual([one["usd"] for one in self.entry()["compact_checks"]], [None] * 6)
        self.assertEqual(self.run_main("check", own=None)[0], 0)
        self.assertEqual(len(self.entry()["compact_checks"]), 6)

    def test_a_check_that_does_not_work_says_so_in_one_line_and_the_gate_alone_decides(self):
        def one_line(why):
            first, second = self.begins().splitlines()
            self.assertTrue(first.startswith("The check for lost facts did not work ("), first)
            self.assertIn(why, first)
            self.assertTrue(second.startswith("compact.run("), second)
            self.assertNotIn("compact_checks", self.entry())
        self.answers("", 1, err="warning: x\ncompact_check failed: ValueError: no such folder")
        one_line("exit 1, compact_check failed: ValueError: no such folder")
        for out in ("no json", "", "[]", "null", "{}", {"facts": "a"}, {"facts": [""]}, {"facts": [5]}):
            self.answers(out)
            one_line("its answer does not read")
        for gone in (str(self.folder / "gone.py"), [str(self.folder / "gone.py"), "--model", "x"], [str(self.folder / "gone.exe")]):
            self.setting(gone)
            one_line("gone" if gone[-1][-1] != "e" else "")
        self.setting({"path": "x"})
        one_line("compact_check must be a path or command list")
        self.answers({"facts": self.FACTS, "usd": 0.21}, sleep=20)
        with mock.patch.object(cachewarmer, "COMPACT_CHECK_TIMEOUT", 1):
            one_line("it ran over 1 seconds")
        self.assertEqual(cachewarmer.COMPACT_CHECK_TIMEOUT, 300)

    def test_a_check_that_does_not_work_and_no_gate_says_that_nothing_was_checked(self):
        why = "The check for lost facts did not work (exit 1, no such folder): "
        self.answers("", 1, err="no such folder")
        self.assertEqual(self.begins().splitlines()[0], why + "the audit gate alone decided.")
        for gate in (None, "", []):
            self.put(settings={**self.state()["settings"], "compact_gate": gate})
            self.assertEqual(self.begins().splitlines()[0], why + "nothing was checked, as no audit gate is set.")
        self.answers({"facts": self.FACTS, "usd": 0.21})
        self.put(handoff={})
        self.holds()
        self.begins(*self.CHECKED)

    def test_a_path_in_that_line_stays_as_it_is(self):
        gone = self.folder / "my  check.py"
        self.setting(str(gone))
        self.assertIn(f"(check script not found: {gone})", self.begins())
        self.answers("", 1, err="a warning\nno such folder: my  project")
        self.assertIn("(exit 1, no such folder: my  project)", self.begins())

    def test_the_script_itself_without_the_setting_records_says_which_is_missing(self):
        self.put(settings={"compact_check": str(ROOT / "compact_check.py")})
        with mock.patch.dict(os.environ, {"CACHEWARMER_HOME": str(self.home)}):
            first = self.begins().splitlines()[0]
        self.assertIn("the setting `records` is missing", first)
        self.assertTrue(first.endswith(": nothing was checked, as no audit gate is set."), first)

    def test_an_answer_nested_too_deep_or_any_other_failure_ends_nothing(self):
        for out in ('{"facts":' + "[" * 20_000, '{"facts": [], "usd":' + "[" * 20_000):
            self.answers(out)
            first, second = self.begins().splitlines()
            self.assertIn("its answer does not read", first)
        with mock.patch.object(cachewarmer, "lost_facts", side_effect=RuntimeError("odd")):
            self.assertIn("did not work (odd)", self.begins())

    def test_every_letter_of_a_fact_is_printed_where_the_output_is_not_utf_8(self):
        """A real process: Python on Windows gives a pipe cp1252."""
        fact = "Eve said: \u4eca\u65e5 blue \u2192 \u201cok\u201d \u22655 \U0001f600, caf\u00e9"
        self.answers({"facts": [fact], "usd": 0.2})
        scratch.tools_on(self.home, **self.state())
        env = {**os.environ, "CACHEWARMER_HOME": str(self.home), "CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py"),
               "FAKE_DIR": str(self.folder), "RLM_SESSION_ID": ME, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
        done = subprocess.run([sys.executable, str(ROOT / "cachewarmer.py"), *self.BEGIN], env=env, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 3, done.stderr)
        self.assertIn(f"- {fact}", done.stdout.decode("utf-8").splitlines())

    def test_the_facts_are_printed_when_the_state_cannot_be_written(self):
        with mock.patch.object(cachewarmer, "_update", side_effect=PermissionError(13, "Permission denied")):
            out = self.holds()
        for fact in self.FACTS:
            self.assertIn(f"\n- {fact}\n", out)
        self.assertIn(f"run `python {cachewarmer.program_path(True)} compact begin`, which checks once more", out)
        self.assertNotIn("--checked", out)                      # it would be refused: no note of a check

    def test_the_command_it_answers_works_for_whoever_ran_it(self):
        """Eve in a terminal, and another lead that carries his word."""
        self.sessions(self.session(385_000, cwd=str(self.project)),
                      self.session(50_000, name="next", cwd=str(self.project)))
        word = 'compact it, "quiet" isn\'t $HOME small'
        with (self.folder / "next.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "message", "timestamp": test_handoff.ago(1), "message": {
                "role": "user", "content": [{"type": "text", "text": word}]}}) + "\n")
        for own, words in ((None, ()), (NEXT, ("--words", word))):
            with self.subTest(own=own):
                self.put(handoff={})
                told = lambda out: shlex.split(re.search(r"run `(.*)` and do", out, re.IGNORECASE)[1])[2:]     # noqa: E731
                code, out = self.run_main(*self.CHECKED, "--id", ME, "--by", "Eve", *words, own=own)
                self.assertEqual(code, 3, out)
                self.assertNotIn("--checked", told(out))
                code, out = self.run_main(*told(out), own=own)
                self.assertEqual((code, self.FACTS[0] in out), (3, True), out)
                self.assertIn("--checked", told(out))
                code, out = self.run_main(*told(out), own=own)
                self.assertEqual((code, out.count("compact.run(")), (0, 1), out)

    def test_what_it_prints_on_stderr_is_no_part_of_its_answer(self):
        self.answers({"facts": self.FACTS, "usd": 0.21}, err="a warning")
        self.assertNotIn("a warning", self.holds())

    def test_the_gate_goes_first_and_a_failed_one_leaves_the_check_valid(self):
        self.set_gate(self.make_gate("fail_gate", 1, out="audit incomplete"))
        self.assertEqual(self.holds().strip(), "Not begun.\naudit incomplete")
        self.assertEqual((self.started(), self.entry()), ([], {}))
        self.set_gate(self.folder / "pass_gate.py")
        self.holds()
        self.set_gate(self.folder / "fail_gate.py")
        self.assertIn("audit incomplete", self.holds(*self.CHECKED))
        self.set_gate(self.folder / "pass_gate.py")
        self.begins(*self.CHECKED)
        self.assertEqual(len(self.started()), 1)

    def test_checked_is_refused_without_a_check_of_the_last_hour_since_the_last_compaction(self):
        note = lambda minutes: {"compact_checks": [{"at": test_handoff.ago(minutes), "usd": 0.2}]}      # noqa: E731
        for what, handoff in (("none", {}), ("61 minutes ago", {ME: note(61)}), ("another session", {NEXT: note(5)}),
                              ("before a compaction", {ME: note(20)})):
            with self.subTest(what=what):
                self.put(handoff=handoff)
                if what == "before a compaction":
                    self.begins(*self.CHECKED)
                    self.put(handoff=handoff)
                    self.compacted(10)
                out = self.holds(*self.CHECKED)
                self.assertIn(f"`python {cachewarmer.program_path(True)} compact begin`", out)
                self.assertEqual(self.started(), [])
        self.put(handoff={ME: {"compact_checks": [*note(20)["compact_checks"], *note(5)["compact_checks"]]}})
        self.begins(*self.CHECKED)

    def test_it_is_given_the_log_and_the_folder_and_what_the_setting_adds(self):
        self.answers({"facts": [], "usd": 0.1}, more=("--model", "x"))
        self.begins()
        self.assertEqual(self.started(), [["--model", "x", "--log", str(self.folder / "quiet.jsonl"), "--folder", str(self.project)]])

    def test_the_minute_and_the_15_minute_check_never_start_it_and_what_comes_after_keeps_its_note(self):
        self.holds()
        kept = self.entry()["compact_checks"]
        [text] = self.tick()                                     # the size signal
        self.assertIn("CacheWarmer: compact signal", text)
        self.tick(short=False)
        self.ran("handoff", "begin", "--id", ME, "--by", "Eve", own=None)
        self.assertLessEqual({"told_at", "began_at"}, set(self.entry()))
        self.assertEqual((self.entry()["compact_checks"], len(self.started())), (kept, 1))
        self.assertNotIn("does not read", self.log())

    def test_a_note_alone_is_forgotten_7_days_after_its_session_and_a_bad_one_ends_no_check(self):
        good = [{"at": test_handoff.ago(9), "usd": None}, {"at": test_handoff.ago(8), "usd": 1}]
        self.sessions(self.session(50_000, name="next"))
        self.put(handoff={ME: {"compact_checks": good}})
        self.assertEqual(self.run_main("check", own=None)[0], 0)
        self.assertEqual(self.entry(), {"compact_checks": good})
        later = cachewarmer.local_now() + timedelta(days=8)
        with mock.patch.object(cachewarmer, "local_now", lambda: later):
            self.assertEqual(self.run_main("check", own=None)[0], 0)
        self.assertNotIn(ME, self.state()["handoff"])
        for junk in ("x", [], [5], [{}], {"at": 1}, [{"at": "soon", "usd": 1}], [{"at": test_handoff.ago(9)}],
                     [{"at": test_handoff.ago(9), "usd": "1"}]):
            self.put(handoff={ME: {"compact_checks": junk}})
            self.assertEqual(self.run_main("check", own=None)[0], 0, junk)
            self.assertNotIn(ME, cachewarmer.load_state()["handoff"])

    def test_a_session_with_only_a_check_has_nothing_to_hand_over(self):
        self.sessions(self.session(385_000, cwd=str(self.project)), self.session(50_000, name="next", cwd=str(self.project)))
        note = {"compact_checks": [{"at": test_handoff.ago(9), "usd": 0.2}]}
        for entry in ({}, {"begin_held": test_handoff.ago(5)}, note, {**note, "begin_held": test_handoff.ago(5)}):
            self.put(handoff={ME: entry})
            code, out = self.run_main("handover", ME, NEXT, "--by", "Eve", own=None)
            self.assertEqual(code, 1, out)
            self.assertIn("the old session has nothing to hand over", out)
        self.put(handoff={ME: {**note, "told_at": test_handoff.ago(5)}})
        self.assertEqual(self.run_main("handover", ME, NEXT, "--by", "Eve", own=None)[0], 0)
        self.assertNotIn("compact_checks", json.dumps(self.state()["registered"]))

    def test_the_script_beside_the_program_is_what_the_setting_names(self):
        """compact_check.py itself, with an answer in the form prime-agent prints."""
        stand_in = self.folder / "stand_in.py"
        stand_in.write_text(f"import sys\nsys.stdout.buffer.write(open({str(ROOT / 'tests/logs/check_answer.jsonl')!r}, 'rb').read())\n",
                            encoding="utf-8")
        self.setting([str(ROOT / "compact_check.py"), "--model", "anthropic/claude-sonnet-5-6"])
        self.put(settings={**self.state()["settings"], "records": ["docs/HANDOFF.md"]})
        self.sessions({**self.session(385_000, cwd=str(self.project)),
                       "sessionFile": str(ROOT / "tests/logs/compaction_aaaa1111.jsonl")})
        self.put(handoff={ME: {"told_at": cachewarmer.local_now().isoformat()}})
        real = cachewarmer.bounded

        def with_stand_in(command, *more):
            with mock.patch.dict(os.environ, {"CACHEWARMER_PRIME": str(stand_in), "CACHEWARMER_HOME": str(self.home)}):
                return real(command, *more)
        with mock.patch.object(cachewarmer, "bounded", with_stand_in):
            out = self.holds()
        self.assertEqual(out.count("\n- "), 4, out)
        self.assertGreater(self.entry()["compact_checks"][0]["usd"], 0)


class TheWholeWay(CheckCase):
    """A busy lead from the first size to the day's file, as it meets it."""

    def test_told_when_its_turn_ends_checked_compacted_told_again_and_measured(self):
        (self.home / "state").mkdir(parents=True, exist_ok=True)
        (self.home / "state/since.json").write_text(json.dumps({"date": "2020-01-01"}), encoding="utf-8")
        self.put(settings={**self.state()["settings"], "context_plan": 200_000})
        self.at(205_000, minutes=0, activity="working", cwd=str(self.project))
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.assertEqual(self.tick(), [])
        self.at(207_000, minutes=0, cwd=str(self.project))
        [signal] = self.tick()
        self.assertTrue(signal.startswith("CacheWarmer: compact signal\nYour context is 207k"), signal)
        self.assertEqual((self.tick(), self.tick(short=False)), ([], []))                       # once, and no ping
        self.assertEqual(self.sent()[0][:2], ["send", "--follow-up"])

        out = self.holds()
        for fact in self.FACTS:
            self.assertIn(f"\n- {fact}\n", out)
        self.begins(*self.CHECKED)
        self.assertEqual(len(self.started()), 1)

        at, key = cachewarmer.local_now(), "sk-ant-" + "api03-" + "aB3dE6gH9k" * 4
        typed = {"role": "user", "content": [{"type": "text", "text": f"the blue button? use {key} there"}]}
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "compaction", "timestamp": at.isoformat(), "tokensBefore": 205_000, "usage": {
                "input": 2, "output": 9, "cost": {"total": 1.0}}}) + "\n" + test_short.reply(0, test_short.LONG, read=40_000) + "\n")
        [words] = self.tick()
        self.assertTrue(words.startswith(cachewarmer.compacted_text(FILES)), words)
        self.assertEqual((self.sent()[-1][:2], self.tick()), (["send", "--follow-up"], []))
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "message", "timestamp": (at + timedelta(seconds=9)).isoformat(), "message": typed}) + "\n")

        with mock.patch.object(cachewarmer, "local_now", lambda: at + timedelta(days=1)):
            self.tick(short=False)
        [row] = json.loads((self.home / f"daily/{at.date()}.json").read_text(encoding="utf-8"))["leads"][0]["compactions"]
        self.assertEqual((row["check"], row["usd"], row["unbegun"]), ({"usd": 0.21}, 1.21, False))
        self.assertEqual(row["asked_after"], ["the blue button? use *** there"])
        for name in ("cachewarmer.log", "state.json", "state/offsets.json", "state/current.json"):
            self.assertNotIn("blue button", (self.home / name).read_text(encoding="utf-8"), name)
        self.assertNotIn("0.21", self.log())


class TwoBegins(CompactCase):
    """Two begun compactions before one check measured either: the state holds one time of each kind."""

    def test_each_has_its_own_begin_and_its_own_signal(self):
        now = cachewarmer.local_now().replace(hour=12, minute=0, second=0, microsecond=0)
        at = lambda minutes: now + timedelta(minutes=minutes)        # noqa: E731
        path = self.folder / "quiet.jsonl"

        def clock(minutes):
            return mock.patch.object(cachewarmer, "local_now", lambda: at(minutes))

        def logged(kind, minutes, **more):
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"type": kind, "timestamp": at(minutes).isoformat(), **more}) + "\n")

        def reply(minutes, usd, text=""):
            logged("message", minutes, message={
                "role": "assistant", "provider": "anthropic", "timestamp": int(at(minutes).timestamp() * 1000),
                "content": [{"type": "text", "text": text}] if text else [{"type": "toolCall", "name": "bash"}],
                "usage": {"input": 2, "cacheRead": 384_000, "cacheWrite": 1000, "output": 9, "cost": {"total": usd}}})

        self.at(385_000, cwd=str(self.make_project("docs/HANDOFF.md")))
        self.set_gate(self.make_gate("pass_gate", 0))
        path.write_text("", encoding="utf-8")
        logged("session", -9)
        for start in (0, 20):
            reply(start, 4.0, "built")                                  # before the signal: no part of the audit
            with clock(start + 1):
                session = {"sessionId": ME, "id": "active-quiet", "name": "quiet", "file": str(path)}
                self.assertIsNone(cachewarmer.deliver(session, "", [("told_at", "signal", at(start + 1).isoformat())]))
            reply(start + 2, 0.5)
            with clock(start + 3):
                self.ran("compact", "begin")
            reply(start + 4, 0.25, "compacting")
            logged("compaction", start + 5, tokensBefore=385_000, usage={"input": 2, "output": 9, "cost": {"total": 1.0}})
            reply(start + 6, 0.125, "read")
        with clock(40):
            cachewarmer.check()
            data = cachewarmer.day_data(now.date().isoformat(), cachewarmer.load_kept("state/offsets.json"), cachewarmer.load_state())
        rows = data["leads"][0]["compactions"]
        self.assertEqual([(row["unbegun"], row["began_at"], row["audit"]["from"], row["audit"]["usd"]) for row in rows],
                         [(False, at(3).isoformat(), "told_at", 0.75), (False, at(23).isoformat(), "told_at", 0.75)])
        self.assertNotIn("does not read", self.log())

    def test_a_lead_that_kept_one_and_stopped_ends_no_check_and_is_forgotten_after_7_days(self):
        """Each way the list is written: a second begin, a signal or a cold answer said again after a begin."""
        def signal():
            session = {"sessionId": ME, "id": "active-quiet", "name": "quiet", "file": str(self.folder / "quiet.jsonl")}
            self.edit(lambda state: state["handoff"][ME].update(told_at=test_handoff.ago(9)))
            with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:       # said again: a new stretch
                handle.write(json.dumps({"type": "compaction", "timestamp": test_handoff.ago(4)}) + "\n")
            cachewarmer.deliver(session, "", [("told_at", "signal", cachewarmer.local_now().isoformat())])

        def cold():
            cachewarmer.note_cold(ME, "wait", test_handoff.ago(9))
            cachewarmer.note_cold(ME, "wait")

        for again in (lambda: self.ran("compact", "begin"), signal, cold):
            (self.home / "state.json").unlink(missing_ok=True)
            self.at(385_000, cwd=str(self.make_project("docs/HANDOFF.md")))
            self.set_gate(self.make_gate("pass_gate", 0))
            self.ran("compact", "begin")
            self.edit(lambda state: state["handoff"][ME].update(compact_began_at=test_handoff.ago(8)))
            again()
            self.assertIn("compact_begins", self.state()["handoff"][ME])
            self.sessions(self.session(50_000, name="next"))                   # it was closed; another lead runs
            (self.home / "state/current.json").unlink(missing_ok=True)
            for words in (("check",), ("check", "--short")):
                code, out = self.run_main(*words, own=None)
                self.assertEqual(code, 0, out)
            current = json.loads((self.home / "state/current.json").read_text(encoding="utf-8"))
            self.assertEqual([lead["name"] for lead in current["leads"]], ["next"])
            self.assertIn("compact_begins", self.state()["handoff"][ME])        # not gone for 7 days yet
            later = cachewarmer.local_now() + timedelta(days=8)
            with mock.patch.object(cachewarmer, "local_now", lambda: later):
                self.assertEqual(self.run_main("check", own=None)[0], 0)
            self.assertNotIn(ME, self.state()["handoff"])

    def test_what_is_kept_goes_after_7_days_and_what_does_not_read_is_dropped(self):
        old, new = test_handoff.ago(8 * 24 * 60), test_handoff.ago(5)
        self.put(handoff={ME: {"compact_began_at": new, "compact_begins": [{"compact_began_at": old}]}})
        entry = cachewarmer.load_state()["handoff"][ME]
        self.assertEqual(cachewarmer.keep_begun(entry), {"compact_begins": [{"compact_began_at": new}]})
        for junk in ("x", [5], [{}], [{"compact_began_at": "soon"}]):
            self.put(handoff={ME: {"compact_began_at": new, "compact_begins": junk}})
            self.assertEqual(cachewarmer.load_state()["handoff"][ME], {"compact_began_at": new})

    def test_the_begins_of_a_stopped_lead_without_a_newest_that_reads_end_no_check(self):
        kept = {"compact_begins": [{"compact_began_at": test_handoff.ago(9)}]}
        for entry in ({**kept, "compact_began_at": "soon"}, {**kept, "compact_began_at": None}, kept):
            (self.home / "state.json").unlink(missing_ok=True)
            (self.home / "state/current.json").unlink(missing_ok=True)
            self.put(handoff={ME: entry})
            self.sessions(self.session(50_000, name="next"))
            code, out = self.run_main("check", own=None)
            self.assertEqual(code, 0, out)
            current = json.loads((self.home / "state/current.json").read_text(encoding="utf-8"))
            self.assertEqual([lead["name"] for lead in current["leads"]], ["next"])
            self.assertNotIn(ME, self.state().get("handoff", {}))


class AfterCompaction(CompactCase):
    SAID = "CacheWarmer: you were compacted: read docs/HANDOFF.md and your open tasks again."

    def lead(self, **more):
        """A registered lead with a goal and a wait, quiet for 6 minutes."""
        self.at(385_000, cwd=str(self.make_project("docs/HANDOFF.md")), **more)
        self.set_gate(self.make_gate("pass_gate", 0))
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.goal()
        self.ran("wait", "--until", "2099-01-01T12:00:00+08:00", "--for", "nightly build")

    def compacted(self, minutes, context=40_000, **more):
        """The log goes on: a compaction that many minutes ago, and (`context`) a reply after it."""
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "compaction", "timestamp": test_handoff.ago(minutes),
                                     "summary": "what was done", "tokensBefore": 385_000, **more}) + "\n")
            if context:
                handle.write(test_short.reply(min(minutes, 6), test_short.LONG, write=1000, read=context - 1002) + "\n")

    def begun(self, minutes):
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(compact_began_at=test_handoff.ago(minutes)))

    def kept(self):
        state = self.state()
        return {kind: state[kind] for kind in ("registered", "waits", "goals", "off", "owner_set", "parked", "changes")}

    def test_told_once_after_compact_begin_and_nothing_else_of_it_changes(self):
        self.lead()
        self.ran("compact", "begin")
        self.begun(8)
        before = self.kept()
        self.compacted(7)
        self.assertEqual(self.tick(), [self.SAID])
        self.assertEqual((self.tick(), self.tick(short=False)), ([], []))
        self.assertEqual(self.kept(), before)
        self.assertNotIn("not done", self.log())

    def test_one_not_begun_is_told_too_and_each_later_one_again(self):
        self.lead()
        self.compacted(30)
        self.assertEqual(self.tick(), [self.SAID])
        self.compacted(7)
        self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))

    def test_a_lead_that_was_told_every_size_is_told_it_too(self):
        self.lead()
        self.edit(lambda state: state["handoff"].update({ME: {"top_at": test_handoff.ago(60)}}))
        self.compacted(7)
        self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))

    def test_it_goes_alone_where_a_ping_was_due_and_rides_on_a_wake_before_what_that_says(self):
        self.at(385_000, minutes=55)
        self.put(settings=FILES)
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "compaction", "timestamp": test_handoff.ago(55)}) + "\n")
        self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))      # the compaction took the cache: no ping
        self.at(385_000, minutes=2)
        self.compacted(2)
        self.ran("wait", "--until", cachewarmer.local_now().isoformat(), "--for", "the job")
        [text] = self.tick()
        self.assertTrue(text.startswith(f"{self.SAID} CacheWarmer: "), text)
        self.assertIn("; continue.", text)

    def test_to_one_that_stands_still_at_once_to_none_at_work_and_not_into_a_cold_cache_until_it_runs(self):
        for context in (None, 40_000):                       # it stands still after it; it went on by itself
            (self.home / "state.json").unlink(missing_ok=True)
            self.lead(activity="working", minutes=0)
            self.compacted(0, context=context)
            self.assertEqual((self.tick(), self.tick()), ([], []))
            row = json.loads((self.folder / "sessions.json").read_text(encoding="utf-8"))["sessions"][0]
            self.sessions({**row, "activity": "idle"})
            self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))      # and no size signal, though it was at 385k
        (self.home / "state.json").unlink()
        self.lead()
        self.at(385_000, minutes=90)
        self.compacted(90, context=None)
        self.assertEqual(self.tick(), [])
        self.at(385_000)
        self.compacted(90)
        self.assertEqual(self.tick(), [self.SAID])

    def much(self, minutes, size=5 * 1024 * 1024):
        """More tool results than the tail of a log that is read, that many minutes ago, and a reply after them."""
        result = json.dumps({"type": "message", "timestamp": test_handoff.ago(minutes), "message": {
            "role": "toolResult", "content": [{"type": "text", "text": 'a "compaction" ' * 6000}]}}) + "\n"
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(result * (size // len(result) + 1))
            handle.write(test_short.reply(minutes, test_short.LONG, write=1000, read=90_000) + "\n")

    def test_a_compaction_with_more_than_the_tail_written_after_it_is_seen(self):
        for begun in (True, False):
            with self.subTest(begun=begun):
                (self.home / "state.json").unlink(missing_ok=True)
                self.lead(activity="working")
                if begun:
                    self.begun(70)
                self.compacted(65, context=None)
                self.much(6)                                 # still at work: told when that turn has ended
                self.assertEqual(self.tick(), [])
                row = json.loads((self.folder / "sessions.json").read_text(encoding="utf-8"))["sessions"][0]
                self.sessions({**row, "activity": "idle"})
                self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))
                self.assertNotIn("not done", self.log())

    def test_a_size_signal_due_with_it_keeps_its_first_line_and_both_are_said_once(self):
        self.lead()
        self.edit(lambda state: state["handoff"].update({ME: {"told_at": test_handoff.ago(60)}}))
        self.compacted(30, context=385_000)                  # it grew to the size again before it was next quiet
        [text] = self.tick()
        self.assertEqual(text.split("\n")[0], cachewarmer.COMPACT_SIGNAL)
        self.assertTrue(text.endswith(self.SAID), text)
        self.assertEqual((self.tick(), self.times()), ([], ["compacted_at", "told_at"]))

    def test_told_first_and_the_size_signal_comes_again_when_it_has_grown(self):
        self.lead()
        self.edit(lambda state: state["handoff"].update({ME: {"top_at": test_handoff.ago(60)}}))
        self.compacted(30)
        self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(test_short.reply(6, test_short.LONG, write=1000, read=454_000) + "\n")
        [text] = self.tick()
        self.assertEqual(text.split("\n")[0], cachewarmer.COMPACT_SIGNAL)
        self.assertNotIn(self.SAID, text)
        self.assertEqual(self.tick(), [])

    def test_the_log_is_read_back_to_the_time_asked_for_and_no_further(self):
        path = self.folder / "quiet.jsonl"
        self.at(385_000)
        self.compacted(300, context=None)
        self.much(200, 40_000)
        self.much(100, 40_000)
        at = lambda minutes: cachewarmer.moment(test_handoff.ago(minutes))        # noqa: E731
        for tail in (1000, 70_000, 4 * 1024 * 1024):         # a line longer than one read, and lines cut by one
            with mock.patch.object(cachewarmer, "LOG_TAIL", tail):
                found = cachewarmer.compacted_at(path, at(400))
                self.assertLess(abs((found - at(300)).total_seconds()), 5, tail)
        with mock.patch.object(cachewarmer, "LOG_TAIL", 100_000):
            self.assertIsNone(cachewarmer.compacted_at(path, at(150)))
        self.assertIsNone(cachewarmer.compacted_at(self.folder / "none.jsonl", at(150)))
        self.assertIsNone(cachewarmer.compacted_at(None, at(150)))
        self.assertLess(abs((cachewarmer.compacted_at(path) - at(300)).total_seconds()), 5)      # no time: ever

    def test_a_failed_send_leaves_it_due(self):
        self.lead()
        self.compacted(7)
        with mock.patch.object(cachewarmer, "send", return_value="exit 1"):
            cachewarmer.check(short=True)
        self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))

    def test_nothing_for_an_unregistered_one_an_old_one_or_an_entry_that_does_not_read(self):
        self.at(385_000 - 10_000)
        self.compacted(7)
        self.assertEqual(self.tick(), [])                    # nobody's lead
        self.lead()
        self.compacted(8 * 24 * 60)
        self.compacted(7, timestamp=None)
        self.compacted(7, timestamp="soon")
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write('["compaction"]\n{"type": "compaction"}\n{"type": "custom", "data": "compaction"}\n{"compaction"')
        self.edit(lambda state: state["handoff"].update({ME: {"told_at": test_handoff.ago(60)}}))
        self.assertEqual(self.tick(), [])

    def test_begun_and_not_done_is_logged_once_after_an_hour_and_again_for_the_next(self):
        self.lead()
        self.edit(lambda state: state["handoff"].update({ME: {"told_at": test_handoff.ago(90)}}))
        self.compacted(100, context=None)                    # one from before it is no answer to it
        self.edit(lambda state: state["handoff"][ME].update(compacted_at=test_handoff.ago(99)))
        self.begun(58)
        self.tick()
        self.assertNotIn("not done", self.log())
        self.begun(61)
        before = self.kept()
        self.assertEqual((self.tick(), self.tick(), self.tick(short=False)), ([], [], []))
        self.assertEqual(self.log().count("quiet compact begun, not done"), 1)
        self.assertEqual(self.kept(), before)
        self.begun(60)
        self.tick()
        self.assertEqual(self.log().count("compact begun, not done"), 2)

    def test_a_dry_run_says_it_and_notes_nothing(self):
        self.lead()
        self.compacted(7)
        self.begun(5 * 60)
        before = self.state()
        self.assertIn("would tell quiet: compacted_at", self.ran("check", "--short", "--dry-run", own=None))
        self.assertEqual((self.state(), self.sent()), (before, []))


class MovedClock(CompactCase):
    """The clock is moved, so that every message and reply is in its log at its own time."""
    SAID = AfterCompaction.SAID

    def setUp(self):
        super().setUp()
        self.start = cachewarmer.local_now()
        self.now = 0
        patch = mock.patch.object(cachewarmer, "local_now", lambda: self.start + timedelta(minutes=self.now))
        patch.start()
        self.addCleanup(patch.stop)
        self.edit_settings()

    def edit_settings(self):
        """A new state: limit_hours 1.5 and a gate that passes."""
        gate = self.make_gate("pass_gate", 0)
        self.save(settings={**FILES, "limit_hours": 1.5, "compact_gate": str(gate)})

    def stamp(self):
        return (self.start + timedelta(minutes=self.now)).astimezone(timezone.utc)

    def add(self, *entries):
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            for entry in entries:
                handle.write(json.dumps({"timestamp": self.stamp().isoformat(), **entry}) + "\n")
        self.sessions({**self.listed_row, "modified": self.stamp().isoformat()})

    def reply(self, context):
        """It answers now, with this much context."""
        entry = json.loads(test_short.reply(0, test_short.LONG, write=1000, read=context - 1002))
        entry["message"].update(timestamp=self.stamp().timestamp() * 1000, content=[{"type": "text", "text": "Done."}])
        self.add({**entry, "timestamp": self.stamp().isoformat()})

    def says(self, text, role=None):
        self.add({"type": "message", "message": {"role": role, "content": [{"type": "text", "text": text}],
                                                 "timestamp": self.stamp().timestamp() * 1000}} if role else
                 {"type": "custom_message", "customType": "agent_message", "details": {"message": text}})

    def run_for(self, minutes, context):
        """The minute checks of that long; each message is logged and answered at once. Returns what was sent."""
        got = []
        for _ in range(minutes):
            self.now += 1
            for text in self.tick():
                got.append(text)
                self.says(text)
                self.reply(context)
        return got

    def lead(self, context=150_000):
        self.listed_row = self.session(context, 0)
        self.sessions(self.listed_row)
        self.reply(context)
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")

    def compact(self):
        self.now += 1
        self.assertIn("compact.run(", self.ran("compact", "begin"))
        self.now += 1
        self.add({"type": "compaction", "tokensBefore": 150_000})
        self.reply(60_000)


class AfterTheLastPing(MovedClock):
    """A lead told at its last keep-warm ping that compacts goes cold after it, until somebody gives it a turn."""

    def told_and_compacted(self, start="you are about to go cold at 150k"):
        [text] = self.run_for(56, 150_000)
        self.assertIn(start, text)
        self.compact()

    def keep_warm(self, texts):
        return [text for text in texts if cachewarmer.PINGS_ONLY in text]

    def switch(self):
        state = self.state()
        return {kind: state[kind] for kind in ("registered", "off", "owner_set", "parked", "changes", "waits", "goals")}

    def test_it_is_told_once_that_it_was_compacted_and_goes_cold(self):
        self.lead()
        before = self.switch()
        self.told_and_compacted()
        self.assertEqual(self.run_for(120, 60_000), [self.SAID])
        self.assertEqual(self.switch(), before)
        self.assertEqual((self.row()["reason"], self.row()["next_ping"]), ("over limit", None))

    def test_a_turn_from_the_owner_or_an_agent_keeps_it_warm_again(self):
        by_t3 = '[T3 Code: the agent in T3 thread "x" sent this message, not the user.]\n\nThe build is green, take the next one.'
        for role, text in (("user", "go on"), (None, "The build is green, take the next one."), ("user", by_t3),
                           (None, by_t3), (None, "CacheWarmer: tests are green, review PR 12.")):
            with self.subTest(role=role, text=text):
                self.lead()
                self.told_and_compacted()
                self.run_for(30, 60_000)
                self.says(text, role)
                self.reply(61_000)
                self.assertEqual(len(self.keep_warm(self.run_for(60, 61_000))), 1)

    def test_a_turn_before_the_compaction_is_one_too(self):
        self.lead()
        self.run_for(56, 150_000)
        self.now += 1
        self.says("go on", "user")
        self.reply(150_000)
        self.compact()
        self.assertEqual(len(self.keep_warm(self.run_for(60, 60_000))), 1)

    def finished(self, kind="async_bash_completion"):
        self.add({"type": "custom_message", "customType": kind, "details": {}})

    def test_its_own_command_that_ended_later_is_a_turn(self):
        self.lead()
        self.told_and_compacted()
        self.run_for(10, 60_000)
        self.finished()
        self.reply(90_000)
        self.assertEqual(len(self.keep_warm(self.run_for(70, 90_000))), 1)

    def test_a_command_that_ended_after_our_message_s_turn_and_a_heartbeat_are_one_each(self):
        for kind in ("async_bash_completion", "heartbeat_prompt"):
            with self.subTest(kind):
                self.lead()
                self.told_and_compacted()
                self.assertEqual(self.run_for(2, 60_000), [self.SAID])
                self.finished(kind)                          # of what it ran to read its records again: its turn had ended
                self.reply(60_000)
                self.assertEqual(len(self.keep_warm(self.run_for(60, 60_000))), 1)
                self.now += 600
                (self.home / "state.json").unlink()
                self.edit_settings()

    def test_an_agents_message_during_the_audit_is_none(self):
        for role, text in ((None, "Audit check done: HANDOFF.md is right."), ("user", "[T3 Code: a worker ended]")):
            with self.subTest(role=role):
                self.lead()
                self.run_for(56, 150_000)
                self.now += 1
                self.says(text, role)
                self.reply(150_000)
                self.compact()
                self.assertEqual(self.run_for(120, 60_000), [self.SAID])
                self.now += 600
                (self.home / "state.json").unlink()
                self.edit_settings()

    def test_an_agents_work_of_over_an_hour_before_the_compaction_ends_the_word(self):
        self.lead()
        self.run_for(56, 150_000)
        self.now += 1
        self.says("Build the next one.")
        self.now += 90
        self.reply(200_000)
        self.compact()
        self.assertEqual(len(self.keep_warm(self.run_for(70, 60_000))), 1)

    def test_a_second_compaction_after_an_agents_turn_leaves_it_warm(self):
        self.lead()
        self.told_and_compacted()
        self.now += 1
        self.says("Build the next one.")
        self.reply(150_000)
        self.compact()
        self.assertEqual(len(self.keep_warm(self.run_for(70, 60_000))), 1)

    def test_our_own_pings_in_the_owners_words_are_none(self):
        self.edit(lambda state: state["settings"].update(ping_text="Still here? {time}"))
        self.lead()
        self.told_and_compacted()
        self.assertEqual(self.run_for(120, 60_000), [self.SAID])

    def test_a_wait_stays_and_its_wake_comes_and_keeps_it_warm_again(self):
        self.lead()
        done = self.folder / "done.txt"
        self.ran("wait", "--file", str(done), "--for", "the job; continue")
        self.told_and_compacted("compact first, your wait stays")
        self.assertEqual(self.run_for(120, 60_000), [self.SAID])
        self.assertIn(ME, self.state()["waits"])
        done.write_text("", encoding="utf-8")
        [wake] = self.run_for(1, 60_000)
        self.assertIn("done.txt is there; continue.", wake)
        self.assertEqual(len(self.keep_warm(self.run_for(60, 60_000))), 1)

    def test_goal_pings_come_as_before_and_are_a_turn_where_it_worked_on_one(self):
        for words in ("On with {file} at {time}", "{file}"):             # `{file}`: known by its mark in pings.json alone
            for worked in (False, True):
                with self.subTest(words=words, worked=worked):
                    self.edit(lambda state: state["settings"].update(goal_text=words))
                    self.lead()
                    self.goal()
                    self.ran("goal", "pace", "off", "--id", ME, "--by", "Eve", own=None)
                    self.told_and_compacted()
                    self.assertEqual(self.run_for(60, 60_000), [self.SAID])
                    self.ran("goal", "pace", "15", "--id", ME, "--by", "Eve", own=None)
                    said = []
                    for _ in range(40):
                        self.now += 1
                        for text in self.tick():
                            said.append(text)
                            self.says(text)
                            if worked:
                                self.calls_a_tool(60_000)
                            self.reply(60_000)
                    self.assertGreaterEqual(len(said), 2)
                    self.assertEqual(self.keep_warm(said), [])
                    self.ran("goal", "pace", "off", "--id", ME, "--by", "Eve", own=None)
                    self.edit(lambda state: state["settings"].update(goal_text="Now in other words: {file}"))
                    self.assertEqual(self.row()["reason"], None if worked else "over limit")
                    self.assertEqual(len(self.keep_warm(self.run_for(60, 60_000))), int(worked))
                    self.now += 600
                    (self.home / "state.json").unlink()
                    self.edit_settings()

    def calls_a_tool(self, context):
        entry = json.loads(test_short.reply(0, test_short.LONG, write=1000, read=context - 1002))
        entry["message"].update(timestamp=self.stamp().timestamp() * 1000, content=[{"type": "toolCall", "id": "t", "name": "bash", "arguments": {}}])
        self.add({**entry, "timestamp": self.stamp().isoformat()})

    def test_one_that_compacts_on_a_size_signal_is_kept_warm(self):
        self.lead(385_000)
        [signal] = self.run_for(10, 385_000)
        self.assertTrue(signal.startswith(cachewarmer.COMPACT_SIGNAL))
        self.compact()
        said = self.run_for(70, 60_000)
        self.assertEqual((said[0], len(self.keep_warm(said))), (self.SAID, 1))

    def test_a_size_signal_over_an_hour_after_the_last_ping_is_what_it_compacts_on(self):
        self.lead()
        self.run_for(56, 150_000)
        self.now += 61
        self.add({"type": "custom_message", "customType": "async_bash_completion", "details": {}})
        self.reply(385_000)
        [signal] = self.run_for(10, 385_000)
        self.assertTrue(signal.startswith(cachewarmer.COMPACT_SIGNAL))
        self.compact()
        self.assertEqual(len(self.keep_warm(self.run_for(70, 60_000))), 1)

    def test_a_size_signal_sent_into_the_audit_of_the_last_ping_does_not_keep_it_warm(self):
        """It passes the first size while it works on that audit; the signal is read before the compaction or after it."""
        for before in (True, False):
            with self.subTest(before=before):
                self.lead(370_000)
                self.run_for(54, 370_000)
                self.now += 1
                [words] = self.tick()                        # the last ping: it goes to work on its words
                self.assertIn("you are about to go cold at 370k", words)
                self.says(words)
                self.listed_row["activity"] = "working"
                entry = json.loads(test_short.reply(0, test_short.LONG, write=1000, read=384_000))
                entry["message"].update(timestamp=self.stamp().timestamp() * 1000, content=[{"type": "toolCall", "name": "bash"}])
                self.add({**entry, "timestamp": self.stamp().isoformat()})
                self.now += 1
                signal = self.sent_by_an_older_version(385_000)
                self.now += 1
                self.listed_row["activity"] = "idle"
                self.reply(386_000)
                if before:
                    self.says(signal)
                    self.reply(387_000)
                self.compact()
                if not before:
                    self.says(signal)
                    self.reply(61_000)
                [session] = cachewarmer.list_sessions()[0]
                self.assertTrue(session["left_cold"])
                self.assertEqual(self.run_for(120, 60_000), [self.SAID])
                self.assertEqual((self.row()["reason"], self.row()["next_ping"]), ("over limit", None))
                entry = self.state()["handoff"][ME]          # the day file's audit begins at those words too
                word, _ = cachewarmer.word_before(entry, self.folder / "quiet.jsonl", self.state()["settings"],
                                                  cachewarmer.moment(entry["compact_began_at"]))
                self.assertEqual(word, "cold_last_warm_at")
                self.now += 600
                (self.home / "state.json").unlink()
                self.edit_settings()

    def test_a_size_signal_sent_when_the_audit_turn_of_the_last_ping_ended_does_not_keep_it_warm(self):
        """Its audit passes the first size and ends a turn before `compact begin`, once or again when its agents report."""
        for turns, idle in ((1, 1), (1, 3), (1, 20), (2, 1)):
            with self.subTest(turns=turns, idle=idle):
                self.lead(370_000)
                self.run_for(54, 370_000)
                self.now += 1
                [words] = self.tick()
                self.assertIn("you are about to go cold at 370k", words)
                self.says(words)
                self.now += 1
                self.reply(372_000 if turns == 2 else 385_000)
                if turns == 2:
                    self.sessions({**self.listed_row, "hasRunningSubagents": True})
                    self.now += 5
                    self.assertEqual(self.tick(), [])
                    self.says("Audit check done: HANDOFF.md is right.")
                    self.reply(385_000)
                [signal] = self.run_for(idle, 386_000)
                self.assertTrue(signal.startswith(cachewarmer.COMPACT_SIGNAL), signal)
                self.compact()
                entry = self.state()["handoff"][ME]
                word, _ = cachewarmer.word_before(entry, self.folder / "quiet.jsonl", self.state()["settings"],
                                                  cachewarmer.moment(entry["compact_began_at"]))
                self.assertEqual(word, "cold_last_warm_at")
                self.goes_cold()
                self.now += 600
                (self.home / "state.json").unlink()
                self.edit_settings()

    def sent_by_an_older_version(self, context):
        """The size signal an older version sent to the busy lead now, with its time; this one sends none."""
        self.assertEqual(self.tick(), [])
        at = self.stamp().isoformat()
        self.edit(lambda state: state["handoff"].setdefault(ME, {}).update(told_at=at))
        return cachewarmer.handoff_words({}, "plan", context, self.stamp())

    def busy_by_a_flag(self, flag):
        """Told by its last ping, its audit ends a turn at 385k and one minute check of an older version runs while only
        `flag` says it is busy: the size signal that check sent."""
        self.lead(370_000)
        self.run_for(54, 370_000)
        self.now += 1
        [words] = self.tick()
        self.says(words)
        self.now += 1
        self.reply(385_000)
        self.sessions({**self.listed_row, "modified": self.stamp().isoformat(), flag: True})
        self.now += 1
        return self.sent_by_an_older_version(385_000)

    def goes_cold(self):
        self.assertTrue(cachewarmer.list_sessions()[0][0]["left_cold"])
        self.assertEqual(self.run_for(120, 60_000), [self.SAID])
        self.assertEqual((self.row()["reason"], self.row()["next_ping"]), ("over limit", None))

    def test_a_size_signal_sent_just_before_it_is_compacted_does_not_keep_it_warm(self):
        signal = self.busy_by_a_flag("isBashRunning")
        self.ran("compact", "begin")
        self.now += 1
        self.add({"type": "compaction", "tokensBefore": 385_000})
        self.now += 1
        self.says(signal)
        self.reply(60_000)
        self.goes_cold()

    def test_a_size_signal_sent_while_its_audit_waits_for_its_agents_does_not_keep_it_warm(self):
        signal = self.busy_by_a_flag("hasRunningSubagents")
        self.says(signal)                                    # it starts a turn of its own, before the agents' report does
        self.reply(386_000)
        self.now += 5
        self.says("Audit check done: HANDOFF.md is right.")
        self.reply(387_000)
        self.compact()
        entry = self.state()["handoff"][ME]
        word, _ = cachewarmer.word_before(entry, self.folder / "quiet.jsonl", self.state()["settings"],
                                          cachewarmer.moment(entry["compact_began_at"]))
        self.assertEqual(word, "cold_last_warm_at")
        self.goes_cold()

    def test_every_message_of_ours_is_known_as_ours_and_an_agents_with_our_name_is_not(self):
        settings = cachewarmer.default_state()["settings"]
        settings["handoff_texts"] = {"plan": "Your size is {size}.\\nCompact."}
        pings, ours = cachewarmer.patterns_of(settings)
        now = cachewarmer.local_now()
        texts = [cachewarmer.handoff_words(each, name, 381_000, now)
                 for each in (settings, {}) for name in cachewarmer.HANDOFF_TEXTS]
        texts += [*(cachewarmer.compacted_text({"handoff_file": file}) for file in ("", "docs/HANDOFF.md", "docs/NOTES.md", "my notes.md")),
                  cachewarmer.PING_TEXT.replace("{time}", "3:05pm"),
                  "CacheWarmer goal ping 3:05pm: continue the goal in C:/a.md.", "CacheWarmer: it is 3:05pm; continue.",
                  "CacheWarmer: C:/a.txt is there; continue the goal in C:/a.md. Go on."]
        for text in texts:
            self.assertTrue(cachewarmer.classify(text, pings, ours), text)
        for text in ("CacheWarmer: tests are green, review PR 12.", "CacheWarmer: you were right"):
            self.assertIsNone(cachewarmer.classify(text, pings, ours), text)

    def test_the_saved_logs_of_two_leads(self):
        """Told just before the compaction of each saved log: who gave the lead a turn since is read from what it holds."""
        for name in ("aaaa1111", "bbbb2222"):              # after it: Eve typed in the first, an agent wrote in the second
            path = ROOT / f"tests/logs/compaction_{name}.jsonl"
            lines = path.read_text(encoding="utf-8").splitlines()
            number = next(i for i, line in enumerate(lines) if json.loads(line)["type"] == "compaction")
            told = json.loads(lines[number - 2])["timestamp"].replace("Z", "+00:00")
            settings = cachewarmer.default_state()["settings"]
            entry = {"cold_last_warm_at": told}
            self.assertFalse(cachewarmer.left_cold(path, entry, settings), name)
            cut = self.folder / "cut.jsonl"                  # before the first message after it
            cut.write_text("\n".join(lines[:number + 1]) + "\n", encoding="utf-8")
            self.assertTrue(cachewarmer.left_cold(cut, entry, settings), name)
            self.assertFalse(cachewarmer.left_cold(cut, {}, settings), name)


class NoLateSignal(MovedClock):
    """A lead that has compacted gets no signal from before it, and is not told to read what it has read."""

    def edit_settings(self):
        self.save(settings={**FILES, "context_plan": 200_000, "context_remind": 230_000, "context_top": 250_000,
                            "compact_gate": str(self.make_gate("pass_gate", 0))})

    def calls(self, context, arguments=None, text=""):
        """A reply of a turn that runs on: it calls a tool, with its arguments as prime-agent logs them."""
        entry = json.loads(test_short.reply(0, test_short.LONG, write=1000, read=context - 1002))
        entry["message"].update(timestamp=self.stamp().timestamp() * 1000, content=[
            {"type": "text", "text": text}, {"type": "toolCall", "id": "toolu_1", "name": "python_repl",
                                             "arguments": arguments or {"code": "await bash('git status')"}}])
        self.add({**entry, "timestamp": self.stamp().isoformat()})

    def working(self, context):
        """At work at this size, a minute later; what the check then sends."""
        self.listed_row["activity"] = "working"
        self.now += 1
        self.calls(context)
        self.now += 0.5
        return self.tick()

    def ends(self, context):
        """Its turn ends at this size; what the next minute check sends."""
        self.listed_row["activity"] = "idle"
        self.reply(context)
        self.now += 0.5
        return self.tick()

    def test_the_times_of_the_lead_that_got_two_reminders_after_it_compacted(self):
        self.lead(150_000)
        self.assertEqual((self.working(205_000), self.working(240_000)), ([], []))
        [signal] = self.ends(241_000)
        self.assertIn("\nReminder: your context is 241k", signal)
        self.says(signal)
        self.assertEqual((self.working(245_000), self.working(252_000)), ([], []))
        self.ran("compact", "begin")
        self.assertEqual(self.working(253_000), [])
        self.assertEqual(self.ends(254_000), [])             # that turn ends, and its compaction runs
        self.sessions({**self.listed_row, "isCompacting": True})
        self.assertEqual(self.tick(), [])
        self.now += 0.5
        self.add({"type": "compaction", "tokensBefore": 254_000})
        self.now += 0.5
        self.assertEqual((self.tick(), self.working(62_000), self.ends(63_000)), ([self.SAID], [], []))
        self.assertEqual(sum(text.startswith(cachewarmer.COMPACT_SIGNAL) for text in self.texts()), 1)

    def test_the_next_one_goes_when_the_turn_that_read_it_has_ended(self):
        self.lead(150_000)
        [signal] = self.ends(205_000)
        self.says(signal)
        self.assertEqual((self.working(235_000), self.working(242_000)), ([], []))
        [reminder] = self.ends(243_000)
        self.assertIn("\nReminder: your context is 243k", reminder)
        self.assertEqual(self.tick(), [])

    def test_any_message_that_opened_a_turn_since_the_list_holds_it_back_and_bookkeeping_does_not(self):
        real = cachewarmer.list_to_send
        there = self.folder / "there.txt"
        there.write_text("x", encoding="utf-8")
        for way, minutes in (("alone", 0.5), ("ping", 55), ("wake", 0.5)):         # what the signal goes with
            for kind, held in (("session_slash_command", True), ("heartbeat_prompt", True), ("session_renamed", False)):
                with self.subTest(kind=kind, way=way):
                    (self.home / "state.json").unlink(missing_ok=True)
                    (self.home / "pings.json").unlink(missing_ok=True)
                    self.edit_settings()
                    self.save(settings={**self.state()["settings"], "context_plan": 380_000})
                    self.lead(390_000)
                    if way == "wake":
                        self.ran("wait", "--file", str(there), "--for", "the file")
                    self.now += minutes

                    def listing(*args, **more):
                        found = real(*args, **more)
                        self.now += 0.01
                        self.add({"type": "custom_message", "customType": kind, "content": "x"})
                        return found
                    with mock.patch.object(cachewarmer, "list_to_send", listing):
                        got = self.tick()
                    self.assertEqual(sum(cachewarmer.COMPACT_SIGNAL in text for text in got), 0 if held else 1, got)
                    self.assertEqual(self.times() == [], held)
                    self.assertEqual("wake" == way and held, ME in self.state().get("waits", {}))
                    if held:
                        self.assertEqual(got, [])
                        self.assertEqual(self.working(390_500), [])
                        [text] = self.ends(391_000)
                        self.assertTrue(text.startswith(cachewarmer.COMPACT_SIGNAL), text)
                        self.assertEqual("; continue" in text, way == "wake", text)
                    self.assertEqual(self.tick(), [])
                    self.now += 200

    def fails(self, **more):
        """A model request that failed, in the form of a real log (tests/logs/model_cccc3333.jsonl), and what Prime notes of it."""
        lines = (ROOT / "tests/logs/model_cccc3333.jsonl").read_text(encoding="utf-8").splitlines()
        entry = next(entry for entry in map(json.loads, lines) if entry.get("message", {}).get("stopReason") == "error")
        entry["message"].update(timestamp=self.stamp().timestamp() * 1000, **more)
        self.now += 0.1
        self.add({**entry, "timestamp": self.stamp().isoformat()},
                 {"type": "custom_message", "customType": "provider_retry_outcome", "content": "retried"})

    def test_a_signal_sent_after_a_failed_request_was_sent_into_the_running_turn(self):
        self.lead(150_000)
        self.now += 1
        self.calls(205_000)
        self.fails()
        sent = self.stamp() + timedelta(seconds=1)
        self.assertTrue(cachewarmer.turn_at(self.folder / "quiet.jsonl", sent)[0])
        self.now += 1
        self.calls(206_000)
        self.assertTrue(cachewarmer.turn_at(self.folder / "quiet.jsonl", sent)[0])
        self.fails()
        self.now += 1
        self.says("Go on.", "user")                          # that one was the end of its turn
        self.assertFalse(cachewarmer.turn_at(self.folder / "quiet.jsonl", self.stamp() - timedelta(seconds=9))[0])

    def test_a_call_of_a_request_that_failed_opened_no_handoff(self):
        self.lead(150_000)
        self.compact()
        self.fails(content=[{"type": "toolCall", "id": "toolu_2", "name": "read", "arguments": {"path": "docs/HANDOFF.md"}}])
        self.now += 6
        self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))

    def test_none_for_an_hour_after_compact_begin_alone_or_with_a_ping_and_none_while_it_is_compacted(self):
        self.lead(205_000)
        self.ran("compact", "begin")
        self.now += 10
        self.assertEqual(self.tick(), [])
        self.now += 45                                       # its keep-warm ping goes, without it
        [text] = self.tick()
        self.assertTrue(text.startswith("CacheWarmer: this message only"), text)
        self.says(text)
        self.reply(205_000)
        self.now += 6                                        # 61 minutes after it
        self.sessions({**self.listed_row, "modified": self.stamp().isoformat(), "isCompacting": True})
        self.assertEqual(self.tick(), [])
        self.sessions(self.listed_row)
        [text] = self.tick()
        self.assertTrue(text.startswith(cachewarmer.COMPACT_SIGNAL), text)

    def test_one_that_was_compacted_since_its_begin_is_told_when_it_grows_again(self):
        self.lead(205_000)
        self.compact()
        self.calls(60_000, {"path": "docs/HANDOFF.md"})
        self.assertEqual(self.working(210_000), [])
        [signal] = self.ends(211_000)
        self.assertTrue(signal.startswith(cachewarmer.COMPACT_SIGNAL), signal)

    def test_one_that_opened_its_handoff_since_is_not_told_to_and_each_compaction_is_judged_by_itself(self):
        NOT = "handoff: quiet not told to read its records: it has"
        for number, works in enumerate((True, False), 1):
            self.lead(150_000)
            self.calls(150_000, {"code": "open('docs/HANDOFF.md')"})
            self.compact()
            self.calls(60_000, {"code": "print(await read(r'C:\\work\\docs\\handoff.md'))"})
            if works:                                        # it goes on by itself: nothing, until that turn ends
                self.assertEqual((self.working(60_500), self.log().count(NOT)), ([], 0))
                self.listed_row["activity"] = "idle"
            self.reply(61_000)
            self.now += 6
            self.assertIn("dry run", self.ran("check", "--short", "--dry-run", own=None))
            self.assertEqual((self.tick(), self.tick(), self.log().count(NOT)), ([], [], number), works)
            self.now += 1
            self.add({"type": "compaction", "tokensBefore": 61_000})     # the second: the call stands before it
            self.reply(60_000)
            self.now += 6
            self.assertEqual((self.tick(), self.tick(), self.log().count(NOT)), ([self.SAID], [], number), works)
            self.now += 600

    def after_opening(self, file, path):
        """What a lead is sent after a compaction and a tool call with this path; `file`: its setting `handoff_file`."""
        self.save(settings={**self.state()["settings"], "handoff_file": file})
        self.lead(150_000)
        self.compact()
        self.calls(60_000, {"path": path})
        self.now += 6
        sent = self.tick() + self.tick()
        self.now += 600
        return sent

    def test_the_file_of_the_setting_is_found_by_its_bare_name_in_any_folder_and_case(self):
        for file, path in (("docs/HANDOFF.md", "C:\\p\\handoff.md"), ("docs\\Notes.md", "/p/NOTES.md"),
                           ("docs/\u00dcbergabe \u4eca.md", "C:\\p\\\u00fcbergabe \u4eca.md"), ("my  notes.md", "my  notes.md")):
            with self.subTest(file=file):
                self.assertEqual(self.after_opening(file, path), [])
                self.assertEqual(self.after_opening(file, "docs/OTHER.md"), [
                    f"CacheWarmer: you were compacted: read {file} and your open tasks again."])

    def test_without_the_setting_it_is_always_told_once(self):
        for file in ("", None, " ", 5, ["docs/HANDOFF.md"]):
            with self.subTest(file=file):
                self.assertEqual(self.after_opening(file, "docs/HANDOFF.md"), [
                    "CacheWarmer: you were compacted: read your notes and open tasks again."])

    def test_one_that_only_speaks_of_its_handoff_is_told_once(self):
        self.lead(150_000)
        self.compact()
        self.calls(60_000, text="I read docs/HANDOFF.md next.")
        self.says("Is docs/HANDOFF.md right?", "user")
        self.now += 6
        self.assertEqual((self.tick(), self.tick()), ([self.SAID], []))

    def test_a_send_that_fails_beside_it_logs_it_once(self):
        self.lead(150_000)
        self.compact()
        self.calls(210_000, {"path": "docs/HANDOFF.md"})
        self.now += 6
        with mock.patch.object(cachewarmer, "send", return_value="exit 1"):
            cachewarmer.check(short=True)
        [text] = self.tick()
        self.assertTrue(text.startswith(cachewarmer.COMPACT_SIGNAL) and self.SAID not in text, text)
        self.assertEqual(self.log().count("not told to read its records"), 1)


class UnderItsOwnGoal(MovedClock):
    """A lead under an active /goal of Prime's is at work at every check: told its size, and that it was compacted, all the same."""
    edit_settings, calls, working = NoLateSignal.edit_settings, NoLateSignal.calls, NoLateSignal.working

    def goal_is(self, active, status):
        self.add({"type": "custom", "customType": "thread_goal_state", "data": {
            "active": active, "status": status, "goalId": "g1", "objective": "ship it"}})

    def lead(self, context=150_000, active=True, status="active"):
        super().lead(context)
        self.goal_is(active, status)
        self.listed_row["activity"] = "working"
        self.sessions(self.listed_row)

    def goes_on(self, context):
        """A turn ends and the goal's next one begins in the same second."""
        self.reply(context)
        self.add({"type": "custom_message", "customType": "goal_context", "content": "go on"})

    def nothing(self, context):
        before = self.state().get("handoff", {})
        self.assertEqual(self.working(context), [])
        self.assertEqual(self.state().get("handoff", {}), before)

    def test_each_size_is_said_once_by_the_first_check_that_reads_it(self):
        self.lead()
        self.assertEqual(self.working(190_000), [])
        for size, starts in ((205_000, "Your context is 205k"), (235_000, "Reminder: your context is 235k"),
                             (255_000, "Last reminder: your context is 255k")):
            [text] = self.working(size)
            self.assertTrue(text.startswith(f"{cachewarmer.COMPACT_SIGNAL}\n{starts}"), text)
            self.goes_on(size)
            self.assertEqual((self.working(size + 1000), self.tick(short=False)), ([], []))

    def test_after_a_compaction_it_is_told_unless_it_opened_its_handoff(self):
        for opened in (False, True):
            self.lead(210_000)
            self.now += 1
            self.add({"type": "compaction", "tokensBefore": 210_000})
            if opened:
                self.calls(60_000, {"path": "docs/HANDOFF.md"})
            self.assertEqual((self.working(61_000), self.working(62_000)), ([] if opened else [self.SAID], []))
            self.now += 60

    def much(self):
        """More tool results than the tail of a log that is read; they speak of the entry, and are none."""
        self.add(*[{"type": "message", "message": {"role": "toolResult", "content": [
            {"type": "text", "text": 'a "thread_goal_state" ' * 25_000}]}}] * 10)
        self.assertGreater((self.folder / "quiet.jsonl").stat().st_size, cachewarmer.LOG_TAIL)

    def test_a_goal_entry_further_back_than_the_tail_still_counts_and_the_newest_one_decides(self):
        self.lead()
        self.much()
        [text] = self.working(205_000)
        self.assertTrue(text.startswith(cachewarmer.COMPACT_SIGNAL), text)
        self.assertTrue(self.listed()["sessions"][0]["harness_goal"])
        self.now += 1
        self.add({"type": "compaction", "tokensBefore": 205_000})
        self.much()
        self.assertEqual(self.working(60_000), [self.SAID])
        self.goal_is(False, "paused")
        self.much()
        self.nothing(210_000)
        self.assertFalse(self.listed()["sessions"][0]["harness_goal"])

    def test_none_after_compact_begin_nor_while_it_is_compacted_or_waits_for_its_quota(self):
        self.lead()
        for flag in ("isCompacting", "isQuotaParked"):
            self.listed_row[flag] = True
            self.nothing(205_000)
            del self.listed_row[flag]
        self.ran("compact", "begin")
        self.nothing(206_000)
        self.now += 61
        self.assertEqual(len(self.working(207_000)), 1)

    def test_a_compaction_since_the_listing_stops_it_and_a_turn_begun_since_does_not(self):
        real = cachewarmer.list_to_send

        def check(then, activity="working"):
            """The minute check; `then` happens after each time it has listed the sessions."""
            def listing(*args, **more):
                found = real(*args, **more)
                self.now += 0.01
                then()
                return found
            self.listed_row["activity"] = activity
            self.sessions(self.listed_row)
            with mock.patch.object(cachewarmer, "list_to_send", listing):
                return self.tick()
        self.lead(205_000)
        self.now += 1
        real_look = cachewarmer.went_on

        def compacted(session, due, **more):
            self.now += 0.01
            self.add({"type": "compaction", "tokensBefore": 205_000})
            return real_look(session, due, **more)
        with mock.patch.object(cachewarmer, "went_on", compacted):
            self.assertEqual(self.tick(), [])
        self.assertEqual(self.state().get("handoff", {}), {})
        self.edit(lambda state: state["registered"].clear())          # so only its size is due
        for activity in ("working", "idle"):
            self.now += 1
            self.goes_on(205_000)
            self.assertEqual(len(check(lambda: self.goes_on(206_000), activity)), 1, activity)
            self.now += 1
            self.add({"type": "compaction", "tokensBefore": 206_000})

    def test_off_paused_parked_a_t3_thread_or_handed_over_as_for_any_other(self):
        def by_owner(state):
            state["off"], state["owner_set"] = [ME], {ME: {"on": False, "at": test_handoff.ago(9)}}
        later = (self.start + timedelta(days=1)).isoformat()
        for name, told, change in (
                ("off by Eve", 1, by_owner), ("off by an agent", 0, lambda state: state.update(off=[ME])),
                ("paused", 1, lambda state: state.update(paused_until=later)),
                ("parked", 0, lambda state: state.update(parked={ME: later})),
                ("handed over", 0, lambda state: state["registered"].update({NEXT: {
                    **state["registered"].pop(ME), "handed_from": {"id": ME, "at": test_handoff.ago(5)}}})),
                ("T3 thread", 0, lambda state: None)):
            with self.subTest(name):
                (self.home / "state.json").unlink()
                self.edit_settings()
                self.lead()
                self.edit(change)
                if name == "T3 thread":
                    self.listed_row["firstMessage"] = cachewarmer.WORKER_OPENS
                self.assertEqual(len(self.working(205_000)), told)

    def test_none_at_work_without_an_active_goal(self):
        for status in ("paused", "blocked", "complete"):
            self.lead(active=False, status=status)
            self.nothing(205_000)
        self.lead()
        self.goal_is(False, "paused")
        self.nothing(205_000)
        (self.folder / "quiet.jsonl").unlink()
        super().lead()
        self.nothing(205_000)

    def test_the_stuck_line_and_the_words_of_an_off_wait_until_it_stands_still(self):
        self.lead(150_000)
        self.goal()
        reply = {"kind": "waiting", "text": "x", "at": self.stamp().isoformat()}

        def due(state):
            state["goals"][ME].update(count=3, last_reply=reply)
            state["handoff"][ME] = {"off_due": test_handoff.ago(60)}
            state["off"], state["owner_set"] = [ME], {ME: {"on": False, "at": test_handoff.ago(60)}}
        self.edit(due)
        self.now += 20
        session = cachewarmer.list_sessions()[0][0]
        self.assertEqual(cachewarmer.due_words(session, cachewarmer.load_state(), cachewarmer.local_now()), [])
        fields = [field for field, *_ in cachewarmer.due_words({**session, "activity": "idle"}, cachewarmer.load_state(),
                                                               cachewarmer.local_now())]
        self.assertIn("stuck_at", fields)

    def test_the_audit_counts_from_when_the_message_stands_in_the_log(self):
        for between in (False, True):                        # sent into a running turn; between two turns of the goal
            with self.subTest(between=between):
                self.lead(205_000)
                self.now += 1
                if not between:
                    self.calls(205_000)
                entry = {"told_at": self.stamp().isoformat()}
                self.now += 1
                if between:
                    self.add({"type": "custom_message", "customType": "goal_context", "content": "go on"})
                self.calls(206_000)
                self.now += 3
                self.reply(207_000)
                self.says(cachewarmer.handoff_words(self.state()["settings"], "plan", 205_000, cachewarmer.local_now()))
                read = self.stamp().astimezone(self.start.tzinfo)
                self.now += 1
                self.assertEqual(cachewarmer.word_before(entry, self.folder / "quiet.jsonl", self.state()["settings"],
                                                         cachewarmer.local_now()), ("told_at", read.isoformat()))
                self.now += 60


class RegisterBoot(CompactCase):
    def test_register_boot_is_stored_preserved_and_optional(self):
        self.at(385_000)
        # entry without --boot loads cleanly and has no boot key
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.assertNotIn("boot", self.state()["registered"][ME])
        self.assertIn(ME, cachewarmer.load_state()["registered"])

        # register --boot stores one-line boot
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm", "--boot", "read\ndocs/HANDOFF.md")
        self.assertEqual(self.state()["registered"][ME]["boot"], "read docs/HANDOFF.md")

        # re-register without --boot preserves existing boot
        self.ran("register", "--purpose", "lead v2", "--when-idle", "warm")
        self.assertEqual(self.state()["registered"][ME]["boot"], "read docs/HANDOFF.md")


if __name__ == "__main__":
    unittest.main()
