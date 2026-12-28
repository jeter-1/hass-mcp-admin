"""HAMCP-779, 761, 859 (S1): no page of the approval panel shows a secret.

The pages are taken from the routes of the application, so a new page without
a case here fails. The services behind them are stand-ins whose every stored
or live value is the planted text; pages over real records are in
``test_hamcp779_hold_pages.py``. Every value is made up.
"""

from __future__ import annotations

import html
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import httpx  # noqa: E402

from approval_identity_support import admin_verifier  # noqa: E402
from hamcp779_finder_corpus import ACCESS, GITHUB, KINDS, KNOWN  # noqa: E402
from hamcp779_stored_support import HEADERS, squashed  # noqa: E402

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.approval_web import create_approval_application  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402

PREFIX = HEADERS["X-Ingress-Path"]
HEX32, HEX64, CHILD = "ab" * 16, "cd" * 32, "ef" * 32
ORDINARY = "the hall lamp"

# The mask of the replies finds these in any text. Labelled values and a known
# secret shorter than its marker are the credential rules' work, which reads a
# text before it is stored; see ``test_hamcp779_stored_plans.py``.
TEXTS = {
    name: (text, (secret,)) for name, (text, secret, old) in KINDS.items()
    if not old or name in ("known", "known_phrase")
}
TEXTS["beside_known"] = (f"{GITHUB} {ACCESS}", (GITHUB, ACCESS))
TEXTS["behind_known"] = (ACCESS + GITHUB, (ACCESS, GITHUB))
# In front of the text, so that a limit of a page falls inside a secret, with
# at least the eight characters in front of it that ``check_hidden`` looks for.
LEADS = (0, 10, 26, 58, 84, 116, 148, 244, 488, 984, 1984)

TOKEN = r"[A-Za-z0-9_-]{43}"
CLOSED = {
    "csrf": TOKEN, "challenge_id": r"[A-Za-z0-9_-]{32}", "record_generation": r"\d{1,9}",
    "prepared_hash": "[0-9a-f]{64}", "plan_hash": "[0-9a-f]{64}",
    "record_fingerprint": "[0-9a-f]{64}", "approval_kind": "apply|rollback",
    "approval_action": "plan_approval|elevated_risk_acknowledgement|safety_critical_acknowledgement",
    "action": "rerun_observation|rerun_verification|retain_hold|"
              "release_hold_after_verified_resolution|close_manual_review_unresolved|"
              "create_governed_rollback_plan",
}
LINK = re.compile(
    re.escape(PREFIX) + "/(?:|f3|typed|records"
    "|plans/[0-9a-f]{32}(?:/approve|/reject)?"
    "|f3/[0-9a-f]{64}(?:/reconcile)?"
    "|typed/(?:fan|power|device_configuration)/[0-9a-f]{32}(?:/release)?"
    "|records/(?:change_plan|execution_task)/[0-9a-f]{32}(?:/acknowledge)?)"
)


def tags(page: str, name: str) -> list[dict[str, str]]:
    return [
        {key: html.unescape(value) for key, value in re.findall(r'([a-z-]+)="([^"]*)"', tag)}
        for tag in re.findall(rf"<{name}\b([^>]*)>", page)
    ]


def check_closed(case: unittest.TestCase, page: str) -> None:
    """Every form value and every link is one the server makes itself."""

    for field in tags(page, "input"):
        case.assertEqual(field["type"], "hidden", field)
        case.assertIn(field["name"], CLOSED)
        case.assertRegex(field["value"], rf"\A(?:{CLOSED[field['name']]})\Z", field["name"])
    links = [tag["href"] for tag in tags(page, "a")] + [tag["action"] for tag in tags(page, "form")]
    for link in links:
        case.assertRegex(link, rf"\A(?:{LINK.pattern})\Z")


def check_hidden(case: unittest.TestCase, page: str, secrets: tuple[str, ...]) -> None:
    """Not one of the secrets, nor the first eight characters of one."""

    plain = html.unescape(page)
    for text in (page, plain, plain.replace("\\n", "\n").replace("\\t", "\t")):
        for secret in secrets:
            case.assertNotIn(squashed(secret)[:8], squashed(text))


