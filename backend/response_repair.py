"""Recover completed, locally rejected text receipts without replaying whole requests."""
import copy
import json
import logging
import time
from types import SimpleNamespace

from .store import FlowError, RequestReceipts, TransactionLock, encode, pending_revisions
from .text_tasks import BOUNDED_REPAIR as KINDS


POLICY = 'bounded_response_v1'
MAX_RESPONSE_REPAIRS = 2
REPAIR_DELAY_SECONDS = 20
from .text_provider_state import BLOCKING as BLOCKING_CATEGORIES, block as provider_block
PENDING = 'pending_response_repairs'


def provider_blocked(job):
    return provider_block(job) is not None


def repairable(job):
    diagnostic = (job.get('artifacts') or {}).get('diagnostic') or {}
    attempt = job.get('response_repair_attempt', 0)
    return (job.get('response_repair_policy') == POLICY and job.get('kind') in KINDS
            and job.get('status') == 'FAILED' and job.get('stage') == 'response_format'
            and bool(job.get('raw')) and bool(job.get('response_format_validation'))
            and not job.get('response_repair_blocked')
            and not job.get('published') and not job.get('response_repair_exhausted')
            and not job.get('service_retry_exhausted') and not job.get('service_retry_of_job_id')
            and type(attempt) is int and 0 <= attempt < MAX_RESPONSE_REPAIRS
            and not provider_blocked(job)
            and not diagnostic.get('category') and diagnostic.get('http_status') in (None, 200)
            and not job.get('restriction_source_job_id') and not job.get('restriction_basis_job_id'))


def flow_owned(workbench, source):
    if (source.get('request_id') or '').startswith(('auto:', 'service-retry:', 'langgraph:')):
        return True
    return any(f.get('project_id') == source['project_id'] and (
        f.get('job_id') == source['id'] or source['id'] in (f.get('job_ids') or ())
        or f.get('initial_job_id') == source['id'])
        for f in (workbench.get('auto_flows') or {}).values())


def register(workbench, job, exc):
    job['response_format_validation'] = {
        'kind': job['kind'], 'error_type': type(exc).__name__, 'message': str(exc)[:2000],
        'attempt': job.get('response_repair_attempt', 0),
    }
    if not isinstance(exc,ValueError) and job.get('response_repair_policy')==POLICY:
        job['response_repair_blocked']={'code':'LOCAL_PROCESSING_ERROR','message':'本地处理异常，请检查诊断。'}
    if job.get('response_repair_attempt', 0) >= MAX_RESPONSE_REPAIRS:
        job['response_repair_exhausted'] = True
    if repairable(job) and not flow_owned(workbench, job):
        workbench.setdefault(PENDING, {})[job['id']] = job['project_id']


