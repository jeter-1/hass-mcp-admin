"""Central recursive sanitization for untrusted diagnostic data."""

from __future__ import annotations

from array import array
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
import re
import threading
import unicodedata
from typing import Any, Iterable, NamedTuple
from urllib.parse import unquote

from . import secret_paths
from . import secret_set


# The marker grammar Engineering emits. HAMCP-191: no pass trusts input text
# of this shape; it is only the form of the markers the sanitizer writes.
REDACTION_MARKER = re.compile(r"\[REDACTED:[a-z0-9_]+\]")
# HAMCP-191 D11: only the stored-plan re-scan still reads these by text.
_STORED_PLAN_REPEATED_MARKER = re.compile(
    r"(\[REDACTED:([a-z0-9_]+)\])(?:\s*\1)+"
)
TRUNCATION_SUFFIX = "...<truncated>"
MAX_REDACTION_CATEGORIES = 16
SANITIZATION_FAILURE_MARKER = "[REDACTED:sanitization_failure]"

_KEY_NORMALIZER = re.compile(r"[^a-z0-9]+")
_TOKEN_KEYS = frozenset(
    {
        "authorization",
        "access_secret",
        "access_token",
        "refresh_token",
        "long_lived_access_token",
        "oauth_token",
        "id_token",
        "session_token",
        "api_key",
        "api_secret",
        "client_secret",
        "secret",
        "token",
        "credential",
        "credentials",
        "authorization_code",
        "auth_code",
        "upstream_dashboard_mcp_url",
    }
)
_PASSWORD_KEYS = frozenset({"password", "passwd", "passphrase"})
_COOKIE_KEYS = frozenset({"cookie", "set_cookie", "auth_cookie", "session_cookie"})
_WEBHOOK_KEYS = frozenset({"webhook_id", "webhook_secret", "webhook_token"})
_AUTH_FLOW_KEYS = frozenset(
    {
        "login_flow_id",
        "login_flow",
        "auth_flow_id",
        "authentication_flow_id",
        "auth_session_id",
        "authentication_session_id",
        "login_session_id",
        "session_id",
        "auth_callback_id",
        "authentication_callback_id",
    }
)
_MATTER_CODE_KEYS = frozenset(
    {
        "setup_code",
        "matter_setup_code",
        "manual_pairing_code",
        "matter_manual_pairing_code",
        "pairing_code",
    }
)
_MATTER_PAYLOAD_KEYS = frozenset(
    {
        "setup_payload",
        "matter_setup_payload",
        "qr_setup_payload",
        "matter_qr_payload",
    }
)
# HAMCP-319 design section 6.5 optional backstop: Thread network credential
# and operational-dataset keys. A second line of defense for a generic
# attribute that carries them; the ha_get_device allowlist is the control.
_THREAD_CREDENTIAL_KEYS = frozenset(
    {
        "network_key",
        "pskc",
        "pskd",
        "active_dataset_tlvs",
        "pending_dataset_tlvs",
        "dataset_tlvs",
        "tlv",
    }
)

_AUTH_HEADER = re.compile(
    r"(?i)(\bauthorization\s*[:=]\s*)(?:bearer\s+)?([^\s,;\]}]+)"
)
_BEARER = re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=-]+)")
_COOKIE_HEADER = re.compile(r"(?i)(\b(?:set-cookie|cookie)\s*:\s*)([^\r\n]+)")
_JWT = re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?![A-Za-z0-9_-])")
_URL_USERINFO = re.compile(r"(?i)(https?://)([^/@\s:]+):([^/@\s]+)@")
_URL_ENCODED_USERINFO = re.compile(r"(?i)(https?://)([^/@\s]+%3A[^/@\s]+)@")
_URL_CREDENTIAL_PARAMETER = re.compile(
    r"(?i)([?&#;](?:access(?:%5[fF]|_)token|refresh(?:%5[fF]|_)token|token|api(?:%5[fF]|_)(?:key|secret)|client(?:%5[fF]|_)secret|password|credential|authorization(?:%5[fF]|_)code|signature|sig|x-amz-signature|x-goog-signature)(?:=|%3[dD]))([^&#;\s]+)"
)
_WEBHOOK_PATH = re.compile(r"(?i)(/api/webhook/)([^/?#\s'\"\]}]+)")
_WEBHOOK_PROSE = re.compile(
    r"(?i)(\b(?:local\s+)?webhook(?:\s+(?:id|identifier))?\s+)([A-Za-z0-9_-]{20,})"
)
_LOGIN_FLOW_PATH = re.compile(r"(?i)(/auth/login_flow/)([^/?#\s'\"\]}]+)")
_MATTER_PAYLOAD = re.compile(r"(?i)\bMT:[A-Z0-9+./_=-]+")


def _serialized_assignment_pattern(keys: frozenset[str]) -> re.Pattern[str]:
    joined = "|".join(sorted((re.escape(key) for key in keys), key=len, reverse=True))
    return re.compile(
        rf"(?i)((?:['\"])?(?:{joined})(?:['\"])?\s*[:=]\s*)(?:['\"]([^'\"]*)['\"]|([^\s,;}}\]]+))"
    )


_SERIALIZED_PATTERNS = (
    (_serialized_assignment_pattern(_MATTER_CODE_KEYS), "matter_setup_code"),
    (_serialized_assignment_pattern(_MATTER_PAYLOAD_KEYS), "matter_setup_payload"),
    (_serialized_assignment_pattern(_AUTH_FLOW_KEYS), "auth_flow"),
    (_serialized_assignment_pattern(frozenset({"webhook_id"})), "webhook_identifier"),
    (_serialized_assignment_pattern(frozenset({"webhook_secret", "webhook_token"})), "webhook_secret"),
    (_serialized_assignment_pattern(_TOKEN_KEYS), "token"),
    (_serialized_assignment_pattern(_PASSWORD_KEYS), "password"),
    (_serialized_assignment_pattern(_COOKIE_KEYS), "auth_cookie"),
)
_MATTER_CODE_LABEL = re.compile(
    r"(?i)(\b(?:matter\s+)?(?:setup|manual pairing|pairing)\s+code\s*[:=]?\s*)([0-9][0-9 -]{5,}[0-9])"
)

# Free-text rules in their fixed order: (pattern, category, form). The form
# says what replaces a match: "prefix" keeps group 1, "whole" keeps nothing,
# "userinfo" keeps group 1 and the "@". Serialized assignments run after them.
_SEGMENT_RULES = (
    (_AUTH_HEADER, "token", "prefix"),
    (_BEARER, "token", "prefix"),
    (_COOKIE_HEADER, "auth_cookie", "prefix"),
    (_JWT, "token", "whole"),
    (_URL_USERINFO, "url_credentials", "userinfo"),
    (_URL_ENCODED_USERINFO, "url_credentials", "userinfo"),
    (_URL_CREDENTIAL_PARAMETER, "url_credentials", "prefix"),
    (_WEBHOOK_PATH, "webhook_identifier", "prefix"),
    (_WEBHOOK_PROSE, "webhook_identifier", "prefix"),
    (_LOGIN_FLOW_PATH, "auth_flow", "prefix"),
    (_MATTER_PAYLOAD, "matter_setup_payload", "whole"),
    (_MATTER_CODE_LABEL, "matter_setup_code", "prefix"),
)


_BASE_RULES = (
    *_SEGMENT_RULES,
    *((pattern, category, "prefix") for pattern, category in _SERIALIZED_PATTERNS),
)

# HAMCP-779: the finder reads every rule a second time, on the original text,
# when an earlier replacement may have hidden a neighbour. A rule can only
# match where one of its words stands (lower case, compared with
# ``_folded``), so a rule without its word is not run again.
_URL_PARAMETER_WORDS = ("token", "key", "secret", "password", "credential", "code", "sig")
_FINDER_RULES = (
    *zip(
        _SEGMENT_RULES,
        (
            ("authorization",), ("bearer",), ("cookie",), ("eyj",), ("http",), ("%3a",),
            _URL_PARAMETER_WORDS, ("/api/webhook",), ("webhook",), ("/auth/login_flow/",),
            ("mt:",), ("code",),
        ),
        strict=True,
    ),
    *zip(
        ((pattern, category, "prefix") for pattern, category in _SERIALIZED_PATTERNS),
        (
            tuple(sorted(keys)) for keys in (
                _MATTER_CODE_KEYS, _MATTER_PAYLOAD_KEYS, _AUTH_FLOW_KEYS, {"webhook_id"},
                {"webhook_secret", "webhook_token"}, _TOKEN_KEYS, _PASSWORD_KEYS, _COOKIE_KEYS,
            )
        ),
        strict=True,
    ),
)
# The characters outside ASCII that a rule without regard to case reads as an
# ASCII letter, and that ``str.lower`` does not turn into that letter alone.
_CASE_FOLD = str.maketrans({"\u0130": "i", "\u0131": "i", "\u017f": "s", "\u212a": "k"})

