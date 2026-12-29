"""The README and the help pages: every link leads somewhere, every setting is described once, each line of `doctor` that can
fail has its row, each field of `list --json`, of `state/current.json` and of the day's files has its line, the sums of the page on how it works are the
program's own, and the JSON that the page on the tools for leads shows switches
them on. prime-agent is a fake."""
import json
import os
import re
import sys
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import start  # noqa: E402
import support  # noqa: E402
import test_measure  # noqa: E402
import test_rebuilds  # noqa: E402
import test_register  # noqa: E402
import test_short  # noqa: E402
from test_register import ago  # noqa: E402

LEADS = ROOT / "help/lead-tools.md"
INSTALL = ROOT / "help/install.md"
WINDOW = ROOT / "help/window.md"
HOW = ROOT / "help/how-it-works.md"
SETTINGS = ROOT / "help/settings.md"
BOTH = (SETTINGS, LEADS)                     # the pages with settings
PAGES = (ROOT / "README.md", *BOTH, INSTALL, WINDOW, HOW)
EVERY = (*PAGES, *(ROOT / name for name in ("ARCHITECTURE.md", "SECURITY.md", "CHANGELOG.md")))
# each heading of the README that was the whole manual, and the page it stands in now
MOVED = {"README.md": ("CacheWarmer", "Install"),
         "install.md": ("Windows", "macOS", "Linux", "After the install", "Uninstall"),
         "how-it-works.md": ("How long a session is kept warm", "What it saved", "What it measures", "Why a rebuild was cold",
                             "Sessions on the 5-minute cache", "What it never does"),
         "window.md": ("Use", "Who may change what", "Who changed what"),
         "settings.md": ("Start a session", "A second machine", "Settings"),
         "ARCHITECTURE.md": ("Tests", "The icon")}
ALSO = {"Settings": "lead-tools.md", "Who may change what": "lead-tools.md"}      # there only what concerns those tools


def prose(path):
    """The page's lines without its blocks of code: neither a `#` nor a bracket in those is Markdown."""
    lines, fenced = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and not line.startswith("    "):
            lines.append(line)
    return lines


def anchors(path):
    """What GitHub calls each heading of a page: its text in small letters, without punctuation, a hyphen for each space,
    and a number from the second of the same name on."""
    found = []
    for line in prose(path):
        if heading := re.match(r"#{1,6} +(.+?)\s*$", line):
            text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading[1])
            name = re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")
            again = sum(re.fullmatch(re.escape(name) + r"(-\d+)?", other) is not None for other in found)
            found.append(f"{name}-{again}" if again else name)
    return found


def settings_of(path):
    """The name and the default in each row of the page's table of settings."""
    heading = "Every setting" if path == SETTINGS else "Settings"
    part = "\n".join(prose(path)).split(f"\n## {heading}\n")[1].split("\n## ")[0]
    return re.findall(r"^\| `(\w+)` \| (.+?) \|", part, re.MULTILINE)


def links(path):
    """The relative links of a page; a piece of code may be a link's text, but holds none itself."""
    text = re.sub(r"`[^`\n]*`", "code", "\n".join(prose(path)))
    return [target for target in re.findall(r"\]\(([^)\s]+)\)", text) if not re.match(r"[a-z]+:", target)]


