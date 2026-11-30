#!/usr/bin/env python3
"""Poll the public J++ GitHub issues and retain each first-seen classification."""

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib import error, parse, request


REPOSITORY = 'Towow-ai/jpp'
ISSUES_API = 'https://api.github.com/repos/Towow-ai/jpp/issues'
CLASSIFIER = Path(__file__).resolve().parent / 'classify.py'
FORMAT = '%Y-%m-%dT%H:%M:%SZ'
FULL_SCAN_INTERVAL = timedelta(hours=24)
MAX_PAGES = 10000


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def timestamp(value):
    try:
        parsed = datetime.strptime(value, FORMAT).replace(tzinfo=timezone.utc)
        if parsed.strftime(FORMAT) != value:
            raise ValueError
        return parsed
    except (TypeError, ValueError):
        raise ValueError('timestamps must use UTC YYYY-MM-DDTHH:MM:SSZ') from None


def now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def stamp(value):
    return value.astimezone(timezone.utc).strftime(FORMAT)


def open_state(folder, since=None, initialize=False):
    db = folder / 'listener.sqlite3'
    if not db.exists():
        if not initialize or not since:
            raise ValueError('new state requires --once and --since')
        timestamp(since)
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if folder.stat().st_mode & 0o077:
        raise ValueError('state directory must be accessible only to its owner (0700)')
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys = ON')
    con.executescript('''
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS issues (
            number INTEGER PRIMARY KEY, github_id INTEGER NOT NULL, created_at TEXT NOT NULL, received_at TEXT NOT NULL,
            title TEXT NOT NULL, body TEXT, labels TEXT NOT NULL, queue TEXT NOT NULL,
            status TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS attempts (
            number INTEGER NOT NULL REFERENCES issues(number), attempt INTEGER NOT NULL,
            started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
            directory TEXT NOT NULL, log TEXT NOT NULL, error TEXT,
            PRIMARY KEY (number, attempt)
        );
    ''')
    saved = con.execute("SELECT value FROM settings WHERE key='enabled_since'").fetchone()
    if saved is None:
        if not initialize or not since:
            con.close()
            raise ValueError('state has no enablement time')
        with con:
            con.executemany('INSERT INTO settings(key, value) VALUES (?, ?)',
                            [('enabled_since', since), ('repository', REPOSITORY)])
        saved = {'value': since}
    if since and stamp(timestamp(since)) != saved['value']:
        con.close()
        raise ValueError('--since does not match the existing enablement time')
    repo = con.execute("SELECT value FROM settings WHERE key='repository'").fetchone()
    if repo is None or repo['value'] != REPOSITORY:
        con.close()
        raise ValueError('state belongs to a different repository')
    return con


def setting(con, key):
    row = con.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return row['value'] if row else None


