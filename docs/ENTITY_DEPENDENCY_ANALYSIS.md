# Entity dependency analysis

Beta 7 adds the read-only, engineering-native `entity_dependency_analysis` tool. It
answers “what inspected Home Assistant configuration depends on this entity?” without
returning full configuration documents.

## Input contract

```text
entity_id: string (required)
detail_level: summary | standard | evidence = summary
include_indirect: boolean = false
max_depth: integer 1..3 = 2
source_types: array[automation|blueprint|script|scene|group|template|dashboard] = []
limit: integer 1..100 = 50
cursor: opaque string = ""
refresh_index: boolean = false
```

Empty `source_types` means every configured source. A syntactically valid missing
entity is analyzed normally because stale references may remain.

## Current provider coverage

| Source | Current source status | Provider and behavior |
| --- | --- | --- |
| Automations | complete or partial per scan | Direct HA automation configuration API with bounded concurrency |
| Blueprint inputs | complete when automation input is readable | Direct automation configuration evidence |
| Blueprint role resolution | complete or partial | Read-only blueprint mount, safe paths, YAML `!input` resolution |
| Entity current state | transitional direct | Exact entity state requires direct HA REST; no fallback or Standard MCP claim |
| Entity registry | transitional direct | HA WebSocket entity registry |
| Scripts (introduced in 2.4.0-beta.1; loaded source HAMCP-212) | partial or unavailable | Loaded configuration via fixed read-only `script/config`/`search/related` on the shared HAMCP-209 batch; Core's stored script configuration, read natively, for counted fallbacks; exact registry identity |
| Scenes and groups (HAMCP-227) | complete or partial | Loaded membership from the `entity_id` attribute of the states already read; no extra request; `direct_ha_api` |
| Dashboards (HAMCP-227) | complete, partial or unavailable | Reviewed `list_dashboards` and analysis read path plus the dashboard walker; `upstream_dashboard`; no fallback |
| Template source (HAMCP-264) | complete, partial or unavailable | `template:` as Core loads it (`configuration.yaml`, in-mount includes, packages and labeled `template <label>:` keys; HAMCP-749), through the `dependency_index` YAML reader purpose (`mounted_configuration`); UI template helpers built from their stored config-entry options when the stored-options reader is wired (HAMCP-580), never through an options flow; otherwise counted |
| YAML scripts (HAMCP-264) | complete, partial or unavailable | `script:` as Core loads it (`configuration.yaml`, `scripts.yaml` and other in-mount includes, packages and labeled `script <label>:` keys; HAMCP-749), same reader; merged into the script row, where a loaded-script analysis of the same script wins (HAMCP-802/806, below) |
| Static YAML/packages/custom integrations | outside coverage | No arbitrary filesystem or `.storage` scan |

Direct inventory and automation evidence is labeled `direct_ha_api`. Script
configuration read from Core's loaded configuration (HAMCP-212) is labeled
`direct_ha_api`, and so is a script read from Core's stored configuration; the
coverage policy metadata says which source was used. Each script's path evidence
names its own source; a mixed build's coverage provider joins both. No second
connector or client-selected provider is required.

### Script diagnostics — introduced in 2.4.0-beta.1

The approved increment uses the union of state and entity-registry observations,
including disabled registry-only scripts. `source_id` is the registry's canonical
storage key; `source_entity_id` is the current (possibly renamed) entity ID. The
returned configuration key must independently match that mapping. Contradictory,
missing, sanitized or unsafe identities are withheld; prefix stripping is not
identity proof. Configuration is retrieved only through the existing admitted
reader and its same-session catalog, Core and upstream authority checks.

Known readable scripts can yield exact findings while overall script coverage
remains partial. State/registry discovery cannot enumerate all stored or
package-defined scripts. Empty discovery and
zero matches do not establish global absence. Provider errors, truncation,
sanitization and unreadable neighbors remain explicit gaps. Failure counts include
source-level gap events and per-document failures, not unique failed script counts.

