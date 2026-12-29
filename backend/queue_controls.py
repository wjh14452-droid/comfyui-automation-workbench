"""Queue controls touch one metadata row, never task request snapshots."""
import json
import time
from .store import FlowError, encode


def live_owner(owner, at):
    return bool(owner and (owner.get('lease_until') or 0) > at)


def owns_job(job, owner, at):
    return bool(live_owner(owner, at) and owner['owner_id'] == job.get('owner_id')
                and (job.get('lease_until') or 0) > at)


def execution_state(db, project_id=None, *, at=None):
    """Only consult current leases. Never load historical job documents here."""
    at = time.time() if at is None else at
    row = db.execute('SELECT owner_id,lease_until FROM worker_owner WHERE singleton=1').fetchone()
    owner = dict(row) if row else None
    params = (project_id,) if project_id else ()
    records = db.execute("SELECT id,owner_id,lease_until FROM jobs WHERE status='RUNNING'"
                         + (' AND project_id=?' if project_id else ''), params)
    active, disconnected = set(), set()
    for item in records:
        (active if owns_job(dict(item), owner, at) else disconnected).add(item['id'])
    return {'worker_available': live_owner(owner, at), 'running': len(active),
            'disconnected': len(disconnected)}, disconnected


def view(db, controls, project_id=None, *, counts=None):
    key = project_id or '_global'
    if counts is None:
        where, args = (' WHERE project_id=?', (project_id,)) if project_id else ('', ())
        counts = {r['status']: r['n'] for r in db.execute(
            'SELECT status,COUNT(*) n FROM jobs' + where + ' GROUP BY status', args)}
    global_paused = bool(controls.get('_global', {}).get('paused'))
    scope_paused = bool(controls.get(key, {}).get('paused'))
    health, _ = execution_state(db, project_id)
    return {'paused': global_paused or scope_paused, 'scope_paused': scope_paused,
            'global_paused': global_paused, 'effective_paused': global_paused or scope_paused,
            'queued': counts.get('QUEUED', 0), **health,
            'scope': project_id or 'global', 'revision': controls.get(key, {}).get('revision', 0)}


def set_paused(store, project_id, paused, expected_revision=None):
    if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 0):
        raise FlowError('INVALID_REVISION', '队列版本必须是非负整数。', 422)
    with store._short_write() as db:
        if project_id:
            row = db.execute("SELECT json_extract(document,'$.deleted_at') deleted_at FROM projects WHERE id=?", (project_id,)).fetchone()
            if row is None or row['deleted_at']:
                raise FlowError('NOT_FOUND', '项目不存在。', 404)
        row = db.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
        controls = json.loads(row['value']) if row else {}
        key = project_id or '_global'
        old = controls.get(key, {})
        if expected_revision is not None and old.get('revision', 0) != expected_revision:
            raise FlowError('VERSION_CONFLICT', '队列控制已更新，请刷新。', 409)
        controls[key] = {**old, 'paused': bool(paused), 'revision': old.get('revision', 0) + 1}
        db.execute('INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   ('controls', encode(controls)))
        if getattr(store.lock.local, 'depth', 0):
            store.state['controls'] = controls
        return view(db, controls, project_id)
