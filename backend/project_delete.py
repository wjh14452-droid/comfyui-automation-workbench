"""Permanently remove one explicitly confirmed project's data and owned media."""
import hashlib
import json
import re
import shutil
import time
import uuid

from .store import FlowError

PURGE_BATCH_BYTES = 12 * 1024 * 1024

def _paths(value):
    if isinstance(value,dict):
        for k,v in value.items():
            if k in ('relative_path','thumbnail_relative_path','original_relative_path') and isinstance(v,str) and v.startswith('media/'):
                yield v
            else:
                yield from _paths(v)
    elif isinstance(value,list):
        for v in value:yield from _paths(v)

def _job_path_snapshot(db, pid, previous=None, *, other=False):
    """Reuse the paths of unchanged job documents when verifying a read snapshot."""
    operator = '!=' if other else '='
    rows = db.execute(
        'SELECT j.id,p.revision FROM jobs j INDEXED BY jobs_status_kind_project '
        'LEFT JOIN job_search_projection p ON p.job_id=j.id '
        f"WHERE j.project_id {operator} ? AND j.kind GLOB 'media_*'", (pid,))
    previous = previous or {}
    snapshot = {}
    changed = []
    for job_id, revision in rows:
        cached = previous.get(job_id)
        if revision is not None and cached is not None and cached[0] == revision:
            snapshot[job_id] = cached
        else:
            snapshot[job_id] = (revision, ())
            changed.append(job_id)
    for start in range(0, len(changed), 256):
        ids = changed[start:start+256]
        params = ','.join('?' for _ in ids)
        # This suffix covers all three path keys. _paths ignores other fields.
        for job_id, document in db.execute(
            f'SELECT id,document FROM jobs WHERE id IN ({params}) AND '
            '''instr(document,'relative_path"')>0''', ids):
            snapshot[job_id] = (snapshot[job_id][0], tuple(_paths(json.loads(document))))
    return snapshot


def _snapshot_paths(snapshot):
    for _, paths in snapshot.values():
        yield from paths


def _project_jobs(db, pid):
    jobs = db.execute('SELECT id,status FROM jobs INDEXED BY jobs_status_kind_project WHERE project_id=?', (pid,)).fetchall()
    if any(job['status'] == 'RUNNING' for job in jobs):
        raise FlowError('PROJECT_BUSY',
                        '项目有正在执行的任务，请等当前任务结束后删除；尚未执行的排队任务会随项目一起取消。', 409)
    return jobs


def _media_targets(root, media_root, pid, project_media, jobs, own_snapshot):
    targets = set()
    own = set(_paths(project_media))
    own.update(_snapshot_paths(own_snapshot))
    for relative in own:
        path = (root / relative).resolve()
        if path != root / relative or path == media_root or not path.is_relative_to(media_root):
            raise FlowError('PROJECT_MEDIA_PATH_INVALID', '项目文件路径无效，无法删除。', 409)
        if path.is_file():
            targets.add(path)
    folders = set()
    for job in jobs:
        jid = job['id']
        if not re.fullmatch(r'JOB_[0-9a-f]{32}', jid):
            continue
        folder = (media_root / jid).resolve()
        if folder != media_root / jid:
            raise FlowError('PROJECT_MEDIA_PATH_INVALID', '项目任务文件路径无效。', 409)
        if folder.is_dir():
            folders.add(folder)
    if re.fullmatch(r'PRJ_[0-9a-f]{32}', pid):
        audio_root = (media_root / 'audio').resolve()
        audio_dir = (audio_root / pid).resolve()
        if audio_root != media_root / 'audio' or audio_dir != audio_root / pid:
            raise FlowError('PROJECT_MEDIA_PATH_INVALID', '项目音频路径无效。', 409)
        if audio_dir.is_dir():
            folders.add(audio_dir)
    return targets, folders


