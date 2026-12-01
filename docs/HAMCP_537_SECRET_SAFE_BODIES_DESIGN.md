# HAMCP-537 design: a native secret-safe automation, script and scene body source for `ha_search`

Status: **DESIGN ONLY, revision 3 (repository copy for 2.13.0).** Docs only. Nothing here approves a protected file,
a build, a branch, a pull request, a version change, a release, a deployment or live Home Assistant access.

- **Release.** The build is planned for 2.13.0 (Engineering `2.4.2-beta.17`, the planned version), on
  `release/2.13.0`, not 2.12 as r2 says. Where r2 below says "2.12", read "2.13.0". Section 0.1 lists the other
  corrections found when the design was rechecked against the 2.13.0 base. Where section 0.1 and r2 differ, section
  0.1 holds.
- **r2 is kept as written,** from "Changes in r2" to the end, except that its first status paragraph is replaced by
  this one, and except for the in-place corrections from the Cursor r1 review that section 0.2 lists (sections
  4.3, 7.4, 9.1 and 10.1). Its file and line cites stay pinned to `7d440d17` (r2's basis), so they still name exact
  source. This pull request is r2's Cursor review (D-9), the review r2 has not had yet.
- **Protected files.** Section 6.6's list is still proposed. Section 0.1 item 2 corrects it. No file on it is
  approved; each needs Josh's named OK, by file name.

## 0.1 Revision 3: recheck against the 2.13.0 base

Checked by the author on 2026-11-30 at `origin/main` = `origin/release/2.13.0` =
`3cbbda7f99b86ae6682989c00e846872e7db1b24`, read only. All measurements use synthetic data. The architect reviewed
items 1 to 9 on 2026-11-30 and accepted the recommendations. Josh has not decided them. Item 10 is waiting for
Josh's decision. These are engineering recommendations, not decisions by Josh.

**Cites.** The files the design cites are unchanged since `7d440d17`, apart from the line drift below. The sub-call
path and its reason codes are as section 1 describes. Line drift at `3cbbda7f`:

- `tools/compatibility.py` `get_blueprint`: now `:967-1015`, confinement `:1003-1006`.
- `ha_core_readmission/routes.py` `ha_search`:
  - the core requirements are now `:363-366`, and the comment there now mentions HAMCP-551;
  - the mounted-source entry is `:504-508`;
  - the delegated entry is `:310`.
- `search/core_contracts.py` `MAX_ITEMS`: now `:86`. HAMCP-551 added settings-only domains there. Native search
  still reads only `INPUT_DOMAINS`.
- `hass_mcp_engineering_beta/config.yaml:2`: `2.4.2-beta.16` (r2 cites `beta.15`).

**Corrections and choices** (each lists the features-first option, the cautious option and the recommendation):

1. **Goldens (7.4).** r2 names the wrong generator. `T:generate_hamcp511_parity_goldens.py` is the history-slices
   parity golden and has nothing to do with search. The search goldens are:
   - `D:evidence/hamcp501/f1/body-match-golden.json`, with 228 scores: automation 76, helper 76 and flow 76. It has
     no script or scene cases.
   - `D:evidence/hamcp481/fixtures/component-scoring-golden.json`, for the scorer. That golden does not change.

   Options:
   - Features-first: new HAMCP-537 goldens cover automation, script **and** scene. The f1 golden's bytes stay
     unchanged, and its automation cases become negative pins: no sub-call for automation.
   - Cautious: keep the f1 automation cases as the only automation parity set.

   Recommendation: features-first. Section 7.4's second bullet is withdrawn: the hamcp511 goldens are not touched.
2. **The 6.6 list.** Changes to the proposed list:
   - It is missing two files. Both need text-only edits, so that the runtime catalog and the policy text are true
     after the swap:
     - `capabilities.py`: the `ha_search` entry (`:1187-1194`) says automation, script and scene matches come "only
       through fixed internal ha_search sub-call pages".
     - `providers/routing.py`: the `ha_search` policy scope (`:350`) says the same, and so does the docstring at
       `:638`.

     Features-first: add both to PR 2. Cautious: leave both off the list and open a follow-up row; until it lands,
     two protected files carry stale security text. Recommendation: add both.
   - Two files leave the list:
     - `providers/upstream_reads_9_2_keys.py`, which r2 already says has no change (M-3);
     - `sanitization.py`, because `key_category` can already be imported.
   - Other entries:
     - `search/core_contracts.py` also has a docstring (`:36`) that names the sub-calls.
     - `search/scoring.py` needs only a docstring change (`:37`), and that change is optional.
     - The `tools/search.py` description is at `:60-72`. Its module docstring (`:7`, `:13`) also changes.
3. **The gateway needs no code change.** A disposable dry run at `3cbbda7f` narrowed `subcalls.BUCKETS` to the
   helper bucket and changed nothing else. The derived maps then held only the helper bucket:
   `SEARCH_SUBCALL_BUCKETS` became `{"helper": "helpers"}` and `_SEARCH_PAGE_TYPES` became `{"helpers": "helper"}`.
   `_SEARCH_PAGE_BUCKETS` is a literal, keeps all six buckets and is still the cross-bucket guard.

   Options:
   - Features-first: edit only the docstrings (`:877`, `:4267-4269`), so the security docstrings are true.
   - Cautious: keep the gateway off the list, which leaves those docstrings stale.

   Recommendation: edit the docstrings. Section 6.6's gateway row is replaced by this item.
4. **Image and `CSafeLoader` (6.3).** r2 says the image is Alpine and calls `CSafeLoader` availability unknown. That
   is stale:
   - The Engineering image is built from `python:3.12-slim` (Debian).
   - `hass_mcp_engineering_beta/requirements.lock` pins PyYAML 6.0.2 by exactly two hashes. They match the
     manylinux2014 x86_64 and aarch64 CPython 3.12 wheels.
   - Each of those wheels ships `yaml/_yaml.cpython-312-*.so`, the libyaml binding.
   - The `Dockerfile` installs with `--only-binary` and `--require-hashes`.

   So `CSafeLoader` is in the image, shown by the wheels' identity; no running image was checked.

   Options:
   - Features-first: use `CSafeLoader`, and fall back to `SafeLoader` inside the 10 s deadline.
   - Cautious: require `CSafeLoader`, and report `body_source_failed` if it is absent.

   Recommendation: features-first, plus an exact-image acceptance assertion in PR 2 that `yaml.CSafeLoader` exists.
5. **Per-item node bound (6.3).** UI-shaped synthetic automations measured 10.4 to 11.8 bytes per node, so 20,000
   nodes is about 230 KB of YAML per item. A 60 KB item is 5,556 nodes, 28% of the bound. One synthetic tree had
   124 items in 864 KB: a 7 KB average, with a tail of 30, 45 and 60 KB items. Its largest item had 5,541 nodes, and
   the tree had 74,752 in total.

   Options:
   - Features-first: raise the bound to 50,000. The per-search bound of 1,000,000 nodes still bounds memory.
   - Cautious: keep 20,000.

   Recommendation: keep 20,000 nodes, which is 3.6 times the largest item measured, and raise it only on evidence.
6. **Parse cost (6.3).** Measured on the same synthetic 864 KB tree, Python 3.12, x86_64, best of three runs:
   `CSafeLoader` 0.33 s and `SafeLoader` 1.57 s. r2's 13.56 s figure ran with tracemalloc on.

   A content search parses the tree once, then copies it and walks it. The first build keeps nothing between
   searches.

   Options:
   - Features-first: a per-file memo keyed by `(st_dev, st_ino, st_size, st_mtime_ns)`.
   - Cautious: no cache, as r2 says.

   Recommendation: no cache in PR 2; PR 2's evidence measures the cost.
7. **Pre-build evidence (10.3).** One of the two items has run:
   - The architect arranged a count-only shape read of the live configuration tree, approved by Josh. The architect
     reports it within the 6.3 bounds. Its counts stay in the architect's private record and are not copied into
     this public repository.
   - The mount proof (one live `get_blueprint` success) was not run or rechecked for this revision. This design
     does not claim it. The runtime root probe (3.1) stays either way.
8. **`known_secrets` (4.2).** The widening can be done, following the precedent at
   `E:history_slices/native.py:269-273`. Nothing conflicts with it.
9. **Flow helpers.** For the record, flow helpers stay on the ha-mcp sub-call (8.2). Moving `ha_search` fully off
   ha-mcp needs a later row.
10. **Attribution. Waiting for Josh's decision.** r2 does not cover this. `ha_search` declares the data providers
    `("direct_ha_api", "upstream_read_gateway")` at `tools/search.py:38` and `capabilities.py:256`. There is no
    name for the mounted configuration source.

    Options:
    - Features-first: add a closed name such as `"mounted_configuration"` to the providers and the catalog row.
      Attribution is then exact. This is an additive change to public reply metadata.
    - Cautious: keep the two names, so `metadata["config_bodies"]` is the only signal.

    Recommendation: features-first. Josh decides, because public metadata changes.

**Reviewers stay as D-9 sets them.** This docs pull request is reviewed by Cursor. PR 1, the unwired loader, is
reviewed by Cursor. PR 2, the swap, gets one Codex round. The validation tier is unchanged, except that sub-PRs into
`release/2.13.0` run the Fast checks and CI under the release-base exception.

## 0.2 Corrections from the Cursor r1 review

The Cursor r1 review of this pull request (head `1d0617b7`) found one safety-spec gap and three stale sentences.
The author checked both findings against source at `3cbbda7f` and applied them in place. These are the only
changes to r2's text.

- **F-1, rule K key form (4.3, 9.1).** The configuration read keeps each path key in its canonical form,
  `context_key(key)`: percent-decoded, NFKC and casefolded (`E:providers/upstream_yaml_reader.py:978-985`, used at
  `:1151` and `:1795`). `is_credential_key` and `is_connection_key` expect that form (`:475-490`). On the raw key
  text they miss `Password`, `PIN`, `CODE`, `Passcode`, `URL`, `DbUrl`, `pass%77ord` and full-width `Password`; on
  the canonical form they hold all of them. The author ran this check on the locked environment (Python 3.12). Rule K
  and the reference-name rule now use the read's canonical path keys. This aligns search with what the read already
  withholds: it withholds nothing the read shows.
- **F-2, stale text.** The 0.1 item 1 golden path gains `fixtures/`. Item 7 no longer says both pre-build items ran.
  Sections 7.4 and 10.1 no longer schedule the hamcp511 golden regeneration that item 1 withdraws.

---

Changes in r2. These apply the architect block `release-2120-design-537-decisions.md` (sha256 `a77c55ba4819...`,
2026-11-28). It relays Josh's word, "Approved", given to the architect's revised recommendations for D-1 to D-9. That
approval was relayed by the architect; Josh did not give it in this design session. r1 had sha256 `fa3a49e51149...`.

- **D-1, changed.** `!secret` and `!env_var` reference names are matchable, exactly where a configuration read shows
  them. Values never are, and the `!env_var` default stays withheld (3.2 markers, 3.6 step 3, 4.3 "Reference names",
  5 description, 7.2, 7.3, 9.1, 9.4).
- **D-2.** The A'+ trigger is retired for the three types. Rule K carries the bare `code`/`pin`/`passcode` keys from
  the first build, with no condition on HAMCP-545 (4.3, 4.6).
- **D-3, changed.** A refusal or failure that belongs to one file on the configuration tree skips that file only.
  `body_source_failed` is kept for whole-source failures. Claim N is re-argued for a partial tree. The package-merge
  result with a skipped file is stated. The bounds are resized from a synthetic measurement: 4 MiB per file, 8 MiB
  and 1,000,000 nodes per search (3.2, 3.3, 3.10, 4.2, 4.4, 5, 6.2 to 6.4, 7.2, 7.3, 9.1, 9.2, 9.4).
- **D-5, changed.** No always-on warning. The standing "files as saved" note is a closed, non-warning metadata field
  (5, 6.6, 7.3).
- **D-6, restated.** Not gated on HAMCP-536. Rule K is one function, so the switch to HAMCP-536's rule is one call
  (4.3).
- **D-4, D-8.** As recommended (3.8, 6.1).
- **D-7.** Oracle only; the one-release fallback was not chosen (8.4).
- **D-9, changed.** One Codex round for the feature, on PR 2. Cursor reviews PR 1 and this design's docs PR. The 6.6
  list is proposed, not approved (6.6, 9.5, 10.1).
- **Consistency fixes I found while applying D-1** ("follow what the configuration read shows"), so search is never
  looser than the read:
  - the read's connection-key rule (a container or non-string scalar under a connection key is withheld);
  - the reader's key screen on mapping keys (a failing key withholds its whole mapping);
  - blueprint instance inputs are checked at the written input path as well as the substituted path;
  - the tool description gains a clause about reference names (5).
- **Known secrets.** Reference names and leaves are screened with the same known-secret tuple the governed read uses;
  a build item widens `SearchRuntime.known_secrets` to it. Claim N's statement for asset (iii) is made exact (4.2,
  6.6).
- **New 10.3.** Pre-build evidence the architect is arranging.
- 10.2 records every decision as DECIDED, with its authority. §0, 2.1, 3.1 and §12 are updated to match.

Changes in r1. These answer Cursor design review 1, verdict CHANGES_REQUIRED
(`~/handoffs/architect/reviews/cursor-hass-mcp-admin-design537-r1.md`); r0 had sha256 `8b1979f1...4698`.

- **H-1.** YAML anchor cycles are refused before assembly. The scorer receives only a fresh, finite tree (3.2, 6.3,
  9.1, 9.4).
- **M-1.** Every path check runs on the resolved path, in a fixed order, before the open (6.2, 9.2).
- **M-2.** A blueprint-local refusal is item-level; a failure while assembling the configuration tree stays
  type-level (3.2, 3.6, 3.10, 7.3).
- **M-3.** Row 25 keeps the three bucket names while the helper sub-call exists (6.6, 8.2).
- **M-4.** Logs carry only the closed cause, and the canary also watches logs (4.2, 6.4, 9.2).
- **M-5.** The mount root is probed over the two existing bases, and the chosen base is audited (3.1, 6.2).
- **L-1.** The canary comparison excludes duration (9.2).
- **L-2.** The warning text no longer names reload as the only cause (3.10, 5).
- **L-3.** The helper-parity row is added (7.3).
- **The review's other notes:**
  - a non-`.yaml`/`.yml` `!include` is now on the 7.3 changed list;
  - so is a non-`homeassistant` scene with no registry row;
  - the D-5, D-6 and D-9 recommendations follow the review.
- **My own consistency fixes:**
  - the "removed from the files" freshness row now matches the 3.10 code definitions;
  - the per-search file memo holds bytes, not objects.
- D-1 to D-9 remained open in r1.

- Register: HAMCP-537 (Workstream 2.12.0). Related rows: HAMCP-536 (one shared sensitivity rule), HAMCP-545
  (`key_category` misses bare `code`/`pin` keys).
