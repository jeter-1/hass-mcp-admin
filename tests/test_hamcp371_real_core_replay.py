"""HAMCP-371 S7: real-Core receipts, the output-key contract and their replay.

The S6 lane recorded every read against a disposable Home Assistant Core with
ha-mcp 9.1.2 and 9.2.0 (profile A without and profile B with the ha_mcp_tools
component). The receipts are committed under docs/evidence/hamcp371/s6/ and are
never edited; tests/fixtures/ha_mcp_9_2_0/ holds the reviewed output-key
contract generated from them, its provenance and the hashes it binds.

- Integrity: every bound receipt and index matches its hash, and the committed
  contract is the last one the generator wrote.
- Contract: Engineering-added names never collide with an upstream key, policy
  drops and unreviewed 9.2.0 keys are never admitted, ruled keys are admitted.
- HAMCP-652: the replay through the delegated read gateway went with it. The
  receipts stay as the contract's recorded evidence.

Offline and deterministic; no live Home Assistant, no network.
"""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'hass_mcp_engineering_beta'), str(ROOT / 'tests')]

FIXTURES = ROOT / 'tests/fixtures/ha_mcp_9_2_0'
CONTRACT = json.loads((FIXTURES / 'output-key-contract.json').read_text(encoding='utf-8'))
PROVENANCE = json.loads((FIXTURES / 'provenance.json').read_text(encoding='utf-8'))
SUMS = json.loads((FIXTURES / 'SHA256SUMS.json').read_text(encoding='utf-8'))
GENERATOR_PATH = ROOT / CONTRACT['generator']
_spec = importlib.util.spec_from_file_location('hamcp371_output_key_generator', GENERATOR_PATH)
generator = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(generator)

READS = CONTRACT['reads']
ADDED = frozenset(CONTRACT['rules']['engineering_added'])
REPLACED = CONTRACT['rules']['replaced_warning_code']
NON_ASCII = 'HAMCP371 groupe éü 雪'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def receipt(path):
    """A committed receipt, after its sha256 is checked against SHA256SUMS.json."""
    full = ROOT / path
    if sha(full) != SUMS[path]:
        raise AssertionError(f'receipt hash drift: {path}')
    return json.loads(full.read_text(encoding='utf-8'))


# The output of docs/evidence/hamcp371/s7/generate_output_key_contract.py.
FROZEN = {
    'output-key-contract.json':
        'c5bd435030d3282af81fdc058eb3cb34bfc65478b36dc60bec44a867695d7c69',
    'provenance.json':
        '75cbd0f14a872bf4d71126cccb6748705cb7d618ab8c63907a9952916b11e384',
    'SHA256SUMS.json':
        '2595935478fdf3973e766d25e277afb0deaf985e016807245c1152ccf9af8e93',
}


def public_calls(set_name, sub='calls', kinds=('public',)):
    base = CONTRACT['receipt_sets'][set_name] + f'/{sub}'
    index = receipt(f'{base}/_index.json')
    for call in index['calls']:
        if call['kind'] in kinds:
            yield call, receipt(f'{base}/{call["file"]}')


def all_keys(value, acc=None):
    """Every dict key at any depth, open containers included."""
    acc = set() if acc is None else acc
    if isinstance(value, dict):
        for k, x in value.items():
            acc.add(k)
            all_keys(x, acc)
    elif isinstance(value, list):
        for x in value:
            all_keys(x, acc)
    return acc


class ReceiptIntegrity(unittest.TestCase):

    def test_every_bound_file_matches_its_hash_and_its_run_sums(self):
        self.assertGreater(len(SUMS), 150)
        self.assertTrue(any('/yaml-ordinary-user/' in path for path in SUMS))
        for path, digest in SUMS.items():
            with self.subTest(path=path):
                self.assertEqual(sha(ROOT / path), digest)
                run_dir, rel = path.split('/out/', 1)
                self.assertEqual(generator.run_sums(run_dir.rsplit('/', 1)[1])['out/' + rel], digest)

    def test_provenance_binds_each_successful_receipt(self):
        fixtures = PROVENANCE['fixtures']
        self.assertEqual(PROVENANCE['fixture_file'], 'tests/fixtures/ha_mcp_9_2_0/output-key-contract.json')
        self.assertGreater(len(fixtures), 100)
        for name, entry in fixtures.items():
            with self.subTest(name=name):
                self.assertEqual(entry['class'], 'C')
                self.assertEqual(entry['pointers'], ['/exchange/response/result'])
                self.assertEqual(SUMS[entry['receipt']], entry['sha256'])
                self.assertFalse(receipt(entry['receipt'])['exchange']['response']['result'].get('isError'))

    def test_the_frozen_contract_files_are_the_last_generated_ones(self):
        # HAMCP-652: the generator reads provider modules that left with the
        # read gateway, so its output is frozen as v2.4.2-beta.25 shipped it.
        for name, digest in FROZEN.items():
            with self.subTest(name=name):
                self.assertEqual(sha(FIXTURES / name), digest)

    def test_a_changed_receipt_is_refused(self):
        path = next(iter(SUMS))
        with self.assertRaises(AssertionError):
            original = SUMS[path]
            try:
                SUMS[path] = '0' * 64
                receipt(path)
            finally:
                SUMS[path] = original


