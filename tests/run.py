"""Run the test files side by side and print one summary in unittest's form.

    python tests/run.py                 every tests/test_*.py, one process each, as many at once as the computer has cores
    python tests/run.py -j 1            one at a time
    python tests/run.py test_goal test_row        only these files
    python tests/run.py --ids           also print the id of every test that passed (to compare two runs)
    python tests/run.py --slow 20       also print the 20 slowest tests

On Windows the tests of the install scripts start hundreds of shells, which slows the whole computer. There they are left out,
and the summary says so, while nothing they test differs from where the branch left origin/main. A file named here always runs.

The serial command still works and always runs every test: python -m unittest discover -s tests
Each process has its own home (tests/scratch.py), so the files do not meet. A failure is printed as unittest prints it."""
import argparse
import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
TIMES = HERE.parent / "tmp/run-times.json"          # how long each file took the last time: the longest start first
SCRIPT_TESTS = ("test_install_ps1", "test_install_sh", "test_uninstall_ps1", "test_uninstall_sh")
SCRIPT_FILES = ("install.sh", "uninstall.sh", "install.ps1", "uninstall.ps1", "install.py", "requirements.txt", ".gitattributes",
                *(f"tests/{name}.py" for name in SCRIPT_TESTS))         # a change of one of these starts SCRIPT_TESTS
# so does one of the lines to paste in PAGES: a line, indented or in a fence, that begins with one of these commands
README_LINES = r"^(    )?(&|~/[^ ]+|curl|irm|python3?|setx|sudo|uv|scp|ssh) "
PAGES = ("README.md", "help/install.md")


class Result(unittest.TextTestResult):
    """What a worker adds to unittest's own result: the id and the time of each test, for the parent to read."""
    passed, took = [], {}

    def startTest(self, test):
        self.began = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        self.took[test.id()] = time.perf_counter() - self.began
        super().stopTest(test)

    def addSuccess(self, test):
        self.passed.append(test.id())
        super().addSuccess(test)


def work(module):
    """One test file as unittest runs it; the last line of stdout is its result as JSON, the text goes to stderr."""
    sys.path.insert(0, str(HERE))
    began = time.perf_counter()
    result = unittest.TextTestRunner(resultclass=Result, verbosity=0, stream=sys.stderr).run(
        unittest.defaultTestLoader.loadTestsFromName(module))
    print(json.dumps({"module": module, "ran": result.testsRun, "seconds": time.perf_counter() - began,
                      "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped),
                      "passed": Result.passed, "took": Result.took}))
    return 0 if result.wasSuccessful() else 1


def start(module):
    done = subprocess.run([sys.executable, str(HERE / "run.py"), "--work", module], cwd=HERE, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    lines = done.stdout.strip().splitlines()
    try:
        return json.loads(lines[-1]), done.stderr
    except (IndexError, ValueError):             # it did not get as far as its result: say what it said
        return {"module": module, "ran": 0, "seconds": 0, "failures": 0, "errors": 1, "skipped": 0, "passed": [],
                "took": {}}, f"{module} did not run to its end (exit {done.returncode}):\n{done.stdout}{done.stderr}"


def scripts_as_on_main(root):
    """Whether git says that no SCRIPT_FILES and no README_LINES of PAGES differ from where the branch left origin/main, committed or not."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}     # a hook's name another repo

    def git(*arguments):
        return subprocess.run(["git", *arguments], cwd=root, env=env, capture_output=True, check=True).stdout.decode().strip()

    try:
        base = git("merge-base", "origin/main", "HEAD")
        return not (git("diff", "--name-only", base, "--", *SCRIPT_FILES) or git("ls-files", "--others", "--", *SCRIPT_FILES)
                    or git("diff", "--name-only", "-G", README_LINES, base, "--", *PAGES))
    except (OSError, subprocess.SubprocessError):
        return False


def choose(files, system, root):
    """The test files to run, and those left out."""
    if files:
        return files, []
    names = sorted(path.stem for path in (root / "tests").glob("test_*.py"))
    if system != "win32" or not scripts_as_on_main(root):
        return names, []
    return [name for name in names if name not in SCRIPT_TESTS], [name for name in names if name in SCRIPT_TESTS]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("files", nargs="*", help="test file names, without .py (default: all; Windows may leave out SCRIPT_TESTS)")
    parser.add_argument("-j", type=int, default=os.cpu_count() or 4, help="files at once (default: the cores)")
    parser.add_argument("--ids", action="store_true", help="print the id of each test that passed, sorted")
    parser.add_argument("--slow", type=int, metavar="N", default=0, help="print the N slowest tests")
    parser.add_argument("--work", metavar="MODULE", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.work:
        return work(args.work)
    names, left_out = choose(args.files, sys.platform, HERE.parent)
    try:
        before = json.loads(TIMES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        before = {}
    names.sort(key=lambda name: -before.get(name, 100))          # the files not seen yet first: they may be long
    began = time.perf_counter()
    with ThreadPoolExecutor(max(1, args.j)) as pool:
        results = list(pool.map(start, names))
    seconds = time.perf_counter() - began
    for result, text in results:
        if result["failures"] or result["errors"]:
            print(text.rsplit("\n" + "-" * 70 + "\nRan ", 1)[0], file=sys.stderr)      # its own summary is not ours
    try:
        TIMES.parent.mkdir(exist_ok=True)
        TIMES.write_text(json.dumps({r["module"]: round(r["seconds"], 1) for r, _ in results}), encoding="utf-8")
    except OSError:
        pass
    if args.ids:
        print("\n".join(sorted(id_ for result, _ in results for id_ in result["passed"])))
    if args.slow:
        took = sorted(((t, i) for result, _ in results for i, t in result["took"].items()), reverse=True)
        print("\n".join(f"{t:7.2f}s {i}" for t, i in took[:args.slow]), file=sys.stderr)
    ran, skipped = sum(r["ran"] for r, _ in results), sum(r["skipped"] for r, _ in results)
    failures, errors = sum(r["failures"] for r, _ in results), sum(r["errors"] for r, _ in results)
    print(f"\n{'-' * 70}\nRan {ran} test{'s' * (ran != 1)} in {seconds:.3f}s\n", file=sys.stderr)
    if left_out:
        print(f"Left out, the install scripts are as on main: {', '.join(left_out)}\n", file=sys.stderr)
    if failures or errors:
        print("FAILED (" + ", ".join(f"{word}={count}" for word, count in
                                      (("failures", failures), ("errors", errors), ("skipped", skipped)) if count) + ")",
              file=sys.stderr)
        return 1
    print("OK" + (f" (skipped={skipped})" if skipped else ""), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
