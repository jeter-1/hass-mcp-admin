"""Native dashboard reads from Home Assistant Core (HAMCP-640).

``list_dashboards`` and ``get_dashboard_config`` read Core directly: the list
is ``lovelace/dashboards/list`` and a configuration is ``lovelace/config``,
both under ``core.dashboard_configuration_read`` through one
:class:`~..search.core_reads.CoreReadSession`. Nothing is delegated and there
is no fallback. The contract the public tools return is the one the delegated
reader returned: bounded and sanitized metadata, one exact configuration with
two verified hashes, the same view and card selection, the same
``response_too_large`` refusal and the same closed failure codes.

Differences from the delegated reader, each disclosed to the caller or in the
release notes:

- ``force_reload`` is accepted and has no effect. Core serves the stored
  configuration as it holds it and ``force`` is never sent.
- A dashboard in ``yaml`` mode is read as its file on the configuration mount
  (``search.config_files.read_native_yaml_file``), with ``!secret`` and
  ``!env_var`` named and never resolved. Core would return the resolved body.
- The default dashboard cannot be told apart from a YAML-mode default through
  Core's reads; its body is the one Core serves, redacted for the add-on's own
  secrets only.
- The delegated reader's 9.2.0 withheld-field counters and its reviewed
  warning templates are not produced.

The pure helpers (selection, hashing, size estimate, paging) are the delegated
provider's own, imported so the two cannot drift.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Callable

from .. import paging
from ..errors import DashboardProviderError, GovernanceError, InvalidRequestError
from ..observability import METRICS
from ..sanitization import RedactionTally, sanitize_untrusted_data
from ..search import config_files, core_contracts as c
from .upstream_dashboard import (
    CANONICAL_DASHBOARD_PATH,
    DASHBOARD_LIST_CURSORS,
    RESPONSE_ENVELOPE_RESERVE,
    DashboardProviderResult,
    _ERROR_CODES,
    _SelectionRefusal,
    _engineering_config_hash,
    _estimated_configuration_response_size,
    _merge_tally,
    _normalized_category,
    _parse_selection_card_path,
    _select_configuration,
    _upstream_config_hash,
    _validate_dashboard_url_path,
    _validate_selection_view,
)


PROVIDER_ID = "direct_ha_api"
DEFAULT_DASHBOARD = "default"
SESSION_READS = ("dashboards", "dashboard_config")
# A read failure's closed reason, as the category the public failure carries.
_REASON_CATEGORY = {
    "permission_failure": "authentication_failed",
    "timeout": "timeout",
    "home_assistant_unavailable": "connection_failed",
    "source_unavailable": "connection_failed",
    "command_failed": "upstream_error",
    "invalid_response": "invalid_response",
    "inventory_bound_exceeded": "response_too_large",
}
_METADATA_KEYS = ("id", "title", "icon", "show_in_sidebar", "require_admin", "mode")
_MAX_FIELD_CHARS = 256
_MAX_FILENAME_CHARS = 255
_MAX_WARNINGS = 20
_MAX_LIMITATIONS = 8


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class CoreDashboardProvider:
    """The two public dashboard reads, answered by Core itself."""

    def __init__(self) -> None:
        self._session_factory: Callable[[tuple[str, ...]], Any] | None = None
        self._known_secrets: tuple[str, ...] = ()
        self._yaml_reader: Callable[..., Any] = config_files.read_native_yaml_file

    def configure(
        self,
        settings,
        session_factory: Callable[[tuple[str, ...]], Any],
        *,
        yaml_reader: Callable[..., Any] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._known_secrets = tuple(
            dict.fromkeys(s for s in (settings.access_secret, settings.ha_token) if s)
        )
        self._yaml_reader = yaml_reader or config_files.read_native_yaml_file

    @property
    def configured(self) -> bool:
        return self._session_factory is not None

    @property
    def known_secrets(self) -> tuple[str, ...]:
        return self._known_secrets

    def _session(self):
        if self._session_factory is None:
            self._raise("not_configured", dispatched=False)
        # An unavailable Core authority is the closed CoreReadError, which
        # keeps its own public code.
        return self._session_factory(SESSION_READS)

    # ------------------------------------------------------------------ list

    async def list_dashboards_page(
        self, *, limit: int, cursor: str, response_limit: int
    ) -> DashboardProviderResult:
        return await self._accounted(
            self._list_dashboards_page(
                limit=limit, cursor=cursor, response_limit=response_limit
            )
        )

    async def _list_dashboards_page(
        self, *, limit: int, cursor: str, response_limit: int
    ) -> DashboardProviderResult:
        """One page of the dashboard inventory, in ``url_path`` order.

        The cursor is checked before the read and the set digest after it, so
        a refusal keeps its own code. A page is partial for a redacted or
        malformed row, while rows remain, and when a row was omitted.
        """

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer from 1 through 200")
        codec = DASHBOARD_LIST_CURSORS
        fingerprint = codec.fingerprint({})
        position = paging.open_cursor(codec, cursor, fingerprint)
        rows, malformed, shared = await self._listed_rows()
        digest = paging.set_digest(codec, [row["url_path"] for row, _tally in rows])
        try:
            offset = position.require_set(codec, digest, len(rows))
        except GovernanceError as exc:
            raise GovernanceError(
                exc.code, details={**exc.details, "core_dispatch_occurred": True}
            ) from None
        window = rows[offset : offset + limit]
        page = paging.fill_page(
            [row for row, _tally in window],
            codec=codec,
            query=fingerprint,
            digest=digest,
            offset=offset,
            total=len(rows),
            row_key="dashboards",
            identity="url_path",
            budget=response_limit - RESPONSE_ENVELOPE_RESERVE,
        )
        omitted = page.get("omitted_ids", [])
        page["truncated"] = page["has_more"] or bool(omitted)
        redactions = RedactionTally()
        _merge_tally(redactions, shared)
        for _row, tally in window[: len(page["dashboards"]) + len(omitted)]:
            _merge_tally(redactions, tally)
        warnings: list[str] = []
        if malformed:
            warnings.append(f"{malformed} malformed dashboard metadata item(s) were omitted.")
        if page["page_limit_reason"] == "limit":
            warnings.append("The dashboard inventory was bounded by the requested limit.")
        elif page["page_limit_reason"] == "response_size_limit":
            warnings.append(
                "The dashboard inventory page was bounded by the response size "
                "limit; more dashboards remain."
            )
        if omitted:
            warnings.append(
                f"{len(omitted)} dashboard(s) too large for any page were omitted "
                "and are named in omitted_ids."
            )
        if redactions.applied:
            warnings.append(
                "Sensitive dashboard metadata was redacted; the inventory is not complete."
            )
        completeness = (
            "partial" if page["truncated"] or malformed or redactions.applied else "complete"
        )
        metadata = self._metadata(completeness)
        if redactions.applied:
            metadata["redaction"] = redactions.summary()
        return DashboardProviderResult(
            data=page,
            warnings=warnings[:_MAX_WARNINGS],
            metadata=metadata,
            completeness=completeness,
            provider_authority=None,
        )

    async def _listed_rows(
        self,
    ) -> tuple[list[tuple[dict[str, Any], RedactionTally]], int, RedactionTally]:
        """Core's rows, each normalized and sorted; the count of unusable rows.

        The redactions of an unusable row are shared by every page.
        """

        result = await self._session().dashboard_rows()
        if result.status == c.UNAVAILABLE:
            self._read_failed(result.reason)
        rows: list[tuple[dict[str, Any], RedactionTally]] = []
        seen: set[str] = set()
        shared = RedactionTally()
        malformed = result.dropped
        for item in result.value:
            tally = RedactionTally()
            safe = self._dashboard_metadata(item, tally)
            if safe is None or safe["url_path"] in seen:
                malformed += 1
                _merge_tally(shared, tally)
                continue
            seen.add(safe["url_path"])
            rows.append((safe, tally))
        rows.sort(key=lambda entry: entry[0]["url_path"])
        return rows, malformed, shared

    # ---------------------------------------------------------------- config

    async def get_dashboard_config(
        self,
        *,
        url_path: str,
        force_reload: bool,
        response_limit: int,
        view: int | str | None = None,
        card_path: str | None = None,
    ) -> DashboardProviderResult:
        return await self._accounted(
            self._get_dashboard_config(
                url_path=url_path,
                force_reload=force_reload,
                response_limit=response_limit,
                view=view,
                card_path=card_path,
            )
        )

    async def _get_dashboard_config(
        self,
        *,
        url_path: str,
        force_reload: bool,
        response_limit: int,
        view: int | str | None = None,
        card_path: str | None = None,
    ) -> DashboardProviderResult:
        _validate_dashboard_url_path(url_path)
        if not isinstance(force_reload, bool):
            raise ValueError("force_reload must be a boolean")
        _validate_selection_view(view)
        card_path_parts = _parse_selection_card_path(card_path, view)

        body = await self._body(url_path)
        config = body["config"]
        try:
            config_hash = _upstream_config_hash(config)
            engineering_hash = _engineering_config_hash(config)
        except (TypeError, ValueError, OverflowError):
            self._raise(
                "invalid_response",
                details={"hash_validation": "configuration_not_json"},
            )
        sanitation = sanitize_untrusted_data(
            config,
            known_secrets=self._known_secrets,
            max_string=max(2_000, min(response_limit // 2, 20_000)),
        )
        safe_config = sanitation.value
        redactions = RedactionTally()
        redactions.add(sanitation)
        redactions.redacted_field_count += body["redacted"]
        redactions.categories.update(body["categories"])
        warnings = list(body["warnings"])
        completeness = "partial" if body["partial"] else "complete"
        if (
            sanitation.failed_closed
            or sanitation.truncated_field_count
            or redactions.applied
        ):
            completeness = "partial"
            warnings.append("Dashboard content was sanitized or bounded and is not complete.")
        metadata = self._metadata(completeness)
        metadata["dashboard_mode"] = body["mode"]
        if body["mode"] == "yaml":
            metadata["data_providers"] = ["direct_ha_api", "mounted_configuration"]
        canonical = body["url_path"]
        data: dict[str, Any] = {
            "url_path": canonical,
            "configuration": safe_config,
            "config_hash": config_hash,
            "engineering_config_hash": engineering_hash,
            "estimated_serialized_size": 0,
            "configuration_returned": True,
        }
        selection_details: dict[str, Any] = {}
        if view is not None:
            selected = _select_configuration(safe_config, view, card_path_parts)
            if isinstance(selected, _SelectionRefusal):
                details: dict[str, Any] = {
                    "provider": PROVIDER_ID,
                    "failure_category": "invalid_selection",
                    "completeness": "unavailable",
                    "upstream_dispatch_occurred": False,
                    "core_dispatch_occurred": True,
                    "selection_failure": selected.reason,
                    "config_hash": config_hash,
                    "engineering_config_hash": engineering_hash,
                }
                if selected.part is not None:
                    details["unresolved_part"] = selected.part
                raise InvalidRequestError(details=details)
            subtree, selection, view_index = selected
            selection_details = {
                "configuration_scope": "card_path" if card_path_parts else "view",
                "selection": selection,
            }
            data["configuration"] = subtree
            data.update(selection_details)
            data["view_index"] = view_index
        if canonical != url_path:
            data["requested_url_path"] = url_path
        metadata["completeness"] = completeness
        if redactions.applied:
            metadata["redaction"] = redactions.summary()
        warnings = warnings[:_MAX_WARNINGS]
        estimated = _estimated_configuration_response_size(data, warnings, metadata)
        if estimated > response_limit:
            self._raise(
                "response_too_large",
                details={
                    "config_hash": config_hash,
                    "engineering_config_hash": engineering_hash,
                    "estimated_serialized_size": estimated,
                    "response_limit": response_limit,
                    "configuration_returned": False,
                    **selection_details,
                },
            )
        data["estimated_serialized_size"] = estimated
        return DashboardProviderResult(
            data=data,
            warnings=warnings,
            metadata=metadata,
            completeness=completeness,
            provider_authority=None,
        )

    async def _body(self, requested: str) -> dict[str, Any]:
        """One dashboard's whole configuration and how it was read.

        ``config`` is the mapping as read; ``redacted`` and ``categories``
        carry a file read's own redactions. A dashboard whose row Core lists
        as ``yaml`` is read from its file, never from Core.
        """

        session = self._session()
        row = None
        if requested != DEFAULT_DASHBOARD:
            listed = await session.dashboard_rows()
            if listed.status == c.UNAVAILABLE:
                self._read_failed(listed.reason)
            row = self._find_row(listed.value, requested)
            if row is None:
                self._raise(
                    "dashboard_not_found",
                    details={"provider_response_received": True},
                )
        path = DEFAULT_DASHBOARD if row is None else row["url_path"]
        if row is not None and row.get("mode") == "yaml":
            return await self._yaml_body(row, path)
        target = None if row is None else path
        result = await session.dashboard_body(target)
        if result.status == c.UNAVAILABLE:
            self._read_failed(result.reason)
        if result.items.get(target) == "not_found":
            details: dict[str, Any] = {
                "provider_response_received": True,
                "provider_failure_kind": "saved_configuration_unavailable",
                "upstream_action": "get",
                "saved_configuration": "unavailable",
            }
            if row is not None:
                details["dashboard_identity"] = "exists"
            self._raise("upstream_error", details=details)
        return {
            "config": result.value, "url_path": path, "mode": "storage",
            "redacted": 0, "categories": (), "partial": False, "warnings": [],
        }

    async def _yaml_body(self, row: dict[str, Any], path: str) -> dict[str, Any]:
        filename = row.get("filename")
        if type(filename) is not str or not filename or len(filename) > _MAX_FILENAME_CHARS:
            self._raise(
                "upstream_error",
                details={
                    "provider_failure_kind": "yaml_file_unavailable",
                    "yaml_cause": "filename_missing",
                },
            )
        result = await asyncio.to_thread(
            self._yaml_reader, filename=filename, known_secrets=self._known_secrets
        )
        if result.outcome == "source_failed" or not result.found:
            self._raise(
                "upstream_error",
                details={
                    "provider_failure_kind": "yaml_file_unavailable",
                    "yaml_cause": result.cause if type(result.cause) is str else "unreadable",
                },
            )
        if type(result.value) is not dict:
            self._raise("invalid_response", details={"provider_failure_kind": "yaml_file_shape"})
        warnings = [
            "This dashboard is in YAML mode and was read from its file on the "
            "configuration mount; !secret and !env_var values are not resolved."
        ]
        warnings.extend(f"yaml read limitation: {item}" for item in result.limitations[:_MAX_LIMITATIONS])
        warnings.extend(f"yaml not read: {name}" for name in result.not_read)
        return {
            "config": result.value, "url_path": path, "mode": "yaml",
            "redacted": result.redacted_field_count,
            "categories": result.redaction_categories,
            "partial": bool(result.partial or result.not_read or result.sanitization_failed),
            "warnings": warnings,
        }

    @staticmethod
    def _find_row(rows, requested: str) -> dict[str, Any] | None:
        for key in ("url_path", "id"):
            matches = [row for row in rows if row.get(key) == requested]
            if len(matches) == 1:
                return matches[0]
        return None

    # --------------------------------------------------------------- helpers

    def _dashboard_metadata(
        self, value: Any, redactions: RedactionTally | None = None
    ) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        path = value.get("url_path")
        if not isinstance(path, str) or not CANONICAL_DASHBOARD_PATH.fullmatch(path):
            return None
        if self._safe_string(path, _MAX_FIELD_CHARS) != path:
            return None
        output: dict[str, Any] = {"url_path": path}
        keys = _METADATA_KEYS + (("filename",) if value.get("mode") == "yaml" else ())
        for key in keys:
            if key not in value:
                continue
            sanitation = sanitize_untrusted_data(
                value[key], known_secrets=self._known_secrets, max_string=_MAX_FIELD_CHARS
            )
            if redactions is not None:
                redactions.add(sanitation)
            safe = sanitation.value
            if safe is None or isinstance(safe, (str, bool, int, float)):
                output[key] = safe
        return output

    def _safe_string(self, value: Any, max_chars: int) -> str:
        result = sanitize_untrusted_data(
            str(value), known_secrets=self._known_secrets, max_string=max_chars
        )
        return str(result.value)

    @staticmethod
    def _metadata(completeness: str) -> dict[str, Any]:
        return {
            "provider": "engineering",
            "data_providers": [PROVIDER_ID],
            "source_timestamp": _utc_now(),
            "completeness": completeness,
            "upstream_dispatch_occurred": False,
            "fallback_occurred": False,
            "content_is_untrusted_data": True,
        }

    async def _accounted(self, read: Any) -> DashboardProviderResult:
        """Record the provider result of a read that reached Core.

        Matches the delegated reader's accounting: a result counts with its
        own completeness, a missing dashboard is an expected outcome and
        counts as complete, and any other failure after dispatch is failed.
        A refusal before Core was asked (arguments, cursor, configuration)
        records nothing.
        """

        try:
            result = await read
        except (DashboardProviderError, GovernanceError, InvalidRequestError) as exc:
            if exc.details.get("core_dispatch_occurred") is True:
                if exc.details.get("failure_category") == "dashboard_not_found":
                    METRICS.record_classified_outcome("dashboard_not_found")
                    METRICS.record_provider_result(PROVIDER_ID, "complete", dispatched=True)
                else:
                    METRICS.record_provider_result(PROVIDER_ID, "failed", dispatched=True)
            raise
        METRICS.record_provider_result(PROVIDER_ID, result.completeness, dispatched=True)
        return result

    def _read_failed(self, reason: str | None) -> None:
        category = _REASON_CATEGORY.get(reason or "", "upstream_error")
        self._raise(
            category,
            details={"core_read_reason": reason if reason in _REASON_CATEGORY else "unknown"},
        )

    def _raise(
        self,
        category: str,
        *,
        dispatched: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        category = _normalized_category(category)
        safe = {
            "provider": PROVIDER_ID,
            "failure_category": category,
            "completeness": "unavailable",
            "upstream_dispatch_occurred": False,
            "core_dispatch_occurred": dispatched,
        }
        if details:
            safe.update(details)
        raise DashboardProviderError(_ERROR_CODES[category], details=safe)


class GovernedDashboardProvider:
    """The governed dashboard path's provider until HAMCP-641.

    The governed update pre-read, apply and read-back still go to the
    delegated upstream provider; every attribute not named here is the
    upstream provider's. ``native`` is the Core reader, which the metadata
    plan's content fingerprint reads (HAMCP-640). HAMCP-641 moves the rest.
    """

    def __init__(self, upstream: Any, native: CoreDashboardProvider) -> None:
        self._upstream = upstream
        self.native = native

    def __getattr__(self, name: str) -> Any:
        return getattr(self._upstream, name)


CORE_DASHBOARD = CoreDashboardProvider()
