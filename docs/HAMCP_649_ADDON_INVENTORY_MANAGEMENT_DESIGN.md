# HAMCP-649 native add-on inventory and management — design

Status: **design for Josh's review. Nothing here is built, enabled or
authorized.** This document does not authorize a protected-file change, a
deployment, a live Home Assistant access, a signing step or a release. The
build is release 2.17.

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
built, and the build is release 2.17. Where an earlier section still marks an
item **[JOSH]** or "pending", this section supersedes it.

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
secret redaction on read; a hash-bound plan with the exact pre-image; a write
that never echoes secrets; read-back; rollback to the pre-image; and
Engineering's own options excluded. The architect accepted it on 2026-12-17 as
the artifact for Codex design review (security-relevant, S11 precedent). Codex
reviews it next, then Josh signs it off; no options code is written before
both.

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
  filter, a continuation cursor.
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
| Options read | read (opt-in, one slug) | none | none; values a deny-by-default classifier cannot show are withheld by name (section 7, O1, O2) | options frequently contain credentials; Engineering's own options refused (O9) |
| Options write | ELEVATED_ADMIN | hash-bound plan of the changed keys, before and after (section 7, O3) | pre-image of shown keys plus a keyed digest of the withheld subtree; stale refusal before dispatch; read-back `applied`, `readback_mismatch`, `not_applied` or `unknown_state` (O4, O6); prepared rollback plan (O8) | withheld keys are never written, echoed or logged; no restart (O11); Engineering's own options refused (O9) |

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
design that was owed. It was accepted by the architect on 2026-12-17 as the
artifact for Codex design review; Josh's sign-off follows that review. No
options code is written before both. Everything here is a design: nothing is
built, no test has run, and A2 (HAMCP-809 part ii) builds it.

App options commonly hold credentials. Under D50 (`manager`) Engineering can
read them in full, so the design is deny-by-default: a value is shown or
written only when a classifier can show it is not a secret.

### 7.1 Facts at the Supervisor pin (2026.12.0, from source)

- **F1 Read.** `GET /addons/{slug}/info` returns `options` only to Core, to
  the app itself, or to an app with role `manager` or `admin`; any other
  caller gets `{}` (`api/apps.py:230-257`). Under `manager` Engineering gets
  the options as stored, including plaintext passwords and `!secret name`
  references. `schema` is the UI schema: a password-typed key carries
  `format: password` (`apps/options.py:388-390`), and `schema` is `None` when
  the app's schema is a bool (`apps/model.py:856-862`).
- **F2 Write.** `POST /addons/{slug}/options` with body `{options: dict}`
  **replaces** the stored options (setter `apps/app.py:668-671`); the getter
  merges the app defaults with the stored options, dicts merging and other
  types overriding (`:162-166`, `:662-666`). The handler reloads secrets and
  validates with `resolve_secrets=False`, so a `!secret` reference is stored
  as a reference; all validation happens before anything is applied
  (`api/apps.py:347-389`). A key not in the schema is **dropped** with a log
  warning, not refused (`apps/options.py:97-107`); a missing required key is
  refused. A bool schema becomes `{}`, so every posted key is dropped
  (`apps/model.py:841-846`). New options take effect at the app's next start;
  the Supervisor does not restart the app.
- **F3 Validate.** `POST /addons/{slug}/options/validate` checks the posted
  dict against the schema and returns `{valid, message, pwned}`
  (`api/apps.py:409-445`); an empty body checks the current options instead.
  `message` is `humanize_error` text and can contain option values, and so
  can the validation error of a refused options POST.
- **F4.** `/addons/{slug}/options/config` is self-only (`api/apps.py:448-460`)
  and is not used.
- **F5.** The `manager` role's path rule admits `/addons/<slug>/(?!security).+`
  (`api/middleware/security.py:142-160`).
- **F6.** Engineering holds `hassio_role: homeassistant` today
  (`hass_mcp_engineering_beta/config.yaml:13`), so its options read returns
  `{}` today. All of section 7 depends on A2's D50 change.

### 7.2 Design

**O1 Classifier.** One deny-by-default function decides, for each key path,
whether a value may be **shown**. A value is shown only if all of these hold:

1. the schema node exists, is not `format: password`, and its type is `bool`,
   `int`, `float`, `port` or `list(...)` of fixed choices; or its type is
   `str`, `match`, `email` or `url` and checks 2 to 4 also pass;
2. neither the key nor any parent key is credential-named: the normalized key
   (`sanitization.normalize_key`) has a `key_category()` (`sanitization.py:465`),
   or one of its `_`-separated segments is `password`, `passwd`, `pass`,
   `passphrase`, `secret`, `token`, `key`, `apikey`, `auth`, `credential`,
   `credentials`, `cookie`, `pin`, `psk`, `private`, `cert` or `otp`;
3. the value is not a `!secret` reference; a reference is reported by state,
   never resolved;
4. the string passes the strict sanitizer unchanged, does not match the
   known-secret set (`secret_set.contains`), and carries no URL userinfo.