def check_request(source, request, body):
    """Verify the actual rebuilt wire scope before any job/revision is created."""
    kind = source['kind']
    if kind == 'storyboard':
        from .storyboard_repair import bounded_repair
        bounded = bounded_repair(request)
    elif kind == 'plan_catalog':
        bounded = any(request.get(key) for key in ('catalog_coverage_repair', 'catalog_target_ids',
                       'catalog_reference_repair', 'catalog_visual_marker_repair'))
    elif kind == 'video_prompts':
        old = set(source.get('segment_ids') or ())
        rows = request['payload']['segments']
        selected = {row['segment_id'] for row in rows}
        old_rows={row['segment_id']:row for row in (source.get('request') or {}).get('payload',{}).get('segments',())}
        def narrower(row):
            original=old_rows.get(row['segment_id'],{})
            previous=set(original.get('repair_shot_keys') or ())
            targets=set(row.get('repair_shot_keys') or ())
            return bool(targets and (not previous or targets<previous))
        expanded=any(old_rows.get(row['segment_id'],{}).get('repair_shot_keys') and
            (not row.get('repair_shot_keys') or not set(row['repair_shot_keys'])<=set(old_rows[row['segment_id']]['repair_shot_keys']))
            for row in rows)
        bounded = bool(selected and selected <= old and
                       not expanded and (selected < old or any(narrower(row) for row in rows)))
    elif kind == 'asset_prompts':
        ids = set(body.get('asset_ids') or ())
        bounded = bool(ids and ids < set(source.get('asset_ids') or ()))
    elif kind == 'plan_rel_batch':
        ids = set(body.get('batch_episode_ids') or ())
        old = set(source.get('batch_episode_ids') or ())
        patches=request.get('relationship_scene_patch') or {}
        old_patches=(source.get('request') or {}).get('relationship_scene_patch') or {}
        narrowed=False
        expanded=False
        for eid in ids:
            patch=patches.get(eid) or {}
            prior=old_patches.get(eid) or {}
            targets={s['scene_id'] for s in patch.get('scenes',())}
            before={s['scene_id'] for s in prior.get('scenes',())}
            if before and (not targets or not targets<=before):
                expanded=True
            full={s['scene_id'] for s in (patch.get('retained_entry') or {}).get('scenes',())}
            if targets and targets < (before or full):
                narrowed=True
        bounded = bool(ids and ids <= old and not expanded and (ids < old or (ids <= set(patches) and narrowed)))
    elif kind == 'plan_props':
        bounded = bool(request.get('prop_reason_patch'))
    else:
        bounded = False
    if not bounded:
        raise FlowError('REPAIR_SCOPE_INVALID', '未能定位可单独修正的缺项，原回执已保留。', 422)
    validation = source['response_format_validation']
    # Treat validator text (which can quote the receipt) as data, not instructions.
    request['payload']['previous_response_validation'] = {k:validation[k] for k in ('kind','error_type','message','attempt')}
    request['system'] += ('\n上一次回执未通过本地校验，原因见 previous_response_validation。'
                          '仅修正本次指定范围涉及的字段，其余内容沿用已保留回执。')


def prop_reason_request(source):
    """Freeze the selected IDs. Only missing explanatory strings can be asked for."""
    from .response_json import decode_response
    from .text_stage_schema import PROP_REGULAR_LIMIT, PROP_SELECTION_SCHEMA, obj, response
    original = source['request']
    if original.get('response_format',{}).get('json_schema',{}).get('name') != PROP_SELECTION_SCHEMA:
        raise ValueError('原回执没有可保留的道具选择协议。')
    selection = decode_response(source['raw'])[0].get('selection')
    if not isinstance(selection,dict) or not isinstance(selection.get('selected'),list):
        raise ValueError('道具选择范围不完整。')
    selected = selection['selected']
    candidates = {r['asset_id']:r for r in original['payload']['candidates']}
    ids = [row.get('asset_id') if isinstance(row,dict) else None for row in selected]
    if any(not isinstance(aid,str) or aid not in candidates for aid in ids) or len(set(ids)) != len(ids):
        raise ValueError('无法验证道具选择范围。')
    missing = [r['asset_id'] for r in selected if not isinstance(r.get('reason'),str) or not r['reason'].strip()]
    exception = len(ids)>PROP_REGULAR_LIMIT and not str(selection.get('exception_reason') or '').strip()
    fields = {}
    string = {'type':'string','minLength':1,'pattern':r'\S'}
    if missing:
        fields['reasons'] = obj({aid:string for aid in missing})
    if exception:
        fields['exception_reason'] = string
    if not fields:
        raise ValueError('本次无可独立补齐的理由字段。')
    return {'system':'仅补充固定道具的选择理由或超额说明，依据所列道具的已知剧情用途，不改变原选择。',
            'payload':{'task':'plan_prop_reasons', 'selected':selected,
                       'candidates':[candidates[aid] for aid in (ids if exception else missing)]},
            'response_format':response('prop_reason_patch',obj(fields)),
            'prop_reason_patch':{'selection':selection,'reason_ids':missing,'exception':exception},
            'original_request':original}


