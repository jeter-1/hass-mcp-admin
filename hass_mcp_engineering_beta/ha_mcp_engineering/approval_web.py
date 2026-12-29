"""Admin-only Home Assistant Ingress approval interface.

The MCP listener never mounts these routes. Home Assistant authenticates the
Ingress session; ``panel_admin`` only hides the sidebar entry and is not an
authorization boundary. This application accepts requests only from the
documented Supervisor Ingress peer with the documented Ingress path header, and
(HAMCP-205) every page and every decision first requires exactly one
well-formed forwarded Home Assistant user ID that Home Assistant Core confirms,
for that request, is an administrator (``approval_identity``). There is no
anonymous approver.
"""

from __future__ import annotations

import asyncio
import hashlib
from html import escape
import hmac
import json
import re
import secrets
from typing import Any
import unicodedata
import uuid
from urllib.parse import parse_qs

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

from . import secret_set
from .approval_identity import (
    APPROVAL_IDENTITY_COUNTERS,
    AdministratorVerdict,
    administrator_principal,
    ingress_user_id,
)
from .audit import AuditRecord
from .errors import EngineeringServerError, ErrorCode, GovernanceError
from .f3_dashboard.approval_projection import (
    validate_dashboard_approval_projection,
)
from .f3_dashboard.errors import ApprovalProjectionError
from .governance.semantic_projection import (
    MAX_SEMANTIC_PROJECTION_BYTES_PER_OPERATION,
    MAX_SEMANTIC_PROJECTION_BYTES_PER_PLAN,
    SEMANTIC_PROJECTION_SCHEMA_VERSION,
    SemanticProjectionError,
    canonical_projection_bytes,
    length_is_valid,
    length_only_change_is_consistent,
    length_only_pointers,
    projection_hash,
)
from .models.responses import shown
from .sanitization import cut_text


MAX_BODY_BYTES = 8_192
# HAMCP-213 D1: five fixed decision fields plus the safety-critical
# acknowledgement projection hash and at most 32 per-object row tokens.
MAX_ACKNOWLEDGED_OBJECT_FIELDS = 32
MAX_DECISION_FORM_FIELDS = 8 + MAX_ACKNOWLEDGED_OBJECT_FIELDS
# The complete canonical projection is bounded before persistence. HTML entity
# escaping can expand one source byte to six bytes, so this response boundary
# is derived from that product limit and includes fixed page/form overhead.
MAX_HTML_BYTES = (
    MAX_SEMANTIC_PROJECTION_BYTES_PER_PLAN * 6 + 200_000
)
MAX_REQUEST_SECONDS = 5
MAX_REVIEW_OPERATIONS = 8
MAX_STEP_WARNINGS = 10
SUPERVISOR_INGRESS_PEER = "172.30.32.2"
_INGRESS_PATH = re.compile(r"^/api/hassio_ingress/[A-Za-z0-9_-]{8,128}$")
_TYPED_TASK_ID = re.compile(r"^[a-f0-9]{32}$")
TYPED_HOLD_KINDS = ("fan", "power", "device_configuration")
_RECORD_KINDS = ("change_plan", "execution_task")
_RECORD_NOT_FOUND = (
    ErrorCode.CHANGE_PLAN_NOT_FOUND,
    ErrorCode.EXECUTION_TASK_NOT_FOUND,
)
_MAX_RECORD_ROWS = 8
# HAMCP-738 D1a (J-D1a): why the stuck list does not list plans.
_UNLISTED_PLANS = {
    "rebuilding": "Rebuilding: the plan index is being rebuilt, so these plans "
                  "are not listed. Reload this page when it finishes.",
    "stale": "Index stale; the next plan list rebuilds it. These plans are not "
             "listed until then.",
}
_MAX_REASON_CHARS = 500
_MAX_RECORD_EVENTS = 64

# HAMCP-205 refusal pages: (title, explanation, HTTP status).
_IDENTITY_REFUSALS = {
    AdministratorVerdict.IDENTITY_MISSING: (
        "Approver identity missing",
        "Approver identity missing: Home Assistant did not forward exactly one "
        "valid user identity for this request. Nothing was shown or changed.",
        403,
    ),
    AdministratorVerdict.NOT_ADMINISTRATOR: (
        "Administrator required",
        "Administrator required: this Home Assistant user is not an "
        "administrator. Nothing was shown or changed.",
        403,
    ),
    AdministratorVerdict.LOOKUP_FAILED: (
        "Could not verify administrator role",
        "Could not verify administrator role: Home Assistant did not confirm "
        "this user's role for this request. Nothing was shown or changed; "
        "try again.",
        503,
    ),
}

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; img-src 'none'"
    ),
}


# Home Assistant renders Ingress content in a separate iframe document. The
# frontend paints the iframe element with its theme background, but it does not
# expose its CSS custom properties or an effective-theme value inside the
# embedded document. Keep this page script-free and use the browser color-scheme
# preference as the bounded fallback until Ingress provides an explicit theme
# contract.
_APPROVAL_PAGE_STYLES = """
:root {
  color-scheme: light dark;
  --approval-page-background: #f5f7f9;
  --approval-surface: #ffffff;
  --approval-surface-muted: #eef1f4;
  --approval-text: #202124;
  --approval-muted-text: #51565c;
  --approval-border: #70757a;
  --approval-link: #005ea8;
  --approval-link-hover: #004477;
  --approval-primary-background: #006b96;
  --approval-primary-text: #ffffff;
  --approval-primary-hover: #005276;
  --approval-reject-background: #a51d23;
  --approval-reject-text: #ffffff;
  --approval-reject-hover: #811219;
  --approval-danger-text: #9b1c1c;
  --approval-danger-surface: #fff1f1;
  --approval-danger-border: #a51d23;
  --approval-focus: #005fcc;
  --approval-disabled-background: #dce1e6;
  --approval-disabled-text: #5c6268;
}

@media (prefers-color-scheme: dark) {
  :root {
    --approval-page-background: #111315;
    --approval-surface: #1c2024;
    --approval-surface-muted: #272c31;
    --approval-text: #f1f3f4;
    --approval-muted-text: #c2c7cc;
    --approval-border: #747b82;
    --approval-link: #8dccff;
    --approval-link-hover: #b5ddff;
    --approval-primary-background: #8dccff;
    --approval-primary-text: #002a3d;
    --approval-primary-hover: #b5ddff;
    --approval-reject-background: #ffb4ab;
    --approval-reject-text: #3a0004;
    --approval-reject-hover: #ffd9d5;
    --approval-danger-text: #ffb4ab;
    --approval-danger-surface: #381719;
    --approval-danger-border: #ffb4ab;
    --approval-focus: #a8c7fa;
    --approval-disabled-background: #353a3f;
    --approval-disabled-text: #a1a6ac;
  }
}

* {
  box-sizing: border-box;
}

html {
  min-height: 100%;
  background: var(--approval-page-background);
  color: var(--approval-text);
}

body {
  max-width: 900px;
  margin: 2rem auto;
  padding: 0 1rem 2rem;
  background: var(--approval-page-background);
  color: var(--approval-text);
  font-family: system-ui, sans-serif;
  line-height: 1.5;
}

h1, h2, h3, h4 {
  color: var(--approval-text);
  line-height: 1.25;
}

p, li {
  color: var(--approval-text);
}

.muted, small {
  color: var(--approval-muted-text);
}

nav {
  display: flex;
  flex-wrap: wrap;
  gap: 1rem;
  margin-bottom: 1.25rem;
  padding: .75rem 1rem;
  border: 1px solid var(--approval-border);
  border-radius: .5rem;
  background: var(--approval-surface);
}

a {
  color: var(--approval-link);
  text-decoration-thickness: .1em;
  text-underline-offset: .16em;
}

a:hover {
  color: var(--approval-link-hover);
}

table {
  display: block;
  width: 100%;
  margin: .75rem 0 1rem;
  overflow-x: auto;
  border-collapse: collapse;
  background: var(--approval-surface);
}

th, td {
  padding: .5rem;
  border: 1px solid var(--approval-border);
  color: var(--approval-text);
  text-align: left;
  vertical-align: top;
}

th {
  background: var(--approval-surface-muted);
  font-weight: 650;
}

code {
  padding: .08rem .24rem;
  border: 1px solid var(--approval-border);
  border-radius: .25rem;
  background: var(--approval-surface-muted);
  color: var(--approval-text);
  overflow-wrap: anywhere;
}

pre {
  max-width: 100%;
  padding: .75rem;
  overflow: auto;
  border: 1px solid var(--approval-border);
  border-radius: .4rem;
  background: var(--approval-surface-muted);
  color: var(--approval-text);
}

pre code {
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
}

details {
  margin: .5rem 0;
  padding: .5rem .75rem;
  border: 1px solid var(--approval-border);
  border-radius: .4rem;
  background: var(--approval-surface);
}

summary {
  color: var(--approval-link);
  cursor: pointer;
  font-weight: 600;
}

button,
input:not([type="hidden"]),
select,
textarea {
  border: 1px solid var(--approval-border);
  border-radius: .35rem;
  background: var(--approval-surface);
  color: var(--approval-text);
  font: inherit;
}

button {
  padding: .65rem 1rem;
  margin: .5rem .5rem .5rem 0;
  border-color: var(--approval-primary-background);
  background: var(--approval-primary-background);
  color: var(--approval-primary-text);
  cursor: pointer;
  font-weight: 650;
}

button:hover {
  border-color: var(--approval-primary-hover);
  background: var(--approval-primary-hover);
}

button:active {
  filter: brightness(.9);
}

button.danger {
  border-color: var(--approval-reject-background);
  background: var(--approval-reject-background);
  color: var(--approval-reject-text);
}

button.danger:hover {
  border-color: var(--approval-reject-hover);
  background: var(--approval-reject-hover);
}

button:disabled,
input:disabled,
select:disabled,
textarea:disabled {
  border-color: var(--approval-border);
  background: var(--approval-disabled-background);
  color: var(--approval-disabled-text);
  cursor: not-allowed;
  opacity: 1;
}

a:focus-visible,
button:focus-visible,
summary:focus-visible,
input:focus-visible,
select:focus-visible,
textarea:focus-visible {
  outline: 3px solid var(--approval-focus);
  outline-offset: 2px;
}

.danger {
  color: var(--approval-danger-text);
}

p.danger {
  padding: .75rem 1rem;
  border: 1px solid var(--approval-danger-border);
  border-left-width: .35rem;
  border-radius: .4rem;
  background: var(--approval-danger-surface);
}

@media (max-width: 600px) {
  body {
    margin: 1rem auto;
  }

  button {
    width: 100%;
    margin-right: 0;
  }
}
""".strip()


