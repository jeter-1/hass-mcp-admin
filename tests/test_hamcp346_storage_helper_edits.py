"""HAMCP-346 increment 1: storage-helper edits judged against Core's answers.

Every claim about Home Assistant Core here comes from
``docs/evidence/hamcp346/storage-update-truth-table.json``: what Core
2026.11.3 stores for each synthetic ``{type}/update`` proposal.  Class A:
Core refuses.  Class B: Core accepts and stores a different item.  Class C:
Core stores exactly the proposal.  Engineering must refuse A and B, and must
accept C unless one of its named stricter rules refuses a new value.

All fixtures are synthetic.  Nothing here reads Home Assistant.
"""

from __future__ import annotations

import copy
import dataclasses
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import types
from typing import Any
import unittest
from unittest import mock
import warnings


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import (  # noqa: E402
    ErrorCode,
    GovernanceError,
    HomeAssistantApiError,
)
from ha_mcp_engineering import approval_web  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.f3 import operational_models  # noqa: E402
from ha_mcp_engineering.f3.contracts import LockMode, LockScope  # noqa: E402
from ha_mcp_engineering.f3_configuration import locks as f3_locks  # noqa: E402
from ha_mcp_engineering.f3_configuration import (  # noqa: E402
    strategies as f3_strategies,
)
from ha_mcp_engineering.f3_runtime import registry as f3_registry  # noqa: E402
from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration  # noqa: E402
from ha_mcp_engineering.governance import policy  # noqa: E402
from ha_mcp_engineering.governance import resources  # noqa: E402
from ha_mcp_engineering.governance import semantic_projection  # noqa: E402
from ha_mcp_engineering.governance import service as governance_service  # noqa: E402
from ha_mcp_engineering.governance.models import (  # noqa: E402
    ChangeRiskAssessment,
    ConfigurationOperation,
    RiskLevel,
    StepExecutionStatus,
)
from ha_mcp_engineering.governance.normalize import stable_hash  # noqa: E402
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.governance.task_models import ExecutionTaskState  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    STORAGE_HELPER_CONFIGURATION_PROFILE,
    f3_requirements,
)
from ha_mcp_engineering.request_context import (  # noqa: E402
    begin_request,
    end_request,
)
from tests.core_authority_fakes import require_core_authority  # noqa: E402
from tests.hamcp069a_entity_fixtures import _provider_identity  # noqa: E402
from tests.test_dev14_configuration_plans import (  # noqa: E402
    ConfigurationPlanTestCase,
)


EVIDENCE = ROOT / "docs" / "evidence" / "hamcp346"
TABLE_PATH = EVIDENCE / "storage-update-truth-table.json"
GENERATOR_PATH = EVIDENCE / "generate_storage_truth_table.py"
CORE_SOURCES_PATH = (
    ROOT / "docs" / "evidence" / "hamcp315" / "core-sources" / "2026.11.3.json"
)
SCRATCH = ROOT / ".artifacts" / "hamcp346"
CORE_ARCHIVE = SCRATCH / "core-archive" / "core-92da9f15.tar.gz"
PROBATIO_WHEEL = SCRATCH / "wheels" / "probatio-0.13.0-py3-none-any.whl"

TABLE = json.loads(TABLE_PATH.read_text(encoding="utf-8"))
ROWS = {row["id"]: row for row in TABLE["rows"]}
ITEM_ID = TABLE["item_id"]

NEW_TYPES = (
    "counter",
    "input_button",
    "input_datetime",
    "input_select",
    "input_text",
    "timer",
)
EXISTING_TYPES = ("input_boolean", "input_number")

# Rows per type and class in the committed table.
CLASS_COUNTS = {
    "counter": {"A": 107, "B": 72, "C": 129},
    "input_boolean": {"A": 57, "B": 19, "C": 29},
    "input_button": {"A": 45, "B": 1, "C": 26},
    "input_datetime": {"A": 84, "B": 50, "C": 72},
    "input_number": {"A": 326, "B": 68, "C": 181},
    "input_select": {"A": 95, "B": 25, "C": 38},
    "input_text": {"A": 205, "B": 52, "C": 120},
    "timer": {"A": 68, "B": 70, "C": 38},
}

# Engineering's stricter rules (design section 4 with Josh's R1), in module
# order.  Each refuses a new value that breaks the helper, or that
# Engineering cannot confirm Home Assistant reads.
DURATION = "timer_duration_max_hours"
OPTION_LEN = "input_select_option_max_length"
PATTERN = "input_text_pattern_compiles"
PATTERN_LEN = "input_text_pattern_max_length"
DATETIME = "input_datetime_initial_readable"
STEP = "counter_step_positive"
ORDER = "counter_minimum_not_above_maximum"
RANGE = "counter_integer_64_bit"
# The plan warnings (R1), in module order.  Each names a new value Core
# accepts that only costs usability; the owner can still set it.
BLANK = "name_not_blank"
NAME_LEN = "name_max_length"
ICON_LEN = "icon_max_length"
YEARS = "timer_duration_years"
OPTION = "input_select_option_not_empty"
SPELLING = "input_datetime_initial_spelling"
BOUNDS = "counter_initial_within_bounds"
EXACT = "counter_integer_browser_exact"

RULE_FIELDS = {
    DURATION: ("duration",),
    OPTION_LEN: ("options",),
    PATTERN: ("pattern",),
    PATTERN_LEN: ("pattern",),
    DATETIME: ("has_date", "has_time", "initial"),
    STEP: ("step",),
    ORDER: ("maximum", "minimum"),
    RANGE: ("initial", "maximum", "minimum", "step"),
}
RULE_TYPES = {
    DURATION: ("timer",),
    OPTION_LEN: ("input_select",),
    PATTERN: ("input_text",),
    PATTERN_LEN: ("input_text",),
    DATETIME: ("input_datetime",),
    STEP: ("counter",),
    ORDER: ("counter",),
    RANGE: ("counter",),
}
# What each refusal says: the effect, then what is accepted.
REFUSAL_TEXT = {
    DURATION: (
        "starting a timer this long can fail with an overflow error, because "
        "it would end after the year 9999",
        "a duration of at most 50000000 whole hours, as H:MM:SS",
    ),
    OPTION_LEN: (
        "selecting an option longer than 255 characters fails and the "
        "helper's state falls back to unknown",
        "options of at most 255 characters each",
    ),
    PATTERN: (
        "Home Assistant cannot compile this pattern, so every later change "
        "of the text fails",
        "a regular expression that Python's re module compiles",
    ),
    PATTERN_LEN: (
        "a pattern longer than 255 characters is too long for Engineering "
        "to confirm it compiles",
        "a pattern of at most 255 characters",
    ),
    DATETIME: (
        "Engineering cannot confirm Home Assistant reads this initial value "
        "for the chosen date and time parts, and a value it cannot read "
        "stops the helper from loading",
        "initial as YYYY-MM-DD HH:MM:SS with both has_date and has_time, "
        "YYYY-MM-DD with has_date only, or HH:MM:SS with has_time only, or "
        "another spelling Engineering confirms Home Assistant reads; omit "
        "initial to clear it",
    ),
    STEP: (
        "a step of 0 makes every counter.set_value call fail with a "
        "division by zero",
        "a step of 1 or more",
    ),
    ORDER: (
        "a minimum above the maximum makes every counter.set_value call "
        "fail, and every increment, decrement and reset ends at the "
        "maximum",
        "a minimum no greater than the maximum, or a null minimum or "
        "maximum",
    ),
    RANGE: (
        "Home Assistant cannot save a number outside the 64-bit range to "
        "its store",
        "integers from -9223372036854775808 to 18446744073709551615 for "
        "initial, minimum, maximum and step",
    ),
}
WARNING_FIELDS = {
    BLANK: ("name",),
    NAME_LEN: ("name",),
    ICON_LEN: ("icon",),
    YEARS: ("duration",),
    OPTION: ("options",),
    SPELLING: ("has_date", "has_time", "initial"),
    BOUNDS: ("initial", "maximum", "minimum"),
    EXACT: ("initial", "maximum", "minimum", "step"),
}
WARNING_TYPES = {
    BLANK: NEW_TYPES,
    NAME_LEN: NEW_TYPES,
    ICON_LEN: NEW_TYPES,
    YEARS: ("timer",),
    OPTION: ("input_select",),
    SPELLING: ("input_datetime",),
    BOUNDS: ("counter",),
    EXACT: ("counter",),
}
# Each warning's text; None where the text depends on the value.
WARNING_TEXT = {
    BLANK: (
        "{helper_type} name is blank: this helper will have no visible name "
        "in lists and pickers."
    ),
    NAME_LEN: (
        "{helper_type} name is longer than 255 characters: it may not fit in "
        "lists, pickers or the approval page."
    ),
    ICON_LEN: (
        "{helper_type} icon is longer than 255 characters: no icon set names "
        "an icon this long, so the helper may show no icon."
    ),
    YEARS: None,
    OPTION: "input_select has an empty option: it shows as a blank choice.",
    SPELLING: None,
    BOUNDS: (
        "counter initial is outside its minimum and maximum: after a start "
        "without a restored value the counter shows its initial value, "
        "outside its own limits, and a reset moves it to the nearest limit."
    ),
    EXACT: (
        "counter {field} is beyond 9007199254740991 in size: a browser shows "
        "it rounded, and saving this helper from the Home Assistant UI can "
        "write the rounded value back."
    ),
}
EMPTY_DATETIME_WARNING = (
    "input_datetime initial is empty: Home Assistant treats it as no initial "
    "value. Omit initial to clear it."
)


def _labels(prefix: str, *indexes: int) -> list[str]:
    return [f"{prefix}/{index}" for index in indexes]


def _closed(*groups: tuple[tuple[Any, ...], list[str]]) -> dict[str, tuple[Any, ...]]:
    closed: dict[str, tuple[Any, ...]] = {}
    for findings, labels in groups:
        for label in labels:
            assert label not in closed, label
            closed[label] = findings
    return closed


def _warned(
    *groups: tuple[tuple[Any, ...], list[str]],
) -> dict[str, tuple[Any, ...]]:
    return _closed(
        (((BLANK, ("name",)),), ["set/name/13"]),
        (((NAME_LEN, ("name",)),), ["set/name/27"]),
        (((ICON_LEN, ("icon",)),), ["set/icon/27"]),
        *groups,
    )


# The closed, hand-reviewed list of proposals Core stores exactly and
# Engineering's stricter rules refuse as new values: row label -> rule ids.
STRICTER_REFUSED = {
    "timer": _closed(((DURATION,), ["set/duration/34"])),
    "input_button": {},
    "input_select": _closed(((OPTION_LEN,), ["set/options/42"])),
    "input_text": _closed(
        ((PATTERN_LEN,), ["set/pattern/27"]),
        ((PATTERN,), _labels("set/pattern", 32, 33, 35, 36)),
    ),
    "input_datetime": _closed(
        (
            (DATETIME,),
            ["set/has_date/2", "set/has_time/2"]
            + _labels("set/initial", *range(13, 20), *range(26, 34), 36, 37, 38)
            + _labels("cross", 2, 3, 5, 6, 10, 11, 12, 13, 16, 18, 19, 20),
        ),
    ),
    "counter": _closed(
        (
            (RANGE,),
            ["set/initial/35", "set/maximum/35", "set/step/35"],
        ),
        ((STEP,), ["set/step/3"]),
        ((RANGE, ORDER), ["set/minimum/35"]),
        (
            (ORDER,),
            _labels("set/minimum", 7, 8, 27, 28, 29, 30, 31, 32)
            + _labels("set/maximum", 5, 33, 34)
            + _labels("cross", 28, 29, 30, 31, 37, 38),
        ),
        ((ORDER, STEP), ["cross/36"]),
    ),
}

_IN_BOUNDS = (BOUNDS, WARNING_FIELDS[BOUNDS])


def _exact(field: str) -> tuple[str, tuple[str, ...]]:
    return (EXACT, (field,))


# The closed, hand-reviewed list of proposals Core stores exactly and
# Engineering accepts with plan warnings: row label -> (rule, fields) in the
# order the plan shows them.
PLAN_WARNED = {
    "timer": _warned(
        (((BLANK, ("name",)),), ["set/name/12"]),
        (((YEARS, ("duration",)),), ["set/duration/33"]),
    ),
    "input_button": _warned(),
    "input_select": _warned(
        (
            ((OPTION, ("options",)),),
            _labels("set/options", 31, 32, 33) + ["cross/4"],
        ),
    ),
    "input_text": _warned(),
    "input_datetime": _warned(
        (
            ((SPELLING, WARNING_FIELDS[SPELLING]),),
            _labels("set/initial", 12, 35) + _labels("cross", 1, 8, 15),
        ),
    ),
    "counter": _warned(
        ((_IN_BOUNDS,), _labels("set/initial", 5, 7, 8, 27, 28, 29, 30, 31, 33)),
        ((_IN_BOUNDS, _exact("initial")), _labels("set/initial", 32, 34)),
        ((_IN_BOUNDS,), ["set/minimum/26"]),
        ((_exact("minimum"),), ["set/minimum/34"]),
        ((_IN_BOUNDS,), _labels("set/maximum", 3, 4)),
        ((_exact("maximum"),), ["set/maximum/32"]),
        ((_exact("step"),), ["set/step/32"]),
        (
            (_IN_BOUNDS,),
            _labels(
                "cross",
                *(6, 7, 11, 12, 16, 18, 19, 20, 23, 24, 25, 32, 33, 35),
            ),
        ),
    ),
}

# Where the unchanged input_boolean and input_number validators differ from
# Core.  These predate HAMCP-346 and are pinned so a change is noticed; the
# accepted class B rows left below are defects, not decisions.
# Release 2.12.0 Q1 (Josh, "4. Warnings yes") made a blank or over-long
# name or icon (set/name/13, set/name/27, set/icon/27) a plan warning for
# both types, as for the new types; ``NameIconWarningTests`` pins it.
INPUT_BOOLEAN_REFUSED_C: set[str] = set()
# Release 2.12.0 B1a closed the two older defects the table found: a step
# below Core's 1e-9 (set/step/31, cross/28) was accepted, and a list or
# mapping mode (set/mode/20 to 25) raised TypeError. Both are now refused.
INPUT_NUMBER_ACCEPTED_A: set[str] = set()
INPUT_NUMBER_ACCEPTED_B = set(
    _labels("set/min", 3, 4, 5, 6, 27)
    + _labels("set/max", 4, 6, 7, 8, 27, 29)
    + _labels("set/initial", 3, 4, 6, 27, 29)
    + _labels("set/step", 4, 6, 27, 29)
    + _labels("cross", 6, 21, 23, 24, 25, 27)
)
INPUT_NUMBER_TYPE_ERROR: set[str] = set()
INPUT_NUMBER_REFUSED_C = {
    "set/max/26",
    "set/max/30",
    "set/max/31",
    "set/step/32",
    "set/unit_of_measurement/27",
    "cross/33",
}

# A synthetic password-like value; no surface may show it.
SYNTHETIC_SECRET_TEXT = "Synthetic9!kept#Text"

# What an input_datetime refusal says is accepted, for each allowed pair of
# (has_date, has_time): the form that helper stores, with an example, then
# the other spellings Engineering confirms Core reads.
DATETIME_ACCEPTS = {
    (True, True): (
        "initial as YYYY-MM-DD HH:MM:SS for this helper (has_date and has_time), "
        'for example "2000-01-02 03:04:05", also with a T in place of the '
        "space, a one-digit month, day, hour, minute or second, no seconds, a "
        "fraction of a second after the seconds, and an offset at the end as "
        "Z, +HH, +HHMM or +HH:MM (or with -); omit initial to clear it"
    ),
    (True, False): (
        "initial as YYYY-MM-DD for this helper (has_date only), "
        'for example "2000-01-02", also with a one-digit month or day; omit '
        "initial to clear it"
    ),
    (False, True): (
        "initial as HH:MM:SS for this helper (has_time only), "
        'for example "03:04:05", also with one-digit parts, and HH:MM without '
        "seconds; omit initial to clear it"
    ),
}

_RULE_IN_ERROR = re.compile(
    r" is outside Engineering's rule ([a-z_0-9]+) for new values: "
)


def _rows(kind: str) -> list[dict[str, Any]]:
    return [row for row in TABLE["rows"] if row["type"] == kind]


def _label(row: dict[str, Any]) -> str:
    return row["id"].split("/", 1)[1]


def _target(kind: str) -> str:
    return f"{kind}.{ITEM_ID}"


def _full(kind: str, **changes: Any) -> dict[str, Any]:
    proposal = copy.deepcopy(ROWS[f"{kind}/full"]["proposal"])
    proposal.update(changes)
    return proposal


def _stored(kind: str, **changes: Any) -> dict[str, Any]:
    return {"id": ITEM_ID, **_full(kind, **changes)}


def _text(value: Any) -> str:
    """Canonical JSON text, in which ``1``, ``1.0`` and ``true`` differ."""

    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def _accepts(kind: str, proposal: Any) -> bool:
    valid, errors, _ = resources.validate_resource(kind, _target(kind), proposal)
    assert valid == (not errors), kind
    return valid


def _findings(
    kind: str,
    proposal: Any,
    baseline: dict[str, Any] | None = None,
    *,
    restoring: bool = False,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    return resources.storage_helper_stricter_findings(
        kind, proposal, baseline, restoring=restoring
    )


def _rule_ids(errors: list[str]) -> tuple[str, ...]:
    found = set()
    for error in errors:
        match = _RULE_IN_ERROR.search(error)
        assert match is not None, "an error names no stricter rule"
        found.add(match.group(1))
    return tuple(sorted(found))


def _refusal(
    kind: str,
    rule_id: str,
    fields: tuple[str, ...],
    proposal: dict[str, Any] | None = None,
) -> str:
    effect, accepts = REFUSAL_TEXT[rule_id]
    if rule_id == DATETIME:
        assert proposal is not None, "the accepted form depends on the flags"
        accepts = DATETIME_ACCEPTS[(proposal["has_date"], proposal["has_time"])]
    return (
        f"{kind} {', '.join(fields)} is outside Engineering's rule {rule_id} "
        f"for new values: {effect}; accepted: {accepts}"
    )


def _kept(
    rule_id: str, fields: tuple[str, ...], *, restoring: bool = False
) -> dict[str, Any]:
    return {
        "fields": list(fields),
        "rule": rule_id,
        "note": (
            "restored as previously stored; outside Engineering's rule for "
            "new values"
            if restoring
            else "kept as stored; outside Engineering's rule for new values"
        ),
    }


def _warning(
    kind: str,
    rule_id: str,
    fields: tuple[str, ...] | None = None,
    *,
    text: str | None = None,
) -> dict[str, Any]:
    fields = WARNING_FIELDS[rule_id] if fields is None else fields
    if text is None:
        template = WARNING_TEXT[rule_id]
        assert template is not None, "this warning's text depends on the value"
        text = template.format(helper_type=kind, field=fields[0])
    return {"fields": list(fields), "rule": rule_id, "warning": text}


def _years_warning(years: int) -> str:
    return (
        f"timer duration is about {years} years: once started, the timer runs "
        "that long before it finishes."
    )


def _spelling_warning(form: str, reading: str, *, zone: bool = False) -> str:
    converts = " and converts it to its own time zone" if zone else ""
    return (
        f"input_datetime initial is not in the stored form {form}: Home "
        f"Assistant reads it as {reading}{converts}."
    )


# The warning texts in PLAN_WARNED that depend on the value.
VALUE_WARNINGS = {
    ("timer", "set/duration/33"): _years_warning(11),
    ("input_datetime", "set/initial/35"): _spelling_warning(
        "YYYY-MM-DD HH:MM:SS", "2026-01-02 03:04:05"
    ),
    ("input_datetime", "set/initial/12"): EMPTY_DATETIME_WARNING,
    ("input_datetime", "cross/1"): EMPTY_DATETIME_WARNING,
    ("input_datetime", "cross/8"): EMPTY_DATETIME_WARNING,
    ("input_datetime", "cross/15"): EMPTY_DATETIME_WARNING,
}


class TruthTableTests(unittest.TestCase):
    """The committed table is whole, classed and tied to the pinned Core."""

    def test_table_holds_the_expected_rows_per_type_and_class(self) -> None:
        self.assertEqual(
            "hamcp346-storage-helper-update-truth-table-v1", TABLE["schema"]
        )
        self.assertEqual(len(TABLE["rows"]), len(ROWS))
        self.assertEqual(
            set(NEW_TYPES) | set(EXISTING_TYPES),
            {row["type"] for row in TABLE["rows"]},
        )
        counts: dict[str, dict[str, int]] = {}
        for row in TABLE["rows"]:
            self.assertEqual(row["type"], row["id"].split("/", 1)[0])
            by_class = counts.setdefault(row["type"], {"A": 0, "B": 0, "C": 0})
            by_class[row["class"]] += 1
        self.assertEqual(CLASS_COUNTS, counts)

    def test_each_class_carries_the_answer_that_defines_it(self) -> None:
        wrong: list[str] = []
        for row in TABLE["rows"]:
            exact = {"id": ITEM_ID, **row["proposal"]}
            if row["class"] == "A":
                ok = "error" in row and "stored" not in row
            elif row["class"] == "B":
                ok = (
                    "error" not in row
                    and row["stored"]["id"] == ITEM_ID
                    and _text(row["stored"]) != _text(exact)
                )
            else:
                ok = "error" not in row and "stored" not in row
            if not ok:
                wrong.append(row["id"])
        self.assertEqual([], wrong)

    def test_provenance_matches_the_pinned_core_source_record(self) -> None:
        provenance = TABLE["provenance"]
        pinned = json.loads(CORE_SOURCES_PATH.read_text(encoding="utf-8"))
        self.assertEqual(pinned["version"], provenance["core_version"])
        self.assertEqual(pinned["commit"], provenance["core_commit"])
        self.assertEqual(
            pinned["archive_sha256"], provenance["core_archive_sha256"]
        )
        parsed = provenance["source_files_parsed"]
        self.assertEqual(
            [],
            [
                path
                for path, digest in parsed.items()
                if path in pinned["hashes"] and pinned["hashes"][path] != digest
            ],
        )
        # Covered by the archive hash only; the HAMCP-315 record omits them.
        self.assertEqual(
            {"homeassistant/exceptions.py", "homeassistant/util/yaml/objects.py"},
            {path for path in parsed if path not in pinned["hashes"]},
        )
        self.assertTrue(provenance["update_schema_is_storage_fields"])
        self.assertTrue(provenance["update_replaces_whole_item"])

    def test_generator_and_readme_state_the_same_pins(self) -> None:
        provenance = TABLE["provenance"]
        generator = GENERATOR_PATH.read_text(encoding="utf-8")
        readme = " ".join(
            (EVIDENCE / "README.md").read_text(encoding="utf-8").split()
        )
        for pin in (
            provenance["core_commit"],
            provenance["core_archive_sha256"],
            provenance["probatio_wheel_sha256"],
        ):
            self.assertIn(pin, generator)
            self.assertIn(pin, readme)

    @unittest.skipUnless(
        CORE_ARCHIVE.is_file() and PROBATIO_WHEEL.is_file(),
        "the pinned Core archive and probatio wheel are not under "
        ".artifacts/hamcp346/",
    )
    def test_table_regenerates_from_the_pinned_core_archive(self) -> None:
        scratch = SCRATCH / "tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            output = Path(directory) / "table.json"
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [
                    sys.executable,
                    "-I",
                    str(GENERATOR_PATH),
                    "--archive",
                    str(CORE_ARCHIVE),
                    "--probatio-wheel",
                    str(PROBATIO_WHEEL),
                    "--output",
                    str(output),
                ],
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
                env={**os.environ, "TMPDIR": directory},
            )
            self.assertEqual(0, completed.returncode, completed.stderr[-2000:])
            regenerated = json.loads(output.read_text(encoding="utf-8"))
        committed = copy.deepcopy(TABLE)
        # The interpreter that ran the generator is recorded, not compared.
        committed.pop("generated_with")
        regenerated.pop("generated_with")
        self.assertEqual(_text(committed), _text(regenerated))


