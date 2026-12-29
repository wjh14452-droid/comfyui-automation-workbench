"""Opt-in acceptance run for a confirmed production draft.

A dispatch is a unit, including every ID selected by the ordinary scheduler.
Episodes are published atomically. A bounded repair can preserve validated
segments from a private receipt; all other content is checked again before save.
"""
from time import time as _retry_clock

POLICY='complete_batch_once_v1'
RETRY_PENDING=object()


def owns(workbench, job):
    return any(f.get('batch_policy') == POLICY and f['project_id'] == job['project_id']
               and (job['id'] == f.get('job_id') or job['id'] in (f.get('job_ids') or ()))
               for f in (workbench.get('auto_flows') or {}).values())


def require_complete(job, result):
    """Run on a private publication candidate, before any project checkpoint."""
    for label, coverage in (
        ('视频提示词', job.get('expansion_coverage')),
        ('图片提示词', result.get('prompt_coverage')),
        ('场次关系', result.get('relationship_coverage')),
        ('道具', job.get('evidence_coverage')),
        ('资产目录', job.get('catalog_coverage')),
    ):
        if not coverage:
            continue
        if label=='资产目录' and job.get('catalog_reconcile'):
            # A scene can be staged only when its dependencies were validated
            # as a unit. Rejected scenes stay pending in planning_staging.
            from .continuous_text import enabled
            proof=result.get('catalog_gap_resolution') or {}
            if (enabled(job) and job['request'].get('catalog_gap_scene_policy')=='scene_atomic_v1'
                    and proof.get('ready_scenes') and coverage.get('resolved_count')
                    and not coverage.get('error_count')):
                continue
        missing = (coverage.get('missing_segment_ids') or coverage.get('stale_segment_ids')
                   or coverage.get('missing_episode_ids') or coverage.get('missing_asset_ids'))
        # A full page of an oversized scene has a subsequent scheduled page.
        if (missing or coverage.get('error_count') or (not result.get('catalog_gap_page')
                and (coverage.get('pending_count') or coverage.get('complete') is False))):
            msg = missing or coverage.get('issues') or (result.get('catalog_gap_resolution') or {}).get('rejected')
            raise ValueError(f'{label}本批未完整通过，未写入项目。{str(msg or "")[:1000]}')
    if job.get('kind') == 'plan_rel_batch':
        scope=set(job.get('batch_episode_ids') or ())
        if scope and scope != set(result.get('source_versions') or {}):
            raise ValueError('场次关系未完整交付本批集数。')
        # A precise missing upstream reference is valid only as a complete
        # declaration. Never publish a rejected or missing scene as a success.
        if job.get('unresolved_validation'):
            raise ValueError('场次绑定未完整通过。'+str(job['unresolved_validation'])[:800])
    if job.get('kind') == 'video_prompts':
        if set(job.get('segment_ids') or ()) != set((job.get('expansion_coverage') or {}).get('applied_segment_ids', ())):
            raise ValueError('本批视频提示词未覆盖指定段。')


def _eligible(auto, project, source):
    from .transient_retry import temporary_service_error, interrupted_response
    from .response_repair import provider_blocked
    if (source.get('published') or source.get('batch_retry_of') or source.get('batch_retry_id')
            or source.get('status') not in ('FAILED','UNKNOWN')
            or source.get('response_repair_blocked') or provider_blocked(source)):
        return False
    diagnostic=(source.get('artifacts') or {}).get('diagnostic') or {}
    sent_bad_result = (source['status']=='FAILED' and source.get('stage')=='response_format')
    if not (sent_bad_result or temporary_service_error(diagnostic) or interrupted_response(diagnostic)
            or (source['status']=='FAILED' and diagnostic.get('category') in ('connection_error','timeout','catalog_repetition'))):
        return False
    profile=auto.engine.provider.profile()
    identity=source.get('provider_identity') or {}
    matches=getattr(auto.engine.provider,'matches_frozen_identity',None)
    if not identity or (any(profile.get(k)!=v for k,v in identity.items()) and not (matches and matches(identity,profile))):
        return False
    if source['kind']=='storyboard':
        return auto.engine._storyboard_publishable(project,source)
    if source['kind']=='video_prompts':
        from .storyboard_expansion import inputs_current
        return inputs_current(project,source)
    return project['version']==source.get('base_version')


