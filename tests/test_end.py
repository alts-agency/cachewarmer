"""After a handover the check ends the old session (stop it, off its lists) once it is idle and quiet, unless Eve
has typed into it since."""
import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_goal  # noqa: E402
import test_pause  # noqa: E402
import test_short  # noqa: E402

ME, NEXT = test_goal.ME, "durable-next"


class Case(test_pause.Case):
    def handed(self, old_quiet=16, **more):
        """Two running sessions, and the handover of quiet to next."""
        self.sessions(self.session(150_000, minutes=old_quiet, **more), self.session(30_000, minutes=1, name="next"))
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")      # what the handover has to hand over
        self.word()
        self.ran("handover", ME, NEXT)

    def stops(self):
        path = self.folder / "stops.jsonl"
        return [json.loads(line)[1] for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def lines(self, text):
        return [line for line in self.log().splitlines() if text in line]


class Ending(Case):
    def test_the_handover_writes_one_note_and_a_session_not_running_gets_none(self):
        self.handed()
        self.assertEqual(sorted(self.state()["ends"]), [ME])
        self.assertEqual(self.state()["ends"][ME]["tries"], 0)

    def test_an_old_session_that_is_not_running_gets_no_note(self):
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"))
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.word()
        old = self.session(150_000, minutes=16)
        self.sessions(self.session(30_000, minutes=1, name="next"))
        (self.folder / "saved.json").write_text(json.dumps({"sessions": [old]}), encoding="utf-8")
        self.ran("handover", ME, NEXT)
        self.assertEqual(self.state()["ends"], {})

    def test_an_idle_and_quiet_old_session_is_stopped_and_taken_off_the_lists(self):
        self.handed()
        self.tick()
        self.assertEqual(self.stops(), [ME])
        self.assertEqual(len(self.lines("handover: quiet ended")), 1)
        state = self.state()
        self.assertIn(ME, state["off"])
        self.assertEqual(state["ends"], {})
        self.tick()
        self.assertEqual(self.stops(), [ME], "once")

    def test_a_working_one_waits_and_is_ended_when_it_is_idle(self):
        self.handed(activity="working")
        self.tick()
        self.assertEqual(self.stops(), [])
        self.assertEqual(sorted(self.state()["ends"]), [ME])
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"))
        self.tick()
        self.assertEqual(self.stops(), [ME])

    def test_one_quiet_for_under_signal_idle_min_waits(self):
        self.handed(old_quiet=4)
        self.tick()
        self.assertEqual(self.stops(), [])
        self.sessions(self.session(150_000, minutes=5), self.session(30_000, minutes=1, name="next"))
        self.tick()
        self.assertEqual(self.stops(), [ME])

    def test_one_the_owner_typed_into_is_never_ended_and_the_log_says_so_once(self):
        self.handed()
        self.written("user", "wait, one more thing", -0.01)
        self.tick()
        self.tick()
        self.assertEqual(self.stops(), [])
        self.assertEqual(len(self.lines("handover: quiet not ended")), 1)
        self.assertIn("Eve wrote", self.lines("handover: quiet not ended")[0])
        self.assertEqual(self.state()["ends"], {})

    def typed_at(self, after_ms, spec="microseconds"):
        """Eve typed this long after the handover, by a log that stamps its lines as finely as `spec`."""
        self.handed()
        self.edit(lambda state: state["ends"][ME].update(at="2026-12-18T10:00:00.000900+00:00"))
        at = datetime.fromisoformat(self.state()["ends"][ME]["at"]) + timedelta(milliseconds=after_ms)
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "message", "timestamp": at.isoformat(timespec=spec).replace("+00:00", "Z"),
                                     "message": {"role": "user", "content": "wait"}}) + "\n")
        self.tick()

    def test_what_was_typed_in_the_same_moment_as_the_handover_counts(self):
        self.typed_at(0)                     # Windows' clock gives two calls the same time
        self.assertEqual(self.stops(), [])
        self.assertEqual(len(self.lines("handover: quiet not ended: Eve wrote")), 1)
        self.assertEqual(self.state()["ends"], {})

    def test_what_was_typed_right_after_it_counts_in_a_log_that_cuts_its_times_to_milliseconds(self):
        self.typed_at(0.05, "milliseconds")            # logged as before the handover
        self.assertEqual(self.stops(), [])
        self.assertEqual(self.state()["ends"], {})

    def test_what_was_typed_just_before_it_does_not_count(self):
        self.typed_at(-2)
        self.assertEqual(self.stops(), [ME])

    def test_what_was_typed_before_the_handover_does_not_count(self):
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"))
        self.ran("register", "--purpose", "lead of proj", "--when-idle", "warm")
        self.word()
        self.written("user", "go on", 10)
        self.ran("handover", ME, NEXT)
        self.tick()
        self.assertEqual(self.stops(), [ME])

    def test_a_stop_that_fails_is_tried_three_times_then_given_up(self):
        self.handed()
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "stop"}):
            for _ in range(5):
                self.tick()
        self.assertEqual(self.stops(), [ME] * 3)
        self.assertEqual(len(self.lines("handover: quiet not stopped")), 2)
        self.assertEqual(len(self.lines("handover: quiet given up")), 1)
        self.assertEqual(self.state()["ends"], {})
        self.assertNotIn(ME, self.state()["off"])

    def test_a_stop_that_fails_once_is_tried_again_and_works(self):
        self.handed()
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "stop"}):
            self.tick()
        self.assertEqual(self.state()["ends"][ME]["tries"], 1)
        self.tick()
        self.assertEqual(self.stops(), [ME, ME])
        self.assertEqual(len(self.lines("handover: quiet ended")), 1)

    def test_a_session_that_is_gone_by_itself_loses_its_note_without_a_word(self):
        self.handed()
        self.sessions(self.session(30_000, minutes=1, name="next"))
        self.tick()
        self.assertEqual(self.stops(), [])
        self.assertEqual(self.state()["ends"], {})
        self.assertEqual(self.lines("handover: quiet"), [])

    def test_a_note_that_does_not_read_is_left_out_and_the_check_goes_on(self):
        self.handed()
        self.edit(lambda state: state["ends"].update({ME: {"at": "not a time", "tries": "x"}}))
        self.assertEqual(cachewarmer.load_state()["ends"], {})
        self.tick()

    def test_a_session_with_a_note_gets_no_keep_warm_ping_and_one_on_5_minutes_is_ending_too_and_is_ended(self):
        self.handed(old_quiet=3.1, price=test_short.SHORT)
        self.assertEqual(self.tick(), [])
        self.assertNotIn("quiet", self.pinged())
        self.assertEqual(cachewarmer.next_ping(*self.why_args())[1], "ending")
        self.sessions(self.session(150_000, minutes=5.1, price=test_short.SHORT),
                      self.session(30_000, minutes=1, name="next"))
        self.tick()
        self.assertEqual(self.stops(), [ME])

    def test_pings_go_on_again_once_the_note_is_gone(self):
        self.handed(old_quiet=3.1, price=test_short.SHORT)
        self.written("user", "wait", -0.01)
        self.tick()
        self.assertEqual(self.state()["ends"], {})
        self.assertNotEqual(cachewarmer.next_ping(*self.why_args())[1], "ending")

    def why_args(self):
        session = cachewarmer.list_sessions()[0][0]
        return session, self.state(), session["modified"], cachewarmer.local_now()

    def test_the_old_one_is_not_ended_while_the_new_one_is_not_running_and_the_log_says_so_once(self):
        self.handed()
        self.assertEqual(self.state()["ends"][ME]["to"], NEXT)
        self.sessions(self.session(150_000, minutes=16))
        self.tick()
        self.tick()
        self.assertEqual(self.stops(), [])
        self.assertEqual(len(self.lines("handover: quiet not ended: its successor is not running")), 1)
        self.assertEqual(sorted(self.state()["ends"]), [ME])
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"))
        self.tick()
        self.assertEqual(self.stops(), [ME])

    def test_one_that_is_working_when_it_is_looked_at_again_is_not_stopped(self):
        self.handed()
        real = cachewarmer.written_since

        def woken(*args, **more):                  # between the check's list and the stop another agent woke it
            self.sessions({**self.session(150_000, minutes=16), "activity": "working"},
                          self.session(30_000, minutes=1, name="next"))
            return real(*args, **more)
        with mock.patch.object(cachewarmer, "written_since", woken):
            self.tick()
        self.assertEqual(self.stops(), [])
        self.assertEqual(sorted(self.state()["ends"]), [ME])
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"))
        self.tick()
        self.assertEqual(self.stops(), [ME])

    def test_a_list_that_cannot_be_read_again_stops_nothing(self):
        self.handed()
        real = cachewarmer.prime_rows
        calls = []

        def once(*args, **more):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("prime-agent sessions failed (exit 2)")
            return real(*args, **more)
        with mock.patch.object(cachewarmer, "prime_rows", once):
            self.tick()
        self.assertEqual(self.stops(), [])

    def test_a_stop_that_timed_out_and_did_stop_still_puts_the_session_off(self):
        self.handed()
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "stop"}):
            self.tick()
        self.assertEqual(self.state()["ends"][ME]["tries"], 1)
        self.sessions(self.session(30_000, minutes=1, name="next"))        # it had stopped after all
        self.tick()
        self.assertEqual(self.state()["ends"], {})
        self.assertIn(ME, self.state()["off"])
        self.assertEqual(len(self.lines(f"handover: {ME[:8]} ended")), 1)       # gone: only its id is known

    def test_the_id_put_off_has_its_changes_entry_so_the_row_says_who(self):
        self.handed()
        self.tick()
        change = self.state()["changes"][ME]
        self.assertEqual((change["what"], change["by"]), ("set off", "CacheWarmer after a handover"))

    def test_off_is_pruned_for_ids_that_are_not_the_owners_and_have_not_run_for_the_kept_days(self):
        old, recent = [(cachewarmer.local_now() - timedelta(days=days)).isoformat() for days in (8, 2)]

        def change(at):
            return {"what": "set off", "by": "CacheWarmer after a handover", "at": at}
        self.put(off=["durable-old", "durable-his", "durable-new", "durable-ran", "durable-nothing"],
                 owner_set={"durable-his": {"on": False, "at": old}},
                 changes={"durable-old": change(old), "durable-his": change(old), "durable-new": change(recent),
                          "durable-ran": change(old)},
                 seen={"durable-ran": recent})
        self.at(30_000, minutes=1, name="next")
        self.tick()
        state = self.state()
        self.assertEqual(sorted(state["off"]), ["durable-his", "durable-new", "durable-nothing", "durable-ran"])
        self.assertEqual(sorted(state["changes"]), ["durable-his", "durable-new", "durable-ran"])
        self.assertIn("durable-his", state["owner_set"])

    def test_an_off_id_that_is_running_is_noted_as_seen_so_its_stop_starts_the_count(self):
        self.put(off=[ME], changes={ME: {"what": "set off", "by": "CacheWarmer after a handover",
                                         "at": (cachewarmer.local_now() - timedelta(days=30)).isoformat()}})
        self.at(30_000, minutes=1)
        self.tick()
        self.assertIn(ME, self.state()["off"])
        self.assertIn(ME, self.state()["seen"])

    def test_a_log_grown_past_its_tail_in_which_the_owner_wrote_nothing_is_ended(self):
        self.handed()
        for _ in range(30):
            self.written("agent", "a long closing report " * 10, -0.01)
        with mock.patch.object(cachewarmer, "LOG_TAIL", 3000):
            self.tick()
        self.assertEqual(self.stops(), [ME])
        self.assertEqual(self.lines("handover: quiet not ended"), [])

    def test_while_the_successor_is_away_the_row_is_true_and_the_pings_go_on(self):
        self.handed(start=None)
        self.assertEqual(cachewarmer.next_ping(*self.why_args())[1], "ending")
        self.sessions(self.session(150_000, minutes=16, start=None))
        self.tick()
        self.assertTrue(self.state()["ends"][ME]["held"])
        self.assertNotEqual(cachewarmer.next_ping(*self.why_args())[1], "ending")
        self.assertNotEqual(cachewarmer.listing()["sessions"][0]["reason"], "ending")

    def test_a_note_older_than_the_kept_days_whose_successor_did_not_come_back_is_dropped_once(self):
        self.handed(start=None)
        self.sessions(self.session(150_000, minutes=16, start=None))
        self.edit(lambda state: state["ends"][ME].update(at=(cachewarmer.local_now() - timedelta(days=8)).isoformat()))
        self.tick()
        self.tick()
        self.assertEqual(self.state()["ends"], {})
        self.assertEqual(self.stops(), [])
        self.assertEqual(len(self.lines("handover: quiet given up: its successor did not come back")), 1)
        self.assertEqual(self.lines("its successor is not running"), [])

    def test_a_younger_note_waits(self):
        self.handed(start=None)
        self.sessions(self.session(150_000, minutes=16, start=None))
        self.edit(lambda state: state["ends"][ME].update(at=(cachewarmer.local_now() - timedelta(days=6)).isoformat()))
        self.tick()
        self.assertEqual(sorted(self.state()["ends"]), [ME])

    def test_a_list_with_a_row_that_did_not_read_or_is_recovering_ends_nothing_and_notes_nothing_as_gone(self):
        for broken in ({"sessionId": ME, "rlmDepth": 0, "lifecycle": "live"},
                       {**self.session(150_000, minutes=16), "lifecycle": "recovering"}):
            self.forget()
            (self.home / "state.json").unlink(missing_ok=True)
            self.handed()
            with mock.patch.dict(os.environ, {"FAKE_FAIL": "stop"}):
                self.tick()
            self.assertEqual(self.state()["ends"][ME]["tries"], 1)
            self.sessions(broken, self.session(30_000, minutes=1, name="next"))
            cachewarmer.check(short=True)
            self.assertEqual(sorted(self.state()["ends"]), [ME])
            self.assertNotIn(ME, self.state()["off"])

    def test_a_list_that_lacks_what_it_should_hold_waits_and_is_not_an_error_of_the_check(self):
        for error in (KeyError("sessions"), TypeError("not a list")):
            self.forget()
            (self.home / "state.json").unlink(missing_ok=True)
            self.handed()
            real = cachewarmer.prime_rows
            calls = []

            def once(*args, **more):
                calls.append(1)
                if len(calls) > 1:
                    raise error
                return real(*args, **more)
            with mock.patch.object(cachewarmer, "prime_rows", once):
                self.tick()
            self.assertEqual(self.stops(), [])
            self.assertEqual(self.lines("old session not ended"), [], error)

    def test_the_lock_wait_is_longer_than_the_longest_start(self):
        import start
        self.assertGreaterEqual(start.LOCK_WAIT, 420)       # --wait 240 + a loop step + the rename's 60 s, with room


    def test_a_successor_that_is_back_clears_held_so_the_old_one_is_ending_again_and_gets_no_ping(self):
        self.handed(old_quiet=3.1, price=test_short.SHORT)
        self.sessions(self.session(150_000, minutes=3.1, price=test_short.SHORT))
        self.tick()
        self.assertTrue(self.state()["ends"][ME]["held"])
        self.sessions(self.session(150_000, minutes=3.1, price=test_short.SHORT),
                      self.session(30_000, minutes=1, name="next"))
        self.forget()
        self.tick()
        self.assertNotIn("held", self.state()["ends"][ME])
        self.assertEqual(cachewarmer.next_ping(*self.why_args())[1], "ending")
        self.assertNotIn("quiet", self.pinged())

    JUNK = {"sessionId": "junk", "rlmDepth": 0, "lifecycle": "live"}

    def test_one_row_that_does_not_read_does_not_stop_the_ending_of_a_session_that_is_in_the_list(self):
        self.handed()
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"), self.JUNK)
        self.tick()
        self.assertEqual(self.stops(), [ME])
        self.assertIn(ME, self.state()["off"])

    def test_a_successor_missing_from_a_list_that_is_not_whole_is_not_said_to_be_away(self):
        self.handed()
        self.sessions(self.session(150_000, minutes=16), self.JUNK)
        self.tick()
        self.assertEqual(self.stops(), [])
        self.assertEqual(self.lines("successor"), [])
        self.assertNotIn("held", self.state()["ends"][ME])


    def test_what_one_note_finds_in_a_log_does_not_change_how_the_next_is_judged(self):
        self.handed()
        self.edit(lambda state: state["ends"].update({"durable-gone": {
            "at": cachewarmer.local_now().isoformat(), "tries": 1, "to": NEXT}}))
        self.sessions(self.session(150_000, minutes=16), self.session(30_000, minutes=1, name="next"), self.JUNK)
        self.written("user", "wait, one more thing", -0.01)             # the first note: Eve wrote, its log reads back whole
        self.tick()
        state = self.state()
        self.assertEqual(sorted(state["ends"]), ["durable-gone"])    # waits: the list is not whole, it may be the junk row
        self.assertNotIn("durable-gone", state["off"])


if __name__ == "__main__":
    unittest.main()
