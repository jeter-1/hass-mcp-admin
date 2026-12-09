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

## Decisions (Josh)

Josh answered these at the design review on 2026-12-09. The words are quoted
from the architect's record, `D57` to `D62` in
`~/handoffs/architect-outbox/release-2160-named-oks.md`; the outcomes are the
architect's record of them. Nothing here is built, and the build is release
2.17. Where an earlier section still says "pending" for an item answered
here, or names a separate tool, this section supersedes it. The named-OK
requirement for protected files (§4) is unchanged.

| ID | Question | Josh, verbatim | Outcome recorded |
| --- | --- | --- | --- |
| D57 (C1) | Additions beyond the baseline | "As recommended" | Baseline fields uncapped, plus the free additions: Z-Wave per-node `ready`, `highest_security_class`, `has_firmware_update_cc`; ZHA `neighbors`, `routes`, `active_coordinator` behind `detail=nodes`. Per-node Z-Wave statistics are **not** in 2.17 and are revisited after the live Z-Wave proof. |
| D58 (C2) | Tool shape | "Option" | Radio health is an **opt-in parameter on the existing `get_system_health`** (`include_radios=true`). The default output is unchanged, the public schema `system-health-v1` default shape is unchanged, and there is **no new tool**. This replaces the design's separate `get_radio_health` tool. The design builder updates the tool-shape section (docs only) before merge (section 4 below). |
| D59 | Tool sprawl | "Yes" | A 2.18 row is filed for a tool-sprawl review (not part of this design). |
| D60 (C3) | Zigbee2MQTT | "Gap" | Zigbee2MQTT stays a labelled gap (`not_supported`, never empty or healthy); no later read is planned now. |
| D61 (C4) | Live Z-Wave proof | "As planned" | The proof runs after Josh's Z-Wave install (after 2026-12-25): a read-only HA Admin block from the architect compares the native read with `ha-mcp`'s on the real network. The 2.17 `ha-mcp` uninstall **waits for it to pass** (D7 gate unchanged). |
| D62 (C5) | `home_id` | "Keep" | Z-Wave `home_id` stays in the radio health result (a baseline field); `ws_server_url` and secret-shaped values stay withheld. |

D58 and D59 were asked together; Josh's two answers were "Option" and "Yes"
in that order, as the architect records them.

**Architect ruling under D58, not Josh's words.** D58 fixes the opt-in
parameter, the unchanged default and the absence of a new tool. The architect
ruled that how the radio arguments and paging attach to `get_system_health`
falls within D58 and needs no further Josh decision. The ruling, as relayed:

1. The radio arguments (`radio`, `entry_id`, `detail`, `cursor`) are accepted
   only when `include_radios=true`. When `include_radios` is false or absent,
   any of them is refused with a closed reason and no read happens.
2. The radio output sits under its own key, for example `radios`, with its own
   schema id, `radio-health-v1`. The `system-health-v1` default shape and its
   values stay byte-for-byte unchanged when `include_radios` is absent.
3. The paging and cursor of section 4.2 apply only to the radios section. The
   platform sections are never paged.
4. Completeness and error classes are reported per radio inside the radios
   section.

## 0. Decisions

1. Additions beyond the no-loss baseline (§3, §5): **answered, D57**.
2. The tool shape (§4): **answered, D58**; `include_radios` on
   `get_system_health`, no new tool, no pointer field. The argument and paging
   details are the architect's ruling under D58 (Decisions (Josh), §4).
3. Zigbee2MQTT (§7): **answered, D60**, a labelled gap.
4. The live Z-Wave proof (§9): **answered, D61**, after 2026-12-25, gating the
   `ha-mcp` uninstall.