# HAMCP-878: the release of a hold whose plan or parent task is gone. All texts
# here are fixed; none holds a stored value.
_RELEASE_WITHOUT_PLAN = "release_hold_without_plan"
_ASKED_NOTHING = "Home Assistant was not asked."
_STILL_UNKNOWN = "The result of this change is still unknown."
_HOLD_RELEASE_PROOFS = {
    "verified": "The result of this change was verified before.",
    "unconfirmed_24h": (
        "This change was sent more than 24 hours ago. " + _STILL_UNKNOWN
    ),
}
_HOLD_RELEASE_ANSWERS = {
    "released": ("Lock released", "The lock is released.", 200),
    "gone_unconfirmed": (
        "Lock release not confirmed",
        "The lock is no longer there. The server could not confirm that this is "
        "saved. After a power failure it can come back; look at this page again "
        "after the next restart.",
        200,
    ),
    "not_released": (
        "Lock not released",
        "The lock was not released. It still protects its target. Open the record "
        "again. If the release is not offered there, it is offered after the next "
        "restart of the add-on.",
        409,
    ),
    "result_not_known": (
        "Lock result not known",
        "The server could not find out whether the lock was released. Look at "
        "this page again after the next restart of the add-on.",
        409,
    ),
    "refused": ("Release refused", "Nothing was changed.", 409),
}
_HOLD_REFUSALS = {
    "no_hold": "This step has no lock any more.",
    "set_aside": "This change is set aside because its stored record is damaged.",
    "records_exist": "The plan and the task of this change are stored.",
    "records_unreadable": "A stored record of this change could not be read.",
    "records_differ": "A stored record does not belong to this change.",
    "not_finished": "This step has not ended, or its reading time is not over.",
    "release_already_decided": "A release of this lock was decided before.",
    "parent_active": "The task of this change has not ended.",
    "not_a_hold": "A lock of this step is not a hold.",
    "rows_differ": "The lock does not match the stored record of this step.",
    "another_step_open": (
        "Another step of this change has not ended, still has a lock, or is "
        "not known."
    ),
    "not_proven": (
        "The result of this change was not verified, and 24 hours alone are not "
        "enough for it now."
    ),
    "undo_not_ruled_out": (
        "Without its plan it is not certain that this change is not an undo."
    ),
    "changed_since_the_page": (
        "The record or its lock changed after the page was shown. Open the "
        "record again."
    ),
    "audit_not_written": "The decision could not be written to the audit log.",
}


def _hold_refusal(reason: Any) -> str:
    return _HOLD_REFUSALS.get(reason, "The reason is not known.")


class _SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response


