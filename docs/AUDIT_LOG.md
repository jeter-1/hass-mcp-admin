# Audit-log contract

RC2 does not change this contract. Build SHA and build time remain
`server_info` identity fields and are not added to secret-redaction paths or to
health/capability output. Image provenance never contains a token, credential,
authenticated URL, or branch credential. Clean governance initialization and
inspection alone produce no audit write.

The beta writes bounded, recursively redacted JSONL records to beta-only add-on
storage. Records include request correlation, tool/category/access, safe caller
identity, result/error, duration, endpoint categories, server version, and
tool-specific bounded intent. They exclude access secrets, authentication
material, authenticated URLs, raw cursors, full configuration, traces, logs,
history, diffs, and unbounded analytical evidence.

## What a tool-call record holds (HAMCP-540, HAMCP-861)

A tool with no reviewed audit shape of its own records argument names and
bounded identifiers. No other argument value is written.

- `parameters.argument_fields`: the names of the arguments sent, sorted. Only
  names the registered tool advertises are listed, at most the first 64.
- `parameters.unknown_fields_present`: `true` when the call also sent a name the
  tool does not advertise. That name and its value are never written. For a tool
  that is not registered, or whose schema cannot be read, `argument_fields` is
  empty and this flag stands for every argument sent. The key is absent
  otherwise. Some reviewed shapes do not carry it; see below.
- `resource_ids`: the advertised arguments ending in `_id`, and `addon_slug`.
  An `include_..._id` option is a flag, not an identifier. An identifier is
  written whole or not at all: a string or an integer of at most 256 characters,
  made of letters, digits, `_`, `.`, `:` and `-`, that the shared secret screen
  leaves unchanged. Two arguments take more: `unique_id` is any printable text of
  at most 255 characters, as the entity registry allows, and `repository_id` may
  be `owner/repo`; both pass the same secret screen. Before 2.20.0 a longer value
  was cut at 128 characters.
- `parameters.identifiers_withheld`: `true` when an identifier did not meet that
  rule. The key is absent otherwise. A trace-snapshot record always holds this
  key, as `true` or `false`.

Rejected calls (`validation: rejected`), delegated reads, refused unmapped
tools, `get_automation_trace` and `get_script_trace` record names by the same
rule, next to the fixed keys of their own shape. When the call sent them, the
two trace tools also record `view` (`null` if it is not a supported view) and
`cursor_present`.

Tools with a reviewed shape record that shape instead of `argument_fields`.
Governance records and `change_impact_analysis` keep their reviewed list of
settings, and an identifier in that list is written only if it meets the
identifier rule. Governance records also carry `unknown_fields_present`. The
other reviewed shapes, `change_impact_analysis` and the refusals of
`upsert_automation`, `delete_automation`, `call_service` and `reload_domain`
included, do not: an unknown argument leaves no trace in them. Their other
settings are unchanged.

A record still names what a write or proposal acted on. The identifier is in
`resource_ids`, the runtime-control summary is in `analysis_summary`, and every
stored plan has its own governance record with `plan_id`, `target_type`,
`target_id` and `operation`, joined by `request_id`.

Records written before 2.20.0 are not rewritten. They keep the values they were
written with until rotation deletes them (see Rotation below).

`get_audit_log(lines=50, event="", cursor="", summary=false, export=false)` is read-only. Its effective
page size is always clamped to 1 through 500: zero and negative values produce
at most one record, the default remains 50, and values above 500 produce at
most 500. Event
filtering occurs without disabling the bound, and existing global response
sanitization still applies. RC2dev7 parses each bounded JSONL object and
compares only the exact, case-sensitive top-level `event` value. Nested tool
arguments, messages, exceptions, and metadata cannot satisfy a filter. The
reader returns the most recent matching records in their existing order.