class CoreMirrorTests(unittest.TestCase):
    """``validate_resource`` accepts exactly what Core stores unchanged."""

    def _wrong(self, wanted_class: str, *, accepted: bool) -> list[str]:
        return [
            row["id"]
            for kind in NEW_TYPES
            for row in _rows(kind)
            if row["class"] == wanted_class
            and _accepts(kind, row["proposal"]) is not accepted
        ]

    def test_every_proposal_core_refuses_is_refused(self) -> None:
        self.assertEqual([], self._wrong("A", accepted=False))

    def test_every_proposal_core_would_store_differently_is_refused(self) -> None:
        self.assertEqual([], self._wrong("B", accepted=False))

    def test_every_proposal_core_stores_exactly_is_accepted(self) -> None:
        self.assertEqual([], self._wrong("C", accepted=True))

    def test_new_types_are_the_closed_update_only_set(self) -> None:
        self.assertEqual(frozenset(NEW_TYPES), resources.UPDATE_ONLY_HELPER_TYPES)
        self.assertEqual(
            frozenset(NEW_TYPES) | frozenset(EXISTING_TYPES),
            resources.SUPPORTED_HELPER_TYPES,
        )
        self.assertLessEqual(
            resources.SUPPORTED_HELPER_TYPES, resources.SUPPORTED_RESOURCE_TYPES
        )

    def test_required_fields_are_exactly_the_ones_core_would_fill(self) -> None:
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                defaults = resources.storage_helper_core_defaults(kind)
                filled = {}
                for field in ROWS[f"{kind}/full"]["proposal"]:
                    row = ROWS.get(f"{kind}/omit/{field}")
                    if row is not None and row["class"] == "B":
                        filled[field] = row["stored"][field]
                self.assertEqual(_text(filled), _text(defaults))
                for field in defaults:
                    _, errors, _ = resources.validate_resource(
                        kind, _target(kind), ROWS[f"{kind}/omit/{field}"]["proposal"]
                    )
                    self.assertEqual(
                        [
                            f"{kind} {field} is required; Home Assistant "
                            "would otherwise store its default"
                        ],
                        errors,
                    )

    def test_core_defaults_are_returned_as_a_copy(self) -> None:
        resources.storage_helper_core_defaults("timer")["duration"] = "9:00:00"
        self.assertEqual(
            {"duration": "0:00:00", "restore": False},
            resources.storage_helper_core_defaults("timer"),
        )

    def test_clearing_initial_is_an_accepted_edit(self) -> None:
        for kind in ("input_select", "input_text", "input_boolean"):
            with self.subTest(kind=kind):
                row = ROWS[f"{kind}/omit/initial"]
                self.assertEqual("C", row["class"])
                self.assertNotIn("initial", row["proposal"])
                self.assertTrue(_accepts(kind, row["proposal"]))
                diff = resources.structured_resource_diff(
                    kind, _stored(kind), row["proposal"]
                )
                self.assertEqual(
                    [("initial", "removed")],
                    [
                        (item["field"], item["change_type"])
                        for item in diff["changed_fields"]
                    ],
                )

    def test_command_envelope_keys_are_refused_as_fields(self) -> None:
        for kind in NEW_TYPES:
            for key, value in (
                ("id", ITEM_ID),
                ("type", f"{kind}/delete"),
                (f"{kind}_id", "synthetic_other"),
            ):
                with self.subTest(kind=kind, key=key):
                    _, errors, _ = resources.validate_resource(
                        kind, _target(kind), _full(kind, **{key: value})
                    )
                    self.assertEqual(
                        [f"{kind} config contains unsupported fields: {key}"],
                        errors,
                    )

    def test_target_must_be_this_type_and_well_formed(self) -> None:
        for kind in NEW_TYPES:
            other = "timer" if kind != "timer" else "counter"
            for target in (
                f"{other}.{ITEM_ID}",
                f"{kind}.Synthetic_Item",
                f"{kind}.",
                ITEM_ID,
                f"{kind}.{ITEM_ID}.extra",
            ):
                with self.subTest(kind=kind, target=target):
                    valid, errors, _ = resources.validate_resource(
                        kind, target, _full(kind)
                    )
                    self.assertFalse(valid)
                    self.assertTrue(errors)

    def test_non_object_and_non_string_key_proposals_are_refused(self) -> None:
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                for proposal in (None, [], "synthetic", 1):
                    self.assertEqual(
                        (False, ["proposed_config must be an object"], []),
                        resources.validate_resource(kind, _target(kind), proposal),
                    )
                valid, errors, _ = resources.validate_resource(
                    kind, _target(kind), {**_full(kind), 1: "synthetic"}
                )
                self.assertFalse(valid)
                self.assertIn("configuration keys must be strings", errors)

    def test_a_known_sensitive_value_still_refuses_the_proposal(self) -> None:
        proposal = _full("input_text", initial=SYNTHETIC_SECRET_TEXT)
        self.assertTrue(_accepts("input_text", proposal))
        valid, errors, _ = resources.validate_resource(
            "input_text",
            _target("input_text"),
            proposal,
            (SYNTHETIC_SECRET_TEXT,),
        )
        self.assertFalse(valid)
        self.assertTrue(errors)
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, _text(errors))

    def test_a_timer_duration_too_long_to_read_as_a_number_is_refused(self) -> None:
        # int() raises on more digits than this limit, so the hours are
        # refused by their length before they are read as a number.
        digits = sys.get_int_max_str_digits() + 1
        for hours in ("1" + "0" * 11, "9" * digits):
            with self.subTest(digits=len(hours)):
                proposal = _full("timer", duration=f"{hours}:00:00")
                self.assertFalse(_accepts("timer", proposal))

    def test_a_supported_type_without_a_validator_fails_closed(self) -> None:
        refusal = "resource_type is not supported for governed configuration writes"
        with mock.patch.object(resources, "UPDATE_ONLY_HELPER_TYPES", frozenset()):
            self.assertEqual(
                (False, [refusal], []),
                resources.validate_resource("timer", _target("timer"), _full("timer")),
            )
        with mock.patch.dict(
            resources._STORAGE_HELPER_FIELDS, {"synthetic_type": frozenset({"name"})}
        ), mock.patch.dict(
            resources._STORAGE_HELPER_CORE_DEFAULTS, {"synthetic_type": {}}
        ):
            self.assertEqual(
                [refusal],
                resources._validate_update_only_helper(
                    "synthetic_type", {"name": "Synthetic"}
                ),
            )
        self.assertEqual(
            (False, [refusal], []),
            resources.validate_resource("schedule", "schedule.synthetic_item", {}),
        )

    def test_creation_is_refused_for_every_update_only_type(self) -> None:
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.assertEqual(
                    [f"{kind} is update-only; governed creation is not supported"],
                    resources.validate_resource_create_identity(
                        kind, _target(kind), _full(kind)
                    ),
                )
        self.assertEqual(
            [],
            resources.validate_resource_create_identity(
                "input_boolean",
                "input_boolean.synthetic_boolean",
                _full("input_boolean"),
            ),
        )


class ExistingTypeTests(unittest.TestCase):
    """input_boolean and input_number keep their behaviour, plus J-6."""

    def _differences(
        self, kind: str, rows: list[dict[str, Any]]
    ) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {
            "accepted_a": set(),
            "accepted_b": set(),
            "refused_c": set(),
            "type_error": set(),
        }
        for row in rows:
            try:
                accepted = _accepts(kind, row["proposal"])
            except TypeError:
                found["type_error"].add(_label(row))
                continue
            if accepted and row["class"] != "C":
                found[f"accepted_{row['class'].lower()}"].add(_label(row))
            elif not accepted and row["class"] == "C":
                found["refused_c"].add(_label(row))
        return found

    def test_input_boolean_differs_from_core_only_by_its_older_rules(self) -> None:
        self.assertEqual(
            {
                "accepted_a": set(),
                "accepted_b": set(),
                "refused_c": INPUT_BOOLEAN_REFUSED_C,
                "type_error": set(),
            },
            self._differences("input_boolean", _rows("input_boolean")),
        )

    def test_input_number_without_device_class_is_unchanged(self) -> None:
        rows = [
            row
            for row in _rows("input_number")
            if "device_class" not in row["proposal"]
        ]
        self.assertEqual(
            {
                "accepted_a": INPUT_NUMBER_ACCEPTED_A,
                "accepted_b": INPUT_NUMBER_ACCEPTED_B,
                "refused_c": INPUT_NUMBER_REFUSED_C,
                "type_error": INPUT_NUMBER_TYPE_ERROR,
            },
            self._differences("input_number", rows),
        )

    def test_b1a_a_malformed_mode_and_a_tiny_step_are_refused(self) -> None:
        base = _full("input_number")
        mode_refusal = "input_number mode must be box or slider"
        cases = (
            (dict(base, mode=[]), [mode_refusal]),
            (dict(base, mode=["slider"]), [mode_refusal]),
            (dict(base, mode={}), [mode_refusal]),
            (dict(base, mode={"slider": 1}), [mode_refusal]),
            (dict(base, mode=1), [mode_refusal]),
            (dict(base, mode="SLIDER"), [mode_refusal]),
            (dict(base, mode="box"), []),
            (dict(base, mode="slider"), []),
            (
                dict(base, step=1e-10),
                ["input_number step must be at least 0.000000001"],
            ),
            (
                dict(base, step=9.99e-10),
                ["input_number step must be at least 0.000000001"],
            ),
            (dict(base, step=1e-9), []),
            (dict(base, step=0), ["input_number step must be greater than zero"]),
            (
                dict(base, step=-1e-10),
                ["input_number step must be greater than zero"],
            ),
        )
        for proposal, expected in cases:
            with self.subTest(mode=proposal["mode"], step=proposal.get("step")):
                _, errors, _ = resources.validate_resource(
                    "input_number", _target("input_number"), proposal
                )
                self.assertEqual(expected, errors)

    def test_input_number_device_class_rows_match_core_exactly(self) -> None:
        rows = [
            row for row in _rows("input_number") if "device_class" in row["proposal"]
        ]
        self.assertEqual(
            {"A": 145, "B": 8, "C": 103},
            {
                wanted: sum(1 for row in rows if row["class"] == wanted)
                for wanted in "ABC"
            },
        )
        self.assertEqual(
            {
                "accepted_a": set(),
                "accepted_b": set(),
                "refused_c": set(),
                "type_error": set(),
            },
            self._differences("input_number", rows),
        )

    def test_number_device_classes_and_units_equal_core(self) -> None:
        expected = {
            device_class: None if units is None else frozenset(units)
            for device_class, units in TABLE["number_device_class_units"].items()
        }
        self.assertEqual(expected, resources._NUMBER_DEVICE_CLASS_UNITS)
        self.assertEqual(58, len(expected))

    def test_device_class_refusals_say_what_is_accepted(self) -> None:
        class_refusal = (
            "input_number device_class must be a number device class Home "
            "Assistant supports, in lower case"
        )
        unit_refusal = (
            "input_number unit_of_measurement must be a unit Home Assistant "
            "accepts for this device_class"
        )
        base = _full("input_number")
        device_class = "apparent_power"
        self.assertEqual(
            ["VA", "kVA", "mVA"],
            sorted(TABLE["number_device_class_units"][device_class]),
        )
        cases = (
            (dict(base, device_class=device_class, unit_of_measurement="VA"), []),
            (
                dict(base, device_class=device_class.upper(), unit_of_measurement="VA"),
                [class_refusal],
            ),
            (
                dict(base, device_class="synthetic_class", unit_of_measurement="VA"),
                [class_refusal],
            ),
            (dict(base, device_class=device_class), [unit_refusal]),
            (dict(base, device_class=None), [class_refusal]),
        )
        for proposal, expected in cases:
            with self.subTest(expected=expected):
                _, errors, _ = resources.validate_resource(
                    "input_number", _target("input_number"), proposal
                )
                self.assertEqual(expected, errors)