# HAMCP-859: tokens with a public prefix, found without a label beside them.
_GITHUB_FORM = r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"
_SK_FORM = r"sk-[A-Za-z0-9_-]{20,}"
_GITHUB_TOKEN = re.compile(r"(?<![A-Za-z0-9])" + _GITHUB_FORM)
# ``-`` and ``_`` before it are refused too: a page cursor is base64url text.
_SK_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])" + _SK_FORM)
_BARE_TOKEN = re.compile(f"{_GITHUB_FORM}|{_SK_FORM}")
_SK_RUN = re.compile(r"[A-Za-z0-9]{16,}")
_SK_PREFIXED = re.compile(r"sk-(?:[A-Za-z0-9]{1,8}-){0,4}([A-Za-z0-9]{32,})")

# HAMCP-761: a known secret with at least this many characters other than
# whitespace is also found with whitespace between them; a shorter one would
# match ordinary words (the floor of the provider reasons, HAMCP-728).
WRAPPED_SECRET_FLOOR = 8
_COPY_WINDOW = 65_536
_WORD = re.compile(r"\S+")


def _folded(text: str) -> str:
    return (text if text.isascii() else text.translate(_CASE_FOLD)).lower()


def _hidden(match: re.Match[str], form: str) -> tuple[int, int]:
    """What a rule hides of its match, by the forms of ``_SEGMENT_RULES``."""

    if form == "whole":
        return match.span()
    return match.end(1), match.end() - (form == "userinfo")


_NEXT_PARAMETER = re.compile(r"&[A-Za-z0-9_.~%-]+=")


def _rule_spans(
    value: str, pattern: re.Pattern[str], form: str
) -> Iterable[tuple[int, int]]:
    """What one rule hides of the original ``value``.

    A serialized rule reads an unquoted value up to the next space or comma.
    Where the URL rule names the same value, it ends in front of the next
    parameter: the rules run in turn stop there too, and ``&safe=yes`` behind
    a token is no part of it. The rule then goes on behind that value.
    """

    at = 0
    while (match := pattern.search(value, at)) is not None:
        start, stop = _hidden(match, form)
        at = match.end()
        if pattern.groups == 3 and match[3] is not None and "&" in match[3]:
            parameter = _URL_CREDENTIAL_PARAMETER.match(value, max(match.start() - 1, 0))
            if parameter is not None and parameter.end(1) == start:
                following = _NEXT_PARAMETER.search(value, start, stop)
                if following is not None:
                    at = stop = max(following.start(), start + 1)
        yield start, stop


def sk_token(text: str, *, capital: bool = True) -> bool:
    """Whether a match of ``_SK_FORM`` is a token and not a hyphenated name.

    One piece: an unbroken run of at least 16 letters and digits with a
    capital, a small letter and a digit. With prefixes (``sk-proj-``): at
    most four short ones, then at least 32 unbroken letters and digits with
    one of each. ``capital=False`` drops the capital letter, for text that
    was stored in lower case.
    """

    for run in _SK_RUN.findall(text, 3):
        if (
            any("0" <= char <= "9" for char in run)
            and any("a" <= char <= "z" for char in run)
            and (not capital or any("A" <= char <= "Z" for char in run))
        ):
            return True
    prefixed = _SK_PREFIXED.match(text)
    return prefixed is not None and not (prefixed[1].isdigit() or prefixed[1].isalpha())


def bare_token_spans(
    value: str, hidden: Iterable[tuple[int, int]] = (), *, capital: bool = True
) -> list[tuple[int, int]]:
    """The GitHub and ``sk-`` tokens of ``value``, also one that stands right
    behind a ``hidden`` span: what is hidden there is no part of a word."""

    github, prefixed = "gh" in value or "github_pat_" in value, "sk-" in value
    if not github and not prefixed:
        return []
    found = [match.span() for match in _GITHUB_TOKEN.finditer(value)] if github else []
    if prefixed:
        found.extend(
            match.span() for match in _SK_TOKEN.finditer(value)
            if sk_token(match[0], capital=capital)
        )
    for _start, stop in hidden:
        match = _BARE_TOKEN.match(value, stop)
        if match and (match[0][0] == "g" or sk_token(match[0], capital=capital)):
            found.append(match.span())
    return found


def overlapping_spans(text: str, wanted: str) -> list[list[int]]:
    """Every occurrence of ``wanted``, overlapping ones joined as they are found."""

    found: list[list[int]] = []
    at = text.find(wanted)
    while at >= 0:
        if found and at < found[-1][1]:
            found[-1][1] = at + len(wanted)
        else:
            found.append([at, at + len(wanted)])
        at = text.find(wanted, at + 1)
    return found


def wrapped_forms(known_secrets: tuple[str, ...]) -> dict[str, bool]:
    """The whitespace-free form of each known secret that is searched with any
    whitespace, shortest first, and whether the secret itself holds whitespace.

    The public endpoint entries (a host name) are left out, as they are in
    the provider reasons.
    """

    forms: dict[str, bool] = {}
    for secret in secret_set.private(known_secrets):
        compact = "".join(secret.split())
        if len(compact) >= WRAPPED_SECRET_FLOOR:
            forms[compact] = forms.get(compact, False) or compact != secret
    return dict(sorted(forms.items(), key=lambda form: len(form[0])))


def _spaceless_parts(value: str) -> list[str]:
    if len(value) <= _COPY_WINDOW:
        return ["".join(value.split())]
    return [
        "".join(value[at : at + _COPY_WINDOW].split())
        for at in range(0, len(value), _COPY_WINDOW)
    ]


def spaceless(value: str) -> str:
    """``value`` without whitespace, copied in windows."""

    return "".join(_spaceless_parts(value))


def wrapped_spans(value: str, forms: Mapping[str, bool]) -> list[tuple[int, int]]:
    """Every occurrence in ``value`` of a form with any whitespace inside.

    A plain search in one copy of the text without whitespace. The copy is
    made in windows and a word's place is looked up only for a hit, so a text
    without one costs the copy and a search per form. A text shorter than
    the shortest form (the first) costs nothing.
    """

    if not forms or len(value) < len(next(iter(forms))):
        return []
    parts = _spaceless_parts(value)
    bare = "".join(parts)
    spaced = len(bare) != len(value)
    found: list[tuple[int, int]] = []
    starts: list[int] = []
    for compact, own in forms.items():
        # Without whitespace in the text, a secret that has none stands there
        # as written, which the ordinary search has found.
        if not (spaced or own) or compact not in bare:
            continue
        hits = overlapping_spans(bare, compact)
        if not spaced:
            found.extend((start, stop) for start, stop in hits)
            continue
        if not starts:
            total = 0
            for part in parts:
                starts.append(total)
                total += len(part)
        window = -1
        # Plain numbers, not objects: a text can hold a word every two letters.
        lows = places = array("Q")
        for hit in hits:
            for side, index in enumerate((hit[0], hit[1] - 1)):
                holder = bisect_right(starts, index) - 1
                if holder != window:
                    window, base = holder, holder * _COPY_WINDOW
                    lows, places, low = array("Q"), array("Q"), starts[holder]
                    for word in _WORD.finditer(value[base : base + _COPY_WINDOW]):
                        lows.append(low)
                        places.append(base + word.start())
                        low += word.end() - word.start()
                word_index = bisect_right(lows, index) - 1
                hit[side] = places[word_index] + index - lows[word_index] + side
            found.append((hit[0], hit[1]))
    return found


