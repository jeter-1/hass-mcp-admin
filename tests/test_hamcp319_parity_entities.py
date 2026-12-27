"""HAMCP-319 Phase 2 ENT fixtures: ledger rows 13, 14 and 17-24.

Class S templates transcribed from the pinned 9.2.0 source
(tests/fixtures/ha_mcp_9_2_0/entities/provenance.json) and the Phase 1 9.1.0
receipts. The parity matrix of HAMCP-541 compares the native reads with them.
The gateway that carried these reads left with 2.21.0 (HAMCP-652); what stays
here is the fixtures' provenance.
"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'hass_mcp_engineering_beta'), str(ROOT / 'tests')]
from ha_mcp_engineering.providers import upstream_reads_9_1 as reads_9_1
from ha_mcp_engineering.providers import upstream_reads_9_2 as reads_9_2
# Module imports, not ``from ... import``: a TestCase bound at module level is
# discovered again under this module's id (duplicate_discovered_test_id).

FIXTURES_92 = ROOT / 'tests/fixtures/ha_mcp_9_2_0/entities'
RESPONSES_92 = json.loads((FIXTURES_92 / 'responses.json').read_text(encoding='utf-8'))
PROVENANCE_92 = json.loads((FIXTURES_92 / 'provenance.json').read_text(encoding='utf-8'))
V92 = RESPONSES_92['v92']
# Read by the F3 replays (receipt provenance), FixtureProvenanceTests and the
# 8.5-shaped call cases (V85).
FIXTURES = ROOT / 'tests/fixtures/ha_mcp_9_1_0/entities'
RESPONSES = json.loads((FIXTURES / 'responses.json').read_text(encoding='utf-8'))
PROVENANCE = json.loads((FIXTURES / 'provenance.json').read_text(encoding='utf-8'))
V91 = RESPONSES['v91']
V85 = RESPONSES['v85']
PHASE1 = ROOT / 'docs/evidence/hamcp319/phase1'
SUMS = json.loads((PHASE1 / 'SHA256SUMS.json').read_text(encoding='utf-8'))

ENT_TOOLS = (
    'ha_get_entity', 'ha_get_entity_exposure', 'ha_get_overview',
    'ha_get_skill_guide', 'ha_get_state', 'ha_get_todo', 'ha_get_zone',
    'ha_list_floors_areas', 'ha_list_services', 'ha_search',
)
UPSTREAM_CANARY = 'synthetic-upstream-canary-text'
FROZEN_LABEL = ('9.1.0 upstream receipt, frozen input, projected through the shipped 9.2.0 '
                'binding; not evidence of 9.2.0 upstream output')


def wrap(payload):
    return {
        'content': [{'type': 'text', 'text': json.dumps(payload)}],
        'isError': False,
        'structuredContent': deepcopy(payload),
    }


def error_result(code, message=UPSTREAM_CANARY):
    body = {'success': False, 'error': {'code': code, 'message': message,
                                        'details': UPSTREAM_CANARY}}
    return {'content': [{'type': 'text', 'text': json.dumps(body)}], 'isError': True}


class FixtureProvenanceTests(unittest.TestCase):
    def test_every_template_has_provenance(self):
        declared = PROVENANCE['fixtures']
        for version, block in RESPONSES.items():
            for tool, cases in block.items():
                self.assertIn(tool, ENT_TOOLS)
                for case in cases:
                    entry = declared[f'{version}/{tool}/{case}']
                    self.assertEqual(entry['class'], 'S')
                    self.assertTrue(entry['sources'])
        self.assertEqual(PROVENANCE['upstream']['source_commit'], reads_9_1.SOURCE)
        self.assertEqual(PROVENANCE['frozen_input_label'], FROZEN_LABEL)
        for key, entry in declared.items():
            if entry['class'] == 'C':
                name = entry['receipt'].rsplit('/', 1)[1]
                self.assertEqual(entry['sha256'], SUMS[f'receipts/{name}'], key)


    def test_92_every_template_has_provenance(self):
        declared = PROVENANCE_92['fixtures']
        self.assertEqual(set(RESPONSES_92), {'v92'})
        seen = set()
        for tool, cases in V92.items():
            self.assertIn(tool, ENT_TOOLS)
            for case in cases:
                key = f'v92/{tool}/{case}'
                seen.add(key)
                entry = declared[key]
                self.assertEqual(entry['class'], 'S', key)
                self.assertTrue(entry['sources'], key)
                for source in entry['sources']:
                    # Every citation names a hashed 9.2.0 source file.
                    self.assertIn(source.split(':', 1)[0], PROVENANCE_92['source_files'], key)
        self.assertEqual(set(declared), seen)
        self.assertEqual(set(V92), set(ENT_TOOLS))
        self.assertEqual(PROVENANCE_92['upstream']['version'], '9.2.0')
        self.assertEqual(PROVENANCE_92['upstream']['source_commit'], reads_9_2.SOURCE)
        for path, digest in PROVENANCE_92['source_files'].items():
            self.assertRegex(digest, r'^[0-9a-f]{64}$', path)

if __name__ == '__main__':
    unittest.main()
