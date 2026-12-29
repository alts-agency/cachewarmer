"""Cases from end to end on made logs, one test each: what `list --json` gives,
the row as the window draws it, and what a real check then sends. prime-agent is a fake."""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_breaks  # noqa: E402
import test_cli  # noqa: E402
import test_short  # noqa: E402
import tray  # noqa: E402

ME, NEXT, OPUS, SONNET = test_breaks.ME, "durable-next", test_breaks.OPUS, test_breaks.SONNET
ago, failed, line, model, ping, status = (getattr(test_breaks, name) for name in (
    "ago", "failed", "line", "model", "ping", "status"))
HOUR, DAY = 60, 24 * 60
PRICES = {OPUS: (4, 8.0, 0.4, 20), SONNET: (3, 6.0, 0.3, 15)}      # dollars a million: input, 1-hour write, read, output
KEPT = {"reason": None, "next": "a time", "counted": True}
COLD = {"reason": "cold", "next": "cold", "counted": False, "sent": []}
OVER = {"reason": "over limit", "next": "none", "counted": False, "says": ["over limit: warming no longer pays"], "sent": []}
PING = "a keep-warm ping"


def answer(minutes, read=78_000, write=300, on=OPUS, out=20, tool=False):
    """A reply with what it cost at `PRICES`."""
    dear = PRICES[on]
    one = json.loads(test_short.reply(minutes, dear[1], write, read, read_price=dear[2], output=out))
    one["timestamp"] = ago(minutes)
    one["message"].update(model=on, content=[{"type": "toolCall", "id": "1", "name": "bash", "arguments": {}} if tool else
                                             {"type": "text", "text": "done"}])
    cost = one["message"]["usage"]["cost"]
    cost.update(input=2 * dear[0] / 1e6, output=out * dear[3] / 1e6)
    cost["total"] = sum(cost.values())
    return json.dumps(one)


def typed(minutes, text="go on"):
    return line("message", minutes, message={"role": "user", "content": [{"type": "text", "text": text}]})


class Case(test_breaks.Case):
    def log_is(self, *lines, **more):
        super().log_is(*lines, **{"attachedClients": 1, **more})

    def looks(self, short=True):
        """All that tells of the session, in one: its row in `list --json`, as the window draws it, and what a check sends."""
        listed = json.loads(self.ran("list", "--json", own=None))
        row = next(row for row in listed["sessions"] if row["sessionId"] == ME)
        drawn = tray.drawn(row, "laptop", cachewarmer.local_now(), listed["context_sizes"], None, True)
        self.minute_pings.return_value = short
        return {"reason": row["reason"], "idle": row["idle_min"], "busy": row.get("busy_min"),
                "next": "a time" if drawn["kind"] == "time" else drawn["next"], "counted": drawn.get("kept"),
                "says": [part["text"] for part in drawn["say"]], "handoff": row["handoff"],
                "handing_off": row.get("handing_off"),
                "sent": [PING if "keeps your prompt cache warm" in text else text.split("\n")[0] for text in self.tick(short=short)]}

    def must(self, short=True, **wanted):
        """Every look at once, so that a failure says all that this version answers."""
        found = self.looks(short)
        self.assertEqual({key: found[key] for key in wanted}, wanted)


class Crashed(Case):
    """Prime counts no terminal after the crash, though the tab is still open: no word of `no tab`."""
    def log_is(self, *lines, **more):
        super().log_is(*lines, **{"attachedClients": 0, **more})

    def test_a_crash_5_minutes_before_the_ping_was_due(self):
        self.log_is(answer(56), status("active", 6), written=6)
        self.must(**COLD, idle=56, says=[])

    def test_the_same_after_its_next_use(self):
        """The ping into the lost cache cost 64 cents: by that price warming paid for 53 minutes."""
        self.log_is(answer(125), status("active", 75), ping(70.1), answer(70, 500, 80_000), typed(56.1), answer(56), written=56)
        self.last_ping(70.1, since=125, goal=None)
        self.must(**KEPT, idle=56, says=[], sent=[PING])

    def test_a_restart_40_minutes_ago_and_80_since_the_last_request_with_no_minute_check(self):
        self.minute_pings.return_value = False
        self.log_is(answer(80), status("active", 40), written=40)
        self.must(short=False, **COLD, idle=80, says=[])


class Compacted(Case):
    def test_one_told_its_size_and_compacted_since_is_not_reminded(self):
        self.put(handoff={ME: {"told_at": ago(3 * DAY + 60), "reminded_at": ago(3 * DAY), "compacted_at": ago(89.9)}},
                 registered={ME: {"purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": ago(5 * DAY)}})
        self.log_is(answer(3 * DAY, 390_000), line("compaction", 90, tokensBefore=390_000), answer(80, 60_000),
                    answer(3, 390_000), written=3)
        self.must(**KEPT, says=[], handoff=None, sent=[cachewarmer.COMPACT_SIGNAL])

    def test_a_compaction_with_nothing_after_it_56_minutes_ago(self):
        self.log_is(answer(56.3), line("compaction", 56, tokensBefore=78_000), written=56)
        self.must(**COLD, idle=56, says=[])


