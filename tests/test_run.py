"""Which test files tests/run.py starts: on Windows those of the install scripts only when something they test has changed. Each
case has a small git repository of its own, whose test files are empty of shells."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import run

SCRIPTS = ["test_install_ps1", "test_install_sh", "test_uninstall_ps1", "test_uninstall_sh"]
OTHERS = ["test_install", "test_tray"]
ALL = sorted(OTHERS + SCRIPTS)
LINE = "Left out, the install scripts are as on main: " + ", ".join(SCRIPTS)
WATCHED = ("install.sh", "uninstall.sh", "install.ps1", "uninstall.ps1", "install.py", "requirements.txt", ".gitattributes",
           *(f"tests/{name}.py" for name in SCRIPTS))
PAGES = {name: (Path(run.__file__).resolve().parent.parent / name).read_text(encoding="utf-8")
         for name in ("README.md", "help/install.md")}
NO_COMMAND = ("    (minutes idle", "    daily 2", "    saved = ", "    {")       # shown in the pages, nothing to paste
EMPTY = "import unittest\n\n\nclass One(unittest.TestCase):\n    def test_one(self):\n        pass\n"


class Choice(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()             # not in this repository, which git would find from there
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "a b"
        (self.root / "tests").mkdir(parents=True)
        for name in (*WATCHED, "tray.pyw", *(f"tests/{name}.py" for name in OTHERS)):
            (self.root / name).write_text(EMPTY if name.startswith("tests/") else "# as on main\n", encoding="utf-8")
        (self.root / "help").mkdir()
        for name, text in PAGES.items():
            (self.root / name).write_text(text, encoding="utf-8")
        (self.root / ".gitignore").write_text("/tmp/\n__pycache__/\n", encoding="utf-8")
        shutil.copy(run.__file__, self.root / "tests")
        self.git("init", "-q")
        self.commit()
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def git(self, *arguments):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "-c", "user.name=me", "-c", "user.email=me@example.com", *arguments], cwd=self.root, env=env,
                       check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a change")

    def change(self, name):
        with (self.root / name).open("a", encoding="utf-8") as file:
            file.write("# changed\n")

    def runs(self, expected, system="win32", files=(), root=None):
        self.assertEqual(run.choose(list(files), system, root or self.root),
                         (expected, [] if files or expected == ALL else SCRIPTS))

    def test_a_change_of_the_tray_alone_leaves_them_out(self):
        self.runs(OTHERS)
        self.change("tray.pyw")
        self.runs(OTHERS)
        self.commit()
        self.runs(OTHERS)

    def test_each_file_they_test_starts_them_before_and_after_its_commit(self):
        for name in WATCHED:
            with self.subTest(name):
                self.change(name)
                self.runs(ALL)
                self.commit()
                self.runs(ALL)
                self.git("reset", "-q", "--hard", "origin/main")
                self.runs(OTHERS)

    def test_of_the_pages_only_the_lines_to_paste_start_them(self):
        for name, heading in (("README.md", "## Guides"), ("help/install.md", "### Update")):
            file = self.root / name
            self.change(name)
            text = file.read_text(encoding="utf-8")
            self.assertIn(heading, text)
            file.write_text(text.replace(heading, "## Another heading"), encoding="utf-8")
            self.runs(OTHERS)
            self.commit()
            self.runs(OTHERS)
        for name, least, indented in (("README.md", 2, False), ("help/install.md", 5, True)):
            file = self.root / name
            shown = re.findall(r"^    \S.*$|^```\w*\n(?s:.*?)^```$", PAGES[name], re.MULTILINE)
            lines = dict.fromkeys(line for block in shown for line in block.splitlines() if not line.startswith(("```", *NO_COMMAND)))
            self.assertGreaterEqual(len(lines), least)
            first = next((line for line in lines if line.startswith("    ")), None)
            self.assertEqual(first is not None, indented, name)
            for line in lines:
                variants = (line.replace("    ", "  "), f"{line}\n\n{line}") if line == first else ()
                line = f"\n{line}\n"
                for broken in (line[:-2] + "\n", "\n", *(f"\n{variant}\n" for variant in variants)):
                    with self.subTest(broken, page=name, line=line):
                        file.write_text(PAGES[name].replace(line, broken, 1), encoding="utf-8")
                        self.assertFalse(run.scripts_as_on_main(self.root))
            self.commit()
            self.runs(ALL)
            self.git("reset", "-q", "--hard", "origin/main")
            self.runs(OTHERS)
        for name in PAGES:
            (self.root / name).unlink()
            self.runs(ALL)
            self.git("reset", "-q", "--hard", "origin/main")

    def test_a_file_not_added_yet_and_one_taken_away_start_them(self):
        (self.root / "uninstall.sh").unlink()
        self.runs(ALL)
        self.commit()
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.runs(OTHERS)
        self.change("uninstall.sh")
        self.runs(ALL)

    def test_what_main_changed_since_the_branch_left_it_does_not_start_them(self):
        self.git("checkout", "-q", "-b", "card")
        self.change("tray.pyw")
        self.commit()
        self.git("checkout", "-q", "--detach", "origin/main")
        self.change("install.sh")
        self.commit()
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "card")
        self.runs(OTHERS)

    def test_a_named_file_always_runs(self):
        self.runs(["test_install_sh"], files=["test_install_sh"])

    def test_they_run_when_git_cannot_tell(self):
        copy = self.root / "tmp/copy"                    # in a repository that ignores it
        shutil.copytree(self.root, copy, ignore=shutil.ignore_patterns(".git", "tmp"))
        self.runs(ALL, root=copy)
        with mock.patch.object(run.subprocess, "run", side_effect=FileNotFoundError):
            self.runs(ALL)
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.runs(ALL)
        outside = self.root.parent / "outside"
        shutil.move(copy, outside)
        self.runs(ALL, root=outside)

    def test_macos_and_linux_run_everything(self):
        for system in ("linux", "darwin"):
            self.runs(ALL, system)

    def test_the_summary_says_what_was_left_out_and_does_not_count_it(self):
        done = subprocess.run([sys.executable, "tests/run.py"], cwd=self.root, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        windows = sys.platform == "win32"
        self.assertEqual(done.stderr.splitlines().count(LINE), windows)
        self.assertIn(f"Ran {2 if windows else 6} tests in ", done.stderr)
        self.assertEqual(done.stderr.splitlines()[-1], "OK")


if __name__ == "__main__":
    unittest.main()
