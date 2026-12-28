"""One parsed value through the real native configuration reader, for tests.

The value is written as ``configuration.yaml`` in a new disposable directory
and read back with ``config_files.read_yaml_path``; the client-visible body
comes from ``config_files.native_yaml_envelope``. The dumper escapes invisible
characters and writes a long key in explicit form, so the reader gets exactly
the value the test wrote; the helper checks that before it reads.

Synthetic values only. No network, no live Home Assistant.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile
from typing import Any

import yaml

from ha_mcp_engineering.search import config_files


class _Dumper(yaml.SafeDumper):
    """The safe dumper without anchors: a repeated object is written out again."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


@dataclass(frozen=True)
class NativeProjection:
    envelope: dict[str, Any]
    redacted_field_count: int
    redaction_categories: tuple[str, ...]
    partial: bool
    sanitization_failed: bool


def project(
    parsed: Any,
    yaml_path: str,
    *,
    known_secrets: tuple[str, ...] = (),
    max_string: int | None = None,
) -> NativeProjection:
    """``parsed`` at ``yaml_path``, as a client would receive it."""

    tree = parsed
    for segment in reversed(yaml_path.split(".")):
        tree = {segment: tree}
    text = yaml.dump(tree, Dumper=_Dumper, sort_keys=False)
    if yaml.safe_load(text) != tree:
        raise AssertionError("the value does not survive a YAML round trip")
    with tempfile.TemporaryDirectory(prefix="native-yaml-") as directory:
        Path(directory, config_files.ROOT_FILE).write_text(text, encoding="utf-8")
        result = config_files.read_yaml_path(
            yaml_path=yaml_path,
            known_secrets=known_secrets,
            bases=((directory, "mount_homeassistant"),),
            max_string=max_string,
        )
    if result.outcome != "read" or not result.found:
        raise AssertionError(f"the native reader did not read the value: {result.cause}")
    envelope = config_files.native_yaml_envelope(result, yaml_path, known_secrets)
    redaction = envelope["redaction"]
    return NativeProjection(
        envelope=envelope,
        redacted_field_count=redaction["redacted_field_count"],
        redaction_categories=tuple(redaction["categories"]),
        partial=envelope["completeness"] == "partial",
        sanitization_failed=result.sanitization_failed,
    )
