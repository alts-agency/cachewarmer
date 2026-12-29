"""A session counts as used by who opened its last turn, not by how soon after our ping it wrote: through `list --json` and a
real check. prime-agent is a fake."""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_breaks  # noqa: E402
import test_cli  # noqa: E402
import tray  # noqa: E402

request, line, ping = test_breaks.request, test_breaks.line, test_breaks.ping
DAY = 25 * 60                                  # over the 24 hours of `limit_hours`
BARE = {"input": 50_000, "cacheRead": 0, "cacheWrite": 0}


def agent(minutes, text):
    return line("custom_message", minutes, customType="agent_message", details={"message": text})


def typed(minutes, text="go on"):
    return line("message", minutes, message={"role": "user", "content": [{"type": "text", "text": text}]})


def worked(minutes):
    one = json.loads(request(minutes))
    one["message"]["content"] = [{"type": "toolCall", "id": "1", "name": "bash", "arguments": {}}]
    return json.dumps(one)


GOAL = "CacheWarmer goal ping 3:05pm: continue the goal in g.md."


def of_somebody(end):
    """Logs whose last request, `end` minutes ago, is of a turn that is use."""
    pinged = [ping(end + 1), request(end + 0.9)]
    return {"the owner": [*pinged, typed(end + 0.1), request(end)],
            "an agent": [*pinged, agent(end + 0.1, "the worker is done"), request(end)],
            "a wake": [*pinged, agent(end + 0.1, "CacheWarmer: 3:05pm has come; continue."), request(end)],
            "a heartbeat": [*pinged, line("custom_message", end + 0.5, customType="heartbeat_prompt"), request(end)],
            "a finished command": [*pinged, line("custom_message", end + 0.5, customType="async_bash_completion"), request(end)],
            "the owner, into the ping's turn": [ping(end + 1), typed(end + 0.9), request(end)],
            "a goal ping that worked": [agent(end + 1, GOAL), worked(end + 0.8), request(end)],
            "a ping that worked for 4 minutes": [ping(end + 4), worked(end + 3), request(end)]}


def of_a_ping(end):
    """The same for a turn that is not."""
    return {"a ping": [ping(end + 0.2), request(end)],
            "a ping answered after 4 minutes": [ping(end + 4), request(end)],
            "a ping that worked for 2 minutes": [ping(end + 2), worked(end + 1), request(end)],
            "a goal ping answered with words": [agent(end + 1, GOAL), request(end)],
            "a command that ended in a ping's turn":
                [ping(end + 1), worked(end + 0.8), line("custom_message", end + 0.5, customType="async_bash_completion"), request(end)],
            "a ping after a request of the owner's that failed":
                [typed(end + 3), test_breaks.failed(end + 2.9), ping(end + 1), request(end)]}


class WhoOpenedIt(test_breaks.Case):
    def test_a_turn_of_somebody_s_is_use_however_soon_after_our_ping(self):
        for minute in self.each_check():
            end = 56 if minute else 40                       # a ping is due
            for name, lines in of_somebody(end).items():
                with self.subTest(name):
                    self.log_is(request(DAY), *lines, written=end)
                    self.last_ping(end + (4 if "4 minutes" in name else 1), since=DAY, goal=None)
                    row = self.row()
                    self.assertEqual((row["idle_min"], row["reason"]), (end, None))
                    self.assertEqual(len(self.tick(short=minute)), 1)

    def test_a_ping_s_own_turn_is_not_however_late_its_answer(self):
        for minute in self.each_check():
            end = 56 if minute else 40
            for name, lines in of_a_ping(end).items():
                with self.subTest(name):
                    self.log_is(request(DAY), *lines, written=end)
                    self.last_ping(end + (4 if "4 minutes" in name else 1), since=DAY, goal=None)
                    self.assertEqual(self.listed_as(), ("over limit", None, DAY))
                    self.assertEqual(self.tick(short=minute), [])

    def test_a_wrong_since_in_pings_json_changes_nothing(self):
        self.log_is(request(116), ping(56.2), request(56), written=56)
        self.last_ping(56.2, since=DAY, goal=None)
        self.assertEqual(self.row()["idle_min"], 116)
        self.assertEqual(len(self.tick()), 1)
        kept = json.loads((self.home / "pings.json").read_text(encoding="utf-8"))[test_breaks.ME]["since"]
        self.assertEqual(round((cachewarmer.local_now() - cachewarmer.moment(kept)).total_seconds() / 60), 116)
        self.log_is(request(DAY), ping(56.2), request(56), written=56)
        self.last_ping(56.2, since=60, goal=None)
        self.assertEqual(self.row()["reason"], "over limit")

    def test_pings_that_fill_more_than_the_tail_hide_no_last_use(self):
        filler = line("message", 100, message={"role": "toolResult", "content": [{"type": "text", "text": "x" * 1024 * 1024}]})
        pings = [text for at in range(DAY - 56, 55, -56) for text in (ping(at + 0.2), filler, request(at))]
        self.log_is(request(DAY), *pings, written=56)
        self.last_ping(56.2, since=DAY, goal=None)
        self.assertGreater((self.folder / "quiet.jsonl").stat().st_size, 5 * cachewarmer.LOG_TAIL)
        self.assertEqual(self.listed_as()[::2], ("over limit", DAY))
        self.assertEqual(self.tick(), [])


