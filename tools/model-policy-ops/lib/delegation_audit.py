"""Read-only T3 projection audit. Requested configuration never proves served output."""
import json
import re
import sqlite3
import time
from pathlib import Path
from datetime import datetime, timezone

from outcomes import chain_heads, commit_verification_summary, recorded_commit_states, split_rows
import observations as observation_store

PREFIX = 'orchestration_v2_projection_'
# T3 ids are a kind prefix (run:, run-attempt:, turn-item:, provider-turn:, thread:, mcp:, import:) over percent-encoded segments, or a bare
# uuid. Every live id (about 170,000) uses only these characters and is at most 700 long; free text has spaces, '=' or quotes.
T3_ID = re.compile(r'[A-Za-z0-9%:._-]{1,1024}')


def safe_id(value):
    """The id when it fits the T3 id grammar, else None. Source text outside the grammar is never retained."""
    return value if isinstance(value, str) and T3_ID.fullmatch(value) else None


def safe_ordinal(value):
    return value if type(value) is int and value >= 0 else None


def stamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('timezone required')
        return parsed.astimezone(timezone.utc)
    except (ValueError, AttributeError, TypeError) as error:
        raise ValueError('audit timestamps must be ISO-8601 with timezone') from error


def observed_stamp(value):
    if value is not None:
        try:
            return stamp(value)
        except (ValueError, OverflowError):
            pass
    return None


def normalize_since(since):
    return stamp(since).isoformat() if since else None


USAGE_LABEL = 'T3-reported child turn usage; per decision attempt, main agent only; not quota, not dollars, not procedure cost'
USAGE_COLUMNS = {
    'attempts': {'attempt_id', 'run_id', 'attempt_ordinal', 'provider_turn_id'},
    'turns': {'provider_turn_id', 'run_attempt_id', 'ordinal', 'status', 'payload_json'},
}
# Enums for the T3 fields that are copied out. Values are the ones present in a live T3 database (runs, attempts, provider turns);
# any other value becomes 'other' with a dropped flag, so source text never rides through a status or scope field.
T3_STATUSES = ('pending', 'queued', 'running', 'completed', 'failed', 'cancelled', 'interrupted')
USAGE_SCOPES = ('main_agent',)
USAGE_FIELDS = (('input_tokens', 'inputTokens'), ('cached_input_tokens', 'cachedInputTokens'),
                ('cache_creation_tokens', 'cacheCreationTokens'), ('output_tokens', 'outputTokens'),
                ('reasoning_tokens', 'reasoningTokens'))
USAGE_READ_SLICE_SECONDS = 0.2


class UsageReadSliceExceeded(Exception):
    """One usage page exceeded its bounded SQLite read slice."""


def usage_page(db, sql, params, deadline, short_read=True):
    page_deadline = deadline
    if short_read:
        page_deadline = time.monotonic() + USAGE_READ_SLICE_SECONDS
        if deadline is not None:
            page_deadline = min(page_deadline, deadline)
        db.set_progress_handler(lambda: int(time.monotonic() >= page_deadline), 1000)
    try:
        return db.execute(sql, params).fetchall()
    except sqlite3.OperationalError as error:
        if short_read and 'interrupt' in str(error).lower() and (deadline is None or time.monotonic() < deadline):
            raise UsageReadSliceExceeded from error
        raise
    finally:
        if not short_read:
            if deadline is None:
                db.set_progress_handler(None, 0)
            else:
                db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        elif deadline is None:
            db.set_progress_handler(None, 0)
        else:
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)


def paged_turn_rows(db, select_turn, where, params, close_batches, deadline, ordinal_not_null):
    """Yield indexed turn pages with a stable key, including rows whose ordinal is null."""
    after = None
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted
        sql = select_turn + ' ' + where
        page_params = params
        if after is not None:
            ordinal, rowid = after
            if ordinal_not_null:
                sql += ' AND (ordinal,rowid)>(?,?)'
                page_params += (ordinal, rowid)
            else:
                sql += (' AND ((ordinal IS NULL AND ? IS NULL AND rowid>?) OR '
                        '(? IS NULL AND ordinal IS NOT NULL) OR ordinal>? OR '
                        '(ordinal=? AND rowid>?))')
                page_params += (ordinal, rowid, ordinal, ordinal, ordinal, rowid)
        page = usage_page(db, sql + ' ORDER BY ordinal,rowid LIMIT 500', page_params, deadline, close_batches)
        if close_batches:
            db.commit()
        if not page:
            return
        yield page
        if len(page) < 500:
            return
        next_after = (page[-1][2], page[-1][-1])
        if next_after == after:
            raise sqlite3.OperationalError('provider_turn_page_cursor_did_not_advance')
        after = next_after


def usage_unknown(state, reason=None):
    return {'label': USAGE_LABEL, 'state': state, 'reason': reason, 'attempts': [], 'sums': 'never computed; scopes can overlap'}


