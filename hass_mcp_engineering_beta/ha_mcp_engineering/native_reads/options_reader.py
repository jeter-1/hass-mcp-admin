"""Stored config-entry options from Core's ``.storage/core.config_entries``
(HAMCP-643 and HAMCP-601, decisions D29 and D31(1), release 2.16.0).

Josh's decision "QR A" (D29, architect record 2026-12-08) lets the native
reads take the options of a config entry from the one file Core keeps them
in, on the add-on's existing read-only configuration mount, so that
``ha_search`` can match flow-helper option bodies and ``list_config_entries``
can return an integration's options without opening an options flow; since
HAMCP-676 (release 2.17.0) ``list_helpers`` with ``include_options`` returns a
config-flow helper's options from the same read; since HAMCP-580 (release
2.18.0, Josh's D54) the dependency index builds a UI template helper's
configuration from it (``dependency.ui_template_helpers``). It
reverses the "``.storage`` is denied" rule (RCG-020, HAMCP-162 L1) for THIS
file and THIS purpose only: ``search.config_files._floor_denies`` and
``upstream_yaml_reader._L2_SEGMENTS`` are unchanged, so every other reader
and every other path still refuses ``.storage``.

What is read. One file, named by constants here (:func:`read_entry_options`
takes no path): ``<base>/.storage/core.config_entries`` for the first base of
``search.config_files.DEFAULT_BASES`` that holds it. Home Assistant Core
2026.12.0 writes ``{"version": 1, "minor_version": 5, "key":
"core.config_entries", "data": {"entries": [...]}}``
(``helpers/storage.py`` envelope, ``config_entries.py`` ``STORAGE_VERSION``
and ``STORAGE_VERSION_MINOR``). Of each entry only ``entry_id``, ``domain``,
``disabled_by``, ``source`` and ``options`` are read. ``data`` (the entry's
credentials), ``unique_id``, ``subentries``, ``discovery_keys``, ``title`` and
every ``pref_*`` field are never copied out of the parsed document, which is
dropped when the call returns and is never logged. Core saves with a one second
delay, so the file can lag the live state by about a second: every reply that
uses it discloses ``options_source: "stored_file"`` and the file's mtime.

Opening. The base is resolved with ``realpath`` (the same step as the
configuration read), ``.storage`` is opened relative to it as a directory
without following a link, and the file relative to that directory without
following a link, non-blocking. The open must be a regular file, and the
``/proc/self/fd`` link must equal the expected path. A symlink, FIFO,
directory or device is refused. The read is chunked and capped at 4 MiB: a
larger file is refused whole and never partly parsed.

Version rule (architect ruling Q2, 2026-12-08). The envelope must be a mapping
with ``key == "core.config_entries"``, ``version == 1`` and an integer
``minor_version`` of at least 5, none of them a bool. An unknown MAJOR or a
minor below 5 is ``storage_version_unsupported``. A minor above the one this
code was written for (5) is accepted only while every entry passes the strict
shape check (a malformed entry at the known minor is skipped and counted, at a
newer minor it refuses the whole file as ``storage_shape_invalid``). The minor
the file was read at is returned for disclosure.

Redaction. Every option value reaches the result only through
:meth:`~..search.config_files._RuleK.withheld`, the configuration read's own
path rules and uniform screen (credential keys by canonical path, the
reference-marker collision, connection keys, the known secrets), and a
field-name denylist of this module's own. A withheld value becomes
:data:`WITHHELD` (the field name stays, so the shape is visible); a secret can
neither match a search nor be echoed. Caps: depth 8, 200 keys per mapping, 200
items per list, 8 192 characters per string, 32 KiB of projected options per
entry. A cut is counted in ``truncated``; an entry over the per-entry cap
keeps no options and is marked ``omitted``.

Failure. A closed cause, never partial data: ``storage_unavailable`` (no
mount or no file), ``storage_not_regular``, ``storage_too_large``,
``storage_unreadable``, ``storage_unparseable``,
``storage_version_unsupported``, ``storage_shape_invalid``. Logs carry causes
only: never text, paths or exception text. This module sends no Core command,
never imports an options-flow gateway and opens no other file.
"""

