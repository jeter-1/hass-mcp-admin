"""Add-on options: classification, bounds, plan checks and digests.

HAMCP-809 (release 2.19.0 A2, parts (g) and (h)); the design is section 7 of
``docs/HAMCP_649_ADDON_INVENTORY_MANAGEMENT_DESIGN.md`` (A1, signed D102b).

Add-on options commonly hold credentials, and under ``hassio_role: manager``
Supervisor returns them in full. Everything here is deny-by-default: a value
is shown, or may be written, only with positive evidence that it is safe to
disclose (O1):

- E1: the UI node is ``boolean`` and the value is a ``bool``;
- E2: the node is a published, non-device ``select`` and the value is one of
  its published strings;
- E3: a reviewed entry in ``REVIEWED_FIELDS`` for the exact slug, typed
  path, UI type, format, ``multiple`` and installed version.

Vetoes apply even with evidence: a password format, a credential name
anywhere on the path, a secret reference, and screening of every string.
Withheld values are reported by path, state and one closed reason; their
value, length and hash never leave this module. A path is named only when it
is in the published UI schema (O1 naming rule); every other withheld path is
counted.

Paths are typed: a list of segments, a ``str`` for a dict key and an
``int`` for a list index (O0). Every path-keyed collection is an array of
entries, so a stored option name never becomes a JSON key in a plan.

Nothing here makes a request. ``SupervisorAddonClient`` sends the reads and
POSTs; the gateway in ``governance/operational_lifecycle.py`` orders them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import copy
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import math
import re
import secrets
from typing import Any
import unicodedata
from urllib.parse import urlsplit

from .. import secret_set
from ..sanitization import key_category, sanitize_untrusted_data


CLASSIFIER_VERSION = "addon-options-classifier-v1"

# O0b bounds. One check runs before any walk, classification or digest.
MAX_OPTIONS_BYTES = 64 * 1024
MAX_SCHEMA_BYTES = 64 * 1024
MAX_DEPTH = 8
MAX_LEAVES = 200
MAX_SCHEMA_NODES = 400
MAX_KEY_CHARS = 128
MAX_CHANGES = 32
MAX_STRING_CHARS = 1024
MAX_NAMED_WITHHELD = 100
MAX_NAMED_MISMATCH = 100
OPTIONS_OUTPUT_BYTES = 32 * 1024

# The UI schema node types of Supervisor 2026.12.0 (F9).
SCALAR_TYPES = frozenset({"string", "integer", "float", "boolean", "select"})
NODE_TYPES = SCALAR_TYPES | {"schema"}

# Withhold reasons, in precedence order (O1).
REASONS = (
    "shape_mismatch",
    "schema_unavailable",
    "not_in_schema",
    "unknown_type",
    "name_too_long",
    "password_type",
    "credential_name",
    "secret_reference",
    "value_screened",
    "entry_type_changed",
    "entry_version_unreviewed",
    "value_type_mismatch",
    "needs_review",
)
# Paths withheld for these reasons come from stored data, not from the
# published schema: they are counted, never named.
UNNAMED_REASONS = frozenset({"schema_unavailable", "not_in_schema", "name_too_long"})

STATES = ("unset", "reference", "set")

# Closed refusal and diagnostic codes for plan, dispatch and read.
REFUSAL_CODES = frozenset({
    "options_bounds_exceeded",
    "supervisor_response_invalid",
    "schema_unavailable",
    "shape_mismatch",
    "unknown_type",
    "changes_invalid",
    "changes_empty",
    "too_many_changes",
    "duplicate_path",
    "overlapping_paths",
    "path_not_leaf",
    "index_invalid",
    "not_in_schema",
    "path_withheld",
    "path_read_only",
    "value_withheld",
    "value_invalid",
    "type_mismatch",
    "not_in_choices",
    "length_out_of_range",
    "value_out_of_range",
    "coercion_change",
    "unset_key",
    "no_change",
    "would_drop_keys",
    "review_too_long",
    "review_unrepresentable",
})

# The approval page shows a field name in at most 160 characters and a value
# in at most 500 (A2-R1-03). A changed path or value that does not fit is
# refused, never cut: every approved change must be shown in full.
REVIEW_FIELD_CHARS = 160
REVIEW_VALUE_CHARS = 500


def review_field_name(path: Any) -> str:
    """One options path as the review names it, e.g. ``options["a"][0]``."""

    segments = path if isinstance(path, (list, tuple)) else []
    return "options" + "".join(
        f"[{json.dumps(segment, ensure_ascii=False)}]" for segment in segments
    )


def review_value_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# A2-R1-03: the page shows every character of category C as the same
# replacement mark and HTML collapses a run of spaces, so two distinct texts
# can look the same there. JSON already escapes U+0000-U+001F, quotes and
# backslashes. A review text is shown faithfully only when it has no other
# category C character, no line or paragraph separator, no space but U+0020,
# no run of spaces, no default-ignorable or blank-glyph code point, and is in
# NFC (a decomposed accent looks like the composed one). Lookalike letters
# from different scripts stay distinct code points and are not screened.
_INVISIBLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160),
    (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E),
    (0x2060, 0x206F), (0x2800, 0x2800), (0x3164, 0x3164), (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)


def _shown_faithfully(character: str) -> bool:
    category = unicodedata.category(character)
    if category[0] == "C" or category in ("Zl", "Zp"):
        return False
    if category == "Zs" and character != " ":
        return False
    point = ord(character)
    return not any(low <= point <= high for low, high in _INVISIBLE)


def review_representable(text: str) -> bool:
    """Whether the approval page shows ``text`` unlike any other text."""

    return (
        "  " not in text
        and all(_shown_faithfully(character) for character in text)
        and unicodedata.normalize("NFC", text) == text
    )

# Index wildcard for a reviewed entry's path. It matches only an int
# segment; a dict key that is literally "*" is an ordinary string segment.
INDEX = type("IndexWildcard", (), {"__repr__": lambda self: "INDEX"})()

_CONTAINS = (
    "password", "passwd", "passphrase", "passcode", "secret", "token", "apikey",
    "accesscode", "credential", "cookie", "privatekey", "authorization",
    "webhook", "bearer",
)
_TOKENS = frozenset({
    "pass", "pwd", "key", "auth", "pin", "psk", "otp", "cert", "private",
    "session", "salt",
})
_ACRONYM = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_LETTER_DIGIT = re.compile(r"(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])")
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")


class OptionsRefusal(Exception):
    """A closed refusal. ``path`` is set only when O1 allows naming it."""

    def __init__(self, code: str, *, path: list[Any] | None = None, count: int | None = None):
        if code not in REFUSAL_CODES:
            code = "supervisor_response_invalid"
        super().__init__(code)
        self.code = code
        self.path = path
        self.count = count

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"code": self.code}
        if self.path is not None:
            result["path"] = list(self.path)
        if self.count is not None:
            result["count"] = self.count
        return result


@dataclass(frozen=True)
class FieldEntry:
    """One reviewed field (E3). Adding one is a reviewed code change."""

    slug: str
    path: tuple[Any, ...]
    type: str
    format: str | None
    multiple: bool
    versions: tuple[str, ...]
    mode: str  # "read" or "read_write"
    reason: str


# E3 registry. Empty at 2.19.0: the acceptance add-on (core_vlc 1.2.0)
# publishes no options schema, so it needs no entry (A1 section 7.3).
REVIEWED_FIELDS: tuple[FieldEntry, ...] = ()


def registry_problems(entries: Iterable[FieldEntry]) -> list[str]:
    """Why each entry is not acceptable; empty when the registry is valid (T16)."""

    problems = []
    for entry in entries:
        if not isinstance(entry.slug, str) or not entry.slug:
            problems.append("slug")
        if not entry.path or not all(
            segment is INDEX or (type(segment) is str and segment) for segment in entry.path
        ):
            problems.append("path")
        if entry.type not in SCALAR_TYPES:
            problems.append("type")
        if type(entry.multiple) is not bool:
            problems.append("multiple")
        if (
            not entry.versions
            or not isinstance(entry.versions, tuple)
            or not all(
                type(v) is str and v and not any(c in v for c in "<>=*~^,") for v in entry.versions
            )
        ):
            problems.append("versions")
        if entry.mode not in ("read", "read_write"):
            problems.append("mode")
        if not isinstance(entry.reason, str) or not entry.reason.strip():
            problems.append("reason")
        named = [segment for segment in entry.path if type(segment) is str]
        if entry.format == "password" or credential_named(named):
            problems.append("vetoed")
    return problems


# --- names ------------------------------------------------------------------


def name_tokens(segment: str) -> list[str]:
    """Split one key into lowercase tokens (O1 veto 2)."""

    text = _ACRONYM.sub(r"\1 \2", segment)
    text = _CAMEL.sub(r"\1 \2", text)
    text = _LETTER_DIGIT.sub(" ", text)
    return [token.lower() for token in _NON_ALNUM.split(text) if token]


def credential_named(path: Iterable[Any]) -> bool:
    """True when any string segment of ``path`` names a credential."""

    above: list[str] = []
    for segment in path:
        if type(segment) is not str:
            continue
        tokens = name_tokens(segment)
        joined = "".join(tokens)
        if any(term in joined for term in _CONTAINS):
            return True
        if any(token in _TOKENS for token in tokens):
            return True
        normalized = "_".join(tokens)
        if key_category(normalized, tuple(above)) is not None:
            return True
        above.append(normalized)
    return False


def is_secret_reference(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower().startswith("!secret")


def value_screened(value: str) -> bool:
    """True when a string value must not be shown (O1 veto 4)."""

    result = sanitize_untrusted_data(value, known_secrets=secret_set.values())
    if (
        result.value != value
        or result.redacted_field_count
        or result.truncated_field_count
        or result.failed_closed
        or result.marker_collision_count
    ):
        return True
    if secret_set.contains(value):
        return True
    if "-----BEGIN" in value:
        return True
    if "://" in value:
        try:
            parts = urlsplit(value)
        except ValueError:
            return True
        if "@" in parts.netloc or "?" in value or "#" in value:
            return True
    return False


# --- canonical JSON, bounds and digests -------------------------------------


def canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=True
    ).encode("ascii")


def _depth_and_leaves(value: Any, depth: int, limits: list[int]) -> None:
    """Fail on the first excess; never walks past a bound."""

    if depth > MAX_DEPTH:
        raise OptionsRefusal("options_bounds_exceeded")
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise OptionsRefusal("supervisor_response_invalid")
            if len(key) > MAX_KEY_CHARS:
                raise OptionsRefusal("options_bounds_exceeded")
            _depth_and_leaves(child, depth + 1, limits)
    elif isinstance(value, list):
        for child in value:
            _depth_and_leaves(child, depth + 1, limits)
    else:
        limits[0] += 1
        if limits[0] > MAX_LEAVES:
            raise OptionsRefusal("options_bounds_exceeded")
        if isinstance(value, float) and not math.isfinite(value):
            raise OptionsRefusal("supervisor_response_invalid")
        if isinstance(value, str) and len(value) > MAX_STRING_CHARS:
            raise OptionsRefusal("options_bounds_exceeded")


def check_options_bounds(options: Any) -> None:
    if not isinstance(options, dict):
        raise OptionsRefusal("supervisor_response_invalid")
    try:
        size = len(canonical(options))
    except (TypeError, ValueError):
        raise OptionsRefusal("supervisor_response_invalid") from None
    if size > MAX_OPTIONS_BYTES:
        raise OptionsRefusal("options_bounds_exceeded")
    # Depth is a leaf's path length: the root dict is 0, so a value at
    # path length 8 passes and one at 9 refuses (O0b).
    _depth_and_leaves(options, 0, [0])


def _schema_nodes(schema: Any, depth: int, count: list[int]) -> None:
    if depth > MAX_DEPTH:
        raise OptionsRefusal("options_bounds_exceeded")
    if not isinstance(schema, list):
        raise OptionsRefusal("supervisor_response_invalid")
    for node in schema:
        count[0] += 1
        if count[0] > MAX_SCHEMA_NODES:
            raise OptionsRefusal("options_bounds_exceeded")
        if not isinstance(node, dict) or type(node.get("name")) is not str:
            raise OptionsRefusal("supervisor_response_invalid")
        if len(node["name"]) > MAX_KEY_CHARS:
            raise OptionsRefusal("options_bounds_exceeded")
        if node.get("type") == "schema":
            _schema_nodes(node.get("schema"), depth + 1, count)


def check_schema_bounds(schema: Any) -> None:
    """``None`` is allowed (a bool raw schema, F1); anything else is checked."""

    if schema is None:
        return
    try:
        size = len(canonical(schema))
    except (TypeError, ValueError):
        raise OptionsRefusal("supervisor_response_invalid") from None
    if size > MAX_SCHEMA_BYTES:
        raise OptionsRefusal("options_bounds_exceeded")
    _schema_nodes(schema, 1, [0])


def check_bounds(options: Any, schema: Any) -> None:
    check_options_bounds(options)
    check_schema_bounds(schema)


# The digest key exists only in this process (O7, e3 C). A restart between
# plan and apply makes every stored digest stale, so the plan is refused.
_PROCESS_DIGEST_KEY = secrets.token_bytes(32)
_FULL_LABEL = b"addon_options.full.v1\x00"
_WITHHELD_LABEL = b"addon_options.withheld.v1\x00"


def full_digest(options: Mapping[str, Any]) -> str:
    return hmac.new(_PROCESS_DIGEST_KEY, _FULL_LABEL + canonical(options), hashlib.sha256).hexdigest()


def withheld_digest(pairs: Iterable[tuple[list[Any], Any]]) -> str:
    ordered = sorted(([list(path), value] for path, value in pairs), key=lambda p: path_sort_key(p[0]))
    return hmac.new(
        _PROCESS_DIGEST_KEY, _WITHHELD_LABEL + canonical(ordered), hashlib.sha256
    ).hexdigest()


def schema_digest(schema: Any) -> str | None:
    return None if schema is None else hashlib.sha256(canonical(schema)).hexdigest()


def digests_equal(left: Any, right: Any) -> bool:
    return isinstance(left, str) and isinstance(right, str) and hmac.compare_digest(left, right)


def path_sort_key(path: Iterable[Any]) -> tuple[tuple[int, Any], ...]:
    return tuple((0, segment) if type(segment) is int else (1, str(segment)) for segment in path)


# --- schema model -----------------------------------------------------------


@dataclass(frozen=True)
class Node:
    name: str
    type: str
    format: str | None
    multiple: bool
    choices: tuple[str, ...] | None
    length_min: float | None
    length_max: float | None
    children: Mapping[str, "Node"] | None

    @property
    def known(self) -> bool:
        return self.type in NODE_TYPES

    @property
    def device_select(self) -> bool:
        return self.type == "select" and any(c.startswith("/dev/") for c in (self.choices or ()))


def _number(value: Any) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


def parse_schema(schema: list[Any]) -> dict[str, Node]:
    nodes: dict[str, Node] = {}
    for raw in schema:
        kind = raw.get("type")
        children = None
        if kind == "schema":
            children = parse_schema(raw.get("schema"))
        choices = raw.get("options")
        if kind == "select":
            choices = (
                tuple(choices)
                if isinstance(choices, list) and all(type(c) is str for c in choices)
                else None
            )
        else:
            choices = None
        fmt = raw.get("format")
        multiple = raw.get("multiple", False)
        if raw["name"] in nodes:
            raise OptionsRefusal("supervisor_response_invalid")
        nodes[raw["name"]] = Node(
            name=raw["name"],
            type=kind if isinstance(kind, str) else "",
            format=fmt if isinstance(fmt, str) else None,
            multiple=multiple is True,
            choices=choices,
            length_min=_number(raw.get("lengthMin")),
            length_max=_number(raw.get("lengthMax")),
            children=children,
        )
    return nodes


# --- classification ---------------------------------------------------------


@dataclass
class Classification:
    """O1 for one app's options. Never holds a withheld value outside ``_withheld_pairs``."""

    schema_available: bool
    shown: list[dict[str, Any]] = field(default_factory=list)
    withheld: list[dict[str, Any]] = field(default_factory=list)
    unnamed: dict[str, int] = field(default_factory=dict)
    shape_mismatch: bool = False
    unknown_type: bool = False
    _withheld_pairs: list[tuple[list[Any], Any]] = field(default_factory=list, repr=False)

    def withheld_state_map(self) -> dict[str, Any]:
        return {
            "named": sorted(
                (dict(entry) for entry in self.withheld), key=lambda e: path_sort_key(e["path"])
            ),
            "unnamed": dict(sorted(self.unnamed.items())),
        }

    def withheld_digest(self) -> str:
        return withheld_digest(self._withheld_pairs)

    def shown_entries(self) -> list[dict[str, Any]]:
        return sorted((dict(entry) for entry in self.shown), key=lambda e: path_sort_key(e["path"]))

    def shown_at(self, path: list[Any]) -> dict[str, Any] | None:
        for entry in self.shown:
            if entry["path"] == path and _same_segments(entry["path"], path):
                return entry
        return None

    def output(self) -> dict[str, Any]:
        """The read output (O2), bounded; counts only past the bounds."""

        named = self.withheld_state_map()["named"]
        shown = self.shown_entries()
        result: dict[str, Any] = {
            "options_shown": [],
            "options_withheld": [],
            # A1-05: the largest the counts can grow, reserved up front.
            "options_withheld_overflow": {reason: len(named) for reason in REASONS},
            "options_withheld_unnamed": dict(sorted(self.unnamed.items())),
            "schema_available": self.schema_available,
            "classifier_version": CLASSIFIER_VERSION,
            "effective_values": True,
            "truncated": False,
            "options_shown_omitted": len(shown),
        }
        budget = OPTIONS_OUTPUT_BYTES - len(canonical(result))
        del result["options_shown_omitted"]
        overflow: dict[str, int] = {}
        for index, entry in enumerate(named):
            # A1-05: withheld names share the output bound; past the count
            # or the bytes, a name becomes a count under its reason.
            cost = len(canonical(entry)) + 1
            if index >= MAX_NAMED_WITHHELD or cost > budget:
                if index < MAX_NAMED_WITHHELD:
                    result["truncated"] = True
                overflow[entry["reason"]] = overflow.get(entry["reason"], 0) + 1
                continue
            budget -= cost
            result["options_withheld"].append(entry)
        result["options_withheld_overflow"] = dict(sorted(overflow.items()))
        for entry in shown:
            item = {"path": entry["path"], "value": entry["value"]}
            cost = len(canonical(item)) + 1
            if cost > budget:
                result["truncated"] = True
                result["options_shown_omitted"] = result.get("options_shown_omitted", 0) + 1
                continue
            budget -= cost
            result["options_shown"].append(item)
        return result


