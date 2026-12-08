"""HAMCP-640: native dashboard reads from Home Assistant Core.

``CoreDashboardProvider`` answers ``list_dashboards`` and
``get_dashboard_config`` from ``lovelace/dashboards/list`` and
``lovelace/config`` and nothing else: no delegated dispatch, no ``force``, no
fallback. Fixtures model Core's list rows (``id``, ``url_path``,
``require_admin``, ``show_in_sidebar``, ``icon``, ``title``, ``mode`` and
``filename`` for a YAML dashboard) and its ``config_not_found`` error. All
values are synthetic; there is no live Home Assistant and no network.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    DashboardProviderError,
    ErrorCode,
    GovernanceError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
    InvalidRequestError,
)
from ha_mcp_engineering.providers.core_dashboard import (  # noqa: E402
    CoreDashboardProvider,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
SECRET = "synthetic-access-secret-640"
TOKEN = "synthetic-ha-token-640"
LIMIT = 100_000


def row(path, **values):
    base = {"id": path.replace("-", "_"), "url_path": path, "require_admin": False,
            "show_in_sidebar": True, "icon": "mdi:view-dashboard", "title": f"Synthetic {path}",
            "mode": "storage"}
    base.update(values)
    return base


def config(**values):
    base = {"title": "Synthetic", "views": [
        {"title": "Home", "path": "home", "cards": [{"type": "markdown", "content": "one"},
                                                    {"type": "entities", "entities": ["light.synthetic_lamp"]}]},
        {"title": "Away", "path": "away", "cards": []}]}
    base.update(values)
    return base


class Socket:
    def __init__(self):
        self.calls: list = []
        self.listing = [row("synthetic-main"), row("synthetic-wall")]
        self.bodies: dict = {"synthetic-main": config(), "synthetic-wall": config(title="Wall"), None: config(title="Default")}
        self.list_error: BaseException | None = None
        self.body_error: BaseException | None = None
        self.outcomes: dict = {}

    async def command(self, payload):
        self.calls.append(("command", copy.deepcopy(payload)))
        if self.list_error is not None:
            raise self.list_error
        return copy.deepcopy(self.listing)

    async def command_batch(self, payloads):
        self.calls.append(("batch", copy.deepcopy(payloads)))
        if self.body_error is not None:
            raise self.body_error
        out = []
        for payload in payloads:
            target = payload.get("url_path")
            if target in self.outcomes:
                out.append(self.outcomes[target])
            elif target in self.bodies:
                out.append((True, copy.deepcopy(self.bodies[target])))
            else:
                out.append((False, "config_not_found"))
        return out


class Core:
    generation = 7
    current_observation = SimpleNamespace(version="2026.11.3")

    def route_status(self, requirements):
        return {"available": True, "disposition": "admitted", "reason_codes": [], "generation": self.generation}


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.socket = Socket()
        self.yaml_calls: list = []
        self.yaml_result = None
        self.telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        self.telemetry.caller_id = "synthetic_authenticated_caller"
        self.telemetry.core_dispatch_authorizer = lambda: True
        self.provider = CoreDashboardProvider()
        self.provider.configure(
            SimpleNamespace(access_secret=SECRET, ha_token=TOKEN),
            lambda reads: CoreReadSession(None, self.socket, Core(), reads, clock=lambda: NOW),
            yaml_reader=self.read_yaml,
        )

    def read_yaml(self, **kwargs):
        self.yaml_calls.append(kwargs)
        return self.yaml_result

    async def listed(self, limit=50, cursor="", response_limit=LIMIT):
        return await self.provider.list_dashboards_page(limit=limit, cursor=cursor, response_limit=response_limit)

    async def fetched(self, url_path="synthetic-main", response_limit=LIMIT, **kwargs):
        return await self.provider.get_dashboard_config(
            url_path=url_path, force_reload=kwargs.pop("force_reload", False),
            response_limit=response_limit, **kwargs)

    async def failure(self, awaitable, kind=DashboardProviderError):
        with self.assertRaises(kind) as caught:
            await awaitable
        return caught.exception


def yaml_result(value, **values):
    base = dict(outcome="read", cause=None, basis="mount", found=True, value=value, partial=False,
                limitations=(), redacted_field_count=0, redaction_categories=(), sanitization_failed=False,
                files_read=("ui-lovelace.yaml",), includes_followed=False, packages_merged=(),
                not_read=(), audit=None)
    base.update(values)
    return SimpleNamespace(**base)


class ListTests(Base):
    async def test_rows_in_url_path_order_with_core_metadata(self):
        self.socket.listing = [row("synthetic-wall"), row("synthetic-main", title="Main", icon=None)]
        result = await self.listed()
        paths = [item["url_path"] for item in result.data["dashboards"]]
        self.assertEqual(paths, ["synthetic-main", "synthetic-wall"])
        first = result.data["dashboards"][0]
        self.assertEqual((first["title"], first["icon"], first["mode"]), ("Main", None, "storage"))
        self.assertEqual(result.completeness, "complete")
        self.assertFalse(result.data["truncated"])
        self.assertEqual(result.metadata["data_providers"], ["direct_ha_api"])
        self.assertFalse(result.metadata["upstream_dispatch_occurred"])
        self.assertFalse(result.metadata["fallback_occurred"])
        self.assertIsNone(result.provider_authority)

    async def test_only_the_list_read_is_dispatched(self):
        await self.listed()
        self.assertEqual(self.socket.calls, [("command", {"type": "lovelace/dashboards/list"})])

    async def test_yaml_rows_carry_their_file_name(self):
        self.socket.listing = [row("synthetic-yaml", mode="yaml", filename="ui-lovelace.yaml"), row("synthetic-main")]
        by_path = {item["url_path"]: item for item in (await self.listed()).data["dashboards"]}
        self.assertEqual(by_path["synthetic-yaml"]["filename"], "ui-lovelace.yaml")
        self.assertNotIn("filename", by_path["synthetic-main"])

    async def test_unusable_and_duplicate_rows_are_counted_and_partial(self):
        self.socket.listing = [row("synthetic-main"), "text", row("Bad Path"), row("synthetic-main"), 7]
        result = await self.listed()
        self.assertEqual([item["url_path"] for item in result.data["dashboards"]], ["synthetic-main"])
        self.assertEqual(result.completeness, "partial")
        self.assertIn("4 malformed dashboard metadata item(s) were omitted.", result.warnings)

    async def test_secret_in_a_title_is_redacted_and_disclosed(self):
        self.socket.listing = [row("synthetic-main", title=f"Wall {SECRET}")]
        result = await self.listed()
        self.assertNotIn(SECRET, repr(result.data))
        self.assertEqual(result.completeness, "partial")
        self.assertTrue(any("redacted" in item for item in result.warnings))
        self.assertIn("redaction", result.metadata)

    async def test_paging_walks_every_row_and_the_set_digest_is_checked(self):
        self.socket.listing = [row(f"synthetic-{n}") for n in range(5)]
        seen, cursor = [], ""
        for _ in range(5):
            page = await self.listed(limit=2, cursor=cursor)
            seen += [item["url_path"] for item in page.data["dashboards"]]
            cursor = page.data.get("next_cursor") or ""
            if not page.data["has_more"]:
                break
        self.assertEqual(seen, sorted(f"synthetic-{n}" for n in range(5)))
        first = await self.listed(limit=2)
        self.assertEqual(first.completeness, "partial")
        self.socket.listing = [row("synthetic-other")]
        error = await self.failure(self.listed(limit=2, cursor=first.data["next_cursor"]), GovernanceError)
        self.assertTrue(error.details["core_dispatch_occurred"])

    async def test_bad_cursor_is_refused_before_any_read(self):
        with self.assertRaises(GovernanceError):
            await self.listed(cursor="not-a-cursor")
        self.assertEqual(self.socket.calls, [])

    async def test_limit_is_validated(self):
        for bad in (0, 201, True, "5"):
            with self.assertRaises(ValueError):
                await self.listed(limit=bad)

    async def test_not_a_list_is_invalid_response(self):
        self.socket.listing = {"dashboards": []}
        error = await self.failure(self.listed())
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_INVALID_RESPONSE)
        self.assertEqual(error.details["core_read_reason"], "invalid_response")
        self.assertFalse(error.details["upstream_dispatch_occurred"])

    async def test_failures_keep_their_closed_code(self):
        cases = [
            (AuthorizationError(), ErrorCode.UPSTREAM_DASHBOARD_AUTHENTICATION_FAILED, "permission_failure"),
            (HomeAssistantTimeoutError(), ErrorCode.UPSTREAM_DASHBOARD_TIMEOUT, "timeout"),
            (HomeAssistantUnavailableError(), ErrorCode.UPSTREAM_DASHBOARD_CONNECTION_FAILED, "home_assistant_unavailable"),
            (HomeAssistantApiError(), ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR, "command_failed"),
            (RuntimeError(f"boom {SECRET}"), ErrorCode.UPSTREAM_DASHBOARD_CONNECTION_FAILED, "source_unavailable"),
        ]
        for exc, code, reason in cases:
            with self.subTest(reason=reason):
                self.socket.list_error = exc
                error = await self.failure(self.listed())
                self.assertEqual(error.code, code)
                self.assertEqual(error.details["core_read_reason"], reason)
                self.assertNotIn(SECRET, repr(error.details))

    async def test_unconfigured_provider_refuses(self):
        fresh = CoreDashboardProvider()
        self.assertFalse(fresh.configured)
        with self.assertRaises(DashboardProviderError):
            await fresh.list_dashboards_page(limit=5, cursor="", response_limit=LIMIT)

    async def test_anonymous_caller_is_refused_without_a_read(self):
        self.telemetry.caller_id = "anonymous"
        with self.assertRaises(Exception) as caught:
            await self.listed()
        self.assertEqual(getattr(caught.exception.code, "value", None), "provider_unavailable")
        self.assertEqual(self.socket.calls, [])


class ConfigTests(Base):
    async def test_storage_dashboard_returns_the_whole_body_and_hashes(self):
        result = await self.fetched()
        self.assertEqual(result.data["configuration"]["views"][0]["title"], "Home")
        self.assertEqual(len(result.data["config_hash"]), 16)
        self.assertEqual(len(result.data["engineering_config_hash"]), 64)
        self.assertTrue(result.data["configuration_returned"])
        self.assertGreater(result.data["estimated_serialized_size"], 0)
        self.assertEqual(result.completeness, "complete")
        self.assertEqual(result.metadata["dashboard_mode"], "storage")
        self.assertEqual(self.socket.calls[-1], ("batch", [{"type": "lovelace/config", "url_path": "synthetic-main"}]))

    async def test_force_reload_is_accepted_and_never_sent(self):
        await self.fetched(force_reload=True)
        for call in self.socket.calls:
            self.assertNotIn("force", repr(call))

    async def test_force_reload_must_be_a_bool(self):
        with self.assertRaises(ValueError):
            await self.fetched(force_reload="yes")

    async def test_default_dashboard_reads_no_list_and_sends_no_path(self):
        result = await self.fetched("default")
        self.assertEqual(result.data["configuration"]["title"], "Default")
        self.assertEqual(self.socket.calls, [("batch", [{"type": "lovelace/config"}])])

    async def test_unknown_dashboard_is_not_found(self):
        error = await self.failure(self.fetched("synthetic-missing"))
        self.assertEqual(error.code, ErrorCode.DASHBOARD_NOT_FOUND)
        self.assertEqual([call[0] for call in self.socket.calls], ["command"])

    async def test_internal_id_resolves_to_the_listed_path(self):
        self.socket.listing = [row("synthetic-main", id="internal_id")]
        result = await self.fetched("internal_id")
        self.assertEqual(result.data["url_path"], "synthetic-main")
        self.assertEqual(result.data["requested_url_path"], "internal_id")

    async def test_listed_dashboard_without_saved_config_is_a_stated_upstream_error(self):
        del self.socket.bodies["synthetic-main"]
        error = await self.failure(self.fetched())
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR)
        self.assertEqual(error.details["provider_failure_kind"], "saved_configuration_unavailable")
        self.assertEqual(error.details["dashboard_identity"], "exists")

    async def test_default_without_saved_config_has_no_identity_claim(self):
        del self.socket.bodies[None]
        error = await self.failure(self.fetched("default"))
        self.assertEqual(error.details["provider_failure_kind"], "saved_configuration_unavailable")
        self.assertNotIn("dashboard_identity", error.details)

    async def test_body_failures_keep_their_closed_code(self):
        self.socket.body_error = HomeAssistantTimeoutError()
        error = await self.failure(self.fetched())
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_TIMEOUT)
        self.socket.body_error = None
        self.socket.outcomes["synthetic-main"] = (False, "unknown_error")
        error = await self.failure(self.fetched())
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR)

    async def test_non_mapping_body_is_invalid_response(self):
        self.socket.outcomes["synthetic-main"] = (True, ["not", "a", "mapping"])
        error = await self.failure(self.fetched())
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_INVALID_RESPONSE)

    async def test_secret_in_the_body_is_redacted_and_the_read_is_partial(self):
        self.socket.bodies["synthetic-main"] = config(title=f"Token {TOKEN}")
        result = await self.fetched()
        self.assertNotIn(TOKEN, repr(result.data))
        self.assertEqual(result.completeness, "partial")
        self.assertIn("Dashboard content was sanitized or bounded and is not complete.", result.warnings)
        self.assertIn("redaction", result.metadata)

    async def test_view_and_card_selection(self):
        result = await self.fetched(view="home")
        self.assertEqual(result.data["configuration_scope"], "view")
        self.assertEqual(result.data["configuration"]["title"], "Home")
        card = await self.fetched(view=0, card_path="/cards/0")
        self.assertEqual(card.data["configuration_scope"], "card_path")
        self.assertEqual(card.data["configuration"]["type"], "markdown")

    async def test_unresolved_selection_is_refused_after_the_read_with_hashes(self):
        error = await self.failure(self.fetched(view="nowhere"), InvalidRequestError)
        self.assertEqual(error.details["failure_category"], "invalid_selection")
        self.assertTrue(error.details["core_dispatch_occurred"])
        self.assertFalse(error.details["upstream_dispatch_occurred"])
        self.assertIn("config_hash", error.details)

    async def test_oversized_body_is_refused_with_hashes_and_no_configuration(self):
        self.socket.bodies["synthetic-main"] = config(views=[{"title": "x" * 1500, "cards": []} for _ in range(40)])
        error = await self.failure(self.fetched(response_limit=20_000))
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE)
        self.assertFalse(error.details["configuration_returned"])
        self.assertGreater(error.details["estimated_serialized_size"], 20_000)
        self.assertEqual(len(error.details["engineering_config_hash"]), 64)

    async def test_hashes_match_for_the_same_body(self):
        first, second = await self.fetched(), await self.fetched()
        self.assertEqual(first.data["engineering_config_hash"], second.data["engineering_config_hash"])
        self.socket.bodies["synthetic-main"]["title"] = "Changed"
        third = await self.fetched()
        self.assertNotEqual(first.data["engineering_config_hash"], third.data["engineering_config_hash"])

    async def test_invalid_url_path_is_refused_before_any_read(self):
        for bad in ("", " x", "Has Space", "UPPER", "a/b"):
            with self.assertRaises(ValueError):
                await self.fetched(bad)
        self.assertEqual(self.socket.calls, [])


class YamlModeTests(Base):
    def setUp(self):
        super().setUp()
        self.socket.listing = [row("synthetic-yaml", mode="yaml", filename="ui-lovelace.yaml"), row("synthetic-main")]

    async def test_yaml_dashboard_is_read_as_its_file_and_never_from_core(self):
        self.yaml_result = yaml_result(config(title="From file"))
        result = await self.fetched("synthetic-yaml")
        self.assertEqual(result.data["configuration"]["title"], "From file")
        self.assertEqual(self.yaml_calls[0]["filename"], "ui-lovelace.yaml")
        self.assertEqual(self.yaml_calls[0]["known_secrets"], (SECRET, TOKEN))
        self.assertNotIn("batch", [call[0] for call in self.socket.calls])
        self.assertEqual(result.metadata["dashboard_mode"], "yaml")
        self.assertEqual(result.metadata["data_providers"], ["direct_ha_api", "mounted_configuration"])
        self.assertTrue(any("not resolved" in item for item in result.warnings))

    async def test_unread_names_and_reader_redactions_make_it_partial(self):
        self.yaml_result = yaml_result(
            config(), not_read=("secrets_yaml_not_opened",), limitations=("a limit",),
            redacted_field_count=2, redaction_categories=("secret",))
        result = await self.fetched("synthetic-yaml")
        self.assertEqual(result.completeness, "partial")
        self.assertIn("yaml not read: secrets_yaml_not_opened", result.warnings)
        self.assertEqual(result.metadata["redaction"]["redacted_field_count"], 2)

    async def test_reader_failure_is_a_closed_cause(self):
        self.yaml_result = yaml_result(None, outcome="source_failed", cause="missing", found=False)
        error = await self.failure(self.fetched("synthetic-yaml"))
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR)
        self.assertEqual(error.details["provider_failure_kind"], "yaml_file_unavailable")
        self.assertEqual(error.details["yaml_cause"], "missing")

    async def test_non_mapping_root_is_invalid_response(self):
        self.yaml_result = yaml_result(["a"])
        error = await self.failure(self.fetched("synthetic-yaml"))
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_INVALID_RESPONSE)

    async def test_yaml_row_without_a_file_name_is_not_read(self):
        self.socket.listing = [row("synthetic-yaml", mode="yaml")]
        error = await self.failure(self.fetched("synthetic-yaml"))
        self.assertEqual(error.details["yaml_cause"], "filename_missing")
        self.assertEqual(self.yaml_calls, [])

    async def test_a_storage_dashboard_never_reaches_the_file_reader(self):
        await self.fetched("synthetic-main")
        self.assertEqual(self.yaml_calls, [])


if __name__ == "__main__":
    unittest.main()
