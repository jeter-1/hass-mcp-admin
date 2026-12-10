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
    error_definition,
    InvalidRequestError,
)
from ha_mcp_engineering.providers.core_dashboard import (  # noqa: E402
    CoreDashboardProvider,
)
from ha_mcp_engineering.observability import METRICS  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402

from hamcp640_support import (  # noqa: E402
    LIMIT, NOW, SECRET, TOKEN, Core, Socket, config, row,
)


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

    async def test_default_dashboard_reads_the_list_first_and_sends_no_path(self):
        result = await self.fetched("default")
        self.assertEqual(result.data["configuration"]["title"], "Default")
        self.assertEqual(result.metadata["dashboard_mode"], "storage")
        self.assertEqual(self.socket.calls, [
            ("command", {"type": "lovelace/dashboards/list"}),
            ("batch", [{"type": "lovelace/config"}]),
        ])

    async def test_unknown_dashboard_is_not_found(self):
        error = await self.failure(self.fetched("synthetic-missing"))
        self.assertEqual(error.code, ErrorCode.DASHBOARD_NOT_FOUND)
        self.assertEqual([call[0] for call in self.socket.calls], ["command"])

    async def test_internal_id_resolves_to_the_listed_path(self):
        self.socket.listing = [row("synthetic-main", id="internal_id")]
        result = await self.fetched("internal_id")
        self.assertEqual(result.data["url_path"], "synthetic-main")
        self.assertEqual(result.data["requested_url_path"], "internal_id")

    async def test_listed_dashboard_without_saved_config_is_a_stated_closed_reason(self):
        del self.socket.bodies["synthetic-main"]
        error = await self.failure(self.fetched())
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_NO_SAVED_CONFIGURATION)
        self.assertFalse(error_definition(error.code).retryable)
        self.assertEqual(error.details["provider_failure_kind"], "saved_configuration_unavailable")
        self.assertEqual(error.details["failure_category"], "no_saved_configuration")
        self.assertEqual(error.details["dashboard_identity"], "exists")

    async def test_default_without_saved_config_is_not_retryable_and_has_no_identity_claim(self):
        del self.socket.bodies[None]
        error = await self.failure(self.fetched("default"))
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_NO_SAVED_CONFIGURATION)
        self.assertFalse(error_definition(error.code).retryable)
        self.assertEqual(error.details["provider_failure_kind"], "saved_configuration_unavailable")
        self.assertEqual(error.details["saved_configuration"], "unavailable")
        self.assertNotIn("dashboard_identity", error.details)
        self.assertNotEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR)

    def test_no_saved_configuration_wording_blames_neither_upstream_nor_ha_mcp(self):
        message = error_definition(ErrorCode.UPSTREAM_DASHBOARD_NO_SAVED_CONFIGURATION).message
        self.assertEqual(
            message,
            "Home Assistant has no saved configuration for this dashboard (it may be auto-generated).")
        for word in ("upstream", "ha-mcp", "failed"):
            self.assertNotIn(word, message.lower())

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


RESOLVED = "synthetic-resolved-secret-value-640"


