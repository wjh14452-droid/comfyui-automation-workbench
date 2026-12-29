"""Identify replaced failures from compact metadata, never from receipt text."""
import json
import re

from .text_tasks import REASSEMBLY, TEXT_TASKS

LOCAL_ASSEMBLY_KINDS = REASSEMBLY | {'plan_assembly'}


def scope(job, *, linked=False):
    # A successful subset does not replace a failed whole batch.
    def ids(key):
        return tuple(sorted(str(x) for x in (job.get(key) or [])))
    kind = job.get('kind')
    if linked and job.get('source_job_id'):
        if kind in ('storyboard_edit', 'storyboard_recovery'):
            kind = 'storyboard'
        elif kind == 'plan_assembly':
            kind = 'plan'
    return (job.get('project_id'), kind, job.get('episode_id'),
            job.get('segment_id'), job.get('asset_id'), ids('asset_ids'),
            ids('batch_episode_ids'), ids('requested_segment_ids'), ids('segment_ids'), job.get('media_mode'), job.get('repair_source_scope'))


def retry_key(job):
    value=job.get('request_id') or ''
    # Only the documented automatic retry suffix, not arbitrary user IDs.
    if value.startswith('auto:') and re.search(r':r\d+$',value):
        return scope(job)+(re.sub(r':r\d+$','',value),)
    return None


def complete(job):
    from .storyboard_expansion import public_stage, coverage_status
    cov=job.get('expansion_coverage') or {}
    return (job.get('status')=='SUCCEEDED' and job.get('published') is not False
            and (job.get('kind')!='dialogue_repair' or bool(job.get('repair_source_scope')))
            and public_stage(job) not in ('planning_partial','expansion_partial','retained_historical')
            and (cov.get('complete') is not False or coverage_status(cov)))


def complete_text_recovery(job):
    catalog = job.get('catalog_coverage') or {}
    return (job.get('published') is True and job.get('stage') != 'draft_staged'
            and not job.get('unresolved_validation') and not catalog.get('pending_count')
            and all((job.get(key) or {}).get('complete') is not False for key in (
                'draft_coverage', 'catalog_coverage', 'relationship_coverage', 'prompt_coverage')))


def direct_text_recovery(job, by_id, *, local_assembly):
    source_id = job.get('source_job_id' if local_assembly else 'service_retry_of_job_id')
    if not isinstance(source_id, str):
        return None
    source = by_id.get(source_id)
    if (not source or source.get('status') not in ('FAILED', 'UNKNOWN')
            or not source.get('project_id') or source.get('kind') not in TEXT_TASKS
            or source.get('created_at', 0) >= job.get('created_at', 0)
            or scope(source, linked=local_assembly) != scope(job, linked=local_assembly)):
        return None
    modes = ('catalog_reconcile', 'catalog_review_only', 'relationship_recheck')
    if not local_assembly:
        if source.get('service_retry_job_id') != job['id']:
            return None
        modes += ('catalog_scope_only',)
    if any(bool(source.get(key)) != bool(job.get(key)) for key in modes):
        return None
    return source_id


def _catalog_batch_key(job, by_id):
    # Only coordinator-generated catalog scopes of this exact flow can coalesce.
    # Never infer recovery of an UNKNOWN charge through another request.
    if (job.get('kind')=='plan_catalog' and job.get('project_id') and job.get('batch_episode_ids')
            and not any(job.get(k) for k in ('catalog_scope_only','catalog_reconcile','catalog_review_only'))
            and (job.get('status')!='FAILED' or job.get('stage')=='response_format')):
        wardrobe=re.fullmatch(r'auto:([a-f0-9]{32}):wardrobe:(v[0-9]+):([a-f0-9]{24}):([0-9]+):[01]',
                              job.get('request_id') or '')
        if wardrobe:
            return scope(job)+('wardrobe',*wardrobe.groups())
    if (job.get('kind')!='plan_catalog' or not job.get('catalog_scope_only')
            or not job.get('batch_episode_ids') or job.get('catalog_reconcile')
            or job.get('catalog_review_only') or not job.get('project_id')):
        return None
    rid=job.get('request_id') or ''
    repeat=re.fullmatch(r'auto:([a-f0-9]{32}):catalog-batch-rerun:(JOB_[a-f0-9]{32})',rid)
    if repeat:
        parent=by_id.get(repeat[2]) or {}
        if (parent.get('status')!='FAILED' or parent.get('stage')!='response_format'
                or not parent.get('catalog_scope_only') or parent.get('catalog_reconcile')
                or parent.get('catalog_review_only') or scope(parent)!=scope(job)
                or parent.get('created_at',0)>=job.get('created_at',0)):
            return None
        job=parent
        rid=job.get('request_id') or ''
    if job.get('service_retry_of_job_id'):
        previous=by_id.get(job['service_retry_of_job_id']) or {}
        if (previous.get('service_retry_job_id')!=job['id'] or scope(previous)!=scope(job)
                or rid!='service-retry:'+previous['id']+':1'
                or previous.get('created_at',0)>=job.get('created_at',0)):
            return None
        rid=previous.get('request_id') or ''
    key=re.fullmatch(r'auto:([a-f0-9]{32}):plan:(\d+)(?::r\d+)?:catalog:([a-f0-9]{16})',rid)
    if key and (not repeat or key[1]==repeat[1]):
        return scope(job)+key.groups()


