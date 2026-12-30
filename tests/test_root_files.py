"""LICENSE, SECURITY.md and CHANGELOG.md: they are there, their links, those of ARCHITECTURE.md and the README's to them lead
somewhere, what SECURITY.md says of the network and of lengths is so in the code, and the saved logs of the tests are made ones."""
import ast
import json
import os
import re
import unittest
from pathlib import Path

import scratch
import cachewarmer
import test_docs
import test_handoff
import test_remote_wait
from test_goal import ME, THREAD, ago

ROOT = scratch.ROOT
FILES = ("LICENSE", "SECURITY.md", "CHANGELOG.md")
PROGRAMS = ("cachewarmer.py", "tray.pyw", "start.py", "compact_check.py", "install.py")
NETWORK = {"urllib", "http", "socket"}
NO_WEB = "calls no web service"


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def network_imports(source):
    """Those of the NETWORK modules that a program imports, anywhere in it."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                 else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
        found |= {name.partition(".")[0] for name in names} & NETWORK
    return found


class RootFiles(unittest.TestCase):
    def test_the_three_files_are_there(self):
        for name in FILES:
            self.assertTrue((ROOT / name).is_file(), name)
        self.assertTrue(read("LICENSE").startswith("MIT License\n\nCopyright (c) 2026 Alts Agency\n"))

    def test_the_changelog_has_the_first_version(self):
        version = read("CHANGELOG.md").split("\n## [1.0.0]\n")[1]
        self.assertEqual(re.findall("^### .*", version, re.MULTILINE), ["### Added"])
        self.assertEqual(len(re.findall("^- ", version, re.MULTILINE)), 3)

    def test_the_changelog_names_what_came_above_the_first_version(self):
        newer = read("CHANGELOG.md").split("\n## [1.0.0]\n")[0]
        self.assertEqual(newer, "# Changelog\n\n## [1.1.1]\n\n### Fixed\n\n- A password or key written after \"is:\", "
                                "or a few words after its name, is masked in the day's file too.\n"
                                "\n## [1.1.0]\n\n### Added\n\n- Costs shows each model a session used, "
                                "with what it read from the cache, wrote to it and cost.\n")

    def test_their_links_and_the_readmes_to_them_lead_somewhere(self):
        self.assertLessEqual({"SECURITY.md", "LICENSE"}, set(test_docs.links(ROOT / "README.md")))
        self.assertIn("(https://github.com/alts-agency/cachewarmer/security/advisories/new)", read("SECURITY.md"))
        for page in ("README.md", "ARCHITECTURE.md", *FILES):
            for link in test_docs.links(ROOT / page):
                with self.subTest(page=page, link=link):
                    name, _, anchor = link.partition("#")
                    target = Path(os.path.normpath(ROOT / name)) if name else ROOT / page
                    self.assertTrue(target.exists(), "no such file")
                    self.assertEqual(str(target.resolve()), str(target), "capitals count on GitHub")
                    if anchor:
                        self.assertIn(anchor, test_docs.anchors(target), "no such heading")

    def test_no_program_reaches_the_network_while_the_page_says_so(self):
        self.assertIn(NO_WEB, read("SECURITY.md"))
        for name in PROGRAMS:
            self.assertEqual(network_imports(read(name)), set(), f"{name}: SECURITY.md says that it {NO_WEB}")
        for line, module in (("import urllib.request", "urllib"), ("from http import client", "http"),
                             ("def f():\n    import json, socket as s", "socket")):
            self.assertEqual(network_imports(line), {module})

    def test_the_lengths_and_times_on_the_page_are_those_of_the_code(self):
        page = read("SECURITY.md")
        for words in (f"at {cachewarmer.LOG_LIMIT // 1024} KB", f"deleted after {cachewarmer.STEPS_KEPT.days} days",
                      f"not run for {cachewarmer.KEPT.days} days", f"Up to {cachewarmer.OWNER_LONGEST} characters",
                      f"messages, up to {cachewarmer.ASKED_CHARS} characters of each",
                      cachewarmer.PING_TEXT.replace("{time}", "<time>")):
            self.assertIn(words, page)
        self.assertIn(f"in `{cachewarmer.TABS}`.\n", page)
        self.assertIn(f"in `{cachewarmer.TABS}` stays while the session is listed, and after that until it is {cachewarmer.KEPT.days} days old", page)
        self.assertEqual(cachewarmer.ASKED, 3)
        call = {"name": "bash", "arguments": {"command": "x" * 500}}
        self.assertIn(f"ran, up to {len(cachewarmer.what_it_read(call))} characters", page)


class SavedLogs(unittest.TestCase):
    """The logs in tests/logs are made ones: what is in them, and in the tests, is of no session that ever ran."""
    KINDS = ("input", "output", "cacheRead", "cacheWrite")
    PRICES = {"claude-opus-5-6": [(4, 20, 0.2, 8)], "claude-fable-5-2": [(10, 50, 0.25, 20)],         # dollars a million
              "claude-sonnet-5-6": [(3, 15, 0.3, 6), (3, 15, 0.3, 3.75)]}         # its write for an hour, and for 5 minutes

    def test_no_file_of_the_tests_or_its_name_holds_the_id_of_a_session_that_ran(self):
        real = re.compile(r"(?<![0-9a-f])01[89ab][0-9a-f]{5}(?![0-9a-f])")         # such an id begins with the time it was made
        for path in (ROOT / "tests").rglob("*"):
            if path.suffix in (".py", ".json", ".jsonl"):
                self.assertIsNone(real.search(path.name + "\n" + path.read_text(encoding="utf-8")), path)

    def test_no_test_says_that_a_figure_or_a_case_comes_from_a_real_session(self):
        said = re.compile(r"(?<![a-z])real[ _](?:case|crash)|\bthe reported one\b"
                          r"|(?<!in the form of a )(?<!as in a )\breal[\s#]+(?:log|session)s?\b", re.IGNORECASE)     # these two tell the format
        for path in (ROOT / "tests").rglob("*.py"):
            self.assertIsNone(said.search(path.name + "\n" + path.read_text(encoding="utf-8")), path)

    def test_their_ids_times_tokens_and_costs_are_made(self):
        paths = sorted((ROOT / "tests/logs").iterdir())
        self.assertEqual(len(paths), 4)
        for path in paths:
            first, *lines = map(json.loads, path.read_text(encoding="utf-8").splitlines())
            self.assertRegex(first["id"], r"^(.)\1{3}(.)\2{3}-0000-4000-8000-0{11}\d$")
            self.assertRegex(first["timestamp"], r"T\d\d:00:00\.000Z$")
            for told in (line.get("message") or line.get("data") or line for line in lines):
                if "usage" not in told:
                    continue
                usage, cost = told["usage"], told["usage"]["cost"]
                self.assertEqual([usage[kind] % 10 for kind in self.KINDS], [0] * 4, path.name)
                self.assertEqual(usage["totalTokens"], sum(usage[kind] for kind in self.KINDS), path.name)
                prices = self.PRICES[told["model"]] if "model" in told else sum(self.PRICES.values(), [])
                self.assertIn([round(cost[kind], 9) for kind in self.KINDS],
                              [[round(usage[kind] * price / 1e6, 9) for kind, price in zip(self.KINDS, each)] for each in prices],
                              path.name)
                self.assertAlmostEqual(cost["total"], sum(cost[kind] for kind in self.KINDS), 9, path.name)


class Says(test_handoff.Case):
    """What goes out and is kept with the tools for leads on, and the words of SECURITY.md that say so."""
    def says(self, *words):
        for one in words:
            self.assertIn(one, read("SECURITY.md"))

    def test_one_switched_off_or_paused_with_all_is_told_its_size(self):
        for stop in (lambda: cachewarmer.set_warm(ME, False, "Eve"), lambda: cachewarmer.pause("23:59", by="Eve")):
            (self.home / "state.json").unlink(missing_ok=True)
            self.at(391_000)
            stop()
            self.assertEqual([text.split("\n")[0] for text in self.tick()], [cachewarmer.COMPACT_SIGNAL])
        self.says("also to a session you switched off or paused with all")

    def test_the_ping_of_one_that_waits_says_what_it_waits_for_and_how_to_end_it(self):
        self.at(60_000, 56)
        cachewarmer.set_wait(file="not-there.txt", text=ME, by="Eve", why="WAITWORDS")
        (self.home / "last_minute_check").touch()
        [text] = self.tick()
        self.assertRegex(text, "^CacheWarmer: this message only keeps .*WAITWORDS.*wait clear")
        self.says("what it waits for, in the words it gave, and the command that ends the wait")

    def test_the_two_settings_change_the_words_of_goal_pings_and_of_size_cold_and_stuck_only(self):
        own = {"goal_text": "OWN goal {file}", "handoff_texts": {name: f"OWN {name}" for name in cachewarmer.HANDOFF_TEXTS}}
        self.put(settings=own, registered={ME: {"purpose": "lead of x", "when_idle": "warm", "cache": None, "at": ago(90)}})
        self.at(391_000)
        self.assertEqual(self.tick(), ["CacheWarmer: OWN plan"])
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"type": "compaction", "timestamp": ago(5)}) + "\n")
        self.assertEqual(self.tick(), [cachewarmer.compacted_text({})])
        self.at(60_000)
        self.ran("wait", "--file", str(self.goal_file), "--for", "the job")
        self.assertEqual(self.tick(), [f"CacheWarmer: {self.goal_file} is there; continue."])
        self.at(60_000, 20)
        self.goal()
        [text] = self.tick()
        self.assertTrue(text.startswith("OWN goal "), text)
        self.says("The settings `goal_text` and `handoff_texts` change the words of goal pings and of the messages on size, "
                  "going cold and being stuck.")

    def test_a_wake_drops_the_last_answer_unless_it_asked_the_owner(self):
        for said, kept in (("needs Eve: which one?", True), ("waiting: for the build", False), ("Nothing to do.", False)):
            with self.subTest(said=said):
                (self.home / "state.json").unlink(missing_ok=True)
                self.forget()
                self.at(60_000)
                self.goal()
                self.edit(lambda state: state["goals"][ME].update(since=ago(90), last_ping_at=ago(8)))
                with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as log:
                    log.write(json.dumps({"type": "message", "timestamp": ago(6), "message": {
                        "role": "assistant", "content": [{"type": "text", "text": said}]}}) + "\n")
                self.tick()
                self.assertIn("last_reply", self.state()["goals"][ME])
                self.ran("wait", "--file", str(self.goal_file), "--for", "the job")
                [text] = self.tick()
                self.assertIn("is there; continue the goal in", text)
                self.assertEqual("last_reply" in self.state()["goals"][ME], kept)
        self.says("until it goes on or answers the next one, or the goal ends or is handed over. "
                  "A wake drops it too, unless it asked you something.")

    def test_a_handover_drops_the_last_answer_and_passes_the_rest_on(self):
        self.sessions(self.session(60_000), self.session(60_000, name="next"))
        goal_file = self.folder / "goal.md"
        goal_file.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.put(registered={ME: {"purpose": "lead of x", "when_idle": "warm", "cache": None, "at": ago(90)}},
                 waits={ME: {"until": None, "file": "x", "thread": None, "at": ago(5), "for": "WAITWORDS"}},
                 goals={ME: {"file": str(goal_file), "every": 30, "since": ago(90),
                             "last_reply": {"kind": "waiting", "text": "THE ANSWER", "at": ago(20)},
                             "paused": {"text": "which?", "at": ago(5), "by": "Eve"},
                             "proofs": {"1": {"text": "the release job is green", "where": "there", "at": ago(30)}}}})
        cachewarmer.handover(ME, "durable-next", "Eve")
        state = self.state()
        goal = state["goals"]["durable-next"]
        self.assertNotIn("THE ANSWER", str(state))
        self.assertEqual((goal["paused"]["text"], goal["proofs"]["1"]["where"], state["waits"]["durable-next"]["for"],
                          state["registered"]["durable-next"]["purpose"]), ("which?", "there", "WAITWORDS", "lead of x"))
        self.says("passes the registration, the paused question, the proofs and the wait on", "and drops the last answer")


class OfTheOther(test_remote_wait.Case):
    def test_the_state_of_its_thread_is_logged_and_sent(self):
        self.waits()
        self.remote("failed")
        what = f"thread {THREAD} on The Desk ended (failed)"
        self.assertIn(what, self.woken()[-1])
        self.assertIn(f"woken, {what}\n", self.log())
        page = read("SECURITY.md")
        self.assertIn("The state of the thread is written to `cachewarmer.log` and sent to the session that waits for it", page)
        self.assertNotIn("What the second computer answers is shown in the window and not stored", page)


if __name__ == "__main__":
    unittest.main()
