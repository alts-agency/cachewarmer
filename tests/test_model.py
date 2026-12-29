"""`list --json`: the model a session runs on, the mark of one that is not in `models_ok`, and the lead of a helper's folder."""
import json
import unittest

import support
import cachewarmer  # after support, which finds it
import test_cli
import test_register
import tray
from test_register import ago

FABLE, OPUS, SONNET = "claude-fable-5-2", "claude-opus-5-6", "claude-sonnet-5-6"
STEWARD, LEAD = "price list steward of marketwatch", "lead of marketwatch"
SAVED = (support.ROOT / "tests/logs/model_cccc3333.jsonl").read_text(encoding="utf-8").splitlines()    # a made one


def change(model):
    return json.dumps({"type": "model_change", "provider": "anthropic", "modelId": model})


def reply(model):
    return json.dumps({"type": "message", "message": {"role": "assistant", "provider": "anthropic", "model": model}})


class Case(test_register.Case):
    def on(self, name, *lines):
        """A running session with just these lines in its log."""
        path = self.folder / f"{name}.jsonl"
        path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        return {**test_cli.row(name, 5), "sessionFile": str(path)}

    def rows(self):
        return {row["name"]: row for row in self.listed()["sessions"]}


class Model(Case):
    def model(self, *lines):
        self.sessions(self.on("quiet", *lines))
        return self.rows()["quiet"]["model"]

    def test_a_saved_log_whose_model_changed_with_no_second_model_change(self):
        self.assertEqual(sum('"model_change"' in line for line in SAVED), 1)
        self.assertEqual(self.model(*SAVED), OPUS)
        self.assertEqual(self.model(*[line for line in SAVED if OPUS not in line]), FABLE)

    def test_the_newer_of_the_last_reply_and_the_last_model_change_counts(self):
        self.assertEqual(self.model(change(FABLE), reply(FABLE), reply(FABLE), reply(OPUS)), OPUS)
        self.assertEqual(self.model(change(SONNET), reply(OPUS)), OPUS)
        self.assertEqual(self.model(reply(OPUS), change(FABLE), change(SONNET)), SONNET)
        self.assertEqual(self.model(reply(OPUS), change(SONNET), change(None), change("")), SONNET)

    def test_a_model_just_changed_shows_in_the_row_and_is_what_the_setting_is_held_against(self):
        self.save(settings={"models_ok": [OPUS]})
        for lines, shown, wrong in (([reply(OPUS), change(SONNET)], "Sonnet 5.6", True),
                                    ([change(SONNET), reply(OPUS)], "Opus 5.6", False)):
            self.model(*lines)
            row = tray.drawn(self.rows()["quiet"], "laptop", cachewarmer.local_now(), None, False, True)
            self.assertEqual((row["model"], row["model_wrong"]), (shown, wrong))

    def test_it_is_found_behind_a_line_longer_than_the_tail(self):
        long = json.dumps({"type": "message", "message": {"role": "toolResult", "content": "x" * 4_300_000}})
        self.assertGreater(len(long), cachewarmer.LOG_TAIL)
        self.assertEqual(self.model(change(FABLE), reply(OPUS), long), OPUS)
        self.assertEqual(self.model(reply(OPUS), change(SONNET), long), SONNET)

    def test_without_a_reply_that_names_one_the_newest_model_change_counts(self):
        self.assertEqual(self.model(change(OPUS), change(FABLE)), FABLE)
        self.assertEqual(self.model(change(FABLE), reply(None), reply("")), FABLE)

    def test_a_request_of_the_harness_does_not_count(self):
        usage = json.dumps({"type": "custom", "customType": "model_usage", "data": {"role": "assistant", "model": OPUS}})
        self.assertEqual(self.model(change(FABLE), usage), FABLE)

    def test_no_log_or_one_that_says_neither_is_null(self):
        self.assertIsNone(self.model())
        self.assertIsNone(self.model('{"type": "model_change"}', '{"message": "assistant"}', '["assistant"]', '"assistant" {'))
        self.sessions(test_cli.row("none", 5), {**test_cli.row("gone", 5), "sessionFile": str(self.folder / "no.jsonl")})
        self.assertEqual([row["model"] for row in self.rows().values()], [None, None])

    def test_only_a_known_model_that_is_not_in_the_setting_is_marked(self):
        self.sessions(self.on("fable", reply(FABLE)), self.on("opus", reply(OPUS)), self.on("unknown"))
        self.save(settings={"models_ok": [OPUS]})
        rows = self.rows()
        self.assertIs(rows["fable"]["model_ok"], False)
        self.assertNotIn("model_ok", rows["opus"])
        self.assertNotIn("model_ok", rows["unknown"])

    def test_a_setting_that_is_missing_empty_or_no_list_marks_nothing(self):
        self.sessions(self.on("fable", reply(FABLE)))
        for settings in ({}, *({"models_ok": value} for value in ([], OPUS, None, 5, {OPUS: 1}, [5, None]))):
            self.save(settings=settings)
            self.assertNotIn("model_ok", self.rows()["fable"], settings)


