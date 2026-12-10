"""Closed bridge from governed dashboard operations to Core's own save.

HAMCP-641: reads come from the native raw read (HAMCP-640) and the one write is
Core's ``lovelace/config/save``.  There is no delegated provider, no
best-practice receipt and no other write route: a failed or unknown send is
never retried and nothing falls back.
"""

from __future__ import annotations

import hmac
from typing import Any

from ..errors import DashboardProviderError, ErrorCode
from ..providers.core_dashboard import DashboardSaveError, GovernedDashboardProvider
from ..request_context import current_telemetry, mark_provider_send
from .constants import CANONICAL_URL_PATH, NATIVE_READ_CONTRACT_MODEL
from .errors import ProviderAuthorityUnavailableError, RawEvidenceError
from .identity import build_operational_identity, build_provider_authority
from .models import DashboardInventoryRow, DashboardPreread
from .provider import (
    SETTER_PROFILE_ID,
    getter_contract_hash,
    provider_contract_hash,
)

READ_PROFILE_ID = "core.dashboard_configuration_read"
# Closed names for a write refused before any send.
CORE_ADMISSION_UNAVAILABLE = "dashboard_save_profile_not_admitted"
F3_DISPATCH_CONTEXT_REQUIRED = "dashboard_save_requires_governed_dispatch"
AUTHORITY_CHANGED = "dashboard_provider_authority_changed"
DASHBOARD_CHANGED = "dashboard_changed_before_save"
DEFAULT_DASHBOARD_REFUSED = "dashboard_default_not_updatable"
NOT_STORAGE_MODE = "dashboard_not_storage_mode"
URL_PATH_INVALID = "url_path_invalid"


def _not_sent(reason: str, *, url_path: str | None) -> DashboardProviderError:
    return DashboardProviderError(
        ErrorCode.UPSTREAM_DASHBOARD_PROHIBITED_ARGUMENT
        if reason in {DEFAULT_DASHBOARD_REFUSED, NOT_STORAGE_MODE, URL_PATH_INVALID}
        else ErrorCode.UPSTREAM_DASHBOARD_NOT_CONFIGURED,
        details={
            "provider_failure_kind": "setter_not_sent",
            "provider_response_received": False,
            "upstream_dispatch_occurred": False,
            "reason": reason,
            "resource_id": url_path,
        },
    )


