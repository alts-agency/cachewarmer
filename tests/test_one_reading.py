"""One table of made logs with each thing that breaks a session's cache or only seems to: the row, the title, the next ping,
current.json and what a check sends agree on each. And each fact is read by one function: every function that uses a piece
such a reader needs stands in a list here with its reason, and any other fails, whatever its name. prime-agent is a fake."""
import ast
import json
import sys
import unittest
from pathlib import Path
from symtable import symtable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scratch   # noqa: E402,F401
import cachewarmer  # noqa: E402
import test_breaks  # noqa: E402
import test_cli  # noqa: E402
import tray  # noqa: E402

ago, failed, line, model, ping, request, status = (getattr(test_breaks, name) for name in (
    "ago", "failed", "line", "model", "ping", "request", "status"))
SONNET = test_breaks.SONNET


def typed(minutes):
    return line("message", minutes, message={"role": "user", "content": [{"type": "text", "text": "go on"}]})


def long_line(minutes):
    """One line over 4 MB, longer than the tail of a log."""
    return line("message", minutes, message={"role": "toolResult", "content": [{"type": "text", "text": "x" * (cachewarmer.LOG_TAIL + 1024)}]})


def rebuilt(minutes):
    return request(minutes, cacheRead=500, cacheWrite=50_000, cost={"input": 8e-06, "cacheRead": 0.0001, "cacheWrite": 0.4, "total": 0.400108})


def compaction(minutes):
    return line("compaction", minutes, tokensBefore=50_000)


# by name: the log of a session whose last request was sent `quiet` minutes ago; whether its cache is broken; how many
# minutes before that request it was last used (a ping's is no use); whether it was compacted
LOGS = {
    "no_break": (lambda quiet: [request(quiet)], False, 0, False),
    "crash": (lambda quiet: [request(quiet), status("active", quiet - 1)], True, 0, False),
    "stop_and_wake": (lambda quiet: [request(quiet), status("archived", quiet - 1), status("active", quiet - 9)], True, 0, False),
    "compaction": (lambda quiet: [request(quiet), compaction(quiet - 1)], True, 0, True),
    "model_change": (lambda quiet: [request(quiet), model(SONNET, quiet - 1)], True, 0, False),
    "cold_ping": (lambda quiet: [request(quiet + 200), ping(quiet + 0.1), rebuilt(quiet)], False, 200, False),
    "failed_request": (lambda quiet: [request(quiet), typed(quiet - 1), failed(quiet - 1.1)], False, 0, False),
    "long_line": (lambda quiet: [request(quiet), long_line(quiet - 1)], False, 0, False),
    "crash_and_long_line": (lambda quiet: [request(quiet), status("active", quiet - 1), long_line(quiet - 2)], True, 0, False),
    "crash_and_used": (lambda quiet: [request(quiet + 30), status("active", quiet + 20), typed(quiet + 0.1), request(quiet)], False, 0, False),
    "compaction_and_used": (lambda quiet: [request(quiet + 30), compaction(quiet + 20), typed(quiet + 0.1), request(quiet)], False, 0, True),
    "model_change_and_used": (lambda quiet: [request(quiet + 30), model(SONNET, quiet + 20), typed(quiet + 0.1),
                                             request(quiet, model=SONNET)], False, 0, False),
}


# started again after a request: a count of 0 terminals says nothing from there on
RESTARTED = {"crash", "stop_and_wake", "crash_and_long_line", "crash_and_used"}