- Request: architect block `release-2120-design-537-secret-safe-bodies.md`, sha256 `0b73521c6a12...`. Authority quoted
  in that block: Josh, 2026-11-27, "Go on all three" (2.12 prep: design or planning only).
- Decisions: architect block `release-2120-design-537-decisions.md`, sha256 `a77c55ba4819...`. Authority quoted in that
  block: Josh, 2026-11-28, "Approved" (design only; no protected file, build, branch, PR or live HA).
- Basis, checked by me on 2026-11-27 at 22:40 CST:
  - `origin/release/2.11.0` = `7d440d17ad0ed91d02c269789833e885fa6f0ebf`, unchanged at fetch. This is the source basis.
  - `origin/main` = `2e59cf0426f1`.
  - Engineering add-on version label `2.4.2-beta.15` (`hass_mcp_engineering_beta/config.yaml:2`).
- Pinned upstreams, read only, checked by me:
  - Home Assistant Core 2026.11.3: a sparse clone (commit prefix `92da9f15`), plus `scene/__init__.py` and
    `homeassistant/scene.py` extracted with `git show`.
  - annotatedyaml 1.0.2: the wheel, unpacked as untrusted data. I ran nothing from it.
  - ha-mcp 9.2.0 at `51e3aac7`.
  - PyYAML 6.0.2 (`hass_mcp_engineering_beta/requirements.txt:5`).
- Examples are synthetic: no house identifiers, secret names or values.

Cite prefixes:

| Prefix | Location |
|---|---|
| `E:` | `hass_mcp_engineering_beta/ha_mcp_engineering/` at `7d440d17` |
| `T:` | `tests/` at `7d440d17` |
| `D:` | `docs/` at `7d440d17` |
| `Core:` | `homeassistant/` at 2026.11.3 |
| `Scene:` | `homeassistant/components/scene/__init__.py` at 2026.11.3 |
| `HAScene:` | `homeassistant/components/homeassistant/scene.py` at 2026.11.3 |
| `AY:` | `annotatedyaml/` in annotatedyaml 1.0.2 |
| `HM:` | `custom_components/ha_mcp_tools/websocket_api/` in ha-mcp 9.2.0 |

---

## 0. Answer in brief

1. **Source.** Use option (a), refined.
   - **Automation and script bodies.** Engineering reads these from the read-only config mount. It uses its own
     loader, a `yaml.SafeLoader` subclass.
     - `!secret` becomes an opaque reference. `!env_var` becomes an opaque reference too, and its default is
       withheld.
     - The loader never opens `secrets.yaml`/`secrets.yml` and never reads any process environment.
     - It never imports annotatedyaml, because annotatedyaml's `!env_var` would read Engineering's own environment
       (see 2.4).
   - **Scenes.** The scene match corpus needs no file at all. The states Engineering already reads determine it
     (section 3.8).
   - **Rejected options.**
     - (b), the REST config views, fails a whole file on any `!secret` and resolves `!env_var` inside Core. It covers
       only three fixed files.
     - (c), websocket `raw_config` plus a native scrub, would make Engineering hold every secret value, and it still
       cannot scrub `!env_var`.
2. **Coverage.** The source covers:
   - `configuration.yaml`;
   - `automations.yaml` and `scripts.yaml`;
   - every `!include*` tree under the `automation*`/`script*` keys and under `homeassistant.packages`;
   - packages, merged with Core's own rules;
   - UI-created and YAML-defined items;
   - blueprint instances (substituted as Core does).

   Each loaded entity is mapped to one file item by id (automations), by key (scripts) or by a unique alias
   (automations without an id). A loaded entity whose body cannot be read is name-only and counted under a closed
   `not_searched` code. That includes an entity whose item sat in a file the source skipped (D-3, per-file skip). File
   items that are not loaded raise a closed warning.
3. **Secret safety.**
   - The search process never reads a `secrets.yaml` value or any environment value. No such value can therefore
     affect matching, scores, flags, counts, timing, errors or which files are skipped.
   - Reference names are matchable exactly where a configuration read shows them (D-1). Values never are, and the
     `!env_var` default never exists in memory.
   - Literal credentials typed into a body are withheld from matching by the same key and shape rule the
     configuration reads use: today's predicates plus the bare `code`/`pin`/`passcode` keys, and HAMCP-536's shared
     rule when it exists (D-6).
   - Withholding runs once per search, before the query is applied.
4. **Freshness.**
   - Bodies come from the files as saved, not from the loaded configuration. Item-set drift is detected and
     disclosed.
   - Body drift inside an item that has not been reloaded cannot be detected without the resolved `raw_config`. It
     is disclosed in the tool description and in a closed, non-warning metadata field (D-5).
5. **Admission.**
   - No existing reviewed reader covers configuration-tree reads for search. The build adds one pinned, internal,
     mounted read-only source, after the `get_blueprint` precedent:
     - confined to a probed mount root (`/homeassistant`, then `/config`);
     - every path check on the resolved path, then a no-follow open with an fd identity check;
     - a deny floor;
     - alias cycles refused;
     - byte, file, node, depth and time bounds;
     - fail-closed at the narrowest scope: a one-file refusal skips that file (D-3); a blueprint-local refusal is
       item-level; only a whole-source failure is type-level;
     - logs that carry only a closed cause.
   - Section 6.6 lists the protected files a build would touch. The list is proposed, not approved: each file needs
     Josh's named OK when 2.12 opens.
6. **Parity.**
   - Kept: scoring, thresholds, flags, record shapes, ordering, paging and the graph merge.
   - Improved: no resolved secret, no probe race, no sub-call ladder, no ha-mcp dependency for these three types;
     numeric body queries; reference names searchable ("which automations use secret X").
   - Changed: `!secret`/`!env_var` values and credential-keyed leaves are not matchable (reference names are, where a
     configuration read shows them); freshness follows the files; some items are name-only, with disclosure; one odd
     file skips only its own items (D-3).
7. **Retirement.**
   - The automation, script and scene sub-calls go, and so do the helper probes that bracket them.
   - The flow-helper sub-call, its scrub state and its A'+ trigger stay. The S1 b+ invariant "native search reads no
     raw_config" stays and is extended.
8. **Tests.**
   - Unit and property tests for the loader and confinement.
   - Mapping tables.
   - A non-interference canary test: two `secrets.yaml`/environment variants must give identical canonical replies,
     audit fields and log records (duration excluded), with no canary byte anywhere.
   - Anchor-cycle and shared-alias tests with a two-second limit.
   - A differential generator against pinned ha-mcp 9.2.0 plus pinned Core loading, with an expected-difference
     list.
   - A mutation check.
   - Full/Evidence validation.
   - Reviewers (D-9): Cursor on PR 1 (the unwired loader); one Codex round on PR 2 (the swap), high effort,
     read-only, `approval_policy="never"`, with `search/config_files.py` in scope in full; Cursor on this design's
     docs PR.
9. **Size.** L, two PRs. Josh's decisions D-1 to D-9 are taken (section 10.2). Section 10.3 lists the pre-build
   evidence the architect is arranging.

---

## 1. Today (what HAMCP-537 replaces)

### 1.1 How native search gets these bodies today

- Native search reads no automation, script or scene body itself (S1 b+, approved by Josh as relayed by the
  architect, 2026-11-26; `E:search/configs.py:1-33`).
  - For each requested type, the configuration surface runs one delegated sub-call scan per type, through the
    admitted internal ha-mcp route (`E:search/configs.py:426-441`).
  - Row 25 projects every page (`E:providers/upstream_reads_9_2_keys.py:313-327`). Row 25 admits `match_in_config`
    and `score`, never a body.
- The ha-mcp component scores the loaded entities' `raw_config` (`HM:search_config.py:31-112, 114-143`). Core keeps
  that config as loaded, before validation:
  - automations: `Core:components/automation/config.py:98-102`;
  - scripts: `Core:components/script/config.py:111-115`;
  - a blueprint instance's body is substituted (automation `config.py:181-185`, script `config.py:192-196`).

  It therefore carries resolved `!secret` and `!env_var` values.
- ha-mcp scrubs before scoring:
  - It drops a string leaf only when the whole leaf equals a root `secrets.yaml` value.
  - It does not drop keys or non-string scalars.
  - It reloads the secret set on each call (`HM:secrets.py:17-143`, `HM:search.py:311-335`, `HM:search_score.py`).
- Engineering then applies the A'+ trigger and the scrub states:
  - `E:search/subcalls.py:384-406` `body_match_unsafe`;
  - `E:search/subcalls.py:128-142` scrub states and probe size;
  - `E:search/configs.py:416-461`: helper probes before and after the scans; name-only fallback with
    `body_numeric_query`, `body_scrub_degraded` or `body_scrub_unverified`.

### 1.2 Remaining exposure (audit F4)

Audit F4 (`~/handoffs/architect/reviews/cursor-audit-secret-exposure.md`, F4) lists what remains exposed. It is
confirmation only; no body is returned:

- a secret embedded in a longer leaf (a URL or a header);
- a secret used as a key;
- bool, `inf`/`nan` and structured secrets;
- values typed in the UI;
- the probe race, because each ha-mcp call re-reads `secrets.yaml`.

The architect's triage puts F4 on 2.12 as "native secret-safe bodies (already planned as the S1 exit)"
(`~/handoffs/architect/reviews/2026-11-27-cursor-audits-triage.md`, row F4).

Also relevant: `!env_var` values are never scrubbed by ha-mcp. A Core-process environment value placed in a body is
in today's corpus.

---

## 2. Question 1: source options, compared

### 2.1 Summary table

| Criterion | (a) mounted YAML, opaque tags | (b) REST config views | (c) websocket `raw_config` + scrub |
|---|---|---|---|
| Engineering holds secret values | **No**. Never opens `secrets.yaml` | No | **Yes**. Must read every `secrets.yaml` (root and nested) |
| `!env_var` | Opaque marker; default withheld | Resolved **in Core's process** (AY `_env_var_yaml`, `AY:loader.py:342-352`) and returned | Resolved in Core; Engineering cannot know the value, so it cannot scrub it |
| A file containing `!secret` | Read; tag kept opaque | **Whole file fails** ("Secrets not supported in this YAML file", `AY:loader.py:355-360`) | Read (resolved) |
| Coverage | All include trees and packages; id-less items | Only `automations.yaml`/`scripts.yaml`/`scenes.yaml`, per item id | Loaded entities only (complete) |
| Blueprint instances | Substituted natively, as Core does | Instance only (unsubstituted) | Substituted (by Core) |
| Freshness | Files as saved | Files as saved | Loaded config (exact) |
| Authority needed | New mounted read-only source (6.1) | Admin REST (`@require_admin`, `Core:components/config/view.py:85-96`); a configuration-read profile | `automation/config` and `script/config` websocket reads (admin, `Core:components/automation/__init__.py:210-229`); a raw-body read native search has never held |
| Failure mode | Per-file skip to name-only, counted; type-level only for whole-source failures (3.10) | Per file | Race between Core's load-time values and the current file's values |
| ha-mcp dependency | None | None | None |

### 2.2 (b) REST config views: rejected

- **What the view does.** `EditKeyBasedConfigView.get` (`Core:components/config/view.py:85-96`) reads the file
  through `read_config` (`:161-165`). That calls `_read` = `load_yaml(path)` with no `Secrets` object
  (`:244-249`). annotatedyaml's `secret_yaml` then raises when `loader.secrets is None` (`AY:loader.py:355-360`).
- **Consequences:**
  - Any one `!secret` anywhere in `automations.yaml` makes every automation in that file unreadable through the
    view.
  - `!env_var` is still resolved, in Core's environment (`AY:loader.py:342-352`). The view would return an
    environment value: a new exposure.
  - The view is per fixed file and per id (`AUTOMATION_CONFIG_PATH`, `Core:config.py:45`). It cannot read
    packages, `!include_dir_*` trees, YAML-only items in `configuration.yaml`, or id-less items.
  - It needs an admin REST profile, per item.
  - Cursor's F1/F2 re-check confirmed the "no Secrets" fact by running the pinned library (triage, "Cursor's
    independent check of F1/F2").

### 2.3 (c) websocket `raw_config` plus a native scrub: rejected

- **To scrub, Engineering must hold every value.** It would have to read `secrets.yaml` itself.
  - Core resolves `!secret` by walking from the requesting file's directory up to the config root. A nested
    `secrets.yaml` therefore applies (`AY:loader.py:49-73`).
  - So Engineering would hold every secret in memory on every search. That is the opposite of the goal.
- **The scrub is unsound even then:**
  - Values Core resolved at load time can differ from the file's current values (an edit not yet reloaded). The
    scrub would miss the old values. This is F4's probe race in another form.
  - Secrets can be non-string or structured; `Secrets.get` returns whatever the YAML holds (`AY:loader.py:49-73`).
  - Secrets can be embedded in longer leaves, or used as keys.
  - `!env_var` values live in Core's process environment. They are not observable from Engineering, so they are
    not scrubbable.
- I found no safe variant. A "scrub by normalized value, including substrings, from one snapshot" (F4's fix text)
  still needs Engineering to hold the values, and still misses environment values.

### 2.4 (a) mounted YAML with opaque tags: recommended

- **The mount already exists.** The add-on maps `homeassistant_config:ro` (`hass_mcp_engineering_beta/config.yaml:20-21`).
  Two tools already read it:
  - `get_blueprint`, under the reviewed `mounted_read_only_source` basis (`E:ha_core_readmission/routes.py:437,
    479-483`; `E:tools/compatibility.py:857, 877-902`);
  - the dependency index's `BlueprintLoader` (`E:dependency/provider.py:2165-2196`, with byte and node bounds at
    `:128-131`).
- **Why our own loader, and never annotatedyaml:**
  - annotatedyaml's `!env_var` constructor calls `os.getenv`/`os.environ` in the loading process
    (`AY:loader.py:342-352`). Inside Engineering, that is Engineering's environment, which holds its Supervisor
    token and other add-on credentials.
  - Its `Secrets` class opens `secrets.yaml` (`AY:loader.py:75-105`).
  - Reproducing its semantics with our own constructors (section 3.2) costs little, and it keeps both reads out of
    the process by construction.
- **Precedent for opaque tags.** `providers/upstream_yaml_reader.py` already treats `!secret`/`!env_var` as
  reference markers whose values and defaults are never returned (`E:providers/upstream_yaml_reader.py:139`,
  `:1311-1320`). Its preserved-tag set is `E:...:1487-1492`. That reader reads through the upstream tool, not the
  mount. We reuse its tag rules, its L2 deny floor (`:244-261`) and `is_credential_key` (`:475`), not its transport.

### 2.5 Refinement (d): scenes from state attributes, no file

The ha-mcp scene corpus is only `id`, `name`, `icon` and the sorted entity-id keys of the scene's states. It never
includes target states (`HM:search_config.py:145-187`, `_scene_match_corpus`). Core exposes exactly these on every
`HomeAssistantScene` state:

