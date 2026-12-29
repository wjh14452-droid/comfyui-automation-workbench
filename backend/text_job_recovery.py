"""Decide how a stopped, serialized text job may continue.

A saved receipt is local input. It never grants approval for another charge.
The coordinator owns the commit; each handler can perform at most one transition.
"""
import copy

from .catalog_continuation import current_planning_receipt, reduced_batch_limit
from .store import FlowError
from .text_tasks import REASSEMBLY
from .transient_retry import RETRY_EXHAUSTED


def _catalog_batch(self, flow, p, job):
    if (self._failed_whole_catalog_batch(flow,job)
            and not (p.get('planning_staging') or {}).get('catalog_continuation')):
        try:
            if not self._recover_catalog_batch(flow,p,job):
                from .catalog_task_contract import catalog_batch_repeated
                if catalog_batch_repeated(job):
                    flow.update(status='PAUSED',error=job.get('error') or '整批重跑未通过，原回执已保留。')
                else:
                    self._rerun_whole_catalog_batch(flow,p,job)
        except FlowError as exc:
            flow.update(status='PAUSED',error=str(exc))
        return True
    if (job.get('request') or {}).get('catalog_gap_contract'):
        from .catalog_gap_closure import BATCH_POLICY
        # A completed but invalid reply gets one bounded retry
        # of exactly the same batch. Unknown transport outcomes
        # still use the existing transport-retry policy.
        if (job.get('status')=='FAILED' and job.get('stage')=='response_format'
                and job.get('raw') and flow.get('catalog_gap_batch_policy')==BATCH_POLICY
                and not flow.get('bounded_costume_target')
                and flow.get('catalog_gap_manual_single_retry_job_id')!=job['id']):
            try:
                self._submit_catalog_reconcile(flow,p,self._unresolved_reference_batches(p),retry_job=job)
            except FlowError as exc:
                flow.update(status='PAUSED',error='本批目录补缺未通过：'+str(exc)+'；'+str(job.get('error') or '原回执已保留。'))
        else:
            flow.update(status='PAUSED',error='目录缺项未验证解决，已保留目录、场次及原回执：'+str(job.get('error') or '请核对原回执。'))
        return True
    if (job.get('request') or {}).get('catalog_wardrobe_finalize'):
        from .catalog_wardrobe_retry import feedback
        # An upgraded worker may inherit an unprocessed failure
        # from before structured validation feedback existed.
        # Replay once before spending its retry. Newly evaluated
        # receipts never need the same validator run twice.
        if ('wardrobe_validation_issues' not in job and job.get('status')=='FAILED'
                and job.get('stage')=='response_format' and job.get('raw')
                and self.engine._reassembly_matches(job) and self._recover_wardrobe_final(flow,p,job)):
            return True
        if not (job.get('status')=='FAILED' and job.get('stage')=='response_format'
                and job.get('raw') and flow.get('wardrobe_retry',0)<1 and feedback(job)
                and self._advance_catalog_review(flow,p,retry_source=job)):
            flow.update(status='PAUSED',error='全剧服装验收未通过，已保留分批目录：'+str(job.get('error') or '请核对原回执。'))
        return True
    diagnostic=(job.get('artifacts') or {}).get('diagnostic') or {}
    catalog_width=len(job.get('batch_episode_ids') or ())
    if (flow.get('plan_phase')=='catalog' and job.get('kind')=='plan_catalog'
            and job['status']=='FAILED' and diagnostic.get('category')=='output_truncated'
            and not job.get('auto_repair_of_job_id') and not self._is_catalog_review(job)
            and not job.get('catalog_reconcile') and catalog_width>1 and self.engine._reassembly_matches(job)):
        flow['catalog_batch_size']=reduced_batch_limit(job,flow.get('catalog_batch_size'))
        flow.update(job_id=None,error=None,version=p['version'],retry_count=flow.get('retry_count',0)+1)
        return True