def _recheck_stopped_prompts(auto,flow,project,live):
    """A plain resume can use full receipts. Never authorize another dispatch here."""
    from .maintenance import require_writable
    from . import storyboard_expansion as sp
    from . import text_completion
    jobs=[auto.store.state['jobs'].get(jid) for jid in live]
    draft=project.get('draft') or {}
    if (not jobs or not draft.get('confirmed') or draft.get('source_stale')
            or any(not j or j.get('project_id')!=project.get('id')
                   or j.get('kind')!='video_prompts' or not independent_stop(flow,j) for j in jobs)):
        return False
    require_writable(auto.store.root)
    recovered=[]
    for job in jobs:
        if job.get('status')=='FAILED' and recover_expansion_pair(auto,flow,project,job):
            recovered.append(job['id'])
    if not recovered:return False
    pending=[j for j in jobs if j['id'] not in recovered]
    flow.update(job_id=None,job_ids=[j['id'] for j in pending],version=project['version'])
    missing=sp.scheduled_missing_segments(project,auto.engine)
    flow['index']=len(project['episodes'])-len(missing)
    if pending:
        flow.update(batch_stopped_job_id=pending[0]['id'],error=stop_notice(flow,pending))
    else:
        flow.pop('batch_stopped_job_id',None)
        flow.update(status='ACTIVE',error=None)
        if not missing:text_completion.handoff(project,auto.engine,flow,expansion_missing={})
    return True


def restart(auto,flow,project,unknown_id=None,*,retry_failed=True):
    """Explicit restart after a stopped batch. Rebuild from accepted checkpoints only."""
    from .store import FlowError
    from .maintenance import require_writable
    jid=flow.get('batch_stopped_job_id')
    if flow.get('batch_policy')!=POLICY or not jid:return False
    if flow.get('status')!='PAUSED' or flow.get('stage') not in ('plan','asset_prompts','storyboard','video_prompts'):return False
    jobs=auto.store.state['jobs']
    live=list(dict.fromkeys(([flow['job_id']] if flow.get('job_id') else [])+flow.get('job_ids',[])))
    parallel=flow['stage'] in ('storyboard','video_prompts')
    if parallel and flow.get('episode_pipeline') and not unknown_id and jid in live:
        from .episode_pipeline import resume_verified
        if resume_verified(auto,flow,project,live,jid):return True
    if (flow['stage']=='video_prompts' and not unknown_id
            and jid in live and _recheck_stopped_prompts(auto,flow,project,live)):
        return True
    if parallel:
        # A charge confirmation belongs to one receipt, not all failed siblings.
        # Older versions recorded it but left the run waiting for unrelated failures.
        if unknown_id:
            if unknown_id not in live or (jobs.get(unknown_id) or {}).get('status')!='UNKNOWN':
                raise FlowError('AUTO_RETRY_TARGET_CHANGED','待确认的任务已变化，请刷新。',409)
            jid=unknown_id
        elif not retry_failed:
            accepted=set(flow.get('unknown_retry_approved_ids',()))
            jid=next((k for k in live if k in accepted and (jobs.get(k) or {}).get('status')=='UNKNOWN'),None)
            if jid is None:
                raise FlowError('AUTO_RETRY_CONFIRM_REQUIRED','未授权重发。请按集确认未决请求，或选择重新生成失败任务。',409)
            unknown_id=jid
        elif (jobs.get(jid) or {}).get('status')=='UNKNOWN':
            jid=next((k for k in live if (jobs.get(k) or {}).get('status')=='FAILED' and independent_stop(flow,jobs[k])),jid)
        if (jobs.get(jid) or {}).get('kind')!=flow['stage']:
            kind=(jobs.get(jid) or {}).get('kind')
            if not flow.get('episode_pipeline') or kind not in ('storyboard','video_prompts'):
                raise FlowError('BATCH_NOT_RESTARTABLE','当前任务与暂停阶段不一致。',409)
    source=jobs.get(jid)
    if (not source or source.get('project_id')!=project['id'] or jid not in live
            or source.get('status') not in ('FAILED','UNKNOWN') or source.get('published')
            or any((auto.store.state['jobs'].get(k)or{}).get('status') in ('QUEUED','RUNNING') for k in live)):
        raise FlowError('BATCH_NOT_RESTARTABLE','该批状态已改变，不能重复启动。',409)
    if unknown_id is not None and (unknown_id!=jid or source['status']!='UNKNOWN'):
        raise FlowError('AUTO_RETRY_TARGET_CHANGED','本次确认与待重发任务不一致，请刷新。',409)
    if source.get('status')=='UNKNOWN' and unknown_id!=jid:
        raise FlowError('AUTO_JOB_UNRESOLVED','请求的计费状态未知，请确认当前任务后重发。',409)
    if not project.get('draft',{}).get('confirmed') or project['draft'].get('source_stale'):
        raise FlowError('INPUT_CHANGED','制作稿已变更，请先核对原文。',409)
    if parallel and auto._episode_job_applied(project,source):
        raise FlowError('BATCH_SCOPE_MOVED','该集已保存，跳过重复提交。',409)
    if parallel or source['base_version']!=project['version']:
        # Already-dispatched siblings may have legitimately saved after this
        # failure. Their publication never authorizes a changed target.
        from .storyboard_expansion import inputs_current
        same_target=((source['kind']=='storyboard' and auto.engine._storyboard_publishable(project,source))
                    or (source['kind']=='video_prompts' and inputs_current(project,source)))
        if not same_target:
            raise FlowError('INPUT_CHANGED','项目版本已变化，请重新核对该批范围。',409)
    require_writable(auto.store.root)
    if source['kind']=='plan_catalog' and not source.get('catalog_reconcile') and not source['request'].get('catalog_wardrobe_finalize') and not source['request'].get('catalog_prop_review'):
        expected=source.get('batch_episode_ids') or []
        staged=((project.get('planning_staging') or {}).get('frozen') or {}).get('source_versions',{})
        if any(e in staged for e in expected):raise FlowError('BATCH_SCOPE_MOVED','已有通过的集数，拒绝重复发送。',409)
        if expected:flow['catalog_batch_size']=len(expected)
    # A distinct token prevents the idempotency layer from returning a failed job.
    flow['retry_count']=flow.get('retry_count',0)+1
    if source['status']=='UNKNOWN':
        flow.setdefault('retry_authorizations',[]).append(dict(source_job_id=jid,
            kind=source['kind'],episode_id=source.get('episode_id'),one_dispatch=True,
            accepted_duplicate_charge=True,created_at=_retry_clock(),project_version=project['version']))
    for k in ('batch_stopped_job_id','manual_catalog_repair_source_id','auto_relationship_source_job_id',
              'auto_prop_source_job_id','auto_prompt_source_job_id','storyboard_input_sha256'):
        flow.pop(k,None)
    # A user restart authorizes this stopped episode only. Keep parallel jobs'
    # original retry counters and unknown-charge protections intact.
    others=[k for k in live if k!=jid] if parallel else []
    if parallel:
        eid=source['episode_id']
        if source['kind']=='storyboard':
            flow.setdefault('board_restart_sources',{})[eid]=jid
        flow.get('storyboard_stopped_episodes',{}).pop(eid,None)
        for key in ('unknown_retry_approved_ids','failed_retry_approved_ids'):
            if key in flow:flow[key]=[k for k in flow[key] if k in others]
        if source['kind']=='video_prompts':
            flow['video_prompt_seen_episodes']=[e for e in flow.get('video_prompt_seen_episodes',[]) if e!=eid]
            for key in ('auto_expansion_repairs','auto_expansion_sources','expansion_deferred'):
                flow.get(key,{}).pop(eid,None)
    flow.update(status='ACTIVE',version=project['version'],job_id=None,job_ids=others,accepted_results=0,error=None)
    return True


