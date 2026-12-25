"""HAMCP-681: ``get_scene_config`` returns every key, labels its source, looks
a YAML scene up when Core has none, and hashes a stored body (plan D6).

Release 2.17.0 row B5. Core's stored read (``GET
/api/config/scene/config/<id>``, admin only, ``scenes.yaml``) is unchanged.
On its 404 (no stored scene of the id) or 401 (the token is not an
administrator's) only, the id is looked up in configuration.yaml's
``scene:`` items, includes and packages, through the reviewed native
reader ``search.config_files.read_native_yaml_path`` on the existing
read-only mount. Every test also runs inside the tool's Core lease
(HAMCP-689).

Synthetic values only; nothing is contacted.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_helper_list import yaml_result  # noqa: E402
from tests.test_hamcp591_native_lists import BUDGET, ID_SECRET, SECRET, Base  # noqa: E402
from tests.test_hamcp676_core_lease_sends import LeaseGuard  # noqa: E402
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.clients.rest import ExpectedHttpStatus  # noqa: E402
from ha_mcp_engineering.errors import AuthorizationError, ErrorCode, GovernanceError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, projections, service  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402

SCENE_ID = "1700000000001"
ROUTE = f"/config/scene/config/{SCENE_ID}"
SETTING_NEEDLE = "synthetic-setting-needle"


def yaml_scene(scene_id=SCENE_ID, name="Synthetic YAML scene", **extra):
    return {"id": scene_id, "name": name,
            "entities": {"light.synthetic_b": {"state": "on"}, "light.synthetic_a": "off"}, **extra}


def native(result):
    # A ``read_native_yaml_path`` success outcome of ``result``.
    return {"success": True, "data": config_files.native_yaml_envelope(result, "scene", ())}


def canonical_hash(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


class SceneBase(LeaseGuard, Base):
    TOOL = "get_scene_config"

    def setUp(self):
        super().setUp()
        self.body = {
            "id": SCENE_ID, "name": "Synthetic scene", "icon": "mdi:sofa",
            "entities": {"light.synthetic_b": {"state": "on", "brightness": 120},
                         "light.synthetic_a": {"state": "off"}},
            "metadata": {"light.synthetic_a": {"entity_only": True}},
        }
        self.values[ROUTE] = dict(self.body)
        self.scene_yaml = yaml_result()
        self.yaml_reads: list = []
        self.yaml_bases: list = []

    def raw_yaml(self, *, yaml_path, known_secrets, **_reader):
        # The mount's raw path read, under the real native reader.
        self.yaml_reads.append((yaml_path, known_secrets))
        self.yaml_bases.append(_reader.get("bases"))
        if isinstance(self.scene_yaml, BaseException):
            raise self.scene_yaml
        return self.scene_yaml

    async def yaml_reader(self, yaml_path, known_secrets):
        # The real ``read_native_yaml_path`` over ``raw_yaml``.
        with patch.object(config_files, "read_yaml_path", self.raw_yaml):
            return await config_files.read_native_yaml_path(yaml_path, known_secrets, config_files.DEFAULT_BASES,
                                                            time.monotonic)

    async def run_read(self, config_id=SCENE_ID, *, reader=True):
        request = contracts.validate_list_arguments({"config_id": config_id}, contracts.SCENE_CONFIG)
        return await service.get_scene_config(request, session_factory=self.factory,
                                              known_secrets=(SECRET, ID_SECRET), budget=BUDGET,
                                              yaml_reader=self.yaml_reader if reader else None)

    async def refused(self, reason, code=None):
        with self.assertRaises(GovernanceError) as error:
            await self.run_read()
        self.assertRefused(reason, error)
        if code is not None:
            self.assertEqual(error.exception.code, code)

    def source(self, reply, name):
        [record] = [record for record in reply["sources"] if record["source"] == name]
        return record


class StoredTests(SceneBase):
    async def test_a_stored_scene_is_labelled_stored_and_hashed_by_the_automation_rule(self):
        reply = await self.run_read()
        self.assertEqual((reply["schema"], reply["completeness"], reply["source"]),
                         ("scene-config-v2", "complete", "stored"))
        self.assertEqual(reply["config_hash"], canonical_hash(self.body))
        self.assertEqual(reply["config_hash"], compatibility._automation_config_hash(self.body, "stored")[0])
        self.assertIsNone(reply["config_hash_unavailable_reason"])
        self.assertEqual(reply["other_keys"], {})
        # The stored read only: no mount read.
        self.assertEqual((self.calls, self.yaml_reads), ([("rest", "GET", ROUTE)], []))

    async def test_every_other_key_of_the_body_is_returned(self):
        self.values[ROUTE]["synthetic_extra"] = {"nested": [1, "two"]}
        self.values[ROUTE]["another_key"] = True
        reply = await self.run_read()
        self.assertEqual(reply["other_keys"], {"another_key": True, "synthetic_extra": {"nested": [1, "two"]}})
        self.assertEqual(list(reply["other_keys"]), ["another_key", "synthetic_extra"])
        self.assertEqual((reply["completeness"], reply["invalid_fields"]), ("complete", []))
        # The hash covers the whole body, other keys included.
        self.assertEqual(reply["config_hash"], canonical_hash(self.values[ROUTE]))

    async def test_a_secret_in_another_key_is_redacted_and_the_hash_withheld(self):
        self.values[ROUTE]["synthetic_extra"] = {"note": SECRET}
        reply = await self.run_read()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertEqual((reply["config_hash"], reply["config_hash_unavailable_reason"]), (None, "redacted"))

    async def test_a_secret_in_an_entity_withholds_the_hash(self):
        self.values[ROUTE]["entities"]["light.synthetic_a"] = {"state": "on", "note": SECRET}
        reply = await self.run_read()
        self.assertEqual((reply["config_hash"], reply["config_hash_unavailable_reason"]), (None, "redacted"))

    async def test_a_secret_in_a_field_not_returned_withholds_the_hash(self):
        # Codex R1-02: the projection drops a malformed entity entry and
        # withholds a name, icon or metadata of the wrong kind before its
        # sanitizer runs; the hash covers the whole body, so a secret there
        # withholds it, with a closed reason.
        url = "https://synthetic-url-user:inline-url-password-needle@example.invalid/"
        cases = (("icon", {"password": "1234"}), ("name", [SECRET]), ("name", {"token": "synthetic-1234"}),
                 ("metadata", f"synthetic note {SECRET}"), ("metadata", [url]),
                 ("entities", {"synthetic not an entity": {"note": SECRET}}),
                 ("entities", {"Synthetic.Bad": {"password": "1234"}}),
                 ("entities", {"synthetic_bad": url}))
        for key, value in cases:
            with self.subTest(key=key, value=value):
                body = json.loads(json.dumps(self.body))
                if key == "entities":
                    body["entities"].update(value)
                else:
                    body[key] = value
                self.values[ROUTE] = body
                reply = await self.run_read()
                self.assertEqual((reply["config_hash"], reply["config_hash_unavailable_reason"]), (None, "redacted"))
                self.assertEqual(reply["redaction"]["redacted_field_count"], 0)
                text = json.dumps(reply)
                for needle in (SECRET, "inline-url-password-needle", "synthetic-url-user"):
                    self.assertNotIn(needle, text)
                # The configured upstream secret paths alone would hash it.
                self.assertIsNotNone(compatibility.stored_config_hash(body)[0])

    async def test_a_safe_body_with_fields_not_returned_is_still_hashed(self):
        # The safe-body control: a dropped entity entry and a withheld icon
        # without a secret keep the canonical hash of the whole body.
        body = json.loads(json.dumps(self.body))
        body["icon"] = {"synthetic": "plain"}
        body["entities"]["synthetic not an entity"] = {"state": "on"}
        self.values[ROUTE] = body
        reply = await self.run_read()
        self.assertEqual((reply["config_hash"], reply["config_hash_unavailable_reason"]),
                         (canonical_hash(body), None))
        self.assertEqual(reply["invalid_fields"], ["icon"])

    def test_a_body_the_sanitizer_cannot_check_is_not_hashed(self):
        class Failed:
            failed_closed, redacted_field_count, value = True, 0, None
        with patch.object(service, "sanitize_untrusted_data", return_value=Failed()):
            self.assertEqual(service._scene_hash_withheld(dict(self.body), (SECRET,)), "unhashable")
        with patch.object(service, "sanitize_untrusted_data", side_effect=RecursionError):
            self.assertEqual(service._scene_hash_withheld(dict(self.body), (SECRET,)), "unhashable")
        self.assertIsNone(service._scene_hash_withheld(dict(self.body), (SECRET,)))

    async def test_an_unhashable_body_has_a_closed_reason(self):
        with patch.object(service, "stored_config_hash", return_value=(None, "unhashable")):
            reply = await self.run_read()
        self.assertEqual((reply["config_hash"], reply["config_hash_unavailable_reason"]), (None, "unhashable"))

    async def test_another_core_failure_refuses_without_a_mount_read(self):
        for failure in (HomeAssistantApiError("synthetic"), RuntimeError("synthetic"), ExpectedHttpStatus(400)):
            with self.subTest(failure=type(failure).__name__):
                self.values[ROUTE] = failure
                await self.refused("sources_unavailable")
        self.assertEqual(self.yaml_reads, [])

    async def test_a_reply_for_another_id_refuses_without_a_mount_read(self):
        self.values[ROUTE]["id"] = "1700000000002"
        await self.refused("sources_unavailable")
        self.assertEqual(self.yaml_reads, [])

    async def test_with_no_reader_a_404_and_a_401_still_refuse(self):
        for status in (404, 401):
            with self.subTest(status=status):
                self.values[ROUTE] = ExpectedHttpStatus(status)
                with self.assertRaises(GovernanceError) as error:
                    await self.run_read(reader=False)
                self.assertRefused("sources_unavailable", error)


class StoredReadStatusTests(SceneBase):
    """The core read classifies Core's 404 and 401."""

    async def read(self):
        session = self.factory(("scene_config",))
        return await session.scene_config(SCENE_ID)

    async def test_core_404_is_not_found_and_401_is_permission_failure(self):
        for status, reason in ((404, "not_found"), (401, "permission_failure")):
            with self.subTest(status=status):
                self.values[ROUTE] = ExpectedHttpStatus(status)
                found = await self.read()
                self.assertEqual((found.status, found.reason), (core.UNAVAILABLE, reason))

    async def test_only_those_two_statuses_are_expected(self):
        seen = {}

        class Recording:
            async def request(inner, method, path, **kwargs):
                seen.update(kwargs)
                return ExpectedHttpStatus(404)

        self.rest = Recording()
        await self.read()
        self.assertEqual(seen, {"expected_statuses": frozenset({401, 404})})


