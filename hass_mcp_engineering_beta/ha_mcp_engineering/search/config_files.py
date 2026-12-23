"""Automation and script bodies read from the mounted configuration files
(HAMCP-537, design revision 3, sections 4 to 7; PR 1 of plan D-9).

Native search calls :func:`read_bodies` once per search that requests
automations or scripts (``engine.py``, in a worker thread); its pinned
declaration is ``core_contracts.CONFIG_FILES``, equal to the constants here.
It reads ``configuration.yaml`` from the add-on's read-only configuration mount, follows
the include tags and packages the way Home Assistant Core does, selects the
automation items and script entries Core would keep, and returns each kept
item's body as a secret-safe corpus for body matching.

Secret safety. ``secrets.yaml`` is never opened, ``!secret`` and ``!env_var``
are never resolved (the process environment is never read), and every value
reaches the corpus only through :meth:`_RuleK.withheld`, which applies the
configuration read's path rules (credential keys by canonical path, the
reference-marker collision, connection keys, the depth bound) and its uniform
:func:`~.yaml_redaction.screen`. A withheld value becomes
``None`` in the corpus. A reference whose name passes the screen enters the
corpus as its name alone.

Bounds and failure. Files are confined to the configuration root and the deny
floor of the configuration read, opened without following a final symlink and
checked through ``/proc/self/fd``. A per-file failure skips that file (or that
include) and is counted by cause; a failure of ``configuration.yaml``, a
per-search bound, the deadline or an unexpected exception fails the whole
source closed (``source_failed`` with one closed cause). An item that exceeds
the per-item bound, holds a skipped include, or whose blueprint cannot be read
safely is ``not_read`` with one closed cause. Logs carry causes only: never
text, paths, marks or exception text.

Ported from Home Assistant Core 2026.11.3, commit
92da9f154079459b9e547126f9bd9fce726de16a:

- ``homeassistant/config.py`` (sha256
  12b31abe91cd7bde7683596ed4038f9364388f0e4aafaad993d88d2af3c4f4be): the
  ``value or {}`` step, ``merge_packages_config`` and ``_recursive_merge``;
- ``homeassistant/components/automation/config.py`` (sha256
  90cc140f6e66b02619e8d0fffc7989bb0e9e0f971f7176e23746ecaf0cbf859a): the
  minimal schema, the blueprint path and the backward-compatible renames;
- ``homeassistant/components/script/config.py`` (sha256
  26638fd2a9a97a56a72c9bf5bf53864d95e80b0c22f8a3f77710423cf38eca6b): the
  object id schema, the minimal schema and the blueprint path;
- ``homeassistant/components/blueprint/models.py`` (sha256
  3aba1a41c80cc0816a9051e3fd6f99986a506d6758d6ae176740a90be8b8e3d3): inputs,
  input visibility, inputs with defaults, validation and substitution;
- ``homeassistant/components/blueprint/schemas.py`` (sha256
  21041bea0f8ae1f88d89e7b28a0ca584f0adf24ae15c6754a7d415ee5f9556d7): the
  blueprint and instance schemas and the version and unique-input validators;
- ``homeassistant/helpers/field_visibility.py`` (sha256
  41d66c271604ab1bd5bde0314d241b4d40af6b5e71012e42792253476f4563bd): the
  condition schema, ``evaluate_condition``, ``is_field_visible`` and
  ``get_hidden_fields``;
- ``homeassistant/helpers/config_validation.py`` (sha256
  78b725723b4ca3f03ed90f5d00b4e853b5f90b57db582f52ba292f23cb944006):
  ``domain_key``, ``slug``, ``string``, ``renamed``, ``ensure_list``,
  ``remove_falsy`` and ``config_per_platform``;
- ``homeassistant/util/__init__.py`` at commit
  74cf5a49c63ed8d4d87717844bf14f79c28c9cea (sha256
  7519066f062d07434c7fdb815d8752640aedea6ffcc72011d18a3d0b82a8fd41):
  ``RE_SANITIZE_PATH`` and ``raise_if_invalid_path``.

Ported from annotatedyaml 1.0.2: ``annotatedyaml/loader.py`` (sha256
b8f5307341a2b81230cc36e2d3e660b403fe7e8b7dfe82d9c755079418c221a8), the include
tags and the directory walk; ``annotatedyaml/input.py`` (sha256
7e22ea8da472de28715286f48f1482b48c15860acf0b0cf50ef543ee130b98f5),
``extract_inputs`` and ``substitute``; ``annotatedyaml/constructors.py``
(sha256 40a68be2d090c8deadd79afd6f803ae4dd21cef1264109f4ced47a87e7129780), the
mapping behavior.

Ported from PyYAML 6.0.2: ``yaml/composer.py`` (sha256
fcaa37d16afa783594794a5ab94193dcb720f503c19ce3d59539c8311189f453), the
composer, made iterative; ``yaml/constructor.py`` (sha256
90d8247da78b524c10618fd0e857f54f3d97570fe91b5c5513d024ef3faf88b0),
``flatten_mapping``, with a depth bound and counting.

Changes from the source:

- the tags never resolve: ``!secret``, ``!env_var``, ``!input`` and the include
  tags construct markers, and includes are followed afterwards, under the
  confinement, the deny floor and the bounds; ``!input`` is constructed in
  every file; a non-scalar custom tag and an empty tag argument are parse
  errors; a missing environment variable without a default is not detected;
- an include must end in ``.yaml`` or ``.yml`` and a directory walk reads
  ``.yaml`` files only (case-sensitive), else the file is skipped as
  ``extension``; the floor allows ``packages`` for package files and
  ``blueprints`` for blueprint files only; the floor ignores ``.`` and ``..``
  in the written argument, and a directory include that resolves to the
  configuration root itself is denied; a directory argument named like a
  secrets file is refused before ``realpath``;
- the root ``configuration.yaml`` passes the same refusals as any other file
  before it is opened; a refused one is not opened and the next base is tried;
- a missing or unreadable include skips that include only (D-3), not the
  whole configuration; recursive aliases are ``alias_cycle``; there is no
  pure-Python retry after a C loader error;
- the composer refuses more than one document, an unknown alias, a duplicate
  anchor and nesting at 512 levels, and counts every node, including each
  merged mapping before the merge list grows;
- as in Core, a package value that is not a mapping or a list drops every
  package (``_PACKAGES_CONFIG_SCHEMA`` in ``core_config.py``, then
  ``packages = {}``), and a package that is a list, or that has a component
  that is not a mapping, a list or ``None``, is skipped whole
  (``_PACKAGE_DEFINITION_SCHEMA``); this keeps the bodies to what Core loads;
- a non-mapping ``homeassistant`` has no packages; an include under a
  package component that is not merged counts as valid; a marker package name
  is invalid; package and slug names use the regular expression
  ``(?:[a-z0-9]+(?:_[a-z0-9]+)*)?`` on ``str(name)``, which is exact for
  Core's ``slug``;
- a non-mapping script platform configuration and a ``None`` or non-mapping
  script entry are skipped instead of raising; Core crashes are not mirrored;
- a ``!secret`` or ``!env_var`` id or alias passes the minimal schema;
- blueprint files are confined to ``blueprints/<domain>/``; an include in a
  blueprint skipped for any cause other than ``missing``, ``parse_error`` or
  ``alias_cycle`` refuses the item (``blueprint_refused``), as do an
  ``!env_var`` in blueprint metadata, a ``!secret`` or ``!env_var`` as an
  instance's path or input key, and one as a visibility condition's field
  value, as does a visibility condition that reads an input value rule K
  does not show as written (its outcome would disclose a predicate on the
  withheld value), and as does a visibility declaration (a section's or an
  input's ``visible``) that rule K does not show as written when the
  substituted configuration, or what is shown of it, differs between the
  declaration being satisfied and not (HAMCP-584; every combination of up to
  ``MAX_WITHHELD_DECLARATIONS`` withheld declarations is tried, and more
  refuse; a withheld declaration is never evaluated as written, and one that
  reads an input the combined visibility can hide, by a declaration of its
  own other than ``true`` or by a section condition, refuses; an input with
  ``visible: true`` cannot be hidden); a withheld declaration the
  substitution does not depend on does not refuse the item; ``selector`` and ``source_url`` are not
  validated and ``min_version`` is not compared;
- each item's body is the substituted configuration Core would run, but each
  blueprint default and instance input is withheld first at its written path
  and then again at its substituted path;
- the corpus: a mapping with a marker, date or other non-scalar key, or with a
  key the screen refuses, is withheld whole (projectable keys too); dates,
  bytes, sets, pairs and other non-JSON scalars are withheld; values under a
  mapping key that is not a string are kept in a list beside the mapping;
  rule K also withholds below a key the sanitizer's key rules or ``code``,
  ``pin`` or ``passcode`` name; an item's root is at depth 2 and a script's
  key is on its path;
- an unexpected exception fails the source closed with the cause
  ``internal``.

The ported Home Assistant Core and annotatedyaml code is licensed under the
Apache License, Version 2.0 (annotatedyaml: Copyright 2025 Home Assistant
Devs), and has been modified as listed above. A copy of the license is at
https://www.apache.org/licenses/LICENSE-2.0. The ported PyYAML code carries
the source's license notice:

    Copyright (c) 2017-2021 Ingy döt Net
    Copyright (c) 2006-2016 Kirill Simonov

    Permission is hereby granted, free of charge, to any person obtaining a copy of
    this software and associated documentation files (the "Software"), to deal in
    the Software without restriction, including without limitation the rights to
    use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies
    of the Software, and to permit persons to whom the Software is furnished to do
    so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
"""

from __future__ import annotations

from dataclasses import dataclass
import fnmatch
import logging
import os
import re
import stat
import time
from typing import Any, Callable

import yaml
from yaml.events import (
    AliasEvent,
    MappingEndEvent,
    MappingStartEvent,
    ScalarEvent,
    SequenceEndEvent,
    SequenceStartEvent,
    StreamEndEvent,
)
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from ..bulk_executor import run_bulk
from ..logging_config import log_event
from .yaml_redaction import (
    MAX_DEPTH,
    _COLLISION_KEY_SETS,
    _ENV_REF,
    _ENV_REF_DEFAULT,
    _INCLUDE,
    _INCLUDE_LIKE,
    _L2_BASENAME_PATTERNS,
    _L2_BASENAMES,
    _L2_SEGMENTS,
    _SECRET_REF,
    BASE_SEAL_VOCABULARY,
    SealFailed,
    context_key,
    is_connection_key,
    is_credential_key,
    project_path,
    project_value,
    reference_like,
    screen,
    seal,
)
from ..sanitization import (
    ENV_VAR_REFERENCE_NAME,
    SECRET_REFERENCE_NAME,
    key_category,
    normalize_key,
    sanitize_untrusted_data,
)
from ..request_context import current_telemetry
from . import core_contracts as c

_LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Bounds (design 6.3).

MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_SEARCH_BYTES = 8 * 1024 * 1024
MAX_FILES = 1_000
MAX_INCLUDE_DEPTH = 8
MAX_ITEM_NODES = 20_000
MAX_WITHHELD_DECLARATIONS = 4
MAX_SEARCH_NODES = 1_000_000
MAX_ITEMS = c.MAX_ITEMS
MAX_COMPOSE_DEPTH = 512
DEADLINE_SECONDS = 10.0
_DEADLINE_EVERY = 256
_CACHE_CAP = 65_536
_READ_CHUNK = 64 * 1024

DEFAULT_BASES = (("/homeassistant", "mount_homeassistant"), ("/config", "mount_config"))
ROOT_FILE = "configuration.yaml"
SECRETS_BASENAMES = frozenset({"secrets.yaml", "secrets.yml"})
_SECRET_YAML = "secrets.yaml"

FILE_CAUSES = (
    "secrets_name",
    "outside_root",
    "extension",
    "deny_floor",
    "open_refused",
    "missing",
    "too_large",
    "parse_error",
    "alias_cycle",
    "include_depth",
    "include_cycle",
)
SOURCE_CAUSES = FILE_CAUSES + (
    "mount_unavailable",
    "root_not_mapping",
    "search_bytes",
    "search_files",
    "search_nodes",
    "search_items",
    "deadline",
    "package_merge",
    "internal",
    # HAMCP-640: read_native_yaml_file refuses a file name that is not a
    # relative name inside the mount.
    "argument_validation",
)
ITEM_CAUSES = ("skipped_include", "item_nodes", "blueprint_refused")

_DOMAINS = frozenset({"automation", "script"})
_INCLUDE_EXTS = (".yaml", ".yml")
_WALK_EXTS = (".yaml",)
_ROLE_ALLOWANCE = {"package": "packages", "blueprint": "blueprints"}
_BLUEPRINT_MINIMAL_CAUSES = frozenset({"missing", "parse_error", "alias_cycle"})
_PIN_KEYS = frozenset({"code", "pin", "passcode"})
_SCRIPT_RESERVED = frozenset({"reload", "turn_off", "turn_on", "toggle"})
_SLUG = re.compile(r"(?:[a-z0-9]+(?:_[a-z0-9]+)*)?")
# Core util (74cf5a49): RE_SANITIZE_PATH.
_RE_SANITIZE_PATH = re.compile(r"(~|\.(\.)+)")
_RENAMES = (("trigger", "triggers"), ("action", "actions"), ("condition", "conditions"))
_MERGE_TAG = "tag:yaml.org,2002:merge"
_VALUE_TAG = "tag:yaml.org,2002:value"
_STR_TAG = "tag:yaml.org,2002:str"


