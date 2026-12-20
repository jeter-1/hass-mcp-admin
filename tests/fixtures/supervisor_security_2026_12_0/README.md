# Exact Supervisor security-middleware fragments (2026.12.0)

These Apache-2.0 source excerpts are from Home Assistant Supervisor 2026.12.0,
commit `8ee64eb99ba042c58a0321e11d3af9f88bce7599`. See `LICENSE` and
`provenance.json` for the upstream repository, full-file hashes, source line
positions, extraction method and per-fragment hashes. No production data is
present. Only indentation is removed; executable behavior is not rewritten.

HAMCP-809 (A2-R1-10): the offline role tests execute `token_validation`,
`check_principal_access` and `_principal_for_token` with the exact role
patterns. The process objects, installed app, Unix-socket check and the two
TCP-use reports are synthetic stubs: they report, they do not decide access.
This does not replace installed acceptance against a running Supervisor. `RE_SLUG` is the exact
`supervisor/apps/const.py` constant, not a loader value.

To regenerate, obtain the exact source commit, parse each recorded source path
with Python `ast`, select the named node including decorators, slice its original
lines, and apply `textwrap.dedent`. Preserve the source fragment's terminal
newline. Compare both full-file and fragment SHA-256 values. Never regenerate
from a moving branch or hand-reconstruct an older implementation.