class Used(Case):
    LAST = 23 * HOUR                       # longer ago than warming pays by the prices in these logs: 16 hours

    def test_his_message_1_minute_after_a_ping_answered_at_once(self):
        self.log_is(answer(self.LAST), ping(57.2), typed(56.2), answer(56), written=56)
        self.last_ping(57.2, since=self.LAST, goal=None)
        self.must(**KEPT, idle=56, says=[], sent=[PING])

    def test_a_goal_ping_with_1_minute_of_work_that_ended_in_a_wait(self):
        asked = line("custom_message", 57.2, customType="agent_message", details={
            "message": "CacheWarmer goal ping 3:05pm: continue the goal in goal.md."})
        self.log_is(answer(self.LAST), asked, answer(57, tool=True), answer(56.2), written=56.2)
        self.last_ping(57.2, since=self.LAST)
        self.put(goals={ME: {"file": str(self.goal_file), "every": 15, "since": ago(2 * DAY)}},
                 waits={ME: {"at": ago(56.5), "until": None, "file": str(self.folder / "report.txt"), "thread": None, "for": "the report"}})
        self.must(**KEPT, idle=56, sent=[PING])

    def test_a_ping_answered_in_words_after_4_minutes(self):
        self.log_is(answer(self.LAST), ping(60), answer(56), written=56)
        self.last_ping(60, since=self.LAST, goal=None)
        self.must(**OVER, idle=self.LAST)

    def test_only_pings_for_longer_than_warming_pays(self):
        """The case that must stay. The version of before says the same, but for its title, which counted such a row."""
        quiet = 56 * 18
        pings = [one for at in range(quiet - 56, 55, -56) for one in (ping(at + 0.2), answer(at))]
        self.log_is(answer(quiet), *pings, written=56)
        self.last_ping(56.2, since=quiet, goal=None, every=56)
        self.must(**{key: value for key, value in OVER.items() if key != "counted"}, idle=quiet)


class Sent(Case):
    def test_a_ping_and_then_a_failed_request(self):
        self.log_is(answer(56), ping(1.2), failed(1), written=1)
        self.last_ping(1.2, since=56, goal=None)
        self.must(**KEPT, idle=56, says=[], sent=[PING])

    def test_a_wake_that_timed_out_and_then_a_restart_line(self):
        self.log_is(answer(30), status("active", 1), written=1)
        self.put(waits={ME: {"at": ago(60), "until": ago(2), "file": None, "thread": None, "for": "the job",
                             "sent": ago(2), "what": "it is 2:52pm"}})
        self.must(**{**COLD, "sent": ["CacheWarmer: it is 2:52pm; continue."]}, idle=30)
        self.assertEqual(self.state()["waits"], {})
        self.assertEqual(self.tick(), [])


class Price(Case):
    def test_opus_to_sonnet_pays_what_the_prices_alone_say(self):
        """By the prices a rebuild costs as much as 19 pings, 53.1 minutes apart. By what the Opus ping cost it was 11.4 of
        them, 10 hours and 5 minutes, and a wait of 12 hours was too far to be kept warm for."""
        self.minute_pings.return_value = False
        self.log_is(answer(200, 0, 150_000), ping(120), answer(119.9, 100_000, 0, out=501), model(SONNET, 41),
                    typed(40.9), answer(40.7, 0, 100_000, SONNET, tool=True), answer(40, 100_000, 0, SONNET), written=40)
        self.last_ping(120, since=200, goal=None, every=53.1)
        until = cachewarmer.local_now() + timedelta(hours=12)
        self.put(waits={ME: {"at": ago(39), "until": until.isoformat(), "file": None, "thread": None, "for": "the job"}})
        [session] = cachewarmer.list_sessions()[0]
        pays = round(session["pays"].total_seconds() / 60)
        found = {"pays": f"{pays // 60} h {pays % 60} min", **self.looks(short=False)}
        wanted = {"pays": "16 h 49 min", **KEPT, "idle": 40, "sent": [PING]}
        self.assertEqual({key: found[key] for key in wanted}, wanted)


class Turn(Case):
    def test_twelve_turns_in_4_hours_the_present_one_4_minutes_old(self):
        turns = [one for at in range(240, 4, -21) for one in (typed(at), answer(at - 1, tool=True), answer(at - 2))]
        self.log_is(*turns, typed(4), answer(3, tool=True), written=3, activity="working")
        # as the version of before noted it at the first of its looks, each of which found it at work
        (self.home / "busy.json").write_text(json.dumps({ME: ago(240)}), encoding="utf-8")
        self.must(reason="busy", next="busy", busy=4, says=["working"], counted=True, sent=[])


class HandedOver(Case):
    def test_one_handed_over_two_days_ago_and_used_again_at_470_000_is_told_its_size(self):
        self.log_is(answer(2 * DAY + 5, 470_000), typed(21), answer(20, 470_000), written=20)
        [old] = json.loads((self.folder / "sessions.json").read_text(encoding="utf-8"))["sessions"]
        new = self.folder / "next.jsonl"
        new.write_text(answer(1, 30_000) + "\n", encoding="utf-8")
        self.sessions(old, {**test_cli.row("next", 1), "sessionFile": str(new), "attachedClients": 1})
        self.put(registered={NEXT: {"purpose": "lead of proj", "when_idle": "warm", "cache": None, "at": ago(2 * DAY),
                                    "handed_from": {"id": ME, "at": ago(2 * DAY), "context": 470_000}}})
        self.must(**KEPT, idle=20, handing_off=None, says=["compact now"], sent=[cachewarmer.COMPACT_SIGNAL])


if __name__ == "__main__":
    unittest.main()