def _defer_transport(flow, failed):
    """Reuse the scheduler's persisted wake-up time. No sleeping inside the worker."""
    from .transient_retry import RETRY_DELAY_SECONDS, temporary_service_error
    now=_retry_clock()
    pending=changed=False
    for src in failed:
        info=(src.get('artifacts') or {}).get('diagnostic') or {}
        if info.get('category') not in ('incomplete_stream','connection_error','timeout') and not temporary_service_error(info):
            continue
        contract=(src.get('request') or {}).get('catalog_task_contract') or {}
        delay=contract.get('transport_retry_delay_seconds',RETRY_DELAY_SECONDS)
        deadlines=flow.setdefault('service_retry_deadlines',{})
        jid=src['id']
        if jid not in deadlines:
            deadlines[jid]=(src.get('finished_at') or now)+delay
            changed=True
        if now<deadlines[jid]:pending=True
    if pending:return True if changed else RETRY_PENDING
    for src in failed:flow.get('service_retry_deadlines',{}).pop(src['id'],None)
    return False


def _withdraw_legacy_split(auto,flow,project,ids):
    """Undo a superseded Agent's partial publication after a hard batch stop.

    Handle only the original, provably unchanged project with the extra rows
    confined to that batch. Keep the audit receipts and all earlier batches.
    """
    import json
    source_id=flow.get('batch_stopped_job_id')
    if not source_id or flow.get('status')!='ACTIVE' or source_id in ids or flow.get('plan_phase')!='relationships':
        return False
    store=auto.store
    if any((store.state['jobs'].get(k) or {}).get('status') in ('RUNNING','QUEUED') for k in ids):
        return RETRY_PENDING
    def pause():
        flow.update(status='PAUSED',error='检测到旧恢复流程拆分了未通过的批次。项目已变化，保留现场，不再派发。')
        return True
    rec=store.connection.execute("select document from jobs where id=? and project_id=? and kind='plan_rel_batch' and status='FAILED'",
                                 (source_id,project['id'])).fetchone()
    if not rec:return pause()
    origin=json.loads(rec[0])
    scope=set(origin.get('batch_episode_ids') or [])
    original=origin.get('input_snapshot') or {}
    before=original.get('planning_staging') or {}
    now=project.get('planning_staging') or {}
    if (not scope or not before or not now or origin.get('published') or origin.get('batch_policy')!=POLICY
            or not origin.get('batch_retry_of') or set(original)!=set(project)
            or any(original[k]!=project[k] for k in original if k not in ('version','planning_staging'))
            or any(now.get(k)!=before.get(k) for k in set(now)|set(before) if k!='batches')):return pause()
    n=len(before['batches'])
    extra=now['batches'][n:]
    if (before['batches']!=now['batches'][:n] or not extra or extra[0].get('source_job_id')!=source_id
            or not set(extra[0]['source_versions'])<scope
            or any(b.get('source_job_id') not in {*ids,source_id} or not set(b['source_versions'])<=scope
                   for b in extra)):return pause()
    for jid in ids:
        child=store.state['jobs'].get(jid) or {}
        if child.get('kind')!='plan_rel_batch' or not set(child.get('batch_episode_ids') or [])<=scope:return pause()
    from .maintenance import require_writable
    require_writable(store.root)
    store.checkpoint(project,'withdraw_legacy_partial:'+source_id)
    now['batches']=now['batches'][:n]
    flow.setdefault('withdrawn_partial_batches',{})[source_id]=dict(episode_ids=sorted(scope),
        withdrawn_jobs=list(ids),previous_version=original['version'],at_version=project['version'])
    for field in ('batch_stopped_job_id','relationship_repair_pending_ids','relationship_retry_batch_size',
                  'auto_relationship_source_job_id','auto_relationship_recoveries'):
        flow.pop(field,None)
    flow.update(job_id=None,job_ids=[],error=None,version=project['version'],
                retry_count=flow.get('retry_count',0)+1,relationship_batch_size=len(scope))
    return True


