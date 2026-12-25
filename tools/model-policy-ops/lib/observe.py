"""`observe`: record facts that other systems already hold about recorded decisions. Reads only; never judges.

Each source collects candidate observations, then `observations.append_run` dedupes and appends under the lock.
A source that fails is recorded as `unavailable` or `error` in the source_run row, so a failure is never zero events.
"""
import json
import fcntl
import hashlib
import os
import stat
import re
import sqlite3
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import destinations as destination_store
import observations as store
from decision_receipts import read_receipts
from delegation_audit import BudgetExhausted, PREFIX, T3_STATUSES, bounded, effort, has_index_prefix, normalize_since, read_db, safe_id, safe_ordinal, stamp
from outcomes import COMMIT_TIMEOUT, commit_state, commit_verification_summary, git_argv, git_env, read_outcomes, split_rows
from route_inputs import CANCELLATIONS, classify_failure

RECEIPT_ID = re.compile(r'[a-z]{1,12}[_-][0-9a-f-]{1,40}')  # the bridge's report_<uuid>
SHA1 = re.compile(r'[0-9a-f]{40}')
# Requested-config allowlist. Option ids and string values come from a live T3 database (effort, reasoningEffort, thinking, fastMode,
# serviceTier, contextWindow); `minimal`, `none`, `flex` and `1m` are documented vendor values not yet seen there.
OPTION_IDS = ('effort', 'reasoningEffort', 'thinking', 'fastMode', 'serviceTier', 'contextWindow')
OPTION_VALUE = re.compile(r'[a-z0-9][a-z0-9-]{0,19}')
OPTION_VALUES = frozenset({'minimal', 'none', 'low', 'medium', 'high', 'xhigh', 'max', 'default', 'priority', 'flex', '200k', '1m'})
KNOWN_INSTANCES = frozenset({'claudeAgent', 'codex', 'pi', 'claude-api'})  # driver-named instances; account names come from the receipt
KNOWN_MODELS = frozenset({'claude-opus-5-6', 'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5', 'claude-opus-4-8', 'claude-haiku-4-5', 'claude-opus-5',
                          'gpt-5.6-terra', 'gpt-6-astra', 'gpt-6.2-sol', 'gpt-6.1-sol', 'gpt-6-sol', 'gpt-6-luna', 'gpt-5.6-luna', 'default'})
# Destination vocabulary: the dot-bridge lifecycle (src/lifecycle.mjs, src/store.mjs, src/objectives.mjs, src/server.mjs `finish`) and the values in its
# live database. A destination adapter is untrusted: anything outside these sets is stored as 'redacted'.
EVENT_TYPES = frozenset({'queued', 'claimed', 'working', 'waiting', 'blocked', 'completed', 'consumed', 'accepted', 'integrated', 'abandoned',
                         'cancelled', 'delivery_sent', 'delivery_uncertain', 'reconciled', 'check_started', 'check_passed', 'check_failed',
                         'check_skipped'})
REPORT_OUTCOMES = ('completed', 'blocked', 'failed', 'cancelled', 'abandoned')
EVENT_REASONS = frozenset({'new', 'reclaim', 'resume', 'takeover', 'wait', 'get', 'rejected', 'expired'}
                          | {f'outcome={outcome}' for outcome in REPORT_OUTCOMES})
ASSIGNMENT_STATUSES = frozenset({'queued', 'claimed', 'finished', 'cancelled'})
TASK_KINDS = frozenset({'audit', 'audit-review', 'dot-fix', 'review', 'unknown'})
TASK_SOURCES = frozenset({'drainer', 'dot-fix', 'agent', 'unknown'})
ACTOR_KINDS = frozenset({'owner', 'dot', 'system', 'operator', 'dot-fix'})
CANCEL_REASONS = frozenset({'expired'})
BATCH = 25
OBSERVE_TIMEOUT_CAP = 60
OBSERVE_OUTPUT_LIMIT = 4 * 1024 * 1024
GIT_TIMEOUT = 20
GIT_OUTPUT_LIMIT = 8 * 1024 * 1024
GIT_MAX_COMMITS = 5000
GIT_MAX_FILES = 5000
MAX_REVERTS = 20
DEFAULT_WINDOW_DAYS = 14
OBSERVE_BATCH_ROWS = 500
OBSERVE_READ_SECONDS = 0.2
OBSERVE_INITIAL_ROWS = 50_000
OBSERVE_REFRESH_ROWS = 500
OBSERVE_TIME_BUDGET_SECONDS = 60
MAX_STATE_ANCHORS = 128


def default_observe_state(observations_path=None):
    state_home = os.environ.get('XDG_STATE_HOME')
    root = Path(state_home) if state_home and Path(state_home).is_absolute() else Path.home() / '.local/state'
    observations = Path(observations_path or Path.home() / '.local/state/model-policy/observations.jsonl')
    ledger_key = hashlib.sha256(str(observations.expanduser().resolve()).encode()).hexdigest()[:16]
    return root / f'model-policy/observe-{ledger_key}.json'


