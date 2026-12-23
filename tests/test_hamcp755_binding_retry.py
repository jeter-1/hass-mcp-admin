"""HAMCP-755: a release refused before its reviewed binding is retried once.

A scheduled Core-evidence run treated every O3 refusal as terminal; only a
``workflow_dispatch`` naming the release retried it. So a release refused
before its binding merged (2026.12.2: refused 2026-12-11 on a head without
it, bound by HAMCP-698 later) was never selected again on schedule.

Ruling (architect, D5 option A): a scheduled run retries a refused release
once per binding. It retries only when ``REVIEWED_CORE_BINDINGS`` holds the
release now and every refusal of it ran on a head whose
``scripts/core_lane_bindings.py`` lacked that binding, checked through the
contents API at each refusal's exact head. The file is parsed, never run. A
refusal on a head that held the binding stays terminal, so there is no daily
loop. Any doubt (a read failure, a malformed file, a refusal without an exact
head, too many heads) keeps today's terminal refusal.

Offline: the GitHub API is a fake, the release is synthetic (2026.11.99) and
its binding is patched in for the test only.
"""
import base64
import copy
import io
import os
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import core_release_evidence as e
import core_evidence_workflow as w
import core_lane_bindings as lanes

RELEASE = '2026.11.99'
BINDINGS_PATH = 'scripts/core_lane_bindings.py'
BINDINGS = (ROOT / BINDINGS_PATH).read_bytes()
HEAD_A = 'a1' * 20
HEAD_B = 'b2' * 20
RUN = {'GITHUB_RUN_ID': '755', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': 'c3' * 20}
SYNTHETIC_BINDING = lanes.CoreBinding(None, lanes.CHILD_DEVICE_NAME_PARTS, True, '9.2.0')


class Selected(Exception):
    """prepare went on to read the selected release's sources."""


def bindings_file(*, bound, raw=None):
    if raw is None:
        raw = BINDINGS
        if bound:
            line = ('\n    "' + RELEASE + '": CoreBinding(None, CHILD_DEVICE_NAME_PARTS, True, "9.2.0"),\n}\n').encode()
            assert raw.count(b'\n}\n') >= 1
            raw = raw.replace(b'\n}\n', line, 1)
            assert ('"' + RELEASE + '"').encode() in raw
    # As the contents API sends it: base64 wrapped every 60 characters, size the decoded length
    # (Cursor #758 r1 R1-B64).
    encoded = base64.b64encode(raw).decode()
    content = ''.join(encoded[i:i + 60] + '\n' for i in range(0, len(encoded), 60))
    return {'type': 'file', 'encoding': 'base64', 'path': BINDINGS_PATH, 'size': len(raw),
            'content': content}


def canary(sentinel, *, key, where):
    """A bindings file that writes ``sentinel`` only if it is executed or its values evaluated."""
    call = '__import__("pathlib").Path(' + repr(str(sentinel)) + ').write_text("ran")'
    if where == 'module':
        return (call + '\nREVIEWED_CORE_BINDINGS = {"' + key + '": None}\n').encode()
    return ('REVIEWED_CORE_BINDINGS = {"' + key + '": ' + call + '}\n').encode()


def run(run_id, head, *, refused=True, status='completed', conclusion='failure', attempt=False):
    return {'id': run_id, 'created_at': '2026-11-02', 'status': status, 'conclusion': conclusion,
            'head_sha': head, 'refused': refused, 'attempt': attempt}


class BindingRetry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT / '.artifacts').mkdir(exist_ok=True)

    def prepare(self, runs, *, contents=None, bound_now=True, event='schedule', requested=None):
        """Run the scheduled detector; return (selected, outputs, summary, contents reads)."""
        contents = contents or {}
        reads = []

        def api(endpoint, **kwargs):
            if '/releases?' in endpoint:
                return [{'tag_name': RELEASE, 'published_at': '2026-11-01T00:00:00Z'}]
            if endpoint.endswith('/releases/tags/' + RELEASE):
                return {'tag_name': RELEASE, 'published_at': '2026-11-01'}
            if '/git/ref/heads/' in endpoint:
                return None
            if '/workflows/' in endpoint:
                return {'workflow_runs': [{k: v for k, v in r.items() if k not in ('refused', 'attempt')}
                                          for r in runs]}
            if '/artifacts?' in endpoint:
                return {'artifacts': []}
            if '/jobs?' in endpoint:
                r = next(r for r in runs if f"/runs/{r['id']}/" in endpoint)
                jobs = []
                if r['refused']:
                    jobs.append({'name': 'core-release-refused-' + RELEASE, 'conclusion': 'failure'})
                if r['attempt']:
                    jobs.append({'name': 'core-release-attempt-' + RELEASE, 'conclusion': r['conclusion']})
                return {'jobs': jobs}
            if '/contents/' in endpoint:
                reads.append(endpoint)
                prefix = f'repos/{w.REPOSITORY}/contents/{BINDINGS_PATH}?ref='
                self.assertTrue(endpoint.startswith(prefix), endpoint)
                answer = contents[endpoint[len(prefix):]]
                if isinstance(answer, Exception):
                    raise answer
                return copy.deepcopy(answer)
            raise AssertionError(endpoint)

        with tempfile.TemporaryDirectory(dir=ROOT / '.artifacts') as tmp:
            directory = Path(tmp)
            env = {**RUN, 'GITHUB_REF': 'refs/heads/main', 'GITHUB_REPOSITORY': w.REPOSITORY,
                   'GITHUB_EVENT_NAME': event, 'GITHUB_OUTPUT': str(directory / 'outputs'),
                   'GITHUB_STEP_SUMMARY': str(directory / 'summary')}
            registry = (ROOT / 'upstream-trust/ha-core-release-registry.json').read_bytes()
            binding = {RELEASE: SYNTHETIC_BINDING} if bound_now else {}
            with patch.dict(os.environ, env, clear=True), \
                    patch.dict(lanes.REVIEWED_CORE_BINDINGS, binding), \
                    patch.object(w, 'registry_input', return_value=(registry, False)), \
                    patch.object(w, 'github', side_effect=api), \
                    patch.object(w, 'source', side_effect=Selected), \
                    patch.object(w, 'image_provenance', side_effect=AssertionError('no image read')):
                try:
                    w.prepare(directory, False, requested)
                    selected = False
                except Selected:
                    selected = True
            outputs = None
            if (directory / 'outputs').exists():
                outputs = dict(line.split('=', 1) for line in (directory / 'outputs').read_text().splitlines())
            text = (directory / 'summary').read_text() if (directory / 'summary').exists() else ''
            return selected, outputs, text, reads

    def assert_not_selected(self, outputs):
        self.assertIsNotNone(outputs)
        self.assertEqual(outputs['release'], 'none')
        self.assertEqual(outputs['refused'], 'false')
        self.assertEqual(outputs['run'], 'false')

    def read_of(self, head):
        return f'repos/{w.REPOSITORY}/contents/{BINDINGS_PATH}?ref={head}'

    def test_a_release_refused_before_its_binding_is_retried_on_schedule(self):
        good = bindings_file(bound=False)
        self.assertIn('\n', good['content'].rstrip('\n'))  # a wrapped body clears the decode
        selected, outputs, text, reads = self.prepare(
            [run(278, HEAD_A)], contents={HEAD_A: good})
        self.assertTrue(selected)
        self.assertIsNone(outputs)
        self.assertEqual(reads, [self.read_of(HEAD_A)])
        self.assertIn('Retrying ' + RELEASE, text)
        # Every refusal is checked, one read per distinct head.
        selected, _, _, reads = self.prepare(
            [run(279, HEAD_B), run(278, HEAD_A), run(277, HEAD_A)],
            contents={HEAD_A: bindings_file(bound=False), HEAD_B: bindings_file(bound=False)})
        self.assertTrue(selected)
        self.assertEqual(sorted(reads), sorted([self.read_of(HEAD_A), self.read_of(HEAD_B)]))

    def test_no_retry_without_a_binding_now(self):
        # Today's behaviour: the refusal stays terminal, and nothing is read.
        selected, outputs, _, reads = self.prepare(
            [run(278, HEAD_A)], contents={HEAD_A: bindings_file(bound=False)}, bound_now=False)
        self.assertFalse(selected)
        self.assert_not_selected(outputs)
        self.assertEqual(reads, [])

    def test_an_unbound_refused_release_raises_a_warning(self):
        """HAMCP-867: the later schedule skips every job, so it must say why."""
        for bound, refused, warned in ((False, True, True), (False, False, False), (True, True, False)):
            with self.subTest(bound=bound, refused=refused):
                output = io.StringIO()
                with redirect_stdout(output):
                    _, _, text, _ = self.prepare([run(278, HEAD_A, refused=refused, attempt=not refused,
                                                      conclusion='failure' if refused else 'success')],
                                                 contents={HEAD_A: bindings_file(bound=True)}, bound_now=bound)
                expected = ('Core ' + RELEASE + ' was refused and has no reviewed binding: no evidence runs for it '
                            'until a binding PR reaches main.')
                self.assertEqual(('::warning::' + expected) in output.getvalue().splitlines(), warned)
                self.assertEqual(expected in text, warned)

    def test_the_warning_is_only_for_a_release_waiting_on_its_binding(self):
        refused = {'release': RELEASE, 'status': 'completed', 'conclusion': 'failure', 'outcome': 'refused'}
        other = {**refused, 'release': '2026.11.98'}
        pending = {**refused, 'status': 'in_progress', 'conclusion': None, 'outcome': 'attempt'}
        passed = {**refused, 'conclusion': 'success', 'outcome': 'attempt'}
        cases = (('refused', [refused], (), True),
                 ("another release's refusal", [other], (), False),
                 ("another release's success", [refused, {**passed, 'release': '2026.11.98'}], (), True),
                 ('revoked', [refused], (RELEASE,), False),
                 ('pending', [refused, pending], (), False),
                 ('succeeded', [refused, passed], (), False),
                 ('failed without a refusal', [{**refused, 'outcome': 'attempt'}], (), False))
        for name, runs, denied, warned in cases:
            with self.subTest(name):
                self.assertEqual(w.unbound_refusal(RELEASE, runs, frozenset(denied)) is not None, warned)

    def test_prepare_raises_no_warning_for_a_revoked_release(self):
        output = io.StringIO()
        with patch.object(w, 'denied_core_versions', return_value=frozenset({RELEASE})), redirect_stdout(output):
            _, _, text, _ = self.prepare([run(278, HEAD_A)], contents={}, bound_now=False)
        self.assertNotIn('::warning::', output.getvalue())
        self.assertNotIn('has no reviewed binding', text)

    def test_a_refusal_on_a_head_with_the_binding_stays_terminal(self):
        # The retry's own refusal ran with the binding: no second retry, no daily loop.
        for history in ([run(279, HEAD_B), run(278, HEAD_A)], [run(279, HEAD_B)]):
            with self.subTest(runs=[r['id'] for r in history]):
                selected, outputs, _, _ = self.prepare(
                    history,
                    contents={HEAD_A: bindings_file(bound=False), HEAD_B: bindings_file(bound=True)})
                self.assertFalse(selected)
                self.assert_not_selected(outputs)

    def test_the_retry_runs_once(self):
        # The retried run is in flight, then succeeds: neither is selected again.
        contents = {HEAD_A: bindings_file(bound=False), HEAD_B: bindings_file(bound=True)}
        for later in (run(279, HEAD_B, refused=False, attempt=True, status='in_progress', conclusion=None),
                      run(279, HEAD_B, refused=False, attempt=True, conclusion='success')):
            with self.subTest(status=later['status'], conclusion=later['conclusion']):
                selected, outputs, _, _ = self.prepare([later, run(278, HEAD_A)], contents=contents)
                self.assertFalse(selected)
                self.assert_not_selected(outputs)

    def test_a_contents_failure_gives_no_retry(self):
        def raw(text):
            return bindings_file(bound=False, raw=text.encode())

        good = bindings_file(bound=False)
        failures = {
            'read failed': ValueError('GitHub read failed'),
            'not a file': {**good, 'type': 'dir'},
            'not base64': {**good, 'encoding': 'utf-8'},
            'other path': {**good, 'path': 'scripts/other.py'},
            'size mismatch': {**good, 'size': good['size'] + 1},
            'size not int': {**good, 'size': str(good['size'])},
            # A readable unbound file, refused only for its size.
            'oversize': bindings_file(bound=False, raw=BINDINGS + b'#' * (1024 * 1024)),
            'no content': {k: v for k, v in good.items() if k != 'content'},
            'not a mapping': [good],
            'not python': raw('REVIEWED_CORE_BINDINGS = {\n'),
            'not utf-8': bindings_file(bound=False, raw=b'\xff\xfe = {}\n'),
            'no bindings': raw('OTHER = {}\n'),
            'not a literal': raw('REVIEWED_CORE_BINDINGS = dict()\n'),
            'unpacked entry': raw('BASE = {}\nREVIEWED_CORE_BINDINGS = {**BASE}\n'),
            'computed key': raw('V = "x"\nREVIEWED_CORE_BINDINGS = {V: None}\n'),
            'number key': raw('REVIEWED_CORE_BINDINGS = {1: None}\n'),
            'assigned twice': raw('REVIEWED_CORE_BINDINGS = {}\nREVIEWED_CORE_BINDINGS = {}\n'),
            'chained target': raw('A = REVIEWED_CORE_BINDINGS = {}\n'),
            'added later': raw('REVIEWED_CORE_BINDINGS = {}\nREVIEWED_CORE_BINDINGS["' + RELEASE + '"] = 1\n'),
            'updated later': raw('REVIEWED_CORE_BINDINGS = {}\nREVIEWED_CORE_BINDINGS.update(x=1)\n'),
            'annotated': raw('REVIEWED_CORE_BINDINGS: dict = {}\n'),
        }
        for name, answer in failures.items():
            with self.subTest(failure=name):
                selected, outputs, text, reads = self.prepare([run(278, HEAD_A)], contents={HEAD_A: answer})
                self.assertFalse(selected)
                self.assert_not_selected(outputs)
                self.assertEqual(reads, [self.read_of(HEAD_A)])
                self.assertIn('stays terminal', text)
        # One unreadable head among readable ones still refuses the retry.
        selected, outputs, _, _ = self.prepare(
            [run(279, HEAD_B), run(278, HEAD_A)],
            contents={HEAD_A: bindings_file(bound=False), HEAD_B: ValueError('GitHub read failed')})
        self.assertFalse(selected)
        self.assert_not_selected(outputs)

    def test_a_refusal_without_an_exact_head_gives_no_retry(self):
        for head in (None, '', HEAD_A[:12], HEAD_A.upper(), HEAD_A + '0', '../main', 7):
            with self.subTest(head=head):
                selected, outputs, text, reads = self.prepare(
                    [run(278, head)], contents={HEAD_A: bindings_file(bound=False)})
                self.assertFalse(selected)
                self.assert_not_selected(outputs)
                self.assertEqual(reads, [])
                self.assertIn('stays terminal', text)

    def test_contents_reads_are_bounded(self):
        heads = [f'{index:040x}' for index in range(1, 12)]
        selected, outputs, text, reads = self.prepare(
            [run(300 + index, head) for index, head in enumerate(heads)],
            contents={head: bindings_file(bound=False) for head in heads})
        self.assertFalse(selected)
        self.assert_not_selected(outputs)
        self.assertEqual(reads, [])
        self.assertIn('stays terminal', text)
        # Ten distinct heads are still read and retried.
        selected, _, _, reads = self.prepare(
            [run(300 + index, head) for index, head in enumerate(heads[:10])],
            contents={head: bindings_file(bound=False) for head in heads})
        self.assertTrue(selected)
        self.assertEqual(len(reads), 10)

    def test_an_explicit_dispatch_retries_as_today_without_reads(self):
        selected, _, _, reads = self.prepare(
            [run(278, HEAD_B)], contents={HEAD_B: bindings_file(bound=True)},
            event='workflow_dispatch', requested=RELEASE)
        self.assertTrue(selected)
        self.assertEqual(reads, [])

    def test_the_parser_reads_todays_bindings_file(self):
        # The check parses the same file CI imports; the keys agree.
        self.assertEqual(e.bound_releases(BINDINGS), frozenset(lanes.REVIEWED_CORE_BINDINGS))
        self.assertIn(RELEASE, e.bound_releases(base64.b64decode(bindings_file(bound=True)['content'])))
        self.assertNotIn(RELEASE, e.bound_releases(BINDINGS))

    def test_the_parser_never_executes_the_bindings_file(self):
        # Cursor #758 r1 R1-EXEC: parsed, never run. A call at module level or in a dict value
        # writes the sentinel only if the file is executed or its values evaluated.
        with tempfile.TemporaryDirectory(dir=ROOT / '.artifacts') as tmp:
            sentinel = Path(tmp) / 'executed'
            for where in ('module', 'value'):
                with self.subTest(where=where):
                    self.assertEqual(e.bound_releases(canary(sentinel, key=RELEASE, where=where)),
                                     frozenset({RELEASE}))
                    self.assertFalse(sentinel.exists())
                    # Through the scheduled retry path too: the head lacks the binding, so it retries.
                    selected, _, _, reads = self.prepare([run(278, HEAD_A)], contents={
                        HEAD_A: bindings_file(bound=False, raw=canary(sentinel, key='2026.10.3', where=where))})
                    self.assertTrue(selected)
                    self.assertEqual(reads, [self.read_of(HEAD_A)])
                    self.assertFalse(sentinel.exists())

    def test_the_parser_refuses_each_shape_it_cannot_read_exactly(self):
        # Refused by the parser's own checks, not by an incidental error later.
        for text in ('OTHER = {}\n', 'REVIEWED_CORE_BINDINGS = dict()\n',
                     'REVIEWED_CORE_BINDINGS = sorted([])\n',
                     'BASE = {}\nREVIEWED_CORE_BINDINGS = {**BASE}\n',
                     'V = "x"\nREVIEWED_CORE_BINDINGS = {V: None}\n', 'REVIEWED_CORE_BINDINGS = {1: None}\n',
                     'REVIEWED_CORE_BINDINGS = {}\nREVIEWED_CORE_BINDINGS = {}\n',
                     'REVIEWED_CORE_BINDINGS = {"a": 1}\nREVIEWED_CORE_BINDINGS = {"b": 1}\n',
                     'A = REVIEWED_CORE_BINDINGS = {}\n',
                     'REVIEWED_CORE_BINDINGS = {}\nREVIEWED_CORE_BINDINGS["' + RELEASE + '"] = 1\n',
                     'REVIEWED_CORE_BINDINGS = {}\nREVIEWED_CORE_BINDINGS.update(x=1)\n',
                     'REVIEWED_CORE_BINDINGS: dict = {}\n'):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, 'reviewed binding'):
                    e.bound_releases(text.encode())

    def test_observed_attempts_keep_the_run_head(self):
        jobs = [{'name': 'core-release-refused-' + RELEASE, 'conclusion': 'failure'}]
        (attempt,) = w.observed_attempts(
            {'status': 'completed', 'conclusion': 'failure', 'head_sha': HEAD_A}, [], jobs)
        self.assertEqual(attempt['head_sha'], HEAD_A)
        self.assertEqual(attempt['outcome'], 'refused')


if __name__ == '__main__':
    unittest.main()
