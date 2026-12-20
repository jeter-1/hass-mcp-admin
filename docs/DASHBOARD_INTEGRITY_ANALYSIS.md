# Dashboard integrity analysis — implementation checkpoint

`dashboard_integrity_analysis(url_path: str, limit: int = 25, cursor: str = "")`
inspects one exact dashboard's literal entity references and potential configured
controls. It never calls those controls, evaluates templates, renders a browser,
repairs a dashboard, or certifies that an entity can be deleted.

This local implementation registers the public tool and its central provider
capability, Engineering-native route and read-only analytical policy. The approved
seven-file scope extension completes those policy entries and reconciles five
legacy catalog-name tests while preserving their historical descriptor/hash and
safety assertions. The policy permits no writes or fallback.

The reviewed implementation at `2791151b27424f686bc16c59f521ce5301517727`
has an owner-reported independent delta-review PASS. Exact frontend execution
passed six suites / 51 tests. Its retained Full/Evidence passed 14/15 steps, with
only unchanged beta.14 metadata failing. Local Docker socket permission denied
actual disposable execution; preparation alone did not close that gate. Those
historical receipts remain in `.artifacts/dashboard-analysis/external-gates-006/`
in the Dashboard worktree.

The owner subsequently approved integration with the reviewed F3 corrections,
beta.15 metadata and the required disposable CI lane. The current release contract
is [beta.15 acceptance](V2_4_0_BETA15_ACCEPTANCE.md). Bind combined validation and
assembled acceptance to its final candidate/CI receipts; the older source review
and frontend result do not assert container execution or installed acceptance.

## Evidence collection and authority

The first request performs three logical evidence reads: one admitted upstream
`ha_config_get_dashboard` call with the exact path, `force_reload=true`,
`list_only=false` and `include_screenshot=false`; native `GET /api/states`; and
native WebSocket `config/entity_registry/list`. Initialization, bounded catalog
discovery, authentication and MCP session cleanup are additional wire exchanges.
Native authentication requests and received text frames have separate bounded
counters; the request counter retains its HTTP/upgrade-attempt meaning.
No other Home Assistant command, retry, redirect, provider refresh or fallback
is reachable from this path. Existing provider entry points retain their behavior.

The new path requires the conjunction of `core.dashboard_configuration_read`,
`core.basic_rest_read`, `core.non_device_registry_read`, and existing upstream
admission. Current Core leases and upstream identity are checked at dispatch,
return, projection, snapshot commit and page export. A missing, retired or
changed authority refuses the request. A hash, path, identity or access
contradiction never becomes a successful partial report.

Native inventory failure can retain useful static findings and valid positive
evidence from the other inventory. Absence requires complete, successful states
and registry inventories without contradictory identities. Categories are
`present`, `unavailable`, `state_unknown`, `registry_only`, `registry_disabled`,
`absent_from_observed_inventories`, and `unassessed`. Absence means absent from
those observations, not globally deleted. Duplicate/malformed/sanitized identities
prevent authoritative absence; state values and registry names are discarded.
An unusable inventory reports an unknown omitted count as null, not a fabricated zero.

## Rule profile and output

The rule profile is frontend 20261028.4 at
`a67b691a451e0b3fc469679b07158f963a61842c` (HAMCP-444). Built-in defaults apply
to the Core releases in `FRONTEND_BY_CORE` in `dashboard_analysis/rules.py`: Core
2026.11.0, which pins frontend 20261028.4, and Core 2026.11.3, which pins frontend
20261028.8 at `1ea5f1ab4f487eee3e4042099d3bc8806e0c68fa`. The 20261028.8 source was
compared with 20261028.4 and needs no rule change. The rules were first traced through
frontend 20260826.7 at `380e9b5a81ada29a1d187b4123c54fb3d6fbcc89` (Core 2026.9.4);
that complete reference's 3,614 regular files were verified against SHA-256 and
Git blob identities.

