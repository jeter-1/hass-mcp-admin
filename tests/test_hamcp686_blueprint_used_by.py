"""HAMCP-686 (release 2.17.0, Builder C B9): blueprint reads, nothing lost.

``list_blueprints include_used_by=true`` (opt-in, the architect's cautious
option) adds ``used_by`` to each blueprint: the automations or scripts Home
Assistant's ``search/related`` names for it. Each read is one
``search/related`` command under the tool's existing lease
(``core.basic_websocket_read``; non-admin in Core 2026.11.3, 92da9f15). A
blueprint whose read is not answered gets ``used_by`` null and a reason from a
closed set. Without the flag the reply and the sends are as before.

``get_blueprint`` reads through ``config_files.read_blueprint_source``, the
confined sanitized reader: Core-independent, so the file text survives a Core
outage. Its refusals map to the tool's refusal strings.

Synthetic values only; nothing is contacted.
"""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    ErrorCode,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from tests.test_hamcp676_core_lease_sends import violations  # noqa: E402

LISTED = {
    "synthetic/motion.yaml": {"metadata": {"name": "Synthetic Motion", "domain": "automation",
                                           "path": "synthetic/motion.yaml", "input": {}}},
    "synthetic/door.yaml": {"metadata": {"name": "Synthetic Door", "domain": "automation",
                                         "path": "synthetic/door.yaml", "input": {}}},
}


def _listed(count: int | None = None) -> dict:
    if count is None:
        return json.loads(json.dumps(LISTED))
    return {f"synthetic/b{index:03d}.yaml": {"metadata": {"name": f"B{index}"}} for index in range(count)}


class UsedByCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sent: list[dict] = []
        self.related: dict = {}
        self.failures: dict = {}

    async def fake(self, payload: dict):
        self.sent.append(payload)
        if payload["type"] == "blueprint/list":
            return self.listed
        path = payload["item_id"]
        if path in self.failures:
            raise self.failures[path]
        return self.related.get(path, {})

    async def call(self, listed=None, domain: str = "automation", **arguments) -> dict | str:
        self.listed = _listed() if listed is None else listed
        with patch.object(compatibility, "ws_command", side_effect=self.fake):
            rendered = await compatibility.list_blueprints(domain, **arguments)
        return json.loads(rendered)["data"]

    def related_sends(self) -> list[dict]:
        return [payload for payload in self.sent if payload["type"] == "search/related"]


class UsedBySuccessTests(UsedByCase):
    async def test_used_by_lists_each_blueprints_consumers_sorted(self):
        self.related = {
            "synthetic/motion.yaml": {"automation": ["automation.zeta", "automation.alpha"],
                                      "entity": ["light.synthetic"]},
            "synthetic/door.yaml": {"automation": []},
        }
        reply = await self.call(include_used_by=True)
        self.assertEqual(reply["synthetic/motion.yaml"]["used_by"], ["automation.alpha", "automation.zeta"])
        self.assertEqual(reply["synthetic/door.yaml"]["used_by"], [])
        for entry in reply.values():
            self.assertNotIn("used_by_unavailable_reason", entry)
            self.assertIn("metadata", entry)
        self.assertEqual(self.related_sends(), [
            {"type": "search/related", "item_type": "automation_blueprint", "item_id": "synthetic/motion.yaml"},
            {"type": "search/related", "item_type": "automation_blueprint", "item_id": "synthetic/door.yaml"},
        ])

    async def test_a_missing_bucket_means_nothing_uses_it(self):
        self.related = {"synthetic/motion.yaml": {"entity": ["light.synthetic"]}}
        reply = await self.call(include_used_by=True)
        self.assertEqual(reply["synthetic/motion.yaml"]["used_by"], [])

    async def test_duplicates_are_listed_once(self):
        self.related = {"synthetic/motion.yaml": {"automation": ["automation.a", "automation.a"]}}
        reply = await self.call(include_used_by=True)
        self.assertEqual(reply["synthetic/motion.yaml"]["used_by"], ["automation.a"])

    async def test_script_blueprints_read_the_script_bucket(self):
        self.related = {"synthetic/motion.yaml": {"script": ["script.synthetic"],
                                                  "automation": ["automation.not_this"]}}
        reply = await self.call(domain="script", include_used_by=True)
        self.assertEqual(reply["synthetic/motion.yaml"]["used_by"], ["script.synthetic"])
        self.assertEqual({payload["item_type"] for payload in self.related_sends()}, {"script_blueprint"})

    async def test_without_the_flag_nothing_new_is_sent_or_added(self):
        for arguments in ({}, {"include_used_by": False}):
            with self.subTest(arguments=arguments):
                self.sent.clear()
                reply = await self.call(**arguments)
                self.assertEqual(reply, LISTED)
                self.assertEqual(self.sent, [{"type": "blueprint/list", "domain": "automation"}])

    async def test_a_non_mapping_list_reply_is_returned_as_before(self):
        reply = await self.call(listed=[], include_used_by=True)
        self.assertEqual(reply, [])
        self.assertEqual(self.related_sends(), [])

    async def test_a_non_mapping_entry_is_left_alone_and_not_read(self):
        listed = _listed()
        listed["synthetic/odd.yaml"] = "synthetic-not-a-mapping"
        reply = await self.call(listed=listed, include_used_by=True)
        self.assertEqual(reply["synthetic/odd.yaml"], "synthetic-not-a-mapping")
        self.assertNotIn("synthetic/odd.yaml", [payload["item_id"] for payload in self.related_sends()])


