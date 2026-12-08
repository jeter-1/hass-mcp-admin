"""HAMCP-656 (Q-H, D17): CI follows the support window's current Core, signed or not.

Per-Core owner signing is retired for CI rotation and Core evidence acceptance. A current
Core needs a reviewed binding, its committed lane provenance fixture and a signed
predecessor below it. Holds and revocation stay fail-closed: a Core the signed journal
revokes is refused in acceptance and in main mode, whether or not it was ever signed.
"""
import ast
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'tests'), str(ROOT / 'hass_mcp_engineering_beta')]
import core_release_evidence as e
import core_evidence_workflow as w
import core_lane_proof as proof
import prepare_core_release_registry as prepare
from core_registry_fixtures import CoreSigner, core_entry, core_revocation, NOW

RUN = {'GITHUB_RUN_ID': '656', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': 'a' * 40}
REVOKED = 'core_release_revoked'


def entries(*versions):
    return [{'version': v, 'source_commit': 'c' * 40} for v in versions]


def window(version):
    return {'core': {'current': {'version': version}}}


def assemble(prepared, base, case):
    """Run w.assemble for one prepared acceptance case with every evidence group passing (synthetic receipts)."""
    ctx_path = prepared / (case + '.json')
    sha = e.digest(ctx_path.read_bytes())
    value = e.read_json(ctx_path)
    receipts = base / ('receipts-' + case); receipts.mkdir()
    w.write(receipts / 'cleanup.json', {'clean': True, 'run': RUN, 'context_sha256': sha})
    for name, ids in e.groups().items():
        receipt = {'model': 'core-evidence-group-v1', 'group': name, 'passed': True, 'run': RUN,
                   'release': value['provenance']['version'], 'context_sha256': sha, 'profiles': ids}
        if name in e.LANE_GROUPS:
            folder = receipts / w.producer_name(case, name); folder.mkdir()
            w.write(folder / (name + '.json'), receipt)
            w.write(folder / ('cleanup-' + name + '.json'),
                    {'clean': True, 'run': RUN, 'context_sha256': sha, 'group': name,
                     'owned': {'containers': ['hamcp-lane-' + name + '-core'], 'networks': ['hamcp-lane-' + name]}})
        else:
            w.write(receipts / (name + '.json'), receipt)
    env = {**RUN, e.CONTEXT_ENV: str(ctx_path), 'CORE_EVIDENCE_CONTEXT_SHA256': sha,
           'GITHUB_OUTPUT': str(base / ('out-' + case))}
    with patch.dict(os.environ, env, clear=True):
        w.assemble(prepared, receipts, case)
    return e.read_json(receipts / 'candidate/core-candidate.json')


def entry_ids(candidate):
    return {x['version']: x['entry_id'] for x in candidate['envelope']['entries']}


class Revocation:
    """A stand-in for a signed ReleaseRevocation; same release_identity / to_mapping surface."""

    def __init__(self, server, version):
        self.server_name, self.version = server, version
        self.release_identity = (server, version)

    def to_mapping(self):
        return {'server_name': self.server_name, 'version': self.version}


def stub_journal(*, envelope=(), sources=()):
    """The parsed-journal surface retained_denials reads: envelopes plus compacted revocation sources."""
    return SimpleNamespace(envelopes=[SimpleNamespace(revocations=list(envelope))],
                           revocation_sources=[SimpleNamespace(revocations=list(sources))])


class WithRevocation:
    """The real parsed production journal plus one extra revocation: the CI-visible denial."""

    def __init__(self, inner, version, server='home-assistant-core'):
        self.inner, self.extra = inner, Revocation(server, version)
        self.accepted = inner.accepted
        self.envelopes = inner.envelopes
        self.revocation_sources = [*inner.revocation_sources, SimpleNamespace(revocations=[self.extra])]


class DeniedCoreVersions(unittest.TestCase):
    """The CI-side denial set comes from the signed journal's revocations, nothing else."""

    def test_signed_revocation_denies_exactly_that_core_version(self):
        signer = CoreSigner()
        sibling = {**copy.deepcopy(core_entry()), 'version': '2026.9.3', 'entry_id': 'synthetic-sibling',
                   'image_index_digest': 'sha256:' + 'f' * 64}
        raw = signer.journal_raw(envelopes=[signer.raw(
            entries=[sibling], revocations=[core_revocation('2026.9.2')], generated_at=NOW)])
        parsed = prepare.parse_journal(raw, signer.private_key.public_key())
        self.assertEqual(w.denied_core_versions(parsed), {'2026.9.2'})
        self.assertEqual([x.version for x in parsed.accepted.entries], ['2026.9.3'])

    def test_production_journal_denies_exactly_its_revoked_core_releases(self):
        signed, _ = w.journal((ROOT / 'upstream-trust/ha-core-release-registry.json').read_bytes())
        self.assertEqual(w.denied_core_versions(signed), {'2026.9.2', '2026.9.3', '2026.9.4'})
        self.assertFalse(w.denied_core_versions(signed) & {x.version for x in signed.accepted.entries})

    def test_compacted_revocation_sources_count_as_denials(self):
        journal = stub_journal(sources=[Revocation('home-assistant-core', '2026.12.0')])
        self.assertEqual(w.denied_core_versions(journal), {'2026.12.0'})

    def test_envelope_revocation_counts_as_denial(self):
        journal = stub_journal(envelope=[Revocation('home-assistant-core', '2026.12.0')])
        self.assertEqual(w.denied_core_versions(journal), {'2026.12.0'})

    def test_other_servers_revocations_are_not_core_denials(self):
        journal = stub_journal(envelope=[Revocation('ha-mcp', '2026.12.0')],
                               sources=[Revocation('ha-mcp', '2026.12.1')])
        self.assertEqual(w.denied_core_versions(journal), set())

    def test_surface_denied_is_runtime_state_with_no_journal_field(self):
        # The runtime's registry-wide surface_denied (cache or witness write failure) is process state,
        # never a journal field, so CI's journal parse has nothing to read for it.
        source = (ROOT / 'hass_mcp_engineering_beta/ha_mcp_engineering/ha_mcp_readmission/registry.py').read_text()
        self.assertIn('self._surface_denied = True', source)
        models = (ROOT / 'hass_mcp_engineering_beta/ha_mcp_engineering/ha_core_readmission/registry_models.py').read_text()
        self.assertNotIn('surface_denied', models)


class UnsignedCurrentAcceptanceTarget(unittest.TestCase):
    SIGNED = ('2026.10.3', '2026.11.0', '2026.11.3')

    def test_unsigned_reviewed_current_is_accepted_over_the_newest_signed_entry(self):
        plan = w.acceptance_target(entries(*self.SIGNED), window('2026.12.0'))
        self.assertEqual(plan.current, '2026.12.0')
        self.assertEqual(plan.anchor_predecessor['version'], '2026.11.3')
        self.assertFalse(plan.signed_current)
        # The derived-path fixture row runs over the newest signed entry, as acceptance always has.
        self.assertEqual((plan.fixture_target['version'], plan.fixture_predecessor['version'], plan.synthetic),
                         ('2026.11.3', '2026.11.0', '2026.11.2'))
        self.assertNotIn(plan.synthetic, self.SIGNED)

    def test_signed_current_keeps_todays_target(self):
        plan = w.acceptance_target(entries(*self.SIGNED), window('2026.11.3'))
        self.assertTrue(plan.signed_current)
        self.assertEqual((plan.current, plan.fixture_target['version'], plan.fixture_predecessor['version'],
                          plan.anchor_predecessor['version'], plan.synthetic),
                         ('2026.11.3', '2026.11.3', '2026.11.0', '2026.11.0', '2026.11.2'))

    def test_unsigned_current_without_a_reviewed_binding_is_refused(self):
        for version in ('2026.12.1', '2027.1.0', '2026.11.9'):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'reviewed binding'):
                w.acceptance_target(entries(*self.SIGNED), window(version))

    def test_a_signed_current_needs_no_reviewed_binding(self):
        plan = w.acceptance_target(entries('2026.11.0', '2026.11.3'), window('2026.11.3'))
        self.assertEqual(plan.current, '2026.11.3')

    def test_unsigned_current_still_needs_signed_predecessors(self):
        for signed, message in [((), 'signed predecessor'), (('2026.11.3',), 'signed predecessor')]:
            with self.subTest(signed=signed), self.assertRaisesRegex(ValueError, message):
                w.acceptance_target(entries(*signed), window('2026.12.0'))

    def test_unsigned_current_below_every_signed_entry_is_refused(self):
        # A reviewed binding older than the newest signed entry is not an anchor over it.
        with self.assertRaisesRegex(ValueError, 'signed predecessor'):
            w.acceptance_target(entries('2026.12.1', '2026.12.2'), window('2026.12.0'))

    def test_unsigned_current_without_a_free_synthetic_version_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'no free synthetic'):
            w.acceptance_target(entries('2026.11.2', '2026.11.3'), window('2026.12.0'))

    def test_malformed_current_is_still_refused(self):
        for win in ([], 'core', {}, {'core': None}, {'core': {'current': None}}, window('2026.12'),
                    window('2026.12.0b0'), window(20261200)):
            with self.subTest(window=win), self.assertRaisesRegex(ValueError, "support window's current Core"):
                w.acceptance_target(entries(*self.SIGNED), win)