A newer Core that is not listed (for example 2026.12.0) uses the frontend of the
newest listed release at or below it (HAMCP-603, owner decision O9 F). Its
frontend build was not itself reviewed, so the choice is a disclosed fallback:
`frontend_commit` reports the commit that was used, and the release number must be
a plain `YYYY.M.P` release (no leading zeros, no suffix). The report header states
the basis in two further keys: `frontend_profile_basis` is `exact` (the Core is
listed), `newest_reviewed_at_or_below` (the fallback above) or `none_reviewed`
(no reviewed frontend applies), and `frontend_profile_core` names the listed Core
whose frontend was used, or is null when the basis is `none_reviewed`. A Core older than every
listed release, or a version that is not a plain release number, gets no
fallback: it reports the profile commit with `default_rules_applicable` false,
keeps literal observations, and reports `source_gate_pending` wherever a control
exists only by default, because a default that the reviewed source does not
cover could name a control the running frontend does not create, or miss one it
does. The 20261028.4
profile also reports these gaps: a `state` or `numeric_state` condition with a
Core-form `entity_id` (the source prefers it over `entity`) and nested section
`sections` are `unsupported_component`; a condition whose `enabled` is not
`true` is `dynamic_value`, because the source skips `enabled: false` and leaves
other values to Core.
`docs/evidence/dashboard-analysis-source-review.json` records file/line bindings,
relevant upstream tests inspected, and explicit execution limitations. Source
inspection and original synthetic tests are not upstream TypeScript execution.

The closed walker follows views, sections, supported stack/grid/conditional
containers, button/tile cards, supported Entities rows, literal action targets,
and supported condition entity selectors. It preserves original array indices
and never recursively searches arbitrary strings, payloads or cards nested inside
custom cards.
Conditional visibility does not suppress configured descendants. Unsupported
components, strategies, badges, features, dynamic selectors and unreviewed
semantics produce gaps while supported siblings remain visible.

Custom (`custom:`) cards are read only in part (HAMCP-430/483). The walker reads
a custom card's `entity`, its `entity_id` (string or list) and its `entities`
list (strings or `entity` keys) as `custom_card_entity` references, and its
explicit `tap_action`, `hold_action` and `double_tap_action` as
`custom_card_action` controls, with the service and literal `target.entity_id`
or `data.entity_id` targets. No default action is inferred. The card's
`visibility` conditions are walked and its references are conditional, because
the pinned frontend's `hui-card` wraps custom cards too and reads
`config.visibility`. The reviewed shapes are pinned: for lovelace-mushroom
v5.4.0, actions on a `custom:mushroom-*` card other than the chips card target
its own entity, only the template card adds `icon_*` actions, and each chip of
the chips card is read the same way, except that a conditional chip is a
conditional gap; these shapes apply only when the bounded type names the card; for apexcharts-card v3.2.0,
`series[].entity` is read, and a series without `entity` is a gap. Everything
else on a custom card, nested cards included, stays a `custom_card_unparsed`
gap carrying a bounded `card_type` (`custom:<slug>` or `other`), so references
coverage remains `partial`. `docs/evidence/dashboard-analysis-source-review.json`
key `hamcp430_custom_card_sources` records the pinned commits and lines.

Core keeps no saved document for the auto-generated default dashboard
(`lovelace`) until it is edited. In that state the analysis is complete with no
cards and no items, and the header carries a fixed `saved_configuration` note
instead of configuration hashes. Any other dashboard that Core reports as not
found, and the default dashboard on any other failure, keeps its refusal.

Button/tile defaults, distinct tile icon slots, six helper widgets, display row
overrides, header-toggle membership and call-service rows follow the pinned
source. Explicit `none` overrides its action slot; it does not disable a separate
inline helper widget. `perform-action` is an action name, not a supported row-type
alias in this frontend. Both `data.entity_id` and `target.entity_id` can be literal
references, but their downstream merge is not certified. Header group membership
is conditional. Potential controls are not current service eligibility, physical
scope or authorization. Confirmation is only absent/present/unresolved;
`more-info` may expose controls, and Assist/custom events have unresolved scope.
Cores older than every listed release, and versions that are not plain `YYYY.M.P`
releases, retain literal observations and mark defaults unsupported;
`default_rules_applicable` states the rule profile's applicability.

The deterministic item stream contains entity references, controls and coverage
gaps. IDs bind the model, source configuration fingerprint, safe original pointer,
kind and rule/slot (plus reason for gaps), independently of changing inventory
availability. Inferred defaults use their real card/row pointer. Only unchanged
literal entity references assert `source_projection_exact`; controls and gaps
are derived projections. Reference
occurrences and unique identifiers are counted separately. Processing truncation
marks counts as lower bounds; pagination alone does not. Independent reference,
availability and control coverage cannot be globally complete while a branch or
source remains unassessed.

Each page repeats compact source identities, collection interval, counters,
failures, sanitized projection hash, and the original dashboard reader's two
verified hashes. A source hash does not certify a sanitized field. Collection
is non-atomic and makes no assertion that the dashboard stayed unchanged later.

