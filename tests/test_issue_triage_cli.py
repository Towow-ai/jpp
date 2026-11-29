"""Behavioral contracts for the issue classification command."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
COMMAND = ROOT / "examples/issue-evidence/classify.py"

# A deterministic stand-in for the external J++ process. It returns complete
# reports and ledgers for a mixture of outcomes, without using an API account.
FAKE_JPP = r'''#!/usr/bin/env python3
import json
from pathlib import Path
import sys

args = sys.argv[1:]
program = Path(args[1]).name
def path(opt): return Path(args[args.index(opt) + 1])
data = json.loads(path('--input').read_text())
rows = data['rows']
out = []
pending = []
dropped = []
events = []
for i, row in enumerate(rows):
    ident = row['id']
    key = 'key-' + ident
    if program == 'evidence_compare.jpp':
        category = {'selected': 'bug report', 'retained': 'feature request',
                    'already': 'bug report', 'unresolved': None,
                    'tie-review': 'documentation problem',
                    'rejudge-tie': 'bug report', 'fail-gate': 'bug report',
                    'fail-baseline': None, 'fail-dropped': None}.get(ident, 'bug report')
        if ident in ('unresolved', 'fail-baseline'):
            pending.append({'pos': i, 'cause': 'budget' if ident == 'fail-baseline' else 'tie'})
        if ident == 'fail-dropped':
            dropped.append({'pos': i, 'exit': 'unsure(absent)'})
        out.append({'id': ident, 'category': category, 'initial_key': key, 'resolved_keys': []})
        if ident == 'already':
            events.append({'entry': {'Enrich': {'of': [key], 'got': True}}})
        declared = 'hush-evidence-category'
    elif program == 'review_gate.jpp':
        if any(set(r) != {'id', 'title', 'category'} for r in rows):
            raise SystemExit('gate received unexpected material')
        decision = {'selected': 'yes', 'retained': 'no', 'tie-review': 'undecided',
                    'rejudge-tie': 'yes', 'fail-gate': 'undecided'}.get(ident, 'yes')
        cause = 'absent' if ident == 'fail-gate' else ('tie' if decision == 'undecided' else None)
        out.append({'id': ident, 'decision': decision, 'cause': cause, 'key': key})
        declared = 'hush-review-existing-category'
    elif program == 'review_rejudge.jpp':
        category = None if ident == 'rejudge-tie' else 'support question'
        if category is None:
            pending.append({'pos': i, 'cause': 'tie'})
        out.append({'id': ident, 'category': category, 'initial_key': key, 'resolved_keys': []})
        declared = 'hush-evidence-category'
    else:
        raise SystemExit('unknown program')
    receipt_key = 'unrelated-' + ident if ident == 'missing-primary' else key
    events.append({'entry': {'Judge': {'key': receipt_key, 'calib_ref': {'declared': declared},
                                        'call': i + 1, 'tokens': 1, 'cost': 0.000000042,
                                        'reused_from': None}}})
report = {'status': 'returned', 'value': {'rows': out, 'pending': pending, 'dropped': dropped},
          'cost': {'calls': len(rows) + int(any(r['id'] == 'extra-call' for r in rows)),
                   'tokens': len(rows), 'usd': len(rows) * 0.000000042}}
path('--output').write_text(json.dumps(report))
path('--ledger-out').write_text('\n'.join(json.dumps(e) for e in events) + '\n')
'''


class IssueTriageCommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.jpp = self.dir / "jpp"
        self.jpp.write_text(FAKE_JPP)
        self.jpp.chmod(0o755)

    def run_command(self, ids, *options):
        input_path = self.dir / "issues.json"
        input_path.write_text(json.dumps({"issues": [
            {"id": ident, "title": "Title " + ident, "body": "Body " + ident}
            for ident in ids
        ]}))
        out = self.dir / "run"
        proc = subprocess.run([sys.executable, str(COMMAND), "--input", str(input_path),
                               "--out", str(out), "--jpp", str(self.jpp), *options],
                              capture_output=True, text=True)
        return proc, out

    def test_general_default_reviews_only_eligible_and_preserves_unresolved(self):
        ids = ['selected', 'retained', 'already', 'unresolved', 'tie-review', 'rejudge-tie']
        proc, out = self.run_command(ids)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads((out / 'result.json').read_text())
        self.assertEqual(result['queue'], 'general')
        rows = {row['id']: row for row in result['issues']}
        self.assertEqual([r['id'] for r in result['issues']], ids)
        self.assertEqual(rows['selected']['category'], 'support question')
        self.assertEqual(rows['selected']['review'], 'yes')
        self.assertEqual(rows['retained']['category'], 'feature request')
        self.assertEqual(rows['retained']['review'], 'no')
        self.assertEqual(rows['already']['category'], 'bug report')
        self.assertEqual(rows['already']['review'], 'not_eligible')
        self.assertTrue(rows['already']['body_used'])
        self.assertIsNone(rows['unresolved']['category'])
        self.assertEqual(rows['unresolved']['review'], 'not_eligible')
        self.assertEqual(rows['tie-review']['category'], 'documentation problem')
        self.assertEqual(rows['tie-review']['review'], 'undecided')
        self.assertIsNone(rows['rejudge-tie']['category'])
        self.assertEqual(rows['rejudge-tie']['review'], 'yes')
        self.assertTrue(rows['rejudge-tie']['body_used'])
        self.assertEqual(result['cost']['calls'], 12)

    def test_bug_priority_keeps_baseline_and_records_body_use(self):
        proc, out = self.run_command(['selected', 'already', 'unresolved'], '--queue', 'bug-priority')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads((out / 'result.json').read_text())
        self.assertEqual(result['queue'], 'bug-priority')
        rows = {row['id']: row for row in result['issues']}
        self.assertEqual(rows['selected']['category'], 'bug report')
        self.assertEqual(rows['selected']['review'], 'not_applied')
        self.assertFalse(rows['selected']['body_used'])
        self.assertTrue(rows['already']['body_used'])
        self.assertIsNone(rows['unresolved']['category'])
        self.assertEqual(result['cost']['calls'], 3)

    def test_technical_failures_do_not_return_successful_classifications(self):
        proc, out = self.run_command(['fail-gate'])
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((out / 'result.json').exists())
        self.assertTrue(any(out.rglob('ledger.jsonl')))

    def test_completed_result_with_unrecorded_attempt_marks_cost_incomplete(self):
        proc, out = self.run_command(['extra-call'], '--queue', 'bug-priority')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads((out / 'result.json').read_text())
        self.assertEqual(result['issues'][0]['category'], 'bug report')
        self.assertEqual(result['cost']['calls'], 2)
        self.assertEqual(result['cost']['unverified_attempts'], 1)
        self.assertFalse(result['cost']['usd_is_complete'])

    def test_missing_primary_judgment_remains_a_failure(self):
        proc, out = self.run_command(['missing-primary'], '--queue', 'bug-priority')
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((out / 'result.json').exists())
        self.assertTrue(any(out.rglob('ledger.jsonl')))

    def test_dropped_technical_exit_remains_a_failure(self):
        proc, out = self.run_command(['fail-dropped'], '--queue', 'bug-priority')
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((out / 'result.json').exists())
        self.assertTrue(any(out.rglob('ledger.jsonl')))

    def test_invalid_inputs_do_not_start_a_run(self):
        proc, out = self.run_command(['duplicate', 'duplicate'])
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(out.exists())

    def test_missing_body_keeps_title_result_without_claiming_a_body_read(self):
        input_path = self.dir / 'missing.json'
        input_path.write_text(json.dumps({'issues': [{'id': 'missing', 'title': 'Only a title'}]}))
        out = self.dir / 'missing-run'
        proc = subprocess.run([sys.executable, str(COMMAND), '--input', str(input_path),
                               '--out', str(out), '--jpp', str(self.jpp)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        row = json.loads((out / 'result.json').read_text())['issues'][0]
        self.assertEqual(row['category'], 'bug report')
        self.assertFalse(row['body_available'])
        self.assertFalse(row['body_used'])
        self.assertFalse(row['rejudged'])

    def test_empty_body_keeps_title_result_without_claiming_a_body_read(self):
        input_path = self.dir / 'empty.json'
        input_path.write_text(json.dumps({'issues': [{'id': 'empty', 'title': 'Only a title', 'body': '  '}]}))
        out = self.dir / 'empty-run'
        proc = subprocess.run([sys.executable, str(COMMAND), '--input', str(input_path),
                               '--out', str(out), '--jpp', str(self.jpp)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        row = json.loads((out / 'result.json').read_text())['issues'][0]
        self.assertEqual(row['category'], 'bug report')
        self.assertFalse(row['body_available'])
        self.assertFalse(row['body_used'])
        self.assertFalse(row['rejudged'])


if __name__ == '__main__':
    unittest.main()