def _same_segments(left: list[Any], right: list[Any]) -> bool:
    return len(left) == len(right) and all(type(a) is type(b) and a == b for a, b in zip(left, right))


def _entry_for(slug: str, path: list[Any], entries: Iterable[FieldEntry]) -> FieldEntry | None:
    for entry in entries:
        if entry.slug != slug or len(entry.path) != len(path):
            continue
        if all(
            (want is INDEX and type(have) is int) or (type(want) is str and type(have) is str and want == have)
            for want, have in zip(entry.path, path)
        ):
            return entry
    return None


def _value_type_ok(node_type: str, value: Any) -> bool:
    if node_type == "boolean":
        return type(value) is bool
    if node_type in ("string", "select"):
        return type(value) is str
    if node_type == "integer":
        return type(value) is int
    if node_type == "float":
        return type(value) in (int, float) and math.isfinite(value)
    return False


def state_of(value: Any) -> str:
    if value is None:
        return "unset"
    if is_secret_reference(value):
        return "reference"
    return "set"


def leaf_verdict(
    slug: str,
    version: str | None,
    path: list[Any],
    node: Node,
    value: Any,
    entries: Iterable[FieldEntry],
) -> tuple[str | None, bool]:
    """(withhold reason or None, writable) for one scalar leaf value (O1)."""

    if not node.known:
        return "unknown_type", False
    if any(type(s) is str and len(s) > MAX_KEY_CHARS for s in path):
        return "name_too_long", False
    if node.format == "password":
        return "password_type", False
    if credential_named(path):
        return "credential_name", False
    if is_secret_reference(value):
        return "secret_reference", False
    if isinstance(value, str) and value_screened(value):
        return "value_screened", False
    if node.type == "boolean":
        return (None, True) if type(value) is bool else ("value_type_mismatch", False)
    if node.type == "select" and node.choices is not None and not node.device_select:
        if type(value) is not str:
            return "value_type_mismatch", False
        if value in node.choices:
            return None, True
    entry = _entry_for(slug, path, entries)
    if entry is None:
        return "needs_review", False
    if (entry.type, entry.format, entry.multiple) != (node.type, node.format, node.multiple):
        return "entry_type_changed", False
    if version is None or version not in entry.versions:
        return "entry_version_unreviewed", False
    if not _value_type_ok(node.type, value):
        return "value_type_mismatch", False
    if node.type == "select" and (node.choices is None or value not in node.choices):
        return "needs_review", False
    return None, entry.mode == "read_write"