def bounded(value, allowed):
    """(value, dropped). None stays None; a value outside the enum becomes 'other' and is flagged."""
    if value is None:
        return None, False
    return (value, False) if isinstance(value, str) and value in allowed else ('other', True)


def count(value):
    return value if type(value) is int and value >= 0 else None


class BudgetExhausted(Exception):
    """The observe deadline expired while reading a bounded SQLite page."""

    def __init__(self, observations=None):
        super().__init__('time_budget_exhausted')
        self.observations = observations or []


def _read_child_usage(db, child_run_id, close_batches=False, deadline=None):
    """Per-attempt, per-turn whitelisted metadata for one child run. Never sums, never guesses."""
    attempt_table, turn_table = PREFIX + 'run_attempts', PREFIX + 'provider_turns'
    attempt_columns = {row[1] for row in db.execute(f'PRAGMA table_info({attempt_table})')}
    turn_columns = {row[1] for row in db.execute(f'PRAGMA table_info({turn_table})')}
    for name, table, columns in (('attempts', attempt_table, attempt_columns), ('turns', turn_table, turn_columns)):
        if not columns:
            return usage_unknown('unknown_table_absent', table)
        if not USAGE_COLUMNS[name] <= columns:
            return usage_unknown('unavailable', 'schema_mismatch')
    fields = ','.join(f"json_extract(payload_json,'$.turnTokenUsage.{key}')" for _, key in USAGE_FIELDS)
    select_turn = f"""SELECT provider_turn_id,run_attempt_id,ordinal,status,
      json_extract(payload_json,'$.turnTokenUsage.usageStatus'),json_extract(payload_json,'$.turnTokenUsage.usageScope'),
      json_extract(payload_json,'$.turnTokenUsage.hasSubagents'),{fields},rowid
      FROM {PREFIX}provider_turns"""
    thread_column = next((name for name in ('thread_id', 'provider_thread_id')
                          if name in attempt_columns and name in turn_columns
                          and has_index_prefix(db, turn_table, name)), None)
    ordinal_not_null = any(row[1] == 'ordinal' and row[3] for row in db.execute(f'PRAGMA table_info({turn_table})'))
    if close_batches and not has_index_prefix(db, attempt_table, 'run_id'):
        return usage_unknown('unavailable', 'no_indexed_attempt_lookup')
    indexed_attempt_turn = has_index_prefix(db, turn_table, 'run_attempt_id')
    indexed_thread_turn = thread_column is not None
    if not indexed_thread_turn:
        if close_batches and not indexed_attempt_turn:
            return usage_unknown('unavailable', 'no_indexed_turn_lookup')
    if deadline is not None:
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
    attempt_thread = thread_column if indexed_thread_turn else 'NULL'
    attempt_rows, after_attempt = [], None
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted
        sql = f"SELECT attempt_id,attempt_ordinal,{attempt_thread},provider_turn_id FROM {attempt_table} WHERE run_id=? AND attempt_ordinal IS NOT NULL"
        params = [child_run_id]
        if after_attempt is not None:
            sql += ' AND (attempt_ordinal,attempt_id)>(?,?)'
            params.extend(after_attempt)
        page = db.execute(sql + ' ORDER BY attempt_ordinal,attempt_id LIMIT 500', params).fetchall()
        if close_batches:
            db.commit()
        attempt_rows.extend(page)
        if len(page) < 500:
            break
        after_attempt = (page[-1][1], page[-1][0])
    after_attempt_id = ''
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted
        page = db.execute(f"SELECT attempt_id,attempt_ordinal,{attempt_thread},provider_turn_id FROM {attempt_table} "
                          "WHERE run_id=? AND attempt_ordinal IS NULL AND attempt_id>? ORDER BY attempt_id LIMIT 500",
                          (child_run_id, after_attempt_id)).fetchall()
        if close_batches:
            db.commit()
        attempt_rows.extend(page)
        if len(page) < 500:
            break
        after_attempt_id = page[-1][0]
    attempt_rows.sort(key=lambda row: (row[1] is not None, row[1] if row[1] is not None else 0, row[0] or ''))
    attempts, rows_by_attempt = {}, {}
    for row in attempt_rows:
        attempt_id, ordinal, thread_id, provider_turn_id = row
        attempts[attempt_id] = {'attempt_id': safe_id(attempt_id), 'attempt_ordinal': safe_ordinal(ordinal), 'turns': []}
        rows_by_attempt[attempt_id] = {}

    if close_batches and not indexed_attempt_turn and any(not row[2] for row in attempt_rows):
        return usage_unknown('unavailable', 'attempt_thread_unavailable')

    # Preserve both sides of the old OR join, but use indexes for each branch.
    if indexed_attempt_turn:
        for attempt_id, _, _, _ in attempt_rows:
            for page in paged_turn_rows(db, select_turn, 'WHERE run_attempt_id=?', (attempt_id,), close_batches, deadline, ordinal_not_null):
                for turn in page:
                    rows_by_attempt[attempt_id][turn[0]] = turn
    if indexed_thread_turn:
        thread_attempts = {}
        for attempt_id, _, thread_id, _ in attempt_rows:
            if thread_id:
                thread_attempts.setdefault(thread_id, []).append(attempt_id)
        for thread_id, attempt_ids in thread_attempts.items():
            for start in range(0, len(attempt_ids), 400):
                page_attempts = attempt_ids[start:start + 400]
                placeholders = ','.join('?' for _ in page_attempts)
                for page in paged_turn_rows(db, select_turn,
                                            f'WHERE {thread_column}=? AND run_attempt_id IN ({placeholders})',
                                            (thread_id, *page_attempts), close_batches, deadline, ordinal_not_null):
                    for turn in page:
                        rows_by_attempt[turn[1]][turn[0]] = turn
    if not indexed_attempt_turn and not close_batches:
        for attempt_id, _, thread_id, _ in attempt_rows:
            if indexed_thread_turn and thread_id:
                continue
            for page in paged_turn_rows(db, select_turn, 'WHERE run_attempt_id=?', (attempt_id,), close_batches, deadline, ordinal_not_null):
                for turn in page:
                    rows_by_attempt[attempt_id][turn[0]] = turn
    for attempt_id, _, _, provider_turn_id in attempt_rows:
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted
        if provider_turn_id:
            turn = next((item for item in rows_by_attempt[attempt_id].values() if item[0] == provider_turn_id), None)
            if turn is None:
                if close_batches and not has_index_prefix(db, turn_table, 'provider_turn_id'):
                    return usage_unknown('unavailable', 'no_indexed_provider_turn_lookup')
                turn = db.execute(select_turn + ' WHERE provider_turn_id=?', (provider_turn_id,)).fetchone()
                if close_batches:
                    db.commit()
            if turn and turn[0] is not None:
                rows_by_attempt[attempt_id][turn[0]] = turn

    seen = {}
    for attempt_id, attempt in attempts.items():
        if deadline is not None and time.monotonic() >= deadline:
            raise BudgetExhausted
        for row in sorted(rows_by_attempt[attempt_id].values(),
                          key=lambda r: (r[2] is not None, r[2] if isinstance(r[2], int) else -1, r[0] or '')):
            if row[0] is None or row[0] in seen.setdefault(attempt_id, set()):
                continue
            seen[attempt_id].add(row[0])
            status = row[4]
            scope, scope_dropped = bounded(row[5], USAGE_SCOPES)
            turn_status, turn_status_dropped = bounded(row[3], T3_STATUSES)
            subagents = {0: False, 1: True}.get(row[6])  # SQLite JSON booleans arrive as 0/1
            reported = {name: count(row[7 + i]) for i, (name, _) in enumerate(USAGE_FIELDS)}
            keep = status in ('complete', 'partial')
            attempt['turns'].append({
                'provider_turn_id': safe_id(row[0]), 'ordinal': safe_ordinal(row[2]), 'turn_status': turn_status, 'turn_status_dropped': turn_status_dropped,
                'usage_status': status if status in ('complete', 'partial', 'unavailable') else 'unknown',
                'usage_scope': scope, 'usage_scope_dropped': scope_dropped,
                'has_subagents': subagents,
                # hasSubagents false is the only evidence that no nested usage exists.
                'nested_usage': 'none_reported' if subagents is False else 'unknown',
                **(reported if keep else {name: None for name in reported})})
    listed = list(attempts.values())
    turns = [t for a in listed for t in a['turns']]
    if not listed:
        return usage_unknown('no_attempt_rows')
    if not turns:
        state = 'no_turn_rows'
    elif all(t['usage_status'] == 'complete' for t in turns):
        state = 'complete'
    elif any(t['usage_status'] in ('complete', 'partial') for t in turns):
        state = 'partial'
    else:
        state = 'unavailable'
    return {'label': USAGE_LABEL, 'state': state, 'reason': None, 'attempts': listed,
            'multiple_attempts': len(listed) > 1, 'multiple_turns': len(turns) > 1,
            'sums': 'never computed; scopes can overlap'}