# ---------------------------------------------------------------------------
# Markers, origins and internal signals.


@dataclass(frozen=True, slots=True)
class SecretRef:
    name: str


@dataclass(frozen=True, slots=True)
class EnvRef:
    name: str


@dataclass(frozen=True, slots=True)
class InputRef:
    name: str


@dataclass(frozen=True, slots=True)
class _Origin:
    directory: str
    chain: tuple[str, ...]
    role: str
    bound: str


@dataclass(frozen=True, slots=True)
class IncludeRef:
    kind: str
    argument: str
    origin: _Origin


@dataclass(frozen=True, slots=True)
class SkippedRef:
    cause: str


_REFS = (SecretRef, EnvRef)
_WITHHELD = object()
_HIDE = (True, None)


class _Skip(Exception):
    """A file (or include) is skipped with one closed cause."""

    def __init__(self, cause: str) -> None:
        super().__init__()
        self.cause = cause


class _SourceFailed(Exception):
    """The whole source fails closed with one closed cause."""

    def __init__(self, cause: str) -> None:
        super().__init__()
        self.cause = cause


class _ItemNotRead(Exception):
    """One item is listed as not read with one closed cause."""

    def __init__(self, cause: str) -> None:
        super().__init__()
        self.cause = cause


class _ParseRefused(Exception):
    """A textless refusal inside the loader (counted as ``parse_error``)."""


class _Undefined(Exception):
    """A blueprint ``!input`` with no substitution (Core: UndefinedSubstitution)."""


_DROPPED = object()


# ---------------------------------------------------------------------------
# The context of one read.


class _Context:
    def __init__(
        self,
        clock: Callable[[], float],
        proc_dir: str,
        loader_cls: type,
    ) -> None:
        self.clock = clock
        self.start = clock()
        self.proc_dir = proc_dir
        self.loader_cls = loader_cls
        self.files = 0
        self.bytes = 0
        self.nodes = 0
        self.composed = 0
        self.ticks = 0
        self.memo: dict[str, bytes] = {}
        self.skipped = dict.fromkeys(FILE_CAUSES, 0)
        self.blueprints: dict[tuple[str, str], Any] = {}
        self.base = ""
        self.real_root = ""
        self.basis: str | None = None
        self.read_paths: list[str] = []
        self.followed = False
        self.skip_causes: set[str] = set()
        # HAMCP-854/862: parts of a path read that add nothing to its value.
        self.unmerged: set[tuple[str, ...]] = set()

    def deadline(self) -> None:
        if self.clock() - self.start > DEADLINE_SECONDS:
            raise _SourceFailed("deadline")

    def tick(self) -> None:
        self.ticks += 1
        if self.ticks % _DEADLINE_EVERY == 0:
            self.deadline()

    def compose(self, count: int = 1) -> None:
        self.composed += count
        if self.composed > MAX_SEARCH_NODES:
            raise _SourceFailed("search_nodes")
        self.tick()

    def skip(self, cause: str) -> None:
        self.skipped[cause] += 1
        self.skip_causes.add(cause)
        _LOGGER.debug("Configuration file skipped: %s", cause)


class _Budget:
    """The node budget of one item walk (and its share of the search total)."""

    __slots__ = ("ctx", "count")

    def __init__(self, ctx: _Context) -> None:
        self.ctx = ctx
        self.count = 0

    def visit(self) -> None:
        self.count += 1
        if self.count > MAX_ITEM_NODES:
            raise _ItemNotRead("item_nodes")
        ctx = self.ctx
        ctx.nodes += 1
        if ctx.nodes > MAX_SEARCH_NODES:
            raise _SourceFailed("search_nodes")
        ctx.tick()


# ---------------------------------------------------------------------------
# The loader: an iterative composer, a bounded flatten_mapping and scalar-only
# marker constructors on SafeLoader's own constructors.

_NO_KEY = object()


class _BodiesLoaderMixin:
    bodies_ctx: _Context
    bodies_origin: _Origin

    def get_single_node(self) -> Any:
        self.get_event()
        document = None
        if not self.check_event(StreamEndEvent):
            document = self._bodies_compose_document()
        if not self.check_event(StreamEndEvent):
            raise _ParseRefused()
        self.get_event()
        return document

    def _bodies_compose_document(self) -> Any:
        self.get_event()
        ctx = self.bodies_ctx
        anchors: dict[str, Any] = {}
        stack: list[list[Any]] = []
        while True:
            if stack and self.check_event(SequenceEndEvent, MappingEndEvent):
                end = self.get_event()
                done = stack.pop()[0]
                done.end_mark = end.end_mark
            elif self.check_event(AliasEvent):
                event = self.get_event()
                if event.anchor not in anchors:
                    raise _ParseRefused()
                done = anchors[event.anchor]
                ctx.compose()
            else:
                event = self.peek_event()
                anchor = event.anchor
                if anchor is not None and anchor in anchors:
                    raise _ParseRefused()
                if len(stack) >= MAX_COMPOSE_DEPTH:
                    raise _ParseRefused()
                ctx.compose()
                if self.check_event(ScalarEvent):
                    event = self.get_event()
                    tag = event.tag
                    if tag is None or tag == "!":
                        tag = self.resolve(ScalarNode, event.value, event.implicit)
                    done = ScalarNode(
                        tag, event.value, event.start_mark, event.end_mark,
                        style=event.style,
                    )
                    if anchor is not None:
                        anchors[anchor] = done
                elif self.check_event(SequenceStartEvent):
                    event = self.get_event()
                    tag = event.tag
                    if tag is None or tag == "!":
                        tag = self.resolve(SequenceNode, None, event.implicit)
                    node = SequenceNode(
                        tag, [], event.start_mark, None, flow_style=event.flow_style
                    )
                    if anchor is not None:
                        anchors[anchor] = node
                    stack.append([node, _NO_KEY])
                    continue
                elif self.check_event(MappingStartEvent):
                    event = self.get_event()
                    tag = event.tag
                    if tag is None or tag == "!":
                        tag = self.resolve(MappingNode, None, event.implicit)
                    node = MappingNode(
                        tag, [], event.start_mark, None, flow_style=event.flow_style
                    )
                    if anchor is not None:
                        anchors[anchor] = node
                    stack.append([node, _NO_KEY])
                    continue
                else:
                    raise _ParseRefused()
            if not stack:
                self.get_event()
                return done
            top = stack[-1]
            parent = top[0]
            if isinstance(parent, SequenceNode):
                parent.value.append(done)
            elif top[1] is _NO_KEY:
                top[1] = done
            else:
                parent.value.append((top[1], done))
                top[1] = _NO_KEY

    def flatten_mapping(self, node: Any, _depth: int = 0) -> None:
        if _depth >= MAX_COMPOSE_DEPTH:
            raise _ParseRefused()
        merge: list[Any] = []
        index = 0
        while index < len(node.value):
            key_node, value_node = node.value[index]
            if key_node.tag == _MERGE_TAG:
                del node.value[index]
                # Each merged mapping is charged before the merge list grows,
                # so a repeated alias meets the node budget and the deadline
                # (compose ticks) while it expands.
                if isinstance(value_node, MappingNode):
                    self.flatten_mapping(value_node, _depth + 1)
                    self.bodies_ctx.compose(len(value_node.value))
                    merge.extend(value_node.value)
                elif isinstance(value_node, SequenceNode):
                    submerge = []
                    for subnode in value_node.value:
                        if not isinstance(subnode, MappingNode):
                            raise _ParseRefused()
                        self.flatten_mapping(subnode, _depth + 1)
                        self.bodies_ctx.compose(len(subnode.value))
                        submerge.append(subnode.value)
                    submerge.reverse()
                    for value in submerge:
                        merge.extend(value)
                else:
                    raise _ParseRefused()
            elif key_node.tag == _VALUE_TAG:
                key_node.tag = _STR_TAG
                index += 1
            else:
                index += 1
        if merge:
            node.value = merge + node.value


def _scalar_argument(node: Any) -> str:
    if not isinstance(node, ScalarNode):
        raise _ParseRefused()
    return node.value


def _construct_secret(loader: Any, node: Any) -> SecretRef:
    return SecretRef(_scalar_argument(node))


def _construct_env_var(loader: Any, node: Any) -> EnvRef:
    parts = _scalar_argument(node).split()
    if not parts:
        raise _ParseRefused()
    return EnvRef(parts[0])


def _construct_input(loader: Any, node: Any) -> InputRef:
    return InputRef(_scalar_argument(node))


def _include_constructor(kind: str) -> Callable[[Any, Any], IncludeRef]:
    def construct(loader: Any, node: Any) -> IncludeRef:
        argument = _scalar_argument(node)
        if not argument:
            raise _ParseRefused()
        return IncludeRef(kind, argument, loader.bodies_origin)

    return construct


_TAGS: tuple[tuple[str, Callable[[Any, Any], Any]], ...] = (
    ("!secret", _construct_secret),
    ("!env_var", _construct_env_var),
    ("!input", _construct_input),
    ("!include", _include_constructor("file")),
    ("!include_dir_list", _include_constructor("dir_list")),
    ("!include_dir_named", _include_constructor("dir_named")),
    ("!include_dir_merge_list", _include_constructor("dir_merge_list")),
    ("!include_dir_merge_named", _include_constructor("dir_merge_named")),
)
_DEFAULT_LOADER_BASE = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_LOADER_CLASSES: dict[type, type] = {}


def _loader_class(base: type) -> type:
    cls = _LOADER_CLASSES.get(base)
    if cls is None:
        cls = type("_BodiesLoader", (_BodiesLoaderMixin, base), {})
        for tag, constructor in _TAGS:
            cls.add_constructor(tag, constructor)
        _LOADER_CLASSES[base] = cls
    return cls


def _parse(ctx: _Context, data: bytes, origin: _Origin) -> Any:
    try:
        text = data.decode("utf-8")
        loader = ctx.loader_cls(text)
        try:
            loader.bodies_ctx = ctx
            loader.bodies_origin = origin
            value = loader.get_single_data()
        finally:
            loader.dispose()
    except (_SourceFailed, _Skip):
        raise
    except Exception:
        raise _Skip("parse_error") from None
    if _has_cycle(ctx, value):
        raise _Skip("alias_cycle")
    return value


def _has_cycle(ctx: _Context, root: Any) -> bool:
    """Three-colour depth-first search over dicts, lists and tuples."""

    state: dict[int, bool] = {}  # False: on the path; True: finished.
    if type(root) not in (dict, list, tuple):
        return False
    stack: list[tuple[Any, bool]] = [(root, False)]
    while stack:
        node, leaving = stack.pop()
        key = id(node)
        if leaving:
            state[key] = True
            continue
        seen = state.get(key)
        if seen is False:
            return True
        if seen:
            continue
        state[key] = False
        stack.append((node, True))
        children = node.values() if type(node) is dict else node
        for child in children:
            ctx.tick()
            if type(child) in (dict, list, tuple):
                if state.get(id(child)) is False:
                    return True
                stack.append((child, False))
    return False


# ---------------------------------------------------------------------------
# Files: confinement, the deny floor, opening and reading.


def _inside(path: str, bound: str) -> bool:
    return path == bound or path.startswith(bound.rstrip(os.sep) + os.sep)


def _floor_denies(segments: list[str], role: str, *, written: bool) -> bool:
    allowance = _ROLE_ALLOWANCE.get(role)
    lowered = [
        segment.lower()
        for segment in segments
        if not (written and segment in ("", ".", ".."))
    ]
    for segment in lowered:
        if segment.startswith(".") or (
            segment in _L2_SEGMENTS and segment != allowance
        ):
            return True
    last = lowered[-1] if lowered else ""
    return last in _L2_BASENAMES or any(
        pattern.fullmatch(last) for pattern in _L2_BASENAME_PATTERNS
    )


def _floor(ctx: _Context, written_arg: str, resolved: str, role: str) -> bool:
    return _floor_denies(written_arg.split("/"), role, written=True) or _floor_denies(
        os.path.relpath(resolved, ctx.real_root).split(os.sep), role, written=False
    )


def _open_checked(ctx: _Context, resolved: str) -> tuple[int, os.stat_result]:
    try:
        fd = os.open(
            resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        )
    except FileNotFoundError:
        raise _Skip("missing") from None
    except OSError:
        raise _Skip("open_refused") from None
    try:
        try:
            status = os.fstat(fd)
            link = os.readlink(f"{ctx.proc_dir}/{fd}")
        except OSError:
            raise _Skip("open_refused") from None
        if not stat.S_ISREG(status.st_mode) or link != resolved:
            raise _Skip("open_refused")
    except BaseException:
        os.close(fd)
        raise
    return fd, status