class StricterRuleTests(unittest.TestCase):
    """Engineering refuses a new value only where it breaks the helper (R1).

    A value that only costs usability is accepted with a plan warning.
    Neither a refusal nor a warning applies to a value carried from the
    stored item.
    """

    def _assert_class_c_outcomes(self, kind: str) -> tuple[dict, dict]:
        refused: dict[str, tuple[str, ...]] = {}
        warned: dict[str, tuple[Any, ...]] = {}
        for row in _rows(kind):
            if row["class"] != "C":
                continue
            errors, kept, plan_warnings = _findings(kind, row["proposal"])
            with self.subTest(row=row["id"]):
                self.assertEqual([], kept)
                if errors:
                    # A refused plan shows no warnings.
                    self.assertEqual([], plan_warnings)
            if errors:
                refused[_label(row)] = _rule_ids(errors)
            if plan_warnings:
                warned[_label(row)] = tuple(
                    (item["rule"], tuple(item["fields"])) for item in plan_warnings
                )
        return refused, warned

    def test_the_rule_tables_are_closed_and_each_entry_is_described(self) -> None:
        rules = resources.STORAGE_HELPER_STRICTER_RULES
        plan_warnings = resources.STORAGE_HELPER_PLAN_WARNINGS
        self.assertEqual(list(RULE_FIELDS), list(rules))
        self.assertEqual(list(WARNING_FIELDS), list(plan_warnings))
        self.assertEqual(set(), set(rules) & set(plan_warnings))
        self.assertEqual({RANGE, EXACT}, resources._PER_FIELD_RULES)
        self.assertEqual(set(NEW_TYPES), set(resources.UPDATE_ONLY_HELPER_TYPES))
        for rule_id, rule in rules.items():
            with self.subTest(rule=rule_id):
                self.assertEqual({"accepts", "effect", "fields", "types"}, set(rule))
                self.assertEqual(RULE_FIELDS[rule_id], rule["fields"])
                self.assertEqual(RULE_TYPES[rule_id], rule["types"])
                self.assertEqual(
                    REFUSAL_TEXT[rule_id], (rule["effect"], rule["accepts"])
                )
                for kind in rule["types"]:
                    self.assertLessEqual(
                        set(rule["fields"]), set(ROWS[f"{kind}/full"]["proposal"])
                    )
        for rule_id, rule in plan_warnings.items():
            with self.subTest(warning=rule_id):
                self.assertEqual({"fields", "types", "warning"}, set(rule))
                self.assertEqual(WARNING_FIELDS[rule_id], rule["fields"])
                self.assertEqual(WARNING_TYPES[rule_id], rule["types"])
                self.assertEqual(WARNING_TEXT[rule_id], rule["warning"])
                for kind in rule["types"]:
                    self.assertLessEqual(
                        set(rule["fields"]), set(ROWS[f"{kind}/full"]["proposal"])
                    )
        self.assertEqual(
            set(DATETIME_ACCEPTS), set(resources._INPUT_DATETIME_INITIAL_FORMS)
        )
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.assertEqual(([], [], []), _findings(kind, _full(kind)))

    def test_exactly_the_reviewed_core_exact_rows_are_refused(self) -> None:
        self.assertEqual(
            62, sum(len(reviewed) for reviewed in STRICTER_REFUSED.values())
        )
        for kind in NEW_TYPES:
            refused, _ = self._assert_class_c_outcomes(kind)
            with self.subTest(kind=kind):
                self.assertEqual(STRICTER_REFUSED[kind], refused)

    def test_exactly_the_reviewed_core_exact_rows_are_warned_about(self) -> None:
        self.assertEqual(60, sum(len(reviewed) for reviewed in PLAN_WARNED.values()))
        for kind in NEW_TYPES:
            _, warned = self._assert_class_c_outcomes(kind)
            with self.subTest(kind=kind):
                self.assertEqual(PLAN_WARNED[kind], warned)

    def test_core_errors_come_first_and_are_never_waived(self) -> None:
        wrong: list[str] = []
        for kind in NEW_TYPES:
            for row in _rows(kind):
                if row["class"] == "C":
                    continue
                stored = {"id": ITEM_ID, **row["proposal"]}
                for restoring in (False, True):
                    errors, kept, plan_warnings = _findings(
                        kind, row["proposal"], stored, restoring=restoring
                    )
                    if (
                        not errors
                        or kept
                        or plan_warnings
                        or any(_RULE_IN_ERROR.search(error) for error in errors)
                    ):
                        wrong.append(row["id"])
        self.assertEqual([], wrong)

    def test_each_refusal_names_the_rule_its_effect_and_what_is_accepted(
        self,
    ) -> None:
        for kind in NEW_TYPES:
            for label, rule_ids in STRICTER_REFUSED[kind].items():
                proposal = ROWS[f"{kind}/{label}"]["proposal"]
                errors, _, _ = _findings(kind, proposal)
                expected = []
                for rule_id in resources.STORAGE_HELPER_STRICTER_RULES:
                    if rule_id not in rule_ids:
                        continue
                    if rule_id != RANGE:
                        expected.append(
                            _refusal(kind, rule_id, RULE_FIELDS[rule_id], proposal)
                        )
                        continue
                    expected.extend(
                        _refusal(kind, RANGE, (field,))
                        for field in RULE_FIELDS[RANGE]
                        if not -(2**63) <= (proposal[field] or 0) <= 2**64 - 1
                    )
                with self.subTest(row=f"{kind}/{label}"):
                    # Built from the type, field names, rule and, for
                    # input_datetime, the two flags, so no proposed or stored
                    # value is quoted.
                    self.assertEqual(expected, errors)

    def test_each_warning_names_its_fields_and_what_follows(self) -> None:
        for kind in NEW_TYPES:
            for label, items in PLAN_WARNED[kind].items():
                proposal = ROWS[f"{kind}/{label}"]["proposal"]
                expected = [
                    _warning(
                        kind, rule_id, fields, text=VALUE_WARNINGS.get((kind, label))
                    )
                    for rule_id, fields in items
                ]
                with self.subTest(row=f"{kind}/{label}"):
                    self.assertEqual(([], [], expected), _findings(kind, proposal))
        self.assertLessEqual(
            set(VALUE_WARNINGS),
            {(kind, label) for kind in NEW_TYPES for label in PLAN_WARNED[kind]},
        )

    def test_every_refused_row_is_kept_when_it_is_what_is_stored(self) -> None:
        for kind in NEW_TYPES:
            for label, rule_ids in STRICTER_REFUSED[kind].items():
                proposal = ROWS[f"{kind}/{label}"]["proposal"]
                stored = {"id": ITEM_ID, **copy.deepcopy(proposal)}
                for restoring in (False, True):
                    errors, kept, plan_warnings = _findings(
                        kind, proposal, stored, restoring=restoring
                    )
                    with self.subTest(row=f"{kind}/{label}", restoring=restoring):
                        self.assertEqual([], errors)
                        self.assertEqual([], plan_warnings)
                        self.assertEqual(
                            rule_ids, tuple(sorted({item["rule"] for item in kept}))
                        )
                        for item in kept:
                            self.assertEqual(
                                _kept(
                                    item["rule"],
                                    tuple(item["fields"]),
                                    restoring=restoring,
                                ),
                                item,
                            )
                            self.assertLessEqual(
                                set(item["fields"]), set(RULE_FIELDS[item["rule"]])
                            )

    def test_every_warned_row_is_silent_when_it_is_what_is_stored(self) -> None:
        for kind in NEW_TYPES:
            for label in PLAN_WARNED[kind]:
                proposal = ROWS[f"{kind}/{label}"]["proposal"]
                stored = {"id": ITEM_ID, **copy.deepcopy(proposal)}
                for restoring in (False, True):
                    with self.subTest(row=f"{kind}/{label}", restoring=restoring):
                        self.assertEqual(
                            ([], [], []),
                            _findings(kind, proposal, stored, restoring=restoring),
                        )

    def test_a_rename_keeps_every_stored_out_of_rule_value(self) -> None:
        cases = (
            ("timer", {"duration": "60000000:00:00"}, DURATION, ("duration",)),
            (
                "input_select",
                {"options": ["a" * 256, "alpha"], "initial": "alpha"},
                OPTION_LEN,
                ("options",),
            ),
            ("input_text", {"pattern": "("}, PATTERN, ("pattern",)),
            ("input_text", {"pattern": "a" * 256}, PATTERN_LEN, ("pattern",)),
            (
                "input_datetime",
                {"initial": "synthetic"},
                DATETIME,
                RULE_FIELDS[DATETIME],
            ),
            ("counter", {"step": 0}, STEP, ("step",)),
            (
                "counter",
                {"minimum": 6, "maximum": 5, "initial": 5},
                ORDER,
                RULE_FIELDS[ORDER],
            ),
            ("counter", {"initial": 2**64, "maximum": None}, RANGE, ("initial",)),
        )
        for kind, stored_values, rule_id, fields in cases:
            stored = _stored(kind, **stored_values)
            proposal = _full(kind, **stored_values, name="Synthetic renamed")
            with self.subTest(kind=kind, rule=rule_id):
                self.assertTrue(_accepts(kind, proposal))
                errors, _, _ = _findings(kind, proposal)
                self.assertEqual((rule_id,), _rule_ids(errors))
                self.assertEqual(
                    ([], [_kept(rule_id, fields)], []),
                    _findings(kind, proposal, stored),
                )

    def test_a_rename_gives_no_warning_for_a_stored_value(self) -> None:
        cases = (
            ("input_select", {"options": ["", "alpha"], "initial": "alpha"}, OPTION),
            ("input_button", {"icon": "mdi:" + "a" * 252}, ICON_LEN),
            ("counter", {"initial": 20}, BOUNDS),
            ("counter", {"maximum": 2**53}, EXACT),
            ("timer", {"duration": "100000:00:00"}, YEARS),
            ("input_datetime", {"initial": "2026-01-02T03:04:05"}, SPELLING),
        )
        for kind, stored_values, rule_id in cases:
            stored = _stored(kind, **stored_values)
            proposal = _full(kind, **stored_values, name="Synthetic renamed")
            with self.subTest(kind=kind, rule=rule_id):
                self.assertTrue(_accepts(kind, proposal))
                errors, kept, plan_warnings = _findings(kind, proposal)
                self.assertEqual(([], []), (errors, kept))
                self.assertEqual([rule_id], [item["rule"] for item in plan_warnings])
                self.assertEqual(([], [], []), _findings(kind, proposal, stored))

    def test_a_new_value_is_judged_despite_a_stored_one(self) -> None:
        unbounded = {"maximum": None}
        refused = (
            ("timer", {}, "duration", "60000000:00:00", "60000001:00:00", DURATION),
            ("input_text", {}, "pattern", "(", "((", PATTERN),
            ("input_text", {}, "pattern", "a" * 256, "b" * 256, PATTERN_LEN),
            ("input_datetime", {}, "initial", "synthetic", "synthetic two", DATETIME),
            ("counter", unbounded, "initial", 2**64, 2**64 + 1, RANGE),
        )
        for kind, common, field, stored_value, proposed_value, rule_id in refused:
            stored = _stored(kind, **common, **{field: stored_value})
            proposal = _full(kind, **common, **{field: proposed_value})
            fields = (field,) if rule_id == RANGE else RULE_FIELDS[rule_id]
            with self.subTest(kind=kind, rule=rule_id):
                self.assertEqual(
                    ([_refusal(kind, rule_id, fields, proposal)], [], []),
                    _findings(kind, proposal, stored),
                )
        warned = (
            ("timer", "name", " ", "  ", BLANK),
            ("input_button", "name", "a" * 256, "b" * 256, NAME_LEN),
            ("counter", "initial", 20, 21, BOUNDS),
        )
        for kind, field, stored_value, proposed_value, rule_id in warned:
            stored = _stored(kind, **{field: stored_value})
            proposal = _full(kind, **{field: proposed_value})
            with self.subTest(kind=kind, rule=rule_id):
                self.assertEqual(
                    ([], [], [_warning(kind, rule_id)]),
                    _findings(kind, proposal, stored),
                )

    def test_a_stored_value_inside_the_rules_waives_nothing(self) -> None:
        for kind in NEW_TYPES:
            for label in (*STRICTER_REFUSED[kind], *PLAN_WARNED[kind]):
                proposal = ROWS[f"{kind}/{label}"]["proposal"]
                with self.subTest(row=f"{kind}/{label}"):
                    self.assertEqual(
                        _findings(kind, proposal),
                        _findings(kind, proposal, _stored(kind)),
                    )

    def test_a_stored_long_option_is_kept_option_by_option(self) -> None:
        long_a = "a" * 256
        long_b = "b" * 256
        stored = _stored("input_select", options=[long_a, "alpha"], initial="alpha")
        kept = [_kept(OPTION_LEN, ("options",))]
        refusal = [_refusal("input_select", OPTION_LEN, ("options",))]
        cases = (
            ([long_a, "alpha", "beta"], ([], kept, [])),
            # An option at the bound is new but not over it.
            ([long_a, "c" * 255, "alpha"], ([], kept, [])),
            (["alpha", long_a], ([], kept, [])),
            (["alpha", "beta"], ([], [], [])),
            ([long_a, long_b, "alpha"], (refusal, [], [])),
            ([long_b, "alpha"], (refusal, [], [])),
            (
                [long_a, "", "alpha"],
                ([], kept, [_warning("input_select", OPTION)]),
            ),
        )
        for options, expected in cases:
            with self.subTest(options=[len(option) for option in options]):
                proposal = _full("input_select", options=options, initial="alpha")
                self.assertTrue(_accepts("input_select", proposal))
                self.assertEqual(
                    expected, _findings("input_select", proposal, stored)
                )

    def test_only_a_stored_empty_option_silences_the_empty_option_warning(
        self,
    ) -> None:
        proposal = _full("input_select", options=["", "alpha"], initial="alpha")
        self.assertTrue(_accepts("input_select", proposal))
        warning = ([], [], [_warning("input_select", OPTION)])
        for stored_options, expected in (
            (["alpha"], warning),
            (["alpha", " "], warning),
            ("", warning),
            (None, warning),
            (["", "beta"], ([], [], [])),
            (["beta", ""], ([], [], [])),
        ):
            with self.subTest(stored_options=stored_options):
                self.assertEqual(
                    expected,
                    _findings(
                        "input_select",
                        proposal,
                        {"id": ITEM_ID, "name": "Synthetic", "options": stored_options},
                    ),
                )

    def test_the_64_bit_range_is_judged_field_by_field(self) -> None:
        lowest = -(2**63)
        highest = 2**64 - 1
        self.assertEqual(
            (
                [],
                [],
                [
                    _warning("counter", EXACT, ("maximum",)),
                    _warning("counter", EXACT, ("minimum",)),
                ],
            ),
            _findings("counter", _full("counter", minimum=lowest, maximum=highest)),
        )
        self.assertEqual(
            ([], [], [_warning("counter", EXACT, ("step",))]),
            _findings("counter", _full("counter", step=highest)),
        )
        for field, changes in (
            ("maximum", {"maximum": highest + 1}),
            ("minimum", {"minimum": lowest - 1}),
            ("initial", {"initial": highest + 1, "maximum": None}),
            ("step", {"step": highest + 1}),
        ):
            with self.subTest(field=field):
                proposal = _full("counter", **changes)
                self.assertTrue(_accepts("counter", proposal))
                self.assertEqual(
                    ([_refusal("counter", RANGE, (field,))], [], []),
                    _findings("counter", proposal),
                )
        stored = _stored("counter", maximum=highest + 1)
        self.assertEqual(
            ([], [_kept(RANGE, ("maximum",))], []),
            _findings("counter", _full("counter", maximum=highest + 1, step=2), stored),
        )
        self.assertEqual(
            (
                [_refusal("counter", RANGE, ("step",))],
                [_kept(RANGE, ("maximum",))],
                [],
            ),
            _findings(
                "counter",
                _full("counter", maximum=highest + 1, step=highest + 1),
                stored,
            ),
        )
        self.assertEqual(
            (
                [
                    _refusal("counter", RANGE, ("initial",)),
                    _refusal("counter", RANGE, ("maximum",)),
                ],
                [],
                [],
            ),
            _findings(
                "counter", _full("counter", initial=highest + 1, maximum=highest + 1)
            ),
        )

    def test_the_browser_exact_warning_starts_beyond_2_to_the_53(self) -> None:
        exact = 2**53 - 1
        for value in (exact, -exact):
            with self.subTest(value=value):
                self.assertEqual(
                    ([], [], []),
                    _findings(
                        "counter",
                        _full(
                            "counter",
                            initial=value,
                            minimum=min(value, 0),
                            maximum=max(value, 0),
                        ),
                    ),
                )
        self.assertEqual(
            (
                [],
                [],
                [
                    _warning("counter", EXACT, ("initial",)),
                    _warning("counter", EXACT, ("maximum",)),
                ],
            ),
            _findings(
                "counter", _full("counter", initial=exact + 1, maximum=exact + 1)
            ),
        )
        self.assertEqual(
            (
                [],
                [],
                [
                    _warning("counter", EXACT, ("initial",)),
                    _warning("counter", EXACT, ("minimum",)),
                ],
            ),
            _findings(
                "counter", _full("counter", initial=-exact - 1, minimum=-exact - 1)
            ),
        )

    def test_a_cross_field_rule_is_waived_only_when_all_its_fields_carry(self) -> None:
        stored = _stored("counter", initial=20)
        warning = ([], [], [_warning("counter", BOUNDS)])
        self.assertEqual(
            ([], [], []),
            _findings("counter", _full("counter", initial=20, step=2), stored),
        )
        for change in ({"maximum": 15}, {"minimum": 1}, {"initial": 30}):
            with self.subTest(change=change):
                self.assertEqual(
                    warning,
                    _findings(
                        "counter", _full("counter", **{"initial": 20, **change}), stored
                    ),
                )
        # Design section 8: moving a bound past an unchanged initial.
        self.assertEqual(
            warning,
            _findings("counter", _full("counter", minimum=5), _stored("counter")),
        )
        self.assertEqual(
            ([], [], []),
            _findings("counter", _full("counter", maximum=25, initial=20), stored),
        )
        stored_datetime = _stored("input_datetime", initial="2026-01-02")
        self.assertEqual(
            ([], [_kept(DATETIME, RULE_FIELDS[DATETIME])], []),
            _findings(
                "input_datetime",
                _full("input_datetime", initial="2026-01-02"),
                stored_datetime,
            ),
        )
        self.assertEqual(
            ([], [], []),
            _findings(
                "input_datetime",
                _full("input_datetime", initial="2026-01-02", has_time=False),
                stored_datetime,
            ),
        )
        time_only = _full("input_datetime", initial="2026-01-02", has_date=False)
        self.assertEqual(
            (
                [
                    _refusal(
                        "input_datetime", DATETIME, RULE_FIELDS[DATETIME], time_only
                    )
                ],
                [],
                [],
            ),
            _findings("input_datetime", time_only, stored_datetime),
        )

    def test_carry_over_compares_json_values_exactly(self) -> None:
        proposal = _full("counter", step=0)
        self.assertEqual(
            ([], [_kept(STEP, ("step",))], []),
            _findings("counter", proposal, _stored("counter", step=0)),
        )
        for stored_step in (False, 0.0, "0", None):
            with self.subTest(stored_step=stored_step):
                self.assertEqual(
                    ([_refusal("counter", STEP, ("step",))], [], []),
                    _findings(
                        "counter", proposal, _stored("counter", step=stored_step)
                    ),
                )

    def test_exact_comparison_covers_nested_json_values(self) -> None:
        same = resources._same_json_value
        nested = {"alpha": [1, {"beta": "s"}], "gamma": None}
        self.assertTrue(same(nested, copy.deepcopy(nested)))
        for other in (
            {"alpha": [1, {"beta": "s"}], "gamma": False},
            {"alpha": [1.0, {"beta": "s"}], "gamma": None},
            {"alpha": [1, {"beta": "s"}, 1], "gamma": None},
            {"alpha": [1, {"beta": "t"}], "gamma": None},
            {"alpha": [1, {"delta": "s"}], "gamma": None},
            {"alpha": [1, {"beta": "s"}]},
            {"alpha": [1, {"beta": "s"}], "gamma": None, "delta": None},
        ):
            with self.subTest(other=other):
                self.assertFalse(same(nested, other))
                self.assertFalse(same(other, nested))

    def test_a_default_core_fills_counts_as_carried(self) -> None:
        stored = {
            "id": ITEM_ID,
            "name": "Synthetic counter",
            "initial": -5,
            "minimum": 0,
        }
        filled = {
            "name": "Synthetic counter",
            "initial": -5,
            "minimum": 0,
            "maximum": None,
            "restore": True,
            "step": 1,
        }
        warning = ([], [], [_warning("counter", BOUNDS)])
        self.assertTrue(_accepts("counter", filled))
        self.assertEqual(warning, _findings("counter", filled))
        self.assertEqual(([], [], []), _findings("counter", filled, stored))
        # Not Core's default for the missing field, so it is a new value.
        self.assertEqual(
            warning, _findings("counter", dict(filled, maximum=10), stored)
        )
        # The stored item states a different value, so nothing is filled.
        self.assertEqual(
            warning, _findings("counter", filled, dict(stored, maximum=10))
        )
        # The same holds for a refusal: the filled has_time is carried.
        stored_datetime = {
            "id": ITEM_ID,
            "name": "Synthetic datetime",
            "has_date": True,
            "initial": "synthetic",
        }
        filled_datetime = {
            "name": "Synthetic datetime",
            "has_date": True,
            "has_time": False,
            "initial": "synthetic",
        }
        self.assertTrue(_accepts("input_datetime", filled_datetime))
        self.assertEqual(
            ([], [_kept(DATETIME, RULE_FIELDS[DATETIME])], []),
            _findings("input_datetime", filled_datetime, stored_datetime),
        )
        both = dict(filled_datetime, has_time=True)
        self.assertEqual(
            (
                [_refusal("input_datetime", DATETIME, RULE_FIELDS[DATETIME], both)],
                [],
                [],
            ),
            _findings("input_datetime", both, stored_datetime),
        )

    def test_a_pattern_over_the_length_bound_is_never_compiled(self) -> None:
        at_bound = "a" * 255
        too_long = [_refusal("input_text", PATTERN_LEN, ("pattern",))]
        with mock.patch.object(resources.re, "compile", wraps=re.compile) as compiler:
            for pattern in (at_bound + "a", "(" * 256):
                with self.subTest(pattern=pattern[:2]):
                    self.assertEqual(
                        (too_long, [], []),
                        _findings("input_text", _full("input_text", pattern=pattern)),
                    )
            compiler.assert_not_called()
            self.assertEqual(
                ([], [], []),
                _findings("input_text", _full("input_text", pattern=at_bound)),
            )
            compiler.assert_called_once_with(at_bound)

    def test_a_pattern_python_only_warns_about_is_accepted(self) -> None:
        pattern = "[[a]"
        re.purge()
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with self.assertRaises(FutureWarning):
                re.compile(pattern)
            self.assertEqual(
                ([], [], []),
                _findings("input_text", _full("input_text", pattern=pattern)),
            )
        for broken in ("(", "[", "(?P<n", "*"):
            with self.subTest(pattern=broken):
                self.assertEqual(
                    ([_refusal("input_text", PATTERN, ("pattern",))], [], []),
                    _findings("input_text", _full("input_text", pattern=broken)),
                )

    def test_input_datetime_initial_is_judged_by_how_core_reads_it(self) -> None:
        both = {"has_date": True, "has_time": True}
        date_only = {"has_date": True, "has_time": False}
        time_only = {"has_date": False, "has_time": True}
        stored_both = "YYYY-MM-DD HH:MM:SS"
        silent = (
            (both, "2026-01-02 03:04:05"),
            (date_only, "2026-01-02"),
            (time_only, "03:04:05"),
            (time_only, "23:59:59"),
            (date_only, "2028-02-29"),
        )
        # Spellings Core reads differently from what they show, with Core's
        # reading and whether Core converts it to its own time zone.
        warned = (
            (both, "2000-01-02T03:04:05", "2000-01-02 03:04:05", False),
            (both, "2000-1-2 3:4:5", "2000-01-02 03:04:05", False),
            (both, "2000-01-02 03:04", "2000-01-02 03:04:00", False),
            (both, "2000-01-02 03:04:05.5", "2000-01-02 03:04:05.500000", False),
            (both, "2000-01-02 03:04:05.500000", "2000-01-02 03:04:05.500000", False),
            (both, "2000-01-02 03:04:05+01:00", "2000-01-02 03:04:05+01:00", True),
            (both, "2000-01-02 03:04:05-0530", "2000-01-02 03:04:05-05:30", True),
            (both, "2000-01-02 03:04:05Z", "2000-01-02 03:04:05+00:00", True),
            (both, "2000-01-02 03:04:05+01", "2000-01-02 03:04:05+01:00", True),
            (date_only, "2000-1-2", "2000-01-02", False),
            (time_only, "3:4:5", "03:04:05", False),
            (time_only, "03:04", "03:04:00", False),
            (time_only, "03:04:05:06", "03:04:05", False),
            # Codex r1 R2: Core's own parsers read these too (pinned Core
            # 92da9f15: DATETIME_RE with \d and $, strptime, int()).
            (both, "2000-01-02 03:04:05\n", "2000-01-02 03:04:05", False),
            (
                both,
                "\u0662\u0660\u0660\u0660-01-02 03:04:05",
                "2000-01-02 03:04:05",
                False,
            ),
            (date_only, "2000-01- 2", "2000-01-02", False),
            (date_only, "\u0662\u0660\u0660\u0660-01-02", "2000-01-02", False),
            (time_only, "+3:04:05", "03:04:05", False),
            (time_only, " 3:04:05", "03:04:05", False),
            (time_only, "003:04:05", "03:04:05", False),
            (time_only, "3:04:05 ", "03:04:05", False),
            (time_only, "\u0663:04:05", "03:04:05", False),
            (time_only, "1_0:04", "10:04:00", False),
            (time_only, "-0:00", "00:00:00", False),
            (time_only, "03:04:05:", "03:04:05", False),
        )
        # Spellings Core cannot read: the helper would fail to load.
        unreadable = (
            (both, "03:04:05"),
            (both, "2000-01-02  03:04:05"),
            (both, "2000-01-02 03:04:05 "),
            (both, "2000-13-02 03:04:05"),
            (date_only, "2000-01-02 03:04:05"),
            (date_only, "2000-01-02 "),
            (date_only, "2001-02-29"),
            (date_only, "2026-02-30"),
            (time_only, "2026-01-02"),
            (time_only, "03"),
            (time_only, "03:x"),
            (time_only, "24:00:00"),
            (time_only, "03:60:00"),
            (time_only, "03:04:60"),
            (time_only, "99999999999999999999:00"),
        )
        # Spellings only Core's ciso8601 path reads.  Engineering does not
        # ship ciso8601, so it cannot confirm them and refuses them; the
        # stored form and every spelling above stay accepted.
        ciso8601_only = (
            (both, "2000-01-02"),
            (both, "20000102T030405"),
            (both, "2000-01-02T03"),
            (both, "2000-W01-7T03:04"),
            (both, "2000-01-02 24:00:00"),
            (both, "2000-01-02t03:04:05"),
        )
        refused = unreadable + ciso8601_only
        for flags, initial in silent:
            with self.subTest(flags=flags, initial=initial):
                proposal = _full("input_datetime", **flags, initial=initial)
                self.assertTrue(_accepts("input_datetime", proposal))
                self.assertEqual(([], [], []), _findings("input_datetime", proposal))
        forms = {
            (True, True): stored_both,
            (True, False): "YYYY-MM-DD",
            (False, True): "HH:MM:SS",
        }
        for flags, initial, reading, zone in warned:
            with self.subTest(flags=flags, initial=initial):
                proposal = _full("input_datetime", **flags, initial=initial)
                self.assertTrue(_accepts("input_datetime", proposal))
                text = _spelling_warning(
                    forms[(flags["has_date"], flags["has_time"])], reading, zone=zone
                )
                self.assertEqual(
                    ([], [], [_warning("input_datetime", SPELLING, text=text)]),
                    _findings("input_datetime", proposal),
                )
        for flags, initial in refused:
            with self.subTest(flags=flags, initial=initial):
                proposal = _full("input_datetime", **flags, initial=initial)
                self.assertTrue(_accepts("input_datetime", proposal))
                self.assertEqual(
                    (
                        [
                            _refusal(
                                "input_datetime",
                                DATETIME,
                                RULE_FIELDS[DATETIME],
                                proposal,
                            )
                        ],
                        [],
                        [],
                    ),
                    _findings("input_datetime", proposal),
                )
        for flags in (both, date_only, time_only):
            with self.subTest(flags=flags, initial=""):
                proposal = _full("input_datetime", **flags, initial="")
                self.assertTrue(_accepts("input_datetime", proposal))
                self.assertEqual(
                    (
                        [],
                        [],
                        [
                            _warning(
                                "input_datetime",
                                SPELLING,
                                text=EMPTY_DATETIME_WARNING,
                            )
                        ],
                    ),
                    _findings("input_datetime", proposal),
                )
        cleared = _full("input_datetime")
        del cleared["initial"]
        self.assertEqual(([], [], []), _findings("input_datetime", cleared))

    def test_an_input_datetime_refusal_shows_a_value_that_helper_accepts(self) -> None:
        all_flags = tuple(DATETIME_ACCEPTS)
        self.assertEqual({(True, True), (True, False), (False, True)}, set(all_flags))
        for flags in all_flags:
            has_date, has_time = flags
            refused = _full(
                "input_datetime",
                has_date=has_date,
                has_time=has_time,
                initial="synthetic",
            )
            errors, kept, plan_warnings = _findings("input_datetime", refused)
            self.assertEqual(([], []), (kept, plan_warnings))
            self.assertEqual(1, len(errors))
            shown = re.findall(r'for example "([^"]*)"', errors[0])
            with self.subTest(flags=flags):
                # The refusal alone is enough to correct the proposal: the
                # example it shows is accepted without a warning for this
                # helper's own flags, and refused for every other pair.
                self.assertEqual(1, len(shown))
                self.assertNotIn("synthetic", errors[0])
                for other in all_flags:
                    corrected = dict(
                        refused,
                        has_date=other[0],
                        has_time=other[1],
                        initial=shown[0],
                    )
                    self.assertTrue(_accepts("input_datetime", corrected))
                    errors, kept, plan_warnings = _findings(
                        "input_datetime", corrected
                    )
                    self.assertEqual(([], []), (kept, plan_warnings))
                    self.assertEqual(other != flags, bool(errors))

    def test_single_field_bounds_sit_exactly_where_stated(self) -> None:
        def refused(kind: str, rule_id: str, *fields: str) -> Any:
            return ([_refusal(kind, rule_id, fields)], [], [])

        def warned(kind: str, *items: tuple[str, str | None]) -> Any:
            return (
                [],
                [],
                [_warning(kind, rule_id, text=text) for rule_id, text in items],
            )

        nothing = ([], [], [])
        cases = (
            ("timer", {"duration": "99999:59:59"}, nothing),
            ("timer", {"duration": "100000:00:00"}, warned(
                "timer", (YEARS, _years_warning(11))
            )),
            ("timer", {"duration": "50000000:59:59"}, warned(
                "timer", (YEARS, _years_warning(5704))
            )),
            ("timer", {"duration": "50000001:00:00"}, refused(
                "timer", DURATION, "duration"
            )),
            ("timer", {"name": "a" * 255}, nothing),
            ("timer", {"name": "a" * 256}, warned("timer", (NAME_LEN, None))),
            ("timer", {"name": ""}, warned("timer", (BLANK, None))),
            ("timer", {"name": " \t"}, warned("timer", (BLANK, None))),
            ("timer", {"icon": "mdi:" + "a" * 251}, nothing),
            ("timer", {"icon": "mdi:" + "a" * 252}, warned("timer", (ICON_LEN, None))),
            ("counter", {"step": 1}, nothing),
            ("counter", {"step": 0}, refused("counter", STEP, "step")),
            ("counter", {"initial": 0, "minimum": 0, "maximum": 0}, nothing),
            ("counter", {"initial": 11}, warned("counter", (BOUNDS, None))),
            ("counter", {"initial": -1}, warned("counter", (BOUNDS, None))),
            ("counter", {"initial": 99, "maximum": None}, nothing),
            ("counter", {"initial": -99, "minimum": None}, nothing),
            (
                "counter",
                {"initial": 5, "minimum": 6, "maximum": 5},
                refused("counter", ORDER, "maximum", "minimum"),
            ),
            ("counter", {"initial": 5, "minimum": 5, "maximum": None}, nothing),
            ("counter", {"initial": 5, "minimum": None, "maximum": -5}, warned(
                "counter", (BOUNDS, None)
            )),
            ("counter", {"initial": 5, "minimum": 5, "maximum": 5}, nothing),
            ("input_select", {"options": ["alpha", "beta", "a" * 255]}, nothing),
            (
                "input_select",
                {"options": ["alpha", "beta", "a" * 256]},
                refused("input_select", OPTION_LEN, "options"),
            ),
            ("input_text", {"pattern": "a" * 255}, nothing),
            (
                "input_text",
                {"pattern": "a" * 256},
                refused("input_text", PATTERN_LEN, "pattern"),
            ),
        )
        for kind, changes, expected in cases:
            with self.subTest(kind=kind, changes=changes):
                proposal = _full(kind, **changes)
                self.assertTrue(_accepts(kind, proposal))
                self.assertEqual(expected, _findings(kind, proposal))

    def test_a_refused_plan_shows_no_warnings(self) -> None:
        self.assertEqual(
            ([_refusal("timer", DURATION, ("duration",))], [], []),
            _findings("timer", _full("timer", name="", duration="60000000:00:00")),
        )
        self.assertEqual(
            ([], [], [_warning("timer", BLANK)]),
            _findings("timer", _full("timer", name="")),
        )

    def test_a_kept_value_and_a_warning_are_shown_together(self) -> None:
        self.assertEqual(
            ([], [_kept(STEP, ("step",))], [_warning("counter", BLANK)]),
            _findings(
                "counter",
                _full("counter", step=0, name=" "),
                _stored("counter", step=0),
            ),
        )

    def test_a_stored_minimum_above_its_maximum_is_kept_only_as_a_pair(
        self,
    ) -> None:
        stored = _stored("counter", minimum=6, maximum=5, initial=5)
        self.assertEqual(
            ([], [_kept(ORDER, RULE_FIELDS[ORDER])], [_warning("counter", BOUNDS)]),
            _findings(
                "counter", _full("counter", minimum=6, maximum=5, initial=4), stored
            ),
        )
        for change in ({"minimum": 7}, {"maximum": 4}):
            proposal = _full("counter", **{"minimum": 6, "maximum": 5, **change})
            with self.subTest(change=change):
                self.assertEqual(
                    ([_refusal("counter", ORDER, RULE_FIELDS[ORDER])], [], []),
                    _findings("counter", proposal, stored),
                )
        self.assertEqual(
            ([], [], []),
            _findings(
                "counter", _full("counter", minimum=5, maximum=5, initial=5), stored
            ),
        )

    def test_only_update_only_types_and_object_arguments_are_judged(self) -> None:
        for kind in (*EXISTING_TYPES, "automation", "schedule"):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ValueError, "no stricter storage-helper"):
                    _findings(kind, {"name": "Synthetic"})
        for proposal in (None, [], "synthetic", {1: "synthetic"}):
            with self.subTest(proposal=proposal):
                self.assertEqual(
                    (["proposed_config must be an object with string keys"], [], []),
                    _findings("timer", proposal),
                )
        with self.assertRaisesRegex(TypeError, "baseline must be an object or null"):
            _findings("timer", _full("timer"), ["synthetic"])  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "unknown stricter"):
            resources._stricter_rule_holds("synthetic_rule", ("name",), _full("timer"))
        with self.assertRaisesRegex(ValueError, "unknown storage-helper plan warning"):
            resources._plan_warning_text(
                "timer", "synthetic_rule", ("name",), _full("timer")
            )


class UndoTests(unittest.TestCase):
    """Undo restores the captured item (C1) and says what Core fills (C2)."""

    def test_core_fills_its_defaults_on_any_update(self) -> None:
        # The evidence for C2: an update that omits a defaulted field is
        # stored with Core's default, so no update can leave it absent.
        for kind in NEW_TYPES:
            for field, default in resources.storage_helper_core_defaults(kind).items():
                row = ROWS[f"{kind}/omit/{field}"]
                with self.subTest(kind=kind, field=field):
                    self.assertEqual("B", row["class"])
                    self.assertNotIn(field, row["proposal"])
                    self.assertEqual(
                        _text({**row["proposal"], "id": ITEM_ID, field: default}),
                        _text(row["stored"]),
                    )

    def test_restore_proposal_states_core_defaults_and_names_them(self) -> None:
        for kind in ("counter", "input_text", "timer"):
            row = ROWS[f"{kind}/name_only"]
            captured = {"id": ITEM_ID, **row["proposal"]}
            with self.subTest(kind=kind):
                proposal, filled = resources.storage_helper_restore_proposal(
                    kind, captured
                )
                self.assertEqual(
                    sorted(resources.storage_helper_core_defaults(kind)), filled
                )
                # Core's own stored result for the same minimal item.
                self.assertEqual(
                    _text(row["stored"]), _text({"id": ITEM_ID, **proposal})
                )
                self.assertTrue(_accepts(kind, proposal))
                self.assertEqual(
                    ([], [], []), _findings(kind, proposal, captured, restoring=True)
                )
                self.assertEqual({"id": ITEM_ID, **row["proposal"]}, captured)

    def test_restore_proposal_of_a_complete_item_is_the_item(self) -> None:
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.assertEqual(
                    (_full(kind), []),
                    resources.storage_helper_restore_proposal(kind, _stored(kind)),
                )

    def test_undo_restores_a_value_outside_a_stricter_rule(self) -> None:
        cases = (
            ("timer", {"duration": "60000000:00:00"}, DURATION, ("duration",)),
            (
                "input_select",
                {"options": ["a" * 256, "alpha"], "initial": "alpha"},
                OPTION_LEN,
                ("options",),
            ),
            ("input_text", {"pattern": "("}, PATTERN, ("pattern",)),
            ("input_text", {"pattern": "a" * 256}, PATTERN_LEN, ("pattern",)),
            (
                "input_datetime",
                {"initial": "synthetic"},
                DATETIME,
                RULE_FIELDS[DATETIME],
            ),
            ("counter", {"step": 0}, STEP, ("step",)),
            (
                "counter",
                {"minimum": 6, "maximum": 5, "initial": 5},
                ORDER,
                RULE_FIELDS[ORDER],
            ),
            ("counter", {"maximum": 2**64}, RANGE, ("maximum",)),
        )
        for kind, captured_values, rule_id, fields in cases:
            captured = _stored(kind, **captured_values)
            with self.subTest(kind=kind, rule=rule_id):
                proposal, filled = resources.storage_helper_restore_proposal(
                    kind, captured
                )
                self.assertEqual([], filled)
                self.assertTrue(_accepts(kind, proposal))
                self.assertEqual(
                    ([], [_kept(rule_id, fields, restoring=True)], []),
                    _findings(kind, proposal, captured, restoring=True),
                )

    def test_undo_restores_a_warned_value_without_a_warning(self) -> None:
        cases = (
            ("timer", {"name": ""}),
            ("timer", {"duration": "100000:00:00"}),
            ("input_select", {"options": ["", "alpha"], "initial": "alpha"}),
            ("input_datetime", {"initial": "2026-01-02T03:04:05"}),
            ("counter", {"initial": 20}),
            ("counter", {"minimum": 5, "initial": 3}),
            ("counter", {"step": 2**53}),
        )
        for kind, captured_values in cases:
            captured = _stored(kind, **captured_values)
            with self.subTest(kind=kind, values=captured_values):
                proposal, filled = resources.storage_helper_restore_proposal(
                    kind, captured
                )
                self.assertEqual([], filled)
                self.assertTrue(_findings(kind, proposal)[2])
                self.assertEqual(
                    ([], [], []),
                    _findings(kind, proposal, captured, restoring=True),
                )

    def test_undo_to_a_value_other_than_the_captured_one_is_refused(self) -> None:
        captured = _stored("timer", duration="60000000:00:00")
        proposal, _ = resources.storage_helper_restore_proposal("timer", captured)
        proposal["duration"] = "60000001:00:00"
        self.assertEqual(
            ([_refusal("timer", DURATION, ("duration",))], [], []),
            _findings("timer", proposal, captured, restoring=True),
        )

    def test_undo_restores_an_item_stored_without_defaulted_fields(self) -> None:
        captured = {
            "id": ITEM_ID,
            "name": "Synthetic counter",
            "initial": 2**64,
            "minimum": 0,
        }
        proposal, filled = resources.storage_helper_restore_proposal(
            "counter", captured
        )
        self.assertEqual(["maximum", "restore", "step"], filled)
        self.assertTrue(_accepts("counter", proposal))
        self.assertEqual(
            ([], [_kept(RANGE, ("initial",), restoring=True)], []),
            _findings("counter", proposal, captured, restoring=True),
        )
        captured["initial"] = -5
        proposal, filled = resources.storage_helper_restore_proposal(
            "counter", captured
        )
        self.assertEqual(["maximum", "restore", "step"], filled)
        self.assertEqual(
            ([], [], []), _findings("counter", proposal, captured, restoring=True)
        )

    def test_undo_never_waives_what_core_itself_refuses(self) -> None:
        captured = {"id": ITEM_ID, "name": "Synthetic datetime", "initial": "synthetic"}
        proposal, filled = resources.storage_helper_restore_proposal(
            "input_datetime", captured
        )
        self.assertEqual(["has_date", "has_time"], filled)
        self.assertEqual(
            (["input_datetime needs has_date or has_time"], [], []),
            _findings("input_datetime", proposal, captured, restoring=True),
        )
        unknown = {**_stored("timer"), "synthetic_unknown": 1}
        proposal, _ = resources.storage_helper_restore_proposal("timer", unknown)
        self.assertEqual(
            (["timer config contains unsupported fields: synthetic_unknown"], [], []),
            _findings("timer", proposal, unknown, restoring=True),
        )