Blank, malformed, truncated, non-UTF-8, non-object, and records larger than
64 KiB are skipped without returning their raw content. Only two skips are
counted in the trailer (see below): a non-UTF-8 row (`skipped_undecodable`) and
a record that alone exceeds the response limit (`omitted_oversized`). The other
skips are silent, so `complete: true` does not mean every line in the log was a
record. Later valid records remain
queryable. Valid historical objects without a string event remain available to
unfiltered reads but cannot match a filtered read. Records are returned as the
verbatim JSONL lines written to the log; `No audit log yet.` and
`No matching entries.` remain the empty-page messages.

## Pages and the cursor (HAMCP-475)

A page is fitted to `response_size_limit` (UTF-8 bytes, trailer included). When
the newest `lines` matching records do not fit, the page keeps the newest
records that do and drops older ones, which the cursor then returns. A record
is never cut. Every response ends with exactly one trailer line:

```json
{"_page": {"returned": 12, "next_cursor": "<opaque>", "complete": false}}
```

- `returned` is the number of records on the page (`0` on an empty page).
- `next_cursor` is `null` when no older matching record remains. Otherwise,
  passing it back with the same `event` returns the next older page. `lines`
  may change between pages.
- `complete` is `true` exactly when `next_cursor` is `null`.
- A record that alone exceeds the limit cannot be returned. The page then holds
  no records, the cursor moves past that record, and the trailer adds
  `"omitted_oversized": 1`. The key is absent otherwise. Records are written
  at most `audit_max_payload_chars` (default 8,192) and the default limit is
  60,000, so this applies only when the limit is configured below the payload
  bound, or to a historical record larger than the limit and within the
  64 KiB read bound.
- `skipped_undecodable` counts the non-UTF-8 rows skipped in the byte range the
  page covered. Over a walk each such row is counted once, on one page. The key
  is absent when the count is zero.

A client walks the whole log by calling with no cursor (the newest page) and
following `next_cursor` until `complete` is true. Every matching record present
in the file when the walk started is returned exactly once, in file order
across pages read oldest-last. Records written during a walk are not returned
by it; a new walk starts at the then-newest record. A page reads only whole,
newline-terminated rows inside the file size captured when it opens the log. A
last row still being written, or one completed after that point, is left out
and returned by a later walk.

### Rotation (HAMCP-555)

The writer rotates the log at 5 MiB: `audit.jsonl` becomes `audit.jsonl.1`,
replacing (deleting) the previous `audit.jsonl.1`. Two generations are kept,
and a walk covers both:

- A walk reads the current file, newest first, then the rotated one. When the
  current file has no older matching record and `audit.jsonl.1` exists, the
  page's `next_cursor` starts the rotated file and `complete` is false. If
  the current file holds no matching record, that page has no message line,
  only the trailer (`"returned": 0`). A page reads one file.
- `complete` is true only when every kept generation was covered. When
  `audit.jsonl.1` exists, that last trailer adds
  `"retention": "older_generations_deleted"`: any generation older than
  `audit.jsonl.1` was deleted by rotation and cannot be read. The key is
  absent when no rotated file exists.
- A cursor names its file by identity, so a walk continues across one
  rotation: the file it was walking is now `audit.jsonl.1`. A second rotation
  deletes that file, and the cursor is then `stale_cursor`.
- The two files are opened as one pair, rotated first. If a rotation falls
  between the two opens, the pair is reopened; after three such races the
  call is refused with `read_busy` (`details`: `field` `audit_log`,
  `reason` `audit_log_rotating`; the message says the log rotated while it
  was being opened). It is retryable and reads no record.
- If both names are the same file (a hard link or a symlink; the writer never
  makes one), it is read once, as the current file only: no record twice,
  no `retention`.

The cursor is opaque and signed (HMAC-SHA256 with a key generated per process).
It carries a format version, a byte offset into the log, a truncated SHA-256 of
the log file's identity (device and inode), a truncated SHA-256 of the `event`
filter, and a truncated keyed digest (HMAC-SHA256 with the same per-process
key) of the log bytes before the offset. It carries no record content, no event
name and no path, and is at most 512 characters. The keyed digest cannot be
matched against log bytes offline. The cursor's signature is checked before the
log is read:

