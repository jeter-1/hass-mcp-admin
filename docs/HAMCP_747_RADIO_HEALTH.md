# HAMCP-747: radio health in `get_system_health` (2.18, units A1: Thread, A2: Matter and A3: Z-Wave and Zigbee)

Release 2.18.0, Builder A, units A1 (Thread), A2 (Matter) and A3 (Z-Wave and
Zigbee, HAMCP-675 with HAMCP-677 (e) and (f)). HAMCP-333 (the delegated
twin's `error_class`) is folded in.

## Shape

`get_system_health` keeps its reply. With `include_radios=true` it adds a
`radios` section; `radio="thread"` names the one radio this unit reads and is
refused without `include_radios=true`. No tool is added (218 tools).

```text
radios: schema "radio-health-v1", requested ["thread"],
        outcome ok | partial | radios_admin_required,
        thread: outcome, source "core_websocket",
                identifier_policy "opaque_per_response_v1", read_at, complete,
                completeness [...], withheld_text_count,
                datasets, otbr, border_routers, upstream_activity [...]
```

Each part is `{"status": "ok", ...}` or `{"status": <closed status>}` with
nothing else: `admin_required`, `integration_not_loaded`, `read_error`,
`malformed_upstream_response`, `upstream_response_too_large`. One part's
failure never hides another part or the platform values.

- `datasets` (`thread/list_datasets`): dataset id, extended PAN id, PAN id,
  channel, preferred, created, network name, source, and references to the
  preferred border agent and extended address. Never the TLVs or a network
  key; a credential-shaped key refuses the part.
- `otbr` (`otbr/info`): extended address and border agent references,
  channel, extended PAN id. `active_dataset_tlvs` and `url` are dropped in
  `core_reads` before the reply is projected.
- `border_routers` (`thread/discover_routers`): references, brand, vendor,
  model, Thread version, network name, extended PAN id, `unconfigured` and
  `otbr_entry`. Never the mDNS instance name, addresses or server name.
  `window` (`seconds` 4.0, `quiet_seconds` 1.5, `end` quiet, window or cap),
  `coverage` `routers_seen_in_window`, `discovery` `mdns_browse`.

Extended addresses and border agent ids become `x<k>` and `b<k>`, numbered in
first-use order for this response only, the same in every part. Kept text that
contains one, or a 32-hex-digit run, is withheld (`null`, counted in
`withheld_text_count`, `text_withheld`).

Outcomes: a non-admin caller gets `radios_admin_required` and the rest of the
reply (partial reason `radios_admin_required`). Only `otbr/info` reporting
the OTBR integration missing is not a failure: a house whose border routers
are not OpenThread. Any other failed part is `partial`; all parts failed is
`read_error`. When the reply is over its budget, border routers are cut from
the end first (`radios_truncated`, the radio becomes partial); a reply still
over budget without routers refuses as before.

Without `include_radios`, nothing radio is read and `withheld_sections` names
the matter, thread, zha and zwave_js sections with reason
`opt_in_include_radios`.

## Reads and transport

Three rows in `search/core_contracts.py`, each `websocket` and
`core.basic_websocket_read`, inside `get_system_health`'s existing lease
(`ha_core_readmission/routes.py` unchanged). All three commands are
`require_admin` in Core 2026.12.2. Core error codes `unknown_command` and
`not_loaded` map to `integration_not_loaded`; `otbr_info_failed` to
`provider_failure` (`read_error`); error text is never read.

`thread/discover_routers` is a subscription. `clients/websocket.py`
`read_thread_routers` opens its own connection, sends exactly one command and
always closes the connection (Core then stops the browse). Events may arrive
before the result. The window is 4 s; once the result and one router have
been seen, 1.5 s without a new router ends it. 64 distinct routers, 256
frames, 64 KiB per frame or 1 MiB in all ends it as `cap` (truncated), or as
malformed before the result. No result in the window is a timeout.

## Load

No store is read and no whole-registry or whole-state result is fetched.
Every reply Core sends is bounded before projection: at most 256 datasets
(16 returned), 16 OTBR entries and 64 routers; the router stream is bounded
in frames, bytes and time. The added work is linear in those caps and small;
nothing scales with the number of plans, tasks, entities or devices.

- House-scale fixture (~450 plans, ~350 tasks): unchanged by this unit. The
  radio reads do not touch plans, tasks or any store; they cost three
  websocket round trips and at most 4 s of waiting for the router window,
  which is an `await`, not event-loop work.
- A large house: the same bounds apply. A network with more than 64 border
  routers or a flood of frames ends the window early as `cap`; the reply is
  then partial, not slower.

`get_system_health` without `include_radios` sends what it sent before
(only `system_health/info`).

## Matter (unit A2)

`radio="matter"` (or `include_radios=true` alone, which reads both radios)
adds a `matter` radio. `detail="nodes"` (only with `radio="matter"`) adds a
page of node rows; `cursor` continues it. Without `include_radios`, `radio`,
`detail` and `cursor` are refused, as is a `cursor` without
`detail="nodes"`. No tool is added.

```text
matter: outcome, source "core_websocket", identifier_policy "opaque_per_response_v1",
        read_at, complete, completeness [...],
        withheld_text_count, upstream_activity [...],
        topology: status, graph_assembled_at, observation_age, coverage,
                  connection_semantics,
                  nodes {total, summarized, by_kind, by_role, by_network_type,
                         availability, identity},
                  links {total, summarized, unresolved, by_network, by_strength},
                  partitions {basis "derived_from_links",
                              method "connected_thread_links",
                              caveat "not_thread_partition_ids",
                              items [{ref, nodes, border_routers, ext_pan_ids}],
                              total, truncated},
                  nodes (detail="nodes" only): {items, next_cursor, ...}
```

- The topology is projected with the HAMCP-231 allowlist
  (`thread_matter_topology.project_topology`, imported and unchanged): at most
  200 nodes and 800 links are summarised. Counts are capped at 16 keys a
  field, the rest under `_other`.
- Partitions (ruling E5) are connected groups of Thread nodes over the
  reported Thread links. A link between two extended PAN ids does not join
  them. They are numbered per response, at most 32, largest first, with at
  most 4 extended PAN ids each. They are derived, never a Thread partition id.
- `detail="nodes"` (ruling E4): 16 nodes a page, in projection order. Each
  row is the projected node without its Thread network name
  (`network_name` and `network_name_withheld` are omitted), its partition
  reference, up to 8 links (peer, network, strength, both directions,
  route-table flag, path cost) and one `matter/node_diagnostics` read:
  network and node type, availability, the active fabric index and up to 8
  fabrics (index, vendor id, vendor name, label). `fabric_id`,
  `ip_addresses`, `mac_address` and `network_name` are read but never
  returned. Their raw values, a Thread node's addresses included, are
  observed before projection (`core_reads.matter_diagnostics_identifiers`),
  so kept text carrying one is withheld. Values shorter than 4 characters
  after normalization are not screened (the HAMCP-231 rule). A node without a Home Assistant device is `no_ha_device`; one
  not reached before the deadline is `not_read_deadline`. The page cursor is
  bound to the set of projected node ids: a changed set or order makes it
  stale; a changed link does not. Rows that do not fit the reply budget are
  cut whole and come on the next page.
- Outcomes: `schema_below_13` (Matter Server below schema 13) and
  `integration_not_loaded` are not faults, so the radios outcome stays `ok`.
  A non-admin caller gets `admin_required`. Any other failure is `read_error`,
  with the part status naming it (`malformed_upstream_response`,
  `upstream_response_too_large`). Capped nodes, links or partitions, a failed
  diagnostics row or the deadline make the radio `partial`;
  `links_unresolved` alone does not.
- No watch (ruling E3): the read sends `refresh` false, so it returns Matter
  Server's cached graph. `graph_assembled_at` is the graph's collection
  time; `observation_age` is `unknown`, as the unchanged HAMCP-231
  projection sets it.

### Reads and transport (A2)

Two rows in `search/core_contracts.py`, `websocket` and
`core.basic_websocket_read`, inside the existing lease: `matter_topology`
(`matter/network_topology`, admin only in Core 2026.12.2) and the existing
`matter_node_diagnostics` (not admin only), which only `detail="nodes"` sends.
`unknown_command` maps to `integration_not_loaded` and `not_supported` to
`schema_below_13`; error text is never read.

A large house's graph passes the shared client's 1 MiB read cap, so
`clients/websocket.py` `read_matter_topology` opens its own connection, sends
one command (no retry), caps the result frame at 8 MiB
(`upstream_response_too_large`), waits at most 30 s, and parses the frame with
the strict JSON hooks (no duplicate keys, NaN or infinity) in a worker thread.
Authority is checked before the connection and after auth.

### Load (A2)

- The frame is parsed and projected in worker threads, not on the event loop.
  The HAMCP-231 projection caps upstream at 4096 nodes and 16384 links before
  it keeps 200 nodes.
- Diagnostics are read one node at a time, at most 16 a page, and stop 20 s
  after the topology read began. The worst case is 20 s plus one command
  timeout.
- House-scale fixture (~450 plans, ~350 tasks): unchanged. No store, plan or
  task is read.
- A large house: the graph is bounded by the 8 MiB frame and the projection
  caps; a bigger graph refuses as `upstream_response_too_large` or is summarised
  as `nodes_capped`. It is never slower than the caps allow.

## Z-Wave and Zigbee (unit A3, HAMCP-675 and HAMCP-677)

`radio="zwave"` or `radio="zigbee"` (or `include_radios=true` alone, which
reads all four radios) adds a `zwave` or `zigbee` radio. `entry_id` (a config
entry id; refused with `radio="thread"` or `"matter"`) names one entry when the
house has several. No tool is added.

```text
zwave | zigbee: outcome, source "core_websocket", entry_id, read_at, complete,
                completeness [...], withheld_text_count,
                entries {total, by_state, items [{entry_id, state}], truncated}
                    (only when no entry was read: ambiguous_entry,
                     entry_not_found, not_loaded),
                network {status, ...},
                nodes | devices (the radio named alone): {items, next_cursor, ...},
                not_covered ["zigbee2mqtt"] (zigbee only),
                upstream_activity [...]
```

- **Entry choice.** `config_entries/get` is read once per call and only when a
  Z-Wave or Zigbee radio is wanted. A radio with no `zwave_js` or `zha` entry
  is `no_integration` and is not a fault. The entry read is the one `entry_id`
  names, else the only one; several without `entry_id` is `ambiguous_entry`.
  An `entry_id` found under neither wanted domain is `entry_not_found`, and
  nothing more is sent. A chosen entry that is not loaded is `not_loaded`.
  The entries block lists at most 16 entries, ids and states only (titles are
  never returned); a state outside `[a-z_]{1,32}` is `unknown` and
  `field_drift`. `entry_id` is stated once per section (HAMCP-677 (f)).
- **Z-Wave.** One `zwave_js/network_status` with that `entry_id`. `network`
  has `client_state` (anything but `connected` is `controller_offline`), the
  controller allowlist (`home_id` kept by D62; `sdk_version` and
  `firmware_version` screened as text; `ws_server_url` read only to be
  withheld) and node counts `{total, by_status, ready}`. A node row is
  `node_id`, `status`, `status_name` and the typed fields `ready`,
  `is_routing`, `is_secure`, `highest_security_class`, `zwave_plus_version`,
  `is_controller_node`, `has_firmware_update_cc`. Core's `not_found` is
  `entry_not_found`.
- **Zigbee (ZHA).** One `zha/devices`. `network` has device counts by
  availability. A device row is the lowercased `ieee` and the typed `name`,
  `manufacturer`, `model` (screened as text), `lqi`, `rssi` and `available`.
  `detail="nodes"` adds `active_coordinator` and up to 16 neighbors (ieee,
  relationship, device type, depth, lqi). Signatures, entities, routes and
  NWK addresses are never returned. Zigbee2MQTT is `not_covered`.
- **Rows** come only when that radio is named alone (architect, 2.18 A3), 128
  a page; `cursor` continues. The cursor is bound to the radio, `detail`,
  `entry_id` and the set of row ids; a changed set is `STALE_CURSOR`. While
  more rows remain the section's `complete` is false and its outcome stays
  `ok`. With no radio named, each section gives counts only.
- **Typing.** Every kept field is type-checked and never coerced: a missing or
  mistyped value is `null` plus `field_drift`. A row whose id is malformed
  (`malformed_rows`) or repeated (`duplicate_rows`, every copy) is dropped.
- **Outcomes.** A non-admin caller gets `admin_required` for the radio and the
  rest of the reply. Z-Wave: `controller_offline`, `command_unavailable`,
  `entry_not_found`. Zigbee: `gateway_unavailable`, `command_unavailable`.
  Anything else is `read_error`, with the network status naming it.

### Reads and transport (A3)

Two rows in `search/core_contracts.py`, `websocket` and
`core.basic_websocket_read`, inside the existing lease:
`zwave_network_status` (`zwave_js/network_status`, admin only in Core
2026.12.2, `entry_id` argument checked against the config-entry grammar) and
the existing `zha_devices` (admin only). `clients/websocket.py`
`read_zwave_network_status` (4 MiB frame) and `read_zha_devices` (8 MiB) each
open their own connection, send one command, wait at most 30 s and parse the
frame with the strict JSON hooks in a worker thread, as A2's Matter read
does. `search/core_reads.py` bounds each at 4,096 nodes or devices
(`upstream_response_too_large` above that).

With no radio named, the read order is Thread's three, Matter's one,
`config_entries/get`, then Z-Wave and Zigbee (pinned in
`tests/test_hamcp675_zwave_zigbee_health.py`).

### Load (A3)

- House-scale fixture (~450 plans, ~350 tasks): unchanged. No store, plan or
  task is read.
- Parsing and preparation (the allowlist copy, typing, dedupe, counts) run in
  worker threads. On the event loop: the row-set digest and the section build
  for one page. Measured locally on synthetic replies (ZHA devices with 8
  neighbors each):

  | Scale | Radio | Rows | Frame | Parse (worker) | Prepare (worker) | Digest (loop) | Section, 128 rows (loop) |
  |---|---|---|---|---|---|---|---|
  | House | Z-Wave | 60 | 13 KB | 0.1 ms | 0.3 ms | <0.1 ms | 0.6 ms |
  | House | ZHA | 80 | 193 KB | 1.1 ms | 0.4 ms | <0.1 ms | 4.9 ms |
  | Large | Z-Wave | 1,000 | 201 KB | 1.1 ms | 1.5 ms | 0.1 ms | 0.7 ms |
  | Large | ZHA | 1,000 | 2.4 MB | 15 ms | 4.5 ms | 0.2 ms | 7.8 ms |
  | Bound | Z-Wave | 4,096 | 824 KB | 4.7 ms | 5.7 ms | 0.3 ms | 0.7 ms |
  | Bound | ZHA | 4,096 | 9.9 MB | 64 ms | 18 ms | 0.6 ms | 8.1 ms |
  | Bound | ZHA, `detail="nodes"` | 4,096 | 9.9 MB | 75 ms | 205 ms | 0.7 ms | 12 ms |

  The 9.9 MB bound row is above the 8 MiB ZHA frame cap; it is measured to
  show the cost at the device bound. A real ZHA reply over 8 MiB, or over
  4,096 devices, is refused before parsing or projection, and only the
  `zigbee` section fails: its `outcome` is `read_error`, its `network` is
  `{"status": "upstream_response_too_large"}` and it has no rows. Thread,
  Matter, Z-Wave and the system health sections still return; the reply
  reports `radios.outcome` `partial` and `partial_reasons`
  `["radios_partial"]`, and the tool still succeeds. Z-Wave behaves the
  same past its 4 MiB frame or 4,096 nodes.
- A large house: at most one page (128 rows) is built on the loop, whatever
  the house size; counts-only sections cost under 0.1 ms on the loop.

## HAMCP-333: delegated `error_class`

The delegated twin `ha_get_system_health` keeps `{"error":
"section_unavailable"}` for an unavailable section and adds `error_class`,
one of `system_health_unavailable`, `integration_not_found`,
`integration_unavailable`, `upstream_exception`, `repairs_unavailable` or
`unclassified`, from the fixed texts of ha-mcp 9.2.0. The text itself never
leaves.

## Tests

`tests/test_hamcp747_thread_health.py` (projection, references, withheld and
redacted text, each failure class, admin split, budget trim, lease sends, the
tool envelope, and the router window against a loopback peer) and
`tests/test_hamcp333_delegated_health_error_class.py`.
`tests/test_hamcp747_matter_health.py` (A2: the gate, summary counts and
derived partitions, each outcome and part status, node pages and cursor
staleness, diagnostics rows, withheld values, the deadline, the budget trim,
the contract rows, the tool envelope, and the topology read against a
loopback peer).
`tests/test_hamcp675_zwave_zigbee_health.py` (A3: the gate and refusals, the
entry choice and `entry_id`, each outcome and part status, typing and
dropped rows, row pages and cursor binding, withheld text, the budget, the
lease sends, the read order, and both reads against a loopback peer).

## Real-Core lane (ruling E0 (i))

`scripts/thread_matter_topology_contract_acceptance.py` also runs the
registered `get_system_health` tool with `include_radios=true` and
`radio="thread"` on the
thread_matter_topology lane's disposable Core, on the same seeded store. It
runs under its own `core.basic_websocket_read` lease, taken from the static
route (`static_tool_requirements`). The lease is acquired before the tool,
consumed on the first send, revalidated on each later send and closed with the
request.

A recording wrapper around Engineering's own WebSocket client lists each Core
command the session sends. The lane requires:

- exactly the four declared reads, in order, with no command outside the lease;
- both seeded datasets, with the marked source withheld as text;
- `otbr/info` refused as `integration_not_loaded` (the lane has no OTBR entry);
- a router browse that ends inside the window (`window`, `quiet` or `cap`);
- no canary anywhere in the reply;
- the store unchanged after the read.

The receipt's `radio_health` key records the commands sent, each part's
status, the dataset count, the routers seen, the window end and the outcomes.
The routers seen are recorded, not required: the lane has no Thread radio.

On a pull request, the workflow runs this on the newest eligible Core release
(2026.12.2 at the time of writing). The lane's own offline tests are in
`tests/test_core_thread_matter_topology_local.py` (`RadioStep`).

### Matter on the A2 lane (A2, R2)

The A2 lane (`scripts/thread_matter_topology_a2_acceptance.py`, on the
HAMCP-297 Matter Server stub) runs the same tool with `include_radios=true`
and `radio="matter"` three times, under the same lease and recording wrapper
(`matter_health` in the contract module):

- on the healthy stub: exactly `system_health/info` and
  `matter/network_topology`; the node, link and unresolved-link counts equal
  the stub expectations; the kind, network-type and availability counts and
  the derived partition sizes equal ones the lane computes from Core's raw
  reply on its own; partitions labelled `derived_from_links`;
  `links_unresolved` disclosed;
- with the stub's `topology_error`: the topology part `read_error`, and the
  radios `partial`;
- with a server reporting schema 12: `schema_below_13`, with the radios `ok`,
  and Core never forwards the read to the stub.

No canary may appear in any reply. The stub record then counts two more
`get_network_topology` commands after the mark. The receipt's `radio_health` key
holds the three summaries. `detail="nodes"` is not run on the lane: the stub
does not answer the node diagnostics read. The offline tests are in
`tests/test_core_thread_matter_topology_a2_local.py` (`MatterStep`,
`MatterPartitionTests`).

### Z-Wave and Zigbee on the lane (A3)

The architect ruled on Raise 1 (option (a)): A3 carries its own lane step and
records what is observed. After the Thread step, on the same runtime, the
thread_matter_topology lane runs the tool with `include_radios=true` and
`radio="zwave"`, then with `radio="zigbee"` (`entry_radio_health` in the
contract module). Each run requires:

- exactly the reads `system_health`, `config_entries` and the radio's network
  read opened, inside `core.basic_websocket_read`;
- exactly `system_health/info` and `config_entries/get` sent: the lane's Core
  has no `zwave_js` or `zha` entry, so the network command is never sent;
- the radio `no_integration` with its network `not_read`, no upstream
  activity, and the radios outcome `ok` without `radios_partial`;
- no canary in the reply.

The store is checked unchanged afterwards, and the receipt's
`entry_radio_health` key holds both summaries. `zwave_js/network_status` and
`zha/devices` are not exercised on the lane, so E0 (i) is not met for those
two commands. The architect accepts the gap for 2.18. HAMCP-778 (2.19) adds
Z-Wave JS and ZHA stubs. The offline tests are `EntryRadioStep` in
`tests/test_core_thread_matter_topology_local.py`.

## Not in this unit

HTTP `diagnostics.py` and the OTBR REST API. Paging beyond the 200 projected
Matter nodes. Radio metrics on the device tool (HAMCP-677 (g)) moved to 2.19
as HAMCP-776. Zigbee2MQTT.