def joined_spans(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """``spans`` in order, overlapping and touching ones as one."""

    joined: list[tuple[int, int]] = []
    for start, stop in sorted(spans):
        if joined and start <= joined[-1][1]:
            if stop > joined[-1][1]:
                joined[-1] = (joined[-1][0], stop)
        else:
            joined.append((start, stop))
    return joined


# HAMCP-162 H3 / HAMCP-191 D1, D2: redaction-marker look-alikes in untrusted
# text. Text never decides that something is already redacted; text that a
# client could read as an Engineering marker is replaced whole by this marker.
MARKER_COLLISION_CATEGORY = "redaction_marker_collision"
MARKER_COLLISION = "[REDACTED:redaction_marker_collision]"
MAX_MARKER_DECODE_ROUNDS = 4
# An opener followed by ``[\W_]*`` and a keyword, found in linear time: only
# the start of each maximal non-word run is tried (the lookbehind), the run is
# taken whole (possessive), and the run must hold an opener. The plain
# ``[\[(<{][\W_]*(?:redacted|truncated)`` backtracks quadratically on long
# opener runs, which untrusted text and 64 KiB templates can supply.
_MARKER_RUN = re.compile(r"(?<![\W_])[\W_]++(?=redacted|truncated)")
_MARKER_OPENERS = frozenset("[(<{")


def _marker_run_present(folded: str) -> bool:
    return any(
        not _MARKER_OPENERS.isdisjoint(match.group())
        for match in _MARKER_RUN.finditer(folded)
    )


_MARKER_FOLD = str.maketrans(
    {
        # Opening and closing bracket and colon look-alikes NFKC keeps.
        **dict.fromkeys("\u2045\u27e6\u27e8\u27ea\u27ec\u27ee\u2772\u2989\u298b\u298d"
                        "\u298f\u2991\u2993\u2995\u2997\u3008\u300a\u3010\u3014\u3016"
                        "\u3018\u301a\u2039\u00ab\u2329", "["),
        **dict.fromkeys("\u2046\u27e7\u27e9\u27eb\u27ed\u27ef\u2773\u298a\u298c\u298e"
                        "\u2990\u2992\u2994\u2996\u2998\u3009\u300b\u3011\u3015\u3017"
                        "\u3019\u301b\u203a\u00bb\u232a", "]"),
        **dict.fromkeys("\u02d0\u02f8\ua789\u2236\u0589\u205a\u05c3\u16ec\ufe13", ":"),
        # Letter look-alikes of r, e, d, a, c, t, u and n (after casefold).
        **dict.fromkeys("\u0430\u03b1\u0251\u13aa\u1d00", "a"),
        **dict.fromkeys("\u0441\u03f2\u03f9\u1d04\u13df\u217d", "c"),
        **dict.fromkeys("\u0501\u13a0\u217e\u0257", "d"),
        **dict.fromkeys("\u0435\u03b5\u04bd\u13ac\u1d07\u0454", "e"),
        **dict.fromkeys("\u0578\u057c\u043f\u0274", "n"),
        **dict.fromkeys("\u0433\u1d26\u13a1\u0280", "r"),
        **dict.fromkeys("\u0442\u03c4\u13a2\u1d1b", "t"),
        **dict.fromkeys("\u03c5\u057d\u1d1c\u0446", "u"),
    }
)


def _marker_fold(text: str) -> str:
    # NFKC folds compatibility forms; NFD then splits the precomposed letters
    # NFKC builds so their combining marks can be dropped. The look-alike
    # table applies before normalization and again before and after casefold
    # (NFKC and casefold map some look-alikes, such as U+03F9, off the table).
    if text.isascii():
        # HAMCP-191: the same result for ASCII, where the table, NFKC, NFD and
        # the format/combining filter are all identities and casefold is lower.
        return text.lower()
    folded = text.translate(_MARKER_FOLD)
    folded = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", folded))
    folded = "".join(
        char for char in folded if unicodedata.category(char) not in ("Cf", "Mn", "Me")
    )
    return folded.translate(_MARKER_FOLD).casefold().translate(_MARKER_FOLD)


def marker_like_text(text: str) -> bool:
    """H3: whether ``text`` could read as an Engineering redaction marker.

    Checked on the raw text and up to ``MAX_MARKER_DECODE_ROUNDS``
    percent-decoded forms, each after NFKC, NFD, removal of format and
    combining characters, casefold and a look-alike fold. A bracket-like opener
    followed by ``redacted`` or ``truncated`` matches. Text still changing
    after the bound is treated as marker-like (fail closed).
    """

    value = text
    for _round in range(MAX_MARKER_DECODE_ROUNDS + 1):
        if _marker_run_present(_marker_fold(value)):
            return True
        decoded = unquote(value, errors="replace")
        if decoded == value:
            return False
        value = decoded
    return True


# HAMCP-162 R8: reference-name grammars shared by the YAML reader's minting
# rule and the opt-in revalidation below.
SECRET_REFERENCE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
ENV_VAR_REFERENCE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
REFERENCE_MARKER_DENIED = "[REDACTED:reference_marker]"
REFERENCE_MALFORMED = "[REDACTED:reference_malformed]"


@dataclass(frozen=True)
class ReferenceMarker:
    """Engineering-internal `!secret`/`!env_var` reference (name only).

    Only the YAML reader mints it. Upstream JSON can never construct it, and
    no sanitizer path renders it through ``repr``.
    """

    kind: str
    name: str
    default_redacted: bool = False

    def valid(self) -> bool:
        if type(self.name) is not str or type(self.default_redacted) is not bool:
            return False
        if self.kind == "secret":
            return not self.default_redacted and SECRET_REFERENCE_NAME.fullmatch(self.name) is not None
        if self.kind == "env_var":
            return ENV_VAR_REFERENCE_NAME.fullmatch(self.name) is not None
        return False


_ENGINEERING_MARKER_TEXT = re.compile(
    r"(?:[a-z][a-z0-9+.-]{0,31}://)?\[(?:REDACTED|TRUNCATED):[a-z0-9_]+\]"
)


@dataclass(frozen=True)
class EngineeringMarker:
    """A redaction or truncation marker the YAML reader emitted (H3).

    The text is a source-defined marker, optionally after a scheme the
    reader vetted. L5 keeps it and rendering emits its text only when it is
    the very object the same read's registry minted; marker-shaped text is
    never trusted.
    """

    text: str

    def valid(self) -> bool:
        return type(self.text) is str and _ENGINEERING_MARKER_TEXT.fullmatch(self.text) is not None


class ReferenceMarkerRegistry:
    """The markers one request produced, held by object identity (H2, H3).

    The opt-in exemption trusts a value only when it is the very object this
    registry minted: never a type alone, a mapping shape or a marker-shaped
    string. Upstream data, a truncation shell or a copy cannot be
    registered. Holding each marker keeps its ``id`` from being reused while
    the registry lives.

    HAMCP-191 D4 adds the request's identity record of output strings: the
    exact ``str`` objects a strict pass given this registry produced that
    carry an Engineering marker or the truncation suffix. A later pass given
    the same registry keeps such an object as it is; equal text from anywhere
    else, a copy or a slice is a different object and is scanned. One
    registry serves one request (one tool invocation or one audit record)
    or one cached dependency snapshot; it is passed explicitly and never
    stored globally.

    Each output records the known secrets the pass that produced it
    replaced. A later pass with a secret that pass did not have keeps the
    object only when that secret does not occur in it; otherwise the string
    is scanned like any other, so identity never skips a secret check. That
    check also finds the secret with whitespace inside (HAMCP-761).

    HAMCP-779: a pass that answers for a stored record can let text through
    that the ordinary pass hides. Such an output is recorded as not
    ``screened``; only a pass for stored records keeps it by identity, and
    the ordinary pass scans it again.
    """

    __slots__ = ("_minted", "_emitted", "_outputs", "_inherits")

    def __init__(self, *, inherits: "ReferenceMarkerRegistry | None" = None) -> None:
        self._minted: dict[int, ReferenceMarker] = {}
        self._emitted: dict[int, EngineeringMarker] = {}
        self._outputs: dict[int, tuple[str, frozenset[str], bool]] = {}
        # A long-lived record (a cached dependency snapshot's) consulted
        # read-only, so one request's outputs never grow it.
        self._inherits = inherits

    def register_output(
        self, value: str, known_secrets: Iterable[str] = (), *, screened: bool = True
    ) -> str:
        if type(value) is not str:
            raise TypeError("register_output takes an exact str")
        self._outputs[id(value)] = (
            value,
            frozenset(secret for secret in known_secrets if secret),
            screened,
        )
        return value

    def output(
        self, value: Any, known_secrets: Iterable[str] = (), *, stored_record: bool = False
    ) -> bool:
        if type(value) is not str:
            return False
        entry = self._outputs.get(id(value))
        if entry is None or entry[0] is not value:
            return self._inherits is not None and self._inherits.output(
                value, known_secrets, stored_record=stored_record
            )
        if not (entry[2] or stored_record):
            return False
        if secret_paths.contains(value):
            # HAMCP-288: identity never skips the secret-path check.
            return False
        further = tuple(
            secret for secret in known_secrets if secret and secret not in entry[1]
        )
        return not further or not (
            any(secret in value for secret in further)
            or wrapped_spans(value, wrapped_forms(further))
        )

    def mint(self, *, kind: str, name: str, default_redacted: bool = False) -> ReferenceMarker:
        marker = ReferenceMarker(kind=kind, name=name, default_redacted=default_redacted)
        self._minted[id(marker)] = marker
        return marker

    def minted(self, value: Any) -> bool:
        return type(value) is ReferenceMarker and self._minted.get(id(value)) is value

    def mint_marker(self, text: str) -> EngineeringMarker:
        marker = EngineeringMarker(text=text)
        self._emitted[id(marker)] = marker
        return marker

    def emitted(self, value: Any) -> bool:
        return type(value) is EngineeringMarker and self._emitted.get(id(value)) is value


@dataclass(frozen=True)
class SanitizationResult:
    value: Any
    redacted_field_count: int
    redaction_categories: tuple[str, ...]
    truncated_field_count: int = 0
    failed_closed: bool = False
    marker_collision_count: int = 0

    @property
    def redaction_applied(self) -> bool:
        return self.redacted_field_count > 0


# HAMCP-191 Finding 11: redaction makes a response partial, never complete,
# and the evidence of it is bounded counts and category names, never values.
MAX_REDACTION_COUNT = 1_000_000


class RedactionTally:
    """Bounded redaction evidence accumulated over one response's passes."""

    __slots__ = ("redacted_field_count", "categories", "marker_collision_count")

    def __init__(self) -> None:
        self.redacted_field_count = 0
        self.categories: set[str] = set()
        self.marker_collision_count = 0

    def add(self, result: SanitizationResult) -> SanitizationResult:
        self.redacted_field_count += result.redacted_field_count
        self.categories.update(result.redaction_categories)
        self.marker_collision_count += result.marker_collision_count
        return result

    @property
    def applied(self) -> bool:
        return self.redacted_field_count > 0

    def summary(self) -> dict[str, Any]:
        return {
            "redacted_field_count": min(
                self.redacted_field_count, MAX_REDACTION_COUNT
            ),
            "categories": sorted(self.categories)[:MAX_REDACTION_CATEGORIES],
            "category_count": len(self.categories),
            "marker_collision_count": min(
                self.marker_collision_count, MAX_REDACTION_COUNT
            ),
        }


def redaction_summary(result: SanitizationResult) -> dict[str, Any] | None:
    """The bounded Finding 11 evidence for one pass, or None if nothing was redacted."""

    tally = RedactionTally()
    tally.add(result)
    return tally.summary() if tally.applied else None


# HAMCP-191 D3: process health counters for marker collisions. They count
# events, never decide anything, and hold no data.
_COUNTER_LOCK = threading.Lock()
_COUNTERS = {"marker_collisions": 0, "marker_collision_refusals": 0}


def record_marker_collision_refusal(result: SanitizationResult) -> bool:
    """Count a refusal a gate made because of a marker collision (D3).

    Returns whether ``result`` carried a collision; a gate calls it on the
    result it refuses, so the count is how often look-alike text blocked a
    governed path.
    """

    collided = result.marker_collision_count > 0
    if collided:
        with _COUNTER_LOCK:
            _COUNTERS["marker_collision_refusals"] += 1
    return collided


def marker_collision_health() -> dict[str, int]:
    """The D3 counters since process start, for the health payload."""

    with _COUNTER_LOCK:
        return dict(_COUNTERS)


def normalize_key(key: Any) -> str:
    """The key normalization of the key-scoped rules."""

    return _KEY_NORMALIZER.sub("_", str(key).strip().lower()).strip("_")


def key_category(key: str, path: tuple[str, ...]) -> str | None:
    """The key-scoped rules: the category a normalized key's value gets.

    ``path`` holds the normalized keys above ``key``. The sanitizer and the
    HAMCP-162 reader's uniform screen share this one definition.
    """

    if key in _MATTER_CODE_KEYS or (
        any("matter" in part for part in path) and key in {"code", "manual_code"}
    ):
        return "matter_setup_code"
    if key in _MATTER_PAYLOAD_KEYS or (
        any("matter" in part for part in path) and key in {"payload", "qr_payload"}
    ):
        return "matter_setup_payload"
    if key in _THREAD_CREDENTIAL_KEYS:
        return "thread_credential"
    if key in _AUTH_FLOW_KEYS:
        return "auth_flow"
    if key == "webhook_id":
        return "webhook_identifier"
    if key in _WEBHOOK_KEYS:
        return "webhook_secret"
    if key in _TOKEN_KEYS:
        return "token"
    if key in _PASSWORD_KEYS:
        return "password"
    if key in _COOKIE_KEYS:
        return "auth_cookie"
    return None


class _Emitted:
    """A marker one strict sanitizer pass produced, held as a piece (H3),
    with the part of the original text it stands for (HAMCP-779)."""

    __slots__ = ("text", "category", "start", "stop")

    def __init__(self, category: str, start: int, stop: int) -> None:
        self.text = f"[REDACTED:{category}]"
        self.category = category
        self.start = start
        self.stop = stop


class _Scan(NamedTuple):
    """One string's scan: the finder's answer, and beside it the answer of
    the pipeline before HAMCP-779 (``base``), which judges stored records.

    ``hidden`` is what the base pipeline hides of the original and
    ``replaced`` what the finder replaced, both in order and joined.
    """

    text: str
    categories: frozenset[str]
    emitted: bool
    base_text: str
    base_categories: frozenset[str]
    hidden: tuple[tuple[int, int], ...] = ()
    replaced: tuple[tuple[int, int], ...] = ()


_NOTHING_FOUND: frozenset[str] = frozenset()


class ScreenedSpans:
    """What one screen of one string replaced in it, for a caller that has to
    know whether a secret was covered whole (the provider reasons).

    ``hidden`` is what the pipeline before HAMCP-779 hides, ``replaced`` what
    was really replaced; both are places in the original text.
    """

    __slots__ = ("hidden", "replaced")

    def __init__(self) -> None:
        self.hidden: tuple[tuple[int, int], ...] = ()
        self.replaced: tuple[tuple[int, int], ...] = ()


SEGMENT_MEMO_ENTRY_LIMIT = 65_536
SEGMENT_MEMO_TEXT_LIMIT = 4_096


class SegmentMemo:
    """Memo of one pass's pure string scan for one job (HAMCP-171 D5).

    The scan is a pure function of the string text and the known-secret
    tuple. A memo is bound to one secret tuple and to one pass (the strict
    pass, or the D11 stored-plan re-scan) and is owned by one caller job,
    which discards it at the end. It stores the scanned text, its categories and whether it carries an
    emitted marker, never a verdict, and it is bounded. The identity record
    is consulted before the memo, so a memo hit never trusts text.
    """

    __slots__ = ("known_secrets", "hits", "misses", "_results", "_pass", "_generation")

    def __init__(self, known_secrets: tuple[str, ...]) -> None:
        # HAMCP-726: the same set the sanitizer reads, so the match holds.
        self.known_secrets = secret_set.union(tuple(secret for secret in known_secrets if secret))
        self.hits = 0
        self.misses = 0
        self._results: dict[str, tuple[Any, ...]] = {}
        # The pass the memo serves, bound on first use: the strict scan and
        # the D11 stored-plan segment scan never share a memo.
        self._pass: str | None = None
        # HAMCP-288, HAMCP-726: results hold for one secret-path and one
        # known-secret set configuration only.
        self._generation = (secret_paths.generation(), secret_set.generation())

    def _current(self) -> dict[str, tuple[Any, ...]]:
        generation = (secret_paths.generation(), secret_set.generation())
        if self._generation != generation:
            self._results.clear()
            self._generation = generation
        return self._results

    def __len__(self) -> int:
        return len(self._results)


class _Sanitizer:
    _PASS = "strict"
    # HAMCP-191 H3: True only for the Core log window pass, which judges
    # marker look-alikes per line and never merges markers across lines.
    _LINE_WINDOW = False
    # HAMCP-779: True for the two passes that judge a stored record: their
    # verdict and counts are the base pipeline's.
    _STORED_RECORD = False

    def __init__(
        self,
        *,
        known_secrets: tuple[str, ...],
        max_string: int | None,
        preserve_reference_markers: ReferenceMarkerRegistry | None = None,
        registry: ReferenceMarkerRegistry | None = None,
        segment_memo: SegmentMemo | None = None,
    ) -> None:
        # HAMCP-726: every screen also sees the process-wide known-secret set.
        self.known_secrets = secret_set.union(tuple(secret for secret in known_secrets if secret))
        self.max_string = max_string
        if preserve_reference_markers is not None and (
            type(preserve_reference_markers) is not ReferenceMarkerRegistry
        ):
            raise TypeError("preserve_reference_markers takes a ReferenceMarkerRegistry")
        self.minted_markers = preserve_reference_markers
        if registry is not None and type(registry) is not ReferenceMarkerRegistry:
            raise TypeError("registry takes a ReferenceMarkerRegistry")
        self.registry = registry
        if segment_memo is not None and (
            type(segment_memo) is not SegmentMemo
            or segment_memo.known_secrets != self.known_secrets
        ):
            # A memo is valid only for its own secrets.
            raise TypeError("segment_memo does not match this sanitizer")
        if segment_memo is not None:
            if segment_memo._pass is None:
                segment_memo._pass = self._PASS
            elif segment_memo._pass != self._PASS:
                raise TypeError("segment_memo serves another sanitizer pass")
        self.segment_memo = segment_memo
        self.redacted_field_count = 0
        self.categories: set[str] = set()
        self.truncated_field_count = 0
        self.failed_closed = False
        self.marker_collision_count = 0
        self.last_scan: _Scan | None = None
        self._wrapped_forms: dict[str, bool] | None = None
        # The base pipeline's text of the key just read (``sanitize``).
        self._base_key: str | None = None

    @staticmethod
    def _normalize_key(key: Any) -> str:
        return normalize_key(key)

    @staticmethod
    def _marker(category: str) -> str:
        return f"[REDACTED:{category}]"

    def _own(self, text: str, *, screened: bool = True) -> str:
        # D4: an Engineering-produced string carrying a marker joins this
        # request's identity record, so a later pass keeps it by identity.
        if self.registry is not None:
            self.registry.register_output(text, self.known_secrets, screened=screened)
        return text

    def _category_for_key(self, key: str, path: tuple[str, ...]) -> str | None:
        return key_category(key, path)

    def _record_field(self, categories: set[str]) -> None:
        if categories:
            self.redacted_field_count += 1
            self.categories.update(categories)

    def _truncate(
        self, value: str, *, judged: str | None = None, screened: bool = True
    ) -> str:
        """``value`` within the bound. ``judged`` is the text whose length
        decides the count, when it is not ``value`` itself."""

        if self.max_string is None:
            return value
        if len(value if judged is None else judged) > self.max_string:
            self.truncated_field_count += 1
        if len(value) <= self.max_string:
            return value
        return self._own(value[: self.max_string] + TRUNCATION_SUFFIX, screened=screened)

    def _marked(self, value: str, category: str, start: int, stop: int) -> list[Any]:
        """The marker for one hidden part. The log window pass keeps the line
        breaks the part held, so the window keeps its line count."""

        marker: list[Any] = [_Emitted(category, start, stop)]
        if self._LINE_WINDOW:
            breaks = value.count("\n", start, stop)
            if breaks:
                marker.append((-1, "\n" * breaks))
        return marker

    def _base_pieces(self, value: str, *, keep_prefix: bool = False) -> tuple[list[Any], set[str]]:
        """Every rule of the pipeline before HAMCP-779, each reading what the
        rules before it left: markers, and between them slices of ``value``
        as ``(place, text)``.

        HAMCP-288: the configured ha-mcp secret path goes first; every
        encoded form and a cut fragment at the string's edge (each line's
        edge in the log window pass) become token markers. A rule cuts its
        slice at the start of the match and at the hidden part; with
        ``keep_prefix`` (the stored-plan segments) at the hidden part alone.
        """

        categories: set[str] = set()
        pieces: list[Any] = []
        position = 0
        for start, stop in secret_paths.spans(value, per_line=self._LINE_WINDOW):
            categories.add("token")
            pieces.append((position, value[position:start]))
            pieces.append(_Emitted("token", start, stop))
            position = stop
        pieces.append((position, value[position:]))
        for secret in self.known_secrets:
            if secret not in value:
                continue
            output: list[Any] = []
            for piece in pieces:
                if type(piece) is _Emitted:
                    output.append(piece)
                    continue
                place, text = piece
                position = 0
                found = text.find(secret)
                while found >= 0:
                    categories.add("token")
                    stop = found + len(secret)
                    output.append((place + position, text[position:found]))
                    output.extend(self._marked(value, "token", place + found, place + stop))
                    position = stop
                    found = text.find(secret, stop)
                output.append((place + position, text[position:]) if position else piece)
            pieces = output
        for pattern, category, form in _BASE_RULES:
            output = []
            for piece in pieces:
                if type(piece) is _Emitted:
                    output.append(piece)
                    continue
                place, text = piece
                position = 0
                for match in pattern.finditer(text):
                    categories.add(category)
                    start, stop = _hidden(match, form)
                    if not keep_prefix:
                        output.append((place + position, text[position : match.start()]))
                        position = match.start()
                    output.append((place + position, text[position:start]))
                    output.extend(self._marked(value, category, place + start, place + stop))
                    position = stop
                    if form == "userinfo" and not keep_prefix:
                        output.append((place + stop, "@"))
                        position = match.end()
                output.append((place + position, text[position:]) if position else piece)
            pieces = output
        return pieces, categories

    def _forms(self) -> dict[str, bool]:
        if self._wrapped_forms is None:
            self._wrapped_forms = wrapped_forms(self.known_secrets)
        return self._wrapped_forms

    def _new_finds(
        self, value: str, hidden: list[tuple[int, int]]
    ) -> list[tuple[int, int, str]]:
        """What the finder adds, read on the original text.

        Without ``hidden`` nothing was replaced, so the rules and the known
        secrets as written have read the original already.
        """

        found: list[tuple[int, int, str]] = []
        if hidden:
            for secret in self.known_secrets:
                if secret in value:
                    found.extend((*span, "token") for span in overlapping_spans(value, secret))
            folded = _folded(value)
            for (pattern, category, form), words in _FINDER_RULES:
                if any(word in folded for word in words):
                    found.extend(
                        (*span, category) for span in _rule_spans(value, pattern, form)
                    )
        spans = wrapped_spans(value, self._forms())
        # A path can end, and a bare token begin, where anything is hidden.
        if spans or found:
            hidden = joined_spans([*hidden, *spans, *(span[:2] for span in found)])
        paths = secret_paths.generated_spans(value, hidden)
        spans.extend(paths)
        # A path ends in front of a character no token begins with, or where
        # ``hidden`` begins, so no token stands right behind one.
        spans.extend(bare_token_spans(value, hidden))
        found.extend((*span, "token") for span in spans)
        return found

    def _union(
        self, value: str, pieces: list[Any]
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int]], list[Any], set[str]]:
        """The base pipeline's hidden parts, those with the new finds, and the
        pieces and further categories when the new finds hide more."""

        markers = [piece for piece in pieces if type(piece) is _Emitted]
        hidden = joined_spans((marker.start, marker.stop) for marker in markers)
        found = self._new_finds(value, hidden)
        if not found:
            return hidden, hidden, pieces, set()
        replaced = joined_spans([*hidden, *(span[:2] for span in found)])
        if replaced == hidden:
            return hidden, hidden, pieces, set()
        # The category of a joined part: its first hidden part, else its
        # first new find.
        named: dict[int, str] = {}
        starts = [start for start, _stop in replaced]
        found.sort()
        for start, category in (
            *((marker.start, marker.category) for marker in markers),
            *((start, category) for start, _stop, category in found),
        ):
            named.setdefault(bisect_right(starts, start) - 1, category)
        output: list[Any] = []
        position = 0
        for index, (start, stop) in enumerate(replaced):
            output.append((position, value[position:start]))
            output.extend(self._marked(value, named[index], start, stop))
            position = stop
        output.append((position, value[position:]))
        return hidden, replaced, output, {category for _start, _stop, category in found}

    def _text_of(self, pieces: list[Any]) -> tuple[str, bool]:
        # One marker per run of identical emitted markers separated only by
        # whitespace; decided by type, not text.
        output: list[str] = []
        last: _Emitted | None = None
        gap: list[str] = []
        emitted = False
        for piece in pieces:
            if type(piece) is _Emitted:
                emitted = True
                if last is not None and last.text == piece.text and not "".join(gap).strip():
                    gap = []
                    continue
                output.extend(gap)
                gap = []
                output.append(piece.text)
                last = piece
            elif piece[1]:
                text = piece[1]
                if last is not None and not text.strip() and not (
                    self._LINE_WINDOW and "\n" in text
                ):
                    gap.append(text)
                else:
                    output.extend(gap)
                    gap = []
                    output.append(text)
                    last = None
        output.extend(gap)
        return "".join(output), emitted

    def _scan(self, value: str) -> _Scan:
        """H3/HAMCP-191: every rule over the whole string, then the collision.

        Known-secret replacement and every free-text and serialized rule run
        first and record their categories; a marker a rule emits is an
        ``_Emitted`` piece, which later rules skip by type, never by text.
        Only then is the original string judged: text that could read as an
        Engineering marker makes the whole string the collision marker, with
        the collision recorded in addition to every category found.

        HAMCP-779, 761, 859: a rule that reads what the rules before it left
        can miss a neighbour of what they replaced. So the finder reads the
        original once more (``_new_finds``) and the text hides the union of
        both. When the union hides no more, the text is the base pipeline's,
        byte for byte.
        """

        pieces, base = self._base_pieces(value)
        hidden, replaced, shown, further = self._union(value, pieces)
        base_categories = frozenset(base)
        categories = base_categories | further if further else base_categories
        if not self._LINE_WINDOW and marker_like_text(value):
            collision = {MARKER_COLLISION_CATEGORY}
            whole = ((0, len(value)),)
            return _Scan(
                MARKER_COLLISION, categories | collision, True,
                MARKER_COLLISION, base_categories | collision, whole, whole,
            )
        if not replaced:
            return _Scan(value, _NOTHING_FOUND, False, value, _NOTHING_FOUND)
        base_text, emitted = self._text_of(pieces) if hidden else (value, False)
        text = base_text
        if shown is not pieces:
            text, emitted = self._text_of(shown)
        return _Scan(
            text, categories, emitted, base_text, base_categories, tuple(hidden), tuple(replaced)
        )

    def _scan_memo(self, value: str) -> _Scan:
        memo = self.segment_memo
        if memo is None:
            return self._scan(value)
        results = memo._current()
        cached = results.get(value)
        if cached is not None:
            memo.hits += 1
            return cached
        result = self._scan(value)
        memo.misses += 1
        if (
            len(value) <= SEGMENT_MEMO_TEXT_LIMIT
            and len(results) < SEGMENT_MEMO_ENTRY_LIMIT
        ):
            results[value] = result
        return result

    def _sanitize_string(self, value: str) -> str:
        """The only string path (HAMCP-191 D1): trust no marker by its text.

        A string this request's identity record holds is Engineering's own
        output: it is bounded again but never rescanned or recounted. Every
        other string, equal text included, runs ``_scan``.
        """

        if self.registry is not None and self.registry.output(value, self.known_secrets):
            return self._truncate(value)
        scan = self._scan_memo(value)
        self.last_scan = scan
        self._record_field(set(scan.categories))
        if MARKER_COLLISION_CATEGORY in scan.categories:
            self.marker_collision_count += 1
            return self._own(MARKER_COLLISION)
        self._base_key = self._bounded(scan.base_text)
        text = scan.text
        if scan.emitted:
            text = self._own(text)
        return self._truncate(text)

    def _bounded(self, text: str) -> str:
        """``text`` as ``_truncate`` would cut it, without counting."""

        if self.max_string is None or len(text) <= self.max_string:
            return text
        return text[: self.max_string] + TRUNCATION_SUFFIX

    def _preserved(self, value: Any) -> bool:
        return self.minted_markers is not None and self.minted_markers.minted(value)

    def _reference_marker(self, value: ReferenceMarker) -> Any:
        # Registry identity only; an unregistered marker, a subclass or a
        # look-alike mapping is ordinary data.
        if not self._preserved(value):
            self._record_field({"reference_marker"})
            return self._own(REFERENCE_MARKER_DENIED)
        if value.valid():
            return value
        self._record_field({"reference_malformed"})
        return self._own(REFERENCE_MALFORMED)

    def _engineering_marker(self, value: Any) -> Any:
        # H3: registry identity only; an unregistered marker or a subclass is
        # withheld, never rendered through repr.
        if (
            type(value) is EngineeringMarker
            and self.minted_markers is not None
            and self.minted_markers.emitted(value)
            and value.valid()
        ):
            return value
        self._record_field({MARKER_COLLISION_CATEGORY})
        self.marker_collision_count += 1
        return self._own(MARKER_COLLISION)

    def _key_text(self, raw_key: Any) -> str:
        # H3/HAMCP-191: every key string passes the scan, a sensitive key's
        # own text included.
        return self._sanitize_string(str(raw_key))

    def _failure(self) -> str:
        self.failed_closed = True
        self._record_field({"sanitization_failure"})
        return self._own(SANITIZATION_FAILURE_MARKER)

    def sanitize(self, value: Any, path: tuple[str, ...] = ()) -> Any:
        if type(value) is ReferenceMarker:
            return self._reference_marker(value)
        if isinstance(value, ReferenceMarker):
            # A subclass is never preserved and never rendered through repr.
            self._record_field({"reference_marker"})
            return self._own(REFERENCE_MARKER_DENIED)
        if isinstance(value, EngineeringMarker):
            return self._engineering_marker(value)
        if isinstance(value, Mapping):
            safe: dict[str, Any] = {}
            base_keys: set[str] = set()
            collided = base_collided = False
            for raw_key, item in value.items():
                key = self._normalize_key(raw_key)
                safe_key: str | None = None
                self._base_key = None
                try:
                    key_category = self._category_for_key(key, path)
                    safe_key = self._key_text(raw_key)
                    base_key = safe_key if self._base_key is None else self._base_key
                    if self._preserved(item):
                        entry = self._reference_marker(item)
                    elif key_category:
                        entry = self._own(self._marker(key_category))
                        self._record_field({key_category})
                    else:
                        entry = self.sanitize(item, (*path, key))
                except Exception:
                    # HAMCP-191: the key is written only as its scanned text;
                    # a key that never finished its scan is withheld.
                    if safe_key is None:
                        safe_key = base_key = self._own(SANITIZATION_FAILURE_MARKER)
                    entry = self._failure()
                # HAMCP-790: two keys that now read alike would keep one
                # entry and drop the other unseen. Every value is still
                # sanitized, so the counts stay at least base's, and the
                # whole mapping is withheld after the loop. HAMCP-779: alike
                # in the base pipeline's text counts as well, or a mapping
                # withheld before could now be shown.
                collided = collided or safe_key in safe
                safe[safe_key] = entry
                base_collided = base_collided or base_key in base_keys
                base_keys.add(base_key)
            if collided or base_collided:
                if base_collided or not self._STORED_RECORD:
                    self._record_field({"token"})
                return self._own(self._marker("token"))
            return safe
        if isinstance(value, list):
            return [self._sanitize_item(item, (*path, "item")) for item in value]
        if isinstance(value, tuple):
            return tuple(self._sanitize_item(item, (*path, "item")) for item in value)
        if isinstance(value, str):
            try:
                return self._sanitize_string(value)
            except Exception:
                return self._failure()
        if value is None or isinstance(value, (bool, int, float)):
            return value
        try:
            return self._sanitize_string(repr(value))
        except Exception:
            return self._failure()

    def _sanitize_item(self, item: Any, path: tuple[str, ...]) -> Any:
        try:
            return self.sanitize(item, path)
        except Exception:
            return self._failure()