def read_child_usage(db, child_run_id, close_batches=False, deadline=None):
    try:
        return _read_child_usage(db, child_run_id, close_batches, deadline)
    except UsageReadSliceExceeded:
        if close_batches:
            db.rollback()
        return usage_unknown('unavailable', 'read_slice_exceeded')


def has_index_prefix(db, table, column):
    """Whether a table index starts with the requested column or column sequence."""
    prefix = (column,) if isinstance(column, str) else tuple(column)
    for index in db.execute(f'PRAGMA index_list({table})'):
        names = [row[2] for row in db.execute(f'PRAGMA index_info({index[1]})')]
        if names[:len(prefix)] == list(prefix):
            return True
    return False


def read_db(path, since=None, thread=None):
    try:
        db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        filters = ["i.type='dynamic_tool'", "json_extract(i.payload_json,'$.toolName') like '%delegate_task'"]
        params = []
        if since:
            filters.append("julianday(json_extract(i.payload_json,'$.startedAt'))>=julianday(?)")
            params.append(since)
        if thread:
            filters.append('i.thread_id=?')
            params.append(thread)
        # Project only delegation metadata. Task/prompt/title text never leaves SQLite.
        sql = f"""SELECT i.turn_item_id call_id,i.thread_id,json_extract(i.payload_json,'$.startedAt') timestamp,i.status,
          json_extract(i.payload_json,'$.input.clientRequestId') decision_id,
          json_quote(json_extract(i.payload_json,'$.input.target')) target,
          coalesce(json_extract(i.payload_json,'$.output.childRunId'),
                   json_extract(i.payload_json,'$.output.structuredContent.childRunId')) child_run_id,
          p.provider_instance_id parent_provider,
          json_extract(p.payload_json,'$.modelSelection.model') parent_model,
          c.status child_status,c.provider_instance_id child_provider,
          json_extract(c.payload_json,'$.modelSelection.model') child_requested_model,
          json_quote(json_extract(c.payload_json,'$.modelSelection.options')) child_requested_options
          FROM {PREFIX}turn_items i LEFT JOIN {PREFIX}runs p ON p.run_id=i.run_id
          LEFT JOIN {PREFIX}runs c ON c.run_id=coalesce(
            json_extract(i.payload_json,'$.output.childRunId'),
            json_extract(i.payload_json,'$.output.structuredContent.childRunId'))
          WHERE {' AND '.join(filters)} ORDER BY julianday(json_extract(i.payload_json,'$.startedAt')),i.turn_item_id"""
        rows = [dict(row) for row in db.execute(sql, params)]
        for row in rows:
            for key in ('target', 'child_requested_options'):
                row[key] = json.loads(row[key]) if row[key] else None
        for row in rows:
            try:
                row['observed_child_usage'] = read_child_usage(db, row['child_run_id']) if row['child_run_id'] else usage_unknown('no_child_run')
            except sqlite3.Error:
                row['observed_child_usage'] = usage_unknown('unavailable', 'read_error')
        out_of_scope = {}
        for kind, table, conditions, time_column in (
            ('provider_native', PREFIX + 'subagents', ["origin='provider_native'"], 'started_at'),
            ('top_level_threads', PREFIX + 'turn_items', ["type='dynamic_tool'", "(json_extract(payload_json,'$.toolName')='t3_thread_launch' OR json_extract(payload_json,'$.toolName') GLOB '*__t3_thread_launch' OR json_extract(payload_json,'$.toolName') GLOB '*.t3_thread_launch')"], "json_extract(payload_json,'$.startedAt')"),
        ):
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                out_of_scope[kind] = {'count': None, 'state': 'unknown_table_absent'}
                continue
            count_params = []
            if since:
                conditions.append(f'julianday({time_column})>=julianday(?)')
                count_params.append(since)
            if thread:
                conditions.append('thread_id=?')
                count_params.append(thread)
            count = db.execute(f"SELECT count(*) FROM {table} WHERE {' AND '.join(conditions)}", count_params).fetchone()[0]
            out_of_scope[kind] = {'count': count, 'state': 'observed_t3_projection_records'}
        db.commit()
        return rows, out_of_scope
    except (sqlite3.Error, ValueError) as error:
        raise ValueError(f'T3 database schema/read mismatch: {error}') from error
    finally:
        if 'db' in locals():
            db.close()


