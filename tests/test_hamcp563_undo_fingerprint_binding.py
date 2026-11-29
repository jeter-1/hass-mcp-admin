"""HAMCP-563: a governed undo is planned only over the state it checked.

Both general undo routes read the applied item inside the planning lease and
compare its fingerprint with the verified result, and the plan builder then
reads the item again.  An outside change between the two reads could have
produced an undo plan over a state no one checked.  Each route now passes the
fingerprint it verified into ``_create_configuration_plan``, which refuses
with ``CONFIGURATION_CONFLICT`` when its own read no longer matches.

The two call sites are ``_plan_fresh_rollback`` (a plan of updates only) and
the restore-only branch of ``_create_created_object_rollback`` (the created
object is already gone).  Each is covered for scripts, automations,
``input_boolean`` and ``input_number``.  The legacy single-automation undo
has no verified fingerprint and is unchanged.  The builder refuses this
binding beside the HAMCP-346 storage-helper undo binding (Q11).  All stores
and configuration peers are synthetic.
"""

from __future__ import annotations

import copy
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    F3RuntimeIntegration,
)
from ha_mcp_engineering.governance.resources import (  # noqa: E402
    resource_fingerprint,
)
from tests.hamcp329_298_fixtures import (  # noqa: E402
    CreatedObjectServiceTestCase,
    boolean_config,
    helper_operation,
)
from tests.test_dev14_configuration_plans import (  # noqa: E402
    ConfigurationPlanTestCase,
)
from tests.test_hamcp346_storage_helper_edits import (  # noqa: E402
    StorageHelperServiceTestCase,
    _full,
    _stored,
    _target,
)
from tests.test_f3_runtime_integration import (  # noqa: E402
    _ExactFakeConfigurationGateway,
    _provider_identity,
)

ROLLBACK_MODEL = "f3-governed-rollback-plan-v1"
SCRIPT_ID = "synthetic_undo_script"
AUTOMATION_ID = "synthetic_undo_automation"
FLAG = "input_boolean.synthetic_undo_flag"
LEVEL = "input_number.synthetic_undo_level"


def script_config(alias, entity_id=FLAG):
    return {
        "alias": alias,
        "mode": "single",
        "sequence": [
            {"action": "input_boolean.turn_on", "target": {"entity_id": entity_id}}
        ],
    }


def automation_config(automation_id, alias, entity_id=FLAG):
    return {
        "id": automation_id,
        "alias": alias,
        "description": "",
        "triggers": [
            {"trigger": "state", "entity_id": LEVEL, "to": "5"}
        ],
        "conditions": [],
        "actions": [
            {"action": "input_boolean.turn_on", "target": {"entity_id": entity_id}}
        ],
        "mode": "single",
    }


def level_config(name, maximum=10):
    return {"name": name, "min": 0, "max": maximum, "step": 1, "mode": "box"}


def renamed(config, key):
    changed = copy.deepcopy(config)
    changed[key] = "Synthetic outside edit"
    return changed


# (label, resource_type, helper_type, target_id, before, proposed, name key)
UPDATE_ONLY_CASES = (
    (
        "script",
        "script",
        None,
        SCRIPT_ID,
        {"id": SCRIPT_ID, **script_config("Synthetic undo script")},
        script_config("Synthetic undo script", entity_id="input_boolean.synthetic_other"),
        "alias",
    ),
    (
        "automation",
        "automation",
        None,
        AUTOMATION_ID,
        automation_config(AUTOMATION_ID, "Synthetic undo automation"),
        {
            key: value
            for key, value in automation_config(
                AUTOMATION_ID,
                "Synthetic undo automation",
                entity_id="input_boolean.synthetic_other",
            ).items()
            if key != "id"
        },
        "alias",
    ),
    (
        "input_boolean",
        "helper",
        "input_boolean",
        FLAG,
        {"id": "synthetic_undo_flag", "name": "Synthetic undo flag"},
        {"name": "Synthetic undo flag renamed", "icon": "mdi:flag"},
        "name",
    ),
    (
        "input_number",
        "helper",
        "input_number",
        LEVEL,
        {"id": "synthetic_undo_level", **level_config("Synthetic undo level")},
        level_config("Synthetic undo level", maximum=20),
        "name",
    ),
)


