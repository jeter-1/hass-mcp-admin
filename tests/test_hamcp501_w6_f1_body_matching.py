"""HAMCP-501 W6 F1: a route body match cannot confirm a secret value.

Codex r1 F1 (High): ha-mcp 9.2.0's component scores a numeric body leaf by
its ``str()`` without the secret scrub, and its automation, script and scene
pages carry no degraded-scrub flag. Native search therefore drops the route's
body match, keeping a native name rescore and graph references, when the
query could match a number (the A'+ trigger, decided by Josh as relayed by the
architect, 2026-11-26), and when a sub-call page or the helper probe read
before and after the scans does not show a clean scrub.

The upstream results are the committed golden
(``docs/evidence/hamcp501/f1``), which its generator produced by executing the
pinned 9.2.0 component offline with synthetic secrets. ``GoldenTests`` bind
the golden to its source and to the native constants;
``AcceptanceTests`` carry every golden result through native search over the
9.2.0 gateway's page readers, under both descriptors. No test prints a
reviewed scrub-degraded text: those are compared by sha256 or by
``assertFalse`` with a fixed message.

HAMCP-537: automation and script bodies are read from the mounted
configuration files and scenes from the states and the registry, so the
automation, script and scene sub-calls and the helper probe are retired.
The rule now guards the helper bucket only: the golden is unchanged (it
records 9.2.0), its helper and flow results still pass through native search,
and its automation results, with the probe, are negative-reachability cases
(no route page is read, no route row or body code reaches the reply).
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from tests import test_hamcp501_search_subcall_readers as w4  # noqa: E402
from tests.test_hamcp481_native_search_engine import MARKER, reasons_of  # noqa: E402
from ha_mcp_engineering.providers import upstream_read_gateway as gw  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_2_keys as k  # noqa: E402
from ha_mcp_engineering.search import configs, reply, scoring, subcalls  # noqa: E402

F1 = ROOT / "docs/evidence/hamcp501/f1"
GENERATOR = F1 / "generate_body_match_fixtures.py"
GOLDEN_BYTES = (F1 / "body-match-golden.json").read_bytes()
GOLDEN = json.loads(GOLDEN_BYTES)
PROVENANCE = json.loads((F1 / "provenance.json").read_text(encoding="utf-8"))


def _generator():
    """The generator's module, for its pinned constants and canonical
    rendering; nothing upstream is loaded or run."""

    spec = importlib.util.spec_from_file_location("hamcp501_f1_generator", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GEN = _generator()


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


BODY_CODES = ("body_numeric_query", "body_scrub_degraded", "body_scrub_unverified")
NUMERIC_KINDS = ("numeric_secret_full", "numeric_secret_substring", "numeric_secret_near",
                 "numeric_secret_mixed", "float_secret_full", "legit_numeric")
SECRET_KINDS = ("numeric_secret_full", "numeric_secret_substring", "numeric_secret_near",
                "numeric_secret_mixed", "float_secret_full", "string_secret_full",
                "string_secret_substring", "string_secret_near", "list_secret_member")
# The disclosed residual (for 2.11): a list or dict secret is never collected
# by 9.2.0 ``_collect_secret_strings``, so its members stay matchable.
RESIDUAL = ("list_secret_member", "clean")

# The A'+ trigger as decided, written here independently of the source:
# exact mode, a non-empty query of only 0-9 . + - e : T and space (after
# lowercasing); fuzzy mode, that or any token holding an ASCII digit. The
# "inf" and "nan" forms are narrowed out (disclosed).
NUMBER_CHARS = frozenset("0123456789.+-e:t ")
SPLIT = re.compile(GOLDEN["constants"]["_SPLIT_RE"])


def tokens(query):
    return [token for token in SPLIT.split(query.strip().lower()) if token]


def trigger(query, exact):
    q = query.strip().lower()
    if not q:
        return False
    if set(q) <= NUMBER_CHARS:
        return True
    return not exact and any(set(token) & set("0123456789") for token in tokens(query))


def golden_score(bucket, variant, query, exact):
    (row,) = [row for row in GOLDEN["scores"] if (row["bucket"], row["variant"], row["query"],
                                                  row["exact"]) == (bucket, variant, query, exact)]
    return row["result"]


TIERS = {(row["bucket"], row["query"], row["exact"]): row["tier"] for row in GOLDEN["name_tiers"]}
DEGRADED_TEXT = {sha: text for text in k.SEARCH_SCRUB_DEGRADED_WARNINGS
                 for sha in (sha256(text),)}
# The text a 9.2.0 helper page carries when the scrub degraded and the
# search did not ask for bodies (``include_config`` is never forwarded).
MATCH_TEXT = DEGRADED_TEXT[GOLDEN["degraded_text_sha256"]["SCRUB_DEGRADED_MATCH_WARNING"]]
PAGE_TYPE = {"automation": "automation", "helper": "helper", "flow": "helper"}
FLOW_ENTRY = "01JSYNTHETICFLOW"


def upstream_row(bucket, result):
    """The 9.2.0 component row (``_normalize_component_config_record``) the
    golden subject scores as ``result``."""

    score, in_name, in_config = result
    flags = {"score": score, "match_in_name": in_name, "match_in_config": in_config,
             "match_in_references": False}
    if bucket == "automation":
        return {"entity_id": "automation.front_gate", "friendly_name": "Front gate", **flags}
    if bucket == "helper":
        return {"entity_id": "timer.front_gate", "helper_type": "timer", "name": "Front gate",
                **flags}
    return {"entry_id": FLOW_ENTRY, "helper_type": "template", "name": "Front gate flow",
            "options_withheld": True, **flags}


def subject_records(result, bucket):
    if bucket == "automation":
        return [record for record in result.get("automations", ())
                if record.get("entity_id") == "automation.front_gate"]
    if bucket == "helper":
        return [record for record in result.get("helpers", ())
                if record.get("entity_id") == "timer.front_gate"]
    return [record for record in result.get("helpers", ())
            if record.get("name") == "Front gate flow"]


def flags_of(records):
    return [(record["score"], record["match_in_name"], record["match_in_config"])
            for record in records]


class GoldenTests(unittest.TestCase):
    """The golden is the generator's output over the pinned source, shows the
    hole Codex reported, and agrees with the native constants."""

    def test_the_golden_is_the_generators_canonical_output_of_the_pinned_source(self):
        self.assertEqual(GEN.render(GOLDEN), GOLDEN_BYTES)
        self.assertEqual(hashlib.sha256(GOLDEN_BYTES).hexdigest(), PROVENANCE["golden"]["sha256"])
        self.assertEqual(hashlib.sha256(GENERATOR.read_bytes()).hexdigest(),
                         PROVENANCE["generator"]["sha256"])
        self.assertEqual(GOLDEN["source"]["commit"], GEN.SOURCE_COMMIT)
        self.assertEqual(PROVENANCE["source"]["commit"], GEN.SOURCE_COMMIT)
        self.assertEqual(GOLDEN["source"]["sha256"], GEN.SOURCE_SHA256)
        self.assertEqual(PROVENANCE["source"]["files"], GEN.SOURCE_SHA256)
        # Every subject, variant, query and mode was scored.
        self.assertEqual(
            {(row["bucket"], row["variant"], row["kind"], row["query"], row["exact"])
             for row in GOLDEN["scores"]},
            {(bucket, variant, kind, query, exact) for bucket, _, _ in GEN.SUBJECTS
             for variant in GEN.SCORED_VARIANTS for kind, query in GEN.QUERIES
             for exact in (True, False)})
        self.assertEqual(len(GOLDEN["scores"]), len(GOLDEN["name_tiers"]) * 2)

    def test_the_golden_shows_the_hole_and_the_degraded_scrub(self):
        # Codex's repro: a substring of a numeric secret matches the body
        # with the scrub loaded clean.
        self.assertEqual(golden_score("automation", "clean", "2468", True), [100, False, True])
        self.assertEqual(golden_score("helper", "clean", "2468", False), [100, False, True])
        # A string secret is scrubbed when the scrub loads, and not when it
        # degrades.
        for exact in (True, False):
            self.assertIsNone(golden_score("automation", "clean", "quasarvelvet", exact))
            self.assertEqual(golden_score("automation", "degraded", "quasarvelvet", exact),
                             [100, False, True])
        self.assertEqual(golden_score("automation", "clean", "nebulaorchid", True),
                         [100, False, True])
        loads = {row["variant"]: row for row in GOLDEN["scrub_loads"]}
        self.assertIs(loads["clean"]["holds"]["24681357"], True)
        self.assertEqual((loads["degraded"]["degraded"], loads["degraded"]["size"]), (True, 0))
        # Only a helper search reads the degraded flag (``_search_prep``).
        for row in GOLDEN["prep"]:
            with self.subTest(prep=row):
                helper = row["search_types"] is None or "helper" in row["search_types"]
                if helper:
                    self.assertIs(row["degraded"], row["variant"] == "degraded")
                else:
                    self.assertIsNone(row["degraded"])

    def test_the_reviewed_texts_are_the_upstream_texts(self):
        self.assertEqual({sha256(text) for text in k.SEARCH_SCRUB_DEGRADED_WARNINGS},
                         set(GOLDEN["degraded_text_sha256"].values()))
        texts = {entry["text"] for entry in GOLDEN["page_warning_texts"]}
        self.assertLessEqual(k.SEARCH_NEUTRAL_PAGE_WARNINGS, texts)
        self.assertIn(w4.SKIP, k.SEARCH_NEUTRAL_PAGE_WARNINGS)
        self.assertIn(GOLDEN["helper_flows_degraded_warning"], k.SEARCH_NEUTRAL_PAGE_WARNINGS)
        self.assertIn(k.SEARCH_PARTIAL_MIRROR_PREFIX, texts)
        # The others are the two composed-name notes, which apply only when
        # ``result_fields`` names ``name``; a sub-call page never sends it.
        others = [entry for entry in GOLDEN["page_warning_texts"]
                  if entry["text"] not in k.SEARCH_NEUTRAL_PAGE_WARNINGS
                  and entry["text"] != k.SEARCH_PARTIAL_MIRROR_PREFIX]
        self.assertEqual([entry["file"] for entry in others], [GEN.ENTITIES_PATH] * 2)
        for search_type in subcalls.SUBCALL_TYPES:
            self.assertNotIn("result_fields", subcalls.page_arguments(search_type, "q", True, 0, 1))

    def test_the_scrub_states_agree(self):
        self.assertEqual(subcalls.SCRUB_STATES, k.SCRUB_STATES)
        self.assertEqual((subcalls.SCRUB_CLEAN, subcalls.SCRUB_DEGRADED, subcalls.SCRUB_UNVERIFIED),
                         (k.SCRUB_CLEAN, k.SCRUB_DEGRADED, k.SCRUB_UNVERIFIED))

    def test_the_trigger_is_the_decided_predicate(self):
        for row in GOLDEN["tokens"]:
            with self.subTest(query=row["query"]):
                self.assertEqual(tokens(row["query"]), row["tokens"])
        extra = ("-inf", "Info", "NaN", "1E5", " 12 ", "kitchen2", "kitchen two", "T", ":",
                 "12:30 pm", "light.kitchen_2", "front gate", "x", "0")
        queries = ({row["query"] for row in GOLDEN["scores"]}
                   | {row["query"] for row in GOLDEN["tokens"]} | set(extra))
        for query in sorted(queries):
            for exact in (True, False):
                with self.subTest(query=query, exact=exact):
                    self.assertIs(subcalls.body_match_unsafe(query, exact), trigger(query, exact))
        pinned = {
            ("2468", True): True, ("gate 24681358", True): False,
            ("gate 24681358", False): True, ("10:00", True): True,
            ("2026-01-01T10:00:00", True): True, ("kitchen 2", True): False,
            ("kitchen 2", False): True, ("１２", False): False, ("", False): False,
            ("  ", True): False, ("front gate", False): False,
            # Narrowed (disclosed): the "inf" and "nan" forms.
            ("info", False): False, ("nano", False): False, ("inf", True): False,
            ("nan", False): False,
        }
        for (query, exact), expected in pinned.items():
            with self.subTest(pinned=query, exact=exact):
                self.assertIs(subcalls.body_match_unsafe(query, exact), expected)

    def test_the_trigger_covers_every_numeric_body_hit(self):
        hits = 0
        for row in GOLDEN["scores"]:
            if row["kind"] in NUMERIC_KINDS and row["result"] is not None and row["result"][2]:
                hits += 1
                with self.subTest(row=row):
                    self.assertTrue(trigger(row["query"], row["exact"]))
        self.assertGreater(hits, 0)

        def leaves(value):
            if isinstance(value, dict):
                for child in value.values():
                    yield from leaves(child)
            elif isinstance(value, list):
                for child in value:
                    yield from leaves(child)
            elif type(value) in (int, float):
                yield value

        numbers = list(leaves(GOLDEN["config"]))
        self.assertTrue(numbers)
        for number in numbers:
            self.assertLessEqual(set(str(number).lower()), NUMBER_CHARS, number)


    def test_the_name_rescore_is_the_component_name_tier(self):
        self.assertTrue(any(row["tier"] is not None for row in GOLDEN["name_tiers"]))
        for row in GOLDEN["name_tiers"]:
            with self.subTest(row=row):
                self.assertEqual(
                    scoring.name_tier(row["query"].strip().lower(),
                                      (row["entity_id"], row["name"]), exact=row["exact"]),
                    row["tier"])
        # The threshold is the component's; a ratio just under it is no match.
        self.assertEqual(scoring.FUZZY_THRESHOLD, GOLDEN["constants"]["FUZZY_THRESHOLD"])
        texts = ("automation.front_gate", "Front gate")
        for query, tier in (("frt g", None), ("fr gt", None), ("frnt gx", 70)):
            with self.subTest(query=query):
                self.assertEqual(scoring.name_tier(query, texts, exact=False), tier)

    def test_the_raw_page_scrub_state(self):
        other = [text for text in k.SEARCH_SCRUB_DEGRADED_WARNINGS if text != MATCH_TEXT]
        self.assertEqual(len(other), 1)
        flows = GOLDEN["helper_flows_degraded_warning"]
        mirror = k.SEARCH_PARTIAL_MIRROR_PREFIX + "synthetic reason"
        cases = [
            ({"warnings": [w4.SKIP]}, k.SCRUB_CLEAN),
            ({"warnings": [w4.SKIP, flows]}, k.SCRUB_CLEAN),
            ({"warnings": [w4.SKIP, mirror], "partial": True,
              "partial_reason": "synthetic reason"}, k.SCRUB_CLEAN),
            ({"warnings": [w4.SKIP, MATCH_TEXT]}, k.SCRUB_DEGRADED),
            ({"warnings": [w4.SKIP, other[0]]}, k.SCRUB_DEGRADED),
            ({"warnings": ["prefix: " + MATCH_TEXT + " (suffix)"]}, k.SCRUB_DEGRADED),
            (None, k.SCRUB_UNVERIFIED), ([], k.SCRUB_UNVERIFIED), ("x", k.SCRUB_UNVERIFIED),
            ({}, k.SCRUB_UNVERIFIED), ({"warnings": None}, k.SCRUB_UNVERIFIED),
            ({"warnings": []}, k.SCRUB_UNVERIFIED), ({"warnings": w4.SKIP}, k.SCRUB_UNVERIFIED),
            ({"warnings": [w4.SKIP, 1]}, k.SCRUB_UNVERIFIED),
            ({"warnings": [w4.SKIP, MATCH_TEXT, None]}, k.SCRUB_UNVERIFIED),
            ({"warnings": [w4.SKIP, "a synthetic unreviewed warning"]}, k.SCRUB_UNVERIFIED),
            ({"warnings": [w4.SKIP, mirror], "partial": False,
              "partial_reason": "synthetic reason"}, k.SCRUB_UNVERIFIED),
            ({"warnings": [w4.SKIP, mirror], "partial": True,
              "partial_reason": "another reason"}, k.SCRUB_UNVERIFIED),
            ({"warnings": [w4.SKIP, k.SEARCH_PARTIAL_MIRROR_PREFIX], "partial": True,
              "partial_reason": ""}, k.SCRUB_UNVERIFIED),
        ]
        for index, (payload, expected) in enumerate(cases):
            with self.subTest(case=index):
                self.assertEqual(k.page_scrub_state(payload), expected)




class GuardTests(unittest.TestCase):
    """The scan checks each page itself: the gateway refuses an invalid page
    first, so only a direct reader reaches this guard."""

    @staticmethod
    def page(**changes):
        fields = {"rows": (), "partial": False, "has_more": False,
                  "config_total_matches": 0, "scrub": subcalls.SCRUB_CLEAN}
        fields.update(changes)
        return subcalls.PageResult(**fields)

    @staticmethod
    def reader(page, sent):
        async def read(arguments):
            sent.append(arguments)
            return page
        return read

    def scan(self, page):
        return asyncio.run(subcalls.scan("helper", self.reader(page, []), query="gate",
                                         exact_match=True))

    def test_a_scan_page_with_an_invalid_scrub_is_incomplete(self):
        for scrub in subcalls.SCRUB_STATES:
            with self.subTest(scrub=scrub):
                outcome = self.scan(self.page(scrub=scrub))
                self.assertEqual((outcome.status, outcome.scrub), (subcalls.COMPLETE, scrub))
        for scrub in (None, "", "Clean", "bogus", 0, True):
            with self.subTest(scrub=scrub):
                self.assertEqual(self.scan(self.page(scrub=scrub)).status, subcalls.INCOMPLETE)

    def test_the_probe_and_the_entity_body_types_are_retired(self):
        # HAMCP-537: no automation, script or scene route body is read, so no
        # probe reads the helper scrub for them; the helper is the only body
        # type, and its own pages carry the flag.
        for name in ("probe_scrub", "PROBE_SIZE", "ENTITY_TYPES"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(subcalls, name))
        self.assertEqual(subcalls.BODY_TYPES, ("helper",))
        self.assertEqual(subcalls.SUBCALL_TYPES, ("helper",))






if __name__ == "__main__":
    unittest.main()
