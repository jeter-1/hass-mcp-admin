# HAMCP-575: caller_id behind the Nabu Casa path — design note

Status: design note only (2.14.0, tracker HAMCP-590). No runtime, test,
schema, version or protected-path change. A runtime change needs its own
scope and, because it touches authentication, a security reviewer.
Citation pin: `a1d317cb2bb6ad7e1b99af1f25282496345cc0c0` (`release/2.14.0`
at 2.4.2-beta.17). Engineering citations are at that pin, relative to
`hass_mcp_engineering_beta/ha_mcp_engineering/`. The tip checked is
`08ba21702d311673dec3cb6faf07fd06d485f281`: from the pin to that tip, only
`version.py` changes under that directory, so the cited lines still hold. SDK citations are the pinned
`mcp==1.30.0`, paths under `mcp/`.

## 0. Direction (decision sheet, 2026-12-02)

1. **2.14: disclose the limit in the docs only** (section 5). caller_id
   stays a hash of the client address. `docs/SECURITY.md` says that it is
   not an authenticated identity and that every client behind one relay peer
   shares one caller_id and one rate bucket. The `caller_id` row in
   `OBSERVABILITY.md` says that those clients share one value. 2.14 adds no runtime field; a
   `caller_id_basis` field is out unless separately approved.
2. **2.15: choose how to tell relay clients apart [JOSH]** (section 4):
   per-client access secrets or a non-authoritative session label.

## 1. Register outcome

"Design only: a caller attribution that tells clients behind the Nabu Casa
path apart, or the limit disclosed truthfully wherever caller_id is shown or
audited; no runtime change without a separate scope" (HAMCP-575, HA Admin
E038).

## 2. Today

- **Authentication is one shared secret.** The MCP route is mounted under
  `/{access_secret}` (`routing.py:476`, setting `configuration.py:240`).
  Every client that knows the path is the same principal. There is no
  per-client token, refresh-token id or Home Assistant user on an MCP call.
- **caller_id is a hash of the client address.** `_client_ip`
  (`routing.py:729`) calls `resolve_client_address` (`routing.py:2069`);
  `_caller_id` (`routing.py:737`) is the first 12 hex of sha256 of that
  address, and the request telemetry carries it (`routing.py:825-827`).
  `trust_cf_connecting_ip` is off by default (`configuration.py:47`), and
  even when on it is honoured only from a trusted proxy network.
- **Behind the hosted connector the address is the relay peer.** Every
  client on the Nabu Casa path therefore shares one caller_id (also recorded
  in HAMCP-149's design note, section on requesting-client identity, and in
  HAMCP-253).
- **The rate limiters use the same address.** The authentication-failure
  bucket (`routing.py:848`) and the per-client bucket (`routing.py:880`) are
  keyed by client address, so relay clients also share one bucket.
- **The transport is stateless by default.** `stateless_http` is on while
  `ha_mcp_release_registry_enabled` is false (`mcp_server.py:38`, default
  `configuration.py:54`). In stateless mode the SDK builds a fresh transport
  and a session already marked initialized for every request
  (`server/streamable_http_manager.py:72`, `server/session.py:98`), so
  `client_params` (and its `clientInfo`) is not available on a tool call.
- **Where caller_id is shown or audited.** Audit records (`audit.py:34`);
  plan `requested_by` (`governance/service.py:4780`, `:4961`, `:5412`,
  `:5734`); trace-snapshot watches and their HMAC-bound cursors
  (`trace_snapshots/service.py:127`, `:1149`, `:1466`); every read service
  that stamps the current caller; `OBSERVABILITY.md` documents it as a
  "one-way, truncated hash of caller address when available".
- **Approval is not affected.** External approval identifies a Home
  Assistant administrator through the Ingress gate
  (`approval_identity.py:77`, HAMCP-205), not through caller_id. No
  approval, consumption or authority decision is keyed by caller_id.

## 3. Correction to the step-1 option

The 2.14 step-1 sheet proposed attributing calls by "a hash of the auth
token's client or refresh-token id". That premise is dropped: MCP calls
carry no Home Assistant token and no per-client credential, only the one
shared path secret. Section 4 replaces it.

## 4. Options for 2.15 [JOSH]

- **Per-client access secrets.** Each client gets its own path secret;
  caller_id becomes a hash of the matched secret's id, and the rate
  limiters can key per client. This is a credential change: issuance,
  storage, rotation, revocation, add-on options and migration from the
  single secret. It needs a security reviewer and Josh's choice of
  credential model.
- **Non-authoritative session label.** With a stateful transport, bind
  `clientInfo.name` and the MCP session id to the session and show them as
  a label next to caller_id. Any client can claim any name, so the label
  never feeds an authority, rate or approval decision. Stateful mode is
  today tied to the release-registry setting, so this needs a transport
  decision first.

## 5. 2.14: disclose the limit (docs only)

- **Done in 2.14, docs only.** `docs/SECURITY.md` (the Beta 24 ingress
  section) says that caller_id is a hash of the client address, not an
  authenticated identity, and that behind the Nabu Casa path every client
  shares one caller_id and one rate bucket. The `caller_id` audit row in
  `OBSERVABILITY.md` says that caller_id is a one-way, truncated hash of the
  caller address and that every client behind the same relay peer shares one
  value. Nothing under `hass_mcp_engineering_beta/ha_mcp_engineering/`
  changes.
- **Not in 2.14: a runtime `caller_id_basis` field.** A fixed
  `caller_id_basis: "client_address"` value wherever caller_id is returned
  or audited would let a reader see the limit in the data itself. It touches
  the protected audit and output models and the output schemas, so it is out
  unless Josh approves it separately [JOSH]. Size S if approved.

## 6. Negative tests (for any runtime scope)

- caller_id or its label never changes an approval, consumption, rate or
  authority decision beyond today's behaviour.
- A client-supplied `clientInfo.name` never appears as an authenticated
  identity.
- Trace-snapshot cursors stay refused for a different caller.
- No secret, secret id or raw address appears in audit or output.

## 7. Not checked

- The relay peer address on a live Nabu Casa connection: not observed (no
  live Home Assistant in a coding session). The shared caller_id is taken
  from HA Admin E038 and HAMCP-149, not from a new observation.
- Whether the hosted connector forwards any client identity header: not
  checked.