class YamlLookupTests(SceneBase):
    def setUp(self):
        super().setUp()
        self.values[ROUTE] = ExpectedHttpStatus(404)

    async def test_a_404_finds_a_yaml_scene_and_labels_its_source(self):
        self.scene_yaml = yaml_result([yaml_scene("1700000000009"), yaml_scene(icon="mdi:sun")])
        reply = await self.run_read()
        self.assertEqual((reply["source"], reply["completeness"], reply["name"], reply["icon"]),
                         ("configuration_files", "complete", "Synthetic YAML scene", "mdi:sun"))
        self.assertEqual(reply["entities"], {"light.synthetic_a": "off", "light.synthetic_b": {"state": "on"}})
        self.assertEqual((reply["config_hash"], reply["config_hash_unavailable_reason"]),
                         (None, "configuration_files"))
        self.assertEqual(self.yaml_reads, [("scene", (SECRET, ID_SECRET))])
        self.assertEqual(self.calls, [("rest", "GET", ROUTE)])
        stored, files = reply["sources"]
        self.assertEqual((stored["source"], stored["status"], stored["reason"]),
                         ("scene_config", core.UNAVAILABLE, "not_found"))
        self.assertEqual((files["source"], files["status"], files["reason"], files["observed"]),
                         ("configuration_files", core.COMPLETE, None, 1))

    async def test_a_single_mapping_value_and_a_numeric_id_match(self):
        self.scene_yaml = yaml_result(yaml_scene(int(SCENE_ID)))
        reply = await self.run_read()
        self.assertEqual((reply["source"], reply["config_id"]), ("configuration_files", SCENE_ID))

    async def test_an_id_is_matched_as_core_reads_it(self):
        cases = ((int(SCENE_ID), True), (SCENE_ID, True), (f" {SCENE_ID}", False), (None, False),
                 ([SCENE_ID], False), ({"id": SCENE_ID}, False))
        for value, matches in cases:
            with self.subTest(value=value):
                found, _ = projections.project_yaml_scenes(native(yaml_result([yaml_scene(value)])), SCENE_ID)
                self.assertEqual(len(found), int(matches))
        self.assertEqual(projections._yaml_scene_id(True), "True")
        self.assertEqual(projections._yaml_scene_id(1.5), "1.5")

    async def test_homeassistant_platform_items_list_their_scenes_under_states(self):
        self.scene_yaml = yaml_result([
            {"platform": "homeassistant", "states": [yaml_scene("1700000000009"), yaml_scene(name="Platform")]},
        ])
        reply = await self.run_read()
        self.assertEqual(reply["name"], "Platform")
        self.scene_yaml = yaml_result([{"platform": "homeassistant", "states": yaml_scene(name="One")}])
        self.assertEqual((await self.run_read())["name"], "One")

    async def test_another_platforms_item_is_not_a_yaml_scene(self):
        self.scene_yaml = yaml_result([{"platform": "synthetic_platform", "states": [yaml_scene()]},
                                       {"platform": "synthetic_platform", **yaml_scene()}, "not a scene", 7])
        await self.refused("not_found", ErrorCode.RESOURCE_NOT_FOUND)

    async def test_a_404_with_no_yaml_scene_is_not_found(self):
        for value in (None, [yaml_scene("1700000000009")], []):
            with self.subTest(value=value):
                self.scene_yaml = yaml_result(value)
                await self.refused("not_found", ErrorCode.RESOURCE_NOT_FOUND)

    async def test_two_yaml_scenes_of_the_id_are_refused_never_guessed(self):
        self.scene_yaml = yaml_result([yaml_scene(name="First"),
                                       {"platform": "homeassistant", "states": [yaml_scene(name="Second")]}])
        await self.refused("sources_unavailable")

    async def test_an_incomplete_read_with_no_match_is_not_not_found(self):
        for kwargs in ({"not_read": ("outside_mount",)}, {"not_read": ("unreadable",)},
                       {"limitations": ("synthetic_limitation",)}):
            with self.subTest(kwargs=kwargs):
                self.scene_yaml = yaml_result([], **kwargs)
                await self.refused("sources_unavailable")

    async def test_a_package_shape_note_alone_is_a_complete_read(self):
        self.scene_yaml = yaml_result([], limitations=("package_merge_shape_inferred",))
        await self.refused("not_found")

    async def test_a_match_in_an_incomplete_read_is_partial(self):
        self.scene_yaml = yaml_result([yaml_scene()], not_read=("outside_mount",))
        reply = await self.run_read()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial", ["configuration_files_partial"]))
        self.assertEqual(self.source(reply, "configuration_files")["status"], core.PARTIAL)

    async def unavailable_reason(self):
        # The configuration_files record of a refused lookup.
        records = []
        original = service._yaml_scene

        async def spy(*args):
            try:
                return await original(*args)
            finally:
                records.extend(args[3].sources)
        with patch.object(service, "_yaml_scene", spy):
            await self.refused("sources_unavailable")
        [files] = [record for record in records if record["source"] == "configuration_files"]
        self.assertEqual(files["status"], core.UNAVAILABLE)
        return files["reason"]

    async def test_an_unreadable_configuration_refuses_with_the_readers_code_recorded(self):
        # The source reason is the native reader's closed failure code.
        cases = ((yaml_result(outcome="source_failed", cause="mount_unavailable", found=False), "yaml_file_not_found"),
                 (yaml_result(outcome="source_failed", cause="parse_error", found=False), "yaml_parse_error"),
                 (yaml_result(outcome="source_failed", cause="deadline", found=False), "yaml_read_failed"),
                 (yaml_result([yaml_scene()], sanitization_failed=True), "yaml_read_failed"),
                 (RuntimeError("synthetic"), "read_failed"),
                 ("not a result", "read_failed"))
        for result, reason in cases:
            with self.subTest(reason=reason, result=result):
                self.scene_yaml = result
                self.assertEqual(await self.unavailable_reason(), reason)

    async def test_active_read_has_a_reply_deadline(self):
        # Codex R1-01: a scene read still running when YAML_PHASE_SECONDS
        # ends is abandoned and the read refuses, closed; its late result,
        # carrying a canary, never reaches the refusal. A fast read still finds.
        # Codex r2 asked for the 401 case too. Cursor r1 C1-01: an unfinished
        # read never says the files hold no scene, so a 401 is also
        # sources_unavailable, never admin_required.
        for status, refusal in ((404, "sources_unavailable"), (401, "sources_unavailable")):
            with self.subTest(status=status):
                await self.blocked_read(status, refusal)

    async def blocked_read(self, status, refusal):
        self.values[ROUTE] = ExpectedHttpStatus(status)
        self.yaml_reads = []
        self.scene_yaml = yaml_result()
        canary = "synthetic-late-scene-canary"
        release, finished = threading.Event(), threading.Event()
        raw = self.raw_yaml

        def stalled(**reader):
            raw(**reader)
            try:
                release.wait(5.0)
                return yaml_result([yaml_scene(name=canary)])
            finally:
                finished.set()
        self.raw_yaml = stalled
        records = []
        original = service._yaml_scene

        async def spy(*args):
            try:
                return await original(*args)
            finally:
                records.extend(args[3].sources)
        # HAMCP-784c: no elapsed bound. The scene read's phase clock is
        # stopped, so its wait is armed with the whole phase, exactly; and the
        # refusal arrives while the stalled reader is still blocked (it is
        # released only afterwards), so the read did not wait for it.
        waits = []

        class Recorded:
            def __getattr__(self, name):
                return getattr(asyncio, name)

            async def wait(self, tasks, *, timeout=None, **options):
                waits.append(timeout)
                return await asyncio.wait(tasks, timeout=timeout, **options)

        class Stopped:
            def __getattr__(self, name):
                return getattr(time, name)

            def monotonic(self):
                return 100.0
        try:
            with patch.object(contracts, "YAML_PHASE_SECONDS", 0.3), patch.object(service, "_yaml_scene", spy), \
                    patch.object(service, "asyncio", Recorded()), patch.object(service, "time", Stopped()):
                with self.assertRaises(GovernanceError) as error:
                    await self.run_read()
                replied_while_blocked = not finished.is_set()
        finally:
            release.set()
            self.raw_yaml = raw
        self.assertTrue(replied_while_blocked)
        self.assertEqual(waits, [0.3])
        self.assertRefused(refusal, error)
        [files] = [record for record in records if record["source"] == "configuration_files"]
        self.assertEqual((files["status"], files["reason"]), (core.UNAVAILABLE, "yaml_phase_deadline"))
        self.assertEqual(self.yaml_reads, [("scene", (SECRET, ID_SECRET))])
        # The abandoned read completes late; its result is still discarded.
        self.assertTrue(await asyncio.to_thread(finished.wait, 5.0))
        await asyncio.sleep(0)
        for text in (str(error.exception), repr(getattr(error.exception, "details", None)), json.dumps(records)):
            self.assertNotIn(canary, text)
        self.scene_yaml = yaml_result([yaml_scene()])
        reply = await self.run_read()
        self.assertEqual((reply["source"], reply["name"]), ("configuration_files", "Synthetic YAML scene"))
        self.assertEqual("stored_config_admin_required" in reply["partial_reasons"], status == 401)

    async def test_a_malformed_reader_outcome_is_unavailable(self):
        envelope = {"found": True, "value": [yaml_scene()], "not_read": [], "limitations": []}
        for outcome in ({"success": False, "error_code": "synthetic_unknown"}, {"success": "true", "data": envelope},
                        {"success": True, "data": [envelope]}, {"success": True, "data": {**envelope, "not_read": None}},
                        {"success": True, "data": {**envelope, "limitations": ()}},
                        {"success": True, "data": {**envelope, "not_read": [7]}}, [], None):
            for reply in ((outcome, "read", 1), (outcome, "read")):
                with self.subTest(outcome=outcome, reply=len(reply)):
                    async def reader(yaml_path, known_secrets, reply=reply):
                        return reply
                    self.yaml_reader = reader
                    self.assertEqual(await self.unavailable_reason(), "read_failed")

    async def test_a_well_formed_reader_outcome_is_found(self):
        envelope = {"found": True, "value": [yaml_scene()], "not_read": [], "limitations": []}

        async def reader(yaml_path, known_secrets):
            return {"success": True, "data": envelope}, "read", 1
        self.yaml_reader = reader
        reply = await self.run_read()
        self.assertEqual((reply["source"], reply["completeness"]), ("configuration_files", "complete"))

    async def test_a_value_the_reader_did_not_find_is_not_a_scene(self):
        # The shipped reader returns no value when nothing was found; a
        # reader outside that contract still finds no scene (mutant M38).
        envelope = {"found": False, "value": [yaml_scene()], "not_read": [], "limitations": []}

        async def reader(yaml_path, known_secrets):
            return {"success": True, "data": envelope}, "read", 1
        self.yaml_reader = reader
        await self.refused("not_found")

    async def test_a_yaml_scene_core_would_not_load_is_refused(self):
        for bad in (yaml_scene(entities=["light.synthetic_a"]), yaml_scene(entities=None)):
            with self.subTest(bad=bad):
                self.scene_yaml = yaml_result([bad])
                await self.refused("sources_unavailable")

    async def test_a_drifted_field_of_a_yaml_scene_is_named(self):
        self.scene_yaml = yaml_result([yaml_scene(icon=5, synthetic_extra=SETTING_NEEDLE)])
        reply = await self.run_read()
        self.assertEqual((reply["invalid_fields"], reply["icon"]), (["icon"], None))
        self.assertIn("field_drift", reply["partial_reasons"])
        self.assertEqual(reply["other_keys"], {"synthetic_extra": SETTING_NEEDLE})

    async def test_a_yaml_key_that_is_not_text_is_drift_not_another_key(self):
        # YAML allows a number or a boolean as a key; Core's scene keys are text.
        scene = yaml_scene(synthetic_extra=True)
        scene[7] = SETTING_NEEDLE
        self.scene_yaml = yaml_result([scene])
        reply = await self.run_read()
        self.assertIn("field_drift", reply["partial_reasons"])
        self.assertEqual(reply["other_keys"], {"synthetic_extra": True})
        self.assertNotIn(SETTING_NEEDLE, repr(reply))

    async def test_a_string_the_configuration_read_redacted_is_withheld_whole(self):
        self.scene_yaml = yaml_result([yaml_scene(entities={
            "light.synthetic_a": {"state": "on", "note": "[REDACTED:credential]"},
            "light.synthetic_b": {"state": "on", "note": "x [REDACTED:secret_path] y [REDACTED:credential]"}})])
        reply = await self.run_read()
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertEqual(reply["redaction"]["redacted_field_count"], 2)
        self.assertEqual(reply["redaction"]["categories"], ["redaction_marker_collision"])
        self.assertEqual({entity: config["note"] for entity, config in reply["entities"].items()},
                         dict.fromkeys(("light.synthetic_a", "light.synthetic_b"),
                                       "[REDACTED:redaction_marker_collision]"))

    async def test_a_secret_in_a_yaml_scene_is_redacted(self):
        self.scene_yaml = yaml_result([yaml_scene(metadata={"light.synthetic_a": {"note": SECRET}})])
        reply = await self.run_read()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])


