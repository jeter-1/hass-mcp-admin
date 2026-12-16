"""HAMCP-750 (release 2.18.0, C1a): a trace watch filtered by branch or step.

``set_automation_trace_watch`` ``add`` takes ``path_filter`` (1 to 4 step
paths) and ``filter_failures``. A run is captured only when it reached a step
at or under one of the paths; a failure (a failure stop, an error field, or
a failed_conditions run the watch captures) is kept off the filter unless
``filter_failures`` is true (design G17). A filtered run is marked seen and
never re-read (G19), is never sanitized or stored, and counts in the
runtime-only ``filtered_out_count`` over the last hour. Reads stay bounded
by the existing five per poll (G18).

The filter matches only steps a run reached: a condition a run evaluated
(a choose option's or an if's conditions, a repeat's while or until) is not
a reached step, so a run that tested a branch and did not take it does not
match that branch (G16, accepted by the architect as a documented
limitation). Core also writes the result of each such test as an element at
the option, ``if`` or ``repeat`` path itself; that element is a test too
(HAMCP750-R1-01).

Core shapes: Home Assistant 2026.12.2 (``9bb855bb``). ``helpers/script.py``
``_test_conditions`` (978-1009) wraps the test in ``trace_condition_function``,
whose ``trace_condition`` (``helpers/condition/tracing.py`` 29-41) appends an
element at the current path: ``choose/<idx>`` for every option tested
(1015-1019), ``if`` (1071-1074), and ``repeat`` for while and until
(1173, 1217, under ``@async_trace_path("repeat")`` at 1248). Bodies run under
``sequence`` (1021, 1113), ``then``, ``else`` and ``default``. Offline: the
HAMCP-225 fake Core, audit, runtime and clock. Every value is synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp225_trace_snapshots import all_store_bytes, header  # noqa: E402
from tests.test_hamcp546_trace_watch_survival import WatchCase  # noqa: E402
from ha_mcp_engineering import trace_path_summary  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402
from ha_mcp_engineering.trace_snapshots import store as store_module  # noqa: E402


HOUR = 3600
MARKER = "zz-synthetic-filtered-marker"
FILTER_WORDS = (b"watch_filter", b"trace-watch-sidecar-v3", b"path_filter", b"filter_failures",
                b"filtered_out")
# Core 2026.12.2 key shapes, in Core's insertion order (helpers/script.py 978-1248).
CHOSE_OPTION_1 = ("trigger/0", "action/0", "action/1", "action/1/choose/0",
                  "action/1/choose/0/conditions/0", "action/1/choose/1",
                  "action/1/choose/1/conditions/0", "action/1/choose/1/sequence/0")
CHOSE_OPTION_0 = ("trigger/0", "action/0", "action/1", "action/1/choose/0",
                  "action/1/choose/0/conditions/0", "action/1/choose/0/sequence/0")
CHOSE_DEFAULT = ("trigger/0", "action/1", "action/1/choose/0", "action/1/choose/0/conditions/0",
                 "action/1/choose/1", "action/1/choose/1/conditions/0", "action/1/default/0")
# Option 0 taken, with an empty sequence: only its test and its result remain.
CHOSE_EMPTY_OPTION_0 = ("trigger/0", "action/1", "action/1/choose/0",
                        "action/1/choose/0/conditions/0")
TOOK_THEN = ("trigger/0", "action/2", "action/2/if", "action/2/if/condition/0", "action/2/then/0")
TOOK_ELSE = ("trigger/0", "action/2", "action/2/if", "action/2/if/condition/0", "action/2/else/0")
# A while repeat that never entered its body, and one that did.
WHILE_NEVER_ENTERED = ("trigger/0", "action/3", "action/3/repeat", "action/3/repeat/while/0")
WHILE_ENTERED = ("trigger/0", "action/3", "action/3/repeat", "action/3/repeat/while/0",
                 "action/3/repeat/sequence/0")
# An until repeat runs its body first; a count repeat has no test.
UNTIL_RAN = ("trigger/0", "action/3", "action/3/repeat/sequence/0", "action/3/repeat",
             "action/3/repeat/until/0")
COUNT_RAN = ("trigger/0", "action/3", "action/3/repeat/sequence/0")
# A choose nested in a repeat body tested option 0 and took none.
NESTED_TESTED = ("trigger/0", "action/3", "action/3/repeat/sequence/0",
                 "action/3/repeat/sequence/0/choose/0",
                 "action/3/repeat/sequence/0/choose/0/conditions/0")


def trace(keys):
    return {key: [{"path": key, "timestamp": "t"}] for key in keys}


class FilterCase(WatchCase):
    def add_traced(self, run_id, keys, execution="finished", *, error=None, alias="Synthetic"):
        row = header(run_id, execution, error=error)
        self.core.runs.append(row)
        self.core.details[run_id] = {**row, "config": {"alias": alias}, "context": {"id": "ctx"},
                                     "blueprint_inputs": None, "trace": trace(keys)}

    async def filtered(self, path_filter, mode="executed", **kwargs):
        await self.watched(mode=mode, path_filter=path_filter, **kwargs)
        return self.stored()["watch_id"]

    def gets(self):
        return [p["run_id"] for p in self.core.sent if p["type"] == "trace/get"]

    def slots(self):
        found = {}
        for name in store_module.SIDECAR_SLOTS:
            path = self.root / c.MODEL / name
            if path.exists():
                found[name] = json.loads(path.read_text())
        return found

    def newest_slot(self):
        return max(self.slots().values(), key=lambda value: value["generation"])

    def add_rows(self):
        return [r for r in self.audit.rows
                if r["event"] == "trace_watch_change" and r["result_status"] == "add"]


class ContractTests(unittest.TestCase):
    def valid(self, **arguments):
        c.validate_watch({"action": "add", "automation_id": "a1", **arguments})

    def invalid(self, **arguments):
        with self.assertRaises(c.TraceSnapshotError) as raised:
            c.validate_watch({"action": "add", "automation_id": "a1", **arguments})
        self.assertEqual(raised.exception.reason, "invalid_arguments")

    def test_accepted_filters(self):
        for value in (["action/1"], ["trigger/0", "action/2/then"], ["action"],
                      ["action/1/choose/0/sequence/0"], ["action/1/default"],
                      ["action/0", "action/1", "action/2", "action/3"],
                      ["action/" + "a" * 248]):
            with self.subTest(value=value):
                self.valid(path_filter=value)
                self.valid(path_filter=value, filter_failures=True)
                self.valid(path_filter=value, filter_failures=False)

    def test_refused_filters(self):
        for value in ([], ["action/0"] * 2, [f"action/{i}" for i in range(5)], "action/1",
                      ("action/1",), [1], [None], [""], ["action/"], ["action//1"], ["/action"],
                      ["Action/1"], ["action/1 "], ["action/é"], ["sequence/0"], ["zz/1"],
                      ["condition"], ["condition/0"], ["action/1/choose/0/conditions/0"],
                      ["action/1/choose/0/conditions"], ["action/2/if"], ["action/2/if/condition"],
                      ["action/3/repeat/while/0"], ["action/3/repeat/until"],
                      ["action/" + "a" * 249], {"action/1": True}):
            with self.subTest(value=value):
                self.invalid(path_filter=value)

    def test_filter_failures_is_strict_and_needs_a_filter(self):
        for value in (1, 0, "true", None):
            with self.subTest(value=value):
                self.invalid(path_filter=["action/1"], filter_failures=value)
        self.invalid(filter_failures=True)
        self.invalid(filter_failures=False)
        self.invalid(path_filter=None)

    def test_the_filter_is_an_add_input_only(self):
        for action, extra in (("remove", {"automation_id": "a1"}), ("renew", {}),
                              ("renew", {"automation_id": "a1"}), ("list", {}),
                              ("clear", {"automation_id": "a1"})):
            for field, value in (("path_filter", ["action/1"]), ("filter_failures", False),
                                 ("filter_failures", True)):
                with self.subTest(action=action, field=field, value=value):
                    with self.assertRaises(c.TraceSnapshotError):
                        c.validate_watch({"action": action, **extra, field: value})

    def test_reached_keys(self):
        self.assertEqual(trace_path_summary.reached_keys(trace(CHOSE_OPTION_1)),
                         ["trigger/0", "action/0", "action/1", "action/1/choose/1/sequence/0"])
        self.assertEqual(trace_path_summary.reached_keys(trace(TOOK_ELSE)),
                         ["trigger/0", "action/2", "action/2/else/0"])
        self.assertEqual(trace_path_summary.reached_keys(trace(CHOSE_EMPTY_OPTION_0)),
                         ["trigger/0", "action/1"])
        self.assertEqual(trace_path_summary.reached_keys(trace(WHILE_NEVER_ENTERED)),
                         ["trigger/0", "action/3"])
        self.assertEqual(trace_path_summary.reached_keys(trace(UNTIL_RAN)),
                         ["trigger/0", "action/3", "action/3/repeat/sequence/0"])
        self.assertEqual(trace_path_summary.reached_keys(trace(NESTED_TESTED)),
                         ["trigger/0", "action/3", "action/3/repeat/sequence/0"])
        self.assertEqual(trace_path_summary.reached_keys({1: [], "condition/0": [], "zz/1": [],
                                                          "action/4": []}), ["action/4"])
        self.assertEqual(trace_path_summary.reached_keys(["action/1"]), [])
        self.assertEqual(trace_path_summary.reached_keys(None), [])

    def test_reaches(self):
        reaches = trace_path_summary.reaches
        self.assertIs(reaches(trace(("action/1",)), ("action/1",)), True)
        self.assertIs(reaches(trace(("action/10",)), ("action/1",)), False)
        self.assertIs(reaches(trace(("action/1/choose/10/sequence/0",)), ("action/1/choose/1",)),
                      False)
        self.assertIs(reaches(trace(("action/1/choose/1/sequence/0",)), ("action/1/choose/1",)),
                      True)
        self.assertIs(reaches(trace(("action/1",)), ("action/1/choose/0",)), False)
        self.assertIs(reaches(trace(("action/0", "action/5")), ("action/9", "action/5")), True)


class MatchTests(FilterCase):
    async def test_a_prefix_matches_whole_segments_only(self):
        await self.filtered(["action/1"])
        self.add_traced("r1", ("trigger/0", "action/0", "action/1"))
        self.add_traced("r2", ("trigger/0", "action/0", "action/10"))
        self.add_traced("r3", ("trigger/0", "action/1/choose/1/sequence/0"))
        await self.poll()
        self.assertEqual(self.held(), ["r1", "r3"])
        self.assertEqual((await self.row())["filtered_out_count"], 1)

    async def test_a_run_that_tested_a_branch_and_did_not_take_it_is_not_captured(self):
        # G16 (architect, condition 3): option 0's conditions were evaluated
        # and failed; option 1 was taken. The filter names option 0.
        await self.filtered(["action/1/choose/0"])
        self.add_traced("tested", CHOSE_OPTION_1)
        self.add_traced("took", CHOSE_OPTION_0)
        await self.poll()
        self.assertEqual(self.held(), ["took"])
        self.assertEqual((await self.row())["filtered_out_count"], 1)

    async def test_an_if_that_evaluated_its_condition_and_took_else(self):
        await self.filtered(["action/2/then"])
        self.add_traced("else", TOOK_ELSE)
        self.add_traced("then", TOOK_THEN)
        await self.poll()
        self.assertEqual(self.held(), ["then"])

    async def test_an_option_tested_and_not_taken_is_not_captured(self):
        # HAMCP750-R1-01: Core writes the result of option 0's test at
        # action/1/choose/0 whether or not option 0 is taken.
        await self.filtered(["action/1/choose/0"])
        self.add_traced("untaken", ("trigger/0", "action/1", "action/1/choose/0",
                                    "action/1/choose/0/conditions/0"))
        self.add_traced("other", CHOSE_OPTION_1)
        self.add_traced("taken", CHOSE_OPTION_0)
        await self.poll()
        self.assertEqual(self.held(), ["taken"])
        self.assertEqual((await self.row())["filtered_out_count"], 2)

    async def test_a_taken_branch_with_an_empty_sequence_matches_nothing(self):
        await self.filtered(["action/1/choose/0"])
        self.add_traced("empty", CHOSE_EMPTY_OPTION_0)
        await self.poll()
        self.assertEqual(self.held(), [])
        self.assertEqual((await self.row())["filtered_out_count"], 1)

    async def test_a_repeat_whose_body_never_ran_is_not_captured(self):
        await self.filtered(["action/3/repeat"])
        self.add_traced("never", WHILE_NEVER_ENTERED)
        self.add_traced("entered", WHILE_ENTERED)
        self.add_traced("until", UNTIL_RAN)
        self.add_traced("count", COUNT_RAN)
        await self.poll()
        self.assertEqual(sorted(self.held()), ["count", "entered", "until"])
        self.assertEqual((await self.row())["filtered_out_count"], 1)

    async def test_a_choose_nested_in_a_repeat_body(self):
        await self.filtered(["action/3/repeat/sequence/0/choose/0"])
        self.add_traced("tested", NESTED_TESTED)
        self.add_traced("taken", NESTED_TESTED[:4] + (
            "action/3/repeat/sequence/0/choose/0/conditions/0",
            "action/3/repeat/sequence/0/choose/0/sequence/0"))
        await self.poll()
        self.assertEqual(self.held(), ["taken"])

    async def test_the_step_itself_still_matches_with_its_if_result_present(self):
        await self.filtered(["action/2"])
        self.add_traced("then", TOOK_THEN)
        self.add_traced("else", TOOK_ELSE)
        self.add_traced("skipped", ("trigger/0", "action/1"))
        await self.poll()
        self.assertEqual(sorted(self.held()), ["else", "then"])

    async def test_default_and_else_branches(self):
        await self.filtered(["action/1/default", "action/2/else"])
        self.add_traced("d", CHOSE_DEFAULT)
        self.add_traced("e", TOOK_ELSE)
        self.add_traced("o", CHOSE_OPTION_1)
        await self.poll()
        self.assertEqual(self.held(), ["d", "e"])

    async def test_a_trigger_filter(self):
        await self.filtered(["trigger/1"])
        self.add_traced("t0", ("trigger/0", "action/0"))
        self.add_traced("t1", ("trigger/1", "action/0"))
        await self.poll()
        self.assertEqual(self.held(), ["t1"])

    async def test_a_malformed_trace_matches_nothing(self):
        await self.filtered(["action/1"])
        self.core.runs.append(header("bad"))
        self.core.details["bad"] = {**header("bad"), "config": {}, "trace": ["action/1"]}
        await self.poll()
        self.assertEqual(self.held(), [])
        self.assertEqual((await self.row())["filtered_out_count"], 1)

    async def test_a_watch_without_a_filter_is_unchanged(self):
        await self.watched()
        self.add_traced("r1", ("trigger/0", "action/9"))
        await self.poll()
        self.assertEqual(self.held(), ["r1"])
        row = await self.row()
        self.assertEqual((row["path_filter"], row["filter_failures"], row["filtered_out_count"]),
                         (None, False, 0))


class FailureTests(FilterCase):
    """G17: a failure is kept off the filter unless filter_failures is true."""

    async def test_failures_are_kept_off_the_filter(self):
        await self.filtered(["action/5"])
        self.add_traced("stop", ("trigger/0", "action/0"), "error")
        self.add_traced("err", ("trigger/0", "action/0"), error="zz synthetic error")
        self.add_traced("ok", ("trigger/0", "action/0"))
        await self.poll()
        self.assertEqual(self.held(), ["err", "stop"])
        self.assertEqual((await self.row())["filtered_out_count"], 1)

    async def test_filter_failures_filters_them_too(self):
        await self.filtered(["action/5"], filter_failures=True)
        self.add_traced("stop", ("trigger/0", "action/0"), "error")
        self.add_traced("err", ("trigger/0", "action/0"), error="zz synthetic error")
        self.add_traced("hit", ("trigger/0", "action/5"), "aborted")
        await self.poll()
        self.assertEqual(self.held(), ["hit"])
        self.assertEqual((await self.row())["filtered_out_count"], 2)

    async def test_failures_mode_with_a_filter(self):
        await self.filtered(["action/5"], mode="failures", filter_failures=True)
        self.add_traced("off", ("trigger/0", "action/0"), "error")
        self.add_traced("on", ("trigger/0", "action/5/then/0"), "error")
        self.add_traced("fine", ("trigger/0", "action/5"))
        await self.poll()
        self.assertEqual(self.held(), ["on"])
        self.assertNotIn("fine", self.gets())

    async def test_a_failed_conditions_run_is_kept_as_a_failure(self):
        # Its trace reaches only trigger and condition keys.
        await self.filtered(["action/1"], include_condition_failures=True)
        self.add_traced("cond", ("trigger/0", "condition/0"), "failed_conditions")
        await self.poll()
        self.assertEqual(self.held(), ["cond"])

    async def test_a_failed_conditions_run_is_filtered_with_filter_failures(self):
        await self.filtered(["action/1"], include_condition_failures=True, filter_failures=True)
        self.add_traced("cond", ("trigger/0", "condition/0"), "failed_conditions")
        self.add_traced("trig", ("trigger/0", "condition/0"), "failed_conditions")
        await self.poll()
        self.assertEqual(self.held(), [])
        self.assertEqual((await self.row())["filtered_out_count"], 2)


class BoundTests(FilterCase):
    async def test_a_filtered_run_is_never_sanitized_or_stored(self):
        await self.filtered(["action/1"])
        self.add_traced("off", ("trigger/0", "action/2"), alias=MARKER)
        self.add_traced("on", ("trigger/0", "action/1"))
        with patch.object(self.service, "prepare", wraps=self.service.prepare) as spy:
            await self.poll()
        self.assertEqual([call.kwargs["run_id"] for call in spy.call_args_list], ["on"])
        self.assertNotIn(MARKER.encode(), all_store_bytes(self.root))
        self.assertNotIn(MARKER, json.dumps(self.audit.rows))
        row = await self.row()
        self.assertEqual((row["captured_count"], row["uncaptured_runs"], row["snapshots_held"]),
                         (1, 0, 1))

    async def test_the_key_scan_runs_off_the_event_loop(self):
        # LOAD RULE: a trace's keys are scanned in a worker thread, never on the loop.
        await self.filtered(["action/1"])
        self.add_traced("off", ("trigger/0", "action/2"))
        self.add_traced("on", ("trigger/0", "action/1"))
        loop_thread, seen = threading.get_ident(), []
        real = trace_path_summary.reaches

        def recording(*args):
            seen.append(threading.get_ident())
            return real(*args)

        with patch.object(trace_path_summary, "reaches", recording):
            await self.poll()
        self.assertEqual(len(seen), 2)
        self.assertNotIn(loop_thread, seen)
        self.assertEqual(self.held(), ["on"])

    async def test_reads_stay_at_five_per_poll(self):
        # G18: seven unmatched runs take two polls; nothing is read twice.
        await self.filtered(["action/9"])
        for i in range(7):
            self.add_traced(f"r{i}", ("trigger/0", "action/0"))
        await self.poll()
        self.assertEqual(self.gets(), [f"r{i}" for i in range(5)])
        await self.poll()
        self.assertEqual(self.gets(), [f"r{i}" for i in range(7)])
        await self.poll()
        self.assertEqual(len(self.gets()), 7)
        self.assertEqual((await self.row())["filtered_out_count"], 7)

    async def test_a_filtered_run_is_not_read_again_after_a_restart(self):
        # G19: it is seen, as a captured run is.
        watch_id = await self.filtered(["action/9"])
        self.add_traced("r1", ("trigger/0", "action/0"))
        await self.poll()
        self.assertIn(self.service._persisted("r1"), self.stored()["seen_run_ids"])
        self.restart()
        await self.poll()
        self.assertEqual(self.gets(), ["r1"])
        self.assertEqual(self.stored()["watch_id"], watch_id)


class CountTests(FilterCase):
    async def test_the_count_is_runtime_only_and_hourly(self):
        await self.filtered(["action/9"])
        self.add_traced("r1", ("trigger/0", "action/0"))
        self.add_traced("r2", ("trigger/0", "action/0"))
        await self.poll()
        self.assertEqual((await self.row())["filtered_out_count"], 2)
        for word in (b"filtered_out",):
            self.assertNotIn(word, all_store_bytes(self.root))
        self.clock.now += c.RECENT_SECONDS
        self.assertEqual((await self.row())["filtered_out_count"], 0)

    async def test_a_restart_resets_the_count(self):
        await self.filtered(["action/9"])
        self.add_traced("r1", ("trigger/0", "action/0"))
        await self.poll()
        self.restart()
        self.assertEqual((await self.row())["filtered_out_count"], 0)

    async def test_a_removed_watch_drops_its_count(self):
        old = await self.filtered(["action/9"])
        self.add_traced("r1", ("trigger/0", "action/0"))
        await self.poll()
        await self.service.watch(action="remove", automation_id="a1")
        self.assertNotIn(old, self.service.recent_filtered)
        # Not polled yet: a new watch starts at zero.
        await self.add_watch(path_filter=["action/9"])
        self.assertEqual((await self.row())["filtered_out_count"], 0)

    def test_the_count_has_a_scope(self):
        self.assertIn("filtered_out_count", c.COUNTER_SCOPES)
        self.assertIn("last hour", c.COUNTER_SCOPES["filtered_out_count"])


class WatchRowTests(FilterCase):
    async def test_the_row_and_the_add_audit(self):
        watch_id = await self.filtered(["action/2/then", "action/1"], filter_failures=True)
        row = await self.row()
        self.assertEqual((row["path_filter"], row["filter_failures"]),
                         (["action/2/then", "action/1"], True))
        audit = self.add_rows()[-1]
        self.assertEqual((audit["watch_id"], audit["path_filter"], audit["filter_failures"]),
                         (watch_id, ["action/2/then", "action/1"], True))

    async def test_an_add_without_a_filter_audits_none(self):
        await self.watched()
        audit = self.add_rows()[-1]
        self.assertEqual((audit["path_filter"], audit["filter_failures"]), (None, False))

    async def test_a_replacing_add_sets_or_clears_the_filter(self):
        watch_id = await self.filtered(["action/1"], filter_failures=True)
        await self.add_watch(path_filter=["action/3"])
        row = await self.row()
        self.assertEqual((row["watch_id"], row["path_filter"], row["filter_failures"]),
                         (watch_id, ["action/3"], False))
        await self.add_watch()
        row = await self.row()
        self.assertEqual((row["path_filter"], row["filter_failures"]), (None, False))
        self.add_traced("r1", ("trigger/0", "action/0"))
        await self.poll()
        self.assertEqual(self.held(), ["r1"])

    async def test_refusals_through_the_service_change_nothing(self):
        await self.filtered(["action/1"])
        before = json.dumps(self.index(), sort_keys=True), self.newest_slot()
        for kwargs in ({"action": "add", "path_filter": ["condition/0"]},
                       {"action": "add", "filter_failures": True},
                       {"action": "renew", "path_filter": ["action/1"]},
                       {"action": "remove", "filter_failures": True}):
            with self.subTest(kwargs=kwargs):
                error = await self.refused(self.service.watch(automation_id="a1", **kwargs))
                self.assertEqual(error.reason, "invalid_arguments")
        self.assertEqual((json.dumps(self.index(), sort_keys=True), self.newest_slot()), before)


class SidecarTests(FilterCase):
    """G20: the filter persists in a v3 slot only while a watch has one."""

    async def test_a_store_without_a_filter_holds_no_v3_byte(self):
        await self.watched()
        await self.add_watch(automation_id="a2", include_condition_failures=True)
        self.add_traced("r1", ("trigger/0", "action/0"))
        await self.poll()
        data = all_store_bytes(self.root)
        for word in FILTER_WORDS:
            self.assertNotIn(word, data)
        self.assertEqual(self.newest_slot()["model"], c.SIDECAR_MODEL_CONDITIONS)

    async def test_a_filter_writes_v3_and_survives_a_restart(self):
        watch_id = await self.filtered(["action/1"], filter_failures=True)
        slot = self.newest_slot()
        self.assertEqual(slot["model"], c.SIDECAR_MODEL_FILTER)
        self.assertEqual(slot[store_module.FILTER_KEY],
                         [{"watch_id": watch_id, "path_filter": ["action/1"],
                           "filter_failures": True}])
        self.assertNotIn(store_module.CONDITION_KEY, slot)
        self.restart()
        row = await self.row()
        self.assertEqual((row["path_filter"], row["filter_failures"]), (["action/1"], True))
        self.add_traced("off", ("trigger/0", "action/0"), "error")
        self.add_traced("on", ("trigger/0", "action/1"))
        await self.poll()
        self.assertEqual(self.held(), ["on"])

    async def test_a_filter_and_the_condition_flag_together(self):
        watch_id = await self.filtered(["action/1"], include_condition_failures=True)
        slot = self.newest_slot()
        self.assertEqual(slot["model"], c.SIDECAR_MODEL_FILTER)
        self.assertEqual(slot[store_module.CONDITION_KEY], [watch_id])
        self.restart()
        row = await self.row()
        self.assertEqual((row["path_filter"], row["include_condition_failures"]),
                         (["action/1"], True))

    async def test_clearing_the_filter_writes_v1_again(self):
        await self.filtered(["action/1"])
        await self.add_watch()
        self.assertEqual(self.newest_slot()["model"], c.SIDECAR_MODEL)
        await self.add_watch(priority="high")
        self.assertEqual({s["model"] for s in self.slots().values()}, {c.SIDECAR_MODEL})
        for word in FILTER_WORDS[:2]:
            self.assertNotIn(word, all_store_bytes(self.root))

    async def test_a_removed_watch_drops_its_filter(self):
        await self.filtered(["action/1"])
        await self.add_watch(automation_id="a2")
        await self.service.watch(action="remove", automation_id="a1")
        self.assertNotIn(store_module.FILTER_KEY, self.newest_slot())

    async def test_a_lapse_and_reinstatement_keep_the_filter(self):
        watch_id = await self.filtered(["action/1"], duration_hours=1)
        self.clock.now += 3 * HOUR
        value, _ = await self.service.watch(action="list")
        self.assertEqual([(r["watch_id"], r["path_filter"]) for r in value["lapsed"]],
                         [(watch_id, ["action/1"])])
        self.assertEqual(self.newest_slot()[store_module.FILTER_KEY][0]["watch_id"], watch_id)
        value, _ = await self.service.watch(action="renew", automation_id="a1", duration_hours=24)
        self.assertEqual(value["renewed"][0]["outcome"], "reinstated")
        self.assertEqual(value["watches"][0]["path_filter"], ["action/1"])

    async def test_slot_damage_resets_the_filter_and_keeps_the_snapshots(self):
        await self.filtered(["action/1"])
        self.add_traced("on", ("trigger/0", "action/1"))
        await self.poll()
        for name in store_module.SIDECAR_SLOTS:
            path = self.root / c.MODEL / name
            if path.exists():
                path.write_bytes(b"[]")
        self.restart()
        self.assertEqual(self.held(), ["on"])
        self.assertIsNone((await self.row())["path_filter"])

    def test_the_validator_negatives(self):
        base = {"model": c.SIDECAR_MODEL, "generation": 1, "index_sha256": "a" * 64,
                **store_module.empty_state()}
        row = {"watch_id": "1" * 32, "path_filter": ["action/1"], "filter_failures": False}
        good = {**base, "model": c.SIDECAR_MODEL_FILTER, store_module.FILTER_KEY: [row]}
        self.assertIs(store_module.validate_sidecar(good), good)
        both = {**good, store_module.CONDITION_KEY: ["1" * 32]}
        self.assertIs(store_module.validate_sidecar(both), both)
        rows = [{**row, "watch_id": f"{i + 1:032x}"} for i in range(store_module.CONDITION_MAX)]
        store_module.validate_sidecar({**good, store_module.FILTER_KEY: rows})
        second = {**row, "watch_id": "2" * 32}
        bad = [
            {**good, store_module.FILTER_KEY: []},
            {**good, store_module.FILTER_KEY: [second, row]},
            {**good, store_module.FILTER_KEY: [row, row]},
            {**good, store_module.FILTER_KEY: rows + [{**row, "watch_id": f"{999:032x}"}]},
            {**good, store_module.FILTER_KEY: row},
            {**good, store_module.FILTER_KEY: [{**row, "watch_id": "G" * 32}]},
            {**good, store_module.FILTER_KEY: [{**row, "path_filter": []}]},
            {**good, store_module.FILTER_KEY: [{**row, "path_filter": ["condition/0"]}]},
            {**good, store_module.FILTER_KEY: [{**row, "path_filter": "action/1"}]},
            {**good, store_module.FILTER_KEY: [{**row, "filter_failures": 0}]},
            {**good, store_module.FILTER_KEY: [{**row, "extra": 1}]},
            {**good, store_module.FILTER_KEY: [{"watch_id": "1" * 32, "path_filter": ["action/1"]}]},
            {**good, "model": c.SIDECAR_MODEL},
            {**good, "model": c.SIDECAR_MODEL_CONDITIONS},
            {**both, "model": c.SIDECAR_MODEL_CONDITIONS},
            {**base, "model": c.SIDECAR_MODEL_FILTER},
            {**base, "model": c.SIDECAR_MODEL_FILTER, store_module.CONDITION_KEY: ["1" * 32]},
            {**both, store_module.CONDITION_KEY: []},
            {**good, "extra": 1},
        ]
        for value in bad:
            with self.subTest(value={k: v for k, v in value.items() if k != "snapshots"}):
                with self.assertRaises(store_module.StoreError):
                    store_module.validate_sidecar(value)

    def test_the_worst_case_v3_slot_fits(self):
        from tests.test_hamcp296_trace_watch_lifecycle import WorstCaseSizeTests

        helper = WorstCaseSizeTests()
        ids = sorted([f"{i + 1:032x}" for i in range(c.MAX_WATCHES)]
                     + [f"{i + 100:032x}" for i in range(c.LAPSED_MAX)])
        slot = {"model": c.SIDECAR_MODEL_FILTER, "generation": 10**15,
                "index_sha256": "a" * 64,
                "snapshots": [helper.snapshot(i, c.SNAPSHOT_BYTES) for i in range(c.MAX_SNAPSHOTS)],
                "overflow": [helper.watch(i) for i in range(c.MAX_WATCHES)],
                "watch_meta": [{"watch_id": f"{i + 1:032x}", "priority": "normal",
                                "renewed_at_ms": 10**15} for i in range(c.MAX_WATCHES)],
                "lapsed": [{"watch_id": f"{i + 100:032x}", "automation_id": "l" * 250 + f"{i:06d}",
                            "mode": "failures", "priority": "normal", "created_at_ms": 10**15,
                            "expired_at_ms": 10**15, "reason": "displaced",
                            "captured_count": 10**15} for i in range(c.LAPSED_MAX)],
                "lapsed_dropped": 10**15,
                store_module.CONDITION_KEY: ids,
                store_module.FILTER_KEY: [
                    {"watch_id": i, "filter_failures": True,
                     "path_filter": [f"action/{n}" + "/a" * 123 for n in range(4)]} for i in ids]}
        raw = c.canonical(store_module.validate_sidecar(slot))
        self.assertLess(len(raw), 3_800_000)
        self.assertLessEqual(len(raw), c.SIDECAR_BYTES)


class ConstantsTests(unittest.TestCase):
    def test_values(self):
        self.assertEqual(c.SIDECAR_MODEL_FILTER, "trace-watch-sidecar-v3")
        self.assertEqual(store_module.FILTER_KEY, "watch_filter")
        self.assertEqual((c.PATH_FILTER_MAX, c.PATH_FILTER_CHARS), (4, 255))
        self.assertEqual(c.MAX_CAPTURES, 5)


if __name__ == "__main__":
    unittest.main()
