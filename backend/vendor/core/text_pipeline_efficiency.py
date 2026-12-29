"""Bounded execution helpers. No provider, retry, fee or acceptance decisions."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextvars import ContextVar, copy_context
from contextlib import contextmanager
from pathlib import Path
import threading
import uuid

KEY = 'text_execution_policy'
POLICY = 'BOUNDED_SCAN_COMPACT_DIRECTORY_V1'
_scope = ContextVar('bounded_asset_scan_scope', default=None)
_scan_registry = {}
_scan_registry_lock = threading.RLock()


def frozen(value):
    if KEY not in value:
        return False
    if value[KEY] != POLICY:
        raise ValueError('Unsupported frozen text execution policy')
    return True


def check_job(job):
    import json
    payload, versions = job.get('payload', {}), job.get('versions', {})
    if isinstance(payload, str):
        payload = json.loads(payload)
    if isinstance(versions, str):
        versions = json.loads(versions)
    if KEY not in payload and KEY not in versions:
        return False
    if not frozen(payload) or not frozen(versions):
        raise ValueError('Text execution policy differs from frozen task versions')
    return True


def _database(jobs):
    return str(Path(jobs.path).resolve())


def reset_request():
    value = _scope.get()
    if value is not None:
        value['ordinal'] = value['attempt_number'] = None


def remember_request(jobs, job, number, ordinal):
    value = _scope.get()
    if (value is not None and value['database'] == _database(jobs)
            and value['job_id'] == job['job_id'] and value['attempt'] == job['attempt']):
        value['ordinal'], value['attempt_number'] = ordinal, number


def request_ordinal(jobs, job_id):
    value = _scope.get()
    if value is not None and value['database'] == _database(jobs) and value['job_id'] == job_id:
        return value['ordinal']
    return None


def compact_directory(payload):
    """Lossless column encoding: all IDs, names and existing metadata survive."""
    index = payload.get('project_asset_index')
    if not isinstance(index, list) or any(not isinstance(row, dict) for row in index):
        return payload
    columns = list(dict.fromkeys(key for row in index for key in row))
    # Dict membership preserves missing-vs-null without guessing default values.
    directory = {'columns': columns, 'rows': [
        [[i, row[key]] for i, key in enumerate(columns) if key in row] for row in index]}
    import json
    size = lambda value: len(json.dumps(value, ensure_ascii=False, separators=(',', ':')))
    if size(directory) >= size(index):
        return payload
    result = dict(payload)
    del result['project_asset_index']
    result['project_asset_directory'] = directory
    return result


DIRECTORY_RULE = ('\nproject_asset_directory, when supplied, is a LOSSLESS encoding of the '
                  'project_asset_index: each row contains [column_index,value] pairs; '
                  'columns lists the field names. Read every row as the same asset record. '
                  'All original selectable IDs remain available; detailed asset records, '
                  'source text, dialogue, timing and previous end state are unchanged.\n')


def scan_progress(db, job):
    """Read existing stage receipts, including in-flight work after a sibling saves."""
    if not check_job(job) or job.get('job_type') != 'ASSET_DEFINITION_PLAN':
        return None
    rows = db.execute("SELECT status FROM pipeline_stage_runs WHERE job_id=? AND stage='ASSET_V10_LOCATION_SCAN'",
                      (job['job_id'],)).fetchall()
    active = sum(row['status'] in ('RUNNING', 'RESPONDED') for row in rows)
    saved = sum(row['status'] == 'PASSED' for row in rows)
    if active and job.get('status') == 'RUNNING':
        return {'phase': 'ASSET_SCAN_ACTIVE', 'label': f'场景扫描：{active} 批处理中，{saved} 批已保存',
                'active_stage_count': active, 'saved_stage_count': saved}
    return None