class Agree(test_breaks.Case):
    """All logs of the table at once, each idle and at work, by each of the two checks, with a terminal attached and with none."""

    def sessions_of(self, quiet, count):
        rows, pings, told = [], {}, {}
        for name, (made, _, unused, _) in LOGS.items():
            for work in (False, True):
                full = f"{name}-work" if work else name
                path = self.folder / f"{full}.jsonl"
                path.write_text("\n".join([*made(quiet), *[typed(2)] * work]) + "\n", encoding="utf-8")
                rows.append({**test_cli.row(full, 2 if work else quiet - 9, "working" if work else "idle"),
                             "sessionFile": str(path), "attachedClients": count})
                told[f"durable-{full}"] = {"told_at": ago(quiet + 25)}      # before any compaction of the table
                if unused:
                    pings[f"durable-{full}"] = {"at": ago(quiet + 0.1), "since": ago(quiet + unused)}
        self.sessions(*rows)
        self.home.mkdir(exist_ok=True)
        (self.home / "pings.json").write_text(json.dumps(pings), encoding="utf-8")
        self.save(handoff=told)

    def shown(self):
        """({session: its row in `list --json`}, {session: that row as the window has it}, the window's title)."""
        listed = json.loads(self.ran("list", "--json", own=None))
        window = tray.Model({"laptop": lambda call: listed})
        window.data["laptop"].update(rows=listed["sessions"], loaded=True, answered=cachewarmer.local_now())
        view = window.view()
        return {row["name"]: row for row in listed["sessions"]}, {row["session"]: row for row in view["rows"]}, view["title"]

    def sent_by(self, short):
        """The sessions a check sent a keep-warm ping, and nothing but that was sent."""
        before = len(self.sent())
        self.assertEqual(cachewarmer.check(short=short), 0)
        calls = self.sent()[before:]
        self.assertEqual([call[3] for call in calls if cachewarmer.PINGS_ONLY not in call[3]], [])
        return sorted(call[2].removeprefix("active-") for call in calls)

    def test_all_that_tells_of_a_session_says_the_same(self):
        for minute in self.each_check():
            due, gone = (56, 58) if minute else (40, 57)
            for count, quiet in ((count, quiet) for count in (0, 1) for quiet in (20, due, 80)):      # 0 first: no tab was seen yet
                with self.subTest(count=count, quiet=quiet):
                    self.sessions_of(quiet, count)
                    rows, window, title = self.shown()
                    self.assertEqual(len(rows), 2 * len(LOGS))
                    for name, (_, broken, unused, _) in LOGS.items():
                        with self.subTest(name):
                            mark = ["no tab"] if count == 0 and name not in RESTARTED else []
                            row, drawn = rows[name], window[name]
                            cold = broken or quiet >= gone
                            self.assertEqual((row["state"], row["idle_min"], row["reason"], bool(row["next_ping"])),
                                             ("idle", quiet + unused, "cold" if cold else None, not cold))
                            self.assertEqual((drawn["next"] == "cold", drawn["kind"] == "time", drawn["kept"], [part["text"] for part in drawn["say"]]),
                                             (cold, not cold, not cold, mark))
                            row, drawn = rows[f"{name}-work"], window[f"{name}-work"]
                            self.assertEqual((row["state"], row["idle_min"], row["busy_min"], row["reason"], row["next_ping"]),
                                             ("working", quiet + unused, 2, "busy", None))
                            self.assertEqual((drawn["next"], drawn["kept"], [part["text"] for part in drawn["say"]]),
                                             ("busy", True, [*mark, "working"]))
                    kept = [name for name, row in rows.items() if row["state"] == "working" or row["next_ping"]]
                    self.assertEqual(title, f"{len(kept)} of {len(rows)} warm")
                    self.assertEqual(sorted(kept), sorted(name for name, row in window.items() if row["kept"]))
                    pinged = sorted(name for name, row in rows.items() if row["next_ping"]) if quiet == due else []
                    self.assertEqual(self.sent_by(minute), pinged)
                    self.assertEqual(self.sent_by(False), [])            # it writes current.json, and sends none again
                    self.current_agrees(rows, count)

    def current_agrees(self, rows, count):
        found = json.loads((self.home / "state/current.json").read_text(encoding="utf-8"))["leads"]
        self.assertEqual(sorted(lead["name"] for lead in found), sorted(rows))
        for lead in found:
            self.assertEqual((lead["clients"], "no_tab" in lead), (count, False), lead["name"])       # Prime's own number
            row, (_, _, _, compacted) = rows[lead["name"]], LOGS[lead["name"].removesuffix("-work")]
            self.assertEqual({field: lead[field] for field in ("state", "busy_min", "idle_min", "context_tokens", "handoff")},
                             {**{field: row[field] for field in ("state", "busy_min", "idle_min", "handoff")},
                              "context_tokens": row["context"]}, lead["name"])
            self.assertEqual(row["handoff"] is None, compacted, lead["name"])
            self.assertEqual(row["context"] is None, lead["name"].removesuffix("-work") == "compaction", lead["name"])