class Docs(support.Home, unittest.TestCase):
    def test_every_link_leads_to_a_file_and_a_heading_that_exist(self):
        for page in PAGES:
            found = links(page)
            self.assertGreater(len(found), 10 if page in BOTH else 0, page.name)
            for link in found:
                with self.subTest(page=page.name, link=link):
                    name, _, anchor = link.partition("#")
                    target = Path(os.path.normpath(page.parent / name)) if name else page
                    self.assertTrue(target.exists(), f"{page.name}: {link}: no such file")
                    self.assertEqual(str(target.resolve()), str(target), f"{link}: capitals count on GitHub")
                    if anchor:
                        self.assertIn(anchor, anchors(target), f"{page.name}: {link}: no such heading")

    def test_a_link_about_what_moved_leads_to_the_page_on_the_tools_for_leads(self):
        """Such a link need not be dead to be wrong. Only that page must have some: from the others they may all go."""
        for page in PAGES:
            found = [(text, target) for text, target in re.findall(r"\[([^\[\]]+)\]\(([^)\s]+)\)", "\n".join(prose(page)))
                     if re.search("handoff|compact|signal|record", text)]
            self.assertGreater(len(found), 4 if page == LEADS else -1, page.name)
            for text, target in found:
                with self.subTest(page=page.name, link=text):
                    name = target.partition("#")[0]
                    self.assertEqual(Path(os.path.normpath(page.parent / name)) if name else page, LEADS, target)

    def test_every_setting_has_its_row_on_one_of_the_two_pages_only(self):
        rows = [name for page in BOTH for name, _ in settings_of(page)]
        for name in {*cachewarmer.default_state()["settings"], *rows}:     # some are not set as shipped: only a row names them
            with self.subTest(setting=name):
                self.assertEqual(rows.count(name), 1)

    def test_the_defaults_on_the_page_of_the_settings_are_those_of_the_program(self):
        shown, ships = dict(settings_of(SETTINGS)), scratch.SHIPPED()["settings"]     # as shipped: the tests switch the tools on
        for name, words in (("lead_tools", "`{}`"), ("limit_hours", "{}"), ("ping_text", "{}"), ("remote", "`{}`")):
            with self.subTest(setting=name):
                value = ships[name] if name == "remote" else json.dumps(ships[name])
                self.assertEqual(shown[name], words.format(value))

    def test_the_settings_stand_on_their_page_and_the_readme_leads_to_it(self):
        readme = "\n".join(prose(ROOT / "README.md"))
        self.assertNotIn("settings", anchors(ROOT / "README.md"))
        self.assertNotIn("| Name | Default |", readme)
        self.assertIn("(help/settings.md)", readme.split("\n## Guides\n")[1].split("\n## ")[0])
        self.assertEqual([PAGES.count(page) for page in (ROOT / "README.md", SETTINGS)], [1, 1])
        self.assertRegex(SETTINGS.read_text(encoding="utf-8"), r"\A# Settings\n\nThis page is for [^.\n]+\.\n\n")
        for page in PAGES:
            self.assertNotRegex(page.read_text(encoding="utf-8"), r"README's|\.usage/", page.name)

    def test_the_variables_someone_may_set_stand_on_the_page_of_the_settings(self):
        part = SETTINGS.read_text(encoding="utf-8").split("\n## Variables\n")[1]
        rows = dict(re.findall(r"^\| `(\w+)` \| (.+) \|$", part, re.MULTILINE))
        self.assertEqual(set(rows), {"PI_CACHE_RETENTION", "CACHEWARMER_PRIME", "CACHEWARMER_T3", "CACHEWARMER_ONE_HOUR"})
        for name, link in (("PI_CACHE_RETENTION", "install.md#switch-on-the-1-hour-cache"),
                           ("CACHEWARMER_PRIME", "install.md#say-where-prime-agent-is"), ("CACHEWARMER_T3", "lead-tools.md#a-goal")):
            self.assertIn(f"({link})", rows[name])
        self.assertIn("(install.md#change-a-variable-on-macos-and-linux)", part)
        self.assertEqual(re.findall(r"^    (.+)$", part, re.MULTILINE),
                         ["$env:CACHEWARMER_ONE_HOUR = 'yes'", "export CACHEWARMER_ONE_HOUR=yes"])
        for page in PAGES:
            self.assertNotRegex(page.read_text(encoding="utf-8"), "CACHEWARMER_(HOME|DIR|NO_START|ZIP)", page.name)

    def test_what_only_the_tools_for_leads_read_is_not_on_the_page_of_the_settings_or_in_the_readme(self):
        self.assertEqual({name for name, _ in settings_of(SETTINGS)
                          if re.match("context_|reborn_|handoff_|compact_|read_again|records|signal_|off_idle|week_stop", name)}, set())
        for heading in ("handoff-signals", "what-the-records-do-not-hold"):
            self.assertNotIn(heading, anchors(ROOT / "README.md"))
            self.assertIn(heading, anchors(LEADS))

    def test_what_moved_to_the_install_page_stands_there_once_and_the_readme_leads_to_it(self):
        for heading in ("windows", "macos", "linux", "after-the-install", "uninstall"):
            self.assertNotIn(heading, anchors(ROOT / "README.md"))
            self.assertEqual(anchors(INSTALL).count(heading), 1)
        self.assertIn("(help/install.md)", "\n".join(prose(ROOT / "README.md")).split("\n## Install\n")[1].split("\n## ")[0])
        self.assertNotRegex(INSTALL.read_text(encoding="utf-8"), r"(?i)nobody")
        self.assertIn("The page help/install.md of CacheWarmer has the steps", (ROOT / "install.ps1").read_text(encoding="utf-8"))

    def test_no_page_says_who_has_or_has_not_tested_something(self):
        for page in EVERY:
            with self.subTest(page=page.name):
                self.assertNotRegex(page.read_text(encoding="utf-8"), r"(?i)where it is tested|not tested|nobody has|automated tests only")

    def test_each_heading_of_the_old_readme_stands_in_its_page_once_and_in_no_other(self):
        self.assertEqual({page.name for page in EVERY}, {"README.md", *(path.name for path in (ROOT / "help").glob("*.md")),
                                                         "ARCHITECTURE.md", "SECURITY.md", "CHANGELOG.md"})
        found = [(heading[1].lower(), page.name) for page in EVERY for line in prose(page)
                 if (heading := re.match(r"#{1,6} +(.+?)\s*$", line))]
        for home, headings in MOVED.items():
            for heading in headings:
                with self.subTest(heading=heading):
                    self.assertEqual(sorted(page for name, page in found if name == heading.lower()),
                                     sorted([home, *([ALSO[heading]] if heading in ALSO else [])]))

    def test_the_table_of_guides_on_the_readme_leads_to_the_six_pages(self):
        part = "\n".join(prose(ROOT / "README.md")).split("\n## Guides\n")[1].strip().split("\n\n")[0]
        self.assertEqual(re.findall(r"^\| [^|]+ \| \[([^\]]+)\]\(([^)]+)\) \|$", part, re.MULTILINE), [
            ("Install", "help/install.md"), ("The window", "help/window.md"), ("How it works", "help/how-it-works.md"),
            ("Settings", "help/settings.md"), ("Tools for leads", "help/lead-tools.md"), ("Security", "SECURITY.md")])
        self.assertEqual(len(part.splitlines()), 2 + 6)

    def test_the_readme_and_the_install_page_have_the_same_lines_to_install(self):
        install = (ROOT / "README.md").read_text(encoding="utf-8").split("\n## Install\n")[1].split("\n## ")[0]
        fenced = re.findall(r"^```(\w+)\n(.+)\n```$", install, re.MULTILINE)
        self.assertEqual([language for language, _ in fenced], ["powershell", "sh"])
        (_, windows), (_, others) = fenced
        for heading, line in (("Windows", windows), ("macOS", others), ("Linux", others)):
            part = INSTALL.read_text(encoding="utf-8").split(f"\n## {heading}\n")[1].split("\n## ")[0]
            self.assertEqual(re.findall(r"^    ((?:irm|curl) .*)$", part, re.MULTILINE), [line], heading)

    def test_use_stands_on_the_page_of_the_window_once_and_the_readme_leads_to_it(self):
        self.assertNotIn("use", anchors(ROOT / "README.md"))
        self.assertEqual(anchors(WINDOW).count("use"), 1)
        self.assertIn("help/window.md", links(ROOT / "README.md"))

    def test_who_may_change_what_and_who_did_stand_on_the_page_of_the_window_only(self):
        for heading in ("Who may change what", "Who changed what"):
            self.assertNotIn(f"## {heading}", prose(ROOT / "README.md"))
            self.assertEqual(prose(WINDOW).count(f"## {heading}"), 1)
        for page in PAGES:
            for link in links(page):
                name, _, anchor = link.partition("#")
                if anchor in ("who-may-change-what", "who-changed-what"):
                    self.assertNotEqual(Path(os.path.normpath(page.parent / name)) if name else page, ROOT / "README.md", link)

    def test_how_long_the_5_minute_cache_and_what_it_never_does_stand_on_the_page_on_how_it_works_only(self):
        for heading in ("How long a session is kept warm", "Sessions on the 5-minute cache", "What it never does"):
            self.assertNotIn(heading, (ROOT / "README.md").read_text(encoding="utf-8"))
            self.assertEqual(prose(HOW).count(f"## {heading}"), 1)
        self.assertIn("help/how-it-works.md", links(ROOT / "README.md"))
        self.assertIn("../SECURITY.md", links(HOW))

    def test_what_it_saved_stands_on_the_page_on_how_it_works_only(self):
        self.assertNotIn("what-it-saved", anchors(ROOT / "README.md"))
        self.assertEqual(prose(HOW).count("## What it saved"), 1)
        self.assertEqual([page.name for page in PAGES if "    saved = " in page.read_text(encoding="utf-8")], [HOW.name])
        self.assertIn("how-it-works.md#what-it-saved", links(WINDOW))

    def test_each_word_in_place_of_a_time_has_its_row(self):
        for page, heading, words in ((WINDOW, "### Words in place of a time", ("Paused", "busy", "cold", "none", "Unreachable", "\u2026")),
                                     (LEADS, "## In the window", ("ending", "being ended after its handover"))):
            part = "\n".join(prose(page)).split(f"\n{heading}\n")[1].split("\n##")[0]
            first = [cell for row in re.findall(r"^\| (.+?) \|", part, re.MULTILINE) for cell in re.findall(r"`([^`]+)`", row)]
            for word in words:
                with self.subTest(page=page.name, word=word):
                    self.assertEqual(first.count(word), 1)

    def test_each_command_has_near_it_what_to_write_after_the_one_line(self):
        for page, count, link in ((ROOT / "README.md", 0, "help/install.md"), (SETTINGS, 1, "install.md"), (WINDOW, 1, "install.md"), (HOW, 1, "install.md")):
            parts = re.split(r"^#{2,3} ", page.read_text(encoding="utf-8"), flags=re.MULTILINE)
            with_commands = [part for part in parts if re.search(r"python \$HOME/\.cachewarmer/", part)]
            self.assertEqual(len(with_commands), count, page.name)
            for part in with_commands:
                self.assertIn(f"({link}#write-the-other-commands)", part, part.splitlines()[0])

    def test_the_second_machine_and_the_start_of_a_session_stand_on_the_page_of_the_settings_only(self):
        for heading in ("a-second-machine", "start-a-session"):
            self.assertEqual([page.name for page in PAGES for name in anchors(page) if name == heading], [SETTINGS.name])
        self.assertIn("| Change a setting, or show a second computer in the same window | [Settings](help/settings.md) |",
                      prose(ROOT / "README.md"))

    def test_the_tests_and_the_icon_stand_in_architecture_only(self):
        for heading in ("Tests", "The icon"):
            self.assertEqual(prose(ROOT / "ARCHITECTURE.md").count(f"## {heading}"), 1)
            for page in PAGES:
                self.assertNotIn(heading.lower().replace(" ", "-"), anchors(page), page.name)

    def test_no_help_page_sends_its_reader_back_to_the_readme(self):
        for page in sorted((ROOT / "help").glob("*.md")):
            self.assertEqual([link for link in links(page) if "readme" in link.lower()], [], page.name)
        for name in ("install.md", "window.md", "how-it-works.md", "settings.md"):
            self.assertIn(f"({name})", LEADS.read_text(encoding="utf-8").splitlines()[4])

    def test_the_options_of_start_py_on_the_page_are_the_programs(self):
        part = SETTINGS.read_text(encoding="utf-8").split("\n## Start a session\n")[1].split("\n## ")[0]
        rows = dict(re.findall(r"^\| `--([\w-]+)` \| (.+?) \|", part, re.MULTILINE))
        needed = ["--cwd", ".", "--name", "n", "--prompt", "p"]
        args, _ = start.parse(needed)
        for name in ("model", "thinking", "wait"):
            self.assertEqual(rows.get(name), f"`{getattr(args, name)}`", name)
        self.assertEqual(rows["purpose"], "`lead of <the folder's name>`")
        self.assertEqual(set(rows), {name.replace("_", "-") for name in vars(args)} - {"cache"})     # that has one value only
        commands = [line for line in part.splitlines() if "start.py --" in line]
        self.assertEqual(len(commands), 2)
        for line in commands:
            self.assertLessEqual(set(re.findall(r"--([\w-]+)", line.split("start.py ")[1])), set(rows), line)
        self.assertIn(f"waits up to {start.LOCK_WAIT // 60} minutes", part)
        self.assertIn("It runs on Windows only.", part)

    def test_each_line_of_doctor_that_can_fail_has_one_row_that_says_what_to_do(self):
        table = "\n".join(prose(INSTALL)).split("| The line says |")[1].split("\n\n")[0]
        rows = [re.findall(r"`([^`]+)`", row.split(" | ")[0]) for row in table.splitlines()[2:]]
        self.make_folder()
        (self.home / "state").mkdir(parents=True)
        (self.home / "state.json").write_text('{"settings": {"usage_command": ["usage"]}}', encoding="utf-8")
        failed = []

        def note(result):
            failed.extend(line for passed, line in result if not passed)

        for system in ("win32", "darwin", "linux"):
            with mock.patch.object(cachewarmer.sys, "platform", system):
                for listed in ({"side_effect": FileNotFoundError()}, {"side_effect": RuntimeError("exit 3")},
                               {"return_value": ([], 4, 0)}):
                    with mock.patch.object(cachewarmer, "list_sessions", **listed):
                        note([cachewarmer._prime_listed()])
                with mock.patch.object(cachewarmer, "cache_is_long", return_value=False):
                    note([cachewarmer._cache_set()])
                for there in (False, True):
                    with mock.patch.object(cachewarmer, "task_exists", return_value=there):
                        note([cachewarmer._task_made()])
        home = mock.patch.object(cachewarmer, "HOME", self.home)
        home.start()
        self.addCleanup(home.stop)
        note([cachewarmer._checked_lately()])
        note(cachewarmer._usage_read())
        for name, minutes, text in (("last_check", 45, ""), ("state/usage.json", 90, '{"2026-12-25": [20, 20]}')):
            (self.home / name).write_text(text, encoding="utf-8")
            os.utime(self.home / name, (time.time() - minutes * 60,) * 2)
        note([cachewarmer._checked_lately()])
        note(cachewarmer._usage_read())
        self.assertEqual(len(failed), 20, failed)
        for line in failed:
            with self.subTest(line):
                self.assertEqual(sum(any(words in line for words in row) for row in rows), 1)
        for row in rows:
            self.assertTrue(all(any(words in line for line in failed) for words in row), row)

    def test_prime_may_be_closed_for_the_install_and_for_the_checks(self):
        page = INSTALL.read_text(encoding="utf-8")
        self.assertIn("It does not have to be open while you install.", page.split("\n## ")[0])
        row, = (line for line in page.splitlines() if line.startswith("| `last check: 45 min ago, over 20`"))
        self.assertNotIn("Prime", row)
        self.assertIn("If the line stays, install again.", row)

    def test_the_two_items_named_python_on_a_mac_are_said_to_be_cachewarmers(self):
        part = INSTALL.read_text(encoding="utf-8").split("\n## macOS\n")[1].split("\n## ")[0]
        told, = (line for line in part.splitlines() if "Login Items & Extensions" in line)
        for words in ("macOS may tell you", "two items named `python`", "may be shown as from an unknown developer",
                      "CacheWarmer's check and its icon", "leave both on"):
            self.assertIn(words, told)

    def test_the_pages_name_nobody(self):
        for page in PAGES:
            with self.subTest(page=page.name):
                text = page.read_text(encoding="utf-8").replace("`max`", "")       # a field of the day's file
                self.assertNotRegex(text, r"(?i:\b" + "M" + r"ax\b)|\b[STD]-\d")

    def test_the_json_that_the_page_shows_switches_the_tools_on(self):
        self.make_folder()
        support.install(self)
        shown = [line for line in LEADS.read_text(encoding="utf-8").splitlines()[:15] if line.startswith("    {")]
        self.assertEqual([line.strip() for line in shown],
                         ['{"settings": {"lead_tools": true, "owner": "<your name>"}}'])
        self.sessions(support.row("one", 10))
        register = ("register", "--purpose", "lead of x", "--id", "durable-one")
        with mock.patch.object(cachewarmer, "default_state", scratch.SHIPPED):      # as shipped: off
            off = self.run_cli(*register)
            self.assertEqual(off.returncode, 3)
            self.assertIn("The lead tools are off", off.stdout)
            self.home.mkdir(exist_ok=True)
            (self.home / "state.json").write_text(shown[0].strip(), encoding="utf-8")
            self.assertNotIn("lead_tools", self.listed())
            on = self.run_cli(*register)
        self.assertEqual(on.returncode, 0, on.stderr)
        self.assertNotIn("lead tools are off", on.stdout + on.stderr)
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["registered"]["durable-one"]["purpose"], "lead of x")