def exhausted_board(flow,job):
    # Only a completed, rejected episode is independent. Never reinterpret
    # an unknown charge, an interface failure or changed input as a content error.
    return bool(flow.get('batch_policy')==POLICY and flow.get('stage')=='storyboard'
            and job.get('kind')=='storyboard' and job.get('episode_id')
            and job.get('status')=='FAILED' and job.get('stage')=='response_format'
            and job.get('batch_retry_of') and job.get('raw') and not job.get('published')
            and not job.get('response_repair_blocked'))


def independent_stop(flow,job):
    """A failed full retry reserves just its episode. Never admit a third dispatch."""
    if exhausted_board(flow,job):
        return True
    stage=flow.get('stage')
    if (flow.get('batch_policy')!=POLICY or stage not in ('storyboard','video_prompts')
            or job.get('kind')!=stage or not job.get('episode_id')
            or not (job.get('batch_retry_of') or (flow.get('confirm_unknown_retries') and job.get('status')=='UNKNOWN'))
            or job.get('published') or job.get('response_repair_blocked') or (job.get('request') or {}).get('patch_contract')):
        return False
    if stage=='video_prompts' and job.get('status')=='FAILED' and job.get('stage')=='response_format':
        return bool(job.get('raw') and job.get('segment_ids'))
    diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
    return bool(job.get('status')=='UNKNOWN' and diagnostic.get('category') in
                ('connection_error','timeout','incomplete_stream') and
                diagnostic.get('http_status') in (None,200) and not diagnostic.get('refusal'))


def stopped_board_ids(flow, db=None):
    """A resume may have released a slot just before an outage paused dispatch."""
    if (not flow or flow.get('stage')!='storyboard' or flow.get('status')!='PAUSED'
            or flow.get('batch_policy')!=POLICY or not flow.get('batch_stopped_job_id')):
        return []
    ids=set((flow.get('whole_batch_retries') or {}).values())
    ids.update((flow.get('storyboard_stopped_episodes') or {}).values())
    ids.update((flow.get('board_restart_sources') or {}).values())
    ids.update(a.get('replacement_id') for a in flow.get('retry_authorizations',())
               if a.get('kind')=='storyboard')
    ids.difference_update([None,flow.get('job_id'),*flow.get('job_ids',())])
    if not ids or db is None:return sorted(ids)
    # No snapshots for past successes. Only read terminal jobs of this flow.
    import json
    return [r[0] for r in db.execute(
        "SELECT id FROM jobs WHERE project_id=? AND kind='storyboard' AND status IN ('FAILED','UNKNOWN') "
        "AND id IN (SELECT value FROM json_each(?)) ORDER BY rowid",
        (flow['project_id'],json.dumps(sorted(ids))))]