def classify(
    slug: str,
    version: str | None,
    options: Mapping[str, Any],
    schema: list[Any] | None,
    *,
    entries: Iterable[FieldEntry] | None = None,
) -> Classification:
    """Classify every leaf. Callers run ``check_bounds`` first."""

    entries = tuple(REVIEWED_FIELDS if entries is None else entries)
    result = Classification(schema_available=schema is not None)
    if schema is None:
        count = _leaf_count(options)
        if count:
            result.unnamed["schema_unavailable"] = count
        result._withheld_pairs.append(([], dict(options)))
        return result
    nodes = parse_schema(schema)
    _walk_dict(result, slug, version, options, nodes, [], entries)
    return result


def _leaf_count(value: Any) -> int:
    if isinstance(value, dict):
        return sum(_leaf_count(v) for v in value.values()) or 0
    if isinstance(value, list):
        return sum(_leaf_count(v) for v in value)
    return 1


def _withhold(result: Classification, path: list[Any], reason: str, value: Any) -> None:
    result._withheld_pairs.append((list(path), value))
    if reason in UNNAMED_REASONS:
        result.unnamed[reason] = result.unnamed.get(reason, 0) + max(1, _leaf_count(value))
        return
    if reason == "shape_mismatch":
        result.shape_mismatch = True
    if reason == "unknown_type":
        result.unknown_type = True
    state = state_of(value) if not isinstance(value, (dict, list)) else "set"
    result.withheld.append({"path": list(path), "state": state, "reason": reason})


