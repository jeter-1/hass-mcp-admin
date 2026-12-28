# Engineering 2.4.2-beta.26 release notes

**Status: in progress.** Engineering 2.4.2-beta.26 is the 2.21.0 build. It
builds on 2.4.2-beta.25 (the 2.20.0 build, HAMCP-866, #821). Its content
lands through item pull requests into the `release/2.21.0` integration
branch, and the final release pull request completes these notes.

The owner approved the 2.21.0 plan (D171b). It covers the removal of every
use of the ha-mcp add-on, native add-on list, stats and restart, recovery
when a stored record is damaged or a lock outlives its plan, shared secret
screening, small read fixes and checks, and a newer Core binding only if one
is needed.

Acceptance: [`V2_4_2_BETA26_ACCEPTANCE.md`](V2_4_2_BETA26_ACCEPTANCE.md).
Per-release records: [release index](RELEASES.md).

## Current state

The version is materialized on `release/2.21.0`, created from `main` at
a1ccce95 (unit D0, HAMCP-896). The items listed below are on the branch.
Nothing is published or deployed. The code for ha-mcp is still in the source
until units H2 to H4 land; what still uses it is stated below.

## Items

Each item is listed by its own pull request; the others are pending.

### Native add-on list and statistics (unit A1: HAMCP-860 part, HAMCP-858, HAMCP-460)

- **`ha_get_app` no longer uses ha-mcp.** Engineering asks Supervisor directly.
  The list also works while Home Assistant Core is down. `include_stats` adds
  CPU and memory use for at most 32 started add-ons on the page. The list is
  paged: 50 add-ons by default, `next_offset` gives the next page.
- **A larger permission.** The add-on's Supervisor role goes from
  `homeassistant` to `manager`. Supervisor has no smaller role for these reads.
  The role would also allow installing and removing add-ons, deleting backups
  and changing host settings; Engineering's own code has no way to do those,
  but Supervisor would not stop it. Home Assistant shows a lower security
  rating for the add-on because of this role.
- **Two add-ons hold that role for a time.** ha-mcp keeps its own `manager`
  role until you uninstall it.
- **Add-on options are not shown.** `include_options` is refused. It is planned
  for a later release.
- **Clearer failures.** When an add-on is not found, the reply names the
  provider that was asked, instead of always naming ha-mcp.

### Native add-on restart (unit A2: HAMCP-900, HAMCP-250, HAMCP-151; HAMCP-860, HAMCP-857 and HAMCP-436 in part)

- **Add-on restarts no longer use ha-mcp.** `create_addon_restart_plan` makes the
  same kind of plan as before, and you still approve it. Applying it now asks
  Supervisor directly, for any add-on and for Engineering itself. The configured
  ha-mcp address does not matter any more.
- **ha-mcp is an ordinary add-on here.** Engineering can restart it like any
  other. The result then says only that Supervisor confirmed the restart and that
  the add-on is running again.
- **Nothing else was switched on.** Engineering still cannot start, stop or
  update an add-on or change its options.
- **A wrong argument is refused.** The tool used to ignore an argument it does
  not know, so a request with `action: stop` made a plan to restart. Now it is
  refused and no plan is made.
- **Plans made before the update** through ha-mcp are refused; make a new one.
  See unit H3 below.

### No more calls to ha-mcp (unit H1: HAMCP-731, HAMCP-675, HAMCP-897 in part)

- **Engineering does its own work.** It no longer contacts ha-mcp when it starts,
  for its health or in any tool. All 116 tools are Engineering's own.
- **Two tools are gone.** Use `get_blueprint` instead of `ha_get_blueprint`, and
  `get_system_health` instead of `ha_get_system_health`. Start a new session in
  your AI client after the update so that it loads the new tool list.
- **Health says `retired`.** The three ha-mcp blocks in `get_server_health` hold
  only that word. It is not an error, and it does not matter whether an ha-mcp
  address is still set.
- **A faster start.** Engineering no longer waits up to 20 seconds for ha-mcp.

### The old read path is deleted (unit H2: HAMCP-652 in part, HAMCP-877)

- **Nothing to do for most people.** No tool changes its name, inputs or reply.
- **The option `ha_mcp_release_registry_enabled` has no effect any more.** If it
  is still on, the add-on starts as usual and logs one warning. Turn it off; a
  later unit of this release removes it.
- **Each call stands alone.** With that option on, later calls of a session used
  the first call's record and could pass an outdated Core check. That mode is
  gone.

### Old plans that were made with ha-mcp (unit H3: HAMCP-652 in part, HAMCP-898, HAMCP-826, HAMCP-559, HAMCP-470)

- **You can still read them.** Plans and tasks that an older version made with
  ha-mcp stay in the list and in the audit record.
- **They are not carried out any more.** Approving or applying one is refused and
  nothing is sent. Make a new plan for the same change.
- **One that had been sent, but was not confirmed,** goes to manual review. Check
  the result in Home Assistant yourself. The target of a backup, a reload or a
  restart is free again 24 hours after the send; that of a dashboard at once.
- **One name is corrected.** `list_capabilities` names `core_dashboard` as the
  provider of `create_dashboard_update_plan`. It has saved that way since
  2.4.2-beta.20; only the label was old.

## Known limitations

**Pending.** The release documentation (unit N1) states them.

## Uninstalling ha-mcp

**Pending.** Unit N1 writes the steps. Do not uninstall ha-mcp on the
strength of this document while this section is pending.

## Evidence

**Pending.** The Evidence tier runs once, on the final release head.

## Tool catalog

**Pending.** The final release pull request states the CI-observed catalog.

## Deploy

**Pending.** See the acceptance contract.

## Rollback

**Pending.** The final release pull request states the exact identity of the
rollback target and whether rolling back is safe.

**The supported way back is 2.4.2-beta.25 only** (owner decision D190b), and only
when all three are true:

- `governance.f3.downgrade_inventory` in the compact health says
  `status: drained`;
- its `native_addon_holds` is 0;
- no damaged or set-aside record exists.

Otherwise restore the whole add-on backup made before the update. Make that
backup before you update. If you need 2.4.2-beta.24, go to 2.4.2-beta.25 first.
[`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md), "Before a
downgrade", has the steps and what an older version does with a restart that was
planned here.
