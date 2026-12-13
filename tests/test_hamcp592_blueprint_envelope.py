"""HAMCP-592 PR-6: get_blueprint serves parsed blueprint fields beside the source text.

The ruling for A6 option (ii): ``data`` stays the YAML string, the
refusal strings stay byte-identical plain-string returns, and the success
path gains ``metadata`` fields parsed from the same capped text: ``path``,
``domain``, ``name``, ``blueprint_metadata`` (six keys), ``inputs`` and
``config``. The read stays file-only and Core-independent (no REST or
WebSocket call); since HAMCP-686 the text comes from the confined sanitized
reader ``config_files.read_blueprint_source``. ``used_by`` is not served here;
the warning points to ``list_blueprints include_used_by=true`` (HAMCP-686).

Security points covered here:

* every new field passes ``sanitize_untrusted_data`` with the request's known
  secrets (the get_error_log call, ``max_string=2_048``); a planted known
  secret, a credential URL and a ``!secret`` name never reach them;
* Josh, Q-N: "QN 1". ``data`` also passes ``sanitize_untrusted_data`` with
  the same known secrets and no string bound: the whole file is sanitized
  before the ``MAX_CHARS`` cut, so a secret across the cut is still found; a
  clean file is returned byte-identical, a planted known secret or URL
  credential is redacted from the whole reply, and the truncation marker is
  appended after the pass;
* ``!input`` becomes ``{"__input__": name}``; ``!secret`` and every other
  non-``!input`` tag become ``None`` and are never resolved or echoed;
* the parse runs only on text within ``MAX_CHARS`` and refuses a document
  whose alias-expanded node count exceeds ``MAX_BLUEPRINT_NODES`` or whose
  alias-expanded depth exceeds ``MAX_BLUEPRINT_DEPTH``, so an alias bomb or
  an alias chain cannot expand;
* a parse failure, a truncated source and an over-bound structure each omit
  ``inputs`` and ``config`` and add a named warning.

Synthetic values only; no endpoint is contacted.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering import sanitization  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from random_run_support import masked  # noqa: E402

KNOWN_SECRET = "hamcp592-synthetic-known-secret-7f3a91c2"
CREDENTIAL_URL = "https://synthetic-user:synthetic-pass@example.invalid/hook"
BLUEPRINT_KEYS = ("name", "description", "source_url", "author", "domain", "homeassistant")

PLAIN = """\
blueprint:
  name: Synthetic Motion Light
  description: Turn a light on with motion.
  domain: automation
  author: Synthetic Author
  source_url: https://example.invalid/synthetic_motion_light.yaml
  homeassistant:
    min_version: 2024.6.0
  input:
    motion_entity:
      name: Motion Sensor
      selector:
        entity:
          domain: binary_sensor
    light_target:
      name: Light
      default: light.synthetic_lamp
triggers:
  - trigger: state
    entity_id: !input motion_entity
    to: "on"
actions:
  - action: light.turn_on
    target: !input light_target
"""

SECRETS = f"""\
blueprint:
  name: Synthetic Secrets
  description: "uses {KNOWN_SECRET} and {CREDENTIAL_URL}"
  domain: automation
  input:
    service_choice:
      name: Choice
      default: !secret synthetic_api_key
    plain_choice:
      name: Plain
      description: "{KNOWN_SECRET}"
      default: "{KNOWN_SECRET}"
    env_choice:
      default: !env_var SYNTHETIC_ENV
    include_choice:
      default: !include synthetic_included.yaml
actions:
  - action: notify.synthetic
    data:
      message: !secret synthetic_message
      target_ref: !input service_choice