def _walk_dict(result, slug, version, values, nodes, path, entries) -> None:
    for key, value in values.items():
        child_path = [*path, key]
        node = nodes.get(key)
        if len(key) > MAX_KEY_CHARS:
            _withhold(result, child_path, "name_too_long", value)
        elif node is None:
            _withhold(result, child_path, "not_in_schema", value)
        else:
            _walk_node(result, slug, version, value, node, child_path, entries)


def _walk_node(result, slug, version, value, node: Node, path, entries) -> None:
    if node.type == "schema":
        if node.multiple:
            if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
                _withhold(result, path, "shape_mismatch", value)
                return
            for index, item in enumerate(value):
                _walk_dict(result, slug, version, item, node.children or {}, [*path, index], entries)
            return
        if not isinstance(value, dict):
            _withhold(result, path, "shape_mismatch", value)
            return
        _walk_dict(result, slug, version, value, node.children or {}, path, entries)
        return
    if node.multiple:
        if not isinstance(value, list) or any(isinstance(item, (dict, list)) for item in value):
            _withhold(result, path, "shape_mismatch", value)
            return
        for index, item in enumerate(value):
            _leaf(result, slug, version, item, node, [*path, index], entries)
        return
    if isinstance(value, (dict, list)):
        _withhold(result, path, "shape_mismatch", value)
        return
    _leaf(result, slug, version, value, node, path, entries)


