# HAMCP-621: native `list_themes` (design, release 2.16.0)

Status: built in HAMCP-621 (draft PR into `release/2.16.0`; Cursor review pending). Josh D74 (relayed by the architect,
verbatim): "QAu (a) plus the three small ones: also build the theme list and connect Matter diagnostics and service
translations in 2.16." Josh's named OK D75 ("Q-AW yes all 4", `architect-outbox/release-2160-named-oks.md`) covers the
protected files named in section 4. Not checked here: a live Home Assistant.

## 1. Twin and purpose

The delegated `ha_get_system_health` `themes` section (`providers/upstream_platform_reads.py`: cap 64,
`themes_truncated`, `default_theme`, `default_dark_theme`) is the only theme read today. A native `list_themes`
replaces it as the theme read, so system health keeps only the radio sections delegated and dropping `themes` from
the system-health required set loses no feature (HAMCP-621 outcome). Removing the delegated section is NOT part of
this PR: it belongs to HAMCP-601/652 (architect, via the orchestrator).

## 2. Core facts (checked at tags 2026.12.0 and 2026.12.1; the file is byte-identical)

`homeassistant/components/frontend/__init__.py`, `websocket_get_themes` (lines 779-805):

- command `{"type": "frontend/get_themes"}`; no arguments; no `require_admin`.
- normal reply `{"themes": hass.data[DATA_THEMES], "default_theme": ..., "default_dark_theme": hass.data.get(...)}`:
  `themes` maps name to a CSS-variable mapping; `default_dark_theme` is always present, a name or `None`.
- `recovery_mode` or `safe_mode`: `{"themes": {}, "default_theme": "default"}`, **no `default_dark_theme` key**.
- `"default"` is the built-in theme and is never a key of `themes`.

## 3. Projection

`list_themes(limit?, cursor?)` pages 1-200 (default 100) by `name` with the PC-1 cursor; sorted; a changed set
refuses the cursor. Rows are `name` and `invalid_fields` only. No CSS variable name or value is read into a row.
The reply also carries `default_theme` and `default_dark_theme` (the dark one `null` when absent or `None`).
Schema `theme-list-v1`, profile `theme-list-read-v1`, capability `configuration_definitions`.

Safe-mode disclosure (architect, 2026-12-10): `themes == {}` with no `default_dark_theme` key is partial with
reason `themes_not_loaded` (Home Assistant may be in safe or recovery mode, so its themes are not loaded). A real
empty set carries the key (`None`) and stays complete. A non-mapping reply, or `themes` that is not a mapping of
mappings, is `invalid_response`; a failed command is the closed `sources_unavailable` refusal every native list uses. A blank or oversized name is dropped and
disclosed (`malformed_rows`). No fallback to ha-mcp.

## 4. Wiring (pattern: `list_repairs` for the read, `list_zones` for the registration)

Protected, by name (all `hass_mcp_engineering_beta/ha_mcp_engineering/`): `native_reads/contracts.py`,
`native_reads/service.py`, `tools/native_reads.py`, `tools/registry.py`, `search/core_contracts.py` (one `CoreRead`
and one SHAPES row), `search/core_reads.py` (`project_themes`, a `theme_names` session method),
`ha_core_readmission/routes.py` (`"list_themes": ("core.basic_websocket_read",)`), `providers/routing.py`,
`routing.py`, `capabilities.py` (two rows; stay inside the 56,000-character `list_capabilities` bound).
`native_reads/projections.py` is not needed: a row is a name.

Extra-fields hook (architect ruling 2026-12-10): `default_theme` and `default_dark_theme` are reply-level, so
`_list`/`_head` in `native_reads/service.py` gain a small opt-in hook. `ListContract` declares `extra_fields`, a
fixed tuple that defaults to `()`; only `THEMES` declares `("default_theme", "default_dark_theme")`. The hook takes
only those allowlisted names, never an arbitrary key. A negative test pins that `list_zones` and `list_scenes`
replies are byte-unchanged (digests captured from the unmodified tip `819bf7c3`) and that every other
contract's `extra_fields` is empty.

## 5. Tests and tier

`tests/test_hamcp621_native_themes.py`. Fast + CI only (release/* exception);
independent review by Cursor, one round plus at most one delta. Not checked here: a live Home Assistant.

## 6. Implementation notes

- `search/core_reads.py` `project_themes` validates the reply and returns `names` (sorted), `loaded`, `default_theme` and
  `default_dark_theme`; `loaded = bool(themes) or "default_dark_theme" in reply`. A default of the wrong kind, or the
  dark key absent while themes are present, is `field_drift`. The session method `theme_names` is one `websocket` command.
- `native_reads/service.py` `_extra` sanitizes the allowlisted values with the list's cleaner and returns them with their
  redaction tally; the tally is counted in every page head so sanitization stays disclosed. For a list with no
  `extra_fields` it returns nothing and the reply is byte-identical to before (pinned for `list_zones` and `list_scenes`).
- `capabilities.py`: the provider-matrix detail row is kept to the minimum text because the `list_capabilities`
  `provider_matrix` section is within a few characters of its 56,000-character bound.
