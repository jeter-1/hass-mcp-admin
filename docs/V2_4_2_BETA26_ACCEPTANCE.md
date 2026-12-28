# Engineering 2.4.2-beta.26 acceptance

**Status: in progress.** This contract covers the 2.21.0 build, released as
2.4.2-beta.26. It follows 2.4.2-beta.25 (the 2.20.0 build, HAMCP-866,
#821). Its content lands through item pull requests into the
`release/2.21.0` integration branch. The final release pull request
completes every section marked **pending** before it is offered for review.

See also the release notes:
[`V2_4_2_BETA26_RELEASE_NOTES.md`](V2_4_2_BETA26_RELEASE_NOTES.md).

**Release target.** `2.4.2-beta.26`, following 2.4.2-beta.25. The owner
approved this version with the plan that starts the 2.21.0 build: decision
D171b (Josh, 2026-12-25, "Yes, approved"), recorded in the owner decision
record kept outside this repository. The change to `config.yaml` and
`version.py` is a protected-file edit, limited to the version line, and D171b
covers it. "2.21.0" names the build, not the version string.

**Why the version is materialized now.** `main` carries 2.4.2-beta.25
(#821), and CI validates every pull request against `origin/main`, whatever
its base (`scripts/validate_addon_metadata.py`, `.github/workflows/ci.yml`):
a pull request that changes any file under `hass_mcp_engineering_beta/` other
than its `AGENTS.md` must carry a version newer than `main`. So 2.4.2-beta.26
is materialized once on `release/2.21.0`, created from `main` at a1ccce95,
and item pull requests carry no version change of their own. The version is
materialized in all three version authorities (`config.yaml`, `version.py`
and `scripts/validate_addon_metadata.py`), with no staged declaration left.

The contract has four stages:
1. source and offline acceptance;
2. release CI;
3. publication;
4. installed read-only acceptance, then the separately approved live steps.

It authorizes none of the later stages.

## Items

Each item is reviewed in its own pull request into `release/2.21.0`, or in a
merge train where the owner approved one (T1, T2, K1 and N1; D171b). An item
that has not landed is not part of this release, and this contract makes no
claim about its behavior. Each unit edits only the protected files its stated
purpose needs, after its file list has been checked (D171b).

| Unit | Item | Scope | State |
| --- | --- | --- | --- |
| D0 | HAMCP-896 | Version declaration 2.4.2-beta.26 | in review |
| K1 | Core binding | A newer Core release, only if one is out | not needed so far |
| A1 | HAMCP-860 (part), HAMCP-858, HAMCP-460 | Native add-on list and stats | landed (#824) |
| A2 | HAMCP-860 (part), HAMCP-857 (part), HAMCP-250, HAMCP-151, HAMCP-436 (part), HAMCP-900 | Native add-on restart and self restart | landed (#829) |
| H1 | HAMCP-731, HAMCP-675, HAMCP-897 (part) | Stop contacting ha-mcp | landed (#832) |
| H2 | HAMCP-652 (part), HAMCP-877 | Delete the read gateway and readmission | in review |
| H3 | HAMCP-652 (part), HAMCP-898, HAMCP-897 (rest), HAMCP-826, HAMCP-559, HAMCP-470 | Delete the ha-mcp transport and its providers | in review |
| H4 | HAMCP-652 (rest), HAMCP-465, HAMCP-467, HAMCP-468 | Delete the ha-mcp policy, registry, options and CI lanes | planned; not landed |
| F1 | HAMCP-879, HAMCP-777, HAMCP-829, HAMCP-830, HAMCP-833 | One damaged task record or plan | planned; not landed |
| F2 | HAMCP-878, HAMCP-880, HAMCP-892 | Locks that cannot be cleared | planned; not landed |
| F3 | HAMCP-882, HAMCP-883 | Crash and missing-record outcomes | planned; not landed |
| F4 | HAMCP-881, HAMCP-886, HAMCP-888, HAMCP-889 | Older reconciler and leftover steps | planned; not landed |
| S1 | HAMCP-779, HAMCP-761, HAMCP-859 | Shared sanitizer | planned; not landed |
| T1 | HAMCP-872, HAMCP-876, HAMCP-885, HAMCP-558, HAMCP-893, HAMCP-894 | Small read fixes | planned; not landed |
| T2 | HAMCP-873, HAMCP-884 (with HAMCP-870's open part), HAMCP-891 | Small checks | planned; not landed |
| N1 | HAMCP-901 | Release documentation | planned; not landed |

## 1. Source and offline acceptance

**Pending.** The final release pull request binds each landed item's
owner decision and scope, its pull request, reviewed head and review record,
its offline evidence (success and refusal paths and negative reachability),
and its security section. It also binds `2.4.2-beta.26` materialized with
exact document resolution, the final head SHA, its `validate` run and the
single Evidence tier log. The Evidence tier runs once, on the final release
head.

## 2. Release CI

The exact materialized final head's `validate` check passes, including the
release transition. **Pending.**

## 3. Publication

Publication happens only through Josh's Ready action and the repository's
head-bound workflow. **Pending.**

## 4. Installed acceptance (separately authorized, after deploy)

This stage runs only after Josh separately authorizes deploying this
release. It starts with reads. Each live step (an add-on restart, a reload,
a Core restart, stopping or uninstalling ha-mcp) needs Josh's own approval,
one at a time. **Pending.** Unit N1 names each read and each live step.

For the native add-on restart (unit A2) they include:

- **Read.** `get_server_health` with `detail="compact"`:
  `governance.f3.downgrade_inventory` has `native_addon_holds`, and it is 0.
- **Live step, own approval.** Restart one add-on that nothing depends on. The
  plan names `direct_supervisor_addon_lifecycle`; the add-on's own log shows one
  restart; the task ends as verified.
- **Live step, own approval.** Restart Engineering itself. The task is verified
  after the start, with a new process identity.
- **After each step** the inventory is `drained` and `native_addon_holds` is 0.

For the end of ha-mcp calls (unit H1) they include:

- **Read.** The client's tool list has no `ha_get_blueprint` and no
  `ha_get_system_health`; `get_blueprint` and `get_system_health` answer.
- **Read.** `get_server_health`: `upstream_dashboard`, `upstream_read_gateway`
  and `delegated_tools` are each `{"status": "retired"}`.
- **Read.** `ha_search` for an automation, a script and a scene answers, and
  its reply names no ha-mcp provider.

For the deleted read path (unit H2) they include:

- **Read.** The add-on log since the start has no `retired_option_ignored` line,
  or exactly one if `ha_mcp_release_registry_enabled` is still on.
- **Read.** `entity_dependency_analysis` for an entity used in a script and in a
  YAML package answers, and no source names `upstream_read_gateway`.

## Rollback

**Pending.** The final release pull request states the exact identity of the
rollback target and whether rolling back is safe.

The supported way back is 2.4.2-beta.25 only (owner decision D190b). Before it,
`governance.f3.downgrade_inventory` must show `status: drained` and
`native_addon_holds` 0, and no damaged or set-aside record may exist. The order
of work: approve and apply nothing new, release what can be released, then stop
the add-on. Otherwise the way back is the whole add-on backup made before the
update. Whoever needs 2.4.2-beta.24 goes to 2.4.2-beta.25 first. The steps are in
[`OBSERVABILITY.md`](../hass_mcp_engineering_beta/OBSERVABILITY.md), "Before a
downgrade". They are checked before this release is offered to the owner.