# ---- each fact has one reader --------------------------------------------------------------------------------------

# by the number of its rule: the fact, and the one function that works it out
FACTS = {3: ("how old the cache is", "cache_used"),
         4: ("whether the cache is gone, by a break or by the clock", "cache_gone"),
         5: ("why a rebuild was cold", "note_wakes"),
         6: ("whether a turn is use, by who opened it", "turns_used"),
         7: ("when it was last used", "last_use"),
         8: ("what a ping costs", "ping_billed"),
         9: ("whether a keep-warm ping has worked", "ping"),
         10: ("whether a wake has arrived", "wake_arrived"),
         11: ("which sessions are recovering", "list_sessions"),
         12: ("what it was told since its last compaction", "noted_since"),
         13: ("whether it is compacting", "compact_holds"),
         14: ("the size it is measured against", "start_of"),
         15: ("whether it is handed off", "handed_on"),
         16: ("whether one that hands over is still cold", "still_cold"),
         17: ("when the owner typed", "typed_after"),
         18: ("whether no tab is open on it", "no_tab"),
         19: ("when the present turn began", "turn_opened"),
         20: ("the model it runs on", "model_of")}

OPENS = "a file that is opened"
TOLD = "the times of what it was told"
# the pieces a reader of a fact needs, and for each every function that may use it, with what it reads by it. A piece in
# quotes is a key, as a word in quotes or as `key=` of a call; any other is a function of cachewarmer.py. EXCEPTION: it
# reads by itself what another function tells, and is meant to
READERS = {
    "log_tail": {"lines_back": "the walk of every reader, over the tail alone"},
    "log_parts": {
        "lines_back": "the walk of every reader, as far back as it asks",
        "entries_since": "what was logged after a time",
        "turn_at": "whether a turn ran at a given moment",
        "typed_after": "when the owner typed",
        "compacted_at": "when it was last compacted",
        "opened_records": "whether it read its records since the compaction",
        "harness_goal": "whether its own /goal is active",
        "TypedLog": "what was typed after a compaction, for the day's file"},
    "lines_back": {
        "entries_back": "the same walk, parsed",
        "cache_used": "how old the cache is and what broke it",
        "last_write": "the newest cache write and its prices",
        "ping_billed": "what a ping costs",
        "log_turns": "the turns, for `turns_used`",
        "turn_opened": "when the present turn began",
        "after_compaction": "the first request after the last compaction, for `start_of`",
        "stopped_at": "the last line of a day, of a lead that is gone",
        "wake_arrived": "whether a wake has arrived"},
    "entries_back": {
        "context_of": "how large it is",
        "model_of": "the model it runs on",
        "typed_messages": "what the owner typed, for a quote of him"},
    "entries_since": {
        "log_after": "what was said after a time",
        "no_tab": "whether its worker was started again since a tab was seen on it",
        "left_cold": "the compactions after the words of its last ping"},
    "log_after": {
        "heard": "what it answered a goal ping",
        "written_since": "whether it was given work after a word"},
    "said": {
        "TypedLog": "what was typed after a compaction",
        "answer_billed": "what the answer to a ping cost, for `ping_billed`",
        "answered_at": "whether a request was answered",
        "log_after": "what was said after a time",
        "log_turns": "the turns, for `turns_used`",
        "measure_line": "the measurement of a log's new lines",
        "opened_records": "whether it read its records",
        "ping_billed": "what a ping costs",
        "turn_at": "whether a turn ran at a given moment",
        "turn_opened": "when the present turn began",
        "wake_arrived": "whether a wake has arrived"},
    "broken_by": {
        "cache_used": "what broke the cache",
        "note_break": "the same for a rebuild's reason, from the lines a check newly reads",
        "log_turns": "a restart ends a turn",
        "turn_at": "a restart ends a turn",
        "turn_opened": "a restart ends a turn",
        "no_tab": "after a restart Prime's 0 terminals say nothing",
        "measure_line": "a restart ends a turn"},
    "is_message": {
        "log_turns": "what opens a turn",
        "turn_at": "what opens a turn",
        "turn_opened": "what opens a turn",
        "measure_line": "what opens a turn"},
    "note_message": {
        "measure_line": "who opened a turn, as its steps have it",
        "turns_used": "who opened a turn, as its use goes by it"},
    "turns_used": {
        "last_use": "when it was last used",
        "given_turn": "whether anything gave it a turn since a word"},
    "compacted_at": {
        "noted_since": "what it was told since its last compaction",
        "compacted_words": "whether it is to be told to read its records again",
        "note_undone": "whether a compaction followed `compact begin`",
        "went_on": "whether one came since the sessions were listed"},
    "written_since": {
        "due_words": "whether the owner wrote since his Off",
        "end_old": "whether he wrote since the handover: such a one is not stopped",
        "word_before": "whether a word still stood when the audit began"},
    '"handed_from"': {
        "last_handover": "when it last handed over: the reading of it",
        "register": "carries it on",
        "handover": "writes it",
        "keep_used": "carries it on",
        "measure": "carries it on, to the marks of the logs",
        "ended_of": "EXCEPTION: the handovers of the day it tells of, which the state may have no more",
        "handoffs_of": "EXCEPTION: what that one handover cost",
        "held_when": "EXCEPTION: when an Off began that a handover copied",
        "unwarmed_since": "EXCEPTION: when an Off began that a handover copied"},
    '"written"': {
        "_session": "sets it: the last write to the log, as the list has it",
        "last_warm": "sets it, as it will be after this ping",
        "end_old": "EXCEPTION: whether the log is quiet, before a session is stopped",
        "due_words": "EXCEPTION: whether the log is quiet, before the stuck line goes alone",
        "note_unwarmed": "EXCEPTION: whether a reply came after the sessions were listed",
        "measure_line": "of a step: the tokens it wrote to the cache",
        "block": "of a step: the tokens it wrote to the cache",
        "part_of": "of a step: the tokens it wrote to the cache",
        "models_of": "of a step: the tokens it wrote to the cache",
        "handoffs_of": "of a start: the tokens it wrote to the cache"},
    '"modified"': {
        "_session": "sets it, from `cache_used`",
        "last_warm": "sets it, as it will be after this ping",
        "still_cold": "sets it, as it will be after a ping on its way",
        "note_unwarmed": "sets it anew, for a reply after the list",
        "cache_gone": "whether the cache is gone by the clock",
        "why_not": "whether a ping is due yet",
        "one_more": "whether one more ping would be due",
        "ping": "whether the last ping was answered",
        "send_pings": "who has been quiet longest goes first"},
    '"broken"': {
        "_session": "sets it, from `cache_used`",
        "last_warm": "clears it, as it will be after this ping",
        "still_cold": "clears it, as it will be after a ping on its way",
        "note_unwarmed": "clears it: the rebuild's own line has it",
        "cache_gone": "whether the cache is gone by a break",
        "why_not": "`cold` before `over limit`",
        "lone_words": "asks `cache_gone` for the clock alone",
        "measure_line": "of a step: puts the first break on it",
        "note_wakes": "of a step: why the rebuild was cold"},
    '"clients"': {
        "_session": "sets it: the terminals attached, as Prime counts them",
        "no_tab": "whether no tab is open on it",
        "note_tabs": "when a tab was last seen on it, for `no_tab`",
        "listing": "gives Prime's number on",
        "current": "gives Prime's number on"},
    TOLD: {
        "sizes_said": "the size signals, through `noted_since`",
        "shown_handoff": "what the list and the row show, through `noted_since`",
        "begin_holds": "`handoff begin`, through `noted_since`",
        "compact_holds": "`compact begin`, through `noted_since`",
        "_not_begun": "whether it began or was told, through `noted_since`",
        "handover": "`handoff begin`, through `noted_since`; carries the times on",
        "grow_words": "the fields of the sizes, held against `sizes_said`",
        "due_words": "whether the last size was said, by `sizes_said`",
        "went_on": "names the fields, reads no time",
        "cold_words": "names the fields, reads no time",
        "word_patterns": "the words of a field, reads no time",
        "word_name": "the name of a field, reads no time",
        "load_state": "keeps what reads as a time",
        "deliver": "notes them, by `sizes_said`",
        "note_cold": "notes one",
        "begin_handoff": "notes one",
        "begin_compact": "notes one",
        "keep_begun": "carries them on, before they are written over",
        "are_begins": "whether what was carried on can be read",
        "note_begun": "EXCEPTION: the begin of a compaction that is over",
        "word_before": "EXCEPTION: the word that began an audit that is over",
        "reached_at": "when such a word reached it",
        "left_cold": "EXCEPTION: the word of its last ping, which the compaction followed",
        "still_cold": "EXCEPTION: the moment it was told to go cold, also where it has compacted since",
        "one_more": "EXCEPTION: whether its wait came after it was told for it",
        "compacted_words": "whether it ever ran `compact begin`",
        "note_undone": "EXCEPTION: a begin that no compaction followed",
        "ended_of": "the word that ended it, through `noted_since` at that time",
        "handoffs_of": "the words of a handover, through `noted_since` at its begin",
        "audit_of": "EXCEPTION: the begin of a handover that is over",
        "closing_steps": "EXCEPTION: the begin of a handover that is over",
        "compactions_of": "of a compaction's mark: when its audit began",
        "measure": "of a compaction's mark: whether its begin was looked for",
        "_unfit_handover": "whether there is anything to hand over"},
    OPENS: {
        "log_tail": "a session's log, for `lines_back`",
        "log_parts": "a session's log, from its end",
        "read_log": "a session's log, what it gained: the measurement",
        "start_tokens": "a session's log, from the front: its first turn's size",
        "typed_before_tail": "a session's log, from the front: whether a quote is its opening message",
        "used_before": "a session's log, from the front: whether a request was answered before a restart",
        "child_of": "a session's log, its first line: who started it",
        "log": "cachewarmer.log",
        "switched_on": "cachewarmer.log: when an Off ended",
        "_locked": "the lock file",
        "_read_state": "state.json",
        "load_pings": "pings.json",
        "load_pending": "pending.json",
        "load_ping_counts": "daily.json",
        "load_kept": "a file of state/ or daily/, or of Prime's settings",
        "load_steps": "a day's steps",
        "save_steps": "a day's steps",
        "note_steps": "a day's steps",
        "read_goal": "a goal's file"},
}
TIME_FIELDS = {*cachewarmer.HANDOFF_TIMES, *cachewarmer.COLD_FIELDS, cachewarmer.COLD_HELD, "compact_began_at"}
TIME_LISTS = {"HANDOFF_TIMES", "HANDOFF_LEVELS", "HANDOFF_FIELDS", "COLD_TIMES", "COLD_FIELDS", "COLD_HELD", "FIELD_TEXTS",
              "LAST_WARM", "PARKS_NEW"}