5. `home_id` in the result (§6): **answered, D62**, kept.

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
- `zwave_js/node_status` (`api.py:613-628`, per node, needs `device_id`) and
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
- If ZHA has no gateway object, `get_zha_gateway_proxy` raises
  `ValueError("No gateway object exists")` (`components/zha/helpers.py:1558-1559`,
  **verified**); the `zha/devices` handler does not catch it. Core then sends
  the client an error result with code `unknown_error` and message
  `Unknown error` (`websocket_api/decorators.py:27-28` passes the exception to
  `async_handle_exception`, `connection.py:366-396` maps an uncaught
  exception that is not `Unauthorized`, a schema error, `TimeoutError` or
  `HomeAssistantError` to that result). The client **never receives** the
  text `No gateway object exists`. The missing-gateway failure and any other
  uncaught exception on `zha/devices` are therefore **one** client-visible
  outcome, classified `gateway_unavailable` for a loaded entry (§4.3).
- Neighbour and route data are built inside **every** `zha/devices` reply, so
  `detail=summary` only shrinks Engineering's response, not the Core read.
- Zigbee today in this household is a **vendor hub, not Home Assistant ZHA**
  (D8). With no ZHA config entry the tool returns the classified
  `no_integration` result (§4.3) for the Zigbee radio, never "healthy" and
  never an empty list that reads as healthy.

### 3.3 Not covered: Zigbee2MQTT

ZHA is the only Zigbee path with a native WS read. Zigbee2MQTT devices appear
only as MQTT entities/devices; no equivalent health command exists in Core.
That is a **stated gap**, not covered today by `ha-mcp` either (§7).

## 4. Tool shape

**Decided (D58, "Option"):** radio health is an **opt-in parameter on the
existing `get_system_health`**, `include_radios` (boolean, default `false`).
The **default output is unchanged** and the public schema `system-health-v1`
default shape is unchanged. There is **no new tool**; the earlier proposal of a
separate `get_radio_health` tool, and the question of a pointer field, are
withdrawn.

Two health reads exist today and this design keeps them apart:

- `get_system_health` is the **native HAMCP-591 summary**: schema
  `system-health-v1` (`native_reads/contracts.py:315-316`), platform values for
  `homeassistant`, `hassio` and `cloud` (`tools/native_reads.py:348-356`). With
  `include_radios` omitted or `false` it carries **no** Z-Wave or ZHA section,
  exactly as today (byte-for-byte unchanged). With `include_radios=true` it
  adds the radio result of §4.1 under its own key, for example `radios`, with
  its own schema id `radio-health-v1`.
- `ha_get_system_health` is the **delegated ha-mcp** read whose projection
  holds the `zha_network` and `zwave_network` sections (§2). That is the
  baseline this design replaces. Its radio sections **remain** until
  `include_radios` is an admitted replacement; nothing is removed by this
  design alone. (An earlier draft cited a 61 KB system-health response and an
  evidence id for it; that claim is **withdrawn**, since this tree holds no
  such measurement.)

Because the radio read is opt-in, the capped delegated sections cannot grow
inside the default summary read: radio health keeps its own integration
states and paging (§4.2), and a caller that does not ask for it pays nothing
for it.

- Arguments `radio` (`zwave`, `zigbee`, or both by default), optional
  `entry_id`, optional continuation cursor, optional `detail` (`summary` |
  `nodes`; default `summary`, the baseline fields, §5). **Architect ruling
  under D58, not Josh's words:** they are accepted **only** when
  `include_radios=true`; when it is false or absent, any of them is refused
  with a closed reason and **no read happens**. The paging and cursor of §4.2
  apply only to the radios section, and the platform sections are never paged.
  Completeness and error classes are reported per radio inside the radios
  section (§4.1, §4.3).
- **Entry selection.** The entry list comes from `config_entries/get` (domain
  `zwave_js` or `zha`) before any radio command. The rules are evaluated
  **per requested radio**, on that radio's own list, in this order (the list
  includes ignored and disabled entries, because `config_entries/get` returns
  them):
  1. no entries: `no_integration`, **including when `entry_id` is set**;
  2. `entry_id` appears in this radio's list: that entry is selected;
  3. `entry_id` omitted, or it appears only on the other radio's list, and
     exactly one entry exists: that entry is selected;
  4. otherwise, with more than one entry: `ambiguous_entry` for **this radio
     only**, with this radio's entry ids and states, and **no** command
     dispatched for this radio;
  5. `entry_id` set but in **neither** requested radio's list: `entry_not_found`
     for each requested radio that has entries.

  One radio's `ambiguous_entry`, `no_integration` or `entry_not_found` never
  skips the other radio, whose command still runs when its own rules select an
  entry. So `radio=both` with a Z-Wave `entry_id` still reads the single ZHA
  entry, and returns Zigbee `no_integration` when there is none.
