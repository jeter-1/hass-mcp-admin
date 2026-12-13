# HAMCP-690: retire the held read canary and the held `ha_get_operation_status` path (release 2.17.0)

Scope J10 (D77): retire `run_held_read_canary` and the gateway's held-dispatch
path. The canary was the only Engineering dispatcher of
`ha_get_operation_status`, so that read retires with it. This is a removal;
it adds no tool, route, write, fallback or provider.

## What changes at runtime

- `tools/canary.py` is deleted and `tools/registry.py` no longer registers
  `run_held_read_canary`. Its capability row (`capabilities.py`), tool-capability
  policy and `HELD_READ_CANARY` provider capability (`providers/routing.py`,
  `providers/models.py`), audit branch (`routing.py`) and `held_read_canary`
  gateway consumer (`observability.py`) are removed.
- `upstream_read_gateway.py` loses the held-dispatch path (about 1,100 lines).
- `ha_core_readmission/routes.py`: `ha_get_operation_status` joins
  `RETIRED_DELEGATED_READ_TOOLS` (12 retired reads) and its
  `DELEGATED_CORE_REQUIREMENTS` row is removed (19 rows). The canary leaves
  `CORE_INDEPENDENT_STATIC_TOOLS` (25 entries).
- Health: `held_tools`, `live_canary_required_tools`, `held_read_count` and
  `blocked_classification_counts["held_for_canary"]` are all filtered the same
  way, through `_held_tool_names` (`upstream_read_gateway.py:202`), so the
  retired read is not advertised as held (architect Q2 (ii)). The bucket is
  dropped when no held tool remains.

Not changed (J10): `upstream_tool_policy_9_2_0.json`,
`upstream_release_registry.json`, `upstream_compatibility_families.json`,
`upstream_tool_policy.py`, `signed_registry/models.py`. The signed 9.2.0 policy
still classifies `ha_get_operation_status` `held_for_canary`;
`tests/test_hamcp690_held_canary_retired.py` pins that.

## HTTP refusal

With the production Core runtime installed, an HTTP call to
`run_held_read_canary`, `ha_get_operation_status` or
`ha_mcp__ha_get_operation_status` is refused as `CoreRequirementUnmapped`
(`error_code` `unsupported_operation`, `isError` true). No Core authority is
acquired, the MCP application is not called, and no provider, upstream or Home
Assistant request is made. The MCP server itself reports `run_held_read_canary`
as an unknown tool. Both are pinned in `tests/test_hamcp690_held_canary_retired.py`.

## Counts (D18)

Count pins move in this PR (-1), per D18. Static Engineering tools 116 -> 115;
native capabilities 91 -> 90; the 9.2.0 stock public catalog 133 -> 132; Core
rows 20 -> 19; Core-independent static tools 26 -> 25. The read coverage matrix
drops the canary and the retired read: `tool_catalog` 219 -> 218,
`provider_registry` 306 -> 304.

`provider_matrix` `_rendered_chars`, by two methods (budget 56,000). The size
stays the same or shrinks by either method.

- Live-shaped reply: `_rendered_chars` of the data of the
  `list_capabilities(detail_section="provider_matrix")` reply, called inside the
  `_LiveShapedCatalog` fixture of
  `tests/test_hamcp247_list_capabilities_bounded.py` (63 rows, `included`
  `full`). 55,994 at base `1732732e`; 55,862 at the release tip `fa90ff9c`;
  55,862 after the merge at `6f3d085d` and on this branch's head.
- Static view: `_rendered_chars(build_capability_view(detail_section="provider_matrix"))`
  called directly, with `HAMCP_BUILD_SHA` unset. 55,967 at `1732732e`; 55,835
  at `fa90ff9c` and on this branch's head.

The 27-character gap comes from the method, not the revision. The fixture
publishes its synthetic ha-mcp 9.2.0 catalog, so the view it measures carries
the dynamic upstream and upstream read gateway counts, a larger
`registered_count` and one more category value. A bare static call has none of
these. The same static call made inside the fixture also gives 55,862.

## Guard mutants

Each mutant was applied to the committed head, `tests.test_hamcp690_held_canary_retired`
was run, and the file was restored from Git (clean afterwards).

| Mutant | Site | Result |
|---|---|---|
| M1 `ha_get_operation_status` removed from `RETIRED_DELEGATED_READ_TOOLS` | `routes.py:279` | killed (4 tests) |
| M2 its Core requirement row restored | `routes.py` `DELEGATED_CORE_REQUIREMENTS` | killed |
| M3 held list not filtered by retired reads | `upstream_read_gateway.py:214` | killed (2 tests) |
| M4 empty `held_for_canary` bucket kept, configure-time snapshot | `upstream_read_gateway.py:1466` | killed |
| M5 empty `held_for_canary` bucket kept, discovery-generation snapshot | `upstream_read_gateway.py:2560` | killed |

Rerun at the merged head `6f3d085d` in a fresh clone, after a passing baseline:
all five killed. The sites there are `routes.py:282` (M1), `routes.py:316` (M2),
and `upstream_read_gateway.py:214`, `:1481` and `:2575` (M3 to M5).

## Validation

Tier: focused tests plus Fast and CI (release sub-PR exception, AGENTS.md).
The whole suite was not run.

- Focused run: 115 modules touching the canary, the held path, counts or the
  matrix. The first pass left 14 modules failing. All were count pins, the matrix
  row, retargeted tests, or (for `test_codex_workflow`) the local pwsh ICU
  environment. After the corrections, all 16 rerun modules pass.
- Fast (`-Tier Fast` with the nine J10 runtime paths declared through `-AuthorizedProtectedPath`): passed, 136 tests, on the pre-merge head; the run on the final head is in the PR body.

## Not checked

- `scripts/exact_image_read_gateway_acceptance.py:796` (`missing_operation`)
  applies only to ha-mcp 7.14.x images; it was not exercised.
- No live Home Assistant, deployed endpoint, or image was used.

## Promotion manifest and capture

`promotion/promotion_regression_manifest.yaml` drops register item 19, the
`held-read-top-level-not-found-taxonomy` and `held-read-remains-held` sentinels,
and their `held_read_canary_not_found` observation, because the canary can no
longer be called; a comment records the supersession. The Beta 39 capture
(`tests/fixtures/promotion_regression/capture_beta39_current_state.json`) is a
hand-authored synthetic fixture (`promotion/README.md`), not exact-writer
output. It loses the same observation, and its `manifest_digest` changes to the
new manifest's `canonical_manifest_digest`, which
`tests/test_promotion_regression_manifest.py` pins. No other field changes. The
held-read taxonomy fixture `tests/fixtures/held_read_canary/resource_not_found_taxonomy.json`
is deleted with the canary tests.

## Rollback

Revert the PR. No persisted format changes.