def _read(ctx: _Context, resolved: str) -> bytes:
    fd, status = _open_checked(ctx, resolved)
    try:
        if status.st_size > MAX_FILE_BYTES:
            raise _Skip("too_large")
        chunks: list[bytes] = []
        total = 0
        while total <= MAX_FILE_BYTES:
            try:
                chunk = os.read(fd, min(_READ_CHUNK, MAX_FILE_BYTES + 1 - total))
            except OSError:
                raise _Skip("open_refused") from None
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_FILE_BYTES:
            raise _Skip("too_large")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _admit(
    ctx: _Context,
    written_full: str,
    written_arg: str,
    chain: tuple[str, ...],
    role: str,
    bound: str,
    exts: tuple[str, ...],
) -> str:
    """The refusals before any open; returns the resolved path."""
    if len(chain) > MAX_INCLUDE_DEPTH:
        raise _Skip("include_depth")
    if os.path.basename(written_full).lower() in SECRETS_BASENAMES:
        raise _Skip("secrets_name")
    resolved = os.path.realpath(written_full)
    if not _inside(resolved, bound):
        raise _Skip("outside_root")
    if os.path.basename(resolved).lower() in SECRETS_BASENAMES:
        raise _Skip("secrets_name")
    if not (written_full.endswith(exts) and resolved.endswith(exts)):
        raise _Skip("extension")
    if _floor(ctx, written_arg, resolved, role):
        raise _Skip("deny_floor")
    if resolved in chain:
        raise _Skip("include_cycle")
    return resolved


def _load_file(
    ctx: _Context,
    written_full: str,
    written_arg: str,
    chain: tuple[str, ...],
    role: str,
    bound: str,
    exts: tuple[str, ...],
) -> Any:
    resolved = _admit(ctx, written_full, written_arg, chain, role, bound, exts)
    ctx.deadline()
    data = ctx.memo.get(resolved)
    if data is None:
        data = _read(ctx, resolved)
        ctx.memo[resolved] = data
    ctx.files += 1
    ctx.bytes += len(data)
    if ctx.files > MAX_FILES:
        raise _SourceFailed("search_files")
    if ctx.bytes > MAX_SEARCH_BYTES:
        raise _SourceFailed("search_bytes")
    ctx.read_paths.append(os.path.relpath(resolved, ctx.real_root))
    if chain:
        ctx.followed = True
    origin = _Origin(os.path.dirname(written_full), chain + (resolved,), role, bound)
    return _parse(ctx, data, origin)


# ---------------------------------------------------------------------------
# Includes.


def _load_include(ctx: _Context, ref: IncludeRef, role: str) -> Any:
    origin = ref.origin
    if ref.kind == "file":
        value = _load_file(
            ctx,
            os.path.join(origin.directory, ref.argument),
            ref.argument,
            origin.chain,
            role,
            origin.bound,
            _INCLUDE_EXTS,
        )
        return {} if value is None else value
    location = os.path.join(origin.directory, ref.argument)
    if os.path.basename(os.path.normpath(location)).lower() in SECRETS_BASENAMES:
        raise _Skip("secrets_name")
    real_location = os.path.realpath(location)
    if not _inside(real_location, origin.bound):
        raise _Skip("outside_root")
    if _floor(ctx, ref.argument, real_location, role):
        raise _Skip("deny_floor")
    named = ref.kind in ("dir_named", "dir_merge_named")
    result: Any = {} if named else []
    if not os.path.isdir(real_location):
        return result
    for root, dirs, files in os.walk(location, topdown=True, followlinks=False):
        ctx.deadline()
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        for basename in sorted(files):
            if basename.startswith(".") or not fnmatch.fnmatchcase(basename, "*.yaml"):
                continue
            path = os.path.join(root, basename)
            merges = ref.kind in ("dir_merge_list", "dir_merge_named")
            if merges and basename == _SECRET_YAML:
                ctx.unmerged.add(("file", path))
            if basename == _SECRET_YAML:
                continue
            ctx.deadline()
            try:
                loaded = _load_file(
                    ctx,
                    path,
                    os.path.join(ref.argument, os.path.relpath(path, location)),
                    origin.chain,
                    role,
                    origin.bound,
                    _WALK_EXTS,
                )
            except _Skip as skip:
                ctx.skip(skip.cause)
                continue
            loaded = _shallow(ctx, loaded, role)
            if type(loaded) is SkippedRef:
                continue
            if merges and type(loaded) in _REFS:
                ctx.unmerged.add(("file", path))
            if ref.kind == "dir_list":
                if loaded is not None:
                    result.append(loaded)
            elif ref.kind == "dir_named":
                result[os.path.splitext(basename)[0]] = {} if loaded is None else loaded
            elif ref.kind == "dir_merge_list":
                if type(loaded) is list:
                    result.extend(loaded)
            elif type(loaded) is dict:
                result.update(loaded)
    return result


def _shallow(ctx: _Context, value: Any, role: str | None = None) -> Any:
    while type(value) is IncludeRef:
        ctx.tick()
        try:
            value = _load_include(ctx, value, role or value.origin.role)
        except _Skip as skip:
            ctx.skip(skip.cause)
            return SkippedRef(skip.cause)
    return value


def _resolve_deep(ctx: _Context, value: Any, role: str | None) -> Any:
    root = _shallow(ctx, value, role)
    seen: set[int] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if type(node) is dict:
            if id(node) in seen:
                continue
            seen.add(id(node))
            for key, child in list(node.items()):
                ctx.tick()
                if type(child) is IncludeRef:
                    child = _shallow(ctx, child, role)
                    node[key] = child
                stack.append(child)
        elif type(node) is list:
            if id(node) in seen:
                continue
            seen.add(id(node))
            for index, child in enumerate(node):
                ctx.tick()
                if type(child) is IncludeRef:
                    child = _shallow(ctx, child, role)
                    node[index] = child
                stack.append(child)
    return root


def _clean(domain: str, value: Any) -> Any:
    if type(value) is list:
        items = [item for item in value if type(item) is not SkippedRef]
        if domain == "script":
            items = [
                {k: v for k, v in item.items() if type(v) is not SkippedRef}
                if type(item) is dict
                else item
                for item in items
            ]
        return items
    if domain == "script" and type(value) is dict:
        return {k: v for k, v in value.items() if type(v) is not SkippedRef}
    return value


# ---------------------------------------------------------------------------
# Core configuration helpers.


def _domain_key(key: Any) -> str | None:
    if not isinstance(key, str):
        return None
    parts = key.partition(" ")
    domain = parts[0] if parts[2].strip(" ") else key
    if not domain or domain.strip(" ") != domain:
        return None
    return domain


def _ensure_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _remove_falsy(value: list[Any]) -> list[Any]:
    return [item for item in value if item]


def _per_platform(config: dict[Any, Any], domain: str) -> list[Any]:
    items: list[Any] = []
    for key in config:
        if _domain_key(key) != domain:
            continue
        platform_config = config[key]
        if not platform_config:
            continue
        if not isinstance(platform_config, list):
            platform_config = [platform_config]
        items.extend(platform_config)
    return items


def _recursive_merge(ctx: _Context, conf: dict[Any, Any], package: dict[Any, Any]) -> Any:
    duplicate_key = None
    for key, pack_conf in package.items():
        ctx.tick()
        if isinstance(pack_conf, dict):
            if not pack_conf:
                continue
            conf[key] = conf.get(key, {})
            duplicate_key = _recursive_merge(ctx, conf[key], pack_conf)
        elif isinstance(pack_conf, list):
            conf[key] = _remove_falsy(
                _ensure_list(conf.get(key)) + _ensure_list(pack_conf)
            )
        else:
            if conf.get(key) is not None:
                return key
            conf[key] = pack_conf
    return duplicate_key


def _merge_packages(ctx: _Context, config: dict[Any, Any], packages: dict[Any, Any]) -> None:
    for name in list(packages):
        value = _shallow(ctx, packages[name], "package")
        if type(value) is SkippedRef:
            del packages[name]
            continue
        packages[name] = value
    if any(name is None for name in packages) or any(
        type(value) not in (dict, list) for value in packages.values()
    ):
        return
    for name, package in packages.items():
        ctx.tick()
        if type(package) is not dict or isinstance(name, _REFS + (IncludeRef, SkippedRef)):
            continue
        if not _SLUG.fullmatch(str(name)):
            continue
        for comp_name in list(package):
            domain = _domain_key(comp_name)
            if domain not in _DOMAINS:
                continue
            value = _resolve_deep(ctx, package[comp_name], "package")
            if type(value) is SkippedRef:
                del package[comp_name]
                continue
            package[comp_name] = _clean(domain, value)
        if any(comp is None for comp in package) or any(
            not (value is None or type(value) in (dict, list, IncludeRef))
            for value in package.values()
        ):
            continue
        for comp_name, comp_conf in package.items():
            if comp_name == "homeassistant":
                continue
            domain = _domain_key(comp_name)
            if domain == "automation":
                config[comp_name] = _remove_falsy(
                    _ensure_list(config.get(comp_name)) + _ensure_list(comp_conf)
                )
            elif domain == "script":
                if comp_conf is None:
                    comp_conf = {}
                if type(comp_conf) is not dict:
                    continue
                if config.get(comp_name) is None:
                    config[comp_name] = {}
                if type(config[comp_name]) is not dict:
                    continue
                try:
                    _recursive_merge(ctx, config[comp_name], comp_conf)
                except (AttributeError, TypeError, RecursionError):
                    raise _SourceFailed("package_merge") from None


# ---------------------------------------------------------------------------
# The root.


def _probe_root(ctx: _Context, bases: tuple[tuple[str, str], ...]) -> None:
    for base, basis in bases:
        real = os.path.realpath(base)
        if not os.path.isdir(real):
            continue
        # The same refusals as every other file, before the open; a refused
        # root file is never opened, and the next base is tried.
        ctx.real_root = real
        try:
            resolved = _admit(
                ctx, os.path.join(base, ROOT_FILE), ROOT_FILE, (), "config", real, _WALK_EXTS
            )
            fd, _status = _open_checked(ctx, resolved)
        except _Skip:
            continue
        os.close(fd)
        ctx.base, ctx.basis = base, basis
        return
    ctx.real_root = ""
    raise _SourceFailed("mount_unavailable")


def _load_root(ctx: _Context) -> dict[Any, Any]:
    try:
        config = _load_file(
            ctx,
            os.path.join(ctx.base, ROOT_FILE),
            ROOT_FILE,
            (),
            "config",
            ctx.real_root,
            _WALK_EXTS,
        )
    except _Skip as skip:
        raise _SourceFailed(skip.cause) from None
    config = _shallow(ctx, config)
    if type(config) is SkippedRef:
        raise _SourceFailed(config.cause)
    if config is None:
        config = {}
    if type(config) is not dict:
        raise _SourceFailed("root_not_mapping")
    for key in list(config):
        domain = _domain_key(key)
        if key != "homeassistant" and domain not in _DOMAINS:
            continue
        value = _shallow(ctx, config[key])
        if type(value) is SkippedRef:
            del config[key]
            continue
        value = value or {}
        if domain in _DOMAINS:
            value = _clean(domain, _resolve_deep(ctx, value, None))
        config[key] = value
    core = config.get("homeassistant", {})
    if type(core) is dict:
        packages = _shallow(ctx, core.get("packages", {}), "package")
        if type(packages) is dict:
            _merge_packages(ctx, config, packages)
    return config


# ---------------------------------------------------------------------------
# Rule K and the corpus walker: the only path from a value to the corpus.


