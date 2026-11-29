# HAMCP-346 storage-helper update truth table

`storage-update-truth-table.json` records what Home Assistant Core 2026.11.3
stores for a `{type}/update` command, for a fixed set of synthetic proposals
on eight storage-collection helper types: timer, counter, input_button,
input_select, input_text, input_datetime, input_boolean and input_number.
`tests/test_hamcp346_storage_helper_edits.py` checks Engineering's validators
against every row.

Each row is classed from Core's own answer:

- `A`: Core refuses the proposal. Engineering must refuse it.
- `B`: Core accepts the proposal and stores a different item (a coerced
  value or a filled default). Engineering must refuse it, so an approved
  plan and the stored result are the same bytes.
- `C`: Core stores exactly the proposal. Engineering accepts it unless one
  of its named stricter rules applies.

The table also carries `number_device_class_units`: Core's number device
classes with the units Core allows for each. Engineering's constant must
equal it.

**Provenance.** The generator reads the Core source archive of commit
`92da9f154079459b9e547126f9bd9fce726de16a` (2026.11.3) and stops unless its
SHA-256 is `907b4bcabd8eec3a51ffee8ec1352a34f9482373aa86b890eb7be0c6e627f504`,
the `archive_sha256` recorded in
`docs/evidence/hamcp315/core-sources/2026.11.3.json`. It loads Core's schema
library, probatio 0.13.0, from its wheel and stops unless the wheel's SHA-256
is `b592d11c89b536fa42617c3f23fb8798aeb659da2113cc2ec1ff8759f8a34d8a` and the
archive's `homeassistant/package_constraints.txt` pins `probatio==0.13.0`.
The table lists every Core file it parsed with that file's SHA-256.

**What is evaluated.** For a proposal `P` the stored item is
`Collection._update_data({"id": X}, Schema(STORAGE_FIELDS)(P))`: the schema
Core registers for the update command (the generator checks that
registration in each component's source), then the collection's own update
method. Only the names that expression needs are compiled, each from its own
pinned file; no Core module is imported or run whole, and an import outside
the pinned source, the standard library and probatio stops the run.

**Limits.** This is Core's validation code, not a running Core. Three
differences from Core are declared in the table's `deviations`: annotations
are removed, one Python 3.14 `except A, B:` clause is parenthesized so an
older parser accepts the file, and a type Core uses only in an `isinstance`
check is a stand-in. Not covered: the WebSocket envelope, storage
serialization, what an entity does with a stored item when Core next loads
it, and Core's entity registry.

Regenerate with:

```
python -I docs/evidence/hamcp346/generate_storage_truth_table.py \
    --archive <core-92da9f154079459b9e547126f9bd9fce726de16a.tar.gz> \
    --probatio-wheel <probatio-0.13.0-py3-none-any.whl> \
    --output docs/evidence/hamcp346/storage-update-truth-table.json
```

The archive is GitHub's source archive of that commit of
`home-assistant/core`; the wheel is the `probatio` 0.13.0 release file from
PyPI. Neither is committed. The suite regenerates the table and compares it
with the committed file when both are present under
`.artifacts/hamcp346/` (`core-archive/core-92da9f15.tar.gz` and
`wheels/probatio-0.13.0-py3-none-any.whl`); elsewhere that one test is
skipped.