class DefaultDashboardModeTests(Base):
    """HAMCP-640 R1-01: the default dashboard's mode comes from the list.

    Core serves a listed ``lovelace`` dashboard in the default's place, and a
    YAML one has its ``!secret`` tags resolved by Core. The default is read
    only after the list says what it is, and never from Core's body when that
    cannot be established.
    """

    def setUp(self):
        super().setUp()
        self.socket.bodies[None] = config(title="Default", views=[
            {"title": "Home", "cards": [{"type": "markdown", "content": f"wifi {RESOLVED}"}]}])

    def batches(self):
        return [call for call in self.socket.calls if call[0] == "batch"]

    async def test_a_listed_yaml_lovelace_row_is_read_as_its_file_and_never_from_core(self):
        self.socket.listing = [row("lovelace", mode="yaml", filename="ui-lovelace.yaml"), row("synthetic-main")]
        self.yaml_result = yaml_result(config(title="From file", views=[
            {"title": "Home", "cards": [{"type": "markdown", "content": "wifi !secret wifi_key"}]}]))
        result = await self.fetched("default")
        self.assertEqual(result.metadata["dashboard_mode"], "yaml")
        self.assertEqual(result.data["configuration"]["title"], "From file")
        self.assertEqual(result.data["url_path"], "default")
        self.assertEqual(self.yaml_calls[0]["filename"], "ui-lovelace.yaml")
        self.assertEqual(self.batches(), [])
        self.assertNotIn(RESOLVED, repr(result.data) + repr(result.metadata) + repr(result.warnings))
        self.assertTrue(any("not resolved" in item for item in result.warnings))

    async def test_a_storage_default_with_a_secret_looking_value_is_read_like_any_storage_dashboard(self):
        # A value under a non-secret key is the dashboard's own content. The
        # default is treated exactly as a listed storage dashboard holding it.
        self.socket.bodies["synthetic-main"] = copy.deepcopy(self.socket.bodies[None])
        listed = await self.fetched("synthetic-main")
        default = await self.fetched("default")
        self.assertEqual(default.metadata["dashboard_mode"], "storage")
        self.assertEqual(default.data["configuration"], listed.data["configuration"])
        self.assertEqual(self.yaml_calls, [])

    async def test_a_listed_storage_lovelace_row_is_read_from_core_without_a_path(self):
        self.socket.listing = [row("lovelace"), row("synthetic-main")]
        result = await self.fetched("default")
        self.assertEqual(result.metadata["dashboard_mode"], "storage")
        self.assertEqual(self.batches(), [("batch", [{"type": "lovelace/config"}])])
        self.assertEqual(self.yaml_calls, [])

    async def test_a_failed_list_read_refuses_with_a_named_reason_and_reads_no_body(self):
        self.socket.list_error = HomeAssistantUnavailableError("synthetic outage")
        error = await self.failure(self.fetched("default"))
        self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_CONNECTION_FAILED)
        self.assertEqual(error.details["core_read_reason"], "home_assistant_unavailable")
        self.assertEqual(self.batches(), [])
        self.assertEqual(self.yaml_calls, [])
        self.assertNotIn(RESOLVED, repr(error.details))

    async def test_a_yaml_lovelace_row_without_a_file_is_refused_and_not_read_from_core(self):
        self.socket.listing = [row("lovelace", mode="yaml")]
        error = await self.failure(self.fetched("default"))
        self.assertEqual(error.details["yaml_cause"], "filename_missing")
        self.assertEqual(self.batches(), [])

    async def test_a_mode_that_cannot_be_established_is_refused_and_never_read_from_core(self):
        cases = {
            "duplicate_lovelace_rows": [row("lovelace", mode="yaml", filename="a.yaml"), row("lovelace")],
            "mode_not_stated": [row("lovelace", mode="strategy")],
            "list_rows_unusable": ["not-a-row", row("synthetic-main")],
        }
        for cause, listing in cases.items():
            with self.subTest(cause=cause):
                self.socket.calls.clear()
                self.socket.listing = listing
                error = await self.failure(self.fetched("default"))
                self.assertEqual(error.code, ErrorCode.UPSTREAM_DASHBOARD_INVALID_RESPONSE)
                self.assertEqual(error.details["provider_failure_kind"], "default_dashboard_mode_undetermined")
                self.assertEqual(error.details["default_mode_cause"], cause)
                self.assertFalse(error.details["configuration_returned"])
                self.assertEqual(self.batches(), [])
                self.assertEqual(self.yaml_calls, [])

    async def test_a_dropped_row_does_not_refuse_a_default_found_in_the_rest_of_the_list(self):
        self.socket.listing = ["not-a-row", row("lovelace")]
        result = await self.fetched("default")
        self.assertEqual(result.metadata["dashboard_mode"], "storage")

    async def test_the_analysis_read_of_the_default_follows_the_same_rule(self):
        from ha_mcp_engineering.clients.dashboard_analysis import CollectionBudget
        from ha_mcp_engineering.dashboard_analysis import contracts as ac

        async def analysed():
            budget = CollectionBudget()
            return budget, await self.provider.get_analysis_configuration(
                url_path="lovelace", authorize=lambda: None, budget=budget)

        self.socket.listing = [row("lovelace", mode="yaml", filename="ui-lovelace.yaml")]
        self.yaml_result = yaml_result(config(title="From file"), not_read=("secrets_yaml_not_opened",))
        budget, data = await analysed()
        self.assertEqual(data["configuration"]["title"], "From file")
        self.assertTrue(data["partial"])
        self.assertEqual(self.batches(), [])
        self.assertEqual(budget.requests, 1)
        self.assertNotIn(RESOLVED, repr(data))

        self.socket.calls.clear()
        self.socket.list_error = HomeAssistantUnavailableError("synthetic outage")
        with self.assertRaises(ac.AnalysisError) as caught:
            await analysed()
        self.assertEqual(caught.exception.reason, "source_unavailable")
        self.assertEqual(self.batches(), [])

        self.socket.list_error = None
        self.socket.listing = [row("lovelace", mode="strategy")]
        with self.assertRaises(ac.AnalysisError) as caught:
            await analysed()
        self.assertEqual(caught.exception.reason, "malformed_response")
        self.assertEqual(self.batches(), [])