- Registration of the new WS commands in `search/core_contracts` /
  `clients/websocket.py` is a **protected** change (runtime registration and
  routing). The build needs Josh's named OK before touching them. **[JOSH]**.

### 4.1 Result

Per radio: `outcome` (exactly one code from the closed set in §4.3),
`source` (the command used), `read_at`, `complete` (boolean) and
`completeness` text. Each radio is reported beside the other: one radio's
classified non-success never hides the other radio's result.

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

A cursor is **bound** to the radio, the `entry_id`, the `detail` value and the
snapshot it was issued from (the read time or a hash of the page-ordering
data). A later page whose request differs in any of those is refused
(`cursor_mismatch`), never answered from a different snapshot.

### 4.3 Classified results

One **closed set**, one code per outcome:

| Code | Meaning |
| --- | --- |
| `ok` | read completed (`complete` says whether all pages were read) |
| `no_integration` | `config_entries/get` shows **no** entry for the domain (`zwave_js` or `zha`), whether or not `entry_id` is set |
| `ambiguous_entry` | this radio has more than one entry and no `entry_id` selects one of them (§4); no command dispatched for this radio, the other radio is still evaluated |
| `entry_not_found` | the given `entry_id` is in neither requested radio's list, and this radio has entries (§4), or Core answers `not_found` |
| `not_loaded` | the entry exists but its state is not `loaded` (setup retry, failed, disabled) |
| `controller_offline` | Z-Wave only: the entry is loaded but the driver is not ready, or `client.state` is `disconnected` |
| `gateway_unavailable` | ZHA only: the entry is loaded and `zha/devices` returns error `unknown_error` / `Unknown error`; Core collapses the missing-gateway `ValueError` and any other uncaught exception on that command into this one result (§3.2) |
| `partial_node_read` | some nodes are missing fields |
| `command_unavailable` | the WS command is not registered on this Core |
| `permission_denied` | the connection is not admin |
| `read_error` | the command failed with an error result not otherwise classified (for example a Z-Wave `network_status` handler exception, which is also `unknown_error` on that command) |
| `not_supported` | the radio path has no native read (Zigbee2MQTT, §7) |
| `cursor_mismatch` | a continuation cursor does not match the request (§4.2) |

The entry state is read from `config_entries/get` **before** the radio command
and decides `no_integration` and `not_loaded`; the radio error then never needs
message parsing.

**Z-Wave not-ready paths (Core 2026.12.0, `zwave_js/api.py:272-291`).**
`zwave_js/network_status` sends **no** `client.state` on these paths:

- unknown entry: error `not_found` -> `entry_not_found`;
- entry not `LOADED`: error `not_loaded` ("not loaded") -> `not_loaded`;
- entry `LOADED` but `client.driver is None`: error `not_loaded` ("driver not
  ready", `helpers.py:896-900` says the driver can be missing while the entry
  is loaded) -> `controller_offline`. Because both messages share the error
  code, the entry state read first (not the message text) separates them: a
  `not_loaded` error with a **loaded** entry is `controller_offline`;
- an exception inside the handler (for example from
  `controller.async_get_state()`) is not wrapped in `async_handle_failed_command`
  and arrives as an error result (`unknown_error`) -> `read_error`;
- a **success** payload whose `client.state` is `disconnected` ->
  `controller_offline`.

None is returned as an empty success, and none is `complete: true` with an
empty node list. Unknown or malformed fields become `null` with a warning,
never a default.

## 5. Baseline versus additions (decided, D57)