from __future__ import annotations

from dataclasses import dataclass
import errno
import itertools
import json
import logging
import math
import os
import re
import stat
from types import MappingProxyType
from typing import Any, Mapping
import unicodedata
from urllib.parse import unquote

from ..logging_config import log_event
from ..sanitization import TRUNCATION_SUFFIX
from ..search.config_files import DEFAULT_BASES, _RuleK, context_key
from .contracts import INTEGRATION_DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_DIR = ".storage"
STORAGE_FILE = "core.config_entries"
STORAGE_KEY = "core.config_entries"
STORAGE_VERSION = 1
KNOWN_STORAGE_MINOR = 5
MIN_STORAGE_MINOR = 5

MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 8
MAX_KEYS = 200
MAX_ITEMS = 200
MAX_STRING = 8_192
MAX_ENTRY_BYTES = 32 * 1024
_READ_CHUNK = 64 * 1024

SOURCE = "stored_file"
CAUSES = (
    "storage_unavailable",
    "storage_not_regular",
    "storage_too_large",
    "storage_unreadable",
    "storage_unparseable",
    "storage_version_unsupported",
    "storage_shape_invalid",
)

# Overridden by tests only; the public function takes no path.
_BASES = DEFAULT_BASES
_PROC_DIR = "/proc/self/fd"

ENTRY_ID = re.compile(r"[0-9A-Za-z]{1,64}\Z")

# Field names this module withholds beyond the configuration read's screen.
# Whole words of the key (split on non-alphanumerics and camel case).
_DENIED_WORDS = frozenset(
    {
        "signature", "webhook", "jwt", "hmac", "salt", "otp", "pairing",
        "password", "passwd", "pwd", "passphrase", "secret", "token", "credential",
        "credentials", "auth", "cookie", "bearer", "private", "session", "apikey",
    }
)
_DENIED_SEQUENCES = (("api", "key"), ("setup", "code"), ("access", "key"))
_WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")