class AdminTests(SceneBase):
    """Core allows the stored read to an administrator only."""

    def setUp(self):
        super().setUp()
        self.values[ROUTE] = ExpectedHttpStatus(401)

    async def test_a_refused_token_with_no_yaml_scene_is_admin_required(self):
        for value in (None, [yaml_scene("1700000000009")]):
            with self.subTest(value=value):
                self.scene_yaml = yaml_result(value)
                await self.refused("admin_required", ErrorCode.UNSUPPORTED_OPERATION)
        self.assertEqual(len(self.yaml_reads), 2)

    async def test_a_websocket_style_authorization_error_is_the_same(self):
        self.values[ROUTE] = AuthorizationError("synthetic")
        await self.refused("admin_required")
        self.scene_yaml = yaml_result([yaml_scene()])
        reply = await self.run_read()
        self.assertIn("stored_config_admin_required", reply["partial_reasons"])

    async def test_a_yaml_scene_found_with_a_refused_token_is_partial(self):
        self.scene_yaml = yaml_result([yaml_scene()])
        reply = await self.run_read()
        self.assertEqual((reply["source"], reply["completeness"], reply["partial_reasons"]),
                         ("configuration_files", "partial", ["stored_config_admin_required"]))
        self.assertEqual(self.source(reply, "scene_config")["reason"], "permission_failure")

    async def test_an_unreadable_or_incomplete_configuration_is_never_admin_required(self):
        # Cursor r1 C1-01: admin_required says the files hold no scene of the
        # id, so only a complete read with no match may give it.
        for result in (yaml_result(outcome="source_failed", cause="mount_unavailable", found=False),
                       yaml_result([], not_read=("outside_mount",)), yaml_result([], not_read=("unreadable",)),
                       yaml_result([], limitations=("synthetic_limitation",)),
                       yaml_result([yaml_scene(), yaml_scene()])):
            with self.subTest(result=result):
                self.scene_yaml = result
                await self.refused("sources_unavailable", ErrorCode.ANALYSIS_UNAVAILABLE)
        self.scene_yaml = yaml_result([], limitations=("package_merge_shape_inferred",))
        await self.refused("admin_required", ErrorCode.UNSUPPORTED_OPERATION)