def export_id(value, field):
    if value is not None and safe_id(value) is None:
        raise ValueError(f'audit export {field} must be an ID string or null')
    return value


def read_export(path):
    value = json.loads(Path(path).read_text())
    if not isinstance(value, dict) or value.get('schema_version') != 1 or not isinstance(value.get('delegations'), list):
        raise ValueError('audit export requires schema_version=1 and delegations array; see README')
    rows = []
    for row in value['delegations']:
        if not isinstance(row, dict) or not all(k in row for k in ('call_id', 'thread_id', 'input', 'output')):
            raise ValueError('audit export delegation needs call_id/thread_id/input/output')
        source_input = row['input']
        output = row['output']
        if not isinstance(source_input, dict):
            raise ValueError('audit export input must be an object')
        output = output if isinstance(output, dict) else {}
        nested = output.get('structuredContent') or {}
        if not isinstance(nested, dict):
            nested = {}
        decision_id = export_id(source_input.get('clientRequestId'), 'clientRequestId')
        child_id = export_id(output.get('childRunId'), 'childRunId')
        nested_child_id = export_id(nested.get('childRunId'), 'childRunId')
        timestamp = row.get('timestamp')
        rows.append({'call_id': row['call_id'], 'thread_id': row['thread_id'],
                     'timestamp': timestamp if observed_stamp(timestamp) is not None else None,
                     'decision_id': decision_id, 'target': source_input.get('target'),
                     'child_run_id': child_id or nested_child_id,
                     'status': row.get('status'), 'parent_provider': row.get('parent_provider'),
                     'parent_model': row.get('parent_model'), 'child_status': row.get('child_status'),
                     'child_provider': row.get('child_provider'), 'child_requested_model': row.get('child_requested_model'),
                     'child_requested_options': row.get('child_requested_options')})
    return rows