class KeepCurrentFieldsTests(unittest.TestCase):
    """J-5: ``keep_current_fields`` for ``input_text.initial`` only."""

    UNSUPPORTED = (
        "keep_current_fields_unsupported",
        "keep_current_fields is supported only for input_text, as a list "
        "naming initial once",
    )

    def _proposal(self) -> dict[str, Any]:
        proposal = _full("input_text")
        del proposal["initial"]
        return proposal

    def test_the_closed_field_list(self) -> None:
        self.assertEqual(
            {"input_text": frozenset({"initial"})}, resources.KEEP_CURRENT_FIELDS
        )
        self.assertEqual(
            {"input_text": frozenset({"initial"})},
            resources.PRESENCE_AND_LENGTH_FIELDS,
        )

    def test_absent_or_well_formed_requests_are_not_refused(self) -> None:
        for kind in (*NEW_TYPES, *EXISTING_TYPES, "automation"):
            self.assertIsNone(
                resources.keep_current_fields_refusal(kind, {"name": "S"}, None)
            )
        for keep in ([], ["initial"]):
            self.assertIsNone(
                resources.keep_current_fields_refusal(
                    "input_text", self._proposal(), keep
                )
            )

    def test_other_types_fields_and_shapes_are_refused(self) -> None:
        for kind in (*NEW_TYPES, *EXISTING_TYPES, "automation", "script"):
            if kind == "input_text":
                continue
            for keep in (["initial"], []):
                with self.subTest(kind=kind, keep=keep):
                    self.assertEqual(
                        self.UNSUPPORTED,
                        resources.keep_current_fields_refusal(
                            kind, {"name": "Synthetic"}, keep
                        ),
                    )
        for keep in (
            ["pattern"],
            ["initial", "pattern"],
            ["initial", "initial"],
            "initial",
            ("initial",),
            {"initial": True},
            [["initial"]],
            [1],
            True,
        ):
            with self.subTest(keep=keep):
                self.assertEqual(
                    self.UNSUPPORTED,
                    resources.keep_current_fields_refusal(
                        "input_text", self._proposal(), keep
                    ),
                )

    def test_a_field_both_kept_and_set_is_refused_without_a_read(self) -> None:
        proposal = _full("input_text", initial=SYNTHETIC_SECRET_TEXT)
        reason, message = resources.keep_current_fields_refusal(
            "input_text", proposal, ["initial"]
        )
        self.assertEqual("keep_current_field_conflict", reason)
        self.assertEqual(
            "input_text initial is named in keep_current_fields and also set "
            "in proposed_config; send one or the other",
            message,
        )
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, message)

    def test_a_kept_value_is_copied_exactly_into_the_proposal(self) -> None:
        current = _stored("input_text", initial=SYNTHETIC_SECRET_TEXT)
        proposal = self._proposal()
        merged, refusal = resources.apply_keep_current_fields(
            "input_text", proposal, current, ["initial"]
        )
        self.assertIsNone(refusal)
        self.assertEqual(dict(proposal, initial=SYNTHETIC_SECRET_TEXT), merged)
        self.assertNotIn("initial", proposal)
        self.assertTrue(_accepts("input_text", merged))
        diff = resources.structured_resource_diff("input_text", current, merged)
        self.assertFalse(diff["has_changes"])
        self.assertIn("initial", diff["unchanged_fields"])
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, _text(diff))

    def test_without_a_request_the_proposal_is_copied_unchanged(self) -> None:
        proposal = self._proposal()
        for keep in (None, []):
            merged, refusal = resources.apply_keep_current_fields(
                "input_text", proposal, _stored("input_text"), keep
            )
            self.assertIsNone(refusal)
            self.assertEqual(proposal, merged)
            self.assertIsNot(proposal, merged)

    def test_a_field_the_stored_item_lacks_cannot_be_kept(self) -> None:
        without = _stored("input_text")
        del without["initial"]
        for current in (without, None, [], "synthetic"):
            with self.subTest(current=type(current).__name__):
                self.assertEqual(
                    (
                        None,
                        (
                            "keep_current_field_absent",
                            "input_text initial cannot be kept because the "
                            "stored item has no such field; omit it from "
                            "keep_current_fields to leave it unset",
                        ),
                    ),
                    resources.apply_keep_current_fields(
                        "input_text", self._proposal(), current, ["initial"]
                    ),
                )


class ReviewDiffTests(unittest.TestCase):
    """What a review is shown for a change to one of these helpers."""

    def test_input_text_initial_is_shown_by_presence_and_length_only(self) -> None:
        other = "Other#Synthetic8!value"
        absent = {"present": False, "length": None}
        cases = (
            (SYNTHETIC_SECRET_TEXT, other, "modified"),
            (None, SYNTHETIC_SECRET_TEXT, "added"),
            (SYNTHETIC_SECRET_TEXT, None, "removed"),
        )
        for before, after, change_type in cases:
            current = _stored("input_text", mode="password")
            proposed = _full("input_text", mode="password")
            for config, value in ((current, before), (proposed, after)):
                if value is None:
                    del config["initial"]
                else:
                    config["initial"] = value
            with self.subTest(change_type=change_type):
                diff = resources.structured_resource_diff(
                    "input_text", current, proposed
                )
                self.assertEqual(
                    [
                        {
                            "field": "initial",
                            "change_type": change_type,
                            "before": (
                                absent
                                if before is None
                                else {"present": True, "length": len(before)}
                            ),
                            "after": (
                                absent
                                if after is None
                                else {"present": True, "length": len(after)}
                            ),
                        }
                    ],
                    diff["changed_fields"],
                )
                self.assertNotIn(SYNTHETIC_SECRET_TEXT, _text(diff))
                self.assertNotIn(other, _text(diff))

    def test_presence_and_length_never_returns_the_value(self) -> None:
        self.assertEqual(
            {"present": True, "length": len(SYNTHETIC_SECRET_TEXT)},
            resources.presence_and_length(
                "initial", {"initial": SYNTHETIC_SECRET_TEXT}
            ),
        )
        self.assertEqual(
            {"present": False, "length": None},
            resources.presence_and_length("initial", {"name": "Synthetic"}),
        )
        for value in (None, 7, ["synthetic"], {"synthetic": 1}):
            self.assertEqual(
                {"present": True, "length": None},
                resources.presence_and_length("initial", {"initial": value}),
            )

    def test_other_initial_fields_are_still_shown(self) -> None:
        diff = resources.structured_resource_diff(
            "input_select",
            _stored("input_select"),
            _full("input_select", initial="alpha"),
        )
        self.assertEqual(
            [
                {
                    "field": "initial",
                    "change_type": "modified",
                    "before": "beta",
                    "after": "alpha",
                }
            ],
            diff["changed_fields"],
        )

    def test_each_option_is_shown_up_to_a_bound(self) -> None:
        def options(count: int) -> list[str]:
            return [f"synthetic option {index}" for index in range(count)]

        diff = resources.structured_resource_diff(
            "input_select",
            _stored("input_select", options=options(50), initial="synthetic option 0"),
            _full("input_select", options=options(51), initial="synthetic option 0"),
        )
        self.assertEqual(
            [
                {
                    "field": "options",
                    "change_type": "modified",
                    "before": {"type": "list", "count": 50, "items": options(50)},
                    "after": {
                        "type": "list",
                        "count": 51,
                        "items": options(50),
                        "items_truncated": True,
                    },
                }
            ],
            diff["changed_fields"],
        )
        long_option = "s" * 200
        diff = resources.structured_resource_diff(
            "input_select",
            _stored("input_select"),
            _full("input_select", options=["beta", long_option]),
        )
        self.assertEqual(
            {"type": "list", "count": 2, "items": ["beta", "s" * 160 + "..."]},
            diff["changed_fields"][0]["after"],
        )

    def test_update_only_types_are_compared_exactly(self) -> None:
        stored = _stored("counter")
        self.assertFalse(
            resources.structured_resource_diff("counter", stored, _full("counter"))[
                "has_changes"
            ]
        )
        for field, stored_value in (("step", 1.0), ("restore", 1), ("maximum", 10.0)):
            with self.subTest(field=field):
                diff = resources.structured_resource_diff(
                    "counter", dict(stored, **{field: stored_value}), _full("counter")
                )
                self.assertEqual(
                    [(field, "modified")],
                    [
                        (item["field"], item["change_type"])
                        for item in diff["changed_fields"]
                    ],
                )
        without_maximum = dict(stored, maximum=None)
        del without_maximum["maximum"]
        diff = resources.structured_resource_diff(
            "counter", without_maximum, _full("counter", maximum=None)
        )
        self.assertEqual(
            [
                {
                    "field": "maximum",
                    "change_type": "added",
                    "before": None,
                    "after": None,
                }
            ],
            diff["changed_fields"],
        )

    def test_existing_types_keep_their_looser_comparison(self) -> None:
        stored = {"id": ITEM_ID, **_full("input_number")}
        proposed = _full("input_number", min=0, max=10, step=1, initial=5)
        self.assertFalse(
            resources.structured_resource_diff("input_number", stored, proposed)[
                "has_changes"
            ]
        )


POLICY = {"policy_class": "standard", "physical_impact": "none"}
OTHER_SECRET_TEXT = "Other#Synthetic8!value"
MALFORMED = (
    "The plan cannot be approved because one of its semantic changes is "
    "malformed."
)
INCONSISTENT = (
    "The plan cannot be approved because one of its semantic changes is "
    "inconsistent."
)
APPROVE_BUTTON = "Approve exact plan</button>"


def _length(value: Any) -> dict[str, Any]:
    if value is None:
        return {"state": "absent"}
    return {
        "state": "length_only",
        "length": len(value) if isinstance(value, str) else None,
    }


def _operation(
    kind: str,
    stored: dict[str, Any] | None,
    proposed: dict[str, Any],
    *,
    action: str = "update",
    known_secrets: tuple[str, ...] = (),
) -> ConfigurationOperation:
    """One prepared helper operation with its projection, as a plan stores it."""

    operation = ConfigurationOperation(
        operation_id="synthetic_operation",
        order=0,
        depends_on=[],
        resource_type="helper",
        action=action,
        target_id=_target(kind),
        helper_type=kind,
        proposed_config=copy.deepcopy(proposed),
        current_config=copy.deepcopy(stored),
        normalized_proposed_config=resources.normalize_resource_config(
            kind, proposed
        ),
        normalized_current_config=resources.normalize_resource_config(kind, stored),
        current_state_fingerprint=stable_hash(stored),
        proposed_config_hash=stable_hash(proposed),
        normalization_version=1,
        risk=ChangeRiskAssessment(level=RiskLevel.LOW),
    )
    projection, digest = semantic_projection.build_semantic_projection(
        operation, known_secrets=known_secrets, **POLICY
    )
    operation.semantic_projection = projection
    operation.semantic_projection_hash = digest
    return operation


def _text_operation(
    before: Any, after: Any, *, mode: str = "password", **proposed_changes: Any
) -> ConfigurationOperation:
    """An ``input_text`` update whose ``initial`` goes from one value to another.

    ``None`` means the item has no ``initial``.
    """

    stored = _stored("input_text", mode=mode)
    proposed = _full("input_text", mode=mode, **proposed_changes)
    for config, value in ((stored, before), (proposed, after)):
        if value is None:
            del config["initial"]
        else:
            config["initial"] = value
    return _operation("input_text", stored, proposed)


def _change(operation: ConfigurationOperation, path: str) -> dict[str, Any]:
    return next(
        change
        for change in operation.semantic_projection["changes"]
        if change["path"] == path
    )


def _altered(operation: ConfigurationOperation, alter: Any) -> ConfigurationOperation:
    """Return the operation with a hand-altered projection under its own hash.

    The altered record is otherwise a well-formed one: its indexes, its count
    of protected changes and its hash all agree with its contents.
    """

    altered = copy.deepcopy(operation)
    projection = altered.semantic_projection
    alter(projection["changes"])
    for index, change in enumerate(projection["changes"]):
        states = {change["before"].get("state"), change["after"].get("state")}
        change["change_index"] = index
        change["sensitive_value_redacted"] = "redacted" in states
    projection["redacted_change_count"] = sum(
        change["sensitive_value_redacted"] for change in projection["changes"]
    )
    digest = semantic_projection.projection_hash(projection)
    projection["binding"]["projection_hash"] = digest
    altered.semantic_projection_hash = digest
    return altered


def _review(operation: ConfigurationOperation) -> dict[str, Any]:
    """The review record the approval page is given for a one-operation plan."""

    return {
        "operation_summaries": [
            {
                "operation_id": operation.operation_id,
                "order": operation.order,
                "depends_on": list(operation.depends_on),
                "resource_type": operation.resource_type,
                "helper_type": operation.helper_type,
                "action": operation.action,
                "target_id": operation.target_id,
                "risk_level": operation.risk.level.value,
                "risk_reasons": [],
                "warnings": [],
                "validation_valid": True,
                "semantic_projection": operation.semantic_projection,
                "semantic_projection_hash": operation.semantic_projection_hash,
            }
        ]
    }


def _page(operation: ConfigurationOperation) -> str:
    return approval_web._render_review("", _review(operation), "synthetic-csrf")


class ProjectionTests(unittest.TestCase):
    """J-5: an ``input_text`` ``initial`` reaches no projection and no page."""

    CASES = (
        ("longer", SYNTHETIC_SECRET_TEXT, OTHER_SECRET_TEXT, "modified"),
        ("same length", SYNTHETIC_SECRET_TEXT, SYNTHETIC_SECRET_TEXT[::-1], "modified"),
        ("added", None, SYNTHETIC_SECRET_TEXT, "added"),
        ("removed", SYNTHETIC_SECRET_TEXT, None, "removed"),
        ("to empty", SYNTHETIC_SECRET_TEXT, "", "modified"),
    )

    def _assert_valid(self, operation: ConfigurationOperation) -> None:
        semantic_projection.validate_semantic_projection(
            operation, recompute=True, **POLICY
        )
        self.assertIsNone(
            approval_web._bounded_operation_summaries(_review(operation))[1]
        )
        self.assertIn(APPROVE_BUTTON, _page(operation))

    def _assert_refused(
        self, operation: ConfigurationOperation, message: str
    ) -> None:
        with self.assertRaises(semantic_projection.SemanticProjectionError) as raised:
            semantic_projection.validate_semantic_projection(operation, **POLICY)
        self.assertEqual("projection_snapshot_malformed", raised.exception.reason)
        self.assertEqual(
            message,
            approval_web._bounded_operation_summaries(_review(operation))[1],
        )
        page = _page(operation)
        self.assertIn(message, page)
        self.assertNotIn(APPROVE_BUTTON, page)
        self.assertNotIn("Value not shown", page)
        for value in (SYNTHETIC_SECRET_TEXT, OTHER_SECRET_TEXT):
            self.assertNotIn(value, page)

    def test_initial_is_projected_by_presence_and_length_in_every_mode(self) -> None:
        for mode in ("text", "password"):
            for label, before, after, change_type in self.CASES:
                with self.subTest(mode=mode, case=label):
                    operation = _text_operation(
                        before, after, mode=mode, name="Synthetic renamed"
                    )
                    projection = operation.semantic_projection
                    self.assertEqual(
                        ["/initial", "/name"],
                        [change["path"] for change in projection["changes"]],
                    )
                    self.assertEqual(
                        {
                            "change_index": 0,
                            "path": "/initial",
                            "change_type": change_type,
                            "before": _length(before),
                            "after": _length(after),
                            "sensitive_value_redacted": False,
                        },
                        _change(operation, "/initial"),
                    )
                    self.assertEqual(0, projection["redacted_change_count"])
                    self.assertEqual(
                        {"state": "value", "value": "Synthetic renamed"},
                        _change(operation, "/name")["after"],
                    )
                    for value in (before, after):
                        if value:
                            self.assertNotIn(value, _text(projection))
                    self._assert_valid(operation)

    def test_an_unchanged_initial_has_no_entry_at_all(self) -> None:
        operation = _text_operation(
            SYNTHETIC_SECRET_TEXT, SYNTHETIC_SECRET_TEXT, name="Synthetic renamed"
        )
        self.assertEqual(
            ["/name"],
            [change["path"] for change in operation.semantic_projection["changes"]],
        )
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, _text(operation.semantic_projection))
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, _page(operation))
        self._assert_valid(operation)

    def test_a_stored_initial_that_is_not_text_is_never_walked(self) -> None:
        for stored_value in (
            7,
            True,
            [SYNTHETIC_SECRET_TEXT],
            {"synthetic": SYNTHETIC_SECRET_TEXT},
        ):
            with self.subTest(stored=type(stored_value).__name__):
                operation = _text_operation(stored_value, OTHER_SECRET_TEXT)
                self.assertEqual(
                    ["/initial"],
                    [
                        change["path"]
                        for change in operation.semantic_projection["changes"]
                    ],
                )
                self.assertEqual(
                    {"state": "length_only", "length": None},
                    _change(operation, "/initial")["before"],
                )
                self.assertNotIn(
                    SYNTHETIC_SECRET_TEXT, _text(operation.semantic_projection)
                )
                self.assertIn("<code>(not text)</code>", _page(operation))
                self._assert_valid(operation)

    def test_a_value_a_detector_would_protect_is_still_length_only(self) -> None:
        stored = _stored("input_text", initial=SYNTHETIC_SECRET_TEXT)
        proposed = _full("input_text", initial=OTHER_SECRET_TEXT)
        operation = _operation(
            "input_text",
            stored,
            proposed,
            known_secrets=(SYNTHETIC_SECRET_TEXT, OTHER_SECRET_TEXT),
        )
        self.assertEqual(
            (_length(SYNTHETIC_SECRET_TEXT), _length(OTHER_SECRET_TEXT)),
            (
                _change(operation, "/initial")["before"],
                _change(operation, "/initial")["after"],
            ),
        )
        self.assertEqual(0, operation.semantic_projection["redacted_change_count"])

    def test_the_rule_does_not_depend_on_the_kind_of_operation(self) -> None:
        operation = _operation(
            "input_text",
            None,
            _full("input_text", initial=SYNTHETIC_SECRET_TEXT),
            action="create",
        )
        change = _change(operation, "/initial")
        self.assertEqual(
            ("added", {"state": "absent"}, _length(SYNTHETIC_SECRET_TEXT)),
            (change["change_type"], change["before"], change["after"]),
        )
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, _text(operation.semantic_projection))
        self._assert_valid(operation)

    def test_the_approval_page_shows_length_and_never_the_value(self) -> None:
        for label, before, after, _change_type in self.CASES:
            with self.subTest(case=label):
                page = _page(_text_operation(before, after))
                for value in (before, after):
                    if value is None:
                        continue
                    self.assertIn(
                        "<strong>Value not shown</strong> "
                        f"<code>({len(value)} characters)</code>",
                        page,
                    )
                    if value:
                        self.assertNotIn(value, page)
                self.assertIn(APPROVE_BUTTON, page)
                self.assertNotIn("cannot be approved", page)
        self.assertIn(
            "<strong>Value not shown</strong> <code>(1 character)</code>",
            _page(_text_operation(SYNTHETIC_SECRET_TEXT, "s")),
        )

    def test_a_malformed_length_is_rendered_as_invalid(self) -> None:
        for length in (True, -1, 1.0, "<b>3</b>", [3]):
            with self.subTest(length=length):
                self.assertEqual(
                    '<span class="danger">Invalid projected value</span>',
                    approval_web._render_projection_snapshot(
                        {"state": "length_only", "length": length}
                    ),
                )

    def test_only_an_input_text_initial_is_length_only(self) -> None:
        self.assertEqual(
            frozenset({"/initial"}),
            semantic_projection.length_only_pointers("helper", "input_text"),
        )
        for resource_type, subtype in (
            ("input_text", "input_text"),
            ("helper", None),
            ("helper", ["input_text"]),
            ("automation", None),
            ("script", "input_text"),
            *(
                ("helper", kind)
                for kind in (*NEW_TYPES, *EXISTING_TYPES)
                if kind != "input_text"
            ),
        ):
            with self.subTest(resource_type=resource_type, subtype=subtype):
                self.assertEqual(
                    frozenset(),
                    semantic_projection.length_only_pointers(resource_type, subtype),
                )

    def test_every_other_helper_value_is_still_projected_in_full(self) -> None:
        cases = (
            ("input_select", "initial"),
            ("input_datetime", "initial"),
            ("counter", "initial"),
            ("input_boolean", "initial"),
            ("input_number", "initial"),
            ("input_text", "pattern"),
            ("input_text", "name"),
        )
        for kind, field in cases:
            with self.subTest(kind=kind, field=field):
                proposed = _full(kind)
                stored = _stored(kind)
                del stored[field]
                operation = _operation(kind, stored, proposed)
                self.assertEqual(
                    {
                        "state": "value",
                        "value": resources.normalize_resource_config(kind, proposed)[
                            field
                        ],
                    },
                    _change(operation, f"/{field}")["after"],
                )
                self._assert_valid(operation)

    def test_a_record_that_shows_the_value_is_refused(self) -> None:
        shown = {"state": "value", "value": SYNTHETIC_SECRET_TEXT}
        protected = {"state": "redacted", "categories": ["synthetic"]}

        def show(side: str, snapshot: dict[str, Any]) -> Any:
            def alter(changes: list[dict[str, Any]]) -> None:
                changes[0][side] = copy.deepcopy(snapshot)

            return alter

        def beneath(changes: list[dict[str, Any]]) -> None:
            changes[0]["path"] = "/initial/0"
            changes[0]["before"] = copy.deepcopy(shown)
            changes[0]["after"] = {"state": "value", "value": OTHER_SECRET_TEXT}

        for label, alter in (
            ("value before", show("before", shown)),
            ("value after", show("after", shown)),
            ("protected before", show("before", protected)),
            ("protected after", show("after", protected)),
            ("beneath the field", beneath),
        ):
            with self.subTest(case=label):
                operation = _text_operation(SYNTHETIC_SECRET_TEXT, OTHER_SECRET_TEXT)
                self._assert_refused(_altered(operation, alter), INCONSISTENT)

    def test_a_length_only_claim_anywhere_else_is_refused(self) -> None:
        claim = {"state": "length_only", "length": 4}

        def alter(changes: list[dict[str, Any]]) -> None:
            changes[-1]["after"] = copy.deepcopy(claim)

        renamed = _text_operation(
            SYNTHETIC_SECRET_TEXT, SYNTHETIC_SECRET_TEXT, name="Synthetic renamed"
        )
        self.assertEqual("/name", renamed.semantic_projection["changes"][-1]["path"])
        self._assert_refused(_altered(renamed, alter), INCONSISTENT)

        stored = _stored("input_select")
        del stored["initial"]
        select = _operation("input_select", stored, _full("input_select"))
        self.assertEqual("/initial", select.semantic_projection["changes"][-1]["path"])
        self._assert_refused(_altered(select, alter), INCONSISTENT)

    def test_a_malformed_length_only_snapshot_is_refused(self) -> None:
        for label, snapshot in (
            ("no length", {"state": "length_only"}),
            ("boolean", {"state": "length_only", "length": True}),
            ("negative", {"state": "length_only", "length": -1}),
            ("float", {"state": "length_only", "length": 20.0}),
            ("text", {"state": "length_only", "length": "20"}),
            (
                "value beside it",
                {
                    "state": "length_only",
                    "length": 20,
                    "value": SYNTHETIC_SECRET_TEXT,
                },
            ),
        ):
            for side in ("before", "after"):
                with self.subTest(case=label, side=side):

                    def alter(
                        changes: list[dict[str, Any]],
                        side: str = side,
                        snapshot: dict[str, Any] = snapshot,
                    ) -> None:
                        changes[0][side] = copy.deepcopy(snapshot)

                    operation = _text_operation(
                        SYNTHETIC_SECRET_TEXT, OTHER_SECRET_TEXT
                    )
                    self._assert_refused(_altered(operation, alter), MALFORMED)

    def test_length_validity_and_path_consistency_are_exact(self) -> None:
        for length in (None, 0, 1, 255):
            self.assertTrue(semantic_projection.length_is_valid(length), length)
        for length in (True, False, -1, 0.0, "1", [1], {"length": 1}):
            self.assertFalse(semantic_projection.length_is_valid(length), length)

        pointers = frozenset({"/initial"})
        consistent = semantic_projection.length_only_change_is_consistent
        for path, before, after, expected in (
            ("/initial", "length_only", "length_only", True),
            ("/initial", "absent", "length_only", True),
            ("/initial", "length_only", "absent", True),
            ("/initial", "value", "length_only", False),
            ("/initial", "length_only", "value", False),
            ("/initial", "redacted", "absent", False),
            ("/initial", "absent", "redacted", False),
            ("/initial/0", "value", "value", False),
            ("/initial/synthetic", "absent", "value", False),
            ("/initially", "value", "value", True),
            ("/name", "value", "value", True),
            ("/name", "absent", "redacted", True),
            ("/name", "length_only", "value", False),
            ("/name", "value", "length_only", False),
        ):
            with self.subTest(path=path, before=before, after=after):
                self.assertIs(expected, consistent(pointers, path, before, after))
        self.assertFalse(consistent(frozenset(), "/initial", "length_only", "absent"))
        self.assertTrue(consistent(frozenset(), "/initial/0", "value", "value"))


class ReadBackTests(unittest.TestCase):
    """Verification after a write compares the stored item exactly."""

    def test_the_stored_item_matches_only_when_it_is_the_approved_item(self) -> None:
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                comparison = resources.compare_resource_verification(
                    kind, _full(kind), _stored(kind)
                )
                self.assertTrue(comparison.semantic_match)
                self.assertEqual((), comparison.mismatch_categories)

    def test_a_value_core_coerced_or_filled_fails_verification(self) -> None:
        approved = _full("counter")
        without_maximum = dict(approved)
        del without_maximum["maximum"]
        cases = (
            (dict(approved, step=1.0), ("step",)),
            (dict(approved, restore=1), ("restore",)),
            (without_maximum, ("maximum",)),
            (dict(approved, synthetic_unknown=1), ("other_configuration",)),
            (dict(approved, name="Synthetic other"), ("name",)),
        )
        for observed, categories in cases:
            with self.subTest(categories=categories):
                comparison = resources.compare_resource_verification(
                    "counter", approved, {"id": ITEM_ID, **observed}
                )
                self.assertFalse(comparison.semantic_match)
                self.assertEqual(categories, comparison.mismatch_categories)
        for kind, field in (
            ("timer", "duration"),
            ("input_select", "options"),
            ("input_text", "pattern"),
            ("input_datetime", "has_time"),
            ("counter", "minimum"),
        ):
            observed = _stored(kind)
            del observed[field]
            with self.subTest(kind=kind, field=field):
                self.assertEqual(
                    (field,),
                    resources.compare_resource_verification(
                        kind, _full(kind), observed
                    ).mismatch_categories,
                )

    def test_a_missing_read_back_is_not_a_match(self) -> None:
        comparison = resources.compare_resource_verification(
            "timer", _full("timer"), None, observed_available=False
        )
        self.assertFalse(comparison.semantic_match)
        self.assertEqual(("readback_unavailable",), comparison.mismatch_categories)
        self.assertFalse(
            resources.compare_resource_verification(
                "timer", _full("timer"), None
            ).semantic_match
        )

    def test_identity_is_the_storage_id_and_fingerprints_are_exact(self) -> None:
        matches = resources.resource_identity_matches
        normalize = resources.normalize_resource_config
        for kind in NEW_TYPES:
            target = _target(kind)
            with self.subTest(kind=kind):
                self.assertTrue(matches(kind, target, _stored(kind)))
                self.assertFalse(
                    matches(kind, target, dict(_stored(kind), id="synthetic_other"))
                )
                self.assertFalse(matches(kind, target, _full(kind)))
                self.assertEqual(_full(kind), normalize(kind, _stored(kind)))
        self.assertNotEqual(
            resources.resource_fingerprint("counter", _full("counter", step=1)),
            resources.resource_fingerprint("counter", _full("counter", step=1.0)),
        )
        self.assertIs(int, type(normalize("counter", _full("counter"))["step"]))