def merge_prop_reasons(request, patch):
    from .text_stage_schema import PROP_REGULAR_LIMIT
    scope = request['prop_reason_patch']
    expected = set()
    if scope['reason_ids']:expected.add('reasons')
    if scope['exception']:expected.add('exception_reason')
    if not isinstance(patch,dict) or set(patch)!=expected:
        raise ValueError('道具理由回执越出指定字段。')
    reasons = patch.get('reasons',{})
    if (not isinstance(reasons,dict) or set(reasons)!=set(scope['reason_ids'])
            or any(not isinstance(s,str) or not s.strip() for s in reasons.values())):
        raise ValueError('道具理由回执没有覆盖指定编号。')
    selection = copy.deepcopy(scope['selection'])
    for row in selection['selected']:
        if row['asset_id'] in reasons:row['reason']=reasons[row['asset_id']]
    if scope['exception']:selection['exception_reason']=patch['exception_reason']
    elif len(selection['selected'])<=PROP_REGULAR_LIMIT:selection['exception_reason']=''
    return {'selection':selection}


def _current(engine, project, source):
    if source['kind'] == 'storyboard':
        return engine._storyboard_publishable(project, source)
    if source['kind'] == 'video_prompts':
        from .storyboard_expansion import inputs_current
        return inputs_current(project, source)
    return engine._reassembly_matches(source)


def schedule(engine, project, source):
    """Called in a project write transaction with the source and active peers loaded."""
    store = engine.store
    if source['project_id'] != project['id'] or not repairable(source):
        return False
    if source.get('response_repair_job_id') or source.get('response_repair_recovered'):
        return True
    pid, jid, kind = project['id'], source['id'], source['kind']
    workbench = store.state['workbench']
    from .maintenance import active
    controls = store.state['controls']
    if (active(store.root) or controls.get('_global', {}).get('paused') or controls.get(pid, {}).get('paused')
            or pid in (workbench.get('worker_runtime') or {}).get('held_projects', {})
            or flow_owned(workbench, source)):
        return False
    if any(f.get('project_id')==pid and f.get('status') in ('ACTIVE','REVIEW')
           for f in (workbench.get('auto_flows') or {}).values()):
        return False
    attempt = source.get('response_repair_attempt', 0) + 1
    rid = f'response-repair:{jid}:{attempt}'
    prior = store.state['requests'].get(pid + ':' + rid)
    if prior:
        store.load_scoped_jobs(project_id=pid, ids=[prior])
        if (store.state['jobs'].get(prior) or {}).get('response_repair_of_job_id') != jid:
            raise FlowError('REQUEST_ID_CONFLICT', '返修编号已被另一任务使用。', 409)
        source['response_repair_job_id'] = prior
        return True
    if not _current(engine, project, source):
        raise FlowError('INPUT_CHANGED', '原任务的输入或目标已变化。', 409)
    # A subsequent manual submission supersedes this automatic decision, even
    # if no output was published and the input fingerprint is still identical.
    scope_field={'asset_prompts':'asset_ids','plan_rel_batch':'batch_episode_ids',
                 'plan_catalog':'batch_episode_ids','video_prompts':'segment_ids'}.get(kind)
    newer = store.connection.execute("""SELECT json_extract(s.public_document,?) FROM jobs j JOIN job_search_projection s ON s.job_id=j.id
        WHERE j.project_id=? AND json_extract(j.document,'$.created_at')>? AND j.kind=?
        AND json_extract(s.public_document,'$.episode_id') IS ?""",
        ('$.'+(scope_field or 'id'),pid,source['created_at'],kind,source.get('episode_id')))
    scope=set(source.get(scope_field) or ())
    if any(not scope or not row[0] or scope.intersection(json.loads(row[0])) for row in newer):
        raise FlowError('REPAIR_SOURCE_SUPERSEDED', '同范围已有后续任务。', 409)
    from .auto_workflow import AutoWorkflow
    auto = AutoWorkflow(engine)
    local = {'id': 'response-repair:' + jid}
    body = {'kind':kind, 'request_id':rid, 'expected_version':project['version'], 'auto_repair_of_job_id':jid}
    if kind == 'storyboard':
        if auto._recover_storyboard_chain(project, local, source):
            source['response_repair_recovered'] = True
            return True
        body.update(episode_id=source['episode_id'], require_bounded_storyboard_repair=True)
    elif kind == 'video_prompts':
        from .storyboard_expansion import missing_segments
        eid = source['episode_id']
        missing = set(missing_segments(project, eid))
        selected = [sid for sid in source['segment_ids'] if sid in missing]
        selected = auto._reuse_expansion_receipts(local, project, eid, selected, only_job=jid)
        if not selected:
            source['response_repair_recovered'] = True
            return True
        body.update(episode_id=eid, segment_ids=selected, expected_version=project['version'])
    else:
        try:
            result = engine.reassemble_plan(pid, {'source_job_id':jid, 'expected_version':project['version'],
                                                  '_compact_result':True})
        except FlowError as exc:
            if exc.code != 'PLAN_STILL_INVALID':
                raise
            if kind == 'plan_catalog' and auto._catalog_repair_source_matches({'stage':'plan'},source):
                body.update(require_targeted_catalog_repair=True, batch_episode_ids=source.get('batch_episode_ids'))
            elif kind == 'plan_rel_batch':
                body.update(batch_episode_ids=source['batch_episode_ids'], relationship_recheck=bool(source.get('relationship_recheck')))
            elif kind != 'plan_props':
                raise FlowError('REPAIR_SCOPE_INVALID', '没有可定位的缺项，原回执已保留。', 422)
        else:
            local_id = result['job']['id']
            technical = store.state['jobs'][local_id]['technical']
            assets = (technical.get('prompt_coverage') or {}).get('missing_asset_ids')
            episodes = (technical.get('relationship_coverage') or {}).get('missing_episode_ids')
            source['response_repair_local_job_id'] = local_id
            if kind == 'asset_prompts' and assets:
                body.update(asset_ids=assets, expected_version=project['version'])
            elif kind == 'plan_rel_batch' and episodes:
                body.update(batch_episode_ids=episodes, expected_version=project['version'])
            else:
                source['response_repair_job_id'] = local_id
                source['response_repair_recovered'] = True
                return True
    result = auto._start_job(pid, body)
    source['response_repair_job_id'] = result['job']['id']
    return True