def custom(minutes, kind):
    return line("custom_message", minutes, customType=kind)


class ToldAndCompacted(test_breaks.Case):
    """A lead that compacted at its last keep-warm ping is over its limit until a turn that is use, by the rule of its idle
    time. Every log ends with a request `end` minutes ago, the compaction 6 minutes before that."""

    def told(self, end, *then, audit=(), sent=None):
        settings = cachewarmer.load_state()["settings"]
        words = cachewarmer.handoff_words(settings, "reborn", 150_000, cachewarmer.local_now())
        noted = {"cold_last_warm_at": test_breaks.ago(end + 15.1), "compact_began_at": test_breaks.ago(end + 9)}
        ping_text = cachewarmer.filled(cachewarmer.PING_TEXT, time="3:05pm")
        self.log_is(request(DAY), agent(end + 15, f"{words} {cachewarmer.ALTHOUGH} {ping_text}"),
                    *(audit or [request(end + 8, 150_000)]), line("compaction", end + 6), *then, written=end)
        self.put(registered={test_breaks.ME: {"purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": test_breaks.ago(DAY)}},
                 handoff={test_breaks.ME: {**noted, "compacted_at": test_breaks.ago(end + 5.9)}})
        self.last_ping(end + 15, since=DAY, goal=None, **({"sent": sent} if sent else {}))

    def shown(self):
        """(idle, reason, whether it gets a next ping, its row says `over limit`, the title), of the one session."""
        listed = json.loads(self.ran("list", "--json", own=None))
        [row] = listed["sessions"]
        drawn = tray.drawn(row, "laptop", cachewarmer.local_now(), None, False, True)
        model = tray.Model({"laptop": lambda call: listed})
        model.data["laptop"].update(rows=[row], loaded=True, answered=cachewarmer.local_now())
        return row["idle_min"], row["reason"], bool(row["next_ping"]), "over limit" in str(drawn), model.view()["title"]

    def warm(self, then, **more):
        self.told(5, *then(5), **more)
        self.assertEqual(self.shown(), (5, None, True, False, "1 of 1 warm"))
        self.told(56, *then(56), **more)
        self.assertEqual(len(self.tick()), 1)

    def left(self, then, reason="over limit", **more):
        for end in (5, 56):
            self.told(end, *then(end), **more)
            self.assertEqual(self.shown()[1:], (reason, False, reason == "over limit", "0 of 1 warm"))
            self.assertEqual(self.tick(), [])


