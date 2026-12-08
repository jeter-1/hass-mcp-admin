# HAMCP-651 Z-Wave and Zigbee radio health — design

Status: **design for Josh's review. Nothing here is built, enabled or
authorized.** This document does not authorize a protected-file change, a
deployment, live Home Assistant access or a release. The build is release 2.17.

Base: `origin/release/2.16.0` `acb43b4f9040f4cc05e4423300d66733d8037851`.

Authority verified for this design: Home Assistant Core `2026.12.0`, commit
`7574142344f54a1d052918c7ecb7c5172f2a7dcb` (exact-version source). The
production Core version is **unknown** (no live access). The build discovers
capabilities at run time and pins no exact version.

Labels: **verified** (read in the named source), **inferred**, **unknown**.

## 0. Decisions pending (**[JOSH]**)

1. Whether the build adds anything beyond the no-loss baseline (§3):
   per-node Z-Wave statistics and Zigbee neighbour data (§5).
2. The tool name and shape (§4).
3. Whether Zigbee2MQTT stays a labelled gap or gets a later read (§7).
4. The live Z-Wave proof run (§9): who runs it and when.

## 1. Goal (D2, D7, D8)

Remove `ha-mcp` with **nothing lost**. Josh said of radio health "I don't want
to lose that" (D7). Engineering today returns Z-Wave and ZHA health only as
sections of the delegated `ha_get_system_health`, capped at 50 items each. The
native replacement returns **at least those fields, with no cap that hides
data**, classified errors and a stated completeness.

## 2. No-loss baseline (verified at `acb43b4f`)

`providers/upstream_platform_reads.py`:

- **ZHA** device fields (:450-453): `ieee`, `name`, `manufacturer`, `model`,
  `lqi`, `rssi`, `available`. Cap `zha_devices` 50 (:153), with `count`,
  `total_count`, `truncated`.
- **Z-Wave controller** fields (:454-460): `home_id`, `type`, `own_node_id`,
  `is_primary`, `is_suc`, `sdk_version`, `firmware_version`, `status`,
  `inclusion_state`, `rf_region`, `is_rebuilding_routes`,
  `supports_long_range`.
- **Z-Wave node** fields (:461-464): `node_id`, `status`, `is_routing`,
  `is_secure`, `zwave_plus_version`, `is_controller_node`. Cap `zwave_nodes`
  50 (:153), with the same count fields.
- `zha_network_full` is excluded (:71).
- **No Zigbee2MQTT coverage** exists today. This is a gap that stays a gap
  unless Josh chooses otherwise (§7).
- `ha-mcp`'s own calls (architect's internals review, not re-checked here):
  Z-Wave = `config_entries/get` then `zwave_js/network_status`; ZHA =
  `zha/devices`; no Z-Wave node statistics.