def restore_stopped_boards(flow, project, jobs):
    """Reconcile the unresolved episode set with same-run receipts, without dispatch."""
    from .text_completion import needs_board
    if not project.get('episodes') or 'storyboards' not in project:return []
    candidates=stopped_board_ids(flow)
    if not candidates:return []
    represented={jobs[jid].get('episode_id') for jid in [flow.get('job_id'),*flow.get('job_ids',())]
                 if jid in jobs}
    missing={e['id'] for e in project['episodes'] if e['id'] not in represented and needs_board(project,e['id'])}
    latest={}
    for jid in candidates:
        job=jobs.get(jid) or {}
        eid=job.get('episode_id')
        if (eid not in missing or job.get('project_id')!=flow['project_id']
                or not str(job.get('request_id','')).startswith('auto:'+flow['id']+':')
                or not independent_stop(flow,job)):
            continue
        stamp=(job.get('created_at') or 0,jid)
        if eid not in latest or latest[eid]<stamp:latest[eid]=stamp
    restored=[]
    for eid,(_,jid) in sorted(latest.items()):
        flow.setdefault('job_ids',[]).append(jid)
        flow.setdefault('storyboard_stopped_episodes',{})[eid]=jid
        restored.append(jid)
    if restored:
        flow['error']=stop_notice(flow,[jobs.get(j) for j in flow['job_ids']]) or flow.get('error')
    return restored


def stop_notice(flow,jobs):
    """Recompute the pending scopes without disclosing prompts or discarding receipts."""
    unknown=[];confirmed=[];failed=[];scoped=[]
    accepted=set(flow.get('unknown_retry_approved_ids') or ())
    for j in jobs:
        if not j or not independent_stop(flow,j):continue
        if j.get('status')=='UNKNOWN':
            (confirmed if j['id'] in accepted else unknown).append(j['episode_id'])
        elif j.get('kind')=='video_prompts' and j.get('expansion_repair_source_id'):
            missing=(j.get('expansion_coverage') or {}).get('missing_segment_ids',[])
            label=j['episode_id']
            if missing:
                label+='（'+'、'.join(str(s) for s in missing[:4])+('等' if len(missing)>4 else '')+'）'
            scoped.append(label)
        else:
            failed.append(j['episode_id'])
    notes=[]
    if scoped:notes.append('、'.join(scoped)+' 局部返修后仍有缺项或冲突，已保存原回执，未重复发送。')
    if unknown:notes.append('、'.join(unknown)+' 连接中断，结果及计费待确认，未再次发送。')
    if confirmed:notes.append('、'.join(confirmed)+' 已确认重发，点「恢复流程」仅接续已确认的任务。')
    if failed:
        from .continuous_text import enabled
        text=' 已自动切换方案，仍有未解决的错误。原回执已保留。' if enabled(flow) else ' 整批重发一次仍未通过，原回执已保留。'
        notes.append('、'.join(failed)+text)
    return ' '.join(notes)