class _StoredPlanSanitizer(_Sanitizer):
    """HAMCP-191 D11: the re-scan of a stored change plan, and nothing else.

    A stored plan has been through ``ChangePlan.to_dict()`` and the plan
    database, so no string in it is the object Engineering produced and the
    identity record cannot hold it. Until HAMCP-207 persists that identity,
    this pass keeps beta.19's marker tolerance for stored plans only: text
    between canonical ``[REDACTED:<category>]`` markers is scanned by every
    rule, the markers themselves are kept and not counted, and look-alike
    text is not judged. Every other part of the strict sanitizer (key text,
    reference markers, failure handling, truncation) is unchanged. Only the
    allow-listed stored-plan call sites may use it (``rescan_stored_plan``).
    """

    _PASS = "stored_plan"
    _STORED_RECORD = True
    # HAMCP-779: what this pass lets through comes back as it was scanned
    # (``rescan_stored_plan(judge=True)``), not with the finder's text.
    judge = False

    @staticmethod
    def _replace(text: str, pattern: re.Pattern[str], category: str, form: str, categories: set[str]) -> str:
        marker = f"[REDACTED:{category}]"

        def replace(match: re.Match[str]) -> str:
            categories.add(category)
            start, stop = _hidden(match, form)
            return match.string[match.start():start] + marker + match.string[stop:match.end()]

        if "[REDACTED:" not in text:
            return pattern.sub(replace, text)
        parts = REDACTION_MARKER.split(text)
        markers = REDACTION_MARKER.findall(text)
        output: list[str] = []
        for index, part in enumerate(parts):
            output.append(pattern.sub(replace, part))
            if index < len(markers):
                output.append(markers[index])
        return "".join(output)

    def _segment_scan(self, text: str) -> tuple[str, frozenset[str], str]:
        """The base text of one segment, its categories, and the text to show."""

        categories: set[str] = set()
        safe = secret_paths.redact(text)
        if safe != text:
            categories.add("token")
        for secret in self.known_secrets:
            if secret in safe:
                safe = safe.replace(secret, self._marker("token"))
                categories.add("token")
        for pattern, category, form in _SEGMENT_RULES:
            safe = self._replace(safe, pattern, category, form, categories)
        # Resplit so a serialized rule never rewrites a marker just emitted.
        parts = REDACTION_MARKER.split(safe)
        markers = REDACTION_MARKER.findall(safe)
        rebuilt: list[str] = []
        for index, part in enumerate(parts):
            for pattern, category in _SERIALIZED_PATTERNS:
                part = self._replace(part, pattern, category, "prefix", categories)
            rebuilt.append(part)
            if index < len(markers):
                rebuilt.append(markers[index])
        base = "".join(rebuilt)
        return base, frozenset(categories), self._segment_shown(text, base)

    def _segment_shown(self, text: str, base: str) -> str:
        """The finder's text of one segment; ``base`` when it hides no more."""

        pieces: list[Any] = [(0, text)]
        if base != text:
            pieces, _categories = self._base_pieces(text, keep_prefix=True)
        elif not self._new_finds(text, []):
            return base
        _hidden_parts, _replaced, shown, _further = self._union(text, pieces)
        if shown is pieces:
            return base
        if base != text and base != self._plain(pieces):
            # A known secret read inside a marker of this pass: what the base
            # pipeline hid has no exact place, so nothing is shown.
            return self._marker("token")
        return self._plain(shown)

    @staticmethod
    def _plain(pieces: list[Any]) -> str:
        return "".join(piece.text if type(piece) is _Emitted else piece[1] for piece in pieces)

    def _segment(self, text: str) -> tuple[str, frozenset[str], str]:
        memo = self.segment_memo
        if memo is None:
            return self._segment_scan(text)
        results = memo._current()
        cached = results.get(text)
        if cached is not None:
            memo.hits += 1
            return cached
        result = self._segment_scan(text)
        memo.misses += 1
        if len(text) <= SEGMENT_MEMO_TEXT_LIMIT and len(results) < SEGMENT_MEMO_ENTRY_LIMIT:
            results[text] = result
        return result

    def _sanitize_string(self, value: str) -> str:
        parts = REDACTION_MARKER.split(value)
        markers = REDACTION_MARKER.findall(value)
        categories: set[str] = set()
        output: list[str] = []
        display: list[str] = []
        for index, part in enumerate(parts):
            safe, detected, shown = self._segment(part)
            output.append(safe)
            display.append(shown)
            categories.update(detected)
            if index < len(markers):
                output.append(markers[index])
                display.append(markers[index])
        self._record_field(categories)
        base = _STORED_PLAN_REPEATED_MARKER.sub(r"\1", "".join(output))
        if display == output or (self.judge and not categories):
            text = base
        else:
            text = _STORED_PLAN_REPEATED_MARKER.sub(r"\1", "".join(display))
        self._base_key = self._bounded(base)
        return self._truncate(text, judged=base)