HAMCP-802/806: the script row states what the YAML reader read through the
YAML row's own scope or unavailable line; no fixed line restates it. A partial
script envelope maps to closed source-level keys
(`script_include_not_followed`, `script_value_truncated`,
`script_yaml_package_merge_conflict`, `script_yaml_path_through_list`,
`script_yaml_section_not_mergeable`, `script_yaml_redacted_fields`,
`script_yaml_file_not_read`, `script_yaml_read_partial_other`) with the warning
that `script_yaml_*` gaps are source-level, not attributed to any script. A
dynamic (template) reference is counted once per location: a script the
loaded analysis already covered is not counted again from YAML, and the row
warns "N dynamic reference(s) at N location(s), K distinct template(s)", where
K is the number of distinct bounded-excerpt digests (an upper bound; no
template text is kept). A missing script envelope keeps its
`script_read_<cause>` key. A withheld or unread YAML row lends no provider,
count or summary. Known limit: a script whose loaded and YAML copies have the
same location count borrows the YAML digests, so an edit that changed only
template text can understate K. Configuration integrity's script row adds
"items_examined counts references (exact N, dynamic M) from D script
document(s)".

The phase admits at most 1,000 candidates, at most eight concurrent reads (also
limited by configured dependency concurrency), and 60 seconds within the existing
300-second build deadline. Configuration retains the existing response
limit. Script findings and dynamic references have separate 10,000/1,000 bounds;
overflow belongs to scripts. An inventory limit discloses that the exact omitted
identity count is unknown. Requests and cumulative read timing appear under
`delegated_script_configuration` in the scan profile; the key keeps its name
and counts stored script read attempts, not all internal transport requests.

#### Loaded script configuration — HAMCP-212

Owner decisions D3/D4 apply to scripts: Engineering reads Core's loaded script
configuration through the API with bounded requests and never reads a
configuration file. Each available, identity-verified script candidate adds two
fixed read-only commands to the single HAMCP-209 loaded-config batch connection
(`loaded_config_batch`, at most 16 in flight): `script/config` and
`search/related` with `item_type: script`. A plain loaded script needs no
stored read. The stored read, made natively, remains for these counted reasons,
reported in `script_stored_config_fallback_reasons` and the coverage policy:

