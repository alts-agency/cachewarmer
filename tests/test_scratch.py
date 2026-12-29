"""Each test process has a home of its own that nothing else ever had: a run that was killed leaves its home behind, and a later
process with the same pid (a computer reuses them) must not start in what that one left. And what a run in such a home sends:
no message asks a lead to hand off."""
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_cold  # noqa: E402

ME, ago = test_cold.ME, test_cold.ago
PROBE = ("import os, sys; os.getpid = lambda: 4242; sys.path.insert(0, 'tests'); import scratch; "
         "print(scratch.HOME); print(sorted(p.name for p in scratch.HOME.iterdir()) if scratch.HOME.exists() else 'none')")


class Home(unittest.TestCase):
    def probe(self):
        done = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        home, seen = done.stdout.strip().splitlines()
        return Path(home), seen

    def test_a_home_a_killed_run_left_behind_is_not_the_next_ones(self):
        (ROOT / "tmp").mkdir(exist_ok=True)
        stale = ROOT / "tmp" / "home-4242"
        stale.mkdir(exist_ok=True)
        (stale / "state.json").write_text("{}", encoding="utf-8")
        self.addCleanup(shutil.rmtree, stale, ignore_errors=True)
        home, seen = self.probe()
        self.assertEqual(seen, "[]", "the process started in a home that was not empty")
        self.assertNotEqual(home, stale)

    def test_the_home_is_gone_when_the_process_ends(self):
        home, _ = self.probe()
        self.assertFalse(home.exists())


class Sent(test_cold.Case):
    """Every kind of message CacheWarmer sends by itself, at a size where each has something to say."""
    def one(self, context, minutes, **state):
        self.forget()
        (self.home / "state.json").unlink(missing_ok=True)
        self.put(**state)
        self.at(context, minutes=minutes)
        [text] = self.tick()
        return text

    def test_no_message_it_sends_by_itself_says_hand_off_or_handoff_begin(self):
        goal = {"file": str(self.goal_file), "every": 15, "since": ago(60)}
        stuck = {**goal, "count": cachewarmer.STUCK_AT, "last_reply": {"kind": "waiting", "text": "x", "at": ago(20)}}
        wait = {"at": ago(60), "until": None, "file": "the-file", "thread": None}
        last, big = {"settings": {"limit_hours": 1.5}}, 150_000
        sent = {
            "Your context is": self.one(385_000, 6), "Reminder: ": self.one(425_000, 6), "Last reminder: ": self.one(455_000, 6),
            "goes cold": self.one(big, 55, **last), "your wait stays": self.one(big, 55, waits={ME: wait}, **last),
            "Eve's off": self.one(big, 16, off=[ME], owner_set={ME: {"on": False, "at": ago(20)}}, handoff={ME: {"off_due": ago(20)}}),
            "goal ping": self.one(455_000, 20, goals={ME: goal}), "three answers": self.one(big, 16, goals={ME: stuck}),
            "is there; continue": self.one(455_000, 6, waits={ME: {**wait, "file": str(self.goal_file)}}),
            "only keeps your prompt cache warm": self.one(50_000, 55)}
        for part, text in sent.items():
            self.assertIn({"goes cold": "about to go cold", "Eve's off": "about to go cold"}.get(part, part), text)
            self.assertNotRegex(text.lower(), "hand[ -]?off", part)


if __name__ == "__main__":
    unittest.main()