class OutputKeyContract(unittest.TestCase):

    def test_twenty_seven_reads_numbered_once(self):
        self.assertEqual(sorted(r['number'] for r in READS.values()), list(range(1, 28)))

    def test_engineering_added_names_never_name_an_upstream_key(self):
        reserved = ADDED | {REPLACED}
        for path in SUMS:
            if path.endswith('_index.json'):
                continue
            with self.subTest(path=path):
                result = receipt(path)['exchange']['response']['result']
                self.assertFalse(all_keys(result) & reserved)
                self.assertNotIn(REPLACED, json.dumps(result))

    def test_policy_drops_and_added_names_are_never_admitted(self):
        for tool, row in READS.items():
            with self.subTest(tool=tool):
                self.assertFalse(set(row['admitted']) & set(row['policy_drops']))
                self.assertFalse(set(row['admitted']) & ADDED)

    def test_every_baseline_key_of_a_closed_read_is_admitted_with_its_source(self):
        for tool, row in READS.items():
            if row['projection'] != 'closed':
                continue
            for name in row['observed']['9.1.2']:
                if name in row['policy_drops'] or name in row['new_in_9_2_0']:
                    continue
                with self.subTest(tool=tool, name=name):
                    self.assertTrue(row['admitted'][name].startswith('receipt 9.1.2 profile'))

    def test_ruled_admissions(self):
        ruled = {
            'ha_get_zone': ('entity_icon', 'persons', 'device_trackers'),
            'ha_search': ('name',), 'ha_get_overview': ('name',),
        }
        for tool, names in ruled.items():
            for name in names:
                with self.subTest(tool=tool, name=name):
                    entry = READS[tool]['new_in_9_2_0'][name]
                    self.assertEqual(entry['status'], 'admitted')
                    self.assertTrue(entry['source'].startswith('research G ruling'))
                    self.assertIn(name, READS[tool]['admitted'])

    def test_services_response_is_admitted_on_the_recorded_review(self):
        # 21:36 record, item 13: reviewed on the 9.2.0 receipt (S10).
        for name in ('response', 'optional'):
            with self.subTest(name=name):
                entry = READS['ha_list_services']['new_in_9_2_0'][name]
                self.assertEqual(entry['status'], 'admitted')
                self.assertTrue(entry['source'].startswith('S10 recorded review'))
                self.assertIn(name, READS['ha_list_services']['admitted'])

    def test_services_core_keys_are_admitted_on_the_s10_2_ruling(self):
        # S10-2 (13:25): Core keys copied unchanged, one value type each.
        row = READS['ha_list_services']
        self.assertEqual(row['value_types'], {'collapsed': 'bool', 'integration': 'str'})
        for name, cite in (('integration', 'helpers/selector.py:178,212'),
                           ('collapsed', 'helpers/service.py:996,1004')):
            with self.subTest(name=name):
                entry = row['new_in_9_2_0'][name]
                self.assertEqual(entry['status'], 'admitted')
                self.assertTrue(entry['source'].startswith('S10-2 ruling: Core 2026.11.0 (74cf5a49)'))
                self.assertIn(cite, entry['source'])
                self.assertIn(name, row['admitted'])

    def test_unreviewed_9_2_0_keys_stay_withheld(self):
        pending = {
            'ha_list_services': ('filter',),
            'ha_config_list_helpers': ('read_only', 'secret', 'later_forms'),
            'ha_get_integration': ('read_only', 'secret', 'later_forms'),
        }
        for tool, names in pending.items():
            for name in names:
                with self.subTest(tool=tool, name=name):
                    self.assertEqual(READS[tool]['new_in_9_2_0'][name]['status'], 'withheld_pending_review')
                    self.assertNotIn(name, READS[tool]['admitted'])
        for tool, row in READS.items():
            for name, entry in row['new_in_9_2_0'].items():
                with self.subTest(tool=tool, name=name):
                    self.assertEqual(entry['status'] == 'admitted', name in row['admitted'])

    def test_recorded_removals(self):
        self.assertEqual(READS['ha_list_services']['removed_in_9_2_0'], ['type'])
        self.assertEqual(READS['ha_get_zone']['removed_in_9_2_0'], ['friendly_name'])
        self.assertEqual(READS['ha_get_overview']['removed_in_9_2_0'], [])

    def test_device_row_records_the_per_occurrence_count(self):
        self.assertTrue(any('per occurrence' in note for note in READS['ha_get_device']['notes']))

    def test_names_skip_map_keys_open_containers_and_policy_drops(self):
        payload = {
            'services': {'light.turn_on': {'name': 'x', 'fields': {'brightness': {'selector': {'number': {}}}}}},
            'config': {'hamcp371_open': 1},
        }
        found = generator.names(payload, 'ha_list_services')
        self.assertEqual(found, {'services', 'name', 'fields', 'selector', 'config'})
        dropped = generator.names({'related': {'hamcp371_inner': 1}}, 'ha_config_get_automation')
        self.assertEqual(dropped, {'related'})
        # Without the map entry the data keys would leak in as names.
        self.assertIn('light.turn_on', generator.names(payload, 'ha_eval_template'))


def _with(result, content):
    copy = deepcopy(result)
    copy['structuredContent'] = content
    copy['content'] = [{'type': 'text', 'text': json.dumps(content)}]
    return copy


class RealCoreReplay920(unittest.TestCase):

    def test_every_profile_b_read_has_a_receipt(self):
        tools = {c['public_tool'] for c, _ in public_calls('B/9.2.0')}
        self.assertEqual(set(READS) - tools, set())


if __name__ == '__main__':
    unittest.main()
