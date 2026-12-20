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
- The default dashboard is read after the list. A listed ``lovelace`` row in
  YAML mode is read as its file, like any YAML dashboard; with no such row
  Core's own body is the storage one. A list that cannot be read, or a
  ``lovelace`` row whose mode cannot be established, is refused: Core's
  resolved body is never the fallback.
- The delegated reader's 9.2.0 withheld-field counters and its reviewed
  warning templates are not produced.

The pure helpers (selection, hashing, size estimate, paging) are the delegated
provider's own, imported so the two cannot drift.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import re
from datetime import datetime, timezone
from typing import Any, Callable

from ..bulk_executor import run_bulk
from .. import paging
from ..errors import (
    AuthorizationError,
    DashboardProviderError,
    ErrorCode,
    GovernanceError,
    HomeAssistantApiError,
    InvalidRequestError,
)
from ..models.responses import _compact_json
from ..observability import METRICS
from ..request_context import current_telemetry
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
# The largest single Core WebSocket frame Engineering accepts (aiohttp's
# default for a connection that sets no ``max_msg_size``). A larger
# ``lovelace/config`` frame is refused by Engineering, not by Home Assistant.
CORE_FRAME_LIMIT_BYTES = 4 * 1024 * 1024
# A read failure's closed reason, as the category the public failure carries.
_REASON_CATEGORY = {
    "permission_failure": "authentication_failed",
    "timeout": "timeout",
    "home_assistant_unavailable": "connection_failed",
    "source_unavailable": "connection_failed",
    "command_failed": "upstream_error",
    "response_too_large": "response_too_large",
    "invalid_response": "invalid_response",
    "inventory_bound_exceeded": "response_too_large",
}
_METADATA_KEYS = ("id", "title", "icon", "show_in_sidebar", "require_admin", "mode")
_MAX_FIELD_CHARS = 256
_MAX_FILENAME_CHARS = 255
_MAX_WARNINGS = 20
_MAX_LIMITATIONS = 8
# The dependency index names the default dashboard "lovelace"; Core's reads
# name it by omission, which this provider calls "default". No custom
# dashboard can be called "lovelace": Core requires a hyphen in its path.
ANALYSIS_DEFAULT_PATH = "lovelace"
_ANALYSIS_DEPTH = 128
_ANALYSIS_NODES = 200_000
# A dashboard read failure's category, as the analysis surface's closed reason.
_ANALYSIS_REASON = {
    "authentication_failed": "access_denied",
    "response_too_large": "response_limit",
    "timeout": "timeout",
    "invalid_response": "malformed_response",
    "connection_failed": "source_unavailable",
    "upstream_error": "source_rejected",
    "dashboard_not_found": "source_rejected",
    "no_saved_configuration": "source_rejected",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _analysis_decode(configuration: Any) -> dict[str, Any]:
    """Bound, shape-check and hash one configuration (runs in an owned worker).

    The limits are the analysis surface's own: 2 MiB serialized, nesting 128
    and 200,000 nodes. Both hashes are Engineering's, computed from the
    configuration exactly as the public read computes them.
    """

    from ..dashboard_analysis import contracts as ac

    try:
        raw = ac.canonical(configuration)
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError):
        raise ac.AnalysisError("malformed_response") from None
    ac.parse(raw, maximum=ac.DASHBOARD_BYTES, depth=_ANALYSIS_DEPTH, nodes=_ANALYSIS_NODES)
    size = len(raw)
    del raw
    if type(configuration) is not dict or not (
        type(configuration.get("views")) is list or type(configuration.get("strategy")) is dict
    ):
        raise ac.AnalysisError("malformed_response")
    try:
        return {
            "configuration": configuration,
            "config_hash": _upstream_config_hash(configuration),
            "engineering_config_hash": _engineering_config_hash(configuration),
            "size": size,
        }
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError):
        raise ac.AnalysisError("malformed_response") from None


def _governed_mode(body: dict[str, Any]) -> str:
    """The mode the governed path may rely on (HAMCP-641 R2).

    ``yaml`` is the file read. ``storage`` needs the listing to have stated
    ``storage`` for this dashboard; an absent, malformed or unknown mode is
    ``unknown`` and every consumer refuses it (``Only an explicit
    storage-mode dashboard is eligible``).
    """

    if body.get("mode") == "yaml":
        return "yaml"
    if body.get("row_mode") == "storage":
        return "storage"
    return "unknown"


