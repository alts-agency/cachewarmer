"""`register`, who changed what, and a park that only Eve's own message ends."""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import support
import test_cli
import test_short
import cachewarmer


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def entry(minutes, role="user", kind="message", content="hi"):
    """One log line as prime-agent writes it: what Eve types is a `message` of role user, what a heartbeat or another
    agent sends is a `custom_message`."""
    sent = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    if kind != "message":
        return json.dumps({"type": "custom_message", "customType": kind, "content": 'a "user" word',
                           "timestamp": sent.isoformat()})
    return json.dumps({"type": "message", "message": {"role": role, "content": content,
                                                      "timestamp": int(sent.timestamp() * 1000)}})


STOPPED = "0123abcd-0000-4000-8000-000000000000"       # a full id this machine's list does not have


class Case(support.Home, unittest.TestCase):
    def setUp(self):
        test_cli.Cli.setUp(self)
        support.install(self)                # prime-agent, t3 and ssh stand-ins, called in this process
        patch = mock.patch.dict("os.environ")
        patch.start()
        self.addCleanup(patch.stop)
        self.sessions(self.logged("quiet", 39))

    def logged(self, name, minutes, *lines, price=test_short.LONG):
        """A running session whose last request was `minutes` ago, with these lines after it."""
        path = self.folder / f"{name}.jsonl"
        path.write_text("\n".join([test_short.reply(minutes, price), *lines]) + "\n", encoding="utf-8")
        return {**test_cli.row(name, minutes), "sessionFile": str(path)}

    def state(self):
        return json.loads((self.home / "state.json").read_text(encoding="utf-8"))

    def save(self, **state):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def edit_state(self, **more):
        self.save(**{**(self.state() if (self.home / "state.json").exists() else {}), **more})

    def any_size(self):
        """These tests are about who may park, not about the size: a session of 301k would be told to hand off first."""
        state = self.state() if (self.home / "state.json").exists() else {}
        self.save(**{**state, "settings": {**state.get("settings", {}), "context_reborn": 10 ** 9}})

    def as_session(self, who):
        """The commands from here on run in this session's shell; None: in none."""
        if who is None:
            os.environ.pop("RLM_SESSION_ID", None)
        else:
            os.environ["RLM_SESSION_ID"] = who

    def register(self, *more, when="warm", name="quiet"):
        done = self.run_cli("register", "--id", f"durable-{name}", "--purpose", "lead of proj", "--when-idle", when, *more)
        self.assertEqual(done.returncode, 0, done.stderr)

    def declared(self, cache, minutes=0):
        """As an older version registered it, whose `--cache` had `5m` too."""
        self.save(registered={"durable-quiet": {"purpose": "lead of proj", "when_idle": "warm", "cache": cache,
                                                "at": ago(minutes)}})

    def row(self, name="quiet"):
        return next(r for r in self.listed()["sessions"] if r["name"] == name)