- a malformed, tampered or overlong cursor, or one signed by another process
  (for example, after a restart), is refused with `invalid_cursor`;
- a different `event` filter, a log file deleted since the cursor was issued
  (by a second rotation, or removed), a log shorter than the cursor's offset,
  or a log whose bytes before the offset changed is refused with
  `stale_cursor`. The last check covers a log rewritten in place and a second
  rotation whose new file reuses the freed inode, since the file identity alone
  can repeat. Appending to the log does not make a cursor stale. Start a new
  walk.

Cursors do not survive an add-on restart or upgrade: the signing key exists
only in process memory, so every outstanding cursor is then `invalid_cursor`.
After a restart, start a new walk without a cursor.

Every `get_audit_log` refusal, here and under Summary below, is returned as the
structured failure other tools use (HAMCP-535): `success` is false, with the
closed `error_code` and `details` naming the `field` and `reason`. The MCP
result's `isError` is false, as for other structured refusals.

Redaction is unchanged: records are redacted when written, and the reader
returns them as written. The reader reads the current log and the rotated
`audit.jsonl.1`, never an older generation (HAMCP-555).

A `get_audit_log` call's own audit record stores `lines`, `event` and
`cursor_present` (a boolean), as the other cursor tools do. A refused call
also records its closed `error_code`. A call refused with `validation_failure`
keeps only its argument names (`validation: rejected`, `argument_fields`), as
other tools' rejected calls do. The cursor itself is never recorded, whether
the call succeeds or is refused.

### Migration review (public input schema)

- Additive only: one optional input, `cursor` (string, default empty). `lines`
  and `event` keep their names, types and defaults; no input is required.
- Output: every response now ends with the `_page` trailer line, including
  the two empty-page messages. A client that parsed every line as an audit
  record must skip the last line (its only top-level key is `_page`). This is
  the one visible change for existing calls. The trailer's three fields are
  always present; `omitted_oversized` and `skipped_undecodable` are added only
  when nonzero.
- A non-UTF-8 row used to fail the whole call; it is now skipped and counted.
- The tool's own audit record replaces a raw `cursor` with `cursor_present`.
- A default call (`lines=50`) whose newest 50 records exceed the response limit
  now returns fewer records plus a cursor, instead of an oversized response.
- The description gains two lines naming the trailer and the walk. Tool count,
  category, risk, route, provider and policy are unchanged.
- Cursors live in process memory (the signing key) and never survive a
  restart or an upgrade. There is no persisted format.

A refused `upsert_automation` is recorded as write-capable intent rejected
before provider dispatch. Only the bounded automation ID and
`governance_required` refusal are retained; the configuration payload and HA
endpoint categories are absent. Provider policy refusals, authentication/rate
rejections, and cursor/validation failures are tool or gateway outcomes, not
fabricated upstream provider failures.

RC2dev6 assigns the authentication audit classes, and RC2dev7 makes their
retrieval semantically exact and separately filterable. Ordinary pre-dispatch
rejection records `auth_failure` with
`authentication_failure`; rejection by the exhausted authentication-failure
bucket records `auth_failure_throttled` with `rate_limit_exceeded`; authenticated
general limiter rejection remains `rate_limited`. Each request produces one
event class. `get_audit_log` compares the parsed top-level field rather than
serialized text. These gateway outcomes do not change provider, analysis, or governance
failure counters.

Beta 25 adds bounded external-approval lifecycle events: requested, optionally
viewed, granted, rejected, expired, invalidated and consumed. Records may include
safe plan/challenge IDs, kind, channel, bounded principal, result and timestamps.
They never include CSRF nonces, cookies, Ingress authentication material, raw
headers, MCP access secrets, request notes, full configuration/diffs, or
authenticated URLs. A preapproval apply/rollback refusal is not a provider
failure because no provider write was dispatched.