- the `entity_id` attribute, `list(scene_config.states)`;
- the `id` attribute, when `unique_id` is set;
- `name` and `icon` from `scene_config` (`HAScene:371-386`, `:356-372`).

`StateRows` already holds every state's attributes (`E:search/entities.py:327-351`; `ROW_FIELDS["states"]`,
`E:search/core_contracts.py:157-158`). Section 3.8 has the details. This needs no new read, no mapping and no
`scenes.yaml`. It also covers `scene.create` scenes (`HAScene:252-279`). The file route could not cover those.

---

## 3. Question 2: coverage of option (a)

### 3.1 Scope of files read

- **Root.** `<mount>/configuration.yaml`. `<mount>` is found by a probe (6.2) over the two bases the existing mounted
  readers use, in their order: `/homeassistant`, then `/config` (`E:tools/compatibility.py:857`,
  `E:dependency/provider.py:2174`).
  - **What is established.** The add-on maps only `homeassistant_config:ro`
    (`hass_mcp_engineering_beta/config.yaml:20-21`).
  - **What is not.** The path Supervisor mounts it at is not established by any source cited here.
    `D:HAMCP_196_ADDON_PERMISSIONS_REVIEW.md:143-148` records `/homeassistant` as "unverified, memory" and calls the
    `/config` fallback unmatched to the current manifest.
  - **Build item.** Cite the Supervisor source that maps `homeassistant_config` for the Supervisor version 2.12
    supports. The probe stays as the runtime check either way.
  - **If the probe finds no base,** both types fail closed (`body_source_failed`). That is safe, but it disables the
    feature.
  - **Pre-build proof (10.3).** `get_blueprint` reads the same mount. One live `get_blueprint` success in the 2.11.0
    installed acceptance proves the root before the build; the architect is arranging it.
- **Domains.** Top-level keys whose `domain_key` is `automation` or `script`, labels included (`automation`,
  `automation extra`). `domain_key` is `Core:helpers/config_validation.py:382`; selection is
  `extract_domain_configs`, `Core:config.py:1051-1062`.
- **Packages.** `homeassistant: packages:` (`merge_packages_config`, `Core:config.py:667-797`).
- **Lazy includes.**
  - A `!include*` node is constructed as an unresolved `IncludeRef`, with no I/O.
  - The assembler resolves an `IncludeRef` only on these paths:
    - `root → homeassistant → packages → each package → automation*/script* keys`;
    - `root → automation*/script* keys`;
    - anywhere inside a selected automation or script subtree.
  - A `sensor: !include sensors.yaml` is never opened.
- **Blueprints.** `<mount>/blueprints/automation/<path>` and `<mount>/blueprints/script/<path>`, only for the
  `use_blueprint.path` of a selected item (3.6).
- **Never opened:**
  - `secrets.yaml` and `secrets.yml` in any directory, whether named directly or reached through a symlink with a
    different name;
  - `.storage/`;
  - any path outside `<mount>`;
  - any file whose written or resolved name is not `.yaml`/`.yml`;
  - the deny floor (6.2).

Synthetic example:

```yaml
# configuration.yaml (synthetic)
homeassistant:
  packages: !include_dir_named packages
http:
  ssl_key: !secret example_tls_key        # never followed, never resolved
automation: !include automations.yaml
automation extra: !include_dir_merge_list automations/
script: !include scripts.yaml
sensor: !include sensors.yaml              # not on a selected path: never opened
```

### 3.2 Loader specification (`search/config_files.py`, new)

The base is `yaml.CSafeLoader` when it is available, otherwise `yaml.SafeLoader`. Both use the same Python
constructors; annotatedyaml makes the same choice (`AY:loader.py:16, 125-150, 194-208`). A test pins equivalence on
the fixture set.

**Scalars and mappings: YAML 1.1 SafeLoader semantics, as Core.**

- Duplicate mapping keys: the last one wins, as in annotatedyaml (`AY:constructors.py:20-71`, which warns and then
  builds the dict from all pairs).
- Merge keys (`<<`) are honored, through the inherited `flatten_mapping`.
- An unhashable key is a parse failure (`AY:constructors.py:42-55`).

**Anchors and aliases (H-1).**

- **The hazard.** Both `yaml.SafeLoader` and `yaml.CSafeLoader` return the anchored object itself for an alias.
  - A shared alias is therefore one object reached by two paths.
  - A recursive alias is a real cycle: `a: &x {self: *x}` gives `c["a"]["self"] is c["a"]`. I checked this with
    PyYAML 6.0.2 under both loaders, and the reviewer did too.
  - The unchanged scorer walks values with no identity check (`E:search/scoring.py:319-351`), so it never ends on a
    cycle.
  - Today's bodies arrive as JSON, which cannot hold a cycle.
- **The cycle check.**
  - When it runs: right after each `yaml.load`, before the document enters include resolution, package merge or
    blueprint substitution. Each of those walks the document.
  - How it works: an iterative three-colour depth-first walk keyed on object identity. Its cost is linear in the
    number of objects, so a diamond costs no more than its objects.
  - A cycle in `configuration.yaml` itself is a whole-source failure: `body_source_failed` for both types (internal
    cause `alias_cycle`).
  - A cycle in any other configuration-tree file (an include, a walked file or a package file) skips that file only
    (D-3, below). Its items are absent, so their loaded entities are name-only and counted under `body_not_read`.
  - A cycle in a blueprint file is a blueprint-local refusal: `body_not_read` for each item that uses the blueprint
    (3.6).
  - Shared nodes without a cycle are allowed, as in Core.
- **The scorer sees only a fresh, finite tree.**
  - The corpus builder (4.3) copies each item into new containers. That expands every shared alias, as JSON does
    today, so a diamond's text matches as the unaliased text would.
  - It counts every visit, not every object, against the per-item and per-search node bounds (6.3). An alias bomb,
    with few objects and exponential paths, trips the per-item bound and fails closed: that item is name-only and
    counted under `body_not_read`. Copying stops at the bound, so the bomb is never expanded further. If the
    per-search bound trips first, both types are `body_source_failed`.
  - The scorer receives only the builder's output. That output has no shared container and no cycle, and holds at
    most the bounded node count.
- **The per-search file memo holds bytes, not objects.** Each include constructs its own objects, so an include used
  twice does not create shared nodes across files. Every parse counts against the byte bounds.

**Tag constructors.** The set is closed. Any other tag, including Python tags, is a parse failure.

| Tag | Constructs | I/O |
|---|---|---|
| `!secret NAME` | `SecretRef(name)`; the name is the scalar text after the tag, as written | none |
| `!env_var NAME [DEFAULT]` | `EnvRef(name)`; the default text is discarded at construction, and no "had a default" flag is kept | none; never reads any environment |
| `!input NAME` (blueprint files only) | `InputRef(name)` | none |
| `!include F` | `IncludeRef("file", F, including_path)` | resolved lazily (below) |
| `!include_dir_list D`, `!include_dir_named D`, `!include_dir_merge_list D`, `!include_dir_merge_named D` | `IncludeRef(kind, D, including_path)` | resolved lazily |

Markers are frozen, slotted, hashable classes, minted only by the loader (cf. `ReferenceMarker`,
`E:providers/upstream_yaml_reader.py:1311-1320`). A `SecretRef` or `EnvRef` contributes at most its name to the
corpus, and only where a configuration read would show that name (D-1, 4.3 "Reference names"). An `InputRef` or
`IncludeRef` contributes no text. The assembler replaces a skipped include with an internal `SkippedRef` (below);
`SkippedRef` never reaches the corpus builder.

**Include resolution.** These mirror annotatedyaml, except for confinement:

- `!include F`:
  - The path is relative to the including file's directory (`AY:loader.py:242-258`).
  - An empty file is an empty mapping.
  - A missing file fails Core's whole config load (`AY:loader.py:257-258`). Here it skips that include only (D-3,
    below); `configuration.yaml` itself missing is a whole-source failure.
- Directory includes:
  - Recursive walk; hidden files and directories are skipped (`AY:loader.py:261-273`).
  - Basenames are sorted within each directory.
  - Pattern `*.yaml` only (`.yml` is not matched).
  - `secrets.yaml` is skipped before any open (`AY:loader.py:283, 302, 319, 333`).
- The four directory forms:
  - `named`: a basename-to-content mapping; an empty file is an empty mapping; a later duplicate name wins
    (`AY:loader.py:276-292`);
  - `merge_named`: a dict update of mapping files (`:295-309`);
  - `list`: one entry per non-empty file (`:312-323`);
  - `merge_list`: extends with list files (`:326-339`).
- **Order caveat.** annotatedyaml walks directories in `os.walk` order. Subdirectory order is filesystem order, not
  sorted. Order affects only list positions and last-wins merges. Neither changes a score, except the automation
  `list_no` name of an id-less, alias-less item, which section 3.9 treats as unmappable anyway.
- **Failure scopes (M-2, D-3).** The configuration tree is `configuration.yaml`, packages, and the selected
  `automation*`/`script*` subtrees. Each failure has the narrowest scope that contains it.
  - **Whole source: type-level `body_source_failed`** for automation and script both (scenes come from states and
    are unaffected). The causes:
    - no mount root (3.1, 6.2);
    - `configuration.yaml` itself refused, missing, unreadable, over the per-file byte bound, unparsable (including
      an unknown tag) or cyclic;
    - any per-search bound: bytes, files, corpus nodes or items (6.3);
    - the deadline.
  - **One file: per-file skip.** The file is any other configuration-tree file: an `!include` target, a file found by
    a directory walk, or a package file. A refusal or failure that belongs to that file skips it and nothing else.
    The causes:
    - the secrets basename, written or resolved;
    - confinement (the resolved path is outside `root`);
    - the extension, including a non-`.yaml`/`.yml` target, which Core would accept (7.3);
    - the deny floor;
    - a failed open or identity check (missing, not regular, `O_NOFOLLOW`, the `/proc/self/fd` check, `/proc`
      unavailable);
    - the per-file byte bound;
    - a parse error (an unknown tag, invalid UTF-8, an unhashable key) or an alias cycle in that file;
    - an include deeper than the depth bound, or an include that would close an include cycle.
  - **What a skip does.** The assembler replaces the skipped `IncludeRef` with `SkippedRef`, which reads as absent:
    - **An include that supplies items** (`automation: !include automations.yaml`, a file in an
      `!include_dir_merge_list` walk, a package file): those items do not exist. Directory results are built from
      the remaining files, in the same sorted order. Their loaded entities match no file item, so they are name-only
      and counted under `body_not_read` (3.9, 3.10).
    - **An include inside one item** (for example `actions: !include actions/morning.yaml`): that item is name-only
      and counted under `body_not_read`. No item is searched with a hole in its body.
    - The skipped file's children are never opened, because its content was never parsed.
    - The audit records the number of skipped files per closed cause (6.4), never a path or name.
  - **A blueprint file and its own includes.** Unchanged; the 3.6 rules apply:
    - a Core-equivalent failure gives the instance corpus;
    - an Engineering-only refusal is item-level (`body_not_read`).
  - A blueprint never fails a whole type, and a blueprint-local refusal never skips a configuration-tree file.

### 3.3 Packages

This is a port of `merge_packages_config` (`Core:config.py:667-797`) for the two selected domains only:

- **automation, list merge.**
  - `PACKAGE_MERGE_HINT = "list"` (`Core:components/automation/config.py:44`).
  - `config[comp_name] = remove_falsy(EnsureList(existing) + EnsureList(package))` (`Core:config.py:745-750`).
  - The merge is keyed by the raw `comp_name`, label included.
- **script, dict merge.**
  - `PACKAGE_MERGE_HINT = "dict"` (`Core:components/script/config.py:51`).
  - This is a port of `_recursive_merge` (`Core:config.py:645-665`). Same-key script bodies merge recursively.
  - A scalar collision returns the duplicate key. Core logs it and keeps the partial merge (`Core:config.py:786-794`).
    The port does the same, quirks included.
- **Invalid packages.** A package that is not a mapping, or a comp value of the wrong kind, is skipped, as Core
  skips it (`Core:config.py:696-700, 760-784`).
- **A skipped package file (D-3).** The package is absent, as if its file did not exist. Core instead fails the whole
  config load, so no Core result exists to match; these rules define ours. The other packages merge in the same
  order (the `packages` mapping order; for `!include_dir_named`, the sorted basenames of the walk).
  - **automation (list merge).** The skipped package's items are absent. The other items keep their relative
    order. Each loaded entity whose item was in the skipped file matches no file item, so it is name-only and counted
    under `body_not_read` (3.9). Positions shift, which affects only the `automation N` name of an id-less,
    alias-less item, already unmappable (3.9).
  - **script (dict merge), one key per file.** A script whose key is only in the skipped file is absent; its
    entity is name-only and counted.
  - **script, one key split across files.** `_recursive_merge` merges same-key script bodies
    (`Core:config.py:645-665`). If one part is in a skipped file, the script is searched with the part that was
    read. The skip cannot see which keys the skipped file held, because that file was never parsed. This is a
    disclosed 7.3 row: a split script definition is rare.
  - **The scalar-collision quirk.** Core stops merging a package's comp at the first scalar key that is already set
    (`Core:config.py:660-662`) and keeps the partial merge. When the earlier setter was in a skipped file, the
    later value is set instead, and the later keys of that package merge too. A value Core dropped can then be
    matched. It is author text from a file the search may read, subject to rule K like any other leaf (4.3), so this
    is a parity issue, not an exposure. It is a disclosed 7.3 row.
  - **A duplicate `id` across a skipped and a read file.** Core's duplicate (two items, one id) is invisible here,
    because the skipped copy was never parsed. The read copy maps to the loaded entity, which may be the other copy's
    entity. The body searched is then the read copy's. This is author text, and it is a disclosed 7.3 row.
  - None of these outcomes depends on a value: which file is skipped depends only on names, structure and sizes
    (4.2).

Golden tests generate expected results by running these Core functions on synthetic trees (8.3). The skipped-file
cases have no Core result; their expected results come from running the same Core functions on the tree with the
skipped file removed.

### 3.4 Items

- **Automations.** The concatenated lists of every `automation*` key, in config-key order (`config_per_platform`,
  `Core:config.py:996`; `Core:components/automation/config.py:318-337`). Each item is a mapping. A non-mapping item
  is skipped. Core drops it too: it has no entity.
- **Scripts.** The merged mapping of every `script*` key. Each key is one script (`Core:components/script/config.py`).

### 3.5 UI-created versus YAML-defined items

- UI-created automations, scripts and scenes are written to `automations.yaml`, `scripts.yaml` and `scenes.yaml` by
  the config views. The automation view is registered with a reload hook (`Core:components/config/automation.py:18-50`).
  The script and scene views are analogous.
- UI items always carry an `id` (automation) or a key (script). Both are mapped directly.
- YAML-defined items live anywhere in the include and package tree. An automation may lack an `id`. Both kinds pass
  through the same loader and the same mapping.

### 3.6 Blueprint instances

An item with `use_blueprint` is substituted as Core substitutes it:

