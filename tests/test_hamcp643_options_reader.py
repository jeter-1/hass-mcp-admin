"""HAMCP-643 / HAMCP-601 (D29, D31(1)): the stored config-entry options reader.

Josh's decision "QR A" (relayed by the architect, 2026-12-08) lets the native
reads take config-entry OPTIONS from Core's ``.storage/core.config_entries``
on the read-only configuration mount. These tests pin the reader's one open,
its version rule, its entry projection (options only, never ``data``), its
redaction and caps, and that every OTHER reader still refuses ``.storage``.

Fixtures model the Home Assistant Core 2026.12.0 envelope
(``{"version": 1, "minor_version": 5, "key": "core.config_entries", "data":
{"entries": [...]}}``). Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import ast
import copy
import inspect
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from config_files_fixtures import ConfigTree  # noqa: E402
from ha_mcp_engineering.native_reads import options_reader as reader  # noqa: E402
from ha_mcp_engineering.providers import upstream_yaml_reader as yaml_reader  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
SECRET_VALUE = "synthetic-option-secret-643-value"
KNOWN_SECRET = "synthetic-known-secret-643-xyz"
DATA_SECRET = "synthetic-entry-data-secret-643"
UNIQUE_ID = "synthetic-unique-id-643"
TITLE = "Synthetic Title 643"
ENTRY_A = "01SYNTHETICENTRYA0000000001"
ENTRY_B = "01SYNTHETICENTRYB0000000002"


def prose(length: int, seed: str = "Living room light schedule. ") -> str:
    """Ordinary text of an exact length (a repeated single character would be
    withheld by the shared screen as an opaque blob, which is not what the cap
    tests are about)."""

    return (seed * (length // len(seed) + 1))[:length]


def entry(entry_id: str = ENTRY_A, domain: str = "synthetic_integration", **overrides) -> dict:
    body = {
        "created_at": "2026-12-01T00:00:00+00:00",
        "data": {"password": DATA_SECRET, "host": "synthetic.invalid"},
        "disabled_by": None,
        "discovery_keys": {},
        "domain": domain,
        "entry_id": entry_id,
        "minor_version": 1,
        "modified_at": "2026-12-01T00:00:00+00:00",
        "options": {"scan_interval": 30},
        "pref_disable_new_entities": False,
        "pref_disable_polling": False,
        "source": "user",
        "subentries": [],
        "title": TITLE,
        "unique_id": UNIQUE_ID,
        "version": 1,
    }
    body.update(overrides)
    return body


def envelope(entries: list, *, minor: int = 5, **overrides) -> dict:
    body = {
        "version": 1,
        "minor_version": minor,
        "key": "core.config_entries",
        "data": {"entries": entries},
    }
    body.update(overrides)
    return body


class MountCase(unittest.TestCase):
    """A temporary configuration mount; the reader's bases point at it."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="hamcp643-options-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        patcher = patch.object(reader, "_BASES", ((os.fspath(self.base), "mount_config"),))
        patcher.start()
        self.addCleanup(patcher.stop)

    @property
    def storage(self) -> Path:
        return self.base / ".storage"

    @property
    def file(self) -> Path:
        return self.storage / "core.config_entries"

    def put(self, document, *, raw: bytes | None = None) -> Path:
        self.storage.mkdir(exist_ok=True)
        self.file.write_bytes(raw if raw is not None else json.dumps(document).encode())
        return self.file

    def read(self, document=None, *, known=(KNOWN_SECRET,), raw: bytes | None = None):
        if document is not None or raw is not None:
            self.put(document, raw=raw)
        return reader.read_entry_options(known)

    def one(self, options: dict, **overrides) -> reader.StoredOptions:
        result = self.read(envelope([entry(options=options, **overrides)]))
        self.assertEqual(result.status, "read", result.cause)
        return result.entries[ENTRY_A]


