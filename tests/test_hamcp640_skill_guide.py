"""HAMCP-640 D28 (release 2.16.0): the shipped skill library and ``ha_get_skill_guide``.

The best-practices skill ships inside Engineering as a verbatim, digest-pinned
copy of the upstream skill. Each guard has a test:

- every shipped byte is verified (file, manifest, licence) and a changed byte,
  a missing or extra or swapped file fails closed, whole library or nothing;
- the files match the upstream git blob ids recorded in the manifest (offline);
- nothing outside the shipped files is readable: traversal, absolute paths,
  URIs, NUL, case variants and the library's own bookkeeping files all refuse,
  open nothing and are never reflected;
- the three tiers, the closed failure codes, the audit record, the route, the
  response bound and the registration;
- the packaging directory holds exactly the manifest's files.

No test reads the network.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import skill_library  # noqa: E402
from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import skill_guide  # noqa: E402
from ha_mcp_engineering.tools.registry import ENGINEERING_STATIC_TOOL_NAMES, get_registered_server  # noqa: E402

SKILL = skill_library.SKILL_NAME
LIBRARY_DIR = Path(skill_library.__file__).parent
UPSTREAM_EXAMPLES = "references/examples.yaml"
UPSTREAM_EXAMPLES_SHA256 = "06dff5e876681f0ef3214cf0f8d26e9253f4eac4fbb02852b8a8aa4207481da2"
UPSTREAM_EXAMPLES_BLOB = "9856eb6785c99a3e95403db7830592c2442784b7"


def call(arguments, *, patches=()):
    """Run the tool; return (decoded reply, paths opened during the call)."""

    opened: list[str] = []
    real_open = os.open

    def tracking(path_, *args, **kwargs):
        opened.append(os.fsdecode(path_))
        return real_open(path_, *args, **kwargs)

    _telemetry, token = begin_request()
    try:
        with mock.patch.object(os, "open", tracking):
            if patches:
                from contextlib import ExitStack

                with ExitStack() as stack:
                    for patch in patches:
                        stack.enter_context(patch)
                    reply = asyncio.run(skill_guide.ha_get_skill_guide(arguments))
            else:
                reply = asyncio.run(skill_guide.ha_get_skill_guide(arguments))
    finally:
        end_request(token)
    return json.loads(reply), opened


def copy_library(destination: Path) -> Path:
    target = destination / "skill_library"
    shutil.copytree(LIBRARY_DIR, target, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    return target


def disk_path(path: str, meta: dict) -> str:
    """The on-disk name of a manifest file (the one multi-document example is stored as ``.txt``)."""

    return meta.get("on_disk", path)


def load_copy(root: Path):
    return skill_library.load(root, manifest_sha256=skill_library.MANIFEST_SHA256)


class ShippedLibraryTests(unittest.TestCase):
    def test_the_shipped_library_verifies_and_is_the_pinned_skill(self):
        library = skill_library.shipped()
        [skill] = library.skills
        self.assertEqual(skill.name, SKILL)
        self.assertEqual(len(skill.files), 16)
        self.assertEqual(sum(entry.size for entry in skill.files), 298_240)
        self.assertEqual(skill.files[0].path if skill.file("SKILL.md") else None, skill.files[0].path)
        self.assertIsNotNone(skill.file("SKILL.md"))
        self.assertIn("best practices", skill.description.lower())
        self.assertEqual(skill_library.SOURCE_COMMIT, "166defa51c606b3c77d45a9b29a459d1f993f357")

    def test_the_manifest_digest_is_pinned_in_source(self):
        raw = (LIBRARY_DIR / "MANIFEST.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), skill_library.MANIFEST_SHA256)

    def test_files_match_the_upstream_git_blob_ids_offline(self):
        manifest = json.loads((LIBRARY_DIR / "MANIFEST.json").read_bytes())
        entries = manifest["skills"][SKILL]["files"]
        for path, meta in entries.items():
            data = (LIBRARY_DIR / SKILL / disk_path(path, meta)).read_bytes()
            blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324 - git object id
            with self.subTest(path=path):
                self.assertEqual(blob, meta["git_blob"])
        licence = (LIBRARY_DIR / "LICENSE").read_bytes()
        self.assertEqual(hashlib.sha1(b"blob %d\0" % len(licence) + licence).hexdigest(),  # noqa: S324
                         manifest["license"]["git_blob"])
        self.assertEqual(hashlib.sha256(licence).hexdigest(), skill_library.LICENSE_SHA256)
        self.assertIn("MIT License", licence.decode())

    def test_the_packaged_set_is_exactly_the_manifest(self):
        manifest = json.loads((LIBRARY_DIR / "MANIFEST.json").read_bytes())
        listed = {f"{SKILL}/{disk_path(path, meta)}"
                  for path, meta in manifest["skills"][SKILL]["files"].items()}
        present = {
            path.relative_to(LIBRARY_DIR).as_posix()
            for path in LIBRARY_DIR.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        bookkeeping = {"__init__.py", "LICENSE", "MANIFEST.json", "ATTRIBUTION.md"}
        self.assertEqual(present, listed | bookkeeping)

    def test_the_attribution_names_source_commit_and_licence(self):
        text = (LIBRARY_DIR / "ATTRIBUTION.md").read_text()
        for needle in (skill_library.SOURCE_REPOSITORY, skill_library.SOURCE_COMMIT, "MIT",
                       "no NOTICE", "verbatim"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_the_multi_document_example_is_stored_off_the_yaml_gate_and_served_under_its_upstream_name(self):
        manifest = json.loads((LIBRARY_DIR / "MANIFEST.json").read_bytes())
        meta = manifest["skills"][SKILL]["files"][UPSTREAM_EXAMPLES]
        self.assertEqual(meta["on_disk"], UPSTREAM_EXAMPLES + ".txt")
        self.assertEqual(meta["sha256"], UPSTREAM_EXAMPLES_SHA256)
        self.assertEqual(meta["git_blob"], UPSTREAM_EXAMPLES_BLOB)
        on_disk = (LIBRARY_DIR / SKILL / meta["on_disk"]).read_bytes()
        self.assertEqual(hashlib.sha256(on_disk).hexdigest(), UPSTREAM_EXAMPLES_SHA256)
        self.assertEqual(hashlib.sha1(b"blob %d\0" % len(on_disk) + on_disk).hexdigest(),  # noqa: S324
                         UPSTREAM_EXAMPLES_BLOB)
        self.assertFalse((LIBRARY_DIR / SKILL / UPSTREAM_EXAMPLES).exists(),
                         "stored under the upstream .yaml name, the repository YAML gate fails")
        reply, opened = call({"skill": SKILL, "file": UPSTREAM_EXAMPLES})
        self.assertTrue(reply["success"])
        self.assertEqual(opened, [])
        self.assertEqual(reply["data"]["file"], UPSTREAM_EXAMPLES)
        self.assertEqual(reply["data"]["content"].encode(), on_disk)
        self.assertEqual(reply["data"]["sha256"], UPSTREAM_EXAMPLES_SHA256)
        self.assertEqual(skill_library.load(LIBRARY_DIR).skills[0].file(UPSTREAM_EXAMPLES).sha256,
                         UPSTREAM_EXAMPLES_SHA256)
        self.assertNotIn(UPSTREAM_EXAMPLES + ".txt",
                         [entry["file"] for entry in call({"skill": SKILL})[0]["data"]["files"]])
        reply, _ = call({"skill": SKILL, "file": UPSTREAM_EXAMPLES + ".txt"})
        self.assertFalse(reply["success"])

    def test_every_yaml_file_under_the_library_parses_with_the_repository_yaml_gate(self):
        import yaml

        found = sorted([*LIBRARY_DIR.rglob("*.yaml"), *LIBRARY_DIR.rglob("*.yml")])
        for path in found:  # the gate (scripts/check.ps1) is yaml.safe_load over every *.yaml/*.yml
            with self.subTest(path=path.name):
                yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertFalse(
            [path for path in found if path.name == "examples.yaml"],
            "the multi-document example must keep its on-disk .txt name")

    def test_the_gitattributes_keeps_the_library_byte_exact(self):
        text = (ROOT / ".gitattributes").read_text()
        self.assertIn(
            "hass_mcp_engineering_beta/ha_mcp_engineering/skill_library/** -text -whitespace", text)


class FailClosedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hamcp640sk-")
        self.addCleanup(self.tmp.cleanup)
        self.root = copy_library(Path(self.tmp.name))

    def assertCause(self, cause):
        with self.assertRaises(skill_library.SkillLibraryError) as raised:
            load_copy(self.root)
        self.assertEqual(raised.exception.cause, cause)

    def test_an_untouched_copy_loads(self):
        self.assertEqual(len(load_copy(self.root).skills), 1)

    def test_one_changed_byte_in_any_file_refuses_the_whole_library(self):
        for path in sorted((self.root / SKILL).rglob("*")):
            if not path.is_file():
                continue
            original = path.read_bytes()
            path.write_bytes(original[:-1] + (b"X" if original[-1:] != b"X" else b"Y"))
            try:
                with self.subTest(path=path.name):
                    self.assertCause("file_digest_mismatch")
            finally:
                path.write_bytes(original)

    def test_an_appended_byte_is_a_size_mismatch(self):
        path = self.root / SKILL / "SKILL.md"
        path.write_bytes(path.read_bytes() + b"\n")
        self.assertCause("file_digest_mismatch")

    def test_a_changed_manifest_refuses(self):
        path = self.root / "MANIFEST.json"
        path.write_bytes(path.read_bytes().replace(b"166defa5", b"166defa6", 1))
        self.assertCause("manifest_digest_mismatch")

    def test_a_manifest_with_a_matching_but_unpinned_digest_refuses(self):
        # An edited manifest that is internally consistent is still not the pinned one.
        manifest = json.loads((self.root / "MANIFEST.json").read_bytes())
        manifest["source"]["commit"] = "0" * 40
        (self.root / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        self.assertCause("manifest_digest_mismatch")
        edited = hashlib.sha256((self.root / "MANIFEST.json").read_bytes()).hexdigest()
        with self.assertRaises(skill_library.SkillLibraryError) as raised:
            skill_library.load(self.root, manifest_sha256=edited)
        self.assertEqual(raised.exception.cause, "manifest_source_mismatch")

    def test_a_changed_licence_refuses(self):
        path = self.root / "LICENSE"
        path.write_bytes(path.read_bytes().replace(b"Permission", b"Permissions", 1))
        self.assertCause("license_digest_mismatch")

    def test_a_missing_file_refuses(self):
        (self.root / SKILL / "references" / "scenes.md").unlink()
        self.assertCause("file_unreadable")

    def test_the_renamed_example_missing_or_changed_refuses(self):
        path = self.root / SKILL / "references" / "examples.yaml.txt"
        original = path.read_bytes()
        path.unlink()
        self.assertCause("file_unreadable")
        (self.root / SKILL / "references" / "examples.yaml").write_bytes(original)  # the upstream name is not read
        self.assertCause("file_unreadable")
        path.write_bytes(original[:-1] + (b"X" if original[-1:] != b"X" else b"Y"))
        self.assertCause("file_digest_mismatch")
        path.write_bytes(original)
        self.assertEqual(len(load_copy(self.root).skills), 1)

    def test_a_manifest_naming_another_on_disk_file_refuses(self):
        for other in ("references/scenes.md", "references/examples.yaml", "../LICENSE",
                      "references/examples.yaml.txt.txt", "references/examples.yml.txt"):
            manifest = json.loads((LIBRARY_DIR / "MANIFEST.json").read_bytes())
            manifest["skills"][SKILL]["files"][UPSTREAM_EXAMPLES]["on_disk"] = other
            (self.root / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
            digest = hashlib.sha256((self.root / "MANIFEST.json").read_bytes()).hexdigest()
            with self.subTest(on_disk=other), self.assertRaises(skill_library.SkillLibraryError) as raised:
                skill_library.load(self.root, manifest_sha256=digest)
            # the upstream name itself is a plain path (and the file is absent); any other name is invalid
            self.assertEqual(raised.exception.cause,
                             "file_unreadable" if other == UPSTREAM_EXAMPLES else "manifest_invalid")

    def test_a_missing_manifest_or_licence_refuses(self):
        (self.root / "LICENSE").unlink()
        self.assertCause("license_unreadable")
        (self.root / "MANIFEST.json").unlink()
        self.assertCause("manifest_unreadable")

    def test_a_symlink_in_place_of_a_shipped_file_refuses(self):
        target = self.root / SKILL / "references" / "scenes.md"
        content = target.read_bytes()
        target.unlink()
        elsewhere = Path(self.tmp.name) / "elsewhere.md"
        elsewhere.write_bytes(content)  # same bytes: only the link itself is the fault
        target.symlink_to(elsewhere)
        self.assertCause("file_unreadable")

    def test_a_directory_in_place_of_a_shipped_file_refuses(self):
        target = self.root / SKILL / "references" / "scenes.md"
        target.unlink()
        target.mkdir()
        self.assertCause("file_unreadable")

    def test_an_extra_file_is_never_read_or_listed(self):
        (self.root / SKILL / "references" / "extra.md").write_text("EXTRA-TEXT")
        library = load_copy(self.root)
        self.assertEqual(len(library.skill(SKILL).files), 16)
        self.assertIsNone(library.skill(SKILL).file("references/extra.md"))

    def test_an_oversize_file_is_refused_before_it_is_decoded(self):
        path = self.root / SKILL / "SKILL.md"
        path.write_bytes(b"x" * (skill_library.MAX_FILE_BYTES + 1))
        self.assertCause("file_unreadable")

    def test_a_manifest_naming_an_unsafe_path_refuses(self):
        for bad in ("../LICENSE", "/etc/passwd", "references/../SKILL.md", "references/A.md", "LICENSE"):
            manifest = json.loads((LIBRARY_DIR / "MANIFEST.json").read_bytes())
            manifest["skills"][SKILL]["files"][bad] = dict(manifest["skills"][SKILL]["files"]["SKILL.md"])
            (self.root / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
            digest = hashlib.sha256((self.root / "MANIFEST.json").read_bytes()).hexdigest()
            with self.subTest(path=bad), self.assertRaises(skill_library.SkillLibraryError) as raised:
                skill_library.load(self.root, manifest_sha256=digest)
            self.assertEqual(raised.exception.cause, "manifest_invalid")

    def edited_manifest_cause(self, edit):
        """Load the copy under an edited manifest that is declared as the pinned one."""

        manifest = json.loads((LIBRARY_DIR / "MANIFEST.json").read_bytes())
        edit(manifest)
        (self.root / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        digest = hashlib.sha256((self.root / "MANIFEST.json").read_bytes()).hexdigest()
        with self.assertRaises(skill_library.SkillLibraryError) as raised:
            skill_library.load(self.root, manifest_sha256=digest)
        return raised.exception.cause

    def test_a_consistent_manifest_naming_a_wrong_size_refuses(self):
        def edit(manifest):
            manifest["skills"][SKILL]["files"]["SKILL.md"]["bytes"] += 1
        self.assertEqual(self.edited_manifest_cause(edit), "file_digest_mismatch")

    def test_a_consistent_manifest_naming_another_repository_refuses(self):
        def edit(manifest):
            manifest["source"]["repository"] = "https://example.invalid/skills"
        self.assertEqual(self.edited_manifest_cause(edit), "manifest_source_mismatch")

    def test_a_consistent_manifest_naming_another_licence_digest_refuses(self):
        def edit(manifest):
            manifest["license"]["sha256"] = "0" * 64
        self.assertEqual(self.edited_manifest_cause(edit), "manifest_license_mismatch")

    def test_a_consistent_manifest_with_another_or_an_extra_skill_refuses(self):
        def renamed(manifest):
            manifest["skills"]["other-skill"] = manifest["skills"].pop(SKILL)

        def extra(manifest):
            manifest["skills"]["other-skill"] = manifest["skills"][SKILL]
        self.assertEqual(self.edited_manifest_cause(renamed), "manifest_invalid")
        self.assertEqual(self.edited_manifest_cause(extra), "manifest_invalid")

    def test_a_consistent_manifest_without_the_skill_entry_refuses_closed(self):
        def edit(manifest):
            del manifest["skills"][SKILL]["files"]["SKILL.md"]
        self.assertEqual(self.edited_manifest_cause(edit), "manifest_invalid")

    def test_a_failure_is_not_cached_and_a_success_is(self):
        with mock.patch.object(skill_library, "_SHIPPED", None):
            with mock.patch.object(skill_library, "load", side_effect=skill_library.SkillLibraryError("x")):
                with self.assertRaises(skill_library.SkillLibraryError):
                    skill_library.shipped()
            self.assertIsNone(skill_library._SHIPPED)
            first = skill_library.shipped()
            self.assertIs(skill_library.shipped(), first)


class ArgumentBoundaryTests(unittest.TestCase):
    def assertRefused(self, arguments, code, category="invalid_request"):
        reply, opened = call(arguments)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], code)
        self.assertEqual(reply["details"], {"failure_category": category})
        self.assertEqual(opened, [], "a refusal opens nothing")
        return reply

    def test_a_closed_set_of_keys_and_string_values(self):
        for arguments in ({"other": "x"}, {"skill": SKILL, "extra": 1}, {"skill": 1}, {"skill": [SKILL]},
                          {"skill": SKILL, "file": 3}, {"skill": ""}, {"skill": SKILL, "file": ""},
                          {"skill": "x" * 257}, "SKILL.md", ["skill"], None):
            with self.subTest(arguments=str(arguments)[:40]):
                self.assertRefused(arguments, skill_guide.ARGUMENTS_INVALID)

    def test_a_file_needs_its_skill(self):
        self.assertRefused({"file": "SKILL.md"}, skill_guide.SKILL_REQUIRED)
        self.assertRefused({"skill": None, "file": "SKILL.md"}, skill_guide.SKILL_REQUIRED)

    def test_an_unknown_skill_is_resource_not_found(self):
        self.assertRefused({"skill": "other-skill"}, skill_guide.SKILL_UNKNOWN, "resource_not_found")
        self.assertRefused({"skill": "other-skill", "file": "SKILL.md"}, skill_guide.SKILL_UNKNOWN,
                           "resource_not_found")

    def test_a_refused_value_is_never_reflected(self):
        for arguments in ({"skill": "zzneedle-skill"}, {"skill": SKILL, "file": "zzneedle/file.md"},
                          {"skill": 5, "zzneedle": True}, {"zzneedle": "x"}):
            reply, _ = call(arguments)
            with self.subTest(arguments=str(arguments)):
                self.assertNotIn("zzneedle", json.dumps(reply))


class NothingOutsideTheShippedFilesTests(unittest.TestCase):
    HOSTILE = (
        "../LICENSE", "../MANIFEST.json", "../__init__.py", "../ATTRIBUTION.md", "LICENSE", "MANIFEST.json",
        "__init__.py", "ATTRIBUTION.md", "../../tools/skill_guide.py", "/etc/passwd", "//etc/passwd",
        "references/../SKILL.md", "./SKILL.md", "SKILL.md/", "skill.md", "SKILL.MD", "references",
        "references/", "references/automation-actions", "references/automation-actions.MD",
        "references/Automation-Actions.md", "references/../../LICENSE", "references\\scenes.md",
        "skill://home-assistant-best-practices/SKILL.md", "file:///etc/passwd",
        f"{SKILL}/SKILL.md", "SKILL.md\x00", "SKILL.md\x00.md", "SKILL.md ", " SKILL.md",
        "SKILL.md\n", "%2e%2e/LICENSE", "references/․․/LICENSE", "references/scenes.md.bak",
        "references/..%2fSKILL.md", "~", "$HOME", "*", "references/*.md", "..", ".",
    )

    def test_each_hostile_name_refuses_opens_nothing_and_returns_no_content(self):
        for name in self.HOSTILE:
            reply, opened = call({"skill": SKILL, "file": name})
            with self.subTest(name=repr(name)):
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], skill_guide.FILE_NOT_FOUND)
                self.assertEqual(opened, [])
                self.assertNotIn("data", reply)
                self.assertNotIn("content", json.dumps(reply))

    def test_a_hostile_skill_name_refuses_opens_nothing(self):
        for name in self.HOSTILE:
            reply, opened = call({"skill": name})
            with self.subTest(name=repr(name)):
                self.assertFalse(reply["success"])
                self.assertEqual(opened, [])

    def test_the_only_readable_names_are_the_manifest_files(self):
        manifest = json.loads((LIBRARY_DIR / "MANIFEST.json").read_bytes())
        names = set(manifest["skills"][SKILL]["files"])
        listed, _ = call({"skill": SKILL})
        self.assertEqual({entry["file"] for entry in listed["data"]["files"]}, names)
        for name in names:
            reply, opened = call({"skill": SKILL, "file": name})
            with self.subTest(name=name):
                self.assertTrue(reply["success"])
                self.assertEqual(opened, [], "a served file is read from the verified in-memory library")

    def test_a_swapped_file_on_disk_after_the_check_is_never_served(self):
        # The library is verified once; later edits to the directory change nothing served.
        before, _ = call({"skill": SKILL, "file": "references/scenes.md"})
        path = LIBRARY_DIR / SKILL / "references" / "scenes.md"
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("must not read disk")):
            after, _ = call({"skill": SKILL, "file": "references/scenes.md"})
        self.assertEqual(before["data"]["content"], after["data"]["content"])
        self.assertEqual(before["data"]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())


class TierTests(unittest.TestCase):
    def test_the_inventory_tier_lists_the_skill(self):
        for arguments in ({}, {"skill": None, "file": None}):
            reply, _ = call(arguments)
            with self.subTest(arguments=arguments):
                self.assertTrue(reply["success"])
                [entry] = reply["data"]["skills"]
                self.assertEqual((entry["name"], entry["file_count"], entry["total_bytes"]),
                                 (SKILL, 16, 298_240))
                self.assertTrue(entry["description"])
                self.assertEqual(reply["data"]["source"]["commit"], skill_library.SOURCE_COMMIT)
                self.assertEqual(reply["data"]["source"]["license"], "MIT")
                self.assertEqual(reply["metadata"]["completeness"], "complete")

    def test_the_file_list_tier_lists_every_file_with_its_size(self):
        reply, _ = call({"skill": SKILL})
        files = reply["data"]["files"]
        self.assertEqual(len(files), 16)
        self.assertEqual(sum(entry["bytes"] for entry in files), 298_240)
        self.assertIn({"file": "SKILL.md", "bytes": 22_936}, files)
        self.assertEqual(files, sorted(files, key=lambda entry: entry["file"]))

    def test_the_file_tier_returns_the_exact_text_of_every_file(self):
        manifest = json.loads((LIBRARY_DIR / "MANIFEST.json").read_bytes())
        for path, meta in manifest["skills"][SKILL]["files"].items():
            reply, _ = call({"skill": SKILL, "file": path})
            data = reply["data"]
            with self.subTest(path=path):
                self.assertTrue(reply["success"])
                self.assertEqual(
                    data["content"].encode(), (LIBRARY_DIR / SKILL / disk_path(path, meta)).read_bytes())
                self.assertEqual((data["skill"], data["file"], data["bytes"], data["sha256"]),
                                 (SKILL, path, meta["bytes"], meta["sha256"]))
                self.assertEqual(data["uri"], f"skill://{SKILL}/{path}")
                self.assertEqual(reply["metadata"]["completeness"], "complete")
                self.assertEqual(reply["metadata"]["upstream_calls"], 0)
                self.assertEqual(reply["metadata"]["data_providers"], ["shipped_skill_library"])
                self.assertNotIn("response_completeness", reply)

    def test_the_largest_file_fits_the_default_response_limit_whole(self):
        reply, _ = call({"skill": SKILL, "file": "references/helper-selection.md"})
        self.assertEqual(reply["data"]["bytes"], 51_467)
        self.assertNotIn("response_completeness", reply)
        self.assertEqual(reply["warnings"], [])

    def test_a_response_over_the_bound_is_disclosed_partial_not_complete(self):
        reply, _ = call({"skill": SKILL, "file": "SKILL.md"},
                        patches=(mock.patch.object(skill_guide, "_response_limit", return_value=9_000),))
        self.assertTrue(reply["success"])
        self.assertEqual(reply["metadata"]["completeness"], "partial")
        self.assertIn(skill_guide.OVERSIZE_WARNING, reply["warnings"])
        self.assertTrue(reply["response_completeness"]["truncated"])

    def test_no_key_protocol_text_is_emitted(self):
        # The ha-mcp write-tool acknowledgement (BestPracticeKey / MandatoryBPS) is not part of the
        # native guide: the native dashboard write does not take it.
        for path in ("SKILL.md", "references/dashboard-guide.md"):
            reply, _ = call({"skill": SKILL, "file": path})
            text = json.dumps(reply)
            for needle in ("BestPracticeKey", "MandatoryBPS", "Acknowledgment key", "skill_content_hint"):
                with self.subTest(path=path, needle=needle):
                    self.assertNotIn(needle, text)


class FailureTests(unittest.TestCase):
    def test_a_library_that_fails_its_check_refuses_every_tier_with_a_fixed_failure(self):
        def broken():
            raise skill_library.SkillLibraryError("file_digest_mismatch")

        for arguments in ({}, {"skill": SKILL}, {"skill": SKILL, "file": "SKILL.md"}):
            reply, _ = call(arguments, patches=(mock.patch.object(skill_guide, "shipped", broken),))
            with self.subTest(arguments=arguments):
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], skill_guide.LIBRARY_UNAVAILABLE)
                self.assertEqual(reply["details"], {"failure_category": "source_failed"})
                self.assertNotIn("file_digest_mismatch", json.dumps(reply))
                self.assertNotIn("data", reply)

    def test_an_unexpected_loader_error_is_a_fixed_failure_without_its_text(self):
        def broken():
            raise RuntimeError("zzneedle-internal-text")

        reply, _ = call({}, patches=(mock.patch.object(skill_guide, "shipped", broken),))
        self.assertEqual(reply["error_code"], skill_guide.LIBRARY_UNAVAILABLE)
        self.assertNotIn("zzneedle", json.dumps(reply))

    def test_every_failure_code_is_closed_and_none_names_an_upstream(self):
        self.assertEqual(set(skill_guide.FAILURES), {
            "skill_arguments_invalid", "skill_required_for_file", "skill_unknown",
            "skill_file_not_found", "skill_library_unavailable"})
        for code, (_category, message) in skill_guide.FAILURES.items():
            with self.subTest(code=code):
                self.assertNotIn("ha-mcp", message.lower())
                self.assertNotIn("upstream", message.lower())


class AuditTests(unittest.TestCase):
    def test_a_shipped_name_is_recorded_and_nothing_else(self):
        audit = skill_guide.audit_parameters({"skill": SKILL, "file": "SKILL.md"})
        self.assertEqual((audit["skill"], audit["file"], audit["tier"]), (SKILL, "SKILL.md", "file"))

    def test_a_name_outside_the_shipped_set_is_never_copied(self):
        for arguments in ({"skill": "zzneedle", "file": "zzneedle.md"}, {"skill": SKILL, "file": "zzneedle.md"},
                          {"skill": "zzneedle"}, {"file": "zzneedle.md"}):
            audit = skill_guide.audit_parameters(arguments)
            with self.subTest(arguments=arguments):
                self.assertNotIn("zzneedle", json.dumps(audit))

    def test_a_malformed_call_records_field_names_only(self):
        audit = skill_guide.audit_parameters({"skill": ["zzneedle"], "zzneedle": 1})
        self.assertEqual(audit["validation"], "rejected")
        self.assertEqual(audit["argument_fields"], ["skill"])
        self.assertTrue(audit["unknown_fields_present"])
        self.assertNotIn("zzneedle", json.dumps(audit))
        self.assertEqual(skill_guide.audit_parameters("zzneedle")["validation"], "rejected")

    def test_the_router_audits_the_tool_through_this_branch(self):
        source = (Path(skill_guide.__file__).parent.parent / "routing.py").read_text()
        self.assertIn('elif tool_name == "ha_get_skill_guide":', source)
        self.assertIn("native_skill_audit(parameters)", source)


class PolicyAndRouteTests(unittest.TestCase):
    def test_the_route_is_native_with_no_fallback(self):
        self.assertTrue(skill_guide.skill_guide_policy_allows_read())
        decision = provider_routing.routing_for_tool("ha_get_skill_guide")
        self.assertEqual(decision.preferred_provider, "engineering")
        self.assertEqual(decision.fallback_providers, ())
        policy = provider_routing.ANALYTICAL_PROVIDER_POLICIES["ha_get_skill_guide"]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"],
                          policy["fallback_policy"]), ("skill_guide_read_v1", "read", "none", "none"))

    def test_each_policy_condition_is_checked(self):
        from dataclasses import replace

        from ha_mcp_engineering.providers.models import ProviderCapability

        real = provider_routing.routing_for_tool("ha_get_skill_guide")
        for change in (
            {"preferred_provider": "ha_mcp_delegated"},
            {"fallback_providers": ("ha_mcp_delegated",)},
            {"explicit_direct_fallback_allowed": True},
            {"route": provider_routing.CapabilityRoute.UPSTREAM_DASHBOARD},
            {"capability": ProviderCapability.DASHBOARD_INVENTORY},
        ):
            with self.subTest(change=change):
                with mock.patch.object(provider_routing, "routing_for_tool", return_value=replace(real, **change)):
                    self.assertFalse(skill_guide.skill_guide_policy_allows_read())

    def test_a_changed_policy_refuses_before_any_read(self):
        reply, opened = call({"skill": SKILL, "file": "SKILL.md"},
                             patches=(mock.patch.object(skill_guide, "skill_guide_policy_allows_read",
                                                        return_value=False),))
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "provider_prohibited")
        self.assertEqual(opened, [])

    def test_the_tool_module_reaches_no_upstream_network_or_home_assistant_client(self):
        source = Path(skill_guide.__file__).read_text()
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported.add(("." * node.level) + (node.module or ""))
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
        for name in imported:
            with self.subTest(name=name):
                for forbidden in ("clients", "upstream", "gateway", "websocket", "ha_client", "socket",
                                  "urllib", "http", "requests", "aiohttp", "subprocess"):
                    self.assertNotIn(forbidden, name)
        for forbidden in ("upstream_read_gateway", "call_tool", "rest_path", "open(", "Path("):
            self.assertNotIn(forbidden, source.replace("upstream_calls", ""))
        library_source = Path(skill_library.__file__).read_text()
        for forbidden in ("socket", "urllib", "requests", "aiohttp", "subprocess", "http.client"):
            self.assertNotIn(f"import {forbidden}", library_source)


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_tool_is_registered_with_the_reviewed_schema(self):
        self.assertIn("ha_get_skill_guide", ENGINEERING_STATIC_TOOL_NAMES)
        tools = {tool.name: tool for tool in await get_registered_server().list_tools()}
        tool = tools["ha_get_skill_guide"]
        self.assertEqual(tool.inputSchema, skill_guide.PUBLIC_SCHEMA)
        self.assertFalse(tool.inputSchema["additionalProperties"])
        self.assertEqual(set(tool.inputSchema["properties"]), {"skill", "file"})
        self.assertEqual(tool.annotations.readOnlyHint, True)
        self.assertEqual(tool.annotations.destructiveHint, False)
        self.assertEqual(tool.annotations.idempotentHint, True)
        self.assertEqual(tool.annotations.openWorldHint, False)
        self.assertEqual(tool.description, skill_guide.DESCRIPTION)

    async def test_the_registered_tool_runs_on_raw_arguments(self):
        tool = get_registered_server()._tool_manager.get_tool("ha_get_skill_guide")
        rendered = await tool.run({"file": "SKILL.md"})
        self.assertEqual(json.loads(rendered)["error_code"], skill_guide.SKILL_REQUIRED)
        rendered = await tool.run({"skill": SKILL, "unknown": 1})
        self.assertEqual(json.loads(rendered)["error_code"], skill_guide.ARGUMENTS_INVALID)
        rendered = await tool.run({"skill": SKILL, "file": "SKILL.md"})
        self.assertTrue(json.loads(rendered)["success"])

    def test_the_capability_catalog_names_the_native_route(self):
        from ha_mcp_engineering import capabilities

        entry = capabilities.capability_for_tool("ha_get_skill_guide")
        self.assertEqual((entry["status"], entry["routing"], entry["provider"], entry["policy"]),
                         ("beta_native", "engineering_native", "engineering", "skill_guide_read_v1"))
        [row] = [r for r in capabilities.CAPABILITY_PROVIDER_MATRIX if r["tool"] == "ha_get_skill_guide"]
        self.assertEqual(row["selected_provider"], "engineering")
        self.assertEqual(row["fallback_policy"], "none")
        self.assertNotIn("ha_mcp_delegated", json.dumps(row))

    def test_the_core_route_marks_the_tool_core_independent(self):
        from ha_mcp_engineering.ha_core_readmission import routes

        entry = routes.CORE_INDEPENDENT_STATIC_TOOLS["ha_get_skill_guide"]
        self.assertEqual(entry.basis, routes.CORE_INDEPENDENT_LOCAL_STATE)


if __name__ == "__main__":
    unittest.main()