class _FakeWebSocket:
    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    async def command(self, payload: dict[str, Any]) -> Any:
        self.calls.append(copy.deepcopy(payload))
        return copy.deepcopy(self.responses[payload["type"]])


class _FakeRest:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def request(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        raise AssertionError("a storage-helper edit never uses REST")


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    """One list to read, one update to write, and nothing else."""

    def _gateway(
        self, responses: dict[str, Any]
    ) -> tuple[resources.ConfigurationResourceGateway, _FakeWebSocket, _FakeRest]:
        websocket = _FakeWebSocket(responses)
        rest = _FakeRest()
        gateway = resources.ConfigurationResourceGateway(
            rest,  # type: ignore[arg-type]
            websocket,  # type: ignore[arg-type]
        )
        return gateway, websocket, rest

    def test_each_new_type_has_its_own_id_field(self) -> None:
        for kind in NEW_TYPES:
            self.assertEqual(f"{kind}_id", resources._HELPER_ID_FIELDS[kind])

    async def test_update_sends_one_command_with_the_approved_fields(self) -> None:
        for kind in NEW_TYPES:
            approved = _full(kind)
            gateway, websocket, rest = self._gateway({f"{kind}/update": _stored(kind)})
            with self.subTest(kind=kind):
                for send in (
                    gateway.update(kind, _target(kind), approved),
                    gateway.write("update", kind, _target(kind), approved),
                ):
                    websocket.calls.clear()
                    self.assertEqual(_stored(kind), await send)
                    self.assertEqual(
                        [
                            _text(
                                {
                                    "type": f"{kind}/update",
                                    f"{kind}_id": ITEM_ID,
                                    **approved,
                                }
                            )
                        ],
                        [_text(call) for call in websocket.calls],
                    )
                self.assertEqual([], rest.calls)

    async def test_creation_is_refused_before_anything_is_sent(self) -> None:
        for kind in NEW_TYPES:
            gateway, websocket, rest = self._gateway({})
            with self.subTest(kind=kind):
                # The second config would not validate: the refusal names
                # creation whatever the config holds.
                for config in (_full(kind), {"synthetic_unknown_field": True}):
                    for send in (
                        gateway.create(kind, _target(kind), config),
                        gateway.write("create", kind, _target(kind), config),
                    ):
                        with self.assertRaisesRegex(
                            ValueError,
                            f"^{kind} is update-only; "
                            "governed creation is not supported$",
                        ):
                            await send
                with self.assertRaisesRegex(ValueError, "must be create or update"):
                    await gateway.write("delete", kind, _target(kind), _full(kind))
                self.assertEqual([], websocket.calls)
                self.assertEqual([], rest.calls)

    async def test_a_proposal_core_would_not_store_exactly_is_never_sent(self) -> None:
        for kind in NEW_TYPES:
            gateway, websocket, rest = self._gateway({f"{kind}/update": _stored(kind)})
            unsent = [
                ROWS[f"{kind}/unknown_field"]["proposal"],
                ROWS[f"{kind}/empty"]["proposal"],
                _full(kind, type=f"{kind}/delete"),
                _full(kind, **{f"{kind}_id": "synthetic_other"}),
                _full(kind, id="synthetic_other"),
            ] + [
                row["proposal"]
                for row in _rows(kind)
                if row["class"] == "B" and "/omit/" in row["id"]
            ]
            for proposal in unsent:
                with self.subTest(kind=kind, proposal=sorted(proposal)):
                    with self.assertRaises(ValueError):
                        await gateway.update(kind, _target(kind), proposal)
            with self.assertRaises(ValueError):
                await gateway.update(kind, f"{kind}.Synthetic", _full(kind))
            self.assertEqual([], websocket.calls)
            self.assertEqual([], rest.calls)

    async def test_an_update_answer_for_another_item_fails_closed(self) -> None:
        for answer, reason in (
            (dict(_stored("timer"), id="synthetic_other"), "identity_mismatch"),
            (_full("timer"), "identity_mismatch"),
            (None, "malformed_response"),
            ([_stored("timer")], "malformed_response"),
        ):
            gateway, websocket, _ = self._gateway({"timer/update": answer})
            with self.subTest(reason=reason):
                with self.assertRaises(HomeAssistantApiError) as raised:
                    await gateway.update("timer", _target("timer"), _full("timer"))
                self.assertEqual(
                    {
                        "operation": "timer_config_update",
                        "resource_id": _target("timer"),
                        "reason": reason,
                        "provider_response_received": True,
                    },
                    raised.exception.details,
                )
                self.assertEqual(1, len(websocket.calls))

    async def test_read_lists_once_and_returns_the_exact_stored_item(self) -> None:
        for kind in NEW_TYPES:
            other = dict(_stored(kind), id="synthetic_other")
            gateway, websocket, rest = self._gateway(
                {f"{kind}/list": [other, _stored(kind), "synthetic", None]}
            )
            with self.subTest(kind=kind):
                self.assertEqual(_stored(kind), await gateway.get(kind, _target(kind)))
                self.assertEqual(_stored(kind), await gateway.read(kind, _target(kind)))
                self.assertEqual([{"type": f"{kind}/list"}] * 2, websocket.calls)
                self.assertEqual([], rest.calls)

    async def test_a_renamed_helper_is_not_found(self) -> None:
        # J-7: the entity id's object id no longer equals the storage id.
        for kind in NEW_TYPES:
            gateway, websocket, _ = self._gateway({f"{kind}/list": [_stored(kind)]})
            with self.subTest(kind=kind):
                self.assertIsNone(await gateway.get(kind, f"{kind}.synthetic_renamed"))
                self.assertEqual([{"type": f"{kind}/list"}], websocket.calls)

    async def test_a_malformed_or_ambiguous_list_fails_closed(self) -> None:
        for answer, reason in (
            ({"items": [_stored("counter")]}, "malformed_collection"),
            (None, "malformed_collection"),
            ([_stored("counter"), _stored("counter")], "duplicate_identity"),
        ):
            gateway, _, _ = self._gateway({"counter/list": answer})
            with self.subTest(reason=reason):
                with self.assertRaises(HomeAssistantApiError) as raised:
                    await gateway.get("counter", _target("counter"))
                self.assertEqual(
                    {
                        "operation": "counter_config_read",
                        "resource_id": _target("counter"),
                        "reason": reason,
                        "provider_response_received": True,
                    },
                    raised.exception.details,
                )

    async def test_a_malformed_target_is_refused_before_any_read(self) -> None:
        gateway, websocket, rest = self._gateway({})
        for target in ("counter.Synthetic", "timer.synthetic_item", "counter"):
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    await gateway.get("counter", target)
        self.assertEqual([], websocket.calls)
        self.assertEqual([], rest.calls)


DISCLOSURE = governance_service.STORAGE_HELPER_UPDATE_DISCLOSURES
UNBOUNDED_MARKER = "could not be bounded structurally"


def _initial_line(kind: str) -> str:
    if kind == "input_number":
        # Release 2.12.0 B1b: input_number never applies a stored initial.
        return (
            "input_number initial is stored: Home Assistant does not apply it "
            "and discards it at the next start."
        )
    return (
        f"{kind} initial is stored: Home Assistant sets this value every time "
        "it starts and does not restore the previous state. Omit initial to "
        "restore the previous state at start."
    )


def _bare(kind: str, **changes: Any) -> dict[str, Any]:
    """The full synthetic proposal without ``initial``, then the changes."""

    proposal = _full(kind)
    proposal.pop("initial", None)
    proposal.update(changes)
    return proposal


def _disclosed(
    kind: str, stored: dict[str, Any] | None, proposed: dict[str, Any]
) -> list[str]:
    return governance_service.storage_helper_update_disclosures(
        kind,
        resources.structured_resource_diff(kind, stored, proposed),
        resources.normalize_resource_config(kind, stored),
        resources.normalize_resource_config(kind, proposed),
    )


# (type, changes to the stored item, changes to the proposal, expected keys).
# Both items start from the full synthetic proposal without ``initial``.
DISCLOSURE_CASES: tuple[tuple[str, dict[str, Any], dict[str, Any], list[str]], ...] = (
    ("timer", {}, {"duration": "0:10:00"}, ["timer_duration"]),
    ("timer", {}, {"name": "Synthetic other", "icon": "mdi:alarm"}, []),
    ("timer", {}, {"restore": True}, []),
    ("timer", {}, {}, []),
    (
        "input_select",
        {},
        {"options": ["alpha", "gamma"]},
        ["input_select_option_removed"],
    ),
    (
        "input_select",
        {},
        {"options": ["alpha", "beta", "delta"]},
        ["input_select_option_removed"],
    ),
    ("input_select", {}, {"options": []}, ["input_select_option_removed"]),
    ("input_select", {}, {"options": ["alpha", "beta", "gamma", "delta"]}, []),
    ("input_select", {}, {"options": ["gamma", "beta", "alpha"]}, []),
    ("input_select", {}, {"name": "Synthetic other"}, []),
    ("input_select", {"initial": "beta"}, {}, []),
    ("input_select", {}, {"initial": "beta"}, ["initial"]),
    ("input_select", {"initial": "beta"}, {"initial": "beta"}, ["initial"]),
    (
        "input_select",
        {"initial": "beta"},
        {"initial": "alpha", "options": ["alpha", "beta"]},
        ["input_select_option_removed", "initial"],
    ),
    ("input_text", {}, {"min": 1}, ["input_text_limits"]),
    ("input_text", {}, {"max": 19}, ["input_text_limits"]),
    ("input_text", {}, {"pattern": "[a-y]*"}, ["input_text_limits"]),
    ("input_text", {"pattern": None}, {}, ["input_text_limits"]),
    ("input_text", {}, {"mode": "password"}, []),
    ("input_text", {}, {"unit_of_measurement": "v"}, []),
    ("input_text", {}, {"name": "Synthetic other", "icon": "mdi:pen"}, []),
    ("input_text", {"initial": "synthetic"}, {}, []),
    ("input_text", {}, {"initial": "synthetic"}, ["initial"]),
    ("input_text", {}, {"initial": ""}, ["initial"]),
    ("input_text", {"initial": "synthetic"}, {"initial": "synthetic"}, ["initial"]),
    (
        "input_text",
        {},
        {"max": 19, "initial": SYNTHETIC_SECRET_TEXT},
        ["input_text_limits", "initial"],
    ),
    ("input_datetime", {}, {"has_date": False}, ["input_datetime_form"]),
    ("input_datetime", {}, {"has_time": False}, ["input_datetime_form"]),
    ("input_datetime", {}, {"name": "Synthetic other"}, []),
    ("input_datetime", {"initial": "2026-01-02 03:04:05"}, {}, []),
    ("input_datetime", {}, {"initial": "2026-01-02 03:04:05"}, ["initial"]),
    ("input_datetime", {}, {"initial": ""}, []),
    (
        "input_datetime",
        {"initial": "2026-01-02 03:04:05"},
        {"has_time": False, "initial": "2026-01-02"},
        ["input_datetime_form", "initial"],
    ),
    ("counter", {}, {"maximum": 5}, ["counter_bounds"]),
    ("counter", {}, {"minimum": 1}, ["counter_bounds"]),
    ("counter", {"maximum": None}, {}, ["counter_bounds"]),
    ("counter", {}, {"maximum": None}, []),
    ("counter", {}, {"minimum": None}, []),
    ("counter", {}, {"minimum": None, "maximum": 5}, ["counter_bounds"]),
    ("counter", {}, {"step": 2, "name": "Synthetic other"}, []),
    ("counter", {"restore": False}, {}, []),
    ("counter", {}, {"restore": False}, ["counter_restore_off"]),
    ("counter", {"restore": False}, {"restore": False}, ["counter_restore_off"]),
    ("counter", {}, {"restore": 0}, []),
    (
        "counter",
        {},
        {"maximum": 5, "restore": False},
        ["counter_bounds", "counter_restore_off"],
    ),
    ("input_button", {}, {"name": "Synthetic other", "icon": "mdi:bell"}, []),
    (
        "input_number",
        {},
        {"unit_of_measurement": "v"},
        ["input_number_display_unit"],
    ),
    (
        "input_number",
        {},
        {"device_class": "temperature"},
        ["input_number_display_unit"],
    ),
    (
        "input_number",
        {"device_class": "temperature"},
        {},
        ["input_number_display_unit"],
    ),
    ("input_number", {}, {"max": 9.0, "min": 1.0, "step": 2.0}, []),
    ("input_number", {}, {"name": "Synthetic other", "mode": "box"}, []),
    # Release 2.12.0 B1b (deliberate change): the two existing types now get
    # the stored-initial line too.
    ("input_number", {}, {"initial": 5.0}, ["initial"]),
    ("input_number", {"initial": 5.0}, {}, []),
    ("input_boolean", {}, {"initial": True}, ["initial"]),
    ("input_boolean", {}, {"initial": False}, ["initial"]),
    ("input_boolean", {"initial": True}, {}, []),
    ("input_boolean", {}, {"name": "Synthetic other"}, []),
)


class DisclosureTests(unittest.TestCase):
    """Design section 5.8: a plan says what the update does to the helper."""

    def _expected(self, kind: str, keys: list[str]) -> list[str]:
        return [
            _initial_line(kind) if key == "initial" else DISCLOSURE[key] for key in keys
        ]

    def test_each_line_appears_for_its_trigger_and_no_other(self) -> None:
        seen = set()
        for kind, stored_changes, proposed_changes, keys in DISCLOSURE_CASES:
            stored = {"id": ITEM_ID, **_bare(kind, **stored_changes)}
            proposed = _bare(kind, **proposed_changes)
            with self.subTest(kind=kind, stored=stored_changes, new=proposed_changes):
                self.assertEqual(
                    self._expected(kind, keys), _disclosed(kind, stored, proposed)
                )
            seen.update(keys)
        # Every line has a case that produces it.
        self.assertEqual(set(DISCLOSURE) | {"initial"}, seen)

    def test_a_creation_has_no_line(self) -> None:
        for kind in NEW_TYPES + EXISTING_TYPES:
            with self.subTest(kind=kind):
                self.assertEqual([], _disclosed(kind, None, _full(kind)))
        classed = _full("input_number", device_class="power")
        self.assertEqual([], _disclosed("input_number", None, classed))

    def test_another_resource_type_has_no_line(self) -> None:
        diff = {"changed_fields": [{"field": "duration"}, {"field": "minimum"}]}
        item = {"duration": "0:10:00", "initial": "synthetic", "restore": False}
        for kind in ("script", "automation", "schedule", ""):
            with self.subTest(kind=kind):
                self.assertEqual(
                    [],
                    governance_service.storage_helper_update_disclosures(
                        kind, diff, item, item
                    ),
                )
        # Release 2.12.0 B1b: input_boolean has only the stored-initial line.
        self.assertEqual(
            [_initial_line("input_boolean")],
            governance_service.storage_helper_update_disclosures(
                "input_boolean", diff, item, item
            ),
        )

    def test_every_line_is_fixed_text_without_a_value_or_an_entity_id(self) -> None:
        fixed = set(DISCLOSURE.values()) | {
            _initial_line(kind) for kind in NEW_TYPES + EXISTING_TYPES
        }
        values = {ITEM_ID, SYNTHETIC_SECRET_TEXT, "Synthetic", "0:10:00", "mdi:"}
        for kind, stored_changes, proposed_changes, _ in DISCLOSURE_CASES:
            stored = {"id": ITEM_ID, **_bare(kind, **stored_changes)}
            for line in _disclosed(kind, stored, _bare(kind, **proposed_changes)):
                with self.subTest(kind=kind, line=line[:40]):
                    self.assertIn(line, fixed)
                    for value in values:
                        self.assertNotIn(value, line)
        for line in fixed:
            # The review record keeps 500 characters of a plan warning.
            self.assertLess(len(line), 400)
            # Policy reads that phrase as "the consequence is uncertain".
            self.assertNotIn(UNBOUNDED_MARKER, line)
            self.assertEqual(line, line.strip())

    def test_the_lines_do_not_change_the_policy_class(self) -> None:
        service = governance_service.ChangeGovernanceService
        for kind, stored_changes, proposed_changes, keys in DISCLOSURE_CASES:
            if not keys:
                continue
            stored = {"id": ITEM_ID, **_bare(kind, **stored_changes)}
            proposed = _bare(kind, **proposed_changes)
            operation = _operation(kind, stored, proposed)
            operation.risk = service._configuration_risk(
                operation.operation_id, "helper", "update", {}, proposed
            )
            without = policy.configuration_operation_policy(operation)
            operation.risk.warnings.extend(_disclosed(kind, stored, proposed))
            with self.subTest(kind=kind, keys=keys):
                self.assertEqual(self._expected(kind, keys), operation.risk.warnings)
                self.assertEqual(
                    without, policy.configuration_operation_policy(operation)
                )


class DisclosureWiringTests(ConfigurationPlanTestCase):
    """The lines reach the plan hash, the plan and the review record."""

    TARGET = "input_number.synthetic_disclosure_level"
    FLAG = "input_boolean.synthetic_disclosure_flag"

    async def plan(self, helper_type, target_id, stored, proposed, action="update"):
        if stored is not None:
            self.gateway.configs[(helper_type, target_id)] = {
                "id": target_id.split(".", 1)[1],
                **copy.deepcopy(stored),
            }
        created = await self.service.create_configuration_plan(
            title="Synthetic helper disclosure",
            description="HAMCP-346 synthetic disclosure fixture",
            operations=[
                {
                    "operation_id": "update_helper",
                    "resource_type": "helper",
                    "helper_type": helper_type,
                    "action": action,
                    "target_id": target_id,
                    "depends_on": [],
                    "proposed_config": copy.deepcopy(proposed),
                }
            ],
        )
        return created, self.service._load(created["plan_id"])

    async def test_an_input_number_unit_change_is_disclosed_and_hash_bound(self):
        line = DISCLOSURE["input_number_display_unit"]
        stored = _bare("input_number", name="Synthetic disclosure level")
        proposed = dict(stored, unit_of_measurement="v")

        created, plan = await self.plan("input_number", self.TARGET, stored, proposed)

        operation = plan.operations[0]
        self.assertEqual([line], operation.risk.warnings)
        self.assertEqual([], operation.warnings)
        self.assertEqual([f"update_helper: {line}"], plan.warnings)
        subject = policy.policy_subject_payload(plan)
        self.assertEqual([line], subject["operations"][0]["risk_warnings"])
        # The approver is shown the line, and the plan still applies.
        _, review, granted = await self.approve(created)
        self.assertEqual([f"update_helper: {line}"], review["warnings"])
        self.assertEqual("approved", granted["status"])
        applied = await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual("succeeded_verified", applied["task_state"])
        written = self.gateway.configs[("input_number", self.TARGET)]
        self.assertEqual("v", written["unit_of_measurement"])

    async def test_a_plan_whose_line_was_removed_fails_its_policy_snapshot(self):
        # The plan hash covers the policy decision, whose subject hash covers
        # the operation's risk warnings.
        stored = _full("input_number", name="Synthetic disclosure level")
        proposed = dict(stored, unit_of_measurement="v")
        created, plan = await self.plan("input_number", self.TARGET, stored, proposed)
        self.assertEqual(created["plan_hash"], self.service.plan_hash(plan))
        self.assertEqual(
            plan.policy_decision.policy_subject_hash,
            stable_hash(policy.policy_subject_payload(plan)),
        )
        self.service._require_policy_snapshot(plan)

        plan.operations[0].risk.warnings.clear()

        with self.assertRaises(GovernanceError) as raised:
            self.service._require_policy_snapshot(plan)
        self.assertEqual(ErrorCode.POLICY_SNAPSHOT_MISMATCH, raised.exception.code)

    async def test_an_edit_with_no_named_effect_adds_no_line(self):
        stored = _bare("input_number", name="Synthetic disclosure level")
        for suffix, proposed in (
            ("renamed", dict(stored, name="Synthetic disclosure level renamed")),
            ("narrowed", dict(stored, max=9.0)),
        ):
            _, plan = await self.plan(
                "input_number", f"{self.TARGET}_{suffix}", stored, proposed
            )
            with self.subTest(edit=suffix):
                self.assertEqual([], plan.operations[0].risk.warnings)
                self.assertEqual([], plan.warnings)

    async def test_an_input_boolean_plan_is_unchanged(self):
        stored = {"name": "Synthetic disclosure flag", "initial": True}
        proposed = {"name": "Synthetic disclosure flag", "icon": "mdi:flag"}

        _, plan = await self.plan("input_boolean", self.FLAG, stored, proposed)

        self.assertEqual([], plan.operations[0].risk.warnings)
        self.assertEqual([], plan.warnings)

    async def test_b1b_a_stored_initial_is_disclosed_and_hash_bound(self):
        # Release 2.12.0 B1b (deliberate change): the two existing types get
        # the stored-initial line, bound into the plan like every other line.
        for kind, target, proposed in (
            (
                "input_boolean",
                self.FLAG,
                {"name": "Synthetic disclosure flag", "initial": False},
            ),
            (
                "input_number",
                self.TARGET,
                _full("input_number", name="Synthetic disclosure level"),
            ),
        ):
            stored = {key: value for key, value in proposed.items() if key != "initial"}
            with self.subTest(kind=kind):
                created, plan = await self.plan(kind, target, stored, proposed)
                line = _initial_line(kind)
                self.assertEqual([line], plan.operations[0].risk.warnings)
                self.assertEqual([f"update_helper: {line}"], plan.warnings)
                subject = policy.policy_subject_payload(plan)
                self.assertEqual([line], subject["operations"][0]["risk_warnings"])
                self.assertEqual(created["plan_hash"], self.service.plan_hash(plan))
                plan.operations[0].risk.warnings.clear()
                with self.assertRaises(GovernanceError) as raised:
                    self.service._require_policy_snapshot(plan)
                self.assertEqual(
                    ErrorCode.POLICY_SNAPSHOT_MISMATCH, raised.exception.code
                )

    async def test_a_helper_creation_has_no_line(self):
        proposed = _full(
            "input_number",
            name="Synthetic disclosure level",
            device_class="power",
            unit_of_measurement="W",
        )

        _, plan = await self.plan(
            "input_number", self.TARGET, None, proposed, action="create"
        )

        self.assertEqual([], plan.operations[0].risk.warnings)
        self.assertEqual([], plan.warnings)

    async def test_only_a_helper_update_asks_for_lines(self):
        # The stand-in answers every call, so a line on the creation or on
        # the automation update would show that the plan asked for one.
        marker = "Synthetic marker line."
        stored = _full("input_number", name="Synthetic disclosure level")
        with mock.patch.object(
            governance_service,
            "storage_helper_update_disclosures",
            return_value=[marker],
        ) as asked:
            _, created = await self.plan(
                "input_number", self.TARGET, None, stored, action="create"
            )
            automation = await self.create_automation_plan()
            self.assertEqual(0, asked.call_count)
            _, updated = await self.plan(
                "input_number", f"{self.TARGET}_stored", stored, dict(stored, max=9.0)
            )
            self.assertEqual(1, asked.call_count)

        self.assertEqual([], created.operations[0].risk.warnings)
        automation_plan = self.service._load(automation["plan_id"])
        self.assertNotIn(marker, automation_plan.operations[0].risk.warnings)
        self.assertEqual([marker], updated.operations[0].risk.warnings)


class PersistenceSafetyTests(ConfigurationPlanTestCase):
    """A stored helper that carries a known sensitive value cannot be planned.

    A plan keeps the exact stored item, so a stored item the detector flags is
    refused after the one plan-time read.  Nothing is stored and nothing is
    dispatched.  The same code path serves every helper type; an admitted new
    type reaches it as ``AdmittedRefusalTests`` shows.
    """

    TARGET = "input_boolean.synthetic_persistence_flag"
    REFUSAL = (
        "The current resource contains prohibited sensitive data and cannot "
        "be persisted in a configuration plan."
    )

    def operation(self, proposed):
        return {
            "operation_id": "update_helper",
            "resource_type": "helper",
            "helper_type": "input_boolean",
            "action": "update",
            "target_id": self.TARGET,
            "depends_on": [],
            "proposed_config": proposed,
        }

    async def test_a_stored_sensitive_value_refuses_the_plan_after_one_read(self):
        # The harness configures this value as a known secret; it is synthetic.
        known = self.service.sensitive_values[0]
        self.gateway.configs[("input_boolean", self.TARGET)] = {
            "id": "synthetic_persistence_flag",
            "name": f"Synthetic flag {known}",
        }

        with self.assertRaises(GovernanceError) as raised:
            await self.service.create_configuration_plan(
                title="Synthetic persistence-safety refusal",
                description="HAMCP-346 synthetic persistence-safety fixture",
                operations=[self.operation({"name": "Synthetic flag"})],
            )

        self.assertEqual(
            ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
        )
        self.assertEqual(
            [self.REFUSAL], raised.exception.details["validation_errors"]
        )
        self.assertEqual(
            [("read", "input_boolean", self.TARGET)], self.gateway.calls
        )
        self.assertEqual([], self.repository.list())
        self.assertFalse(known in self.persisted_artifact_text())
        self.assertFalse(
            known in json.dumps(raised.exception.details, sort_keys=True)
        )

    async def test_the_same_stored_item_without_the_value_is_plannable(self):
        # The refusal is about the stored value, not the helper or the edit.
        self.gateway.configs[("input_boolean", self.TARGET)] = {
            "id": "synthetic_persistence_flag",
            "name": "Synthetic flag stored",
        }

        created = await self.service.create_configuration_plan(
            title="Synthetic persistence-safety control",
            description="HAMCP-346 synthetic persistence-safety fixture",
            operations=[self.operation({"name": "Synthetic flag"})],
        )

        self.assertEqual(
            [("read", "input_boolean", self.TARGET)], self.gateway.calls
        )
        self.assertEqual(1, len(self.repository.list()))
        plan = self.service._load(created["plan_id"])
        self.assertEqual("update", plan.operations[0].action)


class LockIdentityTests(unittest.TestCase):
    """Lock identity for the new helper types (design section 5.5).

    These are pure calculations.  A new type reaches them only once Core
    admits its profile, which ``UnadmittedPlanTests`` pins.
    """

    ITEM = "synthetic_lock_item"

    @staticmethod
    def stand_in(resource_type: str, target_id: str) -> Any:
        # operation_lock_requests reads only the type and the exact target.
        return types.SimpleNamespace(
            resource_type=resource_type,
            target=types.SimpleNamespace(target_id=target_id),
        )

    def test_every_helper_type_shares_the_helper_prefix(self) -> None:
        for kind in (*EXISTING_TYPES, *NEW_TYPES):
            with self.subTest(kind=kind):
                self.assertEqual(
                    f"helper:{kind}.{self.ITEM}",
                    f3_locks.resource_lock_key(kind, f"{kind}.{self.ITEM}"),
                )
                # Case variants of one target share one identity.
                self.assertEqual(
                    f"helper:{kind}.{self.ITEM}",
                    f3_locks.resource_lock_key(
                        kind, f"{kind}.{self.ITEM.upper()}"
                    ),
                )

    def test_each_new_type_has_exact_resource_reload_and_core_locks(self) -> None:
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                target = f"{kind}.{self.ITEM}"
                locks = f3_locks.operation_lock_requests(
                    self.stand_in(kind, target)
                )
                by_key = {lock.key: lock for lock in locks}
                self.assertEqual(
                    {f"helper:{target}", f"reload:{kind}", "home_assistant:core"},
                    set(by_key),
                )
                self.assertEqual(
                    LockMode.EXCLUSIVE, by_key[f"helper:{target}"].mode
                )
                self.assertEqual(LockMode.SHARED, by_key[f"reload:{kind}"].mode)
                self.assertEqual(
                    LockMode.SHARED, by_key["home_assistant:core"].mode
                )
                for lock in locks:
                    self.assertEqual((LockScope.RESOURCE,), lock.scopes)

    def test_a_settings_edit_and_an_option_set_hold_the_same_lock(self) -> None:
        # HAMCP-145 sets the current option of an input_select.  A settings
        # edit of the same helper must wait for it, and the reverse.
        target = f"input_select.{self.ITEM}"
        option_set_keys, _ = operational_models.operational_escalation_policy(
            operational_models.SET_INPUT_SELECT_OPTION, target
        )
        edit = {
            lock.key: lock
            for lock in f3_locks.operation_lock_requests(
                self.stand_in("input_select", target)
            )
        }
        self.assertEqual((f"helper:{target}",), option_set_keys)
        self.assertEqual(LockMode.EXCLUSIVE, edit[option_set_keys[0]].mode)

    def test_a_type_outside_the_increment_has_no_lock_identity(self) -> None:
        for kind in ("schedule", "synthetic_type"):
            with self.subTest(kind=kind):
                target = f"{kind}.{self.ITEM}"
                with self.assertRaises(ValueError) as raised:
                    f3_locks.resource_lock_key(kind, target)
                self.assertEqual(
                    "configuration resource type has no lock identity",
                    str(raised.exception),
                )
                with self.assertRaises(ValueError) as raised:
                    f3_locks.operation_lock_requests(self.stand_in(kind, target))
                self.assertEqual(
                    "configuration resource type has no reload lock",
                    str(raised.exception),
                )

    def test_the_dependency_helper_set_is_unchanged(self) -> None:
        self.assertEqual(
            frozenset({"input_boolean", "input_select"}),
            f3_locks._DEPENDENCY_HELPER_DOMAINS,
        )
        for kind in sorted(set(NEW_TYPES) - {"input_select"}):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError) as raised:
                    f3_locks.helper_dependency_lock_key(f"{kind}.{self.ITEM}")
                self.assertEqual(
                    "helper dependency identity is invalid", str(raised.exception)
                )