- automations: `Core:components/automation/config.py:164-197`;
- scripts: `Core:components/script/config.py:175-210`;
- substitution: `Core:components/blueprint/models.py:180-213`; the `substitute` walk is `AY:input.py:43-56`.

Steps:

1. **Load the blueprint.** The file is `<mount>/blueprints/<domain>/<use_blueprint.path>`. Confinement follows
   `get_blueprint` (`E:tools/compatibility.py:891-899`), with the same loader, plus `!input`.
   - Its `!include`s are followed inside `blueprints/<domain>/` only.
   - Core has no such limit: it follows a blueprint `!include` relative to the blueprint file, anywhere
     (`AY:loader.py:251-253`). This stricter bound is an Engineering-only refusal (step 5) and a disclosed 7.3 row.
2. **Validate as Core does.**
   - The mapping has a `blueprint` key whose `domain` matches.
   - Inputs, section-nested ones included, are flattened as `Blueprint.inputs` does.
   - `inputs_with_default` applies defaults and hidden-field defaults (`Core:components/blueprint/models.py:170-192`).
   - A missing input is a failure (`:194-200`).
3. **Combine.** `combined = {**substitute(blueprint_data, inputs), **instance}`, then remove `use_blueprint` and
   `blueprint` (`:202-213`). A `SecretRef` or `EnvRef` in an instance input is substituted as the marker, never
   resolved. Rule K and the reference-name rule are applied to instance inputs at their written paths before
   substitution, and to the combined item after it (4.3 "Reference names"); a leaf withheld at either path stays
   withheld.
4. **Core-equivalent failure.** If Core would fail the blueprint, the corpus is the instance item itself. That is
   Core's `_minimal_config` `raw_config` (`Core:components/automation/config.py:98-102, 148-159, 172-176, 186-197`).
   Core fails when:
   - the file is missing or not a mapping;
   - the YAML is invalid;
   - the blueprint contains a `!secret`, because Core loads blueprints without `Secrets`
     (`Core:components/blueprint/models.py:252-262`) and `AY:loader.py:355-360` raises;
   - the domain does not match;
   - an input is missing or undefined.
5. **Engineering-only refusal, item-level (M-2).** None of these is a Core outcome:
   - an include outside `blueprints/<domain>/`;
   - a deny-floor hit or an open refusal (6.2) inside the blueprint or its includes;
   - an alias cycle in the blueprint;
   - the per-file byte bound or the per-item node bound reached by blueprint content.

   Each item using that blueprint is name-only and counted under `body_not_read` (3.10). The type's other items keep
   their bodies. The per-search bounds and the deadline (6.3) stay type-level even when blueprint content reaches
   them, because they bound the whole search.

Residual: `blueprint.homeassistant.min_version` is not checked against the running Core version. A blueprint that
Core refuses for its version would be substituted here. This is disclosed as a "changed (edge)" parity row (7.3).

### 3.7 Items defined by integrations

- **Automations and scripts.** All `automation.*` and `script.*` entities come from the automation and script
  integrations. Every loaded one is a candidate for a file item.
- **Scenes.** Scenes from other integrations have no `scene_config`; their registry rows have
  `platform != "homeassistant"`. ha-mcp scores them by name only (`HM:search_config.py:126-131`, where the corpus is
  `None`). Native does the same, with no reason code: no body exists, so nothing is withheld.

### 3.8 Scenes: the corpus from state attributes

For each `scene.*` state row whose scene is a `HomeAssistantScene` (3.7), the corpus is:

| ha-mcp corpus key (`HM:search_config.py:166-187`) | Native source | Equal when |
|---|---|---|
| `id` = `str(unique_id or config id)` | state attribute `id` (`HAScene:371-386`; present iff `unique_id` is not None) | always |
| `name` = `scene_config.name` | entity-registry `original_name` when a registry row exists; otherwise the state `friendly_name` (no registry override is possible without a unique id) | always, for a fresh registry row |
| `icon` = `scene_config.icon` | state attribute `icon` | unless a registry icon override exists (disclosed, 7.3) |
| `entities` = sorted `states` keys | `sorted(state attribute entity_id)` | always |

**Which scene rows qualify:**

- A row is a `HomeAssistantScene` when it has a registry row with `platform == "homeassistant"`.
- A row with no registry row also qualifies when its `entity_id` attribute is a list of strings. That covers id-less
  YAML scenes and `scene.create` scenes.
  - It also admits a scene from another integration that has no registry row but has such an attribute. ha-mcp
    scores that scene by name only.
  - Its corpus is still only `id`, `name`, `icon` and the entity ids, all from its own state, so no new kind of data
    enters. This is a disclosed 7.3 row.
- A qualifying row whose attributes have the wrong shape is name-only, counted under `body_not_read`.

**Safety.**

- Every field above is already in the states read native search holds, and the entity surface already uses and
  shows it.
- No target state or attribute value of a scene enters the corpus, so a `!secret` used as a target value cannot be
  matched.
- A `!secret` used as a scene `name` is already public as the state's `friendly_name`. This adds no new exposure.

`scenes.yaml` is therefore never read. Decision D-4 confirms this choice.

### 3.9 Mapping loaded entities to file items

The universe of rows is unchanged: the loaded entities of each type. They are the `StateRows` rows of the domain.
That is the same set as `hass.data[domain].entities`: Unavailable automations have a state, and disabled entities
have neither. Each loaded entity gets a body from exactly one file item, or it is name-only.

| Type | Key | How the entity is found | Not mappable |
|---|---|---|---|
| automation with `id` | `id` = `unique_id` (`Core:components/automation/entity.py:159, 303`) | registry row (`platform == "automation"`, `unique_id`) → `entity_id`; else the state row whose capability attribute `id` equals it (`entity.py:93-96`) | the same `id` on two or more file items: all are unmappable, and the loaded entity is name-only |
| automation without `id` | `alias` | exactly one loaded automation with no `id` attribute whose `friendly_name` equals the alias (`util.py:85-89`: name = alias), and the alias is unique among id-less file items | duplicate or missing alias; an alias-less item, whose `automation N` name depends on the merged list position (`util.py:62`) |
| script | key = `unique_id` (`Core:components/script/entity.py:131, 254`) | registry row (`platform == "script"`) → `entity_id`; else the state row `script.<key>` | never (keys are unique after the merge) |
| scene | the entity itself | 3.8 | malformed attributes |

**Name used for the name tier and `friendly_name`.**

- When a registry row exists: the registry `original_name`, the entity's own name, which the component scores
  (`HM:search_config.py:114-143` uses `entity.name`).
- Otherwise: the state `friendly_name`.

This keeps the name tier identical whether a body is read or not.

### 3.10 Reporting: closed codes, never silent