class _StoredRecordSanitizer(_Sanitizer):
    """HAMCP-779: the strict pass for a site that judges a stored record.

    The verdict, the categories and the counts are the base pipeline's, so a
    record that was accepted before stays accepted. A string in which that
    pipeline finds nothing comes back unchanged, for a site that hashes or
    compares it; in any other the finder's text is returned, so a neighbour
    is hidden too. Text let through here is hidden where it leaves the
    server.
    """

    _STORED_RECORD = True

    def _sanitize_string(self, value: str) -> str:
        if self.registry is not None and self.registry.output(
            value, self.known_secrets, stored_record=True
        ):
            return self._truncate(value)
        scan = self._scan_memo(value)
        self._record_field(set(scan.base_categories))
        if MARKER_COLLISION_CATEGORY in scan.base_categories:
            self.marker_collision_count += 1
            return self._own(MARKER_COLLISION)
        self._base_key = self._bounded(scan.base_text)
        if not scan.base_categories:
            return self._truncate(value, screened=not scan.categories)
        return self._truncate(self._own(scan.text), judged=scan.base_text)


class _LineWindowSanitizer(_Sanitizer):
    """HAMCP-191 H3: one newline-delimited log window, in two passes.

    Pass 1 runs every rule over the whole window, so a credential whose
    anchor and value sit on different lines (LF or CRLF), or a quoted value
    that spans lines, is still found. Each replacement keeps the line breaks
    its match consumed, so the window keeps its line count, and markers on
    different lines are never merged. Pass 2 judges marker look-alikes per
    original line: a marker-like line becomes the collision marker alone and
    its neighbours keep their pass-1 text (a CRLF line keeps its terminator).
    A look-alike that only forms
    across lines collapses the lines that form it; one no pair of lines
    explains collapses the window (fail closed).
    """

    _PASS = "line_window"
    _LINE_WINDOW = True

    def window(self, lines: list[str]) -> list[str]:
        if any(type(line) is not str or "\n" in line for line in lines):
            raise ValueError("line_window_input")
        if not lines:
            return []
        # Pass 1: every rule over the whole window.
        scan = self._scan("\n".join(lines))
        safe = scan.text.split("\n")
        if len(safe) != len(lines):
            raise ValueError("line_window_shape")
        # Pass 2: marker look-alikes per original line.
        collided = [marker_like_text(line) for line in lines]
        for index in range(1, len(lines)):
            if not (collided[index - 1] or collided[index]) and marker_like_text(
                lines[index - 1] + "\n" + lines[index]
            ):
                collided[index - 1] = collided[index] = True
        if marker_like_text("\n".join("" if hit else line for hit, line in zip(collided, lines))):
            collided = [True] * len(lines)
        output: list[str] = []
        for original, line, hit in zip(lines, safe, collided):
            if hit:
                self.marker_collision_count += 1
                self.redacted_field_count += 1
                # The line's own CRLF terminator half is kept, never content.
                output.append(MARKER_COLLISION + ("\r" if original.endswith("\r") else ""))
                continue
            if line != original:
                self.redacted_field_count += 1
            output.append(line)
        self.categories.update(scan.categories)
        if self.marker_collision_count:
            self.categories.add(MARKER_COLLISION_CATEGORY)
        return output