class RealMountTests(SceneBase):
    async def test_includes_and_packages_are_read_and_secrets_never_resolved(self):
        self.values[ROUTE] = ExpectedHttpStatus(404)
        with tempfile.TemporaryDirectory() as mount:
            root = Path(mount)
            (root / "packages").mkdir()
            (root / "configuration.yaml").write_text(
                "homeassistant:\n  packages: !include_dir_named packages\n"
                "scene: !include scenes_extra.yaml\n", encoding="utf-8")
            (root / "scenes_extra.yaml").write_text(
                "- id: '1700000000009'\n  name: Synthetic included\n  entities:\n    light.synthetic_a: 'on'\n",
                encoding="utf-8")
            (root / "packages" / "synthetic.yaml").write_text(
                f"scene:\n  - id: {SCENE_ID}\n    name: Synthetic packaged\n    entities:\n"
                "      light.synthetic_a:\n        state: 'on'\n        note: !secret synthetic_note\n",
                encoding="utf-8")
            (root / "secrets.yaml").write_text("synthetic_note: synthetic-secret-note-needle\n", encoding="utf-8")

            async def reader(yaml_path, known_secrets):
                self.yaml_reads.append((yaml_path, known_secrets))
                return await config_files.read_native_yaml_path(
                    yaml_path, known_secrets, ((str(root), "mount_homeassistant"),), time.monotonic)
            self.yaml_reader = reader
            reply = await self.run_read()
            self.assertEqual((reply["source"], reply["name"]), ("configuration_files", "Synthetic packaged"))
            self.assertNotIn("synthetic-secret-note-needle", json.dumps(reply))
            self.values["/config/scene/config/1700000000009"] = ExpectedHttpStatus(404)
            request = contracts.validate_list_arguments({"config_id": "1700000000009"}, contracts.SCENE_CONFIG)
            included = await service.get_scene_config(request, session_factory=self.factory,
                                                      known_secrets=(SECRET, ID_SECRET), budget=BUDGET,
                                                      yaml_reader=reader)
        self.assertEqual(included["name"], "Synthetic included")