Josh chose "As recommended" (D57): the baseline fields uncapped plus the free
additions (the three Z-Wave per-node fields, and the ZHA `neighbors`, `routes`,
`active_coordinator` behind `detail=nodes`). Per-node statistics are not in
2.17. The table and the two options below are kept as the analysis.

| Item | In baseline? | Cost | Notes |
| --- | --- | --- | --- |
| Controller + node baseline fields, uncapped | yes | one call | the no-loss floor |
| ZHA device baseline fields, uncapped | yes | one call | |
| `ready`, `highest_security_class`, `has_firmware_update_cc` per node | no | free (same reply) | additive; extra fields only |
| ZHA `neighbors`, `routes`, `active_coordinator` | no | free (same reply) | additive; larger response, so behind `detail=nodes` |
| Z-Wave per-node statistics (`subscribe_node_statistics`) | no | one subscription per node | breaks "one call each"; **not in 2.17 (D57)**, revisited after the live Z-Wave proof; the fan-out below is the contract if it is revisited |
| `network_neighbors` | no | RF off, can wedge older controllers | **excluded** |

**Features-first**: the baseline plus the free additions, and per-node
statistics behind an explicit argument with a bounded fan-out. **Cautious**:
exactly the baseline fields, uncapped. The free additions cost nothing but
response size; the statistics fan-out is the only real design cost
(per-node `device_id` lookup in the device registry and a bounded set of
subscriptions). Josh decides whether any addition ships.

**Statistics fan-out contract (only if Josh chooses it).** The pattern in
`clients/websocket.py` `read_system_health` is **not** reusable per node: it is
one command on one connection with no unsubscribe, and it closes the
connection on every exit (`websocket.py:291-296`), which would close the shared
Core connection. `zwave_js/subscribe_node_statistics` (`api.py:2966-3019`)
answers with an empty command result and then the current statistics as an
event. The fan-out therefore: resolves each node's `device_id`; subscribes;
takes the **first** statistics event; **unsubscribes**; runs at most a stated
number of nodes concurrently; and unsubscribes on success, on timeout and on
error. The shared connection is never closed by a node read. The default
`detail=summary` does not subscribe at all.

## 6. Privilege and exposure