class Register(Case):
    def test_each_when_idle_is_applied(self):
        self.as_session("durable-quiet")
        self.register(when="off")
        self.assertEqual(self.state()["off"], ["durable-quiet"])
        self.register(when="park")                                  # by the session itself: nothing is parked
        self.assertEqual((self.state()["off"], self.state()["parked"]), (["durable-quiet"], {}))
        self.register(when="warm")
        self.assertEqual((self.state()["off"], self.state()["parked"]), ([], {}))
        saved = self.state()["registered"]["durable-quiet"]
        self.assertEqual((saved["purpose"], saved["when_idle"], saved["cache"]), ("lead of proj", "warm", None))
        self.as_session(None)                                       # Eve's register park does park
        self.register("--by", "Eve", when="park")
        self.assertIn("durable-quiet", self.state()["parked"])

    def test_the_id_is_the_sessions_own_by_default_and_may_be_its_start(self):
        cachewarmer.os.environ["RLM_SESSION_ID"] = "durable-q"
        done = self.run_cli("register", "--purpose", "a\nlead", "--when-idle", "warm")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.state()["registered"]["durable-quiet"]["purpose"], "a lead")
        self.assertEqual(self.state()["changes"]["durable-quiet"]["by"], "session durable-q")

    def test_with_no_id_at_all_or_an_unknown_one_nothing_is_saved(self):
        for args in ((), ("--id", "nobody")):
            self.assertEqual(self.run_cli("register", *args, "--purpose", "x", "--when-idle", "warm").returncode, 1)
        self.assertFalse((self.home / "state.json").exists())

    def test_a_declared_cache_wins_over_the_guess_both_ways(self):
        self.as_session("durable-quiet")
        self.sessions(self.logged("quiet", 3.5))                    # its log says 1 hour
        self.assertEqual((self.row()["cache"], self.row()["cache_from"], self.row()["registered"]),
                         ("1h", "detected", False))
        self.declared("5m")
        row = self.row()
        self.assertEqual((row["cache"], row["cache_from"], row["purpose"], row["registered"]),
                         ("5m", "declared", "lead of proj", True))
        self.assertEqual(row["reason"], "5-minute cache")
        self.sessions(self.logged("quiet", 3.5, price=test_short.SHORT))    # its log says 5 minutes
        self.register("--cache", "1h")
        self.assertEqual(self.row()["cache"], "1h")
        self.assertIsNotNone(self.row()["next_ping"])

    def test_a_cache_write_after_the_registration_beats_what_it_declared(self):
        self.save(registered={"durable-quiet": {"purpose": "p", "when_idle": "warm", "cache": "5m", "at": ago(60)}})
        self.sessions(self.logged("quiet", 3.5))                    # woken on 1 hour, and wrote since
        row = self.row()
        self.assertEqual((row["cache"], row["cache_from"]), ("1h", "detected"))
        self.run_cli("check", "--short")
        self.assertEqual(self.sent(), [])

    def test_a_request_that_only_read_after_the_registration_leaves_what_it_declared(self):
        path = self.folder / "quiet.jsonl"
        path.write_text(test_short.reply(90) + "\n" + test_short.reply(3.5, write=0) + "\n", encoding="utf-8")
        self.sessions({**test_cli.row("quiet", 3.5), "sessionFile": str(path)})
        self.save(registered={"durable-quiet": {"purpose": "p", "when_idle": "warm", "cache": "1h", "at": ago(60)}})
        self.assertEqual((self.row()["cache"], self.row()["cache_from"]), ("1h", "declared"))

    def test_a_session_that_registers_again_without_a_cache_keeps_the_one_it_declared(self):
        self.as_session("durable-quiet")
        self.sessions(self.logged("quiet", 5, price=test_short.SHORT))
        self.declared("5m")
        first = self.state()["registered"]["durable-quiet"]
        self.register()
        kept = self.state()["registered"]["durable-quiet"]
        self.assertEqual((kept["cache"], kept["at"]), ("5m", first["at"]))

    def test_a_stranger_fills_a_cache_nobody_declared_unless_the_log_says_otherwise(self):
        for price, filled in ((test_short.LONG, "1h"), (None, "1h"), (test_short.SHORT, None)):          # None: no log, nothing against it
            self.save()
            self.sessions(self.logged("quiet", 5, price=price) if price else test_cli.row("quiet", 39))
            self.as_session("durable-quiet")
            self.register()                          # itself, saying no cache
            self.as_session(None)
            self.register("--cache", "1h")           # then its launcher
            self.assertEqual(self.state()["registered"]["durable-quiet"]["cache"], filled)
        self.assertIn("change refused: register --cache 1h quiet", self.log())

    def test_no_anthropic_cache_is_null(self):
        self.sessions(test_cli.row("quiet", 39))
        row = self.row()
        self.assertEqual((row["cache"], row["cache_from"], row["purpose"], row["changed"]),
                         (None, "unknown", None, None))

    def test_an_entry_of_a_session_not_running_for_7_days_is_dropped(self):
        old = {"purpose": "p", "when_idle": "warm", "cache": None, "at": ago(20 * 24 * 60)}
        self.save(registered={"durable-quiet": old, "gone": old, "lately": old},
                  seen={"lately": ago(6 * 24 * 60)}, parked={"gone": ago(8 * 24 * 60)},
                  changes={"gone": {"what": "park", "by": "cli", "at": ago(8 * 24 * 60)}})
        self.run_cli("check", "--dry-run")
        self.assertEqual(len(self.state()["registered"]), 3)
        self.run_cli("check")
        state = self.state()
        self.assertEqual(sorted(state["registered"]), ["durable-quiet", "lately"])
        self.assertEqual((state["parked"], state["changes"]), ({}, {}))
        self.assertIn("durable-quiet", state["seen"])

    def test_the_15_minute_check_does_not_take_a_5_minute_session_for_gone(self):
        self.sessions(self.logged("quiet", 3.5, price=test_short.SHORT))
        old = {"purpose": "p", "when_idle": "warm", "cache": "5m", "at": ago(20 * 24 * 60)}
        self.save(registered={"durable-quiet": old})
        self.run_cli("check")
        self.assertIn("durable-quiet", self.state()["registered"])