OPENERS = {"open", "read_text", "read_bytes"}
LOG_PIECES = {piece for piece in READERS if piece.isidentifier()}


def globals_of(table):
    """The names a function takes from its module, in the functions inside it too: a local of the same name is none."""
    found = {symbol.get_name() for symbol in table.get_symbols() if symbol.is_global() and symbol.is_referenced()}
    return found.union(*map(globals_of, table.get_children()))


def pieces_in(node):
    """The pieces used in this part of a source as a key, a time's field or a method that opens a file."""
    for one in ast.walk(node):
        if isinstance(one, ast.Attribute) and one.attr in OPENERS:
            yield OPENS
        word = one.value if isinstance(one, ast.Constant) else one.arg if isinstance(one, ast.keyword) else None
        if isinstance(word, str):
            if f'"{word}"' in READERS:
                yield f'"{word}"'
            if word in TIME_FIELDS:
                yield TOLD


def pieces_of_names(names):
    return ({name for name in names if name in LOG_PIECES} | ({TOLD} if names & TIME_LISTS else set())
            | ({OPENS} if "open" in names else set()))


def used(source):
    """{piece: the functions and classes of this source that use it}. Outside of them a list may name the fields; a second
    name for a function, or a lambda, is a reader too, by the line it stands on."""
    found = {piece: set() for piece in READERS}
    named = set()
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            named.add(node.name)
            who, pieces = node.name, set(pieces_in(node))
        else:
            names = [one for one in ast.walk(node) if isinstance(one, ast.Name)]
            names = ({one.id for one in names if isinstance(one.ctx, ast.Load)}
                     - {one.id for one in names if isinstance(one.ctx, ast.Store)})
            who, pieces = f"line {node.lineno}", {piece for piece in pieces_of_names(names) if piece != TOLD}
            for one in ast.walk(node):
                if isinstance(one, ast.Lambda):
                    pieces |= set(pieces_in(one))
        for piece in pieces:
            found[piece].add(who)
    for table in symtable(source, "cachewarmer.py", "exec").get_children():
        if table.get_name() in named:
            for piece in pieces_of_names(globals_of(table)):
                found[piece].add(table.get_name())
    return found