| Code | Reason / channel | Count | When |
|---|---|---|---|
| `body_source_failed` | `not_searched`, per type (automation, script) | `null` | A whole-source failure (3.2 "Failure scopes"; D-3): no mount base found; `configuration.yaml` itself refused, missing, unreadable, over the per-file byte bound, unparsable or cyclic; any per-search bound (bytes, files, corpus nodes, items); or the deadline. Every row of the type is name-only (today's `_name_only`, `E:search/configs.py:354-366`). A refusal or failure that belongs to one other file is never this code; it skips that file. |
| `body_not_read` | `not_searched`, per type (automation, script, scene) | integer | Loaded entities of the type that are name-only while the type's source was read. Causes: the item was in a skipped file, or contains a skipped include (3.2, D-3); the entity could not be tied to exactly one file item (3.9); the item reached the per-item node bound (6.3); its blueprint hit an Engineering-only refusal (3.6 step 5); or (scenes) its attributes are malformed. The type's other rows keep their bodies. |
| `config_files_differ` | closed warning (`E:search/reply.py:114-118` `WARNING_CODES`) | n/a | File items that map to no loaded entity. Causes include an item added but not reloaded, an item Core rejected, a duplicate id and an alias that matches no entity. Section 5 has the text. |
| `config_bodies: "files_as_saved"` | closed reply `metadata` field, not a warning and not a reason (D-5, section 5) | n/a | Present whenever an automation or script body was searched from the files. It marks the standing limit that bodies are the files as saved. Absent otherwise. |

The internal cause of `body_source_failed`, and the number of skipped files per closed cause, go into the audit record
from closed internal enums. Neither goes into the reply. Paths, file names and parser messages are never returned,
audited or logged (6.4).

---

## 4. Question 3: secret-safety argument

### 4.1 Assets

- (i) Every `secrets.yaml` value, root or nested.
- (ii) Values in Core's process environment, reached through `!env_var`.
- (iii) Engineering's own environment: the Supervisor token and other add-on credentials.
- (iv) Literal credentials typed into a body.

### 4.2 Claim N: non-interference for (i) to (iii)

During a search, the Engineering process reads no byte of any `secrets.yaml`/`secrets.yml` and no environment value.
Every observable output is therefore a function of inputs that contain none of (i) to (iii). The observables are:

- which rows match, and their `score`, `match_in_name`, `match_in_config` and `match_in_references`;
- counts and reason codes;
- errors, audit fields and timing;
- log records the add-on writes (M-4). They are assistant-visible: `get_incident_logs` reads `addon:self`
  (`E:tools/incident_logs.py:27-49`). Its credential screen is not the configuration-read rule, so the source must
  log no content at all (6.4).

The mechanism, by construction:

1. **No secret is opened.**
   - The open helper refuses a basename of `secrets.yaml`/`secrets.yml` in any directory, before `open`. It checks
     both the written name and the resolved path (6.2 order, M-1), so a symlink `extra.yaml` → `secrets.yaml` is
     refused too.
   - Directory walks drop those names before they become candidates (as `AY:loader.py:283, 302, 319, 333` do). They
     are not counted, as in Core.
   - An explicit `!include secrets.yaml`, or a symlink to it, on the configuration tree skips that one include
     (D-3, 3.2). The written name is refused before any system call; the resolved name is refused after `realpath`
     and before `open` or `fstat` (6.2 order). Core would resolve it as configuration; the skip is counted under
     `body_not_read`, so it is disclosed, not silent.
2. **No environment is read.**
   - `!env_var` constructs `EnvRef(name)`. The default text is dropped inside the constructor and never stored.
   - The module imports no environment accessor, no annotatedyaml and no `homeassistant`.
3. **No resolved body is read.** Native search still reads no `automation/config`, `script/config` or `scene/config`
   (the S1 b+ invariant, `T:test_hamcp481_native_search_engine.py:697-740`, which is kept and extended).

**A partial tree (D-3).** Per-file skipping adds one observable: which files are skipped, through the
`body_not_read` count, the rows that turn name-only, and the audit's per-cause skip counts. The skip set is a function
of these inputs only:

- written and resolved names (the secrets basename, confinement, the extension, the deny floor, depth and cycles);
- file type and identity (`O_NOFOLLOW`, `S_ISREG`, the `/proc/self/fd` check);
- file sizes (the per-file byte bound, read from `fstat` of a file that is not a secrets file);
- the YAML structure of files that are not secrets files (parse errors, alias cycles).

None of these inputs is a value from (i) or (ii):

- A secrets file is refused by name before it is opened, so its size, type and content never enter the set.
- A `SecretRef` or `EnvRef` is never resolved, so no value decides a parse, a structure or an include target.
- An `!include` target is the written scalar after the tag. A target written as `!secret` or `!env_var` is not a
  path; it is a parse failure of the including file, decided by structure alone.
- The deny floor and the extension check read only the path text.

The canary test (9.2) varies (i) and (ii) over a tree that contains skipped files, and requires identical skip counts.

**Asset (iii), exactly.** Engineering's own credentials are already in process memory: the settings hold them, and
native search passes `SearchRuntime.known_secrets` to the engine and reply builder today (`E:tools/search.py:84-91,
127`). The source never reads the environment for them. The corpus filter compares text against the known-secret
tuple, the same tuple the governed read uses (`E:providers/upstream_read_gateway.py:1345-1355`; build item: widen
`SearchRuntime.known_secrets` to that tuple, 6.6). A leaf or a reference name is withheld only when its own text
contains one of those values (the reader's `screen`, `E:providers/upstream_yaml_reader.py:905-962`). So:

- For configuration files that contain no copy of a (iii) value, every observable is identical across (iii)
  variants.
- A file that holds a copy of a (iii) value holds a literal credential: that is asset (iv), and it is withheld as the
  configuration read withholds it.

Timing follows from claim N: data that is never read cannot modulate any time. For (iii), the comparison cost depends
on the tuple's lengths, which are fixed per process, as in the governed read today.

### 4.3 What is matched and what is withheld

The corpus builder converts each item into a scorer-ready tree, once per search, before the query is looked at.

- The tree holds only `str` keys and these leaves: `str`, `int`, `float`, `bool`, `None`, date and time.
- It is built from new containers, with no shared node and no cycle, and its size is bounded (3.2 "Anchors and
  aliases", 6.3).

| Element | Corpus | Notes |
|---|---|---|
| mapping keys (strings) | **matched** | Parity: `_collect_string_leaves` collects every key (`E:search/scoring.py:337-351`) |
| scalar leaves | **matched** | `str()` of non-strings, as today (`E:search/scoring.py:319-334`) |
| `SecretRef` leaf | the **name** is matched where a configuration read shows it; otherwise withheld (`None`, which both walks skip) | D-1; "Reference names", below. The value is never read |
| `EnvRef` leaf | the **name** is matched where a configuration read shows it; otherwise withheld | D-1. The default never exists in memory, and whether one was written is not recorded |
| marker as a mapping key | key **withheld**; its value is still walked | The builder moves that value under an anonymous list node, so no key text exists. The read mints references only for values |
| scalar under a credential key | **withheld** | Rule K, below |
| credential-shaped string | **withheld** (the whole leaf) | Rule K, below |
| blueprint-substituted content | matched or withheld by the same rules, applied at the instance's written path and again at the substituted path | 3.6 step 3; below |
| scene `id`, `name`, `icon`, `entities` | matched | 3.8; never target states |

**Reference names (D-1).** The governed configuration read already shows a reference's name: it renders a minted
reference as `{"secret_ref": name}`, or `{"env_var_ref": name}` with `"default_redacted": true` when a default was
written (`E:providers/upstream_yaml_reader.py:139-141, 1314-1322`). Search follows exactly what that read shows.

- **What enters the corpus.** The name alone, as a plain `str` leaf at the reference's position. No tag text, no
  `secret_ref`/`env_var_ref` key and no default flag enters. So a query for the name matches; a query for `secret`,
  `!secret` or `default_redacted` gains no match from references. The flag is not kept because a constant key on
  every reference would match every item that uses one.
- **When the name is shown.** All three conditions hold; otherwise the leaf is withheld (`None`):
  1. **Key position.** Over the read's canonical path keys (rule K, r3), no credential key (rule K's key set) and
     no connection key (`is_connection_key`, `E:providers/upstream_yaml_reader.py:488-490`) is on the path, or the
     first such key is the reference's own holding key and the reference is that key's scalar value. This is the
     read's rule: under a credential key it mints a reference only when `first_credential == len(cpath) - 1` and the
     value is a string, and otherwise withholds the value (`:1119-1131`). A list or mapping under a credential or
     connection key is withheld whole (`:1136-1165`), and list items inherit the holding key's path, so a reference
     inside a list under `password:` is withheld. Rule K's key set contains `is_credential_key`'s, so this condition
     is never looser than the read's.
  2. **Name shape.** The name matches `SECRET_REFERENCE_NAME` (`[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}`) or
     `ENV_VAR_REFERENCE_NAME` (`[A-Za-z_][A-Za-z0-9_]{0,127}`) (`E:sanitization.py:243-244`), as the read requires
     (`E:providers/upstream_yaml_reader.py:574-578, 1018-1030`). A name of any other shape is withheld; the read
     shows its malformed-reference marker there (`:1197-1199`).
  3. **Screen.** The name passes the reader's own `screen(name, known_secrets, position="reference_name", path)`,
     whose context is the path minus the last key (`:958-960, 1030`), with the known-secret tuple of 4.2.
- **Blueprints.** A reference in an instance input is checked at its written path (`use_blueprint → input →
  <input name>`) and again at the substituted path. It is shown only if both allow it. The same two checks apply to
  every literal leaf in an instance input. So substitution never moves a value out from under a key that withholds
  it in a read of the instance (`get_automation_config`), and a reference written inside a blueprint file is
  withheld by Core anyway (3.6 step 4).
- **What stays withheld.** Every value: no `secrets.yaml` byte and no environment value is ever read (4.2). Every
  `!env_var` default: it is discarded at construction. **Search never confirms what a configuration read would
  withhold.**

**Rule K: literal credentials, aligned with HAMCP-536.**

The principle is: **search never confirms what a configuration read would withhold.** The corpus filter and the
configuration-read redaction are one rule.

- **The path is the read's canonical path (r3, 0.2 F-1).** Each path key is held as the read holds it:
  `context_key(str(key))` (`E:providers/upstream_yaml_reader.py:978-985`), that is percent-decoded, NFKC and
  casefolded, and casefolded alone when decoding is refused. Every key predicate below runs on that form, never on
  the key as written. `is_credential_key` and `is_connection_key` take it directly, as the read does (`:1119-1121`,
  `:1135`). `key_category` takes `normalize_key` (`E:sanitization.py:458`) of it, with the normalized keys above it,
  as the read's `key_scoped` rule does (`:745-752`). So `Password:`, `PIN:`, `URL:` and `pass%77ord:` are the
  credential or connection keys the read treats them as. The mapping-key screen below is the exception: it screens
  the key text as written, as the read does (`:1141-1150`).
- **The first build (D-6: not gated on HAMCP-536).** The filter uses:
  - the reviewed key predicates, `is_credential_key` (`E:providers/upstream_yaml_reader.py:475`) and
    `sanitization.key_category` (`E:sanitization.py:464`), on every canonical key of the path, together with the bare
    `code`/`pin`/`passcode` keys from the first build (the HAMCP-545 class; no condition on HAMCP-545 shipping).
    `is_credential_key` already holds all three through `_YAML_EXACT_KEYS`
    (`E:providers/upstream_yaml_reader.py:454-458`); HAMCP-545 is the gap in `key_category`. Rule K names them
    anyway, so the rule does not depend on which predicate holds them;
  - the read's connection-key rule: under a key for which `is_connection_key` holds, a mapping, a list or a
    non-string scalar is withheld (`E:providers/upstream_yaml_reader.py:1135-1177`);
  - for every string leaf, the reader's own `screen(text, known_secrets, position="value", path)`: known secrets
    (4.2), URL userinfo, `Bearer`/`Basic` header values, connection strings. A leaf that is not kept is withheld
    whole; the corpus never projects part of a leaf.
  - for every mapping key, the reader's `screen(str(key), known_secrets, position="key", path)`. A key that is not
    kept withholds its whole mapping, as the read does (`E:providers/upstream_yaml_reader.py:1141-1150`); the read's
    known-secret projection of a key is not copied, so this is never looser.
- **One function.** The whole rule is one function in `search/config_files.py`, for example
  `_withheld(path, value) -> bool`, called once per leaf by the corpus builder and once per reference name. Nothing
  else in the module decides withholding.
- **The HAMCP-536 switch.** When HAMCP-536's shared rule exists, `_withheld` calls it instead of the predicates
  above. That is one call site, and the rule-K tests (9.1) stay unchanged.
- The filter is a pure function of the file content and the fixed known-secret tuple. It never sees the query, so
  its cost carries no information about whether a query would have matched a withheld leaf.

**Residuals (disclosed).**

- A literal credential under a key that is not a credential key, and with no credential shape, is matched. Example:
  `message: "gate code 4711"`. This is HAMCP-536's residual class. It is a value the owner typed into a body, not a
  resolved secret. A configuration read shows it too.
- A credential used as a mapping key, with no credential shape, is matched. Keys are author structure, and this is
  rare. A configuration read shows that key too.
- Items in package or include files are matched, but `get_automation_config` cannot return them (it reads only
  `automations.yaml`). Search can therefore match literal text in files no read tool returns. Rule K applies there
  as well.

### 4.4 Counts, flags, scores and errors

- No count of withheld leaves is published. Row 25's `fields_withheld` is not used for these rows (audit F9).
- `body_not_read` counts depend on the mapping (ids, keys, aliases and attribute shape) and on the skip set, which
  depends only on names, structure and sizes (4.2 "A partial tree"). They do not depend on a value from (i) or (ii).
- `body_source_failed` depends on structure, bounds and paths, never on secret values: secrets are never opened.
- The audit's skipped-file counts per closed cause (6.4) depend on the skip set alone.
- Rule K withholding changes no count and no flag: a withheld leaf is `None`, which both walks skip, and no count of
  withheld leaves exists.
- `match_in_config` and `score` are computed by the unchanged scorer (`E:search/scoring.py:292-334`) over a corpus
  with no value from (i) to (iii) and no rule-K value.
- Errors: closed codes only. No path, line, parser message or file name is returned.

### 4.5 Audit F4 residuals, closed or not

| F4 residual | Native |
|---|---|
| a secret embedded in a longer leaf | closed: a `!secret` is a whole node, so it cannot be embedded; a literal is rule K or a 4.3 residual |
| a secret as a key | closed: a marker key contributes no text |
| bool, datetime, list or dict secrets | closed: the marker is never resolved |
| `inf`/`nan` | closed (no resolved value); literal `inf`/`nan` is not a secret |
| a value typed in the UI (not in `secrets.yaml`) | rule K, or a 4.3 residual (HAMCP-536 class) |
| the probe race and per-call reload | closed: no probe, no scrub, no secret read |
| a degraded or unreadable `secrets.yaml` | not applicable: never read |
| `!env_var` (never scrubbed today) | closed: an opaque marker |

### 4.6 The A'+ numeric trigger

The A'+ trigger (`E:search/subcalls.py:384-406`) exists because ha-mcp leaves numeric resolved secrets in the corpus.
Natively no resolved value exists in the corpus.

- **D-2, DECIDED.** Retire the trigger for automation, script and scene. Numeric queries such as `21:00`, `255` or
  a device number then match bodies again (improved). Literal numeric codes under `code`/`pin`/`passcode` keys are
  withheld by rule K from the first build, with no condition on HAMCP-545 shipping first.
- **Not chosen.** Keeping it as a backstop against literal numeric codes under unrecognized keys, which would cost
  numeric body search permanently.
- The trigger stays for the helper bucket, which is still delegated (section 8).

---

## 5. Question 4: freshness and consistency

**Source of truth.** Bodies are the files as saved. Core's loaded config is the last successful (re)load.

| Window | Effect | Detectable | Disclosure |
|---|---|---|---|
| A YAML edit to an existing item, not reloaded | Native matches the saved text | **No**: the only loaded-body read is the resolved `raw_config`, which is option (c) | tool description sentence, and the standing `config_bodies: "files_as_saved"` metadata field (D-5) |
| A new item saved, not reloaded | No row (search is over loaded entities) | yes: file items with no entity | warning `config_files_differ` |
| An item removed from the files, still loaded | The row is name-only | yes | `body_not_read` (count; a loaded entity with no file item) |
| A UI save | The view writes the file, then the hook reloads (`Core:components/config/automation.py:21-26`); the window is short | as above | as above |
| An item invalid at load | Core still loads it as an Unavailable entity with `raw_config` (`Core:components/automation/util.py:98-112`); it maps by id | n/a | none needed |
| A YAML error on Core's last reload | Core keeps the previous entities; our parse also fails | yes | in `configuration.yaml`: `body_source_failed`; in another file: that file is skipped, and its loaded entities count under `body_not_read` (D-3) |
| A file changed during one search | Each file's bytes are read once per search (memoized by realpath; each include parses its own objects, 3.2), but files are not read atomically as a set | no | same sentence |

**Rejected signals.**

- Mtime: automations and scripts expose no load time, and mtime does not say whether a reload happened.
- Comparing against the REST view: it reads the same files.

**Description text** (D-5, DECIDED): "Automation and script body matches are read from the configuration files as
saved. They can differ from the loaded configuration until it is reloaded. Values written with `!secret` or
`!env_var`, and values under credential keys, are never matched; the names of `!secret` and `!env_var` references
are matched where a configuration read shows them." The last clause is added for D-1.

**Warning text** (D-5, DECIDED, the L-2 text) for `config_files_differ`: "Some automations or scripts in the
configuration files have no loaded entity, so they are not in these results. They may not have been reloaded yet, or
Home Assistant may not have loaded them (for example, a duplicate id)."

**The standing disclosure** (D-5, DECIDED: no always-on warning). Today's three warnings are all exceptional
conditions (`E:search/reply.py:111-118`), so a warning on every configuration search would teach clients to ignore
warnings. The standing "files as saved" note is a closed, non-warning field in the reply's `metadata`:

- **Field.** `metadata["config_bodies"] = "files_as_saved"`. The value set is closed and has one member.
- **Where it is set.** In `ha_search` (`E:tools/search.py`), beside `subcall_route`, `completeness` and
  `warning_codes` (`:123-130`), from a flag the engine returns. It is present whenever an automation or script body
  was searched from the files, including a search where some rows were name-only. It is absent when neither type
  was searched, or when both were `body_source_failed`.
- **Why not the reasons vocabulary.** Any `partial_reasons` entry, including a `filtered` one beside
  `config_bodies_withheld`, makes the reply partial (`E:search/reply.py:383`, `reply["partial"] = bool(entries)`),
  and `ha_search` then reports `completeness: "partial"` and audits the call as partial (`E:tools/search.py:129-136`).
  A standing code there would mark every configuration search partial. `config_bodies_withheld` itself is added only
  when bodies were withheld (`E:search/reply.py:364-366`); it is not standing.
- **Why not a new top-level reply key.** The 9.2.0 envelope is pinned (`E:search/reply.py:372-395`); `metadata` is
  Engineering's own and already carries closed fields.
- **Tests.** The tests and scripts that check the reply's `metadata` read selected keys such as `subcall_route`
  (`scripts/exact_image_read_gateway_acceptance.py:1560`, `scripts/real_ha_contract_tests.py:4105`,
  `T:test_real_ha_contract_gate.py`, `T:test_hamcp501_native_search_cutover.py:98-148`). They gain assertions for
  the new key, present and absent (6.6, 9.1). It is a 7.3 row.

---

## 6. Question 5: admission and governance

### 6.1 The reader: a new internal mounted source

**No existing reviewed reader or profile covers configuration-tree reads for search.**

- The Core read profiles (`E:search/core_contracts.py:94-143`) are Core API reads.
- `get_blueprint` is a separate static tool on the `mounted_read_only_source` basis
  (`E:ha_core_readmission/routes.py:479-483`).
- The dependency `BlueprintLoader` is internal to dependency analysis.
- `upstream_yaml_reader` reads through ha-mcp.

**Proposal.**

- Add one pinned internal source declaration, `config_files`, beside `core_contracts.READS`:
  - mount root `/homeassistant`;
  - entry file `configuration.yaml`;
  - roles `automation`, `script`, `package` and `blueprint`;
  - the bounds below.
- It acquires no Core lease. It does not change `ha_search`'s Core requirement tuple
  (`E:ha_core_readmission/routes.py:338-341`, test-pinned to `CORE_REQUIREMENTS`).
- The gateway's `ha_search` entry records that the call also reads this mounted source, so `list_capabilities`,
  audit and the readmission tables state it.
- **D-8, DECIDED:** the form is this additive declaration on `ha_search`, not a separate profile.

### 6.2 Path confinement

These rules apply on every open.

- **Root probe (M-5).** Once per search, try the bases `/homeassistant` and then `/config`, the order of
  `E:tools/compatibility.py:857` and `E:dependency/provider.py:2174`.
  - The first base whose realpath is a directory holding a regular `configuration.yaml` becomes `root`. The
    `configuration.yaml` check is made with the open rules below.
  - The audit enum records the basis: `mount_homeassistant` or `mount_config`.
  - If neither base qualifies, every automation and script row is `body_source_failed`, with internal cause
    `mount_unavailable`. This is a whole-source failure (D-3).
  - The `configuration.yaml` requirement keeps a non-configuration directory from being read as the tree. One
    example is a later `addon_config` map at `/config`, the add-on's own directory, which holds no
    `configuration.yaml`.
- **Join.** The candidate is the including file's directory joined with the argument (annotatedyaml semantics,
  `AY:loader.py:251`).
  - An absolute argument replaces the directory, so `os.path.join(root, "/etc/passwd")` is `/etc/passwd`. Only the
    confinement check below stops it.
- **Checks on the written and resolved path (M-1).** They run in this order, all before any open. Each one is a
  refusal, with its own closed cause.
  0. **Written secrets basename** (cause `secrets_name`). The written name's basename must not be `secrets.yaml` or
     `secrets.yml`. This runs on the text alone, before any system call, so a secrets file named directly is never
     touched, not even by `realpath`.
  1. **Confinement** (cause `outside_root`). `resolved = realpath(candidate)` must be `root` or start with
     `root + os.sep`. For blueprint content, the bound is `root/blueprints/<domain>`, as in
     `E:tools/compatibility.py:891-895`.
  2. **Resolved secrets basename** (cause `secrets_name`). `basename(resolved)` must not be `secrets.yaml` or
     `secrets.yml`. This catches a differently named symlink to a secrets file, before any `open` or `fstat` of it.
  3. **Extension** (cause `extension`). Both the written name and `resolved` must end in `.yaml` or `.yml` for
     `!include`, or in `.yaml` for directory walks.
  4. **Deny floor** (cause `deny_floor`). The L2 floor (`E:providers/upstream_yaml_reader.py:244-261`) applies to
     every segment of `resolved` relative to `root`, and to the written path's segments.
     - It has two role exceptions: `packages` is allowed as a segment only under the package role, and
       `blueprints` only under the blueprint role.
     - All other segments, basenames and patterns apply, including `.storage`, `.cloud`, `.git`, `ssl`,
       `custom_components`, `*secret*`, `*token*`, `*credential*`, `*.pem` and `*.key`.
- **Open and identity.**
  - Open with `os.open(resolved, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)`. Then `fstat` must show
    `S_ISREG`. This refuses FIFOs, devices and a symlink swapped in at the last component after `realpath`.
  - Then `realpath("/proc/self/fd/N")` must equal `resolved`. This covers a parent-directory swap between the
    checks and the open.
  - A mismatch is a refusal: the fd is closed unread. So is a `/proc` check that cannot be made (no `/proc`, or an
    error). The cause is `open_refused`; a file that does not exist is `missing`.
  - The per-file byte bound (6.3) is checked from `fstat` before reading, and again while reading (cause
    `too_large`).
- **Scope of a refusal (D-3).**
  - On `configuration.yaml` itself, any refusal is whole-source: `body_source_failed` for both types.
  - On any other configuration-tree file, a refusal skips that file only (3.2 "Failure scopes"). Its items are
    absent, and their loaded entities are counted under `body_not_read`. The other files are read.
  - Inside a blueprint or its includes, a refusal is `body_not_read` for the items using it (3.6 step 5), unchanged.
  - The closed per-file causes are `secrets_name`, `outside_root`, `extension`, `deny_floor`, `open_refused`,
    `missing`, `too_large`, `parse_error`, `alias_cycle`, `include_depth` and `include_cycle`. Each is decided by
    names, file type, identity, size or YAML structure; none reads a secrets file or an environment value (4.2
    "A partial tree").
- **Walks.**
  - Directory walks do not follow symlinked directories (`os.walk(followlinks=False)`, as annotatedyaml).
  - Names `secrets.yaml`/`secrets.yml` are dropped before they become candidates. They are not counted, as in Core.
  - Every other yielded file goes through the same checks and open, in the same order, so a symlinked file in a
    walk is judged by its resolved path. A walked file that is refused is skipped and counted by cause.

### 6.3 Bounds (proposals; D-3 resizes the per-file bound for real configuration files)

| Bound | r2 value (r1) | Scope when reached | Basis |
|---|---|---|---|
| bytes per file | **4 MiB** (1 MiB) | that file is skipped (`too_large`); on `configuration.yaml`, whole-source | sized for a large UI `automations.yaml`, not from the blueprint constant; see "Sizing", below |
| bytes per search | **8 MiB** (16 MiB) | whole-source | memory: about 45 to 47 bytes of Python objects per YAML byte, so about 370 MiB peak at the bound |
| files per search | 1,000 | whole-source | include fan-out |
| include depth | 8 | the include that is too deep is skipped (`include_depth`) | annotatedyaml has none |
| include cycle | refused | the include that would close the cycle is skipped (`include_cycle`) | a visited-realpath set along the include chain |
| alias cycles | refused, at any size | in `configuration.yaml`: whole-source; in another tree file: that file is skipped; in a blueprint: item-level | 3.2 "Anchors and aliases": a three-colour identity walk after each `yaml.load`, linear in objects |
| corpus nodes per item | 20,000 | that item is name-only (`body_not_read`) | counted per visit while the builder copies the item into a fresh tree, so shared aliases are expanded and counted on each path |
| corpus nodes per search | **1,000,000** (500,000) | whole-source | the same count, summed. At about 10 bytes per node, 8 MiB of plain YAML is about 840,000 nodes, so the byte bound trips first; this bound catches alias expansion |
| items | `MAX_ITEMS` 20,000 | whole-source | `E:search/core_contracts.py:73` |
| deadline | 10 s wall clock (monotonic), for the whole source | whole-source | checked between files, during walks and during the copy |

**Sizing (D-3).** Measured by me on 2026-11-28 on scriptbox, with synthetic data only. The run used Python 3.13.5 on
x86_64, PyYAML 6.0.2 with libyaml (`__with_libyaml__` true), 16 cores, load about 1.4. The file was a synthetic
`automations.yaml` of UI-shaped automations, about 677 bytes each and about 10 bytes per node.

| Items | File size | `CSafeLoader` | `SafeLoader` | Peak memory (tracemalloc) |
|---|---|---|---|---|
| 500 | 338 KB | 0.32 s | 3.13 s | 15 MiB / 22 MiB |
| 2,000 | 1.35 MB | 1.59 s | 13.56 s | 61 MiB / 88 MiB; 136,000 nodes |
| 4,000 | 2.59 MiB | 1.47 s (1.75 MiB/s) | 6.54 s (0.40 MiB/s) | not measured |

- The 500 and 2,000 runs had tracemalloc on, which slows parsing; the 4,000 run had it off, so its times are the
  better throughput figures.
- Python objects took about 45 to 47 times the YAML bytes.
- My estimate is that real UI automations are about 1 to 3 KB each. A 4 MiB file then holds about 1,400 to 4,200
  automations, which covers a large house's `automations.yaml`. This is an estimate, not a measurement of any real
  house.
- **Memory binds first.** 8 MiB per search is about 370 MiB of peak objects, which is why the per-search bound
  falls from r1's 16 MiB while the per-file bound rises.
- **Time.** Under `CSafeLoader`, 8 MiB parses in about 5 s at the measured rate, inside the 10 s deadline. Under the
  pure-Python `SafeLoader`, 8 MiB would take about 20 s and trip the deadline: a fail-closed, whole-source outcome,
  not a hang. Whether `CSafeLoader` is available in the Engineering image (Alpine) is unknown: a build item.
- **What calibrates these values.**
  - The count-only shape read of the live configuration tree (10.3): the largest selected file, the total bytes,
    the file count, and the files a refusal would skip.
  - Build-time measurement on the target image and architecture: wall time and peak RSS for a synthetic tree at
    each bound, with and without libyaml.
  - If either shows a real tree near a bound, the bound is raised in the build PR, with that evidence, before the
    swap.

- Parsing, the cycle check and the corpus copy run in a worker thread (`asyncio.to_thread`), so the event loop is
  not blocked.
- A single `yaml.load` is bounded by the per-file byte cap. PyYAML shares alias objects, so a load does not multiply
  objects.
- **The scorer's work is bounded (H-1).**
  - Its input is the builder's fresh tree only: no cycle, no shared container, and at most 1,000,000 nodes per
    search.
  - Each scorer walk (`E:search/scoring.py:319-351`) visits each node at most once.
  - No loaded object reaches the scorer.
- **Which bounds fail what (D-3).** The "Scope when reached" column above is the rule:
  - whole-source (`body_source_failed` for both types): the per-search bounds, the deadline, and any bound reached
    by `configuration.yaml` itself;
  - per-file skip: the per-file byte bound, the include depth and the include cycle on any other tree file;
  - item-level (`body_not_read`): the per-item node bound anywhere, and the per-file byte bound reached by
    blueprint content (3.6 step 5).
- No cross-search cache in the first build. Freshness is simpler, and the cost is measured during the build.

### 6.4 Fail-closed behavior and audit

- Every failure falls back to today's name-only path, at the narrowest scope (D-3): a whole-source failure makes
  every automation and script row name-only; a skipped file makes its items' rows name-only; an item-level failure
  makes that row name-only. No fallback to the sub-call (D-7). No item is searched with a hole in its body (3.2),
  except a script split across a skipped and a read package (3.3, 7.3).
- Audit adds, per search:
  - the `config_files` outcome and the mount basis (closed enums);
  - files read and bytes;
  - the number of skipped files per closed cause (6.2), with the whole-source cause when there is one;
  - duration in milliseconds;
  - the item and mapped counts.
- No paths, names or content.
- **Logs (M-4).**
  - **Why.** A PyYAML error's text carries a mark that quotes the offending line. annotatedyaml also formats the
    path into its include errors (`AY:loader.py:257-258`). The journal is assistant-visible (4.2).
  - **What the source logs.** It catches every loader, include and OS error at its own boundary, maps it to the
    closed internal cause, and logs at most that cause and the type.
  - **What it never does:**
    - log exception text, a path, a mark or a snippet;
    - pass `exc_info` or call `logger.exception`;
    - let an original exception escape or chain (`raise ... from None`) into a caller that might log it.
  - **The test.** The canary test (9.2) captures every log record for the search and enforces this.

### 6.5 Reachability

The new code path is read-only and local to the mount. It adds:

- no write, service call or reload;
- no Core call;
- no upstream dispatch;
- no forwarding.

It removes three delegated sub-call scans and the helper probes (section 8).

### 6.6 Protected files a build would touch (the PROPOSED list, not approved; D-9)

All of these are under `hass_mcp_engineering_beta/ha_mcp_engineering/`, a protected path. This is the proposed list
only. **No file on it is approved.** Each needs Josh's named OK, by file name, when 2.12 opens (D-9; decisions block
`release-2120-design-537-decisions.md`).