def _active_jobs(db, pid):
    return tuple(tuple(row) for row in db.execute(
        "SELECT id,status FROM jobs WHERE project_id=? AND status IN ('QUEUED','RUNNING') ORDER BY id",(pid,)))


def _signature(db, pid, jid):
    # Heartbeats / streaming ledgers do not change the inputs to the repair.
    return (tuple(tuple(row) for row in db.execute(
        "SELECT key,value FROM meta WHERE key IN ('workbench','controls') ORDER BY key")),
        db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone(),
        db.execute('SELECT revision FROM job_search_projection WHERE job_id=?',(jid,)).fetchone(),
        _active_jobs(db,pid))


def _bind_snapshot_provider(engine, speculative, source):
    """Expose public routing/identity only. Never bind a production dispatcher or private loader."""
    from .provider import FixtureProvider, RealProvider
    from .domains import DomainService
    provider=engine.provider
    speculative._public_loader=speculative._private_loader=None
    skill=source.get('skill_snapshot')
    speculative._skill_loader=(lambda stage:copy.deepcopy(skill)) if skill else None
    if isinstance(provider,FixtureProvider):
        speculative.provider=SimpleNamespace(profile=FixtureProvider().profile)
        return
    owner=getattr(engine._public_loader,'__self__',None)
    if not isinstance(provider,RealProvider) or not isinstance(owner,DomainService):
        raise FlowError('EXECUTION_MODE_CHANGED','无法从只读配置核对原任务接口。',409)
    domains=copy.copy(owner)
    domains.engine,domains.store=speculative,speculative.store
    if hasattr(domains,'text_interfaces'):
        interfaces=domains.text_interfaces=copy.copy(domains.text_interfaces)
        interfaces.domains,interfaces.engine,interfaces.store=domains,speculative,speculative.store
    speculative.provider=SimpleNamespace(execution_policy=provider.execution_policy,
        profile=domains.public_profile,
        matches_frozen_identity=lambda old,current:old==current or domains.provider_identity_matches(old,current))