class Turns(ToldAndCompacted):
    def test_a_turn_that_anything_but_us_opened_keeps_it_warm_again(self):
        for name, then in {
                "a heartbeat": lambda end: [custom(end + 3, "heartbeat_prompt"), request(end, 60_000)],
                "its own /goal": lambda end: [custom(end + 3, "goal_context"), request(end, 60_000)],
                "a kind the code does not know": lambda end: [custom(end + 3, "session_slash_command"), request(end, 60_000)],
                "a command that ended soon after a ping": lambda end: [
                    ping(end + 3), request(end + 2.9, 60_000), custom(end + 1.5, "async_bash_completion"), worked(end + 1),
                    request(end, 60_000)],
                "the owner": lambda end: [typed(end + 3), request(end, 60_000)],
                "a goal ping it worked on": lambda end: [agent(end + 3, GOAL), worked(end + 1), request(end, 60_000)],
                "a heartbeat after a crash in a turn": lambda end: [
                    ping(end + 3), worked(end + 2.9), test_breaks.status("active", end + 2), custom(end + 1, "heartbeat_prompt"),
                    request(end, 60_000)],
        }.items():
            with self.subTest(name):
                self.warm(then)

    def test_a_ping_words_of_ours_and_a_goal_ping_with_words_alone_leave_it(self):
        for name, then in {
                "a ping": lambda end: [ping(end + 1), request(end, 60_000)],
                "a ping it worked on for 2 minutes": lambda end: [ping(end + 2), worked(end + 1), request(end, 60_000)],
                **{f"a ping it worked on for 2 minutes, into it {kind}": lambda end, kind=kind: [
                    ping(end + 2), worked(end + 1.5), custom(end + 1, kind), request(end, 60_000)]
                   for kind in ("async_bash_completion", "heartbeat_prompt", "goal_context")},
                "a size signal before a ping, 5 minutes of work": lambda end: [
                    agent(end + 5, f"{cachewarmer.COMPACT_SIGNAL} {cachewarmer.ALTHOUGH} {cachewarmer.PING_TEXT}"),
                    worked(end + 4), request(end, 60_000)],
                "the words after a compaction": lambda end: [agent(end + 1, test_breaks.SAID), request(end, 60_000)],
                "the same, 5 minutes of work": lambda end: [
                    agent(end + 5, test_breaks.SAID), *(worked(end + at) for at in (4, 3, 2, 1)), request(end, 60_000)],
                "a command that ended in that work": lambda end: [
                    agent(end + 5, test_breaks.SAID), worked(end + 4), custom(end + 3, "async_bash_completion"), request(end, 60_000)],
                "a goal ping answered with words": lambda end: [agent(end + 1, GOAL), request(end, 60_000)],
        }.items():
            with self.subTest(name):
                self.left(then)
        self.left(lambda end: [], reason="cold")

    def test_the_audits_own_turn_leaves_it_until_somebody_writes_into_it(self):
        """The turn runs across the compaction, and goes on for more than 3 minutes after it."""
        went_on = lambda end: [worked(end + at) for at in (5.5, 4, 3, 2)]            # noqa: E731
        for name, into, warm in (("nothing", [], False), ("a command that ended", ["async_bash_completion"], False),
                                 ("a heartbeat", ["heartbeat_prompt"], False), ("the owner", ["owner"], True)):
            def then(end):
                came = [typed(end + 1) if one == "owner" else custom(end + 1, one) for one in into]
                return [*went_on(end), *came, request(end, 60_000)]
            for end in (5, 56):
                with self.subTest(name, end=end):
                    self.told(end, *then(end), audit=[worked(end + 14), worked(end + 7)])
                    self.assertEqual(self.shown()[1:], (None, True, False, "1 of 1 warm") if warm else
                                     ("over limit", False, True, "0 of 1 warm"))
            self.assertEqual(len(self.tick()), int(warm), name)

    def test_a_goal_ping_and_a_ping_in_words_of_before_are_known_by_their_marks(self):
        words = "Get on with it"
        for kind, then, warm in (("goal", lambda end: [agent(end + 1, words), worked(end + 0.5), request(end, 60_000)], True),
                                 ("goal", lambda end: [agent(end + 1, words), request(end, 60_000)], False),
                                 ("ping", lambda end: [agent(end + 1, words), request(end, 60_000)], False)):
            with self.subTest((kind, warm)):
                (self.warm if warm else self.left)(then, sent={cachewarmer.sent_mark(words): kind})

    def test_an_owners_message_not_answered_yet_counts_and_so_does_a_crowded_log(self):
        self.told(5, request(5, 60_000), typed(0.1))
        self.assertFalse(cachewarmer.list_sessions()[0][0]["left_cold"])
        filler = line("message", 7, message={"role": "toolResult", "content": [{"type": "text", "text": "x" * 1024 * 1024}]})
        steps = [text for at in (4, 3, 2, 1) for text in (worked(5 + at), filler, filler)]
        for first, reason in ((custom(9.5, "heartbeat_prompt"), None), (agent(9.5, test_breaks.SAID), "over limit")):
            self.told(5, first, *steps, request(5, 60_000))
            self.assertEqual(self.shown()[1], reason)