def set_setting(con, key, value):
    con.execute('INSERT INTO settings(key,value) VALUES(?,?) '
                'ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))


def record_rate_limit(con, headers):
    current = now()
    delays = []
    try:
        delays.append(int(headers.get('Retry-After', '')))
    except (TypeError, ValueError):
        pass
    try:
        if headers.get('X-RateLimit-Remaining') == '0':
            delays.append(int(headers.get('X-RateLimit-Reset', '')) - int(current.timestamp()))
    except (TypeError, ValueError):
        pass
    delay = max(1, max(delays) if delays else 900)
    try:
        until = current + timedelta(seconds=delay)
    except OverflowError:
        until = datetime.max.replace(tzinfo=timezone.utc, microsecond=0)
    with con:
        set_setting(con, 'backoff_until', stamp(until))


def validate_issue(row):
    if not isinstance(row, dict):
        raise ValueError('GitHub returned an invalid issue')
    if 'pull_request' in row:
        return None
    number, github_id = row.get('number'), row.get('id')
    title, body, labels = row.get('title'), row.get('body'), row.get('labels')
    if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
        raise ValueError('GitHub returned an invalid issue number')
    if isinstance(github_id, bool) or not isinstance(github_id, int) or github_id <= 0:
        raise ValueError('GitHub returned an invalid issue ID')
    if not isinstance(title, str) or not title.strip() or (body is not None and not isinstance(body, str)):
        raise ValueError('GitHub returned an invalid issue title or body')
    if not isinstance(labels, list) or any(not isinstance(x, dict) or not isinstance(x.get('name'), str)
                                           for x in labels):
        raise ValueError('GitHub returned invalid issue labels')
    created = stamp(timestamp(row.get('created_at')))
    names = [x['name'] for x in labels]
    queue = 'bug-priority' if any(name.casefold() == 'bug' for name in names) else 'general'
    return number, github_id, created, title, body, names, queue


def scan(con):
    enabled = timestamp(setting(con, 'enabled_since'))
    in_progress = setting(con, 'scan_started')
    if in_progress:
        started = timestamp(in_progress)
        since = setting(con, 'scan_since')
        page = int(setting(con, 'scan_page'))
        full = setting(con, 'scan_full') == 'yes'
    else:
        started = now()
        last_full = setting(con, 'last_full_scan')
        full = not last_full or started - timestamp(last_full) >= FULL_SCAN_INTERVAL
        last_scan = setting(con, 'last_scan_started')
        floor = enabled if full or not last_scan else max(enabled, timestamp(last_scan))
        # The API filters on updated_at; include a whole second of overlap.
        since = stamp(floor - timedelta(seconds=1))
        page = 1
        with con:
            for key, value in [('scan_started', stamp(started)), ('scan_since', since),
                               ('scan_page', str(page)), ('scan_full', 'yes' if full else 'no')]:
                set_setting(con, key, value)
    while True:
        query = parse.urlencode({'state': 'all', 'sort': 'created', 'direction': 'asc',
                                 'per_page': 100, 'since': since, 'page': page})
        req = request.Request(ISSUES_API + '?' + query, headers={
            'Accept': 'application/vnd.github+json', 'User-Agent': 'jpp-issue-listener',
            'X-GitHub-Api-Version': '2022-11-28'})
        try:
            with request.build_opener(NoRedirect).open(req, timeout=30) as response:
                rows = json.loads(response.read())
                link = response.headers.get('Link', '')
        except error.HTTPError as exc:
            if exc.code in (403, 429):
                record_rate_limit(con, exc.headers or {})
            raise RuntimeError(f'GitHub returned HTTP {exc.code}; the next poll will retry') from None
        except (error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f'GitHub request failed ({type(exc).__name__}); the next poll will retry') from None
        if not isinstance(rows, list):
            raise ValueError('GitHub returned an invalid issue list')
        received = stamp(now())
        has_next = bool(re.search(r'<[^>]*>\s*;\s*rel="?next"?', link))
        if has_next and (not rows or page >= MAX_PAGES):
            raise RuntimeError('GitHub pagination did not finish; the next poll will retry')
        with con:
            for raw in rows:
                row = validate_issue(raw)
                if row is None:
                    continue
                number, github_id, created, title, body, labels, queue = row
                if timestamp(created) < enabled:
                    continue
                con.execute('INSERT OR IGNORE INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                            (number, github_id, created, received, title, body,
                             json.dumps(labels, ensure_ascii=False), queue, 'queued'))
            if has_next:
                set_setting(con, 'scan_page', str(page + 1))
            else:
                set_setting(con, 'last_scan_started', stamp(started))
                if full:
                    set_setting(con, 'last_full_scan', stamp(started))
                con.execute("DELETE FROM settings WHERE key IN "
                            "('scan_started','scan_since','scan_page','scan_full','backoff_until')")
        if not has_next:
            break
        page += 1
    return page


def recover_interrupted(con):
    with con:
        con.execute("UPDATE issues SET status='interrupted' WHERE status='running'")
        con.execute("UPDATE attempts SET status='interrupted', finished_at=?, error=? WHERE status='running'",
                    (stamp(now()), 'listener stopped while classification was running'))


def classify_pending(con, folder, jpp, limit):
    rows = con.execute("SELECT * FROM issues WHERE status='queued' ORDER BY created_at, number LIMIT ?",
                       (limit,)).fetchall()
    failures = 0
    for row in rows:
        number = row['number']
        previous = con.execute('SELECT COALESCE(MAX(attempt),0) AS n FROM attempts WHERE number=?',
                               (number,)).fetchone()['n']
        attempt = previous + 1
        parent = folder / 'runs' / str(number) / f'attempt-{attempt:04d}'
        inp, out, log = parent / 'input.json', parent / 'result', parent / 'listener.log'
        with con:
            con.execute("UPDATE issues SET status='running' WHERE number=?", (number,))
            con.execute('INSERT INTO attempts VALUES (?, ?, ?, NULL, ?, ?, ?, NULL)',
                        (number, attempt, stamp(now()), 'running', str(out), str(log)))
        reason = None
        try:
            parent.mkdir(mode=0o700, parents=True, exist_ok=False)
            with inp.open('x', encoding='utf-8') as stream:
                json.dump({'issues': [{'id': str(number), 'title': row['title'], 'body': row['body']}]},
                          stream, ensure_ascii=False)
                stream.write('\n')
            with log.open('x', encoding='utf-8') as stream:
                proc = subprocess.run([sys.executable, str(CLASSIFIER), '--input', str(inp),
                                       '--out', str(out), '--jpp', jpp, '--queue', row['queue']],
                                      stdout=stream, stderr=subprocess.STDOUT)
            if proc.returncode:
                reason = f'classification command exited {proc.returncode}'
            else:
                result = json.loads((out / 'result.json').read_text(encoding='utf-8'))
                if result.get('queue') != row['queue'] or [x.get('id') for x in result.get('issues', [])] != [str(number)]:
                    reason = 'classification result does not match its saved issue and queue'
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            reason = f'classification failed ({type(exc).__name__})'
        status = 'failed' if reason else 'completed'
        with con:
            con.execute('UPDATE issues SET status=? WHERE number=?', (status, number))
            con.execute('UPDATE attempts SET status=?, finished_at=?, error=? WHERE number=? AND attempt=?',
                        (status, stamp(now()), reason, number, attempt))
        if reason:
            failures += 1
            print(f'Issue {number}: {reason}; records: {parent}', file=sys.stderr)
        else:
            print(f'Issue {number}: completed; result: {out / "result.json"}')
    return failures