@dataclass(frozen=True)
class RawDashboardRead:
    """The raw read the governed update plans and verifies against (HAMCP-641)."""

    url_path: str
    mode: str
    dashboard_id: str | None
    config: Any
    config_hash: str
    engineering_hash: str
    envelope_size: int
    read_at: str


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
        listed = await session.dashboard_rows()
        if listed.status == c.UNAVAILABLE:
            self._read_failed(listed.reason)
        if requested == DEFAULT_DASHBOARD:
            row = self._default_row(listed)
        else:
            row = self._find_row(listed.value, requested)
            if row is None:
                self._raise(
                    "dashboard_not_found",
                    details={"provider_response_received": True},
                )
        path = DEFAULT_DASHBOARD if requested == DEFAULT_DASHBOARD else row["url_path"]
        if row is not None and row.get("mode") == "yaml":
            return await self._yaml_body(row, path)
        # Core resolves the default dashboard from no ``url_path``: a listed
        # ``lovelace`` dashboard when there is one, else its own.
        target = None if requested == DEFAULT_DASHBOARD else path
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
            # Core has no stored configuration to return: the dashboard is
            # auto-generated (the default) or empty (a listed one). The
            # failure is a closed, stated condition and never retryable.
            safe = {
                "provider": PROVIDER_ID,
                "failure_category": "no_saved_configuration",
                "completeness": "unavailable",
                "upstream_dispatch_occurred": False,
                "core_dispatch_occurred": True,
                **details,
            }
            raise DashboardProviderError(
                ErrorCode.UPSTREAM_DASHBOARD_NO_SAVED_CONFIGURATION, details=safe)
        return {
            "config": result.value, "url_path": path, "mode": "storage",
            # The mode the listing states, for the governed raw read: the
            # public read's "storage" is a default, not evidence.
            "row_mode": row.get("mode") if row is not None else None,
            "dashboard_id": row.get("id") if row is not None else None,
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
        result = await run_bulk(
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

    def _default_row(self, listed) -> dict[str, Any] | None:
        """The listed ``lovelace`` row Core serves as the default, or ``None``.

        Core serves a listed ``lovelace`` dashboard in the default's place,
        and that one may be a YAML file whose ``!secret`` tags Core resolves.
        A whole list without ``lovelace`` rules a YAML default out. The mode
        is refused, never guessed, when it cannot be established: a row Core
        listed that this read could not use, a second ``lovelace`` row, or a
        mode that is neither ``storage`` nor ``yaml``.
        """

        matches = [
            row for row in listed.value
            if row.get("url_path") == ANALYSIS_DEFAULT_PATH or row.get("id") == ANALYSIS_DEFAULT_PATH
        ]
        cause = None
        if len(matches) > 1:
            cause = "duplicate_lovelace_rows"
        elif matches and matches[0].get("mode") not in ("storage", "yaml"):
            cause = "mode_not_stated"
        elif not matches and (listed.dropped or listed.partial):
            cause = "list_rows_unusable"
        if cause is not None:
            self._raise(
                "invalid_response",
                details={
                    "provider_response_received": True,
                    "provider_failure_kind": "default_dashboard_mode_undetermined",
                    "default_mode_cause": cause,
                    "configuration_returned": False,
                },
            )
        return matches[0] if matches else None

    @staticmethod
    def _find_row(rows, requested: str) -> dict[str, Any] | None:
        for key in ("url_path", "id"):
            matches = [row for row in rows if row.get(key) == requested]
            if len(matches) == 1:
                return matches[0]
        return None

    # -------------------------------------------------------------- analysis

    async def read_raw(self, *, url_path: str) -> "RawDashboardRead":
        """One dashboard's raw stored configuration for the governed path.

        The governed update needs the configuration as Core holds it, not the
        sanitized public copy: its hashes are over the raw configuration and
        both secret guards run on it. The result never reaches a public tool
        reply. A YAML dashboard is returned with its mode so the caller can
        refuse it; the default dashboard is returned as ``default``.
        """

        return await self._accounted(self._read_raw(url_path=url_path))

    async def _read_raw(self, *, url_path: str) -> "RawDashboardRead":
        _validate_dashboard_url_path(url_path)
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
        canonical = body["url_path"]
        metadata = self._metadata("complete")
        metadata["dashboard_mode"] = body["mode"]
        data: dict[str, Any] = {
            "url_path": canonical,
            "configuration": config,
            "config_hash": config_hash,
            "engineering_config_hash": engineering_hash,
            "estimated_serialized_size": 0,
            "configuration_returned": True,
        }
        try:
            estimated = _estimated_configuration_response_size(data, [], metadata)
            envelope = estimated - len(_compact_json(config)) - len(str(estimated))
        except (TypeError, ValueError, OverflowError):
            self._raise(
                "invalid_response",
                details={"hash_validation": "configuration_not_json"},
            )
        return RawDashboardRead(
            url_path=canonical,
            mode=_governed_mode(body),
            dashboard_id=body.get("dashboard_id"),
            config=config,
            config_hash=config_hash,
            engineering_hash=engineering_hash,
            envelope_size=max(envelope, 0),
            read_at=metadata["source_timestamp"],
        )

    async def get_analysis_configuration(
        self, *, url_path: str, authorize: Callable[[], Any], budget: Any
    ) -> dict[str, Any]:
        """One dashboard's exact configuration for integrity analysis.

        Serves ``dashboard_integrity_analysis`` and the dependency index. The
        read is the public tool's (``_body``), so a YAML-mode dashboard is its
        file. The default dashboard follows the same rule after the list: a
        listed YAML ``lovelace`` row is the file, no such row means Core's
        storage body, and a mode that cannot be established is refused. A
        failure is one of the analysis surface's closed reasons. ``partial`` is true when a file
        read was incomplete; the caller records the source as incomplete.
        """

        from ..dashboard_analysis import contracts as ac

        ac.validate_arguments({"url_path": url_path})
        requested = DEFAULT_DASHBOARD if url_path == ANALYSIS_DEFAULT_PATH else url_path
        authorize()
        telemetry = current_telemetry()
        attempts = telemetry.ha_request_count if telemetry is not None else 0
        try:
            async with asyncio.timeout(budget.remaining()):
                body = await self._body(requested)
        except TimeoutError:
            raise ac.AnalysisError("timeout") from None
        except c.CoreReadError:
            raise ac.AnalysisError("authority_unavailable") from None
        except DashboardProviderError as error:
            category = error.details.get("failure_category")
            failure = ac.AnalysisError(_ANALYSIS_REASON.get(category, "authority_unavailable"))
            # HAMCP-703: the dependency index tells an auto-generated default
            # from a failed read. Internal only: the public reason stays closed.
            failure.failure_category = category
            raise failure from None
        finally:
            if telemetry is not None:
                budget.requests += max(0, telemetry.ha_request_count - attempts)
        authorize()
        data = await ac.worker(_analysis_decode, body["config"])
        budget.charge(data.pop("size"))
        authorize()
        data["partial"] = body["partial"]
        return data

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
        """Record the one outcome the Core read session does not.

        Provider requests, successes and failures are counted by the
        :class:`~..search.core_reads.CoreReadSession` for each Core request it
        dispatches, as for every native reader. A dashboard that does not
        exist is an expected outcome, as it was for the delegated reader.
        """

        try:
            return await read
        except (DashboardProviderError, GovernanceError, InvalidRequestError) as exc:
            if exc.details.get("failure_category") == "dashboard_not_found":
                METRICS.record_classified_outcome("dashboard_not_found")
            raise

    def _read_failed(self, reason: str | None) -> None:
        category = _REASON_CATEGORY.get(reason or "", "upstream_error")
        details: dict[str, Any] = {
            "core_read_reason": reason if reason in _REASON_CATEGORY else "unknown",
        }
        if reason == "response_too_large":
            # Home Assistant answered; Engineering refused a frame over its own
            # bound. The configuration is not returned and nothing was partial.
            details.update({
                "refused_by": "engineering_frame_limit",
                "core_frame_limit_bytes": CORE_FRAME_LIMIT_BYTES,
                "configuration_returned": False,
            })
        self._raise(category, details=details)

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


# ---------------------------------------------------------------- save (641)

SAVE_COMMAND = "lovelace/config/save"
SAVE_PROFILE = "core.dashboard_configuration_operation"
# Core's own answers to ``lovelace/config/save`` (``config_not_found`` when the
# dashboard has no store, ``invalid_format`` for a configuration that is not a
# mapping, ``error`` for a failed save, ``unauthorized`` for a non-admin).
SAVE_ERROR_CODES = frozenset(
    {"config_not_found", "error", "unauthorized", "invalid_format"}
)
_SAVE_URL_PATH = re.compile(r"^[a-z0-9_-]{1,256}$")


class DashboardSaveError(Exception):
    """A save that was refused before sending, or that Core answered with an error.

    ``code`` is one of :data:`SAVE_ERROR_CODES` when Core answered, or a closed
    Engineering reason when nothing was sent. ``dispatched`` is true when the
    command may have reached Core. A failed or unknown send is never retried.
    """

    def __init__(
        self,
        code: str,
        *,
        dispatched: bool,
        response_received: bool = False,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.dispatched = dispatched
        self.response_received = response_received


@dataclass(frozen=True)
class DashboardSaveOutcome:
    """What one send did. The reply is never proof the content was stored."""

    dispatched: bool
    reply_received: bool
    # Always false here: only an exact read-back of the raw configuration
    # (``lovelace/config``) verifies a save.
    verified: bool = False


class CoreDashboardSaver:
    """The one closed ``lovelace/config/save`` sender (HAMCP-641).

    It sends ``{type, url_path, config}`` once for a storage dashboard, with a
    mapping configuration, and nothing else: never a string, never a YAML
    dashboard, never ``lovelace/config/delete``. It has no admission of its own
    (``DashboardSaveGateway`` holds the Core admission and dispatch-window
    gate) and no retry: a failed or unknown send is not sent again.
    """

    def __init__(self, *, command: Callable[[dict[str, Any]], Any]) -> None:
        self._command = command

    async def save(
        self, *, url_path: str | None, config: Any, mode: str
    ) -> DashboardSaveOutcome:
        if mode != "storage":
            raise DashboardSaveError("dashboard_not_storage_mode", dispatched=False)
        if type(config) is not dict:
            raise DashboardSaveError("configuration_not_a_mapping", dispatched=False)
        if url_path is not None and (
            type(url_path) is not str
            or not _SAVE_URL_PATH.fullmatch(url_path)
        ):
            raise DashboardSaveError("url_path_invalid", dispatched=False)
        payload: dict[str, Any] = {"type": SAVE_COMMAND}
        if url_path is not None:
            payload["url_path"] = url_path
        payload["config"] = config
        try:
            await self._command(payload)
        except AuthorizationError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            received = details.get("provider_response_received") is True
            if exc.call_not_sent:
                raise DashboardSaveError("unauthorized", dispatched=False) from exc
            raise DashboardSaveError(
                "unauthorized", dispatched=True, response_received=received
            ) from exc
        except HomeAssistantApiError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            if details.get("provider_response_received") is True:
                carried = details.get("provider_error_code")
                if type(carried) is str and carried in SAVE_ERROR_CODES:
                    code = carried
                else:
                    code = "config_not_found" if details.get("status") == 404 else "error"
                raise DashboardSaveError(
                    code, dispatched=True, response_received=True
                ) from exc
            raise
        except Exception as exc:
            code = getattr(exc, "code", None)
            if type(code) is str and code in SAVE_ERROR_CODES:
                raise DashboardSaveError(
                    code, dispatched=True, response_received=True
                ) from exc
            raise
        return DashboardSaveOutcome(dispatched=True, reply_received=True)


class GovernedDashboardProvider:
    """What the governed dashboard path talks to (HAMCP-641): Core, only.

    ``native`` reads (the raw pre-read, the read-back and the metadata plan's
    content fingerprint), ``saver`` is the one ``lovelace/config/save``
    sender and ``core_runtime`` supplies Core admission and the release. There
    is no delegated provider behind it and no attribute forwarding.
    """

    def __init__(
        self,
        native: CoreDashboardProvider,
        saver: CoreDashboardSaver,
        core_runtime: Any,
    ) -> None:
        self.native = native
        self.saver = saver
        self.core_runtime = core_runtime


CORE_DASHBOARD = CoreDashboardProvider()