class ReadsTheFile(MountCase):
    def test_a_valid_file_returns_the_options_with_its_disclosure(self):
        result = self.read(envelope([entry(), entry(ENTRY_B, "other_domain", options={"mode": "fast"})]))
        self.assertEqual((result.status, result.cause), ("read", None))
        self.assertEqual(result.source, "stored_file")
        self.assertEqual(result.storage_minor, 5)
        self.assertEqual(result.basis, "mount_config")
        self.assertEqual(result.skipped, 0)
        self.assertAlmostEqual(result.mtime, self.file.stat().st_mtime)
        self.assertEqual(set(result.entries), {ENTRY_A, ENTRY_B})
        self.assertEqual(result.entries[ENTRY_A].options, {"scan_interval": 30})
        self.assertEqual(result.entries[ENTRY_B].options, {"mode": "fast"})
        self.assertEqual(result.entries[ENTRY_B].domain, "other_domain")

    def test_only_options_leave_the_file_never_data_title_or_unique_id(self):
        result = self.read(envelope([entry()]))
        self.assertEqual(
            [field.name for field in reader.StoredOptions.__dataclass_fields__.values()],
            ["entry_id", "domain", "disabled", "ignored", "options", "omitted", "truncated", "redacted"],
        )
        text = repr(result)
        for needle in (DATA_SECRET, UNIQUE_ID, TITLE, "synthetic.invalid"):
            self.assertNotIn(needle, text)

    def test_disabled_and_ignored_entries_are_listed_and_marked(self):
        result = self.read(
            envelope(
                [
                    entry(ENTRY_A, disabled_by="user"),
                    entry(ENTRY_B, source="ignore", options={}),
                    entry("01SYNTHETICENTRYC0000000003"),
                ]
            )
        )
        a, b = result.entries[ENTRY_A], result.entries[ENTRY_B]
        c = result.entries["01SYNTHETICENTRYC0000000003"]
        self.assertEqual((a.disabled, a.ignored), (True, False))
        self.assertEqual((b.disabled, b.ignored), (False, True))
        self.assertEqual((c.disabled, c.ignored), (False, False))
        self.assertEqual(a.options, {"scan_interval": 30})

    def test_a_base_that_is_not_a_directory_does_not_block_a_later_base(self):
        # D48 / isdir_removed: a non-directory base is skipped; the next base is read.
        self.put(envelope([entry()]))
        with tempfile.TemporaryDirectory(prefix="hamcp643-notdir-") as scratch:
            not_a_directory = Path(scratch) / "a-file"
            not_a_directory.write_text("not a directory")
            bases = ((os.fspath(not_a_directory), "mount_homeassistant"), (os.fspath(self.base), "mount_config"))
            with patch.object(reader, "_BASES", bases):
                result = reader.read_entry_options()
        self.assertEqual((result.status, result.cause, result.basis), ("read", None, "mount_config"))

    def test_any_disable_reason_marks_an_entry_disabled(self):
        # D48 / disabled_only_user: disabled_by is any string, not only "user".
        result = self.read(
            envelope(
                [
                    entry(ENTRY_A, disabled_by="integration"),
                    entry(ENTRY_B, disabled_by="config_entry"),
                    entry("01SYNTHETICENTRYC0000000003", disabled_by="user"),
                    entry("01SYNTHETICENTRYD0000000004", disabled_by=None),
                ]
            )
        )
        flags = {key: stored.disabled for key, stored in result.entries.items()}
        self.assertEqual(
            flags,
            {ENTRY_A: True, ENTRY_B: True, "01SYNTHETICENTRYC0000000003": True, "01SYNTHETICENTRYD0000000004": False},
        )

    def test_only_the_ignore_source_marks_an_entry_ignored(self):
        # D48 / ignored_not_user: a source other than "user" and "ignore" is not ignored.
        result = self.read(
            envelope(
                [
                    entry(ENTRY_A, source="dhcp"),
                    entry(ENTRY_B, source="ignore", options={}),
                    entry("01SYNTHETICENTRYC0000000003", source="user"),
                    entry("01SYNTHETICENTRYD0000000004", source="zeroconf"),
                ]
            )
        )
        flags = {key: stored.ignored for key, stored in result.entries.items()}
        self.assertEqual(
            flags,
            {ENTRY_A: False, ENTRY_B: True, "01SYNTHETICENTRYC0000000003": False, "01SYNTHETICENTRYD0000000004": False},
        )

    def test_the_base_is_resolved_like_the_configuration_read(self):
        self.put(envelope([entry()]))
        link = self.base.parent / (self.base.name + "-link")
        link.symlink_to(self.base)
        self.addCleanup(link.unlink)
        with patch.object(reader, "_BASES", ((os.fspath(link), "mount_config"),)):
            self.assertEqual(reader.read_entry_options().status, "read")

    def test_the_first_base_holding_the_file_wins(self):
        with tempfile.TemporaryDirectory(prefix="hamcp643-empty-") as empty:
            self.put(envelope([entry()]))
            bases = ((empty, "mount_homeassistant"), (os.fspath(self.base), "mount_config"))
            with patch.object(reader, "_BASES", bases):
                result = reader.read_entry_options()
        self.assertEqual((result.status, result.basis), ("read", "mount_config"))