class IngressApprovalApplication:
    def __init__(
        self,
        governance,
        *,
        allowed_peers: tuple[str, ...] = (SUPERVISOR_INGRESS_PEER,),
        require_ingress_header: bool = True,
        typed_services=None,
        administrator_verifier=None,
        audit_sink=None,
    ):
        self.governance = governance
        # HAMCP-205: without a verifier every page refuses (fail closed).
        self.administrator_verifier = administrator_verifier
        self._audit_sink = audit_sink
        self.allowed_peers = frozenset(allowed_peers)
        self.require_ingress_header = require_ingress_header
        # The last part is what an offered release without a plan was bound to:
        # its proof and the hash of the full lock rows, or None.
        self._f3_csrf: dict[
            str, tuple[str, str, int, str, str, tuple[str, str] | None]
        ] = {}
        # HAMCP-192 decision 6: typed fan/power hold release. ``typed_services``
        # maps kind -> zero-argument callable returning the configured service.
        self._typed_services = typed_services
        self._typed_csrf: dict[tuple[str, str], tuple[str, str, int, str, str, str]] = {}
        # Keyed by (principal, kind, record_id): two administrators reviewing
        # the same record each keep their own one-shot binding.
        self._record_csrf: dict[tuple[str, str, str], tuple[str, str, str]] = {}

    def create(self) -> Starlette:
        app = Starlette(
            debug=False,
            routes=[
                Route("/", self.inbox, methods=["GET"]),
                Route("/plans/{plan_id}", self.review, methods=["GET"]),
                Route("/plans/{plan_id}/approve", self.approve, methods=["POST"]),
                Route("/plans/{plan_id}/reject", self.reject, methods=["POST"]),
                Route("/f3", self.f3_inbox, methods=["GET"]),
                Route("/f3/{child_id}", self.f3_review, methods=["GET"]),
                Route("/f3/{child_id}/reconcile", self.f3_reconcile, methods=["POST"]),
                Route("/typed", self.typed_inbox, methods=["GET"]),
                Route("/typed/{kind}/{task_id}", self.typed_review, methods=["GET"]),
                Route("/typed/{kind}/{task_id}/release", self.typed_release, methods=["POST"]),
                Route("/records", self.records_inbox, methods=["GET"]),
                Route("/records/{kind}/{record_id}", self.record_review, methods=["GET"]),
                Route("/records/{kind}/{record_id}/acknowledge", self.record_acknowledge, methods=["POST"]),
            ],
        )
        app.add_middleware(_SecurityHeadersMiddleware)
        return app

    def _ingress_context(self, request: Request) -> tuple[str, str | None] | None:
        peer = request.client.host if request.client else ""
        if self.allowed_peers and peer not in self.allowed_peers:
            return None
        prefix = request.headers.get("x-ingress-path", "")
        if self.require_ingress_header and not _INGRESS_PATH.fullmatch(prefix):
            return None
        if not prefix:
            prefix = ""
        return prefix, ingress_user_id(request.headers.getlist("x-remote-user-id"))

    @staticmethod
    def _response(body: str, status: int = 200) -> HTMLResponse:
        encoded = body.encode("utf-8")
        if len(encoded) > MAX_HTML_BYTES:
            body = _page(
                "Approval interface error",
                "<p>The bounded approval response exceeded its safe size.</p>",
            )
            status = 500
        return HTMLResponse(body, status_code=status)

    async def _require_administrator(
        self, request: Request, surface: str
    ) -> tuple[str, str] | Response:
        """The one shared gate for every approval page and decision.

        Returns ``(prefix, principal)`` only when Home Assistant confirms, for
        this request, that the forwarded user is an administrator. Every other
        outcome returns a refusal before any state is read or changed.
        """

        context = self._ingress_context(request)
        if context is None:
            return self._response(
                _page("Forbidden", "<p>This interface is available only through Home Assistant Ingress.</p>"),
                403,
            )
        prefix, user_id = context
        verifier = self.administrator_verifier
        if user_id is None:
            verdict = AdministratorVerdict.IDENTITY_MISSING
        elif verifier is None:
            verdict = AdministratorVerdict.LOOKUP_FAILED
        else:
            try:
                verdict = await verifier.verify(user_id)
            except Exception:
                verdict = AdministratorVerdict.LOOKUP_FAILED
        if verdict is AdministratorVerdict.ADMINISTRATOR:
            return prefix, administrator_principal(user_id)
        if verdict not in _IDENTITY_REFUSALS:
            verdict = AdministratorVerdict.LOOKUP_FAILED
        self._record_identity_refusal(request, surface, user_id, verdict)
        title, explanation, status = _IDENTITY_REFUSALS[verdict]
        return self._response(
            _page(title, f"<p>{escape(explanation)}</p>", prefix=prefix), status
        )

    def _record_identity_refusal(
        self,
        request: Request,
        surface: str,
        user_id: str | None,
        verdict: AdministratorVerdict,
    ) -> None:
        APPROVAL_IDENTITY_COUNTERS.record_refusal(verdict)
        sink = self._audit_sink
        if sink is None:
            try:
                audit = self.governance.require().audit
            except Exception:
                audit = None
            sink = audit.write if audit is not None else None
        if sink is None:
            return
        try:
            sink(
                AuditRecord(
                    request_id=uuid.uuid4().hex,
                    tool_name=None,
                    capability_classification="ingress_approval",
                    operation_category=surface,
                    access="refused",
                    authenticated=False,
                    # A malformed, repeated or missing value is never recorded.
                    caller_id=(
                        administrator_principal(user_id) if user_id else None
                    ),
                    parameters={"surface": surface, "method": request.method},
                    result_status="refused",
                    error_code=verdict.value,
                    event="ingress_approval_identity_refused",
                )
            )
        except Exception:
            # The refusal stands even when the audit write fails.
            return

    async def inbox(self, request: Request) -> Response:
        context = await self._require_administrator(request, "plan_inbox")
        if isinstance(context, Response):
            return context
        prefix, _ = context
        reviews = self.governance.require().pending_external_reviews()
        if not reviews:
            content = "<p>No governed plans are awaiting external approval.</p>"
        else:
            rows = []
            for review in reviews[:100]:
                plan_id = _text(review.get("plan_id"), 64)
                title = _shown(review.get("title"), 160)
                operations, projection_error = _bounded_operation_summaries(review)
                if "operation_summaries" in review:
                    target = (
                        f"{len(operations)} ordered configuration operations"
                        if not projection_error
                        else "configuration plan with an unavailable review projection"
                    )
                else:
                    target = _shown(review.get("target_id"), 160)
                kind = _shown(review.get("approval_kind"), 16)
                rows.append(
                    "<li><a href=\"{}\">{}</a> — {} for {}</li>".format(
                        escape(f"{prefix}/plans/{plan_id}", quote=True),
                        escape(title),
                        escape(kind),
                        escape(target),
                    )
                )
            content = "<ul>" + "".join(rows) + "</ul>"
        return self._response(
            _page("Pending governed approvals", content, prefix=prefix)
        )

    async def review(self, request: Request) -> Response:
        context = await self._require_administrator(request, "plan_review")
        if isinstance(context, Response):
            return context
        prefix, _ = context
        plan_id = request.path_params["plan_id"]
        candidate = self.governance.require().pending_external_review(plan_id)
        challenge_id = str(
            candidate.get("challenge_id") if candidate is not None else ""
        )
        if not challenge_id:
            return self._response(
                _page(
                    "Approval unavailable",
                    "<p>No active approval challenge exists.</p>",
                    prefix=prefix,
                ),
                404,
            )
        try:
            review, csrf = await self.governance.require().issue_external_csrf(plan_id, challenge_id)
        except GovernanceError as exc:
            explanation = escape(_shown(exc.safe_message))
            if exc.code.value == "configuration_projection_unreviewable":
                explanation += (
                    " This historical or malformed record does not contain "
                    "a complete Beta 22 projection bound to its prepared "
                    "configuration. It remains readable for audit, but it "
                    "cannot be approved or dispatched; create a new plan."
                )
            return self._response(
                _page(
                    "Approval unavailable",
                    f"<p>{explanation}</p>",
                    prefix=prefix,
                ),
                409,
            )
        return self._response(_render_review(prefix, review, csrf))

    async def approve(self, request: Request) -> Response:
        return await self._decide(request, "approve")

    async def reject(self, request: Request) -> Response:
        return await self._decide(request, "reject")

    async def f3_inbox(self, request: Request) -> Response:
        context = await self._require_administrator(request, "f3_inbox")
        if isinstance(context, Response):
            return context
        prefix, _principal = context
        runtime = self.governance.require().f3_runtime
        if runtime is None:
            return self._response(
                _page(
                    "F3 unavailable", "<p>F3 is not ready.</p>", prefix=prefix
                ),
                503,
            )
        rows = []
        page = runtime.reconciliation_page()
        for item in page["items"]:
            child_id = _text(item["child_id"], 128)
            rows.append(
                '<li><a href="{}">{}</a> — {} — {}</li>'.format(
                    escape(f"{prefix}/f3/{child_id}", quote=True),
                    escape(_shown(item["child_id"], 128)),
                    escape(_shown(item["operation_id"], 96)),
                    escape(_shown(item["normalized_outcome"] or item["state"], 96)),
                )
            )
        content = "<p>No unresolved F3 executions or holds.</p>" if not rows else "<ul>" + "".join(rows) + "</ul>"
        if page["more"]:
            content += (
                f"<p>Only the first {len(rows)} records are shown. "
                "There are more.</p>"
            )
        return self._response(
            _page("F3 reconciliation", content, prefix=prefix)
        )

    async def f3_review(self, request: Request) -> Response:
        context = await self._require_administrator(request, "f3_review")
        if isinstance(context, Response):
            return context
        prefix, principal = context
        runtime = self.governance.require().f3_runtime
        if runtime is None:
            return self._response(
                _page(
                    "F3 unavailable", "<p>F3 is not ready.</p>", prefix=prefix
                ),
                503,
            )
        child_id = request.path_params["child_id"]
        item = runtime.reconciliation_item(child_id)
        if item is None:
            return self._response(
                _page(
                    "F3 record unavailable",
                    "<p>No unresolved record exists.</p>",
                    prefix=prefix,
                ),
                404,
            )
        rows = "".join(
            f"<tr><th>{escape(label)}</th><td><code>{escape(_cut(value, 1000))}</code></td></tr>"
            for label, value in _shown_rows(
                ("Public task", item["public_task_id"]),
                ("Plan", item["plan_id"]),
                ("Child", item["child_id"]),
                ("Operation / ordinal", _Parts(item["operation_id"], " / ", item["ordinal"])),
                ("Target", item["target"]),
                ("Prepared hash", item["prepared_hash"]),
                ("State", item["state"]),
                ("Outcome", item["normalized_outcome"]),
                ("Intent", item["intent_timestamp"]),
                ("Evidence deadline", item["evidence_deadline"]),
                # HAMCP-181 S18: the counter is a saved dispatch intent, not
                # proof of a provider send; the phase qualifies it.
                ("Dispatch intents", item["dispatch_count"]),
                ("Dispatch phase", item.get("dispatch_phase", "unknown")),
                ("Provider response", item["provider_response_received"]),
                ("Observation / verification", _Parts(item["observation_count"], " / ", item["verification_count"])),
                ("Selective holds", item["selective_hold_keys"]),
                ("Reason codes", item["reason_codes"]),
                ("Current readback summary", item["last_readback_summary"]),
                ("Last reconciliation", item["last_reconciliation_at"]),
            )
        )
        if item.get("hold_note"):
            # HAMCP-878: shown, but with no action and nothing to bind one to.
            return self._response(
                _page(
                    "F3 reconciliation record",
                    f"<table>{rows}</table><p>{escape(item['hold_note'])}</p>",
                    prefix=prefix,
                )
            )
        offer = runtime.hold_release_offer(child_id)
        token = secrets.token_urlsafe(32)
        # HAMCP-859: the holds as this page showed them stay here with the
        # one-time token. A hold key holds a target id, so it is in no form.
        hold_generation_binding = ",".join(
            f"{value['key']}:{value['generation']}"
            for value in item["hold_tokens"]
        )
        if len(self._f3_csrf) >= 128:
            self._f3_csrf.pop(next(iter(self._f3_csrf)))
        self._f3_csrf[child_id] = (
            hashlib.sha256(token.encode()).hexdigest(),
            principal,
            item["record_generation"],
            item["prepared_hash"],
            hold_generation_binding,
            (offer["proof"], offer["rows_hash"]) if offer["offered"] else None,
        )
        hidden = "".join(
            f'<input type="hidden" name="{name}" value="{escape(str(value or ""), quote=True)}">'
            for name, value in (
                ("csrf", token),
                ("record_generation", item["record_generation"]),
                ("prepared_hash", item["prepared_hash"]),
            )
        )
        action_url = escape(f"{prefix}/f3/{child_id}/reconcile", quote=True)
        actions = (
            "rerun_observation", "rerun_verification", "retain_hold",
            "release_hold_after_verified_resolution",
            "close_manual_review_unresolved", "create_governed_rollback_plan",
        )
        forms = "".join(
            f'<form method="post" action="{action_url}">{hidden}'
            f'<input type="hidden" name="action" value="{action}">'
            f'<button type="submit">{escape(action.replace("_", " "))}</button></form>'
            for action in actions
        )
        if offer["offered"]:
            forms += (
                "<h2>Release this lock</h2><p>The stored plan or task of this "
                "change is gone, so no other action can end this lock. "
                f"{escape(_HOLD_RELEASE_PROOFS[offer['proof']])} "
                f"{_ASKED_NOTHING}</p>"
                f'<form method="post" action="{action_url}">{hidden}'
                f'<input type="hidden" name="action" value="{_RELEASE_WITHOUT_PLAN}">'
                '<button type="submit">release this lock without its plan'
                "</button></form>"
            )
        elif offer["reason"] not in {"no_hold", "records_exist"}:
            forms += (
                "<p>The lock cannot be released without the plan now: "
                f"{escape(_hold_refusal(offer['reason']))}</p>"
            )
        return self._response(
            _page(
                "F3 reconciliation record",
                f"<table>{rows}</table>{forms}",
                prefix=prefix,
            )
        )

    async def f3_reconcile(self, request: Request) -> Response:
        context = await self._require_administrator(request, "f3_reconcile")
        if isinstance(context, Response):
            return context
        prefix, principal = context
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            return self._response(
                _page(
                    "Invalid request",
                    "<p>Unsupported content type.</p>",
                    prefix=prefix,
                ),
                415,
            )
        try:
            content_length = int(request.headers.get("content-length", "0"))
            if not 1 <= content_length <= MAX_BODY_BYTES:
                raise ValueError
            raw = await asyncio.wait_for(request.body(), timeout=MAX_REQUEST_SECONDS)
            if len(raw) > MAX_BODY_BYTES:
                raise ValueError
            parsed = parse_qs(raw.decode("utf-8", "strict"), keep_blank_values=True, max_num_fields=8)
            one = lambda name: parsed.get(name, [""])[0]
            child_id = request.path_params["child_id"]
            binding = self._f3_csrf.pop(child_id, None)
            supplied = hashlib.sha256(one("csrf")[:256].encode()).hexdigest()
            if binding is None or binding[1] != principal or not hmac.compare_digest(binding[0], supplied):
                raise ValueError
            generation = int(one("record_generation"))
            if (generation, one("prepared_hash")) != binding[2:4]:
                raise ValueError
            if one("action") == _RELEASE_WITHOUT_PLAN:
                if binding[5] is None:
                    raise ValueError
                return self._hold_release_response(
                    self.governance.require().f3_runtime.release_hold_without_plan(
                        child_id=child_id,
                        record_generation=generation,
                        prepared_hash=binding[3],
                        proof=binding[5][0],
                        rows_hash=binding[5][1],
                        authorized_principal=principal,
                    ),
                    prefix,
                )
            result = await self.governance.require().f3_runtime.reconcile_child(
                child_id=child_id,
                action=one("action")[:64],
                record_generation=generation,
                prepared_hash=one("prepared_hash")[:64],
                hold_generation_binding=binding[4],
                authorized_principal=principal,
            )
        except TimeoutError:
            return self._response(
                _page(
                    "Request timeout",
                    "<p>The bounded reconciliation request timed out.</p>",
                    prefix=prefix,
                ),
                408,
            )
        except (UnicodeDecodeError, ValueError):
            return self._response(
                _page(
                    "Invalid request",
                    "<p>The bounded action is invalid or stale.</p>",
                    prefix=prefix,
                ),
                400,
            )
        except GovernanceError as exc:
            return self._response(
                _page(
                    "Reconciliation refused",
                    f"<p>{escape(_shown(exc.safe_message))}</p>",
                    prefix=prefix,
                ),
                409,
            )
        if result.get("status") == "hold_release_decided":
            return self._response(
                _page(
                    "Lock release not finished",
                    "<p>The release is decided and stored. The server could not "
                    "confirm that the lock is gone from its storage, so the lock "
                    "may still protect its target.</p>"
                    "<p>The server tries again by itself. Look at "
                    f'<a href="{escape(f"{prefix}/f3/{child_id}", quote=True)}">'
                    "the page of this step</a> later: it shows the step until its "
                    "release is finished.</p>"
                    f'<p><a href="{escape(f"{prefix}/f3", quote=True)}">'
                    "Return to F3 reconciliation</a></p>",
                    prefix=prefix,
                )
            )
        return self._response(
            _page(
                "Reconciliation recorded",
                f"<p>{escape(_shown(result.get('status'), 96))}</p>"
                f'<p><a href="{escape(f"{prefix}/f3", quote=True)}">'
                "Return to F3 reconciliation</a></p>",
                prefix=prefix,
            )
        )

    def _hold_release_response(self, result: dict[str, Any], prefix: str) -> Response:
        """HAMCP-878: what is known after a release without a plan was tried."""

        status = result["status"]
        title, text, code = _HOLD_RELEASE_ANSWERS[status]
        if status == "refused":
            text = f"{text} {_hold_refusal(result['reason'])}"
        elif status in {"released", "gone_unconfirmed"}:
            text = f"{text}</p><p>{_ASKED_NOTHING}"
            if result["proof"] == "unconfirmed_24h":
                text += f" {_STILL_UNKNOWN}"
        return self._response(
            _page(
                title,
                f'<p>{text}</p><p><a href="{escape(f"{prefix}/f3", quote=True)}">'
                "Return to F3 reconciliation</a></p>",
                prefix=prefix,
            ),
            code,
        )

    def _typed_service(self, kind: str):
        if kind not in TYPED_HOLD_KINDS:
            return None
        if self._typed_services is not None:
            source = self._typed_services.get(kind)
            return source() if source is not None else None
        if kind == "fan":
            from .fan.service import FAN_OPERATIONS
            return FAN_OPERATIONS.service
        if kind == "device_configuration":
            from .device_configuration.service import DEVICE_CONFIGURATION_OPERATIONS
            return DEVICE_CONFIGURATION_OPERATIONS.service
        if kind == "power":
            from .power.service import POWER_OPERATIONS
            return POWER_OPERATIONS.service
        # HAMCP-297 L2: never fall through to another kind's service.
        return None

    async def typed_inbox(self, request: Request) -> Response:
        context = await self._require_administrator(request, "typed_inbox")
        if isinstance(context, Response):
            return context
        prefix, _principal = context
        rows = []
        for kind in TYPED_HOLD_KINDS:
            service = self._typed_service(kind)
            if service is None:
                continue
            for item in service.hold_release_items():
                task_id = _text(item["task_id"], 32)
                rows.append(
                    '<li><a href="{}">{}</a> — {} — {} — {}</li>'.format(
                        escape(f"{prefix}/typed/{kind}/{task_id}", quote=True),
                        escape(_shown(item["task_id"], 32)),
                        escape(kind),
                        escape(_shown(item["entity_id"], 255)),
                        escape(_shown(item["manual_review_reason"], 96)),
                    )
                )
        content = (
            "<p>No typed fan, power or device-configuration manual-review holds.</p>"
            if not rows else "<ul>" + "".join(rows) + "</ul>"
        )
        return self._response(_page("Typed hold release", content, prefix=prefix))

    async def typed_review(self, request: Request) -> Response:
        context = await self._require_administrator(request, "typed_review")
        if isinstance(context, Response):
            return context
        prefix, principal = context
        kind = request.path_params["kind"]
        task_id = request.path_params["task_id"]
        service = self._typed_service(kind)
        item = None
        if service is not None and _TYPED_TASK_ID.fullmatch(task_id):
            try:
                item = await service.hold_release_review(task_id)
            except EngineeringServerError:
                # Releasable, but the fresh readback failed: nothing to approve.
                return self._response(
                    _page(
                        "Typed hold readback unavailable",
                        "<p>The device could not be read, so the requested and current "
                        "state cannot be compared. The hold stays in place.</p>",
                        prefix=prefix,
                    ),
                    503,
                )
            except Exception:
                item = None
        if item is None:
            return self._response(
                _page(
                    "Typed hold unavailable",
                    "<p>No releasable manual-review hold exists.</p>",
                    prefix=prefix,
                ),
                404,
            )
        token = secrets.token_urlsafe(32)
        if len(self._typed_csrf) >= 128:
            self._typed_csrf.pop(next(iter(self._typed_csrf)))
        # HAMCP-859: the hold stays here, as for the F3 record.
        self._typed_csrf[(kind, task_id)] = (
            hashlib.sha256(token.encode()).hexdigest(),
            principal,
            item["record_generation"],
            item["prepared_hash"],
            item["hold_binding"],
            item["readback_hash"],
        )
        # One text of key and generation: the key is masked for itself.
        hold = _Parts(*str(item["hold_binding"]).rpartition(":"))
        rows = "".join(
            f"<tr><th>{escape(label)}</th><td><code>{escape(_cut(value, 1000))}</code></td></tr>"
            for label, value in _shown_rows(
                ("Kind", kind),
                ("Task", item["task_id"]),
                ("Operation", item["operation_id"]),
                ("Entity", item["entity_id"]),
                ("Action", item["action"]),
                ("Prepared hash", item["prepared_hash"]),
                ("Hold", hold),
                ("Evidence deadline", item["evidence_deadline"]),
                ("Manual review reason", item["manual_review_reason"]),
                ("Observation attempts", item["observation_attempts"]),
                ("Last observed", item["last_observed_at"]),
                ("Updated", item["updated_at"]),
            )
        )
        hidden = "".join(
            f'<input type="hidden" name="{name}" value="{escape(str(value), quote=True)}">'
            for name, value in (
                ("csrf", token),
                ("record_generation", item["record_generation"]),
                ("prepared_hash", item["prepared_hash"]),
            )
        )
        action_url = escape(f"{prefix}/typed/{kind}/{task_id}/release", quote=True)
        comparison = _typed_state_comparison(
            item["comparison"], item["readback_matches_requested_state"], "Freshly read now"
        )
        notice = (
            "<p>Releasing reads the device once more and records that readback. It sends no "
            "command and does not change the manual-review outcome. If the device state "
            "changes before you release, the release is refused and you review again.</p>"
        )
        form = (
            f'<form method="post" action="{action_url}">{hidden}'
            '<button type="submit">release hold after fresh readback</button></form>'
        )
        return self._response(
            _page(
                "Typed manual-review hold",
                f"<table>{rows}</table>{comparison}{notice}{form}",
                prefix=prefix,
            )
        )

    async def typed_release(self, request: Request) -> Response:
        context = await self._require_administrator(request, "typed_release")
        if isinstance(context, Response):
            return context
        prefix, principal = context
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            return self._response(
                _page("Invalid request", "<p>Unsupported content type.</p>", prefix=prefix),
                415,
            )
        kind = request.path_params["kind"]
        task_id = request.path_params["task_id"]
        try:
            content_length = int(request.headers.get("content-length", "0"))
            if not 1 <= content_length <= MAX_BODY_BYTES:
                raise ValueError
            raw = await asyncio.wait_for(request.body(), timeout=MAX_REQUEST_SECONDS)
            if len(raw) > MAX_BODY_BYTES:
                raise ValueError
            parsed = parse_qs(raw.decode("utf-8", "strict"), keep_blank_values=True, max_num_fields=8)
            one = lambda name: parsed.get(name, [""])[0]
            binding = self._typed_csrf.pop((kind, task_id), None)
            supplied = hashlib.sha256(one("csrf")[:256].encode()).hexdigest()
            if binding is None or binding[1] != principal or not hmac.compare_digest(binding[0], supplied):
                raise ValueError
            generation = int(one("record_generation"))
            if (generation, one("prepared_hash")) != binding[2:4]:
                raise ValueError
            service = self._typed_service(kind)
            if service is None:
                raise ValueError
            result = await service.release_hold(
                task_id,
                record_generation=generation,
                prepared_hash=one("prepared_hash")[:64],
                hold_binding=binding[4],
                reviewed_readback_hash=binding[5],
                authorized_principal=principal,
            )
        except TimeoutError:
            return self._response(
                _page("Request timeout", "<p>The bounded release request timed out.</p>", prefix=prefix),
                408,
            )
        except EngineeringServerError as exc:
            return self._response(
                _page("Hold release refused", f"<p>{escape(_shown(exc.safe_message, 96))}</p>", prefix=prefix),
                409,
            )
        except (UnicodeDecodeError, ValueError):
            return self._response(
                _page("Invalid request", "<p>The bounded action is invalid or stale.</p>", prefix=prefix),
                400,
            )
        except Exception:
            return self._response(
                _page("Hold release refused", "<p>The hold was not released.</p>", prefix=prefix),
                409,
            )
        comparison = _typed_state_comparison(
            result.get("comparison") or (),
            result.get("readback_matches_requested_state") is True,
            "Recorded readback",
        )
        return self._response(
            _page(
                "Hold release recorded",
                f"<p>{escape(_shown(result.get('status'), 96))}</p>"
                f"{comparison}"
                "<p>Dispatch: none. Outcome remains "
                f"{escape(_shown(result.get('terminal_outcome'), 96))}.</p>"
                f"{_typed_audit_status(result)}"
                f'<p><a href="{escape(f"{prefix}/typed", quote=True)}">'
                "Return to typed hold release</a></p>",
                prefix=prefix,
            )
        )

    # HAMCP-253: inspect and acknowledge stuck governance records. The view is
    # metadata only. Acknowledging appends one ledger entry; it never writes
    # the plan or task, calls Home Assistant, or changes what may execute.
    async def records_inbox(self, request: Request) -> Response:
        context = await self._require_administrator(request, "record_inbox")
        if isinstance(context, Response):
            return context
        prefix, _principal = context
        try:
            stuck = self.governance.require().stuck_governance_records()
        except Exception:
            return self._response(
                _page("Stuck records unavailable",
                      "<p>The stuck-record list could not be built. Health "
                      "reports the cause.</p>", prefix=prefix),
                503,
            )
        sections = []
        for kind, key, label in (
            ("change_plan", "projection_failed_plans", "Plans that could not be projected"),
            ("execution_task", "manual_review_tasks", "Execution tasks requiring manual review"),
        ):
            bucket = stuck.get(key, {})
            status = stuck.get("projection_failed_plans_status")
            unlisted = None
            if kind == "change_plan" and status is not None:
                unlisted = _UNLISTED_PLANS.get(status, _UNLISTED_PLANS["stale"])
            if unlisted is not None:
                # HAMCP-738 D1a (J-D1a): a stale plan index is never scanned
                # here; say why the plans are not listed.
                sections.append(f"<h2>{escape(label)}</h2><p>{escape(unlisted)}</p>")
                continue
            rows = []
            for state, field in (
                ("unacknowledged", "unacknowledged_ids"),
                ("acknowledged: historical record", "acknowledged_historical_ids"),
                ("acknowledged: current defect", "acknowledged_current_defect_ids"),
            ):
                for record_id in bucket.get(field, [])[:_MAX_RECORD_ROWS]:
                    link_id = _text(record_id, 32)
                    rows.append(
                        '<li><a href="{}">{}</a> — {}</li>'.format(
                            escape(f"{prefix}/records/{kind}/{link_id}", quote=True),
                            escape(_shown(record_id, 32)),
                            escape(state),
                        )
                    )
            truncated = (
                "<p>Only the first identifiers in each state are listed.</p>"
                if bucket.get("ids_truncated") else ""
            )
            sections.append(
                f"<h2>{escape(label)}</h2>"
                + ("<ul>" + "".join(rows) + "</ul>" if rows else "<p>None.</p>")
                + truncated
            )
        ledger = _shown(stuck.get("ledger_status"), 32)
        notice = (
            "<p>Acknowledging a record only stops its health warning. It never "
            "changes, deletes or re-enables the record.</p>"
            f"<p>Acknowledgement ledger: {escape(ledger)}</p>"
        )
        return self._response(
            _page("Stuck governance records", notice + "".join(sections), prefix=prefix)
        )

    async def record_review(self, request: Request) -> Response:
        context = await self._require_administrator(request, "record_review")
        if isinstance(context, Response):
            return context
        prefix, principal = context
        kind = request.path_params["kind"]
        record_id = request.path_params["record_id"]
        # HAMCP-900: with governed changes off this raises, and the page answers
        # like the other governed pages. "No such record" needs a real look.
        governance = self.governance.require()
        view = None
        if kind in _RECORD_KINDS and _TYPED_TASK_ID.fullmatch(record_id):
            try:
                view = governance.inspect_governance_record(
                    record_kind=kind, record_id=record_id
                )
            except Exception as exc:
                # HAMCP-878: "not found" may be a folder that cannot be listed.
                runtime = governance.f3_runtime
                if (
                    getattr(exc, "code", None) not in _RECORD_NOT_FOUND
                    or runtime is None
                    or not runtime.absence_is_proven(kind, record_id)
                ):
                    return self._response(
                        _page("Record could not be read",
                              "<p>The server could not look up this record, so it "
                              "is not known whether it exists. Nothing was changed. "
                              "Try again.</p>",
                              prefix=prefix),
                        503,
                    )
        if view is None:
            return self._response(
                _page("Record unavailable",
                      "<p>No governance record of this kind has this identifier.</p>",
                      prefix=prefix),
                404,
            )
        content = _render_record_view(view)
        if view.get("acknowledgeable") and view.get("record_fingerprint"):
            token = secrets.token_urlsafe(32)
            if len(self._record_csrf) >= 128:
                self._record_csrf.pop(next(iter(self._record_csrf)))
            self._record_csrf[(principal, kind, record_id)] = (
                hashlib.sha256(token.encode()).hexdigest(),
                principal,
                view["record_fingerprint"],
            )
            action_url = escape(f"{prefix}/records/{kind}/{record_id}/acknowledge", quote=True)
            hidden = "".join(
                f'<input type="hidden" name="{name}" value="{escape(str(value), quote=True)}">'
                for name, value in (
                    ("csrf", token),
                    ("record_fingerprint", view["record_fingerprint"]),
                )
            )
            content += (
                f'<form method="post" action="{action_url}">{hidden}'
                '<p><label for="action">Action</label> '
                '<select id="action" name="action">'
                '<option value="acknowledge">acknowledge</option>'
                '<option value="revoke">revoke acknowledgement</option></select></p>'
                '<p><label for="classification">Classification</label> '
                '<select id="classification" name="classification">'
                '<option value="historical_record">historical record</option>'
                '<option value="current_defect">current defect</option>'
                '<option value="">none (revoke only)</option></select></p>'
                '<p><label for="reason">Reason</label><br>'
                f'<textarea id="reason" name="reason" rows="3" cols="60" maxlength="{_MAX_REASON_CHARS}" required></textarea></p>'
                "<p>This records your decision only. The record stays unchanged and "
                "cannot be approved or applied because of it.</p>"
                '<button type="submit">record decision</button></form>'
            )
        else:
            content += "<p>This record cannot be acknowledged.</p>"
        return self._response(_page("Governance record", content, prefix=prefix))

    async def record_acknowledge(self, request: Request) -> Response:
        context = await self._require_administrator(request, "record_acknowledge")
        if isinstance(context, Response):
            return context
        prefix, principal = context
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            return self._response(
                _page("Invalid request", "<p>Unsupported content type.</p>", prefix=prefix),
                415,
            )
        kind = request.path_params["kind"]
        record_id = request.path_params["record_id"]
        try:
            governance = self.governance.require()
        except Exception:
            return self._response(
                _page("Unavailable",
                      "<p>Governance is unavailable. Nothing was recorded.</p>",
                      prefix=prefix),
                503,
            )
        try:
            content_length = int(request.headers.get("content-length", "0"))
            if not 1 <= content_length <= MAX_BODY_BYTES:
                raise ValueError
            raw = await asyncio.wait_for(request.body(), timeout=MAX_REQUEST_SECONDS)
            if len(raw) > MAX_BODY_BYTES:
                raise ValueError
            parsed = parse_qs(raw.decode("utf-8", "strict"), keep_blank_values=True, max_num_fields=8)
            one = lambda name: parsed.get(name, [""])[0]
            binding = self._record_csrf.pop((principal, kind, record_id), None)
            supplied = hashlib.sha256(one("csrf")[:256].encode()).hexdigest()
            if binding is None or binding[1] != principal or not hmac.compare_digest(binding[0], supplied):
                raise ValueError
            if not hmac.compare_digest(binding[2], one("record_fingerprint")[:64]):
                raise ValueError
        except TimeoutError:
            governance.refuse_governance_record_acknowledgement(
                "request_timeout", record_kind=kind, record_id=record_id, principal=principal
            )
            return self._response(
                _page("Request timeout", "<p>The bounded request timed out.</p>", prefix=prefix),
                408,
            )
        except (UnicodeDecodeError, ValueError):
            governance.refuse_governance_record_acknowledgement(
                "request_invalid_or_stale", record_kind=kind, record_id=record_id, principal=principal
            )
            return self._response(
                _page("Invalid request",
                      "<p>The bounded action is invalid or stale. Review the record again.</p>",
                      prefix=prefix),
                400,
            )
        action = one("action")[:16]
        classification = one("classification")[:32] or None
        result = governance.acknowledge_governance_record(
            record_kind=kind,
            record_id=record_id,
            action=action,
            classification=classification,
            reason=one("reason"),
            record_fingerprint=one("record_fingerprint")[:64],
            principal=principal,
        )
        status = _text(result.get("status"), 32)
        back = (
            f'<p><a href="{escape(f"{prefix}/records/{kind}/{record_id}", quote=True)}">'
            "Return to the record</a></p>"
        )
        if status == "refused":
            return self._response(
                _page("Acknowledgement refused",
                      f"<p>{escape(_shown(result.get('refusal_reason'), 64))}</p>"
                      "<p>Nothing was recorded.</p>" + back, prefix=prefix),
                409,
            )
        if status == "pending":
            # HAMCP-253 R1-M3: stored, not in effect until its audit event
            # is confirmed by the next acknowledgement or a restart.
            return self._response(
                _page("Acknowledgement pending",
                      f"<p>{escape(_shown(result.get('refusal_reason'), 64))}</p>"
                      "<p>The decision is stored but is not in effect. It takes "
                      "effect only when its audit event is written.</p>" + back,
                      prefix=prefix),
                202,
            )
        audit = "recorded" if result.get("audit_recorded") else "not recorded"
        return self._response(
            _page("Decision recorded",
                  f"<p>{escape(_shown(result.get('status'), 32))}</p><p>The record itself was not changed. "
                  f"Audit: {escape(audit)}.</p>" + back, prefix=prefix)
        )

    async def _decide(self, request: Request, decision: str) -> Response:
        context = await self._require_administrator(request, f"plan_{decision}")
        if isinstance(context, Response):
            return context
        prefix, principal = context
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            return self._response(
                _page("Invalid request", "<p>Unsupported content type.</p>", prefix=prefix),
                415,
            )
        try:
            content_length = int(request.headers.get("content-length", "0"))
        except ValueError:
            return self._response(
                _page("Invalid request", "<p>Invalid request length.</p>", prefix=prefix),
                400,
            )
        if content_length < 1 or content_length > MAX_BODY_BYTES:
            return self._response(
                _page("Invalid request", "<p>Request body is outside the permitted bounds.</p>", prefix=prefix),
                413,
            )
        try:
            raw = await asyncio.wait_for(request.body(), timeout=MAX_REQUEST_SECONDS)
        except TimeoutError:
            return self._response(
                _page("Request timeout", "<p>The bounded approval request timed out.</p>", prefix=prefix),
                408,
            )
        if len(raw) > MAX_BODY_BYTES:
            return self._response(
                _page("Invalid request", "<p>Request body is outside the permitted bounds.</p>", prefix=prefix),
                413,
            )
        try:
            parsed = parse_qs(
                raw.decode("utf-8", "strict"),
                keep_blank_values=True,
                max_num_fields=MAX_DECISION_FORM_FIELDS,
            )
            one = lambda name: parsed.get(name, [""])[0]
            acknowledged_objects = parsed.get("ack_object", [])
            if len(acknowledged_objects) > MAX_ACKNOWLEDGED_OBJECT_FIELDS:
                raise ValueError("too many acknowledged objects")
            result = await self.governance.require().decide_external_approval(
                plan_id=request.path_params["plan_id"],
                challenge_id=one("challenge_id")[:256],
                expected_plan_hash=one("plan_hash")[:128],
                approval_kind=one("approval_kind")[:16],
                # Pre-F2 standard-approval forms did not carry an action
                # discriminator. Preserve that bounded standard path while an
                # elevated acknowledgement still requires its exact action.
                approval_action=(
                    one("approval_action")[:64] or "plan_approval"
                ),
                csrf_nonce=one("csrf")[:256],
                decision=decision,
                approver_principal=principal,
                acknowledged_objects=tuple(
                    value[:64] for value in acknowledged_objects
                ),
                acknowledged_projection_hash=one("ack_projection_hash")[:128],
            )
        except (UnicodeDecodeError, ValueError):
            return self._response(
                _page("Invalid request", "<p>The form data is invalid.</p>", prefix=prefix),
                400,
            )
        except GovernanceError as exc:
            return self._response(
                _page(
                    "Approval refused",
                    f"<p>{escape(_shown(exc.safe_message))}</p>",
                    prefix=prefix,
                ),
                409,
            )
        status = _text(result.get("status"), 32)
        if status == "approval_pending":
            next_href = f"{prefix}/plans/{request.path_params['plan_id']}"
            next_label = (
                "Continue safety-critical acknowledgement"
                if result.get("approval_action")
                == "safety_critical_acknowledgement"
                else "Continue elevated-risk acknowledgement"
            )
        else:
            remaining = self.governance.require().pending_external_reviews()
            next_href = f"{prefix}/"
            next_label = (
                f"Review remaining approvals ({len(remaining)})"
                if remaining
                else "Return to pending approvals"
            )
        follow_up = (
            f'<p><a href="{escape(next_href, quote=True)}">'
            f"{escape(next_label)}</a></p>"
        )
        return self._response(
            _page(
                "Approval decision recorded",
                f"<p>The exact governed plan was <strong>{escape(_shown(result.get('status'), 32))}</strong>.</p>"
                + follow_up,
                prefix=prefix,
            )
        )