class StrategyVocabularyTests(unittest.TestCase):
    """The F3 strategy names every field the resource validator accepts.

    J-6 lets an input_number edit carry ``device_class``.  The strategy's
    declared argument vocabulary has to name the same fields the validator
    accepts, or the capability description and the accepted proposal differ.
    """

    ACCEPTED = {
        "input_boolean": resources._INPUT_BOOLEAN_FIELDS,
        "input_number": resources._INPUT_NUMBER_FIELDS,
    }

    def test_existing_helper_vocabularies_match_the_validator(self) -> None:
        for kind in EXISTING_TYPES:
            for action in ("create", "update"):
                with self.subTest(kind=kind, action=action):
                    strategy = f3_strategies.strategy_for(kind, action)
                    self.assertEqual(
                        self.ACCEPTED[kind], frozenset(strategy.configuration_fields)
                    )
                    self.assertEqual(
                        len(strategy.configuration_fields),
                        len(set(strategy.configuration_fields)),
                    )
                    expected = {"type", *self.ACCEPTED[kind]}
                    if action == "update":
                        expected.add(f"{kind}_id")
                    self.assertEqual(
                        expected, set(strategy.allowed_argument_names)
                    )
                    self.assertEqual(
                        expected, set(strategy.capabilities.argument_names)
                    )

    def test_an_input_number_device_class_edit_stays_inside_the_vocabulary(
        self,
    ) -> None:
        strategy = f3_strategies.strategy_for("input_number", "update")
        proposed = {
            "name": "Synthetic vocabulary level",
            "min": 0.0,
            "max": 10.0,
            "step": 1.0,
            "mode": "slider",
            "device_class": "power",
            "unit_of_measurement": "W",
        }
        valid, errors, _ = resources.validate_resource(
            "input_number", "input_number.synthetic_vocabulary_level", proposed
        )
        self.assertEqual((True, []), (valid, errors))
        self.assertIn("device_class", strategy.argument_names(proposed))
        self.assertLessEqual(
            set(strategy.argument_names(proposed)),
            set(strategy.allowed_argument_names),
        )
        self.assertEqual(
            {
                "type": "input_number/update",
                "input_number_id": "synthetic_vocabulary_level",
                **proposed,
            },
            strategy.provider_payload(
                "input_number.synthetic_vocabulary_level", proposed
            ),
        )


PROFILE = STORAGE_HELPER_CONFIGURATION_PROFILE
GOVERNED = "core.governed_configuration_operation"
GENERIC_ROLLBACK = ("core.dependency_helper_planning",)
PENDING = "pending_signed_registry_admission"
STALE = "core_capability_unavailable"
# The harness's known secret.  It is synthetic and never stored by a fixture
# unless a test means to see the persistence check refuse it.
KNOWN_SECRET = "hamcp346-synthetic-known-secret"
STORAGE_TYPES = NEW_TYPES + EXISTING_TYPES
ALL_HELPER_TYPES = (
    "helper_type must be one of: counter, input_boolean, input_button, "
    "input_datetime, input_number, input_select, input_text, timer"
)

# One ordinary edit per new type, with the lines its plan must show.
EDITS = {
    "timer": {"icon": "mdi:timer-outline"},
    "counter": {"maximum": 20},
    "input_button": {"icon": "mdi:gesture-tap-button"},
    "input_datetime": {"initial": "2026-02-03 04:05:06"},
    "input_select": {"options": ["alpha", "beta", "gamma", "delta"]},
    "input_text": {"max": 30},
}


def _edit_lines(kind: str) -> list[str]:
    return {
        "timer": [],
        "counter": [DISCLOSURE["counter_bounds"]],
        "input_button": [],
        "input_datetime": [_initial_line("input_datetime")],
        "input_select": [_initial_line("input_select")],
        "input_text": [DISCLOSURE["input_text_limits"], _initial_line("input_text")],
    }[kind]


def _pending(kind: str) -> dict[str, Any]:
    return {
        "reason": PENDING,
        "reason_code": PENDING,
        "resource_type": kind,
        "core_capability": PROFILE,
        "plan_created": False,
        "provider_dispatch_occurred": False,
    }


def _lease(kind: str) -> tuple[tuple[str, ...], dict[str, str]]:
    return ((PROFILE,), {"target_type": kind, "target_id": _target(kind)})


class StorageHelperCore:
    """Core admission double for the HAMCP-346 profile.

    The ``tests/hamcp165_fixtures.py`` ``LabelAdmittingCore`` pattern: the new
    profile is admitted only while it is in ``admitted``; a planning lease
    for it is issued only for an exact target; every issued authority is
    revalidated against the current admitted set, so ``withdraw`` retires a
    lease already held.  Every other profile is admitted.  The real
    ``CoreRuntime`` with a signed registry is not exercised here: no
    owner-signed registry names the profile yet.
    """

    GATED = frozenset({PROFILE})

    def __init__(self, admitted: Any = GATED) -> None:
        self.admitted = set(admitted)
        self.planning_leases: list[tuple[tuple[str, ...], Any]] = []
        self.f3_leases: list[tuple[str, ...]] = []
        self.route_queries: list[tuple[str, ...]] = []

    def withdraw(self) -> None:
        self.admitted.clear()

    def admit(self) -> None:
        self.admitted = set(self.GATED)

    def _admits(self, requirements: Any) -> bool:
        return set(requirements) & self.GATED <= self.admitted

    async def reconcile_once(self, reason: str) -> None:
        return None

    def route_status(self, capability_ids: tuple[str, ...], **_: Any) -> dict[str, Any]:
        self.route_queries.append(tuple(capability_ids))
        return {"available": bool(capability_ids) and self._admits(capability_ids)}

    def acquire(
        self, capability_ids: tuple[str, ...], *, target: Any = None, **_: Any
    ) -> Any:
        self.planning_leases.append((tuple(capability_ids), copy.deepcopy(target)))
        if not self._admits(capability_ids) or (
            set(capability_ids) & self.GATED and target is None
        ):
            return None
        return types.SimpleNamespace(requirements=tuple(capability_ids))

    def acquire_f3(self, prepared: Any, plan_created_at: Any = None) -> Any:
        requirements = f3_requirements(prepared)
        self.f3_leases.append(requirements)
        if not self._admits(requirements):
            return None
        return types.SimpleNamespace(requirements=requirements)

    def consume(self, authority: Any) -> Any:
        return ("commit",)

    def revalidate(self, authority: Any, commits: Any) -> bool:
        return self._admits(authority.requirements)

    def release(self, authority: Any) -> bool:
        return True

    def finish(self, commits: Any) -> bool:
        return True


class SyntheticStorageHelperWebSocket:
    """``{type}/list`` and ``{type}/update`` for the storage helper types.

    An update replaces the stored item with ``{id} | message``, as Core's
    ``_update_data`` does for a valid proposal (design section 2.1).  Fields
    in ``coerce`` are written over the stored item, to stand in for Core
    storing something other than the proposal.  Any other command fails the
    test.
    """

    def __init__(self) -> None:
        self.items: dict[str, list[dict[str, Any]]] = {
            kind: [] for kind in STORAGE_TYPES
        }
        self.commands: list[dict[str, Any]] = []
        self.coerce: dict[str, Any] = {}

    def store(self, kind: str, item: dict[str, Any]) -> None:
        self.items[kind] = [
            stored for stored in self.items[kind] if stored.get("id") != item["id"]
        ]
        self.items[kind].append(copy.deepcopy(item))

    def stored(self, kind: str, object_id: str = ITEM_ID) -> dict[str, Any] | None:
        return next(
            (
                copy.deepcopy(item)
                for item in self.items[kind]
                if item.get("id") == object_id
            ),
            None,
        )

    def command_types(self) -> list[str]:
        return [str(command.get("type")) for command in self.commands]

    async def command(self, message: dict[str, Any]) -> Any:
        require_core_authority(self, "WS", str(message.get("type")))
        message = copy.deepcopy(message)
        self.commands.append(copy.deepcopy(message))
        kind, _, verb = str(message.get("type")).partition("/")
        if kind in self.items and verb == "list" and set(message) == {"type"}:
            return copy.deepcopy(self.items[kind])
        if kind in self.items and verb == "update":
            message.pop("type")
            object_id = message.pop(f"{kind}_id", None)
            for index, item in enumerate(self.items[kind]):
                if item.get("id") == object_id:
                    updated = {"id": object_id, **message, **copy.deepcopy(self.coerce)}
                    self.items[kind][index] = updated
                    return copy.deepcopy(updated)
            raise HomeAssistantApiError(details={"provider_response_received": True})
        raise AssertionError(f"unreviewed websocket command: {message.get('type')}")


CONFIG_CHECK = ("POST", "/config/core/check_config")


class ConfigCheckRest:
    """REST answers only Home Assistant's configuration check.

    A storage-helper edit inherits the helper strategies' configuration-check
    gate (``requires_configuration_check``), as input_boolean does; its write
    and readback use the websocket only.
    """

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.validation_result: Any = {"result": "valid", "errors": None}
        # HAMCP-603: an input_text update also reads the runtime state through
        # GET /states/<id>; the websocket fake supplies the stored item.
        self.state_source: Any = None

    def _input_text_state(self, path: str) -> dict[str, Any] | None:
        prefix = "/states/input_text."
        if self.state_source is None or not path.startswith(prefix):
            return None
        item = self.state_source.stored("input_text", path[len(prefix):])
        if item is None:
            return None
        initial = item.get("initial")
        value = initial if isinstance(initial, str) and initial else "a" * max(
            int(item.get("min") or 0), 1
        )
        return {"entity_id": path[len("/states/"):], "state": value}

    async def request(self, method: str, path: str, **_: Any) -> Any:
        require_core_authority(self, method, str(path))
        self.requests.append((method, str(path)))
        if (method, str(path)) == CONFIG_CHECK:
            return copy.deepcopy(self.validation_result)
        if method == "GET" and (state := self._input_text_state(str(path))) is not None:
            return state
        raise AssertionError(f"unreviewed REST request: {method} {path}")


class StorageHelperServiceTestCase(unittest.IsolatedAsyncioTestCase):
    """Real service, F3 runtime, gateway and approval page; synthetic Core."""

    core_admits = True

    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ws = SyntheticStorageHelperWebSocket()
        self.rest = ConfigCheckRest()
        self.rest.state_source = self.ws
        self.gateway = resources.ConfigurationResourceGateway(
            self.rest,  # type: ignore[arg-type]
            self.ws,  # type: ignore[arg-type]
        )
        self.clock = [datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)]
        self.repository = ChangePlanRepository(self.root / "plans")
        self.audit_path = self.root / "audit.jsonl"
        self.service = governance_service.ChangeGovernanceService(
            self.repository,
            self.gateway,
            AuditLogger(str(self.audit_path), "hamcp346-synthetic-audit"),
            now=lambda: self.clock[0],
            sensitive_values=(KNOWN_SECRET,),
        )
        self.core = StorageHelperCore(
            StorageHelperCore.GATED if self.core_admits else ()
        )
        self.runtime = F3RuntimeIntegration(
            service=self.service,
            storage_root=str(self.root / "plans"),
            configuration_gateway=self.gateway,
            backup_gateway=None,
            lifecycle_gateway=None,
            provider_identity_reader=_provider_identity,
            retention_days=90,
            core_runtime=self.core,
        )
        self.service.f3_runtime = self.runtime
        await self.runtime.recover_once("startup")
        self.assertEqual([], self.runtime.readiness_state()["faults"])
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        self.telemetry, self.context = begin_request("hamcp346-request")
        self.telemetry.caller_id = "hamcp346-mcp-caller"

    async def asyncTearDown(self) -> None:
        end_request(self.context)
        self.temp.cleanup()

    def store(self, kind: str, **changes: Any) -> dict[str, Any]:
        item = _stored(kind, **changes)
        self.ws.store(kind, item)
        return item

    def forget(self) -> None:
        """Clear the recorders, so a test sees only what follows."""

        self.ws.commands.clear()
        self.rest.requests.clear()
        self.core.planning_leases.clear()
        self.core.f3_leases.clear()
        self.core.route_queries.clear()

    @staticmethod
    def operation(kind: str, proposed: Any, **extra: Any) -> dict[str, Any]:
        return {
            "operation_id": "update_helper",
            "resource_type": "helper",
            "helper_type": kind,
            "action": "update",
            "target_id": _target(kind),
            "depends_on": [],
            "proposed_config": copy.deepcopy(proposed),
            **extra,
        }

    async def plan(self, *operations: dict[str, Any]) -> dict[str, Any]:
        return await self.service.create_configuration_plan(
            title="Synthetic helper settings edit",
            description="HAMCP-346 synthetic storage-helper fixture",
            operations=list(operations),
        )

    async def approve(self, created: dict[str, Any]) -> tuple[dict[str, Any], str]:
        pending = self.service.approve(created["plan_id"], created["plan_hash"])
        review, csrf = await self.service.issue_external_csrf(
            created["plan_id"], pending["challenge_id"]
        )
        page = approval_web._render_review("", review, csrf)
        granted = await self.service.decide_external_approval(
            plan_id=created["plan_id"],
            challenge_id=pending["challenge_id"],
            expected_plan_hash=created["plan_hash"],
            approval_kind=pending["approval_kind"],
            approval_action=pending["approval_action"],
            csrf_nonce=csrf,
            decision="approve",
            approver_principal="home_assistant_admin_ingress:hamcp346-reviewer",
        )
        self.assertEqual("approved", granted["status"], granted)
        return review, page

    async def apply(self, created: dict[str, Any]) -> dict[str, Any]:
        return await self.service.apply(created["plan_id"], created["plan_hash"])

    async def applied(self, kind: str, proposed: dict[str, Any]) -> dict[str, Any]:
        created = await self.plan(self.operation(kind, proposed))
        await self.approve(created)
        result = await self.apply(created)
        self.assertEqual("succeeded_verified", result["task_state"], result)
        return created

    async def undo_plan(self, created: dict[str, Any]) -> dict[str, Any]:
        undo = await self.service.rollback_change(created["plan_id"])
        self.assertEqual("rollback_plan_created", undo["status"], undo)
        return {
            "plan_id": undo["rollback_plan_id"],
            "plan_hash": undo["plan_hash"],
        }

    def updates(self, kind: str) -> list[dict[str, Any]]:
        return [
            command
            for command in self.ws.commands
            if command.get("type") == f"{kind}/update"
        ]

    def assert_only_lists(self, kind: str, *, updates: int = 0) -> None:
        """Every command was a bare list, except ``updates`` updates."""

        self.assertEqual(updates, len(self.updates(kind)), self.ws.commands)
        for command in self.ws.commands:
            if command.get("type") != f"{kind}/update":
                self.assertEqual({"type": f"{kind}/list"}, command)
        state_read = ("GET", f"/states/{kind}.synthetic_item")
        for request in self.rest.requests:
            # input_text edits also read the live state once (HAMCP-603 PR4).
            if kind == "input_text" and updates and request == state_read:
                continue
            self.assertEqual(CONFIG_CHECK, request)

    def persisted_text(self) -> str:
        paths = [path for path in (self.root / "plans").rglob("*") if path.is_file()]
        return "\n".join(path.read_text(encoding="utf-8") for path in paths)

    def audit_text(self) -> str:
        if not self.audit_path.exists():
            return ""
        return self.audit_path.read_text(encoding="utf-8")


class PlanGateTests(unittest.TestCase):
    """The six types are plannable for update only, through one profile."""

    def test_every_new_type_is_a_supported_helper_type(self) -> None:
        service = governance_service.ChangeGovernanceService
        self.assertEqual(
            frozenset(STORAGE_TYPES), governance_service.SUPPORTED_HELPER_TYPES
        )
        self.assertEqual(
            frozenset({"automation", "script", "helper"}),
            governance_service.SUPPORTED_CONFIGURATION_RESOURCES,
        )
        for kind in STORAGE_TYPES:
            self.assertEqual(kind, service._resolved_resource_type("helper", kind))
        # Schedule is increment 2, and an unknown type names the closed list.
        for kind in ("schedule", "input_unknown"):
            with self.subTest(kind=kind):
                with self.assertRaises(GovernanceError) as raised:
                    service._resolved_resource_type("helper", kind)
                self.assertEqual(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
                )
                self.assertEqual(
                    {"validation_errors": [ALL_HELPER_TYPES]},
                    raised.exception.details,
                )

    def test_a_new_type_has_an_update_identity_and_no_create_identity(self) -> None:
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.assertEqual(
                    f"update_{kind}_configuration",
                    f3_strategies.CAPABILITY_IDENTITIES[(kind, "update")],
                )
                self.assertNotIn(
                    (kind, "create"), f3_strategies.CAPABILITY_IDENTITIES
                )
                with self.assertRaises(ValueError) as raised:
                    f3_strategies.strategy_for(kind, "create")
                self.assertEqual(
                    "configuration capability is not reviewed",
                    str(raised.exception),
                )

    def test_each_update_identity_needs_only_the_new_profile(self) -> None:
        for kind in NEW_TYPES:
            identity = f"update_{kind}_configuration"
            with self.subTest(kind=kind):
                requirements = f3_requirements(
                    types.SimpleNamespace(capability_id=identity, operation=identity)
                )
                self.assertIn(PROFILE, requirements)
                self.assertNotIn(GOVERNED, requirements)
        for kind in EXISTING_TYPES:
            identity = f"update_{kind}_configuration"
            with self.subTest(kind=kind):
                requirements = f3_requirements(
                    types.SimpleNamespace(capability_id=identity, operation=identity)
                )
                self.assertNotIn(PROFILE, requirements)



# Computed from this branch's compiled contract.  A change to the contract
# text moves it and must be re-reported for signing (HAMCP-552).
PINNED_FINGERPRINT = (
    "sha256:81c8d57987a316615f3b1dcab993df88431348cd43d4b4107ffb460d589b80f1"
)


class ProfileContractTests(unittest.TestCase):
    """The new profile is runtime-only, dormant, and pinned in full."""

    def test_profile_is_runtime_only_and_never_compiled_authority(self) -> None:
        from ha_mcp_engineering.ha_core_readmission import profiles as core_profiles
        from ha_mcp_engineering.ha_core_readmission.models import CoreCapabilityClass
        from ha_mcp_engineering.ha_core_readmission.routes import (
            F3_ENTRY_ADMISSION_PROFILES,
        )

        (profile,) = core_profiles.CORE_STORAGE_HELPER_CONFIGURATION_PROFILES
        self.assertEqual(PROFILE, profile.capability_id)
        self.assertEqual(
            "core_storage_collection_helper_configuration_operation_v1",
            profile.to_mapping()["profile_id"],
        )
        self.assertIs(
            CoreCapabilityClass.STORAGE_COLLECTION_HELPER_CONFIGURATION_OPERATION,
            profile.capability_class,
        )
        self.assertTrue(profile.capability_class.mutation_capable)
        self.assertEqual(PINNED_FINGERPRINT, profile.contract_fingerprint)
        self.assertIn(
            PROFILE,
            {p.capability_id for p in core_profiles.CORE_RUNTIME_CAPABILITY_PROFILES},
        )
        self.assertNotIn(
            PROFILE, {p.capability_id for p in core_profiles.CORE_CAPABILITY_PROFILES}
        )
        self.assertIn(PROFILE, F3_ENTRY_ADMISSION_PROFILES)
        # Never compiled exact authority on any supported Core: signing only.
        for version, _commit, _digest in core_profiles.SUPPORTED_CORE_RELEASES:
            with self.subTest(version=version):
                self.assertNotIn(
                    PROFILE,
                    {
                        item.capability_ids[0]
                        for item in core_profiles.compiled_exact_authority(version)
                    },
                )

    def test_no_existing_fingerprint_changes(self) -> None:
        from ha_mcp_engineering.ha_core_readmission import profiles as core_profiles

        others = [
            p
            for p in core_profiles.CORE_RUNTIME_CAPABILITY_PROFILES
            if p.capability_id != PROFILE
        ]
        self.assertEqual(
            len(core_profiles.CORE_RUNTIME_CAPABILITY_PROFILES) - 1, len(others)
        )
        self.assertNotIn(PINNED_FINGERPRINT, {p.contract_fingerprint for p in others})


class ForwardAdapterTests(unittest.IsolatedAsyncioTestCase):
    """A forward update has no executable rollback; undo is its own plan."""

    async def test_a_forward_update_has_no_executable_rollback(self) -> None:
        from tests import f3_configuration_fixtures as fixtures

        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                gateway = fixtures.SyntheticConfigurationGateway()
                adapter = fixtures.adapter_for(kind, "update", gateway)
                with mock.patch.object(fixtures, "target_id", _target):
                    proposal = fixtures.proposal_for(
                        kind,
                        "update",
                        current_config=_stored(kind),
                        proposed_config=_full(kind, **EDITS[kind]),
                    )
                prepared = await adapter.prepare(proposal)
                self.assertFalse(adapter.capabilities.rollback_supported)
                self.assertFalse(prepared.rollback_available)
                rollback = await adapter.prepare_rollback(
                    prepared,
                    expected_current_fingerprint=prepared.normalized_proposed_hash,
                )
                self.assertIsNone(rollback)
                self.assertEqual(0, gateway.counters.dispatches)
                self.assertEqual(0, gateway.counters.simulated_mutations)

