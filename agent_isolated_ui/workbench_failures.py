"""Hand new, persisted Workbench text failures to the integrated Agent."""
import json
import logging
import sqlite3
import time
from contextlib import closing

import httpx
from fastapi import HTTPException

from backend import agent_recovery as repair

LOG=logging.getLogger(__name__)
INTERVAL=3


def pending_deliveries(db):
    for row in db.execute("""SELECT r.project_id,r.request_id,r.result
           FROM workbench_agent_repairs r
           WHERE (json_extract(r.result,'$.automatic')=1 OR json_extract(r.result,'$.status')='saved_for_readback')
             AND NOT EXISTS(SELECT 1 FROM runs WHERE id='repair-'||r.request_id)
           ORDER BY r.rowid LIMIT 12"""):
        result=json.loads(row['result'])
        yield row['project_id'],{**result['_target'],'expected_version':result['project_version'],
                                 'request_id':row['request_id'],'automatic':result['automatic']}


def candidates(db):
    since=repair.automatic_since(db)
    values=dict(db.execute("""SELECT key, CASE WHEN key='workbench' THEN json_object(
              'auto_flows',json_extract(value,'$.auto_flows'),
              'held_projects',json_extract(value,'$.worker_runtime.held_projects'))
           ELSE value END FROM meta WHERE key IN ('workbench','controls')"""))
    workbench=json.loads(values.get('workbench','{}'))
    flows=workbench.get('auto_flows') or {}
    controls=json.loads(values.get('controls','{}'))
    held=workbench.get('held_projects') or {}
    if since is None or controls.get('_global',{}).get('paused'):
        return
    submitted=set()

    def request(pid,version,fid,jid,diagnostic_id=None):
        rid=repair.automatic_request_id(pid,fid,jid,diagnostic_id)
        if not db.execute('SELECT 1 FROM workbench_agent_repairs WHERE project_id=? AND request_id=?',(pid,rid)).fetchone():
            return pid,dict(expected_version=version,flow_id=fid,job_id=jid,diagnostic_id=diagnostic_id,
                            request_id=rid,automatic=True)

    for flow in flows.values():
        ids=repair.flow_jobs(flow)
        submitted.update(ids)
        pid=flow['project_id']
        if controls.get(pid,{}).get('paused') or pid in held or not repair.paused_fault(flow,since):
            continue
        failures=[]
        if ids:
            placeholders=','.join('?' for _ in ids)
            jobs=db.execute(f"""SELECT j.id,j.kind,j.status,
                  coalesce(json_extract(s.document,'$.finished_at'),json_extract(j.document,'$.finished_at')) AS finished_at
                FROM jobs j LEFT JOIN job_search_projection s ON j.id=s.job_id
                WHERE j.project_id=? AND j.id IN ({placeholders})
                  AND j.status IN ('FAILED','UNKNOWN','NEEDS_USER_ACTION')""",(pid,*ids))
            failures=[(j['id'],None) for j in jobs if repair.transitioned_fault(flow,dict(j),since)]
        diagnostic=repair.coordinator_fault(flow,since)
        if diagnostic and not failures:
            failures=[(None,diagnostic)]
        if not failures:
            continue
        project=db.execute("""SELECT p.version FROM projects p LEFT JOIN project_cards c ON c.project_id=p.id
                              WHERE p.id=? AND c.deleted_at IS NULL""",(pid,)).fetchone()
        if not project:
            continue
        for jid,diagnostic_id in failures:
            target=request(pid,project[0],flow['id'],jid,diagnostic_id)
            if target:
                yield target

    # Standalone text commands have no next stage to release. The same Agent
    # handles their current receipt and leaves other Workbench runs in place.
    unattended=repair.busy_text_projects(flows.values()) | set(held)
    kinds=tuple(sorted(repair.TEXT_TASKS))
    placeholders=','.join('?' for _ in kinds)
    jobs=db.execute(f"""SELECT j.id,j.project_id,p.version FROM jobs j
        JOIN job_search_projection s ON j.id=s.job_id JOIN projects p ON j.project_id=p.id
        LEFT JOIN project_cards c ON c.project_id=p.id
        WHERE j.status IN ('FAILED','UNKNOWN','NEEDS_USER_ACTION') AND j.kind IN ({placeholders})
          AND json_extract(s.document,'$.finished_at')>=?
          AND coalesce(json_extract(s.document,'$.request_id'),'') NOT LIKE 'auto:%'
          AND coalesce(json_extract(s.document,'$.request_id'),'') NOT LIKE 'langgraph:auto-flow:%'
          AND c.deleted_at IS NULL""",(*kinds,since))
    for jid,pid,version in jobs:
        if jid in submitted or pid in unattended or controls.get(pid,{}).get('paused'):
            continue
        target=request(pid,version,None,jid)
        if target:
            yield target


def watch(stop, database, record):
    uri=database.resolve().as_uri()+'?mode=ro'
    deferred={}
    while not stop.is_set():
        try:
            with closing(sqlite3.connect(uri,uri=True,timeout=2)) as db:
                db.row_factory=sqlite3.Row
                db.execute('BEGIN')
                deliveries=[*pending_deliveries(db),*candidates(db)]
            now=time.monotonic()
            deferred={rid:until for rid,until in deferred.items() if until>now}
            for pid,body in deliveries:
                if stop.is_set():
                    return
                rid=body['request_id']
                if rid in deferred:
                    continue
                try:
                    record(pid,'main',body,None)
                except (HTTPException,httpx.HTTPError,sqlite3.OperationalError):
                    # An unavailable bridge or changed project version is retried from the durable state.
                    deferred[rid]=time.monotonic()+2*INTERVAL
        except sqlite3.OperationalError:
            pass
        except Exception:
            LOG.exception('自动故障处理遇到本地异常')
        stop.wait(INTERVAL)