def _result(sanitizer: _Sanitizer, value: Any) -> SanitizationResult:
    try:
        safe = sanitizer.sanitize(value)
    except Exception:
        safe = sanitizer._failure()
    if sanitizer.marker_collision_count:
        with _COUNTER_LOCK:
            _COUNTERS["marker_collisions"] += sanitizer.marker_collision_count
    categories = tuple(sorted(sanitizer.categories)[:MAX_REDACTION_CATEGORIES])
    return SanitizationResult(
        value=safe,
        redacted_field_count=sanitizer.redacted_field_count,
        redaction_categories=categories,
        truncated_field_count=sanitizer.truncated_field_count,
        failed_closed=sanitizer.failed_closed,
        marker_collision_count=sanitizer.marker_collision_count,
    )


def rescan_stored_plan(
    value: Any,
    *,
    known_secrets: tuple[str, ...] = (),
    max_string: int | None = None,
    segment_memo: SegmentMemo | None = None,
    judge: bool = False,
) -> SanitizationResult:
    """Re-scan a stored change plan with beta.19 marker tolerance (D11).

    The one reviewed exception to the strict-only pass. It exists because a
    stored plan carries Engineering's own markers (truncated review
    projections, redacted approval notes, bounded validation evidence) as
    rebuilt strings that no identity record can hold. New plans are
    sanitized strictly when they are created; this pass only re-reads what
    Engineering stored. HAMCP-207 removes it. A code-derived test pins the
    exact call sites allowed to use it.

    HAMCP-779: the verdict and the counts are those of the release that
    stored the plan; the text is the finder's, for showing. With ``judge``
    a string that verdict finds nothing in keeps its text, for a value that
    is compared with its hash or with another stored value afterwards.
    """

    sanitizer = _StoredPlanSanitizer(
        known_secrets=known_secrets,
        max_string=max_string,
        segment_memo=segment_memo,
    )
    sanitizer.judge = judge
    return _result(sanitizer, value)