class DeniedCurrentIsRefused(unittest.TestCase):
    """C1: unsigned must not mean unchecked. A revoked or denied Core is refused whether or not signed."""

    SIGNED = ('2026.10.3', '2026.11.0', '2026.11.3')

    def test_denied_unsigned_current_is_refused(self):
        with self.assertRaisesRegex(ValueError, REVOKED + ': 2026.12.0'):
            w.acceptance_target(entries(*self.SIGNED), window('2026.12.0'), denied={'2026.12.0'})

    def test_denied_signed_current_is_refused(self):
        with self.assertRaisesRegex(ValueError, REVOKED + ': 2026.11.3'):
            w.acceptance_target(entries(*self.SIGNED), window('2026.11.3'), denied={'2026.11.3'})

    def test_denial_of_another_version_does_not_refuse(self):
        plan = w.acceptance_target(entries(*self.SIGNED), window('2026.12.0'), denied={'2026.12.1', '2026.11.0'})
        self.assertEqual(plan.current, '2026.12.0')

    def test_denial_is_checked_before_the_binding_and_predecessor_rules(self):
        with self.assertRaisesRegex(ValueError, REVOKED):
            w.acceptance_target(entries(), window('2026.12.1'), denied={'2026.12.1'})


class AcceptancePrepare(unittest.TestCase):
    """prepare() in pull_request acceptance for an unsigned reviewed current (2026.12.0)."""

    @classmethod
    def setUpClass(cls):
        (ROOT / '.artifacts').mkdir(exist_ok=True)

    def prepare(self, version='2026.12.0', source=None, journal=None):
        import support_window
        full = copy.deepcopy(support_window.load())
        full['core']['current'] = {'version': version}

        def committed(v, *args):
            return e.read_json(ROOT / 'docs/evidence/hamcp315/core-sources' / (v + '.json'))
        tmp = tempfile.TemporaryDirectory(dir=ROOT / '.artifacts'); self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = {**RUN, 'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_OUTPUT': str(root / 'out'),
               'GITHUB_STEP_SUMMARY': str(root / 'summary')}
        self.images = []
        patches = [patch.dict(os.environ, env, clear=True), patch.object(support_window, 'load', return_value=full),
                   patch.object(w, 'source', side_effect=source or committed),
                   patch.object(w, 'image_provenance', side_effect=lambda *a: self.images.append(a))]
        if journal is not None:
            patches.append(patch.object(w, 'journal', side_effect=journal))
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        w.prepare(root / 'prepared', True, None, w.withhold_input(''))
        return root / 'prepared', dict(line.split('=', 1) for line in (root / 'out').read_text().splitlines())

    def test_unsigned_reviewed_current_runs_the_reviewed_anchor_and_the_derived_fixture(self):
        prepared, values = self.prepare()
        self.assertEqual((values['release'], values['refused'], values['run']), ('2026.12.0', 'false', 'true'))
        rows = json.loads(values['matrix'])['include']
        self.assertEqual([(r['case'], r['ha_version']) for r in rows],
                         [('coverage', '2026.12.0'), ('fixture', '2026.11.3')])
        coverage, fixture = e.read_json(prepared / 'coverage.json'), e.read_json(prepared / 'fixture.json')
        # Coverage is the HAMCP-489 new-reviewed-anchor context: 2026.12.0 over the newest signed entry.
        self.assertEqual((coverage['provenance']['version'], coverage['predecessor'], coverage['mode'],
                          coverage['fixture'], coverage['anchor']), ('2026.12.0', '2026.11.3', 'main', False, '2026.12.0'))
        # Fixture is the derived-path context over the newest signed entry and its signed predecessor.
        self.assertEqual((fixture['provenance']['version'], fixture['predecessor'], fixture['mode'], fixture['fixture']),
                         ('2026.11.3', '2026.11.2', 'derived', True))
        negative = e.read_json(prepared / 'negative.json')
        self.assertEqual((negative['predecessor'], negative['release'], negative['inherited']),
                         ('2026.11.3', '2026.12.0', False))
        self.assertTrue(negative['differing_files'])
        self.assertEqual(e.read_json(prepared / 'baseline.json')['version'], '2026.11.3')
        self.assertEqual(len(json.loads(values['groups'])['include']), 2 * len(e.LANE_GROUPS))
        self.assertEqual(self.images, [])  # PR acceptance reads no registry: lanes pin the image by digest.

    def test_both_prepared_contexts_authenticate_against_the_signed_baseline(self):
        prepared, _ = self.prepare()
        for name in ('coverage', 'fixture'):
            with self.subTest(context=name):
                ctx = e.read_json(prepared / (name + '.json'))
                self.assertEqual(proof.authenticated_baseline(ctx, prepared)['version'], '2026.11.3')

    def test_coverage_baseline_must_be_the_newest_signed_entry(self):
        prepared, _ = self.prepare()
        ctx = e.read_json(prepared / 'coverage.json')
        signed, _ = w.journal((prepared / 'predecessor.json').read_bytes())
        older = next(x.to_mapping() for x in signed.accepted.entries if x.version == '2026.11.0')
        (prepared / 'baseline.json').write_bytes(e.canonical(older))
        with self.assertRaisesRegex(proof.ProofRefusal, 'baseline_not_newest'):
            proof.authenticated_baseline({**ctx, 'predecessor': '2026.11.0'}, prepared)

    def test_signed_current_is_unchanged(self):
        prepared, values = self.prepare('2026.11.3')
        self.assertEqual(values['release'], '2026.11.3')
        coverage = e.read_json(prepared / 'coverage.json')
        self.assertEqual((coverage['provenance']['version'], coverage['predecessor'], coverage['mode']),
                         ('2026.11.3', '2026.11.3', 'main'))
        self.assertEqual({r['ha_version'] for r in json.loads(values['matrix'])['include']}, {'2026.11.3'})

    def assembled(self, version, case):
        prepared, _ = self.prepare(version)
        base = prepared.parent
        signed, _ = w.journal((prepared / 'predecessor.json').read_bytes())
        before = {x.version: x.entry_id for x in signed.accepted.entries}
        return before, assemble(prepared, base, case)

    def test_new_anchor_coverage_assembles_a_distinct_reviewed_entry(self):
        # HAMCP656-R1-01: the unsigned current is a new anchor, not a renewal of its signed predecessor's entry.
        before, candidate = self.assembled('2026.12.0', 'coverage')
        ids = entry_ids(candidate)
        self.assertEqual(candidate['operation'], 'add')
        self.assertEqual(ids['2026.12.0'], 'ha-core-2026.12.0-reviewed-v1')
        self.assertEqual(ids['2026.11.3'], before['2026.11.3'])
        self.assertEqual(sorted(ids.values()), sorted(set(ids.values())))
        self.assertEqual({v: i for v, i in ids.items() if v != '2026.12.0'}, before)

    def test_derived_fixture_row_still_renews_the_signed_baseline_entry(self):
        before, candidate = self.assembled('2026.12.0', 'fixture')
        ids = entry_ids(candidate)
        self.assertNotIn('2026.12.0', ids)
        self.assertEqual(ids, before)

    def test_signed_current_rows_still_renew_the_signed_entry(self):
        for case in ('coverage', 'fixture'):
            with self.subTest(case=case):
                before, candidate = self.assembled('2026.11.3', case)
                ids = entry_ids(candidate)
                self.assertNotIn('2026.12.0', ids)
                self.assertEqual(ids, before)

    def test_unreviewed_current_is_refused_without_any_source_read(self):
        calls = []
        with self.assertRaisesRegex(ValueError, 'reviewed binding'):
            self.prepare('2026.12.1', source=lambda *a: calls.append(a))
        self.assertEqual(calls, [])

    def test_inherited_real_negative_refuses_for_an_unsigned_current(self):
        same = e.read_json(ROOT / 'docs/evidence/hamcp315/core-sources/2026.11.3.json')

        def source(version, *args):
            real = e.read_json(ROOT / 'docs/evidence/hamcp315/core-sources' / (version + '.json'))
            return {**real, 'hashes': same['hashes']} if version == '2026.12.0' else real
        with self.assertRaisesRegex(ValueError, 'real negative unexpectedly inherited'):
            self.prepare(source=source)

    def test_predecessor_tag_sha_mismatch_refuses_for_an_unsigned_current(self):
        def source(version, *args):
            value = e.read_json(ROOT / 'docs/evidence/hamcp315/core-sources' / (version + '.json'))
            return {**value, 'commit': 'd' * 40} if version == '2026.11.3' else value
        with self.assertRaisesRegex(ValueError, 'signed predecessor tag SHA mismatch'):
            self.prepare(source=source)

    def test_live_source_that_disagrees_with_the_committed_fixture_refuses(self):
        for key in ('commit', 'tree', 'archive_sha256'):
            def source(version, *args, key=key):
                value = e.read_json(ROOT / 'docs/evidence/hamcp315/core-sources' / (version + '.json'))
                return {**value, key: ('d' * 40 if key != 'archive_sha256' else 'd' * 64)} if version == '2026.12.0' else value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'reviewed_binding_mismatch'):
                self.prepare(source=source)

    def test_a_reviewed_binding_a_lane_would_not_admit_is_refused(self):
        with patch.object(w, 'lanes_missing_anchor', return_value=['core_helper_value_local']):
            with self.assertRaisesRegex(ValueError, w.LANE_ANCHOR_REFUSAL):
                self.prepare()

    def test_revoked_unsigned_current_is_refused_before_any_source_read(self):
        calls = []
        real = w.journal

        def journal(raw):
            parsed, key = real(raw)
            return WithRevocation(parsed, '2026.12.0'), key
        with self.assertRaisesRegex(ValueError, REVOKED + ': 2026.12.0'):
            self.prepare(source=lambda *a: calls.append(a), journal=journal)
        self.assertEqual(calls, [])

    def test_revoked_signed_current_is_refused(self):
        real = w.journal

        def journal(raw):
            parsed, key = real(raw)
            return WithRevocation(parsed, '2026.11.3'), key
        with self.assertRaisesRegex(ValueError, REVOKED + ': 2026.11.3'):
            self.prepare('2026.11.3', journal=journal)

    def test_ha_mcp_revocation_of_the_same_version_does_not_refuse(self):
        real = w.journal

        def journal(raw):
            parsed, key = real(raw)
            return WithRevocation(parsed, '2026.12.0', server='ha-mcp'), key
        _, values = self.prepare(journal=journal)
        self.assertEqual(values['run'], 'true')


