"""Dispatch one unit of work. A submitted job is consumed on a later tick.

The host owns the project transaction. Request identity and accounting remain in Engine.
"""
import copy
import hashlib

from . import assets
from .input_budget import active_capacity, input_budget as capacity_budget, input_cost, known_input
from .prop_ranking_input import ranking_key, selection_current
from .snapshot_copy import copy_data
from .store import FlowError


def _measure_batch(self, project, remaining, limit, capacity, build):
    from .planning_batches import next_batch
    from .prepared_planning import stamp

    state = stamp(self.engine, project) if known_input(capacity) else None
    candidates = {}

    def candidate(rows):
        request = build(rows)
        candidates[len(rows)] = request
        return request

    selected = next_batch(remaining, limit, capacity, candidate)
    return selected, candidates.get(len(selected)), state


def _submit_budgeted(self, flow, project, body, sources, request, state):
    if request is None:
        self._submit(flow, body)
        return
    from .prepared_planning import offer
    with offer(self.engine, project, body['kind'], body['batch_episode_ids'],
               body.get('catalog_scope_only', False), sources, request, state):
        self._submit(flow, body)


def _schedule_catalog(self, flow, p, body):
    from .flow_planning import catalog_batch_request, planning_sources
    staging=p.get('planning_staging') or {};frozen=staging.get('frozen') or {}
    sources=planning_sources(p)
    remaining=[s for s in sources if s['episode_id'] not in frozen.get('source_versions',{})]
    cap=active_capacity(self.store)
    try:
        from .catalog_continuation import batch_limit
        max_episodes=batch_limit(sources,cap,flow.get('catalog_batch_size'),
                                 split=flow.get('catalog_two_batches',False))
        recovery=staging.get('catalog_continuation')
        if recovery:
            pending=set(recovery['episode_ids'])
            scoped=[row for row in remaining if row['episode_id'] in pending]
            if scoped:remaining=scoped
        draft_stage=copy_data(staging) if known_input(cap) else staging
        selected,request,state=_measure_batch(self,p,remaining,max_episodes,cap,lambda rows:
            catalog_batch_request(self.engine,p,draft_stage,sources,rows,cap,
                                  scoped=len(sources)>len(rows) or bool(recovery)))
        batch=[s['episode_id'] for s in selected]
        body.update(kind='plan_catalog',batch_episode_ids=batch)
        if len(sources)>len(selected) or recovery:body['catalog_scope_only']=True
        binding='\0'.join(batch)
        if recovery:binding+='\0'+recovery['source_job_id']
        body['request_id'] += ':catalog:'+hashlib.sha256(binding.encode()).hexdigest()[:16]
        _submit_budgeted(self,flow,p,body,sources,request,state)
    except ValueError as exc:flow.update(status='PAUSED',error=str(exc)+' 未发送请求。')