def _leaf(result, slug, version, value, node, path, entries) -> None:
    reason, writable = leaf_verdict(slug, version, path, node, value, entries)
    if reason is not None:
        _withhold(result, path, reason, value)
        return
    result.shown.append({"path": list(path), "value": value, "writable": writable})


# --- preservation -----------------------------------------------------------


def drops_keys(options: Mapping[str, Any], schema: list[Any] | None) -> int:
    """How many keys Supervisor would drop from ``options`` (F4); 0 when none.

    A key with no schema node, at any level, is dropped; so is one whose
    node has a type outside F9's list (A1-02).
    """

    if schema is None:
        return max(1, len(options))
    return _drops(options, parse_schema(schema))


def _drops(values: Mapping[str, Any], nodes: Mapping[str, Node]) -> int:
    dropped = 0
    for key, value in values.items():
        node = nodes.get(key)
        if node is None or not node.known:
            dropped += 1
            continue
        if node.type == "schema":
            items = value if node.multiple and isinstance(value, list) else [value]
            for item in items:
                if isinstance(item, dict):
                    dropped += _drops(item, node.children or {})
    return dropped


def coerced_path(options: Mapping[str, Any], schema: list[Any]) -> list[Any] | None:
    """The first leaf Supervisor would store in another form, or None (A2-R1-06).

    Supervisor validates and stores the whole dict: ``vol.Coerce(int)`` makes
    ``"03"`` ``3``, ``vol.Coerce(float)`` makes ``1`` ``1.0`` and
    ``vol.Boolean()`` makes ``"true"`` ``True``. A replacement may change only
    the planned values, so every leaf must already be in its stored form. A
    ``!secret`` reference is stored as written; an unset (None) value is
    refused by Supervisor's own validation, so neither is a silent change.
    """

    return _coerced(options, parse_schema(schema), [])


