"""HAMCP-537: synthetic mounted configuration trees for ``ha_search`` tests.

A ``ConfigTree`` writes its files into a fresh temporary directory on every
read and runs the real ``config_files.read_bodies`` over it, so the search
tests exercise the read that production wires (no stub of the reader's
redaction, mapping inputs or causes). Every value is synthetic.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Callable, Iterable, Mapping

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "hass_mcp_engineering_beta") not in sys.path:
    sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.search import config_files  # noqa: E402

ROOT_INCLUDES = "automation: !include automations.yaml\nscript: !include scripts.yaml\n"


def dump(value: Any) -> str:
    return yaml.safe_dump(value, sort_keys=False, allow_unicode=False)


class ConfigTree:
    """A synthetic configuration directory, read with the real reader."""

    def __init__(self, files: Mapping[str, str | bytes] | None = None) -> None:
        self.files: dict[str, str | bytes] = dict(files or {})
        self.reads = 0

    @classmethod
    def of(cls, automations: Iterable[Mapping] = (), scripts: Mapping[str, Mapping] | None = None,
           **extra: str) -> "ConfigTree":
        """``configuration.yaml`` including ``automations.yaml`` (a list)
        and ``scripts.yaml`` (a mapping by key)."""

        files = {"configuration.yaml": ROOT_INCLUDES,
                 "automations.yaml": dump(list(automations)),
                 "scripts.yaml": dump(dict(scripts or {}))}
        files.update({name.replace("__", "/"): text for name, text in extra.items()})
        return cls(files)

    def read(self, known_secrets: tuple[str, ...] = ()) -> config_files.ConfigFilesResult:
        self.reads += 1
        with tempfile.TemporaryDirectory(prefix="hamcp537-search-") as tmp:
            for rel, content in self.files.items():
                path = Path(tmp, rel)
                path.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    path.write_bytes(content)
                else:
                    path.write_text(content)
            return config_files.read_bodies(known_secrets=tuple(known_secrets),
                                            bases=((os.fspath(tmp), "mount_config"),))

    def reader(self, known_secrets: tuple[str, ...] = ()) -> Callable[[], config_files.ConfigFilesResult]:
        """The zero-argument reader the engine takes, as the tool binds it."""

        return functools.partial(self.read, tuple(known_secrets))


def failed_reader(cause: str = "mount_unavailable") -> Callable[[], config_files.ConfigFilesResult]:
    """A reader whose whole source failed, with a closed cause."""

    def read() -> config_files.ConfigFilesResult:
        return config_files.read_bodies(known_secrets=(), bases=(("/nonexistent-hamcp537", "mount_config"),)) \
            if cause == "mount_unavailable" else _failed(cause)

    return read


def _failed(cause: str) -> config_files.ConfigFilesResult:
    audit = config_files.ConfigFilesAudit(None, 0, 0, tuple((name, 0) for name in config_files.FILE_CAUSES),
                                          0, 0, 0)
    return config_files.ConfigFilesResult("source_failed", cause, None, (), (), audit)