"""


def _bomb(levels: int = 9) -> str:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for level in range(1, levels):
        refs = ", ".join([f"*a{level - 1}"] * 10)
        lines.append(f"a{level}: &a{level} [{refs}]")
    return "blueprint:\n  name: Synthetic Bomb\n  domain: automation\n" + "\n".join(lines) + "\n"


class BlueprintCase(unittest.IsolatedAsyncioTestCase):
    async def read(self, text: str | None, path: str = "synthetic/motion.yaml", domain: str = "automation",
                   *, secret: str = KNOWN_SECRET):
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as root:
            # HAMCP-686: the confined reader's mount root holds configuration.yaml.
            Path(root, "configuration.yaml").write_text("homeassistant:\n", encoding="utf-8")
            if text is not None:
                target = Path(root, "blueprints", domain, path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            with (
                patch.object(compatibility, "BLUEPRINT_SOURCE_BASES", ((root, "mount_synthetic"),)),
                patch.object(compatibility, "ACCESS_SECRET", secret),
                patch.object(compatibility, "rest", new_callable=AsyncMock) as rest,
                patch.object(compatibility, "ws_command", new_callable=AsyncMock) as ws,
            ):
                rendered = await compatibility.get_blueprint(path, domain)
        rest.assert_not_awaited()
        ws.assert_not_awaited()
        return rendered

    def reply(self, text: str, domain: str = "automation"):
        """``_blueprint_reply`` on the text the confined reader hands it (HAMCP-686)."""
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as root:
            Path(root, "configuration.yaml").write_text("homeassistant:\n", encoding="utf-8")
            target = Path(root, "blueprints", domain, "p.yaml")
            target.parent.mkdir(parents=True)
            target.write_text(text, encoding="utf-8")
            source = config_files.read_blueprint_source(
                domain=domain, path="p.yaml", bases=((root, "mount_synthetic"),),
                known_secrets=(compatibility.ACCESS_SECRET, compatibility.HA_TOKEN))
        self.assertEqual(source.outcome, "read")
        return compatibility._blueprint_reply(source.relative_path, domain, source.text)

    async def payload(self, text: str, **kwargs) -> dict:
        payload = json.loads(await self.read(text, **kwargs))
        self.assertTrue(payload["success"], payload)
        return payload


class SuccessEnvelopeTests(BlueprintCase):
    async def test_data_stays_the_raw_source_byte_identical(self):
        payload = await self.payload(PLAIN)
        self.assertEqual(payload["data"], PLAIN)

    async def test_metadata_serves_the_parsed_fields(self):
        meta = (await self.payload(PLAIN))["metadata"]
        self.assertEqual(meta["path"], "synthetic/motion.yaml")
        self.assertEqual(meta["domain"], "automation")
        self.assertEqual(meta["name"], "Synthetic Motion Light")
        self.assertEqual(meta["blueprint_metadata"], {
            "name": "Synthetic Motion Light",
            "description": "Turn a light on with motion.",
            "source_url": "https://example.invalid/synthetic_motion_light.yaml",
            "author": "Synthetic Author",
            "domain": "automation",
            "homeassistant": {"min_version": "2024.6.0"},
        })
        self.assertEqual(set(meta["inputs"]), {"motion_entity", "light_target"})
        self.assertEqual(meta["inputs"]["light_target"]["default"], "light.synthetic_lamp")
        self.assertEqual(meta["config"]["blueprint"]["name"], "Synthetic Motion Light")

    async def test_missing_blueprint_keys_are_none(self):
        meta = (await self.payload("blueprint:\n  name: Bare\n"))["metadata"]
        self.assertEqual(meta["blueprint_metadata"],
                         {key: ("Bare" if key == "name" else None) for key in BLUEPRINT_KEYS})
        self.assertEqual(meta["inputs"], {})

    async def test_input_tag_maps_to_a_named_marker(self):
        config = (await self.payload(PLAIN))["metadata"]["config"]
        self.assertEqual(config["triggers"][0]["entity_id"], {"__input__": "motion_entity"})
        self.assertEqual(config["actions"][0]["target"], {"__input__": "light_target"})

    async def test_used_by_points_to_list_blueprints(self):
        payload = await self.payload(PLAIN)
        self.assertIn(compatibility.BLUEPRINT_USED_BY_WARNING, payload["warnings"])
        self.assertIn("used_by", compatibility.BLUEPRINT_USED_BY_WARNING)
        self.assertIn("include_used_by=true", compatibility.BLUEPRINT_USED_BY_WARNING)
        self.assertNotIn("used_by", payload["metadata"])

    async def test_no_warning_calls_data_unsanitized(self):
        payload = await self.payload(PLAIN)
        self.assertFalse(hasattr(compatibility, "BLUEPRINT_RAW_DATA_WARNING"))
        self.assertEqual(payload["warnings"], [compatibility.BLUEPRINT_USED_BY_WARNING])
        self.assertNotIn("unsanitized", json.dumps(payload))

    async def test_script_domain_reads_the_script_directory(self):
        meta = (await self.payload("blueprint:\n  name: S\n  domain: script\n",
                                   path="s.yaml", domain="script"))["metadata"]
        self.assertEqual((meta["domain"], meta["path"], meta["name"]), ("script", "s.yaml", "S"))


class SecretTests(BlueprintCase):
    async def test_secret_and_other_tags_are_none_never_resolved(self):
        meta = (await self.payload(SECRETS))["metadata"]
        inputs = meta["inputs"]
        self.assertIsNone(inputs["service_choice"]["default"])
        self.assertIsNone(inputs["env_choice"]["default"])
        self.assertIsNone(inputs["include_choice"]["default"])
        self.assertIsNone(meta["config"]["actions"][0]["data"]["message"])
        self.assertEqual(meta["config"]["actions"][0]["data"]["target_ref"], {"__input__": "service_choice"})

    async def test_unsafe_python_tag_is_none_never_constructed(self):
        with patch("os.system") as system:
            meta = (await self.payload("blueprint:\n  name: P\nunsafe: !!python/object/apply:os.system [echo]\n"))["metadata"]
        self.assertIsNone(meta["config"]["unsafe"])
        system.assert_not_called()

    async def test_dates_and_binary_become_plain_values(self):
        meta = (await self.payload("blueprint:\n  name: D\nwhen: 2024-06-01\nblob: !!binary aGk=\n1: numeric key\n"))["metadata"]
        self.assertEqual(meta["config"]["when"], "2024-06-01")
        self.assertIsNone(meta["config"]["blob"])
        self.assertEqual(meta["config"]["1"], "numeric key")

    async def test_no_new_field_echoes_a_secret_name_known_secret_or_credential(self):
        payload = await self.payload(SECRETS)
        meta = payload["metadata"]
        rendered = json.dumps(meta)
        for planted in (KNOWN_SECRET, "synthetic-pass", "synthetic_api_key", "synthetic_message",
                        "SYNTHETIC_ENV", "synthetic_included"):
            self.assertNotIn(planted, rendered, planted)
        self.assertNotEqual(meta["inputs"]["plain_choice"]["default"], KNOWN_SECRET)
        self.assertNotEqual(meta["inputs"]["plain_choice"]["description"], KNOWN_SECRET)
        self.assertEqual(meta["inputs"]["plain_choice"]["name"], "Plain")

    async def test_known_secret_and_url_credential_are_absent_from_the_whole_reply(self):
        rendered = await self.read(SECRETS)
        payload = json.loads(rendered)
        self.assertTrue(payload["success"])
        for planted in (KNOWN_SECRET, "synthetic-pass", CREDENTIAL_URL):
            self.assertNotIn(planted, rendered, planted)
        data = payload["data"]
        self.assertNotEqual(data, SECRETS)
        self.assertIn("https://[REDACTED:url_credentials]@example.invalid/hook", data)
        # Every line without a planted value is returned unchanged, including
        # the tag lines: a ``!secret`` name is a reference, not a credential.
        kept = [line for line in SECRETS.splitlines()
                if KNOWN_SECRET not in line and CREDENTIAL_URL not in line]
        self.assertIn("      default: !secret synthetic_api_key", kept)
        self.assertEqual([line for line in data.splitlines() if line in kept], kept)
        self.assertEqual(len(data.splitlines()), len(SECRETS.splitlines()))

    async def test_data_sanitization_failure_fails_closed(self):
        # HAMCP-686: the text pass is the confined reader's.
        real = config_files.sanitize_untrusted_data

        def fail_on_text(value, **kwargs):
            result = real(value, **kwargs)
            if isinstance(value, str):
                return type(result)(value=None, redacted_field_count=1,
                                    redaction_categories=("sanitization_failure",),
                                    failed_closed=True, marker_collision_count=0)
            return result

        with patch.object(config_files, "sanitize_untrusted_data", side_effect=fail_on_text):
            rendered = await self.read(SECRETS)
        payload = json.loads(rendered)
        self.assertIsNone(payload["data"])
        self.assertNotIn(KNOWN_SECRET, rendered)
        self.assertIn("One or more unsafe fields were replaced because sanitization failed.",
                      payload["warnings"])
        self.assertIn(compatibility.BLUEPRINT_UNSANITIZED_WARNING, payload["warnings"])
        self.assertNotIn("config", payload["metadata"])

    async def test_field_sanitization_failure_is_warned(self):
        # One parsed field whose scan fails is replaced; the clean text in
        # ``data`` is unaffected, and the reply still says a field was replaced.
        planted = "hamcp592-synthetic-unscannable-field"
        text = f"blueprint:\n  name: Synthetic\n  description: {planted}\n"
        scan = sanitization._Sanitizer._sanitize_string

        def fail_on_planted(sanitizer, value):
            if value == planted:
                raise RuntimeError("synthetic scan failure")
            return scan(sanitizer, value)

        with patch.object(sanitization._Sanitizer, "_sanitize_string", fail_on_planted):
            payload = await self.payload(text)
        self.assertEqual(payload["data"], text)
        self.assertEqual(payload["metadata"]["blueprint_metadata"]["description"],
                         sanitization.SANITIZATION_FAILURE_MARKER)
        self.assertNotIn(planted, json.dumps(payload["metadata"]))
        self.assertIn("One or more unsafe fields were replaced because sanitization failed.",
                      payload["warnings"])

    # YAML reads an unquoted secret made of digits as a number, and the
    # sanitizer passes numbers unread; each spelling below must still leave
    # the whole reply without the secret.
    NUMERIC_SECRETS = (
        ("int", "482910376655", "482910376655"),
        ("underscore", "482910376655", "4829_1037_6655"),
        ("hex", "305419896", "0x12345678"),
        ("float", "15.5", "15.5"),
        ("substring", "910376", "482910376655"),
    )

    async def test_numeric_known_secret_is_absent_from_the_whole_reply(self):
        for label, secret, spelling in self.NUMERIC_SECRETS:
            with self.subTest(label):
                text = ("blueprint:\n  name: Synthetic Numeric\n"
                        f"  description: {spelling}\n  domain: automation\n"
                        f"  input:\n    code:\n      default: {spelling}\n")
                rendered = await self.read(text, secret=secret)
                payload = json.loads(rendered)
                self.assertTrue(payload["success"], payload)
                # The reply carries a random id: a short numeric secret can sit
                # inside it by chance (HAMCP-661), so search the rest.
                self.assertNotIn(secret, masked(rendered))
                meta = payload["metadata"]
                for value in (meta["blueprint_metadata"]["description"],
                              meta["config"]["blueprint"]["description"],
                              meta["inputs"]["code"]["default"],
                              meta["config"]["blueprint"]["input"]["code"]["default"]):
                    self.assertIsInstance(value, str)
                    self.assertIn("[REDACTED:", value)

    async def test_numeric_secret_spelled_differently_stays_in_data_as_file_text(self):
        # The file text holds the spelling, not the secret's digits, so data
        # keeps it as at base; the parsed fields do not.
        text = "blueprint:\n  name: H\n  description: 0x12345678\n"
        payload = await self.payload(text, secret="305419896")
        self.assertEqual(payload["data"], text)
        self.assertEqual(payload["metadata"]["blueprint_metadata"]["description"], "[REDACTED:token]")

    async def test_quoted_numeric_secret_stays_redacted(self):
        secret = "482910376655"
        text = f'blueprint:\n  name: Q\n  description: "{secret}"\n'
        rendered = await self.read(text, secret=secret)
        self.assertNotIn(secret, masked(rendered))
        self.assertEqual(json.loads(rendered)["metadata"]["blueprint_metadata"]["description"],
                         "[REDACTED:token]")

    async def test_ordinary_numbers_and_booleans_keep_their_types(self):
        text = ("blueprint:\n  name: Plain\n  input:\n    count:\n      default: 15\n"
                "    ratio:\n      default: 0.5\n    enabled:\n      default: true\n"
                "    disabled:\n      default: false\n    big:\n      default: 482910376655\n"
                "flag: yes\n7: seven\nmixed: [1, 2.5, true, word]\n")
        meta = (await self.payload(text))["metadata"]
        inputs = meta["inputs"]
        self.assertEqual(inputs["count"]["default"], 15)
        self.assertIsInstance(inputs["count"]["default"], int)
        self.assertEqual(inputs["ratio"]["default"], 0.5)
        self.assertIs(inputs["enabled"]["default"], True)
        self.assertIs(inputs["disabled"]["default"], False)
        self.assertEqual(inputs["big"]["default"], 482910376655)
        self.assertIs(meta["config"]["flag"], True)
        self.assertEqual(meta["config"]["7"], "seven")
        self.assertEqual(meta["config"]["mixed"], [1, 2.5, True, "word"])
        self.assertIs(meta["config"]["mixed"][2], True)

    async def test_boolean_literal_known_secret_is_redacted(self):
        # A known secret equal to a boolean's JSON literal is still scanned.
        meta = (await self.payload("blueprint:\n  name: B\nflag: true\n", secret="true"))["metadata"]
        self.assertEqual(meta["config"]["flag"], "[REDACTED:token]")

    async def test_numeric_value_under_a_password_key_is_a_marker(self):
        for secret in ("482910376655", KNOWN_SECRET):
            with self.subTest(secret=secret):
                rendered = await self.read("blueprint:\n  name: P\npassword: 482910376655\n",
                                           secret=secret)
                payload = json.loads(rendered)
                self.assertTrue(payload["success"], payload)
                self.assertTrue(payload["metadata"]["config"]["password"].startswith("[REDACTED:"))

    def test_keys_merged_by_the_scan_keep_the_scanned_values(self):
        # Two keys holding different known secrets read as one key once the
        # text pass redacts both (HAMCP-686: the pass runs before the parse).
        # The later value is kept, as YAML keeps a repeated key's later value,
        # and no value is paired with another key's number.
        other = "hamcp592-synthetic-other-secret-0b61de44"
        text = f"blueprint:\n  name: K\nmerged:\n  a{KNOWN_SECRET}: 1\n  a{other}: 3\n  c: 3\n"
        with (patch.object(compatibility, "ACCESS_SECRET", KNOWN_SECRET),
              patch.object(compatibility, "HA_TOKEN", other)):
            data, fields, warnings = self.reply(text)
        self.assertEqual(fields["config"]["merged"], {"a[REDACTED:token]": 3, "c": 3})
        self.assertNotIn(KNOWN_SECRET, json.dumps([data, fields, warnings]))
        self.assertNotIn(other, json.dumps([data, fields, warnings]))

    def test_truncation_marker_is_appended_after_the_pass(self):
        prefix = "blueprint:\n  name: Long\n  description: "
        text = prefix + KNOWN_SECRET + " " + "y" * compatibility.MAX_CHARS
        with patch.object(compatibility, "ACCESS_SECRET", KNOWN_SECRET):
            data, _meta, warnings = self.reply(text)
        marker = compatibility.BLUEPRINT_TRUNCATION_MARKER
        self.assertEqual(marker, "\n... [truncated]")
        self.assertTrue(data.endswith(marker))
        self.assertNotIn(KNOWN_SECRET, data)
        self.assertNotIn("marker_collision", data)
        body = data[:-len(marker)]
        self.assertEqual(len(body), compatibility.MAX_CHARS)
        self.assertTrue(body.startswith(prefix + "[REDACTED:"), body[:80])
        self.assertEqual(body.count("[REDACTED:"), 1)
        self.assertEqual(set(body[body.index("] ") + 2:]), {"y"})
        self.assertIn(compatibility.BLUEPRINT_TRUNCATED_WARNING, warnings)

    def test_clean_truncated_text_keeps_its_bytes_and_marker(self):
        text = "blueprint:\n  name: Long\n  description: " + "y" * compatibility.MAX_CHARS
        data, _meta, _warnings = self.reply(text)
        self.assertEqual(data, text[:compatibility.MAX_CHARS] + "\n... [truncated]")

    def test_secret_across_the_cut_is_redacted_before_the_cut(self):
        # The whole file is sanitized, then cut. Cut first, the part of each
        # value inside MAX_CHARS is too short to match (a known secret, a URL
        # credential before its "@", a JWT before its signature) and would
        # be served. A bearer value matches from its first character either
        # way. The cut may end inside a redaction marker.
        prefix = "blueprint:\n  name: Long\n  description: "
        cases = (
            (KNOWN_SECRET, 20, KNOWN_SECRET[:20]),
            (CREDENTIAL_URL, len("https://synthetic-user:synthetic-pa"), "synthetic-pa"),
            ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzeW50aGV0aWMifQ.c3ludGhldGljc2ln",
             len("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzeW50"), "eyJzdWIiOiJzeW50"),
            ("Bearer Q7xK2mP9vR4tL8wZ3nB6cF1hJ5dG0sYa", len("Bearer Q7xK"), "Q7xK"),
        )
        marker = compatibility.BLUEPRINT_TRUNCATION_MARKER
        for value, inside, planted in cases:
            head = prefix + "y" * (compatibility.MAX_CHARS - len(prefix) - inside - 1) + " "
            text = head + value + " " + "z" * 50 + "\n"
            self.assertEqual(text[:compatibility.MAX_CHARS], head + value[:inside])
            with self.subTest(planted=planted), patch.object(compatibility, "ACCESS_SECRET", KNOWN_SECRET):
                data, _meta, _warnings = self.reply(text)
                self.assertNotIn(planted, data)
                self.assertTrue(data.endswith(marker))
                self.assertEqual(len(data), compatibility.MAX_CHARS + len(marker))
                self.assertTrue(data.startswith(head[:-1]))

    def test_cut_inside_a_redaction_marker_shows_its_start(self):
        prefix = "blueprint:\n  name: Long\n  description: "
        head = prefix + "y" * (compatibility.MAX_CHARS - len(prefix) - 4)
        text = head + KNOWN_SECRET + " " + "z" * 50 + "\n"
        with patch.object(compatibility, "ACCESS_SECRET", KNOWN_SECRET):
            data, _meta, _warnings = self.reply(text)
        self.assertEqual(data, head + "[RED" + compatibility.BLUEPRINT_TRUNCATION_MARKER)

    async def handed(self, text: str) -> str:
        """The ``data`` value get_blueprint hands to the dispatcher's bound."""
        handed = []
        real = compatibility.run_structured

        async def spy(name, summary, fetch, **kwargs):
            handed.append(fetch())
            return await real(name, summary, fetch, **kwargs)

        with patch.object(compatibility, "run_structured", spy):
            await self.read(text)
        self.assertEqual(len(handed), 1)
        return handed[0]

    async def test_clean_file_just_under_the_cap_is_byte_identical(self):
        # No hidden cap: the data pass keeps every byte up to MAX_CHARS.
        prefix = "blueprint:\n  name: Long\n  description: "
        text = prefix + "y" * (compatibility.MAX_CHARS - len(prefix) - 2) + "\n"
        self.assertEqual(len(text), compatibility.MAX_CHARS - 1)
        self.assertEqual(await self.handed(text), text)

    async def test_outer_bound_keeps_data_whole_or_reports_it_omitted(self):
        # The public reply's own bound (unchanged) still decides whether data
        # fits; the new fields and warnings cost a few hundred characters of
        # that room, so a file this size is partial now where it was served
        # whole at 87ce9712. Data is never cut, only reported omitted.
        prefix = "blueprint:\n  name: Long\n  description: "
        for size, served in ((58_000, True), (58_700, False)):
            text = prefix + "y" * (size - len(prefix) - 1) + "\n"
            with self.subTest(size=size):
                payload = await self.payload(text)
                coverage = payload["metadata"]["source_coverage"][0]["completeness"]
                if served:
                    self.assertEqual(payload["data"], text)
                    self.assertEqual(coverage, "complete")
                else:
                    self.assertNotIn("data", payload)
                    self.assertIn("/data", payload["response_completeness"]["omitted_paths"])
                    self.assertEqual(coverage, "partial")

    async def test_clean_truncated_file_ends_with_the_marker_through_get_blueprint(self):
        # The outer bound omits /data from the public reply of an over-cap
        # file (test_oversize_source_is_reported_partial_as_before), so this
        # reads the value get_blueprint hands to the dispatcher.
        text = "blueprint:\n  name: Long\n  description: " + "y" * compatibility.MAX_CHARS + "\n"
        self.assertEqual(await self.handed(text), text[:compatibility.MAX_CHARS] + "\n... [truncated]")

    async def test_clean_file_holding_the_marker_text_is_replaced_whole(self):
        # The sanitizer refuses text that already holds one of its markers.
        # At a line start "..." also ends the YAML document, so the parse
        # fails and only path, domain and the warnings remain beside it.
        text = PLAIN + "\n... [truncated]\n"
        payload = await self.payload(text)
        self.assertEqual(payload["data"], "[REDACTED:redaction_marker_collision]")
        self.assertIn(compatibility.BLUEPRINT_PARSE_WARNING, payload["warnings"])
        self.assertEqual(payload["metadata"]["path"], "synthetic/motion.yaml")

    async def test_every_new_field_is_sanitized(self):
        calls = []
        real = compatibility.sanitize_untrusted_data

        def spy(value, **kwargs):
            calls.append((value, kwargs))
            return real(value, **kwargs)

        with (patch.object(compatibility, "sanitize_untrusted_data", side_effect=spy),
              patch.object(config_files, "sanitize_untrusted_data", side_effect=spy)):
            await self.payload(SECRETS)
        fields = [value for value, kwargs in calls if isinstance(value, dict) and "inputs" in value]
        self.assertEqual(len(fields), 1)
        self.assertEqual(set(fields[0]), {"path", "domain", "name", "blueprint_metadata", "inputs", "config"})
        kwargs = [kwargs for value, kwargs in calls if value is fields[0]][0]
        self.assertEqual(kwargs["known_secrets"], (KNOWN_SECRET, compatibility.HA_TOKEN))
        self.assertEqual(kwargs["max_string"], 2_048)
        # Q-N 1: the source text is the first call, the confined reader's, with
        # the same secrets (an empty one dropped) and no string bound.
        texts = [(value, kwargs) for value, kwargs in calls if isinstance(value, str)]
        self.assertEqual([value for value, _ in texts], [SECRETS])
        self.assertIs(calls[0][0], texts[0][0])
        self.assertEqual(texts[0][1]["known_secrets"],
                         tuple(s for s in (KNOWN_SECRET, compatibility.HA_TOKEN) if s))
        self.assertIsNone(texts[0][1].get("max_string"))