Every other value is **withheld**. A withheld key is reported by name with its
state (`set`, `unset` or `reference`) and a closed reason (`password_type`,
`credential_name`, `unknown_type`, `schema_unavailable`, `value_screened`).
Its value, length and hash are never reported. When `schema` is `None`, every
value is withheld. Nested dicts and lists are classified per leaf with the
parent rule in 2; a list of dicts is classified per element.

**O2 Read.** An opt-in `include_options` on the single-slug add-on inventory
read; a bulk options read is refused. No new tool. The output carries
`options_shown`, `options_withheld` (by name, with state and reason),
`schema_available` and `classifier_version`. It is bounded to 64 KiB of
options JSON, depth 8 and 200 keys; anything past a bound is withheld by name
and `truncated` is set. `secret_set.redact_tree` runs on the whole response as
a backstop. Audit records key names and counts only.

**O3 Plan.** A governed operation `set_addon_options` for one exact slug that
is not Engineering. Its argument is `changes`, key path to new value. A key is
writable only if O1 shows it. The plan is refused, by key name, for: a
withheld key; a key not in the schema (the Supervisor would drop it silently,
F2); a `None` schema; a null or removed key; and a value that type coercion
would change (for example `"5"` for an `int`), so exact read-back is possible.
Planning builds the candidate in memory (current full options with the changes
substituted) and posts it to `options/validate`; an invalid result refuses the
plan (O5 covers the message). The hashed plan holds the slug, the installed
version, a SHA-256 of the schema, the pre-image of every shown key, the
withheld-state map (names and states), the keyed digest of the withheld
subtree (O7), the changes as before and after, the validate result with its
`pwned` flag, and the disclosure "takes effect at the next start; this plan
does not restart the app". No withheld value is ever in the plan, the store,
audit, logs or a response.

**O4 Dispatch.** Under the existing per-slug add-on lock `addon:{slug}`
(`f3_runtime/runtime.py:3717`), shared with restart, start, stop and update:

1. re-read `info`;
2. refuse `stale_state`, sending nothing, if any of these differ from the
   plan: installed version, schema digest, any shown pre-image, the
   withheld-state map, or the withheld digest;
3. refuse the self slug (O9); an unavailable self identity refuses every
   options write;
4. build the body from the **re-read** full options with only the planned
   changes substituted; withheld values pass through in memory and are never
   logged;
5. post the body to `options/validate`; if invalid, refuse and write nothing;
6. send exactly one `POST /options`, with no retry. A transport failure after
   sending is `unknown_state`, reconciled read-only and never repeated.

**O5 Supervisor error text.** A `message` is shown only after three
redactions: an exact replacement of each in-memory withheld value of 8 or more
characters (`secret_set.MIN_LENGTH`), then `secret_set.redact`, then the strict
sanitizer. If any non-empty withheld value is shorter than 8 characters, the
whole message is withheld and only `invalid` and the changed key names are
returned.

**O6 Read-back.** Re-read `info`. The outcome is exactly one of:

- `applied`: every changed key equals its planned value, every other shown
  key equals its pre-image, and the withheld digest is unchanged;
- `readback_mismatch`: anything else readable, naming the keys (values for
  shown keys only); never `applied`;
- `not_applied`: every changed key is still at its pre-image and nothing else
  changed;
- `unknown_state`: no readable `info`; never a success.

**O7 Withheld-subtree binding.** HMAC-SHA256 with a random per-process key,
over the canonical JSON of the withheld subtree, following the
`_PROCESS_WITHHELD_DIGEST_KEY` precedent (`governance/risk.py:212`). The key
is never on disk, so a stored digest cannot be brute-forced. A restart between
plan and apply makes the plan stale: it is refused and must be re-planned.

**O8 Rollback to the pre-image.** Never automatic. The task result carries a
**prepared, unapproved** rollback plan that sets the changed keys back to
their pre-image values. It needs its own approval, runs the O4 stale checks
against the post-image, and refuses if the app changed since. Neither plan
changes a withheld value, so rollback never needs a secret.

**O9 Engineering's own options.** Read and write are both **excluded**,
refused as `target_refused` with a closed reason. The self identity is
resolved as the restart guard resolves it. Engineering's options hold the
access secret and the inbound policy, and an invalid value refuses startup and
locks the connector out.

**O10 Fields.** Only `options`. `boot`, `auto_update`, `watchdog`, `network`,
`audio` and `ingress_panel` are out of scope; `network` would change exposure.

**O11 Effect.** The options plan does not restart the app. A restart is the
separate governed restart plan; the two are not combined.

**O12 Audit and panel.** Audit and the approval panel show the slug, the
changed keys before and after (shown values only), the withheld keys by name
as "unchanged, value not shown", the restart disclosure and the `pwned` flag.

**O13 Risk.** ELEVATED_ADMIN. The label is decision support only. Disclosed
consequence: a wrong value can stop the app at its next start.

**Load.** A read is one `info` GET. A plan is one `info` GET and one
validate. A dispatch is one `info` GET, one validate, one POST and one
read-back GET. All are async with a timeout. The classifier is O(keys) under
the depth cap. Nothing blocks the event loop.

### 7.3 Choices (architect, 2026-12-17)

