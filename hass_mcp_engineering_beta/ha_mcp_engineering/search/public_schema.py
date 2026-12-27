"""The public ``ha_search`` input schema and the fingerprint that pins it.

The schema was first published for ha-mcp 9.2.0's ``ha_search`` and is kept
unchanged, so a client sees the same tool. ``tools/search.py`` adds one
sentence to it and pins the result.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

HA_SEARCH_SCHEMA: dict[str, Any] = {'additionalProperties': False,
 'properties': {'area_filter': {'anyOf': [{'type': 'string'}, {'type': 'null'}],
                                'default': None,
                                'description': 'Narrow entity-registry results to an '
                                               'area (id, name, or alias), an exact '
                                               'floor (id, name, or alias), or an '
                                               'unambiguous close-spelling floor '
                                               'match; a floor match expands to all '
                                               'areas on that floor. Does not affect '
                                               'configuration search.'},
                'config_time_budget': {'anyOf': [{'maximum': 300,
                                                  'minimum': 0.001,
                                                  'type': 'number'},
                                                 {'type': 'null'}],
                                       'default': None,
                                       'description': 'Per-call override for the '
                                                      'per-id config-fetch wall-clock '
                                                      'budget (seconds). Replaces the '
                                                      'per-type '
                                                      'HAMCP_*_CONFIG_TIME_BUDGET '
                                                      'defaults for the automation, '
                                                      'script, AND scene branches. Use '
                                                      'when a `partial: True` response '
                                                      'names time-budget skipping. '
                                                      'Stateless per-call: one caller '
                                                      "raising the budget doesn't "
                                                      'affect others. None = use the '
                                                      'per-type env defaults.'},
                'domain_filter': {'anyOf': [{'type': 'string'}, {'type': 'null'}],
                                  'default': None,
                                  'description': 'Narrow entity-registry results to a '
                                                 "single domain (e.g. 'light', "
                                                 "'sensor'). Does not affect "
                                                 'configuration search.'},
                'exact_match': {'default': True,
                                'description': 'Exact substring matching (default). '
                                               'Set False for fuzzy matching when the '
                                               'query may have typos.',
                                'type': 'boolean'},
                'fields': {'anyOf': [{'type': 'string'},
                                     {'items': {'type': 'string'}, 'type': 'array'},
                                     {'type': 'null'}],
                           'default': None,
                           'description': 'Project the response to the named top-level '
                                          'keys (e.g. ["entities", "automations"]); '
                                          'None = full response. Diagnostic / '
                                          'pagination keys are always retained so '
                                          'projection cannot hide partial / error '
                                          'state. Distinct from `result_fields` (which '
                                          "projects each entity record's keys). "
                                          'Available keys: success, query, entities, '
                                          'automations, scripts, scenes, helpers, '
                                          'dashboards, search_types, search_type, '
                                          'entity_total_matches, config_total_matches, '
                                          'count, offset, limit, has_more, '
                                          'next_offset, entity_has_more, '
                                          'entity_next_offset, config_has_more, '
                                          'config_next_offset, by_domain, '
                                          'state_filter_note, area_names, '
                                          'domain_filter, area_filter, message, '
                                          'warnings, errors, partial, partial_reason.'},
                'group_by_domain': {'default': False,
                                    'description': 'Group entity-registry results by '
                                                   'domain (entity-side only). Adds a '
                                                   '`by_domain` map to the response.',
                                    'type': 'boolean'},
                'include_config': {'default': False,
                                   'description': 'Include full configuration bodies '
                                                  'in body-search results. Default: '
                                                  'False (summary only).',
                                   'type': 'boolean'},
                'include_hidden': {'default': True,
                                   'description': 'Include hidden entities in registry '
                                                  'results (with a score penalty so '
                                                  'they sort below visible matches). '
                                                  'Set False to exclude entirely.',
                                   'type': 'boolean'},
                'limit': {'default': 10,
                          'description': 'Maximum results per surface (entities, '
                                         'configs). Default: 10.',
                          'minimum': 1,
                          'type': 'integer'},
                'offset': {'default': 0,
                           'description': 'Number of results to skip for pagination.',
                           'minimum': 0,
                           'type': 'integer'},
                'per_domain_limit': {'anyOf': [{'type': 'integer'}, {'type': 'null'}],
                                     'default': None,
                                     'description': 'When `group_by_domain=True`, cap '
                                                    'entity-registry results per '
                                                    'domain to this number. Ignored '
                                                    'otherwise.'},
                'query': {'anyOf': [{'type': 'string'}, {'type': 'null'}],
                          'default': None,
                          'description': 'What to search for (entity name fragment, '
                                         'free-text config term, entity_id). Searches '
                                         'BOTH the entity registry (entity_ids, '
                                         'friendly names, areas) AND configuration '
                                         'bodies (automation triggers/actions, script '
                                         'sequences, scene contents, helper bodies, '
                                         'dashboard cards) in one call. Use this for '
                                         'any find-something-in-HA question — entity '
                                         'OR config. Pass the exact entity_id, not a '
                                         'name fragment, when checking what a rename '
                                         'or delete would break: that form reports '
                                         'automations, scripts and scenes referencing '
                                         'it even when their configuration could not '
                                         'be read. Omit `query` to enumerate by '
                                         '`domain_filter`, `area_filter`, and/or '
                                         '`state_filter` alone (registry-listing '
                                         'mode); configuration-body search is skipped '
                                         'in that mode because there is no term to '
                                         'match against.'},
                'result_fields': {'anyOf': [{'type': 'string'},
                                            {'items': {'type': 'string'},
                                             'type': 'array'},
                                            {'type': 'null'}],
                                  'default': None,
                                  'description': 'Project each entity-registry record '
                                                 'to only the specified keys (e.g. '
                                                 '["entity_id", "state"]). None = full '
                                                 'records. Base keys: entity_id, '
                                                 'friendly_name, domain, state, score, '
                                                 'match_type. Opt-in '
                                                 'enrichment/membership keys (computed '
                                                 'on request): area, floor, labels, '
                                                 'aliases, is_group, '
                                                 'member_entity_ids. Membership is '
                                                 'recognized only when HA explicitly '
                                                 'exposes a valid group_entities or '
                                                 'legacy entity_id collection; member '
                                                 'IDs are sorted, direct (not '
                                                 'recursively expanded), and omitted '
                                                 'if visibility/include_hidden '
                                                 'excludes a member. is_group remains '
                                                 'true when member IDs are withheld; '
                                                 'requesting member_entity_ids also '
                                                 'retains is_group. An unknown key is '
                                                 'rejected.'},
                'search_types': {'anyOf': [{'type': 'string'},
                                           {'items': {'type': 'string'},
                                            'type': 'array'},
                                           {'type': 'null'}],
                                 'default': None,
                                 'description': 'Configuration types to include in '
                                                "body search: 'automation', 'script', "
                                                "'scene', 'helper', 'dashboard'. "
                                                'Default = '
                                                'automation+script+scene+helper. Pass '
                                                'as list or JSON-array string.'},
                'state_filter': {'anyOf': [{'type': 'string'}, {'type': 'null'}],
                                 'default': None,
                                 'description': 'Filter entity-registry results to a '
                                                'specific state (e.g. "on", "off", '
                                                '"unavailable"). Case-insensitive. Can '
                                                'be used standalone (no '
                                                'query/domain/area) to enumerate every '
                                                'entity in that state; '
                                                'entity_total_matches reflects the '
                                                'filtered count.'}},
 'type': 'object'}


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def schema_fingerprint(schema: Any) -> str:
    return hashlib.sha256(canonical_json(schema)).hexdigest()
