"""HAMCP-809 (A2-R2-01): the add-on outcome store's integrity property.

A stored outcome is returned only when it is closed, bound to its child,
hash-consistent and of a written shape. Any other record is omitted and
never raised, so a corrupt file cannot fault task projection. Records here
are synthetic; each malformed case is re-hashed so the guard under test,
not the hash check, is what refuses it.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.f3_runtime import runtime as runtime_module  # noqa: E402
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    MANUAL_RESTORE_TEXT,
)
from ha_mcp_engineering.governance.normalize import stable_hash  # noqa: E402

AddonOutcomeStore = runtime_module.AddonOutcomeStore
CHILD = "synthetic-child-0001"
OTHER = "synthetic-child-0002"

UPDATE_DISPATCH = {
    "outcome": "update_accepted",
    "failure_category": None,
    "update_sent": True,
    "provider_response_received": True,
    "pre_update_backup_id": "synthetic-backup-1",
    "pre_update_backup_content_check": "holds_installed_version",
}
UPDATE_READBACK = {
    "status": "verified",
    "outcome_class": "updated",
    "mismatch_fields": [],
    "failure_category": None,
    "versions": {
        "plan_installed": "1.0.0",
        "plan_latest": "1.1.0",
        "post_installed": "1.1.0",
        "post_latest": "1.1.0",
    },
    "pre_update_backup_id": "synthetic-backup-1",
    "manual_restore_mechanism": runtime_module.ADDON_UPDATE_RESTORE_MECHANISM,
    "manual_restore_required": False,
}
OPTIONS_READBACK = {
    "status": "failed",
    "outcome_class": "readback_mismatch",
    "mismatch_fields": ["options_readback_mismatch"],
    "failure_category": None,
    "options_mismatch": {
        "named": [
            {"field": 'options["verbose"]', "kind": "shown"},
            {
                "field": 'options["password"]',
                "kind": "withheld",
                "planned_state": "set",
                "observed_state": "changed",
            },
        ],
        "named_overflow": 0,
        "unnamed_count_delta": {"opaque": 1},
        "withheld_digest_changed": False,
    },
    "ambiguous_read_back": None,
    "rollback_descriptor_prepared": True,
}


def rehashed(value: dict) -> dict:
    body = {name: item for name, item in value.items() if name != "record_hash"}
    return {**body, "record_hash": stable_hash(body)}


class OutcomeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = AddonOutcomeStore(self.temp.name)

    def written(self, operation="update_addon", **facts):
        facts.setdefault("dispatch", UPDATE_DISPATCH)
        facts.setdefault("readback", UPDATE_READBACK)
        return self.store.record(CHILD, operation, **facts)

    def stored(self, value, child=CHILD):
        path = self.store._path(child)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def fresh(self):
        """A new store on the same root, as after a process restart."""

        return AddonOutcomeStore(self.temp.name)

    def test_a_written_record_reloads_in_a_new_process(self):
        value = self.written()
        self.assertEqual(self.fresh().get(CHILD), value)
        self.assertEqual(value["dispatch"], UPDATE_DISPATCH)
        self.assertEqual(value["readback"], UPDATE_READBACK)

    def test_a_later_fact_keeps_the_earlier_one(self):
        self.store.record(CHILD, "update_addon", dispatch=UPDATE_DISPATCH)
        self.store.record(CHILD, "update_addon", readback=UPDATE_READBACK)
        value = self.fresh().get(CHILD)
        self.assertEqual(value["dispatch"], UPDATE_DISPATCH)
        self.assertEqual(value["readback"], UPDATE_READBACK)

    def test_a_record_that_cannot_be_looked_up_is_not_replaced(self):
        """The disk fails both the read and the look: nothing says it is free."""

        self.store.record(CHILD, "update_addon", dispatch=UPDATE_DISPATCH)
        path = self.store._path(CHILD)
        before = path.read_bytes()
        error = OSError(errno.EIO, "synthetic")
        with mock.patch.object(Path, "read_text", side_effect=error), \
                mock.patch.object(os, "lstat", side_effect=error):
            with self.assertRaises(OSError):
                self.store.record(CHILD, "update_addon", readback=UPDATE_READBACK)
        self.assertEqual(before, path.read_bytes())
        self.store.record(CHILD, "update_addon", readback=UPDATE_READBACK)
        self.assertEqual(self.fresh().get(CHILD)["dispatch"], UPDATE_DISPATCH)

    def test_options_and_failure_shapes_reload(self):
        failure = {"outcome": None, "failure_category": "timeout", "dispatched": True}
        value = self.store.record(
            CHILD, "set_addon_options", dispatch=failure, readback=OPTIONS_READBACK
        )
        self.assertEqual(self.fresh().get(CHILD), value)

    def test_an_incorrect_hash_is_omitted(self):
        value = self.written()
        self.stored({**value, "record_hash": "0" * 64})
        self.assertIsNone(self.fresh().get(CHILD))
        # Changed facts under the old hash are omitted too.
        changed = json.loads(json.dumps(value))
        changed["readback"]["manual_restore_required"] = True
        self.stored(changed)
        self.assertIsNone(self.fresh().get(CHILD))

    def test_another_childs_record_is_omitted(self):
        value = self.written()
        # A record bound to one child, placed at another child's path,
        # keeps a valid hash but names the wrong child.
        self.stored(value, child=OTHER)
        self.assertIsNone(self.fresh().get(OTHER))
        self.stored(rehashed({**value, "child_id": 7}), child=OTHER)
        self.assertIsNone(self.fresh().get(OTHER))

    def malformed_records(self, base):
        update = base["dispatch"], base["readback"]
        def facts(dispatch=update[0], readback=update[1], **top):
            return rehashed({**base, "dispatch": dispatch, "readback": readback, **top})
        rb = dict(update[1])
        yield "operation as a list", facts(operation=["update_addon"])
        yield "operation as a dict", facts(operation={"update_addon": 1})
        yield "unknown operation", facts(operation="restart_addon")
        yield "operation shape swapped", facts(operation="set_addon_options")
        yield "model", facts(model="f3_addon_outcome/v0")
        yield "hash as a number", {**facts(), "record_hash": 5}
        yield "extra top key", facts(extra=True)
        missing = facts()
        del missing["dispatch"]
        yield "missing top key", missing
        yield "dispatch as a list", facts(dispatch=[UPDATE_DISPATCH])
        yield "dispatch bool as text", facts(
            dispatch={**UPDATE_DISPATCH, "update_sent": "true"}
        )
        yield "dispatch bool as int", facts(
            dispatch={**UPDATE_DISPATCH, "provider_response_received": 1}
        )
        yield "dispatch extra key", facts(dispatch={**UPDATE_DISPATCH, "body": {}})
        yield "dispatch foreign id", facts(
            dispatch={**UPDATE_DISPATCH, "pre_update_backup_id": "../../escape"}
        )
        yield "readback code as text", facts(readback={**rb, "status": "Not A Code"})
        yield "readback missing key", facts(
            readback={k: v for k, v in rb.items() if k != "status"}
        )
        yield "readback codes too long", facts(
            readback={**rb, "mismatch_fields": ["ok"] * 9}
        )
        yield "readback codes nested", facts(
            readback={**rb, "mismatch_fields": [["ok"]]}
        )
        yield "versions nested", facts(
            readback={**rb, "versions": {**rb["versions"], "post_latest": {"x": 1}}}
        )
        yield "versions control", facts(
            readback={**rb, "versions": {**rb["versions"], "plan_latest": "\x1b[2J"}}
        )
        yield "restore need as text", facts(
            readback={**rb, "manual_restore_required": "yes"}
        )
        yield "restore mechanism text", facts(
            readback={**rb, "manual_restore_mechanism": MANUAL_RESTORE_TEXT}
        )

    def test_malformed_records_are_omitted_without_raising(self):
        base = self.written()
        for name, value in self.malformed_records(base):
            with self.subTest(name):
                self.stored(value)
                self.assertIsNone(self.fresh().get(CHILD))

    def test_malformed_options_facts_are_omitted(self):
        base = self.store.record(
            CHILD, "set_addon_options", dispatch=None, readback=OPTIONS_READBACK
        )
        mismatch = OPTIONS_READBACK["options_mismatch"]
        cases = {
            "prepared as text": {"rollback_descriptor_prepared": "true"},
            "stored availability": {"rollback_available": True},
            "row long field": {
                "options_mismatch": {
                    **mismatch,
                    "named": [{"field": "k" * 200, "kind": "shown"}],
                }
            },
            "row value copied": {
                "options_mismatch": {
                    **mismatch,
                    "named": [{"field": "a", "kind": "shown", "value": "v"}],
                }
            },
            "row other kind": {
                "options_mismatch": {
                    **mismatch,
                    "named": [{"field": "a", "kind": "other"}],
                }
            },
            "too many rows": {
                "options_mismatch": {
                    **mismatch,
                    "named": [{"field": "a", "kind": "shown"}] * 17,
                }
            },
            "count as bool": {
                "options_mismatch": {**mismatch, "named_overflow": True}
            },
            "delta bad code": {
                "options_mismatch": {
                    **mismatch,
                    "unnamed_count_delta": {"Bad Code": 1},
                }
            },
            "ambiguous as text": {
                "ambiguous_read_back": {
                    "read_back_matches_sent_body": "no",
                    "read_back_matches_prior_options": True,
                }
            },
        }
        for name, change in cases.items():
            with self.subTest(name):
                readback = {**OPTIONS_READBACK, **change}
                if name == "stored availability":
                    readback.pop("rollback_descriptor_prepared")
                self.stored(rehashed({**base, "readback": readback}))
                self.assertIsNone(self.fresh().get(CHILD))

    def test_unreadable_files_are_omitted(self):
        self.written()
        path = self.store._path(CHILD)
        for name, text in {
            "truncated": path.read_text(encoding="utf-8")[:40],
            "not json": "{",
            "a list": "[]",
            "null": "null",
            "not utf-8": None,
        }.items():
            with self.subTest(name):
                if text is None:
                    path.write_bytes(b"\xff\xfe\x00")
                else:
                    path.write_text(text, encoding="utf-8")
                self.assertIsNone(self.fresh().get(CHILD))

    def test_an_unreadable_record_is_kept_not_replaced(self):
        # A1-03: a later fact never silently overwrites a record that does
        # not read back; the unreadable bytes stay as evidence.
        self.store.record(CHILD, "update_addon", dispatch=UPDATE_DISPATCH)
        path = self.store._path(CHILD)
        for name, corrupt in (
            ("not json", b"{"),
            ("bad hash", json.dumps({**self.fresh_value(), "record_hash": "0" * 64}).encode()),
        ):
            with self.subTest(name):
                path.write_bytes(corrupt)
                with self.assertRaises(ValueError):
                    self.store.record(CHILD, "update_addon", readback=UPDATE_READBACK)
                self.assertEqual(path.read_bytes(), corrupt)
                self.assertIsNone(self.fresh().get(CHILD))

    def fresh_value(self):
        return {
            "model": runtime_module.ADDON_OUTCOME_MODEL,
            "child_id": CHILD,
            "operation": "update_addon",
            "dispatch": UPDATE_DISPATCH,
            "readback": None,
        }

    def test_an_interrupted_write_keeps_the_previous_record(self):
        first = self.written()
        with mock.patch.object(
            runtime_module.os, "replace", side_effect=OSError("synthetic")
        ):
            with self.assertRaises(OSError):
                self.store.record(
                    CHILD,
                    "update_addon",
                    readback={**UPDATE_READBACK, "status": "failed"},
                )
        self.assertEqual(self.fresh().get(CHILD), first)
        self.assertEqual(
            sorted(p.name for p in self.store.root.iterdir()),
            [self.store._path(CHILD).name],
        )

    def test_a_stray_temporary_file_is_not_a_record(self):
        self.store.root.mkdir(parents=True)
        value = rehashed(
            {
                "model": runtime_module.ADDON_OUTCOME_MODEL,
                "child_id": CHILD,
                "operation": "update_addon",
                "dispatch": UPDATE_DISPATCH,
                "readback": None,
            }
        )
        (self.store.root / ".outcome.tmp-1-2-3").write_text(
            json.dumps(value), encoding="utf-8"
        )
        self.assertIsNone(self.fresh().get(CHILD))

    def test_a_shape_the_reader_would_omit_is_never_written(self):
        with self.assertRaises(ValueError):
            self.store.record(
                CHILD,
                "update_addon",
                readback={**UPDATE_READBACK, "manual_restore_required": "yes"},
            )
        self.assertFalse(self.store._path(CHILD).exists())

    def test_every_projection_writes_a_readable_shape(self):
        # The projections bound hostile input; what they return must be
        # exactly what the reader accepts.
        hostile_update = {
            "status": "failed",
            "mismatch_fields": ["Not A Code", "x" * 80] + ["ok_code"] * 9,
            "evidence": {
                "outcome_class": "other_version",
                "read_back": {
                    "plan_installed": "1.0.0",
                    "plan_latest": "\x1b[2J",
                    "post_installed": "9" * 65,
                    "post_latest": {"nested": "value"},
                },
                "pre_update_backup_id": "../../escape",
                "rollback": MANUAL_RESTORE_TEXT,
            },
        }
        hostile_options = {
            "status": "failed",
            "mismatch_fields": ["options_readback_mismatch"],
            "evidence": {
                "outcome_class": "readback_mismatch",
                "mismatch": {
                    "named": [
                        {"path": ["password"], "kind": "withheld",
                         "planned_state": "set", "observed_state": "Bad"},
                        {"path": ["k" * 200], "kind": "shown"},
                        "not-a-row",
                    ] + [{"path": ["a"], "kind": "shown"}] * 20,
                    "named_overflow": "many",
                    "unnamed_count_delta": {"x": True, "y": 2, "Bad": 1},
                },
                "advisory": {"read_back_matches_sent_body": "yes"},
                "rollback_descriptor": {"synthetic": True},
            },
        }
        cases = [
            ("update_addon", runtime_module._addon_update_dispatch_facts(object()),
             runtime_module._addon_update_readback_facts(hostile_update)),
            ("update_addon", runtime_module._addon_dispatch_failure_facts(
                ValueError()), runtime_module._addon_update_readback_facts({})),
            ("set_addon_options",
             runtime_module._addon_options_dispatch_facts(object()),
             runtime_module._addon_options_readback_facts(hostile_options)),
            ("set_addon_options", None,
             runtime_module._addon_options_readback_facts({"evidence": []})),
        ]
        for index, (operation, dispatch, readback) in enumerate(cases):
            with self.subTest(index):
                self.assertTrue(
                    runtime_module.addon_outcome_facts_valid(
                        operation, dispatch, readback
                    ),
                    (dispatch, readback),
                )
                child = f"synthetic-child-{index}"
                written = self.store.record(
                    child, operation, dispatch=dispatch, readback=readback
                )
                self.assertEqual(self.fresh().get(child), written)


class UpdateRestoreNeedTests(unittest.TestCase):
    """A2-R2-02: the mechanism is disclosed apart from an established need."""

    def facts(self, status, outcome_class, *, rollback=True, backup="b-1"):
        evidence = {"outcome_class": outcome_class, "pre_update_backup_id": backup}
        if rollback:
            evidence["rollback"] = MANUAL_RESTORE_TEXT
        return runtime_module._addon_update_readback_facts(
            {"status": status, "mismatch_fields": [], "evidence": evidence}
        )

    def test_need_follows_what_the_read_back_established(self):
        cases = [
            ("verified", "updated", False),
            ("verified", "updated_store_moved", False),
            ("failed", "unchanged", False),
            ("failed", "unchanged_store_moved", False),
            ("failed", "update_not_sent", False),
            ("failed", "other_version", True),
            ("failed", "addon_changed", None),
            ("pending", "unchanged_unconfirmed", None),
            ("pending", None, None),
            ("pending", "other_version", None),
            ("failed", None, None),
        ]
        for status, outcome_class, expected in cases:
            with self.subTest(status=status, outcome_class=outcome_class):
                facts = self.facts(status, outcome_class)
                self.assertIs(facts["manual_restore_required"], expected)
                self.assertEqual(
                    facts["manual_restore_mechanism"],
                    runtime_module.ADDON_UPDATE_RESTORE_MECHANISM,
                )

    def test_no_backup_names_no_mechanism(self):
        facts = self.facts("failed", "unchanged", backup=None)
        self.assertIsNone(facts["manual_restore_mechanism"])
        self.assertIs(facts["manual_restore_required"], False)



class _Adapter:
    def addon_options_rollback_descriptor(self, plan_id):
        return {"synthetic": plan_id}


class PublicOutcomeBindingTests(unittest.TestCase):
    """A1-03: the projection names only the child's own operation's facts."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = mock.Mock(spec=["addon_outcomes", "operational_adapter"])
        self.runtime.addon_outcomes = AddonOutcomeStore(self.temp.name)
        self.runtime.operational_adapter = _Adapter()

    def project(self, capability):
        declaration = {
            "child_id": CHILD,
            "plan_id": "synthetic-plan",
            "capability_id": capability,
        }
        return runtime_module.F3RuntimeIntegration._public_addon_outcome(
            self.runtime, declaration
        )

    def test_the_childs_own_operation_is_projected(self):
        self.runtime.addon_outcomes.record(
            CHILD, "update_addon", dispatch=UPDATE_DISPATCH
        )
        projected = self.project("update_installed_home_assistant_addon")
        self.assertEqual(projected["operation"], "update_addon")
        self.assertEqual(projected["dispatch"], UPDATE_DISPATCH)

    def test_another_operations_facts_are_never_projected(self):
        self.runtime.addon_outcomes.record(
            CHILD, "update_addon", dispatch=UPDATE_DISPATCH
        )
        for capability in (
            "set_installed_home_assistant_addon_options",
            "restart_installed_home_assistant_addon",
            "synthetic_unregistered_capability",
        ):
            with self.subTest(capability=capability):
                self.assertIsNone(self.project(capability))


class RecordFailureNeverReplacesTheResultTests(unittest.TestCase):
    """A1-03: an unrecordable outcome never replaces the gateway's result."""

    def test_a_recorder_failure_keeps_the_dispatch_result(self):
        result = object()

        class Delegate:
            async def dispatch_addon_options(self, slug, *, before_dispatch, **kwargs):
                await before_dispatch()
                return result

        def refuse(operation, **facts):
            raise ValueError("add-on outcome record is unreadable")

        gateway = runtime_module._EvidenceCapturingLifecycleGateway(
            Delegate(), lambda **values: None, lambda event: None,
            lambda: None, outcome_recorder=refuse,
        )

        async def no_hook():
            return None

        import asyncio

        with mock.patch.object(
            runtime_module, "_addon_options_dispatch_facts", return_value={}
        ):
            got = asyncio.run(
                gateway.dispatch_addon_options("synthetic_slug", before_dispatch=no_hook)
            )
        self.assertIs(got, result)


if __name__ == "__main__":
    unittest.main()
