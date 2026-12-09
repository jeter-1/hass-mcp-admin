"""HAMCP-661: absence checks over output that carries random runs.

A short value (a device id such as d0034, a numeric code) is absent from a
serialized cursor or reply when it is not there outside the digests, ids and
timestamps that differ per run. A raw substring search over the whole text
fails about one run in a few thousand when the value falls inside such a run
(PR 658, unit tests shard 6). These tests pin the shared mask: a value inside a
random run is no leak, and a value anywhere else, or glued onto a run, still is.
All values are synthetic and the random runs come from a seeded generator.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.random_run_support import absent, masked  # noqa: E402


def digest(rng, length=32):
    return "".join(rng.choice("0123456789abcdef") for _ in range(length))


def cursor_body(rng, **extra):
    payload = {"f": "list_devices", "o": 3, "q": digest(rng), "s": digest(rng), "v": 1, "x": 1796752057}
    payload.update(extra)
    wire = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    return base64.urlsafe_b64decode(wire).decode("ascii")


class MaskTests(unittest.TestCase):
    def test_whole_digest_runs_and_timestamps_are_masked(self):
        rng = random.Random(661)
        text = f'{{"q":"{digest(rng)}","h":"{digest(rng, 64)}","at":"2026-12-08T10:11:12.345Z"}}'
        self.assertEqual(masked(text), '{"q":"#","h":"#","at":"#"}')
        self.assertEqual(masked(text.encode()), masked(text))

    def test_other_text_is_left_alone(self):
        for text in ("d0034", "automation.a0034", "x" * 40, digest(random.Random(1), 31), digest(random.Random(2), 33)):
            with self.subTest(text=text):
                self.assertEqual(masked(text), text)


class AbsenceTests(unittest.TestCase):
    def test_an_id_inside_a_random_digest_is_not_a_leak_for_every_position(self):
        # Every id the list tools use, planted at every offset of a digest: the
        # chance hit that failed PR 658, made certain.
        rng = random.Random(661)
        for number in (0, 34, 39):
            hexlike = f"d{number:04d}"
            for offset in range(0, 33 - len(hexlike)):
                run = digest(rng)
                run = run[:offset] + hexlike + run[offset + len(hexlike):]
                with self.subTest(id=hexlike, offset=offset):
                    self.assertIn(hexlike, run)
                    self.assertTrue(absent(hexlike, f'{{"q":"{run}"}}'))

    def test_a_real_leak_outside_a_run_is_still_found(self):
        rng = random.Random(661)
        for template in ('{{"id":"d0034","q":"{h}"}}', '{{"q":"{h}","ids":["d0034"]}}', 'd0034 {h}', '{h} d0034'):
            with self.subTest(template=template):
                self.assertFalse(absent("d0034", template.format(h=digest(rng))))

    def test_a_value_glued_onto_a_digest_is_still_found(self):
        # A run of 33 hex is not a 32-hex digest: the mask leaves it, so a value
        # appended to or prepended to a digest cannot hide.
        rng = random.Random(661)
        self.assertFalse(absent("d0034", digest(rng) + "d0034"))
        self.assertFalse(absent("d0034", "d0034" + digest(rng)))
        self.assertFalse(absent("zleak", "q=" + digest(rng) + "zleak"))

    def test_a_cursor_that_embeds_the_query_or_an_id_fails_the_cursor_guard(self):
        # The guard HAMCP-425 uses: the cursor body, masked, holds no query and
        # no row id. A mutant that puts either in the payload must fail it.
        rng = random.Random(661)
        clean = masked(cursor_body(rng))
        for needle in ("device 1", "d0034", "d0000", "list_devices_secret"):
            with self.subTest(needle=needle, payload="clean"):
                self.assertNotIn(needle, clean)
        for field, value in (("query", "device 1"), ("ids", ["d0034"]), ("last", "d0000")):
            leaked = masked(cursor_body(rng, **{field: value}))
            needle = value if isinstance(value, str) else value[0]
            with self.subTest(needle=needle, payload=field):
                self.assertIn(needle, leaked)

    def test_a_numeric_code_inside_a_random_run_is_not_a_leak_and_outside_is(self):
        rng = random.Random(661)
        run = digest(rng)
        run = run[:5] + "528528" + run[11:]
        self.assertTrue(absent("528528", f'{{"id":"{run}"}}'))
        self.assertFalse(absent("528528", f'{{"id":"{run}","code":528528}}'))
        self.assertFalse(absent("528528", f'{{"detail":"code 528528 refused","id":"{run}"}}'))


if __name__ == "__main__":
    unittest.main()