class UsedByRefusalTests(UsedByCase):
    async def test_a_non_boolean_flag_is_refused_before_any_send(self):
        for value in ("true", 1, 0, None, [], "false"):
            with self.subTest(value=value):
                self.sent.clear()
                reply = await self.call(include_used_by=value)
                self.assertEqual(reply, "Refused: include_used_by must be true or false.")
                self.assertEqual(self.sent, [])

    async def test_a_bad_domain_is_refused_before_any_send(self):
        reply = await self.call(domain="synthetic", include_used_by=True)
        self.assertEqual(reply, "Refused: domain must be 'automation' or 'script'.")
        self.assertEqual(self.sent, [])

    async def test_malformed_replies_are_invalid_response(self):
        cases = (
            [],
            "synthetic",
            {"automation": "automation.a"},
            # a bucket that is not a list, even one whose items would pass
            # (HAMCP-686 mutant M16)
            {"automation": ""},
            {"automation": {}},
            {"automation": {"automation.a": True}},
            {"automation": [7]},
            {"automation": ["script.other_domain"]},
            {"automation": ["automation.Bad Id"]},
            {"automation": ["automation.a", None]},
        )
        for reply_value in cases:
            with self.subTest(reply=reply_value):
                self.related = {"synthetic/motion.yaml": reply_value}
                reply = await self.call(include_used_by=True)
                entry = reply["synthetic/motion.yaml"]
                self.assertIsNone(entry["used_by"])
                self.assertEqual(entry["used_by_unavailable_reason"], "invalid_response")
                self.assertEqual(reply["synthetic/door.yaml"]["used_by"], [])

    async def test_a_path_outside_the_row_id_rule_is_not_sent(self):
        listed = _listed()
        listed["synthetic/\nbad.yaml"] = {"metadata": {}}
        listed["x" * 256] = {"metadata": {}}
        reply = await self.call(listed=listed, include_used_by=True)
        for path in ("synthetic/\nbad.yaml", "x" * 256):
            self.assertIsNone(reply[path]["used_by"])
            self.assertEqual(reply[path]["used_by_unavailable_reason"], "invalid_path")
        self.assertEqual([payload["item_id"] for payload in self.related_sends()],
                         ["synthetic/motion.yaml", "synthetic/door.yaml"])

    async def test_a_command_failure_is_that_blueprints_reason_and_the_rest_are_read(self):
        self.failures = {"synthetic/motion.yaml": HomeAssistantApiError()}
        self.related = {"synthetic/door.yaml": {"automation": ["automation.door"]}}
        reply = await self.call(include_used_by=True)
        self.assertIsNone(reply["synthetic/motion.yaml"]["used_by"])
        self.assertEqual(reply["synthetic/motion.yaml"]["used_by_unavailable_reason"], "command_failed")
        self.assertEqual(reply["synthetic/door.yaml"]["used_by"], ["automation.door"])
        self.assertEqual(len(self.related_sends()), 2)

    async def test_a_transport_failure_stops_the_later_reads(self):
        for error, reason in ((AuthorizationError(), "permission_failure"),
                              (HomeAssistantTimeoutError(), "timeout"),
                              (HomeAssistantUnavailableError(), "home_assistant_unavailable")):
            with self.subTest(reason=reason):
                self.sent.clear()
                self.failures = {"synthetic/motion.yaml": error}
                reply = await self.call(include_used_by=True)
                self.assertEqual(reply["synthetic/motion.yaml"]["used_by_unavailable_reason"], reason)
                self.assertIsNone(reply["synthetic/door.yaml"]["used_by"])
                self.assertEqual(reply["synthetic/door.yaml"]["used_by_unavailable_reason"], "not_attempted")
                self.assertEqual(len(self.related_sends()), 1)

    async def test_an_unexpected_exception_is_not_swallowed(self):
        self.failures = {"synthetic/motion.yaml": RuntimeError("synthetic")}
        self.listed = _listed()
        with patch.object(compatibility, "ws_command", side_effect=self.fake):
            payload = json.loads(await compatibility.list_blueprints("automation", include_used_by=True))
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "internal_server_error")
        self.assertNotIn("data", payload)
        self.assertEqual(len(self.related_sends()), 1)

    async def test_at_most_one_hundred_reads(self):
        listed = _listed(compatibility.MAX_BLUEPRINT_USED_BY_READS + 3)
        reply = await self.call(listed=listed, include_used_by=True)
        self.assertEqual(compatibility.MAX_BLUEPRINT_USED_BY_READS, 100)
        self.assertEqual(len(self.related_sends()), 100)
        reasons = [entry.get("used_by_unavailable_reason") for entry in reply.values()]
        self.assertEqual(reasons, [None] * 100 + ["read_limit_exceeded"] * 3)

    async def test_every_reason_is_in_the_closed_set_and_the_description(self):
        tool_text = " ".join(compatibility.list_blueprints.__doc__.split())
        for reason in compatibility.BLUEPRINT_USED_BY_REASONS:
            self.assertIn(f"'{reason}'", tool_text)
        self.assertEqual(compatibility.BLUEPRINT_USED_BY_REASONS, frozenset({
            "command_failed", "permission_failure", "timeout", "home_assistant_unavailable",
            "invalid_response", "invalid_path", "not_attempted", "read_limit_exceeded"}))