class _Withheld:
    """The one value standing for a withheld or cut node."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "WITHHELD"


WITHHELD = _Withheld()


def _refusal(cause: str) -> ValueError:
    """A refusal is a plain ``ValueError`` whose one argument is a closed
    cause. The module defines no exception class of its own: the package's
    exception-name registry is closed (HAMCP-570)."""

    return ValueError(cause)


@dataclass(frozen=True, slots=True)
class StoredOptions:
    """One entry's stored options, screened.

    ``options`` is the screened tree (``WITHHELD`` marks a withheld or cut
    node) or ``None`` when ``omitted``. ``redacted`` counts withheld nodes;
    ``truncated`` is true when a depth, key, item or string cap cut the tree.
    """

    entry_id: str
    domain: str
    disabled: bool
    ignored: bool
    options: Any
    omitted: bool
    truncated: bool
    redacted: int


@dataclass(frozen=True, slots=True)
class OptionsRead:
    """The outcome of one read: ``status`` is ``read`` or ``failed``."""

    status: str
    cause: str | None
    storage_minor: int | None
    mtime: float | None
    basis: str | None
    entries: Mapping[str, StoredOptions]
    skipped: int
    source: str = SOURCE


def _failed(cause: str) -> OptionsRead:
    return OptionsRead("failed", cause, None, None, None, MappingProxyType({}), 0)


def read_entry_options(known_secrets: tuple[str, ...] = ()) -> OptionsRead:
    """Read the stored options of every config entry. Blocking: run it in a
    worker thread. Never raises; a failure is a closed ``cause``."""

    try:
        raw, mtime, basis = _read_file()
        return _parse(raw, mtime, basis, tuple(known_secrets))
    except ValueError as exc:
        cause = exc.args[0] if len(exc.args) == 1 else None
        if cause in CAUSES:
            _LOGGER.warning("Config entry options not read: %s", cause)
            return _failed(cause)
        return _unexpected(exc)
    except Exception as exc:  # noqa: BLE001 - fail closed; type name only.
        return _unexpected(exc)


def _unexpected(exc: Exception) -> OptionsRead:
    log_event(
        _LOGGER,
        logging.WARNING,
        "config_entry_options_read_failed",
        "Config entry options read failed unexpectedly.",
        context={"error_type": type(exc).__name__},
    )
    return _failed("storage_unreadable")


# ---------------------------------------------------------------------------
# Opening and reading the one file.


def _read_file() -> tuple[bytes, float, str]:
    for base, basis in _BASES:
        real = os.path.realpath(base)
        if not os.path.isdir(real):
            continue
        try:
            fd = _open_storage_file(real)
        except FileNotFoundError:
            continue
        try:
            status = _check_open(fd, os.path.join(real, STORAGE_DIR, STORAGE_FILE))
            return _read_capped(fd), status.st_mtime, basis
        finally:
            os.close(fd)
    raise _refusal("storage_unavailable")


def _open_storage_file(real: str) -> int:
    base_fd = _open(real, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, None)
    try:
        storage_fd = _open(
            STORAGE_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, base_fd
        )
        try:
            return _open(
                STORAGE_FILE,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                storage_fd,
            )
        finally:
            os.close(storage_fd)
    finally:
        os.close(base_fd)


def _open(name: str, flags: int, dir_fd: int | None) -> int:
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.ENXIO):
            raise _refusal("storage_not_regular") from None
        raise _refusal("storage_unreadable") from None


def _check_open(fd: int, expected: str) -> os.stat_result:
    try:
        status = os.fstat(fd)
        link = os.readlink(f"{_PROC_DIR}/{fd}")
    except OSError:
        raise _refusal("storage_unreadable") from None
    if not stat.S_ISREG(status.st_mode) or link != expected:
        raise _refusal("storage_not_regular")
    if status.st_size > MAX_FILE_BYTES:
        raise _refusal("storage_too_large")
    return status


def _read_capped(fd: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= MAX_FILE_BYTES:
        try:
            chunk = os.read(fd, min(_READ_CHUNK, MAX_FILE_BYTES + 1 - total))
        except OSError:
            raise _refusal("storage_unreadable") from None
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > MAX_FILE_BYTES:
        raise _refusal("storage_too_large")
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# Parsing: envelope, version, strict entry shape.


def _reject_constant(_name: str) -> Any:
    raise ValueError("json_constant")


def _finite_float(text: str) -> float:
    """A JSON number with a fraction or exponent; overflow to infinity is refused."""

    value = float(text)
    if not math.isfinite(value):
        raise ValueError("json_nonfinite")
    return value


def _is_int(value: Any) -> bool:
    return type(value) is int


def _parse(raw: bytes, mtime: float, basis: str, known_secrets: tuple[str, ...]) -> OptionsRead:
    try:
        document = json.loads(
            raw.decode("utf-8"), parse_constant=_reject_constant, parse_float=_finite_float
        )
    except (ValueError, RecursionError):
        raise _refusal("storage_unparseable") from None
    if type(document) is not dict or document.get("key") != STORAGE_KEY:
        raise _refusal("storage_shape_invalid")
    version, minor = document.get("version"), document.get("minor_version")
    if not _is_int(version) or not _is_int(minor):
        raise _refusal("storage_shape_invalid")
    if version != STORAGE_VERSION or minor < MIN_STORAGE_MINOR:
        raise _refusal("storage_version_unsupported")
    data = document.get("data")
    entries = data.get("entries") if type(data) is dict else None
    if type(entries) is not list:
        raise _refusal("storage_shape_invalid")
    rule = _RuleK(known_secrets)
    kept: dict[str, StoredOptions] = {}
    skipped = 0
    for raw_entry in entries:
        entry = _entry(rule, raw_entry)
        if entry is None or entry.entry_id in kept:
            if minor > KNOWN_STORAGE_MINOR:
                raise _refusal("storage_shape_invalid")
            skipped += 1
            continue
        kept[entry.entry_id] = entry
    return OptionsRead("read", None, minor, mtime, basis, MappingProxyType(kept), skipped)


def _entry(rule: _RuleK, raw: Any) -> StoredOptions | None:
    """The strict shape check of one entry; None when it is malformed."""

    if type(raw) is not dict:
        return None
    entry_id, domain = raw.get("entry_id"), raw.get("domain")
    disabled_by, source, options = raw.get("disabled_by"), raw.get("source"), raw.get("options")
    if (
        type(entry_id) is not str
        or not ENTRY_ID.fullmatch(entry_id)
        or type(domain) is not str
        or not INTEGRATION_DOMAIN.fullmatch(domain)
        or (disabled_by is not None and type(disabled_by) is not str)
        or type(source) is not str
        or type(options) is not dict
    ):
        return None
    tree, redacted, truncated = _project(rule, options)
    omitted = _size(tree) > MAX_ENTRY_BYTES
    return StoredOptions(
        entry_id,
        domain,
        disabled_by is not None,
        source == "ignore",
        None if omitted else tree,
        omitted,
        truncated,
        redacted,
    )


# ---------------------------------------------------------------------------
# Redaction and caps.


def _key_forms(key: str) -> tuple[str, ...]:
    """A key as written, with its escapes and compatibility forms decoded.

    The decoded forms keep their case so camel-case words still split; the
    shared canonical form (casefolded) is the last.
    """

    forms = [key]
    decoded = key
    for _ in range(3):
        unquoted = unquote(decoded)
        if unquoted == decoded:
            break
        decoded = unquoted
        forms.append(decoded)
    forms.append(unicodedata.normalize("NFKC", decoded))
    forms.append(context_key(key))
    return tuple(dict.fromkeys(forms))


def _words_denied(key: str) -> bool:
    words = tuple(word.lower() for word in _WORD.findall(key))
    if any(word in _DENIED_WORDS for word in words):
        return True
    return any(
        words[index : index + len(sequence)] == sequence
        for sequence in _DENIED_SEQUENCES
        for index in range(len(words))
    )


def _key_denied(key: str) -> bool:
    return any(_words_denied(form) for form in _key_forms(key))


def _size(tree: Any) -> int:
    return len(json.dumps(tree, default=lambda _node: None, separators=(",", ":")))


def _project(rule: _RuleK, options: dict[str, Any]) -> tuple[Any, int, bool]:
    """The screened, capped copy of one entry's options, iteratively."""

    redacted = 0
    truncated = False
    holder: list[Any] = [None]
    stack: list[tuple[Any, Any, Any, tuple[str, ...], int, str]] = [
        (options, holder, 0, (), 0, "value")
    ]
    while stack:
        node, parent, slot, path, depth, position = stack.pop()
        if type(node) in (dict, list) and depth > MAX_DEPTH:
            parent[slot] = WITHHELD
            truncated = True
            continue
        withheld, shown = rule.withheld(node, path, depth, position)
        if withheld:
            parent[slot] = WITHHELD
            redacted += 1
            continue
        kind = type(shown)
        if kind is dict:
            out: dict[str, Any] = {}
            if len(shown) > MAX_KEYS:
                truncated = True
            for key, child in itertools.islice(shown.items(), MAX_KEYS):
                if type(key) is not str:
                    continue
                if _key_denied(key):
                    out[key] = WITHHELD
                    redacted += 1
                    continue
                out[key] = None
                stack.append((child, out, key, path + (rule.context(key),), depth + 1, "value"))
            parent[slot] = out
        elif kind is list:
            if len(shown) > MAX_ITEMS:
                truncated = True
            items: list[Any] = [None] * min(len(shown), MAX_ITEMS)
            for index, child in enumerate(itertools.islice(shown, MAX_ITEMS)):
                stack.append((child, items, index, path, depth + 1, "list_item"))
            parent[slot] = items
        elif kind is str and len(shown) > MAX_STRING:
            parent[slot] = shown[:MAX_STRING] + TRUNCATION_SUFFIX
            truncated = True
        else:
            parent[slot] = shown
    return holder[0], redacted, truncated