def cut_text(text: str, limit: int) -> str:
    """The first ``limit`` characters of screened ``text``, or fewer: a cut
    that would split a marker moves in front of it."""

    if len(text) <= limit:
        return text
    for match in REDACTION_MARKER.finditer(text, max(0, limit - 64), limit + 64):
        if match.start() < limit < match.end():
            return text[: match.start()]
    return text[:limit]


def sanitize_stored_record(
    value: Any,
    *,
    known_secrets: tuple[str, ...] = (),
    max_string: int | None = None,
    segment_memo: SegmentMemo | None = None,
    registry: ReferenceMarkerRegistry | None = None,
) -> SanitizationResult:
    """The strict pass with the verdict of the release before HAMCP-779.

    Only for a site that judges a stored record, or that hashes or compares
    the text it gets back (``_StoredRecordSanitizer``). Everything else uses
    ``sanitize_untrusted_data``, so a site nobody thought of hides more, never
    less. A code-derived test pins the call sites.
    """

    return _result(
        _StoredRecordSanitizer(
            known_secrets=known_secrets,
            max_string=max_string,
            registry=registry,
            segment_memo=segment_memo,
        ),
        value,
    )


def sanitize_untrusted_data(
    value: Any,
    *,
    known_secrets: tuple[str, ...] = (),
    max_string: int | None = None,
    preserve_reference_markers: ReferenceMarkerRegistry | None = None,
    identity_markers_only: bool = True,
    segment_memo: SegmentMemo | None = None,
    registry: ReferenceMarkerRegistry | None = None,
    spans: ScreenedSpans | None = None,
) -> SanitizationResult:
    """Recursively sanitize untrusted data, failing closed at each field.

    HAMCP-191 D1: the strict pass is the only pass, for every caller. No
    input text counts as already redacted. Every string, key text included,
    runs every rule; text that could read as a redaction or truncation marker
    is then replaced whole by ``MARKER_COLLISION`` (D2), with the collision
    counted in addition to every category the rules found.
    ``identity_markers_only`` remains for HAMCP-162 call sites and accepts
    only ``True``.

    ``registry`` (D4) is the request's identity record. Strings this pass
    produces that carry a marker or the truncation suffix are registered in
    it, and a string it already holds is kept as Engineering's own output,
    by object identity only. Without it, Engineering's own earlier output is
    scanned like any other text.

    ``preserve_reference_markers`` (default off) takes the registry of one
    YAML read. It keeps a marker that registry minted, by object identity,
    whose name still matches the minting grammar, even under a sensitive
    key. Only the HAMCP-162 YAML reader passes it.

    ``segment_memo`` (default off, HAMCP-171 D5) reuses the pure string scan
    for identical text within one caller job. The result is identical with
    or without it.

    ``spans`` (default off) receives what was replaced, when ``value`` is one
    string.
    """

    if type(identity_markers_only) is not bool:
        raise TypeError("identity_markers_only takes a bool")
    if not identity_markers_only:
        # D1: the marker-trusting default mode is retired.
        raise TypeError("identity_markers_only=False is no longer supported")
    sanitizer = _Sanitizer(
        known_secrets=known_secrets,
        max_string=max_string,
        preserve_reference_markers=preserve_reference_markers,
        registry=registry,
        segment_memo=segment_memo,
    )
    result = _result(sanitizer, value)
    if spans is not None and type(value) is str and sanitizer.last_scan is not None:
        spans.hidden = sanitizer.last_scan.hidden
        spans.replaced = sanitizer.last_scan.replaced
    return result


