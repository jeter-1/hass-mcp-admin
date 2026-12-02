# HAMCP-575: caller_id behind the Nabu Casa path — design note

Status: design note only (2.14.0, tracker HAMCP-590). No runtime, test,
schema, version or protected-path change. A runtime change needs its own
scope and, because it touches authentication, a security reviewer.
Base: `origin/release/2.14.0` = `a1d317cb2bb6ad7e1b99af1f25282496345cc0c0`
(2.4.2-beta.17). Engineering citations are at that base, relative to
`hass_mcp_engineering_beta/ha_mcp_engineering/`. SDK citations are the pinned
`mcp==1.30.0`, paths under `mcp/`.

## 0. Decisions [JOSH]

1. Choose FF (section 4) or C (section 5). Recommendation: **C** for 2.15.
   FF needs a new credential model or a stateful transport, and neither is
   small.
2. If FF: whether a per-client access secret is acceptable as a credential
   change (rotation, storage and revocation are new surfaces).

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

The 2.14 step-1 sheet proposed FF as "a hash of the auth token's client or
refresh-token id". That premise is wrong: MCP calls carry no Home Assistant
token. Section 4 replaces it.

## 4. FF options

- **FF-a: per-client access secrets.** Each client gets its own path secret;
  caller_id becomes a hash of the matched secret's id. This tells relay
  clients apart with an authenticated identity and lets the rate limiters
  key per client. It is a credential change: issuance, storage, rotation,
  revocation, add-on options and migration from the single secret. It needs
  a security reviewer and Josh's choice of credential model.
- **FF-b: MCP session label.** With a stateful transport, bind
  `clientInfo.name` and the MCP session id to the session and show them as
  a non-authoritative label next to caller_id. Any client can claim any
  name, so the label must never feed an authority, rate or approval
  decision. Stateful mode is today tied to the release-registry setting, so
  this needs a transport decision first.

## 5. C option (recommended)

- Add `caller_id_basis: "client_address"` wherever caller_id is returned or
  audited, as a fixed value, so a reader can see that two calls with the
  same caller_id may be two clients.
- Update `OBSERVABILITY.md` and `docs/SECURITY.md` to say that behind the
  Nabu Casa path every client shares one caller_id and one rate bucket, and
  that caller_id is attribution, not authentication.
- Files: the audit and output models (PROTECTED, under
  `hass_mcp_engineering_beta/ha_mcp_engineering/`), output schemas, docs and
  tests. Size S. A docs-only form (no field) is XS.

## 6. Negative tests (for either runtime scope)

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
