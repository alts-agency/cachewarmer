"""What the test files share (it grows as the seven-deep `Case` chain is taken apart).

The stand-ins for prime-agent, t3 and ssh run in the test process: `install(case)` swaps `cachewarmer.prime` and
`cachewarmer.bounded` for functions that call the `run` of tests/fake_prime.py, fake_t3.py and fake_ssh.py, the same code
the programs run, without starting Python for each call. A command that is any other program, a thread that hangs
(the timeout and the kill are then real) and a test that does not install them go to the real function. `Cli` in
test_cli.py, `test_install`, and the tests about quoting, a timeout or a kill start real processes."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import fake_prime  # noqa: E402
import fake_ssh  # noqa: E402
import fake_t3  # noqa: E402

REAL = {"prime": cachewarmer.prime, "bounded": cachewarmer.bounded}      # before any test patches them

# what prime-agent prints, with exit 1, while Prime is not open: seen on GitHub's fresh Windows and Ubuntu, and refused
CLOSED = [f"Error: Failed to connect to the Prime Agent daemon: connect {why}. Socket: {where}\n" for why, where in (
    (r"ENOENT \\.\pipe\prime-agent-daemon", r"\\.\pipe\prime-agent-daemon"),
    ("ENOENT /tmp/prime-agent-rust-1001/daemon.sock", "/tmp/prime-agent-rust-1001/daemon.sock"),
    ("ECONNREFUSED /tmp/prime-agent-rust-1001/daemon.sock", "/tmp/prime-agent-rust-1001/daemon.sock"))]


def row(name, idle_min, activity="idle", depth=0, lifecycle="live", cwd="\\\\?\\C:\\work\\" + "proj"):
    """A row of the stand-in's session list."""
    modified = datetime.now(timezone.utc) - timedelta(minutes=idle_min)
    return {"id": "active-" + name, "sessionId": "durable-" + name, "sessionName": name, "cwd": cwd,
            "activity": activity, "rlmDepth": depth, "lifecycle": lifecycle,
            "modified": modified.isoformat().replace("+00:00", "Z"), "firstMessage": "SECRET FIRST MESSAGE"}


# ---- the stand-ins, in this process ------------------------------------------------------------------------------

def _is(command, module):
    return (len(command) > 1 and command[0] == sys.executable
            and Path(command[1]).resolve() == Path(module.__file__).resolve())


def _done(module, argv):
    """(exit code, stdout, stderr); what the program would do if it failed with an exception."""
    try:
        return module.run(argv)
    except Exception:
        return 1, "", traceback.format_exc()


def prime(*args, timeout=60):
    command = cachewarmer.prime_command()
    if not _is(command, fake_prime):
        return REAL["prime"](*args, timeout=timeout)
    code, out, err = _done(fake_prime, list(args))
    return subprocess.CompletedProcess(command + list(args), code, out, err)


def bounded(command, timeout, errors=subprocess.STDOUT):
    for module in (fake_t3, fake_ssh):
        if _is(command, module) and not module.hangs(command[2:]):
            code, out, err = _done(module, command[2:])
            return code, (out + (err if errors == subprocess.STDOUT else "")).encode("utf-8")
    return REAL["bounded"](command, timeout, errors)


def install(case):
    """From now on in this test, and until it ends: the stand-ins are called in this process."""
    for patch in (mock.patch.object(cachewarmer, "prime", prime), mock.patch.object(cachewarmer, "bounded", bounded)):
        patch.start()
        case.addCleanup(patch.stop)


# ---- a test's own folder, and the commands run in this process ---------------------------------------------------

def run_cli(self, *args, fail="", python=None):
    """`cachewarmer.py <args>` as `Cli.run_cli` runs it, in this process: a CompletedProcess of its exit code, stdout and
    stderr. `python`: the interpreter a real process would use (only Cli.run_cli has one)."""
    env = {"CACHEWARMER_HOME": str(self.home), "CACHEWARMER_PRIME": str(ROOT / "tests/fake_prime.py"),
           "FAKE_DIR": str(self.folder), "FAKE_FAIL": fail}
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env), mock.patch.object(cachewarmer, "HOME", Path(self.home)), \
            mock.patch.object(cachewarmer, "prime", prime), mock.patch.object(cachewarmer, "bounded", bounded), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cachewarmer.main(list(args))
        except SystemExit as stop:               # argparse's refusals
            code = stop.code
            if isinstance(code, str):
                print(code, file=err)
                code = 1
    return subprocess.CompletedProcess(["cachewarmer.py", *args], code or 0, out.getvalue(), err.getvalue())


class Home:
    """Mixin: a folder of the test's own, the stand-in's session list in it, and what the stand-in recorded."""

    def make_folder(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.home = self.folder / "home"

    run_cli = run_cli

    def sessions(self, *rows):
        (self.folder / "sessions.json").write_text(json.dumps({"sessions": list(rows)}), encoding="utf-8")

    def sent(self):
        path = self.folder / "sent.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def log(self):
        return (self.home / "cachewarmer.log").read_text(encoding="utf-8")

    def listed(self):
        done = self.run_cli("list", "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)