## Limits, privacy and lifecycle

The process-owned service admits one analysis or continuation at a time with
immediate `capacity_busy`, keeps at most two live snapshots without evicting them,
and expires snapshots after five minutes. Only allowlisted projected bytes are
frozen, up to 512 KiB each. Private ephemeral HMAC cursors bind caller, path,
snapshot and offset. Continuations revalidate in-memory authority and perform
zero provider reads. Pages reconstruct the same frozen report despite changing
the requested limit. The final envelope is at most the configured response limit
or 32 KiB, whichever is smaller; successful pages never use lossy response fitting.

Collection is bounded to 30 seconds and each evidence read to 10 seconds or the
remaining collection budget. Dashboard payloads are at most 2 MiB, each native
inventory 16 MiB, aggregate wire evidence 36 MiB, and auth messages 64 KiB. Stricter
existing limits still apply. Catalog discovery is capped at 20 pages and 500
descriptors. JSON bytes and lexical depth are checked before decoding, duplicate
keys and nonfinite values refuse, and inventories have 10,000-entry / depth-16 /
100,000-node ceilings. HAMCP-307: an inventory read (the entity registry and
`GET /api/states`) is also refused before decoding above 1,000,000 lexical
elements, and its decoder keeps only `entity_id` plus `disabled_by` or `state`
from each row and the envelope keys around it. The 100,000-node ceiling counts
those retained keys and values, so a full 10,000-entry inventory fits; dropped
values are still checked for duplicate keys, nonfinite numbers and depth. An
envelope object that itself carries `entity_id` loses its other keys and fails
closed. Scanning stops at 10,000 examined nodes, depth 32, 512 unique
references or 1,024 retained items; pointers/IDs are bounded to 256 characters.

Pure admission, decoding, hashes, projections, scanning, fitting and serialization
run in finite owned workers. Network/session tasks and authority callbacks remain
on the owning event loop. Cancellation drains detached work before capacity is
released, including continuation pages and final envelope serialization. A
failed/cancelled first export discards its unpublished snapshot. Tests measure the assembled admission/
read/hash/scan/export path with natural GC, loop-thread CPU, wall gaps and a
controlled contention run. The tests use a fresh child to isolate suite heap
history, without disabling GC. Each heartbeat gap is bounded by a fixed allowance
(250 ms wall, 100 ms loop-thread CPU) plus a capped baseline measured in the same
child: the idle unstalled gap measured just before the window for the wall gap,
and the loop thread's natural major-collection CPU in that same gap for the CPU
gap (HAMCP-219, `tests/support/loop_gap.py`). The heartbeat reads no `/proc` or
other file on the loop thread. Every bound stays at or below 350 ms,
so a 400 ms loop stall is still rejected on any runner.

No raw configuration, helper value, action payload, URL, confirmation text,
user/registry names, template body or provider message is exported. Audit retains
only rule/tool identity, validated numeric limit, cursor presence, fixed outcome,
counts, provider attribution and an opaque report fingerprint. It omits raw path,
cursor, argument values and unknown keys, including on invalid requests. Errors
use fixed codes; only capacity/timeout/source-unavailable failures may be retryable.
A context-local filter suppresses SDK/HTTP diagnostics for this analyzer even
if DEBUG is explicitly enabled; concurrent ordinary logs and existing logger
settings are preserved.
The server itself never retries.

## Preservation, validation and recovery

The 57 existing native descriptors and 25 admitted delegated descriptors are
captured by executing exact checkpoint `c82b56d9e78db16aa7020b81e5a0d103567524d1`
with the locked SDK and existing synthetic provider fixtures. The two fixtures in
`tests/fixtures/dashboard_analysis/` record provenance. Tests compare complete
descriptors, not just counts. The only intended catalog addition is this analyzer.

Reviewed maintenance `7bfea9f66d6b949d192c86ebba814bf802bb99c3` remains integrated.
Its four exclusively owned files are unchanged; the transferred shared baseline
test changes only the registered native count from 57 to 58. Its retry/failure
attribution and refusal assertions are preserved. Earlier checkpoint evidence is
immutable; current command/results and limitations are saved in the assigned
RESULT and a separate `completion-003` artifact directory. The earlier
`completion-002` report and evidence remain preserved at their original revision.

Recovery is a reviewed reversal of dashboard changes while preserving maintenance.
There is no live rollback because this task changed no live system. Stable v1,
versions, dependencies, workflows, signed profiles/journals, generic clients and
other analyses are outside scope and remain unchanged.
