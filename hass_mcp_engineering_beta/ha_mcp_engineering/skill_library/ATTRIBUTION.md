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
- One file is renamed on disk only: `references/examples.yaml` is stored as
  `references/examples.yaml.txt` because it holds several YAML documents and
  this repository's strict YAML gate parses every `*.yaml`. Its bytes are
  unchanged (sha256 `06dff5e876681f0ef3214cf0f8d26e9253f4eac4fbb02852b8a8aa4207481da2`,
  the pinned upstream blob `9856eb6785c99a3e95403db7830592c2442784b7`), and the
  tool serves it under the upstream name `references/examples.yaml`;
  `MANIFEST.json` records both names.
- `MANIFEST.json` lists every shipped file with its byte size, sha256 and git
  blob id. The sha256 of `MANIFEST.json` is pinned in `__init__.py`, and the
  loader refuses the library if any byte differs.

To check a copy against upstream, fetch the pinned commit and compare
`git hash-object --no-filters <file>` with the `git_blob` value in
`MANIFEST.json`, or with `git rev-parse 166defa5:<upstream path>`.