class BoundTests(BlueprintCase):
    async def test_alias_bomb_is_refused_before_expansion(self):
        text = _bomb()
        self.assertLess(len(text), compatibility.MAX_CHARS)
        payload = await self.payload(text)
        self.assertEqual(payload["data"], text)
        self.assertIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, payload["warnings"])
        self.assertNotIn("config", payload["metadata"])
        self.assertNotIn("inputs", payload["metadata"])
        self.assertLess(len(json.dumps(payload)), 2 * len(text) + 20_000)

    async def test_bounded_aliases_still_parse(self):
        text = "blueprint:\n  name: A\n  input:\n    x: &x {name: X}\n    y: *x\n"
        meta = (await self.payload(text))["metadata"]
        self.assertEqual(meta["inputs"], {"x": {"name": "X"}, "y": {"name": "X"}})

    async def test_node_bound_is_exact(self):
        bound = compatibility.MAX_BLUEPRINT_NODES
        # A mapping plus its key/value pairs: one root node, two per entry.
        entries = (bound - 1) // 2
        under = "".join(f"k{i}: v\n" for i in range(entries))
        over = under + f"k{entries}: v\n"
        self.assertNotIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, (await self.payload(under))["warnings"])
        self.assertIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, (await self.payload(over))["warnings"])

    async def test_depth_bound_is_exact(self):
        bound = compatibility.MAX_BLUEPRINT_DEPTH
        # The root mapping is level 0; the innermost of n nested lists is level n.
        within = "a: " + "[" * bound + "]" * bound + "\n"
        over = "a: " + "[" * (bound + 1) + "]" * (bound + 1) + "\n"
        self.assertNotIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, (await self.payload(within))["warnings"])
        self.assertIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, (await self.payload(over))["warnings"])

    async def test_alias_chain_past_the_depth_bound_is_refused(self):
        # Each anchor nests 60 levels and ends in an alias to the previous
        # one; every anchor alone fits the depth bound, the expanded chain
        # does not. A shared node an alias reaches deeper than its first
        # visit is held to the bound there too.
        def nest(leaf: str) -> str:
            return "[" * 60 + leaf + "]" * 60

        for anchors in (2, 8, 16):
            lines = ["blueprint:", "  name: Chain", "anchors:", f"  a0: &a0 {nest('x')}"]
            lines += [f"  a{i}: &a{i} {nest(f'*a{i - 1}')}" for i in range(1, anchors)]
            text = "\n".join(lines) + "\n"
            with self.subTest(anchors=anchors):
                payload = await self.payload(text)
                self.assertEqual(payload["data"], text)
                self.assertIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, payload["warnings"])
                self.assertNotIn("config", payload["metadata"])
        # The same shape within the bound still parses.
        text = "a0: &a0 " + "[" * 30 + "x" + "]" * 30 + "\nb: " + "[" * 30 + "*a0" + "]" * 30 + "\n"
        meta = (await self.payload(text))["metadata"]
        self.assertIn("config", meta)

    async def test_shared_node_depth_bound_is_exact(self):
        # ``a`` anchors n nested lists at level 1, so its innermost list is n
        # levels below the root. The alias under m nested lists sits at level
        # m + 1 and reaches n - 1 levels further: its innermost list is at
        # level m + n, which must not pass the bound.
        bound = compatibility.MAX_BLUEPRINT_DEPTH
        n = 30

        def shape(m: int) -> str:
            return f"a: &a {'[' * n}{']' * n}\nb: {'[' * m}*a{']' * m}\n"

        within, over = shape(bound - n), shape(bound - n + 1)
        self.assertIn("config", (await self.payload(within))["metadata"])
        payload = await self.payload(over)
        self.assertIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, payload["warnings"])
        self.assertNotIn("config", payload["metadata"])

    async def test_recursive_alias_is_refused(self):
        for text in ("a: &a [*a]\n", "blueprint:\n  name: R\n  input: &i {x: *i}\n"):
            with self.subTest(text=text):
                payload = await self.payload(text)
                self.assertEqual(payload["data"], text)
                self.assertIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, payload["warnings"])
                self.assertNotIn("config", payload["metadata"])

    async def test_large_fields_leave_before_data(self):
        # A source that fits the reply alone still comes back whole; the parsed
        # copy that would double it is omitted and named.
        rows = "".join(f"  - action: light.turn_on\n    target: {{entity_id: light.synthetic_{i:05d}}}\n"
                       for i in range(500))
        text = "blueprint:\n  name: Big\n  domain: automation\nactions:\n" + rows
        self.assertLess(len(text) + 6_000, compatibility.SETTINGS.response_size_limit)
        self.assertGreater(2 * len(text), compatibility.SETTINGS.response_size_limit)
        payload = await self.payload(text)
        self.assertEqual(payload["data"], text)
        self.assertNotIn("response_completeness", payload)
        self.assertNotIn("config", payload["metadata"])
        self.assertEqual(payload["metadata"]["name"], "Big")
        self.assertIn(compatibility.BLUEPRINT_FIELDS_LIMIT_WARNING + "config", payload["warnings"])
        self.assertEqual(payload["metadata"]["source_coverage"][0]["completeness"], "complete")

    async def test_oversize_source_is_reported_partial_as_before(self):
        text = "blueprint:\n  name: Long\n  description: " + "y" * compatibility.MAX_CHARS + "\n"
        payload = json.loads(await self.read(text))
        self.assertTrue(payload["success"])
        self.assertIn("/data", payload["response_completeness"]["omitted_paths"])
        self.assertEqual(payload["metadata"]["source_coverage"][0]["completeness"], "partial")
        self.assertIn(compatibility.BLUEPRINT_TRUNCATED_WARNING, payload["warnings"])

    async def test_truncated_source_is_not_parsed(self):
        text = "blueprint:\n  name: Long\n  description: " + "y" * compatibility.MAX_CHARS + "\n"
        with patch.object(compatibility, "_parse_blueprint") as parse:
            payload = await self.payload(text)
        parse.assert_not_called()
        self.assertIn(compatibility.BLUEPRINT_TRUNCATED_WARNING, payload["warnings"])
        self.assertNotIn("config", payload["metadata"])
        self.assertNotIn("inputs", payload["metadata"])
        self.assertEqual(payload["metadata"]["path"], "synthetic/motion.yaml")

    async def test_parse_failure_is_a_named_warning(self):
        for text in ("blueprint: [unclosed\n", "- just\n- a list\n", "plain scalar\n", "a: 1\n---\nb: 2\n", "",
                     "blueprint:\n  name: Control \x01 character\n"):
            with self.subTest(text=text):
                payload = await self.payload(text)
                self.assertEqual(payload["data"], text)
                self.assertIn(compatibility.BLUEPRINT_PARSE_WARNING, payload["warnings"])
                self.assertNotIn("config", payload["metadata"])
                self.assertNotIn("inputs", payload["metadata"])
                self.assertIsNone(payload["metadata"]["name"])


    async def test_non_mapping_root_is_refused_before_the_bounds_walk_and_construction(self):
        # A recursive sequence root would also fail the bounds walk; it is
        # refused as not a mapping first, and nothing is constructed.
        for text in ("&a [*a]\n", "- just\n- a list\n", "plain scalar\n"):
            with self.subTest(text=text), \
                    patch.object(compatibility._BlueprintLoader, "construct_document") as construct:
                payload = await self.payload(text)
            construct.assert_not_called()
            self.assertEqual(payload["data"], text)
            self.assertIn(compatibility.BLUEPRINT_PARSE_WARNING, payload["warnings"])
            self.assertNotIn(compatibility.BLUEPRINT_STRUCTURE_WARNING, payload["warnings"])