Features-first (FF) against cautious (C):

| | Choice | Ruled |
| --- | --- | --- |
| e1 | Read classification: O1 classifier (FF) or a per-app allowlist, default empty (C) | FF; Codex attacks the classifier |
| e2 | Supervisor error text: O5 redaction (FF) or never shown (C) | FF; any withheld value under 8 characters withholds the whole message |
| e3 | Withheld digest key: persisted in `/data` (FF) or per process (C) | C |
| e4 | Rollback: prepared plan in the task result (FF) or values described only (C) | FF; still a separate approval |
| e5 | Engineering's own options: read through the classifier (FF) or refused (C) | C (D55) |
| e6 | Fields: also `boot`, `auto_update`, `watchdog` (FF) or options only (C) | C |
| e7 | Options and restart: one two-step non-atomic plan (FF) or separate plans (C) | C |
| e8 | Removing or nulling a key: allowed for optional keys (FF) or refused (C) | C |

**Capability.** The options paths are Supervisor REST, not Core, so there is
no Core command, Core lease row or new Core profile. They are gated by the
section 5.1 Supervisor capability check, extended to the two options paths; a
failed check is `capability_unavailable`, with no fallback and no use of
`ha-mcp`'s options path. That check is part of A2's explicit Josh OK with
`hassio_role: manager` (architect, 2026-12-17).

### 7.4 What Codex is asked to attack

The architect asked the design review to attack the O1 classifier in
particular: whether the credential-name list is complete; whether `str`,
`match`, `email` and `url` values can carry a secret past checks 2 to 4;
nested lists and dicts, including lists of dicts; and apps whose schema is
`None` or does not describe a stored key.

### 7.5 Tests and mutants (written first, in A2)

Each test has a mutant that disables its guard, counted after a baseline pass:

- **T1** Classifier table: every withhold reason; a password-format key with an
  innocent name; credential names (`mqtt_password`, `ApiKey`, `ssl_key`,
  nested `auth.token`); a `!secret` reference; a known-secret value; URL
  userinfo; an unknown type; a `None` schema. Mutants: drop the
  password-format check; drop the name rule.
- **T2** Synthetic sentinels in every withheld key appear nowhere in the
  response, audit, logs or store. Mutant: skip `redact_tree`, or emit a
  withheld value.
- **T3** Plan refusals: withheld key, key not in schema, `None` schema,
  coercion change, null or removed key, self slug, self identity unavailable;
  one mutant per guard.
- **T4** Plan and store JSON hold no withheld value.
- **T5** Drift: a shown key changed, or a withheld value changed with the same
  state, is refused with zero POSTs. Mutant: skip the digest compare.
- **T6** The body is the re-read options with only the changes; withheld
  values pass through unchanged; exactly one POST; a timeout gives
  `unknown_state` with no retry. Mutant: a retry.
- **T7** An invalid validate gives zero options POSTs; a sentinel in the
  message is redacted; a short withheld value withholds the message. Mutant:
  skip message redaction.
- **T8** Each of the four read-back outcomes, including a dropped key and a
  side-changed key. Mutant: treat a side change as `applied`.
- **T9** The rollback plan equals the changed keys' pre-image, holds no
  withheld value, and refuses after post-image drift.
- **T10** A restart between plan and apply gives `stale_state`.
- **T11** The add-on lock is shared with restart for the same slug.

Fixtures are synthetic: no house identifiers, no real secrets.

### 7.6 Not checked

- The `core_vlc` options schema. HA Admin reads it on the house before A2's
  live acceptance; it is part of A2's acceptance plan.
- Supervisor versions other than 2026.12.0, and the production Supervisor
  version.
- Whether the frontend posts full options (not needed by this design).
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
9. Governance: restart, start, stop, update each need an approved plan; a
   mutant that skips approval must fail.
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
  governed plan (section 7). A value that might be a secret is withheld by
  name and is never shown or written. An options change takes effect at the
  add-on's next start; the plan does not restart it. Engineering's own options
  are not readable or writable through these tools.
- The production Supervisor version was not observed.

## 12. Decisions

All seven items were answered by Josh on 2026-12-09 (D50 to D55, quoted in
Decisions (Josh) above). Item 4's options section is written in section 7
and awaits Codex review and Josh's sign-off.

1. Privilege: **decided, (a) `manager`** (D50). The `config.yaml` change needs
   Josh's named OK at the 2.17 build.
2. Management actions: **decided**: start and stop of other add-ons (D51) and
   update of other add-ons (D52) ship in the 2.17 build, with the baseline.
3. Per-app stats: **reachable natively under `manager`** (D50; A2 moot).
4. Options: **decided, read and write are in the 2.17 build** (D55). The
   options section is written (section 7, HAMCP-809 part i) and accepted by
   the architect for Codex design review; Josh's sign-off follows Codex.
5. Engineering updating, starting or stopping itself: **decided, never**
   (D53).
6. Engineering's self-restart: **decided, keep** (D54).
7. The unbound-version update contract (6.1): **accepted under D52**, with the
   unbound window disclosed and Engineering's own backup as a separate step.
