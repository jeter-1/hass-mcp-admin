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

## 0. What Josh decides, and what this design does not decide

The privilege decision is Josh's and is **pending** at this design review
(D4): **[JOSH]**. This document states the options, what each grants beyond
the need, and a recommendation. It records no decision.

Two further decisions are Josh's and also pending:

- **[JOSH] 0.1** Whether the build ships new management actions (start, stop,
  update, options) or only the no-loss replacement of what Engineering
  exposes today. Section 2 separates the two so the choice is explicit.
- **[JOSH] 0.2** Whether Engineering may ever update or restart *itself*
  (section 8.4). This design excludes it.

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
| Restart (governed) | yes | unchanged semantics, new provider |
| Start, stop | no | new; modest consequence, section 6 |
| Update (with optional backup) | no | new; high consequence, section 6 |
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
  (`components/hassio/services.py`). Each takes the app slug.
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
  `hassio.app_start`, `app_stop`, `app_restart` on the exact slug, and
  `update.install` on the exact update entity with `backup: true`.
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

### 4.4 Recommendation (not a decision)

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
| Inventory read | read | none | none | bounded, sanitized; no options, no secrets |
| Restart | ELEVATED_ADMIN | hash-bound plan | unchanged state is not evidence; read back `state` after dispatch; bounded wait | **same as today** (150 s) |
| Start / Stop | ELEVATED_ADMIN, lower consequence | hash-bound plan | read back `state` | stopping Engineering's own add-on or Core-critical apps (e.g. a database Core uses) disclosed; Engineering itself refused (8.4) |
| Update | ELEVATED_ADMIN, **high** | hash-bound plan; plan shows installed, latest and relation; **refused** when relation is `store_older` or `not_comparable` unless the plan carries an explicit acknowledgement | backup (Supervisor partial backup) before update where `backup=true`; read back installed version equals `latest_version` | consequences disclosed: breaking changes, add-on restart, dependent apps |
| Options read | **excluded under (b')**; under (a) reads are redacted | none for redacted | secrets withheld by a positive allowlist | options frequently contain credentials |
| Options write | **excluded from this design**; if Josh asks, a separate design | hash-bound plan, exact read-back of non-secret keys | pre-image of non-secret keys only | secret keys are never written, read or echoed |

Apps Engineering must never act on through the typed actions: Engineering
itself, and the Supervisor add-on set it depends on. Both refusals are
`target_refused` classified results, not silent no-ops.

## 7. Secrets and options

App options commonly hold credentials. Under (b') options are not reachable.
Under (a) they are, so the build must:

- never include an option value in a plan, audit record, response or log;
- allowlist non-secret option **keys** per app by name (default: none);
- return only the **keys** and whether a value is set for non-allowlisted
  keys.

Options **write** is excluded here. If Josh wants it, it needs its own design
with the same plan, approval, read-back, rollback model as HAMCP-650.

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

The Supervisor store refuses an add-on's self-update. **Unverified**: the exact
guard line at 2026.12.0 was not located. The design refuses a target slug
equal to Engineering's own slug in all write actions regardless, and the
test in section 9 pins that refusal. **[JOSH]** if self-update should ever be
possible.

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
5. Typed service allowlist: only the four named `hassio.*` services and
   `update.install` on an exact entity; a mutant that forwards an arbitrary
   service or entity must fail.
6. Self and critical targets refused (8.4).
7. Update refusal when relation is `store_older` or `not_comparable` without
   acknowledgement.
8. Secrets: no option value reaches plan, audit or response; a mutant that
   echoes an option must fail.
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
- Whether the Supervisor guard against add-on self-update exists at these pins.
- The build's behaviour under Supervisor V2 (`/v2/apps`), which is off by
  default.
- No test was run; this is a design document.

## 11. Notes for the release docs

- Add-on inventory returns installed and latest versions with an explicit
  relation; a bare "update available" flag is no longer returned.
- `ha_get_app` and the 100-app and 32-stats caps are replaced by a
  continuation-complete inventory.
- Restart behaviour is unchanged; start, stop and update are new and
  governed.
- Install, uninstall, rebuild, repositories, options and the web-API proxy
  that `ha-mcp` offered are not provided natively; per-app stats depend on
  the privilege decision.
- The production Supervisor version was not observed.

## 12. Decisions pending (**[JOSH]**)

1. Privilege: (a) `manager`, or (b') stay on `homeassistant`; (b) is blocked.
2. Whether the build ships start, stop and update, or only the baseline.
3. Whether per-app stats are a must-keep baseline feature.
4. Whether options read/write get their own later design.
5. Whether Engineering may ever update or restart itself.