def status(con):
    result = {'repository': REPOSITORY, 'enabled_since': setting(con, 'enabled_since'),
              'last_scan_started': setting(con, 'last_scan_started'),
              'last_full_scan': setting(con, 'last_full_scan'),
              'backoff_until': setting(con, 'backoff_until'),
              'scan_in_progress': ({'started': setting(con, 'scan_started'),
                                    'since': setting(con, 'scan_since'),
                                    'page': int(setting(con, 'scan_page'))}
                                   if setting(con, 'scan_started') else None),
              'issues': []}
    for row in con.execute('SELECT number, created_at, received_at, queue, status FROM issues ORDER BY number'):
        item = dict(row)
        item['attempts'] = [dict(x) for x in con.execute(
            'SELECT attempt, started_at, finished_at, status, directory, log, error '
            'FROM attempts WHERE number=? ORDER BY attempt', (row['number'],))]
        result['issues'].append(item)
    return result


def show(con, number):
    row = con.execute('SELECT number, github_id, created_at, received_at, title, body, labels, queue, status '
                      'FROM issues WHERE number=?', (number,)).fetchone()
    if row is None:
        raise ValueError('issue has not been received')
    item = dict(row)
    item['labels'] = json.loads(item['labels'])
    item['url'] = f'https://github.com/{REPOSITORY}/issues/{number}'
    return item


def retry(con, number):
    row = con.execute('SELECT status FROM issues WHERE number=?', (number,)).fetchone()
    if row is None or row['status'] not in ('failed', 'interrupted'):
        raise ValueError('only a failed or interrupted issue can be retried')
    with con:
        con.execute("UPDATE issues SET status='queued' WHERE number=?", (number,))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True, help='private persistent state directory')
    parser.add_argument('--since', help='enablement time in UTC, required only on first run')
    parser.add_argument('--jpp', default='jpp', help='live-enabled native J++ executable')
    parser.add_argument('--max-per-cycle', type=int, default=1, help='maximum classifications per poll (0: fetch only)')
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument('--once', action='store_true', help='poll once and process queued issues')
    actions.add_argument('--status', action='store_true', help='show state and attempt paths as JSON')
    actions.add_argument('--show', type=int, metavar='NUMBER', help='show the first-received issue snapshot')
    actions.add_argument('--retry', type=int, metavar='NUMBER', help='queue one failed or interrupted issue for retry')
    args = parser.parse_args(argv)
    old_umask = os.umask(0o077)
    con = None
    try:
        if args.max_per_cycle < 0:
            raise ValueError('--max-per-cycle must be nonnegative')
        folder = args.state.expanduser().absolute()
        if not (folder / 'listener.sqlite3').exists() and (not args.once or not args.since):
            raise ValueError('new state requires --once and --since')
        if args.since:
            timestamp(args.since)
        if args.status or args.show is not None:
            con = open_state(folder, args.since)
            value = status(con) if args.status else show(con, args.show)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 0
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        if folder.stat().st_mode & 0o077:
            raise ValueError('state directory must be accessible only to its owner (0700)')
        with (folder / 'listener.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError('another listener is using this state directory') from None
            con = open_state(folder, args.since, initialize=args.once)
            recover_interrupted(con)
            if args.retry is not None:
                retry(con, args.retry)
                print(f'Issue {args.retry}: queued for retry on the next poll')
                return 0
            until = setting(con, 'backoff_until')
            if until and now() < timestamp(until):
                print(f'GitHub rate-limit backoff until {until}; processing saved issues')
                return 1 if classify_pending(con, folder, args.jpp, args.max_per_cycle) else 0
            pages = scan(con)
            print(f'GitHub scan completed ({pages} page(s))')
            return 1 if classify_pending(con, folder, args.jpp, args.max_per_cycle) else 0
    except (OSError, ValueError, sqlite3.Error, RuntimeError, json.JSONDecodeError) as exc:
        print(f'STOP: {exc}', file=sys.stderr)
        return 1
    finally:
        if con is not None:
            con.close()
        os.umask(old_umask)


if __name__ == '__main__':
    sys.exit(main())
