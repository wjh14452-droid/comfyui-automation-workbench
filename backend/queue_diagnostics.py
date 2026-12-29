"""Read-only queue diagnostics, using the scheduler's policy and one WAL snapshot."""
import json
import time

from .maintenance import active as maintenance_active
from .worker import PENDING_JOB_SQL, Worker


def inspect_queue(engine, project_id=None):
    store = engine.store
    with store.read_context():
        db = store.connection
        args = (project_id,) if project_id else ()
        where = ' WHERE project_id=?' if project_id else ''
        counts = {}
        for kind, status, count in db.execute(
            'SELECT kind,status,count(*) FROM jobs' + where + ' GROUP BY status,kind', args
        ):
            counts.setdefault(kind, {})[status] = count

        at = time.time()
        owner = db.execute('SELECT * FROM worker_owner WHERE singleton=1').fetchone()
        control, rules_raw, _, interfaces, account_flows = Worker._dispatch_policy_snapshot(db)
        controls, rules = json.loads(control or '{}'), json.loads(rules_raw or '[]')
        record = db.execute("SELECT json_extract(value,'$.worker_runtime') FROM meta WHERE key='workbench'").fetchone()
        runtime = json.loads(record[0] or '{}') if record else {}
        from .queue_controls import execution_state
        health,lost=execution_state(db,project_id,at=at)
        available=health['worker_available']
        for jid in lost:
            kind=db.execute('SELECT kind FROM jobs WHERE id=?',(jid,)).fetchone()[0]
            count=counts[kind]
            count['RUNNING']-=1
            count['DISCONNECTED']=count.get('DISCONNECTED',0)+1
        same_owner = bool(owner and owner['owner_id'] == runtime.get('owner_id'))
        # Creating a policy reader neither acquires the worker lease nor starts threads.
        policy = Worker(engine)
        if same_owner:
            policy.held_projects = {pid: rev for pid, rev in (runtime.get('held_projects') or {}).items()
                                    if rev == controls.get(pid, {}).get('revision', 0)}
        store.state['workbench'] = {'text_interfaces': json.loads(interfaces or '{}')}
        # These compact rows contain the scheduling inputs only.
        queued = [dict(row) for row in db.execute(PENDING_JOB_SQL, ('QUEUED',))]
        running = [dict(row) for row in db.execute(PENDING_JOB_SQL, ('RUNNING',))]
        blocked = {}
        if maintenance_active(store.root):
            blocked.update((row['id'], 'maintenance') for row in queued)
        elif controls.get('_global', {}).get('paused'):
            blocked.update((row['id'], 'workspace_paused') for row in queued)
        elif not available:
            blocked.update((row['id'], 'worker_unavailable') for row in queued)
        else:
            order = policy._pending_admission(db, controls, rules, blocked, queued,
                                              account_flows=json.loads(account_flows or '{}'))
            peers = [row for row in running if row['kind'] != 'media_export']
            export_busy = len(peers) != len(running)
            for row in order:
                if row['kind'] == 'media_export':
                    if export_busy:
                        blocked[row['id']] = 'awaiting_export_slot'
                    export_busy = True
                elif policy._can_run_with(row, peers):
                    peers.append(row)
                else:
                    blocked[row['id']] = 'awaiting_execution_slot'

        selected = [row for row in queued if not project_id or row['project_id'] == project_id]
        times = [row['created_at'] for row in selected if isinstance(row['created_at'], (int,float))]
        return {
            'counts_by_kind_status': counts,'execution':health,
            'oldest_queued_seconds': max(0, int(at - min(times))) if times else 0,
            'blocked': [{'job_id': row['id'], 'project_id': row['project_id'], 'kind': row['kind'],
                         'queued_since': row['created_at'], 'reason': blocked[row['id']]}
                        for row in selected if row['id'] in blocked],
            'eligible_next_claim': [row['id'] for row in selected if row['id'] not in blocked],
            'worker': {'available': available, 'owner_id': owner['owner_id'] if owner else None,
                       'lease_seconds': round(owner['lease_until']-owner['heartbeat'], 2) if owner else None,
                       'hold_existing': bool(policy.held_projects)},
            'pending_video_rules': [{k: rule.get(k) for k in ('before_project_id','after_project_id','require_success')}
                                    for rule in rules if isinstance(rule,dict) and rule.get('enabled') is True
                                    and (not project_id or project_id in (rule.get('before_project_id'),rule.get('after_project_id')))],
        }