class UnadmittedPlanTests(StorageHelperServiceTestCase):
    """Until a signed registry names the profile, nothing is read or stored."""

    core_admits = False

    async def test_every_new_type_refuses_pending_signed_registry_admission(self):
        persisted = self.persisted_text()
        for kind in NEW_TYPES:
            self.store(kind)
            proposals = (_full(kind, **EDITS[kind]), _full(kind))
            for proposed in proposals:
                with self.subTest(kind=kind, proposed=proposed):
                    with self.assertRaises(GovernanceError) as raised:
                        await self.plan(self.operation(kind, proposed))
                    self.assertEqual(
                        ErrorCode.PROVIDER_UNAVAILABLE, raised.exception.code
                    )
                    self.assertEqual(_pending(kind), raised.exception.details)
        self.assertEqual([], self.ws.commands)
        self.assertEqual([], self.core.planning_leases)
        self.assertEqual([], self.core.f3_leases)
        self.assertEqual([], self.rest.requests)
        self.assertEqual([], self.repository.list())
        self.assertEqual(persisted, self.persisted_text())

    async def test_a_create_a_mixed_plan_and_a_bad_target_refuse_the_same_way(self):
        # Admission is checked before the single-operation, create and target
        # checks, so an unadmitted request learns nothing else.
        self.store("timer")
        self.store("input_boolean")
        cases = (
            [self.operation("timer", _full("timer"), action="create")],
            [
                self.operation("timer", _full("timer")),
                dict(
                    self.operation("input_boolean", _full("input_boolean")),
                    operation_id="update_flag",
                ),
            ],
            [self.operation("timer", _full("timer"), target_id="")],
            [
                self.operation("timer", _full("timer")),
                dict(
                    self.operation("counter", _full("counter")),
                    operation_id="update_count",
                ),
            ],
        )
        for operations in cases:
            with self.subTest(operations=operations):
                with self.assertRaises(GovernanceError) as raised:
                    await self.plan(*operations)
                self.assertEqual(
                    ErrorCode.PROVIDER_UNAVAILABLE, raised.exception.code
                )
                self.assertEqual(PENDING, raised.exception.details["reason_code"])
        self.assertEqual([], self.ws.commands)
        self.assertEqual([], self.core.planning_leases)
        self.assertEqual([], self.repository.list())

    async def test_an_existing_type_is_still_plannable(self):
        # The gate names only the new types.
        self.store("input_boolean")
        proposed = _full("input_boolean", icon="mdi:flag")

        created = await self.plan(self.operation("input_boolean", proposed))

        self.assertEqual(1, len(self.repository.list()))
        self.assertTrue(created["plan_id"])
        self.assert_only_lists("input_boolean")


class AdmittedEditTests(StorageHelperServiceTestCase):
    """Plan, approve, apply and exact readback, one update and nothing else."""

    async def test_each_new_type_edit_applies_and_reads_back_exactly(self):
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.store(kind)
                self.forget()
                proposed = _full(kind, **EDITS[kind])

                created = await self.plan(self.operation(kind, proposed))
                self.assertEqual([_lease(kind)], self.core.planning_leases)
                plan = self.service._load(created["plan_id"])
                operation = plan.operations[0]
                self.assertEqual(kind, operation.helper_type)
                self.assertEqual("update", operation.action)
                self.assertEqual(_edit_lines(kind), operation.risk.warnings)
                # The plan-level list is the sorted, de-duplicated union.
                self.assertEqual(
                    sorted(f"update_helper: {line}" for line in _edit_lines(kind)),
                    plan.warnings,
                )

                review, page = await self.approve(created)
                self.assertEqual(plan.warnings, review["warnings"])
                self.assertIn(APPROVE_BUTTON, page)
                result = await self.apply(created)

                self.assertEqual("succeeded_verified", result["task_state"], result)
                self.assertEqual(
                    [
                        {
                            "type": f"{kind}/update",
                            f"{kind}_id": ITEM_ID,
                            **proposed,
                        }
                    ],
                    self.updates(kind),
                )
                self.assert_only_lists(kind, updates=1)
                self.assertEqual({"id": ITEM_ID, **proposed}, self.ws.stored(kind))
                self.assertTrue(self.core.f3_leases)
                for requirements in self.core.f3_leases:
                    self.assertIn(PROFILE, requirements)
                    self.assertNotIn(GOVERNED, requirements)
                self.assertEqual([_lease(kind)], self.core.planning_leases)

    async def test_e034_a_timer_icon_only_edit_is_plannable_and_applies(self):
        # Design E034: an icon-only edit of a timer keeps every other stored
        # field, and shows no consequence line.
        self.store("timer")
        proposed = _full("timer", icon="mdi:timer-sand")

        await self.applied("timer", proposed)

        self.assertEqual({"id": ITEM_ID, **proposed}, self.ws.stored("timer"))
        self.assert_only_lists("timer", updates=1)

    async def test_clearing_initial_applies_for_three_types(self):
        for kind in ("input_select", "input_text", "input_boolean"):
            with self.subTest(kind=kind):
                self.store(kind)
                self.forget()
                proposed = _bare(kind)

                created = await self.applied(kind, proposed)

                plan = self.service._load(created["plan_id"])
                self.assertNotIn(
                    _initial_line(kind), plan.operations[0].risk.warnings
                )
                self.assertEqual({"id": ITEM_ID, **proposed}, self.ws.stored(kind))
                self.assertNotIn("initial", self.updates(kind)[0])
                self.assert_only_lists(kind, updates=1)


class UndoFlowTests(StorageHelperServiceTestCase):
    """Undo restores the captured item, under the new profile's own lease."""

    async def test_each_new_type_undo_restores_the_captured_item(self):
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                before = self.store(kind)
                created = await self.applied(kind, _full(kind, **EDITS[kind]))
                self.forget()

                undo = await self.undo_plan(created)

                undo_plan = self.service._load(undo["plan_id"])
                restore = undo_plan.operations[0].proposed_config
                self.assertNotIn("id", restore)
                self.assertEqual(_full(kind), restore)
                await self.approve(undo)
                result = await self.apply(undo)
                self.assertEqual("succeeded_verified", result["task_state"], result)
                self.assertEqual(before, self.ws.stored(kind))
                self.assertEqual(
                    [{"type": f"{kind}/update", f"{kind}_id": ITEM_ID, **restore}],
                    self.updates(kind),
                )
                self.assert_only_lists(kind, updates=1)

    async def test_admitted_timer_undo_holds_exact_target_new_profile_lease(self):
        self.store("timer")
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))
        self.forget()

        undo = await self.service.rollback_change(created["plan_id"])

        self.assertEqual("rollback_plan_created", undo["status"])
        self.assertEqual([_lease("timer")], self.core.planning_leases)
        for requirements, _ in self.core.planning_leases:
            self.assertNotIn(GENERIC_ROLLBACK[0], requirements)
        restore = self.service._load(undo["rollback_plan_id"]).operations[0]
        self.assertNotIn("id", restore.proposed_config)
        self.assertEqual(_full("timer"), restore.proposed_config)
        self.assertFalse(undo["provider_dispatch_occurred"])
        self.assertEqual(0, len(self.updates("timer")))

    async def test_unadmitted_timer_undo_refuses_before_list(self):
        self.store("timer")
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))
        plans = len(self.repository.list())
        self.core.withdraw()
        self.forget()

        with self.assertRaises(GovernanceError) as raised:
            await self.service.rollback_change(created["plan_id"])

        self.assertEqual(ErrorCode.PROVIDER_UNAVAILABLE, raised.exception.code)
        self.assertEqual(PENDING, raised.exception.details["reason_code"])
        self.assertEqual(_pending("timer"), raised.exception.details)
        self.assertEqual([], self.ws.commands)
        self.assertEqual([], self.core.planning_leases)
        self.assertEqual(plans, len(self.repository.list()))

    async def test_timer_undo_rechecks_its_lease_before_persisting(self):
        self.store("timer")
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))
        plans = len(self.repository.list())
        self.forget()
        read = self.service._read_configuration_resource

        async def read_then_withdraw(*args: Any, **kwargs: Any) -> Any:
            current = await read(*args, **kwargs)
            self.core.withdraw()
            return current

        with mock.patch.object(
            self.service, "_read_configuration_resource", read_then_withdraw
        ):
            with self.assertRaises(GovernanceError) as raised:
                await self.service.rollback_change(created["plan_id"])

        self.assertEqual(ErrorCode.PROVIDER_UNAVAILABLE, raised.exception.code)
        self.assertEqual(STALE, raised.exception.details["reason_code"])
        self.assertFalse(raised.exception.details["plan_created"])
        self.assertEqual([_lease("timer")], self.core.planning_leases)
        self.assertEqual([{"type": "timer/list"}], self.ws.commands)
        self.assertEqual(plans, len(self.repository.list()))
        self.assertEqual(0, len(self.updates("timer")))

    async def test_existing_helper_undo_keeps_generic_lease(self):
        before = self.store("input_boolean")
        created = await self.applied(
            "input_boolean", _full("input_boolean", icon="mdi:flag")
        )
        self.forget()

        undo = await self.undo_plan(created)

        self.assertEqual([(GENERIC_ROLLBACK, None)], self.core.planning_leases)
        restore = self.service._load(undo["plan_id"]).operations[0]
        self.assertNotIn("id", restore.proposed_config)
        self.assertEqual(_full("input_boolean"), restore.proposed_config)
        await self.approve(undo)
        result = await self.apply(undo)
        self.assertEqual("succeeded_verified", result["task_state"], result)
        self.assertEqual(before, self.ws.stored("input_boolean"))


UNREADABLE_DATETIME = "20260102T030405"
OTHER_UNREADABLE_DATETIME = "20260203T040506"
PERSISTENCE_REFUSAL = (
    "The current resource contains prohibited sensitive data and cannot "
    "be persisted in a configuration plan."
)


def _rule_line(kind: str, fields: str, note: str, rule: str) -> str:
    return f"{kind} {fields}: {note} (rule {rule})."


KEPT_NOTE = "kept as stored; outside Engineering's rule for new values"
RESTORED_NOTE = (
    "restored as previously stored; outside Engineering's rule for new values"
)
DATETIME_FIELDS = "has_date, has_time, initial"
DATETIME_RULE = "input_datetime_initial_readable"


class AdmittedRefusalTests(StorageHelperServiceTestCase):
    """What an admitted Core still refuses, and how early."""

    async def assert_refused(
        self, operations: list[dict[str, Any]], errors: list[str]
    ) -> GovernanceError:
        with self.assertRaises(GovernanceError) as raised:
            await self.plan(*operations)
        self.assertEqual(
            ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
        )
        self.assertEqual(errors, raised.exception.details["validation_errors"])
        self.assertEqual([], self.repository.list())
        self.assertEqual(0, len(self.updates(operations[0]["helper_type"])))
        return raised.exception

    async def test_a_create_is_refused_before_any_read(self):
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.forget()
                await self.assert_refused(
                    [self.operation(kind, _full(kind), action="create")],
                    [
                        governance_service.STORAGE_HELPER_CREATE_ERROR.format(
                            operation_id="update_helper", helper_type=kind
                        )
                    ],
                )
                self.assertEqual([], self.ws.commands)

    async def test_a_second_operation_is_refused_before_any_read(self):
        self.store("timer")
        self.store("counter")
        self.store("input_boolean")
        single = governance_service.STORAGE_HELPER_SINGLE_OPERATION_ERROR
        for other in ("input_boolean", "counter", "timer"):
            # The error names the first, by name, of the plan's new types.
            first = sorted({"timer", other} & set(NEW_TYPES))[0]
            with self.subTest(other=other):
                self.forget()
                second = dict(
                    self.operation(other, _full(other)),
                    operation_id="update_second",
                )
                if other == "timer":
                    second["target_id"] = "timer.synthetic_second"
                await self.assert_refused(
                    [self.operation("timer", _full("timer")), second],
                    [single.format(helper_type=first)],
                )
                self.assertEqual([], self.ws.commands)
                self.assertEqual([], self.core.planning_leases)

    async def test_the_internal_builder_refuses_a_second_operation_too(self):
        # Defense in depth behind the public gate (section 5.3).
        self.store("timer")
        self.store("input_boolean")
        operations = [
            self.operation("timer", _full("timer", **EDITS["timer"])),
            dict(
                self.operation("input_boolean", _full("input_boolean")),
                operation_id="update_flag",
            ),
        ]

        with self.assertRaises(GovernanceError) as raised:
            await self.service._create_configuration_plan(
                title="Synthetic helper settings edit",
                description="HAMCP-346 synthetic storage-helper fixture",
                operations=operations,
                _before_persist=lambda: None,
            )

        self.assertEqual(
            [
                governance_service.STORAGE_HELPER_SINGLE_OPERATION_ERROR.format(
                    helper_type="timer"
                )
            ],
            raised.exception.details["validation_errors"],
        )
        self.assertEqual([], self.ws.commands)
        self.assertEqual([], self.repository.list())

    async def test_the_internal_builder_keeps_the_restore_to_its_own_type(self):
        self.store("timer")
        self.store("input_boolean")
        for kind, restore in (
            ("input_boolean", _full("input_boolean")),
            ("timer", "not a mapping"),
        ):
            with self.subTest(kind=kind):
                self.forget()
                with self.assertRaises(GovernanceError) as raised:
                    await self.service._create_configuration_plan(
                        title="Synthetic helper settings edit",
                        description="HAMCP-346 synthetic storage-helper fixture",
                        operations=[self.operation(kind, _full(kind))],
                        _storage_helper_restore=restore,
                        _storage_helper_restore_fingerprint="synthetic-fingerprint",
                        _before_persist=lambda: None,
                    )
                self.assertEqual(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    raised.exception.code,
                )
                self.assertEqual([], self.ws.commands)
                self.assertEqual([], self.repository.list())

    async def stored_fingerprint(self, kind: str) -> str:
        current = await self.service._read_configuration_resource(
            kind, _target(kind)
        )
        self.forget()
        return resources.resource_fingerprint(kind, current)

    async def test_the_internal_builder_restores_only_the_captured_item(self):
        self.store("timer")
        fingerprint = await self.stored_fingerprint("timer")
        with self.assertRaises(GovernanceError) as raised:
            await self.service._create_configuration_plan(
                title="Synthetic helper settings edit",
                description="HAMCP-346 synthetic storage-helper fixture",
                operations=[self.operation("timer", _full("timer", **EDITS["timer"]))],
                _storage_helper_restore=_full("timer"),
                _storage_helper_restore_fingerprint=fingerprint,
                _before_persist=lambda: None,
            )

        self.assertEqual(
            ["The undo proposal does not match the captured item."],
            raised.exception.details["validation_errors"],
        )
        self.assertEqual([], self.repository.list())

    async def test_the_internal_builder_binds_a_restore_to_its_fingerprint(self):
        # Codex r1 R1: a restore and its checked fingerprint come together,
        # and an incomplete or malformed pair is refused before any read.
        self.store("timer")
        restore = _stored("timer")
        for name, extra in (
            ("restore without fingerprint", {"_storage_helper_restore": restore}),
            (
                "fingerprint without restore",
                {"_storage_helper_restore_fingerprint": "synthetic-fingerprint"},
            ),
            (
                "fingerprint not a string",
                {
                    "_storage_helper_restore": restore,
                    "_storage_helper_restore_fingerprint": 346,
                },
            ),
        ):
            with self.subTest(name):
                self.forget()
                with self.assertRaises(GovernanceError) as raised:
                    await self.service._create_configuration_plan(
                        title="Synthetic helper settings edit",
                        description="HAMCP-346 synthetic storage-helper fixture",
                        operations=[self.operation("timer", _full("timer"))],
                        _before_persist=lambda: None,
                        **extra,
                    )
                self.assertEqual(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    raised.exception.code,
                )
                self.assertEqual([], self.ws.commands)
                self.assertEqual([], self.repository.list())
        with self.subTest("fingerprint beside an existing type"):
            self.store("input_boolean")
            self.forget()
            with self.assertRaises(GovernanceError) as raised:
                await self.service._create_configuration_plan(
                    title="Synthetic helper settings edit",
                    description="HAMCP-346 synthetic storage-helper fixture",
                    operations=[
                        self.operation("input_boolean", _full("input_boolean"))
                    ],
                    _storage_helper_restore_fingerprint="synthetic-fingerprint",
                    _before_persist=lambda: None,
                )
            self.assertEqual(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
            )
            self.assertEqual([], self.ws.commands)
            self.assertEqual([], self.repository.list())

    async def test_the_internal_builder_refuses_a_restore_over_another_state(self):
        # Codex r1 R1: the builder's own read must be the state the undo
        # branch checked; otherwise the plan would restore over a change it
        # never showed.
        self.store("timer")
        fingerprint = await self.stored_fingerprint("timer")
        restore = _stored("timer")
        for name, change in (
            ("edited", lambda: self.store("timer", name="Synthetic edited")),
            ("removed", lambda: self.ws.items["timer"].clear()),
        ):
            with self.subTest(name):
                change()
                self.forget()
                with self.assertRaises(GovernanceError) as raised:
                    await self.service._create_configuration_plan(
                        title="Synthetic helper settings edit",
                        description="HAMCP-346 synthetic storage-helper fixture",
                        operations=[self.operation("timer", _full("timer"))],
                        _storage_helper_restore=restore,
                        _storage_helper_restore_fingerprint=fingerprint,
                        _before_persist=lambda: None,
                    )
                self.assertEqual(
                    ErrorCode.CONFIGURATION_CONFLICT, raised.exception.code
                )
                self.assertEqual(
                    {"resource_id": _target("timer"), "operation_id": "update_helper"},
                    raised.exception.details,
                )
                self.assertEqual([{"type": "timer/list"}], self.ws.commands)
                self.assertEqual([], self.repository.list())
                self.store("timer")

    async def test_an_empty_target_is_refused_before_any_lease(self):
        self.store("timer")

        await self.assert_refused(
            [self.operation("timer", _full("timer"), target_id="")],
            ["target_id must be a non-empty string"],
        )

        self.assertEqual([], self.ws.commands)
        self.assertEqual([], self.core.planning_leases)

    async def test_a_renamed_helper_fails_closed_after_one_list(self):
        # J-7: the entity id names an item the store no longer lists.
        self.ws.store("timer", {"id": "synthetic_renamed", **_full("timer")})

        await self.assert_refused(
            [self.operation("timer", _full("timer", **EDITS["timer"]))],
            [governance_service.STORAGE_HELPER_NOT_FOUND_ERROR],
        )

        self.assertEqual([{"type": "timer/list"}], self.ws.commands)

    async def test_a_stored_known_secret_refuses_the_plan_after_one_list(self):
        # The harness configures this value as a known secret; it is synthetic.
        self.store("timer", name=f"Synthetic timer {KNOWN_SECRET}")

        refused = await self.assert_refused(
            [self.operation("timer", _full("timer", **EDITS["timer"]))],
            [PERSISTENCE_REFUSAL],
        )

        self.assertEqual([{"type": "timer/list"}], self.ws.commands)
        self.assertNotIn(KNOWN_SECRET, self.persisted_text())
        self.assertNotIn(KNOWN_SECRET, json.dumps(refused.details, sort_keys=True))

    async def test_a_stricter_refusal_stops_the_plan_after_its_read(self):
        self.store("timer")
        proposed = _full("timer", duration="50000001:00:00")
        errors, _, _ = resources.storage_helper_stricter_findings(
            "timer", proposed, _stored("timer")
        )
        self.assertEqual(1, len(errors))

        await self.assert_refused([self.operation("timer", proposed)], errors)

        self.assertEqual([{"type": "timer/list"}], self.ws.commands)

    async def test_a_warning_reaches_the_plan_after_the_disclosures(self):
        self.store("timer")
        proposed = _full("timer", duration="100000:00:00")

        created = await self.plan(self.operation("timer", proposed))

        operation = self.service._load(created["plan_id"]).operations[0]
        self.assertEqual(
            [
                DISCLOSURE["timer_duration"],
                "timer duration is about 11 years: once started, the timer "
                "runs that long before it finishes.",
            ],
            operation.risk.warnings,
        )


class CarryOverTests(StorageHelperServiceTestCase):
    """A stored value outside a stricter rule is kept, never re-judged."""

    async def test_an_unreadable_stored_initial_is_kept_on_an_icon_edit(self):
        self.store("input_datetime", initial=UNREADABLE_DATETIME)
        proposed = _full(
            "input_datetime", initial=UNREADABLE_DATETIME, icon="mdi:calendar-edit"
        )

        created = await self.applied("input_datetime", proposed)

        operation = self.service._load(created["plan_id"]).operations[0]
        self.assertEqual(
            [
                _initial_line("input_datetime"),
                _rule_line(
                    "input_datetime", DATETIME_FIELDS, KEPT_NOTE, DATETIME_RULE
                ),
            ],
            operation.risk.warnings,
        )
        self.assertEqual(
            {"id": ITEM_ID, **proposed}, self.ws.stored("input_datetime")
        )

    async def test_a_different_unreadable_initial_is_refused(self):
        self.store("input_datetime", initial=UNREADABLE_DATETIME)
        proposed = _full("input_datetime", initial=OTHER_UNREADABLE_DATETIME)

        with self.assertRaises(GovernanceError) as raised:
            await self.plan(self.operation("input_datetime", proposed))

        self.assertEqual(
            ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
        )
        self.assertIn(
            f"rule {DATETIME_RULE} for new values",
            raised.exception.details["validation_errors"][0],
        )
        self.assertEqual([{"type": "input_datetime/list"}], self.ws.commands)
        self.assertEqual([], self.repository.list())

    async def test_a_long_stored_name_is_kept_without_a_warning(self):
        long_name = "Synthetic timer " + "x" * 250
        self.store("timer", name=long_name)
        warning = (
            "timer name is longer than 255 characters: it may not fit in "
            "lists, pickers or the approval page."
        )

        kept = await self.plan(
            self.operation("timer", _full("timer", name=long_name, icon="mdi:t"))
        )
        renamed = await self.plan(
            dict(
                self.operation("timer", _full("timer", name=long_name + "y")),
            )
        )

        kept_warnings = self.service._load(kept["plan_id"]).operations[0]
        self.assertEqual([], kept_warnings.risk.warnings)
        renamed_warnings = self.service._load(renamed["plan_id"]).operations[0]
        self.assertEqual([warning], renamed_warnings.risk.warnings)


class UndoEdgeTests(StorageHelperServiceTestCase):
    """C1, C2 and the undo refusals."""

    async def test_undo_availability_reads_as_for_existing_helpers(self):
        # The architect's live observation on input_boolean: unavailable
        # before apply, available after.  The new types share that rule.
        for kind in NEW_TYPES + EXISTING_TYPES:
            with self.subTest(kind=kind):
                self.store(kind)
                self.forget()
                edit = EDITS.get(kind, {"icon": "mdi:synthetic-edit"})
                created = await self.plan(self.operation(kind, _full(kind, **edit)))
                before = self.service._load(created["plan_id"]).rollback
                self.assertEqual(
                    (False, "unavailable_for_configuration_plan"),
                    (before.available, before.status),
                )
                await self.approve(created)
                result = await self.apply(created)
                self.assertEqual("succeeded_verified", result["task_state"], result)

                after = self.service._load(created["plan_id"]).rollback
                self.assertEqual(
                    (True, "available_pending_current_state_check"),
                    (after.available, after.status),
                )

    async def test_c1_an_unreadable_initial_is_restored_with_its_note(self):
        before = self.store("input_datetime", initial=UNREADABLE_DATETIME)
        created = await self.applied(
            "input_datetime", _full("input_datetime", **EDITS["input_datetime"])
        )
        self.forget()

        undo = await self.undo_plan(created)

        restore = self.service._load(undo["plan_id"]).operations[0]
        self.assertEqual(UNREADABLE_DATETIME, restore.proposed_config["initial"])
        self.assertEqual(
            [
                _initial_line("input_datetime"),
                _rule_line(
                    "input_datetime", DATETIME_FIELDS, RESTORED_NOTE, DATETIME_RULE
                ),
            ],
            restore.risk.warnings,
        )
        await self.approve(undo)
        result = await self.apply(undo)
        self.assertEqual("succeeded_verified", result["task_state"], result)
        self.assertEqual(before, self.ws.stored("input_datetime"))

    async def test_c2_a_field_never_stored_is_restored_at_core_default(self):
        before = self.store("timer")
        del before["restore"]
        self.ws.store("timer", before)
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))
        self.forget()

        undo = await self.undo_plan(created)

        restore = self.service._load(undo["plan_id"]).operations[0]
        self.assertFalse(restore.proposed_config["restore"])
        self.assertEqual(
            [
                governance_service.STORAGE_HELPER_FILLED_DEFAULT_DISCLOSURE.format(
                    helper_type="timer", field="restore"
                )
            ],
            restore.risk.warnings,
        )
        await self.approve(undo)
        result = await self.apply(undo)
        self.assertEqual("succeeded_verified", result["task_state"], result)
        self.assertEqual({**before, "restore": False}, self.ws.stored("timer"))

    async def test_an_outside_edit_makes_the_undo_unavailable(self):
        self.store("timer")
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))
        plans = len(self.repository.list())
        self.ws.store("timer", _stored("timer", name="Synthetic edited elsewhere"))
        self.forget()

        with self.assertRaises(GovernanceError) as raised:
            await self.service.rollback_change(created["plan_id"])

        self.assertEqual(ErrorCode.ROLLBACK_NOT_AVAILABLE, raised.exception.code)
        self.assertEqual(plans, len(self.repository.list()))
        self.assertEqual([{"type": "timer/list"}], self.ws.commands)

    async def test_a_change_between_the_undo_reads_makes_no_plan(self):
        # Codex r1 R1: the undo checks the applied state, then the plan
        # builder reads the item again.  A change between the two reads is a
        # conflict: no undo plan is made and nothing is sent.
        read = self.service._read_configuration_resource
        for kind in NEW_TYPES:
            for name, change in (
                (
                    "edited",
                    lambda kind=kind: self.ws.store(
                        kind, _stored(kind, name="Synthetic edited between reads")
                    ),
                ),
                ("removed", lambda kind=kind: self.ws.items[kind].clear()),
            ):
                with self.subTest(kind=kind, change=name):
                    self.store(kind)
                    created = await self.applied(kind, _full(kind, **EDITS[kind]))
                    plans = len(self.repository.list())
                    before = self.service._load(created["plan_id"]).rollback
                    reads = 0

                    async def racing_read(*args: Any, **kwargs: Any) -> Any:
                        nonlocal reads
                        reads += 1
                        if reads == 2:
                            change()
                        return await read(*args, **kwargs)

                    self.forget()
                    with mock.patch.object(
                        self.service, "_read_configuration_resource", racing_read
                    ):
                        with self.assertRaises(GovernanceError) as raised:
                            await self.service.rollback_change(created["plan_id"])

                    self.assertEqual(
                        ErrorCode.CONFIGURATION_CONFLICT, raised.exception.code
                    )
                    self.assertEqual(2, reads)
                    self.assertEqual(plans, len(self.repository.list()))
                    self.assert_only_lists(kind)
                    after = self.service._load(created["plan_id"]).rollback
                    self.assertEqual(
                        (before.available, before.status),
                        (after.available, after.status),
                    )
                    if name == "edited":
                        self.assertEqual(
                            _stored(kind, name="Synthetic edited between reads"),
                            self.ws.stored(kind),
                        )
                    else:
                        self.assertEqual([], self.ws.items[kind])

    async def test_an_unknown_captured_field_makes_the_undo_fail_closed(self):
        # The edit replaces the whole item, as Core's own update does, so a
        # stored field Engineering does not know is not kept, and the plan
        # warned of that.  Its undo would send that field back, which Core's
        # schema refuses, so the undo is refused after one read, names that
        # cause and sends nothing.
        self.store("input_button", synthetic_extra=1)
        proposed = _full("input_button", icon="mdi:b")
        created = await self.applied("input_button", proposed)
        self.assertEqual({"id": ITEM_ID, **proposed}, self.ws.stored("input_button"))
        plans = len(self.repository.list())
        self.forget()

        with self.assertRaises(GovernanceError) as raised:
            await self.service.rollback_change(created["plan_id"])

        self.assertEqual(
            ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
        )
        self.assertEqual(
            [
                "input_button config contains unsupported fields: synthetic_extra",
                resources.STORAGE_HELPER_UNRECOGNIZED_FIELD_UNDO.format(
                    fields="synthetic_extra"
                ),
            ],
            raised.exception.details["validation_errors"],
        )
        self.assertEqual([{"type": "input_button/list"}], self.ws.commands)
        self.assertEqual(plans, len(self.repository.list()))
        self.assertEqual({"id": ITEM_ID, **proposed}, self.ws.stored("input_button"))


