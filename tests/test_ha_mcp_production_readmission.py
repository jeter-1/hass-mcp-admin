from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
TESTS = ROOT / "tests"
sys.path.insert(0, str(BETA))
sys.path.insert(0, str(TESTS))

from ha_mcp_engineering.signed_registry.journal import (  # noqa: E402
    MAX_CACHE_BYTES,
    MAX_DENIAL_JOURNALS,
    PENDING_SCHEMA_VERSION,
    REGISTRY_URL,
    ReleaseRegistryOperationalError,
    SignedReleaseRegistry,
    TRUST_ANCHOR_KEY_ID,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.application import validate_settings  # noqa: E402
from ha_mcp_engineering.signed_registry import (  # noqa: E402
    RegistryEnvelope,
    canonical_json,
)
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)
from signed_registry_fixtures import (  # noqa: E402
    NOW,
    RegistrySigner,
    reviewed_entry,
    revocation,
)


class ProductionVectorTests(unittest.TestCase):

    def test_production_runtime_never_imports_test_support(self):
        runtime = BETA / "ha_mcp_engineering"
        for path in runtime.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("support.automatic_readmission", text, path)
            self.assertNotIn("tests.support", text, path)


class OperationalSignedRegistryTests(
    unittest.IsolatedAsyncioTestCase
):
    async def test_registry_http_reader_accumulates_fragmented_body_to_eof(self):
        class Content:
            def __init__(self, chunks):
                self.chunks = list(chunks)

            async def read(self, _maximum):
                return self.chunks.pop(0) if self.chunks else b""

        class Response:
            status = 200
            content_length = None

            def __init__(self, chunks):
                self.content = Content(chunks)

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

        class Session:
            def __init__(self, response, **_kwargs):
                self.response = response

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            def get(self, _url, **_kwargs):
                return self.response

        registry = SignedReleaseRegistry(enabled=False, public_key="")
        response = Response([b"first", b"-", b"second"])
        with patch(
            "ha_mcp_engineering.signed_registry.journal.aiohttp."
            "ClientSession",
            side_effect=lambda **kwargs: Session(response, **kwargs),
        ):
            raw = await registry._fetch_bytes(REGISTRY_URL, 32)
        self.assertEqual(raw, b"first-second")

    async def test_signed_journal_bootstrap_catchup_and_compaction(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)

        def chain(count, *, start=1, previous=None):
            result = []
            prior = previous
            for sequence in range(start, start + count):
                raw = signer.raw(
                    sequence=sequence,
                    previous_registry_sha256=prior,
                    generated_at=NOW + timedelta(seconds=sequence),
                    expires_at=NOW + timedelta(days=2),
                    entries=[],
                    revocations=[],
                )
                result.append(raw)
                prior = RegistryEnvelope.from_bytes(raw).content_digest
            return result

        first_three = chain(3)
        with tempfile.TemporaryDirectory() as directory:
            async def fresh_fetcher(_url, _maximum):
                return signer.journal_raw(envelopes=first_three)

            fresh = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=Path(directory) / "fresh.json",
                fetcher=fresh_fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await fresh.refresh())
            self.assertEqual(fresh.authority().sequence, 3)

            responses = [
                signer.journal_raw(envelopes=[first_three[0]]),
                signer.journal_raw(envelopes=first_three),
            ]

            async def fetcher(_url, _maximum):
                return responses.pop(0)

            catching_up = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=Path(directory) / "catchup.json",
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await catching_up.refresh())
            self.assertEqual(catching_up.authority().sequence, 1)
            self.assertTrue(await catching_up.refresh())
            self.assertEqual(catching_up.authority().sequence, 3)

            first_window = chain(64)
            sequence_64 = RegistryEnvelope.from_bytes(first_window[-1])
            sequence_65 = chain(
                1,
                start=65,
                previous=sequence_64.content_digest,
            )[0]
            windows = [
                signer.journal_raw(envelopes=first_window),
                signer.journal_raw(envelopes=[sequence_65]),
            ]

            async def window_fetcher(_url, _maximum):
                return windows.pop(0)

            compacted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=Path(directory) / "compacted.json",
                fetcher=window_fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await compacted.refresh())
            self.assertEqual(compacted.authority().sequence, 64)
            self.assertTrue(await compacted.refresh())
            self.assertEqual(compacted.authority().sequence, 65)

    async def test_corrupt_cache_recovers_only_from_authenticated_checkpoint(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        checkpoint = signer.raw(
            sequence=7,
            previous_registry_sha256="sha256:" + "1" * 64,
            generated_at=NOW,
            expires_at=NOW + timedelta(days=1),
            entries=[],
            revocations=[],
        )
        journal = signer.journal_raw(envelopes=[checkpoint])
        tampered = json.loads(journal)
        tampered["checkpoint_sequence"] = 6
        responses = [json.dumps(tampered).encode("utf-8"), journal]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            cache.write_bytes(b"corrupt")
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(registry.authority().surface_denied)
            self.assertFalse(await registry.refresh())
            self.assertTrue(registry.authority().surface_denied)
            self.assertTrue(await registry.refresh())
            self.assertEqual(registry.authority().sequence, 7)
            self.assertFalse(registry.authority().surface_denied)

    async def test_registry_and_cache_schema_versions_require_exact_integers(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        invalid_journals = []
        for invalid in (True, 1.0):
            unsigned = signer.journal_unsigned(
                sequence=1,
                entries=[],
                revocations=[],
            )
            unsigned["schema_version"] = invalid
            invalid_journals.append(
                canonical_json(signer.sign_mapping(unsigned))
            )

        with tempfile.TemporaryDirectory() as directory:
            responses = list(invalid_journals)

            async def fetcher(_url, _maximum):
                return responses.pop(0)

            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=Path(directory) / "cache.json",
                fetcher=fetcher,
                now=lambda: NOW,
            )
            for _invalid in invalid_journals:
                self.assertFalse(await registry.refresh())
                self.assertFalse(
                    registry.authority().positive_authority_current
                )

        valid_journal = json.loads(
            signer.journal_raw(
                sequence=1,
                entries=[],
                revocations=[],
            )
        )
        for suffix, document in (
            (
                "cache",
                {
                    "schema_version": 3.0,
                    "authority_journal": valid_journal,
                },
            ),
            (
                "pending",
                {
                    "schema_version": 3.0,
                    "candidate_journal": valid_journal,
                    "retained_denial_journals": [],
                },
            ),
        ):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as directory:
                cache = Path(directory) / "cache.json"
                target = (
                    cache
                    if suffix == "cache"
                    else cache.with_name(cache.name + ".pending")
                )
                target.write_bytes(canonical_json(document))
                restarted = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    now=lambda: NOW,
                )
                self.assertTrue(restarted.authority().surface_denied)
                self.assertFalse(
                    restarted.authority().positive_authority_current
                )

    async def test_lifecycle_witness_is_strict_bounded_and_hash_bound(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        raw = signer.journal_raw(
            sequence=1,
            entries=[],
            revocations=[],
        )
        for label in (
            "missing",
            "malformed",
            "oversized",
            "refreshing",
            "mismatched",
            "duplicate_key",
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                async def fetcher(_url, _maximum):
                    return raw

                cache = Path(directory) / "cache.json"
                writer = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    fetcher=fetcher,
                    now=lambda: NOW,
                )
                self.assertTrue(await writer.refresh())
                witness = writer._lifecycle_witness_path()
                digest = writer._authority_journal.content_digest
                if label == "missing":
                    witness.unlink()
                elif label == "malformed":
                    witness.write_bytes(b"not-json")
                elif label == "oversized":
                    witness.write_bytes(b"x" * 513)
                elif label == "refreshing":
                    witness.write_bytes(
                        canonical_json(
                            {
                                "schema_version": 1,
                                "state": "refreshing",
                                "authority_journal_sha256": digest,
                            }
                        )
                    )
                elif label == "mismatched":
                    witness.write_bytes(
                        canonical_json(
                            {
                                "schema_version": 1,
                                "state": "committed",
                                "authority_journal_sha256": (
                                    "sha256:" + "0" * 64
                                ),
                            }
                        )
                    )
                else:
                    witness.write_bytes(
                        (
                            '{"schema_version":1,"schema_version":1,'
                            '"state":"committed",'
                            f'"authority_journal_sha256":"{digest}"}}'
                        ).encode("utf-8")
                    )

                restarted = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    now=lambda: NOW,
                )
                self.assertTrue(restarted.authority().surface_denied)
                self.assertFalse(
                    restarted.authority().positive_authority_current
                )
                self.assertEqual(
                    restarted.snapshot()["cache_status"],
                    "invalid",
                )

    async def test_empty_bootstrap_witness_distinguishes_outage_from_denial(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)

        async def unavailable(_url, _maximum):
            raise OSError("synthetic registry outage")

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=unavailable,
                now=lambda: NOW,
            )
            self.assertFalse(await registry.refresh())
            self.assertFalse(registry.authority().surface_denied)
            self.assertEqual(registry.snapshot()["cache_status"], "missing")
            self.assertTrue(registry._lifecycle_witness_path().exists())

            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=unavailable,
                now=lambda: NOW,
            )
            self.assertFalse(restarted.authority().surface_denied)
            self.assertEqual(restarted.snapshot()["cache_status"], "missing")

            witness = restarted._lifecycle_witness_path()
            witness.write_bytes(
                witness.read_bytes().replace(
                    b'"committed"', b'"refreshing"'
                )
            )
            interrupted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=unavailable,
                now=lambda: NOW,
            )
            self.assertTrue(interrupted.authority().surface_denied)
            self.assertEqual(
                interrupted.snapshot()["cache_status"], "invalid"
            )

        invalid_witnesses = {
            "malformed": b"not-json",
            "oversized": b"x" * 513,
            "mismatched": canonical_json(
                {
                    "schema_version": 1,
                    "state": "committed",
                    "authority_journal_sha256": "sha256:" + "0" * 64,
                }
            ),
            "duplicate_key": (
                '{"schema_version":1,"schema_version":1,'
                '"state":"committed",'
                '"authority_journal_sha256":"sha256:'
                + "0" * 64
                + '"}'
            ).encode("utf-8"),
        }
        for label, payload in invalid_witnesses.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                cache = Path(directory) / "cache.json"
                cache.with_name(cache.name + ".lifecycle").write_bytes(
                    payload
                )
                invalid = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    fetcher=unavailable,
                    now=lambda: NOW,
                )
                self.assertTrue(invalid.authority().surface_denied)
                self.assertEqual(
                    invalid.snapshot()["cache_status"], "invalid"
                )

        with tempfile.TemporaryDirectory() as directory:
            genuinely_fresh = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=Path(directory) / "cache.json",
                fetcher=unavailable,
                now=lambda: NOW,
            )
            self.assertFalse(genuinely_fresh.authority().surface_denied)
            self.assertEqual(
                genuinely_fresh.snapshot()["cache_status"], "missing"
            )

    async def test_first_bootstrap_revocation_storage_failure_is_durable_denial(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        active_version = "8.2.0"
        raw = signer.journal_raw(
            sequence=1,
            entries=[],
            revocations=[
                revocation(
                    entry_id="ha-mcp-v8.2.0-synthetic",
                    version=active_version,
                )
            ],
        )
        fetched = False

        async def fetcher(_url, _maximum):
            nonlocal fetched
            fetched = True
            return raw

        original_temporary = tempfile.NamedTemporaryFile

        def fail_candidate_storage(*args, **kwargs):
            if fetched and ".pending." in kwargs.get("prefix", ""):
                raise OSError("synthetic cache volume outage")
            return original_temporary(*args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            with patch(
                "ha_mcp_engineering.signed_registry.journal."
                "tempfile.NamedTemporaryFile",
                side_effect=fail_candidate_storage,
            ):
                self.assertFalse(await registry.refresh())
            self.assertTrue(registry.authority().surface_denied)
            self.assertTrue(
                registry.authority().revoked("ha-mcp", active_version)
            )
            self.assertFalse(cache.exists())
            self.assertTrue(registry._lifecycle_witness_path().exists())

            async def unavailable(_url, _maximum):
                raise OSError("synthetic registry outage")

            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=unavailable,
                now=lambda: NOW,
            )
            self.assertTrue(restarted.authority().surface_denied)
            self.assertFalse(await restarted.refresh())
            self.assertTrue(restarted.authority().surface_denied)

    async def test_missing_main_cache_with_committed_witness_is_denial(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        raw = signer.journal_raw(
            sequence=1,
            entries=[],
            revocations=[
                revocation(
                    entry_id="ha-mcp-v8.2.0-synthetic",
                    version="8.2.0",
                )
            ],
        )

        async def fetcher(_url, _maximum):
            return raw

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            self.assertTrue(cache.exists())
            cache.unlink()

            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                now=lambda: NOW,
            )
            self.assertTrue(restarted.authority().surface_denied)
            self.assertFalse(
                restarted.authority().positive_authority_current
            )
            self.assertEqual(
                restarted.snapshot()["cache_status"], "invalid"
            )

    async def test_journal_intermediate_refusal_matrix_and_no_tip_shortcut(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        first = signer.raw(sequence=1, entries=[], revocations=[])
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            generated_at=NOW,
            entries=[],
            revocations=[],
        )
        second_digest = RegistryEnvelope.from_bytes(second).content_digest
        third = signer.raw(
            sequence=3,
            previous_registry_sha256=second_digest,
            generated_at=NOW + timedelta(seconds=1),
            entries=[],
            revocations=[],
        )
        disconnected = signer.raw(
            sequence=2,
            previous_registry_sha256="sha256:" + "0" * 64,
            generated_at=NOW,
            entries=[],
            revocations=[],
        )
        conflict = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            generated_at=NOW,
            entries=[],
            revocations=[revocation()],
        )
        cases = {
            "missing": signer.journal_raw(envelopes=[first, third]),
            "disconnected": signer.journal_raw(
                envelopes=[first, disconnected]
            ),
            "duplicate": signer.journal_raw(
                envelopes=[first, second, second]
            ),
            "conflicting": signer.journal_raw(
                envelopes=[first, second, conflict]
            ),
            "capacity": signer.journal_raw(
                envelopes=[first] * 65
            ),
            "other_checkpoint_sequence": signer.journal_raw(
                envelopes=[second], checkpoint_sequence=3
            ),
            "other_checkpoint_previous": signer.journal_raw(
                envelopes=[second],
                checkpoint_previous_registry_sha256=second_digest,
            ),
            "bare_tip": third,
        }
        for label, raw in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                async def fetcher(_url, _maximum, value=raw):
                    return value

                registry = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=Path(directory) / "cache.json",
                    fetcher=fetcher,
                    now=lambda: NOW,
                )
                self.assertFalse(await registry.refresh())
                self.assertIsNone(registry.authority().envelope)

    async def test_skipped_revocation_is_retained_across_restart(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        first = signer.raw(sequence=1, entries=[], revocations=[])
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            generated_at=NOW,
            entries=[],
            revocations=[revocation(version="8.2.0")],
        )
        second_digest = RegistryEnvelope.from_bytes(second).content_digest
        third = signer.raw(
            sequence=3,
            previous_registry_sha256=second_digest,
            generated_at=NOW + timedelta(seconds=1),
            entries=[],
            revocations=[],
        )
        journal = signer.journal_raw(envelopes=[first, second, third])
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"

            async def fetcher(_url, _maximum):
                return journal

            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            self.assertTrue(registry.authority().revoked("ha-mcp", "8.2.0"))
            fifth = signer.raw(
                sequence=5,
                previous_registry_sha256="sha256:" + "4" * 64,
                generated_at=NOW + timedelta(seconds=2),
                entries=[],
                revocations=[],
            )
            compacted = signer.journal_raw(
                envelopes=[fifth],
                revocation_sources=[second],
            )

            async def compacted_fetcher(_url, _maximum):
                return compacted

            registry._fetcher = compacted_fetcher
            self.assertTrue(await registry.refresh())
            self.assertEqual(registry.authority().sequence, 5)
            self.assertTrue(registry.authority().revoked("ha-mcp", "8.2.0"))
            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                now=lambda: NOW,
            )
            self.assertEqual(restarted.authority().sequence, 5)
            self.assertTrue(restarted.authority().revoked("ha-mcp", "8.2.0"))

    async def test_revocation_source_capacity_denies_old_authority_and_restart(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        active_version = "8.2.1"
        chain = []
        previous = None
        for sequence in range(1, 11):
            revoked_version = (
                active_version if sequence == 10 else f"8.1.{sequence}"
            )
            raw = signer.raw(
                sequence=sequence,
                previous_registry_sha256=previous,
                generated_at=NOW + timedelta(seconds=sequence),
                expires_at=NOW + timedelta(days=1),
                entries=(
                    [
                        reviewed_entry(
                            entry_id="ha-mcp-v8.2.1-synthetic",
                            version=active_version,
                        )
                    ]
                    if sequence == 1
                    else []
                ),
                revocations=(
                    []
                    if sequence == 1
                    else [
                        revocation(
                            entry_id=f"ha-mcp-{revoked_version}-synthetic",
                            version=revoked_version,
                        )
                    ]
                ),
            )
            chain.append(raw)
            previous = RegistryEnvelope.from_bytes(raw).content_digest

        responses = [
            signer.journal_raw(envelopes=[chain[0]]),
            signer.journal_raw(envelopes=chain),
        ]
        attempted_restore = signer.raw(
            sequence=11,
            previous_registry_sha256=previous,
            generated_at=NOW + timedelta(seconds=11),
            expires_at=NOW + timedelta(days=1),
            entries=[
                reviewed_entry(
                    entry_id="ha-mcp-v8.2.1-synthetic",
                    version=active_version,
                )
            ],
            revocations=[],
        )
        responses.append(
            signer.journal_raw(envelopes=[attempted_restore])
        )
        attempted_restore_digest = RegistryEnvelope.from_bytes(
            attempted_restore
        ).content_digest
        safe_version = "8.2.2"
        corrected = signer.raw(
            sequence=12,
            previous_registry_sha256=attempted_restore_digest,
            generated_at=NOW + timedelta(seconds=12),
            expires_at=NOW + timedelta(days=1),
            entries=[
                reviewed_entry(
                    entry_id="ha-mcp-v8.2.2-synthetic",
                    version=safe_version,
                )
            ],
            revocations=[
                *[
                    revocation(
                        entry_id=f"ha-mcp-8.1.{sequence}-synthetic",
                        version=f"8.1.{sequence}",
                    )
                    for sequence in range(2, 10)
                ],
                revocation(
                    entry_id=f"ha-mcp-{active_version}-synthetic",
                    version=active_version,
                ),
            ],
        )
        responses.append(signer.journal_raw(envelopes=[corrected]))

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            self.assertIsNotNone(
                registry.authority().entry_for("ha-mcp", active_version)
            )
            self.assertFalse(await registry.refresh())
            authority = registry.authority()
            self.assertEqual(authority.sequence, 10)
            self.assertTrue(authority.surface_denied)
            self.assertFalse(authority.positive_authority_current)
            self.assertTrue(authority.revoked("ha-mcp", active_version))
            self.assertEqual(
                registry.snapshot()["last_failure_reason"],
                "registry_revocation_history_capacity_exhausted",
            )
            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertEqual(restarted.authority().sequence, 10)
            self.assertTrue(restarted.authority().surface_denied)
            self.assertFalse(
                restarted.authority().positive_authority_current
            )
            self.assertTrue(
                restarted.authority().revoked("ha-mcp", active_version)
            )

            # A later signed checkpoint cannot omit retained denial evidence
            # and thereby restore the previously revoked release.
            self.assertFalse(await restarted.refresh())
            self.assertEqual(restarted.authority().sequence, 11)
            self.assertTrue(restarted.authority().surface_denied)
            self.assertFalse(
                restarted.authority().positive_authority_current
            )
            self.assertTrue(
                restarted.authority().revoked("ha-mcp", active_version)
            )
            second_restart = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertEqual(second_restart.authority().sequence, 11)
            self.assertTrue(second_restart.authority().surface_denied)
            self.assertFalse(
                second_restart.authority().positive_authority_current
            )
            self.assertTrue(
                second_restart.authority().revoked(
                    "ha-mcp",
                    active_version,
                )
            )

            # A later linked checkpoint may recover global availability only
            # after it carries every retained denial in a representable form.
            self.assertTrue(await second_restart.refresh())
            recovered = second_restart.authority()
            self.assertEqual(recovered.sequence, 12)
            self.assertFalse(recovered.surface_denied)
            self.assertTrue(recovered.positive_authority_current)
            self.assertTrue(recovered.revoked("ha-mcp", active_version))
            self.assertIsNotNone(
                recovered.entry_for("ha-mcp", safe_version)
            )

    async def test_denial_journal_overflow_is_permanent_across_restart(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        active_version = "8.2.1"
        active_entry = reviewed_entry(
            entry_id="ha-mcp-v8.2.1-synthetic",
            version=active_version,
        )
        first = signer.raw(
            sequence=1,
            entries=[active_entry],
            revocations=[],
        )
        previous = RegistryEnvelope.from_bytes(first).content_digest
        candidates = []
        for sequence in range(2, MAX_DENIAL_JOURNALS + 3):
            is_overflow_candidate = (
                sequence == MAX_DENIAL_JOURNALS + 2
            )
            revoked_version = (
                active_version
                if is_overflow_candidate
                else f"8.0.{sequence}"
            )
            candidate = signer.raw(
                sequence=sequence,
                previous_registry_sha256=previous,
                generated_at=NOW + timedelta(seconds=sequence),
                expires_at=NOW + timedelta(days=1),
                entries=[],
                revocations=[
                    revocation(
                        entry_id=(
                            active_entry["entry_id"]
                            if is_overflow_candidate
                            else f"ha-mcp-8.0.{sequence}-synthetic"
                        ),
                        version=revoked_version,
                    )
                ],
            )
            candidates.append(candidate)
            previous = RegistryEnvelope.from_bytes(
                candidate
            ).content_digest

        recovery_sequence = MAX_DENIAL_JOURNALS + 3
        recovery = signer.raw(
            sequence=recovery_sequence,
            previous_registry_sha256=previous,
            generated_at=NOW + timedelta(seconds=recovery_sequence),
            expires_at=NOW + timedelta(days=1),
            entries=[active_entry],
            revocations=[
                revocation(
                    entry_id=f"ha-mcp-8.0.{sequence}-synthetic",
                    version=f"8.0.{sequence}",
                )
                for sequence in range(2, MAX_DENIAL_JOURNALS + 2)
            ],
        )
        recovery_raw = signer.journal_raw(envelopes=[recovery])
        responses = [
            signer.journal_raw(envelopes=[first]),
            *[
                signer.journal_raw(envelopes=[candidate])
                for candidate in candidates
            ],
            recovery_raw,
            recovery_raw,
            recovery_raw,
        ]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            self.assertTrue(await registry.refresh())
            for _candidate in candidates[1:]:
                self.assertFalse(await registry.refresh())
            self.assertEqual(
                registry.authority().sequence,
                MAX_DENIAL_JOURNALS + 2,
            )
            self.assertTrue(registry.authority().surface_denied)
            self.assertTrue(registry._volatile_revocation_overflow)

            self.assertFalse(await registry.refresh())
            self.assertFalse(await registry.refresh())
            self.assertTrue(registry.authority().surface_denied)
            self.assertFalse(
                registry.authority().positive_authority_current
            )
            self.assertTrue(registry._volatile_revocation_overflow)

            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertEqual(
                restarted.authority().sequence,
                MAX_DENIAL_JOURNALS + 2,
            )
            self.assertTrue(restarted.authority().surface_denied)
            self.assertTrue(restarted._volatile_revocation_overflow)
            self.assertFalse(await restarted.refresh())
            self.assertTrue(restarted.authority().surface_denied)
            self.assertFalse(
                restarted.authority().positive_authority_current
            )
            self.assertIsNone(
                restarted.authority().entry_for(
                    "ha-mcp",
                    active_version,
                )
            )

    async def test_write_ahead_witness_blocks_composed_storage_outage(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        active_version = "8.2.1"
        entry = reviewed_entry(
            entry_id="ha-mcp-v8.2.1-synthetic",
            version=active_version,
        )
        first = signer.raw(sequence=1, entries=[entry], revocations=[])
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            generated_at=NOW + timedelta(seconds=1),
            expires_at=NOW + timedelta(days=1),
            entries=[],
            revocations=[
                revocation(
                    entry_id=entry["entry_id"],
                    version=active_version,
                )
            ],
        )
        outage_active = False
        fetch_count = 0

        async def fetcher(_url, _maximum):
            nonlocal fetch_count, outage_active
            fetch_count += 1
            if fetch_count == 1:
                return signer.journal_raw(envelopes=[first])
            outage_active = True
            return signer.journal_raw(envelopes=[second])

        original_replace = os.replace
        original_temporary = tempfile.NamedTemporaryFile

        def fail_storage_replace(source, target):
            if outage_active:
                raise OSError("synthetic cache volume outage")
            return original_replace(source, target)

        def fail_pending_temporary(*args, **kwargs):
            if outage_active and ".pending." in kwargs.get("prefix", ""):
                raise OSError("synthetic cache volume outage")
            return original_temporary(*args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            with patch(
                "ha_mcp_engineering.signed_registry.journal.os.replace",
                side_effect=fail_storage_replace,
            ), patch(
                "ha_mcp_engineering.signed_registry.journal."
                "tempfile.NamedTemporaryFile",
                side_effect=fail_pending_temporary,
            ):
                self.assertTrue(await registry.refresh())
                self.assertFalse(await registry.refresh())

            authority = registry.authority()
            self.assertTrue(authority.surface_denied)
            self.assertTrue(authority.revoked("ha-mcp", active_version))
            self.assertTrue(cache.exists())
            self.assertFalse(
                cache.with_name(cache.name + ".pending").exists()
            )
            self.assertFalse(
                cache.with_name(cache.name + ".previous").exists()
            )

            stale = signer.journal_raw(envelopes=[first])

            async def stale_fetcher(_url, _maximum):
                return stale

            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=stale_fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(restarted.authority().surface_denied)
            self.assertFalse(
                restarted.authority().positive_authority_current
            )
            self.assertFalse(await restarted.refresh())
            self.assertTrue(restarted.authority().surface_denied)
            self.assertFalse(
                restarted.authority().positive_authority_current
            )

    async def test_stale_pending_cannot_replace_later_revocation(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        active_version = "8.2.1"
        entry = reviewed_entry(
            entry_id="ha-mcp-v8.2.1-synthetic",
            version=active_version,
        )
        first = signer.raw(sequence=1, entries=[entry], revocations=[])
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            generated_at=NOW + timedelta(seconds=1),
            expires_at=NOW + timedelta(days=1),
            entries=[entry],
            revocations=[],
        )
        second_digest = RegistryEnvelope.from_bytes(second).content_digest
        third = signer.raw(
            sequence=3,
            previous_registry_sha256=second_digest,
            generated_at=NOW + timedelta(seconds=2),
            expires_at=NOW + timedelta(days=1),
            entries=[],
            revocations=[
                revocation(
                    entry_id=entry["entry_id"],
                    version=active_version,
                )
            ],
        )
        responses = [
            signer.journal_raw(envelopes=[first]),
            signer.journal_raw(envelopes=[second]),
            signer.journal_raw(envelopes=[third]),
        ]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            pending = cache.with_name(cache.name + ".pending")
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())

            original_unlink = Path.unlink

            def retain_pending(path, *args, **kwargs):
                if path == pending:
                    raise OSError("synthetic pending cleanup failure")
                return original_unlink(path, *args, **kwargs)

            with patch.object(
                Path,
                "unlink",
                autospec=True,
                side_effect=retain_pending,
            ):
                self.assertTrue(await registry.refresh())
            self.assertTrue(cache.exists())
            self.assertTrue(pending.exists())
            committed_restart = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                now=lambda: NOW,
            )
            self.assertTrue(
                committed_restart.authority().positive_authority_current
            )
            self.assertEqual(committed_restart.authority().sequence, 2)

            original_replace = os.replace

            def reject_pending_replacement(source, target):
                if Path(target) == pending:
                    raise OSError("synthetic pending replacement failure")
                return original_replace(source, target)

            with patch(
                "ha_mcp_engineering.signed_registry.journal.os.replace",
                side_effect=reject_pending_replacement,
            ):
                self.assertFalse(await registry.refresh())
            self.assertFalse(cache.exists())
            self.assertTrue(pending.exists())
            self.assertTrue(
                cache.with_name(cache.name + ".previous").exists()
            )

            alternate = signer.raw(
                sequence=3,
                previous_registry_sha256=second_digest,
                generated_at=NOW + timedelta(seconds=2),
                expires_at=NOW + timedelta(days=1),
                entries=[entry],
                revocations=[],
            )
            alternate_raw = signer.journal_raw(envelopes=[alternate])

            async def alternate_fetcher(_url, _maximum):
                return alternate_raw

            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=alternate_fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(restarted.authority().surface_denied)
            self.assertTrue(restarted._volatile_revocation_overflow)
            for _attempt in range(2):
                self.assertFalse(await restarted.refresh())
            self.assertTrue(restarted.authority().surface_denied)
            self.assertFalse(
                restarted.authority().positive_authority_current
            )
            self.assertIsNone(
                restarted.authority().entry_for(
                    "ha-mcp",
                    active_version,
                )
            )

    async def test_missing_release_is_fetched_again_only_after_the_interval(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        version = "8.2.1"
        entry = reviewed_entry(
            entry_id="ha-mcp-v8.2.1-synthetic", version=version
        )
        first = signer.raw(sequence=1, entries=[], revocations=[])
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=(
                RegistryEnvelope.from_bytes(first).content_digest
            ),
            generated_at=NOW + timedelta(seconds=1),
            expires_at=NOW + timedelta(days=1),
            entries=[entry],
            revocations=[],
        )
        empty = signer.journal_raw(envelopes=[first])
        responses = [empty, signer.journal_raw(envelopes=[first, second])]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        interval = (
            "ha_mcp_engineering.signed_registry.journal."
            "MISSING_RELEASE_REFRESH_INTERVAL_SECONDS"
        )
        with tempfile.TemporaryDirectory() as directory:
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=Path(directory) / "cache.json",
                fetcher=fetcher,
                now=lambda: NOW,
            )

            async def ask():
                return await registry.refresh_for_missing_release(
                    server_name="ha-mcp", version=version
                )

            with patch(interval, 3600.0):
                self.assertTrue(await ask())
                self.assertFalse(await ask())
                self.assertEqual(len(responses), 1)
            with patch(interval, 0.0):
                self.assertTrue(await ask())
            self.assertEqual(responses, [])
            self.assertIsNotNone(
                registry.authority().entry_for("ha-mcp", version)
            )

    async def test_restart_accepts_only_the_exact_pending_residue(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        version = "8.2.1"
        entry = reviewed_entry(
            entry_id="ha-mcp-v8.2.1-synthetic", version=version
        )
        stale = signer.raw(
            sequence=1,
            entries=[],
            revocations=[
                revocation(entry_id=entry["entry_id"], version=version)
            ],
        )

        def follower(sequence, previous, entries):
            return signer.raw(
                sequence=sequence,
                previous_registry_sha256=previous,
                generated_at=NOW + timedelta(seconds=sequence),
                expires_at=NOW + timedelta(days=1),
                entries=entries,
                revocations=[],
            )

        stale_digest = RegistryEnvelope.from_bytes(stale).content_digest
        committed = follower(2, stale_digest, [entry])
        equal_conflict = follower(2, stale_digest, [])
        disconnected = follower(3, "sha256:" + "f" * 64, [entry])

        def pending_document(envelope, *retained):
            return canonical_json(
                {
                    "schema_version": PENDING_SCHEMA_VERSION,
                    "candidate_journal": json.loads(
                        signer.journal_raw(envelopes=[envelope])
                    ),
                    "retained_denial_journals": [
                        json.loads(signer.journal_raw(envelopes=[item]))
                        for item in retained
                    ],
                }
            )

        cases = {
            "exact": (pending_document(committed), False),
            "malformed": (b"not-json", True),
            "oversized": (b"x" * (MAX_CACHE_BYTES + 1), True),
            "lower_revocation": (pending_document(stale), True),
            "equal_conflict": (pending_document(equal_conflict), True),
            "disconnected": (pending_document(disconnected), True),
            "uncommitted_retained_denial": (
                pending_document(committed, stale),
                True,
            ),
        }

        async def fetcher(_url, _maximum):
            return signer.journal_raw(envelopes=[committed])

        for label, (payload, denied) in cases.items():
            with (
                self.subTest(label=label),
                tempfile.TemporaryDirectory() as directory,
            ):
                cache = Path(directory) / "cache.json"
                writer = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    fetcher=fetcher,
                    now=lambda: NOW,
                )
                self.assertTrue(await writer.refresh())
                cache.with_name(cache.name + ".pending").write_bytes(payload)
                authority = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    now=lambda: NOW,
                ).authority()
                self.assertEqual(authority.surface_denied, denied)
                self.assertEqual(
                    authority.positive_authority_current, not denied
                )

    async def test_marker_failure_boundaries_retire_positive_cache_first(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        active_version = "8.2.1"
        entry = reviewed_entry(
            entry_id="ha-mcp-v8.2.1-synthetic",
            version=active_version,
        )
        first = signer.raw(
            sequence=1,
            entries=[entry],
            revocations=[],
        )
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            generated_at=NOW + timedelta(seconds=1),
            expires_at=NOW + timedelta(days=1),
            entries=[],
            revocations=[
                revocation(
                    entry_id=entry["entry_id"],
                    version=active_version,
                )
            ],
        )
        initial = signer.journal_raw(envelopes=[first])
        revoked = signer.journal_raw(envelopes=[first, second])
        alternate_second = signer.journal_raw(
            envelopes=[
                signer.raw(
                    sequence=2,
                    previous_registry_sha256=first_digest,
                    generated_at=NOW + timedelta(seconds=1),
                    expires_at=NOW + timedelta(days=1),
                    entries=[entry],
                    revocations=[],
                )
            ]
        )
        attempted_restore = signer.journal_raw(
            envelopes=[
                signer.raw(
                    sequence=3,
                    previous_registry_sha256=(
                        RegistryEnvelope.from_bytes(second).content_digest
                    ),
                    generated_at=NOW + timedelta(seconds=2),
                    expires_at=NOW + timedelta(days=1),
                    entries=[entry],
                    revocations=[],
                )
            ]
        )

        for boundary in (
            "marker_create",
            "marker_file_fsync",
            "marker_replace",
            "marker_directory_fsync",
            "retirement_replace",
            "retirement_directory_fsync",
        ):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as directory:
                responses = [initial, revoked]
                restart_responses = [
                    initial,
                    alternate_second,
                    attempted_restore,
                ]

                async def fetcher(_url, _maximum):
                    return responses.pop(0)

                async def restore_fetcher(_url, _maximum):
                    return restart_responses.pop(0)

                cache = Path(directory) / "cache.json"
                registry = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    fetcher=fetcher,
                    now=lambda: NOW,
                )
                self.assertTrue(await registry.refresh())
                self.assertTrue(cache.exists())

                if boundary == "marker_create":
                    failure = patch(
                        "ha_mcp_engineering.signed_registry.journal."
                        "tempfile.NamedTemporaryFile",
                        side_effect=OSError("synthetic marker create failure"),
                    )
                elif boundary == "marker_file_fsync":
                    original_fsync = os.fsync
                    fsync_calls = 0

                    def fail_marker_file_fsync(fd):
                        nonlocal fsync_calls
                        fsync_calls += 1
                        if fsync_calls == 2:
                            raise OSError("synthetic marker fsync failure")
                        return original_fsync(fd)

                    failure = patch(
                        "ha_mcp_engineering.signed_registry.journal."
                        "os.fsync",
                        side_effect=fail_marker_file_fsync,
                    )
                elif boundary == "marker_replace":
                    original_replace = os.replace
                    replace_calls = 0

                    def fail_marker_replace(source, target):
                        nonlocal replace_calls
                        replace_calls += 1
                        if replace_calls == 2:
                            raise OSError("synthetic marker replace failure")
                        return original_replace(source, target)

                    failure = patch(
                        "ha_mcp_engineering.signed_registry.journal."
                        "os.replace",
                        side_effect=fail_marker_replace,
                    )
                elif boundary == "marker_directory_fsync":
                    failure = patch.object(
                        SignedReleaseRegistry,
                        "_fsync_directory",
                        side_effect=[
                            None,
                            OSError("synthetic marker directory failure"),
                        ],
                    )
                elif boundary == "retirement_replace":
                    original_replace = os.replace

                    def fail_retirement_replace(source, target):
                        if Path(target) == cache.with_name(
                            cache.name + ".previous"
                        ):
                            raise OSError(
                                "synthetic retirement replace failure"
                            )
                        return original_replace(source, target)

                    failure = patch(
                        "ha_mcp_engineering.signed_registry.journal."
                        "os.replace",
                        side_effect=fail_retirement_replace,
                    )
                else:
                    original_fsync_directory = (
                        SignedReleaseRegistry._fsync_directory
                    )
                    fsync_directory_calls = 0

                    def fail_retirement_directory_fsync(parent):
                        nonlocal fsync_directory_calls
                        fsync_directory_calls += 1
                        if fsync_directory_calls == 1:
                            raise OSError(
                                "synthetic retirement directory failure"
                            )
                        return original_fsync_directory(parent)

                    failure = patch.object(
                        SignedReleaseRegistry,
                        "_fsync_directory",
                        side_effect=fail_retirement_directory_fsync,
                    )

                with failure:
                    self.assertFalse(await registry.refresh())
                self.assertTrue(registry.authority().surface_denied)
                self.assertFalse(
                    registry.authority().positive_authority_current
                )
                if boundary == "retirement_replace":
                    self.assertTrue(cache.exists())
                    self.assertTrue(
                        cache.with_name(cache.name + ".pending").exists()
                    )
                else:
                    self.assertFalse(cache.exists())
                    self.assertTrue(
                        cache.with_name(cache.name + ".previous").exists()
                    )

                restarted = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    fetcher=restore_fetcher,
                    now=lambda: NOW,
                )
                self.assertTrue(restarted.authority().surface_denied)
                self.assertFalse(
                    restarted.authority().positive_authority_current
                )
                self.assertFalse(await restarted.refresh())
                self.assertIn(
                    restarted.snapshot()["last_failure_reason"],
                    {
                        "registry_journal_disconnected",
                        "registry_sequence_rollback",
                    },
                )
                self.assertFalse(
                    restarted.authority().positive_authority_current
                )
                self.assertFalse(await restarted.refresh())
                self.assertFalse(
                    restarted.authority().positive_authority_current
                )
                self.assertFalse(await restarted.refresh())
                self.assertIn(
                    restarted.snapshot()["last_failure_reason"],
                    {
                        "registry_journal_disconnected",
                        "registry_previous_digest_mismatch",
                        "registry_revocation_history_missing",
                    },
                )
                self.assertFalse(
                    restarted.authority().positive_authority_current
                )

    async def test_failed_candidate_is_sequence_barrier_until_chained_success(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        first = signer.raw(sequence=1, entries=[], revocations=[])
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            generated_at=NOW,
            entries=[],
            revocations=[revocation(version="8.2.0")],
        )
        conflict = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            generated_at=NOW,
            entries=[],
            revocations=[],
        )
        second_digest = RegistryEnvelope.from_bytes(second).content_digest
        third = signer.raw(
            sequence=3,
            previous_registry_sha256=second_digest,
            generated_at=NOW + timedelta(seconds=1),
            entries=[],
            revocations=[],
        )
        responses = [
            signer.journal_raw(envelopes=[first]),
            signer.journal_raw(envelopes=[first, second]),
            signer.journal_raw(envelopes=[first, conflict]),
            signer.journal_raw(envelopes=[second, third]),
        ]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache_path,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            with patch.object(
                registry,
                "_write_cache",
                side_effect=ReleaseRegistryOperationalError(
                    "registry_cache_write_failed"
                ),
            ):
                self.assertFalse(await registry.refresh())
            self.assertEqual(registry.authority().sequence, 2)
            self.assertTrue(registry.authority().surface_denied)
            self.assertFalse(await registry.refresh())
            self.assertEqual(
                registry.snapshot()["last_failure_reason"],
                "registry_sequence_replay_conflict",
            )
            self.assertTrue(await registry.refresh())
            self.assertEqual(registry.authority().sequence, 3)
            self.assertFalse(registry.authority().surface_denied)
            self.assertTrue(registry.authority().revoked("ha-mcp", "8.2.0"))

    async def test_failed_preinstall_fsync_cleans_temporary_files(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)

        async def fetcher(_url, _maximum):
            return signer.journal_raw(
                sequence=1,
                entries=[],
                revocations=[],
            )

        with tempfile.TemporaryDirectory() as directory:
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=Path(directory) / "cache.json",
                fetcher=fetcher,
                now=lambda: NOW,
            )
            with patch(
                "ha_mcp_engineering.signed_registry.journal.os.fsync",
                side_effect=OSError("synthetic fsync failure"),
            ):
                self.assertFalse(await registry.refresh())
            self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_cache_retains_signed_revocation_as_denial_only(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        first = signer.raw(
            sequence=1,
            entries=[],
            revocations=[revocation(version="7.14.2")],
        )
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            entries=[],
            revocations=[],
            generated_at=NOW,
            expires_at=NOW + timedelta(days=1),
        )
        responses = [
            signer.journal_raw(envelopes=[first]),
            signer.journal_raw(envelopes=[first, second]),
        ]

        async def fetcher(url, maximum):
            self.assertEqual(url, REGISTRY_URL)
            self.assertGreater(maximum, 0)
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "registry-cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            self.assertTrue(await registry.refresh())
            authority = registry.authority()
            self.assertTrue(authority.positive_authority_current)
            self.assertTrue(authority.revoked("ha-mcp", "7.14.2"))

            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW + timedelta(days=2),
            )
            restored = restarted.authority()
            self.assertFalse(restored.positive_authority_current)
            self.assertTrue(restored.revoked("ha-mcp", "7.14.2"))
            self.assertEqual(
                restarted.snapshot()["freshness_status"],
                "denial_only",
            )

    async def test_rollback_replay_conflict_and_malformed_fail_closed(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        first = signer.raw(sequence=1, entries=[], revocations=[])
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            entries=[],
            revocations=[],
            generated_at=NOW,
        )
        conflict = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            entries=[],
            revocations=[revocation()],
            generated_at=NOW,
        )
        responses = [
            signer.journal_raw(envelopes=[first]),
            signer.journal_raw(envelopes=[first, second]),
            signer.journal_raw(envelopes=[first]),
            signer.journal_raw(envelopes=[first, conflict]),
            b"not-json",
        ]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache_path,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            self.assertTrue(await registry.refresh())
            accepted = registry.authority()
            self.assertEqual(accepted.sequence, 2)
            for expected_reason in (
                "registry_sequence_rollback",
                "registry_sequence_replay_conflict",
                "registry_journal_invalid",
            ):
                self.assertFalse(await registry.refresh())
                self.assertEqual(registry.authority(), accepted)
                self.assertEqual(
                    registry.snapshot()["last_failure_reason"],
                    expected_reason,
                )

    async def test_expired_unknown_key_and_tampering_never_enter_cache(self):
        trusted = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        unknown = RegistrySigner(key_id="synthetic-unknown-key")
        expired = trusted.raw(
            sequence=1,
            entries=[],
            revocations=[],
            generated_at=NOW - timedelta(days=2),
            expires_at=NOW - timedelta(days=1),
        )
        unknown_key = unknown.raw(
            sequence=1,
            entries=[],
            revocations=[],
        )
        tampered_mapping = json.loads(
            trusted.raw(
                sequence=1,
                entries=[],
                revocations=[],
            ).decode("utf-8")
        )
        tampered_mapping["registry_id"] = "ha-mcp-other-registry"
        tampered = json.dumps(tampered_mapping).encode("utf-8")
        responses = [
            trusted.journal_raw(envelopes=[expired]),
            unknown.journal_raw(envelopes=[unknown_key]),
            trusted.journal_raw(envelopes=[tampered]),
        ]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=trusted.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            for expected in (
                "registry_expired",
                "registry_unknown_key",
                "registry_invalid_signature",
            ):
                self.assertFalse(await registry.refresh())
                self.assertIsNone(registry.authority().envelope)
                self.assertEqual(
                    registry.snapshot()["last_failure_reason"],
                    expected,
                )
            self.assertFalse(cache.exists())

    async def test_corrupt_cache_fails_closed_without_partial_authority(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            cache.write_bytes(b'{"schema_version":1,"accepted_registry":')
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                now=lambda: NOW,
            )
            self.assertIsNone(registry.authority().envelope)
            self.assertTrue(registry.authority().surface_denied)
            self.assertEqual(registry.snapshot()["cache_status"], "invalid")

    async def test_restart_rejects_conflicting_and_disconnected_cache_topology(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        first = signer.raw(
            sequence=1,
            entries=[],
            revocations=[revocation(version="7.14.2")],
        )
        first_envelope = RegistryEnvelope.from_bytes(first)
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_envelope.content_digest,
            entries=[],
            revocations=[],
            generated_at=NOW,
        )
        conflicting = signer.raw(
            sequence=2,
            previous_registry_sha256=first_envelope.content_digest,
            entries=[],
            revocations=[revocation()],
            generated_at=NOW,
        )
        disconnected = signer.raw(
            sequence=2,
            previous_registry_sha256="sha256:" + "0" * 64,
            entries=[],
            revocations=[],
            generated_at=NOW,
        )
        cases = {
            "equal_sequence_conflict": signer.sign_mapping(
                signer.journal_unsigned(
                    envelopes=[first, second],
                    revocation_sources=[conflicting],
                )
            ),
            "disconnected_chain": signer.sign_mapping(
                signer.journal_unsigned(
                    envelopes=[first, disconnected],
                )
            ),
            "duplicate_source": signer.sign_mapping(
                signer.journal_unsigned(
                    envelopes=[first, second],
                    revocation_sources=[first, first],
                )
            ),
        }
        valid = signer.sign_mapping(
            signer.journal_unsigned(envelopes=[first, second])
        )
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "valid.json"
            async def valid_fetcher(_url, _maximum):
                return canonical_json(valid)

            writer = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=valid_fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await writer.refresh())
            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                now=lambda: NOW,
            )
            self.assertTrue(
                restarted.authority().positive_authority_current
            )

        for label, journal in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                cache = Path(directory) / "cache.json"
                cache.write_bytes(
                    canonical_json(
                        {
                            "schema_version": 3,
                            "authority_journal": journal,
                        }
                    )
                )
                registry = SignedReleaseRegistry(
                    enabled=True,
                    public_key=signer.public_key_base64,
                    cache_path=cache,
                    now=lambda: NOW,
                )
                self.assertFalse(
                    registry.authority().positive_authority_current
                )
                self.assertTrue(registry.authority().surface_denied)
                self.assertEqual(registry.snapshot()["cache_status"], "invalid")

    async def test_verified_revocation_remains_denial_only_on_cache_failure(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        first = signer.raw(sequence=1, entries=[], revocations=[])
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            entries=[],
            revocations=[revocation(version="8.2.0")],
            generated_at=NOW,
        )
        responses = [
            signer.journal_raw(envelopes=[first]),
            signer.journal_raw(envelopes=[first, second]),
        ]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache_path,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            with patch.object(
                registry,
                "_write_cache",
                side_effect=ReleaseRegistryOperationalError(
                    "registry_cache_write_failed"
                ),
            ):
                self.assertFalse(await registry.refresh())
            authority = registry.authority()
            self.assertEqual(authority.envelope.sequence, 1)
            self.assertEqual(authority.sequence, 2)
            self.assertTrue(authority.surface_denied)
            self.assertTrue(authority.revoked("ha-mcp", "8.2.0"))
            self.assertEqual(
                registry.snapshot()["last_failure_reason"],
                "registry_cache_write_failed",
            )
            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache_path,
                now=lambda: NOW,
            )
            restarted_authority = restarted.authority()
            self.assertEqual(restarted_authority.sequence, 2)
            self.assertTrue(restarted_authority.surface_denied)
            self.assertTrue(
                restarted_authority.revoked("ha-mcp", "8.2.0")
            )
            self.assertFalse(
                restarted_authority.positive_authority_current
            )

    async def test_persistence_failure_never_publishes_candidate(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)

        async def fetcher(_url, _maximum):
            return signer.journal_raw(
                sequence=1,
                entries=[],
                revocations=[],
            )

        with tempfile.TemporaryDirectory() as directory:
            blocked_parent = Path(directory) / "not-a-directory"
            blocked_parent.write_text("blocked", encoding="utf-8")
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=blocked_parent / "cache.json",
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertFalse(await registry.refresh())
            self.assertIsNone(registry.authority().envelope)
            self.assertEqual(
                registry.snapshot()["last_failure_reason"],
                "registry_cache_write_failed",
            )

    async def test_directory_fsync_failure_never_publishes_candidate(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)

        async def fetcher(_url, _maximum):
            return signer.journal_raw(
                sequence=1,
                entries=[],
                revocations=[],
            )

        real_fsync = os.fsync

        def fail_directory_fsync(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError("synthetic directory fsync failure")
            return real_fsync(descriptor)

        with tempfile.TemporaryDirectory() as directory:
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=Path(directory) / "cache.json",
                fetcher=fetcher,
                now=lambda: NOW,
            )
            with patch(
                "ha_mcp_engineering.signed_registry.journal.os.fsync",
                side_effect=fail_directory_fsync,
            ):
                self.assertFalse(await registry.refresh())
            self.assertIsNone(registry.authority().envelope)
            self.assertFalse(registry._cache_path.exists())
            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=registry._cache_path,
                now=lambda: NOW,
            )
            self.assertIsNone(restarted.authority().envelope)
            self.assertEqual(
                registry.snapshot()["last_failure_reason"],
                "registry_cache_write_failed",
            )

    async def test_failed_replacement_preserves_previous_cache(self):
        signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        first = signer.raw(sequence=1, entries=[], revocations=[])
        first_digest = RegistryEnvelope.from_bytes(first).content_digest
        second = signer.raw(
            sequence=2,
            previous_registry_sha256=first_digest,
            entries=[],
            revocations=[],
            generated_at=NOW,
        )
        responses = [
            signer.journal_raw(envelopes=[first]),
            signer.journal_raw(envelopes=[first, second]),
        ]

        async def fetcher(_url, _maximum):
            return responses.pop(0)

        real_fsync = os.fsync
        directory_calls = 0

        def fail_final_directory_fsync(descriptor):
            nonlocal directory_calls
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                directory_calls += 1
                if directory_calls == 2:
                    raise OSError("synthetic replacement fsync failure")
            return real_fsync(descriptor)

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache.json"
            registry = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                fetcher=fetcher,
                now=lambda: NOW,
            )
            self.assertTrue(await registry.refresh())
            with patch(
                "ha_mcp_engineering.signed_registry.journal.os.fsync",
                side_effect=fail_final_directory_fsync,
            ):
                self.assertFalse(await registry.refresh())
            self.assertEqual(registry.authority().envelope.sequence, 1)
            self.assertEqual(registry.authority().sequence, 2)
            self.assertTrue(registry.authority().surface_denied)

            restarted = SignedReleaseRegistry(
                enabled=True,
                public_key=signer.public_key_base64,
                cache_path=cache,
                now=lambda: NOW,
            )
            self.assertEqual(restarted.authority().envelope.sequence, 1)
            self.assertEqual(restarted.authority().sequence, 2)
            self.assertTrue(restarted.authority().surface_denied)

    def test_the_retired_option_is_never_checked_at_start(self):
        """HAMCP-652: the option may still be on; its key is not looked at."""

        for key in ("", "invalid", RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID).public_key_base64):
            for enabled in (False, True):
                with self.subTest(key=bool(key), enabled=enabled):
                    validate_settings(
                        replace(
                            _settings(key),
                            access_secret="s" * 32,
                            ha_mcp_release_registry_enabled=enabled,
                        )
                    )