Note: `home_id` is a host-identifying value. It stays in the **live** result
(Josh's own tool) as today but never appears in a committed fixture (§9).

## 3. Sources (verified at Core 2026.12.0)

### 3.1 Z-Wave

- `zwave_js/network_status` (`components/zwave_js/api.py:497-565`): `require_admin`.
  It needs `entry_id` **or** `device_id`; otherwise `ERR_INVALID_FORMAT`.
  So a prior `config_entries/get` (domain `zwave_js`, `config_entries/get` at
  `components/config/config_entries.py:674-690`, not marked admin-only) is
  required to find the entry.
- Response: `client` {`ws_server_url`, `state`, `driver_version`,
  `server_version`, `server_logging_enabled`} and `controller` {`home_id`,
  `sdk_version`, `type`, `own_node_id`, `is_primary`,
  `is_using_home_id_from_other_network`, `is_sis_present`, `was_real_primary`,
  `is_suc`, `node_type`, `firmware_version`, `manufacturer_id`, `product_id`,
  `product_type`, `supported_function_types`, `suc_node_id`, `supports_timers`,
  `supports_long_range`, `is_rebuilding_routes`, `inclusion_state`,
  `rf_region`, `status`, `nodes`}.
- `controller.nodes[]` come from `node_status()` (`api.py:400-415`): `node_id`,
  `is_routing`, `status`, `is_secure`, `ready`, `zwave_plus_version`,
  `highest_security_class`, `is_controller_node`, `has_firmware_update_cc`.
  **All nodes** are in one reply; there is **no server-side cap**, so the 50
  cap is purely an Engineering projection choice.
- `ws_server_url` is host-identifying and `home_id` is network-identifying: both
  must be withheld from public fixtures and from any redacted/shared copy. In
  the live result `ws_server_url` is **not returned** (not in the baseline, and
  not needed for health; see §6).
- The node `status` value is a small integer from the zwave-js-server library
  (0..4; `unknown`, `asleep`, `awake`, `dead`, `alive`). That mapping was **not
  read here** (the library is not in Core). The design **returns the numeric
  value and a name only when it is in the known set, and `unknown` otherwise**;
  it never defaults a value. **Inferred** until the library is read.
- `zwave_js/node_status` (`api.py:610-625`, per node, needs `device_id`) and
  `zwave_js/subscribe_node_statistics` (`api.py:2966-3016`, `require_admin`,
  per `device_id`, emits current statistics first) exist for per-node detail.
  They are per-node, so they break "one call each" (§5).
- `zwave_js/network_neighbors` reads the controller's routing table with the RF
  radio off and "can wedge older controllers". **Excluded**, with this
  disclosure.

### 3.2 Zigbee (ZHA)

- `zha/devices` (`components/zha/websocket_api.py:225-236`): `require_admin`,
  **no arguments**, **no cap**, returns `device.zha_device_info` for every
  device. That structure already includes per-device `neighbors` (`device_type`,
  `rx_on_when_idle`, `relationship`, `extended_pan_id`, `ieee`, `nwk`,
  `permit_joining`, `depth`, `lqi`), `routes`, `entities` and
  `active_coordinator`. So neighbour and route data cost **no extra call**.
- If ZHA is not loaded, `get_zha_gateway_proxy` raises
  `ValueError("No gateway object exists")` (**verified** in that module), so the
  failure must be classified, not surfaced as an unhandled error.
- Zigbee today in this household is a **vendor hub, not Home Assistant ZHA**
  (D8). The tool must return a classified `no_zigbee_integration` result for it,
  never "healthy" and never an empty list that reads as healthy.

### 3.3 Not covered: Zigbee2MQTT

ZHA is the only Zigbee path with a native WS read. Zigbee2MQTT devices appear
only as MQTT entities/devices; no equivalent health command exists in Core.
That is a **stated gap**, not covered today by `ha-mcp` either (§7).

## 4. Tool shape

A **separate read tool** `get_radio_health` (name proposed; **[JOSH]**), linked
from `get_system_health`. Reasons: the system-health read is already large
(HA Admin flagged a 61 KB response, E064), `get_system_health` is Builder B's
(HAMCP-645) and not changed by this design except to add a pointer
(`radio_health: "see get_radio_health"`), and radio health has its own
integration states and paging.

- Arguments: `radio` (`zwave`, `zigbee`, or both by default), optional
  `entry_id`, optional continuation cursor, optional `detail`
  (`summary` | `nodes`).
- Registration of the new WS commands in `search/core_contracts` /
  `clients/websocket.py` is a **protected** change (runtime registration and
  routing). The build needs Josh's named OK before touching them. **[JOSH]**.

### 4.1 Result

Per radio: `integration_state` (`not_configured` | `not_loaded` |
`loaded`), `source` (the command used), `read_at`, `complete` (boolean) and
`completeness` text.

- **Z-Wave**: `controller` with the baseline fields (same names) and the
  additions in §5; `nodes[]` with the baseline fields; `total_count` is the true
  node count; `count` is the number returned.
- **Zigbee**: `devices[]` with the baseline fields; `total_count`; `count`.

### 4.2 Bound, paging and truncation

No silent cap. If the reply exceeds a stated byte budget for one response, the
tool pages: `next_cursor`, `truncated: true`, `complete: false`, and
`total_count` always the true count. The default page is large enough for any
household-scale network without paging; the budget exists only to bound output
(AGENTS.md "bounded output"). A mutant that drops `next_cursor` or reports
`complete: true` on a partial page must fail.

### 4.3 Classified results

`not_configured` (no config entry for the domain), `not_loaded` (entry exists
but is not loaded: setup retry, failed, disabled), `controller_offline`
(Z-Wave JS server unreachable: `client.state` not connected),
`gateway_unavailable` (ZHA not loaded or coordinator not ready),
`partial_node_read` (some nodes missing fields), `command_unavailable` (the WS
command is not registered on this Core), `permission_denied`. None is returned
as an empty success. Unknown or malformed fields become `null` with a warning,
never a default.

## 5. Baseline versus additions (**[JOSH]**)

| Item | In baseline? | Cost | Notes |
| --- | --- | --- | --- |
| Controller + node baseline fields, uncapped | yes | one call | the no-loss floor |
| ZHA device baseline fields, uncapped | yes | one call | |
| `ready`, `highest_security_class`, `has_firmware_update_cc` per node | no | free (same reply) | additive; extra fields only |
| ZHA `neighbors`, `routes`, `active_coordinator` | no | free (same reply) | additive; larger response, so behind `detail=nodes` |
| Z-Wave per-node statistics (`subscribe_node_statistics`) | no | one subscription per node | breaks "one call each"; needs a bounded fan-out like `read_system_health`'s subscription pattern |
| `network_neighbors` | no | RF off, can wedge older controllers | **excluded** |

**Features-first**: the baseline plus the free additions, and per-node
statistics behind an explicit argument with a bounded fan-out. **Cautious**:
exactly the baseline fields, uncapped. The free additions cost nothing but
response size; the statistics fan-out is the only real design cost
(per-node `device_id` lookup in the device registry and a bounded set of
subscriptions). Josh decides whether any addition ships.

## 6. Privilege and exposure

All WS commands are `require_admin` (`zwave_js/network_status`, `zha/devices`,
`subscribe_node_statistics`) except `config_entries/get`. Engineering's
connection is the Supervisor admin user, so no privilege change is needed
(**verified** for the command decorators; the user's admin status is
**inferred** from Engineering's existing admin WS reads). All commands are
**read-only**; none writes, restarts or rebuilds routes. The result **withholds**
`ws_server_url` and any secret-shaped value, and withholds `home_id` unless
the owner chooses to keep it (it is a baseline field today; its removal would
be a loss, so it stays in the live result, **[JOSH]** if that should change).

## 7. Zigbee2MQTT gap

Stated, not designed. Options: leave it a labelled gap (`zigbee2mqtt:
not_supported`), or a **later** read built on MQTT entities of the bridge
device. The household has no Zigbee2MQTT today, so this is not a loss against
`ha-mcp`. **[JOSH]** if wanted.

## 8. Tests and mutants (class tests first)

1. More than 50 nodes and more than 50 ZHA devices are all returned (or
   paged with `complete: false`); a mutant restoring the cap must fail.
2. `total_count` equals the true count on every page.
3. Each classified state (§4.3) returns its own result; a mutant mapping
   `not_configured` or `not_loaded` to an empty success must fail.
4. No ZHA config entry returns `no_zigbee_integration`, never healthy.
5. Unknown node status is `unknown`, not defaulted; a mutant defaulting to
   `alive` must fail.
6. `ws_server_url` is never returned; a mutant including it must fail.
7. Baseline fields keep their names and types (class test against the
   `_APP`-style allowlist the old projection used).
8. `network_neighbors` is not reachable from the tool (negative
   reachability).
9. The new WS commands are the only ones added to the allowlist; a mutant
   adding a write command must fail.
10. The fan-out (if shipped) is bounded and cancels on timeout.

## 9. Proof and fixtures

- **Zigbee**: synthetic fixtures only (D8), since Josh has no ZHA.
- **Z-Wave**: a **live read-only proof on Josh's real Z-Wave network** after it
  exists (no earlier than 2026-12-25; D7 gate before `ha-mcp` is uninstalled),
  run by a session Josh authorizes. Nothing in this design is live-proven.
- **Fixtures** (synthetic; no house identifiers, no real `home_id`, `ieee`,
  `ws_server_url`): no integration; integration not loaded; loaded and empty;
  loaded with more than 50 nodes; a dead node; a sleeping node; controller not
  ready; controller offline; malformed field; oversize reply.
- Captured-shape fixtures are acceptable only if generated by the real command
  at the pinned Core version and sanitized **before** any hash is computed
  (AGENTS.md "Persisted Compatibility Fixtures").

## 10. What was not checked

- No live Home Assistant. The production Core version is unknown. Core
  `2026.12.0` is the only release read.
- The zwave-js-server node status enum (library, not read).
- Whether `zwave_js/network_status` needs the Z-Wave JS add-on running or only
  the integration (a stopped add-on is expected to yield `controller_offline`;
  **inferred**).
- Whether Engineering's WS user is admin in production (inferred from
  existing admin reads).
- The per-node statistics fan-out cost on a large network.
- No test was run; this is a design document.

## 11. Notes for the release docs

- Radio health moves from a section of the system-health read to its own tool;
  the 50-item caps are removed.
- Zigbee2MQTT is not covered, as before. A household without ZHA gets a
  classified "no Zigbee integration" result.
- Live Z-Wave proof is pending the network's existence.