SECRET_FILE_NEEDLES = ("secret-file-needle", "secret-file-include-needle")
INLINE_NEEDLES = ("inline-url-password-needle", "synthetic-url-user", "c3ludGhldGljLXNpZ25hdHVyZS1uZWVkbGU",
                  "inline-password-needle", SECRET)


class SecretLeakTests(SceneBase):
    """A ``!secret`` value, an inline secret-shaped value and an ``!include``
    that resolves to ``secrets.yaml`` never leave the scene reply (2.17.0
    architect, B5). Every read is a real ``config_files.read_native_yaml_path``
    of a temporary mount, never a fake result. The synthetic ``secrets.yaml``
    is itself a scene of the looked-up id, so a reader that opened it would
    return that scene."""

    SECRETS = (f"id: '{SCENE_ID}'\nname: secret-file-include-needle\n"
               "entities:\n  light.synthetic_a: 'on'\n"
               "synthetic_name: secret-file-needle\n")

    def setUp(self):
        super().setUp()
        self.values[ROUTE] = ExpectedHttpStatus(404)
        self.files_opened: list = []

    async def read_mount(self, files, links=()):
        """The reply (or the refusal) for SCENE_ID over a temporary mount."""

        real_open = os.open

        def tracking(path, *args, **kwargs):
            self.files_opened.append(os.path.realpath(os.fsdecode(path)))
            return real_open(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as mount:
            root = Path(mount)
            for name, text in {**files, "secrets.yaml": self.SECRETS}.items():
                (root / name).write_text(text, encoding="utf-8")
            for link, target in links:
                (root / link).symlink_to(target)

            async def reader(yaml_path, known_secrets):
                self.yaml_reads.append((yaml_path, known_secrets))
                return await config_files.read_native_yaml_path(
                    yaml_path, known_secrets, ((str(root), "mount_homeassistant"),), time.monotonic)
            self.yaml_reader = reader
            try:
                with patch.object(os, "open", tracking):
                    return await self.run_read()
            finally:
                self.assertEqual(self.yaml_reads, [("scene", (SECRET, ID_SECRET))])
                self.assertNotIn(os.path.realpath(root / "secrets.yaml"), self.files_opened)

    def assertClean(self, reply):
        rendered = json.dumps(reply)
        for needle in SECRET_FILE_NEEDLES + INLINE_NEEDLES:
            self.assertNotIn(needle, rendered)

    async def test_a_secret_reference_is_withheld_never_resolved(self):
        reply = await self.read_mount({"configuration.yaml": (
            f"scene:\n  - id: '{SCENE_ID}'\n    name: !secret synthetic_name\n    entities:\n"
            "      light.synthetic_a:\n        state: 'on'\n        note: !secret synthetic_name\n")})
        self.assertClean(reply)
        # Only the reference's name leaves, as the YAML reads show it; a
        # reference where Core expects text is not a name (field_drift).
        self.assertEqual(reply["entities"]["light.synthetic_a"]["note"], {"secret_ref": "synthetic_name"})
        self.assertEqual((reply["source"], reply["name"], reply["invalid_fields"]),
                         ("configuration_files", None, ["name"]))
        self.assertIsNone(reply["config_hash"])

    async def test_inline_secret_shaped_values_never_leave(self):
        reply = await self.read_mount({
            "configuration.yaml": "scene: !include scenes_extra.yaml\n",
            "scenes_extra.yaml": (
                f"- id: '{SCENE_ID}'\n  name: Synthetic {SECRET} name\n  entities:\n"
                "    light.synthetic_a:\n      state: 'on'\n"
                "      url: https://synthetic-url-user:inline-url-password-needle@example.invalid/x\n"
                "      token: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzeW50aGV0aWMifQ.c3ludGhldGljLXNpZ25hdHVyZS1uZWVkbGU\n"
                "      password: inline-password-needle\n"
                f"  synthetic_extra: {SECRET}\n")})
        self.assertClean(reply)
        self.assertEqual(reply["source"], "configuration_files")
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 4)

    async def test_an_include_of_secrets_yaml_is_never_opened(self):
        # The scene list is secrets.yaml, directly and through a symlink: not
        # read, so the id is not found in a complete read and never guessed.
        for target in ("secrets.yaml", "synthetic_link.yaml"):
            with self.subTest(target=target):
                self.yaml_reads.clear()
                with self.assertRaises(GovernanceError) as error:
                    await self.read_mount({"configuration.yaml": f"scene: !include {target}\n"},
                                          links=(("synthetic_link.yaml", "secrets.yaml"),))
                self.assertRefused("sources_unavailable", error)
                self.assertClean(str(error.exception.details))

    async def test_an_included_secrets_yaml_value_is_withheld(self):
        reply = await self.read_mount({"configuration.yaml": (
            f"scene:\n  - id: '{SCENE_ID}'\n    name: Synthetic scene\n    entities:\n"
            "      light.synthetic_a:\n        state: 'on'\n        note: !include secrets.yaml\n"
            "      light.synthetic_b:\n        state: 'on'\n        note: !include synthetic_link.yaml\n")},
            links=(("synthetic_link.yaml", "secrets.yaml"),))
        self.assertClean(reply)
        self.assertEqual((reply["source"], reply["name"]), ("configuration_files", "Synthetic scene"))
        self.assertIn("configuration_files_partial", reply["partial_reasons"])