class OpensOnlyTheOneFile(MountCase):
    def assertFailed(self, result, cause: str) -> None:
        self.assertEqual((result.status, result.cause), ("failed", cause))
        self.assertEqual(dict(result.entries), {})
        self.assertIsNone(result.storage_minor)

    def test_no_mount_and_no_file_are_unavailable(self):
        with patch.object(reader, "_BASES", (("/nonexistent-643", "mount_config"),)):
            self.assertFailed(reader.read_entry_options(), "storage_unavailable")
        self.assertFailed(reader.read_entry_options(), "storage_unavailable")
        self.storage.mkdir()
        self.assertFailed(reader.read_entry_options(), "storage_unavailable")

    def test_a_symlinked_storage_directory_is_refused(self):
        real = self.base / "elsewhere"
        real.mkdir()
        (real / "core.config_entries").write_text(json.dumps(envelope([entry()])))
        self.storage.symlink_to(real, target_is_directory=True)
        self.assertFailed(reader.read_entry_options(), "storage_not_regular")

    def test_a_symlinked_file_is_refused(self):
        self.storage.mkdir()
        target = self.base / "target.json"
        target.write_text(json.dumps(envelope([entry()])))
        self.file.symlink_to(target)
        self.assertFailed(reader.read_entry_options(), "storage_not_regular")

    def test_storage_that_is_a_file_is_refused(self):
        self.storage.write_text("not a directory")
        self.assertFailed(reader.read_entry_options(), "storage_not_regular")

    def test_a_fifo_is_refused_without_blocking(self):
        self.storage.mkdir()
        os.mkfifo(self.file)
        self.assertFailed(reader.read_entry_options(), "storage_not_regular")

    def test_a_directory_in_place_of_the_file_is_refused(self):
        self.storage.mkdir()
        self.file.mkdir()
        self.assertFailed(reader.read_entry_options(), "storage_not_regular")

    def test_a_link_that_does_not_resolve_to_the_expected_path_is_refused(self):
        self.put(envelope([entry()]))
        with patch.object(reader.os, "readlink", return_value="/somewhere/else"):
            self.assertFailed(reader.read_entry_options(), "storage_not_regular")

    def test_an_unreadable_proc_link_is_unreadable(self):
        self.put(envelope([entry()]))
        with patch.object(reader.os, "readlink", side_effect=OSError("synthetic")):
            self.assertFailed(reader.read_entry_options(), "storage_unreadable")

    def test_an_open_error_that_is_not_a_missing_file_is_unreadable(self):
        self.put(envelope([entry()]))
        real_open = os.open

        def refuse(name, flags, mode=0o777, *, dir_fd=None):
            if name == "core.config_entries":
                raise PermissionError(13, "synthetic")
            return real_open(name, flags, mode, dir_fd=dir_fd)

        with patch.object(reader.os, "open", side_effect=refuse):
            self.assertFailed(reader.read_entry_options(), "storage_unreadable")

    def test_an_oversize_file_is_refused_whole(self):
        self.storage.mkdir()
        with self.file.open("wb") as handle:
            handle.truncate(reader.MAX_FILE_BYTES + 1)
        self.assertFailed(reader.read_entry_options(), "storage_too_large")

    def test_a_file_exactly_at_the_cap_is_read_not_refused(self):
        document = json.dumps(envelope([entry()])).encode()
        padded = document + b" " * (reader.MAX_FILE_BYTES - len(document))
        self.put(None, raw=padded)
        self.assertEqual(len(padded), reader.MAX_FILE_BYTES)
        self.assertEqual(reader.read_entry_options().status, "read")

    def test_a_file_that_grows_past_the_cap_while_reading_is_refused(self):
        read_end, write_end = os.pipe()
        try:
            with patch.object(reader, "MAX_FILE_BYTES", 100):
                os.write(write_end, b"x" * 150)
                with self.assertRaises(ValueError) as raised:
                    reader._read_capped(read_end)
        finally:
            os.close(read_end)
            os.close(write_end)
        self.assertEqual(raised.exception.args, ("storage_too_large",))

    def test_a_stray_value_error_is_unreadable_and_its_text_is_not_returned(self):
        # A refusal is a ValueError with one closed cause; any other
        # ValueError (a defect) is an unexpected failure, closed as unreadable.
        self.put(envelope([entry()]))
        for args in (("synthetic secret text",), ("storage_unavailable", "extra"), ()):
            with self.subTest(args=args):
                with patch.object(reader, "_read_file", side_effect=ValueError(*args)):
                    with self.assertLogs(reader._LOGGER, level=logging.WARNING) as logs:
                        result = reader.read_entry_options()
                self.assertFailed(result, "storage_unreadable")
                self.assertNotIn("synthetic secret text", "\n".join(logs.output))

    def test_a_closed_cause_value_error_keeps_its_cause(self):
        with patch.object(reader, "_read_file", side_effect=reader._refusal("storage_too_large")):
            self.assertFailed(reader.read_entry_options(), "storage_too_large")

    def test_the_module_defines_no_exception_class(self):
        # The package's exception-name registry is closed (HAMCP-570).
        tree = ast.parse(Path(reader.__file__).read_text())
        self.assertEqual(
            [node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
             and any(isinstance(base, ast.Name) and base.id.endswith(("Exception", "Error"))
                     for base in node.bases)],
            [],
        )

    def test_a_read_error_is_unreadable(self):
        self.put(envelope([entry()]))
        with patch.object(reader.os, "read", side_effect=OSError("synthetic")):
            self.assertFailed(reader.read_entry_options(), "storage_unreadable")

    def test_the_public_function_takes_no_path(self):
        parameters = inspect.signature(reader.read_entry_options).parameters
        self.assertEqual(list(parameters), ["known_secrets"])

    def test_no_other_name_is_opened(self):
        self.put(envelope([entry()]))
        (self.storage / "auth").write_text("{}")
        opened: list[str] = []
        real_open = os.open

        def spy(name, flags, mode=0o777, *, dir_fd=None):
            opened.append(str(name))
            return real_open(name, flags, mode, dir_fd=dir_fd)

        with patch.object(reader.os, "open", side_effect=spy):
            reader.read_entry_options()
        self.assertEqual(opened[1:], [".storage", "core.config_entries"])


class VersionRule(MountCase):
    def assertFailed(self, document, cause: str, **kwargs) -> None:
        result = self.read(document, **kwargs)
        self.assertEqual((result.status, result.cause), ("failed", cause))
        self.assertEqual(dict(result.entries), {})

    def test_an_unknown_major_is_unsupported(self):
        for version in (0, 2, 3, -1):
            with self.subTest(version=version):
                self.assertFailed(envelope([entry()], version=version), "storage_version_unsupported")

    def test_a_minor_below_the_known_one_is_unsupported(self):
        for minor in (0, 1, 4, -5):
            with self.subTest(minor=minor):
                self.assertFailed(envelope([entry()], minor=minor), "storage_version_unsupported")

    def test_a_newer_minor_is_accepted_and_disclosed_when_the_shape_is_strict(self):
        for minor in (6, 7, 99):
            with self.subTest(minor=minor):
                result = self.read(envelope([entry()], minor=minor))
                self.assertEqual((result.status, result.storage_minor), ("read", minor))
                self.assertEqual(result.entries[ENTRY_A].options, {"scan_interval": 30})

    def test_a_newer_minor_with_one_malformed_entry_refuses_the_whole_file(self):
        malformed = entry(ENTRY_B, options="not a mapping")
        self.assertFailed(envelope([entry(), malformed], minor=6), "storage_shape_invalid")

    def test_a_newer_minor_with_a_duplicate_entry_id_refuses_the_whole_file(self):
        self.assertFailed(envelope([entry(), entry()], minor=6), "storage_shape_invalid")

    def test_the_known_minor_skips_and_counts_a_malformed_entry(self):
        result = self.read(
            envelope([entry(), entry(ENTRY_B, options="not a mapping"), entry("bad id!"), "string", None])
        )
        self.assertEqual((result.status, result.skipped), ("read", 4))
        self.assertEqual(set(result.entries), {ENTRY_A})

    def test_the_known_minor_skips_a_duplicate_entry_id(self):
        result = self.read(envelope([entry(), entry(options={"second": 1})]))
        self.assertEqual((result.skipped, result.entries[ENTRY_A].options), (1, {"scan_interval": 30}))

    def test_a_bool_or_non_integer_version_is_a_shape_failure_not_a_version_match(self):
        for field in ("version", "minor_version"):
            for value in (True, False, "1", 1.0, None, [1]):
                with self.subTest(field=field, value=value):
                    self.assertFailed(envelope([entry()], **{field: value}), "storage_shape_invalid")

    def test_a_missing_version_field_is_a_shape_failure(self):
        for field in ("version", "minor_version", "key", "data"):
            document = envelope([entry()])
            del document[field]
            with self.subTest(field=field):
                self.assertFailed(document, "storage_shape_invalid")

    def test_another_storage_key_is_refused(self):
        for key in ("core.entity_registry", "core.device_registry", "", None, 5):
            with self.subTest(key=key):
                self.assertFailed(envelope([entry()], key=key), "storage_shape_invalid")

    def test_a_malformed_envelope_is_refused(self):
        for document in ([], "x", 5, None, envelope([entry()], data=[]), envelope([entry()], data={}),
                         envelope([entry()], data={"entries": {}}), envelope([entry()], data={"entries": "x"})):
            with self.subTest(document=repr(document)[:40]):
                self.assertFailed(document, "storage_shape_invalid")

    def test_unparseable_content_is_refused(self):
        cases = {
            "empty": b"",
            "garbage": b"\x00\x01 not json",
            "truncated": b'{"version": 1, "minor_version": 5, "key": "core.config_entries", "data": {"entr',
            "latin1": b'{"key": "\xe9"}',
            "nan": b'{"version": 1, "minor_version": NaN, "key": "core.config_entries"}',
            "infinity": b'{"version": Infinity}',
            "deep": b"[" * 100_000 + b"]" * 100_000,
        }
        for name, raw in cases.items():
            with self.subTest(case=name):
                self.assertFailed(None, "storage_unparseable", raw=raw)

    def test_a_failure_leaves_no_partial_entries(self):
        document = envelope([entry(), entry(ENTRY_B, options="x")], minor=6)
        self.assertFailed(document, "storage_shape_invalid")


