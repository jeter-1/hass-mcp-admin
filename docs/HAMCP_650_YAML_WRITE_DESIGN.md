# HAMCP-650 (E054) governed YAML configuration write — design

Status: **design for Josh's review. Nothing here is built, enabled or
authorized.** This document does not authorize a protected-file change, a
`config.yaml` mapping change, a deployment, live Home Assistant access or a
release. The build decision is Josh's at the 2.17 sheet (D10 R2, deferred by
D56; see Decisions (Josh)): **[JOSH]**.

Base: `origin/release/2.16.0` `acb43b4f9040f4cc05e4423300d66733d8037851`.

Authority verified for this design:

| Subject | Version | Commit |
| --- | --- | --- |
| Home Assistant Core | `2026.12.0` | `7574142344f54a1d052918c7ecb7c5172f2a7dcb` |
| Home Assistant Supervisor | `2026.12.0` | `8ee64eb99ba042c58a0321e11d3af9f88bce7599` |

The production Core and Supervisor versions are **unknown** (no live access).
The build must discover capabilities at run time and pin no exact version.

Labels: **verified** (read in the named source), **inferred**, **unknown**.

## Decisions (Josh)

Josh answered this at the design review on 2026-12-09. The words are quoted
from the architect's record, `D56` in
`~/handoffs/architect-outbox/release-2160-named-oks.md`; the consequences are
the architect's record of them.

| ID | Question | Josh, verbatim | Outcome recorded |
| --- | --- | --- | --- |
| D56 (B1-B3) | Whether to build YAML write, and the route, scope and pre-image | "I like the idea of full build but how to we do it safely? Push it to 2.17" | The decision is **deferred to the 2.17 sheet**. Josh's stated direction is a **full build if it can be made safe**. This design merges in 2.16 as the design document only. |

What the 2.17 sheet must answer ("how safely"), from the architect's record:

- the **write route**: R-a rw mount (the whole config directory writable, with
  narrowing only in code), R-c a narrow writer component, or R-b assist (§3.2,
  §5);
- the file scope (§6.1);
- the pre-image (§8);
- the configuration-check gate;
- governed reload;
- read-back;
- rollback;
- Codex review.

Under D50 on #657 (HAMCP-649; Josh answered "A", `hassio_role: manager`), the
**P2 pre-image, a Supervisor partial backup taken as the first apply step,
becomes available** (§8). That removes the dependency on the privilege decision
that P2 carried; it does not choose P2, and the pre-image choice is still the
2.17 sheet's.

Nothing here is built, and no write route, file scope or pre-image option is
chosen.

## 0. Decisions pending (**[JOSH]**)

1. Whether to build YAML write at all. "Do nothing" is a stated option (§3.1)
   and matches HA Admin's opinion (§2).
2. If built: the write route (§5), the file scope (§6) and whether apply may
   reload or restart (§9).
3. Where the rollback pre-image of a file that may hold secrets is kept (§8).

This document recommends, but records no decision. Josh's only recorded
answer is D56 (above): deferred to the 2.17 sheet, direction a full build if
it can be made safe. Items 1 to 3 stay open for that sheet.

## 1. Goal

Let Josh ask an assistant to change a YAML configuration file (a package, an
include or `configuration.yaml`) through the same governed flow Engineering
uses for other writes: **plan, hash-bound external approval, ordered apply,
exact read-back, rollback, and a configuration check that gates
Engineering's own reload or restart (§7.3).** Secrets are never written, read or echoed.

Today there is no native YAML write. The add-on mounts the Home Assistant
configuration directory **read-only** (`hass_mcp_engineering_beta/config.yaml`,
`map: homeassistant_config:ro`, **verified**). The only upstream YAML write
mention is `ha-mcp`'s `ha_config_set_yaml` (beta), which Engineering has never
wrapped, and `ha_write_file`/`ha_delete_file`, which are absent from the
reviewed set (`docs/HAMCP_187_HA_MCP_870_REVIEW.md`). So this is **new
capability**, not a no-loss replacement.

## 2. Context: HA Admin's opinion (not independent)

HA Admin (a Claude model, therefore **not an independent opinion**) answered
the roadmap question on 2026-12-07: it is **not asking for YAML write**, and
the one YAML edit in its record was **the riskiest human step of the month**
(its 2026-12-02 near-miss involved a YAML 1.1 abbreviation). Read both
ways:

- Against building: the demand evidence is thin, and the risk is real.
- For building: the risky step is risky *because it is manual and
  uncheckable*. A governed flow with a checked candidate and read-back is
  safer than a hand edit, if a YAML edit is needed at all.

This is context, not a requirement. The cautious option (§5.2) addresses the
second reading without any new privilege.

## 3. Options and recommendation

### 3.1 Whether to build

| Option | Features-first | Cautious |
| --- | --- | --- |
| Build | governed YAML write with check, read-back, rollback | — |
| Assist only | — | Engineering produces the exact diff and a checked candidate; Josh applies it by hand |
| Do nothing | — | no build; keep today's read-only reader |

Recommendation (**[JOSH]**): decide at the 2.17 sheet. If any option other
than "do nothing" is chosen, start with "assist only" (§5.2): it needs no new
privilege and removes the uncheckable step.

### 3.2 Write route (the privilege decision)

| Route | Grants beyond the need | Notes |
| --- | --- | --- |
| **R-a** `homeassistant_config:rw` in `config.yaml` (PROTECTED) | the **whole** config directory is writable by Engineering: `secrets.yaml`, `.storage`, `custom_components`, every package | smallest build; widest blast radius; path allowlist in code, not in the mount |
| **R-b** no write privilege: Engineering plans, diffs and checks; Josh applies by hand | none | the human step remains, made checkable; cannot auto-rollback |
| **R-c** narrow Engineering-owned writer inside Home Assistant (new component, installed by Josh) | only the files the component allowlists | a new custom component is a new supply-chain surface and a new thing to review and install |

**Verified fact:** a Supervisor mount is all-or-nothing per mapping type.
`homeassistant_config` is `rw` or `ro` (`supervisor/apps/validate.py:140`);
there is no per-file or per-subdirectory mount mode. So **R-a cannot be
narrowed by configuration**; any narrowing is in Engineering's code, which a
code defect or compromise bypasses.

## 4. The read path: one native reader (HAMCP-642)

The read of the *current* file, the redacted diff and the read-back all use
the one native reader built by HAMCP-642 (Builder C), not a second reader.
Per the architect's 642 ruling (peer ruling, not Josh's words):

- `ha_config_get_yaml` becomes native, keeps its single `yaml_path`
  argument and its L1-L5 `screen` layers; `!secret` and `!env_var` become
  typed reference markers carrying names only; no raw YAML, no resolved
  values.
- Provenance becomes "native mount reader; includes and packages followed".
- The shared redaction layer may move to a neutral module
  (`search/yaml_redaction.py`, **proposed**, pending 642's decision).

This design **binds to that contract and does not decide it.** Two things the
write needs that the reader's redacted output does not give:

1. **The exact bytes** of the current file, for the pre-image hash and a byte
   diff. The reader returns screened values, not source text. The write path
   needs a **separate, narrowly scoped byte read** of one allowlisted file,
   hashed immediately, never returned to the caller and never stored in the
   plan (§8). **[JOSH]** — it is a new read of a file that may hold secrets.
2. **Source positions or comments.** Not yet known whether 642 returns them;
   unknown. Without them a read-modify-write round trip loses comments and
   formatting. The editor requirement in §7.4 states what is needed.

## 5. Design A: assist only (cautious, no privilege)

Engineering never writes. It:

1. reads the current file through the byte-hash read (§4.1);
2. builds the candidate from the caller's change;
3. produces a **redacted unified diff** and, **only when the file holds no
   literal secret**, the full **candidate text**. When the file holds a
   pre-existing literal secret, Engineering returns the redacted diff as
   **bounded hunks** (path, line range, replacement lines) that exclude every
   secret span, or refuses a full replacement; it never returns the full text,
   and it never substitutes a `!secret` reference for an existing literal
   (the referenced key may not exist and `secrets.yaml` is never read or
   written, §7.1);
4. states the guarantee honestly: the candidate can be **parsed** and
   **structurally checked** by Engineering (§7.2) but **cannot** be checked
   by Core's own `check_config` before it is on disk (§7.3);
5. Josh applies it with the File editor or SSH, then asks for a read-back and a
   Core `check_config`.

It reduces the riskiest human step (an unchecked retype) to a reviewed paste.
It has **no rollback automation**: the pre-image stays in Josh's hands (Home
Assistant backup).

## 6. Design B: governed apply (features-first)

If Josh chooses to build the apply, the flow is as below. It requires a
write route (§3.2): R-a or R-c.

