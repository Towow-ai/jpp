"""Contracts for the GitHub issue listener's command interface."""

import contextlib
import importlib.util
import io
import json
import multiprocessing
import os
from pathlib import Path
import signal
import tempfile
import time
import unittest
from unittest import mock
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('issue_listener', ROOT / 'examples/issue-evidence/listen.py')
listener = importlib.util.module_from_spec(spec)
spec.loader.exec_module(listener)
spec = importlib.util.spec_from_file_location('issue_triage_contract', ROOT / 'tests/test_issue_triage_cli.py')
triage_contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(triage_contract)

ENABLED = '2026-11-30T00:00:00Z'


def issue(number, *, labels=(), body='Description', title=None, created='2026-11-30T00:00:01Z', pr=False):
    row = {'id': 100000 + number, 'number': number, 'created_at': created, 'title': title or f'Issue {number}',
           'body': body, 'labels': [{'name': name} for name in labels]}
    if pr:
        row['pull_request'] = {'url': 'https://example.invalid'}
    return row


class Response:
    def __init__(self, rows, next_page):
        self.data = json.dumps(rows).encode()
        self.headers = {'Link': '<https://api.github.com/ignored>; rel="next"'} if next_page else {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return self.data


class FakeGitHub:
    def __init__(self, rows, fail_page=None):
        self.rows = rows
        self.fail_page = fail_page

    def open(self, request, timeout):
        url = urlparse(request.full_url)
        assert (url.scheme, url.netloc, url.path) == ('https', 'api.github.com', '/repos/Towow-ai/jpp/issues')
        assert not request.has_header('Authorization')
        query = parse_qs(url.query)
        assert query['state'] == ['all']
        assert query['sort'] == ['created']
        assert query['direction'] == ['asc']
        assert query['per_page'] == ['100']
        page = int(query['page'][0])
        if page == self.fail_page:
            raise URLError('offline')
        start = (page - 1) * 100
        return Response(self.rows[start:start + 100], start + 100 < len(self.rows))


class ListenerCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        self.jpp = self.root / 'jpp'
        self.jpp.write_text(triage_contract.FAKE_JPP)
        self.jpp.chmod(0o755)

    def command(self, *args, github=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch('urllib.request.urlopen', side_effect=(github or FakeGitHub([])).open):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = listener.main(['--state', str(self.state), *args])
        return code, out.getvalue(), err.getvalue()

    def run_once(self, github, *options):
        return self.command('--once', '--jpp', str(self.jpp), *options, github=github)

    def status(self):
        code, out, err = self.command('--status')
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def show(self, number):
        code, out, err = self.command('--show', str(number))
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_pages_closed_issues_and_restart_keep_original_snapshot_and_queue(self):
        # More than one page; pull requests and issues before enablement are ignored.
        rows = [issue(i, pr=True) for i in range(1, 100)]
        rows += [issue(100, created='2026-11-29T23:59:59Z'),
                 issue(101, labels=['bug'], title='Bug', body='Initial description'),
                 issue(102, title='$(touch should-not-run)', body=None)]
        for row in rows:
            row['state'] = 'closed'
        code, _, err = self.run_once(FakeGitHub(rows), '--since', ENABLED, '--max-per-cycle', '0')
        self.assertEqual(code, 0, err)
        self.assertEqual([r['number'] for r in self.status()['issues']], [101, 102])
        snapshot = self.show(101)
        self.assertEqual(snapshot['queue'], 'bug-priority')
        self.assertEqual(snapshot['title'], 'Bug')
        self.assertEqual(snapshot['body'], 'Initial description')
        self.assertEqual(snapshot['github_id'], 100101)
        self.assertEqual(snapshot['url'], 'https://github.com/Towow-ai/jpp/issues/101')

        changed = [issue(101, labels=[], title='Edited', body='Later text'), issue(102, labels=['bug'])]
        code, _, err = self.run_once(FakeGitHub(changed), '--since', ENABLED, '--max-per-cycle', '2')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.show(101)['title'], 'Bug')
        rows = {r['number']: r for r in self.status()['issues']}
        self.assertEqual(rows[101]['queue'], 'bug-priority')
        self.assertEqual(rows[102]['queue'], 'general')
        self.assertEqual({r['status'] for r in rows.values()}, {'completed'})
        self.assertEqual(json.loads((Path(rows[101]['attempts'][0]['directory']) / 'result.json').read_text())['queue'],
                         'bug-priority')
        self.assertEqual(json.loads((Path(rows[102]['attempts'][0]['directory']) / 'result.json').read_text())['queue'],
                         'general')
        self.assertFalse((self.root / 'should-not-run').exists())
        code, _, err = self.run_once(FakeGitHub(changed))
        self.assertEqual(code, 0, err)
        self.assertEqual([len(r['attempts']) for r in self.status()['issues']], [1, 1])

    def test_failed_page_keeps_received_items_and_retry_fetches_remaining_items(self):
        rows = [issue(1)] + [issue(i, pr=True) for i in range(2, 101)] + [issue(101)]
        code, _, _ = self.run_once(FakeGitHub(rows, fail_page=2), '--since', ENABLED, '--max-per-cycle', '0')
        self.assertNotEqual(code, 0)
        self.assertEqual([r['number'] for r in self.status()['issues']], [1])
        # Page one is no longer available, so recovery must continue at page two.
        code, _, err = self.run_once(FakeGitHub(rows, fail_page=1), '--max-per-cycle', '0')
        self.assertEqual(code, 0, err)
        self.assertEqual([r['number'] for r in self.status()['issues']], [1, 101])

    def test_killed_listener_marks_inflight_attempt_interrupted_without_rerunning_it(self):
        marker = self.root / 'started'
        self.jpp.write_text('#!/usr/bin/env python3\nfrom pathlib import Path\nimport time\n'
                            f'Path({str(marker)!r}).write_text("started")\ntime.sleep(60)\n')

        def run_worker():
            os.setsid()
            result = self.run_once(FakeGitHub([issue(1)]), '--since', ENABLED)
            (self.root / 'worker-result').write_text(repr(result))

        worker = multiprocessing.get_context('fork').Process(target=run_worker)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not marker.exists() and time.monotonic() < deadline and worker.is_alive():
                time.sleep(0.02)
            details = (self.root / 'worker-result')
            self.assertTrue(marker.exists(), details.read_text() if details.exists() else 'classification did not start')
        finally:
            if worker.is_alive():
                os.killpg(worker.pid, signal.SIGKILL)
            worker.join(5)

        self.jpp.write_text(triage_contract.FAKE_JPP)
        code, _, err = self.run_once(FakeGitHub([issue(1)]))
        self.assertEqual(code, 0, err)
        row = self.status()['issues'][0]
        self.assertEqual(row['status'], 'interrupted')
        self.assertEqual([attempt['status'] for attempt in row['attempts']], ['interrupted'])

    def test_failed_classification_is_preserved_and_requires_explicit_retry(self):
        self.jpp.write_text('#!/usr/bin/env python3\nraise SystemExit(1)\n')
        code, _, _ = self.run_once(FakeGitHub([issue(1)]), '--since', ENABLED)
        self.assertNotEqual(code, 0)
        first = self.status()['issues'][0]
        self.assertEqual(first['status'], 'failed')
        self.assertTrue(Path(first['attempts'][0]['directory']).exists())
        self.jpp.write_text(triage_contract.FAKE_JPP)
        code, _, err = self.run_once(FakeGitHub([issue(1)]))
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.status()['issues'][0]['attempts']), 1)
        code, _, err = self.command('--retry', '1')
        self.assertEqual(code, 0, err)
        code, _, err = self.run_once(FakeGitHub([issue(1)]))
        self.assertEqual(code, 0, err)
        after = self.status()['issues'][0]
        self.assertEqual(after['status'], 'completed')
        self.assertEqual([a['status'] for a in after['attempts']], ['failed', 'completed'])

    def test_start_time_is_persistent_and_cannot_be_changed(self):
        code, _, err = self.run_once(FakeGitHub([]))
        self.assertNotEqual(code, 0)
        code, _, err = self.run_once(FakeGitHub([]), '--since', ENABLED)
        self.assertEqual(code, 0, err)
        code, _, err = self.run_once(FakeGitHub([]), '--since', ENABLED)
        self.assertEqual(code, 0, err)
        code, _, _ = self.run_once(FakeGitHub([]), '--since', '2026-11-30T00:00:01Z')
        self.assertNotEqual(code, 0)
        self.assertEqual(self.status()['enabled_since'], ENABLED)


if __name__ == '__main__':
    unittest.main()