class EntryShape(MountCase):
    def skipped(self, **overrides) -> int:
        result = self.read(envelope([entry(**overrides)]))
        self.assertEqual(result.status, "read")
        return result.skipped

    def test_each_required_field_is_checked(self):
        bad = {
            "entry_id": ["", "x" * 65, "has space", "../x", 5, None, "ok-dash"],
            "domain": ["", "Upper", "a b", "x" * 65, 5, None, "../x"],
            "source": [5, None, []],
            "disabled_by": [5, [], True],
            "options": [None, [], "x", 5],
        }
        for field, values in bad.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assertEqual(self.skipped(**{field: value}), 1)

    def test_a_missing_required_field_is_skipped(self):
        for field in ("entry_id", "domain", "source", "options"):
            body = entry()
            del body[field]
            with self.subTest(field=field):
                result = self.read(envelope([body]))
                self.assertEqual(result.skipped, 1)


class Redaction(MountCase):
    def test_a_credential_named_value_is_withheld_and_the_name_stays(self):
        stored = self.one({"password": SECRET_VALUE, "api_key": SECRET_VALUE, "scan_interval": 30})
        self.assertIs(stored.options["password"], reader.WITHHELD)
        self.assertIs(stored.options["api_key"], reader.WITHHELD)
        self.assertEqual(stored.options["scan_interval"], 30)
        self.assertEqual(stored.redacted, 2)
        self.assertNotIn(SECRET_VALUE, repr(stored))

    def test_the_field_name_denylist_withholds_what_the_screen_may_not_name(self):
        # A neutral value: the shared screen would withhold SECRET_VALUE on its
        # own text, which would hide a missing name rule.
        neutral = "Orchid-Harbor-643"
        names = [
            "webhook_id", "signature", "OTP", "hmac", "jwt", "salt", "pairing", "setupCode",
            "setup_code", "apiKey", "access_key", "refresh_token", "client_secret", "Password",
            "bearer", "private", "session_id", "cookie",
        ]
        stored = self.one({name: neutral for name in names})
        for name in names:
            with self.subTest(name=name):
                self.assertIs(stored.options[name], reader.WITHHELD)
        self.assertNotIn(neutral, repr(stored))
        self.assertEqual(stored.redacted, len(names))

    def test_the_name_rule_alone_withholds_names_the_shared_screen_keeps(self):
        # signature, OTP, hmac, jwt, salt, pairing and setupCode are kept by the
        # shared path rules; only the module's own word list withholds them.
        for name in ("signature", "OTP", "hmac", "jwt", "salt", "pairing", "setupCode"):
            with self.subTest(name=name):
                stored = self.one({name: "Orchid-Harbor-643"})
                self.assertIs(stored.options[name], reader.WITHHELD)

    def test_the_oversize_check_fires_before_any_read(self):
        self.storage.mkdir()
        with self.file.open("wb") as handle:
            handle.truncate(reader.MAX_FILE_BYTES + 1)
        with patch.object(reader, "_read_capped", side_effect=AssertionError("read before the size check")):
            result = reader.read_entry_options()
        self.assertEqual(result.cause, "storage_too_large")

    def test_nofollow_alone_refuses_a_symlink_even_if_the_link_check_is_fooled(self):
        expected = os.path.join(os.path.realpath(self.base), ".storage", "core.config_entries")
        # a symlinked file
        self.storage.mkdir()
        target = self.base / "target.json"
        target.write_text(json.dumps(envelope([entry()])))
        self.file.symlink_to(target)
        with patch.object(reader.os, "readlink", return_value=expected):
            self.assertEqual(reader.read_entry_options().cause, "storage_not_regular")
        self.file.unlink()
        # a symlinked .storage directory
        real = self.base / "elsewhere"
        real.mkdir()
        (real / "core.config_entries").write_text(json.dumps(envelope([entry()])))
        self.storage.rmdir()
        self.storage.symlink_to(real, target_is_directory=True)
        with patch.object(reader.os, "readlink", return_value=expected):
            self.assertEqual(reader.read_entry_options().cause, "storage_not_regular")

    def test_the_denylist_matches_words_not_substrings(self):
        stored = self.one({"footprint": 1, "assaulted": 2, "hotpot": 3, "seeded": 4, "pairings_count": 5})
        self.assertEqual(stored.options["footprint"], 1)
        self.assertEqual(stored.options["assaulted"], 2)
        self.assertEqual(stored.options["hotpot"], 3)
        self.assertEqual(stored.options["seeded"], 4)
        self.assertEqual(stored.options["pairings_count"], 5)
        self.assertEqual(stored.redacted, 0)

    def test_a_known_secret_value_under_an_innocent_name_is_withheld(self):
        stored = self.one({"note": f"prefix {KNOWN_SECRET} suffix", "scan_interval": 30})
        self.assertIs(stored.options["note"], reader.WITHHELD)
        self.assertNotIn(KNOWN_SECRET, repr(stored))

    def test_a_known_secret_in_a_list_item_or_nested_value_is_withheld(self):
        stored = self.one({"names": ["fine", KNOWN_SECRET], "nested": {"deep": {"label": KNOWN_SECRET}}})
        self.assertEqual(stored.options["names"][0], "fine")
        self.assertIs(stored.options["names"][1], reader.WITHHELD)
        self.assertIs(stored.options["nested"]["deep"]["label"], reader.WITHHELD)
        self.assertNotIn(KNOWN_SECRET, repr(stored))

    def test_a_known_secret_as_a_key_is_withheld_with_its_mapping(self):
        stored = self.one({"outer": {KNOWN_SECRET: "x", "other": "y"}})
        self.assertNotIn(KNOWN_SECRET, repr(stored))
        self.assertIs(stored.options["outer"], reader.WITHHELD)

    def test_a_url_with_user_information_is_withheld(self):
        stored = self.one({"endpoint": f"http://user:{SECRET_VALUE}@synthetic.invalid/path", "scan_interval": 30})
        self.assertNotIn(SECRET_VALUE, repr(stored))
        self.assertIs(stored.options["endpoint"], reader.WITHHELD)

    def test_a_connection_key_hides_its_whole_value(self):
        stored = self.one({"database_url": "synthetic://host/db", "uri_list": ["a", "b"], "scan_interval": 30})
        self.assertIs(stored.options["database_url"], reader.WITHHELD)
        self.assertIs(stored.options["uri_list"], reader.WITHHELD)
        self.assertEqual(stored.options["scan_interval"], 30)

    def test_a_secret_reference_marker_is_withheld_whole(self):
        stored = self.one({"value": "${SECRET_ENV}", "scan_interval": 30})
        self.assertIs(stored.options["value"], reader.WITHHELD)
        self.assertEqual(stored.options["scan_interval"], 30)

    def test_ordinary_option_values_pass_unchanged(self):
        options = {
            "scan_interval": 30,
            "enabled": True,
            "ratio": 0.5,
            "nothing": None,
            "mode": "fast",
            "entities": ["sensor.synthetic_a", "light.synthetic_b"],
            "nested": {"threshold": 5, "labels": ["a", "b"], "inner": {"deep": 1}},
        }
        stored = self.one(copy.deepcopy(options))
        self.assertEqual(stored.options, options)
        self.assertEqual((stored.redacted, stored.truncated, stored.omitted), (0, False, False))

    def test_the_result_never_aliases_the_parsed_document(self):
        options = {"nested": {"values": [1, 2]}}
        stored = self.one(options)
        stored.options["nested"]["values"].append(3)
        self.assertEqual(self.one(options).options["nested"]["values"], [1, 2])


