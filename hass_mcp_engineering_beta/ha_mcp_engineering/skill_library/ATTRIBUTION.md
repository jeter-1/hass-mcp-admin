# Attribution

The files under `home-assistant-best-practices/` are verbatim, unmodified
copies of the `home-assistant-best-practices` skill from
<https://github.com/homeassistant-ai/skills>, at commit
`166defa51c606b3c77d45a9b29a459d1f993f357`. That is the commit the ha-mcp
v9.2.0 release pins as its `src/ha_mcp/resources/skills-vendor` submodule.

- Licence: MIT. `LICENSE` is a verbatim copy of the upstream `LICENSE`:
  "Copyright (c) 2026 The Unofficial and Awesome Home Assistant MCP Server".
- The upstream repository has no NOTICE file.
- No file here was edited, reformatted or re-encoded.
- `MANIFEST.json` lists every shipped file with its byte size, sha256 and git
  blob id. The sha256 of `MANIFEST.json` is pinned in `__init__.py`, and the
  loader refuses the library if any byte differs.

To check a copy against upstream, fetch the pinned commit and compare
`git hash-object --no-filters <file>` with the `git_blob` value in
`MANIFEST.json`, or with `git rev-parse 166defa5:<upstream path>`.
