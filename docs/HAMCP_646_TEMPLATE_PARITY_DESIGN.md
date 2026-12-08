# HAMCP-646 (folds HAMCP-538): native `render_template` parity with `ha_eval_template` (DRAFT, not implemented)

Status: design draft for the 2.16.0 sheet. Peer rulings are recorded as such; Josh decides the listeners item ([JOSH]).
No runtime file is changed by this note.

## Parity gaps (checked against ha-mcp 9.2.0 and release/2.16.0 acb43b4f)

1. Screening: `tools/compatibility.py` `render_template` sends the template and returns Core's text unscreened.
   Proposed: refuse an input that carries the access secret, the HA token, or the upstream URL's secret segment
   (`parse_upstream_dashboard_endpoint(...).secret_values`, dropped when 652 removes the upstream), naming the class and
   never the value, with no Core request; redact the same values from the rendered text with `sanitize_untrusted_data`.
2. Classified refusal reason: HAMCP-614 already gives 400s a bounded `provider_reason`; only the screening refusal is new.
3. Listeners (`all`, `domains`, `entities`, `time`): REST `POST /template` cannot return them. Core sends them only on the
   WebSocket `render_template` subscription. The rendered text stays on REST (proven, carries the 614 reasons).

## Listeners: `HomeAssistantWebSocketClient.read_template_render` (optional; Josh may choose a named 2.17 parity gap)

The generic `command()` cannot do it: it returns at the first `result` frame, which for a subscription has a null result,
and skips the later `event` frames. `HeldWebSocketSession` fails the connection after 32 unsolicited frames. So a bespoke
method modelled on `read_system_health` is needed. Proposed shape:

- One connection, auth, one `render_template` command (`timeout` and `report_errors: true`), read events until the first
  `{"result", "listeners"}` event (the verdict) or the first ERROR-level event; WARNING events are collected, bounded.
- Hard deadline (`seconds`, default 3, maximum 10); frame cap (32 after the command) and byte cap per frame; a frame past
  a cap, a malformed frame or a non-event frame for another id ends the read as a protocol error.
- Explicit release: after the verdict (or on any exit after the command was accepted) send
  `{"type": "unsubscribe_events", "subscription": <id>}`, then close. This DIFFERS from `read_system_health`, which only
  closes (Core ends that subscription when the connection closes). The architect asked for the explicit frame here; a template
  subscription re-renders on every relevant state change while it lives. The `unsubscribe_events` shape is VERIFIED against Core
  2026.11.3 and 2026.12.0 `websocket_api/commands.py` (handlers identical in both; read 2026-12-08, copies kept outside the worktree): `subscription` is the id of the
  original `render_template` command (positive int); Core replies `result`, or error `not_found` when none exists. Core
  registers the subscription only after a successful setup, so a refused command (template error at setup, or
  "Exceeded maximum execution time" under `timeout`) is a failed `result` frame with nothing to release: send no
  unsubscribe then. The architect names 2026.12.0 as the production Core (relayed; not verified by me). The close still follows, so a lost unsubscribe
  frame does not leave the subscription alive.
- Never reuse the connection or the held session; a second call opens a second connection.
- Dispatch authority is checked before the connection opens (the `read_system_health` pattern); telemetry counts one attempt.
- Security section in the PR (new transport code). Covered by 646's existing Codex round.

Tests: `tests/test_hamcp646_listeners_transport.py` (separable; delete with the method if the gap route is chosen) and
`tests/test_hamcp646_template_screening.py`.

## Protected files this row would touch

Without listeners: `hass_mcp_engineering_beta/ha_mcp_engineering/tools/compatibility.py` (screening, refusal, redaction);
`.../providers/routing.py` (the `render_template` direct-read policy text, and the trust-profile id if the disclosed
semantics change); `.../capabilities.py` (the matching capability entry text).
With listeners, add `.../clients/websocket.py` (the new method and its bounds) and, in `compatibility.py`, the call and a
`listeners` field in the reply.
Not protected, but changed: `docs/read_coverage_matrix.json` and `docs/READ_COVERAGE_MATRIX.md` (rows and fingerprints),
`tests/`. No workflow, release, config or Dockerfile change.