class _RuleK:
    """The configuration read's path rules and screen for one search."""

    def __init__(self, known_secrets: tuple[str, ...]) -> None:
        self.known_secrets = tuple(known_secrets)
        self._facts: dict[tuple[str, ...], tuple[int | None, bool]] = {}
        self._keys: dict[tuple[str, tuple[str, ...]], bool] = {}
        self._strings: dict[tuple[str, str, tuple[str, ...]], bool] = {}
        self._context: dict[str, str] = {}

    def context(self, key_text: str) -> str:
        canonical = self._context.get(key_text)
        if canonical is None:
            canonical = context_key(key_text)
            if len(self._context) < _CACHE_CAP:
                self._context[key_text] = canonical
        return canonical

    def _path_facts(self, cpath: tuple[str, ...]) -> tuple[int | None, bool]:
        facts = self._facts.get(cpath)
        if facts is None:
            k_index = None
            normalized: list[str] = []
            for index, canonical in enumerate(cpath):
                key = normalize_key(canonical)
                if (
                    is_credential_key(canonical)
                    or key_category(key, tuple(normalized)) is not None
                    or key in _PIN_KEYS
                ):
                    k_index = index
                    break
                normalized.append(key)
            connection = any(is_connection_key(key) for key in cpath)
            facts = (k_index, connection)
            if len(self._facts) < _CACHE_CAP:
                self._facts[cpath] = facts
        return facts

    def _key_kept(self, key_text: str, cpath: tuple[str, ...]) -> bool:
        cache_key = (key_text, cpath)
        kept = self._keys.get(cache_key)
        if kept is None:
            kept = screen(key_text, self.known_secrets, position="key", path=cpath).kept
            if len(self._keys) < _CACHE_CAP:
                self._keys[cache_key] = kept
        return kept

    def _identity_kept(self, text: str) -> bool:
        """HAMCP-598 (D17): an automation or script id or alias is shown unless
        the global sanitizer changes it (a known secret, a credential pattern
        or a marker collision). A credential word in the text is
        not a reason to withhold it: list_automations and
        get_automation_config return the same id and alias under the same
        standard, and ha-mcp withholds secret values, not words."""

        result = sanitize_untrusted_data(text, known_secrets=self.known_secrets)
        return not result.failed_closed and result.value == text

    def _ref_name(self, node: Any, cpath: tuple[str, ...]) -> tuple[bool, Any]:
        name = None
        if type(node) is SecretRef:
            if SECRET_REFERENCE_NAME.fullmatch(node.name):
                name = node.name
        elif type(node) is EnvRef:
            if ENV_VAR_REFERENCE_NAME.fullmatch(node.name):
                name = node.name
        else:
            match = _mint_match(node)
            if match is not None:
                name = match[1]
        if name is None:
            return _HIDE
        if screen(name, self.known_secrets, position="reference_name", path=cpath).kept:
            return False, name
        return _HIDE

    def withheld(
        self, node: Any, cpath: tuple[str, ...], depth: int, position: str
    ) -> tuple[bool, Any]:
        """(withheld, shown) for one node at its canonical path."""

        if node is _WITHHELD:
            return _HIDE
        k_index, connection = self._path_facts(cpath)
        kind = type(node)
        if k_index is not None:
            if k_index == len(cpath) - 1 and (
                kind in _REFS or (kind is str and _mint_match(node) is not None)
            ):
                return self._ref_name(node, cpath)
            return _HIDE
        if kind in _REFS:
            return self._ref_name(node, cpath)
        if kind is dict:
            if frozenset(node) in _COLLISION_KEY_SETS or connection:
                return _HIDE
            for key in node:
                if type(key) not in (str, type(None), bool, int, float):
                    return _HIDE
                if not self._key_kept(str(key), cpath):
                    return _HIDE
            if node and depth >= MAX_DEPTH:
                return _HIDE
            return False, node
        if kind is list:
            if connection or (node and depth >= MAX_DEPTH):
                return _HIDE
            return False, node
        if kind is str:
            if _mint_match(node) is not None:
                return self._ref_name(node, cpath)
            if reference_like(node):
                return _HIDE
            if not _INCLUDE.fullmatch(node) and _INCLUDE_LIKE.match(node):
                return _HIDE
            cache_key = (node, position, cpath)
            kept = self._strings.get(cache_key)
            if kept is None:
                if position == _IDENTITY:
                    kept = self._identity_kept(node)
                else:
                    kept = screen(
                        node, self.known_secrets, position=position, path=cpath
                    ).kept
                if len(self._strings) < _CACHE_CAP:
                    self._strings[cache_key] = kept
            return (False, node) if kept else _HIDE
        if connection:
            return _HIDE
        if node is None or kind in (bool, int, float):
            return False, node
        return _HIDE


def _mint_match(text: str) -> Any:
    return (
        _SECRET_REF.fullmatch(text)
        or _ENV_REF.fullmatch(text)
        or _ENV_REF_DEFAULT.fullmatch(text)
    )


# The position of an item's own id or alias (HAMCP-598): every other string of
# a body keeps the full screen.
_IDENTITY = "identity"

_CORPUS = "corpus"
_PREFILTER = "prefilter"


def _walk(
    rule: _RuleK,
    budget: _Budget,
    root: Any,
    cpath: tuple[str, ...],
    mode: str,
) -> Any:
    """The corpus (or the prefiltered tree) of one item, iteratively.

    Corpus mode: a withheld node is None, a mapping keeps its string keys, the
    values of its other keys follow it in a list, and a scalar is shown as
    rule K returns it. Prefilter mode: a withheld node is the withheld
    sentinel, every key is kept, and a scalar is the original node, so it is
    checked again where it is substituted.
    """

    corpus = mode == _CORPUS
    holder: list[Any] = [None]
    stack: list[tuple[Any, Any, Any, tuple[str, ...], int, str]] = [
        (root, holder, 0, cpath, 2, "value")
    ]
    while stack:
        node, parent, slot, path, depth, position = stack.pop()
        budget.visit()
        withheld, shown = rule.withheld(node, path, depth, position)
        if withheld:
            parent[slot] = None if corpus else _WITHHELD
            continue
        kind = type(shown)
        if kind is dict:
            out: dict[Any, Any] = {}
            extra: list[tuple[Any, tuple[str, ...]]] = []
            for key, child in shown.items():
                child_path = path + (rule.context(str(key)),)
                if corpus and type(key) is not str:
                    extra.append((child, child_path))
                    continue
                out[key] = None
                stack.append((child, out, key, child_path, depth + 1, "value"))
            if extra:
                holder_list: list[Any] = [out] + [None] * len(extra)
                for index, (child, child_path) in enumerate(extra, 1):
                    stack.append(
                        (child, holder_list, index, child_path, depth + 1, "value")
                    )
                parent[slot] = holder_list
            else:
                parent[slot] = out
        elif kind is list:
            items: list[Any] = [None] * len(shown)
            for index, child in enumerate(shown):
                stack.append((child, items, index, path, depth + 1, "list_item"))
            parent[slot] = items
        else:
            parent[slot] = shown if corpus else node
    return holder[0]


def _dig(tree: Any, keys: tuple[str, ...]) -> Any:
    for key in keys:
        if type(tree) is not dict or key not in tree:
            return _WITHHELD
        tree = tree[key]
        if tree is _WITHHELD:
            return _WITHHELD
    return tree


def _display(
    rule: _RuleK, item: Any, key: str, cpath: tuple[str, ...]
) -> tuple[str | None, str]:
    if type(item) is not dict or key not in item:
        return None, "absent"
    value = item[key]
    if type(value) in _REFS:
        return None, "withheld"
    withheld, shown = rule.withheld(value, cpath + (rule.context(key),), 3, _IDENTITY)
    if withheld or type(shown) in (dict, list):
        return None, "withheld"
    return str(shown), "shown"


def _prescan(ctx: _Context, item: Any) -> None:
    """A skipped (or unresolved) include anywhere in the item: not read."""

    budget = _Budget(ctx)
    seen: set[int] = set()
    stack = [item]
    while stack:
        node = stack.pop()
        kind = type(node)
        if kind is SkippedRef or kind is IncludeRef:
            raise _ItemNotRead("skipped_include")
        if kind in (dict, list, tuple):
            if id(node) in seen:
                continue
            seen.add(id(node))
            budget.visit()
            if kind is dict:
                stack.extend(node.keys())
                stack.extend(node.values())
            else:
                stack.extend(node)


# ---------------------------------------------------------------------------
# Blueprints.


def _valid_condition(condition: Any) -> bool:
    if type(condition) is not dict or not isinstance(condition.get("field"), str):
        return False
    keys = set(condition)
    operator = condition.get("operator")
    if "operator" not in condition or operator in ("eq", "not_eq"):
        return (
            keys <= {"field", "operator", "value"}
            and "value" in condition
            and isinstance(condition["value"], (str, int, float, bool))
        )
    if operator in ("in", "not_in"):
        value = condition.get("value")
        return (
            keys <= {"field", "operator", "value"}
            and type(value) is list
            and all(isinstance(item, (str, int, float, bool)) for item in value)
        )
    if operator in ("exists", "not_exists"):
        return keys <= {"field", "operator"}
    return False


def _valid_visible(visible: Any) -> bool:
    if isinstance(visible, bool) or _valid_condition(visible):
        return True
    return type(visible) is list and all(_valid_condition(item) for item in visible)


def _valid_str_fields(value: dict[Any, Any], fields: tuple[str, ...]) -> bool:
    return all(field not in value or isinstance(value[field], str) for field in fields)


def _valid_input(value: Any) -> dict[Any, Any] | None:
    if type(value) is not dict:
        return None
    if not set(value) <= {"name", "description", "default", "selector", "visible"}:
        return None
    if not _valid_str_fields(value, ("name", "description")):
        return None
    if "visible" in value and not _valid_visible(value["visible"]):
        return None
    return dict(value)


def _valid_section(value: Any) -> dict[Any, Any] | None:
    if type(value) is not dict:
        return None
    allowed = {"name", "icon", "description", "collapsed", "visible", "input"}
    if not set(value) <= allowed:
        return None
    if not _valid_str_fields(value, ("name", "icon", "description")):
        return None
    if "collapsed" in value and not isinstance(value["collapsed"], bool):
        return None
    if "visible" in value and not _valid_visible(value["visible"]):
        return None
    inputs = value.get("input", {})
    if type(inputs) is not dict:
        return None
    validated: dict[Any, Any] = {}
    for name, item in inputs.items():
        if not isinstance(name, str):
            return None
        if item is None:
            validated[name] = None
            continue
        checked = _valid_input(item)
        if checked is None:
            return None
        validated[name] = checked
    out = dict(value)
    out["input"] = validated
    return out