| File | Change |
|---|---|
| `search/config_files.py` (new) | loader, cycle check, root probe, confinement, bounds, per-file skip with closed causes (D-3), package and blueprint assembly, corpus builder (fresh tree), `_withheld` (rule K and reference names, 4.3), closed-cause logging. `_withheld` imports `screen`, `is_credential_key` and `is_connection_key` from `providers/upstream_yaml_reader.py` (`:475, 488, 905`) and `key_category` from `sanitization.py`; those files are not changed for this |
| `search/configs.py` | native automation and script records, scene records from states, mapping, codes; probe removal |
| `search/subcalls.py` | `SUBCALL_TYPES` becomes `("helper",)`; `ENTITY_TYPES`, the probe and the three types' row keys and bytes removed |
| `search/reply.py` | `REASON_CODES`: add `body_source_failed` and `body_not_read`; retire `automation_subcall_incomplete`, `script_subcall_incomplete` and `scene_subcall_incomplete`; add the `config_files_differ` warning. No standing reason and no standing warning (D-5) |
| `search/engine.py` | wire the source; per-search memo; return the flag that sets `metadata["config_bodies"]` (D-5) |
| `search/scoring.py` | docstring only ("no secret scrub" header), unless a corpus helper lands there |
| `search/core_contracts.py` | the `config_files` declaration (or a sibling module) |
| `tools/search.py` | pass the source; tool description text (D-5); set `metadata["config_bodies"] = "files_as_saved"` beside `subcall_route` (`:123-130`, section 5); widen `SearchRuntime.known_secrets` (`:84-91`) to the governed read's tuple (4.2) |
| `providers/upstream_read_gateway.py` | `SEARCH_SUBCALL_BUCKETS` narrows to helper (`:86, 944, 4263, 4376`). `_SEARCH_PAGE_BUCKETS` (`:939-941`) is **unchanged**: it stays the cross-bucket guard (`:1020-1022`) that refuses a helper page carrying another bucket's rows. |
| `providers/upstream_reads_9_2_keys.py` | Row 25: **no change to the bucket names (M-3)**. ha-mcp returns all four buckets on every page, with empty lists for the types not requested (`HM:search.py:234-256`). Row 25 projection drops keys it does not admit (`_keep`, `:400`). Removing `automations`, `scripts` or `scenes` would let a helper page carrying automation rows look empty and pass the guard. The three names stay admitted while the helper sub-call exists. A test pins that such a page is refused. |
| `ha_core_readmission/routes.py` | possibly the mounted-source annotation on `ha_search` (D-8) |
| `sanitization.py` | not expected: `key_category` is already importable. Only if rule K needs a shared export (HAMCP-536 owns the shared rule; D-6) |

Outside the protected path, the build also changes tests under `tests/`, and the scripts that check the reply's
`metadata` gain assertions for the new key (`scripts/exact_image_read_gateway_acceptance.py`,
`scripts/real_ha_contract_tests.py`; section 5).

The build would not change `config.yaml` (the mount exists), `Dockerfile`, `requirements.txt` (PyYAML is already
pinned), workflows, `.release/`, `repository.yaml` or the retired stable v1.

---

## 7. Question 6: parity with the 2.10/2.11 goldens

### 7.1 Kept

- **Scoring.** The scorer is the 9.2.0 component port (`E:search/scoring.py:1-80, 190-351` ≡
  `HM:search_score.py:103-249`). That covers `name_tier`, `entity_name_score`, `deep_match_score`,
  `config_match_score`, `FUZZY_THRESHOLD` 70 and the exact threshold of 100.
  `D:evidence/hamcp481/fixtures/component-scoring-golden.json` is unchanged.
- **Flags and records.**
  - `match_in_name`, `match_in_config` and `match_in_references` keep their semantics.
  - The record keys are `_ROW_KEYS` (`E:search/subcalls.py:111-123`): `friendly_name`; `script_id`; `scene_id`
    filled as today (`E:search/configs.py:263-277`).
- **Ordering and paging.** Category order, then a stable sort by score descending, then the offset and limit window
  (`E:search/configs.py:471-481`). The `config_has_more`, `next_offset` and `total` semantics are unchanged.
- **Graph merge.** `_graph` and `_merge_graph` are unchanged (`E:search/configs.py:218-247, 321-339`).
- **Bodies are never served.** The `filtered` `config_bodies_withheld` disclosure is unchanged (`body_read = True`
  records).
- **Unchanged buckets.** Storage helpers, dashboards and flow helpers, with their partial reasons.

### 7.2 Improved

| Change | Today | Native |
|---|---|---|
| resolved secrets in the corpus | possible (F4) | impossible (claim N) |
| numeric queries (D-2, DECIDED: the trigger is retired for these types) | name-only plus `body_numeric_query` | body-matched |
| `!secret` and `!env_var` reference names (D-1, DECIDED) | an embedded `!secret` is a resolved value, scrubbed or not; an `!env_var` is its resolved value | the name is matched where a configuration read shows it (4.3), so "which automations use the secret `synthetic_api_key`" works; the value and the `!env_var` default never are |
| one odd file in the tree (D-3, DECIDED) | not applicable (ha-mcp reads loaded configuration) | only that file's items are name-only, counted; the rest of the tree is body-matched |
| a degraded or unverified scrub, and the probe race | name-only plus a code, or a raced pass | gone |
| ha-mcp availability | `subcall_not_admitted` and `*_subcall_incomplete`: no rows at all for the type | body search is independent of ha-mcp |
| cost | up to 300 page calls per type (`E:search/subcalls.py:66-79`), plus probes | one bounded local read |
| `scene.create` scenes | body-matched by ha-mcp | body-matched from state attributes (same corpus) |

### 7.3 Changed (disclosed)