class Forgetting(Case):
    def test_a_park_made_anew_while_a_check_woke_the_old_one_stays(self):
        newer = ago(1)
        self.save(parked={"durable-quiet": newer})
        read = {**cachewarmer.default_state(), "parked": {"durable-quiet": ago(60)}}
        typed = datetime.now(timezone.utc) - timedelta(minutes=30)
        with mock.patch.object(cachewarmer, "HOME", self.home):
            cachewarmer.drop_over(read, [{"sessionId": "durable-quiet", "name": "quiet", "typed": typed}],
                                  cachewarmer.local_now())
        self.assertEqual(self.state()["parked"], {"durable-quiet": newer})

    def test_when_it_was_seen_running_is_written_at_most_once_a_day(self):
        entry_ = {"purpose": "p", "when_idle": "warm", "cache": None, "at": ago(60)}
        for minutes, kept in ((23 * 60, True), (25 * 60, False)):
            noted = ago(minutes)
            self.save(registered={"durable-quiet": entry_}, seen={"durable-quiet": noted})
            self.run_cli("check")
            self.assertEqual(self.state()["seen"]["durable-quiet"] == noted, kept, minutes)

    def test_an_off_session_keeps_who_switched_it_off(self):
        change = {"what": "set off", "by": "Eve", "at": ago(30 * 24 * 60)}
        self.save(off=["gone"], changes={"gone": change, "older": change},
                  owner_set={"gone": {"on": False, "at": change["at"]}},          # his switch: never pruned
                  registered={"durable-quiet": {"purpose": "p", "when_idle": "warm", "cache": None, "at": ago(60)}})
        self.run_cli("check")                # it writes: the registered session is seen
        self.assertEqual(list(self.state()["changes"]), ["gone"])


class WokenByOwner(Case):
    def test_a_heartbeat_and_an_agent_message_leave_it_parked(self):
        self.sessions(self.logged("quiet", 39, entry(39, kind="heartbeat_prompt"), entry(39, kind="agent_message")))
        self.save(parked={"durable-quiet": ago(60)})
        self.run_cli("check")
        self.assertEqual(self.sent(), [])
        self.assertIn("durable-quiet", self.state()["parked"])
        self.assertEqual(self.row()["reason"], "parked")

    def test_a_message_from_the_owner_after_the_park_ends_it(self):
        self.sessions(self.logged("quiet", 39, entry(39), entry(39, kind="heartbeat_prompt")))
        self.save(parked={"durable-quiet": ago(60)})
        self.assertTrue(self.row()["warm"])
        self.run_cli("check")
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.state()["parked"], {})
        self.assertIn("change: wake quiet by Eve", self.log())
        self.assertEqual(self.row()["changed"]["by"], "Eve")

    PROGRAMS = ('[T3 Code: this message came through T3 Code\'s tools, not from the user typing in this chat.]\n\ngo',
                '[T3 Code: the agent in T3 thread "x" sent this message, not the user.]\n\ndone',
                "<provider_quota_resumed>\nThe provider usage limit has been reported as reset.",
                "<t3_code_instructions>\nrules\n</t3_code_instructions>\n<user_request>\ngo on")

    def test_a_programs_message_of_role_user_leaves_it_parked(self):
        for content in (*self.PROGRAMS, [{"type": "text", "text": self.PROGRAMS[1]}]):
            self.sessions(self.logged("quiet", 39, entry(39, content=content)))
            self.save(parked={"durable-quiet": ago(60)})
            self.run_cli("check")
            self.assertEqual(self.sent(), [], content)
            self.assertIn("durable-quiet", self.state()["parked"])

    def test_what_the_owner_typed_before_a_programs_message_still_ends_it(self):
        for typed in ("hi", [{"type": "image"}]):
            lines = entry(50, content=typed), entry(39, content=self.PROGRAMS[2])
            self.sessions(self.logged("quiet", 39, *lines))
            self.save(parked={"durable-quiet": ago(60)})
            self.assertTrue(self.row()["warm"], typed)

    def test_a_message_from_before_the_park_does_not(self):
        self.sessions(self.logged("quiet", 39, entry(70)))
        self.save(parked={"durable-quiet": ago(60)})
        self.run_cli("check")
        self.assertEqual(self.sent(), [])