def _valid_version(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    parts = value.split(".")
    if len(parts) != 3:
        return False
    try:
        [int(part) for part in parts]
    except ValueError:
        return False
    return True


def _unique_inputs(inputs: dict[Any, Any]) -> bool:
    all_inputs: set[Any] = set()
    for key, value in inputs.items():
        if value and "input" in value:
            for name in value["input"]:
                if name in all_inputs:
                    return False
                all_inputs.add(name)
        else:
            if key in all_inputs:
                return False
            all_inputs.add(key)
    return True


def _validate_blueprint(data: dict[Any, Any]) -> dict[Any, Any] | None:
    """BLUEPRINT_SCHEMA on a copy; None when Core's schema would refuse it."""

    meta = data.get("blueprint")
    if "blueprint" not in data or type(meta) is not dict:
        return None
    allowed = {
        "name", "description", "domain", "source_url", "author", "homeassistant",
        "input",
    }
    if not set(meta) <= allowed:
        return None
    if not (isinstance(meta.get("name"), str) and isinstance(meta.get("domain"), str)):
        return None
    if not _valid_str_fields(meta, ("description", "author")):
        return None
    out_meta = dict(meta)
    if "homeassistant" in meta:
        core = meta["homeassistant"]
        if type(core) is not dict or not set(core) <= {"min_version"}:
            return None
        if "min_version" in core and not _valid_version(core["min_version"]):
            return None
        out_meta["homeassistant"] = dict(core)
    inputs = meta.get("input", {})
    if type(inputs) is not dict:
        return None
    validated: dict[Any, Any] = {}
    for name, value in inputs.items():
        if not isinstance(name, str):
            return None
        if value is None:
            validated[name] = None
            continue
        checked = _valid_input(value)
        if checked is None:
            checked = _valid_section(value)
        if checked is None:
            return None
        validated[name] = checked
    if not _unique_inputs(validated):
        return None
    out_meta["input"] = validated
    out = dict(data)
    out["blueprint"] = out_meta
    return out


def _combine_visible(*options: Any) -> Any:
    conditions: list[Any] = []
    for visible in options:
        if visible is None or visible is True:
            continue
        if visible is False:
            return False
        conditions.extend(visible if isinstance(visible, list) else [visible])
    return conditions


def _evaluate_condition(
    condition: dict[str, Any], data: dict[Any, Any], withheld: Callable[[str], bool]
) -> bool:
    actual = data.get(condition["field"])
    if type(actual) in _REFS:
        raise _ItemNotRead("blueprint_refused")
    if condition["field"] in data and withheld(condition["field"]):
        raise _ItemNotRead("blueprint_refused")
    operator = condition.get("operator", "eq")
    if operator == "eq":
        return condition["value"] == actual
    if operator == "not_eq":
        return condition["value"] != actual
    if operator == "in":
        return actual in condition["value"]
    if operator == "not_in":
        return actual not in condition["value"]
    if operator == "exists":
        return actual not in (None, "")
    return actual in (None, "")


def _is_field_visible(
    visible: Any, data: dict[Any, Any], withheld: Callable[[str], bool]
) -> bool:
    if visible is True:
        return True
    if visible is False:
        return False
    conditions = visible if isinstance(visible, list) else [visible]
    return all(_evaluate_condition(condition, data, withheld) for condition in conditions)


def _get_hidden_fields(
    visible_by_field: dict[str, Any], data: dict[Any, Any], withheld: Callable[[str], bool]
) -> set[str]:
    values = dict(data)
    hidden: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, visible in visible_by_field.items():
            if name not in hidden and not _is_field_visible(visible, values, withheld):
                hidden.add(name)
                values.pop(name, None)
                changed = True
    return hidden


class _Blueprint:
    """One validated blueprint file of one search."""

    def __init__(self, data: dict[Any, Any]) -> None:
        self.data = data
        self.inputs: dict[str, Any] = {}
        self.default_paths: dict[str, tuple[str, ...]] = {}
        self.declarations: list[tuple[str, ...]] = []
        for key, value in data["blueprint"]["input"].items():
            if value and "visible" in value:
                self.declarations.append(("blueprint", "input", key, "visible"))
            if value and "input" in value:
                for name, item in value["input"].items():
                    if item and "visible" in item:
                        self.declarations.append(
                            ("blueprint", "input", key, "input", name, "visible")
                        )
                    self.inputs[name] = item
                    self.default_paths[name] = (
                        "blueprint", "input", key, "input", name, "default",
                    )
            else:
                self.inputs[key] = value
                self.default_paths[key] = ("blueprint", "input", key, "default")
        self.visibility = self.visibility_with({})
        self._prefiltered: Any = None
        self._prefilter_cause: str | None = None
        self._withheld_declarations: tuple[tuple[str, ...], ...] | None = None

    def visibility_with(self, forced: dict[tuple[str, ...], bool]) -> dict[str, Any]:
        """Each input's visibility, a declaration in ``forced`` taken as given."""

        def declared(path: tuple[str, ...], holder: Any) -> Any:
            return forced[path] if path in forced else (holder or {}).get("visible")

        visibility: dict[str, Any] = {}
        for key, value in self.data["blueprint"]["input"].items():
            section = declared(("blueprint", "input", key, "visible"), value)
            if value and "input" in value:
                for name, item in value["input"].items():
                    visibility[name] = _combine_visible(
                        section,
                        declared(("blueprint", "input", key, "input", name, "visible"), item),
                    )
            else:
                visibility[key] = _combine_visible(section)
        return visibility

    def declared_fields(self, path: tuple[str, ...]) -> tuple[str, ...]:
        """The inputs a visibility declaration, as written, reads."""

        declared = _dig(self.data, path)
        if type(declared) is bool:
            return ()
        conditions = declared if isinstance(declared, list) else [declared]
        return tuple(condition["field"] for condition in conditions)

    def prefiltered(self, ctx: _Context, rule: _RuleK) -> Any:
        if self._prefiltered is None and self._prefilter_cause is None:
            try:
                self._prefiltered = _walk(rule, _Budget(ctx), self.data, (), _PREFILTER)
            except _ItemNotRead as exc:
                self._prefilter_cause = exc.cause
        if self._prefilter_cause is not None:
            raise _ItemNotRead(self._prefilter_cause)
        return self._prefiltered

    def withheld_declarations(self, ctx: _Context, rule: _RuleK) -> tuple[tuple[str, ...], ...]:
        # The visibility declarations rule K does not show as written (Q29 c).
        # The prefiltered tree marks what is withheld from the file's root down
        # and keeps each scalar as written, so a declaration is then shown
        # (corpus mode) at its path and compared with the declaration as
        # written.
        if self._withheld_declarations is None:
            prefiltered = self.prefiltered(ctx, rule)
            self._withheld_declarations = tuple(
                path
                for path in self.declarations
                if _walk(
                    rule,
                    _Budget(ctx),
                    _dig(prefiltered, path),
                    tuple(rule.context(str(key)) for key in path),
                    _CORPUS,
                )
                != _dig(self.data, path)
            )
        return self._withheld_declarations


_MINIMAL = "minimal"
_REFUSED = "refused"


def _scan_blueprint(ctx: _Context, data: Any) -> tuple[bool, set[str], bool]:
    """(any !secret, skipped include causes, any !env_var in metadata)."""

    secret = False
    causes: set[str] = set()
    env_in_meta = False
    meta = data.get("blueprint") if type(data) is dict else None
    for root, in_meta in ((data, False), (meta, True)):
        seen: set[int] = set()
        stack = [root]
        while stack:
            node = stack.pop()
            ctx.tick()
            kind = type(node)
            if kind is SecretRef:
                secret = True
            elif kind is EnvRef:
                env_in_meta = env_in_meta or in_meta
            elif kind is SkippedRef:
                causes.add(node.cause)
            elif kind in (dict, list, tuple):
                if id(node) in seen:
                    continue
                seen.add(id(node))
                if kind is dict:
                    stack.extend(node.keys())
                    stack.extend(node.values())
                else:
                    stack.extend(node)
    return secret, causes, env_in_meta


def _extract_inputs(ctx: _Context, data: Any) -> set[str]:
    found: set[str] = set()
    seen: set[int] = set()
    stack = [data]
    while stack:
        node = stack.pop()
        ctx.tick()
        if type(node) is InputRef:
            found.add(node.name)
        elif type(node) in (dict, list):
            if id(node) in seen:
                continue
            seen.add(id(node))
            stack.extend(node.values() if type(node) is dict else node)
    return found


def _load_blueprint(ctx: _Context, domain: str, path: str) -> Any:
    bound = os.path.realpath(os.path.join(ctx.real_root, "blueprints", domain))
    if not _inside(bound, ctx.real_root):
        return _REFUSED
    try:
        data = _load_file(
            ctx,
            os.path.join(ctx.base, "blueprints", domain, path),
            "/".join(("blueprints", domain, path)),
            (),
            "blueprint",
            bound,
            _WALK_EXTS,
        )
    except _Skip as skip:
        ctx.skip(skip.cause)
        return _MINIMAL if skip.cause in _BLUEPRINT_MINIMAL_CAUSES else _REFUSED
    data = _resolve_deep(ctx, data, "blueprint")
    secret, causes, env_in_meta = _scan_blueprint(ctx, data)
    if secret or causes & _BLUEPRINT_MINIMAL_CAUSES:
        return _MINIMAL
    if causes:
        return _REFUSED
    if type(data) is not dict:
        return _MINIMAL
    if env_in_meta:
        return _REFUSED
    if domain == "automation":
        data = dict(data)
        for old, new in _RENAMES:
            if old in data:
                if new in data:
                    return _MINIMAL
                data[new] = data.pop(old)
    validated = _validate_blueprint(data)
    if validated is None or validated["blueprint"]["domain"] != domain:
        return _MINIMAL
    blueprint = _Blueprint(validated)
    if not _extract_inputs(ctx, validated) <= set(blueprint.inputs):
        return _MINIMAL
    return blueprint


def _get_blueprint(ctx: _Context, domain: str, path: str) -> Any:
    key = (domain, path)
    if key not in ctx.blueprints:
        ctx.blueprints[key] = _load_blueprint(ctx, domain, path)
    return ctx.blueprints[key]


def _substitute(budget: _Budget, obj: Any, values: dict[Any, Any]) -> Any:
    holder: list[Any] = [None]
    stack: list[tuple[Any, Any, Any]] = [(obj, holder, 0)]
    while stack:
        node, parent, slot = stack.pop()
        budget.visit()
        kind = type(node)
        if kind is InputRef:
            if node.name not in values:
                raise _Undefined()
            parent[slot] = values[node.name]
        elif kind is list:
            items: list[Any] = [None] * len(node)
            parent[slot] = items
            stack.extend((child, items, index) for index, child in enumerate(node))
        elif kind is dict:
            out = dict.fromkeys(node)
            parent[slot] = out
            stack.extend((child, out, key) for key, child in node.items())
        else:
            parent[slot] = node
    return holder[0]


@dataclass(frozen=True, slots=True)
class _Substituted:
    raw: dict[Any, Any]
    filtered: dict[Any, Any]


def _identical(first: Any, second: Any) -> bool:
    """Equal in value and type throughout (``1`` and ``True`` differ)."""

    if type(first) is not type(second):
        return False
    if type(first) is _Substituted:
        return _identical(first.raw, second.raw) and _identical(first.filtered, second.filtered)
    if type(first) is dict:
        return first.keys() == second.keys() and all(
            _identical(value, second[key]) for key, value in first.items()
        )
    if type(first) in (list, tuple):
        return len(first) == len(second) and all(map(_identical, first, second))
    if type(first) is float and first != first:
        # NaN is not equal to itself, yet two NaNs are the same value here.
        return second != second
    return bool(first == second)


def _instance(
    ctx: _Context,
    rule: _RuleK,
    item: dict[Any, Any],
    domain: str,
    base: tuple[str, ...],
) -> Any:
    """A blueprint instance: _DROPPED, None (minimal) or _Substituted.

    Raises _ItemNotRead("blueprint_refused") when the outcome depends on a
    value this read may not resolve or a file it may not read.
    """

    instance = dict(item)
    if domain == "automation":
        for old, new in _RENAMES:
            if old in instance:
                if new in instance:
                    return _DROPPED
                instance[new] = instance.pop(old)
    use = instance["use_blueprint"]
    if type(use) is dict:
        if any(type(key) in _REFS for key in use) or type(use.get("path")) in _REFS:
            raise _ItemNotRead("blueprint_refused")
        if type(use.get("input")) is dict and any(
            type(key) in _REFS for key in use["input"]
        ):
            raise _ItemNotRead("blueprint_refused")
    if type(use) is not dict or not set(use) <= {"path", "input"}:
        return None
    path = use.get("path")
    if (
        not isinstance(path, str)
        or _RE_SANITIZE_PATH.sub("", path) != path
        or not path.endswith(".yaml")
    ):
        return None
    inputs = use.get("input", {})
    if type(inputs) is not dict or not all(isinstance(key, str) for key in inputs):
        return None
    validated_use = dict(use)
    validated_use["input"] = dict(inputs)
    instance["use_blueprint"] = validated_use

    blueprint = _get_blueprint(ctx, domain, path)
    if blueprint is _REFUSED:
        raise _ItemNotRead("blueprint_refused")
    if blueprint is _MINIMAL:
        return None
    withheld_declarations = (
        blueprint.withheld_declarations(ctx, rule) if blueprint.declarations else ()
    )
    if len(withheld_declarations) > MAX_WITHHELD_DECLARATIONS:
        raise _ItemNotRead("blueprint_refused")
    # A fixed truth stands for the declaration at every evaluation only while
    # the inputs it reads cannot be hidden (and so dropped) in between; a
    # declaration that reads an input the combined visibility can hide (its
    # own declaration other than `true`, or a section condition) is refused,
    # from the blueprint alone. `visible: true` is not hideable.
    if any(
        blueprint.visibility.get(field, []) != []
        for declared in withheld_declarations
        for field in blueprint.declared_fields(declared)
    ):
        raise _ItemNotRead("blueprint_refused")

    values = dict(validated_use["input"])
    sources = dict.fromkeys(values, "instance")
    for name, spec in blueprint.inputs.items():
        if name not in values and isinstance(spec, dict) and "default" in spec:
            values[name] = spec["default"]
            sources[name] = "default"
    item_tree: list[Any] = []

    def filtered_value(name: str, source: str) -> Any:
        if source == "instance":
            if not item_tree:
                item_tree.append(_walk(rule, _Budget(ctx), item, base, _PREFILTER))
            return _dig(item_tree[0], ("use_blueprint", "input", name))
        if source == "default":
            return _dig(blueprint.prefiltered(ctx, rule), blueprint.default_paths[name])
        return None

    checked: dict[str, bool] = {}

    def withheld(name: str) -> bool:
        # Rule K does not show this value as written: a visibility condition
        # that reads it would disclose a predicate on it, so the item is
        # refused instead. The prefiltered tree keeps each scalar as written,
        # so the value is also shown (corpus mode) at its written path.
        if name not in checked:
            prefiltered = filtered_value(name, sources[name])
            if sources[name] == "instance":
                path = base + tuple(
                    rule.context(key) for key in ("use_blueprint", "input", name)
                )
            else:
                path = tuple(rule.context(str(key)) for key in blueprint.default_paths[name])
            checked[name] = (
                prefiltered != values[name]
                or _walk(rule, _Budget(ctx), prefiltered, path, _CORPUS) != values[name]
            )
        return checked[name]

    def resolve(visibility: dict[str, Any]) -> _Substituted | None:
        resolved = dict(values)
        origin = dict(sources)
        for name in _get_hidden_fields(visibility, values, withheld):
            spec = blueprint.inputs.get(name)
            if isinstance(spec, dict):
                resolved[name] = spec.get("default")
                origin[name] = "default" if "default" in spec else "none"
            else:
                resolved[name] = None
                origin[name] = "none"
        if set(blueprint.inputs) - set(resolved):
            return None
        try:
            processed = _substitute(_Budget(ctx), blueprint.data, resolved)
        except _Undefined:
            return None
        raw = {**processed, **instance}
        raw.pop("use_blueprint")
        raw.pop("blueprint")

        filtered_values = {name: filtered_value(name, origin[name]) for name in origin}
        filtered = {**_substitute(_Budget(ctx), blueprint.data, filtered_values), **instance}
        filtered.pop("use_blueprint")
        filtered.pop("blueprint")
        return _Substituted(raw, filtered)

    # A withheld declaration refuses the item only when what is shown of the
    # substitution depends on it (HAMCP-584): the outcome would otherwise
    # disclose whether the declaration holds. A withheld declaration is never
    # evaluated as written: its condition would read an input whose value may
    # be the withheld operand (the comparison, and the raise on a withheld
    # input, would then depend on the declaration), and a condition list stops
    # at its first failing condition. Each is taken as one fixed truth, and
    # every combination of them is resolved, whatever the actual declarations
    # are; the work done (and a search-node or deadline failure inside it) is
    # then the same whatever they are, and so is the outcome when the
    # combinations agree.
    outcome: Any = None
    differs = False
    for combination in range(2 ** len(withheld_declarations)):
        forced = {
            path: bool(combination >> index & 1)
            for index, path in enumerate(withheld_declarations)
        }
        resolved = resolve(blueprint.visibility_with(forced))
        if combination == 0:
            outcome = resolved
        elif not _identical(resolved, outcome):
            differs = True
    if differs:
        raise _ItemNotRead("blueprint_refused")
    return outcome


# ---------------------------------------------------------------------------
# Items.


def _minimal_ok(config: dict[Any, Any], check_id: bool) -> bool:
    if check_id and "id" in config and type(config["id"]) not in (str,) + _REFS:
        return False
    for field in ("alias", "description"):
        if field in config:
            value = config[field]
            if value is None or isinstance(value, (list, dict)):
                return False
    return True


def _slug_ok(object_id: Any) -> bool:
    if object_id is None or isinstance(object_id, _REFS + (IncludeRef, SkippedRef, InputRef)):
        return False
    return _SLUG.fullmatch(str(object_id)) is not None and object_id not in _SCRIPT_RESERVED


@dataclass(frozen=True, slots=True)
class AutomationBody:
    item_id: str | None
    id_state: str
    alias: str | None
    alias_state: str
    corpus: Any
    not_read: str | None


@dataclass(frozen=True, slots=True)
class ScriptBody:
    key: str | None
    key_state: str
    alias: str | None
    alias_state: str
    corpus: Any
    not_read: str | None


def _automation_body(ctx: _Context, rule: _RuleK, item: Any) -> AutomationBody | None:
    if type(item) is not dict:
        return None
    source = item
    try:
        _prescan(ctx, item)
        if "use_blueprint" in item:
            result = _instance(ctx, rule, item, "automation", ())
            if result is _DROPPED:
                return None
            if result is None:
                if not _minimal_ok(item, True):
                    return None
            else:
                if not _minimal_ok(result.raw, True):
                    return None
                source = result.filtered
        elif not _minimal_ok(item, True):
            return None
        corpus, not_read = _walk(rule, _Budget(ctx), source, (), _CORPUS), None
    except _ItemNotRead as exc:
        if source is item and not _minimal_ok(item, True):
            return None
        corpus, not_read = None, exc.cause
    item_id, id_state = _display(rule, source, "id", ())
    alias, alias_state = _display(rule, source, "alias", ())
    return AutomationBody(item_id, id_state, alias, alias_state, corpus, not_read)


def _script_body(
    ctx: _Context, rule: _RuleK, object_id: Any, config: Any
) -> ScriptBody | None:
    if type(config) is not dict:
        return None
    # HAMCP-598 (architect ruling, within D17): a script's key is its id, as an
    # automation's id is. The key is shown when the global sanitizer leaves it
    # unchanged and is not the root of the body's walk path, so a credential
    # word in it no longer treats the whole body as under a credential key. A
    # key the sanitizer changes is withheld and its script never ties.
    key_shown = type(object_id) in (str, int) and rule._identity_kept(str(object_id))
    base: tuple[str, ...] = ()
    blueprint = "use_blueprint" in config
    source = config
    try:
        _prescan(ctx, config)
        if blueprint:
            result = _instance(ctx, rule, config, "script", base)
            if result is None:
                if not _minimal_ok(config, False):
                    return None
            else:
                if not _slug_ok(object_id) or not _minimal_ok(result.raw, False):
                    return None
                source = result.filtered
        elif not _slug_ok(object_id) or not _minimal_ok(config, False):
            return None
        corpus, not_read = _walk(rule, _Budget(ctx), source, base, _CORPUS), None
    except _ItemNotRead as exc:
        if source is config and (
            not _minimal_ok(config, False) or (not blueprint and not _slug_ok(object_id))
        ):
            return None
        corpus, not_read = None, exc.cause
    if key_shown:
        key, key_state = str(object_id), "shown"
    else:
        key, key_state = None, "withheld"
    alias, alias_state = _display(rule, source, "alias", base)
    return ScriptBody(key, key_state, alias, alias_state, corpus, not_read)


# ---------------------------------------------------------------------------
# Results and the entry point.


@dataclass(frozen=True, slots=True)
class ConfigFilesAudit:
    basis: str | None
    files_read: int
    bytes_read: int
    skipped: tuple[tuple[str, int], ...]
    duration_ms: int
    kept: int
    not_read: int


@dataclass(frozen=True, slots=True)
class ConfigFilesResult:
    outcome: str
    cause: str | None
    basis: str | None
    automations: tuple[AutomationBody, ...]
    scripts: tuple[ScriptBody, ...]
    audit: ConfigFilesAudit


def _read_items(
    ctx: _Context, rule: _RuleK, bases: tuple[tuple[str, str], ...]
) -> tuple[tuple[AutomationBody, ...], tuple[ScriptBody, ...]]:
    _probe_root(ctx, bases)
    config = _load_root(ctx)
    automation_items = _per_platform(config, "automation")
    script_configs = _per_platform(config, "script")
    total = len(automation_items) + sum(
        len(p_config) for p_config in script_configs if type(p_config) is dict
    )
    if total > MAX_ITEMS:
        raise _SourceFailed("search_items")
    automations = []
    for item in automation_items:
        body = _automation_body(ctx, rule, item)
        if body is not None:
            automations.append(body)
    scripts = []
    kept: set[Any] = set()
    for p_config in script_configs:
        if type(p_config) is not dict:
            continue
        for object_id, config in p_config.items():
            if object_id in kept:
                continue
            body = _script_body(ctx, rule, object_id, config)
            if body is not None:
                kept.add(object_id)
                scripts.append(body)
    return tuple(automations), tuple(scripts)


def read_bodies(
    *,
    known_secrets: tuple[str, ...],
    bases: tuple[tuple[str, str], ...] = DEFAULT_BASES,
    clock: Callable[[], float] = time.monotonic,
    proc_dir: str = "/proc/self/fd",
    loader_base: type | None = None,
) -> ConfigFilesResult:
    """Read the automation and script bodies of the mounted configuration."""

    ctx = _Context(clock, proc_dir, _loader_class(loader_base or _DEFAULT_LOADER_BASE))
    rule = _RuleK(tuple(known_secrets))
    automations: tuple[AutomationBody, ...] = ()
    scripts: tuple[ScriptBody, ...] = ()
    try:
        automations, scripts = _read_items(ctx, rule, tuple(bases))
        outcome, cause = "read", None
    except _SourceFailed as exc:
        outcome, cause = "source_failed", exc.cause
    except Exception as exc:  # noqa: BLE001 - fail closed; type name only.
        log_event(
            _LOGGER,
            logging.WARNING,
            "config_bodies_read_failed",
            "Configuration bodies read failed unexpectedly.",
            context={"error_type": type(exc).__name__},
        )
        outcome, cause = "source_failed", "internal"
    if outcome == "source_failed":
        automations, scripts = (), ()
        _LOGGER.warning("Configuration bodies not searched: %s", cause)
    bodies = automations + scripts
    audit = ConfigFilesAudit(
        basis=ctx.basis,
        files_read=ctx.files,
        bytes_read=ctx.bytes,
        skipped=tuple((name, ctx.skipped[name]) for name in FILE_CAUSES),
        duration_ms=max(0, int((clock() - ctx.start) * 1000)),
        kept=len(bodies),
        not_read=sum(1 for body in bodies if body.not_read is not None),
    )
    return ConfigFilesResult(outcome, cause, ctx.basis, automations, scripts, audit)


# ---------------------------------------------------------------------------
# HAMCP-642: the one native reader of a path in the mounted configuration.
#
# It follows includes and packages as Core does, never resolves a secret or an
# environment variable (a reference is returned by name only), never opens
# secrets.yaml, and never leaves the mount. Every consumer of a configuration
# value (the public YAML tool, search, the dependency index, the recorder
# settings and the configuration definitions) reads through it.

NOT_READ_NAMES = (
    "secrets_yaml_not_opened",
    "env_var_not_resolved",
    "outside_mount",
    "unreadable",
)
_NOT_READ_BY_CAUSE = {
    "secrets_name": "secrets_yaml_not_opened",
    "outside_root": "outside_mount",
}


@dataclass(frozen=True, slots=True)
class YamlPathResult:
    outcome: str
    cause: str | None
    basis: str | None
    found: bool
    value: Any
    partial: bool
    limitations: tuple[str, ...]
    redacted_field_count: int
    redaction_categories: tuple[str, ...]
    sanitization_failed: bool
    files_read: tuple[str, ...]
    includes_followed: bool
    packages_merged: tuple[str, ...]
    not_read: tuple[str, ...]
    audit: ConfigFilesAudit


class _Plain:
    """A resolved tree rewritten as plain data, references as their text."""

    def __init__(self, ctx: _Context) -> None:
        self.ctx = ctx
        self.secrets = False
        self.env_vars = False
        self.unread = 0

    def _leaf(self, node: Any) -> Any:
        kind = type(node)
        if kind is SecretRef:
            self.secrets = True
            return f"!secret {node.name}"
        if kind is EnvRef:
            self.env_vars = True
            return f"!env_var {node.name}"
        if kind is InputRef:
            return f"!input {node.name}"
        if kind is SkippedRef or kind is IncludeRef:
            self.unread += 1
            return None
        return node

    def _key(self, key: Any) -> Any:
        if type(key) in (SecretRef, EnvRef, InputRef):
            return self._leaf(key)
        if type(key) in (IncludeRef, SkippedRef):
            # HAMCP-862: an include used as a key is not followed, and its
            # repr carries a mount path.
            self.unread += 1
            return f"include_not_read_key_{self.unread}"
        if key is None or type(key) in (str, int, float, bool):
            return key
        return str(key)

    def build(self, root: Any) -> Any:
        ctx = self.ctx

        def shell(node: Any) -> Any:
            ctx.compose()
            kind = type(node)
            if kind is dict:
                return {}
            if kind is list:
                return []
            return self._leaf(node)

        out = shell(root)
        stack: list[tuple[Any, Any]] = [(root, out)]
        while stack:
            source, target = stack.pop()
            if type(source) is dict:
                for key, child in source.items():
                    built = shell(child)
                    target[self._key(key)] = built
                    if type(child) in (dict, list):
                        stack.append((child, built))
            elif type(source) is list:
                for child in source:
                    built = shell(child)
                    target.append(built)
                    if type(child) in (dict, list):
                        stack.append((child, built))
        return out


def _lookup(mapping: dict[Any, Any], segment: str) -> tuple[bool, Any]:
    if segment in mapping:
        return True, mapping[segment]
    # Python treats True == 1 and False == 0, so a membership test would let
    # the segment "1" reach a YAML 1.1 boolean key (``on:``). Match each key by
    # its own type instead: an integer key by its canonical decimal spelling,
    # a boolean key by the spelling the rendered tree shows ("True"/"False").
    for key, value in mapping.items():
        if type(key) is bool:
            if segment == str(key):
                return True, value
        elif type(key) is int and segment == str(key):
            return True, value
    return False, None


def _merge_shapes(ctx: _Context, base: Any, package: Any) -> tuple[Any, str | None]:
    """Core's package merge for one domain, on plain trees.

    Lists concatenate (falsy entries removed); mappings merge recursively and
    a duplicate scalar key keeps the first value. The second part names what
    could not merge, or is None.
    """

    if type(base) is list or type(package) is list:
        return _remove_falsy(_ensure_list(base) + _ensure_list(package)), None
    package = {} if package is None else package
    base = {} if base is None else base
    if type(package) is not dict or type(base) is not dict:
        return base, "not_mergeable"
    try:
        duplicate = _recursive_merge(ctx, base, package)
    except (AttributeError, TypeError, RecursionError):
        raise _SourceFailed("package_merge") from None
    return base, ("duplicate_key" if duplicate is not None else None)


# HAMCP-749: Core 2026.12.2 (9bb855bb) per domain. The first part names the
# top-level keys Core reads: "template" is template/config.py's own rule
# (every key that starts with "template" and splits into more than one
# word), "platform" is config_per_platform (``<domain> <label>`` keys; script
# validates its keys the same way), "exact" is the domain key only (a
# CONFIG_SCHEMA validates it and ignores other keys). The second part is how
# merge_packages_config merges a package into a key: "list" (PACKAGE_MERGE_HINT
# "list", a PLATFORM_SCHEMA, or a CONFIG_SCHEMA that keys the domain to a
# list) or "dict". A domain not listed keeps the exact key and the merge shape
# inferred from the values.
_CORE_DOMAIN_RULES = {
    "template": ("template", "list"),
    "automation": ("platform", "list"),
    "script": ("platform", "dict"),
    "sensor": ("platform", "list"),
    "binary_sensor": ("platform", "list"),
    # HAMCP-765: scene/__init__.py (blob 4ebdf85a) async_setup :81 runs
    # EntityComponent.async_setup :87, which reads the keys through
    # config.py (blob d99cfb5a) config_per_platform :996-1019 (helpers
    # entity_component.py, blob 87eeff9e, :145); its PLATFORM_SCHEMA :54-62
    # makes the package merge a list.
    "scene": ("platform", "list"),
    "sql": ("exact", "list"),
    "zone": ("exact", "list"),
    **dict.fromkeys((
        "group", "utility_meter", "recorder", "input_boolean", "input_button",
        "input_datetime", "input_number", "input_select", "input_text",
        "counter", "timer", "schedule",
    ), ("exact", "dict")),
}
SHAPE_INFERRED = "package_merge_shape_inferred"
LABELED_KEYS_NOT_READ = "labeled_keys_not_read"
DUPLICATE_OBJECT_ID_SKIPPED = "script_duplicate_object_id_skipped"


def _template_key(key: Any) -> bool:
    return (
        isinstance(key, str)
        and key.startswith("template")
        and (key == "template" or len(key.split()) > 1)
    )


def _core_key(rule: str, domain: str, key: Any) -> bool:
    if rule == "template":
        return _template_key(key)
    if rule == "platform":
        return _domain_key(key) == domain
    return key == domain


def _merge_by_hint(
    ctx: _Context, hint: str, base: Any, package: Any
) -> tuple[Any, str | None]:
    """merge_packages_config for one key with the domain's hint, on plain trees."""

    if hint == "list":
        return _remove_falsy(_ensure_list(base) + _ensure_list(package)), None
    package = {} if package is None else package
    base = {} if base is None else base
    # Core logs a non-mapping package value, or key, and skips it.
    if type(package) is not dict or type(base) is not dict:
        return base, "not_mergeable"
    try:
        duplicate = _recursive_merge(ctx, base, package)
    except (AttributeError, TypeError, RecursionError):
        raise _SourceFailed("package_merge") from None
    return base, ("duplicate_key" if duplicate is not None else None)


def _combine(
    domain: str, rule: str, keys: dict[Any, Any], limitations: list[str],
    informational: set[str],
) -> tuple[bool, Any]:
    """The domain's configuration as its integration reads the merged keys."""

    if rule == "exact":
        return (True, keys[domain]) if domain in keys else (False, None)
    if rule == "template":
        return True, [
            item for key, value in keys.items() if _template_key(key)
            for item in _ensure_list(value)
        ]
    if domain != "script":
        return True, _per_platform(keys, domain)
    scripts: dict[Any, Any] = {}
    for p_config in _per_platform(keys, domain):
        if type(p_config) is not dict:
            limitations.append("script_section_not_mergeable")
            continue
        for object_id, conf in p_config.items():
            if object_id in scripts:
                informational.add(DUPLICATE_OBJECT_ID_SKIPPED)
                continue
            scripts[object_id] = conf
    if DUPLICATE_OBJECT_ID_SKIPPED in informational:
        limitations.append(DUPLICATE_OBJECT_ID_SKIPPED)
    return True, scripts


def _walk_plain(
    value: Any, segments: list[str], limitations: list[str]
) -> tuple[bool, Any]:
    for segment in segments:
        if type(value) is list:
            limitations.append("path_through_list_unsupported")
            return False, None
        if type(value) is not dict:
            return False, None
        present, value = _lookup(value, segment)
        if not present:
            return False, None
    return True, value


def _unresolved_part(ctx: _Context, name: str, comp: Any, part: Any) -> Any:
    """A package domain that is only a reference leaves the domain unread."""

    part = _shallow(ctx, part, "package")
    if type(part) in _REFS:
        ctx.unmerged.add(("domain", name, str(comp)))
    return part


def _packages_as_packages(ctx: _Context, core: Any, whole: bool) -> Any:
    """HAMCP-854: load ``homeassistant.packages``, and only it, as packages.

    ``whole`` also loads everything included below it, for a read that returns
    all of ``homeassistant``.
    """

    core = _shallow(ctx, core)
    if type(core) is dict and "packages" in core:
        load = _resolve_deep if whole else _shallow
        core["packages"] = load(ctx, core["packages"], "package")
    return core


def _read_path(
    ctx: _Context, segments: list[str], bases: tuple[tuple[str, str], ...]
) -> tuple[bool, Any, list[str], list[str], _Plain, frozenset[str]]:
    _probe_root(ctx, bases)
    try:
        config = _load_file(
            ctx, os.path.join(ctx.base, ROOT_FILE), ROOT_FILE, (), "config",
            ctx.real_root, _WALK_EXTS,
        )
    except _Skip as skip:
        raise _SourceFailed(skip.cause) from None
    config = _shallow(ctx, config)
    if type(config) is SkippedRef:
        raise _SourceFailed(config.cause)
    if config is None:
        config = {}
    if type(config) is not dict:
        raise _SourceFailed("root_not_mapping")
    plain = _Plain(ctx)
    limitations: list[str] = []
    merged: list[str] = []
    informational: set[str] = set()
    domain = segments[0]
    rule, hint = _CORE_DOMAIN_RULES.get(domain, (None, None))
    labeled = False

    # Root keys Core reads for the domain, in file order.
    if rule is None:
        present, value = _lookup(config, domain)
        keys: dict[Any, Any] = {domain: value} if present else {}
    else:
        keys = {key: value for key, value in config.items() if _core_key(rule, domain, key)}
    if domain != "homeassistant":
        labeled = rule is None and any(
            _domain_key(key) == domain and key != domain for key in config
        )

    # Package parts, each merged into the key it is written under.
    contributions: list[tuple[str, Any, Any]] = []
    packages = None
    if domain != "homeassistant":
        core = _shallow(ctx, config.get("homeassistant"))
        if type(core) is dict:
            packages = _shallow(ctx, core.get("packages"), "package")
    if type(packages) in _REFS:
        ctx.unmerged.add(("packages",))
    if type(packages) is dict:
        for index, name in enumerate(list(packages)):
            ctx.tick()
            if name is None or type(name) in (SecretRef, EnvRef, IncludeRef, SkippedRef):
                if type(name) in (SecretRef, EnvRef, IncludeRef):
                    ctx.unmerged.add(("package_name", index))
                continue
            if not _SLUG.fullmatch(str(name)):
                continue
            package = _shallow(ctx, packages[name], "package")
            if type(package) in _REFS:
                ctx.unmerged.add(("package", index))
            if type(package) is not dict:
                continue
            # A key that is only a reference hides which domain it holds.
            for position, comp in enumerate(package):
                ctx.tick()
                if type(comp) in (SecretRef, EnvRef, IncludeRef, SkippedRef):
                    ctx.unmerged.add(("domain_key", index, position))
            if rule is None:
                has, part = _lookup(package, domain)
                if has and part is not None:
                    part = _unresolved_part(ctx, str(name), domain, part)
                    contributions.append((str(name), domain, part))
                labeled = labeled or any(
                    _domain_key(comp) == domain and comp != domain for comp in package
                )
                continue
            for comp, part in package.items():
                # Core merges a part under its key as written, then the
                # integration reads the keys of its rule.
                if _domain_key(comp) != domain or part is None:
                    continue
                if rule == "exact" and comp != domain:
                    continue
                part = _unresolved_part(ctx, str(name), comp, part)
                contributions.append((str(name), comp, part))
    if labeled:
        limitations.append(LABELED_KEYS_NOT_READ)

    # Script's validator merges every section by object id, a lone list
    # included, so script always takes the merge below.
    lazy = not contributions and (
        rule is None or not keys or (list(keys) == [domain] and domain != "script")
    )
    if lazy:
        present, value = (True, keys[domain]) if domain in keys else (False, None)
        if not present:
            return False, None, limitations, merged, plain, frozenset(informational)
        # The role covers the packages subtree only, never its siblings.
        in_packages = domain == "homeassistant" and segments[1:2] == ["packages"]
        if domain == "homeassistant" and (len(segments) == 1 or in_packages):
            value = _packages_as_packages(ctx, value, len(segments) == 1)
        for step, segment in enumerate(segments[1:], 1):
            value = _shallow(ctx, value, "package" if in_packages and step > 1 else None)
            if type(value) is SkippedRef:
                limitations.append("include_not_read_on_path")
                return False, None, limitations, merged, plain, frozenset(informational)
            if type(value) is list:
                limitations.append("path_through_list_unsupported")
                return False, None, limitations, merged, plain, frozenset(informational)
            if type(value) is not dict:
                return False, None, limitations, merged, plain, frozenset(informational)
            present, value = _lookup(value, segment)
            if not present:
                return False, None, limitations, merged, plain, frozenset(informational)
        value = _resolve_deep(ctx, value, "package" if in_packages else None)
        return True, plain.build(value), limitations, merged, plain, frozenset(informational)

    trees = {key: plain.build(_resolve_deep(ctx, value, None)) for key, value in keys.items()}
    for name, comp, part in contributions:
        tree = plain.build(_resolve_deep(ctx, part, "package"))
        if rule is None:
            trees[comp], problem = _merge_shapes(ctx, trees.get(comp), tree)
        else:
            trees[comp], problem = _merge_by_hint(ctx, hint, trees.get(comp), tree)
        if name not in merged:
            merged.append(name)
        if problem is not None:
            limitations.append(f"package_merge_{problem}:{name}")
    if contributions:
        # The note stays for every merge (HAMCP-676 treats it as whole); for a
        # domain of the table the merge is Core's own rule, so it is not a
        # partial cause (E2c).
        limitations.append(SHAPE_INFERRED)
        if rule is not None:
            informational.add(SHAPE_INFERRED)
    if rule is None:
        present, value = True, trees[domain]
    else:
        present, value = _combine(domain, rule, trees, limitations, informational)
    if not present:
        return False, None, limitations, merged, plain, frozenset(informational)
    found, value = _walk_plain(value, segments[1:], limitations)
    return found, value, limitations, merged, plain, frozenset(informational)


def read_yaml_path(
    *,
    yaml_path: str,
    known_secrets: tuple[str, ...] = (),
    bases: tuple[tuple[str, str], ...] = DEFAULT_BASES,
    max_string: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    proc_dir: str = "/proc/self/fd",
    loader_base: type | None = None,
) -> YamlPathResult:
    """Read one dotted path of the mounted configuration (HAMCP-642).

    The value is the one Home Assistant would load for the path: includes
    followed inside the mount, packages merged into the domain. It is
    projected through the shared redaction pipeline, so a reference is named
    and never resolved, and a credential value never leaves the reader.
    """

    segments = yaml_path.split(".")
    if not yaml_path or any(not segment for segment in segments):
        raise ValueError("yaml_path_invalid")
    ctx = _Context(clock, proc_dir, _loader_class(loader_base or _DEFAULT_LOADER_BASE))
    found, value, limitations, merged = False, None, [], []
    plain: _Plain | None = None
    informational: frozenset[str] = frozenset()
    outcome, cause = "read", None
    try:
        found, value, limitations, merged, plain, informational = _read_path(
            ctx, segments, tuple(bases)
        )
    except _SourceFailed as exc:
        outcome, cause = "source_failed", exc.cause
    except Exception as exc:  # noqa: BLE001 - fail closed; type name only.
        log_event(
            _LOGGER,
            logging.WARNING,
            "config_yaml_path_read_failed",
            "Configuration YAML path read failed unexpectedly.",
            context={"error_type": type(exc).__name__},
        )
        outcome, cause = "source_failed", "internal"
    return _yaml_result(
        ctx, clock, yaml_path, known_secrets, max_string,
        outcome=outcome, cause=cause, found=found, value=value,
        limitations=limitations, merged=merged, plain=plain,
        informational=informational,
    )


def _yaml_result(
    ctx: _Context,
    clock: Callable[[], float],
    label: str,
    known_secrets: tuple[str, ...],
    max_string: int | None,
    *,
    outcome: str,
    cause: str | None,
    found: bool,
    value: Any,
    limitations: list[str],
    merged: list[str],
    plain: "_Plain | None",
    informational: frozenset[str] = frozenset(),
) -> YamlPathResult:
    """One read's value through the shared redaction pipeline (HAMCP-642).

    A limitation in ``informational`` is reported but does not make the read
    partial: it names how the value was built, not something left out
    (HAMCP-749, E2c).
    """

    redacted, categories, failed, partial = 0, (), False, False
    if outcome == "source_failed":
        found, value, limitations, merged = False, None, [], []
        files_read: tuple[str, ...] = ()
    else:
        files_read = tuple(ctx.read_paths)
        if found:
            projected = project_value(
                value, label, known_secrets=known_secrets, max_string=max_string
            )
            value = projected.value
            redacted = projected.redacted_field_count
            categories = projected.redaction_categories
            failed = projected.sanitization_failed
            partial = projected.partial
            limitations = limitations + list(projected.limitations)
    names: set[str] = {
        _NOT_READ_BY_CAUSE.get(skip, "unreadable") for skip in ctx.skip_causes
    }
    unread = 0 if outcome == "source_failed" else len(ctx.unmerged)
    if plain is not None:
        if plain.secrets:
            names.add("secrets_yaml_not_opened")
        if plain.env_vars:
            names.add("env_var_not_resolved")
        unread += plain.unread
    if unread:
        names.add("unreadable")
        limitations.append(f"include_not_read:{unread}")
    causes = [name for name in limitations if name not in informational]
    if names & {"outside_mount", "unreadable"} or causes or redacted:
        partial = True
    audit = ConfigFilesAudit(
        basis=ctx.basis,
        files_read=ctx.files,
        bytes_read=ctx.bytes,
        skipped=tuple((name, ctx.skipped[name]) for name in FILE_CAUSES),
        duration_ms=max(0, int((clock() - ctx.start) * 1000)),
        kept=1 if found else 0,
        not_read=sum(ctx.skipped.values()),
    )
    return YamlPathResult(
        outcome=outcome,
        cause=cause,
        basis=ctx.basis,
        found=found,
        value=value,
        partial=partial,
        limitations=tuple(limitations),
        redacted_field_count=redacted,
        redaction_categories=tuple(categories),
        sanitization_failed=failed,
        files_read=files_read,
        includes_followed=ctx.followed,
        packages_merged=tuple(merged),
        not_read=tuple(name for name in NOT_READ_NAMES if name in names),
        audit=audit,
    )




def read_native_yaml_file(
    *,
    filename: str,
    known_secrets: tuple[str, ...] = (),
    bases: tuple[tuple[str, str], ...] = DEFAULT_BASES,
    max_string: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    proc_dir: str = "/proc/self/fd",
    loader_base: type | None = None,
) -> YamlPathResult:
    """Read one YAML file of the mount by its configured name (HAMCP-640).

    For a dashboard Home Assistant loads from a file (``mode: yaml``): the
    file is read as written, includes followed inside the mount, ``!secret``
    and ``!env_var`` named and never resolved, ``secrets.yaml`` never opened.
    The same confined open and deny floor as every other read of this module;
    the value goes through the shared redaction pipeline, labelled by the
    file name.
    """

    ctx = _Context(clock, proc_dir, _loader_class(loader_base or _DEFAULT_LOADER_BASE))
    found, value, limitations, merged = False, None, [], []
    plain: _Plain | None = None
    outcome, cause = "read", None
    try:
        if (
            type(filename) is not str
            or not filename
            or len(filename) > 255
            or "\x00" in filename
            or filename.startswith("/")
        ):
            raise _SourceFailed("argument_validation")
        _probe_root(ctx, tuple(bases))
        try:
            loaded = _load_file(
                ctx, os.path.join(ctx.base, filename), filename, (), "config",
                ctx.real_root, _INCLUDE_EXTS,
            )
        except _Skip as skip:
            raise _SourceFailed(skip.cause) from None
        loaded = _shallow(ctx, loaded)
        if type(loaded) is SkippedRef:
            raise _SourceFailed(loaded.cause)
        plain = _Plain(ctx)
        value = plain.build(_resolve_deep(ctx, loaded, None))
        found = True
    except _SourceFailed as exc:
        outcome, cause = "source_failed", exc.cause
    except Exception as exc:  # noqa: BLE001 - fail closed; type name only.
        log_event(
            _LOGGER,
            logging.WARNING,
            "config_yaml_file_read_failed",
            "Configuration YAML file read failed unexpectedly.",
            context={"error_type": type(exc).__name__},
        )
        outcome, cause = "source_failed", "internal"
    return _yaml_result(
        ctx, clock, filename, known_secrets, max_string,
        outcome=outcome, cause=cause, found=found, value=value,
        limitations=limitations, merged=merged, plain=plain,
    )


# ---------------------------------------------------------------------------
# HAMCP-642: the native reader as the internal consumers see it.
#
# The recorder settings, the configuration definitions and the dependency
# index each read one fixed path at a time. Each purpose fixes its own paths
# and audit event; a path outside the purpose is refused before any read.

YAML_CONFIG_PATHS = frozenset({"recorder", "homeassistant.packages", "homeassistant"})
DEFINITION_YAML_PATHS = frozenset({
    "template", "sql", "group", "utility_meter", "sensor", "binary_sensor",
    "homeassistant.packages", "homeassistant",
})
DEPENDENCY_YAML_PATHS = frozenset({
    "template", "script", "homeassistant.packages", "homeassistant",
})
NATIVE_YAML_READER_PURPOSES = {
    "recorder_settings": (YAML_CONFIG_PATHS, "recorder_settings_yaml_read"),
    "configuration_definitions": (DEFINITION_YAML_PATHS, "configuration_definitions_yaml_read"),
    "dependency_index": (DEPENDENCY_YAML_PATHS, "dependency_index_yaml_read"),
}
NATIVE_YAML_PROVIDER = "mounted_configuration"
NATIVE_YAML_SOURCE = "mount"
_PROVENANCE = (
    "configuration mount; includes and packages followed inside the mount; "
    "!secret and !env_var never resolved; no fallback"
)
_NATIVE_SEAL_VOCABULARY = BASE_SEAL_VOCABULARY | frozenset({
    "file", "yaml_path", "source", "found", "value", "completeness", "limitations",
    "redaction", "redacted_field_count", "categories", "includes_followed",
    "files_read", "packages_merged", "not_read",
    ROOT_FILE, NATIVE_YAML_SOURCE, "complete", "partial",
    "package_merge_shape_inferred", "path_through_list_unsupported",
    LABELED_KEYS_NOT_READ, DUPLICATE_OBJECT_ID_SKIPPED, "script_section_not_mergeable",
    "include_not_read_on_path", "include_not_followed_truncated",
    *NOT_READ_NAMES,
})
_FAILURE_BY_CAUSE = {
    "missing": "yaml_file_not_found",
    "mount_unavailable": "yaml_file_not_found",
    "parse_error": "yaml_parse_error",
    "alias_cycle": "yaml_parse_error",
}


class NativeEnvelopeFailed(Exception):
    """The sealed envelope could not be built; the read fails closed."""


def native_yaml_envelope(
    result: YamlPathResult, yaml_path: str, known_secrets: tuple[str, ...]
) -> dict[str, Any]:
    """The client-visible body of one native read, every field sealed (H1/H4).

    Raises ``NativeEnvelopeFailed`` when the read failed or its value could
    not be accounted for, so no caller returns an unsealed or half-redacted
    body.
    """

    if result.outcome != "read" or result.sanitization_failed:
        raise NativeEnvelopeFailed()
    body: dict[str, Any] = {
        "file": ROOT_FILE,
        "yaml_path": project_path(yaml_path.split("."), known_secrets),
        "source": NATIVE_YAML_SOURCE,
        "found": result.found,
        "value": None,
        "completeness": "partial" if result.partial else "complete",
        "includes_followed": result.includes_followed,
        "files_read": list(result.files_read),
        "packages_merged": list(result.packages_merged),
        "not_read": list(result.not_read),
        "limitations": list(result.limitations),
    }
    try:
        fields, sealed, sealed_categories = seal(body, known_secrets, _NATIVE_SEAL_VOCABULARY)
        redacted = result.redacted_field_count + sealed
        categories = set(result.redaction_categories) | sealed_categories
        if redacted:
            fields["completeness"] = "partial"
        summary, _count, _categories = seal(
            {"redaction": {"redacted_field_count": redacted, "categories": sorted(categories)}},
            known_secrets,
        )
    except SealFailed:
        raise NativeEnvelopeFailed() from None
    envelope = dict(fields)
    envelope["value"] = result.value
    envelope["redaction"] = summary["redaction"]
    return envelope


@dataclass(frozen=True)
class NativeYamlReader:
    """One fixed native YAML reader for one purpose's closed path set."""

    read: Callable[[str], Any]
    current: Callable[[], bool]
    provenance: str
    purpose: str | None = None


def _failed(code: str, category: str) -> dict[str, Any]:
    return {"success": False, "error_code": code, "details": {"failure_category": category}}


async def read_native_yaml_path(
    yaml_path: str,
    known_secrets: tuple[str, ...],
    bases: tuple[tuple[str, str], ...],
    clock: Callable[[], float],
) -> tuple[dict[str, Any], str, int]:
    """One native read as the reply dict, its audit status and files read.

    The one body of every native YAML read: the reply is ``success`` with the
    sealed envelope as ``data``, or a closed failure code and category. No
    argument check happens here; each caller fixes its own path rule first.
    """

    result = await run_bulk(
        read_yaml_path, yaml_path=yaml_path, known_secrets=known_secrets,
        bases=bases, clock=clock,
    )
    files = len(result.files_read)
    if result.outcome != "read":
        code = _FAILURE_BY_CAUSE.get(result.cause or "", "yaml_read_failed")
        return _failed(code, "source_failed"), "failed_or_cancelled", files
    try:
        # Sealing 1,000 file names takes about 135 ms; it stays off the loop.
        data = await run_bulk(native_yaml_envelope, result, yaml_path, known_secrets)
    except NativeEnvelopeFailed:
        return _failed("yaml_read_failed", "sanitization_failed"), "failed_or_cancelled", files
    outcome = {
        "success": True,
        "metadata": {"provider": NATIVE_YAML_PROVIDER, "fallback_occurred": False},
        "data": data,
    }
    return outcome, "success", files


def native_yaml_config_reader(
    *,
    audit: Any = None,
    purpose: str = "recorder_settings",
    known_secrets: tuple[str, ...] = (),
    bases: tuple[tuple[str, str], ...] = DEFAULT_BASES,
    clock: Callable[[], float] = time.monotonic,
) -> NativeYamlReader | None:
    """The reader for one purpose, or None for an unknown purpose.

    Replaces the gateway's ``yaml_config_reader`` route: same fixed paths and
    audit events, same reply envelope, no upstream dispatch. Includes and
    packages are followed inside the mount; a secret or environment variable
    is named, never resolved; ``secrets.yaml`` is never opened.
    """

    if type(purpose) is not str or purpose not in NATIVE_YAML_READER_PURPOSES:
        return None
    allowed_paths, event = NATIVE_YAML_READER_PURPOSES[purpose]
    secrets = tuple(secret for secret in known_secrets if secret)

    async def read(yaml_path: str) -> dict[str, Any]:
        outcome: dict[str, Any] = {}
        telemetry = current_telemetry()
        status = "failed_or_cancelled"
        files = 0
        try:
            if type(yaml_path) is not str or yaml_path not in allowed_paths:
                outcome = _failed("yaml_read_failed", "argument_validation")
                return outcome
            outcome, status, files = await read_native_yaml_path(
                yaml_path, secrets, bases, clock
            )
            return outcome
        finally:
            if audit is not None:
                audit.write({
                    "event": event,
                    "request_id": telemetry.request_id if telemetry else None,
                    "provider": NATIVE_YAML_PROVIDER,
                    "yaml_path": yaml_path if yaml_path in allowed_paths else None,
                    "result_status": status,
                    "files_read": files,
                    "provider_dispatch_count": 0,
                    "fallback_occurred": False,
                })

    return NativeYamlReader(
        read=read, current=lambda: True, provenance=_PROVENANCE, purpose=purpose,
    )

# ---------------------------------------------------------------------------
# HAMCP-642: the raw source of one blueprint (the text rule).


BLUEPRINT_SOURCE_DOMAINS = ("automation", "script")
_BLUEPRINT_SOURCE_EXTS = (".yaml", ".yml")


@dataclass(frozen=True, slots=True)
class BlueprintSourceResult:
    """One blueprint file read as text.

    ``outcome`` is ``read``, ``not_found``, ``refused`` or ``source_failed``.
    ``text`` is the whole file with the strict sanitizer applied and no cut;
    the caller bounds its own reply. A reference such as ``!secret`` or
    ``!input`` is source text here, never resolved: the file is not parsed.
    """

    outcome: str
    cause: str | None
    basis: str | None
    relative_path: str | None
    text: str | None
    sanitization_failed: bool


def _blueprint_source_failure(outcome: str, cause: str) -> BlueprintSourceResult:
    return BlueprintSourceResult(outcome, cause, None, None, None, False)


def read_blueprint_source(
    *,
    domain: str,
    path: str,
    known_secrets: tuple[str, ...] = (),
    bases: tuple[tuple[str, str], ...] = DEFAULT_BASES,
    clock: Callable[[], float] = time.monotonic,
    proc_dir: str = "/proc/self/fd",
) -> BlueprintSourceResult:
    """The sanitized text of one blueprint file under ``blueprints/<domain>``.

    The same confined open as every other file of this module: realpath inside
    the domain directory, no symlink at the last component, a regular file
    whose descriptor resolves to the checked path, the deny floor and the
    ``secrets`` names refused before any open, and the file size bounded.
    Nothing is parsed, included or resolved. The text goes through the strict
    sanitizer whole; a failed pass returns no text.
    """

    if (
        type(domain) is not str
        or domain not in BLUEPRINT_SOURCE_DOMAINS
        or type(path) is not str
        or not path
        or "\x00" in path
    ):
        return _blueprint_source_failure("refused", "argument_validation")
    ctx = _Context(clock, proc_dir, _loader_class(_DEFAULT_LOADER_BASE))
    try:
        _probe_root(ctx, tuple(bases))
        bound = os.path.realpath(os.path.join(ctx.real_root, "blueprints", domain))
        if not _inside(bound, ctx.real_root):
            return _blueprint_source_failure("refused", "outside_root")
        resolved = _admit(
            ctx,
            os.path.join(ctx.base, "blueprints", domain, path),
            "/".join(("blueprints", domain, path)),
            (),
            "blueprint",
            bound,
            _BLUEPRINT_SOURCE_EXTS,
        )
        raw = _read(ctx, resolved)
    except _SourceFailed as exc:
        return _blueprint_source_failure("source_failed", exc.cause)
    except _Skip as skip:
        outcome = "not_found" if skip.cause == "missing" else "refused"
        return _blueprint_source_failure(outcome, skip.cause)
    except Exception as exc:  # noqa: BLE001 - fail closed; type name only.
        log_event(
            _LOGGER,
            logging.WARNING,
            "config_blueprint_source_read_failed",
            "Blueprint source read failed unexpectedly.",
            context={"error_type": type(exc).__name__},
        )
        return _blueprint_source_failure("source_failed", "internal")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return _blueprint_source_failure("refused", "not_utf8")
    sanitation = sanitize_untrusted_data(text, known_secrets=tuple(s for s in known_secrets if s))
    relative = os.path.relpath(resolved, bound).replace(os.sep, "/")
    if sanitation.failed_closed or not isinstance(sanitation.value, str):
        return BlueprintSourceResult(
            "read", None, ctx.basis, relative, None, True
        )
    return BlueprintSourceResult("read", None, ctx.basis, relative, sanitation.value, False)
