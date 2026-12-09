"""The shipped Home Assistant best-practices skill library (HAMCP-640, D28).

The skill text is a verbatim copy of the ``home-assistant-best-practices``
skill that the ha-mcp 9.2.0 release vendors (MIT; see ``LICENSE`` and
``ATTRIBUTION.md``), pinned to one upstream commit. ``MANIFEST.json`` lists
every shipped file with its byte size, sha256 and git blob id (and, for the one
file stored under a ``.txt`` name on disk, that name), and the sha256 of
the manifest itself is pinned in this module, so an edit to a skill file or to
the manifest fails closed.

Only the files the manifest names are readable. A caller-supplied name is
matched against that closed set and is never joined into a path; nothing is
read from the network or from outside this directory.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
SOURCE_REPOSITORY = "https://github.com/homeassistant-ai/skills"
SOURCE_COMMIT = "166defa51c606b3c77d45a9b29a459d1f993f357"
LICENSE_SHA256 = "68eaf9eb28babab65015e2194e32f43ad96ca1a9539c8b6613e9822cfbd61205"
# sha256 of MANIFEST.json as shipped; the per-file digests are only as strong as this.
MANIFEST_SHA256 = "b644f6ba56b787d52e0cf2194fd954cd47e6d684754eb4a7d0ed6e1fa35549df"
MANIFEST_SCHEMA = "hamcp-skill-library-manifest-v1"
SKILL_NAME = "home-assistant-best-practices"
SKILL_ENTRY = "SKILL.md"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_FILE_BYTES = 256 * 1024

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_FILE = re.compile(r"^(SKILL\.md|references/[a-z0-9][a-z0-9-]{0,63}\.(md|yaml))$")
_HEX = re.compile(r"^[0-9a-f]{64}$")
# The repository's strict YAML gate parses every ``*.yaml``; the one multi-document
# upstream example file is stored under ``<name>.txt`` (same bytes, same sha256) and
# is served under its upstream name. Only that suffix is accepted as an on-disk name.
_ON_DISK_SUFFIX = ".txt"


class SkillLibraryError(Exception):
    """The shipped library is not intact; ``cause`` is a closed token."""

    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause


@dataclass(frozen=True)
class SkillFile:
    path: str
    size: int
    sha256: str
    text: str


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    files: tuple[SkillFile, ...]

    def file(self, path: str) -> SkillFile | None:
        for entry in self.files:
            if entry.path == path:
                return entry
        return None


@dataclass(frozen=True)
class Library:
    skills: tuple[Skill, ...]
    manifest_sha256: str

    def skill(self, name: str) -> Skill | None:
        for entry in self.skills:
            if entry.name == name:
                return entry
        return None


def _read_regular(path: Path, limit: int, cause: str) -> bytes:
    """Read one regular file (no symlink at the last component), bounded."""

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise SkillLibraryError(cause) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SkillLibraryError(cause)
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(limit + 1)
    except OSError:
        raise SkillLibraryError(cause) from None
    finally:
        os.close(fd)
    if len(data) > limit:
        raise SkillLibraryError(cause)
    return data


def _front_matter_description(text: str) -> str:
    """The ``description`` of the SKILL.md front matter (folded block scalar)."""

    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise SkillLibraryError("skill_front_matter_invalid")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise SkillLibraryError("skill_front_matter_invalid") from None
    import yaml

    try:
        meta = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError:
        raise SkillLibraryError("skill_front_matter_invalid") from None
    description = meta.get("description") if isinstance(meta, dict) else None
    if not isinstance(description, str) or not description.strip():
        raise SkillLibraryError("skill_front_matter_invalid")
    return description.strip()


def load(root: Path = ROOT, *, manifest_sha256: str = MANIFEST_SHA256) -> Library:
    """Verify every shipped file against the pinned manifest; fail closed.

    Any size or digest mismatch, a missing or non-regular file, an unexpected
    manifest shape or a manifest that is not the pinned one raises
    ``SkillLibraryError``; nothing partial is returned.
    """

    raw = _read_regular(root / "MANIFEST.json", MAX_MANIFEST_BYTES, "manifest_unreadable")
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise SkillLibraryError("manifest_digest_mismatch")
    try:
        manifest: Any = json.loads(raw)
    except ValueError:
        raise SkillLibraryError("manifest_invalid") from None
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        raise SkillLibraryError("manifest_invalid")
    source = manifest.get("source")
    if (not isinstance(source, dict) or source.get("commit") != SOURCE_COMMIT
            or source.get("repository") != SOURCE_REPOSITORY):
        raise SkillLibraryError("manifest_source_mismatch")
    licence = manifest.get("license")
    if not isinstance(licence, dict) or licence.get("sha256") != LICENSE_SHA256:
        raise SkillLibraryError("manifest_license_mismatch")
    licence_bytes = _read_regular(root / "LICENSE", MAX_FILE_BYTES, "license_unreadable")
    if hashlib.sha256(licence_bytes).hexdigest() != LICENSE_SHA256:
        raise SkillLibraryError("license_digest_mismatch")
    declared = manifest.get("skills")
    if not isinstance(declared, dict) or set(declared) != {SKILL_NAME}:
        raise SkillLibraryError("manifest_invalid")
    skills: list[Skill] = []
    for name, body in declared.items():
        if not _NAME.fullmatch(name) or not isinstance(body, dict):
            raise SkillLibraryError("manifest_invalid")
        entries = body.get("files")
        if not isinstance(entries, dict) or SKILL_ENTRY not in entries:
            raise SkillLibraryError("manifest_invalid")
        files: list[SkillFile] = []
        for path in sorted(entries):
            meta = entries[path]
            if (not _FILE.fullmatch(path) or not isinstance(meta, dict)
                    or not isinstance(meta.get("sha256"), str)
                    or not _HEX.fullmatch(meta["sha256"])
                    or type(meta.get("bytes")) is not int):
                raise SkillLibraryError("manifest_invalid")
            on_disk = meta.get("on_disk", path)
            if on_disk != path and on_disk != path + _ON_DISK_SUFFIX:
                raise SkillLibraryError("manifest_invalid")
            data = _read_regular(root / name / on_disk, MAX_FILE_BYTES, "file_unreadable")
            if len(data) != meta["bytes"] or hashlib.sha256(data).hexdigest() != meta["sha256"]:
                raise SkillLibraryError("file_digest_mismatch")
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                raise SkillLibraryError("file_not_utf8") from None
            files.append(SkillFile(path, len(data), meta["sha256"], text))
        entry = next(item for item in files if item.path == SKILL_ENTRY)
        skills.append(Skill(name, _front_matter_description(entry.text), tuple(files)))
    return Library(tuple(skills), manifest_sha256)


_SHIPPED: Library | None = None


def shipped() -> Library:
    """The verified shipped library; only a success is cached."""

    global _SHIPPED
    if _SHIPPED is None:
        _SHIPPED = load()
    return _SHIPPED


def source_summary() -> dict[str, Any]:
    return {"repository": SOURCE_REPOSITORY, "commit": SOURCE_COMMIT, "license": "MIT",
            "manifest_sha256": MANIFEST_SHA256}