def _legacy_catalog_scope(job,by_id):
    # Older full publications carried only the source ID and coverage.
    # Never infer a scope if a partial list was recorded, even an empty one.
    if (job.get('kind')=='plan_catalog' and job.get('stage')=='planning_staged'
            and 'batch_episode_ids' not in job and not job.get('request_id')
            and job.get('dispatch_count')==0 and (job.get('catalog_coverage') or {}).get('complete') is True):
        original=by_id.get(job.get('source_job_id')) or {}
        if original.get('status')=='FAILED' and _catalog_batch_key(original,by_id):
            return {**job,'batch_episode_ids':original['batch_episode_ids']}
    return job


def recovered(jobs):
    by_id={j['id']:j for j in jobs}
    success={}
    for job in jobs:
        if complete(job) and (key:=retry_key(job)):
            if job.get('created_at',0)>success.get(key,{}).get('created_at',-1):success[key]=job
    catalog_success={}
    result={}
    for failed in jobs:
        if failed.get('status')!='FAILED':continue
        match=success.get(retry_key(failed))
        if match and match.get('created_at',0)>failed.get('created_at',0):result[failed['id']]=match['id']
    for job in jobs:
        if not complete(job):continue
        local_assembly = bool(job.get('source_job_id') and job.get('kind') in LOCAL_ASSEMBLY_KINDS)
        if (local_assembly or job.get('service_retry_of_job_id')) and complete_text_recovery(job):
            if sid := direct_text_recovery(_legacy_catalog_scope(job,by_id),by_id,local_assembly=local_assembly):
                result[sid] = job['id']
        if job.get('kind')=='plan_catalog' and complete_text_recovery(job):
            original=by_id.get(job.get('source_job_id')) if local_assembly else job
            if original and (not local_assembly or result.get(original['id'])==job['id']):
                key=_catalog_batch_key(original,by_id)
                if key and job.get('created_at',0)>catalog_success.get(key,{}).get('created_at',0):
                    catalog_success[key]=job
        # A local assembly uses the stricter direct link above. Keep the
        # historical FAILED repair-chain behavior for other job kinds.
        if local_assembly:
            continue
        pending=[job.get('source_job_id'),job.get('auto_repair_of_job_id')];seen=set()
        while pending:
            jid=pending.pop()
            if not jid or jid in seen:continue
            seen.add(jid);old=by_id.get(jid)
            if (not old or old.get('status') not in ('FAILED','SUCCEEDED')
                    or scope(old,linked=True)!=scope(job,linked=True)
                    or old.get('created_at',0)>=job.get('created_at',0)):continue
            if old.get('status')=='FAILED':result[jid]=job['id']
            pending.extend([old.get('source_job_id'),old.get('auto_repair_of_job_id')])
    if catalog_success:
        for failed in jobs:
            if failed.get('kind')!='plan_catalog' or failed.get('status')!='FAILED':continue
            matched=catalog_success.get(_catalog_batch_key(failed,by_id))
            if matched and matched.get('created_at',0)>failed.get('created_at',0):
                result[failed['id']]=matched['id']
    return result


def recovered_sql(db,project_id=None):
    kinds = sorted(TEXT_TASKS)
    placeholders = ','.join('?' for _ in kinds)
    args=kinds+[project_id] if project_id else kinds
    where=" AND j.project_id=?" if project_id else ''
    if project_id:
        # A replacement must have a failed source, or an unknown text source.
        # Media receipts never repair text. Avoid reading their history when none failed.
        affected={r['kind'] for r in db.execute(
            "SELECT DISTINCT kind FROM jobs WHERE project_id=? AND "
            f"(status='FAILED' OR (status='UNKNOWN' AND kind IN ({placeholders})))",
            [project_id,*kinds])}
        if not affected:return {}
        if not any(k.startswith('media_') for k in affected):
            where+=" AND j.kind NOT GLOB 'media_*'"
    rows=db.execute("SELECT j.id,j.project_id,j.kind,j.status,s.public_document FROM jobs j "
                    "JOIN job_search_projection s ON s.job_id=j.id WHERE "
                    f"(j.status IN ('FAILED','SUCCEEDED') OR (j.status='UNKNOWN' AND j.kind IN ({placeholders})))"+where,args)
    return recovered([{**json.loads(r['public_document']), 'id':r['id'], 'project_id':r['project_id'],
                       'kind':r['kind'], 'status':r['status']} for r in rows])