class AnalysisTests(Base):
    """The analysis surface's read: the public read's body, bounded and hashed."""

    def setUp(self):
        super().setUp()
        from ha_mcp_engineering.clients.dashboard_analysis import CollectionBudget
        from ha_mcp_engineering.dashboard_analysis import contracts as ac

        self.ac = ac
        self.budget = CollectionBudget()
        self.authorized = 0

    def authorize(self):
        self.authorized += 1

    async def analysed(self, url_path, authorize=None):
        return await self.provider.get_analysis_configuration(
            url_path=url_path, authorize=authorize or self.authorize, budget=self.budget)

    async def refused(self, url_path, authorize=None):
        with self.assertRaises(self.ac.AnalysisError) as caught:
            await self.analysed(url_path, authorize)
        return caught.exception.reason

    async def test_a_listed_dashboard_is_the_exact_body_with_both_hashes_and_two_requests(self):
        data = await self.analysed("synthetic-main")
        self.assertEqual(data["configuration"], config())
        self.assertFalse(data["partial"])
        self.assertTrue(data["config_hash"] and data["engineering_config_hash"])
        self.assertNotIn("size", data)
        self.assertEqual(self.budget.requests, 2)
        self.assertGreater(self.budget.bytes, 0)
        self.assertEqual([call[0] for call in self.socket.calls], ["command", "batch"])
        self.assertGreaterEqual(self.authorized, 3)

    async def test_the_lovelace_alias_is_the_default_dashboard_in_two_requests(self):
        data = await self.analysed("lovelace")
        self.assertEqual(data["configuration"]["title"], "Default")
        self.assertEqual(self.budget.requests, 2)
        self.assertEqual([call[0] for call in self.socket.calls], ["command", "batch"])
        self.assertNotIn("url_path", self.socket.calls[1][1][0])

    async def test_a_yaml_dashboard_is_its_file_and_an_incomplete_read_is_partial(self):
        self.socket.listing = [row("synthetic-yaml", mode="yaml", filename="ui-lovelace.yaml")]
        self.yaml_result = yaml_result(config(title="From file"), not_read=("secrets_yaml_not_opened",))
        data = await self.analysed("synthetic-yaml")
        self.assertEqual(data["configuration"]["title"], "From file")
        self.assertTrue(data["partial"])
        self.assertEqual([call[0] for call in self.socket.calls], ["command"])
        self.assertEqual(self.budget.requests, 1)

    async def test_an_unknown_dashboard_is_a_closed_reason_and_its_request_is_still_counted(self):
        self.assertEqual(await self.refused("synthetic-missing"), "source_rejected")
        self.assertEqual(self.budget.requests, 1)
        self.assertEqual(self.budget.bytes, 0)

    async def test_a_dashboard_without_a_saved_config_is_a_closed_source_rejection(self):
        del self.socket.bodies[None]
        self.assertEqual(await self.refused("lovelace"), "source_rejected")
        del self.socket.bodies["synthetic-main"]
        self.assertEqual(await self.refused("synthetic-main"), "source_rejected")

    async def test_a_core_failure_is_a_closed_reason_never_the_core_text(self):
        self.socket.list_error = HomeAssistantUnavailableError("synthetic outage text")
        reason = await self.refused("synthetic-main")
        self.assertIn(reason, {"source_unavailable", "authority_unavailable"})
        self.assertNotIn("synthetic outage text", reason)

    async def test_a_body_that_is_not_a_dashboard_shape_is_malformed(self):
        self.socket.bodies["synthetic-main"] = {"title": "no views"}
        self.assertEqual(await self.refused("synthetic-main"), "malformed_response")

    async def test_a_body_over_the_decode_bound_is_a_response_limit(self):
        self.socket.bodies["synthetic-main"] = config(
            title="x" * (self.ac.DASHBOARD_BYTES + 1_000))
        self.assertEqual(await self.refused("synthetic-main"), "response_limit")

    async def test_an_invalid_path_is_refused_before_any_read(self):
        self.assertEqual(await self.refused("../escape"), "invalid_arguments")
        self.assertEqual(self.socket.calls, [])

    async def test_a_drifted_authority_stops_the_read_and_returns_no_configuration(self):
        calls = []

        def authorize():
            calls.append(1)
            if len(calls) == 2:
                raise self.ac.AnalysisError("authority_drift")

        self.assertEqual(await self.refused("synthetic-main", authorize), "authority_drift")

    async def test_the_collection_budget_is_charged_the_serialized_size(self):
        await self.analysed("lovelace")
        first = self.budget.bytes
        await self.analysed("lovelace")
        self.assertEqual(self.budget.bytes, first * 2)