class OwnersSwitch(Case):
    def refused(self, *args, code=1):
        done = self.run_cli(*args)
        self.assertEqual(done.returncode, code, done.stderr)
        self.assertIn("change refused: ", done.stderr)
        who = f"session {os.environ['RLM_SESSION_ID']}" if "RLM_SESSION_ID" in os.environ else "cli"
        self.assertRegex(self.log().splitlines()[-1], rf"change refused: .* quiet by {who} \(Eve set it \d+ \w{{3}} ")

    def test_only_the_session_itself_or_the_owner_lifts_a_park(self):
        self.any_size()
        self.as_session("durable-quiet")
        self.edit_state(parked={"durable-quiet": ago(1)})       # the park a handover gives
        for who, args, code in (("durable-other", ("set", "durable-quiet", "on"), 1),
                                ("durable-other", ("register", "--id", "durable-quiet", "--purpose", "lead of x",
                                                   "--when-idle", "warm"), 0),
                                (None, ("set", "durable-quiet", "on"), 1)):
            self.as_session(who)
            done = self.run_cli(*args)
            self.assertEqual(done.returncode, code, done.stderr)
            self.assertIn("only the session itself or Eve may lift its park", done.stderr)
            self.assertIn("change refused: ", self.log().splitlines()[-1])
            self.assertIn("durable-quiet", self.state()["parked"])
        self.as_session("durable-quiet")
        self.assertEqual(self.run_cli("set", "durable-quiet", "on").returncode, 0)
        self.assertEqual(self.state()["parked"], {})
        self.edit_state(parked={"durable-quiet": ago(1)})
        self.as_session(None)                       # his tray, or him at a terminal
        self.assertEqual(self.run_cli("set", "durable-quiet", "on", "--by", "Eve").returncode, 0)
        self.assertEqual(self.state()["parked"], {})

    def test_off_by_owner_stays_off_whoever_else_asks(self):
        self.any_size()
        self.run_cli("set", "durable-quiet", "off", "--by", "Eve")
        self.refused("set", "durable-quiet", "on")
        self.as_session("durable-quiet")
        self.assertEqual(self.run_cli("park", "durable-quiet").returncode, 0)        # no park needed: nothing happens
        self.refused("register", "--id", "durable-quiet", "--purpose", "x", "--when-idle", "warm", code=0)
        self.assertEqual(self.run_cli("register", "--id", "durable-quiet", "--purpose", "x", "--when-idle", "park").returncode, 0)
        state = self.state()
        self.assertEqual((state["off"], state["parked"]), (["durable-quiet"], {}))
        self.assertEqual(state["registered"]["durable-quiet"]["purpose"], "x")       # the rest is taken
        self.assertEqual(self.run_cli("set", "durable-quiet", "off").returncode, 0)  # agreeing is no refusal
        self.assertEqual(self.state()["changes"]["durable-quiet"]["by"], "Eve")

    def test_warm_by_owner_is_not_switched_off_and_the_session_asking_to_park_is_told_none_is_needed(self):
        self.any_size()
        self.run_cli("set", "durable-quiet", "on", "--by", "Eve")
        self.refused("set", "durable-quiet", "off")
        self.as_session("durable-quiet")
        self.refused("register", "--id", "durable-quiet", "--purpose", "x", "--when-idle", "off", code=0)
        self.assertEqual(self.state()["off"], [])
        done = self.run_cli("park", "durable-quiet")
        self.assertEqual((done.returncode, done.stdout, self.state()["parked"]), (0, cachewarmer.for_owner(cachewarmer.NO_PARK) + "\n", {}))
        self.refused("set", "durable-quiet", "off")                   # the ask in between changes nothing about that
        self.as_session(None)
        self.assertEqual(self.run_cli("park", "durable-quiet", "--by", "Eve").returncode, 0)
        self.assertIn("durable-quiet", self.state()["parked"])

    def test_the_owner_always_gets_what_he_asks(self):
        for args in (("set", "durable-quiet", "off"), ("set", "durable-quiet", "on"),
                     ("register", "--id", "durable-quiet", "--purpose", "x", "--when-idle", "off"),
                     ("set", "durable-quiet", "on")):
            done = self.run_cli(*args, "--by", "Eve")
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.state()["off"], [])
        self.assertNotIn("refused", self.log())