def _coerced(values: Mapping[str, Any], nodes: Mapping[str, Node], path: list[Any]) -> list[Any] | None:
    for key, value in values.items():
        node = nodes.get(key)
        if node is None:
            continue
        child = [*path, key]
        items = list(enumerate(value)) if node.multiple and isinstance(value, list) else [(None, value)]
        for index, item in items:
            item_path = child if index is None else [*child, index]
            if node.type == "schema":
                if not isinstance(item, dict):
                    return item_path
                found = _coerced(item, node.children or {}, item_path)
                if found is not None:
                    return found
            elif not _stored_form(node.type, item):
                return item_path
    return None


def _stored_form(node_type: str, value: Any) -> bool:
    if value is None or (isinstance(value, str) and value.startswith("!secret ")):
        return True
    if node_type == "boolean":
        return type(value) is bool
    if node_type == "integer":
        return type(value) is int
    if node_type == "float":
        return type(value) is float
    if node_type in ("string", "select"):
        return type(value) is str
    return False


# --- plan checks (O3) -------------------------------------------------------


@dataclass(frozen=True)
class PlannedChange:
    path: list[Any]
    before: Any
    after: Any

    def as_dict(self) -> dict[str, Any]:
        return {"path": list(self.path), "before": self.before, "after": self.after}


def validate_changes_shape(changes: Any) -> list[tuple[list[Any], Any]]:
    """Structural checks that need no Supervisor data (O3, O0b)."""

    if not isinstance(changes, list):
        raise OptionsRefusal("changes_invalid")
    if not changes:
        raise OptionsRefusal("changes_empty")
    if len(changes) > MAX_CHANGES:
        raise OptionsRefusal("too_many_changes", count=len(changes))
    parsed: list[tuple[list[Any], Any]] = []
    for item in changes:
        if not isinstance(item, dict) or set(item) != {"path", "value"}:
            raise OptionsRefusal("changes_invalid")
        path, value = item["path"], item["value"]
        if (
            not isinstance(path, list)
            or not path
            or len(path) > MAX_DEPTH
            or type(path[0]) is not str
        ):
            raise OptionsRefusal("changes_invalid")
        for segment in path:
            if type(segment) is str:
                if not segment or len(segment) > MAX_KEY_CHARS:
                    raise OptionsRefusal("options_bounds_exceeded")
            elif type(segment) is not int:
                raise OptionsRefusal("index_invalid")
        if value is None:
            raise OptionsRefusal("unset_key")
        if type(value) not in (str, bool, int, float):
            raise OptionsRefusal("value_invalid")
        if type(value) is float and not math.isfinite(value):
            raise OptionsRefusal("value_invalid")
        if type(value) is str and len(value) > MAX_STRING_CHARS:
            raise OptionsRefusal("options_bounds_exceeded")
        parsed.append((list(path), value))
    keys = [path_sort_key(path) for path, _ in parsed]
    if len(set(keys)) != len(keys):
        raise OptionsRefusal("duplicate_path")
    for left in keys:
        for right in keys:
            if left != right and right[: len(left)] == left:
                raise OptionsRefusal("overlapping_paths")
    return parsed