class Sums(support.Home, unittest.TestCase):
    """The example on the page on how it works, worked out by the program from a made log of Opus 5.6."""
    TOKENS = 300_000
    READ, WRITE, INPUT, ANSWER = 0.20, 8.0, 4.0, 20.0             # dollars a million, the prices on that page

    def pays(self):
        """How many pings the program says cost as much as the rebuild they save."""
        def reply(read, write):
            tokens = {"input": 2, "cacheRead": read, "cacheWrite": write, "output": 100}
            prices = {"input": self.INPUT, "cacheRead": self.READ, "cacheWrite": self.WRITE, "output": self.ANSWER}
            return json.dumps({"type": "message", "message": {
                "role": "assistant", "provider": "anthropic", "model": "claude-opus-5-6", "timestamp": int(time.time() * 1000),
                "usage": {**tokens, "cost": {part: tokens[part] * prices[part] / 1e6 for part in tokens}}}})

        self.make_folder()
        log = self.folder / "opus.jsonl"
        log.write_text(f"{reply(0, self.TOKENS)}\n{reply(self.TOKENS, 500)}\n", encoding="utf-8")
        short, _, pings = cachewarmer.last_write(str(log))
        self.assertFalse(short)
        return pings

    def pings(self, minutes, pays):
        """How many pings `minutes` apart `why_not` lets go to a session that nobody uses, before it says `over limit`."""
        since, state, count = cachewarmer.local_now(), cachewarmer.default_state(), 0
        session = {"sessionId": "x", "activity": "idle", "minute": minutes == cachewarmer.MINUTE_SPACING, "modified": since,
                   "pays": timedelta(minutes=minutes * pays)}
        while not (reason := cachewarmer.why_not(session, state, since, now := since + (count + 1) * timedelta(minutes=minutes), None)):
            session["modified"], count = now, count + 1
        self.assertEqual(reason, "over limit")
        return count

    def test_each_number_of_the_example_is_the_programs(self):
        rows = dict(re.findall(r"^\| ([^|]+) \| [^|]+ \| ([^|]+) \|$", "\n".join(prose(HOW)), re.MULTILINE))
        pays = self.pays()
        self.assertAlmostEqual(pays, 39)
        read, write = self.TOKENS * self.READ / 1e6, self.TOKENS * self.WRITE / 1e6
        hours, minutes = divmod(round(pays) * cachewarmer.MINUTE_SPACING, 60)
        often, seldom = self.pings(cachewarmer.SPACING, pays), self.pings(cachewarmer.MINUTE_SPACING, pays)
        self.assertEqual((seldom, often), (26, 31))
        self.assertEqual({name: rows.get(name) for name in (
            "One ping reads the session", "One rebuild writes it again", "A rebuild costs more than a read by",
            "Pings that cost as much", "39 pings, 55 minutes apart", "The cap comes first",
            "Pings in 24 hours, 55 minutes apart", "The same, 45 minutes apart")}, {
            "One ping reads the session": f"${read:.2f}", "One rebuild writes it again": f"${write:.2f}",
            "A rebuild costs more than a read by": f"${write - read:.2f}", "Pings that cost as much": f"{pays:.0f}",
            "39 pings, 55 minutes apart": f"{hours} h {minutes} min",
            "The cap comes first": f"{cachewarmer.default_state()['settings']['limit_hours']} hours",
            "Pings in 24 hours, 55 minutes apart": f"${seldom * read:.2f}", "The same, 45 minutes apart": f"${often * read:.2f}"})
        page = HOW.read_text(encoding="utf-8")
        for words in ("26 Dec 2026", f"${self.READ:.2f} to read", f"${self.WRITE:.0f} to write", f"input is ${self.INPUT:.0f}",
                      f"answer ${self.ANSWER:.0f}", f"| {seldom} × ${read:.2f} |", f"| {often} × ${read:.2f} |",
                      f"kept warm for {cachewarmer.UNPRICED_HOURS} hours",
                      f"past the {cachewarmer.default_state()['settings']['limit_hours']} hours"):
            self.assertIn(words, page)

    def test_the_amounts_on_the_readme_are_those_of_the_example(self):
        text = "\n".join(prose(ROOT / "README.md"))
        read, write = self.TOKENS * self.READ / 1e6, self.TOKENS * self.WRITE / 1e6
        self.assertIn(f"which is ${write:.2f} for a session of {self.TOKENS:,} tokens on Opus 5.6,", text)
        self.assertIn(f"for about {read * 100:.0f} cents,", text)
        self.assertEqual(re.findall(r"\$\d[\d.,]*\d|\d+ cents", text), [f"${write:.2f}", f"{read * 100:.0f} cents"])     # and no other

    def test_the_times_of_the_two_checks_are_the_programs(self):
        page = HOW.read_text(encoding="utf-8")
        for time_of, words in ((cachewarmer.MINUTE_PING_AFTER, "| Windows | {} minutes |"), (cachewarmer.PING_AFTER, "| {} minutes | the 15-"),
                               (cachewarmer.MINUTE_COLD_AFTER, "until minute {},")):
            self.assertIn(words.format(time_of // timedelta(minutes=1)), page)

    def test_each_line_a_check_can_log_has_its_row(self):
        """What a check of either kind writes when it sends, when a send fails and when it cannot list the sessions."""
        part = "\n".join(prose(HOW)).split("\n| Line | When |\n")[1].split("\n\n")[0]
        rows = dict(re.findall(r"^\| `([^`]+)` \| (.+) \|$", part, re.MULTILINE))
        for minute in (False, True):
            for fail, idle, shown in (("", 56, "pinged 1 (api); skipped busy 1, off 2"), ("send", 56, "pinged 0; failed 1 (api: exit 1); skipped none"),
                                      ("sessions", 56, "check failed: RuntimeError: prime-agent sessions failed (exit 2)"),
                                      ("", 3, None)):
                with self.subTest(minute=minute, fail=fail, idle=idle):
                    self.make_folder()
                    self.home.mkdir()
                    self.sessions(support.row("api", idle))
                    with mock.patch.object(cachewarmer, "minute_pings", return_value=minute):
                        for _ in range(3 if fail == "sessions" else 1):
                            self.run_cli("check", *["--short"] * minute, fail=fail)
                    log = self.log().splitlines() if (self.home / "cachewarmer.log").exists() else []
                    if not shown:
                        self.assertEqual(len(log), 0 if minute else 1)          # a quiet minute has no line
                        (self.folder / "closed.txt").write_text(support.CLOSED[0], encoding="utf-8")
                        self.run_cli("check", *["--short"] * minute)
                        self.assertIn(self.log().splitlines()[-1][20:], rows)
                        continue
                    self.assertIn(shown, rows)
                    self.assertTrue(all(line[20:].startswith(shown.split("; skipped")[0]) for line in log), log)
                    self.assertEqual(len(log), 3 if fail == "sessions" and not minute else 1)
        self.assertIn("The 15-minute check says so each time, the minute check at most once an hour", part)

    def test_the_example_that_was_wrong_is_on_no_page(self):
        for page in (*PAGES, ROOT / "SECURITY.md", ROOT / "ARCHITECTURE.md"):
            self.assertNotRegex(page.read_text(encoding="utf-8"), r"\$4\.74|\$1\.92|Fable", page.name)


class Fields(test_register.Case):
    """The tables of `list --json` on the page of the window, held against an answer that has every field there is."""

    def rows_under(self, heading, first=r"`(\w+)`"):
        part = "\n".join(prose(WINDOW)).split(f"\n{heading}\n")[1].split("\n##")[0]
        return sorted(re.findall(rf"^\| {first} \|", part, re.MULTILINE))

    def run_as(self, own, *args):
        self.as_session(own and f"durable-{own}")
        done = self.run_cli(*args)
        self.as_session(None)
        self.assertEqual(done.returncode, 0, done.stderr)

    def full(self):
        """One session of each kind that has a field of its own; one goal is paused, one wait is on the second machine."""
        self.any_size()
        self.edit_state(settings={**self.state()["settings"], "models_ok": ["claude-opus-5-6"], "host": "other"})
        model = json.dumps({"type": "model_change", "provider": "anthropic", "modelId": "claude-sonnet-5-6"})
        self.sessions(self.logged("lead", 20, model), {**self.logged("old", 20), "attachedClients": 0}, self.logged("next", 20), self.logged("helper", 20),
                      self.logged("short", 2, price=test_short.SHORT))
        goal = self.folder / "goal.md"
        goal.write_text(scratch.GOAL_FILE, encoding="utf-8")
        self.run_as("old", "register", "--purpose", "lead of proj")
        self.run_as(None, "handover", "durable-old", "durable-next", "--by", "owner")
        self.run_as("lead", "register", "--purpose", "lead of proj")
        self.run_as("helper", "register", "--purpose", "a helper")
        self.run_as("lead", "goal", str(goal), "--every", "15")
        self.run_as("lead", "goal", "pause", "A or B?")
        self.run_as("next", "wait", "--until", "23:59", "--for", "the job")
        self.run_as(None, "handoff", "begin", "--id", "durable-lead", "--by", "owner")
        state = self.state()
        state["waits"]["durable-next"].update(thread="t-1", remote=True)       # as `wait --thread t-1 --remote` keeps it
        self.save(**state)
        return self.listed()

    def test_every_field_of_a_row_has_its_line_and_no_other_has_one(self):
        sessions = self.full()["sessions"]
        keys = {key for row in sessions for key in row}
        self.assertLessEqual({"harness_goal", "off_by_rule", "never_pinged", "model_ok", "folder_lead", "handing_off", "no_tab"}, keys)
        self.assertEqual(self.rows_under("### Of each session"), sorted(keys))

    def test_every_field_inside_a_goal_a_wait_and_a_handoff_has_its_line(self):
        inside = {(name, field) for row in self.full()["sessions"] for name in ("goal", "wait", "handoff") for field in row[name] or ()}
        self.assertLessEqual({("goal", "paused"), ("goal", "proofs"), ("wait", "remote"), ("wait", "for")}, inside)
        self.assertEqual(self.rows_under("### Inside `goal`, `wait` and `handoff`", r"`(\w+)` \| `(\w+)`"), sorted(inside))

    def test_the_page_names_each_session_that_not_anyone_can_switch_on(self):
        """What `set on` does to each, by whom, and the words of the list `Others` on it."""
        worker = {**self.logged("worker", 20), "firstMessage": cachewarmer.WORKER_OPENS}
        self.sessions(self.logged("plain", 20), self.logged("off", 20), self.logged("mine", 20), self.logged("parked", 20), worker)
        part = "\n".join(prose(WINDOW)).split("\n- Anyone may switch a session on, with three exceptions:\n")[1].split("\n- ")[0]
        both, owner = {"itself", "owner"}, {"owner"}
        for name, warmed_by, words in (("plain", {"another", "cli", *both}, ""), ("off", owner, "One you switched off, or parked, is for you alone."),
                                       ("mine", owner, "One you switched off, or parked, is for you alone."),
                                       ("parked", both, "One parked by anyone else is for the session itself or for you."),
                                       ("worker", owner, "A T3 Code worker is warmed only when you switch it on.")):
            self.assertIn(words, part)
            for who, own, more in (("cli", None, ()), ("another", "durable-x", ()), ("itself", f"durable-{name}", ()),
                                   ("owner", None, ("--by", "owner"))):
                with self.subTest(session=name, by=who):
                    at = ago(5)
                    self.save(off=["durable-off"], owner_set={"durable-off": {"on": False, "at": at}},
                              parked={"durable-mine": at, "durable-parked": at}, owner_park={"durable-mine": at})
                    self.as_session(own)
                    self.run_cli("set", f"durable-{name}", "on", *more)
                    self.as_session(None)
                    self.assertEqual(self.row(name)["warm"], who in warmed_by)

    def test_registering_warms_a_t3_worker_only_for_the_owner_and_the_page_says_so(self):
        self.sessions({**self.logged("worker", 20), "firstMessage": cachewarmer.WORKER_OPENS})
        for more, warm in ((("--why", "needed"), False), (("--by", "owner"), True)):
            self.run_as(None, "register", "--id", "durable-worker", "--purpose", "a helper", *more)
            self.assertEqual(self.row("worker")["warm"], warm, more)
        page = "\n".join(prose(LEADS))
        self.assertIn("A T3 Code worker is warmed by no `register` but yours", page)
        self.assertNotIn("Registering does not warm a T3 Code worker", page)

    def test_after_the_packages_for_the_icon_each_way_to_install_has_its_next_step(self):
        part = INSTALL.read_text(encoding="utf-8").split("\n### Packages for the icon\n")[1].split("\n## ")[0]
        self.assertTrue(part.rstrip().endswith("After that:\n\n- You use the one line: paste it again.\n"
                                               "- You install by hand: go on with the commands of [**By hand**](#linux)."), part)

    def test_every_field_at_the_top_has_its_line(self):
        on = self.full()
        self.edit_state(settings={"lead_tools": False})
        off = self.listed()
        (self.folder / "closed.txt").write_text(support.CLOSED[0], encoding="utf-8")
        self.assertEqual(self.rows_under("## The fields of `list --json`"), sorted({*on, *off, *self.listed()}))


class Measured(test_measure.Case):
    """The tables of what is measured on the page on how it works, held against a real `state/current.json`."""

    def part(self, heading):
        return "\n".join(prose(HOW)).split(f"\n{heading}\n")[1].split("\n##")[0]

    def rows_in(self, part, holder):
        """The fields that the tables of this part have in `holder`, the first column."""
        return sorted(re.findall(rf"^\| {re.escape(holder)} \| `(\w+)` \|", part, re.MULTILINE))

    def full(self):
        """What a check writes of one lead whose goal is paused, one that waits, one that is told a signal and one that is off."""
        self.log_of("quiet", self.step("a"))
        self.log_of("waits", self.step("a"))
        self.log_of("grown", self.step("a", read=10_000), self.typed("go on"), self.step("b", read=600_000))
        self.log_of("off", self.step("a"))
        goal = self.folder / "goal.md"
        goal.write_text(scratch.GOAL_FILE, encoding="utf-8")
        for args in (("goal", str(goal), "--every", "30", "--id", "durable-quiet"), ("goal", "pause", "A or B? | a | b", "--id", "durable-quiet"),
                     ("wait", "--until", (cachewarmer.local_now() + timedelta(hours=3)).isoformat(), "--for", "the job", "--id", "durable-waits"), ("set", "durable-off", "off")):
            done = support.run_cli(self, *args, "--by", "Eve")
            self.assertEqual(done.returncode, 0, done.stderr)
        state = json.loads((self.home / "state.json").read_text(encoding="utf-8"))
        state["goals"]["durable-quiet"]["last_reply"] = {"kind": "needs_owner", "text": "THE ANSWER", "at": ago(4)}
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")
        cachewarmer.check(short=True)              # it says the signal; the 15-minute check measures
        self.check()
        return self.current()

    def test_every_field_of_current_json_has_its_line_and_no_other_has_one(self):
        now = self.full()
        leads = {lead["name"]: lead for lead in now["leads"]}
        self.assertEqual(leads["quiet"]["goal"]["paused"]["text"], "A or B? | a | b")
        self.assertEqual(leads["quiet"]["goal"]["proofs"], {"marked": 0, "total": 2, "open": [1, 2]})
        self.assertEqual(sorted(leads["quiet"]["goal"]["last_reply"]), ["at", "kind"])
        self.assertNotIn("THE ANSWER", json.dumps(now))
        self.assertTrue(leads["waits"]["wait"] and leads["grown"]["handoff"] and leads["off"]["state"] == "off", leads)
        fields, lists = self.part("### `state/current.json`"), self.part("### `today`, `context` and `stretches`")
        stretch = leads["quiet"]["stretches"][0]
        self.assertEqual(self.rows_in(fields, "the file"), sorted(now))
        for lead in leads.values():
            self.assertEqual(self.rows_in(fields, "a lead"), sorted(lead))
        for holder, held in (("`today`", leads["quiet"]["today"]), ("`tokens`", leads["quiet"]["today"]["tokens"]),
                             ("`usd_equiv`", leads["quiet"]["today"]["usd_equiv"]), ("`context`", stretch["context"]), ("a stretch", stretch)):
            self.assertEqual(self.rows_in(lists, holder), sorted(held), holder)
        for part, holders in ((fields, {"the file", "a lead"}), (lists, {"`today`", "`tokens`", "`usd_equiv`", "`context`", "a stretch"})):
            self.assertEqual(set(re.findall(r"^\| ([^|]+) \| `\w+` \|", part, re.MULTILINE)), holders)

    def test_every_field_inside_a_goal_a_wait_and_a_handoff_is_on_the_page_or_the_one_it_links_to(self):
        inside = {(name, field) for lead in self.full()["leads"] for name in ("goal", "wait", "handoff") for field in lead[name] or ()}
        self.assertLessEqual({("goal", "paused"), ("goal", "proofs"), ("wait", "until"), ("handoff", "told_at")}, inside)
        self.assertIn("window.md#inside-goal-wait-and-handoff", links(HOW))
        there = "\n".join(prose(WINDOW)).split("\n### Inside `goal`, `wait` and `handoff`\n")[1].split("\n##")[0]
        self.assertLessEqual(inside, set(re.findall(r"^\| `(\w+)` \| `(\w+)` \|", there, re.MULTILINE)))
        here = self.part("### `state/current.json`")
        for words in ("has only `kind` and `at`, no word of the reply", "has only `until`, `file` and `thread`",
                      "**`paused`** holds the question the session asked, in its own words", "**`proofs`** has"):
            self.assertIn(words, here)
        self.assertIn("- `state/current.json` has the purpose of each registered session and a paused goal's question",
                      (ROOT / "SECURITY.md").read_text(encoding="utf-8"))

    def test_the_page_says_which_cache_counts_before_the_first_write(self):
        def count(cache):
            """Two replies 20 minutes apart, the second with the first write of the day."""
            at = test_measure.noon(0)
            return len(cachewarmer.stretches([{"at": when.isoformat(), "kind": "work", "context": 9, "cache": kind}
                                              for when, kind in ((at, None), (at + timedelta(minutes=20), cache))]))
        self.assertEqual([count(cache) for cache in ("5m", "1h", None)], [2, 1, 1])
        self.assertIn("Before its first cache write of the day, the kind of that first write counts. Only on a day with no write it is "
                      "the 1-hour cache.", self.part("### `today`, `context` and `stretches`"))

    def test_the_pages_say_what_a_write_counts_as_whose_kind_the_log_does_not_tell(self):
        def untold():
            entry = json.loads(self.step("b", write=500))
            del entry["message"]["usage"]["cost"]["cacheWrite"]
            return json.dumps(entry)

        def compaction():
            return self.line(None, "compaction", usage={"input": 1, "cacheRead": 5, "cacheWrite": 500, "output": 3, "cost": {"total": 0.25}})

        for name, lines, short, long, cache in (
                ("after-5m", lambda: (self.step("a", short=True), untold()), 1500, 0, "5m"),
                ("after-1h", lambda: (self.step("a"), untold()), 0, 1500, "1h"), ("alone", lambda: (untold(),), 0, 500, None),
                ("before-5m", lambda: (untold(), self.step("a", short=True)), 1000, 500, None),
                ("compaction", lambda: (self.step("a", short=True), compaction()), 1000, 500, None)):
            with self.subTest(name):
                self.log_of(name, *lines())
                self.check()
                tokens = self.today(name)["tokens"]
                self.assertEqual((tokens["written_5m"], tokens["written_1h"]), (short, long))
                self.assertEqual([step["cache"] for step in self.steps() if step["id"] == f"durable-{name}" and step["written"] == 500], [cache])
        at = test_measure.noon(0)                      # a write of no known kind does not decide how long a gap may be: the 5m one after it does
        self.assertEqual(len(cachewarmer.stretches([{"at": (at + timedelta(minutes=after)).isoformat(), "kind": "work", "context": 9, "cache": cache}
                                                    for after, cache in ((0, None), (20, "5m"))])), 2)
        part = self.part("### `today`, `context` and `stretches`")
        for words in ("| `written_1h` | written to the 1-hour cache |", "the write counts as the kind of the session's last write before it that is known",
                      "With none known it is in `written_1h`, and so is every such write of a compaction or refine request",
                      "A write for which no kind is known does not count here"):
            self.assertIn(words, part)
        self.assertIn("| without a write, and where [no kind is known](#today-context-and-stretches) |", self.part("#### `daily/<date>.steps.jsonl`"))

    def test_what_is_measured_and_the_days_files_stand_on_the_page_on_how_it_works_only(self):
        for page in PAGES:
            self.assertEqual([anchors(page).count(name) for name in ("what-it-measures", "the-days-files")], [page == HOW] * 2, page.name)
        self.assertIn("cachewarmer.py daily [--date YYYY-MM-DD] [--json]", HOW.read_text(encoding="utf-8").split("\n### The day's files\n")[1].split("\n###")[0])
        for page in (*PAGES, ROOT / "ARCHITECTURE.md"):
            self.assertNotIn("README.md#the-days-files", page.read_text(encoding="utf-8"))

    def test_why_a_rebuild_was_cold_stands_on_the_page_on_how_it_works_only(self):
        for heading in ("Why a rebuild was cold", "What the numbers do not mean"):
            for page in PAGES:
                self.assertEqual(page.read_text(encoding="utf-8").count(f"{heading}\n"), int(page == HOW), page.name)
            self.assertIn(f"## {heading}", prose(HOW))
        self.assertEqual([links(page).count("how-it-works.md#why-a-rebuild-was-cold") for page in (INSTALL, WINDOW)], [1, 2])
        self.assertEqual(HOW.read_text(encoding="utf-8").count("measure of your limits"), 1)

    def test_each_reason_of_a_rebuild_has_one_row_and_no_other_has_one(self):
        table = self.part("## Why a rebuild was cold").split("\n|---|---|\n")[1].split("\n\n")[0]
        self.assertEqual(sorted(re.findall(r"^\| `([^`]+)` \|", table, re.MULTILINE)),
                         sorted({*cachewarmer.UNWARMED.values(), "restarted", "compacted", "other model", "unknown"}))
        self.assertEqual(len(table.splitlines()), len({*cachewarmer.UNWARMED.values()}) + 4)


class DaysFiles(test_rebuilds.Case, test_measure.CompactionCase):
    """The tables of the day's two files, held against real ones of a day that has every field there is."""

    def rows(self, heading):
        """{(the first column, the field): the last column} of the part's table."""
        part = "\n".join(prose(HOW)).split(f"\n{heading}\n")[1].split("\n##")[0]
        found = re.findall(r"^\| ([^|]+) \| `(\w+)` \| [^|]+ \|([^|]*)\|$", part, re.MULTILINE)
        self.assertEqual(len(found), len({row[:2] for row in found}))
        return {row[:2]: row[2].strip() for row in found}

    def full(self):
        """`quiet` is switched off, woken, pinged, compacted and hands over to `next`; `plain` replies once; the log of `later` is
        read once the day's file is there. Returns that file and the lines."""
        self.settings(usage_command=[sys.executable, "-c", "print('week 31%')"])
        self.start("plain")
        self.off()
        self.check()
        self.go(2)
        self.woken()
        self.on()
        self.check()
        self.go(minutes=50)
        self.agents(test_measure.PING)
        test_rebuilds.Lines.breaks_off(self)
        self.agents(test_measure.PING)
        self.reply("CacheWarmed")
        self.wrote("quiet", self.compaction(at=self.now))
        self.reply("I have read them.", read=0, write=20_000)
        self.start("next")
        self.handed(self.now)
        self.check()
        self.go(24)
        self.check()
        day = json.loads(self.day(1).read_text(encoding="utf-8"))
        self.log_of("later", self.step("a", at=self.now - timedelta(days=1)))
        self.check()
        return day, self.steps(1)

    def test_every_field_of_the_days_file_has_its_line_and_no_other_has_one(self):
        day, _ = self.full()
        leads = {lead["name"]: lead for lead in day["leads"]}
        self.assertEqual((leads["plain"]["saved"], leads["quiet"]["ended"]["how"]), (0.0, "handed over"))
        same = set(leads["plain"]["today"])                       # `total` and each folder have the fields of `today`
        for block in (day["total"], *day["projects"].values()):
            self.assertLessEqual(same, set(block))
        self.assertEqual({field for block in day["projects"].values() for field in block}, same)
        held = [("the file", day), *(("a lead", lead) for lead in day["leads"]), ("`ended`", leads["quiet"]["ended"]),
                ("`total`", {field: value for field, value in day["total"].items() if field not in same}),
                *(("a rebuild in `cold`", one) for one in leads["quiet"]["cold"]), ("`allowance`", day["allowance"])]
        rows = self.rows("#### `daily/<date>.json`")
        self.assertEqual(sorted(rows), sorted({(holder, field) for holder, one in held for field in one}))
        for holder, one in held:
            for field in {field for where, field in rows if where == holder}:
                if one.get(field) is None:
                    self.assertIn("`null`" if field in one else "not there", rows[holder, field], field)
        for row in (("a lead", "saved"), ("`total`", "saved")):
            self.assertEqual(rows[row], "not there: the number is not known")
        page = HOW.read_text(encoding="utf-8")
        self.assertIn("`0` where nothing was saved or lost", page)
        self.assertIn("**A missing `saved` never means that nothing was saved.**", page)

    def test_a_day_has_its_file_with_any_line_of_steps_and_the_pages_say_so(self):
        """Pings alone and a compaction alone are lines too: only a day with none has no file, and no rows in `costs`."""
        for name, does, lines in (("pings", lambda: (self.agents(test_measure.PING), self.reply("CacheWarmed")), 1),
                                  ("a compaction", lambda: self.wrote("quiet", self.compaction(at=self.now)), 1), ("nothing", lambda: None, 0)):
            with self.subTest(name):
                self.check()
                self.go(24)
                does()
                self.check()
                self.go(24)
                self.check()
                self.assertEqual((len(self.steps(1)), self.day(1).exists()), (lines, bool(lines)))
                self.assertEqual(len(cachewarmer.costs()["days"][-2]["rows"]), lines)
                if name == "pings":
                    total = json.loads(self.day(1).read_text(encoding="utf-8"))["total"]
                    self.assertEqual((total["work_steps"], total["pings"], total["saved"]), (0, 1, -0.5))
        page = HOW.read_text(encoding="utf-8")
        self.assertIn("A day with no line in its steps file, the one below, has none. One with only keep-warm pings has its file", page)
        self.assertEqual(page.count("For a day with no line in its [steps file](#the-days-files)"), 2)
        for page in PAGES:
            self.assertNotRegex(page.read_text(encoding="utf-8"), "day without work|did no work", page.name)

    def test_every_field_of_a_step_has_its_line_and_no_other_has_one(self):
        _, steps = self.full()
        rows = self.rows("#### `daily/<date>.steps.jsonl`")
        has = {holder: {field for where, field in rows if where == holder} for holder in ("every line", "a reply", "some lines")}
        self.assertEqual(sum(map(len, has.values())), len(rows))
        aside = [step for step in steps if step["context"] is None]
        self.assertEqual([set(step) for step in aside], [has["every line"]])
        replies = [step for step in steps if step["context"] is not None]
        always = has["every line"] | has["a reply"]
        self.assertEqual(set.intersection(*map(set, replies)), always)
        self.assertEqual({field for step in replies for field in step} - always, has["some lines"])
        for step in steps:
            for (_, field), empty in rows.items():
                if field in step and step[field] is None:
                    self.assertTrue(empty, field)
        self.assertEqual(rows["every line", "context"], "on a compaction or refine line")
        self.assertIn("**A compaction or refine line** has the fields of every line, and none that only a reply has. Its `context` is `null`.",
                      HOW.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