def _prepare(engine, pid, jid):
    """Stage through the real validation/publication methods in a read-only WAL snapshot."""
    speculative = copy.copy(engine)
    store = speculative.store = copy.copy(engine.store)
    store.lock = TransactionLock(store)
    store.save = lambda: None  # Mutations are staged only in this private state.
    with store.read_context():
        db = store.connection
        db.execute('PRAGMA query_only=ON')
        stamp = _signature(db,pid,jid)
        meta = {key:json.loads(value) for key,value in stamp[0]}
        workbench = meta.get('workbench') or {}
        entries = workbench.get(PENDING) or {}
        if entries.get(jid) != pid:
            return None
        project = json.loads(stamp[1][0]) if stamp[1] else None
        state = store.state
        state.update(meta, workbench=workbench, revisions={}, requests=RequestReceipts(db,pid))
        store.lock.local.readonly_job_ids = set()
        store.lock.local.project_scope = pid
        if project:
            state['projects'][pid] = project
        store.load_scoped_jobs(project_id=pid, ids=[jid])
        source = state['jobs'].get(jid)
        if project and not project.get('deleted_at') and source and repairable(source):
            if time.time() - (source.get('finished_at') or time.time()) < REPAIR_DELAY_SECONDS:
                return None
            store.load_scoped_jobs(project_id=pid, ids=[j for j,_ in stamp[3]])
            try:
                _bind_snapshot_provider(engine,speculative,source)
                if not schedule(speculative, project, source) and not flow_owned(workbench,source):
                    return None
            except FlowError as exc:
                if exc.code in ('JOB_IN_PROGRESS', 'UPDATE_MAINTENANCE'):
                    return None
                source['response_repair_blocked'] = {'code':exc.code, 'message':str(exc)[:2000]}
        entries.pop(jid)
        changes = {k:source[k] for k in ('response_repair_job_id','response_repair_local_job_id',
                    'response_repair_recovered','response_repair_blocked') if source and k in source}
        # Serialize large new job / checkpoint documents before reserving a writer.
        jobs = []
        for job in state['jobs'].values():
            if job['id']==jid or db.execute('SELECT 1 FROM jobs WHERE id=?',(job['id'],)).fetchone():
                continue
            jobs.append((job['id'],pid,job['kind'],job['status'],job.get('owner_id'),job.get('lease_until'),
                         int(job.get('raw_available',False)),encode(job)))
        revisions = list(pending_revisions(pid,state['revisions'].get(pid,())))
        project_update = (project['version'],encode(project),pid) if revisions else None
        receipts = [(pid,key.partition(':')[2],value,time.time()) for key,value in state['requests'].pending.items()]
        return stamp, encode(workbench), encode(changes), jobs, revisions, project_update, receipts


def _commit(store, pid, jid, prepared):
    from .maintenance import active
    stamp, workbench, changes, jobs, revisions, project_update, receipts = prepared
    with store._short_write() as db:
        if active(store.root) or _signature(db,pid,jid) != stamp:
            return False
        db.executemany('INSERT INTO revisions(project_id,version,reason,snapshot) VALUES(?,?,?,?)',revisions)
        if project_update:
            db.execute('UPDATE projects SET version=?,document=? WHERE id=?',project_update)
        db.executemany('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?)',jobs)
        db.executemany('INSERT INTO request_receipts VALUES(?,?,?,?)',receipts)
        if changes != '{}':
            db.execute('UPDATE jobs SET document=json_patch(document,?) WHERE id=?',(changes,jid))
        db.execute("UPDATE meta SET value=? WHERE key='workbench'",(workbench,))
    return True


def sweep(engine, *, should_stop=lambda:False):
    """Inspect only enrolled IDs. Revalidate optimistically and commit each result atomically."""
    store = engine.store
    with store.read_context():
        row = store.connection.execute("SELECT json_extract(value,?) FROM meta WHERE key='workbench'",
                                      ('$.' + PENDING,)).fetchone()
    pending = json.loads(row[0]) if row and row[0] else {}
    changed = False
    for jid, pid in pending.items():
        if should_stop():break
        try:
            prepared = _prepare(engine,pid,jid)
            if prepared and not should_stop() and _commit(store,pid,jid,prepared):
                changed = True
        except Exception as exc:
            # Preserve this pending entry for the next sweep without starving
            # independent projects. Do not log raw or credential-bearing text.
            logging.getLogger('r52.worker').error('response repair job=%s exception=%s',jid,type(exc).__name__)
    return changed