def _resolve(options: Mapping[str, Any], nodes: Mapping[str, Node], path: list[Any]) -> tuple[Node, Any]:
    """The leaf node and current value at ``path``; refuses anything else."""

    container: Any = options
    level = nodes
    node: Node | None = None
    in_list = False
    for position, segment in enumerate(path):
        if type(segment) is int:
            if node is None or not node.multiple or not in_list:
                raise OptionsRefusal("index_invalid")
            if not isinstance(container, list) or not 0 <= segment < len(container):
                raise OptionsRefusal("index_invalid")
            container = container[segment]
            in_list = False
            if node.type == "schema":
                level = node.children or {}
            continue
        if in_list:
            raise OptionsRefusal("path_not_leaf")
        node = level.get(segment)
        if node is None:
            raise OptionsRefusal("not_in_schema")
        if not isinstance(container, dict):
            raise OptionsRefusal("shape_mismatch")
        if segment not in container or container[segment] is None:
            raise OptionsRefusal("unset_key", path=path[: position + 1])
        container = container[segment]
        in_list = node.multiple
        if node.type == "schema" and not node.multiple:
            level = node.children or {}
    if node is None or node.type == "schema" or in_list:
        raise OptionsRefusal("path_not_leaf")
    return node, container


def _local_value_check(node: Node, value: Any) -> None:
    """The O5 local diagnostics for one changed value."""

    if node.type == "boolean":
        ok = type(value) is bool
    elif node.type in ("string", "select"):
        ok = type(value) is str
    elif node.type == "integer":
        ok = type(value) is int
    elif node.type == "float":
        ok = type(value) is float
    else:
        ok = False
    if not ok:
        raise OptionsRefusal("type_mismatch")
    if node.type == "select" and (node.choices is None or value not in node.choices):
        raise OptionsRefusal("not_in_choices")
    if node.type == "string":
        if (node.length_min is not None and len(value) < node.length_min) or (
            node.length_max is not None and len(value) > node.length_max
        ):
            raise OptionsRefusal("length_out_of_range")
    if node.type in ("integer", "float"):
        if (node.length_min is not None and value < node.length_min) or (
            node.length_max is not None and value > node.length_max
        ):
            raise OptionsRefusal("value_out_of_range")
    coerced = {"integer": int, "float": float, "string": str, "select": str}.get(node.type, lambda v: v)(value)
    if type(coerced) is not type(value) or coerced != value:
        raise OptionsRefusal("coercion_change")


@dataclass(frozen=True)
class OptionsPlanCandidate:
    changes: tuple[PlannedChange, ...]
    candidate: dict[str, Any]


def plan_changes(
    slug: str,
    version: str | None,
    options: Mapping[str, Any],
    schema: list[Any] | None,
    classification: Classification,
    changes: Any,
    *,
    entries: Iterable[FieldEntry] | None = None,
) -> OptionsPlanCandidate:
    """Every O3 refusal, in memory, before any POST of any kind."""

    entries = tuple(REVIEWED_FIELDS if entries is None else entries)
    parsed = validate_changes_shape(changes)
    if schema is None:
        raise OptionsRefusal("schema_unavailable")
    if classification.shape_mismatch:
        raise OptionsRefusal("shape_mismatch")
    if classification.unknown_type:
        raise OptionsRefusal("unknown_type")
    nodes = parse_schema(schema)
    planned = []
    candidate = copy.deepcopy(dict(options))
    for path, value in parsed:
        node, before = _resolve(options, nodes, path)
        shown = classification.shown_at(path)
        if shown is None:
            raise OptionsRefusal("path_withheld", path=path if _nameable(nodes, path) else None)
        if not shown["writable"]:
            raise OptionsRefusal("path_read_only", path=path)
        _local_value_check(node, value)
        reason, _writable = leaf_verdict(slug, version, path, node, value, entries)
        if reason is not None:
            raise OptionsRefusal("value_withheld", path=path)
        if type(before) is type(value) and before == value:
            raise OptionsRefusal("no_change", path=path)
        if (
            len(review_field_name(path)) > REVIEW_FIELD_CHARS
            or len(review_value_text(before)) > REVIEW_VALUE_CHARS
            or len(review_value_text(value)) > REVIEW_VALUE_CHARS
        ):
            raise OptionsRefusal("review_too_long", path=path)
        if not all(
            review_representable(text)
            for text in (
                review_field_name(path),
                review_value_text(before),
                review_value_text(value),
            )
        ):
            raise OptionsRefusal("review_unrepresentable", path=path)
        _assign(candidate, path, value)
        planned.append(PlannedChange(path, before, value))
    dropped = drops_keys(candidate, schema)
    if dropped:
        raise OptionsRefusal("would_drop_keys", count=dropped)
    coerced = coerced_path(candidate, schema)
    if coerced is not None:
        raise OptionsRefusal("coercion_change", path=coerced if _nameable(nodes, coerced) else None)
    check_options_bounds(candidate)
    planned.sort(key=lambda c: path_sort_key(c.path))
    return OptionsPlanCandidate(tuple(planned), candidate)


