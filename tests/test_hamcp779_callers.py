"""HAMCP-779 (S1): every place that screens text, and with which rule.

The tables name each caller by file, function and rule, as the design does. A
new caller, a caller that changes its rule, an alias and a caller that is gone
all fail here, so the choice is made on purpose each time:

* ``strict``: new content or an answer; the finder decides.
* ``stored``: the verdict of the release before the finder, text as it hides it.
* ``judge``: the verdict of that release, and the value unchanged where it has none.
"""

from __future__ import annotations

import ast
from collections import Counter
from functools import cache
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
SERVICE = "governance/service.py"
GOVERNANCE = "ChangeGovernanceService."

SCREENS = {
    "persistence_safety_errors", "rescan_stored_plan", "sanitize_stored_record",
    "screen_plan_content", "sanitize_untrusted_data", "redact_data",
}
# Outside these places the ordinary call answers a read and stores nothing.
SCOPE = ("governance/", "f3", "dependency/", "providers/")
RULES = {"stored_plan=True": "stored", "stored_record=True": "judge", "judge=judge": "judge"}
# The rule of a call without one of these arguments.
DEFAULTS = {"rescan_stored_plan": "stored", "screen_plan_content": "judge", "sanitize_stored_record": "judge"}

# (function called, file, caller, rule): number of calls.
STORED = {
    # Load, start, health, save and the restore from quarantine: the answer only.
    ("persistence_safety_errors", SERVICE, "_require_safe_persisted_plan", "stored"): 1,
    ("persistence_safety_errors", "governance/storage.py", "ChangePlanRepository._screen_new_content", "stored"): 1,
    ("persistence_safety_errors", "governance/storage.py", "ChangePlanRepository._verified_quarantined_bytes",
     "stored"): 1,
    ("screen_plan_content", "governance/storage.py", "ChangePlanRepository._screen_new_content", "judge"): 1,
    ("rescan_stored_plan", "governance/resources.py", "persistence_safety_errors", "stored"): 1,
    # Plan replies and the review summary: the text is shown.
    ("rescan_stored_plan", SERVICE, GOVERNANCE + "_public_plan_observability_projection", "stored"): 1,
    ("rescan_stored_plan", SERVICE, GOVERNANCE + "_public_steps", "stored"): 1,
    ("rescan_stored_plan", SERVICE, GOVERNANCE + "_review_summary", "stored"): 2,
    ("rescan_stored_plan", SERVICE, GOVERNANCE + "_safety_critical_review", "stored"): 1,
}
JUDGED = {
    # Values that are hashed or compared with a stored hash.
    ("rescan_stored_plan", SERVICE, GOVERNANCE + "_review_summary", "judge"): 1,
    ("persistence_safety_errors", "governance/resources.py", "validate_resource", "judge"): 1,
    ("persistence_safety_errors", SERVICE, GOVERNANCE + "_called_script_snapshot.read_script", "judge"): 1,
    ("sanitize_stored_record", "governance/resources.py", "persistence_safety_errors", "judge"): 1,
    ("sanitize_stored_record", "governance/semantic_projection.py", "_review_snapshot", "judge"): 1,
    ("sanitize_stored_record", "f3_dashboard/approval_projection.py",
     "validate_dashboard_approval_projection", "judge"): 1,
    **{("sanitize_stored_record", "dependency/models.py", name, "judge"): 1
       for name in ("_bounded_evidence_loss", "_bounded_evidence_text", "_digest_own_path_context")},
}
STRICT = {
    # New content of a plan.
    ("persistence_safety_errors", SERVICE, GOVERNANCE + "_require_strict_new_plan", "strict"): 1,
    ("persistence_safety_errors", SERVICE, GOVERNANCE + "_refused_resource", "strict"): 1,
    ("persistence_safety_errors", SERVICE, GOVERNANCE + "_identifier_details", "strict"): 1,
    ("persistence_safety_errors", SERVICE, GOVERNANCE + "create_plan", "strict"): 2,
    ("persistence_safety_errors", SERVICE, GOVERNANCE + "_create_configuration_plan", "strict"): 2,
    ("persistence_safety_errors", SERVICE, GOVERNANCE + "create_dashboard_update_plan", "strict"): 3,
    ("persistence_safety_errors", SERVICE, GOVERNANCE + "_dashboard_changed_sensitive_paths", "strict"): 1,
    ("sanitize_untrusted_data", SERVICE, GOVERNANCE + "create_dashboard_update_plan", "strict"): 1,
    ("sanitize_untrusted_data", SERVICE, "_sanitize_configuration_caller_context", "strict"): 1,
    ("sanitize_untrusted_data", "governance/resources.py", "persistence_safety_errors", "strict"): 1,
    # New text beside a plan.
    ("sanitize_untrusted_data", SERVICE, GOVERNANCE + "approve", "strict"): 1,
    ("sanitize_untrusted_data", SERVICE, GOVERNANCE + "acknowledge_governance_record", "strict"): 1,
    ("sanitize_untrusted_data", "governance/config_validation.py", "normalize_configuration_validation",
     "strict"): 2,
    ("sanitize_untrusted_data", "governance/operational_lifecycle.py",
     "OperationalLifecycleGateway.configuration_validation", "strict"): 1,
    ("sanitize_untrusted_data", "governance/record_inspection.py", "_Screen.open", "strict"): 1,
    # Dependency evidence: the limit on identifiers shaped like a token.
    ("sanitize_untrusted_data", "dependency/bounded_sources.py", "_shown", "strict"): 1,
    ("sanitize_untrusted_data", "dependency/script_calls.py", "extract_script_calls", "strict"): 1,
    ("sanitize_untrusted_data", "dependency/script_calls.py", "extract_script_calls.add", "strict"): 1,
    ("sanitize_untrusted_data", "dependency/script_sources.py", "select_script_candidates", "strict"): 1,
    ("sanitize_untrusted_data", "dependency/service.py", "_exit_text", "strict"): 1,
    ("redact_data", "dependency/extraction.py", "_bounded", "strict"): 1,
    ("redact_data", "dependency/provider.py", "DirectHaDependencyProvider._scan_sources", "strict"): 2,
    ("redact_data", "dependency/provider.py", "_EffectDisplayFilter._clean", "strict"): 1,
    ("redact_data", "dependency/provider.py", "_bounded_provider_identity", "strict"): 1,
    ("redact_data", "audit.py", "AuditLogger.sanitize", "strict"): 1,
    # Provider replies.
    ("sanitize_untrusted_data", "providers/addon_options.py", "value_screened", "strict"): 1,
    ("sanitize_untrusted_data", "providers/operational_lifecycle.py", "_safe_text", "strict"): 1,
    **{("sanitize_untrusted_data", "providers/core_dashboard.py", "CoreDashboardProvider." + name, "strict"): 1
       for name in ("_dashboard_metadata", "_get_dashboard_config", "_safe_string")},
    **{("sanitize_untrusted_data", "providers/upstream_dashboard.py", "UpstreamDashboardProvider." + name,
        "strict"): 1
       for name in ("_dashboard_metadata", "_safe_string", "get_dashboard_config.normalize")},
    **{("sanitize_untrusted_data", "providers/upstream_read_gateway.py", "UpstreamReadGateway." + name,
        "strict"): 1
       for name in ("_safe_identity_evidence", "_safe_observed_tool_name", "execute")},
}