def create_approval_application(
    governance,
    *,
    allowed_peers: tuple[str, ...] = (SUPERVISOR_INGRESS_PEER,),
    require_ingress_header: bool = True,
    typed_services=None,
    administrator_verifier=None,
    audit_sink=None,
) -> Starlette:
    return IngressApprovalApplication(
        governance,
        allowed_peers=allowed_peers,
        require_ingress_header=require_ingress_header,
        typed_services=typed_services,
        administrator_verifier=administrator_verifier,
        audit_sink=audit_sink,
    ).create()


class _Parts(tuple):
    """Values that a page shows as one text. Each is masked for itself."""

    def __new__(cls, *values: Any) -> "_Parts":
        return super().__new__(cls, values)


def _separated(values: Any) -> list[Any]:
    parts: list[Any] = []
    for value in values:
        parts.extend((", ", value) if parts else (value,))
    return parts


def _shown_rows(*rows: tuple[str, Any]):
    """The rows of a table with each stored or live value masked, not cut."""

    for label, value in rows:
        if isinstance(value, _Parts):
            yield label, "".join(str(shown(part)) for part in value)
        else:
            yield label, shown(value)


def _cut(value: Any, limit: int | None = None) -> str:
    """Masked ``value`` as text. A cut never leaves a part of a marker."""

    text = _text(value, None)
    return text if limit is None else cut_text(text, limit)