class HashRuleTests(unittest.TestCase):
    """One rule (plan D6): the automation and script tools and get_scene_config."""

    def test_the_shared_rule_is_the_automation_rule(self):
        body = {"b": [1, 2], "a": {"z": None, "y": "text"}}
        self.assertEqual(compatibility.stored_config_hash(body), (canonical_hash(body), None))
        self.assertEqual(compatibility._automation_config_hash(body, "stored"), compatibility.stored_config_hash(body))
        self.assertEqual(compatibility._automation_config_hash(body, "loaded"), (None, "loaded_config"))
        self.assertEqual(compatibility.stored_config_hash({"x": object()}), (None, "unhashable"))

    def test_a_configured_secret_path_in_the_body_withholds_the_hash(self):
        with patch.object(compatibility.secret_paths, "configured", return_value=True), \
                patch.object(compatibility.secret_paths, "contains", return_value=True):
            self.assertEqual(compatibility.stored_config_hash({"a": "b"}), (None, "redacted"))


class ContractTests(unittest.TestCase):
    def test_the_contract_names_the_new_reasons(self):
        self.assertEqual(contracts.SCENE_CONFIG.schema, "scene-config-v2")
        self.assertLessEqual({"stored_config_admin_required", "configuration_files_partial"},
                             contracts.SCENE_CONFIG.partial_reasons)
        self.assertLessEqual({"admin_required", "not_found"}, contracts.REFUSAL_REASONS)
        self.assertEqual(contracts.refusal("not_found").code, ErrorCode.RESOURCE_NOT_FOUND)
        self.assertEqual(contracts.refusal("admin_required").code, ErrorCode.UNSUPPORTED_OPERATION)
        self.assertEqual(contracts.refusal("admin_required").details, {"reason": "admin_required"})
        # The lease row is unchanged: the mount read needs no Core command.
        self.assertEqual(contracts.SCENE_CONFIG.reads, ("scene_config",))

    def test_the_capability_rows_name_the_mount(self):
        self.assertEqual(capabilities.capability_for_tool("get_scene_config")["data_providers"],
                         ["direct_ha_api", "mounted_configuration"])

    def test_the_description_says_the_stored_read_is_admin_only(self):
        doc = tool_module.get_scene_config.__doc__
        for needle in ("administrator only", "admin_required", "not_found", "configuration_files",
                       "stored_config_admin_required", "config_hash"):
            self.assertIn(needle, doc)