class Clock(test_breaks.Case):
    """Only pings, each answered, 56 minutes apart; the list's `modified` moves with each."""

    def setUp(self):
        super().setUp()
        self.clock = cachewarmer.local_now()
        patch = mock.patch.object(cachewarmer, "local_now", lambda: self.clock)
        patch.start()
        self.addCleanup(patch.stop)
        self.path = self.folder / "quiet.jsonl"

    def write(self, *lines, provider="openai-codex"):
        """These lines of now, each with this clock's time."""
        with self.path.open("a", encoding="utf-8") as handle:
            for one in map(json.loads, lines):
                one["timestamp"] = self.clock.isoformat()
                if one.get("message", {}).get("role") == "assistant":
                    one["message"].update(provider=provider, timestamp=int(self.clock.timestamp() * 1000))
                handle.write(json.dumps(one) + "\n")

    def list_it(self, file):
        self.sessions({**test_cli.row("quiet", 0), "modified": self.clock.isoformat(), **({"sessionFile": str(file)} if file else {})})

    def pinged_for(self, hours, file):
        """The hours after which each ping of this long went."""
        began, sent = self.clock, []
        while self.clock - began < timedelta(hours=hours):
            self.clock += timedelta(minutes=56)
            if said := self.tick():
                sent.append((self.clock - began) / timedelta(hours=1))
                self.clock += timedelta(seconds=4)
                if file == self.path:
                    self.write(agent(0, said[0]), request(0, **BARE))
                self.list_it(file)
        return sent


class NeverForEver(Clock):
    def test_a_provider_that_reports_no_cache(self):
        self.write(typed(0), request(0, **BARE))
        self.list_it(self.path)
        for _ in range(2):
            sent = self.pinged_for(60, self.path)
            self.assertEqual(len(sent), 21)
            self.assertLess(sent[-1], 20)
            self.assertEqual(self.row()["reason"], "over limit")
            self.write(typed(0), request(0, **BARE))             # its owner's next message: pinged again
            self.list_it(self.path)
            self.assertIsNone(self.row()["reason"])

    def test_a_row_with_no_log_and_one_whose_log_cannot_be_read(self):
        for file in (None, self.folder / "none.jsonl", self.folder):
            with self.subTest(file):
                (self.home / "pings.json").unlink(missing_ok=True)
                self.list_it(file)
                sent = self.pinged_for(60, file)
                self.assertEqual(len(sent), 21)
                self.assertLess(sent[-1], 20)
                self.assertEqual(self.row()["reason"], "over limit")