class UndoGuardTests(StorageHelperServiceTestCase):
    """The new-type undo's own eligibility guards, before any read or lease.

    Plan creation allows one new-type operation per plan (section 5.7), so
    the multi-operation and mismatched-type cases are a stored plan the
    service would not create; the runtime refuses them anyway.
    """

    async def applied_timer(self) -> tuple[Any, Any]:
        self.store("timer")
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))
        self.forget()
        plan = self.service._load(created["plan_id"], f3_rollback_source=True)
        return plan, self.service.task_repository.get_for_plan(plan.plan_id)

    async def assert_refused_before_any_read(self, call: Any) -> None:
        plans = len(self.repository.list())
        with self.assertRaises(GovernanceError) as raised:
            await call
        self.assertEqual(ErrorCode.ROLLBACK_NOT_AVAILABLE, raised.exception.code)
        self.assertEqual([], self.ws.commands)
        self.assertEqual([], self.core.planning_leases)
        self.assertEqual(plans, len(self.repository.list()))

    def undo(self, plan: Any, task: Any, helper_type: str = "timer") -> Any:
        return self.runtime._create_storage_helper_rollback(
            plan, task, False, helper_type
        )

    async def test_an_undo_before_apply_is_refused_before_any_read(self):
        self.store("timer")
        created = await self.plan(
            self.operation("timer", _full("timer", **EDITS["timer"]))
        )
        self.forget()

        await self.assert_refused_before_any_read(
            self.service.rollback_change(created["plan_id"])
        )

    async def test_a_task_that_has_not_settled_is_refused(self):
        plan, task = await self.applied_timer()
        for state in (
            ExecutionTaskState.DISPATCHING,
            ExecutionTaskState.VERIFYING,
            ExecutionTaskState.FAILED_PRE_DISPATCH,
        ):
            with self.subTest(state=state):
                await self.assert_refused_before_any_read(
                    self.undo(plan, dataclasses.replace(task, state=state))
                )

    async def test_a_stored_plan_with_two_operations_is_refused(self):
        plan, task = await self.applied_timer()
        plan.operations = [plan.operations[0], copy.deepcopy(plan.operations[0])]

        await self.assert_refused_before_any_read(self.undo(plan, task))

    async def test_an_operation_that_is_not_that_types_update_is_refused(self):
        plan, task = await self.applied_timer()
        await self.assert_refused_before_any_read(self.undo(plan, task, "counter"))
        operation = plan.operations[0]
        for field, value in (
            ("action", "create"),
            ("resource_type", "script"),
            ("current_config", None),
        ):
            with self.subTest(field=field):
                plan.operations = [dataclasses.replace(operation, **{field: value})]
                await self.assert_refused_before_any_read(self.undo(plan, task))

    async def test_a_child_that_did_not_verify_is_refused(self):
        plan, task = await self.applied_timer()
        task = dataclasses.replace(task, state=ExecutionTaskState.MANUAL_REVIEW_REQUIRED)
        children = self.runtime.children
        original = children.get

        def unverified(child_id: str) -> Any:
            return dataclasses.replace(
                original(child_id), normalized_outcome="manual_review_required"
            )

        with mock.patch.object(children, "get", side_effect=unverified):
            await self.assert_refused_before_any_read(self.undo(plan, task))

    async def test_the_child_record_fingerprint_decides_current_state(self):
        # The verified child's resulting fingerprint, not the operation's
        # copy of it, is what the current item must still match.
        plan, task = await self.applied_timer()
        plans = len(self.repository.list())
        children = self.runtime.children
        original = children.get

        def elsewhere(child_id: str) -> Any:
            record = original(child_id)
            evidence = {
                **record.evidence,
                "resulting_state_fingerprint": "sha256:" + "0" * 64,
            }
            return dataclasses.replace(record, evidence=evidence)

        with mock.patch.object(children, "get", side_effect=elsewhere):
            with self.assertRaises(GovernanceError) as raised:
                await self.undo(plan, task)

        self.assertEqual(ErrorCode.ROLLBACK_NOT_AVAILABLE, raised.exception.code)
        self.assertEqual([_lease("timer")], self.core.planning_leases)
        self.assertEqual(plans, len(self.repository.list()))

    async def test_without_a_child_record_the_operation_status_decides(self):
        plan, task = await self.applied_timer()
        operation = plan.operations[0]
        self.assertEqual(
            StepExecutionStatus.APPLIED_VERIFIED, operation.execution_status
        )
        children = self.runtime.children
        with mock.patch.object(children, "declarations_for_task", return_value=()):
            plan.operations = [
                dataclasses.replace(
                    operation, execution_status=StepExecutionStatus.FAILED
                )
            ]
            await self.assert_refused_before_any_read(self.undo(plan, task))

            plan.operations = [operation]
            result = await self.undo(plan, task)

        self.assertEqual("rollback_plan_created", result["status"], result)
        self.assertEqual([_lease("timer")], self.core.planning_leases)

    async def test_the_source_plan_records_the_undo_plan(self):
        self.store("timer")
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))

        undo = await self.undo_plan(created)

        rollback = self.service._load(created["plan_id"]).rollback
        self.assertEqual(
            (True, "governed_plan_created", undo["plan_id"]),
            (rollback.available, rollback.status, rollback.request_id),
        )

    async def test_a_prohibited_undo_plan_is_reported_as_the_general_path_does(self):
        # A storage-helper plan never carries a bound retry proof, so, as on
        # the general undo path, the undo plan's policy class does not turn
        # the result into "rollback_unavailable"; approval refuses it later.
        self.store("timer")
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))
        service_type = type(self.service)
        real = service_type._configuration_risk

        def assess(*args, **kwargs):
            risk = real(*args, **kwargs)
            if args[4] == _full("timer"):
                # Only the undo proposal: an unbounded consequence is prohibited.
                risk.warnings.append("Synthetic effect could not be bounded structurally.")
                risk.apply_allowed = False
            return risk

        with mock.patch.object(
            service_type, "_configuration_risk", staticmethod(assess)
        ):
            undo = await self.service.rollback_change(created["plan_id"])
            undo_plan = self.service._load(undo["rollback_plan_id"])

        self.assertEqual("prohibited", undo_plan.policy_decision.policy_class.value)
        self.assertEqual("rollback_plan_created", undo["status"], undo)
        self.assertTrue(undo["approval_required"])
        rollback = self.service._load(created["plan_id"]).rollback
        self.assertEqual(
            (True, "governed_plan_created", undo["rollback_plan_id"]),
            (rollback.available, rollback.status, rollback.request_id),
        )

    async def test_an_applied_undo_can_itself_be_undone(self):
        # An applied undo is itself an ordinary source for the next undo.
        self.store("timer")
        created = await self.applied("timer", _full("timer", **EDITS["timer"]))
        undo = await self.undo_plan(created)
        await self.approve(undo)
        restored = await self.apply(undo)
        self.assertEqual("succeeded_verified", restored["task_state"], restored)

        redo = await self.service.rollback_change(undo["plan_id"])

        self.assertEqual("rollback_plan_created", redo["status"], redo)
        self.assertTrue(redo["approval_required"])
        rollback = self.service._load(undo["plan_id"]).rollback
        self.assertEqual(
            (True, "governed_plan_created", redo["rollback_plan_id"]),
            (rollback.available, rollback.status, rollback.request_id),
        )
        operation = self.service._load(redo["rollback_plan_id"]).operations[0]
        self.assertEqual(
            _full("timer", **EDITS["timer"]), operation.proposed_config
        )


class UnrecognizedFieldTests(StorageHelperServiceTestCase):
    """The architect's ruling: a stored field Engineering does not know.

    Core replaces the whole item, so an update drops such a field.  The
    plan names it, never its value, and its undo stays refused.
    """

    @staticmethod
    def line(fields: str) -> str:
        return resources.STORAGE_HELPER_UNRECOGNIZED_FIELD_WARNING.format(
            fields=fields
        )

    async def test_the_forward_plan_names_the_field_it_removes(self):
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.store(
                    kind, synthetic_extra=1, other_extra="synthetic-hidden-value"
                )
                self.forget()
                proposed = _full(kind, **EDITS[kind])

                created = await self.applied(kind, proposed)

                plan = self.service._load(created["plan_id"])
                warnings = plan.operations[0].risk.warnings
                expected = self.line("other_extra, synthetic_extra")
                self.assertEqual(1, warnings.count(expected))
                self.assertIn(f"update_helper: {expected}", plan.warnings)
                self.assertNotIn(
                    "synthetic-hidden-value", "\n".join(plan.warnings)
                )
                self.assertEqual({"id": ITEM_ID, **proposed}, self.ws.stored(kind))
                self.assert_only_lists(kind, updates=1)

    async def test_an_ordinary_item_gives_no_such_warning(self):
        prefix = self.line("").split("(", 1)[0]
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.store(kind)
                self.forget()
                created = await self.plan(
                    self.operation(kind, _full(kind, **EDITS[kind]))
                )
                warnings = self.service._load(created["plan_id"]).warnings
                self.assertEqual(
                    [], [line for line in warnings if prefix in line]
                )

    def test_names_are_bounded_and_values_never_read(self):
        stored = {f"extra_{index:02d}": object() for index in range(10)}
        stored["id"] = ITEM_ID
        stored["name"] = "Synthetic"
        stored["x" * 100] = 1
        self.assertEqual(
            ", ".join(f"extra_{index:02d}" for index in range(8))
            + ", and 3 more",
            resources.storage_helper_unrecognized_fields("timer", stored),
        )
        self.assertEqual(
            "x" * 64,
            resources.storage_helper_unrecognized_fields(
                "input_button", {"id": ITEM_ID, "x" * 100: 1}
            ),
        )
        for kind in NEW_TYPES:
            with self.subTest(kind=kind):
                self.assertIsNone(
                    resources.storage_helper_unrecognized_fields(
                        kind, {"id": ITEM_ID, **_full(kind)}
                    )
                )
                self.assertIsNone(
                    resources.storage_helper_unrecognized_fields(kind, None)
                )
        for kind in EXISTING_TYPES + ("schedule",):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError):
                    resources.storage_helper_unrecognized_fields(kind, {})


class LeaseAndVerificationTests(StorageHelperServiceTestCase):
    """Withdrawal after a read, apply after withdrawal, and readback."""

    async def test_a_plan_rechecks_its_lease_before_persisting(self):
        self.store("timer")
        read = self.service._read_configuration_resource

        async def read_then_withdraw(*args: Any, **kwargs: Any) -> Any:
            current = await read(*args, **kwargs)
            self.core.withdraw()
            return current

        with mock.patch.object(
            self.service, "_read_configuration_resource", read_then_withdraw
        ):
            with self.assertRaises(GovernanceError) as raised:
                await self.plan(self.operation("timer", _full("timer", icon="mdi:t")))

        self.assertEqual(ErrorCode.PROVIDER_UNAVAILABLE, raised.exception.code)
        self.assertEqual(STALE, raised.exception.details["reason_code"])
        self.assertEqual([], self.repository.list())
        self.assertEqual([{"type": "timer/list"}], self.ws.commands)

    async def test_apply_after_withdrawal_sends_no_update(self):
        self.store("timer")
        created = await self.plan(self.operation("timer", _full("timer", icon="mdi:t")))
        await self.approve(created)
        self.core.withdraw()
        self.forget()

        with self.assertRaises(GovernanceError) as raised:
            await self.apply(created)

        self.assertEqual(ErrorCode.PROVIDER_UNAVAILABLE, raised.exception.code)
        self.assertEqual(
            {
                "reason": PENDING,
                "reason_code": PENDING,
                "core_capability": PROFILE,
                "execution_state_persisted": False,
                "provider_dispatch_occurred": False,
            },
            raised.exception.details,
        )
        self.assertEqual([], self.ws.commands)
        self.assertEqual([], self.rest.requests)
        self.assertEqual(_stored("timer"), self.ws.stored("timer"))

    async def test_a_readback_that_differs_fails_verification_once(self):
        self.store("counter")
        created = await self.plan(
            self.operation("counter", _full("counter", **EDITS["counter"]))
        )
        await self.approve(created)
        self.ws.coerce = {"step": 2}
        self.forget()

        result = await self.apply(created)
        with self.assertRaises(GovernanceError) as raised:
            await self.apply(created)

        self.assertEqual("failed_post_dispatch", result["task_state"], result)
        self.assertTrue(result["provider_dispatch_occurred"])
        self.assertFalse(result["redispatch_performed"])
        self.assertEqual(ErrorCode.DUPLICATE_APPLY_ATTEMPT, raised.exception.code)
        self.assertEqual(
            "failed_post_dispatch", raised.exception.details["task_state"]
        )
        self.assertEqual(1, len(self.updates("counter")))
        self.assert_only_lists("counter", updates=1)


class KeepCurrentFieldsFlowTests(StorageHelperServiceTestCase):
    """J-5 end to end: the stored input_text initial is kept unseen."""

    async def test_the_kept_initial_is_bound_but_never_shown(self):
        self.store("input_text", initial=SYNTHETIC_SECRET_TEXT)
        proposed = _bare("input_text", max=30)

        created = await self.plan(
            self.operation("input_text", proposed, keep_current_fields=["initial"])
        )

        plan = self.service._load(created["plan_id"])
        operation = plan.operations[0]
        self.assertEqual(
            {**proposed, "initial": SYNTHETIC_SECRET_TEXT}, operation.proposed_config
        )
        review, page = await self.approve(created)
        public = {
            "created": created,
            "plan": self.service.get_plan(created["plan_id"]),
            "review": review,
            "dry_run": plan.dry_run_results,
        }
        for name, value in public.items():
            with self.subTest(surface=name):
                self.assertNotIn(SYNTHETIC_SECRET_TEXT, json.dumps(value, default=str))
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, page)
        self.assertIn(APPROVE_BUTTON, page)
        result = await self.apply(created)
        self.assertEqual("succeeded_verified", result["task_state"], result)
        self.assertEqual(
            {"id": ITEM_ID, **proposed, "initial": SYNTHETIC_SECRET_TEXT},
            self.ws.stored("input_text"),
        )
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, json.dumps(result, default=str))
        self.assertTrue(self.audit_text())
        self.assertNotIn(SYNTHETIC_SECRET_TEXT, self.audit_text())

    async def test_malformed_requests_are_refused_before_any_read(self):
        self.store("input_text", initial=SYNTHETIC_SECRET_TEXT)
        self.store("timer")
        unsupported = "keep_current_fields_unsupported"
        cases = (
            ("input_text", _full("input_text"), ["initial"],
             "keep_current_field_conflict"),
            ("input_text", _bare("input_text"), ["max"], unsupported),
            ("input_text", _bare("input_text"), None, unsupported),
            ("input_text", _bare("input_text"), "initial", unsupported),
            ("input_text", _bare("input_text"), ["initial", "initial"], unsupported),
            ("timer", _full("timer"), ["initial"], unsupported),
        )
        for kind, proposed, keep, reason in cases:
            with self.subTest(kind=kind, keep=keep):
                self.forget()
                with self.assertRaises(GovernanceError) as raised:
                    await self.plan(
                        self.operation(kind, proposed, keep_current_fields=keep)
                    )
                self.assertEqual(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
                )
                self.assertEqual(reason, raised.exception.details["reason_code"])
                self.assertEqual([], self.ws.commands)
                self.assertNotIn(
                    SYNTHETIC_SECRET_TEXT,
                    json.dumps(raised.exception.details, sort_keys=True),
                )
        self.assertEqual([], self.repository.list())

    async def test_an_absent_initial_is_refused_after_the_read(self):
        self.store("input_text", initial=None)
        stored = self.ws.stored("input_text")
        del stored["initial"]
        self.ws.store("input_text", stored)
        self.forget()

        with self.assertRaises(GovernanceError) as raised:
            await self.plan(
                self.operation(
                    "input_text", _bare("input_text"), keep_current_fields=["initial"]
                )
            )

        self.assertEqual(
            "keep_current_field_absent", raised.exception.details["reason_code"]
        )
        self.assertEqual(
            [
                "input_text initial cannot be kept because the stored item has "
                "no such field; omit it from keep_current_fields to leave it unset"
            ],
            raised.exception.details["validation_errors"],
        )
        self.assertEqual([{"type": "input_text/list"}], self.ws.commands)
        self.assertEqual([], self.repository.list())


    async def test_a_kept_initial_outside_a_new_bound_is_refused_unseen(self):
        # The kept value joins the proposal, so Core's rules judge it again.
        self.store("input_text", initial=SYNTHETIC_SECRET_TEXT)
        self.forget()
        proposed = _bare("input_text", min=0, max=len(SYNTHETIC_SECRET_TEXT) - 1)

        with self.assertRaises(GovernanceError) as raised:
            await self.plan(
                self.operation("input_text", proposed, keep_current_fields=["initial"])
            )

        self.assertEqual(
            ErrorCode.CONFIGURATION_VALIDATION_FAILED, raised.exception.code
        )
        self.assertIn(
            "input_text initial length must be within min and max",
            raised.exception.details["validation_errors"],
        )
        self.assertNotIn(
            SYNTHETIC_SECRET_TEXT,
            json.dumps(raised.exception.details, sort_keys=True),
        )
        self.assertEqual([{"type": "input_text/list"}], self.ws.commands)
        self.assertEqual([], self.repository.list())

    async def test_a_sensitive_revalidation_error_is_masked(self):
        # Defense in depth: both inputs were scanned already, so this pins
        # the mapping that keeps either persistence phrase from leaking.
        self.store("input_text", initial=SYNTHETIC_SECRET_TEXT)
        self.forget()
        real = governance_service.validate_resource
        phrases = [
            "synthetic value cannot be persisted here",
            "synthetic prohibited sensitive data here",
            "synthetic ordinary finding",
        ]

        def revalidate(resource_type, target_id, config, sensitive_values):
            if "initial" in config:
                return False, list(phrases), []
            return real(resource_type, target_id, config, sensitive_values)

        with mock.patch.object(
            governance_service, "validate_resource", side_effect=revalidate
        ), self.assertRaises(GovernanceError) as raised:
            await self.plan(
                self.operation(
                    "input_text", _bare("input_text"), keep_current_fields=["initial"]
                )
            )

        masked = "The proposal contains prohibited sensitive data."
        self.assertEqual(
            [masked, masked, "synthetic ordinary finding"],
            raised.exception.details["validation_errors"],
        )
        self.assertEqual([], self.repository.list())

class RegistryAdmissionTests(StorageHelperServiceTestCase):
    """Registration, target allowlist and adapter map agree for each type."""

    async def test_each_new_type_is_registered_for_update_only(self):
        entries = {
            entry.capability_id: entry for entry in self.runtime.registry.entries
        }
        for kind in NEW_TYPES:
            identity = f"update_{kind}_configuration"
            with self.subTest(kind=kind):
                self.assertEqual(kind, entries[identity].target_type)
                self.assertEqual("update", entries[identity].action)
                self.assertNotIn(f"create_{kind}_configuration", entries)
                adapter = self.runtime._configuration_adapters[identity]
                self.assertEqual(kind, adapter.strategy.resource_type)

    async def test_a_missing_adapter_or_target_fails_the_registry_build(self):
        adapters = dict(self.runtime._configuration_adapters)
        for kind in NEW_TYPES:
            identity = f"update_{kind}_configuration"
            with self.subTest(kind=kind, missing="adapter"):
                without = {
                    key: value for key, value in adapters.items() if key != identity
                }
                with self.assertRaises(f3_registry.AdapterRegistryError) as raised:
                    f3_registry.ClosedAdapterRegistry.build(
                        configuration_adapters=without,
                        operational_adapter=self.runtime.operational_adapter,
                        dashboard_adapter=self.runtime.dashboard_adapter,
                    )
                self.assertEqual(
                    "F3 route and adapter registry disagree", str(raised.exception)
                )
            with self.subTest(kind=kind, missing="target"):
                entries = [
                    dataclasses.replace(entry, target_type="schedule")
                    if entry.capability_id == identity
                    else entry
                    for entry in self.runtime.registry.entries
                ]
                with self.assertRaises(f3_registry.AdapterRegistryError) as raised:
                    f3_registry.ClosedAdapterRegistry(
                        entries, self.runtime.registry._adapters
                    )
                self.assertEqual(
                    "F3 route admission binding is invalid", str(raised.exception)
                )


class NameIconWarningTests(StorageHelperServiceTestCase):
    """Release 2.12.0 Q1: toggles and number helpers warn, as the new types do.

    Josh's "4. Warnings yes": a blank or over-long name or an over-long icon
    is a hash-bound plan warning for input_boolean and input_number, not a
    refusal.  Core's own rules still refuse, and scripts keep their bound.
    """

    LONG_NAME = "a" * 256
    LONG_ICON = "mdi:" + "a" * 252

    @staticmethod
    def warning(kind: str, rule_id: str) -> str:
        return resources.STORAGE_HELPER_PLAN_WARNINGS[rule_id]["warning"].format(
            helper_type=kind, field=None
        )

    async def test_each_value_plans_with_its_warning_and_applies(self):
        for kind in EXISTING_TYPES:
            for changes, rule_id in (
                ({"name": " \t"}, BLANK),
                ({"name": self.LONG_NAME}, NAME_LEN),
                ({"icon": self.LONG_ICON}, ICON_LEN),
            ):
                with self.subTest(kind=kind, rule=rule_id):
                    self.store(kind)
                    self.forget()
                    proposed = _full(kind, **changes)

                    created = await self.applied(kind, proposed)

                    plan = self.service._load(created["plan_id"])
                    warnings = plan.operations[0].risk.warnings
                    self.assertEqual(1, warnings.count(self.warning(kind, rule_id)))
                    self.assertIn(
                        f"update_helper: {self.warning(kind, rule_id)}",
                        plan.warnings,
                    )
                    self.assertEqual({"id": ITEM_ID, **proposed}, self.ws.stored(kind))
                    self.assert_only_lists(kind, updates=1)

    async def test_a_value_carried_from_the_stored_item_gives_no_warning(self):
        for kind in EXISTING_TYPES:
            with self.subTest(kind=kind):
                self.store(kind, name=self.LONG_NAME, icon=self.LONG_ICON)
                proposed = _full(
                    kind, name=self.LONG_NAME, icon=self.LONG_ICON, initial=None
                )
                proposed.pop("initial")

                created = await self.plan(self.operation(kind, proposed))

                warnings = self.service._load(created["plan_id"]).operations[0]
                for rule_id in (NAME_LEN, ICON_LEN):
                    self.assertNotIn(
                        self.warning(kind, rule_id), warnings.risk.warnings
                    )

    async def test_core_rules_still_refuse_before_any_update(self):
        for kind in EXISTING_TYPES:
            for changes, error in (
                ({"name": ""}, f"{kind} name must be a non-empty string"),
                ({"name": 7}, f"{kind} name must be a non-empty string"),
                ({"icon": "mdi"}, f"{kind} icon must be a prefix:name string"),
                ({"icon": 7}, f"{kind} icon must be a prefix:name string"),
            ):
                with self.subTest(kind=kind, changes=changes):
                    self.store(kind)
                    self.forget()
                    with self.assertRaises(GovernanceError) as raised:
                        await self.plan(
                            self.operation(kind, _full(kind, **changes))
                        )
                    self.assertEqual(
                        ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                        raised.exception.code,
                    )
                    self.assertIn(
                        error, raised.exception.details["validation_errors"]
                    )
                    self.assertEqual([], self.updates(kind))
        self.assertEqual([], self.repository.list())

    def test_the_warning_function_covers_create_and_only_its_two_types(self):
        for kind in EXISTING_TYPES:
            with self.subTest(kind=kind):
                proposed = _full(kind, name=" ", icon=self.LONG_ICON)
                self.assertEqual(
                    [self.warning(kind, BLANK), self.warning(kind, ICON_LEN)],
                    resources.helper_name_icon_warnings(kind, proposed, None),
                )
                self.assertEqual(
                    [],
                    resources.helper_name_icon_warnings(
                        kind, proposed, _stored(kind, name=" ", icon=self.LONG_ICON)
                    ),
                )
                self.assertEqual(
                    [], resources.helper_name_icon_warnings(kind, _full(kind), None)
                )
        for kind in NEW_TYPES + ("script", "automation"):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError):
                    resources.helper_name_icon_warnings(kind, {}, None)

    def test_a_script_icon_keeps_its_bound(self):
        valid, errors, _ = resources.validate_resource(
            "script",
            "script.synthetic_script",
            {"alias": "Synthetic", "sequence": [], "icon": self.LONG_ICON},
        )
        self.assertFalse(valid)
        self.assertIn("script icon must be a bounded prefix:name string", errors)


if __name__ == "__main__":
    unittest.main()