KINDS = (ast.Call, ast.Name, ast.Attribute, ast.Import, ast.ImportFrom, ast.Constant)


@cache
def package() -> tuple[tuple[str, str, ast.AST], ...]:
    """(file, enclosing function, node) for every node a test here looks at."""

    rows = []
    for path in sorted(PACKAGE.rglob("*.py")):
        file = str(path.relative_to(PACKAGE))
        open_nodes: list[tuple[str, ast.AST]] = [("", ast.parse(path.read_text(encoding="utf-8")))]
        while open_nodes:
            name, node = open_nodes.pop()
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    open_nodes.append((f"{name}.{child.name}".lstrip("."), child))
                    continue
                if isinstance(child, KINDS):
                    rows.append((file, name, child))
                open_nodes.append((name, child))
    return tuple(rows)


def called(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    return getattr(node.func, "id", None) or getattr(node.func, "attr", None)


def callers(*names: str) -> Counter:
    return Counter((called(node), file, name) for file, name, node in package() if called(node) in names)


class CallerTests(unittest.TestCase):
    maxDiff = None

    def test_every_screen_and_its_rule(self) -> None:
        found: Counter = Counter()
        for file, name, node in package():
            what = called(node)
            if what not in SCREENS or (what == "sanitize_untrusted_data" and not file.startswith(SCOPE)):
                continue
            form = ",".join(f"{item.arg}={ast.unparse(item.value)}" for item in node.keywords
                            if item.arg in {"stored_plan", "stored_record", "judge"})
            found[what, file, name, RULES.get(form, form or DEFAULTS.get(what, "strict"))] += 1
        self.assertEqual(found, Counter({**STORED, **JUDGED, **STRICT}))

    def test_no_screen_goes_by_another_name(self) -> None:
        # An alias or a function passed on would be a caller the table misses.
        functions = {id(node.func) for _, _, node in package() if isinstance(node, ast.Call)}
        others = [
            (file, name, ast.unparse(node)) for file, name, node in package()
            if (isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in functions
                and (getattr(node, "id", None) or getattr(node, "attr", None)) in SCREENS)
            or (isinstance(node, (ast.Import, ast.ImportFrom))
                and any(item.asname and item.name in SCREENS for item in node.names))
        ]
        self.assertEqual(others, [])

    def test_the_fingerprint_of_an_inspected_record(self) -> None:
        self.assertEqual(callers("record_fingerprint"), {
            ("record_fingerprint", "governance/record_inspection.py", "_plan_view"): 1,
            ("record_fingerprint", "governance/record_inspection.py", "task_view"): 1,
        })

    def test_the_configuration_check(self) -> None:
        self.assertEqual(callers("normalize_configuration_validation"), {
            ("normalize_configuration_validation", "f3_configuration/adapter.py",
             "ConfigurationOperationAdapter._configuration_check_status"): 1,
            ("normalize_configuration_validation", "governance/operational_lifecycle.py",
             "OperationalLifecycleGateway.configuration_validation"): 1,
            ("normalize_configuration_validation", SERVICE, GOVERNANCE + "_config_check_with_details"): 1,
        })

    def test_the_readers_of_the_review_summary(self) -> None:
        found = callers("_review_summary", "pending_external_reviews", "pending_external_review",
                        "issue_external_csrf")
        page = "IngressApprovalApplication."
        self.assertEqual(found, {
            ("_review_summary", SERVICE, GOVERNANCE + "pending_external_reviews"): 1,
            ("_review_summary", SERVICE, GOVERNANCE + "pending_external_review"): 1,
            ("_review_summary", SERVICE, GOVERNANCE + "issue_external_csrf"): 1,
            ("pending_external_reviews", "application.py", "_serve"): 1,
            ("pending_external_reviews", "approval_web.py", page + "inbox"): 1,
            ("pending_external_reviews", "approval_web.py", page + "_decide"): 1,
            ("pending_external_review", "approval_web.py", page + "review"): 1,
            ("issue_external_csrf", "approval_web.py", page + "review"): 1,
        })

    def test_every_place_that_builds_an_http_answer(self) -> None:
        # ``httpx.Response`` in a client is an answer it received.
        built = {
            (file, name) for file, name, node in package()
            if (called(node) or "").endswith("Response")
            and (called(node) not in {"SuccessResponse", "FailureResponse"})
            and not file.startswith("clients/")
        }
        self.assertEqual(built, {
            # HAMCP-879: fixed text and one of two closed error codes.
            ("application.py", "_governed_changes_refused"),
            ("approval_web.py", "IngressApprovalApplication._response"),
            ("mcp_sdk_compatibility.py", "install_bounded_stateful_session_manager.bounded_handle_request"),
        })
        raw = {
            (file, name) for file, name, node in package()
            if isinstance(node, ast.Constant) and node.value == "http.response.start"
        }
        self.assertEqual(raw, {
            ("routing.py", "AuthenticatedMcpGateway._respond"),
            # These two only pass on the answers above.
            ("routing.py", "AuthenticatedMcpGateway.__call__.correlated_send"),
            ("secret_paths.py", "ResponseGuard.__call__.guarded_send"),
        })

    def test_the_only_push_route(self) -> None:
        routes = {
            (file, name) for file, name, node in package()
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and "services/notify" in node.value
        }
        self.assertEqual(routes, {
            ("clients/paths.py", ""),  # the list of allowed paths
            ("governance/approval_notifications.py", "ApprovalNotificationManager._dispatch"),
        })


if __name__ == "__main__":
    unittest.main()