def wrong(source):
    """What does not stand in READERS as this source has it, one line for each."""
    found = used(source)
    return [f"{who} uses {piece} and is not in its list" for piece in READERS for who in sorted(found[piece] - READERS[piece].keys())] + [
        f"{who} is in the list of {piece} and does not use it" for piece in READERS for who in sorted(READERS[piece].keys() - found[piece])]


class OneReader(unittest.TestCase):
    CODE = (ROOT / "cachewarmer.py").read_text(encoding="utf-8")

    def test_each_fact_has_its_one_function(self):
        self.assertEqual(set(FACTS), set(range(3, 21)))
        defined = [node.name for node in ast.parse(self.CODE).body if isinstance(node, ast.FunctionDef)]
        called = {node.func.id for node in ast.walk(ast.parse(self.CODE))
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        for rule, (fact, name) in FACTS.items():
            self.assertEqual((defined.count(name), name in called), (1, True), (rule, fact))

    def test_every_function_that_uses_a_piece_stands_in_its_list_and_no_other(self):
        self.assertEqual(wrong(self.CODE), [])

    def test_a_new_reader_is_noticed_whatever_its_name(self):
        for piece, body in {
                "lines_back": """    return next(lines_back(session["file"], b'"compaction"'), None)""",
                '"written"': '    return session["written"]',
                '"clients"': '    return session["clients"] == 0',
                '"handed_from"': '    return [one["handed_from"]["id"] for one in state["registered"].values() if one.get("handed_from")]',
                "broken_by": "    return broken_by(session, None)",
                TOLD: '    return state["handoff"][session["sessionId"]].get("told_at")',
                "said": "    return [said(one) for one in session]",
                OPENS: '    return Path(session["file"]).read_bytes()'}.items():
            with self.subTest(piece):
                self.assertEqual(wrong(f"{self.CODE}\n\ndef zz(session, state):\n{body}\n"),
                                 [f"zz uses {piece} and is not in its list"])

    def test_a_second_name_or_a_lambda_is_noticed_and_a_local_of_the_same_name_is_none(self):
        line = self.CODE.count("\n") + 1
        self.assertEqual(wrong(f"{self.CODE}zz = broken_by\n"), [f"line {line} uses broken_by and is not in its list"])
        self.assertEqual(wrong(f'{self.CODE}zz = lambda session: session["written"]\n'),
                         [f'line {line} uses "written" and is not in its list'])
        self.assertEqual(wrong(f"{self.CODE}\n\ndef zz(state):\n    said = []\n    return said\n"), [])

    def test_one_in_a_list_that_uses_the_piece_no_more_is_noticed(self):
        changed = self.CODE.replace("lines_back(path, *needles, parts=parts)", "path")
        self.assertNotEqual(changed, self.CODE)
        self.assertEqual(wrong(changed), ["entries_back is in the list of lines_back and does not use it"])

    def test_the_window_reads_no_log(self):
        tree = ast.parse((ROOT / "tray.pyw").read_text(encoding="utf-8"))
        self.assertEqual([node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr in LOG_PIECES], [])
        self.assertEqual([node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == "cachewarmer"], [])

    def test_the_window_goes_by_no_tab_and_never_by_primes_number(self):
        words = [node.value for node in ast.walk(ast.parse((ROOT / "tray.pyw").read_text(encoding="utf-8"))) if isinstance(node, ast.Constant)]
        self.assertEqual((words.count("no_tab"), words.count("clients")), (1, 0))


if __name__ == "__main__":
    unittest.main()
