# HAMCP-621: native `list_themes` (design, release 2.16.0)

Status: DESIGN ONLY, prep before any protected edit. Josh D74 (relayed by the architect, verbatim):
"QAu (a) plus the three small ones: also build the theme list and connect Matter diagnostics and service
translations in 2.16." Protected files for this item come by name; none is edited until Josh answers Q-AW and the
architect or orchestrator say so. Not an approval of any edit.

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
mappings, is `invalid_response`; a failed command is unavailable. A blank or oversized name is dropped and
disclosed (`malformed_rows`). No fallback to ha-mcp.

## 4. Wiring (pattern: `list_repairs` for the read, `list_zones` for the registration)

Protected, by name (all `hass_mcp_engineering_beta/ha_mcp_engineering/`): `native_reads/contracts.py`,
`native_reads/service.py`, `tools/native_reads.py`, `tools/registry.py`, `search/core_contracts.py` (one `CoreRead`
and one SHAPES row), `search/core_reads.py` (`project_themes`, a `theme_names` session method),
`ha_core_readmission/routes.py` (`"list_themes": ("core.basic_websocket_read",)`), `providers/routing.py`,
`routing.py`, `capabilities.py` (two rows; stay inside the 56,000-character `list_capabilities` bound).
`native_reads/projections.py` only if a row is more than a name.

Extra-fields hook (architect ruling 2026-12-10): `default_theme` and `default_dark_theme` are reply-level, so
`_list`/`_head` in `native_reads/service.py` gain a small opt-in hook. `ListContract` declares `extra_fields`, a
fixed tuple that defaults to `()`; only `THEMES` declares `("default_theme", "default_dark_theme")`. The hook takes
only those allowlisted names, never an arbitrary key. A negative test pins that `list_zones` and `list_scenes`
replies are byte-unchanged (digests captured from the unmodified tip `819bf7c3`) and that every other
contract's `extra_fields` is empty.

## 5. Tests and tier

`tests/test_hamcp621_native_themes.py` (red until the implementation lands). Fast + CI only (release/* exception);
independent review by Cursor, one round plus at most one delta. Not checked here: a live Home Assistant.