### 6.1 File scope (**[JOSH]**)

| Scope | Features-first | Cautious |
| --- | --- | --- |
| Files | `configuration.yaml`, files under `packages/`, files included by those, path-allowlisted | **one named package file** per plan |
| Never | `secrets.yaml`, `.storage/**`, `custom_components/**`, any dot-segment, any file the 537 reader's deny floor denies (`search/config_files.py` `_floor_denies`, **verified**) | same |

The write path reuses the 537 reader's path resolution and deny floor, so a
path the reader refuses to open, the writer refuses to write.

### 6.2 Plan, approval, apply (reuse of governed machinery)

- **Plan**: `create_yaml_change_plan` (name tentative; **[JOSH]** if
  different). Immutable; carries the target path, the **hash of the
  pre-image**, the **hash of the candidate**, the **redacted diff**, the
  check results (§7), the risk disclosure (§6.3) and the activation choice
  (§9). It does **not** carry the pre-image bytes (§8).
- **Approval**: hash-bound external approval of the exact plan, as for other
  governed writes (HAMCP-135/155 precedent). Approval is bound to the
  candidate hash and the pre-image hash; either changing invalidates it.
- **Apply**: ordered, stops on the first failure, **single file per plan in
  v1**, no automatic rollback of multi-step plans (the server's stated rule).
- **Concurrency**: the apply re-reads the pre-image hash immediately before
  writing and refuses on mismatch (`pre_image_changed`). There is no
  cross-process lock, so a **residual window** between that read and the write
  is disclosed (other writers: Josh's editor, other add-ons, Core itself for
  `.storage`, which is out of scope).

### 6.3 Risk class and disclosure

ELEVATED_ADMIN, with a standing disclosure: **an invalid or semantically bad
configuration can stop Home Assistant from starting** after the next restart,
and some changes take effect at the next reload. The disclosure is decision
support, not execution authority (AGENTS.md); the gate remains the exact-hash
approval.

## 7. Invariants (reviewable claims)

### 7.1 Secrets are never written or echoed

- `!secret` references are preserved verbatim and never resolved; `secrets.yaml`
  is never read or written (deny floor).
- A candidate containing a **literal credential-shaped value** (the 162/537
  credential-key and decode-then-deny rules) is **refused before approval**
  (`literal_secret_in_candidate`), with the key path but not the value.
- The plan, audit record and approval page carry the **redacted diff** only.
- A pre-existing literal secret in the file is not echoed: the diff shows it as
  a redaction marker. In **Design B** the candidate is built from the on-disk
  bytes and written by Engineering without being returned, so every span the
  change does not touch, secrets included, is **byte-identical** over the
  full text (checked by comparing the unchanged regions of the pre-image and
  the read-back, not only the changed lines). In **Design A** nothing is
  written by Engineering, so the full text is never returned when it would
  contain a literal secret (§5); the caller applies the bounded hunks. Refusal
  applies to values the change *introduces*; a change that would overwrite or
  move an existing literal secret is refused as `secret_span_touched`.
- No part of the design converts an existing literal into a `!secret`
  reference; that is a separate, explicit change the caller asks for and
  creates the secret in `secrets.yaml` themselves.

### 7.2 Parse and structure check by Engineering

Engineering parses the candidate with the same YAML loader semantics as Core
in a **non-resolving mode** (reference tags become markers, no file access, no
environment access). Core's loader is `homeassistant/util/yaml/loader.py`,
which re-exports the external `annotatedyaml` package (**verified**: it imports
`add_constructor` and `secret_yaml` from it); the tag constructors themselves
were **not read** here, so tag handling and duplicate-key behaviour are
**inferred** and the build must read the exact `annotatedyaml` version Core
2026.12.0 pins. The build rejects duplicate keys and the tag classes Core
rejects. **YAML 1.1 semantics are stated**: the 2026-12-02 near-miss involved
an abbreviation (YAML 1.1 reads some unquoted scalars as a different type; the
exact case is HA Admin's record and is not reproduced here). The plan reports
every scalar whose parsed type differs from the old file's type for the same
key, so a retyping is visible before approval.

### 7.3 Configuration check: what is real

**Verified** (Core 2026.12.0): `async_check_ha_config_file(hass)` reads
`hass.config.path("configuration.yaml")` and `Secrets(config_dir)` **from disk**
and has **no candidate-text parameter** (`helpers/check_config.py:151-159`). It
is exposed as REST `POST /api/config/core/check_config`
(`components/config/core.py:30-37`); Engineering already calls it
(`governance/service.py:~1066`, `rest_path("/config/core/check_config")`).
**Verified** (Supervisor 2026.12.0): `POST /core/check` runs
`python3 -m homeassistant -c /config --script check_config` in Core's container
against `/config` on disk (`homeassistant/core.py:867-897`), also with no
candidate parameter.

Therefore a candidate **cannot be checked by Core before it is on disk.** The
guarantee Design B can honestly give is:

> **checked before Engineering reloads or restarts.** The candidate is
> written, Core's check runs, and on failure Engineering attempts to restore
> the pre-image (below) **before it initiates any reload or restart**; the
> activation step is gated on a passing check.

This is a guarantee about **Engineering-initiated activation only**. It is
**not** "checked before written" and it is **not** "checked before it can take
effect". While the candidate is on disk and unchecked, anything else that
reads the disk configuration can activate it: a Core restart for another
reason (a crash, a host reboot), and **any other caller's reload**. A
registered `<domain>.reload` service re-reads the disk configuration
(`helpers/reload.py:26-44` via `async_hass_config_yaml`, `reload.py:191-203`
registers the service), and another add-on, an automation or Josh can call
reloads. Engineering cannot block those. **Restoring the file on disk does not
reverse anything already loaded** in that window: the result reports
"disk restored", never "runtime restored" or "activation prevented". The apply
minimises the window (check immediately after write; restore immediately on
failure) but cannot eliminate it.

**Restoration is guarded, not unconditional.** Before restoring after a failed
check, Engineering re-reads the target and restores **only if** the current
file hash equals the **candidate hash it wrote** (the expected state). If it
differs, another writer changed the file while the check ran: Engineering
**does not overwrite it**, preserves the divergent content as it is, and
returns `recovery_conflict` with the three hashes (pre-image, candidate,
current) and no secret-bearing text. The restore itself writes a temporary
file and renames it, so a reader never sees a partial file. As with the write
(§6.2), there is no cross-process lock, so a **residual window** between the
re-read and the rename remains and is disclosed. A restore that completed is
verified by reading the file back and comparing its hash to the pre-image
hash. The rollback plan of §8 applies the same condition (current hash must
equal the hash the plan recorded). A **staged copy** of the whole configuration tree
checked by a Supervisor or Core check is **not known to exist** at these pins
(**unknown**; none found in the sources read).

### 7.4 Exact read-back

After the write: re-read through the 642 reader; compare the **byte hash** of
the file against the candidate hash; parse; re-run the check. Mismatch is
`readback_mismatch`; the result states which. **Editor requirements** the
build must meet: preserve comments and key order, preserve `!include*` and
`!secret` tags, preserve line endings and the trailing newline, and refuse a
change it cannot make without reformatting unrelated lines.

### 7.5 Plan discipline

Single-file plans only in v1; stop on first failure; no automatic multi-step
rollback; every per-step result is returned; unresolved states are reported,
not guessed.

## 8. Rollback and the pre-image problem

Rollback needs the **pre-image bytes**. A file that holds secrets cannot have
its pre-image in the plan store, the audit record or the approval page. Options
(**[JOSH]**):

| Option | Where the pre-image lives | Failure behaviour |
| --- | --- | --- |
| P1 | 0600 file in the add-on's private `/data`, referenced by hash only | lost if the add-on's data is wiped; restore refuses on hash mismatch |
| P2 | Home Assistant partial backup (Supervisor) taken as the first apply step | restore is a Supervisor action (not available under role `homeassistant`); depends on §649's privilege decision; **available under D50** (`manager`, see Decisions (Josh)) |
| P3 | none: rollback is "Josh restores from backup by hand" | Design A's behaviour |

Recommendation: **P1 for Design B** (self-contained, hash-checked). Encryption
at rest is **not claimed**: the add-on `/data` volume is the trust boundary. Pre-image retention is bounded (for example until the plan is
closed or a stated maximum age) and deletion is audited by hash only.

Rollback is a **governed plan of its own** (restore the pre-image, check,
read back), not an automatic reaction, except for the one in-apply case in §7.3
(guarded restore on failed check, before Engineering initiates any reload or
restart), which is part of the apply and
is reported as such.

## 9. Activation

| Choice | Features-first | Cautious |
| --- | --- | --- |
| Reload/restart after a passing check | the plan may name a domain reload or a restart | write only; reload and restart are **separate governed plans** (existing `controlled_reload` and Core restart) |

Recommendation: cautious. The write and its check are one step; taking effect
is another approval.

## 10. Relationship to the `unique_id` gap (short)

HA Admin's list also carries an E054 note: *YAML-defined entities with no
`unique_id` have no registry entry*, so Engineering's registry-based governance
(rename, area, labels, enable/disable) cannot reach them. A YAML write could
**add a `unique_id`** to a `template:`/`sensor:` entry, which makes it
registry-governable on the next reload. Two cautions:

- Adding `unique_id` **changes the entity's identity in the registry**; the
  entity_id may change or a duplicate appear if a similar entity already
  exists. The plan must list the entities an added `unique_id` would create or
  rename (an **inferred** consequence; not read at these pins).
- This is **one possible use** of the write, not a reason to build it. It does
  not change the build decision.

## 11. Tools

Named changes if built in 2.17 (**tentative**): new `create_yaml_change_plan`
and its apply and rollback legs. `get_recorder_settings` and
`get_configuration_definitions` are unchanged by this design.

## 12. Tests and mutants (class tests first)

Each guard has a mutant that disables it and must fail a test:

1. Secret refusal: drop it; a literal credential in the candidate must fail.
2. Pre-existing secret preserved byte-for-byte over the full text and never
   echoed: an unrelated edit beside a synthetic literal credential leaves the
   credential span identical, exposes it nowhere (plan, audit, approval page,
   response), and invents no `!secret` reference. Design A returns bounded
   hunks that exclude the secret span (or refuses a full replacement), never
   the full text. A mutant that returns full candidate text for such a file, or
   substitutes a reference, must fail.
3. Path allowlist and deny floor: `secrets.yaml`, `.storage`, dot-segments,
   traversal, symlinks, case variants.
4. Pre-image hash re-read before write; mismatch refuses.
5. Config check required; skipping it must fail; a failing check must restore
   the pre-image (when the file still equals the candidate, 5a) **before
   Engineering initiates** any reload or restart.
5a. Guarded restore: an external edit inserted between the candidate write
   and the failed check is **preserved** and reported as `recovery_conflict`;
   the unchanged-candidate case restores and verifies the pre-image hash; a
   mutant that restores without the hash condition must fail the first case.
5b. Activation wording: when an external reload occurs during the check
   window, the result never states that activation was prevented or that
   runtime state was restored merely because the disk restore succeeded; the
   result says "disk restored" only. A mutant that reports "activation
   prevented" on a disk restore must fail.
6. Read-back compares bytes; a mutant comparing parsed values must fail a
   comment-only difference.
7. Approval binds both hashes; changing either invalidates it.
8. Single-file plan; multi-file refused.
9. YAML 1.1 retype report: a scalar whose type changes is listed.
10. No reload or restart reachable from the write plan (cautious activation).
11. Negative reachability: no path writes any file outside the allowlist.

Fixtures are synthetic. No house identifiers, tokens or real file contents.

## 13. What was not checked

- No live Home Assistant. The production Core and Supervisor versions are
  unknown.
- What HAMCP-642 returns beyond the redacted value (source text, positions);
  the neutral redaction module location.
- Whether any Supervisor or Core check accepts a candidate path. None found,
  not proven absent.
- The `unique_id` consequences (§10) were reasoned, not read at the pins.
- Behaviour of `secrets.yaml` and `!env_var` resolution inside the check (the
  check runs with real secrets on disk; the result text is returned redacted,
  and redaction of check output was not designed here — **open**).
- Whether the restore-after-failed-check rename is atomic on the host
  filesystem the add-on sees (a bind-mounted `/config`); inferred, not
  verified.
- Which other callers reload configuration in a real installation; the
  `helpers/reload.py` service registration was read, its callers were not
  enumerated.
- No test was run; this is a design document.

## 14. Notes for the release docs

- No YAML write exists natively; none is added in 2.16. This is a design
  record for the 2.17 sheet.
- The `homeassistant_config` mount stays read-only unless Josh chooses R-a.
- HA Admin's opinion is recorded as context and is not independent.
- The check guarantee is "checked before Engineering reloads or restarts";
  other callers' reloads and restarts are outside Engineering's control, and a
  restore reports "disk restored", never "runtime restored".