class ToolTests(SceneBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)
        mount = patch.object(tool_module.config_files, "read_yaml_path", self.raw_yaml)
        mount.start()
        self.addCleanup(mount.stop)

    async def call(self, **arguments):
        return json.loads(await tool_module.registered_scene_config_tool().run(arguments))

    async def test_the_tool_passes_the_mount_reader_and_names_both_providers(self):
        self.values[ROUTE] = ExpectedHttpStatus(404)
        self.scene_yaml = yaml_result([yaml_scene()])
        response = await self.call(config_id=SCENE_ID)
        self.assertEqual(response["data"]["source"], "configuration_files")
        self.assertEqual(response["metadata"]["data_providers"], ["direct_ha_api", "mounted_configuration"])
        self.assertEqual(self.yaml_reads, [("scene", (SECRET, ID_SECRET))])
        self.assertEqual(self.yaml_bases, [config_files.DEFAULT_BASES])

    async def test_a_classified_refusal_reaches_the_client(self):
        self.values[ROUTE] = ExpectedHttpStatus(401)
        response = await self.call(config_id=SCENE_ID)
        self.assertEqual((response["error_code"], response["details"]),
                         (ErrorCode.UNSUPPORTED_OPERATION.value, {"reason": "admin_required"}))
        self.values[ROUTE] = ExpectedHttpStatus(404)
        response = await self.call(config_id=SCENE_ID)
        self.assertEqual((response["error_code"], response["details"]),
                         (ErrorCode.RESOURCE_NOT_FOUND.value, {"reason": "not_found"}))


if __name__ == "__main__":
    unittest.main()