| Reason | Cause | Partial |
| --- | --- | --- |
| `blueprint_instance` | Core reports a script blueprint; loaded config is the substituted body, so the stored `use_blueprint` input form is analyzed | no |
| `blueprint_reference_nested` | Core's recursive search reports a blueprint through a targeted script | no |
| `loaded_entity_unavailable` | The script is unavailable (Core's `UnavailableScriptEntity`) or registry-only | no |
| `loaded_config_unreadable` | A per-command error, malformed config or malformed search result | yes |
| `loaded_source_unavailable` | The whole batch failed (it also covers automations) | yes |
| `loaded_source_unsupported` | The WebSocket client has no batch support; the pre-HAMCP-212 path | no |
| `pending_write_reload` | A governed write is journaled and Core's loaded config does not yet match stored | no |

A failed loaded read is reported as partial (`loaded_config_unavailable: N`) even
when the stored read succeeds. A package script that has no stored entry is
analyzed from loaded configuration. A governed script write is journaled before
dispatch; a journaled script that is written but not loaded is disclosed as
`pending_write_unreconciled`. Health `last_build_profile` reports
`script_config_source`, `script_config_source_counts`,
`script_stored_config_fallback_reasons`, `script_loaded_config_unavailable`,
`script_pending_write_journal` and `loaded_script_command_count`. See
`docs/HAMCP_212_LOADED_SCRIPT_CONFIG_DESIGN.md`.

Only `entity_dependency_analysis` consumes this diagnostic partition. Automation,
blueprint, helper consequence/lock, impact, integrity, incident and handoff evidence
retain their existing shared snapshot and coverage. Scripts cannot consume their
selector budget or alter the helper risk model. Script-aware query fingerprints
and cursors include the diagnostic evidence identity. Cached evidence retains its
origin and is withheld when its admitted provider authority retires; its cursor is
then stale. A provider becoming available later requires a normal later rebuild,
not an automatic refresh loop. Source TTL still bounds configuration freshness.

Extraction is parse-only. Blueprint inputs remain inspectable but blueprint bodies
are not expanded. The subsequent approved [script-call increment](SCRIPT_CALL_DEPENDENCIES.md)
adds literal invocation edges and bounded transitive paths in this diagnostic
partition, using registry storage-key mappings rather than treating service names
as generic entity references. No script is run by analysis. The original
beta.1 acceptance (`V2_4_0_BETA1_ACCEPTANCE.md`, deleted by HAMCP-437) remains historical; the new contract
defines additional source/disposable and separately authorized installed checks.

### Scene, group and dashboard diagnostics — HAMCP-227 (2.4.1-beta.55)

These references live in `GlobalSourceDiagnostics`, a second diagnostic
partition. Like the script partition, it is outside the helper obligation
ledger, the snapshot findings and the snapshot fingerprint: governance
cannot be downgraded by it, and a dashboard edit changes no approval-bound
fingerprint. The snapshot rows for scene, group, template and dashboard keep
their fingerprinted `unavailable` state; `entity_dependency_analysis` and
`change_impact_analysis` overlay the partition rows. Since HAMCP-267,
`configuration_integrity_analysis`, `incident_correlation` and
`handoff_generation` also read the visible partition (see their documents);
they make no request of their own for it, and their cursors are bound to its
visible fingerprint. Governed plan disclosure is described by HAMCP-270 (see
the beta.55 acceptance, section 1.3).

- **Scenes and groups.** Each `scene.*` and `group.*` state's `entity_id`
  attribute is read at `$.attributes.entity_id[n]`. This is loaded
  membership, not stored configuration, and is labeled so. No request is
  made beyond the states and registry the build already reads. A source
  without a member list, a registry-only scene or stateless group helper,
  an incomplete registry, a withheld member or identity, and the bounds
  (1,000 scenes, 1,000 groups, 256 members each, 10,000 findings) are
  partial with counted reasons. Since HAMCP-807, a scene an integration
  provides (no `entity_id` attribute; exactly one registry platform, a
  domain slug other than `homeassistant`) is counted as the warning
  `scene_external_configuration: N` and is not partial; no member is
  reported for it. A registry-absent scene, or one on `homeassistant` or
  with conflicting platforms, stays partial (`scene_members_not_exposed`).
- **Dashboards.** One reviewed `list_dashboards` request, then one reviewed
  analysis read per dashboard (at most 50, 4 concurrent, in sorted
  `url_path` order, 6 s budget). Since 2.4.1-beta.62 (HAMCP-277) the
  dashboard phase starts after the build's other sources finish, so their
  requests cannot spend its budget, and each read is bounded by 3 s
  (`DASHBOARD_READ_SECONDS`, capped by what remains of the phase), so one
  slow or oversized dashboard cannot hold a worker for the whole phase. The dashboard walker extracts
  entity references through conditional, stack and grid cards and reports
  the exact path, for example `$.views[0].cards[1].cards[0].entity`. A
  custom card, an unsupported component, a dashboard or view strategy, a
  missing `lovelace`, a truncated or partial list, a projection over 1,024
  walker items, more than 10,000 findings, a read failure and a budget
  overrun are partial with counted reasons. A read failure stays with its
  dashboard. A list failure or a missing reader is unavailable with the
  reason. One 6 s deadline covers the dashboard session, the list and
  every read: it is checked inside each scheduled read immediately before
  the reader runs, so no read starts after it, and work still in flight
  when it expires is
  cancelled and its lease released. An overrun counts
  `dashboard_scan_budget_exhausted` (named in `bounded_sources`) and one
  `dashboard_not_read` per dashboard never started; it is unavailable if the
  list never returned, otherwise partial. A read stopped by its own timeout,
  or in flight when the phase deadline cancels it, counts
  `dashboard_read_timeout`; a per-read timeout capped by the phase deadline
  also counts the budget overrun. Every listed dashboard gets exactly one
  outcome: `read`, `too_large`, `timed_out`, `failed`,
  `not_attempted_budget`, `not_attempted_authority` (dashboard authority
  retired mid-phase), `not_attempted_failure` or `not_attempted_limit`
  (listed beyond the 50-read limit; `dashboard_not_read_inventory_limit`).
  The coverage row's first warning is `Dashboards read: N of M listed`,
  which is the reason the HAMCP-270 plan disclosure shows. M counts every
  listed dashboard accounted (at most 51, the list request size), not only
  those queued; `; K not attempted (50-read limit)` is appended when any are
  beyond the limit, and an upstream-truncated inventory reads
  `of at least M (inventory truncated)`; each other outcome present follows as
  `Dashboards <outcome>: <paths>` (screened, at most 10 shown, then a count
  of the rest). The coverage row is complete only when every listed
  dashboard was read with no counted gap. The build profile's
  `global_sources.dashboard.outcome_counts` holds counts only. A document over the reviewed 2 MiB cap
  is refused (`dashboard_read_response_limit`, terminal
  `dashboard_document_limit_exceeded`) and its dashboard is partial.
  `change_impact_analysis` cursors are bound to the visible diagnostic
  partition as well as the index: when dashboard authority retires or the
  partition changes, a continuation returns `stale_cursor`
  (`diagnostic_evidence_changed`) and never serves cached pages. Each
  dispatch is leased (`core.dashboard_configuration_read`),
  revalidated, and audited as a child of the build request. Cached evidence
  is withheld when that authority retires.
- **Templates and YAML scripts (HAMCP-264).** The dependency index reads the
  fixed `configuration.yaml` paths `template`, `script` and
  `homeassistant.packages` (and `homeassistant` only to classify packages)
  through the reviewed YAML reader under its own `dependency_index` purpose,
  audited as `dependency_index_yaml_read`. It makes at most four reads, each
  bounded by 5 s inside a 15 s phase, and caps packages (200), template
  sources (1,000), script sources (1,000) and findings (10,000).
  `!secret` and `!env_var` are never resolved; their markers are replaced by
  a constant before extraction and only a count is reported. Both rows are
  `partial` when a gap was counted. Since HAMCP-749 the reader returns each
  path as Core loads it (in-mount includes, `scripts.yaml`, packages and
  labeled keys such as `template x:`); see the HAMCP-264 design note's
  supersession paragraph for the current bounds. UI template helpers
  (HAMCP-580, 2.18.0) are never read through an options flow, which can
  write. When the provider is given the stored-options reader (the D29 read
  of `core.config_entries` that `list_helpers` uses), the index makes one
  read in a worker thread, bounded by 5 s inside the same phase, only when
  the registry has a template helper and the YAML template read succeeded.
  Each helper's options are built into a template configuration by Core
  2026.12.2's `async_setup_template_entry` rule and extracted like a YAML
  template entity, under the same 1,000-source cap, with source id
  `config_entry.<entry_id>`. A value the reader withholds is replaced by the
  same constant as a `!secret` marker; `data` and titles are never copied.
  A helper that cannot be read is counted and keeps the row partial: the
  file failed (`ui_template_helper_options_<cause>`), the entry is not yet
  saved (`ui_template_helper_not_stored`), its options were omitted or cut,
  a value was withheld, or its type is not one Core's config flow offers.
  Without the stored-options reader every helper is counted as
  `ui_template_helpers_not_read`, as before. Without an admitted reader, or with
  a reader captured for another purpose, both rows are `unavailable`
  (provider `none`), never complete. When the reader's authority changes,
  cached YAML evidence is withheld. Template source ids are positional
  (`template[0].sensor[2]`, `packages.<name>.template[0].light[0]`).
- **Truncation.** When the bounded index drops evidence, every source type
  with dropped evidence is partial, not only automations.
- **Policy.** These rows only add evidence: a partial or unavailable source
  keeps the assessment from claiming complete coverage, and an unread row
  is attributed to provider `none`.

## Matching and response semantics

Automation configuration is recursively traversed through triggers, conditions,
actions, targets/data, choose, if/then/else, repeat, parallel, sequence,
wait-for-trigger, variables, and nested lists. Exact edges require an explicit
entity-bearing context plus a canonical literal ID. Aliases, descriptions,
notification/log prose, service names, device/area IDs, and unrelated strings are
not scanned for dotted tokens.

Beta 39 uses a bounded, whole-template obligation ledger for Jinja evidence. The
runtime pins Jinja 3.1.6, the exact version shared by the supported Home Assistant
2026.7.2, 2026.8.0, and 2026.8.1 lanes, and uses Home Assistant's reviewed `do` and
`loopcontrols` parse extensions. Templates are parsed only: no loader is installed,
no template is compiled or rendered, and no Home Assistant helper is invoked.

Every dependency-sensitive AST construct creates a terminal obligation before
precision analysis tries to resolve it. The terminal is an exact dependency, a
target-specific exclusion, a proven dependency-neutral result, bounded semantic
opacity, or coverage failure. Whole-template binding state covers assignments,
loops, conditionals, local macros, collections, subscriptions, attributes, filters,
tests, and later invocation. Mapping, sequence, and namespace receiver semantics are
kept distinct; bounded constructor and mapping-iteration projections preserve the
keys and values that Jinja can later consume. Runtime scalar values remain tainted
when transported into an entity selector while render-only formatting remains
dependency-neutral. Unknown syntax, callables, receivers, external-template
content, parse errors, and exceeded limits produce explicit opacity or failure; they
cannot disappear as zero evidence. Comments, raw blocks, ordinary message formatting,
and proven scalar or mapping operations remain dependency-neutral.

Surrounding configuration supplies bounded typed provenance rather than a flat bag
of dotted strings. Root automation/script variables are evaluated in insertion
order and retain the externally supplied run-variable alternative that Home
Assistant preserves. Variables actions render each value in insertion order,
publish it to the next value, honor `enabled`, and do not transfer bindings between
parallel siblings. Exact configuration maps/lists, Jinja loop metadata, Home
Assistant `repeat` variants, exact zone triggers, event/payload mappings, and
reviewed date/time results keep their distinct provenance. Runtime payload values
and run-variable overrides remain harmless when only formatted, but become bounded
opacity when consumed as entity selectors. Aggregate context conversion, lexical
scope, macro capture, recursion, value depth, member count, and scalar size are
bounded explicitly; a breached bound is coverage failure.

Beta 47 extends this typed transport through finite collection projections.
Fixed trigger state objects and complete non-helper domain collections retain
their entity exclusion while `map(attribute=...)` projects reviewed scalar,
timestamp and context attributes. Complete literal candidates also survive
mapping values and reviewed string transport. A dynamic scalar remains tainted
when later consumed as an entity selector, so the additional precision cannot
turn arbitrary selection into absence of evidence.

The reviewed semantic registry derives the complete standard Jinja 3.1.6 filter
and test vocabulary from the pinned package itself, so every name Jinja binds -
including the `d`/`default`, `e`/`escape`, `count`/`length`, and comparison-test
aliases - carries the reviewed category of the implementation it resolves to.
On top of that it declares Home Assistant state helpers, translated-state
helpers, `expand`, `closest`, `distance`, area/device/floor/integration/label
entity-set producers, dynamic filter/test dispatch, and state-bearing trigger,
wait, and `this` context. A future or unknown helper becomes opaque until
reviewed rather than being inferred harmless. `as_timestamp` is reviewed as a
dependency-neutral scalar conversion; its runtime value cannot become an entity
selector without explicit opaque evidence.

Source provenance is maintained in an independently reviewed declaration and
generated deterministically offline. Generation verifies each referenced source
against an independent witness rather than against the declaration itself:
Jinja path/blob pairs are recomputed as git blob SHA-1 values from the
installed pinned distribution, and Home Assistant path/blob pairs are checked
against immutable captured official-source evidence. A wrong blob, a copied
attribution, or a path that does not exist at a supported tag fails generation.

The registry's semantics are reviewed against Home Assistant 2026.7.2,
2026.8.0, and 2026.8.1. They are not bound to the version reported by the
connected instance: nothing reads the connected version, and it does not
participate in dependency evidence or its fingerprint.

The `attr` filter is modelled as real attribute access with no mapping-item
fallback, matching `jinja2.filters.do_attr`. On a mapping receiver it yields
undefined, which carries no dependency provenance, instead of reading the item
of the same name. Static template imports/includes/extends bind the
external name and calling configuration identity but remain opaque because Beta 39
does not retrieve custom-template content.

An automation's raw `use_blueprint` mapping cannot prove that the blueprint body
is helper-independent. The direct dependency provider discharges that bounded
external-source obligation only after it reads, resolves, and analyzes the exact
blueprint source. F3 configuration locking, which sees only current and proposed
automation configuration, retains the conservative helper-dependency guard for
blueprint create, update, or removal. This adds no blueprint write or reload
authority. Discharge is evidence-bound to the raw path/configuration fingerprint,
the resolved configuration fingerprint, and the complete resolved obligation
ledger; a mismatched or missing ledger retains opacity.

The public dependency graph remains a bounded compatibility projection: exact
dependencies become findings, unresolved or opaque obligations become dynamic
evidence, and neutral/excluded terminals do not create false graph edges. Full
template or automation bodies are never retained. Blueprint input values remain
visible under the established supported input context.

Beta 45 separates the completeness of an entity-candidate universe from exact
runtime-value precision. A bounded filter can therefore leave its selected
subset uncertain while preserving proof that every possible result belongs to
one complete finite candidate set. Exact candidates and complete domain unions
support authoritative target inclusion or exclusion; diagnostic candidates on
an opaque terminal never do. Literal `label_entities` membership is resolved
against the same complete bounded registry generation as the dependency scan,
and the label identity plus membership fingerprint is retained in the ledger.
Dynamic labels, incomplete registries, truncation and overflow remain opaque or
fail coverage. Consequences and F3 locks consume those authoritative terminal
outcomes rather than reconstructing discarded proofs downstream.

Beta 47 advances helper plans to `helper-dependency-risk-v6`. Downstream action
effects attach only to a surviving exact target edge or genuine target-capable
opacity. Reviewed direct physical effects remain proportional and exact
safety-critical effects remain approval-actionable through elevated approval
when every effect is classified. Notification display templates are certified
only when parse-only analysis proves a literal prefix cannot enter the reviewed
exact controls or `command_`/`kiosk_` namespaces. Dynamic-first notification
content, effect-bearing controls, custom/dynamic services and unresolved
transitive actions remain conservative. Persisted v3, v4 and v5 evidence stays
readable but requires replanning and has no current execution authority.

Beta 48 advances new helper plans to `helper-dependency-risk-v7` and makes the
target-independent selector scope an explicit part of every obligation.
Complete finite candidates, complete domains and dependency-neutral operations
are resolved against the requested helper before downstream profile selection;
only exact inclusion, genuine target-capable opacity or target-relevant coverage
failure can attach consequence. Candidate hints on unresolved evidence remain
non-authoritative. Persisted v3-v6 evidence stays readable with its historical
classification but requires replanning and has no current execution authority.

Beta 49 advances new helper plans to `helper-dependency-risk-v8`. Reviewed
finite and registry-backed selector provenance is retained through `expand()`,
State-member projection and state-value filter transport, so target exclusion
is decided before downstream-profile aggregation. Recursive group expansion,
incomplete registry evidence and arbitrary entity selectors remain
conservative. Planning records and exposes the exact dependency-index
generation, fingerprint and source epoch used for classification. Persisted
v3-v7 evidence remains readable but requires replanning and has no current
execution authority.

Beta 50 advances new helper plans to `helper-dependency-risk-v9`. Fixed
numeric-state trigger State provenance, literal-label selector transport,
reviewed collection-member scalar projection and `entity_name()` input binding
now preserve their target relationship through the production obligation
producer. Complete exclusions and dependency-neutral operations terminate
before downstream-profile aggregation; unknown selectors and incomplete or
coverage-failed evidence remain conservative. Each plan exposes the exact
dependency-index generation, fingerprint and source epoch used for its own
classification. Persisted v3-v8 evidence remains readable but requires
replanning and has no current execution authority.

The post-Beta-50 replay correction advances new helper plans to
`helper-dependency-risk-v10`. It is grounded in the sanitized, complete
five-source HAMCP-089 replay rather than an aggregate reconstruction. Entity-set
helper loops now distinguish entity-id members from State members; exact State
subscripts retain their label/candidate provenance; State rendering through
concatenation is accounted once and returns scalar taint; `this.attributes`
retains its typed `last_triggered` path; and exact finite entity outputs from a
single expression-only variables action remain finite across later action
steps. Statement-prefixed templates, incomplete conditional branches,
caller-supplied selectors, malformed/over-limit evidence and genuine coverage
loss remain conservative. A current dependency generation may be reused across
immediately following plans, while stale, invalidated and fenced pre-dispatch
reads still require a new scan. Persisted v3-v9 evidence remains readable but
requires replanning and has no current execution authority.

Pinned collection filters that accept an optional member `attribute` consume a
State receiver directly when that argument is omitted or explicitly null. The
filter's later formatting, comparison, ordering or aggregation may be neutral,
but it cannot erase the input State relationship. Automation configuration
mutations therefore use target-specific locks for exact terminals, no helper
lock for excluded or neutral terminals, and the unconstrained dependency key
exclusively for surviving opacity or coverage failure. Independently, every
executable helper-state operation holds that unconstrained key in shared mode
as a stability fence through final refresh, dispatch and readback; the fence is
serialization authority and does not imply opaque plan evidence.

Every detail level honors `limit` from 1 through 100. Pagination reports
`requested_limit`, `effective_limit`, `maximum_limit`, clamping state/reason, returned
count, total, and cursor state; no detail level silently substitutes a lower cap.
Evidence mode adds bounded redacted excerpts and static indirect paths.

Two bounds are disclosed (HAMCP-508). The static group and template walk stops
at 500 indirect findings; when it stops with more to read, the result is
partial, `overview.indirect_reference_gaps` lists
`indirect_dependency_limit_exceeded`, a warning names it, and
`pagination.total_complete` is false, so `total` is not the full set. A walk
that ends exactly at 500 with nodes still queued reports the gap, since more
may exist. `overview.unresolved_dynamic_reference_count` counts every in-scope
dynamic reference; at most 10 are listed as warnings, and
`unresolved_dynamic_reference_withheld` counts the rest, which make the result
partial and add an `unresolved_dynamic_reference_limit_exceeded` warning.
`change_impact_analysis` shares the walk but does not yet report the gap.

Assessment values are deliberately cautious:

- `not_safe`: a direct reference exists;
- `references_found`: an explicit static indirect chain exists;
- `unknown_due_to_incomplete_coverage`: zero findings with incomplete coverage;
- `no_references_detected_within_coverage`: zero findings in requested complete sources.

A missing entity with references is a possible stale-reference condition. Zero findings
never imply absolute safety when relevant sources were not inspected.

Script entity identities longer than the existing 128-character evidence bound
are refused as source-local gaps before dispatch; they are never truncated into
exact findings. Canonical storage keys remain separately validated.

### Target availability and named bound overruns — HAMCP-226

`target_availability` reports the target's current state class: `available`,
`unavailable`, `unknown`, or `absent` (no state), with `last_changed` when Home
Assistant reports a well-formed ISO 8601 value (`null` otherwise). An
`unavailable` or `unknown` target adds a fixed warning; availability never
changes the reference assessment.

Every requested-scope source whose configuration exceeded a dependency-analysis
bound is named in `bounded_sources`, whatever the target, because such a
source could reference any entity. The entries, the 50-entry bound,
`bounded_sources_omitted`, `bounded_sources_withheld`, and
`bounded_source_total` are described in
[Configuration integrity analysis](CONFIGURATION_INTEGRITY_ANALYSIS.md#named-bound-overruns).
A non-zero total makes the result partial, so
`no_references_detected_within_coverage` cannot be returned.

Home Assistant names, identifiers, paths, excerpts, and warnings in the result
pass the default-mode credential screen on their original value
([details](CONFIGURATION_INTEGRITY_ANALYSIS.md#credential-screen-for-home-assistant-names)).
A withheld field keeps its finding, so withholding a name never hides a
reference; the number of withheld fields is reported in a fixed warning.

### Device, area, floor and label targets — HAMCP-619 (2.18.0)

A service call that targets a `device_id`, `area_id`, `floor_id` or `label_id`
reaching the target entity is a direct finding with relation
`target_<kind>_member`. The calls come from automation actions, the scripts and
template actions read from YAML, the scripts of template entities (such as a
button's `press` or a switch's `turn_on`, from YAML or a UI template helper;
HAMCP-580), and the scripts the script reader analysed.
Membership is resolved for each query with the rules of Home Assistant Core
2026.12.2, as described in
[Change impact analysis](CHANGE_IMPACT_ANALYSIS.md#device-area-floor-and-label-targets-hamcp-619).
With `include_indirect`, the target's group and template intermediates are
checked too.

A script reader's targets are used only while that reader is current; a
withdrawn reader's targets are withheld like its other evidence. A YAML script
that the reader also analysed is used once, from the reader. Withheld YAML
targets are not used. A page cursor is bound to the targets and their registry
rows, which are outside the index fingerprint: when they change, a continuation
returns `invalid_cursor`.

Limits: this tool adds no `target_kinds` coverage row or warning for these
targets (the reply shape is unchanged), so a partial target read is reported by
`change_impact_analysis` and the integrity note, not here. The script call graph
does not follow a target: an automation that calls a script that targets the
entity through an area or device is not found as an indirect dependency.
Dashboard card actions are not read for targets (HAMCP-771).

## Index, pagination, and invalidation

The process-local index stores bounded normalized edges and safe metadata, not raw
configurations. It has separate soft and hard TTLs, a bounded edge count,
deterministic generation fingerprint, cache metrics, and opaque generation-bound
cursors. Invalid cursors return `invalid_cursor`; old-generation cursors return
`stale_cursor`. The RC2dev5 freshness and prewarm defaults are detailed below.

`refresh_index=true` rebuilds read-only evidence. Every governed send that changes a
source of the index (apply, rollback, and a governed reload) drops the index, whatever
the answer to the send was. The older code without the F3 engine differs: its apply and
rollback of a single automation drop the index only after a verified write, its
configuration plan drops it after a write it has sent, also when the answer was unclear or
the check failed, and its reload does not drop it.
If the drop after a governed send itself fails, the result of the send stays as it is and
the old index stays in use up to its age limits.
Restart resets it deterministically. A read that starts while the index is dropped takes
only a build that began at or after the drop, never one that was already running
(HAMCP-962). A change made in Home Assistant itself does not drop the index, so it is seen
late (HAMCP-963). The safety question of `control_helper` uses no index older than 600
seconds. An analysis can use one that is up to 3,600 seconds old: the first analysis after
600 seconds starts the renewal in the background, and while renewals fail the old index
stays in use up to that age.

The index records original build duration separately from the current lookup and
request duration. On a cache hit, source coverage reports `duration_ms=0` for current
provider work, preserves `index_build_duration_ms` as provenance, and marks
`cached_provenance=true`. Health reports truncation as a cumulative process event count
and unresolved dynamic references as current index state, so repeated cache hits do not
look like duplicate current findings.

## Known limitations and connector impact

Dynamic entity construction cannot always be resolved. Bounded semantic opacity is
reported separately from missing inventory coverage; it is never described as exact.
Device triggers may not map to one entity. General or multi-hop runtime automation
action-to-trigger causality is not inferred. The exact helper provider's bounded
`state_changed` and `call_service` event-trigger contracts are modeled so those direct
downstream effects cannot disappear. Imported custom-template source is not retrieved. Dashboard,
static YAML/package, scene, group, template-source, and custom-integration
coverage remains unavailable unless a later reviewed provider supplies it. Script
coverage is partial through the reviewed reader described above.

The historical Beta 18 manifest contained 36 tools. Beta 18 changed no tool schema, so
connector recreation is not normally required. Refresh only the beta connector if it
still presents an older manifest. Never place a real secret or private connector URL
in source, logs, or screenshots.

RC2dev5 keeps construction single-flight: concurrent cold callers await one
shared build. Each build reuses one state inventory and one entity-registry
snapshot and reports request/timing breakdown, queue time, observed concurrency,
and parsing time. `cumulative_queue_wait_ms` is accumulated per-request effort,
not wall time; maximum, average, and build-wall-clock values are also reported.
A valid warm lookup and cursor continuation make zero Home Assistant requests.

Soft TTL defaults to 600 seconds and hard TTL to 3600 seconds. Between them,
the old generation is returned immediately as explicitly stale evidence while
one background refresh runs. A failed refresh preserves that generation only
until hard expiry. Hard-expired or configuration-invalidated evidence is not
returned as authoritative. The new generation is published atomically and
makes generation-bound cursors stale.

Since HAMCP-801/804, a background refresh whose dashboard phase read nothing
does not replace a generation that answered at least one dashboard (read, or
the default dashboard with no saved configuration). "Read nothing" means the
admitted dashboard reader's list failed, its collection raised, or it listed
dashboards and answered none. No admitted reader is configuration and
publishes. The withheld refresh is a refresh failure with category
`dashboards_unread`; the previous generation stays served
(`refresh_failed_stale_available`), and no background rebuild starts for 60
seconds after it. Other refresh failures keep the immediate retry; a lapsed
build authority or changed Core semantics fails as that, before this guard,
and never counts as unread dashboards. Current dashboard evidence whose
reader authority is no longer current answers nothing and holds no refresh.
First builds, explicit refreshes, hard-expired, invalidated and fenced
builds always publish, also when they join a background refresh already
running, and so does a background refresh once the current generation is no
longer usable.
Health reports `withheld_refresh_count` and `last_withheld_refresh`
(`reason`, `dashboards_listed`, `dashboards_read`, `current_dashboards_read`,
`dashboard_phase` `read_nothing`, `list_failed` or `collection_failed`, and
`withheld_at`), plus `bulk_executor` counts (`max_workers`, `in_flight`,
`submitted_total`) for the four-thread pool that bulk parses, decodes and
reads use instead of the loop's default executor. `last_build_profile.phases`
gives each source phase (`script_diagnostics`, `yaml_sources`, `dashboards`,
`global_sources`) a start offset, elapsed time and outcome (`completed`,
`not_configured`, `failed`); the dashboard profile adds its budget, read
budget, concurrency, `budget_exhausted`, `elapsed_ms`, `listed`,
`inventory_read` and `reader` (`admitted`, `none`, `failed`), and the YAML
profile counts `options_reads_abandoned`.

Automation inventory, configuration bodies, blueprint source bytes, event selectors,
template sources, AST work, abstract values, retained identities, and public evidence
all have deterministic limits. Exceeding a limit creates explicit coverage failure;
it does not silently clip authoritative helper-risk evidence. Automation configuration
reads use bounded concurrency of eight. Beta/RC
prewarming defaults on with a 45-second startup delay, first performs a safe
`/config` connectivity probe, and uses the same single-flight build path. It
does not block startup or non-index tools and retries failures no faster than
every 300 seconds. Health exposes the prewarm attempt, timestamps, next retry,
and bounded failure category.