class MainModeRefusesRevokedRelease(unittest.TestCase):
    """The dispatch or schedule path must refuse a revoked Core as well, not only the PR path."""

    @classmethod
    def setUpClass(cls):
        (ROOT / '.artifacts').mkdir(exist_ok=True)

    def run_main(self, denied_server='home-assistant-core', denied_version='2026.12.0'):
        history = [{'tag_name': '2026.12.0', 'created_at': '2026-12-02T00:00:00Z', 'published_at': '2026-12-02T00:00:00Z'},
                   {'tag_name': '2026.11.3', 'created_at': '2026-11-20T00:00:00Z', 'published_at': '2026-11-20T00:00:00Z'}]
        real = w.journal

        def journal(raw):
            parsed, key = real(raw)
            return WithRevocation(parsed, denied_version, server=denied_server), key

        def api(endpoint, **kwargs):
            if '/git/ref/heads/' in endpoint:
                return None
            if '/workflows/' in endpoint:
                return {'workflow_runs': []}
            if '/releases/tags/' in endpoint:
                return history[0]
            return history if 'releases?per_page' in endpoint else None
        tmp = tempfile.TemporaryDirectory(dir=ROOT / '.artifacts'); self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)
        env = {**RUN, 'GITHUB_REF': 'refs/heads/main', 'GITHUB_REPOSITORY': w.REPOSITORY,
               'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_OUTPUT': str(directory / 'outputs'),
               'GITHUB_STEP_SUMMARY': str(directory / 'summary')}
        raw = (ROOT / 'upstream-trust/ha-core-release-registry.json').read_bytes()
        calls = []
        fixture = e.read_json(ROOT / 'tests/fixtures/core_2026_12_0_lane_provenance.json')

        def source(version, *args):
            calls.append(version)
            return e.read_json(ROOT / 'docs/evidence/hamcp315/core-sources' / (version + '.json'))

        def image(version, commit):
            calls.append(('image', version))
            return fixture['image_index_digest'], fixture['architecture_manifests'], {}
        with patch.dict(os.environ, env, clear=True), patch.object(w, 'registry_input', return_value=(raw, False)), \
                patch.object(w, 'journal', side_effect=journal), patch.object(w, 'github', side_effect=api), \
                patch.object(w, 'source', side_effect=source), patch.object(w, 'image_provenance', side_effect=image):
            w.prepare(directory / 'prepared', False, '2026.12.0')
        values = dict(line.split('=', 1) for line in (directory / 'outputs').read_text().splitlines())
        return directory / 'prepared', values, calls

    def test_revoked_release_is_a_terminal_refusal_with_no_source_or_image_read(self):
        prepared, values, calls = self.run_main()
        self.assertEqual((values['refused'], values['run'], values['release']), ('true', 'false', '2026.12.0'))
        self.assertEqual(calls, [])
        refusal = e.read_json(prepared / 'refusal.json')
        self.assertEqual(refusal['reason'], REVOKED)
        self.assertEqual(refusal['versions'], ['2026.12.0'])
        for name in ('release.json', 'baseline.json', 'oci.json'):
            self.assertFalse((prepared / name).exists(), name)

    def test_refusal_is_reported_by_the_refused_job(self):
        prepared, _, _ = self.run_main()
        with self.assertRaises(SystemExit) as error:
            w.fail_refusal(prepared)
        self.assertIn(REVOKED, str(error.exception))
        self.assertIn('2026.12.0', str(error.exception))

    def test_ha_mcp_revocation_does_not_refuse_the_core_release(self):
        _, values, _ = self.run_main(denied_server='ha-mcp')
        self.assertEqual(values['refused'], 'false')