def _shown(value: Any, limit: int | None = None) -> str:
    """A stored or live value as a page shows it (HAMCP-779, 761, 859).

    Masked as the single value it is, then made a text, then cut. For shown
    text only: a form value, a link and a comparison take the value itself.
    """

    return _cut(shown(value), limit)


def _shown_path(path: Any) -> tuple[str, bool]:
    """A JSON pointer as a page shows it, and whether a part is hidden.

    It is read as a whole and part by part, there with ``~1`` and ``~0``
    undone: a ``/`` inside a key is written ``~1``. When the two readings hide
    different text, the whole path is hidden.
    """

    text = str(path)
    whole = shown(text)
    parts = []
    for part in text.split("/"):
        plain = part.replace("~1", "/").replace("~0", "~")
        safe = shown(plain)
        parts.append(
            part if safe == plain else safe.replace("~", "~0").replace("/", "~1")
        )
    by_part = "/".join(parts)
    if whole == text:
        return by_part, by_part != text
    if by_part == text or by_part == whole:
        return whole, True
    return secret_set.marker(), True


def _text(value: Any, limit: int | None) -> str:
    raw = str(value or "")
    safe = "".join(
        character
        if not unicodedata.category(character).startswith("C") or character in "\n\r\t"
        else "�"
        for character in raw
    )
    return safe[:limit]


