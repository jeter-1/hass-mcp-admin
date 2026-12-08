# HAMCP-601 (and 652): replacing `ha_get_skill_guide` (DRAFT, not implemented)

Status: design draft for the 2.16.0 sheet. Josh decides (see **Decision**). No runtime file is changed by this note.

## What ha-mcp serves today (checked against ha-mcp 9.2.0, commit 51e3aac, `src/ha_mcp/server.py:935-1083`)

- `ha_get_skill_guide(file="SKILL.md")` reads one file of the bundled `home-assistant-best-practices` skill. `file` is matched
  exactly against the regular files the skill contains (no path is built from it; traversal and symlinks fail the same lookup).
  The response carries `file`, `uri` (`skill://home-assistant-best-practices/<file>`), `content`, and for `SKILL.md` a `how_to_use` line.
- The content is not in the ha-mcp tree. It is a git submodule, `src/ha_mcp/resources/skills-vendor`, from
  `https://github.com/homeassistant-ai/skills` (branch `main`).
- Engineering's own use is one fixed read: `clients/mcp.py` `BEST_PRACTICES_GUIDE_ARGUMENTS` asks for
  `references/dashboard-guide.md` (strict best-practice read before a governed dashboard write). Every other file is only reachable
  through the public `ha_get_skill_guide` tool.

## Source and licence (checked 2026-12-08 through the GitHub API)

- `homeassistant-ai/skills` is MIT, `LICENSE`: "Copyright (c) 2026 The Unofficial and Awesome Home Assistant MCP Server".
  `main` was `44adb82118b6d802cbc7e64aae15338821654276` when read. ha-mcp itself is MIT (Copyright 2024 Julien).
- MIT permits copying and redistribution if the copyright notice and permission text travel with the copy.
- Sizes at that commit: `SKILL.md` 23,419 bytes; `references/dashboard-guide.md` 32,338 bytes; the other 13 reference files total about 240 KB.
- Not checked: the licence of third-party text quoted inside those files, and whether the skill's wording changed between the
  9.2.0 submodule pin and `main`. The submodule pin for 9.2.0 was not in the source tarball, so the pinned commit is unknown.

## Option A (features-first, architect recommends): ship the guide content inside Engineering, with attribution

- Vendor a pinned copy of `skills/home-assistant-best-practices/` (at least `SKILL.md` and `references/dashboard-guide.md`; whole skill for
  full `ha_get_skill_guide` parity) as package data, with `LICENSE` and a `NOTICE` naming the source repository and exact commit.
- Native read-only tool `get_best_practices_guide(file="SKILL.md")` with the same exact-match file lookup and classified errors
  (unknown file lists the allowed files). Output keeps `file`, `uri`, `content`, `how_to_use`; adds `source_commit` and `license`.
- 652 moves `clients/mcp.py` `execute_best_practices_read` onto the shipped file, so no request to ha-mcp remains for it.
- Cost: about 300 KB of text in the add-on image; a pin to refresh deliberately (a test pins the file list and hashes).
- Risk: stale guidance if the pin is not refreshed; mitigated by hash test plus the `source_commit` field.

## Option B: write Engineering's own guide

- Author a shorter guide covering the same dashboard rules the strict check relies on, owned by this repository.
- No third-party notice. Cost is real authoring and review, and loses breadth of the other references (automations, helpers, templates,
  backups) that `ha_get_skill_guide` serves today, which conflicts with D2 (nothing lost) unless those are also rewritten.

## Option C (cautious, not recommended): drop the public tool, keep only the internal dashboard file

- Ship only `references/dashboard-guide.md`; retire the public `ha_get_skill_guide` with a release-note disclosure.
  Loses the other references. Smallest change; needs Josh's acceptance of the loss.

## Decision

[JOSH] choose A, B or C. The architect (peer ruling, not Josh) recommends A. If A: copy with attribution because the licence allows it.
Either way the 652 change to `clients/mcp.py` is required. Protected edits wait for Josh's named OK.

## Tests the implementation will need (class tests first)

- Exact-file lookup: known file succeeds; `../x`, absolute path, symlink, unknown name each refuse with a classified error and list allowed files.
- Hash test: shipped files equal the pinned hashes; `NOTICE` and `LICENSE` present.
- Negative reachability: the internal dashboard read and the public tool reach no ha-mcp request after retirement.