class DashboardExecutionGateway:
    """Expose exact native reads and one fixed setter without forwarding."""

    def __init__(self, provider: GovernedDashboardProvider, *, response_limit: int):
        self.provider = provider
        self.response_limit = response_limit

    # ------------------------------------------------------------- authority

    def _core_release(self) -> str:
        observation = getattr(self.provider.core_runtime, "current_observation", None)
        version = getattr(observation, "version", None)
        if not isinstance(version, str) or not version:
            raise ProviderAuthorityUnavailableError(
                "Dashboard provider authority is unavailable"
            )
        return version

    def _authority(self) -> Any:
        return build_provider_authority(
            provider_slug="core_dashboard",
            upstream_version=self._core_release(),
            compatibility_entry=SETTER_PROFILE_ID,
            contract_family=NATIVE_READ_CONTRACT_MODEL,
            getter_contract_hash=getter_contract_hash(),
            setter_contract_hash=provider_contract_hash(),
        )

    # ----------------------------------------------------------------- reads

    async def preread(self, *, url_path: str) -> DashboardPreread:
        raw = await self.provider.native.read_raw(url_path=url_path)
        if not isinstance(raw.config, dict):
            raise RawEvidenceError("Dashboard provider response is malformed")
        # HAMCP-273: without its envelope a pre-read would skip the read-back
        # bound, so a missing or malformed size is invalid raw evidence.
        if type(raw.envelope_size) is not int:
            raise RawEvidenceError("Dashboard configuration size is unavailable")
        if raw.envelope_size < 0:
            raise RawEvidenceError("Dashboard configuration size is malformed")
        authority = self._authority()
        identity = build_operational_identity(
            authority,
            target_url_path=raw.url_path,
            storage_mode=raw.mode,
            baseline_upstream_config_hash=raw.config_hash,
            baseline_engineering_sha256=raw.engineering_hash,
        )
        return DashboardPreread(
            inventory=(
                DashboardInventoryRow(
                    url_path=raw.url_path,
                    mode=raw.mode,
                    dashboard_id=raw.dashboard_id,
                ),
            ),
            canonical_url_path=raw.url_path,
            configuration=raw.config,
            config_hash=raw.config_hash,
            completeness="complete",
            configuration_returned=True,
            sanitized=False,
            truncated=False,
            preread_at=raw.read_at,
            upstream_version=authority.upstream_version,
            protocol_version=authority.protocol_version,
            compatibility_entry=authority.compatibility_entry,
            dashboard_contract_model=NATIVE_READ_CONTRACT_MODEL,
            operational_identity=identity,
            response_envelope_size=raw.envelope_size,
        )

    # ----------------------------------------------------------------- write

    def write_refusal(self) -> str | None:
        """Why the save may not be sent now, or ``None`` when it may.

        A closed, valid command is not authority.  The save needs current Core
        admission of both the read and the save profile, and the
        request-bound dispatch authority only the F3 dispatch window installs.
        """

        core = self.provider.core_runtime
        try:
            admitted = (
                core is not None
                and core.route_status((READ_PROFILE_ID, SETTER_PROFILE_ID)).get(
                    "available"
                )
                is True
            )
        except Exception:
            admitted = False
        if not admitted:
            return CORE_ADMISSION_UNAVAILABLE
        telemetry = current_telemetry()
        if (
            telemetry is None
            or telemetry.core_dispatch_authorizer is None
            or not telemetry.authorize_core_dispatch()
        ):
            return F3_DISPATCH_CONTEXT_REQUIRED
        return None

    async def write(
        self,
        *,
        url_path: str,
        configuration: dict[str, Any],
        config_hash: str,
        expected_provider_authority_evidence_hash: str,
    ) -> None:
        """Send the one ``lovelace/config/save`` once; never retry, never fall back.

        Every refusal before the send raises with ``upstream_dispatch_occurred``
        false.  The reply is ``None`` and proves nothing: the caller's exact
        read-back decides.
        """

        if (
            not isinstance(url_path, str)
            or not CANONICAL_URL_PATH.fullmatch(url_path)
        ):
            raise _not_sent(URL_PATH_INVALID, url_path=None)
        if url_path == "default":
            raise _not_sent(DEFAULT_DASHBOARD_REFUSED, url_path=url_path)
        if type(configuration) is not dict:
            raise _not_sent(URL_PATH_INVALID, url_path=url_path)
        refusal = self.write_refusal()
        if refusal is not None:
            raise _not_sent(refusal, url_path=url_path)
        try:
            authority = self._authority()
        except Exception:
            raise _not_sent(AUTHORITY_CHANGED, url_path=url_path) from None
        if not hmac.compare_digest(
            authority.evidence_hash, expected_provider_authority_evidence_hash
        ):
            raise _not_sent(AUTHORITY_CHANGED, url_path=url_path)
        # The save takes no expected hash, so the check Core cannot make is
        # made here, as close to the send as the transport allows.
        try:
            current = await self.provider.native.read_raw(url_path=url_path)
        except Exception:
            raise _not_sent(DASHBOARD_CHANGED, url_path=url_path) from None
        if current.mode != "storage":
            raise _not_sent(NOT_STORAGE_MODE, url_path=url_path)
        if not hmac.compare_digest(current.config_hash, config_hash):
            raise _not_sent(DASHBOARD_CHANGED, url_path=url_path)
        # The re-read took time; a Core generation retired meanwhile must not
        # authorize the send (the request-bound authority is re-validated).
        refusal = self.write_refusal()
        if refusal is not None:
            raise _not_sent(refusal, url_path=url_path)
        try:
            mark_provider_send()  # the exact send boundary
            await self.provider.saver.save(
                url_path=url_path, config=configuration, mode=current.mode
            )
        except DashboardSaveError as exc:
            raise DashboardProviderError(
                ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR
                if exc.response_received
                else ErrorCode.UPSTREAM_DASHBOARD_PROTOCOL_ERROR,
                details=_save_error_details(exc, url_path),
            ) from None
        except Exception:
            raise DashboardProviderError(
                ErrorCode.UPSTREAM_DASHBOARD_PROTOCOL_ERROR,
                details={
                    "provider_failure_kind": "transport_silence_or_response_loss",
                    "provider_response_received": False,
                    "resource_id": url_path,
                },
            ) from None
        return None


def _save_error_details(exc: DashboardSaveError, url_path: str) -> dict[str, Any]:
    if not exc.dispatched:
        return {
            "provider_failure_kind": "setter_not_sent",
            "provider_response_received": False,
            "upstream_dispatch_occurred": False,
            "reason": exc.code,
            "resource_id": url_path,
        }
    details: dict[str, Any] = {
        "provider_failure_kind": (
            "structured_provider_rejection"
            if exc.response_received
            else "transport_silence_or_response_loss"
        ),
        "provider_response_received": exc.response_received,
        "upstream_dispatch_occurred": True,
        "resource_id": url_path,
    }
    if exc.response_received:
        details["upstream_error_code"] = exc.code.upper()
    return details


__all__ = ["DashboardExecutionGateway"]