def delete_project(engine, pid, body):
    """Commit permanent deletion and cancel queued work without scanning history."""
    if body.get('confirmation') != '我同意':
        raise FlowError('PROJECT_DELETE_CONFIRMATION_REQUIRED', '请输入“我同意”后删除项目。', 422)
    store = engine.store
    _staging_dir(store, pid)
    # The writer transaction is also the worker's claim boundary.
    with store.project_write(pid):
        db = store.connection
        old = db.execute('SELECT 1 FROM project_deletions WHERE project_id=?', (pid,)).fetchone()
        if old:
            return {'deleted': True, 'cleanup_pending': True, 'cancelled_queued_jobs': 0}
        project = store.project(pid)
        store.expected(project, body)
        if db.execute("SELECT 1 FROM jobs WHERE status='RUNNING' AND project_id=? LIMIT 1", (pid,)).fetchone():
            raise FlowError('PROJECT_BUSY', '本项目有正在执行的任务，请等当前任务结束后删除。', 409)
        # Older Agent installations may have either table, or neither.
        legacy = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('runs', 'project_text_routes')")}
        if 'runs' in legacy and db.execute(
                "SELECT 1 FROM runs WHERE project_id=? AND state='running' LIMIT 1", (pid,)).fetchone():
            raise FlowError('PROJECT_BUSY', '本项目的 Agent 有正在执行的任务，请等当前任务结束后删除。', 409)
        at = time.time()
        cancelled = db.execute("UPDATE jobs SET status='CANCELLED' WHERE project_id=? AND status='QUEUED'", (pid,)).rowcount
        if 'project_text_routes' in legacy:
            db.execute('DELETE FROM project_text_routes WHERE project_id=?', (pid,))
        db.execute('INSERT INTO project_deletions(project_id,requested_at) VALUES(?,?)', (pid, at))
        project.update(deleted_at=at, permanent_delete_requested=True)
        project['version'] += 1
        state = store.state
        wb = state['workbench']
        wb['auto_flows'] = {key: flow for key, flow in wb.get('auto_flows', {}).items()
                            if flow.get('project_id') != pid}
        state.get('controls', {}).pop(pid, None)
        if state.get('active_project_id') == pid:
            row = db.execute("""SELECT p.id FROM projects p JOIN project_cards c ON c.project_id=p.id
                WHERE p.id!=? AND c.deleted_at IS NULL ORDER BY p.rowid LIMIT 1""", (pid,)).fetchone()
            state['active_project_id'] = row[0] if row else None
        store.save()
    return {'deleted': True, 'cleanup_pending': True, 'cancelled_queued_jobs': cancelled}


def _staging_dir(store, pid):
    media_root = (store.root / 'media').resolve()
    if media_root != store.root.resolve() / 'media':
        raise FlowError('PROJECT_MEDIA_PATH_INVALID', '项目文件路径无效，无法清理。', 409)
    staging = media_root / ('.delete-project-' + hashlib.sha256(pid.encode()).hexdigest()[:32])
    if staging.resolve() != staging:
        raise FlowError('PROJECT_MEDIA_PATH_INVALID', '项目清理目录无效。', 409)
    return media_root, staging


def _shared_paths(db, snapshot, pid):
    media = db.execute("SELECT json_extract(value,'$.media.projects') FROM meta WHERE key='workbench'").fetchone()
    projects = json.loads(media[0]) if media and media[0] else {}
    shared = set(_snapshot_paths(snapshot))
    for other_id, other in projects.items():
        if other_id != pid:
            shared.update(_paths(other))
    return shared


def _stage_media(store, pid, owner_id=None):
    media_root, staging = _staging_dir(store, pid)
    with store.read_context():
        db = store.connection
        jobs = _project_jobs(db, pid)
        record = db.execute("SELECT json_extract(value,?) FROM meta WHERE key='workbench'",
                            (f'$.media.projects."{pid}"',)).fetchone()
        project_media = json.loads(record[0]) if record and record[0] else {}
        own = _job_path_snapshot(db, pid) if media_root.is_dir() else {}
        targets, folders = _media_targets(store.root, media_root, pid, project_media, jobs, own)
        shared_snapshot = _job_path_snapshot(db, pid, other=True) if targets or folders else {}
        shared_resolved = {relative: (store.root / relative).resolve()
                           for relative in _shared_paths(db, shared_snapshot, pid)} if targets or folders else {}
    with store._short_write() as db:
        if owner_id and not db.execute('SELECT 1 FROM worker_owner WHERE owner_id=?', (owner_id,)).fetchone():
            return
        if not db.execute("SELECT 1 FROM project_deletions WHERE project_id=? AND phase='media'", (pid,)).fetchone():
            return
        if targets or folders:
            # A different project may have bound a shared file during the scan.
            snapshot = _job_path_snapshot(db, pid, shared_snapshot, other=True)
            shared_paths = set()
            for relative in _shared_paths(db, snapshot, pid):
                path = shared_resolved.get(relative)
                shared_paths.add(path if path is not None else (store.root / relative).resolve())
            shared_parents = {parent for path in shared_paths for parent in path.parents}
            targets.difference_update(shared_paths)
            targets.update(folders - shared_paths - shared_parents)
            targets = {path for path in targets if not any(parent in targets for parent in path.parents)}
            if targets:
                staging.mkdir(parents=True, exist_ok=True)
                for path in sorted(targets, key=str):
                    if path.resolve() != path or not path.is_relative_to(media_root):
                        raise FlowError('PROJECT_MEDIA_PATH_INVALID', '项目文件路径在清理前已变化。', 409)
                    path.rename(staging / uuid.uuid4().hex)
        db.execute("UPDATE project_deletions SET phase='records',last_error=NULL,retry_at=0 WHERE project_id=?", (pid,))