class HandoffIsRecordOnly(unittest.TestCase):
    """D17: the handoff pushes the candidate branch as a record and never dispatches signing."""

    def test_request_names_only_the_candidate_branch(self):
        request = e.handoff_request('2026.12.0', b'c', b'e', registry_exists=True, dry_run=False)
        self.assertEqual(request, {'ref': 'registry-candidates/2026.12.0'})

    def test_pre_cutover_and_dry_run_still_record_nothing(self):
        for exists, dry in [(False, False), (False, True), (True, True)]:
            self.assertIsNone(e.handoff_request('2026.12.0', b'c', b'e', registry_exists=exists, dry_run=dry))

    def test_handoff_script_cannot_dispatch_any_workflow(self):
        tree = ast.parse((ROOT / 'scripts/core_evidence_handoff.py').read_text())
        strings = {x.value for x in ast.walk(tree) if isinstance(x, ast.Constant) and isinstance(x.value, str)}
        for forbidden in ('gh', 'workflow', 'core-release-registry-publish.yml', '--force'):
            self.assertNotIn(forbidden, strings)
        names = {x.id for x in ast.walk(tree) if isinstance(x, ast.Name)} | {x.attr for x in ast.walk(tree)
                                                                                if isinstance(x, ast.Attribute)}
        self.assertNotIn('canonical', names)
        self.assertIn('HEAD:refs/heads/', strings)

    def test_candidate_branch_push_is_unchanged(self):
        import core_evidence_handoff as h
        prior = b'previous signed journal'
        evidence = e.canonical({'context': {'fixture': False, 'provenance': {'version': '2026.12.0'}}})
        candidate = e.canonical({'review_evidence_sha256': e.digest(evidence), 'previous_journal_sha256': e.digest(prior)})
        env = {'CORE_VERSION': '2026.12.0', 'DRY_RUN': 'false', 'GITHUB_REF': 'refs/heads/main',
               'GITHUB_REPOSITORY': h.REPOSITORY, 'GITHUB_EVENT_NAME': 'schedule',
               'CANDIDATE_SHA256': e.digest(candidate), 'EVIDENCE_SHA256': e.digest(evidence)}
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            for name, raw in zip(h.FILES, (candidate, evidence)):
                (Path(tmp) / name).write_bytes(raw)
            with patch.dict(os.environ, env, clear=True), patch.object(h, 'github', side_effect=[{'object': {}}, None]), \
                    patch.object(h, 'branch_file', return_value=prior), \
                    patch.object(h, 'run', side_effect=lambda argv, cwd: calls.append(argv) or b''), \
                    patch.object(h.subprocess, 'run') as dispatch:
                outcome = h.handoff(tmp)
        dispatch.assert_not_called()
        self.assertEqual(outcome, 'recorded-candidate-branch')
        pushes = [a for a in calls if 'push' in a]
        self.assertEqual(len(pushes), 1)
        self.assertEqual(pushes[0][-1], 'HEAD:refs/heads/registry-candidates/2026.12.0')
        self.assertNotIn('--force', pushes[0])


if __name__ == '__main__':
    unittest.main()
