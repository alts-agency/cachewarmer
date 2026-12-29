"""`park <id>`: no pings until Eve types into the session (test_register.py has the waking)."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import support
import test_cli
import test_short
import cachewarmer


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


class Park(support.Home, unittest.TestCase):
    logged = test_short.ShortCheck.logged

    def setUp(self):
        test_cli.Cli.setUp(self)
        self.sessions(test_cli.row("quiet", 39))

    def state(self):
        return json.loads((self.home / "state.json").read_text(encoding="utf-8"))

    def parked_at(self, minutes, name="quiet"):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "state.json").write_text(json.dumps({"parked": {f"durable-{name}": ago(minutes)}}),
                                              encoding="utf-8")

    def test_park_takes_a_prefix_and_the_session_is_not_pinged(self):
        done = self.run_cli("park", "durable-q", "--by", "Eve")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(list(self.state()["parked"]), ["durable-quiet"])
        self.run_cli("check")
        self.assertEqual(self.sent(), [])
        self.assertIn("skipped parked 1", self.log())
        row = self.listed()["sessions"][0]
        self.assertEqual((row["warm"], row["reason"], row["next_ping"]), (False, "parked", None))

    def test_an_id_that_fits_none_or_several_parks_nothing(self):
        self.sessions(test_cli.row("quiet", 39), test_cli.row("quill", 39))
        for text in ("nobody", "durable-qui"):
            self.assertEqual(self.run_cli("park", text).returncode, 1, text)
        self.assertFalse((self.home / "state.json").exists())

    def test_a_later_write_to_the_log_does_not_wake_it(self):
        self.parked_at(60)                   # the last write is 21 minutes after the park
        self.run_cli("check")
        self.assertEqual(self.sent(), [])
        self.assertIn("durable-quiet", self.state()["parked"])

    def test_on_clears_it_and_other_changes_keep_it(self):
        self.run_cli("park", "durable-quiet", "--by", "Eve")
        self.run_cli("pause", "--until", "09:00", "--by", "Eve")
        self.run_cli("resume", "--by", "Eve")
        self.run_cli("set", "durable-quiet", "off", "--by", "Eve")
        self.assertIn("durable-quiet", self.state()["parked"])
        self.assertEqual(self.listed()["sessions"][0]["reason"], "off")
        self.run_cli("set", "durable-quiet", "on", "--by", "Eve")
        self.assertEqual(self.state()["parked"], {})
        self.run_cli("check")
        self.assertEqual(len(self.sent()), 1)

    def test_an_old_park_stays_while_the_session_runs_and_goes_7_days_after_it_stopped(self):
        self.parked_at(8 * 24 * 60)
        self.run_cli("check")
        self.assertIn("durable-quiet", self.state()["parked"])
        self.sessions()
        self.run_cli("check")                # it was seen running just now
        self.assertIn("durable-quiet", self.state()["parked"])
        self.parked_at(8 * 24 * 60)          # and with no sighting for as long
        self.run_cli("check")
        self.assertEqual(self.state()["parked"], {})

    def test_a_park_made_anew_while_a_check_judged_the_old_one_stays(self):
        self.parked_at(1)                    # on disk: newer than what the check read
        read = {"parked": {"durable-quiet": ago(8 * 24 * 60)}}
        with mock.patch.object(cachewarmer, "HOME", self.home):
            cachewarmer.drop_over({**cachewarmer.default_state(), **read}, [], cachewarmer.local_now())
        self.assertIn("durable-quiet", self.state()["parked"])

    def test_the_15_minute_check_leaves_a_5_minute_sessions_entry_alone(self):
        self.sessions(self.logged("five", 3.5))
        self.parked_at(60, "five")
        self.run_cli("check")
        self.assertIn("durable-five", self.state()["parked"])


if __name__ == "__main__":
    unittest.main()