def _render_record_view(view: dict[str, Any]) -> str:
    """Metadata only; every value is escaped and length-bounded."""

    failure = view.get("failure") if isinstance(view.get("failure"), dict) else {}
    acknowledgement = (
        view.get("acknowledgement") if isinstance(view.get("acknowledgement"), dict) else {}
    )
    rows = (
        ("Kind", view.get("record_kind")),
        ("Identifier", view.get("record_id")),
        ("Stored identifier", view.get("stored_identity")),
        ("Readable", view.get("readable")),
        ("Type", view.get("record_type")),
        ("Status", view.get("status")),
        ("Created", view.get("created_at")),
        ("Updated", view.get("updated_at")),
        ("Policy class", view.get("policy_class")),
        ("Failure reason code", failure.get("reason_code")),
        ("Failure category", failure.get("category")),
        ("Unreadable fields", _Parts(*_separated(view.get("unreadable_fields") or [])) if view.get("unreadable_fields") else "none"),
        ("Acknowledgement", acknowledgement.get("state")),
        ("Classification", acknowledgement.get("classification")),
        ("Audit pending", acknowledgement.get("audit_pending")),
        ("Fingerprint", view.get("record_fingerprint")),
    )
    table = "".join(
        f"<tr><th>{escape(label)}</th><td><code>{escape(_cut(value, 160))}</code></td></tr>"
        for label, value in _shown_rows(*rows)
    )
    events = "".join(
        "<li>{} ({})</li>".format(
            escape(_shown(event.get("event"), 96)),
            escape(_shown(event.get("result_status") or event.get("state_after"), 64)),
        )
        for event in (view.get("events") or [])[:_MAX_RECORD_EVENTS]
        if isinstance(event, dict)
    )
    truncated = "<p>Later events are not shown.</p>" if view.get("events_truncated") else ""
    return (
        f"<table>{table}</table><h2>Events in order</h2>"
        + (f"<ol>{events}</ol>" if events else "<p>None.</p>")
        + truncated
    )


def _typed_state_value(value: Any, *, requested: bool) -> str:
    if value is None:
        return "any" if requested else "not reported"
    # The mask reads the value itself; the verdict beside it never this text.
    return _cut(str(shown(value)), 64)


def _typed_audit_status(result: Any) -> str:
    """State whether the release audit entry exists; never imply one that does not."""
    if result.get("audit_recorded") is True:
        return '<p class="typed-audit-status">Audit entry: recorded.</p>'
    reason = result.get("audit_unrecorded_reason")
    detail = {
        "audit_disabled": "auditing is disabled; the entry is written when auditing is enabled",
        "audit_write_failed": "the audit write failed; recovery retries it",
    }.get(reason, "not confirmed")
    return (
        '<p class="typed-audit-status">Audit entry: not recorded ('
        f"{escape(_shown(reason or 'unknown', 32))}: {escape(detail)}).</p>"
    )


def _typed_state_comparison(rows: Any, matches: bool, read_label: str) -> str:
    """Requested and read values side by side, with an explicit verdict."""

    body = "".join(
        "<tr><th>{}</th><td><code>{}</code></td><td><code>{}</code></td><td>{}</td></tr>".format(
            escape(_shown(field, 32)),
            escape(_typed_state_value(requested, requested=True)),
            escape(_typed_state_value(read, requested=False)),
            "same" if requested is None or requested == read else "<strong>DIFFERENT</strong>",
        )
        for field, requested, read in rows
    )
    verdict = (
        "The read state matches the requested state."
        if matches
        else "The read state DIFFERS from the requested state."
    )
    return (
        f'<h2>Requested state compared with {escape(read_label.lower())}</h2>'
        '<table class="typed-state-comparison"><thead><tr><th>Field</th>'
        f"<th>Requested</th><th>{escape(read_label)}</th><th>Comparison</th></tr></thead>"
        f"<tbody>{body}</tbody></table>"
        f'<p><strong>{escape(verdict)}</strong></p>'
    )