class UsedByAuthorityTests(UsedByCase):
    async def test_a_caught_failure_restores_the_prior_error_code(self):
        telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        telemetry.core_dispatch_authorizer = lambda: True

        async def failing(payload):
            self.sent.append(payload)
            if payload["type"] == "blueprint/list":
                return _listed()
            telemetry.error_code = ErrorCode.HA_API_ERROR.value
            raise HomeAssistantApiError()

        with patch.object(compatibility, "ws_command", side_effect=failing):
            reply = json.loads(await compatibility.list_blueprints("automation", include_used_by=True))["data"]
        self.assertEqual({entry["used_by_unavailable_reason"] for entry in reply.values()}, {"command_failed"})
        self.assertIsNone(telemetry.error_code)

    async def test_lost_dispatch_authority_ends_the_call(self):
        telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        authority = {"held": True}
        telemetry.core_dispatch_authorizer = lambda: authority["held"]

        async def losing(payload):
            self.sent.append(payload)
            if payload["type"] == "blueprint/list":
                return _listed()
            authority["held"] = False
            raise HomeAssistantUnavailableError()

        with patch.object(compatibility, "ws_command", side_effect=losing):
            payload = json.loads(await compatibility.list_blueprints("automation", include_used_by=True))
        # The call fails as a Core outage did before, not as a per-blueprint reason.
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "home_assistant_unavailable")
        self.assertNotIn("data", payload)
        self.assertEqual(len(self.related_sends()), 1)


class LeaseTests(UsedByCase):
    async def test_the_new_send_is_a_declared_read_inside_the_lease(self):
        # HAMCP-689: blueprint/list is the tool's send at base (lease row
        # core.basic_websocket_read, unchanged); the new search/related sends
        # are the declared search_related read under the same requirement.
        self.related = {"synthetic/motion.yaml": {"automation": ["automation.a"]}}
        await self.call(include_used_by=True)
        self.assertEqual(static_tool_requirements("list_blueprints"), ("core.basic_websocket_read",))
        new_sends = [("command", payload) for payload in self.related_sends()]
        self.assertEqual(len(new_sends), 2)
        self.assertEqual(violations("list_blueprints", [("search_related",)], new_sends), [])
        # The guard fails a send outside the lease.
        self.assertNotEqual(violations("list_blueprints", [("search_related",)], new_sends,
                                       lease=("core.state_service_discovery",)), [])
        self.assertEqual([payload["type"] for payload in self.sent if payload["type"] != "search/related"],
                         ["blueprint/list"])


