# Engineering 2.4.2-beta.19 release notes

**Status: in progress.** Engineering 2.4.2-beta.19 is the 2.15.0 build. It
builds on 2.4.2-beta.18 (the 2.14.0 build, HAMCP-590, #627). Its content lands
through item pull requests into the `release/2.15.0` integration branch, and
the final release pull request completes these notes.

On 2026-12-05 Josh answered the 2.15.0 decision sheet "All as recommended";
its item A1 names this version declaration.

Acceptance: [`V2_4_2_BETA19_ACCEPTANCE.md`](V2_4_2_BETA19_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.15.0`, created from `main` at
9ef2a6b5 (2.4.2-beta.18). Nothing is published or deployed.

## Items

An item that has not landed is not part of this release, and these notes
make no claim about its behavior. The final release pull request describes
each landed item's behavior from the landed source.

| Item | Scope | State |
| --- | --- | --- |
| HAMCP-603 | HAMCP-156 build: capability-based compatibility for Core reads and readback-verified writes | PR1 #636, PR3 #644 and PR4 #643 landed; PR5 not landed |
| HAMCP-609, HAMCP-487 | Dependency analysis stops at the analysis bounds; over-bound location context | landed (#642) |
| HAMCP-610 | Trace watch expiry notice | landed (#640) |
| HAMCP-611, HAMCP-504 | Disclosure that Core keeps only the last 5 runs of an automation nobody watches, with a one-step watch hint | not landed |
| HAMCP-612 | Apply verifier depth raised; the single and list forms Core accepts are accepted, with exact readback | landed (#639) |
| HAMCP-579 | Integrity analysis states its coverage gap in replies and adds service checks | coverage-gap statement landed (#648); service checks not landed |
| HAMCP-607 | Dependency analysis digests any exit value over 512 bytes | landed (#638) |
| HAMCP-614 | `render_template` and automation/script write rejections show Core's reason | landed (#645) |
| HAMCP-600 | Native assistant exposure list | not landed |
| HAMCP-599 | Native personal-data reads for zones, to-do items and the overview | landed (#641) |
| HAMCP-584, HAMCP-598 | Blueprint visibility refusal narrowed; search tie for a withheld automation | landed (#633, #635) |
| HAMCP-615 | Audit export in one step with a checksum | landed (#637) |
| HAMCP-602 | Session label marked non-authoritative | landed (#631) |
| HAMCP-605 | Startup refusal of an all-digit access secret (the sanitizer class fix for numbers and booleans is not in this build) | landed (#630) |
| HAMCP-597 | Dashboard risk warning for a tile with a `toggle` card feature (gap 2) | landed (#632) |
| HAMCP-626 | `list_change_plans` builds only the rows a page holds | landed (#647) |

Not in this build:
- ha-mcp 9.4.0 admission and the ha-mcp parts of the read-provider gates
  (ha-mcp stays on 9.2.0 until 2.16.0 removes it);
- the nine delegated fail-open guards;
- the HAMCP-605 sanitizer class fix for numbers and booleans; the 2.15.0
  decision kept HAMCP-605 to the startup check;
- integrity device checks (HAMCP-579), the background trace failure sweep
  (HAMCP-611), the other write-rejection sites (HAMCP-614) and default icon
  toggles on dashboards (HAMCP-597 gap 1), all planned as 2.16 rows;
- HAMCP-601 (delegated-twin retirement and the remaining parity gaps) and
  the HAMCP-530 visibility-policy build. The beta.18 notes assigned both to
  2.15; the approved 2.15.0 decision sheet does not include them.

## Known limitations

Each line applies only once its item lands.

- HAMCP-612: a plan that only rewrites an action list as a single step (or
  back) shows "Changed action steps"; the call and its safety level are
  unchanged. HAMCP-625 tracks the fix for 2.16.0.
- HAMCP-599: each to-do list returns at most its first 15 items, and fewer
  when their text is large (at most 30,000 JSON bytes per list). A deployment
  that lowers `response_size_limit` below about 35,000 can still leave out a
  list with maximal item text, named in `omitted_ids`. How much a redaction
  marker expands item text is not proven bounded.
- HAMCP-609: the digest of dropped values joins them with U+001F, as earlier
  releases did, so two different dropped sets can share a digest only when a
  dropped configuration value itself contains that control character.
- HAMCP-609, HAMCP-487: after the upgrade, rolling back or resuming a
  governed plan prepared before the upgrade is refused with
  `EXECUTION_TASK_STORAGE_ERROR` when the plan's target has a configuration
  path longer than about 109 bytes. The refusal fails closed and changes
  nothing. Josh accepted this on 2026-12-05 ("1. 642 3 2. 626 a"); for this
  release it replaces HAMCP-487's goal of leaving stored prepared-task hashes
  unchanged.
- HAMCP-614: automation and script applies through the F3 path do not show
  Core's reason yet; `render_template` and the legacy receipt path do. Josh
  accepted this on 2026-12-05 ("1. 626 time yes 2. 645 a"). HAMCP-618 tracks
  the F3 change for 2.16.0.
- HAMCP-584: a blueprint item is also refused when a withheld visibility
  declaration reads an input that its visibility can hide (a declaration of
  its own other than `true`, or a section condition), even where the item
  would have been shown. Nothing is lost against beta.18, but fewer items are
  read in this case than the rest of HAMCP-584 allows. Josh accepted this on
  2026-12-05 ("584 edge yes").
- HAMCP-603 (PR1, #636): on a Core that is not listed and not held, with a
  fresh signed registry, integration reload, add-on restart and Home
  Assistant restart are admitted on capability checks, not on an exact Core
  version pin; each still needs an approved plan. Backup stops only because
  ha-mcp 9.2.0 holds it. Notify has no Core version pin; it never had one. A
  held or revoked Core gets no admission. Josh accepted this on 2026-12-06
  ("Pins c"); for 2.15 it replaces the decision sheet's O5, which kept an
  exact-version pin on notify, backup creation, reload and the two
  restarts. HAMCP-630 decides for 2.16.0 whether these operations need a
  Core version pin at all, and how.
- HAMCP-603 (PR5, #649): Core admission is by capability (ADR-025). With a
  fresh signed registry, a Core version that has no exact authority gets each
  capability whose own checks pass (`verified_capability_checks`); a signed
  denial or revocation of the exact version still wins. The checks prove
  shape, not meaning: see "Core 2026.12.0 changes to disclose". A Core
  admitted this way has no recorded source commit or image digest; compiled
  exact authority and signed references keep theirs. Digesting real responses
  (HAMCP-604) is superseded and not built.
- HAMCP-579 (service checks): integrity replies gain the finding type
  `missing_service_reference` and a `service_name_check` block on every page
  (Josh, 2026-12-06, "579 plumbing yes"), so a compact reply can need one
  more page. Engineering now reads Core's service list (`GET /services`). The
  default query's `query_fingerprint` changes, because it hashes the
  finding-type list; a fingerprint saved before the upgrade does not match.
- HAMCP-579 (service checks): once any source drops a service reference at
  the reference cap, every source with documents reports `bounded` instead of
  `checked`; the stored references are still checked. Dynamic, malformed or
  ambiguous service names are reported as not checkable. Device ids
  (HAMCP-619, 2.16.0), entity-level template action keys and blueprint
  scripts without `sequence` are not checked.
- HAMCP-611, HAMCP-504 (#646): `list_automation_traces` adds
  `retention.watch` only when the automation is watched, or when its run ring
  is full and it is not watched; other replies are unchanged. For a full ring
  nobody watches it states that older runs may already be gone and, for a
  stored automation id, offers `set_automation_trace_watch` as a suggestion
  only; the server runs nothing. For a watched automation, `ring_full` uses
  the ring size the watch read from the automation's config. This state is in
  memory only and resets on a restart: until the next watch poll or watch
  change, `watched` is `null` and a watched automation reports
  `ring_size_source: assumed_default`. HAMCP-504's persisted run counter is
  not in this build, and Engineering does not tell whether an unwatched
  automation's failure has already rotated out (HAMCP-617, 2.16).
- HAMCP-600 (#634): the new read-only, paged tool `list_assistant_exposure`
  raises the static tool count from 103 to 104. It reads only the entity
  registry (`config/entity_registry/list`, then one
  `config/entity_registry/get_entries` read per listed entity) and never sends
  `homeassistant/expose_entity/list`. So a legacy YAML-only exposure is not
  read and an entity without a registry entry is not listed; every page says
  so (`legacy_yaml_exposure: not_read`,
  `entities_without_registry_entry: not_listed`). It needs the Core
  capabilities `core.basic_websocket_read` and
  `core.non_device_registry_read`.
- HAMCP-626: `list_change_plans` stops building rows after about 2 seconds
  and returns a shorter page with `page_limit_reason` set to the new value
  `"time_limit"`; follow `next_cursor` for the rest. The work still runs on
  the event loop, so one slow row can still hold it briefly; HAMCP-628 tracks
  moving it off the loop for 2.16.0.

## Core 2026.12.0 changes to disclose

**Draft.** These are Home Assistant Core 2026.12.0 changes, recorded by
independent reviews of Core 2026.12.0 and of ha-mcp 9.2.0 on that Core. They
are not caused by Engineering. Core applies them whenever Core 2026.12.0 is
running. Engineering returns the changed reads only after a later, separately
authorized step admits Core 2026.12.0. The final release pull request
confirms each one from the landed source.

- Automation `references` also include trigger and condition
  `options.entity_id` and `options.device_id` values, so the referenced sets
  can gain ids. The shape is unchanged.
- Statistics `change` converts offset units as a difference (10 °C is 18 °F,
  not 50 °F).
- `search/related` for an automation or a script resolves device-action
  entity ids and drops an id that does not resolve.
- Core ignores `lovelace.mode`. An install that sets only
  `lovelace.mode: yaml`, with no `resource_mode`, now reports
  `resource_mode: storage`, serves resources from storage, and no longer has
  the YAML dashboard Core used to synthesize. An install that sets
  `resource_mode` is unchanged.
- A rejected automation or script configuration (HTTP 400) also carries an
  `errors` array beside `message`. Successful saves are unchanged.
- An `input_text` value that is invalid reads back as empty.
- Legacy assistant-exposure rows are deleted after 30 days missing.
- The repairs set shrinks when a config subentry is deleted, and
  `system_health` reachability can change.
- The helper-flow catalog gains `compensation`.
- The HTTP configuration gains the setting `ssl_peer_certificate_remote`
  (default false). Engineering's HTTP security summary drops keys it does not
  know, so its reply is unchanged.
- Every successful authentication makes Core record `last_used_at` and
  `last_used_ip` on the long-lived access token, saved to Core storage. This
  includes Engineering's own Core observation, which authenticates before
  admission is decided, so it happens as soon as Core 2026.12.0 runs. It is a
  write caused by reads; it does not copy the token secret.

Capability checks prove that a response has the expected shape, not that its
values mean the same thing as before. The value changes above are the kind
no shape check sees.

## Evidence

**Pending.** The final release pull request binds each landed item's
evidence and the single Evidence tier log of the final release head.

## Tool catalog

**Pending.** The final release pull request states the expected connector
tool counts from the landed source. After upgrading, refresh the connector in
the client to see new tools.

## Rollback

**Pending.** The final release pull request states the rollback target and
whether rolling back is safe, from the storage, provider and option changes
that actually landed.