def private_parent(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.parent.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('observe state parent directory must not be group- or world-accessible')


def private_file(path, create=False):
    if path.is_symlink():
        raise ValueError('observe_state_must_not_be_symlink')
    if not path.exists() and create:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        os.close(fd)
    try:
        info = path.stat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('observe_state_file_not_private')
    return True


def call_index_path(state_path):
    state_path = Path(state_path)
    return state_path.with_name(state_path.stem + '.calls.sqlite3')


def open_call_index(state_path):
    path = call_index_path(state_path)
    private_parent(path)
    exists = private_file(path)
    mask = os.umask(0o077)
    try:
        db = sqlite3.connect(path)
    finally:
        os.umask(mask)
    try:
        os.chmod(path, 0o600)
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=NORMAL')
        db.execute('CREATE TABLE IF NOT EXISTS index_meta (id INTEGER PRIMARY KEY CHECK(id=1), instance TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS known_calls (source_rowid INTEGER PRIMARY KEY, turn_item_id TEXT NOT NULL, child_run_id TEXT, decision_id TEXT, settled INTEGER NOT NULL DEFAULT 0)')
        known_columns = {row[1] for row in db.execute('PRAGMA table_info(known_calls)')}
        if 'settled' not in known_columns:
            db.execute('ALTER TABLE known_calls ADD COLUMN settled INTEGER NOT NULL DEFAULT 0')
        db.execute('CREATE INDEX IF NOT EXISTS known_calls_child_run_idx ON known_calls(child_run_id,decision_id)')
        db.execute('CREATE INDEX IF NOT EXISTS known_calls_settled_rowid_idx ON known_calls(settled,source_rowid)')
        db.execute('CREATE TABLE IF NOT EXISTS quarantined_rows (source_rowid INTEGER PRIMARY KEY, reason TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 1)')
        quarantine_columns = {row[1] for row in db.execute('PRAGMA table_info(quarantined_rows)')}
        if 'attempts' not in quarantine_columns:
            db.execute('ALTER TABLE quarantined_rows ADD COLUMN attempts INTEGER NOT NULL DEFAULT 1')
        identity = db.execute('SELECT instance FROM index_meta WHERE id=1').fetchone()
        if identity is None:
            identity = str(uuid.uuid4())
            db.execute('INSERT INTO index_meta(id,instance) VALUES(1,?)', (identity,))
            db.commit()
        else:
            identity = identity[0]
    except BaseException:
        db.close()
        raise
    return db, identity, exists


def hash_ledger_prefix(path, size, deadline=None):
    digest = hashlib.sha256()
    remaining = size
    with open(path, 'rb') as stream:
        while remaining:
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted
            chunk = stream.read(min(1024 * 1024, remaining))
            if not chunk:
                raise OSError('observation ledger shortened while hashing')
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.hexdigest()


def hash_ledger(path, size, prefix_size=None, deadline=None):
    full, prefix = hashlib.sha256(), hashlib.sha256()
    remaining, prefix_remaining = size, prefix_size or 0
    with open(path, 'rb') as stream:
        while remaining:
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted
            chunk = stream.read(min(1024 * 1024, remaining))
            if not chunk:
                raise OSError('observation ledger shortened while hashing')
            full.update(chunk)
            if prefix_remaining:
                prefix.update(chunk[:prefix_remaining])
                prefix_remaining -= min(len(chunk), prefix_remaining)
            remaining -= len(chunk)
    return full.hexdigest(), prefix.hexdigest() if prefix_size is not None else None


def read_last_ledger_line(path, deadline=None, previous_marker=None):
    try:
        with open(path, 'rb') as stream:
            stream.seek(0, os.SEEK_END)
            end = stream.tell()
            start = max(0, end - 16 * 1024 * 1024 - 1)
            stream.seek(start)
            prefix = stream.read()
        if start:
            first_newline = prefix.find(b'\n')
            prefix = prefix[first_newline + 1:] if first_newline >= 0 else prefix
        lines = prefix.splitlines()
        try:
            row = json.loads(lines[-1]) if lines else None
        except (UnicodeDecodeError, ValueError):
            row = None
        info = os.stat(path)
        previous_size = previous_marker.get('size') if isinstance(previous_marker, dict) else None
        can_verify_prefix = (type(previous_size) is int and previous_size <= info.st_size and
                             all(previous_marker.get(key) == value for key, value in
                                 (('path', str(Path(path).resolve())), ('device', info.st_dev), ('inode', info.st_ino))))
        full_hash, saved_prefix_hash = hash_ledger(path, info.st_size, previous_size if can_verify_prefix else None, deadline)
        return {'path': str(Path(path).resolve()), 'device': info.st_dev, 'inode': info.st_ino, 'size': info.st_size,
                'mtime_ns': info.st_mtime_ns,
                'tail_sha256': hashlib.sha256(lines[-1] if lines else b'').hexdigest(),
                'prefix_sha256': full_hash,
                'verified_prefix': {'size': previous_size, 'sha256': saved_prefix_hash} if can_verify_prefix else None,
                'last_run_id': row.get('run_id') if isinstance(row, dict) and row.get('kind') == 'source_run' else None}
    except FileNotFoundError:
        return None


def empty_ledger_marker(path):
    """Identify an empty prefix of a newly created ledger without hashing its appended contents."""
    info = os.stat(path)
    return {'path': str(Path(path).resolve()), 'device': info.st_dev, 'inode': info.st_ino, 'size': 0,
            'mtime_ns': info.st_mtime_ns, 'prefix_sha256': hashlib.sha256(b'').hexdigest()}


def ledger_prefix_matches(previous, current, deadline=None):
    if previous is None:
        return current is None
    if current is None:
        return False
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return False
    if any(previous.get(key) != current.get(key) for key in ('path', 'device', 'inode')):
        return False
    size = previous.get('size')
    if type(size) is not int or current.get('size', -1) < size:
        return False
    verified = current.get('verified_prefix')
    if isinstance(verified, dict) and verified.get('size') == size:
        return verified.get('sha256') == previous.get('prefix_sha256')
    if not previous.get('prefix_sha256'):
        # Older state versions used an exact-tail marker. Accept them only when the file is unchanged.
        return previous.get('size') == current.get('size') and previous.get('tail_sha256') == current.get('tail_sha256')
    try:
        return hash_ledger_prefix(previous['path'], size, deadline) == previous['prefix_sha256']
    except OSError:
        return False


def observe_state_lock(state_path, deadline):
    """Serialize observers that share a cursor and ledger; honor the run budget while waiting."""
    state_path = Path(state_path)
    private_parent(state_path)
    lock_path = state_path.with_name(state_path.name + '.lock')
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    os.fchmod(fd, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('observe_state_lock_not_private')
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise BudgetExhausted
                time.sleep(min(0.02, max(0.001, deadline - time.monotonic())))
        return fd
    except Exception:
        os.close(fd)
        raise


def release_observe_state_lock(fd):
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


def save_state(path, state):
    path = Path(path)
    private_parent(path)
    private_file(path)
    temp = path.with_name(path.name + f'.{os.getpid()}.{uuid.uuid4().hex}.tmp')
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(json.dumps(state, sort_keys=True) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def result(state, reason=None, subjects=0, observations=(), **extra):
    return {'state': state, 'reason': reason, 'subjects_checked': subjects, 'observations': list(observations)} | extra


def short(error):
    return f'{type(error).__name__}: {str(error)[:120]}'


def enum(value, allowed, fallback='redacted'):
    """The value when it is one of `allowed`, None when absent, else `fallback`. Source text is never copied."""
    if value is None:
        return None
    return value if isinstance(value, str) and value in allowed else fallback


def project_options(options):
    """({option id: bool or known string}, dropped). Only documented ids with a bool or an allowlisted word survive; the rest is counted."""
    if options is None:
        return {}, 0
    if isinstance(options, dict):
        pairs = list(options.items())
    elif isinstance(options, list):
        pairs = [(o.get('id'), o['value']) if isinstance(o, dict) and 'value' in o else (None, None) for o in options]
    else:
        return {}, 1
    kept, dropped = {}, 0
    for name, value in pairs:
        keep = (isinstance(name, str) and name in OPTION_IDS and name not in kept
                and (type(value) is bool or (isinstance(value, str) and OPTION_VALUE.fullmatch(value) and value in OPTION_VALUES)))
        if keep:
            kept[name] = value
        else:
            dropped += 1
    return kept, dropped


def known(value, static, extra=()):
    """(value or 'other', unknown reason or None) for an identifier that must be a known one, or one the receipt itself named."""
    if value is None:
        return None, None
    return (value, None) if isinstance(value, str) and (value in static or value in extra) else ('other', 'value_not_in_allowlist')


def status_of(value):
    """(T3 status or 'other', unknown reason or None)."""
    value, dropped = bounded(value, T3_STATUSES)
    return value, 'value_not_in_allowlist' if dropped else None


def timestamp(value):
    """(iso string or None, reason or None). A value that is not an ISO timestamp is dropped, not copied."""
    if value is None:
        return None, 'not_recorded'
    try:
        return stamp(value).isoformat(), None
    except ValueError:
        return None, 'not_an_iso_timestamp'


def timestamps(**named):
    """({name: iso}, {name: reason}) for named source timestamps."""
    found, unknown = {}, {}
    for name, value in named.items():
        iso, reason = timestamp(value)
        if iso:
            found[name] = iso
        else:
            unknown[name] = reason
    return found, unknown


# ---- T3 ---------------------------------------------------------------------------------------------------------------

def checked_id(raw, name, unknown):
    """The id when it fits the T3 id grammar. Otherwise None, and `unknown[name]` says why: the source text is never retained."""
    value = safe_id(raw)
    if value is None:
        unknown[name] = 'invalid_id'
    return value


def checked_ordinal(raw, name, unknown):
    value = safe_ordinal(raw)
    if value is None:
        unknown[name] = 'invalid_ordinal'
    return value


def ids_of(**named):
    return {name: value for name, value in named.items() if value is not None}


def table_columns(db, name):
    return {row[1] for row in db.execute(f'PRAGMA table_info({PREFIX}{name})')}


def observe_index_issue(db):
    runs, attempts, items = (table_columns(db, name) for name in ('runs', 'run_attempts', 'turn_items'))
    required = [('runs', ('run_id',)), ('run_attempts', ('run_id',)),
                ('turn_items', ('turn_item_id',)), ('threads', ('thread_id',))]
    if 'thread_id' in runs:
        required.append(('runs', ('thread_id', 'ordinal') if 'ordinal' in runs else ('thread_id',)))
    if 'attempt_ordinal' in attempts:
        required.append(('run_attempts', ('run_id', 'attempt_ordinal')))
    if 'ordinal' in items:
        required.extend((('turn_items', ('run_id', 'ordinal')),))
        followup_indexes = (('thread_id', 'type', 'ordinal'), ('thread_id', 'ordinal'))
        if not any(has_index_prefix(db, PREFIX + 'turn_items', columns) for columns in followup_indexes):
            return 'no_indexed_turn_items_thread_id_ordinal_lookup'
    else:
        if 'run_id' in items:
            required.append(('turn_items', ('run_id',)))
        if {'thread_id', 'type'} <= items:
            required.append(('turn_items', ('thread_id', 'type')))
    for table, columns in required:
        if set(columns) <= table_columns(db, table) and not has_index_prefix(db, PREFIX + table, columns):
            return f"no_indexed_{table}_{'_'.join(columns)}_lookup"
    return None


def terminal_failure_page_sql():
    return (f'SELECT ordinal,turn_item_id,updated_at,payload_json,status,rowid FROM {PREFIX}turn_items '
            "WHERE run_id=? AND status='failed' AND turn_item_id LIKE '%terminal-failure%' COLLATE NOCASE "
            'AND (ordinal,rowid)>(?,?) ORDER BY ordinal,rowid LIMIT 500')


def terminal_failure_null_page_sql():
    return (f'SELECT ordinal,turn_item_id,updated_at,payload_json,status,rowid FROM {PREFIX}turn_items '
            "WHERE run_id=? AND status='failed' AND turn_item_id LIKE '%terminal-failure%' COLLATE NOCASE "
            'AND ordinal IS NULL AND rowid>? ORDER BY rowid LIMIT 500')


def run_details(db, run_id, deadline=None):
    """Run status and timestamps, attempt statuses and classified terminal failures for one child run. No text columns."""
    columns = table_columns(db, 'runs')
    completed = 'completed_at' if 'completed_at' in columns else 'NULL'
    row = db.execute(f"""SELECT status,requested_at,{completed},
        CASE WHEN json_valid(payload_json) THEN json_extract(payload_json,'$.startedAt') END,
        CASE WHEN json_valid(payload_json) THEN json_extract(payload_json,'$.completedAt') END
        FROM {PREFIX}runs WHERE run_id=?""", (run_id,)).fetchone()
    attempts = []
    if {'attempt_id', 'run_id', 'attempt_ordinal', 'status'} <= table_columns(db, 'run_attempts'):
        after_ordinal = -(2 ** 63)
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted
            page = db.execute(f'SELECT attempt_id,attempt_ordinal,status FROM {PREFIX}run_attempts '
                              'WHERE run_id=? AND attempt_ordinal IS NOT NULL AND attempt_ordinal>? '
                              'ORDER BY attempt_ordinal,attempt_id LIMIT 500',
                              (run_id, after_ordinal)).fetchall()
            attempts.extend(page)
            if len(page) < 500:
                break
            after_ordinal = page[-1][1]
        after_id = ''
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted
            page = db.execute(f'SELECT attempt_id,attempt_ordinal,status FROM {PREFIX}run_attempts '
                              'WHERE run_id=? AND attempt_ordinal IS NULL AND attempt_id>? ORDER BY attempt_id LIMIT 500',
                              (run_id, after_id)).fetchall()
            attempts.extend(page)
            if len(page) < 500:
                break
            after_id = page[-1][0]
    failures = []
    if {'turn_item_id', 'run_id', 'status', 'updated_at', 'payload_json'} <= table_columns(db, 'turn_items'):
        if 'ordinal' in table_columns(db, 'turn_items'):
            after = (-(2 ** 63), 0)
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    raise BudgetExhausted
                page = db.execute(terminal_failure_page_sql(), (run_id, after[0], after[1])).fetchall()
                failures.extend(terminal_failure(row) for row in page)
                if len(page) < 500:
                    break
                after = (page[-1][0], page[-1][5])
            after_rowid = 0
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    raise BudgetExhausted
                page = db.execute(terminal_failure_null_page_sql(), (run_id, after_rowid)).fetchall()
                failures.extend(terminal_failure(row) for row in page)
                if len(page) < 500:
                    break
                after_rowid = page[-1][5]
        else:
            after_id = ''
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    raise BudgetExhausted
                page = db.execute(f'SELECT NULL,turn_item_id,updated_at,payload_json,status FROM {PREFIX}turn_items '
                                  "WHERE run_id=? AND status='failed' AND turn_item_id LIKE '%terminal-failure%' COLLATE NOCASE "
                                  'AND turn_item_id>? ORDER BY turn_item_id LIMIT 500',
                                  (run_id, after_id)).fetchall()
                failures.extend(terminal_failure(row) for row in page)
                if len(page) < 500:
                    break
                after_id = page[-1][1]
    return row, attempts, failures


def terminal_failure(row):
    """Project one failed terminal turn after the indexed page has bounded the SQLite read."""
    try:
        payload = json.loads(row[3]) if row[3] else {}
    except (TypeError, ValueError) as error:
        raise ValueError('invalid_terminal_failure_payload') from error
    payload = payload if isinstance(payload, dict) else {}
    failure = payload.get('failure') if isinstance(payload.get('failure'), dict) else {}
    message = failure.get('message')
    if message is None:
        message = payload.get('title')
    if isinstance(message, (dict, list)):
        message = json.dumps(message, separators=(',', ':'))
    elif not isinstance(message, str):
        message = '' if message is None else str(message)
    return row[1], row[2], payload.get('startedAt'), failure.get('class'), message


PR_STATES = ('open', 'merged', 'closed', 'draft')
REPOSITORY = re.compile(r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}')


def indexed_run_owners(call_db, run_ids):
    owners = {}
    run_ids = list(dict.fromkeys(run_id for run_id in run_ids if run_id))
    for start in range(0, len(run_ids), 400):
        page = run_ids[start:start + 400]
        placeholders = ','.join('?' for _ in page)
        for run_id, decision in call_db.execute(
                f'SELECT child_run_id,decision_id FROM known_calls WHERE child_run_id IN ({placeholders})', page):
            if run_id and decision:
                owners.setdefault(run_id, set()).add(decision)
    return owners


def thread_run_pages(db, thread, deadline=None):
    """Yield indexed runs in a thread, including tied and NULL ordinals, in bounded pages."""
    if 'ordinal' not in table_columns(db, 'runs'):
        after_rowid = 0
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted
            page = db.execute(f'SELECT run_id,rowid FROM {PREFIX}runs WHERE thread_id=? AND rowid>? ORDER BY rowid LIMIT 500',
                              (thread, after_rowid)).fetchall()
            if not page:
                return
            yield [(row[0], (0, row[1])) for row in page]
            if len(page) < 500:
                return
            after_rowid = page[-1][1]
    after = (-(2 ** 63), 0)
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted
        page = db.execute(f'SELECT run_id,ordinal,rowid FROM {PREFIX}runs WHERE thread_id=? AND ordinal IS NOT NULL '
                          'AND (ordinal,rowid)>(?,?) ORDER BY ordinal,rowid LIMIT 500',
                          (thread, after[0], after[1])).fetchall()
        if not page:
            break
        yield [(row[0], (0, row[1], row[2])) for row in page]
        if len(page) < 500:
            break
        after = (page[-1][1], page[-1][2])
    after_rowid = 0
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted
        page = db.execute(f'SELECT run_id,rowid FROM {PREFIX}runs WHERE thread_id=? AND ordinal IS NULL AND rowid>? '
                          'ORDER BY rowid LIMIT 500', (thread, after_rowid)).fetchall()
        if not page:
            return
        yield [(row[0], (1, row[1])) for row in page]
        if len(page) < 500:
            return
        after_rowid = page[-1][1]


def indexed_thread_owners(db, call_db, thread, decision, deadline=None):
    owners, unowned_orders, owned_orders = {decision}, [], []
    for page in thread_run_pages(db, thread, deadline):
        known = indexed_run_owners(call_db, [row[0] for row in page])
        for run_id, order in page:
            run_decisions = known.get(run_id)
            if run_decisions:
                owners.update(run_decisions)
                owned_orders.append(order)
            # A thread can have ordinary follow-up runs that were never created by a
            # delegation call. The legacy collector counted only indexed owners.
            else:
                unowned_orders.append(order)
    # An older unowned run may be a delegate call outside the bounded observation
    # window. Later unowned runs are normal follow-ups and do not affect ownership.
    first_owned = min(owned_orders) if owned_orders else None
    missing = first_owned is not None and any(order < first_owned for order in unowned_orders)
    return len(owners), missing


def pull_request_facts(db, thread, run_id, decision, ids, run_owner, deadline=None, call_db=None):
    """One snapshot of the pull requests linked to the child thread, timed by the thread's projection update, so a link
    that is later removed or becomes unreadable replaces the earlier snapshot. `shared_with_decisions` counts the
    decisions whose delegate calls ran in this thread: thread-wide PRs cannot be attributed when it is above 1."""
    columns = table_columns(db, 'threads')
    updated = 'updated_at' if 'updated_at' in columns else 'NULL'
    # Parsed here, not with json_extract: a malformed payload must not abort the whole T3 source.
    row = db.execute(f"SELECT payload_json,{updated} FROM {PREFIX}threads WHERE thread_id=?", (thread,)).fetchone()
    if row is None:
        return []
    runs = []
    if call_db is None:
        runs = [run_id for page in thread_run_pages(db, thread, deadline) for run_id, _ in page]
    owner_summary = indexed_thread_owners(db, call_db, thread, decision, deadline) if call_db is not None else None
    missing_owner = owner_summary[1] if owner_summary else False
    sharing = None if missing_owner else owner_summary[0] if owner_summary else \
        len({(run_owner or {}).get(r) for r in runs if (run_owner or {}).get(r)} | {decision})
    stamps, why = timestamps(thread_updated_at=row[1])
    fact = {'child_thread_id': thread, 'state': 'listed', 'pull_requests': [], 'dropped': 0, 'shared_with_decisions': sharing}
    if missing_owner:
        why = why | {'shared_with_decisions': 'outside_observed_window'}
    try:
        payload = json.loads(row[0]) if row[0] else {}
        linked = payload.get('pullRequests', []) if isinstance(payload, dict) else None
        linked = [] if linked is None else linked
    except (TypeError, ValueError):
        linked = None
    if not isinstance(linked, list):
        fact['state'] = 'unreadable'
        why = why | {'pull_requests': 'unreadable_projection'}
    else:
        for entry in linked:
            entry = entry if isinstance(entry, dict) else {}
            snap = entry.get('snapshot') if isinstance(entry.get('snapshot'), dict) else {}
            repo, number = entry.get('repository'), entry.get('number')
            if not (isinstance(repo, str) and REPOSITORY.fullmatch(repo) and type(number) is int and number > 0):
                fact['dropped'] += 1
                continue
            pr_stamps, _ = timestamps(merged_at=snap.get('mergedAt'), closed_at=snap.get('closedAt'), synced_at=snap.get('syncedAt'))
            fact['pull_requests'].append({'repository': repo, 'number': number, 'state': enum(snap.get('state'), PR_STATES), **pr_stamps})
    return [store.make_observation('t3', run_id, decision, 't3_child_pull_requests', fact, source_ids=ids, source_timestamps=stamps,
                                   unknown=why | ({'state': 'T3 snapshot; may lag GitHub'} if fact['pull_requests'] else {}))]


def child_thread_facts(db, run_id, decision, ids, run_owner=None, include_thread_snapshot=True, deadline=None, call_db=None):
    """Follow-up messages and linked pull requests of the child thread that ran `run_id`. Counts and enums only, no text."""
    if not ({'run_id', 'thread_id'} <= table_columns(db, 'runs') and {'thread_id', 'payload_json'} <= table_columns(db, 'threads')
            and {'thread_id', 'type', 'updated_at'} <= table_columns(db, 'turn_items')):
        return []
    row = db.execute(f'SELECT thread_id FROM {PREFIX}runs WHERE run_id=?', (run_id,)).fetchone()
    unknown = {}
    thread = checked_id(row[0], 'child_thread_id', unknown) if row and row[0] else None
    if not thread:
        return []
    found = []
    columns = table_columns(db, 'turn_items')
    if 'ordinal' in columns:
        messages, last, after = 0, None, (-(2 ** 63), 0)
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted(found)
            try:
                page = db.execute(f"SELECT rowid,ordinal,updated_at FROM {PREFIX}turn_items WHERE thread_id=? AND type='user_message' "
                                  'AND (ordinal,rowid)>(?,?) ORDER BY ordinal,rowid LIMIT 500',
                                  (thread, after[0], after[1])).fetchall()
            except sqlite3.Error:
                if deadline is not None and time.monotonic() >= deadline:
                    raise BudgetExhausted(found) from None
                raise
            messages += len(page)
            page_last = max((row[2] for row in page if row[2] is not None), default=None)
            last = max((value for value in (last, page_last) if value is not None), default=None)
            if len(page) < 500:
                break
            after = (page[-1][1], page[-1][0])
        after_rowid = 0
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted(found)
            try:
                page = db.execute(f"SELECT rowid,ordinal,updated_at FROM {PREFIX}turn_items "
                                  "WHERE thread_id=? AND type='user_message' AND ordinal IS NULL AND rowid>? "
                                  'ORDER BY rowid LIMIT 500', (thread, after_rowid)).fetchall()
            except sqlite3.Error:
                if deadline is not None and time.monotonic() >= deadline:
                    raise BudgetExhausted(found) from None
                raise
            messages += len(page)
            page_last = max((row[2] for row in page if row[2] is not None), default=None)
            last = max((value for value in (last, page_last) if value is not None), default=None)
            if len(page) < 500:
                break
            after_rowid = page[-1][0]
    else:
        messages, last = db.execute(f"SELECT count(*), max(updated_at) FROM {PREFIX}turn_items WHERE thread_id=? AND type='user_message'",
                                    (thread,)).fetchone()
    stamps, why = timestamps(last_user_message_at=last)
    found.append(store.make_observation(
        't3', run_id, decision, 't3_child_followups',
        # The first user message is the brief; later ones are follow-ups sent to the same child. They are not repair rounds:
        # parents often repair through a new child, and some follow-ups are questions (70 of 127 closes agreed, 2026-10-15).
        {'child_thread_id': thread, 'user_messages': messages, 'followup_messages': max(messages - 1, 0) if messages else None},
        source_ids=ids, source_timestamps=stamps, unknown=unknown | why | ({} if messages else {'followup_messages': 'no_user_messages'})))
    if include_thread_snapshot:
        try:
            found += pull_request_facts(db, thread, run_id, decision, ids, run_owner or {}, deadline, call_db)
        except BudgetExhausted as error:
            raise BudgetExhausted(found + error.observations) from None
        except sqlite3.Error:
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted(found) from None
            raise
    return found


def usage_observations(source, run_id, decision_id, usage):
    """One row per reported turn, labelled as reported. Never a sum: scopes can overlap. Ids arrive validated or None."""
    turns = [(a['attempt_id'], a['attempt_ordinal'], t) for a in usage['attempts'] for t in a['turns']]
    if not turns:
        return [store.make_observation(source, run_id, decision_id, 't3_usage_unavailable',
                                       {'state': usage['state'], 'reason': usage['reason']}, source_ids={'run_id': run_id})]
    found = []
    for attempt, ordinal, turn in turns:
        unknown = {'timestamps': 'not_projected_by_the_usage_reader'} | (
            {} if turn['usage_status'] in ('complete', 'partial') else {'tokens': f'usage_status_{turn["usage_status"]}'})
        unknown |= {name: 'invalid_id' for name, value in (('attempt_id', attempt), ('provider_turn_id', turn['provider_turn_id'])) if value is None}
        unknown |= {name: 'invalid_ordinal' for name, value in (('attempt_ordinal', ordinal), ('ordinal', turn['ordinal'])) if value is None}
        found.append(store.make_observation(
            source, run_id, decision_id, 't3_turn_usage',
            {'attempt_id': attempt, 'attempt_ordinal': ordinal, 'label': usage['label'], 'sums': usage['sums']} | turn,
            source_ids=ids_of(run_id=run_id, provider_turn_id=turn['provider_turn_id']), unknown=unknown))
    return found


def collect_t3(db_path, scope_ids, targets=None, calls_override=None, deadline=None, run_owner_override=None,
               include_thread_snapshot=True, call_db=None):
    if not db_path:
        return result('unavailable', 'no_db_supplied')
    if not Path(db_path).exists():
        return result('unavailable', 'database_missing')
    if calls_override is None:
        try:
            calls, _ = read_db(db_path, None, None)
        except ValueError as error:
            return result('error', short(error))
    else:
        calls = calls_override
    calls = [c for c in calls if c['decision_id'] in scope_ids]
    targets = targets or {}
    run_owner = run_owner_override or {
        c['child_run_id']: c['decision_id'] for c in calls if c.get('child_run_id') and c.get('decision_id')}
    found, runs, usage_pending = [], {}, False
    try:
        db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    except sqlite3.Error as error:
        return result('error', short(error))
    try:
        db.execute('PRAGMA query_only=ON')
        if deadline is not None:
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        for position, call in enumerate(calls):
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExhausted
            decision = call['decision_id']
            stamps, unknown = timestamps(started_at=call['timestamp'])
            call_status, why = status_of(call['status'])
            call_id = checked_id(call['call_id'], 'call_id', unknown)
            thread_id = checked_id(call['thread_id'], 'thread_id', unknown)
            child = checked_id(call['child_run_id'], 'child_run_id', unknown) if call['child_run_id'] is not None else None
            found.append(store.make_observation(
                't3', call_id or f'invalid-call:{call.get("_source_rowid", decision)}', decision, 't3_delegate_call',
                {'call_status': call_status, 'child_run_id': child},
                source_ids=ids_of(call_id=call_id, thread_id=thread_id), source_timestamps=stamps,
                unknown=unknown | ({} if child or 'child_run_id' in unknown else {'child_run_id': 'call_started_no_child_run'})
                | ({'call_status': why} if why else {})))
            if child and child not in runs:
                runs[child] = (decision, call)
        checked = sum(c.get('child_run_id') is None for c in calls)
        for run_id, (decision, call) in runs.items():
            if deadline is not None and time.monotonic() >= deadline:
                return result('partial', 'time_budget_exhausted', checked, found)
            try:
                row, attempts, failures = run_details(db, run_id, deadline)
            except (BudgetExhausted, sqlite3.Error) as error:
                if isinstance(error, sqlite3.Error) and (deadline is None or time.monotonic() < deadline):
                    return result('error', short(error), checked, found)
                return result('partial', 'time_budget_exhausted', checked, found)
            checked += 1
            ids = {'run_id': run_id}
            if row is None:
                found.append(store.make_observation('t3', run_id, decision, 't3_run_status', {'status': None},
                                                    source_ids=ids, unknown={'status': 'run_row_absent'}))
                continue
            status, requested_at, completed_at, started_at, payload_completed = row
            stamps, unknown = timestamps(requested_at=requested_at, started_at=started_at, completed_at=completed_at or payload_completed)
            status, why = status_of(status)
            found.append(store.make_observation('t3', run_id, decision, 't3_run_status', {'status': status},
                                                source_ids=ids, source_timestamps=stamps, unknown=unknown | ({'status': why} if why else {})))
            options, options_dropped = project_options(call['child_requested_options'])
            named = targets.get(decision) or {}
            instance, instance_why = known(call['child_provider'], KNOWN_INSTANCES, (named.get('providerInstanceId'),))
            model, model_why = known(call['child_requested_model'], KNOWN_MODELS, (named.get('model'),))
            found.append(store.make_observation(
                't3', run_id, decision, 't3_requested_config',
                {'requested': {'provider_instance': instance, 'model': model, 'options': options, 'options_dropped': options_dropped,
                               'effort': effort({'options': options})},
                 'served_model': 'unattested'}, source_ids=ids, source_timestamps={k: v for k, v in stamps.items() if k == 'requested_at'},
                unknown=({} if call['child_provider'] else {'requested': 'child_run_has_no_provider_instance'})
                | ({'provider_instance': instance_why} if instance_why else {}) | ({'model': model_why} if model_why else {})))
            for attempt_id, ordinal, attempt_status in attempts:
                attempt_status, why = status_of(attempt_status)
                unknown = {'timestamps': 'attempt_rows_carry_none'} | ({'status': why} if why else {})
                attempt_id = checked_id(attempt_id, 'attempt_id', unknown)
                ordinal = checked_ordinal(ordinal, 'attempt_ordinal', unknown)
                found.append(store.make_observation(
                    't3', run_id, decision, 't3_attempt_status',
                    {'attempt_id': attempt_id, 'attempt_ordinal': ordinal, 'status': attempt_status},
                    source_ids=ids | ids_of(attempt_id=attempt_id), unknown=unknown))
            for item_id, updated_at, item_started, native_class, message in failures:
                if str(native_class).lower() in CANCELLATIONS:
                    continue
                stamps, unknown = timestamps(at=item_started or updated_at)
                item_id = checked_id(item_id, 'turn_item_id', unknown)
                found.append(store.make_observation(
                    't3', run_id, decision, 't3_terminal_failure',
                    {'turn_item_id': item_id, 'failure_class': classify_failure(message)},
                    source_ids=ids | ids_of(turn_item_id=item_id), source_timestamps=stamps, unknown=unknown))
            try:
                found += child_thread_facts(db, run_id, decision, ids, run_owner, include_thread_snapshot, deadline, call_db)
                usage = call.get('observed_child_usage')
                if usage is None:
                    usage = read_child_usage_for_call(db_path, run_id, deadline)
                if usage.get('state') == 'unavailable' and usage.get('reason') in ('read_slice_exceeded', 'read_error'):
                    usage_pending = True
                found += usage_observations('t3', run_id, decision, usage)
            except BudgetExhausted as error:
                found.extend(error.observations)
                return result('partial', 'time_budget_exhausted', checked, found)
            except sqlite3.Error as error:
                if deadline is None or time.monotonic() < deadline:
                    return result('error', short(error), checked, found)
                return result('partial', 'time_budget_exhausted', checked, found)
    except sqlite3.Error as error:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted from None
        return result('error', short(error))
    finally:
        db.close()
    if usage_pending:
        return result('partial', 'usage_refresh_pending', checked, found)
    return result('ok', None, checked, found)


def t3_batch_sql(source_filter):
    def payload_value(expression):
        return f"CASE WHEN i.type='dynamic_tool' THEN CASE WHEN i.payload_json LIKE '%delegate_task%' COLLATE NOCASE THEN CASE WHEN json_valid(i.payload_json) THEN {expression} END END END"
    return f"""WITH selected AS MATERIALIZED (
        SELECT i.rowid source_rowid,i.turn_item_id call_id,i.thread_id,
        {payload_value("json_extract(i.payload_json,'$.startedAt')")} timestamp,i.status,i.type,
        {payload_value("json_extract(i.payload_json,'$.input.clientRequestId')")} decision_id,
        {payload_value("json_quote(json_extract(i.payload_json,'$.input.target'))")} target,
        {payload_value("coalesce(json_extract(i.payload_json,'$.output.childRunId'), json_extract(i.payload_json,'$.output.structuredContent.childRunId'))")} child_run_id,
        p.provider_instance_id parent_provider,
        CASE WHEN json_valid(p.payload_json) THEN json_extract(p.payload_json,'$.modelSelection.model') END parent_model,
        {payload_value("json_extract(i.payload_json,'$.toolName')")} tool_name
        FROM {PREFIX}turn_items i LEFT JOIN {PREFIX}runs p ON p.run_id=i.run_id
        WHERE {source_filter} ORDER BY i.rowid LIMIT ?
        )
        SELECT selected.source_rowid,selected.call_id,selected.thread_id,selected.timestamp,selected.status,selected.type,
        selected.decision_id,selected.target,selected.child_run_id,selected.parent_provider,selected.parent_model,
        c.status child_status,c.provider_instance_id child_provider,
        CASE WHEN json_valid(c.payload_json) THEN json_extract(c.payload_json,'$.modelSelection.model') END child_requested_model,
        CASE WHEN json_valid(c.payload_json) THEN json_quote(json_extract(c.payload_json,'$.modelSelection.options')) END child_requested_options,
        selected.tool_name
        FROM selected LEFT JOIN {PREFIX}runs c ON c.run_id=selected.child_run_id
        ORDER BY selected.source_rowid"""


class ReadBatchTooSlow(sqlite3.OperationalError):
    """A bounded rowid read exceeded its short transaction slice and can be retried smaller."""


def read_t3_rowid_batch(db_path, after, through, limit, rowids=None, scope_ids=None, deadline=None,
                        max_read_seconds=None):
    """Read one bounded turn_items rowid range. The query uses only the rowid primary index."""
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        read_deadline = time.monotonic() + (max_read_seconds or OBSERVE_READ_SECONDS)
        if deadline is not None:
            read_deadline = min(read_deadline, deadline)
        db.set_progress_handler(lambda: int(time.monotonic() >= read_deadline), 1000)
        source_filter = 'i.rowid IN (' + ','.join('?' for _ in rowids) + ')' if rowids else 'i.rowid>? AND i.rowid<=?'
        params = list(rowids) if rowids else [after, through]
        try:
            rows = db.execute(t3_batch_sql(source_filter), (*params, limit)).fetchall()
        except sqlite3.OperationalError as error:
            if 'interrupt' in str(error).lower():
                if deadline is not None and time.monotonic() >= deadline:
                    raise BudgetExhausted from None
                raise ReadBatchTooSlow('read_batch_exceeded_200ms') from None
            raise
        db.commit()
    finally:
        db.close()
    calls = []
    matched_rowids = []
    for row in rows:
        call = dict(row)
        call.pop('tool_name', None)
        source_rowid = int(call.pop('source_rowid'))
        call_type = call.pop('type')
        # Match the previous collector's type guard and case-insensitive SQL LIKE.
        payload_tool = row['tool_name']
        if call_type != 'dynamic_tool' or not isinstance(payload_tool, str) or not payload_tool.lower().endswith('delegate_task'):
            continue
        matched_rowids.append(source_rowid)
        for key in ('target', 'child_requested_options'):
            call[key] = json.loads(call[key]) if call[key] else None
        call['_source_rowid'] = source_rowid
        if scope_ids is not None and call['decision_id'] not in scope_ids:
            from delegation_audit import usage_unknown
            call['observed_child_usage'] = usage_unknown('not_in_scope')
        calls.append(call)
    return rows[-1]['source_rowid'] if rows and not rowids else after, calls, len(rows), matched_rowids, rows[-1]['call_id'] if rows and not rowids else None


def read_child_usage_for_call(db_path, child_run_id, deadline=None):
    if not child_run_id:
        from delegation_audit import usage_unknown
        return usage_unknown('no_child_run')
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        if deadline is not None:
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        from delegation_audit import read_child_usage
        usage = read_child_usage(db, child_run_id, close_batches=True, deadline=deadline)
        db.commit()
        return usage
    except BudgetExhausted:
        raise
    except sqlite3.Error:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted from None
        from delegation_audit import usage_unknown
        return usage_unknown('unavailable', 'read_error')
    finally:
        db.close()


def database_identity(db_path, db):
    info = os.stat(db_path)
    table = db.execute("SELECT rootpage FROM sqlite_master WHERE type='table' AND name=?", (PREFIX + 'turn_items',)).fetchone()
    return {'path': str(Path(db_path).resolve()), 'device': info.st_dev, 'inode': info.st_ino,
            'application_id': db.execute('PRAGMA application_id').fetchone()[0],
            'user_version': db.execute('PRAGMA user_version').fetchone()[0], 'turn_items_rootpage': table[0] if table else None}


def valid_anchor_checkpoint(anchors, cursor):
    return (type(cursor) is int and 0 <= cursor < 2**63 and isinstance(anchors, dict)
            and len(anchors) <= MAX_STATE_ANCHORS
            and all(isinstance(rowid, str) and re.fullmatch(r'[1-9][0-9]{0,18}', rowid)
                    and int(rowid) < 2**63 and isinstance(turn_item_id, str) and turn_item_id
                    for rowid, turn_item_id in anchors.items()))


def anchors_valid(db, anchors, cursor):
    kept = {}
    for rowid, turn_item_id in anchors.items():
        row = db.execute(f'SELECT turn_item_id FROM {PREFIX}turn_items WHERE rowid=?', (int(rowid),)).fetchone()
        if row is None:
            moved = db.execute(f'SELECT rowid FROM {PREFIX}turn_items WHERE turn_item_id=?', (turn_item_id,)).fetchone()
            if moved is not None:
                return False, {}, 'anchor_row_moved'
            continue
        if row[0] != turn_item_id:
            return False, {}, 'anchor_rowid_reused'
        kept[str(rowid)] = turn_item_id
    cursor_row = db.execute(f'SELECT turn_item_id FROM {PREFIX}turn_items WHERE rowid=?', (cursor,)).fetchone() if cursor else None
    if cursor_row is not None:
        saved_cursor_id = kept.get(str(cursor))
        if saved_cursor_id is not None and saved_cursor_id != cursor_row[0]:
            return False, {}, 'cursor_rowid_reused'
        kept[str(cursor)] = cursor_row[0]
    elif cursor and str(cursor) in kept:
        moved = db.execute(f'SELECT rowid FROM {PREFIX}turn_items WHERE turn_item_id=?', (kept[str(cursor)],)).fetchone()
        if moved is not None:
            return False, {}, 'cursor_row_moved'
        kept.pop(str(cursor), None)
    return True, kept, None


def remember_anchor(anchors, rowid, turn_item_id):
    if turn_item_id:
        anchors[str(rowid)] = turn_item_id
        if len(anchors) > MAX_STATE_ANCHORS:
            anchors = dict(sorted(anchors.items(), key=lambda item: int(item[0]))[-MAX_STATE_ANCHORS:])
    return anchors


def reset_call_index(call_db):
    call_db.execute('DELETE FROM known_calls')
    call_db.execute('DELETE FROM quarantined_rows')
    identity = str(uuid.uuid4())
    call_db.execute('UPDATE index_meta SET instance=? WHERE id=1', (identity,))
    call_db.commit()
    return identity


def remember_calls(call_db, calls, commit=True):
    terminal = {'completed', 'failed', 'cancelled', 'interrupted'}
    call_db.executemany('INSERT INTO known_calls(source_rowid,turn_item_id,child_run_id,decision_id,settled) VALUES(?,?,?,?,?) '
                        'ON CONFLICT(source_rowid) DO UPDATE SET turn_item_id=excluded.turn_item_id, '
                        'child_run_id=excluded.child_run_id,decision_id=excluded.decision_id,settled=excluded.settled',
                        [(c['_source_rowid'], c['call_id'], c.get('child_run_id'), c.get('decision_id'),
                          int(c.get('status') in terminal and (not c.get('child_run_id') or c.get('child_status') in terminal)))
                         for c in calls])
    if commit:
        call_db.commit()


def mark_calls_unsettled(call_db, calls, commit=True):
    call_db.executemany('UPDATE known_calls SET settled=0 WHERE source_rowid=?',
                        [(call['_source_rowid'],) for call in calls])
    if commit:
        call_db.commit()


def collect_indexed_thread_facts(db_path, call_db, scope_ids, run_owner, deadline, after_rowid=0):
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        db.execute('PRAGMA query_only=ON')
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        found, subjects, after = [], 0, after_rowid
        while time.monotonic() < deadline:
            page = call_db.execute('SELECT source_rowid,child_run_id,decision_id FROM known_calls '
                                   'WHERE source_rowid>? ORDER BY source_rowid LIMIT ?',
                                   (after, OBSERVE_BATCH_ROWS)).fetchall()
            if not page:
                return found, subjects, after, True
            for rowid, run_id, decision in page:
                if run_id and decision in scope_ids:
                    try:
                        facts = child_thread_facts(db, run_id, decision, {'run_id': run_id}, run_owner,
                                                   include_thread_snapshot=True, deadline=deadline, call_db=call_db)
                    except BudgetExhausted as error:
                        found.extend(error.observations)
                        return found, subjects, after, False
                    found.extend(facts)
                    subjects += 1
                after = rowid
            if len(page) < OBSERVE_BATCH_ROWS:
                return found, subjects, after, True
        return found, subjects, after, False
    except sqlite3.Error as error:
        if time.monotonic() >= deadline:
            return found, subjects, after, False
        raise error
    finally:
        db.close()


def delete_stale_calls(call_db, requested, matched, commit=True):
    stale = sorted(set(requested) - set(matched))
    call_db.executemany('DELETE FROM known_calls WHERE source_rowid=?', [(rowid,) for rowid in stale])
    if commit:
        call_db.commit()


def sync_call_range(call_db, after, through, calls, matched):
    known = [row[0] for row in call_db.execute(
        'SELECT source_rowid FROM known_calls WHERE source_rowid>? AND source_rowid<=?', (after, through))]
    delete_stale_calls(call_db, known, matched, commit=False)
    remember_calls(call_db, calls, commit=False)
    call_db.commit()


def note_quarantine(call_db, rowid, error):
    row = call_db.execute('SELECT attempts FROM quarantined_rows WHERE source_rowid=?', (rowid,)).fetchone()
    attempts = (row[0] if row else 0) + 1
    call_db.execute('INSERT OR REPLACE INTO quarantined_rows(source_rowid,reason,attempts) VALUES(?,?,?)',
                    (rowid, short(error), attempts))
    call_db.commit()
    return attempts


def next_source_rowid(db_path, after, through):
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        return db.execute(f'SELECT rowid FROM {PREFIX}turn_items WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT 1',
                          (after, through)).fetchone()
    finally:
        db.close()


class T3Unavailable(Exception):
    pass


def require_t3_details(batch, fallback):
    if batch['state'] == 'unavailable':
        raise T3Unavailable(batch.get('reason') or fallback)
    if batch['state'] not in ('ok', 'partial'):
        raise sqlite3.OperationalError(batch.get('reason') or fallback)


def incremental_t3(db_path, scope_ids, targets, state_path, deadline, ledger_marker=None):
    """Collect indexed rowid batches and resume from private, ledger-bound state."""
    if not db_path:
        return result('unavailable', 'no_db_supplied')
    if not Path(db_path).exists():
        return result('unavailable', 'database_missing')
    state_path = Path(state_path)
    try:
        private_parent(state_path)
        private_file(state_path)
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        if not isinstance(state, dict):
            return result('error', 'observe_state_invalid')
        call_db, call_index_id, _ = open_call_index(state_path)
        db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
        db.execute('PRAGMA query_only=ON')
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        index_issue = observe_index_issue(db)
        if index_issue:
            return result('unavailable', index_issue)
        high = db.execute(f'SELECT coalesce(max(rowid),0) FROM {PREFIX}turn_items').fetchone()[0]
        identity = database_identity(db_path, db)
        previous_ledger = state.get('ledger')
        ledger_matches = ledger_prefix_matches(previous_ledger, ledger_marker, deadline)
        current_anchors, current_rowid = state.get('anchors', {}), state.get('rowid', 0)
        anchors_ok, anchors, reset_reason = (
            anchors_valid(db, current_anchors, current_rowid)
            if valid_anchor_checkpoint(current_anchors, current_rowid) else (False, {}, 'anchors_invalid')
        )
        if type(state.get('rowid')) is int and state['rowid'] > high:
            reset_reason = 'high_water_rewound'
        elif state and not ledger_matches:
            reset_reason = 'ledger_prefix_changed'
        elif state.get('rowid') is not None and (state.get('database_identity') != identity or state.get('call_index_id') != call_index_id):
            reset_reason = 'database_identity_changed'
        valid = (state.get('database_identity') == identity and state.get('call_index_id') == call_index_id
                 and ledger_matches and anchors_ok and 'rowid' in state and state['rowid'] <= high)
        if state and not valid:
            state = {}
            call_index_id = reset_call_index(call_db)
        initial = 'rowid' not in state
        cursor = max(0, high - OBSERVE_INITIAL_ROWS) if initial else state['rowid']
        floor = cursor
        anchors = state.get('anchors', {})
        if initial and cursor:
            anchor = db.execute(f'SELECT rowid,turn_item_id FROM {PREFIX}turn_items WHERE rowid<=? ORDER BY rowid DESC LIMIT 1',
                                (cursor,)).fetchone()
            if anchor:
                anchors[str(anchor[0])] = anchor[1]
        refresh_after = state.get('refresh_after', 0)
        refresh_unsettled_after = state.get('refresh_unsettled_after', 0)
        thread_after = state.get('thread_after', 0)
        found, subjects, scanned, refreshed = [], 0, 0, 0
        details_deferred = False
        time_deferred = False
        refresh_done = True
        refresh_error = False
        refresh_deadline = time.monotonic() + max(0, deadline - time.monotonic()) * 0.5
        active_limit = OBSERVE_REFRESH_ROWS // 2
        active_page = call_db.execute('SELECT source_rowid FROM known_calls WHERE settled=0 AND source_rowid>? '
                                      'ORDER BY source_rowid LIMIT ?', (refresh_unsettled_after, active_limit)).fetchall()
        if not active_page:
            refresh_unsettled_after = 0
            active_page = call_db.execute('SELECT source_rowid FROM known_calls WHERE settled=0 '
                                          'ORDER BY source_rowid LIMIT ?', (active_limit,)).fetchall()
        settled_limit = OBSERVE_REFRESH_ROWS - len(active_page)
        settled_page = call_db.execute('SELECT source_rowid FROM known_calls WHERE settled=1 AND source_rowid>? '
                                       'ORDER BY source_rowid LIMIT ?', (refresh_after, settled_limit)).fetchall() if settled_limit else []
        if settled_limit and not settled_page:
            refresh_after = 0
            settled_page = call_db.execute('SELECT source_rowid FROM known_calls WHERE settled=1 '
                                           'ORDER BY source_rowid LIMIT ?', (settled_limit,)).fetchall()
        page = [(rowid, True) for (rowid,) in active_page] + [(rowid, False) for (rowid,) in settled_page]
        completed_page = True
        for rowid, was_unsettled in page:
            if time.monotonic() >= refresh_deadline:
                refresh_done = completed_page = False
                break
            try:
                call_db.execute('SAVEPOINT refresh_row')
                _, calls, count, matched, _ = read_t3_rowid_batch(
                    db_path, cursor, high, 1, [rowid], scope_ids, refresh_deadline)
                delete_stale_calls(call_db, [rowid], matched, commit=False)
                remember_calls(call_db, calls, commit=False)
                run_owner = indexed_run_owners(call_db, [c.get('child_run_id') for c in calls])
                batch = collect_t3(db_path, scope_ids, targets, calls_override=calls, deadline=refresh_deadline,
                                   run_owner_override=run_owner, include_thread_snapshot=cursor >= high,
                                   call_db=call_db) if calls else result('ok')
                require_t3_details(batch, 'T3 row failed')
                if batch['state'] == 'partial':
                    mark_calls_unsettled(call_db, calls, commit=False)
                call_db.execute('RELEASE refresh_row')
                call_db.commit()
                found.extend(batch['observations'])
                subjects += batch['subjects_checked']
                refreshed += count
                if was_unsettled:
                    refresh_unsettled_after = rowid
                else:
                    refresh_after = rowid
                if batch['state'] == 'partial':
                    details_deferred = True
                    if batch.get('reason') == 'time_budget_exhausted':
                        time_deferred = True
                        refresh_done = completed_page = False
                        break
                call_db.execute('DELETE FROM quarantined_rows WHERE source_rowid=?', (rowid,))
                if was_unsettled:
                    refresh_unsettled_after = rowid
                else:
                    refresh_after = rowid
            except BudgetExhausted:
                if call_db.in_transaction:
                    call_db.execute('ROLLBACK TO refresh_row')
                    call_db.execute('RELEASE refresh_row')
                refresh_done = completed_page = False
                break
            except ReadBatchTooSlow:
                if call_db.in_transaction:
                    call_db.execute('ROLLBACK TO refresh_row')
                    call_db.execute('RELEASE refresh_row')
                attempts = note_quarantine(call_db, rowid, 'read_batch_exceeded_200ms')
                if attempts >= 3:
                    if was_unsettled:
                        refresh_unsettled_after = rowid
                    else:
                        refresh_after = rowid
                    continue
                refresh_done = completed_page = False
                break
            except (sqlite3.Error, ValueError, TypeError, KeyError, IndexError, OSError) as error:
                if call_db.in_transaction:
                    call_db.execute('ROLLBACK TO refresh_row')
                    call_db.execute('RELEASE refresh_row')
                if isinstance(error, (sqlite3.Error, OSError)) or time.monotonic() >= refresh_deadline:
                    refresh_error = isinstance(error, OSError) or time.monotonic() < refresh_deadline
                    refresh_done = completed_page = False
                    break
                note_quarantine(call_db, rowid, error)
                if was_unsettled:
                    refresh_unsettled_after = rowid
                else:
                    refresh_after = rowid
        if call_db.in_transaction:
            call_db.commit()
        if completed_page and len(settled_page) < settled_limit:
            refresh_after = 0
        remaining_active = call_db.execute('SELECT count(*) FROM known_calls WHERE settled=0 AND source_rowid>?',
                                           (refresh_unsettled_after,)).fetchone()[0]
        refresh_done = remaining_active == 0 and not details_deferred and not refresh_error
        if completed_page:
            if len(active_page) < active_limit:
                refresh_unsettled_after = 0
        retry_deadline = time.monotonic() + max(0, deadline - time.monotonic()) * 0.1
        quarantined_page = call_db.execute('SELECT source_rowid,attempts FROM quarantined_rows WHERE source_rowid<=? ORDER BY attempts,source_rowid LIMIT 25',
                                           (high,)).fetchall()
        for rowid, attempts in quarantined_page:
            if time.monotonic() >= retry_deadline:
                break
            try:
                _, calls, count, matched, _ = read_t3_rowid_batch(
                    db_path, cursor, high, 1, [rowid], scope_ids, retry_deadline,
                    max_read_seconds=min(2.0, OBSERVE_READ_SECONDS * (2 ** max(0, attempts - 1))))
                delete_stale_calls(call_db, [rowid], matched)
                remember_calls(call_db, calls)
                run_owner = indexed_run_owners(call_db, [c.get('child_run_id') for c in calls])
                batch = collect_t3(db_path, scope_ids, targets, calls_override=calls, deadline=retry_deadline,
                                   run_owner_override=run_owner, include_thread_snapshot=False, call_db=call_db) if calls else result('ok')
                require_t3_details(batch, 'T3 retry failed')
                found.extend(batch['observations'])
                subjects += batch['subjects_checked']
                refreshed += count
                if batch['state'] == 'partial':
                    mark_calls_unsettled(call_db, calls)
                    details_deferred = True
                    break
                call_db.execute('DELETE FROM quarantined_rows WHERE source_rowid=?', (rowid,))
                call_db.commit()
            except BudgetExhausted:
                break
            except ReadBatchTooSlow:
                note_quarantine(call_db, rowid, 'read_batch_exceeded_200ms')
                continue
            except (sqlite3.Error, ValueError, TypeError, KeyError, IndexError, OSError) as error:
                if isinstance(error, (sqlite3.Error, OSError)):
                    break
                note_quarantine(call_db, rowid, error)
        while cursor < high and time.monotonic() < deadline:
            try:
                next_cursor, calls, count, matched_rowids, anchor_key = read_t3_rowid_batch(
                    db_path, cursor, high, OBSERVE_BATCH_ROWS, scope_ids=scope_ids, deadline=deadline)
                if next_cursor == cursor:
                    break
                sync_call_range(call_db, cursor, next_cursor, calls, matched_rowids)
                call_db.execute('DELETE FROM quarantined_rows WHERE source_rowid>? AND source_rowid<=?',
                                (cursor, next_cursor))
                call_db.commit()
                run_owner = indexed_run_owners(call_db, [c.get('child_run_id') for c in calls])
                batch = collect_t3(db_path, scope_ids, targets, calls_override=calls, deadline=deadline,
                                   run_owner_override=run_owner, include_thread_snapshot=next_cursor >= high,
                                   call_db=call_db) if calls else result('ok')
                require_t3_details(batch, 'T3 batch failed')
                found.extend(batch['observations'])
                subjects += batch['subjects_checked']
                scanned += count
                cursor = next_cursor
                anchors = remember_anchor(anchors, cursor, anchor_key)
                if batch['state'] == 'partial':
                    mark_calls_unsettled(call_db, calls)
                    details_deferred = True
                    if batch.get('reason') == 'time_budget_exhausted':
                        time_deferred = True
                        refresh_done = False
            except BudgetExhausted:
                break
            except (sqlite3.Error, ValueError, TypeError, KeyError, IndexError, OSError) as error:
                # Retry a bad batch row by row. Quarantine only the row that still fails so later rows advance.
                if time.monotonic() >= deadline:
                    break
                if isinstance(error, (sqlite3.Error, OSError)) and not isinstance(error, ReadBatchTooSlow):
                    raise
                single_cursor = cursor
                slow_row = False
                for _ in range(OBSERVE_BATCH_ROWS):
                    one_cursor, one_count, anchor_key = None, 0, None
                    try:
                        one_cursor, one_calls, one_count, one_ids, anchor_key = read_t3_rowid_batch(
                            db_path, single_cursor, high, 1, scope_ids=scope_ids, deadline=deadline)
                        if one_cursor == single_cursor:
                            break
                        sync_call_range(call_db, single_cursor, one_cursor, one_calls, one_ids)
                        call_db.execute('DELETE FROM quarantined_rows WHERE source_rowid=?', (one_cursor,))
                        call_db.commit()
                        run_owner = indexed_run_owners(call_db, [c.get('child_run_id') for c in one_calls])
                        one = collect_t3(db_path, scope_ids, targets, calls_override=one_calls, deadline=deadline,
                                         run_owner_override=run_owner, include_thread_snapshot=one_cursor >= high,
                                         call_db=call_db) if one_calls else result('ok')
                        require_t3_details(one, 'T3 row failed')
                        found.extend(one['observations'])
                        subjects += one['subjects_checked']
                        if one['state'] == 'partial':
                            mark_calls_unsettled(call_db, one_calls)
                            details_deferred = True
                            refresh_done = False
                    except BudgetExhausted:
                        break
                    except ReadBatchTooSlow:
                        bad_row = next_source_rowid(db_path, single_cursor, high)
                        bad_rowid = bad_row[0] if bad_row else None
                        if bad_rowid is None:
                            break
                        attempts = note_quarantine(call_db, bad_rowid, 'read_batch_exceeded_200ms')
                        if attempts >= 3:
                            single_cursor = bad_rowid
                            cursor = bad_rowid
                            scanned += 1
                            anchor = db.execute(f'SELECT turn_item_id FROM {PREFIX}turn_items WHERE rowid=?',
                                                (bad_rowid,)).fetchone()
                            anchors = remember_anchor(anchors, bad_rowid, anchor[0] if anchor else None)
                            continue
                        slow_row = True
                        break
                    except (sqlite3.Error, ValueError, TypeError, KeyError, IndexError, OSError) as row_error:
                        if isinstance(row_error, (sqlite3.Error, OSError)):
                            if isinstance(row_error, ReadBatchTooSlow) or (isinstance(row_error, sqlite3.Error) and
                                    any(term in str(row_error).lower() for term in ('locked', 'busy', 'interrupt'))):
                                slow_row = True
                                break
                            raise
                        bad_row = one_cursor if one_cursor is not None else next_source_rowid(db_path, single_cursor, high)
                        bad_rowid = bad_row[0] if isinstance(bad_row, tuple) else bad_row
                        if bad_rowid is None:
                            break
                        note_quarantine(call_db, bad_rowid, row_error)
                        one_cursor, one_count = bad_rowid, 1
                    single_cursor = one_cursor
                    scanned += one_count
                    cursor = one_cursor
                    anchors = remember_anchor(anchors, cursor, anchor_key)
                    if time.monotonic() >= deadline:
                        break
                if cursor == single_cursor and time.monotonic() < deadline:
                    if slow_row:
                        break
                    continue
                if time.monotonic() >= deadline:
                    break
        thread_done = True
        if cursor >= high:
            run_owner = {}
            thread_facts, thread_subjects, thread_after, thread_done = collect_indexed_thread_facts(
                db_path, call_db, scope_ids, run_owner, deadline, after_rowid=thread_after)
            found.extend(thread_facts)
            subjects += thread_subjects
            if thread_done:
                thread_after = 0
        quarantined = call_db.execute('SELECT count(*) FROM quarantined_rows').fetchone()[0]
        budget_exhausted = time.monotonic() >= deadline
        exhausted = cursor < high or not refresh_done or not thread_done or details_deferred
        reason = ('time_budget_exhausted' if budget_exhausted or time_deferred else
                  'usage_refresh_pending' if details_deferred else
                  'refresh_pending' if not refresh_done else 'time_budget_exhausted' if exhausted else
                  'rows_quarantined' if quarantined else None)
        outcome = result('partial' if exhausted or quarantined else 'ok', reason, subjects, found,
                         incremental={'initial_window': f'last {OBSERVE_INITIAL_ROWS} turn_items rowids' if initial else None,
                                      'reset_reason': reset_reason if initial and reset_reason else None,
                                      'high_water_before': state.get('rowid'), 'rowid_from': floor, 'rowid_through': cursor,
                                      'snapshot_high_water': high, 'rows_scanned': scanned, 'rows_refreshed': refreshed,
                                      'refresh_cursor': refresh_after, 'refresh_unsettled_cursor': refresh_unsettled_after,
                                      'thread_cursor': thread_after,
                                      'quarantined_rows': quarantined,
                                      'budget_exhausted': budget_exhausted},
                         _state={'database_identity': identity, 'call_index_id': call_index_id, 'rowid': cursor,
                                 'anchors': anchors, 'refresh_after': refresh_after,
                                 'refresh_unsettled_after': refresh_unsettled_after, 'thread_after': thread_after,
                                 'ledger': state.get('ledger'),
                                 'git_cursor': state.get('git_cursor'), 'destination_cursors': state.get('destination_cursors', {})})
        return outcome
    except BudgetExhausted:
        if 'call_index_id' in locals() and 'cursor' in locals():
            return result('partial', 'time_budget_exhausted', locals().get('subjects', 0), locals().get('found', []), _state={
                'database_identity': locals().get('identity'), 'call_index_id': call_index_id, 'rowid': cursor,
                'anchors': locals().get('anchors', state.get('anchors', {})),
                'refresh_after': locals().get('refresh_after', state.get('refresh_after', 0)),
                'refresh_unsettled_after': locals().get('refresh_unsettled_after', state.get('refresh_unsettled_after', 0)),
                'thread_after': locals().get('thread_after', state.get('thread_after', 0)),
                'ledger': state.get('ledger'), 'git_cursor': state.get('git_cursor'),
                'destination_cursors': state.get('destination_cursors', {})})
        return result('partial', 'time_budget_exhausted')
    except (OSError, ValueError, sqlite3.Error, T3Unavailable) as error:
        state_name = 'error'
        reason = short(error)
        if isinstance(error, T3Unavailable):
            state_name = 'partial' if locals().get('found') else 'unavailable'
            reason = str(error)
        if 'call_index_id' in locals() and 'cursor' in locals():
            return result(state_name, reason, locals().get('subjects', 0), locals().get('found', []), _state={
                'database_identity': locals().get('identity'), 'call_index_id': call_index_id, 'rowid': cursor,
                'anchors': locals().get('anchors', state.get('anchors', {})),
                'refresh_after': locals().get('refresh_after', state.get('refresh_after', 0)),
                'refresh_unsettled_after': locals().get('refresh_unsettled_after', state.get('refresh_unsettled_after', 0)),
                'thread_after': locals().get('thread_after', state.get('thread_after', 0)),
                'ledger': state.get('ledger'), 'git_cursor': state.get('git_cursor'),
                'destination_cursors': state.get('destination_cursors', {})})
        return result(state_name, reason)
    finally:
        if 'db' in locals():
            db.close()
        if 'call_db' in locals():
            call_db.close()


# ---- destinations -----------------------------------------------------------------------------------------------------

def destination_observations(source, request_id, record):
    """Facts for one request from a destination's observe command (untrusted). Every string is an enum member or 'redacted'."""
    if not isinstance(record, dict) or type(record.get('found')) is not bool:
        raise ValueError('request record needs a boolean found')
    ids = {'request_id': request_id}
    if not record['found']:
        return [store.make_observation(source, request_id, request_id, 'destination_assignment', {'found': False}, source_ids=ids)]
    stamps, unknown = timestamps(created_at=record.get('created_at'), cancelled_at=record.get('cancelled_at'))
    unknown = {k: v for k, v in unknown.items() if not (k == 'cancelled_at' and record.get('cancelled_at') is None)}
    found = [store.make_observation(
        source, request_id, request_id, 'destination_assignment',
        {'found': True, 'status': enum(record.get('status'), ASSIGNMENT_STATUSES), 'task_kind': enum(record.get('task_kind'), TASK_KINDS),
         'source': enum(record.get('source'), TASK_SOURCES), 'cancelled_reason': enum(record.get('cancelled_reason'), CANCEL_REASONS)},
        source_ids=ids, source_timestamps=stamps, unknown=unknown)]
    for report in record.get('reports') or []:
        stamps, unknown = timestamps(created_at=report.get('created_at'))
        receipt = report.get('receipt_id')
        receipt = receipt if isinstance(receipt, str) and RECEIPT_ID.fullmatch(receipt) else None
        found.append(store.make_observation(
            source, request_id, request_id, 'destination_report',
            {'outcome': enum(report.get('outcome'), REPORT_OUTCOMES), 'receipt_id': receipt},
            source_ids=ids | {'receipt_id': receipt}, source_timestamps=stamps, unknown=unknown))
    for event in record.get('events') or []:
        stamps, unknown = timestamps(at=event.get('at'))
        event_id = event.get('event_id')
        event_id = event_id if type(event_id) is int and event_id >= 0 else None
        found.append(store.make_observation(
            source, request_id, request_id, 'destination_event',
            {'event_id': event_id, 'event_type': enum(event.get('type'), EVENT_TYPES), 'actor_kind': enum(event.get('actor_kind'), ACTOR_KINDS),
             'reason': enum(event.get('reason'), EVENT_REASONS)}, source_ids=ids | {'event_id': event_id}, source_timestamps=stamps, unknown=unknown))
    return found


def ask_destination(entry, ids, deadline=None):
    """Run the observe command for one batch. Returns (requests dict, None) or (None, reason)."""
    timeout = min(entry['timeout_seconds'], OBSERVE_TIMEOUT_CAP)
    if deadline is not None:
        timeout = min(timeout, max(0.01, deadline - time.monotonic()))
    stdout, code, failure = destination_store.run_bounded(
        entry['observe_command'] + ['--stdin'], timeout, ('\n'.join(ids) + '\n').encode(), OBSERVE_OUTPUT_LIMIT)
    if failure:
        if failure == 'timeout' and deadline is not None and time.monotonic() >= deadline:
            return None, 'time_budget_exhausted'
        return None, f'observe_command_{failure}'
    try:
        value = json.loads(stdout.decode('utf-8'))
    except ValueError:
        return None, 'observe_command_invalid_json'
    if not isinstance(value, dict):
        return None, 'observe_command_invalid_shape'
    if 'error' in value:
        return None, 'observe_command_reported_error'
    if code != 0:
        return None, 'observe_command_nonzero_exit'
    if not isinstance(value.get('requests'), dict):
        return None, 'observe_command_invalid_shape'
    return value['requests'], None


def collect_destination(entry, ids, deadline=None, start_after=None, batch_size=BATCH):
    name = entry['name'] if entry else None
    if entry is None:
        return result('unavailable', 'destination_not_configured')
    if 'observe_command' not in entry:
        return result('unavailable', 'no_observe_command')
    source = f'destination:{name}'
    found, reason, checked = [], None, 0
    ordered = [item for item in sorted(ids) if start_after is None or item > start_after]
    start = 0
    while start < len(ordered):
        if deadline is not None and time.monotonic() >= deadline:
            return result('partial', 'time_budget_exhausted', checked, found, _cursor=start_after,
                          _batch_size=batch_size)
        batch = ordered[start:start + batch_size]
        requests, reason = ask_destination(entry, batch, deadline)
        if reason:
            if reason == 'time_budget_exhausted':
                return result('partial', reason, checked, found, _cursor=start_after,
                              _batch_size=max(1, batch_size // 2))
            break
        for request_id in batch:
            checked += 1
            try:
                if request_id not in requests:
                    raise ValueError('request id missing from output')
                found += destination_observations(source, request_id, requests[request_id])
                start_after = request_id
            except (ValueError, TypeError, AttributeError) as error:
                reason = f'observe_command_invalid_record: {short(error)}'
                # Revisit earlier IDs next run: their statuses may change while a later record is bad.
                start_after = None
                break
        if reason:
            break
        start += len(batch)
        batch_size = min(BATCH, batch_size * 2)
    state = 'error' if reason else 'ok'
    cursor = start_after if not reason and deadline is not None and time.monotonic() >= deadline else None
    return result('partial' if cursor else state, 'time_budget_exhausted' if cursor else reason,
                  checked, found, _cursor=cursor, _batch_size=batch_size if cursor else None)


# ---- git --------------------------------------------------------------------------------------------------------------

class GitUnavailable(Exception):
    pass


class Ineligible(Exception):
    """The evidence is not something observe may read (no repo, not a root, no such commit): counted in `skipped`."""


class GitFailure(Exception):
    """git could not answer (timeout, output limit, non-zero exit, a missing local object): counted in `failed`, never healthy."""


def failure_reason(repo, deadline=None):
    """A non-zero exit in a partial clone usually means a missing object that only the promisor remote has; observe never fetches it."""
    timeout = GIT_TIMEOUT if deadline is None else max(0.01, min(GIT_TIMEOUT, deadline - time.monotonic()))
    stdout, code, failure = destination_store.run_bounded(git_argv(repo, 'config', '--get-regexp', r'^remote\..*\.promisor$'), timeout,
                                                          limit=GIT_OUTPUT_LIMIT, env=git_env())
    promisor = not failure and code == 0 and any(line.split()[-1:] == [b'true'] for line in stdout.splitlines())
    return 'git_missing_local_object' if promisor else 'git_failed'


def git(repo, *args, deadline=None):
    """Read-only git with GIT_* cleared, no optional locks, no lazy fetch, bounded time and output. Returns stdout text; raises GitFailure."""
    if deadline is not None and deadline - time.monotonic() <= 0:
        raise BudgetExhausted
    timeout = GIT_TIMEOUT if deadline is None else max(0.01, min(GIT_TIMEOUT, deadline - time.monotonic()))
    stdout, code, failure = destination_store.run_bounded(git_argv(repo, *args), timeout, limit=GIT_OUTPUT_LIMIT, env=git_env())
    if failure == 'missing_binary':
        raise GitUnavailable('git_not_found')
    if failure:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted
        raise GitFailure(f'git_{failure}')
    if code != 0:
        raise GitFailure(failure_reason(repo, deadline))
    return stdout.decode('utf-8', 'replace')


def path_kind(path):
    """'dir', 'file', 'other' or 'absent' for one path; a final symlink is followed explicitly (dangling = 'absent'). Only real absence is 'absent':
    a permission or I/O error is a GitFailure ('filesystem_unreadable'), never a healthy skip."""
    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return 'absent'
    except OSError:
        raise GitFailure('filesystem_unreadable') from None
    if stat.S_ISLNK(mode):
        try:
            mode = os.stat(path).st_mode
        except (FileNotFoundError, NotADirectoryError):
            return 'absent'
        except OSError:
            raise GitFailure('filesystem_unreadable') from None
    return 'dir' if stat.S_ISDIR(mode) else 'file' if stat.S_ISREG(mode) else 'other'


def is_repo_root(repo, deadline=None):
    """The path is a repository itself, not a directory inside another one: no other repo is ever scanned.

    A directory with neither `.git` nor the files of a bare repository is not a root, whatever git would discover above it. For a
    candidate root, git must confirm it; any failure to answer (dubious ownership, unreadable config, a non-zero exit) is a GitFailure.
    """
    if path_kind(os.path.join(repo, '.git')) != 'absent':
        return os.path.realpath(git(repo, 'rev-parse', '--show-toplevel', deadline=deadline).strip()) == os.path.realpath(repo)
    if path_kind(os.path.join(repo, 'HEAD')) == 'file' and path_kind(os.path.join(repo, 'objects')) == 'dir':
        return git(repo, 'rev-parse', '--git-dir', deadline=deadline).strip() == '.'  # a bare repository
    return False


def touched_files(repo, sha, deadline=None):
    names = [n for n in git(repo, 'diff-tree', '-r', '--no-renames', '--no-commit-id', '--name-only', '--root', sha, deadline=deadline).splitlines() if n]
    return set(names[:GIT_MAX_FILES]), len(names) > GIT_MAX_FILES


def later_commits(repo, sha, start, end, deadline=None):
    """[(sha, committed_at, set of files)] for commits not reachable from `sha`, committed within [start, end]."""
    text = git(repo, 'log', '--all', f'^{sha}', f'--since-as-filter={start.isoformat()}', f'--before={end.isoformat()}', '--no-renames',
               f'--max-count={GIT_MAX_COMMITS}', '--name-only', '--format=%x01%H %cI', '--', deadline=deadline)
    commits = []
    for block in text.split('\x01')[1:]:
        head, _, names = block.partition('\n')
        commit, _, when = head.partition(' ')
        commits.append((commit, when.strip(), {n for n in names.splitlines() if n}))
    return commits, len(commits) >= GIT_MAX_COMMITS


def reverting_commits(repo, sha, start, end, deadline=None):
    """Later commits whose message says 'This reverts commit <sha>'. The message is matched by git and never read."""
    text = git(repo, 'log', '--all', f'^{sha}', f'--since-as-filter={start.isoformat()}', f'--before={end.isoformat()}', '-F',
               f'--grep=This reverts commit {sha}', f'--max-count={MAX_REVERTS}', '--format=%H %cI', '--', deadline=deadline)
    return [tuple(line.split(' ', 1)) for line in text.splitlines() if line.strip()]


def scan_commit(close, ref, window_days, now, deadline=None):
    """Candidate follow-up signals for one evidenced commit of one close. Raises Ineligible (skip) or GitFailure (operational)."""
    repo, sha = ref['repo'], ref['sha']
    if not (os.path.isabs(repo) and SHA1.fullmatch(sha) and path_kind(repo) == 'dir'):
        raise Ineligible('repo_missing')
    if not is_repo_root(repo, deadline):
        raise Ineligible('not_a_repository_root')
    if deadline is not None and time.monotonic() >= deadline:
        raise BudgetExhausted
    state = commit_state(repo, sha, deadline)
    if state != 'exists':
        if state == 'missing':
            raise Ineligible('sha_missing')
        raise GitFailure('git_timeout' if state == 'timeout' else 'git_failed')
    try:
        committed = stamp(git(repo, 'log', '-1', '--format=%cI', sha, deadline=deadline).strip())
    except ValueError:
        raise GitFailure('git_bad_output') from None
    closed = stamp(close['recorded_at'])
    end = min(now, closed + timedelta(days=window_days))
    files, truncated = touched_files(repo, sha, deadline)
    scope = {'repo': repo, 'evidenced_sha': sha, 'files_touched': len(files), 'files_truncated': truncated,
             'window': {'start': committed.isoformat(), 'end': end.isoformat(), 'days': window_days,
                        'end_bound_by': 'now' if end == now else 'close_time_plus_days'}}
    subject = f'{close["close_id"]}:{sha}'
    ids = {'close_id': close['close_id'], 'evidenced_commit': sha}
    decision = close['decision_id']
    found = [store.make_observation(
        'git', subject, decision, 'git_scan', {'evidenced_sha': sha, 'committed_at': committed.isoformat(),
                                               'files_touched': len(files), 'window_days': window_days,
                                               'meaning': store.LABELS['git']},
        source_ids=ids, source_timestamps={'committed_at': committed.isoformat()}, scope=scope)]
    if end >= committed:
        commits, capped = later_commits(repo, sha, committed, end, deadline)
        scope = scope | {'commits_capped': capped}
        for commit, when, names in commits:
            overlap = len(files & names)
            if commit != sha and overlap and stamp(when) >= committed:
                found.append(store.make_observation(
                    'git', subject, decision, 'same_file_later_commit',
                    {'sha': commit, 'committed_at': stamp(when).isoformat(), 'overlapping_file_count': overlap},
                    source_ids=ids | {'later_commit': commit}, source_timestamps={'committed_at': stamp(when).isoformat()}, scope=scope))
        for commit, when in reverting_commits(repo, sha, committed, end, deadline):
            found.append(store.make_observation(
                'git', subject, decision, 'explicit_revert_reference',
                {'explicit_revert_reference': True, 'evidenced_sha': sha, 'reverting_sha': commit},
                source_ids=ids | {'later_commit': commit}, source_timestamps={'committed_at': stamp(when).isoformat()}, scope=scope))
    return found


def collect_git(outcome_rows, scope_ids, window_days, now, deadline=None, start_after=None):
    closes, _ = split_rows(list(outcome_rows))
    found, checked, skipped, failed = [], 0, {}, {}
    tasks = {}
    for close in closes:
        if close['decision_id'] not in scope_ids:
            continue
        for ref in close['evidence']:
            if ref.get('type') != 'commit':
                continue
            key = json.dumps((close['close_id'], ref['repo'], ref['sha']), separators=(',', ':'))
            tasks.setdefault(key, (close, ref))
    last_key = None
    for key, (close, ref) in sorted(tasks.items()):
        if deadline is not None and time.monotonic() >= deadline:
            return result('partial', 'time_budget_exhausted', checked, found, skipped=dict(sorted(skipped.items())),
                          failed=dict(sorted(failed.items())), _cursor=last_key or start_after)
        if start_after is not None and key <= start_after:
            continue
        checked += 1
        try:
            found += scan_commit(close, ref, window_days, now, deadline)
            last_key = key
        except BudgetExhausted:
            return result('partial', 'time_budget_exhausted', checked - 1, found,
                          skipped=dict(sorted(skipped.items())), failed=dict(sorted(failed.items())), _cursor=last_key or start_after)
        except GitUnavailable as error:
            return result('unavailable', str(error), _cursor=last_key or start_after)
        except Ineligible as error:
            skipped[str(error)] = skipped.get(str(error), 0) + 1
            last_key = key
        except (GitFailure, ValueError) as error:
            reason = str(error) if isinstance(error, GitFailure) else 'git_bad_output'
            failed[reason] = failed.get(reason, 0) + 1
            last_key = key
    extra = {'skipped': dict(sorted(skipped.items())), 'failed': dict(sorted(failed.items()))}
    if not failed:
        return result('ok', None, checked, found, **extra, _cursor=None)
    reason = 'operational_failure: ' + ', '.join(f'{name}={count}' for name, count in extra['failed'].items())
    return result('partial' if checked - sum(failed.values()) - sum(skipped.values()) else 'error', reason, checked, found, **extra,
                  _cursor=None)


# ---- run --------------------------------------------------------------------------------------------------------------

def execute(args):
    """Serialize cursor/ledger updates so concurrent observers cannot lose progress."""
    budget = getattr(args, 'observe_time_budget_seconds', OBSERVE_TIME_BUDGET_SECONDS)
    if type(budget) is not int or not 1 <= budget <= 3600:
        raise ValueError('--observe-time-budget-seconds must be an integer 1-3600')
    state_path = getattr(args, 'observe_state', None) or default_observe_state(getattr(args, 'observations', None))
    process_started = getattr(args, '_observe_process_started_monotonic', None)
    if type(process_started) not in (int, float):
        process_started = time.monotonic()
    deadline = process_started + budget
    try:
        lock_fd = observe_state_lock(state_path, deadline)
    except BudgetExhausted:
        raise ValueError('observe_state_lock_timeout')
    args._observe_deadline = deadline
    try:
        return _execute_locked(args)
    finally:
        del args._observe_deadline
        release_observe_state_lock(lock_fd)


def save_run_checkpoint(state_path, observations, pending, deadline):
    state = pending['state']
    if pending['refresh_ledger']:
        try:
            state['ledger'] = read_last_ledger_line(observations, deadline, state.get('ledger'))
        except BudgetExhausted:
            state['ledger'] = state.get('ledger') or pending['ledger_before'] or empty_ledger_marker(observations)
    save_state(state_path, state)


def recover_observe_run(state_path, pending_path, observations, deadline):
    if not private_file(pending_path):
        return None
    pending = json.loads(pending_path.read_text())
    if pending['observations'] != str(Path(observations).resolve()):
        raise ValueError('pending observation run belongs to a different ledger')
    try:
        fd = os.open(observations, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('observation ledger must be private during recovery')
        try:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('observation ledger busy during run recovery') from error
        before = pending['ledger_before']
        if before is not None:
            if (info.st_dev, info.st_ino) != (before['device'], before['inode']) or info.st_size < before['size']:
                return None
            try:
                prefix = hash_ledger_prefix(observations, before['size'], deadline)
            except BudgetExhausted as error:
                raise ValueError('observation run recovery exceeded time budget') from error
            if prefix != before['prefix_sha256']:
                return None
            stream.seek(before['size'])
        while True:
            if time.monotonic() >= deadline:
                raise ValueError('observation run recovery exceeded time budget')
            line = stream.readline(store.MAX_LEDGER_LINE + 1)
            if not line:
                return None
            if not line.strip():
                continue
            if len(line) > store.MAX_LEDGER_LINE:
                raise ValueError('observation ledger row exceeds size limit')
            run = json.loads(line)
            if not isinstance(run, dict):
                raise ValueError('observation ledger row must be an object')
            if run.get('kind') == 'source_run' and run.get('run_id') == pending['run_id']:
                store.check_row(run)
                os.fsync(stream.fileno())
                save_run_checkpoint(state_path, observations, pending, deadline)
                pending_path.unlink()
                return run | pending['response']


def _execute_locked(args):
    """Collect from every source, append the new facts and one source_run row. Source failures are recorded, not raised."""
    if args.git_window_days is None:
        args.git_window_days = DEFAULT_WINDOW_DAYS
    if type(args.git_window_days) is not int or not 1 <= args.git_window_days <= 3650:
        raise ValueError('--git-window-days must be an integer 1-3650')
    since = stamp(normalize_since(args.since)) if args.since else None
    started = datetime.now(timezone.utc)
    budget = getattr(args, 'observe_time_budget_seconds', OBSERVE_TIME_BUDGET_SECONDS)
    if type(budget) is not int or not 1 <= budget <= 3600:
        raise ValueError('--observe-time-budget-seconds must be an integer 1-3600')
    deadline = getattr(args, '_observe_deadline', time.monotonic() + budget)
    budget_start = deadline - budget
    state_path = Path(getattr(args, 'observe_state', None) or default_observe_state(args.observations))
    pending_path = state_path.with_name(state_path.name + '.pending-run')
    recovered = recover_observe_run(state_path, pending_path, args.observations, deadline)
    if recovered is not None:
        return recovered
    receipts = [r for r in read_receipts(args.receipts) if not since or stamp(r['recorded_at']) >= since]
    outcome_rows = read_outcomes(args.outcomes)
    entries, _ = destination_store.read_destinations(args.destinations)
    by_name = {e['name']: e for e in entries}
    scope = store.decision_sources(receipts, outcome_rows)
    collected = {}
    pending_state = {}
    try:
        previous_state = json.loads(state_path.read_text()) if state_path.exists() else {}
    except (OSError, ValueError):
        previous_state = {}
    if not isinstance(previous_state, dict):
        previous_state = {}
    pending_state.update(previous_state)
    t3_state_updated = False
    destination_cursors = previous_state.get('destination_cursors', {})
    if not isinstance(destination_cursors, dict):
        destination_cursors = {}
    t3_deadline = budget_start + budget * 0.60
    ledger_before = None
    ledger_matches_on_entry = False
    try:
        ledger_before = read_last_ledger_line(args.observations, min(deadline, t3_deadline), previous_state.get('ledger'))
        ledger_matches_on_entry = ledger_prefix_matches(previous_state.get('ledger'), ledger_before)
        t3_result = incremental_t3(args.db, scope.get('t3', set()), {r['decision_id']: r.get('target') for r in receipts},
                                   state_path, min(deadline, t3_deadline), ledger_before)
        collected_state = t3_result.pop('_state', None)
        if collected_state is not None:
            pending_state = collected_state
            t3_state_updated = True
        collected['t3'] = t3_result
    except BudgetExhausted:
        collected['t3'] = result('partial', 'time_budget_exhausted')
    except (OSError, ValueError, sqlite3.Error) as error:
        collected['t3'] = result('error', short(error))
    destination_sources = [(source, ids) for source, ids in sorted(scope.items()) if source.startswith('destination:')]
    destination_start = budget_start + budget * 0.60
    destination_end = budget_start + budget * 0.80
    for source_index, (source, ids) in enumerate(destination_sources):
        if source.startswith('destination:'):
            name = source.split(':', 1)[1]
            slice_deadline = min(deadline, destination_start + (destination_end - destination_start) *
                                 ((source_index + 1) / max(1, len(destination_sources))))
            try:
                saved_destination = destination_cursors.get(source)
                start_after = saved_destination.get('after') if isinstance(saved_destination, dict) else saved_destination
                batch_size = saved_destination.get('batch_size', BATCH) if isinstance(saved_destination, dict) else BATCH
                collected[source] = collect_destination(by_name.get(name), ids, slice_deadline, start_after, batch_size)
            except (OSError, ValueError) as error:
                collected[source] = result('error', short(error))
                continue  # No new progress was reported.
            cursor = collected[source].pop('_cursor', None)
            next_batch_size = collected[source].pop('_batch_size', BATCH)
            if type(next_batch_size) is not int or not 1 <= next_batch_size <= BATCH:
                next_batch_size = BATCH
            if cursor is not None or next_batch_size < BATCH:
                destination_cursors[source] = {'after': cursor, 'batch_size': next_batch_size}
            else:
                destination_cursors.pop(source, None)
    try:
        if time.monotonic() >= deadline:
            collected['git'] = result('partial', 'time_budget_exhausted', _cursor=previous_state.get('git_cursor'))
        else:
            collected['git'] = collect_git(outcome_rows, scope.get('git', set()), args.git_window_days, started,
                                           deadline, previous_state.get('git_cursor'))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        collected['git'] = result('error', short(error), _cursor=previous_state.get('git_cursor'))
    git_cursor = collected['git'].pop('_cursor', None)
    incremental_info = collected.get('t3', {}).pop('incremental', None)
    pending_state['destination_cursors'] = destination_cursors
    pending_state['git_cursor'] = git_cursor
    closes, _ = split_rows(outcome_rows)
    evidenced = [c for c in closes if c['decision_id'] in scope.get('git', set())]
    response = {'recorded_commit_verification': commit_verification_summary(evidenced)}
    if incremental_info:
        response['incremental'] = incremental_info

    run_id = str(uuid.uuid4())
    pending = {'run_id': run_id, 'observations': str(Path(args.observations).resolve()), 'response': response,
               'state': pending_state, 'ledger_before': ledger_before,
               'refresh_ledger': t3_state_updated or not previous_state.get('rowid') or ledger_matches_on_entry}
    # Keep the intent until the checkpoint is durable, including a failed fsync after its rename.
    save_state(pending_path, pending)
    run = store.append_run(args.observations, run_id, started.isoformat(), datetime.now(timezone.utc).isoformat(), collected)
    save_run_checkpoint(state_path, args.observations, pending, deadline)
    pending_path.unlink()
    return run | response