def _nameable(nodes: Mapping[str, Node], path: list[Any]) -> bool:
    level: Mapping[str, Node] = nodes
    for segment in path:
        if type(segment) is int:
            continue
        node = level.get(segment)
        if node is None or len(segment) > MAX_KEY_CHARS:
            return False
        level = node.children or {}
    return True


def _assign(target: Any, path: list[Any], value: Any) -> None:
    for segment in path[:-1]:
        target = target[segment]
    target[path[-1]] = value


def apply_changes(options: Mapping[str, Any], changes: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """S1's options with only the planned ``after`` values substituted (O4 step 4)."""

    body = copy.deepcopy(dict(options))
    for change in changes:
        _assign(body, list(change["path"]), change["after"])
    return body


def value_at(options: Any, path: list[Any]) -> tuple[bool, Any]:
    current = options
    for segment in path:
        if type(segment) is int:
            if not isinstance(current, list) or not 0 <= segment < len(current):
                return False, None
        elif not isinstance(current, dict) or segment not in current:
            return False, None
        current = current[segment]
    return True, current


# --- password check (O5, F8) ------------------------------------------------


def password_check_result(pwned: Any) -> str:
    """The closed value for Supervisor's ``pwned`` field; never "not pwned"."""

    if pwned is True:
        return "match_found"
    if pwned is None:
        return "failed_enforced"
    return "no_match_or_not_checked"


# --- disclosures (O3, O4, O13, O14) -----------------------------------------

TAKES_EFFECT_TEXT = "The new options take effect at the add-on's next start; this plan does not restart the add-on."
OVERRIDE_TEXT = (
    "After this write, every effective value, including values the add-on inherits "
    "from its defaults, is stored as an override; a later change to the add-on's "
    "defaults no longer reaches those keys."
)
RESIDUAL_RACE_TEXT = (
    "Supervisor has no compare-and-set: a write to this add-on's options by "
    "anything other than Engineering between Engineering's last read and its "
    "write is overwritten, and if it changed a value that is not shown, the "
    "read-back cannot see the loss."
)
CONSEQUENCE_TEXT = (
    "A wrong value can stop the add-on at its next start; a boolean or choice "
    "can change the add-on's security posture or log exposure."
)
PASSWORD_CHECK_TEXT = (
    "Validating options can make Supervisor send a five-character SHA-1 prefix "
    "of each password-typed value to api.pwnedpasswords.com when its password "
    "check setting is on; Engineering makes no outbound call itself."
)
ROLLBACK_SPLIT_TEXT = (
    "A rollback restores effective values of the changed paths only, not the "
    "earlier split between stored overrides and inherited defaults."
)
DISCLOSURES = (TAKES_EFFECT_TEXT, OVERRIDE_TEXT, RESIDUAL_RACE_TEXT, CONSEQUENCE_TEXT, PASSWORD_CHECK_TEXT)


# --- read-back (O6) and rollback descriptor (O8) ----------------------------


def mismatch_paths(
    expected: Any, observed: Any, nodes: Mapping[str, Node] | None, path: list[Any] | None = None
) -> tuple[list[list[Any]], int]:
    """Differing leaf paths: (nameable paths, count of unnamed ones)."""

    path = path or []
    named: list[list[Any]] = []
    unnamed = 0
    if isinstance(expected, dict) and isinstance(observed, dict):
        for key in sorted(set(expected) | set(observed)):
            node = (nodes or {}).get(key) if nodes is not None else None
            child_nodes = node.children if node is not None and node.type == "schema" else None
            if key not in expected or key not in observed:
                if node is not None and len(key) <= MAX_KEY_CHARS:
                    named.append([*path, key])
                else:
                    unnamed += 1
                continue
            sub_named, sub_unnamed = (
                mismatch_paths(expected[key], observed[key], child_nodes, [*path, key])
                if node is not None
                else (([], 1) if canonical(expected[key]) != canonical(observed[key]) else ([], 0))
            )
            named.extend(sub_named)
            unnamed += sub_unnamed
        return named, unnamed
    if isinstance(expected, list) and isinstance(observed, list) and len(expected) == len(observed):
        for index, (left, right) in enumerate(zip(expected, observed)):
            sub_named, sub_unnamed = mismatch_paths(left, right, nodes, [*path, index])
            named.extend(sub_named)
            unnamed += sub_unnamed
        return named, unnamed
    if canonical(expected) != canonical(observed):
        named.append(path)
    return named, unnamed