class DependencyListTests(unittest.IsolatedAsyncioTestCase):
    """The dependency index's dashboard list: Core rows plus the default dashboard."""

    def setUp(self):
        from ha_mcp_engineering.dashboard_analysis.dependency_reader import _Session

        self.requested: list = []
        self.rows: list = []
        self.completeness = "complete"
        test = self

        class Dashboards:
            async def list_dashboards_page(self, *, limit, cursor, response_limit):
                test.requested.append(limit)
                return SimpleNamespace(
                    data={"dashboards": test.rows, "truncated": False}, completeness=test.completeness)

        self.reader = SimpleNamespace(
            dashboards=Dashboards(), known_secrets=(SECRET, TOKEN), audit=None,
            _identity=lambda: "synthetic-identity", _expected=None)
        self.session = _Session(self.reader, SimpleNamespace(caller_id="synthetic", request_id="parent"),
                                lambda: True)

    async def test_the_default_dashboard_is_added_because_core_does_not_list_it(self):
        self.rows = [row("synthetic-main")]
        listed = await self.session.list(10)
        self.assertEqual([entry["url_path"] for entry in listed["dashboards"]], ["synthetic-main", "lovelace"])
        self.assertFalse(listed["partial"])
        self.assertEqual(self.reader._expected, "synthetic-identity")

    async def test_an_empty_core_list_still_names_the_default_dashboard(self):
        listed = await self.session.list(10)
        self.assertEqual([entry["url_path"] for entry in listed["dashboards"]], ["lovelace"])
        self.assertFalse(listed["partial"])

    async def test_a_listed_lovelace_row_is_not_duplicated(self):
        self.rows = [row("lovelace"), row("synthetic-main")]
        listed = await self.session.list(10)
        self.assertEqual([entry["url_path"] for entry in listed["dashboards"]].count("lovelace"), 1)

    async def test_one_core_row_less_is_requested_so_the_bound_still_holds(self):
        for limit, requested in ((50, 49), (2, 1), (1, 1)):
            with self.subTest(limit=limit):
                self.requested.clear()
                await self.session.list(limit)
                self.assertEqual(self.requested, [requested])

    async def test_an_unusable_or_secret_named_row_is_dropped_and_makes_the_list_partial(self):
        self.rows = [row("synthetic-main"), row(f"synthetic-{SECRET}"), {"url_path": 7}, "not-a-row"]
        listed = await self.session.list(10)
        self.assertEqual([entry["url_path"] for entry in listed["dashboards"]], ["synthetic-main", "lovelace"])
        self.assertTrue(listed["partial"])
        self.assertNotIn(SECRET, repr(listed))

    async def test_a_partial_core_list_is_partial(self):
        self.rows = [row("synthetic-main")]
        self.completeness = "partial"
        self.assertTrue((await self.session.list(10))["partial"])


class ProviderAccountingTests(Base):
    """Native reads are counted per Core request, as every native reader is."""

    def setUp(self):
        super().setUp()
        METRICS.reset()
        self.addCleanup(METRICS.reset)

    def counts(self):
        return (
            METRICS.provider_requests["direct_ha_api"],
            METRICS.provider_successes["direct_ha_api"],
            METRICS.provider_failures["direct_ha_api"],
        )

    async def test_successful_reads_count_as_successes(self):
        await self.listed()
        self.assertEqual(self.counts(), (1, 1, 0))
        await self.fetched()
        # One list request to resolve the dashboard and one configuration read.
        self.assertEqual(self.counts(), (3, 3, 0))

    async def test_a_core_failure_counts_as_a_failure(self):
        self.socket.body_error = HomeAssistantTimeoutError("synthetic")
        await self.failure(self.fetched())
        self.assertEqual(self.counts(), (2, 1, 1))

    async def test_a_missing_dashboard_is_an_expected_outcome(self):
        await self.failure(self.fetched("synthetic-missing"))
        self.assertEqual(self.counts(), (1, 1, 0))

    async def test_a_refusal_before_core_is_asked_records_nothing(self):
        with self.assertRaises(ValueError):
            await self.fetched(force_reload="yes")
        with self.assertRaises(ValueError):
            await self.listed(limit=0)
        self.assertEqual(self.counts(), (0, 0, 0))

    async def test_an_unconfigured_provider_records_nothing(self):
        provider = CoreDashboardProvider()
        with self.assertRaises(DashboardProviderError):
            await provider.get_dashboard_config(
                url_path="synthetic-main", force_reload=False, response_limit=LIMIT
            )
        self.assertEqual(self.counts(), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