Beta 2 classifies every create-plan tool as `access=proposal` with
`analysis_summary.operation_class=proposal`. Proposal creation persists
governance state, so it is not a pure read, but it dispatches no operational
action. Approval requests and governed apply remain `access=write`.
Operational lifecycle events correlate proposal, approval, dispatch intent,
provider completion or expected disruption, readback-only reconciliation,
verification, and final outcome. They include bounded provider and fallback
attribution but never raw provider responses, credentials, authenticated URLs,
arbitrary service data, or unbounded Home Assistant payloads.

## Summary (HAMCP-518)

`summary=true` returns one bounded JSON object instead of a page: counts for
both kept audit files (HAMCP-555), so a client need not walk every page to count
calls. The response is one line, with no `_page` trailer:

```json
{"_summary": {"scope": "retained_audit_files", "event_filter": null, "records": 6,
  "first_timestamp": "...", "last_timestamp": "...",
  "events": {"tool_call": 4, "auth_failure": 1, "rate_limited": 1}, "events_omitted": 0,
  "tools": [{"tool": "ha_get_state", "calls": 3, "result_status": {"success": 2, "error": 1}}],
  "tools_total": 2, "tools_omitted": 1, "calls_omitted": 1,
  "untracked_tool_calls": 0, "skipped_undecodable": 0, "skipped_unparsed": 0,
  "retention": "older_generations_deleted"}}
```

- It reads the same whole-row snapshot a page reads, in one pass over
  `audit.jsonl.1` and then `audit.jsonl`, and writes nothing. It is derived
  from the audit files, so it survives a restart as they do; a rotation
  deletes the oldest generation, and its records leave the summary. `scope`
  (`retained_audit_files`) says so. `retention` appears exactly when
  `audit.jsonl.1` exists and is a different file from `audit.jsonl`, as on a
  walk's last page. The two files are opened as one pair, and a rotation racing
  the opens is refused as on a page.
- `event` still filters: only matching records are counted, and
  `event_filter` names the filter (`null` for none). `lines` is ignored.
- `records` counts the matching records. `first_timestamp` and
  `last_timestamp` are the first and last record timestamps in file order
  (`null` when none), at most 64 characters.
- `events` counts records by top-level `event`. For `tool_call` records,
  `tools` gives each `tool_name` with its call count and a count per
  `result_status`. A missing or non-string name counts as `unknown`.
- Bounds:
  - every name is cut to 128 characters; `event_filter` is also cut to at
    most 128 bytes of JSON, and each timestamp to 64;
  - `events` holds at most 32 named events plus an `other` bucket, and each
    `result_status` map at most 16 named statuses plus `other`; further names
    are counted under `other`;
  - at most 2,048 distinct tools are tracked; calls to further tools are
    counted in `untracked_tool_calls`;
  - `tools` lists at most 200 tools, ordered by calls (most first) then name,
    and fewer when needed to fit `response_size_limit`. `tools_total` is the
    number of tracked tools; `tools_omitted` and `calls_omitted` count the
    tracked tools left out and their calls. A tool is left out whole, never
    cut.
  - If no tools are left and the response still does not fit, the
    least-counted named events are folded into `other`; `events_omitted`
    counts the names folded this way. The counts still add up to `records`.
    With every tool and event folded, the response is under 1 KiB, the
    smallest allowed `response_size_limit`.
- `skipped_undecodable` counts non-UTF-8 rows and `skipped_unparsed` counts
  other non-blank rows that are not a bounded JSON object. Their content is
  never returned. Only counts and the bounded names above leave the file; no
  record content, parameters or cursor material does.
- `summary=true` with a `cursor` is refused with `validation_failure`
  (`field: cursor`, `reason: not_allowed_with_summary`), before the log is
  read.