class CanonicalNamesAndNonFiniteNumbers(MountCase):
    """Codex r1 R1 and R2: the added name rule follows every accepted spelling of
    a name, and a number that overflows to infinity is refused."""

    NEUTRAL = "Orchid-Harbor-643"

    def test_every_accepted_spelling_of_a_denied_name_is_withheld(self):
        names = [
            "hmac", "hMaC", "HMAC", "ｈｍａｃ", "ｓｉｇｎａｔｕｒｅ", "ＯＴＰ", "%68mac", "%48MAC",
            "s%69gnature", "%2568mac", "my%2548MAC", "my%48MAC", "ｍｙＨＭＡＣ", "ＡＰＩ-Key", "a%70i_key", "Ｓｅｔｕｐ_Ｃｏｄｅ",
        ]
        for name in names:
            with self.subTest(name=name):
                stored = self.one({name: self.NEUTRAL})
                self.assertIs(stored.options[name], reader.WITHHELD)
                self.assertNotIn(self.NEUTRAL, repr(stored))

    def test_three_layers_of_percent_encoding_are_still_decoded(self):
        # %252548 -> %2548 -> %48 -> H: the third decode is the last one taken.
        for name in ("my%252548MAC", "%252568mac"):
            with self.subTest(name=name):
                stored = self.one({name: self.NEUTRAL})
                self.assertIs(stored.options[name], reader.WITHHELD)
                self.assertNotIn(self.NEUTRAL, repr(stored))

    def test_the_spellings_are_withheld_inside_mappings_and_list_items(self):
        stored = self.one(
            {"outer": {"ｈｍａｃ": self.NEUTRAL, "plain": 1}, "rows": [{"%4fTP": self.NEUTRAL}, {"hMaC": self.NEUTRAL}]}
        )
        self.assertIs(stored.options["outer"]["ｈｍａｃ"], reader.WITHHELD)
        self.assertEqual(stored.options["outer"]["plain"], 1)
        self.assertIs(stored.options["rows"][0]["%4fTP"], reader.WITHHELD)
        self.assertIs(stored.options["rows"][1]["hMaC"], reader.WITHHELD)
        self.assertNotIn(self.NEUTRAL, repr(stored))

    def test_ordinary_names_are_not_withheld_by_the_decoding(self):
        names = ["scan_interval", "Host", "ｓｃａｎ", "100%25", "a%20b", "mode", "volume_level", "chunk", "cotp"]
        stored = self.one({name: self.NEUTRAL for name in names})
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(stored.options[name], self.NEUTRAL)
        self.assertEqual(stored.redacted, 0)

    def test_the_name_check_covers_each_form_of_a_key(self):
        for name in ("hmac", "ｈｍａｃ", "%68mac", "hMaC"):
            with self.subTest(name=name):
                self.assertTrue(reader._key_denied(name))
        for name in ("scan_interval", "ｓｃａｎ", "100%25"):
            with self.subTest(name=name):
                self.assertFalse(reader._key_denied(name))

    def test_a_fourth_layer_of_percent_encoding_is_not_decoded(self):
        # D48 / percent_four_rounds: the decode stops after three layers.
        # my%25252548MAC -> ... -> my%48MAC after three; a fourth would give myHMAC.
        name = "my%25252548MAC"
        self.assertFalse(reader._key_denied(name))
        stored = self.one({name: self.NEUTRAL})
        self.assertEqual(stored.options[name], self.NEUTRAL)
        self.assertEqual(stored.redacted, 0)

    def test_a_denied_word_the_next_decode_consumes_is_still_withheld(self):
        # D48 / no_intermediate_forms: hm%61c%2567 -> hmac%67 (a denied word) -> hmacg.
        # Only the intermediate form shows the word.
        name = "hm%61c%2567"
        self.assertTrue(reader._key_denied(name))
        self.assertIn("hmac%67", reader._key_forms(name))
        stored = self.one({name: self.NEUTRAL})
        self.assertIs(stored.options[name], reader.WITHHELD)
        self.assertNotIn(self.NEUTRAL, repr(stored))

    def test_a_percent_encoded_fullwidth_spelling_is_withheld(self):
        # D48 / nfkc_of_raw: the NFKC form is taken of the decoded text, not of the raw key.
        name = "%EF%BD%8D%EF%BD%99%EF%BC%A8%EF%BC%AD%EF%BC%A1%EF%BC%A3"  # ｍｙＨＭＡＣ
        self.assertTrue(reader._key_denied(name))
        stored = self.one({name: self.NEUTRAL})
        self.assertIs(stored.options[name], reader.WITHHELD)
        self.assertNotIn(self.NEUTRAL, repr(stored))

    def test_a_denied_word_sequence_is_found_after_the_first_word(self):
        # D48 / sequence_index_zero: the sequence may start at any word.
        names = ["mySetupCode", "zoneSetupCode", "my_device_setup_code", "myApiKey", "x_access_key"]
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(reader._key_denied(name))
        stored = self.one({"mySetupCode": self.NEUTRAL, "zoneSetupCode": self.NEUTRAL})
        self.assertIs(stored.options["mySetupCode"], reader.WITHHELD)
        self.assertIs(stored.options["zoneSetupCode"], reader.WITHHELD)
        self.assertNotIn(self.NEUTRAL, repr(stored))

    def test_a_number_that_overflows_to_infinity_is_refused_whole(self):
        for literal in ("1e400", "-1e400", "1E+999", "-2.5e1000"):
            with self.subTest(literal=literal):
                for shape in (
                    '{"a": %s}', '{"a": {"b": [1, %s]}}',
                ):
                    options = shape % literal
                    raw = (
                        '{"version": 1, "minor_version": 5, "key": "core.config_entries", "data": {"entries": [{"entry_id": "%s", '
                        '"domain": "synthetic_integration", "disabled_by": null, "source": "user", "options": %s}]}}'
                    ) % (ENTRY_A, options)
                    result = self.read(raw=raw.encode())
                    self.assertEqual(result.status, "failed")
                    self.assertEqual(result.cause, "storage_unparseable")
                    self.assertEqual(dict(result.entries), {})

    def test_finite_numbers_are_kept(self):
        raw = (
            '{"version": 1, "minor_version": 5, "key": "core.config_entries", "data": {"entries": [{"entry_id": "%s", '
            '"domain": "synthetic_integration", "disabled_by": null, "source": "user", '
            '"options": {"a": 1.5, "b": -2e3, "c": 1e300, "d": 7, "e": 0.0}}]}}'
        ) % ENTRY_A
        stored = self.read(raw=raw.encode()).entries[ENTRY_A]
        self.assertEqual(stored.options, {"a": 1.5, "b": -2000.0, "c": 1e300, "d": 7, "e": 0.0})