class OwnWords(Clock):
    """The same on Opus prices with 150k tokens, the words of our pings being the user's own: 25 pings, then none."""

    def answered(self, *before):
        self.write(*before, request(0, 150_000), provider="anthropic")
        self.list_it(self.path)

    def pings(self, hours, change=None, **settings):
        """The hours after which each ping of this long went, and what was sent. `change`: (after how many hours, settings)."""
        for path in (self.path, self.home / "pings.json", self.folder / "sent.jsonl"):
            path.unlink(missing_ok=True)
        self.save(settings=settings)
        self.write(typed(0), request(0, 10_000), provider="anthropic")           # its start
        self.answered(typed(0))
        began, sent = self.clock, []
        while self.clock - began < timedelta(hours=hours):
            self.clock += timedelta(minutes=56)
            if change and self.clock - began > timedelta(hours=change[0]):
                self.put(settings={**settings, **change[1]})
            if said := self.tick():
                sent.append(((self.clock - began) / timedelta(hours=1), said[0]))
                self.clock += timedelta(seconds=5)
                self.answered(agent(0, said[0]))
        return sent

    def stops(self, sent):
        self.assertEqual(len(sent), 25)
        self.assertLess(sent[-1][0], 24)
        self.assertEqual(self.row()["reason"], "over limit")

    def test_the_last_ping_with_a_signal_is_a_ping_in_any_words(self):
        for words in ("Still there at {time}? Reply ok.", "{time}", cachewarmer.PING_TEXT):
            with self.subTest(words):
                sent = self.pings(30, lead_tools=True, ping_text=words)
                self.stops(sent)
                self.assertEqual([number for number, (_, said) in enumerate(sent) if "about to go cold" in said], [24])

    def test_words_of_no_own_are_known_as_a_ping(self):
        self.stops(self.pings(30, lead_tools=False, ping_text="{time}"))

    def test_a_ping_sent_in_the_words_of_before_stays_a_ping(self):
        for tools in (False, True):
            for first, then in (("Warm A {time}", "Other {time}"), ("{time}", cachewarmer.PING_TEXT), (cachewarmer.PING_TEXT, "{time}")):
                with self.subTest((tools, first)):
                    self.stops(self.pings(30, change=(20, {"ping_text": then}), lead_tools=tools, ping_text=first))

    def test_its_owner_s_message_still_ends_the_stretch(self):
        self.stops(self.pings(30, lead_tools=False, ping_text="{time}"))
        self.answered(typed(0))
        self.assertIsNone(self.row()["reason"])
        self.clock += timedelta(minutes=56)
        self.assertEqual(len(self.tick()), 1)

    def test_a_goal_ping_in_the_words_of_before_is_no_use_without_a_tool(self):
        for words in ("Go on with {file}", "{file}"):
            with self.subTest(words):
                for path in (self.path, self.home / "pings.json", self.folder / "sent.jsonl"):
                    path.unlink(missing_ok=True)
                self.save(settings={"lead_tools": True, "goal_text": words})
                self.answered(typed(0))
                self.goal(every=15)
                self.clock += timedelta(minutes=30)
                [said] = self.tick()
                self.edit(lambda state: state["settings"].update(goal_text="Another {file}"))
                self.clock += timedelta(seconds=5)
                self.answered(agent(0, said))
                self.assertEqual(self.row()["idle_min"], 30)
                self.write(agent(0, said), worked(0), provider="anthropic")
                self.answered()
                self.assertEqual(self.row()["idle_min"], 0)


class LongTurn(test_breaks.Case):
    def test_a_long_turn_of_tool_calls_is_read_back_no_further_than_it_must(self):
        """A ping that work of an hour followed, 12 MB of it: it is use whoever opened it, and that shows at its end."""
        filler = line("message", 60, message={"role": "toolResult", "content": [{"type": "text", "text": "x" * 20_000}]})
        steps = [text for number in range(600) for text in (worked(100 - number / 10), filler)]
        path = self.folder / "quiet.jsonl"
        path.write_text("\n".join([request(DAY), ping(101), *steps]) + "\n", encoding="utf-8")
        parts, read = cachewarmer.log_parts, []
        settings = cachewarmer.default_state()["settings"]
        with mock.patch.object(cachewarmer, "log_parts", lambda path: (read.append(1) or part for part in parts(path))):
            used = cachewarmer.last_use(path, settings, None, None)
        self.assertEqual(round((cachewarmer.local_now() - used).total_seconds() / 60), 40)
        self.assertLess(len(read), 4)                          # of 24


class Measured(test_breaks.Case):
    def test_a_reply_after_the_list_was_made_is_read_again(self):
        """`note_unwarmed`: over its limit as it was listed, used by its owner before the measurement read its log."""
        self.log_is(request(DAY), ping(56.2), request(56), written=56)
        self.last_ping(56.2, since=DAY, goal=None)
        running = cachewarmer.list_sessions()[0]
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(typed(1) + "\n" + request(0.5) + "\n")
        with mock.patch.object(cachewarmer, "why_not", side_effect=cachewarmer.why_not) as asked:
            cachewarmer.measure(running, cachewarmer.load_state(), cachewarmer.local_now())
        since = asked.call_args.args[2]
        self.assertLess(cachewarmer.local_now() - since, timedelta(minutes=2))


class MeasuredCold(ToldAndCompacted):
    def test_a_turn_after_the_list_was_made_ends_the_cold_there_too(self):
        self.told(5, request(5, 60_000))
        running = cachewarmer.list_sessions()[0]
        self.assertTrue(running[0]["left_cold"])
        with (self.folder / "quiet.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(custom(1, "heartbeat_prompt") + "\n" + request(0.5, 60_000) + "\n")
        with mock.patch.object(cachewarmer, "why_not", side_effect=cachewarmer.why_not) as asked:
            cachewarmer.measure(running, cachewarmer.load_state(), cachewarmer.local_now())
        self.assertFalse(asked.call_args.args[0]["left_cold"])


if __name__ == "__main__":
    unittest.main()