- A `summary` that is not a JSON boolean (for example `"yes"` or `1`) is
  refused with `validation_failure` (`field: summary`,
  `reason: not_a_boolean`), before the log is read; it is not coerced.
- The call's own audit record adds `summary`, the flag as a boolean. It is
  recorded alongside `lines`, `event` and `cursor_present`; the cursor is
  still never recorded. A call refused for either reason above keeps only its
  argument names (HAMCP-535).

### Migration review (public input schema)

- Additive only: one optional input, `summary` (boolean, default `false`).
  `lines`, `event` and `cursor` keep their names, types and defaults; no
  input is required.
- Output: with the default, every response is byte-identical to before.
  Only `summary=true` returns the `_summary` object.
- The description gains one line naming `summary`. Tool count, category,
  risk, route, provider and policy are unchanged.
- There is no persisted format: the summary is derived on each call.

## Export (HAMCP-615)

`export=true` reads the whole retained log as one checksummed export, so a
client that can only receive replies (no stored file is reachable) can verify
that it received every page, once, in order.

- One export id (16 hex characters) names the walk. The pages are the pages of
  the ordinary walk (same rows, same order, same response limit, same
  sanitization), chained by `next_cursor`. An export page carries a larger
  trailer, so a row that fits a page only with the smaller ordinary trailer is
  `omitted_oversized` from the export and counted in `omitted_oversized_total`;
  the default limits (payload cap 8192, response limit 60000) do not reach
  that window. `lines` and `event` work as for a
  page; the first call carries no cursor, each later call passes the previous
  `next_cursor` and `export=true` again.
- Every page's `_page` trailer gains an `export` object:
  `{"id": ..., "page": N, "page_sha256": ...}`. `page_sha256` is the sha256 of
  that page's row bytes exactly as returned (each row and its newline, never
  the trailer or an empty-page message).
- The last page (`next_cursor` null, `complete` true) adds
  `records_total`, the number of rows the export returned, and `export_sha256`,
  the sha256 of every page's row bytes concatenated in page order, and, when
  nonzero, `omitted_oversized_total` and `skipped_undecodable_total` (the sums
  of the per-page `omitted_oversized` and `skipped_undecodable`). A client
  verifies the export by hashing each page body, then the concatenation.
- The running digest and counters are kept in memory only: no record content,
  nothing persisted, at most 8 live exports, each dropped after 900 seconds
  idle, when it completes, or at restart. A page can be taken once and in
  order. A repeated or skipped page is `stale_cursor` with
  `reason: export_page_out_of_order`; an export that expired, was dropped or
  was cleared while the process and its cursor key remain is `stale_cursor`
  with `reason: export_expired`. A restart changes the cursor key, so a cursor
  from before it is `invalid_cursor` (`integrity_or_format_invalid`) and the
  export cannot continue. A client then starts a new export. A cursor of the other mode, or for another
  `event`, is `stale_cursor` with `reason: query_changed`.
- `export` with `summary` is refused with `validation_failure`
  (`field: export`, `reason: not_allowed_with_summary`); an `export` that is
  not a JSON boolean is refused with `reason: not_a_boolean`. As for
  `summary`, a refusal keeps only argument names in the call's audit record;
  an accepted call records `export` as a boolean, only when it was sent.
- Rotation: the walk reads the current then the rotated file as for a page, so
  the retention disclosure on the last page is unchanged. Rows written during
  the walk can be missed or, if the file rotates twice, the walk is stale; the
  digests cover the rows returned, not a snapshot of the log.

### Migration review (public input schema)

- Additive only: one optional input, `export` (boolean, default `false`).
  `lines`, `event`, `cursor` and `summary` keep their names, types and
  defaults; no input is required.
- Output: without `export`, every response, trailer and cursor is
  byte-identical to before. The description gains three lines naming `export`.
  Tool count, category, risk, route, provider and policy are unchanged.
- There is no persisted format: the export state is in memory.