def filled(text: str) -> SimpleNamespace:
    """What stands behind the panel; each free value is ``text``."""

    calls: list[str] = []
    review = {
        "plan_id": HEX32, "plan_hash": HEX64, "challenge_id": "Ch" * 16,
        "approval_kind": "rollback", "approval_action": "plan_approval",
        "policy_decision_hash": HEX64, "current_post_apply_fingerprint": HEX64,
        "snapshot_fingerprint": HEX64, "validation_valid": True, "apply_allowed": False,
        "plan_version": 1, "policy_reason_codes": [text, text], "warnings": [text, text],
        # A list is shown as a summary without its values.
        "changed_fields": [
            {"field": text, "before": text, "after": text},
            {"field": "mode", "before": None, "after": [text, {text: text}]},
        ],
        **{name: text for name in (
            "title", "description", "operation", "target_type", "target_id", "risk_level",
            "policy_class", "risk_delta", "physical_consequence", "approval_bundle_state",
            "same_principal_requirement", "expires_at", "challenge_expires_at", "request_note",
            "approval_state", "original_apply_timestamp", "rollback_target",
        )},
    }
    child = {
        "child_id": CHILD, "prepared_hash": HEX64, "record_generation": 11, "ordinal": 0,
        "dispatch_count": 1, "provider_response_received": False, "observation_count": 2,
        "verification_count": 1, "selective_hold_keys": [text, text],
        "hold_tokens": [{"key": text, "generation": 7, "mode": "exclusive"}],
        "reason_codes": [text, text], "reconciliation_result": text,
        "last_readback_summary": {"verified": False, text: text, "list": [text]},
        **{name: text for name in (
            "public_task_id", "plan_id", "operation_id", "target", "state", "normalized_outcome",
            "intent_timestamp", "evidence_deadline", "dispatch_phase", "last_reconciliation_at",
        )},
    }
    view = {
        "record_id": HEX32, "readable": True, "record_fingerprint": HEX64, "acknowledgeable": True,
        "failure": {"reason_code": text, "category": text}, "unreadable_fields": [text, text],
        "acknowledgement": {"state": text, "classification": text, "audit_pending": False},
        "events": [{"event": text, "result_status": text}, {"event": text, "state_after": text}],
        "events_truncated": True,
        **{name: text for name in (
            "record_kind", "stored_identity", "record_type", "status", "created_at",
            "updated_at", "policy_class",
        )},
    }
    hold = {
        "task_id": HEX32, "prepared_hash": HEX64, "record_generation": 11,
        "hold_binding": text + ":7", "readback_hash": HEX64, "observation_attempts": 3,
        "readback_matches_requested_state": False,
        "comparison": [(text, text, text + "."), ("state", None, None)],
        **{name: text for name in (
            "operation_id", "entity_id", "action", "evidence_deadline", "manual_review_reason",
            "last_observed_at", "updated_at",
        )},
    }
    behind = SimpleNamespace(
        calls=calls, refuse=False, status=text, review=review, child=child, hold=hold,
    )

    def answer(name: str, result: dict) -> dict:
        calls.append(name)
        if behind.refuse:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE, text)
        return result

    async def csrf(_plan, _challenge):
        if behind.refuse:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE, text)
        return review, "Cs" * 21 + "x"

    async def decide(**_given):
        return answer("decide", {"status": behind.status})

    async def reconcile(**_given):
        return answer("reconcile", {"status": text})

    async def reviewed(_task):
        return hold

    async def release(_task, **_given):
        return answer("release", {
            "status": text, "comparison": hold["comparison"], "terminal_outcome": text,
            "readback_matches_requested_state": False, "audit_recorded": False,
            "audit_unrecorded_reason": text,
        })

    def acknowledge(**_given):
        calls.append("acknowledge")
        return {"status": behind.status, "refusal_reason": text, "audit_recorded": True}

    ids = {
        "unacknowledged_ids": [HEX32], "acknowledged_historical_ids": [HEX32],
        "acknowledged_current_defect_ids": [HEX32], "ids_truncated": True,
    }
    behind.ids = ids
    service = SimpleNamespace(
        audit=None,
        pending_external_reviews=lambda: [review, {**review, "approval_kind": text}],
        pending_external_review=lambda _plan: review,
        issue_external_csrf=csrf, decide_external_approval=decide,
        f3_runtime=SimpleNamespace(
            reconciliation_page=lambda: {
                "items": [child, {**child, "normalized_outcome": None}], "more": False,
            },
            reconciliation_item=lambda _child: child,
            hold_release_offer=lambda _child: {"offered": False, "reason": "no_hold"},
            reconcile_child=reconcile,
        ),
        stuck_governance_records=lambda: {
            "projection_failed_plans": ids, "manual_review_tasks": ids, "ledger_status": text,
        },
        inspect_governance_record=lambda **_given: view,
        acknowledge_governance_record=acknowledge,
        refuse_governance_record_acknowledgement=lambda *_args, **_given: calls.append("refused"),
    )
    typed = SimpleNamespace(
        hold_release_items=lambda: [hold], hold_release_review=reviewed, release_hold=release,
    )
    behind.app = create_approval_application(
        SimpleNamespace(require=lambda: service), typed_services={
            kind: lambda: typed for kind in ("fan", "power", "device_configuration")
        }, administrator_verifier=admin_verifier(),
    )
    return behind