def _draft(self, flow, p, job):
    review=(p.get('draft_staging') or {}).get('independent_review')
    review_cut=(review and flow.get('stage')=='draft' and job.get('kind')=='dialogue_review' and job.get('status')=='FAILED'
        and ((job.get('artifacts',{}).get('diagnostic') or {}).get('category')=='output_truncated'
             or '上游输出被截断：length' in str(job.get('error',''))))
    if review_cut and p.get('version')==job.get('base_version') and (job.get('input_snapshot') or {}).get('source')==p.get('source'):
        width=len(job.get('request',{}).get('payload',{}).get('review_line_ids') or []) or job.get('request',{}).get('review_end_index',0)-review.get('cursor',0)
        if width>1:
            review['batch_limit']=max(1,width//2)
            flow.update(job_id=None,error=None,version=p['version'],retry_count=flow.get('retry_count',0)+1)
            return True
    if (flow.get('stage')=='draft' and job.get('kind') in ('source_polish','dialogue_review','dialogue_repair','dialogue_translate')
            and job.get('status')=='FAILED' and job.get('stage')=='response_format'
            and p.get('version')==job.get('base_version') and (job.get('input_snapshot') or {}).get('source')==p.get('source')
            and flow.get('auto_dialogue_format_retries',0)<2):
        if job.get('kind')=='dialogue_repair':self._recover_dialogue_scope_history(flow,p,job)
        flow['auto_dialogue_format_retries']=flow.get('auto_dialogue_format_retries',0)+1
        flow.update(job_id=None,error=None,version=p['version'],retry_count=flow.get('retry_count',0)+1)
        return True
    draft_length_cut=(job.get('stage') in ('failed','failed_before_dispatch') and ((job.get('artifacts',{}).get('diagnostic') or {}).get('category')=='output_truncated' or '上游输出被截断：length' in str(job.get('error',''))))
    if (flow['stage']=='draft' and job.get('kind')=='arrange' and job.get('raw')
        and (job.get('status')=='UNKNOWN' or (job.get('status')=='FAILED' and (job.get('stage')=='response_format' or draft_length_cut)))
        and hasattr(self.engine,'reassemble_plan')):
        try:
            self.engine.reassemble_plan(p['id'],{'expected_version':p['version'],'source_job_id':job['id'],'_compact_result':True})
            return True
        except FlowError:
            pass
    if (flow['stage']=='draft' and job.get('kind')=='arrange' and job.get('status')=='FAILED'
        and (job.get('stage')=='response_format' or draft_length_cut) and flow.get('auto_draft_repairs',0)<2):
        from .source_draft import SUPPORTED_CONTRACTS, lines, retained_spans, valid_prefix
        request=job.get('request',{});payload=request.get('payload',{})
        if payload.get('source_contract') in SUPPORTED_CONTRACTS:
            prefix=request.get('source_span_prefix',[])
            if not job.get('draft_missing_dialogue_manifest'):
                prefix=prefix+retained_spans(job.get('raw',''))
            _,cursor=valid_prefix(p['source']['text'],prefix,contract=payload['source_contract'],language=p['source'].get('dialogue_language'))
            units=lines(p['source']['text']);end_id=request.get('source_batch_end_id')
            end=next((i+1 for i,row in enumerate(units) if row['id']==end_id),0)
            if cursor<end or job.get('draft_cross_batch_start'):
                previous=flow.get('auto_draft_repairs',0);attempt=previous+1;flow['auto_draft_repairs']=attempt
                try:
                    body={'kind':'arrange','expected_version':p['version'],'auto_repair_of_job_id':job['id'],
                        'request_id':'auto:'+flow['id']+':draft-repair:'+job['id']+':'+str(attempt)}
                    submitted=self._start_job(p['id'],body)
                    flow.update(job_id=submitted['job']['id'],version=submitted['project']['version'],error=None)
                    return True
                except FlowError:
                    flow['auto_draft_repairs']=previous


def _retained(self, flow, p, job):
    from .catalog_visual_marker import is_failure as is_marker_failure
    marker_failure=is_marker_failure(job)
    recoverable=REASSEMBLY - {'arrange'}
    if (flow['stage'] in ('plan','asset_prompts') and job.get('kind') in recoverable
            and (marker_failure or current_planning_receipt(flow,job))
            and ((job['status']=='FAILED' and job.get('stage')=='response_format')
                 or (job['status']=='UNKNOWN' and bool(job.get('raw')))
                 or (job['kind']=='asset_prompts' and job['status']=='SUCCEEDED'
                     and job.get('stage')=='retained_historical' and bool(job.get('raw'))))
            and (job['kind']!='asset_prompts' or flow.get('auto_prompt_recoveries',0)<2)
            and (job['kind']!='plan_rel_batch' or flow.get('auto_relationship_recoveries',0)<2)
            and hasattr(self.engine,'reassemble_plan')):
        previous_count=flow.get('auto_prompt_recoveries',0)
        previous_source=flow.get('auto_prompt_source_job_id')
        previous_rel_count=flow.get('auto_relationship_recoveries',0)
        previous_rel_source=flow.get('auto_relationship_source_job_id')
        if job['kind']=='asset_prompts':
            flow['auto_prompt_recoveries']=previous_count+1
            flow['auto_prompt_source_job_id']=job['id']
        if job['kind']=='plan_rel_batch':
            flow['auto_relationship_recoveries']=previous_rel_count+1
            flow['auto_relationship_source_job_id']=job['id']
        try:
            self.engine.reassemble_plan(p['id'],{'expected_version':p['version'],'source_job_id':job['id'],'_compact_result':True})
            return True
        except FlowError:
            if job['kind']=='asset_prompts':
                flow['auto_prompt_recoveries']=previous_count
                if previous_source:flow['auto_prompt_source_job_id']=previous_source
                else:flow.pop('auto_prompt_source_job_id',None)
            if job['kind']=='plan_rel_batch':
                flow['auto_relationship_recoveries']=previous_rel_count
                if previous_rel_source:flow['auto_relationship_source_job_id']=previous_rel_source
                else:flow.pop('auto_relationship_source_job_id',None)


def _repair_catalog(self, flow, p, job):
    from .catalog_visual_marker import is_failure as marker_failure_for
    marker_failure=marker_failure_for(job)
    manual_catalog_repair=flow.get('manual_catalog_repair_source_id')==job['id']
    from .catalog_reference_repair import is_reference_failure
    if job.get('kind')=='plan_catalog' and not manual_catalog_repair:
        from .catalog_repair import unchanged_location_gaps
        if unchanged_location_gaps(job):
            flow.update(status='PAUSED',error='目录补缺未解决原地点引用，已保留现有资产与回执。请核对该地点和本批证据。')
            return True
    if (flow.get('auto_catalog_repairs',0)<2 or manual_catalog_repair or is_reference_failure(job) or marker_failure) and self._catalog_repair_source_matches(flow,job):
        attempt=flow.get('auto_catalog_repairs',0)+1
        try:
            body={'kind':'plan_catalog','expected_version':p['version'],'auto_repair_of_job_id':job['id'],
                'request_id':'auto:'+flow['id']+':catalog-repair:'+job['id']+':'+str(attempt)}
            if job.get('batch_episode_ids'):body['batch_episode_ids']=job['batch_episode_ids']
            if manual_catalog_repair:body['require_targeted_catalog_repair']=True
            submitted=self._start_job(p['id'],body);flow['auto_catalog_repairs']=attempt
            flow.pop('manual_catalog_repair_source_id',None)
            flow.update(job_id=submitted['job']['id'],version=submitted['project']['version'],error=None)
            return True
        except FlowError as exc:
            flow.pop('manual_catalog_repair_source_id',None)
            flow.update(status='PAUSED',error='目录补缺未排队：'+str(exc))
            return True
    if manual_catalog_repair:
        flow.pop('manual_catalog_repair_source_id',None)
        flow.update(status='PAUSED',error='原目录回执不完整或规划输入已变化，无法定向补缺。')
        return True


def _repair_props(self, flow, p, job):
    if flow['stage']=='plan' and job.get('kind')=='plan_props':
        from .response_repair import repairable
        if repairable(job) and self.engine._reassembly_matches(job):
            try:
                submitted=self._start_job(p['id'],{'kind':'plan_props','expected_version':p['version'],
                    'auto_repair_of_job_id':job['id'],'request_id':'auto:'+flow['id']+':prop-reasons:'+job['id']})
            except FlowError as exc:
                flow.update(status='PAUSED',error=str(exc))
            else:
                flow.update(job_id=submitted['job']['id'],version=submitted['project']['version'],error=None)
            return True
    if (flow['stage']=='plan' and current_planning_receipt(flow,job) and job.get('kind')=='plan_prop_evidence' and job.get('status')=='FAILED'
        and job.get('stage')=='response_format' and flow.get('auto_prop_repairs',0)<2
        and self.engine._reassembly_matches(job)):
        attempt=flow.get('auto_prop_repairs',0)+1
        try:
            body={'kind':'plan_prop_evidence','batch_episode_ids':job['batch_episode_ids'],'expected_version':p['version'],
                  'auto_repair_of_job_id':job['id'],'request_id':'auto:'+flow['id']+':prop-repair:'+job['id']+':'+str(attempt)}
            if job.get('asset_ids'):body['asset_ids']=job['asset_ids']
            submitted=self._start_job(p['id'],body);flow['auto_prop_repairs']=attempt
            flow.update(job_id=submitted['job']['id'],version=submitted['project']['version'],error=None)
            return True
        except FlowError:pass


def _repair_relationships(self, flow, p, job):
    # A completed response that omitted requested episodes is not a
    # transport ambiguity. Retry the entire affected range in smaller
    # batches, never consuming the incomplete response as output.
    batch=job.get('batch_episode_ids') or []
    if (flow.get('fresh_plan_no_failed_reuse') and flow.get('stage')=='plan'
        and job.get('kind')=='plan_rel_batch' and job.get('status')=='FAILED'
        and job.get('stage')=='response_format' and len(batch)>1
        and '关系批次集数不完整或包含额外集数' in str(job.get('error',''))
        and self.engine._reassembly_matches(job)):
        smaller=max(1,len(batch)//2)
        flow['relationship_batch_size']=min(flow.get('relationship_batch_size') or len(batch),smaller)
        flow['retry_job_ids']=list(dict.fromkeys(flow.get('retry_job_ids',[])+[job['id']]))
        flow.setdefault('automatic_batch_reductions',[]).append({'source_job_id':job['id'],'episode_ids':copy.deepcopy(batch),'new_batch_size':smaller})
        flow.update(job_id=None,job_ids=[],error=None,version=p['version'],retry_count=flow.get('retry_count',0)+1)
        return True
    if (flow['stage']=='plan' and current_planning_receipt(flow,job) and job.get('kind')=='plan_rel_batch' and job.get('status')=='FAILED'
        and job.get('stage')=='response_format' and flow.get('auto_relationship_recoveries',0)<2
        and hasattr(self.engine,'_reassembly_matches') and self.engine._reassembly_matches(job)):
        batch=job.get('batch_episode_ids') or []
        if batch:
            previous=flow.get('auto_relationship_recoveries',0);previous_source=flow.get('auto_relationship_source_job_id');attempt=previous+1
            flow['auto_relationship_recoveries']=attempt;flow['auto_relationship_source_job_id']=job['id']
            try:
                body={'kind':'plan_rel_batch','batch_episode_ids':batch,'expected_version':p['version'],
                    'auto_repair_of_job_id':job['id'],'request_id':'auto:'+flow['id']+':relations-repair:'+job['id']+':'+str(attempt)}
                if job.get('relationship_recheck'):body['relationship_recheck']=True
                submitted=self._start_job(p['id'],body)
                flow.update(job_id=submitted['job']['id'],version=submitted['project']['version'],error=None)
                return True
            except FlowError:
                flow['auto_relationship_recoveries']=previous
                if previous_source:flow['auto_relationship_source_job_id']=previous_source
                else:flow.pop('auto_relationship_source_job_id',None)
    if flow['stage'] == 'plan':
        try:
            if self._retry_one_relationship(flow,p,job):
                return True
        except FlowError as exc:
            flow.update(status='PAUSED',error=str(exc))
            return True


def recover(self, flow, p, job):
    kind=job.get('kind')
    if flow['stage']=='draft':
        if _draft(self,flow,p,job):
            return
    elif flow['stage'] in ('plan','asset_prompts'):
        if kind=='plan_catalog' and _catalog_batch(self,flow,p,job):
            return
        if kind=='plan_rel_batch' and self._continue_truncated_relationship(flow,p,job):
            return
        if _retained(self,flow,p,job):
            return
        repair={'plan_catalog':_repair_catalog, 'plan_rel_batch':_repair_relationships,
                'plan_props':_repair_props, 'plan_prop_evidence':_repair_props}.get(kind)
        if repair and repair(self,flow,p,job):
            return
    reason=RETRY_EXHAUSTED if job.get('service_retry_exhausted') else '任务未成功发布，请检查原任务。'
    if job.get('catalog_validation'):
        from .catalog_task_contract import failure_message
        reason=failure_message(job['catalog_validation'])
    if self._is_catalog_review(job) and not job.get('service_retry_exhausted') and job.get('error'):
        reason='资产疑点复核未完成：'+job['error']
    flow.update(status='PAUSED',error=reason)