class RefusalTests(BlueprintCase):
    """Refusals stay byte-identical plain strings and never parse."""

    async def test_refusal_strings_are_unchanged(self):
        cases = {
            ("x.yaml", "light"): "Refused: domain must be 'automation' or 'script'.",
            ("../escape.yaml", "automation"): "Refused: path escapes the blueprints directory.",
            ("x.txt", "automation"): "Refused: only .yaml/.yml blueprint files are readable.",
        }
        for (path, domain), expected in cases.items():
            with self.subTest(path=path), patch.object(compatibility, "_parse_blueprint") as parse:
                payload = json.loads(await self.read(None, path=path, domain=domain))
                self.assertEqual(payload["data"], expected)
                self.assertNotIn("blueprint_metadata", payload["metadata"])
                parse.assert_not_called()

    async def test_not_found_and_not_mounted_are_unchanged(self):
        payload = json.loads(await self.read(None, path="missing.yaml"))
        self.assertEqual(payload["data"],
                         "Not found: missing.yaml (use list_blueprints to see installed paths).")
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as root, patch.object(
                compatibility, "BLUEPRINT_SOURCE_BASES", ((str(Path(root, "absent")), "mount_synthetic"),)):
            payload = json.loads(await compatibility.get_blueprint("x.yaml"))
        self.assertEqual(payload["data"], (
            "Blueprint directory not mounted. Ensure the add-on config.yaml "
            "includes map: [homeassistant_config:ro] and the add-on was rebuilt."))


if __name__ == "__main__":
    unittest.main()
