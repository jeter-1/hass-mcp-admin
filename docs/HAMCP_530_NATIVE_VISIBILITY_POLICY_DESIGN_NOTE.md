# HAMCP-530 Native Visibility Policy: Design Note (2.14.0, build in 2.15)

Status: design note only. It changes no runtime, test, schema, option, version or protected path.
Base: `origin/release/2.14.0` = `a6ad57400a147c16914d227ed75238fff8601116` (2.4.2-beta.18 in progress).
Citations are at that base, relative to `hass_mcp_engineering_beta/ha_mcp_engineering/` unless a full path is
given. Every open choice below is marked [JOSH]: this note recommends, it does not decide.

## 0. Why this note, and what it decides

- **Sheet B7.** The 2.14.0 decision sheet's row 530-1 offered "build native visibility policy in 2.14
  (config.yaml options, protected)" or "design note in 2.14 (docs, Cursor), build 2.15". Josh approved the
  sheet as recommended ("Approve sheet as recommended", 2026-12-02, as relayed by the architect). The
  recommendation was the design note, so 2.14.0 ships this note and no build.
- **Q-V.** Josh, 2026-12-03, as relayed by the architect, verbatim: "Qp 1 / QV 1 / QO 1". The architect's record
  of Q-V 1: "native list_labels/list_categories may return text naming a hidden entity id; disclose in SECURITY.md
  and the release notes (docs row); revisit with HAMCP-530 in 2.15." Section 4 is that revisit's starting point.
- **Q-P.** The same answer, "Qp 1". The architect's record of Q-P 1: "keep all 9 B8 twins in 2.14 (none met
  "returns everything the twin returns" on a6ad5740). NO retirement PR in 2.14; B3's branch and the per-twin gap
  lists go to 2.15 (HAMCP-601). The native reads ship and are preferred."
- **Decided here:** nothing. The note records the current behavior, the gap to ha-mcp, the choices the 2.15
  build needs, and a recommended build plan.

## 1. Current native behavior (2.14.0)

- **Search.** Native `search` applies only the entity registry's `hidden_by`: "ha-mcp 9.2.0's visibility filter
  is not ported (HAMCP-499). The only hidden set is the entity registry's ``hidden_by``, and ``include_hidden``
  false removes it." (`search/entities.py:22-24`). `include_hidden` defaults to true (`search/engine.py:107`).
- **Superseded port.** `docs/HAMCP_481_NATIVE_SEARCH_DESIGN.md` §3.7 keeps the original 9.2.0-parity design under
  "Superseded". §10.2 records why it was dropped: Josh decided on 2026-11-25, as relayed, that native search
  ships without the filter, because "the filter, its enforce mode and Assist exposure are all off in this
  house" (Josh's screenshots, as relayed). That is a relayed observation from 2026-11-25. This note did not
  re-observe it.
- **Other native reads.** No native tool reads ha-mcp's hidden set. `docs/HAMCP_591_NATIVE_LISTS_DESIGN.md`
  §15.2 lists, per HAMCP-591 tool, what a hidden entity changes in a house with the filter on. §14.6 covers
  `get_overview`. `docs/SECURITY.md` carries the matching "No ha-mcp visibility filter" disclosures (e.g.
  `:1590`).
- **Labels and categories.** `list_labels` and `list_categories` (`native_reads/service.py:236-280`) project
  each label or category row with no entity-id field. An entity id that someone wrote into a label's name,
  description or icon, or a category's name or icon, is returned as text (591 design §15.2). Source cannot say
  whether real label text names entity ids. Under ha-mcp's enforce mode, the twin refuses a reply that would
  name a hidden id (591 design §15.2, from ha-mcp `visibility/enforcement.py`).
- **Assist exposure.** Native never sends `homeassistant/expose_entity/list` (`security_metadata.py:22`,
  `search/core_contracts.py:106-112`). `get_assistant_exposure` reads one entity's registry entry and projects
  the known assistants' stored `should_expose` (`search/core_contracts.py:106-112`,
  `native_reads/service.py:507-521`). A `list_entity_registry` lookup (1-100 `entity_ids`, or one `unique_id`)
  also serves each row's allowlisted `should_expose` options and its `categories`
  (`tools/compatibility.py:2863-2874`, `2973-2994`, `3020-3021`, `3047-3054`). No native read gives the
  exposure of every entity at once.