class GetBlueprintSourceTests(unittest.IsolatedAsyncioTestCase):
    """get_blueprint reads through the confined reader; refusals stay classified."""

    async def read(self, files: dict, path: str, *, domain: str = "automation", root_file: bool = True,
                   links: dict | None = None) -> dict:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as root:
            if root_file:
                Path(root, "configuration.yaml").write_text("homeassistant:\n", encoding="utf-8")
            for relative, content in files.items():
                target = Path(root, relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    target.write_bytes(content)
                else:
                    target.write_text(content, encoding="utf-8")
            for relative, destination in (links or {}).items():
                link = Path(root, relative)
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(Path(root, destination))
            with (
                patch.object(compatibility, "BLUEPRINT_SOURCE_BASES", ((root, "mount_synthetic"),)),
                patch.object(compatibility, "rest", new_callable=AsyncMock) as rest,
                patch.object(compatibility, "ws_command", new_callable=AsyncMock) as ws,
            ):
                rendered = await compatibility.get_blueprint(path, domain)
        rest.assert_not_awaited()
        ws.assert_not_awaited()
        return json.loads(rendered)

    async def test_a_read_serves_the_sanitized_text(self):
        text = "blueprint:\n  name: Synthetic\n  domain: automation\n"
        payload = await self.read({"blueprints/automation/synthetic/a.yaml": text}, "synthetic/a.yaml")
        self.assertTrue(payload["success"])
        self.assertEqual(payload["data"], text)
        self.assertEqual(payload["metadata"]["path"], "synthetic/a.yaml")

    async def test_refusals_map_to_the_tool_strings(self):
        blueprint = "blueprint:\n  name: S\n"
        cases = (
            ("missing", {}, "synthetic/none.yaml", {},
             "Not found: synthetic/none.yaml (use list_blueprints to see installed paths)."),
            # the echo is the path the reader admitted, not the raw argument
            # (HAMCP-686 mutant M25)
            ("missing, unnormalized", {}, "synthetic/../synthetic/./none.yaml", {},
             "Not found: synthetic/none.yaml (use list_blueprints to see installed paths)."),
            ("escape", {"configuration.yaml": "homeassistant:\n"}, "../../configuration.yaml", {},
             compatibility.BLUEPRINT_ESCAPE_REFUSAL),
            ("extension", {"blueprints/automation/a.txt": blueprint}, "a.txt", {},
             compatibility.BLUEPRINT_EXTENSION_REFUSAL),
            ("secrets name", {"blueprints/automation/secrets.yaml": "k: v\n"}, "secrets.yaml", {},
             "Refused: the blueprint file is not readable (secrets_name)."),
            ("symlink out of the directory", {"other/real.yaml": blueprint}, "link.yaml",
             {"blueprints/automation/link.yaml": "other/real.yaml"},
             compatibility.BLUEPRINT_ESCAPE_REFUSAL),
            ("symlink to secrets", {"blueprints/automation/secrets.yaml": "k: v\n"}, "link.yaml",
             {"blueprints/automation/link.yaml": "blueprints/automation/secrets.yaml"},
             "Refused: the blueprint file is not readable (secrets_name)."),
            ("not utf-8", {"blueprints/automation/b.yaml": b"blueprint:\n  name: \xff\n"}, "b.yaml", {},
             "Refused: the blueprint file is not readable (not_utf8)."),
            ("too large", {"blueprints/automation/big.yaml": "#" * (config_files.MAX_FILE_BYTES + 1)},
             "big.yaml", {}, "Refused: the blueprint file is not readable (too_large)."),
        )
        for label, files, path, links, expected in cases:
            with self.subTest(label):
                self.assertEqual((await self.read(files, path, links=links))["data"], expected)

    async def test_a_symlink_inside_the_directory_serves_its_target(self):
        # The reader resolves the path, then opens the resolved file with
        # O_NOFOLLOW; a link that stays inside blueprints/<domain> is read.
        text = "blueprint:\n  name: Linked\n"
        payload = await self.read({"blueprints/automation/real.yaml": text}, "link.yaml",
                                  links={"blueprints/automation/link.yaml": "blueprints/automation/real.yaml"})
        self.assertEqual(payload["data"], text)
        self.assertEqual(payload["metadata"]["path"], "real.yaml")

    async def test_a_mount_without_configuration_yaml_is_not_mounted(self):
        payload = await self.read({"blueprints/automation/a.yaml": "blueprint:\n  name: S\n"}, "a.yaml",
                                  root_file=False)
        self.assertEqual(payload["data"], compatibility.BLUEPRINT_NOT_MOUNTED)

    async def test_the_source_failure_and_refusal_strings_never_echo_the_file(self):
        planted = "hamcp686-synthetic-planted-text"
        payload = await self.read({"blueprints/automation/b.yaml": planted.encode() + b"\xff"}, "b.yaml")
        self.assertNotIn(planted, json.dumps(payload))

    async def test_the_reader_text_pass_failure_omits_the_fields(self):
        text = "blueprint:\n  name: Synthetic\n"
        real = config_files.sanitize_untrusted_data

        def fail(value, **kwargs):
            result = real(value, **kwargs)
            return type(result)(value=None, redacted_field_count=1, redaction_categories=("sanitization_failure",),
                                failed_closed=True, marker_collision_count=0)

        with patch.object(config_files, "sanitize_untrusted_data", side_effect=fail):
            payload = await self.read({"blueprints/automation/a.yaml": text}, "a.yaml")
        self.assertIsNone(payload["data"])
        self.assertIn(compatibility.BLUEPRINT_UNSANITIZED_WARNING, payload["warnings"])
        self.assertNotIn("config", payload["metadata"])
        self.assertNotIn("inputs", payload["metadata"])


class MarkerShapeTests(unittest.TestCase):
    """The parsed fields keep the shape a raw parse gave them (no field lost)."""

    SECRET = "hamcp686-synthetic-known-secret-3c9e"

    def reply(self, text: str):
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as root:
            Path(root, "configuration.yaml").write_text("homeassistant:\n", encoding="utf-8")
            target = Path(root, "blueprints", "automation", "p.yaml")
            target.parent.mkdir(parents=True)
            target.write_text(text, encoding="utf-8")
            with patch.object(compatibility, "ACCESS_SECRET", self.SECRET):
                source = config_files.read_blueprint_source(
                    domain="automation", path="p.yaml", bases=((root, "mount_synthetic"),),
                    known_secrets=(compatibility.ACCESS_SECRET, compatibility.HA_TOKEN))
                return compatibility._blueprint_reply(source.relative_path, "automation", source.text)

    def test_a_redacted_scalar_stays_a_string_with_its_surrounding_text(self):
        text = (f"blueprint:\n  name: M\n  description: before {self.SECRET} after\n"
                f"plain: {self.SECRET}\nquoted: '{self.SECRET}'\nlisted: [{self.SECRET}, ok]\n"
                f"k{self.SECRET}: 1\n")
        data, fields, warnings = self.reply(text)
        config = fields["config"]
        self.assertEqual(fields["blueprint_metadata"]["description"], "before [REDACTED:token] after")
        self.assertEqual(config["plain"], "[REDACTED:token]")
        self.assertEqual(config["quoted"], "[REDACTED:token]")
        self.assertEqual(config["listed"], ["[REDACTED:token]", "ok"])
        self.assertEqual(config["k[REDACTED:token]"], 1)
        rendered = json.dumps([data, fields, warnings])
        self.assertNotIn(self.SECRET, rendered)
        self.assertNotIn("redaction_marker_collision", rendered)
        self.assertNotIn("rdx", json.dumps(fields))

    def test_a_planted_marker_still_collapses_the_whole_file(self):
        _data, fields, _warnings = self.reply("blueprint:\n  name: '[REDACTED:token]'\n")
        self.assertIsNone(fields["name"])
        self.assertNotIn("config", fields)

    def test_the_token_text_in_a_file_is_never_turned_into_a_marker(self):
        # A file cannot know the per-read nonce, so a look-alike stays text.
        text = f"blueprint:\n  name: rdxabcdefghij0q\nsecret: {self.SECRET}\n"
        _data, fields, _warnings = self.reply(text)
        self.assertEqual(fields["name"], "rdxabcdefghij0q")
        self.assertEqual(fields["config"]["secret"], "[REDACTED:token]")

    def test_a_nonce_the_file_holds_is_drawn_again(self):
        # The first draw is a token text the file holds; kept, the file's own
        # text would come back as the marker. The redraw keeps it text.
        draws = itertools.chain(["a"] * 10, itertools.repeat("b"))
        text = f"blueprint:\n  name: rdxaaaaaaaaaa0q\nsecret: {self.SECRET}\n"
        with patch.object(compatibility.secrets, "choice", side_effect=lambda _alphabet: next(draws)) as choice:
            _data, fields, _warnings = self.reply(text)
        self.assertEqual(fields["name"], "rdxaaaaaaaaaa0q")
        self.assertEqual(choice.call_count, 20)
        self.assertEqual(fields["config"]["secret"], "[REDACTED:token]")

    def test_a_marker_inside_a_url_credential_stays_redacted(self):
        text = f"blueprint:\n  name: U\nurl: https://user:{self.SECRET}@example.invalid/x\n"
        _data, fields, _warnings = self.reply(text)
        self.assertNotIn(self.SECRET, json.dumps(fields))
        self.assertIn("[REDACTED:", fields["config"]["url"])


if __name__ == "__main__":
    unittest.main()
