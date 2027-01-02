# Changelog

## 2.4.2-beta.28 - 2.22.0 build: recovery (HAMCP-950)

Builds on 2.4.2-beta.27 (2.21.1 build, HAMCP-902, #844). In progress: its
items land in `release/2.22.0`; the final release pull request completes
this entry with its Evidence, release CI, catalog and rollback.

- Version materialized on `release/2.22.0`, created from `main` at
  d42a80bc, so item pull requests carry no version change (owner decision
  D317b).
- New in-progress `V2_4_2_BETA28` release notes and acceptance contract.
- CI support window: Core 2026.12.4 current, 2026.12.3 rollback, no candidate;
  2026.12.2 left the window. No runtime change (HAMCP-950).

## 2.4.2-beta.27 - 2.21.1 build: restarts without the full history read, two wrong restart checks removed, a new index after a governed change (HAMCP-902)

Builds on 2.4.2-beta.26 (2.21.0 build, HAMCP-896, #842). The release pull
request's description states its Evidence, release CI, catalog and rollback.
Known limitations, and what changes on upgrade, are in the `V2_4_2_BETA27`
release notes.

- New `V2_4_2_BETA27` release notes and acceptance contract.
- While Engineering serves, planning, sending and checking a restart of an
  add-on, of Engineering itself or of Home Assistant no longer read the whole
  plan history. They take the storage status and the plan count from the plan
  store's own list in memory. After something else has changed the plan folders,
  and after a listing of one of them has failed, the next look reads every plan
  again once. `get_server_health` does not use this
  short way: it collects the full health, also for the compact answer. Making a
  restart plan still reads the open plans (HAMCP-959; HAMCP-887 stays open).
- The health of the plan store is not part of the proof of another add-on's
  restart, as in 2.4.2-beta.26. The restart's result does not name a damaged
  store; `get_server_health` shows it in `governance.storage_status` once it
  has collected the health. A store that is in error holds the proof, and
  nothing is sent again (HAMCP-959; a note in the result is planned, HAMCP-972).
- A listing of a plan folder that failed is a storage error until a listing
  works again, whichever read of the store met it. Before, the folder looked
  like an empty one in a healthy store. The list in memory stays as it was, but
  does not count as current (HAMCP-920 for the plan store; the row stays open
  for the others). One limit is accepted for this release: a `get_server_health`
  request that is already running when a listing begins to fail can still answer
  `governance.storage_status: healthy`. The next one is refused while the folder
  cannot be listed, and the checks of a restart are not affected (HAMCP-979).
- The proof of a restart no longer compares the number of stored plans with the
  number at planning time. A start removes old finished plans, so a restart
  that worked could end in manual review. The proofs of a Home Assistant restart
  and of Engineering's own restart ask for healthy plan and audit storage
  (HAMCP-960).
- The proof of a Home Assistant restart no longer needs a valid dependency
  index. Engineering drops the index itself when Home Assistant goes away, so
  the proof depended on someone asking for an analysis in time (HAMCP-961).
- Every governed send that changes a source of the dependency index now drops
  the index, whatever the answer to the send was. A read that starts while the
  index is dropped accepts only a build that began after the drop. If the drop
  itself fails, the old index stays in use up to its age limits. Before, the
  next analysis and the next safety question could use an index read before the
  change (HAMCP-962).
- Two losses are accepted for this release: a plan file damaged from outside
  while Engineering runs is found only when that record is next read or at the
  next start, and a plan that disappears, whichever it is, no longer stops the
  proof of a restart. A precise check is planned (HAMCP-971).
- No tool, schema, reply, option, permission or stored format changes.

## 2.4.2-beta.26 - 2.21.0 build: remove ha-mcp, native add-on list, stats and restart, recovery, secret screening (HAMCP-896)

Builds on 2.4.2-beta.25 (2.20.0 build, HAMCP-866, #821). Its items landed in
`release/2.21.0`; the release pull request's description states its Evidence,
release CI, catalog and rollback. Known limitations, and what changes on
upgrade, are in the `V2_4_2_BETA26` release notes.

- Version materialized on `release/2.21.0`, created from `main` at
  a1ccce95, so item pull requests carry no version change. The release
  transition is from 2.4.2-beta.25 to 2.4.2-beta.26 (owner decision D171b).
- New `V2_4_2_BETA26` release notes and acceptance contract.
- Native add-on list and statistics: `ha_get_app` reads Supervisor itself and
  no longer goes through ha-mcp, so it also works while Home Assistant Core is
  down. The name, `slug` and `include_stats` are kept. The list is now paged:
  new `offset` and `limit`, 50 add-ons per page by default. Add-on options are
  not offered (HAMCP-860 part; supersedes HAMCP-460).
- **Permission change:** `hassio_role` is now `manager` (owner decisions D50
  and D173b). The role is much wider than what Engineering uses; see
  `docs/SECURITY.md` (HAMCP-860).
- An `addon_not_found` failure names the provider that was asked, or `unknown`,
  and says a request was attempted only when one was (HAMCP-858).
- Native add-on restart: a new `create_addon_restart_plan` plan, also one for
  Engineering itself, is carried out through Supervisor and no longer through
  ha-mcp. The add-on that serves ha-mcp is restarted like any other. Approval by an administrator is still needed.
  Start, stop, update and option changes stay refused (HAMCP-860 part,
  HAMCP-857 part, HAMCP-250, HAMCP-151, HAMCP-436 part).
- `create_addon_restart_plan` refuses an argument it does not offer. Before, it
  dropped the argument, so `action: stop` planned a restart. Its schema gains
  `additionalProperties: false`; name, description, inputs and defaults are
  unchanged.
- The audit record of that tool has a closed set of fields, on success and on
  refusal, and never holds a refused value (HAMCP-900).
- `get_server_health` adds `native_addon_holds` to
  `governance.f3.downgrade_inventory` (HAMCP-857). The supported way back is
  2.4.2-beta.25 only (owner decision D190b): it needs `status: drained`, this
  count at 0 and no damaged or set-aside record. Otherwise restore the whole
  add-on backup made before the update; see `OBSERVABILITY.md`.
- Engineering no longer contacts ha-mcp at start, for health or in any tool. The
  last delegated reads `ha_get_blueprint` and `ha_get_system_health` are retired
  (use `get_blueprint` and `get_system_health`), and so is the internal ha-mcp
  route behind `ha_search`. All 116 tools are native, none is delegated
  (HAMCP-897, HAMCP-675, HAMCP-731).
- The ha-mcp client and its dashboard and lifecycle providers are deleted
  (HAMCP-652 in part, HAMCP-826, HAMCP-559, HAMCP-470). A plan that an older
  version stored with ha-mcp still loads, but it is refused before anything is
  sent, with `retryable: false`: make the plan again. One that was already sent
  ends in manual review. Its locks end (HAMCP-898).
- `list_capabilities` names `core_dashboard` as the provider of
  `create_dashboard_update_plan`. The old name was wrong since the native save
  (HAMCP-641).
- Health reports ha-mcp as `retired`, not as a failure. A start no longer waits
  up to 20 seconds for ha-mcp (HAMCP-897).
- The read gateway and the automatic readmission of ha-mcp are deleted
  (HAMCP-652, in part). The MCP endpoint is always stateless, so each call has
  its own record and its own Core check (HAMCP-877).
- The rest of ha-mcp is deleted (HAMCP-652, HAMCP-465, HAMCP-467, HAMCP-468,
  HAMCP-899): the read policy, the ha-mcp release registry, the pinned 9.2.0
  contracts, the ha-mcp CI lanes and the two workflows that prepared ha-mcp
  registry entries. Home Assistant Core keeps its own signed registry and its
  own lanes.
- Five add-on options are removed: `upstream_dashboard_mcp_url`,
  `upstream_trust_registry_enabled`, `upstream_trust_registry_public_key`,
  `ha_mcp_release_registry_enabled` and `ha_mcp_release_registry_public_key`
  (HAMCP-899). An ha-mcp address with a custom path is not hidden any more after
  the update, except under the old option name; the default form still is.
- A former delegated name still gets its own answer: it says that the read came
  from ha-mcp and that `list_capabilities` names the native tools.
- The generated private path of ha-mcp is hidden in replies, errors, the log and
  the approval pages, also when no ha-mcp address is configured (HAMCP-859).
- Shared sanitizer: every rule reads the original text; a configured secret of
  at least 8 characters is found with whitespace inside; GitHub and known `sk-`
  tokens are found without a label (HAMCP-779, HAMCP-761, HAMCP-859). A new plan that would
  store such text is refused with `plan_contains_prohibited_sensitive_data` or
  `plan_contains_text_like_a_redaction_marker`. Stored records keep the earlier
  verdict and are hidden on the way out. `config_hash` of an automation, script or
  scene is `null` whenever its reply hides text, with the reason `redacted` in
  `config_hash_unavailable_reason`.
- A stored record that cannot be read no longer stops the start (HAMCP-879); the
  release notes name the rare exceptions. One
  damaged plan or task sets only its own change aside: it is never sent again and
  keeps its locks, and other changes go on (HAMCP-777). When its locks cannot be
  proven, the server opens with governed changes and new direct control writes off.
  In both cases health names the record and the next step.
- One damaged record no longer fails the whole answer of health or of the plan list;
  health is `degraded` and adds `damaged_records`, `damaged_record_count` and
  `damaged_records_next_step` (HAMCP-829, HAMCP-830). A file that holds the record of
  another change is refused (HAMCP-833). An interrupted set-up of a change is finished
  at the next change or start (HAMCP-913).
- Known limit, accepted by the owner (D217b): when a stored plan is damaged while the
  server runs, no further change is made until the add-on is restarted once
  (HAMCP-937). The release notes have the details.
- A plan and its task are no longer removed after 90 days while a lock, a hold, an
  unfinished step or an owed audit entry needs them (HAMCP-878, HAMCP-892). A
  backup, reload or restart that stopped before it was sent gives its lock back
  (HAMCP-880).
- Not in this release: an administrator's release of a lock whose plan is already gone,
  and an administrator page for a set-aside change. Both are planned for 2.22.0 (owner
  decision D231b). Never delete a stored record to get rid of a lock.
- A task no longer ends as succeeded while one of its steps is open, and an ended
  task no longer keeps locks for a step that never started (HAMCP-881, HAMCP-886,
  HAMCP-888 in part, HAMCP-889).
- Reads say "incomplete" where a reference or a hidden value cannot be read
  (HAMCP-872); five lists hide secrets before they fill a page (HAMCP-876);
  handoffs list `verification_required` changes (HAMCP-885); `ha_search` counts all
  records on the page (HAMCP-558); shortened health names the call for left-out
  operation counters and says that other parts have no separate read (HAMCP-893); a busy
  `dashboard_integrity_analysis` says when to try again (HAMCP-894).
- The operation counters include changes carried out as tasks, with
  `counter_sources.dispatch` (HAMCP-873).
- Label and area changes show automations that reach an entity through a label, an
  area, a floor or a template. Some of these changes are rated HIGH now
  (HAMCP-910).
- CI support window: Core 2026.12.3 current, 2026.12.2 rollback, no candidate;
  2026.12.1 left the window (HAMCP-901).
- After a restart, a change with several steps continues, each step at most once and
  only while the approval is valid (HAMCP-911; owner decision D201b). One stop point is
  an accepted exception (HAMCP-934, owner decision D215b); the release notes have the
  way out.
- A finished change whose plan said something else after a crash is corrected at the
  next start, with the audit event `f3_plan_result_corrected` (HAMCP-883). The locks of
  a step whose record disappears during a send stay (HAMCP-882). A step that is refused
  because its approval or plan has ended says so (HAMCP-912).
- A step record, a list of steps or a lock file with a bad encoding or nested too deep
  opens the server with governed changes off instead of stopping the start (HAMCP-878 in
  part); the page of one stored record says when a lookup failed (HAMCP-900 in part).

## 2.4.2-beta.25 - 2.20.0 build: Core 2026.12.3, oversized replies, recovery, audit records, state truth (HAMCP-866)

Builds on 2.4.2-beta.24 (2.19.0 build, HAMCP-816, #793). Its
code items landed in `release/2.20.0`; the release pull request's
description states its Evidence, release CI, catalog and rollback.
Known limitations, and what changes on upgrade, are in the
`V2_4_2_BETA25` release notes.

- Version materialized on `release/2.20.0`, created from `main` at
  b33a4a98, so item pull requests carry no version change. The release
  transition is from 2.4.2-beta.24 to 2.4.2-beta.25 (HAMCP-866; owner
  decisions D132b and D135b).
- New `V2_4_2_BETA25` release notes and acceptance contract.
- The 2.4.2-beta.24 entry below now states its released state (HAMCP-864).
- Oversized replies: a reply over the size limit keeps what fits of its
  `data`, names what it left out in `response_completeness`, and keeps the
  truncation marker through later bounds; full `get_server_health` leaves out
  its compact facts last. The smallest receipts carry earlier omissions only
  when they fit (HAMCP-869).
- Core 2026.12.3 is bound in CI as the support-window candidate, not
  owner-signed; a scheduled evidence run that skips everything for an unbound
  release now warns (HAMCP-867).
- Recovery: after a restart, approved multi-step work is finished, each step
  checked and sent once; full recovery records settle; a change that may have
  been sent is no longer reported as not sent (HAMCP-789, HAMCP-797).
- Recovery while Core restarts waits and reads a sent change once
  (HAMCP-846, HAMCP-848).
- Locks of a backup, reload, add-on restart or Core restart that was sent and
  never confirmed are released 24 hours after the send, those stored by
  beta.24 included; a downgrade inventory in health says when a downgrade is
  safe (HAMCP-797, HAMCP-789).
- A governed Core restart verifies as `succeeded_verified` (HAMCP-732,
  HAMCP-757; HAMCP-436 stays open).
- Audit records hold argument names and bounded identifiers by default
  (HAMCP-540, HAMCP-861).
- Plans report `dispatch_may_have_occurred`; handoff and approval state say
  what happened (HAMCP-745, 856, 740, 574, 870).
- Package reads say what they did not read, and script location counts are
  distinct paths (HAMCP-854, 862, 852).
- A padded device class is read as its trimmed value (HAMCP-849).
- Runtime follow-ups (HAMCP-831, 832, 837, 850); a start that removes old
  task records no longer fails once (HAMCP-875).
- Test only: no elapsed wall-clock bounds in the converted areas, and the
  Evidence probe covers YAML dependency collection (HAMCP-784, 827, 785,
  835).

## 2.4.2-beta.24 - 2.19.0 build: load starvation, integrity coverage, radio proof on real Core, review-found fixes; native add-on management built, not enabled (HAMCP-816)

Builds on 2.4.2-beta.23 (2.18.0 build, HAMCP-758, #764). Items landed in
`release/2.19.0`. The release pull request #793 merged to `main` as
713e6c03 and bound the final head's integration review, Evidence tier and
release CI. Published as GitHub pre-release `v2.4.2-beta.24` (tag object
c386e31c) on 2026-12-21 (06:48 CST). Accepted as installed with notes
(D125b). Its source catalog is unchanged from 2.4.2-beta.23: 118 tools (115
registered by Engineering and 3 delegated reads).

- Version materialized on `release/2.19.0`, created from `main` at
  14469502, so item pull requests carry no version change. The release
  transition is from 2.4.2-beta.23 to 2.4.2-beta.24 (HAMCP-816; owner
  decisions D91b and D96b).
- `V2_4_2_BETA24` release notes and acceptance contract (HAMCP-817 states
  what landed, by pull request, and the known limitations).
- Load starvation: bulk work on its own four-thread pool, and a background
  dependency refresh that read no dashboards is withheld (HAMCP-801, 804,
  #778); integrity and dependency scans yield in bounded slices, and an
  attribute the integrity read never uses no longer withholds a whole
  inventory (HAMCP-805, #783).
- Core authority retirement: the `core_authority_retired` audit event with
  a closed `close_cause`, and `recovery.last_retirement_close_cause` and
  `last_retirement_at` in health (HAMCP-798, #784).
- Trace watches: the poller survives a raise on its wait path, with
  `poller_running` and `catch_up_failures` in health (HAMCP-781, #773).
- `list_capabilities` `provider_matrix` pages at live size (HAMCP-668,
  #768); the Z-Wave and Zigbee readers run on real Core through stubs in CI
  (HAMCP-778, 800, #772).
- Leases: every Core read sits under a lease that declares it; new runtime
  profile `core.config_entry_read` (42 profiles, was 41) (HAMCP-691 to 695,
  #777). Recovery at the bound waits for an unreadable lock store and never
  promotes under a live lease (HAMCP-834, #779).
- Review-found fixes: compact health keeps pending governance and labels
  both manual-review counts (HAMCP-811, 813, #771); the task index sees
  in-place rewrites and a changed record identity fails closed (HAMCP-792,
  814, #774); a blank scene-update device class is unresolved (HAMCP-836,
  #781); a padded device class on scene create and update is unresolved
  (HAMCP-847, #785).
- Integrity coverage: script coverage with closed source-level partial-read
  keys replacing `script_read_partial`, dynamic references counted once per
  location, and no `definitions_in_packages_not_read` when packages were
  read in full (HAMCP-802, 806, 766, #787); custom dashboard cards read
  from their entity keys, explicit actions, visibility and reviewed
  Mushroom and ApexCharts shapes, and the unedited default dashboard
  reported complete (HAMCP-430, 483, #786); integration scenes counted as
  `scene_external_configuration` and labeled scene keys read, with
  dependency cursors from before beta.24 refused once (HAMCP-807, 765,
  #790); `bound_cause` and `extraction_reason` on `bounded_sources` and
  validated integrity audit fields (HAMCP-308, 764, #791).
- Handoff and incident: inventories projected to the read keys and
  sanitized in yielding 250-row slices (HAMCP-818, #789); scoped finding
  and dynamic-reference caps disclosed, truthful `warnings_omitted` on the
  dependency and correlation rows, and dynamic entity selection open
  questions restored (HAMCP-819, 855, #792).
- Native add-on management (HAMCP-809 A2, #782, #795): built but not
  enabled in 2.19 (D124b, #796). 2.19 ships the beta.23 add-on surface:
  no native add-on tool is registered, `create_addon_restart_plan` is the
  beta.23 tool, `restart_addon` stays on the ha-mcp provider, `ha_get_app`
  is the delegated read (`upstream_read_gateway`), and `hassio_role` stays
  `homeassistant`; the manager role is not shipped. Start, stop, update
  and options are refused at planning, and no A2 plan, task or add-on
  outcome record can be written. Native add-on management, the manager
  role and the secret-handling redesign move to 2.20 (HAMCP-860). The A1
  options design landed (#770, design only).
- Sanitizer subset: a mapping whose keys collide after redaction is
  withheld whole in the strict sanitizer and the stored-plan re-scan
  (HAMCP-790 in part, 794, 761 in part, #776).
- Test only: HAMCP-812 (#767), HAMCP-782 (#769), HAMCP-822 (#775),
  HAMCP-845 (#780).
- Known limitations: see the release notes. Moved to 2.20: W1 (HAMCP-808),
  G1 (HAMCP-662), F1 (HAMCP-789, 797, 777, 829), HAMCP-779 and the rest of
  HAMCP-761, T1 (HAMCP-784, 785, 827; D121b), and A2 enablement
  (HAMCP-860; D124b).
- Rollback: the target is 2.4.2-beta.23. With A2 not enabled, the add-on
  operations put no condition on it (D124b). The release pull request #793
  does not state whether rolling back is safe for the other stored formats
  (see the 2.4.2-beta.24 release notes, Rollback).

## 2.4.2-beta.23 - 2.18.0 build: radio and Thread health, integrity read, runtime evidence, load stalls, security fixes (HAMCP-758)

Builds on 2.4.2-beta.22 (2.17.1 hotfix, HAMCP-744, #729). Items landed in
`release/2.18.0`. The release pull request #764 merged to `main` as
45958a39 and bound the final head's integration review, Evidence tier and
release CI. Published as GitHub pre-release `v2.4.2-beta.23` (tag object
8786a53c) on 2026-12-15 (23:49 CST, 2026-12-16 05:49 UTC; GitHub Release
`publishedAt` 2026-12-16T05:49:03Z). Accepted as installed with notes
(D83b).

- Version materialized on `release/2.18.0`, created from `main` at
  6e7f7acf, so item pull requests carry no version change. The release
  transition is from 2.4.2-beta.22 to 2.4.2-beta.23 (HAMCP-758, #732; owner
  decisions D45 and D48).
- Radio and Thread health: `get_system_health` `include_radios` for Thread
  (HAMCP-747, 333, #737), Matter (HAMCP-747, #750), and Z-Wave and Zigbee
  with an `entry_id` input (HAMCP-675, 677, #753); the real-Core lane step
  (#748); the retired `ha_get_integration` matrix row removed (HAMCP-735,
  #742); the radio handlers in the Core drift inventory (HAMCP-770, #757).
- Integrity read: `configuration_integrity_analysis` `counts_only` and
  `group_by` (HAMCP-748, #739); `scripts.yaml`, includes and labeled keys
  (HAMCP-749, #738); UI template helpers from stored options (HAMCP-580,
  #749); device, area, floor and label targets as consumers (HAMCP-619,
  #743).
- Runtime evidence: trace-watch `path_filter` and `clear` (HAMCP-750, #740)
  and catch-up after a Core authority retirement (#747); `get_logbook`
  window split and `name_only` (HAMCP-751, #735); 7-day incident logs
  (#736).
- Load stalls: bounded `list_change_plans` and `GET /records` with no
  rebuild on the event loop (HAMCP-738, 705, #745); task store pages from
  its index (HAMCP-738, 760, #754); apply refused retryably in a Core
  restart window and prompt readback of observation-only children
  (HAMCP-742, 752, #760); opt-in compact `get_server_health` and narrower
  impact-analysis sanitizing (HAMCP-753, 754, #759); count-based tests, the
  house-scale fixture and the Evidence loop-block probe (HAMCP-759, 738,
  783; #733, #734, #751, #762).
- Security: provider reasons never carry part of a known secret (HAMCP-728,
  727, #746; D44); one known-secret set for every screen (HAMCP-726, #756);
  HAMCP-171 health verdict cache hardening (HAMCP-768, #761; D52).
- CI machinery: the Core-evidence retry per new reviewed binding and the
  publish summary digest (HAMCP-755, 324, #758), landed last and alone.
- Known limitations (release notes): HAMCP-779, 761, 788, 789, 790, 791,
  792, 793, 797, 798, 765 and 800; `list_change_plans` timing and
  `moved_candidates`; the records page after the first acknowledgement
  (D81b).
- Tool catalog unchanged: 118 tools (115 registered by Engineering and 3
  delegated reads).
- Rollback: restore the pre-deploy backup or VM snapshot to 2.4.2-beta.22
  (`v2.4.2-beta.22`, 01da738d); in-place downgrade is not supported (see
  the 2.4.2-beta.23 release notes, Rollback).

## 2.4.2-beta.22 - 2.17.1 hotfix: bounded governance read for `handoff_generation` (HAMCP-736) and no projection rebuild on approval-panel loads (HAMCP-739)

Builds on 2.4.2-beta.21 (2.17.0 build, HAMCP-709, #724). Items landed in
`release/2.17.1` through #726, #727 and #728. The release pull request #729
merged to `main` as 01da738d and bound the final head's integration review,
Evidence tier and release CI. Published as GitHub pre-release
`v2.4.2-beta.22` (tag object dd190bc4) on 2026-12-13 (22:00 CST,
2026-12-14 04:00 UTC). Accepted as installed (D37); its
installed-acceptance notes are carried into 2.18.

- Version materialized on `release/2.17.1`, created from `main` at
  284d0ea1, so item pull requests carry no version change. The release
  transition is from 2.4.2-beta.21 to 2.4.2-beta.22 (HAMCP-741, #727; owner
  decisions D32 and D33).
- `handoff_generation` no longer scans the governance plan history on the
  event loop (HAMCP-736, #726; D30, D31). It lists the 20 newest plans from
  the navigation index only while it is current, or loads the requested
  `change_plan_ids` directly, and loads at most 2 MiB of stored records. The
  `governance_plans` coverage row counts what it left out under new reasons
  (`governance_byte_budget`, `withheld_unsafe_record`,
  `governance_navigation_not_current`, `governance_projection_not_current`,
  `requested_plan_not_found`, `newest_plan_not_found`,
  `requested_plan_unreadable`, `newest_plan_unreadable`). A requested plan
  that was withheld, unreadable or over the budget is no longer also
  reported as "Requested change plan was not found".
- The approval panel's review inbox and review page no longer rebuild the
  plan projection index before they load (HAMCP-739, #728; D34). Every
  candidate is still validated through `_load_for_projection`. The
  stuck-records page and `list_change_plans` still rebuild it (HAMCP-738,
  2.18).
- Known limitations: `list_change_plans` is still about 45 s on a large
  house (HAMCP-738); a contract-v2 persistence-unsafe approval candidate
  still fails the panel page, as before (HAMCP-743); opening the approval
  inbox no longer quarantines corrupt records that are not approval
  candidates, which the startup background validation and health still
  detect.
- Tool catalog unchanged: 118 tools (115 registered by Engineering and 3
  delegated reads).
- Rollback: restore the pre-deploy backup or VM snapshot to 2.4.2-beta.21
  (`v2.4.2-beta.21`, 0b8dd9a4). No stored format changes; beta.22 writes
  nothing under `/data` that beta.21 does not already write.

## 2.4.2-beta.21 - 2.17.0 build, released and accepted with notes (HAMCP-709)

Builds on 2.4.2-beta.20 (2.16.0 build, HAMCP-637, #691). Every item pull
request into `release/2.17.0` merged (#694-#722) except B11 (HAMCP-711,
#713), which moved to 2.18 under D26. #698 merged to `main` and reached
`release/2.17.0` through the main-sync pull request #707. The release pull
request #724 merged to `main` as 0b8dd9a4 and bound the final head's
integration review, Evidence tier and release CI. Published as GitHub
pre-release `v2.4.2-beta.21` (tag object 0c509834) on 2026-12-13 (17:09
UTC). Accepted with notes after install (D30); the notes include slow
`handoff_generation` on a large house (HAMCP-736), the subject of the
2.17.1 hotfix. Found after D30: the installed acceptance's governed test
backup (item 12) failed pre-dispatch with `dispatch_authority_unavailable`
and created no backup. It is traced to HAMCP-739, also in 2.17.1: loading
the approval page rebuilt the plan projection index on the event loop,
the Home Assistant connection missed its heartbeat, Core authority retired,
and the apply ran inside that window. This is inferred from the code and
the owner's report that the page took over 40 s to load; it was not
measured.

- Version materialized on `release/2.17.0`, created from `main` at 1732732e,
  so item pull requests carry no version change. The release transition is
  from 2.4.2-beta.20 to 2.4.2-beta.21 (HAMCP-716, #699).
- Core 2026.12.2 bound in CI; support window: current 2026.12.2, rollback
  2026.12.1 (HAMCP-698, #695). Release readiness judges the Core evidence
  fixture at the Core the workflow runs (HAMCP-701).
- 2.16.0 acceptance fixes: pages sized to the reply ceiling (HAMCP-704);
  startup dependency build reads dashboards as `dependency_index`
  (HAMCP-703; breaking: the dependency dashboard `failed_item_count` now
  counts dashboards); config-entry reload lock key lower-cased (HAMCP-712); backup
  create reads inside the pre-dispatch window (HAMCP-713); refusal, bound and
  description fixes (HAMCP-707); `ha_search` provider disclosure (HAMCP-700);
  Core log colour codes stripped (HAMCP-706).
- Native-read gaps closed: `list_helpers`, `list_devices`, calendar and
  to-do fields, automation and scene config, assistant exposure,
  `render_template` arguments and condition test (new capability profile
  `core.template_condition`), `list_config_entries`, `list_blueprints
  include_used_by`, `get_overview include_entities` (HAMCP-676 to 681,
  683 to 686, 669, 710).
- 14 delegated reads retired (HAMCP-730) and the held-read canary removed
  (HAMCP-690). The catalog is 118 tools (115 registered by Engineering, 3
  delegated reads that stay until 2.18).
- First slice of the real-Core tool lane in CI (HAMCP-697).
- Release notes and acceptance contract: `V2_4_2_BETA21`. Rollback target is
  2.4.2-beta.20, by restoring the pre-deploy backup or snapshot; there is no
  in-place rollback. Finish or discard config-entry reload plans first.

## 2.4.2-beta.20 - 2.16.0 build, released and accepted with notes (HAMCP-637)

Builds on 2.4.2-beta.19 (2.15.0 build, HAMCP-608, #652). Every item pull
request into `release/2.16.0` merged (#654-#689). The release pull request
#691 merged to `main` as 487a5de1 and bound the final head's integration
review, Evidence tier and release CI. Published as GitHub pre-release
`v2.4.2-beta.20` (tag object 31c536b0) on 2026-12-11 (20:48 UTC). Accepted
with notes after install (D88).

- Version materialized on `release/2.16.0`, created from `main` at d2f636bc,
  so item pull requests carry no version change (HAMCP-659, #663). The
  release transition is from 2.4.2-beta.19 to 2.4.2-beta.20.
- Core 2026.12.0, then 2026.12.1, bound in CI; per-Core owner signing
  retired for CI (HAMCP-636, 653, 656, 663). Support window: current
  2026.12.1, rollback 2026.12.0.
- Native Core paths replace delegated ones: reload, Home Assistant restart
  and backup create (HAMCP-644); fan, power and helper controls
  (HAMCP-638); dashboard save (HAMCP-641); config-entry options and
  flow-helper search (HAMCP-643); dashboard reads and the skill library
  (HAMCP-640); YAML read (HAMCP-642); `render_template` (HAMCP-646).
- Twelve native tools added; ten delegated reads retired (HAMCP-652). The
  catalog is 133 tools (116 registered by Engineering, 17 delegated reads).
  Several delegated reads stay until 2.17 (HAMCP-652, D74, D81).
- Result-quality, completeness and bound disclosures (HAMCP-647, 648, 632,
  633, 634, 666, 601). Plans prepared before the upgrade for reload, restart,
  backup create, `control_fan`, `control_power` and `control_helper` must be
  planned again (HAMCP-644, HAMCP-638).
- Designs only for add-on management, E054 and radio health (HAMCP-649,
  650, 651; 2.17).
- Release notes and acceptance contract: `V2_4_2_BETA20`. Rollback target is
  2.4.2-beta.19, by restoring the pre-deploy backup or snapshot; there is no
  in-place rollback.

## 2.4.2-beta.19 - 2.15.0 build, all items landed (HAMCP-608)

Builds on 2.4.2-beta.18 (2.14.0 build, HAMCP-590, #627). Every item pull
request into `release/2.15.0` has merged. Published as GitHub pre-release
`v2.4.2-beta.19` on 2026-12-06 (23:57 UTC). The final release pull request
bound the Evidence tier log of the final release head.

- Version materialized on `release/2.15.0`, created from `main` at 9ef2a6b5,
  so item pull requests carry no version change. The release transition is
  from 2.4.2-beta.18 to 2.4.2-beta.19 (HAMCP-608, #629).
- Decision sheet answered "All as recommended" by Josh on 2026-12-05. Not
  landed: PR2a, the nine delegated fail-open guards ("Drop it"), and the
  ha-mcp 9.4.0 work, including PR2b ("Yes x 2"); ha-mcp stays on 9.2.0.
  HAMCP-601 and the HAMCP-530 build are not in this build.
- Core admission by capability for reads and readback-verified writes
  (HAMCP-603: #636, #644, #643, #649; ADR-025 supersedes ADR-007's
  exact-version rule). Dashboard reports gain the optional header keys
  `frontend_profile_basis` and `frontend_profile_core` (#644). An
  `input_text` settings update reads the state back; new client error
  `StateReadbackIncomplete` (#643).
- New native read-only tool `list_assistant_exposure` (HAMCP-600, #634).
- Personal data in reads (HAMCP-599, #641): `list_zones` returns
  coordinates and occupant ids, `list_todo_lists` up to 15 items per list,
  `get_overview` the location name, time zone and language; their trust
  profile ids move to `-v2`.
- Dependency analysis: over-bound path context digested and the fired bound
  named (HAMCP-609, 487, #642); exit values over 512 bytes digested
  (HAMCP-607, #638).
- Trace watches: `watch_notice` and a fixed-text push in the warning window
  and on lapse (HAMCP-610, #640); `retention.watch` on
  `list_automation_traces` (HAMCP-611, 504, #646).
- Apply verifier: action blocks to eight levels and the single and list
  forms Core accepts (HAMCP-612, #639).
- Integrity: stated coverage gap and service checks, new finding type
  `missing_service_reference` and the `service_name_check` block
  (HAMCP-579, #648, #650).
- Core's reason on a refused `render_template` and a rejected
  automation/script write (HAMCP-614, #645).
- Blueprint visibility refusal narrowed (HAMCP-584, #633); search shows a
  withheld automation's id unless the sanitizer changes it (HAMCP-598,
  #635).
- Audit: `get_audit_log` `export=true` (HAMCP-615, #637); optional
  `X-Session-Label` recorded as non-authoritative (HAMCP-602, #631).
- Startup refuses an all-digit `access_secret` (HAMCP-605, #630).
- Dashboard risk warning for a tile `toggle` feature (HAMCP-597, #632).
- `list_change_plans` builds only the rows a page holds (HAMCP-626, #647).
- Tool catalog: 130 tools (131 with `ha_config_get_yaml`), one more than
  2.4.2-beta.18; none removed or renamed.
- Rollback: restore the pre-deploy backup or VM snapshot to
  2.4.2-beta.18; see the 2.4.2-beta.19 release notes.

## 2.4.2-beta.18 - 2.14.0 build, all items landed (HAMCP-590)

Builds on 2.4.2-beta.17 (2.13.0 build, HAMCP-573, #598). Every item pull
request into `release/2.14.0` has merged. Published as GitHub pre-release
`v2.4.2-beta.18` on 2026-12-04 (02:30 UTC). The final release pull request
bound the Evidence tier log of the final release head.

- Version materialized on `release/2.14.0`, created from `main` at a1d317cb,
  so item pull requests carry no version change. The release transition is
  from 2.4.2-beta.17 to 2.4.2-beta.18 (HAMCP-590, #603).
- Decision sheet answered "Approve sheet as recommended" by Josh on
  2026-12-02. Not landed: the retirement of delegated twins at full parity
  (sheet B8). Josh chose to keep all nine B8 candidates in 2.14
  ("Qp 1"); the retirement goes to 2.15 under HAMCP-601. The HAMCP-530
  visibility policy is not built; only its design note landed.
- Landed, twelve native read-only tools: `list_scenes`, `list_labels`,
  `list_categories`, `list_groups` (HAMCP-591, 445, #607), `list_helpers`
  (#613), `list_dashboard_resources` and `get_assistant_exposure` (#614),
  `list_zones` and `list_todo_lists` (#616), `get_system_health` (#617),
  `get_overview` (#619) and `get_script_config` (HAMCP-592, #621). None
  applies ha-mcp's opt-in visibility filter (#622).
- Landed, native parity reads (HAMCP-592): entity registry lookup and the
  floors view (#610); device detail, filters and lookup (#612); structured
  history with `source="statistics"`, the `render_template` envelope
  (breaking: read `result`) and `list_services` paging (#615); automation
  trace paging, sections and entity ids (#618); `get_blueprint` parsed
  fields in `metadata` (#623); native stored script dependency reads (#621).
- Landed: `get_entity` lists and `get_automation_config` enrichment
  (HAMCP-582, #620); `get_dashboard_config` `view` and `card_path` slices
  (HAMCP-594, #609); Alarmo reads bound to reply shapes, not one Alarmo
  release (HAMCP-463, #604); `get_state_runs` first-slice fix, the
  `drop_snapshots` audit parameter, persisted `stuck` with `stuck_basis`,
  and `approval_effect` (HAMCP-576, 585, 595, 574, #608).
- `ha_search` adds the `not_searched` code `body_id_withheld`: the number of
  automation and script file items whose id or key was withheld (counted in
  items; `body_not_read` counts entities) (HAMCP-596).
- Security fixes: a refusal with more than one validation error no longer
  writes the raw arguments to the audit (HAMCP-582, #620); dependency
  analysis output passes the strict sanitizer (HAMCP-592, #621; known
  issue: no known secrets or length bound at that exit yet, HAMCP-607);
  `get_blueprint`'s file text passes the strict sanitizer (HAMCP-592, #623).
- Docs and tests only: the capability-compatibility design (HAMCP-156),
  the `caller_id` disclosure (HAMCP-575) and the UI template helper named
  gap (HAMCP-580) (#601); tests and tooling HAMCP-587, 588, 589 and 593
  (#602); Class A parity matrices (#606); visibility disclosure (#622);
  the HAMCP-530 native visibility policy design note (sheet B7, #624).
- CI: digest-verified cache and bounded retries for pinned public reads
  (HAMCP-586, #611).
- Tool catalog: 129 tools (130 with `ha_config_get_yaml`), 12 more than
  2.4.2-beta.17; none removed.
- Rollback: restore-first to 2.4.2-beta.17; no new stored shape. See the
  release notes.

## 2.4.2-beta.17 - 2.13.0 build, all items landed (HAMCP-573)

Builds on 2.4.2-beta.16 (2.12.0 build, HAMCP-549, #572). Every item pull
request into `release/2.13.0` has merged. Published as GitHub pre-release
`v2.4.2-beta.17` on 2026-12-02 (05:26 UTC). The final release pull request
bound the Evidence tier log of the final release head.

- Version materialized on `release/2.13.0`, created from `main` at 3cbbda7f,
  so item pull requests carry no version change. The release transition is
  from 2.4.2-beta.16 to 2.4.2-beta.17 (HAMCP-573, #580).
- Landed: `ha_search` matches automation and script bodies natively from
  the configuration files as saved, on the add-on's read-only configuration
  mount, and scenes from Core states and the registry; the ha-mcp
  automation, script and scene sub-calls are no longer called, with no
  fallback. `!secret` and `!env_var` names are matchable, their values never
  are; numeric body values are searchable again. New closed codes
  `body_source_failed`, `body_not_read` and the warning
  `config_files_differ`; the `automation_subcall_incomplete`,
  `script_subcall_incomplete` and `scene_subcall_incomplete` reasons no
  longer occur (`helper_subcall_incomplete` still can).
  Blueprint instances whose visibility depends on a withheld value, or
  whose blueprint carries a withheld visibility declaration, are refused as
  `blueprint_refused` (HAMCP-537, #577 design, #588 reader, #593 wiring).
- Landed: client-facing `FailureResponse.error` is a closed set of
  Engineering class names, `InvalidRequest` or `InternalError`; failure
  categories are snake_case; details carry `reason` instead of
  `exception_type`; timestamps accept up to six fraction digits (HAMCP-570,
  #586, #590).
- Landed: `get_entity` local-time copies and `home_assistant_timezone`;
  `get_automation_config` by entity_id, in the structured envelope, with a
  marked cut for an oversized configuration (HAMCP-541, #595); the
  field-parity matrix for pairs 1 and 2 (HAMCP-541, #587, tests only).
- Landed: `set_automation_trace_watch` `remove` with `drop_snapshots: true`
  deletes that watch's own held snapshots (Engineering-local only,
  audited); watch rows and health flag stuck watches (HAMCP-389, #596).
- Landed: `configuration_integrity_analysis` checks scripts and YAML
  template entities for missing entities (HAMCP-482, #585).
- Landed: dashboard integrity analysis and automation baseline capture
  handle 10,000-entry inventories through projected reads (HAMCP-307,
  #581).
- Landed: `get_audit_log` reads past one rotation, with the summary `scope`
  `retained_audit_files` and a `read_busy` `audit_log_rotating` refusal
  (HAMCP-555, #591).
- Landed: `get_logbook(name=...)` also matches rows by their own line name;
  the `name_matched_no_entity` refusal no longer occurs (HAMCP-577, #592).
- Landed: `entity_category` on `list_entity_registry` rows (HAMCP-578,
  #594).
- Landed fixes: history slices keep a state exactly 1 ms before a slice
  start, with version 2 cursors (HAMCP-565, #583) and descriptions that
  state the extra reads (HAMCP-583, #589); a caller's cancellation is no
  longer an upstream `internal_error` (HAMCP-568, #582); a snapshot stored
  and evicted in one poll is listed once in the capture audit (HAMCP-566,
  #584).
- Landed, tests and CI only: read-coverage citations by file and unique
  anchor (HAMCP-567, #576); committed Core evidence pinned to the journal
  (HAMCP-571, #584); a closed publication skip for a moved-base merge with
  no release transition (HAMCP-572, merged to `main` by #578 (877824fb) and
  brought into `release/2.13.0` by #579 (02d35df2)).
- The catalog is unchanged: 117 tools, or 118 with the optional
  `ha_config_get_yaml`: 91 Engineering and 26 delegated, or 27.
- Not in this release, as in the release notes: HAMCP-445, 530, 430, 487
  and the Class B native reads (2.14); HAMCP-579, 576, 584 and 585 (2.14
  rows); HAMCP-580 (unscheduled); the held items HAMCP-544, 538, 540 and
  529.
- `V2_4_2_BETA17` release notes and acceptance contract completed, except
  the Evidence binding and the acceptance stages 1 to 3, which the final
  release pull request completes (HAMCP-573).
- Rollback: restore the pre-deploy full Home Assistant backup or VM
  snapshot, which returns 2.4.2-beta.16; no in-place downgrade.

## 2.4.2-beta.16 - 2.12.0 build, all items landed (HAMCP-549, HAMCP-569)

Builds on 2.4.2-beta.15 (2.11.0 build, HAMCP-526, #549). Every item pull
request into `release/2.12.0` has merged. Published as GitHub pre-release
`v2.4.2-beta.16` on 2026-11-29 (21:46 UTC). The final release pull request
bound the Evidence tier log of the final release head.

- Version materialized on `release/2.12.0`, created from `main` at eaa79b1d,
  so item pull requests carry no version change. The release transition is
  from 2.4.2-beta.15 to 2.4.2-beta.16 (HAMCP-549, #552).
- Landed: the new read-only tools `get_statistics` (recorder long-term
  statistics, #558) and `get_state_runs` (time in given states over a long
  window, #563), sharing one set of read slots (HAMCP-547). The catalog is
  117 tools, or 118 with the optional `ha_config_get_yaml`: 91 Engineering
  and 26 delegated, or 27.
- Landed: the three trace gets default to a compact summary view;
  `view="full"` returns the 2.11.0 body byte for byte (HAMCP-446, #557).
- Landed: trace watches last 1 to 2,160 hours, 168 by default, with a
  scaled expiry warning, `watch_notice`, and a failure-protecting eviction
  order (HAMCP-546, #564); `include_condition_failures` on
  `set_automation_trace_watch` captures condition-blocked runs (HAMCP-546,
  #567). Using the flag changes what a downgrade to 2.11.0 keeps; see the
  release notes' Rollback.
- Landed: paging for `search_services`, `get_unregistered_entities`,
  `list_change_plans`, `get_backup_inventory` and `list_dashboards`; an
  invalid cursor on any paged tool is refused before dispatch, and audit
  records hold `<name>_present`, never the cursor (HAMCP-528, #565).
- Landed: `get_helper_settings` reads stored timers and counters; `domains`
  grows from six to eight values (HAMCP-551, #556); page reasons follow the
  page's rows (HAMCP-543, #553).
- Landed: `get_audit_log` refusals are structured failures (`isError`
  false, `success` false, closed `error_code`) and audited with that code
  (HAMCP-535, #560).
- Landed: dashboard analysis applies the default rules on Core 2026.11.0
  and 2026.11.3 from a reviewed frontend 20261028.4 profile (HAMCP-444,
  #559).
- Landed: governed edits for `counter`, `input_button`, `input_datetime`,
  `input_select`, `input_text` and `timer` helpers, dormant: refused with
  `pending_signed_registry_admission` until the owner signs the new profile
  (HAMCP-346 increment 1, #555).
- Landed: governed dashboard edits up to 55,000 bytes, with the plan-store
  bounds refused by name as `CONFIGURATION_VALIDATION_FAILED` (HAMCP-548,
  #561); undo plans bound to the verified fingerprint, refusing
  `CONFIGURATION_CONFLICT` when the target changed (HAMCP-563, #566).
- Landed fix: an oversize `get_history` reply redacts a configured secret
  path like the other branches (HAMCP-539, #554).
- Test-only: HAMCP-209 check masks (HAMCP-562, #562).
- `release/2.12.0` merges `main` (#551) and states the catalog counts in
  `TOOL_AUDIT.md`, pinned by a test (IR-2120-001, #568); docs and one test,
  no runtime change.
- Landed: the signing-readiness lane `storage_helper_configuration` for the
  HAMCP-346 helper profile on Core 2026.11.0 and 2026.11.3; lane scripts, CI
  mappings and tests only, no runtime change; CI reports the group as
  WITHHELD until signed (HAMCP-552, #569).
- Not in this release, as in the release notes: the owner's signing of the
  new helper profile (Josh's own action), HAMCP-554 (a 2.13 design), and,
  planned for 2.13.0, HAMCP-565, 568 and 540.
- `V2_4_2_BETA16` release notes and acceptance contract completed, except
  the Evidence binding and the acceptance stages 1 to 3, which the final
  release pull request completes (HAMCP-569).
- Rollback: restore the pre-deploy full Home Assistant backup or VM
  snapshot, which returns 2.4.2-beta.15; no in-place downgrade.

## 2.4.2-beta.15 - 2.11.0 build, items landed (HAMCP-526, HAMCP-532)

Builds on 2.4.2-beta.14 (2.10.0 build, HAMCP-500, #522). Every item pull
request into `release/2.11.0` has merged. Published as GitHub pre-release
`v2.4.2-beta.15` on 2026-11-28 (22:10 UTC). The final release pull request
bound the Evidence tier log of the final release head.

- Version materialized on `release/2.11.0`, created from `main` at 54627e35,
  so item pull requests carry no version change. The release transition is
  from 2.4.2-beta.14 to 2.4.2-beta.15 (HAMCP-526, #524).
- Landed: list paging for `search_entities`, `list_automations`,
  `list_devices`, `list_entity_registry` and `list_execution_tasks`
  (`cursor`, `has_more`, `next_cursor`, `page_limit_reason`), bare-object
  list bounds, a 24000-character compact integrity page, and the
  reconciliation audit bound in tests (HAMCP-425, 432, 492, 359, #537).
- Landed: `get_history_slices` reads Core natively, one
  `GET /api/history/period/<start>` per slice, with read slots and the new
  retryable `read_busy`; it no longer dispatches the delegated
  `ha_get_history` tool, which stays a delegated read; the gateway
  `history_reader` and the `history_slice_read` audit event are removed,
  with no fallback; older cursors are stale (HAMCP-511, 527, 513, 517,
  #542).
- Landed: the new read-only tool `get_helper_settings` for UI-created input
  helpers' stored settings (HAMCP-519, #545). The catalog is 115 tools: 89
  Engineering and 26 delegated.
- Landed: `get_audit_log` `summary=true` (HAMCP-518, #534).
- Landed: native search area modes list states only, closed
  `metadata.warning_codes`, `body_numeric_query` wording and engine cleanup
  (HAMCP-522, 523, 525, 520, #532); native dashboard search and flow-helper
  `entry_id` (HAMCP-447, #544).
- Landed: trace watches share one connection, report skip reasons and
  evict churning watches (HAMCP-431, 524, 389, #535).
- Landed: dashboard edits refuse credentials before any write
  (`dashboard_contains_prohibited_sensitive_data`; HAMCP-477, #543), and
  dashboards too large to read or read back refuse exactly
  (`UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE`; HAMCP-273, 291, #547). No limit
  was raised.
- Landed: plan effect data withholds credentials, and every effect digest
  is an HMAC. Stored helper plans from earlier versions whose effect list
  has entries are removed at the first start, applied ones included;
  mid-apply or mid-rollback plans are deferred. Re-plan after an upgrade and
  after a restart (HAMCP-542, #546).
- Landed: governed undo for `input_boolean` and `input_number` helpers
  (HAMCP-531, #539); the created-object rollback plan form, script-only
  evidence gaps and the dependency cap (HAMCP-378, 394, 429, #541).
- Landed fixes: `ha_eval_template` completeness (HAMCP-512, #533), the
  provider named in Core-unavailable refusals (HAMCP-514, #536), collision
  reporting (HAMCP-515, #538), fixed gateway readers without a parent
  request (HAMCP-510, #527), JSON exponent overflow (HAMCP-471, #528), the
  condition-stop step (HAMCP-321, #529) and batch lifecycle reasons
  (HAMCP-495, #530, #531).
- Landed on `main` and merged into `release/2.11.0`: merge provenance
  accepts passing dispatch `validate` checks (HAMCP-521, #525, #540).
- Design only: governed edits for more helper types (HAMCP-346, #526).
- Not in this release, as in the release notes: planned for 2.12.0,
  HAMCP-444, 346 (increment 1), 446, 546, 547, 548, 528, the history
  oversize-path redaction of 539, 533, 535 and 543; planned for 2.13.0,
  HAMCP-445, 530, 537 and 541, with 544, 529, 538 and 540 held for 2.13.0;
  not yet scheduled, HAMCP-534, 536 and 545; deferred, HAMCP-516. HAMCP-486
  was withdrawn and closed.
- `V2_4_2_BETA15` release notes and acceptance contract completed, except
  the Evidence binding and the acceptance stages 1 to 3, which the final
  release pull request completes (HAMCP-532).
- Rollback: restore the pre-deploy full Home Assistant backup or VM
  snapshot, which returns 2.4.2-beta.14; no in-place downgrade.

## 2.4.2-beta.14 - 2.10.0 build, in progress (HAMCP-500)

Builds on 2.4.2-beta.13 (2.9.1 build, HAMCP-455, #500). In progress: items
land through reviewed pull requests into `release/2.10.0`, and the final
release pull request completes this entry.

- Version materialized on `release/2.10.0`, created from `main` at f48c6fb9,
  so item pull requests carry no version change. The release transition is
  from 2.4.2-beta.13 to 2.4.2-beta.14.
- Landed: `get_history` and the incident activity reads (history and
  logbook) now send an end time (HAMCP-502, #505). Without one, Core
  ends the window a day after its start, so a read over 24 hours returned
  only its first day and read complete. The 168 hour limit is unchanged.
  The same pull request makes three related reads say what they miss:
  - `get_history` with `minimal=False` sends `significant_changes_only=0`,
    so attribute-only changes are returned; a minimal read sends `1`
    explicitly. The incident history read sends `1`, and its coverage row
    says so.
  - The incident `automation_reliability` row is partial when the
    reliability bundle is partial or the trace read is incomplete, and
    names the limitations. A missing bundle still reads failed.
  - `get_error_log` reports `system_log_retention_unknown` when Core's
    system log holds 50 or more entries (its default ring size), since
    older entries may have been evicted. A lower configured ring size
    cannot be detected.
- Landed: the Core 2026.11.3 must-carry (HAMCP-462, #508). The
  recorder entity filter, configuration-definition schemas and naming
  mirrors are pinned to Core 2026.11.3; the signed Core registry trust root
  is copied at sequence 19, which signs 2026.11.3 with the same 38 profiles
  as 2026.11.0; and the support window rotates to 2026.11.3 current and
  2026.11.0 rollback, with the Core candidate empty.
- Native search (HAMCP-481, built as HAMCP-501; plan approved 2026-11-25).
  The tool keeps the name `ha_search`.
  - Landed inert, so at W1 no tool imported it: the scoring port (W1, #506).
  - Landed inert: the fixed Core reads (W2, #507).
  - Landed inert: the engine (W3, #513).
  - Landed inert: the page readers (W4, #516). W6 fixed their page check,
    which refused every page under the live unified descriptor.
  - Landed: the `ha_search` cutover (W6, #517). `ha_search` is now a native,
    read-only Engineering tool with the same name and arguments, plus one
    sentence appended to the `search_types` description. The delegated 9.2.0
    `ha_search` is internal-only: it is never listed (no
    `ha_mcp__ha_search`) and serves only the fixed sub-call pages, under its
    own Core requirement. Automation, script and scene body matches come from
    ha-mcp's scrubbed sub-call; native search reads no automation, script
    or scene configuration.
    A numeric-like query, or a scrub not shown clean, withholds body matching
    for that bucket (`body_numeric_query`, `body_scrub_degraded`,
    `body_scrub_unverified`). A page too large for the reply bound is re-read
    at a smaller size (150, 30, 6, then 1 rows). The catalog is 114 tools
    (88 Engineering, 26 delegated).
  - Landed: component-route parity (W6b, #519). Entity rows carry the
    composed device and entity `name`; exact and fuzzy matching use the
    component's scored texts (name, aliases, labels, device texts, area,
    floor) and tier scorer (100, 80, ratio of at least 70), retiring BM25 and
    the typo fallback; the state filter runs before paging. Every entity
    search now reads the device registry. Supersedes #518.
  - Landed: the native search design doc update (W7, #520). Revision 5 of
    `docs/HAMCP_481_NATIVE_SEARCH_DESIGN.md` marks native search
    implemented in 2.10.0 and adds the implementation record (§10). Docs
    only.
- Landed: the Core-evidence workflow takes its pull request acceptance
  target from the support window's current Core, 2026.11.3, instead of a
  fixed 2026.11.0 (HAMCP-505, #514). CI scripts and tests only; no runtime
  change.
- Landed: `configuration_integrity_analysis` gives each dynamic finding its
  own `finding_id` (HAMCP-490, #510). Two references at one path that differ
  in evidence used to share one ID, so compact rows repeated. The first
  finding at a path keeps its old ID. The same pull request labels
  `unresolved_dynamic_reference_count` in `counter_semantics` as counted
  before the severities filter (HAMCP-491); its value is unchanged.
- Added 2026-11-25 (Josh's approval relayed by the architect) and landed:
  Core trace retention in reliability analysis and the trace watch
  retention-gap counter (HAMCP-503 TB-1 and TB-3, #509).
- Landed: summary root causes in `automation_reliability_analysis` and
  the batch digest carry `affected_step` (HAMCP-493, #511). A concurrency
  rejection names its step only on its trace evidence, so the summary takes
  it from there. A disabled automation's group reports `current_state`
  `disabled` instead of null. Standard and evidence groups are unchanged.
- Landed: `get_server_health` reports the running build (`server.build_sha`,
  `server.build_dirty`), and `release_registry` reports `last_refresh_at` and
  `refresh_interval_seconds` (HAMCP-497, #512). A Core-bound call refused
  during a Core restart window, while admitted authority is re-verified, is
  now retryable and names the window (`core_authority_recovering`); every
  other `CoreCapabilityUnavailable` is unchanged (HAMCP-498, #512).
- Landed: bounded reads say they are bounded (HAMCP-508 SI-1 to SI-7, #515).
  SI-1 to SI-4, SI-6 and SI-7 add output keys only; none is removed. SI-5 is
  a breaking output change.
  - `list_automations`, `list_devices` and `list_entity_registry` keep their
    default page of 100 and add `returned`, `total` (every match) and
    `truncated`.
  - Incident correlation: history rows past 500 and logbook rows past 300 per
    entity, trace service calls past 20 and reliability findings past 100
    make their row partial, with `items_withheld` and a limitation; rows that
    are not records are counted in `items_malformed`. Coverage rows add
    `warnings_omitted` and `coverage_limitations_omitted`.
  - `entity_dependency_analysis`: a group or template walk stopped at 500
    makes the result partial and names `indirect_dependency_limit_exceeded`
    (`pagination.total_complete` false); `unresolved_dynamic_reference_count`
    counts every in-scope reference, with the ones past 10 in
    `unresolved_dynamic_reference_withheld`.
  - **Breaking (SI-5):** `list_automation_traces` returns an object, not a
    bare list: `traces` (the unchanged headers), `returned`,
    `source_truncated` and `retention`. `retention` says the list is Core's
    stored trace ring (default 5 per ring, overridable per automation), so
    older runs are not listed, and `ring_full` is true when a ring holds at
    least the default cap. Clients that read the list must read `traces`.
- New in-progress `V2_4_2_BETA14` release notes and acceptance contract
  (HAMCP-500, #504), and their item rows (HAMCP-509, #521).
- Not in this build: object lifecycle, response compaction, history paging,
  plan withdraw, list paging, trace-watch renewal and the dashboard items
  (planned for 2.11); the ha-mcp visibility filter for native search
  (HAMCP-499); the HAMCP-293 risk lowering (HAMCP-486); and the HAMCP-474 D1
  relabel (HAMCP-487). Native search defers: dashboard and helper identity
  (HAMCP-447); a fail-closed refusal for the other fixed readers with no
  parent request (HAMCP-510); an engine cleanup after W6b (HAMCP-520); the
  disclosed body-match residuals (non-scalar and bool secrets, YAML-mode
  dashboards, no inf/nan arm); and the helper sub-call still opening and
  aborting options flows upstream, as before (HAMCP-233). The design doc
  also keeps as later work: native helper reads that replace the helper
  sub-call (HAMCP-484), an `entity` value for `search_types` (HAMCP-485),
  and `include_config` bodies, withheld until a redaction design exists
  (HAMCP-454).
- Rollback: pending; stated by the final release pull request.

## 2.4.2-beta.13 - 2.9.1 build, in progress (HAMCP-455)

Builds on 2.4.2-beta.12 (2.9.0.1 hotfix, HAMCP-470, #488). In progress: every
item has landed in `release/2.9.1`; the final release pull request completes
this entry with its Evidence and release CI.

- Version materialized on `release/2.9.1` at its catch-up with `main`
  (b4dd3da3), so item pull requests carry no version change. The release
  transition is from 2.4.2-beta.12 to 2.4.2-beta.13.
- Landed, tooling and tests only: the version-gate lint (HAMCP-456, #487)
  and release tooling (HAMCP-458, #486).
- Re-scoped 2026-11-23 to audit-driven read fixes. Landed:
  - `configuration_integrity_analysis` compact detail level and `severities`
    filter, bound to the cursor (HAMCP-473, #492).
  - `get_audit_log` pages to the response limit with a `_page` trailer and a
    signed `cursor` (HAMCP-475, #493).
  - New read-only `get_automation_run_counts` (HAMCP-476, #498). Engineering
    tools: 86 to 87.
  - `automation_reliability_batch_analysis` names limited sources and
    carries root-cause detail (HAMCP-474 D5 and D6, #497). D1 is deferred to
    HAMCP-487.
  - Exact automation update plans add reasons that name what changed; the
    legacy level is kept (HAMCP-293, #494). A lowering rule is HAMCP-486.
  - The dashboard update review projection keeps in-bound strings whole
    (HAMCP-292, #495).
  - The native search design, docs only (HAMCP-481, #491). HAMCP-472 moved
    to native search; the build is next-release work.
- `V2_4_2_BETA13` release notes and acceptance contract. Evidence tier
  pending.
- Rollback: restore the pre-deploy backup or the VM 400 snapshot, which
  returns 2.4.2-beta.12 (`v2.4.2-beta.12`, b4dd3da3).

## 2.4.2-beta.12 - 2.9.0.1 hotfix: lifecycle add-on identity read on ha-mcp 9.2.0 (HAMCP-470)

Builds on 2.4.2-beta.11 (2.9.0, #481). In progress: its items land in
`release/2.9.0.1`; the final release pull request completes this entry with
its Evidence and release CI.

- Version materialized at the base of `release/2.9.0.1` (`main` at
  23c5c429), so item pull requests carry no version change. The release
  transition from 2.4.2-beta.11 is to 2.4.2-beta.12.
- Exact `V2_4_2_BETA12` release notes and acceptance contract. Evidence tier
  pending.

## 2.4.2-beta.11 - 2.9.0 build: ha-mcp 9.2.0 only, dispatch-scoped lifecycle catalog, replaced upstream warnings (HAMCP-436, HAMCP-437, HAMCP-464)

Builds on 2.4.2-beta.10 (HAMCP-401, #452). In progress: every item has
landed in `release/2.9.0`; the final release pull request completes this
entry with its Evidence and release CI.

- Version materialized at the base of `release/2.9.0` (`main` at
  6449c7b3), so item pull requests carry no version change. The release
  transition from 2.4.2-beta.10 is to 2.4.2-beta.11.
- **Only ha-mcp 9.2.0 is admitted** (HAMCP-437 I2a-D, #479). The other
  registry rows (7.14.1 through 9.1.2) and their packaged policies are
  deleted. Older releases are refused through the existing unknown-version
  path, before dispatch. Backup on 9.2.0 stays held (HAMCP-381). Keep the
  ha-mcp add-on's auto-update off.
- **Dispatch-scoped lifecycle catalog** (HAMCP-436, E022, #453). Exact
  contracts are required only for the tools lifecycle and backup dispatch;
  other descriptor drift (on 9.2.0, `ha_config_set_helper`) is recorded in
  lifecycle health, not rejected.
- **Upstream warnings replaced** (HAMCP-464, #477). On five 9.2.0 reads
  (overview, state, todo, zone, floors and areas) upstream warning text is
  replaced by `upstream_warning_replaced`, counted, and the read reports
  `partial`.
- **9.2.0 read fixes.** Full-detail `ha_get_overview` rows keep `entity_id`
  (HAMCP-439, #463); `ha_search` `result_fields` keys are admitted
  (HAMCP-441, #464).
- **Cleanup** (HAMCP-437 I2a-T to I2f-2: #459, #460, #461, #462, #465, #466,
  #467, #468, #471, #473, #474, #475, #476). Tests, CI lanes, workflows,
  bindings, fixtures and historical docs that served older releases are
  moved onto 9.2.0 or retired. The CI trust root moves to Core registry
  sequence 18. CI's in-place rollback lane is retired (HAMCP-405).
- **Core evidence** (HAMCP-443, #469, #472, #478): the lane-groups job
  proves all 19 groups, and the round-8 known red is retired.
- No landed item states a public schema, tool registration or
  persisted-format change.
- Exact `V2_4_2_BETA11` release notes and acceptance contract, with the
  2.9.0 live acceptance and its expected results. Evidence tier pending.
- Rollback: no in-place rollback. Restore the pre-deploy full backup or the
  VM 400 snapshot, which returns 2.4.2-beta.10 with ha-mcp 9.2.0.

## 2.4.2-beta.10 - 2.8.0 build, in progress (HAMCP-401)

Builds on 2.4.2-beta.9 (HAMCP-371, #444). In progress: items land through
reviewed pull requests into `release/2.8.0`, and the final release pull
request completes this entry.

- Version materialized at the base of `release/2.8.0` (`main` at
  02b8f013), so item pull requests carry no version change. The release
  transition from 2.4.2-beta.9 is to 2.4.2-beta.10.
- Landed: none yet. HAMCP-401 Phase 1 (governed lifecycle on ha-mcp 9.2.0)
  with HAMCP-400 (the provider_held refusal category) is in progress on its
  own branch.
- New in-progress `V2_4_2_BETA10` release notes and acceptance contract.
- Rollback: pending; stated by the final release pull request.

## 2.4.2-beta.9 - 2.7.0 build, in progress (HAMCP-371)

Builds on 2.4.2-beta.8 (HAMCP-332, #438). In progress: items land through
reviewed pull requests into `release/2.7.0`, and the final release pull
request completes this entry.

- Version materialized at the base of `release/2.7.0` (`main` at
  e741f2ed), so item pull requests carry no version change. The release
  transition from 2.4.2-beta.8 is to 2.4.2-beta.9.
- Landed: none yet. HAMCP-371 (ha-mcp 9.2.0 admission, with the HAMCP-374
  per-read real-output replay) is in progress on its own branch.
- New in-progress `V2_4_2_BETA9` release notes and acceptance contract.
- Rollback: pending; stated by the final release pull request.

## 2.4.2-beta.8 - 2.6.0 build, in progress (HAMCP-354)

Builds on 2.4.2-beta.7 (HAMCP-331, #383). In progress: items land through
reviewed pull requests into `release/2.6.0`, and the final release pull
request completes this entry.

- Version materialized on `release/2.6.0` in the catch-up with `main`
  through #413, so item pull requests carry no version change. From
  2.4.2-beta.7 the release transition refuses `2.6.0-beta.1`; Josh chose
  2.4.2-beta.8.
- Landed: HAMCP-149 (#396), HAMCP-104 Slice A (#398), HAMCP-294 (#397),
  HAMCP-267 (#400), HAMCP-296 (#401), HAMCP-229 (#402), HAMCP-143 (#412),
  HAMCP-337/HAMCP-338 (#411).
- New in-progress `V2_4_2_BETA8` release notes and acceptance contract.
- Rollback: pending; stated by the final release pull request.

## 2.4.2-beta.7 - 2.5.0 build: ha-mcp 9.1.0, no redirects, secret-path containment, Marketplace read (HAMCP-331)

Builds on 2.4.2-beta.6 (HAMCP-304, #373). Every item landed through its own
reviewed pull request into `release/2.5.0`; the version was materialized once
at the branch base because the release transition refuses
`2.4.2-beta.6 -> 2.5.0-beta.1`. Deploy Engineering on ha-mcp 8.5 first,
verify, and only then update the app to 9.1 (release notes, Deploy order).

- HAMCP-319 Phase 2 (#385, #404, #405, #406 with #407, #408): ha-mcp 9.1.0
  admitted side by side with 8.5.0, only on an `upstream_dashboard_mcp_url`
  ending exactly in `/catalog/full`; a legacy value is refused before any
  list (`upstream_catalog_mode_unadmitted`,
  `upstream_catalog_selector_invalid`). Used tools are bound exactly on
  9.1.0; catalog order is informational there.
  - Redirects are refused on every ha-mcp connection, 8.5.0 included
    (`upstream_redirect_refused`, zero requests to the destination). A URL
    that relied on a redirect must be set to the exact endpoint.
  - `ha_get_device` withholds Thread credentials and non-IP addresses; on
    8.5.0 its output is also reduced (Thread `ip_addresses`, unknown nested
    keys, closed warning codes, `registry_pair_withheld`,
    `registry_identity_withheld`).
  - `thread_credential` keys are redacted on every surface; 8.5.0 dashboard
    getter drift is refused (`upstream_runtime_contract_mismatch`).
  - 9.1 parity differences are disclosed; typed write records keep their
    recorded upstream contract after rollback.
- HAMCP-288 (#387, #403): Engineering never returns the ha-mcp secret path;
  `get_incident_logs` withholds the ha-mcp app's log source
  (`upstream_secret_path_source_withheld`); configuration refuses
  separator-only and percent-encoded route-word-only secret paths. LAN
  listener finding and rotation runbook under `docs/evidence/hamcp288/`.
- HAMCP-290 (#409): new Engineering-owned `get_marketplace_inventory`
  (installed repositories, paged, sanitized); delegated `ha_get_hacs_info`
  retired on every release. Its `core.marketplace_read` profile ships
  unsigned, so no Marketplace read is available on any Core until it is
  signed after 2.5.
- HAMCP-327 (#386, folds in HAMCP-301): `control_helper` asks
  (`confirmation_required`, `evidence_unavailable`) instead of acting without
  safety evidence; partial coverage is established evidence with gaps
  disclosed.
- HAMCP-309 Part 3 (#384, scripts only): the Core release order guard
  compares only official stable records.
- HAMCP-278 done; HAMCP-279 is CI-only and pending live proof.
- Tool counts: 82 Engineering tools (81 before); 109 with 9.1.0 as the
  newest reviewed release, 110 on the 8.5.0 capture with the YAML reader on.
- No storage format, approval or write change, and no unreviewed provider
  fallback. The one reviewed fallback is HAMCP-290's dormant
  Marketplace-to-HACS protocol fallback: only on an exact `unknown_command`,
  `hacs/repositories/list` on the same connection, reported as
  `fallback_occurred`, unused until `core.marketplace_read` is signed.
  Rollback to 2.4.2-beta.6 is safe after returning the app to 8.5.0 without
  `/catalog/full`; it loses HAMCP-288 containment and restores
  `ha_get_hacs_info`.

## 2.4.2-beta.6 - Prohibited plans and approval kind project correctly (HAMCP-304, HAMCP-305, HAMCP-312)

Builds on 2.4.2-beta.5 (HAMCP-318, #376). No tool, input schema, route,
provider, signed profile, contract fingerprint, persisted format, add-on
option, approval/apply/dispatch rule or Home Assistant write change.

- HAMCP-304: governance inspection recognizes the stored approval kind
  (`apply`, `rollback`) instead of showing `unrecognized_value`, and a
  never-approvable prohibited contract-v3 operational plan accepts exactly
  its own operation's creation event, so it no longer projects as an
  `approval_sequence_inconsistent` failure. Acknowledgements bound to the
  pre-fix view stay acknowledged on unchanged records through a lazy,
  never-stored fallback.
- HAMCP-305 (development only): the `check.ps1` `sk-` secret pattern is
  case-sensitive, token-bounded and needs a key-like body, so the ADR-012
  filename no longer matches.
- HAMCP-312 (tests only): the two superseded reviewer probes assert the
  owner decisions instead of running as expected failures.
- New exact `V2_4_2_BETA6` release notes and read-only acceptance contract.
- Rollback to 2.4.2-beta.5 is safe (same storage contracts).

## 2.4.2-beta.5 - Image trust store refresh for GHSA-6q48-6c7w-9gw2 (HAMCP-318)

Builds on 2.4.2-beta.4 (HAMCP-310, #371). No application source, tool, input
schema, route, provider, signed profile, contract fingerprint, persisted
format, Python lock, add-on option or Home Assistant write change.

- Both Docker stages move to `python:3.12-slim` index `4840d514` (Python
  3.12.16, Debian 13.7). Its `ca-certificates` 20250419+deb13u1 removes
  `emSign ECC Root CA - G3` and Comodo `AAA Certificate Services`, the roots
  above the compromised eMudhra intermediates; aiohttp uses this system store.
- New `installer.lock` replaces the base's pip 25.0.1 with one hash-pinned
  pip 26.2.2 wheel, installed index-free before the runtime lock;
  `installer_version` is 26.2.2 and pip stays out of the runtime lock.
- The base's Debian 13.7 point updates are carried and disclosed per platform
  in `docs/evidence/hamcp318/`, with the CA bundle diff and a TLS probe: the
  incident test chains are rejected and GitHub still connects.
- New exact `V2_4_2_BETA5` release notes and read-only acceptance contract.
- Rollback to 2.4.2-beta.4 is safe (same storage contracts).

## 2.4.2-beta.4 - Mid-sequence condition steps are causal helper reads (HAMCP-310)

Builds on 2.4.2-beta.3 (HAMCP-311, #366). No tool, input schema, route,
provider, signed profile, contract fingerprint, persisted format, dependency,
add-on option or Home Assistant write change.

- A step carrying `condition`, `and`, `or` or `not` inside an action
  sequence (Home Assistant's check-condition action) now gives its entity
  reads the condition relation of its position (`condition`,
  `choose_condition` or `repeat_condition`) instead of the non-causal
  `action_target`. This applies at any depth: top-level and legacy `action`,
  choose sequences and `default`, if `then`/`else`, `parallel`, nested
  `sequence`, repeat sequences, scripts and blueprint inputs.
- A helper read only by such a step is now `exact_dependency`, its
  automation is a `referenced` consumer, F3 plans take its exact helper lock
  and `control_helper` returns `confirmation_required` when that consumer is
  safety-critical. Before, it was `proven_dependency_neutral`.
- Literal `target`, `data`, legacy step-level `entity_id` and device action
  entities stay non-causal. The change is stricter only.
- Evidence IDs and expression fingerprints of affected references change, so
  bindings captured on 2.4.2-beta.3 for those automations are refreshed or
  refused.
- Other gating constructs are assessed in the release notes and unchanged.
- New exact `V2_4_2_BETA4` release notes and read-only acceptance contract.
- Rollback to 2.4.2-beta.3 is safe (same storage contracts).

## 2.4.2-beta.3 - Helper value changes are ordinary runtime control (HAMCP-311)

Builds on 2.4.2-beta.2 (HAMCP-306, #361). Released through #366. This entry
was added later (HAMCP-317); the release notes and acceptance contract are
the record.

- New `control_helper(entity_id, action, operation_id, value?,
  acknowledge_safety_critical=false)` changes one exact helper value with no
  plan and no approval panel, like `control_power` and `control_fan`.
  Actions: `input_boolean` `turn_on`/`turn_off`; `input_select`
  `select_option`; `input_number` and `input_text` `set_value`;
  `input_datetime` `set_datetime`; `input_button` `press`; `counter`
  `increment`/`decrement`/`reset`/`set_value`; `timer`
  `start`/`pause`/`cancel`/`finish`. Anything else refuses before dispatch.
- A value that is already current returns `no_change` with no dispatch. It
  dispatches at most once and reads back independently
  (`succeeded_verified`, `changed_unverified`, `verification_failed`,
  `no_change`, `refused` or `provider_unavailable`). Every call writes an
  audit entry.
- A change the dependency evidence classifies as `safety_critical` returns
  `confirmation_required` and sends nothing. With the acknowledgement it
  proceeds, audited as a model-conveyed chat confirmation, not external
  approval.
- Provider: one reviewed internal ha-mcp provider (8.4.3, 8.5.0 or 8.6.0)
  through `ha_get_state`, `ha_list_services` and `ha_call_service`, with no
  fallback. Core authority is signed-only through
  `core.typed_helper_value_operation`; it stays dormant
  (`provider_unavailable`) until an owner-signed sequence names it, and
  sequence 16 does not.
- `create_helper_state_plan` and `create_input_select_option_plan` are
  unchanged but superseded for value changes.
- Static tools 80 to 81; advertised catalog 108 to 109 (109 to 110 with the
  optional YAML reader). No persisted format change.
- New exact `V2_4_2_BETA3` release notes and acceptance contract, and
  `TYPED_HELPER_CONTROL.md`.
- Rollback: reinstall 2.4.2-beta.2 (same storage, plan and task formats).

## 2.4.2-beta.2 - Dashboard read size check uses the response limit's measure (HAMCP-306)

Builds on 2.4.2-beta.1 (HAMCP-301, #362). No tool, input schema, route,
provider, signed profile, contract fingerprint, persisted format, dependency,
add-on option or Home Assistant write change.

- `get_dashboard_config` no longer refuses a dashboard whose response fits.
  It used to check the sanitized configuration as indented JSON plus a
  16,000-character reserve (about 44,000 indented characters), and to report
  the raw configuration's compact size. A ~30 KB nested dashboard was refused
  with a reported size of half the 60,000 limit.
- The check and the reported `estimated_serialized_size` are now one
  measure, the one the general response limit admits by: the compact,
  ASCII-escaped JSON length of the whole tool response. It is serialized
  with the tool's real wrapper and request ID; the four timing members
  still growing at the check (`total_ms`, `tool_ms`, `upstream_ms`,
  `upstream_wall_clock_span_ms`) are counted at the widest a JSON float can
  be (24 characters).
- The estimate is never below the real compact response and exceeds it by
  at most 84 characters (4 x (24 - 3)). Every response of at most 59,916
  compact characters is returned; a 59,612-character response that the
  first draft refused is returned. In the offline fixtures a configuration
  of about 57,400 compact characters fits the default limit.
- The plan preread, post-apply readback and metadata fingerprint reader
  inherit the corrected threshold; the write caps, hashes and approval
  bindings are unchanged. No paging or partial reads (RCG-045, HAMCP-273).
- The read-coverage matrix states only the new measure for the dashboard
  read and write rows; the old 44,000-character cap is labelled history.
- New exact `V2_4_2_BETA2` release notes and read-only acceptance contract.
- Rollback to 2.4.2-beta.1 is safe (same storage contracts).

## 2.4.2-beta.1 - Attribute rejected expand-snapshot states (HAMCP-301)

Follows 2.4.1-rc.1 (HAMCP-302, #359). No tool, input or output schema,
provider, signed profile, persisted format, dependency, add-on option or
Home Assistant write change.

- A rejected `/api/states` record no longer holds every input_boolean and
  input_select plan as `group_membership_unresolved`. It releases the hold
  for a target only when its id matches Core's grammar (core.py:180-183,
  2026.10.3), its domain is not `group`, `zone` or the target's domain, and
  its attributes are a dict without `entity_id`. Every other rejected
  record, and an over-bound state list, still holds.
- An `expand()` member absent from such a snapshot is now
  `expand_member_state_missing` (bounded semantic opaque) instead of the
  coverage failure `expand_state_inventory_limit_exceeded`.
- The new evidence holds attributed ids, a count and a fingerprint, and no
  attribute value. Complete-inventory fingerprints are unchanged.
- A real group member stays held, `guest_mode` stays `safety_critical`, and
  helpers with opaque dynamic consumers stay `elevated_admin`.
- New exact `V2_4_2_BETA1` release notes and plan-only acceptance contract.
  Rollback to 2.4.1-rc.1 is safe.

## 2.4.1-rc.1 - Release candidate for the accepted 2.4.1 line (HAMCP-302)

Promotes 2.4.1-beta.63 (HAMCP-253, #354) to release candidate. No runtime
change since beta.63: no tool, input schema, route, provider, signed
profile, contract fingerprint, persisted format, dependency, add-on option
or Home Assistant write change.

- The three Engineering version declarations move to `2.4.1-rc.1` through
  the staged `.release/next-version` promotion.
- New exact `V2_4_1_RC1` release notes and acceptance contract; the
  acceptance carries the post-deploy live plan and the known issues
  (HAMCP-301, HAMCP-288, HAMCP-300, HAMCP-304, HAMCP-305).
- The add-on store README is a short pointer to the root README and the
  release index.
- Rollback to 2.4.1-beta.63 is safe (same runtime and storage contracts).
  2.4.1-beta.57 or earlier is not a safe rollback.

## 2.4.1-beta.63 - Inspect and acknowledge stuck governance records (HAMCP-253)

Builds on 2.4.1-beta.62 (HAMCP-277, #356), which includes 2.4.1-beta.61
(HAMCP-285, #353). No existing tool or input schema,
provider, signed profile, fingerprint, plan or task persisted format,
approval binding, add-on option or Home Assistant write changes.

- New read-only MCP tool `inspect_governance_record(record_kind, record_id)`
  returns allowlisted, closed-token metadata for one exact change plan or
  execution task, including projection-failed plans that `get_change_plan`
  refuses. Events are bounded to 64 with truncation reported, and unreadable
  fields are named. It has no payloads, configuration, targets, notes,
  principals or tokens. Stored identifiers are never echoed, extensible
  metadata is screened with the shared sanitizer, and inspection never
  quarantines a record or rebuilds a navigation index. Static tools go
  from 79 to 80.
- New Ingress pages under **Stuck records**. An administrator can
  acknowledge a failed or refused plan, or a terminal manual-review task, as
  `historical_record` or `current_defect` with a reason of at most 500
  characters, or revoke an acknowledgement. The action binds the reviewed
  fingerprint and uses a one-shot CSRF token. It is appended to a separate
  hash-chained ledger and takes effect only once its audit event is durably
  written; a missing, disabled or unusable audit destination refuses it
  before the ledger changes, a failing audit write abandons it, and a decision
  interrupted between the steps is reconciled at start or by the next
  writer. No-ops and refusals get a best-effort audit event, and
  `audit_recorded` reports whether it was written. The Engineering MCP
  connector exposes no acknowledgement tool; an authenticated administrator
  browser session can acknowledge.
- The projection-failure rows of health and of `list_change_plans` show a
  stored plan identifier only when it is a record identifier that passes
  the shared sanitizer with the configured sensitive values; otherwise
  `unrecognized_value`. Counts, order and bounds are unchanged.
- Health adds `governance.record_acknowledgement` counts and bounded ID
  lists. `projection_failure_warning` and the new `manual_review_warning`
  appear only while unacknowledged records exist. Raw counts are unchanged.
- The ledger is never read by approve, apply, recovery, startup validation
  or projection verification. An acknowledged record stays exactly as
  ineligible as before.

## 2.4.1-beta.62 - the dependency index reads the household's dashboards within its budget (HAMCP-277)

Builds on 2.4.1-beta.61 (HAMCP-285, #353). No tool, input schema, route,
provider, upstream tool, admission rule, signed profile, contract
fingerprint, add-on option, persisted format or Home Assistant write change.

- Beta.55 live "0 of 6 dashboards read" (0 completed; how many started is
  not recorded): source analysis and synthetic experiments reproduce an
  overlap/contention mechanism, which this release addresses. The dashboard
  phase's 6 s clock ran from the start of the build, concurrently with the
  other dependency sources; with about 5.6 s or more of modeled shared Core
  contention the phase completed no read. Live contention was not measured,
  so the mechanism's share of the live symptom is not established. The
  dashboard phase now runs after the other sources, so its budget starts
  when it does. The 300 s build deadline is unchanged.
- Each dashboard read is bounded by 3 s (`DASHBOARD_READ_SECONDS`), capped
  by what remains of the phase; dashboards are read in sorted `url_path`
  order. The deadline is checked inside each scheduled read immediately
  before the reader runs, so no read starts after it.
  `DASHBOARD_SCAN_SECONDS` stays 6 s (measured fixture phase: about 2.0 s
  for 6 dashboards).
- Every listed dashboard gets one outcome: `read`, `too_large`, `timed_out`,
  `failed`, `not_attempted_budget`, `not_attempted_authority`,
  `not_attempted_failure` or `not_attempted_limit` (listed beyond the
  50-read limit, `dashboard_not_read_inventory_limit`). The dashboard
  coverage row's first warning is `Dashboards read: N of M listed` (the
  HAMCP-270 disclosure reason), where M counts every listed dashboard
  accounted, with `; K not attempted (50-read limit)` appended when any are
  beyond the limit and `of at least M (inventory truncated)` when the
  upstream inventory was truncated; the
  others are named by outcome (screened, at most 10 shown), and the row is
  complete only when every dashboard was read. A read in flight at the phase
  deadline counts `dashboard_read_timeout` instead of `dashboard_not_read`.
  The build profile adds `global_sources.dashboard.outcome_counts`.
- The dashboard store stays diagnostic: no fingerprint, obligation-ledger,
  risk or policy change for any plan.

## 2.4.1-beta.61 - evidence-based labels for helper options, availability and input_boolean (HAMCP-285)

Builds on 2.4.1-beta.60 (HAMCP-270, #344), which includes 2.4.1-beta.59
(HAMCP-274, #346). No tool, input schema, route, provider, signed profile,
contract fingerprint, add-on option, persisted format or Home Assistant
write change.

- `set_input_boolean_state` decides relevance per target with the beta.59
  rules (binding model `helper-dependency-risk-v14`). An unreferenced
  input_boolean is `standard_admin`. Bounded consumers are named and
  elevated with precise locks. Opaque or over-budget consumer sets are
  elevated with disclosure and take the coarse `reload:automation` fence
  instead of being refused.
- An input_boolean or input_select helper in any group (direct or nested,
  depth at most 8) is held `elevated_admin`, risk `high`, with the coarse
  fence and `group_membership_hold` naming the groups. The hold turns
  physical `none` into `unknown` and keeps positive labels (`safety_critical`
  stays `safety_critical`). Undecidable membership is treated as membership
  (`membership_resolved: false`, causes listed); the reason is
  `group_membership_unresolved` only when no definite membership was found.
  Plain group references are not attributed to members yet (HAMCP-287); a
  helper in no group keeps its prior reader output byte for byte. The
  options and availability planners do not attribute plain group
  references either.
- Helper options and availability/exposure plans label `safety_critical`
  only with positive evidence (a protected object or a protected automation
  the target feeds). Incomplete evidence is `unknown` with its gaps stated,
  and the planner floors are unchanged. Helper options plans and elevated
  availability plans carry `consequence_model: positive_evidence_v1` in
  their risk evidence; plans persisted without it keep the shipped rule.
  The beta.60 global references do not feed these labels.
- A v13 input_boolean plan is `replan_required`; applying one that beta.59
  or beta.60 already approved returns the structured
  `helper_dependency_evidence_superseded_replan_required` refusal without
  consuming the approval, instead of an unstructured lock error. An
  existing task under a superseded input_boolean or input_select binding
  rebuilds its shipped lock graph for readback, and a pre-intent one is
  refused with the same structured replan result instead of a `ValueError`.
- An approved helper value plan with a bounded, non-consequential consumer
  (`elevated_admin`, risk `medium`) now applies. F3 refused it at apply with
  `policy_snapshot_mismatch` on beta.59 and beta.60 (input_select).
- The input_boolean create response is bounded like input_select. Execution
  refusals are unchanged (stale state, ambiguous target, unadmitted
  provider, index failure, drift and no-op) with one exception: an
  input_boolean plan approved for an automation without a bounded lock
  identity now fails before dispatch with `dependency_risk_drift` instead of
  `dependency_coverage_failure`.
- The Real HA contract harness builds the input_boolean reader with the
  v14 binding, as the runtime does.

## 2.4.1-beta.60 - Governed plans disclose scene, group and dashboard references before approval (HAMCP-270)

Builds on 2.4.1-beta.59 (HAMCP-274, #346), which includes 2.4.1-beta.58
(HAMCP-278, #342). No tool, input schema, route, provider, signed profile,
fingerprint, plan or approval binding, persisted format, add-on option or
Home Assistant write change.

- Entity availability/exposure, delete, entity metadata and helper options
  plans carry one informational `global_source_consumers` block in their
  plan-level dry-run results, built once per plan from the held HAMCP-227
  global-source snapshot. It states per-source completeness, reasons and
  statements once, then lists each child's target with its scene and group
  loaded membership and dashboard card locations. Dashboards are partial or
  unavailable until HAMCP-277. Only the create-plan response carries it.
- The block is never part of a fingerprint, plan hash, policy hash,
  semantic projection or approval binding, and never changes risk or
  policy. An unavailable store is disclosed as `unavailable`, never a
  refusal.
- Bounded: counts plus a shared 8-item budget with truncation flags,
  deduplicated on each reference's full original identity. In the measured
  disable-plan fixtures, 5–7 children fit for absent, empty and large stores;
  eight is flagged as before. Other plan content can change the threshold.

## 2.4.1-beta.59 - input_select option relevance by evidence (HAMCP-274)

Builds on 2.4.1-beta.58 (HAMCP-278, #342). No tool, input schema, route,
provider, signed profile, contract fingerprint, add-on option, persisted
format or Home Assistant write change.

- `set_input_select_option` decides relevance per target. It counts literal
  and indirect references (group, `expand()`, area, label, device,
  domain-wide iteration) and genuinely opaque obligations, with binding
  model `helper-dependency-risk-input-select-v2`. An unreferenced helper is
  `standard_admin`. Bounded consumers are named and elevated. Opaque
  consumers are elevated with disclosure, not prohibited.
- Incomplete evidence contributes at most `unknown`, never
  `safety_critical`. The opaque profile's consequence is disclosed as
  `potential_physical_consequence`.
- Bounded, named consumers, opaque ones included, take precise locks plus
  the existing shared stability fences. The coarse `reload:automation`
  exclusive fence replaces refusal only when the consumer set is over
  budget, a consumer's lock identity is unavailable, or a coverage gap is
  unattributable. A malformed registry record that
  names another entity no longer affects this target.
- A governed create response over 60,000 characters names its omitted
  evidence lists with counts and paging through `get_change_plan`.
- Execution refusals are unchanged: stale state, ambiguous target,
  unadmitted provider, index failure, drift and no-op. A v1 plan is
  `replan_required`; applying one that beta.58 already approved returns
  the structured `helper_dependency_evidence_superseded_replan_required`
  refusal without consuming the approval. `set_input_boolean_state` and
  helper options keep
  their shipped rule.

## 2.4.1-beta.58 - Core release registry read from the `registry` branch, with one-tap owner signing (HAMCP-278)

Builds on 2.4.1-beta.57 (HAMCP-276, #343), which includes 2.4.1-beta.56
(HAMCP-271, #340). No tool, input schema, route, provider, add-on option,
persisted format or Home Assistant write change.

- `CORE_REGISTRY_URL` names the `registry` branch instead of `main`. The
  path, Core key, verifier, cache and refresh cadence are unchanged, and
  there is still no override.
- Repository tooling, not in the image: the
  `core-release-registry-publish` workflow (verify, owner-approved sign,
  reverify, separate non-force publish to `registry`; dry run with an
  ephemeral key), the pipe-only seed converter and read-only branch checks.
- Josh creates `registry` from `main` before deployment
  (`docs/CORE_REGISTRY_ONE_TAP_RUNBOOK.md`). Rollback to beta.57 reads the
  frozen `main` copy and learns no later sequence.

## 2.4.1-beta.57 - Truthful refusal for an F3 plan that predates a Core authority change (HAMCP-276)

Builds on 2.4.1-beta.56 (HAMCP-271, #340). No tool, input schema, route,
provider, signed profile, fingerprint, persisted format, Home Assistant
write or authority decision change.

- A refused Core lease for a plan created before the current Core
  authority generation, with every requirement admitted now, is reported
  as `core_authority_changed_since_plan` (pre-dispatch check
  `core_authority_freshness`) instead of `dispatch_authority_unavailable`.
  This covers all 25 activated F3 identities.
- `CoreRuntime.acquire_decision` classifies a refusal under the same lock
  and authority snapshot as the decision; both F3 wrappers report from it
  and never re-read authority. `acquire` returns its lease unchanged.
- A withdrawn or unadmitted profile keeps the generic code, also when the
  plan is stale.

## 2.4.1-beta.56 - Stranded post-intent children settled in every 120 s family (HAMCP-271)

Builds on 2.4.1-beta.55 (HAMCP-227, #337), which includes 2.4.1-beta.54
(HAMCP-263, #339). No tool, input schema, route, provider,
persisted format or Home Assistant write change. Nothing is ever
redispatched.

- The HAMCP-263 terminal-parent readback, cleanup marker and exact-owner
  lock release now cover every configuration family and the operational
  `set_input_boolean_state` and `set_input_select_option`, through one
  closed family table and predicate that replace the dashboard-only
  gates.
- Readback recovery in those families performs one final read at the
  expired evidence deadline.
- The configuration adapter's `recover` now reads once past the deadline:
  - a complete observation is decided by exact verification;
  - an incomplete one is manual review with the read's diagnostics plus
    `post_dispatch_evidence_deadline_expired`.
- Backup, reload and restarts (long windows) and fan and power (separate
  executor) are unchanged.

## 2.4.1-beta.55 - Scene, group and dashboard reference coverage in dependency and impact analysis (HAMCP-227) (staged)

Builds on 2.4.1-beta.54 (HAMCP-263, #339). Read-only. No tool,
input schema, write path, route, fallback, persisted format, signed profile
or snapshot fingerprint change.

- `entity_dependency_analysis` and `change_impact_analysis` merge a new
  diagnostic partition (`GlobalSourceDiagnostics`) kept outside the helper
  obligation ledger and the snapshot fingerprint, so governance cannot be
  downgraded and dashboard edits do not re-trigger approvals.
- Scenes and groups: loaded membership from the `entity_id` attribute of
  the states already read (`$.attributes.entity_id[n]`), no extra request,
  provider `direct_ha_api`, labeled as loaded membership.
- Dashboards: the reviewed `list_dashboards` and analysis read path plus the
  existing walker, provider `upstream_dashboard`; one list plus one read per
  dashboard, 4 concurrent, 6 s budget, each leased and audited.
- `complete` only when every item was enumerated, read and parsed; a missing
  member list, a stateless group helper, a custom card, a strategy, a
  missing `lovelace`, truncation and a budget overrun are partial with
  counted reasons.
- One 6 s deadline covers the dashboard list and every read; no read starts
  after it and in-flight work is cancelled with its lease released
  (`dashboard_scan_budget_exhausted`, `dashboard_not_read`). An oversize
  document is partial (`dashboard_document_limit_exceeded`).
- `change_impact_analysis` cursors are bound to the visible diagnostic
  partition; a continuation after dashboard authority retires or the
  partition changes is `stale_cursor` (`diagnostic_evidence_changed`).
- Templates and complete script enumeration are deferred (HAMCP-264) and
  reported as unavailable with the reason and the template count.
- Index truncation marks every source with dropped evidence partial, not
  only automations.
- The impact matrix reports provider `none` for a partition row nothing
  read, instead of `direct_ha_api`.
- Governed plans do not yet disclose these references (acceptance section
  1.3).

## 2.4.1-beta.54 - Dashboard readback recovery settles dispatched updates; stranded post-intent locks released (HAMCP-263)

Builds on 2.4.1-beta.53 (#333). No tool, input schema, route, provider,
persisted format or Home Assistant write change. Nothing is ever
redispatched.

- Dashboard readback recovery now resolves its exact persisted provider
  binding (`provider_operation` is a class constant; the prepared hash is
  unchanged) and performs one final read at its expired evidence
  deadline.
- The governance sweep leaves an F3 task pending while a child holds a
  dispatch intent, bounded by `maximum_post_dispatch_deadline`, instead of
  marking it `dispatched_task_has_no_readback_reconciler`.
- A nonterminal post-intent dashboard child of an already-terminal F3
  parent gets exactly one read-only readback, reaches a truthful terminal
  state and has its locks released. The parent is never changed. The
  release is crash-safe: a durable cleanup marker, set before the readback
  and cleared after the last exact-owner lock is released, lets a later
  sweep or restart finish it without another read or dispatch.
- Expired locks owned by a terminal post-intent child are released. An
  unresolved manual-review owner keeps its declared target hold keys.
- Other families keep a "lease equals evidence window" gap; it is reported
  in the release notes and not fixed here.

## 2.4.1-beta.53 - Governed scene configuration edit built inactive (HAMCP-071) (staged)

Builds on 2.4.1-beta.52 (#334). Activates nothing new.

- New tool `create_scene_configuration_plan` (static tools 78 -> 79). It
  refuses `pending_signed_registry_admission` before any read, request or
  persistence until a signed Core registry sequence names the runtime-only
  profile `core.scene_configuration_operation`
  (`sha256:73bac9067f62b62b039ce03f7754d1312f9c0595d0fb16af49851a49c90ba6bb`,
  planned sequence 16). Under sequence 14, health itemizes 26 compatible and
  5 withheld profiles.
- Once admitted, one plan edits `name`, `icon` (or removes it) and member
  states (`entities` merge patch; `null` removes a member) of one existing
  UI-managed scene by `config_id`:
  - The write is one `POST /api/config/scene/config/{config_id}` with the
    full proposed configuration and no `id`, at most once. Unrequested keys
    and `metadata` are sent exactly as stored.
  - `succeeded_verified` means the stored configuration reads back
    exactly and the registry identity is unchanged (Josh's option C).
    Engineering verifies the saved scene and its registry identity; it
    does not verify the scene Home Assistant has loaded. Every result,
    task and plan disclosure carries
    `verification_scope: "stored_configuration_and_registry_identity"` and
    `loaded_state: "not_verified"`. A stored mismatch or registry drift is
    a verification failure; an already-stored configuration is verified
    without dispatch. Comparisons are type-exact (canonical JSON).
  - Saving never activates the scene. Nothing sends `scene.turn_on`,
    `scene.apply`, `scene.create`, `scene.reload`, `scene.delete` or the
    scene-config DELETE (which the route allowlist does not admit).
  - Planning refuses, before any dispatch:
    - integration scenes, YAML scenes outside `scenes.yaml`, and unknown,
      mismatched, ambiguous, disabled, unregistered or unreviewable targets;
    - unknown members and `scene.` members;
    - removing the last member;
    - invalid values;
    - stored values that the closed POST could not send or restore.

    It refuses a no-op with no plan.
  - The plan discloses each change before and after, the consumer
    automations and scripts from the cached index only (or the evidence
    gap), the switch and mode-helper members, the global scene reload, id assignment,
    member order and the residual concurrency window: Core's save is an
    upsert, so a concurrent edit can be overwritten undetected and a
    concurrent deletion can be recreated (accepted, disclosed).
  - A protected member before or after the edit makes the plan
    `elevated_admin` (risk HIGH, physical consequence `indirect`), and so
    does any `switch` member before or after the edit, and (Josh, D4) any
    `input_boolean` or `input_select` member before or after the edit,
    because mode/helper members can change how automations behave.
    Otherwise it is `standard_admin`.
  - Drift is refused as `stale_target_state`, and a scene missing at the
    final check is refused.
  - `rollback_change` creates a separately approved restore plan for the
    exact prior configuration.
  - The send boundary refuses a complete, valid command before sending
    unless Core admits the profile, the call runs inside the F3 dispatch
    window, and an F3 write permit binds the plan, target, command and
    dispatch intent. Direct reads refuse with 0 calls while admission is
    withdrawn. The inactive profile declares every Home Assistant request.
    A legacy apply without F3 refuses `core_authority_unavailable`.
  - There is no delegated provider and no fallback.
- Two defects in the new code, found by its tests and fixed:
  - elevated-plan policy reason codes (`protected_object:<x>` was invalid);
  - type-loose already-reached, preflight and rollback-drift comparisons.
- Edit only: creating a scene is HAMCP-071 Part 3. No scene evidence lane
  yet; `ci.yml` is unchanged.

## 2.4.1-beta.52 - Governance health stops re-projecting unchanged history; startup historical validation (HAMCP-097)

Builds on 2.4.1-beta.51 (#331). No tool, input schema, route, provider,
dispatch, persisted format or Home Assistant write change.

- `get_server_health` reuses a decoded terminal plan or task record, its
  projection outcome and the assembled summary only for byte-identical
  input: canonical path, inode, size, `mtime_ns` and SHA-256, plus the
  detector context. The key is the safety-verdict cache key. Every record
  is still read and hashed on every call, and the overlay and snapshot
  are rebuilt, so total cost still grows with retained history. A warm
  call with no change decodes 0 terminal records, and k changed records
  cost exactly k re-projections. The summary is never reused across a
  quarantine or restoration. Reassembling the summary after a change re-evaluates
  approval actionability only for the changed plans. Previously it
  re-read every prohibited plan's task. The entries are process memory only. They are discarded
  on `deep_storage_audit=true` and on any scan error. Authorization paths
  never read them.
- The historical validation now starts in the background after startup
  recovery. It never persists a lifecycle transition; a plan whose
  lifecycle would persist is deferred to the next health call. A corrupt
  record it meets is still quarantined and reported as
  `writes: "corrupt_record_quarantine"` with `quarantined_records`
  counts; otherwise `writes` is `none`. A record whose quarantine move
  and fallback removal both failed is not reported as a write: it is
  counted in `quarantine_failures` with
  `failed_writes: "corrupt_record_quarantine"`. A health call waits at most 3 s for
  it. If validation is still running, governance answers
  `status: "pending"`, `historical_validation.state: "in_progress"`, and
  every history-derived field `null` and listed in `pending_fields`.
- New counters: `plan_store_scaling.incremental_health_index` and
  `governance.historical_validation`.
- Benchmark (governance `service.async_health_summary`, offline, not
  end-to-end MCP latency), warm median before and after: 1x (501 plans)
  2,451 to 698 ms, 2x (1,001 plans) 4,145 to 1,262 ms, x4cap (1,226 plans,
  1,024 tasks, not a full 4x store) 4,980 to 1,398 ms. The first call
  after 5 changes is 714 ms at 1x and 1,739 ms at x4cap, above the 1.5 s
  warm SLO; Josh accepted that miss, and HAMCP-259 tracks it.

## 2.4.1-beta.51 - Sun condition steps verify exactly; verifier refusals name their location (HAMCP-252)

Builds on 2.4.1-beta.50 (#330). No tool, input schema, dispatch or Home
Assistant write change.

- A `condition: sun` action step's `after`, `before`, `after_offset` and
  `before_offset` are admitted by the readback verifier and compared exactly.
  Values outside Core's sun schema are refused with
  `automation_verifier_invalid_automation_sun_condition`, and a malformed
  offset with `automation_verifier_invalid_automation_sun_condition_offset`.
  A negative clock offset is checked after its sign is applied, as Core does,
  so one beyond the negative duration bound is refused too.
  The fields stay refused on other condition types, as do unknown fields.
- Every verifier refusal also stores bounded location codes
  (`automation_verifier_path_*`, `automation_verifier_field_*`; unknown names
  become `unrecognized_field`; a whole-configuration refusal is located at
  the root). They are decoded into `pre_dispatch_refusal.verifier_location`.
  Values are never stored.

## 2.4.1-beta.50 - Governed dashboard metadata built inactive; whole Core-authority audit (HAMCP-106, HAMCP-255) (staged)

Builds on 2.4.1-beta.49 (#329). Activates nothing new.

- New tool `create_dashboard_metadata_plan` (static tools 77 -> 78). It
  refuses `pending_signed_registry_admission` before any read, request or
  persistence until a signed Core registry sequence names the runtime-only
  profile `core.dashboard_metadata_operation`
  (`sha256:62cd6c1453b0bc0b52c6e5f9775d1897294f31b62792dd9674a61b9e8a54cfaa`).
  Under sequence 14, health itemizes 26 compatible and 4 withheld profiles.
- Once admitted, one plan changes any of `title`, `icon`, `show_in_sidebar`
  and `require_admin` on one existing storage dashboard:
  - The write is one `lovelace/dashboards/update` by the listed
    `dashboard_id`, carrying only the requested fields, at most once.
  - The readback is `lovelace/dashboards/list`: the requested fields exact,
    the unrequested fields unchanged and the content fingerprint unchanged.
  - The content fingerprint comes from the admitted `get_dashboard_config`
    read.
  - Planning refuses `"lovelace"`, YAML dashboards, unknown or ambiguous
    targets and invalid values before any dispatch, and refuses a no-op
    with no plan.
  - The policy is `standard_admin`, with fixed visibility disclosures.
  - Drift is refused as `stale_target_state`.
  - `rollback_change` creates a separately approved restore plan. A change
    whose captured prior value the restore could not send is refused
    before any plan (`dashboard_metadata_baseline_not_restorable`).
  - The generic resource-write send boundary refuses a complete, valid
    command before sending unless Core admits the profile and the call runs
    inside the F3 dispatch window; a legacy apply without F3 refuses
    `core_authority_unavailable`.
  - There is no delegated provider and no fallback.
- Dormant seq-15 `dashboard_metadata` evidence lane. `ci.yml` is unchanged;
  its wiring is deferred to the November batch (`WORKFLOW_PENDING_LANES`).
- HAMCP-255: the `home_assistant_core_authority_reconciled` audit event uses
  `analysis_summary.model` `ha-core-authority-audit-v2`. It is columnar:
  sorted disposition, reason-code and authority-source vocabularies, and per
  capability the indexes of its values (plus its profile id only when that
  differs from the compiled `<capability_id with _>_v1` convention).
  `adapter_id` is dropped. The v1 list was 8972 characters on
  beta.48, and `AuditLogger` (8192 bound, unchanged) stored a
  `payload_truncated` stub. The failure event is unchanged.

## 2.4.1-beta.49 - Health warnings explained (HAMCP-198, HAMCP-120)

Builds on 2.4.1-beta.48 (#328). Health reporting only: no approval, execution,
tool, input schema, stored format or Home Assistant write change.

- `governance` adds `projection_failures` (at most eight
  `{plan_id, category}` rows), `projection_failures_truncated` and
  `projection_failure_category_model`; the category is the first failing
  check from a fixed vocabulary. Count and warning are unchanged.
- `upstream_read_gateway.reviewed_tool_accounting_valid` uses the HAMCP-162
  optional reviewed-tool model (supersedes design D3) and decides by names:
  false for a missing, duplicate or unreviewed tool (including a missing tool
  balanced by a duplicate), optional sibling drift, or an unrecognized
  optional state. `optional_reviewed_accounting_valid` keeps its meaning.
- Manual-review counts are unchanged by Josh's decision; an acknowledgment
  workflow is tracked separately (HAMCP-253).

## 2.4.1-beta.48 - A full baseline capture completes its final fence (HAMCP-248)

Builds on 2.4.1-beta.47. No budget, concurrency, reserve, resume, D4,
stored-format, tool or Home Assistant write change.

- Root cause: the capture websocket idles through collection; the Supervisor
  websocket proxy (`heartbeat=30`) pings it, and the final fence's first read
  refused the queued PING as `malformed_response` (123 of 127 requests).
- A capture websocket read, including a handshake read, answers a PING with
  a PONG echoing its payload and skips an unsolicited PONG, at most
  `CONTROL_FRAMES` (4) per read, within its deadline and charged to the byte
  budget. No Home Assistant application message is sent. Owner decision
  (Josh, 2026-10-29): replaces "Unexpected/control frames are refused, not
  automatically ponged".
- Every other non-TEXT frame has its own fixed reason (review 1, R1-M1), new
  in the capture reason vocabulary: close `connection_closed`, transport error
  `transport_error` (both retryable), binary or other frame
  `unexpected_frame`, protocol error `protocol_error`, fifth keepalive frame
  `control_frame_limit`; an oversize frame stays `response_limit`.
  `malformed_response` is only malformed data.
- An `UNKNOWN` compare row with a missing digest no longer also claims
  `record_fingerprint_model_mismatch` (or, against recorded fingerprints, the
  per-row `fingerprint_model_mismatch`).
- Capture documentation: the keepalive handling, and that a resume must be
  compared with a capture taken after it ends.

## 2.4.1-beta.47 - Every pre-dispatch refusal names its reason (HAMCP-249)

Builds on 2.4.1-beta.46. Reporting only: no preflight, tool, input
schema or Home Assistant write change.

- New `pre_dispatch_refusal` (model `f3_pre_dispatch_reason`): a
  closed-vocabulary `error_code`, the refusing `check`, fixed `detail`,
  `verifier_rule`, bounded child, operation and target identifiers, and the
  stored diagnostic codes.
- Reported on `f3_children[*].pre_dispatch_reason` (derived on read from the
  child's stored terminal codes), the task's `verification_summary` and
  `last_error`, the `apply_change_plan` result, repeat-apply details, and the
  `preflight_failed` event with its add-on log and audit `error_code`,
  `check` and `failure_information`. Legacy F1 refusals gain
  `last_error.failure_information`, the same log fields and the reason in
  the first refusal error's details.
- A later child refused after an earlier child completed keeps
  `manual_review_required` and is named on every surface plus a new
  non-transitioning `child_preflight_failed` event.
- `configuration_not_verifiable` also stores the mismatch categories and the
  readback verifier rule (`automation_verifier_<rule>`).
- Older tasks are projected from their child's stored terminal codes, else
  `unknown_legacy`; terminal recovery never rewrites a stored task.

## 2.4.1-beta.46 - list_capabilities returns data within the response cap (HAMCP-247)

Builds on 2.4.1-beta.45. On beta.44 the unfiltered call (96,902 characters)
and `status=delegated` (91,274) succeeded with `/data` omitted and an empty
retrieval; `category=foundation` worked. The global 60,000-character cap and
the envelope's truncation mechanism are unchanged.

- The unfiltered call is a bounded summary: server identity and version,
  counts, the canonical tools, a `tool_index` of every registered tool, the
  gateway's identity and counts, and a `sections` map with the exact request
  for each section.
- `status` and `category` narrow every section they apply to:
  `beta_native`, `dynamic_upstream`, `provider_matrix` rows and the
  gateway's per-tool rows. Category matching is unchanged. The gateway
  states `detail_scope` and the unfiltered `detail_total_counts`.
- New optional `detail_section` returns one section in full, filters still
  applying; an unknown section is refused as `invalid_request`
  (`unknown_section`, allowed values listed).
- Every response carries `size_limit`. The tool sizes its data against the
  limit less a 4,000-character envelope reserve; anything it omits is named
  with a request that returns it, never an empty success.
- New optional `detail_cursor` pages a section too large for the limit: its
  actual rows in catalog order, each page but the last carrying the request
  for the next (same section and filters). An oversize gateway pages each
  omitted per-tool field by its own identity. Stale, malformed or
  mismatched cursors are refused (`stale_cursor`, `invalid_cursor`).
- Additive input only; filtered responses keep their established keys. No
  tool, routing, provider, governance or stable-v1 change.

## 2.4.1-beta.45 - Baseline compare and resume usable on a real installation (HAMCP-235)

Builds on 2.4.1-beta.44. From the beta.40 live findings (HAOS, Core
2026.10.3, 115 automations): two identical captures compared as UNKNOWN 115,
and a resume minutes later was refused with no detail. No new Core command.

- Owner decision (Josh, option a): `compare_automation_baselines` classifies
  rows by digest (`UNCHANGED` / `CHANGED` / `PREFIX_MATCH`; `ADDED` /
  `REMOVED` only where inventory authority allows). Installation identity,
  authority continuity and non-atomic capture are stated once in a new
  `caveats` list, never as per-row reasons. `UNKNOWN` is kept for
  incomparable rows, each with its reason; a timed-out read now says
  `timed_out` on either side.
- Resume compares only stable identity: the installation anchor, the
  configuration ids and each id's entity. On/off state, the Core authority
  generation (now recorded as `authority_drift: "detected"`) and the unmapped
  count no longer refuse it. A refusal names its fixed categories in
  `details.resume_changes` (`automation_added`, `automation_removed`,
  `mapping_changed`, `installation_changed`, `installation_anchor_missing`,
  `core_version_changed`).
- Owner decision D4 (Josh, 2026-10-28): a base with no installation anchor
  (a beta.44-or-earlier capture whose final fence failed) is refused as
  `installation_anchor_missing`, before any read and with nothing stored.
  Inherited rows keep their own capture's anchor, never the current one.
- The final fence reads the identity first: an inventory read failure keeps
  the verified identity (`final_fence: "identity_only"`), and its fixed
  reason is recorded (`final_fence_reason`). Its reserve covers the identity
  reads, twice their measured first-fence time, 5–15 s; configuration reads
  end where the reserve starts, and the inventory reads use what remains.
  The first fence's identity digest is recorded so a resume can anchor a
  base whose final fence failed. On/off state is no longer inventory drift.
- Acceptance requires the architect's live re-run of the owner's case: two
  captures, a compare showing `UNCHANGED` with the caveat, and a successful
  resume.

## 2.4.1-beta.44 - Itemized withheld Core capabilities (HAMCP-242)

Builds on 2.4.1-beta.43. `get_server_health` reported Core authority as
counts only, so `unavailable_count` 3 and `withheld_count` 3 on Core
2026.10.3 did not say which capabilities were blocked, why, or what they
affected, and could be misread as six.

- `home_assistant_core_authority.withheld_capabilities`: one entry per held,
  quarantined or unavailable profile, `{capability_id, disposition,
  reason_code, affected_tools}`, sorted by `capability_id`, at most 64, with
  `withheld_capabilities_truncated`.
- `affected_tools`: the Engineering static tools whose reviewed requirement
  table names the profile (`routes.static_tools_requiring`), or `[]`.
  Delegated `ha-mcp` reads are not listed.
- `count_semantics`: `withheld_count = held_count + quarantined_count +
  unavailable_count` (a total), and `compatible_count + withheld_count` is
  the number of profiles evaluated.
- Counts unchanged. A list that disagrees with the counts refuses only the
  Core-authority block: it carries `projection_degraded: true` and
  `projection_reason_code` `core_authority_projection_inconsistent`, drops
  the disputed counts and list, and `get_server_health` still succeeds with
  every other section unchanged.
- No admission, reason code, lease, registry, recovery, tool, schema,
  `list_capabilities` or `server_info` change. Nothing new is persisted or
  called.
- Rollback: reinstall 2.4.1-beta.43.

## 2.4.1-beta.43 - Journal user:pass@host as one token (HAMCP-234 step 2)

Builds on 2.4.1-beta.42. One relaxation, proven by its live calibration:
`addon:core_matter_server` withheld 37 of 40 lines, all as
`user_pass_host.squashed`. Matter.js timestamps (`17:11:46.221`) and a
later `@peer` joined into that shape once whitespace was removed.

- Owner decision (Josh, 2026-10-27), host journal path only:
  `user_pass_host` is read in the normal form as one contiguous token (no
  whitespace between user, `:`, password, `@` and host), no longer in the
  squashed form. Every other rule is unchanged in both forms (credential
  URLs, `password=`, labelled keywords, `Bearer`, `-P`, known secrets, PEM
  headers, invisible and control characters, value shapes).
- An option of the same shared `credentials.screen`
  (`contiguous_user_pass_host`), set only by the journal. The definitions
  (HAMCP-132) and trace (HAMCP-225) paths are unchanged.
- Contiguity is judged on the text as given and after each percent-decode
  round too, not only on the decoded normal form (owner clarification,
  Josh, 2026-10-28, review of aaf1fe8e): a `%20`, `%09` or `%0A` inside a
  password within one raw token (at most four decode rounds), such as a
  logged scheme-less proxy setting, is withheld.
- Each raw token (split at the raw ASCII whitespace of the text as given)
  is decoded on its own, decoded whitespace kept inside it (correction
  D320-H1, Josh, 2026-10-28): an encoded `:` or `@` that decodes in the
  same round as `%20`, such as a whole value through `quote(value,
  safe='')`, is withheld.
- Each stage is normalized and folded before its whitespace is removed
  (correction R3-H1, Josh, 2026-10-28, fixed; mutant `D5`): a space NFKC
  introduces (U+00A8, U+00AF, U+00B4, U+0385) within one raw token is
  withheld. Non-ASCII whitespace no longer splits a raw token.
- Residual: raw ASCII whitespace (U+0009–U+000D, U+0020), journal mode,
  scheme-less only; disclosed residual, accepted by Josh 2026-10-28. In the
  journal, a scheme-less `user:pass@host` split that way is shown unless
  another rule meets it, although Python's proxy parser
  (`urllib.request._parse_proxy`) accepts a literal space inside a password
  (verified offline). `http`, `https` and `socks5` forms stay withheld.
- Known limitation: journal final screening has no total-time bound and runs
  on the event loop. A maximum-size pathological read (255 × 16,384-byte
  messages) took about 408 s on c371c739 (404.877 s screening, 408.577 s call;
  no deadline flag; every field fully screened, no unscreened output). The
  missing bound predates beta.43; the D320-H1 correction made the slow shape
  about 1.5x slower than c0789386. Tracked as HAMCP-240.
- The trace identity and name fields keep the squashed shape; new boundary
  tests cover capture, store, read-back and `get_automation_trace`.
- The journal's `rule_ids` drop `user_pass_host.squashed` (44 ids).
- `calibration` was already in the served schema (no defect found); tests
  now read the served `tools/list` and make a calibration call over the
  wire.
- No input schema, tool, routing, provider, policy, profile, fingerprint,
  signed registry, persisted format, workflow, Dockerfile, dependency or
  stable-v1 change.

## 2.4.1-beta.42 - Journal logs usable on real add-on formats (HAMCP-234 step 1)

Builds on 2.4.1-beta.41. Nothing withheld is relaxed.

- A withheld host journal entry names, per withheld part, the fixed id of
  the screen rule that withheld it (`withheld_rules`). There are 45 ids,
  exposed as data by the shared `credentials.screen` (`screen_rule`); an id
  never carries the text, its length or the matched part.
- `calibration: true` (host journal sources, no `min_level`, `text` or
  `cursor`) returns per-source counts only: scanned, shown, withheld, and
  withheld and matched per rule id. It returns no entry or text.
- `supervisor` and `addon:<slug>` levels are parsed from known formats
  (Supervisor, matter.js, Python logging, bashio; `level_basis:
  parsed_text`), else they are the journal priority. A withheld container
  line keeps its priority as `priority_unverified` and is counted in
  `withheld_level_filtered` under `min_level`, never returned.
- The `get_incident_logs` description no longer says a manager role is
  needed.
- One new optional input (`calibration`); no tool, routing, provider,
  policy, profile, fingerprint, signed registry, persisted format,
  workflow, Dockerfile, dependency or stable-v1 change.

## 2.4.1-beta.41 - November Core batch built inactive (HAMCP-232, HAMCP-145) (staged)

Follows 2.4.1-beta.40 (#317). Activates nothing new.

- New tools `create_helper_options_plan`, `create_input_select_option_plan`,
  `list_script_traces` and `get_script_trace` (static tools 73 -> 77). Each refuses
  `pending_signed_registry_admission` before any read, request or
  persistence (a retained or resumed task included) until a signed Core
  registry sequence names its runtime-only profile:
  `core.config_entry_helper_options_operation`,
  `core.typed_input_select_option_operation` or `core.script_trace_read`.
- Helper options (OD-1 to OD-8): template (sensor, binary_sensor), filter and
  statistics; one helper domain and 1-8 entries per plan; baseline and
  readback by opening and aborting the options flow for the plan's exact
  entries only; one held, guarded submit per child of the complete intended
  options set (an incomplete or malformed intent is refused before any flow
  opens); every flow this server opens is aborted on every outcome, including
  a lost response, a timeout and cancellation; drift refused as
  `stale_target_state`; pinned `read_only` fields; injected defaults
  disclosed as `normalization_changes`; the accepted OD-7 window disclosed in
  the plan and the apply response; separately approved rollback.
- input_select option (OD-9 to OD-12): one exact `select_option` call;
  per-option trigger disclosure (a disabled automation or trigger is
  disclosed as not firing while disabled); drift refused; a Core error after
  the send decided by readback; separately approved rollback.
  `create_helper_state_plan` and the input_boolean path are unchanged.
- Script-trace reads: `trace/list` and `trace/get` with `domain: script`
  only, through the HAMCP-225 trace sanitizer (every string and key at every
  depth through `credentials.screen`; identifiers in default mode, values in
  labelled mode); no fallback.
- Dormant sequence-15 evidence lanes and additive `ci.yml` wiring (OD-14).
  Post-signing canaries defined, not run.
- No signed registry, signed profile, existing fingerprint or existing
  persisted format change. Rollback is reinstalling 2.4.1-beta.40.

## 2.4.1-beta.40 - Named scan bounds and durable baselines (HAMCP-226, HAMCP-228)

Builds on 2.4.1-beta.39. Adds no Home Assistant write.

- `configuration_integrity_analysis`: new `unavailable_entity_reference`
  finding. Integrity, dependency and helper scans name each source that hit a
  bound in `bounded_sources` (at most 50). `entity_dependency_analysis` adds
  `target_availability`. Home Assistant ids and names pass the default-mode
  credential screen, now with the PEM private-key header check; long values
  are screened over the shown part plus 1,024 characters. Registry- and
  state-derived values are screened as well, and each tool's final response
  envelope is screened again as a backstop. Named-bound accounting is exact
  at the production limits.
- `capture_automation_baseline` stores each finished capture under
  `<governance_path>/audit-baselines-v1/` (12 baselines, 2 MiB, 180 days;
  caller-bound, digest-verified, refused when full, never evicted; a missing
  or unreadable index is rebuilt from the verified records, never emptied,
  and reported in `store_status`; an unwritable namespace is
  `store_unavailable` with a `store_condition`, nothing touched; records and
  diagnostics are credential-screened before hashing and storage, a withheld
  field making the capture partial and a withheld automation id a stub in
  `diagnostics.credential_screen`) and writes
  `automation-audit-baseline-v2` (`resume` header, `timed_out` status); v1
  still loads. New `resume_capture_id` re-collects only timeouts and refuses
  `resume_not_needed`, `resume_inventory_changed` or `resume_core_changed`.
  Page `snapshot` gains `storage: durable_engineering_store`,
  `retention_seconds`, `resumed_from` and `store_status`. The tool is now `readOnlyHint=false` (local evidence write).
- New `compare_automation_baselines`: stored/stored through the existing
  comparator, or stored/recorded fingerprints; a shorter matching prefix is
  `PREFIX_MATCH` (`prefix_match:<n>`), counted apart from `UNCHANGED`; an id
  on one side only is `UNKNOWN`. Every record is paged with a bound `cursor`,
  never truncated. No Home Assistant read.
- Static tools 73; catalog 101 (102 with the optional YAML reader).

## 2.4.1-beta.39 - Automation trace snapshots (HAMCP-225)

Builds on 2.4.1-beta.38. Adds no Home Assistant write.

- New `capture_automation_trace`: stores sanitized copies of an automation's
  retained Core traces (exactly `run_id`, or up to 5 retained runs skipping
  `not_triggered` and, by default, `failed_conditions`), with a per-run
  outcome. Reads only `trace/list` and `trace/get` for the automation domain;
  requires `core.automation_trace_read`.
- New `list_trace_snapshots` and `get_trace_snapshot` (paged): no Home
  Assistant call; caller-bound cursors that end at a restart; read-back is
  re-screened and a withheld string stays withheld whole (R1 strict).
- New `set_automation_trace_watch` (`add`, `remove`, `list`): no plan or
  approval; every add and remove is audited with the caller and every
  response returns the list. At most 10 watches, 168 hours each. A bounded
  poller lists each watched automation's traces every 30 seconds and
  captures new stopped runs matching the mode; it pauses without Core
  authority and counts missed runs. The first poll captures runs finished
  after the watch was created; each watch gets an equal, rotating share of
  the tick; authority is re-checked before a watch's reads are stored and
  again under the store lock, immediately before the first write.
- Store `trace-snapshots-v1` under the governance path: 200 snapshots,
  256 KiB each, 32 MiB, 90 days. A manual capture at capacity is refused
  (E1); a watch evicts only its own oldest snapshot beyond 20 (E2, new
  behavior, audited); manual snapshots are never evicted. A damaged record
  is deleted and leaves a content-free stub; at most 20 stubs.
- `get_automation_trace` passes the shared trace sanitizer once (HAMCP-194
  trace-read part, O2): credential-like and known-secret values withheld,
  strings over 2,000 characters shortened, result `partial` with
  categories. Input schema unchanged; description gains one disclosure.
- Every trace string and dictionary key, at every depth, passes the shared
  `credentials.screen` (the HAMCP-132 and HAMCP-224 pipeline) before storage
  and on read; a flagged key withholds its whole entry. No trace-specific
  screen. Home Assistant's own identifiers and names use the screen's
  default mode (as in HAMCP-226), trace values the labelled mode. An
  automation or run ID the screen flags is stored, audited and returned only
  as `withheld_<32 hex>` (per-process key); that form is refused as input.
- Static tools 72; catalog 100 (101 with the optional YAML reader).

## 2.4.1-beta.38 - Host journal sources for get_incident_logs (HAMCP-224)

Builds on 2.4.1-beta.37.

- `get_incident_logs` reads `supervisor`, `host`, `host:<category>` and
  `addon:<slug>` from the host journal, which the Supervisor mounts
  read-only with the new `journald: true`; `hassio_role` stays
  `homeassistant` and no `manager` route is called. Through beta.37 these
  sources were `authority_not_granted`.
- The reader binds 14 fixed `libsystemd.so.0` symbols (the base image's
  library) and 9 fixed fields, merges the runtime and persistent journals in
  one handle, and is bounded at 16 KiB per field, 4 MiB per call, 20,000
  entries per source and the call deadline less one second.
- Journal realtime timestamps; continuations hold a realtime and a keyed
  cursor digest, never the raw cursor.
- Every returned journal field (message, process, kernel subsystem and
  device) goes through the configuration-definitions credential screen
  (`credentials.screen`, with its labelled forms) on the complete field,
  before any cut; a hit, a field over 16 KiB or non-UTF-8 bytes withhold the
  whole field. Coloured lines are shown without their SGR colour codes,
  screened with and without them; any other escape or control character
  withholds the field as unverifiable. The final-envelope withheld-item
  scan names each withheld entry, and a withheld entry a text filter left out is counted: any of
  these makes the result partial.
- Host journal entries merge on the full microsecond realtime; edge probes
  and every field read count toward the shared bounds and the deadline.
- journald off or unreadable is `unavailable` with its reason, never an
  empty success.
- No input schema, routing, provider, policy, profile, fingerprint, signed
  registry, workflow, Dockerfile, dependency or stable-v1 change; static
  tools 68, catalog 96 (97).

## 2.4.1-beta.37 - Truthful stored outcomes (HAMCP-181 PR2, HAMCP-214, HAMCP-193)

Builds on 2.4.1-beta.36. Activates nothing new.

- Proven not sent (b): a call stopped after its dispatch intent, with
  positive proof that the provider call was never sent, stores
  `terminal_outcome: failed_after_intent_not_dispatched` and reads
  `intent_recorded_not_sent`, `provider_dispatch_occurred: false` and
  `dispatched_at: null` on every surface. Proofs: the shared F3 executor's
  no-send declaration (configuration, dashboard, fan and helper-state
  adapters), `call_not_sent` at the reviewed pre-write raise sites and a
  pre-frame WebSocket authorization failure, and the upstream fan
  second-authority refusal. `HomeAssistantUnavailableError`, a lost
  response, a registry error and the backup/lifecycle gateways are never
  proof.
- Already present (a) stores `desired_state_already_present_not_dispatched`.
- `dispatched_at` is the exact send time, captured at the send boundary
  inside the gateway, not at gateway entry (basis
  `provider_call_start_time`), kept per child in the task
  `verification_summary`; a task publishes its earliest child's send time
  with `dispatched_at_scope: earliest_child_send_time`; `null` until a send
  is proven.
- No-mutation claims only on a proven Core rejection (P1 config REST 4xx,
  P3 WebSocket `unauthorized`/`forbidden`).
- HAMCP-214: a `succeeded_verified` plan shows `verification.status:
  verified` and its `post_apply_fingerprint`, copied from the task summary;
  rollback availability is projected truthfully per family once the task is
  final (display only).
- OD-11: `rollback_change` of a legacy forward whose every child is proven
  unchanged refuses with `forward_unchanged`.
- Health `core_admission` reports `admitted` from the local admitted signed
  generation (no Core call); `list_capabilities` projects the same snapshot
  from one generation, and its static entries state only the requirement
  (`not_evaluated` without a current read).
- HAMCP-193 dashboard governed-path tests; beta.36 and beta.8 downgrade
  tests over PR2-candidate fixtures. 2.4.1-beta.36 is the governed-plan
  rollback target (plans, tasks, `verification_summary` and outcomes read
  without quarantine, rewrite or loss). beta.8 is a fan/power/task-only
  floor: it hides governed plans written since beta.29 (HAMCP-213, accepted
  pre-existing limitation).
- No intent is discarded and nothing is redispatched.
- No tool, schema, profile, fingerprint, signed registry, F3 persisted
  format, workflow, permission, dependency or stable-v1 change; static tools
  68, catalog 96 (97). Response content gains additive fields only
  (`list_capabilities` `core_admission` and `core_admission_requirement`,
  health `core_admission_generation`, task `dispatched_at_scope`).

## 2.4.1-beta.36 - Governed delete drift read in its own Core window, inactive (HAMCP-155)

Builds on 2.4.1-beta.35. Activates nothing new.

- The delete adapter's dispatch-time drift read ran before the dispatch
  authority was committed, so the real REST client refused it and every
  admitted delete failed pre-dispatch (`resource_read_unavailable`, zero
  writes). It now runs in its own short Core-authority window (acquire,
  consume, revalidate, finish; the preflight pattern), entered inside the
  dispatch window, single use, and refused once dispatch authority is
  committed. Missing or withdrawn authority is
  `dispatch_authority_unavailable`; drift is still `stale_target_state`;
  the dispatch commit is unchanged and still sends exactly one DELETE.
- Only the delete adapter (`PREDISPATCH_READS_HOME_ASSISTANT`) uses the
  window; every other adapter's pre-intent check is unchanged.
- Test fakes for the governance and F3 suites now enforce the real clients'
  Core-authority check (`tests/core_authority_fakes.py`).
- No tool, schema, profile, fingerprint, signed registry, workflow,
  permission, dependency or stable-v1 change; static tools 68, catalog 96
  (97).

## 2.4.1-beta.35 - Governed deletion of automations and scripts, inactive (HAMCP-155)

Builds on 2.4.1-beta.34. Activates nothing new.

- New tool `create_configuration_delete_plan` (1-8 automation or script
  deletions) and runtime-only Core profile
  `core.configuration_delete_operation`
  (`compiled-core-configuration-delete-operation-v1`, contract fingerprint
  `sha256:5688af5d141b97ca33eadf251ecfbb8f3b1f833024b0ee1acea4973f558f887d`).
  - Signed sequence 12 does not reference it: `pending_signed_registry_admission`.
  - The governance service refuses first, with zero reads and nothing
    stored; dispatch re-checks admission on every F3 path.
- Once admitted:
  - one no-body `DELETE /api/config/<automation|script>/config/<id>`, sent
    only by the new gateway method under `delete_automation_configuration`
    or `delete_script_configuration`;
  - drift against the bound pre-image immediately before the DELETE is
    `stale_target_state`;
  - verification proves absence (config 404, registry entry gone, state
    gone); partial absence is `manual_review_required`;
  - policy follows the removed protected effects (elevated with a
    consequence statement); a delete is never "no effect";
  - `rollback_change` recreates a verified deletion from its exact
    pre-image under a separately approved plan.
- The F3 executor stores every code of a pre-intent dispatch refusal; the
  outcome is unchanged for every adapter.
- Dormant seq-13 delete acceptance lane
  `scripts/configuration_delete_contract_acceptance.py`, not wired.
- Delete-lane dormant steps join the existing `REAL_HA_SEQ13_LANES` gate in
  `ci.yml`; no signed profile, signed registry, permission, add-on
  configuration, dependency or stable-v1 file changes; static tools 68,
  catalog 96 (97).

## 2.4.1-beta.34 - Label create, edit and assignment, inactive (HAMCP-165)

Builds on 2.4.1-beta.33.

- Add `create_label_plan`. It proposes 1-8 ordered `create` or `update`
  operations over a label's `name`, `color` (theme colour or `#RRGGBB`),
  `icon` and `description`. Each may assign the label to exact registered
  entities through the signed HAMCP-069A path. Labels are never deleted.
- Resource type `label_registry_entry`: `config/label_registry/create` or
  `config/label_registry/update`, each verified by exact
  `config/label_registry/list` readback. Duplicate names, slug collisions,
  unknown labels and no-op edits are refused before a plan is stored; stale
  state and namespace changes are refused before each write. Rollback is
  refused (a corrective edit is a new plan).
- New runtime-only Core profile `core.label_registry_operation`
  (`sha256:b2f0dd11ff243aa2559c27738d962785e37455d37b836cb5a6997aeabb26813c`).
  The signed registry (sequence 12) does not reference it, so every call is
  refused with `CoreCapabilityUnavailable` /
  `pending_signed_registry_admission`, admission checked first at the
  service layer. Activates nothing new; switches on with the sequence-13
  signing.
- Review1 (H1): F3 re-checks Core admission of a dormant profile (labels and
  both 069B resource types) before every read and write, including a retained
  approved plan, recovery and private read-only reconciliation. No Core, a
  Core that cannot report status, or an unadmitted profile refuses with
  `core_authority_unavailable` or `pending_signed_registry_admission` and
  sends no Home Assistant command. Before this, an F3 runtime composed
  without Core would run a retained approved 069B plan in the legacy no-Core
  mode.
  The lowest configuration builder, including generic
  `create_configuration_plan` routing, refuses an unadmitted profile before
  any read or store (M1); the final pre-dispatch label read refuses any drift
  of the exact target as `stale_target_state` (M3).
- Entry admission (HAMCP-155 review finding, same pattern): an unadmitted
  first apply of a label or 069B plan refuses with `provider_unavailable`
  (`pending_signed_registry_admission` or `core_authority_unavailable`)
  before any persistence. The plan, task, child, manifest and lock stores
  stay byte-identical and no Home Assistant request is made, on every path:
  F3 with a withdrawn profile, F3 without Core, a Core that cannot report
  status, and a service with no F3 runtime (which used to read the registry
  and store a task before failing). The dispatch gate stays as the second
  barrier.
- HAMCP-069B: the two dormant profiles name `websocket_entity_registry_list`
  and `websocket_expose_new_entities_get`, the reads their gateway sends.
  New fingerprints: availability
  `sha256:ae292fbc16ad82c8d8347b7e2eb1c3a7e8c7644d95783f5bf2ae9f9cc63a76b2`,
  exposure
  `sha256:474c8ccaaae83c12f56a2848995ff089097936568a2ad5dc8d25ce855d51dbbd`.
- CI: dormant seq-13 evidence lanes for 165 and 069B
  (`REAL_HA_SEQ13_LANES: dormant`); no existing step changes.
- Catalog: 67 static tools plus 28 delegated reads, 95 total (96 with the
  optional YAML reader). No existing descriptor, schema, permission, signed
  registry entry or signed fingerprint, or stable-v1 file changes.

## 2.4.1-beta.33 - Configuration definitions (HAMCP-132 slice 2)

Builds on 2.4.1-beta.32.

- Add the read-only `get_configuration_definitions` tool for up to 50
  `entity_ids` and/or whole `integrations` from template, sql, filter,
  derivative, statistics, group, integration, min_max, history_stats,
  threshold, trend and utility_meter.
- Project each `configuration.yaml` definition through a positive
  per-integration allowlist. The admitted YAML reader is used through a new
  fixed gateway purpose, `configuration_definitions`, with eight paths.
  `db_url`, credential keys, credential URIs in text and `!secret`/`!env_var`
  names are withheld in every position. Unrecognized keys are counted only.
- Match entities to definitions:
  - `exact_config_entry` (UI-defined: `definition_not_readable_without_flow`);
  - `exact_unique_id`;
  - `heuristic`, with `high`, `medium` or `low` confidence;
  - `ambiguous` (never resolved);
  - `unmatched` or `not_applicable`.
- Diagnose unavailability from Core's signals: disabled, config entry, or
  platform or integration not loaded, dependency unavailable, transient,
  entity level, not found or undetermined. Report the `ha_mcp_tools`
  component from Core's own reads only; its commands are not used (owner
  decision, 2026-10-21).
- Disclose `!include`, packages and labelled keys without following them. Any
  unreadable source, trim or redaction makes the report partial. The complete
  envelope is sanitized once with the known secrets.
- Corrections from the independent review: credential text is withheld from
  every string of the final report, config entry titles included (H1);
  ambiguity rules are identical from both sides (M1); a unique ID YAML 1.1
  could read differently is never exact (M2); a YAML source gap or an
  unchecked UI or template definition is `undetermined` (M3); a malformed
  source value invalidates only its item (M4).
- Corrections from the delta review: a config entry title is checked whole
  before any truncation and shown only through a printable-ASCII allowlist,
  so an ordinary non-ASCII title is withheld as `[withheld:unverifiable_text]`
  by design (H1, H2); YAML-projected text is screened through a bounded
  confusable fold (H2); an unexpanded template blueprint is a definition gap
  (M3); a malformed registry identity is `invalid_response` and never
  matched, while `null` stays a legitimate absence (M4).
- Corrections from the second delta review: a YAML-projected string or key
  with an invisible, format or control character, literal or
  percent-encoded, is withheld whole as `[withheld:unverifiable_text]`, never
  screened and shown (R2-H1); any withheld form anywhere in the final report
  makes it partial, naming each affected item (`withheld:definitions[3]`)
  (R2-M1).
- Correction from the final32 review (correction batch 4): every
  YAML-projected string is also screened with all whitespace and line-control
  characters removed, so a tab, line feed, carriage return or space inside a
  credential, literal or percent-encoded, withholds the whole value (partial).
  Ordinary multi-line templates stay shown and complete; text with a colon
  then `@` and no `/` between is withheld by design.
- Owner decision (Josh, 2026-10-22): a SQL definition's own `db_url` is a
  fixed policy redaction, not missing evidence. It is reported as
  `{"redacted_by_policy": "database_url"}` and, through an explicit
  allowlist inside the same final-envelope scan (SQL `fields.db_url` only),
  leaves the report complete. Every other withholding is still partial.
- Owner decision (Josh, 2026-10-22): nothing is derived from a withheld
  input. A withheld name, default-name input or key derives no entity ID
  (`derived_entity_id_withheld`); a withheld unique_id input generates no
  unique ID (`unique_id_withheld`); a withheld dependency value is not read
  (`dependencies_withheld`, diagnosis `undetermined`); a withheld key is not
  in the definition ID; a withheld legacy name is never a candidate. Each is
  listed as withheld, so the report is partial.
- Owner decision (Josh, 2026-10-22): the Core-observed entity ID of an exact
  registry match is Core's data and is not withheld. An entity that Home
  Assistant itself named from a credential-bearing string shows that entity
  ID (disclosed limitation; rename the entity in Home Assistant).
- Catalog: 66 static tools, 94 advertised (95 with the optional YAML reader).
  No existing descriptor, schema, stored format, dependency or workflow
  changes.

## 2.4.1-beta.32 - Incident-log entry times (HAMCP-220)

Builds on 2.4.1-beta.31.

- Fix `get_incident_logs` reading the Supervisor log time as UTC.
  - Supervisor 2026.10.3 renders that time in Home Assistant's local time
    without an offset, so recent windows were reported after the tail.
  - Home Assistant's configured `time_zone` is now read from Core
    `GET /api/config` (the HAMCP-200 `/config` route) before a call's
    journal reads, and once more after them. Each read runs under the
    tool's own `core.basic_rest_read` lease.
    `get_incident_logs` is `CORE_INDEPENDENT_DOWNSTREAM_AUTHORITY`.
  - A zone that changed between the two reads, or a second read that
    fails, withholds every source that read the journal
    (`zone_changed_during_read`, `zone_unverifiable_after_read`; partial,
    no times, the cursor kept).
  - If the zone cannot be read, Core and `addon:self` are unavailable
    (`time_zone_unavailable`), with zero journal requests. The add-on `TZ`
    and UTC are never substituted.
- Fail closed on any zone disagreement.
  - An add-on `TZ` whose offsets differ from Home Assistant's anywhere in
    the window makes every source partial with `zone_mismatch`.
  - So does a page's first entry whose `X-First-Cursor` realtime (`t=`)
    disagrees with its text.
  - Other entries are read from their text in the confirmed rendering, with
    `zoneinfo` DST rules. An explicit `+HH:MM` is read exactly.
- DST-ambiguous and nonexistent local times.
  - They are resolved exactly by single-entry realtime reads within the
    request budget.
  - Otherwise they are `ts_basis: uncertain`, with `ts: null` and every
    candidate.
  - Around an unresolved time, each source keeps its journal order and the
    rows up to its latest candidate are `ordering_uncertain`, on later pages
    too (carried in the signed cursor). The read is partial.
- Output.
  - Entries gain `ts_basis`, `time_zone` and `ordering_uncertain`.
  - Sources gain `timestamp_basis` and `zone_mismatch`.
  - The response gains `time_basis`, with the Home Assistant and add-on zone
    statuses.
  - The schema id is unchanged, and `ts` is nullable.
- No descriptor, input schema, Supervisor route, permission, add-on
  configuration, dependency or stable-v1 file changes; catalog 93 (94).

## 2.4.1-beta.31 - Entity enable/disable and voice exposure, inactive (HAMCP-069B)

Builds on 2.4.1-beta.30.

- Add `create_entity_availability_exposure_plan`. It proposes one operation
  (`disable`, `enable`, `expose`, `unexpose`) over 1-8 exact registered
  entities. `expose`/`unexpose` need `assistant` (`conversation` or
  `cloud.google_assistant`); Alexa is refused. There is no free-text field.
- Two resource types, `entity_registry_availability`
  (`config/entity_registry/update` with exactly `entity_id` and
  `disabled_by`) and `entity_assistant_exposure`
  (`homeassistant/expose_entity`, one assistant and one entity), each
  verified by exact `config/entity_registry/get` readback. A non-target
  `cloud.alexa` key going from absent to present is the one tolerated
  difference, reported as `tolerated_new_exposure_key_cloud_alexa`.
- Two new runtime-only Core capability profiles. The signed registry
  (sequence 12) does not reference them, so every call is refused with
  `CoreCapabilityUnavailable` / `pending_signed_registry_admission` before a
  plan is stored. `list_capabilities` and health report the same status.
  The governance service checks admission first, before any Home Assistant
  read or plan storage, on every entry point. Nothing new is active until an
  owner-signed sequence 13.
- Once admitted: protected entities need the existing elevated
  acknowledgement. A disable whose dependency evidence is incomplete for any
  reason is protected, with "impact could not be fully determined". An
  enable plan covers one config entry; unregistered
  entities, devices, config entries, Core-internal disables and
  already-applied states are refused; rollback is an inverse plan. The
  gateway never sends `cloud/status`, `homeassistant/expose_entity/list`,
  `homeassistant/expose_new_entities/set` or either cloud entity-update
  command.
- Catalog: 65 static tools plus 28 delegated reads, 93 total (94 with the
  optional YAML reader). No existing descriptor, schema, permission,
  workflow, signed registry entry or fingerprint, or stable-v1 file changes.

## 2.4.1-beta.30 - Incident-window logs and continuable history (HAMCP-131)

Builds on 2.4.1-beta.29.

- Add read-only `get_incident_logs`. It reads one window of at most 6 hours
  from the Core journal (`/core/logs`) and Engineering's own add-on journal
  (`/addons/self/logs`), through HAMCP-200 typed routes with a gatewayd
  `Range` header, and merges the entries in time order. The level filter and
  a literal text filter (at most 128 characters) report skip counts. A limit
  of 1-200 applies, with a signed cursor. Pages are strictly time-ordered
  across sources; a source that runs out of request budget holds the merged
  page at its earliest unread point and is reported `partial`
  (`request_budget_exhausted`). Wrong-typed arguments are refused as invalid
  arguments.
- Each source reports its coverage: earliest and latest retained entry,
  retention edge, scanned range, gaps with reasons, and filter and window
  skips. `supervisor`, `host` and other add-on sources need Supervisor role
  `manager`. They are listed `unavailable` with `authority_not_granted`, the
  required role and zero requests, also when they are the only sources
  selected; no role or permission is added. An add-on slug must be one
  validated segment, so a traversal is refused with zero requests.
- Add read-only `get_history_slices`. It reads entity history continuously
  through the admitted delegated `ha_get_history` route (ha-mcp 8.5.0 or
  8.6.0) using a new fixed gateway `history_reader`. Windows are at most
  7 days, read as fixed 6-hour slices, with per-page coverage whose
  `complete_until` is exclusive while tied states may remain. The cursor
  binds the query, the fixed end, the provider contract and a cumulative
  digest of all history the read has returned, which every continuation
  re-reads (at most 40 verification reads of 100 states; past that no cursor
  is issued, `continuation_verification_limit`). Any change to returned
  history on any earlier page, a purge, a late write, a changed slice-start
  state or a contract change is refused as `STALE_CURSOR`. The native `get_history` tool is not used.
- Each tool sanitizes its whole response once, at a single exit, with the
  known secrets; a redaction makes the result partial. `get_incident_logs` is
  Core-independent (Supervisor only); `get_history_slices` maps to
  `core.basic_rest_read`.
- Catalog: 64 static tools plus 28 delegated reads, 92 total (93 with the
  optional YAML reader). No existing descriptor, schema, permission,
  workflow, signed registry entry or stable-v1 file changes.

## 2.4.1-beta.29 - Safety-critical acknowledgement (HAMCP-213 PR 1)

Builds on 2.4.1-beta.28.

- Compare each automation or script create or update's protected physical
  effects before and after (`physical-effect-comparison-v1`): `none`,
  `equivalent`, `changed` or `unresolved`. Reference-only services never name
  an effect; run mode, abort points (conservative OD-10) and run occupancy
  count.
- Policy `f2-v3`: `equivalent` is `elevated_admin` with plan approval only;
  `changed` or `unresolved` adds the per-object
  `safety_critical_acknowledgement` (Ingress only, authority version 4).
  Unlock and disarm effects always need it (OD-6(b)), and no shortcut applies
  to them. An incomplete execution contract stays `prohibited`. Otherwise the
  Beta 33 retained proof, garage inverse and retry-transfer paths are
  unchanged.
- An effect-capable call with a templated, variable-driven or area, device,
  floor or label target, or a templated service name, is `unresolved`. A
  reference step that can run before an effect is compared in full; any
  change to it is `changed`.
- The comparison is an allowlist: only the keys in the design's
  ignorable-differences table (D2 item 8) are ignored. An `enabled` flag or
  an unknown key on an effect path is `changed`.
- A change past the review bounds (nesting depth, step count, called-script
  depth or count, or more than 32 acknowledged objects) is `prohibited` on
  every route, with
  `safety_critical_review_bounds_exceeded` or
  `too_many_protected_objects_to_review_split_the_change`. The unlock or
  disarm floor is computed first.
- Every called script's fingerprint is bound to the plan and re-read before
  approval is consumed and before each write. A changed or unreadable callee
  refuses as `stale_target_state` (reason `stale_called_script`) with no
  write, on the service path and in F3.
- A called script the same plan updates or deletes is analyzed with its
  current and proposed configurations together, so callers are judged
  against the post-plan callee. Before each caller write the live callee must
  match its pre-plan fingerprint (callee not yet written) or its proposed
  fingerprint (callee already written); otherwise the caller refuses as
  stale with no write, including on F3 resume and recovery.
- Dispatch rechecks the exact acknowledged object set and comparison hash
  independently of the bundle state; plan approval alone never dispatches.
- E013 precision: logbook mentions are not targets, notify routed by name has
  no omitted target, no retry warning outside a retry candidate, recipient
  reason only when recipients change.
- OD-4: `principal_separation_status.reason` is `no_decision_recorded` or
  `not_approvable`.
- New audit events and the stable error codes
  `safety_critical_acknowledgement_required` and
  `safety_critical_acknowledgement_mismatch`.
- Pending `f2-v2` plans must be replanned. An applied `f2-v2` plan is
  admitted only as read-only evidence: as an F3 rollback source, and when
  reverifying its own consumed task.
- Rollback to beta.28 quarantines every plan record written under `f2-v3`,
  terminal ones included (beta.28, like beta.27, accepts only `f2-v1` and
  `f2-v2`; its plan storage is unchanged from beta.27). If the quarantine
  move fails, beta.28 deletes the record; the backup is the protection.
  Procedure: take a fresh Home Assistant backup (it includes the Engineering
  add-on data), finish or reject pending plans, then roll back.
  Execution-task records stay readable.
- On startup, beta.29 restores plan records an older version quarantined,
  before cleanup and recovery. Only records whose canonical bytes, plan
  identifier, namespace and content screen verify are restored. Restoration
  never overwrites, is idempotent and is logged. Anything else stays
  quarantined and is reported in health (`quarantine_restoration`).

## 2.4.1-beta.28 - Core authority recovery and visibility (HAMCP-215)

Builds on 2.4.1-beta.27.

- Retry a failed Core verification with bounded exponential backoff and ±20%
  jitter: 20 s, doubling, capped at 240 s. This replaces the fixed 300 s
  `failure_retry`.
- Pass every non-admitted state (transient retirement, incompatible,
  unavailable, not initialized at boot, changed version or registry
  authority, re-initialization) through one restoration gate:
  `CORE_RECOVERY_CONFIRMATIONS = 2` consecutive complete background
  verifications by the supervisor, spaced about 15 s apart, with the same Core
  identity, version, selected signed-registry authority and admitted reviewed
  contracts. A retirement within 600 s of a restoration needs 3, at doubled
  spacing. Any failure or connection move, and any background or on-demand
  observation of a changed identity, version, registry authority or contract
  set, restarts the count. On-demand verification never confirms or restores
  from any state; it is refused and counted in `recovery_on_demand_refusals`.
- Make the boot exception a one-shot latch per process: only the boot
  sequence's first admission, while the process has never admitted, retired
  or failed, is exempt. Any admission, failure, retirement or non-boot check
  spends it, and only a new process re-arms it, so an application rebuild or
  runtime reconfiguration restores through the full gate. A failed first
  startup check ends the boot retries; the supervisor then recovers on
  backoff pacing.
- Keep a complete but unadmitted observation retired
  (`recovery_state: incompatible`). Re-check it every reconciliation interval
  without backoff; once compatible it passes the same gate.
- Log `core_authority_verification_failed`, `core_authority_retired`,
  `core_authority_capabilities_withdrawn`, `core_catalog_tools_withdrawn`,
  `core_catalog_tools_restored`, `core_authority_recovery_attempt`,
  `core_authority_recovery_confirming`, `core_authority_recovery_reset` and
  `core_authority_restored` at WARNING, and `core_authority_recovery_scheduled`
  and `core_authority_recovery_on_demand_refused` at INFO. Each carries a bounded reason or detail and an `at` timestamp. Probe
  failures are classified into closed `core_probe_*` details.
- Add `home_assistant_core_authority.recovery` to health, with recovery state,
  failure reason, detail and time, retirement, attempt, next-attempt and
  restoration times, and confirmations. Add the counters `recovery_attempts`,
  `recovery_confirmations` (accepted confirmations only),
  `recovery_on_demand_refusals` and `authority_restorations`.
- A lifecycle-socket movement, including the reconnect after a Core restart,
  now waits one confirmation interval (about 15–18 s) before authority returns.
  Core-backed tools refuse during it. Josh accepted this on 2026-10-20, and
  the same wait (about 15 s) after a Core version change, a moved
  signed-registry authority, an incompatible Core becoming compatible, or a
  Core not initialized at boot (which first waits one backoff delay).
- No tool, schema, descriptor, permission, workflow or stored-format change.

## 2.4.1-beta.27 - Recorder settings and unregistered entities (HAMCP-132)

Builds on 2.4.1-beta.26.

- Add `get_recorder_settings`, a read-only tool that reports the recorder's
  effective settings. Each setting carries an `origin` (`configured`,
  `core_default` with the Core 2026.10.1 pin, or `unknown` with a reason).
  The report also covers include and exclude filters with Core's filter case,
  live `recorder/info` runtime state, and, for up to 50 entities, Core's own
  recorded answer next to the filter computed from configuration. A
  disagreement is `filter_drift`.
- Report unwritten settings as `unknown`, never as defaults, when packages,
  `!include`, truncation or an unreadable source could supply them (owner
  decision (v)). `unknown_command` from `recorder/info` means the recorder is
  not set up, never "not recording".
- Never return `db_url`, a `!secret` or `!env_var` reference name, or an
  unrecognized recorder key: the projection is a positive allowlist.
- Sanitize each tool's complete response once, with the known secrets, at a
  single exit point. Nothing is appended afterwards, and a redaction makes
  the report partial.
- Report a written value as `parser_dependent`, not `fails_core_schema`,
  when its YAML 1.1 readings change Core's verdict. Examples are unquoted
  `off` or `yes`, `1:20` and exponent floats. A plain integer is definite,
  and `coverage.yaml_numeric_spelling` discloses that a leading-zero spelling
  such as `010` is not observed. Quoted strings, and `y` or `n`, are definite
  strings.
- Add `get_unregistered_entities`, a read-only tool that lists entities with a
  state but no registry entry. It reports the platform (from
  `entity/source`), whether the state was written directly, and the config
  entry from `search/related` (`ambiguous` when more than one is found). The
  definition location is always `not_determinable`. A truncation is partial.
- Read configuration through the admitted YAML reader for three fixed paths
  (`recorder`, `homeassistant.packages`, `homeassistant`) via a new gateway
  `yaml_config_reader`. The batch allowlist adds exactly
  `recorder/entity_options/get` and `search/related` with `item_type: entity`,
  both with a strict entity-ID pattern. Map both tools in the HAMCP-164 Core
  gate.
- Catalog 90 tools (91 with the optional YAML reader). No existing tool,
  schema, descriptor, permission, workflow or dependency change.

## 2.4.1-beta.26 - certifi 2026.10.19 dependency security release (HAMCP-217)

Builds on 2.4.1-beta.25. Split from HAMCP-215 by Josh's decision so that
other pull requests can merge; HAMCP-215 receives it through `main`.

- Bump `certifi` 2026.7.22 → 2026.10.19 in both hashed locks and
  `build-inputs.json` for GHSA-6q48-6c7w-9gw2 (PYSEC-2026-4320). The bundle
  loses only the `emSign ECC Root CA - G3` root. There are no transitive
  changes, and `requirements.txt` is unchanged.
  `tests/test_hamcp217_certifi_20261019_contract.py` pins the Engineering
  httpx trust.
- No runtime code, tool, schema, descriptor, permission, workflow or
  stored-format change. Stable v1 does not pin certifi.

## 2.4.1-beta.25 - Loaded script configuration (HAMCP-212)

Builds on 2.4.1-beta.24.

- Read script configuration from Home Assistant's loaded configuration. Each
  available, identity-verified script adds the fixed read-only commands
  `script/config` and `search/related` (`item_type: script`) to the dependency
  index's single WebSocket batch (`loaded_config_batch`, renamed from
  `loaded_automation_config_batch`), replacing one delegated
  `ha_config_get_script` read per script. No configuration file is read.
- Raise the batch bound `MAX_BATCH_COMMANDS` from 2,048 to 4,096: two commands
  per source at the provider's 1,000 automation and 1,000 script limits need up
  to 4,000. The bound is still refused before dispatch; 16 stay in flight.
- Use the existing delegated stored read only for a counted, closed set of
  reasons: `blueprint_instance`, `blueprint_reference_nested`,
  `loaded_entity_unavailable`, `pending_write_reload`,
  `loaded_source_unsupported`, `loaded_config_unreadable` and
  `loaded_source_unavailable`. The last two are a failed loaded read: script
  coverage is partial with `loaded_config_unavailable: N`. A self-calling or
  cyclic script fails its search (Core has no cycle guard) and is
  `loaded_config_unreadable`.
- Journal governed script writes before dispatch until Home Assistant's
  reload lands; written-but-not-loaded scripts are `pending_write_unreconciled`.
- Attribute each script's evidence to its source (`direct_ha_api` loaded,
  `upstream_read_gateway` stored).
- Add `script_config_source`, `script_config_source_counts`,
  `script_stored_config_fallback_reasons`, `script_loaded_config_unavailable`,
  `script_pending_write_journal` and `loaded_script_command_count` to the build
  profile. `loaded_config_command_count` now includes script commands.
- Script-aware query fingerprints change once (per-script attribution); the
  DependencyIndex snapshot fingerprint is unchanged. No tool, schema,
  descriptor, permission, workflow or dependency change.

## 2.4.1-beta.24 - Read-only backup inventory (HAMCP-130)

Builds on 2.4.1-beta.23.

- Add `get_backup_inventory`, a read-only tool that reports Home Assistant
  backups: per backup, its date, size, content scope, protection flag, Home
  Assistant version, add-ons, folders, database flag and storage locations;
  a summary with the newest full backup and confirmed off-site copies; the
  automatic-backup schedule, retention, last attempt, last completion and
  result; recent failures; and nine health signals with stated thresholds.
- Read only Core's `backup/config/info` and `backup/info` over the existing
  admin WebSocket authority. No create, restore, delete, download or settings
  path exists.
- Report `partial`, with per-field reasons, whenever a read, location or
  field cannot be read, is out of range or truncated, or text is redacted.
  Each health signal names the inputs it depends on and is `unknown` when any
  of them is unreadable.
- Show an invalid field or list as `null`, never as an empty list, validate
  the schedule time strictly, and keep `omissions` to exactly 40 entries
  with an `omissions_not_listed` marker and a full reason count. A signal is
  `unknown` only when an input is unreadable, and then never claims complete
  evidence; a last action event without its required state is unreadable.
- Never return the encryption key; it is a per-response known secret for the
  shared sanitizer. When the key cannot be positively read, withhold every
  name and error text and alias free-form identifiers. A transformed copy of
  a known key (encoded or split across names) is an accepted residual; see
  `docs/SECURITY.md`.
- Map the tool to `core.basic_websocket_read` in the Core gate. Static tools
  60 (was 59); advertised catalog 88 (was 87), or 89 with the optional YAML
  reader. Every existing descriptor, signed registry, HOLD, support window,
  persisted format, workflow and stable v1 is unchanged.

## 2.4.1-beta.23 - Dependency index from Home Assistant's loaded automation config (HAMCP-209)

Builds on 2.4.1-beta.22.

- Build the dependency index from the loaded automation configuration over
  one authenticated WebSocket connection: two fixed, read-only commands per
  automation (`automation/config`, `search/related`), at most 16 in flight,
  enforced by an allowlist in the client. No per-automation
  `automation_config` REST read on the normal path (HAMCP-171 D3; no config
  file read, D4).
- Keep the stored REST read for blueprint instances, unavailable,
  unreadable or mismatched entries, writes not yet reloaded and a failed
  loaded source, and report every such fallback with its reason in the
  coverage policy and build profile. When the loaded configuration could
  not be read (unreadable, mismatched or a failed loaded source) the index
  is partial (`loaded_config_unavailable`).
- Journal governed automation writes before dispatch (cap 256). A write the
  build cannot account for, or any journal overflow, keeps every build
  partial (`pending_write_unreconciled`); overflow is never cleared by a
  build.
- Show helper and entity-metadata effect-projection values verbatim only
  when Home Assistant's registries admit them. A target must be a registered
  entity, device, area, floor or label ID. A service or domain must be in the
  service registry. A data key must be in that service's schema. Numbers,
  booleans and fixed enum words need no registry. Every value must also pass
  the shared sanitizer and the known-secret check, numbers and enums
  included. Anything else is a `redacted_sha256:` digest, in responses and
  persisted plan files. When registry data is unavailable, values are
  digested and the profile is marked partial for display. The registry
  reads are display-only and use reads Engineering already makes (one
  `GET /services` per build; target registries only when needed).
- The raw effect, profile and index fingerprints are unchanged. The
  aggregate helper evidence fingerprint covers the displayed values, so it
  changes when a value is digested, including when registry availability
  changes. A plan bound to the earlier evidence is then stale and must be
  re-planned.
- Add additive build-profile fields. No tool, input schema, description,
  provider route, signed registry, HOLD, support window, persisted format,
  workflow or stable-v1 change.

## 2.4.1-beta.22 - aiohttp 3.14.4 dependency security release (HAMCP-211)

Builds on 2.4.1-beta.21, which was superseded before publication and is not
re-tagged or re-published. beta.22 is the first published beta with
HAMCP-205's administrator verification.

- Upgrade `aiohttp` from 3.14.3 to 3.14.4 for GHSA-2g87-pp6c-29x5,
  CVE-2026-111063 and CVE-2026-111064, and `yarl` from 1.24.5 to 1.25.1 as
  3.14.4 requires. `requirements.txt`, both hash locks and
  `build-inputs.json` change; no other package changes.
- Pin the inherited library behaviour on Engineering's transports: header
  whitespace stripping on the identity check, the WebSocket byte ceiling and
  fragment rules, single-attempt reads, and HAMCP-200 route guarding under
  yarl 1.25.1's query parsing (`tests/test_hamcp211_aiohttp_3144_contract.py`).
- No runtime code change. Preserve the catalog, input schemas, signed
  registries, HOLD, support window, persisted formats, workflows and stable
  v1 (which still pins `aiohttp==3.9.5`, reported to Josh).

## 2.4.1-beta.21 - Administrator verification for Ingress approval pages (HAMCP-205)

Builds on 2.4.1-beta.20. Superseded before publication; first published in
2.4.1-beta.22.

- Require a Home Assistant administrator on all ten Ingress approval routes
  (plan, F3 and typed inboxes, reviews and decisions). One shared gate needs
  exactly one well-formed `X-Remote-User-Id` and reads the fixed, read-only
  `config/auth/list` command on every request, with no caching. A missing
  identity or non-administrator is refused with 403, and a failed or
  ambiguous lookup with 503, before any governance, F3, typed-service, CSRF
  or device access. Absorbs HAMCP-199.
- Treat an inactive user, the owner included, and a system-generated account
  as not an administrator (review L1).
- Remove the anonymous default approver. Governance refuses a missing or
  anonymous principal with `external_approval_invalid`, and a stored
  anonymous approval is refused at apply and rollback with
  `external_approval_required` and reason
  `anonymous_approval_requires_reapproval`; re-plan and approve as a
  verified administrator.
- Add `approval_identity` to `get_server_health` (refusal counts by reason,
  no user IDs).
- Preserve the catalog, input schemas, signed registries, HOLD, support
  window, persisted formats, workflows and stable v1.

## 2.4.1-beta.20 - Shared sanitizer with identity-only redaction markers (HAMCP-191)

Builds on 2.4.1-beta.19.

- Use one strict sanitizer for every tool. Every rule runs first, then any
  string that still looks like a redaction marker (including keys and
  encoded or folded spellings) is replaced as a whole by
  `[REDACTED:redaction_marker_collision]`. This closes the P1 (secret
  wrapped in a forged marker) and P2 (anchor split by a forged marker) leaks.
- Keep only the markers Engineering produced in the same request, checked by
  object identity against a per-request record (approval review, plan views,
  impact, integrity, reliability, gateway-withheld evidence and the audit
  sink). A byte-identical upstream copy collides.
- Keep beta.19's marker tolerance only for the re-scan of stored plans (D11),
  through one allow-listed entry point. Every plan family (configuration,
  legacy automation, dashboard, backup, helper state, reload, restart) runs
  the strict detector before persisting or returning a new plan, and refuses
  flagged text, the automation identifier included. Follow-up: HAMCP-207.
- Write every governance plan record through one storage chokepoint
  (`ChangePlanRepository.save`). It strict-sanitizes all new strings,
  identifiers included, refuses on creation and in identity, configuration
  and dispatch fields, and redacts in place in evidence, receipts, failures
  and events. Dispatch and recovery state stays byte-exact in 72 exempt
  schema paths whose formats cannot carry free text. Old stored content is
  written back unchanged. Static and runtime writer-enumeration tests guard
  the chokepoint, and flagged identifiers are withheld from response
  metadata (review findings H1g, H2).
- Screen the inbound request ID once at request start and replace a
  token-shaped or known-secret ID with an Engineering-generated one,
  counted in health as `request_id_replacements` (review finding H4).
  Screen every caller-supplied governance-tool identifier at the tool
  boundary before any tool work, refusing with `INVALID_REQUEST` and no echo
  (review finding H1g-residual). Gate dashboard `url_path` and the caller ID
  before any read, and write the dashboard artifact only after the plan
  passes the strict gate (review finding M2). Run the D11 stored-plan
  re-check for contract-v1 records too (review finding L3).
- Add `sanitization` to `get_server_health` (`strict_marker_mode`,
  `marker_collisions`, `marker_collision_refusals`). Look-alike text can now
  block a governed edit, and each refusal is counted.
- Report `completeness: partial` with a bounded `metadata.redaction` summary
  when redaction applied anywhere in the response (including warnings, hints
  and server identity) on the generic delegated read, the held-read canary,
  the YAML reader and dashboard get/list; the delegated read also warns that
  the result is not complete.
- Sanitize Core log history in two passes: every credential rule runs over
  the whole window first (an LF or CRLF credential split across lines is
  still redacted, and the line count is kept), then a marker-like line
  collapses only that line (a CRLF line keeps its `\r`), with bounded `redacted_line_count`, `collided_line_count` and
  `redaction`. Structured-log redaction counters include the first pass.
- Scan or withhold a key whose scan failed (never write the raw key back),
  count evidence truncation from a structural flag, and show
  `(authorization header withheld)` in incident correlation.
- Ordinary data is byte-identical to beta.19 (85-sample corpus: 68
  identical, 17 changed by decision, 0 unexpected). Preserve the catalog,
  input schemas, signed registries, HOLD, support window, persisted formats,
  workflows and stable v1.

## 2.4.1-beta.19 - Prompt verification of slow typed fan and power devices (HAMCP-192)

Builds on 2.4.1-beta.18.

- Poll the entity inline for about 10 seconds after a typed fan or power
  dispatch (reads at about 0, 1, 2, 4, 6, 8 and 10 s, at most 7) and verify
  on the first match. A device that reports a few seconds late is now
  `succeeded_verified` in the original call instead of `observing`.
- Shorten the typed fan/power entity lease from 120 s to 30 s, renewed every
  10 s, so a task that does yield `observing` is re-read by the first sweep
  after about 40-70 s.
- Make one final read at or after the 180 s evidence deadline before any
  manual-review decision (`final_read_at_deadline`, opt-in, used only by the
  typed services). F3 governed executions are unchanged.
- Keep `lock_conflict` with no superseding, and name the blocking task in the
  receipt (`blocking_tasks`, `blocking_tasks_observed_at`, `lease_status`).
  The hints and the lock check share one predicate
  (`DurableLockStore.holder_blocks`), so an expired lease that recovery has
  not yet reconciled is named as `expired_pending_recovery`.
- Add derived, additive receipt hints: `observation_status` and, for manual
  review, `hold_release`.
- Add a governed hold release for a manual-review typed task on the Ingress
  page `/typed`. It shows the requested and freshly read state side by
  side, needs the Ingress principal and a single-use token bound to the reviewed
  facts and readback, refuses if the state changed after review, records a
  fresh readback in an additive sidecar and exactly one audit entry (keyed by
  a stable `hold_release_id`, retried by recovery after a crash or failed
  write, `audit_recorded` set only after an enabled audit logger confirms the
  write, otherwise `false` with `audit_disabled` or `audit_write_failed` and
  backfilled by recovery once auditing is enabled), and never dispatches. The outcome stays `manual_review_required`, reported as
  `hold_released_state_matches` or `hold_released_state_differs`. The
  administrator-role check for every approval page, including `/typed`, is
  deferred to HAMCP-205.
- Preserve the catalog, input schemas, signed registries, HOLD, support
  window, existing persisted formats, workflows and stable v1.

## 2.4.1-beta.18 - Health verdict cache and sweep parent reads (HAMCP-171)

Builds on 2.4.1-beta.17's typed, registered REST routes (HAMCP-200). Josh's 2026-10-18 decisions D1–D6 apply.

- Memoize the pure per-segment sanitizer scan within one health validation
  job (D5). The memo is bounded, bound to the job's sensitive values and
  discarded when the job ends.
- Keep health safety verdicts in process memory between calls for unchanged
  records only (D1). Key: canonical filename, `st_ino`, `st_size`,
  `st_mtime_ns` (from `fstat` of the parsed handle), the SHA-256 of the
  parsed bytes and the detector context. Any change, a new record, a failed
  `fstat` or a key mismatch validates fresh. Any failed scan, storage error,
  quarantine or unexpected worker failure discards every verdict. Verdicts
  are never persisted, are empty at start and are never used by
  authoritative paths.
- Add the optional `get_server_health(deep_storage_audit=true)` input, which
  bypasses and repopulates the cache. It and two description lines are the
  only public descriptor change; the catalog stays at 88. The internal `deep_audit_plan_store` also
  discards every verdict.
- Report cache hits, misses, deep re-scans and invalidations under
  `plan_store_scaling.safety_verdict_cache`. `health_cache_hit_count` now
  counts async calls that reused verdicts.
- Read a parent task in the periodic recovery sweep only for orphan cleanup
  (no dispatch intent) or a terminal child with a recorded readiness fault.
  Dispatch, redispatch, expiry and cancel behavior is unchanged.
- No persisted-format (D6), registry, workflow or stable-v1 change.

## 2.4.1-beta.17 - Typed, registered routes for every Home Assistant REST call (HAMCP-200)

Builds on 2.4.1-beta.16.

- Accept only a typed `Route` in the REST transport. `rest_path` is the only
  way to obtain one, and only for a reviewed template in the closed
  `ROUTE_TEMPLATES` registry. A `Route` cannot be constructed, subclassed,
  mutated, cloned or pickled, and a plain string, including a fixed one, is
  refused as `unbound_request_path` before any session, credential or
  request exists.
- Bind every value through one guard. It refuses the dot segments, `/`,
  `\`, `?`, `#`, NUL and control characters, plus their percent- and
  multiply-encoded forms, and otherwise encodes the value as one segment.
  Before attaching the token, the transport re-encodes the route from its
  binding and requires the normalized URL to equal the template.
- Never follow redirects. The REST transport, the Core re-admission reader
  and the Supervisor self-information reader send `allow_redirects=False`,
  and a 3xx response is a failure.
- Check identifiers at the tool boundary for `get_automation_config`,
  `get_entity`, `get_history` and `automation_reliability_analysis`. An
  invalid value is refused as `invalid_request` ("The identifier is
  invalid.", reason `invalid_identifier`), audited and counted, with no Home
  Assistant request. Handoff generation skips unsafe IDs from Home Assistant
  and reports partial coverage. Governed writes report the refusal as not
  dispatched.
- Narrow automation configuration IDs to `[A-Za-z0-9_:-]`: dotted IDs are no
  longer accepted by `automation_reliability_analysis` or
  `capture_automation_baseline`.
- Remove the compatibility module's standalone ASGI gateway and `main()`
  entry point. The add-on still starts `python -m ha_mcp_engineering`.
- Add a secondary source scan that fails on raw, concatenated or formatted
  request paths, route literals outside `rest_path`, computed templates,
  `.request` aliases and websocket URLs other than the configured one.
- Disclose the corrected past exposure: a crafted identifier could make
  Engineering send token-bearing GET requests to other HA/Supervisor routes,
  including any GET-enabled webhook (which can trigger automations); no
  POST/PUT/DELETE/PATCH was reachable.
- Preserve the catalog, input schemas, signed registries, HOLD, support
  window, persisted formats, workflows and stable v1.

## 2.4.1-beta.16 - Optional reviewed YAML configuration reader (HAMCP-162)

Builds on 2.4.1-beta.15's rollback Core lease, cancel telemetry, expired
pre-intent deadline and gateway audit reason corrections (HAMCP-189 PR B + C)
and 2.4.1-beta.14's Core-authority, unmapped-refusal and durable-cancel
corrections (HAMCP-189 PR A).

- Add the delegated read-only tool `ha_config_get_yaml` for one mapping-key
  path of `configuration.yaml`. Engineering sends a fixed upstream shape
  (`include_content: false`, `include_parsed: true`).
- Refuse every other file (including `secrets.yaml`, `packages/`,
  `configuration.yml` and case variants) and every credential-shaped path
  before route acquisition, Core acquisition and any upstream call.
- Redact on absolute canonical key paths:
  - credential-shaped keys and containers;
  - connection-shaped values, except one strict safe SQLite shape;
  - credential text: userinfo, 13 words and the `pass`/`key` token rule;
  - percent-encoding up to four rounds, NFKC and casefold;
  - PEM, opaque blobs and the existing sanitizer patterns. Opaque blobs
    are also sought with all whitespace removed, so a wrapped header-less
    key body is redacted (A1).

  `!secret`/`!env_var` become typed reference-name markers, trusted only by
  the identity of a marker the same read minted. Values and `!env_var`
  defaults are never returned, and `!include` is never followed.
- Apply the 4,000-node cap to the upstream tree before redaction, so a
  truncated mapping is judged in its returned shape; marker-shaped mappings
  are withheld. Pass every other client-visible field (limitations, include
  and path descriptions, warnings, metadata, error details) through a final
  shared-sanitizer pass with the configured known secrets.
- Trust redaction markers by registry identity only (H3). Upstream text
  that could read as a marker, including encoded, look-alike and
  byte-identical forms, is replaced whole as `redaction_marker_collision`,
  and a mapping with such a key is withheld. Every upstream string runs
  through every rule. The shared sanitizer's default mode for other tools
  is unchanged.
- Screen every emitted string through one function, `screen`, with the
  complete rule set in every one of 21 output positions (H4). Canonical
  keys get the PEM and opaque-blob scanners; path segments are screened
  under the segments above them. Values and list items keep the D12
  exception for key text. A 798-cell rule × position matrix and a
  coverage test pin it.
- Build every HAMCP-162 synthetic secret at runtime from fragments, and
  store the D1 captures and fixtures through a reversible encoding
  (`docs/evidence/hamcp162/codec.py`, `DECODED.sha256`). A test fails if a
  committed HAMCP-162 test, fixture or evidence file matches the
  repository secret-pattern scan.
- Disclose on every success the YAML 1.2 parse (K7), key conversion and
  collapse (K5) and best-effort redaction (D12). Disclose the first-call
  admin caller-token dependency (K1: the component's
  `POST ha_mcp_tools/get_caller_token`) in the description; Engineering makes
  no write or service call.
- Map upstream errors to fixed codes, with no upstream text. HTTP 400 is
  reported as "upstream validation failed or component unavailable" (K2);
  non-UTF-8 and other 500 errors as "upstream read failed" (K4).
- Admit the tool as optional only on the exact complete-descriptor binding
  for ha-mcp 8.4.3 (78 -> 81 upstream tools) and 8.5.0 (77 -> 80):
  - explicit dispositions for every registry version, with no default;
  - excluded from the stock order fingerprint, aggregate admission and signed
    selections;
  - a drift, removal or disposition change between admission and dispatch
    gives zero dispatch;
  - Core mapping: basic REST and WebSocket reads.
- `ha_list_files` and `ha_read_file` stay reviewed and never exposed. The
  catalog grows from 87 to 88 tools (29 delegated).
- Preserve signed registries, HOLD, support window, policy JSON, persisted
  formats, workflows and stable v1.

## 2.4.1-beta.15 - Rollback Core lease, cancel telemetry, expired pre-intent deadline, gateway audit reason (HAMCP-189)

Builds on 2.4.1-beta.14.

- Acquire and consume a Core lease inside `rollback_change` before any fresh
  rollback planning read (configuration, garage inverse and entity metadata),
  run every planning read under an authorizer that revalidates it, and require
  a current lease where a configuration or garage-inverse rollback plan is
  saved, after its last planning read (the configuration builder gains a
  private, default-off save hook for this). Under degraded Core,
  fresh planning is refused before any Home Assistant read as
  `provider_unavailable` / `core_capability_unavailable` and no plan is
  created. Existing and cached rollback plans are still returned locally.
- Begin an observed operational read's upstream attempt only after the Core
  dispatch authorizer passes, so a refused read reports zero upstream
  requests, and refuse a retained-session dispatch whose caller stopped
  waiting.
- Terminate a contract-v3 task whose dispatch authority expired before its
  dispatch intent: bounded retries continue for 600 s after expiry, then the
  F3 runtime ends the child `preflight_rejected` / `plan_expired`, the task
  `failed_pre_dispatch` and the plan `FAILED`, releases its exact locks and
  restores readiness. Only children with no intent, no dispatch count, no live
  claim, no recorded cancel and only their own recorded locks qualify. A task
  saved before its first child record gets the same terminal outcome after the
  same deadline, written locally with no provider contact; cancel and a
  competing first claim keep precedence. Past the deadline the terminal
  write happens locally before any provider or provider-identity contact.
  No new stored string; nothing is dispatched.
- Audit an empty tool name refused as `core_requirement_unmapped` with the
  full unmapped-refusal record and metric, counted once, and audit every
  non-string tool name (including `null`, `false`, `0`, `[]` and `{}`) as
  one generic request with one error count instead of failing the audit.
  Diagnostic logs record only `non_string_tool_name:<type>` for such a name,
  and the MCP SDK's validation warnings keep only a bounded summary.
- Correct the repository's beta.13 release notes: three allowlisted tools are
  not "local state only", and rollback planning read without Core authority.
  The published beta.13 GitHub Release is unchanged.
- Preserve the 87-tool catalog, input schemas, signed registries, HOLD,
  support window, persisted formats, workflows and stable v1.

## 2.4.1-beta.14 - Core authority before "already satisfied", exact unmapped refusal, durable cancel (HAMCP-189)

Builds on 2.4.1-beta.13's fail-closed Core gateway.

- Acquire and consume a Core lease before any governed F3 preflight read, run
  every preflight read under an authorizer that revalidates it, and revalidate
  after the reads. Under degraded Core, a step whose target is already reached
  is refused before any Home Assistant read as
  `provider_unavailable_pre_dispatch` / `dispatch_authority_unavailable`, with
  no verified outcome and no approval consumption. Under admitted Core the
  HAMCP-181 `succeeded_verified` / `desired_state_already_reached` outcome is
  unchanged. Fan and power steps are unchanged.
- Admit the final dispatch call only after the pre-dispatch checks consume the
  dispatch authority, and only while it revalidates.
- Refuse an F3 operation with no Core route as `core_requirement_unmapped`
  before any read, lease or approval consumption; refusal codes are a closed
  set. Every registered F3 operation has a Core route today.
- Record an operator cancel durably (`operator_cancel_requested`) before any
  provider contact, from the stored provider identity, so cancel succeeds
  during an ha-mcp outage or identity drift. Every recovery pass checks for a
  recorded cancel before and after each await that precedes execution and
  never dispatches a cancelled task; a restart between the child cancel and
  the public event still projects `cancelled_pre_dispatch`. The cancel result
  adds `provider_contacted: false`. Cancel after a dispatch intent is still
  refused.
- Preserve the 87-tool catalog, input schemas, signed registries, HOLD,
  support window, persisted formats, workflows and stable v1.

## 2.4.1-beta.13 - Core gateway fails closed for unmapped tools (HAMCP-164)

Builds on 2.4.1-beta.12's audit hardening.

- Refuse any tool name with no Core requirement mapping at the gateway,
  before Core acquisition and before any provider, upstream or Home Assistant
  call: `CoreRequirementUnmapped`, `unsupported_operation`, reason
  `core_requirement_unmapped`, not retryable, with zero-attempt telemetry and
  a value-free audit record. A missing mapping no longer implies Core
  independence.
- Declare the 16 Core-independent native tools in a closed, immutable,
  exact-name allowlist, each with a basis and justification; `server_info` and
  `get_server_health` remain conditional on `check_ha`. Ambiguous route tables
  refuse to import.
- Recognize delegated reads only while currently published as `delegated`
  read-gateway capabilities; their Core requirements and withholding are
  unchanged.
- No working tool changes behavior. Unknown or withdrawn names now receive
  `CoreRequirementUnmapped` instead of the MCP SDK's `Unknown tool` error.
- Correct stale MCP SDK version comments and test wording (comments and
  documentation only).
- Preserve the 87-tool catalog, signed registries, HOLD, support window,
  persisted formats, workflows and stable v1.

## 2.4.1-beta.12 - Audit hardening (HAMCP-184)

Builds on 2.4.1-beta.11's MCP SDK 1.30.0 security upgrade.

- Fail closed on provider dispositions (F-05): an absent surface or unknown
  value reads `held`, and the registry loader refuses a reviewed entry without
  explicit dispositions for all four provider surfaces. The five legacy
  entries (7.14.1-8.2.0) now declare their dispositions explicitly. ha-mcp
  8.2.0 backup and lifecycle become `held` (no capability-specific review);
  every other effective disposition is unchanged, and the production 8.5.0 and
  rollback 8.4.3 entries are byte-identical.
- Validate the caller's `expected_plan_hash` on F3 re-apply of an existing
  task (F-01), refusing an empty or wrong hash with `approval_hash_mismatch`
  before any dispatch or state change. A matching replay is unchanged.
- Report principal separation truthfully (F-02): an approval or rejection by
  the anonymous Ingress fallback principal stores and displays
  `principal_separation_enforced: false`, with a `principal_separation_status`
  reason (`anonymous_fallback_principal`); identified principals keep `true`.
  Older records are projected, not rewritten. Approval eligibility, flow and
  elevated-class behavior are unchanged.
- Check the generated add-on matrix runner labels, not a declared constant, in
  the CI runner guard (F-06); `ci.yml` is unchanged.
- Preserve the 87-tool catalog, signed registries, HOLD, support window,
  persisted formats, workflows and stable v1.

## 2.4.1-beta.11 - MCP SDK 1.30.0 security upgrade (HAMCP-188)

Builds on 2.4.1-beta.10's truthful dispatch facts.

- Upgrade `mcp` from 1.28.1 to 1.30.0 for GHSA-84m7-p3x7-pcfv /
  CVE-2026-59951 (stateful Streamable HTTP sessions never reclaimed). Only
  `mcp` changes: requirements, both locks with the reviewed wheel hash, the
  build-input inventory and the reviewed SDK version guard.
- Inherit the SDK fix: in stateful mode, refused opening requests, DELETE and
  idle sessions are reclaimed, and idle now means no request in flight. The
  SDK's own 4 MiB body and 10,000-session limits sit behind Engineering's
  2,000,000-byte gateway and 1,024-session caps. The outbound client follows
  only method-preserving redirects that stay on the same origin or are a
  same-host, default-port HTTP→HTTPS upgrade.
- Add offline contract tests for batch refusal, protocol negotiation, session
  reclamation and outbound redirects.
- Preserve the 87-tool catalog and every descriptor, fingerprints, signed
  registries, HOLD, support window, storage formats, workflows and stable v1
  (which still pins `mcp==1.9.0`; a separate owner decision).

## 2.4.1-beta.10 - Truthful dispatch facts on every surface (HAMCP-181 PR1)

Builds on 2.4.1-beta.9's truthful entity-registry error results.

- Derive the dispatch facts once, from the stored F3 records, and publish
  them on every apply, plan, task, receipt, refusal, audit, health,
  reconciliation and admin surface and on typed fan and power receipts:
  `dispatch_phase`, `provider_dispatch_occurred`, `changed_by_engineering`
  where proven, `attempt_counts_basis` beside every stored counter, and
  `dispatched_at_basis` with `dispatch_intent_recorded_at` and
  `provider_response_recorded_at`.
- Keep fan and power `dispatched_at: null`; publish `null` with
  `call_not_sent` for a governed task whose provider call was proven not
  sent; keep every other stored value.
- Claim "rejected, not changed" only for automation or script REST 4xx and
  entity-registry `unauthorized` with permission denied; every other
  confirmed failure with a response stays mutation-unproven, and a dispatch
  result with an uncertainty code (including beta.9's registry error result
  after send) stays send-uncertain through readback.
- Make duplicate-apply (F-03) and cancellation wording follow the phase, stop
  labelling a local configuration refusal as a provider response, project the
  stale F3 `plan.operational.dispatch` block from the facts, and relabel the admin
  "Dispatch count" as "Dispatch intents".
- Preserve every status, state, terminal outcome, stored counter and
  timestamp, retry and eligibility rules, persisted formats, signed
  registries, HOLD, support window, workflows and stable v1. The backup,
  lifecycle and helper-state gateway audit labels are unchanged (disclosed
  limitation).

## 2.4.1-beta.9 - Truthful entity-registry error results (HAMCP-183)

Builds on 2.4.1-beta.8's dependency-scoped dashboard write admission.

- Record a sent `config/entity_registry/update` answered with an error result
  other than `unauthorized`/`forbidden` as uncertain (`dispatch_indeterminate`,
  `provider_error_after_send`) instead of confirmed non-mutation, because Core
  can assign the entry and still answer `unknown_error` (OD-15).
- Settle it by the existing registry readback: the planned state is
  `succeeded_verified` with rollback offered, the prior state is
  `verification_mismatch`, any other state is `manual_review_required`
  (`readback_matches_neither_plan_nor_prior`), and an unavailable readback
  stays `observing` until manual review. Recovery applies the same mapping from
  the persisted dispatch diagnostics; nothing is redispatched.
- Keep authorization refusals confirmed non-mutation and Engineering's pre-send
  refusals unchanged; correct the gateway comment.
- Preserve task states, terminal outcome strings, durable formats, the signed
  registries, HOLD, support window, workflows and stable v1. This fix gates
  HAMCP-182 publication.

## 2.4.1-beta.8 - Dashboard-write dependency-scoped admission (HAMCP-177)

Builds on 2.4.1-beta.7's delegated platform reads.

- Admit dashboard write authority on exactly `ha_config_get_dashboard`,
  `ha_get_skill_guide` and `ha_config_set_dashboard`, each present once and
  matching every reviewed contract component, with server identity, release,
  protocol, attestation, revocation, HOLD, the `admitted` dashboard
  disposition, Core authority and same-session revalidation preserved. Other
  advertised tools grant nothing and stay unexposed and undispatchable; the
  authority evidence is unchanged for the 77- and 80-tool catalogs.
- Refuse `create_dashboard_update_plan` without admitted write dependencies as
  non-retryable `provider_unavailable` (`dashboard_provider_not_admitted`).
- Record a Core authority refusal immediately before the setter call as
  confirmed no dispatch instead of an uncertain outcome: failed after the
  saved-intent boundary (`failed_post_dispatch`); no setter message sent; no
  change made; never redispatched. The evidence, apply result, task read,
  replay refusal and audit state `setter_call_not_sent` true,
  `provider_dispatch_occurred` and `dispatch_performed` false,
  `changed_by_engineering` false and `intent_recorded` true; the truthful
  pre-send phase is HAMCP-181. Every other transport error stays
  conservatively dispatched.
- Preserve the whole-catalog validator for the read gateway, backups and
  lifecycle; the signed registries, HOLD, support window, durable formats,
  workflows and stable v1.

## 2.4.1-beta.7 - Delegated platform health, add-on and integration reads (HAMCP-129)

Builds on 2.4.1-beta.6's typed power and fan admission repair.

- Admit `ha_get_system_health`, `ha_get_app` and `ha_get_integration` at
  ha-mcp 8.4.3, 8.5.0 and 8.6.0 through Engineering-owned wrappers bound to
  each exact input-schema fingerprint and source commit.
- Close the public schemas and build the only upstream arguments; apply
  `slug`, `domain` and `entry_id` as Engineering-side filters without sending
  their upstream modes; refuse `include_options`, `include_schema`,
  diagnostics, config checks, the full ZHA dump, the add-on store and
  `repository` before dispatch.
- Project every result through a positive output allowlist with list and
  string caps; mask e-mail-like title substrings; withhold upstream error
  text and warnings; refuse `include_stats` when a stats-free snapshot shows
  more than 32 started add-ons (a sampled bound); report unavailable stats as
  `partial` with `stats_unavailable`.
- Keep signed-only ha-mcp reuse at the 25 base delegated reads and withhold
  only the three unbound platform wrappers, reported as
  `platform_read_binding_absent`. Signed entries that bind the earlier 8.4.3
  policy digest keep that exact base policy through one enumerated,
  digest-verified legacy binding; no other digest is an alias.
- Catalog 84 to 87 tools (28 delegated reads); regenerate the compiled
  ha-mcp release registry evidence identities for the new counts.
- Preserve the owner-signed Core registry, HOLD, support window, durable
  formats, workflows and stable v1.

## 2.4.1-beta.6 - Typed power and fan admission repair (HAMCP-175)

- Admit typed power and fan sessions on their three required upstream tools
  (each matched against every reviewed contract component) instead of the
  whole catalog, so unrelated ha-mcp additions no longer refuse them; any
  other tool name is refused and the generic read gateway is unchanged.
- Surface pre-dispatch admission refusals as bounded, non-retryable
  `provider_unavailable` across MCP SDK exception groups.
- Count and finish every provider exchange so `upstream_attempted` is truthful.
- Return no task pointer when a failure or cancellation happens before the
  declaration is saved; keep it once a declaration exists or its state is
  unknown.
- Preserve tools, public descriptions, schemas, routing, registries, durable
  formats, workflows and stable v1.

## 2.4.1-beta.5 - Deep health survives the idle recovery sweep (HAMCP-168)

- Defer only the idle historical recovery-cursor write while a deep-health
  scan holds its fence, for at most three consecutive fenced sweeps, so an idle
  scan longer than the 30-second cadence no longer fails as superseded.
- Keep every real recovery, child, lock, task and plan write superseding the
  scan; the public error code, message, details and cause are unchanged.
- Defer the refusal diagnostic warning to a separate logging-isolation task;
  no logging change is included.
- Preserve tools, schemas, routing, admission, registries, durable formats,
  workflows and stable v1.

## 2.4.1-beta.4 - Governed entity-registry metadata administration (dormant)

- Add `create_entity_metadata_plan` for one entity's registry name, icon,
  aliases, area, user-hidden flag, existing labels and categories, approved and
  applied through the existing governed plan tools with exact readback.
- Require the new Core profile `core.entity_registry_metadata_operation`; no
  signed registry entry selects it, so every supported Core fails closed with
  no Home Assistant request until a separate owner-signed admission.
- Refuse unsupported fields and undeclared arguments before any read; dispatch
  only a closed registry update; skip the YAML configuration check for this
  registry-only write.
- Report an already-present final state as not dispatched and keep that plan
  terminal across replay, state reversion, restart and rollback attempts.
- Preserve the 21 existing Core contracts, probe fingerprints, signed
  registries, beta.3 public descriptors, stable v1, durable formats and
  workflow permissions. Label creation, enable/disable and exposure remain
  later work.

## 2.4.1-beta.3 - Exact ha-mcp 8.6 pairing, cooperative health and diagnostics

- Add exact 8.6 reference/component catalogs, closed read adapters and skill-guide
  migration, preserving 25 reads and existing governed fan/power/dashboard routes.
- Bind Core 2026.10.0/8.6 to beta.2's unchanged October probe and fingerprints;
  retain September and 8.5 behavior, signed authority and withheld capabilities.
- Add bounded native-architecture CI coverage for both Core versions, profiles
  and packaging forms, with immutable inputs and owned cleanup.
- Collect explicit asynchronous deep health once per record with cooperative
  yields and validated record reuse; preserve storage-fault attribution,
  canonical parent identity, cancellation and inverse-lock reporting.
- Record bounded Core reconciliation failure reasons and successful failure
  retries without changing signed authority or the 300-second retry policy.
- Preserve the distinction between synthetic responsiveness evidence and
  installed behavior; the historical October disconnect's cause remains unproved.
- Preserve stable v1, durable ownership/recovery, dependency locks, workflow
  permissions and previous evidence. Upstream installation, HACS startup effects,
  household acceptance, Govee and HAMCP-151 remain separate decisions.

## 2.4.1-beta.2 - Exact October Core device-registry compatibility

- Add the separately selected October `next_name_part` schema and probe without
  changing historical schemas, signed fingerprints or effective-area semantics.
- Preserve all 83 public descriptors, 21 capability contracts, exact ha-mcp
  8.5.0, signed journals, dependency locks, durable formats and stable v1.
- Retain independently reconciled actual-Core 2026.10.0 native-amd64 evidence
  for all 21 profiles, both providers, Alarmo, baseline capture and garage rules.
- Keep production registry signing and installed October acceptance separate;
  neither a beta.2 installation nor a signature alone completes both steps.
- Preserve completed garage recovery evidence; no new household drill, Govee,
  HAMCP-151, ha-mcp 8.6.x or Core upgrade is included.

## 2.4.1-beta.1 - Governed garage configuration recovery

- Add the reviewed exact inverse of a durably verified HAMCP-135 forward prefix,
  with fresh elevated approval, whole-bundle checks and script-last restoration.
- Retain continuous lock ownership between inverse children, check deadlines
  inside the transfer transaction and preserve recovered cancellation without
  masking genuine storage faults or repeating dispatch.
- Preserve partial/unknown outcomes, historical prohibited plans, all 83 public
  descriptors, 21 Core profiles, signed authority, dependencies and stable v1.
- Continue Josh's development track directly from RC1 to the next patch beta.1;
  retain release sequencing checks and all owner publication/deployment controls.
- Keep D2 separate: original-script restoration restores its known retry weakness;
  activation, active-run settlement and household consequences need acceptance.
- Exclude Govee, HAMCP-151 and ha-mcp 8.6.0. Carry the unresolved RC1 projection
  warning forward; this release makes no claim to repair that separate record.

## 2.4.0-rc.1 - Release candidate from accepted beta.16

- Promote the accepted beta.16 Engineering implementation and update only the
  multidict dependency from 6.8.0 to 6.9.1 for CVE-2026-104874. Both hash locks
  and the build inventory carry the reviewed correction; all other pins remain.
- Preserve Engineering runtime logic, providers, storage and workflows. This
  security correction changes the dependency payload and requires fresh validation.
- Preserve all 83 descriptors, 21 Core profiles, exact ha-mcp 8.5.0 admission,
  signed applicability and the existing technical Beta installation identity.
- Carry forward bounded analysis, baseline capture, verification, F3 and exact
  garage forward-eligibility behavior with their disclosed limitations.
- Keep garage governed rollback/D2, Govee administration, HAMCP-151 restart and
  ha-mcp 8.6.0 work separate. RC/GA acceptance does not authorize household work.
- Require exact-source release review/CI, publication and bounded installed
  acceptance before the separate 2.4.0 GA transition. Stable v1.1.2 is unchanged.

## 2.4.0-beta.16 - Bounded garage configuration eligibility

- Admit only the proved minimal retry-removal or complete caller-owned retry
  transformation through the existing externally approved configuration route.
- Preserve all 11 positive guards in the full design, its response protocol,
  policy rechecks, wait durations and accepted caller modes.
- Require active F3, whole-baseline and prefix checks, final-bundle verification
  and existing one-dispatch ownership; no legacy-writer fallback is available.
- Keep prohibited script restoration unavailable and caller-only recovery
  explicitly partial. D2 still gates household application; no live action is
  authorized by installing this capability.
- Preserve all 83 descriptors, 21 Core profiles, signed applicability, provider
  admission, durable formats, dependencies, workflows and stable v1.1.2.
- Govee package administration and HAMCP-151 restart work remain separate.
  Source/disposable proof, release validation and installed read-only acceptance
  are distinct from a future household configuration change.

## 2.4.0-beta.15 - Bounded readiness and dashboard integrity analysis

- Remove retained-history scans from ordinary F3 request readiness; keep reads
  available after startup while execution faults still refuse new F3 applies.
- Reconcile exact terminal child completion faults, including no-dispatch cases,
  without replay, consumed approvals or weakened audit/storage/hold checks.
- Add one bounded dashboard analyzer with literal references, configured controls,
  explicit partial coverage, private frozen continuations and accurate telemetry.
- Preserve the previous 82 descriptors and all Core profiles; the catalog is
  83 = 58 native + 25 delegated. No new signed capability is required.
- Correct baseline capture retryability and source-versus-configuration errors.
- Preserve durable formats, stable v1, approval policy and dependency pins. The
  separate F3 namespace-capacity issue remains open; no retention cleanup is added.
- Require combined source/CI, disposable dashboard and installed acceptance
  evidence. This entry does not assert deployment or authorize household actions.

## 2.4.0-beta.14 - Native automation-baseline capture

- Add one bounded read-only capture tool for loaded automations, including off
  objects, with canonical IDs, exact ephemeral configuration hashes and explicit
  partial/non-atomic coverage. Continuations read a frozen in-memory snapshot.
- Preserve the offline fingerprint/comparison contract and all legacy unknowns.
  Registry lineage distinguishes recreated anchors but not restored clones.
- Add one signed-gated Core profile; keep the journal unchanged. Source catalog
  is 82 = 57 static + 25 delegated; the preceding descriptors/profiles remain.
- Extend the existing exact-Core disposable lane with synthetic capture/export/
  comparison and observed read intervals; preserve workflow permissions/pins.
- No writes, automatic captures, fallback, approval changes or stable-v1 changes.
  Publication, signed activation, deployment and installed acceptance stay separate.

## 2.4.0-beta.13 - Offline audit comparison and validation isolation

- Carry forward the reviewed offline automation-baseline validator/comparator,
  including chronological/non-duplicate capture checks and explicit unknowns.
  It adds no MCP tool, live collector or automatic inventory capture.
- Supersede the unpublished beta.12 candidate with a new release source that
  includes the Alarmo responsiveness-test isolation correction. Preserve its
  fixture, default natural GC and timing limits; no production latency fix is
  claimed. Earlier failed publication evidence remains unchanged.
- Preserve all 81 descriptors, 20 Core profiles, signed applicability, providers,
  approval/execution behavior, dependencies, workflows and stable v1.1.2.
- Separate offline utility validation, publication and installed acceptance;
  no new signing/activation or repeat household write canary is required.

## 2.4.0-beta.11 - Bounded Alarmo configuration inspection

- Add one native read-only inspector with positively selected evidence, exact
  panel scope, explicit partial/non-atomic coverage and bounded cached pagination.
- Preserve all prior descriptors and 19 Core contracts; the healthy catalog is
  81 = 56 static + 25 delegated, with one additional semantic Core read profile.
- Add reviewed capability-extension preparation and required disposable
  Core/Alarmo integration; production signing/activation remains separate.
- Update PyJWT 2.14.0 to 2.15.0 for GHSA-42vr-xj54-vc7v, preserving all other
  dependency pins, base image and architecture policy.
- Preserve household operation, approval, recovery, storage and stable-v1
  boundaries. No Alarmo actions or generic integration forwarding are exposed.
- Require installed source assurance, signed admission and useful read acceptance
  separately from source validation and release publication.

## 2.4.0-beta.10 - Bounded logbook reads and response processing

- Honor explicit requested intervals through 168 hours with one bounded native
  GET; cap acquisition and JSON processing, retain whole sanitized partial
  evidence, and preserve HTTP failures without retry, redirect or fallback.
- Classify concurrent reads as retryable logbook_busy (409) with zero additional
  requests. Preserve the single worker, cancellation lifetime and no-backlog rule.
- Avoid repeated whole-response serialization while preserving action receipt
  facts. Truncation metadata adds omission count/completeness fields and can
  remove an additional optional field near the limit.
- Disclose the changed get_logbook description and partial data-object shape;
  input signatures, annotations and 80-tool count remain unchanged. Preserve
  beta.9 health, provider/authority/approval boundaries and frozen stable-v1.
- Separate synthetic timings from installed behavior. Publication, assembled
  Core integration, deployment and installed acceptance retain their own gates.


## 2.4.0-beta.9 - Cold governance-health responsiveness

- Validate detached persisted-plan records in one pure worker per service during
  public cold health reads; yield owner-loop policy/lifecycle work between records.
- Preserve fail-closed validation, generation checks, concurrent owner approvals,
  expiry and current provider/authority observations. Serialize readers and drain
  canceled validation before new work; no background cache or lifecycle publisher.
- Retain beta.8 warm reuse and report remaining synchronous costs honestly.
  Source tests prove responsiveness, not production heartbeat causality or
  installed approval-to-dispatch continuity; test that cold interval separately.
- Keep 80 tools, schemas, authority, persisted formats, dependencies, workflows,
  installation settings and frozen stable-v1 unchanged. No new namespace,
  retry or fallback; preserve inherited recovery limitations and completed F028.
  Alarmo is excluded. Publication, deployment and installed acceptance are separate.

## 2.4.0-beta.8 - Governance health-cache correctness

- Reuse history aggregates under their captured plan/task generations; reject
  observed mixed-generation builds, including task saves during metadata refresh.
- Preserve expiry/restart deadlines, clock rollback, live locks/provider health,
  failure visibility and independent returned data. Evaluate F3 health once per
  public call; retain existing approval, dispatch and recovery authority.
- Reduce repeated synthetic history work without claiming installed latency,
  a heartbeat/authority remedy, or elimination of synchronous cold/F3 scans.
- Keep all 80 tools, schemas, stored formats, installation settings, dependencies,
  workflows and frozen stable-v1 unchanged. No new namespace or migration. Retain
  beta.6/beta.7 recovery limitations and completed acceptance; Alarmo is excluded.
  Publication, deployment and installed acceptance remain separate.

## 2.4.0-beta.7 - Configuration verification and dated re-verification

- Preserve literal standalone trigger-condition IDs in verification; refuse
  unsupported comparisons before that operation consumes approval or dispatches.
- Add native configuration-task re-verification with exact original history,
  reconstructed approval/consumption witnesses, current read authority, all-object
  readback/check and bounded durable supplementary receipts. No configuration
  resend, device action, renewed approval or original-outcome rewriting.
- Preserve dated replay and truthful partial/refusal/uncertain-persistence results;
  no automatic re-verification, retries, fallback or evidence pruning. Keep the
  optional receipt namespace during rollback and preserve beta.6 recovery limits.
- Catalog: 80 tools (55 static + 25 delegated). Preserve existing input contracts,
  admission, installation settings, dependencies, workflows and frozen stable-v1.
  Alarmo is excluded. Release preparation does not establish installed acceptance.

## 2.4.0-beta.6 - F3 lock persistence and exact recovery

- Separate a 256-lock capacity from unchanged evidence limits; support complete
  configuration unions above sixteen locks and refuse excess before acquisition,
  approval consumption or provider dispatch.
- Preserve failures and exact fenced cleanup when token recording fails. Recover
  only proven terminal zero-dispatch tokenless configuration children by binding
  exact generations before release; ambiguous ownership remains unresolved.
- Prevent conflict-audit transaction inversion, retain binding-audit work across
  restart and report fixed cleanup diagnostics without masking primary failures.
  Surface bounded current retained/expired/pending diagnostics.
- Deployment can automatically settle qualifying internal records. Preserve
  current evidence and compatible recovery before separate deployment approval.
  Beta.5 cannot read expanded token records above sixteen; an older binary or
  stale execution-state restore is not a sufficient recovery plan.
- Preserve the 79-tool catalog, providers/approval boundaries, installation
  settings, dependencies, workflows and frozen stable-v1. The separate Alarmo
  inspector is excluded. Source preparation is not installed acceptance.

## 2.4.0-beta.5 - Bounded automation lifecycle analysis

- Add static interruption-hazard findings for supported trigger holds and inline
  delays/waits to the existing automation reliability analysis, with exact
  configuration paths, conditional consequences and bounded review notes.
- Exclude disabled/proven-unreachable steps, preserve conditional findings under
  unresolved error continuation, and report unsupported/dynamic syntax,
  stored-script/blueprint gaps and truncation explicitly. Freeze lifecycle
  evidence across continuation pages without changing legacy accounting.
- Preserve tool inputs, provider collection, foundational error behavior,
  the 79-tool inventory, execution authority, stored formats and stable-v1.
  This first inline increment does not prove observed execution or restart
  recovery. Source preparation does not establish publication or deployment.

## 2.4.0-beta.3 - Dashboard capacity and bounded diagnostics

- Raise existing-dashboard patch capacity from 16 to 256 semantic leaves with
  unchanged array-suffix accounting, operation/byte/depth/node bounds and full
  approval projection. Retain exact targets, stale-state checks, one-dispatch
  execution and authoritative readback.
- Report the actual count, limit and fixed constraint/stage for oversized
  patches while preserving public error identity and excluding configuration
  content. Keep unrelated compiler errors unchanged.
- Preserve the 79-tool inventory, provider contracts, authority, stored formats,
  installation settings and frozen stable-v1. The provider read/save interval
  remains non-atomic; restoration needs a separately approved exact plan.
  Source preparation does not establish publication or installed acceptance.

## 2.4.0-beta.1 - Bounded script dependency evidence

- Add canonical script configuration evidence to existing dependency diagnostics,
  including renamed and disabled identities through the admitted internal reader.
  Report partial inventory, source-local failures and dynamic/blueprint opacity.
- Isolate script evidence from the shared helper execution/consequence ledger.
  Preserve provider authority retirement, bounded collection and zero fallback.
- Preserve the 78-tool catalog, public schemas, stored formats, installation
  identity and frozen stable-v1. No script execution or new write is included.
  Source materialization does not establish publication or installed acceptance.

## 2.3.0 - Stable Engineering release

- Promote the accepted RC2 implementation through a version/documentation-only
  transition. Preserve runtime behavior, all 78 tool contracts, signed Core
  authority, provider boundaries and historical projection compatibility.
- Keep the existing technical Beta installation, options, data formats, image
  path and dependencies. No migration or new device cycle is required.
- Carry RC2 acceptance with its original attribution and limitations; require
  fresh stable candidate validation, publication and installed artifact binding.
  Frozen historical stable-v1 1.1.2 remains unchanged.

## 2.3.0-rc.2 - Terminal historical plan readability

- Restore supported reads of reviewed expired-helper and rejected automation
  writer families with original terminal status, policy and immutable hashes.
- Preserve refusal of damaged or unsupported records, task/approval/dispatch
  evidence and persistence-unsafe proposals. Bound malformed-history failures
  without interrupting unrelated reads.
- Count these three compatibility profiles separately from projection failures,
  with no authorization effect, persisted-record rewrite or new execution path.
- Preserve the 78-tool catalog, providers, signed Core authority, installation
  configuration, controlled dependencies and frozen stable-v1. Require RC2
  publication/image binding and separately authorized original-record readback
  before stable promotion; no new household device cycle is required.

## Unreleased - Configuration metadata separation

- Treat Home Assistant automation/script `category` as bounded read-only
  entity-registry metadata rather than REST configuration. Exclude it and
  top-level `id` from provider binding, dispatch, behavioral diffs, and exact
  verification while warning reviewers that configuration writes preserve it.
- Reject unknown automation top-level fields and category-bearing creates
  before approval or dispatch. Advance the automation normalization contract to
  3 and configuration-resource normalization contract to 2 so older pending
  plans cannot silently gain authority under the corrected semantics.
- Classify exact configuration-endpoint 4xx responses as received provider
  rejections with zero provider mutations while retaining indeterminate,
  readback-only handling for transport loss, timeouts, 5xx, and other uncertain
  outcomes.
- Preserve Beta 26 plan-store scaling, Beta 22 approval projection, Beta 20 F3,
  Beta 25 exact 8.1.1 provider/tool behavior, zero fallback, public schemas,
  and stable v1.1.2 unchanged.

## 2.2.0-beta.26 - Plan-store/query/recovery scaling

- Add rebuildable navigation for active plans, approval challenges, recovery
  work, and execution tasks while retaining persisted plan/task/approval/F3
  records as the only authorization and execution authority.
- Apply list limits before plan deserialization, resolve approval detail
  directly, restrict periodic recovery to active candidates, and use bounded
  task aggregates plus a generation-bound governance health cache.
- Add deterministic 130, 1,000, and 10,000-terminal-plan acceptance with
  record-touch and latency evidence, derived-state rebuild/tamper/expiry tests,
  and bounded hot-path observability.
- Preserve Beta 11 restart protections, Beta 22 approval projection, Beta 20
  F3 semantics, Beta 25 exact 8.1.1 provider/tool behavior, zero fallback, and
  stable v1.1.2 unchanged.

## 2.2.0-beta.25 - ha_search automatic-read promotion

- Promote only `ha_search` to `automatic_read` for exact reviewed `ha-mcp`
  8.1.1 after its successful Beta 24 positive-path live canary. Preserve every
  reviewed input, description, annotation/security, output, and runtime
  contract and route ordinary calls through `upstream_read_gateway` with no
  fallback.
- Keep `ha_get_operation_status` as the only `held_for_canary` tool. Exact
  8.1.1 now accounts for 78 advertised tools, 25 automatic reads, one held
  read, 49 Engineering-local tools, and 74 total runtime tools.
- Retain exact 8.0.0 and 8.1.0 classifications, the held-read canary
  implementation, governance and Dashboard behavior, strict exact-release
  admission, secure dependency pins, and stable v1.1.2 unchanged.

## 2.2.0-beta.24 - Evidence-only held-read live canary

- Add one read-only Engineering-native `run_held_read_canary` tool. It is bound
  to the caller-supplied active exact compatibility-entry ID and can dispatch
  only a tool that remains classified `held_for_canary`.
- Revalidate the reviewed input, description, annotation/security, output, and
  runtime contracts before same-session upstream dispatch. Reject automatic,
  mixed, write, high-risk, prohibited, unsupported, unreviewed, mismatched, or
  quarantined tools without fallback.
- Return sanitized bounded evidence with truthful success, partial, and failure
  status; validate declared output contracts; and audit only bounded routing
  and outcome fields without caller payloads or upstream result content.
- Preserve 24 automatic delegated reads and Dashboard provider behavior.
  `ha_search` and `ha_get_operation_status` remain held and absent from the
  dynamic catalog. Canary execution never promotes a tool or mutates policy,
  governance, execution-task, configuration, service, or Home Assistant state.

## 2.2.0-beta.23 - Evidence-bound compatibility-family admission

- Add a strict review-time compatibility-family compiler that emits one exact
  runtime entry only after two deterministic captures and immutable source,
  standalone, add-on, policy, provider, and decision evidence agree. Runtime
  authority remains exact-entry-only; no wildcard, latest, or semver inheritance
  exists.
- Admit exact `ha-mcp` 8.1.1 at `ha-mcp-v8.1.1-e1d76a6e`. Preserve all 78
  8.1.0 tool contracts and classifications, 24 automatic reads, two held reads,
  provider contracts, complete accounting, and zero fallback.
- Add selective automatic-read and provider holds, exact release-specific
  revocation with historical audit visibility, explicit descriptor-normalization
  rules, and strict family-decision/digest validation.
- Verify the 8.1.1 private `websockets==17.0.1` tree and scoped custom-component
  packaging against disposable pinned Home Assistant without importing or
  replacing its shared websocket distribution.
- Preserve Beta 22 approval review, Beta 20 F3 behavior, stable 1.1.2, public
  tools, task schema 1, approval authority 3, and exact 8.1.0 behavior.

## 2.2.0-beta.22 - Complete approval review correctness

- Persist a deterministic, versioned semantic projection for every supported
  configuration operation before a plan can create an external approval
  challenge. Reject unreviewable, non-serializable, incomplete, or genuinely
  oversized proposals with a stable domain outcome and no approval or F3 task.
- Bind the complete projection digest into F2 policy authority, the exact plan
  hash, and transitively the unchanged F3 prepared-operation hash. Tampered
  targets, order, changes, values, schema, completeness, prepared configuration,
  or digests fail closed before dispatch.
- Replace the bounded 200-character/action-count review reconstruction with the
  persisted authoritative before/after projection. Render all one-to-eight
  ordered operations, complete long values in expandable escaped sections, and
  field-aware redaction state without exposing protected values.
- Keep pre-Beta-22 records readable for audit but non-approvable and
  non-dispatchable when they lack a complete trusted projection. Preserve F3,
  lock, intent, recovery, rollback, upstream 8.1.0 admission, protocol, secure
  dependency pins, stable v1.1.2, public tools, and zero fallback unchanged.

## 2.2.0-beta.21 - Exact ha-mcp 8.1.0 compatibility

- Add a separately reviewed exact 8.1.0 release entry for the immutable
  standalone and Home Assistant add-on OCI identities. Exclude the GitHub
  release executables and MCPB because their embedded application identity is
  8.0.0.
- Classify all 78 runtime-advertised tools: 24 automatic reads, two held, 13
  mixed/wrapper-required, 33 persistent writes, four physical/high-risk
  actions, one prohibited, and one unsupported. Keep `ha_search` and
  `ha_get_operation_status` held and uncallable.
- Bind exact 8.1.0 `ha_get_hacs_info` to a strict top-level-success response
  projector. Reclassify the whole expanded `ha_manage_hacs` tool as persistent
  write after upstream adds `remove`; expose no HACS write action.
- Retain exact Dashboard and operational argument contracts. Reuse the existing
  lifecycle structured-content model because captured 8.0.0 and 8.1.0 add-on
  inventory/detail envelopes are byte-identical. Keep Supervisor inventory as
  installed-version authority and reject the tagged tree's stale 8.0.0 value.
- Add digest-pinned 8.1.0 standalone/add-on acceptance, complete delegated-read
  exercise, stable/corrupt/loopback settings-sidecar checks, shutdown worker
  cancellation, and Engineering disconnect/readmission evidence.
- Preserve exact 7.14.2 78/26/74 and exact 8.0.0 78/24/72 accounting,
  protocol `2025-03-26`, 48 Engineering-local tools, Dashboard and provider
  boundaries, the activated F3 runtime, secure dependency pins, stable v1.1.2,
  and zero fallback. Production canary acceptance remains separate.

## 2.2.0-beta.20 - F3 runtime integration and recovery

- Activate the accepted shared executor and durable cross-process locks for
  eight governed configuration and four governed operational capabilities
  through one closed 12-capability registry.
- Bind one schema-1 task to deterministic durable children with journal
  recovery, exact authority, duplicate prevention, and no legacy/F3 fallback.
- Install one startup and 30-second periodic coordinator with bounded batches/
  backoff, immutable deadlines, fenced transfer, and observation-only
  post-intent recovery.
- Add selective non-expiring holds and private authenticated, CSRF/hash/
  generation-bound reconciliation without a public MCP tool.
- Migrate supported configuration rollback to a separately approved reverse F3
  update plan using the same locks, intent, fixed write, and exact readback.
- Keep dashboard execution deferred and unreachable; add no dashboard planning
  tool, setter, persisted operation, transform, or public tool-count change.
- Preserve 48 Engineering-local tools, exact 7.14.2 78/26/74 and 8.0.0
  78/24/72 accounting, task schema 1, plan contracts 2/3, F2 policy, approval
  authority, secure pins, stable 1.1.2, and zero fallback.

## 2.2.0-beta.19 - F3-C2 operational-adapter conformance

- Add runtime-inert strategies for governed full backup, controlled reload,
  exact installed add-on restart, and Home Assistant restart. The strategies
  consume the canonical shipped Beta 17/18 F3 contracts and merged executor;
  no current route imports or activates them.
- Keep final locked preflight before caller-owned idempotent approval
  consumption, durable F3 intent immediately before one exact provider
  mutation, and post-intent reconstruction readback-only. Operation evidence
  is a bounded projection of the authoritative F3 child record; C2 adds no
  independent recovery ledger.
- Correct independent rereview findings by deterministically binding every
  prepared target, plan, policy, provider, argument, baseline, verification,
  reporting, recovery, deadline, and hold field under
  `f3-operational-prepared-authority-v1`. Recompute that authority at every
  adapter boundary and compare it with the durable child's independently stored
  expected hash during final preflight.
- Require the merged executor's configured evidence duration to match the exact
  prepared operation before claim: 86,400 seconds for backup, 900 for reload,
  and 1,800 for either restart. Require durable child evidence and recovery to
  preserve the exact UTC intent/deadline delta; expiry is inclusive, enters
  manual review, and never releases a hold automatically.
- Bind exact resource, Home Assistant core, and reviewed provider locks,
  including the Beta 18 `reload:<domain>` conflict key. Manual-review holds
  select only the affected resource key and never expire automatically;
  promotion, authenticated reconciliation, and release authority remain F3-D.
- Require truthful effect evidence: readiness alone cannot verify a lost-
  response reload, unchanged running state cannot verify an add-on restart,
  and Home Assistant restart requires persisted outage/reconnect evidence.
- Preserve exact 7.14.2 78/26/74 and exact 8.0.0 78/24/72 accounting, held
  tools `ha_search` and `ha_get_operation_status`, 48 Engineering-local tools,
  task schema 1, current plan contracts, F2 policy, secure dependency pins,
  stable v1.1.2, and zero fallback.

## 2.2.0-beta.18 - F3-C1 configuration-adapter conformance

- Add internal `f3-operation-adapter-v1` configuration strategies for
  automation, script, `input_boolean`, and `input_number` create/update using
  existing normalization, validation, fingerprint, risk, and policy evidence.
- Consume the canonical shipped Beta 17 contract and executor API. Order exact
  durable locks, final stale-state preflight, idempotent approval consumption,
  durable intent, and one fixed gateway write.
- Add exact resource, matching reload-domain, and Home Assistant restart locks;
  authoritative readback verification; bounded observability; and readback-
  only reconstruction.
- Model ordered 1–8 operation plans as deterministic future child descriptors
  without persistence or dispatch. Reject post-intent task cancellation and
  declare all eight forward rollback capabilities unavailable.
- Prove response/process loss, external-writer limitations, and migration
  equivalence through deterministic offline fixtures.
- Keep the package disconnected from application startup, governance routes,
  provider routing, and MCP registration. Single-operation F3-A executor/lock
  conformance is isolated; durable child ownership and activation remain F3-D.
- Preserve task schema 1, current plan vocabulary, F2 policy, approval
  authority, 48 Engineering-local tools, exact 7.14.2 and 8.0.0 accounting,
  secure dependency pins, stable v1.1.2, and zero fallback.

## 2.2.0-beta.17 - Canonical F3 contracts and dashboard deferral

- Ship `ha_mcp_engineering.f3.contracts` as the sole runtime definition of
  `f3-operation-adapter-v1`; retain repository-root `f3_contracts` only as an
  object-identical compatibility and test facade.
- Retain exact raw dashboard planning, bounded JSON Pointer compilation,
  semantic diff, risk evidence, immutable artifacts, stale checks, and exact
  verification while formally deferring executable dashboard mutation.
- Prove through the merged F3-A executor that the complete dashboard lock set
  normalizes and acquires atomically, then reject the unresolved external-writer
  atomicity gate before durable dispatch intent with zero setter invocations
  and zero dashboard-fixture mutations.
- Add built-image import closure and repository-wide F3 import-boundary tests;
  no shipped module depends on repository-root contracts or test support.
- Add no MCP tool, persisted `update_dashboard` operation, provider transport,
  fallback, task/plan schema change, current-route integration, rollback, or
  production execution authority.
- Preserve exact 7.14.2 78/26/74 and exact 8.0.0 78/24/72 accounting, held
  tools `ha_search` and `ha_get_operation_status`, 48 Engineering-local tools,
  `aiohttp==3.14.3`, `cryptography==50.0.0`, stable v1.1.2, and zero fallback.

## 2.2.0-beta.16 - F3-A durable execution infrastructure

- Add the internal `f3-operation-adapter-v1` shared executor with exact
  prepared-operation validation, preflight, durable dispatch intent,
  observation, verification, readback-only recovery, cancellation, and stable
  normalized outcomes.
- Add versioned cross-process resource and provider locks using one stable
  POSIX `flock` transaction inode, atomic state replacement, canonical
  multi-lock ordering, shared/exclusive modes, bounded leases, renewal,
  owner/task binding, fencing generations, and explicit stale recovery.
- Prove through deterministic synthetic adapters and injected process/response
  loss that intent persistence precedes provider invocation, persistence
  failure invokes the provider zero times, and no reconstructed attempt can
  dispatch or mutate more than once.
- Keep the new package disconnected from application startup and every current
  adapter. Add no MCP tool, provider behavior, dashboard write, task/plan
  schema, fallback, or production signing/execution authority.
- Preserve exact 7.14.2 78/26/74 and exact 8.0.0 78/24/72 accounting, held
  tools `ha_search` and `ha_get_operation_status`, 48 Engineering-local tools,
  `aiohttp==3.14.3`, `cryptography==50.0.0`, stable v1.1.2, and zero fallback.

## 2.2.0-beta.15 - Live lifecycle add-on response compatibility

- Reproduce exact `ha-mcp` 8.0.0 add-on detail at a 71,986-byte compact
  source-derived minimum and prove Beta 14's generic 60,000-byte lifecycle text
  decoder rejected it before plan persistence or dispatch.
- Bind exact 8.0.0 and protocol `2025-03-26` to a reviewed direct structured
  lifecycle response model while retaining the bounded text model for exact
  7.14.1 and 7.14.2. Keep the complete MCP exchange and parallel text
  representations independently bounded.
- Project only the exact add-on identity fields required for lifecycle
  planning, require inventory/detail agreement, and reject malformed,
  incomplete, duplicate, ambiguous, unknown-model, or drifting responses with
  bounded value-free diagnostics.
- Extend immutable 8.0.0 add-on runtime acceptance with a secret-free
  source-shaped Supervisor detail fixture at the source-derived minimum
  response cardinality.
  Require four disposable proposals, zero provider dispatch, zero fixture
  mutation, and zero fallback.
- Preserve exact 7.14.2 78/26/74 and exact 8.0.0 78/24/72 accounting, the two
  held reads, Dashboard and backup behavior, model-aware full-catalog
  validation, secure dependency pins, strict audit, stable v1.1.2, and zero
  fallback. Production acceptance remains pending a separate live canary.

## 2.2.0-beta.14 - Exact special-provider runtime admission

- Replace stale raw whole-catalog admission equality in the backup and
  lifecycle providers with one exact-release, model-aware validator over all
  78 reviewed tools. Raw standalone and add-on catalog fingerprints remain
  bounded diagnostic evidence rather than authority.
- Derive one deterministic normalized aggregate identity from sorted,
  reviewed per-tool classification, schema, security annotation, output, and
  release-model runtime results. Exact tool-set, protocol, release, model, and
  accounting mismatches still fail closed.
- Make Dashboard v3 reuse the reviewed four-key policy-state validator and
  bounded projection for `deployment`, `enabled`, `live`, and `rules`, while
  retaining exact coverage of every other security and argument surface.
- Preserve typed dashboard contract categories through nested exception
  groups with deterministic security-first precedence and bounded sanitized
  diagnostics.
- Execute the immutable 8.0.0 add-on runtime by reviewed digest in a distinct
  CI job, reproduce the exact
  `c61b0959e766f3900300dd4dd69a6d799fc113186d91983f21be69f1bc6b8768`
  catalog and
  `3bad86b86400807ceddf68805cf4ed86d1243f201104e18ed8d3c15e560a1d53`
  normalized aggregate, and exercise automatic reads, dashboard reads, backup
  planning, and lifecycle planning against a synthetic non-secret Home
  Assistant boundary.
- Preserve exact 7.14.2 78/26/74 and exact 8.0.0 78/24/72 accounting, the two
  held 8.0.0 reads, protocol `2025-03-26`, provider arguments,
  authority-v3/task-schema-1 governance, zero dispatch during planning,
  `aiohttp==3.14.3`, `cryptography==50.0.0`, strict dependency auditing,
  stable-v1.1.2, and zero fallback. Production acceptance remains pending.

## 2.2.0-beta.13 - Dependency security remediation

- Advance the Engineering-only `aiohttp` pin from 3.14.2 to 3.14.3 and
  `cryptography` from 48.0.1 to 50.0.0, the lowest stable combination that
  resolves CVE-2026-69244, CVE-2026-69247, CVE-2026-69248, and
  CVE-2026-69249.
- Retain strict `pip-audit` enforcement without an advisory exception,
  package ignore, prerelease, Git dependency, or fallback. Add an exact
  stable-version guard alongside the synchronized runtime-pin test.
- Preserve all Beta 12 runtime behavior: exact-release and protocol admission,
  48 Engineering-local tools, governance, approval, provider arguments,
  dispatch separation, held-tool policy, and zero fallback.
- Leave stable v1.1.2 unchanged. The `ha-mcp` 8.0.0 dashboard, backup, and
  lifecycle special-provider correction is not included and moves to Beta 14;
  production 8.0.0 acceptance remains blocked until that release.

## 2.2.0-beta.12 - Exact ha-mcp 8.0.0 add-on runtime admission

- Reproduce the Beta 11 production canary's exact
  `c61b0959e766f3900300dd4dd69a6d799fc113186d91983f21be69f1bc6b8768`
  catalog from the immutable amd64 Home Assistant add-on artifact using MCP
  protocol `2025-03-26` and synthetic non-secret settings.
- Correct the 8.0.0 runtime fingerprint model to validate the exact dynamic
  policy metadata shape, JSON types, deployment allowlist and rule-count bound
  before normalizing only its environment-dependent values. All other tool
  descriptor fields remain exact, and malformed policy metadata quarantines.
- Publish separate ordinary and runtime mismatch fingerprints, the explicit
  runtime model, bounded changed-field pointers and summary, reviewed and
  observed catalog identities, operational and strict models, strict observed
  evidence, and catalog-level changed-field counts.
- Preserve 7.14.2 at 78 advertised, 26 admitted reads and 74 total tools. The
  exact 8.0.0 add-on surface has 78 advertised, 24 admitted reads and 72 total
  tools while `ha_search` and `ha_get_operation_status` remain held.
- Preserve exact-release selection, protocol `2025-03-26`, unknown-8.x
  refusal, dashboard, backup, lifecycle, F1/F2, authority-v3, task-schema-1,
  stable-v1.1.2 and zero-fallback boundaries. No production deployment or
  post-correction canary is claimed by this source release.

## 2.2.0-beta.11 - Bounded restart recovery and exact ha-mcp 8.0.0 compatibility

- Bound restart reconciliation by the original persisted post-dispatch
  deadline. Expired or structurally ineligible restart records terminalize
  without Home Assistant, Supervisor, or lifecycle-provider probes and can
  never redispatch.
- Persist restart reconciliation attempt timing and capped backoff
  (`1m`, `2m`, `5m`, then `15m`) across Engineering restarts, enforce
  task-level single flight and bounded batches, and expose bounded active,
  pending, avoided-probe, expiry, and failure evidence in health.
- Preserve exact reviewed `ha-mcp` 7.14.2 admission and add a separate exact
  reviewed 8.0.0 release entry, contract snapshot, immutable artifact
  evidence, and complete 78-tool policy.
- Under 8.0.0, admit exactly 24 delegated reads and hold `ha_search` and
  `ha_get_operation_status` for a later production canary. Unknown later 8.x
  releases remain untrusted and expose no delegated reads.
- Preserve the constrained dashboard list/get wrapper, bounded backup and
  lifecycle providers, the current MCP protocol policy, 48 Engineering-local
  tools, task schema 1, approval authority 3, stable source version 1.1.2, and
  zero fallback.
- Retain the existing operational admission fingerprint model separately from
  the stricter full-contract evidence model. Static and exact-image evidence
  do not claim production architecture, runtime add-on digest, or live
  dashboard, backup, lifecycle, outage, reconnection, or held-tool behavior.
- Defer delta-aware safety-reducing policy beyond Beta 11; this release adds no
  policy classification, provider, Engineering-local tool, write, protocol,
  or fallback authority.

## 2.2.0-beta.10 - Legacy expired-automation compatibility

- Recognize the exact contract-v1 prohibited/expired `update_automation`
  records written by Beta 6's legacy `create_plan` path, separately from the
  existing contract-v2 superseded configuration-plan profile.
- Generate both legacy fixtures through the exact shipped Beta 6 writer and
  expiration lifecycle, with neutral pre-hash inputs and committed source,
  generator, fixture, and event-sequence provenance.
- Admit only the two source-established complete event sequences. The expiry
  event is not added to the generic no-execution allowlist, and every
  additional, missing, reordered, successful, or differently coded event
  remains fail-closed.
- Require exact plan, target, lifecycle, authority-v3, prohibited-policy, hash,
  empty-operation, and no-authority/no-execution evidence. Task-store failures
  continue to propagate.
- Preserve byte-identical records across detail, listing, health, startup,
  Ingress, and handoff reads; no record migration, challenge, task, provider
  call, fallback, or execution path is added.
- Regenerate both Beta 6 compatibility fixture families in CI from the exact
  historical source and compare every fixture and provenance file byte for
  byte.
- Retain Beta 7 provider-response truthfulness and Beta 9 partial-list and
  reconciled-health behavior, authority version 3, task schema 1, the
  25/23/48 plus configured 26/74 tool contract, stable v1.1.2, and zero
  fallback.
- Defer delta-aware safety-reducing policy to Beta 11; Beta 10 adds no policy,
  provider, resource, tool, execution, recovery, or fallback authority.

## 2.2.0-beta.9 - Real Beta 6 prohibited-plan compatibility

- Correct the historical compatibility gate to recognize exactly the
  contract-v2 prohibited/superseded representation written by shipped Beta 6,
  rather than the contract-v1 default produced by an incomplete manual test
  fixture.
- Generate neutral compatibility fixtures through the exact Beta 6 writer and
  supersession lifecycle, with committed source, generator, and fixture
  provenance; contract-v2 prepared operations remain non-execution evidence.
- Retain strict immutable plan and policy validation and reject any authority,
  task, dispatch, response, apply, verification, rollback, operation-state, or
  event contradiction.
- Return bounded partial plan listings when an individual loaded plan cannot be
  projected, while preserving top-level failure for systemic storage errors.
- Reconcile every stored plan into a health policy-class bucket, including the
  fail-closed `projection_failed` bucket and an explicit bounded warning.
- Preserve byte-identical records on detail, listing, health, startup, Ingress,
  and handoff reads; add no migration, challenge, task, provider call, or
  fallback.
- Retain Beta 7 provider-response truthfulness, current prohibited semantics,
  authority version 3, task schema 1, the 25/23/48 plus configured 26/74 tool
  contract, stable v1.1.2, and zero fallback.
- Defer delta-aware safety-reducing policy to Beta 10; Beta 9 adds no policy,
  provider, resource, tool, execution, recovery, or fallback authority.

## 2.2.0-beta.8 - Persisted prohibited-plan compatibility

- Historical correction: Beta 8's manually reconstructed fixture omitted
  `contract_version` and defaulted to contract v1, so its intended historical
  branch did not recognize the real contract-v2 records written by Beta 6.

- Recognize the exact validated Beta 6 authority-v3 prohibited-plan shape in
  which same-target supersession changed only legacy lifecycle fields to
  `superseded` and `invalidated`.
- Project those records as terminal and non-actionable across detail, listing,
  health, Ingress, startup rehydration, and handoff paths without rewriting
  their persisted fields, events, hashes, or timestamps.
- Count validated historical records as prohibited while excluding them from
  awaiting, required, pending-challenge, and authorization-required work.
- Fail closed when a purported historical record has nonempty
  acknowledgements, authority, a task, provider or apply evidence, successful
  work, or an invalid policy snapshot.
- Retain Beta 7 transport-response truthfulness, current prohibited semantics,
  authority version 3, task schema 1, the 25/23/48 plus configured 26/74 tool
  contract, stable v1.1.2, and zero fallback.
- Defer delta-aware safety-reducing policy to Beta 9; Beta 8 adds no policy,
  provider, resource, tool, execution, recovery, or fallback authority.

## 2.2.0-beta.7 - Acceptance evidence and projection corrections

- Record configuration-provider HTTP responses and WebSocket frames truthfully
  before readback, including empty successes and received error responses,
  while retaining false for a timeout or connection failure with no known
  response.
- Keep provider response receipt, write outcome, readback, and semantic
  verification as separate durable facts; a later mismatch cannot erase a
  received response and readback cannot manufacture one.
- Project validated F2 prohibited plans as terminal and non-actionable in plan
  detail, inventory, handoff evidence, Ingress, and health instead of claiming
  that they await or require an approval that cannot exist.
- Preserve authority-v3 persisted enum fields and historical schema-v1 task
  evidence without migration or startup backfill.
- Preserve F2 policy mapping, same-administrator approval, one-task ownership,
  task schema 1, 48 local tools, 26 configured delegated reads, stable v1.1.2,
  and zero fallback.

## 2.2.0-beta.6 - Policy, risk, and elevated approval semantics

- Add deterministic, server-derived `risk_delta`, independent
  `physical_consequence`, and `standard_admin`, `elevated_admin`, or
  `prohibited` policy decisions to every new immutable governed plan.
- Bind the complete F2 policy snapshot and policy-decision hash into the plan
  hash; validation, approval, apply, and startup recovery fail closed on
  missing or mismatched authority.
- Advance new approvals to authority version 3. Standard plans require one
  Home Assistant administrator approval. Elevated plans require a separate
  plan approval followed by an elevated-risk acknowledgement from the same
  authenticated administrator; this is not two-person control.
- Recheck policy and the complete approval bundle immediately before dispatch,
  create or reserve the durable F1 task before consumption, and retain bounded
  approval evidence without changing task schema version 1.
- Keep historical authority-v2 records readable but non-actionable, prohibit
  unknown, unsupported, destructive, critical, safety-critical, or evasive
  plans, and preserve one-task ownership, no blind redispatch, provider-response
  truthfulness, exact provider routing, and zero fallback.
- Prohibit the reviewed `lock.unlock` and
  `alarm_control_panel.alarm_disarm` service names independently of entity,
  device, area, data-based, broad, templated, unresolved, mixed, or omitted
  target representation while retaining existing mappings for other high-risk
  services.
- Add disposable pinned-Core contracts for standard, elevated, and prohibited
  configuration policies. Planning never triggers the configured future
  physical action, and duplicate apply performs no second write.
- Verify accepted automation readback through a narrow schema-aware
  `service`/`action` alias normalization while retaining raw fingerprints,
  meaningful-field mismatches, unchanged plan/policy hashes, and truthful
  provider-response evidence.
- Require every verification action step to match exactly one reviewed family;
  identical unknown mappings, ambiguous families, malformed control flow, and
  unreviewed extra fields fail closed with bounded evidence.
- Preserve 48 local Engineering tools, the configured 26 exact-admitted
  delegated reads, stable v1.1.2, and the existing upstream fingerprints.

## 2.2.0-beta.5 - Update and recovery preflight foundation

- Add immutable, deterministic models for explicit update targets, installed
  and candidate versions, explicit caller-supplied version direction,
  compatibility, current repairs and errors, backup, storage, power, recovery,
  disruption, and post-update verification evidence.
- Preserve separate ordered blockers, warnings, and unknowns with exact
  `ready_for_governed_planning`, `blocked`, `manual_review_required`, and
  `unsupported` advisory verdicts.
- Fail closed when authoritative candidate or compatibility evidence, required
  backup evidence, storage, power, recovery, disruption, or verification facts
  are missing or conflict with the selected target policy.
- Permit readiness only for confirmed upgrades; require manual review for
  downgrades, unknown direction, direction contradictions, and HIGH unresolved
  repairs or errors; block same-version candidates and CRITICAL issues.
- Keep E1 pure and runtime-inert: no evidence collection, startup loading,
  network or Home Assistant access, tool, health, provider, plan, approval,
  task, update, backup, restart, restore, downgrade, safe-mode action, write, or
  fallback is added.
- Preserve task schema v1, 48 local Engineering tools, the configured 26
  exact-admitted delegated reads, stable v1.1.2, and zero fallback.

## 2.2.0-beta.4 - Knowledge provenance foundation

- Add strict, deterministic local knowledge-manifest parsing with closed fields,
  bounded values, exact classifications, duplicate rejection, and explicit
  malformed-manifest failures.
- Add provenance-only trust classes, independent Engineering, Home Assistant,
  and integration version scopes, explicit expiry handling, and
  `unknown` relevance that never implies compatibility or recommendation.
- Restrict content to canonical child paths and bounded UTF-8 text formats;
  reject traversal, absolute paths, escaping symlinks, oversized content, and
  SHA-256 mismatches.
- Preserve exact source, document, version, path, digest, and bounded citation
  provenance while treating all embedded text as instruction-inert data.
- Keep K1 runtime-inert: no startup loading, remote retrieval, MCP tools,
  recommendation or plan authority, Home Assistant access, provider or signed
  registry integration, write path, or fallback is added.
- Preserve task schema v1, 48 local Engineering tools, the configured 26
  exact-admitted delegated reads, stable v1.1.2, and zero fallback.

## 2.2.0-beta.3 - Signed compatibility registry foundation

- Add strict, closed signed-registry envelope, reviewed-release, and
  revocation models that preserve the compiled registry's exact contract
  evidence.
- Add deterministic canonical serialization and content digests, Ed25519
  verification through configured public trust anchors, and typed fail-closed
  validation results.
- Reject unknown keys, invalid signatures, payload mutation, rollback, replay
  conflicts, broken digest chains, expiration, future generation timestamps,
  duplicate identities, and entry/revocation contradictions.
- Keep the compiled reviewed-release registry authoritative. This release adds
  no runtime loading, retrieval, admission, tool, health, provider, execution,
  write, fallback, or production signing-key behavior.
- Preserve task schema v1, 48 local Engineering tools, the configured 26
  exact-admitted delegated reads, stable v1.1.2, and zero fallback.

## 2.2.0-beta.2 - F1 recovery evidence and counters

- Preserve a lost original provider response as
  `response_received=false` when startup/readback verification later proves
  successful completion.
- Emit `provider_response_recorded` only for an actual provider return; recovery
  and process-identity verification remain separate durable evidence.
- Include terminal-task duplicate applies exactly once in operation-specific
  apply and no-blind-redispatch counters without increasing provider dispatch.
- Preserve task schema v1, immutable plans, external approval, 48 Engineering
  tools, 26 reviewed delegated reads, and zero fallback.

## 2.2.0-beta.1 - Durable execution tasks

- Separate the immutable hash-bound change plan and existing external approval
  from one mutable, versioned execution task for each newly executed plan.
- Persist a materialized task together with ordered append-only lifecycle
  events in the isolated `execution-tasks-v1` namespace using atomic
  flush/fsync/replace writes and fail-closed consistency validation.
- Make `apply_change_plan` create or reuse one authoritative task before
  preflight, project existing dispatch and operation-specific verification
  evidence, and additively return the task identifier and state.
- Preserve the exact-once boundary across duplicate callers, client timeout,
  provider response loss, and Engineering process restart. Startup task
  rehydration performs no provider action; existing operational reconciliation
  remains readback-only.
- Add bounded `get_execution_task`, `list_execution_tasks`, and
  pre-dispatch-only `cancel_execution_task`. Cancellation after dispatch is
  refused and is never represented as rollback or compensation.
- Set the immutable maximum recovery deadline to 24 hours after first dispatch.
  Unresolved tasks then enter `manual_review_required` without redispatch.
- Keep historical taskless plans readable as legacy records without fabricating
  execution evidence or changing any plan hash.
- Increase the complete catalog to 48 Engineering tools plus 26 reviewed
  delegated reads, 74 total. Upstream admission, provider routes, public
  schemas outside the three additive tools, stable v1, and zero fallback remain
  unchanged.

## 2.1.1-beta.3 - Home Assistant restart evidence reconciliation

- Accumulate authoritative post-dispatch Home Assistant Core outage and
  reconnection evidence across bounded verification attempts, repeated apply
  calls, process restarts, and startup or periodic reconciliation.
- Retain the approximately 15-second initial probe budget while binding new
  outage observations to an independent immutable 180-second interval derived
  from the original persisted dispatch timestamp. Recovery may finish later
  after a qualified outage, but a future unrelated outage cannot verify an old
  plan.
- Validate persisted outage evidence as one complete record; incomplete or
  malformed raw outage flags fail closed and cannot skip the Core probe or
  satisfy terminal verification.
- Require confirmed dispatch, a qualified Core-unavailable observation, and a
  later successful identity read with explicit `reconnected_at` evidence
  before a Home Assistant restart can reach
  `applied_verified`; current availability or provider acknowledgement alone
  remains insufficient.
- Preserve the exact-once dispatch boundary: reconciliation is readback-only,
  old plans without authoritative outage evidence remain pending, and no
  optional uptime entity is required.
- Retain 45 Engineering tools plus 26 delegated reads, 71 total, with no
  public schema, reviewed fingerprint, provider policy, stable-v1, or fallback
  change.

## 2.1.1-beta.2 - Beta 2 self-restart identity correction

- Resolve the running Engineering add-on through Supervisor's exact
  caller-relative self metadata rather than comparing an installed,
  repository-prefixed slug with the source add-on slug.
- Bind new restart plans to the requested and resolved add-on identity.
  Exact self-targets retain `process_identity`; reviewed upstream restarts
  retain `upstream_readmission`; ordinary add-ons retain the weaker
  `provider_acknowledgement` proof grade.
- Normalize a missing installed add-on to non-retryable `addon_not_found`.
  This expected domain outcome does not degrade an otherwise exact provider
  contract or increment operational provider failures.
- Retain the complete Beta 2 surface of 45 Engineering tools plus 26
  delegated reads, 71 total, with no schema, reviewed fingerprint, provider
  policy, write reachability, or fallback change.

## 2.1.0-beta.2 - 2.1A governed operational lifecycle

- Add proposal-only `create_reload_plan`, `create_addon_restart_plan`, and
  `create_home_assistant_restart_plan` tools while retaining the shared
  contract-v3 external approval, immutable hash, exact-once apply, persistence,
  audit, and readback lifecycle.
- Constrain exact reviewed `ha_reload_core`, `ha_manage_addon`, and `ha_restart`
  contracts to four reload domains, one exact installed add-on restart, and
  one confirmed Home Assistant restart. Generic mixed-tool exposure, arbitrary
  service data, provider arguments, and fallback remain prohibited.
- Reuse strict full configuration validation at reload and Home Assistant
  restart planning and immediately before dispatch; record planning and
  apply-time evidence without claiming a whole-configuration fingerprint.
- Persist dispatch intent before every action and add bounded background and
  startup reconciliation. Lost responses, server restarts, and expected
  connection loss resume verification only and never blindly redispatch.
- Verify reload state readability, exact add-on identity and restart evidence,
  Engineering self-restart process identity, upstream `ha-mcp` readmission,
  Home Assistant identity, tool restoration, governance and audit persistence,
  dependency recovery, and zero fallback.
- Normalize the reviewed valid single-entity-ID `ha_get_entity`
  missing-registry outcome to bounded, non-retryable `entity_not_found`;
  resolver, bulk, malformed, and unknown combinations remain fail closed.
- Classify proposal audit records as `access=proposal` with
  `operation_class=proposal`; approval and apply remain writes.
- Increase the complete catalog to 45 Engineering tools plus 26 delegated
  reads, for 71 total. The upstream catalog and all reviewed fingerprints,
  classifications, automatic-read decisions, and dashboard attestations remain
  unchanged.

## 2.1.0-beta.1 - 2.1A operational administration Dev1

- Add the proposal-only `create_backup_plan` tool and contract-v3 operational
  plans while reusing exact external approval, apply, storage, and audit
  authority.
- Add an Engineering-owned constrained provider for only
  `ha_manage_backup(scope="snapshot", action="create", name=...)` under the
  exact reviewed 7.14.1 and 7.14.2 contracts. Generic mixed-tool exposure,
  arbitrary arguments, restore, deletion, and fallback remain prohibited.
- Persist dispatch intent and consume approval before the one permitted
  provider invocation. Ambiguous transport outcomes enter verification-only
  recovery and never trigger blind creation retries.
- Verify completion independently through bounded `backup/info` evidence,
  distinguishing operation completion and inventory readback from unsupported
  archive-content integrity validation.
- Formalize strict reusable configuration-check evidence for later reload and
  restart milestones without changing the read-only `check_config` surface.
- Add operational audit and health evidence with explicit persistent,
  process-cumulative, and active-state counter sources.
- Increase the complete catalog truthfully to 42 Engineering tools plus 26
  delegated reads, for 68 total. Existing upstream fingerprints and policies
  remain unchanged.

## 2.0.1 - GA promotion

- Promote the accepted `2.0.1-rc1-dev2` runtime without changing public
  schemas, reviewed fingerprints, compatibility policy, admission, routing,
  tool registration, governance, audit, dashboard constraints, or fallback
  enforcement.
- Retain the MCP SDK upgrade from 1.9.0 to 1.28.1, strict dependency auditing,
  fail-closed private SDK registry integration, transactional dynamic-registry
  replacement and restoration, server capability behavior, and the prohibition
  on generic upstream write delegation.
- Retain source-controlled compatibility entries for exact `ha-mcp` 7.14.1 and
  7.14.2. Each entry has 78 release-specific tool-contract records, for 156
  total, and admits only its 26 explicitly reviewed automatic reads. Unknown
  versions fail closed; new or changed tools are not automatically admitted;
  per-tool quarantine remains available; and direct Home Assistant fallback
  remains prohibited.
- Retain SHA-256-bound canonical captures, complete per-tool fingerprint
  regeneration, deterministic registry drift validation, separately
  human-owned classifications and automatic-read decisions, dashboard
  decisions bound to exact built-in attestations, and a registry-derived
  exact-image CI matrix that verifies image-index, platform, OCI version, and
  OCI revision evidence before startup.
- Keep runtime-observed MCP identity separate from reviewed image and source
  evidence. The runtime does not claim to observe the live upstream container
  digest; deployment artifact verification remains an operator responsibility.
- Record operator-provided acceptance with reviewed 7.14.1 and 7.14.2,
  including `7.14.1 -> 7.14.2 -> 7.14.1 -> 7.14.2` transition testing without
  rebuilding Engineering.
- Preserve 41 Engineering tools plus 26 delegated reads for 67 total under
  complete admission, the catalog fingerprint
  `c6bd074d9ee1e832bd90318398c00efd9a9ffd983d5444817bc830208cbfc47c`,
  zero fallback, and stable v1.1.2 historical-source isolation.

## 2.0.1-rc1-dev2 - reviewed upstream release updateability

- Replace the single reviewed generic-read release assumption with a compiled,
  source-controlled registry containing exact `ha-mcp` 7.14.1 and 7.14.2
  identity, provenance, image, protocol, catalog, per-tool contract, policy,
  dashboard, and review evidence.
- Admit only an exact reviewed version and exact per-tool contract; quarantine
  changed reads independently, keep new tools unreviewed and unexposed, report
  removed tools, and fail closed for unknown versions.
- Reconcile version changes atomically so one Engineering image can move
  between the two reviewed upstream releases without stale routes or a rebuild.
- Add deterministic capture, normalization, fingerprint, diff, validation,
  report, and candidate-generation tooling. Generated candidates remain
  unapproved until a reviewed source change authorizes them.
- Extend pinned-image CI across exact 7.14.1 and 7.14.2 image digests while
  retaining the original gate.
- Record that both reviewed upstream versions return the ambiguous
  `SERVICE_CALL_FAILED` envelope for a missing `ha_get_entity` registry entry.
  Engineering preserves the bounded generic operational failure rather than
  classifying untrusted English prose as a not-found outcome.
- Preserve 41 Engineering tools, 26 delegated automatic reads when either
  exact catalog is fully admitted, 67 total tools, generic-write prohibition,
  public schemas, governance, audit, redaction, and zero fallback.

## 2.0.1-rc1-dev1 - MCP SDK and dependency hardening

- Centralize the pinned MCP SDK's private FastMCP tool-registry access behind
  one fail-closed compatibility adapter with startup shape validation,
  read-only mapping snapshots, exact removal, cached version validation, and
  transactional replacement with restoration on post-check failure.
- Upgrade `mcp` from 1.9.0 to 1.28.1, the newest compatible stable 1.x release,
  while preserving Streamable HTTP, the exact reviewed `ha-mcp` 7.14.1
  admission contract, and the 41 plus 26 tool composition.
- Upgrade the directly used Engineering web and security dependencies to
  `aiohttp` 3.14.2, `uvicorn` 0.51.0, `starlette` 1.3.1, and `cryptography`
  48.0.1; retain the already-current PyYAML and jsonschema pins.
- Add a pinned `pip-audit` pull-request gate to the reusable validation
  workflow required by release promotion.
- Retain the one-second Engineering transport floor as explicit policy while
  removing the obsolete MCP 1.9.0 fractional-timeout rationale.
- Preserve exact `ha-mcp` 7.14.1 admission by explicitly requesting reviewed
  upstream protocol `2025-03-26` instead of broadening to the SDK's newer
  default.
- Implement MCP 1.28's delegated result-conversion callback while preserving
  the established bounded JSON text response and reviewed output contract.
- Preserve the normal MCP 1.28 `ClientSession` initialization state, including
  the public server-capabilities accessor, while requesting the exact reviewed
  protocol.
- Record CVE-2025-66416 as a mitigated, deferred production configuration risk
  tracked by issue #62; do not infer loopback Host protection for the
  production `0.0.0.0` bind.
- Retire stable v1.1.2 as an operational rollback target and scope dependency
  audit and behavioral tests to the Engineering server. Historical v1 source
  and packaging remain unchanged.
- Preserve public schemas, fingerprints, provider policy, audit semantics,
  governance, dashboard behavior, and zero fallback.

## 2.0.0 - GA promotion

- Promote the accepted RC2dev16 runtime without changing functional behavior,
  public schemas, reviewed fingerprints, provider policy, admission, routing,
  tool registration, governance, dashboard reads, or fallback enforcement.
- Retain the existing `hass_mcp_engineering_beta` slug, port `8100`, Ingress,
  image repository, options, `/data` persistence, connector identity, and
  runtime/display name to avoid migration or contract drift.
- Preserve 41 Engineering tools plus 26 exact reviewed `ha-mcp` 7.14.1 reads
  for 67 total tools when fully admitted.
- Add exact GA release, in-place upgrade, rollback, provenance, and acceptance
  guidance. Stable v1.1.2 was retained unchanged at release time but is now
  operationally retired and is not a supported rollback installation.

## 2.0.0-rc2-dev16 - delegated error normalization

- Classify only explicitly allowlisted structured ha-mcp 7.14.1 error codes,
  preserving caller validation, optional-capability, authentication,
  connection, timeout, and internal-provider distinctions.
- Keep arbitrary, malformed, oversized, and unknown upstream error content on
  the bounded generic provider-error path without reflecting upstream prose,
  metadata, or retryability.
- Record caller validation and capability-unavailable answers as completed
  provider dispatches rather than operational provider failures, while
  retaining truthful failure audit outcomes.
- Document how clients should choose filtered entity discovery, exact
  dependency analysis, known-configuration reads, and broad configuration-text
  search with truthful partial coverage.
- Preserve the 41 Engineering plus 26 delegated catalog, exact upstream
  admission, public schemas, zero fallback, governed writes, dashboard
  behavior, and stable v1.1.2.
- Defer the separately planned generic signed-registry milestone; Dev16 adds no
  registry lifecycle, search implementation, deployment, or publication path.

## 2.0.0-rc2-dev15 - contract-level upstream compatibility

- Require the exact compiled generic release/profile, currently ha-mcp 7.14.1,
  before admitting each reviewed automatic read by its exact input, output,
  safety, full-runtime-description fingerprint, behavior, identity, and
  protocol contract.
- Separate exact upstream wire-annotation presence/value fingerprints from the
  stricter Engineering-owned annotations published after admission; never
  normalize omitted optional hints into invented defaults.
- Bind each reviewed read to the pinned generic object output-schema
  fingerprint at discovery and immediately before dispatch.
- Keep unchanged reads available, quarantine only changed reads, remove missing
  reads, and block new, mixed, write, action, and unsupported tools without
  collapsing the complete delegated catalog.
- Evaluate the argument-constrained dashboard family independently and require
  an exact built-in or verified signed release attestation before applying its
  compiled contract checks.
- Preserve last-known-good routes across transient discovery failures, bind
  calls to the admitted catalog generation, and separate fast startup recovery
  from slow compatibility reprobes.
- Keep process liveness available but return bounded readiness and HTTP 503 for
  authenticated MCP traffic until configured upstream reconciliation publishes
  its first stable or terminal catalog result.
- Let equivalent reviewed-catalog observations publish under busy exact calls,
  while coalescing repeated stale mismatches to one immediate retry and then
  the bounded slow cadence.
- Revalidate exact release/profile authority and the selected target's contract
  through same-session `tools/list` before `tools/call`; fail closed on
  unreviewed version movement while retiring a missing, duplicate, or changed
  target independently.
- Use immutable route snapshots and short leases so delegated network I/O is
  concurrent; a retired route cannot dispatch or be revived by a finishing
  in-flight call.
- Keep unrelated malformed or duplicate unreviewed descriptors unavailable as
  bounded reconciliation anomalies without blocking an exact selected target.
- Preserve stable v1.1.2, public schemas, governed configuration writes,
  `ha_search` completeness truth, and the no-fallback boundary.

## 2.0.0-rc2-dev14 - practical governed configuration plans

- Add one bounded `create_configuration_plan` entry point for ordered
  automation, script, `input_boolean`, and `input_number` create/update
  operations under one exact Home Assistant administrator approval.
- Apply approved operations in dependency order with all-target and immediate
  per-operation stale checks, typed write adapters, exact readback, one final
  configuration check, and truthful partial or uncertain outcomes.
- Keep raw writers, deletion, reload, restart, deployment, fallback, automatic
  rollback, and every unsupported resource or action unreachable.
- Preserve the existing six governance tool schemas, all 25 canonical
  capabilities, the 26 exact reviewed delegated reads, and stable v1.1.2.

## 2.0.0-rc2-dev13 - reboot reconciliation and completeness truth

- Start the native Engineering listeners without blocking on ha-mcp readiness,
  then supervise exact fail-closed read-gateway admission with capped retry
  delays until the reviewed catalog becomes available.
- Preserve all 40 statically registered tools (25 canonical plus 15
  Engineering-native) during retry and automatically make all 26 exact delegated
  reads available to subsequent `tools/list` calls without a manual Engineering
  restart.
- Preserve `ha_search`'s reviewed top-level `partial` signal in Engineering
  response metadata, provider metrics, and request telemetry;
  missing or malformed completeness fails closed as partial.
- Preserve all public schemas, provider policy/trust data, no-fallback and
  no-write boundaries, stable v1.1.2, governance, and deployment behavior.

## 2.0.0-rc2-dev10 - selected-attestation observability truth

- Derive retained raw-schema, reviewed-security, fixture-runtime, and
  published-runtime expectations from the exact built-in or signed attestation
  selected for the observed upstream release.
- Keep those informational fingerprints distinct from the normalized
  input/security/output/runtime fingerprints that remain the admission gate.
- Report `ha_mcp_dashboard_read_v2` as the active dashboard trust profile and
  describe exact-release attestation instead of a globally pinned version.
- Preserve routing, the one-tool allowlist, exact non-screenshot arguments,
  hashes, no-fallback enforcement, public schemas, and governance storage.

## 2.0.0-rc2-dev9 - signed upstream contract admission

- Replace the one-version dashboard profile with the compiled
  `ha_mcp_dashboard_read_v2` family and exact built-in attestations for
  ha-mcp 7.13.0, 7.14.0, and 7.14.1.
- Add an optional Ed25519-verified, fixed-location release-attestation registry
  with atomic last-known-good caching, expiry, revocation, and sequence rollback
  protection. Registry data cannot define tools, argument builders, or families.
- Preserve the one-tool dashboard allowlist and exact non-screenshot inventory
  and configuration call shapes; all upstream write and generic delegation
  paths remain unavailable.

## 2.0.0-rc2-dev8 - pre-validation enforcement and audit truth

- Intercept `call_service`, `reload_domain`, `upsert_automation`, and
  `delete_automation` at the authenticated Streamable HTTP boundary before
  FastMCP/Pydantic argument coercion so their fixed fail-closed policy result is
  independent of caller argument shape.
- Return the existing canonical `provider_unavailable` or
  `provider_prohibited` Engineering envelope without provider, Home Assistant,
  upstream, governance, or fallback dispatch.
- Inspect bounded MCP responses for structured Engineering failures,
  FastMCP validation failures, and JSON-RPC errors so HTTP 200 no longer causes
  failed tool calls to be audited as successful.
- Preserve all 40 public tool schemas, the 25 canonical classifications, zero
  planned tools, RC2dev7 authentication/audit filtering, governance storage,
  dependency-index behavior, and the pinned ha-mcp 7.13.0 dashboard profile.

## 2.0.0-rc2-dev7 - exact audit-event filtering

- Parse bounded audit JSONL records and compare only the exact, case-sensitive
  top-level `event` field instead of searching serialized lines.
- Keep routed `get_audit_log` calls self-audited as `tool_call` without allowing
  their nested filter argument to contaminate `auth_failure`,
  `auth_failure_throttled`, or `rate_limited` evidence.
- Skip malformed, non-object, blank, and oversized historical records while
  preserving the existing bounded JSONL response, ordering, redaction, public
  schemas, authentication controls, provider routing, governance storage, and
  stable v1.1.2 behavior.

## 2.0.0-rc2-dev6 - throttled-authentication audit correction

- Distinguish ordinary authentication rejection (`auth_failure`) from
  authentication-failure limiter exhaustion (`auth_failure_throttled`) while
  preserving the existing 404/429 responses, error codes, limiter behavior,
  secret redaction, and pre-dispatch enforcement.
- Keep authenticated general rate limiting separately audited as
  `rate_limited`; no provider, governance, dependency-index, dashboard, or
  stable-v1 behavior changes in this release.

## 2.0.0-rc2-dev5 - live-acceptance corrections

- Replace the five-minute hard dependency-index expiry with configurable
  10-minute soft and 60-minute hard bounds, single-flight background refresh,
  explicit stale-evidence metadata, and nonblocking delayed startup prewarm.
- Normalize the reviewed ha-mcp 7.13 missing-dashboard envelope as the
  non-retryable `dashboard_not_found` domain outcome without degrading provider
  reachability or contract health.
- Return deduplicated root-cause groups in reliability summary mode and keep
  intentional unavailable-state triggers as informational notes.
- Treat Home Assistant webhook IDs as sensitive identifiers in relayed logs.
- Repair deterministic annotated-tag identity and partial-promotion reporting;
  this change does not backfill the missing RC2dev4 tag.

## 2.0.0-rc2-dev4 - release hardening

- Removed every reachable legacy direct-write implementation and made the
  capability catalog report governed redirects, prohibitions, and unavailable
  providers truthfully.
- Distinguished plans that merely require approval from plans with a pending
  external Ingress challenge; pre-approval principal separation is now
  explicitly not evaluated.
- Added single-flight dependency-index builds, cold-build profiling, explicit
  build-state/expiry semantics, a bounded eight-read pool, optional one-shot
  connectivity-gated prewarming, and expected-outcome metrics.
- Hardened relayed System Log and structured-log redaction, dashboard not-found
  handling, upstream health freshness, summary response size, and reliability
  root-cause deduplication.
- Added a fixture-only transport bake harness and an RC2dev4 acceptance guide.

## 2.0.0-rc2-dev3

- Reproduce the exact public `ha-mcp` 7.13.0 add-on runtime descriptor and
  record its immutable artifact and dependency evidence.
- Separate the complete input-schema and reviewed security-contract blocking
  fingerprints from the complete runtime-descriptor observability fingerprint.
- Permit only the proven presentation-only `_meta.ha_mcp` exposure/pinning
  delta while preserving exact identity, version, protocol, input schema,
  safety annotations, output contract, argument builders, and tool allowlist.
- Report expected/observed component fingerprints and bounded descriptive
  versus semantic runtime drift without exposing schemas or endpoint data.
- Publish `readOnlyHint=true` on both Engineering dashboard tools and prove the
  raw server-side MCP `tools/list` contains all 40 tools even while the provider
  is unavailable; clients may need connector refresh after schema caching.
- Stage dev3 in `.release/next-version` while Home Assistant metadata remains
  at published dev2 until the image is built, anonymously verified, and
  atomically promoted.

## 2.0.0-rc2-dev2

- Add the reviewed `ha_mcp_7_13_dashboard_read_v1` trust profile for upstream
  `ha-mcp` 7.13.0 at commit
  `f4eb53621ccb814cb7123d2811e06eda3577129c`.
- Distinguish contract-level read-only trust from the explicit
  `reviewed_argument_constrained` exception for the mixed-operation dashboard
  tool.
- Pin initialize identity, version, protocol, exact annotations, input schema,
  and the complete canonical tool contract.
- Construct only non-screenshot inventory and exact-configuration argument
  shapes; reject rendering, preferences, unknown arguments, and other tools
  before transport dispatch.
- Preserve the verified upstream 16-character optimistic-lock hash and
  independent 64-character Engineering evidence hash.
- Stage dev2 in `.release/next-version` while leaving Home Assistant metadata at
  dev1 until the image is built, anonymously verified, and atomically promoted.
- Replace manual tag-first publication with one main-only, repository-locked
  promotion transaction that publishes and verifies before pushing the release
  commit and annotated tag.
- Preserve 40 registered/25 canonical/zero planned capabilities, public input
  schemas, governance, external approval, audit, direct-HA policies,
  unavailable Standard HA MCP delegation, and production v1.1.2.

## 2.0.0-rc2-dev1

- Add the RC3A read-only `upstream_dashboard` provider using the maintained
  `mcp==1.9.0` streamable-HTTP client already present in the image.
- Add bounded `list_dashboards` and `get_dashboard_config` tools backed only by
  upstream `ha_config_get_dashboard`.
- Verify the upstream 16-character dashboard optimistic-lock hash against an
  exact local recomputation and expose a distinct 64-character Engineering
  evidence hash calculated from complete raw JSON before sanitization.
- Classify rejected endpoint/secret paths, connection failures, and genuine
  timeouts deterministically without exposing endpoint details.
- Use AwesomeVersion 25.8.0 to select the installable RC3A development version
  `2.0.0-rc2-dev1`; the rejected `2.0.0-rc.2.rc3a.1` form is incomparable.
- Validate the upstream read annotation and minimum input schema, record
  sanitized identity and schema/catalog fingerprints, and fail closed on
  missing or incompatible capabilities.
- Treat the complete upstream URL as a password-style secret and exclude it
  from responses, health, logs, audit records, errors, and tracebacks.
- Preserve all 25 canonical tool contracts, Standard HA MCP unavailability,
  direct-HA policies, governance, external approval authority version 2, and
  production v1.1.2.
- Add no dashboard write, delete, backup, service, physical-action, generic
  upstream forwarding, or live deployment path.

## 2.0.0-rc.2

- Supersede immutable RC1 because Home Assistant could continue resolving the
  original `2.0.0-rc.1` image after the reviewed source correction retained the
  same add-on version and image tag.
- Publish the already reviewed `search_entities` correction under a distinct
  installable version: explicit `transitional_direct` routing to
  `direct_ha_api`, policy `bounded_entity_state_search`, one bounded read-only
  `/states` inventory, deterministic slim results, and no fallback.
- Preserve the Beta 26 public schemas and enums, 38 registered tools, 25
  canonical tools, zero planned capabilities, schema version 1, external
  approval authority version 2, and production v1.1.2 unchanged.
- Retain deterministic multi-architecture GHCR provenance and publication for
  amd64, arm64, and arm/v7 with immutable version and source-commit tags.

## 2.0.0-rc.1

- Freeze the accepted Beta 26 public catalog, schemas, governance semantics, and
  external authority version 2 for release candidate validation.
- Add deterministic image-build provenance for the existing `build_sha` and
  `build_time` fields, with safe `unknown` fallbacks for local development.
- Add clean-install and persisted Beta 26 upgrade compatibility coverage plus
  the RC1 deployment, acceptance, soak, and rollback procedures.
- Preserve 38 registered tools, 25 canonical tools, zero planned capabilities,
  schema version 1, the Beta/RC ports and slug, and production v1.1.2 unchanged.

## 2.0.0-beta.26

- Make plan expiration a single terminal transition; repeated plan, list,
  health, Ingress, and handoff reads no longer rewrite an expired record or
  duplicate lifecycle events, audit entries, logs, or `updated_at` changes.
- Resolve external-challenge expiry through one governance lifecycle path so
  public reads, health, Ingress, approval requests, apply, and rollback agree on
  the effective current state.
- Exclude expired challenges from actionable plan views, the Ingress inbox, and
  `pending_challenge_count`; eligible plans may request one fresh challenge
  bounded by the plan expiry while the old challenge remains unusable.
- Preserve fail-closed apply/rollback enforcement, external authority version 2,
  distinct apply/rollback approvals, and all Beta 25 principal-separation rules.
- Preserve 38 registered tools, 25 canonical tools, zero planned capabilities,
  schema version 1, and every Beta 25 public input schema. Production v1.1.2 is
  unchanged.

## 2.0.0-beta.25

- Make `approve_change_plan` request external review without granting approval;
  the public input schema is unchanged.
- Add an administrator-only Home Assistant Ingress approval panel on unmapped
  internal port 8110 with escaped HTML, POST-only decisions, one-time CSRF and
  strict bounds/security headers.
- Persist 15-minute authority-version-2 challenges bound to the exact plan hash,
  kind, target, operation and risk; preserve idempotency, expiry, invalidation,
  replay resistance and restart recovery.
- Require separate external apply and rollback approvals and make rejection a
  terminal historical state.
- Fail active Beta 24 caller approvals closed; never silently migrate authority.
- Update handoff, audit and health contracts for external-pending, approved,
  consumed, rejected, expired and invalidated states.
- Add disposable, digest-pinned Home Assistant Core 2026.7.2 REST/WebSocket,
  id-less automation, configuration-validation and trace contract tests.
- Preserve 38 registered tools, 25 canonical tools, zero planned capabilities,
  schema version 1 and every existing public input schema. Production v1.1.2 is
  unchanged.

## 2.0.0-beta.24

- Treat top-level automation `id` as explicitly verified identity metadata,
  outside behavioral normalization, fingerprints, and plan hashes.
- Fail closed for legacy `upsert_automation` before provider dispatch and require
  the governed plan/approval/apply workflow.
- Require an explicit matching policy for every direct Home Assistant exception.
- Make forwarded client identity untrusted by default and add bounded trusted
  proxy CIDR configuration for validated IPv4/IPv6 forwarding.
- Replace whole-store rate-bucket resets with atomic bounded LRU eviction.
- Exclude known-unavailable pre-dispatch providers from provider request/failure
  counters and clamp audit-log reads to 1–500 records.
- Preserve 38 registered tools, 25 canonical tools, zero planned capabilities,
  and all public schemas. Production v1.1.2 remains unchanged.

## 2.0.0-beta.23

- Require an explicit provider-dispatch assertion before global provider request,
  success, partial, or failure counters change.
- Keep request/cursor validation, authentication, rate limiting, policy rejection,
  and snapshot-only continuation out of provider failure accounting.
- Preserve one attributable failure for real Engineering/direct provider errors
  and timeouts; keep successful partial coverage non-failing.
- Retain all Beta 22 handoff corrections, 38 registered/25 canonical tools, an
  empty planned list, all public schemas, and production v1.1.2 unchanged.

## 2.0.0-beta.22

- Normalize shared handoff evidence to one effective coverage record per logical
  source, removing synthetic dependency failures while preserving real failures.
- Treat expired, superseded, rolled-back, and validation-only terminal plans as
  retained history rather than active pending work or authorization requirements.
- Resolve automation internal IDs through one bounded state inventory and freeze
  successful automation entity IDs into structured, Markdown, and cursor scope.
- Define `risk_count` as the number of handoff items in the `risks` section and
  keep open/authorization counts limited to current actionable work.
- Retain 38 registered/25 canonical tools, all public schemas, an empty planned
  list, the read-only boundary, and production v1.1.2 unchanged.

## 2.0.0-beta.21

- Add read-only Engineering-native `handoff_generation`, increasing the beta
  catalog to 38 registered/25 canonical tools with no existing schema changes.
- Add system-status, focused-review, incident, and change handoffs with explicit
  fact/inference/recommendation/limitation and authorization contracts.
- Require apply plus verification evidence before work is called completed;
  preserve pending, failed, and rolled-back lifecycle truth.
- Add deterministic structured/Markdown output, five-minute signed sanitized
  pagination, bounded audit, dedicated health counters, and Beta 20 coverage
  semantics without any write capability.
- Remove `handoff_generation` from planned capabilities; no planned feature
  capability remains. Production v1.1.2 is unchanged.

## 2.0.0-beta.20

- Correct incident-correlation coverage so a successfully built, usable but
  incomplete dependency index has `failure_category=null` rather than
  `provider_upstream_error`.
- Distinguish complete, partial usable, failed, item-failed, unsupported,
  truncated/retention-limited, and not-requested evidence through shared coverage
  normalization.
- Separate hypothesis `missing_evidence` from stable bounded
  `coverage_limitations` while retaining supporting dependency references.
- Count only actual failed sources or source operations in health and provider
  failure telemetry; preserve partial assessment and cursor snapshot behavior.
- Reject non-canonical signed cursor encodings fail-closed without changing valid
  cursor behavior.
- Retain 37 registered/25 canonical tools, all existing public schemas, the
  read-only boundary, planned `handoff_generation`, and production v1.1.2.

## 2.0.0-beta.19

- Add read-only Engineering-native `incident_correlation`, increasing the beta
  tool count to 37 while retaining 25 canonical tools and all existing schemas.
- Correlate bounded automation, entity, trace, history, logbook, structured log,
  registry, dependency, integrity, and reliability evidence into deterministic
  ranked hypotheses with supporting and contradicting evidence.
- Add explicit confidence, causal-status, severity, coverage, event-normalization,
  clustering, pagination, security, audit, and health-counter contracts.
- Preserve the Beta 16–18 signed snapshot lifecycle; continuation performs no
  upstream collection, index work, classification, or recorrelation.
- Add no write capability; production v1.1.2 remains unchanged and
  `handoff_generation` remains planned.

## 2.0.0-beta.18

- Replace broad dotted-token template scanning with context-aware extraction from
  explicit entity-bearing fields and recognized Home Assistant template helpers.
- Reject numeric fragments, versions, IP addresses, URLs, hostnames, service
  names, member access, and arbitrary dotted prose as exact entity references.
- Preserve exact literal references for `states`, `is_state`, `is_state_attr`,
  `state_attr`, and `expand`, while reporting dynamic arguments separately and
  without an invented target.
- Harden the shared canonical entity-ID validator and retain deterministic
  deduplication, evidence IDs, index fingerprints, pagination, health, and audit
  contracts.
- Preserve all 36 public tools, all existing input schemas, the read-only safety
  model, and production v1.1.2.

## 2.0.0-beta.17

- Add the Engineering-native, read-only `configuration_integrity_analysis`
  tool, increasing the beta manifest from 35 to 36 tools while retaining 25
  canonical tools.
- Detect exact missing entity references, references to disabled and
  registry-only entities, conservative orphan-registry candidates, and
  unresolved dynamic references as distinct evidence-backed findings.
- Reuse the shared dependency index plus one bounded state inventory and one
  entity-registry inventory; unsupported coverage remains explicit.
- Reuse Beta 16 signed, immutable pagination snapshots with upstream-free
  continuation, fixed provenance, whole-analysis totals, and fail-closed
  cursor validation.
- Add deterministic deduplication, bounded detail levels, field-level
  validation, safe auditing, and dedicated health counters.
- Add no write capability and no automatic cleanup, reference rewrite,
  incident correlation, handoff generation, or RC stabilization.
- Preserve production v1.1.2 and all existing public tool input schemas.

## 2.0.0-beta.16

- Bind refreshed-index pagination snapshots and signed cursors to the final
  committed dependency-index generation, allowing immediate upstream-free
  continuation while retaining fail-closed expiry, tamper, query-change, and
  index-replacement checks.
- Separate impact findings from unique affected objects and root-cause groups in
  both results and health telemetry; retain corrected Beta 15 compatibility
  aliases with explicit deprecation metadata.
- Report confirmed target-related, unresolved requested-scope, and out-of-scope
  dynamic references separately, requiring manual review when requested coverage
  remains unresolved.
- Return stable field/reason validation details without provider activity,
  dependency-index access, or pagination state, and correct generated article
  wording without changing rule IDs.
- Preserve the 35-tool manifest, every public input schema, the read-only impact
  policy, governance boundaries, and production v1.1.2.

## 2.0.0-beta.15

- Add the read-only `change_impact_analysis` Engineering-native tool for one
  entity and a proposed rename, remove, or disable operation, increasing the
  callable beta manifest from 34 to 35 tools.
- Reuse the existing dependency index for bounded direct and indirect impact
  evidence; no second dependency graph or write authority was introduced.
- Add 22 deterministic, evidence-backed rule IDs, stable findings, affected-object
  grouping, operation-specific consequences, advisory remediation, and four
  conservative assessment states without an opaque risk score.
- Add exact state and entity-registry evidence, honest static-source coverage,
  bounded retained trace headers, and sanitized exact System Log correlation.
- Add signed evidence-bound pagination snapshots, detail-dependent payload caps,
  truthful cache/timing provenance, safe audit summaries, and identity-free health
  metrics.
- Preserve every Beta 14 tool name and input schema, governance and provider
  boundaries, and production v1.1.2.

## 2.0.0-beta.14

- Fixed the Beta 13 null analysis timestamp by accepting injected timezone-aware clock instants and capturing one UTC request instant.
- Unified `list_automation_traces` and reliability analysis behind one sanitized trace-list transport and normalization contract.
- Added Home Assistant `{start, finish}` trace interval support alongside offset ISO strings and permitted epoch timestamps.
- Made the lookback cutoff inclusive, timezone-aware, fixed for the request, and bound to pagination fingerprints.
- Added truthful trace coverage states and bounded counts for upstream, parsed, eligible, selected, retrieved, failed, malformed, duplicate, and truncated runs.
- Restricted `no_recent_execution_evidence` to trustworthy empty trace results; source defects now return partial or failure truthfully.
- Added bounded sanitized pagination snapshots so cursor pages do not repeat HA trace collection or inflate aggregate counters.
- Preserved Beta 13 correlation, chronology, root-cause, timing, cache-truth, redaction, routing, and write-boundary protections.
- Preserved all 34 tool names and input schemas; production v1.1.2 remains unchanged.

## 2.0.0-beta.13

- Corrected reliability observation chronology using timezone-aware UTC ordering independent of Home Assistant source order.
- Replaced broad System Log substring correlation with exact identifier and trace-signature bases, with safe confidence metadata.
- Added deterministic root-cause groups so overlapping trace and action findings are not presented as independent incidents.
- Standardized reliability timestamps as RFC 3339 UTC strings and trace intervals as `started_at`/`finished_at` objects.
- Distinguished the bounded System Log snapshot from unverifiable lookback retention without discarding independent findings.
- Separated cumulative Home Assistant request effort from upstream wall-clock span and concurrency.
- Marked reliability-result caching honestly unavailable and prevented pagination from inflating finding/root-cause counters.
- Preserved all 34 tool names and input schemas; production v1.1.2 is unchanged.

## 2.0.0-beta.12

- Add the read-only `automation_reliability_analysis` tool for one internal
  automation ID, increasing the beta manifest to 34 callable tools.
- Compose bounded configuration, state, blueprint, trace, referenced-entity,
  registry, and sanitized System Log evidence behind an engineering facilitator
  provider; no tool handler calls Home Assistant directly.
- Add 13 deterministic rules with stable findings, confidence/status, evidence
  references, fingerprint-bound pagination, three detail levels, and honest partial
  coverage. No opaque reliability score is produced.
- Bound lookback, traces, entity reads, concurrency, findings, evidence, log
  correlation, response size, and total duration; independent source failures retain
  useful confirmed findings.
- Add safe analysis health counters without exposing configuration or evidence.
- Collapse duplicate adjacent Matter setup-payload redaction markers while preserving
  detection and sanitizer idempotence.
- Preserve the original 25 names and input schemas, all eight prior beta-native tools,
  governance and Phase 3C boundaries, and production v1.1.2.

## 2.0.0-beta.11

- Sanitize the complete recursive Home Assistant System Log result before any
  entry selection, field bounding, normalization, formatting, or serialization.
- Add key-aware and free-text redaction for authentication material, auth flows,
  webhook secrets, Matter commissioning values, credential-bearing URLs,
  serialized Python/JSON representations, cookies, and known runtime secrets.
- Use stable category markers without exposing secret fragments, lengths, hashes,
  encodings, prefixes, or suffixes.
- Fail closed per field when sanitation raises, preserve existing markers
  idempotently, and keep prompt-like log text inert untrusted evidence.
- Report only bounded redaction categories, field counts, and fail-closed state.
- Preserve 33 tools, all original 25 input schemas, Phase 3C routing, governance,
  dependency behavior, and production v1.1.2.

## 2.0.0-beta.10

- Replace the conditionally registered `/api/error_log` REST read with Home
  Assistant's supported admin-only `system_log/list` WebSocket command.
- Preserve the `tail_lines` input while returning bounded, newest-first,
  structured warning/error entries with explicit truncation and untrusted-data
  metadata.
- Redact access secrets, Supervisor tokens, authorization material,
  credential-bearing URLs, webhook secrets, and session identifiers from log
  content before it reaches responses, application logs, or audit output.
- Classify pre-upstream request validation as `request_validation` source
  coverage with zero Home Assistant time.
- Count `recent_error_counts` once per terminal public tool failure instead of
  once at each REST, structured-response, and facilitator propagation layer.
- Preserve all 33 tools, Phase 3C's four direct administrative-read policies,
  dependency behavior, governance boundaries, and production v1.1.2.

## 2.0.0-beta.9

- Align capability truth for `get_entity`, `list_areas`, `search_services`, and
  `list_services`: lifecycle `transitional`, route `transitional_direct`, and provider
  `direct_ha_api` under four specific read-only policies.
- Preserve facilitator dispatch, normalized envelopes, source coverage, timing, audit
  correlation, and provider counters for all four administrative reads.
- Document the verified stateless Home Assistant `/api/mcp` endpoint and reject
  approximate `GetLiveContext` mappings for exact entity, area, and service semantics.
- Honor dependency-analysis limits through 100 with explicit requested/effective limit
  metadata; separate current lookup/request timing from original build provenance.
- Clarify dependency health counters as cumulative truncation events versus current
  unresolved-reference index state.
- Keep production v1.1.2 and all write, physical-action, reload, delete, and governance
  boundaries unchanged.

## 2.0.0-beta.8

- Route canonical delegated, transitional, direct-required, and prohibited tools
  through the facilitator dispatcher while preserving all 33 tool input schemas.
- Fail delegated calls with a structured provider error when the Standard HA MCP
  gateway is unavailable; never silently invoke the legacy direct-HA implementation.
- Normalize routed responses and attribute provider request, success, failure,
  partial-result, and prohibited-fallback metrics.
- Enforce a reviewed tool-specific allowlist for direct Home Assistant exceptions and
  verify that `entity_dependency_analysis` is present and serializable in `tools/list`.

## 2.0.0-beta.7

- Add the read-only `entity_dependency_analysis` tool; the beta manifest now exposes
  33 tools.
- Build a bounded in-memory dependency index from automation configuration, blueprint
  input/source roles, entity state, and entity registry evidence.
- Add exact structured/template extraction, partial source coverage, cautious stale
  assessment, stable cursors, cache/refresh/invalidation, and bounded detail levels.
- Report unsupported source families and standard-MCP delegation honestly as
  unavailable while preserving all prior schemas and production v1.1.2.

## 2.0.0-beta.6

- Establish the Engineering MCP facilitator architecture, deterministic provider
  routing policy, and transport-independent evidence-provider contracts.
- Represent standard Home Assistant MCP delegation honestly as unavailable until a
  supported nested client transport is configured and verified.
- Add bounded, paginated, deduplicated response and evidence models for future
  analytical tools, plus safe provider-routing health counters.
- Replace free-text safety keyword matching with structured action, service, target,
  entity-domain, and blueprint-input risk evidence; harmless descriptive text no
  longer produces high-risk plans.
- Preserve all 32 beta tools, the original 25 schemas, the seven beta-native schemas,
  governance persistence compatibility, and production v1.1.2.

## 2.0.0-beta.5

- Map missing or invalid change-plan lookups to `change_plan_not_found` while
  reserving storage failures for real I/O, corruption, serialization,
  permission, and atomic-write failures.
- Treat the expected create-automation availability 404 as a successful probe
  branch so client responses, logs, plan events, and tool-call audits agree.
- Reject existing automation IDs as `configuration_conflict` and malformed or
  failed HA probe responses as real upstream failures.
- Replace transport-lifetime request latency with separate MCP operation, tool,
  and Home Assistant latency summaries; open stream lifetime is excluded.
- Preserve all 32 beta tools and all original 25 compatibility schemas.

## 2.0.0-beta.4

- Add approval-based change plans for creating and updating Home Assistant
  automations, with deterministic dry-run diffs and risk classification.
- Add hash-bound approval, stale-state protection, per-target concurrency,
  controlled apply, read-back verification, and separately approved rollback.
- Add atomic beta-only governance persistence, retention, corrupt-record
  quarantine, restart recovery, safe audit events, and bounded health metrics.
- Expose six governance tools for 32 total callable beta MCP tools while
  preserving all 25 production-compatible tool schemas.

## 2.0.0-beta.3

- Add fail-closed beta deployment and metadata validation for Windows development.
- Add a repeatable beta release checklist, optional health check, and cache-delay
  troubleshooting guidance.
- Keep the production v1.1.2 add-on and runtime unchanged.

## 2.0.0-beta.2

- Explicitly register `get_server_health` with the served FastMCP registry and
  verify its `tools/list`/`tools/call` exposure.
- Correlate upstream HA 4xx/5xx failures across structured tool responses,
  logs, and audit records; entity 404s now use `entity_not_found`.
- Add typed success and failure response contracts and a stable error taxonomy.
- Add request correlation, structured logging, bounded audit records, timing,
  and safe runtime metrics.
- Add beta-native `get_server_health` and migrate `server_info`,
  `list_capabilities`, and `get_error_log` to structured responses.

## 2.0.0-beta.1

- Add an isolated, parallel-installable v2 beta add-on.
- Introduce modular application, gateway, client, model, audit, capability, and
  version boundaries.
- Preserve the v1.1.2 25-tool catalog and public argument schemas.
