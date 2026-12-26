# HAMCP-649 native add-on inventory and management — design

Status: **design for Josh's review. Nothing here is built, enabled or
authorized.** This document does not authorize a protected-file change, a
deployment, a live Home Assistant access, a signing step or a release. The
build was planned for release 2.17 and is now release 2.19.0 (HAMCP-809);
quoted decisions below keep their original "2.17" wording.

**Built so far (2.21.0, HAMCP-860 unit A1):** the inventory of section 5.2, list
and statistics, as the native `ha_get_app` (the existing tool name was kept, not
`get_app_inventory`), with `hassio_role: manager` as D50 chose (approved for the
build by D173b). `include_options` (O2) is not offered; add-on options, start,
stop and update are planned for 2.22.

**Built so far (2.21.0, HAMCP-860 unit A2):** the native restart, of another
add-on and of Engineering itself, behind the existing `create_addon_restart_plan`.
Every add-on is native, also the one that serves ha-mcp: the configured address
no longer decides the route. The audit record follows the closed list noted at
O12.

Base: `origin/release/2.16.0` `acb43b4f9040f4cc05e4423300d66733d8037851`
(`origin/main` after #656).

Authority verified for this design (read in exact-version source, not from
memory or from older repository pins):

| Subject | Version | Commit |
| --- | --- | --- |
| Home Assistant Supervisor | `2026.12.0` | `8ee64eb99ba042c58a0321e11d3af9f88bce7599` |
| Home Assistant Core | `2026.12.0` | `7574142344f54a1d052918c7ecb7c5172f2a7dcb` |
| ha-mcp | `9.2.0` | `95924750d3a1cdbcf6eb9ffe8dbd5a3ed6616fe5` |

The production Supervisor version is **unknown** to this design (no live
access). The earlier pins in HAMCP-218 (Supervisor `2026.09.1`, Core
`2026.10.1`) were not relied on. The build must discover capabilities at run
time (HAMCP-156) and must not hard-code a Supervisor version.

Labels used below: **verified** (read in the named source at the pin above),
**inferred** (follows from verified facts but was not read or run),
**unknown** (not established).

## Decisions (Josh)

Josh answered these at the design review on 2026-12-09. They are quoted from
the architect's record, which is `D50` to `D55` in
`~/handoffs/architect-outbox/release-2160-named-oks.md`; the quoted words are
Josh's, the consequences are the architect's record of them. Nothing here is
built, and the build was release 2.17 (now 2.19.0). Where an earlier section
still marks an item **[JOSH]** or "pending", this section supersedes it.

| ID | Question | Josh, verbatim | Outcome recorded |
| --- | --- | --- | --- |
| D50 (A1) | Add-on privilege | "A" | Option (a): `hassio_role: manager` (the architect had recommended (b')). Engineering takes over `ha-mcp`'s Supervisor role in 2.17, relocating, not adding, that exposure. Per-app stats and options read are reachable natively, so the A2 sensor workaround is **moot**. The `config.yaml` `hassio_role` change is a protected-file edit and needs Josh's **named OK at the 2.17 build**. |
| D51 (A3) | Start and stop of other add-ons | "Yes" | The 2.17 add-on build ships governed start and stop of **other** add-ons: hash-bound plan, read-back of state, one exact slug, never Engineering itself. |
| D52 (A4) | Update of other add-ons | "Yes" | The 2.17 build includes governed update of **other** add-ons under the unbound-version contract in section 6.1: `target_drift` refusal before dispatch; with `manager`, Engineering takes its own pre-update backup as a **separate step**; read-back is `applied`, `applied_unexpected_version`, `not_applied` or `unknown_state`; rollback is that backup, by hand. The unbound window is disclosed. |
| D53 (A5) | Engineering updating, starting or stopping itself | "Never" | Engineering never updates, starts or stops its own add-on. Such requests are refused with a closed reason (section 8.4). |
| D54 (A6) | Engineering's existing self-restart | "Keep" | The existing governed self-restart stays, native in the 2.17 build (baseline under D2: runtime-snapshot binding, fail closed on mismatch, new process instance as proof). |
| D55 (A7) | Add-on options read and write | "2.17" | Options **read and write** are in the 2.17 add-on build (the architect had recommended a later, separate design). |

**Options section (D55): written in section 7.** D55 puts options read and
write in the build. Section 7 is the owed options design (HAMCP-809 part i):
values shown only on positive evidence; a hash-bound plan with the exact
pre-image; a write that never echoes secrets or drops keys; closed diagnostics;
read-back; rollback from a verified post-image; and Engineering's own options
excluded. The architect accepted it on 2026-12-17 as the artifact for Codex
design review (security-relevant, S11 precedent). Codex round 1 required
changes, and the agy review followed; section 7 now carries the accepted
correction batches for both (7.4). The Codex correction-delta review (round 2,
the last design round) required changes; the architect resolved its findings
by adopting Codex's fixes, which section 7 now carries. Josh signs it off next,
including two **[JOSH]** items (O1 disclosure scope, O4 residual race). No
options code is written before that sign-off.

## 0. What Josh decides, and what this design does not decide

The privilege decision was Josh's and is answered (D50, above). The options
analysis in sections 3 to 8 is kept as the record of what each option grants
beyond the need, and the recommendation in 4.4 is the architect's, not the
decision.

Two further decisions were Josh's and are answered too (D51 to D55, above):

- **[JOSH] 0.1** Whether the build ships new management actions (start, stop,
  update, options) or only the no-loss replacement of what Engineering
  exposes today. Section 2 separates the two so the choice is explicit.
- **[JOSH] 0.2** Whether Engineering may ever *update, start or stop* itself
  (section 8.4). This design excludes those. Engineering's existing
  **self-restart is not excluded**: it is part of the no-loss baseline
  (section 1), and dropping it would be a loss that is Josh's to accept or
  refuse (section 12, item 6).

## 1. Goal and the no-loss baseline (D2)

The goal of 2.16.0 is to remove `ha-mcp` with **nothing lost**. For add-ons
the baseline is what Engineering exposes today, not everything `ha-mcp` can do.

Today (**verified** at `acb43b4f`):

- **`ha_get_app`** (`providers/upstream_platform_reads.py`, `_APP`/`_STATS`,
  `capabilities.py:1471`): installed-app inventory, `source=installed` only,
  optional `include_stats`. Per-app fields: `slug`, `name`, `version`, `state`,
  `installed`, `update_available`, `repository`, `description`. Optional stats
  for started apps: `cpu_percent`, `memory_percent`, `memory_usage`,
  `memory_limit`. Summary: `total_installed`, `started`, `stopped`,
  `updates_available`. Caps: 100 apps (`CAPS["apps"]`), stats refused above 32
  started apps (`STATS_STARTED_CAP`). `slug` is filtered by Engineering, never
  sent upstream, so add-on info and options are never requested.
- **`restart_addon`** (governed operational plan, `governance/runtime.py`,
  `f3/operational_models.py:61`, `providers/operational_lifecycle.py:514`):
  `ha_manage_addon(slug, action="restart")`, ELEVATED_ADMIN, high risk delta,
  indirect consequence, 150 s dispatch timeout, `_SAFE_SLUG` check, and
  "unchanged running state is not restart evidence"
  (`docs/F3_OPERATIONAL_CONFORMANCE.md:30`). A read-only `get_addon`
  projection (no options, no secrets) supports the restart plan's pre-image.
  **The restart target is not limited to other add-ons.** The lifecycle code
  classifies the target as `engineering_addon`, `upstream_ha_mcp_addon` or
  `other_addon` (`governance/operational_lifecycle.py` `_addon_target_class`,
  ~1035-1090). For the `engineering_addon` class (Engineering restarting
  itself) the plan baseline carries the runtime snapshot (server version,
  build SHA and the registered, Engineering and delegated tool counts) and the
  process instance id; apply fails closed when that baseline no longer matches
  (`governance/service.py:14158`); and restart is proved by a **new process
  instance** with a ready runtime (`operational_lifecycle.py` ~436-460), with
  recovery after the restart interrupts the request exercised in
  `tests/test_2_1a_beta2_operational_lifecycle.py` (~903-1007, ~2005).
  **Self-restart is therefore an existing capability in the baseline**, with
  its own recovery semantics, not an exclusion. The `upstream_ha_mcp_addon`
  class leaves with `ha-mcp` and is listed as a loss that follows from D2/D3,
  not as a design choice here.

Everything else `ha-mcp` 9.2.0 offers for add-ons (install, update, rebuild,
start, stop, uninstall, options, repositories, add-on web-API proxy) is **new
capability**, not part of the no-loss baseline, and is labelled so in section 2.

### 1.1 Defect to fix in the replacement, not to copy (C6)

The live row for `ha-mcp` itself showed `version` 9.2.0, `update_available`
true, and no newer version anywhere. **Verified root cause** (Supervisor
`supervisor/apps/app.py:650-654`): `App.need_update` is
`self.version != self.latest_version` (and false for a detached app). It is
**string inequality, not ordering**. It is true whenever the store's version
string differs from the installed one, including when the store's version is
older, a pre-release, or a different channel. The flag alone cannot tell
Josh whether an update is an upgrade.

Design consequence (binding on the build): the inventory returns, for every
app, `installed_version`, `latest_version` and an explicit
`version_relation` of `newer_available`, `equal`, `store_older`,
`not_comparable` or `unknown`, computed by Engineering. `update_available`
may be returned only alongside both versions and the relation, never alone.
`not_comparable` is returned when either string does not parse as a version
(no guessing). A missing `latest_version` is `unknown`, not `equal`.

## 2. Feature list: baseline versus new

| Feature | In baseline? | Notes |
| --- | --- | --- |
| Installed inventory: slug, name, description, state, repository | yes | same or better fields |
| Installed **and latest** version with explicit relation | no (improvement) | fixes C6; `ha_get_app` returns installed only plus a bare flag |
| Update flag | yes | kept, but only with both versions and the relation |
| Stats (cpu, memory) for started apps | yes | privilege-limited, see section 4 |
| Restart (governed), any installed add-on **including Engineering itself** | yes | unchanged semantics, new provider; self-restart keeps its runtime-baseline and new-process-instance proof (section 1) |
| Start, stop | no | new; modest consequence, section 6 |
| Update (with optional backup) | no | new; high consequence; approval **cannot bind the installed version**, section 6.1 |
| Options read and write | no | new; options hold secrets, section 7 |
| Install, uninstall, rebuild | no | **excluded** from this design; see section 8.1 |
| Repository add/remove, store reload | no | **excluded**; see section 8.1 |
| Add-on web-API proxy | no | **excluded**; arbitrary forwarding (AGENTS.md) |

Josh's decision 0.1 selects which "new" rows ship. The baseline rows ship in
every variant.

## 3. Facts at the pins

### 3.1 Supervisor role model (verified)

`supervisor/api/middleware/security.py` gates routes by the caller's role.
There are V1 (`/addons`) and V2 (`/v2/apps`) route sets. V2 is behind
`FeatureFlag.SUPERVISOR_V2_API`, default **False** (`api/__init__.py:129`), so
v1 is the practical route today. The design must treat v1's `addons` list in
`/supervisor/info` (marked "Deprecated" in `api/supervisor.py:121-143`) and the
V2 flag as fragility risks; the capability check in section 5.1 covers both.

- Role `homeassistant` (the Supervisor default for an add-on with
  `homeassistant_api: true`): `/.+/info`, `/core/.+`, `/homeassistant/.+`
  (V2 also `/apps/status`, `/apps/<slug>/status`).
- Role `manager` adds `/addons(?:/<slug>/(?!security).+|/reload)?`,
  `/store.*`, `/supervisor/.+`, `/backups.*` and more, roughly 163 routes
  (**inferred** count; HAMCP-218's count was taken at an older pin and was
  not re-derived here).
- An add-on's own `api_bypass` covers only `self` (`/addons/self/...` except
  security and update), `/info`, `/services.*`, `/discovery.*`, `/auth`.

### 3.2 What the `homeassistant` role can read (verified)

- `GET /supervisor/info` (`api/supervisor.py:121-143`): `addons[]` with
  `name`, `slug`, `version`, `version_latest`, `update_available`, `state`,
  `repository`, `icon`. No description, no stats.
- `GET /addons/<slug>/info` (matches `/.+/info`): description,
  `version`, `version_latest`, state and more. `options` is `{}` unless the
  caller is Core, the app itself, or has role `manager`/`admin`
  (`api/apps.py:237-257`, the `expose_options` rule), so options are never
  returned under this role.
- Not reachable under `homeassistant`: `GET /addons` (list), `GET
  /addons/<slug>/stats`, `POST /addons/<slug>/options`, and every action
  route.

### 3.3 Core's `supervisor/api` passthrough is closed to add-ons (verified)

Option (b) of the brief was a Core `supervisor/api` WebSocket passthrough.
At Core `2026.12.0`, `supervisor/api/proxy.py:41-62`:
`DENIED_WS_TYPE_PREFIXES = ("supervisor/", "hassio/")`, and
`CORE_API_DENY = ^hassio(?:/|_)`; the security middleware `BLACKLIST` also
blocks `/core/api/hassio...`. `ha-mcp` 9.2.0 says the same in a comment next
to its `_supervisor_api_call` (`tools_addons_9.2.0.py` ~656-690, upstream
source): the app-to-Core proxy rejects app-originated `supervisor/api`
commands, so `ha-mcp` itself uses its own manager-role token.

So option (b) is **not reachable** for an add-on token and is shown below only
because the brief asked for it.

### 3.4 What Core exposes to an add-on holding `homeassistant_api` (verified)

The Core proxy authenticates add-ons to Core as the admin `Supervisor` user
(`components/hassio/__init__.py` ~206-244). The proxy does **not** deny
`call_service` for `hassio.*` or `update.install`. Core 2026.12.0:

- Services `hassio.app_start`, `app_restart`, `app_stop`, `app_stdin`
  (and legacy `addon_*`) are registered with `async_register_admin_service`
  (`components/hassio/services.py`). Each takes the app slug. `app_stdin` is a
  **separate write capability**: it forwards a caller-supplied payload to the
  app's container (`services.py:235-249`, `write_addon_stdin`). It is **not**
  part of any allowlist in this design (sections 4.3, 6, 9 item 5).
- The `update` platform entity `update.<app>_update` has `async_install(
  version, backup)`; `update_helper.py:16-39` makes an optional partial
  backup first and then calls the Supervisor store update.
- hassio CPU and memory statistics sensors exist but are
  `entity_registry_enabled_default=False` (`sensor.py`); they do not exist for
  an app unless enabled.
- A 2026.12 unix-socket access path exists (`_socket_app`); it was **not**
  investigated here and is not relied on.

### 3.5 What `ha-mcp` 9.2.0 does (verified, upstream source)

- `ha_get_app` list: `GET /addons` plus per-started-app `GET
  /addons/<slug>/stats`. `source="available"` exposes `version_latest` as
  `version` and `version_installed`.
- `ha_manage_app` actions: install, update, rebuild, start, stop, restart,
  uninstall via `/store/addons/{slug}/install|update` and
  `/addons/{slug}/start|stop|restart|uninstall|rebuild`; plus
  `check_updates` (`POST /store/reload`), repository add/remove, options
  (`/addons/{slug}/options`) and the app web-API proxy.

## 4. Options for the privilege decision (**[JOSH]**)

Engineering's add-on `config.yaml` is a protected file
(`hass_mcp_engineering_beta/config.yaml`); a `hassio_role` change needs Josh's
named OK before it is made. The three options:

### 4.1 Option (a): `hassio_role: manager`

Engineering calls the Supervisor REST API directly with its own token.

Grants what the need requires:
- complete inventory, `GET /addons`, stats for **all** started apps (no
  Core-side sensor dependency);
- options read and write;
- start, stop, restart, update with Supervisor's own backup, in one place.

Grants **beyond** the need (this is the cost):
- Install and uninstall of any app, `POST /backups/*` including delete,
  `/store.*` repository add/remove, `/supervisor/.+` (update, restart or
  options of Supervisor), unredacted options of every app (secrets), and the
  remaining ~163 routes. An Engineering compromise or a tool bug that reaches
  the Supervisor client could reach all of these. Governance (section 6) can
  restrict *Engineering's own code*, but the **token** can do them regardless.
- It is the same role `ha-mcp` runs with today, so this is **not a regression
  against the current exposure** of the household; it is a **relocation** of
  that exposure into Engineering. Removing `ha-mcp` while taking over its
  role removes one add-on's worth of attack surface but concentrates the
  privilege in the one endpoint the Nabu Casa path exposes.

### 4.2 Option (b): Core `supervisor/api` WebSocket passthrough

**Blocked** (section 3.3). Core rejects `supervisor/*` and `hassio/*` WS types
from add-on tokens. Included only so the decision record is complete; it is
not offered as a choice.

### 4.3 Option (b'): stay on role `homeassistant`, use typed Core surfaces

This is the option the research found when (b) failed. It adds no Supervisor
privilege.

- **Inventory** from `GET /supervisor/info` (list, installed and latest
  versions) plus `GET /addons/<slug>/info` (description, repository, state,
  latest version), both reachable now.
- **Actions** through typed, argument-constrained Core service calls:
  `hassio.app_start`, `app_stop`, `app_restart` on the exact slug (plus the
  legacy `addon_start`, `addon_stop`, `addon_restart` aliases only where
  capability discovery finds the legacy names and not the new ones), and
  `update.install` on the exact update entity with `backup: true`.
  **`app_stdin` and `addon_stdin` are excluded**, as is every other
  `hassio.*` service (backup and restore services are named at
  `services.py:51,56` but were not examined and are not allowed).
- **Not reachable**: options write, options read, `GET /addons/<slug>/stats`
  for other apps, install/uninstall, rebuild, repository management, the
  web-API proxy. Each is a **loss against `ha-mcp`**, but none is in the
  baseline (section 1) except **stats**.

What b' grants **beyond** the need: `hassio.*` admin services and
`update.install` are reachable by *any* `call_service` Engineering can make
as the admin Supervisor user. Engineering already makes governed service
calls; the new surface is the *typed* wrapper, not the privilege, but the
tests in section 9 must prove no path passes an arbitrary `hassio.*` service
or an arbitrary `update.*` entity.

Stats under b': **loss** unless the hassio statistics sensors are enabled
per app (default off, **verified**). The design therefore returns stats only
when `/addons/<slug>/info` exposes them on this version (**unknown**:
the per-slug `info` of the homeassistant role was not read for stats fields)
and otherwise states `stats: "unavailable_under_role"` — a classified result,
never zeros and never absent. If Josh treats per-app stats as a must-keep
baseline feature, only option (a) preserves it. **[JOSH]**

### 4.4 Recommendation (not a decision), and the decision

**Decided (D50, "A"):** option (a) `hassio_role: manager`, with the
`config.yaml` change needing Josh's named OK at the 2.17 build. A2 (the stats
workaround) is moot under `manager`, and D51 to D55 settle start, stop, update,
self-update, self-restart and options as set out in Decisions (Josh). The
three bullets below are the recommendations as written before the answer; the
architect-side recommendation (b') was **not** chosen.

- **Features-first option:** (a) `manager`. Preserves stats and enables
  options and update in one provider; relocates, not creates, the exposure.
- **Cautious option:** (b') `homeassistant`. No new privilege; loses
  per-app stats and options, gains nothing beyond the baseline plus start,
  stop, update through Core.
- **Architect-side recommendation for discussion:** ship the baseline
  (inventory with versions and relation, governed restart) on (b'), and
  decide stats and options separately. The baseline then has **no new
  privilege** and **one explicit loss** (stats), which Josh can accept or
  reject. This keeps the one-connector topology and defers `manager` until
  options or stats justify it.

## 5. Native design

### 5.1 Capability discovery (HAMCP-156)

The build does not pin a Supervisor version. A startup and per-call
capability check classifies each of:

- `/supervisor/info` contains `addons` with `version_latest` and `state`;
- `/addons/<slug>/info` is reachable under the active role;
- `hassio.app_restart` is registered (fall back to `addon_restart`, the
  legacy alias, if the former is absent) in Core's service registry.

A failed check yields a classified `capability_unavailable` result naming the
missing capability; there is **no fallback to `ha-mcp`** and none to a
Supervisor route the role cannot reach.

### 5.2 Tool shape

A new read tool `get_app_inventory` (name proposed; **[JOSH]** if different)
replaces `ha_get_app`:

- Arguments: optional `slug`, optional `include_stats`, optional `state`
  filter, a continuation cursor, and optional `include_options` (strict
  `bool`; only with `slug` and never with a cursor; section 7, O2). The tool
  does not exist in source yet.
- Result per app: `slug`, `name`, `description`, `repository`, `state`,
  `installed_version`, `latest_version`, `version_relation`,
  `update_available` (only with the previous three), plus `stats` when
  available. Summary: `total_installed`, `started`, `stopped`,
  `updates_available`, `updates_upgrade` (count with
  `newer_available`), `updates_ambiguous` (`store_older`/`not_comparable`).
- **No new cap that hides data.** The `ha_get_app` 100-app cap is replaced by
  a continuation cursor with a stated total and a `complete` flag. The
  32-started-app stats cap is replaced by a per-call stats budget that
  returns the remainder under a continuation, never a refusal.
- Classified errors: `capability_unavailable`, `slug_not_found`,
  `supervisor_unreachable`, `stats_unavailable_under_role`,
  `version_not_comparable`.

### 5.3 Writes

Each write is a governed operational plan reusing the F3 machinery
(`restart_addon` is the existing precedent). All dispatch typed Core service
calls (b') or typed Supervisor REST calls (a); none is arbitrary forwarding.

## 6. Governance per action

Governance is proportionate to real exposure. Risk labels below are decision
support, not an independent authority (AGENTS.md).

| Action | Class | Approval | Pre-image / verification | Notes |
| --- | --- | --- | --- | --- |
| Inventory read | read | none | none | bounded, sanitized; no options unless `include_options` for one slug (options read below), no secrets |
| Restart (any installed add-on, **Engineering itself included**) | ELEVATED_ADMIN | hash-bound plan | unchanged state is not evidence; read back `state` after dispatch; bounded wait; for Engineering itself the runtime baseline and new-process-instance proof stay as today | **same as today** (150 s); self-restart is baseline (section 1), its removal is [JOSH] item 6 |
| Start / Stop | ELEVATED_ADMIN, lower consequence | hash-bound plan | read back `state` | Core-critical apps (e.g. a database Core uses) disclosed; Engineering itself **refused for start and stop** (8.4) |
| Update | ELEVATED_ADMIN, **high** | hash-bound plan of "update to the store's current version"; plan shows installed, latest (as the *expected* target) and relation; **refused** when relation is `store_older` or `not_comparable` unless the plan carries an explicit acknowledgement | backup (Supervisor partial backup) before update where `backup=true`; re-read of `latest_version` immediately before dispatch (refuse on drift); read back installed version after; **flag, not `applied`, when it differs from the approved expected version**; see section 6.1 | consequences disclosed: breaking changes, add-on restart, dependent apps; **the installed version cannot be bound** (6.1) |
| Options read | read (opt-in, one slug) | none | none; values shown only on positive evidence (boolean, published choice, reviewed entry); others withheld by typed path, unknown keys by count (section 7, O0-O2) | options frequently contain credentials; Engineering's own options refused (O9) |
| Options write | ELEVATED_ADMIN | hash-bound plan of the changed paths, before and after (section 7, O3) | pre-image of shown paths plus keyed digests of the withheld subtree and full options; `would_drop_keys` and stale refusal before dispatch, second re-read just before the POST; read-back `unknown_state`, `not_applied`, `applied` or `readback_mismatch` in that order (O4, O6); rollback plan only from a verified post-image (O8) | withheld values are never changed, echoed or logged; no upstream error text (O5); residual external-write race disclosed (O4, **[JOSH]**); no restart (O11); Engineering's own options refused (O9) |

Apps Engineering must never act on through the typed **start, stop and update**
actions: Engineering itself, and the Supervisor add-on set it depends on.
Both refusals are `target_refused` classified results, not silent no-ops.
(Restart of Engineering itself is the existing baseline capability and is not
refused; see section 1.)

### 6.1 Update: what approval can and cannot bind

**Verified at the pins: neither privilege path lets Engineering bind the
version that gets installed.**

- Core: `update.<app>_update` `async_install(version, backup)` ignores
  `version` (`components/hassio/update.py:185-199` passes only slug, backup,
  title and installed version); `update_addon` (`update_helper.py:16-39`) has no
  version parameter and calls `client.store.update_addon(addon,
  StoreAddonUpdate(backup=False))` after the optional backup.
- Supervisor: `POST /store/addons/{app}/update` (also routed with a
  `/{version}` suffix and as legacy `/addons/{app}/update`, `api/__init__.py`
  ~1047-1062) reaches `apps_app_update` (`api/store.py:238-259`). That handler
  reads only the `app` match key and a body of `backup` and `background`
  (`SCHEMA_UPDATE`, `store.py:64-69`); the path `version` is accepted by
  routing and **not read**. `AppManager.update` (`apps/manager.py` ~320-345)
  takes no version and installs `self.store[slug]`; `App._update`
  (`apps/app.py:1341-1348`) clones the store and installs `store.version` **at
  execution time**.

So the honest contract is approval of **"update to the store's current version
at execution time"**, not of a named version:

1. The plan records `installed_version`, `latest_version` (labelled
   *expected target*), `version_relation` and the store-freshness state
   (8.3). The approval hash covers all of them. The plan states in words that
   the installed version is not bound and may differ if the store changes.
2. **Immediately before dispatch** Engineering re-reads `latest_version`. If
   it differs from the planned expected target the plan is refused with
   `target_drift` and nothing is dispatched.
3. After dispatch Engineering reads back `installed_version`. Equal to the
   expected target: `applied`. Different from the expected target but changed
   from the pre-image: **not `applied`**; a classified
   `applied_unexpected_version` result reports expected, actual and the
   pre-update backup reference, and does not claim the approved operation
   happened. Unchanged from the pre-image: `not_applied`. A failure with no
   readable version: `unknown_state`, never a success.
4. **What this does not close.** After the re-read in step 2 the version can
   still change before the Supervisor clones the store. Engineering can
   detect this only after the fact (step 3); it cannot prevent it.
5. **Rollback** is the pre-update backup only. The design provides no
   automatic rollback and does not design backup restore (not in the baseline;
   restore is a separate governed action that would need its own design and
   [JOSH] approval).

How the paths differ:

| | (a) `manager` | (b') typed Core service |
| --- | --- | --- |
| Backup before update | Engineering can take the backup as its own step, then re-read `latest_version`, then dispatch the update with `backup=false`; the unbound window is Supervisor-internal only | Core's `update_addon` makes the backup and then the store call, so the unbound window **includes the whole backup duration** and Engineering cannot interpose. Taking the backup separately (a Core `hassio` backup service) would shrink the window to match (a), but that service was **not examined** and is not in the allowlist; adding it is a separate reviewed change |
| Self-update guard | The Supervisor refuses an add-on updating itself **when the request comes from that add-on** (`store.py:241-242`, `app == request.get(REQUEST_FROM)`) | The request comes from Core, so that guard does **not** apply; Engineering's own refusal (8.4) is the only guard |
| Version binding | None | None |


## 7. Secrets and options

Options **read and write** are in the build (D55). This section is the options
design that was owed. The architect accepted it on 2026-12-17 as the artifact
for Codex design review. Codex round 1 (head `70e9e5ea`) returned five High and
two Medium findings, A1-01 to A1-07, and the agy review (head `04a74608`)
returned four High, seven Medium and two Low findings, AGY-770-01 to
AGY-770-13. This revision carries the correction batches the architect
accepted for both (section 7.4). The Codex correction-delta review (round 2,
the last design round, head `81e11af5`) returned two High, one Medium and one
Low findings, A1-R2-01 to A1-R2-04; the architect resolved them by adopting
Codex's fixes, and this revision carries them (section 7.4). Josh signs it off
next. No options code is written before that sign-off. Everything here is a design: nothing is built, no test has
run, and A2 (HAMCP-809 part ii, release 2.19.0) builds it.

App options commonly hold credentials. Under D50 (`manager`) Engineering can
read them in full. The design is therefore deny-by-default: a value is shown or
written only when there is **positive evidence** that it is safe to disclose.
That evidence is either the value's type or a reviewed field entry. A credential
name withholds a value, but a value is never shown merely because its name
looks harmless.

Two items are marked **[JOSH]** for his sign-off: the disclosure scope of O1
(A1-01), including whether `boolean` and published-choice values stay writable
without a reviewed entry, and the residual external-write race of O4 (A1-04),
which is an open owner decision (7.3).

### 7.1 Facts at the Supervisor pin (2026.12.0, from source)

- **F1 Read.** `GET /addons/{slug}/info` returns `options` only to Core, to
  the app itself, or to an app with role `manager` or `admin`; any other
  caller gets `{}` (`api/apps.py:230-257`, `expose_options`). Under `manager`
  Engineering gets the options as the getter returns them, including plaintext
  passwords and `!secret name` references. It does **not** get the raw schema.
  `schema` is the **UI schema** (`app.schema_ui`, `apps/model.py:856-862`),
  which is `None` when the app's raw schema is a bool. The same response
  carries `slug` and `hassio_role` (`api/apps.py:245`, `:282`), so
  `/addons/self/info` reports Engineering's own role.
- **F2 Effective, not persisted.** The getter returns the app's defaults
  merged with the persisted overrides: dicts merge, every other type
  overrides (`_OPTIONS_MERGER`, `apps/app.py:162-166`, getter `:662-666`).
  Engineering cannot read the persisted overrides alone.
- **F3 Write replaces.** `POST /addons/{slug}/options` with body
  `{"options": dict}` validates the whole dict first. Only if validation passes
  does it store the **normalized** result as the persisted overrides,
  replacing them (`api/apps.py:347-392`; validation `:357-366`, store `:374-375`;
  setter `apps/app.py:668-671`). The setter is unconditional; there is no
  compare-and-set. Secrets are reloaded and validated with
  `resolve_secrets=False`, so a `!secret` reference is stored as a reference
  (`apps/options.py:140-148`). New options take effect at the app's next
  start; the Supervisor does not restart the app.
- **F4 Unknown keys are dropped, not refused.** A key that is not in the
  schema is skipped with a log warning, at the root
  (`apps/options.py:97-107`) and inside nested dicts (`:280-287`). Because the
  normalized result is what is stored (F3), posting a dict that contains such a
  key **removes it** from the stored options although validation succeeds. A
  missing required key is refused (`_check_missing_options`, `:295`). A bool
  schema becomes `{}` (`apps/model.py:844-845`), so every posted key is dropped.
- **F5 Coercion.** `int` and `float` values are coerced (`vol.Coerce`);
  `match` and `list` values are converted with `str()` before checking
  (`apps/options.py:176-190`). A posted value can therefore be stored in a
  different form.
- **F6 Error text.** A refused options POST raises an error whose text is
  `humanize_error(options, ex)` (`api/apps.py:361-366`; validate `:421`). Pinned Voluptuous
  0.16.0 renders the offending data with `repr()` and truncates long values.
  The Supervisor's own messages also embed data: an unknown secret
  reference's name (`apps/options.py:140-146`), a device path
  (`:191-200`), and the option key.
- **F7 Validate.** `POST /addons/{slug}/options/validate` checks the posted
  dict, sent bare (not wrapped in `options`), and returns
  `{valid, message, pwned}` (`api/apps.py:409-445`). An empty or false body
  validates the **current** options instead (`or app.options`, `:414`).
  `message` is `humanize_error` text (F6).
- **F8 Password check (external).** Only the validate endpoint runs it, never
  the options POST. Validating a `password`-typed value records the SHA-1 of
  the value (`apps/options.py:172-173`). The response starts as
  `pwned: false` (`api/apps.py:412`). A schema error sets `valid: false` and
  does **not** change `pwned` (`:419-422`). When the Supervisor's `pwned`
  setting is on, validate then checks each recorded hash in turn
  (`api/apps.py:424-445`). Each check sends the first five hex characters of
  the hash to `https://api.pwnedpasswords.com/range/`, with a 10-second
  timeout (`utils/pwned.py:16-45`). Checking stops at the first hit, or at
  the first failed check when `force` is on. When `force` is off a failed
  check is swallowed (`security/module.py:51-58`), `pwned` stays `false`, and
  the loop goes on to the next recorded hash (`api/apps.py:428-436`); so
  `pwned: null` occurs only with `force` on, and `force` then also sets
  `valid: false`. A hash already found pwned in this Supervisor process is
  answered from an in-memory cache with no request (`utils/pwned.py:20-21`),
  so the number of outbound requests is at most the number of password
  values, not exactly it.
  A schema error stops validation at the first error, so fewer hashes may be
  recorded. `pwned: false` therefore means "no hit, not checked, or the check
  failed", never "known not pwned".
- **F9 UI types.** The UI schema loses type detail (`apps/options.py:350-421`):
  - `str` and `match` both become `string`;
  - `password` becomes `string` with `format: password`; `email` and `url`
    become `string` with that format;
  - `int` and `port` both become `integer`; `float` becomes `float`; `bool`
    becomes `boolean`;
  - a length or range bound becomes `lengthMin` and `lengthMax` (`:369-377`):
    string length for strings, value range for numbers;
  - `list(a|b)` becomes `select` with `options` the published choices, a
    list of plain strings (`:407-409`);
  - `device` becomes `select` with `options` the matching device paths at
    render time, also plain strings (`:410-418`);
  - a nested dict is a node of type `schema` with a nested `schema` list,
    always `optional: true`; a list of dicts is the same with
    `multiple: true`; a list of scalars is the scalar node with
    `multiple: true` (`:428-463`);
  - an unparseable type produces **no node** (`:365-367`), and a list schema
    with no element type also produces none (`:436-439`).
- **F10.** `/addons/{slug}/options/config` is self-only
  (`api/apps.py:447-460`) and is not used.
- **F11.** The `manager` role's path rule admits
  `/addons(?:/<slug>/(?!security).+|/reload)?` and `/store.*`
  (`api/middleware/security.py:142-171`, v1; `:228-257`, v2).
- **F12.** Engineering holds `hassio_role: homeassistant` today
  (`hass_mcp_engineering_beta/config.yaml:13`), so its options read returns
  `{}` today. All of section 7 depends on A2's D50 change.
- **F13 Self.** The Supervisor maps the slug `self` to the calling app
  (`get_app_for_request`, `api/apps.py:167-178`). A request for `self` from
  Engineering therefore addresses Engineering's own options.
- **F14 Secret references.** The Supervisor treats a string that starts with
  exactly `!secret ` (with the space) as a reference (`apps/options.py:140`).

### 7.2 Design

**O0 Paths and wire shape.** Every option is addressed by a **typed path**: a
JSON array of segments, a string for a dict key and an integer for a list
index, for example `["servers", 0, "host"]`. Paths are full, so equal names at
different depths are distinct. A path is matched against the UI schema level
by level; a list index is valid only under a node with `multiple: true`, and
only when `type(i) is int` (a bool is not an index) and `0 <= i < len`. A value
whose shape does not match its node (a dict where a scalar is expected, a
scalar where a list is expected, and so on) is `shape_mismatch`: its subtree is
withheld and every write to that app is refused.

Every path-keyed collection (`changes`, `options_shown`, `options_withheld`,
the pre-image, the withheld-state map) is a JSON **array of entries**, each
`{"path": [...], ...}`, never an object keyed by option name. Stored option
names therefore never become JSON keys in a plan, so plan screening
(`screen_plan_content`, `sanitization.py:1316`, called from
`governance/storage.py:1158`) does not refuse a plan
because a withheld key is named, for example, `password`. Entries are sorted
by path, comparing segment by segment with a type tag (an integer segment
sorts before a string segment), so the order is deterministic.

**O0b Bounds (AGY-770-02).** One bounds check runs on every input before any
walk, classification or digest. If any bound is exceeded the operation is
refused as `options_bounds_exceeded` (read, plan and dispatch alike), with
counts only. Nothing is partly walked or partly digested.

- HTTP bodies are read with a chunked byte cap before parsing: `info` 512 KiB
  (precedent `MAX_SELF_INFO_BYTES`, `providers/supervisor_self.py:20`),
  validate and options responses 64 KiB. Duplicate JSON keys, `NaN` and
  `Infinity` refuse the response as `supervisor_response_invalid`.
- Options (current, candidate and read-back): 64 KiB of canonical JSON
  (O7), depth 8, 200 leaves, 128 characters per key name.
- UI schema: 64 KiB of canonical JSON, depth 8, 400 nodes; a node with a type
  outside F9's list is `unknown_type`.
- Changes: at most 32 per plan; a string value at most 1,024 characters.
- The whole read response stays within `response_size_limit` (60,000,
  `hass_mcp_engineering_beta/config.yaml:56`): output lists are bounded as in
  O2.

**O1 Classifier (positive evidence).** One deny-by-default function decides,
for each leaf path, whether its value may be **shown**. It runs on the current
value and, separately, on every proposed value (O3). A value is shown only if
it passes every veto and has evidence.

*Evidence by type* (needs no review):

- E1: the node is `boolean`;
- E2: the node is `select`, every published `options` item is a string, the
  value is one of them, and the node is not a device selector. The value then
  discloses only which published choice is set. The UI schema does not mark a
  device selector (F9), so a `select` with any published option under `/dev/`
  is treated as one. Device paths can carry hardware serial numbers, so a
  device selector needs an E3 entry.

*Evidence by review*:

- E3: a **reviewed field entry** exists for the exact app slug, typed path
  and UI `type`, `format` and `multiple`. In an entry path a list index is
  written as the index wildcard, which matches only an integer segment; a
  dict key that is literally `"*"` is an ordinary string segment and never
  matches it. An entry says `read` or `read_write`, carries a one-line reason,
  and is source-controlled in Engineering. Adding one is a reviewed code
  change. An entry whose recorded type, format or `multiple` no longer matches
  the live UI schema is ignored, and the value is withheld as
  `entry_type_changed`.
- An entry also lists the **exact app versions** it was reviewed at
  (`versions`, each an exact `info.version` string; no ranges). The Supervisor
  keeps user options across an update (`apps/data.py:57-61`) and the UI
  schema can keep the same shape while a field's meaning changes (F9), so a
  matching shape is not evidence for a version nobody reviewed. When the
  installed `info.version` is not in the list, the entry gives no evidence:
  the value is withheld as `entry_version_unreviewed` and every write to the
  path is refused. Reviewing a new version is a reviewed code change that
  adds it (A1-R2-01, architect ruling C).

*Value type.* Evidence also requires the actual stored value to have the
scalar type the evidence is about: `type(v) is bool` for E1; `str` for E2 and
for an E3 `string` or `select`; `int` and not `bool` for an E3 `integer`;
`int` or `float`, not `bool`, finite, for an E3 `float`. Any other value is
withheld as `value_type_mismatch`.

`string` (any format, including `match`), `integer` and `float` values have
**no** type evidence. Without an E3 entry they are withheld as
`needs_review`. A `select` value outside its published options, or a device
selector without an entry, is also `needs_review`. This is the narrowing A1-01
asked for, and it is **[JOSH]**: ports, numbers and ordinary strings of apps
without entries are no longer shown, while `boolean` and published-choice
values stay readable and writable without an entry.

*Vetoes* (apply even with evidence):

1. `format: password` on the node;
2. a credential name anywhere on the path. Each string segment is split into
   tokens at non-alphanumerics, at lower-to-upper case changes, inside an
   uppercase run before a capitalized word (`([A-Z]+)([A-Z][a-z])`, so
   `SSLKey` gives `SSL`, `Key`) and at letter-digit changes, then lowercased.
   Integer segments are skipped. A path is credential-named if, for any
   segment:
   - its tokens joined with `""` **contain** `password`, `passwd`,
     `passphrase`, `passcode`, `secret`, `token`, `apikey`, `accesscode`,
     `credential`, `cookie`, `privatekey`, `authorization`, `webhook` or
     `bearer`; or
   - any **token** equals `pass`, `pwd`, `key`, `auth`, `pin`, `psk`, `otp`,
     `cert`, `private`, `session` or `salt`; or
   - `sanitization.key_category` (`sanitization.py:465`) gives a category. It
     is called once for every string segment, as
     `key_category("_".join(tokens), tuple("_".join(t) for t in tokens of the
     string segments above it))`, so camel-case names reach its snake-case
     rules (`networkKey` as `network_key`, `webhookId` as `webhook_id`) and
     no integer is ever passed in its path.
   So `mqttPassword`, `mqttpassword`, `MQTT_PASSWORD`, `MQTTPass`, `SSLKey`
   and `auth.user` all veto. A veto cannot be overridden by an E3 entry; the
   registry test refuses an entry for a vetoed path.
3. the value is a secret reference: any string whose stripped, lowercased form
   starts with `!secret` (broader than F14). It is reported by state, never
   resolved;
4. screening of **every string value**, whatever its format:
   - the strict sanitizer returns it unchanged: no redacted field, no marker
     collision, not failed closed, nothing truncated;
   - it does not match the known-secret set (`secret_set.contains`);
   - it holds no PEM marker (`-----BEGIN`);
   - if it contains `://`, it must parse (`urllib.parse.urlsplit`), its
     netloc must hold no `@`, and the value must hold no `?` and no `#`. An
     unparseable value fails. This covers every scheme (`mqtt://`,
     `rtsp://`, `postgres://`, `wss://` and so on), not only `format: url`.

The token list leaves out `code`, because `zip_code` and `country_code` are
ordinary. `code` under a `matter` path is caught by `key_category`, and
`access_code` and `passcode` by the contains list, following the
`_HELPER_EFFECT_CREDENTIAL_FIELDS` precedent (`governance/risk.py:193`).

`secret_set` holds only Engineering's own startup secrets
(`secret_set.py:6-14`). A2 never adds third-party option values to it.

*State.* Each withheld path has a state: `unset` (the key is absent, or its
value is `null` on a scalar node), `reference` (veto 3) or `set` (any other
value, including `""`).

*Reasons.* Withheld values are reported by path, with state and one closed
reason, taken in this fixed precedence: `shape_mismatch`,
`schema_unavailable`, `not_in_schema`, `unknown_type`, `name_too_long`,
`password_type`, `credential_name`, `secret_reference`, `value_screened`,
`entry_type_changed`, `entry_version_unreviewed`, `value_type_mismatch`,
`needs_review`. Their value, length and hash are never
reported. When `schema` is `None`, every value is withheld and every write is
refused. A path is **named** in any output only when it is in the published UI
schema and every string segment is at most 128 characters. Paths withheld as
`not_in_schema`, `schema_unavailable` or `name_too_long` are reported **by
count only, never by name**: their names come from stored data, not from the
published schema. `name_too_long` is defensive: O0b already refuses a key
over 128 characters before classification, so it is reachable only if that
bound changes.

**O2 Read.** An opt-in `include_options` (strict `bool`, default absent) on
the single-slug add-on inventory read (`get_app_inventory`, section 5.2; the
tool does not exist in source yet). It is refused without `slug` and refused
with a continuation cursor, so a bulk options read is impossible; omitting it
returns no options. No separate tool. The output carries:

- `options_shown`, entries by typed path;
- `options_withheld`, the first 100 named entries with state and reason, and
  past that a per-reason count;
- the counts of unnamed withheld paths per reason (O1), `schema_available`,
  `classifier_version` and `effective_values: true`. The last is a reminder
  that these are merged values (F2), not the persisted overrides.

The options part of the output is bounded to 32 KiB; entries past it are
counted and `truncated` is set. `secret_set.redact_tree` runs on the whole
response as a backstop. Audit records counts and shown paths only.

**O3 Plan.** A governed operation `set_addon_options` for one exact slug that
is not Engineering (O9), created by a new plan tool `create_addon_options_plan`
(name proposed, mirroring `create_addon_restart_plan`,
`tools/governance.py:379`). The tool description says, before any call, that
planning can make the Supervisor contact `api.pwnedpasswords.com` (O14). Its
argument is `changes`, an array of `{path, value}` entries.

*Order.* Every refusal below and every local diagnostic (O5) runs, and refuses
with **zero POSTs of any kind**, before the single validate call. A rejected
`!secret` candidate is therefore never posted, so planning cannot probe which
secret names exist, and no refused plan triggers a password check.

*Refusals.* The plan is refused, naming the path where O1 allows, for:

- a slug outside `^[a-z0-9][a-z0-9_-]{0,127}$`, or `self` in any case
  (`target_refused`, before any request; O9);
- empty `changes`, more than 32, a duplicate path, two paths where one is a
  prefix of the other, a path that is not a leaf, or a list index that is not
  `type(i) is int` with `0 <= i < len`;
- a path that O1 does not show (including `entry_version_unreviewed` and
  `value_type_mismatch`); an E3 path whose entry says only `read`;
- a proposed value that fails O1 on its own. For a `select` it must be a
  published option; it must not be a secret reference; it must pass the
  vetoes and screening;
- a path not in the schema; a `None` schema; any `shape_mismatch` or
  `unknown_type` in the app's options;
- a value whose type is not exactly the node's type: `bool` for `boolean`,
  `int` (not `bool`) for `integer`, `float` for `float`, `str` for `string`
  and `select`. So `true` for an integer `1`, and `1.0` for an integer, both
  refuse (`type_mismatch`). `NaN` and `Infinity` refuse;
- a value that F5 coercion would change (`coercion_change`);
- setting a key whose current state is `unset`, a null or removed key, a list
  length change, or a new list element (e8);
- a value equal to its pre-image (`no_change`);
- any O0b bound.

*Preservation (A1-02).* Planning builds the candidate in memory: the full
current options with the changes substituted. It then walks the candidate
against the UI schema. If **any** key, at the root, in a nested dict or in any
element of a list of dicts, has no schema node, the plan is refused as
`would_drop_keys`, with a count and no POST of any kind. The check is closed
by F9: a node missing because its type is unparseable also refuses. So F4's
silent removal is refused before anything is sent.

*Validation.* The candidate, which is never empty (F7), is posted bare, once,
to `options/validate`. The response must parse as `valid` a bool and `pwned` a
bool or `null`; anything else is `supervisor_response_invalid` and refuses the
plan. `valid: false` refuses the plan with closed diagnostics (O5).

*What the plan holds.* The hashed plan holds:

- the slug, the installed version and a SHA-256 of the UI schema;
- the pre-image entries of every shown path;
- the withheld-state map (paths that may be named, states, reasons, and the
  unnamed counts);
- the keyed digest of the withheld subtree and the keyed digest of the full
  options (O7);
- the changes, as before and after;
- the password-check result (O5);
- the disclosures:
  - "takes effect at the next start; this plan does not restart the app";
  - "after this write, every effective value, including values the app
    inherits from its defaults, is stored as an override; a later change to
    the app's defaults no longer reaches those keys" (F2, F3);
  - the residual race (O4);
  - the consequence disclosure (O13).

No withheld value is ever in the plan, the store, audit, logs or a response.

**O4 Dispatch.** The add-on lock `addon:{slug}` is the one restart, start,
stop and update hold. Its active sites are the F3 lock calculator
(`f3/operational_locks.py:272-280`, `RESTART_ADDON` takes `addon:{slug}`
exclusively) and the escalation hold key (`f3/operational_models.py:641-644`);
`f3_runtime/runtime.py:3717` is the legacy conflict check. A2 registers
`set_addon_options` at all three. It is a **native** operation: its
provider dependency key is not an `ha-mcp` slug
(`f3_runtime/runtime.py:3334-3341`, `f3/operational_locks.py:245-253`), and it
needs no `ha-mcp` binding (no `_upstream_addon_binding`). Under that lock:

1. refuse the self slug (O9). An unavailable self identity refuses as
   `self_addon_identity_unavailable` with no `info` request;
2. re-read `info` (snapshot S1). A failed or invalid read is a classified
   pre-dispatch error (`supervisor_unreachable` or
   `supervisor_response_invalid`), with nothing sent; it is not
   `unknown_state`. S1 must satisfy `info.slug == slug`, `info.slug` not the
   self slug, the O0b bounds, options a dict and schema not `None`;
3. refuse `stale_state`, sending nothing, unless all of these match the plan:
   the full-options digest (`hmac.compare_digest`), the installed version,
   the schema digest, the shown entries exactly, the withheld-state map and
   the withheld digest;
4. build the body from S1's full options with only the planned changes
   substituted. Withheld values pass through in memory and are never logged.
   Re-run the O3 preservation walk on the body, and refuse `would_drop_keys`
   on failure;
5. re-read `info` again (S2), as late as possible, with the S1 checks. Refuse
   `stale_state` if the full-options digest, the schema digest or the version
   differ between S1 and S2;
6. send exactly one `POST /options` with body `{"options": body}`, with no
   retry. The POST validates the whole body before storing anything (F3).
   Its result is one of:
   - **ok**: HTTP 200 with the Supervisor's ok envelope;
   - **definitive refusal**: HTTP 4xx with the Supervisor's error envelope;
   - **ambiguous**: a timeout, a transport error, a 5xx, a 3xx, malformed
     JSON or a 200 without the ok envelope. The outcome is `unknown_state`
     (O6). It is never repeated, and a read-back is advisory only.

The dispatch no longer calls `options/validate`. The POST's own validation is
complete and runs before anything is stored. Dropping the call removes one
request from the race window and one password check (F8).

*Residual race (A1-04), **[JOSH]**.* The lock serializes Engineering's own
operations only. The Supervisor has no compare-and-set (F3). The window between
S2 and the Supervisor storing the POST therefore stays open:

- An external write to the same app that lands **in that window** is
  overwritten.
- If it changed a withheld value, read-back cannot see the loss: the
  post-image equals Engineering's body, so the outcome is `applied`.
- An external write before S2 is refused as `stale_state`. One after the POST
  is stored shows as `readback_mismatch`.

The design narrows the window to one GET-to-POST interval and discloses it in
the plan and the panel. It cannot close it. Josh decides whether to accept this
disclosed race or to ship no options writes (options read only). Codex round 2
notes that ADR-022 (`docs/architecture/ADR-022-OWNER-AUTHORITATIVE-PRODUCT-DIRECTION.md`,
"Technical integrity and owner consequence authority") lists concurrency among
execution uncertainty and makes material execution uncertainty a hard stop
that owner preference cannot override. Whether this disclosed window is
material, and so whether options writes ship, is part of the same decision;
the design does not settle it.

**O4b Transport (AGY-770-07).** A dedicated Supervisor options client, not
`HomeAssistantRestClient` (which targets `/core/api`). It follows the
dedicated-client precedent of `providers/supervisor_self.py` and adds exactly
three method-bound templates to the closed `ROUTE_TEMPLATES` registry
(`clients/paths.py:53`, method binding `_route_methods` `:296`):
`GET /addons/{}/info`, `POST /addons/{}/options` and
`POST /addons/{}/options/validate`. Any other method or template is refused
before a request. Redirects are not followed (`allow_redirects=False`), the
environment proxy is not used (`trust_env=False`) and nothing is retried.
Timeouts: `info` 15 seconds, the options POST 30 seconds, validate 60 seconds
(O14). Request bodies, headers including `Authorization`, response bodies,
`aiohttp` error text and `json.JSONDecodeError` text are never logged; such
errors become closed codes without exception chaining, as
`supervisor_self.py:156-164` does. `clients/paths.py` is a protected path; A2
names it.

**O5 Diagnostics (A1-03).** No upstream text is ever returned, logged, audited,
stored or shown in the panel. This covers the validate `message`, the options
POST error text and any HTTP body. Neither redaction nor truncation is relied
on. Instead:

- Before validating, Engineering checks each **changed** path locally against
  its UI node and returns closed codes: `type_mismatch`, `not_in_choices`,
  `length_out_of_range` (string length against `lengthMin`/`lengthMax`),
  `value_out_of_range` (a number against them), `coercion_change`,
  `required_missing`.
- A Supervisor refusal that the local check did not predict returns only
  `supervisor_validation_failed` (validate) or `supervisor_refused` (POST),
  with the changed paths, alongside the password-check result.
- The password check is reported as a closed value, from `pwned` (F8):
  - `match_found`: `true`;
  - `failed_enforced`: `null`, which only happens with `force` on, and then
    `valid` is also `false`;
  - `no_match_or_not_checked`: `false`. It is never reported as "not
    pwned". With `valid: false` it says even less, because a schema error
    stops hashing early (F8).
  `valid: true` with `match_found` makes the plan, with the result disclosed;
  `valid: false` with any value refuses the plan and reports both
  `supervisor_validation_failed` and the password result.

**O6 Read-back (A1-05, AGY-770-03).** After the POST, re-read `info`. The
outcomes are mutually exclusive and are checked in this order:

1. `unknown_state`: the POST was ambiguous (O4 step 6), whatever the
   read-back shows; or the read-back is unreadable, invalid, over a bound, not
   for this slug, or its options are not a dict. Never a success. A readable
   read-back is reported as advisory, by counts only.
2. `not_applied`: the POST was a definitive refusal, and the read-back's
   full-options digest equals S2's, with the same version and schema digest.
   Reason `supervisor_refused`.
3. `applied`: the POST was ok, the read-back's full-options digest equals the
   digest of the expected post-image (the body), and the version and schema
   digest are unchanged.
4. `readback_mismatch`: everything else. That includes a partial apply, a
   lost or added key, a side change, a changed withheld digest, a refusal
   whose read-back differs from S2, and an ok POST whose read-back still
   equals S2. It names only paths that O1 allows to be named (at most 100,
   with values for shown paths only) and counts the rest per reason. It is
   never a success.

O3 refuses a change equal to its pre-image, so 2 and 3 cannot both hold.

**O7 Bindings.** All digests are HMAC-SHA256 under a random per-process key,
following the `_PROCESS_WITHHELD_DIGEST_KEY` precedent
(`governance/risk.py:213`, accessor `withheld_effect_digest_key()` `:242`).
Each use has its own label prepended, so digests cannot be swapped:
`addon_options.full.v1`, `addon_options.withheld.v1`. The input is canonical
JSON (`sort_keys=True`, `separators=(",", ":")`, `allow_nan=False`,
`ensure_ascii=True`). The withheld digest covers the array of withheld
`[typed path, value]` pairs, with full typed paths, sorted as in O0; the full
digest covers the whole options dict, for O4 and O6. Digests are compared with
`hmac.compare_digest`. The key is never on disk, so a stored digest cannot be
brute-forced. A restart between plan and apply makes the plan stale: it is
refused and must be re-planned.

**O8 Rollback (AGY-770-04, A1-R2-02).** Never automatic. When the POST was
ok (O4 step 6) and the outcome is `applied` or `readback_mismatch`, the task
result may carry a **rollback descriptor**. It is
not a validated plan and is never dispatched as is. It follows the
`rollback_change` pattern: a separately governed reverse plan, materialized on
request (`tools/governance.py:811`; `f3_runtime/runtime.py:954-955`;
declarations `f3_runtime/registry.py:256`, `:379`, `:526`).

A descriptor is prepared only when all of these hold on the post-image:

- the options POST was ok. After a definitive refusal or an ambiguous POST
  none is prepared: Engineering cannot attribute a change it then sees, and
  a rollback could reverse another writer's change;
- the read-back was readable and within bounds; the version and schema digest
  equal the plan's; the schema is not `None`; there is no `shape_mismatch`;
- the preservation walk passes;
- the withheld digest and the withheld-state map are unchanged;
- every planned path holds exactly its pre-image value or its approved
  post-image value, and at least one holds its approved post-image value. A
  third value at any planned path prepares none;
- outside the planned paths the read-back is structurally equal to S2's
  options: with each planned path set back to its pre-image, the read-back's
  canonical JSON (O7) equals S2's, so every key at every level, every value,
  every empty container and every list length is the same;
- every rollback path is still shown and still writable (O1), and every
  pre-image value still passes O1 as a proposed value (a narrowed `select`
  fails this).

Its changes are only the planned paths that hold their approved post-image
value. It is bound to
the post-image's full and withheld digests, version, schema digest and
withheld-state map. Materializing it runs the whole O3 path (including the one
validate call) after the dispatch has released the lock, and needs its own
approval. The dispatch itself makes no validate call. It restores **effective
values** of the changed paths only; it does not restore the previous split
between persisted overrides and inherited defaults (F2), and it says so.
Otherwise the result names the paths that may be named and states that no
rollback was prepared, with the reason. Recovery is then a fresh plan or a
backup restore, which is outside this design. Neither plan changes a withheld
value, so rollback never needs a secret.

**O9 Engineering's own options and dependency apps (AGY-770-01).** Read and
write are both **excluded**, refused as `target_refused` with a closed reason.
Engineering's options hold the access secret and the inbound policy, and an
invalid value refuses startup and locks the connector out.

- The requested slug must match `^[a-z0-9][a-z0-9_-]{0,127}$`, and `self` in
  any case is refused, before any request (F13).
- The self identity comes from `SupervisorSelfAddonIdentityResolver`
  (`providers/supervisor_self.py:71`). If it is unavailable, read, plan and
  dispatch all refuse as `self_addon_identity_unavailable` without calling
  `info`.
- Every `info` response (O2, O3, O4 S1 and S2, O6) must have
  `info.slug == slug` and `info.slug` different from the self slug, else it is
  refused, as the restart guard does with its name, version and repository
  check (`governance/operational_lifecycle.py:1341-1369`).
- An app whose logs Engineering withholds (`is_withheld_addon_slug`,
  `secret_paths.py:642`) is refused for options read and write alike, with a
  closed reason, as Engineering's own options are (e9). Today that function
  matches a slug with an `ha_mcp` token (`_HA_MCP_SLUG`, `secret_paths.py:115`,
  any repository prefix or variant suffix) and the slug named by the
  configured upstream URL's Supervisor host (`_endpoint_slug`,
  `secret_paths.py:419-425`, matched at `:656`). Lifecycle actions on those
  slugs follow A2's existing rules.

**O10 Fields.** Only `options`. `boot`, `auto_update`, `watchdog`, `network`,
`audio` and `ingress_panel` are out of scope and refused if supplied;
`network` would change exposure.

**O11 Effect.** The options plan does not restart the app. A restart is the
separate governed restart plan; the two are not combined.

**O12 Audit and panel.** *As built in 2.21.0 (HAMCP-860 A2): the audit record of
the plan tool holds the slug, the action, whether a version acknowledgement was
given, the expiry, the number of changes (capped) and the plan ID. Paths,
values, withheld names and counts, the password-check result and the disclosures
are not in it; they belong to the plan and the approval panel only.* Audit and
the approval panel show:

- the slug;
- the changed paths before and after (shown values only);
- the named withheld paths as "unchanged, value not shown", and the unnamed
  counts;
- the closed password-check result;
- the disclosures listed in O3, including the residual race.

**O13 Risk.** ELEVATED_ADMIN. The label is decision support only. Disclosed
consequences: a wrong value can stop the app at its next start; a `boolean`
or `select` can change the app's security posture or log exposure (for
example TLS, anonymous access or a debug log level); and an app Core depends
on, such as a database, is named as Core-critical, as for start and stop
(section 6).

**O14 External password check (A1-07).** Planning's single validate call can
make the Supervisor contact `api.pwnedpasswords.com`, but only when all of
these hold:

- the Supervisor's `pwned` setting is on;
- the candidate has `password`-typed values set.

What is sent is a five-character SHA-1 prefix per value. Engineering makes no
outbound call itself. The plan tool's description discloses this **before**
any call (O3), and the plan and the panel repeat it. No local refusal reaches
validate (O3 order). Latency is up to 10 seconds per password value.
Engineering's validate call has a 60-second bound; past that the plan is
refused as `validate_timeout`. Dispatch makes no validate call (O4).

**Load.** A read is one `info` GET. A plan is one `info` GET and one validate.
A dispatch is two `info` GETs, one POST and one read-back GET. All are async
with the O4b timeouts. The classifier and preservation walk are O(leaves)
under the O0b bounds, which are checked first. Nothing blocks the event loop.

### 7.3 Choices (architect, 2026-12-17)

Features-first (FF) against cautious (C):

| | Choice | Ruled |
| --- | --- | --- |
| e1 | Read classification: O1 classifier (FF) or a per-app allowlist, default empty (C) | FF; after Codex r1, amended to positive evidence: type evidence for `boolean` and published non-device `select` choices, reviewed field entries for everything else (A1-01, **[JOSH]**) |
| e2 | Supervisor error text: O5 redaction (FF) or never shown (C) | was FF; after Codex r1, C: closed local diagnostics only (A1-03) |
| e3 | Withheld digest key: persisted in `/data` (FF) or per process (C) | C |
| e4 | Rollback: prepared in the task result (FF) or values described only (C) | FF, only from a verified recoverable post-image (A1-05), as an unvalidated descriptor materialized on request (AGY-770-04); still a separate approval |
| e5 | Engineering's own options: read through the classifier (FF) or refused (C) | C (architect ruling, within D55's "2.17" answer) |
| e6 | Fields: also `boot`, `auto_update`, `watchdog` (FF) or options only (C) | C |
| e7 | Options and restart: one two-step non-atomic plan (FF) or separate plans (C) | C |
| e8 | Setting, removing or nulling an unset optional key: allowed (FF) or refused (C) | C |
| e9 | Options of an app whose logs Engineering withholds (`ha-mcp`): through the classifier (FF) or refused (C) | C (architect ruling, AGY-770-12): refused for read and write with a closed reason; the list is `is_withheld_addon_slug` (`secret_paths.py:642`), see O9 |
| e10 | E3 entry scope: a declared compatible version range (FF) or exact reviewed versions (C) | C (architect ruling, A1-R2-01): any other installed version withholds as `entry_version_unreviewed` and refuses writes |

**Open owner decisions, [JOSH].** Not ruled by the architect; asked in the A1
sign-off question:

- O1 disclosure scope (A1-01), including whether `boolean` and
  published-choice values stay writable without a reviewed entry.
- The O4 residual external-write race (A1-04): accept the disclosed window,
  or ship no options writes. Codex round 2 ties this to ADR-022's
  execution-integrity stop (O4).

**Capability (AGY-770-10).** The options paths are Supervisor REST, not Core,
so there is no Core command, Core lease row or new Core profile. They are
gated by the section 5.1 Supervisor capability check, extended with a
read-only role probe: the `hassio_role` in the `/addons/self/info` response
the self resolver reads (F1) must be `manager` or `admin`. Under any other
role, options are `capability_unavailable` before any options read, so the
`{}` a `homeassistant`-role caller gets (F1) is never shown as empty options.
A 401 or 403 on an options route is also `capability_unavailable`. Nothing is
probed with `POST /options` or `POST /options/validate`. A failed check has
no fallback and no use of `ha-mcp`'s options path. That check is part of A2's
explicit Josh OK with `hassio_role: manager` (architect, 2026-12-17).

**Acceptance entry.** A2's live acceptance reads options on `core_vlc`. A2
adds that app's E3 entries, derived from its published add-on source at the
version under test and reviewed in A2's pull request. Without an entry, its
string and number options would be withheld as `needs_review`.

### 7.4 Reviews and corrections

The architect asked the design review to attack the O1 classifier in
particular. Codex round 1 (2026-12-17, head `70e9e5ea`, copy
`~/handoffs/architect/reviews/codex-hass-mcp-admin-770-r1.md`) returned
`CHANGES_REQUIRED`. The architect accepted one docs-only correction batch:

| Finding | Severity | Correction |
| --- | --- | --- |
| A1-01 classification lacks positive evidence | High | O1 rewritten: type evidence only for `boolean` and published non-device `select` choices, reviewed entries otherwise; camel-case and compound name vetoes; proposed values classified separately (**[JOSH]**: narrower disclosure) |
| A1-02 unchanged options can be silently removed | High | O3 and O4 preservation walk: `would_drop_keys` refused with zero POSTs (F4) |
| A1-03 exact replacement cannot make error text safe | High | O5: closed local diagnostics; upstream text never returned |
| A1-04 no external concurrency protection | High | O4: second re-read just before the POST, validate dropped from dispatch; residual race disclosed (**[JOSH]**: accept, or no options writes) |
| A1-05 rollback and outcomes overclaim | High | O6 ordered exclusive outcomes, `no_change` refused; O8 rollback only from a verified post-image, effective values only (F2) |
| A1-06 nested paths and bounds | Medium | O0 typed paths and `shape_mismatch`; O2 bounded overflow counts, name-length bound, `not_in_schema` by count |
| A1-07 undisclosed external check | Medium | F8 and O14: conditions, data sent, latency, result semantics; closed result values |

The agy review (2026-12-17, head `04a74608`, model `gemini-4-neon-xhigh`, copy
`~/handoffs/architect/reviews/agy-hass-mcp-admin-770-r1.md`) followed. The
architect accepted one docs-only batch for all thirteen findings:

| Finding | Severity | Correction |
| --- | --- | --- |
| AGY-770-01 self target and slug binding | High | O9: slug pattern and case-insensitive `self` refused before any request; self identity from the resolver, fail closed without `info`; `info.slug` checked on every read; no `ha-mcp` binding (F13) |
| AGY-770-02 bounds not enforced on writes | High | O0b: one bounds check before any walk or digest, refusing `options_bounds_exceeded`; HTTP byte caps; change and string caps; response limit |
| AGY-770-03 outcome and binding ambiguity | High | O4 step 6 and O6: ambiguous POST is `unknown_state`, `not_applied` only on a definitive refusal; full stale compare; strict types; O0 array wire shape; O7 canonical JSON, labels, `compare_digest` |
| AGY-770-04 rollback preconditions | High | O8: unvalidated descriptor, materialized on request; full preconditions; only differing planned paths; e8 refuses unset keys |
| AGY-770-05 read-back names stored keys | Medium | O1 naming rule; O6 names only schema paths, counts the rest |
| AGY-770-06 lock sites | Medium | O4: active lock calculator and hold key cited; native operation, no `ha-mcp` provider lock |
| AGY-770-07 transport boundary | Medium | O4b: dedicated client, three method-bound templates, no redirect, proxy or retry, no logging of bodies, headers or error text |
| AGY-770-08 classifier edge cases | Medium | O1: acronym split, extra terms, exact `key_category` call, screening of every string, closed reasons with precedence, E3 `multiple` and index wildcard, states; `secret_set` separation |
| AGY-770-09 password-check semantics and order | Medium | F8 verified at the pin; O5 mapping and combined result; O3 order (no POST before local refusals); O14 disclosure in the tool description; `value_out_of_range` |
| AGY-770-10 capability probe | Medium | 7.3 Capability: read-only role probe, no POST probe |
| AGY-770-11 test coverage | Medium | T17 to T26; section 9 item 9 |
| AGY-770-12 consequence disclosure and dependency apps | Low | O13 posture and Core-critical disclosure; O9 and e9 for `ha-mcp`; the O1 **[JOSH]** item names writability without an entry |
| AGY-770-13 citations and wording | Low | `risk.py:213`; 5.2 `include_options`; tool name; header and section 11; e5 tag; timeouts; POST body shapes; `select` item shape (F9) |

Codex round 2 (2026-12-17, the correction-delta review of head `81e11af5`,
copy `~/handoffs/architect/reviews/codex-hass-mcp-admin-770-r2.md`) found
that the batches address the earlier findings except for two gaps, and raised
two smaller items. The architect resolved them by adopting Codex's fixes, as
a stop-rule disposition, verified by the architect with no further review
round:

| Finding | Severity | Correction |
| --- | --- | --- |
| A1-R2-01 E3 entries outlive their review | High | E3 `versions`, exact reviewed versions only (e10); `entry_version_unreviewed`; value-type check `value_type_mismatch`; T1 upgrade case with positive control and mutant; T16 |
| A1-R2-02 rollback after a definitive refusal | High | O8: ok POST required; each planned path at its exact pre-image or approved post-image, at least one post-image; structural equality elsewhere, including empty containers and list lengths; T11 three negatives and a partial-apply control |
| A1-R2-03 tests contradict the design | Medium | T3 positive control outside the zero-POST cases; T12 splits pre-dispatch bounds from a post-dispatch over-bound read-back (`unknown_state`); T13 keeps `pwned: null` valid; exact request counts |
| A1-R2-04 F8 stopping and egress | Low | F8: swallowed failure continues the loop; cache of pwned hashes; T13 two-password case |

This was the last design round. There is no agy second round on this design;
agy reviews A2's code pull request. Josh's sign-off follows.

### 7.5 Tests and mutants (written first, in A2)

Each test has a mutant that disables its guard, counted after a baseline pass:

- **T1** Classifier table: every withhold reason in its precedence and both
  type evidences.
  - Password format with an innocent name.
  - Credential names: `mqtt_password`, `mqttPassword`, `mqttpassword`,
    `MQTTPass`, `SSLKey`, `ApiKey`, `ssl_key`, nested `auth.token`,
    `userPin2`, `["items", 0, "networkKey"]`,
    `["items", 0, "matter", "code"]`.
  - An unfamiliar credential in an innocent-named `string` with no entry.
  - Strings with an E3 entry carrying `mqtt://u:p@host`, `https://tok@host`,
    a query, a fragment, an unparseable `://` value and a PEM block.
  - A numeric credential (`integer` named `pin`, and an innocent-named
    `integer` with no entry).
  - `str` versus `match` and `int` versus `port`, which are indistinguishable
    in the UI schema.
  - A device `select` (options under `/dev/`) whose value is inside its
    published options (withheld without an entry), and one whose value is
    outside them.
  - A `!secret` reference, `!SECRET` and a leading space, on E1 and E3
    paths; a known-secret value; an unknown type; a `None` schema; states
    `unset` (absent and `null`), `reference` and `set` (`""`).
  - E3 matching: an entry whose `multiple` no longer matches; a literal `"*"`
    dict key not matched by the index wildcard.
  - Upgrade (A1-R2-01): an app updated to a version not in its entry's
    `versions`, with an identical UI field (same type, format and
    `multiple`) and the same stored value: withheld as
    `entry_version_unreviewed`, and a plan for the path refused with zero
    POSTs. Positive control: the same fixture at a listed version is shown
    and writable. Mutant: ignore `versions`.
  - Value type: an E1 `boolean` node holding `"true"`, an E3 `integer` holding
    `true` or `"1"`, an E3 `string` holding `5`: `value_type_mismatch`.
    Mutant: skip the value-type check.
  - Controls that must stay shown: a `boolean`, a published `select` choice,
    and an E3 `string` and `integer`.
  - Mutants: drop the password-format check; drop the case split; drop the
    acronym split; drop the compound-name check; call `key_category` on the
    last segment only; screen URLs only for `format: url`; treat `string` as
    type evidence; accept a `select` value outside its options; treat a
    device `select` as type evidence; let an entry override a veto.
- **T2** Synthetic sentinels in every withheld path appear nowhere in the
  response, audit, logs, store or panel model. The sentinels are never added
  to `secret_set`, so the classifier alone must keep them out. A separate
  case puts a `secret_set` secret in a schema key name to exercise
  `redact_tree`. Mutants: emit a withheld value; skip `redact_tree`.
- **T3** Plan refusals, one mutant per guard, each with **zero** POSTs:
  - a withheld path; a `read`-only entry; a proposed value failing O1 (a
    `!secret` reference, a non-published choice, a screened string);
  - a path not in the schema; a `None` schema; a `shape_mismatch`;
  - empty changes; 33 changes; a duplicate path; overlapping paths; a
    non-leaf path; index `-1`, index `True`, an index past the end;
  - `true` for an integer `1`; `1.0` for an integer; `NaN`;
  - coercion change; an unset key; null or removed key; list length change;
    `no_change`;
  - each O5 local code, including `value_out_of_range`;
  - slug `self`, `SELF`, a slug outside the pattern, self identity
    unavailable (no `info` request), `info.slug` different from the request,
    `info.slug` equal to the self slug, an `ha-mcp`-withheld slug.
  - Positive control, outside the zero-POST cases: a third-party app plan
    succeeds with no `ha-mcp` configured, with exactly one validate POST and
    no options POST.
- **T4** Plan and store JSON hold no withheld value; a withheld key named
  `password` passes plan screening because names are never JSON keys.
- **T5** Preservation: fixtures with an unknown unchanged key at the root,
  in a nested dict and in one element of a list of dicts, plus a node missing
  for an unparseable type. Each refuses `would_drop_keys` with **zero** POSTs
  of any kind, and the fixture's stored options are unchanged. Mutant: skip
  the walk, or skip it for nested levels.
- **T6** Drift at S1, each refused with zero POSTs: a shown key changed; a
  withheld value changed with the same state; `{}` or `[]` added; withheld-only
  dicts reordered; a changed version. Mutant: skip the digest compare.
- **T7** Race: an independent fixture writer changes a shown key, and in a
  second case a withheld value, between S1 and S2. Both refuse `stale_state`
  with zero POSTs. A write injected after S2 is documented as the residual
  race: the test asserts that the plan carries the disclosure. Mutant: skip
  S2.
- **T8** The body is S1's options with only the changes, sent as
  `{"options": body}`; withheld values pass through unchanged; exactly one
  POST; no validate call at dispatch; an S1 or S2 GET failure is a
  pre-dispatch error, not `unknown_state`. Mutant: a retry.
- **T9** Diagnostics:
  - Error fixtures from both endpoints: escaped, truncated by `repr()`,
    nested, an unknown secret-reference name and a device path.
  - Sentinels from those fixtures appear in no output sink.
  - The local check's closed codes are covered.
  - Mutant: pass the upstream message through.
- **T10** Read-back, each outcome in order:
  - a POST timeout with a read-back equal to S2, and a 500, both
    `unknown_state`; a malformed JSON and a non-ok 200 likewise;
  - a 400 with a read-back equal to S2: `not_applied`, `supervisor_refused`;
  - an ok POST with the expected post-image: `applied`;
  - a partial apply, a lost key, `{}` added, a side change, a changed
    version, and an ok POST whose read-back equals S2: `readback_mismatch`;
  - an inherited default (merged value) at the changed path;
  - unavailable read-back: `unknown_state`.
  - Mutants: treat a side change as `applied`; treat an ambiguous POST as
    `not_applied`.
- **T11** Rollback descriptor: a partial apply rolls back only the changed
  path; a side change, a narrowed `select`, a version change, a lost key, an
  unreadable post-image or a changed withheld digest prepares none; it holds
  no withheld value; materializing it after post-image drift refuses; the
  dispatch makes zero validate calls and the lock is released before the
  materialization's validate.
  - No descriptor (A1-R2-02): a definitive refusal (400) after which a
    fixture writer changes the planned path from its pre-image A to C before
    read-back; an ok POST whose read-back holds a third value C at a planned
    path; an ok POST with an unrelated empty dict or empty list added, or a
    list length changed, outside the planned paths.
  - Control: an ok POST where one of two planned paths holds its post-image
    and the other its pre-image prepares a descriptor for the first path
    only.
  - Mutants: always prepare; prepare after a definitive refusal; compare only
    shown paths outside the planned ones.
- **T12** Typed paths and bounds:
  - repeated names at two depths;
  - list reordering, which is stale;
  - a shape mismatch, which is withheld, and every write refused;
  - pre-dispatch, in a read and in a plan: 201 leaves with the unknown key
    at leaf 201, depth 9, options over 64 KiB, a 129-character key, an
    oversized schema, an oversized HTTP body and a 1,025-character string:
    all `options_bounds_exceeded`, zero POSTs;
  - post-dispatch: an ok POST whose read-back has a 129-character key or
    exceeds another O0b bound is `unknown_state` (O6 1), one options POST,
    the key never printed, no rollback;
  - 101 withheld paths: 100 named, the rest counted;
  - unknown-key names (within bounds) in a read and in a
    `readback_mismatch` (an external write between POST and read-back):
    counted, never printed, and no rollback prepared;
  - a schema-less app: read withheld, write refused.
  - Mutant: walk partly past a bound; name every differing path.
- **T13** Password check: setting off; service unavailable with `force` off
  (`no_match_or_not_checked`); service unavailable with `force` on
  (`failed_enforced`, plan refused); a positive match with `valid: true`
  (plan made, disclosed) and with `valid: false` (refused, both results); a
  schema error with `pwned: false` (not `failed_enforced`); a missing `pwned`,
  or one that is neither a bool nor `null` (a string, a number):
  `supervisor_response_invalid`. `pwned: null` is valid input and maps to
  `failed_enforced`, never to `supervisor_response_invalid`. A validate
  exceeding its bound (`validate_timeout`). Each case makes exactly one
  validate POST and no options POST. Two password values where the first
  check fails with `force` off and the second matches: `match_found`
  (A1-R2-04). Mutant: report `pwned: false` as not pwned.
- **T14** A restart between plan and apply gives `stale_state`.
- **T15** Through the F3 runtime, not only the legacy conflict check, the
  add-on lock is shared with restart for the same slug, with no `ha-mcp`
  configured. Mutant: register `set_addon_options` outside the lock
  calculator.
- **T16** Registry: every E3 entry names a slug, typed path, UI type, format,
  `multiple`, a non-empty list of exact `versions`, mode and reason; no entry
  exists for a vetoed path (including `SSLKey`-style names); an entry with no
  `versions` or a version range is refused. Mutants: add a vetoed entry;
  accept an entry without `versions`.
- **T17** Approval: an unapproved `set_addon_options` plan is not dispatched;
  a tampered plan hash is refused. Mutant: skip approval.
- **T18** O9 read: `self`, `SELF`, an unavailable self identity (no `info`
  request) and an `info.slug` mismatch are refused on the read path.
  e9: synthetic slugs shaped like a store `ha-mcp` app and its webhook proxy
  (`0a1b2c3d_ha_mcp`, `0a1b2c3d_ha_mcp_webhook_proxy`), and the slug named
  by the configured upstream URL's host, are refused for options read and
  plan with the closed reason and no Supervisor request. Mutant: drop the
  `is_withheld_addon_slug` check.
- **T19** O2: `include_options` without `slug`, or with a cursor, is refused;
  a non-bool value is refused; omitting it returns no options; the response
  stays within `response_size_limit`.
- **T20** O10: `boot`, `auto_update`, `watchdog`, `network`, `audio` and
  `ingress_panel` in a plan request are refused.
- **T21** Capability: a fixture with role `homeassistant` that returns 200
  `options: {}` on `info` and 403 on `GET /addons` gives
  `capability_unavailable`, with zero POSTs and no use of `ha-mcp`.
  Mutant: show `{}` as empty options.
- **T22** Transport: `GET` or `DELETE` on `/addons/{}/options`, an
  unregistered template such as `/addons/{}/security`, and a 3xx redirect are
  refused; malformed JSON and an `aiohttp` error carrying a sentinel leave
  the sentinel in no log or exception. Mutant: follow redirects.
- **T23** Dispatch self check: an `info.slug` equal to the self slug at S1 or
  S2 is refused with zero POSTs.
- **T24** Positive end to end: an approved plan applies, reads back
  `applied`, and its rollback descriptor, materialized and separately
  approved, restores the pre-image.
- **T25** O3 order: every local refusal makes zero validate calls, so no
  password check runs.
- **T26** O13: the plan and panel carry the posture and Core-critical
  disclosures.

Fixtures are synthetic: no house identifiers, no real secrets. Supervisor
behavior is reproduced in fixtures from the cited source, not from a live
Supervisor.

### 7.6 Not checked

- The `core_vlc` options schema and its E3 entries, including the exact
  versions they name. A2 derives them from the app's published source and
  reviews them in its pull request. HA Admin
  confirms the live schema before A2's live acceptance.
- Supervisor versions other than 2026.12.0, and the production Supervisor
  version.
- Whether the production Supervisor has the `pwned` or `force` setting on.
- Whether the frontend posts full options (not needed by this design).
- The bound values in O0b were chosen for this design, not measured against
  real apps; A2 reports any app that exceeds them.
- No test was run; this is a design.

## 8. Exclusions and open items

### 8.1 Excluded actions

Install, uninstall, rebuild, repository management and the web-API proxy are
**not** designed. Reasons: install brings in third-party code with
`hassio_role` and other privileges; uninstall destroys data; repositories add
a new supply-chain source (AGENTS.md "supply chain"); the proxy is arbitrary
forwarding (AGENTS.md "arbitrary forwarding"). Each would be a security
architecture change needing explicit scope, negative tests and focused review.
They are listed as losses against `ha-mcp` in the release notes.

### 8.2 Provider boundary

The new provider is Engineering-native. It is **not** a delegated `ha-mcp`
provider, so the HAMCP-129 projected-allowlist semantics do not carry over;
the new projection has its own allowlist and tests.

### 8.3 Stale-store caveat

`latest_version` is only as fresh as the Supervisor's last store refresh. The
inventory states `latest_checked_at` if the Supervisor exposes it (**unknown**
at these pins) and otherwise states `store_freshness: "unknown"`. A store
refresh (`POST /store/reload`) needs `manager`; under (b') it is not
reachable and the inventory says so.

### 8.4 Engineering updating itself

**Verified** (`api/store.py:241-242`): the Supervisor refuses an add-on's
update of itself, but only when the request originates from that add-on
(`app == request.get(REQUEST_FROM)`). Under (b') the request comes from Core,
so this guard does not cover Engineering. The design therefore refuses a
target slug equal to Engineering's own slug for **start, stop and update**
regardless of path, and the test in section 9 pins that refusal. Restart of
Engineering itself is the existing baseline capability (section 1) and is not
affected by this section. Decided (D53, "Never"): self-update, self-start and
self-stop are never possible; the refusal stays. D54 ("Keep") keeps
self-restart.

## 9. Tests and mutants (class tests first)

Class tests, each with a mutant that disables the guard:

1. Inventory returns installed and latest versions and the relation; a mutant
   that drops `latest_version` or returns the bare flag must fail.
2. `version_relation` classes: newer, equal, store-older, non-comparable,
   unknown; a mutant using string inequality must fail the store-older case.
3. Completeness: more than 100 apps, more than 32 started apps, continuation
   works, `complete` is false until the last page; a mutant that truncates
   silently must fail.
4. Capability discovery: each missing capability yields
   `capability_unavailable`; no fallback; a mutant that falls back to
   `ha-mcp` must fail.
5. Typed service allowlist: only `hassio.app_start`, `app_stop`,
   `app_restart` (and the legacy `addon_*` equivalents where the new names are
   absent) and `update.install` on an exact entity. Legitimate lifecycle calls
   pass; `app_stdin`, `addon_stdin`, every other `hassio.*` service and
   arbitrary services or entities are rejected before dispatch. A mutant that
   adds `app_stdin` or forwards an arbitrary service or entity must fail.
6. Self and critical targets refused for start, stop and update (8.4). A
   restart of Engineering itself still takes the existing path with its
   runtime baseline and new-process-instance proof; a mutant that drops that
   proof must fail.
6a. Baseline matrix (section 1): restart of an ordinary add-on and of
   Engineering itself each keep today's governance, timeouts and recovery;
   each proposed loss (for example the `ha-mcp` target class) is listed and
   awaits Josh.
6b. Update version binding (6.1): (i) store version unchanged between plan
   and dispatch: `applied`; (ii) store version changed after approval and
   before dispatch: refused `target_drift`, no dispatch; (iii) store version
   changed during the backup: the call may install the newer version, and the
   result must be `applied_unexpected_version`, never `applied`; (iv) a mutant
   that reports `applied` on a version mismatch must fail; (v) a mutant that
   skips the pre-dispatch re-read must fail case (ii).
7. Update refusal when relation is `store_older` or `not_comparable` without
   acknowledgement.
8. Secrets: no withheld option value reaches plan, audit or response; a
   mutant that echoes one must fail. The options tests are listed in section
   7.5.
9. Governance: restart, start, stop, update and `set_addon_options` each need
   an approved plan; a mutant that skips approval must fail (options: 7.5
   T17).
10. Redaction and boundedness of every response.

Fixtures are synthetic. No house identifiers, no real app slugs beyond
well-known public add-on names, no tokens.

## 10. What was not checked

- **No live Home Assistant or Supervisor access.** The production Supervisor
  version is unknown. All role and route behaviour is from source at the pins.
- The `hassio_role` route counts for `manager` were not re-derived at
  `2026.12.0`.
- Whether `/addons/<slug>/info` carries stats or a store-refresh timestamp
  under role `homeassistant` was not established.
- Whether the unix-socket path (`_socket_app`) changes any of section 3.3.
- Whether Core's `hassio` backup services (`services.py:51,56`) are usable by
  Engineering and could narrow the update window under (b'); named only.
- Whether any caller other than the handlers read here can pass a target
  version to a store update; the handler and manager read do not.
- The target classes of the existing restart other than the three named in
  `_addon_target_class` were not enumerated beyond that function.
- The build's behaviour under Supervisor V2 (`/v2/apps`), which is off by
  default.
- No test was run; this is a design document.

## 11. Notes for the release docs

- Add-on inventory returns installed and latest versions with an explicit
  relation; a bare "update available" flag is no longer returned.
- `ha_get_app` and the 100-app and 32-stats caps are replaced by a
  continuation-complete inventory.
- Restart behaviour is unchanged, including restart of Engineering itself;
  start, stop and update are new and governed. Update approval cannot bind
  the installed version (the Supervisor installs the store's current version
  at execution); the result reports a mismatch instead of claiming success.
- Install, uninstall, rebuild, repositories and the web-API proxy that
  `ha-mcp` offered are not provided natively; per-app stats depend on the
  privilege decision.
- Add-on options can be read for one add-on at a time and changed through a
  governed plan (section 7). A value is shown only when it is a boolean, a
  published choice, or covered by a reviewed field entry; any other value is
  withheld and is never shown or written. A change that would drop an option
  the Supervisor does not know is refused. Error details from the Supervisor
  are not shown. An external change made at the same moment as an options
  write can be overwritten; the plan says so. An options change takes effect at the
  add-on's next start; the plan does not restart it. Engineering's own options,
  and those of `ha-mcp` (e9), are not readable or writable through
  these tools.
- After an options write, every effective value of that add-on, including
  values it inherits from its defaults, is stored as an override, so a later
  change to the add-on's defaults no longer reaches them. A rollback restores
  the changed values only, not that split.
- Planning an options change runs the Supervisor's validation, which can send
  a five-character SHA-1 prefix of each password option to
  `api.pwnedpasswords.com` when the Supervisor's password check is on. The
  plan tool says so before it is used.
- The production Supervisor version was not observed.

## 12. Decisions

All seven items were answered by Josh on 2026-12-09 (D50 to D55, quoted in
Decisions (Josh) above). Item 4's options section is written in section 7,
corrected after Codex round 1, the agy review and Codex round 2, and awaits
Josh's sign-off.

1. Privilege: **decided, (a) `manager`** (D50). The `config.yaml` change needs
   Josh's named OK at the 2.17 build.
2. Management actions: **decided**: start and stop of other add-ons (D51) and
   update of other add-ons (D52) ship in the 2.17 build, with the baseline.
3. Per-app stats: **reachable natively under `manager`** (D50; A2 moot).
4. Options: **decided, read and write are in the 2.17 build** (D55). The
   options section is written (section 7, HAMCP-809 part i) and accepted by
   the architect for Codex design review. Codex round 1 and the agy review
   required changes, and both correction batches are in section 7. Codex
   round 2 required changes, which the architect resolved by adopting Codex's
   fixes. Josh's sign-off is next and covers two **[JOSH]** items: the disclosure scope of O1, including writability of
   `boolean` and published-choice values without a reviewed entry (A1-01),
   and accepting the residual race of O4 or shipping no options writes
   (A1-04, with ADR-022's execution-integrity stop).
5. Engineering updating, starting or stopping itself: **decided, never**
   (D53).
6. Engineering's self-restart: **decided, keep** (D54).
7. The unbound-version update contract (6.1): **accepted under D52**, with the
   unbound window disclosed and Engineering's own backup as a separate step.