def normalize_options(options):
    if isinstance(options, dict):
        return options
    if isinstance(options, list) and options:
        result = {}
        for option in options:
            if not isinstance(option, dict) or not isinstance(option.get('id'), str) or not option['id'] or 'value' not in option or option['id'] in result:
                return None
            result[option['id']] = option['value']
        return result
    return None


def normalize_target(target):
    if not isinstance(target, dict):
        return None
    options = normalize_options(target.get('options'))
    return target | {'options': options} if options is not None else None


def targets_match(left, right):
    normalized_left = normalize_target(left)
    normalized_right = normalize_target(right)
    return normalized_left is not None and normalized_right is not None and normalized_left == normalized_right


def options_state(target):
    return 'valid' if isinstance(target, dict) and normalize_options(target.get('options')) is not None else 'malformed'


def effort(target):
    if not isinstance(target, dict):
        return None
    options = normalize_options(target.get('options'))
    if options is None:
        return None
    values = [options[k] for k in ('reasoningEffort', 'effort', 'thinking') if k in options]
    if target.get('reasoningEffort') is not None:
        values.append(target['reasoningEffort'])
    return values[0] if len(values) == 1 else None


QUOTA_LABEL = 'unattributed_account_state: launch-time window snapshot from the receipt; not a per-task delta'


def close_view(close, parent_thread):
    keys = ('close_id', 'outcome', 'judged_by', 'check', 'repairs', 'owner_input', 'recorded_at', 'evidence_summary', 'supersedes',
            'closer_thread')
    closer = close['closer_thread']
    # A flag for review, not a statement about who may close. None means no closer was recorded.
    return {k: close[k] for k in keys} | {'commit_verification': recorded_commit_states(close)} | {'closer_thread_differs_from_parent': None if closer is None else closer != parent_thread}


def outcome_fields(receipt, closes, heads, followups, row):
    """Additive per-call keys: close chain, followups, usage, quota. Absent facts stay unknown."""
    usage = row.get('observed_child_usage') or usage_unknown('unknown_not_in_export')
    fields = {'observed_child_usage': usage,
              'parent_overhead_usage': {'state': 'unknown', 'reason': 'parent runs contain other work; not attributable'}}
    if not receipt:
        return fields | {'decision_outcome': {'state': 'no_receipt'}, 'followups': {'state': 'no_receipt', 'items': []},
                         'launch_facts': None, 'quota': {'state': 'no_receipt'}}
    decision_id = receipt['decision_id']
    current = heads.get(decision_id, [])
    chain = [c['close_id'] for c in closes if c['decision_id'] == decision_id]
    state = 'unclosed' if not chain else 'closed' if len(current) == 1 else 'broken_chain'
    items = [{'followup_id': f['followup_id'], 'close_id': f['close_id'], 'finding': f['finding'], 'checked_scope': f['checked_scope'],
              'observed_at': f['observed_at'], 'lag_seconds_since_close': f['lag_seconds_since_close'],
              'evidence_states': [e['verified_state'] for e in f['evidence']], 'commit_verification': recorded_commit_states(f)}
             for f in followups if f['decision_id'] == decision_id]
    return fields | {
        'decision_outcome': {'state': state, 'current': close_view(current[0], receipt['parent']['thread_id']) if state == 'closed' else None, 'chain': chain},
        'followups': {'state': 'observed' if items else 'not_checked', 'items': items},
        'launch_facts': receipt.get('launch_facts'),
        'quota': {'state': QUOTA_LABEL, 'launch_snapshot': receipt.get('quota')}}


def tally(values):
    result = {}
    for value in values:
        result[value] = result.get(value, 0) + 1
    return dict(sorted(result.items(), key=lambda kv: str(kv[0])))