# Route -> its address here, and for a POST the page whose form it takes.
PLAN, F3 = f"/plans/{HEX32}", f"/f3/{CHILD}"
TYPED, RECORD = f"/typed/device_configuration/{HEX32}", f"/records/change_plan/{HEX32}"
PAGES = {
    ("GET", "/"): ("/", None),
    ("GET", "/plans/{plan_id}"): (PLAN, None),
    ("POST", "/plans/{plan_id}/approve"): (PLAN + "/approve", PLAN),
    ("POST", "/plans/{plan_id}/reject"): (PLAN + "/reject", PLAN),
    ("GET", "/f3"): ("/f3", None),
    ("GET", "/f3/{child_id}"): (F3, None),
    ("POST", "/f3/{child_id}/reconcile"): (F3 + "/reconcile", F3),
    ("GET", "/typed"): ("/typed", None),
    ("GET", "/typed/{kind}/{task_id}"): (TYPED, None),
    ("POST", "/typed/{kind}/{task_id}/release"): (TYPED + "/release", TYPED),
    ("GET", "/records"): ("/records", None),
    ("GET", "/records/{kind}/{record_id}"): (RECORD, None),
    ("POST", "/records/{kind}/{record_id}/acknowledge"): (RECORD + "/acknowledge", RECORD),
}
# How often an ordinary text in every free value stands on the page.
SHOWN = {
    ("GET", "/"): 5, ("GET", "/plans/{plan_id}"): 24, ("GET", "/f3"): 4, ("GET", "/f3/{child_id}"): 17,
    ("GET", "/typed"): 6, ("GET", "/typed/{kind}/{task_id}"): 11, ("GET", "/records"): 1,
    ("GET", "/records/{kind}/{record_id}"): 17,
}


class EveryPageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.addCleanup(secret_set.reset)
        secret_set.configure(KNOWN)

    async def pages(self, behind, route) -> list[httpx.Response]:
        """The answers of one route, a POST also as refused and as pending."""

        address, form_page = PAGES[route]
        found = []
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=behind.app, client=("172.30.32.2", 12345)),
            base_url="http://panel.invalid", headers=HEADERS,
        ) as client:
            if form_page is None:
                found.append(await client.get(address))
                if address == PLAN:
                    behind.refuse = True
                    found.append(await client.get(address))
                    behind.refuse = False
                return found
            text = behind.status
            for refuse, status in ((False, text), (True, text), (False, "refused"), (False, "pending")):
                behind.refuse = False
                page = await client.get(form_page)
                self.assertEqual(page.status_code, 200, page.text[-600:])
                form = {field["name"]: field["value"] for field in tags(page.text, "input")}
                behind.refuse, behind.status = refuse, status
                before = len(behind.calls)
                found.append(await client.post(address, data={"action": "acknowledge", **form}))
                self.assertEqual(len(behind.calls), before + 1, found[-1].text[-600:])
                self.assertNotIn("refused", behind.calls)
            behind.refuse, behind.status = False, text
        return found

    def test_every_route_has_a_case(self):
        routes = {
            (method, route.path)
            for route in filled("x").app.routes for method in route.methods - {"HEAD"}
        }
        self.assertEqual(routes, set(PAGES))
        self.assertEqual(set(SHOWN), {route for route in PAGES if route[0] == "GET"})

    async def test_an_ordinary_text_is_shown(self):
        # Without this a page that shows nothing at all would pass below.
        for route in PAGES:
            with self.subTest(route=route):
                answers = await self.pages(filled(ORDINARY), route)
                for answer in answers:
                    self.assertNotIn("REDACTED", answer.text)
                    check_closed(self, answer.text)
                if route in SHOWN:
                    self.assertEqual(answers[0].text.count(ORDINARY), SHOWN[route])
                else:
                    self.assertIn(ORDINARY, answers[0].text)
                    if "/plans/" in route[1] or "/f3/" in route[1] or "/typed/" in route[1]:
                        self.assertEqual(answers[1].status_code, 409)
                        self.assertIn(ORDINARY, answers[1].text)

    async def test_no_page_shows_a_secret_or_the_start_of_one(self):
        for route in PAGES:
            for name, (text, secrets) in TEXTS.items():
                for lead in LEADS:
                    with self.subTest(route=route, kind=name, lead=lead):
                        planted = "." * lead + " " * bool(lead) + text
                        answers = await self.pages(filled(planted), route)
                        for answer in answers:
                            self.assertNotIn("exceeded its safe size", answer.text)
                            check_hidden(self, answer.text, secrets)
                            check_closed(self, answer.text)
                        if not lead:
                            self.assertIn("REDACTED", answers[0].text)

    async def test_the_verdict_of_a_state_is_of_the_values_themselves(self):
        [page] = await self.pages(filled(GITHUB), ("GET", "/typed/{kind}/{task_id}"))
        [table] = re.findall(r'<table class="typed-state-comparison">(.*?)</table>', page.text, re.S)
        # Two different values, both hidden.
        self.assertEqual(table.count("DIFFERENT"), 1)
        self.assertNotIn(GITHUB[:8], table)

    async def test_two_different_hidden_values_are_different(self):
        # Both are shown as the same marker.
        behind = filled(ORDINARY)
        behind.hold["comparison"] = [("state", GITHUB, ACCESS)]
        [page] = await self.pages(behind, ("GET", "/typed/{kind}/{task_id}"))
        [table] = re.findall(r'<table class="typed-state-comparison">(.*?)</table>', page.text, re.S)
        self.assertEqual(table.count("[REDACTED:token]"), 2)
        self.assertIn("DIFFERENT", table)
        self.assertNotIn(">same<", table)

    async def test_a_value_the_server_makes_itself_is_masked_too(self):
        # A damaged record can hold any text in these. A link or a form takes
        # the value itself, so only what a person reads is looked at.
        def late(limit):
            # A cut at ``limit`` leaves 17 characters, no longer a token.
            return "." * (limit - 18) + " " + GITHUB

        def plan(behind, name):
            behind.review[name] = GITHUB

        def listed(name):
            return lambda behind, _name: behind.ids.update({name: [late(32)]})

        cases = [
            (("GET", "/plans/{plan_id}"), name, plan)
            for name in ("plan_version", "approval_kind", "approval_action", "apply_allowed")
        ]
        cases += [
            (("GET", "/f3"), "child_id", lambda behind, name: behind.child.update({name: late(128)})),
            (("GET", "/typed"), "task_id", lambda behind, name: behind.hold.update({name: late(32)})),
        ]
        cases += [
            (("GET", "/records"), name, listed(name))
            for name in (
                "unacknowledged_ids", "acknowledged_historical_ids", "acknowledged_current_defect_ids",
            )
        ]
        for route, name, plant in cases:
            with self.subTest(route=route, field=name):
                behind = filled(ORDINARY)
                plant(behind, name)
                page = (await self.pages(behind, route))[0]
                self.assertEqual(page.status_code, 200)
                read = re.sub(r"<[^>]*>", " ", page.text)
                self.assertIn("[REDACTED", read)
                check_hidden(self, read, (GITHUB,))


if __name__ == "__main__":
    unittest.main()
