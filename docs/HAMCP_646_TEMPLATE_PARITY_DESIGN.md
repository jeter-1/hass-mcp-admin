# HAMCP-646 (folds HAMCP-538): native `render_template` parity with `ha_eval_template`

Status: implemented in the HAMCP-646 draft PR. Peer rulings are recorded as such and are not Josh's words.
Josh's S4 "A" (D20, verbatim) added the listeners read. The secret-class rule below is the architect's ruling under D26
(`~/handoffs/architect/HANDOFF.md:335`, which reverses his earlier ruling 7), not Josh's words; its basis is Josh's D26
"no loss to remove hamcp is the expectation".

## What `render_template` does now

1. Input is NOT screened or refused. A template that carries a secret class (access secret, HA token, the upstream
   ha-mcp URL's secret segment until HAMCP-652 removes the upstream) reaches Core as `ha_eval_template` sends it.
2. Core's rendered text (REST `POST /template`, unparsed) is the `result`. The echoed `template`, the `result`, the
   `listeners` and any error text are redacted: known secret values and secret-shaped text never leave raw.
   A redacted reply says so and names the class, never the value:
   `redaction = {"applied": true, "classes": ["access_secret" | "ha_token" | "endpoint_secret", ...], "categories": [...]}`.
   Classes are named in a stable order and only when the class's known value appears in the reply.
3. Classified refusal: HAMCP-614 already gives 400s a bounded `provider_reason`. A rejection that echoes a secret
   keeps its status and reason with the secret redacted from `details`. A rejected template makes no listener read.
4. Listeners (`all`, `domains`, `entities`, `time`): Core sends them only on the WebSocket `render_template`
   subscription, so `clients/websocket.py` `HomeAssistantWebSocketClient.read_template_render` reads them. The text stays on REST.
   The read is best-effort: when it fails the reply keeps the text, `listeners` is null, and `listeners_unavailable`
   carries the error code. An authorization failure still propagates.

## `read_template_render`

The generic `command()` returns at the first `result` frame (null for a subscription) and skips later `event` frames, and
`HeldWebSocketSession` fails after 32 unsolicited frames, so a bespoke method modelled on `read_system_health` is used.

- One connection, `trust_env=False`, redirects refused, no retry; dispatch authority is checked before connecting, after
  auth and after close. Telemetry counts one attempt. A second call opens a second connection.
- One `render_template` command (`timeout`, `report_errors: true`); events are read until the first
  `{"result", "listeners"}` event (the verdict). WARNING events are skipped (and counted against the frame cap). Any
  other event, a malformed listener shape, a frame past the byte cap or past 32 frames (auth included) is a protocol error.
  No verdict by the deadline (default 3 s, maximum 10 s) is a timeout. Core error text is never carried.
- Explicit release: once the command was accepted, every exit sends `{"type": "unsubscribe_events", "subscription": <id>}`
  (best effort within a one-second grace), then closes. This differs from `read_system_health`, which only closes. The shape
  is verified against Core 2026.11.3 and 2026.12.0 `websocket_api/commands.py`: `subscription` is the id of the original
  `render_template` command. Core registers the subscription only after a successful setup, so a refused command (a
  failed `result` frame) has nothing to release and no unsubscribe is sent. The architect names 2026.12.0 as the
  production Core (relayed; not verified here). The close still follows, so a lost unsubscribe does not leave the subscription alive.

## Disclosed differences from `ha_eval_template`

- REST and WebSocket render the template separately. A non-deterministic template (`now()`, `random`) can differ
  between `result` (the REST text) and the `listeners` read, and `result` is Core's REST text, not the WebSocket's native value.
- No `timeout` or `report_errors` inputs: a failing template fails with Core's classified reason (accepted, A3 matrix).
  HAMCP-710 (2.17.0) adds `variables`, `timeout`, `strict`, `report_errors` and the admin-only `condition` test;
  Core's template error line stays an accepted loss.
- Envelope shape and prose hints are presentation and are not carried (parity is judged on data).

## Open question for the review

Does pass-through-and-redact leak anything that input refusal would have prevented (side effects, timing, error text)?
The template runs in Core either way; the redaction covers the reply only.

## Protected files touched

`hass_mcp_engineering_beta/ha_mcp_engineering/clients/websocket.py` (the new method and its bounds),
`.../tools/compatibility.py` (passthrough, redaction, the call and the `listeners` field),
`.../providers/routing.py` (the `render_template` direct-read policy justification text only; the trust-profile id is unchanged).
`.../capabilities.py` needs no change: its `render_template` entry is a bare tool row with no text to shorten, so the
`CAPABILITY_PROVIDER_MATRIX` bound is untouched.
Not protected, but changed: `docs/read_coverage_matrix.json` and `docs/READ_COVERAGE_MATRIX.md` (rows and fingerprints),
`docs/HAMCP_601_PARITY_TABLE.md`, `tests/`. No workflow, release, config or Dockerfile change.

Tests: `tests/test_hamcp646_template_screening.py` (pass-through, redaction by class, negative test for raw secrets in
output and error text, listener failure) and `tests/test_hamcp646_listeners_transport.py`.