- **Twins.** The architect's record of Q-P 1 keeps the B8 twins in 2.14 (§0). Where a client calls a
  delegated twin, ha-mcp's own filter applies if it is on.

## 2. What ha-mcp 9.2.0's filter does

From the HAMCP-481 design §3.7 (ha-mcp `src/ha_mcp/` at `51e3aac7`) and the 591 design §15.2. This note did
not re-read ha-mcp source.

- **Configuration.** `entity_visibility.json` in ha-mcp's own data directory (`visibility/persistence.py:14`).
  Its fields include `enabled` and `enforce`, and the category, area, label, allow, deny and Assist-exposure
  dimensions (`visibility/model.py:60-93`). `enforce` defaults to false.
- **Hidden set.** `load_hidden_set` (`visibility/resolver.py:840`) resolves the configuration to entity ids.
  For search it fails open: an unloadable configuration gives an empty set and a warning. Strict mode, which
  fails closed, is used only by enforce.
- **Declutter.** The filter only declutters `ha_search` and `ha_get_overview`: hidden entities leave the entity
  results, group member lists and overview counts.
- **Enforce.** With enforce on, ha-mcp gates every tool call except `ha_get_skill_guide`, `ha_search_tools`
  and `ha_dev_*` (and `ha_report_issue` unless `restrict_report_issue` is set):
  - an argument that names a hidden id exactly is refused as `ENTITY_NOT_FOUND` before the tool runs;
  - an argument that embeds one, or output that would name one, is refused with `ENTITY_VISIBILITY_ENFORCED`,
    and the error names no id;
  - `ha_get_state` omits the hidden parts of a visible entity's JSON and adds a warning. Output that cannot
    carry the warning, or still names a hidden entity, is refused, and an exact hidden id in its arguments is
    concealed as `ENTITY_NOT_FOUND`, as for any other tool (591 design §15.2);
  - search configuration records that reference a hidden entity are scrubbed with no count. The legacy path
    scrubs before paging; the component path scrubs after paging, and a short page that is not the last
    fails closed (481 design §3.7 and §10.7, W4 disclosure 1).

## 3. Choices for the 2.15 build [JOSH]

HAMCP-530's row says "without depending on ha-mcp's settings channel": native does not read ha-mcp's
`entity_visibility.json` or its settings UI. Engineering keeps its own policy.

### 3.1 Where the policy lives [JOSH]

- **(a) Add-on options.** New keys in `hass_mcp_engineering_beta/config.yaml` `options` (`:26`) and `schema`
  (`:65`), read at start. Changing the policy means editing the add-on configuration; whether that needs an
  add-on restart, or an options reload is enough, is not checked (section 6). There is no new MCP write
  surface. `config.yaml` is a protected path, so the build needs Josh's named OK for that file.
- **(b) A governed Engineering setting** in Engineering's `/data`, changed through a plan, exact-hash approval
  and read-back. This is a new write surface, a new persisted format and a security architecture change. It
  needs its own scope, negative tests and a security section.
- **Recommendation:** (a). It adds no write path, and the policy changes rarely.

### 3.2 Which dimensions [JOSH]

ha-mcp's dimensions are deny ids, allow ids, areas, labels, categories and Assist exposure.

- **Deny and allow ids** need no registry read.
- **Areas and labels.** Native's bulk entity-registry projections keep `area_id` and `labels`
  (`tools/compatibility.py:3101-3112`; `search/core_contracts.py:357-362`). An effective area, as search
  uses it, also needs the device registry (`search/entities.py:174`); device labels likewise
  (`search/entities.py:177`).
- **Categories.** `list_categories` returns scope, name, icon and timestamps, with no member entity id
  (`native_reads/projections.py:65-76`; 591 design §15.2). The bulk projections above omit `categories`.
  Only a `list_entity_registry` lookup serves an entity's `categories`, for 1-100 ids at a time. A
  full-registry category source is not established from current projections (section 6).