def _stage_feedback(job):
    """Return only fixed instructions and in-scope identifiers, never model prose."""
    import re
    if job.get('status')!='FAILED' or job.get('stage')!='response_format' or not job.get('raw'):
        return ''
    kind=job.get('kind')
    req=job.get('request') or {}
    payload=req.get('payload') or {}
    err=str(job.get('error') or '')[:4000]
    details=[]
    if kind=='plan_rel_batch' and 'RETURN_REFERENCE' in err:
        scope={s['episode_id'] for s in payload.get('confirmed_sources',[]) if s.get('episode_id')}
        bad=sorted(set(re.findall(r'\bEP[0-9]{1,6}\b',err)) & scope)
        details.append(('、'.join(bad)+' ' if bad else '')+
            'return_to只能引用本集已列出的前场scene_id，跨集接戏或本集不存在对应前场时填null。保留地点与原文范围。')
    if kind=='plan_catalog':
        if req.get('catalog_prop_review'):
            if '道具' in err:
                details.append('核准候选道具编号、数量及本次要求的筛选理由，勿重复引用。')
        issues=[i for i in (job.get('catalog_validation') or {}).get('issues',[]) if isinstance(i,dict)]
        gaps=payload.get('gap_targets')
        if gaps:
            failed={str(i.get('gap_id','')) for i in issues}
            failed.update(re.findall(r'GAP_[0-9a-f]{20}\b',err))
            ids=[t['gap_id'] for t in gaps if t.get('gap_id') in failed and re.fullmatch(r'GAP_[0-9a-f]{20}',t['gap_id'])]
            if ids or issues:
                details.append(('复核 '+'、'.join(ids)+'。' if ids else '')+
                    '每个缺项各交一次，证据仅选本项发放的原文键。实际缺失的出镜造型、身份或地点必须解决。'
                    '本轮新增的编号须有一处 added 证明，同批后续可按依据 reuse。not_required 和 unresolved 的 asset_ids 须为空。')
                for item in issues:
                    gid=str(item.get('gap_id') or '')
                    if gid not in ids:continue
                    message=str(item.get('message') or '')
                    if '需要出镜参考' in message:
                        details.append(gid+' 同时列出人物和本人的造型或有效共享造型。')
                    elif '不得绑定资产编号' in message:
                        details.append(gid+' 资产编号与所选处理结果矛盾，按本场依据核对。')
                    elif '原文编号不属于' in message:
                        details.append(gid+' 只选本项 allowed_evidence_ids 的段落，不可跨场借用。')
        elif issues:
            sources={s['episode_id']+':'+b['id'] for s in payload.get('confirmed_sources',[])
                     for b in s.get('draft',{}).get('blocks',[]) if b.get('id')}
            for code,advice in (
                ('UNLINKED_SOURCE_SPEAKER','按发言原文核准本句说话人，区分同名者、群体和个人，不把被提名者当说话人。'),
                ('MISSING_LOOK','按原文核对实际出镜人物的归属造型或已许可共享造型，先复用，不提前补全剧阶段装。'),
                ('MISSING_LOCATION_SCOPE','核对本集地点的内外景与适用范围，能复用则只在本批允许范围内增补。')):
                rows=[i for i in issues if i.get('code')==code]
                if rows:
                    refs=list(dict.fromkeys(k for i in rows for k in i.get('source_evidence_ids',[]) or []
                        if isinstance(k,str) and k in sources and re.fullmatch(r'EP\d{1,6}:P\d{1,12}',k)))
                    details.append(advice+' '.join(refs[:24]))
            if '编号重复' in err:details.append('新编号从已发放的起点顺延，避开保留编号，本批内唯一。')
    elif kind=='plan_rel_batch':
        allowed=payload.get('look_options_by_person') or {}
        people=sorted(set(re.findall(r'\bCHR_[A-Za-z0-9_]{1,48}\b',err)) & set(allowed))
        episodes={s.get('episode_id') for s in payload.get('confirmed_sources',[])}
        scenes=sorted(s for s in set(re.findall(r'EP\d{1,6}_S(?:C)?\d{1,6}',err)) if s.split('_')[0] in episodes)
        if any(s in err for s in ('look_refs','LOOK_REQUIRED','造型不存在')):
            details.append(' '.join(scenes+people)+' 只选 look_options_by_person 中属于本人的可用编号，逐字照抄。'
                           '实际出镜却无可用造型要按缺项约定报告，不造编号，不把画外或被提名者补成出镜。')
        elif scenes:
            details.append(' '.join(scenes)+' 逐场核对本批原稿边界、地点和人物范围，保持时间顺序。')
    elif kind in ('asset_prompts','video_prompts'):
        video=kind=='video_prompts'
        allowed=set(job.get('segment_ids' if video else 'asset_ids') or ())
        coverage=job.get('expansion_coverage') or {}
        missing={str(i.get('segment_id')) for i in coverage.get('issues',[]) if isinstance(i,dict)}
        missing.update(coverage.get('missing_segment_ids') or ())
        missing.update(re.findall(r'[A-Za-z0-9_]{3,90}',err))
        ids=sorted(k for k in allowed & missing if re.fullmatch(r'[A-Za-z0-9_]{3,90}',k))
        if ids:
            details.append(' '.join(ids[:32])+(' 核对本段每镜的出镜绑定、原字归属和英文动作，保持全部既定镜号和切点。'
                if video else ' 按指定资产的编号逐一补全本次要求的设计描述。'))
    if not details and str(job.get('raw') or '').strip().endswith('}'):
        rule={
            'plan_catalog':'按本次发放的目录字段完整返回，核对新增编号、引用归属和本批原文范围。',
            'plan_props':'逐一核准入选道具编号、数量与本次要求的理由，勿重复引用。',
            'plan_rel_batch':'逐场核准本批原稿边界、出镜者、地点和造型编号，保持集数和场次顺序。',
            'asset_prompts':'仅用本批指定的资产编号，各交一条完整设计描述。',
            'video_prompts':'逐段逐镜检查本次发放的镜号、出镜绑定和原字范围，返回全部必填字段。',
        }.get(kind)
        if rule:details.append(rule)
    if not details:return ''
    return '本批重新完整交付，保留本次全部范围。上次需修正 '+' '.join(details)