def sanitize_log_lines(
    lines: list[str], *, known_secrets: tuple[str, ...] = ()
) -> SanitizationResult:
    """Sanitize one Core log window given as its lines (HAMCP-191 H3).

    ``value`` is the list of sanitized lines, one per input line. Counts are
    per line: ``redacted_field_count`` counts changed or collided lines and
    ``marker_collision_count`` counts collided lines. Any failure returns
    ``failed_closed`` with no line content.
    """

    sanitizer = _LineWindowSanitizer(known_secrets=known_secrets, max_string=None)
    try:
        safe: Any = sanitizer.window(list(lines))
    except Exception:
        safe = None
        sanitizer.failed_closed = True
        sanitizer._record_field({"sanitization_failure"})
    if sanitizer.marker_collision_count:
        with _COUNTER_LOCK:
            _COUNTERS["marker_collisions"] += sanitizer.marker_collision_count
    return SanitizationResult(
        value=safe,
        redacted_field_count=sanitizer.redacted_field_count,
        redaction_categories=tuple(sorted(sanitizer.categories)[:MAX_REDACTION_CATEGORIES]),
        failed_closed=sanitizer.failed_closed,
        marker_collision_count=sanitizer.marker_collision_count,
    )


_ABSENT = object()


@dataclass(frozen=True)
class PlanContentScreen:
    """One plan-record screen: the record to store and what was found.

    ``findings`` holds the schema paths (list positions as ``"*"``) whose new
    content the strict pass changed, never the content. ``refused`` is set
    when a finding sits on a path the caller's policy refuses, on a key, or
    when an exempt value contains a known secret; ``failed`` when the screen
    itself failed. Either way the caller must not store the record.
    """

    value: Any
    findings: tuple[tuple[str, ...], ...]
    categories: tuple[str, ...]
    refused: bool
    failed: bool

    @property
    def redaction_applied(self) -> bool:
        return bool(self.findings)


class _PlanContentSanitizer(_Sanitizer):
    """HAMCP-191 Direction A: the strict pass over NEW plan-record content.

    Content equal to the stored baseline at the same JSON path is the
    record's old content: it is written back unchanged and never rescanned
    here (re-reading old content is D11's job). Every other string, a key or
    an identifier included, runs the strict ``_scan`` unless it is the very
    object the request's identity record holds. HAMCP-779: the verdict is
    the base pipeline's, so a stored record can still be saved; a new record
    was judged by the finder before (``_require_strict_new_plan``). An exempt
    dispatch value
    whose schema validator accepts it is scanned but never rewritten: a
    finding on it refuses the write.
    """

    _PASS = "plan_content"

    def __init__(
        self,
        *,
        known_secrets: tuple[str, ...],
        registry: ReferenceMarkerRegistry | None,
        exempt: Any,
        refuse: Any,
    ) -> None:
        super().__init__(known_secrets=known_secrets, max_string=None, registry=registry)
        self.exempt = exempt
        self.refuse = refuse
        self.findings: set[tuple[str, ...]] = set()
        self.refused = False

    def _own(self, text: str) -> str:
        # The stored record is rebuilt from JSON; identity cannot survive it.
        return text

    def _finding(self, pattern: tuple[str, ...], *, refuse: bool = False) -> None:
        self.findings.add(pattern)
        if refuse or self.refuse(pattern):
            self.refused = True

    def _text(self, value: str, source: Any, pattern: tuple[str, ...]) -> str:
        validator = self.exempt(pattern)
        if validator is not None:
            # Exempt by schema: never rewritten, so dispatch and recovery
            # state stays byte-exact. A value outside the field's format
            # refuses the write; one inside it is still strictly scanned (a
            # JWT fits the request-id alphabet) and any finding refuses too.
            scan = self._scan(value)
            categories = scan.base_categories
            if not validator(value) or categories or scan.base_text != value:
                self._record_field(set(categories) or {"redacted"})
                self._finding(pattern, refuse=True)
            return value
        if (
            self.registry is not None
            and type(source) is str
            and source == value
            and self.registry.output(source, self.known_secrets, stored_record=True)
        ):
            return value
        scan = self._scan(value)
        categories = scan.base_categories
        if not categories and scan.base_text == value:
            return value
        self._record_field(set(categories) or {"redacted"})
        self._finding(pattern)
        if MARKER_COLLISION_CATEGORY in categories:
            self.marker_collision_count += 1
            return MARKER_COLLISION
        return scan.text

    def screen(
        self,
        value: Any,
        old: Any,
        source: Any,
        pattern: tuple[str, ...],
        keys: tuple[str, ...],
    ) -> Any:
        if old is not _ABSENT and type(old) is type(value) and old == value:
            return value
        if isinstance(value, dict):
            old_map = old if isinstance(old, dict) else None
            source_map = source if isinstance(source, dict) else None
            safe: dict[str, Any] = {}
            for key, item in value.items():
                if type(key) is not str:
                    raise TypeError("plan record keys are strings")
                child = (*pattern, key)
                normalized = normalize_key(key)
                if old_map is not None and key in old_map:
                    safe_key = key
                    old_item = old_map[key]
                else:
                    scan = self._scan(key)
                    categories = scan.base_categories
                    if categories or scan.base_text != key:
                        # A key is structure; it is refused, never rewritten.
                        self._record_field(set(categories) or {"redacted"})
                        self._finding(child, refuse=True)
                    safe_key = key
                    old_item = _ABSENT
                source_item = source_map.get(key, _ABSENT) if source_map is not None else _ABSENT
                category = key_category(normalized, keys)
                changed = not (
                    old_item is not _ABSENT and type(old_item) is type(item) and old_item == item
                )
                if (
                    category
                    and changed
                    and self.exempt(child) is None
                    and item not in (None, "", [], {})
                ):
                    self._record_field({category})
                    self._finding(child)
                    safe[safe_key] = self._marker(category)
                    continue
                safe[safe_key] = self.screen(item, old_item, source_item, child, (*keys, normalized))
            if len(safe) != len(value):
                raise ValueError("plan_content_key_collision")
            return safe
        if isinstance(value, list):
            old_list = old if isinstance(old, list) else None
            source_list = source if isinstance(source, (list, tuple)) else None
            return [
                self.screen(
                    item,
                    old_list[index] if old_list is not None and index < len(old_list) else _ABSENT,
                    source_list[index] if source_list is not None and index < len(source_list) else _ABSENT,
                    (*pattern, "*"),
                    (*keys, "item"),
                )
                for index, item in enumerate(value)
            ]
        if isinstance(value, str):
            return self._text(value, source, pattern)
        if value is None or type(value) in (bool, int, float):
            return value
        raise TypeError("plan records hold JSON values only")


def screen_plan_content(
    record: dict[str, Any],
    *,
    baseline: dict[str, Any] | None,
    source: Any = None,
    known_secrets: tuple[str, ...] = (),
    registry: ReferenceMarkerRegistry | None = None,
    exempt: Any = lambda pattern: None,
    refuse: Any = lambda pattern: True,
) -> PlanContentScreen:
    """Strict-screen the new content of one plan record (HAMCP-191 A).

    ``record`` is the JSON form about to be stored; ``baseline`` the JSON
    form already stored (``None`` for a new record, so all of it is new).
    ``source`` is the identity-preserving form of the same record, used only
    to recognize strings this request's ``registry`` produced. ``exempt``
    maps a schema path to a validator for dispatch values kept byte-exact;
    ``refuse`` says whether a finding on a path refuses the write instead of
    redacting it. Any screen failure fails closed with no value.
    """

    sanitizer = _PlanContentSanitizer(
        known_secrets=tuple(known_secrets),
        registry=registry,
        exempt=exempt,
        refuse=refuse,
    )
    try:
        if type(record) is not dict:
            raise TypeError("plan record is a mapping")
        safe = sanitizer.screen(
            record,
            _ABSENT if baseline is None else baseline,
            _ABSENT if source is None else source,
            (),
            (),
        )
        failed = False
    except Exception:
        safe, failed = None, True
    if sanitizer.marker_collision_count:
        with _COUNTER_LOCK:
            _COUNTERS["marker_collisions"] += sanitizer.marker_collision_count
    return PlanContentScreen(
        value=safe,
        findings=tuple(sorted(sanitizer.findings)),
        categories=tuple(sorted(sanitizer.categories)[:MAX_REDACTION_CATEGORIES]),
        refused=sanitizer.refused or failed,
        failed=failed,
    )