- **Assist exposure** needs every entity's exposure. Native has the one-entity `get_assistant_exposure` and
  the bounded lookup above. Two full-house sources are possible:
  - each registry entry's `options`, if Core's bulk `config/entity_registry/list` reply carries them (not
    checked; native's bulk projections omit `options`);
  - `homeassistant/expose_entity/list`, which is excluded today (`security_metadata.py:22`) and would be a new
    admitted read.
- **Recommendation:** deny ids, areas and labels first. Categories and Assist exposure follow only after a
  full-registry source is named, checked and admitted.

### 3.3 Which native reads it applies to [JOSH]

The filter applies at one of three levels. Each level includes the levels above it.

1. **Declutter, as ha-mcp.** Native `search` (the entity bucket before scoring and paging, and group members)
   and `get_overview` (counts and the named `update.*` ids).
2. **Every native read that lists entities.** The HAMCP-591 tools in 591 design §15.2: scenes, groups, helpers,
   zones and todo lists. Also the registry, state and history reads.
3. **Enforce.** Argument gates and a reply check on every native tool, as in §2. This covers free text such as
   label and category names (section 4). Each tool needs a refusal that names no id. Errors and audit must also
   name no hidden id.

- **Recommendation:** build level 1 with an off-by-default option. Then design level 3 as a separate, reviewed
  step: it touches every tool's reply path, and it is a security control (Codex-eligible under the review
  policy).

### 3.4 Failure behavior [JOSH]

- ha-mcp fails open for declutter and closed for enforce.
- **Recommendation:** an Engineering policy that is set but cannot be resolved fails the read closed, with a
  reviewed reason. An unset policy is off. Native never treats an unknown state as off (481 design §3.7, last
  bullet, kept from revision 4).

### 3.5 Disclosure

- When the policy is on, a fixed note says so, with no count and no id. This follows 481 design §3.7's
  superseded `visibility_filter_active` note.
- A visibility omission never sets `partial` or adds a reason that could act as an oracle.

## 4. Q-V: label and category text (revisit in 2.15)

**2.14.0 behavior, kept by Q-V 1.** Native `list_labels` and `list_categories` return their text unchanged. The
disclosure sentences in `docs/SECURITY.md` and the release notes belong to the orchestrator's docs row, not
to this PR.

**2.15 options [JOSH]**, once a native policy exists:

- **V-a.** Keep the text, with disclosure. Labels and categories carry no entity-id field, and their text is
  set by the house's own admin.
- **V-b.** Under enforce only, refuse a reply whose label or category text names a hidden id, as the twin does.
  This needs ha-mcp's matcher, or a reviewed native one. A refusal of the whole page lets one label block
  every label.
- **V-c.** Under enforce only, omit the matching row, with no count. This leaks less than V-a and blocks less
  than V-b, but it is not twin parity.

**Recommendation:** V-a under level 1, and V-c if level 3 is built. With no policy (2.14 today) there is no
hidden set, and nothing to match.

## 5. Build plan (2.15)

Each step is one PR into the 2.15 release branch.

1. **Policy model and options** (`config.yaml`, protected; needs Josh's named OK for that file). A closed
   schema, validated at start, plus the resolver from the 3.2 dimensions that have an established source
   (deny ids, areas, labels) to an entity-id set over native's own reads. Synthetic fixtures only.
2. **Level 1 declutter** in native `search` and `get_overview`.
   - Class tests first: a hidden id never appears in records, members, counts, `applied`, notes, warnings or
     partial reasons.
   - Totals and paging keys count only visible records.
   - One mutant per guard, with a passing baseline first.
3. **Disclosure** in `docs/SECURITY.md`, `TOOL_AUDIT.md` and the release notes. Update the HAMCP-499/530 rows
   of the read coverage matrix.
4. **Level 2 and 3** only after a further [JOSH] decision on 3.3, with its own design section, negative tests
   and a security review.

The HAMCP-601 twin-gap list for 2.15 is separate. A twin retirement does not depend on this policy, but each
retirement disclosure should say whether the native read applies the policy.

## 6. Not checked

- ha-mcp 9.2.0 source. The behavior in §2 comes from the HAMCP-481 and HAMCP-591 design notes, which cite it at
  `51e3aac7`. It was not re-read for this note.
- Whether Core's bulk entity registry read carries each entry's exposure `options` or `categories`. No
  full-registry category or exposure source is established from native's current projections.
- Whether any real label or category text names an entity id (no live Home Assistant).
- The current state of the ha-mcp filter in the house. The "off" state is Josh's relayed observation of
  2026-11-25.
- ha-mcp's enforce matcher: which text forms it treats as naming an id (591 design §15.3).
- Restart and option-reload behavior of the add-on for policy changes (option (a)).