class Caps(MountCase):
    def test_depth_is_capped_at_eight_and_disclosed(self):
        deepest = {"leaf": 1}
        for _ in range(reader.MAX_DEPTH):
            deepest = {"n": deepest}
        stored = self.one({"n": deepest})
        self.assertTrue(stored.truncated)
        node, levels = stored.options, 0
        while isinstance(node, dict):
            node, levels = node["n"] if "n" in node else None, levels + 1
        self.assertIs(node, reader.WITHHELD)
        self.assertLessEqual(levels, reader.MAX_DEPTH + 1)

    def test_a_list_nested_past_the_depth_cap_is_cut_and_disclosed(self):
        # D48 / depth_lists_uncapped: lists count toward the depth cap as mappings do.
        nested: object = 1
        for _ in range(reader.MAX_DEPTH + 1):
            nested = [nested]
        stored = self.one({"rows": nested})
        self.assertTrue(stored.truncated)
        node, levels = stored.options["rows"], 0
        while isinstance(node, list):
            node, levels = node[0], levels + 1
        self.assertIs(node, reader.WITHHELD)
        self.assertLessEqual(levels, reader.MAX_DEPTH)

    def test_a_list_at_the_depth_cap_is_not_cut(self):
        nested: object = 1
        for _ in range(reader.MAX_DEPTH - 1):
            nested = [nested]
        stored = self.one({"rows": nested})
        self.assertFalse(stored.truncated)
        self.assertEqual(stored.options["rows"], nested)

    def test_a_mapping_at_the_depth_cap_is_not_cut(self):
        inner: dict = {"leaf": 1}
        for _ in range(reader.MAX_DEPTH - 1):
            inner = {"n": inner}
        stored = self.one(inner)
        self.assertFalse(stored.truncated)

    def test_keys_are_capped_at_two_hundred(self):
        stored = self.one({f"k{index:03d}": index for index in range(reader.MAX_KEYS + 1)})
        self.assertTrue(stored.truncated)
        self.assertEqual(len(stored.options), reader.MAX_KEYS)
        self.assertIn("k199", stored.options)
        self.assertNotIn("k200", stored.options)

    def test_exactly_two_hundred_keys_are_not_cut(self):
        stored = self.one({f"k{index:03d}": index for index in range(reader.MAX_KEYS)})
        self.assertFalse(stored.truncated)
        self.assertEqual(len(stored.options), reader.MAX_KEYS)

    def test_list_items_are_capped_at_two_hundred(self):
        stored = self.one({"items": list(range(reader.MAX_ITEMS + 1))})
        self.assertTrue(stored.truncated)
        self.assertEqual(stored.options["items"], list(range(reader.MAX_ITEMS)))

    def test_exactly_two_hundred_items_are_not_cut(self):
        stored = self.one({"items": list(range(reader.MAX_ITEMS))})
        self.assertFalse(stored.truncated)

    def test_strings_are_capped_at_8192_with_the_suffix(self):
        stored = self.one({"text": prose(reader.MAX_STRING + 1), "exact": prose(reader.MAX_STRING, "Kitchen timer. ")})
        self.assertTrue(stored.truncated)
        self.assertEqual(stored.options["text"], prose(reader.MAX_STRING) + "...<truncated>")
        self.assertEqual(stored.options["exact"], prose(reader.MAX_STRING, "Kitchen timer. "))

    def test_a_secret_straddling_the_string_cap_withholds_the_whole_string(self):
        text = prose(reader.MAX_STRING - 5) + KNOWN_SECRET
        stored = self.one({"text": text})
        self.assertIs(stored.options["text"], reader.WITHHELD)
        self.assertNotIn(KNOWN_SECRET[:10], repr(stored))

    def test_an_entry_over_the_projected_size_cap_keeps_no_options(self):
        # 100 keys of 8 KiB each is far over 32 KiB while each cap holds.
        options = {f"k{index:03d}": prose(8_000) for index in range(100)}
        stored = self.one(options)
        self.assertTrue(stored.omitted)
        self.assertIsNone(stored.options)
        self.assertEqual(stored.entry_id, ENTRY_A)

    def test_an_entry_just_under_the_size_cap_is_kept(self):
        stored = self.one({"a": prose(8_000), "b": prose(8_000), "c": prose(8_000)})
        self.assertFalse(stored.omitted)
        self.assertEqual(len(stored.options), 3)

    def _options_of_exact_size(self, target: int) -> dict:
        """Plain-text options whose projected JSON is exactly ``target`` bytes
        (each string stays under the per-string cap, so nothing is cut)."""

        options = {key: prose(8_000) for key in "abcd"} | {"e": ""}
        gap = target - reader._size(options)
        self.assertTrue(0 <= gap < reader.MAX_STRING)
        options["e"] = prose(gap, "Hallway thermostat note. ")
        self.assertEqual(reader._size(options), target)
        return options

    def test_an_entry_of_exactly_the_cap_is_kept(self):
        stored = self.one(self._options_of_exact_size(reader.MAX_ENTRY_BYTES))
        self.assertFalse(stored.omitted)
        self.assertFalse(stored.truncated)
        self.assertEqual(reader._size(stored.options), reader.MAX_ENTRY_BYTES)

    def test_an_entry_one_byte_over_the_cap_keeps_no_options(self):
        stored = self.one(self._options_of_exact_size(reader.MAX_ENTRY_BYTES + 1))
        self.assertTrue(stored.omitted)
        self.assertIsNone(stored.options)

    @staticmethod
    def _null_size(tree: dict) -> int:
        """The JSON size with each withheld node as null, computed without the module."""

        plain = {key: (None if value is reader.WITHHELD else value) for key, value in tree.items()}
        return len(json.dumps(plain, separators=(",", ":")))

    def test_a_withheld_node_counts_as_its_four_byte_null_in_the_size_cap(self):
        # D48 / withheld_size_as_zero: the size is measured as the JSON sent, where a
        # withheld value is null (4 bytes). A tree of exactly cap + 1 bytes is omitted.
        template = {"setupCode": reader.WITHHELD} | {key: prose(8_000) for key in "abcd"} | {"e": ""}
        gap = reader.MAX_ENTRY_BYTES + 1 - self._null_size(template)
        self.assertTrue(0 <= gap < reader.MAX_STRING)
        template["e"] = prose(gap, "Hallway thermostat note. ")
        self.assertEqual(self._null_size(template), reader.MAX_ENTRY_BYTES + 1)
        self.assertEqual(reader._size(template), reader.MAX_ENTRY_BYTES + 1)
        options = dict(template, setupCode="Orchid-Harbor-643")
        stored = self.one(options)
        self.assertEqual(stored.redacted, 1)
        self.assertTrue(stored.omitted)
        self.assertIsNone(stored.options)

    def test_a_withheld_node_inside_the_size_cap_is_kept(self):
        template = {"setupCode": reader.WITHHELD} | {key: prose(8_000) for key in "abcd"} | {"e": ""}
        gap = reader.MAX_ENTRY_BYTES - self._null_size(template)
        template["e"] = prose(gap, "Hallway thermostat note. ")
        self.assertEqual(self._null_size(template), reader.MAX_ENTRY_BYTES)
        self.assertEqual(reader._size(template), reader.MAX_ENTRY_BYTES)
        stored = self.one(dict(template, setupCode="Orchid-Harbor-643"))
        self.assertFalse(stored.omitted)
        self.assertIs(stored.options["setupCode"], reader.WITHHELD)

    def test_the_size_cap_applies_per_entry_not_per_file(self):
        document = envelope(
            [entry(f"01SYNTHETICENTRY{index:011d}", options={"a": prose(8_000), "b": prose(8_000), "c": prose(8_000)})
             for index in range(20)]
        )
        result = self.read(document)
        self.assertEqual(len(result.entries), 20)
        self.assertFalse(any(stored.omitted for stored in result.entries.values()))