| Change | Who sees it |
|---|---|
| `!secret` and `!env_var` values never match; their names match where a configuration read shows them (D-1, 4.3). Today a resolved `!env_var` value and an embedded `!secret` match. | queries that targeted resolved values, or reference names |
| A reference name or a literal under a credential key that is not the leaf's own holding key, in a list or mapping under a credential or connection key, or failing the reader's screen, is withheld, as the configuration read withholds it (4.3) | queries for those names |
| Credential-keyed and credential-shaped literals never match (rule K). Rule K also withholds a container or non-string scalar under a connection key, a whole mapping whose key fails the reader's key screen, and a blueprint input value that a read of the instance would withhold at its written path (4.3, 3.6 step 3) | queries for typed credentials |
| Freshness is the files, not the loaded config (section 5) | between an edit and a reload |
| Id-less, alias-less automations, and duplicate ids or aliases, are name-only, counted (`body_not_read`) | rare YAML layouts |
| Scene `icon` follows a registry icon override | queries for an icon string, when an override exists |
| A blueprint `min_version` refusal, and parse-quirk edge cases | rare |
| New codes `body_source_failed` (whole-source only) and `body_not_read`, and the warning `config_files_differ`; three `*_subcall_incomplete` codes retired; `body_numeric_query`, `body_scrub_degraded` and `body_scrub_unverified` become helper-only | consumers of `partial_reasons` and `warning_codes` |
| **The standing disclosure (D-5).** A new closed `metadata` field, `config_bodies: "files_as_saved"`, present whenever an automation or script body was searched from the files. It is not a warning and not a reason, so it does not make the reply partial (section 5). The tool description gains the D-1 clause about reference names | consumers of `metadata`; readers of the tool description |
| **Per-file skip (D-3).** Core fails its whole configuration load on any unreadable or invalid included file. Natively, a refusal or failure that belongs to one tree file other than `configuration.yaml` skips that file only. Its items are absent, their loaded entities are name-only and counted under `body_not_read`, and the audit counts the skip by closed cause (3.2, 6.2, 6.4) | houses with an odd include file |
| A script defined under one key across a skipped and a read package is searched with the part that was read (3.3) | split script definitions, rare |
| When the package that set a scalar first is skipped, a later value that Core's merge would have dropped is matched (`Core:config.py:660-662`; 3.3). It is author text, subject to rule K | package scalar collisions, rare |
| A duplicate `id` across a skipped and a read file: the read copy's body is searched for the loaded entity, which may be the other copy's (3.3) | duplicate ids across packages, rare |
| An `!include` whose written or resolved name is not `.yaml`/`.yml` is refused. Core accepts any file name (`AY:loader.py:251-253`). On the configuration tree that skips that file (`extension`, 6.2); its items are name-only, counted. | rare layouts that include other extensions |
| A blueprint `!include` is followed only inside `blueprints/<domain>/`; Core follows it anywhere (`AY:loader.py:251-253`). Items using such a blueprint are name-only, counted (`body_not_read`, 3.6 step 5). | blueprints that include shared files outside their folder |
| A YAML anchor cycle in `configuration.yaml` is `body_source_failed` for both types; in another tree file, that file is skipped (`alias_cycle`); in a blueprint, `body_not_read` for its items. An alias whose expansion exceeds the per-item node bound makes that item name-only; one that exceeds the per-search bound is whole-source (3.2, 6.3). | pathological YAML only |
| A scene from another integration with no registry row, whose `entity_id` attribute is a list of strings, is body-matched on its own `id`, `name`, `icon` and entity ids. ha-mcp scores it by name only (3.8). | rare integration scenes |
| **Helper rows no longer inherit the automation, script and scene scrub state (L-3).** Today one worst scrub over the probes and all four body types (`BODY_TYPES`, `E:search/subcalls.py:138`) sets the code for every body type, helpers included (`E:search/configs.py:443-459`). So a degraded automation scrub forces helper rows to name-only. Natively, helper rows follow only their own page scrub and the numeric trigger. | helper body matches when another type's scrub would have been degraded |

Score differences arise only where the corpus differs (the rows above). The differential test proves that (8.3).

### 7.4 Golden handling

- `D:evidence/hamcp501/f1/body-match-golden.json` and its generator pin the A'+ and scrub behavior. They are kept for
  the helper bucket. The automation, script and scene cases move to the new HAMCP-537 goldens, with a provenance
  note.
- ~~`T:generate_hamcp511_parity_goldens.py` goldens are regenerated.~~ Withdrawn in r3 (0.1 item 1): that generator
  makes the history-slices goldens, which this design does not touch.

---

## 8. Question 7: retirement plan

### 8.1 Goes

- The automation, script and scene sub-call scans (`E:search/configs.py:426-441` for those types).
- The bracketing helper probes (`:416-425, 436-442`; `E:search/subcalls.py:141-142, 359-379`).
- `ENTITY_TYPES`, `_entity_record` (`E:search/configs.py:263-277`), and those types' `ROW_BYTES` and `_ROW_KEYS`
  entries.
- The gateway's three page readers (`E:providers/upstream_read_gateway.py:4376`).
- The three `*_subcall_incomplete` reason codes.

### 8.2 Stays

- The flow-helper sub-call, its own page scrub state, `_body_code` and the A'+ trigger for the helper bucket.
  - The helper page carries its degraded flag itself, so no probe is needed (`E:search/subcalls.py:139-142`).
  - `_body_code` then takes only the helper outcome's scrub state, a 7.3 row (L-3).