class FolderLead(Case):
    def setUp(self):
        super().setUp()
        self.sessions(*(test_cli.row(name, 5) for name in ("a", "b", "helper")),
                      test_cli.row("far", 5, cwd="C:\\work\\other"))

    def enrol(self, name, purpose, *more, when="warm"):
        self.as_session(f"durable-{name}")
        done = self.run_cli("register", "--purpose", purpose, "--when-idle", when, *more)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.as_session(None)

    def lead(self, name="helper"):
        return self.rows()[name].get("folder_lead")

    def test_a_helper_names_the_lead_of_its_folder_and_nobody_else_has_the_key(self):
        self.enrol("a", "Lead of marketwatch")
        self.enrol("helper", STEWARD)
        self.enrol("far", STEWARD)
        rows = self.rows()
        self.assertEqual(rows["helper"]["folder_lead"], {"sessionId": "durable-a", "name": "a"})
        for name in ("a", "b", "far"):               # the lead, one not registered, one in a folder without a lead
            self.assertNotIn("folder_lead", rows[name])

    def test_a_name_like_a_leads_is_no_registration_and_a_lead_that_stopped_does_not_count(self):
        self.enrol("a", LEAD)
        self.enrol("helper", STEWARD)
        self.sessions(test_cli.row("marketwatch_SGT1512261650", 5), test_cli.row("helper", 5))
        self.assertIsNone(self.lead())

    def test_of_two_leads_the_one_registered_last_also_where_its_cache_keeps_the_old_time(self):
        self.enrol("helper", STEWARD)
        self.enrol("a", LEAD, "--cache", "1h")
        self.enrol("b", LEAD)
        self.assertEqual(self.lead()["name"], "b")
        kept = self.state()["registered"]["durable-a"]["at"]
        self.enrol("a", LEAD)
        self.assertEqual(self.state()["registered"]["durable-a"]["at"], kept)
        self.assertEqual(self.lead()["name"], "a")

    def two_leads(self):
        """The helper's folder with two leads: `a`, which declared a cache, then `b`."""
        self.enrol("helper", STEWARD)
        self.enrol("a", LEAD, "--cache", "1h")
        self.enrol("b", LEAD)
        self.assertEqual(self.lead()["name"], "b")
        return self.state()["registered"]["durable-a"]["at"]

    def test_a_registration_whose_own_park_is_not_made_is_the_last_one_too(self):
        kept = self.two_leads()
        self.enrol("a", LEAD, when="park")
        self.assertEqual(self.lead()["name"], "a")
        self.assertEqual(self.state()["registered"]["durable-a"]["at"], kept)        # the cache goes by it
        self.assertEqual(self.state()["changes"]["durable-a"]["what"], "register warm")     # nothing was parked
        self.enrol("b", LEAD, when="park")
        self.assertEqual(self.lead()["name"], "b")

    def test_a_registration_whose_switch_was_refused_is_the_last_one_too(self):
        self.two_leads()
        self.run_cli("set", "durable-a", "off", "--by", "Eve")
        self.assertEqual(self.lead()["name"], "b")
        self.enrol("a", LEAD)                        # Eve's off stays, the registration is saved
        self.assertIn("durable-a", self.state()["off"])
        self.assertEqual(self.lead()["name"], "a")

    def test_a_later_change_does_not_take_the_time_of_a_registration_away(self):
        self.two_leads()
        self.enrol("a", LEAD)
        self.run_cli("set", "durable-a", "off", "--by", "Eve")
        self.assertEqual(self.lead()["name"], "a")

    def test_a_handover_registers_the_new_lead_then_also_where_its_own_cache_keeps_the_old_time(self):
        self.sessions(*(test_cli.row(name, 5) for name in ("a", "b", "old", "helper")))
        self.enrol("old", LEAD)
        kept = self.two_leads()
        done = self.run_cli("handover", "durable-old", "durable-a", "--by", "Eve")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.state()["registered"]["durable-a"]["at"], kept)
        self.assertEqual(self.lead()["name"], "a")

    def test_a_change_that_is_no_registration_does_not_count_and_a_time_that_does_not_read_fails_nothing(self):
        lead = {"purpose": LEAD, "when_idle": "warm", "cache": None}
        self.save(registered={"durable-a": {**lead, "at": ago(60)}, "durable-b": {**lead, "at": ago(30)},
                              "durable-helper": {**lead, "purpose": STEWARD, "at": ago(90)}},
                  changes={"durable-a": {"what": "set on", "by": "Eve", "at": ago(1)}})
        self.assertEqual(self.lead()["name"], "b")
        self.edit_state(changes={"durable-a": {"what": "register warm", "by": "cli", "at": ago(1)}})
        self.assertEqual(self.lead()["name"], "a")
        self.edit_state(changes={}, registered={**self.state()["registered"], "durable-b": {**lead, "at": "junk"}})
        self.assertEqual(self.lead()["name"], "a")

    def test_after_a_handover_the_new_lead(self):
        self.enrol("a", LEAD)
        self.enrol("helper", STEWARD)
        done = self.run_cli("handover", "durable-a", "durable-b", "--by", "Eve")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.lead()["name"], "b")
        self.enrol("a", LEAD)                        # the old one registers again: from then on a lead like any other
        self.assertEqual(self.lead()["name"], "a")


if __name__ == "__main__":
    unittest.main()