def _consume_confirmation(flow,job):
    """A user-approved replacement is itself the one paid repeat for this scope."""
    for grant in reversed(flow.get('retry_authorizations',())):
        if (not grant.get('one_dispatch') or grant.get('kind')!=job.get('kind')
                or grant.get('episode_id')!=job.get('episode_id') or grant['source_job_id']==job.get('id')
                or not str(job.get('request_id','')).startswith('auto:'+flow['id']+':')
                or (job.get('created_at') or 0)<grant['created_at']):
            continue
        if 'replacement_id' not in grant:grant['replacement_id']=job['id']
        if grant['replacement_id']==job['id']:
            job['batch_retry_of']=grant['source_job_id']
            job['accepted_duplicate_charge']=True
        return


def _apply_feedback(auto,src,request):
    from .storyboard_retry import correction
    if request.get('catalog_wardrobe_finalize'):
        if src.get('status')!='FAILED' or src.get('stage')!='response_format':return True
        from .catalog_wardrobe_retry import feedback,apply_feedback
        from .wardrobe_scene_slots import problem_text
        from .input_budget import input_budget,input_cost,known_input
        issue=(src.get('artifacts') or {}).get('wardrobe_wire_issue')
        if problem_text(issue):
            request['_wardrobe_wire_issue']=dict(issue)
        elif issues:=feedback(src):
            apply_feedback(request,src,issues)
        else:return True
        capacity=auto.engine._input_capacity()
        return not known_input(capacity) or input_cost(request,capacity)<=input_budget(capacity)
    note=correction(src,engine=getattr(auto,'engine',None)) if src['kind']=='storyboard' else _stage_feedback(src)
    if note:request['system']=request.get('system','')+'\n'+note
    return True



def recover_expansion_pair(auto, flow, project, job):
    """Reconcile just this retry chain, privately. Publish once, after every segment passes."""
    import json
    from . import storyboard_expansion as sp
    from .response_repair import provider_blocked
    if (job.get('kind')!='video_prompts' or job.get('project_id')!=project['id']
            or job.get('published') or job.get('stage')!='response_format'
            or job.get('status')!='FAILED' or not job.get('raw') or provider_blocked(job)
            or job.get('response_repair_blocked') or not (job.get('batch_retry_of') or flow.get('episode_pipeline'))
            or not sp.inputs_current(project,job)):
        return False
    eid=job['episode_id']
    ids=list(job['segment_ids'])
    board=project['storyboards'][eid]
    missing=set(sp.missing_segments(project,eid))
    remaining=[sid for sid in ids if sid in missing]
    if not remaining:return sp.job_applied(project,job)
    parent_row=auto.store.connection.execute(
        "SELECT document FROM jobs WHERE id=? AND project_id=? AND kind='video_prompts' AND status='FAILED'",
        (job.get('batch_retry_of'),project['id'])).fetchone()
    sources=[]
    if parent_row:
        original=json.loads(parent_row[0])
        if (original.get('batch_retry_id')==job['id'] and original.get('stage')=='response_format'
                and not original.get('published') and original.get('episode_id')==eid
                and original.get('segment_ids')==ids and not provider_blocked(original)
                and not original.get('response_repair_blocked') and original.get('raw')
                and original.get('expansion_input_sha256')==job.get('expansion_input_sha256')):
            sources.append(original)
    sources.append(job)
    if len(sources)==2 and job.get('expansion_repair_source_id')==sources[0]['id']:
        # A verified scoped response carries the original locked neighbours.
        # Respect its specific correction even if a newer parser can also
        # interpret the older wording. Fall back to the original for gaps.
        sources.reverse()
    saved=dict(board.get('prompt_expansion') or {})
    candidate={**project,'storyboards':{**project['storyboards'],eid:{**board,'prompt_expansion':saved}}}
    for source in sources:
        try:
            validated=sp.revalidate_expansion_receipt(candidate,source,remaining)
            if not validated:continue
            applied=sp.apply(candidate,source,validated)
        except (KeyError,TypeError,AttributeError,ValueError,IndexError):
            return False
        remaining=[sid for sid in remaining if sid not in applied]
        if not remaining:break
    if remaining or not sp.job_applied(candidate,job):return False
    auto.store.checkpoint(project,'job_result:video_prompts')
    board['prompt_expansion']=saved
    flow.setdefault('verified_expansion_chains',{})[eid]=[src['id'] for src in sources]
    flow['version']=project['version']
    return True