- The gateway's cross-bucket guard (`_SEARCH_PAGE_BUCKETS`, `E:providers/upstream_read_gateway.py:939-941,
  1020-1022`), and Row 25's admission of the `automations`, `scripts` and `scenes` names. A helper page that carries
  another bucket's rows must still be refused (M-3, 6.6).
- `subcall_not_admitted` for helper.
- `DELEGATED_CORE_REQUIREMENTS["ha_search"]` (`E:ha_core_readmission/routes.py:292`) for the helper pages.

### 8.3 The S1 trigger and invariants

- The S1 b+ rule "automation, script and scene body matching is the delegated route's own" is superseded for these
  three types.
- The invariant "native search reads no automation, script or scene `raw_config`" is kept and strengthened:
  - `test_no_configuration_body_read_is_reachable` (`T:test_hamcp481_native_search_engine.py:697-740`) keeps its
    "no `automation/config`/`script/config`/`scene/config` constant, no such Core read" checks.
  - Its pinned `_score` and `config_match_score` caller set grows by the new native automation, script and scene
    scorer.
  - It adds: `config_files` is the only module that opens files; it references no environment accessor and no
    annotatedyaml; it never names a secrets basename except in its deny set.

### 8.4 Rollback and proof of parity

- **D-7, DECIDED.** No runtime fallback to the sub-call: a second path is unreviewed reachability. The sub-call stays
  only as a test oracle, in the differential generator.
- **Not chosen.** Keeping today's sub-call as a runtime fallback for one release and removing it when usage shows no
  fallbacks. Josh did not choose it (decisions block). It would have cost a wider review and two result behaviors.
- What makes D-7 proportionate: the per-file skip (D-3), so one odd file cannot switch off body search for the house,
  and the two pre-build checks (10.3).
- Rollback is a release revert.
- Josh's retire-on-proven-parity rule (triage, "Disposition") is met by the differential test plus the 7.3 list.

---

## 9. Question 8: test and review plan

### 9.1 Unit and property tests (new `T:test_hamcp537_*`)

- **Loader:**
  - every tag in the closed set; an unknown tag fails; a Python tag fails;
  - YAML 1.1 scalars, duplicate keys, `<<`, an unhashable key;
  - C/Python loader equivalence;
  - a non-UTF-8 file.
- **Anchors and aliases (H-1).** Each case runs under both loaders and has a two-second limit.
  - **Cycles.** A one-node cycle (`a: &x {self: *x}`), a cycle through a list, and a two-node cycle.
    - In `configuration.yaml`: `body_source_failed` for both types (internal cause `alias_cycle`), and the scorer
      is never called. A spy on `config_match_score` proves that.
    - In another tree file: that file is skipped (`alias_cycle`, counted), its items are name-only, and every other
      item keeps its body.
    - In a blueprint: `body_not_read` for each item using it, while the type's other items keep their bodies.
  - **A shared-node diamond.** It finishes, and it matches exactly the text the unaliased expansion holds.
  - **An alias bomb.** It has few objects and exponential paths.
    - Inside one item: the builder's visit count trips the per-item bound, so that item is `body_not_read` and the
      scorer never sees its tree; the other items keep their bodies.
    - Shared across items so that the per-search count trips: `body_source_failed`, and the scorer is never called.
  - **The scorer's input.** For every fixture, no container in the scorer's input is reachable by two paths.
- **Includes:**
  - all five forms, with hidden files and directories, `.yml` versus `.yaml` in walks, empty files;
  - `secrets.yaml` inside walks is never opened and not counted;
  - an explicit `!include secrets.yaml` or `secrets.yml` skips that include (`secrets_name`) before any syscall on
    the path (the open hook and a `realpath` spy prove it), and the including item or package is handled per D-3;
  - a missing include (`missing`), a cycle (`include_cycle`), depth 9 (`include_depth`): each skips that include
    only;
  - `configuration.yaml` missing, refused, unreadable, over the per-file bound, unparsable or cyclic:
    `body_source_failed` for both types.
- **Per-file skip (D-3).** For each closed cause in 6.2, one fixture where the cause hits a package file, one where
  it hits an `!include` inside an item, and one where it hits a file found by a walk. Each asserts:
  - only that file's items, or that one item, are name-only, and they are counted under `body_not_read`;
  - every other item keeps its body and score, compared with a tree where the file is removed;
  - the skipped file's own includes are never opened (open hook);
  - the audit counts one skip under that cause, and no path or name appears.
- **Package merge with a skipped file (3.3).** Expected results come from Core's merge run on the tree with the file
  removed: automation list order; a script key only in the skipped file; a split script key (searched with the part
  read); the scalar-collision quirk; a duplicate `id` across a skipped and a read file.
- **Confinement:**
  - `../` escape; an absolute path (`!include /etc/hostname`-style); a final-component symlink; a parent-directory
    symlink swap;
  - a symlink `extra.yaml` → `secrets.yaml` inside the mount, both explicit and found by a walk (M-1);
  - a symlink `a.yaml` → `b.txt`, and a non-`.yaml` include;
  - a symlink into a deny-floor directory under an allowed name;
  - the `/proc/self/fd` identity check: a mismatch, and an unavailable `/proc` (injected); both are refusals;
  - the check order: each refusal is raised before any open, which the open hook proves;
  - FIFO, device and directory targets;
  - each deny-floor rule and role exception;
  - a blueprint include outside `blueprints/<domain>/`: `body_not_read` for that item only (M-2);
  - **the root probe (M-5):** `/homeassistant` only, `/config` only, both, neither, a base without
    `configuration.yaml`, and a base whose `configuration.yaml` is a symlink to a secrets file. Each records its audit
    basis.
- **Bounds:** each bound at N and N+1, with its scope from 6.3: the per-file byte bound on a package file (skip) and
  on `configuration.yaml` (whole-source); the per-item node bound (item-level); the per-search bounds and the
  deadline, with an injected clock (whole-source).
- **Packages:** list and dict merges, `_recursive_merge` quirks, invalid packages, labelled domain keys.
- **Blueprints:**
  - substitution, defaults, hidden fields, section inputs;
  - each Core-equivalent failure gives the instance corpus;
  - Engineering refusals give `body_not_read` for that item only, never `body_source_failed` (M-2);
  - a per-search bound reached by blueprint content is still type-level;
  - a `!secret` in an instance input under an ordinary input name, substituted under an ordinary key: the name is
    matched;
  - the same input substituted under a credential key: withheld (substituted path);
  - an input named like a credential (for example `password`), substituted under an ordinary key: withheld (written
    path, `use_blueprint → input → password`), and the same for a literal there.
- **Mapping:** every 3.9 row and every unmappable case; the counts.
- **Scenes:**
  - 3.8 qualification;
  - the registry name;
  - the icon override;
  - malformed attributes;
  - integration scenes with and without a registry row.
- **Helper parity (L-3, M-3):**
  - a degraded automation outcome no longer changes helper rows;
  - a helper page that carries a non-empty `automations`, `scripts` or `scenes` bucket is still refused after the
    swap.
- **Reference names (D-1).** Each case is checked against the governed configuration read of the same synthetic
  fragment (`E:providers/upstream_yaml_reader.py`): search shows a name only where that read shows it.
  - `password: !secret synthetic_pw`: the name is matched (the immediate holding key).
  - `notify: {password: !secret synthetic_pw}` is matched the same way; `auth: {password: !secret synthetic_pw}` is
    withheld, because `auth` is itself a credential key (`_YAML_EXACT_KEYS`) and is not the reference's holding key;
    `password: {user: !secret synthetic_pw}`, a mapping under a credential key, is withheld.
  - `password: [!secret synthetic_pw]` (a list under a credential key): withheld.
  - a reference inside a mapping or list under a connection key (for example `db_url: {x: !secret synthetic_n}`):
    withheld.
  - a malformed name (`!secret "bad name!"`) and a name that fails the screen (for example one that contains a
    synthetic known-secret value): withheld.
  - `!env_var SYNTHETIC_VAR synthetic_default`: the name is matched; the default and the words `default_redacted`
    match nothing, and no flag exists in the corpus.
  - a query for `secret` or `!secret` gains no match from references.
  - Non-canonical keys (r3, 0.2 F-1), each required to match the configuration read of the same fragment:
    `Password: !secret synthetic_pw` (the name is matched, as under `password`); `pass%77ord: !secret synthetic_pw`
    (the same, through percent-decoding); `PIN: "2468"` (withheld); `URL: {x: synthetic_value}` (withheld, a
    mapping under a connection key).
- **Rule K:**
  - markers as keys;
  - credential keys (including the bare `code`, `pin` and `passcode`) at every depth, and credential shapes;
  - the same keys written in other forms (r3, 0.2 F-1): upper and mixed case (`PIN`, `CODE`, `Passcode`,
    `Password`), percent-encoded (`pass%77ord`) and full-width, and connection keys such as `URL` and `DbUrl`. A
    property test over generated spellings of every key in rule K's key set requires `_withheld` to agree with the
    configuration read of the same fragment;
  - a dict, list or non-string scalar under a connection key: withheld;
  - a string leaf that contains a synthetic known-secret value (the widened tuple, 4.2): withheld whole;
  - a mapping key that fails the key screen: its whole mapping is withheld;
  - the filter is query-independent (property test: the corpus is identical across 1,000 random queries);
  - `_withheld` is the only withholding decision (AST: no other function in the module returns a withheld leaf).
- **Standing disclosure (D-5):** `metadata["config_bodies"] == "files_as_saved"` when an automation or script body
  was searched, including with some name-only rows; absent when neither type was searched and when both were
  `body_source_failed`. The reply is not marked partial by it, and `warning_codes` does not contain it.

### 9.2 Safety tests

- **AST.** The extended invariant in 8.3.
- **Open hook.** A recording wrapper on `os.open`, `open` and `os.scandir` during full searches over a synthetic tree.
  - The tree has `secrets.yaml` in every directory, plus a symlink `extra.yaml` → `secrets.yaml` (M-1), both
    explicitly included and in a walked directory.
  - The test resolves every recorded path. It asserts that no file whose resolved basename is a secrets name, and no
    path outside the mount, is ever opened.
- **Environment hook.** `os.environ` and `os.getenv` are replaced by tripwires during the search; any access fails
  the test.
- **Non-interference canary.** One synthetic tree, two variants of `secrets.yaml` (root and nested), the Core-side
  environment and the Engineering-side environment, each with unique canary values. The tree includes files that are
  skipped under several closed causes (D-3); the tree's files hold no copy of an Engineering-side (iii) value (4.2). Every query mode is run,
  including each canary, its substrings, digits only, keys, bools and `inf`/`nan`.
  - **Comparison (L-1).** Across the variants, these must be identical:
    - the canonical reply (JSON with sorted keys);
    - the canonical audit fields, excluding `duration_ms` and timestamps;
    - the captured log records (M-4: a handler at DEBUG on the root logger plus stderr capture), excluding
      timestamps;
    - the skipped-file counts per cause.
  - **No canary byte** may appear anywhere in the reply, the audit record (duration included) or the captured logs.
    - Canary values are at least 12 characters, and digit-only canaries at least 12 digits, so no duration or count
      can equal one by chance.
  - **Log content.** Every record the source writes holds only a closed cause and a type: no path, mark or snippet.
    A fixture with a YAML syntax error on a line holding a rule-K literal proves that the literal never reaches the
    logs.

### 9.3 Differential test against the sub-call (the parity proof)

A generator is checked in under `D:evidence/hamcp537/`, after `D:evidence/hamcp501/f1/generate_body_match_fixtures.py`
and its `provenance.json`.

- **Expected component results.**
  - Load each synthetic tree with pinned annotatedyaml 1.0.2 and Core 2026.11.3's package merge and automation and
    script validation, using synthetic secrets and environment, to get each entity's `raw_config`.
  - Run pinned ha-mcp 9.2.0's `_search_config_surface` (`HM:search_config.py:31-112`) over stub entities, with its
    scrub.
- **Native results** on the same tree.
- **Assertion.** The difference equals the declared expected-difference list exactly:
  - secret, environment and rule-K leaves;
  - id-less, alias-less items;
  - any other 7.3 row.

  Nothing else may differ.
- **Provenance.** Exact commits and wheel hashes, the generation command, and the rule that fixtures are generated,
  never hand-edited.
- **Where it runs.** In a disposable venv under the worktree's `.artifacts/` only. Pinned third-party code is run
  there as test tooling, never imported by Engineering.

### 9.4 Mutation check

This follows the `D:evidence/hamcp501/f1/body_match_mutation_check.py` pattern. Each of these mutants must fail at
least one test:

- a reference name is shown under a credential key that is not its own holding key, or inside a list or mapping
  under a credential or connection key (D-1);
- a reference name that fails the name pattern or the reader's screen is shown;
- a reference contributes tag text, a `secret_ref`/`env_var_ref` key or a default flag;
- the `EnvRef` default is kept;
- the blueprint input check at the written path is removed (only the substituted path is checked);
- the mapping-key screen or the connection-key rule is removed from rule K;
- a secrets basename is allowed;
- `O_NOFOLLOW` or the realpath check is dropped;
- a deny-floor rule is dropped;
- rule K is dropped;
- the filter sees the query;
- an alias-uniqueness or duplicate-id check is dropped;
- the deadline or a byte bound is off by one;
- the blueprint fallback uses the substituted body;
- a type whose `configuration.yaml` is unreadable still body-matches;
- a one-file refusal on a package or include fails the whole type (D-3);
- a skipped file's own includes are still opened, or its items stay searchable;
- the skip decision for an explicit `!include secrets.yaml` runs after a `realpath` or open of that path (check 0
  moved after check 1);
- a skipped file is not counted, or is counted under the wrong cause;
- `metadata["config_bodies"]` is emitted as a warning or a reason, or is always present (D-5);
- the alias-cycle check is dropped: the cycle test must fail on its two-second limit (H-1);
- the builder hands the loaded objects to the scorer instead of a fresh copy;
- a path check runs on the written name only, not the resolved path, or after the open (M-1);
- a `/proc/self/fd` failure is treated as a pass;
- a blueprint-local refusal fails the whole type (M-2);
- the source logs exception text (M-4);
- Row 25 drops the `automations` bucket name (M-3).

### 9.5 Validation and review

- **Tier.** Runtime source changes need the Full/Evidence tier on a stable review candidate before independent
  review (root `AGENTS.md`, default workflow).
  - The release-base exception applies to sub-PRs into `release/2.12.0`.
  - Evidence runs on the final release head, under the scriptbox heavy-job rules.
- **Reviewers (D-9, DECIDED): one Codex round for the whole feature.**
  - **PR 1, the unwired loader** (nothing reachable): Cursor.
  - **PR 2, the swap** (where the source becomes reachable): Codex, one round, high effort, read-only, launched as
    `codex exec -c approval_policy="never" -s read-only`, with `search/config_files.py` in scope in full. Trust it
    only with an `approval: never` / `sandbox: read-only` log header.
  - **This design document's docs PR:** Cursor (docs-only). r2 is reviewed there, not before.
  - The author runs the tests a read-only reviewer cannot and hands over that evidence.
  - One reviewer per PR for its whole life, recorded on the register row with its model.

---

## 10. Question 9: size estimate and decisions

### 10.1 Size: L

Two PRs on the 2.12 release branch.

- **PR 1, unwired.** `config_files.py` (loader, confinement, bounds, per-file skip, packages, blueprints, corpus,
  `_withheld`) plus its unit, safety and mutation tests. About 1,000 to 1,400 source lines and 1,700 test lines.
  Reviewer: Cursor (D-9).
- **PR 2, the swap.**
  - Native records, mapping, scenes from states, codes and description;
  - retirement (net source shrinks by about 300 to 400 lines);
  - the differential generator and goldens;
  - the AST invariant update.

  (r3: the hamcp511 golden regeneration r2 listed here is withdrawn; 0.1 item 1.)

  About 500 source lines and 1,000 test and evidence lines. Reviewer: Codex, one round, high effort, read-only, with
  `config_files.py` in scope in full (D-9).
- **The docs PR** (this design, at 2.12 open). Reviewer: Cursor.
- **Risk drivers.** Package and blueprint semantics (ported Core code, including the merge with a skipped file),
  confinement and the resolved-path check order, the per-file skip scopes, alias handling, and the corpus filter
  (rule K and reference names). Each is isolated in PR 1 behind tests before any reachability.
- **Build-time open item (M-5).** Cite the Supervisor source for the `homeassistant_config` mount path at the
  supported Supervisor version. The root probe stays either way.

### 10.2 Decisions (DECIDED)

**Authority.** Josh, 2026-11-28, verbatim: "Approved". Source: architect block
`~/handoffs/architect-outbox/release-2120-design-537-decisions.md` (sha256 `a77c55ba4819...`), which quotes it. Josh
gave it to the HA MCP Architect, answering the architect's revised recommendations (architect review file, section
"Revision 2026-11-28"); it was relayed to this session, not given in it. It decides D-1 to D-9 below. It approves no
protected file, build, branch, PR or code, and no live Home Assistant access.

| ID | Decision (DECIDED) | Where in this design |
|---|---|---|
| D-1 | **Changed from r1.** `!secret` and `!env_var` reference **names** are matchable, where a configuration read shows them. The value never is; the `!env_var` default stays withheld. The name alone enters the corpus. | 4.3 "Reference names", 3.6 step 3, 5 (description), 7.2, 7.3, 9.1 |
| D-2 | As recommended: retire the A'+ numeric trigger for automation, script and scene; keep it for helpers. No condition on HAMCP-545 shipping first: rule K carries the bare `code`/`pin`/`passcode` keys from the first build. | 4.6, 4.3 rule K |
| D-3 | **Changed from r1.** Per-file skip with a count. A refusal or failure that belongs to one tree file other than `configuration.yaml` skips that file only; its loaded entities are name-only, counted under `body_not_read`. Type-level `body_source_failed` is for whole-source failures only. Blueprint-local refusals stay item-level. The per-file byte bound is sized for real files (4 MiB proposed, 6.3). | 3.2, 3.3, 3.10, 4.2, 6.2 to 6.4, 7.3, 9.1, 9.2 |
| D-4 | As recommended: scenes from state attributes. | 3.8 |
| D-5 | **Changed from r1.** Keep the tool-description sentence and the `config_files_differ` warning (L-2 text). No always-on warning. The standing "files as saved" note is the closed, non-warning `metadata["config_bodies"] = "files_as_saved"` field. | 5, 3.10, 7.3 |
| D-6 | **Restated.** Not gated on HAMCP-536. The first build uses the current key and shape predicates plus `code`/`pin`/`passcode`, and switches to HAMCP-536's shared rule when it exists, at one call site (`_withheld`). | 4.3 rule K |
| D-7 | As recommended: the sub-call is a test oracle only; no runtime fallback. **Josh did not choose the one-release fallback.** | 8.4 |
| D-8 | As recommended: the additive `config_files` declaration on `ha_search`. | 6.1 |
| D-9 | **Changed from r1.** One Codex round for the feature. PR 1 (the unwired loader): Cursor. PR 2 (the swap): Codex, one round, high effort, read-only, with `search/config_files.py` in scope in full. This design's docs PR: Cursor. The 6.6 file list is the **proposed** list, **not approved**; each file needs Josh's named OK, by file name, when 2.12 opens. | 6.6, 9.5, 10.1 |

### 10.3 Pre-build evidence (the architect is arranging it)

Recorded here as the architect block lists it. Neither item has been run; neither is part of this design session.

- **Mount proof.** One live `get_blueprint` success in the 2.11.0 installed acceptance. It reads the same mount, so
  it proves the mount root (M-5, 3.1) at no extra cost.
- **A count-only shape read of the live configuration tree.** File counts and sizes, and the files a refusal would
  skip (6.2's closed causes). Counts and sizes only: no names of secrets, no content. It also calibrates the 6.3
  bounds: the largest selected file against the 4 MiB per-file bound, and the total bytes and file count against the
  per-search bounds.
- If either shows a problem (no mount, or a real file near a bound or hit by a refusal), the build PR revisits the
  bound or the refusal with that evidence before the swap.

---

## 11. Out of scope (other rows)

- Dashboard search's resolved-secret confirmation (audit F3).
- `dependency/provider.py` still sending `automation/config` and `script/config` (triage correction).
- `get_automation_config` and contract-v1 plans (HAMCP-536).
- Template tools (F5).
- A native flow-helper source.

HAMCP-537 changes none of these.

---

## 12. Source index (all read only)

**Engineering at `7d440d17`:**

- `search/configs.py`: 1-60, 200-339, 340-481;
- `search/subcalls.py`: 1-142, 194-210, 346-406;
- `search/scoring.py`: 1-80, 185-351;
- `search/core_contracts.py`: 73, 94-184;
- `search/reply.py`: 100-260, 355-395 (111-118 warnings, 364-366, 383 partial);
- `search/entities.py`: 290-351;
- `tools/compatibility.py`: 75, 855-902;
- `tools/incident_logs.py`: 27-49;
- `dependency/provider.py`: 128-131, 2165-2196;
- `providers/upstream_yaml_reader.py`: 1-40, 135-142, 244-261, 439-490 (credential and connection keys,
  `_YAML_EXACT_KEYS` 454-458), 572-580, 905-962 (`screen`), 1000-1035, 1110-1205 (credential and connection paths,
  malformed references), 1308-1324, 1485-1493, 1532-1536;
- `providers/upstream_reads_9_2_keys.py`: 310-334, 400;
- `providers/upstream_read_gateway.py`: 86, 936-944, 1012-1026, 1335-1356 (the known-secret tuple), 4263, 4376;
- `D:HAMCP_196_ADDON_PERMISSIONS_REVIEW.md`: 143-148;
- `ha_core_readmission/routes.py`: 292, 330-345, 432-490, 798-818;
- `tools/search.py`: 78-136 (`SearchRuntime.known_secrets`, the metadata fields, partial auditing);
- `sanitization.py`: 243-244, 464;
- `config.yaml`: 2, 20-21;
- `requirements.txt`: 5;
- `T:test_hamcp481_native_search_engine.py`: 697-740;
- `T:test_hamcp501_native_search_cutover.py`: 98-148; `T:test_real_ha_contract_gate.py` (`subcall_route` checks);
- `scripts/exact_image_read_gateway_acceptance.py`: 1560-1578; `scripts/real_ha_contract_tests.py`: 4105;
- `D:evidence/hamcp501/f1/`.

**Core 2026.11.3:**

- `config.py`: 45, 645-665 (660-662 the scalar collision), 667-797, 996, 1051-1062;
- `components/config/view.py`: 85-96, 161-165, 244-249;
- `components/config/automation.py`: 18-50;
- `components/automation/`: `__init__.py` 210-229; `config.py` 44, 91-215, 309-337; `util.py` 60-70, 85-89, 98-112;
  `entity.py` 90-97, 159, 303, 307-318;
- `components/script/`: `config.py` 51, 111-229; `entity.py` 131, 254;
- `components/blueprint/models.py`: 170-213, 245-262;
- `helpers/config_validation.py`: 382;
- Scene: 28-56; HAScene: 91-109, 131-137, 252-279, 321-386.

**annotatedyaml 1.0.2:**

- `loader.py`: 16, 41-105, 125-150, 156-240, 242-379;
- `constructors.py`: 20-95;
- `input.py`: 43-56;
- `const.py`: 3.

**ha-mcp 9.2.0 `51e3aac7`:**

- `search_config.py`: 31-196;
- `search_score.py`: 103-249;
- `secrets.py`: 17-143;
- `search.py`: 234-256, 311-335.

**PyYAML 6.0.2** (the worktree venv named in the review facts): I ran an alias-identity check under `SafeLoader` and
`CSafeLoader` on synthetic strings. A one-node cycle is the same object, and diamond aliases are shared objects.

**PyYAML 6.0.2 bound sizing (r2, D-3):** system `python3 -I` 3.13.5 on scriptbox, with libyaml, 2026-11-28, on
synthetic UI-shaped automations only. Scratch scripts: `<worktree>/.artifacts/design537/scratch/bound/measure.py`
and `time_only.py` (not committed). Results in 6.3 "Sizing".

**Reviews:**

- `~/handoffs/architect/reviews/cursor-audit-secret-exposure.md` (F4, F9);
- `~/handoffs/architect/reviews/2026-11-27-cursor-audits-triage.md`;
- `~/handoffs/architect/reviews/cursor-check-f1-f2-secret-resolution.md`;
- `~/handoffs/architect/reviews/cursor-hass-mcp-admin-design537-r1.md` (this design's review 1; r1 answers it);
- `~/handoffs/architect/reviews/2026-11-27-design-537-secret-safe-bodies.md` (the architect's read, with
  "Revision 2026-11-28").

**Decisions:** `~/handoffs/architect-outbox/release-2120-design-537-decisions.md`, sha256 `a77c55ba4819...` (10.2).