def _page(title: str, content: str, *, prefix: str | None = None) -> str:
    navigation = ""
    if prefix is not None:
        approvals_href = escape(f"{prefix}/", quote=True)
        f3_href = escape(f"{prefix}/f3", quote=True)
        records_href = escape(f"{prefix}/records", quote=True)
        navigation = (
            '<nav aria-label="Approval panel navigation">'
            f'<a href="{approvals_href}">Approvals</a>'
            f'<a href="{f3_href}">F3 reconciliation</a>'
            f'<a href="{records_href}">Stuck records</a>'
            "</nav>"
        )
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><title>{title}</title>
<style>{styles}</style></head><body>{navigation}<h1>{title}</h1>{content}</body></html>""".format(
        title=escape(_text(title, 160)),
        content=content,
        navigation=navigation,
        styles=_APPROVAL_PAGE_STYLES,
    )


def _bounded_operation_summaries(
    review: dict[str, Any],
) -> tuple[list[dict[str, Any]], str | None]:
    """Validate the persisted raw-config-free projection before rendering."""

    if "operation_summaries" not in review:
        return [], None
    raw = review.get("operation_summaries")
    if not isinstance(raw, list):
        return [], "The ordered-operation review projection is malformed."
    if not 1 <= len(raw) <= MAX_REVIEW_OPERATIONS:
        return (
            [item for item in raw[:MAX_REVIEW_OPERATIONS] if isinstance(item, dict)],
            f"The plan cannot be approved because its review projection must contain 1 to {MAX_REVIEW_OPERATIONS} operations.",
        )
    if any(not isinstance(item, dict) for item in raw):
        return [], "The ordered-operation review projection is malformed."
    operations = [dict(item) for item in raw]
    projections: list[dict[str, Any]] = []
    for expected_index, operation in enumerate(operations):
        projection = operation.get("semantic_projection")
        digest = operation.get("semantic_projection_hash")
        if projection is None and digest is None:
            return (
                operations,
                "This historical plan lacks the complete, hash-bound Beta 22 "
                "semantic projection and cannot be approved or dispatched. "
                "Create a new plan.",
            )
        if (
            not isinstance(projection, dict)
            or set(projection) != {
                "projection_schema_version",
                "projection_complete",
                "operation_index",
                "operation_id",
                "operation_type",
                "resource",
                "risk",
                "changes",
                "redacted_change_count",
                "binding",
            }
            or not isinstance(digest, str)
            or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            return (
                operations,
                "The plan cannot be approved because its semantic projection binding is malformed.",
            )
        if (
            projection.get("projection_schema_version")
            != SEMANTIC_PROJECTION_SCHEMA_VERSION
            or projection.get("projection_complete") is not True
            or projection.get("operation_index")
            != operation.get("order")
            or projection.get("operation_index") != expected_index
            or projection.get("operation_id")
            != operation.get("operation_id")
            or projection.get("operation_type")
            != operation.get("action")
        ):
            return (
                operations,
                "The plan cannot be approved because its semantic projection identity is incomplete or malformed.",
            )
        resource = projection.get("resource")
        if not isinstance(resource, dict) or resource != {
            "resource_type": operation.get("resource_type"),
            "resource_subtype": operation.get("helper_type"),
            "target_id": operation.get("target_id"),
        }:
            return (
                operations,
                "The plan cannot be approved because its semantic projection target is malformed.",
            )
        risk = projection.get("risk")
        if (
            not isinstance(risk, dict)
            or set(risk) != {
                "risk_classification",
                "policy_classification",
                "physical_impact_classification",
            }
            or risk["risk_classification"] != operation.get("risk_level")
            or not isinstance(risk["policy_classification"], str)
            or not isinstance(risk["physical_impact_classification"], str)
        ):
            return (
                operations,
                "The plan cannot be approved because its semantic projection risk classification is malformed.",
            )
        changes = projection.get("changes")
        if not isinstance(changes, list):
            return (
                operations,
                "The plan cannot be approved because its semantic change collection is malformed.",
            )
        redacted_change_count = 0
        paths: set[str] = set()
        # HAMCP-346 J-5: the page renders a value only where the projection
        # rule for this resource allows one.
        length_only = length_only_pointers(
            resource["resource_type"], resource["resource_subtype"]
        )
        for change_index, change in enumerate(changes):
            if (
                not isinstance(change, dict)
                or set(change) != {
                    "change_index",
                    "path",
                    "change_type",
                    "before",
                    "after",
                    "sensitive_value_redacted",
                }
                or change["change_index"] != change_index
                or not isinstance(change["path"], str)
                or not change["path"].startswith("/")
                or change["path"] in paths
                or change["change_type"]
                not in {"added", "modified", "removed"}
                or not isinstance(change["sensitive_value_redacted"], bool)
                or not _review_snapshot_is_valid(change["before"])
                or not _review_snapshot_is_valid(change["after"])
            ):
                return (
                    operations,
                    "The plan cannot be approved because one of its semantic changes is malformed.",
                )
            paths.add(change["path"])
            before_state = change["before"]["state"]
            after_state = change["after"]["state"]
            expected_type = (
                "added"
                if before_state == "absent"
                else "removed"
                if after_state == "absent"
                else "modified"
            )
            redacted = (
                before_state == "redacted" or after_state == "redacted"
            )
            if (
                change["change_type"] != expected_type
                or change["sensitive_value_redacted"] is not redacted
                or not length_only_change_is_consistent(
                    length_only, change["path"], before_state, after_state
                )
            ):
                return (
                    operations,
                    "The plan cannot be approved because one of its semantic changes is inconsistent.",
                )
            redacted_change_count += int(redacted)
        if projection.get("redacted_change_count") != redacted_change_count:
            return (
                operations,
                "The plan cannot be approved because its protected-change accounting is malformed.",
            )
        binding = projection.get("binding")
        if (
            not isinstance(binding, dict)
            or set(binding) != {
                "current_state_fingerprint",
                "prepared_config_hash",
                "raw_prepared_config_hash",
                "normalized_prepared_config_hash",
                "projection_hash",
            }
            or binding["projection_hash"] != digest
            or any(
                not isinstance(binding[key], str)
                for key in binding
            )
        ):
            return (
                operations,
                "The plan cannot be approved because its semantic projection binding is malformed.",
            )
        try:
            if projection_hash(projection) != digest:
                raise SemanticProjectionError("projection_hash_mismatch")
            if (
                len(canonical_projection_bytes(projection))
                > MAX_SEMANTIC_PROJECTION_BYTES_PER_OPERATION
            ):
                raise SemanticProjectionError(
                    "projection_size_limit_exceeded"
                )
        except SemanticProjectionError:
            return (
                operations,
                "The plan cannot be approved because its semantic projection hash or size boundary is invalid.",
            )
        projections.append(projection)
    try:
        plan_projection_size = len(
            canonical_projection_bytes(projections)
        )
    except SemanticProjectionError:
        return (
            operations,
            "The plan cannot be approved because its semantic projection cannot be serialized safely.",
        )
    if plan_projection_size > MAX_SEMANTIC_PROJECTION_BYTES_PER_PLAN:
        return (
            operations,
            "The plan cannot be approved because its complete semantic projection exceeds the declared product boundary.",
        )
    return operations, None


def _review_snapshot_is_valid(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    state = value.get("state")
    if state == "absent":
        return set(value) == {"state"}
    if state == "redacted":
        categories = value.get("categories")
        return bool(
            set(value) == {"state", "categories"}
            and isinstance(categories, list)
            and categories
            and categories == sorted(set(categories))
            and all(isinstance(item, str) and item for item in categories)
        )
    if state == "length_only":
        return set(value) == {"state", "length"} and length_is_valid(
            value["length"]
        )
    if state != "value" or set(value) != {"state", "value"}:
        return False
    try:
        canonical_projection_bytes(value["value"])
    except SemanticProjectionError:
        return False
    return True


def _bounded_dashboard_review(
    review: dict[str, Any],
) -> tuple[list[dict[str, Any]], str | None]:
    """Validate complete persisted dashboard authority before rendering."""

    dashboard_review = review.get("dashboard_review")
    if not isinstance(dashboard_review, dict):
        return [], "The complete dashboard approval projection is unavailable."
    try:
        operations = validate_dashboard_approval_projection(
            dashboard_review.get("approval_projection")
        )
    except ApprovalProjectionError:
        return [], (
            "The plan cannot be approved because its complete dashboard "
            "projection is malformed, incomplete, unbound, or oversized."
        )
    return [dict(operation) for operation in operations], None


def _summary_scalar(value: Any, limit: int) -> str:
    if isinstance(value, (dict, list, tuple, set)):
        return "[structured value omitted]"
    return _shown(value, limit)


def _operation_target(operation: dict[str, Any]) -> tuple[str, str]:
    target_type = operation.get("resource_type") or "unknown"
    if target_type == "helper" and operation.get("helper_type"):
        target_type = f"helper/{_summary_scalar(operation.get('helper_type'), 32)}"
    else:
        target_type = _summary_scalar(target_type, 64)
    target_id = operation.get("target_id") or "unknown"
    return _cut(target_type, 64), _summary_scalar(target_id, 160)


def _operation_dependencies(operation: dict[str, Any]) -> str:
    dependencies = operation.get("depends_on", [])
    if not isinstance(dependencies, list):
        return "invalid"
    values = [
        _summary_scalar(value, 64)
        for value in dependencies[:MAX_REVIEW_OPERATIONS]
        if not isinstance(value, (dict, list, tuple, set))
    ]
    return ", ".join(values) if values else "none"


def _operation_risk(operation: dict[str, Any]) -> tuple[str, str]:
    level = operation.get("risk_level")
    if isinstance(level, (dict, list, tuple, set)):
        level = "unknown"
    reasons = operation.get("risk_reasons", [])
    if not isinstance(reasons, list):
        reasons = []
    safe_reasons = [
        _summary_scalar(value, 300)
        for value in reasons[:MAX_STEP_WARNINGS]
        if not isinstance(value, (dict, list, tuple, set))
    ]
    return _summary_scalar(level or "unknown", 32), "; ".join(safe_reasons) or "none reported"


_HIDDEN_IN_PROJECTION = (
    "A secret is hidden in the values below. The approval covers the stored "
    "values, hidden parts included."
)


def _hides_a_value(snapshot: Any) -> bool:
    if not isinstance(snapshot, dict) or snapshot.get("state") != "value":
        return False
    value = snapshot.get("value")
    return shown(value) is not value


def _render_projection_snapshot(snapshot: dict[str, Any]) -> str:
    """One checked value of a projection.

    The projection was checked as it is stored. Only this copy is masked,
    before it becomes JSON text, keys included.
    """

    state = snapshot.get("state")
    if state == "absent":
        return "<em>absent</em>"
    if state == "redacted":
        categories = ", ".join(
            _shown(str(item)) for item in snapshot.get("categories", [])
        )
        return (
            "<strong>Protected value changed</strong> "
            f"<code>({escape(categories)})</code>"
        )
    if state == "length_only":
        # HAMCP-346 J-5: presence and length are all the projection holds.
        length = snapshot.get("length")
        if not length_is_valid(length):
            return "<span class=\"danger\">Invalid projected value</span>"
        if length is None:
            size = "not text"
        else:
            size = f"{length} character" + ("" if length == 1 else "s")
        return f"<strong>Value not shown</strong> <code>({size})</code>"
    value = snapshot.get("value")
    masked = shown(value)
    try:
        encoded = json.dumps(
            masked,
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError):
        return "<span class=\"danger\">Invalid projected value</span>"
    safe = escape(encoded)
    if len(encoded) <= 200 and "\n" not in encoded:
        return f"<code>{safe}</code>"
    # With a hidden part neither "complete" nor the size of the value is said.
    heading = (
        f"Inspect complete value ({len(encoded.encode('utf-8'))} UTF-8 bytes)"
        if masked is value
        else "A secret is hidden here"
    )
    return (
        f"<details><summary>{heading}</summary>"
        f"<pre><code>{safe}</code></pre></details>"
    )


def _render_complete_semantic_projection(
    operation: dict[str, Any],
) -> str:
    projection = operation.get("semantic_projection")
    if not isinstance(projection, dict):
        return (
            "<p class=\"danger\">The authoritative semantic projection "
            "is unavailable.</p>"
        )
    risk = projection.get("risk", {})
    binding = projection.get("binding", {})
    changes = projection.get("changes", [])
    identity_rows = (
        ("Projection schema", shown(projection.get("projection_schema_version"))),
        ("Projection complete", projection.get("projection_complete")),
        ("Policy classification", shown(risk.get("policy_classification"))),
        (
            "Physical impact",
            shown(risk.get("physical_impact_classification")),
        ),
        ("Projection hash", binding.get("projection_hash")),
        ("Prepared configuration hash", binding.get("prepared_config_hash")),
        ("Protected changes", projection.get("redacted_change_count")),
    )
    identity = "<table>" + "".join(
        "<tr><th>{}</th><td><code>{}</code></td></tr>".format(
            escape(label), escape(_cut(str(value), 256))
        )
        for label, value in identity_rows
    ) + "</table>"
    hidden = False
    if not changes:
        change_table = "<p>No semantic configuration changes.</p>"
    else:
        rows = []
        for change in changes:
            path, path_hidden = _shown_path(change.get("path"))
            hidden = (
                hidden
                or path_hidden
                or _hides_a_value(change.get("before"))
                or _hides_a_value(change.get("after"))
            )
            rows.append(
                "<tr><td><code>{}</code></td><td>{}</td>"
                "<td>{}</td><td>{}</td></tr>".format(
                    escape(path),
                    escape(_shown(str(change.get("change_type")))),
                    _render_projection_snapshot(change.get("before", {})),
                    _render_projection_snapshot(change.get("after", {})),
                )
            )
        change_table = (
            "<table><tr><th>Semantic path</th><th>Change</th>"
            "<th>Before</th><th>After</th></tr>"
            + "".join(rows)
            + "</table>"
        )
    heading = (
        f"<h4>Semantic changes</h4><p><strong>{_HIDDEN_IN_PROJECTION}</strong></p>"
        if hidden
        else "<h4>Complete semantic changes</h4>"
    )
    return (
        "<h4>Authoritative semantic approval projection</h4>"
        f"{identity}{heading}{change_table}"
    )


def _render_complete_dashboard_projection(
    operations: list[dict[str, Any]],
) -> str:
    """Render complete inert JSON for every declared dashboard patch unit."""

    rows: list[str] = []
    hidden = False
    for operation in operations:
        path, path_hidden = _shown_path(operation.get("path"))
        hidden = (
            hidden
            or path_hidden
            or _hides_a_value(operation.get("previous"))
            or _hides_a_value(operation.get("proposed"))
        )
        rows.append(
            "<li><table>"
            "<tr><th>Operation ID</th><td><code>{}</code></td></tr>"
            "<tr><th>Operation</th><td><code>{}</code></td></tr>"
            "<tr><th>Exact path</th><td><code>{}</code></td></tr>"
            "</table><h4>Existing target</h4>{}"
            "<h4>Approved target</h4>{}</li>".format(
                escape(_shown(str(operation.get("operation_id")))),
                escape(_shown(str(operation.get("operation")))),
                escape(path),
                _render_projection_snapshot(operation.get("previous", {})),
                _render_projection_snapshot(operation.get("proposed", {})),
            )
        )
    notice = (
        "Dashboard values below are untrusted inert data and are not executed "
        f"by this page. <strong>{_HIDDEN_IN_PROJECTION}</strong>"
        if hidden
        else "Dashboard values below are untrusted inert data. They are displayed "
        "completely for approval and are not executed by this page."
    )
    return (
        "<h2>Complete declared dashboard changes</h2>"
        f"<p>{notice}</p><ol>"
        + "".join(rows)
        + "</ol>"
    )


def _render_operation_summaries(operations: list[dict[str, Any]]) -> str:
    rendered: list[str] = []
    for ordinal, operation in enumerate(operations, start=1):
        operation_id = _summary_scalar(
            operation.get("operation_id") or ordinal,
            64,
        )
        declared_order = operation.get("order")
        position = _summary_scalar(
            str(ordinal if declared_order is None else declared_order),
            16,
        )
        operation_name = _summary_scalar(
            operation.get("action") or "unknown",
            80,
        )
        target_type, target_id = _operation_target(operation)
        risk_level, risk_reasons = _operation_risk(operation)
        rows = [
            ("Step", position),
            ("Operation ID", operation_id),
            ("Operation", operation_name),
            ("Typed target", f"{target_type}: {target_id}"),
            ("Depends on", _operation_dependencies(operation)),
            ("Risk", risk_level),
            ("Risk reasons", risk_reasons),
            (
                "Validation",
                (
                    "valid"
                    if operation.get("validation_valid") is True
                    else "invalid"
                    if operation.get("validation_valid") is False
                    else "not reported"
                ),
            ),
            (
                "Batch rollback",
                "unavailable; remediation requires a new inspected and approved plan",
            ),
        ]
        summary_table = "<table>" + "".join(
            "<tr><th>{}</th><td><code>{}</code></td></tr>".format(
                escape(label),
                escape(value),
            )
            for label, value in rows
        ) + "</table>"

        semantic_detail = _render_complete_semantic_projection(operation)

        warnings = operation.get("warnings", [])
        if not isinstance(warnings, list):
            warnings = []
        safe_warnings = [
            _summary_scalar(value, 500)
            for value in warnings[:MAX_STEP_WARNINGS]
            if not isinstance(value, (dict, list, tuple, set))
        ]
        warning_block = (
            "<h4>Step warnings</h4><ul>"
            + "".join(f"<li>{escape(value)}</li>" for value in safe_warnings)
            + "</ul>"
            if safe_warnings
            else "<h4>Step warnings</h4><p>None reported.</p>"
        )
        rendered.append(
            f"<li><h3>Step {escape(position)}: {escape(operation_name)}</h3>"
            f"{summary_table}{semantic_detail}{warning_block}</li>"
        )
    return (
        "<h2>Ordered configuration operations</h2>"
        "<p class=\"danger\"><strong>This plan is non-atomic.</strong> "
        "Apply stops on the first failure. Earlier verified changes remain in "
        "place, later steps are not attempted, and no automatic rollback occurs. "
        "Batch rollback is unavailable. After any partial result, inspect the "
        "actual Home Assistant state and create a new exact plan; remediation "
        "requires a new external approval.</p>"
        "<ol>"
        + "".join(rendered)
        + "</ol>"
    )


def _render_safety_critical(
    value: Any, *, required: bool, decision_form: bool
) -> tuple[str, str, str | None]:
    """Render the HAMCP-213 per-object safety-critical section.

    Returns the read-only section, the approve-form fields (one checkbox per
    object plus the bound projection hash, only on the acknowledgement
    decision), and an error that disables approval.
    """

    if not required:
        return "", "", None
    unavailable = (
        "The safety-critical acknowledgement projection is unavailable."
    )
    if not isinstance(value, dict) or value.get("available") is not True:
        return (
            "<h2>Safety-critical acknowledgement</h2>"
            f'<p class="danger"><strong>{escape(unavailable)}</strong> '
            "Approval is disabled. Reject this plan and create a new bounded plan.</p>",
            "",
            unavailable,
        )
    objects = value.get("objects")
    projection_hash = value.get("projection_hash")
    if (
        not isinstance(objects, list)
        or not objects
        or len(objects) > MAX_ACKNOWLEDGED_OBJECT_FIELDS
        or not isinstance(projection_hash, str)
        or not all(
            isinstance(item, dict)
            and isinstance(item.get("object_ref"), str)
            and re.fullmatch(r"[0-9a-f]{32}", item["object_ref"])
            for item in objects
        )
    ):
        return (
            "<h2>Safety-critical acknowledgement</h2>"
            f'<p class="danger"><strong>{escape(unavailable)}</strong></p>',
            "",
            unavailable,
        )

    def effects(items: Any) -> str:
        if not isinstance(items, list) or not items:
            return "none"
        return "; ".join(
            "{} at {}".format(
                _summary_scalar(item.get("service"), 96),
                _summary_scalar(item.get("position"), 160),
            )
            for item in items[:16]
            if isinstance(item, dict)
        ) or "none"

    header = (
        "<tr><th>Object</th><th>Operation</th><th>Verdict</th>"
        "<th>Protection</th><th>Before</th><th>After</th><th>Reasons</th>"
        + ("<th>Acknowledge</th>" if decision_form else "")
        + "</tr>"
    )
    rows = []
    for item in objects:
        token = item["object_ref"]
        checkbox = (
            f'<td><input type="checkbox" name="ack_object" '
            f'value="{escape(token, quote=True)}" '
            f'form="safety-critical-acknowledgement" required></td>'
            if decision_form
            else ""
        )
        rows.append(
            "<tr>"
            f"<td><code>{escape(_summary_scalar(item.get('object_id'), 255))}</code></td>"
            f"<td><code>{escape(_summary_scalar(item.get('operation_id'), 64))}</code></td>"
            f"<td>{escape(_summary_scalar(item.get('verdict'), 32))}</td>"
            f"<td>{escape(_summary_scalar(item.get('protection'), 64))}</td>"
            f"<td>{escape(effects(item.get('before')))}</td>"
            f"<td>{escape(effects(item.get('after')))}</td>"
            f"<td>{escape(_summary_scalar(item.get('reason_codes'), 500))}</td>"
            f"{checkbox}</tr>"
        )
    section = (
        '<h2 class="danger">Safety-critical acknowledgement</h2>'
        "<p>This plan changes what a lock, alarm, valve, cover or water "
        "control does. Approving the plan is not enough: the same "
        "administrator must separately acknowledge every object below.</p>"
        f"<p>Comparison hash: <code>{escape(_text(projection_hash, 128))}</code></p>"
        "<table>" + header + "".join(rows) + "</table>"
    )
    fields = (
        f'<input type="hidden" name="ack_projection_hash" '
        f'value="{escape(_text(projection_hash, 128), quote=True)}">'
        if decision_form
        else ""
    )
    return section, fields, None


def _render_review(prefix: str, review: dict[str, Any], csrf: str) -> str:
    def row(label: str, value: Any) -> str:
        text = next(_shown_rows((label, value)))[1]
        return f"<tr><th>{escape(label)}</th><td><code>{escape(_cut(text, 2_000))}</code></td></tr>"

    def made_here(label: str, value: Any) -> str:
        # An id or a hash that the server makes itself is never masked.
        return f"<tr><th>{escape(label)}</th><td><code>{escape(_text(value, 2_000))}</code></td></tr>"

    operation_summaries, operation_projection_error = (
        _bounded_operation_summaries(review)
    )
    has_operation_projection = "operation_summaries" in review
    has_dashboard_projection = "dashboard_review" in review
    dashboard_operations: list[dict[str, Any]] = []
    dashboard_projection_error: str | None = None
    if has_dashboard_projection:
        dashboard_operations, dashboard_projection_error = (
            _bounded_dashboard_review(review)
        )
    projection_error = operation_projection_error or dashboard_projection_error
    rows = [
        row("Title", review.get("title")),
        row("Description", review.get("description")),
        made_here("Plan ID", review.get("plan_id")),
        made_here("Exact plan hash", review.get("plan_hash")),
        row("Plan version", review.get("plan_version")),
        row("Approval kind", review.get("approval_kind")),
        row(
            "Operation",
            (
                "ordered_configuration_plan"
                if has_operation_projection
                else review.get("operation")
            ),
        ),
        row(
            "Target",
            (
                f"{len(operation_summaries)} typed operations"
                if has_operation_projection and not operation_projection_error
                else (
                    f"{len(dashboard_operations)} dashboard patch operations"
                    if has_dashboard_projection and not dashboard_projection_error
                    else (
                        "review projection unavailable"
                        if has_operation_projection or has_dashboard_projection
                        else _Parts(review.get("target_type"), ": ", review.get("target_id"))
                    )
                )
            ),
        ),
        row("Risk", review.get("risk_level")),
        row("Policy class", review.get("policy_class")),
        row("Risk delta", review.get("risk_delta")),
        row("Physical consequence", review.get("physical_consequence")),
        row("Policy reason codes", review.get("policy_reason_codes")),
        made_here("Policy decision hash", review.get("policy_decision_hash")),
        row("Administrator action", review.get("approval_action")),
        row("Approval bundle state", review.get("approval_bundle_state")),
        row(
            "Same administrator required",
            review.get("same_principal_requirement"),
        ),
        row("Plan expiration", review.get("expires_at")),
        row("Challenge expiration", review.get("challenge_expires_at")),
        row("MCP request note (not human approval)", review.get("request_note")),
        row("Validation", "valid" if review.get("validation_valid") else "invalid"),
        row("Apply currently allowed", review.get("apply_allowed")),
        row("Approval state", review.get("approval_state")),
    ]
    if review.get("approval_kind") == "rollback":
        rows.extend(
            [
                row("Original apply timestamp", review.get("original_apply_timestamp")),
                made_here("Current post-apply fingerprint", review.get("current_post_apply_fingerprint")),
                made_here("Snapshot fingerprint", review.get("snapshot_fingerprint")),
                row("Rollback target", review.get("rollback_target")),
            ]
        )
    changes = review.get("changed_fields") or []
    if has_operation_projection and not projection_error:
        change_table = _render_operation_summaries(operation_summaries)
    elif has_operation_projection:
        change_table = (
            "<h2>Ordered configuration operations</h2>"
            f"<p class=\"danger\"><strong>{escape(projection_error or 'The review projection is unavailable.')}</strong> "
            "Approval is disabled. Reject this plan and create a new bounded plan.</p>"
        )
    elif has_dashboard_projection and not projection_error:
        change_table = _render_complete_dashboard_projection(
            dashboard_operations
        )
    elif has_dashboard_projection:
        change_table = (
            "<h2>Complete declared dashboard changes</h2>"
            f"<p class=\"danger\"><strong>{escape(projection_error or 'The dashboard review projection is unavailable.')}</strong> "
            "Approval is disabled. Reject this plan and create a new bounded plan.</p>"
        )
    elif changes:
        change_rows = "".join(
            "<tr><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                escape(_summary_scalar(item.get("field"), 160)),
                escape(_summary_scalar(item.get("before"), 500)),
                escape(_summary_scalar(item.get("after"), 500)),
            )
            for item in changes[:50]
            if isinstance(item, dict)
        )
        change_table = "<h2>Bounded change summary</h2><table><tr><th>Field</th><th>Before</th><th>After</th></tr>" + change_rows + "</table>"
    else:
        change_table = "<h2>Bounded change summary</h2><p>No changed-field summary is available.</p>"
    warnings = "".join(f"<li>{escape(_shown(value, 500))}</li>" for value in (review.get("warnings") or [])[:20])
    warning_block = f"<h2>Warnings</h2><ul>{warnings}</ul>" if warnings else "<h2>Warnings</h2><p>None reported.</p>"
    hidden = "".join(
        f'<input type="hidden" name="{escape(name, quote=True)}" value="{escape(_text(value, 256), quote=True)}">'
        for name, value in (
            ("challenge_id", review.get("challenge_id")),
            ("plan_hash", review.get("plan_hash")),
            ("approval_kind", review.get("approval_kind")),
            ("approval_action", review.get("approval_action")),
            ("csrf", csrf),
        )
    )
    plan_id = escape(_text(review.get("plan_id"), 64), quote=True)
    approve_action = escape(f"{prefix}/plans/{plan_id}/approve", quote=True)
    reject_action = escape(f"{prefix}/plans/{plan_id}/reject", quote=True)
    elevated_acknowledgement = (
        review.get("approval_action")
        == "elevated_risk_acknowledgement"
    )
    safety_acknowledgement = (
        review.get("approval_action")
        == "safety_critical_acknowledgement"
    )
    safety_required = (
        review.get("second_action") == "safety_critical_acknowledgement"
    )
    safety_section, safety_fields, safety_error = _render_safety_critical(
        review.get("safety_critical_acknowledgement"),
        required=safety_required,
        decision_form=safety_acknowledgement,
    )
    projection_error = projection_error or safety_error
    action_label = (
        "Acknowledge these safety-critical changes"
        if safety_acknowledgement
        else "Acknowledge elevated risk"
        if elevated_acknowledgement
        else "Approve exact plan"
    )
    action_explanation = (
        "The same authenticated Home Assistant administrator who approved "
        "the plan must check every listed safety-critical object to confirm "
        "its changed physical effect. Every object must be checked."
        if safety_acknowledgement
        else "The same authenticated Home Assistant administrator who approved "
        "the plan must separately acknowledge the displayed elevated risk "
        "and physical consequence."
        if elevated_acknowledgement
        else (
            "This action approves the exact plan. A separate safety-critical "
            "acknowledgement of each listed object will be required on the "
            "subsequent page."
            if safety_required
            else "This action approves the exact plan. A separate elevated-risk "
            "acknowledgement will be required on the subsequent page."
            if review.get("same_principal_requirement") is True
            else "This action approves the exact plan and completes the "
            "required owner decision. No separate elevated-risk "
            "acknowledgement is required."
        )
    )
    approve_form = (
        f'<p>{escape(action_explanation)}</p>'
        f'<form method="post" action="{approve_action}"'
        + (' id="safety-critical-acknowledgement"' if safety_acknowledgement else "")
        + f'>{hidden}{safety_fields}<button type="submit">{escape(action_label)}</button></form>'
        if not projection_error
        else ""
    )
    forms = (
        approve_form
        + f'<form method="post" action="{reject_action}">{hidden}<button class="danger" type="submit">Reject plan</button></form>'
        + "<p>Approval is bound to the exact hash and approval kind shown above. This page does not apply or roll back the change.</p>"
    )
    back_link = (
        f'<p><a href="{escape(f"{prefix}/", quote=True)}">'
        "Back to pending approvals</a></p>"
    )
    return _page(
        "Review governed change",
        back_link
        + "<table>"
        + "".join(rows)
        + "</table>"
        + change_table
        + safety_section
        + warning_block
        + forms,
        prefix=prefix,
    )