def outcome_summary(reports, by_id, matched_ids, closes, heads, followups):
    """Descriptive counts over distinct decisions. Repeated calls never inflate a distribution."""
    first = {}
    for r in reports:
        if r['matched_receipt']:
            first.setdefault(r['decision_id'], r)
    decisions = sorted(matched_ids)
    state = {d: first[d]['decision_outcome'] for d in decisions}
    closed = [d for d in decisions if state[d]['state'] == 'closed']
    current = {d: state[d]['current'] for d in closed}
    followed = {f['decision_id'] for f in followups}
    calls = len(reports)
    calls_closed = sum(1 for r in reports if r['matched_receipt'] and r['decision_outcome']['state'] == 'closed')

    def distribution(ids):
        return {'closed': tally(current[d]['outcome'] for d in ids if d in current),
                'unclosed_or_unreadable': sum(d not in current for d in ids)}

    def strata(label):
        groups = {}
        for d in decisions:
            groups.setdefault(label(d), []).append(d)
        return {key: {'decisions': len(ids)} | distribution(ids) for key, ids in sorted(groups.items(), key=lambda kv: str(kv[0]))}

    def fact(name):
        return lambda d: (by_id[d].get('launch_facts') or {}).get(name, 'unknown')

    child_runs = {}
    for r in reports:
        if r.get('child_run_id'):
            child_runs.setdefault(r['child_run_id'], r['observed_child_usage']['state'])
    unreadable = [d for d in decisions if state[d]['state'] == 'broken_chain']
    return {
        'unit': 'one delegated decision and its attempts; not whole-procedure or top-level task performance',
        'descriptive_only': True, 'causal_claims': 'none',
        'confounding': 'Comparisons across arms are confounded by task assignment unless the receipt records randomized assignment.',
        'closes_are_claims': 'outcome, judged_by and check are caller claims; evidence verification covers existence or file hash only',
        'denominators': {'call_attempts': calls, 'distinct_decisions': len(decisions),
                         'calls_without_receipt': sum(not r['matched_receipt'] for r in reports)},
        'close_coverage': {'decisions_closed': len(closed), 'decisions': len(decisions),
                           'rate': len(closed) / len(decisions) if decisions else None,
                           'calls_on_closed_decisions': calls_closed, 'call_attempts': calls},
        'outcome_distribution': distribution(decisions),
        'judged_by': tally(current[d]['judged_by'] for d in closed),
        'check': tally(current[d]['check'] for d in closed),
        'owner_input': tally(current[d]['owner_input'] for d in closed),
        'accepted_with_hash_matched_check_log': sum(current[d]['evidence_summary']['accepted_with_hash_matched_check_log'] for d in closed),
        'commit_evidence_verification': commit_verification_summary(heads[d][0] for d in closed),
        'closer_thread': {'differs_from_parent': sum(current[d]['closer_thread_differs_from_parent'] is True for d in closed),
                          'not_recorded': sum(current[d]['closer_thread_differs_from_parent'] is None for d in closed),
                          'meaning': 'a review flag; the tool does not decide who may close a decision'},
        'superseded_closes': sum(1 for c in closes if c['decision_id'] in matched_ids and c['supersedes']),
        'broken_chains': unreadable,
        'followup_coverage': {'closed_decisions_with_followup': len([d for d in closed if d in followed]),
                              'closed_decisions': len(closed),
                              'meaning': 'absence of a followup means not checked, never no rework'},
        'strata': {'purpose': strata(fact('purpose')), 'proof_class': strata(fact('proof_class')),
                   'op': strata(lambda d: by_id[d]['request'].get('op') or 'no_op')},
        'child_usage_coverage': {'unique_child_runs': len(child_runs), 'by_state': tally(child_runs.values()),
                                 'label': USAGE_LABEL},
        'outcome_rows_for_unknown_decisions': sum(1 for c in closes if c['decision_id'] not in by_id),
    }


def destination_block(receipt):
    return (receipt.get('routing') or {}).get('destination') or {}


def destination_chosen(receipt):
    return destination_block(receipt).get('chosen') or 'model'


def destination_summary(receipts):
    """Descriptive counts over route receipts. A destination receipt has no model dispatch, so it is not an unmatched anomaly."""
    routes = {}
    eligible = offered = 0
    fallback = {'facts': {}, 'parent': {}, 'capacity': {}}
    for receipt in receipts:
        block = destination_block(receipt)
        name = destination_chosen(receipt)
        if name != 'model':
            entry = routes.setdefault(name, {'decisions': 0, 'ids': []})
            entry['decisions'] += 1
            entry['ids'].append(receipt['decision_id'])
        if not block.get('considered'):
            continue  # no destination listed this purpose when the receipt was recorded
        eligible += 1
        offered += name != 'model'
        found = block.get('fallback')
        if found:
            counts = fallback.setdefault(found['source'], {})
            for reason in found['reasons']:
                counts[reason] = counts.get(reason, 0) + 1
    return dict(sorted(routes.items())), {
        'eligible': eligible, 'offered': offered, 'fallback': {k: dict(sorted(v.items())) for k, v in fallback.items()},
        'meaning': 'descriptive; offered = destination chosen; not proof the work was submitted or used'}


CLASSES = ('offered', 'fallback', 'not_eligible', 'resolve_listed', 'resolve_not_listed', 'not_considered', 'unrecorded')