def narrow_prompt_retry(project,source,retry):
    from .storyboard_expansion import scoped_expansion_retry
    try:
        request=scoped_expansion_retry(project,source)
    except (ValueError,TypeError,KeyError,AttributeError,IndexError):
        return False
    if not request:return False
    for k in ('_transport_options','_provider_identity'):
        if k in retry['request']:request[k]=retry['request'][k]
    retry['request']=request
    retry['expansion_repair_source_id']=source['id']
    return True

def advance(auto,flow,project,ids):
    """Intercept a failure before service, partial and patch retry paths compete."""
    from .maintenance import require_writable
    from .transient_retry import copy_request_job
    store=auto.store
    from . import continuous_text
    if continuous_text.enabled(flow):
        return continuous_text.advance(auto,flow,project,ids)
    if flow.get('batch_stopped_job_id'):
        changed=_withdraw_legacy_split(auto,flow,project,ids)
        if changed:return changed
    failed=[]
    for jid in ids:
        job=store.state['jobs'].get(jid)
        if not job or job.get('project_id')!=project['id']:
            flow.update(status='PAUSED',error='整批任务归属不明，已停止发送。')
            return True
        if flow.get('retry_authorizations'):_consume_confirmation(flow,job)
        if job['status'] in ('QUEUED','RUNNING') or (job['status']=='SUCCEEDED' and job.get('published')):
            continue
        if independent_stop(flow,job) and job['episode_id'] in {e['id'] for e in project.get('episodes',())}:
            from .response_repair import provider_blocked
            if job['kind']=='storyboard':
                valid=auto._storyboard_job_applied(project,job) or auto.engine._storyboard_publishable(project,job)
            else:
                from .storyboard_expansion import inputs_current
                valid=auto._episode_job_applied(project,job) or inputs_current(project,job)
            if valid and not provider_blocked(job):
                continue  # Reserve only this episode; the scheduler checks for repeated outages.
        failed.append(job)
    if not failed:
        return False
    for src in failed:
        if src.get('status')=='UNKNOWN' and flow.get('confirm_unknown_retries'):
            flow.update(status='PAUSED',version=project['version'],batch_stopped_job_id=src['id'],
                        error='请求结果待确认，可能已计费。原回执已保留，未自动重发。')
            return True
        if not _eligible(auto,project,src):
            why='整批重发一次后仍未通过' if src.get('batch_retry_of') else '当前失败不适用自动重发'
            eps=src.get('batch_episode_ids') or []
            scope=src.get('episode_id') or '、'.join(eps[:4]) or src['kind']
            if len(eps)>4:scope+='等'+str(len(eps))+'集'
            q=src.get('request') or {}
            if q.get('catalog_wardrobe_finalize'):scope='全剧服装规划'
            elif q.get('catalog_prop_review'):scope='全剧道具核对'
            flow.update(status='PAUSED',version=project['version'],batch_stopped_job_id=src['id'],
                        error=f"{scope} {why}，已停止后续请求。{src.get('error') or src.get('stage') or ''}")
            return True
    deferred=_defer_transport(flow,failed)
    if deferred:return deferred
    require_writable(store.root)
    for src in failed:
        parent=src['id']
        rid='auto:'+flow['id']+':repeat-batch:'+parent
        key=project['id']+':'+rid
        if key in store.state['requests']:
            flow.update(status='PAUSED',error='该批已安排过一次重发，不再重复提交。')
            return True
        retry=copy_request_job(src,rid)
        retry.update(batch_retry_of=parent, batch_policy=POLICY)
        if src['status']=='UNKNOWN':
            retry['accepted_duplicate_charge']=True
        # A whole-episode commit does not require a whole-episode rewrite.
        # Keep the original request for invalid/empty envelopes without a safe scope.
        from .storyboard_retry import scoped_retry
        try:
            patch=scoped_retry(src)
        except (ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError,OverflowError):
            patch=None
        if patch:
            retry.update(request=patch,auto_repair_of_job_id=parent,
                         require_bounded_storyboard_repair=True)
        elif src['kind']=='video_prompts' and narrow_prompt_retry(project,src,retry):
            pass  # Original acceptance scope, just the failing shots on the wire.
        elif not _apply_feedback(auto,src,retry['request']):
            flow.update(status='PAUSED',version=project['version'],batch_stopped_job_id=parent,
                        error='服装修复输入超过接口容量，已保留原回执，未发送。')
            return True
        new_id=retry['id']
        src['batch_retry_id']=new_id
        store.state['jobs'][new_id]=retry
        store.state['requests'][key]=new_id
        if flow.get('job_id')==parent:flow['job_id']=new_id
        if 'job_ids' in flow:
            flow['job_ids']=[new_id if j==parent else j for j in flow['job_ids']]
        flow.setdefault('whole_batch_retries',{})[parent]=new_id
        flow.update(error=None)
    return True
