"""HAMCP-445 / HAMCP-591 PR 1 to PR 6: guard mutants of the native lists.

One mutant per guard of ``list_scenes``, ``list_labels``,
``list_categories``, ``list_groups`` and ``list_helpers``: the closed argument boundary and
the filter patterns, the policy gate and the unconfigured runtime, the Core
authority and the fixed reads, the state source refusal and its
request-wide reasons, the domain filters, the label and category filters,
sanitized identities and dropped duplicates, the closed projections with
their kind checks and member cap, the scene platform status, the per-row
reasons and sanitizer counts on the page that holds the row, the cursor set
check, the cursor's filter binding and the page budget; the routing, Core
requirement, cursor-audit and registration declarations; and the additive
Q-A guards of ``search/core_contracts.py`` and ``search/core_reads.py``
(``scoped_payload``, ``scoped_inventory``, ``CATEGORY_SCOPE``, the whole
rows and the three list-only helper rows). PR 2 adds the helper type
boundary, the two declared reads and their order, the collection refusal,
the registry index and its uncertainty, the entity resolution and the name
fallbacks. PR 3 adds ``list_dashboard_resources`` and
``get_assistant_exposure``: the paging-free argument boundary, the three
Q-A rows and their projections (``listed`` positions, ``info``, the strict
exposure payload and the stored ``should_expose`` kinds), the URL
stripping, the resource identities, the mode and exposure reasons, and the
declarations of both tools. PR 4 adds ``list_zones`` and
``list_todo_lists``: the Q-A ``todo_items`` row, its strict payload, its
count projection and the bounded per-list session read; the withheld zone
coordinates and member ids; the zone source; the per-list outcomes and
reasons; and the declarations of both tools. PR 5 adds
``get_system_health``: the bounded subscription in ``clients/websocket.py``
(its frame, byte, time and argument caps, the redirect and environment
proxy refusals, the auth and authority checks, the closed message grammar),
the Q-A ``system_health`` row, its kept keys and domain pattern, its
projection (typed value reduction, failed domains, update matching), the
reply's reasons and other-domain cap, and the tool's declarations. PR 6 adds
``get_overview``: the Q-A ``core_config`` and ``repair_issues`` rows, their
commands, kept fields and the repair projection (identity pair, duplicates,
bound); the later-read authority refusal, the domain, area, repair and
update counts with their caps, order and reasons; the ignored and invalid
repairs; the effective areas; the null parts; the withheld names, the
sanitizer and the reply budget; and the tool's declarations. The PR 5
``health_paged`` anchor is re-anchored to the system health contract.

Each mutant is one textual edit of one module, served by an in-memory import
hook (the files on disk are not changed; the pattern of
``docs/evidence/hamcp537/wiring_mutation_check.py``). Each runs in a fresh
interpreter, which imports the mutated module through the hook and then runs
the suites, stopping at the first failing test, which the report names; the
mutant is killed when one test fails. ``EQUIVALENT`` holds an edit that
changes no observable outcome, with the reason; it is run and reported, not
required to fail.

Usage, from the repository root::

    python -I docs/evidence/hamcp591/native_lists_mutation_check.py

Exit status 1 when a non-equivalent mutant survives, 2 when the baseline
fails, a child fails or an anchor is not found exactly once.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[3]
ENGINEERING = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
SUITES = (
    "tests.test_hamcp591_native_lists",
    "tests.test_hamcp591_native_registry_lists",
    "tests.test_hamcp591_search_unchanged",
    "tests.test_hamcp481_core_reads",
    "tests.test_hamcp591_native_helper_list",
    "tests.test_hamcp519_helper_settings",
    "tests.test_hamcp591_native_resources_exposure",
    "tests.test_hamcp591_native_zones_todo",
    "tests.test_hamcp591_native_system_health",
    "tests.test_hamcp591_system_health_transport",
    "tests.test_hamcp591_native_overview",
)
# module key -> (module, file)
TARGETS = {
    "service": ("ha_mcp_engineering.native_reads.service", ENGINEERING / "native_reads/service.py"),
    "projections": ("ha_mcp_engineering.native_reads.projections",
                    ENGINEERING / "native_reads/projections.py"),
    "contracts": ("ha_mcp_engineering.native_reads.contracts", ENGINEERING / "native_reads/contracts.py"),
    "tool": ("ha_mcp_engineering.tools.native_reads", ENGINEERING / "tools/native_reads.py"),
    "registry": ("ha_mcp_engineering.tools.registry", ENGINEERING / "tools/registry.py"),
    "providers": ("ha_mcp_engineering.providers.routing", ENGINEERING / "providers/routing.py"),
    "routes": ("ha_mcp_engineering.ha_core_readmission.routes",
               ENGINEERING / "ha_core_readmission/routes.py"),
    "cursors": ("ha_mcp_engineering.routing", ENGINEERING / "routing.py"),
    "core_contracts": ("ha_mcp_engineering.search.core_contracts", ENGINEERING / "search/core_contracts.py"),
    "core_reads": ("ha_mcp_engineering.search.core_reads", ENGINEERING / "search/core_reads.py"),
    "websocket": ("ha_mcp_engineering.clients.websocket", ENGINEERING / "clients/websocket.py"),
}
SOURCES = {key: path.read_text(encoding="utf-8") for key, (_, path) in TARGETS.items()}
LISTS = ("list_scenes", "list_labels", "list_categories", "list_groups", "list_helpers")
# PR 3: one paged list and one single-entity read.
# PR 4: two paged lists. PR 5 and PR 6: one unpaged read each.
TOOLS = (*LISTS, "list_dashboard_resources", "get_assistant_exposure", "list_zones", "list_todo_lists",
         "get_system_health", "get_overview")
PAGED = (*LISTS, "list_dashboard_resources", "list_zones", "list_todo_lists")

# The policy gate: each clause is removed on its own.
_GATE_HEAD = "    decision = routing_for_tool(tool)\n    return (\n"
_GATE_CLAUSES = (
    "        decision.capability == ProviderCapability.CONFIGURATION_DEFINITIONS\n",
    "        and decision.route == CapabilityRoute.ENGINEERING_NATIVE\n",
    '        and decision.preferred_provider == "engineering"\n',
    "        and not decision.fallback_providers\n",
    "        and not decision.explicit_direct_fallback_allowed\n",
)
_GATE = _GATE_HEAD + "".join(_GATE_CLAUSES)


def _gate_without(index: int) -> str:
    clauses = list(_GATE_CLAUSES)
    clauses[index] = "        True\n" if index == 0 else ""
    return _GATE_HEAD + "".join(clauses)


# The two cursor-audit lists of ``routing.py``; each tool is dropped from each.
_CURSOR_ARGUMENTS = (
    '"incident_correlation", "list_automations", "list_categories",\n'
    '            "list_change_plans", "list_dashboard_resources", "list_dashboards", "list_devices",\n'
    '            "list_entity_registry", "list_execution_tasks", "list_groups",\n'
    '            "list_helpers", "list_labels", "list_scenes", "list_todo_lists", "list_trace_snapshots",\n'
    '            "list_zones", "search_entities", "search_services",\n'
)
_CURSOR_MAX_CHARS = (
    '"get_unregistered_entities", "list_automations", "list_categories",\n'
    '            "list_change_plans", "list_dashboard_resources", "list_dashboards", "list_devices",\n'
    '            "list_entity_registry",\n'
    '            "list_execution_tasks", "list_groups", "list_helpers", "list_labels", "list_scenes",\n'
    '            "list_todo_lists", "list_zones", "search_entities", "search_services",\n'
)
_ROUTES = {
    "list_scenes": '    "list_scenes": ("core.basic_rest_read", "core.non_device_registry_read"),\n',
    "list_labels": '    "list_labels": ("core.non_device_registry_read",),\n',
    "list_categories": '    "list_categories": ("core.basic_websocket_read",),\n',
    "list_groups": '    "list_groups": ("core.basic_rest_read",),\n',
    "list_helpers": '    "list_helpers": ("core.basic_websocket_read", "core.non_device_registry_read"),\n',
    "list_dashboard_resources": '    "list_dashboard_resources": ("core.basic_websocket_read",),\n',
    "get_assistant_exposure": '    "get_assistant_exposure": ("core.basic_websocket_read",),\n',
    "list_zones": '    "list_zones": ("core.basic_rest_read", "core.non_device_registry_read"),\n',
    "list_todo_lists": '    "list_todo_lists": ("core.basic_rest_read", "core.basic_websocket_read"),\n',
    "get_system_health": '    "get_system_health": ("core.basic_websocket_read",),\n',
    "get_overview": ('    "get_overview": (\n'
                     '        "core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",\n'
                     '        "core.direct_device_registry_read",\n    ),\n'),
}
_GATE_MEMBERS = ('NATIVE_LIST_TOOLS = frozenset({"list_scenes", "list_labels", "list_categories", '
                 '"list_groups", "list_helpers",\n'
                 '                               "list_dashboard_resources", "get_assistant_exposure", "list_zones",\n'
                 '                               "list_todo_lists", "get_system_health", "get_overview"})')
_WHOLE = '    "label_rows", "state_rows", "category_rows",\n    *(f"{domain}_list" for domain in LIST_ONLY_DOMAINS),\n})'
_HELPER_FINGERPRINT = ('    helper_type = request.get("helper_type")\n'
                       "    fingerprint = codec.fingerprint(dict(request.filters))\n")
_HELPER_GUESS = "            if len(claims) == 1 and helper_id not in index.uncertain_ids:\n"
_HELPER_UNCERTAIN = "            elif claims or helper_id in index.uncertain_ids or index.uncertain_all:\n"
_REGISTRY_NAME_KIND = ('        if value is not None and type(value) is not str:\n'
                       '            invalid.add("name")\n            return None\n')
_REGISTERED = {name: f'                    "{name}": registered_{tool}_tool(),\n' for name, tool in (
    *((name, name[5:]) for name in LISTS), ("list_dashboard_resources", "dashboard_resources"),
    ("get_assistant_exposure", "assistant_exposure"), ("list_zones", "zones"), ("list_todo_lists", "todo_lists"),
    ("get_system_health", "system_health"), ("get_overview", "overview"))}

_LABEL_FILTER = ("    rows = ((label_id, row) for label_id, row in labels.value.items()\n"
                 "            if wanted is None or label_id == wanted)\n")
_CATEGORY_FILTER = ("    rows = ((category_id, row) for category_id, row in categories.value.items()\n"
                    "            if wanted is None or category_id == wanted)\n")
_LABEL_FINGERPRINT = ("    contract = c.LABELS\n"
                      "    fingerprint = codec.fingerprint(dict(request.filters))\n")
_CATEGORY_FINGERPRINT = ('    scope = request.get("scope")\n'
                         "    fingerprint = codec.fingerprint(dict(request.filters))\n")

# name -> (module key, original text, mutated text)
MUTANTS = {
    # The closed argument boundary and the filters.
    "extra_argument_admitted": (
        "contracts", "if type(arguments) is not dict or not set(arguments) <= allowed:",
        "if type(arguments) is not dict:"),
    "filter_names_admitted_everywhere": (
        "contracts", "allowed = paging_arguments | {rule.name for rule in contract.filters}",
        'allowed = paging_arguments | {"label_id", "scope", "category_id", "entity_id"}'),
    "limit_kind_unchecked": (
        "contracts", "if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:",
        "if not 1 <= limit <= MAX_LIMIT:"),
    "limit_upper_bound_dropped": (
        "contracts", "if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:",
        "if type(limit) is not int or not 1 <= limit:"),
    "cursor_length_unchecked": (
        "contracts", "if type(cursor) is not str or len(cursor) > MAX_CURSOR_CHARS:",
        "if type(cursor) is not str:"),
    "required_filter_optional": (
        "contracts", "if value is None and not rule.required:", "if value is None:"),
    "filter_pattern_unchecked": (
        "contracts", "if type(value) is not str or rule.pattern.fullmatch(value) is None:",
        "if type(value) is not str:"),
    "filter_kind_unchecked": (
        "contracts", "if type(value) is not str or rule.pattern.fullmatch(value) is None:",
        "if rule.pattern.fullmatch(str(value)) is None:"),
    "label_id_pattern_uppercase": (
        "contracts", 'LABEL_ID = re.compile(r"[a-z0-9_]{1,255}\\Z")',
        'LABEL_ID = re.compile(r"[A-Za-z0-9_]{1,255}\\Z")'),
    "label_id_length_unbounded": (
        "contracts", 'LABEL_ID = re.compile(r"[a-z0-9_]{1,255}\\Z")',
        'LABEL_ID = re.compile(r"[a-z0-9_]{1,}\\Z")'),
    "category_id_hyphen_admitted": (
        "contracts", 'CATEGORY_ID = re.compile(r"[0-9A-Za-z]{1,64}\\Z")',
        'CATEGORY_ID = re.compile(r"[-0-9A-Za-z]{1,64}\\Z")'),
    "category_id_length_unbounded": (
        "contracts", 'CATEGORY_ID = re.compile(r"[0-9A-Za-z]{1,64}\\Z")',
        'CATEGORY_ID = re.compile(r"[0-9A-Za-z]{1,}\\Z")'),
    "scope_filter_optional": (
        "contracts", 'Filter("scope", core.CATEGORY_SCOPE, True)', 'Filter("scope", core.CATEGORY_SCOPE, False)'),
    "group_truncation_reason_closed": (
        "contracts", '_ROW_REASONS | {"member_list_truncated"},', "_ROW_REASONS,"),
    "error_reason_open": (
        "contracts", '    if reason not in REFUSAL_REASONS:\n        reason = "sources_unavailable"\n',
        ""),
    "raw_arguments_unchecked": (
        "tool", "            contracts.validate_list_arguments(arguments, contracts.CONTRACTS[self.name])\n",
        "            pass\n"),
    "additional_properties_allowed": (
        "tool", '    tool.parameters["additionalProperties"] = False\n', ""),
    # The policy gate, the runtime and the secrets.
    "policy_unchecked": (
        "tool", "        if not native_list_policy_allows_read(contract.name):\n", "        if False:\n"),
    "policy_checks_another_tool": (
        "tool", "        if not native_list_policy_allows_read(contract.name):\n",
        '        if not native_list_policy_allows_read("list_scenes"):\n'),
    "unconfigured_runtime_admitted": (
        "tool", "        if SEARCH.session_factory is None:\n", "        if False:\n"),
    "known_secrets_unbound": ("tool", "known_secrets=SEARCH.known_secrets,", "known_secrets=(),"),
    "gate_membership_unchecked": (
        "providers", "    if tool not in NATIVE_LIST_TOOLS:\n        return False\n", ""),
    **{f"gate_clause_{index}_dropped": ("providers", _GATE, _gate_without(index))
       for index in range(len(_GATE_CLAUSES))},
    **{f"capability_changed_{name}": (
        "providers", f'    "{name}": ProviderCapability.CONFIGURATION_DEFINITIONS,\n',
        f'    "{name}": ProviderCapability.BROAD_ENTITY_SEARCH,\n') for name in TOOLS},
    **{f"gate_member_dropped_{name}": (
        "providers",
        _GATE_MEMBERS, _GATE_MEMBERS.replace(f'"{name}"', '"list_scenes"', 1)) for name in TOOLS
       if name != "list_scenes"},
    "gate_member_dropped_list_scenes": (
        "providers", _GATE_MEMBERS, _GATE_MEMBERS.replace('"list_scenes", ', "", 1)),
    "core_requirement_dropped_list_scenes": (
        "routes", _ROUTES["list_scenes"], '    "list_scenes": ("core.basic_rest_read",),\n'),
    **{f"core_requirement_changed_{name}": (
        "routes", _ROUTES[name], f'    "{name}": ("core.basic_rest_read", "core.basic_websocket_read"),\n')
       for name in ("list_labels", "list_categories", "list_groups")},
    "core_requirement_dropped_list_helpers": (
        "routes", _ROUTES["list_helpers"], '    "list_helpers": ("core.basic_websocket_read",),\n'),
    **{f"core_requirement_changed_{name}": (
        "routes", _ROUTES[name], f'    "{name}": ("core.basic_rest_read",),\n')
       for name in ("list_dashboard_resources", "get_assistant_exposure", "list_zones", "list_todo_lists",
                    "get_system_health")},
    "core_requirement_swapped_list_zones": (
        "routes", _ROUTES["list_zones"], '    "list_zones": ("core.basic_rest_read", "core.basic_websocket_read"),\n'),
    "core_requirement_swapped_list_todo_lists": (
        "routes", _ROUTES["list_todo_lists"],
        '    "list_todo_lists": ("core.basic_rest_read", "core.non_device_registry_read"),\n'),
    **{f"cursor_argument_dropped_{name}": (
        "cursors", _CURSOR_ARGUMENTS, _CURSOR_ARGUMENTS.replace(f'"{name}",', "", 1)) for name in PAGED},
    **{f"cursor_max_chars_dropped_{name}": (
        "cursors", _CURSOR_MAX_CHARS, _CURSOR_MAX_CHARS.replace(f'"{name}",', "", 1)) for name in PAGED},
    **{f"unregistered_{name}": ("registry", _REGISTERED[name], "") for name in TOOLS},
    # Core authority and sources.
    "scene_authority_error_uncaught": (
        "service", '        registry = await session.inventory("entity_registry")\n    except core.CoreReadError:\n',
        '        registry = await session.inventory("entity_registry")\n    except ZeroDivisionError:\n'),
    "list_authority_error_uncaught": (
        "service", "        primary = await reader(session)\n    except core.CoreReadError:\n",
        "        primary = await reader(session)\n    except ZeroDivisionError:\n"),
    "unavailable_states_listed": (
        "service", '    if states.status == core.UNAVAILABLE:\n        raise c.refusal("sources_unavailable")\n',
        "    if False:\n        pass\n"),
    "unavailable_primary_listed": (
        "service", "    if primary.status == core.UNAVAILABLE:\n", "    if False:\n"),
    "dropped_rows_unreported": (
        "service", '    return set(result.partial) - {"field_drift"}\n', "    return set()\n"),
    "foreign_drift_reported": (
        "service", '    return set(result.partial) - {"field_drift"}\n', "    return set(result.partial)\n"),
    "dropped_state_rows_unreported": (
        "service", "    reasons = _source_reasons(states)\n", "    reasons = set()\n"),
    "registry_unavailable_unreported": (
        "service", '        reasons.add("entity_registry_unavailable")\n    else:\n        # Registry drift counts only through a scene',
        '        pass\n    else:\n        # Registry drift counts only through a scene'),
    "foreign_registry_drift_reported": (
        "service", "a scene's own platform.\n        reasons |= _source_reasons(registry)\n",
        "a scene's own platform.\n        reasons |= set(registry.partial)\n"),
    "scene_domain_filter_dropped": ("service", 'if entity_id.startswith("scene."))', "if True)"),
    "group_domain_filter_dropped": ("service", 'if entity_id.startswith("group."))', "if True)"),
    "label_filter_dropped": (
        "service", _LABEL_FILTER, _LABEL_FILTER.replace("wanted is None or label_id == wanted", "True")),
    "category_filter_dropped": (
        "service", _CATEGORY_FILTER, _CATEGORY_FILTER.replace("wanted is None or category_id == wanted", "True")),
    "label_cursor_unbound_to_filter": (
        "service", _LABEL_FINGERPRINT, _LABEL_FINGERPRINT.replace("dict(request.filters)", "{}")),
    "category_cursor_unbound_to_filter": (
        "service", _CATEGORY_FINGERPRINT, _CATEGORY_FINGERPRINT.replace("dict(request.filters)", "{}")),
    "category_scope_fixed": (
        "service", 'session.scoped_inventory("category_rows", scope)',
        'session.scoped_inventory("category_rows", "automation")'),
    "category_scope_unreported": (
        "service", "        fields, invalid = project_category(row, scope)\n",
        '        fields, invalid = project_category(row, "automation")\n'),
    # Identities.
    "sanitizer_failure_ignored": (
        "service", "        if result.failed_closed or type(result.value) is not kind:\n",
        "        if type(result.value) is not kind:\n"),
    "redactions_uncounted": ("service", "        tally.redacted += result.redacted_field_count\n", ""),
    "truncations_uncounted": ("service", "        tally.truncated += result.truncated_field_count\n", ""),
    "equal_identities_kept": ("service", "        if len(claims) > 1:\n", "        if False:\n"),
    "duplicate_reason_dropped": (
        "service", '            reasons.add("duplicate_rows")\n            continue\n', "            continue\n"),
    "raw_identity_returned": (
        "service", "        window.append({contract.identity: key, **fields,",
        "        window.append({contract.identity: raw_id, **fields,"),
    # Per-row reasons and counts.
    "row_drift_unreported": (
        "service", '        row_reasons[key] = ({"field_drift"} if invalid else set()) | own\n',
        "        row_reasons[key] = set() | own\n"),
    "scene_member_truncation_unreported": (
        "service", '                sorted(invalid), {"member_list_truncated"} if truncated else set())\n',
        "                sorted(invalid), set())\n"),
    "group_member_truncation_unreported": (
        "service", '        return fields, invalid, {"member_list_truncated"} if truncated else set()\n',
        "        return fields, invalid, set()\n"),
    "fields_unsanitized": ("service", "        fields = clean(fields, dict, field_tally)\n", ""),
    "page_counts_every_row": (
        "service", "        for key in kept:\n            for tally in tallies[key]:\n",
        "        for key in tallies:\n            for tally in tallies[key]:\n"),
    "omitted_id_uncounted": (
        "service", "        for key in omitted:\n            counted.add(tallies[key][0])\n",
        "        for key in ():\n            counted.add(tallies[key][0])\n"),
    "redaction_not_partial": (
        "service", '        if counted.redacted:\n            page_reasons.add("redacted_by_policy")\n', ""),
    "truncation_not_partial": (
        "service", '        if counted.truncated:\n            page_reasons.add("truncated_text")\n', ""),
    "page_budget_unchecked": (
        "service", "    if len(_compact(reply)) > budget:\n        raise paging.page_exceeds_limit(",
        "    if False:\n        raise paging.page_exceeds_limit("),
    "cursor_set_unchecked": (
        "service", "    offset = position.require_set(codec, digest, len(entries))\n",
        "    offset = position.offset\n"),
    # Scene platform status.
    "unavailable_registry_not_registered": (
        "service", '    if registry.status == core.UNAVAILABLE:\n        return None, "unresolved"\n',
        '    if registry.status == core.UNAVAILABLE:\n        return None, "not_registered"\n'),
    "dropped_registry_rows_ignored": (
        "service", '"unresolved" if registry.dropped else "not_registered"', '"not_registered"'),
    "platform_kind_unchecked": (
        "service", "    if platform is INVALID or type(platform) is not str:\n", "    if platform is INVALID:\n"),
    # The closed projections.
    "scene_attributes_kind_unchecked": (
        "projections", '    if attributes is INVALID or type(attributes) is not dict:\n        return ({"name": None, "icon": None, "scene_id"',
        '    if attributes is INVALID:\n        return ({"name": None, "icon": None, "scene_id"'),
    "group_attributes_kind_unchecked": (
        "projections", "    if attributes is INVALID or type(attributes) is not dict:\n        invalid.append",
        "    if attributes is INVALID:\n        invalid.append"),
    "optional_text_kind_unchecked": ("projections", "    if value is None or type(value) is str:\n", "    if True:\n"),
    "time_kind_unchecked": (
        "projections", "    if value is None or type(value) in (int, float):\n", "    if True:\n"),
    "member_kinds_unchecked": (
        "projections", "if type(members) is list and all(type(item) is str for item in members):",
        "if type(members) is list:"),
    "member_cap_off_by_one": (
        "projections", "len(members) > c.MAX_MEMBERS\n", "len(members) >= c.MAX_MEMBERS\n"),
    "member_list_uncapped": ("projections", "list(members[: c.MAX_MEMBERS])", "list(members)"),
    "group_state_kind_unchecked": (
        "projections", "    if state is INVALID or type(state) is not str:\n", "    if state is INVALID:\n"),
    "context_kind_unchecked": (
        "projections", '    if type(value) is not dict:\n        invalid.append("context")\n',
        '    if False:\n        invalid.append("context")\n'),
    "context_item_kind_unchecked": (
        "projections", "        if item is not None and type(item) is not str:\n", "        if False:\n"),
    "group_order_kind_unchecked": (
        "projections", "        if order is not None and type(order) is not int:\n", "        if False:\n"),
    "group_auto_kind_unchecked": ("projections", "        if type(auto) is not bool:\n", "        if False:\n"),
    "group_auto_default_dropped": (
        "projections", 'auto = attributes.get("auto", False)', 'auto = attributes.get("auto")'),
    "category_scope_withheld": ("projections", '        "scope": scope,\n', '        "scope": None,\n'),
    # Q-A: the additive core_contracts and core_reads rows.
    "scoped_payload_any_read": (
        "core_contracts", 'if name != "category_rows" or type(scope) is not str:', "if type(scope) is not str:"),
    "scoped_payload_scope_kind_unchecked": (
        "core_contracts", 'if name != "category_rows" or type(scope) is not str:',
        'if name != "category_rows":'),
    "scoped_payload_pattern_unchecked": (
        "core_contracts", "    if read.argument.fullmatch(scope) is None:\n        raise CoreReadError",
        "    if False:\n        raise CoreReadError"),
    "category_scope_unbounded": (
        "core_contracts", 'CATEGORY_SCOPE = re.compile(r"[a-z_]{1,32}\\Z")',
        'CATEGORY_SCOPE = re.compile(r"[a-z_]{1,}\\Z")'),
    "label_rows_reduced": ("core_contracts", _WHOLE, _WHOLE.replace('"label_rows", ', "")),
    "category_rows_reduced": ("core_contracts", _WHOLE, _WHOLE.replace(' "category_rows",', "")),
    "state_rows_reduced": ("core_contracts", _WHOLE, _WHOLE.replace('"state_rows", ', "")),
    "category_rows_unscoped_shape": (
        "core_contracts", 'BASIC_WEBSOCKET, False,\n                 "scoped_rows", "category_id"',
        'BASIC_WEBSOCKET, False,\n                 "rows", "category_id"'),
    "scoped_inventory_undeclared": ("core_reads", '        self._declared(name, "scoped_rows")\n', ""),
    # PR 2, Q-A: the three list-only helper rows.
    "list_only_domain_dropped": (
        "core_contracts", 'LIST_ONLY_DOMAINS = ("schedule", "zone", "tag")', 'LIST_ONLY_DOMAINS = ("schedule", "zone")'),
    "list_only_rows_not_whole": (
        "core_contracts", _WHOLE, _WHOLE.replace('    *(f"{domain}_list" for domain in LIST_ONLY_DOMAINS),\n', "")),
    "list_only_rows_attested": (
        "core_contracts", 'BASIC_WEBSOCKET, False, "id")\n          for domain in LIST_ONLY_DOMAINS),',
        'BASIC_WEBSOCKET, True, "id")\n          for domain in LIST_ONLY_DOMAINS),'),
    "tag_row_requires_name": (
        "core_contracts", '    "tag_list": MappingProxyType({}),', '    "tag_list": MappingProxyType({"name": STR}),'),
    "zone_name_unchecked": (
        "core_contracts", '    "zone_list": MappingProxyType({"name": STR}),', '    "zone_list": MappingProxyType({}),'),
    # PR 2: the helper type boundary and the two declared reads.
    "helper_type_person_admitted": (
        "contracts", 'HELPER_TYPE = re.compile("(?:" + "|".join(HELPER_TYPES) + r")\\Z")',
        'HELPER_TYPE = re.compile("(?:" + "|".join((*HELPER_TYPES, "person")) + r")\\Z")'),
    "helper_type_optional": (
        "contracts", 'Filter("helper_type", HELPER_TYPE, True)', 'Filter("helper_type", HELPER_TYPE, False)'),
    "helper_reads_swapped": (
        "contracts", '    return f"{helper_type}_list", "entity_registry"\n',
        '    return "entity_registry", f"{helper_type}_list"\n'),
    "helper_contract_reads_widened": (
        "contracts", '_HELPER_READS = (*(f"{helper_type}_list" for helper_type in HELPER_TYPES), "entity_registry")',
        '_HELPER_READS = (*(f"{helper_type}_list" for helper_type in HELPER_TYPES), "entity_registry", "device_registry")'),
    "helper_registry_reason_closed": (
        "contracts", '_ROW_REASONS | {"entity_registry_unavailable"},  # entities could not be resolved',
        "_ROW_REASONS,  # entities could not be resolved"),
    "helper_session_declares_every_read": (
        "service", "        session = session_factory((collection, registry_read))\n",
        "        session = session_factory(contract.reads)\n"),
    "helper_cursor_unbound_to_type": (
        "service", _HELPER_FINGERPRINT, _HELPER_FINGERPRINT.replace("dict(request.filters)", "{}")),
    "helper_cursor_codec_shared": ("tool", "codec=HELPER_CURSORS", "codec=GROUP_CURSORS"),
    # PR 2: Core authority and sources.
    "helper_collection_authority_uncaught": (
        "service", "        stored = await session.inventory(collection)\n    except core.CoreReadError:\n",
        "        stored = await session.inventory(collection)\n    except ZeroDivisionError:\n"),
    "helper_registry_authority_uncaught": (
        "service", "        registry = await session.inventory(registry_read)\n    except core.CoreReadError:\n",
        "        registry = await session.inventory(registry_read)\n    except ZeroDivisionError:\n"),
    "helper_unavailable_collection_listed": (
        "service", '    if stored.status == core.UNAVAILABLE:\n        raise c.refusal("sources_unavailable")\n',
        "    if False:\n        pass\n"),
    "helper_dropped_rows_unreported": ("service", "    reasons = _source_reasons(stored)\n", "    reasons = set()\n"),
    "helper_registry_unavailable_unreported": (
        "service", '        reasons.add("entity_registry_unavailable")\n        index = None\n', "        index = None\n"),
    "helper_foreign_registry_drift_reported": (
        "service", "a helper's own claims.\n        reasons |= _source_reasons(registry)\n",
        "a helper's own claims.\n        reasons |= set(registry.partial)\n"),
    "helper_registry_drops_unreported": (
        "service", "a helper's own claims.\n        reasons |= _source_reasons(registry)\n",
        "a helper's own claims.\n"),
    # PR 2: the registry index.
    "other_platform_claims": (
        "service", "        if type(platform) is str and platform != helper_type:\n",
        "        if type(platform) is str and False:\n"),
    "drifted_unique_id_ignored": (
        "service", "        if type(unique_id) is not str:\n            index.uncertain_all = True\n",
        "        if type(unique_id) is not str:\n            continue\n"),
    "drifted_platform_ignored": (
        "service", "        elif type(platform) is not str:\n            index.uncertain_ids.add(unique_id)\n",
        "        elif type(platform) is not str:\n            continue\n"),
    # PR 2: entity resolution.
    "first_of_two_claims_taken": ("service", _HELPER_GUESS, "            if claims:\n"),
    "uncertain_id_resolved": ("service", _HELPER_GUESS, "            if len(claims) == 1:\n"),
    "ambiguity_not_flagged": (
        "service", '                invalid.add("entity_id")  # never a guess between claims\n', "                pass\n"),
    "uncertain_all_ignored": (
        "service", _HELPER_UNCERTAIN, "            elif claims or helper_id in index.uncertain_ids:\n"),
    "not_registered_despite_drops": ("service", "            elif not registry.dropped:\n", "            elif True:\n"),
    "unresolved_original_name_set": (
        "service", 'name, entity_id, original_name, status = stored_name, None, None, "unresolved"',
        'name, entity_id, original_name, status = stored_name, None, stored_name, "unresolved"'),
    "resolved_original_name_withheld": (
        "service", 'original_name, status = stored_name, "resolved"', 'original_name, status = None, "resolved"'),
    "registry_name_ignored": (
        "service", "                name = _registry_name(entry, stored_name, invalid)\n",
        "                name = stored_name\n"),
    "registry_name_kind_unchecked": ("service", _REGISTRY_NAME_KIND, ""),
    "registry_original_name_skipped": (
        "service", '    for key in ("name", "original_name"):\n', '    for key in ("name",):\n'),
    # PR 2: the stored name.
    "helper_row_kind_unchecked": (
        "projections", '    if type(row) is not dict:\n        return None, ["name"]\n    name = row.get("name")\n',
        '    name = row.get("name") if type(row) is dict else None\n'),
    "helper_name_kind_unchecked": (
        "projections", "    if name is None or type(name) is str:\n        return name, []\n",
        "    if True:\n        return name, []\n"),
    # PR 3: Core rows and reads (Q-A, additive).
    "exposure_payload_unchecked": (
        "core_contracts",
        '    if type(entity_id) is not str or read.argument.fullmatch(entity_id) is None:\n'
        '        raise CoreReadError("invalid_arguments")\n    return {"type": read.command, "entity_ids": [entity_id]}\n',
        '    return {"type": read.command, "entity_ids": [entity_id]}\n'),
    "resource_id_required": ("core_contracts", '    "dashboard_resources": frozenset({"id"}),\n', ""),
    "exposure_assistant_dropped": (
        "core_contracts", 'EXPOSURE_ASSISTANTS = ("cloud.alexa", "cloud.google_assistant", "conversation")',
        'EXPOSURE_ASSISTANTS = ("cloud.alexa", "cloud.google_assistant")'),
    "listed_not_list_admitted": (
        "core_reads",
        '    if type(raw) is not list:\n        return _unavailable(name, "invalid_response")\n'
        '    if len(raw) > c.MAX_ITEMS:\n        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", '
        'observed=len(raw))\n    rows: list[Any] = []\n',
        '    if len(raw) > c.MAX_ITEMS:\n        return ReadResult(name, c.UNAVAILABLE, '
        '"inventory_bound_exceeded", observed=len(raw))\n    rows: list[Any] = []\n'),
    "listed_bound_dropped": (
        "core_reads",
        '    if len(raw) > c.MAX_ITEMS:\n        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", '
        'observed=len(raw))\n    rows: list[Any] = []\n',
        "    rows: list[Any] = []\n"),
    "listed_placeholder_dropped": (
        "core_reads", "            dropped += 1\n            rows.append(None)\n", "            dropped += 1\n"),
    "listed_all_dropped_complete": (
        "core_reads", '    if raw and dropped == len(raw):\n        return _unavailable(name, "invalid_response")\n'
        "    return _finished(name, tuple(rows), partial, dropped)\n",
        "    return _finished(name, tuple(rows), partial, dropped)\n"),
    "info_not_dict_admitted": (
        "core_reads", '    if type(raw) is not dict:\n        return _unavailable(name, "invalid_response")\n'
        "    partial: set[str] = set()\n    return _finished(name, MappingProxyType(_reduced(",
        "    partial: set[str] = set()\n    return _finished(name, MappingProxyType(_reduced("),
    "reduced_missing_required_admitted": (
        "core_reads", "            if field_name not in optional:\n                projected[field_name] = INVALID\n"
        '                partial.add("field_drift")\n            continue\n', "            continue\n"),
    "reduced_kind_unchecked": (
        "core_reads", "        if _kind_valid(kind, value):\n            projected[field_name] = value\n"
        '        else:\n            projected[field_name] = INVALID\n            partial.add("field_drift")\n'
        "    return projected\n", "        projected[field_name] = value\n    return projected\n"),
    "should_expose_settings_kind_unchecked": (
        "core_reads", "    if type(settings) is not dict:\n        return INVALID\n    if \"should_expose\" not in settings:\n",
        "    if \"should_expose\" not in settings:\n"),
    "should_expose_missing_as_invalid": (
        "core_reads", "    if \"should_expose\" not in settings:\n        return None\n",
        "    if \"should_expose\" not in settings:\n        return INVALID\n"),
    "should_expose_value_kind_unchecked": (
        "core_reads", "    return value if type(value) is bool else INVALID\n", "    return value\n"),
    "exposure_entity_absent_admitted": (
        "core_reads", '    if type(raw) is not dict or entity_id not in raw:\n        return _unavailable(name, "invalid_response")\n',
        '    if type(raw) is not dict:\n        return _unavailable(name, "invalid_response")\n'),
    "exposure_extra_keys_unreported": (
        "core_reads", '    if set(raw) != {entity_id}:\n        partial.add("field_drift")\n', ""),
    "exposure_null_entry_refused": (
        "core_reads", "    if entry is None:\n        return _finished(name, None, partial)\n", ""),
    "exposure_entry_kind_unchecked": (
        "core_reads", '    if type(entry) is not dict:\n        return _unavailable(name, "invalid_response")\n'
        "    # Core 2026.11.3 always sends ``options``", "    # Core 2026.11.3 always sends ``options``"),
    "exposure_bad_options_as_nothing_stored": (
        "core_reads", "        settings = {assistant: INVALID for assistant in c.EXPOSURE_ASSISTANTS}\n",
        "        settings = {assistant: None for assistant in c.EXPOSURE_ASSISTANTS}\n"),
    "exposure_bad_options_unreported": (
        "core_reads", '    if type(options) is not dict:\n        partial.add("field_drift")\n',
        "    if type(options) is not dict:\n"),
    "exposure_invalid_setting_unreported": (
        "core_reads", '        if any(value is INVALID for value in settings.values()):\n            partial.add("field_drift")\n',
        ""),
    "listed_read_undeclared": (
        "core_reads", '        read = self._declared(name, "listed")\n', "        read = c.READS[name]\n"),
    "info_read_undeclared": (
        "core_reads", '        read = self._declared(name, "info")\n', "        read = c.READS[name]\n"),
    "exposure_read_undeclared": ("core_reads", '        self._declared(name, "exposure_entries")\n', ""),
    # PR 3: the URL and the resource projection.
    "url_fragment_kept": ("projections", '    head, separator, _ = head.partition("#")\n', '    separator = ""\n'),
    "url_query_kept": ("projections", '    head, separator, _ = head.partition("?")\n', '    separator = ""\n'),
    "url_userinfo_kept": (
        "projections", '        if at >= 0:\n            withheld.append("userinfo")\n'
        "            head = head[:start] + head[at + 1:]\n", ""),
    "url_userinfo_cut_at_first_at": ("projections", 'at = head.rfind("@", start, end)', 'at = head.find("@", start, end)'),
    "url_tabs_and_newlines_kept": (
        "projections", "    head = url.translate(_DROPPED).strip(_EDGES)\n", "    head = url.strip(_EDGES)\n"),
    "url_edges_kept": ("projections", "    head = url.translate(_DROPPED).strip(_EDGES)\n", "    head = url.translate(_DROPPED)\n"),
    "url_scheme_ignored": ("projections", "    scheme = _SCHEME.match(head)\n", "    scheme = None\n"),
    "url_leading_slashes_ignored": (
        "projections", r'    if scheme or head[:2] in ("//", "\\\\", "/\\", "\\/"):' + "\n", "    if scheme:\n"),
    "url_backslash_slash_not_skipped": ("projections", r'_SLASHES = "/\\"', '_SLASHES = "/"'),
    "url_backslash_not_authority_end": (
        "projections", r'(head.find("/", start), head.find("\\", start))', '(head.find("/", start),)'),
    "resource_type_outside_set_admitted": (
        "projections", "    if type(resource_type) is not str or resource_type not in c.RESOURCE_TYPES:\n",
        "    if type(resource_type) is not str:\n"),
    "resource_url_unstripped": ("projections", "        url, withheld = strip_url(url)\n", "        pass\n"),
    "resource_url_kind_unchecked": (
        "projections", '    else:\n        invalid.append("url")\n        url = None\n    return {"type": resource_type',
        '    return {"type": resource_type'),
    # PR 3: contracts.
    "resource_types_narrowed": (
        "contracts", 'RESOURCE_TYPES = frozenset({"js", "css", "module", "html"})',
        'RESOURCE_TYPES = frozenset({"js", "css", "module"})'),
    "resource_modes_widened": (
        "contracts", 'RESOURCE_MODES = frozenset({"storage", "yaml"})',
        'RESOURCE_MODES = frozenset({"storage", "yaml", "auto", "safe"})'),
    "exposure_paged": (
        "contracts", '    filters=(Filter("entity_id", STRICT_ENTITY_ID, True),),\n    paged=False,\n',
        '    filters=(Filter("entity_id", STRICT_ENTITY_ID, True),),\n    paged=True,\n'),
    "paging_arguments_everywhere": (
        "contracts", "    paging_arguments = ALLOWED_LIST_ARGUMENTS if contract.paged else frozenset()\n",
        "    paging_arguments = ALLOWED_LIST_ARGUMENTS\n"),
    "exposure_entity_optional": (
        "contracts", '    filters=(Filter("entity_id", STRICT_ENTITY_ID, True),),',
        '    filters=(Filter("entity_id", STRICT_ENTITY_ID, False),),'),
    "exposure_not_registered_reason_closed": ("contracts", '        "not_in_entity_registry",', ""),
    "resource_mode_reason_closed": (
        "contracts", '    partial_reasons=_ROW_REASONS | {"resource_mode_unavailable"},',
        "    partial_reasons=_ROW_REASONS,"),
    # PR 3: the resource list.
    "resource_position_in_any_mode": (
        "service", '        if resource_id is None and mode == "yaml":\n', "        if resource_id is None:\n"),
    "resource_id_grammar_unchecked": (
        "service", "        elif type(resource_id) is str and core.ROW_ID.fullmatch(resource_id):\n",
        "        elif type(resource_id) is str:\n"),
    "resource_malformed_unreported": (
        "service", '        else:\n            reasons.add("malformed_rows")\n    return rows\n', "    return rows\n"),
    "resource_positions_renumbered": (
        "service", "    for position, row in enumerate(resources.value, start=1):\n        if row is None:\n",
        "    for position, row in enumerate((row for row in resources.value if row is not None), start=1):\n"
        "        if row is None:\n"),
    "resource_unavailable_listed": (
        "service", '    if resources.status == core.UNAVAILABLE:\n        raise c.refusal("sources_unavailable")\n', ""),
    "resource_list_authority_uncaught": (
        "service", "    try:\n        session = session_factory(contract.reads)\n"
        '        resources = await session.listed("dashboard_resources")\n    except core.CoreReadError:\n'
        '        raise c.refusal("authority_unavailable") from None\n',
        "    session = session_factory(contract.reads)\n"
        '    resources = await session.listed("dashboard_resources")\n'),
    "resource_mode_authority_uncaught": (
        "service", '    try:\n        info = await session.info("dashboard_resource_mode")\n    except core.CoreReadError:\n'
        '        raise c.refusal("authority_unavailable") from None\n',
        '    info = await session.info("dashboard_resource_mode")\n'),
    "resource_mode_unchecked": (
        "service", '    if mode not in c.RESOURCE_MODES:\n        reasons.add("resource_mode_unavailable")\n'
        "        mode = None\n", ""),
    "resource_mode_unavailable_unreported": (
        "service", '    if mode not in c.RESOURCE_MODES:\n        reasons.add("resource_mode_unavailable")\n',
        "    if mode not in c.RESOURCE_MODES:\n"),
    "resource_head_unbudgeted": (
        "service", "codec=codec, budget=budget - len(_compact(head)))", "codec=codec, budget=budget)"),
    "resource_cursor_codec_shared": ("tool", "request, codec=RESOURCE_CURSORS, **kwargs))",
                                     "request, codec=HELPER_CURSORS, **kwargs))"),
    # PR 3: assistant exposure.
    "exposure_not_registered_unreported": ("service", '        reasons.add("not_in_entity_registry")\n', ""),
    "exposure_invalid_value_kept": (
        "service", "            if value is INVALID:\n                invalid.append(assistant)\n"
        "                value = None\n", ""),
    "exposure_invalid_not_named": (
        "service", "            if value is INVALID:\n                invalid.append(assistant)\n",
        "            if value is INVALID:\n"),
    "exposure_unknown_as_not_anywhere": (
        "service", "    anywhere = True if True in values else False if all(value is False for value in values) else None\n",
        "    anywhere = True in values\n"),
    "exposure_unknown_overrides_true": (
        "service", "    anywhere = True if True in values else False if all(value is False for value in values) else None\n",
        "    anywhere = None if None in values else True in values\n"),
    "exposure_redaction_unreported": (
        "service", '    clean_id = clean(entity_id, str, tally)\n    if tally.redacted:\n        reasons.add("redacted_by_policy")\n',
        "    clean_id = clean(entity_id, str, tally)\n    if tally.redacted:\n        pass\n"),
    "exposure_entity_id_uncleaned": ("service", '        "entity_id": clean_id,\n', '        "entity_id": entity_id,\n'),
    "exposure_reasons_unfiltered": (
        "service", '    clean_id = clean(entity_id, str, tally)\n    if tally.redacted:\n        reasons.add("redacted_by_policy")\n'
        '    if tally.truncated:\n        reasons.add("truncated_text")\n    reasons &= contract.partial_reasons\n',
        '    clean_id = clean(entity_id, str, tally)\n    if tally.redacted:\n        reasons.add("redacted_by_policy")\n'
        '    if tally.truncated:\n        reasons.add("truncated_text")\n'),
    "exposure_budget_unchecked": (
        "service", '        "is_exposed_anywhere": anywhere,\n        "invalid_fields": sorted(invalid),\n    }\n'
        '    if len(_compact(reply)) > budget:\n        raise c.refusal("sources_unavailable")\n',
        '        "is_exposed_anywhere": anywhere,\n        "invalid_fields": sorted(invalid),\n    }\n'),
    # PR 4: the todo_items row and its reads (Q-A, additive).
    "todo_payload_any_domain": (
        "core_contracts", '    if (type(entity_id) is not str or not entity_id.startswith("todo.")\n'
        "            or read.argument.fullmatch(entity_id) is None):\n",
        "    if (type(entity_id) is not str\n            or read.argument.fullmatch(entity_id) is None):\n"),
    "todo_payload_pattern_unchecked": (
        "core_contracts", '    if (type(entity_id) is not str or not entity_id.startswith("todo.")\n'
        "            or read.argument.fullmatch(entity_id) is None):\n",
        '    if (type(entity_id) is not str or not entity_id.startswith("todo.")):\n'),
    "todo_statuses_narrowed": (
        "core_contracts", 'TODO_STATUSES = ("needs_action", "completed")', 'TODO_STATUSES = ("needs_action",)'),
    "todo_lists_per_read_widened": ("core_contracts", "TODO_LISTS_PER_READ = 200", "TODO_LISTS_PER_READ = 201"),
    "todo_items_bound_dropped": (
        "core_reads", '    if len(items) > c.MAX_ITEMS:\n        return ReadResult(name, c.UNAVAILABLE, '
        '"inventory_bound_exceeded", observed=len(items))\n', ""),
    "todo_items_not_list_admitted": (
        "core_reads", '    items = raw.get("items") if type(raw) is dict else None\n    if type(items) is not list:\n',
        '    items = raw.get("items") if type(raw) is dict else None\n    if items is None:\n'),
    "todo_extra_keys_unreported": ("core_reads", '    if set(raw) != {"items"}:\n        partial.add("field_drift")\n', ""),
    "todo_unrecognized_status_unreported": (
        "core_reads", '            key = "unrecognized"\n            partial.add("field_drift")\n',
        '            key = "unrecognized"\n'),
    "todo_status_kind_unchecked": (
        "core_reads", "        status = item.get(\"status\") if type(item) is dict else INVALID\n",
        "        status = item.get(\"status\") if type(item) is dict else None\n"),
    "todo_total_uncounted": ('core_reads', '        counts[key] += 1\n        counts["total"] += 1\n',
                             "        counts[key] += 1\n"),
    "todo_read_undeclared": ("core_reads", '        self._declared(name, "todo_items")\n', ""),
    "todo_per_read_bound_dropped": (
        "core_reads", "    if entity_ids is None or len(entity_ids) > c.TODO_LISTS_PER_READ:\n",
        "    if entity_ids is None:\n"),
    "todo_duplicate_lists_admitted": (
        "core_reads", '        if len(set(entity_ids)) != len(entity_ids):\n            raise c.CoreReadError("invalid_arguments")\n', ""),
    "todo_failed_list_unreported": (
        "core_reads", '            return self._record(_unavailable(name, failed[0].reason))\n'
        '        partial = {"item_failures"} if failed else set()\n',
        '            return self._record(_unavailable(name, failed[0].reason))\n'
        "        partial = set()\n"),
    "todo_all_failed_partial": (
        "core_reads", "        if len(failed) == len(outcomes):\n            return self._record(_unavailable(name, failed[0].reason))\n", ""),
    "todo_list_drift_unreported": (
        "core_reads", '            return self._record(_unavailable(name, failed[0].reason))\n'
        '        partial = {"item_failures"} if failed else set()\n'
        '        if any(outcome.status == c.PARTIAL for outcome in outcomes.values()):\n            partial.add("field_drift")\n',
        '            return self._record(_unavailable(name, failed[0].reason))\n'
        '        partial = {"item_failures"} if failed else set()\n'),
    # PR 4: the zone and to-do projections.
    "zone_member_id_kinds_unchecked": (
        "projections", "    if type(members) is list and all(type(item) is str for item in members):\n",
        "    if type(members) is list:\n"),
    "zone_member_drift_unnamed": (
        "projections", "    invalid.append(field)\n    return None, None, False\n",
        "    return None, None, False\n"),
    "zone_coordinate_range_unchecked": (
        "projections", "    if type(value) in (int, float) and -limit <= value <= limit:\n",
        "    if type(value) in (int, float):\n"),
    "zone_attributes_kind_unchecked": (
        "projections", '    if attributes is INVALID or type(attributes) is not dict:\n        return ({"name": None, "icon": None, "radius"',
        '    if attributes is INVALID:\n        return ({"name": None, "icon": None, "radius"'),
    "todo_attributes_kind_unchecked": (
        "projections", '    if attributes is INVALID or type(attributes) is not dict:\n        return {"name": None, "icon": None, "supported_features"',
        '    if attributes is INVALID:\n        return {"name": None, "icon": None, "supported_features"'),
    "zone_radius_kind_unchecked": (
        "projections", '    if radius is not None and type(radius) not in (int, float):\n', "    if False:\n"),
    "zone_flag_kind_unchecked": (
        "projections", "        if value is not None and type(value) is not bool:\n", "        if False:\n"),
    "todo_features_kind_unchecked": (
        "projections", '    if features is not None and type(features) is not int:\n', "    if False:\n"),
    "todo_state_returned": (
        "projections", '    return {"name": name, "icon": icon, "supported_features": features}, sorted(invalid)\n',
        '    return {"name": name, "icon": icon, "supported_features": features, "state": row.get("state")}, '
        "sorted(invalid)\n"),
    # PR 4: contracts.
    "zone_registry_reason_closed": (
        "contracts", '        "entity_registry_unavailable",  # sources could not be resolved\n', ""),
    "zone_member_reason_closed": (
        "contracts", '        "member_list_truncated",        # a zone listed more than MAX_MEMBERS persons or trackers\n', ""),
    "todo_truncation_reason_closed": (
        "contracts", '        "todo_items_truncated",      # a list had more than TODO_ITEMS_KEPT items\n', ""),
    "todo_counts_reason_closed": ('contracts', '        "item_counts_unavailable",   # a list\'s todo/item/list read failed\n', ""),
    "todo_status_reason_closed": ('contracts', '        "unrecognized_item_status",  # an item\'s status is not one Core defines\n', ""),
    # PR 4: the zone list.
    "zone_registry_authority_uncaught": (
        "service", '    try:\n        entities = await session.inventory("entity_registry")\n    except core.CoreReadError:\n'
        '        raise c.refusal("authority_unavailable") from None\n',
        '    entities = await session.inventory("entity_registry")\n'),
    "zone_registry_unavailable_unreported": (
        "service", '    if entities.status == core.UNAVAILABLE:\n        reasons.add("entity_registry_unavailable")\n',
        "    if entities.status == core.UNAVAILABLE:\n        pass\n"),
    "zone_registry_drops_unreported": ("service", "        reasons |= _source_reasons(entities)\n", "        pass\n"),
    "zone_rows_unfiltered": (
        "service", '    rows = ((entity_id, row) for entity_id, row in zone_states.value.items() if entity_id.startswith("zone."))\n',
        "    rows = ((entity_id, row) for entity_id, row in zone_states.value.items())\n"),
    "zone_other_platform_stored": (
        "service", '        elif status == "not_registered" or (status == "resolved" and platform != "zone"):\n',
        '        elif status == "not_registered":\n'),
    "zone_unique_id_kind_unchecked": ("service", "            if type(unique_id) is str:\n", "            if True:\n"),
    "zone_bad_unique_id_unnamed": (
        "service", '            else:\n                invalid.add("zone_id")\n', "            else:\n                pass\n"),
    "zone_registry_drift_unnamed": (
        "service", '        if drift:\n            invalid.add("source")\n', "        if drift:\n            pass\n"),
    "zone_cursor_codec_shared": ("tool", "request, codec=ZONE_CURSORS, **kwargs))", "request, codec=HELPER_CURSORS, **kwargs))"),
    # PR 4: the to-do list list.
    "todo_rows_unfiltered": (
        "service", '    rows = [(entity_id, row) for entity_id, row in todo_states.value.items() if entity_id.startswith("todo.")]\n',
        "    rows = [(entity_id, row) for entity_id, row in todo_states.value.items()]\n"),
    "todo_counts_read_for_every_list": (
        "service", "        counts = await session.todo_item_counts([entry[1] for entry in entries[offset: offset + request.limit]])\n",
        "        counts = await session.todo_item_counts([entry[1] for entry in entries[offset:]])\n"),
    "todo_counts_authority_uncaught": (
        "service", "    try:\n        counts = await session.todo_item_counts([entry[1] for entry in entries[offset: offset + request.limit]])\n"
        '    except core.CoreReadError:\n        raise c.refusal("authority_unavailable") from None\n',
        "    counts = await session.todo_item_counts([entry[1] for entry in entries[offset: offset + request.limit]])\n"),
    "todo_counts_unavailable_unreported": (
        "service", '                    {"item_counts_unavailable"})\n', '                    set())\n'),
    "todo_items_not_nulled_when_unavailable": (
        "service", '{**fields, "item_counts": None, "items": None, "items_truncated": False}',
        '{**fields, "item_counts": None, "items": [], "items_truncated": False}'),
    "todo_truncation_unreported": (
        "service", '        if outcome.dropped:\n            own.add("todo_items_truncated")\n', ""),
    "todo_truncation_flag_dropped": (
        "service", '"items_truncated": bool(outcome.dropped)}', '"items_truncated": False}'),
    "todo_withheld_item_field_unnamed": (
        "service", '                invalid = sorted({*invalid, *withheld})\n', "                pass\n"),
    "todo_items_cap_widened": ("core_reads", "TODO_ITEMS_KEPT = 15", "TODO_ITEMS_KEPT = 16"),
    "todo_items_cap_narrowed": ("core_reads", "TODO_ITEMS_KEPT = 15", "TODO_ITEMS_KEPT = 14"),
    "todo_items_cap_dropped": (
        "core_reads", "enumerate(items[:TODO_ITEMS_KEPT])", "enumerate(items)"),
    "todo_overflow_uncounted": (
        "core_reads", "len(items) - len(entries),", "0,"),
    "todo_byte_bound_removed": (
        "core_reads", "TODO_ITEMS_MAX_BYTES = 30_000", "TODO_ITEMS_MAX_BYTES = 10 ** 9"),
    "todo_bound_counts_python_length": (
        "core_reads", "size += _json_text_bytes(value)", "size += len(value)"),
    "todo_bound_ignores_the_item_just_over": (
        "core_reads", "        if room < 0:\n            break\n", "        if room < -TODO_ITEMS_MAX_BYTES:\n            break\n"),
    "todo_item_uid_returned": (
        "core_reads", '    for key in ("summary", "status", "due", "description"):\n        value = source.get(key)\n',
        '    for key in ("summary", "status", "due", "description", "uid"):\n        value = source.get(key)\n'),
    "todo_item_text_kind_unchecked": (
        "core_reads", "        elif value is not None and type(value) is not str:\n            invalid.append(",
        "        elif False:\n            invalid.append("),
    "todo_item_text_drift_unnamed": (
        "core_reads", '            invalid.append(f"items[{position}].{key}")\n', "            pass\n"),
    "todo_item_status_widened": (
        "core_reads", "            if value is not None and not (type(value) is str and value in c.TODO_STATUSES):\n",
        "            if False:\n"),
    "todo_item_description_dropped": (
        "core_reads", '    for key in ("summary", "status", "due", "description"):\n        value = source.get(key)\n',
        '    for key in ("summary", "status", "due"):\n        value = source.get(key)\n'),
    "todo_unrecognized_unreported": ("service", '            own.add("unrecognized_item_status")\n', "            pass\n"),
    "todo_drift_unreported": (
        "service", '        elif outcome.status == core.PARTIAL:\n            own.add("field_drift")\n', ""),
    "todo_cursor_codec_shared": ("tool", "request, codec=TODO_CURSORS, **kwargs))", "request, codec=HELPER_CURSORS, **kwargs))"),
    # PR 5: the bounded subscription (clients/websocket.py, sheet B4).
    "health_frame_cap_dropped": ("websocket", "                            if frames > SYSTEM_HEALTH_FRAMES:\n",
                                 "                            if False:\n"),
    "health_frame_cap_widened": ("websocket", "SYSTEM_HEALTH_FRAMES = 256", "SYSTEM_HEALTH_FRAMES = 100_000"),
    "health_frame_size_unchecked": (
        "websocket", "                            if size > limit or consumed > SYSTEM_HEALTH_BYTES:\n",
        "                            if consumed > SYSTEM_HEALTH_BYTES:\n"),
    "health_total_bytes_unchecked": (
        "websocket", "                            if size > limit or consumed > SYSTEM_HEALTH_BYTES:\n",
        "                            if size > limit:\n"),
    "health_total_bytes_widened": ("websocket", "SYSTEM_HEALTH_BYTES = 1_048_576", "SYSTEM_HEALTH_BYTES = 104_857_600"),
    "health_frame_bytes_widened": ("websocket", "SYSTEM_HEALTH_FRAME_BYTES = 262_144", "SYSTEM_HEALTH_FRAME_BYTES = 262_145"),
    "health_auth_bytes_widened": ("websocket", "SYSTEM_HEALTH_AUTH_BYTES = 4_096", "SYSTEM_HEALTH_AUTH_BYTES = 262_144"),
    "health_auth_frame_limit_dropped": (
        "websocket", "                        greeting = await receive(SYSTEM_HEALTH_AUTH_BYTES)\n",
        "                        greeting = await receive()\n"),
    "health_deadline_dropped": ("websocket", "            async with asyncio.timeout(seconds):\n",
                                "            async with asyncio.timeout(None):\n"),
    "health_seconds_unbounded": (
        "websocket", "not math.isfinite(seconds) or not 0 < seconds <= SYSTEM_HEALTH_SECONDS:",
        "not math.isfinite(seconds) or not 0 < seconds:"),
    "health_seconds_kind_unchecked": (
        "websocket", "        if type(seconds) not in (int, float) or not math.isfinite(seconds)",
        "        if not math.isfinite(seconds)"),
    "health_redirect_followed": (
        "websocket", "        trace.on_request_redirect.append(reject_redirect)\n        frames = 0\n", "        frames = 0\n"),
    "health_environment_proxy_used": (
        "websocket", "                    timeout=aiohttp.ClientTimeout(total=seconds), trust_env=False,\n",
        "                    timeout=aiohttp.ClientTimeout(total=seconds), trust_env=True,\n"),
    "health_binary_frame_admitted": (
        "websocket", "                            if frame.type != aiohttp.WSMsgType.TEXT:\n"
        "                                # MESSAGE_TOO_BIG, a close or a binary frame.\n",
        "                            if frame.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):\n"
        "                                # MESSAGE_TOO_BIG, a close or a binary frame.\n"),
    "health_duplicate_keys_admitted": (
        "websocket", "                                data = json.loads(frame.data, object_pairs_hook=pairs,\n",
        "                                data = json.loads(frame.data,\n"),
    "health_non_finite_admitted": (
        "websocket", "                                                  parse_constant=constant, parse_float=float_value)\n",
        "                                                  parse_float=float)\n"),
    "health_non_object_admitted": (
        "websocket", "                            if type(data) is not dict:\n                                raise malformed()\n"
        "                            return data\n", "                            return data\n"),
    "health_greeting_unchecked": (
        "websocket", '                        greeting = await receive(SYSTEM_HEALTH_AUTH_BYTES)\n'
        '                        if greeting.get("type") != "auth_required":\n',
        "                        greeting = await receive(SYSTEM_HEALTH_AUTH_BYTES)\n                        if False:\n"),
    "health_auth_unchecked": (
        "websocket", '                        auth = await receive(SYSTEM_HEALTH_AUTH_BYTES)\n'
        '                        if auth.get("type") != "auth_ok":\n',
        "                        auth = await receive(SYSTEM_HEALTH_AUTH_BYTES)\n                        if False:\n"),
    "health_authority_after_auth_dropped": (
        "websocket", '                        authorized()\n                        await websocket.send_json({"id": 1, "type": SYSTEM',
        '                        await websocket.send_json({"id": 1, "type": SYSTEM'),
    "health_authority_before_connect_dropped": (
        "websocket", "        authorized()\n        started = time.perf_counter()\n        telemetry.begin_ha_attempt(started)\n"
        "        trace = aiohttp.TraceConfig()\n        trace.on_request_redirect.append(reject_redirect)\n        frames = 0\n",
        "        started = time.perf_counter()\n        if telemetry is not None:\n            telemetry.begin_ha_attempt(started)\n"
        "        trace = aiohttp.TraceConfig()\n        trace.on_request_redirect.append(reject_redirect)\n        frames = 0\n"),
    "health_authority_before_publication_dropped": (
        "websocket", '        authorized()\n        return {"initial": initial', '        return {"initial": initial'),
    "health_result_id_unchecked": (
        "websocket", '"type": SYSTEM_HEALTH_COMMAND})\n                        message = await receive()\n'
        '                        if (message.get("type") != "result" or type(message.get("id")) is not int\n'
        '                                or message["id"] != 1 or type(message.get("success")) is not bool):\n',
        '"type": SYSTEM_HEALTH_COMMAND})\n                        message = await receive()\n'
        '                        if (message.get("type") != "result"\n'
        '                                or type(message.get("success")) is not bool):\n'),
    "health_result_shape_unchecked": (
        "websocket", '                        if "result" not in message or "error" in message:\n                            raise malformed()\n', ""),
    "health_command_failure_unauthorized_unmapped": (
        "websocket", '                            if code in ("unauthorized", "forbidden"):\n', "                            if False:\n"),
    "health_event_keys_unchecked": (
        "websocket", '                            if (frozenset(message) != _EVENT_KEYS or message["type"] != "event"\n',
        '                            if (not {"id", "type"} <= frozenset(message) or message["type"] != "event"\n'),
    "health_event_id_unchecked": (
        "websocket", '                                    or type(message["id"]) is not int or message["id"] != 1\n', ""),
    "health_initial_not_first": (
        "websocket", '                                if kind != "initial":\n                                    raise malformed()\n', ""),
    "health_unknown_event_admitted": (
        "websocket", '                                break\n                            else:\n                                raise malformed()\n',
        '                                break\n'),
    "health_finish_ignored": (
        "websocket", '                            elif kind == "finish":\n                                break\n',
        '                            elif kind == "finish":\n                                pass\n'),
    "health_timeout_before_initial_returned": (
        "websocket", "            timed_out = True\n            if initial is None:\n",
        "            timed_out = True\n            if False:\n"),
    # PR 5: the system_health row and its projection (Q-A, additive).
    "health_kept_key_added": (
        "core_contracts", '        "python_version", "os_name", "os_version", "arch",\n',
        '        "python_version", "os_name", "os_version", "arch", "timezone",\n'),
    "health_domain_pattern_widened": (
        "core_contracts", 'SYSTEM_HEALTH_DOMAIN = re.compile(r"[a-z0-9_]{1,64}\\Z")',
        'SYSTEM_HEALTH_DOMAIN = re.compile(r"[^\\x00]{1,64}\\Z")'),
    "health_domain_length_unbounded": (
        "core_contracts", 'SYSTEM_HEALTH_DOMAIN = re.compile(r"[a-z0-9_]{1,64}\\Z")',
        'SYSTEM_HEALTH_DOMAIN = re.compile(r"[a-z0-9_]{1,}\\Z")'),
    "health_row_kind_changed": (
        "core_contracts", '        CoreRead("system_health", "websocket", "system_health/info", BASIC_WEBSOCKET, False,\n'
        '                 "subscription"),\n',
        '        CoreRead("system_health", "websocket", "system_health/info", BASIC_WEBSOCKET, False,\n'
        '                 "listed"),\n'),
    "health_raw_shape_unchecked": (
        "core_reads", '    if (type(raw) is not dict or frozenset(raw) != _HEALTH_RAW or type(raw["initial"]) is not dict\n',
        '    if (type(raw) is not dict or type(raw["initial"]) is not dict\n'),
    "health_initial_extra_keys_unreported": (
        "core_reads", '    if frozenset(raw["initial"]) != {"type", "data"}:\n        partial.add("field_drift")\n', ""),
    "health_domain_pattern_unchecked": (
        "core_reads", "        if type(domain) is not str or c.SYSTEM_HEALTH_DOMAIN.fullmatch(domain) is None:\n",
        "        if type(domain) is not str:\n"),
    "health_every_key_kept": (
        "core_reads", "        for key in keys:\n            if key in info:\n", "        for key in info:\n            if True:\n"),
    "health_typed_value_kept": (
        "core_reads", '        return kind if kind in _HEALTH_STATUSES else "ok"\n', "        return value\n"),
    "health_typed_kind_unchecked": (
        "core_reads", "        if type(kind) is not str:\n            return INVALID\n        return kind if kind",
        "        return kind if kind"),
    "health_container_value_kept": (
        "core_reads", "    if value is None or type(value) in (str, bool, int):\n",
        "    if value is None or type(value) in (str, bool, int, list):\n"),
    "health_non_finite_value_kept": (
        "core_reads", "    if type(value) is float and value == value and value not in (float(\"inf\"), float(\"-inf\")):\n",
        "    if type(value) is float:\n"),
    "health_failed_domain_read": (
        "core_reads", '        if "error" in info:\n            statuses[domain] = "failed"\n            continue\n', ""),
    "health_block_keys_unchecked": (
        "core_reads", '        if not frozenset(block) <= _HEALTH_BLOCK:\n            partial.add("field_drift")\n', ""),
    "health_invalid_info_unreported": (
        "core_reads", '            statuses[domain] = "invalid"\n            partial.add("field_drift")\n',
        '            statuses[domain] = "invalid"\n'),
    "health_invalid_value_unreported": (
        "core_reads", "                platform[domain][key] = value\n                if value is INVALID:\n"
        '                    partial.add("field_drift")\n', "                platform[domain][key] = value\n"),
    "health_update_keys_unchecked": (
        "core_reads", "        if (type(success) is not bool or frozenset(update) != _UPDATE_KEYS[success]\n",
        "        if (type(success) is not bool\n"),
    "health_update_unpending_applied": (
        "core_reads", '        if values is None or values.get(key) != "pending":\n', "        if values is None:\n"),
    "health_failed_update_ok": (
        "core_reads", '        value = _health_value(update["data"]) if success else "failed"\n',
        '        value = _health_value(update["data"]) if success else "ok"\n'),
    "health_read_undeclared": ("core_reads", '        self._declared(name, "subscription")\n', ""),
    # PR 5: contracts, the reply and the tool.
    "health_other_domains_cap_widened": ("contracts", "MAX_OTHER_DOMAINS = 64", "MAX_OTHER_DOMAINS = 65"),
    "health_paged": (
        "contracts", '        "truncated_text",\n    }),\n    paged=False,\n)\n_OVERVIEW_READS',
        '        "truncated_text",\n    }),\n    paged=True,\n)\n_OVERVIEW_READS'),
    "health_unfinished_reason_closed": (
        "contracts", "        \"stream_unfinished\",        # the deadline came before Core's finish event\n", ""),
    "health_other_domains_uncapped": (
        "service", '    platform["other_domains"] = other[:c.MAX_OTHER_DOMAINS]\n', '    platform["other_domains"] = other\n'),
    "health_truncation_unreported": (
        "service", '    if platform["other_domains_truncated"]:\n        reasons.add("other_domains_truncated")\n', ""),
    "health_unfinished_unreported": ("service", '    if not value["finished"]:\n        reasons.add("stream_unfinished")\n', ""),
    "health_pending_unreported": (
        "service", '    if any(item == "pending" for kept in platform.values() for item in kept.values()):\n'
        '        reasons.add("values_pending")\n', ""),
    "health_failed_domain_unreported": (
        "service", '    if any(status == "failed" for status in statuses.values()):\n        reasons.add("domain_failed")\n', ""),
    "health_invalid_value_kept": (
        "service", "            if item is INVALID:\n                invalid.append(f\"{domain}.{key}\")\n            else:\n"
        "                kept[key] = item\n", "            kept[key] = item\n"),
    "health_drift_unreported": ("service", '    if invalid:\n        reasons.add("field_drift")\n    other = list(value["other"])\n',
                                '    other = list(value["other"])\n'),
    "health_invalid_domain_unnamed": (
        "service", '    invalid.extend(domain for domain, status in statuses.items() if status == "invalid")\n', ""),
    "health_malformed_domains_unmapped": (
        "service", '    reasons = {"malformed_domains" if reason == "malformed_rows" else reason for reason in health.partial}\n',
        "    reasons = set(health.partial)\n"),
    "health_uncleaned": ("service", "    platform = _Cleaner(known_secrets)(platform, dict, tally)\n", ""),
    "health_budget_unchecked": (
        "service", '        "domain_status": statuses,\n        "invalid_fields": sorted(invalid),\n    }\n'
        '    if len(_compact(reply)) > budget:\n        raise c.refusal("sources_unavailable")\n',
        '        "domain_status": statuses,\n        "invalid_fields": sorted(invalid),\n    }\n'),
    "health_closed_world_annotated": (
        "tool", "    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True,\n",
        "    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,\n"),
    "health_registered_with_list_annotations": (
        "tool", "    return _registered(get_system_health, _HEALTH_ANNOTATIONS)\n", "    return _registered(get_system_health)\n"),
    # PR 6: the core_config and repair_issues rows (Q-A, additive).
    "overview_config_field_added": (
        "core_contracts", '    "core_config": MappingProxyType({"version": STR, "location_name": STR, "time_zone": STR,\n',
        '    "core_config": MappingProxyType({"latitude": STR, "version": STR, "location_name": STR, "time_zone": STR,\n'),
    "overview_config_language_dropped": (
        "core_contracts", '                                     "language": STR}),\n', '                                     }),\n'),
    "overview_repair_field_added": (
        "core_contracts", '        "breaks_in_ha_version": OPTIONAL_STR, "created": STR, "issue_domain": OPTIONAL_STR,\n',
        '        "breaks_in_ha_version": OPTIONAL_STR, "created": STR, "issue_domain": OPTIONAL_STR,\n'
        '        "learn_more_url": OPTIONAL_STR,\n'),
    "overview_fixable_kind_widened": (
        "core_contracts", '"ignored": BOOL, "dismissed_version": OPTIONAL_STR, "is_fixable": OPTIONAL_BOOL,',
        '"ignored": BOOL, "dismissed_version": OPTIONAL_STR, "is_fixable": MAPPING,'),
    "overview_config_command_changed": (
        "core_contracts", 'CoreRead("core_config", "websocket", "get_config", BASIC_WEBSOCKET, False, "info")',
        'CoreRead("core_config", "websocket", "config/get", BASIC_WEBSOCKET, False, "info")'),
    "overview_repairs_command_changed": (
        "core_contracts", 'CoreRead("repair_issues", "websocket", "repairs/list_issues", BASIC_WEBSOCKET, False, "issues")',
        'CoreRead("repair_issues", "websocket", "repairs/list", BASIC_WEBSOCKET, False, "issues")'),
    "overview_repairs_shape_changed": (
        "core_contracts", 'CoreRead("repair_issues", "websocket", "repairs/list_issues", BASIC_WEBSOCKET, False, "issues")',
        'CoreRead("repair_issues", "websocket", "repairs/list_issues", BASIC_WEBSOCKET, False, "info")'),
    "overview_optional_bool_unchecked": (
        "core_reads", "    if kind == c.OPTIONAL_BOOL:\n        return value is None or type(value) is bool\n",
        "    if kind == c.OPTIONAL_BOOL:\n        return True\n"),
    "overview_repair_pair_pattern_unchecked": (
        "core_reads", "        if not all(type(part) is str and c.ROW_ID.fullmatch(part) for part in pair):\n",
        "        if not all(type(part) is str for part in pair):\n"),
    "overview_repair_duplicate_kept": (
        "core_reads", "        if pair in seen:\n", "        if False:\n"),
    "overview_repair_bound_dropped": (
        "core_reads", '    if type(issues) is not list:\n        return _unavailable(name, "invalid_response")\n'
        "    if len(issues) > c.MAX_ITEMS:\n",
        '    if type(issues) is not list:\n        return _unavailable(name, "invalid_response")\n'
        "    if False:\n"),
    "overview_repair_list_kind_unchecked": (
        "core_reads", '    issues = raw.get("issues") if type(raw) is dict else None\n    if type(issues) is not list:\n',
        '    issues = raw.get("issues") if type(raw) is dict else None\n    if issues is None:\n'),
    "overview_repairs_all_dropped_available": (
        "core_reads", '    if issues and not kept:\n        return _unavailable(name, "invalid_response")\n', ""),
    "overview_repairs_read_undeclared": (
        "core_reads", '        read = self._declared("repair_issues", "issues")\n',
        '        read = c.READS["repair_issues"]\n'),
    # PR 6: the overview contract.
    "overview_domain_cap_widened": ("contracts", "MAX_OVERVIEW_DOMAINS = 100", "MAX_OVERVIEW_DOMAINS = 101"),
    "overview_area_cap_widened": ("contracts", "MAX_OVERVIEW_AREAS = 100", "MAX_OVERVIEW_AREAS = 101"),
    "overview_repair_cap_widened": ("contracts", "MAX_REPAIRS = 50", "MAX_REPAIRS = 51"),
    "overview_update_cap_widened": ("contracts", "MAX_UPDATE_IDS = 64", "MAX_UPDATE_IDS = 65"),
    "overview_severity_widened": (
        "contracts", 'REPAIR_SEVERITIES = frozenset({"critical", "error", "warning"})',
        'REPAIR_SEVERITIES = frozenset({"critical", "error", "warning", "info"})'),
    "overview_withheld_name_dropped": (
        "contracts", '    "repairs.learn_more_url", "repairs.translation_placeholders", "system_info.base_url",\n',
        '    "repairs.translation_placeholders", "system_info.base_url",\n'),
    "overview_repair_read_dropped": (
        "contracts", '_OVERVIEW_READS = ("states", "core_config", "area_registry", "entity_registry", "device_registry",\n'
        '                   "repair_issues")',
        '_OVERVIEW_READS = ("states", "core_config", "area_registry", "entity_registry", "device_registry")'),
    "overview_requirements_narrowed": (
        "contracts", "    requirements=core.requirements_for(_OVERVIEW_READS),\n",
        '    requirements=core.requirements_for(("states",)),\n'),
    "overview_paged": (
        "contracts", '        "truncated_text",\n    }),\n    paged=False,\n)\nCONTRACTS',
        '        "truncated_text",\n    }),\n    paged=True,\n)\nCONTRACTS'),
    "overview_areas_reason_closed": (
        "contracts", '        "areas_unavailable",        # a registry was unreadable, so no area counts\n', ""),
    "overview_requirement_dropped": (
        "routes", _ROUTES["get_overview"],
        '    "get_overview": (\n        "core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",\n    ),\n'),
    # PR 6: the overview read.
    "overview_authority_error_uncaught": (
        "service", "        issues = await session.repair_issues()\n    except core.CoreReadError:\n",
        "        issues = await session.repair_issues()\n    except ZeroDivisionError:\n"),
    "overview_invalid_state_unnamed": (
        "service", '            invalid.add("states.state")\n', "            pass\n"),
    "overview_status_uncounted": (
        "service", '        elif value in ("unavailable", "unknown"):\n            stats[f"{value}_count"] += 1\n', ""),
    "overview_update_state_unchecked": (
        "service", '        elif domain == "update" and value == "on":\n', '        elif domain == "update":\n'),
    "overview_domain_order_changed": (
        "service", 'key=lambda item: (-item[1]["count"], item[0])', "key=lambda item: item[0]"),
    "overview_domains_uncapped": (
        "service", "for domain, stats in ordered[:c.MAX_OVERVIEW_DOMAINS]]", "for domain, stats in ordered]"),
    "overview_domains_truncation_unreported": (
        "service", '    if len(ordered) > c.MAX_OVERVIEW_DOMAINS:\n        reasons.add("domains_truncated")\n', ""),
    "overview_updates_unsorted": ("service", "    updates.sort()\n", ""),
    "overview_updates_truncation_unreported": (
        "service", '    if len(updates) > c.MAX_UPDATE_IDS:\n        reasons.add("updates_truncated")\n', ""),
    "overview_updates_uncapped": (
        "service", '"entity_ids": updates[:c.MAX_UPDATE_IDS],', '"entity_ids": updates,'),
    "overview_config_unavailable_unreported": (
        "service", '        reasons.add("system_info_unavailable")\n', "        pass\n"),
    "overview_invalid_version_kept": (
        "service", '            if value is INVALID:\n                invalid.add(f"core_config.{key}")\n                value = None\n',
        ""),
    "overview_location_withheld_again": (
        "service", 'for key in ("version", "location_name", "time_zone", "language"):', 'for key in ("version",):'),
    "overview_language_withheld_again": (
        "service", 'for key in ("version", "location_name", "time_zone", "language"):',
        'for key in ("version", "location_name", "time_zone"):'),
    "overview_withheld_location_listed": (
        "contracts", '"repairs.translation_placeholders", "system_info.base_url",',
        '"repairs.translation_placeholders", "system_info.language", "system_info.base_url",'),
    "overview_areas_unavailable_unreported": (
        "service", '        reasons.add("areas_unavailable")\n', "        pass\n"),
    "overview_state_reasons_dropped": (
        "service", "    reasons = _source_reasons(entity_states)\n", "    reasons = set()\n"),
    "overview_registry_reasons_dropped": (
        "service", "        for result in registries.values():\n            reasons |= _source_reasons(result)\n", ""),
    "overview_repairs_unavailable_unreported": (
        "service", '        reasons.add("repairs_unavailable")\n', "        pass\n"),
    "overview_repair_reasons_dropped": ("service", "        reasons |= _source_reasons(issues)\n", ""),
    "overview_repairs_uncapped": ("service", "        repairs = active[:c.MAX_REPAIRS]\n", "        repairs = active\n"),
    "overview_repairs_truncation_unreported": (
        "service", '        if len(active) > c.MAX_REPAIRS:\n            reasons.add("repairs_truncated")\n', ""),
    "overview_ignored_repairs_kept": (
        "service", "        if ignored:\n            dismissed += 1\n            continue\n", ""),
    "overview_invalid_ignored_kept": (
        "service", '        if ignored is INVALID:\n            invalid.add("repair_issues.ignored")\n            continue\n',
        ""),
    "overview_severity_unchecked": (
        "service", '            if value is INVALID or (field_name == "severity" and value is not None\n'
        "                                    and value not in c.REPAIR_SEVERITIES):\n",
        "            if value is INVALID:\n"),
    "overview_unreturned_repair_named": (
        "service", "                if position < c.MAX_REPAIRS:\n", "                if True:\n"),
    "overview_device_area_invalid_unnamed": (
        "service", '                invalid.add(f"device_registry.{field_name}")\n', "                pass\n"),
    "overview_entity_area_invalid_unnamed": (
        "service", '                    invalid.add(f"entity_registry.{field_name}")\n', "                    pass\n"),
    "overview_device_area_ignored": (
        "service", "            area_id = effective_entity_area_id(entity, device_areas)\n",
        '            area_id = entity.get("area_id")\n'),
    "overview_unknown_area_not_unassigned": (
        "service", "        if area_id in counts:\n            counts[area_id] += 1\n        else:\n            unassigned += 1\n",
        "        if area_id in counts:\n            counts[area_id] += 1\n        elif area_id is None:\n"
        "            unassigned += 1\n"),
    "overview_areas_truncation_unreported": (
        "service", '            reasons.add("areas_truncated")\n            area_analysis = area_analysis[',
        "            area_analysis = area_analysis["),
    "overview_areas_uncapped": (
        "service", "            area_analysis = area_analysis[:c.MAX_OVERVIEW_AREAS]\n", ""),
    "overview_area_id_unsanitized": (
        "service", '            area_analysis.append({"area_id": clean_id, "count": count})\n',
        '            area_analysis.append({"area_id": _raw_id, "count": count})\n'),
    "overview_uncleaned": (
        "service", "    tally = _Tally()\n    clean = _Cleaner(known_secrets)\n    area_analysis = None\n",
        "    tally = _Tally()\n    clean = _Cleaner(())\n    area_analysis = None\n"),
    "overview_withheld_unlisted": (
        "service", '        "withheld": list(c.OVERVIEW_WITHHELD),\n', '        "withheld": [],\n'),
    "overview_budget_unchecked": (
        "service", '        "withheld": list(c.OVERVIEW_WITHHELD),\n        "invalid_fields": sorted(invalid),\n    }\n'
        '    if len(_compact(reply)) > budget:\n        raise c.refusal("sources_unavailable")\n',
        '        "withheld": list(c.OVERVIEW_WITHHELD),\n        "invalid_fields": sorted(invalid),\n    }\n'),
    "overview_registered_open_world": (
        "tool", "    return _registered(get_overview)\n", "    return _registered(get_overview, _HEALTH_ANNOTATIONS)\n"),
}

EQUIVALENT: dict = {
    # Every use applies the pattern with ``fullmatch`` (native_reads/
    # contracts.py ``validate_list_arguments``; core_contracts.py
    # ``scoped_payload``), which already refuses a trailing newline; the
    # ``\\Z`` is a second bound. The suites still send "a\\n" and
    # "automation\\n" and see them refused under this edit.
    "label_id_newline_admitted": (
        "contracts", 'LABEL_ID = re.compile(r"[a-z0-9_]{1,255}\\Z")',
        'LABEL_ID = re.compile(r"[a-z0-9_]{1,255}$")'),
    "category_scope_newline_admitted": (
        "core_contracts", 'CATEGORY_SCOPE = re.compile(r"[a-z_]{1,32}\\Z")',
        'CATEGORY_SCOPE = re.compile(r"[a-z_]{1,32}$")'),
    # A failed or invalid kept domain's ``platform`` entry is always empty
    # (``project_system_health`` keeps values only for an ``ok`` domain), so
    # its update is already refused as drift by the ``!= "pending"`` check;
    # the status check is a second bound.
    # ``test_an_update_for_a_failed_domain_is_drift`` still passes under
    # this edit.
    "health_update_failed_domain_applied": (
        "core_reads", '        values = platform.get(domain) if statuses.get(domain) == "ok" else None\n',
        "        values = platform.get(domain)\n"),
}

# A failing child's stderr is shown only with these lines removed.
_HIDDEN = re.compile(r"secret|token|bearer|password|https?:", re.IGNORECASE)


class _Mutant(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serves one module from mutated source text; writes no bytecode."""

    def __init__(self, key: str, source: str) -> None:
        self.fullname, path = TARGETS[key]
        self.path = str(path)
        self.source = source

    def find_spec(self, fullname, path, target=None):
        if fullname != self.fullname:
            return None
        return importlib.util.spec_from_file_location(fullname, self.path, loader=self)

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        exec(compile(self.source, self.path, "exec"), module.__dict__)