def _batch_ids(rows):
    total = 0
    result = []
    for key, size in rows:
        if result and total + (size or 0) > PURGE_BATCH_BYTES:
            break
        result.append(key)
        total += size or 0
    return result


def _purge_records(store, pid, owner_id=None):
    _, staging = _staging_dir(store, pid)
    if staging.is_dir():
        shutil.rmtree(staging)
    with store._short_write() as db:
        if owner_id and not db.execute('SELECT 1 FROM worker_owner WHERE owner_id=?', (owner_id,)).fetchone():
            return
        jobs = _batch_ids(db.execute("SELECT id,octet_length(document) FROM jobs WHERE project_id=? LIMIT 48", (pid,)))
        if jobs:
            marks = ','.join('?' for _ in jobs)
            db.execute('DROP TRIGGER IF EXISTS provider_events_no_delete')
            for table in ('provider_events', 'provider_terminal', 'job_stream_progress', 'dispatches', 'usage_ledger'):
                db.execute(f'DELETE FROM {table} WHERE job_id IN ({marks})', jobs)
            db.execute("""CREATE TRIGGER provider_events_no_delete BEFORE DELETE ON provider_events
                        BEGIN SELECT RAISE(ABORT,'Immutable provider event'); END""")
            db.execute(f'DELETE FROM request_receipts WHERE job_id IN ({marks})', jobs)
            db.execute(f'DELETE FROM jobs WHERE id IN ({marks})', jobs)
            return
        versions = _batch_ids(db.execute("""SELECT version,octet_length(snapshot) FROM revisions
                            WHERE project_id=? ORDER BY version LIMIT 16""", (pid,)))
        if versions:
            marks = ','.join('?' for _ in versions)
            db.execute('DROP TRIGGER IF EXISTS revisions_no_delete')
            db.execute(f'DELETE FROM revisions WHERE project_id=? AND version IN ({marks})', (pid, *versions))
            db.execute("""CREATE TRIGGER revisions_no_delete BEFORE DELETE ON revisions
                        BEGIN SELECT RAISE(ABORT,'Immutable project revision'); END""")
            return
        workbench = db.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
        wb = json.loads(workbench[0]) if workbench else {}
        media = wb.get('media', {})
        media.get('projects', {}).pop(pid, None)
        if 'requests' in media:
            media['requests'] = {key: value for key, value in media['requests'].items() if not key.startswith(pid+':')}
        db.execute('DELETE FROM request_receipts WHERE project_id=?', (pid,))
        db.execute('DELETE FROM projects WHERE id=?', (pid,))
        db.execute('DELETE FROM meta WHERE key=?', ('local_export_settings:'+pid,))
        db.execute('DELETE FROM project_deletions WHERE project_id=?', (pid,))
        db.execute("UPDATE meta SET value=? WHERE key='workbench'", (json.dumps(wb, ensure_ascii=False),))


def cleanup_step(store, owner_id=None):
    """Run one durable cleanup step. Restarting the worker leaves it resumable."""
    with store.read_context():
        row = store.connection.execute("""SELECT project_id,phase FROM project_deletions
            WHERE retry_at<=? ORDER BY requested_at LIMIT 1""", (time.time(),)).fetchone()
    if row is None:
        return False
    pid, phase = row
    try:
        if phase == 'media':
            _stage_media(store, pid, owner_id)
        else:
            _purge_records(store, pid, owner_id)
    except Exception as exc:
        with store._short_write() as db:
            db.execute('UPDATE project_deletions SET retry_at=?,last_error=? WHERE project_id=?',
                       (time.time()+30, getattr(exc, 'code', type(exc).__name__), pid))
        raise
    return True