class OnlyItselfOrOwner(Case):
    STOPPING = (("set", "durable-quiet", "off"), ("park", "durable-quiet"))

    def test_another_session_or_a_plain_command_line_cannot_stop_the_warming(self):
        for who in (None, "durable-other"):
            self.as_session(who)
            for args in self.STOPPING:
                done = self.run_cli(*args)
                self.assertEqual(done.returncode, 1, args)
                self.assertIn("change refused: ", done.stderr)
            for when in ("off", "park"):
                done = self.run_cli("register", "--id", "durable-quiet", "--purpose", "x", "--when-idle", when)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("change refused: ", done.stderr)
        self.assertEqual((self.state()["off"], self.state()["parked"]), ([], {}))

    def test_the_session_itself_and_the_owner_can(self):
        for args in self.STOPPING[::-1]:      # the park first: a switch of Eve off refuses one
            self.as_session("durable-quiet")
            self.assertEqual(self.run_cli(*args).returncode, 0, args)
            self.as_session(None)
            self.assertEqual(self.run_cli(*args, "--by", "Eve").returncode, 0, args)

    def test_a_session_naming_itself_by_the_start_of_its_id_is_still_itself(self):
        self.as_session("durable-quiet")
        for args in (("park", "durable-q"), ("set", "durable-q", "off")):
            done = self.run_cli(*args)
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_session_that_is_not_running_may_be_switched_off_by_anyone(self):
        self.sessions(test_cli.row("quiet", 39, lifecycle="saved"))
        for key in ("durable-quiet", STOPPED):
            done = self.run_cli("set", key, "off")
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.state()["off"], sorted(["durable-quiet", STOPPED]))

    def test_when_the_list_cannot_be_read_nobody_else_can_tell_that_it_is_stopped(self):
        self.assertEqual(self.run_cli("set", STOPPED, "off", fail="sessions").returncode, 1)
        self.assertEqual(self.run_cli("set", STOPPED, "off", "--by", "Eve", fail="sessions").returncode, 0)

    def test_set_takes_the_start_of_an_id_and_refuses_one_that_fits_nothing(self):
        self.assertEqual(self.run_cli("set", "durable-q", "off", "--by", "Eve").returncode, 0)
        self.assertEqual(self.state()["off"], ["durable-quiet"])
        self.assertIn("change: set off quiet by Eve", self.log())
        self.assertEqual(self.run_cli("set", "durable-q", "on", "--by", "Eve").returncode, 0)
        self.assertEqual(self.state()["off"], [])
        self.sessions(test_cli.row("quiet", 39), test_cli.row("quill", 39))
        for text in ("nobody", "durable-qui"):
            self.assertEqual(self.run_cli("set", text, "off", "--by", "Eve").returncode, 1, text)
        self.assertEqual(self.state()["off"], [])

    def test_only_itself_or_the_owner_changes_the_cache_it_declared(self):
        self.sessions(self.logged("quiet", 3.5, price=test_short.SHORT))
        self.declared("5m")
        self.as_session("durable-other")
        first = self.state()["registered"]["durable-quiet"]
        self.assertEqual(first["cache"], "5m")
        for more in (("--cache", "1h"), ()):
            self.register(*more)
            kept = self.state()["registered"]["durable-quiet"]
            self.assertEqual((kept["cache"], kept["at"]), ("5m", first["at"]), more)
        self.assertIn("change refused: register --cache 1h quiet by session durable-other", self.log())
        for who, by in (("durable-quiet", ()), (None, ("--by", "Eve"))):
            self.declared("5m")
            self.as_session(who)
            self.register("--cache", "1h", *by)
            self.assertEqual(self.state()["registered"]["durable-quiet"]["cache"], "1h", who)