def receipt_class(receipt):
    """(exclusive class, sorted reason keys). Every receipt has exactly one class; reasons explain it and may be several."""
    block = destination_block(receipt)
    op = (receipt.get('request') or {}).get('op')
    if not (receipt.get('request') or {}).get('route'):
        skip = receipt.get('destination_skip')
        if not skip:
            return 'unrecorded', []
        if 'destinations_state' in skip:
            return 'resolve_not_listed', [f"destinations_{skip['destinations_state']}"]
        listed = any(row.get('listed_for_purpose') for row in skip.get('destinations', []))
        if listed:
            return 'resolve_listed', ['explicit_resolution']
        # Older receipts have no per-destination reason; their only possible cause was the purpose.
        return 'resolve_not_listed', sorted({row.get('not_eligible', 'purpose_not_listed') for row in skip.get('destinations', [])}
                                            or {'purpose_not_listed'})
    if block.get('considered'):
        if destination_chosen(receipt) != 'model':
            return 'offered', []
        found = block.get('fallback') or {}
        return 'fallback', sorted({f"{found.get('source', 'unknown')}:{reason}" for reason in found.get('reasons') or ['unrecorded']})
    if block.get('not_eligible'):
        return 'not_eligible', sorted({f"{row['reason']}:{row.get('purpose')}:{op}" for row in block['not_eligible']})
    if block.get('not_considered'):
        return 'not_considered', [block['not_considered']]
    return 'unrecorded', []


def spend_first_daily(receipts):
    """Per UTC day of `recorded_at`: how many receipts a destination could take, how many it got, and why the rest did not.

    `classes` is exclusive and sums to `receipts`. `reasons` counts receipts per reason within each class (a receipt with
    two reasons counts under both, once each). `unrecorded` holds only receipts written before revision 26. Descriptive;
    not proof of submission or use."""
    days = {}
    for receipt in receipts:
        try:
            day = stamp(receipt['recorded_at']).date().isoformat()
        except (KeyError, TypeError, ValueError):
            day = 'unknown'
        row = days.setdefault(day, {'receipts': 0, 'classes': dict.fromkeys(CLASSES, 0), 'reasons': {}})
        row['receipts'] += 1
        name, reasons = receipt_class(receipt)
        row['classes'][name] += 1
        for reason in reasons:
            bucket = row['reasons'].setdefault(name, {})
            bucket[reason] = bucket.get(reason, 0) + 1
    out = []
    for day, row in sorted(days.items()):
        eligible = row['classes']['offered'] + row['classes']['fallback']
        out.append({'day': day, 'receipts': row['receipts'], 'eligible': eligible, 'offered': row['classes']['offered'],
                    'offered_share_of_eligible': row['classes']['offered'] / eligible if eligible else None,
                    'classes': row['classes'],
                    'reasons': {name: dict(sorted(counts.items())) for name, counts in sorted(row['reasons'].items())}})
    return out