class OtherReadersStillRefuseStorage(unittest.TestCase):
    """RCG-020 / HAMCP-162 L1 are reversed for this one file and purpose only."""

    def test_the_floor_and_the_segment_list_are_unchanged(self):
        self.assertIn(".storage", yaml_reader._L2_SEGMENTS)
        for role in ("config", "automation", "script", "package", "blueprint"):
            for path in (
                [".storage", "core.config_entries"],
                [".storage", "auth"],
                ["sub", ".storage", "core.config_entries"],
                [".STORAGE", "Core.Config_Entries"],
            ):
                with self.subTest(role=role, path=path):
                    self.assertTrue(config_files._floor_denies(path, role, written=True))
                    self.assertTrue(config_files._floor_denies(path, role, written=False))

    def test_a_configuration_include_of_the_file_is_never_read(self):
        tree = ConfigTree(
            {
                "configuration.yaml": "automation: !include .storage/core.config_entries\n",
                ".storage/core.config_entries": json.dumps(envelope([entry()])),
            }
        )
        result = tree.read()
        self.assertEqual(result.audit.files_read, 1)
        self.assertEqual(result.automations, ())
        text = repr(result)
        for needle in (DATA_SECRET, UNIQUE_ID, "scan_interval"):
            self.assertNotIn(needle, text)

    def test_the_yaml_reader_and_the_configuration_read_do_not_name_the_options_reader(self):
        for path in (
            PACKAGE / "search/config_files.py",
            PACKAGE / "providers/upstream_yaml_reader.py",
        ):
            with self.subTest(path=path.name):
                self.assertNotIn("options_reader", path.read_text())