def child(name: str | None) -> int:
    """Run the suites, with ``name`` mutated; print one JSON line."""

    sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]
    sys.dont_write_bytecode = True
    finder = None
    if name is not None:
        key, original, mutated = {**MUTANTS, **EQUIVALENT}[name]
        finder = _Mutant(key, SOURCES[key].replace(original, mutated))
        sys.meta_path.insert(0, finder)
    modules = [importlib.import_module(suite) for suite in SUITES]
    if finder is not None:
        module = sys.modules[finder.fullname]
        if module.__spec__.loader is not finder:
            raise RuntimeError("mutant not loaded")
    result = unittest.TestResult()
    result.failfast = name is not None
    loader = unittest.TestLoader()
    unittest.TestSuite(loader.loadTestsFromModule(module) for module in modules).run(result)
    failing = result.failures + result.errors
    print(json.dumps({"failing": len(failing), "run": result.testsRun,
                      "first": failing[0][0].id() if failing else None}))
    return 0


def failures_for(name: str | None) -> tuple[int, int, str | None]:
    command = [sys.executable, "-I", __file__, "--child"] + ([name] if name else [])
    completed = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, timeout=1800, env=dict(os.environ),
    )
    lines = [line for line in completed.stdout.splitlines() if line.startswith('{"failing"')]
    if completed.returncode != 0 or len(lines) != 1:
        print(f"{name}: child failed (exit {completed.returncode})", file=sys.stderr)
        shown = [line for line in completed.stderr[-4000:].splitlines() if not _HIDDEN.search(line)]
        print("\n".join(shown), file=sys.stderr)
        raise SystemExit(2)
    record = json.loads(lines[0])
    return record["failing"], record["run"], record["first"]


def main() -> int:
    for name, (key, original, mutated) in {**MUTANTS, **EQUIVALENT}.items():
        if SOURCES[key].count(original) != 1 or original == mutated:
            print(f"{name}: anchor not found once", file=sys.stderr)
            return 2
    baseline, run, _ = failures_for(None)
    print(f"baseline: failing tests={baseline} of {run}")
    if baseline:
        return 2
    survivors = []
    for group, mutants in (("mutant", MUTANTS), ("equivalent", EQUIVALENT)):
        for name in mutants:
            started = time.monotonic()
            count, run, first = failures_for(name)
            killed = f"killed by {first} after {run} tests" if count else f"survived {run} tests"
            print(f"{group} {name}: {killed} ({time.monotonic() - started:.1f}s)", flush=True)
            if group == "mutant" and count == 0:
                survivors.append(name)
    print(f"mutants: {len(MUTANTS)}, equivalent: {len(EQUIVALENT)}")
    print("survivors: " + (", ".join(survivors) or "none"))
    return 1 if survivors else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        raise SystemExit(child(sys.argv[2] if len(sys.argv) > 2 else None))
    raise SystemExit(main())