class OwnersParkAndPause(Case):
    def test_nobody_else_ends_a_park_the_owner_made(self):
        self.any_size()
        self.assertEqual(self.run_cli("park", "durable-quiet", "--by", "Eve").returncode, 0)
        at = self.state()["parked"]["durable-quiet"]
        self.assertEqual(self.run_cli("set", "durable-quiet", "on").returncode, 1)
        self.as_session("durable-quiet")
        self.assertEqual(self.run_cli("park", "durable-quiet").returncode, 0)       # no park needed: nothing changes
        self.register(when="warm")
        self.register(when="park")
        self.assertEqual(self.state()["parked"], {"durable-quiet": at})
        self.assertEqual(self.state()["changes"]["durable-quiet"]["by"], "Eve")
        self.assertIn("(Eve parked it ", self.log())

    def test_it_holds_no_longer_once_the_owner_has_typed(self):
        self.run_cli("park", "durable-quiet", "--by", "Eve")
        self.sessions(self.logged("quiet", 39, entry(-1)))
        done = self.run_cli("set", "durable-quiet", "on")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.state()["parked"], {})

    def test_the_owner_ends_his_own_park(self):
        self.run_cli("park", "durable-quiet", "--by", "Eve")
        self.assertEqual(self.run_cli("set", "durable-quiet", "on", "--by", "Eve").returncode, 0)
        self.assertEqual(self.state()["parked"], {})
        self.as_session("durable-quiet")
        self.assertEqual(self.run_cli("park", "durable-quiet").returncode, 0)       # his old park holds nothing
        self.assertEqual(self.run_cli("park", "durable-quiet").returncode, 0)

    def test_only_the_owner_pauses_and_resumes(self):
        for who in (None, "durable-quiet"):
            self.as_session(who)
            for args in (("pause", "--until", "09:00"), ("resume",)):
                done = self.run_cli(*args)
                self.assertEqual(done.returncode, 1, args)
                self.assertIn("change refused: ", done.stderr)
                self.assertIn("(only Eve pauses and resumes)", self.log().splitlines()[-1])
        self.assertIsNone(self.state()["paused_until"])
        self.as_session(None)
        self.assertEqual(self.run_cli("pause", "--until", "09:00", "--by", "Eve").returncode, 0)
        until = self.state()["paused_until"]
        self.assertEqual(self.run_cli("pause", "--until", ago(60)).returncode, 1)
        self.assertEqual(self.state()["paused_until"], until)
        self.assertEqual(self.run_cli("resume", "--by", "Eve").returncode, 0)
        self.assertIsNone(self.state()["paused_until"])


class WhoIsOwner(Case):
    def test_any_casing_of_the_name_is_the_owner(self):
        self.assertEqual(self.run_cli("set", "durable-quiet", "off", "--by", " eVE ").returncode, 0)
        self.assertEqual(self.state()["changes"]["durable-quiet"]["by"], "Eve")
        self.assertEqual(self.run_cli("set", "durable-quiet", "on").returncode, 1)

    def test_a_session_cannot_say_it_is_the_owner(self):
        self.as_session("durable-quiet")
        for name in ("Eve", "eve", "EVE"):
            for args in (("set", "durable-quiet", "on"), ("resume",),
                         ("register", "--purpose", "x", "--when-idle", "warm")):
                done = self.run_cli(*args, "--by", name)
                self.assertEqual(done.returncode, 1, args)
                self.assertIn("change refused: ", done.stderr)
        self.assertFalse((self.home / "state.json").exists())
        for what, whom in (("set", "durable-quiet"), ("resume", "all"), ("register", "durable-quiet")):
            self.assertIn(f"change refused: {what} {whom} by Eve (session durable-quiet may not say it is Eve: "
                          "quote the message of Eve that says it", self.log())