All WS commands are `require_admin` (`zwave_js/network_status`, `zha/devices`,
`subscribe_node_statistics`) except `config_entries/get`. Engineering's
connection is the Supervisor admin user, so no privilege change is needed
(**verified** for the command decorators; the user's admin status is
**inferred** from Engineering's existing admin WS reads). All commands are
**read-only**; none writes, restarts or rebuilds routes. The result **withholds**
`ws_server_url` and any secret-shaped value, and withholds `home_id` unless
the owner chooses to keep it (it is a baseline field today; its removal would
be a loss). Decided (D62, "Keep"): `home_id` stays in the radio health result;
`ws_server_url` and secret-shaped values stay withheld.

## 7. Zigbee2MQTT gap

Stated, not designed. Options: leave it a labelled gap (the Zigbee radio
reports `not_supported`, §4.3), or a **later** read built on MQTT entities of the bridge
device. The household has no Zigbee2MQTT today, so this is not a loss against
`ha-mcp`. Decided (D60, "Gap"): it stays a labelled gap, `not_supported`,
never empty or healthy, and no later read is planned now.

## 8. Tests and mutants (class tests first)

1. More than 50 nodes and more than 50 ZHA devices are all returned (or
   paged with `complete: false`); a mutant restoring the cap must fail.
2. `total_count` equals the true count on every page.
3. One fixture per code in §4.3, each with **one** expected code; a mutant
   mapping `no_integration` or `not_loaded` to an empty success must fail.
3a. Z-Wave not-ready paths with synthetic websocket errors: `not_found`,
   `not_loaded` with an unloaded entry, `not_loaded` ("driver not ready") with
   a loaded entry, an exception from the status call, and a success payload
   with `client.state` `disconnected`. Each is a classified non-success and
   none is `complete: true` with an empty node list.
3b. A loaded ZHA entry with a synthetic `zha/devices` error `unknown_error` /
   `Unknown error` is `gateway_unavailable`; a synthetic `zwave_js/network_status`
   handler exception is `read_error`. Neither fixture expects the text
   `No gateway object exists`, and neither is `complete: true` with an empty
   list.
4. No ZHA config entry returns `no_integration` for the Zigbee radio, never
   healthy, **also when `entry_id` is set** (`radio=both`, a Z-Wave `entry_id`,
   no ZHA entry: Zigbee `no_integration`, Z-Wave still read); a Z-Wave failure
   fixture still returns the Zigbee result beside it.
4a. Two `zwave_js` (or two `zha`) entries and no `entry_id` return
   `ambiguous_entry` for **that radio only**, with its entry ids and states, and
   dispatch **no** command for it; a mutant that picks the first entry must
   fail. With `radio=both`, two Z-Wave entries, one ZHA entry and no `entry_id`,
   Z-Wave is `ambiguous_entry` and `zha/devices` is still called. With that
   Z-Wave `entry_id` set, the single ZHA entry is still read.
4b. A cursor issued for another radio, entry, `detail` or snapshot is refused
   with `cursor_mismatch`.
4c. `radio`, `entry_id`, `detail` or a cursor sent without `include_radios=true`
   is refused with a closed reason and no radio command is dispatched; the
   default `get_system_health` output is byte-for-byte unchanged when
   `include_radios` is absent; the `radios` key carries its own schema id
   `radio-health-v1`; the platform sections are never paged.
5. Unknown node status is `unknown`, not defaulted; a mutant defaulting to
   `alive` must fail.
6. `ws_server_url` is never returned; a mutant including it must fail.
7. Baseline fields keep their names and types (class test against the
   `_APP`-style allowlist the old projection used).
8. `network_neighbors` is not reachable from the tool (negative
   reachability).
9. The new WS commands are the only ones added to the allowlist; a mutant
   adding a write command must fail.
10. The fan-out (if shipped) is bounded, takes the first event, and
    unsubscribes on the success path, on timeout and on error; it never
    closes the shared connection.

## 9. Proof and fixtures

- **Zigbee**: synthetic fixtures only (D8), since Josh has no ZHA.
- **Z-Wave**: a **live read-only proof on Josh's real Z-Wave network** after it
  exists (no earlier than 2026-12-25; D7 gate before `ha-mcp` is uninstalled),
  run by a session Josh authorizes. Decided (D61, "As planned"): it runs after
  Josh's Z-Wave install, as a read-only HA Admin block from the architect that
  compares the native read with `ha-mcp`'s on the real network, and the 2.17
  `ha-mcp` uninstall waits for it to pass. Nothing in this design is
  live-proven.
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
- The zwave-js-server node status enum (`zwave-js-server-python==0.75.0`, the
  Core manifest pin; not present in the scratch tree, library not read).
- Whether `client.version` is empty when the client is disconnected
  (`api.py:529` asserts it before `client.state` is sent).
- Whether the "driver not ready" and "not loaded" paths are distinguishable by
  anything but the entry state (they share the error code).
- Whether `zwave_js/network_status` needs the Z-Wave JS add-on running or only
  the integration (a stopped add-on is expected to yield `controller_offline`
  or `not_loaded` depending on entry state; **inferred**).
- Whether Engineering's WS user is admin in production (inferred from
  existing admin reads).
- The per-node statistics fan-out cost on a large network.
- No test was run; this is a design document.

## 11. Notes for the release docs

- Radio health is an opt-in `include_radios` parameter on `get_system_health`
  (no new tool; default output and `system-health-v1` default shape
  unchanged); the 50-item caps are removed. The delegated
  `ha_get_system_health` radio sections stay until the new path is admitted as
  their replacement.
- Zigbee2MQTT is not covered, as before. A household without ZHA gets a
  classified `no_integration` result for the Zigbee radio.
- Live Z-Wave proof is pending the network's existence.