def audit(rows, receipts, since=None, thread=None, time_anchor='export.timestamp', out_of_scope=None, outcome_rows=(), observations=((), 'not_read', None)):
    start = stamp(since) if since else None
    scoped_rows = []
    undated = 0
    for row in rows:
        if thread and row['thread_id'] != thread:
            continue
        called_at = observed_stamp(row.get('timestamp'))
        if called_at is None:
            undated += 1
        elif start is None or called_at >= start:
            scoped_rows.append((row, called_at))
    scoped_receipts = []
    for receipt in receipts:
        if thread and receipt['parent']['thread_id'] != thread:
            continue
        recorded_at = observed_stamp(receipt.get('recorded_at'))
        if start is None or (recorded_at is not None and recorded_at >= start):
            scoped_receipts.append(receipt)
    by_id = {}
    for receipt in receipts:
        decision_id = receipt['decision_id']
        if decision_id in by_id:
            raise ValueError(f'duplicate decision_id in receipts: {decision_id}')
        by_id[decision_id] = receipt
    children_by_id = {}
    for row, _ in scoped_rows:
        if row.get('decision_id') and row.get('child_run_id'):
            children_by_id.setdefault(row['decision_id'], set()).add(row['child_run_id'])
    closes, followups = split_rows(list(outcome_rows))
    heads = chain_heads(closes)
    matched_ids = set()
    reports = []
    for row, called_at in scoped_rows:
        receipt = by_id.get(row['decision_id'])
        recorded_at = observed_stamp(receipt.get('recorded_at')) if receipt else None
        if receipt:
            matched_ids.add(receipt['decision_id'])
        target = row.get('target')
        child_target = {'providerInstanceId': row.get('child_provider'), 'model': row.get('child_requested_model'), 'options': row.get('child_requested_options')}
        reports.append(row | {'matched_receipt': bool(receipt),
            'request_match': targets_match(target, receipt['target']) if receipt else None,
            'child_request_match': targets_match(child_target, target) if row.get('child_run_id') and row.get('child_provider') else None,
            'options_state': {'call': options_state(target),
                              'receipt': options_state(receipt['target']) if receipt else None,
                              'child': options_state(child_target) if row.get('child_run_id') else None},
            'receipt_before_call': recorded_at <= called_at if recorded_at is not None else None,
            'decision_id_multiple_children': len(children_by_id.get(row['decision_id'], set())) > 1,
            'parent_match': {'thread': row['thread_id'] == receipt['parent']['thread_id'],
                             'provider': row.get('parent_provider') == receipt['parent']['provider_instance_id'],
                             'model': row.get('parent_model') == receipt['parent']['model']} if receipt else None,
            'requested_effort': effort(target), 'effort_explicit': effort(target) is not None,
            'requested_tier': 'requested_configuration', 'observed_model': None, 'observed_effort': None,
            'observed_tier': 'unknown_no_native_prefix_evidence', 'requested_vs_observed': 'unknown',
            'outcome': 'unknown', 'reason_present': bool(receipt and receipt['reason']),
            'override': bool(receipt and receipt['overrides']),
            'override_reason_present': bool(receipt and receipt['overrides'] and receipt['reason']),
            'escalation': receipt.get('escalation') if receipt else None,
            'relaunch': receipt.get('relaunch') if receipt else None,
            **outcome_fields(receipt, closes, heads, followups, row)})
    destination_routes, spend_first = destination_summary(scoped_receipts)
    total = len(reports)
    distinct_reports = {r['decision_id']: r for r in reports if r['matched_receipt']}.values()
    def rate(count):
        return {'count': count, 'denominator': total, 'rate': count / total if total else None}
    summary = outcome_summary(reports, by_id, matched_ids, closes, heads, followups)
    sources = [('route' if by_id[r['decision_id']]['request'].get('route') else 'resolve') if r['matched_receipt'] else 'no_receipt' for r in reports]
    route_coverage = {'route': sources.count('route'), 'resolve': sources.count('resolve'), 'no_receipt': sources.count('no_receipt'),
                      'denominator': total, 'rate': sources.count('route') / total if total else None,
                      'meaning': 'app-owned delegate calls by the origin of their receipt; a call with no receipt did not use route or resolve'}
    return {'schema_version': 1, 'outcomes': summary, 'scope': {'since': since, 'thread': thread, 'time_anchor': time_anchor,
                'delegation_kind': 'T3 app-owned delegate_task', 'receipt_time_anchor': 'receipt.recorded_at',
                'undated_delegations': undated},
            'coverage': rate(sum(r['matched_receipt'] for r in reports)) | {'metric': 'app_owned_receipt_coverage'},
            'effort_explicitness': rate(sum(r['effort_explicit'] for r in reports)),
            'reason_coverage': rate(sum(r['reason_present'] for r in reports)),
            'request_match': rate(sum(r['request_match'] is True for r in reports)),
            'counts': {'call_attempts': total,
                       'unique_child_runs': len({r['child_run_id'] for r in reports if r.get('child_run_id')}),
                       'distinct_receipt_decisions': len(matched_ids)},
            'repeated_decision_ids_multiple_children': [
                {'decision_id': decision_id, 'child_run_ids': sorted(children)}
                for decision_id, children in sorted(children_by_id.items()) if len(children) > 1],
            'route_coverage': route_coverage,
            'overrides': sum(r['override'] for r in distinct_reports),
            'override_reasons': sum(r['override_reason_present'] for r in distinct_reports),
            'escalations': sum(bool(r['escalation']) for r in distinct_reports),
            'relaunches': sum(bool(r['relaunch']) for r in distinct_reports),
            'out_of_scope_delegations': out_of_scope if out_of_scope is not None else {
                'provider_native': {'count': None, 'state': 'unknown_not_observed'},
                'top_level_threads': {'count': None, 'state': 'unknown_not_observed'}},
            'unmatched_delegations': [r['call_id'] for r in reports if not r['matched_receipt']],
            'unmatched_receipts': [r['decision_id'] for r in scoped_receipts
                                   if r['decision_id'] not in matched_ids and destination_chosen(r) == 'model'],
            'destination_routes': destination_routes, 'spend_first': spend_first, 'spend_first_daily': spend_first_daily(scoped_receipts),
            'observations': observation_store.section(observations[1], observations[2], observations[0], scoped_receipts, outcome_rows),
            'delegations': reports, 'limits': ['Coverage measures app-owned receipt coverage, not universal delegation compliance',
                'Out-of-scope counts measure observed T3 projection records only; no universal native capture or decision-ID join',
                'Absent projection tables and export out-of-scope counts are unknown; not zero',
                'Failed calls stay in denominator; completed is lifecycle, not success',
                'Native observed model/effort pending independent prefix inspection; no alias inference']}