def _relationship_limit(flow, capacity):
    """Bound the requested batch and any smaller retry by known provider limits."""
    limits = [8]
    requested = flow.get('relationship_batch_size')
    explicit = type(requested) is int and requested > 0
    if explicit:
        limits.append(requested)
    if not known_input(capacity):
        # Unknown capacity keeps the default single-episode request. A flow
        # with an explicit batch size may opt into at most five full episodes.
        limits.append(5 if explicit else 1)
    output = capacity.get('output_tokens')
    if type(output) is int and output > 0:
        limits.append(max(1, output // 4096))
    retry = flow.get('relationship_retry_batch_size')
    if flow.get('relationship_repair_pending_ids') and type(retry) is int and retry > 0:
        limits.append(retry)
    return min(limits)


def _schedule_relationships(self, flow, p, body):
    affected=self._unresolved_reference_batches(p) if p.get('planning_staging') else []
    # Finish the first pass across all episodes before one
    # combined repair. Do not prioritize one missing kind.
    if affected and not self._missing_relationship_episodes(p):
        from .wardrobe_phase import resolve_before_retry
        if resolve_before_retry(self,flow,p):
            return
        try:self._submit_catalog_reconcile(flow,p,affected)
        except FlowError as exc:flow.update(status='PAUSED',error=str(exc))
        return
    from .flow_planning import planning_sources, relationships_batch_request
    staging=p.get('planning_staging') or {};frozen=staging.get('frozen')
    if not frozen:flow.update(status='PAUSED',error='缺少已冻结资产目录。')
    else:
        sources=planning_sources(p)
        done={eid for batch in staging['batches'] for eid in batch['source_versions']}
        remaining=[s for s in sources if s['episode_id'] not in done]
        pending=flow.get('relationship_repair_pending_ids')
        if pending:
            selected=[s for s in remaining if s['episode_id'] in pending]
            if selected:remaining=selected
            else:
                flow.pop('relationship_repair_pending_ids',None)
                flow.pop('relationship_retry_batch_size',None)
                flow.pop('auto_relationship_source_job_id',None)
                flow.pop('auto_relationship_recoveries',None)
        if staging.get('relationship_followups'):
            from .continuous_text import enabled
            from .verified_looks import eligible_episodes
            if enabled(flow):
                eligible=eligible_episodes(staging)
                local=[s for s in remaining if s['episode_id'] in eligible]
                if local:remaining=local
        cap=active_capacity(self.store)
        try:
            flow.pop('catalog_group_issues',None)
            flow.pop('catalog_group_error_code',None)
            max_episodes=_relationship_limit(flow, cap)
            draft_stage=copy_data(staging) if known_input(cap) else staging
            selected,request,state=_measure_batch(self,p,remaining,max_episodes,cap,lambda rows:
                relationships_batch_request(p,draft_stage,sources,rows))
            batch=[s['episode_id'] for s in selected]
            body.update(kind='plan_rel_batch',batch_episode_ids=batch)
            if flow.get('auto_relationship_source_job_id'):body['auto_repair_of_job_id']=flow['auto_relationship_source_job_id']
            body['request_id'] += ':relations:'+hashlib.sha256('\0'.join(batch).encode()).hexdigest()[:16]
            _submit_budgeted(self,flow,p,body,sources,request,state)
        except FlowError as exc:
            if exc.code!='CATALOG_GROUP_CLASSIFICATION':raise
            flow.update(status='PAUSED',error=str(exc),catalog_group_error_code=exc.code,
                        catalog_group_issues=copy.deepcopy((exc.details or {}).get('issues',[])))
        except ValueError as exc:flow.update(status='PAUSED',error=str(exc))


def _schedule_props(self, flow, p, body):
    catalog=(p.get('planning_staging') or {}).get('frozen',{}).get('catalog',p.get('assets',[]))
    if not any(a.get('asset_type')=='PROP' for a in catalog):
        if p.get('planning_staging'):flow['plan_phase']='relationships'
        else:flow.update(stage='asset_prompts');flow.pop('plan_phase',None)
    else:
        cap=active_capacity(self.store)
        key=ranking_key(catalog,p['episodes'])
        from .prop_ranking_input import migrate_evidence_stage
        staging=migrate_evidence_stage(p,catalog) or {}
        if staging and staging.get('input_key')!=key:
            p.pop('prop_evidence_staging',None);staging={}
        request=self.engine.request_for(p,'plan_props')
        size=input_cost(request,cap)
        budget=capacity_budget(cap)
        done={eid for b in staging.get('batches',[]) for eid in b['episode_ids']}
        remaining=[e['id'] for e in p['episodes'] if e['id'] not in done]
        pending=staging.get('pending')
        if pending:
            missing=sorted({a['asset_id'] for a in catalog if a.get('asset_type')=='PROP'}-{r['asset_id'] for r in pending['facts']})
            if not missing:flow.update(status='PAUSED',error='道具事实暂存状态异常，请检查批次。')
            elif flow.get('auto_prop_repairs',0)>=2:flow.update(status='PAUSED',error='道具事实补缺未完成，已保留可用结果。')
            else:
                attempt=flow.get('auto_prop_repairs',0)+1
                body.update(kind='plan_prop_evidence',batch_episode_ids=pending['episode_ids'],asset_ids=missing)
                if flow.get('auto_prop_source_job_id'):body['auto_repair_of_job_id']=flow['auto_prop_source_job_id']
                body['request_id']+=':prop-evidence-repair:'+str(attempt)+':'+hashlib.sha256('\0'.join(missing).encode()).hexdigest()[:16]
                self._submit(flow,body)
                if flow.get('job_id'):flow['auto_prop_repairs']=attempt
        elif (size>budget or staging) and remaining:
            # A longer prefix only appends IDs and confirmed text.
            # Measure the full request, including every candidate.
            from bisect import bisect_right
            def evidence_cost(count):
                return input_cost(self.engine.request_for(p,'plan_prop_evidence',
                                  batch_episode_ids=remaining[:count]),cap)
            count=0 if evidence_cost(1)>budget else 1+bisect_right(range(2,len(remaining)+1),budget,key=evidence_cost)
            batch=remaining[:count] if count or known_input(cap) else remaining[:1]
            if not batch:flow.update(status='PAUSED',error='单集道具事实输入超过容量，未发送。请增加接口容量。')
            else:
                body.update(kind='plan_prop_evidence',batch_episode_ids=batch)
                body['request_id'] += ':prop-evidence:'+hashlib.sha256('\0'.join(batch).encode()).hexdigest()[:16]
                self._submit(flow,body)
        elif size>budget and known_input(cap):
            flow.update(status='PAUSED',error='道具事实汇总超过容量，未发送最终排序。请增加接口容量。')
        else:
            body.update(kind='plan_props')
            body['request_id'] += ':props'
            self._submit(flow,body)


def _schedule_asset_prompts(self, flow, p, body):
    flow['asset_prompt_plan_sha256']=assets.prompt_flow_fingerprint(p)
    rows = assets.prompt_rows(p)
    ids = sorted(aid for aid, row in rows.items() if row['available'] and row['status'] != 'current')
    if not ids:
        flow.update(stage='storyboard', index=0)
    else:
        try:
            selected = self._prompt_batch(p, ids[:flow.get('asset_batch_limit')])
            body['asset_ids'] = selected
            if flow.get('auto_prompt_source_job_id'):body['auto_repair_of_job_id']=flow['auto_prompt_source_job_id']
            body['request_id'] += ':' + hashlib.sha256('\0'.join(selected).encode()).hexdigest()[:16]
            self._submit(flow, body)
        except FlowError as exc:
            flow.update(status='PAUSED', error=str(exc))


def _schedule_draft(self, flow, p):
    draft=p.get('draft',{})
    if draft.get('confirmed') and not draft.get('source_stale') and not flow.get('force_draft_regeneration'):
        flow['stage']='plan'
    elif (draft.get('text','').strip() and not draft.get('confirmed') and not draft.get('source_stale')
          and not draft.get('non_story_only') and not p.get('draft_staging')
          and not flow.get('force_draft_regeneration')):
        self.engine.confirm(p['id'],{'expected_version':p['version']})
        flow.update(stage='plan',version=p['version'])
    else:
        self._submit(flow,{'kind':'arrange','expected_version':p['version'],
            'request_id':'auto:'+flow['id']+':original-draft:'+str(p['version'])})
        if flow.get('job_id'):
            flow.pop('force_draft_regeneration',None)


def _schedule_plan(self, flow, p, body):
    from .production_localization import schedule as schedule_dialogue
    if schedule_dialogue(self,flow,p):
        return
    from .flow_planning import discard_stale_planning
    if (p.get('planning_staging') and discard_stale_planning(p,checkpoint=self.store.checkpoint)):
        body['expected_version']=flow['version']=p['version']
        flow['plan_phase']='catalog'
        for key in ('catalog_reconcile_active','catalog_reconcile_episode_ids','catalog_prefix_recoveries',
                    'relationship_repair_pending_ids','relationship_retry_batch_size','auto_relationship_source_job_id'):
            flow.pop(key,None)
    if not flow.get('plan_phase') and p.get('assets') and p.get('relationship_binding') == self.engine._binding(p):
        props = [a for a in p['assets'] if a.get('asset_type') == 'PROP']
        if props and not selection_current(p,p['assets']):
            flow['plan_phase'] = 'props'
        else:
            flow['stage'] = 'asset_prompts'
        return
    if self._advance_catalog_review(flow,p):
        return
    phase=flow.get('plan_phase')
    if phase=='props':
        _schedule_props(self,flow,p,body)
    elif phase=='catalog' and flow.get('catalog_reconcile_active'):
        from .continuous_text import enabled as continuous
        if continuous(flow):
            affected=self._unresolved_reference_batches(p)
            if affected:
                try:self._submit_catalog_reconcile(flow,p,affected)
                except FlowError as exc:flow.update(status='PAUSED',error=str(exc))
            else:
                flow.pop('catalog_reconcile_active',None)
                flow.pop('catalog_reconcile_episode_ids',None)
                flow['plan_phase']='relationships'
            return
        ids=flow.get('catalog_reconcile_episode_ids') or []
        if not ids:flow.update(status='PAUSED',error='目录复核缺少集数范围，请检查原任务。')
        else:
            body.update(kind='plan_catalog',batch_episode_ids=ids,catalog_reconcile=True)
            body['request_id']+=':catalog-reconcile:'+hashlib.sha256('\0'.join(ids).encode()).hexdigest()[:16]
            self._submit(flow,body)
    elif phase=='catalog':
        _schedule_catalog(self,flow,p,body)
    elif phase=='relationships':
        _schedule_relationships(self,flow,p,body)
    elif not phase:
        flow['plan_phase']='catalog'
    else:
        raise FlowError('INVALID_PLAN_PHASE','未识别的资产处理阶段。',409)


def schedule(self, flow, p):
    stage=flow['stage']
    if stage=='draft':
        return _schedule_draft(self,flow,p)
    handler={'plan':_schedule_plan, 'asset_prompts':_schedule_asset_prompts}.get(stage)
    if handler is None:
        raise FlowError('INVALID_TEXT_STAGE','无法安排当前文本阶段。',409)
    token='auto:'+flow['id']+':'+stage+':'+str(flow['index'])
    if flow.get('retry_count'):
        token+=':r'+str(flow['retry_count'])
    handler(self,flow,p,{'kind':stage, 'expected_version':p['version'], 'request_id':token})


def _catalog_staged(self, flow, p, job):
    flow.pop('catalog_gap_manual_single_retry_job_id',None)
    flow.pop('auto_catalog_repairs',None)
    flow.pop('manual_catalog_repair_source_id',None)
    if not ((job.get('request') or {}).get('catalog_wardrobe_finalize') or (job.get('request') or {}).get('catalog_prop_review') or job.get('catalog_reconcile') or job.get('auto_repair_of_job_id')
            or self._is_catalog_review(job)):
        from .catalog_continuation import observed_batch_limit
        capacity=active_capacity(self.store)
        flow['catalog_batch_size']=observed_batch_limit(job,capacity,flow.get('catalog_batch_size'))
        flow.pop('catalog_prefix_recoveries',None)
    frozen=(p.get('planning_staging') or {}).get('frozen',{})
    staged=frozen.get('source_versions',{})
    if flow.pop('catalog_reconcile_active',False):
        affected_ids=flow.pop('catalog_reconcile_episode_ids',None) or []
        resolution=(job.get('technical') or {}).get('catalog_gap_resolution')
        if resolution is not None:affected_ids=list(resolution['ready_scenes'])
        if (job.get('technical') or {}).get('catalog_gap_page'):affected_ids=[]
        if affected_ids:
            flow['relationship_repair_pending_ids']=list(dict.fromkeys(affected_ids))
            flow.pop('auto_relationship_source_job_id',None)
    if self._advance_catalog_review(flow,p):
        return True
    if set(staged)!={e['id'] for e in p.get('episodes',[])}:
        flow['plan_phase']='catalog'
    else:
        catalog=frozen.get('catalog',[])
        has_props=any(a.get('asset_type')=='PROP' for a in catalog)
        flow['plan_phase']='props' if has_props and not selection_current(p,catalog) else 'relationships'


def _relationships_staged(self, flow, p, job):
    if p.get('planning_staging') and job.get('batch_policy'):
        from .flow_planning import finish_reviewed_speakers
        try:
            proof=finish_reviewed_speakers(self.engine,p,job)
        except (ValueError,TypeError,KeyError,FlowError) as exc:
            flow.update(status='PAUSED',error='原文说话人接续失败，未再发送。'+str(exc)[:360])
            return
        if proof:flow.update(verified_scene_projection=proof,version=p['version'])
    coverage=(job.get('technical') or {}).get('relationship_coverage') or {}
    completed=set((job.get('technical') or {}).get('source_versions',{}))
    pending=list(dict.fromkeys([
        *(eid for eid in flow.get('relationship_repair_pending_ids',[]) if eid not in completed),
        *coverage.get('missing_episode_ids',[]),
    ]))
    if pending:
        flow['relationship_repair_pending_ids']=pending
    else:
        for key in ('relationship_repair_pending_ids','auto_relationship_source_job_id',
                    'auto_relationship_recoveries','relationship_retry_batch_size'):
            flow.pop(key,None)
    if p.get('planning_staging'):flow['plan_phase']='relationships'
    else:flow['stage']='asset_prompts';flow.pop('plan_phase',None)
    bounded=flow.get('bounded_costume_target') or {}
    context=((job.get('request') or {}).get('payload',{}).get('catalog_reconciliation_context') or {}).get('episodes',[])
    if bounded.get('episode_id') in (job.get('technical') or {}).get('source_versions',{}) and any(
            x.get('episode_id')==bounded['episode_id'] and any(
                row.get('scene_id')==bounded['scene_id'] and row.get('continuity_person_ref')
                for row in x.get('verified_gap_results',[])) for x in context):
        flow.pop('bounded_costume_target',None)
        # This explicit one-scene operation does not authorize later production.
        flow.update(status='PAUSED',error=None)


def _plan_staged(self, flow, p, job):
    kind=job.get('kind')
    if kind=='plan_catalog':
        _catalog_staged(self,flow,p,job)
    elif job.get('kind')=='plan_props':
        if p.get('planning_staging'):flow['plan_phase']='relationships'
        else:flow['stage']='asset_prompts';flow.pop('plan_phase',None)
    elif job.get('kind')=='plan_prop_evidence':
        flow['plan_phase']='props'
        if (p.get('prop_evidence_staging') or {}).get('pending'):
            flow['auto_prop_source_job_id']=job.get('source_job_id') or job['id']
        else:
            flow.pop('auto_prop_source_job_id',None);flow.pop('auto_prop_repairs',None)
    elif kind=='plan_rel_batch':
        _relationships_staged(self,flow,p,job)
    elif any(a.get('asset_type')=='PROP' for a in p.get('assets',[])):flow['plan_phase']='props'
    else:flow['stage']='asset_prompts';flow.pop('plan_phase',None)


def published(self, flow, p, job):
    flow['job_id'] = None
    flow['version'] = p['version']
    if flow['stage'] == 'draft':
        flow.pop('auto_draft_repairs',None)
        if job.get('kind') in ('source_polish','dialogue_review','dialogue_repair','dialogue_translate'):flow.pop('auto_dialogue_format_retries',None)
    elif flow['stage']=='plan':
        from . import production_localization as language
        if language.is_job(job):
            language.published(flow,p)
            return
        _plan_staged(self,flow,p,job)
    elif flow['stage'] == 'asset_prompts':
        flow['asset_prompt_plan_sha256']=assets.prompt_flow_fingerprint(p)
        coverage=(job.get('technical') or {}).get('prompt_coverage')
        if not coverage or coverage.get('complete'):
            flow.pop('prompt_fill_round',None);flow.pop('auto_prompt_recoveries',None);flow.pop('auto_prompt_source_job_id',None)