class ModuleHygiene(unittest.TestCase):
    def imports(self) -> set[str]:
        tree = ast.parse((PACKAGE / "native_reads/options_reader.py").read_text())
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add(("." * node.level) + (node.module or ""))
        return names

    def test_the_reader_imports_no_gateway_client_or_governance_module(self):
        names = self.imports()
        self.assertEqual(
            names - {
                "__future__", "dataclasses", "errno", "itertools", "json", "logging", "math", "os", "re",
                "stat", "types", "typing", "unicodedata", "urllib.parse", "..logging_config", "..sanitization",
                "..search.config_files", ".contracts",
            },
            set(),
        )
        for name in names:
            for forbidden in ("clients", "governance", "providers", "websocket", "upstream"):
                self.assertNotIn(forbidden, name)

    def test_the_reader_names_exactly_the_one_file(self):
        self.assertEqual(
            (reader.STORAGE_DIR, reader.STORAGE_FILE, reader.STORAGE_KEY),
            (".storage", "core.config_entries", "core.config_entries"),
        )
        source = (PACKAGE / "native_reads/options_reader.py").read_text()
        for needle in ("auth_provider", "core.entity_registry", "core.device_registry", "secrets"):
            self.assertNotIn(f'"{needle}', source)

    def test_the_closed_causes_are_exactly_the_documented_seven(self):
        self.assertEqual(
            reader.CAUSES,
            (
                "storage_unavailable", "storage_not_regular", "storage_too_large",
                "storage_unreadable", "storage_unparseable", "storage_version_unsupported",
                "storage_shape_invalid",
            ),
        )

    def test_the_constants_match_the_documented_caps(self):
        self.assertEqual(
            (reader.MAX_FILE_BYTES, reader.MAX_DEPTH, reader.MAX_KEYS, reader.MAX_ITEMS,
             reader.MAX_STRING, reader.MAX_ENTRY_BYTES, reader.KNOWN_STORAGE_MINOR, reader.MIN_STORAGE_MINOR),
            (4 * 1024 * 1024, 8, 200, 200, 8192, 32 * 1024, 5, 5),
        )


class FailureNeverRaisesOrLogsData(MountCase):
    def test_an_unexpected_error_is_a_closed_cause_with_the_type_name_only(self):
        self.put(envelope([entry()]))
        with patch.object(reader, "_parse", side_effect=RuntimeError(f"leak {SECRET_VALUE} {self.base}")):
            with self.assertLogs(reader._LOGGER, level=logging.WARNING) as logs:
                result = reader.read_entry_options()
        self.assertEqual((result.status, result.cause), ("failed", "storage_unreadable"))
        text = "\n".join(logs.output) + repr(logs.records[0].__dict__)
        self.assertIn("RuntimeError", text)
        self.assertNotIn(SECRET_VALUE, text)
        self.assertNotIn(os.fspath(self.base), text)

    def test_an_unexpected_error_puts_no_exception_text_in_the_result(self):
        self.put(envelope([entry()]))
        leak = f"leak {SECRET_VALUE} {self.base}"
        for error in (RuntimeError(leak), KeyError(leak), OSError(leak)):
            with self.subTest(error=type(error).__name__):
                with patch.object(reader, "_parse", side_effect=error):
                    with self.assertLogs(reader._LOGGER, level=logging.WARNING):
                        result = reader.read_entry_options()
                self.assertEqual((result.status, result.cause), ("failed", "storage_unreadable"))
                for field in ("storage_minor", "mtime", "basis"):
                    self.assertIsNone(getattr(result, field), field)
                self.assertEqual((dict(result.entries), result.skipped, result.source), ({}, 0, reader.SOURCE))
                for needle in (SECRET_VALUE, os.fspath(self.base), "leak"):
                    self.assertNotIn(needle, repr(result))

    def test_a_refusal_logs_its_cause_and_never_text_or_paths(self):
        self.put(envelope([entry(options={"password": SECRET_VALUE})], version=7))
        with self.assertLogs(reader._LOGGER, level=logging.WARNING) as logs:
            result = reader.read_entry_options((KNOWN_SECRET,))
        self.assertEqual(result.cause, "storage_version_unsupported")
        text = "\n".join(logs.output)
        self.assertIn("storage_version_unsupported", text)
        for needle in (SECRET_VALUE, os.fspath(self.base), "core.config_entries"):
            self.assertNotIn(needle, text)

    def test_a_successful_read_logs_nothing(self):
        self.put(envelope([entry()]))
        with self.assertNoLogs(reader._LOGGER, level=logging.DEBUG):
            reader.read_entry_options()


if __name__ == "__main__":
    unittest.main()
