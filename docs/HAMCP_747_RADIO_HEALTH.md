# HAMCP-747: radio health in `get_system_health` (2.18, unit A1: Thread)

Release 2.18.0, Builder A, unit A1. HAMCP-333 (the delegated twin's
`error_class`) is folded in. Later units add Matter (A2) and Z-Wave and
Zigbee (A3) to the same section.

## Shape

`get_system_health` keeps its reply. With `include_radios=true` it adds a
`radios` section; `radio="thread"` names the one radio this unit reads and is
refused without `include_radios=true`. No tool is added (218 tools).

```text
radios: schema "radio-health-v1", requested ["thread"],
        identifier_policy "opaque_per_response_v1",
        outcome ok | partial | radios_admin_required,
        thread: outcome, source "core_websocket", read_at, complete,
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

## Not in this unit

HTTP `diagnostics.py` and the OTBR REST API. Matter (A2), Z-Wave and Zigbee
(A3).