class JournalGuardsWithoutASecondCheckTests(unittest.IsolatedAsyncioTestCase):
    """Each test names one guard of signed_registry/journal.py that stands alone.

    Without that guard an older list would be used again, or (the last test) a
    newer one that skips numbers would be taken and lose a revocation.
    """

    version = "8.2.1"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache = Path(directory.name) / "cache.json"
        self.signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        self.entry = reviewed_entry(
            entry_id="ha-mcp-v8.2.1-synthetic", version=self.version
        )
        self.first = self.signer.raw(
            sequence=1, entries=[self.entry], revocations=[]
        )
        # The newer list takes the release back.
        self.second = self.follower(
            2,
            self.first,
            revocations=[
                revocation(
                    entry_id=self.entry["entry_id"], version=self.version
                )
            ],
        )

    def follower(self, sequence, previous, *, revocations):
        return self.signer.raw(
            sequence=sequence,
            previous_registry_sha256=(
                RegistryEnvelope.from_bytes(previous).content_digest
            ),
            generated_at=NOW + timedelta(seconds=sequence),
            expires_at=NOW + timedelta(days=1),
            entries=[],
            revocations=revocations,
        )

    def registry(self, *envelopes, error=None, now=NOW):
        """One start of the server. Its fetch gives the envelopes or fails."""

        async def fetcher(_url, _maximum):
            if error is not None:
                raise error
            return self.signer.journal_raw(envelopes=list(envelopes))

        return SignedReleaseRegistry(
            enabled=True,
            public_key=self.signer.public_key_base64,
            cache_path=self.cache,
            fetcher=fetcher,
            now=lambda: now,
        )

    def witness_state(self):
        path = self.cache.with_name(self.cache.name + ".lifecycle")
        return json.loads(path.read_bytes())["state"]

    def write_pending(self, envelope):
        self.cache.with_name(self.cache.name + ".pending").write_bytes(
            canonical_json(
                {
                    "schema_version": PENDING_SCHEMA_VERSION,
                    "candidate_journal": json.loads(
                        self.signer.journal_raw(envelopes=[envelope])
                    ),
                    "retained_denial_journals": [],
                }
            )
        )

    async def interrupt_a_fetch(self):
        """The server stops while a fetch runs: the witness keeps its word."""

        stopped = self.registry(error=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            await stopped.refresh()
        self.assertEqual(self.witness_state(), "refreshing")

    def assert_old_list_is_used(self, registry):
        authority = registry.authority()
        self.assertFalse(authority.surface_denied)
        self.assertTrue(authority.positive_authority_current)
        self.assertIsNotNone(authority.entry_for("ha-mcp", self.version))
        self.assertEqual(registry.snapshot()["cache_status"], "valid")

    def assert_old_list_is_not_used(self, registry):
        authority = registry.authority()
        self.assertTrue(authority.surface_denied)
        self.assertFalse(authority.positive_authority_current)
        self.assertIsNone(authority.entry_for("ha-mcp", self.version))
        self.assertEqual(registry.snapshot()["cache_status"], "invalid")

    async def test_a_failed_fetch_does_not_end_an_interrupted_one(self):
        """_restore_refresh_witness: ``not witness_started``."""

        self.assertTrue(await self.registry(self.first).refresh())
        self.assert_old_list_is_used(self.registry())
        await self.interrupt_a_fetch()

        offline = self.registry(error=OSError("synthetic registry outage"))
        self.assert_old_list_is_not_used(offline)
        self.assertFalse(await offline.refresh())

        self.assertEqual(self.witness_state(), "refreshing")
        self.assert_old_list_is_not_used(self.registry())

    async def test_a_pending_residue_does_not_end_an_interrupted_fetch(self):
        """_load_committed_main_cache: ``state != "committed"``."""

        self.assertTrue(await self.registry(self.first).refresh())
        self.write_pending(self.first)
        self.assert_old_list_is_used(self.registry())

        await self.interrupt_a_fetch()

        self.assert_old_list_is_not_used(self.registry())

    async def test_a_witness_of_a_newer_list_refuses_an_older_pair(self):
        """_load_committed_main_cache: the digest in the witness."""

        self.assertTrue(await self.registry(self.first).refresh())
        older = self.cache.read_bytes()
        self.assertTrue(
            await self.registry(self.first, self.second).refresh()
        )
        self.assertEqual(self.witness_state(), "committed")

        self.cache.write_bytes(older)
        self.write_pending(self.first)

        self.assert_old_list_is_not_used(self.registry())

    async def test_a_saved_list_from_the_future_is_not_used(self):
        """_positive_is_current: not dated more than five minutes ahead."""

        self.assertTrue(await self.registry(self.first).refresh())
        generated = NOW - timedelta(minutes=1)
        for label, clock, used in (
            ("expired", NOW + timedelta(days=2), False),
            ("five_minutes", generated - timedelta(minutes=5), True),
            ("set_back", generated - timedelta(minutes=5, seconds=1), False),
            ("set_back_a_year", generated - timedelta(days=365), False),
        ):
            with self.subTest(label=label):
                registry = self.registry(now=clock)
                authority = registry.authority()
                self.assertEqual(authority.positive_authority_current, used)
                self.assertEqual(
                    authority.entry_for("ha-mcp", self.version) is not None,
                    used,
                )
                self.assertEqual(
                    registry.snapshot()["cache_status"],
                    "valid" if used else "denial_only",
                )

    async def test_a_gap_after_an_interrupted_fetch_is_refused(self):
        """_validate_candidate_journal: no missing number after a lost list."""

        self.assertTrue(await self.registry(self.first).refresh())
        await self.interrupt_a_fetch()
        third = self.follower(3, self.second, revocations=[])

        # Correctly signed and newer, but it does not show what list 2 said.
        gap = self.registry(third)
        self.assert_old_list_is_not_used(gap)
        self.assertFalse(await gap.refresh())
        self.assertEqual(
            gap.snapshot()["last_failure_reason"],
            "registry_journal_disconnected",
        )
        self.assertEqual(gap.authority().sequence, 1)
        self.assert_old_list_is_not_used(gap)
        self.assert_old_list_is_not_used(self.registry())

        whole = self.registry(self.first, self.second, third)
        self.assertTrue(await whole.refresh())
        authority = whole.authority()
        self.assertEqual(authority.sequence, 3)
        self.assertFalse(authority.surface_denied)
        self.assertTrue(authority.revoked("ha-mcp", self.version))


def _settings(public_key: str) -> Settings:
    return Settings(
        ha_url="http://supervisor/core",
        ha_token="synthetic-ha-token",
        access_secret="synthetic-engineering-secret",
        port=8100,
        audit_path="synthetic-audit.jsonl",
        rate_limit_per_minute=120,
        rate_limit_burst=25,
        destructive_services=frozenset(),
        upstream_dashboard_mcp_url=(
            "http://upstream:9583/synthetic-upstream-secret/mcp"
        ),
        ha_mcp_release_registry_enabled=True,
        ha_mcp_release_registry_public_key=public_key,
    )


class HaMcp920SignedReuseTests(unittest.TestCase):
    """HAMCP-437: 9.2.0 binds mixed read routes, so a signed entry never reuses
    its policy for another version."""

    def test_release_binds_mixed_read_routes(self):
        self.assertTrue(
            any(
                item.is_read_route
                and item.classification != "automatic_read"
                for item in load_reviewed_upstream_release_registry()
                .by_version["9.2.0"].policy.tools
            )
        )


if __name__ == "__main__":
    unittest.main()