class OtherVersion(Case):
    """What another version left in the state."""

    def test_a_setting_and_a_field_that_no_line_knows_load_without_a_word_and_stay(self):
        at = "2026-12-20T10:00:00+08:00"
        kept = {"purpose": "lead of p", "when_idle": "warm", "cache": "5m", "at": at, "unknown": at}
        for tried in ({"durable-quiet": at}, {"x": "nope"}):
            self.save(flip_tried=tried, settings={"tell": ["say", "{line}"], "limit_hours": 7},
                      registered={"durable-quiet": kept, "durable-gone": kept})
            self.assertEqual(self.run_cli("list", "--json").returncode, 0)
            self.assertFalse((self.home / "cachewarmer.log").exists())
            done = self.run_cli("set", "durable-quiet", "on", "--by", "Eve")
            self.assertEqual(done.returncode, 0, done.stderr)
            state = self.state()
            self.assertEqual(state["registered"], {"durable-quiet": kept, "durable-gone": kept})
            self.assertNotIn("flip_tried", state)
            self.assertEqual(state["settings"]["tell"], ["say", "{line}"])
            self.assertEqual(state["settings"]["limit_hours"], 7)
            self.assertNotIn("state: ", self.log())
            (self.home / "cachewarmer.log").unlink()

    def test_one_started_on_5_minutes_that_writes_on_1_hour_is_an_ordinary_1_hour_session(self):
        self.save(registered={"durable-quiet": {"purpose": "lead of p", "when_idle": "warm", "cache": "5m",
                                                "at": ago(90)}})
        for minutes, sends in ((12, 0), (39, 1)):
            path = self.folder / "quiet.jsonl"
            row = {**self.logged("quiet", minutes), "attachedClients": 0}
            path.write_text(test_short.reply(minutes + 1) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
            self.sessions(row)
            shown, = self.listed()["sessions"]
            self.assertEqual(shown["cache"], "1h")
            self.assertFalse({"started", "flipped"} & set(shown))
            self.assertEqual(self.run_cli("check").returncode, 0)
            self.assertEqual([call[:3] for call in self.sent()], [["send", "--follow-up", "active-quiet"]] * sends)
        self.assertNotIn(" cache: ", self.log())


class TwoWriters(Case):
    def test_neither_loses_what_the_other_wrote(self):
        code = ("import sys, cachewarmer\n"
                "for number in range(25):\n"
                "    key = f'{sys.argv[1]}-{number}'\n"
                "    cachewarmer._update(lambda state: state['owner_set'].update({key: 1}))\n")
        env = dict(os.environ, CACHEWARMER_HOME=str(self.home), PYTHONPATH=str(test_cli.ROOT))
        writers = [subprocess.Popen([sys.executable, "-c", code, name], env=env, stderr=subprocess.PIPE, text=True)
                   for name in ("a", "b")]
        for writer in writers:
            error = writer.communicate(timeout=60)[1]
            self.assertEqual(writer.returncode, 0, error)
        self.assertEqual(len(self.state()["owner_set"]), 50)


class Who(Case):
    def test_every_change_is_logged_and_kept_with_who(self):
        self.as_session(None)
        for args, what, key in ((("set", "durable-quiet", "off"), "set off", "durable-quiet"),
                                (("set", "durable-quiet", "on"), "set on", "durable-quiet"),
                                (("park", "durable-q"), "park", "durable-quiet"),
                                (("register", "--id", "durable-quiet", "--purpose", "x", "--when-idle", "off"),
                                 "register off", "durable-quiet"),
                                (("pause", "--until", "09:00"), "pause", "all"),
                                (("resume",), "resume", "all")):
            done = self.run_cli(*args, "--by", "Eve")
            self.assertEqual(done.returncode, 0, done.stderr)
            kept = self.state()["changes"][key]
            self.assertEqual((kept["what"], kept["by"]), (what, "Eve"))
            self.assertTrue(datetime.fromisoformat(kept["at"]).tzinfo)
            name = "all" if key == "all" else "quiet"
            self.assertTrue(self.log().rstrip().endswith(f"change: {what} {name} by Eve"), self.log())
        self.assertEqual(self.row()["changed"]["what"], "register off")

    def test_with_no_by_it_is_the_session_or_the_command_line(self):
        on = ("set", "durable-quiet", "on")
        self.run_cli(*on)
        self.assertEqual(self.state()["changes"]["durable-quiet"]["by"], "cli")
        self.as_session("abc")
        self.run_cli(*on)
        self.assertEqual(self.state()["changes"]["durable-quiet"]["by"], "session abc")
        self.run_cli(*on, "--by", "a\nb")
        self.assertEqual(len(self.log().splitlines()), 3)

    def test_a_switch_works_when_the_sessions_cannot_be_listed(self):
        done = self.run_cli("set", STOPPED, "off", "--by", "Eve", fail="sessions")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("change: set off 0123abcd by Eve", self.log())


class Named(unittest.TestCase):
    def test_the_purpose_of_an_unregistered_session_comes_from_its_name(self):
        cases = {"marketwatch_SGT0412262022": "lead of marketwatch",
                 "marketwatch_steward_SGT2811261605": "steward of marketwatch", "0a1b2c3d": None, "notes": None,
                 "webshop_steward_UTC1512261650": "steward of webshop", "webshop_CEST1512261650": "lead of webshop",
                 "webshop_HTTP2": None, "webshop_UTC": None, "webshop_utc1512261650": None}
        for name, purpose in cases.items():
            self.assertEqual(cachewarmer.purpose_of_name({"name": name}), purpose, name)


if __name__ == "__main__":
    unittest.main()