def _writes(gateway):
    return [call for call in gateway.calls if call[0] == "write"]


def _race(test, target_id, change=None):
    """Count the target's reads; run ``change`` just before the second."""

    original = test.service._read_configuration_resource
    reads = []

    async def racing_read(resource_type, resource_id):
        if resource_id == target_id:
            reads.append(resource_type)
            if len(reads) == 2 and change is not None:
                change()
        return await original(resource_type, resource_id)

    patcher = mock.patch.object(
        test.service, "_read_configuration_resource", racing_read
    )
    patcher.start()
    test.addCleanup(patcher.stop)
    return reads


class UpdateOnlyUndoBindingTests(ConfigurationPlanTestCase):
    """``_plan_fresh_rollback``: the source plan only updated."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.runtime = F3RuntimeIntegration(
            service=self.service,
            storage_root=str(self.root / "plans"),
            configuration_gateway=_ExactFakeConfigurationGateway(self.gateway),
            backup_gateway=None,
            lifecycle_gateway=None,
            provider_identity_reader=_provider_identity,
            retention_days=90,
        )
        self.service.f3_runtime = self.runtime
        await self.runtime.recover_once("startup")

    async def applied_update(self, case):
        _label, resource_type, helper_type, target_id, before, proposed, _key = case
        self.gateway.configs[(helper_type or resource_type, target_id)] = (
            copy.deepcopy(before)
        )
        operation = {
            "operation_id": "update_target",
            "resource_type": resource_type,
            "action": "update",
            "target_id": target_id,
            "depends_on": [],
            "proposed_config": copy.deepcopy(proposed),
        }
        if helper_type is not None:
            operation["helper_type"] = helper_type
        created = await self.service.create_configuration_plan(
            title="Synthetic undo binding update",
            description="HAMCP-563 synthetic undo fixture",
            operations=[operation],
        )
        await self.approve(created)
        applied = await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(applied["task_state"], "succeeded_verified", applied)
        return self.service._load(created["plan_id"])

    async def assert_change_between_reads_makes_no_plan(self, case, remove=False):
        label, _resource_type, helper_type, target_id, _before, _proposed, key = case
        resource_type = case[1]
        source = await self.applied_update(case)
        store_key = (helper_type or resource_type, target_id)
        changed = renamed(self.gateway.configs[store_key], key)
        writes = len(_writes(self.gateway))
        plan_ids = self.repository.navigation_plan_ids()
        status = source.rollback.status

        def change():
            if remove:
                del self.gateway.configs[store_key]
            else:
                self.gateway.configs[store_key] = copy.deepcopy(changed)

        reads = _race(self, target_id, change)

        with self.assertRaises(GovernanceError) as raised:
            await self.service.rollback_change(
                source.plan_id, self.service.plan_hash(source)
            )

        self.assertEqual(raised.exception.code, ErrorCode.CONFIGURATION_CONFLICT, label)
        self.assertEqual(raised.exception.details["resource_id"], target_id)
        self.assertTrue(
            raised.exception.details["operation_id"].startswith("rollback_update_target_")
        )
        # The lease read matched; the builder's read is the one that changed.
        self.assertEqual(len(reads), 2, label)
        # No plan, no dispatch, and the source's undo state is unchanged.
        self.assertEqual(self.repository.navigation_plan_ids(), plan_ids)
        self.assertEqual(len(_writes(self.gateway)), writes)
        self.assertEqual(self.service._load(source.plan_id).rollback.status, status)
        # The outside change stays.
        if remove:
            self.assertNotIn(store_key, self.gateway.configs)
        else:
            self.assertEqual(self.gateway.configs[store_key], changed)

    async def assert_unchanged_undo_is_planned(self, case):
        label, resource_type, helper_type, target_id, before, _proposed, _key = case
        source = await self.applied_update(case)
        applied_state = copy.deepcopy(
            self.gateway.configs[(helper_type or resource_type, target_id)]
        )
        writes = len(_writes(self.gateway))
        reads = _race(self, target_id)

        rollback = await self.service.rollback_change(
            source.plan_id, self.service.plan_hash(source)
        )

        self.assertEqual(rollback["status"], "rollback_plan_created", label)
        self.assertEqual(rollback["operations_excluded"], [])
        self.assertEqual(len(reads), 2, label)
        reverse = self.service._load(rollback["rollback_plan_id"])
        (operation,) = reverse.operations
        self.assertEqual(operation.target_id, target_id)
        self.assertEqual(operation.current_config, applied_state)
        expected = (
            {k: v for k, v in before.items() if k != "id"}
            if resource_type == "helper"
            else before
        )
        self.assertEqual(operation.proposed_config, expected)
        self.assertEqual(len(_writes(self.gateway)), writes)
        return reverse

    async def test_an_edit_between_the_reads_makes_no_plan(self):
        for case in UPDATE_ONLY_CASES:
            with self.subTest(case[0]):
                await self.assert_change_between_reads_makes_no_plan(case)

    async def test_a_removal_between_the_reads_makes_no_plan(self):
        for case in UPDATE_ONLY_CASES:
            with self.subTest(case[0]):
                await self.assert_change_between_reads_makes_no_plan(case, remove=True)

    async def test_an_unchanged_undo_is_planned(self):
        for case in UPDATE_ONLY_CASES:
            with self.subTest(case[0]):
                await self.assert_unchanged_undo_is_planned(case)

    async def test_an_unchanged_undo_applies_and_restores(self):
        case = UPDATE_ONLY_CASES[3]
        reverse = await self.assert_unchanged_undo_is_planned(case)
        reverse_hash = self.service.plan_hash(reverse)
        await self.approve({"plan_id": reverse.plan_id, "plan_hash": reverse_hash})

        applied = await self.service.apply(reverse.plan_id, reverse_hash)

        self.assertEqual(applied["task_state"], "succeeded_verified", applied)
        self.assertEqual(self.gateway.configs[("input_number", LEVEL)], case[4])

    # -- the builder's own refusals ------------------------------------
    def builder_operations(self):
        return [
            {
                "operation_id": "rollback_synthetic",
                "resource_type": "helper",
                "helper_type": "input_boolean",
                "action": "update",
                "target_id": FLAG,
                "depends_on": [],
                "proposed_config": {"name": "Synthetic undo flag"},
            }
        ]

    async def assert_builder_refuses(
        self, fingerprints, caller_context=None, **contexts
    ):
        self.gateway.configs[("input_boolean", FLAG)] = {
            "id": "synthetic_undo_flag",
            "name": "Synthetic undo flag renamed",
        }
        reads = len(self.gateway.calls)
        plan_ids = self.repository.navigation_plan_ids()
        with self.assertRaises(GovernanceError) as raised:
            await self.service._create_configuration_plan(
                title="Synthetic builder refusal",
                description="HAMCP-563 synthetic builder refusal",
                operations=self.builder_operations(),
                caller_context=(
                    {"rollback_model": ROLLBACK_MODEL}
                    if caller_context is None
                    else caller_context
                ),
                _rollback_restore_fingerprints=fingerprints,
                **contexts,
            )
        self.assertEqual(
            raised.exception.code, ErrorCode.CONFIGURATION_VALIDATION_FAILED
        )
        # Refused before any provider read, and nothing is stored.
        self.assertEqual(len(self.gateway.calls), reads)
        self.assertEqual(self.repository.navigation_plan_ids(), plan_ids)

    async def test_the_builder_refuses_a_malformed_fingerprint_map(self):
        for label, fingerprints in (
            ("not a mapping", [("rollback_synthetic", "f" * 64)]),
            ("empty", {}),
            ("not a string", {"rollback_synthetic": 7}),
            ("a key that is not a string", {7: "f" * 64}),
            ("another operation", {"rollback_other": "f" * 64}),
            (
                "an extra operation",
                {"rollback_synthetic": "f" * 64, "rollback_other": "f" * 64},
            ),
        ):
            with self.subTest(label):
                await self.assert_builder_refuses(fingerprints)

    async def test_the_builder_takes_fingerprints_only_for_a_rollback_plan(self):
        for label, caller_context in (
            ("no context", {}),
            ("another model", {"rollback_model": "synthetic-other-model"}),
            ("not a mapping", ["rollback_model"]),
        ):
            with self.subTest(label):
                await self.assert_builder_refuses(
                    {"rollback_synthetic": "f" * 64}, caller_context
                )

    async def test_the_builder_takes_fingerprints_without_a_delete_context(self):
        # A delete plan's current state is its prepared pre-image, never a
        # read, so a general undo's binding cannot join it.  The context's
        # own admission is stubbed to reach this check; the stand-in has no
        # children, so any later use of it would not be a refusal.
        with mock.patch.object(self.service, "_delete_context_core"):
            await self.assert_builder_refuses(
                {"rollback_synthetic": "f" * 64},
                _configuration_delete_context=object(),
                _before_persist=lambda: None,
            )


class RestoreOnlyUndoBindingTests(CreatedObjectServiceTestCase):
    """``_create_created_object_rollback``, restore-only branch: the source
    plan also created a helper, which is already gone."""

    NEW_FLAG = "Synthetic new flag"

    def existing(self, label):
        if label == "script":
            self.config_rest.add("script", SCRIPT_ID, script_config("Synthetic undo script"))
            return (
                {
                    "operation_id": "update_existing",
                    "resource_type": "script",
                    "action": "update",
                    "target_id": SCRIPT_ID,
                    "proposed_config": script_config(
                        "Synthetic undo script", entity_id="input_boolean.synthetic_other"
                    ),
                },
                SCRIPT_ID,
                lambda: self.config_rest.configs["script"],
                SCRIPT_ID,
                "alias",
            )
        if label == "automation":
            self.config_rest.add(
                "automation",
                AUTOMATION_ID,
                automation_config(AUTOMATION_ID, "Synthetic undo automation"),
            )
            return (
                {
                    "operation_id": "update_existing",
                    "resource_type": "automation",
                    "action": "update",
                    "target_id": AUTOMATION_ID,
                    "proposed_config": automation_config(
                        AUTOMATION_ID,
                        "Synthetic undo automation",
                        entity_id="input_boolean.synthetic_other",
                    ),
                },
                AUTOMATION_ID,
                lambda: self.config_rest.configs["automation"],
                AUTOMATION_ID,
                "alias",
            )
        if label == "input_boolean":
            existing = boolean_config("Synthetic existing flag")
            changed = {"name": "Synthetic existing flag", "icon": "mdi:flag"}
        else:
            existing = level_config("Synthetic existing level")
            changed = level_config("Synthetic existing level", maximum=40)
        object_id = existing["name"].lower().replace(" ", "_")
        self.ws.add_helper(label, existing)
        update = helper_operation(
            label, changed, operation_id="update_existing", action="update"
        )
        update["target_id"] = f"{label}.{object_id}"
        return (
            update,
            update["target_id"],
            lambda: self.ws.helpers[label],
            object_id,
            "name",
        )

    async def restore_only_source(self, label):
        update, target_id, store, store_id, key = self.existing(label)
        created = await self.applied(
            await self.configuration_plan(
                helper_operation("input_boolean", boolean_config(self.NEW_FLAG)),
                {**update, "depends_on": ["create_helper"]},
            )
        )
        # The created helper is gone, so only the restore leg remains.
        self.remove_helper("input_boolean", "synthetic_new_flag")
        return created, target_id, store, store_id, key

    async def assert_change_between_reads_makes_no_plan(self, label, remove=False):
        created, target_id, store, store_id, key = await self.restore_only_source(label)
        changed = renamed(store()[store_id], key)
        mark = self.mark()
        plan_ids = self.repository.navigation_plan_ids()
        status = self.service._load(created["plan_id"]).rollback.status

        def change():
            if remove:
                del store()[store_id]
            else:
                store()[store_id] = copy.deepcopy(changed)

        reads = _race(self, target_id, change)

        error = await self.refused(created["plan_id"])

        self.assertEqual(error.code, ErrorCode.CONFIGURATION_CONFLICT, label)
        self.assertEqual(error.details["resource_id"], target_id)
        self.assertTrue(
            error.details["operation_id"].startswith("rollback_update_existing_")
        )
        self.assertEqual(len(reads), 2, label)
        self.assertEqual(self.repository.navigation_plan_ids(), plan_ids)
        self.assertEqual(self.writes_since(mark), [])
        self.assertEqual(self.service_calls(), [])
        self.assertEqual(
            self.service._load(created["plan_id"]).rollback.status, status
        )
        if remove:
            self.assertNotIn(store_id, store())
        else:
            self.assertEqual(store()[store_id], changed)

    async def test_an_edit_between_the_reads_makes_no_plan(self):
        for label in ("script", "automation", "input_boolean", "input_number"):
            with self.subTest(label):
                await self.assert_change_between_reads_makes_no_plan(label)

    async def test_a_removal_between_the_reads_makes_no_plan(self):
        for label in ("script", "automation", "input_boolean", "input_number"):
            with self.subTest(label):
                await self.assert_change_between_reads_makes_no_plan(label, remove=True)

    async def test_an_unchanged_undo_is_planned_and_applies(self):
        for label in ("script", "automation", "input_boolean", "input_number"):
            with self.subTest(label):
                created, target_id, store, store_id, _key = (
                    await self.restore_only_source(label)
                )
                source = self.service._load(created["plan_id"])
                captured = source.operations[1].current_config
                applied_state = copy.deepcopy(store()[store_id])
                mark = self.mark()
                reads = _race(self, target_id)

                rollback = await self.service.rollback_change(created["plan_id"])

                self.assertEqual(
                    rollback["status"], "rollback_partial_plan_created", rollback
                )
                self.assertEqual(rollback["operations_to_delete"], [])
                self.assertEqual(len(reads), 2, label)
                (restore,) = self.operations(rollback["rollback_plan_id"])
                self.assertEqual(restore.action, "update")
                self.assertEqual(restore.target_id, target_id)
                self.assertEqual(
                    resource_fingerprint(
                        self.service._resolved_resource_type(
                            restore.resource_type, restore.helper_type
                        ),
                        restore.current_config,
                    ),
                    resource_fingerprint(
                        self.service._resolved_resource_type(
                            restore.resource_type, restore.helper_type
                        ),
                        applied_state,
                    ),
                )
                self.assertEqual(self.writes_since(mark), [])

                result = await self.apply_rollback(rollback)

                self.assertEqual(result["task_state"], "succeeded_verified", result)
                restored = store()[store_id]
                self.assertEqual(
                    {k: v for k, v in restored.items() if k != "id"},
                    {k: v for k, v in captured.items() if k != "id"},
                )


class StorageHelperUndoExclusionTests(StorageHelperServiceTestCase):
    """Q11: the general undo binding never joins a storage-helper undo's."""

    async def test_both_undo_bindings_together_are_refused_before_any_read(self):
        self.store("timer")
        current = await self.service._read_configuration_resource(
            "timer", _target("timer")
        )
        fingerprint = resource_fingerprint("timer", current)
        self.forget()
        # Each binding is well formed on its own: one storage-helper update
        # restoring its captured item, a rollback-model caller and a map
        # keyed by the plan's one operation.  Only the pairing is refused.
        with self.assertRaises(GovernanceError) as raised:
            await self.service._create_configuration_plan(
                title="Synthetic helper settings undo",
                description="HAMCP-563 synthetic exclusion fixture",
                operations=[self.operation("timer", _full("timer"))],
                caller_context={"rollback_model": ROLLBACK_MODEL},
                _rollback_restore_fingerprints={"update_helper": fingerprint},
                _storage_helper_restore=_stored("timer"),
                _storage_helper_restore_fingerprint=fingerprint,
                _before_persist=lambda: None,
            )

        self.assertEqual(
            ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
        )
        # Refused before any read or lease, and nothing is stored.
        self.assertEqual([], self.ws.commands)
        self.assertEqual([], self.rest.requests)
        self.assertEqual([], self.core.planning_leases)
        self.assertEqual([], self.repository.list())


if __name__ == "__main__":
    unittest.main()
